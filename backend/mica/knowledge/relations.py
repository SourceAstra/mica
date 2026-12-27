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
    topic: str = "",
    limit: int = 8,
) -> list[dict[str, Any]]:
    """全库强关联推荐（严格 5-10 篇封顶、强门槛宁缺毋滥，委托至检索微内核）。"""
    limit = max(1, min(10, int(limit or 8)))
    dom = (topic or "").strip()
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
            doc = rt.coordinator.read_document(rw.doc_key)
            if not doc or doc.visibility != rw.visibility or doc.disposition in ("archive", "merge"):
                continue
            if doc.work_key != rw.work_key or doc.source_id != rw.source_id or (dom and dom not in doc.domains):
                continue
            evidence = []
            for block in rw.evidence_chunks:
                if (block["doc_key"], block["revision_id"], block["text_hash"]) != (doc.doc_key, doc.revision_id, doc.text_hash):
                    continue
                quote = doc.text[block["char_start"]:block["char_end"]]
                folded = quote.casefold()
                supported = [c for c in rw.shared_concepts if c.casefold() in folded]
                if supported:
                    evidence.append({**block, "excerpt": quote, "concepts": supported})
            shared = list(dict.fromkeys(c for block in evidence for c in block["concepts"]))
            if shared:
                reason = f"共同概念包括{'、'.join(_fmt_concept(c) for c in shared[:3])}"
            elif rw.shared_concepts:
                reason = "概念关联，暂无可核对的引文"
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
                    "primary_topic": rw.domain or "未分类",
                    "summary": (rw.summary or "")[:280],
                    "trust_tier": rw.trust_tier or "archived_vault",
                    "visibility": rw.visibility or "local_only",
                    "score": round(rw.score, 2),
                    "relation_kind": rw.relation_kind,
                    "shared_concepts": shared,
                    "evidence_sections": list(dict.fromkeys(b["section_path"] for b in evidence if b["section_path"])),
                    "evidence_chunks": evidence,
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
                    "primary_topic": str(m.get("primary_topic") or m.get("primary_domain") or m.get("domain") or "未分类"),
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


