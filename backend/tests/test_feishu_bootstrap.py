"""飞书官方 RFC 8628 设备码扫码注册单元测试（对齐 oapi-sdk-go scene/registration）。"""

from __future__ import annotations

import base64
import gzip
import json
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from mica.channels.plugins.feishu.bootstrap import FEISHU_REG_URL, LARK_REG_URL, FeishuBootstrapManager
from mica.channels.plugins.feishu.plugin import FeishuPlugin
from mica.knowledge.workspace import WorkspaceError


def test_feishu_reg_qr_url_encodes_preset_and_minimal_addons() -> None:
    def fake_post(url: str, data: dict[str, str]) -> tuple[int, dict[str, Any]]:
        assert url == FEISHU_REG_URL
        assert data == {
            "action": "begin",
            "archetype": "PersonalAgent",
            "auth_method": "client_secret",
            "request_user_info": "open_id",
        }
        return 200, {
            "device_code": "dev_001",
            "verification_uri_complete": "https://open.feishu.cn/page/launcher?user_code=ABCD-1234",
            "expires_in": 600,
            "interval": 5,
        }

    mgr = FeishuBootstrapManager(on_credentials=lambda *_: None, post_fn=fake_post)
    init = mgr.start()
    qs = parse_qs(urlparse(init.qr_url).query)
    assert qs["user_code"] == ["ABCD-1234"]
    assert qs["name"] == ["Mica"]
    assert "createOnly" not in qs  # 允许新建或选择已有机器人
    encoded = qs["addons"][0]
    padded = encoded + "=" * (-len(encoded) % 4)
    addons = json.loads(gzip.decompress(base64.urlsafe_b64decode(padded)).decode("utf-8"))
    assert addons["preset"] is False
    assert "im:message:send_as_bot" in addons["scopes"]["tenant"]
    assert "im:resource" in addons["scopes"]["tenant"]
    assert addons["events"]["items"]["tenant"] == ["im.message.receive_v1"]
    assert addons["callbacks"]["items"] == ["card.action.trigger"]


def test_feishu_reg_poll_confirmed_with_open_id() -> None:
    saved: list[tuple[str, str, str]] = []
    poll_responses: list[tuple[int, dict[str, Any]]] = [
        (400, {"error": "authorization_pending", "error_description": ""}),
        (400, {"error": "authorization_pending", "error_description": "zh-CN"}),
        (400, {"error": "slow_down", "error_description": ""}),
        (
            200,
            {
                "client_id": "cli_new1234567890",
                "client_secret": "sec_abcdef1234567890abcdef123456",
                "user_info": {"open_id": "ou_owner_001", "tenant_brand": "feishu"},
            },
        ),
    ]

    def fake_post(url: str, data: dict[str, str]) -> tuple[int, dict[str, Any]]:
        if data["action"] == "begin":
            return 200, {
                "device_code": "dev_001",
                "verification_uri_complete": "https://open.feishu.cn/page/launcher?user_code=ABCD-1234",
                "expires_in": 600,
                "interval": 2,
            }
        return poll_responses.pop(0)

    mgr = FeishuBootstrapManager(
        on_credentials=lambda cid, sec, oid: saved.append((cid, sec, oid)),
        post_fn=fake_post,
    )
    init = mgr.start()
    assert init.status == "wait"
    assert init.qr_data_url == "" or init.qr_data_url.startswith("data:image/svg+xml")

    assert mgr.poll(init.qr_id).status == "wait"
    mgr._sessions[init.qr_id].last_poll_at = 0.0
    assert mgr.poll(init.qr_id).status == "scaned"
    mgr._sessions[init.qr_id].last_poll_at = 0.0
    assert mgr.poll(init.qr_id).status == "scaned"
    assert mgr._sessions[init.qr_id].interval >= 7.5
    mgr._sessions[init.qr_id].last_poll_at = 0.0
    s4 = mgr.poll(init.qr_id)
    assert s4.status == "confirmed"
    assert s4.bot_id == "cli_new1234567890"
    assert s4.user_id == "ou_owner_001"
    assert saved == [("cli_new1234567890", "sec_abcdef1234567890abcdef123456", "ou_owner_001")]


def test_feishu_reg_switches_to_lark_domain_seamlessly() -> None:
    seen_urls: list[str] = []
    saved: list[tuple[str, str, str]] = []

    def fake_post(url: str, data: dict[str, str]) -> tuple[int, dict[str, Any]]:
        seen_urls.append(url)
        if data["action"] == "begin":
            return 200, {
                "device_code": "dev_same",
                "verification_uri_complete": "https://open.feishu.cn/page/launcher?user_code=SAME",
            }
        if url == FEISHU_REG_URL:
            return 400, {"error": "authorization_pending", "user_info": {"tenant_brand": "lark"}}
        return 200, {
            "client_id": "cli_lark_001",
            "client_secret": "sec_lark_001",
            "user_info": {"open_id": "ou_lark_1", "tenant_brand": "lark"},
        }

    mgr = FeishuBootstrapManager(on_credentials=lambda c, s, o: saved.append((c, s, o)), post_fn=fake_post)
    init = mgr.start()
    s = mgr.poll(init.qr_id)
    assert s.status == "confirmed"
    assert seen_urls == [FEISHU_REG_URL, FEISHU_REG_URL, LARK_REG_URL]
    assert saved == [("cli_lark_001", "sec_lark_001", "ou_lark_1")]


def test_feishu_reg_expired_denied_and_http_error() -> None:
    def fake_post(url: str, data: dict[str, str]) -> tuple[int, dict[str, Any]]:
        if data["action"] == "begin":
            return 200, {"device_code": "d", "verification_uri_complete": "https://open.feishu.cn/page/launcher?user_code=X"}
        return 400, {"error": "access_denied"}

    mgr = FeishuBootstrapManager(on_credentials=lambda *_: None, post_fn=fake_post)
    init = mgr.start()
    assert mgr.poll(init.qr_id).status == "error"
    assert mgr.poll("nonexistent").status == "expired"

    bad = FeishuBootstrapManager(on_credentials=lambda *_: None, post_fn=lambda *_: (503, {}))
    with pytest.raises(WorkspaceError):
        bad.start()


def test_feishu_plugin_activate_saves_open_id_or_opens_auto_bind() -> None:
    class _FakeRuntime:
        def __init__(self) -> None:
            self.cfg: dict[str, Any] = {}
            self.secrets: dict[str, str] = {}

        def get_config(self, _cid: str) -> dict[str, Any]:
            return dict(self.cfg)

        def get_secret(self, _cid: str, key: str) -> str:
            return self.secrets.get(key, "")

        def save_secret(self, _cid: str, key: str, value: str) -> None:
            self.secrets[key] = value

        def save_config_raw(self, _cid: str, cfg: dict[str, Any]) -> None:
            self.cfg = dict(cfg)

    rt = _FakeRuntime()
    plugin = FeishuPlugin()
    plugin.bind(rt)  # type: ignore[arg-type]

    plugin._activate_bootstrapped_credentials("cli_a", "sec_a", "")
    assert rt.cfg["app_id"] == "cli_a"
    assert plugin._auto_bind_active() is True
    plugin.validate_config(rt.cfg, {"app_secret": "sec_a"})

    rt.cfg = {}
    plugin._auto_bind_until = 0.0
    plugin._activate_bootstrapped_credentials("cli_b", "sec_b", "ou_direct_123")
    assert rt.cfg["allowed_peers"] == ["ou_direct_123"]
    assert plugin._auto_bind_active() is False
