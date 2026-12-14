"""v0.1.8 五项审计问题回归测试：
- MOB-01: 飞书文件消息按 msg_type 检查 file_key，不再静默丢失
- MOB-02: 单条消息超过 5 条链接时，回执明确列出第 6 条及后续未处理链接
- MOB-03: 关闭内置模型时，纯文本不进收件箱而是走 0-Token 本地公开库检索（严守 P01 不泄私有资料）
- TUN-01: 睡梦调优缓存判定区分 local vs model 模式，开启模型调优后重算一次
- COL-01: 采集 TLS 证书失败归 tls_error、一般连接失败归 error、真正来源格式错误仍归 syntax_error
"""

from __future__ import annotations

import json
import ssl
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from mica.channels.hub import ChannelHub
from mica.channels.plugins.feishu.plugin import FEISHU_MANIFEST
from mica.channels.protocol import InboundMessage
from mica.knowledge.inbox import InboxService
from mica.knowledge.reading_reports import ReadingReports
from mica.knowledge.reading_sources import ReadingSources
from mica.knowledge.settings import SettingsStore
from mica.knowledge.sleep_tuning import SleepTuningService
from mica.knowledge.sources import SourceStore, _classify_collect_outcome
from mica.knowledge.workspace import KINDS, WorkspaceError, WorkspaceStore, _id, _now

PEER = "ou_v018_fix_peer"


class _StubFeishu:
    manifest = FEISHU_MANIFEST

    def __init__(self) -> None:
        self.sent: list[tuple[str, object]] = []

    def bind(self, runtime: object) -> None: ...
    def validate_config(self, config: dict, secrets: dict) -> None: ...
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def status(self) -> dict[str, bool]:
        return {"configured": True, "running": True, "connected": True}

    def send_text(self, peer_id: str, text: str, *, reply_to: str = "") -> str:
        self.sent.append(("text", text))
        return f"m_{len(self.sent)}"

    def render_and_send_clip_receipt(self, peer_id: str, view: object, *, reply_to: str = "") -> str:
        self.sent.append(("clip", view))
        return f"m_{len(self.sent)}"

    def download_file(self, message_id: str, file_key: str) -> bytes:
        return b"# SerDes Note\n\n448G PAM4 link budget."


