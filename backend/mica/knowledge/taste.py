"""个人动态认知画像（Living Taste Model）：白盒可编辑偏好、深度底线演化与行为回响。"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

from mica.knowledge.profile import ProfileStore
from mica.knowledge.questions import QuestionStore
from mica.knowledge.sources import list_active_domain_branches
from mica.knowledge.discovery_preferences import DEPTH_LEVELS, is_confirmed_domain
from mica.knowledge.source_excerpt import (
    EVIDENCE_CONDITIONS, SCREENING_CRITERIA, evidence_conditions as _evidence_conditions, grounded_criterion_matches as _grounded_criterion_matches,
    is_verified_claim_record as _is_verified_claim_record, source_ranking_quotes, verify_structured_claims,
)
from mica.knowledge.usage import ARTICLE_VERDICTS, UsageStore, canonical_article_key, canonical_verdict, is_primary_source
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _json, _now, utc_now

from mica.knowledge.taste_scoring import (
    DECAY_LAMBDA,
    DEPTH_LABELS,
    DIRECTION_TOPIC_BASELINE_AFFINITY,
    HALF_LIFE_DAYS,
    KEYWORD_MAX_PENALTY,
    KEYWORD_MIN_ARTICLES,
    KNOWN_FEEDBACK_REVISION_SOURCE,
    SLEEP_CONCEPT_WEIGHT,
    TASTE_PROJECTION_VERSION,
    _EN_STOPWORDS,
    _UTILITY_SCORE,
    _VALUE_EVENT_TO_VERDICT,
    _VERDICT_WEIGHTS,
    _ZH_STOPWORDS,
    _bayesian_score,
    _json_obj,
    _normalize_terms,
    _eval_holdout_ranking,
    _eval_ranking_objective,
    _matching_sleep_matches,
    _matching_sleep_rules,
    extract_concepts,
    normalize_concept,
    prepare_taste_lookup,
    preference_bonus,
    preference_observation,
    semantic_preference,
    scoped_concepts,
    score_cluster_with_taste,
)


def live_preferences(db: Any, state: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    if state is None:
        row = db.execute("SELECT payload_json FROM taste_models WHERE is_active=1").fetchone()
        state = json.loads(row[0]) if row else {}
    rules = [r for r in state.get("editorial_rules", []) if semantic_preference(r)]
    if not rules:
        return []
    config = db.execute("SELECT value FROM workspace_settings WHERE key='discovery'").fetchone()
    sleep = json.loads(config[0]).get("sleep", {}) if config else {}
    if sleep.get("enabled") is False or sleep.get("use_model") is not True:
        return []

    def dependencies(rule: dict[str, Any]) -> set[str]:
        return set(rule["feedback_ids"]).union((rule.get("replay") or {}).get("feedback_ids", []))

    valid = UsageStore.valid_public_feedback_ids(db, set().union(*(dependencies(r) for r in rules)))
    profile = (ProfileStore._active(db) or {}).get("profile") or {}
    directions = {(d["domain"], d["id"]) for d in profile.get("discovery_directions", []) if d.get("sleep_public_name")}
    return [r for r in rules if dependencies(r) <= valid and r["domain"] in profile.get("domains", [])
            and (not r.get("direction_id") or (r["domain"], r["direction_id"]) in directions)]


def _project_topics(topics: list[dict[str, Any]], profile: dict[str, Any]) -> list[dict[str, Any]]:
    domains = set(profile.get("domains") or [])
    directions, selected, learned = [], [], []
    for topic in topics:
        if topic.get("direction_id"):
            directions.append(topic)
        elif topic["name"] in domains:
            selected.append(topic)
        else:
            learned.append(topic)
    return directions + selected + learned


class TasteModelService:
    def __init__(
        self,
        workspace: WorkspaceStore,
        profiles: ProfileStore,
        usage: UsageStore,
        questions: QuestionStore,
        models: Any,
    ):
        self.workspace = workspace
        self.profiles = profiles
        self.usage = usage
        self.questions = questions
        self.models = models

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS taste_recheck_scopes (
                domain TEXT PRIMARY KEY, revision INTEGER NOT NULL
            )""")
            db.execute(
                """CREATE TABLE IF NOT EXISTS taste_models (
                    revision INTEGER PRIMARY KEY AUTOINCREMENT,
                    payload_json TEXT NOT NULL,
                    signal_count_30d INTEGER NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'realtime_feedback',
                    change_log_json TEXT NOT NULL DEFAULT '{}',
                    acknowledged_at TEXT
                )"""
            )
            cols = {r[1] for r in db.execute("PRAGMA table_info(taste_models)")}
            for name, decl in (
                ("source", "TEXT NOT NULL DEFAULT 'realtime_feedback'"),
                ("change_log_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("acknowledged_at", "TEXT"),
            ):
                if name not in cols:
                    db.execute(f"ALTER TABLE taste_models ADD COLUMN {name} {decl}")
            db.execute(
                "CREATE INDEX IF NOT EXISTS taste_models_active ON taste_models(is_active, revision DESC)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS taste_models_source ON taste_models(source, revision DESC)")
            stale = db.execute("""SELECT 1 FROM taste_models WHERE is_active=1
                AND COALESCE(json_extract(payload_json,'$.projection_version'),0)<?""", (TASTE_PROJECTION_VERSION,)).fetchone()
            if stale:
                state = self.current(connection=db)
                payload, count = self._recompute_from_ledger(
                    state, connection=db, source_signals=self.usage.public_host_signals(db, _now()),
                )
                payload.pop("_depth_reasons", None)
                self._commit_new_revision(payload, signal_count_30d=count, expected_revision=state["revision"],
                                          connection=db, source="feedback_replay",
                                          change_log={"affected_domains": ["*"], "effect": "按有效反馈重新计算画像"})

    @staticmethod
    def _depth_floor_from_profile(depth: str) -> float:
        return {"overview": 1.0, "practical": 2.5, "expert": 3.5}.get(depth, 2.5)

    @staticmethod
    def depth_label(floor: float) -> str:
        level = max(1, min(4, int(round(float(floor)))))
        return DEPTH_LABELS[level]

    def _protected_concepts(self) -> set[str]:
        """汇集不可被负反馈误杀的核心保护词（high_keywords、锁定专题、画像核心领域）。"""
        protected: set[str] = set()

        def _add(raw: str) -> None:
            text = (raw or "").strip()
            if not text:
                return
            protected.add(text.lower())
            norm = normalize_concept(text)
            if norm:
                protected.add(norm)
            for tok in extract_concepts(text, limit=8):
                protected.add(tok.lower())
                ntok = normalize_concept(tok)
                if ntok:
                    protected.add(ntok)

        prompts = self.models.get_domain_prompts().get("value") or {}
        for kw in prompts.get("high_keywords") or []:
            _add(str(kw))
        prof = (self.profiles.current() or {}).get("profile") or {}
        for dom in prof.get("domains") or []:
            _add(str(dom))
        with self.workspace.connection() as db:
            for row in list_active_domain_branches(db, locked_only=True):
                _add(str(row["domain"]))
                _add(str(row["name"]))
        return protected

    def _is_protected(self, term: str, protected: set[str]) -> bool:
        low = (term or "").strip().lower()
        norm = normalize_concept(term)
        return bool((low and low in protected) or (norm and norm in protected))

    def _collect_active_anchors(self, prof: dict[str, Any]) -> list[str]:
        anchors: list[str] = []
        seen: set[str] = set()

        def _push(label: str) -> None:
            clean = " ".join(label.split())[:120]
            if clean and clean.casefold() not in seen:
                seen.add(clean.casefold())
                anchors.append(clean)

        task_title = str(prof.get("task_title") or "").strip()
        if task_title and task_title != "持续跟踪关注主题的更新":
            _push(f"课题：{task_title[:110]}")
        for q in self.questions.list_questions(refresh=False).get("questions", []):
            if q.get("demand_state") in ("active", "open") and q.get("public_query_confirmed") and q.get("public_query"):
                _push(f"探针：{q['public_query'][:80]}")
            if len(anchors) >= 6:
                break

        # 外发锚点只采纳独立批准的探针词和已公开的缺口；追问正文留在本机。
        for miss in self.usage.top_misses(days=7, limit=5, public_only=True):
            terms = extract_concepts(str(miss.get("query") or ""), limit=2)
            for t in terms:
                norm = normalize_concept(t)
                if norm:
                    _push(f"缺口：{norm}")
                if len(anchors) >= 8:
                    return anchors[:8]
        return anchors[:8]

    def _bootstrap_payload(self) -> dict[str, Any]:
        active = self.profiles.current() or {}
        prof = active.get("profile") or {}
        domains = list(prof.get("domains") or [])
        base_floor = self._depth_floor_from_profile(str(prof.get("depth") or "practical"))

        topics = [
            {
                "name": dom,
                "parent_domain": dom,
                "affinity": 0.72,
                "depth_floor": base_floor,
                "depth_label": self.depth_label(base_floor),
                "trend": "flat",
                "known_count": 0,
                "neg_streak": 0,
            }
            for dom in domains
        ]
        seen_names = {t["name"].casefold() for t in topics}
        with self.workspace.connection() as db:
            for row in list_active_domain_branches(db):
                bname = str(row["name"] or "").strip()
                if bname and bname.casefold() not in seen_names:
                    seen_names.add(bname.casefold())
                    topics.append(
                        {
                            "name": bname,
                            "parent_domain": str(row["domain"] or ""),
                            "affinity": 0.72 if row["locked"] else 0.65,
                            "depth_floor": base_floor,
                            "depth_label": self.depth_label(base_floor),
                            "trend": "flat",
                            "known_count": 0,
                            "neg_streak": 0,
                            "locked": bool(row["locked"]),
                        }
                    )
        # 方向 topic 从一开始就存在，与重算/改评/撤销后的基线一致。
        for direction in {direction["id"]: direction for direction in prof.get("discovery_directions", [])}.values():
            configured = direction["depth"] if direction["depth"] != "inherit" else prof.get("depth", "practical")
            self._match_or_create_topic(
                topics, domain=direction["domain"], topic="", topic_branch="",
                base_floor=float(DEPTH_LEVELS.get(configured) or 2), direction=direction,
            )
        return {
            "computed_at": _now(),
            "projection_version": TASTE_PROJECTION_VERSION,
            "signal_count_30d": 0,
            "exploration_quota": 0.1,
            "topics": _project_topics(topics, prof),
            "concept_weights": {},
            "signal_type_weights": {},
            "ranking_weights": {},
            "editorial_rules": [],
            "active_anchors": self._collect_active_anchors(prof),
            "recent_deltas": [],
            "source_signals": {"proven_hosts": [], "noisy_hosts": []},
            "manual_overrides": {
                "topics": {},
                "concepts": {},
                "forgotten_concepts": {},
                "forgotten_signal_types": {},
            },
        }

    def unseen_sleep_update(self, *, connection: Any = None) -> dict[str, Any] | None:
        """若存在尚未被用户确认的睡梦巩固版本（且未被回滚覆盖），返回变更摘要。"""
        with (nullcontext(connection) if connection is not None else self.workspace.connection()) as db:
            row = db.execute(
                """SELECT revision, change_log_json, created_at
                   FROM taste_models
                   WHERE source='sleep_consolidation' AND acknowledged_at IS NULL
                   ORDER BY revision DESC LIMIT 1"""
            ).fetchone()
            if row is None:
                return None
            newer_rollback = db.execute(
                "SELECT 1 FROM taste_models WHERE source='rollback' AND revision>? LIMIT 1",
                (row["revision"],),
            ).fetchone()
            if newer_rollback is not None:
                return None
        log = _json_obj(row["change_log_json"])
        return {
            "revision": row["revision"],
            "created_at": row["created_at"],
            "sleep_day": log.get("sleep_day") or str(row["created_at"])[:10],
            **log,
        }

    def acknowledge_sleep_update(self) -> dict[str, Any]:
        ts = _now()
        with self.workspace.connection(write=True) as db:
            db.execute(
                "UPDATE taste_models SET acknowledged_at=? WHERE source='sleep_consolidation' AND acknowledged_at IS NULL",
                (ts,),
            )
        return self.current()

    def sleep_logs(self, limit: int = 7) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 50))
        with self.workspace.connection() as db:
            rows = db.execute(
                """SELECT revision, signal_count_30d, source, change_log_json, acknowledged_at, created_at
                   FROM taste_models WHERE source='sleep_consolidation'
                   ORDER BY revision DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [
            {
                "revision": r["revision"],
                "signal_count_30d": r["signal_count_30d"],
                "source": r["source"],
                "change_log": _json_obj(r["change_log_json"]),
                "acknowledged_at": r["acknowledged_at"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    sleep_log = sleep_logs

    def current(self, *, connection: Any = None) -> dict[str, Any]:
        with (nullcontext(connection) if connection is not None else self.workspace.connection()) as db:
            row = db.execute(
                "SELECT * FROM taste_models WHERE is_active=1 ORDER BY revision DESC LIMIT 1"
            ).fetchone()
        if row is not None:
            payload = json.loads(row["payload_json"])
            payload.setdefault("concept_weights", {})
            payload.setdefault("signal_type_weights", {})
            payload.setdefault("ranking_weights", {})
            payload.setdefault("source_signals", {"proven_hosts": [], "noisy_hosts": []})
            payload.setdefault("manual_overrides", {"topics": {}, "concepts": {}, "forgotten_concepts": {}, "forgotten_signal_types": {}})
            keys = set(row.keys())
            return {
                "revision": row["revision"],
                "signal_count_30d": row["signal_count_30d"],
                "created_at": row["created_at"],
                "source": row["source"] if "source" in keys else "realtime_feedback",
                "change_log": _json_obj(row["change_log_json"]) if "change_log_json" in keys else {},
                "acknowledged_at": row["acknowledged_at"] if "acknowledged_at" in keys else None,
                "unseen_sleep_update": self.unseen_sleep_update(connection=connection),
                **payload,
            }
        if connection is None:
            with self.workspace.connection(write=True) as db:
                return self.current(connection=db)
        return self._commit_new_revision(
            self._bootstrap_payload(), signal_count_30d=0, source="bootstrap", connection=connection,
        )

    def _commit_new_revision(
        self,
        payload: dict[str, Any],
        *,
        signal_count_30d: int,
        source: str = "realtime_feedback",
        change_log: dict[str, Any] | None = None,
        acknowledged_at: str | None = None,
        expected_revision: int | None = None,
        connection: Any = None,
    ) -> dict[str, Any]:
        ts = _now()
        payload = {**payload, "computed_at": ts, "signal_count_30d": signal_count_30d}
        log_dict = dict(change_log) if change_log is not None else {}
        with (nullcontext(connection) if connection is not None else self.workspace.connection(write=True)) as db:
            if expected_revision is not None and db.execute(
                "SELECT 1 FROM taste_models WHERE is_active=1 AND revision=?", (expected_revision,),
            ).fetchone() is None:
                raise WorkspaceError("认知画像在睡梦巩固期间已更新", 409)
            db.execute("UPDATE taste_models SET is_active=0 WHERE is_active=1")
            cur = db.execute(
                """INSERT INTO taste_models
                   (payload_json, signal_count_30d, is_active, created_at, source, change_log_json, acknowledged_at)
                   VALUES (?,?,1,?,?,?,?)""",
                (_json(payload), signal_count_30d, ts, source, _json(log_dict), acknowledged_at),
            )
            rev = cur.lastrowid
            scopes = log_dict.get("affected_domains", [])
            if source in ("manual_edit", "rollback", "profile_sync"):
                scopes = ["*"]
            db.executemany(
                """INSERT INTO taste_recheck_scopes(domain,revision) VALUES(?,?)
                   ON CONFLICT(domain) DO UPDATE SET revision=excluded.revision""",
                [(domain, rev) for domain in set(scopes) if domain],
            )
            if "from_revision" in log_dict:
                log_dict["to_revision"] = rev
                db.execute(
                    "UPDATE taste_models SET change_log_json=? WHERE revision=?",
                    (_json(log_dict), rev),
                )
        return {
            "revision": rev,
            "created_at": ts,
            "source": source,
            "change_log": log_dict,
            "acknowledged_at": acknowledged_at,
            "unseen_sleep_update": self.unseen_sleep_update(connection=connection),
            **payload,
        }

    def _base_payload_from_state(self, state: dict[str, Any]) -> dict[str, Any]:
        return {
            "projection_version": state.get("projection_version", 0),
            "exploration_quota": state.get("exploration_quota", 0.1),
            "topics": [dict(t) for t in state.get("topics") or []],
            "concept_weights": {k: dict(v) for k, v in (state.get("concept_weights") or {}).items()},
            "signal_type_weights": {k: dict(v) for k, v in (state.get("signal_type_weights") or {}).items()},
            "ranking_weights": deepcopy(state.get("ranking_weights") or {}),
            "editorial_rules": [dict(r) for r in (state.get("editorial_rules") or [])],
            "active_anchors": list(state.get("active_anchors") or []),
            "recent_deltas": list(state.get("recent_deltas") or []),
            "source_signals": dict(state.get("source_signals") or {"proven_hosts": [], "noisy_hosts": []}),
            "sleep_learning": dict(state.get("sleep_learning") or {}),
            "manual_overrides": {
                "topics": dict((state.get("manual_overrides") or {}).get("topics") or {}),
                "concepts": dict((state.get("manual_overrides") or {}).get("concepts") or {}),
                "forgotten_concepts": dict((state.get("manual_overrides") or {}).get("forgotten_concepts") or {}),
                "forgotten_signal_types": dict((state.get("manual_overrides") or {}).get("forgotten_signal_types") or {}),
            },
        }

    def _match_or_create_topic(
        self,
        topics: list[dict[str, Any]],
        *,
        domain: str,
        topic: str,
        topic_branch: str,
        base_floor: float,
        direction: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        ident = (direction or {}).get("id", "")
        branch_clean = (f"{domain} · {direction['name']}" if direction else topic_branch or "").strip()[:120]
        topic_clean = (topic or "").strip()[:80]
        domain_clean = (domain or "").strip()[:80]
        if branch_clean:
            matched = next((t for t in topics if (t.get("direction_id") == ident if ident else
                           not t.get("direction_id") and t["name"].casefold() == branch_clean.casefold())), None)
            if matched is None:
                matched = {
                    "name": branch_clean,
                    "parent_domain": domain_clean,
                    "affinity": DIRECTION_TOPIC_BASELINE_AFFINITY if ident else 0.65,
                    "depth_floor": base_floor,
                    "depth_label": self.depth_label(base_floor),
                    "trend": "flat",
                    "known_count": 0,
                    "neg_streak": 0,
                }
                topics.append(matched)
            if ident:
                matched["direction_id"] = ident
                matched["local_only"] = True
            return matched

        target_name = topic_clean or domain_clean or "未分类"
        matched = next((t for t in topics if t["name"].casefold() == target_name.casefold()), None)
        if matched is None and domain_clean:
            matched = next((t for t in topics if t["name"].casefold() == domain_clean.casefold()), None)
        if matched is None:
            matched = {
                "name": target_name,
                "parent_domain": domain_clean or target_name,
                "affinity": 0.65,
                "depth_floor": base_floor,
                "depth_label": self.depth_label(base_floor),
                "trend": "flat",
                "known_count": 0,
                "neg_streak": 0,
            }
            topics.append(matched)
        return matched

    def _apply_verdict_delta(
        self,
        *,
        matched: dict[str, Any] | None,
        concept_weights: dict[str, dict[str, Any]],
        type_weights: dict[str, dict[str, Any]],
        terms: list[str],
        signal_type: str,
        verdict: str,
        reason: str = "",
        weight: float = 0.0,
        protected: set[str],
        decay: float = 1.0,
        ts_now: str = "",
        forgotten_concepts: dict[str, str] | None = None,
        forgotten_types: dict[str, str] | None = None,
        protect_affinity: bool = False,
        ranking_weights: dict[str, Any] | None = None,
        domain: str = "",
        direction_id: str = "",
    ) -> None:
        """按有效事实累计权重。撤销通过重放当前事实处理。"""
        verdict = canonical_verdict(verdict, reason)
        if verdict == "known":
            return
        spec = _VERDICT_WEIGHTS.get(verdict)
        if spec is None:
            step_c = 0.7 if weight else 0.5
            spec = {
                "c_pos": step_c, "c_neg": 0.0, "t_pos": 0.5, "t_neg": 0.0,
                "aff": 0.03 * max(float(weight or 0.5), 0.4),
                "depth": 0.0, "known_inc": 0, "streak_aff": False,
            }

        c_pos = float(spec["c_pos"]) * decay
        c_neg = float(spec["c_neg"]) * decay
        t_pos = float(spec["t_pos"]) * decay
        t_neg = float(spec["t_neg"]) * decay
        depth_delta = float(spec["depth"]) * decay

        ts_stamp = ts_now or _now()
        weight_maps = [(concept_weights, type_weights)]
        if ranking_weights is not None and domain:
            scoped = ranking_weights.setdefault(domain, {}).setdefault(
                direction_id, {"concept_weights": {}, "signal_type_weights": {}},
            )
            weight_maps.append((scoped["concept_weights"], scoped["signal_type_weights"]))

        for concept_map, type_map in weight_maps:
            for term in terms:
                if forgotten_concepts and ts_stamp <= forgotten_concepts.get(term, ""):
                    continue
                neg_effective = 0.0 if (c_neg > 0 and self._is_protected(term, protected)) else c_neg
                if c_pos == 0.0 and neg_effective == 0.0:
                    continue
                entry = dict(concept_map.get(term) or {"pos": 0.0, "neg": 0.0, "score": 0.0})
                entry["pos"] = round(float(entry.get("pos", 0.0)) + c_pos, 3)
                entry["neg"] = round(float(entry.get("neg", 0.0)) + neg_effective, 3)
                entry["score"] = _bayesian_score(entry["pos"], entry["neg"])
                entry["updated_at"] = ts_stamp
                concept_map[term] = entry

            if signal_type and (t_pos or t_neg) and not (forgotten_types and ts_stamp <= forgotten_types.get(signal_type, "")):
                entry = dict(type_map.get(signal_type) or {"pos": 0.0, "neg": 0.0})
                entry["pos"] = round(float(entry["pos"]) + t_pos, 3)
                entry["neg"] = round(float(entry["neg"]) + t_neg, 3)
                entry["score"] = _bayesian_score(entry["pos"], entry["neg"])
                type_map[signal_type] = entry

        if matched is None:
            return
        old_floor = float(matched.get("depth_floor", 2.5))
        old_aff = float(matched.get("affinity", 0.65))
        new_floor = old_floor if matched.get("manual_depth") else max(1.0, min(4.0, round(old_floor + depth_delta, 1)))
        matched["depth_floor"] = new_floor
        matched["depth_label"] = self.depth_label(new_floor)
        if spec["known_inc"]:
            matched["known_count"] = int(matched.get("known_count", 0)) + int(spec["known_inc"])

        if spec["streak_aff"]:
            matched["neg_streak"] = int(matched.get("neg_streak", 0)) + 1
            if matched["neg_streak"] >= 2 and not protect_affinity:
                matched["affinity"] = max(0.1, round(old_aff + float(spec["aff"]) * decay, 2))
                matched["trend"] = "down"
        elif spec["aff"] > 0:
            matched["neg_streak"] = 0
            matched["affinity"] = min(1.0, round(old_aff + float(spec["aff"]) * decay, 2))
            matched["trend"] = "up"

    @staticmethod
    def _format_effect(verdict: str, terms_preview: str, matched: dict[str, Any], depth_label: str) -> str:
        if verdict in ("high_value", "verify_l3", "deep_intel_keep", "wechat_pushed"):
            return f"已按高价值强化「{terms_preview}」（后续优先追踪同类深度证据）"
        if verdict == "cited_in_output":
            return f"已强力记录引用概念「{terms_preview}」（后续优先追踪同类高价值证据）"
        if verdict == "useful":
            return f"已按有用轻度强化「{terms_preview}」"
        if verdict == "kept_to_vault":
            return f"已沉淀智库并轻度强化「{terms_preview}」（待精读评价确认）"
        if verdict in ("no_value", "irrelevant"):
            return "已记录单篇负评，关键词按同方向的多篇评价校准"
        if verdict in ("retract", "archive_cleanup", "deep_intel_dismiss", "question_dismiss"):
            return f"已记录负向纠偏并下调非保护概念「{terms_preview}」"
        if verdict == "known":
            return "已记录这篇材料读过，后续少推荐原文及可确认的重复结论"
        if verdict in ("too_shallow", "insufficient", "question_insufficient"):
            return f"已记录「{matched['name']}」需要更深实证（未扣概念分），深度底线为 {depth_label}"
        return f"已更新「{terms_preview}」偏好权重"

    def rate_article(
        self, target_type: str, target_id: str, *, verdict: str, reason: str = "",
        reason_code: str | None = None, concepts: list[str] | None = None, release_id: str = "", rule_id: str | None = None,
        connection: Any = None, include_feedback: bool = False, observed_reading: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with (nullcontext(connection) if connection is not None else self.workspace.connection(write=True)) as db:
            saved = self.usage.save_article_feedback(
                db, target_type=target_type, target_id=target_id, verdict=verdict, reason=reason,
                reason_code=reason_code, concepts=concepts,
                release_id=release_id, rule_id=rule_id, observed_reading=observed_reading,
            )
            verdict = saved["evaluation"]["verdict"]
            dismissed = verdict == "irrelevant"
            if verdict != "known":
                self._set_article_dismissed(db, saved["identity"], dismissed)
            projected = self._publish_article_feedback(db, saved, verdict)
            if verdict != "known" and saved["identity"]["visibility"] == "public_source":
                db.execute("UPDATE reading_evaluations SET taste_applied=1 WHERE article_key=?",
                           (saved["identity"]["article_key"],))
                saved["evaluation"]["taste_applied"] = True
        return {"verdict": verdict, "dismissed": dismissed and target_type in ("candidate", "signal_cluster"),
                "evaluation": saved["evaluation"], **projected,
                **({"feedback": saved["record"]} if include_feedback else {})}

    def restore_article(self, target_type: str, target_id: str) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            restored = self.usage.restore_article_feedback(db, target_type, target_id)
            if restored["changed"] and not restored.get("known_only"):
                self._set_article_dismissed(db, restored["identity"], False)
            projected = self._publish_article_feedback(db, restored, "restore")
        evaluation = restored.get("evaluation")
        verdict = evaluation["verdict"] if evaluation else None
        return {"restored": True, "verdict": verdict, "evaluation": evaluation,
                "dismissed": verdict == "irrelevant", **projected}

    @staticmethod
    def _set_article_dismissed(db: Any, identity: dict[str, Any], dismissed: bool) -> None:
        if identity["cluster_ids"]:
            db.executemany(
                "UPDATE signal_clusters SET dismissed=?,updated_at=? WHERE id=? AND dismissed<>?",
                [(int(dismissed), _now(), cluster_id, int(dismissed)) for cluster_id in identity["cluster_ids"]],
            )

    def _publish_article_feedback(self, db: Any, saved: dict[str, Any], verdict: str) -> dict[str, Any]:
        identity = saved["identity"]
        if identity["visibility"] != "public_source":
            return {"taste_revision": None, "effect": "已更新本机阅读评价"}
        state = self.current(connection=db)
        if not saved["changed"]:
            return {"taste_revision": state["revision"], "effect": "当前反馈已记录"}
        if verdict == "known" or saved.get("known_only"):
            effect = self._format_effect(verdict, "", {}, "") if verdict == "known" else "已撤销这篇材料的已知标记"
            # 刷新推荐快照，并保持正在进行的排序版本检查。
            updated = self._commit_new_revision(
                self._base_payload_from_state(state), signal_count_30d=state["signal_count_30d"],
                expected_revision=state["revision"], connection=db, source=KNOWN_FEEDBACK_REVISION_SOURCE,
                change_log={"from_revision": state["revision"], "effect": effect},
            )
            return {"taste_revision": updated["revision"], "effect": effect}
        record = saved.get("record") or {}
        prior_evidence = saved.get("prior_evidence") or []
        evidence = record.get("evidence") or next(iter(prior_evidence), {})
        related_evidence = [evidence, *prior_evidence]
        terms = _normalize_terms(
            (saved.get("evaluation") or {}).get("concepts") or identity["concepts"],
            fallback_text=f"{identity['title']} {identity['summary']}", limit=6,
        )
        affected = {identity["domain"], *(entry.get("domain") for entry in related_evidence)} - {"", None}
        payload, count = self._recompute_from_ledger(
            state, connection=db, source_signals=self.usage.public_host_signals(db, _now()),
        )
        payload.pop("_depth_reasons", None)
        # 一律提交全量重放结果：改评与撤销后的画像只由「用户配置 + 手动设置 + 仍有效反馈」决定，
        # 不在受旧评价影响的画像上做 scope 合并，避免方向 topic 残留旧值。
        direction_id = evidence.get("direction_id") or ""
        scope = evidence.get("direction_name") or ""
        topic = next((topic for topic in payload["topics"] if
                      (topic.get("direction_id") == direction_id if direction_id else
                       topic["name"] == (identity["topic_branch"] or identity["domain"]))), None)
        label = scope or identity["topic_branch"] or identity["domain"] or "当前材料"
        effect = ("已撤销评价并重算相关偏好" if verdict == "restore" else
                  self._format_effect(verdict, "、".join(terms[:3]) or label,
                                      topic or {"name": label}, topic["depth_label"] if topic else "默认"))
        now = _now()
        payload["recent_deltas"] = [
            {"action": verdict, "target": (identity["title"] or label)[:80], "effect": effect, "at": now},
            *payload["recent_deltas"],
        ][:10]
        scope_log = {"feedback_id": record.get("id"), "article_key": identity["article_key"],
                     "candidate_id": identity["candidate_id"], "title": identity["title"][:120],
                     "domain": identity["domain"], "direction": label, "direction_id": direction_id,
                     "concepts": terms, "verdict": verdict}
        updated = self._commit_new_revision(
            payload, signal_count_30d=count, expected_revision=state["revision"], connection=db,
            change_log={"from_revision": state["revision"], "feedback": scope_log, "effect": effect,
                        "affected_domains": sorted(affected)},
        )
        return {"taste_revision": updated["revision"], "effect": effect}

    def apply_signal_feedback(
        self,
        *,
        domain: str,
        topic: str = "",
        direction_id: str = "",
        topic_branch: str = "",
        title: str = "",
        verdict: str,
        weight: float = 0.0,
        summary: str = "",
        signal_type: str = "",
        concepts: list[str] | None = None,
        reason: str = "",
        visibility: str = "public_source",
        connection: Any = None,
    ) -> dict[str, Any]:
        """根据轻反馈、伴读评价或采纳动作立即更新细粒度概念、信息形态、深度底线与专题热度。"""
        if visibility != "public_source":
            state = self.current(connection=connection)
            return {
                **state,
                "last_effect": "私有资料评价仅用于本机智库分级，不外发概念",
                "taste_skipped": True,
            }
        if canonical_verdict(verdict, reason) == "known":
            return {**self.current(connection=connection), "last_effect": self._format_effect("known", "", {}, "")}

        with (nullcontext(connection) if connection is not None else self.workspace.connection(write=True)) as db:
            state = self.current(connection=db)
            base = self._base_payload_from_state(state)
            topics = base["topics"]
            concept_weights = base["concept_weights"]
            type_weights = base["signal_type_weights"]
            prof = (self.profiles.current() or {}).get("profile") or {}
            base_floor = self._depth_floor_from_profile(str(prof.get("depth") or "practical"))
            matched = self._match_or_create_topic(
                topics, domain=domain, topic=topic,
                topic_branch=topic_branch, base_floor=base_floor,
                direction=next((d for d in prof.get("discovery_directions", [])
                                if d["id"] == direction_id and d["domain"] == domain), None),
            )
            protect_affinity = matched["name"] == domain and is_confirmed_domain(prof, domain)
            terms = _normalize_terms(concepts, fallback_text=f"{title} {summary[:160]}", limit=6)
            protected = self._protected_concepts()
            ts_now = _now()

            self._apply_verdict_delta(
                matched=matched,
                concept_weights=concept_weights,
                type_weights=type_weights,
                terms=terms,
                signal_type=signal_type,
                verdict=verdict,
                reason=reason,
                weight=weight,
                protected=protected,
                ts_now=ts_now,
                protect_affinity=protect_affinity,
                ranking_weights=base["ranking_weights"], domain=domain, direction_id=direction_id,
            )

            if len(concept_weights) > 80:
                trimmed = sorted(
                    concept_weights.items(),
                    key=lambda kv: (bool(kv[1].get("manual")), abs(float(kv[1].get("score", 0.0))), str(kv[1].get("updated_at", ""))),
                    reverse=True,
                )[:80]
                concept_weights = dict(trimmed)

            topics.sort(key=lambda item: (bool(item.get("pinned")), float(item.get("affinity", 0))), reverse=True)
            terms_preview = "、".join(t for t in terms[:3] if not (verdict in ("no_value", "irrelevant") and self._is_protected(t, protected))) or matched["name"]
            effect = self._format_effect(verdict, terms_preview, matched, matched["depth_label"])
            deltas = [
                {"action": verdict, "target": (title or matched["name"])[:80], "effect": effect, "at": ts_now},
                *base["recent_deltas"],
            ][:10]
            payload = {
                **base,
                "topics": _project_topics(topics, prof),
                "concept_weights": concept_weights,
                "signal_type_weights": type_weights,
                "active_anchors": self._collect_active_anchors(prof),
                "recent_deltas": deltas,
            }
            updated = self._commit_new_revision(
                payload,
                signal_count_30d=int(state.get("signal_count_30d", 0)) + 1,
                source="realtime_feedback",
                change_log={"affected_domains": [domain], "from_revision": state["revision"], "effect": effect},
                connection=db,
            )
            return {**updated, "last_effect": effect}

    def apply_usage_event(self, event: dict[str, Any], connection: Any = None) -> None:
        """对成功写入的新公开事件应用与夜间回放相同的权重。"""
        if event["deduplicated"] or event["visibility"] != "public_source":
            return
        verdict = _VALUE_EVENT_TO_VERDICT.get(event["action"])
        meta = _json_obj(event["meta_json"])
        if not verdict or not (meta.get("domain") or meta.get("topic_branch")):
            return
        self.apply_signal_feedback(
            domain=meta.get("domain") or "",
            direction_id=meta.get("direction_id") or "",
            topic_branch=meta.get("topic_branch") or "",
            title=meta.get("title") or "",
            summary=meta.get("summary") or "",
            signal_type=meta.get("signal_type") or "",
            concepts=meta.get("concepts") or [],
            verdict=verdict,
            connection=connection,
        )

    @staticmethod
    def _forget_ranking_weight(base: dict[str, Any], kind: str, key: str) -> None:
        for directions in base["ranking_weights"].values():
            for weights in directions.values():
                weights[kind].pop(key, None)

    def forget_concept(self, *, revision: int, concept: str) -> dict[str, Any]:
        """白盒移除/遗忘已学到的细粒度概念权重，防止误学锁定。"""
        state = self.current()
        if revision != state["revision"]:
            raise WorkspaceError("认知画像已更新，请刷新后再操作", 409)
        base = self._base_payload_from_state(state)
        raw_low = concept.strip().lower()
        norm_key = normalize_concept(concept) or raw_low
        base["concept_weights"] = {
            k: v
            for k, v in base["concept_weights"].items()
            if k.lower() != raw_low and normalize_concept(k) != norm_key
        }
        base["manual_overrides"]["concepts"].pop(norm_key, None)
        base["manual_overrides"]["concepts"].pop(raw_low, None)
        ts_now = _now()
        base["manual_overrides"]["forgotten_concepts"][norm_key] = ts_now
        self._forget_ranking_weight(base, "concept_weights", norm_key)
        if base["sleep_learning"].get("concepts"):
            base["sleep_learning"]["concepts"] = {
                k: v for k, v in base["sleep_learning"]["concepts"].items() if v.get("term", k) != norm_key
            }
        base["recent_deltas"] = [
            {
                "action": "forget_concept",
                "target": concept[:80],
                "effect": f"已移除概念权重「{concept}」",
                "at": ts_now,
            },
            *base["recent_deltas"],
        ][:10]
        return self._commit_new_revision(
            base,
            signal_count_30d=int(state.get("signal_count_30d", 0)),
            source="manual_edit", expected_revision=state["revision"],
        )

    def update_rules(self, *, revision: int, rules: list[dict[str, Any]]) -> dict[str, Any]:
        state = self.current()
        if revision != state["revision"]:
            raise WorkspaceError("认知画像已更新，请刷新后再保存", 409)
        if not isinstance(rules, list) or len(rules) > 25:
            raise WorkspaceError("筛选条款数量不能超过 25 条", 422)
        prior = {rule["id"]: rule for rule in state.get("editorial_rules", [])}
        normalized: list[dict[str, Any]] = []
        for item in rules:
            if not isinstance(item, dict):
                raise WorkspaceError("条款格式无效", 422)
            polarity = str(item.get("polarity") or "prefer")
            text = str(item.get("text") or "").strip()
            if polarity not in ("prefer", "suppress") or not text or len(text) > 240:
                raise WorkspaceError("条款内容须为 1–240 字符且极性有效", 422)
            before = prior.get(str(item.get("id") or ""))
            if before and before.get("polarity") == polarity and before.get("text") == text:
                normalized.append({**before, "locked": bool(item.get("locked", True))})
                continue
            normalized.append(
                {
                    "id": str(item.get("id") or _id()),
                    "polarity": polarity,
                    "text": text,
                    "evidence": str(item.get("evidence") or "用户显式维护").strip()[:120],
                    "locked": bool(item.get("locked", True)),
                    "origin": "manual",
                }
            )
        base = self._base_payload_from_state(state)
        base["editorial_rules"] = normalized
        return self._commit_new_revision(
            base,
            signal_count_30d=int(state.get("signal_count_30d", 0)),
            source="manual_edit", expected_revision=state["revision"],
        )

    def _keyword_feedback(
        self, feedbacks: list[dict[str, Any]], directions: dict[str, Any],
        protected: set[str], manual_concepts: dict[str, Any], forgotten_concepts: dict[str, str],
    ) -> list[dict[str, Any]]:
        """对照同方向的已评价文章，记录关键词相关的重复反馈。"""
        scope_votes: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
        scope_pos_terms: dict[tuple[str, str], set[str]] = defaultdict(set)
        mentions: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
        seen_articles: set[str] = set()
        for row in feedbacks:
            evidence = row["evidence"]
            url, candidate_id = evidence.get("url"), evidence.get("candidate_id")
            if not url or not candidate_id or type(evidence.get("material_revision")) is not int:
                continue
            article = canonical_article_key(url=url, target_type="candidate", target_id=candidate_id)
            if article in seen_articles:
                continue
            seen_articles.add(article)
            domain, direction = evidence.get("domain") or "", evidence.get("direction_id") or ""
            if not domain or (direction and (directions.get(direction) or {}).get("domain") != domain):
                continue
            text = f"{evidence.get('title') or ''} {evidence.get('excerpt') or ''}"
            # 各评价使用完整的存档标题和摘要。拆出连字符词的组成部分，保留同词反例。
            words = extract_concepts(text, limit=None)
            terms = {normalize_concept(term) for word in words for term in (word, *re.split(r"[-_]", word))
                     if term not in _EN_STOPWORDS} - {""}
            if not terms:
                continue
            scope_votes[domain, direction][row["verdict"]] += 1
            if row["verdict"] in ("high_value", "useful"):
                scope_pos_terms[domain, direction].update(terms)
            for term in terms:
                mentions[domain, direction, term].append(row)

        findings = []
        for (domain, direction, term), hits in mentions.items():
            active_hits = [row for row in hits if row["at"] > forgotten_concepts.get(term, "")]
            if len(active_hits) < KEYWORD_MIN_ARTICLES:
                continue
            verdict, count = Counter(row["verdict"] for row in active_hits).most_common(1)[0]
            if count < KEYWORD_MIN_ARTICLES or verdict not in ("irrelevant", "too_shallow"):
                continue
            # 允许 <=20% 单次手滑杂音（如 4 负 1 误触），拒绝正负真分歧概念。
            if (len(active_hits) - count) * 4 > count:
                continue
            totals = scope_votes[domain, direction]
            has_positives = bool(totals["high_value"] or totals["useful"])
            if has_positives:
                comparison_count = totals.total() - len(active_hits)
                if comparison_count <= 0:
                    continue
                comparison_same_verdict = totals[verdict] - count
                lift = max(0.0, (1.0 - comparison_same_verdict / comparison_count) * (count / len(active_hits)))
            else:
                # 零正例域需 >=4 篇一致负反馈且与正词零交集才温和降噪。
                if verdict != "irrelevant" or count < KEYWORD_MIN_ARTICLES + 1 or term in scope_pos_terms[domain, direction]:
                    continue
                comparison_count = 0
                comparison_same_verdict = 0
                lift = 0.6
            penalty = 0.0
            if verdict == "irrelevant" and term not in manual_concepts and not self._is_protected(term, protected):
                penalty = round(KEYWORD_MAX_PENALTY * lift * count / (count + 2), 3)
            matched_rows = [row for row in active_hits if row["verdict"] == verdict]
            findings.append({
                "term": term, "domain": domain, "direction_id": direction, "verdict": verdict,
                "articles": count, "comparison_articles": comparison_count,
                "comparison_same_verdict": comparison_same_verdict, "weight": -penalty,
                "feedback_ids": sorted(row["id"] for row in matched_rows),
                "latest_vote_at": max(row["at"] for row in matched_rows),
            })
        findings.sort(key=lambda row: (-row["articles"], row["domain"], row["direction_id"], row["term"]))
        return findings[:24]

    def _recompute_from_ledger(
        self,
        state: dict[str, Any],
        *,
        sleep_updates: dict[str, Any] | None = None,
        source_signals: dict[str, list[str]] | None = None,
        connection: Any = None,
        as_of: datetime | None = None,
    ) -> tuple[dict[str, Any], int]:
        """基于 30 天公开账本按小时量化衰减幂等重算，彻底消除原地累乘衰减。"""
        base = self._base_payload_from_state(state)
        now_utc = as_of or utc_now()
        prof = (self.profiles.current() or {}).get("profile") or {}
        domains = list(prof.get("domains") or [])
        base_floor = self._depth_floor_from_profile(str(prof.get("depth") or "practical"))
        manual_overrides = base["manual_overrides"]
        manual_topics = manual_overrides.get("topics") or {}
        manual_concepts = manual_overrides.get("concepts") or {}
        forgotten_concepts = manual_overrides.get("forgotten_concepts") or {}
        forgotten_types = manual_overrides.get("forgotten_signal_types") or {}

        # 1. 重建静态主题基线（profile.domains + domain_branches）
        topics: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        for dom in domains:
            dname = str(dom).strip()
            if not dname or dname.casefold() in seen_names:
                continue
            seen_names.add(dname.casefold())
            topics.append(
                {
                    "name": dname,
                    "parent_domain": dname,
                    "affinity": 0.72,
                    "depth_floor": base_floor,
                    "depth_label": self.depth_label(base_floor),
                    "trend": "flat",
                    "known_count": 0,
                    "neg_streak": 0,
                }
            )
        with self.workspace.connection() as db:
            removed = {r[0] for r in db.execute(
                "SELECT DISTINCT d.value FROM profile_configs p, json_each(p.payload, '$.profile.domains') d"
            )} - set(domains)
            for row in list_active_domain_branches(db):
                if row["domain"] in removed:
                    continue
                bname = str(row["name"] or "").strip()
                if not bname or bname.casefold() in seen_names:
                    continue
                seen_names.add(bname.casefold())
                topics.append(
                    {
                        "name": bname,
                        "parent_domain": str(row["domain"] or ""),
                        "affinity": 0.72 if row["locked"] else 0.65,
                        "depth_floor": base_floor,
                        "depth_label": self.depth_label(base_floor),
                        "trend": "flat",
                        "known_count": 0,
                        "neg_streak": 0,
                        "locked": bool(row["locked"]),
                    }
                )

        directions = {direction["id"]: direction for direction in prof.get("discovery_directions", [])}
        for direction in directions.values():
            configured = direction["depth"] if direction["depth"] != "inherit" else prof.get("depth", "practical")
            self._match_or_create_topic(
                topics, domain=direction["domain"], topic="", topic_branch="",
                base_floor=float(DEPTH_LEVELS.get(configured) or 2), direction=direction,
            )

        # 同一文章只回放最新显式票。历史三档行仅用于兼容缺少反馈记录的文章。
        behavior = self.usage.recent_behavior_summary(days=30, public_only=True, connection=connection, as_of=now_utc)
        evaluations = [entry for entry in behavior["evaluations"]
                       if canonical_verdict(entry["rating"], entry["reason"]) != "known"]
        feedbacks = [row for row in behavior["feedbacks"] if row["verdict"] != "known"]
        events = behavior["events"]
        eval_by_key = {entry["article_key"]: entry for entry in evaluations}
        latest = {}
        for row in feedbacks:
            if row["actor"] == "user" and row["verdict"] in ARTICLE_VERDICTS and row.get("article_key"):
                latest.setdefault(row["article_key"], row)

        explicit_keys = set(eval_by_key) | set(latest)
        explicit_targets = {entry["target_id"] for entry in evaluations}
        for row in latest.values():
            evidence = row["evidence"]
            explicit_targets.update(key for key in (row["target_id"], evidence.get("candidate_id"),
                                                      evidence.get("item_id")) if key)

        ledger_items: list[dict[str, Any]] = []
        for entry in evaluations:
            if entry["article_key"] not in latest:
                ledger_items.append({
                    "at": entry["updated_at"], "id": entry["article_key"],
                    "domain": entry["domain"], "topic_branch": entry["topic_branch"], "concepts": entry["concepts"],
                    "verdict": canonical_verdict(entry["rating"], entry["reason"]), "reason": entry["reason"],
                })

        seen_feedbacks = set()
        for row in feedbacks:
            article_key = row.get("article_key") or f"{row['target_type']}:{row['target_id']}"
            actor, verdict = row["actor"], row["verdict"]
            if actor.startswith("behavior:"):
                continue  # 伴读采用仅用于复盘；实际入库本身已有使用事件。
            if actor == "user" and verdict in ARTICLE_VERDICTS and latest.get(article_key, row)["id"] != row["id"]:
                continue
            dedup_key = (article_key, verdict)
            if dedup_key in seen_feedbacks:
                continue
            seen_feedbacks.add(dedup_key)
            evidence = row["evidence"]
            if row["target_type"] == "question" and not evidence.get("domain"):
                continue
            entry = eval_by_key.get(article_key, {})
            screening = evidence.get("screening") or {}
            ledger_items.append({
                "at": row["at"], "id": row["id"],
                "domain": evidence.get("domain") or entry.get("domain") or "",
                "topic_branch": evidence.get("topic_branch") or entry.get("topic_branch") or "",
                "topic": evidence.get("topic") or "", "direction_id": evidence.get("direction_id") or "",
                "title": evidence.get("title") or "", "summary": screening.get("summary") or evidence.get("excerpt") or "",
                "signal_type": evidence.get("signal_type") or screening.get("signal_type") or "",
                "concepts": evidence.get("concepts") or entry.get("concepts") or [],
                "verdict": verdict, "reason": row["reason"],
            })

        feedback_ids = {row["id"] for row in feedbacks}
        seen_actions = set()
        for event in events:
            if event.get("context_ref") in feedback_ids:
                continue
            action = event["action"]
            verdict = _VALUE_EVENT_TO_VERDICT.get(action)
            meta = event["meta"]
            if not verdict or not (meta.get("domain") or meta.get("topic_branch")):
                continue
            key = meta.get("article_key") or event["target_id"]
            if action == "kept_to_vault" and (key in explicit_keys or event["target_id"] in explicit_targets):
                continue
            dedup_key = (key, action)
            if dedup_key in seen_actions:
                continue
            seen_actions.add(dedup_key)
            ledger_items.append({**meta, "at": event["at"], "id": event["id"], "verdict": verdict})

        ledger_items = [item for item in ledger_items if item.get("domain") not in removed]
        ledger_items.sort(key=lambda item: (item["at"], item["id"]))
        protected = self._protected_concepts()
        concept_weights: dict[str, dict[str, Any]] = {}
        type_weights: dict[str, dict[str, Any]] = {}
        ranking_weights: dict[str, Any] = {}

        for item in ledger_items:
            ts_str = str(item["at"])
            try:
                dt = datetime.fromisoformat(ts_str)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                age_hours = max(0, int((now_utc - dt).total_seconds() // 3600))
            except Exception:
                age_hours = 0
            decay = math.exp(-DECAY_LAMBDA * (age_hours / 24.0))
            direction = directions.get(item.get("direction_id"))
            matched = self._match_or_create_topic(
                topics, domain=item.get("domain") or "", topic=item.get("topic") or "",
                topic_branch=item.get("topic_branch") or "", base_floor=base_floor,
                direction=direction,
            ) if (direction or item.get("domain") or item.get("topic") or item.get("topic_branch")) else None
            terms = _normalize_terms(
                item.get("concepts") or [],
                fallback_text=f"{item.get('title', '')} {item.get('summary', '')}",
                limit=6,
            )
            self._apply_verdict_delta(
                matched=matched,
                concept_weights=concept_weights,
                type_weights=type_weights,
                terms=terms,
                signal_type=item.get("signal_type") or "",
                verdict=item["verdict"],
                reason=item.get("reason") or "",
                protected=protected,
                decay=decay,
                ts_now=ts_str,
                forgotten_concepts=forgotten_concepts,
                forgotten_types=forgotten_types,
                protect_affinity=matched is not None and matched["name"] == (item.get("domain") or "") and is_confirmed_domain(prof, item.get("domain") or ""),
                ranking_weights=ranking_weights, domain=item.get("domain") or "",
                direction_id=item.get("direction_id") or "",
            )

        # 3. 睡梦深度校准与 LLM 提纯概念增量
        depth_reasons: dict[str, str] = {}
        learned = base["sleep_learning"]
        min_day = (now_utc - timedelta(days=30)).date().isoformat()
        learned_concepts = learned.get("concepts") or {}
        learned_depth = learned.get("depth") or {}
        prev_cal = learned.get("calibration") or {}
        previous_rules = [dict(r) for r in state.get("editorial_rules") or [] if r.get("domain") not in removed]
        incoming = sleep_updates or {}
        refs = {
            ref for entry in (*learned_concepts.values(), *learned_depth.values(), *previous_rules,
                              *(prev_cal.get("source_biases") or {}).values(),
                              *(prev_cal.get("domain_biases") or {}).values(),
                              *(incoming.get("contributions") or []))
            for ref in (entry.get("feedback_ids") or []) if isinstance(ref, str)
        }
        refs.update(ref for ref in (prev_cal.get("calibration_refs") or []) if isinstance(ref, str))
        refs.update(fid for r in previous_rules for fid in (r.get("replay") or {}).get("feedback_ids", []))
        with (nullcontext(connection) if connection is not None else self.workspace.connection()) as db:
            valid_refs = self.usage.valid_public_feedback_ids(db, refs)

        for rule in previous_rules:
            if not set((rule.get("replay") or {}).get("feedback_ids", [])) <= valid_refs:
                rule["replay"] = {"status": "pending", "evaluated": 0}
                if rule.get("criterion") == "semantic_v1":
                    rule["expires_on"] = (datetime.fromisoformat(rule["day"]).date() + timedelta(days=30)).isoformat()

        def effective(entry: dict[str, Any]) -> bool:
            ids = entry.get("feedback_ids") or []
            scope = entry.get("direction_id") or ""
            fresh = entry.get("day", "") >= min_day
            if entry.get("criterion") == "semantic_v1":
                fresh = entry.get("expires_on", "") >= now_utc.date().isoformat()
            return bool(ids and set(ids) <= valid_refs and fresh and entry.get("domain") not in removed
                        and (not scope or scope in directions))

        def valid_concept(entry: dict[str, Any]) -> bool:
            pol, term = entry.get("polarity"), entry.get("term", "")
            if not term or entry.get("day", "") <= forgotten_concepts.get(term, "")[:10] or not effective(entry):
                return False
            if pol == "prefer":
                return True
            return (pol == "suppress" and len(entry.get("feedback_ids") or []) >= 2
                    and term not in manual_concepts and not self._is_protected(term, protected))

        concepts_by_term = {key: entry for key, entry in learned_concepts.items() if valid_concept(entry)}
        depth_by_topic = {key: entry for key, entry in learned_depth.items() if effective(entry)}
        retired_texts = {str(t).strip() for t in (incoming.get("retire_rules") or []) if str(t).strip()}
        rules_by_text = {
            (rule["polarity"], rule["text"], rule.get("direction_id") or rule.get("domain", ""), rule.get("topic_branch") or ""): dict(rule)
            for rule in previous_rules if not rule.get("locked")
            and (rule.get("origin") == "manual" or (rule.get("criterion") and effective(rule)
                 and rule.get("expires_on", "") >= now_utc.date().isoformat() and rule.get("text", "") not in retired_texts))
        }
        for entry in incoming.get("contributions") or []:
            if not effective(entry):
                continue
            kind = entry["kind"]
            scope = entry.get("direction_id") or (f"{entry['domain']}|{entry['topic_branch']}" if entry.get("topic_branch") else entry["domain"])
            if kind == "concept" and valid_concept(entry):
                ckey = hashlib.sha256(_json([scope, entry["term"]]).encode()).hexdigest()[:32]
                prev_c = concepts_by_term.get(ckey)
                merged_ids = (
                    list(dict.fromkeys([*(prev_c.get("feedback_ids") or []), *(entry.get("feedback_ids") or [])]))
                    if prev_c and prev_c.get("polarity") == entry.get("polarity")
                    else list(entry.get("feedback_ids") or [])
                )
                concepts_by_term[ckey] = {**entry, "feedback_ids": merged_ids}
            elif kind == "depth":
                depth_by_topic[scope] = entry
            elif kind == "rule":
                pol, txt = entry["polarity"], entry["text"]
                if txt in retired_texts:
                    continue
                rule_scope = entry.get("direction_id") or entry.get("domain", "")
                rkey = (pol, txt, rule_scope, entry.get("topic_branch") or "")
                prev_r = rules_by_text.get(rkey)
                if entry.get("criterion") == "semantic_v1":
                    if not prev_r:
                        # 一次接收即一个不可变版本，删除后重新归纳不能复用旧匹配。
                        rules_by_text[rkey] = {**entry, "id": _id(), "origin": "sleep", "locked": False}
                    continue
                merged_ids = (
                    list(dict.fromkeys([*(prev_r.get("feedback_ids") or []), *(entry.get("feedback_ids") or [])]))
                    if prev_r and prev_r.get("origin") == "sleep"
                    else list(entry.get("feedback_ids") or [])
                )
                merged_refs = list(entry.get("evidence_refs") or [])
                if prev_r and prev_r.get("origin") == "sleep":
                    seen_refs = {(ref.get("article_key"), ref.get("feedback_id")) for ref in merged_refs}
                    merged_refs = [
                        *(ref for ref in (prev_r.get("evidence_refs") or [])
                          if (ref.get("article_key"), ref.get("feedback_id")) not in seen_refs),
                        *merged_refs,
                    ]
                rule_id = prev_r["id"] if prev_r else hashlib.sha256(_json(rkey).encode()).hexdigest()[:32]
                merged = {**(prev_r if prev_r and prev_r.get("origin") == "sleep" else {}), **entry,
                          "feedback_ids": merged_ids, "evidence_refs": merged_refs, "id": rule_id, "origin": "sleep", "locked": False}
                if prev_r and prev_r.get("accepted_at"):
                    merged["accepted_at"] = prev_r["accepted_at"]
                rules_by_text[rkey] = merged

        for key, entry in concepts_by_term.items():
            age = max(0, (now_utc.date() - datetime.fromisoformat(entry["day"]).date()).days)
            sign = -1.0 if entry.get("polarity") == "suppress" else 1.0
            concepts_by_term[key] = {**entry, "weight": round(sign * SLEEP_CONCEPT_WEIGHT * math.exp(-DECAY_LAMBDA * age), 3)}
        cal_refs = [r for r in (prev_cal.get("calibration_refs") or []) if r in valid_refs]
        calibration = {
            "source_biases": {
                k: v for k, v in (prev_cal.get("source_biases") or {}).items()
                if isinstance(v, dict) and v.get("feedback_ids") and set(v["feedback_ids"]) <= valid_refs and v.get("day", "") >= min_day
            },
            "domain_biases": {
                k: v for k, v in (prev_cal.get("domain_biases") or {}).items()
                if k.split("|", 1)[0] not in removed and isinstance(v, dict) and v.get("feedback_ids") and set(v["feedback_ids"]) <= valid_refs and v.get("day", "") >= min_day
            },
            "feature_weights": dict(prev_cal.get("feature_weights") or {}) if (prev_cal.get("calibration_day", "") >= min_day and len(cal_refs) >= 2) else {},
            "calibration_day": prev_cal.get("calibration_day", "") if len(cal_refs) >= 2 else "",
            "calibration_refs": cal_refs if len(cal_refs) >= 2 else [],
        }
        if not any((calibration["source_biases"], calibration["domain_biases"], calibration["feature_weights"])):
            calibration = {}
        keyword_feedback = self._keyword_feedback(list(latest.values()), directions, protected,
                                                   manual_concepts, forgotten_concepts)
        base["sleep_learning"] = {
            "concepts": concepts_by_term,
            "depth": depth_by_topic,
            "keyword_feedback": [v for v in keyword_feedback if v.get("domain") not in removed],
            "calibration": calibration,
        }

        for key, adjustment in depth_by_topic.items():
            d_id = adjustment.get("direction_id") or ""
            t_branch = adjustment.get("topic_branch") or ""
            dom = adjustment.get("domain") or ""
            matched = next(
                (t for t in topics if d_id and t.get("direction_id") == d_id),
                None,
            ) or (
                next((t for t in topics if (t.get("parent_domain") or t["name"]) == dom and t["name"].casefold() == t_branch.casefold()), None)
                if t_branch else None
            ) or next(
                (t for t in topics if (t.get("direction_id") or t["name"]) == key or (not t.get("direction_id") and t["name"] == dom)),
                None,
            )
            if not matched or ((manual_topics.get("direction:" + matched["direction_id"]) if matched.get("direction_id")
                                else manual_topics.get(matched["name"])) or {}).get("depth_floor") is not None:
                continue
            new_floor = max(1.0, min(4.0, round(float(matched["depth_floor"]) + adjustment["delta"], 1)))
            matched["depth_floor"] = new_floor
            matched["depth_label"] = self.depth_label(new_floor)
            depth_reasons[matched["name"].casefold()] = adjustment.get("reason") or "睡梦深度校准"

        # 4. 沉默疲劳主题温和降温。深度以有效事件和静态水位为准。
        fatigued_topics = {
            str(f.get("name") or "").casefold()
            for f in (behavior.get("silent_fatigue") or [])
            if f.get("kind") == "topic" and f.get("name")
        }
        fatigued_domains = {
            str(f.get("domain") or "").casefold()
            for f in (behavior.get("silent_fatigue") or [])
            if f.get("kind") == "topic" and f.get("domain")
        }
        for t in topics:
            tkey = t["name"].casefold()
            if tkey in fatigued_topics or (not t.get("parent_domain") and tkey in fatigued_domains):
                t["affinity"] = max(0.15, round(float(t["affinity"]) * 0.92, 2))
                if t.get("trend") == "flat":
                    t["trend"] = "down"

        # 5. 回放用户白盒手动覆盖（永不被重算抹除）
        for mname, mov in manual_topics.items():
            if mname in removed:
                continue
            if mname.startswith("direction:"):
                matched = next((t for t in topics if t.get("direction_id") == mname.removeprefix("direction:")), None)
                if matched is None:
                    continue
            else:
                matched = next((t for t in topics if t["name"].casefold() == mname.casefold()), None)
            if matched is None:
                matched = self._match_or_create_topic(
                    topics, domain=mname, topic=mname, topic_branch="", base_floor=base_floor,
                )
            if mov.get("depth_floor") is not None:
                matched["depth_floor"] = max(1.0, min(4.0, round(float(mov["depth_floor"]), 1)))
                matched["depth_label"] = self.depth_label(matched["depth_floor"])
                matched["manual_depth"] = True
            if "hidden" in mov:
                matched["hidden"] = bool(mov["hidden"])
            if "pinned" in mov:
                matched["pinned"] = bool(mov["pinned"])

        for mterm, mval in manual_concepts.items():
            norm = normalize_concept(mterm) or mterm.lower()
            entry = dict(concept_weights.get(norm) or {"pos": 0.0, "neg": 0.0})
            if mval.get("polarity") == "suppress":
                entry["pos"] = float(mval.get("pos", 0.0))
                entry["neg"] = max(float(entry.get("neg", 0.0)), float(mval.get("neg", 1.5)))
            else:
                entry["pos"] = max(float(entry.get("pos", 0.0)), float(mval.get("pos", 1.5)))
                entry["neg"] = float(mval.get("neg", 0.0))
            entry["score"] = _bayesian_score(entry["pos"], entry["neg"])
            entry["manual"] = True
            entry["updated_at"] = mval.get("updated_at") or _now()
            concept_weights[norm] = entry

        # 过滤微小噪声词并保留前 80 个
        concept_weights = {
            k: v
            for k, v in concept_weights.items()
            if v.get("manual") or (float(v.get("pos", 0.0)) + float(v.get("neg", 0.0)) >= 0.12)
        }
        if len(concept_weights) > 80:
            concept_weights = dict(
                sorted(
                    concept_weights.items(),
                    key=lambda kv: (bool(kv[1].get("manual")), abs(float(kv[1].get("score", 0.0))), str(kv[1].get("updated_at", ""))),
                    reverse=True,
                )[:80]
            )

        type_weights = {
            k: v
            for k, v in type_weights.items()
            if (float(v.get("pos", 0.0)) + float(v.get("neg", 0.0)) >= 0.12)
        }

        topics.sort(key=lambda item: (bool(item.get("pinned")), float(item.get("affinity", 0))), reverse=True)

        # 锁定保留排序优先级，不绕过语义偏好的有效证据门槛。
        locked_rules = [dict(r) for r in previous_rules if r.get("locked")
                        and (r.get("criterion") != "semantic_v1" or effective(r))]
        locked_sigs = {
            (r.get("polarity"), r.get("text"), r.get("direction_id") or r.get("domain", ""), r.get("topic_branch") or "")
            for r in locked_rules
        }
        manual_unlocked = [rule for key, rule in rules_by_text.items() if key not in locked_sigs and rule.get("origin") == "manual"]
        sleep_by_scope: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for key, rule in rules_by_text.items():
            if key in locked_sigs or rule.get("origin") == "manual":
                continue
            sleep_by_scope[key[2]].append(rule)

        def priority(rule: dict[str, Any]) -> tuple[int, int]:
            replay = rule.get("replay") or {}
            return {"improved": 3, "no_gain": 1, "rejected": 0}.get(replay.get("status"), 2), int(replay.get("evaluated", 0))

        sleep_unlocked = [r for grp in sleep_by_scope.values() for r in sorted(grp, key=priority)[-3:]]
        sleep_unlocked.sort(key=priority)
        unlocked_rules = [*manual_unlocked, *sleep_unlocked[-(max(0, 16 - len(manual_unlocked))):]] if len(manual_unlocked) < 16 else manual_unlocked[:16]

        clean_signals = base["source_signals"]
        if isinstance(source_signals, dict):
            clean_signals = {
                "proven_hosts": [str(h).strip().lower() for h in (source_signals.get("proven_hosts") or []) if str(h).strip()][:12],
                "noisy_hosts": [str(h).strip().lower() for h in (source_signals.get("noisy_hosts") or []) if str(h).strip()][:12],
            }

        signal_count = len(ledger_items)
        payload = {
            **base,
            "projection_version": TASTE_PROJECTION_VERSION,
            "topics": _project_topics(topics, prof),
            "concept_weights": concept_weights,
            "signal_type_weights": type_weights,
            "ranking_weights": ranking_weights,
            "editorial_rules": [*locked_rules, *unlocked_rules][:24],
            "active_anchors": self._collect_active_anchors(prof),
            "source_signals": clean_signals,
            "_depth_reasons": depth_reasons,
        }
        return payload, signal_count

    def evolve_if_due(self, *, force: bool = False, use_model: bool = False) -> dict[str, Any]:
        if use_model:
            raise WorkspaceError("模型归纳须使用每日睡梦的独立授权", 409)
        if not force:
            state = self.current()
            if utc_now() - datetime.fromisoformat(state["created_at"]) < timedelta(days=1):
                return state
        return self.recompute_local()

    def recompute_local(self) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            state = self.current(connection=db)
            payload, count = self._recompute_from_ledger(
                state, connection=db, source_signals=self.usage.public_host_signals(db, _now()),
            )
            payload.pop("_depth_reasons", None)
            return self._commit_new_revision(payload, signal_count_30d=count, source="manual_edit",
                                             expected_revision=state["revision"], connection=db)

    def sync_static_profile(self) -> dict[str, Any]:
        """Use the same projection after confirmed profile or branch changes."""
        return self.recompute_local()

    sync_profile_and_branches = sync_static_profile

    def update_preferences(
        self,
        *,
        revision: int,
        topic_updates: list[dict[str, Any]] | None = None,
        exploration_quota: float | None = None,
        add_concepts: list[dict[str, Any]] | None = None,
        flip_concept: str | None = None,
        forget_signal_type: str | None = None,
        undo_sleep_item: dict[str, Any] | None = None,
        patch: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """白盒偏好控制：深度底线、置顶/隐藏主题、探索槽配额、手动增翻概念、遗忘形态与撤销睡梦条款。"""
        state = self.current()
        if revision != state["revision"]:
            raise WorkspaceError("认知画像已更新，请刷新后再操作", 409)
        if patch:
            if exploration_quota is None and "exploration_quota" in patch:
                exploration_quota = patch["exploration_quota"]
            if topic_updates is None and "topic_updates" in patch:
                topic_updates = patch["topic_updates"]
            if add_concepts is None:
                if isinstance(patch.get("add_concepts"), list):
                    add_concepts = patch["add_concepts"]
                elif isinstance(patch.get("add_concept"), dict):
                    add_concepts = [patch["add_concept"]]
            if flip_concept is None and "flip_concept" in patch:
                flip_concept = patch["flip_concept"]
            if forget_signal_type is None and "forget_signal_type" in patch:
                forget_signal_type = patch["forget_signal_type"]
            if undo_sleep_item is None and "undo_sleep_item" in patch:
                undo_sleep_item = patch["undo_sleep_item"]

        base = self._base_payload_from_state(state)
        ts_now = _now()
        effects: list[str] = []

        if exploration_quota is not None:
            try:
                q_val = round(float(exploration_quota), 2)
            except (TypeError, ValueError) as exc:
                raise WorkspaceError("探索槽配额无效", 422) from exc
            if q_val not in (0.0, 0.1, 0.2, 0.3):
                raise WorkspaceError("探索槽配额须为 0.0 / 0.1 / 0.2 / 0.3", 422)
            base["exploration_quota"] = q_val
            effects.append(f"探索槽配额调为 {int(round(q_val * 100))}%")

        if topic_updates is not None:
            if not isinstance(topic_updates, list):
                raise WorkspaceError("topic_updates 须为列表", 422)
            for tu in topic_updates:
                if not isinstance(tu, dict) or not str(tu.get("name") or "").strip():
                    raise WorkspaceError("主题更新项缺少有效 name", 422)
                tname = str(tu["name"]).strip()[:120]
                ident = tu.get("direction_id")
                matched = next((t for t in base["topics"] if
                                (t.get("direction_id") == ident if ident else t["name"].casefold() == tname.casefold())), None)
                if ident and matched is None:
                    raise WorkspaceError("该画像方向已变更，请刷新后再调整", 409)
                if matched is None:
                    matched = {
                        "name": tname,
                        "parent_domain": tname,
                        "affinity": 0.65,
                        "depth_floor": 2.5,
                        "depth_label": self.depth_label(2.5),
                        "trend": "flat",
                        "known_count": 0,
                        "neg_streak": 0,
                    }
                    base["topics"].append(matched)
                key = "direction:" + str(matched["direction_id"]) if matched.get("direction_id") else matched["name"]
                ov = dict(base["manual_overrides"]["topics"].get(key) or {})
                if "depth_floor" in tu and tu["depth_floor"] is not None:
                    try:
                        df = round(float(tu["depth_floor"]), 1)
                    except (TypeError, ValueError) as exc:
                        raise WorkspaceError("深度底线须为 1–4 数值", 422) from exc
                    if not 1.0 <= df <= 4.0:
                        raise WorkspaceError("深度底线须在 1.0 至 4.0 之间", 422)
                    matched["depth_floor"] = df
                    matched["depth_label"] = self.depth_label(df)
                    matched["manual_depth"] = True
                    ov["depth_floor"] = df
                if "hidden" in tu:
                    matched["hidden"] = bool(tu["hidden"])
                    ov["hidden"] = bool(tu["hidden"])
                if "pinned" in tu:
                    matched["pinned"] = bool(tu["pinned"])
                    ov["pinned"] = bool(tu["pinned"])
                base["manual_overrides"]["topics"][key] = ov
            base["topics"].sort(key=lambda item: (bool(item.get("pinned")), float(item.get("affinity", 0))), reverse=True)
            effects.append("已更新主题偏好设置")

        if add_concepts is not None:
            items = add_concepts if isinstance(add_concepts, list) else [add_concepts]
            for item in items:
                if not isinstance(item, dict):
                    raise WorkspaceError("概念配置项无效", 422)
                raw_term = str(item.get("term") or "").strip()
                polarity = str(item.get("polarity") or "prefer")
                if polarity not in ("prefer", "suppress"):
                    raise WorkspaceError("概念极性须为 prefer 或 suppress", 422)
                norm = normalize_concept(raw_term) or (raw_term.lower() if 2 <= len(raw_term) <= 40 else "")
                if not norm:
                    raise WorkspaceError("概念词长度须为 2–40 字符", 422)
                entry = dict(base["concept_weights"].get(norm) or {"pos": 0.0, "neg": 0.0})
                if polarity == "prefer":
                    entry["pos"] = max(float(entry.get("pos", 0.0)), 1.5)
                    entry["neg"] = 0.0
                else:
                    entry["pos"] = 0.0
                    entry["neg"] = max(float(entry.get("neg", 0.0)), 1.5)
                entry["score"] = _bayesian_score(entry["pos"], entry["neg"])
                entry["manual"] = True
                entry["updated_at"] = ts_now
                base["concept_weights"][norm] = entry
                base["manual_overrides"]["concepts"][norm] = {
                    "polarity": polarity,
                    "pos": entry["pos"],
                    "neg": entry["neg"],
                    "updated_at": ts_now,
                }
                base["manual_overrides"]["forgotten_concepts"].pop(norm, None)
                effects.append(f"手动标记{'偏好' if polarity == 'prefer' else '降噪'}概念「{norm}」")

        if flip_concept:
            raw_key = flip_concept.strip().lower()
            norm_key = normalize_concept(flip_concept) or raw_key
            target_key = next(
                (k for k in base["concept_weights"] if k.lower() == raw_key or normalize_concept(k) == norm_key),
                None,
            )
            if target_key is None:
                raise WorkspaceError("待翻转极性的概念不存在", 404)
            entry = dict(base["concept_weights"][target_key])
            old_score = float(entry.get("score", 0.0))
            if old_score >= 0:
                entry["neg"] = max(float(entry.get("pos", 0.0)), 1.5)
                entry["pos"] = 0.0
                new_pol = "suppress"
            else:
                entry["pos"] = max(float(entry.get("neg", 0.0)), 1.5)
                entry["neg"] = 0.0
                new_pol = "prefer"
            entry["score"] = _bayesian_score(entry["pos"], entry["neg"])
            entry["manual"] = True
            entry["updated_at"] = ts_now
            base["concept_weights"][target_key] = entry
            base["manual_overrides"]["concepts"][target_key] = {
                "polarity": new_pol,
                "pos": entry["pos"],
                "neg": entry["neg"],
                "updated_at": ts_now,
            }
            effects.append(f"翻转概念「{target_key}」为{'偏好' if new_pol == 'prefer' else '降噪'}")

        if forget_signal_type:
            st = forget_signal_type.strip()
            base["signal_type_weights"].pop(st, None)
            self._forget_ranking_weight(base, "signal_type_weights", st)
            base["manual_overrides"]["forgotten_signal_types"][st] = ts_now
            effects.append(f"已遗忘信息形态「{st}」权重")

        if undo_sleep_item:
            kind = str(undo_sleep_item.get("kind") or "")
            val = str(undo_sleep_item.get("value") or "").strip()
            if kind not in ("concept", "rule", "depth") or not val:
                raise WorkspaceError("撤销项格式无效", 422)
            if kind == "concept":
                norm = normalize_concept(val) or val.lower()
                contributions = base["sleep_learning"].get("concepts") or {}
                base["sleep_learning"]["concepts"] = {
                    key: entry for key, entry in contributions.items() if entry.get("term", key) != norm
                }
                if len(base["sleep_learning"]["concepts"]) == len(contributions) and norm not in base["manual_overrides"]["concepts"]:
                    base["concept_weights"].pop(norm, None)
                    self._forget_ranking_weight(base, "concept_weights", norm)
                    base["manual_overrides"]["forgotten_concepts"][norm] = ts_now
                effects.append(f"已撤销睡梦概念「{val}」")
            elif kind == "rule":
                base["editorial_rules"] = [
                    r for r in base["editorial_rules"] if r.get("id") != val and r.get("text") != val
                ]
                effects.append("已撤销睡梦筛选条款")
            else:
                matched = next((t for t in base["topics"] if val in (t.get("direction_id"), t["name"])), None)
                if matched is None:
                    raise WorkspaceError("该画像方向已变更，请刷新后再调整", 409)
                scope = matched.get("direction_id") or matched["name"]
                base["sleep_learning"]["depth"] = {
                    key: entry for key, entry in (base["sleep_learning"].get("depth") or {}).items()
                    if key not in (scope, matched["name"].casefold())
                }
                base, _ = self._recompute_from_ledger({**state, **base})
                base.pop("_depth_reasons", None)
                effects.append(f"已依据有效反馈重算「{matched['name']}」深度")
        if effects:
            base["recent_deltas"] = [
                {"action": "manual_edit", "target": "白盒调节", "effect": "；".join(effects)[:120], "at": ts_now},
                *base["recent_deltas"],
            ][:10]

        return self._commit_new_revision(
            base,
            signal_count_30d=int(state.get("signal_count_30d", 0)),
            source="manual_edit", expected_revision=state["revision"],
        )

    def history(self, limit: int = 10) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 50))
        with self.workspace.connection() as db:
            rows = db.execute(
                """SELECT revision, payload_json, signal_count_30d, is_active, source, change_log_json, acknowledged_at, created_at
                   FROM taste_models ORDER BY revision DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            payload = _json_obj(r["payload_json"])
            log = _json_obj(r["change_log_json"])
            deltas = payload.get("recent_deltas") or []
            summary = ""
            if r["source"] == "sleep_consolidation":
                summary = f"睡梦巩固（{log.get('sleep_day', '')}）"
            elif r["source"] == "rollback":
                summary = f"回滚至 v{log.get('rolled_back_to', '?')}"
            elif r["source"] == "bootstrap":
                summary = "初始画像建立"
            elif r["source"] in (KNOWN_FEEDBACK_REVISION_SOURCE, "feedback_replay"):
                summary = str(log.get("effect") or "")[:120]
            elif deltas:
                summary = str(deltas[0].get("effect") or deltas[0].get("action") or "")[:120]
            out.append(
                {
                    "revision": r["revision"],
                    "source": r["source"],
                    "is_active": bool(r["is_active"]),
                    "signal_count_30d": r["signal_count_30d"],
                    "created_at": r["created_at"],
                    "acknowledged_at": r["acknowledged_at"],
                    "change_log": log,
                    "summary": summary,
                }
            )
        return out

    def rollback(self, *, target_revision: int, revision: int | None = None) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            state = self.current(connection=db)
            if revision is not None and revision != state["revision"]:
                raise WorkspaceError("认知画像已更新，请刷新后再回滚", 409)
            row = db.execute("SELECT payload_json FROM taste_models WHERE revision=?", (target_revision,)).fetchone()
            if row is None:
                raise WorkspaceError("目标历史版本不存在", 404)
            seed = json.loads(row["payload_json"])
            ts = _now()
            payload, count = self._recompute_from_ledger(
                seed, connection=db, source_signals=self.usage.public_host_signals(db, ts),
                as_of=datetime.fromisoformat(ts),
            )
            payload.pop("_depth_reasons", None)
            payload["recent_deltas"] = [
                {"action": "rollback", "target": f"rev.{target_revision}",
                 "effect": f"已恢复 v{target_revision} 的画像设置并重放有效反馈", "at": ts},
                *(payload.get("recent_deltas") or []),
            ][:10]
            db.execute(
                """UPDATE taste_models SET acknowledged_at=? WHERE source='sleep_consolidation'
                   AND acknowledged_at IS NULL AND revision>?""", (ts, target_revision),
            )
            return self._commit_new_revision(
                payload, signal_count_30d=count, source="rollback", connection=db, expected_revision=state["revision"],
                change_log={"rolled_back_to": target_revision, "from_revision": state["revision"]},
            )

    scoped_concepts = staticmethod(scoped_concepts)
    def feedback_references(self, *, connection: Any = None) -> list[dict[str, Any]]:
        now = utc_now()
        with (nullcontext(connection) if connection is not None else self.workspace.connection()) as db:
            rows = self.usage.public_article_signals(db, (now - timedelta(days=30)).isoformat(), now.isoformat())
        refs = []
        for item in sorted(rows.values(), key=lambda row: row.get("updated_at", ""), reverse=True):
            ev = item.get("evidence") or {}
            if item.get("feedback_id") and ev.get("candidate_id") and ev.get("domain"):
                refs.append({"id": item["feedback_id"], "candidate_id": ev["candidate_id"], "title": ev.get("title", "")[:120],
                             "direction_id": ev.get("direction_id") or "", "domain": ev["domain"],
                             "verdict": item["verdict"], "url": ev.get("url"), "concepts": _normalize_terms(
                                 ev.get("concepts"), fallback_text=f"{ev.get('title', '')} {ev.get('excerpt', '')}", limit=6)})
        return refs[:120]

    def public_prompt_context(self, *, state: dict[str, Any] | None = None, connection: Any = None) -> dict[str, Any]:
        """返回严格脱敏的公开筛选上下文。"""
        state = state or self.current(connection=connection)
        concepts = list((state.get("concept_weights") or {}).items())
        preferred_concepts = [
            k
            for k, v in sorted(concepts, key=lambda kv: float(kv[1].get("score", 0.0)), reverse=True)
            if float(v.get("score", 0.0)) >= 0.18
        ][:12]
        suppressed_concepts = [
            k
            for k, v in sorted(concepts, key=lambda kv: float(kv[1].get("score", 0.0)))
            if float(v.get("score", 0.0)) <= -0.18
        ][:10]
        with (nullcontext(connection) if connection is not None else self.workspace.connection()) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            branch_rows = list_active_domain_branches(db, limit=30)
            feed_rows = (
                db.execute("SELECT id, domain, title FROM feed_sources WHERE status='active'").fetchall()
                if "feed_sources" in tables
                else []
            )
        branches = [
            {
                "id": r["id"],
                "domain": r["domain"],
                "name": r["name"],
                "locked": bool(r["locked"]),
            }
            for r in branch_rows
        ]
        seen_branch = {(b["domain"], b["name"]) for b in branches}
        for sr in feed_rows:
            if " · " in sr["title"]:
                sub = sr["title"].split(" · ", 1)[1].strip()
                if sub and (sr["domain"], sub) not in seen_branch:
                    seen_branch.add((sr["domain"], sub))
                    branches.append({"id": sr["id"], "domain": sr["domain"], "name": sub, "locked": False})
        visible_topics = [t for t in (state.get("topics") or []) if not t.get("hidden") and not t.get("local_only")]
        # 每领域保留至多 2 条高分代表后再按亲和度补齐全局，避免单域占满截断窗口。
        picked: list[dict[str, Any]] = []
        per_domain_count: dict[str, int] = defaultdict(int)
        for t in visible_topics:
            dom = t.get("parent_domain") or t["name"]
            if per_domain_count[dom] < 2:
                picked.append(t)
                per_domain_count[dom] += 1
        for t in visible_topics:
            if len(picked) >= 12:
                break
            if t not in picked:
                picked.append(t)
        return {
            "revision": state["revision"],
            "topics": [
                {"name": t["name"], "domain": t.get("parent_domain") or t["name"],
                 "affinity": t["affinity"], "depth_floor": t["depth_floor"]}
                for t in picked[:12]
            ],
            "branches": branches,
            "preferred_concepts": preferred_concepts,
            "suppressed_concepts": suppressed_concepts,
            "prefer_rules": [
                r["text"] for r in (state.get("editorial_rules") or []) if r.get("polarity") == "prefer" and not r.get("domain")
            ][:6],
            "suppress_rules": [
                r["text"] for r in (state.get("editorial_rules") or []) if r.get("polarity") == "suppress" and not r.get("domain")
            ][:6],
            "active_anchors": self._collect_active_anchors((self.profiles.current() or {}).get("profile") or {}),
            "source_signals": state.get("source_signals") or {"proven_hosts": [], "noisy_hosts": []},
        }


    def screening_context(self, connection: Any = None) -> dict[str, Any]:
        state = self.current(connection=connection)
        manual_concepts = state["manual_overrides"].get("concepts") or {}
        today = utc_now().date().isoformat()
        sleep_rule_refs = {
            ref for r in state.get("editorial_rules", [])
            if not (r.get("origin") == "manual" or r.get("locked") or r.get("criterion") == "semantic_v1")
            for ref in (r.get("feedback_ids") or []) if isinstance(ref, str)
        }
        valid_rule_refs = set()
        if sleep_rule_refs:
            with (nullcontext(connection) if connection is not None else self.workspace.connection()) as db:
                valid_rule_refs = self.usage.valid_public_feedback_ids(db, sleep_rule_refs)
        approved_rules = [
            rule for rule in state.get("editorial_rules", [])
            if rule.get("criterion") != "semantic_v1" and (rule.get("origin") == "manual" or rule.get("locked") or (
                len(rule.get("feedback_ids") or []) >= 2
                and (rule.get("replay") or {}).get("status") == "improved"
                and rule.get("expires_on", "9999-12-31") >= today
                and set(rule["feedback_ids"]) <= valid_rule_refs
            ))
        ]
        with (nullcontext(connection) if connection is not None else self.workspace.connection()) as db:
            preferences = live_preferences(db, state)
        public = self.public_prompt_context(state={**state, "editorial_rules": approved_rules}, connection=connection)
        feedback_refs = self.feedback_references(connection=connection)
        feedback_scopes = {ref["id"]: (ref["domain"], ref["direction_id"]) for ref in feedback_refs}
        learned_terms = set(public["preferred_concepts"]) - manual_concepts.keys()
        learned_concepts: dict[tuple[str, str], set[str]] = defaultdict(set)
        for ref in feedback_refs:
            if ref["verdict"] in ("high_value", "useful"):
                learned_concepts[feedback_scopes[ref["id"]]].update(learned_terms.intersection(ref["concepts"]))
        for entry in self.scoped_concepts(state):
            if entry.get("polarity") != "prefer" or entry["term"] in manual_concepts:
                continue
            scope = (entry["domain"], entry.get("direction_id") or "")
            refs = entry.get("feedback_ids") or []
            if refs and all(feedback_scopes.get(ref) == scope for ref in refs):
                learned_concepts[scope].add(entry["term"])
        topics = [topic for topic in (state.get("topics") or []) if not topic.get("hidden")]
        return {
            **public,
            "preferred_concepts": [term for term, rule in manual_concepts.items() if rule.get("polarity") == "prefer"],
            "learned_concepts": {scope: sorted(terms)[:6] for scope, terms in learned_concepts.items() if terms},
            "direction_depths": {topic["direction_id"]: topic["depth_floor"] for topic in topics if topic.get("direction_id")},
            "domain_depths": {topic["name"]: topic["depth_floor"] for topic in topics
                              if not topic.get("local_only") and topic["name"] == topic.get("parent_domain")},
            "hard_suppressions": [{"term": term, "manual": True} for term, rule in manual_concepts.items()
                                  if rule.get("polarity") == "suppress"],
            "scoped_rules": [rule for rule in approved_rules if rule.get("domain")],
            "observation_rules": [{k: r.get(k) for k in ("id", "domain", "direction_id", "topic_branch",
                                   "scope_kind", "match_when", "not_enough")} for r in preferences],
            "feedback_refs": feedback_refs,
        }

    # --- 睡梦偏好固化、留出集校准与规则回放门控 ---

    @staticmethod
    def _fit_sleep_calibration(evals: list[dict[str, Any]], sleep_day: str) -> dict[str, Any]:
        """用 L2 正则化经验残差从近 30 日人工裁决拟合来源/领域/特征校准参数。"""
        pos = [e for e in evals if e.get("verdict") in ("high_value", "useful")]
        neg = [e for e in evals if e.get("verdict") in ("irrelevant", "too_shallow")]
        if len(pos) < 2 or len(neg) < 2:
            return {}
        by_src: dict[str, list[dict[str, Any]]] = defaultdict(list)
        by_dom: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for ev in evals:
            if not ev.get("feedback_id"):
                continue
            if ev.get("source_id"):
                by_src[ev["source_id"]].append(ev)
            if ev.get("domain"):
                sub = ev.get("confirmed_direction_id") or ev.get("direction_id") or ev.get("topic_branch") or ""
                by_dom[f"{ev['domain']}|{sub}"].append(ev)

        def _fit_bias_group(groups: dict[str, list[dict[str, Any]]], shrink: float, scale: float, cap: float, min_abs: float, limit: int) -> dict[str, dict[str, Any]]:
            out = {}
            for gkey, rows in groups.items():
                if len(rows) < 2:
                    continue
                w = max(-cap, min(cap, round((sum(_UTILITY_SCORE.get(r["verdict"], 0.0) for r in rows) / (len(rows) + shrink)) * scale, 3)))
                if abs(w) >= min_abs:
                    out[gkey] = {"weight": w, "feedback_ids": list(dict.fromkeys(r["feedback_id"] for r in rows)), "day": sleep_day}
            return dict(sorted(out.items(), key=lambda kv: abs(kv[1]["weight"]), reverse=True)[:limit])

        source_biases = _fit_bias_group(by_src, 3.0, 0.85, 0.75, 0.08, 16)
        domain_biases = _fit_bias_group(by_dom, 4.0, 0.7, 0.55, 0.06, 12)
        feature_weights: dict[str, float] = {}
        if len(evals) >= 6:
            scale = 0.35 * len(evals) / (len(evals) + 6.0)
            for fname, fn in (
                ("metrics", lambda e: 1.0 if e.get("metrics") else 0.0),
                ("primary_source", lambda e: 1.0 if (e.get("evidence_level") == "primary" or is_primary_source(e.get("adapter", ""), e.get("source_tier", ""))) else 0.0),
                ("depth", lambda e: (float(e.get("depth", 2.0)) - 2.5) * 0.5),
            ):
                w = max(-0.35, min(0.35, round(((sum(fn(e) for e in pos) / len(pos)) - (sum(fn(e) for e in neg) / len(neg))) * scale, 3)))
                if abs(w) >= 0.04:
                    feature_weights[fname] = w
        cal_refs = list(dict.fromkeys(e["feedback_id"] for e in evals if e.get("feedback_id")))[:40]
        if not any((source_biases, domain_biases, feature_weights)):
            return {}
        return {
            "source_biases": source_biases,
            "domain_biases": domain_biases,
            "feature_weights": feature_weights if len(cal_refs) >= 2 else {},
            "calibration_day": sleep_day,
            "calibration_refs": cal_refs,
        }

    def _apply_replay_gate(
        self,
        db: Any,
        *,
        sleep_day: str,
        prev_state: dict[str, Any],
        new_payload: dict[str, Any],
        new_concept_keys: set[str],
        as_of_iso: str,
    ) -> dict[str, Any]:
        """用近 30 日已评样本对睡梦新增概念与校准参数做反事实回放，拒绝负增益变更。"""
        evals = self.usage.recent_evaluated_candidates(db, days=30, limit=120, as_of=as_of_iso)
        pos = [e for e in evals if e.get("verdict") in ("high_value", "useful")]
        neg = [e for e in evals if e.get("verdict") in ("irrelevant", "too_shallow")]
        if len(evals) < 4 or len(pos) < 2 or len(neg) < 2:
            return {"evaluated": len(evals), "skipped": True, "gain": 0.0, "rejected_terms": [], "kept_calibration": False}

        learning = new_payload["sleep_learning"]
        prev_cal = (prev_state.get("sleep_learning") or {}).get("calibration") or {}
        base_concepts = {k: v for k, v in (learning.get("concepts") or {}).items() if k not in new_concept_keys}
        base_state = {**new_payload, "sleep_learning": {**learning, "concepts": base_concepts, "calibration": prev_cal}}
        base_obj = _eval_ranking_objective(evals, base_state)

        kept_concepts = dict(learning.get("concepts") or {})
        rejected_terms: list[str] = []
        if new_concept_keys:
            cur_state = {**new_payload, "sleep_learning": {**learning, "concepts": kept_concepts, "calibration": prev_cal}}
            cur_obj = _eval_ranking_objective(evals, cur_state)
            for key in sorted(new_concept_keys):
                if key not in kept_concepts:
                    continue
                without = {k: v for k, v in kept_concepts.items() if k != key}
                without_obj = _eval_ranking_objective(evals, {**new_payload, "sleep_learning": {**learning, "concepts": without, "calibration": prev_cal}})
                if without_obj > cur_obj + 1e-4:
                    rejected_terms.append(kept_concepts[key]["term"])
                    kept_concepts = without
                    cur_obj = without_obj
        learning["concepts"] = kept_concepts

        pre_cal_state = {**new_payload, "sleep_learning": {**learning, "calibration": prev_cal}}
        pre_cal_obj = _eval_ranking_objective(evals, pre_cal_state)
        cand_cal = self._fit_sleep_calibration(evals, sleep_day)
        chosen_cal = prev_cal
        best_obj = pre_cal_obj
        if cand_cal:
            for trial in (
                cand_cal,
                {**cand_cal, "feature_weights": {}},
                {**cand_cal, "domain_biases": {}, "feature_weights": {}},
            ):
                if not any((trial.get("source_biases"), trial.get("domain_biases"), trial.get("feature_weights"))):
                    continue
                obj = _eval_ranking_objective(evals, {**new_payload, "sleep_learning": {**learning, "calibration": trial}})
                if obj >= best_obj - 1e-6:
                    best_obj = obj
                    chosen_cal = trial
                    break
        learning["calibration"] = chosen_cal
        return {
            "evaluated": len(evals),
            "skipped": False,
            "baseline_score": round(base_obj, 4),
            "final_score": round(best_obj, 4),
            "gain": round(best_obj - base_obj, 4),
            "rejected_terms": rejected_terms,
            "kept_calibration": bool(chosen_cal and chosen_cal != prev_cal),
        }

    def _replay_sleep_rules(self, db: Any, payload: dict[str, Any], as_of_iso: str) -> dict[str, Any]:
        from .discovery_preferences import assess_candidate, evaluate_sleep_evidence

        rules = payload["editorial_rules"]
        candidates = [rule for rule in rules if rule.get("accepted_at") and rule.get("evidence_refs")
                      and (rule.get("criterion") != "semantic_v1" or semantic_preference(rule))
                      and rule.get("replay", {}).get("status") != "rejected"]
        if not candidates:
            return {}
        observed = {r["id"] for r in candidates if r.get("criterion") == "semantic_v1"}
        evals = self.usage.recent_evaluated_candidates(
            db, days=30, limit=120, as_of=as_of_iso,
            observation_ids=observed if len(observed) == len(candidates) else None,
        )
        active_profile = (self.profiles.current() or {}).get("profile") or {}
        has_dirs = bool(active_profile.get("discovery_directions"))
        enriched_cache: dict[Any, dict[str, Any]] = {}

        def _enrich_holdout(row: dict[str, Any]) -> dict[str, Any]:
            cache_key = row["article_key"]
            if cache_key in enriched_cache:
                return enriched_cache[cache_key]
            is_prim = is_primary_source(row["adapter"], row["source_tier"])
            verified = verify_structured_claims(row.get("verified_claims"), row["excerpt"]) if is_prim else ()
            quotes = tuple(dict.fromkeys((*source_ranking_quotes(row["excerpt"]), *(c["verbatim_quote"] for c in verified)))) if is_prim else ()
            if not has_dirs:
                out = {**row, "grounded_quotes": quotes, "verified_claims": verified}
                enriched_cache[cache_key] = out
                return out
            cand_row = {
                "id": row.get("candidate_id") or "", "material_revision": row.get("material_revision"),
                "domain": row.get("domain") or "", "title": row.get("title") or "",
                "excerpt": row.get("excerpt") or "", "url": row.get("url") or "",
            }
            brief = {
                "depth": int(round(float(row.get("depth") or 2))),
                "evidence_level": row.get("evidence_level") or "secondary",
                "metrics": row.get("metrics") or [],
                "signal_type": row.get("signal_type") or "trend",
                "core_claim": cand_row["title"],
                "core_claim_evidence": cand_row["excerpt"],
                "core_result_evidence": quotes[0] if quotes else "",
            }
            fit = assess_candidate(cand_row, active_profile, brief)
            has_dom_dirs = any(d.get("domain") == cand_row["domain"] for d in (active_profile.get("discovery_directions") or []))
            allowed, _, _, scale = evaluate_sleep_evidence(
                fit, title=cand_row["title"], excerpt=cand_row["excerpt"], quotes=quotes, metrics=row.get("metrics") or (),
                allow_domain_scope=not has_dom_dirs,
            )
            out = {**row, "grounded_quotes": quotes, "verified_claims": verified, "evidence_preference_blocked": not allowed, "sleep_evidence_scale": scale}
            enriched_cache[cache_key] = out
            return out

        results = {}
        prepared: list[tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any], list[dict[str, Any]], bool]] = []
        for rule in candidates:
            rule_dir = str(rule.get("direction_id") or "")
            rule_branch = str(rule.get("topic_branch") or "")
            cited = {ref["article_key"] for ref in rule["evidence_refs"]}
            accepted_at = rule["accepted_at"]
            semantic = rule.get("criterion") == "semantic_v1"
            events = {r["cluster_key"] for r in rule["evidence_refs"] if r.get("cluster_key")}
            holdout = []
            for row in evals:
                if (row["domain"] != rule["domain"] or row["seen_at"] <= accepted_at
                        or row["feedback_at"] <= accepted_at or row["article_key"] in cited):
                    continue
                if semantic:
                    if row.get("material_revision") is None or not preference_observation(rule, row):
                        continue
                    if event := row.get("cluster_key"):
                        if event in events:
                            continue
                        events.add(event)
                elif not ((rule_dir and row["confirmed_direction_id"] == rule_dir
                           and (not rule_branch or row["topic_branch"] == rule_branch))
                          or (not rule_dir and (row.get("topic_branch") or "") == rule_branch)):
                    continue
                holdout.append(_enrich_holdout(row))
            positive = sum(row["verdict"] in ("useful", "high_value") for row in holdout)
            result = {"evaluated": len(holdout), "status": "pending", "positive": positive}
            matched: list[dict[str, Any]] = []
            if semantic:
                matched = [row for row in holdout if preference_observation(rule, row)[0] == "match"]
                result["matched"] = len(matched)
                result["false_matches"] = sum(row["verdict"] in ("irrelevant", "too_shallow") for row in matched)
                # 本轮只使用上次已观察到的反例调权，避免用本轮新标签选择回放分值。
                previous = rule.get("replay") or {}
                hits, errors = previous.get("matched", 0), previous.get("false_matches", 0)
                ceiling = (0.35, 0.6, 0.9, 1.2)[min(3, max(0, hits - errors))]
                result["bonus"] = ceiling * (1 - errors / (1 + hits))
                result["feedback_ids"] = [row["feedback_id"] for row in holdout]
            prepared.append((rule, holdout, result, matched, semantic))

        # 已转正及净命中高的规则优先叠加，避免多条近义规则并行留一时互相抵消为 no_gain。
        prepared.sort(
            key=lambda item: (
                (item[0].get("replay") or {}).get("status") != "improved",
                -float((item[0].get("replay") or {}).get("bonus", 0.0)),
                -(item[2].get("matched", 0) - 2 * item[2].get("false_matches", 0)),
                str(item[0].get("accepted_at") or ""),
                item[0]["id"],
            )
        )
        candidate_ids = {r["id"] for r in candidates}
        active_rules = [r for r in rules if r["id"] not in candidate_ids]
        for rule, holdout, result, matched, semantic in prepared:
            if result["positive"] >= 2 and len(holdout) - result["positive"] >= 2:
                base_state = {**payload, "editorial_rules": active_rules}
                applied_rule = {**rule, "replay": {**result, "status": "improved"}}
                applied_state = {**payload, "editorial_rules": [*active_rules, applied_rule]}
                base_win, base_ndcg = _eval_holdout_ranking(holdout, base_state)
                app_win, app_ndcg = _eval_holdout_ranking(holdout, applied_state)
                win_delta = round(app_win - base_win, 6)
                ndcg_delta = round(app_ndcg - base_ndcg, 6)
                status = "rejected" if (win_delta < 0 or ndcg_delta < 0) else ("improved" if (win_delta > 0 or ndcg_delta > 0) else "no_gain")
                result.update(
                    baseline_score=round(0.5 * base_win + 0.5 * base_ndcg, 4),
                    final_score=round(0.5 * app_win + 0.5 * app_ndcg, 4),
                    gain=round(0.5 * win_delta + 0.5 * ndcg_delta, 4), win_delta=win_delta, ndcg_delta=ndcg_delta,
                    status=status,
                )
                if status == "improved":
                    active_rules = [*active_rules, applied_rule]
            if semantic and result["status"] in ("pending", "improved"):
                support = max((row["feedback_at"] for row in matched
                               if row["verdict"] in ("useful", "high_value")), default="")
                if support and len(matched) > 2 * result["false_matches"]:
                    expiry = datetime.fromisoformat(support).date() + timedelta(days=30)
                    rule["expires_on"] = max(rule["expires_on"], expiry.isoformat())
            results[rule["id"]] = result
        for rule in candidates:
            rule["replay"] = results[rule["id"]]
        return results

    def consolidate_from_sleep(
        self,
        *,
        sleep_day: str,
        reviewed_articles: list[dict[str, Any]],
        taste_updates: dict[str, Any] | None,
        searches_spawned: list[dict[str, Any]],
        source_signals: dict[str, list[str]],
        connection: Any = None,
        as_of: datetime | None = None,
        fit_calibration: bool = False,
    ) -> dict[str, Any]:
        """Publish the projection inside the same transaction as the sleep cursor and actions."""
        prev = self.current(connection=connection)
        protected = self._protected_concepts()
        previous_concepts = (prev.get("sleep_learning") or {}).get("concepts") or {}
        new_payload, signal_count = self._recompute_from_ledger(
            prev, sleep_updates=taste_updates, source_signals=source_signals,
            connection=connection, as_of=as_of,
        )
        depth_reasons = new_payload.pop("_depth_reasons", {})
        learning = new_payload["sleep_learning"]
        new_concept_keys = set((learning.get("concepts") or {}).keys()) - set(previous_concepts.keys())
        as_of_iso = (as_of or utc_now()).isoformat(timespec="microseconds")
        replay_gate: dict[str, Any] = {"evaluated": 0, "skipped": True, "gain": 0.0, "rejected_terms": [], "kept_calibration": False}
        with (nullcontext(connection) if connection is not None else self.workspace.connection()) as db:
            if fit_calibration:
                replay_gate = self._apply_replay_gate(
                    db, sleep_day=sleep_day, prev_state=prev, new_payload=new_payload,
                    new_concept_keys=new_concept_keys, as_of_iso=as_of_iso,
                )
            rule_replay = self._replay_sleep_rules(db, new_payload, as_of_iso)

        prev_cw = prev.get("concept_weights") or {}
        new_cw = new_payload.get("concept_weights") or {}
        concepts_added_prefer = [
            k
            for k, v in new_cw.items()
            if float(v.get("score", 0.0)) >= 0.18
            and float((prev_cw.get(k) or {}).get("score", 0.0)) < 0.18
        ]
        concepts_added_suppress = [
            k
            for k, v in new_cw.items()
            if float(v.get("score", 0.0)) <= -0.18
            and float((prev_cw.get(k) or {}).get("score", 0.0)) > -0.18
            and not self._is_protected(k, protected)
        ]

        for key, entry in (learning.get("concepts") or {}).items():
            if (previous_concepts.get(key) or {}).get("polarity") != entry.get("polarity"):
                (concepts_added_suppress if entry.get("polarity") == "suppress" else concepts_added_prefer).append(entry["term"])
        previous_penalties = {(entry["domain"], entry["direction_id"], entry["term"])
                              for entry in (prev.get("sleep_learning") or {}).get("keyword_feedback", [])
                              if entry["weight"] < 0}
        keyword_feedback = learning["keyword_feedback"]
        concepts_added_suppress.extend(entry["term"] for entry in keyword_feedback if entry["weight"] < 0
                                       and (entry["domain"], entry["direction_id"], entry["term"]) not in previous_penalties)
        concepts_added_prefer = list(dict.fromkeys(concepts_added_prefer))
        concepts_added_suppress = list(dict.fromkeys(concepts_added_suppress))

        old_topics_map = {t["name"].casefold(): t for t in (prev.get("topics") or [])}
        depth_changes: list[dict[str, Any]] = []
        for t in new_payload.get("topics") or []:
            old_t = old_topics_map.get(t["name"].casefold())
            if old_t is None:
                continue
            before = float(old_t.get("depth_floor", 2.5))
            after = float(t.get("depth_floor", 2.5))
            if abs(after - before) >= 0.05:
                depth_changes.append(
                    {
                        "topic": t["name"],
                        "before": before,
                        "after": after,
                        "reason": depth_reasons.get(t["name"].casefold()) or "近 30 日阅读深度与反馈校准",
                    }
                )

        old_rules = prev.get("editorial_rules") or []
        new_rules = new_payload.get("editorial_rules") or []
        def _rule_sig(r: dict[str, Any]) -> tuple[Any, ...]:
            return (r.get("polarity"), r.get("text"), r.get("direction_id") or r.get("domain", ""), r.get("topic_branch") or "")
        old_rule_sigs = {_rule_sig(r) for r in old_rules}
        new_rule_sigs = {_rule_sig(r) for r in new_rules}
        rules_added = [
            {
                "id": r["id"],
                "polarity": r["polarity"],
                "text": r["text"],
                "evidence": r.get("evidence", ""),
            }
            for r in new_rules
            if _rule_sig(r) not in old_rule_sigs
        ]
        rules_removed = [
            {"id": r["id"], "text": r["text"]}
            for r in old_rules
            if _rule_sig(r) not in new_rule_sigs
        ]

        old_sig = prev.get("source_signals") or {}
        new_sig = new_payload.get("source_signals") or {}
        old_proven = set(old_sig.get("proven_hosts") or [])
        old_noisy = set(old_sig.get("noisy_hosts") or [])
        hosts_promoted = [h for h in (new_sig.get("proven_hosts") or []) if h not in old_proven]
        hosts_demoted = [h for h in (new_sig.get("noisy_hosts") or []) if h not in old_noisy]

        before_topics = {(t.get("direction_id") or t["name"]): t for t in prev.get("topics", [])}
        changed_domains = {t["parent_domain"] for t in new_payload["topics"] if t.get("parent_domain")
                           and before_topics.get(t.get("direction_id") or t["name"]) != t}
        for entry in (taste_updates or {}).get("contributions", []):
            if entry.get("domain"):
                changed_domains.add(entry["domain"])
        prev_cal = (prev.get("sleep_learning") or {}).get("calibration") or {}
        new_cal = learning.get("calibration") or {}
        cal_changed = 0
        if new_cal != prev_cal:
            cal_changed = (
                len(new_cal.get("source_biases") or {})
                + len(new_cal.get("domain_biases") or {})
                + len(new_cal.get("feature_weights") or {})
            )
        def active_weights(items: list[dict[str, Any]]) -> dict[str, float]:
            return {r["id"]: weight for r in items if (weight := preference_bonus(r))}

        before, after = active_weights(old_rules), active_weights(new_rules)
        changed_rules = {rid for rid in before.keys() | after.keys() if before.get(rid) != after.get(rid)}
        changed_domains.update(r["domain"] for r in (*old_rules, *new_rules) if r["id"] in changed_rules)
        effective_changes = (
            len(concepts_added_prefer) + len(concepts_added_suppress)
            + len(depth_changes) + len(changed_rules)
            + len(searches_spawned or []) + cal_changed
        )
        change_log = {
            "sleep_day": sleep_day,
            "from_revision": prev["revision"],
            "to_revision": None,
            "reviewed_articles": reviewed_articles,
            "affected_domains": sorted(changed_domains),
            "concepts_added_prefer": concepts_added_prefer,
            "concepts_added_suppress": concepts_added_suppress,
            "keyword_feedback": keyword_feedback,
            "depth_changes": depth_changes,
            "rules_added": rules_added,
            "rules_removed": rules_removed,
            "searches_spawned": [
                {key: s[key] for key in ("id", "query", "reason", "direction_id", "status", "feedback_ids") if key in s}
                for s in (searches_spawned or [])
            ],
            "hosts_promoted": hosts_promoted,
            "hosts_demoted": hosts_demoted,
            "calibration_changes": cal_changed,
            "replay_gate": replay_gate,
            "rule_replay": rule_replay,
            "effective_changes": effective_changes,
            "contributions": [entry for entry in (taste_updates or {}).get("contributions", [])
                              if entry.get("feedback_ids")],
        }
        new_payload["recent_deltas"] = [
            {
                "action": "sleep_consolidation",
                "target": sleep_day,
                "effect": f"睡梦巩固：复盘 {len(reviewed_articles)} 篇，+{len(concepts_added_prefer)} 偏好 / +{len(concepts_added_suppress)} 降噪 / +{cal_changed} 校准",
                "at": _now(),
            },
            *new_payload.get("recent_deltas", []),
        ][:10]
        return self._commit_new_revision(
            new_payload,
            signal_count_30d=signal_count,
            source="sleep_consolidation",
            change_log=change_log,
            acknowledged_at=None,
            expected_revision=prev["revision"], connection=connection,
        )
