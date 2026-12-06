"""v0.1.1 问题复核补遗修复项合成回归测试（仅使用合成数据）。"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from mica.api import Route
from mica.api.sources import (
    discovery_processing_status,
    process_discovery,
    stop_discovery,
)
from mica.api.workspace import activate_profile
from mica.knowledge import budgets, model_usage
from mica.knowledge.discovery import DiscoveryService
from mica.knowledge.gate import VerificationGate
from mica.knowledge.profile import ProfileStore
from mica.knowledge.questions import QuestionStore
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.settings import SettingsStore
from mica.knowledge.sources import PublicFeedAdapter, SourceStore
from mica.knowledge.taste import TasteModelService
from mica.knowledge.usage import UsageStore
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore
from mica.mcp_server import MicaMCPService


def _make_world(tmp_path: Path) -> SimpleNamespace:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    profiles = ProfileStore(ws.connection)
    profiles.open()
    gate = VerificationGate(ws)
    gate.open()
    usage = UsageStore(ws)
    usage.open()
    settings = SettingsStore(ws, profile_provider=profiles.current)
    settings.open()
    knowledge = KnowledgeStore(ws, gate)
    knowledge.open()
    sources = SourceStore(ws, settings=settings)
    sources.open()
    questions = QuestionStore(ws, knowledge)
    questions.open()
    taste = TasteModelService(ws, profiles, usage, questions, settings)
    taste.open()
    discovery = DiscoveryService(ws, sources, settings, profile_provider=profiles.current)
    discovery.open()
    mcp = MicaMCPService(ws, knowledge, usage)
    return SimpleNamespace(
        workspace=ws,
        profiles=profiles,
        gate=gate,
        usage=usage,
        settings=settings,
        knowledge=knowledge,
        sources=sources,
        taste=taste,
        discovery=discovery,
        mcp=mcp,
    )


def _draft_and_review(
    profiles: ProfileStore, *, domains: list[str] | None = None, revision_id: str | None = None,
) -> str:
    snap = profiles.save(
        profile={
            "description": "合成测试画像描述",
            "occupation": "系统研究员",
            "goal": "验证系统边界",
            "domains": domains or ["AI工程学"],
            "depth": "practical",
            "languages": ["zh", "en"],
            "task_title": "合成边界任务",
            "task_question": "边界条件验证",
            "private_constraints": "",
            "output_kind": "research_memo",
        },
        revision_id=revision_id,
    )
    reviewed = profiles.review(revision_id=snap["draft"]["revision_id"], sources=[])
    return reviewed["draft"]["revision_id"]


def _publish_synthetic_page(
    world: SimpleNamespace,
    *,
    title: str,
    excerpt: str,
    conditions: str,
    visibility: str,
    request_id: str,
    domain: str = "AI工程学",
    page_id: str | None = None,
    base_revision_id: str | None = None,
    change_kind: str = "",
    allow_disputed: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    item = world.workspace.import_item(
        filename=f"{request_id}.txt",
        title=title,
        domain=domain,
        media_type="text/plain",
        data=excerpt.encode("utf-8"),
        text=excerpt,
        origin="user_provided",
        origin_url="https://example.org/pub" if visibility == "public_source" else None,
        visibility=visibility,
    )
    reviewed = world.workspace.review_item(item["id"], revision_id=item["revision_id"], excerpt=excerpt)
    page = world.knowledge.publish(
        item_id=item["id"],
        item_revision_id=reviewed["revision_id"],
        conditions=conditions,
        title=title,
        request_id=request_id,
        confirm=True,
        page_id=page_id,
        base_revision_id=base_revision_id,
        change_kind=change_kind,
        allow_disputed=allow_disputed,
    )
    return item, page


def test_mcp_all_six_primitives_enforce_p01_visibility(tmp_path: Path) -> None:
    world = _make_world(tmp_path)
    rev_id = _draft_and_review(world.profiles)
    world.profiles.activate(revision_id=rev_id)

    pub_item, pub_page = _publish_synthetic_page(
        world,
        title="Synthetic Public Cache Protocol",
        excerpt="Public KV cache quantization achieves 1.8x throughput on synthetic testbed.",
        conditions="Synthetic public workload >= 4k context",
        visibility="public_source",
        request_id="pub-1",
    )
    priv_item, priv_page = _publish_synthetic_page(
        world,
        title="Private Internal Secret Alpha",
        excerpt="Confidential internal token secret-alpha-991 must never leave local host.",
        conditions="Internal confidential hardware prototype only",
        visibility="local_only",
        request_id="priv-1",
    )
    # 混合派生：先前为 local_only，后续尝试用 public_source 覆盖更新，必须保持 local_only
    _, mixed_page = _publish_synthetic_page(
        world,
        title="Mixed Lineage Synthetic Page",
        excerpt="Public follow-up text attempting to overwrite private page.",
        conditions="Mixed public update",
        visibility="public_source",
        request_id="mixed-2",
        page_id=priv_page["id"],
        base_revision_id=priv_page["revision_id"],
    )
    assert mixed_page["visibility"] == "local_only"

    # 另一页先 public_source，再把底层资料降级为 local_only；read/MCP 必须立即拦截
    downgrade_item, downgrade_page = _publish_synthetic_page(
        world,
        title="Downgraded Synthetic Page",
        excerpt="Initially public synthetic benchmark result 77.2%.",
        conditions="Synthetic downgrade scenario",
        visibility="public_source",
        request_id="down-1",
    )
    # 降级该资料的「全部修订」：页面绑定的是 reviewed 修订，只随机翻一条（无 ORDER BY 的 SELECT）
    # 会偶发漏降，403 就不触发。
    with world.workspace.connection(write=True) as db:
        rows = db.execute(
            "SELECT revision_id, metadata FROM item_revisions WHERE item_id=?", (downgrade_item["id"],)
        ).fetchall()
        for row in rows:
            meta = json.loads(row["metadata"])
            meta["visibility"] = "local_only"
            db.execute(
                "UPDATE item_revisions SET metadata=? WHERE revision_id=?",
                (json.dumps(meta, ensure_ascii=False), row["revision_id"]),
            )

    # 公开争议页也应走公开路径，而私有页绝不参与 verify_statement
    _, disputed_priv = _publish_synthetic_page(
        world,
        title="Private Contradictory Token",
        excerpt="Confidential secret-alpha-991 contradicts public assumption.",
        conditions="Private contradict condition",
        visibility="local_only",
        request_id="priv-contra-1",
        change_kind="CONTRADICT",
        allow_disputed=True,  # 争议记录必须显式勾选，见 publish 的 409 门
    )
    assert disputed_priv["visibility"] == "local_only"

    # 公开条目仍正常可用
    assert world.mcp.get_knowledge(id=pub_page["id"])["entry"]["id"] == pub_page["id"]
    assert world.mcp.get_evidence(evidence_id=pub_item["id"])["evidence_id"] == pub_item["id"]
    search_pub = world.mcp.search_knowledge(query="quantization")
    assert [i["id"] for i in search_pub["items"]] == [pub_page["id"]]

    # 私有、混合派生、降级后与历史修订均禁止通过 get_knowledge / get_evidence 读取
    for blocked_page_id, ver in (
        (priv_page["id"], None),
        (mixed_page["id"], None),
        (mixed_page["id"], priv_page["revision_id"]),
        (downgrade_page["id"], None),
    ):
        with pytest.raises(WorkspaceError) as exc:
            world.mcp.get_knowledge(id=blocked_page_id, version=ver)
        assert exc.value.status == 403

    with pytest.raises(WorkspaceError) as exc_ev:
        world.mcp.get_evidence(evidence_id=priv_item["id"])
    assert exc_ev.value.status == 403

    # search_knowledge / list_changes / get_domain_brief / verify_statement 均不得泄露私有或混合页面
    for q in ("secret-alpha-991", "Mixed", "Downgraded"):
        assert world.mcp.search_knowledge(query=q)["items"] == []

    changes = world.mcp.list_changes(since_cursor=0)
    change_ids = {item["id"] for item in changes["items"]}
    assert pub_page["id"] in change_ids
    assert priv_page["id"] not in change_ids
    assert downgrade_page["id"] not in change_ids
    for item in changes["items"]:
        assert "sections" not in item and "claims" not in item

    brief = world.mcp.get_domain_brief(domain="AI工程学")
    brief_ids = {item["id"] for item in brief["items"]}
    assert pub_page["id"] in brief_ids
    assert priv_page["id"] not in brief_ids
    assert downgrade_page["id"] not in brief_ids

    v_res = world.mcp.verify_statement(statement="secret-alpha-991 confidential", domain="AI工程学")
    assert v_res["verdict"] == "unknown"
    assert v_res["supporting_evidence"] == []
    assert v_res["contradicting_evidence"] == []


def test_onboarding_activation_auto_screening_explicit_consent(tmp_path: Path) -> None:
    # 1. 无模型时禁止开启自动 AI 筛选（409）
    w1 = _make_world(tmp_path / "no_model")
    rev1 = _draft_and_review(w1.profiles)
    with pytest.raises(WorkspaceError) as exc:
        w1.profiles.activate(
            revision_id=rev1,
            local_collection_time="08:00",
            enable_auto_screening=True,
            has_ready_model=False,
        )
    assert exc.value.status == 409

    # 2. 有模型但未显式勾选：自动筛选保持关闭。
    # save(revision_id) 是乐观并发令牌：上一轮 activate 被拦后草稿仍在，
    # 必须传当前 draft/active 的 revision，None 只指「全新空白」状态。
    current = w1.profiles.snapshot()
    rev2 = _draft_and_review(
        w1.profiles, revision_id=(current["draft"] or current["active"])["revision_id"],
    )
    w1.profiles.activate(
        revision_id=rev2,
        local_collection_time="08:00",
        enable_auto_screening=False,
        has_ready_model=True,
    )
    assert w1.discovery.screening_status()["automatic_enabled"] is False

    # 3. API 层有可用模型且显式授权时：自动筛选开启
    w2 = _make_world(tmp_path / "with_model")
    w2.settings.save_model_pool(
        {
            "models": [
                {
                    "uid": "local-ollama",
                    "name": "Local Model",
                    "protocol": "ollama",
                    "base_url": "http://127.0.0.1:11434",
                    "model_id": "qwen2.5:7b",
                    "enabled": True,
                }
            ],
            "active_model_uid": "local-ollama",
        }
    )
    rev3 = _draft_and_review(w2.profiles)
    app = Starlette(routes=[Route("/api/v1/onboarding/activate", activate_profile, methods=["POST"])])
    app.state.workspace = w2.workspace
    app.state.profiles = w2.profiles
    app.state.settings = w2.settings
    app.state.sources = w2.sources
    app.state.taste = w2.taste
    client = TestClient(app)
    resp = client.post(
        "/api/v1/onboarding/activate",
        json={
            "revision_id": rev3,
            "local_collection_time": "08:00",
            "start_sources": False,
            "enable_auto_screening": True,
        },
    )
    assert resp.status_code == 200
    status = w2.discovery.screening_status()
    assert status["automatic_enabled"] is True
    assert status["model_ready"] is True


def test_manual_screening_api_returns_async_202_and_can_stop(tmp_path: Path) -> None:
    world = _make_world(tmp_path)
    rev = _draft_and_review(world.profiles)
    world.profiles.activate(revision_id=rev)

    gate = threading.Event()
    entered = threading.Event()

    def slow_process(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        entered.set()
        gate.wait(5)
        return {"processed": 0, "generated": 0, "filtered": 0}

    world.discovery._process = slow_process  # type: ignore[method-assign]
    app = Starlette(
        routes=[
            Route("/api/v1/discovery/process", discovery_processing_status, methods=["GET"]),
            Route("/api/v1/discovery/process", process_discovery, methods=["POST"]),
            Route("/api/v1/discovery/stop", stop_discovery, methods=["POST"]),
        ]
    )
    app.state.discovery = world.discovery
    client = TestClient(app)

    t0 = time.monotonic()
    r = client.post("/api/v1/discovery/process", json={"use_model": True})
    elapsed = time.monotonic() - t0
    assert r.status_code == 202
    assert elapsed < 1.5
    body = r.json()
    assert body["started"] is True and body["running"] is True

    assert entered.wait(2)
    s_resp = client.post("/api/v1/discovery/stop", json={})
    assert s_resp.status_code == 200
    assert s_resp.json()["stopped"] is True
    gate.set()


def test_cost_budget_blocks_unpriced_model_and_oversized_input(tmp_path: Path) -> None:
    world = _make_world(tmp_path)
    # configure 会自开写连接，不能在测试持有的事务里调用（会自锁 30s）
    with world.workspace.connection(write=True) as db:
        cfg = budgets.record(db)
    budgets.configure(
        world.workspace,
        {"revision_id": cfg["revision_id"], "limits": {"cost": 0.05}},
    )

    # 未定价模型在开启金额上限时禁止以 0 元绕过
    with world.workspace.connection(write=True) as db:
        with pytest.raises(WorkspaceError) as exc:
            budgets.reserve(db, "model", 1, model_id="sensenova-6.8-flash-lite", protocol="openai")
        assert exc.value.status == 409

    # 显式设为 0 单价的自定义模型可放行
    with world.workspace.connection(write=True) as db:
        res = budgets.reserve(
            db,
            "model",
            1,
            model_id="sensenova-6.8-flash-lite",
            protocol="openai",
            custom_pricing={"input_per_1m": 0.0, "output_per_1m": 0.0},
            estimated_input_tokens=1000,
        )
        assert res["used"] == 1

    # 已定价模型：累计 0 + 本次估算输入成本 > 0.05 提前熔断
    with world.workspace.connection(write=True) as db:
        with pytest.raises(budgets.BudgetExhausted) as exc_cost:
            budgets.reserve(
                db,
                "model",
                1,
                model_id="gpt-4o",
                protocol="openai",
                estimated_input_tokens=10_000,  # 10k * 18.13 / 1M = 0.1813 > 0.05
            )
        assert exc_cost.value.reason == "cost"

    # today_cost 返回未定价模型告警清单
    model_usage.record(
        world.workspace,
        day=budgets._now()[:10],
        model_id="unknown-model-x",
        protocol="openai",
        usage={"prompt_tokens": 100, "completion_tokens": 50},
    )
    with world.workspace.connection() as db:
        info = model_usage.today_cost(db, budgets._now()[:10])
        assert "unknown-model-x" in info["unpriced_models"]
    assert "unknown-model-x" in world.settings.budget_summary()["cost"]["unpriced_models"]


def test_rss_adapter_upgrades_http_entry_links_like_ietf() -> None:
    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
      <channel>
        <title>IETF Blog</title>
        <item>
          <title>Synthetic IETF Transport Update</title>
          <link>http://www.ietf.org/blog/synthetic-transport-update/</link>
          <description>Detailed specification update on congestion control signaling.</description>
        </item>
      </channel>
    </rss>"""
    items = PublicFeedAdapter.parse(xml, "https://www.ietf.org/blog/feed/")
    assert len(items) == 1
    assert items[0]["url"] == "https://www.ietf.org/blog/synthetic-transport-update/"
