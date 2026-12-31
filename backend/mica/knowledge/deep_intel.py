"""L4 专题与文档主动定向深挖引擎：围绕活跃专题与待补证缺口追索一手证据，无真增量则静默。"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Iterator
from datetime import datetime, timezone
from sqlite3 import Connection
from typing import Any, Callable, Literal, Sequence
from urllib.parse import quote

from mica.ingest.doc_extract import extract_pdf_structured
from mica.search.primitives import jaccard, title_tokens

from .cancellation import exclusive_task, check_cancelled
from .discovery_papers import download_arxiv_pdf_bytes, has_pdf_attachment
from .domain_policy import policy_for
from .search_providers import SearchProviders, source_search_enabled
from .source_recommendations import parse_model_object
from .sources import ArxivAdapter, MAX_EXTRA_KEYWORDS, fetch_pubmed_eutils, list_active_domain_branches, normalize_keywords, public_url
from .topic_column import read_scope
from .topic_column_prompts import CURATE, PLAN, research_prompt
from .usage import canonical_signal_url
from .workspace import WorkspaceError, WorkspaceStore, _id, _json, _now

LOGGER = logging.getLogger(__name__)
_FindingActionHook = Callable[[Connection, dict[str, Any]], None]

_TECH_TOKEN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9.+_-]{1,28}|[\u4e00-\u9fff]{2,}")
_STOP_WORDS = frozenset({
    "的", "与", "和", "及", "在", "中", "基于", "面向", "如何", "什么", "为什么",
    "分析", "研究", "对比", "评估", "探讨", "实现", "原理", "技术", "方案", "文档",
    "the", "and", "for", "with", "from", "that", "this", "what", "how", "why",
})
_IMPACTS = ("new_evidence", "gap_fill", "data_update", "counter_evidence")
_EVIDENCE_LEVELS = ("primary", "secondary")
_BIOMED_HINTS = re.compile(
    r"医|临床|病|药|肿瘤|基因|免疫|细胞|指南|外科|内科|护理|病理|影像|"
    r"(?<![a-z0-9])(?:clinical|medical|medicine|oncology|cardio|neuro|trial|pubmed|therapy|patient|diagnosis|nsclc|egfr|biomed|mri)(?![a-z0-9])",
    re.I,
)
_STEM_HINTS = re.compile(
    r"芯片|架构|互连|网络|算法|硬件|编译器|算力|协议|光电|"
    r"(?<![a-z0-9])(?:serdes|asic|switch|fpga|gpu|llm|kernel|compiler|photonics|cxl|hbm|arxiv)(?![a-z0-9])",
    re.I,
)


def _resolve_academic_engines(engine_pref: str, domain: str, title: str) -> set[str]:
    pref = (engine_pref or "auto").strip().lower()
    if pref == "pubmed":
        return {"pubmed"}
    if pref == "arxiv":
        return {"arxiv"}
    if pref == "both":
        return {"pubmed", "arxiv"}
    if pref == "none":
        return set()
    hay = f"{domain} {title}"
    is_med = bool(_BIOMED_HINTS.search(hay))
    is_stem = bool(_STEM_HINTS.search(hay))
    if is_med and is_stem:
        return {"pubmed", "arxiv"}
    if is_med:
        return {"pubmed"}
    if is_stem:
        return {"arxiv"}
    return set()


def _extract_terms(text: str) -> tuple[list[str], list[str]]:
    ascii_terms: list[str] = []
    zh_terms: list[str] = []
    seen: set[str] = set()
    for tok in _TECH_TOKEN.findall(text):
        low = tok.casefold()
        if low in _STOP_WORDS or low in seen or len(low) < 2:
            continue
        seen.add(low)
        (ascii_terms if tok.isascii() else zh_terms).append(tok)
    return ascii_terms, zh_terms


def _primary_terms(ascii_terms: list[str], zh_terms: list[str]) -> list[str]:
    return ascii_terms[:6] + zh_terms[:2]


def _format_query_pair(ascii_terms: list[str], zh_terms: list[str], fallback: str) -> tuple[str, str]:
    if not ascii_terms:
        return (" ".join(zh_terms[:5])[:150] or fallback[:80]).strip(), ""
    # 英文技术词 >= 2 时不混拼中文修辞短语，避免击沉英文一手报道召回；单词标题补 1 个中文锚词消歧
    web_terms = ascii_terms[:6] if len(ascii_terms) >= 2 else (ascii_terms[:1] + zh_terms[:1])
    q_search = " ".join(web_terms)[:150].strip()
    if len(ascii_terms) == 1:
        q_arxiv = f'all:"{ascii_terms[0]}"'
    else:
        ext = " OR ".join(f'all:"{t}"' for t in ascii_terms[1:4])
        q_arxiv = f'all:"{ascii_terms[0]}" AND ({ext})'
    arxiv_url = f"https://export.arxiv.org/api/query?search_query={quote(q_arxiv, safe='')}&sortBy=submittedDate&sortOrder=descending&max_results=8"
    return q_search, arxiv_url


def _intent_cfg(intent: str) -> tuple[str, str]:
    key = (intent or "").strip().lower()
    if key == "evidence":
        return ("evaluation benchmark case study limitation", "重点挖掘实证数据、案例复盘、适用边界与反例局限")
    if key == "latest":
        return (f"{datetime.now(timezone.utc).year} latest update release roadmap", "重点挖掘近期最新进展、版本/政策修订与关键数据刷新")
    if key == "debate":
        return ("comparison tradeoff criticism alternative", "重点挖掘反方质疑、路线分歧与替代方案对比")
    return ("", "")


def _build_public_queries(
    title: str, domain: str, gaps_text: str, extras: Sequence[str] = (), intent: str = "auto", context_hint: str = "",
) -> list[tuple[str, str]]:
    """仅抽取脱敏后的公开技术检索词，拆出主线、缺口与各子专题词查询；补充关键字原样各成一条（P01 边界）。"""
    a1, z1 = _extract_terms(f"{title} {context_hint} {domain}")
    pairs: list[tuple[str, str]] = []
    q1 = _format_query_pair(a1, z1, title)
    if q1[0] or q1[1]:
        pairs.append(q1)
    if gaps_text.strip():
        a2, z2 = _extract_terms(f"{gaps_text} {domain}")
        primary_set = {t.casefold() for t in (a1[:6] + z1[:2])}
        if any(t.casefold() not in primary_set for t in (a2[:4] + z2[:3])) or not pairs:
            q2 = _format_query_pair(a2, z2, gaps_text)
            if (q2[0] or q2[1]) and q2 not in pairs:
                pairs.append(q2)
    # 合并查询被首个英文词主导：子专题拆为纯英文双词组（保召回），arXiv 仍只认合并查询
    if len(a1) >= 2:
        existing_q = {q.casefold() for q, _ in pairs if q}
        for term in a1[1:5]:
            sub_q = f"{a1[0]} {term}"
            if sub_q.casefold() not in existing_q:
                existing_q.add(sub_q.casefold())
                pairs.append((sub_q, ""))
    intent_suffix, _ = _intent_cfg(intent)
    if intent_suffix and pairs and pairs[0][0]:
        intent_q = f"{pairs[0][0][:90]} {intent_suffix}"[:150].strip()
        if intent_q and all(q != intent_q for q, _ in pairs):
            pairs.append((intent_q, ""))
    # 补充关键字原样各成一条网页检索：排在基线查询之后，不与它们合并、也不挤占它们
    return pairs[:7] + [(k, "") for k in extras]


def branch_base_terms(name: str, domain: str) -> list[str]:
    """专题名自动得出的深挖关键字，与合并检索取词同一口径。"""
    return _primary_terms(*_extract_terms(f"{name} {domain}"))


_DEEP_INTEL_TABLE_SQL = """CREATE TABLE IF NOT EXISTS deep_intel_findings (
    id TEXT PRIMARY KEY,
    target_type TEXT NOT NULL CHECK (target_type IN ('branch', 'output', 'question')),
    target_id TEXT NOT NULL,
    target_title TEXT NOT NULL,
    domain TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    source TEXT NOT NULL,
    published_at TEXT,
    impact TEXT NOT NULL CHECK (impact IN ('new_evidence', 'gap_fill', 'data_update', 'counter_evidence')),
    evidence_level TEXT NOT NULL DEFAULT 'primary',
    key_params TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL,
    why_relevant TEXT NOT NULL,
    suggested_action TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'kept', 'dismissed')),
    kept_item_id TEXT NOT NULL DEFAULT '',
    detached_from_topic INTEGER NOT NULL DEFAULT 0,
    search_excerpt TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
)"""


class DeepIntelService:
    def __init__(
        self,
        workspace: WorkspaceStore,
        settings: Any,
        sources: Any,
        knowledge: Any,
    ):
        self.workspace = workspace
        self.settings = settings
        self.sources = sources
        self.knowledge = knowledge
        self._keep_locks: dict[str, threading.Lock] = {}  # 按条目 id 串行化暂存

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            existing = db.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='deep_intel_findings'"
            ).fetchone()
            if existing is None:
                db.execute(_DEEP_INTEL_TABLE_SQL)
            elif "'question'" not in existing["sql"] or "kept_item_id" not in existing["sql"]:
                db.execute("ALTER TABLE deep_intel_findings RENAME TO _deep_intel_findings_old")
                db.execute(_DEEP_INTEL_TABLE_SQL)
                db.execute(
                    """INSERT INTO deep_intel_findings
                       (id,target_type,target_id,target_title,domain,title,url,source,published_at,
                        impact,evidence_level,key_params,summary,why_relevant,suggested_action,status,kept_item_id,created_at)
                       SELECT id,target_type,target_id,target_title,domain,title,url,source,published_at,
                              impact,evidence_level,key_params,summary,why_relevant,suggested_action,status,'',created_at
                       FROM _deep_intel_findings_old"""
                )
                db.execute("DROP TABLE _deep_intel_findings_old")
            cols = {r["name"] for r in db.execute("PRAGMA table_info(deep_intel_findings)").fetchall()}
            if "search_excerpt" not in cols:
                db.execute("ALTER TABLE deep_intel_findings ADD COLUMN search_excerpt TEXT NOT NULL DEFAULT ''")
            if "detached_from_topic" not in cols:
                db.execute("ALTER TABLE deep_intel_findings ADD COLUMN detached_from_topic INTEGER NOT NULL DEFAULT 0")
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS deep_intel_dedup ON deep_intel_findings(target_type, target_id, url)"
            )

    def _web_search_available(self) -> bool:
        if not hasattr(self.settings, "workspace"):
            return True
        try:
            sp = SearchProviders(self.settings)
            cfg, _ = sp.raw()
        except Exception:
            return False
        if not source_search_enabled(cfg):
            return False
        provider = cfg.get("provider", "tavily")
        if provider == "tavily":
            return int(self.settings.get_tavily_pool_status().get("available_keys") or 0) > 0
        if provider == "brave":
            return bool(sp.key("brave", cfg["providers"]["brave"]))
        if provider == "searxng":
            return bool((cfg["providers"]["searxng"].get("endpoint") or "").strip())
        return False

    @staticmethod
    def _load_known_baseline(
        db: Connection, *, domain: str, baseline_page_id: str | None, query_hint: str, public_only: bool = False
    ) -> str:
        """精确抽取专题基线页与当前修订关键断言（上限 800 字，0 额外模型调用）。"""
        has_pages = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_pages'"
        ).fetchone()
        if not has_pages:
            return ""
        if baseline_page_id:
            p_row = db.execute(
                """SELECT p.id, p.revision_id, r.metadata
                   FROM knowledge_pages p JOIN knowledge_revisions r ON r.revision_id=p.revision_id
                   WHERE p.id=? AND p.status='active'""",
                (baseline_page_id,),
            ).fetchone()
            if p_row:
                meta = json.loads(p_row["metadata"])
                if public_only and meta.get("visibility") != "public_source":
                    return ""
                lines = [
                    f"基线页：{str(meta.get('title') or '')[:120]}",
                    f"摘要：{str(meta.get('excerpt') or '')[:240]}",
                ]
                has_claims = db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_claims'"
                ).fetchone()
                if has_claims:
                    claims = db.execute(
                        """SELECT assertion, qualifiers FROM knowledge_claims
                           WHERE page_id=? AND revision_id=? AND is_key=1 AND status='active'
                           LIMIT 4""",
                        (p_row["id"], p_row["revision_id"]),
                    ).fetchall()
                    for c in claims:
                        qual = f"（{c['qualifiers']}）" if c["qualifiers"] else ""
                        lines.append(f"- {c['assertion']}{qual}")
                return "\n".join(lines)[:800]

        if public_only:
            return ""
        q_toks = title_tokens(query_hint)
        scored: list[tuple[float, str, str]] = []
        rows = db.execute(
            """SELECT r.metadata FROM knowledge_pages p
               JOIN knowledge_revisions r ON r.revision_id=p.revision_id
               WHERE p.primary_topic=? AND p.status='active' ORDER BY r.seq DESC LIMIT 40""",
            (domain,),
        ).fetchall()
        for r in rows:
            meta = json.loads(r["metadata"])
            title = str(meta.get("title") or "").strip()
            excerpt = str(meta.get("excerpt") or "").strip()
            if not (title or excerpt):
                continue
            sim = jaccard(q_toks, title_tokens(f"{title} {excerpt}")) if q_toks else 0.0
            scored.append((sim, title, excerpt))
        scored.sort(key=lambda item: item[0], reverse=True)
        return "\n".join(f"- {t[:100]}：{ex[:200]}" for _, t, ex in scored[:2])[:800]

    def _target_context(
        self, target_type: Literal["branch", "output", "question"], target_id: str, extra_gaps: str = "",
        audit_queries: list[str] | None = None, audit_revision: str = "",
    ) -> dict[str, Any]:
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            existing_urls = {
                canonical_signal_url(r["url"]) or r["url"]
                for r in db.execute(
                    """SELECT url FROM deep_intel_findings WHERE target_type=? AND target_id=?
                       AND (target_type!='output' OR search_excerpt!='' OR status='dismissed')""",
                    (target_type, target_id),
                ).fetchall()
            }
            if target_type == "branch":
                row = db.execute("SELECT * FROM domain_branches WHERE id=?", (target_id,)).fetchone()
                if row is None:
                    raise WorkspaceError("专题分支不存在", 404)
                if "archived_at" in row.keys() and row["archived_at"]:
                    raise WorkspaceError("已归档专题已停用定向深挖，请先恢复追踪", 409)
                scope = read_scope(db, target_id, str(row["column_name"] or "") if "column_name" in row.keys() else "")
                if scope and (scope["private"] or scope["stale"]):
                    raise WorkspaceError("该专题仅可库内研究" if scope["private"] else "专题依据已变化，请核对原件", 403 if scope["private"] else 409)
                has_q = db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_questions'"
                ).fetchone()
                q_rows = (
                    db.execute(
                        """SELECT json_extract(metadata, '$.public_query') AS pq,
                                  json_extract(metadata, '$.keyword') AS kw
                           FROM knowledge_questions
                           WHERE json_extract(metadata, '$.domain') = ?
                             AND json_extract(metadata, '$.status') IN ('open', 'candidate', 'active')
                             AND COALESCE(json_extract(metadata, '$.public_query_confirmed'), 0) = 1
                           ORDER BY json_extract(metadata, '$.updated_at') DESC
                           LIMIT 4""",
                        (row["domain"],),
                    ).fetchall()
                    if has_q and scope is None
                    else []
                )
                pub_gaps = [str(r["pq"] or r["kw"] or "").strip() for r in q_rows]
                gaps = " ".join(pub_gaps).strip()
                known_baseline = self._load_known_baseline(
                    db,
                    domain=row["domain"],
                    baseline_page_id=row["baseline_page_id"],
                    query_hint=f"{row['name']} {gaps}",
                    public_only=scope is not None,
                ) if scope is None or row["baseline_page_id"] else ""
                if scope:
                    known_baseline = "\n".join(filter(None, [known_baseline, *(
                        f"{d['title']}（库内提炼）：{d['quote']}" for d in scope["evidence"]
                    )]))[:1200]
                cols = row.keys()
                return {
                    "target_type": "branch",
                    "target_id": target_id,
                    "title": row["name"],
                    "domain": row["domain"],
                    "column_name": str(row["column_name"] or "").strip() if "column_name" in cols else "",
                    "subtopic_title": str(row["subtopic_title"] or "").strip() if "subtopic_title" in cols else "",
                    "question": scope["angle"] if scope else row["name"],
                    "research_scope": scope,
                    "gaps": gaps,
                    "extra_keywords": json.loads(row["keywords"] or "[]"),
                    "known_baseline": known_baseline,
                    "existing_urls": existing_urls,
                }

            if target_type == "question":
                q_row = db.execute("SELECT metadata FROM knowledge_questions WHERE id=?", (target_id,)).fetchone()
                if q_row is None:
                    raise WorkspaceError("追踪问题不存在", 404)
                q = json.loads(q_row["metadata"])
                if q.get("status") == "suggested" or not (q.get("public_query_confirmed") or q.get("origin") == "user"):
                    raise WorkspaceError("请先确认脱敏公开检索词后再发起定向深挖", 422)
                pub_q = str(q.get("public_query") or q.get("keyword") or "").strip()
                if not pub_q:
                    raise WorkspaceError("缺少脱敏公开检索词", 422)
                dom = str(q.get("domain") or "").strip()
                gaps = pub_q
                active_base = list_active_domain_branches(db, domain=dom, has_baseline=True, limit=1) if dom else []
                known_baseline = self._load_known_baseline(
                    db,
                    domain=dom,
                    baseline_page_id=active_base[0]["baseline_page_id"] if active_base else None,
                    query_hint=gaps,
                )
                return {
                    "target_type": "question",
                    "target_id": target_id,
                    "title": pub_q[:120],
                    "domain": dom,
                    "question": pub_q[:200],
                    "gaps": gaps,
                    "known_baseline": known_baseline,
                    "existing_urls": existing_urls,
                }

            out_row = db.execute("SELECT * FROM outputs WHERE id=?", (target_id,)).fetchone()
            if out_row is None:
                raise WorkspaceError("目标文稿不存在", 404)
            metadata = json.loads(self.workspace._output(db, target_id)["metadata"])
            domain = self.workspace.output_policy_domain(db, metadata)
            # 公开检索只接受脱敏查询，不把审计原句或正文发送给搜索服务。
            focus_gap = extra_gaps.strip()
            if audit_queries:
                if audit_revision and audit_revision != out_row["revision_id"]:
                    raise WorkspaceError("文稿已变更，请重新审计", 409)
                groups = [[q.strip() for q in query.split(";") if q.strip()] for query in audit_queries]
                terms = groups[0][:MAX_EXTRA_KEYWORDS] if len(groups) == 1 else [g[0] for g in groups if g]
                if not terms:
                    raise WorkspaceError("审计未提供有效的公开检索词", 422)
                keywords = list(dict.fromkeys(terms))
                question, gaps = " · ".join(audit_queries), " ".join(audit_queries)
            else:
                try:
                    brief = json.loads(out_row["brief_json"] or "{}")
                except (ValueError, IndexError):
                    brief = {}
                row = db.execute(
                    "SELECT object_hash FROM studio_audits WHERE output_id=? AND revision_id=? ORDER BY rowid DESC LIMIT 1",
                    (target_id, out_row["revision_id"]),
                ).fetchone()
                try:
                    audit = json.loads(self.workspace.read_object(row[0])) if row else {}
                    queries = [g.get("suggested_query") for g in audit.get("missing_evidence") or [] if isinstance(g, dict)]
                except (WorkspaceError, ValueError, TypeError, AttributeError) as exc:
                    LOGGER.warning("文稿 %s 的审计不可读，继续按契约检索: %s", target_id, exc)
                    queries = []
                gaps = " ".join(str(q) for q in [focus_gap, brief.get("falsifier_and_gaps"), *queries] if q)
                question = focus_gap or str(brief.get("question") or metadata["title"])
                keywords = [focus_gap[:120]] if focus_gap else []
            known_baseline = self._load_known_baseline(
                db, domain=domain, baseline_page_id=None, query_hint=f"{metadata['title']} {gaps}"
            )
            return {
                "target_type": "output",
                "target_id": target_id,
                "title": metadata["title"],
                "domain": domain,
                "question": question,
                "gaps": gaps,
                "focus_gap": focus_gap,
                "extra_keywords": keywords,
                "known_baseline": known_baseline,
                "existing_urls": existing_urls,
            }

    def _plan_public_queries(
        self, ctx: dict[str, Any], *, intent: str, model_uid: str, enabled: dict[str, Any], recheck=None
    ) -> list[str]:
        """用轻量 LLM 将专题/绑定专栏展开为标准代号与正交英文检索词（严守 P01：绝不传 known_baseline）。"""
        if not enabled:
            return []
        try:
            reply = self.settings.invoke_pool_model(
                app="research",
                usage_app="research",
                model_uid=model_uid if model_uid in enabled else "",
                strict_model=False,
                validate_reply=lambda raw: parse_model_object(raw, queries=list),
                system=research_prompt(
                    PLAN + "\n最多输出 4 条精短的查询。严格输出 JSON 对象：{\"queries\": [\"...\"]}",
                    (ctx.get("research_scope") or {}).get("research_use", ""), "plan",
                ),
                messages=[{
                    "role": "user",
                    "content": _json({
                        "target_title": ctx["title"][:160],
                        "domain": ctx["domain"][:80],
                        "column_name": str(ctx.get("column_name") or "")[:80],
                        "subtopic_title": str(ctx.get("subtopic_title") or "")[:120],
                        "gaps": ctx["gaps"][:200],
                        "extra_keywords": (ctx.get("extra_keywords") or [])[:8],
                        "intent": intent,
                        "year": datetime.now(timezone.utc).year,
                    }),
                }],
                **({"before_send": recheck} if recheck else {}),
            )
            parsed = reply.get("validated") or parse_model_object(reply["reply"], queries=list)
            raw_qs = parsed.get("queries") if isinstance(parsed, dict) else []
        except Exception:
            return []
        out: list[str] = []
        seen: set[str] = set()
        for item in raw_qs if isinstance(raw_qs, list) else []:
            q = " ".join(str(item or "").split())[:120].strip()
            if len(q) >= 2 and q.casefold() not in seen:
                seen.add(q.casefold())
                out.append(q)
                if len(out) >= 4:
                    break
        return out

    @exclusive_task(lambda self, **kwargs: (kwargs["target_type"], kwargs["target_id"]))
    def hunt_stream(
        self,
        *,
        target_type: Literal["branch", "output", "question"],
        target_id: str,
        model_uid: str = "",
        extra_gaps: str = "",
        intent: str = "auto",
        audit_queries: list[str] | None = None,
        audit_revision: str = "",
    ) -> Iterator[dict[str, Any]]:
        check_cancelled()
        ctx = self._target_context(target_type, target_id, extra_gaps, audit_queries, audit_revision)
        scope = ctx.get("research_scope")
        research_use = (scope or {}).get("research_use", "")

        def recheck(db):
            if not scope:
                return
            branch = db.execute("SELECT * FROM domain_branches WHERE id=?", (target_id,)).fetchone()
            if (not branch or branch["archived_at"] or branch["column_name"] != ctx["column_name"]
                    or json.loads(branch["keywords"] or "[]") != ctx["extra_keywords"]
                    or read_scope(db, target_id, branch["column_name"]) != scope):
                raise WorkspaceError("专题或原件已变化，请重新开始深挖", 409)
        dp = policy_for(self.settings.get_domain_prompts(), ctx["domain"])
        policy = dp.get("policy") if isinstance(dp.get("policy"), dict) else {}
        deep_rubric = str((dp.get("prompts") or {}).get("deep_intel") or "").strip()
        engines = _resolve_academic_engines(str(policy.get("academic_engine") or "auto"), ctx["domain"], ctx["title"])
        web_ready = self._web_search_available()

        if not web_ready and not engines:
            yield {
                "type": "done",
                "status": "no_channel",
                "target_type": target_type,
                "target_id": target_id,
                "found": 0,
                "items": [],
                "queries_used": [],
                "message": "当前分支偏向工程/产业动态且未启用联网搜索，请在「设置 → 模型与费用」配置联网搜索，或在领域策略中指定学术引擎",
            }
            return

        pool = self.settings.get_model_pool()
        enabled = {
            m["uid"]: m for m in pool["models"] if m.get("enabled") and m.get("api_key_configured")
        }
        extras = list(ctx.get("extra_keywords") or [])
        context_hint = f"{ctx.get('column_name') or ''} {ctx.get('subtopic_title') or ''}".strip()
        base_head = _build_public_queries(
            ctx["title"], ctx["domain"], ctx["gaps"], (), intent=intent, context_hint=context_hint,
        )
        planned = self._plan_public_queries(
            ctx, intent=intent, model_uid=model_uid, enabled=enabled, **({"recheck": recheck} if scope else {}),
        ) if web_ready else []
        merged_base: list[tuple[str, str]] = []
        seen_q: set[str] = set()
        for q, au in [*base_head[:1], *((pq, "") for pq in planned), *base_head[1:]]:
            key = q.casefold()
            if q and key in seen_q:
                continue
            if q:
                seen_q.add(key)
            merged_base.append((q, au))
        query_pairs = [] if audit_queries else merged_base[:7]
        for keyword in extras:
            arxiv_url = _format_query_pair(*_extract_terms(keyword), keyword)[1] if (research_use or audit_queries) and "arxiv" in engines else ""
            if arxiv_url and any(url == arxiv_url for _, url in query_pairs):
                arxiv_url = ""
            query_pairs.append((keyword, arxiv_url))
        if audit_queries:
            query_pairs.extend(pair for pair in merged_base[:7] if pair[0] not in extras)
        channels = [
            *(["公开检索"] if web_ready else []),
            *(["PubMed"] if "pubmed" in engines else []),
            *(["arXiv"] if "arxiv" in engines else []),
        ]
        total_steps = sum(
            int(bool(web_ready and q_s)) + int(bool("pubmed" in engines and q_s)) + int(bool("arxiv" in engines and a_u))
            for q_s, a_u in query_pairs
        )
        yield {
            "type": "plan",
            "target_type": target_type,
            "target_id": target_id,
            "target_title": ctx["title"],
            "domain": ctx["domain"],
            "focus_gap": ctx.get("focus_gap") or "",
            "channels": channels,
            "queries": [q for q, _ in query_pairs if q],
            "total_steps": total_steps,
        }

        queries_used: list[str] = []
        existing_urls: set[str] = set(ctx["existing_urls"])
        candidates_by_url: dict[str, dict[str, Any]] = {}
        title_idx: list[tuple[set[str], str]] = []
        successful_steps = 0
        step_idx = 0

        def _add_hit(title: str, raw_url: str, source: str, published_at: Any, excerpt: str, rank: int = 0) -> None:
            try:
                link = public_url(raw_url.strip())
            except WorkspaceError:
                return
            canon = canonical_signal_url(link) or link
            if canon in existing_urls:
                return
            ttoks = title_tokens(title)
            if canon not in candidates_by_url:
                canon = next((url for tokens, url in title_idx if jaccard(ttoks, tokens) >= 0.8), canon)
            if existing := candidates_by_url.get(canon):
                existing["hit_count"] += 1
                if research_use:
                    existing["rank"] = min(existing["rank"], rank)
                return
            candidates_by_url[canon] = {
                "title": title.strip()[:240],
                "url": canon,
                "source": source,
                "published_at": published_at or None,
                "excerpt": excerpt.strip()[:1000],
                "hit_count": 1,
                "rank": rank,
            }
            title_idx.append((ttoks, canon))

        def _run_channel(channel: str, query_label: str, audit_key: str, fetcher: Callable[[], None]) -> dict[str, Any]:
            nonlocal step_idx, successful_steps
            check_cancelled()
            if scope:
                with self.workspace.connection() as db:
                    db.execute("BEGIN")
                    recheck(db)
            before = len(candidates_by_url)
            queries_used.append(audit_key)
            success = False
            try:
                fetcher()
                success = True
                successful_steps += 1
            except Exception as exc:
                LOGGER.warning("DeepIntel %s 检索失败: %s", channel, exc)
            check_cancelled()
            step_idx += 1
            return {
                "type": "search_step", "index": step_idx, "total": total_steps, "channel": channel,
                "query": query_label, "success": success, "added": len(candidates_by_url) - before, "total_candidates": len(candidates_by_url),
            }

        def _fetch_web(q: str, topic: str = "general") -> None:
            res = self.settings.search_query(
                q, topic=topic, search_depth="basic", legacy_source=True, purpose="deep",
            )
            for rank, item in enumerate(res.get("results") or []):
                _add_hit(
                    str(item.get("title") or ""), str(item.get("url") or ""),
                    "公开检索", item.get("published_date"), str(item.get("content") or ""), rank,
                )

        def _fetch_pubmed(q: str) -> None:
            for rank, item in enumerate(fetch_pubmed_eutils(q, max_results=6)):
                _add_hit(
                    str(item.get("title") or ""), str(item.get("url") or ""),
                    str(item.get("source") or "PubMed"), item.get("published_at"), str(item.get("excerpt") or ""),
                    rank if research_use else 0,
                )

        def _fetch_arxiv(url: str) -> None:
            for rank, item in enumerate(ArxivAdapter().fetch(url)[:6]):
                _add_hit(
                    str(item.get("title") or ""), str(item.get("url") or ""),
                    "arXiv", item.get("published_at"), str(item.get("excerpt") or ""), rank if research_use else 0,
                )

        news_budget = 2 if (intent or "").strip().lower() == "latest" else 0
        for q_search, arxiv_url in query_pairs:
            if web_ready and q_search:
                web_topic = "news" if news_budget > 0 else "general"
                if news_budget > 0:
                    news_budget -= 1
                yield _run_channel("公开检索", q_search, q_search, lambda q=q_search, t=web_topic: _fetch_web(q, t))
            if "pubmed" in engines and q_search:
                yield _run_channel("PubMed", q_search, f"pubmed:{q_search}", lambda q=q_search: _fetch_pubmed(q))
            if "arxiv" in engines and arxiv_url:
                yield _run_channel("arXiv", q_search or "arXiv", arxiv_url, lambda u=arxiv_url: _fetch_arxiv(u))

        if step_idx and not successful_steps:
            raise WorkspaceError("所有检索渠道均失败，请稍后重试", 502)
        raw_hits = sorted(candidates_by_url.values(), key=lambda h: (
            (h["rank"], -h["hit_count"]) if research_use else (-h["hit_count"], h["rank"])
        ))
        if not raw_hits:
            yield {
                "type": "done",
                "status": "no_delta",
                "target_type": target_type,
                "target_id": target_id,
                "found": 0,
                "scanned_candidates": 0,
                "items": [],
                "queries_used": queries_used,
                "message": "未检索到新公开资料，静默跳过",
            }
            return

        check_cancelled()
        yield {
            "type": "curate_start",
            "candidate_count": len(raw_hits[:24]),
            "total_candidates": len(raw_hits),
            "mode": "model" if enabled else "rules",
        }
        curated: list[dict[str, Any]] = []
        if enabled:
            try:
                _, intent_note = _intent_cfg(intent)
                rubric_block = (
                    (f"\n本领域深挖口径：{deep_rubric}" if deep_rubric else "")
                    + (f"\n本次深挖意图：{intent_note}" if intent_note else "")
                )
                # 上限随查询数放宽；摘录截短，提示词体积与原先 10 条全文时相当
                shortlist = [
                    {**{k: h[k] for k in ("title", "url", "source", "published_at")}, "excerpt": h["excerpt"][:300]}
                    for h in raw_hits[:24]
                ]
                reply = self.settings.invoke_pool_model(
                    app="research",
                    usage_app="research",
                    model_uid=model_uid if model_uid in enabled else "",
                    strict_model=False,
                    validate_reply=lambda raw: parse_model_object(raw, items=list),
                    system=(
                        "你是个人 AI 智库的高级专业情报分析师（I4 专题定向深挖）。坚持严苛去重与宁缺毋滥原则。\n"
                        "仅按给定检索目标筛选，只有主题相似、对象或测试口径不同不能认定填补缺口。\n"
                        "只保留对目标核心问题或待补证缺口有**实质推进**的新证据，对照 known_baseline 已覆盖结论或常识科普/营销报道一律丢弃，若无真增量必须返回 {\"items\": []}，绝不凑数！\n"
                        "仅保留推翻/修正基线的 counter_evidence、刷新指标的 data_update、填补 gaps_to_verify 的 gap_fill 与一手 new_evidence。"
                        f"\n{research_prompt(CURATE, research_use, 'curate')}\n"
                        f"{rubric_block}\n"
                        "输出严格 JSON 对象：{\"items\": [{\"url\": \"原样保留\", \"title\": \"精准中文标题\", \"source\": \"来源名\", "
                        "\"published_at\": \"YYYY-MM-DD或空\", \"impact\": \"new_evidence|gap_fill|data_update|counter_evidence\", "
                        "\"evidence_level\": \"primary|secondary\", \"key_params\": \"关键量化参数、样本口径或适用边界\", "
                        "\"summary\": \"1-2句实质核心发现\", \"why_relevant\": \"1句精准关联说明\", \"suggested_action\": \"可执行补证或研判建议\"}]}"
                    ),
                    messages=[
                        {
                            "role": "user",
                            "content": _json(
                                {
                                    "target_title": ctx["title"],
                                    "domain": ctx["domain"],
                                    "core_question": ctx["question"][:200],
                                    "gaps_to_verify": scope["test"] if scope else ctx["gaps"][:300],
                                    **({"public_goal": scope["public_goal"]} if scope and scope.get("public_goal") else {}),
                                    "extra_keywords": extras,
                                    "known_baseline": ctx["known_baseline"],
                                    "candidates": shortlist,
                                }
                            ),
                        }
                    ],
                    **({"before_send": recheck} if scope else {}),
                )
                parsed = reply.get("validated") or parse_model_object(reply["reply"], items=list)
                raw_items = parsed.get("items") if isinstance(parsed, dict) else []
                by_url = {hit["url"]: hit for hit in shortlist}
                for entry in (raw_items if isinstance(raw_items, list) else [])[:6]:
                    if not isinstance(entry, dict):
                        continue
                    raw_u = str(entry.get("url") or "").strip()
                    url = raw_u if raw_u in by_url else (canonical_signal_url(raw_u) or raw_u)
                    if url not in by_url:
                        continue
                    orig = by_url[url]
                    params = str(entry.get("key_params") or "").strip()
                    if research_use and not (
                        isinstance(entry.get("key_params"), str) and 0 < len(params) <= 180
                        and " ".join(params.split()) in " ".join(orig["excerpt"].split())
                        and all(isinstance(entry.get(k), str) and entry[k].strip() for k in ("why_relevant", "suggested_action"))
                    ):
                        continue
                    impact = str(entry.get("impact") or "new_evidence").strip()
                    if impact not in _IMPACTS:
                        impact = "new_evidence"
                    ev_level = str(entry.get("evidence_level") or ("secondary" if research_use or target_type == "output" else "primary")).strip()
                    if ev_level not in _EVIDENCE_LEVELS:
                        ev_level = "secondary"
                    curated.append(
                        {
                            "title": str(entry.get("title") or orig["title"])[:200],
                            "url": url,
                            "source": str(entry.get("source") or orig["source"])[:80],
                            "published_at": entry.get("published_at") or orig["published_at"],
                            "impact": impact,
                            "evidence_level": ev_level,
                            "key_params": params[:180],
                            "summary": str(entry.get("summary") or orig["excerpt"][:240])[:500],
                            "why_relevant": str(entry.get("why_relevant") or "命中当前专题跟踪焦点")[:240],
                            "suggested_action": str(entry.get("suggested_action") or "核对一手原文参数后纳入专题智库")[:240],
                        }
                    )
            except Exception:
                if scope:
                    raise
                LOGGER.warning("DeepIntel 模型精筛失败，切回规则兜底")
                curated = self._fallback_filter(raw_hits, ctx)
        else:
            if scope:
                raise WorkspaceError("专题补证需要可用模型判断检索结果，请检查模型配置", 409)
            curated = self._fallback_filter(raw_hits, ctx)

        if not curated:
            yield {
                "type": "done",
                "status": "no_delta",
                "target_type": target_type,
                "target_id": target_id,
                "found": 0,
                "scanned_candidates": len(raw_hits),
                "items": [],
                "queries_used": queries_used,
                "message": "本轮检索无实质增量或未通过严苛过滤，已静默跳过",
            }
            return

        saved_items: list[dict[str, Any]] = []
        ts = _now()
        with self.workspace.connection(write=True) as db:
            recheck(db)
            for item in curated:
                fid = _id()
                changed = db.execute(
                    """INSERT OR IGNORE INTO deep_intel_findings
                       (id,target_type,target_id,target_title,domain,title,url,source,published_at,
                        impact,evidence_level,key_params,summary,why_relevant,suggested_action,status,created_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'new',?)""",
                    (
                        fid,
                        target_type,
                        target_id,
                        ctx["title"],
                        ctx["domain"],
                        item["title"],
                        item["url"],
                        item["source"],
                        item["published_at"],
                        item["impact"],
                        item["evidence_level"],
                        item["key_params"],
                        item["summary"],
                        item["why_relevant"],
                        item["suggested_action"],
                        ts,
                    ),
                ).rowcount
                if target_type == "output":
                    excerpt = candidates_by_url[item["url"]]["excerpt"]
                    row = db.execute(
                        """UPDATE deep_intel_findings SET search_excerpt=? WHERE target_type='output'
                           AND target_id=? AND url=? AND status!='dismissed' AND search_excerpt='' AND ?!=''
                           RETURNING id""", (excerpt, target_id, item["url"], excerpt),
                    ).fetchone()
                    if row:
                        changed, fid = True, row["id"]
                if changed:
                    row = db.execute("SELECT * FROM deep_intel_findings WHERE id=?", (fid,)).fetchone()
                    if row:
                        saved_items.append(dict(row))
        for saved in saved_items:
            yield {"type": "finding", "finding": saved}
        yield {
            "type": "done",
            "status": "found" if saved_items else "no_delta",
            "target_type": target_type,
            "target_id": target_id,
            "found": len(saved_items),
            "scanned_candidates": len(raw_hits),
            "items": saved_items,
            "queries_used": queries_used,
            "message": f"已筛出 {len(saved_items)} 条待核对的增量线索" if saved_items else "本轮检索无实质增量或未通过严苛过滤，已静默跳过",
        }

    def hunt(
        self,
        *,
        target_type: Literal["branch", "output", "question"],
        target_id: str,
        model_uid: str = "",
        extra_gaps: str = "",
        intent: str = "auto",
    ) -> dict[str, Any]:
        final: dict[str, Any] = {}
        for ev in self.hunt_stream(
            target_type=target_type, target_id=target_id, model_uid=model_uid, extra_gaps=extra_gaps, intent=intent
        ):
            if ev.get("type") == "done":
                final = {k: v for k, v in ev.items() if k != "type"}
        return final

    @staticmethod
    def _fallback_filter(raw_hits: list[dict[str, Any]], ctx: dict[str, Any]) -> list[dict[str, Any]]:
        key_terms = [
            t.casefold()
            for t in _TECH_TOKEN.findall(f"{ctx['title']} {ctx['gaps']} {' '.join(ctx.get('extra_keywords') or [])}")
            if t.casefold() not in _STOP_WORDS and len(t) >= 2
        ]
        scored: list[tuple[int, dict[str, Any]]] = []
        for h in raw_hits:
            txt = f"{h['title']} {h['excerpt']}".casefold()
            hits = sum(1 for t in key_terms if t in txt)
            has_num = bool(
                re.search(
                    r"\d+(?:\.\d+)?\s*(?:%|倍|x|例|患者|mg|ml|mmhg|ms|ns|gb|tb|g|t|w|bit|pJ)|"
                    r"(?:p\s*[<≤=]|n\s*=|\bhr\b|\bor\b|\bci\b|\bos\b|\bpfs\b|\bauc\b)",
                    txt,
                    re.I,
                )
            )
            is_acad = h["source"] == "arXiv" or h["source"].startswith("PubMed")
            if hits >= 1 and (has_num or is_acad):
                scored.append((hits + (2 if is_acad else 0), h))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        out: list[dict[str, Any]] = []
        for _, h in scored[:3]:
            out.append(
                {
                    "title": h["title"],
                    "url": h["url"],
                    "source": h["source"],
                    "published_at": h["published_at"],
                    "impact": "new_evidence",
                    "evidence_level": "primary" if h["source"] == "arXiv" else "secondary",
                    "key_params": "",
                    "summary": h["excerpt"][:280] or h["title"],
                    "why_relevant": f"命中专题关键词（{ctx['title'][:36]}）",
                    "suggested_action": "打开一手来源核对细节并归入专题智库",
                }
            )
        return out

    @staticmethod
    def _has_reading_captures(db: Connection) -> bool:
        return db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='reading_source_captures'"
        ).fetchone() is not None

    def finding_stats(self, target_type: str = "branch") -> dict[str, dict[str, Any]]:
        with self.workspace.connection() as db:
            rows = db.execute(
                "SELECT target_id, COUNT(*) AS cnt, "
                "SUM(CASE WHEN status='new' THEN 1 ELSE 0 END) AS unkept, "
                "MAX(created_at) AS latest_at FROM deep_intel_findings "
                "WHERE target_type=? AND status!='dismissed' AND COALESCE(detached_from_topic, 0)=0 "
                "GROUP BY target_id",
                (target_type,),
            ).fetchall()
        return {
            str(r["target_id"]): {
                "finding_count": int(r["cnt"] or 0),
                "unkept_count": int(r["unkept"] or 0),
                "latest_finding_at": str(r["latest_at"] or ""),
            }
            for r in rows
        }

    def list_findings(
        self, *, target_type: str = "", target_id: str = "", status: str = "",
        exclude_dismissed: bool = False, limit: int = 80,
    ) -> list[dict[str, Any]]:
        clauses = ["COALESCE(detached_from_topic, 0)=0"]
        params: list[Any] = []
        if target_type:
            types = [t.strip() for t in target_type.split(",") if t.strip()]
            if len(types) == 1:
                clauses.append("target_type=?")
                params.append(types[0])
            elif types:
                clauses.append(f"target_type IN ({','.join('?' for _ in types)})")
                params.extend(types)
        if target_id:
            clauses.append("target_id=?")
            params.append(target_id)
        if status:
            clauses.append("status=?")
            params.append(status)
        elif exclude_dismissed:
            clauses.append("status!='dismissed'")
        limit_sql = f" LIMIT {int(limit)}" if limit > 0 else ""
        sql = f"SELECT * FROM deep_intel_findings WHERE {' AND '.join(clauses)} ORDER BY created_at DESC{limit_sql}"
        from mica.knowledge.reading_sources import _normalized_origin
        with self.workspace.connection() as db:
            rows = db.execute(sql, params).fetchall()
            norm_urls = list({u for r in rows if (u := _normalized_origin(str(r["url"] or "")))})
            captured_origins: set[str] = set()
            if norm_urls and self._has_reading_captures(db):
                ph = ",".join("?" for _ in norm_urls)
                captured_origins = {
                    str(r["origin"])
                    for r in db.execute(
                        f"SELECT DISTINCT c.origin FROM reading_source_captures c "
                        f"JOIN reading_source_revisions r ON r.id=c.source_id "
                        f"WHERE r.coverage='full_text' AND c.origin IN ({ph})",
                        norm_urls,
                    ).fetchall()
                }
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            norm = _normalized_origin(str(d.get("url") or ""))
            d["has_original"] = bool(
                d.get("status") == "kept"
                or has_pdf_attachment(str(d.get("url") or ""))
                or (norm and norm in captured_origins)
            )
            out.append(d)
        return out

    def keep_finding(
        self, finding_id: str, *, topics: list[str] | None = None, on_action: _FindingActionHook | None = None,
        domain_hint: str = "", require_original: bool = False,
    ) -> dict[str, Any]:
        # 同条目暂存串行化（dict.setdefault 原子，无需保护锁）：并发双击/超时重试只下载一次、只记一次用量
        with self._keep_locks.setdefault(finding_id, threading.Lock()):
            return self._keep_finding(
                finding_id, topics=topics, on_action=on_action, domain_hint=domain_hint,
                require_original=require_original,
            )

    def _keep_finding(
        self,
        finding_id: str,
        *,
        topics: list[str] | None = None,
        on_action: _FindingActionHook | None = None,
        domain_hint: str = "",
        require_original: bool = False,
    ) -> dict[str, Any]:
        def result(item: dict[str, Any], *, already_kept: bool) -> dict[str, Any]:
            return {
                "item": item,
                "finding_id": finding_id,
                "kept_item_id": item["id"],
                "status": "kept",
                "target_type": finding["target_type"],
                "target_id": finding["target_id"],
                "domain": finding["domain"],
                "already_kept": already_kept,
            }

        with self.workspace.connection() as db:
            row = db.execute("SELECT * FROM deep_intel_findings WHERE id=?", (finding_id,)).fetchone()
            if row is None:
                raise WorkspaceError("深挖条目不存在", 404)
            finding = dict(row)
            kept = None
            if finding["status"] == "kept" and finding["kept_item_id"]:
                try:
                    kept = json.loads(self.workspace._item(db, finding["kept_item_id"])["metadata"])
                except WorkspaceError:
                    pass  # 已暂存的资料已被删除：照常重新入库
        if kept is not None:
            if topics and kept.get("topics") != topics:
                kept = self.workspace.update_item_topics(kept["id"], topics=topics, domain=domain_hint)  # 超时后改专题重试：补挂到已有资料
            return result(kept, already_kept=True)
        text = "\n".join(
            (
                f"专题主动深挖证据（{finding['impact']} · {finding['evidence_level']}）。",
                f"关联专题/文稿：{finding['target_title']}",
                finding["title"],
                finding["url"],
                "发布日期：" + (finding["published_at"] or "未提供"),
                ("关键参数：" + finding["key_params"]) if finding["key_params"] else "",
                "",
                finding["summary"],
                "",
                "关联判断：" + finding["why_relevant"],
                ("建议动作：" + finding["suggested_action"]) if finding["suggested_action"] else "",
            )
        ).strip()

        filename = f"deep-intel-{finding_id}.txt"
        media_type = "text/plain"
        data = text.encode("utf-8")
        body_text = text
        origin = "signal_snapshot"
        extraction = None
        from mica.knowledge.reading_sources import ReadingSources, _normalized_origin
        norm_url = _normalized_origin(str(finding.get("url") or ""))
        captured_text = ""
        if norm_url:
            with self.workspace.connection() as db:
                if self._has_reading_captures(db):
                    captured_src = ReadingSources._captured_by_origin(db, norm_url, "", match_full_text=True)
                    if captured_src is not None and captured_src.coverage == "full_text":
                        captured_text = self.workspace.read_object(captured_src.text_hash).decode("utf-8", errors="replace").strip()
        if captured_text:
            body_text, data, origin = captured_text, captured_text.encode("utf-8"), "external_readonly"
        elif has_pdf_attachment(finding["url"]):
            try:
                pdf_bytes, pdf_name = download_arxiv_pdf_bytes(finding["url"], finding["title"])
                extracted = extract_pdf_structured(pdf_bytes)
                filename, media_type, data = pdf_name, "application/pdf", pdf_bytes
                body_text, extraction = extracted.text, extracted.metadata
                origin = "external_readonly"
            except Exception as exc:
                if require_original:
                    raise WorkspaceError("PDF 原件取回失败，请先点击「取回原文」在阅读器中获取后再存入智库", 409) from exc
                LOGGER.warning("DeepIntel PDF 原件下载失败，降级暂存摘要快照")
        elif require_original:
            raise WorkspaceError("请先点击「取回原文」在阅读器中取回原文后再存入智库", 409)
        elif finding.get("url"):
            try:
                from mica.knowledge import web_capture
                page = web_capture.capture(finding["url"], title=finding["title"], budget=12.0)
                captured = (page.text or "").strip()[:200_000]
                if len(captured) >= 200:
                    body_text, data, origin = captured, captured.encode("utf-8"), "external_readonly"
            except Exception as exc:
                LOGGER.warning("DeepIntel 网页正文抓取失败，降级暂存摘要快照: %s", exc)

        def mark_kept(db, imported_item):
            db.execute(
                "UPDATE deep_intel_findings SET status='kept', kept_item_id=? WHERE id=?",
                (imported_item["id"], finding_id),
            )
            if on_action is not None:
                on_action(db, finding)

        item = self.workspace.import_item(
            filename=filename,
            title=finding["title"],
            domain=(domain_hint or "").strip() or finding["domain"],
            media_type=media_type,
            data=data,
            text=body_text,
            origin=origin,
            origin_url=finding["url"],
            visibility="public_source",
            topics=topics,
            on_imported=mark_kept,
            extraction=extraction,
        )
        return result(item, already_kept=False)

    def dismiss_finding(self, finding_id: str, *, on_action: _FindingActionHook | None = None) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            row = db.execute(
                "SELECT id, target_type, target_id, domain, title, summary, target_title, url, status, kept_item_id "
                "FROM deep_intel_findings WHERE id=?",
                (finding_id,),
            ).fetchone()
            if row is None:
                raise WorkspaceError("深挖条目不存在", 404)
            payload = {
                "finding_id": finding_id,
                "target_type": row["target_type"],
                "target_id": row["target_id"],
                "domain": row["domain"],
                "title": row["title"],
                "summary": row["summary"],
                "target_title": row["target_title"],
                "url": row["url"],
            }
            if row["status"] == "kept":
                # 已入智库的证据：仅从本专题证据链剥离，不删除智库原件，也不触发负向品味反馈
                db.execute("UPDATE deep_intel_findings SET detached_from_topic=1 WHERE id=?", (finding_id,))
                return {**payload, "status": "kept", "detached": True, "kept_item_id": row["kept_item_id"]}
            db.execute("UPDATE deep_intel_findings SET status='dismissed' WHERE id=?", (finding_id,))
            if on_action is not None:
                on_action(db, dict(row))
        return {**payload, "status": "dismissed", "detached": False}