class V018FixListTests(unittest.TestCase):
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
        self.app = SimpleNamespace(
            workspace=self.workspace,
            settings=self.settings,
            sources=self.sources,
            inbox=self.inbox,
            reading_sources=self.reading_sources,
            reading_reports=self.reading_reports,
            usage=SimpleNamespace(),
            chat=SimpleNamespace(send_message=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("不应调用 LLM"))),
            reader=SimpleNamespace(),
            profiles=SimpleNamespace(current=lambda: {}),
            briefing=SimpleNamespace(_hydrate_clusters=lambda db, rows: []),
        )
        self.hub = ChannelHub(self.app)
        self.hub.open()
        self.app.channel_hub = self.hub
        self.plugin = _StubFeishu()
        self.hub._plugins = {"feishu": self.plugin}
        self.hub.store.save_config_raw(
            "feishu",
            {"enabled": True, "enable_builtin_llm": False, "allowed_peers": [PEER], "dm_only": True},
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_mob01_file_message_checks_file_key(self) -> None:
        with patch.object(self.hub, "submit", side_effect=lambda fn, *a, **kw: fn(*a, **kw)):
            # 有效 file_key，无正文无 URL -> 正常进收件箱并回执
            self.hub.engine.handle_message(
                InboundMessage(
                    channel_id="feishu", event_id="e_f_ok", peer_id=PEER, chat_type="dm",
                    message_id="om_1", msg_type="file", file_key="fk_ok", file_name="note.md", text="",
                )
            )
            self.assertEqual(len(self.plugin.sent), 1)
            self.assertIn("电脑收件箱", str(self.plugin.sent[0][1]))

            # 缺 file_key 的文件消息 -> 入口安全拦截，不崩不入库
            self.plugin.sent.clear()
            self.hub.engine.handle_message(
                InboundMessage(
                    channel_id="feishu", event_id="e_f_empty", peer_id=PEER, chat_type="dm",
                    message_id="om_2", msg_type="file", file_key="", file_name="bad.md", text="ignored",
                )
            )
            self.assertEqual(self.plugin.sent, [])

    def test_mob02_more_than_5_urls_reports_skipped_links(self) -> None:
        urls = [f"https://mp.weixin.qq.com/s/art{i}" for i in range(1, 8)]
        cfg = self.hub.store.get_public_config(FEISHU_MANIFEST)
        msg = InboundMessage(
            channel_id="feishu", event_id="e_urls7", peer_id=PEER, chat_type="dm",
            message_id="om_u7", text=" ".join(urls),
        )
        self.hub.engine._dispatch_message(self.plugin, msg, cfg)

        clips = [k for k, _ in self.plugin.sent if k == "clip"]
        texts = [str(v) for k, v in self.plugin.sent if k == "text"]
        self.assertEqual(len(clips), 5)
        self.assertEqual(len(texts), 1)
        self.assertIn("最多处理 5 条链接", texts[0])
        self.assertIn("https://mp.weixin.qq.com/s/art6", texts[0])
        self.assertIn("https://mp.weixin.qq.com/s/art7", texts[0])
        self.assertNotIn("https://mp.weixin.qq.com/s/art5", texts[0])

    def test_mob03_plain_text_local_public_search_and_p01_guard(self) -> None:
        # 写入 1 篇公开资料 + 1 篇私有资料（含相同关键词 SerDes），验证只搜出公开资料，严守 P01
        self.workspace.import_item(
            filename="public_serdes.md", title="公开 448G SerDes 综述", domain="光互连",
            media_type="text/markdown", data=b"448G SerDes public overview", text="448G SerDes public overview",
            visibility="public_source",
        )
        self.workspace.import_item(
            filename="secret_serdes.md", title="内部机密 SerDes 方案", domain="光互连",
            media_type="text/markdown", data=b"448G SerDes confidential", text="448G SerDes confidential",
            visibility="local_only",
        )
        cfg = self.hub.store.get_public_config(FEISHU_MANIFEST)
        msg = InboundMessage(
            channel_id="feishu", event_id="e_q_serdes", peer_id=PEER, chat_type="dm",
            message_id="om_q", text="SerDes",
        )
        self.hub.engine._dispatch_message(self.plugin, msg, cfg)

        self.assertEqual(len(self.plugin.sent), 1)
        reply = str(self.plugin.sent[0][1])
        self.assertIn("公开 448G SerDes 综述", reply)
        self.assertNotIn("内部机密 SerDes 方案", reply, "P01 红线：私有资料绝不可经 IM 搜索外发")
        # 且绝不污染待办收件箱
        self.assertEqual([x for x in self.inbox.list_items(show_all=True)["items"] if x["category"] == "mobile_clip"], [])

    def test_tun01_mode_switch_invalidates_local_cache(self) -> None:
        from tests.test_v5_1_taste_sleep_loop import _make_env

        with tempfile.TemporaryDirectory() as d:
            env = _make_env(Path(d))
            tuning = SleepTuningService(env.workspace, env.settings, env.sources)
            tuning.open()

            # 写入同领域负面筛选样本，确保 Stage 1 有证据进入模型分析
            src = env.sources.add(title="ChipRSS", domain="AI算力", url="https://example.org/chip.xml", adapter="rss")
            with env.workspace.connection(write=True) as db:
                for i in range(4):
                    cid = _id()
                    db.execute(
                        "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind) VALUES (?,?,?,?,?,?,?,?)",
                        (cid, src["id"], f"招聘推广广告 {i}", f"https://example.org/ad-{i}", _now(), _now(), "校园招聘广告", "feed"),
                    )
                    db.execute(
                        "INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES (?,?,?,?,?,?)",
                        (cid, "filtered", "广告无关", "m1", _now(), "r1"),
                    )
                    db.execute(
                        "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (_id(), "candidate", cid, "irrelevant", "广告无关", "user", None, _now(), json.dumps({"domain": "AI算力", "title": f"招聘推广广告 {i}"}), _now(), None, f"ad-{i}", "public_source"),
                    )

            # 1) 本地模式生成草案并落缓存
            r_local = tuning.refresh(use_model=False, force=True)
            self.assertEqual(r_local["status"], "refreshed")
            self.assertEqual(r_local["plan"]["mode"], "local")

            # 同模式下再次 refresh(force=False) 应命中 unchanged 缓存
            r_local_cached = tuning.refresh(use_model=False, force=False)
            self.assertEqual(r_local_cached["status"], "unchanged")

            # 2) 开启睡梦模型调优 + 配置模型后，证据指纹未变也必须重算，不复用 local 草案
            with env.workspace.connection(write=True) as db:
                db.execute(
                    "INSERT OR REPLACE INTO workspace_settings (key, value, revision_id, updated_at) VALUES ('discovery', ?, 'rev-d', ?)",
                    (json.dumps({"sleep": {"enabled": True, "use_model": True, "tuning_enabled": True}}), _now()),
                )
            model_calls = {"n": 0}

            def _fake_model(*a: object, **kw: object) -> dict[str, str]:
                model_calls["n"] += 1
                return {"reply": json.dumps({"domains": [], "rewrites": []})}

            with patch.object(tuning, "_has_configured_model", return_value=True), patch.object(
                env.settings, "invoke_bounded_review", side_effect=_fake_model
            ):
                r_model = tuning.refresh(use_model=True, force=False)
                self.assertEqual(r_model["status"], "refreshed")
                self.assertEqual(r_model["plan"]["mode"], "model")
                self.assertGreaterEqual(model_calls["n"], 1, "切换至模型模式后必须实际进入模型阶段")

                # 再次同模式 refresh(force=False) 命中 unchanged，不再重复调用模型
                prev_n = model_calls["n"]
                r_model_cached = tuning.refresh(use_model=True, force=False)
                self.assertEqual(r_model_cached["status"], "unchanged")
                self.assertEqual(model_calls["n"], prev_n)

    def test_col01_tls_vs_connection_vs_syntax_classification(self) -> None:
        # 1) TLS 证书校验失败（保留 422 状态码）-> tls_error，绝非 syntax_error
        try:
            try:
                raise ssl.SSLCertVerificationError(1, "certificate verify failed: self-signed certificate")
            except ssl.SSLError as ssl_err:
                raise httpx.ConnectError("SSL: CERTIFICATE_VERIFY_FAILED") from ssl_err
        except httpx.HTTPError as http_err:
            tls_ws_err = WorkspaceError("公开来源 TLS 证书校验或握手失败 (ConnectError)", 422)
            tls_ws_err.__cause__ = http_err
        self.assertEqual(_classify_collect_outcome(str(tls_ws_err), tls_ws_err, 0), "tls_error")

        # 2) 普通网络连接失败 -> error，绝非 syntax_error
        conn_ws_err = WorkspaceError("公开来源连接失败 (ConnectError)", 422)
        conn_ws_err.__cause__ = httpx.ConnectError("Connection refused")
        self.assertEqual(_classify_collect_outcome(str(conn_ws_err), conn_ws_err, 0), "error")

        # 3) 真正的来源格式/语法错误 -> 仍归 syntax_error
        fmt_err = WorkspaceError("该地址返回的内容不是有效的 RSS/Atom 格式，解析失败", 422)
        self.assertEqual(_classify_collect_outcome(str(fmt_err), fmt_err, 0), "syntax_error")
        q_err = WorkspaceError("arXiv API 返回 HTTP 400: invalid query syntax", 400)
        self.assertEqual(_classify_collect_outcome(str(q_err), q_err, 0), "syntax_error")



    def test_p1_long_pdf_and_doc_accept_preserves_full_text_tail(self) -> None:
        from starlette.applications import Starlette
        from starlette.responses import JSONResponse
        from starlette.testclient import TestClient
        from mica.api.inbox import inbox_routes
        from mica.channels.ingest import ingest_mobile_file

        tail_marker = "TAIL_MARKER_ATTENTION_END_39919"
        long_text = ("Attention Is All You Need paragraph body. " * 600) + tail_marker
        self.assertGreater(len(long_text), 20000)

        # 1) 飞书长 PDF 附件：收件箱预览被 store 截断到 12,000，但转智库必须从原件重提完整全文（含末尾标记）
        fake_pdf = b"%PDF-1.4\n%mock-long-paper\n%%EOF"
        with patch("mica.api.workspace._pdf_text_python", return_value=long_text):
            ing = ingest_mobile_file(
                self.app, self.hub.store,
                file_name="attention_is_all_you_need.pdf", data=fake_pdf, channel_id="feishu",
            )
        stored_clip = self.hub.store.get_mobile_inbox_item(ing["clip_id"])
        self.assertLessEqual(len(stored_clip["content"]), 12000)
        self.assertNotIn(tail_marker, stored_clip["content"], "收件箱预览应保持 12,000 截断")

        app = Starlette(
            routes=inbox_routes(),
            exception_handlers={WorkspaceError: lambda _r, e: JSONResponse({"detail": str(e)}, status_code=e.status)},
        )
        for k, v in vars(self.app).items():
            setattr(app.state, k, v)

        async def _fake_async_pdf_text(data: bytes) -> str:
            self.assertEqual(data, fake_pdf)
            return long_text

        with patch("mica.api.inbox._pdf_text", side_effect=_fake_async_pdf_text), TestClient(app) as client:
            resp = client.post(f"/api/v1/inbox/mobile/{ing['clip_id']}/accept", json={"is_private": True})
        self.assertEqual(resp.status_code, 200)
        item_id = resp.json()["item_id"]
        from mica.search.pipeline import get_search_runtime
        from mica.search.port import RetrievalFilter

        full_text = self.workspace.get_item(item_id)["text"]
        self.assertIn(tail_marker, full_text, "入智库后的全文末尾不得被截断")
        self.assertGreater(len(full_text), 20000)
        res = get_search_runtime(self.workspace).pipeline.search_chunks(
            tail_marker, RetrievalFilter(scope="active")
        )
        self.assertTrue(
            any(h.source_id == item_id and tail_marker in h.excerpt for h in res.hits),
            "长文末尾标记应被独立分块索引命中并通过偏移窗口回读",
        )

    def test_p2_undo_clip_blocks_already_imported_item(self) -> None:
        from mica.channels.protocol import InboundAction

        clip = self.hub.store.upsert_mobile_inbox_link(
            url="https://docs.python.org/3/", raw_url="https://docs.python.org/3/",
            title_hint="Python Docs", channel_id="feishu", status="captured",
        )
        # 模拟已在电脑端送入发现精选/智库
        self.hub.store.update_mobile_inbox_status(clip["id"], "imported")
        res = self.hub.engine.handle_action(
            InboundAction(channel_id="feishu", peer_id=PEER, action="undo_clip", payload={"clip_id": clip["id"]})
        )
        self.assertEqual(res.toast_type, "warning")
        self.assertIn("发现", res.toast_text)
        self.assertNotIn("已撤回该条", res.toast_text)
        # 收件箱记录仍保留，不被误删
        self.assertIsNotNone(self.hub.store.get_mobile_inbox_item(clip["id"]))

        # 未处理条目（pending/captured）仍可正常撤回
        pending_clip = self.hub.store.upsert_mobile_inbox_link(
            url="https://docs.python.org/3/library/", raw_url="https://docs.python.org/3/library/",
            title_hint="Python Stdlib", channel_id="feishu", status="pending",
        )
        res_ok = self.hub.engine.handle_action(
            InboundAction(channel_id="feishu", peer_id=PEER, action="undo_clip", payload={"clip_id": pending_clip["id"]})
        )
        self.assertEqual(res_ok.toast_type, "info")
        self.assertIn("已撤回", res_ok.toast_text)
        self.assertIsNone(self.hub.store.get_mobile_inbox_item(pending_clip["id"]))

    def test_p2_weixin_capability_aware_prompt_and_help_and_http_404(self) -> None:
        from mica.channels.plugins.weixin import renderer as wx_renderer
        from mica.channels.plugins.weixin.plugin import WEIXIN_MANIFEST
        from mica.channels.protocol import HelpView

        class _StubWx:
            manifest = WEIXIN_MANIFEST
            def __init__(self) -> None:
                self.sent: list[str] = []
            def send_text(self, peer_id: str, text: str, *, reply_to: str = "") -> str:
                self.sent.append(text)
                return "wx_1"

        wx = _StubWx()
        cfg = self.hub.store.get_public_config(WEIXIN_MANIFEST)
        self.hub.engine._dispatch_message(
            wx,
            InboundMessage(channel_id="weixin", event_id="e_wx_txt", peer_id="wx_u", chat_type="dm", message_id="m_wx", text="不存在的关键词xyz"),
            cfg,
        )
        self.assertIn("PDF 链接", wx.sent[-1])
        self.assertNotIn("或文件", wx.sent[-1])

        help_text = wx_renderer.render_help(HelpView(channel_name="微信", peer_label="wx_u", interactive_cards=False, llm_enabled=False))
        self.assertNotIn("自动入采集队列", help_text)
        self.assertIn("暂不支持原生文件附件", help_text)

        # HTTP 404 归 error，不误记为 syntax_error
        err_404 = WorkspaceError("来源返回 HTTP 404", 422)
        self.assertEqual(_classify_collect_outcome(str(err_404), err_404, 0), "error")
        err_400 = WorkspaceError("来源返回 HTTP 400", 422)
        self.assertEqual(_classify_collect_outcome(str(err_400), err_400, 0), "syntax_error")


    def test_reading_capture_backfills_summary_for_mobile_clips_with_and_without_note(self) -> None:
        import os
        from starlette.testclient import TestClient

        from mica.main import create_app

        with tempfile.TemporaryDirectory() as tmpdir, patch.dict(os.environ, {"MICA_DATA_DIR": tmpdir}), TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers={"Origin": "http://127.0.0.1"}) as client:
            app = client.app
            app.state.profiles.current = lambda: {"id": "test", "name": "Test"}
            store = app.state.channel_hub.store
            ws = app.state.workspace
            rs = app.state.reading_sources

            # 1) 无附言受限链接（如公众号）→ 送入发现精选 → 伴读取回网页正文
            url1 = "https://mp.weixin.qq.com/s/test_no_note_001"
            clip1 = store.upsert_mobile_inbox_link(
                url=url1, raw_url=url1, title_hint="", note="", channel_id="weixin", status="pending",
            )
            r1 = client.post(f"/api/v1/inbox/mobile/{clip1['id']}/accept", json={"is_private": False})
            self.assertEqual(r1.status_code, 200, r1.text)
            cand_id1 = r1.json()["candidate_id"]
            cluster_id1 = r1.json()["cluster_id"]

            article_body = "高速 SerDes 224G PAM4 架构在长距铜缆与光互连中的均衡器设计演进分析。" * 4
            rs.capture(rs.candidate(cand_id1), article_body, force=True, page_title="224G PAM4 互连架构解析")

            with ws.connection() as db:
                sc1 = db.execute("SELECT title, summary FROM signal_clusters WHERE id=?", (cluster_id1,)).fetchone()
                fc1 = db.execute("SELECT title, excerpt FROM feed_candidates WHERE id=?", (cand_id1,)).fetchone()
                ds1 = db.execute("SELECT brief_json FROM discovery_screenings WHERE candidate_id=?", (cand_id1,)).fetchone()
            self.assertEqual(sc1["title"], "224G PAM4 互连架构解析")
            self.assertIn("高速 SerDes 224G PAM4", sc1["summary"])
            self.assertNotIn("待打开伴读取回原文", sc1["summary"])
            self.assertIn("高速 SerDes 224G PAM4", fc1["excerpt"])
            self.assertIn("高速 SerDes 224G PAM4", json.loads(ds1["brief_json"])["summary"])

            # 伴读工作台 API 也必须返回最新 summary 与 title，供前端关闭伴读后立即刷新卡片
            ws1 = client.get(f"/api/v1/reader/candidate/{cand_id1}/workspace")
            self.assertEqual(ws1.status_code, 200, ws1.text)
            self.assertIn("高速 SerDes 224G PAM4", ws1.json().get("summary", ""))
            self.assertEqual(ws1.json().get("title"), "224G PAM4 互连架构解析")

            # 2) 带附言受限链接 → 伴读取回正文后，既保留附言也回填正文摘要
            url2 = "https://mp.weixin.qq.com/s/test_with_note_002"
            clip2 = store.upsert_mobile_inbox_link(
                url=url2, raw_url=url2, title_hint="交换芯片综述", note="重点看功耗对比", channel_id="feishu", status="pending",
            )
            r2 = client.post(f"/api/v1/inbox/mobile/{clip2['id']}/accept", json={"is_private": False})
            self.assertEqual(r2.status_code, 200, r2.text)
            cand_id2 = r2.json()["candidate_id"]
            cluster_id2 = r2.json()["cluster_id"]

            body2 = "新一代 102.4T 交换芯片采用 CPO 共封装光学方案，单端口功耗下降约 35%。" * 3
            rs.capture(rs.candidate(cand_id2), body2, force=True)

            with ws.connection() as db:
                sc2 = db.execute("SELECT summary FROM signal_clusters WHERE id=?", (cluster_id2,)).fetchone()
                fc2 = db.execute("SELECT excerpt FROM feed_candidates WHERE id=?", (cand_id2,)).fetchone()
            self.assertIn("重点看功耗对比", sc2["summary"])
            self.assertIn("102.4T 交换芯片", sc2["summary"])
            self.assertIn("102.4T 交换芯片", fc2["excerpt"])



    def test_signal_card_prefers_reading_claim_when_accompanied_else_core_claim(self) -> None:
        from mica.channels.plugins.feishu import renderer as fs_renderer
        from mica.channels.plugins.weixin import renderer as wx_renderer

        base_sig = {
            "id": "cl_demo",
            "title": "102.4T 交换芯片架构演进",
            "domain": "网络芯片",
            "tier": "T0",
            "score": 8.6,
            "core_claim": "筛选阶段核心结论：支持 224G SerDes。",
            "summary": "文章原始摘要内容。",
            "metrics": ["功耗降低 35%", "吞吐 102.4T"],
            "core_result": "实证结果显示长距铜缆误码率达标。",
            "members": [{"candidate_id": "cand_demo", "url": "https://example.com/102t", "source_title": "IEEE"}],
        }

        # 1) 未伴读且有 core_claim：只显示 core_claim，不重复展示 summary/metrics/core_result
        with patch.object(self.hub.engine, "_reading_claim_text", return_value=""):
            v_unread = self.hub.engine._to_signal_view(base_sig, llm_enabled=False)
        self.assertEqual(v_unread.core_claim, "筛选阶段核心结论：支持 224G SerDes。")
        fs_card_unread = json.dumps(fs_renderer.render_signal(v_unread), ensure_ascii=False)
        wx_text_unread = wx_renderer.render_signal(v_unread)
        for rendered in (fs_card_unread, wx_text_unread):
            self.assertIn("筛选阶段核心结论：支持 224G SerDes。", rendered)
            self.assertNotIn("文章原始摘要内容。", rendered)
            self.assertNotIn("吞吐 102.4T", rendered)
            self.assertNotIn("长距铜缆误码率达标", rendered)

        # 2) 已伴读：优先使用 reading_claim，不显示旧 core_claim/summary/metrics/core_result
        with patch.object(self.hub.engine, "_reading_claim_text", return_value="伴读核心观点：CPO 共封装使单端口功耗降低 35%。"):
            v_read = self.hub.engine._to_signal_view(base_sig, llm_enabled=False)
        self.assertEqual(v_read.core_claim, "伴读核心观点：CPO 共封装使单端口功耗降低 35%。")
        fs_card_read = json.dumps(fs_renderer.render_signal(v_read), ensure_ascii=False)
        wx_text_read = wx_renderer.render_signal(v_read)
        for rendered in (fs_card_read, wx_text_read):
            self.assertIn("伴读核心观点：CPO 共封装使单端口功耗降低 35%。", rendered)
            self.assertNotIn("筛选阶段核心结论：支持 224G SerDes。", rendered)
            self.assertNotIn("文章原始摘要内容。", rendered)
            self.assertNotIn("吞吐 102.4T", rendered)
            self.assertNotIn("长距铜缆误码率达标", rendered)

        # 3) 未伴读且无 core_claim（如 0-Token 手机投喂）：回退展示 summary
        sig_fallback = {**base_sig, "core_claim": ""}
        with patch.object(self.hub.engine, "_reading_claim_text", return_value=""):
            v_fb = self.hub.engine._to_signal_view(sig_fallback, llm_enabled=False)
        fs_card_fb = json.dumps(fs_renderer.render_signal(v_fb), ensure_ascii=False)
        wx_text_fb = wx_renderer.render_signal(v_fb)
        self.assertIn("文章原始摘要内容。", fs_card_fb)
        self.assertIn("文章原始摘要内容。", wx_text_fb)



    def test_p1_reading_prepare_candidate_and_item_with_real_web_capture_page(self) -> None:
        from starlette.testclient import TestClient

        from mica.knowledge import web_capture
        from mica.main import create_app

        import os
        with tempfile.TemporaryDirectory() as tmpdir, patch.dict(os.environ, {"MICA_DATA_DIR": tmpdir}), TestClient(
            create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers={"Origin": "http://127.0.0.1"}
        ) as client:
            app = client.app
            app.state.profiles.current = lambda: {"id": "test", "name": "Test"}
            store = app.state.channel_hub.store
            ws = app.state.workspace

            # 1) 发现条目：真实 web_capture.Page（无 .title 属性），调用 /prepare 必须返回 200 并从 <title> 提取标题、保存快照与回填摘要
            url1 = "https://docs.python.org/3/library/asyncio.html"
            clip1 = store.upsert_mobile_inbox_link(
                url=url1, raw_url=url1, title_hint="", note="", channel_id="feishu", status="pending",
            )
            r1 = client.post(f"/api/v1/inbox/mobile/{clip1['id']}/accept", json={"is_private": False})
            self.assertEqual(r1.status_code, 200, r1.text)
            cand_id = r1.json()["candidate_id"]
            cluster_id = r1.json()["cluster_id"]

            fake_page1 = web_capture.Page(
                text="asyncio is a library to write concurrent code using the async/await syntax." * 4,
                html="<html><head><title>asyncio — Asynchronous I/O</title></head><body><p>asyncio docs</p></body></html>",
                url=url1, opened_url=url1, resolved_url=url1,
            )
            with patch("mica.knowledge.web_capture.capture", return_value=fake_page1):
                prep1 = client.post(
                    f"/api/v1/reader/candidate/{cand_id}/prepare",
                    json={"mode": "full", "strict": True, "refresh": True},
                )
            self.assertEqual(prep1.status_code, 200, prep1.text)
            self.assertEqual(prep1.json().get("title"), "asyncio — Asynchronous I/O")
            self.assertIn("concurrent code", prep1.json().get("summary", ""))
            with ws.connection() as db:
                sc = db.execute("SELECT title, summary FROM signal_clusters WHERE id=?", (cluster_id,)).fetchone()
            self.assertEqual(sc["title"], "asyncio — Asynchronous I/O")
            self.assertIn("concurrent code", sc["summary"])

            # 2) 智库公开网页条目：调用 /prepare 重取原文（_prepare_item -> _attach_full_text）必须返回 200，不得访问不存在的 items.metadata
            url2 = "https://docs.python.org/3/library/asyncio-task.html"
            imported = ws.import_item(
                filename="asyncio-task.md",
                title="Coroutines and Tasks",
                domain="Python",
                media_type="text/markdown",
                data=b"# Coroutines and Tasks\n\ninitial excerpt",
                text="initial excerpt",
                visibility="public_source",
                origin_url=url2,
            )
            item_id = imported["id"]
            fake_page2 = web_capture.Page(
                text="Coroutines declared with the async/await syntax are the preferred way of writing asyncio applications." * 4,
                html="<html><head><title>Coroutines and Tasks</title></head><body><p>Tasks docs</p></body></html>",
                url=url2, opened_url=url2, resolved_url=url2,
            )
            with patch("mica.knowledge.web_capture.capture", return_value=fake_page2):
                prep2 = client.post(
                    f"/api/v1/reader/item/{item_id}/prepare",
                    json={"mode": "full", "strict": True, "refresh": True},
                )
            self.assertEqual(prep2.status_code, 200, prep2.text)
            self.assertEqual(prep2.json()["source"]["coverage"], "full_text")



    def test_sleep_tuning_fingerprint_invalidates_on_title_and_excerpt_backfill_and_bare_arxiv_dedup(self) -> None:
        from starlette.testclient import TestClient

        from mica.knowledge import web_capture
        from mica.knowledge.sleep_tuning import _canonical_work_key
        from mica.main import create_app
        import os

        # 1) 裸 arXiv ID（不含 arxiv 字样）必须与 arXiv 链接归一到同一作品键
        k_arxiv = _canonical_work_key("Attention Is All You Need", "https://arxiv.org/abs/1706.03762", "ak-1")
        k_pub = _canonical_work_key("Attention Is All You Need", "https://papers.nips.cc/paper/7181?ref=1706.03762", "ak-2")
        self.assertEqual(k_arxiv, "arxiv:1706.03762")
        self.assertEqual(k_pub, k_arxiv)

        # 2) 伴读补全标题和正文后，普通 refresh(force=False) 必须检测到证据指纹变化并重算
        with tempfile.TemporaryDirectory() as tmpdir, patch.dict(os.environ, {"MICA_DATA_DIR": tmpdir}), TestClient(
            create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers={"Origin": "http://127.0.0.1"}
        ) as client:
            app = client.app
            app.state.profiles.current = lambda: {"id": "test", "name": "Test"}
            store = app.state.channel_hub.store
            tuning = app.state.sleep_tuning

            url = "https://docs.python.org/3/library/asyncio.html"
            clip = store.upsert_mobile_inbox_link(
                url=url, raw_url=url, title_hint="", note="", channel_id="feishu", status="pending",
            )
            acc = client.post(f"/api/v1/inbox/mobile/{clip['id']}/accept", json={"is_private": False})
            self.assertEqual(acc.status_code, 200, acc.text)
            cand_id = acc.json()["candidate_id"]

            r_before = tuning.refresh(use_model=False, force=True)
            fp_before = r_before["plan"]["evidence_fingerprint"]

            # 未变更时普通刷新返回 unchanged
            self.assertEqual(tuning.refresh(use_model=False, force=False)["status"], "unchanged")

            # 伴读补全真实标题与正文后，普通刷新（force=False）必须触发重算
            fake_page = web_capture.Page(
                text="asyncio is a library to write concurrent code using the async/await syntax." * 4,
                html="<html><head><title>asyncio — Asynchronous I/O</title></head><body><p>docs</p></body></html>",
                url=url, opened_url=url, resolved_url=url,
            )
            with patch("mica.knowledge.web_capture.capture", return_value=fake_page):
                prep = client.post(
                    f"/api/v1/reader/candidate/{cand_id}/prepare",
                    json={"mode": "full", "strict": True, "refresh": True},
                )
            self.assertEqual(prep.status_code, 200, prep.text)

            r_after = tuning.refresh(use_model=False, force=False)
            self.assertEqual(r_after["status"], "refreshed")
            self.assertNotEqual(r_after["plan"]["evidence_fingerprint"], fp_before)



    def test_four_mobile_handoff_and_state_guard_fixes(self) -> None:
        from starlette.testclient import TestClient

        from mica.channels.ingest import ingest_mobile_file
        from mica.main import create_app
        import os

        fake_pdf = b"%PDF-1.4\n%attention paper bytes\n%%EOF\n"

        with tempfile.TemporaryDirectory() as tmpdir, patch.dict(os.environ, {"MICA_DATA_DIR": tmpdir}), TestClient(
            create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers={"Origin": "http://127.0.0.1"}
        ) as client:
            app = client.app
            app.state.profiles.current = lambda: {"id": "test", "name": "Test"}
            store = app.state.channel_hub.store
            ws = app.state.workspace

            # 1) P1：飞书上传 PDF → 送入发现精选 → 伴读识别为已下载 PDF 且原件接口返回 200
            with patch("mica.api.workspace._pdf_text_python", return_value="Attention Is All You Need full text."):
                ing = ingest_mobile_file(
                    app.state, store, file_name="attention.pdf", data=fake_pdf, channel_id="feishu",
                )
            with patch("mica.api.inbox._pdf_text", return_value="Attention Is All You Need full text."):
                r_pdf1 = client.post(f"/api/v1/inbox/mobile/{ing['clip_id']}/accept", json={"is_private": False})
            self.assertEqual(r_pdf1.status_code, 200, r_pdf1.text)
            cand_id1 = r_pdf1.json()["candidate_id"]
            ws1 = client.get(f"/api/v1/reader/candidate/{cand_id1}/workspace")
            self.assertEqual(ws1.status_code, 200, ws1.text)
            att1 = ws1.json()["attachment"]
            self.assertEqual(att1["kind"], "pdf")
            self.assertTrue(att1["downloaded"])
            self.assertTrue(att1["pdf_url"])
            pdf_resp1 = client.get(att1["pdf_url"])
            self.assertEqual(pdf_resp1.status_code, 200)
            self.assertEqual(pdf_resp1.content, fake_pdf)

            # 同去向重试返回原结果（幂等），异去向或再丢弃返回 409
            r_retry = client.post(f"/api/v1/inbox/mobile/{ing['clip_id']}/accept", json={"is_private": False})
            self.assertEqual(r_retry.status_code, 200)
            self.assertEqual(r_retry.json()["candidate_id"], cand_id1)
            r_conflict = client.post(f"/api/v1/inbox/mobile/{ing['clip_id']}/accept", json={"is_private": True})
            self.assertEqual(r_conflict.status_code, 409)
            r_dis_after = client.post(f"/api/v1/inbox/mobile/{ing['clip_id']}/dismiss")
            self.assertEqual(r_dis_after.status_code, 409)

            # 2) P2：微信 PDF 链接已取回原件 → 送入发现精选 → 直接复用原件，不要求再下载
            pdf_hash = ws.write_object(fake_pdf)
            wx_pdf_url = "https://arxiv.org/pdf/1706.03762.pdf"
            clip_wx = store.upsert_mobile_inbox_link(
                url=wx_pdf_url, raw_url=wx_pdf_url, title_hint="Attention PDF",
                content="Attention Is All You Need", original_hash=pdf_hash,
                media_type="application/pdf", channel_id="weixin", status="captured",
            )
            with patch("mica.api.inbox._pdf_text", return_value="Attention Is All You Need full text."):
                r_pdf2 = client.post(f"/api/v1/inbox/mobile/{clip_wx['id']}/accept", json={"is_private": False})
            self.assertEqual(r_pdf2.status_code, 200, r_pdf2.text)
            cand_id2 = r_pdf2.json()["candidate_id"]
            ws2 = client.get(f"/api/v1/reader/candidate/{cand_id2}/workspace")
            self.assertEqual(ws2.status_code, 200, ws2.text)
            att2 = ws2.json()["attachment"]
            self.assertEqual(att2["kind"], "pdf")
            self.assertTrue(att2["downloaded"])
            pdf_resp2 = client.get(att2["pdf_url"])
            self.assertEqual(pdf_resp2.status_code, 200)
            self.assertEqual(pdf_resp2.content, fake_pdf)

            # 3) P2：A 窗口丢弃后，B 窗口旧列表再点「送入发现」必须返回 409，不改状态不建精选
            clip_dis = store.upsert_mobile_inbox_link(
                url="https://example.com/stale-window", raw_url="https://example.com/stale-window",
                title_hint="Stale Clip", channel_id="feishu", status="pending",
            )
            d_resp = client.post(f"/api/v1/inbox/mobile/{clip_dis['id']}/dismiss")
            self.assertEqual(d_resp.status_code, 200)
            stale_acc = client.post(f"/api/v1/inbox/mobile/{clip_dis['id']}/accept", json={"is_private": False})
            self.assertEqual(stale_acc.status_code, 409)
            self.assertEqual(store.get_mobile_inbox_item(clip_dis["id"])["status"], "dismissed")

            # 4) P2：待取回网页「仅入本机智库」保留结构化 origin_url、local_only 且识别为 excerpt（非 full_text）
            pend_url = "https://mp.weixin.qq.com/s/pending_private_01"
            clip_priv = store.upsert_mobile_inbox_link(
                url=pend_url, raw_url=pend_url, title_hint="受限文章", channel_id="weixin", status="pending",
            )
            r_priv = client.post(f"/api/v1/inbox/mobile/{clip_priv['id']}/accept", json={"is_private": True})
            self.assertEqual(r_priv.status_code, 200, r_priv.text)
            item_id = r_priv.json()["item_id"]
            ws_priv = client.get(f"/api/v1/reader/item/{item_id}/workspace")
            self.assertEqual(ws_priv.status_code, 200, ws_priv.text)
            wdata = ws_priv.json()
            self.assertEqual(wdata["visibility"], "local_only")
            self.assertEqual(wdata["url"], pend_url)
            self.assertEqual(wdata["source"]["coverage"], "excerpt")


    def test_feishu_native_pdf_discovery_full_text_and_prepare(self) -> None:
        from starlette.testclient import TestClient

        from mica.channels.ingest import ingest_mobile_file
        from mica.knowledge.sources import public_url
        from mica.knowledge.workspace import KINDS, WorkspaceError
        from mica.main import create_app
        import os

        fake_pdf = b"%PDF-1.4\n%native feishu pdf bytes\n%%EOF\n"
        full_body = "Section 1: Full extracted body from Feishu native PDF attachment. " * 20

        # 确认公开 URL 校验未被放宽
        with self.assertRaises(WorkspaceError):
            public_url("https://mica.local/mobile-file/test.pdf")

        with tempfile.TemporaryDirectory() as tmpdir, patch.dict(os.environ, {"MICA_DATA_DIR": tmpdir}), TestClient(
            create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers={"Origin": "http://127.0.0.1"}
        ) as client:
            app = client.app
            app.state.profiles.current = lambda: {"id": "test", "name": "Test"}
            store = app.state.channel_hub.store

            with patch("mica.api.workspace._pdf_text_python", return_value=full_body):
                ing = ingest_mobile_file(
                    app.state, store, file_name="feishu_paper.pdf", data=fake_pdf, channel_id="feishu",
                )
            with patch("mica.api.inbox._pdf_text", return_value=full_body):
                acc = client.post(f"/api/v1/inbox/mobile/{ing['clip_id']}/accept", json={"is_private": False})
            self.assertEqual(acc.status_code, 200, acc.text)
            cand_id = acc.json()["candidate_id"]

            ws1 = client.get(f"/api/v1/reader/candidate/{cand_id}/workspace")
            self.assertEqual(ws1.status_code, 200, ws1.text)
            d1 = ws1.json()
            self.assertTrue(d1["prepared"])
            self.assertEqual(d1["source"]["coverage"], "full_text")
            self.assertTrue(any("Full extracted body" in str(p) for p in d1["passages"]))
            pdf_resp = client.get(d1["attachment"]["pdf_url"])
            self.assertEqual(pdf_resp.status_code, 200)
            self.assertEqual(pdf_resp.content, fake_pdf)

            # 点「取回原文」后重开，依然保持 full_text，不会退回 excerpt
            with patch("mica.api.workspace._pdf_text_python", return_value=full_body):
                prep = client.post(
                    f"/api/v1/reader/candidate/{cand_id}/prepare",
                    json={"mode": "full", "refresh": True},
                )
            self.assertEqual(prep.status_code, 200, prep.text)
            ws2 = client.get(f"/api/v1/reader/candidate/{cand_id}/workspace")
            self.assertEqual(ws2.status_code, 200, ws2.text)
            d2 = ws2.json()
            self.assertTrue(d2["prepared"])
            self.assertEqual(d2["source"]["coverage"], "full_text")

    def test_mobile_inbox_crash_importing_startup_and_stale_recovery(self) -> None:
        from datetime import datetime, timedelta, timezone
        from starlette.testclient import TestClient

        from mica.channels.ingest import ingest_mobile_file
        from mica.main import create_app
        import os

        fake_pdf1 = b"%PDF-1.4\n%crash unfinished pdf 1\n%%EOF\n"
        fake_pdf2 = b"%PDF-1.4\n%crash unfinished pdf 2\n%%EOF\n"
        fake_pdf3 = b"%PDF-1.4\n%crash committed discovery pdf 3\n%%EOF\n"
        fake_pdf4 = b"%PDF-1.4\n%crash committed library pdf 4\n%%EOF\n"

        with tempfile.TemporaryDirectory() as tmpdir, patch.dict(os.environ, {"MICA_DATA_DIR": tmpdir}):
            # 第 1 次进程：模拟 4 种导入中途进程退出场景
            with TestClient(
                create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers={"Origin": "http://127.0.0.1"}
            ) as client1:
                app1 = client1.app
                app1.state.profiles.current = lambda: {"id": "test", "name": "Test"}
                store1 = app1.state.channel_hub.store
                ws1 = app1.state.workspace

                with patch("mica.api.workspace._pdf_text_python", return_value="PDF body"):
                    c1 = ingest_mobile_file(app1.state, store1, file_name="c1.pdf", data=fake_pdf1, channel_id="feishu")["clip_id"]
                    c2 = ingest_mobile_file(app1.state, store1, file_name="c2.pdf", data=fake_pdf2, channel_id="feishu")["clip_id"]
                    c3 = ingest_mobile_file(app1.state, store1, file_name="c3.pdf", data=fake_pdf3, channel_id="feishu")["clip_id"]
                    c4 = ingest_mobile_file(app1.state, store1, file_name="c4.pdf", data=fake_pdf4, channel_id="feishu")["clip_id"]

                # c1 / c2：刚占用成 importing 就中断（尚未写入发现/智库）
                store1.claim_mobile_inbox_accept(c1, destination="discovery")
                store1.claim_mobile_inbox_accept(c2, destination="discovery")

                # 活跃占用（未过期）期间并发 accept/dismiss 仍返回 409
                self.assertEqual(client1.post(f"/api/v1/inbox/mobile/{c1}/accept", json={"is_private": False}).status_code, 409)
                self.assertEqual(client1.post(f"/api/v1/inbox/mobile/{c1}/dismiss").status_code, 409)

                # c3：发现写入已完成，但在写回 status='imported' 前进程崩溃
                with patch("mica.api.inbox._pdf_text", return_value="PDF body 3"):
                    r3 = client1.post(f"/api/v1/inbox/mobile/{c3}/accept", json={"is_private": False})
                self.assertEqual(r3.status_code, 200, r3.text)
                cand3, clus3 = r3.json()["candidate_id"], r3.json()["cluster_id"]
                with ws1.connection(write=True) as db:
                    db.execute(
                        "UPDATE mobile_inbox_items SET status='importing', result_json=? WHERE id=?",
                        ('{"_inflight":true,"prev_status":"captured","destination":"discovery"}', c3),
                    )

                # c4：本机智库写入已完成，但在写回 status='imported' 前进程崩溃
                with patch("mica.api.inbox._pdf_text", return_value="PDF body 4"):
                    r4 = client1.post(f"/api/v1/inbox/mobile/{c4}/accept", json={"is_private": True})
                self.assertEqual(r4.status_code, 200, r4.text)
                item4 = r4.json()["item_id"]
                with ws1.connection(write=True) as db:
                    db.execute(
                        "UPDATE mobile_inbox_items SET status='importing', result_json=? WHERE id=?",
                        ('{"_inflight":true,"prev_status":"captured","destination":"library"}', c4),
                    )

            # 第 2 次进程（重启）：ChannelStore.open() 自动执行启动恢复
            with TestClient(
                create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers={"Origin": "http://127.0.0.1"}
            ) as client2:
                app2 = client2.app
                app2.state.profiles.current = lambda: {"id": "test", "name": "Test"}
                store2 = app2.state.channel_hub.store
                ws2 = app2.state.workspace

                # 未完成的 c1/c2 退回 captured；已完成的 c3/c4 补齐回执变为 imported
                self.assertEqual(store2.get_mobile_inbox_item(c1)["status"], "captured")
                self.assertEqual(store2.get_mobile_inbox_item(c2)["status"], "captured")
                self.assertEqual(store2.get_mobile_inbox_item(c3)["status"], "imported")
                self.assertEqual(store2.get_mobile_inbox_item(c4)["status"], "imported")

                # c1 重试接受成功且只建 1 条，c2 可正常丢弃
                with patch("mica.api.inbox._pdf_text", return_value="PDF body 1"):
                    acc1 = client2.post(f"/api/v1/inbox/mobile/{c1}/accept", json={"is_private": False})
                self.assertEqual(acc1.status_code, 200, acc1.text)
                dis2 = client2.post(f"/api/v1/inbox/mobile/{c2}/dismiss")
                self.assertEqual(dis2.status_code, 200, dis2.text)

                # c3/c4 重试接受返回原回执（不重复入库），丢弃返回 409
                rep3 = client2.post(f"/api/v1/inbox/mobile/{c3}/accept", json={"is_private": False})
                self.assertEqual(rep3.status_code, 200, rep3.text)
                self.assertEqual(rep3.json()["candidate_id"], cand3)
                self.assertEqual(rep3.json()["cluster_id"], clus3)
                self.assertEqual(client2.post(f"/api/v1/inbox/mobile/{c3}/dismiss").status_code, 409)

                rep4 = client2.post(f"/api/v1/inbox/mobile/{c4}/accept", json={"is_private": True})
                self.assertEqual(rep4.status_code, 200, rep4.text)
                self.assertEqual(rep4.json()["item_id"], item4)
                self.assertEqual(client2.post(f"/api/v1/inbox/mobile/{c4}/dismiss").status_code, 409)

                # 过期占用回收（不重启）：importing 超过 120s 后直接可回收并丢弃
                stale_clip = store2.upsert_mobile_inbox_link(
                    url="https://example.com/stale-claim", raw_url="https://example.com/stale-claim",
                    title_hint="Stale Claim", channel_id="feishu", status="pending",
                )
                store2.claim_mobile_inbox_accept(stale_clip["id"], destination="discovery")
                old_ts = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(timespec="microseconds")
                with ws2.connection(write=True) as db:
                    db.execute("UPDATE mobile_inbox_items SET updated_at=? WHERE id=?", (old_ts, stale_clip["id"]))
                self.assertEqual(client2.post(f"/api/v1/inbox/mobile/{stale_clip['id']}/dismiss").status_code, 200)


    def test_local_pending_web_prepare_and_feishu_pdf_discovery_keep(self) -> None:
        """实测回归：1) 待取回网页入本机智库后伴读可取回全文并保持 local_only；2) 飞书 PDF 经发现收藏入智库不泄露 mica.local 且保持 local_only 与文件名；3) 旧格式 arXiv 归一化。"""
        import os
        from starlette.testclient import TestClient
        from mica.main import create_app
        from mica.channels.ingest import ingest_mobile_file
        from mica.knowledge import sleep_tuning, web_capture

        # 3) 旧格式 arXiv ID 合并，且不误伤普通数字路径
        self.assertEqual(
            sleep_tuning._canonical_work_key("Old Paper", "https://arxiv.org/abs/hep-th/9901001"),
            "arxiv:hep-th/9901001",
        )
        self.assertEqual(
            sleep_tuning._canonical_work_key("Old Paper", "https://example.com/p", "hep-th/9901001v2"),
            "arxiv:hep-th/9901001",
        )
        self.assertFalse(
            sleep_tuning._canonical_work_key("Random Post", "https://example.com/posts/1234567").startswith("arxiv:")
        )

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"MICA_DATA_DIR": tmp, "MICA_HOME": tmp}):
            with TestClient(
                create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers={"Origin": "http://127.0.0.1"}
            ) as client:
                app = client.app
                app.state.profiles.current = lambda: {"id": "test", "name": "Test"}
                store = app.state.channel_hub.store

                # 1) 待取回网页 → 仅入本机智库 → 伴读「取回原文」升级为 full_text 且保持 local_only
                url = "https://docs.python.org/3/library/asyncio-task.html"
                clip_web = store.upsert_mobile_inbox_link(
                    url=url, raw_url=url, title_hint="Asyncio Tasks", note="稍后精读",
                    channel_id="weixin", status="pending",
                )
                acc_web = client.post(f"/api/v1/inbox/mobile/{clip_web['id']}/accept", json={"is_private": True})
                self.assertEqual(acc_web.status_code, 200, acc_web.text)
                item_id = acc_web.json()["item_id"]

                ws_before = client.get(f"/api/v1/reader/item/{item_id}/workspace").json()
                self.assertEqual(ws_before["source"]["coverage"], "excerpt")

                fake_page = web_capture.Page(
                    text="Coroutines declared with the async/await syntax is the preferred way of writing asyncio applications." * 5,
                    html="<html><head><title>Coroutines and Tasks — Python 3</title></head><body><p>Coroutines</p></body></html>",
                    url=url, opened_url=url, resolved_url=url,
                )
                with patch("mica.knowledge.web_capture.capture", return_value=fake_page):
                    prep = client.post(
                        f"/api/v1/reader/item/{item_id}/prepare",
                        json={"mode": "full", "strict": True, "refresh": True},
                    )
                self.assertEqual(prep.status_code, 200, prep.text)
                ws_after = client.get(f"/api/v1/reader/item/{item_id}/workspace").json()
                self.assertEqual(ws_after["source"]["coverage"], "full_text")
                lib_item = client.get(f"/api/v1/library/{item_id}").json()["item"]
                self.assertEqual(lib_item["visibility"], "local_only")

                # 2) 飞书原生 PDF → 送入发现精选 → 从精选「收藏入智库」：保留原件、文件名、local_only，不泄露 mica.local
                fake_pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF\n"
                full_txt = "224G PAM4 SerDes receiver achieving 1.2 pJ/bit efficiency. " * 20
                with patch("mica.api.workspace._pdf_text_python", return_value=full_txt):
                    ing = ingest_mobile_file(
                        app.state, store, file_name="serdes_224g.pdf", data=fake_pdf, channel_id="feishu",
                    )
                with patch("mica.api.inbox._pdf_text", return_value=full_txt):
                    acc_pdf = client.post(f"/api/v1/inbox/mobile/{ing['clip_id']}/accept", json={"is_private": False})
                self.assertEqual(acc_pdf.status_code, 200, acc_pdf.text)
                cluster_id = acc_pdf.json()["cluster_id"]

                keep_resp = client.post(f"/api/v1/signals/{cluster_id}/keep", json={"request_id": "keep-feishu-pdf-reg"})
                self.assertEqual(keep_resp.status_code, 200, keep_resp.text)
                kept = keep_resp.json()["item"]
                self.assertEqual(kept["visibility"], "local_only")
                self.assertIsNone(kept["origin_url"])
                self.assertEqual(kept["filename"], "serdes_224g.pdf")
                orig_resp = client.get(f"/api/v1/library/{kept['id']}/original")
                self.assertEqual(orig_resp.status_code, 200)
                self.assertEqual(orig_resp.content, fake_pdf)
                ws_kept = client.get(f"/api/v1/reader/item/{kept['id']}/workspace").json()
                self.assertEqual(ws_kept["source"]["coverage"], "full_text")
                pdf_resp = client.get(ws_kept["attachment"]["pdf_url"])
                self.assertEqual(pdf_resp.status_code, 200)
                self.assertEqual(pdf_resp.content, fake_pdf)


    def test_f01_model_caps_and_backup_output_repack(self) -> None:
        from mica.knowledge.intelligence import _effective_screening_budgets
        from mica.knowledge.settings import input_budget_for
        from mica.knowledge.sleep_review import SleepReview

        chosen = {"context_window": 2000, "max_output_tokens": 512}
        eff_in = input_budget_for(chosen, 16000, 512)
        self.assertLessEqual(eff_in + 512, 2000)

        pool = {
            "models": [
                {"uid": "m1", "max_output_tokens": 2048, "context_window": 2000},
                {"uid": "m2", "max_output_tokens": 512, "context_window": 2000},
            ],
            "apps": {"screening": ["m1", "m2"]},
        }
        s_in, s_out = _effective_screening_budgets(pool, "", 16000, 8192)
        self.assertLessEqual(s_out, 512)
        self.assertLessEqual(s_in + s_out, 2000)

        # 低输出备模重装：output_budget=512 时不会把 8 条全塞进一批
        fake_groups = [
            {
                "public": {"name": f"topic-{i}"},
                "rows": [{"id": f"r{i}", "article_key": f"k{i}"}],
                "current_ids": {f"r{i}"},
            }
            for i in range(8)
        ]
        with patch.object(
            SleepReview,
            "_fit_group_to_budget",
            side_effect=lambda g, **kw: {
                "fit": True, "needed": 100, "scope": g["public"],
                "articles": [{"id": g["rows"][0]["id"], "current": True}],
                "rows": g["rows"], "partial_keys": set(), "sent_hashes": {}, "packed": "ok",
            },
        ):
            packed = SleepReview._pack_batch(fake_groups, input_budget=8000, output_budget=512)
        self.assertLess(len(packed["samples"]), 8)
        self.assertGreater(len(packed["deferred_groups"]), 0)

    def test_f02_rename_model_preserves_daily_cost_cap(self) -> None:
        from mica.knowledge import budgets

        with self.workspace.connection() as db:
            b_rev = budgets.record(db)["revision_id"]
        budgets.configure(self.workspace, {"revision_id": b_rev, "limits": {"cost": 0.01}})
        with self.workspace.connection() as db:
            self.assertAlmostEqual(budgets.read_cost_limit(db), 0.01, places=4)

        pool = self.settings.get_model_pool()
        self.settings.save_model_pool({
            "revision_id": pool["revision_id"],
            "active_model_uid": "m_rename",
            "models": [{
                "uid": "m_rename", "label": "Renamed Alias", "model_id": "gpt-4o-mini",
                "provider": "openai", "protocol": "openai",
                "base_url": "https://api.example.com/v1", "api_key_env": "OPENAI_API_KEY",
                "is_private_boundary": False, "max_output_tokens": 2048,
                "timeout_seconds": 60, "enabled": True,
            }],
        })
        with self.workspace.connection() as db:
            self.assertAlmostEqual(budgets.read_cost_limit(db), 0.01, places=4)

    def test_f03_swapped_numbers_and_conditions_rejected(self) -> None:
        from mica.knowledge.intelligence import _editorial_brief
        from mica.knowledge.reading_reports import _validate
        from mica.knowledge.source_excerpt import check_text_relations_against_quote
        from mica.knowledge.workspace import KINDS, WorkspaceError

        q_vocab = (
            "We trained on the standard WMT 2014 English-German dataset consisting of about 4.5 million sentence pairs. "
            "Sentences were encoded using byte-pair encoding, which has a shared source-target vocabulary of about 37000 tokens. "
            "For English-French, we used the significantly larger WMT 2014 English-French dataset consisting of 36M sentences "
            "and split tokens into a 32000 word-piece vocabulary."
        )
        swapped = "WMT 2014 English-German uses a 32,000-token vocabulary and English-French uses a 37,000 word-piece vocabulary."
        self.assertEqual(check_text_relations_against_quote(swapped, q_vocab), "contradiction")

        brief = _editorial_brief(
            {"title": "Attention Is All You Need", "summary": swapped, "topic": "NLP"},
            {"title": "Attention Is All You Need", "excerpt": q_vocab, "domain": "AI"},
            "en",
        )
        self.assertIsNotNone(brief)
        self.assertEqual(brief.language_mode, "source")

        q_bleu = (
            "On the WMT 2014 English-to-German translation task, the big transformer model achieves a BLEU score of 28.4. "
            "On the WMT 2014 English-to-French translation task, our big model achieves a BLEU score of 41.8."
        )
        bad_payload = {
            "language": "en",
            "thesis": {"text": "On the WMT 2014 English-to-French translation task, the big model achieves 28.4 BLEU.", "evidence": ["e1"]},
            "mechanism": [], "findings": [], "limits": [],
            "evidence": [{"id": "e1", "passage_id": "p1", "quote": q_bleu}],
            "coverage_note": "Read full section.",
        }
        with self.assertRaises(WorkspaceError):
            _validate(bad_payload, [{"id": "p1", "locator": "p1", "quote": q_bleu}], "en")

    def test_f04_f05_f15_inbox_crash_isolation_html_fulltext_and_pending_note(self) -> None:
        from mica.api.inbox import _extract_full_text_from_original
        import asyncio

        # F05: >12,000 字符 HTML 重提完整正文
        long_para = "asyncio task cancellation semantics and structured concurrency details. " * 220
        html_bytes = f"<html><body><article><h1>Asyncio</h1><p>{long_para}</p></article></body></html>".encode("utf-8")
        full = asyncio.run(_extract_full_text_from_original(html_bytes, "text/html", long_para[:12000]))
        self.assertGreater(len(full), 12000)

        # F04: 同 URL 两笔待办，第一笔已入库，第二笔 importing 崩溃后重启不得冒领第一笔 item_id
        url = "https://docs.python.org/3/library/asyncio-task.html"
        c1 = self.hub.store.upsert_mobile_inbox_link(
            url=url, raw_url=url, title_hint="Asyncio A", note="附言甲", channel_id="feishu", status="pending",
        )
        imp1 = self.workspace.import_item(
            filename="a.md", title="Asyncio A", domain="未分类", media_type="text/markdown",
            data=b"# A\n\nnote A", text="# A\n\nnote A",
            origin="signal_snapshot", origin_url=url, visibility="local_only",
        )
        self.hub.store.update_mobile_inbox_status(
            c1["id"], "imported",
            result={"ok": True, "clip_id": c1["id"], "destination": "library", "item_id": imp1["id"], "status": "imported"},
        )
        c2 = self.hub.store.upsert_mobile_inbox_link(
            url=url, raw_url=url, title_hint="Asyncio B", note="附言乙", channel_id="feishu", status="pending",
        )
        self.hub.store.claim_mobile_inbox_accept(c2["id"], destination="library")
        self.hub.store.recover_stale_mobile_inbox_imports(stale_seconds=0)
        with self.workspace.connection() as db:
            row2 = db.execute("SELECT status, result_json FROM mobile_inbox_items WHERE id=?", (c2["id"],)).fetchone()
        self.assertEqual(row2["status"], "pending")
        self.assertEqual(row2["result_json"], "")

    def test_f07_f09_web_nav_filter_and_empty_rss_zero_results(self) -> None:
        from mica.knowledge.sources import PublicFeedAdapter, _classify_collect_outcome, _extract_web_articles

        html = """<html><body>
          <a href="/topic/networking">Networking Topic Directory</a>
          <a href="/api/reference">Complete API Reference Guide</a>
          <a href="/posts/rust-async-2026">Deep Dive Into Rust Async Cancellation</a>
        </body></html>"""
        arts = _extract_web_articles(html, "https://example.org/")
        urls = [a["url"] for a in arts]
        self.assertEqual(urls, ["https://example.org/posts/rust-async-2026"])

        empty_rss = b'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>Empty</title></channel></rss>'
        parsed = PublicFeedAdapter.parse(empty_rss, "https://example.org/feed.xml")
        self.assertEqual(parsed, [])
        self.assertEqual(_classify_collect_outcome(None, None, len(parsed)), "zero_results")

    def test_f11_f14_f16_f17_title_suffix_weixin_empty_corrupt_png_and_atomic_connector(self) -> None:
        from mica.channels.plugins.weixin import renderer as wx_renderer
        from mica.channels.plugins.weixin.renderer import SignalCardView
        from mica.knowledge.briefing import _jaccard, _title_tokens
        from mica.knowledge.connectors import ConnectorStore
        from mica.knowledge.workspace import KINDS, WorkspaceError
        import os

        # F11: 剥离公共站点后缀后不同主题相似度低于 0.65
        t1 = _title_tokens("Installing Python Modules — Python 3.13.1 documentation")
        t2 = _title_tokens("Distributing Python Modules — Python 3.13.1 documentation")
        self.assertLess(_jaccard(t1, t2), 0.65)

        # F14: 微信三项摘要都空时给出缺省提示
        empty_view = SignalCardView(
            cluster_id="c1", candidate_id="cd1", title="Only Title", domain="AI",
            topic_branch="", latest_day="2026-12-10", score=7.5, tier="T1", depth=2,
            evidence_level="", is_exploration=False, summary="", core_claim="", core_result="",
            why_you="", metrics=[], source_title="Src", source_url="https://example.org/a",
            member_count=1, matched_probes=[], conflict_summary="", user_verdict="",
            kept=False, slot=1, has_pdf=False, can_read=False, llm_enabled=False,
        )
        self.assertIn("暂无摘要", wx_renderer.render_signal(empty_view))

        # F16: 截断的 25 字节 PNG 被 422 拒绝且不落盘
        out = self.workspace.create_output(kind=next(iter(KINDS)), title="Draft", source_id=None, request_id="req_f16", task_profile={"revision_id": "rev1", "profile": {"task_title": "Test", "goal": "G", "occupation": "Eng", "domains": ["AI"], "depth": "expert", "languages": ["zh"], "task_question": "Q", "private_constraints": ""}}, generated_body="# hi")
        with self.assertRaises(WorkspaceError) as ctx:
            self.workspace.save_figure(out["output"]["id"], filename="broken.png", data=b"\x89PNG\r\n\x1a\n" + b"\x00" * 17)
        self.assertEqual(ctx.exception.status, 422)
        self.assertEqual(list(self.workspace._figure_dir(out["output"]["id"]).glob("*.png")), [])

        # F17: 目录导入第二份不可读时整批中止返回 422，零部分入库
        connectors = ConnectorStore(self.workspace, None)
        connectors.open()
        with tempfile.TemporaryDirectory() as mdir:
            f1 = Path(mdir) / "one.md"
            f2 = Path(mdir) / "two.md"
            f1.write_text("# One\nbody 1", encoding="utf-8")
            f2.write_text("# Two\nbody 2", encoding="utf-8")
            conn = connectors.register(adapter="markdown", name="local-md", scope_ref=mdir)
            connectors.scan(conn["id"])
            run = connectors.import_dry_run(connector_id=conn["id"], domain="AI")
            os.chmod(f2, 0o000)
            try:
                before_cnt = len(self.workspace.list_items(query="", domain="", offset=0)["items"])
                with self.assertRaises(WorkspaceError) as c_err:
                    connectors.approve_import(run["id"], inventory_hash=run["inventory_hash"])
                self.assertEqual(c_err.exception.status, 422)
                self.assertEqual(len(self.workspace.list_items(query="", domain="", offset=0)["items"]), before_cnt)
            finally:
                os.chmod(f2, 0o644)

