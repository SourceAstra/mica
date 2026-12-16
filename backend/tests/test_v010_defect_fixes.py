"""v0.1.10 基线缺陷修复的回归防线（测试报告 §五）：搜索排序、企微行内按钮、附件下载限长、渠道稿路由契约。

全部走本机替身（httpx.MockTransport / 打桩抓取），不触外网。
"""

from __future__ import annotations

import os
import sys
import threading
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from starlette.testclient import TestClient

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from mica.channels.base import BaseChannelPlugin
from mica.channels.cards import CardButton, CardDoc, CardListRow, build_feed_nav_card, decode_action_key
from mica.channels.plugins.wecom.plugin import _card_to_wecom_template
from mica.channels.protocol import FeedNavView, SignalCardView
from mica.core.primitives import WorkspaceError
from mica.knowledge.workspace import max_source_bytes
from mica.main import create_app


@pytest.fixture()
def app(tmp_path: Path):
    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    return create_app()


@pytest.fixture()
def client(app: Any):
    from tests.test_v010_feature_contracts import _seed_active_profile

    with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000)) as c:
        _seed_active_profile(app)  # onboarding_required 全局前置门
        yield c


# ---------------------------------------------------------------------------
# 渠道稿派生：create / preflight / render 三个路由的契约（基线盘点时零覆盖）
# ---------------------------------------------------------------------------

def _release_id(client: TestClient, output_id: str) -> str:
    return client.get(f"/api/v1/outputs/{output_id}/releases").json()["releases"][0]["id"]


def test_variant_create_preflight_render_routes(app: Any, client: TestClient) -> None:
    from tests.test_v010_feature_contracts import _finalized_output

    oid = _finalized_output(app)["output"]["id"]
    rid = _release_id(client, oid)
    created = client.post(f"/api/v1/studio/masters/{oid}/{rid}/variants", json={"channel": "wechat_official_account"})
    assert created.status_code == 200, created.text
    variant = created.json()["variant"]
    assert variant["status"] == "variant_draft" and "224G" in variant["title"]

    preflight = client.post(f"/api/v1/studio/variants/{variant['id']}/preflight", json={})
    assert preflight.status_code == 200, preflight.text
    assert isinstance(preflight.json()["variant"]["preflight"]["issues"], list)

    rendered = client.get(f"/api/v1/studio/variants/{variant['id']}/render")
    assert rendered.status_code == 200 and "<section" in rendered.json()["safe_html"]
    assert variant["id"] in {v["id"] for v in client.get("/api/v1/studio/variants").json()["variants"]}


def test_variant_routes_reject_bad_input(app: Any, client: TestClient) -> None:
    from tests.test_v010_feature_contracts import _finalized_output

    oid = _finalized_output(app)["output"]["id"]
    rid = _release_id(client, oid)
    base = "/api/v1/studio"
    assert client.post(f"{base}/masters/{oid}/{rid}/variants", json={"channel": "twitter"}).status_code == 422
    assert client.post(f"{base}/masters/{oid}/{'f' * 32}/variants", json={"channel": "markdown_blog"}).status_code == 404
    assert client.get(f"{base}/variants/{'e' * 32}/render").status_code == 404


# ---------------------------------------------------------------------------
# 直搜原文库：搜索态按相关性排序（原先丢弃检索名次、按更新时间倒序）
# ---------------------------------------------------------------------------

def _keep_doc(app: Any, url: str, title: str, text: str) -> str:
    from mica.knowledge import web_capture
    from tests.test_v010_feature_contracts import _seed_candidate

    capture = partial(lambda u, s, **_kw: web_capture.Page(s, f"<html><body><article>{s}</article></body></html>"), s=text)
    with patch.object(web_capture, "capture", capture):
        cid = _seed_candidate(app, url=url, title=title, excerpt=text)
        app.state.reading_sources.prepare("candidate", cid)
        kept = app.state.briefing.keep_candidate_l2(app.state.sources.list()[0]["id"], cid, request_id=f"keep-{url}")
    return kept["item"]["id"]


