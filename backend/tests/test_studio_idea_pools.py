"""选题两池模型：AI 精炼/高分信号先进临时区（过期不自动删），手动记的与手动「加入备选区」的进备选区；
临时区过期的由 设置→数据与关于→数据清理 收集并执行删除。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from mica.core.primitives import WorkspaceError
from mica.knowledge.storage import StorageService
from mica.knowledge.workspace import _id, _json, _now
from mica.main import create_app

from .test_studio_audit import _studio

_NOW = datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="microseconds")


def _raw_idea(store, *, idea_id: str, origin: str, pool: str, expires_at: str | None) -> None:
    with store.workspace.connection(write=True) as db:
        db.execute(
            """INSERT INTO studio_ideas(
                   id,topic_key,title,angle,domain,origin,reason,score,score_breakdown,
                   readiness_json,knowledge_refs,gaps_json,created_at,updated_at,pool,expires_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (idea_id, _id(), "T", "angle", "AI工程学", origin, "r", 80.0,
             _json({}), _json({}), _json([]), _json([]), _now(), _now(), pool, expires_at),
        )


def test_manual_idea_lands_in_backup_and_survives_purge(tmp_path: Path) -> None:
    settings, store = _studio(tmp_path)
    idea = store.create_idea(title="手动选题", angle="a", domain="AI工程学")
    assert idea["pool"] == "backup" and idea["expires_at"] is None
    with store.workspace.connection(write=True) as db:
        db.execute("UPDATE studio_ideas SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (idea["id"],))
    assert [i["id"] for i in store.list_ideas(pool="backup")["ideas"]] == [idea["id"]]


def test_expired_temp_ideas_stay_until_cleanup_collects_them(tmp_path: Path) -> None:
    import os

    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    settings, store = _studio(tmp_path)
    from mica.main import create_app

    app = create_app()
    storage = StorageService(store.workspace)
    dead_id, keep_id = f"sig-{_id()}", f"ai-{_id()}"
    # TestClient 的 lifespan 才会建全量表（清理预览跨表扫描）
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)):
        _raw_idea(store, idea_id=dead_id, origin="high_signal", pool="temp", expires_at=_iso(_NOW))
        _raw_idea(store, idea_id=keep_id, origin="column_ai", pool="temp",
                  expires_at=_iso(_NOW + timedelta(days=2)))
    # 不再懒清理：过期的临时区选题留在库里，由数据清理页收集删除
    assert store.list_ideas(pool="temp")["total"] == 2
    preview = storage.cleanup_preview()
    cat = next(c for c in preview["categories"] if c["id"] == "temp_ideas_expired")
    keys = {i["key"] for i in cat["items"]}
    assert f"temp_ideas_expired:{dead_id}" in keys and f"temp_ideas_expired:{keep_id}" not in keys
    res = storage.cleanup_execute(
        categories=["temp_ideas_expired"],
        keys={"temp_ideas_expired": [f"temp_ideas_expired:{dead_id}"]},
        confirm=True,
    )
    assert res["results"]["temp_ideas_expired"]["count"] == 1
    remaining = {i["id"] for i in store.list_ideas(pool="temp")["ideas"]}
    assert remaining == {keep_id}, "只删收集到的过期项，未过期的保留"
    # 收藏等不切区的更新不动保留期
    assert store.update_idea(keep_id, saved=True)["expires_at"] == _iso(_NOW + timedelta(days=2))
    with pytest.raises(WorkspaceError, match="pool 只能是"):
        store.update_idea(keep_id, pool="nope")