if __name__ == "__main__":
    unittest.main()


# ── Round-2 QA Re-Verification Regression Tests (7 items) ──

def test_m05_019_duplicate_sources_briefing_no_keyerror(tmp_path):
    """M05-019: 同稿双源（RFC Editor + HTTPWG）规则筛选后今日简报 API 返回 200（无 KeyError: age_hours），单卡且保留双出处。"""
    import os
    from datetime import datetime, timezone
    from unittest.mock import patch
    from starlette.testclient import TestClient
    from mica.main import create_app

    with patch.dict(os.environ, {"MICA_DATA_DIR": str(tmp_path)}):
        app = create_app()
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers={"Origin": "http://127.0.0.1"}) as client:
            st = app.state
            prof_saved = st.profiles.save(profile={
                "occupation": "协议工程师",
                "domains": ["网络协议"],
                "task_title": "HTTP 协议标准跟踪",
                "task_question": "跟踪 RFC 9110 与 HTTP 语义更新",
                "goal": "跟踪标准演进",
                "depth": "expert",
                "languages": ["zh", "en"],
                "private_constraints": "",
            })
            snap = st.profiles.review(revision_id=prof_saved['draft']['revision_id'])
            st.profiles.activate(revision_id=snap['draft']['revision_id'])
            s1 = st.sources.add(title="RFC Editor", domain="网络协议", url="https://www.rfc-editor.org/rfc/rfc9110.html", adapter="web")
            s2 = st.sources.add(title="HTTPWG", domain="网络协议", url="https://httpwg.org/specs/rfc9110.html", adapter="web")
            with st.workspace.connection(write=True) as db:
                db.execute("UPDATE feed_sources SET status='active' WHERE id IN (?, ?)", (s1["id"], s2["id"]))

            now_iso = datetime.now(timezone.utc).isoformat()
            saved_cids = []
            with st.workspace.connection(write=True) as db:
                for sid, url in [(s1["id"], "https://www.rfc-editor.org/rfc/rfc9110.html"), (s2["id"], "https://httpwg.org/specs/rfc9110.html")]:
                    entries, _, _ = st.sources._save_candidates(
                        db, sid,
                        [{
                            "title": "RFC 9110: HTTP Semantics",
                            "url": url,
                            "published_at": now_iso,
                            "version_tag": None,
                            "excerpt": "The Hypertext Transfer Protocol (HTTP) is a stateless application-level protocol for distributed, collaborative, hypertext information systems. RFC 9110 defines the overall architecture of HTTP, establishes common terminology, and defines aspects of the protocol that are shared by all versions, including methods, status codes, and header fields.",
                            "excerpt_kind": "rss",
                        }],
                        now_iso, 10,
                    )
                    saved_cids = [r["id"] for r in db.execute("SELECT id FROM feed_candidates").fetchall()]

            p_row = st.discovery._policy(); pol = {**p_row["value"], "revision_id": p_row["revision_id"]}; pol["screening"]["use_default_model"] = False; pol["screening"]["enabled"] = True; st.discovery.configure(pol)
            st.discovery.screen_due()
            with st.workspace.connection(write=True) as db:
                import json
                for r in db.execute("SELECT c.id, c.title, c.excerpt, c.material_revision FROM feed_candidates c LEFT JOIN discovery_screenings d ON d.candidate_id=c.id WHERE d.decision IS NULL OR d.decision!='filtered'").fetchall():
                    db.execute("INSERT OR REPLACE INTO discovery_screenings(candidate_id, decision, reason, model_uid, screened_at, material_revision, brief_json, score_json) VALUES (?, 'selected', 'rule', '', ?, ?, ?, ?)", (r["id"], now_iso, r["material_revision"], json.dumps({"title": r["title"], "summary": r["excerpt"][:200], "topic": "网络协议", "signal_type": "standard", "depth": 3, "relevance": 4.0, "novelty": 4.0, "metrics": [], "concepts": ["http", "rfc"], "evidence_level": "primary", "mode": "source"}), json.dumps({"relevance": 4.0, "novelty": 4.0, "depth": 3, "signal_type": "standard"})))

            st.briefing.build_due(force=True, synthesize=False)
            resp = client.get("/api/v1/briefing/today")
            assert resp.status_code == 200, resp.text
            data = resp.json()
            signals = data.get("signals") or []
            assert len(signals) == 1
            cid = signals[0]["id"]
            with st.workspace.connection() as db:
                member_rows = db.execute("SELECT candidate_id FROM signal_cluster_members WHERE cluster_id=?", (cid,)).fetchall()
            assert {r["candidate_id"] for r in member_rows} == set(saved_cids)

