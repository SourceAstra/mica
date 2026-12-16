"""智库「领域/专题分离」绑定模型回归：
- 专题挂在领域下（library_topics 绑定表），文章领域由主专题的绑定派生，两 concept 互不覆盖
- 未选专题的入库进领域同名默认专题；「未分类」不入专题清单、不进领域下拉
- 改专题即改领域归属；画像资料覆盖统计按绑定领域归组
"""

from __future__ import annotations

import json
from pathlib import Path

from mica.knowledge.profile import ProfileStore
from mica.knowledge.workspace import WorkspaceStore


def _store(tmp_path: Path) -> WorkspaceStore:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    return ws


def _seed_profile(ws: WorkspaceStore, domains: list[str]) -> None:
    with ws.connection(write=True) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS profile_configs (revision_id TEXT PRIMARY KEY, configured_at TEXT NOT NULL, payload TEXT NOT NULL)"
        )
        db.execute("CREATE TABLE IF NOT EXISTS profile_draft (id INTEGER PRIMARY KEY CHECK(id=1), revision_id TEXT)")
        db.execute("INSERT OR REPLACE INTO profile_draft VALUES (1,'rev-1')")
        db.execute(
            "INSERT OR REPLACE INTO profile_configs VALUES ('rev-1','2026-12-16',?)",
            (json.dumps({"profile": {"domains": domains}}),),
        )


def _import(ws: WorkspaceStore, name: str, *, domain: str, topics: list[str] | None = None) -> dict:
    return ws.import_item(
        filename=f"{name}.md", title=name.upper(), domain=domain, media_type="text/markdown",
        data=name.encode(), text=f"{name} body", topics=topics,
    )


def test_import_binds_topics_and_defaults_to_namesake_topic(tmp_path: Path) -> None:
    ws = _store(tmp_path)
    _seed_profile(ws, ["交换芯片技术", "AI工程学"])
    a = _import(ws, "alpha", domain="交换芯片技术")
    # 未选专题：进该领域同名默认专题，领域由绑定派生
    assert a["primary_topic"] == "交换芯片技术"
    assert a["topics"] == ["交换芯片技术"]
    b = _import(ws, "beta", domain="交换芯片技术", topics=["CPO", "224G"])
    assert b["primary_topic"] == "CPO"
    topics = {t["topic"]: t["domain"] for t in ws.list_library_topics()}
    assert topics == {"交换芯片技术": "交换芯片技术", "CPO": "交换芯片技术", "224G": "交换芯片技术"}
    # overview 的领域下拉只含绑定领域，不混专题名
    assert ws.overview()["domains"] == ["交换芯片技术"]


def test_update_topics_rebinds_domain_and_new_topic_hint(tmp_path: Path) -> None:
    ws = _store(tmp_path)
    _seed_profile(ws, ["交换芯片技术", "AI工程学"])
    a = _import(ws, "alpha", domain="交换芯片技术", topics=["CPO"])
    # 换主专题到另一领域下已有/新建专题：条目领域随之改变
    ws.update_item_topics(a["id"], topics=["代码地图"], domain="AI工程学")
    meta = ws.get_item(a["id"])["item"]
    assert meta["primary_topic"] == "代码地图"
    assert {t["topic"]: t["domain"] for t in ws.list_library_topics()}["代码地图"] == "AI工程学"
    # 新专题未传领域提示：挂到条目当前领域
    ws.update_item_topics(a["id"], topics=["在网计算"])
    topics = {t["topic"]: t["domain"] for t in ws.list_library_topics()}
    assert topics["在网计算"] == "AI工程学"
    assert ws.overview()["domains"] == ["AI工程学", "交换芯片技术"]


def test_uncategorized_stays_out_of_domains_and_topic_list(tmp_path: Path) -> None:
    ws = _store(tmp_path)
    _seed_profile(ws, ["交换芯片技术"])
    c = _import(ws, "clip", domain="未分类")
    assert c["primary_topic"] == "未分类"
    assert ws.list_library_topics() == []
    assert ws.overview()["domains"] == []


def test_profile_coverage_counts_items_by_bound_domain(tmp_path: Path) -> None:
    ws = _store(tmp_path)
    _seed_profile(ws, ["交换芯片技术", "AI工程学"])
    _import(ws, "a1", domain="交换芯片技术", topics=["CPO"])
    _import(ws, "a2", domain="交换芯片技术", topics=["CPO"])
    _import(ws, "b1", domain="AI工程学", topics=["代码地图"])
    _import(ws, "z1", domain="未分类")
    ws.ensure_default_topics(["交换芯片技术", "AI工程学"])
    with ws.connection() as db:
        coverage = ProfileStore._coverage(db, ["交换芯片技术", "AI工程学"])[0]
    by_domain = {c["domain"]: c["item_count"] for c in coverage}
    assert by_domain == {"交换芯片技术": 2, "AI工程学": 1}


def test_ensure_default_topics_creates_namesake_topics(tmp_path: Path) -> None:
    ws = _store(tmp_path)
    ws.ensure_default_topics(["交换芯片技术", "AI工程学"])
    assert {t["topic"]: t["domain"] for t in ws.list_library_topics()} == {
        "交换芯片技术": "交换芯片技术",
        "AI工程学": "AI工程学",
    }