def test_unified_search_orders_by_relevance_not_recency(app: Any, client: TestClient) -> None:
    docs = [  # 最相关的一篇最先入库（最旧）：按时间倒序会把它排到最后
        ("https://a.example/800g-module", "800G 光模块实测：功耗与互连预算", "本文实测 800G 光模块的功耗曲线与互连链路预算。"),
        ("https://b.example/800g-switch", "800G 交换机芯片观察：SerDes 与 FEC", "800G 交换机芯片的 SerDes 速率演进。"),
        ("https://c.example/400g-module", "400G 光模块进展与 DSP 方案盘点", "400G 光模块的出货结构与 DSP 集成度。"),
    ]
    ids = [_keep_doc(app, *doc) for doc in docs]
    with app.state.workspace.connection(write=True) as db:
        for day, item_id in zip((1, 2, 3), ids):
            db.execute(
                "UPDATE item_revisions SET metadata=json_set(metadata,'$.updated_at',?) "
                "WHERE revision_id=(SELECT revision_id FROM items WHERE id=?)",
                (f"2026-12-{day:02d}T00:00:00+00:00", item_id),
            )

    titles = [d["title"] for d in client.get("/api/v1/library/unified", params={"query": "800G 光模块"}).json()["documents"]]
    assert titles[0] == docs[0][1]  # 相关性优先，而非最新优先
    from mica.search.pipeline import get_search_runtime
    from mica.search.port import RetrievalFilter

    kernel = get_search_runtime(app.state.workspace).pipeline.search_docs("800G 光模块", RetrievalFilter(scope="active"), limit=20)
    assert titles == [h.meta["title"] for h in kernel.hits]  # 与检索内核的名次逐位一致
    # 不带搜索词时保持原顺序：可信层级 → 更新时间倒序
    plain = [d["title"] for d in client.get("/api/v1/library/unified").json()["documents"]]
    assert plain == [title for _, title, _ in reversed(docs)]


# ---------------------------------------------------------------------------
# 企微模板卡片：行内按钮（信号「详情」）必须映射进按钮列表
# ---------------------------------------------------------------------------

def _signal(i: int) -> SignalCardView:
    return SignalCardView(
        cluster_id=f"{i:032x}", candidate_id=f"cand{i}", title=f"信号标题 {i}", domain="AI算力",
        topic_branch="", latest_day="2026-12-13", tier="t0", depth=1, score=8.0 + i / 10,
        is_exploration=False, evidence_level="b", source_title="src", source_url="https://e.org/a",
        member_count=2, core_claim="c", summary="s", metrics=[], core_result="r", why_you="w",
        matched_probes=[], conflict_summary="", user_verdict="", kept=False, can_read=True, slot=i,
    )


def test_wecom_template_maps_row_buttons_before_nav_buttons() -> None:
    view = FeedNavView(
        scope="radar", domain="", unrated_only=True, offset=0, shown=5, total=12,
        domains=["AI算力", "光互连"], signals=[_signal(i) for i in range(1, 6)],
    )
    tpl = _card_to_wecom_template(build_feed_nav_card(view))
    texts = [b["text"] for b in tpl["button_list"]]
    # 行内「详情」没有文本指令可替代，优先占用 6 个名额；剩余名额给导航按钮
    assert texts == ["[1] 详情", "[2] 详情", "[3] 详情", "[4] 详情", "[5] 详情", "下 5 条"]
    assert decode_action_key(tpl["button_list"][0]["key"]) == ("signal_detail", {"action": "signal_detail", "cluster_id": f"{1:032x}"})