def test_m13_008_figure_upload_without_pillow(tmp_path, monkeypatch):
    """M13-008: 未安装 Pillow 时合法 PNG/GIF/SVG 上传成功，截断/损坏 PNG 稳定返回 422。"""
    import struct, sys, zlib
    from mica.knowledge.workspace import WorkspaceError, WorkspaceStore

    monkeypatch.setitem(sys.modules, "PIL", None)
    monkeypatch.setitem(sys.modules, "PIL.Image", None)

    ws = WorkspaceStore(tmp_path)
    ws.open()
    from mica.knowledge.workspace import KINDS
    out = ws.create_output(kind=next(iter(KINDS)), title="测试草稿", source_id=None, request_id="req_m13", task_profile={"revision_id": "rev1", "profile": {"task_title": "Test", "goal": "G", "occupation": "Eng", "domains": ["AI"], "depth": "expert", "languages": ["zh"], "task_question": "Q", "private_constraints": ""}}, generated_body="# hi")

    def _chunk(ctype: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", zlib.crc32(ctype + payload) & 0xFFFFFFFF)

    valid_png = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00"))
        + _chunk(b"IEND", b"")
    )
    saved = ws.save_figure(out["output"]["id"], filename="ok.png", data=valid_png)
    assert saved["name"] == "ok.png"
    assert saved["size"] == len(valid_png)

    # 截断 25 字节 PNG -> 422
    try:
        ws.save_figure(out["output"]["id"], filename="broken.png", data=valid_png[:25])
        assert False, "truncated png should raise 422"
    except WorkspaceError as exc:
        assert exc.status == 422

    # 篡改 CRC 的 PNG -> 422
    bad_crc = valid_png[:-1] + bytes([valid_png[-1] ^ 0xFF])
    try:
        ws.save_figure(out["output"]["id"], filename="badcrc.png", data=bad_crc)
        assert False, "corrupt crc png should raise 422"
    except WorkspaceError as exc:
        assert exc.status == 422