def _build_unified_source(
    db: Any,
    *,
    scope: str = "active",
    topic: str = "",
    public_only: bool = False,
) -> tuple[str, list[Any], set[str]]:
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    has_pages = {"knowledge_pages", "knowledge_revisions"} <= tables
    dom_clean = topic.strip()

    item_wheres = [
        catalog.SCOPES[scope],
        "COALESCE(json_extract(ir.metadata,'$.status'),'') NOT IN ('withdrawn','revoked','deleted')",
        "NOT COALESCE(json_extract(ir.metadata,'$.withdrawn'), 0)",
    ]
    args: list[Any] = []
    if public_only:
        item_wheres.append("COALESCE(NULLIF(json_extract(ir.metadata,'$.visibility'),''), 'local_only')='public_source'")
    if has_pages and scope != "archived":
        item_wheres.append(
            """i.id NOT IN (
                SELECT COALESCE(json_extract(kr2.metadata,'$.source_item_id'),'')
                FROM knowledge_pages kp2 JOIN knowledge_revisions kr2 ON kr2.revision_id=kp2.revision_id
                WHERE kp2.status IN ('active','disputed')
            )"""
        )
    if dom_clean:
        item_wheres.append(catalog.DOMAIN)
        args.extend(catalog.domain_args(dom_clean))

    item_sql = f"""
        SELECT i.id AS id, 'item' AS target_type, i.id AS source_item_id, i.revision_id AS revision_id,
               COALESCE(NULLIF(json_extract(ir.metadata,'$.trust_tier'),''), i.trust_tier, 'archived_vault') AS trust_tier,
               COALESCE(NULLIF(json_extract(ir.metadata,'$.status'),''), 'archived') AS status,
               COALESCE(NULLIF(json_extract(ir.metadata,'$.visibility'),''), 'local_only') AS visibility,
               COALESCE(json_extract(ir.metadata,'$.updated_at'), i.updated_at, '') AS updated_at,
               COALESCE(json_extract(ir.metadata,'$.title'), '') AS title,
               COALESCE(NULLIF(json_extract(ir.metadata,'$.summary'),''), NULLIF(json_extract(ir.metadata,'$.excerpt'),''), json_extract(ir.metadata,'$.filename'), '') AS summary,
               COALESCE(NULLIF(json_extract(ir.metadata,'$.primary_topic'),''), i.primary_topic, '未分类') AS primary_topic,
               ir.metadata AS metadata, i.group_id AS group_id, {catalog.COLUMNS}
        FROM items i
        JOIN item_revisions ir ON ir.revision_id=i.revision_id
        {catalog.JOIN}
        WHERE {' AND '.join(item_wheres)}
    """

    if has_pages and scope != "archived":
        src_pub = (
            " AND COALESCE(NULLIF(json_extract(ir2.metadata,'$.visibility'),''), 'local_only')='public_source'"
            if public_only
            else ""
        )
        page_wheres = [
            "kp.status IN ('active','disputed')",
            f"""(COALESCE(json_extract(kr.metadata,'$.source_item_id'),'')='' OR EXISTS (
                SELECT 1 FROM items i2 JOIN item_revisions ir2 ON ir2.revision_id=i2.revision_id
                WHERE i2.id=json_extract(kr.metadata,'$.source_item_id')
                  AND COALESCE(json_extract(ir2.metadata,'$.status'),'') NOT IN ('withdrawn','revoked','deleted')
                  AND NOT COALESCE(json_extract(ir2.metadata,'$.withdrawn'), 0){src_pub}
            ))""",
        ]
        page_args: list[Any] = []
        if public_only:
            page_wheres.append("COALESCE(NULLIF(json_extract(kr.metadata,'$.visibility'),''), 'local_only')='public_source'")
        if dom_clean:
            dom_parts = [
                "kp.primary_topic=?",
                f"EXISTS (SELECT 1 FROM items i WHERE i.id=json_extract(kr.metadata,'$.source_item_id') AND {catalog.DOMAIN})",
                "EXISTS (SELECT 1 FROM json_each(CASE WHEN json_type(kr.metadata,'$.topics')='array' THEN json_extract(kr.metadata,'$.topics') ELSE '[]' END) WHERE value=?)",
            ]
            page_args.extend([dom_clean, *catalog.domain_args(dom_clean), dom_clean])
            page_wheres.append("(" + " OR ".join(dom_parts) + ")")
        page_sql = f"""
            SELECT kp.id AS id, 'knowledge_page' AS target_type,
                   COALESCE(json_extract(kr.metadata,'$.source_item_id'), '') AS source_item_id,
                   kp.revision_id AS revision_id,
                   COALESCE(NULLIF(json_extract(kr.metadata,'$.trust_tier'),''), kp.trust_tier, 'human_verified') AS trust_tier,
                   kp.status AS status,
                   COALESCE(NULLIF(json_extract(kr.metadata,'$.visibility'),''), 'local_only') AS visibility,
                   COALESCE(json_extract(kr.metadata,'$.updated_at'), json_extract(kr.metadata,'$.published_at'), '') AS updated_at,
                   COALESCE(json_extract(kr.metadata,'$.title'), '') AS title,
                   COALESCE(NULLIF(json_extract(kr.metadata,'$.conditions'),''), json_extract(kr.metadata,'$.excerpt'), '') AS summary,
                   COALESCE(NULLIF(json_extract(kr.metadata,'$.primary_topic'),''), kp.primary_topic, '未分类') AS primary_topic,
                   kr.metadata AS metadata, '' AS group_id,
                   NULL AS catalog_disposition, NULL AS catalog_reason, NULL AS catalog_canonical,
                   NULL AS catalog_batch, NULL AS catalog_evidence, NULL AS catalog_at
            FROM knowledge_pages kp
            JOIN knowledge_revisions kr ON kr.revision_id=kp.revision_id
            WHERE {' AND '.join(page_wheres)}
        """
        return f"{page_sql} UNION ALL {item_sql}", [*page_args, *args], tables
    return item_sql, args, tables


