"""个人微信（Tencent iLink Bot）通道插件实现：QR 扫码授权 + 长轮询监听 + 编号槽位交互。"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from mica.channels.plugins.weixin import renderer
from mica.channels.plugins.weixin.client import FIXED_BASE_URL, ILinkClient
from mica.channels.protocol import (
    COMMON_PUSH_DEFAULTS,
    COMMON_PUSH_SCHEMA,
    BriefingHeaderView,
    ChannelCapabilities,
    ChannelManifest,
    ChannelRuntime,
    FeedNavView,
    FieldSpec,
    HelpView,
    InboundMessage,
    InboxItemView,
    QrLoginState,
    ReadingReportView,
    SignalCardView,
)
from mica.knowledge.workspace import WorkspaceError

LOGGER = logging.getLogger(__name__)

WEIXIN_MANIFEST = ChannelManifest(
    id="weixin",
    name="个人微信（Tencent iLink）",
    description="基于微信官方 ClawBot iLink 协议，直接在 Mica 内生成二维码并用个人微信扫码登录，通过 HTTP 长轮询收发消息，支持 [1]..[N] 编号指令、AI 精读与单篇追问。",
    peer_label="微信用户 ID",
    capabilities=ChannelCapabilities(
        interactive_cards=False,
        in_place_update=False,
        reply_quote=False,
        qr_login=True,
        typing_indicator=True,
        max_text_len=3200,
    ),
    config_schema=(
        FieldSpec("enabled", "启用微信长轮询", "boolean", default=False),
        FieldSpec("bot_id", "Bot ID（扫码自动获取）", "readonly", default=""),
        FieldSpec("base_url", "iLink 网关基址", "text", default=FIXED_BASE_URL, placeholder=FIXED_BASE_URL),
        FieldSpec("bot_token", "Bot Token（扫码自动保存）", "secret", default="", placeholder="扫码登录后自动安全保存在本机 secrets"),
        FieldSpec(
            "allowed_peers",
            "允许的微信用户 ID",
            "list",
            default=[],
            placeholder="扫码后自动填入本人 ilink_user_id",
            help="仅放行白名单内的个人私聊；群聊消息（含 group_id）默认严格拒收。",
        ),
        FieldSpec("dm_only", "仅允许私聊（安全红线）", "boolean", default=True),
        *COMMON_PUSH_SCHEMA,
    ),
    default_config={
        "enabled": False,
        "bot_id": "",
        "base_url": FIXED_BASE_URL,
        "allowed_peers": [],
        "dm_only": True,
        **COMMON_PUSH_DEFAULTS,
    },
)


def _extract_ilink_text(msg: dict[str, Any]) -> tuple[str, str]:
    items = msg.get("item_list") or []
    parts: list[str] = []
    has_non_text = False
    for item in items:
        if not isinstance(item, dict):
            continue
        itype = int(item.get("type") or 0)
        if itype == 1:
            txt = str((item.get("text_item") or {}).get("text") or "").strip()
            ref = item.get("ref_msg") or {}
            ref_title = str(ref.get("title") or "").strip()
            if txt:
                parts.append(f"[引用:{ref_title}] {txt}" if ref_title else txt)
        elif itype == 3:
            vtxt = str((item.get("voice_item") or {}).get("text") or "").strip()
            if vtxt:
                parts.append(vtxt)
            else:
                has_non_text = True
        else:
            has_non_text = True
    text = "\n".join(parts).strip()
    if text:
        return "text", text
    return ("media" if has_non_text else "text"), ""


class WeixinPlugin:
    manifest = WEIXIN_MANIFEST

    def __init__(self) -> None:
        self._runtime: ChannelRuntime | None = None
        self._client = ILinkClient()
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._running = False
        self._connected = False
        self._last_error = ""
        self._typing_tickets: dict[str, str] = {}

    def bind(self, runtime: ChannelRuntime) -> None:
        self._runtime = runtime

    def _rt(self) -> ChannelRuntime:
        if self._runtime is None:
            raise RuntimeError("WeixinPlugin 尚未绑定 ChannelRuntime")
        return self._runtime

    def validate_config(self, config: dict[str, Any], secrets: dict[str, str]) -> None:
        if config.get("enabled"):
            token = str(secrets.get("bot_token") or "").strip()
            if not token:
                raise WorkspaceError("请先点击「扫码连接微信」完成授权，取得 Bot Token 后再启用。", 422)
            peers = config.get("allowed_peers") or []
            if not peers:
                raise WorkspaceError("私聊安全模式下，至少须配置 1 个允许访问的微信用户 ID。", 422)

    def _creds(self) -> tuple[str, str, dict[str, Any]]:
        rt = self._rt()
        cfg = rt.get_config(self.manifest.id)
        token = rt.get_secret(self.manifest.id, "bot_token")
        base_url = str(cfg.get("base_url") or FIXED_BASE_URL).strip() or FIXED_BASE_URL
        return base_url, token, cfg

    def start_qr_login(self) -> QrLoginState:
        return self._client.start_qr_login()

    def poll_qr_login(self, qr_id: str) -> QrLoginState:
        state, creds = self._client.poll_qr_status(qr_id)
        if state.status == "confirmed" and creds:
            rt = self._rt()
            rt.save_secret(self.manifest.id, "bot_token", creds["bot_token"])
            cur = rt.get_config(self.manifest.id)
            peers = list(cur.get("allowed_peers") or [])
            uid = creds.get("user_id") or ""
            if uid and uid not in peers:
                peers.append(uid)
            next_cfg = {
                **cur,
                "enabled": True,
                "bot_id": creds.get("bot_id") or cur.get("bot_id", ""),
                "base_url": creds.get("base_url") or FIXED_BASE_URL,
                "allowed_peers": peers,
            }
            rt.save_config_raw(self.manifest.id, next_cfg)
        return state

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            _, token, cfg = self._creds()
            if not cfg.get("enabled") or not token:
                self._running = False
                self._connected = False
                return
            self._stop_event.clear()
            self._last_error = ""
            self._running = True
            self._thread = threading.Thread(
                target=self._run_loop,
                name="mica-weixin-poll",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stop_event.set()
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=4)
        with self._lock:
            self._thread = None
            self._running = False
            self._connected = False

    def status(self) -> dict[str, Any]:
        base_url, token, cfg = self._creds()
        return {
            "configured": bool(token),
            "bot_id": str(cfg.get("bot_id") or ""),
            "base_url": base_url,
            "running": bool(self._running),
            "connected": bool(self._connected),
            "last_error": self._last_error,
        }

    def _run_loop(self) -> None:
        rt = self._rt()
        bot_state = rt.get_peer_state(self.manifest.id, "__bot__")
        sync_buf = str(bot_state.get("get_updates_buf") or "")
        backoff = 1.0

        while not self._stop_event.is_set():
            base_url, token, cfg = self._creds()
            if not cfg.get("enabled") or not token:
                break
            try:
                resp = self._client.get_updates(
                    base_url=base_url,
                    token=token,
                    sync_buf=sync_buf,
                    timeout_sec=36.0,
                )
            except Exception as exc:
                self._connected = False
                self._last_error = f"长轮询异常：{exc}"[:200]
                rt.set_connection_state(self.manifest.id, connected=False, error=self._last_error)
                self._stop_event.wait(backoff)
                backoff = min(backoff * 2.0, 20.0)
                continue

            if self._stop_event.is_set():
                break

            errcode = resp.get("errcode")
            if errcode == -14:
                self._connected = False
                self._last_error = "微信登录会话已过期，请点击「扫码连接微信」重新授权。"
                rt.set_connection_state(self.manifest.id, connected=False, error=self._last_error)
                LOGGER.warning("微信长轮询会话过期 (errcode=-14)")
                break

            if (errcode and int(errcode) != 0) or (resp.get("ret") and int(resp["ret"]) != 0):
                self._connected = False
                self._last_error = str(resp.get("errmsg") or f"err={errcode or resp.get('ret')}")[:200]
                rt.set_connection_state(self.manifest.id, connected=False, error=self._last_error)
                self._stop_event.wait(backoff)
                backoff = min(backoff * 2.0, 20.0)
                continue

            backoff = 1.0
            self._connected = True
            self._last_error = ""
            rt.set_connection_state(self.manifest.id, connected=True)

            next_buf = resp.get("get_updates_buf")
            if isinstance(next_buf, str) and next_buf and next_buf != sync_buf:
                sync_buf = next_buf
                rt.save_peer_state(self.manifest.id, "__bot__", {"get_updates_buf": sync_buf})

            for msg in resp.get("msgs") or []:
                if not isinstance(msg, dict):
                    continue
                if int(msg.get("message_type") or 0) != 1:
                    continue
                peer_id = str(msg.get("from_user_id") or "").strip()
                if not peer_id:
                    continue
                group_id = str(msg.get("group_id") or "").strip()
                chat_type = "group" if group_id else "dm"
                msg_id = str(msg.get("message_id") or msg.get("seq") or "")
                msg_type, text = _extract_ilink_text(msg)
                if msg_type == "text" and not text:
                    continue
                rt.on_message(
                    InboundMessage(
                        channel_id=self.manifest.id,
                        event_id=msg_id,
                        peer_id=peer_id,
                        chat_type=chat_type,
                        message_id=msg_id,
                        msg_type=msg_type,
                        text=text,
                        context_token=str(msg.get("context_token") or ""),
                        raw=msg,
                    )
                )

        with self._lock:
            self._running = False
            self._connected = False
        rt.set_connection_state(self.manifest.id, connected=False)

    # ---------- 出站渲染与发送 ----------

    def send_typing(self, peer_id: str, *, typing: bool = True) -> None:
        base_url, token, _ = self._creds()
        if not token or not peer_id:
            return
        ctx_tok = str(self._rt().get_peer_state(self.manifest.id, peer_id).get("context_token") or "")
        ticket = self._typing_tickets.get(peer_id, "")
        if not ticket:
            try:
                ticket = self._client.get_config(
                    base_url=base_url,
                    token=token,
                    user_id=peer_id,
                    context_token=ctx_tok,
                )
                if ticket:
                    self._typing_tickets[peer_id] = ticket
            except Exception:
                return
        if ticket:
            self._client.send_typing(
                base_url=base_url,
                token=token,
                user_id=peer_id,
                typing_ticket=ticket,
                status=1 if typing else 2,
            )

    def send_text(self, peer_id: str, text: str, *, reply_to: str = "") -> str:
        base_url, token, _ = self._creds()
        if not token:
            raise WorkspaceError("个人微信尚未授权，请先扫码连接微信。", 409)
        ctx_tok = str(self._rt().get_peer_state(self.manifest.id, peer_id).get("context_token") or "")
        plain = renderer.markdown_to_plain_text(text)
        return self._client.send_text(
            base_url=base_url,
            token=token,
            to_user_id=peer_id,
            text=plain,
            context_token=ctx_tok,
        )

    def render_and_send_briefing(self, peer_id: str, view: BriefingHeaderView, *, reply_to: str = "") -> str:
        return self.send_text(peer_id, renderer.render_briefing_header(view), reply_to=reply_to)

    def render_and_send_signal(self, peer_id: str, view: SignalCardView, *, reply_to: str = "") -> str:
        return self.send_text(peer_id, renderer.render_signal(view), reply_to=reply_to)

    def render_and_send_nav(self, peer_id: str, view: FeedNavView, *, reply_to: str = "") -> str:
        return self.send_text(peer_id, renderer.render_feed_nav(view), reply_to=reply_to)

    def render_and_send_report(self, peer_id: str, view: ReadingReportView, *, reply_to: str = "") -> str:
        return self.send_text(peer_id, renderer.render_reading_report(view), reply_to=reply_to)

    def render_and_send_inbox(self, peer_id: str, view: InboxItemView, *, reply_to: str = "") -> str:
        return self.send_text(peer_id, renderer.render_inbox(view), reply_to=reply_to)

    def render_and_send_help(self, peer_id: str, view: HelpView, *, reply_to: str = "") -> str:
        return self.send_text(peer_id, renderer.render_help(view), reply_to=reply_to)


def create_plugin() -> WeixinPlugin:
    return WeixinPlugin()