def test_m09_046_markdown_swapped_bleu_rejected():
    """M09-046: 伴读 Markdown 流式校验拦截互换后的德语 41.8 / 法语 28.4 BLEU。"""
    from mica.knowledge.reading_reports import _verify_markdown_evidence
    from mica.knowledge.workspace import WorkspaceError

    passage = {
        "id": "p3",
        "locator": "第 3 段 · 行 10-15",
        "quote": (
            "Our model achieves 28.4 BLEU on the WMT 2014 English-to-German translation task, "
            "improving over the existing best results, including ensembles, by over 2 BLEU. "
            "On the WMT 2014 English-to-French translation task, our model establishes a new "
            "single-model state-of-the-art BLEU score of 41.8 after training for 3.5 days on eight GPUs."
        ),
    }
    good_md = (
        "## 核心论点\n"
        "- Transformer 在 WMT 2014 德语翻译上取得 28.4 BLEU，法语翻译上取得 41.8 BLEU [p3]\n"
        "> Our model achieves 28.4 BLEU on the WMT 2014 English-to-German translation task, improving over the existing best results, including ensembles, by over 2 BLEU. [p3]\n\n"
        "## 方法\n完全基于注意力机制。\n\n"
        "## 关键结果\n- 德语 28.4 BLEU、法语 41.8 BLEU [p3]\n\n"
        "## 局限\n需要大量并行语料。\n\n"
        "## 启发\n可替代 RNN。\n"
    )
    ev = _verify_markdown_evidence(good_md, [passage], doc_kind="paper", had_verified=True)
    assert len(ev) >= 1

    bad_md = good_md.replace("德语翻译上取得 28.4 BLEU，法语翻译上取得 41.8 BLEU", "德语翻译上取得 41.8 BLEU，法语翻译上取得 28.4 BLEU")
    try:
        _verify_markdown_evidence(bad_md, [passage], doc_kind="paper", had_verified=True)
        assert False, "swapped BLEU in markdown reading report must be rejected"
    except WorkspaceError as exc:
        assert exc.status == 502