def unified_library(
    workspace: WorkspaceStore,
    knowledge: Any,
    usage: Any,
    *,
    topic: str = "",
    query: str = "",
    tier: str = "all",
    scope: str = "active",
    offset: int = 0,
    limit: int = 40,
) -> dict[str, Any]:
    """统一智库资产列表（SSOT）：SQL 级过滤/计数/排序/分页，只反序列化当前页 <=limit 篇。"""
    offset = max(0, int(offset or 0))
    limit = max(1, min(200, int(limit or 40)))
    q_clean = query.strip()
    dom_clean = topic.strip()
    if scope not in catalog.SCOPES:
        raise WorkspaceError("资料范围无效", 400)

    search_rank: dict[str, int] = {}
    if q_clean:
        try:
            rt = get_search_runtime(workspace)
            rt.coordinator.ensure_indexed()
            doc_res = rt.pipeline.search_docs(
                q_clean,
                RetrievalFilter(domains=(dom_clean,) if dom_clean else (), scope=scope),
                limit=240,
            )
            for pos, cand in enumerate(doc_res.hits):
                for key in (cand.meta.get("source_item_id"), cand.meta.get("source_id")):
                    if key:
                        search_rank.setdefault(str(key), pos)
        except Exception as exc:
            from . import runlog
            runlog.log("SEARCH", "library", "metadata_only", error=type(exc).__name__)

    with workspace.connection() as db:
        db.execute("BEGIN")
        union_sql, base_args, tables = _build_unified_source(db, scope=scope, topic=dom_clean)
        has_pages = {"knowledge_pages", "knowledge_revisions"} <= tables
        has_topics = "item_topics" in tables
        has_usage = "usage_events" in tables

        q_where = "1=1"
        q_args: list[Any] = []
        if q_clean:
            q_parts = [
                "instr(lower(title || ' ' || summary || ' ' || primary_topic), lower(?)) > 0",
                "EXISTS (SELECT 1 FROM json_each(CASE WHEN json_type(metadata,'$.topics')='array' THEN json_extract(metadata,'$.topics') ELSE '[]' END) WHERE instr(lower(value), lower(?)) > 0)",
            ]
            q_args.extend([q_clean, q_clean])
            if has_topics:
                q_parts.append("EXISTS (SELECT 1 FROM item_topics it WHERE it.item_id=source_item_id AND instr(lower(it.topic), lower(?)) > 0)")
                q_args.append(q_clean)
            if search_rank:
                ph_m = ",".join("?" for _ in search_rank)
                sorted_m = sorted(search_rank)
                q_parts.append(f"id IN ({ph_m}) OR source_item_id IN ({ph_m})")
                q_args.extend([*sorted_m, *sorted_m])
            q_where = "(" + " OR ".join(q_parts) + ")"

        cte_sql = f"WITH unified AS ({union_sql}), q_rows AS (SELECT * FROM unified WHERE {q_where})"
        all_args = [*base_args, *q_args]
        cnt_row = db.execute(
            cte_sql + """
            SELECT COUNT(*) AS cnt_all,
                   COALESCE(SUM(CASE WHEN trust_tier='human_verified' THEN 1 ELSE 0 END), 0) AS cnt_l3,
                   COALESCE(SUM(CASE WHEN trust_tier='ai_anchored' THEN 1 ELSE 0 END), 0) AS cnt_l2,
                   COALESCE(SUM(CASE WHEN trust_tier='archived_vault' THEN 1 ELSE 0 END), 0) AS cnt_arch,
                   COALESCE(SUM(CASE WHEN status='disputed' THEN 1 ELSE 0 END), 0) AS cnt_disp,
                   COALESCE(SUM(CASE WHEN visibility='local_only' THEN 1 ELSE 0 END), 0) AS cnt_local
            FROM q_rows""",
            all_args,
        ).fetchone()
        total_usage = 0
        if has_usage and has_pages and scope != "archived":
            urow = db.execute(
                cte_sql + """
                SELECT COUNT(*) FROM usage_events
                WHERE target_id IN (SELECT id FROM q_rows WHERE target_type='knowledge_page')
                  AND action IN ('cited_in_output','mcp_fetched')""",
                all_args,
            ).fetchone()
            total_usage = int(urow[0] or 0) if urow else 0
        counts = {
            "all": int(cnt_row["cnt_all"] or 0),
            "l3": int(cnt_row["cnt_l3"] or 0),
            "l2": int(cnt_row["cnt_l2"] or 0),
            "archived": int(cnt_row["cnt_arch"] or 0),
            "disputed": int(cnt_row["cnt_disp"] or 0),
            "local": int(cnt_row["cnt_local"] or 0),
            "total_usage": total_usage,
        }

        tier_sql = {
            "l3": "trust_tier='human_verified'",
            "l2": "trust_tier='ai_anchored'",
            "archived": "trust_tier='archived_vault'",
            "disputed": "status='disputed'",
            "local": "visibility='local_only'",
        }.get(tier, "1=1")
        total = counts.get({"l3": "l3", "l2": "l2", "archived": "archived", "disputed": "disputed", "local": "local"}.get(tier, "all"), counts["all"])

        order_prefix = ""
        rank_cte = ""
        rank_args: list[Any] = []
        if q_clean and search_rank:
            tail = len(search_rank)
            vals = ",".join("(?,?)" for _ in search_rank)
            rank_cte = f", rank_map(k, r) AS (VALUES {vals})"
            for k, r_idx in search_rank.items():
                rank_args.extend([k, r_idx])
            order_prefix = f"COALESCE((SELECT MIN(r) FROM rank_map WHERE k IN (q_rows.id, q_rows.source_item_id)), {tail}) ASC, "

        rows = db.execute(
            cte_sql + rank_cte + f"""
            SELECT * FROM q_rows WHERE {tier_sql}
            ORDER BY {order_prefix}
                     CASE trust_tier WHEN 'human_verified' THEN 0 WHEN 'ai_anchored' THEN 1 ELSE 2 END ASC,
                     updated_at DESC, id ASC
            LIMIT ? OFFSET ?""",
            [*all_args, *rank_args, limit, offset],
        ).fetchall()

        page_sids = [str(r["source_item_id"]) for r in rows if r["source_item_id"]]
        page_pids = [str(r["id"]) for r in rows if r["target_type"] == "knowledge_page"]
        topics_map = catalog.load_item_topics_map(db, page_sids) if page_sids else {}
        item_urls: dict[str, str] = {}
        group_by_sid: dict[str, str] = {}
        if page_sids:
            ph_s = ",".join("?" for _ in page_sids)
            for ir in db.execute(
                f"SELECT i.id, i.group_id, json_extract(ir.metadata,'$.origin_url') AS origin_url "
                f"FROM items i JOIN item_revisions ir ON ir.revision_id=i.revision_id WHERE i.id IN ({ph_s})",
                page_sids,
            ).fetchall():
                if ir["origin_url"]:
                    item_urls[str(ir["id"])] = str(ir["origin_url"])
                if ir["group_id"]:
                    group_by_sid[str(ir["id"])] = str(ir["group_id"])

        usage_map = usage.page_usage_map(page_pids) if page_pids else {}
        sliced: list[dict[str, Any]] = []
        for row in rows:
            meta = json.loads(row["metadata"])
            sid = str(row["source_item_id"] or "")
            if row["target_type"] == "knowledge_page":
                p_topics = catalog.merge_topics(row["primary_topic"] or "", [*(meta.get("topics") or []), *(topics_map.get(sid) or [])])
                sliced.append(
                    {
                        "id": row["id"],
                        "target_type": "knowledge_page",
                        "source_item_id": sid or None,
                        "revision_id": row["revision_id"],
                        "title": row["title"],
                        "primary_topic": row["primary_topic"] or "未分类",
                        "topics": p_topics or ["未分类"],
                        "summary": row["summary"] or "",
                        "status": row["status"] or "active",
                        "trust_tier": row["trust_tier"] or "human_verified",
                        "visibility": row["visibility"] or "local_only",
                        "origin_url": item_urls.get(sid)
                        or (meta.get("source_family_id") if str(meta.get("source_family_id") or "").startswith(("http://", "https://")) else ""),
                        "usage": usage_map.get(row["id"], {"output_count": 0, "answer_count": 0, "mcp_count": 0}),
                        "updated_at": row["updated_at"] or "",
                        "group_id": group_by_sid.get(sid, ""),
                    }
                )
            else:
                m = catalog.attach_curation(meta, row)
                item_topics = catalog.merge_topics(m.get("primary_topic") or "", topics_map.get(m["id"]))
                sliced.append(
                    {
                        "id": m["id"],
                        "target_type": "item",
                        "source_item_id": m["id"],
                        "revision_id": m.get("revision_id"),
                        "title": m["title"],
                        "primary_topic": m.get("primary_topic") or "未分类",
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
                        "group_id": row["group_id"] or "",
                        **({"curation": m["curation"]} if "curation" in m else {}),
                    }
                )

        if sliced:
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
            _attach_reading_and_covers(workspace, db, sliced, item_urls)
            _attach_mobile_origin(db, sliced, item_urls)

    next_offset = offset + len(sliced) if offset + len(sliced) < total else None
    return {
        "documents": sliced,
        "total": total,
        "next_offset": next_offset,
        "counts": counts,
    }


