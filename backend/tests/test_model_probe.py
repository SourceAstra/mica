"""模型连通探针（设置页「测试」按钮）合成回归测试。

只验证探针自身的请求构造与结果字段，全部走 monkeypatch，不发起真实模型调用。
对应 2026-12-06 改动：探针话术改为「50 字自我介绍」、max_tokens 提升、
返回增加 reply_preview 字段（此前前端读 reply_preview 而后端只回 reply，回复从不显示）。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from mica.knowledge.profile import ProfileStore
from mica.knowledge.settings import SettingsStore
from mica.knowledge.workspace import WorkspaceStore


def _make_settings(tmp_path: Path) -> SettingsStore:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    profiles = ProfileStore(ws.connection)
    profiles.open()
    settings = SettingsStore(ws, profile_provider=profiles.current)
    settings.open()
    return settings


def test_probe_uses_intro_prompt_and_returns_reply_preview(tmp_path: Path, monkeypatch) -> None:
    settings = _make_settings(tmp_path)
    captured: dict[str, Any] = {}

    def fake_invoke_chat(**kwargs: Any) -> str:
        captured.update(kwargs)
        # 超过 120 字，验证 reply / reply_preview 两级截断
        return "你好，我是 Mica 连通性测试用的探针模型，很高兴认识你，这条回复用来验证截断。" * 3

    monkeypatch.setattr(settings, "_invoke_chat", fake_invoke_chat)
    result = settings.test_model_entry({
        "model_id": "probe-model",
        "base_url": "https://api.example.com/v1",
        "protocol": "openai",
        "api_key": "sk-probe-test",
    })

    assert result["ok"] is True
    assert result["category"] == "connected"
    # 探针话术：50 字自我介绍（用户可在结果里看到模型真实输出，而不是一句 OK）
    assert captured["system"] == "这是一次连通性测试，请直接回答。"
    assert captured["messages"] == [{"role": "user", "content": "请用50字左右简单介绍一下你自己。"}]
    assert captured["max_tokens"] == 256
    assert captured["usage_app"] == "connection_test"
    assert captured["model_id"] == "probe-model"
    assert captured["api_key"] == "sk-probe-test"
    assert result["reply_preview"] == result["reply_preview"][:120]
    assert len(result["reply_preview"]) > len(result["reply"])  # 两级截断都在生效
    assert len(result["reply"]) <= 80
    assert result["reply_preview"].startswith(result["reply"])  # reply 是 reply_preview 的前缀截断


def test_probe_requires_credential_for_remote_models(tmp_path: Path, monkeypatch) -> None:
    settings = _make_settings(tmp_path)

    def fail_invoke(**_kwargs: Any) -> str:
        raise AssertionError("远程模型未配置密钥时不应发起模型调用")

    monkeypatch.setattr(settings, "_invoke_chat", fail_invoke)
    result = settings.test_model_entry({
        "model_id": "probe-model",
        "base_url": "https://api.example.com/v1",
        "protocol": "openai",
        "api_key": "",
    })

    assert result["ok"] is False
    assert result["category"] == "auth"
    assert "API Key" in result["error"]


def test_probe_allows_keyless_local_ollama(tmp_path: Path, monkeypatch) -> None:
    settings = _make_settings(tmp_path)
    monkeypatch.setattr(settings, "_invoke_chat", lambda **_kwargs: "本机模型向你问好")

    result = settings.test_model_entry({
        "model_id": "llama3",
        "base_url": "http://127.0.0.1:11434",
        "protocol": "ollama",
    })

    assert result["ok"] is True
    assert result["reply_preview"] == "本机模型向你问好"


def test_probe_rejects_invalid_base_url_or_missing_model_id(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)

    missing_id = settings.test_model_entry({"model_id": "", "base_url": "https://api.example.com"})
    assert missing_id["ok"] is False
    assert missing_id["category"] == "configuration"

    bad_url = settings.test_model_entry({"model_id": "m", "base_url": "not-a-url"})
    assert bad_url["ok"] is False
    assert bad_url["category"] == "configuration"