def test_wecom_send_card_treats_row_buttons_as_interactive(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_channels_shared import _DummyRuntime
    from mica.channels.plugins.wecom.plugin import WecomPlugin

    plugin = WecomPlugin()
    plugin.bind(_DummyRuntime(cfg={"enabled": True, "bot_id": "b", "allowed_peers": ["u"]}, secrets={"bot_secret": "s"}))
    sent: list[Any] = []
    monkeypatch.setattr(plugin, "_send_ws_json", sent.append)
    monkeypatch.setattr(plugin, "send_text", lambda *a, **k: sent.append({"text": True}) or "rid")
    plugin.send_card(
        "peer",
        CardDoc(
            title="信息流", markdown="正文",
            rows=(CardListRow("[1] 信号", "8.1 分", button=CardButton("详情", action={"action": "signal_detail", "cluster_id": "a" * 32})),),
        ),
    )
    assert sent[0]["body"]["msgtype"] == "template_card"  # 只有行内按钮时也走交互卡，不退成纯文本
    assert [b["text"] for b in sent[0]["body"]["template_card"]["button_list"]] == ["[1] 详情"]


# ---------------------------------------------------------------------------
# IM 附件下载：对端文件大小不可信，必须流式限长（原先整包读入内存后才检查）
# ---------------------------------------------------------------------------

class _DownloadStub(BaseChannelPlugin):
    def __init__(self, handler: Any) -> None:
        self._lock = threading.Lock()
        self._http = httpx.Client(transport=httpx.MockTransport(handler))

    def _http_client(self) -> httpx.Client:
        return self._http


class _Stream(httpx.SyncByteStream):
    def __init__(self, chunks: Any) -> None:
        self.chunks = chunks

    def __iter__(self):
        return iter(self.chunks)


def _download(handler: Any) -> bytes:
    stub = _DownloadStub(handler)
    stub.manifest = SimpleNamespace(name="取证通道")  # type: ignore[assignment]
    try:
        return stub._http_get_bytes("https://files.example.com/paper.pdf")
    finally:
        stub._close_http()


def test_http_get_bytes_rejects_oversized_before_reading() -> None:
    consumed: list[int] = []

    def declared(request: httpx.Request) -> httpx.Response:
        def body():
            consumed.append(1)
            yield b"\0" * 1024

        return httpx.Response(200, headers={"content-length": str(max_source_bytes() + 1)}, stream=_Stream(body()))

    with pytest.raises(WorkspaceError) as exc:
        _download(declared)
    assert exc.value.status == 413 and "系统设置" in str(exc.value)
    assert consumed == []  # Content-Length 已声明超限：一个字节都不读


def test_http_get_bytes_caps_undeclared_stream_and_passes_normal_files() -> None:
    mib = 1024 * 1024

    def undeclared(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=_Stream(b"\0" * mib for _ in range(max_source_bytes() // mib + 1)))

    with pytest.raises(WorkspaceError) as exc:
        _download(undeclared)
    assert exc.value.status == 413  # 不声明长度（chunked）：靠逐块累计拦住

    assert len(_download(lambda request: httpx.Response(200, stream=_Stream([b"\0" * mib] * 3)))) == 3 * mib


def test_https_get_oversize_wording_follows_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    """通用抓取不谎称「系统设置」（上限可能由调用方写死）；传 too_large 的文件下载方才带系统设置上限。"""
    from mica.knowledge import sources as sources_mod
    from mica.knowledge.workspace import source_too_large

    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, stream=_Stream([]), headers={"content-length": str(999 * 1024 * 1024)})
    )
    real_client = httpx.Client

    def _fake_client(*args: Any, **kwargs: Any) -> Any:
        kwargs.pop("proxy", None)
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(sources_mod, "_verify_direct_dns", lambda host: None)
    monkeypatch.setattr(sources_mod.httpx, "Client", _fake_client)
    with pytest.raises(WorkspaceError) as exc:
        sources_mod._https_get("https://files.example.com/a.pdf", "application/pdf", max_bytes=1024)
    assert exc.value.status == 422 and "安全上限" in str(exc.value) and "系统设置" not in str(exc.value)
    with pytest.raises(WorkspaceError) as exc:
        sources_mod._https_get("https://files.example.com/a.pdf", "application/pdf", max_bytes=1024, too_large=source_too_large)
    assert exc.value.status == 413 and "系统设置" in str(exc.value)
