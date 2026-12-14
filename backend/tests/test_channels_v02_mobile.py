"""Mica 手机连接 v0.2（P0/P1）全量测试：
- URL 提取/规范化/SSRF 防护/微信反爬签名
- 飞书多模态（text/post/interactive）提取与降级
- 三轨入库（公开网页、公开 PDF、受限/失败降级）与多链接混发
- 0-Token 纯文本直收与撤销权限边界（不可误删普通 RSS 候选）
- 统一内置大模型开关（enable_builtin_llm × 模型池）完整矩阵
- 伴读报告单路径（已有外部伴读 / 已缓存内置报告 0-Token 直出 vs 按需生成）
- 0-Token 远程运维（体检、重启电脑二次确认与取消）
- 公开 PDF 双向传输、30MB 上限、P01 隐私红线与无 send_file 通道拦截
- Starlette ASGI 实测桌面「待办」接口（open/retry/to-note/dismiss + 404/422）
- 飞书/微信全量卡片与纯文本渲染矩阵（含睡眠反思一行摘要）
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from mica.api.inbox import inbox_routes
from mica.channels.hub import ChannelHub
from mica.channels.ingest import (
    MOBILE_SUBMIT_SOURCE_ID,
    extract_urls,
    ingest_mobile_url,
    is_restricted_url,
    normalize_url,
)
from mica.channels.plugins.feishu import renderer as feishu_renderer
from mica.channels.plugins.feishu.plugin import FEISHU_MANIFEST, FeishuPlugin, _extract_feishu_content
from mica.channels.plugins.weixin import renderer as weixin_renderer
from mica.channels.plugins.weixin.plugin import WEIXIN_MANIFEST
from mica.channels.protocol import (
    ActionResult,
    BriefingHeaderView,
    ClipReceiptView,
    HelpView,
    InboundAction,
    InboundMessage,
    SignalCardView,
)
from mica.knowledge import web_capture
from mica.knowledge.discovery_papers import DownloadedPaper
from mica.knowledge.inbox import InboxService
from mica.knowledge.reading_reports import ReadingReports
from mica.knowledge.reading_sources import ReadingSources
from mica.knowledge.settings import SettingsStore
from mica.knowledge.sources import SourceStore
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _now

PEER = "ou_test_v02_peer"


class _StubPlugin:
    manifest = FEISHU_MANIFEST

    def __init__(self) -> None:
        self.sent: list[tuple[str, Any, Any]] = []
        self.files: list[tuple[str, bytes]] = []

    def bind(self, runtime: Any) -> None: ...
    def validate_config(self, config: dict, secrets: dict) -> None: ...
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def status(self) -> dict[str, Any]:
        return {"configured": True, "running": True, "connected": True}

    def _rec(self, kind: str, view: Any, rendered: Any) -> str:
        self.sent.append((kind, view, rendered))
        return f"om_stub_{len(self.sent)}"

    def send_text(self, peer_id: str, text: str, *, reply_to: str = "") -> str:
        return self._rec("text", text, text)

    def render_and_send_briefing(self, peer_id: str, view: Any, *, reply_to: str = "") -> str:
        return self._rec("briefing", view, feishu_renderer.render_briefing_header(view))

    def render_and_send_signal(self, peer_id: str, view: Any, *, reply_to: str = "") -> str:
        return self._rec("signal", view, feishu_renderer.render_signal(view))

    def render_and_send_nav(self, peer_id: str, view: Any, *, reply_to: str = "") -> str:
        return self._rec("nav", view, feishu_renderer.render_feed_nav(view))

    def render_and_send_report(self, peer_id: str, view: Any, *, reply_to: str = "") -> str:
        return self._rec("report", view, feishu_renderer.render_reading_report(view))

    def render_and_send_inbox(self, peer_id: str, view: Any, *, reply_to: str = "") -> str:
        return self._rec("inbox", view, feishu_renderer.render_inbox(view))

    def render_and_send_help(self, peer_id: str, view: Any, *, reply_to: str = "") -> str:
        return self._rec("help", view, feishu_renderer.render_help(view))

    def render_and_send_clip_receipt(self, peer_id: str, view: Any, *, reply_to: str = "") -> str:
        return self._rec("clip", view, feishu_renderer.render_clip_receipt(view))

    def send_file(self, peer_id: str, filename: str, data: bytes, *, reply_to: str = "") -> str:
        self.files.append((filename, data))
        return self._rec("file", filename, len(data))


class _WeixinStubPlugin:
    """无 send_file、无交互卡片能力的通道桩（模拟个人微信）。"""

    manifest = WEIXIN_MANIFEST

    def __init__(self) -> None:
        self.sent: list[tuple[str, Any]] = []

    def bind(self, runtime: Any) -> None: ...
    def validate_config(self, config: dict, secrets: dict) -> None: ...
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def status(self) -> dict[str, Any]:
        return {"configured": True, "running": True, "connected": True}

    def send_text(self, peer_id: str, text: str, *, reply_to: str = "") -> str:
        self.sent.append(("text", text))
        return f"wx_{len(self.sent)}"


def _buttons(node: Any) -> list[dict[str, Any]]:
    if isinstance(node, dict):
        out = [node] if node.get("tag") == "button" else []
        for v in node.values():
            out.extend(_buttons(v))
        return out
    if isinstance(node, list):
        out = []
        for v in node:
            out.extend(_buttons(v))
        return out
    return []


def _selects(node: Any) -> list[dict[str, Any]]:
    if isinstance(node, dict):
        out = [node] if node.get("tag") == "select_static" else []
        for v in node.values():
            out.extend(_selects(v))
        return out
    if isinstance(node, list):
        out = []
        for v in node:
            out.extend(_selects(v))
        return out
    return []


class MobileV02Tests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.workspace = WorkspaceStore(root)
        self.workspace.open()
        self.settings = SettingsStore(self.workspace)
        self.settings.open()
        self.sources = SourceStore(self.workspace)
        self.sources.open()
        self.inbox = InboxService(self.workspace)
        self.inbox.open()
        self.reading_sources = ReadingSources(self.workspace)
        self.reading_sources.open()
        self.reading_reports = ReadingReports(self.workspace, self.settings)
        self.reading_reports.open()
        self.usage = SimpleNamespace(record_reading_completed=lambda *a, **kw: None, record_reader_followup=lambda *a, **kw: None)
        self.chat_calls: list[dict[str, Any]] = []
        self.reader_calls: list[dict[str, Any]] = []

        def _chat_send(*a: Any, **kw: Any) -> dict[str, Any]:
            self.chat_calls.append({"args": a, "kwargs": kw})
            return {"assistant_message": {"content": "chat-ok"}, "citations": []}

        def _reader_ask(*a: Any, **kw: Any) -> dict[str, Any]:
            self.reader_calls.append({"args": a, "kwargs": kw})
            return {"assistant_message": {"content": "reader-ok"}}

        self.chat = SimpleNamespace(send_message=_chat_send)
        self.reader = SimpleNamespace(ask=_reader_ask)
        self.profiles = SimpleNamespace(current=lambda: {})
        self.briefing = SimpleNamespace(
            _hydrate_clusters=lambda db, rows: [],
            today_briefing=lambda **kw: {},
            radar_clusters=lambda **kw: {"clusters": []},
        )
        self.app = SimpleNamespace(
            workspace=self.workspace,
            settings=self.settings,
            sources=self.sources,
            inbox=self.inbox,
            reading_sources=self.reading_sources,
            reading_reports=self.reading_reports,
            usage=self.usage,
            chat=self.chat,
            reader=self.reader,
            profiles=self.profiles,
            briefing=self.briefing,
        )
        self.hub = ChannelHub(self.app)
        self.hub.open()
        self.app.channel_hub = self.hub
        self.plugin = _StubPlugin()
        self.hub._plugins = {"feishu": self.plugin}
        self.hub.store.save_config_raw(
            "feishu",
            {"enabled": True, "enable_builtin_llm": False, "allowed_peers": [PEER], "dm_only": True},
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _seed_candidate(self, url: str, title: str = "Test Paper", source_id: str | None = None) -> str:
        if source_id is None:
            src = self.sources.add(title="TestFeed", domain="AI算力", url=f"https://example.org/rss-{_id()[:6]}.xml", adapter="rss")
            source_id = src["id"]
        cand_id = _id()
        now = _now()
        with self.workspace.connection(write=True) as db:
            db.execute(
                """INSERT INTO feed_candidates
                   (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (cand_id, source_id, title, url, now, now, "Sample excerpt body text for testing.", "feed"),
            )
        return cand_id

    def _enable_llm_with_model(self, *, protocol: str = "openai", api_key_configured: bool = True) -> dict[str, Any]:
        self.hub.store.save_config_raw(
            "feishu",
            {"enabled": True, "enable_builtin_llm": True, "allowed_peers": [PEER], "dm_only": True},
        )
        self.settings.get_model_pool = lambda: {
            "models": [{"uid": "m1", "protocol": protocol, "model_id": "gpt-4o", "api_key_configured": api_key_configured}],
            "active_model_uid": "m1",
        }
        return self.hub.store.get_public_config(FEISHU_MANIFEST)

    def _make_api_client(self) -> TestClient:
        async def _ws_err(request: Any, exc: WorkspaceError) -> JSONResponse:
            return JSONResponse({"error": str(exc)}, status_code=getattr(exc, 'status', 400))

        app = Starlette(routes=inbox_routes(), exception_handlers={WorkspaceError: _ws_err})
        for k, v in vars(self.app).items():
            setattr(app.state, k, v)
        return TestClient(app)

    # ------------------------------------------------------------------
    # 1. URL 提取、规范化、SSRF 防护与微信反爬签名
    # ------------------------------------------------------------------
    def test_url_extraction_and_normalization(self) -> None:
        urls, note = extract_urls("看看这篇 https://mp.weixin.qq.com/s/abc123?chksm=xyz&utm_source=wx&scene=126#rd，非常关键！")
        self.assertEqual(urls, ["https://mp.weixin.qq.com/s/abc123?chksm=xyz&utm_source=wx&scene=126#rd"])
        self.assertEqual(note, "看看这篇 ，非常关键！")
        self.assertEqual(normalize_url(urls[0]), "https://mp.weixin.qq.com/s/abc123")
        self.assertTrue(is_restricted_url("https://mp.weixin.qq.com/s/abc123"))
        self.assertFalse(is_restricted_url("https://arxiv.org/abs/2501.00001"))

    def test_url_extraction_dedups_and_strips_trailing_punct(self) -> None:
        text = "两篇：(https://arxiv.org/abs/2501.00001). 以及 https://arxiv.org/abs/2501.00001 和 https://example.org/a。"
        urls, _ = extract_urls(text)
        self.assertEqual(urls, ["https://arxiv.org/abs/2501.00001", "https://example.org/a"])

    def test_ssrf_loopback_and_private_ip_rejected(self) -> None:
        for bad in ("http://127.0.0.1:8961/api/settings", "http://192.168.1.1/admin", "http://localhost:8000/x"):
            res = ingest_mobile_url(self.app, self.hub.store, raw_url=bad, channel_id="feishu")
            self.assertEqual(res["track"], "rejected", f"内网地址应被拒绝: {bad}")
            self.assertTrue(bool(res.get("error")))
        items = [x for x in self.inbox.list_items(show_all=True)["items"] if x["category"] == "mobile_clip"]
        self.assertEqual(items, [], "被拒内网地址不应落库到待整理收件箱")

    def test_wechat_challenge_regex_hardened(self) -> None:
        self.assertIsNotNone(web_capture._CHALLENGE.search("当前环境异常，完成验证后即可继续访问"))
        self.assertIsNotNone(web_capture._CHALLENGE.search("wappoc_appmsgcaptcha"))
        self.assertIn("环境异常", web_capture._DENIED_DOM)
        self.assertIn("去验证", web_capture._DENIED_DOM)

    # ------------------------------------------------------------------
    # 2. 飞书多模态内容提取（text / post / interactive / 坏 JSON）
    # ------------------------------------------------------------------
    def test_feishu_multimodal_extract(self) -> None:
        post_raw = json.dumps(
            {
                "title": "好文章分享",
                "content": [
                    [{"tag": "text", "text": "推荐看"}, {"tag": "a", "text": "这篇论文", "href": "https://arxiv.org/abs/2501.12345"}]
                ],
            },
            ensure_ascii=False,
        )
        text, urls, title = _extract_feishu_content("post", post_raw)
        self.assertEqual(title, "好文章分享")
        self.assertEqual(urls, ["https://arxiv.org/abs/2501.12345"])
        self.assertIn("推荐看", text)

        card_raw = json.dumps({"title": "卡片标题", "elements": [{"default_url": "https://mp.weixin.qq.com/s/test99"}]}, ensure_ascii=False)
        _, c_urls, c_title = _extract_feishu_content("interactive", card_raw)
        self.assertEqual(c_title, "卡片标题")
        self.assertEqual(c_urls, ["https://mp.weixin.qq.com/s/test99"])

        # 非法 JSON 不崩溃
        t_bad, u_bad, title_bad = _extract_feishu_content("post", "{not-json")
        self.assertEqual((t_bad, u_bad, title_bad), ("", [], ""))

    # ------------------------------------------------------------------
    # 3. 三轨 URL 入库（公开网页、PDF、受限/失败降级、多 URL 混发）
    # ------------------------------------------------------------------
    def test_wechat_link_0s_circuit_break_and_dedup_into_inbox(self) -> None:
        r1 = ingest_mobile_url(
            self.app, self.hub.store,
            raw_url="https://mp.weixin.qq.com/s/OQK9RsOjfdM1pgSe75ubdw?utm_source=share&chksm=1",
            note="448G 光互连分析",
            channel_id="feishu",
        )
        self.assertEqual(r1["track"], "inbox")
        self.assertEqual(r1["fail_reason"], "wechat_mp_restricted")

        # 同一篇公众号文章从微信再发一次，规范化去重并合并附言
        r2 = ingest_mobile_url(
            self.app, self.hub.store,
            raw_url="https://mp.weixin.qq.com/s/OQK9RsOjfdM1pgSe75ubdw?scene=1",
            note="周末细读",
            channel_id="weixin",
        )
        self.assertEqual(r2["clip_id"], r1["clip_id"])
        clips = [x for x in self.inbox.list_items(show_all=True)["items"] if x["category"] == "mobile_clip"]
        self.assertEqual(len(clips), 1)
        self.assertIn("448G 光互连分析", clips[0]["note"])
        self.assertIn("周末细读", clips[0]["note"])
        self.assertFalse(clips[0]["is_private"])
        self.assertEqual(clips[0]["mobile_status"], "pending")

    def test_open_web_url_ingests_into_virtual_source(self) -> None:
        url = "https://example.org/blog/mla"
        real_page = web_capture.Page(
            text="Detailed engineering breakdown of MLA attention caching. " * 8,
            html="<html><head><title>DeepSeek MLA Note</title></head><body><article>MLA</article></body></html>",
            url=url, opened_url=url, resolved_url=url,
        )
        with patch("mica.channels.ingest.public_url", side_effect=lambda u: u), patch(
            "mica.channels.ingest.web_capture.capture", return_value=real_page
        ):
            res = ingest_mobile_url(
                self.app, self.hub.store,
                raw_url="https://example.org/blog/mla?utm_medium=x",
                note="值得入库",
                channel_id="feishu",
            )
        self.assertEqual((res["track"], res["status"], res["title"]), ("inbox", "captured", "DeepSeek MLA Note"))
        item = self.hub.store.get_mobile_inbox_item(res["clip_id"])
        self.assertIsNotNone(item)
        self.assertTrue(item["original_hash"])
        self.assertEqual(item["note"], "值得入库")
        self.assertIn("Detailed engineering breakdown", item["content"])

    def test_open_web_short_body_and_captcha_fallback_to_track_c(self) -> None:
        short_page = SimpleNamespace(title="Stub", text="too short")
        with patch("mica.channels.ingest.public_url", side_effect=lambda u: u), patch(
            "mica.channels.ingest.web_capture.capture", return_value=short_page
        ):
            r_short = ingest_mobile_url(self.app, self.hub.store, raw_url="https://example.org/short", channel_id="feishu")
        self.assertEqual(r_short["track"], "inbox")
        self.assertEqual(r_short["fail_reason"], "capture_failed")

        with patch("mica.channels.ingest.public_url", side_effect=lambda u: u), patch(
            "mica.channels.ingest.web_capture.capture", side_effect=RuntimeError("页面触发人机验证 captcha")
        ):
            r_cap = ingest_mobile_url(self.app, self.hub.store, raw_url="https://example.org/blocked", channel_id="feishu")
        self.assertEqual(r_cap["track"], "inbox")
        self.assertEqual(r_cap["fail_reason"], "captcha_required")

    def test_pdf_track_b_success_and_download_failure_fallback(self) -> None:
        seen_urls: list[str] = []

        def _fake_pdf_get(url: str, *a: Any, **kw: Any) -> tuple[bytes, str]:
            seen_urls.append(url)
            return b"%PDF-1.4\n%test\n%%EOF", url

        with patch("mica.channels.ingest.public_url", side_effect=lambda u: u), patch(
            "mica.channels.ingest._https_get", side_effect=_fake_pdf_get
        ):
            ok = ingest_mobile_url(
                self.app, self.hub.store,
                raw_url="https://arxiv.org/abs/2501.00001",
                title_hint="Optical Interconnect Scaling",
                channel_id="feishu",
            )
        self.assertEqual(seen_urls, ["https://arxiv.org/pdf/2501.00001.pdf"])
        self.assertEqual((ok["track"], ok["status"]), ("inbox", "captured"))
        self.assertTrue(ok["has_pdf"])
        self.assertTrue(self.hub.store.get_mobile_inbox_item(ok["clip_id"])["original_hash"])

        with patch("mica.channels.ingest.public_url", side_effect=lambda u: u), patch(
            "mica.channels.ingest._https_get", side_effect=RuntimeError("403 forbidden")
        ):
            fail = ingest_mobile_url(
                self.app, self.hub.store,
                raw_url="https://arxiv.org/abs/2501.99999",
                channel_id="feishu",
            )
        self.assertEqual((fail["track"], fail["status"], fail["fail_reason"]), ("inbox", "pending", "access_denied"))

    def test_multi_url_message_routes_all_three_tracks(self) -> None:
        cfg = self.hub.store.get_public_config(FEISHU_MANIFEST)
        open_url = "https://example.org/blog/open"
        real_page = web_capture.Page(
            text="Long enough technical article content. " * 10,
            html="<html><head><title>Open Blog</title></head><body>body</body></html>",
            url=open_url, opened_url=open_url, resolved_url=open_url,
        )
        msg = InboundMessage(
            channel_id="feishu", event_id="e-multi", peer_id=PEER, chat_type="dm", message_id="om_multi",
            text="三篇：https://arxiv.org/abs/2501.11111 https://mp.weixin.qq.com/s/wx123 https://example.org/blog/open",
        )
        with patch("mica.channels.ingest.public_url", side_effect=lambda u: u), patch(
            "mica.channels.ingest.web_capture.capture", return_value=real_page
        ), patch("mica.channels.ingest._https_get", return_value=(b"%PDF-1.4\n%%EOF", "https://arxiv.org/pdf/2501.11111.pdf")):
            self.hub.engine._dispatch_message(self.plugin, msg, cfg)

        clips = [x for x in self.inbox.list_items(show_all=True)["items"] if x["category"] == "mobile_clip"]
        self.assertEqual(len(clips), 3)
        by_url = {c["url"]: c["mobile_status"] for c in clips}
        self.assertEqual(by_url["https://arxiv.org/pdf/2501.11111.pdf"], "captured")
        self.assertEqual(by_url["https://mp.weixin.qq.com/s/wx123"], "pending")
        self.assertEqual(by_url[open_url], "captured")

    # ------------------------------------------------------------------
    # 4. 纯文本 0-Token 直收与撤销边界保护
    # ------------------------------------------------------------------
    def test_plain_text_0token_capture_when_llm_disabled_and_undo_guard(self) -> None:
        cfg = {**self.hub.store.get_public_config(FEISHU_MANIFEST), "enable_builtin_llm": False}
        msg = InboundMessage(
            channel_id="feishu", event_id="e-plain", peer_id=PEER, chat_type="dm",
            message_id="om_plain", text="群里提到 448G SerDes 封装损耗在 40dB 附近是个硬墙",
        )
        self.hub.engine._dispatch_message(self.plugin, msg, cfg)
        self.assertEqual([k for k, _, _ in self.plugin.sent], ["text"])
        self.assertIn("网页链接", self.plugin.sent[0][1])
        self.assertEqual(self.chat_calls, [], "开关关闭时绝不应调用对话 LLM")
        # 纯文本对话绝不污染收件箱（收件箱仅展示明确网页链接）
        self.assertEqual([x for x in self.inbox.list_items(show_all=True)["items"] if x["category"] == "mobile_clip"], [])

        # 安全边界：undo_clip 绝不能删除普通 RSS 订阅源里的 feed_candidates
        rss_cand_id = self._seed_candidate("https://example.org/rss-item", title="Normal RSS")
        self.hub.engine.handle_action(
            InboundAction(channel_id="feishu", peer_id=PEER, action="undo_clip", payload={"candidate_id": rss_cand_id})
        )
        with self.workspace.connection() as db:
            still_there = db.execute("SELECT id FROM feed_candidates WHERE id=?", (rss_cand_id,)).fetchone()
        self.assertIsNotNone(still_there, "undo_clip 不得误删非 im:mobile_submit 来源的候选")

    # ------------------------------------------------------------------
    # 5. 统一内置大模型开关矩阵 + 伴读报告单路径
    # ------------------------------------------------------------------
    def test_enable_builtin_llm_gate_matrix(self) -> None:
        # Case A0: 默认配置（无需用户开关）+ 有模型 -> True
        self.settings.get_model_pool = lambda: {"models": [{"protocol": "openai", "api_key_configured": True}]}
        cfg_default = self.hub.store.get_public_config(FEISHU_MANIFEST)
        self.assertTrue(self.hub.engine._llm_enabled(cfg_default))
        # Case A: 显式 False + 有模型 -> False
        self.assertFalse(self.hub.engine._llm_enabled({**cfg_default, "enable_builtin_llm": False}))

        # Case B: 开关 True + 模型池无可用模型 -> 仍为 False
        self.hub.store.save_config_raw("feishu", {"enabled": True, "enable_builtin_llm": True, "allowed_peers": [PEER]})
        self.settings.get_model_pool = lambda: {"models": [{"protocol": "openai", "api_key_configured": False}]}
        cfg_on = self.hub.store.get_public_config(FEISHU_MANIFEST)
        self.assertFalse(self.hub.engine._llm_enabled(cfg_on))

        # Case C: 开关 True + 本地 Ollama（SettingsStore 对 ollama 置 api_key_configured=True）-> True
        self.settings.get_model_pool = lambda: {"models": [{"protocol": "ollama", "api_key_configured": True}]}
        self.assertTrue(self.hub.engine._llm_enabled(cfg_on))

        # Case D: 开关 True + 已配 API Key -> True
        self.settings.get_model_pool = lambda: {"models": [{"protocol": "deepseek", "api_key_configured": True}]}
        self.assertTrue(self.hub.engine._llm_enabled(cfg_on))

    def test_reading_report_0token_priority_external_and_cached_vs_generate(self) -> None:
        cand_id = self._seed_candidate("https://example.org/post/1", title="Optics Post")
        gen_called = {"n": 0}
        prep_called = {"n": 0}
        orig_prepare = self.reading_sources.prepare

        def _spy_prepare(*a: Any, **kw: Any) -> Any:
            prep_called["n"] += 1
            return orig_prepare(*a, **kw)

        def _fake_generate(*a: Any, **kw: Any) -> dict[str, Any]:
            gen_called["n"] += 1
            return {"status": "ready", "markdown": "# Built-in LLM Report"}

        self.reading_sources.prepare = _spy_prepare
        self.reading_reports.generate = _fake_generate

        # 1. 无报告 + 开关关 -> 0-Token、0-网络拦截
        self.hub.engine._run_reading_job(self.plugin, PEER, "", cand_id)
        self.assertEqual(gen_called["n"], 0)
        self.assertEqual(prep_called["n"], 0)
        self.assertIn("未开启手机端内置大模型能力", self.plugin.sent[-1][1])

        # 2. 电脑端贴回外部伴读报告 + 开关关 -> 0-Token、0-网络直出
        ext_rev = self.reading_sources.external_report("candidate", cand_id)["external_revision"]
        self.reading_sources.save_external_report("candidate", cand_id, revision=ext_rev, markdown="# Chrome Gemini 伴读报告\n\n实测结论。")
        self.plugin.sent.clear()
        self.hub.engine._run_reading_job(self.plugin, PEER, "", cand_id)
        self.assertEqual(gen_called["n"], 0)
        self.assertEqual(prep_called["n"], 0, "已有外部伴读报告时不应发起网页抓取")
        self.assertEqual([k for k, _, _ in self.plugin.sent], ["report"])
        self.assertIn("Chrome Gemini 伴读报告", self.plugin.sent[0][1].markdown)

        # 3. 已有内置缓存报告（reading_reports.status='ready'）+ 开关关 -> 0-Token 直出，不调 generate
        cand_cached = self._seed_candidate("https://example.org/post/cached", title="Cached Post")
        fake_cached_src = SimpleNamespace(
            id="rs_cached", target_type="candidate", target_id=cand_cached, title="Cached Post",
            url="https://example.org/post/cached", visibility="public_source", material_revision="r1",
            source_revision_id="rev_cached",
        )
        self.plugin.sent.clear()
        with patch.object(self.hub.engine, "_has_existing_reading_report", return_value=True), patch.object(
            self.reading_sources, "prepare", return_value=fake_cached_src
        ), patch.object(
            self.reading_reports, "get", return_value={"status": "ready", "markdown": "# 电脑端已生成的内置伴读报告"}
        ):
            self.hub.engine._run_reading_job(self.plugin, PEER, "", cand_cached)
        self.assertEqual(gen_called["n"], 0)
        self.assertEqual([k for k, _, _ in self.plugin.sent], ["report"])
        self.assertIn("电脑端已生成的内置伴读报告", self.plugin.sent[0][1].markdown)

        # 4. 无外部/缓存报告 + 开关开（含模型） -> 复用 reading_reports.generate()
        cand2 = self._seed_candidate("https://example.org/post/2", title="Second Post")
        self._enable_llm_with_model()
        self.plugin.sent.clear()
        fake_src2 = SimpleNamespace(
            id="rs_2", target_type="candidate", target_id=cand2, title="Second Post",
            url="https://example.org/post/2", visibility="public_source", material_revision="r1",
            source_revision_id="rev_2",
        )
        with patch.object(self.reading_sources, "prepare", return_value=fake_src2), patch.object(
            self.reading_reports, "get", return_value={"status": "idle", "markdown": ""}
        ):
            self.hub.engine._run_reading_job(self.plugin, PEER, "", cand2)
        self.assertEqual(gen_called["n"], 1)
        self.assertEqual([k for k, _, _ in self.plugin.sent], ["report"])
        self.assertIn("Built-in LLM Report", self.plugin.sent[0][1].markdown)

    def test_quote_followup_and_parse_llm_gated_by_switch(self) -> None:
        cand_id = self._seed_candidate("https://example.org/post/q", title="Quote Article")
        self.hub.store.save_message_context(
            "feishu", message_id="om_rep_1", root_id="om_rep_1", peer_id=PEER,
            target_type="candidate", target_id=cand_id, visibility="public_source", title="Quote Article",
        )
        cfg_off = self.hub.store.get_public_config(FEISHU_MANIFEST)
        q_msg = InboundMessage(
            channel_id="feishu", event_id="e-q1", peer_id=PEER, chat_type="dm",
            message_id="om_q1", reply_to_id="om_rep_1", text="这篇文章的关键瓶颈是什么？",
        )
        with patch.object(self.hub.engine.control, "parse_llm") as mock_parse_llm:
            self.hub.engine._dispatch_message(self.plugin, q_msg, cfg_off)
            mock_parse_llm.assert_not_called()
        self.assertEqual(self.reader_calls, [])
        self.assertIn("未开启手机端内置大模型能力", self.plugin.sent[-1][1])

        # 开启开关并配置模型 -> 引用追问直达 reader.ask
        cfg_on = self._enable_llm_with_model()
        self.plugin.sent.clear()
        q_msg2 = InboundMessage(
            channel_id="feishu", event_id="e-q2", peer_id=PEER, chat_type="dm",
            message_id="om_q2", reply_to_id="om_rep_1", text="这篇文章的关键瓶颈是什么？",
        )
        self.hub.engine._dispatch_message(self.plugin, q_msg2, cfg_on)
        self.assertEqual(len(self.reader_calls), 1)
        self.assertIn("reader-ok", self.plugin.sent[-1][1])

    # ------------------------------------------------------------------
    # 6. 0-Token 远程运维（体检、重启电脑二次确认与取消）
    # ------------------------------------------------------------------
    def test_zero_token_remote_ops_work_when_llm_disabled(self) -> None:
        cfg_off = self.hub.store.get_public_config(FEISHU_MANIFEST)
        self.assertFalse(self.hub.engine._llm_enabled(cfg_off))

        with patch.object(self.hub.engine.control, "parse_llm") as mock_llm:
            m_health = InboundMessage(channel_id="feishu", event_id="e-h", peer_id=PEER, chat_type="dm", message_id="om_h", text="体检")
            self.hub.engine._dispatch_message(self.plugin, m_health, cfg_off)
            mock_llm.assert_not_called()
        self.assertEqual(self.plugin.sent[-1][0], "text")
        self.assertTrue(len(self.plugin.sent[-1][1]) > 10)

        # 开启远程运维策略后，重启电脑 -> 生成 4 位确认码，发送「取消」可撤销
        from mica.channels.ops import update_ops_policy
        update_ops_policy(self.workspace, {"enabled": True, "allow_reboot": True})
        self.plugin.sent.clear()
        m_reboot = InboundMessage(channel_id="feishu", event_id="e-r", peer_id=PEER, chat_type="dm", message_id="om_r", text="重启电脑")
        self.hub.engine._dispatch_message(self.plugin, m_reboot, cfg_off)
        self.assertIn("确认", self.plugin.sent[-1][1])

        m_cancel = InboundMessage(channel_id="feishu", event_id="e-c", peer_id=PEER, chat_type="dm", message_id="om_c", text="取消")
        self.hub.engine._dispatch_message(self.plugin, m_cancel, cfg_off)
        self.assertIn("已取消", self.plugin.sent[-1][1])

    # ------------------------------------------------------------------
    # 7. 公开 PDF 双向传输、30MB 上限、P01 红线与通道能力拦截
    # ------------------------------------------------------------------
    def test_pdf_push_guards_p01_size_and_channel_capability(self) -> None:
        cand_pdf = self._seed_candidate("https://arxiv.org/abs/2501.00001", title="ArXiv Paper")

        # 1. 不存在 / 非公开候选 -> P01 拒绝，绝不调用 send_file
        self.hub.engine._run_send_pdf_job(self.plugin, PEER, "", "private_note_id_999")
        self.assertEqual(self.plugin.files, [])
        self.assertIn("P01", self.plugin.sent[-1][1])

        # 2. > 30MB -> 拦截提示
        big_paper = DownloadedPaper(cand_pdf, "h1", None, "arxiv-2501.00001.pdf", "ArXiv Paper", "AI算力", "https://arxiv.org/abs/2501.00001", b"%PDF-" + b"0" * (31 * 1024 * 1024))
        with patch("mica.channels.engine.DiscoveryPapers.download", return_value={"downloaded": True}), patch(
            "mica.channels.engine.DiscoveryPapers.read_download", return_value=big_paper
        ):
            self.hub.engine._run_send_pdf_job(self.plugin, PEER, "", cand_pdf)
        self.assertEqual(self.plugin.files, [])
        self.assertIn("30 MB", self.plugin.sent[-1][1])

        # 3. 合法公开 PDF <= 30MB -> 调用 send_file
        ok_paper = DownloadedPaper(cand_pdf, "h2", None, "arxiv-2501.00001.pdf", "ArXiv Paper", "AI算力", "https://arxiv.org/abs/2501.00001", b"%PDF-1.4\n%%EOF")
        with patch("mica.channels.engine.DiscoveryPapers.download", return_value={"downloaded": True}), patch(
            "mica.channels.engine.DiscoveryPapers.read_download", return_value=ok_paper
        ):
            self.hub.engine._run_send_pdf_job(self.plugin, PEER, "", cand_pdf)
        self.assertEqual(len(self.plugin.files), 1)
        self.assertEqual(self.plugin.files[0][0], "arxiv-2501.00001.pdf")

        # 4. 不支持 send_file 的通道（微信） -> 礼貌拦截
        wx = _WeixinStubPlugin()
        self.hub.engine._run_send_pdf_job(wx, "wx_peer", "", cand_pdf)
        self.assertIn("不支持文件直传", wx.sent[-1][1])

    # ------------------------------------------------------------------
    # 8. Starlette ASGI 实测桌面「待办」接口（open / retry / to-note / dismiss）
    # ------------------------------------------------------------------
    def test_inbox_mobile_api_endpoints_e2e(self) -> None:
        link_res = ingest_mobile_url(
            self.app, self.hub.store,
            raw_url="https://mp.weixin.qq.com/s/api_test_1",
            note="架构演进笔记",
            channel_id="feishu",
        )
        link_id = link_res["clip_id"]
        client = self._make_api_client()

        r_list = client.get("/api/v1/inbox?all=1")
        self.assertEqual(r_list.status_code, 200)
        clips = [x for x in r_list.json()["items"] if x["category"] == "mobile_clip"]
        self.assertEqual(len(clips), 1)
        self.assertEqual(clips[0]["note"], "架构演进笔记")

        # 不存在的 clip_id 返回 404
        self.assertEqual(client.post("/api/v1/inbox/mobile/missing_id/accept", json={}).status_code, 404)
        self.assertEqual(client.post("/api/v1/inbox/mobile/missing_id/dismiss").status_code, 404)

        # POST /accept (is_private=True) -> 仅入本机智库 (local_only)
        r_priv = client.post(f"/api/v1/inbox/mobile/{link_id}/accept", json={"is_private": True})
        self.assertEqual(r_priv.status_code, 200)
        self.assertEqual(r_priv.json()["destination"], "library")
        self.assertEqual(self.hub.store.get_mobile_inbox_item(link_id)["status"], "imported")

        # POST /dismiss: 丢弃后从待办消失
        link2 = ingest_mobile_url(
            self.app, self.hub.store,
            raw_url="https://mp.weixin.qq.com/s/api_test_2",
            channel_id="weixin",
        )["clip_id"]
        r_dis = client.post(f"/api/v1/inbox/mobile/{link2}/dismiss")
        self.assertEqual(r_dis.status_code, 200)
        self.assertEqual(self.hub.store.get_mobile_inbox_item(link2)["status"], "dismissed")
        remaining = [x for x in client.get("/api/v1/inbox?all=1").json()["items"] if x["category"] == "mobile_clip"]
        self.assertEqual(remaining, [])

    def test_feishu_rating_dropdown_callback_maps_to_feedback(self) -> None:
        """飞书 select_static 回调：action.value 带 rate 动作，action.option 是所选档位；__restore__ 即撤销。"""
        plugin = FeishuPlugin()
        calls: list[dict[str, Any]] = []

        def dispatch(**kwargs: Any) -> tuple[ActionResult, None]:
            calls.append(kwargs)
            return ActionResult("success", "ok"), None

        with patch.object(plugin, "_dispatch_card_action", dispatch):
            for option, expected in (("useful", ("feedback", "useful")), ("irrelevant", ("feedback", "irrelevant")),
                                     ("__restore__", ("restore", None))):
                action = SimpleNamespace(value={"action": "rate", "cluster_id": "c1"}, option=option)
                resp = plugin._on_ws_card_action(SimpleNamespace(
                    event=SimpleNamespace(operator=SimpleNamespace(open_id="ou_1"), action=action)))
                self.assertEqual(
                    (calls[-1]["peer_id"], calls[-1]["action"], calls[-1]["payload"].get("verdict")),
                    ("ou_1", *expected),
                )
                self.assertEqual((resp.toast.type, resp.toast.content), ("success", "ok"))

    # ------------------------------------------------------------------
    # 9. 飞书 & 微信全量渲染矩阵 + 睡眠反思一行摘要
    # ------------------------------------------------------------------
    def test_feishu_and_weixin_renderer_matrix_and_sleep_note(self) -> None:
        # 评价下拉 + 操作按钮矩阵
        base_kw = dict(
            cluster_id="cl1", candidate_id="c1", title="T", domain="AI", topic_branch="光互连",
            latest_day="2026-12-09", score=8.5, tier="T0", depth="deep", is_exploration=False,
            evidence_level="E1", source_title="arXiv", source_url="https://arxiv.org/abs/2501.00001",
            member_count=1, core_claim="c", summary="s", metrics="", core_result="",
            why_you="", matched_probes=[], conflict_summary="", user_verdict="", kept=False,
        )
        # 评价走下拉（飞书 select_static），按钮只留操作
        cases = [
            (dict(has_pdf=False, can_read=False, llm_enabled=False), ["入库"]),
            (dict(has_pdf=True, can_read=False, llm_enabled=False), ["入库", "发 PDF"]),
            (dict(has_pdf=True, can_read=True, llm_enabled=True), ["入库", "发 PDF", "精读"]),
            (dict(has_pdf=False, can_read=True, llm_enabled=False), ["入库", "精读"]),
        ]
        for extra, expected in cases:
            card = feishu_renderer.render_signal(SignalCardView(**base_kw, **extra))
            (sel,) = _selects(card)
            self.assertEqual([o["value"] for o in sel["options"]], ["high_value", "useful", "irrelevant"])
            self.assertEqual(sel["behaviors"][0]["value"]["action"], "rate")
            self.assertEqual([b["text"]["content"] for b in _buttons(card)], expected)

        # 已评价的卡片：下拉停在所选档位，并多出「撤销评价」
        (sel,) = _selects(feishu_renderer.render_signal(SignalCardView(**{**base_kw, "user_verdict": "useful"})))
        self.assertEqual((sel["initial_option"], sel["options"][-1]["value"]), ("useful", "__restore__"))

        # ClipReceiptView: pdf 卡片带「把 PDF 发我手机」按钮
        pdf_card = feishu_renderer.render_clip_receipt(ClipReceiptView(kind="pdf", title="Paper", detail="已下载公开 PDF", candidate_id="c1", has_pdf=True))
        self.assertIn("把 PDF 发我手机", [b["text"]["content"] for b in _buttons(pdf_card)])

        # 睡眠反思一行摘要
        with self.workspace.connection(write=True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS sleep_review_runs (
                    day TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT,
                    cursor_at TEXT, cursor_id TEXT, result_json TEXT NOT NULL DEFAULT '{}'
                )"""
            )
            db.execute(
                "INSERT INTO sleep_review_runs VALUES (?,?,?,?,?,?)",
                ("2026-12-09", _now(), _now(), "", "", json.dumps({"reviewed_count": 12, "migrated_count": 3})),
            )
        sleep_note = self.hub.engine._latest_sleep_note()
        self.assertIn("12", sleep_note)
        self.assertIn("3", sleep_note)

        # 飞书 & 微信早报头均正确渲染 sleep_note，帮助页正确反映 llm_enabled
        hdr = BriefingHeaderView(day="2026-12-09", synthesis="今日聚焦", domain_counts={"AI": 5}, scanned_sources=10, noise_filtered_pct=80, distilled_count=5, today_signal_count=5, sleep_note=sleep_note)
        self.assertIn("12", json.dumps(feishu_renderer.render_briefing_header(hdr), ensure_ascii=False))
        self.assertIn("12", weixin_renderer.render_briefing_header(hdr))

        help_off = HelpView(channel_name="飞书", peer_label="ou_1", interactive_cards=True, llm_enabled=False)
        help_on = HelpView(channel_name="飞书", peer_label="ou_1", interactive_cards=True, llm_enabled=True)
        help_off_s = json.dumps(feishu_renderer.render_help(help_off), ensure_ascii=False)
        help_on_s = json.dumps(feishu_renderer.render_help(help_on), ensure_ascii=False)
        self.assertNotIn("直接提问", help_off_s)
        self.assertIn("直接提问", help_on_s)
        self.assertIn("0-Token", weixin_renderer.render_help(HelpView(channel_name="微信", peer_label="wx_1", interactive_cards=False, llm_enabled=False)))


    def test_inbox_two_step_capture_and_direct_evaluate_to_featured_signal(self) -> None:
        import shutil
        from starlette.applications import Starlette
        from starlette.responses import JSONResponse
        from starlette.testclient import TestClient
        from tests.test_v5_1_taste_sleep_loop import _make_env
        from mica.api.inbox import inbox_routes
        from mica.channels.store import ChannelStore
        from mica.knowledge.inbox import InboxService
        from mica.knowledge.workspace import WorkspaceError

        env_dir = tempfile.mkdtemp(prefix="mica_inbox_eval_")
        self.addCleanup(shutil.rmtree, env_dir, True)
        env = _make_env(Path(env_dir))
        store = ChannelStore(env.workspace, env.settings); store.open()
        inbox = InboxService(env.workspace); inbox.open()
        app = Starlette(
            routes=inbox_routes(),
            exception_handlers={WorkspaceError: lambda _r, e: JSONResponse({"detail": str(e)}, status_code=e.status)},
        )
        app.state.workspace, app.state.inbox, app.state.briefing, app.state.reading_sources = env.workspace, inbox, env.briefing, env.reading_sources
        app.state.channel_hub = SimpleNamespace(store=store)

        # 1. 待取回微信链接（无正文无附言）-> 送入发现精选后显示来源占位，伴读抓回原文后自动回填摘要
        wx = store.upsert_mobile_inbox_link(
            url="https://mp.weixin.qq.com/s/DKmrH3I_WCJxUnUle5R9_w",
            raw_url="https://mp.weixin.qq.com/s/DKmrH3I_WCJxUnUle5R9_w",
            title_hint="AI Coding 交付演进", channel_id="weixin", fail_reason="wechat_mp_restricted",
        )
        # 2. 已抓正文公开链接 -> 0-Token 首段摘录直入发现精选并绑定原件快照
        html_hash = env.workspace.write_object(b"<html><body><article>MLA cache</article></body></html>")
        open_clip = store.upsert_mobile_inbox_link(
            url="https://example.org/mla", raw_url="https://example.org/mla",
            title_hint="MLA Engineering", note="看 KV 压缩",
            content="Multi-head Latent Attention reduces KV cache footprint dramatically across long contexts." * 3,
            original_hash=html_hash, media_type="text/html", channel_id="feishu", status="captured",
        )
        # 3. 丢弃条目
        fs = store.upsert_mobile_inbox_link(
            url="https://mp.weixin.qq.com/s/FeishuArt", raw_url="https://mp.weixin.qq.com/s/FeishuArt",
            channel_id="feishu", fail_reason="wechat_mp_restricted",
        )

        with TestClient(app) as client:
            items = {e["target_id"]: e for e in client.get("/api/v1/inbox?all=1").json()["items"] if e["category"] == "mobile_clip"}
            self.assertEqual((items[wx["id"]]["channel_id"], items[wx["id"]]["mobile_status"], items[open_clip["id"]]["mobile_status"]), ("weixin", "pending", "captured"))

            # 送入发现精选（已抓正文）
            acc_open = client.post(f"/api/v1/inbox/mobile/{open_clip['id']}/accept", json={"is_private": False}).json()
            self.assertEqual((acc_open["destination"], acc_open["status"]), ("discovery", "imported"))
            rs_saved = env.reading_sources.captured_candidate(acc_open["candidate_id"])
            self.assertIsNotNone(rs_saved)
            self.assertTrue(rs_saved.coverage == "full_text" and rs_saved.has_original)

            # 送入发现精选（待取回微信链接，无正文无附言 -> 直接标明来自微信投喂）
            acc_wx = client.post(f"/api/v1/inbox/mobile/{wx['id']}/accept", json={"is_private": False}).json()
            self.assertEqual((acc_wx["destination"], acc_wx["status"]), ("discovery", "imported"))
            with env.workspace.connection() as db:
                cl = db.execute("SELECT summary, dismissed FROM signal_clusters WHERE id=?", (acc_wx["cluster_id"],)).fetchone()
            self.assertEqual(cl["dismissed"], 0)
            self.assertEqual(cl["summary"], "来自微信投喂（待打开伴读取回原文）")

            # 伴读页取回原文后，自动回填 signal_clusters.summary
            env.reading_sources.capture(
                env.reading_sources.candidate(acc_wx["candidate_id"]),
                "AI Coding 进入企业研发核心流程，联调测试审批发布必须协同重构以真正提速交付。" * 2,
                force=True,
            )
            with env.workspace.connection() as db:
                cl_after = db.execute("SELECT summary FROM signal_clusters WHERE id=?", (acc_wx["cluster_id"],)).fetchone()
            self.assertIn("AI Coding 进入企业研发核心流程", cl_after["summary"])

            # 丢弃不入库
            dis = client.post(f"/api/v1/inbox/mobile/{fs['id']}/dismiss").json()
            self.assertEqual(dis["status"], "dismissed")
            with env.workspace.connection() as db:
                self.assertIsNone(db.execute("SELECT 1 FROM feed_candidates WHERE url=?", (fs["url"],)).fetchone())

    def test_inbox_wechat_tempkey_links_never_merge_into_one_signal(self) -> None:
        """同公众号两条 tempkey 链接送发现必须各成信号（12-14 事故：URL 占位标题撞 cluster_key 误合并）。"""
        import shutil
        from starlette.applications import Starlette
        from starlette.responses import JSONResponse
        from starlette.testclient import TestClient
        from tests.test_v5_1_taste_sleep_loop import _make_env
        from mica.api.inbox import inbox_routes
        from mica.channels.store import ChannelStore
        from mica.knowledge.inbox import InboxService
        from mica.knowledge.workspace import WorkspaceError

        env_dir = tempfile.mkdtemp(prefix="mica_inbox_tempkey_")
        self.addCleanup(shutil.rmtree, env_dir, True)
        env = _make_env(Path(env_dir))
        store = ChannelStore(env.workspace, env.settings); store.open()
        inbox = InboxService(env.workspace); inbox.open()
        app = Starlette(
            routes=inbox_routes(),
            exception_handlers={WorkspaceError: lambda _r, e: JSONResponse({"detail": str(e)}, status_code=e.status)},
        )
        app.state.workspace, app.state.inbox, app.state.briefing, app.state.reading_sources = env.workspace, inbox, env.briefing, env.reading_sources
        app.state.channel_hub = SimpleNamespace(store=store)

        def _clip(tempkey: str) -> dict:
            return store.upsert_mobile_inbox_link(
                url=f"https://mp.weixin.qq.com/s?__biz=MzU5MDkyNzA4Nw%3D%3D&tempkey={tempkey}&xtrack=1",
                raw_url=f"https://mp.weixin.qq.com/s?__biz=MzU5MDkyNzA4Nw==&tempkey={tempkey}&xtrack=1",
                channel_id="feishu", fail_reason="wechat_mp_restricted",
            )

        clip_a, clip_b = _clip("aaa%3D%3D"), _clip("bbb%3D%3D")
        with TestClient(app) as client:
            acc_a = client.post(f"/api/v1/inbox/mobile/{clip_a['id']}/accept", json={"is_private": False}).json()
            acc_b = client.post(f"/api/v1/inbox/mobile/{clip_b['id']}/accept", json={"is_private": False}).json()
            self.assertEqual((acc_a["status"], acc_b["status"]), ("imported", "imported"))
            self.assertNotEqual(acc_a["cluster_id"], acc_b["cluster_id"])
            with env.workspace.connection() as db:
                for cl_id in (acc_a["cluster_id"], acc_b["cluster_id"]):
                    n = db.execute("SELECT COUNT(*) FROM signal_cluster_members WHERE cluster_id=?", (cl_id,)).fetchone()[0]
                    self.assertEqual(n, 1)

    def test_mobile_submit_source_collected_and_feishu_file_direct_to_vault(self) -> None:
        from mica.channels.ingest import MOBILE_SUBMIT_SOURCE_ID, ensure_mobile_submit_source

        ensure_mobile_submit_source(self.workspace)
        with self.workspace.connection() as db:
            st = db.execute("SELECT status, next_run_at FROM feed_sources WHERE id=?", (MOBILE_SUBMIT_SOURCE_ID,)).fetchone()
        self.assertEqual((st["status"], st["next_run_at"]), ("collected", None))

        # 走真实 handle_message 入口（text=""，仅带 file_key），验证不再被空文本拦截误吞
        self.plugin.download_file = lambda _mid, _fk: b"# Spec\n\n448G SerDes channel budget 40dB."
        with patch.object(self.hub, "submit", side_effect=lambda fn, *a, **kw: fn(*a, **kw)):
            self.hub.engine.handle_message(
                InboundMessage(
                    channel_id="feishu", event_id="e-file", peer_id=PEER, chat_type="dm",
                    message_id="om_f1", msg_type="file", file_key="fk_1", file_name="serdes_spec.md", text="",
                )
            )
        self.assertIn("电脑收件箱", self.plugin.sent[-1][1])
        clips = [x for x in self.inbox.list_items(show_all=True)["items"] if x["category"] == "mobile_clip"]
        self.assertEqual(len(clips), 1)
        self.assertTrue(clips[0]["is_private"])
        self.assertTrue(clips[0]["restricted"])
        self.assertEqual(clips[0]["file_name"], "serdes_spec.md")

        # 收件箱确认「仅入本机智库」-> 写入 workspace (local_only)
        client = self._make_api_client()
        acc = client.post(f"/api/v1/inbox/mobile/{clips[0]['target_id']}/accept", json={})
        self.assertEqual(acc.status_code, 200)
        self.assertEqual(acc.json()["destination"], "library")
        self.assertTrue(any(i["filename"] == "serdes_spec.md" and i["visibility"] == "local_only" for i in self.workspace.list_items(query="", domain="", offset=0)["items"]))

if __name__ == "__main__":
    unittest.main()
