from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from mica.api import Route
from mica.api.settings import runtime_config_diagnostics
from mica.api.sources import collect_discovery_now, sources as sources_endpoint
from mica.config import runtime_config
from mica.knowledge import budgets
from mica.knowledge.discovery import DiscoveryService, _latest_slot, normalize_collection_times
from mica.knowledge.profile import ProfileStore
from mica.knowledge.settings import SettingsStore
from mica.knowledge.sleep_review import SleepReview
from mica.knowledge import sources as sources_mod
from mica.knowledge.sources import SourceStore
from mica.knowledge.usage import UsageStore
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _json, _now


def _boot_env(tmp_path: Path):
    runtime_config.reset_cache()
    ws = WorkspaceStore(tmp_path)
    ws.open()
    profiles = ProfileStore(ws.connection)
    profiles.open()
    settings = SettingsStore(ws, profile_provider=profiles.current)
    settings.open()
    sources = SourceStore(ws, settings=settings)
    sources.open()
    usage = UsageStore(ws)
    usage.open()
    sleep_review = SleepReview(ws, usage, settings, sources, None)  # type: ignore[arg-type]
    discovery = DiscoveryService(ws, sources, settings, sleep_review=sleep_review, profile_provider=profiles.current)
    discovery.open()
    return ws, profiles, settings, sources, discovery


def test_times_validation_and_24h_slot_window() -> None:
    assert normalize_collection_times(["18:30", "06:30", "18:30"]) == ["06:30", "18:30"]
    with pytest.raises(WorkspaceError):
        normalize_collection_times([])
    with pytest.raises(WorkspaceError):
        normalize_collection_times(["25:00"])

    # 24 小时生效窗口，超时不补
    slot = _latest_slot(["06:30", "18:30"], "Asia/Shanghai", max_age_hours=24)
    assert slot is not None


def test_cost_guard_defaults_to_1_cny_and_allows_unpriced(tmp_path: Path) -> None:
    ws, _profiles, _settings, _sources, _discovery = _boot_env(tmp_path)
    with ws.connection(write=True) as db:
        assert budgets.read_cost_limit(db) == 1.0
        res = budgets.reserve(db, "model", 1, model_id="unpriced-custom-model", protocol="openai")
        assert res["used"] == 1
        assert res["cap"] == 500
        with pytest.raises(budgets.BudgetExhausted) as exc:
            budgets.reserve(db, "model", 1, model_id="gpt-4o", protocol="openai", estimated_input_tokens=100_000)
        assert "设置 → 模型与费用" in str(exc.value)


def test_legacy_collection_route_ignored_and_sleep_defaults_enabled(tmp_path: Path) -> None:
    ws, _profiles, settings, _sources, discovery = _boot_env(tmp_path)
    assert "collection" not in settings.MODEL_APPS
    assert "sleep" in settings.MODEL_APPS

    with ws.connection(write=True) as db:
        pool = json.loads(db.execute("SELECT value FROM workspace_settings WHERE key='model_pool'").fetchone()[0])
        pool["apps"] = {"collection": ["m1"]}
        db.execute("UPDATE workspace_settings SET value=? WHERE key='model_pool'", (_json(pool),))
        disc = json.loads(db.execute("SELECT value FROM workspace_settings WHERE key='discovery'").fetchone()[0])
        disc["collection"] = {"enabled": False, "time": "01:30", "model_uid": "m1"}
        db.execute("UPDATE workspace_settings SET value=? WHERE key='discovery'", (_json(disc),))

    loaded_pool = settings.get_model_pool()
    assert "collection" not in loaded_pool["apps"]

    pol = discovery._policy()["value"]
    assert pol["collection"]["enabled"] is False  # 沿用老库开关
    assert pol["collection"]["times"] == ["06:30", "18:30"]  # 老库缺 times 落到双档
    assert pol["sleep"]["use_model"] is True
    assert pol["collection"]["auto_recommend"] is True


