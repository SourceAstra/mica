"""L4 专题与文档主动定向深挖引擎：围绕活跃专题与待补证缺口追索一手证据，无真增量则静默。"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Literal

from urllib.parse import quote

from .domain_policy import policy_for
from .source_recommendations import parse_json_block
from .sources import ArxivAdapter, _https_get, public_url
from .workspace import WorkspaceError, WorkspaceStore, _id, _json, _now

LOGGER = logging.getLogger(__name__)

_TECH_TOKEN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9.+_-]{1,28}|[\u4e00-\u9fff]{2,8}")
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
    return {"arxiv"}


def _fetch_pubmed(query: str, max_results: int = 6) -> list[dict[str, Any]]:
    """通过官方 NCBI E-utilities 检索 PubMed 生物医学一手文献（复用安全 HTTPS 边界）。"""
    q = (query or "").strip()
    if not q:
        return []
    search_url = (
        f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
        f"?db=pubmed&retmode=json&sort=pub+date&retmax={max(1, min(max_results, 10))}&term={quote(q)}"
    )
    body, _ = _https_get(search_url, "application/json", deadline_seconds=12, check_dns=True)
    data = json.loads(body.decode("utf-8", errors="replace"))
    idlist = [str(x).strip() for x in ((data.get("esearchresult") or {}).get("idlist") or []) if str(x).strip()]
    if not idlist:
        return []
    summary_url = (
        f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"
        f"?db=pubmed&retmode=json&id={','.join(idlist[:max_results])}"
    )
    sum_body, _ = _https_get(summary_url, "application/json", deadline_seconds=12, check_dns=True)
    sum_data = json.loads(sum_body.decode("utf-8", errors="replace")).get("result") or {}
    out: list[dict[str, Any]] = []
    for pmid in idlist[:max_results]:
        item = sum_data.get(pmid)
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip().rstrip(".")
        if not title:
            continue
        journal = str(item.get("fulljournalname") or item.get("source") or "PubMed").strip()
        pubdate = str(item.get("pubdate") or "").strip() or None
        authors = ", ".join(
            str(a.get("name") or "") for a in (item.get("authors") or [])[:4] if isinstance(a, dict) and a.get("name")
        )
        link = public_url(f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/")
        excerpt = f"期刊：{journal}｜作者：{authors or '未列明'}｜PMID：{pmid}"
        out.append(
            {
                "title": title[:240],
                "url": link,
                "source": f"PubMed · {journal[:30]}",
                "published_at": pubdate,
                "excerpt": excerpt[:600],
            }
        )
    return out


def _build_public_queries(title: str, domain: str, gaps_text: str) -> tuple[str, str]:
    """仅抽取脱敏后的公开技术检索词，严格遵守 P01 隐私边界（不泄露任何私有正文）。"""
    raw = f"{title} {gaps_text} {domain}"
    ascii_terms: list[str] = []
    zh_terms: list[str] = []
    seen: set[str] = set()
    for tok in _TECH_TOKEN.findall(raw):
        low = tok.casefold()
        if low in _STOP_WORDS or low in seen or len(low) < 2:
            continue
        seen.add(low)
        if tok.isascii():
            ascii_terms.append(tok)
        else:
            zh_terms.append(tok)
    if ascii_terms:
        q_search = " ".join((ascii_terms[:6] + zh_terms[:2]))[:150]
        q_arxiv = " AND ".join(f'all:"{t}"' for t in ascii_terms[:3])
        arxiv_url = (
            f"https://export.arxiv.org/api/query?search_query={q_arxiv}&sortBy=submittedDate&sortOrder=descending&max_results=8"
            if q_arxiv
            else ""
        )
    else:
        q_search = " ".join(zh_terms[:5])[:150] or title[:80]
        arxiv_url = ""
    return q_search.strip(), arxiv_url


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

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS deep_intel_findings (
                    id TEXT PRIMARY KEY,
                    target_type TEXT NOT NULL CHECK (target_type IN ('branch', 'output')),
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
                    created_at TEXT NOT NULL
                )"""
            )
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS deep_intel_dedup ON deep_intel_findings(target_type, target_id, url)"
            )

    def _target_context(
        self, target_type: Literal["branch", "output"], target_id: str, extra_gaps: str
    ) -> dict[str, Any]:
        with self.workspace.connection() as db:
            existing_urls = {
                r["url"]
                for r in db.execute(
                    "SELECT url FROM deep_intel_findings WHERE target_type=? AND target_id=?",
                    (target_type, target_id),
                ).fetchall()
            }
            if target_type == "branch":
                row = db.execute("SELECT * FROM domain_branches WHERE id=?", (target_id,)).fetchone()
                if row is None:
                    raise WorkspaceError("专题分支不存在", 404)
                q_rows = db.execute(
                    """SELECT question_text FROM knowledge_questions
                       WHERE domain=? AND demand_state IN ('active','open')
                       ORDER BY updated_at DESC LIMIT 4""",
                    (row["domain"],),
                ).fetchall()
                gaps = " ".join([extra_gaps] + [r["question_text"] for r in q_rows]).strip()
                return {
                    "target_type": "branch",
                    "target_id": target_id,
                    "title": row["name"],
                    "domain": row["domain"],
                    "question": row["name"],
                    "gaps": gaps,
                    "existing_urls": existing_urls,
                }

            out_row = db.execute("SELECT * FROM outputs WHERE id=?", (target_id,)).fetchone()
            if out_row is None:
                raise WorkspaceError("目标文稿不存在", 404)
            metadata = json.loads(self.workspace._output(db, target_id)["metadata"])
            domain = self.workspace.output_policy_domain(db, metadata)
            brief_raw = out_row["brief_json"] if "brief_json" in out_row.keys() else "{}"
            try:
                brief = json.loads(brief_raw or "{}")
            except ValueError:
                brief = {}
            audit_gaps: list[str] = []
            audit_row = db.execute(
                "SELECT object_hash FROM studio_audits WHERE output_id=? AND revision_id=? ORDER BY rowid DESC LIMIT 1",
                (target_id, out_row["revision_id"]),
            ).fetchone()
            if audit_row:
                try:
                    audit_doc = json.loads(self.workspace.read_object(audit_row[0]).decode("utf-8"))
                    for me in audit_doc.get("missing_evidence") or []:
                        if isinstance(me, dict) and (me.get("suggested_query") or me.get("gap")):
                            audit_gaps.append(str(me.get("suggested_query") or me.get("gap")))
                except Exception:
                    pass
            # P01：仅读取公开检索安全字段（title/question/falsifier_and_gaps/suggested_query），绝不读取 local_only 正文
            gaps = " ".join(
                [extra_gaps, str(brief.get("falsifier_and_gaps") or ""), *audit_gaps]
            ).strip()
            return {
                "target_type": "output",
                "target_id": target_id,
                "title": metadata["title"],
                "domain": domain,
                "question": str(brief.get("question") or metadata["title"]),
                "gaps": gaps,
                "existing_urls": existing_urls,
            }

    def hunt(
        self,
        *,
        target_type: Literal["branch", "output"],
        target_id: str,
        extra_gaps: str = "",
        model_uid: str = "",
    ) -> dict[str, Any]:
        ctx = self._target_context(target_type, target_id, extra_gaps)
        q_search, arxiv_url = _build_public_queries(ctx["title"], ctx["domain"], ctx["gaps"])
        dp = policy_for(self.settings.get_domain_prompts(), ctx["domain"])
        policy = dp.get("policy") if isinstance(dp.get("policy"), dict) else {}
        deep_rubric = str((dp.get("prompts") or {}).get("deep_intel") or "").strip()
        engines = _resolve_academic_engines(str(policy.get("academic_engine") or "auto"), ctx["domain"], ctx["title"])

        queries_used: list[str] = []
        raw_hits: list[dict[str, Any]] = []
        seen_urls: set[str] = set(ctx["existing_urls"])

        if q_search:
            queries_used.append(q_search)
            try:
                res = self.settings.search_query(
                    q_search,
                    topic="general",
                    search_depth="basic",
                    legacy_source=True,
                    purpose="deep",
                )
                for item in res.get("results") or []:
                    try:
                        link = public_url(str(item.get("url") or "").strip())
                    except WorkspaceError:
                        continue
                    if link in seen_urls:
                        continue
                    seen_urls.add(link)
                    raw_hits.append(
                        {
                            "title": str(item.get("title") or "").strip()[:240],
                            "url": link,
                            "source": "公开检索",
                            "published_at": item.get("published_date") or None,
                            "excerpt": str(item.get("content") or "").strip()[:1000],
                        }
                    )
            except WorkspaceError:
                pass
            except Exception:
                LOGGER.warning("DeepIntel 公开搜索失败，继续尝试学术源")

        if "pubmed" in engines and q_search:
            queries_used.append(f"pubmed:{q_search}")
            try:
                for item in _fetch_pubmed(q_search, max_results=6):
                    if item["url"] in seen_urls:
                        continue
                    seen_urls.add(item["url"])
                    raw_hits.append(item)
            except Exception:
                LOGGER.warning("DeepIntel PubMed 检索失败")

        if "arxiv" in engines and arxiv_url:
            queries_used.append(arxiv_url)
            try:
                arxiv_entries = ArxivAdapter().fetch(arxiv_url)
                for item in arxiv_entries[:6]:
                    try:
                        link = public_url(str(item.get("url") or "").strip())
                    except WorkspaceError:
                        continue
                    if link in seen_urls:
                        continue
                    seen_urls.add(link)
                    raw_hits.append(
                        {
                            "title": str(item.get("title") or "").strip()[:240],
                            "url": link,
                            "source": "arXiv",
                            "published_at": item.get("published_at") or None,
                            "excerpt": str(item.get("excerpt") or "").strip()[:1000],
                        }
                    )
            except Exception:
                LOGGER.warning("DeepIntel arXiv 检索失败")

        if not raw_hits:
            return {
                "status": "no_delta",
                "target_type": target_type,
                "target_id": target_id,
                "found": 0,
                "items": [],
                "queries_used": queries_used,
                "message": "未检索到新公开资料，静默跳过",
            }

        pool = self.settings.get_model_pool()
        enabled = {
            m["uid"]: m for m in pool["models"] if m.get("enabled") and m.get("api_key_configured")
        }
        chosen_uid = (
            model_uid
            if model_uid in enabled
            else (pool.get("active_model_uid") if pool.get("active_model_uid") in enabled else next(iter(enabled), ""))
        )

        curated: list[dict[str, Any]] = []
        if chosen_uid:
            try:
                rubric_block = f"\n本领域深挖口径：{deep_rubric}" if deep_rubric else ""
                reply = self.settings.invoke_pool_model(
                    app="writing",
                    usage_app="research",
                    model_uid=chosen_uid,
                    strict_model=False,
                    system=(
                        "你是个人 AI 智库的高级专业情报分析师（I4 专题定向深挖）。坚持严苛去重与宁缺毋滥原则。\n"
                        "只保留对目标核心问题或待补证缺口有**实质推进**的新证据，若候选都是常识科普、营销报道或与核心缺口无关，必须返回 {\"items\": []}，绝不凑数！"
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
                                    "gaps_to_verify": ctx["gaps"][:300],
                                    "candidates": raw_hits[:10],
                                }
                            ),
                        }
                    ],
                )
                parsed = parse_json_block(reply["reply"])
                raw_items = parsed.get("items") if isinstance(parsed, dict) else []
                by_url = {h["url"]: h for h in raw_hits}
                for entry in (raw_items if isinstance(raw_items, list) else [])[:6]:
                    if not isinstance(entry, dict):
                        continue
                    url = str(entry.get("url") or "").strip()
                    if url not in by_url:
                        continue
                    orig = by_url[url]
                    impact = str(entry.get("impact") or "new_evidence").strip()
                    if impact not in _IMPACTS:
                        impact = "new_evidence"
                    ev_level = str(entry.get("evidence_level") or "primary").strip()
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
                            "key_params": str(entry.get("key_params") or "")[:180],
                            "summary": str(entry.get("summary") or orig["excerpt"][:240])[:500],
                            "why_relevant": str(entry.get("why_relevant") or "命中当前专题跟踪焦点")[:240],
                            "suggested_action": str(entry.get("suggested_action") or "核对一手原文参数后纳入专题智库")[:240],
                        }
                    )
            except Exception:
                LOGGER.warning("DeepIntel 模型精筛失败，切回规则兜底")
                curated = self._fallback_filter(raw_hits, ctx)
        else:
            curated = self._fallback_filter(raw_hits, ctx)

        if not curated:
            return {
                "status": "no_delta",
                "target_type": target_type,
                "target_id": target_id,
                "found": 0,
                "items": [],
                "queries_used": queries_used,
                "message": "本轮检索无实质增量或未通过严苛过滤，已静默跳过",
            }

        saved_items: list[dict[str, Any]] = []
        ts = _now()
        with self.workspace.connection(write=True) as db:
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
                if changed:
                    row = db.execute("SELECT * FROM deep_intel_findings WHERE id=?", (fid,)).fetchone()
                    if row:
                        saved_items.append(dict(row))
        return {
            "status": "found" if saved_items else "no_delta",
            "target_type": target_type,
            "target_id": target_id,
            "found": len(saved_items),
            "items": saved_items,
            "queries_used": queries_used,
        }

    @staticmethod
    def _fallback_filter(raw_hits: list[dict[str, Any]], ctx: dict[str, Any]) -> list[dict[str, Any]]:
        key_terms = [
            t.casefold()
            for t in _TECH_TOKEN.findall(f"{ctx['title']} {ctx['gaps']}")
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

    def hunt_featured_branches(self, *, max_branches: int = 3) -> dict[str, Any]:
        with self.workspace.connection() as db:
            locked = db.execute(
                "SELECT id, name FROM domain_branches WHERE locked=1 ORDER BY created_at ASC LIMIT ?",
                (max_branches,),
            ).fetchall()
            targets = locked or db.execute(
                "SELECT id, name FROM domain_branches ORDER BY created_at DESC LIMIT ?",
                (min(2, max_branches),),
            ).fetchall()
        results = []
        total_found = 0
        for row in targets:
            res = self.hunt(target_type="branch", target_id=row["id"])
            total_found += res.get("found", 0)
            results.append({"branch_id": row["id"], "branch_name": row["name"], **res})
        return {"scanned": len(targets), "total_found": total_found, "results": results}

    def list_findings(
        self, *, target_type: str = "", target_id: str = "", status: str = ""
    ) -> list[dict[str, Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if target_type:
            clauses.append("target_type=?")
            params.append(target_type)
        if target_id:
            clauses.append("target_id=?")
            params.append(target_id)
        if status:
            clauses.append("status=?")
            params.append(status)
        sql = f"SELECT * FROM deep_intel_findings WHERE {' AND '.join(clauses)} ORDER BY created_at DESC LIMIT 80"
        with self.workspace.connection() as db:
            rows = db.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def keep_finding(self, finding_id: str, *, topics: list[str] | None = None) -> dict[str, Any]:
        with self.workspace.connection() as db:
            row = db.execute("SELECT * FROM deep_intel_findings WHERE id=?", (finding_id,)).fetchone()
            if row is None:
                raise WorkspaceError("深挖条目不存在", 404)
            finding = dict(row)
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

        def mark_kept(db, _item):
            db.execute("UPDATE deep_intel_findings SET status='kept' WHERE id=?", (finding_id,))

        item = self.workspace.import_item(
            filename=f"deep-intel-{finding_id}.txt",
            title=finding["title"],
            domain=finding["domain"],
            media_type="text/plain",
            data=text.encode("utf-8"),
            text=text,
            origin="signal_snapshot",
            origin_url=finding["url"],
            visibility="public_source",
            topics=topics,
            on_imported=mark_kept,
        )
        return {"item": item, "finding_id": finding_id, "status": "kept", "domain": finding["domain"]}

    def dismiss_finding(self, finding_id: str) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            row = db.execute(
                "SELECT id, domain, title, summary, target_title, url FROM deep_intel_findings WHERE id=?",
                (finding_id,),
            ).fetchone()
            if row is None:
                raise WorkspaceError("深挖条目不存在", 404)
            db.execute(
                "UPDATE deep_intel_findings SET status='dismissed' WHERE id=?",
                (finding_id,),
            )
        return {
            "finding_id": finding_id,
            "status": "dismissed",
            "domain": row["domain"],
            "title": row["title"],
            "summary": row["summary"],
            "target_title": row["target_title"],
            "url": row["url"],
        }