def test_m05_018_discovery_swapped_vocab_blocked():
    """M05-018: 发现输出层拦截互换的 EN-DE 32,000 / EN-FR 37,000 词表指标与摘要。"""
    from mica.knowledge.intelligence import _editorial_brief

    excerpt = (
        "For WMT 2014 English-to-German, the sentences were encoded using byte-pair encoding, "
        "which has a shared source-target vocabulary of about 37000 tokens. "
        "For English-to-French, we used a significantly larger dataset and a 32000 word-piece vocabulary."
    )
    material = {"title": "Attention Is All You Need", "excerpt": excerpt, "domain": "AI"}
    swapped = {
        "title": "Transformer 词表配置",
        "summary": "论文在 EN-DE 32,000 / EN-FR 37,000 词表规模下训练模型。",
        "topic": "AI",
        "metrics": ["EN-DE 32,000", "EN-FR 37,000"],
        "evidence_level": "primary",
    }
    brief = _editorial_brief(swapped, material, "zh-CN")
    # 摘要应回退为原文（不再含互换文本），且互换的 metrics 被剔除
    assert brief is not None
    assert "EN-DE 32,000" not in brief.summary
    assert "EN-DE 32,000" not in brief.metrics
    assert "EN-FR 37,000" not in brief.metrics


