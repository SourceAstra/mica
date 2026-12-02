"""公开线索的采集安排、阶段回执与独立筛选。"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .budgets import BudgetExhausted, usage as budget_usage
from .discovery_limits import JOB_LEASE, backoff_minutes, limit_fields, stage_limits
from .domain_policy import domain_key, policy_for
from .discovery_excerpt import CandidateExcerpts
from .intelligence import BRIEF_READY_SQL, BRIEF_VERSION, SCREENING_PENDING_SQL, preprocess_batch, release_noise_reason
from .discovery_preferences import PROFILE_EXCLUDED_REASON
from .intelligence_feed import collection_bounds, read_intelligence_feed, read_pipeline_funnel
from .output_language import read_value as read_output_language
from . import runlog
from .sleep_review import SleepReview
from .source_recommendations import DiscoveryModels, recommend_sources_for_profile
from .workspace import WorkspaceError, WorkspaceStore, _id, _json, _now

LOGGER = logging.getLogger(__name__)
_DEDUP_STOP = frozenset({"the", "a", "an", "for", "and", "with", "of", "in", "on", "to", "via", "using", "based"})


def _norm_title_tokens(text: str) -> set[str]:
    return {
        t
        for t in re.findall(r"[a-z0-9]{2,}|[\u4e00-\u9fff]{2,}", (text or "").lower())
        if t not in _DEDUP_STOP
    }


def _title_jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


DEFAULT_SLEEP = {"enabled": True, "time": "00:30"}

DEFAULT_POLICY = {
    "version": 1,
    "timezone": "Asia/Shanghai",
    "collection": {"enabled": True, "time": "", "model_uid": "", "auto_recommend": False},
    "screening": {"enabled": True, "time": "03:00", "model_uid": "", "use_default_model": True},
    "sleep": DEFAULT_SLEEP,
}


class DiscoverySources(Protocol):
    def list(self) -> list[dict[str, Any]]: ...

    def run_due(self, *, limit: int = 4, daily_slot: str | None = None) -> int: ...


def _daily_slot(clock: str, zone: str) -> str | None:
    now = datetime.now(timezone.utc)
    hour, minute = map(int, clock.split(":"))
    local = now.astimezone(ZoneInfo(zone))
    slot = local.replace(hour=hour, minute=minute, second=0, microsecond=0, fold=0)
    utc_slot = slot.astimezone(timezone.utc)
    return utc_slot.isoformat(timespec="microseconds") if utc_slot <= now else None


class DiscoveryService:
    def __init__(
        self,
        workspace: WorkspaceStore,
        sources: DiscoverySources,
        models: DiscoveryModels,
        *,
        taste_provider: Callable[[], dict[str, Any]] | None = None,
        sleep_review: SleepReview | None = None,
        profile_provider: Callable[[], dict[str, Any] | None] | None = None,
    ):
        self.workspace = workspace
        self.sources = sources
        self.models = models
        self.taste_provider = taste_provider
        self.profile_provider = profile_provider
        self.sleep_review = sleep_review
        self.excerpts = CandidateExcerpts(workspace)
        self._after_screen_hooks: list[Callable[[], None]] = []

    def add_screen_hook(self, hook: Callable[[], None]) -> None:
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
            db.execute("CREATE INDEX IF NOT EXISTS feed_candidates_seen ON feed_candidates(seen_at,id)")
            job_cols = {r[1] for r in db.execute("PRAGMA table_info(discovery_jobs)")}
            for name, declaration in (("attempts", "INTEGER NOT NULL DEFAULT 0"), ("next_attempt_at", "TEXT")):
                if name not in job_cols:
                    db.execute(f"ALTER TABLE discovery_jobs ADD COLUMN {name} {declaration}")
            # 进程重启后旧任务必然已死，但其租约可能仍未到期，会阻塞同 stage 新任务直到自然过期（最长一个 JOB_LEASE）。
            self._release_orphan_leases(db, _now())
        self.excerpts.open()
        if self.sleep_review is not None:
            self.sleep_review.open()

    @staticmethod
    def _release_orphan_leases(db: Any, now: str) -> int:
        """把上一个进程遗留的未结束任务标记为中断并释放租约，让调度器下一拍即可接续。"""
        released = 0
        for row in db.execute(
            "SELECT stage,token FROM discovery_jobs WHERE finished_at IS NULL AND lease_until IS NOT NULL AND lease_until>?",
            (now,),
        ).fetchall():
            cur = db.execute(
                """UPDATE discovery_jobs SET lease_until=NULL,finished_at=?,error='interrupted'
                   WHERE stage=? AND token=? AND finished_at IS NULL""",
                (now, row["stage"], row["token"]),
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
        for name in ("collection", "screening"):
            value[name] = stage_limits(name, value[name])
        value["sleep"] = {**DEFAULT_SLEEP, **value.get("sleep", {})}
        return {"value": value, "revision_id": row["revision_id"], "updated_at": row["updated_at"]}

    def _policy(self) -> dict[str, Any]:
        with self.workspace.connection() as db:
            return self._read(db)

    def overview(self) -> dict[str, Any]:
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            config = self._read(db)
            jobs = {
                r["stage"]: {
                    "started_at": r["started_at"],
                    "finished_at": r["finished_at"],
                    "error": r["error"],
                    "retry_at": r["next_attempt_at"],
                    "attempts": r["attempts"],
                    "result": json.loads(r["result_json"]),
                    "running": bool(r["lease_until"] and r["lease_until"] > _now()),
                }
                for r in db.execute("SELECT * FROM discovery_jobs")
            }
            recommendation = jobs.get("recommend")
            if recommendation:
                registered_urls = {
                    row[0] for row in db.execute("SELECT url FROM feed_sources")
                }
                result = recommendation["result"]
                result["sources"] = [
                    source for source in result.get("sources", [])
                    if source.get("url") not in registered_urls
                ]
            zone = config["value"]["timezone"]
            now = datetime.now(timezone.utc)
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
                {"start": start, "end": end, "language": read_output_language(db)["language"]},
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
        return {**config, "jobs": jobs, "limit_fields": limit_fields(), "last_collection": dict(last) if last else None,
                "collection_today": collection_today, "sleep_run": sleep}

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
            model_pool = db.execute("SELECT value FROM workspace_settings WHERE key='model_pool'").fetchone()
            enabled = {m["uid"] for m in json.loads(model_pool["value"])["models"] if m.get("enabled")}
            for name, label in (("collection", "主动采集"), ("screening", "AI筛选与提炼")):
                stage = body.get(name)
                if not isinstance(stage, dict) or type(stage.get("enabled")) is not bool:
                    raise WorkspaceError(f"{label}开关无效", 422)
                clock, model_uid = stage.get("time"), stage.get("model_uid")
                if not isinstance(clock, str) or (
                    (clock or name == "screening") and not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock)
                ):
                    raise WorkspaceError(f"{label}时间须采用 HH:MM 格式", 422)
                if not isinstance(model_uid, str) or (
                    model_uid and model_uid != old["value"][name]["model_uid"] and model_uid not in enabled
                ):
                    raise WorkspaceError(f"请选择已启用的{label}模型", 422)
                value[name] = stage_limits(name, old["value"][name], stage)
                value[name].update(enabled=stage["enabled"], time=clock, model_uid=model_uid)
                if name == "collection":
                    auto_rec = stage.get(
                        "auto_recommend",
                        old["value"][name].get("auto_recommend", bool(old["value"][name].get("model_uid"))),
                    )
                    if type(auto_rec) is not bool:
                        raise WorkspaceError("自动推荐新来源开关无效", 422)
                    value[name]["auto_recommend"] = auto_rec
                if name == "screening":
                    use_default = stage.get("use_default_model", old["value"][name].get("use_default_model", True))
                    if type(use_default) is not bool:
                        raise WorkspaceError("预处理默认模型设置无效", 422)
                    value[name]["use_default_model"] = use_default
            sleep = body.get("sleep", old["value"]["sleep"])
            if not isinstance(sleep, dict) or type(sleep.get("enabled")) is not bool:
                raise WorkspaceError("睡梦开关无效", 422)
            clock = sleep.get("time")
            if not isinstance(clock, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock):
                raise WorkspaceError("睡梦时间须采用 HH:MM 格式", 422)
            value["sleep"] = {"enabled": sleep["enabled"], "time": clock}
            if value != old["value"]:
                db.execute(
                    """UPDATE workspace_settings SET value=?,revision_id=?,updated_at=?
                       WHERE key='discovery'""",
                    (_json(value), _id(), _now()),
                )
        return self.overview()

    def collect_due(self) -> None:
        """定时入口：只在每日定时点采集一轮，未配置定时时间则完全不自动采集；手动采集走 collect_now。"""
        policy = self._policy()["value"]
        stage = policy["collection"]
        if not stage["enabled"] or not stage["time"]:
            return
        slot = _daily_slot(stage["time"], policy["timezone"])
        if not slot:
            return
        self.sources.run_due(limit=stage["round_limit"], daily_slot=slot)

    def sleep_due(self) -> None:
        policy = self._policy()["value"]
        stage, zone = policy["sleep"], policy["timezone"]
        if self.sleep_review is None or not stage["enabled"]:
            return
        slot = _daily_slot(stage["time"], zone)
        if slot:
            day = datetime.fromisoformat(slot).astimezone(ZoneInfo(zone)).date()
            start, end = collection_bounds(zone, day=(day - timedelta(days=1)).isoformat())
            self.sleep_review.run(day=day.isoformat(), start=start, cutoff=end)
            self.sleep_review.collect_due(day.isoformat())

    def collect_now(self) -> dict[str, Any]:
        """手动立即采集：对全部启用信源各跑一轮（忽略到期时间），逐源汇总结果。"""
        policy = self._policy()["value"]
        limit = int(policy["collection"].get("round_limit") or 4) * 4
        with self.workspace.connection() as db:
            ids = [
                r[0] for r in db.execute(
                    """SELECT id FROM feed_sources WHERE status='active'
                       ORDER BY next_run_at,id LIMIT ?""", (min(max(limit, 1), 100),)
                ).fetchall()
            ]
        runlog.log("COLLECT", "manual", "started", sources=len(ids))
        t0 = time.monotonic()
        results = []
        for source_id in ids:
            try:
                outcome = self.sources.collect(source_id)
                view = outcome.get("source") or {}
                results.append({"id": source_id, "title": view.get("title", ""),
                                "imported_count": outcome.get("imported_count", 0),
                                "supplemented_count": outcome.get("supplemented_count", 0),
                                "error": view.get("last_error") or ""})
            except WorkspaceError as exc:
                results.append({"id": source_id, "title": "", "imported_count": 0,
                                "supplemented_count": 0, "error": str(exc)[:200]})
        new_total = sum(r["imported_count"] for r in results)
        failed = sum(1 for r in results if r["error"])
        runlog.log("COLLECT", "manual", "ok", sources=len(results), new=new_total,
                   failed=failed, dur=f"{time.monotonic() - t0:.1f}s")
        return {"sources": len(results), "imported_count": new_total,
                "failed_sources": failed, "results": results}

    def _source_signals(self) -> dict[str, Any] | None:
        if not self.taste_provider:
            return None
        ctx = self.taste_provider()
        signals = ctx.get("source_signals") if isinstance(ctx, dict) else None
        return signals if isinstance(signals, dict) else None

    def recommend(self, profile: dict[str, Any]) -> dict[str, Any]:
        policy = self._policy()["value"]
        existing = {s["url"] for s in self.sources.list()}
        return recommend_sources_for_profile(
            self.models, profile, existing_urls=existing,
            model_uid=policy["collection"]["model_uid"], review_focus=self._review_focus(policy),
            source_signals=self._source_signals(),
        )

    def dismiss_recommendations(self, keep_urls: list[str] | None = None) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            row = db.execute("SELECT lease_until,result_json FROM discovery_jobs WHERE stage='recommend'").fetchone()
            if row is None:
                return {"dismissed": 0}
            if row["lease_until"] and row["lease_until"] > _now():
                raise WorkspaceError("自动推荐仍在运行，完成后再放弃候选", 409)
            result = json.loads(row["result_json"] or "{}")
            sources = result.get("sources") or []
            keep = set(keep_urls or [])
            retained = [source for source in sources if source.get("url") in keep]
            for source in retained:
                source["selected"] = True
            result["dismissed_count"] = int(result.get("dismissed_count") or 0) + len(sources) - len(retained)
            result["sources"] = retained
            db.execute("UPDATE discovery_jobs SET result_json=? WHERE stage='recommend'", (_json(result),))
            return {"dismissed": len(sources) - len(retained), "retained": len(retained)}

    def _review_focus(self, policy: dict[str, Any]) -> list[dict[str, Any]]:
        if self.sleep_review is None or not policy["sleep"]["enabled"]:
            return []
        today = datetime.now(ZoneInfo(policy["timezone"])).date().isoformat()
        return self.sleep_review.source_focus(today)

    def recommend_due(self, profile: dict[str, Any]) -> None:
        config = self._policy()
        stage = config["value"]["collection"]
        auto_recommend = (
            stage["auto_recommend"]
            if isinstance(stage.get("auto_recommend"), bool)
            else bool(stage.get("model_uid"))
        )
        if not stage["enabled"] or not (stage["time"] and auto_recommend):
            return
        slot = _daily_slot(stage["time"], config["value"]["timezone"])
        if slot:
            active = (self.profile_provider() if self.profile_provider else None) or {}
            def recommend(_token: str, started_at: str) -> dict[str, Any]:
                current_profile = active.get("profile", profile)
                result = recommend_sources_for_profile(
                    self.models,
                    {key: current_profile[key] for key in ("domains", "languages", "depth", "discovery_directions")
                     if key in current_profile},
                    existing_urls={s["url"] for s in self.sources.list()},
                    model_uid=stage.get("model_uid", ""),
                    review_focus=self._review_focus(config["value"]),
                    source_signals=self._source_signals(),
                )
                return {**result, "generated_at": started_at, "profile_revision_id": active.get("revision_id")}

            self._run("recommend", slot, config["revision_id"], recommend)

    def screen_due(self) -> None:
        """定时入口：只在每日定时点触发一轮，不再因新候选到达而自动启动。
        定时任务自己留下的续跑计划（未跑完的积压）仍按 next_attempt_at 接续，手动触发不受此限制。"""
        config = self._policy()
        stage = config["value"]["screening"]
        if not stage["enabled"]:
            return
        daily_slot = _daily_slot(stage["time"], config["value"]["timezone"])
        if not daily_slot:
            return
        self._run(
            "screening", daily_slot, config["revision_id"],
            lambda token, started_at: self._process(stage, token, started_at),
        )

    def process_now(self) -> dict[str, Any]:
        config = self._policy()
        stage = config["value"]["screening"]
        # 手动执行与自动处理使用相同 stage/token；不修改用户开关。
        return self._run("screening", _now(), config["revision_id"],
                         lambda token, started: self._process(stage, token, started), manual=True)

    def _run(
        self, stage: str, slot: str, revision: str, work: Callable[[str, str], dict[str, Any]],
        *, manual: bool = False,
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
            scope = {}
            if stage == "screening":
                scope = {"processor_version": BRIEF_VERSION, "output_language": read_output_language(db)["language"],
                         "discovery_revision": revision}
                if old:
                    previous = json.loads(old["result_json"])
                    if any(previous.get(key) != value for key, value in scope.items()):
                        old = None
            same_day = bool(old and old["started_at"][:10] == started[:10])
            attempts = 0 if manual else (old["attempts"] if same_day else 0)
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
            db.execute("""INSERT INTO discovery_jobs(stage,slot_at,token,started_at,lease_until,attempts,result_json)
                VALUES(?,?,?,?,?,?,?) ON CONFLICT(stage) DO UPDATE SET slot_at=excluded.slot_at,
                token=excluded.token,started_at=excluded.started_at,lease_until=excluded.lease_until,
                attempts=excluded.attempts,finished_at=NULL,error=NULL,next_attempt_at=NULL,result_json=excluded.result_json""",
                (stage, slot, token, started, lease, attempts + 1, _json(scope)))
        result, error = {}, None
        try:
            result = work(token, started)
            error = result.get("error")
        except BudgetExhausted:
            result = {"budget_exhausted": True, "has_more": True}
        except WorkspaceError as exc:
            error = "模型请求失败，请检查模型连接与额度" if str(exc).startswith("模型请求失败") else str(exc)[:400]
        except Exception:
            LOGGER.exception("发现任务 %s 失败", stage)
            error = "发现任务执行失败，请检查模型连接或本机服务日志"
        finished = _now()
        retry = None
        if (error and attempts + 1 < limits["job_attempts"]) or (not error and result.get("has_more")):
            delay = backoff_minutes(limits, "job", attempts) if error else limits["continuation_minutes"]
            retry = (datetime.fromisoformat(finished) + timedelta(minutes=delay)).isoformat(timespec="microseconds")
            if not error and result.get("next_material_retry_at"):
                retry = max(retry, result["next_material_retry_at"])
        result = {"processed": 0, "generated": 0, "filtered": 0, "missing_excerpt": 0,
                  "supplemented": 0, "failed": int(error is not None), **scope, **result,
                  "started": True, "running": False, "error": error, "retry_at": retry, "attempts": attempts + 1}
        with self.workspace.connection(write=True) as db:
            changed = db.execute("""UPDATE discovery_jobs SET lease_until=NULL,finished_at=?,error=?,
                result_json=?,next_attempt_at=?,attempts=? WHERE stage=? AND token=?""",
                (finished, error, _json(result), retry, attempts + 1 if error else 0, stage, token)).rowcount
        if not changed:
            return {"started": True, "running": False, "processed": 0, "error": "lease_lost", "interrupted": True}
        return result

    def _screening_model(self, stage: dict[str, Any]) -> str:
        if stage["model_uid"] or not stage.get("use_default_model", True):
            return stage["model_uid"]
        pool = self.models.get_model_pool()
        # 已配置「发现筛选」应用模型池时交给池路由：分片并发按池轮询分发并自动切换故障模型。
        if (pool.get("apps") or {}).get("screening"):
            return ""
        enabled = {m["uid"]: m for m in pool["models"] if m.get("enabled")}
        chosen = enabled.get(pool.get("active_model_uid")) or next(iter(enabled.values()), None)
        return chosen["uid"] if chosen and chosen.get("api_key_configured") else ""

    def _filter_release_noise(self, token: str, cutoff: str) -> int:
        now = _now()
        with self.workspace.connection(write=True) as db:
            releases = db.execute(
                """SELECT c.id,c.title,c.url,c.excerpt,c.material_revision FROM feed_candidates c
                   JOIN feed_sources s ON s.id=c.source_id
                   LEFT JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                   WHERE s.adapter='git_releases' AND s.status<>'paused' AND c.seen_at<=?
                     AND (f.decision IS NULL OR f.decision='selected')
                     AND EXISTS(SELECT 1 FROM discovery_jobs WHERE stage='screening' AND token=? AND lease_until>?)""",
                (cutoff, token, now),
            )
            rejected = [
                (r["id"], reason, now, r["material_revision"]) for r in releases
                if (reason := release_noise_reason(r["url"], r["excerpt"], r["title"]))
            ]
            db.executemany(
                """INSERT INTO discovery_screenings
                   (candidate_id,decision,reason,model_uid,screened_at,material_revision,brief_json)
                   VALUES (?,'filtered',?,'',?,?,NULL) ON CONFLICT(candidate_id) DO UPDATE SET
                   decision=excluded.decision,reason=excluded.reason,model_uid='',screened_at=excluded.screened_at,
                   material_revision=excluded.material_revision,brief_json=NULL""",
                rejected,
            )
        return len(rejected)

    def _process(self, stage: dict[str, Any], token: str, cutoff: str) -> dict[str, Any]:
        with self.workspace.connection() as db:
            language = read_output_language(db)["language"]
        release_count = self._filter_release_noise(token, cutoff)
        model_uid = self._screening_model(stage)
        first = self._screen_pending(stage, model_uid, language, token, cutoff)
        if first.get("interrupted"):
            return {**first, "processed": first["processed"] + release_count, "filtered": first["filtered"] + release_count,
                    "supplemented": 0, "failed": int(bool(first.get("error"))), "has_more": True}
        supplemented = self.excerpts.supplement(token, stage=stage)
        second = (self._screen_pending(stage, model_uid, language, token, cutoff, limit=max(0, stage["round_limit"] - first.get("evaluated", first["processed"])))
                  if supplemented["supplemented"] and not (first.get("error") or first.get("budget_exhausted"))
                  else dict.fromkeys(("processed", "generated", "filtered"), 0))
        if release_count and (first["generated"] + second["generated"]) == 0:
            for hook in self._after_screen_hooks:
                try:
                    hook()
                except Exception:
                    LOGGER.exception("发现后处理 hook 执行失败")
        active = (self.profile_provider() if self.profile_provider else None) or {}
        with self.workspace.connection() as db:
            missing = db.execute("SELECT COUNT(*) FROM feed_candidates c LEFT JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision WHERE c.excerpt='' AND (f.decision IS NULL OR f.decision<>'filtered')").fetchone()[0]
            pending = db.execute(f"""SELECT COUNT(*) FROM feed_candidates c JOIN feed_sources s ON s.id=c.source_id
                LEFT JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                WHERE s.status<>'paused' AND c.excerpt<>'' AND {SCREENING_PENDING_SQL}""",
                {"language": language, "profile_revision": active.get("revision_id")}).fetchone()[0]
            now = _now()
            retry_row = db.execute("SELECT COUNT(*),MIN(COALESCE(a.next_attempt_at,?)) FROM feed_candidates c JOIN feed_sources s ON s.id=c.source_id LEFT JOIN discovery_excerpt_attempts a ON a.candidate_id=c.id LEFT JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision WHERE c.excerpt='' AND s.status<>'paused' AND COALESCE(a.attempts,0)<? AND (f.decision IS NULL OR f.decision<>'filtered')", (now, stage["excerpt_attempts"])).fetchone()
            retryable, material_retry = retry_row
            retryable = retryable if stage["excerpt_limit"] else 0
            budget = budget_usage(db, now[:10], "feed")
            if budget["used"] >= budget["cap"] and retryable:
                material_retry = (datetime.fromisoformat(now) + timedelta(minutes=stage["continuation_minutes"])).isoformat(timespec="microseconds")
        actionable = pending and (model_uid or first.get("evaluated", first["processed"]) + second.get("evaluated", second["processed"]) >= stage["round_limit"])
        return {"processed": first["processed"] + second["processed"] + release_count,
                "generated": first["generated"] + second["generated"],
                "filtered": first["filtered"] + second["filtered"] + release_count,
                "missing_excerpt": missing, **supplemented,
                "failed": supplemented["failed"] + int(bool(first.get("error") or second.get("error"))),
                "error": first.get("error") or second.get("error"),
                "has_more": bool(actionable or retryable), "next_material_retry_at": material_retry if not actionable else None,
                "waiting_for_model": bool(pending and not model_uid), "model_uid": model_uid,
                "budget_exhausted": bool(first.get("budget_exhausted") or second.get("budget_exhausted"))}

    def _screen_pending(self, stage: dict[str, Any], model_uid: str, language: str, token: str, cutoff: str, *, limit: int | None = None) -> dict[str, Any]:
        limit = stage["round_limit"] if limit is None else limit
        active = (self.profile_provider() if self.profile_provider else None) or {}
        profile_revision = active.get("revision_id")
        policy_record = self.models.get_domain_prompts()
        domain_anchors: dict[str, list[str]] = {}
        for focus in self._review_focus(self._policy()["value"]):
            if focus.get("query"):
                domain_anchors.setdefault(domain_key(focus["domain"]), []).append(focus["query"])
        use_model = bool(stage.get("use_default_model", True) or stage.get("model_uid"))
        batch_size = stage["model_batch_size"] if use_model else limit
        processed = generated = filtered = evaluated = 0
        invalid_briefs = False
        interrupted = False
        cursor = ("", "", "")
        # 尚未尝试的线索排在前面，失败条目按上次尝试时间轮转。
        attempt_order = "CASE WHEN f.brief_json IS NULL AND f.model_uid<>'' THEN f.screened_at ELSE '' END"
        while evaluated < limit:
            now = _now()
            with self.workspace.connection(write=True) as db:
                if read_output_language(db)["language"] != language or self._read(db)["value"]["screening"] != stage:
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
                                  s.domain,s.adapter,s.title AS source_title,
                                  {attempt_order} AS previous_attempt
                           FROM feed_candidates c JOIN feed_sources s ON s.id=c.source_id
                           LEFT JOIN discovery_screenings f
                               ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                           WHERE {SCREENING_PENDING_SQL} AND s.status<>'paused' AND c.excerpt<>'' AND c.seen_at<=:cutoff
                       )
                       SELECT * FROM pending WHERE previous_attempt<:cutoff
                         AND (previous_attempt,seen_at,id)>(:attempt,:seen,:id)
                       ORDER BY previous_attempt,seen_at,id LIMIT :limit""",
                    {"language": language, "profile_revision": profile_revision,
                     "cutoff": cutoff, "attempt": cursor[0], "seen": cursor[1], "id": cursor[2],
                     "limit": min(batch_size, limit - evaluated)},
                ).fetchall()
                existing_selected_tokens: list[set[str]] = []
                if rows:
                    recent_cutoff = (datetime.fromisoformat(now) - timedelta(days=stage["dedup_days"])).isoformat(timespec="microseconds")
                    for sel_row in db.execute(
                        """SELECT c.title FROM discovery_screenings f
                           JOIN feed_candidates c ON c.id=f.candidate_id
                           WHERE f.decision='selected' AND f.screened_at>=?
                           ORDER BY f.screened_at DESC LIMIT ?""",
                        (recent_cutoff, stage["dedup_reference_limit"]),
                    ).fetchall():
                        toks = _norm_title_tokens(sel_row["title"])
                        if len(toks) >= 3:
                            existing_selected_tokens.append(toks)
            if not rows:
                break
            batch_rows: list[Any] = []
            dedup_rejected: list[Any] = []
            seen_batch_tokens: list[set[str]] = list(existing_selected_tokens)
            for row in rows:
                toks = _norm_title_tokens(row["title"])
                policy = policy_for(policy_record, row["domain"]).get("policy") or {}
                dedup_threshold = float(policy.get("dedup_threshold", 0.78))
                is_dup = len(toks) >= 3 and any(_title_jaccard(toks, prev_toks) >= dedup_threshold for prev_toks in seen_batch_tokens)
                if is_dup:
                    dedup_rejected.append(row)
                else:
                    if len(toks) >= 3:
                        seen_batch_tokens.append(toks)
                    batch_rows.append(row)

            if dedup_rejected:
                dedup_at = _now()
                with self.workspace.connection(write=True) as db:
                    for drow in dedup_rejected:
                        changed = db.execute(
                            """INSERT INTO discovery_screenings
                               (candidate_id,decision,reason,model_uid,screened_at,material_revision,brief_json,score_json,cluster_key)
                               SELECT c.id,'filtered','与近期已入选线索高度重复（送模前去重）','',?,c.material_revision,NULL,NULL,NULL
                               FROM feed_candidates c JOIN discovery_jobs j ON j.stage='screening' AND j.token=?
                               WHERE c.id=? AND c.material_revision=? AND j.lease_until>?
                               ON CONFLICT(candidate_id) DO UPDATE SET
                               decision='filtered',reason=excluded.reason,model_uid='',screened_at=excluded.screened_at,
                               material_revision=excluded.material_revision,brief_json=NULL,score_json=NULL,cluster_key=NULL""",
                            (dedup_at, token, drow["id"], drow["material_revision"], dedup_at),
                        ).rowcount
                        if changed:
                            processed += 1
                            filtered += 1
            if not batch_rows:
                evaluated += len(rows)
                cursor = (rows[-1]["previous_attempt"], rows[-1]["seen_at"], rows[-1]["id"])
                continue
            try:
                taste_context = self.taste_provider() if self.taste_provider else None
                decisions = preprocess_batch(
                    self.models,
                    batch_rows,
                    policy_record["value"],
                    model_uid,
                    language,
                    taste_context=taste_context,
                    use_model=use_model,
                    discovery_profile=active.get("profile"),
                    policy_record=policy_record,
                    domain_anchors=domain_anchors,
                )
            except WorkspaceError as exc:
                if isinstance(exc, BudgetExhausted) and exc.kind == "model":
                    return {"processed": processed, "generated": generated, "filtered": filtered,
                            "model_uid": model_uid, "evaluated": evaluated, "budget_exhausted": True}
                return {"processed": processed, "generated": generated, "filtered": filtered,
                        "model_uid": model_uid, "evaluated": evaluated + len(rows), "error": str(exc)[:400]}

            finished = _now()
            with self.workspace.connection(write=True) as db:
                if read_output_language(db)["language"] != language or self._read(db)["value"]["screening"] != stage:
                    return {"processed": processed, "generated": generated, "filtered": filtered, "model_uid": model_uid, "interrupted": True}
                if self.profile_provider:
                    current = db.execute("SELECT revision_id FROM profile_active WHERE id=1").fetchone()
                    if (current[0] if current else None) != profile_revision:
                        return {"processed": processed, "generated": generated, "filtered": filtered, "model_uid": model_uid, "interrupted": True}
                written = 0
                for row, entry in zip(batch_rows, decisions, strict=True):
                    needs_retry = entry.decision == "selected" and entry.brief is None
                    if needs_retry and not entry.model_uid:
                        continue
                    score_json = (
                        _json(
                            {
                                "relevance": entry.brief.relevance,
                                "novelty": entry.brief.novelty,
                                "depth": entry.brief.depth,
                                "signal_type": entry.brief.signal_type,
                                "why_you": entry.brief.why_you,
                                "metrics": list(entry.brief.metrics),
                                "evidence_level": entry.brief.evidence_level,
                                "topic_branch": entry.brief.topic_branch,
                                "knowledge_delta": entry.brief.knowledge_delta,
                            }
                        )
                        if entry.brief
                        else None
                    )
                    cluster_key = entry.brief.cluster_key if entry.brief else None
                    changed = db.execute(
                        f"""INSERT INTO discovery_screenings
                           (candidate_id,decision,reason,model_uid,screened_at,material_revision,brief_json,score_json,cluster_key,profile_revision_id)
                       SELECT c.id,?,?,?,?,c.material_revision,?,?,?,? FROM feed_candidates c
                       JOIN discovery_jobs j ON j.stage='screening' AND j.token=?
                       WHERE c.id=? AND c.seen_at=? AND c.material_revision=? AND j.lease_until>?
                         AND EXISTS(SELECT 1 FROM feed_sources s WHERE s.id=c.source_id AND s.status<>'paused')
                       ON CONFLICT(candidate_id) DO UPDATE SET
                           decision=excluded.decision,reason=excluded.reason,model_uid=excluded.model_uid,
                           screened_at=excluded.screened_at,material_revision=excluded.material_revision,
                           brief_json=excluded.brief_json,score_json=excluded.score_json,cluster_key=excluded.cluster_key,
                           profile_revision_id=excluded.profile_revision_id
                       WHERE discovery_screenings.material_revision IS NOT excluded.material_revision
                          OR discovery_screenings.decision='selected'
                          OR (discovery_screenings.reason='{PROFILE_EXCLUDED_REASON}'
                              AND discovery_screenings.profile_revision_id IS NOT excluded.profile_revision_id)""",
                    (
                        entry.decision, entry.reason, entry.model_uid, finished,
                        _json(asdict(entry.brief)) if entry.brief else None,
                        score_json, cluster_key, profile_revision,
                        token, row["id"], row["seen_at"], row["material_revision"], finished,
                    ),
                    ).rowcount
                    if changed:
                        if needs_retry:
                            invalid_briefs = True
                            continue
                        written += 1
                        filtered += int(entry.decision == "filtered")
                        generated += int(entry.decision != "filtered")
            processed += written
            evaluated += len(rows) if use_model else written
            cursor = (rows[-1]["previous_attempt"], rows[-1]["seen_at"], rows[-1]["id"])
        if generated > 0 or filtered > 0:
            for hook in self._after_screen_hooks:
                try:
                    hook()
                except Exception:
                    LOGGER.exception("发现后处理 hook 执行失败")
        return {"processed": processed, "generated": generated, "filtered": filtered, "model_uid": model_uid,
                "interrupted": interrupted, "evaluated": evaluated,
                "error": "模型输出未通过标题和摘要校验，相关线索仍待预处理" if invalid_briefs and not processed else None}

    def rescreen_recent(self, *, days: int = 14, include_unscored: bool = True) -> dict[str, Any]:
        """清理近期未收录智库的旧筛查记录，按最新高级降噪引擎重新筛选并刷新今日简报。"""
        safe_days = min(max(int(days), 1), 60)
        cutoff = (datetime.fromisoformat(_now()) - timedelta(days=safe_days)).isoformat(timespec="microseconds")
        with self.workspace.connection(write=True) as db:
            has_clusters = bool(
                db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='signal_clusters'").fetchone()
            )
            kept_clause = (
                "AND candidate_id NOT IN (SELECT m.candidate_id FROM signal_cluster_members m JOIN signal_clusters sc ON sc.id=m.cluster_id WHERE sc.kept_item_id IS NOT NULL)"
                if has_clusters
                else ""
            )
            unscored_cond = "OR score_json IS NULL" if include_unscored else ""
            if has_clusters:
                stale_candidates = [
                    r[0]
                    for r in db.execute(
                        f"""SELECT candidate_id FROM discovery_screenings
                            WHERE (screened_at>=? {unscored_cond}) {kept_clause}""",
                        (cutoff,),
                    ).fetchall()
                ]
                if stale_candidates:
                    ph = ",".join("?" for _ in stale_candidates)
                    has_feedback = bool(
                        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='feedback_records'").fetchone()
                    )
                    fb_guard = (
                        "AND NOT EXISTS (SELECT 1 FROM feedback_records fr WHERE fr.target_type='signal_cluster' AND fr.target_id=sc.id)"
                        if has_feedback
                        else ""
                    )
                    db.execute(
                        f"""DELETE FROM signal_clusters
                            WHERE id IN (
                                SELECT sc.id FROM signal_clusters sc
                                JOIN signal_cluster_members m ON m.cluster_id=sc.id
                                WHERE m.is_primary=1 AND m.candidate_id IN ({ph})
                                  AND sc.kept_item_id IS NULL AND sc.dismissed=0 {fb_guard}
                            )""",
                        stale_candidates,
                    )
            cleared = db.execute(
                f"""DELETE FROM discovery_screenings
                    WHERE (screened_at>=? {unscored_cond})
                      {kept_clause}""",
                (cutoff,),
            ).rowcount
            db.execute("DELETE FROM discovery_jobs WHERE stage='screening'")
        result = self.process_now()
        for hook in self._after_screen_hooks:
            try:
                hook()
            except Exception:
                LOGGER.exception("重筛后处理 hook 执行失败")
        return {**result, "cleared_previous": cleared}

    def candidates(
        self, *, status: str, domain: str, source_id: str, offset: int, day: str = "", query: str = "", date_range: str = ""
    ) -> dict[str, Any]:
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            return read_intelligence_feed(
                db, zone=self._read(db)["value"]["timezone"], status=status,
                domain=domain, source_id=source_id, day=day, query=query, offset=offset, date_range=date_range,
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
