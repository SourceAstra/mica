"""企业微信智能机器人通道插件：官方 WebSocket 长连接 + 模板卡片按钮回调（零额外依赖，复用 JsonWsPlugin 与 CardDoc）。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import sys
from typing import Any
from uuid import uuid4


from mica.channels.base import JsonWsPlugin, QrBootstrapManager
from mica.channels.cards import (
    CardButton,
    CardDoc,
    CardSelect,
    clip_text,
    decode_action_key,
    encode_action_key,
    markdown_to_plain_text,
    render_card_markdown,
)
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

DEFAULT_WECOM_WS_URL = "wss://openws.work.weixin.qq.com"

WECOM_MANIFEST = ChannelManifest(
    id="wecom",
    name="企业微信（智能机器人）",
    description="通过企业微信官方智能机器人 WebSocket 长连接（wss://openws.work.weixin.qq.com）接入，无需公网 IP 与加解密配置，支持模板卡片按钮回调与 Markdown 精读。",
    peer_label="企业微信 userid",
    capabilities=ChannelCapabilities(
        interactive_cards=True,
        in_place_update=True,
        reply_quote=False,
        qr_login=True,
        typing_indicator=False,
        max_text_len=4096,
    ),
    config_schema=(
        FieldSpec("enabled", "启用企业微信长连接", "boolean", default=False),
        FieldSpec("bot_id", "Bot ID", "text", default="", required=True, placeholder="管理端「智能机器人」获取的 Bot ID"),
        FieldSpec("bot_secret", "Secret", "secret", default="", required=True, placeholder="已安全保存在本机 secrets"),
        FieldSpec("ws_url", "长连接地址", "text", default=DEFAULT_WECOM_WS_URL, placeholder=DEFAULT_WECOM_WS_URL, help="私有部署企业可替换为管理端显示的长连接地址。"),
        FieldSpec(
            "allowed_peers",
            "允许的企业微信 userid（可留空自动绑定）",
            "list",
            default=[],
            required=False,
            placeholder="可留空，保存启用后发一条私聊自动绑定",
            help="留空并启用后，30 分钟内给机器人发任意一条私聊即可自动绑定本人 userid；仅放行白名单内私聊，群聊消息静默拒绝。",
        ),
        FieldSpec("dm_only", "仅允许私聊（安全红线）", "boolean", default=True),
        *COMMON_PUSH_SCHEMA,
    ),
    default_config={
        "enabled": False,
        "bot_id": "",
        "ws_url": DEFAULT_WECOM_WS_URL,
        "allowed_peers": [],
        "dm_only": True,
        **COMMON_PUSH_DEFAULTS,
    },
)


def _req_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


_WECOM_MAX_ROWS = 5


def _wecom_buttons(doc: CardDoc) -> list[tuple[str, CardButton]]:
    """企微按钮是扁平列表且至多 6 个：行内按钮（如信号「详情」）没有文本指令可替代，排在导航按钮之前。
    企微的下拉选择器选中不回调、要再点按钮才提交，所以评价下拉退回它自带的按钮组。"""
    flat: list[tuple[str, CardButton]] = [
        (f"[{idx}] {row.button.label}", row.button)
        for idx, row in enumerate(doc.rows[:_WECOM_MAX_ROWS], start=1)
        if row.button is not None
    ]
    flat.extend(
        (b.label, b)
        for row in doc.button_rows
        for btn in row
        for b in (btn.fallback if isinstance(btn, CardSelect) else (btn,))
    )
    return flat


def _card_to_wecom_template(doc: CardDoc, *, task_id: str = "") -> dict[str, Any]:
    """将统一 CardDoc IR 映射为企业微信 button_interaction 模板卡片（复用编码后的短 key）。"""
    buttons: list[dict[str, Any]] = []
    jump_url = ""
    for label, btn in _wecom_buttons(doc):
        if btn.url and not jump_url:
            jump_url = btn.url
        elif btn.action and len(buttons) < 6:
            buttons.append(
                {
                    "text": clip_text(label, 12),
                    "style": 1 if (btn.solid or btn.primary) else 2,
                    "key": encode_action_key(btn.action),
                }
            )

    sub_parts = [" ".join(t.text for t in doc.tags), markdown_to_plain_text(doc.markdown)]
    if doc.rows:
        sub_parts.append("\n".join(f"{r.title}（{r.subtitle}）" for r in doc.rows[:_WECOM_MAX_ROWS]))
    sub_parts += [*doc.notes, doc.footer]
    desc = clip_text("\n\n".join(p for p in sub_parts if p), 512)

    card: dict[str, Any] = {
        "card_type": "button_interaction" if buttons else "text_notice",
        "main_title": {
            "title": clip_text(doc.title, 36),
            "desc": clip_text(doc.subtitle or "Mica 个人知识助手", 44),
        },
        "sub_title_text": desc,
        "task_id": task_id or f"mica_{uuid4().hex[:16]}",
    }
    if buttons:
        card["button_list"] = buttons
    if jump_url:
        card["card_action"] = {"type": 1, "url": jump_url}
    return card


def _extract_wecom_message(body: dict[str, Any]) -> tuple[str, str, list[str], str, str]:
    """解析 aibot_msg_callback body，返回 (msg_type, text, urls, file_key, file_name)。"""
    msgtype = str(body.get("msgtype") or "text")
    if msgtype == "text":
        text = str((body.get("text") or {}).get("content") or "").strip()
        urls, _ = extract_urls(text)
        return "text", text, urls, "", ""
    if msgtype == "voice":
        text = str((body.get("voice") or {}).get("content") or "").strip()
        urls, _ = extract_urls(text)
        return "text", text, urls, "", ""
    if msgtype == "mixed":
        parts: list[str] = []
        for item in (body.get("mixed") or {}).get("msg_item") or []:
            if isinstance(item, dict) and item.get("msgtype") == "text":
                t = str((item.get("text") or {}).get("content") or "").strip()
                if t:
                    parts.append(t)
        text = "\n".join(parts).strip()
        urls, _ = extract_urls(text)
        return "text", text, urls, "", ""
    if msgtype == "file":
        fobj = body.get("file") or {}
        url = str(fobj.get("url") or "").strip()
        aeskey = str(fobj.get("aeskey") or "").strip()
        file_key = f"{url}\n{aeskey}" if aeskey else url
        return "file", "", [], file_key, str(fobj.get("filename") or "").strip()
    return msgtype, "", [], "", ""


_WECOM_UPLOAD_CHUNK = 512 * 1024


def _decrypt_wecom_file(encrypted: bytes, aes_key: str) -> bytes:
    """企业微信 AES-256-CBC 文件解密（兼容无 padding 与 URL-safe Base64 aeskey，32 字节 PKCS#7 去填充）。"""
    if not encrypted:
        raise WorkspaceError("企业微信下载的加密文件为空", 502)
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError as exc:
        raise WorkspaceError("缺少 cryptography 依赖，无法解密企业微信附件", 500) from exc

    norm = aes_key.strip().replace("-", "+").replace("_", "/")
    if len(norm) % 4:
        norm += "=" * (4 - len(norm) % 4)
    try:
        key = base64.b64decode(norm)
    except ValueError as exc:  # binascii.Error 继承自 ValueError
        raise WorkspaceError("企业微信附件 aeskey Base64 解码失败", 502) from exc
    if len(key) not in (16, 24, 32):
        raise WorkspaceError("企业微信附件 aeskey 长度无效", 502)
    if len(encrypted) % 16:
        raise WorkspaceError("企业微信加密附件长度不是 AES 块大小的整数倍", 502)
    iv = key[:16]
    dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    plain = dec.update(encrypted) + dec.finalize()
    if not plain:
        raise WorkspaceError("企业微信附件解密结果为空", 502)
    pad = plain[-1]
    if pad < 1 or pad > 32 or pad > len(plain) or any(b != pad for b in plain[-pad:]):
        raise WorkspaceError("企业微信附件解密 PKCS#7 校验失败", 502)
    return plain[:-pad]


