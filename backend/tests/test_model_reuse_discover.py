"""测试复用已配置模型凭据进行同源模型发现、探活与免密入池。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mica.knowledge import settings as settings_mod
from mica.knowledge.settings import SettingsStore
from mica.knowledge.workspace import WorkspaceStore


def _make_settings(tmp_path: Path) -> SettingsStore:
    store = WorkspaceStore(tmp_path / "ws")
    store.open()
    st = SettingsStore(store)
    st.open()
    return st


def test_discover_and_probe_reuse_saved_key_same_endpoint_only(tmp_path: Path, monkeypatch) -> None:
    st = _make_settings(tmp_path)
    st.save_model_pool({
        "models": [{
            "uid": "src_1",
            "label": "model-a",
            "model_id": "model-a",
            "provider": "openai",
            "protocol": "openai",
            "base_url": "https://api.example.com/v1",
            "new_api_key": "sk-secret-reuse-1234",
            "enabled": True,
        }],
        "active_model_uid": "src_1",
    })

    seen_headers: list[dict[str, str]] = []

    class _FakeResponse:
        status_code = 200
        text = '{"data":[{"id":"model-a"},{"id":"model-b"}]}'

        def json(self) -> dict[str, Any]:
            return {"data": [{"id": "model-a"}, {"id": "model-b"}]}

    class _FakeClient:
        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def get(self, url: str, headers: dict[str, str] | None = None) -> _FakeResponse:
            seen_headers.append(dict(headers or {}))
            return _FakeResponse()

    monkeypatch.setattr(settings_mod, "_build_http_client", lambda *a, **kw: _FakeClient())

    # 1. 同源端点传 existing_uid 不传明文 api_key，应自动携带已保存密钥
    res = st.discover_models(
        base_url="https://api.example.com/v1",
        protocol="openai",
        existing_uid="src_1",
    )
    assert res["ok"] is True
    assert res["models"] == ["model-a", "model-b"]
    assert seen_headers[-1].get("Authorization") == "Bearer sk-secret-reuse-1234"

    # 2. 换了不同域名，禁止把 src_1 的密钥发出去
    seen_headers.clear()
    st.discover_models(
        base_url="https://evil.example.net/v1",
        protocol="openai",
        existing_uid="src_1",
    )
    assert "Authorization" not in seen_headers[-1]

    # 3. test_model_entry 支持 existing_uid 探活新模型 ID（同源允许、异源拒绝）
    probed: list[tuple[str, str]] = []

    def _fake_invoke_chat(**kwargs: Any) -> str:
        probed.append((kwargs["model_id"], kwargs["api_key"]))
        return "你好，我是 model-b。"

    monkeypatch.setattr(st, "_invoke_chat", _fake_invoke_chat)
    ok_probe = st.test_model_entry({
        "existing_uid": "src_1",
        "model_id": "model-b",
        "base_url": "https://api.example.com/v1",
        "protocol": "openai",
    })
    assert ok_probe["ok"] is True
    assert probed == [("model-b", "sk-secret-reuse-1234")]

    bad_probe = st.test_model_entry({
        "existing_uid": "src_1",
        "model_id": "model-b",
        "base_url": "https://evil.example.net/v1",
        "protocol": "openai",
    })
    assert bad_probe["ok"] is False
    assert bad_probe["category"] == "auth"


def test_save_model_pool_copy_key_from_uid_persists_independently_and_guards_host(tmp_path: Path) -> None:
    st = _make_settings(tmp_path)
    first = st.save_model_pool({
        "models": [{
            "uid": "src_1",
            "label": "model-a",
            "model_id": "model-a",
            "provider": "openai",
            "protocol": "openai",
            "base_url": "https://api.example.com/v1",
            "new_api_key": "sk-secret-copy-9999",
            "enabled": True,
        }],
        "active_model_uid": "src_1",
    })

    # 基于 src_1 免填密钥加入 model-b，同时验证重复添加 model-a 会去重，异源域名不复制密钥
    second = st.save_model_pool({
        "revision_id": first["revision_id"],
        "models": [
            *first["models"],
            {
                "uid": "new_b",
                "label": "model-b",
                "model_id": "model-b",
                "provider": "openai",
                "protocol": "openai",
                "base_url": "https://api.example.com/v1",
                "copy_key_from_uid": "src_1",
                "enabled": True,
            },
            {
                "uid": "dup_a",
                "label": "model-a-2",
                "model_id": "model-a",
                "provider": "openai",
                "protocol": "openai",
                "base_url": "https://api.example.com/v1",
                "copy_key_from_uid": "src_1",
                "enabled": True,
            },
            {
                "uid": "evil_c",
                "label": "model-c",
                "model_id": "model-c",
                "provider": "openai",
                "protocol": "openai",
                "base_url": "https://other.example.net/v1",
                "copy_key_from_uid": "src_1",
                "enabled": True,
            },
        ],
        "active_model_uid": "src_1",
    })

    by_uid = {m["uid"]: m for m in second["models"]}
    assert "dup_a" not in by_uid
    assert by_uid["new_b"]["api_key_configured"] is True
    assert "copy_key_from_uid" not in by_uid["new_b"]
    assert by_uid["evil_c"]["api_key_configured"] is False
    assert st._resolve_key(existing_uid="new_b") == "sk-secret-copy-9999"
    assert st._resolve_key(existing_uid="evil_c") == ""

    # 删除原模型 src_1 后，new_b 仍独立保留密钥可用
    third = st.save_model_pool({
        "revision_id": second["revision_id"],
        "models": [by_uid["new_b"]],
        "active_model_uid": "new_b",
    })
    assert [m["uid"] for m in third["models"]] == ["new_b"]
    assert st._resolve_key(existing_uid="new_b") == "sk-secret-copy-9999"