def test_promoted_and_protected_ideas_never_collected(tmp_path: Path) -> None:
    import os

    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    settings, store = _studio(tmp_path)
    from mica.main import create_app

    app = create_app()
    storage = StorageService(store.workspace)
    promoted_id, saved_id, project_id, plain_id = (f"{k}-{_id()}" for k in ("p", "s", "j", "n"))
    past = _iso(_NOW)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)):
        _raw_idea(store, idea_id=promoted_id, origin="column_ai", pool="backup", expires_at=past)
        _raw_idea(store, idea_id=saved_id, origin="high_signal", pool="temp", expires_at=past)
        _raw_idea(store, idea_id=project_id, origin="column_ai", pool="temp", expires_at=past)
        _raw_idea(store, idea_id=plain_id, origin="high_signal", pool="temp", expires_at=past)
    with store.workspace.connection(write=True) as db:
        db.execute("UPDATE studio_ideas SET saved=1 WHERE id=?", (saved_id,))
        db.execute("UPDATE studio_ideas SET project_ref='out-1' WHERE id=?", (project_id,))
    preview = storage.cleanup_preview()
    cat = next(c for c in preview["categories"] if c["id"] == "temp_ideas_expired")
    collected = {i["key"] for i in cat["items"]}
    assert collected == {f"temp_ideas_expired:{plain_id}"}, "备选区/收藏/已开写的都不收集"
    store.update_idea(plain_id, pool="backup")  # 清理前手动提升 → 立即退出收集范围
    preview = storage.cleanup_preview()
    cat = next(c for c in preview["categories"] if c["id"] == "temp_ideas_expired")
    assert cat["count"] == 0, "提升动作立即生效，不再被收集"
    # 备选区=提升的 2 条；收藏/已开写的留在临时区受保护（排除收集≠转移池）
    assert store.list_ideas(pool="backup")["total"] == 2
    assert store.list_ideas(pool="temp")["total"] == 2


def test_update_idea_api_passes_pool(tmp_path: Path) -> None:
    import os

    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    settings, store = _studio(tmp_path)
    idea = store.create_idea(title="API 池切换", angle="", domain="AI工程学")
    app = create_app()
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        # 过 onboarding 门：写入激活画像（与 API 同库，_studio 已建表）
        with store.workspace.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p-pool', ?, ?)",
                (_now(), _json({"profile": {"domains": ["AI工程学"], "discovery_directions": []}})),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p-pool')")
        res = client.patch(f"/api/v1/studio/ideas/{idea['id']}", json={"pool": "backup"})
        assert res.status_code == 200 and res.json()["idea"]["pool"] == "backup"
        bad = client.patch(f"/api/v1/studio/ideas/{idea['id']}", json={"pool": "nope"})
        assert bad.status_code == 422
    listing = store.list_ideas(pool="backup")
    assert {i["id"] for i in listing["ideas"]} == {idea["id"]}


def test_legacy_table_migration_defaults_to_backup(tmp_path: Path) -> None:
    settings, store = _studio(tmp_path)
    idea = store.create_idea(title="迁移前的存量选题", angle="", domain="AI工程学")
    with store.workspace.connection(write=True) as db:
        db.execute("ALTER TABLE studio_ideas DROP COLUMN pool")
        db.execute("ALTER TABLE studio_ideas DROP COLUMN expires_at")
    store.open()  # 重开触发迁移：旧库两列补回、存量归备选区
    with store.workspace.connection() as db:
        cols = {r[1] for r in db.execute("PRAGMA table_info(studio_ideas)").fetchall()}
        pools = {r[0] for r in db.execute("SELECT pool FROM studio_ideas").fetchall()}
    assert {"pool", "expires_at"} <= cols
    assert pools == {"backup"}
    assert [i["id"] for i in store.list_ideas(pool="backup")["ideas"]] == [idea["id"]]


