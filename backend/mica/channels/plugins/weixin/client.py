"""Tencent iLink Bot HTTP/JSON 协议客户端（纯 httpx 实现，零 Node.js 依赖）。"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import json
import os
import struct
import threading
import time
from typing import Any
from urllib.parse import quote, urlsplit
from uuid import uuid4

import httpx

from mica.ingest.http_client import build_http_client

from mica.channels.base import qr_svg_data_url as _qr_svg_data_url
from mica.channels.protocol import QrLoginState
from mica.knowledge.workspace import WorkspaceError

FIXED_BASE_URL = "https://ilinkai.weixin.qq.com"


def _safe_weixin_base_url(raw: str) -> str:
    """仅接受 *.weixin.qq.com 的 https 根地址，否则回退固定域，防止 bot_token 随重定向泄露。"""
    try:
        parts = urlsplit((raw or "").strip())
        host = (parts.hostname or "").lower()
        ok = (
            parts.scheme == "https" and (host == "weixin.qq.com" or host.endswith(".weixin.qq.com"))
            and parts.username is None and parts.password is None and parts.port in (None, 443)
        )
    except ValueError:
        return FIXED_BASE_URL
    return f"https://{host}" if ok else FIXED_BASE_URL


ILINK_APP_ID = "bot"
CHANNEL_VERSION = "2.1.1"
ILINK_APP_CLIENT_VERSION = str((2 << 16) | (1 << 8) | 1)  # "131329"
DEFAULT_BOT_TYPE = "3"
_QR_TTL_SEC = 300.0


def _random_wechat_uin() -> str:
    uint32 = struct.unpack(">I", os.urandom(4))[0]
    return base64.b64encode(str(uint32).encode("utf-8")).decode("ascii")


def _common_headers() -> dict[str, str]:
    return {
        "iLink-App-Id": ILINK_APP_ID,
        "iLink-App-ClientVersion": ILINK_APP_CLIENT_VERSION,
    }


def _post_headers(token: str = "") -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "AuthorizationType": "ilink_bot_token",
        "X-WECHAT-UIN": _random_wechat_uin(),
        **_common_headers(),
    }
    clean_tok = token.strip()
    if clean_tok:
        headers["Authorization"] = f"Bearer {clean_tok}"
    return headers


def _base_info() -> dict[str, str]:
    return {"channel_version": CHANNEL_VERSION}



@dataclass
class _ActiveQrSession:
    qr_id: str
    qrcode: str
    qr_url: str
    qr_data_url: str
    base_url: str
    created_at: float


class ILinkClient:
    """无状态 iLink Bot API 封装 + 线程安全扫码会话表。"""

    def __init__(self) -> None:
        self._qr_lock = threading.Lock()
        self._qr_sessions: dict[str, _ActiveQrSession] = {}

    def _purge_expired_qr(self) -> None:
        now = time.monotonic()
        expired = [k for k, v in self._qr_sessions.items() if now - v.created_at >= _QR_TTL_SEC]
        for k in expired:
            self._qr_sessions.pop(k, None)

    def start_qr_login(self) -> QrLoginState:
        with self._qr_lock:
            self._purge_expired_qr()
        url = f"{FIXED_BASE_URL}/ilink/bot/get_bot_qrcode?bot_type={quote(DEFAULT_BOT_TYPE)}"
        try:
            with build_http_client(8.0, target_url=url, allow_proxy=False) as client:
                resp = client.get(url, headers=_common_headers())
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            raise WorkspaceError(f"获取微信登录二维码失败：{exc}", 502) from exc

        qrcode = str(data.get("qrcode") or "").strip()
        qr_url = str(data.get("qrcode_img_content") or "").strip()
        if not qrcode or not qr_url:
            raise WorkspaceError("微信 iLink 返回的二维码数据不完整", 502)

        qr_id = uuid4().hex[:16]
        qr_data_url = _qr_svg_data_url(qr_url)
        with self._qr_lock:
            self._qr_sessions[qr_id] = _ActiveQrSession(
                qr_id=qr_id,
                qrcode=qrcode,
                qr_url=qr_url,
                qr_data_url=qr_data_url,
                base_url=FIXED_BASE_URL,
                created_at=time.monotonic(),
            )
        return QrLoginState(
            status="wait",
            qr_id=qr_id,
            qr_url=qr_url,
            qr_data_url=qr_data_url,
            message="请使用个人微信扫描二维码并在手机端确认登录。",
        )

    def poll_qr_status(self, qr_id: str) -> tuple[QrLoginState, dict[str, str]]:
        """执行单次二维码状态轮询；返回 `(QrLoginState, credentials_patch)`。"""
        with self._qr_lock:
            self._purge_expired_qr()
            sess = self._qr_sessions.get(qr_id)
        if sess is None:
            return (
                QrLoginState(status="expired", qr_id=qr_id, message="二维码已过期，请点击重新生成。"),
                {},
            )

        url = f"{sess.base_url.rstrip('/')}/ilink/bot/get_qrcode_status?qrcode={quote(sess.qrcode)}"
        try:
            with build_http_client(20.0, target_url=url, allow_proxy=False) as client:
                resp = client.get(url, headers=_common_headers())
                resp.raise_for_status()
                data = resp.json()
        except httpx.TimeoutException:
            return (
                QrLoginState(status="wait", qr_id=qr_id, qr_url=sess.qr_url, qr_data_url=sess.qr_data_url, message="等待微信扫码…"),
                {},
            )
        except Exception as exc:
            return (
                QrLoginState(status="wait", qr_id=qr_id, qr_url=sess.qr_url, qr_data_url=sess.qr_data_url, message=f"网络抖动重试中：{exc}"),
                {},
            )

        status = str(data.get("status") or "wait")
        if status == "scaned_but_redirect":
            redirect_host = str(data.get("redirect_host") or "").strip()
            if redirect_host:
                with self._qr_lock:
                    if qr_id in self._qr_sessions:
                        self._qr_sessions[qr_id].base_url = _safe_weixin_base_url(f"https://{redirect_host}")
            return (
                QrLoginState(status="scaned", qr_id=qr_id, qr_url=sess.qr_url, qr_data_url=sess.qr_data_url, message="已扫码，请在手机微信上点击确认…"),
                {},
            )
        if status == "scaned":
            return (
                QrLoginState(status="scaned", qr_id=qr_id, qr_url=sess.qr_url, qr_data_url=sess.qr_data_url, message="已扫码，请在手机微信上点击确认…"),
                {},
            )
        if status == "expired":
            with self._qr_lock:
                self._qr_sessions.pop(qr_id, None)
            return (
                QrLoginState(status="expired", qr_id=qr_id, message="二维码已过期，请点击重新生成。"),
                {},
            )
        if status == "confirmed":
            with self._qr_lock:
                self._qr_sessions.pop(qr_id, None)
            bot_token = str(data.get("bot_token") or "").strip()
            bot_id = str(data.get("ilink_bot_id") or "").strip()
            user_id = str(data.get("ilink_user_id") or "").strip()
            base_url = _safe_weixin_base_url(str(data.get("baseurl") or FIXED_BASE_URL))
            if not bot_token:
                return (
                    QrLoginState(status="error", qr_id=qr_id, message="微信已确认但未返回有效 bot_token，请重试。"),
                    {},
                )
            return (
                QrLoginState(
                    status="confirmed",
                    qr_id=qr_id,
                    bot_id=bot_id,
                    user_id=user_id,
                    message="微信授权成功，已自动启用个人私聊白名单与长轮询监听。",
                ),
                {
                    "bot_token": bot_token,
                    "bot_id": bot_id,
                    "user_id": user_id,
                    "base_url": base_url,
                },
            )

        return (
            QrLoginState(status="wait", qr_id=qr_id, qr_url=sess.qr_url, qr_data_url=sess.qr_data_url, message="等待微信扫码…"),
            {},
        )

    def get_updates(
        self,
        *,
        base_url: str,
        token: str,
        sync_buf: str,
        timeout_sec: float = 36.0,
    ) -> dict[str, Any]:
        url = f"{(base_url or FIXED_BASE_URL).rstrip('/')}/ilink/bot/getupdates"
        payload = json.dumps(
            {"get_updates_buf": sync_buf or "", "base_info": _base_info()},
            ensure_ascii=False,
        )
        try:
            with build_http_client(timeout_sec, target_url=url, allow_proxy=False) as client:
                resp = client.post(url, headers=_post_headers(token), content=payload.encode("utf-8"))
                resp.raise_for_status()
                return resp.json()
        except httpx.TimeoutException:
            return {"ret": 0, "msgs": [], "get_updates_buf": sync_buf}

    def send_text(
        self,
        *,
        base_url: str,
        token: str,
        to_user_id: str,
        text: str,
        context_token: str = "",
    ) -> str:
        url = f"{(base_url or FIXED_BASE_URL).rstrip('/')}/ilink/bot/sendmessage"
        client_id = f"mica-wx-{uuid4().hex[:16]}"
        msg_obj: dict[str, Any] = {
            "from_user_id": "",
            "to_user_id": to_user_id,
            "client_id": client_id,
            "message_type": 2,
            "message_state": 2,
            "item_list": [{"type": 1, "text_item": {"text": text}}],
        }
        if context_token:
            msg_obj["context_token"] = context_token
        payload = json.dumps({"msg": msg_obj, "base_info": _base_info()}, ensure_ascii=False)
        with build_http_client(15.0, target_url=url, allow_proxy=False) as client:
            resp = client.post(url, headers=_post_headers(token), content=payload.encode("utf-8"))
            resp.raise_for_status()
            data = resp.json() if resp.text.strip() else {}
        ret = data.get("ret", 0)
        if ret and int(ret) != 0:
            errmsg = str(data.get("errmsg") or f"ret={ret}")
            if not context_token:
                raise WorkspaceError(
                    f"微信发送失败（{errmsg}）：iLink 协议需先由你在微信里向该机器人发一条消息建立会话上下文，之后即可正常收发。",
                    502,
                )
            raise WorkspaceError(f"微信发送失败：{errmsg}", 502)
        return client_id

    def get_config(self, *, base_url: str, token: str, user_id: str, context_token: str = "") -> str:
        url = f"{(base_url or FIXED_BASE_URL).rstrip('/')}/ilink/bot/getconfig"
        body: dict[str, Any] = {"ilink_user_id": user_id, "base_info": _base_info()}
        if context_token:
            body["context_token"] = context_token
        with build_http_client(8.0, target_url=url, allow_proxy=False) as client:
            resp = client.post(url, headers=_post_headers(token), content=json.dumps(body).encode("utf-8"))
            resp.raise_for_status()
            data = resp.json()
        return str(data.get("typing_ticket") or "").strip()

    def send_typing(self, *, base_url: str, token: str, user_id: str, typing_ticket: str, status: int) -> None:
        if not typing_ticket:
            return
        url = f"{(base_url or FIXED_BASE_URL).rstrip('/')}/ilink/bot/sendtyping"
        body = {
            "ilink_user_id": user_id,
            "typing_ticket": typing_ticket,
            "status": status,
            "base_info": _base_info(),
        }
        with build_http_client(8.0, target_url=url, allow_proxy=False) as client:
            client.post(url, headers=_post_headers(token), content=json.dumps(body).encode("utf-8"))
