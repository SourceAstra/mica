"""应用调度策略（主备/模型池）与睡梦独立池故障切换的合成回归测试。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from mica.knowledge.settings import SettingsStore
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore

_KEY_ENV = "TEST_STRATEGY_KEY"


def _make_settings(tmp_path: Path) -> SettingsStore:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    settings = SettingsStore(ws)
    settings.open()
    return settings


def _pool_body(app_configs: dict[str, Any] | None = None) -> dict[str, Any]:
    models = [
        {"uid": "aaa1", "label": "主备A", "model_id": "glm-5.2", "protocol": "openai",
         "base_url": "https://open.bigmodel.cn/api/paas/v4", "api_key_env": _KEY_ENV,
         "enabled": True, "max_output_tokens": 32768, "timeout_seconds": 30},
        {"uid": "bbb2", "label": "主备B", "model_id": "glm-5.2", "protocol": "openai",
         "base_url": "https://open.bigmodel.cn/api/paas/v4", "api_key_env": _KEY_ENV + "_B",
         "enabled": True, "max_output_tokens": 32768, "timeout_seconds": 30},
    ]
    body: dict[str, Any] = {
        "models": models,
        "active_model_uid": "aaa1",
        "apps": {"sleep": ["aaa1", "bbb2"], "screening": ["aaa1", "bbb2"]},
    }
    if app_configs:
        body["app_configs"] = app_configs
    return body


def test_sleep_app_registered_with_default_strategy(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path / "defaults")
    pool = settings.save_model_pool(_pool_body())
    assert "sleep" in pool["app_labels"]
    assert pool["app_configs"]["sleep"]["strategy"] == "primary_backup"
    assert pool["app_configs"]["screening"]["strategy"] == "primary_backup"


def test_app_pool_respects_strategy(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path / "strategy")
    settings.save_model_pool(_pool_body(app_configs={"screening": {"strategy": "pool"}}))
    pool = settings.get_model_pool()
    enabled = [m for m in pool["models"] if m["enabled"]]
    first = settings._app_pool(pool, "screening", enabled)
    second = settings._app_pool(pool, "screening", enabled)
    assert {first[0]["uid"], second[0]["uid"]} == {"aaa1", "bbb2"}  # 池策略轮换起点
    backup = settings._app_pool(pool, "sleep", enabled)
    assert [m["uid"] for m in backup] == ["aaa1", "bbb2"]  # 主备保持用户排序


def test_bounded_review_fails_over_on_429(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _make_settings(tmp_path / "failover")
    settings.save_model_pool(_pool_body())
    monkeypatch.setenv(_KEY_ENV, "ka")
    monkeypatch.setenv(_KEY_ENV + "_B", "kb")

    def fake_invoke(**kwargs: Any) -> str:
        if kwargs["api_key"] == "ka":
            raise WorkspaceError("HTTP 429 rate limit", 429)
        return "ok-reply"

    monkeypatch.setattr(settings, "_invoke_chat", fake_invoke)
    result = settings.invoke_bounded_review(
        system="sys", messages=[{"role": "user", "content": "正文"}],
        max_input_tokens=1000, max_output_tokens=200,
    )
    assert result["model_uid"] == "bbb2"
    assert result["reply"] == "ok-reply"


def test_bounded_review_without_keys_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _make_settings(tmp_path / "nokey")
    settings.save_model_pool(_pool_body())
    monkeypatch.delenv(_KEY_ENV, raising=False)
    monkeypatch.delenv(_KEY_ENV + "_B", raising=False)
    with pytest.raises(WorkspaceError) as excinfo:
        settings.invoke_bounded_review(
            system="sys", messages=[{"role": "user", "content": "正文"}],
            max_input_tokens=1000, max_output_tokens=200,
        )
    assert excinfo.value.status == 409
    assert "缺少可用 API Key" in str(excinfo.value)