class WecomPlugin(JsonWsPlugin):
    manifest = WECOM_MANIFEST
    heartbeat_interval = 30.0

    def __init__(self) -> None:
        super().__init__("mica-wecom-ws")
        self._qr: QrBootstrapManager | None = None

    def _qr_mgr(self) -> QrBootstrapManager:
        if self._qr is None:
            plat = {"darwin": 1, "win32": 2, "linux": 3}.get(sys.platform, 0)

            def _begin() -> tuple[str, str, float]:
                resp = self._http_client().get(f"https://work.weixin.qq.com/ai/qc/generate?source=wecom-cli&plat={plat}")
                if resp.status_code != 200:
                    raise WorkspaceError(f"请求企业微信扫码注册失败 ({resp.status_code})", 502)
                data = (resp.json() or {}).get("data") or {}
                scode, auth_url = str(data.get("scode") or "").strip(), str(data.get("auth_url") or "").strip()
                if not scode or not auth_url:
                    raise WorkspaceError("企业微信扫码接口返回异常，请稍后重试", 502)
                return scode, auth_url, 300.0

            def _poll(scode: str) -> tuple[str, dict[str, Any] | str]:
                resp = self._http_client().get("https://work.weixin.qq.com/ai/qc/query_result", params={"scode": scode})
                if resp.status_code != 200:
                    return "wait", ""
                data = (resp.json() or {}).get("data") or {}
                st = str(data.get("status") or "").lower()
                if st == "success":
                    info = data.get("bot_info") or {}
                    botid, secret = str(info.get("botid") or "").strip(), str(info.get("secret") or "").strip()
                    if not botid or not secret:
                        return "error", "扫码成功但未获取到企业微信 Bot ID / Secret。"
                    return "confirmed", {"bot_id": botid, "bot_secret": secret}
                if st in ("expired", "cancel", "cancelled"):
                    return "expired", "企业微信二维码已过期或被取消，请重新生成。"
                return "wait", ""

            def _on_confirmed(creds: dict[str, Any]) -> None:
                self._save_bootstrapped_credentials(
                    secret_field="bot_secret",
                    secret_value=creds["bot_secret"],
                    config_patch={"bot_id": creds["bot_id"], "enabled": True, "dm_only": True},
                )

            self._qr = QrBootstrapManager(
                channel_name=self.manifest.name,
                begin_fn=_begin,
                poll_fn=_poll,
                on_confirmed=_on_confirmed,
                wait_message="请用企业微信扫一扫，点「一键创建机器人」即可自动回填凭证。",
                confirmed_message="✅ 企业微信机器人已自动创建并上线！给机器人发任意一条私聊即可自动绑定本人账号。",
            )
        return self._qr

    def start_qr_login(self) -> QrLoginState:
        return self._qr_mgr().start()

    def poll_qr_login(self, qr_id: str) -> QrLoginState:
        return self._qr_mgr().poll(qr_id)

    def _credentials(self) -> tuple[str, str, str, dict[str, Any]]:
        rt = self._rt()
        cfg = rt.get_config(self.manifest.id)
        secret = rt.get_secret(self.manifest.id, "bot_secret")
        ws_url = str(cfg.get("ws_url") or DEFAULT_WECOM_WS_URL).strip() or DEFAULT_WECOM_WS_URL
        return str(cfg.get("bot_id") or "").strip(), secret, ws_url, cfg

    def validate_config(self, config: dict[str, Any], secrets: dict[str, str]) -> None:
        self._validate_enabled_config(
            config,
            secrets,
            id_field="bot_id",
            secret_field="bot_secret",
            cred_label="Bot ID 与 Secret",
            peer_label="企业微信 userid",
            allow_auto_bind_on_empty_peers=True,
        )

    def _is_ready_to_start(self) -> bool:
        bot_id, secret, _, cfg = self._credentials()
        return bool(cfg.get("enabled") and bot_id and secret)

    def _resolve_ws_url(self) -> str:
        return self._credentials()[2]

    def _is_configured(self) -> bool:
        bot_id, secret, _, _ = self._credentials()
        return bool(bot_id and secret)

    def _status_extra(self) -> dict[str, Any]:
        return {"bot_id": self._credentials()[0]}

    async def _on_ws_open(self, ws: Any) -> bool:
        bot_id, secret, _, _ = self._credentials()
        await ws.send(
            json.dumps(
                {
                    "cmd": "aibot_subscribe",
                    "headers": {"req_id": _req_id("aibot_subscribe")},
                    "body": {"bot_id": bot_id, "secret": secret},
                },
                ensure_ascii=False,
            )
        )
        raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
        ack = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        if int(ack.get("errcode") or 0) != 0:
            raise RuntimeError(str(ack.get("errmsg") or f"errcode={ack.get('errcode')}"))
        return True

    def _build_heartbeat_frame(self) -> dict[str, Any]:
        return {"cmd": "ping", "headers": {"req_id": _req_id("ping")}}

    async def _on_ws_frame(self, ws: Any, frame: dict[str, Any]) -> bool:
        cmd = str(frame.get("cmd") or "")
        body = frame.get("body")
        if not isinstance(body, dict):
            return True

        if cmd == "aibot_msg_callback":
            await asyncio.to_thread(self._handle_msg_callback, body)
        elif cmd == "aibot_event_callback":
            await self._handle_event_callback(ws, frame, body)
        return True

    def _handle_msg_callback(self, body: dict[str, Any]) -> None:
        sender = body.get("from") if isinstance(body.get("from"), dict) else {}
        userid = str(sender.get("userid") or "").strip()
        if not userid:
            return
        chattype = str(body.get("chattype") or "single")
        norm_chat = "dm" if chattype == "single" else chattype
        msgid = str(body.get("msgid") or uuid4().hex[:12])
        msg_type, text, urls, file_key, file_name = _extract_wecom_message(body)
        self._emit_inbound(
            event_id=msgid,
            peer_id=userid,
            chat_type=norm_chat,
            message_id=msgid,
            msg_type=msg_type,
            text=text,
            urls=urls,
            file_key=file_key,
            file_name=file_name,
            raw=body,
        )

    async def _handle_event_callback(self, ws: Any, frame: dict[str, Any], body: dict[str, Any]) -> None:
        event = body.get("event") if isinstance(body.get("event"), dict) else {}
        if event.get("eventtype") != "template_card_event":
            return
        card_ev = event.get("template_card_event") if isinstance(event.get("template_card_event"), dict) else {}
        event_key = str(card_ev.get("event_key") or "").strip()
        task_id = str(card_ev.get("task_id") or "").strip()
        sender = body.get("from") if isinstance(body.get("from"), dict) else {}
        userid = str(sender.get("userid") or "").strip()
        if not event_key or not userid:
            return

        act_name, payload = decode_action_key(event_key)
        res, updated_doc = await asyncio.to_thread(
            self._dispatch_card_action,
            peer_id=userid,
            action=act_name,
            payload=payload,
            raw=frame,
        )

        req_id = str((frame.get("headers") or {}).get("req_id") or "")
        if updated_doc is not None and req_id:
            await ws.send(
                json.dumps(
                    {
                        "cmd": "aibot_respond_update_msg",
                        "headers": {"req_id": req_id},
                        "body": {
                            "response_type": "update_template_card",
                            "template_card": _card_to_wecom_template(updated_doc, task_id=task_id),
                        },
                    },
                    ensure_ascii=False,
                )
            )
        elif req_id and res.toast_text and res.toast_type in ("warning", "error"):
            await ws.send(
                json.dumps(
                    {
                        "cmd": "aibot_respond_msg",
                        "headers": {"req_id": req_id},
                        "body": {
                            "msgtype": "stream",
                            "stream": {"id": _req_id("stream"), "finish": True, "content": res.toast_text[:300]},
                        },
                    },
                    ensure_ascii=False,
                )
            )

    # ---------- 出站发送 ----------

    def send_text(self, peer_id: str, text: str, *, reply_to: str = "") -> str:
        rid = _req_id("aibot_send_msg")
        self._send_ws_json(
            {
                "cmd": "aibot_send_msg",
                "headers": {"req_id": rid},
                "body": {"chatid": peer_id, "msgtype": "markdown", "markdown": {"content": text}},
            }
        )
        return rid

    def send_card(self, peer_id: str, card: CardDoc, *, reply_to: str = "") -> str:
        has_callback_btn = any(btn.action for _, btn in _wecom_buttons(card))
        if not has_callback_btn:
            return self.send_text(peer_id, render_card_markdown(card), reply_to=reply_to)
        rid = _req_id("aibot_send_msg")
        self._send_ws_json(
            {
                "cmd": "aibot_send_msg",
                "headers": {"req_id": rid},
                "body": {
                    "chatid": peer_id,
                    "msgtype": "template_card",
                    "template_card": _card_to_wecom_template(card),
                },
            }
        )
        return rid



    def download_file(self, message_id: str, file_key: str) -> bytes:
        url, _, aes_key = (file_key or "").partition("\n")
        raw = self._http_get_bytes(url)
        return _decrypt_wecom_file(raw, aes_key.strip()) if aes_key.strip() else raw

    def send_file(self, peer_id: str, filename: str, data: bytes, *, reply_to: str = "") -> str:
        fname, _ = self._prepare_outbound_file(filename, data, max_bytes=100 * _WECOM_UPLOAD_CHUNK)
        total_chunks = (len(data) + _WECOM_UPLOAD_CHUNK - 1) // _WECOM_UPLOAD_CHUNK

        init_ack = self._send_ws_and_wait(
            {
                "cmd": "aibot_upload_media_init",
                "headers": {"req_id": _req_id("upload_init")},
                "body": {
                    "type": "file",
                    "filename": fname,
                    "total_size": len(data),
                    "total_chunks": total_chunks,
                    "md5": hashlib.md5(data).hexdigest(),
                },
            }
        )
        upload_id = str((init_ack.get("body") or {}).get("upload_id") or "").strip()
        if not upload_id:
            raise WorkspaceError("企业微信上传初始化未返回 upload_id", 502)

        for idx in range(total_chunks):
            chunk = data[idx * _WECOM_UPLOAD_CHUNK : (idx + 1) * _WECOM_UPLOAD_CHUNK]
            self._send_ws_and_wait(
                {
                    "cmd": "aibot_upload_media_chunk",
                    "headers": {"req_id": _req_id("upload_chunk")},
                    "body": {
                        "upload_id": upload_id,
                        "chunk_index": idx,
                        "base64_data": base64.b64encode(chunk).decode("ascii"),
                    },
                }
            )

        fin_ack = self._send_ws_and_wait(
            {
                "cmd": "aibot_upload_media_finish",
                "headers": {"req_id": _req_id("upload_finish")},
                "body": {"upload_id": upload_id},
            }
        )
        media_id = str((fin_ack.get("body") or {}).get("media_id") or "").strip()
        if not media_id:
            raise WorkspaceError("企业微信上传完成未返回 media_id", 502)

        rid = _req_id("aibot_send_msg")
        self._send_ws_json(
            {
                "cmd": "aibot_send_msg",
                "headers": {"req_id": rid},
                "body": {"chatid": peer_id, "msgtype": "file", "file": {"media_id": media_id}},
            }
        )
        return rid


def create_plugin() -> WecomPlugin:
    return WecomPlugin()
