"""Step 3 综合验证：MCP 注册表与技能工具暴露、SettingsStore 三域拆分与 Taste 无状态评分引擎解耦。"""

from __future__ import annotations

from pathlib import Path

import pytest

from mica.core.primitives import WorkspaceError
from mica.knowledge.gate import VerificationGate
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.settings import SettingsStore
from mica.knowledge.settings_ops import AutonomyAndChannelsMixin
from mica.knowledge.settings_prompts import DomainPromptsMixin
from mica.knowledge.settings_tavily import TavilyPoolMixin
from mica.knowledge.taste import TasteModelService
from mica.knowledge.taste_scoring import prepare_taste_lookup, scoped_concepts, score_cluster_with_taste
from mica.knowledge.usage import UsageStore
from mica.knowledge.workspace import KINDS, WorkspaceStore
from mica.mcp_server import MicaMCPService


def test_mcp_registry_exposes_skills_and_supports_dynamic_tool_registration(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    gate = VerificationGate(ws)
    gate.open()
    kn = KnowledgeStore(ws, gate)
    kn.open()
    us = UsageStore(ws)
    us.open()

    mcp = MicaMCPService(ws, kn, us)
    tool_names = {t["name"] for t in mcp.list_tools()}
    assert {
        "search_knowledge",
        "get_knowledge",
        "get_evidence",
        "list_changes",
        "get_domain_brief",
        "verify_statement",
        "list_skills",
        "get_skill",
    }.issubset(tool_names)

    # 通过 JSON-RPC 调用 list_skills 与 get_skill
    list_resp = mcp.handle_jsonrpc(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_skills", "arguments": {"slot": "reader"}}}
    )
    reader_names = {s["name"] for s in list_resp["result"]["structuredContent"]["slots"]["reader"]}
    assert reader_names == {"default_tech", "academic_paper", "earnings_report"}

    get_resp = mcp.handle_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "get_skill", "arguments": {"slot": "studio", "name": "slide_deck"}},
        }
    )
    skill_data = get_resp["result"]["structuredContent"]
    assert skill_data["name"] == "slide_deck"
    assert "一页一结论" in skill_data["body"]

    # 动态注册自定义 MCP 工具，无需修改 mcp_server.py
    mcp.register_tool(
        {
            "name": "ping_custom",
            "description": "动态注册测试工具",
            "inputSchema": {"type": "object", "properties": {"msg": {"type": "string"}}},
        },
        lambda args: {"pong": str(args.get("msg", ""))},
    )
    rpc_list = mcp.handle_jsonrpc({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    assert any(t["name"] == "ping_custom" for t in rpc_list["result"]["tools"])
    assert mcp.call_tool("ping_custom", {"msg": "mica"}) == {"pong": "mica"}

    with pytest.raises(WorkspaceError) as exc_info:
        mcp.call_tool("nonexistent_tool", {})
    assert exc_info.value.status == 404


def test_settings_store_domain_mixins_work_end_to_end(tmp_path: Path) -> None:
    assert issubclass(SettingsStore, TavilyPoolMixin)
    assert issubclass(SettingsStore, DomainPromptsMixin)
    assert issubclass(SettingsStore, AutonomyAndChannelsMixin)

    ws = WorkspaceStore(tmp_path)
    ws.open()
    settings = SettingsStore(ws)
    settings.open()

    tavily_status = settings.get_tavily_pool_status()
    assert "keys" in tavily_status
    prompts = settings.get_domain_prompts()
    assert "prompts" in prompts["value"]
    autonomy = settings.get_autonomy()
    assert autonomy["value"]["mode"] in ("auto_default", "manual_strict")
    channels = settings.get_studio_channels()
    assert "ppt" in channels


def test_taste_scoring_runs_stateless_without_sqlite() -> None:
    taste_state = {
        "depth_floor": 2,
        "topics": [{"name": "ai_infra", "parent_domain": "AI Systems", "affinity": 0.85, "evidence_count": 5}],
        "concepts": [{"concept": "vllm", "domain": "AI Systems", "weight": 0.6}],
        "rules": [],
    }
    assert isinstance(scoped_concepts(taste_state), list)
    lookup = prepare_taste_lookup(taste_state)
    score = score_cluster_with_taste(
        {
            "title": "vLLM PagedAttention kernel optimization",
            "summary": "Deep dive into KV cache throughput and latency",
            "domain": "AI Systems",
            "depth": 3,
            "score": 8.0,
        },
        lookup,
    )
    assert isinstance(score, dict)
    assert "taste_score" in score or "score" in score or len(score) > 0


def test_source_adapter_plugin_registry_dynamic_extension(tmp_path: Path) -> None:
    """验证 sources.py 已接入 PluginRegistry，支持运行时注册新采集适配器并被 SourceStore.add 接受。"""
    from mica.knowledge.sources import (
        SOURCE_ADAPTER_REGISTRY,
        SourceStore,
        list_source_adapters,
    )
    from mica.knowledge.workspace import KINDS, WorkspaceStore

    assert {"rss", "web", "academic_arxiv", "openalex", "pubmed_eutils", "git_releases", "tavily_search"}.issubset(
        set(SOURCE_ADAPTER_REGISTRY.names())
    )
    assert "rss" in list_source_adapters()

    class _DummyAdapter:
        def fetch(self, url: str):
            return [{"title": "demo", "url": url, "summary": "ok", "published_at": None}]

    ws = WorkspaceStore(tmp_path)
    ws.open()
    store = SourceStore(ws)
    store.open()
    store.register_adapter("custom_proto", _DummyAdapter())
    assert "custom_proto" in store.list_adapter_names()
    assert "custom_proto" in store.get_adapters()


def test_studio_service_sunk_share_html_and_wechat_resolver(tmp_path: Path) -> None:
    """验证 studio_service 下沉后的 HTML 分享渲染与微信图床路径解析无需 Starlette 即可运行。"""
    from types import SimpleNamespace
    from mica.knowledge.studio_service import make_wechat_image_resolver, render_output_share_html
    from mica.knowledge.workspace import KINDS, WorkspaceStore

    ws = WorkspaceStore(tmp_path)
    ws.open()
    out = ws.create_output(
        kind=next(iter(KINDS)),
        title="Optical Interconnect Architecture",
        source_id=None,
        request_id="test-share-1",
        task_profile={"id": "p1", "revision_id": "r1", "profile": {"task_title": "Optical Research", "goal": "Architecture", "occupation": "Architect", "domains": ["AI"], "depth": "expert", "languages": ["zh"], "task_question": "How to scale?", "private_constraints": ""}},
        generated_body="# Optical Interconnect Architecture\n\nKey findings.",
        generated_title="Optical Interconnect Architecture",
    )
    oid = out["output"]["id"]
    state = SimpleNamespace(workspace=ws)
    rendered = render_output_share_html(state, oid)
    assert rendered["title"] == "Optical Interconnect Architecture"
    assert rendered["filename"].endswith(".html")
    assert "Optical Interconnect Architecture" in rendered["html"]

    resolver = make_wechat_image_resolver(ws)
    assert resolver("https://example.com/non-local.png") is None


def test_mcp_skill_schema_slots_and_packaging_guards() -> None:
    """回归门禁：MCP 技能工具 Schema 枚举与原生/Wheel 打包清单不得与 skills/builtin 漂移。"""
    import fnmatch
    from pathlib import Path
    from mica.mcp_server import TOOLS as MCP_TOOLS
    from mica.skills.spec import VALID_SKILL_SLOTS

    tools_by_name = {t["name"]: t for t in MCP_TOOLS}
    for name in ("list_skills", "get_skill"):
        enum = tools_by_name[name]["inputSchema"]["properties"]["slot"]["enum"]
        assert enum == list(VALID_SKILL_SLOTS), f"{name} schema slot enum drifted: {enum}"

    repo_root = Path(__file__).resolve().parents[2]
    build_sh = (repo_root / "build.sh").read_text(encoding="utf-8")
    assert "mica/skills/builtin" in build_sh, "build.sh missing --add-data for mica/skills/builtin"

    pyproject = (repo_root / "backend" / "pyproject.toml").read_text(encoding="utf-8")
    assert "skills/builtin/*/*/SKILL.md" in pyproject
    assert "skills/builtin/*/*/references/*.md" in pyproject

    builtin_root = repo_root / "backend" / "mica" / "skills" / "builtin"
    md_files = sorted(p.relative_to(repo_root / "backend" / "mica").as_posix() for p in builtin_root.rglob("*.md"))
    assert len(md_files) >= 14
    patterns = ("skills/builtin/*/*/SKILL.md", "skills/builtin/*/*/references/*.md")
    uncovered = [f for f in md_files if not any(fnmatch.fnmatch(f, pat) for pat in patterns)]
    assert not uncovered, f"Builtin skill files not covered by pyproject.toml package-data: {uncovered}"


def test_canonical_signal_url_matches_article_key_for_http_arxiv() -> None:
    """回归门禁：intelligence_feed 与 usage 对 http://arxiv.org/...v2 必须输出一致的规范键。"""
    from mica.knowledge.intelligence_feed import canonical_signal_url
    from mica.knowledge.usage import canonical_article_key

    raw = "http://arxiv.org/abs/2401.12345v2?utm_source=rss"
    expected = "https://arxiv.org/abs/2401.12345"
    assert canonical_signal_url(raw) == expected
    assert canonical_article_key(url=raw) == expected


def test_verify_statement_requires_every_term_and_ignores_edge_punctuation(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    gate = VerificationGate(ws)
    gate.open()
    kn = KnowledgeStore(ws, gate)
    kn.open()
    us = UsageStore(ws)
    us.open()
    for title, text, excerpt in (
        ("UEC Spraying Spec", "Ultra Ethernet defines packet spraying for AI clusters.", "packet spraying for AI clusters"),
        ("硅光工艺白皮书", "硅光集成电路工艺已达量产标准，波导损耗低于每厘米零点五分贝。", "硅光集成电路工艺已达量产标准"),
    ):
        item = ws.import_item(filename=f"{title}.md", title=title, domain="Networking", media_type="text/markdown", data=text.encode(), text=text, visibility="public_source")
        reviewed = ws.review_item(item["id"], revision_id=item["revision_id"], excerpt=excerpt)
        kn.publish(item_id=item["id"], item_revision_id=reviewed["revision_id"], conditions="AI clusters", request_id=title, confirm=True, title=title)
    mcp = MicaMCPService(ws, kn, us)

    def verdict(statement: str) -> str:
        resp = mcp.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "verify_statement", "arguments": {"statement": statement}}})
        return resp["result"]["structuredContent"]["verdict"]

    assert verdict("packet spraying is forbidden in AI clusters") == "unknown"  # 旧口径过半词命中，否定句被判 supported
    assert verdict("packet spraying in machine learning clusters") == "unknown"
    assert verdict("packet spraying for AI clusters.") == "supported"
    assert verdict("硅光集成电路工艺已达量产标准。") == "supported"
