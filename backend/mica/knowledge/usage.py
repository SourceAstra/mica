"""本地使用谱系（Usage Lineage）、显式反馈与纯函数派生指标（§15.4）。

严格仅保存在本地 SQLite，严禁写入配置包、共享缓存或外发日志。
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from mica.knowledge.discovery_papers import _ARXIV_VERSION, arxiv_id
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _now

LOGGER = logging.getLogger(__name__)

_TRACKING_PARAMS = frozenset({"ref", "fbclid", "gclid", "spm"})
_VALID_VISIBILITY = ("public_source", "local_only")

ACTION_WEIGHTS: dict[str, float] = {
    "cited_in_output": 1.0,
    "verify_l3": 1.0,
    "deep_intel_keep": 0.9,
    "wechat_pushed": 0.9,
    "feedback_high_value": 0.9,
    "kept_to_vault": 0.8,
    "cited_in_answer": 0.6,
    "idea_adopted": 0.6,
    "mcp_fetched": 0.5,
    "feedback_useful": 0.5,
    "saved": 0.4,
    "reader_followup": 0.3,
    "opened": 0.2,
    "opened_original": 0.2,
    "question_closed": 0.2,
    "feedback_medium_value": 0.2,
    "feedback_known": 0.0,
    "reading_completed": 0.0,
    "question_insufficient": -0.3,
    "idea_dismissed": -0.3,
    "feedback_too_shallow": -0.4,
    "question_dismiss": -0.5,
    "feedback_irrelevant": -0.6,
    "archive_cleanup": -0.6,
    "deep_intel_dismiss": -0.6,
    "retract": -0.8,
    "feedback_no_value": -0.8,
}
FEEDBACK_VERDICTS = {
    "high_value",
    "medium_value",
    "no_value",
    "insufficient",
    "useful",
    "known",
    "irrelevant",
    "too_shallow",
    "too_deep",
    "error_report",
}
VALID_TARGET_TYPES = (
    "knowledge_page",
    "claim",
    "evidence",
    "delta",
    "signal_cluster",
    "candidate",
    "source",
    "idea",
    "item",
    "question",
    "deep_intel",
)
_INTERACTION_ACTIONS = (
    "kept_to_vault",
    "cited_in_output",
    "cited_in_answer",
    "opened_original",
    "verify_l3",
    "feedback_useful",
    "feedback_known",
    "feedback_too_shallow",
    "feedback_irrelevant",
    "feedback_high_value",
    "feedback_medium_value",
    "feedback_no_value",
)


def _normalize_visibility(visibility: str | None) -> str:
    return visibility if visibility in _VALID_VISIBILITY else "local_only"


_FEEDBACK_EVAL_SPECS: dict[str, tuple[str, str]] = {
    "high_value": ("high_value", ""),
    "useful": ("medium_value", ""),
    "medium_value": ("medium_value", ""),
    "known": ("medium_value", "已知"),
    "too_shallow": ("medium_value", "太浅"),
    "no_value": ("no_value", ""),
    "irrelevant": ("no_value", "剔除"),
}


def evaluation_from_feedback(verdict: str, reason: str = "") -> tuple[str, str]:
    """将轻反馈 / 伴读评价统一映射为 (rating, reason) 单一评价事实。"""
    rating, default_reason = _FEEDBACK_EVAL_SPECS.get(verdict, ("medium_value", ""))
    clean_reason = (reason or "").strip()[:1000] or default_reason
    return rating, clean_reason


def canonical_article_key(
    *,
    url: str = "",
    target_type: str = "",
    target_id: str = "",
    visibility: str = "public_source",
    item_id: str = "",
) -> str:
    """生成跨发现页与智库页统一的文章唯一键（P01：`local_only` 严禁使用 URL）。"""
    if _normalize_visibility(visibility) != "public_source":
        key = (item_id or target_id or "").strip()
        return key or f"{target_type}:{target_id}"
    raw_url = (url or "").strip()
    if raw_url:
        probe_url = raw_url
        try:
            parts = urlsplit(raw_url)
            if parts.scheme.lower() == "http" and (parts.hostname or "").lower() in (
                "arxiv.org",
                "www.arxiv.org",
                "export.arxiv.org",
            ):
                probe_url = urlunsplit(("https", parts.netloc.lower(), parts.path, parts.query, ""))
        except ValueError:
            parts = None
        aid = arxiv_id(probe_url)
        if aid:
            return f"https://arxiv.org/abs/{_ARXIV_VERSION.sub('', aid)}"
        if parts is not None and parts.scheme and parts.netloc:
            kept_q = [
                (k, v)
                for k, v in parse_qsl(parts.query, keep_blank_values=True)
                if k.lower() not in _TRACKING_PARAMS and not k.lower().startswith("utm_")
            ]
            path = re.sub(r"/+$", "", parts.path) or "/"
            return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, urlencode(kept_q), ""))
    return f"{target_type}:{target_id}"


def _json_dict(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def _json_list(raw: Any) -> list[Any]:
    if not raw:
        return []
    if isinstance(raw, list):
        return raw
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except (ValueError, TypeError):
        return []


class UsageStore:
    def __init__(self, workspace: WorkspaceStore):
        self.workspace = workspace

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS usage_events (
                    id TEXT PRIMARY KEY,
                    target_type TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    release_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    weight REAL NOT NULL,
                    actor TEXT NOT NULL,
                    context_ref TEXT,
                    at TEXT NOT NULL,
                    visibility TEXT NOT NULL DEFAULT 'public_source',
                    meta_json TEXT NOT NULL DEFAULT '{}'
                )"""
            )
            event_cols = {r[1] for r in db.execute("PRAGMA table_info(usage_events)")}
            for name, declaration in (
                ("visibility", "TEXT NOT NULL DEFAULT 'public_source'"),
                ("meta_json", "TEXT NOT NULL DEFAULT '{}'"),
            ):
                if name not in event_cols:
                    db.execute(f"ALTER TABLE usage_events ADD COLUMN {name} {declaration}")
            db.execute(
                "CREATE INDEX IF NOT EXISTS usage_target_idx ON usage_events(target_id, action, at DESC)"
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS feedback_records (
                    id TEXT PRIMARY KEY,
                    target_type TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    verdict TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    rule_id TEXT,
                    at TEXT NOT NULL
                )"""
            )
            columns = {r[1] for r in db.execute("PRAGMA table_info(feedback_records)")}
            for name, declaration in (
                ("evidence_json", "TEXT"),
                ("updated_at", "TEXT"),
                ("revoked_at", "TEXT"),
                ("article_key", "TEXT"),
                ("visibility", "TEXT NOT NULL DEFAULT 'public_source'"),
            ):
                if name not in columns:
                    db.execute(f"ALTER TABLE feedback_records ADD COLUMN {name} {declaration}")
            db.execute("UPDATE feedback_records SET updated_at=at WHERE updated_at IS NULL")
            db.execute("CREATE INDEX IF NOT EXISTS feedback_changed_idx ON feedback_records(updated_at,id)")
            db.execute("CREATE INDEX IF NOT EXISTS feedback_article_idx ON feedback_records(article_key,at,id)")
            db.execute(
                """CREATE TABLE IF NOT EXISTS reading_evaluations (
                    article_key TEXT PRIMARY KEY,
                    target_type TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    visibility TEXT NOT NULL DEFAULT 'public_source',
                    rating TEXT NOT NULL CHECK(rating IN ('high_value','medium_value','no_value')),
                    reason TEXT NOT NULL DEFAULT '',
                    concepts_json TEXT NOT NULL DEFAULT '[]',
                    domain TEXT NOT NULL DEFAULT '',
                    topic_branch TEXT NOT NULL DEFAULT '',
                    taste_applied INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_reading_eval_target ON reading_evaluations(target_type, target_id)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_reading_eval_updated ON reading_evaluations(updated_at DESC)"
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS signal_exposures (
                    day TEXT NOT NULL,
                    cluster_id TEXT NOT NULL,
                    domain TEXT NOT NULL DEFAULT '',
                    topic_branch TEXT NOT NULL DEFAULT '',
                    concepts_json TEXT NOT NULL DEFAULT '[]',
                    exposed_at TEXT NOT NULL,
                    PRIMARY KEY (day, cluster_id)
                )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_signal_exposures_day ON signal_exposures(day DESC)"
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS miss_events (
                    id TEXT PRIMARY KEY,
                    origin TEXT NOT NULL,
                    query TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    at TEXT NOT NULL,
                    visibility TEXT NOT NULL DEFAULT 'local_only'
                )"""
            )
            miss_columns = {row[1] for row in db.execute("PRAGMA table_info(miss_events)")}
            if "visibility" not in miss_columns:
                db.execute("ALTER TABLE miss_events ADD COLUMN visibility TEXT NOT NULL DEFAULT 'local_only'")

    def record_event(
        self,
        *,
        target_type: str,
        target_id: str,
        release_id: str,
        action: str,
        actor: str = "user",
        context_ref: str | None = None,
        visibility: str = "public_source",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if target_type not in VALID_TARGET_TYPES:
            raise WorkspaceError("使用记录目标类型无效", 422)
        if action not in ACTION_WEIGHTS:
            raise WorkspaceError("使用动作类型无效", 422)
        vis = _normalize_visibility(visibility)
        ts = _now()
        window_start = (
            datetime.now(timezone.utc) - timedelta(days=30)
        ).isoformat(timespec="microseconds")
        day_prefix = ts[:10]
        weight = ACTION_WEIGHTS[action]

        with self.workspace.connection(write=True) as db:
            # 防刷去重：同目标同动作在 30 天内只计一次权重；MCP 同客户端同日同目标只计一次；伴读追问允许同日多次但去重 context_ref
            if actor.startswith("mcp:"):
                existing = db.execute(
                    """SELECT * FROM usage_events
                       WHERE target_id=? AND action=? AND actor=? AND substr(at,1,10)=?
                       LIMIT 1""",
                    (target_id, action, actor, day_prefix),
                ).fetchone()
            elif action == "reader_followup":
                existing = (
                    db.execute(
                        """SELECT * FROM usage_events
                           WHERE target_id=? AND action=? AND context_ref=? AND at>=?
                           LIMIT 1""",
                        (target_id, action, context_ref, window_start),
                    ).fetchone()
                    if context_ref
                    else None
                )
            else:
                existing = db.execute(
                    """SELECT * FROM usage_events
                       WHERE target_id=? AND action=? AND at>=?
                       LIMIT 1""",
                    (target_id, action, window_start),
                ).fetchone()
            if existing is not None:
                return dict(existing) | {"deduplicated": True}

            if (
                vis == "public_source"
                and target_type in ("knowledge_page", "item", "evidence")
                and action in ("verify_l3", "retract", "cited_in_output", "cited_in_answer", "mcp_fetched", "wechat_pushed")
            ):
                identity_type = "item" if target_type == "evidence" else target_type
                try:
                    identity = self.resolve_article_identity(identity_type, target_id, connection=db)
                except WorkspaceError as exc:
                    if exc.status != 404:
                        raise
                    identity = {"visibility": "local_only"}
                vis = identity["visibility"]
                meta = {
                    key: identity[key]
                    for key in ("article_key", "domain", "topic_branch", "title", "summary", "signal_type", "concepts")
                } if vis == "public_source" else None
            meta_json = json.dumps(meta or {}, ensure_ascii=False)
            event = {
                "id": _id(),
                "target_type": target_type,
                "target_id": target_id,
                "release_id": release_id,
                "action": action,
                "weight": weight,
                "actor": actor,
                "context_ref": context_ref,
                "at": ts,
                "visibility": vis,
                "meta_json": meta_json,
            }
            db.execute(
                """INSERT INTO usage_events
                   (id,target_type,target_id,release_id,action,weight,actor,context_ref,at,visibility,meta_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    event["id"],
                    target_type,
                    target_id,
                    release_id,
                    action,
                    weight,
                    actor,
                    context_ref,
                    ts,
                    vis,
                    meta_json,
                ),
            )
            return event | {"deduplicated": False}

    def record_feedback(
        self,
        *,
        target_type: str,
        target_id: str,
        verdict: str,
        reason: str = "",
        actor: str = "user",
        release_id: str = "",
        rule_id: str | None = None,
        evidence: dict[str, Any] | None = None,
        visibility: str = "public_source",
        article_key: str | None = None,
        connection: Any = None,
    ) -> dict[str, Any]:
        if verdict not in FEEDBACK_VERDICTS:
            raise WorkspaceError("反馈类型无效", 422)
        vis = _normalize_visibility(visibility)
        ts = _now()
        record = {
            "id": _id(),
            "target_type": target_type,
            "target_id": target_id,
            "verdict": verdict,
            "reason": reason.strip()[:1000],
            "actor": actor,
            "rule_id": rule_id,
            "at": ts,
            "visibility": vis,
        }
        with (nullcontext(connection) if connection is not None else self.workspace.connection(write=True)) as db:
            if vis == "public_source":
                evidence = evidence or self.feedback_evidence(db, target_type, target_id)
            else:
                evidence = None
            resolved_key = article_key or canonical_article_key(
                url=str((evidence or {}).get("url") or ""),
                target_type=target_type,
                target_id=target_id,
                visibility=vis,
                item_id=str((evidence or {}).get("item_id") or ""),
            )
            record["article_key"] = resolved_key
            db.execute(
                """INSERT INTO feedback_records
                   (id,target_type,target_id,verdict,reason,actor,rule_id,at,evidence_json,updated_at,article_key,visibility)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    record["id"],
                    target_type,
                    target_id,
                    verdict,
                    record["reason"],
                    actor,
                    rule_id,
                    ts,
                    json.dumps(evidence, ensure_ascii=False) if evidence else None,
                    ts,
                    resolved_key,
                    vis,
                ),
            )
            action_map = {
                "useful": "feedback_useful",
                "known": "feedback_known",
                "too_shallow": "feedback_too_shallow",
                "irrelevant": "feedback_irrelevant",
                "high_value": "feedback_high_value",
                "medium_value": "feedback_medium_value",
                "no_value": "feedback_no_value",
                "insufficient": "question_insufficient",
            }
            action = action_map.get(verdict)
            if action and target_type in VALID_TARGET_TYPES:
                since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(timespec="microseconds")
                existing = db.execute(
                    "SELECT id FROM usage_events WHERE target_id=? AND action=? AND at>=? LIMIT 1",
                    (target_id, action, since),
                ).fetchone()
                if existing is None:
                    meta_json = json.dumps({"article_key": resolved_key}, ensure_ascii=False)
                    db.execute(
                        """INSERT INTO usage_events
                           (id,target_type,target_id,release_id,action,weight,actor,context_ref,at,visibility,meta_json)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            _id(),
                            target_type,
                            target_id,
                            release_id or target_id,
                            action,
                            ACTION_WEIGHTS[action],
                            actor,
                            record["id"],
                            ts,
                            vis,
                            meta_json,
                        ),
                    )
        return record

    def record_candidate_reading(self, candidate_id: str, *, material_revision: int | None = None) -> dict[str, Any] | None:
        """Call after genuine reading activity, never merely opening the workbench."""
        return self._record_candidate_value(candidate_id, "behavior:reading", material_revision)

    def record_candidate_kept(self, candidate_id: str, *, material_revision: int | None = None) -> dict[str, Any] | None:
        """Call after vault persistence succeeds; storing the original alone is not adoption."""
        return self._record_candidate_value(candidate_id, "behavior:reading_kept", material_revision)

    def _record_candidate_value(self, candidate_id: str, actor: str, material_revision: int | None) -> dict[str, Any] | None:
        try:
            return self._save_candidate_value(candidate_id, actor, material_revision)
        except sqlite3.Error:
            LOGGER.exception("伴读使用记录写入失败 candidate_id=%s", candidate_id)
            return None

    def _save_candidate_value(self, candidate_id: str, actor: str, material_revision: int | None) -> dict[str, Any] | None:
        with self.workspace.connection(write=True) as db:
            evidence = self.feedback_evidence(db, "candidate", candidate_id)
            if evidence is None or (material_revision is not None and evidence["material_revision"] != material_revision):
                return None
            key = canonical_article_key(
                url=str(evidence.get("url") or ""),
                target_type="candidate",
                target_id=candidate_id,
                visibility="public_source",
            )
            revision = evidence["material_revision"]
            if actor == "behavior:reading_kept" and db.execute(
                """SELECT 1 FROM feedback_records WHERE article_key=? AND actor='behavior:reading'
                   AND revoked_at IS NULL AND json_extract(evidence_json,'$.material_revision')=?
                   AND json_extract(evidence_json,'$.candidate_id')=? LIMIT 1""",
                (key, revision, candidate_id),
            ).fetchone() is None:
                return None
            existing = db.execute(
                """SELECT * FROM feedback_records WHERE article_key=? AND actor=? AND revoked_at IS NULL
                   AND json_extract(evidence_json,'$.material_revision')=?
                   AND json_extract(evidence_json,'$.candidate_id')=? ORDER BY at DESC,id DESC LIMIT 1""",
                (key, actor, revision, candidate_id),
            ).fetchone()
            if existing is not None:
                return dict(existing) | {"deduplicated": True}
            record = self.record_feedback(
                target_type="candidate",
                target_id=candidate_id,
                verdict="useful",
                actor=actor,
                evidence=evidence,
                visibility="public_source",
                article_key=key,
                connection=db,
            )
            return record | {"deduplicated": False}

    def resolve_article_identity(
        self,
        target_type: str,
        target_id: str,
        *,
        connection: Any = None,
    ) -> dict[str, Any]:
        """跨发现/简报/智库解析同一篇文章的统一身份与 P01 可见性。"""
        if target_type not in ("candidate", "signal_cluster", "item", "knowledge_page"):
            raise WorkspaceError("不支持的文章目标类型", 422)

        with (nullcontext(connection) if connection is not None else self.workspace.connection()) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            url = ""
            title = ""
            summary = ""
            domain = ""
            topic_branch = ""
            signal_type = ""
            concepts: list[str] = []
            item_id = ""
            candidate_id = ""
            cluster_ids: list[str] = []
            visibility = "public_source"

            def _load_screening(cand_id: str, mat_rev: int | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
                if "discovery_screenings" not in tables or not cand_id:
                    return {}, {}
                if mat_rev is not None:
                    scr = db.execute(
                        "SELECT brief_json, score_json FROM discovery_screenings WHERE candidate_id=? AND material_revision=?",
                        (cand_id, mat_rev),
                    ).fetchone()
                else:
                    scr = db.execute(
                        "SELECT brief_json, score_json FROM discovery_screenings WHERE candidate_id=? ORDER BY material_revision DESC LIMIT 1",
                        (cand_id,),
                    ).fetchone()
                if not scr:
                    return {}, {}
                return _json_dict(scr["brief_json"]), _json_dict(scr["score_json"])

            def _find_clusters_for_candidate(cand_id: str, cand_url: str) -> list[str]:
                if "signal_cluster_members" not in tables:
                    return []
                cids: list[str] = []
                if cand_id:
                    cids.extend(
                        r[0]
                        for r in db.execute(
                            "SELECT DISTINCT cluster_id FROM signal_cluster_members WHERE candidate_id=? AND is_primary=1",
                            (cand_id,),
                        ).fetchall()
                    )
                if cand_url and "signal_clusters" in tables and "feed_candidates" in tables:
                    canon = canonical_article_key(url=cand_url, visibility="public_source")
                    rows = db.execute(
                        """SELECT DISTINCT m.cluster_id, c.url
                           FROM signal_cluster_members m
                           JOIN feed_candidates c ON c.id=m.candidate_id
                           WHERE m.is_primary=1"""
                    ).fetchall()
                    for r in rows:
                        if r["url"] and canonical_article_key(url=r["url"], visibility="public_source") == canon:
                            if r["cluster_id"] not in cids:
                                cids.append(r["cluster_id"])
                return cids

            def _find_item_for_candidate(cand_id: str, cand_url: str) -> str:
                if cand_id and "paper_downloads" in tables:
                    pd = db.execute(
                        "SELECT item_id FROM paper_downloads WHERE candidate_id=? AND item_id IS NOT NULL LIMIT 1",
                        (cand_id,),
                    ).fetchone()
                    if pd and pd["item_id"]:
                        return str(pd["item_id"])
                if "items" in tables and "item_revisions" in tables:
                    if cand_id:
                        row = db.execute(
                            """SELECT i.id FROM items i
                               JOIN item_revisions r ON r.revision_id=i.revision_id
                               WHERE json_extract(r.metadata,'$.filename') IN (?,?) LIMIT 1""",
                            (f"candidate-{cand_id}.txt", f"feed-{cand_id}.txt"),
                        ).fetchone()
                        if row:
                            return str(row["id"])
                    if cand_url:
                        row = db.execute(
                            """SELECT i.id FROM items i
                               JOIN item_revisions r ON r.revision_id=i.revision_id
                               WHERE json_extract(r.metadata,'$.origin_url')=? LIMIT 1""",
                            (cand_url,),
                        ).fetchone()
                        if row:
                            return str(row["id"])
                return ""

            if target_type == "candidate":
                if not {"feed_candidates", "feed_sources"} <= tables:
                    raise WorkspaceError("候选条目不存在", 404)
                row = db.execute(
                    """SELECT c.*, s.domain AS source_domain
                       FROM feed_candidates c JOIN feed_sources s ON s.id=c.source_id
                       WHERE c.id=?""",
                    (target_id,),
                ).fetchone()
                if row is None:
                    raise WorkspaceError("候选条目不存在", 404)
                candidate_id = str(row["id"])
                url = str(row["url"] or "")
                domain = str(row["source_domain"] or "")
                brief, score = _load_screening(candidate_id, row["material_revision"])
                title = str(brief.get("title") or row["title"] or "").strip()
                summary = str(brief.get("summary") or row["excerpt"] or "").strip()
                topic_branch = str(score.get("topic_branch") or brief.get("topic_branch") or "").strip()
                signal_type = str(score.get("signal_type") or brief.get("signal_type") or "").strip()
                concepts = [str(x).strip() for x in (brief.get("concepts") or []) if str(x).strip()]
                cluster_ids = _find_clusters_for_candidate(candidate_id, url)
                item_id = _find_item_for_candidate(candidate_id, url)

            elif target_type == "signal_cluster":
                if "signal_clusters" not in tables:
                    raise WorkspaceError("信号簇不存在", 404)
                sc = db.execute("SELECT * FROM signal_clusters WHERE id=?", (target_id,)).fetchone()
                if sc is None:
                    raise WorkspaceError("信号簇不存在", 404)
                bd = _json_dict(sc["score_breakdown_json"] if "score_breakdown_json" in sc.keys() else "{}")
                primary = None
                if {"signal_cluster_members", "feed_candidates", "feed_sources"} <= tables:
                    primary = db.execute(
                        """SELECT c.*, s.domain AS source_domain
                           FROM signal_cluster_members m
                           JOIN feed_candidates c ON c.id=m.candidate_id
                           JOIN feed_sources s ON s.id=c.source_id
                           WHERE m.cluster_id=?
                           ORDER BY m.is_primary DESC, c.seen_at DESC LIMIT 1""",
                        (target_id,),
                    ).fetchone()
                if primary is not None:
                    candidate_id = str(primary["id"])
                    url = str(primary["url"] or "")
                    brief, score = _load_screening(candidate_id, primary["material_revision"])
                else:
                    brief, score = {}, {}
                title = str(sc["title"] or brief.get("title") or (primary["title"] if primary else "")).strip()
                summary = str(sc["summary"] or brief.get("summary") or (primary["excerpt"] if primary else "")).strip()
                domain = str(sc["domain"] or (primary["source_domain"] if primary else "")).strip()
                topic_branch = str(bd.get("topic_branch") or score.get("topic_branch") or brief.get("topic_branch") or "").strip()
                signal_type = str(sc["signal_type"] or score.get("signal_type") or brief.get("signal_type") or "").strip()
                concepts = [str(x).strip() for x in (brief.get("concepts") or bd.get("concepts") or []) if str(x).strip()]
                item_id = str(sc["kept_item_id"] or "")
                if not item_id and candidate_id:
                    item_id = _find_item_for_candidate(candidate_id, url)
                cluster_ids = [target_id]
                for cid in _find_clusters_for_candidate(candidate_id, url):
                    if cid not in cluster_ids:
                        cluster_ids.append(cid)

            elif target_type == "item":
                row = WorkspaceStore._item(db, target_id)
                meta = _json_dict(row["metadata"])
                item_id = target_id
                visibility = _normalize_visibility(meta.get("visibility", "local_only"))
                url = str(meta.get("origin_url") or "")
                title = str(meta.get("title") or "").strip()
                summary = str(meta.get("summary") or meta.get("excerpt") or "").strip()
                domain = str(meta.get("domain") or "").strip()
                topic_branch = str(meta.get("topic_branch") or "").strip()
                signal_type = str(meta.get("signal_type") or "").strip()
                concepts = [str(x).strip() for x in (meta.get("concepts") or []) if str(x).strip()]

            else:  # knowledge_page
                if not {"knowledge_pages", "knowledge_revisions"} <= tables:
                    raise WorkspaceError("知识页不存在", 404)
                page_row = db.execute(
                    "SELECT r.* FROM knowledge_pages p JOIN knowledge_revisions r ON r.revision_id=p.revision_id WHERE p.id=?",
                    (target_id,),
                ).fetchone()
                if page_row is None:
                    raise WorkspaceError("知识页不存在", 404)
                entry = _json_dict(page_row["metadata"])
                item_id = str(entry.get("source_item_id") or "")
                item_meta: dict[str, Any] = {}
                rev_meta: dict[str, Any] = {}
                if item_id:
                    item_row = WorkspaceStore._item(db, item_id)
                    item_meta = _json_dict(item_row["metadata"])
                    if entry.get("source_revision_id"):
                        rev_row = db.execute(
                            "SELECT metadata FROM item_revisions WHERE item_id=? AND revision_id=?",
                            (item_id, entry.get("source_revision_id")),
                        ).fetchone()
                        if rev_row is not None:
                            rev_meta = _json_dict(rev_row["metadata"])
                # P01：知识页与底层资料任一非 public_source 即强制收口为 local_only
                if (
                    _normalize_visibility(entry.get("visibility")) != "public_source"
                    or _normalize_visibility(item_meta.get("visibility")) != "public_source"
                    or (rev_meta and _normalize_visibility(rev_meta.get("visibility")) != "public_source")
                ):
                    visibility = "local_only"
                else:
                    visibility = "public_source"
                url = str(item_meta.get("origin_url") or rev_meta.get("origin_url") or entry.get("origin_url") or "")
                title = str(entry.get("title") or item_meta.get("title") or "").strip()
                summary = str(entry.get("conditions") or item_meta.get("summary") or item_meta.get("excerpt") or "").strip()
                domain = str(entry.get("domain") or item_meta.get("domain") or "").strip()
                topic_branch = str(entry.get("branch") or entry.get("topic_branch") or item_meta.get("topic_branch") or "").strip()
                signal_type = str(item_meta.get("signal_type") or "").strip()
                concepts = [
                    str(x).strip()
                    for x in (entry.get("concepts") or item_meta.get("concepts") or [])
                    if str(x).strip()
                ]

            if target_type in ("item", "knowledge_page") and visibility == "public_source":
                if item_id and "paper_downloads" in tables:
                    pd = db.execute(
                        "SELECT candidate_id FROM paper_downloads WHERE item_id=? LIMIT 1",
                        (item_id,),
                    ).fetchone()
                    if pd and pd["candidate_id"]:
                        candidate_id = str(pd["candidate_id"])
                if not candidate_id and item_id and "signal_clusters" in tables:
                    sc_row = db.execute(
                        "SELECT id FROM signal_clusters WHERE kept_item_id=? ORDER BY day DESC LIMIT 1",
                        (item_id,),
                    ).fetchone()
                    if sc_row:
                        cluster_ids.append(str(sc_row["id"]))
                        if "signal_cluster_members" in tables:
                            mem = db.execute(
                                "SELECT candidate_id FROM signal_cluster_members WHERE cluster_id=? ORDER BY is_primary DESC LIMIT 1",
                                (sc_row["id"],),
                            ).fetchone()
                            if mem:
                                candidate_id = str(mem["candidate_id"])
                if not candidate_id and url and "feed_candidates" in tables:
                    fc = db.execute(
                        "SELECT id FROM feed_candidates WHERE url=? ORDER BY seen_at DESC LIMIT 1",
                        (url,),
                    ).fetchone()
                    if fc:
                        candidate_id = str(fc["id"])
                if candidate_id:
                    brief, score = _load_screening(candidate_id)
                    if not topic_branch:
                        topic_branch = str(score.get("topic_branch") or brief.get("topic_branch") or "").strip()
                    if not signal_type:
                        signal_type = str(score.get("signal_type") or brief.get("signal_type") or "").strip()
                    if not concepts:
                        concepts = [str(x).strip() for x in (brief.get("concepts") or []) if str(x).strip()]
                    for cid in _find_clusters_for_candidate(candidate_id, url):
                        if cid not in cluster_ids:
                            cluster_ids.append(cid)

            if visibility != "public_source":
                url = ""
                candidate_id = ""
                cluster_ids = []

            fallback_type = "candidate" if visibility == "public_source" and not url and target_type == "signal_cluster" and candidate_id else target_type
            fallback_id = candidate_id if fallback_type == "candidate" and target_type == "signal_cluster" else target_id
            article_key = canonical_article_key(
                url=url,
                target_type=fallback_type,
                target_id=fallback_id,
                visibility=visibility,
                item_id=item_id,
            )
            return {
                "article_key": article_key,
                "target_type": target_type,
                "target_id": target_id,
                "visibility": visibility,
                "url": url,
                "title": title,
                "summary": summary,
                "domain": domain,
                "topic_branch": topic_branch,
                "signal_type": signal_type,
                "concepts": concepts,
                "item_id": item_id,
                "candidate_id": candidate_id,
                "cluster_ids": cluster_ids,
            }

    def save_reading_evaluation(
        self,
        *,
        target_type: str,
        target_id: str,
        rating: str,
        reason: str = "",
        concepts: list[str] | None = None,
        feedback_verdict: str | None = None,
        release_id: str = "",
    ) -> dict[str, Any]:
        """保存跨页去重的三档阅读价值评价；显式评价、卡片轻反馈与顺手入库共享同一真源。"""
        if rating not in ("high_value", "medium_value", "no_value"):
            raise WorkspaceError("评价等级须为 high_value / medium_value / no_value", 422)
        if target_type not in ("candidate", "signal_cluster", "item", "knowledge_page"):
            raise WorkspaceError("评价目标类型无效", 422)
        clean_reason = (reason or "").strip()[:1000]
        ts = _now()
        window_start = (
            datetime.now(timezone.utc) - timedelta(days=30)
        ).isoformat(timespec="microseconds")

        with self.workspace.connection(write=True) as db:
            identity = self.resolve_article_identity(target_type, target_id, connection=db)
            article_key = identity["article_key"]
            visibility = identity["visibility"]

            existing = db.execute(
                "SELECT * FROM reading_evaluations WHERE article_key=?",
                (article_key,),
            ).fetchone()
            previous_rating = existing["rating"] if existing else None
            previous_reason = existing["reason"] if existing else ""
            prev_fb = db.execute(
                """SELECT verdict, reason FROM feedback_records
                   WHERE article_key=? AND actor='user' AND revoked_at IS NULL
                     AND verdict IN ('high_value','medium_value','no_value','useful','irrelevant','known','too_shallow')
                   ORDER BY verdict IN ('known','too_shallow'), at DESC, id DESC LIMIT 1""",
                (article_key,),
            ).fetchone()
            if prev_fb and prev_fb["verdict"] in ("known", "too_shallow"):
                # 旧版曾用一般价值行承载深度反馈，实时画像并未加过一般价值权重。
                if previous_rating == "medium_value":
                    previous_rating = None
                prev_fb = None
            previous_verdict = prev_fb["verdict"] if prev_fb else previous_rating
            previous_fb_reason = (prev_fb["reason"] if prev_fb else "") or previous_reason

            had_unrated_keep = False
            if existing is None and visibility == "public_source":
                rel_ids = [
                    x
                    for x in dict.fromkeys(
                        [target_id, identity["candidate_id"], identity["item_id"], *identity["cluster_ids"]]
                    )
                    if x
                ]
                if rel_ids:
                    ph = ",".join("?" for _ in rel_ids)
                    keep_row = db.execute(
                        f"""SELECT 1 FROM usage_events
                            WHERE action='kept_to_vault' AND at>=?
                              AND (json_extract(meta_json,'$.article_key')=? OR target_id IN ({ph}))
                            LIMIT 1""",
                        (window_start, article_key, *rel_ids),
                    ).fetchone()
                else:
                    keep_row = db.execute(
                        """SELECT 1 FROM usage_events
                           WHERE action='kept_to_vault' AND at>=?
                             AND json_extract(meta_json,'$.article_key')=?
                           LIMIT 1""",
                        (window_start, article_key),
                    ).fetchone()
                had_unrated_keep = keep_row is not None

            raw_concepts = concepts if concepts is not None else identity["concepts"]
            if not raw_concepts and existing is not None:
                raw_concepts = _json_list(existing["concepts_json"])
            clean_concepts = [str(c).strip() for c in raw_concepts if str(c).strip()][:12]
            created_at = existing["created_at"] if existing else ts

            db.execute(
                """INSERT INTO reading_evaluations
                   (article_key,target_type,target_id,visibility,rating,reason,concepts_json,domain,topic_branch,taste_applied,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,0,?,?)
                   ON CONFLICT(article_key) DO UPDATE SET
                    target_type=excluded.target_type,
                    target_id=excluded.target_id,
                    visibility=excluded.visibility,
                    rating=excluded.rating,
                    reason=excluded.reason,
                    concepts_json=excluded.concepts_json,
                    domain=excluded.domain,
                    topic_branch=excluded.topic_branch,
                    taste_applied=0,
                    updated_at=excluded.updated_at""",
                (
                    article_key,
                    target_type,
                    target_id,
                    visibility,
                    rating,
                    clean_reason,
                    json.dumps(clean_concepts, ensure_ascii=False),
                    identity["domain"],
                    identity["topic_branch"],
                    created_at,
                    ts,
                ),
            )

            db.execute(
                """UPDATE feedback_records SET revoked_at=?, updated_at=?
                   WHERE article_key=? AND actor='user'
                     AND verdict IN ('high_value','medium_value','no_value','useful','irrelevant')
                     AND revoked_at IS NULL""",
                (ts, ts, article_key),
            )

            public_evidence: dict[str, Any] | None = None
            if visibility == "public_source":
                if identity["candidate_id"]:
                    public_evidence = self.feedback_evidence(db, "candidate", identity["candidate_id"])
                elif identity["cluster_ids"]:
                    public_evidence = self.feedback_evidence(db, "signal_cluster", identity["cluster_ids"][0])
                public_evidence = {
                    **(public_evidence or {"version": 1}),
                    "article_key": article_key,
                    "url": identity["url"],
                    "title": identity["title"][:500],
                    "excerpt": (public_evidence or {}).get("excerpt") or identity["summary"][:1500],
                    "domain": identity["domain"],
                    "topic": identity["topic_branch"] or identity["domain"],
                    "topic_branch": identity["topic_branch"],
                    "signal_type": identity["signal_type"],
                    "concepts": clean_concepts,
                    "candidate_id": identity["candidate_id"],
                    "item_id": identity["item_id"],
                }

            self.record_feedback(
                target_type=target_type,
                target_id=target_id,
                verdict=feedback_verdict or rating,
                reason=clean_reason,
                actor="user",
                release_id=release_id or target_id,
                evidence=public_evidence,
                visibility=visibility,
                article_key=article_key,
                connection=db,
            )

            eval_dict = {
                "article_key": article_key,
                "target_type": target_type,
                "target_id": target_id,
                "visibility": visibility,
                "rating": rating,
                "reason": clean_reason,
                "concepts": clean_concepts,
                "domain": identity["domain"],
                "topic_branch": identity["topic_branch"],
                "taste_applied": False,
                "created_at": created_at,
                "updated_at": ts,
            }
            return {
                "evaluation": eval_dict,
                "previous_rating": previous_rating,
                "previous_verdict": previous_verdict,
                "previous_reason": previous_fb_reason,
                "had_unrated_keep": had_unrated_keep,
                "identity": identity,
            }

    def save_depth_feedback(self, cluster_id: str, *, verdict: str, reason: str, release_id: str) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            identity = self.resolve_article_identity("signal_cluster", cluster_id, connection=db)
            article_key = identity["article_key"]
            previous = db.execute(
                """SELECT verdict, reason FROM feedback_records
                   WHERE article_key=? AND actor='user' AND revoked_at IS NULL
                     AND verdict IN ('known','too_shallow') ORDER BY at DESC, id DESC LIMIT 1""",
                (article_key,),
            ).fetchone()
            ts = _now()
            db.execute(
                """UPDATE feedback_records SET revoked_at=?, updated_at=?
                   WHERE article_key=? AND actor='user' AND revoked_at IS NULL
                     AND verdict IN ('known','too_shallow')""",
                (ts, ts, article_key),
            )
            evidence = self.feedback_evidence(db, "signal_cluster", cluster_id)
            if evidence:
                evidence.update(
                    signal_type=identity["signal_type"],
                    topic_branch=identity["topic_branch"],
                    concepts=identity["concepts"],
                )
            self.record_feedback(
                target_type="signal_cluster", target_id=cluster_id, verdict=verdict, reason=reason,
                release_id=release_id, evidence=evidence, visibility=identity["visibility"],
                article_key=article_key, connection=db,
            )
            return {
                "identity": identity,
                "evaluation": self._reading_evaluation(db, article_key),
                "previous_verdict": previous["verdict"] if previous else None,
                "previous_reason": previous["reason"] if previous else "",
            }

    def mark_evaluation_taste_applied(self, article_key: str) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                "UPDATE reading_evaluations SET taste_applied=1, updated_at=? WHERE article_key=? AND visibility='public_source'",
                (_now(), article_key),
            )

    @staticmethod
    def fetch_evaluation_map(db: Any, keys: list[str]) -> dict[str, dict[str, Any]]:
        clean = [k for k in dict.fromkeys(keys) if k]
        if not clean:
            return {}
        has_table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='reading_evaluations'"
        ).fetchone()
        if not has_table:
            return {}
        out: dict[str, dict[str, Any]] = {}
        for i in range(0, len(clean), 400):
            chunk = clean[i : i + 400]
            ph = ",".join("?" for _ in chunk)
            for row in db.execute(
                f"""SELECT article_key, rating, reason, visibility, updated_at
                    FROM reading_evaluations WHERE article_key IN ({ph})""",
                chunk,
            ).fetchall():
                out[row["article_key"]] = {
                    "article_key": row["article_key"],
                    "rating": row["rating"],
                    "reason": row["reason"],
                    "visibility": row["visibility"],
                    "updated_at": row["updated_at"],
                }
        return out

    def evaluation_map_for_keys(
        self, keys: list[str], *, connection: Any = None
    ) -> dict[str, dict[str, Any]]:
        clean = [k for k in dict.fromkeys(keys) if k]
        if not clean:
            return {}
        with (nullcontext(connection) if connection is not None else self.workspace.connection()) as db:
            return self.fetch_evaluation_map(db, clean)

    def get_reading_evaluation(self, target_type: str, target_id: str) -> dict[str, Any] | None:
        if target_type not in ("candidate", "signal_cluster", "item", "knowledge_page"):
            return None
        try:
            with self.workspace.connection() as db:
                identity = self.resolve_article_identity(target_type, target_id, connection=db)
                return self._reading_evaluation(db, identity["article_key"])
        except WorkspaceError as exc:
            if exc.status == 404:
                return None
            raise

    @staticmethod
    def _reading_evaluation(db: Any, article_key: str) -> dict[str, Any] | None:
        row = db.execute("SELECT * FROM reading_evaluations WHERE article_key=?", (article_key,)).fetchone()
        if row is None:
            return None
        return {
            "article_key": row["article_key"],
            "target_type": row["target_type"],
            "target_id": row["target_id"],
            "visibility": row["visibility"],
            "rating": row["rating"],
            "reason": row["reason"],
            "concepts": _json_list(row["concepts_json"]),
            "domain": row["domain"],
            "topic_branch": row["topic_branch"],
            "taste_applied": bool(row["taste_applied"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def record_reading_completed(
        self,
        target_type: str,
        target_id: str,
        *,
        visibility: str = "public_source",
        release_id: str = "",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """伴读完成或导入外部报告时记录中性事件（weight=0.0），绝不自动伪造正向偏好。"""
        return self.record_event(
            target_type=target_type,
            target_id=target_id,
            release_id=release_id or target_id,
            action="reading_completed",
            actor="user",
            visibility=visibility,
            meta=meta,
        )

    def record_signal_exposures(self, day: str, clusters: list[dict[str, Any]]) -> None:
        if not day or not clusters:
            return
        ts = _now()
        with self.workspace.connection(write=True) as db:
            for c in clusters:
                cid = str(c.get("id") or "").strip()
                if not cid:
                    continue
                domain = str(c.get("domain") or "").strip()[:200]
                bd = c.get("score_breakdown") if isinstance(c.get("score_breakdown"), dict) else {}
                topic_branch = str(c.get("topic_branch") or bd.get("topic_branch") or "").strip()[:200]
                concepts = c.get("concepts") or bd.get("concepts") or bd.get("matched_concepts") or []
                clean_concepts = [str(x).strip() for x in concepts if str(x).strip()][:8]
                db.execute(
                    """INSERT OR IGNORE INTO signal_exposures
                       (day, cluster_id, domain, topic_branch, concepts_json, exposed_at)
                       VALUES (?,?,?,?,?,?)""",
                    (day, cid, domain, topic_branch, json.dumps(clean_concepts, ensure_ascii=False), ts),
                )

    def detect_silent_fatigue(self, days: int = 3) -> list[dict[str, Any]]:
        """统计近 7 天在 >=days 个不同日期曝光且零交互的概念与专题。"""
        days = max(2, int(days))
        now = datetime.now(timezone.utc)
        since_day = (now - timedelta(days=7)).date().isoformat()
        since_ts = (now - timedelta(days=7)).isoformat(timespec="microseconds")
        with self.workspace.connection() as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "signal_exposures" not in tables:
                return []
            exposures = db.execute(
                "SELECT day, cluster_id, domain, topic_branch, concepts_json FROM signal_exposures WHERE day>=?",
                (since_day,),
            ).fetchall()
            if not exposures:
                return []

            interacted_targets: set[str] = set()
            interacted_keys: set[str] = set()
            for r in db.execute(
                "SELECT target_id, article_key FROM feedback_records WHERE revoked_at IS NULL AND at>=?",
                (since_ts,),
            ).fetchall():
                interacted_targets.add(r["target_id"])
                if r["article_key"]:
                    interacted_keys.add(r["article_key"])
            for r in db.execute(
                "SELECT article_key, target_id FROM reading_evaluations WHERE updated_at>=?",
                (since_ts,),
            ).fetchall():
                interacted_targets.add(r["target_id"])
                interacted_keys.add(r["article_key"])
            ph_act = ",".join("?" for _ in _INTERACTION_ACTIONS)
            for r in db.execute(
                f"SELECT target_id, meta_json FROM usage_events WHERE action IN ({ph_act}) AND at>=?",
                (*_INTERACTION_ACTIONS, since_ts),
            ).fetchall():
                interacted_targets.add(r["target_id"])
                ak = _json_dict(r["meta_json"]).get("article_key")
                if ak:
                    interacted_keys.add(str(ak))

            cluster_map: dict[str, tuple[str, str]] = {}
            if {"signal_cluster_members", "feed_candidates"} <= tables:
                cids = list({r["cluster_id"] for r in exposures})
                ph = ",".join("?" for _ in cids)
                for mr in db.execute(
                    f"""SELECT m.cluster_id, c.id AS candidate_id, c.url
                        FROM signal_cluster_members m JOIN feed_candidates c ON c.id=m.candidate_id
                        WHERE m.cluster_id IN ({ph}) AND m.is_primary=1""",
                    cids,
                ).fetchall():
                    cluster_map[mr["cluster_id"]] = (
                        mr["candidate_id"],
                        canonical_article_key(url=mr["url"] or "", target_type="candidate", target_id=mr["candidate_id"]),
                    )

        topic_days: dict[tuple[str, str], set[str]] = {}
        topic_counts: dict[tuple[str, str], int] = {}
        concept_days: dict[str, set[str]] = {}
        concept_domains: dict[str, str] = {}
        concept_counts: dict[str, int] = {}
        interacted_topics: set[str] = set()
        interacted_concepts: set[str] = set()

        for row in exposures:
            cid = row["cluster_id"]
            cand_id, akey = cluster_map.get(cid, ("", ""))
            has_interacted = (
                cid in interacted_targets
                or (cand_id and cand_id in interacted_targets)
                or (akey and akey in interacted_keys)
            )
            domain = str(row["domain"] or "").strip()
            topic_name = str(row["topic_branch"] or domain).strip()
            concepts = [str(c).strip() for c in _json_list(row["concepts_json"]) if str(c).strip()]
            if has_interacted:
                if topic_name:
                    interacted_topics.add(topic_name.casefold())
                for c in concepts:
                    interacted_concepts.add(c.casefold())
                continue
            if topic_name:
                tkey = (topic_name, domain)
                topic_days.setdefault(tkey, set()).add(row["day"])
                topic_counts[tkey] = topic_counts.get(tkey, 0) + 1
            for c in concepts:
                ck = c.casefold()
                concept_days.setdefault(ck, set()).add(row["day"])
                concept_domains.setdefault(ck, domain)
                concept_counts[ck] = concept_counts.get(ck, 0) + 1

        fatigue: list[dict[str, Any]] = []
        for (topic_name, domain), dset in sorted(topic_days.items(), key=lambda kv: len(kv[1]), reverse=True):
            if topic_name.casefold() in interacted_topics:
                continue
            if len(dset) >= days:
                fatigue.append(
                    {
                        "kind": "topic",
                        "name": topic_name,
                        "domain": domain,
                        "days": len(dset),
                        "exposures": topic_counts[(topic_name, domain)],
                    }
                )
        for ck, dset in sorted(concept_days.items(), key=lambda kv: len(kv[1]), reverse=True):
            if ck in interacted_concepts:
                continue
            if len(dset) >= days:
                fatigue.append(
                    {
                        "kind": "concept",
                        "name": ck,
                        "domain": concept_domains.get(ck, ""),
                        "days": len(dset),
                        "exposures": concept_counts[ck],
                    }
                )
        return fatigue[:20]

    @staticmethod
    def feedback_evidence(db: Any, target_type: str, target_id: str, card: Any = None) -> dict[str, Any] | None:
        """Capture only server-bound public candidate material; missing bindings stay unresolved."""
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"feed_candidates", "feed_sources"} <= tables:
            return None
        if target_type == "signal_cluster" and "signal_cluster_members" in tables:
            candidate = db.execute(
                """SELECT c.*, s.title AS source_title, s.domain AS source_domain
                   FROM signal_cluster_members m JOIN feed_candidates c ON c.id=m.candidate_id
                   JOIN feed_sources s ON s.id=c.source_id
                   WHERE m.cluster_id=? AND m.is_primary=1 ORDER BY c.id LIMIT 1""", (target_id,),
            ).fetchone()
        elif target_type == "candidate":
            candidate = db.execute(
                """SELECT c.*, s.title AS source_title, s.domain AS source_domain
                   FROM feed_candidates c JOIN feed_sources s ON s.id=c.source_id WHERE c.id=?""", (target_id,),
            ).fetchone()
        else:
            return None
        if candidate is None:
            return None
        context = dict(card) if card is not None else {}
        brief = {}
        if "discovery_screenings" in tables:
            screening = db.execute(
                "SELECT brief_json FROM discovery_screenings WHERE candidate_id=? AND material_revision=?",
                (candidate["id"], candidate["material_revision"]),
            ).fetchone()
            if screening and screening["brief_json"]:
                try:
                    stored = json.loads(screening["brief_json"])
                    brief = stored if isinstance(stored, dict) else {}
                except ValueError:
                    pass
        return {
            "version": 1, "candidate_id": candidate["id"], "source_id": candidate["source_id"],
            "material_revision": candidate["material_revision"], "url": candidate["url"],
            "title": candidate["title"][:500], "excerpt": (candidate["excerpt"] or "")[:4000],
            "source_title": candidate["source_title"][:300], "domain": candidate["source_domain"],
            "topic": str(brief.get("topic") or candidate["source_domain"])[:300],
            "topic_branch": str(brief.get("topic_branch") or "")[:120],
            "concepts": [str(x).strip() for x in (brief.get("concepts") or []) if str(x).strip()][:8],
            "screening": {key: str(brief.get(key) or "")[:1500]
                          for key in ("title", "summary", "signal_type", "core_claim", "core_result", "core_result_evidence")},
            "card": {key: str(context.get(key) or "")[:1500]
                     for key in ("title", "summary", "domain", "signal_type")},
        }

    def revoke_feedback(self, *, target_type: str, target_id: str, verdict: str, connection: Any = None) -> int:
        """Retain changed tombstones so an incremental learner can undo its prior contribution."""
        ts = _now()
        with (nullcontext(connection) if connection is not None else self.workspace.connection(write=True)) as db:
            cur = db.execute(
                """UPDATE feedback_records SET revoked_at=?,updated_at=?
                   WHERE target_type=? AND target_id=? AND verdict=? AND revoked_at IS NULL""",
                (ts, ts, target_type, target_id, verdict),
            )
            return int(cur.rowcount or 0)

    def read_dream_feedback(self, *, after_at: str = "", after_id: str = "", until_at: str = "", limit: int = 200) -> dict[str, Any]:
        """Read changed article states by (updated_at,id). Persist cursor after successful learning.

        Revoked rows are tombstones, never a request to revive an older verdict. Unresolved
        legacy rows must not enter model input. All snapshots/reasons remain local until
        the caller explicitly enforces its outbound public-data policy.
        """
        limit = max(1, min(int(limit), 1000))
        cutoff = until_at or _now()
        with self.workspace.connection() as db:
            changed = db.execute(
                """SELECT * FROM feedback_records WHERE
                   (updated_at>? OR (updated_at=? AND id>?)) AND updated_at<=?
                   ORDER BY updated_at,id LIMIT ?""",
                (after_at, after_at, after_id, cutoff, limit + 1),
            ).fetchall()
            page = changed[:limit]
            states: dict[str, dict[str, Any]] = {}
            for row in page:
                item = dict(row)
                vis = _normalize_visibility(item.get("visibility") or "public_source")
                evidence = (
                    (json.loads(item["evidence_json"]) if item["evidence_json"] else self.feedback_evidence(db, item["target_type"], item["target_id"]))
                    if vis == "public_source"
                    else None
                )
                key = str(item["article_key"] or (evidence or {}).get("url") or (evidence or {}).get("candidate_id") or f"{item['target_type']}:{item['target_id']}")
                latest = db.execute(
                    """SELECT * FROM feedback_records WHERE
                       (article_key=? OR (article_key IS NULL AND target_type=? AND target_id=?))
                       AND at<=? ORDER BY at DESC,id DESC LIMIT 1""",
                    (key, item["target_type"], item["target_id"], cutoff),
                ).fetchone()
                if latest is not None:
                    item = dict(latest)
                    vis = _normalize_visibility(item.get("visibility") or "public_source")
                    evidence = (
                        (json.loads(item["evidence_json"]) if item["evidence_json"] else self.feedback_evidence(db, item["target_type"], item["target_id"]))
                        if vis == "public_source"
                        else None
                    )
                revision = (evidence or {}).get("material_revision")
                candidate_id = (evidence or {}).get("candidate_id")
                explicit = db.execute(
                    """SELECT * FROM feedback_records WHERE article_key=? AND actor='user' AND at<=?
                       AND json_extract(evidence_json,'$.material_revision') IS ?
                       AND json_extract(evidence_json,'$.candidate_id') IS ?
                       ORDER BY at DESC,id DESC LIMIT 1""", (key, cutoff, revision, candidate_id),
                ).fetchone()
                observations = db.execute(
                    """SELECT * FROM feedback_records WHERE article_key=? AND at<=?
                       AND actor IN ('behavior:reading','behavior:reading_kept') AND revoked_at IS NULL
                       AND json_extract(evidence_json,'$.material_revision') IS ?
                       AND json_extract(evidence_json,'$.candidate_id') IS ?
                       ORDER BY at DESC,id DESC""", (key, cutoff, revision, candidate_id),
                ).fetchall()
                reading = [r["id"] for r in observations if r["actor"] == "behavior:reading"]
                kept = [r["id"] for r in observations if r["actor"] == "behavior:reading_kept"]
                if explicit is not None:
                    item = dict(observations[0] if explicit["revoked_at"] and reading else explicit)
                    vis = _normalize_visibility(item.get("visibility") or "public_source")
                    evidence = (
                        (json.loads(item["evidence_json"]) if item["evidence_json"] else evidence)
                        if vis == "public_source"
                        else None
                    )
                item["visibility"] = vis
                item["value_from_reading"] = bool(reading)
                item["high_value_from_reading"] = bool(reading and kept)
                item["reading_feedback_ids"] = reading + kept
                item["evidence"] = evidence
                item["evidence_recovered"] = bool(evidence and not item["evidence_json"])
                item["evidence_status"] = "bound" if (evidence and vis == "public_source") else "unresolved"
                item["revoked"] = bool(item["revoked_at"])
                item["article_key"] = key
                states[key] = item
            cursor = {"at": page[-1]["updated_at"], "id": page[-1]["id"]} if page else {"at": after_at, "id": after_id}
        return {"feedbacks": list(states.values()), "cursor": cursor, "has_more": len(changed) > limit}

    def record_miss(
        self, *, origin: str, query: str, domain: str = "", visibility: str = "local_only"
    ) -> None:
        if origin not in ("qa_miss", "mcp_miss") or not query.strip():
            return
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT INTO miss_events(id,origin,query,domain,at,visibility) VALUES (?,?,?,?,?,?)",
                (_id(), origin, query.strip()[:300], domain.strip()[:200], _now(), _normalize_visibility(visibility)),
            )

    def target_summary(self, target_id: str) -> dict[str, Any]:
        with self.workspace.connection() as db:
            rows = db.execute(
                "SELECT action, actor, weight FROM usage_events WHERE target_id=?",
                (target_id,),
            ).fetchall()
        output_count = sum(1 for r in rows if r["action"] == "cited_in_output")
        answer_count = sum(1 for r in rows if r["action"] == "cited_in_answer")
        mcp_count = sum(1 for r in rows if r["action"] == "mcp_fetched")
        weight_sum = round(sum(float(r["weight"]) for r in rows), 2)
        return {
            "total": len(rows),
            "output_count": output_count,
            "answer_count": answer_count,
            "mcp_count": mcp_count,
            "weight_sum": weight_sum,
        }

    def weekly_uvk(self, days: int = 7) -> dict[str, Any]:
        since = (
            datetime.now(timezone.utc) - timedelta(days=days)
        ).isoformat(timespec="microseconds")
        window_30d = (
            datetime.now(timezone.utc) - timedelta(days=30)
        ).isoformat(timespec="microseconds")
        with self.workspace.connection() as db:
            tables = {
                r[0]
                for r in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if "knowledge_revisions" not in tables:
                return {"uvk": 0, "steady_published": 0, "details": []}
            revs = db.execute(
                "SELECT revision_id, page_id, metadata FROM knowledge_revisions"
            ).fetchall()
            steady_targets: list[tuple[str, str, str]] = []
            for r in revs:
                meta = json.loads(r["metadata"])
                if (
                    meta.get("phase", "steady") == "steady"
                    and meta.get("status") == "active"
                    and meta.get("updated_at", "") >= since
                    and meta.get("change_kind") != "NO_CHANGE"
                ):
                    steady_targets.append((r["page_id"], r["revision_id"], meta.get("title", "")))

            uvk_items = []
            for page_id, rev_id, title in steady_targets:
                # 取同一目标不同动作去重后的最高权重和
                rows = db.execute(
                    """SELECT action, MAX(weight) AS w FROM usage_events
                       WHERE (target_id=? OR target_id=? OR release_id=?) AND at>=?
                       GROUP BY action""",
                    (page_id, rev_id, rev_id, window_30d),
                ).fetchall()
                score = round(sum(float(row["w"]) for row in rows), 2)
                if score >= 0.5:
                    uvk_items.append(
                        {"page_id": page_id, "revision_id": rev_id, "title": title, "score": score}
                    )
        return {
            "uvk": len(uvk_items),
            "steady_published": len(steady_targets),
            "details": uvk_items,
        }

    def source_contributions(self) -> list[dict[str, Any]]:
        """计算来源使用贡献，并对 8 周内候选 < 3 条的低频源及锁定源实施保护。"""
        eight_weeks_ago = (
            datetime.now(timezone.utc) - timedelta(weeks=8)
        ).isoformat(timespec="microseconds")
        with self.workspace.connection() as db:
            tables = {
                r[0]
                for r in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if "feed_sources" not in tables:
                return []
            sources = db.execute("SELECT * FROM feed_sources ORDER BY title").fetchall()
            results = []
            for src in sources:
                cand_count = db.execute(
                    "SELECT COUNT(*) FROM feed_candidates WHERE source_id=? AND seen_at>=?",
                    (src["id"], eight_weeks_ago),
                ).fetchone()[0]
                # 关联使用权重：通过 origin_url 匹配到知识页或 item
                item_ids = [
                    r[0]
                    for r in db.execute(
                        """SELECT DISTINCT i.id FROM items i
                           JOIN item_revisions ir ON ir.revision_id=i.revision_id
                           JOIN feed_candidates fc ON fc.url=json_extract(ir.metadata,'$.origin_url')
                           WHERE fc.source_id=?""",
                        (src["id"],),
                    )
                ]
                usage_score = 0.0
                if item_ids and "knowledge_revisions" in tables:
                    placeholders = ",".join("?" for _ in item_ids)
                    page_ids = [
                        r[0]
                        for r in db.execute(
                            f"SELECT DISTINCT page_id FROM knowledge_revisions WHERE json_extract(metadata,'$.source_item_id') IN ({placeholders})",
                            item_ids,
                        )
                    ]
                    if page_ids:
                        p_hold = ",".join("?" for _ in page_ids)
                        row = db.execute(
                            f"SELECT COALESCE(SUM(weight),0) FROM usage_events WHERE target_id IN ({p_hold})",
                            page_ids,
                        ).fetchone()
                        usage_score = round(float(row[0]), 2)
                locked = bool(src["locked"]) if "locked" in src.keys() else False
                low_freq_protected = cand_count < 3
                status_label = (
                    "锁定保护"
                    if locked
                    else ("低频保护（8周<3条）" if low_freq_protected else "正常评估")
                )
                results.append(
                    {
                        "source_id": src["id"],
                        "title": src["title"],
                        "domain": src["domain"],
                        "recent_candidates_8w": cand_count,
                        "usage_score": usage_score,
                        "locked": locked,
                        "low_freq_protected": low_freq_protected,
                        "evaluation_status": status_label,
                    }
                )
            return results

    def delivery_precision(self) -> dict[str, Any]:
        with self.workspace.connection() as db:
            rows = db.execute(
                "SELECT verdict, COUNT(*) AS cnt FROM feedback_records WHERE rule_id IS NOT NULL GROUP BY verdict"
            ).fetchall()
        counts = {r["verdict"]: r["cnt"] for r in rows}
        useful = counts.get("useful", 0) + counts.get("high_value", 0)
        irrelevant = counts.get("irrelevant", 0) + counts.get("no_value", 0)
        total = useful + irrelevant + counts.get("known", 0) + counts.get("medium_value", 0)
        return {
            "useful": useful,
            "known": counts.get("known", 0),
            "irrelevant": irrelevant,
            "total": total,
            "useful_rate": round(useful / total, 2) if total else None,
        }

    def top_misses(
        self, days: int = 30, limit: int = 5, *, public_only: bool = False
    ) -> list[dict[str, Any]]:
        since = (
            datetime.now(timezone.utc) - timedelta(days=days)
        ).isoformat(timespec="microseconds")
        with self.workspace.connection() as db:
            rows = db.execute(
                """SELECT query, domain, origin, COUNT(*) AS count, MAX(at) AS last_at
                   FROM miss_events WHERE at>=? AND (?=0 OR visibility='public_source')
                   GROUP BY lower(query), domain, origin
                   ORDER BY count DESC, last_at DESC LIMIT ?""",
                (since, public_only, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def page_usage_map(self, page_ids: list[str]) -> dict[str, dict[str, Any]]:
        """单次 IN 查询批量汇总知识页的产出引用、问答引用与 MCP 调取数。"""
        clean_ids = [pid for pid in dict.fromkeys(page_ids) if pid]
        empty = {"total": 0, "output_count": 0, "answer_count": 0, "mcp_count": 0, "weight_sum": 0.0}
        if not clean_ids:
            return {}
        out: dict[str, dict[str, Any]] = {pid: dict(empty) for pid in clean_ids}
        placeholders = ",".join("?" for _ in clean_ids)
        with self.workspace.connection() as db:
            rows = db.execute(
                f"SELECT target_id, action, weight FROM usage_events WHERE target_id IN ({placeholders})",
                clean_ids,
            ).fetchall()
        for r in rows:
            slot = out.get(r["target_id"])
            if slot is None:
                continue
            slot["total"] += 1
            slot["weight_sum"] = round(slot["weight_sum"] + float(r["weight"]), 2)
            if r["action"] == "cited_in_output":
                slot["output_count"] += 1
            elif r["action"] == "cited_in_answer":
                slot["answer_count"] += 1
            elif r["action"] == "mcp_fetched":
                slot["mcp_count"] += 1
        return out

    def source_health(self) -> list[dict[str, Any]]:
        """在低频/锁定保护基础上计算 30 日信源信噪比（SNR）与健康度建议。"""
        base = self.source_contributions()
        since_30d = (
            datetime.now(timezone.utc) - timedelta(days=30)
        ).isoformat(timespec="microseconds")
        with self.workspace.connection() as db:
            tables = {
                r[0]
                for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            has_clusters = "signal_clusters" in tables and "signal_cluster_members" in tables
            enriched: list[dict[str, Any]] = []
            for item in base:
                sid = item["source_id"]
                captured_30d = db.execute(
                    "SELECT COUNT(*) FROM feed_candidates WHERE source_id=? AND seen_at>=?",
                    (sid, since_30d),
                ).fetchone()[0]
                selected_30d = db.execute(
                    """SELECT COUNT(*) FROM feed_candidates c
                       JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                       WHERE c.source_id=? AND c.seen_at>=? AND f.decision='selected'""",
                    (sid, since_30d),
                ).fetchone()[0]
                adopted_30d = 0
                shallow_30d = 0
                cand_ids = [
                    r[0]
                    for r in db.execute(
                        "SELECT id FROM feed_candidates WHERE source_id=? AND seen_at>=?",
                        (sid, since_30d),
                    ).fetchall()
                ]
                cluster_ids: list[str] = []
                if has_clusters:
                    cluster_ids = [
                        r[0]
                        for r in db.execute(
                            """SELECT DISTINCT m.cluster_id FROM signal_cluster_members m
                               JOIN feed_candidates c ON c.id=m.candidate_id
                               WHERE c.source_id=? AND c.seen_at>=?""",
                            (sid, since_30d),
                        ).fetchall()
                    ]
                target_ids = list(dict.fromkeys([*cluster_ids, *cand_ids]))
                if target_ids:
                    p = ",".join("?" for _ in target_ids)
                    adopted_events = db.execute(
                        f"""SELECT COUNT(*) FROM usage_events
                            WHERE target_id IN ({p})
                              AND action IN ('kept_to_vault','cited_in_output','feedback_useful','feedback_high_value','verify_l3')
                              AND at>=?""",
                        (*target_ids, since_30d),
                    ).fetchone()[0]
                    extra_high_fb = db.execute(
                        f"""SELECT COUNT(*) FROM feedback_records f
                            WHERE f.target_id IN ({p})
                              AND f.verdict='high_value'
                              AND f.revoked_at IS NULL AND f.at>=?
                              AND NOT EXISTS (
                                  SELECT 1 FROM usage_events u
                                  WHERE u.context_ref=f.id AND u.action='feedback_high_value'
                              )""",
                        (*target_ids, since_30d),
                    ).fetchone()[0]
                    adopted_30d = adopted_events + extra_high_fb
                    shallow_30d = db.execute(
                        f"""SELECT COUNT(*) FROM feedback_records
                            WHERE target_id IN ({p}) AND verdict IN ('irrelevant','no_value')
                              AND revoked_at IS NULL AND at>=?""",
                        (*target_ids, since_30d),
                    ).fetchone()[0]
                adopted_total = adopted_30d + (1 if item["usage_score"] > 0 and adopted_30d == 0 else 0)
                if item["locked"] or item["low_freq_protected"]:
                    snr_pct = None if captured_30d == 0 else int(round(100 * (selected_30d / max(1, captured_30d))))
                    recommendation = "protected"
                elif captured_30d == 0:
                    snr_pct = None
                    recommendation = "healthy"
                else:
                    sel_ratio = selected_30d / captured_30d
                    adopt_bonus = min(0.35, adopted_total * 0.08)
                    shallow_penalty = min(0.45, shallow_30d * 0.06)
                    snr_pct = int(max(3, min(99, round((sel_ratio * 0.75 + adopt_bonus - shallow_penalty) * 100))))
                    if snr_pct >= 75 or adopted_total >= 3:
                        recommendation = "core"
                    elif snr_pct < 25 and captured_30d >= 20 and adopted_total == 0:
                        recommendation = "throttle"
                    else:
                        recommendation = "healthy"
                enriched.append(
                    {
                        **item,
                        "captured_30d": captured_30d,
                        "selected_30d": selected_30d,
                        "adopted_30d": adopted_total,
                        "shallow_30d": shallow_30d,
                        "snr_pct": snr_pct,
                        "recommendation": recommendation,
                    }
                )
        return enriched

    def recent_behavior_summary(self, days: int = 30, *, public_only: bool = True) -> dict[str, Any]:
        since = (
            datetime.now(timezone.utc) - timedelta(days=days)
        ).isoformat(timespec="microseconds")
        vis_sql_events = "AND visibility='public_source'" if public_only else ""
        vis_sql_fb = "AND visibility='public_source'" if public_only else ""
        vis_sql_eval = "AND visibility='public_source'" if public_only else ""
        with self.workspace.connection() as db:
            events: list[dict[str, Any]] = []
            for r in db.execute(
                f"""SELECT id, target_type, target_id, release_id, action, weight, actor, context_ref, at, visibility, meta_json
                    FROM usage_events WHERE at>=? {vis_sql_events} ORDER BY at DESC LIMIT 500""",
                (since,),
            ).fetchall():
                item = dict(r)
                item["meta"] = _json_dict(item.get("meta_json"))
                events.append(item)

            feedbacks: list[dict[str, Any]] = []
            for r in db.execute(
                f"""SELECT id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, article_key, visibility
                    FROM feedback_records WHERE at>=? AND revoked_at IS NULL {vis_sql_fb} ORDER BY at DESC LIMIT 500""",
                (since,),
            ).fetchall():
                item = dict(r)
                item["evidence"] = _json_dict(item.get("evidence_json"))
                feedbacks.append(item)

            evaluations: list[dict[str, Any]] = []
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "reading_evaluations" in tables:
                for r in db.execute(
                    f"""SELECT article_key, target_type, target_id, visibility, rating, reason,
                               concepts_json, domain, topic_branch, taste_applied, created_at, updated_at
                        FROM reading_evaluations WHERE updated_at>=? {vis_sql_eval} ORDER BY updated_at DESC LIMIT 500""",
                    (since,),
                ).fetchall():
                    item = dict(r)
                    item["concepts"] = _json_list(item.get("concepts_json"))
                    item["taste_applied"] = bool(item.get("taste_applied"))
                    evaluations.append(item)

        misses = self.top_misses(days=days, limit=10, public_only=public_only)
        silent_fatigue = self.detect_silent_fatigue(days=3)
        return {
            "events": events,
            "feedbacks": feedbacks,
            "evaluations": evaluations,
            "misses": misses,
            "silent_fatigue": silent_fatigue,
        }