def _raw_signal(store, *, cluster_key: str) -> None:
    with store.workspace.connection(write=True) as db:
        # signal_clusters 由 briefing 模块建表，纯 studio 测试里按同构最小建
        db.execute(
            """CREATE TABLE IF NOT EXISTS signal_clusters (
                   id TEXT PRIMARY KEY, cluster_key TEXT NOT NULL, day TEXT NOT NULL,
                   domain TEXT NOT NULL, title TEXT NOT NULL, summary TEXT NOT NULL,
                   signal_type TEXT NOT NULL, why_you TEXT NOT NULL, tier TEXT NOT NULL DEFAULT 'T2',
                   depth INTEGER NOT NULL DEFAULT 2, relevance REAL NOT NULL DEFAULT 0.0,
                   novelty REAL NOT NULL DEFAULT 0.0, score REAL NOT NULL DEFAULT 0.0, kept_item_id TEXT)"""
        )
        db.execute(
            """INSERT INTO signal_clusters(
                   id,cluster_key,day,domain,title,summary,signal_type,why_you,depth,relevance,novelty,score,tier)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (f"sc-{cluster_key}", cluster_key, _NOW.strftime("%Y-%m-%d"), "AI工程学", "信号标题",
             "摘要", "release", "与你相关", 2, 8.0, 7.0, 8.5, "T0"),
        )


def test_delete_idea_tombstones_and_blocks_regeneration(tmp_path: Path) -> None:
    settings, store = _studio(tmp_path)
    store.update_creator_profile({"enabled": True, "daily_ideas": {"max_items": 5}})
    # 生成批次会扫 knowledge 两表（生产恒在，纯 studio 夹具补最小空表）
    with store.workspace.connection(write=True) as db:
        db.execute("CREATE TABLE IF NOT EXISTS knowledge_pages (revision_id TEXT, status TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS knowledge_revisions (revision_id TEXT PRIMARY KEY, seq INTEGER, metadata TEXT)")
    _raw_signal(store, cluster_key="ck-del")
    first = store.generate_idea_batch(trigger="manual", request_id="r1")
    made = [i for i in first["items"] if i["origin"] == "high_signal"]
    assert len(made) == 1
    idea_id, topic_key = made[0]["id"], made[0]["topic_key"]
    assert store.delete_idea(idea_id)["id"] == idea_id
    with pytest.raises(WorkspaceError):
        store.delete_idea(idea_id)
    with store.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM studio_ideas WHERE id=?", (idea_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM studio_idea_appearances WHERE idea_id=?", (idea_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM studio_idea_tombstones WHERE topic_key=?", (topic_key,)).fetchone()[0] == 1
    second = store.generate_idea_batch(trigger="manual", request_id="r2")
    assert [i for i in second["items"] if i["origin"] == "high_signal"] == []


def test_delete_idea_route_404_on_repeat(tmp_path: Path) -> None:
    import os

    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    settings, store = _studio(tmp_path)
    from mica.main import create_app

    app = create_app()
    idea = store.create_idea(title="手动待删", angle="a", domain="AI工程学")
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        # 过 onboarding 门：写入激活画像（与 API 同库，_studio 已建表）
        with store.workspace.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p-del', ?, ?)",
                (_now(), _json({"profile": {"domains": ["AI工程学"], "discovery_directions": []}})),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p-del')")
        assert client.delete(f"/api/v1/studio/ideas/{idea['id']}").json() == {"deleted": True}
        assert client.delete(f"/api/v1/studio/ideas/{idea['id']}").status_code == 404
    assert store.list_ideas(pool="backup")["ideas"] == []


def test_create_idea_with_refs_persists_evidence(tmp_path: Path) -> None:
    settings, store = _studio(tmp_path)
    refs = [{"type": "knowledge_page", "id": "pg1", "title": "证据一", "trust_tier": "ai_anchored"}]
    idea = store.create_idea(title="聚簇精选", angle="综述", domain="CPO", refs=refs)
    assert idea["pool"] == "backup" and idea["saved"] is True
    assert idea["knowledge_refs"] == refs and idea["gaps"] == []
    bare = store.create_idea(title="纯手记", angle="", domain="CPO")
    assert bare["knowledge_refs"] == [] and bare["gaps"]
