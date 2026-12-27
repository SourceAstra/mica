"""专题研究工作台 (TopicResearchService) 与领域无关深挖意图回归单测（纯本地替身，不触外网）。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from mica.knowledge.deep_intel import DeepIntelService, _build_public_queries, _intent_cfg
from mica.knowledge.gate import VerificationGate
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.settings import SettingsStore
from mica.knowledge.sources import DomainBranchStore, SourceStore
from mica.knowledge.topic_research import TopicResearchService
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore
from mica.main import create_app



_MOCK_SYNTHESIS_JSON = (
    '{"overview":{"headline":"模型综合判断：库内基线与外网实测形成互补。","bullets":["要点1"]},'
    '"deep":{"headline":"关键参数拆解完成。","bullets":["参数1"]},'
    '"debate":{"headline":"存在高负载边界分歧。","bullets":["分歧1"]},'
    '"comparison_matrix":[{"dimension":"延迟表现","summary":"长流低功耗、短流切换受限","evidence_source":"库内+外网"}]}'
)


def _enable_mock_model(settings: Any, monkeypatch: pytest.MonkeyPatch | None = None) -> None:
    fake_pool = lambda: {"models": [{"uid": "m-test", "enabled": True, "api_key_configured": True}]}
    fake_invoke = lambda **_kw: {"reply": _MOCK_SYNTHESIS_JSON}
    if monkeypatch is not None:
        monkeypatch.setattr(settings, "get_model_pool", fake_pool)
        monkeypatch.setattr(settings, "invoke_pool_model", fake_invoke)
    else:
        settings.get_model_pool = fake_pool
        settings.invoke_pool_model = fake_invoke

def _setup(tmp_path: Path) -> SimpleNamespace:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    gate = VerificationGate(ws)
    gate.open()
    settings = SettingsStore(ws)
    settings.open()
    knowledge = KnowledgeStore(ws, gate)
    knowledge.open()
    sources = SourceStore(ws, settings=settings)
    sources.open()
    branches = DomainBranchStore(ws)
    branches.open()
    deep_intel = DeepIntelService(ws, settings, sources, knowledge)
    deep_intel.open()
    topic_research = TopicResearchService(ws, branches, deep_intel, settings)
    topic_research.open()
    return SimpleNamespace(
        workspace=ws,
        settings=settings,
        knowledge=knowledge,
        sources=sources,
        branches=branches,
        deep_intel=deep_intel,
        topic_research=topic_research,
    )


def _publish_doc(
    env: SimpleNamespace,
    *,
    title: str,
    excerpt: str,
    domain: str,
    req_id: str,
    claims: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    item = env.workspace.import_item(
        filename=f"{req_id}.txt",
        title=title,
        domain=domain,
        media_type="text/plain",
        data=excerpt.encode("utf-8"),
        text=excerpt,
        origin="user_provided",
        origin_url=f"https://example.org/{req_id}",
        visibility="public_source",
    )
    rev = env.workspace.review_item(item["id"], revision_id=item["revision_id"], excerpt=excerpt)
    return env.knowledge.publish(
        item_id=item["id"],
        item_revision_id=rev["revision_id"],
        conditions="测试基线条件",
        title=title,
        request_id=req_id,
        confirm=True,
        claims=claims,
    )


def _insert_finding(
    ws: WorkspaceStore,
    *,
    branch_id: str,
    domain: str,
    branch_name: str,
    title: str,
    impact: str = "counter_evidence",
    summary: str = "外网实测反例指出高负载下延迟显著上升。",
    key_params: str = "P99 延迟 1.8ms，吞吐下降 22%",
    fid: str | None = None,
) -> str:
    finding_id = fid or f"fnd-{branch_id[:8]}-{abs(hash((title, impact))) % 100000}"
    with ws.connection(write=True) as conn:
        conn.execute(
            """
            INSERT INTO deep_intel_findings (
                id, target_type, target_id, target_title, domain, title, url, source, published_at,
                impact, evidence_level, key_params, summary, why_relevant, suggested_action,
                status, kept_item_id, created_at
            ) VALUES (?, 'branch', ?, ?, ?, ?, ?, ?, ?, ?, 'primary', ?, ?, ?, '', 'new', '', '2026-12-16T00:00:00Z')
            """,
            (
                finding_id,
                branch_id,
                branch_name,
                domain,
                title,
                f"https://example.org/{finding_id}",
                "arXiv",
                "2026-12-10",
                impact,
                key_params,
                summary,
                "与当前专题基线直接相关",
            ),
        )
    return finding_id


def test_build_public_queries_supports_domain_agnostic_intents() -> None:
    q_ev = _build_public_queries("OCS 光交换", "高速互连", "", intent="evidence")
    q_latest = _build_public_queries("OCS 光交换", "高速互连", "", intent="latest")
    q_debate = _build_public_queries("OCS 光交换", "高速互连", "", intent="debate")

    flat_ev = " ".join(f"{a} {b}" for a, b in q_ev)
    flat_latest = " ".join(f"{a} {b}" for a, b in q_latest)
    flat_debate = " ".join(f"{a} {b}" for a, b in q_debate)
    assert "benchmark" in flat_ev or "实测" in flat_ev
    assert "2026" in flat_latest or "最新" in flat_latest
    assert "criticism" in flat_debate or "alternative" in flat_debate
    # 领域无关：不包含硬编码职业角色或 RFC 专属词
    for flat in (flat_ev, flat_latest, flat_debate):
        assert "RFC" not in flat
        assert "研发工程师" not in flat
        assert "商务" not in flat


def test_hunt_forwards_intent_and_dynamic_year(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _setup(tmp_path)
    branch = env.branches.create(domain="高速互连", name="CPO 共封装光学", keywords=["CPO"])
    captured: list[dict[str, Any]] = []

    def fake_stream(**kwargs: Any):
        captured.append(kwargs)
        yield {"type": "done", "found": 0}

    monkeypatch.setattr(env.deep_intel, "hunt_stream", fake_stream)
    env.deep_intel.hunt(target_type="branch", target_id=branch["id"], intent="debate")
    assert captured and captured[0]["intent"] == "debate"
    assert str(_intent_cfg("latest")[0]).startswith("20")


def test_topic_merge_zero_duplication_and_cache_lifecycle(tmp_path: Path) -> None:
    env = _setup(tmp_path)
    _publish_doc(
        env,
        title="OCS 与 EPS 混合架构的时延与功耗权衡",
        excerpt="OCS 光交换在长流场景功耗降低 45%，但微秒级切换仍是短流瓶颈。",
        domain="高速互连",
        req_id="ocs-1",
    )
    _publish_doc(
        env,
        title="大规模 AI 集群中 OCS 光交换部署实践",
        excerpt="对比 MEMS 与液晶光开关的切换延迟、插损与可靠性。",
        domain="高速互连",
        req_id="ocs-2",
    )

    # 1. 创建专题后，单专题查询应自动关联该专栏的库内证据
    branch = env.branches.create(domain="高速互连", name="OCS 光交换架构演进", keywords=["OCS", "EPS"])
    branch_id = branch["id"]
    first = env.topic_research.get_topic(branch_id)
    assert first["column_name"] == "高速互连"
    assert first["branch_id"] == branch_id
    assert len(first["vault_evidence"]) >= 2

    # 3. 未调大模型时 synthesis 必须为 None（不拼接假结论）；未配置模型调用应显式报错
    assert first["synthesis"] is None
    with pytest.raises(WorkspaceError, match="尚未配置") as exc:
        env.topic_research.synthesize_topic(branch_id, force=False)
    assert exc.value.status == 409

    # 配置模型后触发大模型合流研判 + SQLite 缓存命中
    _enable_mock_model(env.settings)
    syn1 = env.topic_research.synthesize_topic(branch_id, force=False)
    assert syn1["cached"] is False
    assert syn1["synthesis"]["mode"] == "model"
    assert {"overview", "deep", "debate"}.issubset(syn1["synthesis"].keys())
    ev_hash_1 = first["evidence_hash"]
    assert ev_hash_1

    syn2 = env.topic_research.synthesize_topic(branch_id, force=False)
    assert syn2["cached"] is True



    # 4. 写入一条外网冲突证据后，evidence_hash 变化并自动刷新合成，conflict_count 增加
    _insert_finding(
        env.workspace,
        branch_id=branch_id,
        domain="高速互连",
        branch_name=first["title"],
        title="微秒级突发流量下 OCS 丢包实测反例",
        impact="counter_evidence",
    )
    detail = env.topic_research.get_topic(branch_id)
    assert detail is not None
    assert detail["conflict_count"] == 1
    assert detail["evidence_hash"] != ev_hash_1


def test_topic_briefs_domain_agnostic(tmp_path: Path) -> None:
    env = _setup(tmp_path)
    _publish_doc(
        env,
        title="固态电池界面阻抗优化路径",
        excerpt="硫化物电解质离子电导率高，但空气稳定性差且界面副反应明显。",
        domain="新能源材料",
        req_id="bat-1",
    )
    branch = env.branches.create(domain="新能源材料", name="固态电池界面阻抗", keywords=["硫化物", "界面阻抗"])
    _insert_finding(
        env.workspace,
        branch_id=branch["id"],
        domain="新能源材料",
        branch_name="固态电池界面阻抗",
        title="2026 量产级卤化物涂层降低阻抗 38%",
        impact="data_update",
        summary="卤化物缓冲层在 1000 次循环后保持 88% 容量。",
        key_params="循环 1000 次保持率 88%",
    )

    for fmt in ("one_pager", "comparison_matrix", "presentation_outline"):
        brief = env.topic_research.generate_brief(branch["id"], fmt=fmt)
        assert brief["format"] == fmt
        assert "固态电池界面阻抗" in brief["markdown"]
        assert "RFC" not in brief["markdown"]


def test_topics_api_endpoints_and_keep_invalidates_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MICA_DATA_DIR", str(tmp_path))
    app = create_app()
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        # 激活测试画像以通过 onboarding 守卫
        saved = app.state.profiles.save(profile={"domains": ["消费零售"], "research_focus": ["前置仓"], "discovery_directions": []})
        reviewed = app.state.profiles.review(revision_id=saved["draft"]["revision_id"])
        app.state.profiles.activate(revision_id=reviewed["draft"]["revision_id"])

        # 创建专题分支
        r = client.post(
            "/api/v1/domains/branches",
            json={"domain": "消费零售", "name": "即时零售前置仓模型", "keywords": ["履约成本", "损耗率"]},
        )
        assert r.status_code == 200
        branch_id = r.json()["branch"]["id"]



        # GET /api/v1/topics/{id}
        r_detail = client.get(f"/api/v1/topics/{branch_id}")
        assert r_detail.status_code == 200
        assert r_detail.json()["topic"]["title"] == "即时零售前置仓模型"

        # 未调大模型时 GET /api/v1/topics/{id} 返回 synthesis=None（不拼接假研判）
        assert r_detail.json()["topic"]["synthesis"] is None

        # 无证据/无模型时 POST /synthesize 拒绝拼接假结论；有证据且配置模型后正常返回 model 研判并写入缓存
        assert client.post(f"/api/v1/topics/{branch_id}/synthesize", json={"force": False}).status_code == 400
        _insert_finding(
            app.state.workspace,
            branch_id=branch_id,
            domain="消费零售",
            branch_name="即时零售前置仓模型",
            title="前置仓冷链损耗基准",
            impact="data_update",
            summary="冷链闭环将生鲜损耗率压降至 2.1%。",
            key_params="生鲜损耗率 2.1%",
            fid="fnd-seed-1",
        )
        _enable_mock_model(app.state.settings, monkeypatch)
        r_syn = client.post(
            f"/api/v1/topics/{branch_id}/synthesize",
            json={"force": False, "vault_ids": [], "finding_ids": ["fnd-seed-1"]},
        )
        assert r_syn.status_code == 200
        assert r_syn.json()["synthesis"]["mode"] == "model"
        assert r_syn.json()["synthesis"]["selected_counts"] == {"vault": 0, "findings": 1}
        assert {"overview", "deep", "debate"}.issubset(r_syn.json()["synthesis"].keys())

        # POST /api/v1/topics/{id}/brief
        r_brief = client.post(f"/api/v1/topics/{branch_id}/brief", json={"format": "comparison_matrix"})
        assert r_brief.status_code == 200
        assert "对比分析表" in r_brief.json()["markdown"]

        # 重点追踪（lock）、归档与恢复通过基线 /domains/branches 与单专题详情正常反映
        assert client.post(f"/api/v1/domains/branches/{branch_id}/lock", json={"locked": True}).status_code == 200
        assert client.get(f"/api/v1/topics/{branch_id}").json()["topic"]["locked"] is True
        assert client.post(f"/api/v1/domains/branches/{branch_id}/lock", json={"locked": False}).status_code == 200
        assert client.post(f"/api/v1/domains/branches/{branch_id}/archive", json={}).status_code == 200
        assert client.get(f"/api/v1/topics/{branch_id}").json()["topic"]["status"] == "archived"
        assert client.post(f"/api/v1/domains/branches/{branch_id}/restore", json={}).status_code == 200
        assert client.get(f"/api/v1/topics/{branch_id}").json()["topic"]["status"] == "hunting" 

        # POST /api/v1/deep-intel/stream 应正常响应 SSE（不会 405）
        r_stream = client.post(
            "/api/v1/deep-intel/stream",
            json={"target_type": "branch", "target_id": branch_id, "intent": "evidence"},
        )
        assert r_stream.status_code == 200
        assert "event: done" in r_stream.text

        # 写入外网证据并收纳入库 -> 应失效合成缓存
        ws = app.state.workspace
        _insert_finding(
            ws,
            branch_id=branch_id,
            domain="消费零售",
            branch_name="即时零售前置仓模型",
            title="区域前置仓盈亏平衡实测",
            impact="new_evidence",
            summary="日均单量超过 1200 单时单均履约成本降至 4.2 元。",
            key_params="日均 1200 单 / 4.2 元",
            fid="fnd-keep-1",
        )
        with ws.connection() as conn:
            before_cache = conn.execute(
                "SELECT COUNT(*) FROM topic_synthesis_cache WHERE topic_key = ?", (branch_id,)
            ).fetchone()[0]
        assert before_cache == 1

        # 未取回原文时，require_original=True 必须拒绝直接存入智库
        r_keep_block = client.post("/api/v1/deep-intel/fnd-keep-1/keep", json={"require_original": True})
        assert r_keep_block.status_code == 409

        # 通过统一阅读器（reading_sources）取回正文
        from mica.knowledge import web_capture
        monkeypatch.setattr(
            web_capture,
            "capture",
            lambda url, **_kw: SimpleNamespace(
                text="通过统一阅读器取回的完整外网正文：日均 1200 单时履约成本降至 4.2 元。",
                html="<html><body><p>通过统一阅读器取回的完整外网正文</p></body></html>",
                url=url,
                opened_url=url,
                resolved_url=url,
            ),
        )
        r_prep = client.post(
            "/api/v1/reader/candidate/fnd-keep-1/prepare",
            json={"mode": "full", "strict": True, "preserve_external": True},
        )
        assert r_prep.status_code == 200
        assert r_prep.json()["prepared"] is True

        # 取回后列表标记 has_original=True，此时 require_original=True 可存入智库且直接复用已取回原文
        f_list = client.get("/api/v1/deep-intel?target_type=branch").json()["findings"]
        assert next(x for x in f_list if x["id"] == "fnd-keep-1")["has_original"] is True
        r_keep = client.post("/api/v1/deep-intel/fnd-keep-1/keep", json={"require_original": True})
        assert r_keep.status_code == 200
        kept_item_id = r_keep.json()["kept_item_id"]
        assert kept_item_id
        with ws.connection() as conn:
            after_cache = conn.execute(
                "SELECT COUNT(*) FROM topic_synthesis_cache WHERE topic_key = ?", (branch_id,)
            ).fetchone()[0]
        assert after_cache == 0

        # 已入智库的证据点击「忽略」：仅从本专题证据链移出，不删除智库文章，且不产生负向品味事件
        r_detach = client.post("/api/v1/deep-intel/fnd-keep-1/dismiss", json={})
        assert r_detach.status_code == 200
        assert r_detach.json()["detached"] is True
        assert r_detach.json()["status"] == "kept"
        f_list_after = client.get("/api/v1/deep-intel?target_type=branch").json()["findings"]
        assert all(x["id"] != "fnd-keep-1" for x in f_list_after)
        assert ws.get_item(kept_item_id)["item"]["id"] == kept_item_id
        with ws.connection() as conn:
            dismiss_events = conn.execute(
                "SELECT COUNT(*) FROM usage_events WHERE target_id='fnd-keep-1' AND action='deep_intel_dismiss'"
            ).fetchone()[0]
        assert dismiss_events == 0

        # 未入智库的噪声证据点击「忽略」：直接标记 dismissed 并记录负向品味事件
        _insert_finding(
            ws,
            branch_id=branch_id,
            domain="消费零售",
            branch_name="即时零售前置仓模型",
            title="无关噪声推文",
            impact="new_evidence",
            fid="fnd-noise-1",
        )
        r_noise = client.post("/api/v1/deep-intel/fnd-noise-1/dismiss", json={})
        assert r_noise.status_code == 200
        assert r_noise.json()["detached"] is False
        assert r_noise.json()["status"] == "dismissed"
        with ws.connection() as conn:
            noise_events = conn.execute(
                "SELECT COUNT(*) FROM usage_events WHERE target_id='fnd-noise-1' AND action='deep_intel_dismiss'"
            ).fetchone()[0]
        assert noise_events == 1

        # POST /api/v1/topics/{id}/brief/push-mobile：未配对手机通道时提示 400，配对后走 ChannelHub 推送成功
        r_push_unready = client.post(f"/api/v1/topics/{branch_id}/brief/push-mobile", json={"format": "one_pager"})
        assert r_push_unready.status_code == 400
        pushed_payloads: list[tuple[str, str]] = []
        monkeypatch.setattr(
            app.state.channel_hub,
            "list_channels",
            lambda: [{"manifest": {"id": "feishu", "name": "飞书"}, "config": {"enabled": True, "allowed_peers": ["u1"]}, "status": {"running": True}}],
        )
        monkeypatch.setattr(
            app.state.channel_hub,
            "push_markdown",
            lambda cid, text, **_kw: (pushed_payloads.append((cid, text)) or {"ok": True, "channel_id": cid, "channel_name": "飞书", "peer_id": "u1", "message_id": "m1"}),
        )
        r_push_ok = client.post(f"/api/v1/topics/{branch_id}/brief/push-mobile", json={"format": "one_pager"})
        assert r_push_ok.status_code == 200
        assert r_push_ok.json()["channel_name"] == "飞书"
        assert len(pushed_payloads) == 1 and "即时零售前置仓模型" in pushed_payloads[0][1]


def test_topic_not_found_404_subset_cache_and_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MICA_DATA_DIR", str(tmp_path))
    app = create_app()
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        saved = app.state.profiles.save(profile={"domains": ["算力网络"], "research_focus": ["智算"], "discovery_directions": []})
        reviewed = app.state.profiles.review(revision_id=saved["draft"]["revision_id"])
        app.state.profiles.activate(revision_id=reviewed["draft"]["revision_id"])

        assert client.get("/api/v1/topics/nonexistent").status_code == 404

        b1 = client.post("/api/v1/domains/branches", json={"domain": "算力网络", "name": "专题A"}).json()["branch"]["id"]
        b2 = client.post("/api/v1/domains/branches", json={"domain": "算力网络", "name": "专题B"}).json()["branch"]["id"]
        _insert_finding(app.state.workspace, branch_id=b1, domain="算力网络", branch_name="专题A", title="证据A1", fid="fnd-a1")
        _insert_finding(app.state.workspace, branch_id=b1, domain="算力网络", branch_name="专题A", title="证据A2", fid="fnd-a2")
        _insert_finding(app.state.workspace, branch_id=b2, domain="算力网络", branch_name="专题B", title="证据B1", fid="fnd-b1")

        # branches 接口返回 accurate finding_count
        br_list = client.get("/api/v1/domains/branches").json()["branches"]
        counts = {b["id"]: b["finding_count"] for b in br_list}
        assert counts[b1] == 2 and counts[b2] == 1

        # 自定义子集跑研判后，GET /topics/{id} 与 /brief 仍保留结果，且矩阵竖线/换行自动转义
        _enable_mock_model(app.state.settings, monkeypatch)
        monkeypatch.setattr(
            app.state.settings,
            "invoke_pool_model",
            lambda **_kw: {
                "reply": '{"overview":{"headline":"子集研判结论","bullets":[]},"deep":{"headline":"","bullets":[]},'
                '"debate":{"headline":"","bullets":[]},"comparison_matrix":[{"dimension":"A|B","summary":"Line1\\nLine2","evidence_source":"Src"}]}'
            },
        )
        assert client.post(f"/api/v1/topics/{b1}/synthesize", json={"vault_ids": [], "finding_ids": ["fnd-a1"]}).status_code == 200
        assert client.post(f"/api/v1/topics/{b2}/synthesize", json={"vault_ids": [], "finding_ids": ["fnd-b1"]}).status_code == 200

        t1 = client.get(f"/api/v1/topics/{b1}").json()["topic"]
        assert t1["synthesis"] is not None
        assert t1["synthesis"]["stale"] is False
        assert t1["synthesis"]["overview"]["headline"] == "子集研判结论"

        brief_md = client.post(f"/api/v1/topics/{b1}/brief", json={"format": "comparison_matrix"}).json()["markdown"]
        assert "A\\|B" in brief_md and "Line1 Line2" in brief_md

        # 专题 A dismiss 不清空专题 B 的缓存
        assert client.post("/api/v1/deep-intel/fnd-a2/dismiss", json={}).status_code == 200
        assert client.get(f"/api/v1/topics/{b2}").json()["topic"]["synthesis"] is not None

        # require_original=True 下 PDF 下载失败必须返回 409 而非降级入库
        with app.state.workspace.connection(write=True) as conn:
            conn.execute(
                "INSERT INTO deep_intel_findings (id, target_type, target_id, target_title, domain, title, url, source, "
                "published_at, impact, evidence_level, key_params, summary, why_relevant, suggested_action, status, kept_item_id, created_at) "
                "VALUES ('fnd-pdf-1', 'branch', ?, '专题A', '算力网络', 'PDF 论文', 'https://arxiv.org/pdf/2501.00001.pdf', 'arXiv', "
                "'2026-12-10', 'new_evidence', 'primary', '', '摘要', '相关', '', 'new', '', '2026-12-16T00:00:00Z')",
                (b1,),
            )
        import mica.knowledge.deep_intel as di_mod
        monkeypatch.setattr(di_mod, "download_arxiv_pdf_bytes", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("network error")))
        assert client.post("/api/v1/deep-intel/fnd-pdf-1/keep", json={"require_original": True}).status_code == 409


def test_topic_privacy_boundary_and_ollama_support(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MICA_DATA_DIR", str(tmp_path))
    app = create_app()
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        saved = app.state.profiles.save(profile={"domains": ["芯片架构"], "research_focus": ["互连"], "discovery_directions": []})
        reviewed = app.state.profiles.review(revision_id=saved["draft"]["revision_id"])
        app.state.profiles.activate(revision_id=reviewed["draft"]["revision_id"])

        local_item = app.state.workspace.import_item(
            filename="local-spec.txt",
            title="内部互连架构草稿",
            domain="芯片架构",
            media_type="text/plain",
            data="内部高速 SerDes 实测边界参数".encode("utf-8"),
            text="内部高速 SerDes 实测边界参数",
            origin="user_provided",
            visibility="local_only",
        )
        branch = app.state.branches.create(domain="芯片架构", name="芯片架构", keywords=["SerDes"])
        bid = branch["id"]

        # topic_clusters 无数据时兜底补齐 visibility 与 synthesis_limits
        topic = client.get(f"/api/v1/topics/{bid}").json()["topic"]
        assert topic["synthesis_limits"] == {"vault": 12, "findings": 20}
        if topic["vault_evidence"]:
            assert any(d["visibility"] == "local_only" for d in topic["vault_evidence"])
        else:
            # 若样本为空，验证 _enrich_vault_docs 对 local_only 的标注与隐私拦截
            enriched = app.state.topic_research._enrich_vault_docs([{"id": local_item["id"], "title": local_item["title"], "summary": ""}])
            assert enriched[0]["visibility"] == "local_only"

        # 构造 mock 集群使 topic 包含 local_only 库内原件
        import mica.knowledge.topic_research as tr_mod
        monkeypatch.setattr(
            tr_mod,
            "topic_clusters",
            lambda *_a, **_kw: [{"topic": "芯片架构", "subtopics": [], "sample_docs": [{"id": local_item["id"], "page_id": None, "title": "内部互连架构草稿", "summary": "内部边界"}]}],
        )
        topic2 = client.get(f"/api/v1/topics/{bid}").json()["topic"]
        assert topic2["vault_evidence"][0]["visibility"] == "local_only"

        # 仅配置无 api_key_configured 的本地 ollama 模型 + 模拟 P01 拦截校验
        seen_calls: list[dict[str, Any]] = []

        def fake_invoke(**kw: Any) -> dict[str, Any]:
            seen_calls.append(kw)
            if kw.get("has_local_only") and not kw.get("allow_local"):
                from mica.knowledge.workspace import WorkspaceError
                raise WorkspaceError("P01 隐私拦截：禁止外发 local_only", 403)
            return {"reply": _MOCK_SYNTHESIS_JSON}

        monkeypatch.setattr(app.state.settings, "invoke_pool_model", fake_invoke)

        r_block = client.post(f"/api/v1/topics/{bid}/synthesize", json={"allow_local": False})
        assert r_block.status_code == 403
        r_allow = client.post(f"/api/v1/topics/{bid}/synthesize", json={"allow_local": True})
        assert r_allow.status_code == 200
        assert seen_calls[-1]["has_local_only"] is True

        # 手机推送同样受 P01 隐私拦截
        monkeypatch.setattr(
            app.state.channel_hub,
            "list_channels",
            lambda: [{"manifest": {"id": "feishu", "name": "飞书"}, "config": {"enabled": True, "allowed_peers": ["u1"]}, "status": {"running": True}}],
        )
        monkeypatch.setattr(
            app.state.channel_hub,
            "push_markdown",
            lambda cid, text, **_kw: {"ok": True, "channel_id": cid, "channel_name": "飞书"},
        )
        assert client.post(f"/api/v1/topics/{bid}/brief/push-mobile", json={"allow_local": False}).status_code == 403
        assert client.post(f"/api/v1/topics/{bid}/brief/push-mobile", json={"allow_local": True}).status_code == 200
        app.state.settings.set_autonomy(forbid_local_external=True)
        assert client.post(f"/api/v1/topics/{bid}/brief/push-mobile", json={"allow_local": True}).status_code == 403
        app.state.settings.set_autonomy(forbid_local_external=False)
        assert client.post(f"/api/v1/library/{local_item['id']}/visibility", json={"visibility": "public_source"}).status_code == 200
        assert bid not in app.state.topic_research.synthesized_map()

        # exclude_dismissed=True & limit=0 不被大量 dismissed 记录挤占
        for i in range(85):
            fid = f"fnd-dis-{i}"
            _insert_finding(app.state.workspace, branch_id=bid, domain="芯片架构", branch_name="芯片架构", title=f"噪声{i}", fid=fid)
            with app.state.workspace.connection(write=True) as conn:
                conn.execute("UPDATE deep_intel_findings SET status='dismissed', created_at='2026-12-17T00:00:00Z' WHERE id=?", (fid,))
        _insert_finding(app.state.workspace, branch_id=bid, domain="芯片架构", branch_name="芯片架构", title="有效旧证", fid="fnd-valid-old")
        got = app.state.deep_intel.list_findings(target_type="branch", target_id=bid, exclude_dismissed=True, limit=0)
        assert len(got) == 1 and got[0]["id"] == "fnd-valid-old"
        assert client.post(f"/api/v1/topics/{bid}/synthesize", json={}).status_code == 200
        assert bid in app.state.topic_research.synthesized_map()
        assert client.delete(f"/api/v1/domains/branches/{bid}").status_code == 200
        assert bid not in app.state.topic_research.synthesized_map()


def test_topic_linked_column_binding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MICA_DATA_DIR", str(tmp_path))
    app = create_app()
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        saved = app.state.profiles.save(profile={"domains": ["AI 算力超节点互连"], "research_focus": ["Scale-Up"], "discovery_directions": []})
        reviewed = app.state.profiles.review(revision_id=saved["draft"]["revision_id"])
        app.state.profiles.activate(revision_id=reviewed["draft"]["revision_id"])

        # 1. 创建未命中智库真实专栏的专题：linked_column 必须为 None（不伪造专栏）
        r_br = client.post(
            "/api/v1/domains/branches",
            json={"domain": "AI 算力超节点互连", "name": "Scale-Up 总线之争"},
        )
        assert r_br.status_code == 200
        bid = r_br.json()["branch"]["id"]
        t_unbound = client.get(f"/api/v1/topics/{bid}").json()["topic"]
        assert t_unbound["linked_column"] is None

        # 2. 构造真实知识专栏「Scale UP互联技术」及原件，并显式绑定
        item = app.state.workspace.import_item(
            filename="scaleup.txt",
            title="UALink 与 NVLink 互连拓扑对比",
            domain="Scale UP互联技术",
            media_type="text/plain",
            data="Scale-Up 超节点显存语义与带宽实测".encode("utf-8"),
            text="Scale-Up 超节点显存语义与带宽实测",
            origin="user_provided",
            visibility="public_source",
        )
        import mica.knowledge.topic_research as tr_mod
        monkeypatch.setattr(
            tr_mod,
            "topic_clusters",
            lambda *_a, **_kw: [{
                "topic": "Scale UP互联技术",
                "count": 1,
                "subtopics": [{
                    "id": "sub-1",
                    "title": "Scale-Up 互联标准",
                    "doc_count": 1,
                    "concepts": ["UALink", "NVLink"],
                    "docs": [{"id": item["id"], "page_id": None, "title": "UALink 与 NVLink 互连拓扑对比", "summary": "实测"}],
                }],
                "sample_docs": [],
            }],
        )

        # 先跑一次研判写入缓存，随后绑定专栏应使缓存失效并拉出真实专栏与原件
        _enable_mock_model(app.state.settings, monkeypatch)
        _insert_finding(app.state.workspace, branch_id=bid, domain="AI 算力超节点互连", branch_name="Scale-Up 总线之争", title="外网证1", fid="fnd-bind-1")
        assert client.post(f"/api/v1/topics/{bid}/synthesize", json={"finding_ids": ["fnd-bind-1"]}).status_code == 200

        r_bind = client.post(
            f"/api/v1/domains/branches/{bid}/bind-column",
            json={"column_name": "Scale UP互联技术", "subtopic_title": "Scale-Up 互联标准"},
        )
        assert r_bind.status_code == 200
        assert r_bind.json()["branch"]["column_name"] == "Scale UP互联技术"
        t_bound = client.get(f"/api/v1/topics/{bid}").json()["topic"]
        assert t_bound["linked_column"] == {
            "column_name": "Scale UP互联技术",
            "subtopic_title": "Scale-Up 互联标准",
            "doc_count": 1,
            "explicit": True,
        }
        assert len(t_bound["vault_evidence"]) == 1
        assert t_bound["synthesis"] is None

        # 3. 解除绑定后恢复为 None
        r_unbind = client.post(f"/api/v1/domains/branches/{bid}/bind-column", json={"column_name": ""})
        assert r_unbind.status_code == 200
        assert client.get(f"/api/v1/topics/{bid}").json()["topic"]["linked_column"] is None
