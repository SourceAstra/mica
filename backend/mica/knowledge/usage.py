"""本地使用谱系（Usage Lineage）、显式反馈与纯函数派生指标（§15.4）。

严格仅保存在本地 SQLite，严禁写入配置包、共享缓存或外发日志。
"""

from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from typing import Any

from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _now

LOGGER = logging.getLogger(__name__)

ACTION_WEIGHTS: dict[str, float] = {
    "cited_in_output": 1.0,
    "kept_to_vault": 0.8,
    "cited_in_answer": 0.6,
    "mcp_fetched": 0.5,
    "feedback_useful": 0.5,
    "saved": 0.4,
    "opened": 0.2,
    "opened_original": 0.2,
    "feedback_known": 0.0,
    "feedback_too_shallow": -0.4,
    "feedback_irrelevant": -0.6,
}
FEEDBACK_VERDICTS = {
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
)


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
                    at TEXT NOT NULL
                )"""
            )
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
            for name, declaration in (("evidence_json", "TEXT"), ("updated_at", "TEXT"), ("revoked_at", "TEXT"), ("article_key", "TEXT")):
                if name not in columns:
                    db.execute(f"ALTER TABLE feedback_records ADD COLUMN {name} {declaration}")
            db.execute("UPDATE feedback_records SET updated_at=at WHERE updated_at IS NULL")
            db.execute("CREATE INDEX IF NOT EXISTS feedback_changed_idx ON feedback_records(updated_at,id)")
            db.execute("CREATE INDEX IF NOT EXISTS feedback_article_idx ON feedback_records(article_key,at,id)")
            db.execute(
                """CREATE TABLE IF NOT EXISTS miss_events (
                    id TEXT PRIMARY KEY,
                    origin TEXT NOT NULL,
                    query TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    at TEXT NOT NULL
                )"""
            )

    def record_event(
        self,
        *,
        target_type: str,
        target_id: str,
        release_id: str,
        action: str,
        actor: str = "user",
        context_ref: str | None = None,
    ) -> dict[str, Any]:
        if target_type not in VALID_TARGET_TYPES:
            raise WorkspaceError("使用记录目标类型无效", 422)
        if action not in ACTION_WEIGHTS:
            raise WorkspaceError("使用动作类型无效", 422)
        ts = _now()
        window_start = (
            datetime.now(timezone.utc) - timedelta(days=30)
        ).isoformat(timespec="microseconds")
        day_prefix = ts[:10]
        weight = ACTION_WEIGHTS[action]

        with self.workspace.connection(write=True) as db:
            # 防刷去重：同目标同动作在 30 天内只计一次权重；MCP 同客户端同日同目标只计一次
            if actor.startswith("mcp:"):
                existing = db.execute(
                    """SELECT * FROM usage_events
                       WHERE target_id=? AND action=? AND actor=? AND substr(at,1,10)=?
                       LIMIT 1""",
                    (target_id, action, actor, day_prefix),
                ).fetchone()
            else:
                existing = db.execute(
                    """SELECT * FROM usage_events
                       WHERE target_id=? AND action=? AND at>=?
                       LIMIT 1""",
                    (target_id, action, window_start),
                ).fetchone()
            if existing is not None:
                return dict(existing) | {"deduplicated": True}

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
            }
            db.execute(
                "INSERT INTO usage_events VALUES (?,?,?,?,?,?,?,?,?)",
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
        connection: Any = None,
    ) -> dict[str, Any]:
        if verdict not in FEEDBACK_VERDICTS:
            raise WorkspaceError("反馈类型无效", 422)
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
        }
        with (nullcontext(connection) if connection is not None else self.workspace.connection(write=True)) as db:
            evidence = evidence or self.feedback_evidence(db, target_type, target_id)
            article_key = str((evidence or {}).get("url") or (evidence or {}).get("candidate_id") or f"{target_type}:{target_id}")
            db.execute(
                """INSERT INTO feedback_records
                   (id,target_type,target_id,verdict,reason,actor,rule_id,at,evidence_json,updated_at,article_key)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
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
                    article_key,
                ),
            )
            action_map = {
                "useful": "feedback_useful", "known": "feedback_known",
                "too_shallow": "feedback_too_shallow", "irrelevant": "feedback_irrelevant",
            }
            action = action_map.get(verdict)
            if action and target_type in VALID_TARGET_TYPES:
                since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(timespec="microseconds")
                existing = db.execute(
                    "SELECT id FROM usage_events WHERE target_id=? AND action=? AND at>=? LIMIT 1",
                    (target_id, action, since),
                ).fetchone()
                if existing is None:
                    db.execute(
                        "INSERT INTO usage_events VALUES (?,?,?,?,?,?,?,?,?)",
                        (_id(), target_type, target_id, release_id or target_id, action,
                         ACTION_WEIGHTS[action], actor, record["id"], ts),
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
            key = str(evidence.get("url") or candidate_id)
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
                target_type="candidate", target_id=candidate_id, verdict="useful", actor=actor,
                evidence=evidence, connection=db,
            )
            return record | {"deduplicated": False}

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
            "screening": {key: str(brief.get(key) or "")[:1500]
                          for key in ("title", "summary", "signal_type", "core_claim", "core_result", "core_result_evidence")},
            "card": {key: str(context.get(key) or "")[:1500]
                     for key in ("title", "summary", "domain", "signal_type")},
        }

    def revoke_feedback(self, *, target_type: str, target_id: str, verdict: str, connection: Any = None) -> None:
        """Retain changed tombstones so an incremental learner can undo its prior contribution."""
        ts = _now()
        with (nullcontext(connection) if connection is not None else self.workspace.connection(write=True)) as db:
            db.execute(
                """UPDATE feedback_records SET revoked_at=?,updated_at=?
                   WHERE target_type=? AND target_id=? AND verdict=? AND revoked_at IS NULL""",
                (ts, ts, target_type, target_id, verdict),
            )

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
                evidence = json.loads(item["evidence_json"]) if item["evidence_json"] else self.feedback_evidence(db, item["target_type"], item["target_id"])
                key = str(item["article_key"] or (evidence or {}).get("url") or (evidence or {}).get("candidate_id") or f"{item['target_type']}:{item['target_id']}")
                latest = db.execute(
                    """SELECT * FROM feedback_records WHERE
                       (article_key=? OR (article_key IS NULL AND target_type=? AND target_id=?))
                       AND at<=? ORDER BY at DESC,id DESC LIMIT 1""",
                    (key, item["target_type"], item["target_id"], cutoff),
                ).fetchone()
                if latest is not None:
                    item = dict(latest)
                    evidence = json.loads(item["evidence_json"]) if item["evidence_json"] else self.feedback_evidence(db, item["target_type"], item["target_id"])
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
                    evidence = json.loads(item["evidence_json"]) if item["evidence_json"] else evidence
                item["value_from_reading"] = bool(reading)
                item["high_value_from_reading"] = bool(reading and kept)
                item["reading_feedback_ids"] = reading + kept
                item["evidence"] = evidence
                item["evidence_recovered"] = bool(evidence and not item["evidence_json"])
                item["evidence_status"] = "bound" if evidence else "unresolved"
                item["revoked"] = bool(item["revoked_at"])
                item["article_key"] = key
                states[key] = item
            cursor = {"at": page[-1]["updated_at"], "id": page[-1]["id"]} if page else {"at": after_at, "id": after_id}
        return {"feedbacks": list(states.values()), "cursor": cursor, "has_more": len(changed) > limit}

    def record_miss(self, *, origin: str, query: str, domain: str = "") -> None:
        if origin not in ("qa_miss", "mcp_miss") or not query.strip():
            return
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT INTO miss_events VALUES (?,?,?,?,?)",
                (_id(), origin, query.strip()[:300], domain.strip()[:200], _now()),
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
        useful = counts.get("useful", 0)
        irrelevant = counts.get("irrelevant", 0)
        total = useful + irrelevant + counts.get("known", 0)
        return {
            "useful": useful,
            "known": counts.get("known", 0),
            "irrelevant": irrelevant,
            "total": total,
            "useful_rate": round(useful / total, 2) if total else None,
        }

    def top_misses(self, days: int = 30, limit: int = 5) -> list[dict[str, Any]]:
        since = (
            datetime.now(timezone.utc) - timedelta(days=days)
        ).isoformat(timespec="microseconds")
        with self.workspace.connection() as db:
            rows = db.execute(
                """SELECT query, domain, origin, COUNT(*) AS count, MAX(at) AS last_at
                   FROM miss_events WHERE at>=?
                   GROUP BY lower(query), domain, origin
                   ORDER BY count DESC, last_at DESC LIMIT ?""",
                (since, limit),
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
                    if cluster_ids:
                        p = ",".join("?" for _ in cluster_ids)
                        adopted_30d = db.execute(
                            f"""SELECT COUNT(*) FROM usage_events
                                WHERE target_id IN ({p}) AND action IN ('kept_to_vault','cited_in_output','feedback_useful') AND at>=?""",
                            (*cluster_ids, since_30d),
                        ).fetchone()[0]
                        shallow_30d = db.execute(
                            f"""SELECT COUNT(*) FROM feedback_records
                                WHERE target_id IN ({p}) AND verdict='irrelevant' AND revoked_at IS NULL AND at>=?""",
                            (*cluster_ids, since_30d),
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

    def recent_behavior_summary(self, days: int = 30) -> dict[str, Any]:
        since = (
            datetime.now(timezone.utc) - timedelta(days=days)
        ).isoformat(timespec="microseconds")
        with self.workspace.connection() as db:
            events = [
                dict(r)
                for r in db.execute(
                    "SELECT target_type, target_id, action, weight, actor, at FROM usage_events WHERE at>=? ORDER BY at DESC LIMIT 200",
                    (since,),
                ).fetchall()
            ]
            feedbacks = [
                dict(r)
                for r in db.execute(
                    "SELECT target_type, target_id, verdict, reason, at FROM feedback_records WHERE at>=? ORDER BY at DESC LIMIT 200",
                    (since,),
                ).fetchall()
            ]
        misses = self.top_misses(days=days, limit=10)
        return {"events": events, "feedbacks": feedbacks, "misses": misses}
