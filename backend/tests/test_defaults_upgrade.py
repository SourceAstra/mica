from __future__ import annotations

import json
from pathlib import Path

from mica.knowledge import budgets
from mica.knowledge.settings import SettingsStore
from mica.knowledge.sources import SourceStore
from mica.knowledge.workspace import WorkspaceStore, _json


def _value(ws: WorkspaceStore, key: str):
    with ws.connection() as db:
        return json.loads(db.execute(
            "SELECT value FROM workspace_settings WHERE key=?", (key,)).fetchone()[0])


def _seed_legacy(ws: WorkspaceStore) -> None:
    """把可迁移设置改写回 0.1.1 旧默认态，并移除迁移标记。"""
    with ws.connection(write=True) as db:
        db.execute("DELETE FROM workspace_settings WHERE key='defaults_version'")
        model = json.loads(db.execute("SELECT value FROM workspace_settings WHERE key='model'").fetchone()[0])
        model["daily_requests_cap"] = 50
        db.execute("UPDATE workspace_settings SET value=? WHERE key='model'", (_json(model),))
        search = json.loads(db.execute("SELECT value FROM workspace_settings WHERE key='search'").fetchone()[0])
        search["daily_search_cap"] = 20
        db.execute("UPDATE workspace_settings SET value=? WHERE key='search'", (_json(search),))
        db.execute(
            "INSERT OR REPLACE INTO workspace_settings VALUES ('discovery',?,?,?)",
            (_json({
                "version": 1, "timezone": "Asia/Shanghai",
                "collection": {"enabled": True, "time": "", "model_uid": "", "auto_recommend": False},
                "screening": {"enabled": True, "time": "03:00", "model_uid": "", "use_default_model": True},
                "sleep": {"enabled": True, "time": "00:30", "use_model": False, "auto_search": False},
            }), "seed-rev", "2026-12-01T00:00:00"),
        )
        pool = json.loads(db.execute("SELECT value FROM workspace_settings WHERE key='model_pool'").fetchone()[0])
        pool["models"] = [
            {"uid": "a", "max_output_tokens": 8192, "timeout_seconds": 120},
            {"uid": "b", "max_output_tokens": 32768, "timeout_seconds": 300},
            {"uid": "c", "max_output_tokens": 16000, "timeout_seconds": 600},
        ]
        db.execute("UPDATE workspace_settings SET value=? WHERE key='model_pool'", (_json(pool),))


def test_defaults_upgrade_migrates_legacy_and_preserves_custom(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    settings = SettingsStore(ws)
    settings.open()  # 建表并写入迁移标记
    _seed_legacy(ws)
    store = SourceStore(ws)
    store.open()
    store.add(title="T", domain="D", url="https://example.org/rss", max_age_days=None)  # 存量未设窗口

    settings.open()  # 迁移执行

    assert budgets.read_limit(ws.connection().__enter__(), "model") == 500
    assert _value(ws, "search")["daily_search_cap"] == 100
    policy = _value(ws, "discovery")
    assert policy["sleep"]["use_model"] is False  # 升级保留显式关闭项，不再强制翻转
    assert policy["sleep"]["auto_search"] is False
    assert policy["sleep"]["time"] == "00:30"
    models = {m["uid"]: m for m in _value(ws, "model_pool")["models"]}
    assert models["a"] == {"uid": "a", "max_output_tokens": 32768, "timeout_seconds": 300}
    assert models["b"]["max_output_tokens"] == 32768 and models["b"]["timeout_seconds"] == 300
    assert models["c"]["timeout_seconds"] == 600  # 非旧默认的自定义超时保留
    assert store.list()[0]["max_age_days"] == 90

    # 幂等：标记已写，之后的手工改动不再被迁移触碰
    with ws.connection(write=True) as db:
        search = json.loads(db.execute("SELECT value FROM workspace_settings WHERE key='search'").fetchone()[0])
        search["daily_search_cap"] = 77
        db.execute("UPDATE workspace_settings SET value=? WHERE key='search'", (_json(search),))
    settings.open()
    assert _value(ws, "search")["daily_search_cap"] == 77
