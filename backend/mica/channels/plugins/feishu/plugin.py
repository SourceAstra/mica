"""飞书 IM 通道插件：长连接 WS + Card JSON 2.0 渲染 + REST 收发。"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import threading
from typing import Any

from mica.channels.ingest import extract_urls
from mica.channels.plugins.feishu import renderer
from mica.channels.protocol import (
    COMMON_PUSH_DEFAULTS,
    COMMON_PUSH_SCHEMA,
    ActionResult,
    BriefingHeaderView,
    ChannelCapabilities,
    ChannelManifest,
    ChannelRuntime,
    ClipReceiptView,
    FeedNavView,
    FieldSpec,
    HelpView,
    InboundAction,
    InboundMessage,
    InboxItemView,
    ReadingReportView,
    SignalCardView,
)
from mica.knowledge.workspace import WorkspaceError

LOGGER = logging.getLogger(__name__)

FEISHU_MANIFEST = ChannelManifest(
    id="feishu",
    name="飞书",
    description="通过官方长连接（WebSocket）与个人私聊白名单交互，支持 Card JSON 2.0 按钮回调、分页与引用追问，无需公网回调地址。",
    peer_label="飞书 open_id",
    capabilities=ChannelCapabilities(
        interactive_cards=True,
        in_place_update=True,
        reply_quote=True,
        qr_login=False,
        typing_indicator=False,
        max_text_len=3800,
        max_tables_per_card=4,  # 飞书富文本组件单个最多放 4 个表格
    ),
    config_schema=(
        FieldSpec("enabled", "启用飞书长连接", "boolean", default=False),
        FieldSpec("app_id", "App ID", "text", default="", required=True, placeholder="cli_xxxxxxxx"),
        FieldSpec("app_secret", "App Secret", "secret", default="", required=True, placeholder="已安全保存在本机 secrets"),
        FieldSpec(
            "allowed_peers",
            "允许的个人 open_id",
            "list",
            default=[],
            required=True,
            placeholder="ou_xxxxxxxxxxxxxxxxxxxxxxxx",
            help="仅放行白名单内的单聊，群聊消息会被静默拒绝。",
        ),
        FieldSpec("dm_only", "仅允许私聊（安全红线）", "boolean", default=True),
        *COMMON_PUSH_SCHEMA,
    ),
    default_config={
        "enabled": False,
        "app_id": "",
        "allowed_peers": [],
        "dm_only": True,
        **COMMON_PUSH_DEFAULTS,
    },
)


def _extract_feishu_content(msg_type: str, raw_content: str) -> tuple[str, list[str], str]:
    """解析飞书 text / post / interactive 消息，返回 (文本, URL列表, 标题提示)。"""
    try:
        obj = json.loads(raw_content or "{}")
    except ValueError:
        return "", [], ""
    if not isinstance(obj, dict):
        return "", [], ""

    if msg_type == "text":
        text = str(obj.get("text") or "").strip()
        urls, _ = extract_urls(text)
        return text, urls, ""

    if msg_type == "post":
        body = obj.get("zh_cn") or obj.get("en_us") or obj
        if not isinstance(body, dict):
            return "", [], ""
        title = str(body.get("title") or "").strip()
        texts: list[str] = []
        urls: list[str] = []
        for para in body.get("content") or []:
            if not isinstance(para, list):
                continue
            line_bits: list[str] = []
            for elem in para:
                if not isinstance(elem, dict):
                    continue
                tag = str(elem.get("tag") or "")
                if tag == "a":
                    href = str(elem.get("href") or "").strip()
                    if href.startswith(("http://", "https://")) and href not in urls:
                        urls.append(href)
                    lbl = str(elem.get("text") or "").strip()
                    if lbl and lbl != href:
                        line_bits.append(lbl)
                elif tag in ("text", "md"):
                    t = str(elem.get("text") or "").strip()
                    if t:
                        line_bits.append(t)
            if line_bits:
                texts.append(" ".join(line_bits))
        joined = "\n".join(texts).strip()
        inline_urls, _ = extract_urls(joined)
        for u in inline_urls:
            if u not in urls:
                urls.append(u)
        return joined or title, urls, title

    if msg_type == "interactive":
        title = str(obj.get("title") or "").strip()
        urls: list[str] = []
        texts: list[str] = []

        def _walk(node: Any) -> None:
            if isinstance(node, dict):
                for k, v in node.items():
                    if k in ("href", "url", "default_url") and isinstance(v, str) and v.startswith(("http://", "https://")):
                        if v not in urls:
                            urls.append(v)
                    elif k in ("text", "content") and isinstance(v, str) and v.strip():
                        texts.append(v.strip())
                    else:
                        _walk(v)
            elif isinstance(node, list):
                for item in node:
                    _walk(item)

        _walk(obj)
        joined = "\n".join(texts).strip()
        inline_urls, _ = extract_urls(joined)
        for u in inline_urls:
            if u not in urls:
                urls.append(u)
        return joined or title, urls, title

    return "", [], ""


def _require_lark() -> tuple[Any, Any]:
    try:
        import lark_oapi as lark
        import lark_oapi.ws.client as ws_client
    except ImportError as exc:
        raise WorkspaceError("缺少 lark-oapi 依赖，请先安装 lark-oapi", 500) from exc
    return lark, ws_client


class FeishuPlugin:
    manifest = FEISHU_MANIFEST

    def __init__(self) -> None:
        self._runtime: ChannelRuntime | None = None
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ws_client: Any = None
        self._rest_client: Any = None
        self._rest_key: tuple[str, str] | None = None
        self._stop_requested = False
        self._running = False
        self._last_error = ""

    def bind(self, runtime: ChannelRuntime) -> None:
        self._runtime = runtime

    def _rt(self) -> ChannelRuntime:
        if self._runtime is None:
            raise RuntimeError("FeishuPlugin 尚未绑定 ChannelRuntime")
        return self._runtime

    def validate_config(self, config: dict[str, Any], secrets: dict[str, str]) -> None:
        peers = config.get("allowed_peers") or []
        for oid in peers:
            if not str(oid).startswith("ou_") or not (12 <= len(str(oid)) <= 80):
                raise WorkspaceError(f"无效的飞书 open_id（须以 ou_ 开头）：{str(oid)[:32]}", 422)

        if config.get("enabled"):
            app_id = str(config.get("app_id") or "").strip()
            secret = str(secrets.get("app_secret") or "").strip()
            if not app_id or not secret:
                raise WorkspaceError("启用飞书前必须先填写 App ID 与 App Secret", 422)
            if not peers:
                raise WorkspaceError("私聊安全模式下，至少须配置 1 个允许访问的个人飞书 open_id", 422)

    def _credentials(self) -> tuple[str, str, dict[str, Any]]:
        rt = self._rt()
        cfg = rt.get_config(self.manifest.id)
        secret = rt.get_secret(self.manifest.id, "app_secret")
        return str(cfg.get("app_id") or "").strip(), secret, cfg

    def _get_rest_client(self) -> Any:
        lark, _ = _require_lark()
        app_id, app_secret, _ = self._credentials()
        if not app_id or not app_secret:
            raise WorkspaceError("飞书尚未配置 App ID 与 App Secret", 409)
        key = (app_id, app_secret)
        if self._rest_client is None or self._rest_key != key:
            self._rest_client = (
                lark.Client.builder()
                .app_id(app_id)
                .app_secret(app_secret)
                .log_level(lark.LogLevel.WARNING)
                .build()
            )
            self._rest_key = key
        return self._rest_client

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            app_id, app_secret, cfg = self._credentials()
            if not cfg.get("enabled") or not app_id or not app_secret:
                self._running = False
                return
            self._stop_requested = False
            self._last_error = ""
            self._thread = threading.Thread(
                target=self._run_loop,
                args=(app_id, app_secret),
                name="mica-feishu-ws",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stop_requested = True
            loop = self._loop
            ws = self._ws_client
            thread = self._thread
        if loop is not None and not loop.is_closed():
            def _shutdown() -> None:
                async def _close() -> None:
                    if ws is not None:
                        with contextlib.suppress(Exception):
                            await ws._disconnect()
                    current = asyncio.current_task()
                    for task in asyncio.all_tasks(loop):
                        if task is not current:
                            task.cancel()
                    loop.stop()

                asyncio.ensure_future(_close(), loop=loop)

            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(_shutdown)
        if thread is not None and thread.is_alive():
            thread.join(timeout=4)
        with self._lock:
            self._thread = None
            self._loop = None
            self._ws_client = None
            self._running = False

    def status(self) -> dict[str, Any]:
        app_id, secret, _ = self._credentials()
        ws = self._ws_client
        connected = bool(self._running and ws is not None and getattr(ws, "_conn", None) is not None)
        return {
            "configured": bool(app_id and secret),
            "app_id": app_id,
            "running": bool(self._running),
            "connected": connected,
            "last_error": self._last_error,
        }

    def _on_ws_message(self, data: Any) -> None:
        header = getattr(data, "header", None)
        event_id = str(getattr(header, "event_id", "") or "")
        event = getattr(data, "event", None)
        sender = getattr(event, "sender", None)
        msg = getattr(event, "message", None)
        if not sender or not msg or getattr(sender, "sender_type", "") != "user":
            return

        sender_id_obj = getattr(sender, "sender_id", None)
        open_id = str(getattr(sender_id_obj, "open_id", "") or "")
        chat_type = str(getattr(msg, "chat_type", "") or "")
        norm_chat_type = "dm" if chat_type == "p2p" else chat_type
        message_id = str(getattr(msg, "message_id", "") or "")
        msg_type = str(getattr(msg, "message_type", "") or "text")

        text, urls, title_hint, file_key, file_name = "", [], "", "", ""
        raw_content = str(getattr(msg, "content", "") or "")
        if msg_type in ("text", "post", "interactive"):
            text, urls, title_hint = _extract_feishu_content(msg_type, raw_content)
            if not text and not urls:
                return
        elif msg_type == "file":
            try:
                fobj = json.loads(raw_content or "{}")
            except ValueError:
                fobj = {}
            file_key, file_name = str(fobj.get("file_key") or "").strip(), str(fobj.get("file_name") or "").strip()

        self._rt().on_message(
            InboundMessage(
                channel_id=self.manifest.id,
                event_id=event_id,
                peer_id=open_id,
                chat_type=norm_chat_type,
                message_id=message_id,
                reply_to_id=str(getattr(msg, "parent_id", "") or ""),
                root_id=str(getattr(msg, "root_id", "") or ""),
                msg_type=msg_type,
                text=text,
                urls=urls,
                title_hint=title_hint,
                file_key=file_key,
                file_name=file_name,
                raw=data,
            )
        )

    def _on_ws_card_action(self, data: Any) -> Any:
        from lark_oapi.event.callback.model.p2_card_action_trigger import (
            CallBackCard,
            CallBackToast,
            P2CardActionTriggerResponse,
        )

        event = getattr(data, "event", None)
        operator = getattr(event, "operator", None)
        action = getattr(event, "action", None)
        open_id = str(getattr(operator, "open_id", "") or "")
        value = dict(getattr(action, "value", None) or {})
        act_name = str(value.get("action") or "")
        if act_name == "rate":
            selected = str(getattr(action, "option", "") or "").strip()
            if selected == "__restore__":
                act_name = "restore"
            elif selected:
                act_name = "feedback"
                value["verdict"] = selected

        res: ActionResult = self._rt().on_action(
            InboundAction(
                channel_id=self.manifest.id,
                peer_id=open_id,
                action=act_name,
                payload=value,
                raw=data,
            )
        )

        resp = P2CardActionTriggerResponse()
        toast = CallBackToast()
        toast.type = res.toast_type
        toast.content = res.toast_text[:120]
        resp.toast = toast
        if isinstance(res.updated_view, SignalCardView):
            card = CallBackCard()
            card.type = "raw"
            card.data = renderer.render_signal(res.updated_view)
            resp.card = card
        elif isinstance(res.updated_view, InboxItemView):
            card = CallBackCard()
            card.type = "raw"
            card.data = renderer.render_inbox(res.updated_view)
            resp.card = card
        return resp

    def _run_loop(self, app_id: str, app_secret: str) -> None:
        lark, ws_client = _require_lark()
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        ws_client.loop = loop

        dispatcher = (
            lark.EventDispatcherHandler.builder("", "")
            .register_p2_im_message_receive_v1(self._on_ws_message)
            .register_p2_card_action_trigger(self._on_ws_card_action)
            .build()
        )
        client = ws_client.Client(
            app_id,
            app_secret,
            event_handler=dispatcher,
            log_level=lark.LogLevel.WARNING,
            auto_reconnect=True,
        )

        def _on_reconnecting() -> None:
            self._last_error = "连接中断，正在自动重连"
            self._rt().set_connection_state(self.manifest.id, connected=False, error=self._last_error)

        def _on_reconnected() -> None:
            self._last_error = ""
            self._rt().set_connection_state(self.manifest.id, connected=True)

        client.on_reconnecting = _on_reconnecting
        client.on_reconnected = _on_reconnected

        with self._lock:
            if self._stop_requested:
                loop.close()
                return
            self._loop = loop
            self._ws_client = client
            self._running = True
        self._rt().set_connection_state(self.manifest.id, connected=True)

        try:
            client.start()
        except Exception as exc:
            if not self._stop_requested:
                self._last_error = f"{type(exc).__name__}: {exc}"[:200]
                self._rt().set_connection_state(self.manifest.id, connected=False, error=self._last_error)
                LOGGER.warning("飞书长连接退出：%s", self._last_error)
        finally:
            with contextlib.suppress(Exception):
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            with contextlib.suppress(Exception):
                loop.close()
            with self._lock:
                self._running = False
                self._ws_client = None
                self._loop = None
            self._rt().set_connection_state(self.manifest.id, connected=False)

    # ---------- 出站渲染与发送 ----------

    def _send(self, peer_id: str, msg_type: str, content_obj: dict[str, Any], *, reply_to: str = "") -> str:
        from lark_oapi.api.im.v1 import (
            CreateMessageRequest,
            CreateMessageRequestBody,
            ReplyMessageRequest,
            ReplyMessageRequestBody,
        )

        client = self._get_rest_client()
        payload_str = json.dumps(content_obj, ensure_ascii=False)
        if reply_to:
            req = (
                ReplyMessageRequest.builder()
                .message_id(reply_to)
                .request_body(
                    ReplyMessageRequestBody.builder()
                    .msg_type(msg_type)
                    .content(payload_str)
                    .build()
                )
                .build()
            )
            resp = client.im.v1.message.reply(req)
        else:
            req = (
                CreateMessageRequest.builder()
                .receive_id_type("open_id")
                .request_body(
                    CreateMessageRequestBody.builder()
                    .receive_id(peer_id)
                    .msg_type(msg_type)
                    .content(payload_str)
                    .build()
                )
                .build()
            )
            resp = client.im.v1.message.create(req)
        if not resp.success():
            raise WorkspaceError(f"飞书发送失败 ({resp.code}): {resp.msg}", 502)
        return str(getattr(resp.data, "message_id", "") or "")

    def send_text(self, peer_id: str, text: str, *, reply_to: str = "") -> str:
        return self._send(peer_id, "text", {"text": text}, reply_to=reply_to)

    def render_and_send_briefing(self, peer_id: str, view: BriefingHeaderView, *, reply_to: str = "") -> str:
        return self._send(peer_id, "interactive", renderer.render_briefing_header(view), reply_to=reply_to)

    def render_and_send_signal(self, peer_id: str, view: SignalCardView, *, reply_to: str = "") -> str:
        return self._send(peer_id, "interactive", renderer.render_signal(view), reply_to=reply_to)

    def render_and_send_nav(self, peer_id: str, view: FeedNavView, *, reply_to: str = "") -> str:
        return self._send(peer_id, "interactive", renderer.render_feed_nav(view), reply_to=reply_to)

    def render_and_send_report(self, peer_id: str, view: ReadingReportView, *, reply_to: str = "") -> str:
        return self._send(peer_id, "interactive", renderer.render_reading_report(view), reply_to=reply_to)

    def render_and_send_inbox(self, peer_id: str, view: InboxItemView, *, reply_to: str = "") -> str:
        return self._send(peer_id, "interactive", renderer.render_inbox(view), reply_to=reply_to)

    def render_and_send_help(self, peer_id: str, view: HelpView, *, reply_to: str = "") -> str:
        return self._send(peer_id, "interactive", renderer.render_help(view), reply_to=reply_to)

    def render_and_send_clip_receipt(self, peer_id: str, view: ClipReceiptView, *, reply_to: str = "") -> str:
        return self._send(peer_id, "interactive", renderer.render_clip_receipt(view), reply_to=reply_to)

    def download_file(self, message_id: str, file_key: str) -> bytes:
        from lark_oapi.api.im.v1 import GetMessageResourceRequest

        req = GetMessageResourceRequest.builder().message_id(message_id).file_key(file_key).type("file").build()
        resp = self._get_rest_client().im.v1.message_resource.get(req)
        if not resp.success() or not getattr(resp, "file", None):
            raise WorkspaceError(f"飞书下载文件失败 ({resp.code}): {resp.msg}", 502)
        return resp.file.read()

    def send_file(self, peer_id: str, filename: str, data: bytes, *, reply_to: str = "") -> str:
        from lark_oapi.api.im.v1 import CreateFileRequest, CreateFileRequestBody

        client = self._get_rest_client()
        req = (
            CreateFileRequest.builder()
            .request_body(
                CreateFileRequestBody.builder()
                .file_type("pdf")
                .file_name(filename or "paper.pdf")
                .file(io.BytesIO(data))
                .build()
            )
            .build()
        )
        resp = client.im.v1.file.create(req)
        if not resp.success():
            raise WorkspaceError(f"飞书上传文件失败 ({resp.code}): {resp.msg}", 502)
        file_key = str(getattr(resp.data, "file_key", "") or "")
        if not file_key:
            raise WorkspaceError("飞书上传文件未返回 file_key", 502)
        return self._send(peer_id, "file", {"file_key": file_key}, reply_to=reply_to)


def create_plugin() -> FeishuPlugin:
    return FeishuPlugin()
