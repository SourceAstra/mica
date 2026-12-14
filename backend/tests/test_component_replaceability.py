"""端到端组件可替换性与“零动全身”验证测试套件。

验证 6 类高频后端演进场景均可通过注册表 / 热加载目录 / 事件总线完成替换或新增，
无需修改核心调度代码（engine.py / control.py / mcp_server.py / sources.py / chat.py）。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mica.channels.commands import ActionContext, ChannelCommandRegistry, IntentContext
from mica.channels.control import ChannelController
from mica.core.events import EventBus
from mica.knowledge.chat import ResearchChatService
from mica.knowledge.profile import _normalize_sources
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.settings import SettingsStore
from mica.knowledge.sources import (
    SOURCE_ADAPTER_REGISTRY,
    SourceStore,
    list_source_adapters,
    register_source_adapter,
)
from mica.knowledge.studio_service import prepare_synthesis_context
from mica.knowledge.usage import UsageStore
from mica.knowledge.workspace import WorkspaceStore
from mica.mcp_server import MicaMCPService
from mica.search.pipeline import DEFAULT_REGISTRY, SearchRuntime, get_search_runtime
from mica.search.port import (
    ParsedQuery,
    PluginCapabilities,
    RankerPlugin,
    RetrievalFilter,
    ScoredCandidate,
)
from mica.skills.registry import SkillRegistry


def test_swap_1_search_ranker_hot_swap_propagates_to_chat(tmp_path: Path) -> None:
    """场景 1：运行时注册并热替换检索 Ranker 插件，ResearchChatService 无需重启或改代码即生效。"""
    ws = WorkspaceStore(tmp_path)
    ws.open()
    settings = SettingsStore(ws)
    settings.open()
    knowledge = KnowledgeStore(ws)
    knowledge.open()

    ws.import_item(
        filename="net.txt",
        title="Co-Packaged Optics",
        domain="AI Networking",
        media_type="text/plain",
        data=b"Co-Packaged Optics reduces switch power consumption at 448G.",
        text="Co-Packaged Optics reduces switch power consumption at 448G.",
        origin="feed_metadata",
        visibility="public_source",
    )

    rt = get_search_runtime(ws)
    rt.coordinator.ensure_indexed()

    invoked: list[str] = []

    class _CustomRanker:
        capabilities = PluginCapabilities(
            name="custom_test_ranker",
            slot="ranker",
            version="0.1.0",
        )

        def rank(
            self,
            pq: ParsedQuery,
            channels: dict[str, list[ScoredCandidate]],
            flt: RetrievalFilter,
            *,
            limit: int,
        ) -> list[ScoredCandidate]:
            invoked.append(pq.raw)
            merged = [c for lst in channels.values() for c in lst]
            return merged[:limit]

    DEFAULT_REGISTRY.register("ranker", "custom_test_ranker", lambda **_kw: _CustomRanker())
    holder = {"rt": rt}
    chat = ResearchChatService(
        ws, knowledge, settings, retrieval_getter=lambda: holder["rt"].pipeline
    )
    chat.open()

    # 热切换为携带 custom_test_ranker 的新运行时，ResearchChatService 零改动立即命中新插件
    swapped = SearchRuntime.create_default(
        ws,
        ranker_names=("custom_test_ranker",),
    )
    holder["rt"] = swapped
    chat._retrieve_context("Co-Packaged Optics", scope_domain="", public_only=False)
    assert invoked == ["Co-Packaged Optics"]


def test_swap_2_drop_in_skill_md_works_across_web_im_mcp(tmp_path: Path) -> None:
    """场景 2：零 Python 改动，直接丢入一个新 SKILL.md，Web Service / IM / MCP 三壳同时生效。"""
    ws = WorkspaceStore(tmp_path)
    ws.open()
    settings = SettingsStore(ws)
    settings.open()
    knowledge = KnowledgeStore(ws)
    knowledge.open()

    # 用户热投递一个全新的 Studio 技能文件
    skill_dir = tmp_path / "skills" / "studio" / "chip_tapeout_review"
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: chip_tapeout_review\n"
        "slot: studio\n"
        "title: 芯片流片评审模板\n"
        "description: 面向流片前 Signoff 的架构审查模板\n"
        "---\n"
        "必须按以下四节输出：1) PPA 指标；2) 时序收敛风险；3) 封装散热余量；4) Go/No-Go 结论。\n",
        encoding="utf-8",
    )

    skills = SkillRegistry(tmp_path)
    spec = skills.get_skill("studio", "chip_tapeout_review")
    assert spec is not None and spec.title == "芯片流片评审模板"

    # 1) MCP 壳自动暴露新技能
    usage = UsageStore(ws); usage.open()
    mcp = MicaMCPService(ws, knowledge, usage, skills=skills)
    listed = mcp.call_tool("list_skills", {"slot": "studio"})
    assert any(s["name"] == "chip_tapeout_review" for s in listed["slots"]["studio"])
    fetched = mcp.call_tool("get_skill", {"slot": "studio", "name": "chip_tapeout_review"})
    assert "Go/No-Go" in fetched["body"]

    # 2) Studio Service 注入新技能
    item = ws.import_item(
        filename="tapeout.txt",
        title="448G SerDes Signoff",
        domain="AI Networking",
        media_type="text/plain",
        data=b"Signoff power 12W, eye margin 18%.",
        text="Signoff power 12W, eye margin 18%.",
        origin="feed_metadata",
        visibility="public_source",
    )
    app_state = SimpleNamespace(
        workspace=ws,
        settings=settings,
        knowledge=knowledge,
        skills=skills,
    )
    ctx = prepare_synthesis_context(
        app_state,
        page_ids=[],
        item_ids=[item["id"]],
        note_ids=[],
        doc_type="tech_doc",
        custom_title="流片评审",
        audience="芯片架构师",
        instructions="检查关键风险",
        skill_name="chip_tapeout_review",
    )
    assert "芯片流片评审模板" in ctx["sys_prompt"]
    assert "Go/No-Go" in ctx["sys_prompt"]


def test_swap_3_channel_intent_and_control_action_plugin() -> None:
    """场景 3：向 ChannelCommandRegistry 动态注册新意图与新控制动作，无需改动 engine.py / control.py。"""
    reg = ChannelCommandRegistry()
    seen: list[str] = []

    reg.register_intent(
        "custom_ping",
        lambda ctx: seen.append(f"pong:{ctx.params.get('text')}"),
    )
    reg.register_action(
        "custom_reboot",
        lambda ctx: f"restarted:{ctx.params.get('target', 'all')}",
    )

    ok = reg.dispatch_intent(
        "custom_ping",
        IntentContext(
            plugin=None,
            msg=None,
            cfg={},
            cid="feishu",
            limit=5,
            llm_on=False,
            params={"text": "hello"},
        ),
    )
    assert ok is True and seen == ["pong:hello"]

    out = reg.dispatch_action(
        "custom_reboot",
        ActionContext(params={"target": "worker-1"}, current_channel_id="feishu", peer_id="u1"),
    )
    assert out == "restarted:worker-1"


def test_swap_4_mcp_tool_register_and_override(tmp_path: Path) -> None:
    """场景 4：向 MicaMCPServer 动态注册/替换工具，无需修改 mcp_server.py 或 api/mcp.py。"""
    ws = WorkspaceStore(tmp_path)
    ws.open()
    knowledge = KnowledgeStore(ws)
    knowledge.open()
    settings = SettingsStore(ws)
    settings.open()

    usage = UsageStore(ws); usage.open()
    mcp = MicaMCPService(ws, knowledge, usage)
    base_count = len(mcp.list_tools())
    mcp.register_tool(
        {
            "name": "echo_metrics",
            "description": "返回自定义指标",
            "inputSchema": {"type": "object", "properties": {"metric": {"type": "string"}}},
        },
        lambda args: {"metric": args.get("metric"), "status": "ok"},
    )
    assert len(mcp.list_tools()) == base_count + 1
    assert mcp.call_tool("echo_metrics", {"metric": "latency_p99"}) == {
        "metric": "latency_p99",
        "status": "ok",
    }


def test_swap_5_source_adapter_plugin_end_to_end(tmp_path: Path) -> None:
    """场景 5：通过 SOURCE_ADAPTER_REGISTRY 注册新信源协议，SourceStore 与 ProfileStore 同时自动认可。"""
    adapter_name = "test_custom_proto_v99"

    class _CustomProtoAdapter:
        def fetch(self, url: str) -> list[dict[str, str | None]]:
            return [
                {
                    "title": "Custom Proto Entry",
                    "url": url,
                    "summary": "Fetched via dynamically registered adapter.",
                    "published_at": "2026-12-01T00:00:00Z",
                }
            ]

    register_source_adapter(adapter_name, lambda _settings: _CustomProtoAdapter(), replace=True)
    try:
        assert adapter_name in list_source_adapters()

        # 1) ProfileStore 校验自动通过（不再被静态 ADAPTERS 元组拦截）
        normalized = _normalize_sources(
            [
                {
                    "title": "My Custom Feed",
                    "url": "https://feeds.feedburner.com/custom-stream",
                    "domain": "AI Networking",
                    "adapter": adapter_name,
                }
            ],
            ["AI Networking"],
            strict=True,
        )
        assert len(normalized) == 1 and normalized[0]["adapter"] == adapter_name

        # 2) SourceStore 实例化后自动包含该适配器并支持 add()
        ws = WorkspaceStore(tmp_path)
        ws.open()
        sources = SourceStore(ws)
        sources.open()
        assert adapter_name in sources.list_adapter_names()
    finally:
        SOURCE_ADAPTER_REGISTRY.unregister(adapter_name)


def test_swap_6_event_bus_decoupled_subscriber_isolation() -> None:
    """场景 6：通过 EventBus 新增下游事件响应模块，发布方零改动且单订阅者崩溃不阻断其他模块。"""
    bus = EventBus()
    log: list[str] = []

    bus.subscribe("knowledge.published", lambda p: log.append(f"indexer:{p['id']}"))
    bus.subscribe("knowledge.published", lambda _p: (_ for _ in ()).throw(RuntimeError("plugin crash")))
    bus.subscribe("knowledge.published", lambda p: log.append(f"notifier:{p['id']}"))

    errors = bus.emit("knowledge.published", {"id": "kp-42"})
    assert len(errors) == 1
    assert log == ["indexer:kp-42", "notifier:kp-42"]


def test_swap_7_llm_structured_parser_single_point_override() -> None:
    """场景 7：通过 mica.llm.runtime 单点替换 JSON 解析器，全局业务模块自动生效。"""
    from mica.knowledge.source_recommendations import parse_json_block as sr_parse
    from mica.llm.runtime import parse_json_block, set_json_parser

    assert parse_json_block("```json\n{\"k\": 1,}\n```") == {"k": 1}
    assert sr_parse("```json\n{\"k\": 2,}\n```") == {"k": 2}

    set_json_parser(lambda raw: {"intercepted": raw.strip()})
    try:
        assert sr_parse("hello") == {"intercepted": "hello"}
    finally:
        set_json_parser(None)


def test_swap_8_ingest_http_client_and_html_clean_single_point_override() -> None:
    """场景 8：通过 mica.ingest.http_client 单点替换外部 HTTP 客户端工厂，settings 等模块自动生效。"""
    from mica.ingest.html_clean import extract_html_title, strip_html_tags
    from mica.ingest.http_client import set_http_client_factory
    from mica.knowledge.settings import _build_http_client

    assert extract_html_title("<html><head><title>  Hello &amp; <b>Mica</b> </title></head></html>") == "Hello & Mica"
    assert strip_html_tags("<p>Hi <b>World</b></p>") == "Hi World"

    captured: list[dict[str, Any]] = []

    def _fake_factory(timeout: float, *, target_url: str = "", allow_proxy: bool = True, client_type: Any = None):
        rec = {"timeout": timeout, "target_url": target_url, "allow_proxy": allow_proxy}
        captured.append(rec)
        return rec

    set_http_client_factory(_fake_factory)
    try:
        res = _build_http_client(12.5, target_url="https://api.example.org/v1", allow_proxy=False)
        assert res["timeout"] == 12.5 and res["allow_proxy"] is False
        assert len(captured) == 1
    finally:
        set_http_client_factory(None)


def test_swap_9_llm_reasoning_host_rule_and_wire_plugin() -> None:
    """场景 9：中转站域名映射、新模型思考规则覆盖、自定义线协议翻译器三层均可零改源码热扩展。"""
    from mica.llm import (
        Control,
        WIRE_TRANSLATORS,
        clear_custom_reasoning_rules,
        register_reasoning_host,
        register_reasoning_rule,
        register_wire_translator,
        request_fields,
    )

    try:
        # 1) 注册企业内网中转站域名到 deepseek 规则集 + 命名空间前缀剥离
        register_reasoning_host("llm-gateway.corp.internal", "deepseek")
        f1 = request_fields(
            "https://llm-gateway.corp.internal/v1",
            "openai",
            "deepseek-ai/deepseek-reasoner",
            "on",
            "high",
            8192,
        )
        assert f1.get("thinking") == {"type": "enabled"}
        assert f1.get("reasoning_effort") == "max"

        # 2) 注册全新线协议翻译器与未来新模型规则，无需改 model_reasoning.py
        register_wire_translator(
            "custom_v2_wire",
            lambda ctrl, proto, thinking, effort, level, max_tok: (
                {"custom_think_mode": "off"} if thinking == "off" else {"custom_think_mode": effort}
            ),
        )
        register_reasoning_rule("deepseek", r"deepseek-v5", Control("custom_v2_wire"))
        f2 = request_fields(
            "https://llm-gateway.corp.internal/v1",
            "openai",
            "deepseek-v5-pro",
            "on",
            "medium",
            8192,
        )
        assert f2 == {"custom_think_mode": "medium"}
    finally:
        clear_custom_reasoning_rules()
        WIRE_TRANSLATORS.unregister("custom_v2_wire")


def test_swap_10_llm_token_estimator_and_context_packer_plugin() -> None:
    """场景 10：单点替换 Token 估算器与自定义上下文装箱策略，settings/业务层零改动生效。"""
    from mica.knowledge.settings import estimate_text_tokens as st_est, pack_units as st_pack
    from mica.llm import PACKER_REGISTRY, register_packer, set_token_estimator

    set_token_estimator(lambda text: len(text) * 2)
    try:
        assert st_est("abcd") == 8
    finally:
        set_token_estimator(None)

    # 注册自定义每批最多 1 条的严格隔离装箱器
    register_packer(
        "one_per_shard",
        lambda units, **_kw: [[u] for u in units],
    )
    try:
        shards = st_pack(
            ["a", "b", "c"],
            fixed_tokens=10,
            input_budget=1000,
            output_budget=1000,
            est_out=50,
            measure=lambda _u, _b: 10,
            strategy="one_per_shard",
        )
        assert shards == [["a"], ["b"], ["c"]]
    finally:
        PACKER_REGISTRY.unregister("one_per_shard")


def test_swap_11_llm_model_pool_routing_strategy_plugin(tmp_path: Path) -> None:
    """场景 11：动态注册多模型池路由策略（如 cost_first），SettingsStore 配置归一化与调度自动识别。"""
    from mica.llm import POOL_STRATEGY_REGISTRY, register_pool_strategy

    register_pool_strategy(
        "cost_first_demo",
        lambda ctx: sorted(ctx.models, key=lambda m: float(m.get("unit_cost", 999.0))),
    )
    try:
        cfg = SettingsStore._normalize_app_configs({"writing": {"strategy": "cost_first_demo"}})
        assert cfg["writing"]["strategy"] == "cost_first_demo"

        ws = WorkspaceStore(tmp_path)
        ws.open()
        st = SettingsStore(ws)
        st.open()
        models = [
            {"uid": "expensive", "unit_cost": 15.0},
            {"uid": "cheap", "unit_cost": 0.5},
            {"uid": "mid", "unit_cost": 3.0},
        ]
        pool = {
            "apps": {"writing": ["expensive", "cheap", "mid"]},
            "app_configs": {"writing": {"strategy": "cost_first_demo"}},
        }
        routed = st._app_pool(pool, "writing", models)
        assert [m["uid"] for m in routed] == ["cheap", "mid", "expensive"]
    finally:
        POOL_STRATEGY_REGISTRY.unregister("cost_first_demo")


def test_swap_12_config_file_drops_in_new_llm_provider_zero_code(tmp_path: Path) -> None:
    """场景 12：零 Python 改动，仅丢入一个 TOML 配置文件即可接入全新大模型厂商（预设+思考规则+计费全自动生效）。"""
    from mica.knowledge.model_pricing import clear_custom_pricing_rules, resolve_pricing
    from mica.llm import (
        clear_custom_providers,
        clear_custom_reasoning_rules,
        request_fields,
    )

    pdir = tmp_path / "llm_providers"
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "xai_grok.toml").write_text(
        'id = "xai_grok"\n'
        'name = "xAI Grok"\n'
        'provider = "xai"\n'
        'protocol = "openai"\n'
        'base_url = "https://api.x.ai/v1"\n'
        'default_env = "XAI_API_KEY"\n'
        'hosts = ["api.x.ai", "xai-proxy.corp.internal"]\n\n'
        "[[reasoning_rules]]\n"
        'pattern = "grok-4"\n'
        'wire = "effort"\n'
        'levels = ["low", "medium", "high"]\n'
        "mandatory = false\n\n"
        "[[reasoning_rules]]\n"
        'pattern = "grok-num"\n'
        'wire = "template"\n'
        "[reasoning_rules.payload_map]\n"
        "off = { think_level = 0 }\n"
        "low = { think_level = 1 }\n"
        "medium = { think_level = 2 }\n"
        "high = { think_level = 3 }\n\n"
        "[[pricing]]\n"
        'prefix = "grok-4"\n'
        "input_per_1m = 21.75\n"
        "output_per_1m = 108.75\n",
        encoding="utf-8",
    )

    try:
        ws = WorkspaceStore(tmp_path)
        ws.open()
        st = SettingsStore(ws)
        st.open()

        # 1) 厂商预设自动出现在模型池 presets 中
        presets = st.get_model_pool()["presets"]
        assert any(p["id"] == "xai_grok" and p["default_env"] == "XAI_API_KEY" for p in presets)

        # 2) 官方域名与中转域名均自动命中 TOML 中声明的推理思考规则
        fields = request_fields("https://xai-proxy.corp.internal/v1", "openai", "grok-4-heavy", "on", "high", 8192)
        assert fields == {"reasoning_effort": "high"}
        # 非标字段名 + 整数档位也可 100% 通过 TOML payload_map 零代码映射
        assert request_fields("https://api.x.ai/v1", "openai", "grok-num-1", "off", "medium", 8192) == {"think_level": 0}
        assert request_fields("https://api.x.ai/v1", "openai", "grok-num-1", "on", "high", 8192) == {"think_level": 3}

        # 3) 计费模块自动命中 TOML 中声明的单价表
        price = resolve_pricing("grok-4-heavy")
        assert price.source == "registered" and price.input_per_1m == 21.75 and price.output_per_1m == 108.75
    finally:
        clear_custom_providers()
        clear_custom_reasoning_rules()
        clear_custom_pricing_rules()
