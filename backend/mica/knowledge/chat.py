"""智库全库多轮科研对话与有据检索服务：面向全局研究提问、引用溯源与多轮深度推导。"""

from __future__ import annotations

import json
import re
from typing import Any

from mica.knowledge import material_catalog as catalog
from mica.knowledge.relations import (
    _GENERIC_CONCEPTS,
    _load_active_pages,
    _norm_title_key,
)
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.settings import SettingsStore
from mica.knowledge.taste import extract_concepts
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _json, _now


class ResearchChatService:
    def __init__(
        self,
        workspace: WorkspaceStore,
        knowledge: KnowledgeStore,
        settings: SettingsStore,
        usage: Any = None,
    ):
        self.workspace = workspace
        self.knowledge = knowledge
        self.settings = settings
        self.usage = usage

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute(
                """CREATE TABLE IF NOT EXISTS research_chat_sessions (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    scope_domain TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS research_chat_messages (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL REFERENCES research_chat_sessions(id) ON DELETE CASCADE,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    citations_json TEXT NOT NULL DEFAULT '[]',
                    model TEXT NOT NULL DEFAULT '',
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_research_chat_msgs ON research_chat_messages(session_id, created_at ASC)"
            )

    @staticmethod
    def _session_view(row: Any, msg_count: int = 0) -> dict[str, Any]:
        return {
            "id": row["id"],
            "title": row["title"],
            "scope_domain": row["scope_domain"] or "",
            "message_count": msg_count,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _message_view(row: Any) -> dict[str, Any]:
        try:
            citations = json.loads(row["citations_json"] or "[]")
        except Exception:
            citations = []
        return {
            "id": row["id"],
            "session_id": row["session_id"],
            "role": row["role"],
            "content": row["content"],
            "citations": citations if isinstance(citations, list) else [],
            "model": row["model"] or "",
            "duration_ms": row["duration_ms"] or 0,
            "created_at": row["created_at"],
        }

    def list_sessions(self, *, limit: int = 50) -> list[dict[str, Any]]:
        lim = max(1, min(100, int(limit or 50)))
        with self.workspace.connection() as db:
            rows = db.execute(
                """SELECT s.*, (
                       SELECT COUNT(*) FROM research_chat_messages m WHERE m.session_id=s.id
                   ) AS msg_count
                   FROM research_chat_sessions s
                   ORDER BY s.updated_at DESC, s.created_at DESC
                   LIMIT ?""",
                (lim,),
            ).fetchall()
        return [self._session_view(r, int(r["msg_count"] or 0)) for r in rows]

    def create_session(
        self, *, title: str = "", scope_domain: str = ""
    ) -> dict[str, Any]:
        ts = _now()
        sid = _id()
        clean_title = (title or "").strip()[:80] or "新科研对话"
        clean_domain = (scope_domain or "").strip()[:120]
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT INTO research_chat_sessions(id,title,scope_domain,created_at,updated_at) VALUES (?,?,?,?,?)",
                (sid, clean_title, clean_domain, ts, ts),
            )
            row = db.execute(
                "SELECT * FROM research_chat_sessions WHERE id=?", (sid,)
            ).fetchone()
        return self._session_view(row, 0)

    def delete_session(self, session_id: str) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            db.execute("PRAGMA foreign_keys=ON")
            row = db.execute(
                "SELECT id FROM research_chat_sessions WHERE id=?", (session_id,)
            ).fetchone()
            if row is None:
                raise WorkspaceError("对话会话不存在", 404)
            db.execute(
                "DELETE FROM research_chat_messages WHERE session_id=?", (session_id,)
            )
            db.execute("DELETE FROM research_chat_sessions WHERE id=?", (session_id,))
        return {"deleted": session_id}

    def list_messages(self, session_id: str) -> list[dict[str, Any]]:
        with self.workspace.connection() as db:
            sess = db.execute(
                "SELECT id FROM research_chat_sessions WHERE id=?", (session_id,)
            ).fetchone()
            if sess is None:
                if session_id == "default":
                    return []
                raise WorkspaceError("对话会话不存在", 404)
            rows = db.execute(
                "SELECT * FROM research_chat_messages WHERE session_id=? ORDER BY created_at ASC",
                (session_id,),
            ).fetchall()
        return [self._message_view(r) for r in rows]

    def _retrieve_context(
        self,
        query: str,
        scope_domain: str = "",
        *,
        limit: int = 7,
        public_only: bool = False,
    ) -> list[dict[str, Any]]:
        q = query.strip()
        if not q:
            return []
        dom_filter = scope_domain.strip()
        concepts = extract_concepts(q, limit=10)
        q_terms = [
            t.lower()
            for t in re.split(r"[\s,，。？?、；;：:（）()]+", q)
            if len(t) >= 2
        ]
        search_tokens = list(dict.fromkeys([*concepts, *q_terms]))[:12]

        with self.workspace.connection() as db:
            tables = {
                r[0]
                for r in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            pages_by_id = (
                _load_active_pages(db)
                if {"knowledge_pages", "knowledge_revisions"} <= tables
                else {}
            )
            pages_by_source: dict[str, dict[str, Any]] = {
                p["source_item_id"]: p
                for p in pages_by_id.values()
                if p.get("source_item_id")
            }

            fts_hits: dict[str, int] = {}
            matched_tokens: dict[str, list[str]] = {}
            dom_clause = f" AND {catalog.DOMAIN}" if dom_filter else ""
            dom_params = catalog.domain_args(dom_filter) if dom_filter else ()

            for tok in search_tokens[:8]:
                clean = re.sub(r'["\'\*\(\):^]+', " ", tok).strip()
                if len(clean) >= 3:
                    try:
                        rows = db.execute(
                            f"""SELECT item_search.item_id FROM item_search
                                JOIN items i ON i.id=item_search.item_id
                                {catalog.JOIN}
                                WHERE item_search MATCH ? AND {catalog.SCOPES['active']}{dom_clause}
                                LIMIT 80""",
                            (f'"{clean}"', *dom_params),
                        ).fetchall()
                        for idx, row in enumerate(rows):
                            iid = row["item_id"]
                            bonus = 0 if tok.lower() in _GENERIC_CONCEPTS else 20
                            rank = max(1, 80 - idx + bonus)
                            if rank > fts_hits.get(iid, 0):
                                fts_hits[iid] = rank
                            matched_tokens.setdefault(iid, [])
                            if tok not in matched_tokens[iid]:
                                matched_tokens[iid].append(tok)
                    except Exception:
                        pass
                elif len(clean) == 2:
                    try:
                        rows = db.execute(
                            f"""SELECT i.id AS item_id FROM items i
                                JOIN item_revisions ir ON ir.revision_id=i.revision_id
                                {catalog.JOIN}
                                WHERE {catalog.SCOPES['active']}{dom_clause}
                                  AND LOWER(ir.metadata) LIKE ?
                                ORDER BY i.updated_at DESC LIMIT 40""",
                            (*dom_params, f"%{clean.lower()}%"),
                        ).fetchall()
                        for idx, row in enumerate(rows):
                            iid = row["item_id"]
                            rank = max(1, 55 - idx)
                            if rank > fts_hits.get(iid, 0):
                                fts_hits[iid] = rank
                            matched_tokens.setdefault(iid, [])
                            if tok not in matched_tokens[iid]:
                                matched_tokens[iid].append(tok)
                    except Exception:
                        pass

            cand_items: dict[str, tuple[dict[str, Any], str]] = {}
            if fts_hits:
                ph = ",".join("?" for _ in fts_hits)
                for row in db.execute(
                    f"""SELECT ir.metadata, ir.text_hash FROM items i
                        JOIN item_revisions ir ON ir.revision_id=i.revision_id
                        {catalog.JOIN}
                        WHERE {catalog.SCOPES['active']} AND i.id IN ({ph})""",
                    list(fts_hits.keys()),
                ).fetchall():
                    meta = json.loads(row["metadata"])
                    if meta.get("status") not in ("withdrawn", "revoked", "deleted"):
                        cand_items[meta["id"]] = (meta, row["text_hash"])

            if dom_filter:
                for row in db.execute(
                    f"""SELECT ir.metadata, ir.text_hash FROM items i
                        JOIN item_revisions ir ON ir.revision_id=i.revision_id
                        {catalog.JOIN}
                        WHERE {catalog.SCOPES['active']} AND {catalog.DOMAIN}
                        ORDER BY i.updated_at DESC LIMIT 20""",
                    dom_params,
                ).fetchall():
                    meta = json.loads(row["metadata"])
                    if meta.get("status") not in ("withdrawn", "revoked", "deleted"):
                        cand_items.setdefault(meta["id"], (meta, row["text_hash"]))
            elif len(cand_items) < 12:
                for row in db.execute(
                    f"""SELECT ir.metadata, ir.text_hash FROM items i
                        JOIN item_revisions ir ON ir.revision_id=i.revision_id
                        {catalog.JOIN}
                        WHERE {catalog.SCOPES['active']}
                        ORDER BY i.updated_at DESC LIMIT 20"""
                ).fetchall():
                    meta = json.loads(row["metadata"])
                    if meta.get("status") not in ("withdrawn", "revoked", "deleted"):
                        cand_items.setdefault(meta["id"], (meta, row["text_hash"]))

            topics_map = catalog.load_item_topics_map(db)

        scored: list[dict[str, Any]] = []
        seen_keys: set[str] = set()

        for page in pages_by_id.values():
            if public_only and (page.get("visibility") or "local_only") != "public_source":
                continue
            sid = page.get("source_item_id") or ""
            p_topics = catalog.merge_topics(
                page.get("domain") or "",
                [*(page.get("topics") or []), *(topics_map.get(sid) or [])],
            )
            if dom_filter and dom_filter not in p_topics:
                continue
            title = page.get("title") or ""
            summary = f"{page.get('conditions', '')} {page.get('excerpt', '')}".strip()
            title_l = title.lower()
            hay_l = f"{title} {summary}".lower()
            title_hits = sum(
                1 for tok in search_tokens if tok in title_l and tok not in _GENERIC_CONCEPTS
            )
            body_hits = sum(1 for tok in search_tokens if tok in hay_l)
            fts_hit_cnt = len(matched_tokens.get(sid, []))
            score = (
                title_hits * 5.0
                + fts_hit_cnt * 2.2
                + body_hits * 1.4
                + (fts_hits.get(sid, 0) / 50.0)
                + (1.5 if page.get("trust_tier") == "human_verified" else 0.8)
            )
            if score < 1.8 and not dom_filter:
                continue
            seen_keys.add(f"knowledge_page:{page['id']}")
            scored.append(
                {
                    "score": score,
                    "target_type": "knowledge_page",
                    "id": page["id"],
                    "page_id": page["id"],
                    "revision_id": page.get("revision_id") or "",
                    "source_item_id": sid,
                    "title": title,
                    "domain": page.get("domain") or "未分类",
                    "trust_tier": page.get("trust_tier") or "human_verified",
                    "visibility": page.get("visibility") or "local_only",
                    "excerpt": summary or title,
                    "text_hash": cand_items[sid][1] if sid in cand_items else None,
                    "updated_at": page.get("updated_at") or "",
                }
            )

        for iid, (meta, text_hash) in cand_items.items():
            if iid in pages_by_source:
                continue
            if public_only and (meta.get("visibility") or "local_only") != "public_source":
                continue
            title = meta.get("title") or ""
            summary = meta.get("summary") or meta.get("excerpt") or ""
            title_l = title.lower()
            hay_l = f"{title} {summary}".lower()
            title_hits = sum(
                1 for tok in search_tokens if tok in title_l and tok not in _GENERIC_CONCEPTS
            )
            body_hits = sum(1 for tok in search_tokens if tok in hay_l)
            fts_hit_cnt = len(matched_tokens.get(iid, []))
            score = (
                title_hits * 5.0
                + fts_hit_cnt * 2.4
                + body_hits * 1.2
                + (fts_hits.get(iid, 0) / 50.0)
            )
            if score < 1.5 and not dom_filter:
                continue
            seen_keys.add(f"item:{iid}")
            scored.append(
                {
                    "score": score,
                    "target_type": "item",
                    "id": iid,
                    "page_id": "",
                    "source_item_id": iid,
                    "title": title,
                    "domain": meta.get("domain") or "未分类",
                    "trust_tier": meta.get("trust_tier") or "archived_vault",
                    "visibility": meta.get("visibility") or "local_only",
                    "excerpt": summary or title,
                    "text_hash": text_hash,
                    "updated_at": meta.get("updated_at") or "",
                }
            )

        scored.sort(key=lambda x: (x["score"], x["updated_at"]), reverse=True)
        picked: list[dict[str, Any]] = []
        seen_norm: set[str] = set()
        for doc in scored:
            nk = _norm_title_key(doc["title"])
            if nk and nk in seen_norm:
                continue
            if nk:
                seen_norm.add(nk)
            body_snippet = ""
            if doc["target_type"] == "knowledge_page":
                try:
                    detail = self.knowledge.get(doc["id"])
                    body_snippet = (detail.get("markdown") or "")[:2200]
                except Exception:
                    body_snippet = ""
            if not body_snippet and doc.get("text_hash"):
                try:
                    body_snippet = self.workspace.read_object(doc["text_hash"]).decode(
                        "utf-8", errors="ignore"
                    )[:2200]
                except WorkspaceError:
                    body_snippet = ""
            if not body_snippet:
                body_snippet = doc["excerpt"]
            doc["body_snippet"] = body_snippet
            picked.append(doc)
            if len(picked) >= limit:
                break
        return picked

    def send_message(
        self,
        session_id: str,
        *,
        text: str,
        scope_domain: str = "",
        model_uid: str = "",
        active_profile: dict[str, Any] | None = None,
        public_only: bool = False,
    ) -> dict[str, Any]:
        query = text.strip()
        if not query or len(query) > 4000:
            raise WorkspaceError("请输入不超过 4000 字符的提问内容", 422)
        clean_domain = (scope_domain or "").strip()[:120]
        ts = _now()

        with self.workspace.connection(write=True) as db:
            sess = db.execute(
                "SELECT * FROM research_chat_sessions WHERE id=?", (session_id,)
            ).fetchone()
            if sess is None:
                if session_id in ("default", "feishu-dm") or session_id.startswith("im:"):
                    db.execute(
                        "INSERT INTO research_chat_sessions(id,title,scope_domain,created_at,updated_at) VALUES (?,?,?,?,?)",
                        (session_id, query[:28], clean_domain, ts, ts),
                    )
                    sess = db.execute(
                        "SELECT * FROM research_chat_sessions WHERE id=?", (session_id,)
                    ).fetchone()
                else:
                    raise WorkspaceError("对话会话不存在", 404)

            history_rows = db.execute(
                "SELECT role, content FROM research_chat_messages WHERE session_id=? ORDER BY created_at ASC",
                (session_id,),
            ).fetchall()

        retrieved = self._retrieve_context(query, clean_domain, limit=7, public_only=public_only)
        citations = [
            {
                "index": idx + 1,
                "target_type": d["target_type"],
                "id": d["id"],
                "page_id": d["page_id"],
                "source_item_id": d["source_item_id"],
                "title": d["title"],
                "domain": d["domain"],
                "trust_tier": d["trust_tier"],
                "excerpt": (d.get("excerpt") or d["title"])[:220],
            }
            for idx, d in enumerate(retrieved)
        ]

        prof = (active_profile or {}).get("profile") or {}
        role_hint = str(prof.get("occupation") or prof.get("role") or "资深研发 / 科研人员").strip()
        domains_hint = clean_domain or "、".join(prof.get("domains") or []) or "全智库领域"

        if retrieved:
            evidence_block = "\n\n".join(
                f"[[{idx + 1}]] 《{d['title']}》（专栏：{d['domain']} · 层级：{d['trust_tier']}）\n"
                f"{d['body_snippet']}"
                for idx, d in enumerate(retrieved)
            )
            system_prompt = (
                f"你是 Mica 个人智库的智能助手，面向背景为【{role_hint}】（当前聚焦：{domains_hint}）的用户。\n"
                "回答规范：\n"
                "1. **智库优先、有据引用**：优先基于下方 `[[1]]..[[N]]` 智库原文作答，在引用到的论据或数据后紧跟 `[1]`、`[2]` 标明来源编号；\n"
                "2. **自由补充、边界清晰**：如果问题超出下方智库片段（例如通用技术概念、文本润色、方案讨论），可自然结合通用知识完整作答，但须区分哪些来自智库原文、哪些属于通用分析，严禁杜撰不存在的本地数据或引用编号；\n"
                "3. **工程师清晰表达**：保留英文核心技术术语原词，结论先行，结构清晰易读。\n\n"
                f"=== 智库召回证据（共 {len(retrieved)} 篇） ===\n{evidence_block[:14000]}"
            )
        else:
            system_prompt = (
                f"你是 Mica 个人智库的智能助手，面向背景为【{role_hint}】（当前聚焦：{domains_hint}）的用户。\n"
                "当前提问未命中本地智库文档，请直接进入自由对话模式：\n"
                "1. **直接自然作答**：充分发挥通用知识与推理能力，直接回答问题、讨论方案、润色文本或头脑风暴，不要生硬回复「现有智库证据未提及」；\n"
                "2. **严守诚实边界**：不要伪造 `[1]`、`[2]` 等智库引用编号，也不要编造本地文档中不存在的私人记录或实验数据；若用户明确在查个人本地资料而未命中，简短说明本地智库暂未收录即可；\n"
                "3. **工程师清晰表达**：保留英文核心技术术语原词，结论先行，简洁实用。"
            )

        messages = [
            {"role": r["role"], "content": r["content"]}
            for r in history_rows[-8:]
            if r["role"] in ("user", "assistant")
        ]
        messages.append({"role": "user", "content": query})
        has_local_only = any(d["visibility"] != "public_source" for d in retrieved)

        used_model = "local-retrieval"
        duration_ms = 0
        answer_text = ""

        try:
            res = self.settings.invoke_pool_model(
                app="reading",
                usage_app="chat",
                model_uid=model_uid,
                system=system_prompt,
                messages=messages,
                has_local_only=has_local_only,
            )
            answer_text = (res.get("reply") or "").strip()
            used_model = res.get("model_uid") or model_uid or "pool"
            duration_ms = int(res.get("duration_ms") or 0)
        except Exception as exc:
            if retrieved:
                lines = [
                    f"已为你从本地智库检索到 **{len(retrieved)}** 篇高相关资料（当前未启用可用大模型推理，原因：`{exc}`）：\n"
                ]
                for idx, d in enumerate(retrieved, 1):
                    snippet = (d.get("excerpt") or d.get("body_snippet") or "").strip()[:180]
                    lines.append(f"- **[{idx}] 《{d['title']}》**（{d['domain']}）：{snippet}")
                lines.append("\n> 点击上方任意引用胶囊可直达全文；在「设置 → 模型与预算」完成配置后即可开启多轮 AI 深度推理。")
                answer_text = "\n".join(lines)
            else:
                answer_text = f"当前模型服务暂不可用（`{exc}`），且本地智库暂未检索到直接匹配的文档片段。你可以切换顶部「直搜原文库」模式，或在「设置 → 模型与预算」检查模型配置。"

        ts_msg = _now()
        user_msg = {
            "id": _id(),
            "session_id": session_id,
            "role": "user",
            "content": query,
            "citations_json": "[]",
            "model": "",
            "duration_ms": 0,
            "created_at": ts,
        }
        assistant_msg = {
            "id": _id(),
            "session_id": session_id,
            "role": "assistant",
            "content": answer_text,
            "citations_json": _json(citations),
            "model": used_model,
            "duration_ms": duration_ms,
            "created_at": ts_msg,
        }

        with self.workspace.connection(write=True) as db:
            for m in (user_msg, assistant_msg):
                db.execute(
                    "INSERT INTO research_chat_messages VALUES (?,?,?,?,?,?,?,?)",
                    (
                        m["id"],
                        m["session_id"],
                        m["role"],
                        m["content"],
                        m["citations_json"],
                        m["model"],
                        m["duration_ms"],
                        m["created_at"],
                    ),
                )
            old_title = (sess["title"] or "").strip()
            new_title = (
                query[:28]
                if (not history_rows and (not old_title or old_title.startswith("新科研对话") or old_title.startswith("默认科研对话")))
                else old_title
            )
            db.execute(
                "UPDATE research_chat_sessions SET title=?, scope_domain=?, updated_at=? WHERE id=?",
                (new_title, clean_domain or sess["scope_domain"], ts_msg, session_id),
            )
            updated_sess = db.execute(
                """SELECT s.*, (
                       SELECT COUNT(*) FROM research_chat_messages m WHERE m.session_id=s.id
                   ) AS msg_count
                   FROM research_chat_sessions s WHERE s.id=?""",
                (session_id,),
            ).fetchone()

        if self.usage is not None:
            if not retrieved:
                self.usage.record_miss(origin="qa_miss", query=text, domain=scope_domain)
            else:
                for d in retrieved:
                    if d.get("target_type") == "knowledge_page":
                        target_id = d.get("page_id") or d["id"]
                        self.usage.record_event(
                            target_type="knowledge_page",
                            target_id=target_id,
                            release_id=d.get("revision_id") or target_id,
                            action="cited_in_answer",
                            actor="user",
                            visibility=d.get("visibility", "local_only"),
                        )

        return {
            "session": self._session_view(updated_sess, int(updated_sess["msg_count"] or 0)),
            "user_message": {
                **{k: v for k, v in user_msg.items() if k != "citations_json"},
                "citations": [],
            },
            "assistant_message": {
                **{k: v for k, v in assistant_msg.items() if k != "citations_json"},
                "citations": citations,
            },
        }
