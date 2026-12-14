"""钉钉企业内部机器人通道插件：官方 Stream 长连接 + REST 单聊 Markdown 推送（零额外依赖，0 行渲染代码）。"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any
from urllib.parse import parse_qsl, quote_plus, urlencode, urlparse, urlunparse
from uuid import uuid4


from mica.channels.base import JsonWsPlugin, QrBootstrapManager
from mica.channels.cards import clip_text
from mica.channels.ingest import extract_urls
from mica.channels.protocol import (
    COMMON_PUSH_DEFAULTS,
    COMMON_PUSH_SCHEMA,
    ChannelCapabilities,
    ChannelManifest,
    FieldSpec,
    QrLoginState,
)
from mica.knowledge.workspace import WorkspaceError

DINGTALK_API_BASE = "https://api.dingtalk.com"
DINGTALK_OAPI_BASE = "https://oapi.dingtalk.com"
BOT_MESSAGE_TOPIC = "/v1.0/im/bot/messages/get"

DINGTALK_MANIFEST = ChannelManifest(
    id="dingtalk",
    name="钉钉（Stream 长连接）",
    description="通过钉钉官方 Stream 模式 WebSocket 长连接与企业内部机器人单聊交互，无需公网 IP 与卡片模板配置，支持 Markdown 简报、[1]..[N] 编号指令与 AI 精读。",
    peer_label="钉钉 staffId / userId",
    capabilities=ChannelCapabilities(
        interactive_cards=False,
        in_place_update=False,
        reply_quote=False,
        qr_login=True,
        typing_indicator=False,
        max_text_len=4000,
    ),
    config_schema=(
        FieldSpec("enabled", "启用钉钉 Stream 长连接", "boolean", default=False),
        FieldSpec("client_id", "Client ID (AppKey)", "text", default="", required=True, placeholder="dingxxxxxxxx"),
        FieldSpec("client_secret", "Client Secret (AppSecret)", "secret", default="", required=True, placeholder="已安全保存在本机 secrets"),
        FieldSpec("robot_code", "Robot Code（可选）", "text", default="", placeholder="留空默认与 Client ID 相同"),
        FieldSpec(
            "allowed_peers",
            "允许的钉钉用户 staffId（可留空自动绑定）",
            "list",
            default=[],
            required=False,
            placeholder="可留空，保存启用后发一条私聊自动绑定",
            help="留空并启用后，30 分钟内给机器人发任意一条私聊即可自动绑定本人 staffId；仅放行白名单内私聊，群聊消息静默拒绝。",
        ),
        FieldSpec("dm_only", "仅允许私聊（安全红线）", "boolean", default=True),
        *COMMON_PUSH_SCHEMA,
    ),
    default_config={
        "enabled": False,
        "client_id": "",
        "robot_code": "",
        "allowed_peers": [],
        "dm_only": True,
        **COMMON_PUSH_DEFAULTS,
    },
)


def _extract_dingtalk_message(data: dict[str, Any]) -> tuple[str, str, list[str], str, str]:
    """解析钉钉 ChatbotMessage JSON，返回 (msg_type, text, urls, file_key, file_name)。"""
    msgtype = str(data.get("msgtype") or "text")
    if msgtype == "text":
        text = str((data.get("text") or {}).get("content") or "").strip()
        urls, _ = extract_urls(text)
        return "text", text, urls, "", ""
    if msgtype == "richText":
        parts: list[str] = []
        for item in (data.get("content") or {}).get("richText") or []:
            if isinstance(item, dict) and item.get("text"):
                parts.append(str(item["text"]).strip())
        text = "\n".join(p for p in parts if p).strip()
        urls, _ = extract_urls(text)
        return "text", text, urls, "", ""
    if msgtype == "file":
        content = data.get("content") or {}
        return (
            "file",
            "",
            [],
            str(content.get("downloadCode") or "").strip(),
            str(content.get("fileName") or "").strip(),
        )
    return msgtype, "", [], "", ""


def _ack_frame(message_id: str, data: Any = None, *, code: int = 200) -> dict[str, Any]:
    return {
        "code": code,
        "headers": {"contentType": "application/json", "messageId": message_id},
        "message": "OK" if code == 200 else "ERROR",
        "data": data if isinstance(data, str) else json.dumps(data if data is not None else {"response": None}, ensure_ascii=False),
    }


class DingtalkPlugin(JsonWsPlugin):
    manifest = DINGTALK_MANIFEST
    card_format = "markdown"  # BaseChannelPlugin 自动复用通用 render_card_markdown，0 行渲染代码

    def __init__(self) -> None:
        super().__init__("mica-dingtalk-stream")
        self._token: str = ""
        self._token_expires_at: float = 0.0
        self._token_key: tuple[str, str] | None = None
        self._qr: QrBootstrapManager | None = None
        self._token_lock = threading.Lock()  # accessToken 刷新的阻塞 HTTP 不得持有全局 _lock

    def _qr_mgr(self) -> QrBootstrapManager:
        if self._qr is None:
            reg_source = "DING_DSH"

            def _reg_post(path: str, payload: dict[str, Any]) -> dict[str, Any]:
                resp = self._http_client().post(f"{DINGTALK_OAPI_BASE}{path}", json=payload)
                if resp.status_code != 200:
                    raise WorkspaceError(f"请求钉钉扫码注册失败 ({resp.status_code})", 502)
                body = resp.json() if resp.content else {}
                if int(body.get("errcode", -1)) != 0:
                    raise WorkspaceError(f"钉钉扫码注册返回错误：{body.get('errmsg') or body.get('errcode')}", 422)
                return body

            def _begin() -> tuple[str, str, float]:
                init = _reg_post("/app/registration/init", {"source": reg_source})
                nonce = str(init.get("nonce") or "").strip()
                if not nonce:
                    raise WorkspaceError("钉钉扫码注册未返回 nonce", 502)
                beg = _reg_post("/app/registration/begin", {"nonce": nonce})
                device_code = str(beg.get("device_code") or "").strip()
                uri = str(beg.get("verification_uri_complete") or beg.get("verification_uri") or "").strip()
                if not device_code or not uri:
                    raise WorkspaceError("钉钉扫码注册未返回有效二维码链接", 502)
                parsed = urlparse(uri)
                q = dict(parse_qsl(parsed.query, keep_blank_values=True))
                q["source"] = reg_source
                full_uri = urlunparse(parsed._replace(query=urlencode(q)))
                return device_code, full_uri, float(beg.get("expires_in") or 7200)

            def _poll(device_code: str) -> tuple[str, dict[str, Any] | str]:
                try:
                    polled = _reg_post("/app/registration/poll", {"device_code": device_code})
                except WorkspaceError as exc:
                    if exc.status == 422:  # 业务错误（如 device_code 无效）终止轮询，仅网络/5xx 抖动继续等待
                        return "error", str(exc)
                    return "wait", ""
                st = str(polled.get("status") or "").strip().upper()
                if st == "SUCCESS":
                    cid = str(polled.get("client_id") or "").strip()
                    sec = str(polled.get("client_secret") or "").strip()
                    if not cid or not sec:
                        return "error", "扫码成功但未获取到钉钉 Client ID / Client Secret。"
                    return "confirmed", {"client_id": cid, "client_secret": sec}
                if st == "EXPIRED":
                    return "expired", "钉钉二维码已过期，请重新生成。"
                if st == "FAIL":
                    return "error", str(polled.get("fail_reason") or "钉钉扫码授权失败，请重试。")
                return "wait", ""

            def _on_confirmed(creds: dict[str, Any]) -> None:
                self._save_bootstrapped_credentials(
                    secret_field="client_secret",
                    secret_value=creds["client_secret"],
                    config_patch={"client_id": creds["client_id"], "robot_code": "", "enabled": True, "dm_only": True},
                )

            self._qr = QrBootstrapManager(
                channel_name=self.manifest.name,
                begin_fn=_begin,
                poll_fn=_poll,
                on_confirmed=_on_confirmed,
                wait_message="请用手机钉钉扫一扫，确认后即可自动创建机器人并回填凭证。",
                confirmed_message="✅ 钉钉机器人已自动创建并上线！给机器人发任意一条私聊即可自动绑定本人账号。",
            )
        return self._qr

    def start_qr_login(self) -> QrLoginState:
        return self._qr_mgr().start()

    def poll_qr_login(self, qr_id: str) -> QrLoginState:
        return self._qr_mgr().poll(qr_id)

    def _credentials(self) -> tuple[str, str, str, dict[str, Any]]:
        rt = self._rt()
        cfg = rt.get_config(self.manifest.id)
        client_id = str(cfg.get("client_id") or "").strip()
        secret = rt.get_secret(self.manifest.id, "client_secret")
        robot_code = str(cfg.get("robot_code") or "").strip() or client_id
        return client_id, secret, robot_code, cfg

    def validate_config(self, config: dict[str, Any], secrets: dict[str, str]) -> None:
        self._validate_enabled_config(
            config,
            secrets,
            id_field="client_id",
            secret_field="client_secret",
            cred_label="Client ID 与 Client Secret",
            peer_label="钉钉用户 staffId",
            allow_auto_bind_on_empty_peers=True,
        )

    def _is_ready_to_start(self) -> bool:
        client_id, secret, _, cfg = self._credentials()
        return bool(cfg.get("enabled") and client_id and secret)

    def _resolve_ws_url(self) -> str:
        client_id, secret, _, _ = self._credentials()
        resp = self._http_client().post(
            f"{DINGTALK_API_BASE}/v1.0/gateway/connections/open",
            json={
                "clientId": client_id,
                "clientSecret": secret,
                "subscriptions": [{"type": "CALLBACK", "topic": BOT_MESSAGE_TOPIC}],
                "ua": "mica-dingtalk-stream/1.0",
            },
        )
        resp.raise_for_status()
        body = resp.json()
        endpoint = str(body.get("endpoint") or "").strip()
        ticket = str(body.get("ticket") or "").strip()
        if not endpoint or not ticket:
            raise RuntimeError(f"钉钉网关未返回有效长连接票据：{str(body)[:160]}")
        return f"{endpoint}?ticket={quote_plus(ticket)}"

    def _is_configured(self) -> bool:
        client_id, secret, _, _ = self._credentials()
        return bool(client_id and secret)

    def _status_extra(self) -> dict[str, Any]:
        return {"client_id": self._credentials()[0]}

    async def _on_ws_frame(self, ws: Any, frame: dict[str, Any]) -> bool:
        ftype = str(frame.get("type") or "")
        headers = frame.get("headers") if isinstance(frame.get("headers"), dict) else {}
        topic = str(headers.get("topic") or "")
        message_id = str(headers.get("messageId") or "")
        raw_data = frame.get("data")

        if ftype == "SYSTEM":
            if topic == "ping":
                await ws.send(json.dumps(_ack_frame(message_id, raw_data or ""), ensure_ascii=False))
                return True
            if topic == "disconnect":
                await ws.send(json.dumps(_ack_frame(message_id, {}), ensure_ascii=False))
                return False
            return True

        if ftype == "CALLBACK" and topic == BOT_MESSAGE_TOPIC:
            await ws.send(json.dumps(_ack_frame(message_id, {"response": None}), ensure_ascii=False))
            try:
                data = json.loads(raw_data) if isinstance(raw_data, str) else (raw_data or {})
            except ValueError:
                return True
            if isinstance(data, dict):
                await asyncio.to_thread(self._handle_bot_message, data)
        return True

    def _handle_bot_message(self, data: dict[str, Any]) -> None:
        peer_id = str(data.get("senderStaffId") or data.get("senderId") or "").strip()
        if not peer_id:
            return
        conv_type = str(data.get("conversationType") or "1")
        chat_type = "dm" if conv_type == "1" else "group"
        msg_id = str(data.get("msgId") or uuid4().hex[:12])
        msg_type, text, urls, file_key, file_name = _extract_dingtalk_message(data)
        self._emit_inbound(
            event_id=msg_id,
            peer_id=peer_id,
            chat_type=chat_type,
            message_id=msg_id,
            msg_type=msg_type,
            text=text,
            urls=urls,
            file_key=file_key,
            file_name=file_name,
            raw=data,
        )

    # ---------- 出站 REST 发送（含 accessToken 缓存，7 类视图由 BaseChannelPlugin 自动渲染） ----------

    def _get_access_token(self, *, force_refresh: bool = False) -> str:
        client_id, secret, _, _ = self._credentials()
        if not client_id or not secret:
            raise WorkspaceError("钉钉尚未配置 Client ID 与 Client Secret", 409)
        key = (client_id, secret)
        with self._token_lock:
            now = time.monotonic()
            if not force_refresh and self._token and self._token_key == key and now < self._token_expires_at:
                return self._token
            resp = self._http_client().post(
                f"{DINGTALK_API_BASE}/v1.0/oauth2/accessToken",
                json={"appKey": client_id, "appSecret": secret},
            )
            if resp.status_code != 200:
                raise WorkspaceError(f"获取钉钉 accessToken 失败 ({resp.status_code}): {resp.text[:160]}", 502)
            body = resp.json()
            token = str(body.get("accessToken") or "").strip()
            if not token:
                raise WorkspaceError("钉钉 accessToken 返回为空", 502)
            expire_in = float(body.get("expireIn") or 7200.0)
            self._token = token
            self._token_key = key
            self._token_expires_at = now + max(60.0, expire_in - 120.0)
            return token

    def _post_openapi(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        """带 accessToken 自动续期重试的钉钉新版 OpenAPI POST 请求。"""
        resp = None
        for attempt in range(2):
            token = self._get_access_token(force_refresh=attempt > 0)
            resp = self._http_client().post(
                f"{DINGTALK_API_BASE}{path}",
                headers={"x-acs-dingtalk-access-token": token, "Content-Type": "application/json"},
                json=payload,
            )
            if resp.status_code != 401:
                break
        if resp is None or resp.status_code != 200:
            code = resp.status_code if resp is not None else 502
            detail = resp.text[:160] if resp is not None else ""
            raise WorkspaceError(f"钉钉接口调用失败 ({code}): {detail}", 502)
        return resp.json() if resp.content else {}

    def send_text(self, peer_id: str, text: str, *, reply_to: str = "") -> str:
        _, _, robot_code, _ = self._credentials()
        first_line = next((ln.lstrip("#> -•").strip() for ln in (text or "").splitlines() if ln.strip()), "Mica")
        body = self._post_openapi(
            "/v1.0/robot/oToMessages/batchSend",
            {
                "robotCode": robot_code,
                "userIds": [peer_id],
                "msgKey": "sampleMarkdown",
                "msgParam": json.dumps({"title": clip_text(first_line, 40), "text": text}, ensure_ascii=False),
            },
        )
        return str(body.get("processQueryKey") or uuid4().hex[:12])

    def download_file(self, message_id: str, file_key: str) -> bytes:
        _, _, robot_code, _ = self._credentials()
        if not file_key:
            raise WorkspaceError("钉钉文件缺少 downloadCode", 422)
        body = self._post_openapi(
            "/v1.0/robot/messageFiles/download",
            {"downloadCode": file_key, "robotCode": robot_code},
        )
        return self._http_get_bytes(str(body.get("downloadUrl") or ""))

    def send_file(self, peer_id: str, filename: str, data: bytes, *, reply_to: str = "") -> str:
        fname, ext = self._prepare_outbound_file(filename, data)
        _, _, robot_code, _ = self._credentials()
        up: dict[str, Any] = {}
        resp = None
        for attempt in range(2):
            token = self._get_access_token(force_refresh=attempt > 0)
            resp = self._http_client().post(
                f"{DINGTALK_OAPI_BASE}/media/upload",
                params={"access_token": token, "type": "file"},
                files={"media": (fname, data, "application/octet-stream")},
            )
            if resp.status_code == 401:
                continue
            if resp.status_code != 200:
                raise WorkspaceError(f"钉钉上传文件失败 ({resp.status_code}): {resp.text[:160]}", 502)
            up = resp.json() if resp.content else {}
            if int(up.get("errcode") or 0) in (40014, 42001):
                continue
            break
        if resp is None or resp.status_code != 200:
            code = resp.status_code if resp is not None else 502
            raise WorkspaceError(f"钉钉上传文件失败 ({code})", 502)
        media_id = str(up.get("media_id") or "").strip()
        if not media_id:
            raise WorkspaceError(f"钉钉上传文件未返回 media_id: {up.get('errmsg') or ''}", 502)
        body = self._post_openapi(
            "/v1.0/robot/oToMessages/batchSend",
            {
                "robotCode": robot_code,
                "userIds": [peer_id],
                "msgKey": "sampleFile",
                "msgParam": json.dumps({"mediaId": media_id, "fileName": fname, "fileType": ext}, ensure_ascii=False),
            },
        )
        return str(body.get("processQueryKey") or uuid4().hex[:12])


def create_plugin() -> DingtalkPlugin:
    return DingtalkPlugin()