def test_m06_022_ungrounded_lstm_baseline_rejected():
    """M06-022: 原文为 'existing best results' 时，替换为未指明的 LSTM 基线必须被拦截。"""
    from mica.knowledge.source_excerpt import check_text_relations_against_quote, is_verified_claim_record

    quote = (
        "Our model achieves 28.4 BLEU on the WMT 2014 English-to-German translation task, "
        "improving over the existing best results, including ensembles, by over 2 BLEU."
    )
    assert check_text_relations_against_quote(
        "在 WMT 2014 英德任务上达到 28.4 BLEU，较 LSTM 基线提升超过 2 BLEU", quote
    ) == "contradiction"
    assert check_text_relations_against_quote(
        "Achieves 28.4 BLEU on WMT 2014 English-to-German, improving over LSTM by over 2 BLEU.", quote
    ) == "contradiction"
    assert check_text_relations_against_quote(
        "在 WMT 2014 英德任务上达到 28.4 BLEU，较已有最佳结果提升超过 2 BLEU", quote
    ) != "contradiction"
    assert not is_verified_claim_record({
        "metric": "BLEU", "value": "28.4 BLEU", "baseline": "LSTM", "verbatim_quote": quote,
    })


def test_m04_005_web_extractor_filters_pep_nav_and_utility_links():
    """M04-005: 默认网页索引过滤 Sphinx/PEP 导航栏、侧边栏与工具/索引链接。"""
    from mica.knowledge.sources import _extract_web_articles

    html = """
    <html><body>
      <div role="navigation"><a href="/pep-0000/">PEP 0 Index of Python Enhancement Proposals</a></div>
      <div class="sidebar-drawer"><a href="/numerical/">Numerical Index of Python PEPs</a></div>
      <div class="toc-drawer"><a href="/topic/typing/">Typing Topic Index Overview</a></div>
      <main>
        <a href="/peps.rss">RSS Feed for All Python PEPs</a>
        <a href="/pep-0000/">PEP 0 — Master Index of PEPs</a>
        <a href="/pep-0750/">PEP 750 – Template Strings in Python</a>
        <a href="/pep-0751/">PEP 751 – A file format to record Python dependencies</a>
        <a href="/pep-0758/">PEP 758 – Allow except and except* expressions without parentheses</a>
      </main>
    </body></html>
    """
    arts = _extract_web_articles(html, "https://peps.python.org/")
    urls = [a["url"] for a in arts]
    assert urls == [
        "https://peps.python.org/pep-0750/",
        "https://peps.python.org/pep-0751/",
        "https://peps.python.org/pep-0758/",
    ]


def test_m04_008_empty_rss_outcome_zero_results(tmp_path):
    """M04-008: 合法空 RSS 在试采与常规采集下均准确记录 outcome == 'zero_results'。"""
    from mica.knowledge.sources import PublicFeedAdapter, SourceStore
    from mica.knowledge.workspace import WorkspaceStore

    class _EmptyRssAdapter(PublicFeedAdapter):
        def fetch(self, url: str):
            body = b'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>Empty</title></channel></rss>'
            return self.parse(body, url, allow_empty=True)

    from mica.knowledge.profile import ProfileStore
    ws = WorkspaceStore(tmp_path)
    ws.open()
    ProfileStore(ws.connection).open()
    sources = SourceStore(ws, adapter=_EmptyRssAdapter())
    sources.open()
    src = sources.add(title="Empty Feed", domain="AI", url="https://example.com/empty.xml", adapter="rss")

    r_sample = sources.collect(src["id"], sample=True)
    assert r_sample["outcome"] == "zero_results"

    with ws.connection(write=True) as db:
        db.execute("UPDATE feed_sources SET status='active' WHERE id=?", (src["id"],))
    r_collect = sources.collect(src["id"], sample=False)
    assert r_collect["outcome"] == "zero_results"


def test_report_card_title_extraction_and_guardrails():
    """从伴读报告（文档元信息头或 H1）提取真实标题，过滤占位/链接/正文二级标题。"""
    from mica.knowledge.reading_reports import report_card_title

    md1 = (
        "文档元信息头：\n"
        "- 标题（原文标题 + 中文参考译名）：DeepSeek-R1: Reasoning in LLMs（深度求索 R1）\n"
        "- 信源与时间：公众号 2026-01\n\n"
        "## 1. 核心事实与量化基线\n- 标题：正文里不该被抓取的行\n"
    )
    assert report_card_title(md1) == "DeepSeek-R1: Reasoning in LLMs（深度求索 R1）"

    md2 = "# 文档元信息头\n- **标题：** 1.6T 光互连演进分析 [p1]\n\n## 1. 核心论点\n内容"
    assert report_card_title(md2) == "1.6T 光互连演进分析"

    md3 = "# 独立一级标题的伴读结果\n\n## 1. 核心论点\n内容"
    assert report_card_title(md3) == "独立一级标题的伴读结果"

    assert report_card_title("- 标题：原文未提供\n\n## 1. 核心论点\n内容") == ""
    assert report_card_title("- 标题：https://mp.weixin.qq.com/s/abc\n\n## 1. 核心论点\n内容") == ""
    assert report_card_title("## 1. 核心论点\n- 标题：仅在正文中出现") == ""


def test_mobile_clip_title_backfill_and_hydrate_after_reading(tmp_path):
    """来自手机的占位/链接标题：未伴读时保持原样；伴读（外部/内置）后在发现页立即显示伴读标题，且不覆盖已有真实标题。"""
    import os
    from types import SimpleNamespace
    from starlette.testclient import TestClient
    from mica.api.reading_reports import attach_card_claims
    from mica.channels.ingest import _upsert_feed_candidate
    from mica.main import create_app

    with patch.dict(os.environ, {"MICA_DATA_DIR": str(tmp_path / "ws")}), TestClient(create_app()) as client:
        _run_mobile_clip_title_assertions(client.app.state, attach_card_claims, _upsert_feed_candidate)


