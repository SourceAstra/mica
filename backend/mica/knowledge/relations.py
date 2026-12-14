"""统一智库视图（SSOT）、全库强关联推荐引擎与专业领域主题聚簇。"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from mica.knowledge.taste import extract_concepts
from mica.knowledge import material_catalog as catalog
from mica.knowledge.usage import canonical_article_key
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore


from mica.search.pipeline import get_search_runtime
from mica.search.port import RetrievalFilter
from mica.search.primitives import (
    GENERIC_CONCEPTS as _GENERIC_CONCEPTS,
    jaccard as _jaccard,
    norm_title_key as _norm_title_key,
    title_tokens as _title_tokens,
)


def _fmt_concept(c: str) -> str:
    return c.upper() if c.isascii() and len(c) <= 6 else c


def _load_active_pages(db: Any) -> dict[str, dict[str, Any]]:
    rows = db.execute(
        """SELECT kr.metadata FROM knowledge_pages kp
           JOIN knowledge_revisions kr ON kr.revision_id=kp.revision_id
           WHERE kp.status IN ('active','disputed')
             AND (COALESCE(json_extract(kr.metadata,'$.source_item_id'),'')='' OR EXISTS (
                 SELECT 1 FROM items i JOIN item_revisions ir ON ir.revision_id=i.revision_id
                 WHERE i.id=json_extract(kr.metadata,'$.source_item_id')
                   AND COALESCE(json_extract(ir.metadata,'$.status'),'') NOT IN ('withdrawn','revoked','deleted')
                   AND NOT COALESCE(json_extract(ir.metadata,'$.withdrawn'),0)))
           ORDER BY kr.seq DESC"""
    ).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        meta = json.loads(r["metadata"])
        out[meta["id"]] = meta
    return out


def related_documents(
    workspace: WorkspaceStore,
    knowledge: Any,
    *,
    target_type: str = "",
    target_id: str = "",
    query: str = "",
    domain: str = "",
    limit: int = 8,
) -> list[dict[str, Any]]:
    """全库强关联推荐（严格 5-10 篇封顶、强门槛宁缺毋滥，委托至检索微内核）。"""
    limit = max(1, min(10, int(limit or 8)))
    dom = (domain or "").strip()
    rt = get_search_runtime(workspace)
    rt.coordinator.ensure_indexed()
    flt = RetrievalFilter(domains=(dom,) if dom else (), scope="active")

    results: list[dict[str, Any]] = []
    tid = (target_id or "").strip()
    ttype = (target_type or "").strip()
    q_clean = (query or "").strip()

    if tid:
        work_key = tid
        if ttype == "knowledge_page":
            with rt.catalog.connection() as idx_db:
                row = idx_db.execute(
                    "SELECT work_key FROM indexed_docs WHERE doc_key=?", (f"page:{tid}",)
                ).fetchone()
                if row:
                    work_key = str(row["work_key"])
                else:
                    work_key = f"page:{tid}"
        rel_res = rt.pipeline.related_works(work_key, flt, limit=limit)
        for rw in rel_res.hits:
            shared = list(rw.shared_concepts[:6])
            if shared:
                reason = f"强概念共现：{'、'.join(_fmt_concept(c) for c in shared[:3])}"
            elif rw.relation_kind == "counter_evidence":
                reason = "反证/对照视角"
            elif rw.relation_kind == "cross_domain":
                reason = "跨专题强关联"
            else:
                reason = "高相关主题沉淀"
            results.append(
                {
                    "id": rw.source_id,
                    "target_type": rw.source_type,
                    "source_item_id": rw.work_key if not rw.work_key.startswith("page:") else "",
                    "title": rw.title,
                    "domain": rw.domain or "未分类",
                    "summary": (rw.summary or "")[:280],
                    "trust_tier": rw.trust_tier or "archived_vault",
                    "visibility": rw.visibility or "local_only",
                    "score": round(rw.score, 2),
                    "relation_kind": rw.relation_kind,
                    "shared_concepts": shared,
                    "evidence_sections": list(rw.evidence_sections[:2]),
                    "reason": reason,
                    "updated_at": rw.updated_at or "",
                }
            )
    elif q_clean:
        doc_res = rt.pipeline.search_docs(q_clean, flt, limit=limit)
        for cand in doc_res.hits:
            m = cand.meta
            sid = str(m.get("source_id") or "")
            stype = str(m.get("source_type") or "item")
            src_item_id = str(m.get("source_item_id") or (sid if stype == "item" else ""))
            results.append(
                {
                    "id": sid,
                    "target_type": stype,
                    "source_item_id": src_item_id,
                    "title": str(m.get("title") or ""),
                    "domain": str(m.get("primary_domain") or m.get("domain") or "未分类"),
                    "summary": str(m.get("summary") or "")[:280],
                    "trust_tier": str(m.get("trust_tier") or "archived_vault"),
                    "visibility": str(m.get("visibility") or "local_only"),
                    "score": round(cand.score, 2),
                    "relation_kind": "same_topic",
                    "shared_concepts": [],
                    "evidence_sections": [],
                    "reason": "语义词法高相关匹配",
                    "updated_at": str(m.get("updated_at") or ""),
                }
            )

    if results:
        sids = sorted({str(r.get("source_item_id") or "") for r in results if r.get("source_item_id")})
        url_by_sid: dict[str, str] = {}
        if sids:
            ph = ",".join("?" for _ in sids)
            with workspace.connection() as db:
                try:
                    for row in db.execute(
                        f"SELECT i.id, json_extract(ir.metadata, '$.origin_url') AS origin_url "
                        f"FROM items i JOIN item_revisions ir ON ir.revision_id = i.revision_id "
                        f"WHERE i.id IN ({ph})",
                        sids,
                    ).fetchall():
                        u = str(row["origin_url"] or "").strip()
                        if u:
                            url_by_sid[str(row["id"])] = u
                except Exception:
                    pass
        for r in results:
            u = url_by_sid.get(str(r.get("source_item_id") or ""), "")
            if u:
                r["origin_url"] = u
    return results


def unified_library(
    workspace: WorkspaceStore,
    knowledge: Any,
    usage: Any,
    *,
    domain: str = "",
    query: str = "",
    tier: str = "all",
    scope: str = "active",
    offset: int = 0,
    limit: int = 40,
) -> dict[str, Any]:
    """统一智库资产列表（SSOT）：融合 L2/L3 认知资产与全部入库研究资料。"""
    offset = max(0, int(offset or 0))
    limit = max(1, min(200, int(limit or 40)))
    q_clean = query.strip()
    if scope not in catalog.SCOPES:
        raise WorkspaceError("资料范围无效", 400)

    with workspace.connection() as db:
        pages_by_id = _load_active_pages(db)
        covered_items = {
            p["source_item_id"] for p in pages_by_id.values() if p.get("source_item_id")
        }
        fts_matched_ids: set[str] | None = None
        search_rank: dict[str, int] = {}
        if q_clean:
            try:
                rt = get_search_runtime(workspace)
                rt.coordinator.ensure_indexed()
                doc_res = rt.pipeline.search_docs(
                    q_clean,
                    RetrievalFilter(domains=(domain.strip(),) if domain.strip() else (), scope=scope),
                    limit=240,
                )
                # 保留命中名次：转集合会丢弃检索内核的相关性排序
                for pos, cand in enumerate(doc_res.hits):
                    keys = (cand.meta.get("source_item_id"), cand.meta.get("source_id"))
                    for key in keys:
                        if key:
                            search_rank.setdefault(str(key), pos)
                fts_matched_ids = set(search_rank)
            except Exception as exc:
                from . import runlog
                runlog.log("SEARCH", "library", "metadata_only", error=type(exc).__name__)
                fts_matched_ids = None

        raw_item_rows = db.execute(
            f"""SELECT ir.metadata, i.group_id, {catalog.COLUMNS} FROM items i
               JOIN item_revisions ir ON ir.revision_id=i.revision_id
               {catalog.JOIN}
               WHERE {catalog.SCOPES[scope]} AND (?='' OR {catalog.DOMAIN})
               ORDER BY i.updated_at DESC, i.id""",
            (domain.strip(), *catalog.domain_args(domain.strip())),
        ).fetchall()
        item_group_map = {
            json.loads(row["metadata"])["id"]: (
                row["group_id"] if "group_id" in row.keys() else ""
            )
            for row in raw_item_rows
        }
        item_url_map = {
            m["id"]: m["origin_url"]
            for row in raw_item_rows
            for m in (json.loads(row["metadata"]),)
            if m.get("origin_url")
        }
        missing_url_ids = [sid for sid in covered_items if sid not in item_url_map]
        if missing_url_ids:
            placeholders = ",".join("?" for _ in missing_url_ids)
            for r in db.execute(
                f"SELECT i.id, ir.metadata FROM items i JOIN item_revisions ir ON ir.revision_id=i.revision_id WHERE i.id IN ({placeholders})",
                missing_url_ids,
            ).fetchall():
                url = json.loads(r["metadata"]).get("origin_url") or ""
                if url:
                    item_url_map[r["id"]] = url
        domain_item_ids = {
            row["id"] for row in db.execute(
                f"SELECT i.id FROM items i WHERE {catalog.DOMAIN}",
                catalog.domain_args(domain.strip()),
            )
        } if domain.strip() else set()
        topics_map = catalog.load_item_topics_map(db)

    page_ids = list(pages_by_id.keys())
    usage_map = usage.page_usage_map(page_ids) if page_ids else {}

    all_docs: list[dict[str, Any]] = []
    for p in (pages_by_id.values() if scope != "archived" else ()):
        p_topics = catalog.merge_topics(
            p.get("domain") or "",
            [*(p.get("topics") or []), *(topics_map.get(p.get("source_item_id") or "") or [])],
        )
        if domain.strip() and domain.strip() not in p_topics and p.get("source_item_id") not in domain_item_ids:
            continue
        all_docs.append(
            {
                "id": p["id"],
                "target_type": "knowledge_page",
                "source_item_id": p.get("source_item_id"),
                "revision_id": p.get("revision_id"),
                "title": p["title"],
                "domain": p.get("domain") or "未分类",
                "topics": p_topics or ["未分类"],
                "summary": p.get("conditions") or p.get("excerpt") or "",
                "status": p.get("status") or "active",
                "trust_tier": p.get("trust_tier") or "human_verified",
                "visibility": p.get("visibility") or "local_only",
                "origin_url": item_url_map.get(p.get("source_item_id") or "")
                or (p.get("source_family_id") if str(p.get("source_family_id") or "").startswith(("http://", "https://")) else ""),
                "usage": usage_map.get(p["id"], {"output_count": 0, "answer_count": 0, "mcp_count": 0}),
                "updated_at": p.get("updated_at") or "",
                "group_id": item_group_map.get(p.get("source_item_id") or "", ""),
            }
        )

    for row in raw_item_rows:
        m = catalog.attach_curation(json.loads(row["metadata"]), row)
        if m["id"] in covered_items:
            continue
        if m.get("status") in ("withdrawn", "revoked", "deleted"):
            continue
        item_topics = catalog.merge_topics(
            m.get("domain") or "",
            topics_map.get(m["id"]),
        )
        all_docs.append(
            {
                "id": m["id"],
                "target_type": "item",
                "source_item_id": m["id"],
                "revision_id": m.get("revision_id"),
                "title": m["title"],
                "domain": m.get("domain") or "未分类",
                "topics": item_topics or ["未分类"],
                "summary": m.get("summary") or m.get("excerpt") or m.get("filename") or "",
                "status": m.get("status") or "archived",
                "trust_tier": m.get("trust_tier") or "archived_vault",
                "visibility": m.get("visibility") or "local_only",
                "origin_url": m.get("origin_url") or "",
                "filename": m.get("filename") or "",
                "media_type": m.get("media_type") or "",
                "usage": {"output_count": 0, "answer_count": 0, "mcp_count": 0},
                "updated_at": m.get("updated_at") or "",
                "group_id": row["group_id"] if "group_id" in row.keys() else "",
                **({"curation": m["curation"]} if "curation" in m else {}),
            }
        )

    if q_clean:
        ql = q_clean.casefold()
        all_docs = [
            d
            for d in all_docs
            if (fts_matched_ids is not None and (d.get("source_item_id") in fts_matched_ids or d["id"] in fts_matched_ids))
            or ql in f"{d['title']} {d['summary']} {d['domain']} {' '.join(d.get('topics') or [])}".casefold()
        ]

    counts = {
        "all": len(all_docs),
        "l3": sum(1 for d in all_docs if d["trust_tier"] == "human_verified"),
        "l2": sum(1 for d in all_docs if d["trust_tier"] == "ai_anchored"),
        "archived": sum(1 for d in all_docs if d["trust_tier"] == "archived_vault"),
        "disputed": sum(1 for d in all_docs if d["status"] == "disputed"),
        "local": sum(1 for d in all_docs if d["visibility"] == "local_only"),
        "total_usage": sum(
            (d["usage"].get("output_count", 0) + d["usage"].get("mcp_count", 0)) for d in all_docs
        ),
    }

    if tier == "l3":
        filtered = [d for d in all_docs if d["trust_tier"] == "human_verified"]
    elif tier == "l2":
        filtered = [d for d in all_docs if d["trust_tier"] == "ai_anchored"]
    elif tier == "archived":
        filtered = [d for d in all_docs if d["trust_tier"] == "archived_vault"]
    elif tier == "disputed":
        filtered = [d for d in all_docs if d["status"] == "disputed"]
    elif tier == "local":
        filtered = [d for d in all_docs if d["visibility"] == "local_only"]
    else:
        filtered = all_docs

    # L3/L2 优先靠前展示，其次按更新时间倒序
    tier_rank = {"human_verified": 0, "ai_anchored": 1, "archived_vault": 2}
    filtered.sort(key=lambda d: (tier_rank.get(d["trust_tier"], 3), d["updated_at"]))
    # 同 tier 内按 updated_at 倒序
    filtered.sort(key=lambda d: d["updated_at"], reverse=True)
    filtered.sort(key=lambda d: tier_rank.get(d["trust_tier"], 3))
    if q_clean and search_rank:
        # 搜索态按相关性名次靠前；仅文案兜底命中（无名次）的排在其后
        tail = len(search_rank)
        filtered.sort(
            key=lambda d: min(search_rank.get(d.get("source_item_id") or "", tail), search_rank.get(d["id"], tail))
        )

    sliced = filtered[offset : offset + limit]
    if sliced:
        item_urls: dict[str, str] = {}
        for row in raw_item_rows:
            meta = json.loads(row["metadata"])
            if meta.get("origin_url"):
                item_urls[meta["id"]] = str(meta["origin_url"])
        missing_item_ids = [
            str(d["source_item_id"])
            for d in sliced
            if d["visibility"] == "public_source"
            and d.get("source_item_id")
            and str(d["source_item_id"]) not in item_urls
        ]
        if missing_item_ids:
            ph = ",".join("?" for _ in missing_item_ids)
            with workspace.connection() as db:
                for ir in db.execute(
                    f"""SELECT i.id, json_extract(ir.metadata,'$.origin_url') AS origin_url
                        FROM items i JOIN item_revisions ir ON ir.revision_id=i.revision_id
                        WHERE i.id IN ({ph})""",
                    missing_item_ids,
                ).fetchall():
                    if ir["origin_url"]:
                        item_urls[ir["id"]] = str(ir["origin_url"])
        doc_keys = [
            canonical_article_key(
                url=item_urls.get(str(d.get("source_item_id") or ""), ""),
                target_type=d["target_type"],
                target_id=d["id"],
                visibility=d["visibility"],
                item_id=str(d.get("source_item_id") or ""),
            )
            for d in sliced
        ]
        eval_map = usage.evaluation_map_for_keys(doc_keys)
        for d, akey in zip(sliced, doc_keys):
            d["evaluation"] = eval_map.get(akey)
        with workspace.connection() as db:
            _attach_reading_and_covers(workspace, db, sliced, item_urls)
            _attach_mobile_origin(db, sliced, item_urls)
    next_offset = offset + len(sliced) if offset + len(sliced) < len(filtered) else None
    return {
        "documents": sliced,
        "total": len(filtered),
        "next_offset": next_offset,
        "counts": counts,
    }


_ONELINER_RE = re.compile(r"(?:^|\n)\s*[-*]\s*一句话定位[：:]\s*(.+)")
_CLAIM_BULLET_RE = re.compile(r"(?:^|\n)\s*[-*•]\s+(.+)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)")


def _clean_claim_line(raw: str) -> str:
    text = _MD_LINK_RE.sub(r"\1", raw)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    return " ".join(text.split()).strip()


def _extract_reading_brief(markdown: str) -> tuple[str, list[str]]:
    """从已缓存 AI 伴读或外部伴读报告中 0-Token 提取一句话定位与前 3 条核心论点。"""
    if not markdown:
        return "", []
    m = _ONELINER_RE.search(markdown)
    oneliner = _clean_claim_line(m.group(1)) if m else ""

    # 优先复用官方 report_card_thesis 提取核心论点段（兼容 ## 1. / 外部伴读 / 无编号格式）
    thesis_md = ""
    try:
        from .reading_reports import report_card_thesis
        thesis_md = report_card_thesis({"markdown": markdown}, formatted=True) or ""
    except Exception:
        thesis_md = ""

    search_src = thesis_md or markdown
    claims: list[str] = []
    for bm in _CLAIM_BULLET_RE.finditer(search_src):
        line = _clean_claim_line(bm.group(1))
        if not line or line.startswith("|") or line.startswith("一句话定位") or line.startswith("关注关联"):
            continue
        claims.append(line)
        if len(claims) >= 3:
            break

    if not claims and thesis_md:
        for para in re.split(r"\n+", thesis_md):
            cleaned = _clean_claim_line(re.sub(r"^\s*(?:#{1,6}\s+|[-*•>]\s*)", "", para))
            if not cleaned or cleaned.startswith("|") or len(cleaned) < 12:
                continue
            claims.append(cleaned)
            if len(claims) >= 3:
                break

    return oneliner, claims



def _attach_mobile_origin(db: Any, docs: list[dict[str, Any]], item_urls: dict[str, str]) -> None:
    """标记来自手机飞书/微信投喂（im:mobile_submit 或 mobile_inbox_items）的各类文档与附件。"""
    if not docs:
        return
    item_ids = sorted({str(d.get("source_item_id") or d.get("id") or "") for d in docs if d.get("source_item_id") or d.get("id")})
    urls = sorted({
        str(item_urls.get(str(d.get("source_item_id") or ""), "") or d.get("origin_url") or "").strip()
        for d in docs
        if (item_urls.get(str(d.get("source_item_id") or ""), "") or d.get("origin_url") or "").strip()
    })
    mobile_urls: set[str] = set()
    mobile_item_ids: set[str] = set()
    try:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "feed_candidates" in tables and urls:
            ph = ",".join("?" for _ in urls)
            for r in db.execute(
                f"SELECT DISTINCT url FROM feed_candidates WHERE source_id='im:mobile_submit' AND url IN ({ph})",
                urls,
            ).fetchall():
                mobile_urls.add(str(r["url"]))
        if {"signal_clusters", "signal_cluster_members", "feed_candidates"} <= tables and item_ids:
            ph = ",".join("?" for _ in item_ids)
            for r in db.execute(
                f"""SELECT DISTINCT sc.kept_item_id FROM signal_clusters sc
                    JOIN signal_cluster_members m ON m.cluster_id=sc.id
                    JOIN feed_candidates c ON c.id=m.candidate_id
                    WHERE c.source_id='im:mobile_submit' AND sc.kept_item_id IN ({ph})""",
                item_ids,
            ).fetchall():
                if r["kept_item_id"]:
                    mobile_item_ids.add(str(r["kept_item_id"]))
        if "mobile_inbox_items" in tables and item_ids:
            cols = {r[1] for r in db.execute("PRAGMA table_info(mobile_inbox_items)").fetchall()}
            if "result_json" in cols:
                ph = ",".join("?" for _ in item_ids)
                for r in db.execute(
                    f"""SELECT DISTINCT json_extract(result_json, '$.item_id') AS iid
                        FROM mobile_inbox_items
                        WHERE json_extract(result_json, '$.item_id') IN ({ph})""",
                    item_ids,
                ).fetchall():
                    if r["iid"]:
                        mobile_item_ids.add(str(r["iid"]))
    except Exception:
        pass
    for d in docs:
        sid = str(d.get("source_item_id") or d.get("id") or "")
        u = str(item_urls.get(sid, "") or d.get("origin_url") or "").strip()
        if sid in mobile_item_ids or (u and u in mobile_urls):
            d["from_mobile"] = True

def _attach_reading_and_covers(workspace: Any, db: Any, docs: list[dict[str, Any]], item_urls: dict[str, str]) -> None:
    """为当前页智库文档批量挂载 reading_oneliner / reading_claims / cover_hash（0 Token）。"""
    item_ids = sorted({str(d.get("source_item_id") or "") for d in docs if d.get("source_item_id")})
    urls = sorted({
        (d.get("origin_url") or item_urls.get(str(d.get("source_item_id") or ""), "")).strip()
        for d in docs
        if (d.get("origin_url") or item_urls.get(str(d.get("source_item_id") or ""), "")).strip()
    })
    brief_by_item: dict[str, tuple[str, list[str]]] = {}
    if item_ids:
        ph = ",".join("?" for _ in item_ids)
        try:
            for row in db.execute(
                f"""SELECT ris.item_id, rr.report_json
                    FROM reading_item_sources ris
                    JOIN reading_reports rr ON rr.source_id = ris.source_id
                    WHERE ris.item_id IN ({ph}) AND rr.status = 'ready' AND rr.report_json IS NOT NULL
                    ORDER BY rr.created_at DESC""",
                item_ids,
            ).fetchall():
                iid = str(row["item_id"])
                if iid in brief_by_item:
                    continue
                try:
                    md = str(json.loads(row["report_json"]).get("markdown") or "")
                except Exception:
                    md = ""
                brief = _extract_reading_brief(md)
                if brief[0] or brief[1]:
                    brief_by_item[iid] = brief
        except Exception:
            pass

        missing_ext = [iid for iid in item_ids if iid not in brief_by_item]
        if missing_ext:
            ph2 = ",".join("?" for _ in missing_ext)
            for sql in (
                f"""SELECT rir.item_id, er.markdown
                    FROM reading_item_external_revisions rir
                    JOIN external_reading_reports er ON er.revision = rir.external_revision
                    WHERE rir.item_id IN ({ph2})
                    ORDER BY er.updated_at DESC""",
                f"""SELECT ris.item_id, er.markdown
                    FROM reading_item_sources ris
                    JOIN external_reading_reports er
                      ON er.revision = ('source:' || ris.source_id)
                      OR er.revision = ('original:' || ris.item_source_hash)
                    WHERE ris.item_id IN ({ph2})
                    ORDER BY er.updated_at DESC""",
            ):
                try:
                    for row in db.execute(sql, missing_ext).fetchall():
                        iid = str(row["item_id"])
                        if iid in brief_by_item:
                            continue
                        brief = _extract_reading_brief(str(row["markdown"] or ""))
                        if brief[0] or brief[1]:
                            brief_by_item[iid] = brief
                except Exception:
                    pass

    cover_by_url: dict[str, tuple[str, str]] = {}
    cand_id_by_url: dict[str, str] = {}
    if urls:
        ph_u = ",".join("?" for _ in urls)
        try:
            for row in db.execute(
                f"""SELECT id, url, cover_hash, cover_kind FROM feed_candidates
                    WHERE url IN ({ph_u})
                    ORDER BY id DESC""",
                urls,
            ).fetchall():
                u = str(row["url"] or "").strip()
                if not u:
                    continue
                if u not in cand_id_by_url:
                    cand_id_by_url[u] = str(row["id"])
                ch = str(row["cover_hash"] or "")
                if ch and u not in cover_by_url:
                    cover_by_url[u] = (ch, str(row["cover_kind"] or ""))
        except Exception:
            pass

    # 若条目尚未在 reading_item_* 建立独立映射，则按同 URL 复用发现页已有的伴读报告（含 candidate:/original:/external）
    brief_by_url: dict[str, tuple[str, list[str]]] = {}
    missing_urls = sorted({
        (d.get("origin_url") or item_urls.get(str(d.get("source_item_id") or ""), "")).strip()
        for d in docs
        if str(d.get("source_item_id") or "") not in brief_by_item
        and (d.get("origin_url") or item_urls.get(str(d.get("source_item_id") or ""), "")).strip() in cand_id_by_url
    })
    if missing_urls:
        try:
            from .reading_sources import ReadingSources
            rs = ReadingSources(workspace)
            for u in missing_urls:
                try:
                    claim = rs.card_claim(db, cand_id_by_url[u])
                    md = str(claim.get("markdown") or claim.get("text") or "").strip()
                    if md:
                        brief = _extract_reading_brief(md)
                        if brief[0] or brief[1]:
                            brief_by_url[u] = brief
                except Exception:
                    continue
        except Exception:
            pass

    # 若仍无伴读报告，回退读取 discovery_screenings.brief_json（与发现页一致的 core_claim / core_result / knowledge_delta）
    still_missing_urls = [u for u in missing_urls if u not in brief_by_url]
    if still_missing_urls:
        cids = [cand_id_by_url[u] for u in still_missing_urls]
        url_by_cid = {cand_id_by_url[u]: u for u in still_missing_urls}
        ph_c = ",".join("?" for _ in cids)
        try:
            for row in db.execute(
                f"""SELECT candidate_id, brief_json FROM discovery_screenings
                    WHERE candidate_id IN ({ph_c}) AND brief_json IS NOT NULL AND brief_json != ''
                    ORDER BY screened_at DESC""",
                cids,
            ).fetchall():
                u = url_by_cid.get(str(row["candidate_id"]), "")
                if not u or u in brief_by_url:
                    continue
                try:
                    brief = json.loads(row["brief_json"])
                except Exception:
                    continue
                pts: list[str] = []
                for k in ("core_claim", "core_result", "knowledge_delta", "summary"):
                    val = _clean_claim_line(str(brief.get(k) or ""))
                    if val and val not in pts and not val.startswith(("贴合你的偏好概念", "命中关注词")) and not re.fullmatch(r"[a-z0-9_]+", val):
                        pts.append(val)
                    if len(pts) >= 2:
                        break
                if pts:
                    brief_by_url[u] = (pts[0], pts)
        except Exception:
            pass

    for d in docs:
        iid = str(d.get("source_item_id") or "")
        u = (d.get("origin_url") or item_urls.get(iid, "")).strip()
        oneliner, claims = brief_by_item.get(iid) or brief_by_url.get(u, ("", []))
        if oneliner:
            d["reading_oneliner"] = oneliner
        if claims:
            d["reading_claims"] = claims
        if u in cover_by_url:
            d["cover_hash"], d["cover_kind"] = cover_by_url[u]


def _is_near_dup_title(title: str, seen_keys: list[str], seen_tokens: list[set[str]]) -> bool:
    key = _norm_title_key(title)
    if key and (key in seen_keys or (len(key) >= 16 and any(key[:16] == k[:16] for k in seen_keys if len(k) >= 16))):
        return True
    tokens = _title_tokens(title)
    if tokens and any(_jaccard(tokens, prev) >= 0.65 for prev in seen_tokens):
        return True
    if key:
        seen_keys.append(key)
    if tokens:
        seen_tokens.append(tokens)
    return False


def _is_noisy_code_title(title: str) -> bool:
    t = (title or "").strip()
    if not t or re.search(r"[\u4e00-\u9fff]", t):
        return False
    return bool(
        re.fullmatch(r"\d{4}\.\d{4,6}(?:v\d+)?", t)
        or re.fullmatch(r"[a-zA-Z0-9_.-]+/[a-zA-Z0-9_./-]+", t)
    )


def _build_cluster_title(
    domain: str,
    concepts: list[str],
    *,
    include_domain: bool = False,
    angle_type: str = "深度综述梳理",
) -> str:
    prefix = f"{domain}：" if include_domain else ""
    c1 = _fmt_concept(concepts[0]) if len(concepts) >= 1 else ""
    c2 = _fmt_concept(concepts[1]) if len(concepts) >= 2 else ""
    if angle_type == "路线博弈对比":
        if c1 and c2:
            return f"{prefix}{c1} 与 {c2} 路线博弈：架构权衡与工程选型"
        if c1:
            return f"{prefix}{c1} 多技术路线横向对比与选型边界"
    elif angle_type == "痛点机制拆解":
        if c1 and c2:
            return f"{prefix}突破 {c1} 核心瓶颈：{c2} 底层机制与破局路径"
        if c1:
            return f"{prefix}深挖 {c1} 物理极限与工程破局路径"
    else:
        if c1 and c2:
            return f"{prefix}{c1} 与 {c2} 演进全景与落地实践"
        if c1:
            return f"{prefix}{c1} 架构机制与工程实践梳理"
    return f"{domain}核心技术演进与方案对比"


def _detect_angle_type(titles: list[str]) -> tuple[str, str]:
    joined = " ".join(titles)
    if re.search(r"vs|对比|博弈|权衡|分叉|替代|路线|洗牌", joined, flags=re.IGNORECASE):
        return "路线博弈对比", "comparison"
    if re.search(r"墙|瓶颈|极限|开销|误码|悬崖|为什么|痛点|死线|困局", joined):
        return "痛点机制拆解", "tech_doc"
    return "深度综述梳理", "tech_doc"


def _build_column_subtopics(
    domain: str,
    ranked_entries: list[tuple[dict[str, Any], dict[str, Any] | None, str, bool]],
    *,
    max_topics: int = 4,
) -> list[dict[str, Any]]:
    """从专栏内的去重文档中聚簇出多个高价值聚合选题。"""
    if not ranked_entries:
        return []
    dom_lower = domain.lower()
    dedup_docs: list[tuple[dict[str, Any], dict[str, Any] | None, str, bool, list[str], set[str]]] = []
    seen_keys: list[str] = []
    seen_tokens: list[set[str]] = []
    for d, page, trust_tier, is_recent in ranked_entries:
        title = d.get("title") or ""
        if _is_near_dup_title(title, seen_keys, seen_tokens):
            continue
        raw_concepts = [
            c
            for c in extract_concepts(f"{title} {d.get('summary', '')}", limit=8)
            if c.lower() != dom_lower and not ("_" in c and len(c) > 12)
        ]
        specific = [c for c in raw_concepts if c.lower() not in _GENERIC_CONCEPTS]
        concepts = (specific if len(specific) >= 2 else raw_concepts)[:6]
        dedup_docs.append((d, page, trust_tier, is_recent, concepts, _title_tokens(title)))
        if len(dedup_docs) >= 48:
            break

    concept_docs: dict[str, list[int]] = {}
    for idx, (_, _, _, _, concepts, _) in enumerate(dedup_docs):
        for c in concepts:
            concept_docs.setdefault(c, []).append(idx)

    def _anchor_sort_key(kv: tuple[str, list[int]]) -> tuple[int, int, int, int]:
        anchor, idxs = kv
        non_generic = 0 if anchor.lower() in _GENERIC_CONCEPTS else 1
        anchored = sum(1 for i in idxs if dedup_docs[i][1] is not None)
        recent = sum(1 for i in idxs if dedup_docs[i][3])
        return (non_generic, anchored, recent, len(idxs))

    sorted_anchors = sorted(
        [(c, idxs) for c, idxs in concept_docs.items() if len(idxs) >= 2],
        key=_anchor_sort_key,
        reverse=True,
    )

    subtopics: list[dict[str, Any]] = []
    selected_sets: list[set[str]] = []
    seen_pairs: set[frozenset[str]] = set()

    def _make_subtopic(idx_num: int, group_docs: list[tuple[dict[str, Any], dict[str, Any] | None, str, bool, list[str], set[str]]], anchor: str | None = None) -> dict[str, Any]:
        shared_counter: Counter[str] = Counter()
        for item in group_docs:
            for c in item[4]:
                shared_counter[c] += 1
        if anchor:
            shared_concepts = [anchor] + [c for c, _ in shared_counter.most_common(4) if c != anchor]
        else:
            shared_concepts = [c for c, _ in shared_counter.most_common(4)]
        shared_concepts = list(dict.fromkeys(shared_concepts))[:4]
        titles = [item[0].get("title") or "" for item in group_docs]
        angle_type, doc_type = _detect_angle_type(titles)
        topic_title = _build_cluster_title(
            domain,
            shared_concepts[:2],
            include_domain=False,
            angle_type=angle_type,
        )
        sub_anchored = sum(1 for item in group_docs if item[1] is not None)
        sub_recent = sum(1 for item in group_docs if item[3])
        concept_text = "、".join(_fmt_concept(c) for c in shared_concepts[:3])
        lead_title = titles[0] if titles else ""
        readiness_label = (
            "L2/L3 证据充足"
            if sub_anchored > 0
            else ("近 7 天活跃" if sub_recent > 0 else "多篇可交叉验证")
        )
        angle_parts = [f"以《{lead_title[:36]}》等 {len(group_docs)} 篇为核心证据"]
        if concept_text:
            angle_parts.append(f"围绕 {concept_text} 展开{angle_type}")
        angle = "，".join(angle_parts)
        return {
            "id": f"{domain}::{idx_num}",
            "domain": domain,
            "title": topic_title,
            "angle": angle,
            "angle_type": angle_type,
            "lead_title": lead_title,
            "readiness_label": readiness_label,
            "concepts": shared_concepts,
            "doc_count": len(group_docs),
            "anchored_count": sub_anchored,
            "recent_count": sub_recent,
            "score": round(
                sub_anchored * 2.5
                + sub_recent * 2.0
                + min(len(group_docs), 8) * 0.8
                + min(len(shared_concepts), 4) * 0.4,
                2,
            ),
            "doc_type": doc_type,
            "docs": [
                {
                    "id": d["id"],
                    "page_id": page["id"] if page else None,
                    "title": d["title"],
                    "summary": (d.get("summary") or "")[:140],
                    "trust_tier": trust_tier,
                }
                for d, page, trust_tier, _, _, _ in group_docs
            ],
        }

    for anchor, idxs in sorted_anchors:
        if len(subtopics) >= max_topics:
            break
        seed_tokens = set()
        for i in idxs[:3]:
            seed_tokens |= dedup_docs[i][5]
        group_indices = list(idxs)
        for j, (_, _, _, _, _, tok) in enumerate(dedup_docs):
            if j not in group_indices and seed_tokens and _jaccard(seed_tokens, tok) >= 0.22:
                group_indices.append(j)
            if len(group_indices) >= 6:
                break
        group_docs = [dedup_docs[i] for i in group_indices[:5]]
        doc_ids = {item[0]["id"] for item in group_docs}
        if any(
            len(doc_ids & prev) / max(1, min(len(doc_ids), len(prev))) >= 0.5
            for prev in selected_sets
        ):
            continue
        built = _make_subtopic(len(subtopics) + 1, group_docs, anchor=anchor)
        pair_key = frozenset(c.lower() for c in built["concepts"][:2])
        if pair_key and pair_key in seen_pairs:
            continue
        seen_pairs.add(pair_key)
        selected_sets.append(doc_ids)
        subtopics.append(built)

    if not subtopics and dedup_docs:
        subtopics.append(_make_subtopic(1, dedup_docs[:5]))

    subtopics.sort(key=lambda s: (s["score"], s["doc_count"]), reverse=True)
    return subtopics


def topic_clusters(
    workspace: WorkspaceStore,
    *,
    limit: int = 24,
    include_archive: bool = True,
) -> list[dict[str, Any]]:
    """汇总智库专题专栏与专栏内高价值聚合选题。"""
    with workspace.connection() as db:
        rows = db.execute(
            f"""SELECT ir.metadata FROM items i
               JOIN item_revisions ir ON ir.revision_id=i.revision_id
               {catalog.JOIN}
               WHERE {catalog.SCOPES['active']} ORDER BY i.updated_at DESC"""
        ).fetchall()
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
        topics_map = catalog.load_item_topics_map(db)

    page_by_source = index_pages_by_source(pages_by_id)

    recent_cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    by_domain: dict[str, list[tuple[dict[str, Any], dict[str, Any] | None, str, bool]]] = {}
    for r in rows:
        m = json.loads(r["metadata"])
        if m.get("status") in ("withdrawn", "revoked", "deleted"):
            continue
        all_topics = catalog.merge_topics(
            (m.get("domain") or "").strip(),
            topics_map.get(m["id"]),
        )
        page = page_by_source.get(m["id"])
        trust_tier = (
            page.get("trust_tier") or "ai_anchored"
            if page
            else "archived_vault"
        )
        is_recent = (m.get("updated_at") or "") >= recent_cutoff
        for dom in all_topics:
            if not dom or dom == "未分类":
                continue
            is_archive = dom.startswith("旧版") or dom == "历史情报"
            if not include_archive and is_archive:
                continue
            by_domain.setdefault(dom, []).append((m, page, trust_tier, is_recent))

    def _domain_sort_key(kv: tuple[str, list[tuple[dict[str, Any], dict[str, Any] | None, str, bool]]]) -> tuple[Any, ...]:
        dom, entries = kv
        anchored = sum(1 for _, p, _, _ in entries if p is not None)
        recent = sum(1 for _, _, _, rec in entries if rec)
        is_archive = dom.startswith("旧版") or dom == "历史情报"
        return (
            not is_archive,
            recent > 0,
            anchored > 0,
            anchored + recent * 2,
            len(entries),
        )

    sorted_domains = sorted(by_domain.items(), key=_domain_sort_key, reverse=True)
    tier_rank = {"human_verified": 3, "ai_anchored": 2, "archived_vault": 1}
    clusters: list[dict[str, Any]] = []

    for dom, entries in sorted_domains[: max(1, min(30, limit))]:
        is_archive = dom.startswith("旧版") or dom == "历史情报"
        anchored_count = sum(1 for _, p, _, _ in entries if p is not None)
        l3_count = sum(1 for _, _, tier, _ in entries if tier == "human_verified")
        recent_count = sum(1 for _, _, _, rec in entries if rec)

        ranked_entries = sorted(
            entries,
            key=lambda item: (
                tier_rank.get(item[2], 1),
                not _is_noisy_code_title(item[0].get("title", "")),
                1 if item[0].get("summary") else 0,
                item[0].get("updated_at") or "",
            ),
            reverse=True,
        )

        picked: list[tuple[dict[str, Any], dict[str, Any] | None, str]] = []
        seen_keys: list[str] = []
        seen_tokens: list[set[str]] = []
        dedup_for_concepts: list[dict[str, Any]] = []
        concept_keys: list[str] = []
        concept_tokens: list[set[str]] = []

        for d, page, trust_tier, _ in ranked_entries:
            title = d.get("title") or ""
            if len(dedup_for_concepts) < 40 and not _is_near_dup_title(title, concept_keys, concept_tokens):
                dedup_for_concepts.append(d)
            if len(picked) < 4 and not _is_near_dup_title(title, seen_keys, seen_tokens):
                picked.append((d, page, trust_tier))

        concept_counter: Counter[str] = Counter()
        dom_lower = dom.lower()
        for d in dedup_for_concepts:
            for c in extract_concepts(f"{d.get('title', '')} {d.get('summary', '')}", limit=6):
                if c.lower() != dom_lower:
                    concept_counter[c] += 1
        top_concepts = [c for c, _ in concept_counter.most_common(5)]
        subtopics = _build_column_subtopics(dom, ranked_entries, max_topics=4)

        clusters.append(
            {
                "domain": dom,
                "is_archive": is_archive,
                "count": len(entries),
                "anchored_count": anchored_count,
                "l3_count": l3_count,
                "recent_count": recent_count,
                "recommended_title": subtopics[0]["title"] if subtopics else _build_cluster_title(dom, top_concepts),
                "top_concepts": top_concepts,
                "subtopics": subtopics,
                "sample_docs": [
                    {
                        "id": d["id"],
                        "page_id": page["id"] if page else None,
                        "title": d["title"],
                        "summary": (d.get("summary") or "")[:140],
                        "trust_tier": trust_tier,
                    }
                    for d, page, trust_tier in picked
                ],
            }
        )
    return clusters


# 供 knowledge/studio.py 等上层模块消费的公共接口别名（替代跨模块导入私有符号）
load_active_pages = _load_active_pages
is_near_dup_title = _is_near_dup_title
build_column_subtopics = _build_column_subtopics

def index_pages_by_source(pages_by_id: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """按 source_item_id 索引最高可信知识页（human_verified 优先）。"""
    page_by_source: dict[str, dict[str, Any]] = {}
    for p in pages_by_id.values():
        sid = p.get("source_item_id")
        if not sid:
            continue
        prev = page_by_source.get(sid)
        if prev is None or (
            p.get("trust_tier") == "human_verified"
            and prev.get("trust_tier") != "human_verified"
        ):
            page_by_source[sid] = p
    return page_by_source