def library_stats_snapshot(
    workspace: WorkspaceStore, *, scope_domain: str = "", public_only: bool = False
) -> dict[str, Any] | None:
    """只读聚合全库有效文档计数与专栏分布（仅计数，不含标题/正文）。"""
    with workspace.connection() as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if not ({"items", "item_revisions", "library_curation"} <= tables):
            return None
        all_sql, all_args, _ = _build_unified_source(db, scope="active", topic="", public_only=public_only)
        row = db.execute(
            f"WITH unified AS ({all_sql}) SELECT COUNT(*) AS cnt_all, "
            "COALESCE(SUM(visibility='public_source'),0) AS cnt_public, COALESCE(SUM(visibility!='public_source'),0) AS cnt_local, "
            "COALESCE(SUM(trust_tier='human_verified'),0) AS cnt_l3, COALESCE(SUM(trust_tier='ai_anchored'),0) AS cnt_l2, "
            "COALESCE(SUM(trust_tier='archived_vault'),0) AS cnt_arch FROM unified",
            all_args,
        ).fetchone()
        topic_rows = db.execute(
            f"WITH unified AS ({all_sql}) SELECT primary_topic, COUNT(*) AS cnt FROM unified GROUP BY primary_topic ORDER BY cnt DESC, primary_topic ASC LIMIT 40",
            all_args,
        ).fetchall()
        all_total = int(row["cnt_all"] or 0)
        dom_clean = scope_domain.strip()
        if dom_clean:
            dom_sql, dom_args, _ = _build_unified_source(db, scope="active", topic=dom_clean, public_only=public_only)
            scoped_total = int(db.execute(f"SELECT COUNT(*) FROM ({dom_sql})", dom_args).fetchone()[0] or 0)
        else:
            scoped_total = all_total
    return {
        "all_total": all_total,
        "scoped_total": scoped_total,
        "public_count": int(row["cnt_public"] or 0),
        "local_count": int(row["cnt_local"] or 0),
        "l3_count": int(row["cnt_l3"] or 0),
        "l2_count": int(row["cnt_l2"] or 0),
        "archived_vault_count": int(row["cnt_arch"] or 0),
        "by_topic": [(str(r["primary_topic"] or "未分类"), int(r["cnt"] or 0)) for r in topic_rows],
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


def item_reading_briefs(db: Any, item_ids: list[str], *, current_only: bool = False) -> dict[str, Any]:
    if not item_ids:
        return {}
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    sources = "reading_item_sources ris"
    linked = "reading_item_external_revisions ris"
    if current_only:
        current = """JOIN items i ON i.id=ris.item_id
            JOIN item_revisions ir ON ir.revision_id=i.revision_id
            AND ris.item_source_hash=json_extract(ir.metadata,'$.source_sha256')"""
        sources += " " + current + """ JOIN reading_source_revisions rs ON rs.id=ris.source_id
            AND rs.source_hash=ris.item_source_hash AND rs.text_hash=ir.text_hash"""
        linked += " " + current
    queries = (
        ({"reading_item_sources", "reading_reports"} | ({"reading_source_revisions"} if current_only else set()),
         "reading", "rr.report_json", sources,
         "JOIN reading_reports rr ON rr.source_id=ris.source_id AND rr.status='ready' AND rr.report_json IS NOT NULL",
         "rr.created_at DESC, rr.id"),
        ({"reading_item_external_revisions", "external_reading_reports"},
         "external", "er.markdown", linked,
         "JOIN external_reading_reports er ON er.revision=ris.external_revision", "er.updated_at DESC, er.revision"),
        ({"reading_item_sources", "external_reading_reports"} | ({"reading_source_revisions"} if current_only else set()),
         "external", "er.markdown", sources,
         "JOIN external_reading_reports er ON er.revision IN ('source:' || ris.source_id, 'original:' || ris.item_source_hash)",
         "er.updated_at DESC, er.revision"),
    )
    result = {}
    for required, kind, field, source, join, order in queries:
        if not required <= tables:
            continue
        missing = [iid for iid in item_ids if iid not in result]
        for offset in range(0, len(missing), 500):
            ids = missing[offset:offset + 500]
            ph = ",".join("?" for _ in ids)
            for iid, value in db.execute(
                f"SELECT ris.item_id,{field} FROM {source} {join} WHERE ris.item_id IN ({ph}) ORDER BY {order}", ids
            ):
                if iid in result:
                    continue
                if kind == "reading":
                    try:
                        report = json.loads(value)
                    except (ValueError, TypeError, AttributeError):
                        continue
                    if not isinstance(report, dict):
                        continue
                    thesis = report.get("thesis")
                    value = report.get("edited_markdown") or report.get("markdown") or ""
                    if current_only and not value and isinstance(thesis, dict):
                        findings = [str(f.get("text") or "") for f in report.get("findings") or [] if isinstance(f, dict)]
                        brief = (str(thesis.get("text") or ""), findings[:3])
                        if any(brief):
                            result[iid] = (kind, brief)
                        continue
                brief = _extract_reading_brief(value if isinstance(value, str) else "")
                if any(brief):
                    result[iid] = (kind, brief)
    return result


def _attach_reading_and_covers(workspace: Any, db: Any, docs: list[dict[str, Any]], item_urls: dict[str, str]) -> None:
    """为当前页智库文档批量挂载 reading_oneliner / reading_claims / cover_hash（0 Token）。"""
    item_ids = sorted({str(d.get("source_item_id") or "") for d in docs if d.get("source_item_id")})
    urls = sorted({
        (d.get("origin_url") or item_urls.get(str(d.get("source_item_id") or ""), "")).strip()
        for d in docs
        if (d.get("origin_url") or item_urls.get(str(d.get("source_item_id") or ""), "")).strip()
    })
    brief_by_item = {key: brief for key, (_, brief) in item_reading_briefs(db, item_ids).items()}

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
            "topic": domain,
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


def _filter_dismissed_subtopics(workspace: WorkspaceStore, clusters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    with workspace.connection() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='studio_idea_tombstones'").fetchone():
            return clusters
        dismissed = {
            r[0] for r in db.execute("SELECT topic_key FROM studio_idea_tombstones WHERE topic_key LIKE 'subtopic|%'").fetchall()
        }
    if not dismissed:
        return clusters
    return [
        {**cl, "subtopics": [s for s in (cl.get("subtopics") or []) if f"subtopic|{cl['topic']}|{s['title']}" not in dismissed]}
        for cl in clusters
    ]


def topic_clusters(
    workspace: WorkspaceStore,
    *,
    limit: int = 24,
    include_archive: bool = True,
    column_name: str = "",
) -> list[dict[str, Any]]:
    """汇总智库专题专栏与专栏内高价值聚合选题（按 search_generation 复用 topic_cluster_cache）。"""
    cap = 1 if column_name else max(1, min(30, limit))
    cache_key = f"topic_clusters:v1:{int(bool(include_archive))}:{cap}"
    if column_name:
        cache_key += f":{column_name}"
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    src_gen = -1
    rt = None
    try:
        rt = get_search_runtime(workspace)
        with workspace.connection() as db:
            g_row = db.execute("SELECT version FROM search_generation WHERE id=1").fetchone()
            src_gen = int(g_row[0]) if g_row else 0
        with rt.catalog.connection() as idx_db:
            crow = idx_db.execute(
                "SELECT payload_json, updated_at FROM topic_cluster_cache WHERE cache_key=?",
                (cache_key,),
            ).fetchone()
            if crow and str(crow["updated_at"] or "")[:10] == today:
                cached = json.loads(crow["payload_json"])
                if cached.get("gen") == src_gen:
                    return _filter_dismissed_subtopics(workspace, cached["clusters"])
    except Exception:
        rt = None

    with workspace.connection() as db:
        column_filter = f"AND {catalog.DOMAIN}" if column_name else ""
        rows = db.execute(
            f"""SELECT ir.metadata FROM items i
               JOIN item_revisions ir ON ir.revision_id=i.revision_id
               {catalog.JOIN}
               WHERE {catalog.SCOPES['active']} {column_filter} ORDER BY i.updated_at DESC""",
            catalog.domain_args(column_name) if column_name else (),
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
            (m.get("primary_topic") or "").strip(),
            topics_map.get(m["id"]),
        )
        page = page_by_source.get(m["id"])
        trust_tier = (
            page.get("trust_tier") or "ai_anchored"
            if page
            else m.get("trust_tier") or "archived_vault"
        )
        is_recent = (m.get("updated_at") or "") >= recent_cutoff
        for dom in all_topics:
            if not dom or dom == "未分类" or (column_name and dom != column_name):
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

    for dom, entries in sorted_domains[:cap]:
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
                "topic": dom,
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
    if rt is not None and src_gen >= 0 and (clusters or not column_name):
        try:
            with rt.catalog.connection(write=True) as idx_db:
                idx_db.execute(
                    """INSERT INTO topic_cluster_cache(cache_key, payload_json, doc_count, updated_at)
                       VALUES (?,?,?,?)
                       ON CONFLICT(cache_key) DO UPDATE SET
                         payload_json=excluded.payload_json, doc_count=excluded.doc_count, updated_at=excluded.updated_at""",
                    (cache_key, json.dumps({"gen": src_gen, "clusters": clusters}, ensure_ascii=False), len(rows), datetime.now(timezone.utc).isoformat()),
                )
        except Exception:
            pass
    return _filter_dismissed_subtopics(workspace, clusters)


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
