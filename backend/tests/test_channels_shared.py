"""公共通道底座（cards.py / base.py）与企业微信 / 钉钉插件单元测试。"""

from __future__ import annotations

import asyncio
import json
import threading
import unittest
from dataclasses import replace
from typing import Any
from unittest.mock import MagicMock, patch

from mica.channels.base import AsyncLoopRunner, BaseChannelPlugin
from mica.channels.cards import (
    build_clip_receipt_card,
    build_signal_card,
    decode_action_key,
    encode_action_key,
    render_card_markdown,
    render_card_plain_text,
)
from mica.channels.intent import classify_intent
from mica.channels.plugins.dingtalk import DingtalkPlugin
from mica.channels.plugins.wecom import WecomPlugin
from mica.channels.plugins.wecom.plugin import _card_to_wecom_template
from mica.channels.protocol import (
    ActionResult,
    BriefingHeaderView,
    ChannelCapabilities,
    ChannelManifest,
    ClipReceiptView,
    FeedNavView,
    HelpView,
    InboundAction,
    InboundMessage,
    InboxItemView,
    ReadingReportView,
    SignalCardView,
)
from mica.channels.registry import discover_plugins
from mica.knowledge.workspace import WorkspaceError


class _DummyRuntime:
    def __init__(self, cfg: dict[str, Any] | None = None, secrets: dict[str, str] | None = None) -> None:
        self.cfg: dict[str, Any] = dict(cfg or {"allowed_peers": []})
        self.secrets: dict[str, str] = dict(secrets or {})
        self.messages: list[InboundMessage] = []
        self.actions: list[InboundAction] = []
        self.action_result: ActionResult = ActionResult("success", "ok")

    def get_config(self, channel_id: str) -> dict[str, Any]:
        return dict(self.cfg)

    def get_secret(self, channel_id: str, field_name: str) -> str:
        return self.secrets.get(field_name, "")

    def save_config_raw(self, channel_id: str, config: dict[str, Any]) -> None:
        self.cfg = dict(config)

    def save_secret(self, channel_id: str, field_name: str, value: str) -> None:
        self.secrets[field_name] = value

    def allow_peer(self, channel_id: str, peer_id: str) -> dict[str, Any]:
        peers = [p for p in self.cfg.get("allowed_peers") or [] if p != peer_id]
        peers.append(peer_id)
        self.cfg = {**self.cfg, "allowed_peers": peers}
        return {"config": dict(self.cfg)}

    def on_message(self, msg: InboundMessage) -> None:
        self.messages.append(msg)

    def on_action(self, act: InboundAction) -> ActionResult:
        self.actions.append(act)
        return self.action_result

    def set_connection_state(self, channel_id: str, *, connected: bool, error: str = "") -> None:
        pass


class _MarkdownStubPlugin(BaseChannelPlugin):
    manifest = ChannelManifest(
        id="stub_md",
        name="StubMD",
        description="test",
        peer_label="user_id",
        capabilities=ChannelCapabilities(interactive_cards=False),
        config_schema=(),
    )
    card_format = "markdown"

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[tuple[str, str, str]] = []

    def send_text(self, peer_id: str, text: str, *, reply_to: str = "") -> str:
        self.sent.append((peer_id, text, reply_to))
        return f"m_{len(self.sent)}"


def _fake_stream(body: bytes) -> MagicMock:
    """替代 httpx.Client.stream：下载走流式限长读取，桩只需 status_code/headers/iter_bytes。"""
    resp = MagicMock(status_code=200, headers={})
    resp.iter_bytes.return_value = iter([body])
    ctx = MagicMock()
    ctx.__enter__.return_value = resp
    return ctx


class _FakeWs:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send(self, payload: str) -> None:
        self.sent.append(json.loads(payload))


def _sample_signal() -> SignalCardView:
    return SignalCardView(
        cluster_id="cl1", candidate_id="c1", title="102.4T 交换芯片", domain="网络芯片",
        topic_branch="CPO", latest_day="2026-12-12", tier="T0", depth=2, score=8.8,
        is_exploration=False, evidence_level="primary", source_title="IEEE",
        source_url="https://example.com/102t", member_count=2, core_claim="功耗降 35%",
        summary="", metrics=[], core_result="", why_you="匹配核心赛道", matched_probes=["CPO"],
        conflict_summary="", user_verdict="", kept=False, slot=1, has_pdf=True, can_read=True, llm_enabled=True,
    )


