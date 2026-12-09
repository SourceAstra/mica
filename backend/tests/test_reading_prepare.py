"""统一取原文入口与「收藏即原件」回归：登记、复用、网页快照原件、PDF 原件、可见窗口登记。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from tests.test_v5_1_taste_sleep_loop import _make_env, _seed_candidate
from mica.knowledge import web_capture
from mica.knowledge.reading_reports import ReadingSource
from mica.knowledge.workspace import WorkspaceError

_TITLE = "Evidence on Dynamic Batching"
_URL = "https://example.org/article"
_EXCERPT = "Dynamic batching improves goodput substantially in mixed traffic."
_FULL = _EXCERPT + "\n\n" + "\n\n".join(f"Follow-up paragraph {index} with measured tail latency." for index in (1, 2))
_SNAPSHOT = f"<html><head><title>{_TITLE}</title></head><body><article><h1>{_TITLE}</h1></article></body></html>"


def _page() -> web_capture.Page:
    return web_capture.Page(_FULL, _SNAPSHOT)


def _candidate(env, tmp_path: Path, *, url: str = _URL) -> str:
    src = env.sources.add(title="Public feed", domain="AI算力", url="https://example.org/rss", adapter="rss")
    return _seed_candidate(env, source_id=src["id"], title=_TITLE, url=url, excerpt=_EXCERPT, domain="AI算力")


def test_prepare_candidate_registers_full_text_and_web_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env, calls = _make_env(tmp_path), []
    cid = _candidate(env, tmp_path)
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: calls.append(url) or _page())
    rs = env.reading_sources
    source = rs.prepare("candidate", cid)
    assert calls == [_URL]  # 只抓一次
    assert source.coverage == "full_text" and source.source_hash
    revision, digest = rs.html_original("candidate", cid)
    assert revision == "source:" + source.id and digest == source.source_hash
    assert rs.read_html_original("candidate", cid, revision=revision) == _SNAPSHOT.encode()
    assert rs.prepare("candidate", cid) is source or rs.prepare("candidate", cid).id == source.id  # 第二次直接复用
    assert len(calls) == 1
    with env.workspace.connection() as db:
        assert db.execute("SELECT 1 FROM reading_item_sources LIMIT 1").fetchone() is None  # 未收藏前不挂条目


def test_prepare_refresh_recaptures_saved_full_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """拦截页被当全文存下后，缺省仍复用，refresh=True 必须真重抓并登记新版本。"""
    env, calls = _make_env(tmp_path), []
    cid = _candidate(env, tmp_path)
    better = web_capture.Page(_FULL + "\n\nUpdated body.", "<html><body>real article</body></html>")
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: calls.append(url) or (_page() if len(calls) == 1 else better))
    rs = env.reading_sources
    wrong = rs.prepare("candidate", cid)
    assert rs.prepare("candidate", cid).id == wrong.id and len(calls) == 1  # 缺省复用
    fresh = rs.prepare("candidate", cid, refresh=True)
    assert fresh.id != wrong.id and calls == [_URL, _URL]  # refresh 强制重抓出新版本
    revision, digest = rs.html_original("candidate", cid)
    assert revision == "source:" + fresh.id and digest == fresh.source_hash


def test_prepare_item_reuses_the_candidate_capture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env, calls = _make_env(tmp_path), []
    cid = _candidate(env, tmp_path)
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: calls.append(url) or _page())
    rs = env.reading_sources
    captured = rs.prepare("candidate", cid)
    item = env.workspace.import_item(
        filename="feed-x.txt", title=_TITLE, domain="AI算力", media_type="text/plain",
        data=b"feed stub", text="stub", origin="feed_metadata", origin_url=_URL, visibility="public_source",
    )
    shared = rs.prepare("item", item["id"])
    assert shared.id == captured.id and len(calls) == 1  # 同源全文直接复用，不重复抓
    with env.workspace.connection() as db:
        row = db.execute("SELECT source_id FROM reading_item_sources WHERE item_id=?", (item["id"],)).fetchone()
    assert row["source_id"] == captured.id


def test_keep_candidate_l2_stores_html_original_with_verbatim_anchor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _make_env(tmp_path)
    cid = _candidate(env, tmp_path)
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: _page())
    kept = env.briefing.keep_candidate_l2(env.sources.list()[0]["id"], cid, request_id="keep-original")
    item, page = kept["item"], kept["knowledge_page"]
    assert item["media_type"] == "text/html" and item["filename"].endswith(".html")
    view = env.workspace.get_item(item["id"])
    assert view["text"] == _FULL  # 智库条目正文就是全文
    assert item["excerpt"] in _FULL and item["anchor_confidence"] == "exact"  # 锚定原文逐字片段
    assert page is not None
    with env.workspace.connection() as db:
        link = db.execute("SELECT source_id FROM reading_item_sources WHERE item_id=?", (item["id"],)).fetchone()
    revision, digest = env.reading_sources.html_original("item", item["id"])
    assert link["source_id"] == revision.removeprefix("source:") and digest


def test_keep_candidate_l2_falls_back_to_snapshot_without_capture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _make_env(tmp_path)
    cid = _candidate(env, tmp_path)
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: (_ for _ in ()).throw(WorkspaceError("offline", 422)))
    kept = env.briefing.keep_candidate_l2(env.sources.list()[0]["id"], cid, request_id="keep-snapshot")
    item = kept["item"]
    assert item["media_type"] == "text/plain" and item["filename"].endswith(".txt")
    assert "核心增量" in env.workspace.get_item(item["id"])["text"]  # 退回摘要快照
    assert env.reading_sources.html_original("item", item["id"]) == ("", "")


def test_keep_pdf_candidate_keeps_the_pdf_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _make_env(tmp_path)
    cid = _candidate(env, tmp_path, url="https://arxiv.org/abs/2401.12345")
    pdf_hash = env.workspace.write_object(b"%PDF-1.4 stub")
    with env.workspace.connection(write=True) as db:
        db.execute("INSERT INTO paper_downloads(candidate_id,source_hash) VALUES (?,?)", (cid, pdf_hash))
    text_hash = env.workspace.write_object(_FULL.encode())

    def fake_prepare(target_type: str, target_id: str, **_kw: Any) -> ReadingSource:
        return ReadingSource("pdf-source", _TITLE, "https://arxiv.org/pdf/2401.12345", "full_text", text_hash, "public_source", pdf_hash)

    monkeypatch.setattr(env.reading_sources, "prepare", fake_prepare)
    with env.workspace.connection(write=True) as db:  # 真实流程里 prepare 会登记版本，假替身要补上
        env.reading_sources._insert(db, fake_prepare("candidate", cid), pdf_hash)
    kept = env.briefing.keep_candidate_l2(env.sources.list()[0]["id"], cid, request_id="keep-pdf")
    item = kept["item"]
    assert item["media_type"] == "application/pdf"
    with env.workspace.connection() as db:
        row = db.execute("SELECT item_id FROM paper_downloads WHERE candidate_id=?", (cid,)).fetchone()
        assert row["item_id"] == item["id"]  # 与论文卡「收藏智库」得到同一个条目


def test_open_visible_wires_the_registration_callback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _make_env(tmp_path)
    cid = _candidate(env, tmp_path)
    seen: list[str] = []
    monkeypatch.setattr(web_capture, "open_visible", seen.append)
    env.reading_sources.open_visible("candidate", cid)
    assert seen == [_URL]


def test_visible_prepare_recaptures_even_with_saved_full_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env, visible_calls = _make_env(tmp_path), []
    cid = _candidate(env, tmp_path)
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: _page())

    def fake_visible() -> web_capture.Page:
        visible_calls.append(True)
        return _page()

    monkeypatch.setattr(web_capture, "capture_visible", fake_visible)
    rs = env.reading_sources
    first = rs.prepare("candidate", cid)
    assert visible_calls == []
    second = rs.prepare("candidate", cid, visible=True)
    assert visible_calls == [True]  # 人工保存显式重取，绕过已存全文
    assert second.coverage == "full_text" and second.source_hash


def test_item_with_legacy_stub_full_text_refetches_on_prepare(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """已伴读过的旧条目（全文实为渲染壳、无快照）再取原文时自动升级为真全文+快照。"""
    env, calls = _make_env(tmp_path), []
    cid = _candidate(env, tmp_path)
    rs = env.reading_sources
    stub_hash = env.workspace.write_object(b"stub outline text")
    with env.workspace.connection(write=True) as db:
        rs._insert(db, ReadingSource("stub-source", _TITLE, _URL, "full_text", stub_hash, "public_source"), stub_hash)
        db.execute("INSERT INTO reading_source_captures(origin,excerpt_hash,source_id) VALUES(?,?,?)", (_URL, "", "stub-source"))
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: calls.append(url) or _page())
    item = env.workspace.import_item(
        filename="feed-y.txt", title=_TITLE, domain="AI算力", media_type="text/plain",
        data=b"stub", text="stub", origin="feed_metadata", origin_url=_URL, visibility="public_source",
    )
    upgraded = rs.prepare("item", item["id"])
    assert calls == [_URL]  # 旧壳全文自动重取
    assert upgraded.id != "stub-source" and upgraded.source_hash  # 升级为带快照的新版本
    revision, digest = rs.html_original("item", item["id"])
    assert digest == upgraded.source_hash
    assert rs.prepare("item", item["id"]).id == upgraded.id and len(calls) == 1  # 升级完成后不再重取


def test_doc_kind_splits_pdf_and_web(tmp_path: Path) -> None:
    """伴读文档类型判定：arXiv/*.pdf 链接与 PDF 元数据判 paper，其余网页判 web。"""
    env = _make_env(tmp_path)
    rs = env.reading_sources
    cid_web = _candidate(env, tmp_path, url="https://example.org/article")
    cid_pdf = _candidate(env, tmp_path, url="https://arxiv.org/abs/2401.12345")
    assert rs.doc_kind("candidate", cid_web) == "web"
    assert rs.doc_kind("candidate", cid_pdf) == "paper"
    pdf_item = env.workspace.import_item(
        filename="paper.pdf", title=_TITLE, domain="AI算力", media_type="application/pdf",
        data=b"%PDF-1.4 stub", text="paper body", origin="feed_metadata",
        origin_url="https://arxiv.org/abs/2401.12345", visibility="public_source",
    )
    web_item = env.workspace.import_item(
        filename="page.txt", title=_TITLE, domain="AI算力", media_type="text/plain",
        data=b"page stub", text="page body", origin="feed_metadata",
        origin_url="https://example.org/article", visibility="public_source",
    )
    assert rs.doc_kind("item", pdf_item["id"]) == "paper"
    assert rs.doc_kind("item", web_item["id"]) == "web"
    with pytest.raises(WorkspaceError):
        rs.doc_kind("bogus", "whatever")


def test_stream_markdown_force_regenerates_and_respects_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """二次伴读：默认命中缓存 0 Token；force=True 忽略缓存按当前类型提示词覆盖重生成。"""
    env, calls = _make_env(tmp_path), []
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: calls.append(url) or _page())
    cid = _candidate(env, tmp_path)
    monkeypatch.setattr(env.settings, "get_model_pool", lambda: {"app_configs": {}})
    generations = {"n": 0}

    def fake_stream(*, model_uid: str = "", **_kw: Any) -> Any:
        generations["n"] += 1
        reply = (
            f"# 伴读报告 v{generations['n']}\n\n## 1. 痛点与实质增量\n核心结论。"
            "\n\n## 2. 核心机制与设计权衡\n机制。\n\n## 3. 证据、基线与归因分析\n证据。"
            "\n\n## 4. 隐含假设与失效场景\n边界。\n\n## 5. 可迁移启发、复现门槛与审稿人质询\n复现条件。"
        )
        yield {"type": "start", "model_uid": "stub-model"}
        yield {"type": "delta", "text": reply}
        yield {"type": "done", "reply": reply, "model_uid": "stub-model", "duration_ms": 5}

    monkeypatch.setattr(env.settings, "stream_pool_model", fake_stream)
    source = env.reading_sources.prepare("candidate", cid)
    first = list(env.reading_reports.stream_markdown(source, doc_kind="paper"))
    assert first[-1]["type"] == "done" and generations["n"] == 1
    cached = list(env.reading_reports.stream_markdown(source, doc_kind="paper"))
    assert cached[0]["type"] == "cached" and generations["n"] == 1
    again = list(env.reading_reports.stream_markdown(source, force=True, doc_kind="paper"))
    assert again[-1]["type"] == "done" and generations["n"] == 2
    assert "v2" in again[-1]["markdown"], "force 应覆盖旧缓存"
    with pytest.raises(WorkspaceError):
        list(env.reading_reports.stream_markdown(source, doc_kind="bogus"))


def test_card_claim_thesis_extracts_both_doc_kinds() -> None:
    """快读论点抽取适配两类文稿首节（痛点与实质增量/核心事实与量化基线），并兜旧版节名。"""
    from mica.knowledge.reading_reports import report_card_thesis

    paper_new = (
        "请只根据当前文档的原文，用 Markdown 做学术论文深度技术伴读。\n\n"
        "## 1. 痛点与实质增量\n- 现有方案吞吐受限，本篇以动态分片突破该瓶颈。\n\n## 2. 核心机制与设计权衡\n（正文）"
    )
    web_new = (
        "请只根据当前标签页的原文，用 Markdown 做技术与情报深度伴读。\n\n"
        "## 1. 核心事实与量化基线\n- 厂商官宣 448G SerDi 已流片，量产提前至明年。\n\n## 2. 技术逻辑与关键权衡\n（正文）"
    )
    legacy_web_gemini = (
        "## 1. 事件与增量\n官宣量产时间表提前 [p1]\n\n## 2. 核心事实\n448G SerDes 已完成硅验证 [p2]\n\n"
        "## 3. 技术解读\n（正文）\n\n## 6. 影响与跟踪\n（正文）"
    )
    assert "动态分片突破" in report_card_thesis({"markdown": paper_new})
    assert "448G SerDi 已流片" in report_card_thesis({"markdown": web_new})
    assert "448G SerDes 已完成硅验证" in report_card_thesis({"markdown": legacy_web_gemini})
    assert report_card_thesis({"markdown": "## 可信度与存疑点\n无论点节"}) == ""
