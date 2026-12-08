"""按收录日与来源读取得到公开情报和处理队列。"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from .discovery_papers import _ARXIV_VERSION, arxiv_id, paper_state
from .intelligence import BRIEF_READY_SQL, LEGACY_TASTE_FILTER_SQL, SCREENING_FILTERED_SQL
from .material_catalog import load_item_topics_map
from .usage import UsageStore, canonical_article_key
from .workspace import WorkspaceError, WorkspaceStore, _json

_TRACKING_PARAMS = frozenset({"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid", "ref", "spm"})


def canonical_signal_url(url: str) -> str:
    """将信号 URL 归一化为去噪后的跨源/跨版本唯一地址（如统一 arXiv v1/v2 与 abs/pdf）。"""
    raw = (url or "").strip()
    if not raw:
        return ""
    aid = arxiv_id(raw)
    if aid:
        return f"https://arxiv.org/abs/{_ARXIV_VERSION.sub('', aid)}"
    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw
    if not parts.scheme or not parts.netloc:
        return raw
    kept_q = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in _TRACKING_PARAMS and not k.lower().startswith("utm_")
    ]
    path = re.sub(r"/+$", "", parts.path) or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, urlencode(kept_q), ""))


def cluster_identity_key(cluster_id: str, candidate_id: str | None, url: str | None) -> str:
    canon = canonical_signal_url(url or "")
    if canon:
        return f"url:{canon}"
    if candidate_id:
        return f"cand:{candidate_id}"
    return f"cluster:{cluster_id}"


def select_unique_active_clusters(
    db: sqlite3.Connection,
    *,
    target_day: str,
    start: str = "",
    end: str = "",
    domain: str = "",
    source_id: str = "",
    tier: str = "",
    include_exploration: bool = True,
    query: str = "",
    exclude_headline: bool = False,
) -> list[sqlite3.Row]:
    """跨天按规范信号实体去重，仅保留最新代表簇；与简报漏斗共享同一套过滤口径。"""
    if not (_has_table(db, "signal_clusters") and _has_table(db, "signal_cluster_members")):
        return []
    q_clean = query.strip()
    rows = db.execute(
        """SELECT sc.*, m.candidate_id AS _primary_candidate_id, c.url AS _primary_url,
                  c.feed_content_revision AS _primary_feed_content_revision
           FROM signal_clusters sc
           LEFT JOIN signal_cluster_members m ON m.cluster_id=sc.id AND m.is_primary=1
           LEFT JOIN feed_candidates c ON c.id=m.candidate_id
           WHERE sc.dismissed=0
             AND ((:start='' AND :source_id='') OR EXISTS (
                 SELECT 1 FROM signal_cluster_members m2 JOIN feed_candidates c2 ON c2.id=m2.candidate_id
                 WHERE m2.cluster_id=sc.id
                   AND (:start='' OR (c2.seen_at>=:start AND c2.seen_at<:end))
                   AND (:source_id='' OR c2.source_id=:source_id)
             ))
             AND (:domain='' OR sc.domain=:domain)
             AND (:tier='' OR sc.tier=:tier)
             AND (:include_exploration=1 OR sc.is_exploration=0)
             AND (:query='' OR instr(lower(sc.title || ' ' || sc.summary || ' ' || sc.why_you), lower(:query))>0)
           ORDER BY sc.day DESC, (sc.kept_item_id IS NOT NULL) DESC, sc.updated_at DESC, sc.id DESC""",
        {
            "start": start,
            "end": end,
            "source_id": source_id,
            "domain": domain,
            "tier": tier,
            "include_exploration": int(include_exploration),
            "query": q_clean,
        },
    ).fetchall()

    headline_keys: set[str] = set()
    if exclude_headline:
        for hr in db.execute(
            """SELECT sc.id, m.candidate_id, c.url
               FROM signal_clusters sc
               LEFT JOIN signal_cluster_members m ON m.cluster_id=sc.id AND m.is_primary=1
               LEFT JOIN feed_candidates c ON c.id=m.candidate_id
               WHERE sc.day=? AND sc.dismissed=0 AND sc.tier IN ('T0','T1')""",
            (target_day,),
        ).fetchall():
            headline_keys.add(cluster_identity_key(hr["id"], hr["candidate_id"], hr["url"]))

    deduped: list[sqlite3.Row] = []
    seen_keys: set[str] = set()
    for row in rows:
        ident = cluster_identity_key(row["id"], row["_primary_candidate_id"], row["_primary_url"])
        if ident in seen_keys:
            continue
        seen_keys.add(ident)
        if exclude_headline and (ident in headline_keys or (row["day"] == target_day and row["tier"] in ("T0", "T1"))):
            continue
        deduped.append(row)

    deduped.sort(
        key=lambda r: (
            r["day"] == target_day,
            int(r["is_exploration"]),
            float(r["score"]),
            str(r["updated_at"]),
        ),
        reverse=True,
    )
    return deduped

PAGE_SIZE = 40
_VIEWS = ("intelligence", "pending", "needs_excerpt", "filtered")
def candidate_visibility_sql(db: sqlite3.Connection) -> str:
    return (
        """
          AND NOT EXISTS (
              SELECT 1 FROM feedback_records fr
              WHERE fr.actor='user' AND fr.revoked_at IS NULL
                AND fr.verdict IN ('no_value','irrelevant')
                AND (
                    (fr.target_type='candidate' AND fr.target_id=c.id)
                    OR json_extract(fr.evidence_json,'$.candidate_id')=c.id
                )
          )"""
        if _has_table(db, "feedback_records")
        else ""
    )


def _entries_sql(db: sqlite3.Connection) -> str:
    return f"""
    WITH entries AS (
        SELECT c.id,c.source_id,c.title,c.url,COALESCE(c.publication_date,c.published_at) AS published_at,
               c.publication_date_source,c.seen_at,c.excerpt,c.excerpt_kind,
               s.title AS source_title,s.domain,s.adapter,
               CASE WHEN {LEGACY_TASTE_FILTER_SQL} THEN 'pending' ELSE COALESCE(f.decision,'pending') END AS status,
               CASE WHEN {LEGACY_TASTE_FILTER_SQL} THEN '画像规则已更新，等待复筛' ELSE f.reason END AS reason,
               f.screened_at,f.model_uid,f.score_json,f.taste_revision,
               CASE WHEN f.decision='selected' AND {BRIEF_READY_SQL} THEN f.brief_json END AS brief_json,
               a.attempts AS excerpt_attempts,a.next_attempt_at AS excerpt_retry_at,
               a.last_attempt_at AS excerpt_attempted_at,a.error AS excerpt_error,a.exhausted AS excerpt_exhausted,
               CASE
                   WHEN {SCREENING_FILTERED_SQL} THEN 'filtered'
                   WHEN c.excerpt='' THEN 'needs_excerpt'
                   WHEN f.decision='selected' AND {BRIEF_READY_SQL} THEN 'intelligence'
                   ELSE 'pending'
               END AS reader_view
        FROM feed_candidates c JOIN feed_sources s ON s.id=c.source_id
        LEFT JOIN discovery_screenings f
            ON f.candidate_id=c.id AND f.material_revision=c.material_revision
        LEFT JOIN discovery_excerpt_attempts a ON a.candidate_id=c.id AND c.excerpt=''
        WHERE (:domain='' OR s.domain=:domain) AND (:source_id='' OR c.source_id=:source_id)
          AND (:start='' OR (c.seen_at>=:start AND c.seen_at<:end))
          AND (:query='' OR instr(lower(c.title || ' ' || s.title || ' ' || c.excerpt
                                        || ' ' || COALESCE(json_extract(f.brief_json,'$.title'),'')
                                        || ' ' || COALESCE(json_extract(f.brief_json,'$.summary'),'')
                                        || ' ' || COALESCE(json_extract(f.brief_json,'$.topic'),'')), lower(:query))>0)
          {candidate_visibility_sql(db)}
    ), ranked AS (
        SELECT *, ROW_NUMBER() OVER (
            PARTITION BY reader_view,domain,CASE WHEN reader_view='intelligence' THEN url ELSE id END
            ORDER BY (excerpt_kind='search'),seen_at DESC,id DESC
        ) AS position FROM entries
    )
