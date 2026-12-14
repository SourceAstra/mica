"""v0.1.10 基线补缺口：演讲 PPT 三端点、微信公众号草稿推送、伴读原件下载（PDF/网页快照）契约。

2026-12-13 覆盖盘点结论：`/outputs/{id}/ppt*`、`/outputs/{id}/wechat-draft`、
`/reader/{id}/original.pdf` 此前零用例。本文件全部走替身，不触外网、不真跑 NotebookLM。
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import types
import zipfile
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from mica.knowledge.workspace import WorkspaceStore
from mica.main import create_app

TASK_PROFILE: dict[str, Any] = {
    "revision_id": "profile-rev-1",
    "profile": {
        "task_title": "技术写作",
        "goal": "成稿",
        "occupation": "工程师",
        "domains": ["存储系统"],
        "depth": "practical",
        "languages": ["zh"],
        "task_question": "互连与封装实测",
        "private_constraints": "",
    },
}
PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc`\x00\x00"
    b"\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
)
BODY_MD = "## 摘要\n\n本文给出互连功耗与时延的实测对比。\n\n## 结论\n\n建议在 N3 世代采用 224G Serdes。\n"


@pytest.fixture()
def app(tmp_path: Path):
    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    return create_app()


@pytest.fixture()
def client(app: Any):
    with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000)) as c:
        _seed_active_profile(app)  # 画像门是 output/reader 路由的全局前置（lifespan 起来后种）
        yield c


def _seed_active_profile(app: Any, domains: list[str] | None = None) -> None:
    """workshop 各 output 路由有「请先确认并启用人物画像」前置门（409），先种一个已激活画像。"""
    import json
    from datetime import datetime, timezone

    doms = domains or ["存储系统"]
    now = datetime.now(timezone.utc).isoformat()
    payload = json.dumps({
        "profile": {
            "domains": doms,
            "output_kind": "research_memo",
            "task_title": "技术写作",
            "goal": "成稿",
            "occupation": "工程师",
            "depth": "practical",
            "languages": ["zh"],
            "task_question": "互连与封装实测",
            "private_constraints": "",
        }
    }, ensure_ascii=False)
    with app.state.workspace.connection(write=True) as db:
        db.execute(
            "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('prof-v010-1', ?, ?)",
            (now, payload),
        )
        db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'prof-v010-1')")


def _finalized_output(app: Any, body: str = BODY_MD) -> dict[str, Any]:
    """人工撰稿 → 人工审计通过 → 定稿，返回 doc（含 output 与 revision_id）。"""
    ws: WorkspaceStore = app.state.workspace
    doc = ws.create_output(
        kind="research_memo",
        title="224G 互连实测笔记",
        source_id=None,
        request_id=f"req-{hashlib.sha256(body.encode()).hexdigest()[:12]}",
        task_profile=TASK_PROFILE,
        generated_body=body,
        author_mode="manual",
    )
    oid = doc["output"]["id"]
    rev = doc["output"]["revision_id"]
    audit = app.state.studio.audit(oid, revision_id=rev, mode="human", verdict="pass")
    app.state.studio.finalize(oid, revision_id=rev, audit_id=audit["id"], confirm=True)
    return app.state.workspace.get_output(oid)


def _enable_ppt(app: Any, cli_path: str = "/bin/true") -> None:
    """默认用真实存在的 /bin/true 占位（find_notebooklm_cli 只验存在性）；CLI 调用一律由 monkeypatch 拦截。"""
    app.state.settings.update_studio_channels({"enabled": True, "cli_path": cli_path})


def _write_manifest(deck_dir: Path, fingerprint: str, deck_name: str) -> None:
    import json

    (deck_dir / ".ppt-manifest.json").write_text(
        json.dumps({"fingerprint": fingerprint, "deck": deck_name, "version": "1"}), encoding="utf-8"
    )


def _fake_pptx(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("ppt/presentation.xml", "<p:presentation/>")


def _seed_candidate(app: Any, *, url: str, title: str, excerpt: str) -> str:
    from tests.test_v5_1_taste_sleep_loop import _id, _now, _seed_candidate

    sources = app.state.sources
    src = sources.add(title="Public feed", domain="AI算力", url="https://example.org/rss", adapter="rss")
    env = types.SimpleNamespace(workspace=app.state.workspace, sources=sources)
    return _seed_candidate(env, source_id=src["id"], title=title, url=url, excerpt=excerpt, domain="AI算力")


# ---------------------------------------------------------------------------
# 演讲 PPT：GET 状态 / POST 生成 / GET 预览
# ---------------------------------------------------------------------------

def test_ppt_status_empty_and_generation_gate(app: Any, client: TestClient) -> None:
    oid = _finalized_output(app)["output"]["id"]
    res = client.get(f"/api/v1/outputs/{oid}/ppt")
    assert res.status_code == 200
    payload = res.json()
    assert payload["decks"] == []
    assert payload["generation_enabled"] is False  # 默认不开；用户须到设置→创作台开启
    assert payload["stale"] is False


def test_ppt_generate_409_when_disabled(app: Any, client: TestClient) -> None:
    oid = _finalized_output(app)["output"]["id"]
    res = client.post(f"/api/v1/outputs/{oid}/ppt", json={})
    assert res.status_code == 409
    assert "演讲 PPT 未启用" in res.json()["error"]


def test_ppt_generate_422_when_cli_invalid(app: Any, client: TestClient) -> None:
    """cli_path 指向不存在的路径 → cli_err 门 422。切勿用空串（会自动发现本机真 CLI，产生真实外部调用）。"""
    oid = _finalized_output(app)["output"]["id"]
    _enable_ppt(app, cli_path="/nonexistent/fake-notebooklm")
    res = client.post(f"/api/v1/outputs/{oid}/ppt", json={})
    assert res.status_code == 422
    assert "无效" in res.json()["error"]


def test_ppt_generate_502_when_cli_fails(app: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import mica.knowledge.studio_service as studio_api

    oid = _finalized_output(app)["output"]["id"]
    _enable_ppt(app)
    monkeypatch.setattr(studio_api, "require_notebooklm_version", lambda cli: "3.4.0")

    def fake_run(cli: str, args: list[str], *, timeout: int, cancelled=None):
        if args and args[0] == "create":
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="google 登录态失效")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(studio_api, "run_notebooklm", fake_run)
    res = client.post(f"/api/v1/outputs/{oid}/ppt", json={})
    assert res.status_code == 502
    assert "NotebookLM 命令失败" in res.json()["error"]
    assert "登录态失效" in res.json()["error"]


def test_ppt_generate_success_writes_deck_and_manifest(
    app: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mica.knowledge.studio_service as studio_api

    oid = _finalized_output(app)["output"]["id"]
    _enable_ppt(app)
    monkeypatch.setattr(studio_api, "require_notebooklm_version", lambda cli: "3.4.0")
    calls: list[list[str]] = []

    def fake_run(cli: str, args: list[str], *, timeout: int, cancelled=None):
        calls.append(args)
        if args[0] == "create":
            return subprocess.CompletedProcess(args, 0, stdout='{"notebook": {"id": "nb-abc123"}}', stderr="")
        if args[:2] == ["source", "add"]:
            return subprocess.CompletedProcess(args, 0, stdout='{"source": {"id": "src-1"}}', stderr="")
        if args[:1] == ["download"]:
            pending = Path(args[2])
            pending.parent.mkdir(parents=True, exist_ok=True)
            _fake_pptx(pending)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(studio_api, "run_notebooklm", fake_run)
    res = client.post(f"/api/v1/outputs/{oid}/ppt", json={})
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["ok"] is True and payload["reused"] is False
    deck_name = payload["decks"][0]["name"]
    assert deck_name.endswith(".pptx")
    assert [args[0] for args in calls][:3] == ["create", "source", "source"]  # 建笔记本→传源→等待
    assert any(args[:1] == ["generate"] for args in calls)
    assert any(args[:1] == ["download"] for args in calls)

    status = client.get(f"/api/v1/outputs/{oid}/ppt").json()
    assert status["generation_enabled"] is True
    assert status["decks"] and status["decks"][0]["name"] == deck_name
    assert status["stale"] is False  # fingerprint 命中，不算过期
    assert "download_url" in status["decks"][0]


def test_ppt_status_flags_stale_when_fingerprint_drifts(app: Any, client: TestClient) -> None:
    from mica.knowledge.studio_service import _ppt_fingerprint
    from mica.knowledge.studio_ppt import find_slide_decks

    oid = _finalized_output(app)["output"]["id"]
    _enable_ppt(app)
    assert find_slide_decks(app.state.workspace, oid) == []
    deck_dir = app.state.workspace._figure_dir(oid, create=True)
    _fake_pptx(deck_dir / "slides.pptx")
    _write_manifest(deck_dir, "fp-stale", "slides.pptx")

    status = client.get(f"/api/v1/outputs/{oid}/ppt").json()
    assert status["decks"] and status["stale"] is True  # 指纹不匹配 → 提示正文或配置已更新

    doc = app.state.workspace.get_output(oid)
    fp, _lang = _ppt_fingerprint(app.state, doc, app.state.settings.get_studio_channels()["ppt"])
    from mica.knowledge.studio_service import _ppt_deck_version

    _write_manifest(deck_dir, fp + "\0" + "x", "slides.pptx")  # 先错指纹
    status = client.get(f"/api/v1/outputs/{oid}/ppt").json()
    assert status["stale"] is True
    _write_manifest(deck_dir, fp, "slides.pptx")  # 再写对指纹；version 用真实 尺寸-mtime
    real_version = _ppt_deck_version(deck_dir / "slides.pptx")
    import json as _json

    (deck_dir / ".ppt-manifest.json").write_text(
        _json.dumps({"fingerprint": fp, "deck": "slides.pptx", "version": real_version}), encoding="utf-8"
    )
    status = client.get(f"/api/v1/outputs/{oid}/ppt").json()
    assert status["stale"] is False and status["decks"][0]["name"] == "slides.pptx"


def test_ppt_preview_404_and_pdf_passthrough(app: Any, client: TestClient) -> None:
    oid = _finalized_output(app)["output"]["id"]
    assert client.get(f"/api/v1/outputs/{oid}/ppt/preview?name=ghost.pptx").status_code == 404

    deck_dir = app.state.workspace._figure_dir(oid, create=True)
    pdf_deck = deck_dir / "slides.pdf"
    pdf_deck.write_bytes(b"%PDF-1.4\n1 0 obj\nendobj\ntrailer\n<<>>\n%%EOF\n")
    res = client.get(f"/api/v1/outputs/{oid}/ppt/preview?name=slides.pdf")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("application/pdf")
    assert res.headers.get("x-content-type-options") == "nosniff"


# ---------------------------------------------------------------------------
# 微信公众号草稿推送（P01 确认门 → 封面/凭证门槛 → 载荷组装 → 简报回执）
# ---------------------------------------------------------------------------

def test_wechat_draft_requires_public_confirm(app: Any, client: TestClient) -> None:
    oid = _finalized_output(app)["output"]["id"]
    res = client.post(f"/api/v1/outputs/{oid}/wechat-draft", json={})
    assert res.status_code == 422
    assert "P01" in res.json()["error"] and "公开" in res.json()["error"]


def test_wechat_draft_422_without_cover_when_no_credentials(app: Any, client: TestClient) -> None:
    """无凭证且无封面时，push_draft 先撞封面硬门槛（422），不发起任何网络请求。"""
    oid = _finalized_output(app)["output"]["id"]
    res = client.post(f"/api/v1/outputs/{oid}/wechat-draft", json={"confirm_public": True})
    assert res.status_code == 422
    # 凭证门先于封面门：无凭证时先报 AppID/AppSecret 缺失（全程不触外网）
    assert "AppID" in res.json()["error"] and "AppSecret" in res.json()["error"]


def test_wechat_draft_success_strips_local_only_and_records_receipt(
    app: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mica.knowledge.studio_service as studio_api

    body_md = BODY_MD + "\n## 任务背景（含 `local_only` 本地私有资料）\n\n内部数据不外发。\n"
    oid = _finalized_output(app, body_md)["output"]["id"]
    app.state.workspace.save_figure(oid, filename="cover.png", data=PNG_1X1)

    captured: dict[str, Any] = {}

    def fake_push_draft(cls, **kwargs: Any) -> dict[str, Any]:
        captured.update(kwargs)
        # 真 push_draft 回执形状（studio.record 用到 media_id/pushed_at/title）
        from mica.knowledge.workspace import _now
        return {"media_id": "M1", "pushed_at": _now(), "title": kwargs.get("title", ""), "reused": False, "url": ""}

    monkeypatch.setattr(
        studio_api,
        "WeChatMPClient",
        type("FakeWeChatMPClient", (studio_api.WeChatMPClient,), {"push_draft": classmethod(fake_push_draft)}),
    )

    res = client.post(
        f"/api/v1/outputs/{oid}/wechat-draft",
        json={"confirm_public": True, "use_first_figure": True},
    )
    assert res.status_code == 200, res.text
    assert res.json()["reused"] is False
    assert captured["title"] == "224G 互连实测笔记"
    assert "内部数据不外发" not in captured["content_md"]  # strip_private 默认剔除 local_only 段
    assert "224G Serdes" in captured["content_md"]
    assert app.state.studio.get_brief(oid).get("wechat_draft")  # 简报里登记了草稿回执


def test_markdown_to_wechat_html_headings_links_bold() -> None:
    from mica.knowledge.wechat_mp import markdown_to_wechat_html

    md = "## 结论\n\n参见 [报告](https://example.org/r)\n\n**加粗**文本"
    html = markdown_to_wechat_html(md)
    assert "结论" in html and "<h2" in html
    assert 'href="https://example.org/r"' in html
    assert "**加粗**" not in html and "加粗" in html  # 行内加粗被转成样式标签


# ---------------------------------------------------------------------------
# 伴读原件下载：PDF 原件（inline / attachment）与网页快照原件
# ---------------------------------------------------------------------------

def test_reader_original_pdf_inline_and_attachment_disposition(
    app: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    cid = _seed_candidate(app, url="https://arxiv.org/abs/2401.12345", title="Tigon 论文", excerpt="互连实测。")
    pdf_bytes = b"%PDF-1.4\nstub\n%%EOF\n"
    pdf_hash = app.state.workspace.write_object(pdf_bytes)
    with app.state.workspace.connection(write=True) as db:
        db.execute("INSERT INTO paper_downloads(candidate_id,source_hash) VALUES (?,?)", (cid, pdf_hash))
    app.state.reading_sources.capture(app.state.reading_sources.candidate(cid), "full text", original_hash=pdf_hash)
    kept = app.state.briefing.keep_candidate_l2(app.state.sources.list()[0]["id"], cid, request_id="keep-pdf-1")
    item_id = kept["item"]["id"]
    revision = f"original:{pdf_hash}"

    inline = client.get(f"/api/v1/reader/item/{item_id}/original.pdf?revision={revision}")
    assert inline.status_code == 200
    assert inline.headers["content-type"].startswith("application/pdf")
    assert inline.content == pdf_bytes
    assert inline.headers["content-disposition"].startswith("inline")

    download = client.get(f"/api/v1/reader/item/{item_id}/original.pdf?revision={revision}&download=1")
    assert download.status_code == 200
    assert download.headers["content-disposition"].startswith("attachment")


def test_reader_original_pdf_guards_stale_revision(app: Any, client: TestClient) -> None:
    cid = _seed_candidate(app, url="https://arxiv.org/abs/2401.99999", title="无原件论文", excerpt="摘要。")
    stale = client.get(f"/api/v1/reader/candidate/{cid}/original.pdf?revision=original:deadbeef")
    assert stale.status_code == 409  # 版本不匹配必须重新打开工作台


def test_reader_original_html_serves_snapshot_verbatim(
    app: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mica.knowledge import web_capture

    snapshot = "<html><head><title>t</title></head><body><article>正文快照</article></body></html>"
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: web_capture.Page("正文全文", snapshot))
    cid = _seed_candidate(app, url="https://example.org/article", title="快照文", excerpt="摘要。")
    app.state.reading_sources.prepare("candidate", cid)
    res = client.get(f"/api/v1/reader/candidate/{cid}/original.html")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/html")
    assert res.text == snapshot

    stale = client.get(f"/api/v1/reader/candidate/{cid}/original.html?revision=source:other")
    assert stale.status_code == 409
