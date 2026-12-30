"""本地使用谱系（Usage Lineage）、显式反馈与纯函数派生指标（§15.4）。

严格仅保存在本地 SQLite，严禁写入配置包、共享缓存或外发日志。
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections import Counter
from contextlib import nullcontext
from datetime import datetime, timedelta
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from mica.knowledge.adapters import is_primary_source, parse_source_tier
from mica.knowledge.discovery_papers import _ARXIV_VERSION, arxiv_id
from mica.knowledge.discovery_preferences import learning_direction
from mica.knowledge.discovery_lineage import material_batches
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _now, utc_now

LOGGER = logging.getLogger(__name__)

_TRACKING_PARAMS = frozenset({"ref", "fbclid", "gclid", "spm"})
_VALID_VISIBILITY = ("public_source", "local_only")

ACTION_WEIGHTS: dict[str, float] = {
    "cited_in_output": 1.0,
    "verify_l3": 1.0,
    "deep_intel_keep": 0.9,
    "wechat_pushed": 0.9,
    "external_synced": 0.9,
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
    "feedback_too_shallow",
    "feedback_irrelevant",
    "feedback_high_value",
    "feedback_medium_value",
    "feedback_no_value",
)


def _normalize_visibility(visibility: str | None) -> str:
    return visibility if visibility in _VALID_VISIBILITY else "local_only"


ARTICLE_VERDICTS = ("high_value", "useful", "too_shallow", "known", "irrelevant")
_POSITIVE_REASON_CODES = frozenset({"useful_method", "primary_evidence", "credible_comparison"})
PUBLIC_REASON_CODES = {
    "high_value": _POSITIVE_REASON_CODES,
    "useful": _POSITIVE_REASON_CODES,
    "too_shallow": frozenset({"missing_metrics", "missing_tradeoffs", "missing_boundaries"}),
    "irrelevant": frozenset({"off_topic"}),
}
_ARTICLE_VOTE_ALIASES = {"medium_value": "useful", "no_value": "irrelevant"}
STORED_ARTICLE_VERDICTS = (*ARTICLE_VERDICTS, *_ARTICLE_VOTE_ALIASES)
_ARTICLE_VOTE_SQL = ",".join("?" for _ in STORED_ARTICLE_VERDICTS)
_KNOWN_VOTE_SQL = "(verdict='known' OR (verdict='medium_value' AND trim(reason)='已知'))"
# 撤销前的留存不得重新成为正评；「已知」独立，引用和核验仍是独立使用事实。
_AFTER_WITHDRAWAL = f"""NOT EXISTS (
    SELECT 1 FROM feedback_records v WHERE v.article_key={{key}} AND v.actor='user'
    AND v.revoked_at>=keep.at AND NOT {_KNOWN_VOTE_SQL})"""
_LIVE_ADOPTION = _AFTER_WITHDRAWAL.format(key="keep.article_key")
_LIVE_KEEP_EVENT = "(keep.action<>'kept_to_vault' OR " + _AFTER_WITHDRAWAL.format(
    key="CASE WHEN json_valid(keep.meta_json) THEN json_extract(keep.meta_json,'$.article_key') END"
) + ")"
_FEEDBACK_EVAL_SPECS: dict[str, tuple[str, str]] = {
    "high_value": ("high_value", ""),
    "useful": ("medium_value", ""),
    "known": ("medium_value", "已知"),
    "too_shallow": ("medium_value", "太浅"),
    "irrelevant": ("no_value", ""),
}


def canonical_verdict(verdict: str, reason: str = "") -> str:
    if verdict == "medium_value":
        legacy_depth = {"已知": "known", "太浅": "too_shallow"}.get((reason or "").strip())
        if legacy_depth:
            return legacy_depth
    return _ARTICLE_VOTE_ALIASES.get(verdict, verdict)


def evaluation_from_feedback(verdict: str, reason: str = "") -> tuple[str, str]:
    """将轻反馈 / 伴读评价统一映射为 (rating, reason) 单一评价事实。"""
    rating, default_reason = _FEEDBACK_EVAL_SPECS.get(canonical_verdict(verdict, reason), ("medium_value", ""))
    clean_reason = (reason or "").strip()[:1000] or default_reason
    return rating, clean_reason


def canonical_signal_url(url: str) -> str:
    """将公开 URL 归一化为去噪后的跨源/跨版本唯一地址（统一 http/https arXiv v1/v2 与 abs/pdf，去除追踪参数）。"""
    raw = (url or "").strip()
    if not raw:
        return ""
    probe_url = raw
    try:
        parts = urlsplit(raw)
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
    if parts is None or not parts.scheme or not parts.netloc:
        return raw
    kept_q = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in _TRACKING_PARAMS and not k.lower().startswith("utm_")
    ]
    path = re.sub(r"/+$", "", parts.path) or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, urlencode(kept_q), ""))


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
        canon = canonical_signal_url(raw_url)
        if canon and "://" in canon:
            return canon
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
            db.execute("CREATE INDEX IF NOT EXISTS usage_at_idx ON usage_events(at,id)")
            db.execute(
                """UPDATE usage_events SET visibility='local_only'
                   WHERE action='reader_followup' AND visibility='public_source'"""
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
            db.execute("CREATE INDEX IF NOT EXISTS feedback_at_idx ON feedback_records(at,id)")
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
        citation_source: tuple[str, str] | None = None,
        on_learning_event: Callable[[dict[str, Any], sqlite3.Connection], None] | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        """保存使用事件，并在同一事务内将新学习事实交给画像。"""
        if target_type not in VALID_TARGET_TYPES:
            raise WorkspaceError("使用记录目标类型无效", 422)
        if action not in ACTION_WEIGHTS:
            raise WorkspaceError("使用动作类型无效", 422)
        vis = _normalize_visibility(visibility)
        if action == "reader_followup":
            # 追问原文独立于所读文章的公开授权。
            vis = "local_only"
        ts = _now()
        window_start = (
            utc_now() - timedelta(days=30)
        ).isoformat(timespec="microseconds")
        day_prefix = ts[:10]
        weight = ACTION_WEIGHTS[action]
        is_output_citation = action == "cited_in_output"

        with (nullcontext(connection) if connection is not None else self.workspace.connection(write=True)) as db:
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
            elif action == "reading_completed":
                existing = db.execute(
                    """SELECT * FROM usage_events
                       WHERE target_id=? AND release_id=? AND action=? AND at>=? LIMIT 1""",
                    (target_id, release_id, action, window_start),
                ).fetchone()
            else:
                existing = db.execute(
                    f"""SELECT * FROM usage_events AS keep
                       WHERE target_id=? AND action=? AND at>=? AND {_LIVE_KEEP_EVENT}
                       LIMIT 1""",
                    (target_id, action, window_start),
                ).fetchone()
            if existing is not None:
                return dict(existing) | {"deduplicated": True}

            if vis == "public_source" and (
                (target_type in ("knowledge_page", "item", "evidence")
                 and action in ("verify_l3", "retract", "cited_in_output", "cited_in_answer", "mcp_fetched", "wechat_pushed", "external_synced"))
                or (target_type == "signal_cluster" and is_output_citation)
            ):
                identity_type, identity_id = (
                    citation_source if is_output_citation and citation_source is not None
                    else ("item" if target_type == "evidence" else target_type, target_id)
                )
                try:
                    identity = self.resolve_article_identity(identity_type, identity_id, connection=db)
                except WorkspaceError as exc:
                    if exc.status != 404:
                        raise
                    identity = {"visibility": "local_only"}
                vis = identity["visibility"]
                meta = {
                    key: identity[key]
                    for key in ("article_key", "domain", "topic_branch", "title", "summary", "signal_type", "concepts")
                } if vis == "public_source" else None
                if meta and identity["candidate_id"]:
                    evidence = self.feedback_evidence(db, "candidate", identity["candidate_id"])
                    if evidence and evidence["domain"] == meta["domain"]:
                        meta["direction_id"] = evidence["direction_id"]
            # 账本按目标记录，画像对同一篇公开文章的引用只学习一次。
            article_key = (meta or {}).get("article_key")
            prior_citation = None
            if on_learning_event is not None and is_output_citation and vis == "public_source" and article_key:
                prior_citation = db.execute(
                    """SELECT 1 FROM usage_events
                       WHERE action='cited_in_output' AND visibility='public_source' AND at>=?
                         AND CASE WHEN json_valid(meta_json) THEN
                             json_extract(meta_json,'$.article_key')=? AND (
                                 coalesce(json_extract(meta_json,'$.domain'), '')<>'' OR
                                 coalesce(json_extract(meta_json,'$.topic_branch'), '')<>''
                             ) END
                       LIMIT 1""",
                    (window_start, article_key),
                ).fetchone()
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
            event["deduplicated"] = False
            if on_learning_event is not None and prior_citation is None:
                on_learning_event(event, db)
            return event

    def record_reader_followup(self, target_type: str, target_id: str, message: str) -> None:
        if not message.strip():
            return
        try:
            self.record_event(
                target_type=target_type, target_id=target_id, release_id=target_id,
                action="reader_followup", visibility="local_only", meta={"query": message.strip()[:200]},
            )
        except sqlite3.Error:
            LOGGER.warning("伴读追问的本机学习事件未保存", exc_info=True)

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
            record["evidence"] = evidence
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
                since = (utc_now() - timedelta(days=30)).isoformat(timespec="microseconds")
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

    def record_candidate_kept(self, candidate_id: str, *, material_revision: int | None = None) -> dict[str, Any] | None:
        """入库成功才确认采用，且报告与入库必须是同一材料版本。"""
        try:
            return self._save_reading_adoption(candidate_id, material_revision)
        except sqlite3.Error:
            LOGGER.exception("伴读使用记录写入失败 candidate_id=%s", candidate_id)
            return None

    def _save_reading_adoption(self, candidate_id: str, material_revision: int | None) -> dict[str, Any] | None:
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
            actor = "behavior:reading_kept"
            if db.execute(
                """SELECT 1 FROM usage_events WHERE target_type='candidate' AND target_id=?
                   AND action='reading_completed' AND visibility='public_source' AND release_id=? LIMIT 1""",
                (candidate_id, str(revision)),
            ).fetchone() is None:
                return None
            existing = db.execute(
                f"""SELECT * FROM feedback_records AS keep WHERE article_key=? AND actor=? AND revoked_at IS NULL
                   AND {_LIVE_ADOPTION}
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
                domain = str(
                    WorkspaceStore._topic_bound_domain(db, entry.get("primary_topic"))
                    or WorkspaceStore._topic_bound_domain(db, item_meta.get("primary_topic"))
                ).strip()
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
        self, *, target_type: str, target_id: str, rating: str, reason: str = "",
        concepts: list[str] | None = None, feedback_verdict: str | None = None, release_id: str = "",
    ) -> dict[str, Any]:
        """兼容旧三档接口，五态由同一写入入口处理。"""
        if rating not in ("high_value", "medium_value", "no_value"):
            raise WorkspaceError("评价等级无效", 422)
        with self.workspace.connection(write=True) as db:
            return self.save_article_feedback(
                db, target_type=target_type, target_id=target_id, verdict=feedback_verdict or rating,
                reason=reason, concepts=concepts, release_id=release_id,
            )

    @staticmethod
    def _latest_article_vote(db: Any, article_key: str) -> Any:
        return db.execute(
            f"""SELECT * FROM feedback_records WHERE article_key=? AND actor='user'
                AND revoked_at IS NULL
                AND verdict IN ({_ARTICLE_VOTE_SQL}) ORDER BY at DESC,id DESC LIMIT 1""",
            (article_key, *STORED_ARTICLE_VERDICTS),
        ).fetchone()

    @staticmethod
    def _legacy_delivery_votes(db: Any, article_key: str, target_type: str, target_id: str) -> list[sqlite3.Row]:
        return db.execute(
            f"""SELECT * FROM feedback_records WHERE actor='delivery_link' AND revoked_at IS NULL
                AND (article_key=? OR (target_type=? AND target_id=?))
                AND verdict IN ({_ARTICLE_VOTE_SQL}) ORDER BY at DESC,id DESC""",
            (article_key, target_type, target_id, *STORED_ARTICLE_VERDICTS),
        ).fetchall()

    @staticmethod
    def _revoke_article_votes(
        db: Any, article_key: str, delivery_votes: list[sqlite3.Row], now: str, *, known_only: bool = False,
    ) -> None:
        vote_filter = _KNOWN_VOTE_SQL if known_only else f"verdict IN ({_ARTICLE_VOTE_SQL})"
        db.execute(
            f"""UPDATE feedback_records SET revoked_at=?,updated_at=? WHERE article_key=?
                AND actor='user' AND revoked_at IS NULL AND {vote_filter}""",
            (now, now, article_key, *(() if known_only else STORED_ARTICLE_VERDICTS)),
        )
        db.executemany(
            "UPDATE feedback_records SET revoked_at=?,updated_at=? WHERE id=?",
            ((now, now, vote["id"]) for vote in delivery_votes),
        )

    def save_article_feedback(
        self, db: Any, *, target_type: str, target_id: str, verdict: str,
        reason: str = "", reason_code: str | None = None, concepts: list[str] | None = None, release_id: str = "",
        rule_id: str | None = None, observed_reading: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        verdict = canonical_verdict(verdict, reason)
        if verdict not in ARTICLE_VERDICTS:
            raise WorkspaceError("评价或反馈类型无效", 422)

        identity = self.resolve_article_identity(target_type, target_id, connection=db)
        key = identity["article_key"]
        visibility = identity["visibility"]
        rating, reason = evaluation_from_feedback(verdict, reason)
        previous = self._latest_article_vote(db, key)
        delivery_votes = [] if verdict == "known" else self._legacy_delivery_votes(db, key, target_type, target_id)
        old_evidence = _json_dict(previous["evidence_json"]) if previous else {}
        same_reading = (old_evidence.get("observed_reading") or {}).get("id") == (observed_reading or {}).get("id")
        if reason_code is None and same_reading and previous and canonical_verdict(previous["verdict"], previous["reason"]) == verdict:
            reason_code = old_evidence.get("reason_code")
        if reason_code and reason_code not in PUBLIC_REASON_CODES.get(verdict, ()):
            raise WorkspaceError("理由标签与评价不匹配", 422)
        current = self._reading_evaluation(db, key)
        terms = [str(term).strip() for term in (identity["concepts"] or []) if str(term).strip()][:12]
        evidence = self._build_public_feedback_evidence(
            db, identity=identity, article_key=key, concepts=terms, target_type=target_type, target_id=target_id,
        )
        if evidence:
            if observed_reading:
                evidence["observed_reading"] = observed_reading
            if reason_code:
                evidence["reason_code"] = reason_code
            public_text = " ".join((evidence["title"], evidence["excerpt"])).casefold().replace("-", " ")
            for raw in concepts or []:
                term = str(raw).strip()[:80]
                if len(term) >= 2 and term.casefold().replace("-", " ") in public_text and term not in terms:
                    terms.append(term)
            terms = terms[:12]
            evidence["concepts"] = terms
        elif concepts:
            terms = [str(term).strip()[:80] for term in concepts if str(term).strip()][:12]
        binding = evidence or {}
        if (
            previous and not delivery_votes and previous["visibility"] == visibility
            and (not rule_id or previous["rule_id"] == rule_id)
            and canonical_verdict(previous["verdict"], previous["reason"]) == verdict
            and previous["reason"] == reason
            and all(old_evidence.get(field) == binding.get(field) for field in ("material_revision", "direction_id", "reason_code"))
            and same_reading
            and (verdict != "known" or old_evidence.get("candidate_id") == binding.get("candidate_id"))
        ):
            return {"identity": identity, "evaluation": current, "record": dict(previous), "changed": False}

        now = _now()
        self._revoke_article_votes(db, key, delivery_votes, now, known_only=verdict == "known")
        if verdict == "too_shallow":
            db.execute("DELETE FROM reading_evaluations WHERE article_key=?", (key,))
        elif verdict != "known":
            db.execute(
                """INSERT INTO reading_evaluations
                    (article_key,target_type,target_id,visibility,rating,reason,concepts_json,domain,topic_branch,
                     taste_applied,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,0,?,?)
                   ON CONFLICT(article_key) DO UPDATE SET
                    target_type=excluded.target_type,target_id=excluded.target_id,visibility=excluded.visibility,
                    rating=excluded.rating,reason=excluded.reason,concepts_json=excluded.concepts_json,
                    domain=excluded.domain,topic_branch=excluded.topic_branch,taste_applied=0,updated_at=excluded.updated_at""",
                (key, target_type, target_id, visibility, rating, reason, json.dumps(terms, ensure_ascii=False),
                 identity["domain"], identity["topic_branch"], now, now),
            )
        record = self.record_feedback(
            target_type=target_type, target_id=target_id, verdict=verdict, reason=reason,
            release_id=release_id or target_id, evidence=evidence, visibility=visibility, article_key=key,
            rule_id=rule_id, connection=db,
        )
        return {
            "identity": identity, "evaluation": self._reading_evaluation(db, key),
            "record": record, "changed": True,
            "prior_evidence": [old_evidence, *(_json_dict(vote["evidence_json"]) for vote in delivery_votes)],
        }

    def restore_article_feedback(self, db: Any, target_type: str, target_id: str) -> dict[str, Any]:
        identity = self.resolve_article_identity(target_type, target_id, connection=db)
        key = identity["article_key"]
        previous = self._latest_article_vote(db, key)
        current = self._reading_evaluation(db, key)
        known_only = bool(current and current["verdict"] == "known")
        delivery_votes = [] if known_only else self._legacy_delivery_votes(db, key, target_type, target_id)
        if not current and not delivery_votes:
            return {"identity": identity, "changed": False}
        self._revoke_article_votes(db, key, delivery_votes, _now(), known_only=known_only)
        if known_only:
            db.execute("DELETE FROM reading_evaluations WHERE article_key=? AND rating='medium_value' AND trim(reason)='已知'", (key,))
        else:
            db.execute("DELETE FROM reading_evaluations WHERE article_key=?", (key,))
        previous_votes = ([previous] if previous is not None else []) + delivery_votes
        return {
            "identity": identity, "changed": True, "record": dict(previous_votes[0]) if previous_votes else {},
            "prior_evidence": [_json_dict(vote["evidence_json"]) for vote in previous_votes],
            "known_only": known_only, "evaluation": self._reading_evaluation(db, key) if known_only else None,
        }

    def _build_public_feedback_evidence(
        self,
        db: Any,
        *,
        identity: dict[str, Any],
        article_key: str,
        concepts: list[str],
        target_type: str = "",
        target_id: str = "",
    ) -> dict[str, Any] | None:
        if identity["visibility"] != "public_source":
            return None
        public_evidence: dict[str, Any] | None = None
        if identity["candidate_id"]:
            public_evidence = self.feedback_evidence(db, "candidate", identity["candidate_id"])
        elif identity["cluster_ids"]:
            public_evidence = self.feedback_evidence(db, "signal_cluster", identity["cluster_ids"][0])
        elif target_type in ("candidate", "signal_cluster") and target_id:
            public_evidence = self.feedback_evidence(db, target_type, target_id)
        return {
            **(public_evidence or {"version": 1}),
            "article_key": article_key,
            "url": identity["url"],
            "title": identity["title"][:500],
            "excerpt": (public_evidence or {}).get("excerpt") or identity["summary"],
            "excerpt_from_source": bool((public_evidence or {}).get("excerpt")),
            "domain": identity["domain"],
            "topic": identity["topic_branch"] or identity["domain"],
            "topic_branch": identity["topic_branch"],
            "signal_type": identity["signal_type"],
            "concepts": concepts,
            "candidate_id": identity["candidate_id"],
            "item_id": identity["item_id"],
        }

    @staticmethod
    def fetch_evaluation_map(db: Any, keys: list[str], *, include_known: bool = True) -> dict[str, dict[str, Any]]:
        clean = list(dict.fromkeys(key for key in keys if key))
        vote_filter = "" if include_known else f"AND NOT {_KNOWN_VOTE_SQL}"
        out: dict[str, dict[str, Any]] = {}
        for index in range(0, len(clean), 400):
            chunk = clean[index:index + 400]
            marks = ",".join("?" for _ in chunk)
            for row in db.execute(f"SELECT * FROM reading_evaluations WHERE article_key IN ({marks})", chunk):
                item = dict(row)
                item["verdict"] = canonical_verdict(item["rating"], item["reason"])
                if not include_known and item["verdict"] == "known":
                    continue
                item["concepts"] = _json_list(item.pop("concepts_json"))
                item["taste_applied"] = bool(item["taste_applied"])
                out[item["article_key"]] = item
            for row in db.execute(
                f"""SELECT f.* FROM feedback_records f
                    WHERE f.article_key IN ({marks}) AND f.actor='user'
                      AND f.id=(SELECT id FROM feedback_records
                                WHERE article_key=f.article_key AND actor='user'
                                  AND verdict IN ({_ARTICLE_VOTE_SQL}) AND revoked_at IS NULL {vote_filter}
                                ORDER BY at DESC,id DESC LIMIT 1)""",
                (*chunk, *STORED_ARTICLE_VERDICTS),
            ):
                key = row["article_key"]
                verdict = canonical_verdict(row["verdict"], row["reason"])
                rating, reason = evaluation_from_feedback(verdict, row["reason"])
                evidence = _json_dict(row["evidence_json"])
                item = out.get(key, {
                    "article_key": key, "target_type": row["target_type"], "target_id": row["target_id"],
                    "visibility": row["visibility"], "created_at": row["at"], "updated_at": row["updated_at"],
                    "concepts": evidence.get("concepts") or [], "domain": evidence.get("domain") or "",
                    "topic_branch": evidence.get("topic_branch") or "",
                    "taste_applied": row["visibility"] == "public_source",
                })
                out[key] = {**item, "rating": rating, "reason": reason, "verdict": verdict,
                            "reason_code": evidence.get("reason_code"),
                            "reading_claim_id": (evidence.get("observed_reading") or {}).get("id"),
                            "target_type": row["target_type"], "target_id": row["target_id"],
                            "visibility": row["visibility"], "updated_at": row["updated_at"],
                            "feedback_id": row["id"], "evidence": evidence,
                            "taste_applied": verdict != "known" and item["taste_applied"]}
        return out

    @classmethod
    def public_article_signals(cls, db: Any, since: str, cutoff: str) -> dict[str, dict[str, Any]]:
        """当前可用于学习的公开评价，其次取公开采用记录。"""
        keys = [row[0] for row in db.execute(
            """SELECT article_key FROM feedback_records WHERE visibility='public_source' AND at BETWEEN ? AND ?
               UNION SELECT article_key FROM reading_evaluations WHERE visibility='public_source'
                 AND updated_at BETWEEN ? AND ?""", (since, cutoff, since, cutoff),
        ) if row[0]]
        explicit = cls.fetch_evaluation_map(db, keys, include_known=False)
        signals = {key: item for key, item in explicit.items()
                   if item["visibility"] == "public_source" and since <= item["updated_at"] <= cutoff}
        for row in db.execute(
            f"""SELECT * FROM feedback_records AS keep WHERE actor='behavior:reading_kept' AND visibility='public_source'
               AND {_LIVE_ADOPTION}
               AND revoked_at IS NULL AND at BETWEEN ? AND ? ORDER BY at DESC,id DESC""", (since, cutoff),
        ):
            key = row["article_key"]
            if key and key not in explicit:
                signals.setdefault(key, {"article_key": key, "verdict": "high_value", "adopted": True,
                                         "feedback_id": row["id"], "evidence": _json_dict(row["evidence_json"])})
        for row in db.execute(
            f"""SELECT context_ref,meta_json FROM usage_events AS keep WHERE visibility='public_source'
               AND {_LIVE_KEEP_EVENT}
               AND action IN ('kept_to_vault','cited_in_output','verify_l3') AND at BETWEEN ? AND ?
               ORDER BY at DESC,id DESC""", (since, cutoff),
        ):
            meta = _json_dict(row["meta_json"])
            key = meta.get("article_key")
            if key and key not in explicit:
                signals.setdefault(key, {"article_key": key, "verdict": "high_value", "adopted": True, "evidence": meta})
        return signals

    @staticmethod
    def known_article_evidence(db: Any) -> list[dict[str, Any]]:
        return [_json_dict(row[0]) for row in db.execute(f"""SELECT evidence_json FROM feedback_records
            WHERE actor='user' AND visibility='public_source' AND revoked_at IS NULL
              AND {_KNOWN_VOTE_SQL} AND evidence_json IS NOT NULL""")]

    @staticmethod
    def adopted_article_keys(db: Any, articles: list[str], *, until: str = "") -> set[str]:
        if not articles:
            return set()
        return {row[0] for row in db.execute("""SELECT DISTINCT json_extract(meta_json,'$.article_key')
            FROM usage_events WHERE visibility='public_source' AND at<=?
              AND action IN ('kept_to_vault','cited_in_output','verify_l3')
              AND json_extract(meta_json,'$.article_key') IN (SELECT value FROM json_each(?))""",
            (until or _now(), json.dumps(list(dict.fromkeys(articles)))),
        )}

    @classmethod
    def public_host_signals(cls, db: Any, cutoff: str) -> dict[str, list[str]]:
        since = (datetime.fromisoformat(cutoff) - timedelta(days=30)).isoformat()
        pos: Counter[str] = Counter()
        neg: Counter[str] = Counter()
        for key, signal in cls.public_article_signals(db, since, cutoff).items():
            host = urlsplit(key).hostname if key.startswith(("https://", "http://")) else None
            if host and signal["verdict"] in ("high_value", "useful"):
                pos[host] += 1
            elif host and signal["verdict"] == "irrelevant":
                neg[host] += 1

        def ranked(primary: Counter[str], other: Counter[str]) -> list[str]:
            return [h for h, n in sorted(primary.items(), key=lambda item: (
                other[item[0]] - item[1], -item[1], item[0],
            )) if n >= 2 and n > other[h]][:12]

        return {"proven_hosts": ranked(pos, neg), "noisy_hosts": ranked(neg, pos)}

    @classmethod
    def valid_public_feedback_ids(cls, db: Any, ids: set[str]) -> set[str]:
        if not ids:
            return set()
        rows = db.execute(
            f"""SELECT * FROM feedback_records AS keep WHERE id IN (SELECT value FROM json_each(?))
               AND visibility='public_source' AND revoked_at IS NULL AND evidence_json IS NOT NULL
               AND (actor='user' OR (actor='behavior:reading_kept' AND {_LIVE_ADOPTION}))""", (json.dumps(sorted(ids)),),
        ).fetchall()
        evaluations = cls.fetch_evaluation_map(db, [row["article_key"] for row in rows], include_known=False)
        valid = set()
        for row in rows:
            key = row["article_key"]
            vote = evaluations.get(key)
            if key and canonical_verdict(row["verdict"], row["reason"]) != "known" and (
                vote.get("feedback_id") == row["id"] if vote else row["actor"] == "behavior:reading_kept"
            ):
                valid.add(row["id"])
        return valid

    @staticmethod
    def _load_candidate_rows(db: Any, cand_ids: list[str], tables: set[str] | None = None) -> dict[str, Any]:
        """批量加载候选、来源适配器与筛选简报，供反馈取证与历史回放复用。"""
        tbls = tables if tables is not None else {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not cand_ids or not ({"feed_candidates", "feed_sources"} <= tbls):
            return {}
        screen_cols = "f.brief_json, f.score_json" if "discovery_screenings" in tbls else "'' AS brief_json, '' AS score_json"
        screen_join = "LEFT JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision" if "discovery_screenings" in tbls else ""
        out: dict[str, Any] = {}
        clean = sorted(dict.fromkeys(cid for cid in cand_ids if cid))
        for idx in range(0, len(clean), 300):
            chunk = clean[idx:idx + 300]
            marks = ",".join("?" for _ in chunk)
            sql = f"""SELECT c.*, s.title AS source_title, s.domain AS source_domain, s.adapter,
                             s.config_json AS source_config_json, {screen_cols}
                      FROM feed_candidates c JOIN feed_sources s ON s.id=c.source_id {screen_join}
                      WHERE c.id IN ({marks})"""
            for r in db.execute(sql, chunk):
                out[str(r["id"])] = r
        return out

    @classmethod
    def recent_evaluated_candidates(
        cls,
        db: Any,
        *,
        days: int = 30,
        limit: int = 120,
        as_of: str | None = None,
        observation_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """返回近 N 天公开已评候选的特征与裁决，供睡梦参数拟合与反事实回放门禁复用。"""
        cutoff = as_of or _now()
        try:
            since = (datetime.fromisoformat(cutoff.replace("Z", "+00:00")) - timedelta(days=days)).isoformat()
        except ValueError:
            since = ""
        items = sorted(
            ((k, s, v) for k, s in cls.public_article_signals(db, since, cutoff).items()
             if not observation_ids or any(
                 isinstance(m, dict) and m.get("rule_id") in observation_ids and m.get("status") in ("match", "miss")
                 for m in ((s.get("evidence") or {}).get("screening") or {}).get("preference_matches") or ())
             if (v := canonical_verdict(s.get("verdict") or s.get("rating"), s.get("reason"))) in ("high_value", "useful", "too_shallow", "irrelevant")),
            key=lambda x: (str(x[1].get("updated_at") or ""), x[0]),
            reverse=True,
        )[: max(1, int(limit))]
        if not items:
            return []
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        cluster_ids = [
            str(s["target_id"]) for _, s, _ in items
            if not (s.get("evidence") or {}).get("candidate_id") and s.get("target_type") == "signal_cluster" and s.get("target_id")
        ]
        cluster_to_cand: dict[str, str] = {}
        if cluster_ids and "signal_cluster_members" in tables:
            marks = ",".join("?" for _ in cluster_ids)
            cluster_to_cand = {
                str(r["cluster_id"]): str(r["candidate_id"])
                for r in db.execute(f"SELECT cluster_id, candidate_id FROM signal_cluster_members WHERE cluster_id IN ({marks}) AND is_primary=1", tuple(cluster_ids))
            }
        cand_ids = [
            cid for _, s, _ in items
            if (cid := str((s.get("evidence") or {}).get("candidate_id")
                           or (s.get("target_id") if s.get("target_type") == "candidate" else "")
                           or cluster_to_cand.get(str(s.get("target_id") or ""), "")))
        ]
        cand_rows = cls._load_candidate_rows(db, cand_ids, tables)
        out: list[dict[str, Any]] = []
        for key, sig, verdict in items:
            ev = sig.get("evidence") or {}
            brief, card = ev.get("screening") or {}, ev.get("card") or {}
            cid = str(ev.get("candidate_id") or (sig.get("target_id") if sig.get("target_type") == "candidate" else "") or cluster_to_cand.get(str(sig.get("target_id") or ""), ""))
            cand = cand_rows.get(cid)
            cand = cand if cand and cand["material_revision"] == ev.get("material_revision") else None
            adapter = str(ev.get("adapter") or (cand["adapter"] if cand else "") or "").strip()
            source_tier = str(ev.get("source_tier") or (parse_source_tier(cand["source_config_json"]) if cand else "")).strip()
            metrics = [str(x).strip() for x in (brief.get("metrics") or []) if str(x).strip()][:3]
            ev_level = str(brief.get("evidence_level") or ("primary" if is_primary_source(adapter, source_tier) else "secondary")).strip().lower()
            raw_concepts = brief.get("concepts") or ev.get("concepts") or sig.get("concepts") or []
            raw_depth = brief.get("depth")
            out.append({
                "article_key": key,
                "feedback_id": str(sig.get("feedback_id") or ""),
                "feedback_at": str(sig.get("updated_at") or "") if not sig.get("adopted") else "",
                "seen_at": str(ev.get("seen_at") or (cand["seen_at"] if cand else "") or ""),
                "material_revision": ev.get("material_revision"),
                "excerpt": str((ev.get("excerpt") if ev.get("excerpt_from_source") is True else
                               cand["excerpt"] if cand else "") or ""),
                "verdict": verdict,
                "candidate_id": cid,
                "source_id": str(ev.get("source_id") or (cand["source_id"] if cand else "") or "").strip(),
                "adapter": adapter,
                "source_tier": source_tier,
                "domain": str(ev.get("domain") or (cand["source_domain"] if cand else "") or card.get("domain") or "").strip(),
                "confirmed_direction_id": str(ev.get("direction_id") or "").strip(),
                "topic_branch": str(ev.get("topic_branch") or "").strip(),
                "cluster_key": str(brief.get("cluster_key") or ""),
                "title": str(brief.get("title") or card.get("title") or ev.get("title") or (cand["title"] if cand else "") or "").strip(),
                "summary": str(brief.get("summary") or card.get("summary") or ev.get("excerpt") or (cand["excerpt"] if cand else "") or "").strip(),
                "url": str(ev.get("url") or (cand["url"] if cand else "") or "").strip(),
                "concepts": [str(c).strip().lower() for c in raw_concepts if str(c).strip()][:10],
                "metrics": metrics,
                "depth": float(raw_depth) if raw_depth is not None else (3.0 if metrics else 2.0),
                "signal_type": str(brief.get("signal_type") or card.get("signal_type") or "trend").strip(),
                "evidence_level": ev_level if ev_level in ("primary", "secondary", "noise") else "secondary",
                "verified_claims": brief.get("verified_claims") or brief.get("quantitative_claims") or [],
                "preference_matches": [dict(match) for match in (brief.get("preference_matches") or [])
                                       if isinstance(match, dict)] if not sig.get("adopted") else [],
            })
        return out

    def evaluation_map_for_keys(self, keys: list[str], *, connection: Any = None) -> dict[str, dict[str, Any]]:
        with (nullcontext(connection) if connection is not None else self.workspace.connection()) as db:
            return self.fetch_evaluation_map(db, keys)

    def get_reading_evaluation(self, target_type: str, target_id: str) -> dict[str, Any] | None:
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
        return UsageStore.fetch_evaluation_map(db, [article_key]).get(article_key)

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
        now = utc_now()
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
                f"""SELECT target_id, article_key FROM feedback_records
                    WHERE revoked_at IS NULL AND at>=? AND NOT {_KNOWN_VOTE_SQL}""",
                (since_ts,),
            ).fetchall():
                interacted_targets.add(r["target_id"])
                if r["article_key"]:
                    interacted_keys.add(r["article_key"])
            for r in db.execute(
                """SELECT article_key, target_id FROM reading_evaluations WHERE updated_at>=?
                   AND NOT (rating='medium_value' AND trim(reason)='已知')""",
                (since_ts,),
            ).fetchall():
                interacted_targets.add(r["target_id"])
                interacted_keys.add(r["article_key"])
            ph_act = ",".join("?" for _ in _INTERACTION_ACTIONS)
            for r in db.execute(
                f"""SELECT target_id, meta_json FROM usage_events u WHERE action IN ({ph_act}) AND at>=?
                    AND NOT EXISTS (SELECT 1 FROM feedback_records WHERE id=u.context_ref AND {_KNOWN_VOTE_SQL})""",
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
            cid_row = db.execute(
                "SELECT candidate_id FROM signal_cluster_members WHERE cluster_id=? AND is_primary=1 ORDER BY candidate_id LIMIT 1",
                (target_id,),
            ).fetchone()
            cid = str(cid_row["candidate_id"]) if cid_row else ""
        elif target_type == "candidate":
            cid = target_id
        else:
            return None
        candidate = UsageStore._load_candidate_rows(db, [cid], tables).get(cid)
        if candidate is None:
            return None
        context = dict(card) if card is not None else {}
        brief = _json_dict(candidate["brief_json"]) if candidate["brief_json"] else {}
        batches = material_batches(db, candidate["id"], candidate["material_revision"])
        direction = {}
        if "profile_active" in tables:
            from .profile import ProfileStore
            profile = (ProfileStore._active(db) or {}).get("profile") or {}
            direction_ids = {batch["direction_id"] for batch in batches if batch["direction_id"]}
            direction = next((d for d in profile.get("discovery_directions", []) if direction_ids == {d["id"]}), {})
            if not direction_ids:
                direction = learning_direction(profile, {**dict(candidate), "domain": candidate["source_domain"]}, brief)
        return {
            "version": 1, "candidate_id": candidate["id"], "source_id": candidate["source_id"],
            "material_revision": candidate["material_revision"], "url": candidate["url"],
            "seen_at": candidate["seen_at"], "excerpt_from_source": True,
            "adapter": candidate["adapter"], "source_tier": parse_source_tier(candidate["source_config_json"]),
            "title": candidate["title"][:500], "excerpt": candidate["excerpt"] or "",
            "source_title": candidate["source_title"][:300], "domain": candidate["source_domain"],
            "topic": str(brief.get("topic") or candidate["source_domain"])[:300],
            "topic_branch": str(brief.get("topic_branch") or "")[:120],
            "direction_id": direction.get("id", ""),
            "direction_name": direction.get("name", ""), "batches": batches,
            "concepts": [str(x).strip() for x in (brief.get("concepts") or []) if str(x).strip()][:8],
            "screening": {**{key: str(brief.get(key) or "")
                          for key in ("title", "summary", "signal_type", "core_claim", "core_claim_evidence",
                                      "core_result", "core_result_evidence", "cluster_key")},
                          **{key: brief.get(key) for key in ("depth", "metrics", "evidence_level", "verified_claims")},
                          "key_points": [str(point) for point in (brief.get("key_points") or [])],
                          "preference_matches": [dict(match) for match in (brief.get("preference_matches") or [])
                                                 if isinstance(match, dict)]},
            "card": {key: str(context.get(key) or "")[:1500]
                     for key in ("title", "summary", "domain", "signal_type")},
        }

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
                   (updated_at>? OR (updated_at=? AND id>?)) AND updated_at<?
                   ORDER BY updated_at,id LIMIT ?""",
                (after_at, after_at, after_id, cutoff, limit + 1),
            ).fetchall()
            page = changed[:limit]
            states: dict[str, dict[str, Any]] = {}
            for row in page:
                if canonical_verdict(row["verdict"], row["reason"]) == "known":
                    continue
                stored = _json_dict(row["evidence_json"])
                key = row["article_key"] or canonical_article_key(
                    url=stored.get("url") or "", target_type=row["target_type"], target_id=row["target_id"],
                    visibility=row["visibility"],
                )
                if key in states:
                    continue
                explicit = db.execute(
                    f"""SELECT * FROM feedback_records WHERE article_key=? AND actor='user' AND at<?
                        AND verdict IN ({_ARTICLE_VOTE_SQL}) AND NOT {_KNOWN_VOTE_SQL}
                        ORDER BY at DESC,id DESC LIMIT 1""",
                    (key, cutoff, *STORED_ARTICLE_VERDICTS),
                ).fetchone()
                kept = db.execute(
                    """SELECT * FROM feedback_records WHERE article_key=? AND actor='behavior:reading_kept'
                       AND at<? AND (revoked_at IS NULL OR revoked_at>=?) ORDER BY at DESC,id DESC LIMIT 1""",
                    (key, cutoff, cutoff),
                ).fetchone()
                explicit_active = explicit is not None and (not explicit["revoked_at"] or explicit["revoked_at"] >= cutoff)
                # 显式撤销作为 tombstone，仅更晚的阅读留存才可接替。
                kept_after = kept if (kept and (explicit is None or kept["at"] > (explicit["revoked_at"] or ""))) else None
                item = dict((explicit if explicit_active else kept_after) or explicit or row)
                visibility = _normalize_visibility(item["visibility"])
                evidence = _json_dict(item["evidence_json"]) if visibility == "public_source" else {}
                revoked = bool(item["revoked_at"] and item["revoked_at"] < cutoff)
                effective_kept = None if revoked else (kept if explicit_active else kept_after)
                adoption = _json_dict(effective_kept["evidence_json"]) if effective_kept and effective_kept["visibility"] == visibility else {}
                exact_adoption = bool(adoption and evidence.get("candidate_id") and
                                      all(evidence.get(field) == adoption.get(field)
                                          for field in ("candidate_id", "material_revision")))
                item.update(
                    visibility=visibility, evidence=evidence, article_key=key,
                    verdict=canonical_verdict(item["verdict"], item["reason"]),
                    value_from_reading=exact_adoption, high_value_from_reading=exact_adoption,
                    reading_feedback_ids=[effective_kept["id"]] if exact_adoption else [],
                    evidence_recovered=False, evidence_status="bound" if evidence and visibility == "public_source" else "unresolved",
                    revoked=revoked,
                )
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
            utc_now() - timedelta(days=days)
        ).isoformat(timespec="microseconds")
        window_30d = (
            utc_now() - timedelta(days=30)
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
            utc_now() - timedelta(weeks=8)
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
            utc_now() - timedelta(days=days)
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
            utc_now() - timedelta(days=30)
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

    def recent_behavior_summary(
        self, days: int = 30, *, public_only: bool = True, connection: Any = None, as_of: datetime | None = None,
    ) -> dict[str, Any]:
        now = as_of or utc_now()
        since = (now - timedelta(days=days)).isoformat(timespec="microseconds")
        cutoff = now.isoformat(timespec="microseconds")
        vis_sql_events = "AND visibility='public_source'" if public_only else ""
        vis_sql_fb = "AND visibility='public_source'" if public_only else ""
        vis_sql_eval = "AND visibility='public_source'" if public_only else ""
        with (nullcontext(connection) if connection is not None else self.workspace.connection()) as db:
            events: list[dict[str, Any]] = []
            for r in db.execute(
                f"""SELECT id, target_type, target_id, release_id, action, weight, actor, context_ref, at, visibility, meta_json
                    FROM usage_events AS keep WHERE at BETWEEN ? AND ? {vis_sql_events}
                    AND {_LIVE_KEEP_EVENT} ORDER BY at DESC,id DESC""",
                (since, cutoff),
            ).fetchall():
                item = dict(r)
                item["meta"] = _json_dict(item.get("meta_json"))
                events.append(item)

            feedbacks: list[dict[str, Any]] = []
            for r in db.execute(
                f"""SELECT id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, article_key, visibility
                    FROM feedback_records WHERE at BETWEEN ? AND ? AND revoked_at IS NULL {vis_sql_fb}
                    ORDER BY at DESC,id DESC""",
                (since, cutoff),
            ).fetchall():
                item = dict(r)
                item["evidence"] = _json_dict(item.get("evidence_json"))
                item["verdict"] = canonical_verdict(item["verdict"], item["reason"])
                feedbacks.append(item)

            evaluations: list[dict[str, Any]] = []
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "reading_evaluations" in tables:
                for r in db.execute(
                    f"""SELECT article_key, target_type, target_id, visibility, rating, reason,
                               concepts_json, domain, topic_branch, taste_applied, created_at, updated_at
                        FROM reading_evaluations WHERE updated_at BETWEEN ? AND ? {vis_sql_eval}
                        ORDER BY updated_at DESC,article_key""",
                    (since, cutoff),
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