"""


def _bounds(day: str, zone: ZoneInfo) -> tuple[str, str]:
    if not day:
        return "", ""
    try:
        start = date.fromisoformat(day)
        if day != start.isoformat():
            raise ValueError
        end = start + timedelta(days=1)
        lower, upper = (
            datetime.combine(value, time.min, tzinfo=zone).astimezone(timezone.utc).isoformat(timespec="microseconds")
            for value in (start, end)
        )
        return lower, upper
    except (ValueError, OverflowError) as exc:
        raise WorkspaceError("收录日期须为 YYYY-MM-DD", 422) from exc


def collection_bounds(zone: str, *, day: str = "", date_range: str = "", now: datetime | None = None) -> tuple[str, str]:
    """将工作区日历日范围转为 UTC 半开区间；精确日期取交集。"""
    if date_range not in ("", "today", "3d", "7d", "30d", "all"):
        raise WorkspaceError("日期范围须为 today / 3d / 7d / 30d / all", 422)
    local_zone = ZoneInfo(zone)
    day_start, day_end = _bounds(day, local_zone)
    if date_range in ("", "all"):
        return day_start, day_end
    today = (now or datetime.now(timezone.utc)).astimezone(local_zone).date()
    days = {"today": 1, "3d": 3, "7d": 7, "30d": 30}[date_range]
    start, _ = _bounds((today - timedelta(days=days - 1)).isoformat(), local_zone)
    _, end = _bounds(today.isoformat(), local_zone)
    return (max(start, day_start), min(end, day_end)) if day else (start, end)


def _has_table(db: sqlite3.Connection, name: str) -> bool:
    return bool(
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
    )


def _build_analysis(
    view: str,
    model_uid: str,
    brief: dict[str, Any] | None,
    score_meta: dict[str, Any] | None,
) -> dict[str, Any]:
    if view == "filtered":
        stage = "filtered"
        substage = "model_filtered" if model_uid else "rule_filtered"
    elif view == "intelligence":
        stage = "passed"
        substage = "model" if (brief and brief.get("method") == "model") else "source"
    else:
        stage = "unprocessed"
        substage = "needs_excerpt" if view == "needs_excerpt" else "pending"

    s = score_meta or {}
    b = brief or {}
    return {
        "stage": stage,
        "substage": substage,
        "why_you": s.get("why_you") or b.get("why_you") or "",
        "relevance": s.get("relevance") if "relevance" in s else b.get("relevance"),
        "novelty": s.get("novelty") if "novelty" in s else b.get("novelty"),
        "depth": s.get("depth") if "depth" in s else b.get("depth"),
        "signal_type": s.get("signal_type") or b.get("signal_type") or "",
        "evidence_level": s.get("evidence_level") or b.get("evidence_level") or "",
        "topic_branch": s.get("topic_branch") or b.get("topic_branch") or "",
        "knowledge_delta": s.get("knowledge_delta") or b.get("knowledge_delta") or "",
        "metrics": list(s.get("metrics") if "metrics" in s else (b.get("metrics") or [])),
    }


def read_pipeline_funnel(
    db: sqlite3.Connection,
    *,
    zone: str,
    day: str = "",
    date_range: str = "",
    domain: str = "",
    source_id: str = "",
) -> dict[str, Any]:
    timezone_info = ZoneInfo(zone)
    today_local = datetime.now(timezone.utc).astimezone(timezone_info).date().isoformat()
    start, end = collection_bounds(zone, day=day, date_range=date_range)
    params = {
        "domain": domain,
        "source_id": source_id,
        "start": start,
        "end": end,
        "query": "",
    }
    entries_sql = _entries_sql(db)
    counts = dict.fromkeys(_VIEWS, 0)
    counts.update(dict(db.execute(
        entries_sql + "SELECT reader_view,COUNT(*) FROM ranked WHERE position=1 GROUP BY reader_view",
        params,
    ).fetchall()))
    unprocessed = counts["pending"] + counts["needs_excerpt"]
    analyzed_passed = counts["intelligence"]
    filtered = counts["filtered"]
    raw_total = unprocessed + analyzed_passed + filtered

    unique_clusters = select_unique_active_clusters(
        db,
        target_day=today_local,
        start=start,
        end=end,
        domain=domain,
        source_id=source_id,
    )
    signal_clusters = len(unique_clusters)
    headline_clusters = sum(
        1 for r in unique_clusters if r["day"] == today_local and r["tier"] in ("T0", "T1")
    )

    return {
        "range": date_range or "all",
        "day": day,
        "today": today_local,
        "timezone": zone,
        "raw_total": raw_total,
        "unprocessed": unprocessed,
        "pending": counts["pending"],
        "needs_excerpt": counts["needs_excerpt"],
        "filtered": filtered,
        "analyzed_passed": analyzed_passed,
        "signal_clusters": signal_clusters,
        "headline_clusters": headline_clusters,
        "explore_clusters": max(0, signal_clusters - headline_clusters),
    }


def _candidate_article_key(row: sqlite3.Row) -> str:
    return canonical_article_key(url=row["url"] or "", target_type="candidate", target_id=row["id"])


def read_intelligence_feed(
    db: sqlite3.Connection,
    *,
    zone: str,
    status: str,
    domain: str,
    source_id: str,
    day: str,
    query: str,
    offset: int,
    date_range: str = "",
    unrated_only: bool = False,
) -> dict[str, Any]:
    if status not in (*_VIEWS, "unprocessed", "current", "all", "selected"):
        raise WorkspaceError("未知的情报状态", 422)
    timezone_info = ZoneInfo(zone)
    today_local = datetime.now(timezone.utc).astimezone(timezone_info).date().isoformat()
    start, end = collection_bounds(zone, day=day, date_range=date_range)
    params = {
        "domain": domain, "source_id": source_id, "start": start, "end": end,
        "query": query.strip()[:160], "status": status, "offset": offset, "limit": PAGE_SIZE + 1,
    }
    entries_sql = _entries_sql(db)
    where_visible = "WHERE position=1"
    if unrated_only:
        # unrated_only 是未评价优先排序，不是过滤：已评价条目置后仍返回
        matching = db.execute(entries_sql + "SELECT id,url FROM ranked WHERE position=1", params)
        keys = {row["id"]: _candidate_article_key(row) for row in matching}
        evaluated = UsageStore.fetch_evaluation_map(db, list(keys.values()))
        params["rated_ids"] = _json([ident for ident, key in keys.items() if key in evaluated])
    counts = dict.fromkeys(_VIEWS, 0)
    counts.update(dict(db.execute(
        entries_sql + f"SELECT reader_view,COUNT(*) FROM ranked {where_visible} GROUP BY reader_view", params
    ).fetchall()))
    rows = db.execute(
        entries_sql + f"""
        SELECT ranked.*, p.source_hash AS paper_hash, p.item_id AS paper_item_id
        FROM ranked LEFT JOIN paper_downloads p ON p.candidate_id=ranked.id
        {where_visible}
          AND (:status='all'
               OR (:status='unprocessed' AND reader_view IN ('pending','needs_excerpt'))
               OR (:status='current' AND status<>'filtered')
               OR (:status='selected' AND status='selected')
               OR reader_view=:status)
        ORDER BY {"ranked.id IN (SELECT value FROM json_each(:rated_ids))," if unrated_only else ""}seen_at DESC,id DESC LIMIT :limit OFFSET :offset
        """,
        params,
    ).fetchall()
    page_rows = rows[:PAGE_SIZE]
    signal_by_candidate: dict[str, dict[str, Any]] = {}
    if page_rows and _has_table(db, "signal_clusters") and _has_table(db, "signal_cluster_members"):
        candidate_ids = [r["id"] for r in page_rows]
        placeholders = ",".join("?" for _ in candidate_ids)
        sig_rows = db.execute(
            f"""SELECT m.candidate_id, sc.id AS cluster_id, sc.day, sc.tier, sc.score,
                       sc.is_exploration, sc.kept_item_id, sc.dismissed
                FROM signal_cluster_members m
                JOIN signal_clusters sc ON sc.id=m.cluster_id
                WHERE m.candidate_id IN ({placeholders})
                ORDER BY sc.day DESC, sc.updated_at DESC""",
            candidate_ids,
        ).fetchall()
        for sr in sig_rows:
            cid = sr["candidate_id"]
            if cid in signal_by_candidate:
                continue
            dismissed = bool(sr["dismissed"])
            signal_by_candidate[cid] = {
                "cluster_id": sr["cluster_id"],
                "day": sr["day"],
                "tier": sr["tier"],
                "score": sr["score"],
                "is_exploration": bool(sr["is_exploration"]),
                "is_headline": bool(
                    sr["day"] == today_local and sr["tier"] in ("T0", "T1") and not dismissed
                ),
                "kept_item_id": sr["kept_item_id"],
                "dismissed": dismissed,
            }

    eval_keys = {row["id"]: _candidate_article_key(row) for row in page_rows}
    eval_map = UsageStore.fetch_evaluation_map(db, list(eval_keys.values()))
    kept_items = WorkspaceStore.anchored_items_by_url(db, [row["url"] for row in page_rows])
    kept_ids = list(kept_items.values()) + [r["paper_item_id"] for r in page_rows if r["paper_item_id"]]
    kept_topics = load_item_topics_map(db, kept_ids)

    candidates = []
    for row in page_rows:
        entry = dict(row)
        entry.pop("position")
        view = entry.pop("reader_view")
        entry["view"] = view
        brief_json = entry.pop("brief_json")
        score_json = entry.pop("score_json")
        brief = json.loads(brief_json) if brief_json else None
        score_meta = json.loads(score_json) if score_json else None
        entry["brief"] = brief
        entry["analysis"] = _build_analysis(view, entry.get("model_uid") or "", brief, score_meta)
        entry["signal"] = signal_by_candidate.get(entry["id"])
        ak = eval_keys.get(entry["id"], "")
        ev_item = eval_map.get(ak)
        entry["evaluation"] = ev_item
        entry["user_verdict"] = ev_item.get("verdict") if ev_item else None
        entry["taste_effect"] = {key: score_meta[key] for key in ("direction_id", "direction_status",
                               "direction_reason", "feedback_refs") if key in score_meta} if score_meta else None
        paper_hash = entry.pop("paper_hash")
        paper_item_id = entry.pop("paper_item_id")
        entry["kept_item_id"] = paper_item_id or kept_items.get(entry["url"])
        entry["kept_topics"] = kept_topics.get(entry["kept_item_id"] or "", [])
        entry["paper"] = paper_state(entry["id"], paper_hash, paper_item_id) if arxiv_id(entry["url"]) else None
        attempts = entry.pop("excerpt_attempts")
        attempt = {
            "attempts": attempts,
            "next_attempt_at": entry.pop("excerpt_retry_at"),
            "last_attempt_at": entry.pop("excerpt_attempted_at"),
            "error": entry.pop("excerpt_error"),
            "exhausted": bool(entry.pop("excerpt_exhausted")),
        }
        entry["excerpt_processing"] = attempt if attempts is not None else None
        entry["collected_day"] = datetime.fromisoformat(row["seen_at"]).astimezone(timezone_info).date().isoformat()
        candidates.append(entry)
    return {
        "candidates": candidates,
        "counts": counts,
        "timezone": zone,
        "next_offset": offset + PAGE_SIZE if len(rows) > PAGE_SIZE else None,
    }
