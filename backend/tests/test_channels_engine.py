"""IM 通道引擎回归：翻页快照、精读分段与生成中处理、引用追问优先级、主动推送去重与编号、槽位落库时机。"""

from __future__ import annotations

import json
import sys
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from tests.test_v5_1_taste_sleep_loop import _activate_profile, _make_env, _seed_cluster
from mica.channels import engine as engine_module
from mica.channels.engine import _split_report
from mica.channels.hub import ChannelHub
from mica.channels.protocol import InboundAction, InboundMessage
from mica.channels.plugins.feishu import renderer as feishu_renderer
from mica.channels.plugins.feishu.plugin import FEISHU_MANIFEST
from mica.channels.plugins.weixin import renderer as weixin_renderer
from mica.channels.plugins.weixin.plugin import WEIXIN_MANIFEST

PEER = "ou_test_peer"


class _Recorder:
    """替身伴读 / 问答服务：只记录消息被路由到了哪条路径。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, str]] = []

    def ask(self, target_type: str, target_id: str, *, message: str = "", **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("reader", target_type, target_id, message))
        return {"assistant_message": {"content": f"[单篇追问回答] {message}"}}

    def send_message(self, session: str, *, text: str = "", **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("chat", session, "", text))
        return {"assistant_message": {"content": f"[全库问答回答] {text}"}, "citations": []}


class _RecordingPlugin:
    """实现插件的出站协议：用真实平台渲染器渲染，但不发送。"""

    def __init__(self, manifest: Any, renderer_set: Any, label: str, *, fail_at_signal: int = 0) -> None:
        self.manifest = manifest
        self.r = renderer_set
        self.label = label
        self.fail_at_signal = fail_at_signal
        self._signal_n = 0
        self.sent: list[tuple[str, Any, Any]] = []  # (类型, 视图或文本, 渲染结果)

    def bind(self, runtime: Any) -> None: ...
    def validate_config(self, config: dict, secrets: dict) -> None: ...
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def status(self) -> dict[str, Any]:
        return {"configured": True, "running": True, "connected": True}

    def _rec(self, kind: str, view: Any, rendered: Any) -> str:
        self.sent.append((kind, view, rendered))
        return f"om_{self.label}_{len(self.sent)}"

    def send_text(self, peer_id: str, text: str, *, reply_to: str = "") -> str:
        plain = self.r.markdown_to_plain_text(text) if hasattr(self.r, "markdown_to_plain_text") else text
        return self._rec("text", text, plain)

    def render_and_send_briefing(self, peer_id: str, view: Any, *, reply_to: str = "") -> str:
        return self._rec("briefing", view, self.r.render_briefing_header(view))

    def render_and_send_signal(self, peer_id: str, view: Any, *, reply_to: str = "") -> str:
        self._signal_n += 1
        if self.fail_at_signal and self._signal_n == self.fail_at_signal:
            raise RuntimeError(f"simulated send failure on signal #{self._signal_n}")
        return self._rec("signal", view, self.r.render_signal(view))

    def render_and_send_nav(self, peer_id: str, view: Any, *, reply_to: str = "") -> str:
        return self._rec("nav", view, self.r.render_feed_nav(view))

    def render_and_send_report(self, peer_id: str, view: Any, *, reply_to: str = "") -> str:
        return self._rec("report", view, self.r.render_reading_report(view))

    def render_and_send_inbox(self, peer_id: str, view: Any, *, reply_to: str = "") -> str:
        return self._rec("inbox", view, self.r.render_inbox(view))

    def render_and_send_help(self, peer_id: str, view: Any, *, reply_to: str = "") -> str:
        return self._rec("help", view, self.r.render_help(view))


def _world(tmp_path: Path, *, today: int = 0, old: int = 0, t0_first: bool = False) -> SimpleNamespace:
    """临时目录里建全套真实服务与通道中枢，并按需播种信号。"""
    env = _make_env(tmp_path)
    _activate_profile(env)
    env.briefing.today_briefing()  # 预热：首次调用会按筛选结果重建信号簇，先重建再播种
    old_day = (datetime.now(timezone.utc).date() - timedelta(days=3)).isoformat()

    def add_source(i: int) -> dict[str, Any]:
        return env.sources.add(title=f"Feed {i}", domain="AI算力", url=f"https://example.invalid/rss/{i}.xml", adapter="rss")

    # 每个信号一个来源：日报重建会按来源限额选头条，贴近真实订阅源的形态
    for i in range(1, today + 1):
        _seed_cluster(env, source_id=add_source(i)["id"], title=f"TODAY-{i}", url=f"https://example.invalid/t/{i}",
                      excerpt=f"excerpt {i}", domain="AI算力")
    for i in range(1, old + 1):
        _seed_cluster(env, source_id=add_source(100 + i)["id"], title=f"OLD-{i}", url=f"https://example.invalid/o/{i}",
                      excerpt=f"excerpt old {i}", domain="AI算力", day=old_day)
    with env.workspace.connection(write=True) as db:
        if t0_first:
            db.execute("UPDATE signal_clusters SET score=9.2, tier='T0' WHERE title='TODAY-1'")
        today_ids = [r["id"] for r in db.execute(
            "SELECT id FROM signal_clusters WHERE title LIKE 'TODAY-%' ORDER BY score DESC,updated_at DESC,cluster_key",
        )]
        # 让预热出的日报行指向播种的头条，场景中途不再重建
        db.execute(
            "UPDATE daily_briefings SET top_cluster_ids_json=? WHERE day=(SELECT MAX(day) FROM daily_briefings)",
            (json.dumps(today_ids or ["warm"]),),
        )
    reader, chat = _Recorder(), _Recorder()
    app = SimpleNamespace(
        workspace=env.workspace, settings=env.settings, briefing=env.briefing,
        reading_sources=env.reading_sources, reading_reports=env.reading_reports, usage=env.usage,
        profiles=env.profiles, inbox=env.inbox, reader=reader, chat=chat,
    )
    hub = ChannelHub(app)
    hub.open()
    return SimpleNamespace(env=env, hub=hub, reader=reader, chat=chat)


def _use(w: SimpleNamespace, plugin: _RecordingPlugin, channel_id: str = "feishu", **cfg: Any) -> None:
    w.hub._plugins = {channel_id: plugin}
    base = {
        "enabled": True, "enable_builtin_llm": False, "allowed_peers": [PEER],
        "push_daily_briefing": True, "push_t0_signals": True,
        "push_inbox_digest": False, "push_weekly_review": False, "briefing_card_limit": 5,
    }
    base.update(cfg)
    w.hub.store.save_config_raw(channel_id, base)
    if base.get("enable_builtin_llm"):
        w.hub.engine._has_builtin_model = lambda: True


def _drain(hub: ChannelHub) -> None:
    executor = hub._executor
    if executor is not None:
        executor.shutdown(wait=True)
        with hub._lock:
            hub._executor = None


def _feed(w: SimpleNamespace, plugin: _RecordingPlugin, payload: dict[str, Any]) -> list[Any]:
    """模拟点击「信息流 / 下 N 条」按钮，返回本页展示的信号。"""
    mark = len(plugin.sent)
    w.hub.engine.handle_action(
        InboundAction(channel_id=plugin.manifest.id, peer_id=PEER, action="feed", payload=payload)
    )
    _drain(w.hub)
    page = plugin.sent[mark:]
    if plugin.manifest.capabilities.interactive_cards:
        assert [kind for kind, _, _ in page] == ["nav"]
        return page[0][1].signals
    return [view for kind, view, _ in page if kind == "signal"]


def _buttons(node: Any) -> list[dict[str, Any]]:
    if isinstance(node, dict):
        found = [node] if node.get("tag") == "button" else []
        for value in node.values():
            found.extend(_buttons(value))
        return found
    if isinstance(node, list):
        found = []
        for value in node:
            found.extend(_buttons(value))
        return found
    return []


def _next_button(plugin: _RecordingPlugin) -> dict[str, Any]:
    """取最近一张导航卡上「下 N 条」按钮的回调值。"""
    card = next(r for kind, _, r in reversed(plugin.sent) if kind == "nav")
    for button in _buttons(card):
        value = (button.get("behaviors") or [{}])[0].get("value") or {}
        if isinstance(value, dict) and value.get("action") == "feed" and int(value.get("offset") or 0) > 0:
            return value
    raise AssertionError("导航卡里没有「下 N 条」按钮")


def _table_runs(text: str) -> int:
    runs, previous_is_row = 0, False
    for line in text.splitlines():
        is_row = line.lstrip().startswith("|")
        if is_row and not previous_is_row:
            runs += 1
        previous_is_row = is_row
    return runs


def _engine_list(w: SimpleNamespace, scope: str, unrated_only: bool) -> list[dict[str, Any]]:
    """引擎翻页所依据的列表（与 send_feed_batch 取数方式一致）。"""
    if scope == "today":
        items = list(w.env.briefing.today_briefing().get("signals") or [])
    else:
        items = list(w.env.briefing.radar_clusters().get("clusters") or [])
    if unrated_only:
        items = [s for s in items if not s.get("user_verdict")]
    return items


def _snapshot_ids(w: SimpleNamespace, plugin: _RecordingPlugin) -> list[str]:
    """第 1 页存下的续翻快照（引擎翻页的真实依据，评价/重排都不改变它）。"""
    feed = w.hub.store.get_peer_state(plugin.manifest.id, PEER).get("feed") or {}
    return [str(i) for i in (feed.get("ids") or [])]


def _current_items(w: SimpleNamespace, scope: str) -> dict[str, dict[str, Any]]:
    """当前全量列表（不做未审过滤），与引擎发送时的 by_id 同源。"""
    if scope == "today":
        items = list(w.env.briefing.today_briefing().get("signals") or [])
        if not items:
            items = list(w.env.briefing.radar_clusters().get("clusters") or [])
    else:
        items = list(w.env.briefing.radar_clusters().get("clusters") or [])
    return {str(s.get("id")): s for s in items}


def _re_pin_briefing(w: SimpleNamespace) -> None:
    """单篇评价会让品味模型升版，下一次取今日列表时触发日报重建。

    播种的筛选数据在重建里得分很低、会被挤出头条（脚手架数据的局限，真实数据不会），
    所以评价后把日报行重新对齐到新版本，等价于「重建后仍选出同一批头条」的常见情形。
    """
    with w.env.workspace.connection(write=True) as db:
        revision = db.execute("SELECT revision FROM taste_models WHERE is_active=1").fetchone()[0]
        db.execute(
            "UPDATE daily_briefings SET taste_revision=? WHERE day=(SELECT MAX(day) FROM daily_briefings)",
            (revision,),
        )


# ============================================================================== 翻页


@pytest.mark.parametrize(
    ("scope", "unrated_only", "verdict", "rate_count"),
    [
        ("radar", True, "known", 2),
        ("today", True, "known", 1),
        ("radar", False, "irrelevant", 1),
        ("today", False, "irrelevant", 1),
    ],
)
def test_feed_paging_does_not_skip_items_removed_by_rating(
    tmp_path: Path, scope: str, unrated_only: bool, verdict: str, rate_count: int
) -> None:
    """评价（仅未审模式）或过滤（任何模式）会让条目出列；翻页不能因此跳过后面的条目。"""
    w = _world(tmp_path, today=9) if scope == "today" else _world(tmp_path, old=12)
    plugin = _RecordingPlugin(FEISHU_MANIFEST, feishu_renderer, "fei")
    _use(w, plugin)
    page1 = _feed(w, plugin, {"action": "feed", "scope": scope, "domain": "", "unrated_only": unrated_only, "offset": 0})
    assert len(page1) == 5

    for view in page1[:rate_count]:
        result = w.hub.engine.handle_action(InboundAction(
            channel_id="feishu", peer_id=PEER, action="feedback",
            payload={"cluster_id": view.cluster_id, "verdict": verdict},
        ))
        assert result.toast_type == "success", result.toast_text

    if scope == "today":
        _re_pin_briefing(w)
    page2 = _feed(w, plugin, _next_button(plugin))
    assert page2, "第 2 页不应为空"

    # 快照续翻契约：第 2 页＝第 1 页快照第 6-10 位中「仍可发」的条目，按快照原序。
    # 评价/重建让列表收缩时不允许跳过仍然存在的快照条目，也不得重复发送。
    snapshot_ids = _snapshot_ids(w, plugin)
    items = _current_items(w, scope)

    def _servable(ident: str) -> bool:
        entry = items.get(ident)
        return entry is not None and not (unrated_only and entry.get("user_verdict"))

    expected_page2 = [items[i]["title"] for i in snapshot_ids[5:10] if _servable(i)]
    shown = [view.title for view in page1 + page2]
    assert len(shown) == len(set(shown)), "翻页不得重复发送同一信号"
    assert [view.title for view in page2] == expected_page2


def test_feed_paging_survives_text_next_page_and_list_reshuffle(tmp_path: Path) -> None:
    """文字指令「下一批」同样按快照翻页；快照窗口内的条目被评价出列时被跳过，其余按快照原序继续。"""
    w = _world(tmp_path, old=12)
    plugin = _RecordingPlugin(WEIXIN_MANIFEST, weixin_renderer, "wx")
    _use(w, plugin, "weixin")
    page1 = _feed(w, plugin, {"action": "feed", "scope": "radar", "domain": "", "unrated_only": True, "offset": 0})
    for view in page1[:2]:
        w.hub.engine.handle_action(InboundAction(
            channel_id="weixin", peer_id=PEER, action="feedback",
            payload={"cluster_id": view.cluster_id, "verdict": "known"},
        ))
    # 让快照窗口第 1 位（第 2 页本应发出的下一条）也被评价出列，验证跳过后其余条目按快照原序补上
    snapshot_ids = _snapshot_ids(w, plugin)
    w.hub.engine.handle_action(InboundAction(
        channel_id="weixin", peer_id=PEER, action="feedback",
        payload={"cluster_id": snapshot_ids[5], "verdict": "known"},
    ))
    items = _current_items(w, "radar")
    expected = [
        items[i]["title"] for i in snapshot_ids[5:10]
        if i in items and not items[i].get("user_verdict")
    ]

    w.hub.engine._dispatch_message(
        plugin,
        InboundMessage(channel_id="weixin", event_id="e-next", peer_id=PEER, chat_type="dm",
                       message_id="om_next", text="下一批"),
        w.hub.store.get_public_config(WEIXIN_MANIFEST),
    )
    page2 = [view for kind, view, _ in plugin.sent if kind == "signal"][len(page1):]
    titles = [view.title for view in page2]
    assert titles == expected


# ============================================================================== 精读


_SECTION_BODY = "这是正文内容。" * 220
_REPORT_MD = "# 报告\n\n导读段落。\n\n" + "\n\n".join(
    f"## 第 {i} 节\n\n{_SECTION_BODY}\n\n| 指标 | 数值 |\n| --- | --- |\n" + "\n".join(f"| 项 {j} | {i * j} |" for j in range(1, 4))
    for i in range(1, 7)
)


def _first_candidate(w: SimpleNamespace) -> tuple[str, str]:
    with w.env.workspace.connection() as db:
        row = db.execute("SELECT m.candidate_id AS cid, m.cluster_id AS cl FROM signal_cluster_members m LIMIT 1").fetchone()
    return row["cl"], row["cid"]


@pytest.mark.parametrize("channel_id", ["feishu", "weixin"])
def test_reading_report_is_delivered_in_parts_without_truncation(tmp_path: Path, channel_id: str) -> None:
    """长精读按小节分成多条消息，全文送达；按钮与追问提示只出现在最后一段。"""
    w = _world(tmp_path, today=1)
    is_feishu = channel_id == "feishu"
    plugin = _RecordingPlugin(FEISHU_MANIFEST if is_feishu else WEIXIN_MANIFEST,
                              feishu_renderer if is_feishu else weixin_renderer, channel_id)
    _use(w, plugin, channel_id, enable_builtin_llm=True)
    w.env.reading_reports.generate = lambda source, **kwargs: {"status": "ready", "markdown": _REPORT_MD}
    cluster_id, candidate_id = _first_candidate(w)

    w.hub.engine._run_reading_job(plugin, PEER, cluster_id, candidate_id)

    reports = [(view, rendered) for kind, view, rendered in plugin.sent if kind == "report"]
    assert len(reports) >= 3
    assert [view.part for view, _ in reports] == list(range(1, len(reports) + 1))
    assert all(view.parts_total == len(reports) for view, _ in reports)
    cap = 3000 if is_feishu else 3200

    if is_feishu:
        texts = [rendered["body"]["elements"][0]["content"] for _, rendered in reports]
        titles = [rendered["header"]["title"]["content"] for _, rendered in reports]
        assert all(len(text) <= cap for text in texts)
        assert all(_table_runs(text) <= 4 for text in texts), "飞书单个富文本组件最多 4 个表格"
        assert titles[0].startswith("📖 AI 精读（1/") and "内容未完" in reports[0][1]["body"]["elements"][-1]["content"]
        assert [bool(_buttons(rendered)) for _, rendered in reports] == [False] * (len(reports) - 1) + [True]
    else:
        texts = [rendered for _, rendered in reports]
        assert all(len(text) <= cap for text in texts), [len(text) for text in texts]
        assert texts[0].startswith("📖 AI 精读 · ") and not texts[1].startswith("📖")
        assert "（内容未完，接下一条）" in texts[0] and "（内容未完，接下一条）" not in texts[-1]
        # 首条带标题与原文链接；除最后一条外都以「（内容未完…）」收尾
        texts = [text.split("\n\n（内容未完")[0] for text in texts[:-1]] + [texts[-1]]
        texts[0] = texts[0].split("\n\n", 1)[1]

    # 微信端按设计把 Markdown 转成纯文本（去掉 # 等标记），全文以转换后的文本比对
    expected = _REPORT_MD.strip() if is_feishu else weixin_renderer.markdown_to_plain_text(_REPORT_MD).strip()
    assert "\n\n".join(texts) == expected, "分段后全文应完整送达"
    with w.env.workspace.connection() as db:
        contexts = db.execute(
            "SELECT message_id, root_id, target_id FROM im_message_contexts WHERE channel_id=?", (channel_id,)
        ).fetchall()
    assert len(contexts) == len(reports), "每一段都要能被引用回复定位"
    assert {row["target_id"] for row in contexts} == {candidate_id}
    assert len({row["root_id"] for row in contexts}) == 1


def test_reading_job_waits_for_report_being_generated_elsewhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """别处（如网页伴读）正持有生成租约时，等它落库再下发，而不是发出一张空报告。"""
    orig_get = engine_module.runtime_config.get
    monkeypatch.setattr(engine_module.runtime_config, "get", lambda s, k, **kw: 0.1 if (s, k) == ("channels", "reading_poll_seconds") else orig_get(s, k, **kw))
    w = _world(tmp_path, today=1)
    plugin = _RecordingPlugin(FEISHU_MANIFEST, feishu_renderer, "fei")
    _use(w, plugin, enable_builtin_llm=True)
    cluster_id, candidate_id = _first_candidate(w)
    source = w.hub.engine.state.reading_sources.prepare("candidate", candidate_id, upgrade_excerpt=True)

    def slow_produce(*args: Any, **kwargs: Any) -> dict[str, Any]:
        time.sleep(1.2)  # 真实路径里此时在等模型返回，租约一直被持有
        return {"id": "r1", "model_uid": "stub", "created_at": "2026-12-05T00:00:00+00:00", "markdown": "# 报告\n\n正文。"}

    w.env.reading_reports._produce = slow_produce
    elsewhere: dict[str, str] = {}

    def generate_elsewhere() -> None:
        elsewhere["status"] = str(w.env.reading_reports.generate(source).get("status"))

    worker = threading.Thread(target=generate_elsewhere)
    worker.start()
    try:
        time.sleep(0.4)
        w.hub.engine._run_reading_job(plugin, PEER, cluster_id, candidate_id)
    finally:
        worker.join(timeout=10)

    assert elsewhere["status"] == "ready"
    reports = [rendered for kind, _, rendered in plugin.sent if kind == "report"]
    assert len(reports) == 1
    assert "正文。" in reports[0]["body"]["elements"][0]["content"]
    assert not any(kind == "text" for kind, _, _ in plugin.sent), "不应出现「暂无精读内容」或失败提示"


def test_reading_job_ignores_second_tap_for_same_article(tmp_path: Path) -> None:
    """连点「精读」只下发一份报告。"""
    w = _world(tmp_path, today=1)
    plugin = _RecordingPlugin(FEISHU_MANIFEST, feishu_renderer, "fei")
    _use(w, plugin, enable_builtin_llm=True)
    cluster_id, candidate_id = _first_candidate(w)
    started, release = threading.Event(), threading.Event()

    def slow_generate(source: Any, **kwargs: Any) -> dict[str, Any]:
        started.set()
        release.wait(10)
        return {"status": "ready", "markdown": "# 报告\n\n正文。"}

    w.env.reading_reports.generate = slow_generate
    first = threading.Thread(target=w.hub.engine._run_reading_job, args=(plugin, PEER, cluster_id, candidate_id))
    first.start()
    try:
        assert started.wait(10)
        w.hub.engine._run_reading_job(plugin, PEER, cluster_id, candidate_id)  # 第二次点击
        assert plugin.sent == []
    finally:
        release.set()
        first.join(timeout=10)

    assert [kind for kind, _, _ in plugin.sent] == ["report"]


# ============================================================================== 引用追问


def _quoted(text: str) -> InboundMessage:
    return InboundMessage(channel_id="feishu", event_id=f"e-{text}", peer_id=PEER, chat_type="dm",
                          message_id=f"om_r-{text}", reply_to_id="om_card", text=text)


def test_quote_reply_is_answered_as_followup_instead_of_command(tmp_path: Path) -> None:
    """引用回复信号卡时，像指令的短语也按单篇追问处理；编号指令与高危确认仍优先。"""
    w = _world(tmp_path, today=1)
    plugin = _RecordingPlugin(FEISHU_MANIFEST, feishu_renderer, "fei")
    _use(w, plugin, enable_builtin_llm=True)
    cfg = w.hub.store.get_public_config(FEISHU_MANIFEST)
    _, candidate_id = _first_candidate(w)
    w.hub.store.save_message_context("feishu", message_id="om_card", root_id="om_card", peer_id=PEER,
                                     target_type="candidate", target_id=candidate_id, visibility="public_source",
                                     title="某信号卡")

    for text in ["更多", "链接", "下一页", "全部", "总结一下今天的信息", "这篇的核心论据是什么"]:
        plugin.sent.clear()
        w.reader.calls.clear()
        w.hub.engine._dispatch_message(plugin, _quoted(text), cfg)
        assert [call[3] for call in w.reader.calls] == [text], text
        assert [kind for kind, _, _ in plugin.sent] == ["text"], f"「{text}」不应触发信息流、日报或地址回复"

    page1 = _feed(w, plugin, {"action": "feed", "scope": "today", "domain": "", "unrated_only": False, "offset": 0})
    assert page1, "需要先下发一张带编号的信号卡"
    for text in ("1 原文", "确认 1234"):
        plugin.sent.clear()
        w.reader.calls.clear()
        w.hub.engine._dispatch_message(plugin, _quoted(text), cfg)
        assert not w.reader.calls, f"「{text}」是显式指令，不应被当成追问"
        assert [kind for kind, _, _ in plugin.sent] == ["text"]

    plugin.sent.clear()
    w.reader.calls.clear()
    w.hub.engine._dispatch_message(plugin, _quoted("帮助"), cfg)
    assert not w.reader.calls and [kind for kind, _, _ in plugin.sent] == ["help"]


# ============================================================================== 主动推送


def test_push_does_not_deliver_same_signal_twice_in_one_tick(tmp_path: Path) -> None:
    """日报与 T0 即时推送落在同一检查周期时，每条信号只下发一次。"""
    w = _world(tmp_path, today=6, t0_first=True)
    plugin = _RecordingPlugin(FEISHU_MANIFEST, feishu_renderer, "fei")
    _use(w, plugin)
    w.hub.push.run_tick(force=True)

    nav, = [view for kind, view, _ in plugin.sent if kind == "nav"]
    assert nav.briefing and len(nav.signals) == 5
    assert all(kind != "briefing" for kind, _, _ in plugin.sent)
    tally = Counter(view.title for view in nav.signals)
    tally.update(view.title for kind, view, _ in plugin.sent if kind == "signal")
    assert set(tally.values()) == {1}, tally


def test_daily_briefing_skips_signals_already_pushed_as_t0(tmp_path: Path) -> None:
    """先即时推送过的 T0 信号不再出现在随后的日报里；微信端的即时推送带编号、可操作。"""
    w = _world(tmp_path, today=6, t0_first=True)
    plugin = _RecordingPlugin(WEIXIN_MANIFEST, weixin_renderer, "wx")
    _use(w, plugin, "weixin", push_daily_briefing=False)

    w.hub.push.run_tick(force=True)  # 早间：只有 T0 即时推送
    instant = [rendered for kind, _, rendered in plugin.sent if kind == "signal"]
    assert len(instant) == 1
    assert instant[0].startswith("[1] ") and "操作：回复「1" in instant[0]

    _use(w, plugin, "weixin")  # 随后：日报推送
    plugin.sent.clear()
    w.hub.push.run_tick(force=True)

    titles = [view.title for kind, view, _ in plugin.sent if kind == "signal"]
    assert "TODAY-1" not in titles, "已即时推送过的信号不应出现在日报里"
    assert len(titles) == 5 and any(kind == "briefing" for kind, _, _ in plugin.sent)
    slots = [entry["slot"] for entry in w.hub.store.get_peer_state("weixin", PEER).get("slots") or []]
    assert slots == [1, 2, 3, 4, 5], "日报批次重新占满编号"


def test_weixin_t0_push_gets_a_usable_slot_number(tmp_path: Path) -> None:
    """微信没有卡片按钮：即时推送的信号要有编号才能评价、入库、精读。"""
    w = _world(tmp_path, today=6, t0_first=True)
    plugin = _RecordingPlugin(WEIXIN_MANIFEST, weixin_renderer, "wx")
    _use(w, plugin, "weixin", push_daily_briefing=False)

    _feed(w, plugin, {"action": "feed", "scope": "radar", "domain": "", "unrated_only": False, "offset": 0})
    plugin.sent.clear()
    w.hub.push.run_tick(force=True)

    instant = next(rendered for kind, _, rendered in plugin.sent if kind == "signal")
    assert instant.startswith("[1] ") and "操作：回复「1" in instant
    entry = next(e for e in w.hub.store.get_peer_state("weixin", PEER)["slots"] if e["slot"] == 1)
    assert entry["kind"] == "signal" and entry["title"] == "TODAY-1" and entry["candidate_id"]


def test_delivered_cards_keep_their_slots_when_a_batch_fails_midway(tmp_path: Path) -> None:
    """一批卡片中途发送失败时，已送达的卡片仍可按编号操作。"""
    w = _world(tmp_path, today=6)
    plugin = _RecordingPlugin(WEIXIN_MANIFEST, weixin_renderer, "wx", fail_at_signal=3)
    _use(w, plugin, "weixin")

    with pytest.raises(RuntimeError):
        w.hub.engine.send_feed_batch(plugin, PEER, scope="today", unrated_only=False, offset=0, limit=5)

    delivered = [rendered.splitlines()[0] for kind, _, rendered in plugin.sent if kind == "signal"]
    slots = w.hub.store.get_peer_state("weixin", PEER).get("slots") or []
    assert delivered == ["[1] TODAY-6", "[2] TODAY-5"]
    assert [(entry["slot"], entry["title"]) for entry in slots] == [(1, "TODAY-6"), (2, "TODAY-5")]


# ============================================================================== 纯函数


def test_split_report_respects_budget_and_keeps_tables_whole() -> None:
    section = "## 小节\n\n" + "内容。" * 200 + "\n\n| a | b |\n| --- | --- |\n| 1 | 2 |\n"
    markdown = "\n".join(section for _ in range(4))
    parts = _split_report(markdown, budget=1200)
    assert len(parts) >= 2
    assert all(len(part) <= 1200 for part in parts)
    assert all(_table_runs(part) <= 1 for part in parts), "表格不能被拆到两条消息里"
    assert "\n\n".join(parts) == markdown.strip()


def test_split_report_caps_tables_per_part_and_keeps_code_fences() -> None:
    table_block = "## 小节\n\n| a | b |\n| --- | --- |\n| 1 | 2 |\n"
    markdown = "# 标题\n\n" + "\n".join(table_block for _ in range(6))
    parts = _split_report(markdown, budget=5000, max_tables=4)
    assert [_table_runs(part) for part in parts] == [4, 2]

    fenced = "# 标题\n\n```python\n# 井号开头的注释不是标题\nvalue = 1\n```\n\n正文。"
    assert _split_report(fenced, budget=500) == [fenced]

    long_fence = "# 标题\n\n```text\n" + "\n".join(f"line {i} # comment" for i in range(60)) + "\n```"
    fenced_parts = _split_report(long_fence, budget=200)
    assert all(len(part) <= 200 for part in fenced_parts)
    # 围栏内部按行硬切；首块与小节之间按标题边界切开会吞掉空行，比较时忽略空行
    assert "\n".join(fenced_parts).replace("\n\n", "\n") == long_fence.replace("\n\n", "\n")
    assert sum("```" in part for part in fenced_parts) == 2, "围栏标记不会被当成标题切开"


def test_store_lists_delivered_refs_since(tmp_path: Path) -> None:
    w = _world(tmp_path)
    store = w.hub.store
    since = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="microseconds")
    store.log_delivery("feishu", PEER, "auto_t0", ref_id="cluster:c1")
    store.log_delivery("feishu", PEER, "auto_t0", ref_id="cluster:c2", status="error")
    store.log_delivery("feishu", "other", "auto_t0", ref_id="cluster:c3")
    store.log_delivery("feishu", PEER, "auto_daily", ref_id="day:2026-12-05")

    assert store.list_delivery_refs_since("feishu", PEER, "auto_t0", since) == ["cluster:c1"]
    assert store.list_delivery_refs_since("feishu", PEER, "auto_t0", "2999-01-01T00:00:00.000000+00:00") == []
