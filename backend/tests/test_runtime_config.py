from __future__ import annotations

import json
import time
from pathlib import Path

from mica.config import runtime_config
from mica.knowledge import budgets, worker_settings
from mica.knowledge.discovery_limits import stage_limits
from mica.knowledge.settings import SettingsStore
from mica.knowledge.workspace import WorkspaceStore, _json


def test_defaults_toml_loads_and_ships_with_package() -> None:
    runtime_config.reset_cache()
    runtime_config.set_data_root(None)
    vals = runtime_config.all_values()
    assert vals["schedule"]["slot_max_age_hours"] == 24
    assert vals["collection"]["round_limit"] == 12
    assert vals["collection"]["manual_round_limit"] == 100
    assert vals["collection"]["initial_entries_per_source"] == 5
    assert vals["collection"]["entries_per_source_run"] == 15
    assert vals["screening"]["excerpt_limit"] == 15
    assert vals["budget"]["daily_requests_cap"] == 500
    assert vals["writing"]["max_writing_tokens"] == 40000


def test_runtime_toml_deep_merge_validation_and_hot_reload(tmp_path: Path) -> None:
    runtime_config.reset_cache()
    cfg_path = tmp_path / "runtime.toml"
    cfg_path.write_text(
        "[collection]\nround_limit = 20\nconcurrency = 999\n\n[unknown_sec]\nfoo = 1\n",
        encoding="utf-8",
    )
    vals = runtime_config.all_values(data_root=tmp_path)
    assert vals["collection"]["round_limit"] == 20
    assert vals["collection"]["concurrency"] == 4  # 越界回退默认值
    assert vals["collection"]["entries_per_source_run"] == 15  # 未覆写键保持默认
    diag = runtime_config.diagnostics(data_root=tmp_path)
    assert diag["exists"] is True
    assert any(o["key"] == "collection.round_limit" and o["value"] == 20 for o in diag["overrides"])
    assert any("collection.concurrency" in w for w in diag["warnings"])
    assert any("unknown_sec" in w for w in diag["warnings"])

    # mtime_ns 热生效
    time.sleep(0.02)
    cfg_path.write_text("[collection]\nround_limit = 33\n", encoding="utf-8")
    assert runtime_config.get("collection", "round_limit", data_root=tmp_path) == 33

    # 坏 TOML 语法整体回退并告警，不抛异常
    time.sleep(0.02)
    cfg_path.write_text("[collection\nbroken = =", encoding="utf-8")
    assert runtime_config.get("collection", "round_limit", data_root=tmp_path) == 12
    assert runtime_config.diagnostics(data_root=tmp_path)["warnings"]


def test_three_merge_points_and_toml_only_model_cap(tmp_path: Path) -> None:
    runtime_config.reset_cache()
    ws = WorkspaceStore(tmp_path)
    ws.open()
    SettingsStore(ws).open()
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT OR REPLACE INTO workspace_settings VALUES ('model', ?, 'rev-m', '2026-12-01T00:00:00')",
            (_json({"enabled": True, "daily_requests_cap": 100}),),
        )
        # 老库 SQLite 残留的 100 绝不能遮蔽 TOML 500
        assert budgets.read_limit(db, "model") == 500
        rec = budgets.record(db)

    # 修改 runtime.toml 的 model 次数上限后，不影响前端保存费用上限的 revision_id
    (tmp_path / "runtime.toml").write_text("[budget]\ndaily_requests_cap = 650\n", encoding="utf-8")
    with ws.connection() as db:
        assert budgets.read_limit(db, "model") == 650
    updated = budgets.configure(ws, {"revision_id": rec["revision_id"], "limits": {"cost": 5.0}})
    assert updated["budget"]["cost"]["cap"] == 5.0

    # stage_limits 与 worker_settings 均由 TOML 驱动
    col = stage_limits("collection", {"enabled": True, "round_limit": 2}, data_root=tmp_path)
    assert col["enabled"] is True and col["round_limit"] == 12
    assert worker_settings.get_settings(ws)["value"]["question_batch_size"] == 6
