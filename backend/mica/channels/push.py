"""IM 主动推送策略与调度器：支持每日简报、T0 高优即时信号、待审收件箱与每周趋势复盘。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import re
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mica.platform_compat import file_lock
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _json, _now

LOGGER = logging.getLogger(__name__)

PUSH_POLICY_KEY = "im_push_policy"
_HHMM_RE = re.compile(r"^\d{2}:\d{2}$")

DEFAULT_PUSH_POLICY: dict[str, Any] = {
    "enabled": True,
    "daily_time": "08:30",
    "skip_empty_daily": True,
    "t0_min_score": 8.0,
    "t0_include_conflict": True,
    "t0_daily_cap": 3,
    "inbox_time": "18:00",
    "weekly_weekday": 0,  # 0=周一 .. 6=周日
    "weekly_time": "09:00",
    "quiet_start": "22:00",
    "quiet_end": "08:00",
    "timezone": "Asia/Shanghai",
}


def _valid_hhmm(raw: Any, label: str) -> str:
    text = str(raw or "").strip()
    if not _HHMM_RE.match(text):
        raise WorkspaceError(f"{label}须为 HH:MM 格式（如 08:30）", 422)
    hh, mm = int(text[:2]), int(text[3:])
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise WorkspaceError(f"{label}超出 00:00–23:59 范围", 422)
    return text


def _tz(name: str) -> ZoneInfo | timezone:
    try:
        return ZoneInfo(name or "Asia/Shanghai")
    except (ZoneInfoNotFoundError, Exception):
        return timezone(timedelta(hours=8))


def get_push_policy(workspace: WorkspaceStore) -> dict[str, Any]:
    with workspace.connection() as db:
        row = db.execute("SELECT value FROM workspace_settings WHERE key=?", (PUSH_POLICY_KEY,)).fetchone()
    raw: dict[str, Any] = {}
    if row is not None:
        try:
            parsed = json.loads(row["value"])
            if isinstance(parsed, dict):
                raw = parsed
        except ValueError:
            pass
    merged = {**DEFAULT_PUSH_POLICY, **raw}
    return {
        "enabled": bool(merged.get("enabled", True)),
        "daily_time": str(merged.get("daily_time") or "08:30"),
        "skip_empty_daily": bool(merged.get("skip_empty_daily", True)),
        "t0_min_score": float(merged.get("t0_min_score", 8.0)),
        "t0_include_conflict": bool(merged.get("t0_include_conflict", True)),
        "t0_daily_cap": int(merged.get("t0_daily_cap", 3)),
        "inbox_time": str(merged.get("inbox_time") or "18:00"),
        "weekly_weekday": int(merged.get("weekly_weekday", 0)) % 7,
        "weekly_time": str(merged.get("weekly_time") or "09:00"),
        "quiet_start": str(merged.get("quiet_start") or "22:00"),
        "quiet_end": str(merged.get("quiet_end") or "08:00"),
        "timezone": str(merged.get("timezone") or "Asia/Shanghai"),
    }


def update_push_policy(workspace: WorkspaceStore, body: dict[str, Any]) -> dict[str, Any]:
    cur = get_push_policy(workspace)
    t0_score = body.get("t0_min_score", cur["t0_min_score"])
    if not isinstance(t0_score, (int, float)) or isinstance(t0_score, bool) or not (6.0 <= float(t0_score) <= 10.0):
        raise WorkspaceError("T0 实时触发评分阈值须在 6.0–10.0 之间", 422)
    t0_cap = body.get("t0_daily_cap", cur["t0_daily_cap"])
    if type(t0_cap) is not int or not (0 <= t0_cap <= 20):
        raise WorkspaceError("T0 每日实时推送上限须在 0–20 之间", 422)
    weekday = body.get("weekly_weekday", cur["weekly_weekday"])
    if type(weekday) is not int or not (0 <= weekday <= 6):
        raise WorkspaceError("每周复盘推送星期须在 0–6（周一至周日）之间", 422)

    tz_name = str(body.get("timezone", cur["timezone"])).strip()[:64] or "Asia/Shanghai"
    value = {
        "enabled": bool(body["enabled"]) if "enabled" in body else cur["enabled"],
        "daily_time": _valid_hhmm(body.get("daily_time", cur["daily_time"]), "每日简报时间"),
        "skip_empty_daily": bool(body["skip_empty_daily"]) if "skip_empty_daily" in body else cur["skip_empty_daily"],
        "t0_min_score": round(float(t0_score), 1),
        "t0_include_conflict": (
            bool(body["t0_include_conflict"]) if "t0_include_conflict" in body else cur["t0_include_conflict"]
        ),
        "t0_daily_cap": t0_cap,
        "inbox_time": _valid_hhmm(body.get("inbox_time", cur["inbox_time"]), "收件箱提醒时间"),
        "weekly_weekday": weekday,
        "weekly_time": _valid_hhmm(body.get("weekly_time", cur["weekly_time"]), "每周复盘时间"),
        "quiet_start": _valid_hhmm(body.get("quiet_start", cur["quiet_start"]), "安静开始时间"),
        "quiet_end": _valid_hhmm(body.get("quiet_end", cur["quiet_end"]), "安静结束时间"),
        "timezone": tz_name,
    }
    with workspace.connection(write=True) as db:
        db.execute(
            "INSERT OR REPLACE INTO workspace_settings VALUES (?,?,?,?)",
            (PUSH_POLICY_KEY, _json(value), _id(), _now()),
        )
    return get_push_policy(workspace)


def is_quiet_now(policy: dict[str, Any], now_local: datetime) -> bool:
    qs = str(policy.get("quiet_start") or "")
    qe = str(policy.get("quiet_end") or "")
    if not qs or not qe or qs == qe:
        return False
    hhmm = now_local.strftime("%H:%M")
    if qs < qe:
        return qs <= hhmm < qe
    return hhmm >= qs or hhmm < qe


class ChannelPushScheduler:
    """周期性检查并向已启用的 IM 通道白名单成员主动发送简报/高优信号/待审/周报。"""

    def __init__(self, app_state: Any, store: Any, engine: Any, hub: Any):
        self.state = app_state
        self.store = store
        self.engine = engine
        self.hub = hub

    def _build_public_weekly_text(self, iso_label: str) -> str:
        week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(timespec="microseconds")
        with self.state.workspace.connection() as db:
            rows = db.execute(
                "SELECT * FROM signal_clusters WHERE dismissed=0 AND created_at>=? ORDER BY score DESC",
                (week_ago,),
            ).fetchall()
            kept_count = sum(1 for r in rows if r["kept_item_id"])
            domain_counts: dict[str, int] = {}
            for r in rows:
                dom = str(r["domain"] or "未分类")
                domain_counts[dom] = domain_counts.get(dom, 0) + 1
            unhealthy = db.execute("SELECT COUNT(*) FROM feed_sources WHERE failures>0").fetchone()[0]

        inbox_items = self.state.inbox.list_items(limit=5).get("items") or []
        lines = [
            f"📅 Mica 每周趋势复盘（{iso_label}）",
            f"近 7 天公开信号：{len(rows)} 条 · 已锚定入库：{kept_count} 条 · 待审收件箱：{len(inbox_items)} 项",
        ]
        if domain_counts:
            top_domains = sorted(domain_counts.items(), key=lambda x: -x[1])[:5]
            lines.append("热门领域：" + " · ".join(f"{k} {v} 条" for k, v in top_domains))
        if rows:
            lines.append("")
            lines.append("高分公开信号 Top 5：")
            for idx, r in enumerate(rows[:5], start=1):
                mark = " ✅已入库" if r["kept_item_id"] else ""
                lines.append(f"{idx}. [{float(r['score']):.1f}分 | {r['domain']}] {r['title']}{mark}")
        if unhealthy:
            lines.append("")
            lines.append(f"⚠️ 有 {unhealthy} 个订阅源连续拉取异常，可在 Mica「发现 → 知识源」排查。")
        lines.append("")
        lines.append("如需交互审核，可直接回复「信息流」或「待审」。")
        return "\n".join(lines)

    def _collect_t0_candidates(self, policy: dict[str, Any]) -> list[dict[str, Any]]:
        since_24h = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(timespec="microseconds")
        with self.state.workspace.connection() as db:
            rows = db.execute(
                "SELECT * FROM signal_clusters WHERE dismissed=0 AND kept_item_id IS NULL AND created_at>=? ORDER BY score DESC LIMIT 30",
                (since_24h,),
            ).fetchall()
            if not rows:
                return []
            hydrated = self.state.briefing._hydrate_clusters(db, rows)

        min_score = float(policy.get("t0_min_score", 8.0))
        inc_conflict = bool(policy.get("t0_include_conflict", True))
        matched: list[dict[str, Any]] = []
        for sig in hydrated:
            if sig.get("user_verdict"):
                continue
            tier = str(sig.get("tier") or "")
            score = float(sig.get("score") or 0.0)
            has_conflict = bool(sig.get("conflict_summary") or sig.get("matched_probes"))
            if tier == "T0" or score >= min_score or (inc_conflict and has_conflict):
                matched.append(sig)
        return matched

    def _prepare(self, prepare: Callable[[], Any], channel_id: str, peers: list[str], kind: str, ref_id: str) -> Any:
        try:
            return prepare()
        except Exception as exc:
            for peer in peers:
                self.store.log_delivery(channel_id, peer, kind, ref_id=ref_id, status="error", error=str(exc))
            raise

    def run_tick(self, *, force: bool = False) -> dict[str, Any]:
        try:
            with file_lock(self.state.workspace.root / ".channel-push.lock", blocking=False):
                return self._run_tick(force=force)
        except BlockingIOError:
            return {"skipped": "busy", "sent": 0, "errors": 0}

    def _run_tick(self, *, force: bool) -> dict[str, Any]:
        try:
            policy = get_push_policy(self.state.workspace)
            if not policy["enabled"] and not force:
                return {"skipped": "disabled", "sent": 0, "errors": 0}

            now_local = datetime.now(_tz(policy["timezone"]))
            if not force and is_quiet_now(policy, now_local):
                return {"skipped": "quiet_hours", "sent": 0, "errors": 0}

            now_hhmm = now_local.strftime("%H:%M")
            day_str = now_local.strftime("%Y-%m-%d")
            iso_year, iso_week, _ = now_local.isocalendar()
            week_label = f"{iso_year}-W{iso_week:02d}"
            local_day_start_utc = (
                now_local.replace(hour=0, minute=0, second=0, microsecond=0)
                .astimezone(timezone.utc)
                .isoformat(timespec="microseconds")
            )

            sent = 0
            errors = 0
            t0_candidates: list[dict[str, Any]] | None = None
            today_briefing_cache: dict[str, Any] | None = None
            inbox_items_cache: list[dict[str, Any]] | None = None
            weekly_text_cache: str | None = None
            daily_sent: dict[tuple[str, str], set[str]] = {}  # 本周期随日报下发的信号簇，供 T0 即时推送去重

            for cid, plugin in self.hub._plugins.items():
                cfg = self.store.get_public_config(plugin.manifest)
                peers = list(cfg.get("allowed_peers") or [])
                if not cfg.get("enabled") or not peers:
                    continue

                limit = max(1, min(10, int(cfg.get("briefing_card_limit", 5))))

                def deliver(targets, kind, ref, text):
                    nonlocal sent, errors
                    for peer in targets:
                        try:
                            if isinstance(text, str):
                                self.engine._send_text_split(plugin, peer, text)
                            else:
                                plugin.send_card(peer, text)
                            self.store.log_delivery(cid, peer, kind, ref_id=ref, status="ok")
                            sent += 1
                        except Exception as exc:
                            errors += 1
                            self.store.log_delivery(cid, peer, kind, ref_id=ref, status="error", error=str(exc))

                # 1. 每日简报
                if cfg.get("push_daily_briefing") and (force or now_hhmm >= policy["daily_time"]):
                    daily_ref = f"day:{day_str}"
                    pending_peers = [p for p in peers if not self.store.delivery_blocked(cid, p, "auto_daily", daily_ref)]
                    if pending_peers:
                        if today_briefing_cache is None:
                            today_briefing_cache = self._prepare(self.state.briefing.today_briefing, cid, pending_peers, "auto_daily", daily_ref)
                        has_signals = bool(today_briefing_cache.get("signals"))
                        if has_signals or not policy["skip_empty_daily"]:
                            for peer in pending_peers:
                                try:
                                    # 当天已即时推送（T0）过的信号不在日报里重复下发
                                    pushed = {
                                        ref.split(":", 1)[1]
                                        for ref in self.store.list_delivery_refs_since(cid, peer, "auto_t0", local_day_start_utc)
                                        if ref.startswith("cluster:") and ":" in ref
                                    }
                                    delivered = self.engine.send_feed_batch(
                                        plugin,
                                        peer,
                                        scope="today",
                                        domain="",
                                        unrated_only=False,
                                        offset=0,
                                        limit=limit,
                                        exclude_cluster_ids=pushed,
                                    )
                                    if delivered:
                                        daily_sent[(cid, peer)] = set(delivered)
                                    self.store.log_delivery(cid, peer, "auto_daily", ref_id=daily_ref, status="ok")
                                    sent += 1
                                except Exception as exc:
                                    errors += 1
                                    self.store.log_delivery(cid, peer, "auto_daily", ref_id=daily_ref, status="error", error=str(exc))

                # 2. T0 高优即时信号
                if cfg.get("push_t0_signals") and policy["t0_daily_cap"] > 0:
                    if t0_candidates is None:
                        t0_candidates = self._collect_t0_candidates(policy)
                    for peer in peers:
                        sent_today = self.store.count_deliveries_since(cid, peer, "auto_t0", local_day_start_utc)
                        remaining = policy["t0_daily_cap"] - sent_today
                        if remaining <= 0:
                            continue
                        for sig in t0_candidates:
                            if remaining <= 0:
                                break
                            cluster_id = str(sig.get("id") or "")
                            ref_id = f"cluster:{cluster_id}"
                            # 本周期刚随日报下发的信号不再即时推送（日报在前、T0 在后，微信编号才能接续）
                            if (
                                not cluster_id
                                or cluster_id in daily_sent.get((cid, peer), ())
                                or self.store.delivery_blocked(cid, peer, "auto_t0", ref_id)
                            ):
                                continue
                            # 没有交互卡片的通道（微信）靠编号操作，即时推送的信号也要占一个编号
                            slot = self.engine.allocate_push_slot(plugin, peer)
                            view = self.engine._to_signal_view(sig, slot=slot, llm_enabled=self.engine._llm_enabled(cfg))
                            try:
                                msg_id = plugin.render_and_send_signal(peer, view)
                                target_type = "candidate" if view.candidate_id else "signal_cluster"
                                target_id = view.candidate_id or view.cluster_id
                                if msg_id and target_id:
                                    self.store.save_message_context(
                                        cid,
                                        message_id=msg_id,
                                        root_id=msg_id,
                                        peer_id=peer,
                                        target_type=target_type,
                                        target_id=target_id,
                                        visibility="public_source",
                                        title=view.title,
                                    )
                                    if slot is not None:
                                        self.engine.register_signal_slot(plugin, peer, view, slot)
                                self.store.log_delivery(cid, peer, "auto_t0", ref_id=ref_id, status="ok")
                                sent += 1
                                remaining -= 1
                            except Exception as exc:
                                errors += 1
                                self.store.log_delivery(cid, peer, "auto_t0", ref_id=ref_id, status="error", error=str(exc))
                                break

                # 3. 待审收件箱定时提醒
                if cfg.get("push_inbox_digest") and (force or now_hhmm >= policy["inbox_time"]):
                    inbox_ref = f"inbox:{day_str}"
                    pending_peers = [p for p in peers if not self.store.delivery_blocked(cid, p, "auto_inbox", inbox_ref)]
                    if pending_peers:
                        if inbox_items_cache is None:
                            inbox_items_cache = self._prepare(lambda: list(self.state.inbox.list_items(limit=5).get("items") or []), cid, pending_peers, "auto_inbox", inbox_ref)
                        if inbox_items_cache:
                            for peer in pending_peers:
                                try:
                                    self.engine.send_inbox(plugin, peer)
                                    self.store.log_delivery(cid, peer, "auto_inbox", ref_id=inbox_ref, status="ok")
                                    sent += 1
                                except Exception as exc:
                                    errors += 1
                                    self.store.log_delivery(cid, peer, "auto_inbox", ref_id=inbox_ref, status="error", error=str(exc))

                # 4. 每周趋势复盘
                if cfg.get("push_weekly_review") and (
                    force or (now_local.weekday() == policy["weekly_weekday"] and now_hhmm >= policy["weekly_time"])
                ):
                    week_ref = f"week:{week_label}"
                    pending_peers = [p for p in peers if not self.store.delivery_blocked(cid, p, "auto_weekly", week_ref)]
                    if pending_peers:
                        if weekly_text_cache is None:
                            weekly_text_cache = self._prepare(lambda: self._build_public_weekly_text(week_label), cid, pending_peers, "auto_weekly", week_ref)
                        deliver(pending_peers, "auto_weekly", week_ref, weekly_text_cache)

                if cfg.get("push_studio") and policy["enabled"] and not is_quiet_now(policy, now_local):
                    from .studio_reports import notifications
                    for ref, text in notifications(self.state, plugin.manifest.capabilities.interactive_cards):
                        deliver([p for p in peers if not self.store.delivery_blocked(cid, p, "auto_studio", ref)],
                                "auto_studio", ref, text)

            return {"ok": True, "sent": sent, "errors": errors}
        except Exception as exc:
            LOGGER.warning("IM 主动推送检查失败：%s", exc)
            return {"ok": False, "sent": 0, "errors": 1, "error": str(exc)}
