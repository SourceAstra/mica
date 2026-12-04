"""伴读笔记回链：POST /notes 注入来源目标身份到 citations（供智库笔记卡回链原文与重开双栏）。"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from mica.api.workspace import notes_collection
from mica.knowledge.workspace import WorkspaceStore


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    store = WorkspaceStore(tmp_path)
    store.open()
    app = Starlette(routes=[Route("/notes", notes_collection, methods=["POST"])])
    app.state.workspace = store
    return TestClient(app)


def test_note_citations_carry_reading_target(client: TestClient) -> None:
    res = client.post("/notes", json={
        "title": "AI 伴读 · 测试论文",
        "body": "笔记正文",
        "domain": "cs",
        "citations": [{"url": "https://example.com/paper", "title": "测试论文"}],
        "bookmarked": True,
        "reading_target_type": "candidate",
        "reading_target_id": "cand_1",
    })
    assert res.status_code == 200
    cites = res.json()["note"]["citations"]
    assert cites[0]["url"] == "https://example.com/paper"
    assert cites[0]["reading_target_type"] == "candidate"
    assert cites[0]["reading_target_id"] == "cand_1"


def test_note_citations_identity_without_citations(client: TestClient) -> None:
    """无 citations 时也落一条身份引用，保证笔记卡能重开双栏。"""
    res = client.post("/notes", json={
        "title": "知识页伴读笔记",
        "body": "正文",
        "reading_target_type": "knowledge_page",
        "reading_target_id": "page_9",
    })
    assert res.status_code == 200
    cites = res.json()["note"]["citations"]
    assert cites and cites[0]["reading_target_type"] == "knowledge_page"
    assert cites[0]["reading_target_id"] == "page_9"


def test_note_rejects_invalid_reading_target(client: TestClient) -> None:
    res = client.post("/notes", json={
        "title": "普通笔记",
        "body": "正文",
        "citations": [{"url": "https://example.com", "title": "x"}],
        "reading_target_type": "bogus",
        "reading_target_id": "123",
    })
    assert res.status_code == 200
    cites = res.json()["note"]["citations"]
    assert "reading_target_type" not in cites[0], "非法目标类型不得注入"


def test_plain_note_untouched(client: TestClient) -> None:
    """手工新建笔记（无身份字段）保持原样，存量行为不变。"""
    res = client.post("/notes", json={
        "title": "个人备忘",
        "body": "内容",
        "citations": [{"page_id": "p1", "title": "页"}],
    })
    assert res.status_code == 200
    assert res.json()["note"]["citations"] == [{"page_id": "p1", "title": "页"}]
