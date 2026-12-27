"""IM 多通道协调中心：统一调度插件生命周期、公共线程池、运行时状态与 QR 授权流。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import logging
import threading
from typing import Any, Callable

from mica.channels.engine import ChannelEngine
from mica.channels.protocol import (
    ActionResult,
    ChannelPlugin,
    InboundAction,
    InboundMessage,
    QrLoginState,
)
from mica.channels.ops import discover_host_services, get_ops_policy, update_ops_policy
from mica.channels.push import ChannelPushScheduler, get_push_policy, update_push_policy
from mica.channels.registry import discover_plugins
from mica.channels.store import ChannelStore
from mica.knowledge.workspace import WorkspaceError, _now

LOGGER = logging.getLogger(__name__)


@dataclass
class _RuntimeMetrics:
    running: bool = False
    connected: bool = False
    started_at: str = ""
    last_event_at: str = ""
    last_error: str = ""
    last_rejected: dict[str, str] | None = None


class ChannelHub:
    def __init__(self, app_state: Any):
        self.app_state = app_state
        self.store = ChannelStore(app_state.workspace, app_state.settings)
        self.engine = ChannelEngine(app_state, self.store, self)
        self.push = ChannelPushScheduler(app_state, self.store, self.engine, self)
        self._lock = threading.Lock()
        self._executor: ThreadPoolExecutor | None = None
        self._plugins: dict[str, ChannelPlugin] = {}
        self._metrics: dict[str, _RuntimeMetrics] = {}

    def open(self) -> None:
        self.store.open()
        self._plugins = discover_plugins()
        for cid, plugin in self._plugins.items():
            self._metrics[cid] = _RuntimeMetrics()
            plugin.bind(self)

    def start(self) -> None:
        with self._lock:
            if self._executor is None:
                self._executor = ThreadPoolExecutor(max_workers=6, thread_name_prefix="mica-channel")
        for cid, plugin in self._plugins.items():
            self._start_plugin(cid, plugin)

    def _start_plugin(self, channel_id: str, plugin: ChannelPlugin) -> None:
        cfg = self.store.get_public_config(plugin.manifest)
        m = self._metrics[channel_id]
        if not cfg.get("enabled"):
            m.running = False
            m.connected = False
            return
        m.started_at = _now()
        m.last_error = ""
        m.running = True
        try:
            plugin.start()
        except Exception as exc:
            m.running = False
            m.connected = False
            m.last_error = f"{type(exc).__name__}: {exc}"[:200]
            LOGGER.warning("通道 %s 启动失败：%s", channel_id, m.last_error)

    def stop(self) -> None:
        for cid, plugin in self._plugins.items():
            try:
                plugin.stop()
            except Exception as exc:
                LOGGER.warning("停止通道 %s 失败：%s", cid, exc)
            m = self._metrics.get(cid)
            if m is not None:
                m.running = False
                m.connected = False
        with self._lock:
            executor = self._executor
            self._executor = None
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)

    def restart_channel(self, channel_id: str) -> dict[str, Any]:
        plugin = self._require_plugin(channel_id)
        try:
            plugin.stop()
        except Exception:
            pass
        m = self._metrics[channel_id]
        m.running = False
        m.connected = False
        with self._lock:
            if self._executor is None:
                self._executor = ThreadPoolExecutor(max_workers=6, thread_name_prefix="mica-channel")
        self._start_plugin(channel_id, plugin)
        return self.channel_status(channel_id)

    def get_plugin(self, channel_id: str) -> ChannelPlugin | None:
        return self._plugins.get(channel_id)

    def _require_plugin(self, channel_id: str) -> ChannelPlugin:
        plugin = self._plugins.get(channel_id)
        if plugin is None:
            raise WorkspaceError(f"未注册的 IM 通道：{channel_id}", 404)
        return plugin

    # ---------- ChannelRuntime 实现 ----------

    def submit(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        with self._lock:
            if self._executor is None:
                self._executor = ThreadPoolExecutor(max_workers=6, thread_name_prefix="mica-channel")
            executor = self._executor

        def _runner() -> None:
            try:
                fn(*args, **kwargs)
            except Exception:
                LOGGER.exception("IM 通道后台任务执行异常")

        executor.submit(_runner)

    def get_config(self, channel_id: str) -> dict[str, Any]:
        plugin = self._require_plugin(channel_id)
        return self.store.get_public_config(plugin.manifest)

    def get_config_raw(self, channel_id: str) -> dict[str, Any]:
        plugin = self._require_plugin(channel_id)
        return self.store.get_config_raw(channel_id, plugin.manifest.default_config)

    def get_secret(self, channel_id: str, field_name: str) -> str:
        return self.store.get_secret(channel_id, field_name)

    def save_config_raw(self, channel_id: str, config: dict[str, Any]) -> None:
        self.store.save_config_raw(channel_id, config)

    def save_secret(self, channel_id: str, field_name: str, value: str) -> None:
        self.store.save_secret(channel_id, field_name, value)

    def claim_event(self, channel_id: str, event_id: str) -> bool:
        return self.store.claim_event(channel_id, event_id)

    def save_message_context(
        self,
        channel_id: str,
        *,
        message_id: str,
        root_id: str,
        peer_id: str,
        target_type: str,
        target_id: str,
        visibility: str,
        title: str = "",
    ) -> None:
        self.store.save_message_context(
            channel_id,
            message_id=message_id,
            root_id=root_id,
            peer_id=peer_id,
            target_type=target_type,
            target_id=target_id,
            visibility=visibility,
            title=title,
        )

    def lookup_message_context(self, channel_id: str, message_id: str) -> dict[str, Any] | None:
        return self.store.lookup_message_context(channel_id, message_id)

    def get_peer_state(self, channel_id: str, peer_id: str) -> dict[str, Any]:
        return self.store.get_peer_state(channel_id, peer_id)

    def save_peer_state(self, channel_id: str, peer_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        return self.store.save_peer_state(channel_id, peer_id, patch)

    def record_rejected(self, channel_id: str, *, peer_id: str, chat_type: str) -> None:
        m = self._metrics.get(channel_id)
        if m is not None:
            m.last_rejected = {"peer_id": peer_id, "chat_type": chat_type, "at": _now()}

    def touch_event(self, channel_id: str) -> None:
        m = self._metrics.get(channel_id)
        if m is not None:
            m.last_event_at = _now()

    def set_connection_state(self, channel_id: str, *, connected: bool, error: str = "") -> None:
        m = self._metrics.get(channel_id)
        if m is not None:
            m.connected = connected
            if error or connected:
                m.last_error = "" if connected else error[:200]

    def on_message(self, msg: InboundMessage) -> None:
        self.engine.handle_message(msg)

    def on_action(self, act: InboundAction) -> ActionResult:
        return self.engine.handle_action(act)

    # ---------- HTTP / 外部调用统一接口 ----------

    def channel_status(self, channel_id: str) -> dict[str, Any]:
        plugin = self._require_plugin(channel_id)
        cfg = self.store.get_public_config(plugin.manifest)
        m = self._metrics.get(channel_id) or _RuntimeMetrics()
        extra = plugin.status() if hasattr(plugin, "status") else {}
        return {
            "channel_id": channel_id,
            "enabled": bool(cfg.get("enabled")),
            "running": bool(extra.get("running", m.running)),
            "connected": bool(extra.get("connected", m.connected)),
            "configured": bool(extra.get("configured", True)),
            "allowed_peers": list(cfg.get("allowed_peers") or []),
            "dm_only": bool(cfg.get("dm_only", True)),
            "started_at": m.started_at,
            "last_event_at": m.last_event_at,
            "last_error": str(extra.get("last_error") or m.last_error or ""),
            "last_rejected": m.last_rejected,
            **{k: v for k, v in extra.items() if k not in ("running", "connected", "configured", "last_error")},
        }

    @staticmethod
    def is_channel_ready(detail: dict[str, Any]) -> bool:
        cfg = detail.get("config") or {}
        st = detail.get("status") or {}
        return bool(cfg.get("enabled") and (cfg.get("allowed_peers") or st.get("running")))

    def get_channel_detail(self, channel_id: str) -> dict[str, Any]:
        plugin = self._require_plugin(channel_id)
        detail = {
            "manifest": plugin.manifest.to_dict(),
            "config": self.store.get_public_config(plugin.manifest),
            "status": self.channel_status(channel_id),
        }
        detail["ready"] = self.is_channel_ready(detail)
        return detail

    def list_channels(self) -> list[dict[str, Any]]:
        return [self.get_channel_detail(cid) for cid in self._plugins]

    def ready_channel_ids(self) -> list[str]:
        return [c["manifest"]["id"] for c in self.list_channels() if self.is_channel_ready(c)]

    def update_channel(self, channel_id: str, body: dict[str, Any]) -> dict[str, Any]:
        if "revision_id" not in body:
            raise WorkspaceError("缺少通道配置版本，请刷新后重试", 409)
        plugin = self._require_plugin(channel_id)
        cfg = self.store.update_config(
            plugin.manifest,
            body,
            validator=plugin.validate_config,
        )
        status = self.restart_channel(channel_id)
        return {
            "manifest": plugin.manifest.to_dict(),
            "config": cfg,
            "status": status,
        }

    def allow_peer(self, channel_id: str, peer_id: str) -> dict[str, Any]:
        plugin = self._require_plugin(channel_id)
        cfg = self.store.allow_peer(
            plugin.manifest,
            peer_id,
            validator=plugin.validate_config,
        )
        status = self.channel_status(channel_id)
        return {
            "manifest": plugin.manifest.to_dict(),
            "config": cfg,
            "status": status,
        }

    def send_test(self, channel_id: str, peer_id: str | None = None) -> dict[str, Any]:
        plugin = self._require_plugin(channel_id)
        return self.engine.send_test(plugin, peer_id)

    def push_today(self, channel_id: str, peer_id: str | None = None) -> dict[str, Any]:
        plugin = self._require_plugin(channel_id)
        return self.engine.push_today(plugin, peer_id)

    def push_markdown(
        self,
        channel_id: str,
        text: str,
        *,
        peer_id: str | None = None,
        kind: str = "topic_brief",
        ref_id: str = "",
        title: str = "",
        subtitle: str = "",
        tag: str = "",
    ) -> dict[str, Any]:
        plugin = self._require_plugin(channel_id)
        return self.engine.push_markdown(
            plugin, text, peer_id=peer_id, kind=kind, ref_id=ref_id, title=title, subtitle=subtitle, tag=tag
        )

    def start_qr_login(self, channel_id: str) -> dict[str, Any]:
        plugin = self._require_plugin(channel_id)
        if not plugin.manifest.capabilities.qr_login or not hasattr(plugin, "start_qr_login"):
            raise WorkspaceError(f"通道 {plugin.manifest.name} 不支持扫码登录", 400)
        res: QrLoginState = plugin.start_qr_login()
        return res.to_dict()

    def poll_qr_login(self, channel_id: str, qr_id: str) -> dict[str, Any]:
        plugin = self._require_plugin(channel_id)
        if not plugin.manifest.capabilities.qr_login or not hasattr(plugin, "poll_qr_login"):
            raise WorkspaceError(f"通道 {plugin.manifest.name} 不支持扫码登录", 400)
        res: QrLoginState = plugin.poll_qr_login(qr_id)
        if res.status == "confirmed":
            status = self.restart_channel(channel_id)
            out = res.to_dict()
            out["channel"] = {
                "manifest": plugin.manifest.to_dict(),
                "config": self.store.get_public_config(plugin.manifest),
                "status": status,
            }
            return out
        return res.to_dict()

    def get_push_policy(self) -> dict[str, Any]:
        return get_push_policy(self.app_state.workspace)

    def update_push_policy(self, body: dict[str, Any]) -> dict[str, Any]:
        return update_push_policy(self.app_state.workspace, body)

    def run_push_tick(self, *, force: bool = False) -> dict[str, Any]:
        return self.push.run_tick(force=force)

    def list_push_log(self, limit: int = 30) -> list[dict[str, Any]]:
        return self.store.list_delivery_log(limit=limit)

    def get_ops_policy(self) -> dict[str, Any]:
        return get_ops_policy(self.app_state.workspace)

    def update_ops_policy(self, body: dict[str, Any]) -> dict[str, Any]:
        return update_ops_policy(self.app_state.workspace, body)

    def list_discovered_services(self) -> list[dict[str, Any]]:
        return discover_host_services()