def _run_mobile_clip_title_assertions(app_state, attach_card_claims, _upsert_feed_candidate):
    from types import SimpleNamespace
    ws = app_state.workspace
    briefing = app_state.briefing
    rs = app_state.reading_sources

    # 1. 手机投喂的受限微信链接：标题为原始 URL（未伴读前保持原样）
    url1 = "https://mp.weixin.qq.com/s/mobile_no_title_001"
    cid1, _ = _upsert_feed_candidate(ws, url=url1, title=url1, excerpt="来自微信投喂（待打开伴读取回原文）")
    cluster_id1 = briefing.promote_candidate_to_signal(cid1)
    assert cluster_id1

    state = SimpleNamespace(workspace=ws, reading_sources=rs)
    before_card = {"id": cluster_id1, "title": url1, "members": [{"candidate_id": cid1, "is_primary": 1}]}
    attach_card_claims(state, [before_card])
    assert before_card["title"] == url1

    # 2. 外部伴读导入结果后：持久化回填 feed_candidates 与 signal_clusters 标题
    ext_rev = rs.external_report("candidate", cid1)["external_revision"]
    ext_md = (
        "文档元信息头：\n"
        "- **标题**：Co-Packaged Optics 1.6T 商业化拐点深度拆解\n"
        "- 信源与时间：公众号 2026-05\n\n"
        "## 1. 核心论点\n- CPO 在 1.6T 时代显著降低互连功耗。\n"
    )
    rs.save_external_report("candidate", cid1, revision=ext_rev, markdown=ext_md)

    with ws.connection() as db:
        assert db.execute("SELECT title FROM feed_candidates WHERE id=?", (cid1,)).fetchone()["title"] == "Co-Packaged Optics 1.6T 商业化拐点深度拆解"
        assert db.execute("SELECT title FROM signal_clusters WHERE id=?", (cluster_id1,)).fetchone()["title"] == "Co-Packaged Optics 1.6T 商业化拐点深度拆解"

    # 3. 历史已伴读数据（模拟旧库中 signal_clusters.title 仍是占位符"手机投喂"）：读取发现页时实时水合出标题
    stale_card = {
        "id": cluster_id1,
        "title": "手机投喂",
        "brief": {"title": url1},
        "members": [{"candidate_id": cid1, "is_primary": 1}],
    }
    attach_card_claims(state, [stale_card])
    assert stale_card["title"] == "Co-Packaged Optics 1.6T 商业化拐点深度拆解"
    assert stale_card["brief"]["title"] == "Co-Packaged Optics 1.6T 商业化拐点深度拆解"
    assert stale_card["reading_claim"]["title"] == "Co-Packaged Optics 1.6T 商业化拐点深度拆解"

    # 4. 内置伴读完成回调 backfill_candidate_title：更新占位标题，但绝不覆盖已有真实标题
    url2 = "https://mp.weixin.qq.com/s/mobile_builtin_002"
    cid2, _ = _upsert_feed_candidate(ws, url=url2, title="微信公众号文章", excerpt="摘要")
    cluster_id2 = briefing.promote_candidate_to_signal(cid2)
    rs.backfill_candidate_title(cid2, "- 标题：新一代交换芯片拥塞控制实测\n\n## 1. 核心论点\n内容")
    with ws.connection() as db:
        assert db.execute("SELECT title FROM feed_candidates WHERE id=?", (cid2,)).fetchone()["title"] == "新一代交换芯片拥塞控制实测"
        assert db.execute("SELECT title FROM signal_clusters WHERE id=?", (cluster_id2,)).fetchone()["title"] == "新一代交换芯片拥塞控制实测"

    # 5. 编辑外部伴读报告修正标题：应同步更新候选与精选信号，不被首次推断标题锁死
    ext_updated_at = rs.external_report("candidate", cid1)["external_report"]["updated_at"]
    edited_md = ext_md.replace("Co-Packaged Optics 1.6T 商业化拐点深度拆解", "1.6T 共封装光学（CPO）商业化拐点修正标题")
    rs.edit_report("candidate", cid1, kind="external", revision=ext_rev, version=ext_updated_at, markdown=edited_md)
    with ws.connection() as db:
        assert db.execute("SELECT title FROM feed_candidates WHERE id=?", (cid1,)).fetchone()["title"] == "1.6T 共封装光学（CPO）商业化拐点修正标题"
        assert db.execute("SELECT title FROM signal_clusters WHERE id=?", (cluster_id1,)).fetchone()["title"] == "1.6T 共封装光学（CPO）商业化拐点修正标题"

    # 6. 重新取回带真实网页标题的原网页（capture with page_title）：应纠正伴读推断标题并锁定为原文权威标题
    cand2 = rs.candidate(cid2)
    rs.capture(cand2, "完整原文正文内容" * 30, force=True, page_title="原网页权威标题：交换芯片拥塞控制论文")
    with ws.connection() as db:
        row2 = db.execute("SELECT title, title_origin FROM feed_candidates WHERE id=?", (cid2,)).fetchone()
        assert row2["title"] == "原网页权威标题：交换芯片拥塞控制论文"
        assert row2["title_origin"] == "source_page"
        assert db.execute("SELECT title FROM signal_clusters WHERE id=?", (cluster_id2,)).fetchone()["title"] == "原网页权威标题：交换芯片拥塞控制论文"

    # 锁定为原文权威标题后，后续伴读推断不应再覆盖
    rs.backfill_candidate_title(cid2, "- 标题：另一个不该覆盖原真实标题的新标题\n\n## 1. 核心论点\n内容")
    with ws.connection() as db:
        assert db.execute("SELECT title FROM signal_clusters WHERE id=?", (cluster_id2,)).fetchone()["title"] == "原网页权威标题：交换芯片拥塞控制论文"


def test_m09_046_english_pdf_glued_hyphen_and_shared_subject():
    """M09-046：PDF 断行粘连（如 Englishto-German）及同主语复述的正确英文伴读应放行，中英文数值互换仍拦截。"""
    from mica.knowledge.source_excerpt import check_text_relations_against_quote

    quote = (
        "On the WMT 2014 Englishto-German translation task, the big transformer model "
        "(Transformer (big)) in Table 2 outperforms the best previously reported models "
        "including ensembles by more than 2.0 BLEU, establishing a new state-of-the-art "
        "BLEU score of 28.4. On the WMT 2014 English-to-French translation task, our model "
        "establishes a new single-model state-of-the-art BLEU score of 41.8 after training "
        "for 3.5 days on eight GPUs."
    )
    for ok_text in (
        "On WMT 2014 English-to-German: 28.4 BLEU; English-to-French: 41.8 BLEU.",
        "WMT 2014 English–German reaches 28.4 BLEU and English–French reaches 41.8 BLEU.",
        "Transformer achieves 28.4 BLEU on WMT 2014 English-to-German and 41.8 BLEU on WMT 2014 English-to-French.",
        "On WMT 2014 English-to-German, Transformer achieves 28.4 BLEU. On WMT 2014 English-to-French, Transformer achieves 41.8 BLEU.",
        "On WMT 2014 English-to-German translation, the big Transformer achieves 28.4 BLEU.",
        "On the WMT 2014 English-to-French translation task, the Transformer establishes a new single-model BLEU score of 41.8.",
        "The Transformer achieves 28.4 BLEU on WMT 2014 English-to-German and establishes a new single-model BLEU score of 41.8 on English-to-French.",
        "On WMT 2014 English-to-German, our model achieves 28.4 BLEU.",
        "在 WMT 2014 英德翻译任务上达到 28.4 BLEU，在英法翻译任务上达到 41.8 BLEU。",
    ):
        assert check_text_relations_against_quote(ok_text, quote) == "ok", ok_text

    # 两个不同模型（非 our model 回指）互换分数仍必须拦截
    two_model_q = "On WMT 2014 English-to-German, ConvS2S achieves 25.16 BLEU. On WMT 2014 English-to-German, ByteNet achieves 23.75 BLEU."
    assert check_text_relations_against_quote("ConvS2S achieves 23.75 BLEU.", two_model_q) == "contradiction"

    for bad_text in (
        "On WMT 2014 English-to-German translation, the model achieves 41.8 BLEU, and on English-to-French it achieves 28.4 BLEU.",
        "在 WMT 2014 英德翻译任务上达到 41.8 BLEU，在英法翻译任务上达到 28.4 BLEU。",
    ):
        assert check_text_relations_against_quote(bad_text, quote) == "contradiction", bad_text


def test_m04_005_tabular_index_prioritizes_table_rows_over_intro_links():
    """M04-005：类似 PEP 索引页的批量数据表目录，默认采集优先提取表格条目而非导语/专题导航链接。"""
    from mica.knowledge.sources import _extract_web_articles

    rows = "".join(
        f'<tr><td>{i}</td><td><a href="pep-{i:04d}/">Python Enhancement Proposal Number {i}</a></td></tr>'
        for i in range(1, 10)
    )
    html = f"""
    <html><body>
      <section id="topics">
        <p>PEPs are also <a href="topic/">indexed by topic</a>.</p>
        <ul><li><a href="topic/governance/">Governance PEPs</a></li></ul>
      </section>
      <section id="api"><p>Details <a href="api/">Read more here</a>.</p></section>
      <section id="numerical"><p>See <a href="numerical/">numerical index</a>.</p></section>
      <table><tbody>{rows}</tbody></table>
    </body></html>
    """
    entries = _extract_web_articles(html, "https://peps.python.org/")
    urls = [e["url"] for e in entries]
    assert len(urls) >= 9
    assert all("/pep-" in u for u in urls[:9]), urls


def test_repro_1_english_reading_anaphora_across_gap_sentence():
    """复现单 1：原文先介绍 Transformer，隔了一句，结果句用 Our model，英文伴读应放行且数值对调仍拦。"""
    from mica.knowledge.source_excerpt import check_text_relations_against_quote

    abstract = (
        "We propose a new simple network architecture, the Transformer, based solely on attention mechanisms, "
        "dispensing with recurrence and convolutions entirely. "
        "Experiments on two machine translation tasks show these models to be superior in quality while being "
        "more parallelizable and requiring significantly less time to train. "
        "Our model achieves 28.4 BLEU on the WMT 2014 Englishto-German translation task, improving over the "
        "existing best results, including ensembles, by over 2 BLEU. "
        "On the WMT 2014 English-to-French translation task, our model establishes a new single-model "
        "state-of-the-art BLEU score of 41.8 after training for 3.5 days on eight GPUs."
    )
    assert check_text_relations_against_quote(
        "On the WMT 2014 English-to-German translation task, Transformer scored 28.4 BLEU.", abstract
    ) == "ok"
    assert check_text_relations_against_quote(
        "On the WMT 2014 English-to-French translation task, Transformer achieved 41.8 BLEU.", abstract
    ) == "ok"
    assert check_text_relations_against_quote(
        "On the WMT 2014 English-to-German translation task, Transformer scored 41.8 BLEU.", abstract
    ) == "contradiction"


def test_repro_2_and_3_workspace_preserves_source_title_and_legacy_refetch_upgrades(tmp_path):
    """复现单 2 & 3：真实来源题名不被伴读工作台报告标题盖掉；旧库升级后重抓原网页能纠正旧推断标题。"""
    import os
    from starlette.testclient import TestClient
    from mica.api.reading_reports import _workspace_state
    from mica.channels.ingest import _upsert_feed_candidate
    from mica.main import create_app

    with patch.dict(os.environ, {"MICA_DATA_DIR": str(tmp_path / "ws")}), TestClient(create_app()) as client:
        st = client.app.state
        ws, rs, briefing = st.workspace, st.reading_sources, st.briefing

        # 复现单 2：真实来源题名 "Coroutines and Tasks"，外部报告题名 "Python Documentation"
        cid_real, _ = _upsert_feed_candidate(
            ws, url="https://docs.python.org/3/library/asyncio-task.html",
            title="Coroutines and Tasks", excerpt="Asyncio coroutines documentation",
        )
        briefing.promote_candidate_to_signal(cid_real)
        rev_real = rs.external_report("candidate", cid_real)["external_revision"]
        rs.save_external_report(
            "candidate", cid_real, revision=rev_real,
            markdown="文档元信息头：\n- 标题：Python Documentation\n\n## 1. 核心论点\n异步任务说明。\n",
        )
        ws_payload, _ = _workspace_state(st, "candidate", cid_real)
        assert ws_payload["title"] == "Coroutines and Tasks"

        # 复现单 3：模拟补丁(3)旧库升级场景（title 已被旧版回填为 "Python Documentation"，但 title_origin=''）
        cid_leg, _ = _upsert_feed_candidate(
            ws, url="https://docs.python.org/3/library/asyncio-stream.html",
            title="Python Documentation", excerpt="待取回原文",
        )
        cl_leg = briefing.promote_candidate_to_signal(cid_leg)
        rev_leg = rs.external_report("candidate", cid_leg)["external_revision"]
        rs.save_external_report(
            "candidate", cid_leg, revision=rev_leg,
            markdown="文档元信息头：\n- 标题：Python Documentation\n\n## 1. 核心论点\n流接口说明。\n",
        )
        with ws.connection(write=True) as db:
            db.execute("UPDATE feed_candidates SET title_origin='' WHERE id=?", (cid_leg,))

        # 执行「重新抓取」并带回真实网页标题 "Streams"
        rs.capture(rs.candidate(cid_leg), "Streams are high-level async/await-ready primitives." * 10, force=True, page_title="Streams")
        with ws.connection() as db:
            row = db.execute("SELECT title, title_origin FROM feed_candidates WHERE id=?", (cid_leg,)).fetchone()
            assert row["title"] == "Streams"
            assert row["title_origin"] == "source_page"
            assert db.execute("SELECT title FROM signal_clusters WHERE id=?", (cl_leg,)).fetchone()["title"] == "Streams"
