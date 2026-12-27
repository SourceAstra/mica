"""公开线索的采集安排、阶段回执与独立筛选。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import logging
import re
import threading
import time
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mica.packs.catalog import find_catalog_source_by_url
from mica.config import runtime_config
from .budgets import BudgetExhausted
from .cancellation import (
    CancelToken, OperationCancelled, bind_token, check_cancelled, current_token,
)
from .discovery_limits import JOB_LEASE, backoff_minutes, stage_limits
from .domain_policy import domain_key, policy_for
from .discovery_excerpt import CandidateExcerpts
from .adapters import release_noise_reason
from .intelligence import (
    BRIEF_READY_SQL, BRIEF_VERSION, LEGACY_TASTE_FILTER_PATTERN,
    SCREENING_INCOMPLETE_SQL, SCREENING_PENDING_SQL,
    IntelligenceBrief, PartialScreeningFailure, PreprocessedEntry, _fallback_cluster_key,
    ScreeningContextChanged, preprocess_batch, screening_score, screening_wave_size,
)
from .screening_rules import (
    L1_UNMATCHED_TOPIC_REASON, TASTE_SUPPRESSION_REASON,
    empirical_l1_admission_score, evaluate_l1_noise, evaluate_l1_verdict,
    evaluate_l2_verdict, l1_can_reopen, select_l1_empirical_admissions,
)
from .discovery_preferences import PROFILE_EXCLUDED_REASON
from .discovery_lineage import approved_recommendation_scope, gap_scope, set_source_decision, source_decision_allows, version_of
from .sources import public_url
from .usage import UsageStore, canonical_article_key
from .intelligence_feed import candidate_visibility_sql, collection_bounds, read_intelligence_feed, read_pipeline_funnel
from .output_language import read_value as read_output_language
from . import runlog
from .sleep_review import SleepReview
from .taste import KNOWN_FEEDBACK_REVISION_SOURCE
from .source_probe import discover_sources_from_feedback, probe_candidates_batch
from .source_recommendations import DiscoveryModels, recommend_sources_for_profile
from .workspace import WorkspaceError, WorkspaceStore, _id, _json, _now, utc_now

LOGGER = logging.getLogger(__name__)
_DEDUP_STOP = frozenset({"the", "a", "an", "for", "and", "with", "of", "in", "on", "to", "via", "using", "based"})
_CANDIDATE_SCOPE_SQL = "(:scope IS NULL OR (c.id,c.material_revision) IN (SELECT key,value FROM json_each(:scope)))"


def _pending_screen_count(db: Any, profile_revision: str | None, scope_json: str | None, cutoff: str) -> int:
    """当前待筛候选数：有短摘、未拍板、在轮次 scope 内。"""
    return db.execute(f"""SELECT COUNT(*) FROM feed_candidates c JOIN feed_sources s ON s.id=c.source_id
        LEFT JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
        WHERE s.status<>'paused' AND c.excerpt<>'' AND c.seen_at<=:cutoff
          AND {SCREENING_PENDING_SQL} AND {_CANDIDATE_SCOPE_SQL} {candidate_visibility_sql(db)}""",
        {"profile_revision": profile_revision, "scope": scope_json, "cutoff": cutoff}).fetchone()[0]


_VERSION_PAT = r"\bv?\d+(?:\.\d+)+(?:-[a-z0-9]+(?:\.[a-z0-9]+)*)?\b"
_VERSION_TOKEN_RE = re.compile(_VERSION_PAT, re.I)
TITLE_TOKEN_RE = re.compile(rf"{_VERSION_PAT}|[a-z0-9]{{2,}}|[\u4e00-\u9fff]{{2,}}")


def _extract_version_tokens(text: str) -> set[str]:
    return {m.group(0).lstrip("vV").lower() for m in _VERSION_TOKEN_RE.finditer(text or "")}


def _norm_title_tokens(text: str) -> set[str]:
    return {t for t in TITLE_TOKEN_RE.findall((text or "").lower()) if t not in _DEDUP_STOP}


def _title_sig(text: str) -> tuple[set[str], set[str]] | None:
    toks = _norm_title_tokens(text)
    return (toks, _extract_version_tokens(text)) if len(toks) >= 3 else None


def _title_jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _is_duplicate_title(
    toks_a: set[str], vers_a: set[str], toks_b: set[str], vers_b: set[str], threshold: float
) -> bool:
    return not (vers_a and vers_b and vers_a != vers_b) and _title_jaccard(toks_a, toks_b) >= threshold


DEFAULT_COLLECTION_TIMES = ["06:30", "18:30"]
DEFAULT_SLEEP = {"enabled": True, "time": "00:30", "use_model": True, "auto_search": True, "tuning_enabled": True,
                 "domain_search": []}  # domain_search：逐领域明确授权夜间联网找新信源（会把领域名发给模型）

DEFAULT_POLICY = {
    "version": 1,
    "timezone": "Asia/Shanghai",
    "collection": {"enabled": True, "times": list(DEFAULT_COLLECTION_TIMES), "auto_recommend": True},
    "sleep": dict(DEFAULT_SLEEP),
}

_CLOCK_RE = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")


def normalize_collection_times(raw: Any) -> list[str]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= 6:
        raise WorkspaceError("采集时间段须包含 1 至 6 个 HH:MM 时刻", 422)
    cleaned: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not _CLOCK_RE.fullmatch(item):
            raise WorkspaceError("采集时间须采用 HH:MM 格式", 422)
        cleaned.append(item)
    return sorted(set(cleaned))


def paired_collection_times(clock: str) -> list[str]:
    hour, minute = map(int, clock.split(":"))
    second = f"{(hour + 12) % 24:02d}:{minute:02d}"
    return sorted({clock, second})


class DiscoverySources(Protocol):
    def run_startups(self, *, limit: int = 4) -> None: ...

    def run_due(self, *, limit: int = 4, daily_slot: str | None = None) -> dict[str, int]: ...

    def has_due_sources(self, daily_slot: str | None = None) -> bool: ...


def _latest_slot(times: list[str], zone: str, *, max_age_hours: int | None = None) -> str | None:
    if not times:
        return None
    now = utc_now()
    tz = ZoneInfo(zone)
    local = now.astimezone(tz)
    age_cap = timedelta(hours=int(runtime_config.get("schedule", "slot_max_age_hours")) if max_age_hours is None else max_age_hours)
    best: datetime | None = None
    for day_offset in (0, -1):
        day_base = local + timedelta(days=day_offset)
        for clock in times:
            if not isinstance(clock, str) or not _CLOCK_RE.fullmatch(clock):
                continue
            hour, minute = map(int, clock.split(":"))
            slot = day_base.replace(hour=hour, minute=minute, second=0, microsecond=0, fold=0)
            utc_slot = slot.astimezone(timezone.utc)
            if utc_slot <= now and (now - utc_slot) <= age_cap and (best is None or utc_slot > best):
                best = utc_slot
    return best.isoformat(timespec="microseconds") if best is not None else None


def _daily_slot(clock: str, zone: str) -> str | None:
    return _latest_slot([clock], zone)


class DiscoveryService:
    def __init__(
        self,
        workspace: WorkspaceStore,
        sources: DiscoverySources,
        models: DiscoveryModels,
        *,
        taste_provider: Callable[[], dict[str, Any]] | None = None,
        sleep_review: SleepReview | None = None,
        sleep_tuning: Any = None,
        profile_provider: Callable[[], dict[str, Any] | None] | None = None,
        on_screen_wake: Callable[[], None] | None = None,
    ):
        self.workspace = workspace
        self.sources = sources
        self.models = models
        self.taste_provider = taste_provider
        self.profile_provider = profile_provider
        self.sleep_review = sleep_review
        self.sleep_tuning = sleep_tuning
        self.excerpts = CandidateExcerpts(workspace)
        self._after_screen_hooks: list[Callable[[bool], None]] = []
        self._on_screen_wake = on_screen_wake
        self._collect_lock = threading.Lock()
        self._collect_cancel = threading.Event()
        self._collect_state: dict[str, Any] | None = None
        # 正在执行的任务 token → 取消令牌；stop_screening 据此让在途的模型调用作废。
        self._running: dict[str, CancelToken] = {}
        if hasattr(sources, "add_collect_hook"):
            sources.add_collect_hook(self._on_source_collected)

    @property
    def _collect_running(self) -> bool:
        return bool(self._collect_state and self._collect_state.get("running"))

    @staticmethod
    def _new_collect_state(total: int) -> dict[str, Any]:
        return {
            "running": True, "total": total, "completed": 0,
            "imported_count": 0, "failed_sources": 0,
            "started_at": _now(), "finished_at": None, "cancelled": False,
        }

    def set_screen_wake(self, callback: Callable[[], None] | None) -> None:
        self._on_screen_wake = callback

    def notify_screen_wake(self) -> None:
        if self._on_screen_wake is not None:
            self._on_screen_wake()

    def _on_source_collected(self, event: dict[str, Any]) -> None:
        # 手动整批采集由 _run_collect_batch 结束后统一唤醒，单源/首次试采有新条目落库时即时唤醒筛选。
        if not self._collect_running and not event.get("scheduled") and int(event.get("imported_count") or 0) > 0:
            self.notify_screen_wake()

    def add_screen_hook(self, hook: Callable[[bool], None]) -> None:
        self._after_screen_hooks.append(hook)

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT OR IGNORE INTO workspace_settings VALUES ('discovery',?,?,?)",
                (_json(DEFAULT_POLICY), _id(), _now()),
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS discovery_jobs (
                    stage TEXT PRIMARY KEY, slot_at TEXT NOT NULL, token TEXT NOT NULL,
                    started_at TEXT NOT NULL, lease_until TEXT, finished_at TEXT,
                    error TEXT, result_json TEXT NOT NULL DEFAULT '{}'
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS discovery_screenings (
                    candidate_id TEXT PRIMARY KEY REFERENCES feed_candidates(id) ON DELETE CASCADE,
                    decision TEXT NOT NULL CHECK (decision IN ('selected', 'filtered')),
                    reason TEXT NOT NULL, model_uid TEXT NOT NULL, screened_at TEXT NOT NULL
                )"""
            )
            screened_cols = {r[1] for r in db.execute("PRAGMA table_info(discovery_screenings)")}
            if "material_revision" not in screened_cols:
                db.execute("ALTER TABLE discovery_screenings ADD COLUMN material_revision INTEGER")
            if "brief_json" not in screened_cols:
                db.execute("ALTER TABLE discovery_screenings ADD COLUMN brief_json TEXT")
            if "score_json" not in screened_cols:
                db.execute("ALTER TABLE discovery_screenings ADD COLUMN score_json TEXT")
            if "cluster_key" not in screened_cols:
                db.execute("ALTER TABLE discovery_screenings ADD COLUMN cluster_key TEXT")
            if "profile_revision_id" not in screened_cols:
                db.execute("ALTER TABLE discovery_screenings ADD COLUMN profile_revision_id TEXT")
            if "policy_revision_id" not in screened_cols:
                db.execute("ALTER TABLE discovery_screenings ADD COLUMN policy_revision_id TEXT")
            if "taste_revision" not in screened_cols:
                db.execute("ALTER TABLE discovery_screenings ADD COLUMN taste_revision INTEGER")
            db.execute("CREATE INDEX IF NOT EXISTS feed_candidates_seen ON feed_candidates(seen_at,id)")
            job_cols = {r[1] for r in db.execute("PRAGMA table_info(discovery_jobs)")}
            for name, declaration in (("attempts", "INTEGER NOT NULL DEFAULT 0"), ("next_attempt_at", "TEXT")):
                if name not in job_cols:
                    db.execute(f"ALTER TABLE discovery_jobs ADD COLUMN {name} {declaration}")
            # 仅回收已过期任务，保留其他实例仍在续期的租约。
            self._release_orphan_leases(db, _now())
        self.excerpts.open()
        if self.sleep_review is not None:
            self.sleep_review.open()
        if self.sleep_tuning is not None:
            self.sleep_tuning.open()

    @staticmethod
    def _release_orphan_leases(db: Any, now: str) -> int:
        """回收已过期的未结束任务。"""
        released = 0
        for row in db.execute(
            "SELECT stage,token FROM discovery_jobs WHERE finished_at IS NULL AND lease_until<=?", (now,),
        ).fetchall():
            cur = db.execute(
                """UPDATE discovery_jobs SET lease_until=NULL,finished_at=?,error='interrupted',
                   next_attempt_at=CASE WHEN json_type(result_json,'$.continuation')='object' THEN ? END,
                   result_json=json_set(result_json,'$.auto_resume',
                       json(CASE WHEN json_type(result_json,'$.continuation')='object' THEN 'true' ELSE 'false' END))
                   WHERE stage=? AND token=? AND finished_at IS NULL""",
                (now, now, row["stage"], row["token"]),
            )
            released += cur.rowcount
        if released:
            runlog.log("BOOT", "discovery", "lease_recovered", jobs=released)
        return released

    @staticmethod
    def _read(db: Any) -> dict[str, Any]:
        row = db.execute(
            "SELECT value,revision_id,updated_at FROM workspace_settings WHERE key='discovery'"
        ).fetchone()
        value = json.loads(row["value"])
        if value.get("version") != 1:
            raise WorkspaceError("发现配置版本超出当前支持范围", 409)
        raw_col = value.get("collection") if isinstance(value.get("collection"), dict) else {}
        times = raw_col.get("times")
        if not isinstance(times, list) or not times:
            # 老库只有单字段 time（或为空）时按方案统一迁移到 06:30 / 18:30 双档，开关沿用库中值。
            times = list(DEFAULT_COLLECTION_TIMES)
        col = stage_limits("collection", {
            "enabled": bool(raw_col.get("enabled", True)),
            "times": times,
            "auto_recommend": bool(raw_col.get("auto_recommend", True)),
        })
        value = {
            "version": 1,
            "timezone": value.get("timezone") or "Asia/Shanghai",
            "collection": col,
            "screening": stage_limits("screening"),
            "sleep": {
                **DEFAULT_SLEEP,
                **{k: v for k, v in (value.get("sleep") or {}).items() if k in DEFAULT_SLEEP},
            },
        }
        return {"value": value, "revision_id": row["revision_id"], "updated_at": row["updated_at"]}

    def _policy(self) -> dict[str, Any]:
        with self.workspace.connection() as db:
            return self._read(db)

    def collection_schedule(self) -> dict[str, Any]:
        policy = self._policy()["value"]
        times = list(policy["collection"].get("times") or DEFAULT_COLLECTION_TIMES)
        return {"timezone": policy["timezone"], "times": times, "time": times[0] if times else ""}

    @staticmethod
    def _job_status(row: Any, now: str) -> dict[str, Any]:
        running = bool(row["lease_until"] and row["lease_until"] > now)
        result = json.loads(row["result_json"])
        if row["stage"] == "screening" and not running and (
            not row["finished_at"] or row["error"] in ("interrupted", "cancelled")
        ):
            result["interrupted"] = True
        if row["error"] == "cancelled":
            result["cancelled"] = True
        return {
            "started_at": row["started_at"], "finished_at": row["finished_at"],
            "error": row["error"], "retry_at": row["next_attempt_at"], "attempts": row["attempts"],
            "running": running, "result": result,
        }

    def screening_status(self) -> dict[str, Any]:
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            config = self._read(db)["value"]
            row = db.execute("SELECT * FROM discovery_jobs WHERE stage='screening'").fetchone()
        col = config["collection"]
        model_uid, pool_route = self._screening_route("")
        with self._collect_lock:
            collection = dict(self._collect_state) if self._collect_state else None
        return {
            "screening": self._job_status(row, _now()) if row else None,
            "collection": collection,
            "timezone": config["timezone"],
            "automatic_enabled": bool(col["enabled"] and col["times"]),
            "model_ready": bool(model_uid or pool_route),
        }

    @staticmethod
    def _registered_source_urls(db: Any) -> set[str]:
        return {row[0] for row in db.execute("SELECT url FROM feed_sources")}

    def overview(self) -> dict[str, Any]:
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            config = self._read(db)
            job_time = _now()
            jobs = {row["stage"]: self._job_status(row, job_time) for row in db.execute("SELECT * FROM discovery_jobs")}
            recommendation = jobs.get("recommend")
            if recommendation:
                registered_urls = self._registered_source_urls(db)
                result = recommendation["result"]
                result["sources"] = [
                    source for source in result.get("sources", [])
                    if source.get("url") not in registered_urls and source_decision_allows(
                        db, source["url"], source.get("basis_keys") or [],
                    ) and self._proposal_current(db, source)
                ]
            zone = config["value"]["timezone"]
            now = utc_now()
            start, end = collection_bounds(zone, date_range="today", now=now)
            today_sources = db.execute(
                """SELECT COUNT(*) AS enabled_sources,
                    COUNT(CASE WHEN last_run_at>=:start AND last_run_at<:end AND last_error IS NULL THEN 1 END) AS successful_sources,
                    COUNT(CASE WHEN last_run_at>=:start AND last_run_at<:end AND last_error IS NOT NULL THEN 1 END) AS failed_sources,
                    COUNT(CASE WHEN lease_until>:now THEN 1 END) AS running_sources,
                    MAX(CASE WHEN last_run_at>=:start AND last_run_at<:end THEN last_run_at END) AS latest_run_at
                    FROM feed_sources WHERE status='active'""",
                {"start": start, "end": end, "now": now.isoformat(timespec="microseconds")},
            ).fetchone()
            today_candidates = db.execute(
                f"""SELECT COUNT(*) AS new_candidates,
                    COUNT(CASE WHEN COALESCE(f.decision,'pending')<>'filtered'
                      AND (c.excerpt='' OR NOT {BRIEF_READY_SQL}) THEN 1 END) AS pending_candidates
                    FROM feed_candidates c LEFT JOIN discovery_screenings f
                      ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                    WHERE c.seen_at>=:start AND c.seen_at<:end""",
                {"start": start, "end": end},
            ).fetchone()
            collection_today = {
                "day": now.astimezone(ZoneInfo(zone)).date().isoformat(), "timezone": zone,
                **dict(today_sources), **dict(today_candidates),
            }
            last = db.execute(
                """SELECT title,last_run_at,last_error FROM feed_sources
                   WHERE last_run_at IS NOT NULL ORDER BY last_run_at DESC,id LIMIT 1"""
            ).fetchone()
            sleep = self.sleep_review.overview(db) if self.sleep_review is not None else None
            source_suggestions = self.pending_recommendations(db)
            source_decisions = [dict(r) for r in db.execute("""SELECT url,state,changed_at FROM discovery_source_decisions
                   WHERE state IN ('dismissed','revoked') ORDER BY changed_at DESC LIMIT 20""")]
        return {**config, "jobs": jobs, "last_collection": dict(last) if last else None,
                "collection_today": collection_today, "sleep_run": sleep, "source_decisions": source_decisions, "source_suggestions": source_suggestions}

    def configure(self, body: dict[str, Any]) -> dict[str, Any]:
        zone = body.get("timezone")
        if not isinstance(zone, str) or not 1 <= len(zone) <= 80:
            raise WorkspaceError("请输入有效的时区，如 Asia/Shanghai", 422)
        try:
            ZoneInfo(zone)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise WorkspaceError("时区无效，请使用 IANA 时区名称，如 Asia/Shanghai", 422) from exc

        value: dict[str, Any] = {"version": 1, "timezone": zone}
        with self.workspace.connection(write=True) as db:
            old = self._read(db)
            if old["revision_id"] != body.get("revision_id"):
                raise WorkspaceError("发现设置已更新，请重新加载后保存", 409)
            raw_col = body.get("collection")
            if not isinstance(raw_col, dict) or type(raw_col.get("enabled")) is not bool:
                raise WorkspaceError("自动更新开关无效", 422)
            raw_times = raw_col.get("times") if "times" in raw_col else old["value"]["collection"]["times"]
            times = normalize_collection_times(raw_times)
            auto_rec = raw_col.get("auto_recommend", old["value"]["collection"].get("auto_recommend", True))
            if type(auto_rec) is not bool:
                raise WorkspaceError("自动推荐新来源开关无效", 422)
            value["collection"] = {"enabled": raw_col["enabled"], "times": times, "auto_recommend": auto_rec}

            sleep = body.get("sleep", old["value"]["sleep"])
            if not isinstance(sleep, dict) or type(sleep.get("enabled")) is not bool:
                raise WorkspaceError("睡梦开关无效", 422)
            clock = sleep.get("time")
            if not isinstance(clock, str) or not _CLOCK_RE.fullmatch(clock):
                raise WorkspaceError("睡梦时间须采用 HH:MM 格式", 422)
            value["sleep"] = {"enabled": sleep["enabled"], "time": clock, "use_model": True}
            for field in ("auto_search", "tuning_enabled"):
                flag = sleep.get(field, old["value"]["sleep"].get(field, True))
                if type(flag) is not bool:
                    raise WorkspaceError("睡梦授权开关无效", 422)
                value["sleep"][field] = flag
            granted = sleep.get("domain_search", old["value"]["sleep"].get("domain_search") or [])
            if not isinstance(granted, list):
                raise WorkspaceError("睡梦寻源授权领域无效", 422)
            value["sleep"]["domain_search"] = sorted({d.strip() for d in granted if isinstance(d, str) and d.strip()})
            old_persisted = {
                "version": 1,
                "timezone": old["value"]["timezone"],
                "collection": {k: old["value"]["collection"][k] for k in ("enabled", "times", "auto_recommend")},
                "sleep": old["value"]["sleep"],
            }
            if value != old_persisted:
                db.execute(
                    """UPDATE workspace_settings SET value=?,revision_id=?,updated_at=?
                       WHERE key='discovery'""",
                    (_json(value), _id(), _now()),
                )
        return self.overview()

    def collect_due(self) -> None:
        """先处理已授权的首次试采，再在每日定时窗口内采集已启用来源。"""
        policy = self._policy()["value"]
        stage = policy["collection"]
        self.sources.run_startups(limit=stage["round_limit"])
        if not stage["enabled"] or not stage["times"]:
            return
        slot = _latest_slot(stage["times"], policy["timezone"])
        if not slot:
            return
        self.sources.run_due(limit=stage["round_limit"], daily_slot=slot)

    def sleep_day(self) -> str:
        """当前工作区睡梦档位对应的本地日期（用于巩固与调优统一预算桶与运行身份）。"""
        policy = self._policy()["value"]
        stage, zone = policy["sleep"], policy["timezone"]
        slot = _daily_slot(stage["time"], zone)
        if slot:
            return datetime.fromisoformat(slot).astimezone(ZoneInfo(zone)).date().isoformat()
        return datetime.now(ZoneInfo(zone)).date().isoformat()

    def sleep_due(self) -> None:
        policy = self._policy()["value"]
        stage, zone = policy["sleep"], policy["timezone"]
        if self.sleep_review is None or not stage["enabled"]:
            return
        slot = _daily_slot(stage["time"], zone)
        if slot:
            day = datetime.fromisoformat(slot).astimezone(ZoneInfo(zone)).date()
            day_str = day.isoformat()
            start, end = collection_bounds(zone, day=(day - timedelta(days=1)).isoformat())
            try:
                self.sleep_review.run(day=day_str, start=start, cutoff=end,
                                      use_model=stage["use_model"], auto_search=stage["auto_search"])
                if stage["auto_search"]:
                    self.sleep_review.collect_due(day_str)
            except Exception:
                LOGGER.exception("睡梦巩固执行失败（已隔离，不影响下游睡梦调优与 AI 寻源）")
            if self.sleep_tuning is not None and stage.get("tuning_enabled", True):
                try:
                    self.sleep_tuning.run_if_due(use_model=stage["use_model"], day=day_str)
                except Exception:
                    LOGGER.exception("睡梦调优下游执行失败（已隔离，不影响睡梦巩固）")
            active = (self.profile_provider() if self.profile_provider else None) or {}
            if active.get("profile"):
                try:
                    self.recommend_due(active["profile"])
                except Exception:
                    LOGGER.exception("睡梦后 AI 寻源推荐失败（已隔离）")

    def _run_collect_batch(
        self,
        ids: list[str],
        concurrency: int,
        *,
        cancel_event: threading.Event | None = None,
        trigger_screen: bool = False,
    ) -> dict[str, Any]:
        runlog.log("COLLECT", "manual", "started", sources=len(ids))
        t0 = time.monotonic()
        with self._collect_lock:
            if not self._collect_running:
                self._collect_state = self._new_collect_state(len(ids))
        results: list[dict[str, Any]] = []

        def _collect_one(source_id: str) -> dict[str, Any] | None:
            for retry in range(6):
                if cancel_event and cancel_event.is_set():
                    return None
                try:
                    outcome = self.sources.collect(source_id)
                    view = outcome.get("source") or {}
                    return {
                        "id": source_id, "title": view.get("title", ""),
                        "imported_count": outcome.get("imported_count", 0),
                        "supplemented_count": outcome.get("supplemented_count", 0),
                        "error": view.get("last_error") or "",
                    }
                except WorkspaceError as exc:
                    if exc.status == 409 and "并发上限" in str(exc) and retry < 5:
                        if cancel_event:
                            if cancel_event.wait(0.5):
                                return None
                        else:
                            time.sleep(0.5)
                        continue
                    return {"id": source_id, "title": "", "imported_count": 0,
                            "supplemented_count": 0, "error": str(exc)[:200]}
            return {"id": source_id, "title": "", "imported_count": 0, "supplemented_count": 0, "error": "采集并发繁忙"}

        cancelled = False
        new_total = 0
        failed = 0
        screen_started = False
        try:
            if ids:
                workers = max(1, min(concurrency, len(ids)))
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futures = [pool.submit(_collect_one, sid) for sid in ids]
                    for fut in as_completed(futures):
                        item = fut.result()
                        if item is None:
                            continue
                        results.append(item)
                        inc_new = int(item["imported_count"] or 0)
                        inc_fail = int(bool(item["error"]))
                        new_total += inc_new
                        failed += inc_fail
                        with self._collect_lock:
                            if self._collect_state:
                                self._collect_state["completed"] += 1
                                self._collect_state["imported_count"] += inc_new
                                self._collect_state["failed_sources"] += inc_fail
            cancelled = bool(cancel_event and cancel_event.is_set())
            if not cancelled:
                if trigger_screen:
                    self.process_now(request_model=True, background=True)
                    screen_started = True
                elif new_total > 0:
                    self.notify_screen_wake()
        finally:
            with self._collect_lock:
                # 二次确认取消标志，防止在无锁触发 process_now 窗口内点停止导致漏回滚。
                cancelled = cancelled or bool(cancel_event and cancel_event.is_set())
                if self._collect_state:
                    self._collect_state["running"] = False
                    self._collect_state["finished_at"] = _now()
                    self._collect_state["cancelled"] = cancelled
            if screen_started and cancelled:
                self.stop_screening()
        runlog.log("COLLECT", "manual", "cancelled" if cancelled else "ok",
                   sources=len(results), new=new_total, failed=failed, dur=f"{time.monotonic() - t0:.1f}s")
        return {"started": True, "running": False, "cancelled": cancelled, "sources": len(results),
                "imported_count": new_total, "failed_sources": failed, "results": results}

    def collect_now(self, *, background: bool = True, screen: bool = False) -> dict[str, Any]:
        """手动立即采集：默认后台异步并发推进至多 manual_round_limit 个启用信源，可选采完立即衔接 AI 萃取。"""
        policy = self._policy()["value"]
        stage = policy["collection"]
        limit = max(1, int(stage["manual_round_limit"]))  # 上限由 runtime_config SCHEMA 校验，此处不再另设硬顶
        concurrency = max(1, int(stage["concurrency"]))
        run_screen_only = False
        with self._collect_lock:
            if self._collect_running:
                return {
                    "started": False, "running": True,
                    "sources": (self._collect_state or {}).get("total", 0),
                    "phase": "collecting", "reason": "already_running",
                    "collection": dict(self._collect_state or {}),
                }
            with self.workspace.connection() as db:
                if screen and db.execute(
                    "SELECT 1 FROM discovery_jobs WHERE stage='screening' AND lease_until>? AND finished_at IS NULL",
                    (_now(),),
                ).fetchone():
                    return {"started": False, "running": True, "sources": 0, "phase": "screening", "reason": "already_running"}
                ids = [
                    r[0] for r in db.execute(
                        """SELECT id FROM feed_sources WHERE status='active'
                           ORDER BY next_run_at,id LIMIT ?""", (limit,)
                    ).fetchall()
                ]
            if screen and not ids:
                run_screen_only = True
            else:
                cancel = threading.Event()
                self._collect_cancel = cancel
                self._collect_state = self._new_collect_state(len(ids))
                col_snapshot = dict(self._collect_state)
        if run_screen_only:
            res = self.process_now(request_model=True, background=background)
            return {**res, "sources": 0, "phase": "screening"}
        if not background:
            return self._run_collect_batch(ids, concurrency, cancel_event=cancel, trigger_screen=screen)

        threading.Thread(
            target=self._run_collect_batch,
            args=(ids, concurrency),
            kwargs={"cancel_event": cancel, "trigger_screen": screen},
            name="mica-collect-now",
            daemon=True,
        ).start()
        return {"started": True, "running": True, "sources": len(ids), "phase": "collecting", "collection": col_snapshot}

    def _source_signals(self) -> dict[str, Any] | None:
        if not self.taste_provider:
            return None
        ctx = self.taste_provider()
        signals = ctx.get("source_signals") if isinstance(ctx, dict) else None
        return signals if isinstance(signals, dict) else None

    def _recommendation_hooks(
        self, domains: list[str], existing: set[str], profile: dict[str, Any]
    ) -> tuple[Any, list[dict[str, Any]]]:
        adapters = self.sources.get_adapters() if getattr(self.sources, "custom_adapter", None) is None else None
        probe_fn = (
            (lambda cands: probe_candidates_batch(cands, adapters=adapters, profile=profile))
            if adapters is not None
            else None
        )
        with self.workspace.connection() as db:
            feedback_sources = discover_sources_from_feedback(
                db, domains, existing, adapters=adapters,
            )
        return probe_fn, feedback_sources

    def recommend(self, profile: dict[str, Any]) -> dict[str, Any]:
        policy = self._policy()["value"]
        with self.workspace.connection() as db:
            existing = self._registered_source_urls(db)
        domains = [str(d) for d in (profile.get("domains") or []) if str(d).strip()]
        probe_fn, feedback_sources = self._recommendation_hooks(domains, existing, profile)
        result = recommend_sources_for_profile(
            self.models, profile, existing_urls=existing,
            model_uid="", review_focus=self._review_focus(policy),
            source_signals=self._source_signals(),
            probe_fn=probe_fn,
            feedback_sources=feedback_sources,
        )

        return self._store_recommendations(result)

    @staticmethod
    def _proposal_current(db: Any, source: dict[str, Any]) -> bool:
        refs = source.get("learning_refs") or []
        ids = {ref.get("id") or ref.get("feedback_id") for ref in refs} - {None}
        ids.update(source.get("feedback_ids") or [])
        if ids and UsageStore.valid_public_feedback_ids(db, ids) != ids:
            return False
        return approved_recommendation_scope(db, source)

    @classmethod
    def pending_recommendations(cls, db: Any) -> list[dict[str, Any]]:
        return [
            source for row in db.execute("""SELECT d.proposal_json FROM discovery_source_decisions d
                WHERE d.state='proposed' AND d.proposal_json IS NOT NULL
                  AND NOT EXISTS(SELECT 1 FROM feed_sources s WHERE s.url=d.url)
                ORDER BY d.changed_at DESC,d.url LIMIT 40""")
            if cls._proposal_current(db, source := json.loads(row[0]))
        ]

    def _store_recommendations(self, result: dict[str, Any], *, gap_ids: dict[str, Any] | None = None,
                               lease: str | None = None) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            self._authorize_recommendations(db, (gap_ids or {}).values())
            if lease and not db.execute("SELECT 1 FROM discovery_jobs WHERE stage='recommend' AND token=? AND lease_until>?",
                                        (lease, _now())).fetchone():
                raise WorkspaceError("寻源任务租约已失效", 409)
            accepted = []
            for source in result.get("sources", []):
                url = public_url(source["url"])
                basis = source.get("basis_keys") or []
                if db.execute("SELECT 1 FROM feed_sources WHERE url=?", (url,)).fetchone():
                    continue
                if not self._proposal_current(db, source):
                    if gap_ids:
                        raise WorkspaceError("寻源依据或授权已变化，缺口保留待重试", 409)
                    continue
                if not source_decision_allows(db, url, basis):
                    continue
                set_source_decision(db, url, "proposed", evidence=basis)
                db.execute("UPDATE discovery_source_decisions SET proposal_json=? WHERE url=?", (_json(source), url))
                accepted.append({**source, "url": url})
            db.executemany("INSERT OR IGNORE INTO discovery_source_gap_runs VALUES(?,?)",
                           [(gap_id, _now()) for gap_id in gap_ids or []])
        return {**result, "sources": accepted, "accepted_count": len(accepted)}

    @classmethod
    def _authorize_recommendations(cls, db: Any, gaps: Any) -> None:
        gaps = tuple(gaps)
        if not gaps:
            return
        policy = cls._read(db)["value"]
        if (not policy["sleep"]["enabled"] or not policy["collection"].get("auto_recommend", True)
                or any(not cls._proposal_current(db, gap) for gap in gaps)):
            raise WorkspaceError("寻源依据或授权已变化，缺口保留待重试", 403)

    def dismiss_recommendations(self, keep_urls: list[str] | None = None, *, dismiss_urls: list[str] | None = None,
                                restore_url: str = "") -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            if restore_url:
                url = public_url(restore_url)
                changed = db.execute("""UPDATE discovery_source_decisions SET state='restored',changed_at=?
                    WHERE url=? AND state IN ('dismissed','revoked')""", (_now(), url)).rowcount
                row = db.execute("SELECT proposal_json FROM discovery_source_decisions WHERE url=?", (url,)).fetchone()
                source = json.loads(row[0]) if row and row[0] else find_catalog_source_by_url(db, url)
                if changed and source and (source.get("origin") == "builtin_catalog" or self._proposal_current(db, source)) and not db.execute(
                    "SELECT 1 FROM feed_sources WHERE url=?", (url,),
                ).fetchone():
                    set_source_decision(db, url, "proposed")
                    return {"restored": True, "source": source}
                return {"restored": bool(changed), "source": None}
            urls = [public_url(url) for url in dismiss_urls] if dismiss_urls is not None else None
            if urls is None:
                row = db.execute("SELECT result_json FROM discovery_jobs WHERE stage='recommend'").fetchone()
                sources = json.loads(row[0]).get("sources", []) if row else []
                keep = set(keep_urls or [])
                urls = [source["url"] for source in sources if source["url"] not in keep]
            dismissed = 0
            for url in set(urls):
                if db.execute("""UPDATE discovery_source_decisions SET state='dismissed',changed_at=?
                               WHERE url=? AND state IN ('proposed','restored')""", (_now(), url)).rowcount:
                    dismissed += 1
            return {"dismissed": dismissed}

    def _review_focus(self, policy: dict[str, Any]) -> list[dict[str, Any]]:
        if self.sleep_review is None or not policy["sleep"]["enabled"]:
            return []
        today = utc_now().astimezone(ZoneInfo(policy["timezone"])).date().isoformat()
        return self.sleep_review.source_focus(today)

    def recommend_due(self, profile: dict[str, Any]) -> None:
        config = self._policy()
        col = config["value"]["collection"]
        sleep = config["value"]["sleep"]
        if not sleep["enabled"] or not col.get("auto_recommend", True):
            return
        slot = _daily_slot(sleep["time"], config["value"]["timezone"])
        if slot:
            active = (self.profile_provider() if self.profile_provider else None) or {}
            def recommend(token: str, started_at: str) -> dict[str, Any]:
                current_profile = active.get("profile", profile)
                with self.workspace.connection() as db:
                    existing = self._registered_source_urls(db)
                domains = [str(d) for d in (current_profile.get("domains") or []) if str(d).strip()]
                focus = self._review_focus(config["value"])
                fresh = {}
                with self.workspace.connection() as db:
                    for gap in (item for item in focus if item.get("suggestion")):
                        ident = version_of(gap_scope(gap), gap["query_version"],
                                           sorted(s["article_key"] for s in gap.get("samples", []) if s.get("article_key")))
                        if not db.execute("SELECT 1 FROM discovery_source_gap_runs WHERE gap_id=?", (ident,)).fetchone():
                            fresh[ident] = gap
                probe_fn, feedback_sources = self._recommendation_hooks(domains, existing, current_profile)
                if fresh:
                    affected_domains = {gap["domain"] for gap in fresh.values()}
                    gap_directions = {gap["direction_id"] for gap in fresh.values()}
                    restricted = {
                        "domains": [d for d in domains if d in affected_domains],
                        "languages": current_profile.get("languages", ["zh"]),
                        "depth": current_profile.get("depth", "practical"),
                        "discovery_directions": [d for d in current_profile.get("discovery_directions", [])
                                                 if d["id"] in gap_directions],
                    }
                    result = recommend_sources_for_profile(
                        self.models, restricted, existing_urls=existing, model_uid="",
                        review_focus=list(fresh.values()), source_signals=self._source_signals(),
                        probe_fn=probe_fn, feedback_sources=feedback_sources,
                        before_send=lambda db: self._authorize_recommendations(db, fresh.values()),
                    )
                    if result.get("dropped_unverified_count") or (result.get("raw_count") and not result.get("verified_count")):
                        raise WorkspaceError("推荐来源未通过验证，缺口保留待重试", 502)
                else:
                    result = {"sources": feedback_sources, "model_uid": "", "raw_count": 0, "verified_count": len(feedback_sources)}
                with self.workspace.connection() as db:
                    if self.profile_provider:
                        current = db.execute("SELECT revision_id FROM profile_active WHERE id=1").fetchone()
                        if (current[0] if current else None) != active.get("revision_id"):
                            raise WorkspaceError("人物画像已变更，等待新方向诊断后再推荐", 409)
                    outstanding = self.pending_recommendations(db)
                by_url = {source["url"]: source for source in [*outstanding, *result.get("sources", [])]}
                result["sources"] = list(by_url.values())
                return self._store_recommendations(
                    {**result, "generated_at": started_at, "profile_revision_id": active.get("revision_id")},
                    gap_ids=fresh, lease=token,
                )

            self._run("recommend", slot, config["revision_id"], recommend)

    def _pending_watermark(self, db: Any, profile_revision: str | None, excerpt_attempts: int) -> tuple[str | None, int]:
        """待筛候选唯一事实源水位线：(最大 seen_at, 已有短摘待筛数)。排除暂停源与补摘耗尽条目。"""
        row = db.execute(
            f"""SELECT MAX(c.seen_at),
                       COUNT(CASE WHEN c.excerpt<>'' THEN 1 END)
                FROM feed_candidates c
                JOIN feed_sources s ON s.id=c.source_id
                LEFT JOIN discovery_excerpt_attempts a ON a.candidate_id=c.id
                LEFT JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                WHERE s.status<>'paused'
                  AND (c.excerpt<>'' OR COALESCE(a.attempts,0)<:attempts)
                  AND {SCREENING_PENDING_SQL}
                  {candidate_visibility_sql(db)}""",
            {"profile_revision": profile_revision, "attempts": excerpt_attempts, "cutoff": _now()},
        ).fetchone()
        return (row[0], int(row[1] or 0)) if row and row[0] else (None, 0)

    def screen_due(self) -> None:
        """采集→筛选两段异步接力入口：按 pending_watermark 触发，定时档位内未满一批且仍在采时先攒批。"""
        config = self._policy()
        stage = config["value"]["screening"]
        col = config["value"]["collection"]
        with self.workspace.connection() as db:
            saved = db.execute("""SELECT token,slot_at,next_attempt_at,json_extract(result_json,'$.continuation') AS plan
                FROM discovery_jobs WHERE stage='screening' AND next_attempt_at IS NOT NULL
                  AND json_type(result_json,'$.continuation')='object'""").fetchone()
        if saved:
            if saved["next_attempt_at"] <= _now():
                plan = json.loads(saved["plan"])
                self._run("screening", saved["slot_at"], config["revision_id"],
                          lambda token, started: self._process(stage, token, started,
                              request_model=plan["request_model"], candidate_cutoff=plan["cutoff"]),
                          manual=True, continuation=plan, resume_token=saved["token"])
            return
        active = (self.profile_provider() if self.profile_provider else None) or {}
        with self.workspace.connection() as db:
            watermark, ready_count = self._pending_watermark(db, active.get("revision_id"), stage["excerpt_attempts"])
        if not watermark:
            return
        if col["enabled"] and col["times"] and ready_count < stage["round_limit"]:
            daily_slot = _latest_slot(col["times"], config["value"]["timezone"])
            if daily_slot and self.sources.has_due_sources(daily_slot):
                return
        self._run(
            "screening", watermark, config["revision_id"],
            lambda token, started_at: self._process(stage, token, started_at),
        )

    def process_now(self, *, request_model: bool = False, background: bool = False) -> dict[str, Any]:
        config = self._policy()
        stage = config["value"]["screening"]
        cutoff = _now()
        # 手动执行与自动处理使用相同 stage/token；不修改用户开关。
        result = self._run(
            "screening", cutoff, config["revision_id"],
            lambda token, started: self._process(stage, token, started, request_model=request_model, candidate_cutoff=cutoff),
            manual=True,
            background=background,
            continuation={"cutoff": cutoff, "request_model": request_model},
        )
        if not result["started"]:
            runlog.log("SCREEN", "job", "skipped", reason=result.get("reason", "already_running"))
        return result

    def stop_screening(self) -> dict[str, Any]:
        """用户主动停止本轮 AI 萃取（手动发起或定时发起的都算）。

        直接撤销租约并把任务行标记为 cancelled：状态接口立刻显示「已停止」，可以马上「继续萃取」。
        正在跑的那一轮在下一次续租或写结果时发现租约没了就会退出，之后的所有写入都带租约条件，不会落库。
        """
        now = _now()
        job_token = ""
        stopped = False
        with self.workspace.connection(write=True) as db:
            row = db.execute(
                """SELECT token FROM discovery_jobs WHERE stage='screening' AND
                   ((lease_until>? AND finished_at IS NULL) OR
                    (next_attempt_at IS NOT NULL AND json_extract(result_json,'$.auto_resume')=1))""",
                (now,),
            ).fetchone()
            if row is not None:
                job_token = row["token"]
                db.execute(
                    """UPDATE discovery_jobs SET lease_until=NULL,finished_at=?,error='cancelled',
                       next_attempt_at=NULL,attempts=0,
                       result_json=json_set(result_json,'$.interrupted',json('true'),
                           '$.cancelled',json('true'),'$.has_more',json('true'),'$.auto_resume',json('false'))
                       WHERE stage='screening' AND token=?""",
                    (now, job_token),
                )
                stopped = True
        running = self._running.get(job_token)
        if running is not None:
            running.cancel()
        with self._collect_lock:
            if self._collect_running:
                self._collect_cancel.set()
                if self._collect_state:
                    self._collect_state["cancelled"] = True
                stopped = True
        runlog.log("SCREEN", "manual", "stopped" if stopped else "stop_idle", job=job_token[:8] or None)
        return {**self.screening_status(), "stopped": stopped}

    def _run(
        self, stage: str, slot: str, revision: str, work: Callable[[str, str], dict[str, Any]],
        *, manual: bool = False, background: bool = False,
        continuation: dict[str, Any] | None = None, resume_token: str | None = None,
    ) -> dict[str, Any]:
        token, started = _id(), _now()
        lease = (datetime.fromisoformat(started) + JOB_LEASE).isoformat(timespec="microseconds")
        with self.workspace.connection(write=True) as db:
            config = self._read(db)
            limits = config["value"]["screening" if stage == "screening" else "collection"]
            if config["revision_id"] != revision:
                return {"started": False, "running": False, "reason": "configuration_changed", "processed": 0}
            old = db.execute("SELECT * FROM discovery_jobs WHERE stage=?", (stage,)).fetchone()
            if old and old["lease_until"] and old["lease_until"] > started:
                return {"started": False, "running": True, "retry_at": old["lease_until"], "processed": 0}
            if resume_token and (not old or old["token"] != resume_token
                                 or not old["next_attempt_at"] or old["next_attempt_at"] > started):
                return {"started": False, "running": False, "processed": 0}
            scope = {}
            if stage == "screening":
                m_uid, pool_route = self._screening_route("")
                scope = {"processor_version": BRIEF_VERSION, "output_language": read_output_language(db)["language"],
                         "discovery_revision": revision, "model_ready": bool(m_uid or pool_route)}
                if old and not resume_token:
                    previous = json.loads(old["result_json"])
                    if any(previous.get(key) != value for key, value in scope.items()):
                        old = None
            same_day = bool(old and old["started_at"][:10] == started[:10])
            attempts = old["attempts"] if same_day and (not manual or resume_token) else 0
            deferred = bool(
                not manual
                and old
                and old["next_attempt_at"]
                and old["next_attempt_at"] > started
            )
            # 手动发起的任务留下的续跑/重试计划，只允许再次手动点击接续；定时调度不得自动接走。
            manual_owned = bool(old and json.loads(old["result_json"]).get("manual"))
            if not manual and old and manual_owned and (old["next_attempt_at"] or attempts):
                return {"started": False, "running": False, "reason": "manual_owned", "processed": 0}
            if not manual and old and (attempts >= limits["job_attempts"] or deferred):
                return {"started": False, "running": False, "retry_at": old["next_attempt_at"], "reason": "retry_limit" if attempts >= limits["job_attempts"] else "backoff", "processed": 0}
            if old and not manual and old["slot_at"] >= slot and old["finished_at"] and not old["next_attempt_at"]:
                return {"started": False, "running": False, "processed": 0}
            scope["manual"] = manual
            if continuation:
                scope["continuation"] = continuation
            db.execute("""INSERT INTO discovery_jobs(stage,slot_at,token,started_at,lease_until,attempts,result_json)
                VALUES(?,?,?,?,?,?,?) ON CONFLICT(stage) DO UPDATE SET slot_at=excluded.slot_at,
                token=excluded.token,started_at=excluded.started_at,lease_until=excluded.lease_until,
                attempts=excluded.attempts,finished_at=NULL,error=NULL,next_attempt_at=NULL,result_json=excluded.result_json""",
                (stage, slot, token, started, lease, attempts + 1, _json(scope)))
        if stage == "screening":
            runlog.log("SCREEN", "job", "started", job=token[:8], trigger="manual" if manual else "scheduled")
        if background:
            cancel_token = CancelToken()
            req_tok = current_token()
            if req_tok is not None and req_tok.cancelled:
                cancel_token.cancel()
        else:
            # 手动同步发起时沿用这次请求的取消令牌：前端「停止」同时撤租约和取消请求，两条路都通向同一令牌。
            cancel_token = current_token() or CancelToken()
        self._running[token] = cancel_token

        def _execute() -> dict[str, Any]:
            result, error = {}, None
            cancelled = False
            try:
                with bind_token(cancel_token):
                    # 停止指令可能比任务行先到（刚点开始就点停止）：落库后再确认一次。
                    check_cancelled()
                    result = work(token, started)
                error = result.get("error")
            except OperationCancelled:
                # 用户主动停止：任务行通常已由 stop_screening 标记好，这里只负责收尾。
                cancelled = True
                result = {"interrupted": True, "cancelled": True, "has_more": True}
            except BudgetExhausted:
                result = {"budget_exhausted": True, "has_more": True}
            except WorkspaceError as exc:
                error = "模型请求失败，请检查模型连接与额度" if str(exc).startswith("模型请求失败") else str(exc)[:400]
            except Exception:
                LOGGER.exception("发现任务 %s 失败", stage)
                error = "发现任务执行失败，请检查模型连接或本机服务日志"
            finally:
                self._running.pop(token, None)
            finished = _now()
            retry = None
            # 被停止的任务不安排自动续跑：剩下的线索等用户手动「继续萃取」。
            if cancelled:
                error = "cancelled"
            if not cancelled and (
                (error and attempts + 1 < limits["job_attempts"]) or (not error and result.get("has_more"))
            ):
                delay = backoff_minutes(limits, "job", attempts) if error else limits["continuation_minutes"]
                retry = (datetime.fromisoformat(finished) + timedelta(minutes=delay)).isoformat(timespec="microseconds")
                if not error and result.get("next_material_retry_at"):
                    retry = max(retry, result["next_material_retry_at"])
                if stage == "screening" and result.get("budget_exhausted"):
                    retry = max(retry, (datetime.fromisoformat(finished).replace(hour=0, minute=0, second=0, microsecond=0)
                                        + timedelta(days=1)).isoformat(timespec="microseconds"))
            if stage == "screening":
                result["auto_resume"] = bool(retry and (continuation or not manual))
                result["retry_limit_reached"] = bool(error and not cancelled and not retry)
            result = {"processed": 0, "generated": 0, "filtered": 0, "missing_excerpt": 0,
                      "supplemented": 0, "failed": int(error is not None and not cancelled), **scope, **result,
                      "started": True, "running": False, "error": error, "retry_at": retry, "attempts": attempts + 1}
            with self.workspace.connection(write=True) as db:
                if stage == "screening":
                    checkpoint = db.execute(
                        "SELECT result_json,lease_until FROM discovery_jobs WHERE stage=? AND token=? AND finished_at IS NULL",
                        (stage, token),
                    ).fetchone()
                    if not checkpoint:
                        runlog.log("SCREEN", "job", "cancelled" if cancelled else "lease_lost", job=token[:8])
                        return {"started": True, "running": False, "processed": 0, "error": "lease_lost", "interrupted": True}
                    progress = json.loads(checkpoint["result_json"]).get("progress")
                    if progress:
                        for key in ("processed", "generated", "filtered", "supplemented", "model_processed"):
                            result[key] = progress[key]
                        result["failed"] = progress["excerpt_failed"] + int(error is not None and not cancelled)
                        result["progress"] = progress
                    if not checkpoint["lease_until"] or checkpoint["lease_until"] <= finished:
                        result["interrupted"] = True
                changed = db.execute("""UPDATE discovery_jobs SET lease_until=NULL,finished_at=?,error=?,
                    result_json=?,next_attempt_at=?,attempts=? WHERE stage=? AND token=? AND finished_at IS NULL""",
                    (finished, error, _json(result), retry,
                     0 if cancelled else (attempts + 1 if error else 0), stage, token)).rowcount
            if not changed:
                if stage == "screening":
                    runlog.log("SCREEN", "job", "lease_lost", job=token[:8])
                return {"started": True, "running": False, "processed": 0, "error": "lease_lost", "interrupted": True}
            if stage == "screening":
                runlog.log("SCREEN", "job", "finished", job=token[:8], processed=result["processed"],
                           selected=result["generated"], filtered=result["filtered"], pending=result.get("pending"),
                           missing_excerpt=result["missing_excerpt"], reason=result.get("reason"),
                           paused_pending=result.get("paused_pending"), excerpt_exhausted=result.get("excerpt_exhausted"),
                           excerpt_blocker=result.get("excerpt_blocker"),
                           auto_resume=result.get("auto_resume"),
                           model_processed=result.get("model_processed", 0), waiting_for_model=result.get("waiting_for_model"),
                           budget_exhausted=result.get("budget_exhausted"), failed=result["failed"],
                           interrupted=result.get("interrupted"), retry_at=retry)
            return {**result, "finished_at": finished}

        if background:
            threading.Thread(target=_execute, name=f"mica-{stage}-{token[:8]}", daemon=True).start()
            return {
                "processed": 0, "generated": 0, "filtered": 0, "missing_excerpt": 0,
                "supplemented": 0, "failed": 0, **scope,
                "started": True, "running": True, "token": token, "started_at": started,
                "error": None, "retry_at": None, "attempts": attempts + 1,
            }
        return _execute()

    @staticmethod
    def _screen_progress(db: Any, token: str, phase: str, progress: dict[str, Any]) -> None:
        """Persist the progress snapshot in the transaction that writes screening decisions."""
        snapshot = {**progress, "phase": phase, "updated_at": _now()}
        lease_until = (datetime.fromisoformat(_now()) + JOB_LEASE).isoformat(timespec="microseconds")
        db.execute(
            """UPDATE discovery_jobs SET lease_until=?,result_json=json_set(result_json,'$.progress',json(?))
               WHERE stage='screening' AND token=? AND finished_at IS NULL""",
            (lease_until, _json(snapshot), token),
        )

    def _renew_job_lease(self, token: str) -> bool:
        """批内续租；返回 False 表示租约已失效或被接管，调用方应中断本轮。"""
        now = _now()
        with self.workspace.connection(write=True) as db:
            return db.execute(
                "UPDATE discovery_jobs SET lease_until=? WHERE stage='screening' AND token=? AND lease_until>?",
                ((datetime.fromisoformat(now) + JOB_LEASE).isoformat(timespec="microseconds"), token, now),
            ).rowcount == 1

    def _screening_route(self, specified_uid: str, *, job: str = "") -> tuple[str, bool]:
        """解析筛选路由：(模型 uid, 是否走应用池路由)。uid 为空且非池路由即仅规则模式。"""
        pool = self.models.get_model_pool()
        ready = [m["uid"] for m in pool["models"] if m.get("enabled") and m.get("api_key_configured")]
        if specified_uid in ready:
            return specified_uid, False
        if specified_uid and job:
            pinned = next((m for m in pool["models"] if m["uid"] == specified_uid), None)
            reason = "model_removed" if pinned is None else "model_disabled" if not pinned.get("enabled") else "missing_credentials"
            runlog.log("SCREEN", "route", "pin_unavailable", job=job, model=specified_uid, reason=reason)
        if any(uid in ready for uid in (pool.get("apps") or {}).get("screening", [])):
            return "", True
        active_uid = pool.get("active_model_uid", "")
        return (active_uid if active_uid in ready else next(iter(ready), "")), False

    def _filter_release_noise(self, token: str, cutoff: str, progress: dict[str, Any]) -> None:
        now = _now()
        with self.workspace.connection(write=True) as db:
            releases = db.execute(
                f"""SELECT c.id,c.title,c.url,c.excerpt,c.material_revision FROM feed_candidates c
                   JOIN feed_sources s ON s.id=c.source_id
                   LEFT JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                   WHERE s.adapter='git_releases' AND s.status<>'paused' AND c.seen_at<=?
                     AND (f.decision IS NULL OR f.decision='selected') {candidate_visibility_sql(db)}
                     AND EXISTS(SELECT 1 FROM discovery_jobs WHERE stage='screening' AND token=? AND lease_until>?)""",
                (cutoff, token, now),
            )
            protected_ids, protected_urls = self._protected_candidates(db)
            rejected = [
                (r["id"], reason, now, r["material_revision"]) for r in releases
                if r["id"] not in protected_ids and canonical_article_key(url=r["url"]) not in protected_urls
                if (reason := release_noise_reason(r["url"], r["excerpt"], r["title"]))
            ]
            db.executemany(
                """INSERT INTO discovery_screenings
                   (candidate_id,decision,reason,model_uid,screened_at,material_revision,brief_json)
                   VALUES (?,'filtered',?,'',?,?,NULL) ON CONFLICT(candidate_id) DO UPDATE SET
                   decision=excluded.decision,reason=excluded.reason,screened_at=excluded.screened_at,
                   model_uid=CASE WHEN material_revision=excluded.material_revision THEN model_uid ELSE '' END,
                   brief_json=CASE WHEN material_revision=excluded.material_revision THEN brief_json END,
                   score_json=CASE WHEN material_revision=excluded.material_revision THEN score_json END,
                   cluster_key=CASE WHEN material_revision=excluded.material_revision THEN cluster_key END,
                   taste_revision=CASE WHEN material_revision=excluded.material_revision THEN taste_revision END,
                   profile_revision_id=CASE WHEN material_revision=excluded.material_revision THEN profile_revision_id END,
                   material_revision=excluded.material_revision""",
                rejected,
            )
            progress.update(processed=len(rejected), filtered=len(rejected))
            self._screen_progress(db, token, "preparing", progress)

    @staticmethod
    def _protected_candidates(db: Any) -> tuple[set[str], set[str]]:
        ids: set[str] = set()
        urls: set[str] = set()
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "feedback_records" in tables:
            for r in db.execute(
                """SELECT target_type,target_id,article_key,json_extract(evidence_json,'$.candidate_id') AS cid
                   FROM feedback_records WHERE revoked_at IS NULL
                   AND verdict IN ('high_value','useful','verify_l3','cited_in_output','kept_to_vault','deep_intel_keep','wechat_pushed')"""
            ).fetchall():
                if r["target_type"] == "candidate" and r["target_id"]:
                    ids.add(r["target_id"])
                if r["cid"]:
                    ids.add(r["cid"])
                if r["article_key"]:
                    urls.add(r["article_key"])
        if {"signal_clusters", "signal_cluster_members"} <= tables:
            ids.update(r[0] for r in db.execute(
                "SELECT m.candidate_id FROM signal_cluster_members m JOIN signal_clusters sc ON sc.id=m.cluster_id WHERE sc.kept_item_id IS NOT NULL"
            ).fetchall() if r[0])
        if {"items", "item_revisions"} <= tables:
            urls.update(canonical_article_key(url=r[0]) for r in db.execute(
                "SELECT json_extract(ir.metadata,'$.origin_url') FROM items i JOIN item_revisions ir ON ir.revision_id=i.revision_id WHERE COALESCE(json_extract(ir.metadata,'$.status'),'')<>'withdrawn'"
            ).fetchall() if r[0])
        return ids, urls

    @staticmethod
    def _rejudge_brief(
        db: Any, row: Any, config: dict[str, Any], profile: dict[str, Any], taste_context: dict[str, Any],
        *, protected: bool = False,
    ) -> tuple[str, bool]:
        brief = json.loads(row["brief_json"])
        try:
            previous_score = json.loads(row["score_json"] or "{}")
        except (TypeError, ValueError):
            previous_score = {}
        if not isinstance(previous_score, dict):
            previous_score = {}
        profile_data = profile.get("profile") or {}
        rule_meta: dict[str, Any] = {}
        if protected:
            reason = None
        else:
            verdict, fit = evaluate_l1_verdict(row, config, taste_context=taste_context, discovery_profile=profile_data)
            reason = verdict.reason if verdict else None
            if verdict:
                rule_meta["l1_rule_id"] = verdict.rule_id
            if reason == L1_UNMATCHED_TOPIC_REASON and brief.get("method") == "model":
                legacy_admission = row["decision"] == "selected" and row["profile_revision_id"] == profile.get("revision_id")
                if previous_score.get("l1_empirical", legacy_admission) and empirical_l1_admission_score(row, policy=config.get("policy")):
                    previous_score["l1_empirical"] = True
                    reason = None
                    rule_meta.pop("l1_rule_id", None)
            if not reason and brief.get("method") == "model":
                l2_v = evaluate_l2_verdict({**previous_score, **brief}, config.get("policy") or {},
                                           confirmed_focus=bool(fit.confirmed_direction_id))
                if l2_v:
                    reason = l2_v.reason
                    rule_meta["l2_rule_id"] = l2_v.rule_id
        decision = "filtered" if reason else "selected"
        reason = reason or (row["reason"] if row["decision"] == "selected" else "")
        merged_score = {**previous_score, **screening_score(row, brief, profile_data, taste_context)}
        merged_score.pop("l1_rule_id", None)
        merged_score.pop("l2_rule_id", None)
        merged_score.update(rule_meta)
        state = (_json(merged_score),
                 profile.get("revision_id"), taste_context.get("revision"))
        if (decision, reason, *state) != (
            row["decision"], row["reason"], row["score_json"], row["profile_revision_id"], row["taste_revision"],
        ):
            db.execute("""UPDATE discovery_screenings
                       SET decision=?,reason=?,score_json=?,profile_revision_id=?,taste_revision=?
                       WHERE candidate_id=? AND material_revision=?""",
                       (decision, reason, *state, row["id"], row["material_revision"]))
        return decision, decision != row["decision"] or reason != row["reason"]

    def _recheck_taste(self, token: str, limit: int) -> int:
        """Re-evaluate recent affected candidates locally; reuse the existing evidence brief."""
        context = (self.taste_provider() if self.taste_provider else None) or {}
        revision = context.get("revision")
        if revision is None or limit <= 0:
            return 0
        since = (utc_now() - timedelta(days=14)).isoformat(timespec="microseconds")
        policy_record = self.models.get_domain_prompts()
        with self.workspace.connection(write=True) as db:
            profile = (self.profile_provider() if self.profile_provider else None) or {}
            if not db.execute("SELECT 1 FROM discovery_jobs WHERE stage='screening' AND token=? AND lease_until>?",
                              (token, _now())).fetchone():
                return 0
            if not self._screening_preferences_current(db, profile.get("revision_id"), revision, policy_record.get("revision_id")):
                return 0
            rows = db.execute(f"""SELECT c.*,s.domain,s.adapter,s.config_json AS source_config_json,s.locked AS source_locked,f.decision,f.reason,f.brief_json,f.score_json,
                       f.profile_revision_id,f.taste_revision,{BRIEF_READY_SQL} AS brief_ready
                FROM feed_candidates c JOIN feed_sources s ON s.id=c.source_id
                JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                WHERE c.seen_at>=:since AND s.status<>'paused'
                  AND COALESCE(f.taste_revision,0)<(
                     SELECT MAX(revision) FROM taste_recheck_scopes WHERE domain IN (s.domain,'*'))
                  AND ({BRIEF_READY_SQL} AND (f.decision='selected' OR f.reason LIKE :taste_reason)
                       OR (f.reason LIKE :taste_reason AND f.model_uid='' AND f.brief_json IS NULL))
                ORDER BY c.seen_at DESC,c.id LIMIT :limit""",
                {"taste_reason": TASTE_SUPPRESSION_REASON + "%", "limit": min(limit, 24), "since": since},
            ).fetchall()
            protected_ids, protected_urls = self._protected_candidates(db)
            changed = 0
            for row in rows:
                is_prot = row["id"] in protected_ids or (row["url"] and canonical_article_key(url=row["url"]) in protected_urls)
                config = policy_for(policy_record, row["domain"])
                if row["brief_ready"]:
                    _, updated = self._rejudge_brief(db, row, config, profile, context, protected=is_prot)
                    changed += int(updated)
                    continue
                reason = None if is_prot else evaluate_l1_noise(row, config, taste_context=context, discovery_profile=profile.get("profile"))[0]
                decision = "filtered" if reason else "selected"
                db.execute("""UPDATE discovery_screenings SET decision=?,reason=?,taste_revision=?,profile_revision_id=?
                           WHERE candidate_id=? AND material_revision=?""",
                           (decision, reason or "", revision, profile.get("revision_id"), row["id"], row["material_revision"]))
                changed += int(decision != row["decision"] or (reason or "") != row["reason"])
            if changed and db.execute("SELECT 1 FROM sqlite_master WHERE name='daily_briefings'").fetchone():
                db.execute("UPDATE daily_briefings SET taste_revision=0 WHERE day=(SELECT MAX(day) FROM daily_briefings)")
            return len(rows)

    def _screening_preferences_current(
        self, db: Any, profile_revision: str | None, taste_revision: int | None, policy_revision: str | None,
        *, allow_realtime_feedback: bool = False,
    ) -> bool:
        if self.profile_provider:
            row = db.execute("SELECT revision_id FROM profile_active WHERE id=1").fetchone()
            if (row[0] if row else None) != profile_revision:
                return False
        if taste_revision is not None and not db.execute(
            """SELECT 1 FROM taste_models active
               WHERE active.is_active=1 AND active.revision>=? AND NOT EXISTS (
                   SELECT 1 FROM taste_models changed WHERE changed.revision>? AND changed.revision<=active.revision
                     AND changed.source NOT IN (?,?)
               )""", (taste_revision, taste_revision, KNOWN_FEEDBACK_REVISION_SOURCE,
                       "realtime_feedback" if allow_realtime_feedback else KNOWN_FEEDBACK_REVISION_SOURCE),
        ).fetchone():
            return False
        if policy_revision is not None:
            row = db.execute("SELECT revision_id FROM workspace_settings WHERE key='domain_prompts'").fetchone()
            if (row[0] if row else "") != policy_revision:
                return False
        return True

    def _refresh_briefing(self, synthesize: bool) -> None:
        for hook in self._after_screen_hooks:
            try:
                hook(synthesize)
            except Exception:
                LOGGER.exception("发现后处理 hook 执行失败")

    def _process(
        self, stage: dict[str, Any], token: str, cutoff: str, *, request_model: bool = False,
        candidate_scope: dict[str, int] | None = None, local_changes: bool = False,
        candidate_cutoff: str | None = None,
    ) -> dict[str, Any]:
        progress: dict[str, Any] = {
            "processed": 0, "generated": 0, "filtered": 0, "evaluated": 0, "deferred": 0,
            "round_limit": stage["round_limit"], "supplemented": 0, "excerpt_failed": 0, "model_processed": 0,
        }
        outcome: dict[str, Any] = {}
        candidate_cutoff = candidate_cutoff or cutoff
        scope_json = _json(candidate_scope) if candidate_scope is not None else None
        active = (self.profile_provider() if self.profile_provider else None) or {}

        def cap_round_total(db: Any) -> None:
            # 进度分母=已处理+尚待筛（不超上限），让前端显示真实工作量而非配置上限
            progress["round_total"] = min(int(stage["round_limit"]),
                                          progress["processed"] + _pending_screen_count(
                                              db, active.get("revision_id"), scope_json, candidate_cutoff))

        with self.workspace.connection(write=True) as db:
            language = read_output_language(db)["language"]
            cap_round_total(db)
            self._screen_progress(db, token, "preparing", progress)
        rescored = 0
        if candidate_scope is None:
            rescored = self._recheck_taste(token, stage["round_limit"])
            self._filter_release_noise(token, candidate_cutoff, progress)
        job = token[:8]
        model_uid, pool_route = self._screening_route("", job=job)
        use_model = bool(model_uid or pool_route)
        wants_model = bool(request_model or use_model)
        progress["mode"] = "model" if use_model else "rules"
        route = "pool" if pool_route else "single" if model_uid else "rules"
        runlog.log("SCREEN", "route", route, job=job, model=model_uid or None, requested_model=wants_model)
        if candidate_scope is None or use_model:
            outcome = self._screen_pending(stage, model_uid, language, token, cutoff, progress,
                                           use_model=use_model, scope_json=scope_json, candidate_cutoff=candidate_cutoff)
        if candidate_scope is None and not outcome.get("interrupted"):
            progress.update(error=outcome.get("error"), budget_exhausted=bool(outcome.get("budget_exhausted")))
            with self.workspace.connection(write=True) as db:
                self._screen_progress(db, token, "supplementing", progress)
            supplemented = self.excerpts.supplement(token, stage=stage, cutoff=candidate_cutoff,
                                                    profile_revision=active.get("revision_id"), protected_candidates=self._protected_candidates)
            progress.update(supplemented=supplemented["supplemented"], excerpt_failed=supplemented["failed"])
            if supplemented["supplemented"] and not (outcome.get("error") or outcome.get("budget_exhausted")):
                outcome = self._screen_pending(stage, model_uid, language, token, cutoff, progress,
                                               use_model=use_model, candidate_cutoff=candidate_cutoff)
        progress.update(error=outcome.get("error"), budget_exhausted=bool(outcome.get("budget_exhausted")))
        with self.workspace.connection(write=True) as db:
            run_active = db.execute(
                "SELECT 1 FROM discovery_jobs WHERE stage='screening' AND token=? AND lease_until>?",
                (token, _now()),
            ).fetchone() is not None
            cap_round_total(db)
            self._screen_progress(db, token, "finalizing", progress)
        outcome["interrupted"] = not run_active or bool(outcome.get("interrupted"))
        if run_active and (progress["processed"] or local_changes):
            check_cancelled()
            synthesize = (candidate_scope is None or progress["generated"] > 0) and not (
                outcome.get("error") or outcome.get("budget_exhausted") or outcome["interrupted"]
            )
            self._refresh_briefing(synthesize)
        with self.workspace.connection() as db:
            now = _now()
            pending, paused, missing, retryable, material_retry = db.execute(f"""SELECT
                COUNT(CASE WHEN s.status<>'paused' AND c.excerpt<>'' THEN 1 END),
                COUNT(CASE WHEN s.status='paused' THEN 1 END),
                COUNT(CASE WHEN s.status<>'paused' AND c.excerpt='' THEN 1 END),
                COUNT(CASE WHEN s.status<>'paused' AND c.excerpt='' AND COALESCE(a.attempts,0)<:attempts THEN 1 END),
                MIN(CASE WHEN s.status<>'paused' AND c.excerpt='' AND COALESCE(a.attempts,0)<:attempts
                         THEN COALESCE(a.next_attempt_at,:now) END)
                FROM feed_candidates c
                JOIN feed_sources s ON s.id=c.source_id
                LEFT JOIN discovery_excerpt_attempts a ON a.candidate_id=c.id
                LEFT JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                WHERE c.seen_at<=:cutoff AND {SCREENING_PENDING_SQL} AND {_CANDIDATE_SCOPE_SQL}
                   {candidate_visibility_sql(db)}""",
                {"now": now, "attempts": stage["excerpt_attempts"], "cutoff": candidate_cutoff,
                 "profile_revision": active.get("revision_id"), "scope": scope_json}).fetchone()
            exhausted = missing - retryable
            retryable = retryable if candidate_scope is None and stage["excerpt_limit"] else 0
        actionable = pending and (use_model or (not wants_model and progress["evaluated"] >= stage["round_limit"]))
        excerpt_blocker = ("disabled" if missing and candidate_scope is None and not stage["excerpt_limit"]
                           else None)
        empty_queue = not (pending or progress["processed"] or outcome.get("error")
                           or outcome.get("interrupted") or outcome.get("budget_exhausted"))
        return {**outcome, "missing_excerpt": missing, "pending": pending, "rescored": rescored,
                "paused_pending": paused, "excerpt_exhausted": exhausted, "excerpt_blocker": excerpt_blocker,
                **({"reason": "no_screenable_candidates"} if empty_queue else {}),
                "model_processed": progress["model_processed"],
                "budget_exhausted": bool(outcome.get("budget_exhausted")), "interrupted": bool(outcome.get("interrupted")),
                "has_more": bool(actionable or retryable or outcome.get("interrupted")),
                "next_material_retry_at": material_retry if retryable and not actionable else None,
                "waiting_for_model": bool(pending and wants_model and not use_model), "model_uid": model_uid}

    def _screen_pending(
        self, stage: dict[str, Any], model_uid: str, language: str, token: str, cutoff: str,
        progress: dict[str, Any], *, use_model: bool, scope_json: str | None = None,
        candidate_cutoff: str | None = None,
    ) -> dict[str, Any]:
        limit = max(0, stage["round_limit"] - progress["evaluated"])
        active = (self.profile_provider() if self.profile_provider else None) or {}
        profile_revision = active.get("revision_id")
        policy_record = self.models.get_domain_prompts()
        policy_revision = policy_record.get("revision_id")
        domain_anchors: dict[str, list[str]] = {}
        for focus in self._review_focus(self._policy()["value"]):
            if focus.get("query"):
                domain_anchors.setdefault(domain_key(focus["domain"]), []).append(focus["query"])
        base = progress.copy()
        processed = generated = filtered = evaluated = model_processed = 0
        deferred = 0
        interrupted = False

        def checkpoint(db: Any) -> None:
            progress.update(processed=base["processed"] + processed, generated=base["generated"] + generated,
                            filtered=base["filtered"] + filtered, evaluated=base["evaluated"] + evaluated,
                            deferred=base["deferred"] + deferred, model_processed=base["model_processed"] + model_processed)
            self._screen_progress(db, token, "screening", progress)

        cursor = ("", "", "")
        # 尚未尝试的线索排在前面，失败条目按上次尝试时间轮转。
        attempt_order = f"CASE WHEN {SCREENING_INCOMPLETE_SQL} AND f.model_uid<>'' THEN f.screened_at ELSE '' END"
        while evaluated < limit:
            check_cancelled()
            taste_context = (self.taste_provider() if self.taste_provider else None) or {}
            taste_revision = taste_context.get("revision")
            with self.workspace.connection(write=True) as db:
                now = _now()
                if read_output_language(db)["language"] != language or self._read(db)["value"]["screening"] != stage:
                    interrupted = True
                    break
                if not self._screening_preferences_current(db, profile_revision, taste_revision, policy_revision):
                    interrupted = True
                    break
                changed = db.execute(
                    "UPDATE discovery_jobs SET lease_until=? WHERE stage='screening' AND token=? AND lease_until>?",
                    ((datetime.fromisoformat(now) + JOB_LEASE).isoformat(timespec="microseconds"), token, now),
                ).rowcount
                if not changed:
                    interrupted = True
                    break
                rows = db.execute(
                    f"""WITH pending AS (
                           SELECT c.id,c.title,c.url,c.seen_at,c.excerpt,c.material_revision,
                                  s.domain,s.adapter,s.title AS source_title,s.config_json AS source_config_json,s.locked AS source_locked,
                                  f.decision,f.reason,f.brief_json,f.score_json,f.profile_revision_id,f.taste_revision,
                                  {BRIEF_READY_SQL} AS brief_ready,
                                  {attempt_order} AS previous_attempt
                           FROM feed_candidates c JOIN feed_sources s ON s.id=c.source_id
                           LEFT JOIN discovery_screenings f
                               ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                           WHERE {SCREENING_PENDING_SQL} AND s.status<>'paused' AND c.excerpt<>'' AND c.seen_at<=:candidate_cutoff
                             AND {_CANDIDATE_SCOPE_SQL} {candidate_visibility_sql(db)}
                       )
                       SELECT * FROM pending WHERE previous_attempt<:cutoff
                         AND (previous_attempt,seen_at,id)>(:attempt,:seen,:id)
                       ORDER BY previous_attempt,seen_at,id LIMIT :limit""",
                    {"profile_revision": profile_revision, "scope": scope_json,
                     "cutoff": cutoff, "candidate_cutoff": candidate_cutoff or cutoff,
                     "attempt": cursor[0], "seen": cursor[1], "id": cursor[2],
                     "limit": limit - evaluated},
                ).fetchall()
                protected_ids, protected_urls = self._protected_candidates(db)
                for row in rows:
                    if not row["brief_ready"]:
                        continue
                    is_prot = row["id"] in protected_ids or (row["url"] and canonical_article_key(url=row["url"]) in protected_urls)
                    decision, _ = self._rejudge_brief(db, row, policy_for(policy_record, row["domain"]), active, taste_context, protected=is_prot)
                    evaluated += 1
                    if decision != row["decision"]:
                        processed += 1
                        filtered += int(decision == "filtered")
                        generated += int(decision == "selected")
                checkpoint(db)
                existing_selected_tokens: list[tuple[set[str], set[str]]] = []
                if rows:
                    recent_cutoff = (datetime.fromisoformat(now) - timedelta(days=stage["dedup_days"])).isoformat(timespec="microseconds")
                    row_ids = {row["id"] for row in rows if not row["brief_ready"]}
                    for sel_row in db.execute(
                        f"""SELECT c.id,c.title FROM discovery_screenings f
                           JOIN feed_candidates c ON c.id=f.candidate_id AND c.material_revision=f.material_revision
                           JOIN feed_sources s ON s.id=c.source_id
                           WHERE f.decision='selected' AND {BRIEF_READY_SQL} AND f.screened_at>=? AND s.status<>'paused'
                           ORDER BY f.screened_at DESC LIMIT ?""",
                        (recent_cutoff, stage["dedup_reference_limit"]),
                    ).fetchall():
                        if sel_row["id"] in row_ids:
                            continue
                        if (sig := _title_sig(sel_row["title"])) is not None:
                            existing_selected_tokens.append(sig)
            if not rows:
                break

            # Stage 1：先对整批候选统一执行 0-Token 漏斗（标题去重 + L1 规则），避免按小批切片反复交固定 Prompt 税
            survivors: list[Any] = []
            pre_rejected: list[tuple[Any, str, str | None, str]] = []
            l1_blocked: list[tuple[int, Any, str]] = []
            policies: dict[str, dict[str, Any]] = {}
            intra_batch_tokens: list[tuple[set[str], set[str]]] = []
            chunk_protected_ids: set[str] = set()
            l1_admitted_ids: set[str] = set()
            for idx, row in enumerate(rows):
                if row["brief_ready"]:
                    continue
                is_prot = row["id"] in protected_ids or (row["url"] and canonical_article_key(url=row["url"]) in protected_urls)
                sig = _title_sig(row["title"])
                if is_prot:
                    chunk_protected_ids.add(row["id"])
                    if sig is not None:
                        intra_batch_tokens.append(sig)
                    survivors.append(row)
                    continue
                dom_key = str(row["domain"] or "")
                cfg = policies.get(dom_key)
                if cfg is None:
                    cfg = policy_for(policy_record, row["domain"])
                    policies[dom_key] = cfg
                policy = cfg.get("policy") or {}
                dedup_threshold = float(policy.get("dedup_threshold", 0.78))
                if sig is not None and any(_is_duplicate_title(*sig, *prev, dedup_threshold) for prev in existing_selected_tokens):
                    pre_rejected.append((row, "与近期已入选线索高度重复（送模前去重）", None, "l1.duplicate"))
                    continue
                if sig is not None and any(_is_duplicate_title(*sig, *prev, dedup_threshold) for prev in intra_batch_tokens):
                    pre_rejected.append((row, "与同批另一候选高度重复（送模前去重）", None, "l1.duplicate"))
                    continue
                l1_verdict, _ = evaluate_l1_verdict(
                    row,
                    cfg,
                    taste_context=taste_context,
                    discovery_profile=active.get("profile"),
                )
                if l1_verdict:
                    l1_reason = l1_verdict.reason
                    if use_model and l1_reason == L1_UNMATCHED_TOPIC_REASON:
                        l1_blocked.append((idx, row, l1_reason))
                    else:
                        pre_rejected.append((
                            row, l1_reason,
                            profile_revision if l1_reason in (PROFILE_EXCLUDED_REASON, L1_UNMATCHED_TOPIC_REASON) else None,
                            l1_verdict.rule_id,
                        ))
                    continue
                if sig is not None:
                    intra_batch_tokens.append(sig)
                survivors.append(row)
            if l1_blocked:
                admitted_idx = select_l1_empirical_admissions(l1_blocked, total_count=len(rows), policies=policies)
                for idx, row, l1_reason in l1_blocked:
                    if idx in admitted_idx:
                        l1_admitted_ids.add(row["id"])
                        if (sig := _title_sig(row["title"])) is not None:
                            intra_batch_tokens.append(sig)
                        survivors.append(row)
                    else:
                        pre_rejected.append((row, l1_reason, profile_revision, "l1.unmatched_topic"))
                if l1_admitted_ids:
                    runlog.log("SCREEN", "l1_empirical", "admitted", count=len(l1_admitted_ids), total=len(rows))

            if pre_rejected:
                with self.workspace.connection(write=True) as db:
                    pre_at = _now()
                    if not self._screening_preferences_current(db, profile_revision, taste_revision, policy_revision):
                        return {"interrupted": True}
                    for prow, pre_reason, pre_prof_rev, pre_rule_id in pre_rejected:
                        pre_score = _json({"l1_rule_id": pre_rule_id}) if pre_rule_id else None
                        changed = db.execute(
                            f"""INSERT INTO discovery_screenings
                               (candidate_id,decision,reason,model_uid,screened_at,material_revision,brief_json,score_json,cluster_key,profile_revision_id,taste_revision,policy_revision_id)
                               SELECT c.id,'filtered',?,'',?,c.material_revision,NULL,?,NULL,?,?,?
                               FROM feed_candidates c JOIN discovery_jobs j ON j.stage='screening' AND j.token=?
                               WHERE c.id=? AND c.seen_at=? AND c.material_revision=? AND j.lease_until>?
                                 AND EXISTS(SELECT 1 FROM feed_sources s WHERE s.id=c.source_id AND s.status<>'paused')
                                 {candidate_visibility_sql(db)}
                               ON CONFLICT(candidate_id) DO UPDATE SET
                                   decision='filtered',reason=excluded.reason,model_uid='',screened_at=excluded.screened_at,
                                   material_revision=excluded.material_revision,brief_json=NULL,score_json=excluded.score_json,
                                   cluster_key=NULL,profile_revision_id=excluded.profile_revision_id,taste_revision=excluded.taste_revision,
                                   policy_revision_id=excluded.policy_revision_id
                               WHERE discovery_screenings.material_revision IS NOT excluded.material_revision
                                  OR discovery_screenings.decision='selected'
                                  OR discovery_screenings.reason LIKE '{LEGACY_TASTE_FILTER_PATTERN}'
                                  OR (discovery_screenings.reason='{L1_UNMATCHED_TOPIC_REASON}' AND discovery_screenings.model_uid=''
                                      AND discovery_screenings.brief_json IS NULL)
                                  OR (discovery_screenings.reason='{PROFILE_EXCLUDED_REASON}'
                                      AND discovery_screenings.profile_revision_id IS NOT excluded.profile_revision_id)""",
                            (
                                pre_reason, pre_at, pre_score, pre_prof_rev, taste_revision, policy_revision,
                                token, prow["id"], prow["seen_at"], prow["material_revision"], pre_at,
                            ),
                        ).rowcount
                        if changed:
                            processed += 1
                            filtered += 1
                    evaluated += len(pre_rejected)
                    checkpoint(db)

            if not survivors:
                cursor = (rows[-1]["previous_attempt"], rows[-1]["seen_at"], rows[-1]["id"])
                continue

            # Stage 2：幸存条目按一波并发容量切片送模（片内由 preprocess_batch 双预算装箱），每波之间重读语言、配置与反馈
            chunk_size = screening_wave_size(self.models, model_uid) if use_model else len(survivors)
            for offset in range(0, len(survivors), chunk_size):
                chunk = survivors[offset : offset + chunk_size]
                with self.workspace.connection(write=True) as db:
                    if read_output_language(db)["language"] != language or self._read(db)["value"]["screening"] != stage:
                        interrupted = True
                        break
                    if not self._screening_preferences_current(db, profile_revision, taste_revision, policy_revision):
                        interrupted = True
                        break
                # 续租须在写连接外执行：嵌套开第二写连接会同线程锁死
                if not self._renew_job_lease(token):
                    interrupted = True
                    break
                batch_error = None
                try:
                    decisions = preprocess_batch(
                        self.models,
                        chunk,
                        policy_record["value"],
                        model_uid,
                        language,
                        taste_context=taste_context,
                        use_model=use_model,
                        discovery_profile=active.get("profile"),
                        policy_record=policy_record,
                        domain_anchors=domain_anchors,
                        l1_admitted_ids=l1_admitted_ids,
                        protected_ids=chunk_protected_ids,
                        renew_lease=lambda: self._renew_job_lease(token),
                    )
                except ScreeningContextChanged as exc:
                    runlog.log("SCREEN", "BATCH", "interrupted", error=str(exc))
                    return {"interrupted": True}
                except PartialScreeningFailure as exc:
                    decisions = exc.entries
                    batch_error = exc.error
                except WorkspaceError as exc:
                    if isinstance(exc, BudgetExhausted) and exc.kind == "model":
                        return {"budget_exhausted": True}
                    evaluated += len(chunk)
                    with self.workspace.connection(write=True) as db:
                        checkpoint(db)
                    return {"error": str(exc)[:400]}

                with self.workspace.connection(write=True) as db:
                    if read_output_language(db)["language"] != language or self._read(db)["value"]["screening"] != stage:
                        return {"interrupted": True}
                    refreshed = not self._screening_preferences_current(db, profile_revision, taste_revision, policy_revision)
                    if refreshed:
                        if not self._screening_preferences_current(
                            db, profile_revision, taste_revision, policy_revision, allow_realtime_feedback=True,
                        ):
                            return {"interrupted": True}
                        taste_context = (self.taste_provider() if self.taste_provider else None) or {}
                        taste_revision = taste_context.get("revision")
                        protected_ids, protected_urls = self._protected_candidates(db)
                        chunk_protected_ids = {row["id"] for row in survivors if row["id"] in protected_ids
                                               or canonical_article_key(url=row["url"]) in protected_urls}
                        runlog.log("SCREEN", "batch", "feedback_refreshed", taste_revision=taste_revision)
                    finished = _now()
                    written = 0
                    for row, entry in zip(chunk, decisions, strict=True):
                        if row["id"] in chunk_protected_ids and entry.decision == "filtered":
                            entry = PreprocessedEntry(
                                "selected", "用户已正评或收录智库，豁免保留",
                                entry.brief or IntelligenceBrief(
                                    row["title"], row["excerpt"] or row["title"], "source",
                                    topic=row["domain"], language=language, why_you="用户已正评或收录智库",
                                    cluster_key=_fallback_cluster_key(row["title"], row["domain"]),
                                ),
                                entry.model_uid,
                            )
                        elif refreshed and row["id"] not in chunk_protected_ids:
                            if entry.decision == "filtered" and entry.brief is None:
                                continue  # 旧裁决缺少可供本地复判的简报。
                            if entry.brief is not None:
                                config = policy_for(policy_record, row["domain"])
                                verdict, fit = evaluate_l1_verdict(row, config, taste_context=taste_context,
                                                                   discovery_profile=active.get("profile"))
                                if verdict and verdict.reason == L1_UNMATCHED_TOPIC_REASON and row["id"] in l1_admitted_ids:
                                    verdict = None
                                if not verdict and entry.brief.method == "model":
                                    verdict = evaluate_l2_verdict(asdict(entry.brief), config.get("policy") or {},
                                                                  confirmed_focus=bool(fit.confirmed_direction_id))
                                reason = verdict.reason if verdict else None
                                entry = PreprocessedEntry("filtered" if reason else "selected", reason or (
                                    entry.reason if entry.decision == "selected" else ""), entry.brief, entry.model_uid,
                                    verdict.rule_id if verdict else "")
                        needs_retry = entry.decision == "selected" and entry.brief is None
                        if needs_retry and not entry.model_uid:
                            continue
                        brief = asdict(entry.brief) if entry.brief else {}
                        score = screening_score(row, brief, active.get("profile") or {}, taste_context)
                        if row["id"] in l1_admitted_ids:
                            score["l1_empirical"] = True
                        if entry.rule_id:
                            score["l1_rule_id" if entry.rule_id.startswith("l1.") else "l2_rule_id"] = entry.rule_id
                        score_json = _json(score)
                        cluster_key = entry.brief.cluster_key if entry.brief else None
                        changed = db.execute(
                            f"""INSERT INTO discovery_screenings
                               (candidate_id,decision,reason,model_uid,screened_at,material_revision,brief_json,score_json,cluster_key,profile_revision_id,taste_revision,policy_revision_id)
                           SELECT c.id,?,?,?,?,c.material_revision,?,?,?,?,?,? FROM feed_candidates c
                           JOIN discovery_jobs j ON j.stage='screening' AND j.token=?
                           WHERE c.id=? AND c.seen_at=? AND c.material_revision=? AND j.lease_until>?
                             AND EXISTS(SELECT 1 FROM feed_sources s WHERE s.id=c.source_id AND s.status<>'paused')
                             {candidate_visibility_sql(db)}
                           ON CONFLICT(candidate_id) DO UPDATE SET
                               decision=excluded.decision,reason=excluded.reason,model_uid=excluded.model_uid,
                               screened_at=excluded.screened_at,material_revision=excluded.material_revision,
                               brief_json=excluded.brief_json,score_json=excluded.score_json,cluster_key=excluded.cluster_key,
                               profile_revision_id=excluded.profile_revision_id,taste_revision=excluded.taste_revision,
                               policy_revision_id=excluded.policy_revision_id
                           WHERE discovery_screenings.material_revision IS NOT excluded.material_revision
                              OR discovery_screenings.decision='selected'
                              OR discovery_screenings.reason LIKE '{LEGACY_TASTE_FILTER_PATTERN}'
                              OR (discovery_screenings.reason='{L1_UNMATCHED_TOPIC_REASON}' AND discovery_screenings.model_uid=''
                                  AND discovery_screenings.brief_json IS NULL)
                              OR (discovery_screenings.reason='{PROFILE_EXCLUDED_REASON}'
                                  AND discovery_screenings.profile_revision_id IS NOT excluded.profile_revision_id)""",
                        (
                            entry.decision, entry.reason, entry.model_uid, finished,
                            _json(brief) if entry.brief else None,
                            score_json, cluster_key, profile_revision, taste_revision, policy_revision,
                            token, row["id"], row["seen_at"], row["material_revision"], finished,
                        ),
                        ).rowcount
                        if changed:
                            if needs_retry:
                                deferred += 1
                                continue
                            written += 1
                            model_processed += int(bool(entry.model_uid))
                            filtered += int(entry.decision == "filtered")
                            generated += int(entry.decision != "filtered")
                    processed += written
                    evaluated += len(chunk) if use_model else written
                    checkpoint(db)
                if batch_error is not None:
                    if isinstance(batch_error, BudgetExhausted) and batch_error.kind == "model":
                        return {"budget_exhausted": True}
                    return {"error": str(batch_error)[:400]}
            if interrupted:
                break
            cursor = (rows[-1]["previous_attempt"], rows[-1]["seen_at"], rows[-1]["id"])
        deferred_only = bool(deferred and not processed)
        return {"interrupted": interrupted, "deferred_only": deferred_only,
                "error": "模型未生成有效萃取，相关线索仍待处理" if deferred_only else None}

    def rescreen_recent(
        self, *, days: int = 14, include_unscored: bool = True, background: bool = False,
        include_filtered: bool = False, domain: str = "",
    ) -> dict[str, Any]:
        """按当前规则复用已完成的结果，并补齐本次范围内尚未完成的条目。"""
        started = _now()
        safe_days = min(max(int(days), 1), 60)
        cutoff = (datetime.fromisoformat(started) - timedelta(days=safe_days)).isoformat(timespec="microseconds")
        active = (self.profile_provider() if self.profile_provider else None) or {}
        profile_revision = active.get("revision_id")
        profile_data = active.get("profile") or {}
        policy_record = self.models.get_domain_prompts()
        taste_context = (self.taste_provider() if self.taste_provider else None) or {}
        taste_revision = taste_context.get("revision")

        local_rejudged = local_filtered = local_restored = 0
        stale_cluster_candidates: list[str] = []
        candidate_scope: dict[str, int] = {}
        with self.workspace.connection(write=True) as db:
            check_cancelled()
            running = db.execute(
                "SELECT lease_until FROM discovery_jobs WHERE stage='screening' AND lease_until>?", (_now(),),
            ).fetchone()
            if running:
                return {"started": False, "running": True, "retry_at": running[0], "processed": 0}
            if not self._screening_preferences_current(db, profile_revision, taste_revision, policy_record.get("revision_id")):
                return {"started": False, "running": False, "reason": "configuration_changed", "processed": 0}
            has_clusters = bool(
                db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='signal_clusters'").fetchone()
            )
            kept_clause = (
                """AND NOT EXISTS (
                    SELECT 1 FROM signal_cluster_members m JOIN signal_clusters sc ON sc.id=m.cluster_id
                    WHERE m.candidate_id=c.id AND sc.kept_item_id IS NOT NULL)"""
                if has_clusters else ""
            )
            rows = db.execute(
                f"""SELECT c.id,c.title,c.url,c.excerpt,c.material_revision,
                           s.domain,s.adapter,s.title AS source_title,s.config_json AS source_config_json,s.locked AS source_locked,
                           f.decision,f.reason,f.model_uid,f.brief_json,f.score_json,
                           f.profile_revision_id,f.taste_revision,{BRIEF_READY_SQL} AS brief_ready,
                           {SCREENING_INCOMPLETE_SQL} AS incomplete
                    FROM discovery_screenings f
                    JOIN feed_candidates c ON c.id=f.candidate_id AND c.material_revision=f.material_revision
                    JOIN feed_sources s ON s.id=c.source_id
                    WHERE (f.screened_at>=:cutoff OR (:unscored AND f.decision='selected'
                           AND (f.score_json IS NULL OR {SCREENING_INCOMPLETE_SQL})))
                      AND (:domain='' OR s.domain=:domain)
                      AND s.status<>'paused' AND c.excerpt<>'' AND c.seen_at<=:started
                      {kept_clause}""",
                {"cutoff": cutoff, "unscored": include_unscored, "domain": domain.strip(), "started": started},
            ).fetchall()

            protected_ids, protected_urls = self._protected_candidates(db)
            for row in rows:
                check_cancelled()
                is_prot = row["id"] in protected_ids or (row["url"] and canonical_article_key(url=row["url"]) in protected_urls)
                if row["brief_ready"]:
                    cfg = policy_for(policy_record, row["domain"])
                    decision, _ = self._rejudge_brief(db, row, cfg, active, taste_context, protected=is_prot)
                    local_rejudged += 1
                    if decision == row["decision"]:
                        continue
                    if decision == "filtered":
                        local_filtered += 1
                        stale_cluster_candidates.append(row["id"])
                    else:
                        local_restored += 1
                    continue

                can_reopen = (
                    row["decision"] == "filtered"
                    and (is_prot or (row["brief_json"] is None and (include_filtered or (not row["model_uid"] and l1_can_reopen(row["reason"])))))
                )
                if can_reopen:
                    reason = None if is_prot else evaluate_l1_noise(
                        row, policy_for(policy_record, row["domain"]),
                        taste_context=taste_context, discovery_profile=profile_data,
                    )[0]
                    decision = "filtered" if reason else "selected"
                    if reason is None:
                        db.execute(
                            """UPDATE discovery_screenings
                               SET decision='selected',reason='',model_uid='',brief_json=NULL,profile_revision_id=?,taste_revision=?
                               WHERE candidate_id=? AND material_revision=?""",
                            (profile_revision, taste_revision, row["id"], row["material_revision"]),
                        )
                        candidate_scope[row["id"]] = row["material_revision"]
                    else:
                        db.execute(
                            """UPDATE discovery_screenings
                               SET decision='filtered',reason=?,profile_revision_id=?,taste_revision=?
                               WHERE candidate_id=? AND material_revision=? AND
                                 (decision IS NOT 'filtered' OR reason IS NOT ? OR profile_revision_id IS NOT ? OR taste_revision IS NOT ?)""",
                            (reason, profile_revision, taste_revision,
                             row["id"], row["material_revision"], reason, profile_revision, taste_revision),
                        )
                    continue

                if include_unscored and row["incomplete"]:
                    candidate_scope[row["id"]] = row["material_revision"]

            local_changes = bool(local_filtered or local_restored)
            if local_changes and db.execute("SELECT 1 FROM sqlite_master WHERE name='daily_briefings'").fetchone():
                db.execute("UPDATE daily_briefings SET taste_revision=0 WHERE day=(SELECT MAX(day) FROM daily_briefings)")
            if has_clusters and stale_cluster_candidates:
                has_feedback = bool(
                    db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='feedback_records'").fetchone()
                )
                fb_guard = (
                    "AND NOT EXISTS (SELECT 1 FROM feedback_records fr WHERE fr.target_type='signal_cluster' AND fr.target_id=sc.id)"
                    if has_feedback else ""
                )
                db.execute(
                    f"""DELETE FROM signal_clusters
                        WHERE id IN (
                            SELECT sc.id FROM signal_clusters sc
                            JOIN signal_cluster_members m ON m.cluster_id=sc.id
                            WHERE m.is_primary=1 AND m.candidate_id IN (SELECT value FROM json_each(?))
                              AND sc.kept_item_id IS NULL AND sc.dismissed=0 {fb_guard}
                        )""",
                    (_json(stale_cluster_candidates),),
                )

        result = {"processed": 0, "generated": 0, "filtered": 0, "model_processed": 0}
        if candidate_scope:
            config = self._policy()
            result = self._run(
                "screening", _now(), config["revision_id"],
                lambda token, cutoff: self._process(
                    config["value"]["screening"], token, cutoff, request_model=True,
                    candidate_scope=candidate_scope, local_changes=local_changes,
                ),
                manual=True,
                background=background,
            )
        elif local_changes:
            check_cancelled()
            self._refresh_briefing(False)
        return {
            **result,
            "cleared_previous": 0,
            "local_rejudged": local_rejudged,
            "local_filtered": local_filtered,
            "local_restored": local_restored,
            "requeued_for_model": len(candidate_scope),
        }

    def candidates(
        self, *, status: str, domain: str, source_id: str, offset: int, day: str = "", query: str = "",
        date_range: str = "", unrated_only: bool = False,
    ) -> dict[str, Any]:
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            return read_intelligence_feed(
                db, zone=self._read(db)["value"]["timezone"], status=status,
                domain=domain, source_id=source_id, day=day, query=query, offset=offset, date_range=date_range,
                unrated_only=unrated_only,
            )

    def funnel(
        self, *, date_range: str = "", day: str = "", domain: str = "", source_id: str = ""
    ) -> dict[str, Any]:
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            return read_pipeline_funnel(
                db,
                zone=self._read(db)["value"]["timezone"],
                day=day,
                date_range=date_range,
                domain=domain,
                source_id=source_id,
            )
