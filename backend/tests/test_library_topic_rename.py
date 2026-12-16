from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mica.knowledge.workspace import WorkspaceStore


def _import(ws: WorkspaceStore, *, filename: str, title: str, domain: str, topics: list[str], data: bytes) -> dict[str, Any]:
    return ws.import_item(
        filename=filename, title=title, domain=domain, media_type="text/markdown",
        data=data, text=data.decode("utf-8"), topics=topics,
    )


def _item_meta(ws: WorkspaceStore, item_id: str) -> dict[str, Any]:
    with ws.connection() as db:
        row = db.execute(
            "SELECT metadata FROM item_revisions WHERE revision_id=(SELECT revision_id FROM items WHERE id=?)",
            (item_id,),
        ).fetchone()
    return json.loads(row[0])


def _item_topics(ws: WorkspaceStore, item_id: str) -> list[str]:
    with ws.connection() as db:
        return [r[0] for r in db.execute("SELECT topic FROM item_topics WHERE item_id=? ORDER BY rowid", (item_id,))]


def test_rename_library_topic_updates_items_and_search(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    a = _import(ws, filename="a.md", title="A", domain="光互连", topics=["光互连", "CPO"], data=b"alpha content")
    b = _import(ws, filename="b.md", title="B", domain="AI 算力", topics=["AI 算力", "光互连"], data=b"beta content")
    c = _import(ws, filename="c.md", title="C", domain="其它", topics=["其它"], data=b"gamma content")

    result = ws.rename_library_topic("光互连", new_topic="光互连与 CPO")

    assert result["items"] == 2 and result["skipped_items"] == 0 and result["pages"] == 0
    topics_after = [t["topic"] for t in ws.list_library_topics()]
    assert "光互连与 CPO" in topics_after
    assert "光互连" not in topics_after
    assert _item_meta(ws, a["id"])["primary_topic"] == "光互连与 CPO"
    assert _item_topics(ws, a["id"]) == ["光互连与 CPO", "CPO"]
    assert _item_meta(ws, b["id"])["primary_topic"] == "AI 算力"
    assert _item_topics(ws, b["id"]) == ["AI 算力", "光互连与 CPO"]
    assert _item_meta(ws, c["id"])["primary_topic"] == "其它"
    from mica.search.pipeline import get_search_runtime
    from mica.search.port import RetrievalFilter

    res = get_search_runtime(ws).pipeline.search_docs("光互连与 CPO", RetrievalFilter(scope="active"))
    assert any(h.meta.get("source_id") == a["id"] for h in res.hits)


def test_rename_library_topic_skips_duplicate_source_and_is_idempotent(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    payload = b"shared original"
    ws.import_item(filename="dup.md", title="Dup", domain="主题一", media_type="text/markdown",
                   data=payload, text="shared original", topics=["主题一"])
    ws.import_item(filename="dup.md", title="Dup", domain="主题二", media_type="text/markdown",
                   data=payload, text="shared original", topics=["主题二"])

    # 目标专题已有同一原文资料：跳过而不是覆盖，原专题保留该资料。
    result = ws.rename_library_topic("主题一", new_topic="主题二")
    assert result["items"] == 0 and result["skipped_items"] == 1
    assert {t["topic"] for t in ws.list_library_topics()} == {"主题一", "主题二"}

    again = ws.rename_library_topic("主题二", new_topic="主题二")
    assert again["items"] == 0 and again["skipped_items"] == 0 and again["pages"] == 0


def test_rename_library_topic_updates_standalone_pages(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    item = _import(ws, filename="linked.md", title="Linked", domain="旧专题", topics=["旧专题"], data=b"linked")
    # 按真实 schema 建知识页表：p1 独立页，p2 挂在条目上的联动页。
    with ws.connection(write=True) as db:
        db.execute(
            "CREATE TABLE knowledge_pages (id TEXT PRIMARY KEY, revision_id TEXT NOT NULL,"
            " primary_topic TEXT NOT NULL, status TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE knowledge_revisions (seq INTEGER PRIMARY KEY AUTOINCREMENT,"
            " revision_id TEXT UNIQUE NOT NULL, page_id TEXT NOT NULL REFERENCES knowledge_pages(id),"
            " metadata TEXT NOT NULL, body_hash TEXT NOT NULL)"
        )
        db.execute("INSERT INTO knowledge_pages VALUES ('p1','r1','旧专题','active')")
        db.execute(
            "INSERT INTO knowledge_revisions(revision_id,page_id,metadata,body_hash) VALUES ('r1','p1',?,'x')",
            (json.dumps({"title": "独立页", "primary_topic": "旧专题", "topics": ["旧专题", "备注"]}, ensure_ascii=False),),
        )
        db.execute("INSERT INTO knowledge_pages VALUES ('p2','r2','旧专题','active')")
        db.execute(
            "INSERT INTO knowledge_revisions(revision_id,page_id,metadata,body_hash) VALUES ('r2','p2',?,'x')",
            (json.dumps(
                {"title": "联动页", "primary_topic": "旧专题", "topics": ["旧专题"], "source_item_id": item["id"]},
                ensure_ascii=False,
            ),),
        )

    result = ws.rename_library_topic("旧专题", new_topic="新专题")

    assert result["items"] == 1
    assert result["pages"] == 1  # 联动页随条目改写，只有独立页计入 pages
    with ws.connection() as db:
        p1_domain = db.execute("SELECT primary_topic FROM knowledge_pages WHERE id='p1'").fetchone()[0]
        p1_topics = json.loads(
            db.execute("SELECT metadata FROM knowledge_revisions WHERE revision_id='r1'").fetchone()[0]
        )["topics"]
        p2_domain = db.execute("SELECT primary_topic FROM knowledge_pages WHERE id='p2'").fetchone()[0]
    assert p1_domain == "新专题"
    assert p1_topics == ["新专题", "备注"]
    assert p2_domain == "新专题"
