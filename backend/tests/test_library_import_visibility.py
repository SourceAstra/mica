"""本地导入可见性声明与事后改公开回归：
- 本地文件导入默认 local_only，表单声明 public_source 按声明入库
- 已导入资料可改可见性；派生知识页随源资料声明同步
"""

from __future__ import annotations

import json
from pathlib import Path

from mica.knowledge.workspace import WorkspaceStore


def _store(tmp_path: Path) -> WorkspaceStore:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    return ws


def _import(ws: WorkspaceStore, name: str, *, visibility: str = "local_only") -> dict:
    return ws.import_item(
        filename=f"{name}.md", title=name, domain="Ops", media_type="text/markdown",
        data=name.encode(), text=f"{name} body", visibility=visibility,
    )


def test_import_visibility_default_and_declared(tmp_path: Path) -> None:
    ws = _store(tmp_path)
    assert _import(ws, "alpha")["visibility"] == "local_only"
    assert _import(ws, "beta", visibility="public_source")["visibility"] == "public_source"
    try:
        _import(ws, "gamma", visibility="secret")
        raise AssertionError("非法可见性应被拒绝")
    except Exception as e:
        assert "可见性" in str(e)


def _seed_linked_page(ws: WorkspaceStore, item: dict) -> str:
    with ws.connection(write=True) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS knowledge_pages (id TEXT PRIMARY KEY, revision_id TEXT NOT NULL, primary_topic TEXT NOT NULL, status TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS knowledge_revisions (seq INTEGER PRIMARY KEY AUTOINCREMENT, revision_id TEXT UNIQUE NOT NULL, page_id TEXT NOT NULL REFERENCES knowledge_pages(id), metadata TEXT NOT NULL, body_hash TEXT NOT NULL)"
        )
        page_id, rev = "pg-1", "kr-1"
        db.execute("INSERT INTO knowledge_pages VALUES (?,?,?,?)", (page_id, rev, "Ops", "active"))
        db.execute(
            "INSERT INTO knowledge_revisions(page_id, revision_id, metadata, body_hash) VALUES (?,?,?,?)",
            (page_id, rev, json.dumps({"source_item_id": item["id"], "visibility": "local_only"}), "h"),
        )
    return page_id


def test_update_visibility_relaxes_linked_pages(tmp_path: Path) -> None:
    ws = _store(tmp_path)
    item = _import(ws, "alpha")
    _seed_linked_page(ws, item)
    ws.update_item_visibility(item["id"], visibility="public_source")
    assert ws.get_item(item["id"])["item"]["visibility"] == "public_source"
    with ws.connection() as db:
        page = json.loads(db.execute("SELECT metadata FROM knowledge_revisions WHERE revision_id='kr-1'").fetchone()[0])
    assert page["visibility"] == "public_source"
    # 幂等：同值再改不报错
    ws.update_item_visibility(item["id"], visibility="public_source")