class SharedChannelBaseTests(unittest.TestCase):
    def test_discover_plugins_includes_all_four_builtin_channels(self) -> None:
        plugins = discover_plugins()
        self.assertTrue({"feishu", "weixin", "wecom", "dingtalk"}.issubset(plugins.keys()))

    def test_action_key_codec_round_trip(self) -> None:
        payloads = [
            {"action": "feedback", "cluster_id": "cl_1", "verdict": "high_value"},
            {"action": "restore", "cluster_id": "cl_1", "verdict": "irrelevant"},
            {"action": "keep", "cluster_id": "cl_2"},
            {"action": "send_pdf", "cluster_id": "cl_2", "candidate_id": "cd_9"},
            {"action": "read", "cluster_id": "cl_3", "candidate_id": "cd_8"},
            {"action": "signal_detail", "cluster_id": "cl_4"},
            {"action": "snooze", "item_ref": "it_7"},
            {"action": "undo_clip", "clip_id": "cp_1", "candidate_id": "cd_1"},
            {"action": "cmd", "cmd": "inbox"},
            {"action": "feed", "scope": "radar", "domain": "AI", "unrated_only": True, "offset": 5},
        ]
        for p in payloads:
            key = encode_action_key(p)
            self.assertLessEqual(len(key.encode("utf-8")), 64)
            act, decoded = decode_action_key(key)
            self.assertEqual(act, p["action"])
            self.assertEqual(decoded, p)

    def test_signal_card_rating_dropdown_falls_back_to_buttons(self) -> None:
        # 企微不渲染下拉：评价退回三档按钮，已选档位带 ✓ 且动作变为撤销
        rated = _card_to_wecom_template(build_signal_card(replace(_sample_signal(), user_verdict="useful")), task_id="t")
        self.assertEqual([b["text"] for b in rated["button_list"]],
                         ["高价值", "✓ 有用", "没用", "入库", "发 PDF", "精读"])
        self.assertEqual(decode_action_key(rated["button_list"][1]["key"]),
                         ("restore", {"action": "restore", "cluster_id": "cl1", "verdict": "useful"}))
        self.assertEqual(classify_intent("1 没用", []), ("slot_feedback", {"slot": 1, "verdict": "irrelevant"}))

    def test_markdown_and_plain_renderers_cover_all_views(self) -> None:
        sig = _sample_signal()
        plugin = _MarkdownStubPlugin()
        plugin.render_and_send_briefing(
            "u1",
            BriefingHeaderView("2026-12-12", "今日聚焦", {"AI": 3}, 12, 75, 3, 3, "反思 5 条"),
        )
        plugin.render_and_send_signal("u1", sig)
        plugin.render_and_send_nav("u1", FeedNavView("radar", "AI", True, 0, 1, 5, ["AI"], [sig]))
        plugin.render_and_send_report("u1", ReadingReportView("c1", "精读标题", "AI", "## 要点\n正文", "https://example.com/102t", slot=1, part=1, parts_total=1, llm_enabled=True))
        plugin.render_and_send_inbox("u1", InboxItemView("it1", "source", "LOW", False, "审阅源", "是否启用", "匹配度高", False, slot=1))
        plugin.render_and_send_clip_receipt("u1", ClipReceiptView("pdf", "Paper", "已下载", "https://example.com/p.pdf", candidate_id="c1", has_pdf=True))
        plugin.render_and_send_help("u1", HelpView("钉钉", "userid", interactive_cards=False, llm_enabled=True))

        self.assertEqual(len(plugin.sent), 7)
        self.assertIn("### 📰 Mica 今日简报", plugin.sent[0][1])
        self.assertIn("**核心结论**：功耗降 35%", plugin.sent[1][1])
        self.assertIn("操作：回复「1 高价值 / 有用 / 没用 / 入库 / 精读 / 追问问题」", plugin.sent[1][1])
        self.assertIn("手机投喂 · Paper", plugin.sent[5][1])

        plain = render_card_plain_text(build_signal_card(sig))
        self.assertNotIn("**", plain)
        self.assertIn("核心结论：功耗降 35%", plain)
        md = render_card_markdown(build_clip_receipt_card(ClipReceiptView("feed", "Link", "已入队")))
        self.assertIn("### 手机投喂 · Link", md)

    def test_base_plugin_auto_bind_and_bootstrap_credentials(self) -> None:
        rt = _DummyRuntime()
        plugin = _MarkdownStubPlugin()
        plugin.bind(rt)

        peers = plugin._save_bootstrapped_credentials(
            secret_field="app_secret",
            secret_value="sec_1",
            config_patch={"app_id": "app_1", "enabled": True},
        )
        self.assertEqual(peers, [])
        self.assertTrue(plugin._auto_bind_active())
        self.assertEqual(rt.secrets["app_secret"], "sec_1")

        self.assertTrue(plugin._consume_auto_bind("user_abc"))
        self.assertEqual(rt.cfg["allowed_peers"], ["user_abc"])
        self.assertFalse(plugin._auto_bind_active())
        self.assertFalse(plugin._consume_auto_bind("user_other"))
        self.assertEqual(rt.cfg["allowed_peers"], ["user_abc"])

    def test_async_loop_runner_start_and_graceful_stop(self) -> None:
        runner = AsyncLoopRunner("test-channel-loop")
        started = threading.Event()
        cleaned = threading.Event()

        def _target(loop: asyncio.AbstractEventLoop) -> None:
            started.set()
            loop.run_forever()

        async def _cleanup() -> None:
            cleaned.set()

        self.assertTrue(runner.start(_target, before_stop=_cleanup))
        self.assertTrue(started.wait(timeout=2.0))
        self.assertTrue(runner.running)
        runner.stop(timeout=2.0)
        self.assertTrue(cleaned.is_set())
        self.assertFalse(runner.running)

    def test_wecom_plugin_cards_callbacks_and_validation(self) -> None:
        plugin = WecomPlugin()
        rt = _DummyRuntime(
            cfg={"enabled": True, "bot_id": "bot_1", "allowed_peers": ["zhangsan"]},
            secrets={"bot_secret": "sec_wx"},
        )
        plugin.bind(rt)

        # Config guardrails
        with self.assertRaises(WorkspaceError):
            plugin.validate_config({"enabled": True, "bot_id": "", "allowed_peers": ["u1"]}, {"bot_secret": "s"})
        plugin.validate_config({"enabled": True, "bot_id": "b1", "allowed_peers": []}, {"bot_secret": "s"})
        self.assertTrue(plugin._auto_bind_active())
        plugin._auto_bind_until = 0.0
        plugin.validate_config({"enabled": True, "bot_id": "b1", "allowed_peers": ["u1"]}, {"bot_secret": "s"})

        # CardDoc → WeCom template_card
        sig = _sample_signal()
        tpl = _card_to_wecom_template(build_signal_card(sig), task_id="task_99")
        self.assertEqual(tpl["card_type"], "button_interaction")
        self.assertEqual(tpl["task_id"], "task_99")
        # 六个按钮（评价三档 + 入库 + 发 PDF + 精读）正好是企微模板卡片上限，一个都不能被截掉
        self.assertEqual([b["text"] for b in tpl["button_list"]], ["高价值", "有用", "没用", "入库", "发 PDF", "精读"])

        # Inbound DM message + template_card_event in-place update
        ws = _FakeWs()
        rt.action_result = ActionResult("success", "已标记", updated_view=sig)
        asyncio.run(
            plugin._on_ws_frame(
                ws,
                {
                    "cmd": "aibot_msg_callback",
                    "headers": {"req_id": "r1"},
                    "body": {
                        "msgid": "m1",
                        "chattype": "single",
                        "from": {"userid": "zhangsan"},
                        "msgtype": "text",
                        "text": {"content": "看看 https://arxiv.org/abs/2501.00001"},
                    },
                },
            )
        )
        self.assertEqual(len(rt.messages), 1)
        self.assertEqual(rt.messages[0].chat_type, "dm")
        self.assertEqual(rt.messages[0].urls, ["https://arxiv.org/abs/2501.00001"])

        asyncio.run(
            plugin._on_ws_frame(
                ws,
                {
                    "cmd": "aibot_event_callback",
                    "headers": {"req_id": "req_card_1"},
                    "body": {
                        "from": {"userid": "zhangsan"},
                        "event": {
                            "eventtype": "template_card_event",
                            "template_card_event": {
                                "event_key": encode_action_key({"action": "keep", "cluster_id": "cl1"}),
                                "task_id": "task_99",
                            },
                        },
                    },
                },
            )
        )
        self.assertEqual(len(rt.actions), 1)
        self.assertEqual(rt.actions[0].action, "keep")
        self.assertEqual(ws.sent[-1]["cmd"], "aibot_respond_update_msg")
        self.assertEqual(ws.sent[-1]["headers"]["req_id"], "req_card_1")
        self.assertEqual(ws.sent[-1]["body"]["template_card"]["task_id"], "task_99")

    def test_dingtalk_plugin_stream_frames_and_markdown_send(self) -> None:
        plugin = DingtalkPlugin()
        rt = _DummyRuntime(
            cfg={"enabled": True, "client_id": "ding_app", "robot_code": "", "allowed_peers": ["staff_1"]},
            secrets={"client_secret": "ding_sec"},
        )
        plugin.bind(rt)

        # Config guardrails
        with self.assertRaises(WorkspaceError):
            plugin.validate_config({"enabled": True, "client_id": "", "allowed_peers": []}, {"client_secret": "s1"})
        plugin.validate_config({"enabled": True, "client_id": "c1", "allowed_peers": []}, {"client_secret": "s1"})
        self.assertTrue(plugin._auto_bind_active())
        plugin._auto_bind_until = 0.0
        plugin.validate_config({"enabled": True, "client_id": "c1", "allowed_peers": ["staff_1"]}, {"client_secret": "s1"})

        # SYSTEM ping & disconnect + CALLBACK chatbot message
        ws = _FakeWs()
        keep_ping = asyncio.run(
            plugin._on_ws_frame(
                ws,
                {"type": "SYSTEM", "headers": {"topic": "ping", "messageId": "sys_1"}, "data": '{"opaque":"1"}'},
            )
        )
        self.assertTrue(keep_ping)
        self.assertEqual(ws.sent[-1]["code"], 200)
        self.assertEqual(ws.sent[-1]["headers"]["messageId"], "sys_1")

        keep_disc = asyncio.run(
            plugin._on_ws_frame(
                ws,
                {"type": "SYSTEM", "headers": {"topic": "disconnect", "messageId": "sys_2"}, "data": "{}"},
            )
        )
        self.assertFalse(keep_disc)

        cb_payload = {
            "msgId": "dt_m1",
            "conversationType": "1",
            "senderStaffId": "staff_1",
            "msgtype": "text",
            "text": {"content": "今日简报"},
        }
        keep_cb = asyncio.run(
            plugin._on_ws_frame(
                ws,
                {
                    "type": "CALLBACK",
                    "headers": {"topic": "/v1.0/im/bot/messages/get", "messageId": "cb_1"},
                    "data": json.dumps(cb_payload, ensure_ascii=False),
                },
            )
        )
        self.assertTrue(keep_cb)
        self.assertEqual(len(rt.messages), 1)
        self.assertEqual(rt.messages[0].peer_id, "staff_1")
        self.assertEqual(rt.messages[0].chat_type, "dm")
        self.assertEqual(rt.messages[0].text, "今日简报")

        # Outbound render_and_send_signal uses cached accessToken + sampleMarkdown
        calls: list[tuple[str, dict[str, Any]]] = []

        def _fake_post(url: str, **kwargs: Any) -> MagicMock:
            calls.append((url, kwargs.get("json") or {}))
            resp = MagicMock()
            resp.status_code = 200
            resp.content = b"{}"
            if "accessToken" in url:
                resp.json.return_value = {"accessToken": "tok_cached", "expireIn": 7200}
            else:
                resp.json.return_value = {"processQueryKey": "pqk_123"}
            return resp

        with patch("httpx.Client.post", side_effect=_fake_post):
            mid1 = plugin.render_and_send_signal("staff_1", _sample_signal())
            mid2 = plugin.send_text("staff_1", "测试消息")
        self.assertEqual(mid1, "pqk_123")
        self.assertEqual(mid2, "pqk_123")
        # Token fetched only once across 2 sends
        self.assertEqual(sum(1 for u, _ in calls if "accessToken" in u), 1)
        send_body = calls[1][1]
        self.assertEqual(send_body["robotCode"], "ding_app")
        self.assertEqual(send_body["msgKey"], "sampleMarkdown")
        self.assertIn("核心结论", json.loads(send_body["msgParam"])["text"])



    def test_wecom_download_file_aes256_and_send_file_chunked(self) -> None:
        import base64
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        plugin = WecomPlugin()
        rt = _DummyRuntime(
            cfg={"enabled": True, "bot_id": "bot_1", "allowed_peers": ["zhangsan"]},
            secrets={"bot_secret": "sec_wx"},
        )
        plugin.bind(rt)

        # 1) 真实 AES-256-CBC 加密 + 32字节 PKCS#7 填充 + 无 padding Base64 aeskey
        key = b"0123456789abcdef0123456789abcdef"
        aes_b64 = base64.urlsafe_b64encode(key).rstrip(b"=").decode("ascii")
        plain = b"%PDF-1.4 hello wecom file!"
        pad = 32 - (len(plain) % 32)
        padded = plain + bytes([pad] * pad)
        enc = Cipher(algorithms.AES(key), modes.CBC(key[:16])).encryptor()
        ciphertext = enc.update(padded) + enc.finalize()

        with patch("httpx.Client.stream", return_value=_fake_stream(ciphertext)):
            got = plugin.download_file("m_file", f"https://wecom.example/f1\n{aes_b64}")
        self.assertEqual(got, plain)

        # 2) 分片上传 init -> chunk -> finish -> aibot_send_msg(file)
        waited: list[dict[str, Any]] = []
        sent_frames: list[dict[str, Any]] = []

        def _fake_wait(frame: dict[str, Any], *, timeout: float = 15.0) -> dict[str, Any]:
            waited.append(frame)
            cmd = frame["cmd"]
            if cmd == "aibot_upload_media_init":
                return {"errcode": 0, "body": {"upload_id": "up_1"}}
            if cmd == "aibot_upload_media_finish":
                return {"errcode": 0, "body": {"media_id": "med_99"}}
            return {"errcode": 0, "body": {}}

        with patch.object(plugin, "_send_ws_and_wait", side_effect=_fake_wait), patch.object(
            plugin, "_send_ws_json", side_effect=sent_frames.append
        ):
            rid = plugin.send_file("zhangsan", "paper.pdf", plain)
        self.assertTrue(rid.startswith("aibot_send_msg_"))
        self.assertEqual([f["cmd"] for f in waited], [
            "aibot_upload_media_init",
            "aibot_upload_media_chunk",
            "aibot_upload_media_finish",
        ])
        self.assertEqual(sent_frames[-1]["body"]["msgtype"], "file")
        self.assertEqual(sent_frames[-1]["body"]["file"]["media_id"], "med_99")

    def test_dingtalk_download_file_and_send_file(self) -> None:
        plugin = DingtalkPlugin()
        rt = _DummyRuntime(
            cfg={"enabled": True, "client_id": "ding_app", "robot_code": "", "allowed_peers": ["staff_1"]},
            secrets={"client_secret": "ding_sec"},
        )
        plugin.bind(rt)

        # 1) 入站 file 消息提取 downloadCode 与 fileName
        ws = _FakeWs()
        file_payload = {
            "msgId": "dt_f1",
            "conversationType": "1",
            "senderStaffId": "staff_1",
            "msgtype": "file",
            "content": {"downloadCode": "dl_code_1", "fileName": "spec.pdf"},
        }
        asyncio.run(
            plugin._on_ws_frame(
                ws,
                {
                    "type": "CALLBACK",
                    "headers": {"topic": "/v1.0/im/bot/messages/get", "messageId": "cb_f1"},
                    "data": json.dumps(file_payload),
                },
            )
        )
        self.assertEqual(rt.messages[-1].msg_type, "file")
        self.assertEqual(rt.messages[-1].file_key, "dl_code_1")
        self.assertEqual(rt.messages[-1].file_name, "spec.pdf")

        # 2) download_file 两步下载 + send_file 上传后 sampleFile 发送
        posts: list[tuple[str, dict[str, Any]]] = []

        def _fake_post(url: str, **kwargs: Any) -> MagicMock:
            posts.append((url, kwargs))
            resp = MagicMock(status_code=200, content=b"{}")
            if "accessToken" in url:
                resp.json.return_value = {"accessToken": "tok_1", "expireIn": 7200}
            elif "messageFiles/download" in url:
                resp.json.return_value = {"downloadUrl": "https://dt.example/spec.pdf"}
            elif "media/upload" in url:
                resp.json.return_value = {"errcode": 0, "media_id": "@lADP_file_1"}
            else:
                resp.json.return_value = {"processQueryKey": "pqk_file_1"}
            return resp

        fake_stream = _fake_stream(b"%PDF-dingtalk")
        with patch("httpx.Client.post", side_effect=_fake_post), patch("httpx.Client.stream", return_value=fake_stream):
            got = plugin.download_file("dt_f1", "dl_code_1")
            mid = plugin.send_file("staff_1", "report.pdf", b"%PDF-out")

        self.assertEqual(got, b"%PDF-dingtalk")
        self.assertEqual(mid, "pqk_file_1")
        send_call = posts[-1][1]["json"]
        self.assertEqual(send_call["msgKey"], "sampleFile")
        self.assertEqual(json.loads(send_call["msgParam"]), {
            "mediaId": "@lADP_file_1",
            "fileName": "report.pdf",
            "fileType": "pdf",
        })


    def test_chat_dual_mode_free_chat_and_http_close(self) -> None:
        from unittest.mock import MagicMock
        from mica.knowledge.chat import ResearchChatService

        # _close_http releases and clears pooled client
        p = DingtalkPlugin()
        client = p._http_client()
        self.assertFalse(client.is_closed)
        p._close_http()
        self.assertTrue(client.is_closed)
        self.assertIsNone(p._http)

        # Dual-mode chat: free chat prompt when no KB hit, grounded RAG prompt when KB hits
        captured_prompts: list[str] = []

        class _FakeConn:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def execute(self, sql, params=()):
                m = MagicMock()
                if "SELECT * FROM research_chat_sessions" in sql:
                    m.fetchone.return_value = {"id": "im:dingtalk", "title": "t", "scope_domain": ""}
                elif "SELECT role, content FROM research_chat_messages" in sql:
                    m.fetchall.return_value = []
                return m

        ws = MagicMock()
        ws.connection.return_value = _FakeConn()
        settings = MagicMock()

        def _fake_invoke(**kwargs):
            captured_prompts.append(kwargs["system"])
            return {"reply": "ok", "model_uid": "m1", "duration_ms": 10}

        settings.invoke_pool_model.side_effect = _fake_invoke
        svc = ResearchChatService(ws, MagicMock(), settings)

        # Case 1: no KB hits -> free-form chat mode
        svc._retrieve_context = lambda *a, **kw: []  # type: ignore[method-assign]
        svc.send_message("im:dingtalk", text="帮我润色一段架构评审开场白", public_only=True)
        self.assertIn("自由对话模式", captured_prompts[-1])
        self.assertNotIn("严格基于下方", captured_prompts[-1])

        # Case 2: KB hits -> KB-first with citation instructions
        svc._retrieve_context = lambda *a, **kw: [  # type: ignore[method-assign]
            {
                "target_type": "item",
                "id": "i1",
                "page_id": "p1",
                "source_item_id": "s1",
                "title": "RoCEv2 PFC 调优",
                "domain": "AI Infra",
                "trust_tier": "A",
                "excerpt": "ECN 阈值建议",
                "body_snippet": "ECN 阈值建议",
                "visibility": "public_source",
                "doc_key": "item:s1",
                "revision_id": "r1",
                "evidence_kind": "item",
            }
        ]
        svc.send_message("im:dingtalk", text="RoCEv2 ECN 怎么配", public_only=True)
        self.assertIn("智库优先、有据引用", captured_prompts[-1])
        self.assertIn("RoCEv2 PFC 调优", captured_prompts[-1])

    def test_direct_connect_ignores_socks_proxy_env(self) -> None:
        import os
        from unittest.mock import patch

        with patch.dict(os.environ, {"ALL_PROXY": "socks://127.0.0.1:7890/", "HTTPS_PROXY": "socks://127.0.0.1:7890/"}):
            p = DingtalkPlugin()
            client = p._http_client()
            self.assertFalse(client._trust_env)
            p._close_http()

    def test_wecom_and_dingtalk_qr_bootstrap_shared_manager(self) -> None:
        from unittest.mock import MagicMock

        # 1. WeCom QR start -> wait -> confirmed -> saves bot_id/bot_secret + arms auto_bind
        wc = WecomPlugin()
        wc_rt = _DummyRuntime(cfg={"enabled": False, "allowed_peers": []}, secrets={})
        wc.bind(wc_rt)
        fake_wc_http = MagicMock()
        r_gen = MagicMock(status_code=200)
        r_gen.json.return_value = {"data": {"scode": "sc_123", "auth_url": "https://work.weixin.qq.com/ai/qc/c?s=sc_123"}}
        r_wait = MagicMock(status_code=200)
        r_wait.json.return_value = {"data": {"status": "init"}}
        r_ok = MagicMock(status_code=200)
        r_ok.json.return_value = {"data": {"status": "success", "bot_info": {"botid": "aib_99", "secret": "sec_99"}}}
        fake_wc_http.get.side_effect = [r_gen, r_wait, r_ok]
        wc._http_client = lambda: fake_wc_http  # type: ignore[method-assign]

        st0 = wc.start_qr_login()
        self.assertEqual(st0.status, "wait")
        self.assertIn("sc_123", st0.qr_url)
        self.assertEqual(wc.poll_qr_login(st0.qr_id).status, "wait")
        st_ok = wc.poll_qr_login(st0.qr_id)
        self.assertEqual(st_ok.status, "confirmed")
        self.assertEqual(wc_rt.cfg["bot_id"], "aib_99")
        self.assertTrue(wc_rt.cfg["enabled"])
        self.assertEqual(wc_rt.secrets["bot_secret"], "sec_99")
        self.assertTrue(wc._auto_bind_active())

        # 2. DingTalk QR start -> wait -> confirmed -> saves client_id/client_secret + arms auto_bind
        dt = DingtalkPlugin()
        dt_rt = _DummyRuntime(cfg={"enabled": False, "allowed_peers": []}, secrets={})
        dt.bind(dt_rt)
        fake_dt_http = MagicMock()
        r_init = MagicMock(status_code=200, content=b"1")
        r_init.json.return_value = {"errcode": 0, "nonce": "nr_1"}
        r_beg = MagicMock(status_code=200, content=b"1")
        r_beg.json.return_value = {
            "errcode": 0,
            "device_code": "dc_1",
            "verification_uri_complete": "https://open-dev.dingtalk.com/openapp/registration/openClaw?code=abc",
            "expires_in": 600,
        }
        r_dt_wait = MagicMock(status_code=200, content=b"1")
        r_dt_wait.json.return_value = {"errcode": 0, "status": "WAITING"}
        r_dt_ok = MagicMock(status_code=200, content=b"1")
        r_dt_ok.json.return_value = {"errcode": 0, "status": "SUCCESS", "client_id": "ding_id_1", "client_secret": "ding_sec_1"}
        fake_dt_http.post.side_effect = [r_init, r_beg, r_dt_wait, r_dt_ok]
        dt._http_client = lambda: fake_dt_http  # type: ignore[method-assign]

        dst0 = dt.start_qr_login()
        self.assertEqual(dst0.status, "wait")
        self.assertIn("source=DING_DSH", dst0.qr_url)
        self.assertEqual(dt.poll_qr_login(dst0.qr_id).status, "wait")
        dst_ok = dt.poll_qr_login(dst0.qr_id)
        self.assertEqual(dst_ok.status, "confirmed")
        self.assertEqual(dt_rt.cfg["client_id"], "ding_id_1")
        self.assertTrue(dt_rt.cfg["enabled"])
        self.assertEqual(dt_rt.secrets["client_secret"], "ding_sec_1")
        self.assertTrue(dt._auto_bind_active())

