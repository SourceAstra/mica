"""统一取原文入口与「收藏即原件」回归：登记、复用、网页快照原件、PDF 原件、可见窗口登记。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from tests.test_v5_1_taste_sleep_loop import _make_env, _seed_candidate, _seed_cluster
from mica.ingest.doc_extract import _collect_pdf_pages
from mica.knowledge import discovery_papers as dp_mod, reading_sources as rs_mod, web_capture
from mica.knowledge.deep_intel import DeepIntelService
from mica.knowledge.reading_reports import ReadingSource
from mica.knowledge.reading_sources import ExternalReadingBound
from mica.knowledge.workspace import WorkspaceError
from mica.search.pipeline import get_search_runtime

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
    env, calls = _make_env(tmp_path), []
    cid = _candidate(env, tmp_path)
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: calls.append(url) or _page())
    env.reading_sources.prepare("candidate", cid)  # 桌面端入库不联网：原件先取回到本地
    kept = env.briefing.keep_candidate_l2(env.sources.list()[0]["id"], cid, request_id="keep-original")
    assert len(calls) == 1  # 入库不再抓取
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


def test_keep_requires_fetched_original_on_desktop_and_im_fetches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """桌面端入库不联网：没取回原件就提示先取回；IM 端没有「先下载」入口，入库时自动取件，取不到退回摘要快照。"""
    env, calls = _make_env(tmp_path), []
    src = env.sources.add(title="Public feed", domain="AI算力", url="https://example.org/rss", adapter="rss")
    cluster_id, cid = _seed_cluster(env, source_id=src["id"], title=_TITLE, url=_URL, excerpt=_EXCERPT, domain="AI算力")
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: calls.append(url) or (_ for _ in ()).throw(WorkspaceError("offline", 422)))
    with pytest.raises(WorkspaceError, match="入库前请先取回"):
        env.briefing.keep_signal(cluster_id, request_id="keep-desktop")
    assert calls == []
    kept = env.briefing.keep_signal(cluster_id, request_id="keep-im", require_original=False)
    assert calls == [_URL]
    item = kept["item"]
    assert item["media_type"] == "text/plain" and item["filename"].endswith(".txt")
    assert "核心增量" in env.workspace.get_item(item["id"])["text"]  # 退回摘要快照
    assert env.reading_sources.html_original("item", item["id"]) == ("", "")


def test_original_ready_follows_the_fetched_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """信号簇与信息流载荷带 original_ready：取回原文后由假变真，前端据此先出「先取回原文」。"""
    env = _make_env(tmp_path)
    src = env.sources.add(title="Public feed", domain="AI算力", url="https://example.org/rss", adapter="rss")
    cluster_id, cid = _seed_cluster(env, source_id=src["id"], title=_TITLE, url=_URL, excerpt=_EXCERPT, domain="AI算力")

    def cluster() -> dict[str, Any]:
        return next(c for c in env.briefing.radar_clusters(tier="T1")["clusters"] if c["id"] == cluster_id)

    def entry() -> dict[str, Any]:
        return next(c for c in env.discovery.candidates(status="all", domain="", source_id=src["id"], offset=0)["candidates"] if c["id"] == cid)

    assert cluster()["original_ready"] is False and entry()["original_ready"] is False
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: _page())
    env.reading_sources.prepare("candidate", cid)
    assert cluster()["original_ready"] is True and entry()["original_ready"] is True


def test_keep_pdf_candidate_keeps_the_pdf_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _make_env(tmp_path)
    cid = _candidate(env, tmp_path, url="https://arxiv.org/abs/2401.12345")
    pdf_hash = env.workspace.write_object(b"%PDF-1.4 stub")
    with env.workspace.connection(write=True) as db:
        db.execute("INSERT INTO paper_downloads(candidate_id,source_hash) VALUES (?,?)", (cid, pdf_hash))
    env.reading_sources.capture(env.reading_sources.candidate(cid), _FULL, original_hash=pdf_hash)  # 如同取文时登记原件
    kept = env.briefing.keep_candidate_l2(env.sources.list()[0]["id"], cid, request_id="keep-pdf")
    item = kept["item"]
    assert item["media_type"] == "application/pdf"
    with env.workspace.connection() as db:
        row = db.execute("SELECT item_id FROM paper_downloads WHERE candidate_id=?", (cid,)).fetchone()
        assert row["item_id"] == item["id"]  # 与论文卡「收藏智库」得到同一个条目


def test_item_with_pdf_link_reads_as_paper_and_fetches_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """智库条目挂着 PDF 链接却只存了摘要快照：按论文对待，取原文＝下载 PDF 挂到条目，不走网页抓取。"""
    from starlette.testclient import TestClient

    from mica.main import create_app

    url, pdf = "https://example.org/talks/srv6-mrc.pdf", b"%PDF-1.4\n%%EOF"
    monkeypatch.setattr(rs_mod, "download_arxiv_pdf_bytes", lambda u, _t="": (pdf, "original.pdf"))
    monkeypatch.setattr(rs_mod, "extract_pdf_structured", lambda _b: _collect_pdf_pages([_FULL], 2 ** 21, "test"))
    captured: list[str] = []
    monkeypatch.setattr(web_capture, "capture", lambda u, **_kw: captured.append(u) or _page())
    monkeypatch.setenv("MICA_DATA_DIR", str(tmp_path))
    with TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers={"Origin": "http://127.0.0.1"}) as client:
        client.app.state.profiles.current = lambda: {"id": "test", "name": "Test"}  # 过全局引导门
        item = client.app.state.workspace.import_item(
            filename="deep-intel-x.txt", title=_TITLE, domain="AI算力", media_type="text/plain",
            data=b"stub", text="stub", origin="signal_snapshot", origin_url=url, visibility="public_source",
        )
        base = f"/api/v1/reader/item/{item['id']}"
        att = client.get(f"{base}/workspace").json()["attachment"]
        assert att["kind"] == "pdf" and not att["downloaded"] and not att["pdf_url"]  # 提示下载原件，而非取回网页
        assert client.post(f"{base}/prepare", json={"mode": "full", "strict": True}).status_code == 200
        att = client.get(f"{base}/workspace").json()["attachment"]
        assert att["downloaded"] and client.get(att["pdf_url"]).content == pdf and captured == []

        # 网页快照原件＋看起来像 PDF 的链接（如 arXiv 摘要页）：维持网页判定，不变成「待下载论文」
        web_url = "https://arxiv.org/abs/2401.12345"
        web = client.app.state.workspace.import_item(
            filename="abs.html", title=_TITLE, domain="AI算力", media_type="text/html", data=_SNAPSHOT.encode(), text=_FULL,
            origin="external_readonly", origin_url=web_url, visibility="public_source",
        )
        client.app.state.reading_sources._attach_full_text(
            web, web_url, _FULL, client.app.state.workspace.write_object(_SNAPSHOT.encode()), force=True
        )
        att = client.get(f"/api/v1/reader/item/{web['id']}/workspace").json()["attachment"]
        assert att["kind"] is None and att["html_url"]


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


# ---------- 外部伴读报告的绑定：原文版本前移不得让报告失联 ----------

def _keep(env: Any, cid: str) -> dict[str, Any]:
    """与 keep_candidate 处理器同序：原件先取回到本地，收藏后把已有伴读绑到条目上。"""
    env.reading_sources.prepare("candidate", cid)
    kept = env.briefing.keep_candidate_l2(env.sources.list()[0]["id"], cid, request_id=f"keep-{cid[:8]}")
    env.reading_sources.link_kept_item("candidate", cid, kept["item"], reading_candidate_id=kept["reading_candidate_id"],
                                       material_revision=kept["reading_material_revision"])
    return kept["item"]


def _save(env: Any, cid: str, revision: str, tail: str) -> None:
    env.reading_sources.save_external_report("candidate", cid, revision=revision, markdown=f"# 伴读\n\n{tail}")


def test_keep_after_external_report_keeps_it_reachable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """先导入报告再收藏：报告跟随新取到的全文，发现页与智库条目都可见且可检索。"""
    env = _make_env(tmp_path)
    cid = _candidate(env, tmp_path)
    rs = env.reading_sources
    _save(env, cid, rs.external_report("candidate", cid)["external_revision"], "先导入后收藏 gyjhk。")
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: _page())
    item = _keep(env, cid)
    for target_type, target_id in (("candidate", cid), ("item", item["id"])):
        assert rs.external_report(target_type, target_id)["external_report"]["markdown"].endswith("gyjhk。")
    rt = get_search_runtime(env.workspace)
    rt.coordinator.ensure_indexed()
    assert rt.coordinator.read_document(f"report:{item['id']}") is not None


def test_keep_never_shadows_report_when_refetched_text_changed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """旧壳全文上绑了报告，收藏时站点正文已变：宁可退回摘要快照，也不让报告失联。"""
    env = _make_env(tmp_path)
    cid = _candidate(env, tmp_path)
    pages = iter([web_capture.Page(_FULL, ""), web_capture.Page(_FULL + "\n\nUpdated body.", _SNAPSHOT)])
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: next(pages))
    rs = env.reading_sources
    shell = rs.prepare("candidate", cid)
    _save(env, cid, "source:" + shell.id, "正文变了也不丢 tkwv。")
    item = _keep(env, cid)
    assert rs.external_report("candidate", cid)["external_revision"] == "source:" + shell.id
    assert rs.external_report("item", item["id"])["external_report"]["markdown"].endswith("tkwv。")


def test_recapture_carries_report_only_when_text_is_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """文本未变的重抓（如旧壳补原件）报告跟着走；正文变了的，报告留在原版本并尊重「保留已绑定版本」。"""
    env = _make_env(tmp_path)
    cid = _candidate(env, tmp_path)
    pages = iter([web_capture.Page(_FULL, ""), _page(), web_capture.Page(_FULL + " Site updated.", _SNAPSHOT)])
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: next(pages))
    rs = env.reading_sources
    shell = rs.prepare("candidate", cid)
    _save(env, cid, "source:" + shell.id, "补原件后仍在 ukjm。")
    fresh = rs.prepare("candidate", cid, refresh=True)
    assert rs.external_report("candidate", cid)["external_revision"] == "source:" + fresh.id
    with pytest.raises(ExternalReadingBound):
        rs.prepare("candidate", cid, refresh=True, preserve_external=True)
    assert rs.external_report("candidate", cid)["external_report"]["markdown"].endswith("ukjm。")


def test_candidate_report_stays_indexed_after_item_recapture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """先收藏后在发现页导入报告，再打开智库详情页触发重抓：报告仍可见、仍可检索。"""
    env = _make_env(tmp_path)
    cid = _candidate(env, tmp_path)
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: _page())
    item = _keep(env, cid)
    rs = env.reading_sources
    _save(env, cid, rs.external_report("candidate", cid)["external_revision"], "先收藏后报告 plmq。")
    rt = get_search_runtime(env.workspace)
    rt.coordinator.ensure_indexed()
    assert rt.coordinator.read_document(f"report:{item['id']}") is not None
    rs.prepare("item", item["id"], refresh=True)
    rt.coordinator.ensure_indexed()
    assert rt.coordinator.read_document(f"report:{item['id']}") is not None, "条目改挂新原文版本后报告应仍在索引里"
    assert rs.external_report("item", item["id"])["external_report"]["markdown"].endswith("plmq。")


def test_saved_external_report_can_be_deleted_over_http(tmp_path: Path) -> None:
    """防覆盖守卫只约束导入：DELETE 必须删得掉已导入的结果，而不是恒 409 或空转。"""
    from starlette.applications import Starlette
    from starlette.routing import Route
    from starlette.testclient import TestClient

    from mica.api.reading_reports import reading_external_report
    from mica.main import workspace_error

    env = _make_env(tmp_path)
    cid = _candidate(env, tmp_path)
    revision = env.reading_sources.external_report("candidate", cid)["external_revision"]
    app = Starlette(
        routes=[Route("/api/v1/reader/{target_type}/{target_id}/external-report", reading_external_report, methods=["PUT", "DELETE"])],
        exception_handlers={WorkspaceError: workspace_error},
    )
    for name in ("workspace", "usage", "reading_sources"):
        setattr(app.state, name, getattr(env, name))
    client = TestClient(app)
    path = f"/api/v1/reader/candidate/{cid}/external-report"
    assert client.put(path, json={"revision": revision, "markdown": "# 伴读\n\n可删除 zqxd。"}).status_code == 200
    assert client.put(path, json={"revision": revision, "markdown": "再导入"}).status_code == 409, "已保存后仍不得覆盖导入"
    assert client.request("DELETE", path, json={"revision": revision}).status_code == 200
    assert env.reading_sources.external_report("candidate", cid)["external_report"] is None


def test_prepare_knowledge_page_upgrades_excerpt_and_preserves_audit_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """基于摘要快照发布的知识页点「取回正文」或重新抓取后，阅读工作台展示升级全文并保持审计锚点不可变。"""
    env = _make_env(tmp_path)
    src = env.sources.add(title="Public feed", domain="AI算力", url="https://example.org/rss", adapter="rss")
    cluster_id, cid = _seed_cluster(env, source_id=src["id"], title=_TITLE, url=_URL, excerpt=_EXCERPT, domain="AI算力")
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: (_ for _ in ()).throw(WorkspaceError("offline", 422)))
    kept = env.briefing.keep_signal(cluster_id, request_id="keep-kp-upgrade", require_original=False)
    page_id = kept["knowledge_page"]["id"]
    pinned_rev = env.knowledge.get(page_id)["entry"]["source_revision_id"]

    rs = env.reading_sources
    assert rs.item_source("knowledge_page", page_id).coverage == "excerpt"
    monkeypatch.setattr(web_capture, "capture_visible", _page)
    upgraded = rs.prepare("knowledge_page", page_id, strict=True, visible=True)
    assert upgraded.coverage == "full_text"
    assert rs.item_source("knowledge_page", page_id).coverage == "full_text"
    assert rs.html_original("knowledge_page", page_id)[1]
    assert env.knowledge.get(page_id)["entry"]["source_revision_id"] == pinned_rev

    newer = web_capture.Page(_FULL + "\n\nVisible refresh.", "<html><body>v2</body></html>")
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: newer)
    refreshed = rs.prepare("knowledge_page", page_id, strict=True, refresh=True)
    assert refreshed.id != upgraded.id
    assert rs.item_source("knowledge_page", page_id).id == refreshed.id


def test_finding_paper_downloads_and_card_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """深挖证据的论文走同一论文通道：下载原件、登记全文，工作台读卡显示已下载。"""
    from types import SimpleNamespace

    from mica.api.reading_reports import _workspace_state

    env = _make_env(tmp_path)
    DeepIntelService(env.workspace, env.settings, env.sources, env.knowledge).open()
    fid = "finding-1"
    with env.workspace.connection(write=True) as db:
        db.execute(
            """INSERT INTO deep_intel_findings
               (id,target_type,target_id,target_title,domain,title,url,source,published_at,
                impact,summary,why_relevant,created_at)
               VALUES ('finding-1','branch','b1','102.4T','交换芯片与无损传输','CBFC 论文',
                       'https://arxiv.org/abs/2612.27735','arXiv',NULL,'new_evidence','CBFC 摘要','补证','2026-12-28')"""
        )
    monkeypatch.setattr(dp_mod, "download_arxiv_pdf_bytes", lambda _u, _t="": (b"%PDF-1.4\n%%EOF", "arxiv.pdf"))
    monkeypatch.setattr(rs_mod, "extract_pdf_structured", lambda _b: _collect_pdf_pages(["CBFC full text"], 2 ** 21, "test"))

    source = env.reading_sources.prepare("candidate", fid)
    assert source.coverage == "full_text" and source.has_original

    state = SimpleNamespace(
        workspace=env.workspace, usage=env.usage, settings=env.settings,
        reading_sources=env.reading_sources, reading_reports=env.reading_reports,
    )
    card, doc_kind = _workspace_state(state, "candidate", fid)
    assert doc_kind == "paper" and card["prepared"] is True
    assert card["domain"] == "交换芯片与无损传输"
    assert card["attachment"]["downloaded"] is True
    assert card["attachment"]["download_url"] == f"/api/v1/discovery/papers/{fid}/pdf"
    assert card["attachment"]["pdf_url"].startswith(f"/api/v1/reader/candidate/{fid}/original.pdf")


def test_paper_downloads_migration_relaxes_candidate_fk(tmp_path: Path) -> None:
    """旧表 candidate_id 外链订阅候选：迁移重建去约束后，深挖证据的下载行可直接写入。"""
    from mica.core.schema import ensure_shared_schema

    env = _make_env(tmp_path)
    digest = env.workspace.write_object(b"%PDF-1.4\n%%EOF")
    with env.workspace.connection(write=True) as db:
        db.execute("DROP TABLE paper_downloads")
        db.execute("""CREATE TABLE paper_downloads (
            candidate_id TEXT PRIMARY KEY REFERENCES feed_candidates(id) ON DELETE CASCADE,
            source_hash TEXT NOT NULL,
            item_id TEXT REFERENCES items(id) ON DELETE SET NULL)""")
    with env.workspace.connection(write=True) as db:
        ensure_shared_schema(db)
        db.execute("INSERT INTO paper_downloads VALUES('finding-1',?,NULL)", (digest,))
        sql = db.execute("SELECT sql FROM sqlite_master WHERE name='paper_downloads'").fetchone()[0]
    assert "REFERENCES feed_candidates" not in sql
