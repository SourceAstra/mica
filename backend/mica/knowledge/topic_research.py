"""专题研究合流服务（智库 → 专题研究）。

复用既有 topic_clusters、DomainBranchStore、DeepIntelService 与 SettingsStore 模型池：
- 仅新增轻量 topic_synthesis_cache（按所选证据哈希精准缓存与失效）
- 纯按需单专题查询（O(1)），不扫描无关分支；未触发大模型时 synthesis 严格为 None
- 已入智库的深挖证据保留在 web_findings 中，不重复塞入 vault_evidence，避免双计与重复喂给模型
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from mica.knowledge.cancellation import exclusive_task
from mica.knowledge.deep_intel import branch_base_terms
from mica.knowledge.relations import topic_clusters
from mica.knowledge.topic_column import TopicColumnService, match_key as _match_key, read_scope
from mica.knowledge.topic_column_prompts import SYNTHESIZE, research_prompt
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _now
from mica.llm.runtime import parse_model_object

MAX_SYNTHESIS_VAULT = 12
MAX_SYNTHESIS_FINDINGS = 20

_CACHE_TABLE_SQL = """CREATE TABLE IF NOT EXISTS topic_synthesis_cache (
    topic_key TEXT PRIMARY KEY,
    evidence_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
)"""


def _md_cell(val: Any) -> str:
    return str(val or "").replace("|", "\\|").replace("\r\n", " ").replace("\n", " ").strip()


def _evidence_hash(vault_docs: list[dict[str, Any]], findings: list[dict[str, Any]], scope=None) -> str:
    parts = [f"v:{d.get('id')}:{d.get('page_id') or ''}:{d.get('updated_at') or ''}" for d in vault_docs]
    parts += [f"f:{f.get('id')}:{f.get('status')}:{f.get('impact')}:{f.get('created_at') or ''}" for f in findings]
    if scope:
        parts.append(json.dumps(scope, sort_keys=True, ensure_ascii=False))
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:24]


class TopicResearchService:
    """单专题库内外证据合流、大模型研判缓存与结构化简报导出。"""

    def __init__(self, workspace: WorkspaceStore, branches: Any, deep_intel: Any, settings: Any):
        self.workspace = workspace
        self.branches = branches
        self.deep_intel = deep_intel
        self.settings = settings
        self.columns = TopicColumnService(workspace, branches, settings)

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(_CACHE_TABLE_SQL)
            self.columns.open(db)

    def invalidate_cache(self, *, topic_key: str = "", domain: str = "") -> None:
        if topic_key:
            with self.workspace.connection(write=True) as db:
                db.execute("DELETE FROM topic_synthesis_cache WHERE topic_key=?", (topic_key,))
            return
        if domain:
            ids = [
                str(b["id"])
                for b in self.branches.list(include_archived=True)
                if b.get("domain") == domain or b.get("column_name") == domain
            ]
            if ids:
                ph = ",".join("?" for _ in ids)
                with self.workspace.connection(write=True) as db:
                    db.execute(f"DELETE FROM topic_synthesis_cache WHERE topic_key IN ({ph})", ids)

    def synthesized_map(self) -> dict[str, str]:
        with self.workspace.connection() as db:
            rows = db.execute("SELECT topic_key, updated_at FROM topic_synthesis_cache").fetchall()
        return {str(r["topic_key"]): str(r["updated_at"] or "") for r in rows}

    def _read_latest_cache(self, topic_key: str) -> tuple[str, dict[str, Any]] | None:
        with self.workspace.connection() as db:
            row = db.execute(
                "SELECT evidence_hash, payload_json FROM topic_synthesis_cache WHERE topic_key=?", (topic_key,)
            ).fetchone()
        if not row:
            return None
        try:
            payload = json.loads(row["payload_json"])
        except Exception:
            return None
        return (str(row["evidence_hash"] or ""), payload) if isinstance(payload, dict) else None

    def _read_cache(self, topic_key: str, ev_hash: str) -> dict[str, Any] | None:
        latest = self._read_latest_cache(topic_key)
        return latest[1] if latest and latest[0] == ev_hash else None

    def _write_cache(self, topic_key: str, ev_hash: str, payload: dict[str, Any], *, recheck=None) -> None:
        with self.workspace.connection(write=True) as db:
            if recheck:
                recheck(db)
            db.execute(
                """INSERT INTO topic_synthesis_cache (topic_key, evidence_hash, payload_json, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(topic_key) DO UPDATE SET
                     evidence_hash=excluded.evidence_hash,
                     payload_json=excluded.payload_json,
                     updated_at=excluded.updated_at""",
                (topic_key, ev_hash, json.dumps(payload, ensure_ascii=False), _now()),
            )

    def _enrich_vault_docs(self, docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        ids = [str(d.get("id") or "") for d in docs if d.get("id")]
        meta_by_id: dict[str, tuple[str, str]] = {}
        if ids:
            ph = ",".join("?" for _ in ids)
            with self.workspace.connection() as db:
                rows = db.execute(
                    f"SELECT i.id, i.updated_at, r.metadata FROM items i "
                    f"JOIN item_revisions r ON r.revision_id=i.revision_id WHERE i.id IN ({ph})",
                    ids,
                ).fetchall()
            for r in rows:
                try:
                    vis = str((json.loads(r["metadata"] or "{}")).get("visibility") or "public_source")
                except Exception:
                    vis = "public_source"
                meta_by_id[str(r["id"])] = (vis, str(r["updated_at"] or ""))
        out: list[dict[str, Any]] = []
        for d in docs:
            vis, upd = meta_by_id.get(str(d.get("id") or ""), ("public_source", str(d.get("updated_at") or "")))
            out.append({**d, "visibility": vis, "updated_at": upd})
        return out

    def get_topic(self, topic_id: str) -> dict[str, Any]:
        return self._topic_detail(topic_id)[1]

    def _topic_detail(self, topic_id: str):
        branch = self.branches.get(topic_id)
        if branch is None:
            raise WorkspaceError(f"未找到专题：{topic_id}", 404)

        bound_col = str(branch.get("column_name") or "").strip()
        bound_sub = str(branch.get("subtopic_title") or "").strip()
        b_findings = self.deep_intel.list_findings(
            target_type="branch", target_id=topic_id, exclude_dismissed=True, limit=0
        )
        kept_item_ids = {str(f.get("kept_item_id") or "") for f in b_findings if f.get("status") == "kept" and f.get("kept_item_id")}

        # 仅匹配真实存在于智库的知识专栏与原始子专题，并排除已出现在 web_findings 中的同一篇文章
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            scope = read_scope(db, topic_id, bound_col)
        clusters = topic_clusters(
            self.workspace, limit=1, include_archive=False, column_name=bound_col or branch["domain"],
        ) if scope is None else []
        col_cluster = next((c for c in clusters if c["topic"] == (bound_col or branch["domain"])), None)
        col_name = bound_col if scope is not None else (col_cluster["topic"] if col_cluster else branch["domain"])
        col_docs = list(col_cluster.get("sample_docs") or []) if col_cluster else []
        sub_target = bound_sub or branch["name"]
        matched_sub = next(
            (s for s in (col_cluster.get("subtopics") or []) if _match_key(col_name, s["title"]) == _match_key(col_name, sub_target)),
            None,
        ) if col_cluster else None
        linked_column = (
            {
                "column_name": col_cluster["topic"],
                "subtopic_title": matched_sub["title"] if matched_sub else bound_sub,
                "doc_count": int(matched_sub.get("doc_count") or len(matched_sub.get("docs") or [])) if matched_sub else int(col_cluster.get("count") or 0),
                "explicit": bool(bound_col),
            }
            if col_cluster is not None
            else None
        )

        if scope is not None:
            raw_vault = scope["evidence"]
            tags = list(branch.get("keywords") or [])
            if bound_col:
                linked_column = {"column_name": bound_col, "subtopic_title": "", "doc_count": len(raw_vault), "explicit": True}
        elif matched_sub:
            raw_vault = list(matched_sub.get("docs") or [])
            tags = list(dict.fromkeys(list(matched_sub.get("concepts") or []) + list(branch.get("keywords") or [])))
        else:
            base_terms = [t.lower() for t in branch_base_terms(branch["name"], col_name) if len(t) >= 2]
            matched = [d for d in col_docs if any(t in f"{d.get('title', '')} {d.get('summary', '')}".lower() for t in base_terms)]
            raw_vault = (matched or col_docs)[:8]
            tags = list(dict.fromkeys(list(branch.get("keywords") or []) + branch_base_terms(branch["name"], col_name)[:4]))

        unique_vault = [d for d in raw_vault if str(d.get("id") or "") not in kept_item_ids]
        vault_docs = self._enrich_vault_docs(unique_vault) if scope is None else [
            {k: doc[k] for k in ("id", "title", "summary", "trust_tier", "visibility", "brief_kind", "updated_at")}
            for doc in unique_vault
        ]
        scope_view = {
            "angle": scope["angle"], "test": scope["test"], "private": scope["private"], "stale": scope["stale"],
            **{k: scope[k] for k in ("research_use", "public_goal") if scope.get(k)},
            "version": _evidence_hash([], [], scope),
        } if scope is not None else None

        ev_hash = _evidence_hash(vault_docs, b_findings, scope_view)
        kept_hash = _evidence_hash(vault_docs, [f for f in b_findings if f.get("status") == "kept"], scope_view)
        cached: dict[str, Any] | None = None
        latest = self._read_latest_cache(topic_id)
        if latest and latest[1].get("mode") == "model" and not (scope_view or {}).get("stale"):
            c_hash, c_payload = latest
            v_ids = c_payload.get("selected_vault_ids")
            f_ids = c_payload.get("selected_finding_ids")
            if isinstance(v_ids, list) and isinstance(f_ids, list):
                cur_v = [d for d in vault_docs if str(d.get("id") or "") in set(v_ids)]
                cur_f = [f for f in b_findings if str(f.get("id") or "") in set(f_ids)]
                stale = len(cur_v) != len(v_ids) or len(cur_f) != len(f_ids) or _evidence_hash(cur_v, cur_f, scope_view) != c_hash
            else:
                stale = c_hash not in (ev_hash, kept_hash)
            cached = {**c_payload, "stale": stale}

        return branch, {
            "id": topic_id,
            "column_name": col_name,
            "linked_column": linked_column,
            "title": branch["name"],
            "tags": tags[:8],
            "status": "archived" if branch.get("archived") else "hunting",
            "branch_id": topic_id,
            "locked": bool(branch.get("locked")),
            "keywords": list(branch.get("keywords") or []),
            "conflict_count": sum(1 for f in b_findings if f.get("impact") == "counter_evidence"),
            "updated_at": b_findings[0]["created_at"] if b_findings else branch["created_at"],
            "vault_evidence": vault_docs,
            "web_findings": b_findings,
            "evidence_hash": ev_hash,
            "synthesis_limits": {"vault": MAX_SYNTHESIS_VAULT, "findings": MAX_SYNTHESIS_FINDINGS},
            "synthesis": cached,
            "research_scope": scope_view,
        }

    @staticmethod
    def topic_has_local(topic: dict[str, Any]) -> bool:
        return any(d.get("visibility") != "public_source" for d in topic.get("vault_evidence") or []) or bool(
            (topic.get("synthesis") or {}).get("has_local_only") or (topic.get("research_scope") or {}).get("private")
            or (topic.get("research_scope") or {}).get("stale")
        )

    @staticmethod
    def _check_scope(db, topic_id, scope):
        row = db.execute("""SELECT name,domain,column_name,subtopic_title,archived_at
            FROM domain_branches WHERE id=?""", (topic_id,)).fetchone()
        current = read_scope(db, topic_id, row["column_name"]) if row else None
        if (not row or bool(current) != bool(scope)
                or current and (current["stale"] or _evidence_hash([], [], current) != scope["version"])):
            raise WorkspaceError("专题依据已变化，请核对原件", 409)
        return row

    def writing_source(self, topic_id: str, evidence_hash: str):
        branch, topic = self._topic_detail(topic_id)
        if self.topic_has_local(topic):
            raise WorkspaceError("专题含本地材料或依据已变化，无法自动写作", 409)
        if topic["evidence_hash"] != evidence_hash:
            raise WorkspaceError("专题证据已更新，请重新选择", 409)
        findings = [f for f in topic["web_findings"] if f["status"] == "kept" and f["kept_item_id"]]
        kept = {f["id"]: f["kept_item_id"] for f in findings}
        refs = [*topic["vault_evidence"], *(dict(type="item", id=f["kept_item_id"], title=f["title"]) for f in findings)]

        def references(db):
            row = self._check_scope(db, topic_id, topic["research_scope"])
            current = dict(db.execute("""SELECT id,kept_item_id FROM deep_intel_findings
                WHERE target_type='branch' AND target_id=? AND status='kept'
                AND detached_from_topic=0 AND kept_item_id!=''""", (topic_id,)))
            if row["archived_at"] or any(row[k] != branch[k] for k in row.keys()) or kept != current:
                raise WorkspaceError("专题或入库证据已变化，请重新选择", 409)
            return refs

        return references

    def has_local_vault(self, topic_id: str) -> bool:
        return self.topic_has_local(self.get_topic(topic_id))

    @exclusive_task(lambda self, topic_id, **kwargs: topic_id)
    def synthesize_topic(
        self,
        topic_id: str,
        *,
        force: bool = False,
        model_uid: str = "",
        vault_ids: list[str] | None = None,
        finding_ids: list[str] | None = None,
        allow_local: bool = False,
    ) -> dict[str, Any]:
        topic = self.get_topic(topic_id)
        scope = topic.get("research_scope")
        if scope and scope["stale"]:
            raise WorkspaceError("专题依据已变化，请核对原件", 409)

        def recheck(db):
            self._check_scope(db, topic_id, scope)

        selected_vault = (
            [d for d in topic["vault_evidence"] if str(d.get("id") or "") in set(vault_ids)]
            if vault_ids is not None
            else list(topic["vault_evidence"])
        )
        selected_findings = (
            [f for f in topic["web_findings"] if str(f.get("id") or "") in set(finding_ids)]
            if finding_ids is not None
            else list(topic["web_findings"])
        )
        ev_hash = _evidence_hash(selected_vault, selected_findings, scope)
        if not force:
            cached = self._read_cache(topic["id"], ev_hash)
            if cached:
                return {"topic_id": topic["id"], "cached": True, "synthesis": cached}

        if not (selected_vault or selected_findings):
            raise WorkspaceError("请至少勾选 1 篇库内原件或外网证据后再启动大模型合流研判。", 400)

        has_local_only = bool(scope and scope["private"]) or any(d.get("visibility") != "public_source" for d in selected_vault)
        feed_vault = selected_vault[:MAX_SYNTHESIS_VAULT]
        feed_findings = selected_findings[:MAX_SYNTHESIS_FINDINGS]
        truncated = {
            "vault": max(0, len(selected_vault) - len(feed_vault)),
            "findings": max(0, len(selected_findings) - len(feed_findings)),
        }
        payload = {
            "topic": topic["title"],
            "column": topic["column_name"],
            "vault_evidence": [
                {
                    "title": d.get("title"),
                    "updated_at": str(d.get("updated_at") or "")[:10],
                    "summary": str(d.get("summary") or "")[:280],
                }
                for d in feed_vault
            ],
            "web_findings_timeline": [
                {
                    "collected_at": str(f.get("created_at") or "")[:16],
                    "published_at": str(f.get("published_at") or "")[:10],
                    "status": f.get("status"),
                    "impact": f.get("impact"),
                    "source": f.get("source"),
                    "title": f.get("title"),
                    "key_params": f.get("key_params"),
                    "summary": str(f.get("summary") or "")[:280],
                    "why_relevant": str(f.get("why_relevant") or "")[:160],
                }
                for f in feed_findings
            ],
        }
        if scope:
            payload.update(core_question=scope["angle"], gaps_to_verify=scope["test"])
            if scope.get("public_goal"):
                payload["public_goal"] = scope["public_goal"]
        rubric = research_prompt(SYNTHESIZE, scope.get("research_use", ""), "synthesize") if scope else (
            "提炼时间演进、关键实证参数、路线分歧与对比矩阵，每条结论尽量落到具体证据与指标。"
        )
        try:
            reply = self.settings.invoke_pool_model(
                app="research",
                usage_app="research",
                model_uid=model_uid,
                has_local_only=has_local_only,
                allow_local=allow_local and not (scope and scope["private"]),
                strict_model=False,
                validate_reply=lambda raw: parse_model_object(raw, overview=dict),
                system=(
                    "你是个人知识库专题研究合流研判助手（领域无关）。请综合库内原件与按时间收集的外网证据链，"
                    + rubric
                    + "\n严格只输出 JSON："
                    '{"overview":{"headline":"","bullets":[]},"deep":{"headline":"","bullets":[]},'
                    '"debate":{"headline":"","bullets":[]},"comparison_matrix":[{"dimension":"","summary":"","evidence_source":""}]}'
                ),
                messages=[{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
                **({"before_send": recheck} if scope else {}),
            )
        except WorkspaceError:
            raise
        except Exception as exc:
            raise WorkspaceError(f"大模型合流研判调用失败：{str(exc)[:120]}", 502) from exc

        parsed = reply.get("validated") or parse_model_object(str(reply.get("reply") or ""), overview=dict)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("overview"), dict):
            raise WorkspaceError("大模型合流研判返回结构异常，请重试。", 502)

        def _norm_section(sec: Any) -> dict[str, Any]:
            if not isinstance(sec, dict):
                return {"headline": "", "bullets": []}
            return {
                "headline": str(sec.get("headline") or "").strip(),
                "bullets": [str(x).strip() for x in (sec.get("bullets") or []) if str(x).strip()][:6],
            }

        matrix = [
            {
                "dimension": str(r.get("dimension") or "").strip(),
                "summary": str(r.get("summary") or "").strip(),
                "evidence_source": str(r.get("evidence_source") or "").strip(),
            }
            for r in (parsed.get("comparison_matrix") or [])
            if isinstance(r, dict) and str(r.get("dimension") or "").strip()
        ][:6]

        synthesis = {
            "mode": "model",
            "overview": _norm_section(parsed.get("overview")),
            "deep": _norm_section(parsed.get("deep")),
            "debate": _norm_section(parsed.get("debate")),
            "comparison_matrix": matrix,
            "evidence_hash": ev_hash,
            "selected_vault_ids": [str(d.get("id") or "") for d in selected_vault],
            "selected_finding_ids": [str(f.get("id") or "") for f in selected_findings],
            "selected_counts": {"vault": len(feed_vault), "findings": len(feed_findings)},
            "truncated": truncated,
            "has_local_only": has_local_only,
            "stale": False,
            "updated_at": _now(),
        }
        self._write_cache(topic["id"], ev_hash, synthesis, recheck=recheck if scope else None)
        return {"topic_id": topic["id"], "cached": False, "synthesis": synthesis}

    def generate_brief(
        self, topic_id: str, *, fmt: str = "one_pager", _topic: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        topic = _topic if _topic is not None else self.get_topic(topic_id)
        syn = topic.get("synthesis") or {}
        title, col = topic["title"], topic["column_name"]
        matrix = syn.get("comparison_matrix") or []
        ov, dp, db = syn.get("overview") or {}, syn.get("deep") or {}, syn.get("debate") or {}
        if not syn:
            ev_lines = [
                f"- [{str(f.get('created_at') or '')[:10]}] {f.get('title', '')}（{f.get('source') or '公开来源'}）"
                + (f"：{f['key_params']}" if f.get("key_params") else "")
                for f in topic["web_findings"][:10]
            ]
            ov = {"headline": "尚未执行大模型合流研判（以下为原始证据链清单）。", "bullets": ev_lines}

        if fmt == "comparison_matrix":
            rows = "\n".join(
                f"| {_md_cell(r.get('dimension'))} | {_md_cell(r.get('summary'))} | {_md_cell(r.get('evidence_source'))} |"
                for r in matrix
            )
            md = f"# {title} · 对比分析表\n\n> 归属专栏：{col} · 库内 {len(topic['vault_evidence'])} 篇 / 外网 {len(topic['web_findings'])} 条\n\n| 对比维度 | 当前判断与关键数据 | 证据来源 |\n|---|---|---|\n{rows or '| 暂无对比项 | 请先执行大模型合流研判生成对比矩阵 | — |'}\n"
        elif fmt == "presentation_outline":
            md = "\n".join([
                f"# {title} · 汇报大纲",
                f"\n## 1. 核心判断\n- {ov.get('headline', '')}",
                *[f"- {b}" for b in (ov.get("bullets") or [])[:3]],
                f"\n## 2. 深度拆解与边界\n- {dp.get('headline', '')}",
                *[f"- {b}" for b in (dp.get("bullets") or [])[:3]],
                f"\n## 3. 分歧与下一步\n- {db.get('headline', '')}",
                *[f"- {b}" for b in (db.get("bullets") or [])[:3]],
            ])
        else:
            fmt = "one_pager"
            md = "\n".join([
                f"# {title} · 一页结论简报",
                f"\n> 归属专栏：{col} · 库内 {len(topic['vault_evidence'])} 篇 · 外网新证 {len(topic['web_findings'])} 条 · 分歧 {topic['conflict_count']} 条",
                f"\n## 核心态势\n{ov.get('headline', '')}",
                *[f"- {b}" for b in (ov.get("bullets") or [])[:4]],
                f"\n## 关键实证与边界\n{dp.get('headline', '')}",
                *[f"- {b}" for b in (dp.get("bullets") or [])[:4]],
                f"\n## 分歧与关注点\n{db.get('headline', '')}",
                *[f"- {b}" for b in (db.get("bullets") or [])[:4]],
            ])
        return {"topic_id": topic["id"], "format": fmt, "title": title, "markdown": md}
