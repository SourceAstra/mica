"""飞书官方一键创建/绑定应用（对齐 larksuite/oapi-sdk-go scene/registration 协议，纯 httpx 实现）。"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import gzip
import json
import threading
import time
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from uuid import uuid4

from mica.ingest.http_client import build_http_client

from mica.channels.base import qr_svg_data_url as _qr_svg_data_url
from mica.channels.protocol import QrLoginState
from mica.knowledge import runlog
from mica.knowledge.workspace import WorkspaceError

FEISHU_REG_URL = "https://accounts.feishu.cn/oauth/v1/app/registration"
LARK_REG_URL = "https://accounts.larksuite.com/oauth/v1/app/registration"
_APP_NAME = "Mica"
_APP_DESC = "Mica 个人知识工作台助手"
_MINIMAL_ADDONS: dict[str, Any] = {
    "preset": False,
    "scopes": {
        "tenant": ["im:message", "im:message.p2p_msg:readonly", "im:message:send_as_bot", "im:resource"],
    },
    "events": {
        "items": {"tenant": ["im.message.receive_v1"]},
    },
    "callbacks": {
        "items": ["card.action.trigger"],
    },
}
_DEFAULT_TTL_SEC = 600.0
_MIN_POLL_INTERVAL = 2.5


def _encode_addons(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(gzip.compress(raw)).rstrip(b"=").decode("ascii")


def _build_qr_url(raw_url: str) -> str:
    parsed = urlparse(raw_url)
    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    params.update(
        {
            "from": "sdk",
            "tp": "sdk",
            "source": "mica",
            "name": _APP_NAME,
            "desc": _APP_DESC,
            "addons": _encode_addons(_MINIMAL_ADDONS),
        }
    )
    return urlunparse(parsed._replace(query=urlencode(params)))


@dataclass
class _RegSession:
    qr_id: str
    device_code: str
    qr_url: str
    qr_data_url: str
    reg_url: str = FEISHU_REG_URL
    switched_domain: bool = False
    interval: float = 5.0
    expires_at: float = field(default_factory=lambda: time.monotonic() + _DEFAULT_TTL_SEC)
    last_poll_at: float = 0.0
    polling: bool = False
    status: str = "wait"
    app_id: str = ""
    open_id: str = ""
    message: str = "请使用手机飞书扫描二维码，在确认页新建「Mica」或选择已有机器人…"

    def to_state(self) -> QrLoginState:
        return QrLoginState(
            status=self.status,
            qr_id=self.qr_id,
            qr_url=self.qr_url,
            qr_data_url=self.qr_data_url,
            bot_id=self.app_id,
            user_id=self.open_id,
            message=self.message,
        )


def _post_registration(reg_url: str, data: dict[str, str], timeout: float = 15.0) -> tuple[int, dict[str, Any]]:
    with build_http_client(timeout, target_url=reg_url, allow_proxy=False, follow_redirects=True) as client:
        resp = client.post(
            reg_url,
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
    try:
        body = resp.json()
    except ValueError:
        body = {}
    return resp.status_code, body if isinstance(body, dict) else {}


class FeishuBootstrapManager:
    """飞书官方设备码扫码注册管理器，直接复用 QrLoginState 协议。"""

    def __init__(
        self,
        *,
        on_credentials: Callable[[str, str, str], None],
        post_fn: Callable[[str, dict[str, str]], tuple[int, dict[str, Any]]] | None = None,
    ) -> None:
        self._on_credentials = on_credentials
        self._post = post_fn or (lambda url, data: _post_registration(url, data))
        self._lock = threading.Lock()
        self._sessions: dict[str, _RegSession] = {}

    def start(self) -> QrLoginState:
        try:
            code, body = self._post(
                FEISHU_REG_URL,
                {
                    "action": "begin",
                    "archetype": "PersonalAgent",
                    "auth_method": "client_secret",
                    "request_user_info": "open_id",
                },
            )
        except Exception as exc:
            raise WorkspaceError(f"请求飞书扫码注册失败：{exc}", 502) from exc

        device_code = str(body.get("device_code") or "").strip()
        raw_url = str(body.get("verification_uri_complete") or body.get("verification_uri") or "").strip()
        if code != 200 or not device_code or not raw_url:
            detail = str(body.get("error_description") or body.get("error") or f"HTTP {code}")
            raise WorkspaceError(f"获取飞书扫码二维码失败：{detail}", 502)

        qr_url = _build_qr_url(raw_url)
        expires_in = float(body.get("expire_in") or body.get("expires_in") or _DEFAULT_TTL_SEC)
        interval = max(_MIN_POLL_INTERVAL, float(body.get("interval") or 5.0))
        qr_id = uuid4().hex[:16]
        sess = _RegSession(
            qr_id=qr_id,
            device_code=device_code,
            qr_url=qr_url,
            qr_data_url=_qr_svg_data_url(qr_url),
            interval=interval,
            expires_at=time.monotonic() + min(expires_in, 3600.0),
        )
        now = time.monotonic()
        with self._lock:
            for k, old in list(self._sessions.items()):
                if now > old.expires_at or old.status in ("confirmed", "expired", "error"):
                    self._sessions.pop(k, None)
            self._sessions[qr_id] = sess
        runlog.log("FEISHU_REG", qr_id[:6], "begin")
        return sess.to_state()

    def poll(self, qr_id: str) -> QrLoginState:
        # 同一会话任一时刻仅允许一个在途轮询，慢网下不会并发重复回调凭证。
        with self._lock:
            sess = self._sessions.get(qr_id)
            if sess is not None:
                if sess.polling:
                    return sess.to_state()
                sess.polling = True
        try:
            return self._poll_once(qr_id)
        finally:
            if sess is not None:
                with self._lock:
                    sess.polling = False

    def _poll_once(self, qr_id: str) -> QrLoginState:
        with self._lock:
            sess = self._sessions.get(qr_id)
            if sess is None:
                return QrLoginState(status="expired", qr_id=qr_id, message="二维码已过期，请重新生成。")
            if sess.status in ("confirmed", "expired", "error"):
                return sess.to_state()
            now = time.monotonic()
            if now >= sess.expires_at:
                sess.status = "expired"
                sess.message = "二维码已过期，请重新点击生成。"
                return sess.to_state()
            if now - sess.last_poll_at < sess.interval:
                return sess.to_state()
            sess.last_poll_at = now
            device_code, reg_url, switched = sess.device_code, sess.reg_url, sess.switched_domain

        try:
            code, body = self._post(reg_url, {"action": "poll", "device_code": device_code})
            user_info = body.get("user_info") if isinstance(body.get("user_info"), dict) else {}
            brand = str(user_info.get("tenant_brand") or body.get("tenant_brand") or "").strip().lower()
            if brand == "lark" and not switched:
                with self._lock:
                    sess.reg_url = LARK_REG_URL
                    sess.switched_domain = True
                code, body = self._post(LARK_REG_URL, {"action": "poll", "device_code": device_code})
                user_info = body.get("user_info") if isinstance(body.get("user_info"), dict) else {}
        except Exception as exc:
            runlog.log("FEISHU_REG", qr_id[:6], "poll_err", error=str(exc)[:120])
            with self._lock:
                sess.message = f"网络抖动重试中：{str(exc)[:80]}"
                return sess.to_state()

        client_id = str(body.get("client_id") or "").strip()
        client_secret = str(body.get("client_secret") or "").strip()
        if code == 200 and client_id and client_secret:
            open_id = str(user_info.get("open_id") or "").strip()
            self._on_credentials(client_id, client_secret, open_id)
            with self._lock:
                sess.app_id = client_id
                sess.open_id = open_id
                sess.status = "confirmed"
                sess.message = (
                    f"飞书机器人（{client_id}）已完成授权并自动绑定你的 open_id，可直接点击「发送测试消息」验证！"
                    if open_id
                    else f"飞书机器人（{client_id}）已完成授权！请在手机飞书给它发一句「你好」完成白名单自动绑定。"
                )
                runlog.log("FEISHU_REG", qr_id[:6], "confirmed", app_id=client_id, has_open_id=bool(open_id))
                return sess.to_state()

        err = str(body.get("error") or "").strip()
        desc = str(body.get("error_description") or "").strip()
        with self._lock:
            if err == "slow_down":
                sess.interval = min(sess.interval + 5.0, 20.0)
                return sess.to_state()
            if err in ("authorization_pending", ""):
                if desc:
                    sess.status = "scaned"
                    sess.message = "已扫码，请在手机飞书确认页点击确认…"
                return sess.to_state()
            if err == "expired_token":
                sess.status = "expired"
                sess.message = "二维码已过期，请重新点击生成。"
                return sess.to_state()
            if err == "access_denied":
                sess.status = "error"
                sess.message = "已取消飞书机器人创建授权。"
                return sess.to_state()
            sess.status = "error"
            sess.message = f"飞书注册未完成：{desc or err or f'HTTP {code}'}（也可在下方手动填写 App ID / App Secret）"
            runlog.log("FEISHU_REG", qr_id[:6], "error", err=err, desc=desc[:100])
            return sess.to_state()