def test_async_collect_now_and_post_source_enqueue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws, profiles, settings, sources, discovery = _boot_env(tmp_path)
    waked: list[bool] = []
    discovery.set_screen_wake(lambda: waked.append(True))

    app = Starlette(routes=[
        Route("/api/v1/discovery/collect", collect_discovery_now, methods=["POST"]),
        Route("/api/v1/sources", sources_endpoint, methods=["GET", "POST"]),
        Route("/api/v1/settings/runtime-config", runtime_config_diagnostics, methods=["GET"]),
    ])
    app.state.workspace = ws
    app.state.profiles = profiles
    app.state.settings = settings
    app.state.sources = sources
    app.state.discovery = discovery

    # 通过 POST /sources 新增普通源自动入队 source_startups
    client = TestClient(app)
    resp = client.post("/api/v1/sources", json={"title": "Test RSS", "domain": "AI", "url": "https://example.com/feed.xml"})
    assert resp.status_code == 200
    with ws.connection() as db:
        row = db.execute("SELECT status FROM source_startups WHERE url='https://example.com/feed.xml'").fetchone()
        assert row is not None and row["status"] == "queued"

    # collect_now 异步返回 202，wait=True 走同步收集
    monkeypatch.setattr(sources, "collect", lambda sid, **_kw: {"source": {"title": "S"}, "imported_count": 2})
    with ws.connection(write=True) as db:
        db.execute("UPDATE feed_sources SET status='active'")
    r_async = client.post("/api/v1/discovery/collect", json={})
    assert r_async.status_code == 202
    assert r_async.json()["started"] is True
    deadline = time.monotonic() + 2.0
    while discovery._collect_running and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not discovery._collect_running
    assert waked
    r_sync = client.post("/api/v1/discovery/collect", json={"wait": True})
    assert r_sync.status_code == 200
    assert r_sync.json()["imported_count"] >= 2

    # screen=True 采完衔接 AI 萃取并暴露 collection 进度；stop_screening 可对称中止采集
    screen_calls: list[dict[str, Any]] = []
    monkeypatch.setattr(discovery, "process_now", lambda **kw: screen_calls.append(kw) or {"started": True, "running": False})
    r_col_scr = client.post("/api/v1/discovery/collect", json={"wait": True, "screen": True})
    assert r_col_scr.status_code == 200
    assert len(screen_calls) == 1 and screen_calls[0].get("request_model") is True
    st = discovery.screening_status()
    assert st["collection"] is not None and st["collection"]["running"] is False and st["collection"]["completed"] >= 1
    with discovery._collect_lock:
        discovery._collect_cancel.clear()
        discovery._collect_state = {
            "running": True, "total": 3, "completed": 2, "imported_count": 4,
            "failed_sources": 0, "started_at": "t", "finished_at": None, "cancelled": False,
        }
    assert discovery._collect_running is True
    dup = discovery.collect_now(background=True, screen=True)
    assert dup["reason"] == "already_running" and dup["collection"]["completed"] == 2
    stop_res = discovery.stop_screening()
    assert stop_res["stopped"] is True and stop_res["collection"]["cancelled"] is True and discovery._collect_cancel.is_set()
    with discovery._collect_lock:
        discovery._collect_state = None
    assert discovery._collect_running is False

    diag = client.get("/api/v1/settings/runtime-config")
    assert diag.status_code == 200


def test_manual_collect_keeps_scheduled_rhythm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """手动采集只取数据不推定时器：next_run 只由定时采集按间隔重算。"""
    ws, _profiles, _settings, sources, _discovery = _boot_env(tmp_path)
    src = sources.add(title="节奏源", domain="AI工程学", url="https://example.com/rhythm.xml")
    with ws.connection(write=True) as db:
        db.execute("UPDATE feed_sources SET status='active', next_run_at='2026-01-01T00:00:00.000000+00:00' WHERE id=?", (src["id"],))
    monkeypatch.setattr(sources_mod, "fetch_source", lambda adapter, url, **kw: [])

    sources.collect(src["id"])
    with ws.connection() as db:
        row = db.execute("SELECT last_run_at, next_run_at FROM feed_sources WHERE id=?", (src["id"],)).fetchone()
    assert row["last_run_at"] is not None
    assert row["next_run_at"] == "2026-01-01T00:00:00.000000+00:00"

    sources.collect(src["id"], scheduled=True)
    with ws.connection() as db:
        row = db.execute("SELECT next_run_at FROM feed_sources WHERE id=?", (src["id"],)).fetchone()
    assert row["next_run_at"] > "2026-01-01T00:00:00.000000+00:00"


def test_manual_collect_limit_follows_runtime_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """「立即采集」的来源上限以 runtime.toml 为准：超过旧硬顶 100 的合法配置不再被静默截断。"""
    ws, _profiles, _settings, _sources, discovery = _boot_env(tmp_path)
    (tmp_path / "runtime.toml").write_text("[collection]\nmanual_round_limit = 150\n", encoding="utf-8")
    runtime_config.reset_cache()
    with ws.connection(write=True) as db:
        for i in range(120):
            db.execute(
                "INSERT INTO feed_sources(id,revision_id,title,url,domain,status,interval_hours) VALUES (?,?,?,?,?,'active',24)",
                (f"s{i}", f"r{i}", f"S{i}", f"https://example.com/{i}.xml", "AI"),
            )
    picked: list[list[str]] = []
    monkeypatch.setattr(discovery, "_run_collect_batch", lambda ids, *_a, **_kw: picked.append(ids) or {"sources": len(ids)})
    assert discovery.collect_now(background=False)["sources"] == 120
    assert len(picked[0]) == 120


def test_two_stage_relay_watermark_and_model_ready_wake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws, _profiles, _settings, sources, discovery = _boot_env(tmp_path)
    src = sources.add(title="A", domain="AI", url="https://example.com/a.xml")
    with ws.connection(write=True) as db:
        db.execute("UPDATE feed_sources SET status='active', next_run_at='2099-01-01T00:00:00' WHERE id=?", (src["id"],))
        # 空库不应触发筛选
        assert discovery._pending_watermark(db, None, 6) == (None, 0)

    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(discovery, "_process", lambda stage, token, started, **_kw: calls.append({"token": token}) or {"processed": 1, "generated": 0, "filtered": 1})

    # 插入一条待筛候选后，空采集外正常触发一次筛选；同水位线不重复触发
    ts = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="microseconds")
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT INTO feed_candidates(id,source_id,title,url,published_at,seen_at,excerpt,excerpt_kind) VALUES('c1',?,'t','https://example.com/1',?,?, 'body', 'feed')",
            (src["id"], ts, ts),
        )
    discovery.screen_due()
    assert len(calls) == 1
    discovery.screen_due()
    assert len(calls) == 1