if __name__ == "__main__":
    unittest.main()


def test_qr_bootstrap_manager_network_resilience_and_single_confirm():
    import httpx
    from mica.channels.base import QrBootstrapManager

    confirmed_calls: list[dict] = []
    poll_results = iter([
        httpx.ConnectTimeout("transient"),
        ("confirmed", {"bot_id": "b1", "bot_secret": "s1"}),
    ])

    def _poll(_token: str):
        nxt = next(poll_results)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    mgr = QrBootstrapManager(
        channel_name="测试通道",
        begin_fn=lambda: ("tok1", "https://example.com/qr", 300.0),
        poll_fn=_poll,
        on_confirmed=lambda payload: confirmed_calls.append(payload),
        wait_message="等待扫码",
        confirmed_message="已确认",
    )
    st0 = mgr.start()
    assert st0.status == "wait"

    # 瞬时网络抖动返回 wait 而非 500 崩溃
    st1 = mgr.poll(st0.qr_id)
    assert st1.status == "wait"

    # 确认后仅回调一次 on_confirmed，再次轮询幂等返回 confirmed
    st2 = mgr.poll(st0.qr_id)
    assert st2.status == "confirmed"
    st3 = mgr.poll(st0.qr_id)
    assert st3.status == "confirmed"
    assert len(confirmed_calls) == 1
