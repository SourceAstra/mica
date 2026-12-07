"""Mica V5.1 个人认知画像、睡梦巩固与反馈闭环全链路单元测试（Stage 1 / Stage 2 / Stage 3）。"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.routing import Route
from starlette.testclient import TestClient

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from mica.api.knowledge import retract as api_retract, verify_l3 as api_verify_l3
from mica.api.questions import (
    archive as api_question_archive,
    insufficient as api_question_insufficient,
)
from mica.api.reading_reports import evaluate_reading as api_evaluate_reading, reading_prepare
from mica.api.sources import (
    dismiss_deep_intel as api_dismiss_deep_intel,
    keep_deep_intel as api_keep_deep_intel,
)
from mica.api.studio import _record_cited_pages_usage, output_chat as api_output_chat
from mica.knowledge.briefing import BriefingService
from mica.knowledge.deep_intel import DeepIntelService
from mica.knowledge.discovery import DiscoveryService
from mica.knowledge.gate import VerificationGate
from mica.knowledge.inbox import InboxService
from mica.knowledge.intelligence import BRIEF_VERSION, preprocess_batch
from mica.knowledge.profile import ProfileStore
from mica.knowledge.questions import QuestionStore
from mica.knowledge.reading_reports import ReadingReports
from mica.knowledge.reading_sources import ReadingSources
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.settings import SettingsStore
from mica.knowledge.sleep_review import SleepReview
from mica.knowledge.sources import DomainBranchStore, SourceStore
from mica.knowledge.studio import StudioStore
from mica.knowledge.taste import (
    DIRECTION_TOPIC_BASELINE_AFFINITY,
    TasteModelService,
    extract_concepts,
    normalize_concept,
)
from mica.knowledge.usage import UsageStore, canonical_article_key
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _json, _now
from mica.mcp_server import MicaMCPService


class _StubReviewModel:
    """可控睡梦复盘模型桩：按实际输入 rows 动态构造合法 JSON 响应。"""

    def __init__(self, handler: Any = None):
        self.handler = handler
        self.calls: list[dict[str, Any]] = []

    def invoke_bounded_review(
        self,
        *,
        system: str,
        messages: list[dict[str, str]],
        max_input_tokens: int,
        max_output_tokens: int,
        before_send: Any = None,
        validate_reply: Any = None,
        attempt_usage: Any = None,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "system": system,
                "messages": messages,
                "max_input_tokens": max_input_tokens,
                "max_output_tokens": max_output_tokens,
            }
        )
        if callable(self.handler):
            return self.handler(
                system=system,
                messages=messages,
                max_input_tokens=max_input_tokens,
                max_output_tokens=max_output_tokens,
            )
        payload = json.loads(messages[0]["content"])
        reviews = []
        for row in payload.get("rows", []):
            key, _sec, vote, _eng, _title, _claim, _exc = row
            if vote in ("no_value", "irrelevant"):
                reviews.append([key, "no_value", False])
            elif vote == "high_value":
                reviews.append([key, "high_value", True])
            elif vote in ("too_shallow", "insufficient"):
                reviews.append([key, "medium_value", True])
            else:
                reviews.append([key, "medium_value", False])
        return {
            "reply": json.dumps({"reviews": reviews, "searches": [], "taste_updates": {}}, ensure_ascii=False),
            "input_tokens": 120,
            "output_tokens": 80,
        }


def _make_env(tmp_path: Path, *, review_model: Any = None) -> SimpleNamespace:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    profiles = ProfileStore(ws.connection)
    profiles.open()
    gate = VerificationGate(ws)
    gate.open()
    usage = UsageStore(ws)
    usage.open()
    settings = SettingsStore(ws)
    settings.open()
    knowledge = KnowledgeStore(ws, gate)
    knowledge.open()
    sources = SourceStore(ws, settings=settings)
    sources.open()
    branches = DomainBranchStore(ws)
    branches.open()
    reading_sources = ReadingSources(ws)
    reading_sources.open()
    reading_reports = ReadingReports(ws, settings)
    reading_reports.open()
    questions = QuestionStore(ws, knowledge)
    questions.open()
    taste = TasteModelService(ws, profiles, usage, questions, settings)
    taste.open()
    sleep_model = review_model if review_model is not None else _StubReviewModel()
    sleep_review = SleepReview(ws, usage, sleep_model, sources, reading_sources, taste=taste)
    discovery = DiscoveryService(
        ws,
        sources,
        settings,
        taste_provider=taste.public_prompt_context,
        sleep_review=sleep_review,
    )
    discovery.open()
    inbox = InboxService(ws)
    inbox.open()
    briefing = BriefingService(
        ws, discovery, taste, usage, questions, knowledge, sources, inbox, settings
    )
    briefing.open()
    deep_intel = DeepIntelService(ws, settings, sources, knowledge)
    deep_intel.open()
    studio = StudioStore(ws, gate, usage, settings=settings)
    studio.open()
    mcp = MicaMCPService(ws, knowledge, usage)
    return SimpleNamespace(
        workspace=ws,
        profiles=profiles,
        gate=gate,
        usage=usage,
        settings=settings,
        knowledge=knowledge,
        sources=sources,
        branches=branches,
        reading_sources=reading_sources,
        reading_reports=reading_reports,
        questions=questions,
        taste=taste,
        sleep_review=sleep_review,
        discovery=discovery,
        inbox=inbox,
        briefing=briefing,
        deep_intel=deep_intel,
        studio=studio,
        mcp=mcp,
    )


def _activate_profile(
    env: SimpleNamespace,
    *,
    domains: list[str] | None = None,
    depth: str = "practical",
    private_constraints: str = "",
) -> dict[str, Any]:
    active = env.profiles.current()
    rev = active["revision_id"] if active else None
    profile_data = {
        "description": "高速光互连与 AI 算力系统架构研究",
        "occupation": "系统架构师",
        "goal": "追踪 448G SerDes 与 CPO 一手实证边界",
        "domains": domains or ["AI算力", "光互连"],
        "depth": depth,
        "languages": ["zh", "en"],
        "task_title": "448G-SerDes 互连评估",
        "task_question": "CPO 与铜缆能耗拐点",
        "private_constraints": private_constraints,
        "output_kind": "research_memo",
    }
    snap = env.profiles.save(profile=profile_data, revision_id=rev)
    snap = env.profiles.review(revision_id=snap["draft"]["revision_id"])
    return env.profiles.activate(revision_id=snap["draft"]["revision_id"])


def _make_test_client(env: SimpleNamespace) -> TestClient:
    app = Starlette(
        routes=[
            Route("/api/v1/reader/{target_type}/{target_id}/evaluate", api_evaluate_reading, methods=["POST"]),
            Route("/api/v1/knowledge/{page_id}/verify", api_verify_l3, methods=["POST"]),
            Route("/api/v1/knowledge/{page_id}/retract", api_retract, methods=["POST"]),
            Route("/api/v1/outputs/{output_id}/chat", api_output_chat, methods=["POST"]),
            Route("/api/v1/deep-intel/{finding_id}/keep", api_keep_deep_intel, methods=["POST"]),
            Route("/api/v1/deep-intel/{finding_id}/dismiss", api_dismiss_deep_intel, methods=["POST"]),
            Route("/api/v1/questions/{question_id}/insufficient", api_question_insufficient, methods=["POST"]),
            Route("/api/v1/questions/{question_id}/archive", api_question_archive, methods=["POST"]),
        ]
    )
    for k, v in vars(env).items():
        setattr(app.state, k, v)

    async def _attach_profile(request: Any, call_next: Any) -> Any:
        request.state.active_profile = env.profiles.current() or {
            "revision_id": "test-profile",
            "profile": {
                "task_title": "测试课题",
                "goal": "测试目标",
                "occupation": "研究员",
                "domains": ["AI算力"],
                "depth": "practical",
                "languages": ["zh"],
                "task_question": "测试问题",
                "private_constraints": "",
            },
        }
        return await call_next(request)

    app.add_middleware(BaseHTTPMiddleware, dispatch=_attach_profile)
    return TestClient(app)


def _seed_candidate(
    env: SimpleNamespace,
    *,
    source_id: str,
    title: str,
    url: str,
    excerpt: str,
    domain: str,
    concepts: list[str] | None = None,
    signal_type: str = "deep_dive",
    topic_branch: str = "",
    depth: int = 3,
    relevance: float = 4.2,
    novelty: float = 3.8,
    metrics: list[str] | None = None,
    evidence_level: str = "primary",
    cluster_key: str = "",
    seen_at: str | None = None,
    screened: bool = True,
) -> str:
    cid = _id()
    ts = seen_at or _now()
    ck = cluster_key or f"ck-{cid[:10]}"
    brief = {
        "version": BRIEF_VERSION,
        "language": "zh-CN",
        "title": title,
        "summary": excerpt[:200],
        "topic": domain,
        "key_points": [excerpt[:80]],
        "relevance": relevance,
        "novelty": novelty,
        "depth": depth,
        "signal_type": signal_type,
        "why_you": f"与 {domain} 高度相关",
        "cluster_key": ck,
        "metrics": metrics or [],
        "evidence_level": evidence_level,
        "topic_branch": topic_branch,
        "knowledge_delta": "new_evidence",
        "concepts": concepts or [],
    }
    score = {
        "relevance": relevance,
        "novelty": novelty,
        "depth": depth,
        "signal_type": signal_type,
        "metrics": metrics or [],
        "evidence_level": evidence_level,
        "topic_branch": topic_branch,
        "knowledge_delta": "new_evidence",
        "concepts": concepts or [],
        "why_you": brief["why_you"],
    }
    with env.workspace.connection(write=True) as db:
        db.execute(
            """INSERT INTO feed_candidates
               (id,source_id,title,url,published_at,seen_at,excerpt,excerpt_kind,material_revision)
               VALUES (?,?,?,?,?,?,?,?,0)""",
            (cid, source_id, title, url, ts, ts, excerpt, "rss"),
        )
        if screened:
            db.execute(
                """INSERT INTO discovery_screenings
                   (candidate_id,decision,reason,model_uid,screened_at,material_revision,brief_json,score_json,cluster_key)
                   VALUES (?,?,?,?,?,0,?,?,?)""",
                (cid, "selected", "测试精选", "stub-model", ts, _json(brief), _json(score), ck),
            )
    return cid


def _seed_cluster(
    env: SimpleNamespace,
    *,
    source_id: str,
    title: str,
    url: str,
    excerpt: str,
    domain: str,
    concepts: list[str] | None = None,
    signal_type: str = "trend",
    topic_branch: str = "",
    day: str | None = None,
) -> tuple[str, str]:
    cand_id = _seed_candidate(
        env,
        source_id=source_id,
        title=title,
        url=url,
        excerpt=excerpt,
        domain=domain,
        concepts=concepts,
        signal_type=signal_type,
        topic_branch=topic_branch,
    )
    cluster_id = _id()
    # 信号簇 day 桶与生产 today_briefing/run_tick 同用本地日历；UTC 日期在本地 0-8 点会错桶
    target_day = day or datetime.now().astimezone().date().isoformat()
    ts = _now()
    bd = {
        "concepts": concepts or [],
        "topic_branch": topic_branch,
        "evidence_level": "primary",
    }
    with env.workspace.connection(write=True) as db:
        db.execute(
            """INSERT INTO signal_clusters
               (id,cluster_key,day,domain,title,summary,signal_type,why_you,metrics_json,
                depth,relevance,novelty,score,score_breakdown_json,tier,is_exploration,
                matched_probes_json,conflict_page_id,conflict_summary,kept_item_id,dismissed,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,'[]',NULL,'',NULL,0,?,?)""",
            (
                cluster_id,
                f"ck-{cluster_id[:10]}",
                target_day,
                domain,
                title,
                excerpt[:200],
                signal_type,
                "测试信号",
                "[]",
                3,
                4.0,
                3.5,
                7.2,
                _json(bd),
                "T1",
                ts,
                ts,
            ),
        )
        db.execute(
            "INSERT INTO signal_cluster_members(cluster_id,candidate_id,is_primary) VALUES (?,?,1)",
            (cluster_id, cand_id),
        )
    return cluster_id, cand_id


# ==============================================================================
# Stage 1 测试项
# ==============================================================================


def test_01_negative_learning_protected_set_and_zero_token_gate(tmp_path: Path) -> None:
    """单篇评价独立生效，共词证据影响排序，人工排除词进入关键词闸门。"""
    env = _make_env(tmp_path)
    _activate_profile(env, domains=["光互连"])
    env.settings.update_domain_prompts({"high_keywords": ["cpo"]})
    env.branches.create(domain="光互连", name="448G-SerDes", locked=True)
    src = env.sources.add(
        title="Optical Feed",
        domain="光互连",
        url="https://example-optical.org/rss.xml",
        adapter="rss",
    )

    cluster_id, _ = _seed_cluster(
        env,
        source_id=src["id"],
        title="Hype-Buzzword with CPO and 448G-SerDes",
        url="https://example-optical.org/posts/hype-1",
        excerpt="Empty hype announcement mentioning cpo and 448g-serdes without measurements.",
        domain="光互连",
        concepts=["hype-buzzword", "cpo", "448g-serdes"],
        signal_type="trend",
    )

    fb = env.briefing.submit_feedback(cluster_id, verdict="no_value", reason="无实证空谈")
    assert fb["dismissed"] is True

    state = env.taste.current()
    assert not state["concept_weights"]
    assert not state["sleep_learning"]["keyword_feedback"]

    cluster2_id, _ = _seed_cluster(
        env,
        source_id=src["id"],
        title="Hype-Buzzword mentioning 448G-SerDes",
        url="https://example-optical.org/posts/clickbait-2",
        excerpt="Pure clickbait noise without data.",
        domain="光互连",
        concepts=["hype-buzzword", "448g-serdes"],
        signal_type="trend",
    )
    env.briefing.submit_feedback(cluster2_id, verdict="irrelevant", reason="偏离主题")
    assert not env.taste.current()["sleep_learning"]["keyword_feedback"]

    cluster3_id, _ = _seed_cluster(
        env,
        source_id=src["id"],
        title="Another hype-buzzword teaser without data",
        url="https://example-optical.org/posts/hype-3",
        excerpt="Second empty hype-buzzword claim for suppression threshold.",
        domain="光互连",
        concepts=["hype-buzzword"],
        signal_type="trend",
    )
    env.briefing.submit_feedback(cluster3_id, verdict="irrelevant", reason="仍是空谈")
    assert not env.taste.current()["sleep_learning"]["keyword_feedback"]
    control_id, _ = _seed_cluster(
        env, source_id=src["id"], title="448G-SerDes feasibility backed by lab data",
        url="https://example-optical.org/posts/measured-serdes",
        excerpt="Measured baseline and eye diagram under four voltage settings.",
        domain="光互连", concepts=["448g-serdes"], signal_type="benchmark",
    )
    env.briefing.submit_feedback(control_id, verdict="high_value")
    state = env.taste.evolve_if_due(force=True, use_model=False)
    evidence = next(row for row in state["sleep_learning"]["keyword_feedback"] if row["term"] == "hype-buzzword")
    assert evidence["articles"] == 3 and evidence["comparison_articles"] == 1
    assert evidence["weight"] < 0.0
    assert not env.taste.screening_context()["hard_suppressions"]

    prompt_cfg = env.settings.get_domain_prompts()["value"]
    rows = [
        {
            "title": "Weekly hype-buzzword roundup for optics",
            "excerpt": "Detailed summary with 120Gbps numbers to ensure excerpt is non-empty.",
            "domain": "光互连",
            "adapter": "rss",
            "url": "https://example-optical.org/posts/new-hype",
        },
        {
            "title": "Measured 448G-SerDes PAM4 BER eye diagram at 120Gbps",
            "excerpt": "Experimental bench results showing 1e-12 BER at 12dB channel loss.",
            "domain": "光互连",
            "adapter": "academic_arxiv",
            "url": "https://arxiv.org/abs/2501.00001",
        },
    ]
    results = preprocess_batch(
        env.settings,
        rows,
        prompt_cfg,
        model_uid="",
        language="source",
        taste_context=env.taste.screening_context(),
        use_model=False,
    )
    # 负票证据不影响筛选：row0 未命中任何活跃专题/关注词（0-Token 降噪照常拦），
    # row1 命中锁定分支方向照常入选——单篇负评只有排序惩罚，没有过滤效果。
    assert results[0].decision == "filtered"
    assert "未命中活跃专题" in results[0].reason
    assert results[1].decision == "selected"
    env.briefing.submit_feedback(cluster3_id, verdict="useful")
    state = env.taste.current()
    assert all(row["term"] != "hype-buzzword" for row in state["sleep_learning"]["keyword_feedback"])
    env.taste.update_preferences(
        revision=state["revision"], add_concepts=[{"term": "hype-buzzword", "polarity": "suppress"}],
    )
    results = preprocess_batch(
        env.settings, rows, prompt_cfg, model_uid="", language="source",
        taste_context=env.taste.screening_context(), use_model=False,
    )
    assert results[0].decision == "filtered"
    assert "手动概念排除" in results[0].reason
    assert results[1].decision == "selected"


def test_02_orthogonal_depth_calibration_preserves_concepts_and_affinity(tmp_path: Path) -> None:
    """Test 2: too_shallow 与 insufficient 仅抬高 depth_floor 并对浅层 signal_type 写负分，绝不扣概念分、不降 affinity。"""
    env = _make_env(tmp_path)
    _activate_profile(env, domains=["AI算力"], depth="practical")

    # 先给概念 kv-cache 写入正向兴趣分
    pos_state = env.taste.apply_signal_feedback(
        domain="AI算力",
        topic="AI算力",
        title="KV-Cache Compression Benchmark",
        verdict="high_value",
        signal_type="benchmark",
        concepts=["kv-cache"],
        visibility="public_source",
    )
    before_topic = next(t for t in pos_state["topics"] if t["name"] == "AI算力")
    before_aff = before_topic["affinity"]
    before_floor = before_topic["depth_floor"]
    before_kv = dict(pos_state["concept_weights"]["kv-cache"])

    # 提交 too_shallow
    s1 = env.taste.apply_signal_feedback(
        domain="AI算力",
        topic="AI算力",
        title="KV-Cache Intro Post",
        verdict="too_shallow",
        signal_type="trend",
        concepts=["kv-cache", "flash-attention"],
        reason="缺少实测对比",
        visibility="public_source",
    )
    t1 = next(t for t in s1["topics"] if t["name"] == "AI算力")
    assert t1["depth_floor"] == round(before_floor + 0.5, 1)
    assert t1["affinity"] == before_aff
    # 绝不扣概念负分
    assert s1["concept_weights"]["kv-cache"]["neg"] == before_kv["neg"] == 0.0
    assert s1["concept_weights"]["kv-cache"]["score"] == before_kv["score"]
    assert "flash-attention" not in s1["concept_weights"]
    # 仅对浅层 signal_type 写负分
    assert s1["signal_type_weights"]["trend"]["neg"] == pytest.approx(0.4)
    assert s1["signal_type_weights"]["trend"]["score"] < 0

    # 再提交 insufficient
    s2 = env.taste.apply_signal_feedback(
        domain="AI算力",
        topic="AI算力",
        title="KV-Cache Shallow Summary",
        verdict="insufficient",
        signal_type="routine",
        concepts=["kv-cache", "paged-attention"],
        reason="证据不足",
        visibility="public_source",
    )
    t2 = next(t for t in s2["topics"] if t["name"] == "AI算力")
    assert t2["depth_floor"] == round(before_floor + 0.5 + 0.3, 1)
    assert t2["affinity"] == before_aff
    assert s2["concept_weights"]["kv-cache"]["neg"] == 0.0
    assert s2["concept_weights"]["kv-cache"]["score"] == before_kv["score"]
    assert "paged-attention" not in s2["concept_weights"]
    assert s2["signal_type_weights"]["routine"]["neg"] == pytest.approx(0.4)
    assert s2["signal_type_weights"]["routine"]["score"] < 0


def test_03_explicit_reading_override_reverses_kept_to_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """精读负评覆盖收藏产生的概念正分，并保留独立的信息形态反馈。"""
    import mica.knowledge.briefing as briefing_mod

    monkeypatch.setattr(
        briefing_mod,
        "_https_get",
        lambda *_a, **_kw: (_ for _ in ()).throw(WorkspaceError("offline stub", 422)),
    )

    env = _make_env(tmp_path)
    _activate_profile(env, domains=["AI算力"])
    src = env.sources.add(
        title="Sys Feed",
        domain="AI算力",
        url="https://example-sys.org/feed.xml",
        adapter="rss",
    )
    cand_id = _seed_candidate(
        env,
        source_id=src["id"],
        title="Speculative Decoding Engine Overview",
        url="https://example-sys.org/posts/spec-decode-1",
        excerpt="Speculative decoding accelerates autoregressive inference across batch sizes.",
        domain="AI算力",
        concepts=["speculative-decoding"],
        signal_type="deep_dive",
    )

    kept = env.briefing.keep_candidate_l2(src["id"], cand_id, request_id="keep-cand-override")
    assert kept["already_kept"] is False

    after_keep = env.taste.current()
    assert after_keep["concept_weights"]["speculative-decoding"]["pos"] == pytest.approx(0.6)
    assert after_keep["concept_weights"]["speculative-decoding"]["neg"] == pytest.approx(0.0)
    assert after_keep["signal_type_weights"]["deep_dive"]["pos"] == pytest.approx(0.4)

    # 通过真实伴读评价接口评为 no_value
    client = _make_test_client(env)
    resp = client.post(
        f"/api/v1/reader/candidate/{cand_id}/evaluate",
        json={"rating": "no_value", "reason": "精读后发现无实验增量"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["evaluation"]["rating"] == "no_value"
    assert body["taste_revision"] is not None

    after_eval = env.taste.current()
    assert "speculative-decoding" not in after_eval["concept_weights"]
    assert after_eval["signal_type_weights"]["deep_dive"]["pos"] == pytest.approx(0.0)
    assert after_eval["signal_type_weights"]["deep_dive"]["neg"] == pytest.approx(0.6)


def test_04_p01_physical_privacy_isolation_for_local_only(tmp_path: Path) -> None:
    """Test 4: local_only 文档在伴读评价、verify_l3、retract、工坊引用、MCP 全链路物理隔离于 TasteModel。"""
    env = _make_env(tmp_path)
    _activate_profile(env, domains=["机密研发"])
    # 先初始化一次基准 taste revision，以便核对后续全链路完全不写 concept_weights/editorial_rules
    base_taste = env.taste.current()
    base_rev = base_taste["revision"]

    sentinel_a = "secret-cobalt-reactor"
    sentinel_b = "private-titanium-alloy"

    raw_text = (
        f"Line 1: Confidential {sentinel_a} architecture notes.\n"
        f"Line 2: Thermal margin under {sentinel_b} housing."
    )
    item = env.workspace.import_item(
        filename="internal_cobalt_spec.txt",
        title=f"Internal {sentinel_a} Spec",
        domain="机密研发",
        media_type="text/plain",
        data=raw_text.encode("utf-8"),
        text=raw_text,
        origin="user_provided",
        visibility="local_only",
    )
    reviewed = env.workspace.review_item(
        item["id"],
        revision_id=item["revision_id"],
        excerpt=f"Line 1: Confidential {sentinel_a} architecture notes.",
    )
    page1 = env.knowledge.publish(
        item_id=item["id"],
        item_revision_id=reviewed["revision_id"],
        conditions=f"仅用于内部 {sentinel_b} 原型边界",
        title=f"{sentinel_a} 私有结论页",
        request_id="pub-local-page-1",
        confirm=True,
        trust_tier="ai_anchored",
    )
    assert page1["visibility"] == "local_only"

    # 另建一页保持 active，供工坊与 MCP 调取
    raw_text2 = f"Line 1: Active {sentinel_b} design rules for internal review."
    item2 = env.workspace.import_item(
        filename="internal_titanium_spec.txt",
        title=f"Internal {sentinel_b} Guide",
        domain="机密研发",
        media_type="text/plain",
        data=raw_text2.encode("utf-8"),
        text=raw_text2,
        origin="user_provided",
        visibility="local_only",
    )
    reviewed2 = env.workspace.review_item(
        item2["id"],
        revision_id=item2["revision_id"],
        excerpt=f"Line 1: Active {sentinel_b} design rules for internal review.",
    )
    page2 = env.knowledge.publish(
        item_id=item2["id"],
        item_revision_id=reviewed2["revision_id"],
        conditions=f"内部 {sentinel_b} 适用约束",
        title=f"{sentinel_b} 私有指南页",
        request_id="pub-local-page-2",
        confirm=True,
    )
    assert page2["visibility"] == "local_only"

    # 桩接 invoke_pool_model，验证工坊聊天不触发真实网络并校验 has_local_only=True
    chat_calls: list[dict[str, Any]] = []

    def _stub_invoke_pool_model(**kwargs: Any) -> dict[str, Any]:
        chat_calls.append(kwargs)
        return {"reply": "私有边界内改稿建议", "model_uid": "private-local", "duration_ms": 5}

    env.settings.invoke_pool_model = _stub_invoke_pool_model  # type: ignore[method-assign]
    client = _make_test_client(env)

    # 1. 伴读评价（save_reading_evaluation + evaluate_reading）
    r_item = client.post(
        f"/api/v1/reader/item/{item['id']}/evaluate",
        json={"rating": "high_value", "reason": f"内部 {sentinel_a} 关键文档"},
    )
    assert r_item.status_code == 200
    assert r_item.json()["taste_revision"] is None
    assert r_item.json()["evaluation"]["visibility"] == "local_only"
    assert r_item.json()["evaluation"]["taste_applied"] is False

    r_page = client.post(
        f"/api/v1/reader/knowledge_page/{page1['id']}/evaluate",
        json={"rating": "no_value", "reason": f"内部 {sentinel_b} 失效"},
    )
    assert r_page.status_code == 200
    assert r_page.json()["taste_revision"] is None

    # 2. verify_l3 与 retract
    r_verify = client.post(
        f"/api/v1/knowledge/{page1['id']}/verify",
        json={"revision_id": page1["revision_id"]},
    )
    assert r_verify.status_code == 200
    verified_rev = r_verify.json()["entry"]["revision_id"]

    r_retract = client.post(
        f"/api/v1/knowledge/{page1['id']}/retract",
        json={
            "revision_id": verified_rev,
            "reason": "内部版本作废",
            "request_id": "retract-local-1",
            "confirm": True,
        },
    )
    assert r_retract.status_code == 200

    # 3. 工坊引用：_run_studio_chat (via output_chat) 与 _record_cited_pages_usage
    active_prof = env.profiles.current()
    out = env.workspace.create_output(
        kind="research_memo",
        title="私有内部备忘",
        source_id=item2["id"],
        request_id="out-local-1",
        task_profile=active_prof,
        generated_body="# 私有内部备忘\n\n初始内容",
        generated_title="私有内部备忘",
    )
    r_chat = client.post(
        f"/api/v1/outputs/{out['output']['id']}/chat",
        json={
            "message": "请基于私有参考分析风险",
            "mode": "discuss",
            "pinned_refs": [{"target_type": "knowledge_page", "id": page2["id"]}],
        },
    )
    assert r_chat.status_code == 200
    assert chat_calls and chat_calls[0]["has_local_only"] is True

    fake_req = SimpleNamespace(app=SimpleNamespace(state=env))
    _record_cited_pages_usage(fake_req, [page2], out["output"]["id"])

    # 4. MCP get_knowledge / get_evidence / 其余原语均对 local_only 强制 P01 拦截
    with pytest.raises(WorkspaceError) as exc_k:
        env.mcp.get_knowledge(id=page2["id"], client="local-agent")
    assert exc_k.value.status == 403
    with pytest.raises(WorkspaceError) as exc_e:
        env.mcp.get_evidence(evidence_id=item2["id"], client="local-agent")
    assert exc_e.value.status == 403
    assert env.mcp.search_knowledge(query=sentinel_b)["items"] == []
    assert env.mcp.list_changes(since_cursor=0)["items"] == []
    assert env.mcp.get_domain_brief(domain="机密研发")["items"] == []
    verdict = env.mcp.verify_statement(statement=f"{sentinel_b} 私有指南页", domain="机密研发")
    assert verdict["verdict"] == "unknown"
    assert verdict["supporting_evidence"] == []
    assert verdict["contradicting_evidence"] == []

    # 以上全部 local_only 操作未新增任何 taste_models revision
    assert env.taste.current()["revision"] == base_rev

    # 即使执行 30 天公开账本重算，local_only 词条也物理不进入 payload_json
    evolved = env.taste.evolve_if_due(force=True, use_model=False)
    assert evolved["concept_weights"] == {}

    with env.workspace.connection() as db:
        rows = db.execute("SELECT revision, payload_json FROM taste_models").fetchall()
        for row in rows:
            payload_str = row["payload_json"].lower()
            for forbidden in (sentinel_a, sentinel_b, "cobalt", "titanium"):
                assert forbidden not in payload_str
            parsed = json.loads(row["payload_json"])
            assert parsed["concept_weights"] == {}
            assert parsed["editorial_rules"] == []


def test_05_cross_page_article_key_inheritance(tmp_path: Path) -> None:
    """Test 5: candidate 伴读评价后入库为 item / knowledge_page（arXiv 与 utm_ URL 归一化），自动继承评价。"""
    env = _make_env(tmp_path)
    _activate_profile(env, domains=["AI算力"])
    src = env.sources.add(
        title="Mixed Feed",
        domain="AI算力",
        url="https://example-mixed.org/rss.xml",
        adapter="rss",
    )

    # Case A: arXiv PDF v2 -> arXiv abs v1 归一化同一 article_key
    cand_arxiv = _seed_candidate(
        env,
        source_id=src["id"],
        title="FlashAttention-3 Fast Inference",
        url="https://arxiv.org/pdf/2501.12345v2.pdf",
        excerpt="Asynchronous GEMM and warp specialization achieve 740 TFLOPs/s.",
        domain="AI算力",
        concepts=["flashattention"],
    )
    saved_a = env.usage.save_reading_evaluation(
        target_type="candidate",
        target_id=cand_arxiv,
        rating="high_value",
        reason="硬件异步流水实证扎实",
    )
    assert saved_a["evaluation"]["article_key"] == "https://arxiv.org/abs/2501.12345"

    item_a = env.workspace.import_item(
        filename="fa3.txt",
        title="FlashAttention-3 Fast Inference",
        domain="AI算力",
        media_type="text/plain",
        data=b"Line 1: Asynchronous GEMM benchmark 740 TFLOPs/s",
        text="Line 1: Asynchronous GEMM benchmark 740 TFLOPs/s",
        origin="user_provided",
        origin_url="http://export.arxiv.org/abs/2501.12345v1",
        visibility="public_source",
    )
    rev_a = env.workspace.review_item(
        item_a["id"],
        revision_id=item_a["revision_id"],
        excerpt="Line 1: Asynchronous GEMM benchmark 740 TFLOPs/s",
    )
    page_a = env.knowledge.publish(
        item_id=item_a["id"],
        item_revision_id=rev_a["revision_id"],
        conditions="Hopper H100 FP16/FP8 矩阵乘法",
        title="FlashAttention-3 实证边界",
        request_id="pub-arxiv-inherit",
        confirm=True,
    )

    eval_item_a = env.usage.get_reading_evaluation("item", item_a["id"])
    eval_page_a = env.usage.get_reading_evaluation("knowledge_page", page_a["id"])
    assert eval_item_a is not None
    assert eval_page_a is not None
    assert eval_item_a["rating"] == "high_value"
    assert eval_page_a["rating"] == "high_value"
    assert eval_item_a["article_key"] == eval_page_a["article_key"] == "https://arxiv.org/abs/2501.12345"

    # Case B: 带 utm_ 与跟踪参数的 URL 归一化继承
    cand_utm = _seed_candidate(
        env,
        source_id=src["id"],
        title="448G PAM4 Link Budget Study",
        url="https://example-tech.org/posts/serdes-study/?utm_source=hn&utm_medium=social&ref=feed&id=42",
        excerpt="Channel loss budget and FEC overhead analysis at 224G/448G.",
        domain="AI算力",
        concepts=["pam4"],
    )
    saved_b = env.usage.save_reading_evaluation(
        target_type="candidate",
        target_id=cand_utm,
        rating="medium_value",
        reason="口径清晰但缺少实测芯片样本",
    )
    assert saved_b["evaluation"]["article_key"] == "https://example-tech.org/posts/serdes-study?id=42"

    item_b = env.workspace.import_item(
        filename="serdes42.txt",
        title="448G PAM4 Link Budget Study",
        domain="AI算力",
        media_type="text/plain",
        data=b"Line 1: Channel loss budget 28dB at Nyquist.",
        text="Line 1: Channel loss budget 28dB at Nyquist.",
        origin="user_provided",
        origin_url="https://example-tech.org/posts/serdes-study?id=42&utm_campaign=weekly&fbclid=xyz",
        visibility="public_source",
    )
    rev_b = env.workspace.review_item(
        item_b["id"],
        revision_id=item_b["revision_id"],
        excerpt="Line 1: Channel loss budget 28dB at Nyquist.",
    )
    page_b = env.knowledge.publish(
        item_id=item_b["id"],
        item_revision_id=rev_b["revision_id"],
        conditions="448G PAM4 通道损耗边界",
        title="448G PAM4 链路预算",
        request_id="pub-utm-inherit",
        confirm=True,
    )

    eval_item_b = env.usage.get_reading_evaluation("item", item_b["id"])
    eval_page_b = env.usage.get_reading_evaluation("knowledge_page", page_b["id"])
    assert eval_item_b is not None and eval_item_b["rating"] == "medium_value"
    assert eval_page_b is not None and eval_page_b["rating"] == "medium_value"
    assert canonical_article_key(url=item_b["origin_url"]) == saved_b["evaluation"]["article_key"]


def test_06_restore_signal_idempotent_rollback(tmp_path: Path) -> None:
    """Test 6: signal_cluster 提交 irrelevant 再调用 restore_signal，dismissed=0、revoked_at 置位且权重对称回滚无残留。"""
    env = _make_env(tmp_path)
    _activate_profile(env, domains=["光互连"])
    src = env.sources.add(
        title="Optical News",
        domain="光互连",
        url="https://example-restore.org/rss.xml",
        adapter="rss",
    )
    cluster_id, _ = _seed_cluster(
        env,
        source_id=src["id"],
        title="Silicon Waveguide Thermal Tuning Analysis",
        url="https://example-restore.org/posts/waveguide-1",
        excerpt="Thermo-optic phase shifter consumes 18mW/pi in silicon photonics.",
        domain="光互连",
        concepts=["thermo-optic-shifter", "waveguide-loss"],
        signal_type="deep_dive",
    )

    before_taste = env.taste.current()
    before_concepts = dict(before_taste["concept_weights"])
    before_types = dict(before_taste["signal_type_weights"])
    before_count = before_taste["signal_count_30d"]

    fb = env.briefing.submit_feedback(cluster_id, verdict="irrelevant", reason="误触剔除")
    assert fb["dismissed"] is True
    mid_taste = env.taste.current()
    assert "thermo-optic-shifter" not in mid_taste["concept_weights"]

    restored = env.briefing.restore_signal(cluster_id)
    assert restored["restored"] is True

    with env.workspace.connection() as db:
        sc = db.execute("SELECT dismissed FROM signal_clusters WHERE id=?", (cluster_id,)).fetchone()
        assert sc["dismissed"] == 0
        fb_rows = db.execute(
            "SELECT verdict, revoked_at FROM feedback_records WHERE target_type='signal_cluster' AND target_id=?",
            (cluster_id,),
        ).fetchall()
        assert len(fb_rows) == 1
        assert fb_rows[0]["revoked_at"] is not None

    after_taste = env.taste.current()
    assert after_taste["concept_weights"] == before_concepts
    assert after_taste["signal_type_weights"] == before_types
    assert after_taste["signal_count_30d"] == before_count

    # 幂等性：重复调用 restore_signal 不产生二次回滚或负计数
    restored_again = env.briefing.restore_signal(cluster_id)
    assert restored_again["restored"] is True
    after_again = env.taste.current()
    assert after_again["concept_weights"] == before_concepts
    assert after_again["signal_count_30d"] == before_count


# ==============================================================================
# Stage 2 测试项
# ==============================================================================


def _enable_sleep_model_review(env: SimpleNamespace) -> None:
    """开启睡梦「本地巩固 + 模型归纳」双开关（模型归纳外发样本需显式授权）。"""
    import json as _json
    with env.workspace.connection(write=True) as db:
        row = db.execute("SELECT value FROM workspace_settings WHERE key='discovery'").fetchone()
        policy = _json.loads(row[0]) if row else {}
        policy.setdefault("sleep", {}).update(enabled=True, use_model=True, auto_search=True)
        db.execute(
            "UPDATE workspace_settings SET value=? WHERE key='discovery'", (_json.dumps(policy),)
        )

def test_07_sleep_review_rules_protection_changelog_and_ack(tmp_path: Path) -> None:
    """Test 7: SleepReview.run() 产出 taste_revision 与完整 change_log，保护 locked=True 条款，并校验未读提醒与确认清空。"""
    def _mock_sleep_handler(*, messages: list[dict[str, str]], **_kw: Any) -> dict[str, Any]:
        payload = json.loads(messages[0]["content"])
        reviews = []
        high_keys = []
        coherent_key = fluff_key = None
        for row in payload["rows"]:
            key, _sec, vote, _eng, title, _claim, _exc = row
            if vote == "high_value":
                high_keys.append(key)
                if "Coherent DSP" in title:
                    coherent_key = key
                reviews.append([key, "high_value", True])
            elif vote in ("no_value", "irrelevant"):
                if "Press Release Fluff" in title:
                    fluff_key = key
                reviews.append([key, "no_value", False])
            else:
                reviews.append([key, "medium_value", False])
        # P1 新协议：taste_updates 经 refs 绑定具体反馈票，词须命中所有 refs 的公开术语
        reply = {
            "reviews": reviews,
            "searches": [],
            "taste_updates": {
                "prefer_concepts": [{"term": "coherent-dsp", "refs": [coherent_key]}],
                "suppress_concepts": [{"term": "press-release-fluff", "refs": [fluff_key]}],
                "editorial_rules": [
                    {
                        "polarity": "prefer",
                        "text": "睡梦新条款：优先保留含实测眼图与功耗边界的报告",
                        "refs": high_keys,
                    }
                ],
            },
        }
        return {
            "reply": json.dumps(reply, ensure_ascii=False),
            "input_tokens": 420,
            "output_tokens": 180,
        }

    env = _make_env(tmp_path, review_model=_StubReviewModel(_mock_sleep_handler))
    _activate_profile(env, domains=["光互连"])
    _enable_sleep_model_review(env)

    init_state = env.taste.current()
    rules_state = env.taste.update_rules(
        revision=init_state["revision"],
        rules=[
            {
                "polarity": "prefer",
                "text": "锁定条款：必须保留一手硬件测试数据",
                "evidence": "用户手工锁定",
                "locked": True,
            },
            {
                "polarity": "suppress",
                "text": "旧未锁定条款：应被睡梦更新替换",
                "evidence": "自动初始化",
                "locked": False,
            },
        ],
    )
    rev_before_sleep = rules_state["revision"]

    good_src = env.sources.add(
        title="Good Optics Journal",
        domain="光互连",
        url="https://research.goodhost.org/feed.xml",
        adapter="rss",
    )
    noisy_src = env.sources.add(
        title="Noisy Blog",
        domain="光互连",
        url="https://spam.noisyhost.org/feed.xml",
        adapter="rss",
    )

    start_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="microseconds")
    c_high1 = _seed_candidate(
        env,
        source_id=good_src["id"],
        title="448G SerDes PAM4 Link Margin and Coherent DSP",
        url="https://research.goodhost.org/papers/serdes-1",
        excerpt="Measured 448G SerDes PAM4 link budget achieves 1e-12 BER at 28dB insertion loss.",
        domain="光互连",
        concepts=["448g-serdes", "pam4"],
    )
    c_high2 = _seed_candidate(
        env,
        source_id=good_src["id"],
        title="Coherent DSP Power Scaling at 1.6Tbps",
        url="https://research.goodhost.org/papers/dsp-2",
        excerpt="7nm DSP measurements show 5.2pJ/bit at 1.6Tbps reach.",
        domain="光互连",
        concepts=["coherent-dsp"],
    )
    c_med = _seed_candidate(
        env,
        source_id=good_src["id"],
        title="Optical Interconnect Packaging Overview",
        url="https://research.goodhost.org/posts/pkg-3",
        excerpt="Overview of substrate and thermal interface choices in optical modules.",
        domain="光互连",
        concepts=["optical-packaging"],
    )
    c_low1 = _seed_candidate(
        env,
        source_id=noisy_src["id"],
        title="Press Release Fluff About AI Optics",
        url="https://spam.noisyhost.org/posts/fluff-1",
        excerpt="Generic vendor press release fluff claiming revolutionary breakthroughs.",
        domain="光互连",
        concepts=["press-release-fluff"],
    )
    c_low2 = _seed_candidate(
        env,
        source_id=noisy_src["id"],
        title="More Marketing Hype Without Benchmarks",
        url="https://spam.noisyhost.org/posts/fluff-2",
        excerpt="Another marketing article with zero measurements or schematics.",
        domain="光互连",
        concepts=["marketing-fluff"],
    )

    env.usage.save_reading_evaluation(target_type="candidate", target_id=c_high1, rating="high_value", reason="一手眼图")
    env.usage.save_reading_evaluation(target_type="candidate", target_id=c_high2, rating="high_value", reason="功耗数据")
    env.usage.save_reading_evaluation(target_type="candidate", target_id=c_med, rating="medium_value", reason="一般综述")
    env.usage.save_reading_evaluation(target_type="candidate", target_id=c_low1, rating="no_value", reason="软文")
    env.usage.save_reading_evaluation(target_type="candidate", target_id=c_low2, rating="no_value", reason="无增量")

    today = datetime.now(timezone.utc).date().isoformat()
    cutoff_ts = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(timespec="microseconds")
    env.sleep_review.run(day=today, start=start_ts, cutoff=cutoff_ts, use_model=True)

    with env.workspace.connection() as db:
        run_row = db.execute("SELECT * FROM sleep_review_runs WHERE day=?", (today,)).fetchone()
        assert run_row is not None
        res = json.loads(run_row["result_json"])
        assert res["status"] == "reviewed"
        taste_rev = res["taste_revision"]
        assert isinstance(taste_rev, int) and taste_rev > rev_before_sleep

        tm_row = db.execute(
            "SELECT source, change_log_json, acknowledged_at FROM taste_models WHERE revision=?",
            (taste_rev,),
        ).fetchone()
        assert tm_row["source"] == "sleep_consolidation"
        assert tm_row["acknowledged_at"] is None
        changelog = json.loads(tm_row["change_log_json"])

    assert changelog["from_revision"] == rev_before_sleep
    assert changelog["to_revision"] == taste_rev
    assert len(changelog["reviewed_articles"]) >= 3
    assert "coherent-dsp" in changelog["concepts_added_prefer"]
    assert "press-release-fluff" not in changelog["concepts_added_suppress"]
    assert any(r["text"] == "睡梦新条款：优先保留含实测眼图与功耗边界的报告" for r in changelog["rules_added"])
    assert "research.goodhost.org" in changelog["hosts_promoted"]
    assert "spam.noisyhost.org" in changelog["hosts_demoted"]
    # 检索派生现要求方向作用域（P1：检索词挂到具体方向），本用例无方向 → 不派生
    assert changelog["searches_spawned"] == []

    # 验证 locked=True 条款 100% 保留；用户新增条款（origin=manual）不因未锁定被睡梦清除，
    # 只有睡梦自动归纳的条款会轮换（新协议：条款以 refs 溯源，覆盖优先级 manual > locked > sleep）
    current_rules = env.taste.current()["editorial_rules"]
    rule_texts = {r["text"]: r for r in current_rules}
    assert "锁定条款：必须保留一手硬件测试数据" in rule_texts
    assert rule_texts["锁定条款：必须保留一手硬件测试数据"]["locked"] is True
    assert rule_texts["旧未锁定条款：应被睡梦更新替换"]["origin"] == "manual"
    assert "睡梦新条款：优先保留含实测眼图与功耗边界的报告" in rule_texts

    # 未读睡梦更新摘要非空，确认后清空
    unseen = env.taste.unseen_sleep_update()
    assert unseen is not None
    assert unseen["revision"] == taste_rev
    assert unseen["to_revision"] == taste_rev

    env.taste.acknowledge_sleep_update()
    assert env.taste.unseen_sleep_update() is None


def test_08_30d_ledger_idempotent_recomputation(tmp_path: Path) -> None:
    """Test 8: 连续调用 3 次 evolve_if_due(force=True, use_model=False)，权重数值完全一致，绝不重复累乘归零衰减。"""
    env = _make_env(tmp_path)
    _activate_profile(env, domains=["AI算力", "光互连"])

    src = env.sources.add(
        title="Ledger Source",
        domain="AI算力",
        url="https://example-ledger.org/rss.xml",
        adapter="rss",
    )
    c1 = _seed_candidate(
        env,
        source_id=src["id"],
        title="PagedAttention Memory Efficiency Study",
        url="https://example-ledger.org/posts/paged-1",
        excerpt="PagedAttention reduces KV-cache waste to under 4%.",
        domain="AI算力",
        concepts=["paged-attention", "kv-cache"],
        signal_type="benchmark",
    )
    c2 = _seed_candidate(
        env,
        source_id=src["id"],
        title="Generic AI Newsletter Fluff",
        url="https://example-ledger.org/posts/fluff-2",
        excerpt="Weekly hype summary with no measurements.",
        domain="AI算力",
        concepts=["weekly-fluff"],
        signal_type="trend",
    )

    env.usage.save_reading_evaluation(target_type="candidate", target_id=c1, rating="high_value", reason="实测充分")
    env.usage.save_reading_evaluation(target_type="candidate", target_id=c2, rating="no_value", reason="无数据")
    env.usage.record_feedback(target_type="candidate", target_id=c1, verdict="too_shallow", reason="再深一点")
    # 工坊引用事件须指向真实公开候选（不存在的 knowledge_page 会被 P01 收口为 local_only 并丢 meta）
    env.usage.record_event(
        target_type="candidate",
        target_id=c1,
        release_id="rev-sim-1",
        action="cited_in_output",
        visibility="public_source",
        meta={"domain": "光互连", "title": "CPO Link Budget", "concepts": ["cpo", "link-budget"]},
    )

    r1 = env.taste.evolve_if_due(force=True, use_model=False)
    r2 = env.taste.evolve_if_due(force=True, use_model=False)
    r3 = env.taste.evolve_if_due(force=True, use_model=False)

    def _snapshot_metrics(st: dict[str, Any]) -> tuple[Any, Any, Any]:
        topics_sig = [
            (t["name"], t["affinity"], t["depth_floor"], t["known_count"], t["neg_streak"])
            for t in st["topics"]
        ]
        concepts_sig = {
            k: (v["pos"], v["neg"], v["score"]) for k, v in st["concept_weights"].items()
        }
        types_sig = {
            k: (v["pos"], v["neg"], v["score"]) for k, v in st["signal_type_weights"].items()
        }
        return topics_sig, concepts_sig, types_sig

    sig1 = _snapshot_metrics(r1)
    sig2 = _snapshot_metrics(r2)
    sig3 = _snapshot_metrics(r3)
    assert sig1 == sig2 == sig3
    # 投影 v2：阅读评价与筛选反馈都不写概念权重——high_value+too_shallow、no_value 单篇
    # 均不落盘（不足 3 篇的负证据也不构成关键词惩罚），概念权重只来自工坊引用。
    assert sig1[1].get("paged-attention", {}) == {}
    assert sig1[1].get("weekly-fluff", {}) == {}
    assert set(sig1[1]) == {"cpo", "link-budget"}
    # 工坊引用给予最高正权重
    assert sig1[1]["cpo"][0] == pytest.approx(2.0)
    assert sig1[1]["link-budget"][0] == pytest.approx(2.0)


def test_09_roi_cooldown_multichannel_and_no_llm_graceful_degradation(tmp_path: Path) -> None:
    """Test 9: 二阶 ROI 冷却、多通道闭环（sync_static_profile/探针/深挖/MCP）以及无 LLM 时的睡梦优雅降级。"""
    def _cooldown_test_handler(*, messages: list[dict[str, str]], **_kw: Any) -> dict[str, Any]:
        payload = json.loads(messages[0]["content"])
        reviews = []
        target_key = None
        for row in payload["rows"]:
            key, _sec, vote, _eng, title, _claim, _exc = row
            if "Quantum Hype Benchmark" in title:
                target_key = key
            reviews.append([key, "high_value" if vote == "high_value" else "no_value", vote == "high_value"])
        return {
            "reply": json.dumps(
                {
                    "reviews": reviews,
                    "searches": [
                        {
                            "query": "quantum hype benchmark details",
                            "refs": [target_key] if target_key else [1],
                            "reason": "should be blocked by cooldown",
                        }
                    ],
                    "taste_updates": {},
                },
                ensure_ascii=False,
            ),
            "input_tokens": 100,
            "output_tokens": 60,
        }

    env = _make_env(tmp_path, review_model=_StubReviewModel(_cooldown_test_handler))
    _activate_profile(env, domains=["AI算力", "光互连"])
    _enable_sleep_model_review(env)

    # 1. 多通道：sync_static_profile() 含 profile.activate() 与 domain_branches 增删
    synced = env.taste.sync_static_profile()
    topic_names = {t["name"] for t in synced["topics"]}
    assert {"AI算力", "光互连"} <= topic_names

    branch_tmp = env.branches.create(domain="光互连", name="CPO共封装光学", locked=False)
    synced_add = env.taste.sync_static_profile()
    assert "CPO共封装光学" in {t["name"] for t in synced_add["topics"]}

    env.branches.delete(branch_tmp["id"])
    synced_del = env.taste.sync_static_profile()
    assert "CPO共封装光学" not in {t["name"] for t in synced_del["topics"]}

    # 2. 二阶 ROI 冷却：近 7 天 sleep_review_queries 拉回候选 no_value>=2 且 high_value==0
    src = env.sources.add(
        title="ROI Feed",
        domain="AI算力",
        url="https://example-roi.org/rss.xml",
        adapter="rss",
    )
    past_ts = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(timespec="microseconds")
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).date().isoformat()
    today = datetime.now(timezone.utc).date().isoformat()

    bad1 = _seed_candidate(
        env,
        source_id=src["id"],
        title="Quantum Hype Fluff 1",
        url="https://example-roi.org/bad-1",
        excerpt="Empty quantum hype claim.",
        domain="AI算力",
        seen_at=past_ts,
    )
    bad2 = _seed_candidate(
        env,
        source_id=src["id"],
        title="Quantum Hype Fluff 2",
        url="https://example-roi.org/bad-2",
        excerpt="Another empty quantum hype claim.",
        domain="AI算力",
        seen_at=past_ts,
    )
    old_qid = _id()
    with env.workspace.connection(write=True) as db:
        db.execute(
            "INSERT INTO sleep_review_runs(day,started_at,finished_at,cursor_at,cursor_id,result_json) VALUES (?,?,?,?,?,?)",
            (yesterday, past_ts, past_ts, past_ts, "", _json({"status": "reviewed"})),
        )
        # P1 归因协议：补查挂方向 + 采集批次登记 hits（article_key/candidate/版本），冷却按批次证据计票
        db.execute(
            """INSERT INTO sleep_review_queries
               (id,run_day,domain,query,reason,feedback_ids_json,next_at,status,direction_id,baseline_version)
               VALUES (?,?,?,?,?,?,NULL,'collected',?,?)""",
            (old_qid, yesterday, "AI算力", "quantum hype benchmark", "old search", _json(["fb0"]),
             "dir-quantum-roi", "base-v1"),
        )
        db.execute(
            """INSERT INTO discovery_collection_batches
               (id,kind,source_id,provider,direction_id,domain,query,query_version,profile_revision,
                collected_at,criteria_version,result_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (old_qid, "supplemental", src["id"], "sleep", "dir-quantum-roi", "AI算力",
             "quantum hype benchmark", "base-v1", None, past_ts, None, "{}"),
        )
        db.executemany(
            "INSERT INTO discovery_collection_hits(batch_id,article_key,candidate_id,material_revision) VALUES (?,?,?,0)",
            [
                (old_qid, "https://example-roi.org/bad-1", bad1),
                (old_qid, "https://example-roi.org/bad-2", bad2),
            ],
        )
        db.executemany(
            "INSERT OR IGNORE INTO discovery_collection_materials(batch_id,article_key,candidate_id,material_revision,observed_revision) VALUES (?,?,?,?,0)",
            [
                (old_qid, "https://example-roi.org/bad-1", bad1, 0),
                (old_qid, "https://example-roi.org/bad-2", bad2, 0),
            ],
        )
        db.execute(
            "INSERT INTO supplemental_searches(query_id,query,domain,source_id,lease_token,status,candidate_ids_json,error,updated_at) VALUES (?,?,?,?,NULL,'collected',?,NULL,?)",
            (old_qid, "quantum hype benchmark", "AI算力", src["id"], _json([bad1, bad2]), past_ts),
        )
    env.usage.save_reading_evaluation(target_type="candidate", target_id=bad1, rating="no_value", reason="无价值1")
    env.usage.save_reading_evaluation(target_type="candidate", target_id=bad2, rating="no_value", reason="无价值2")

    # 准备一条新鲜 high_value 候选触发本轮睡梦，模型试图派生同类 quantum hype benchmark 查询
    fresh_start = _now()
    good_c = _seed_candidate(
        env,
        source_id=src["id"],
        title="Quantum Hype Benchmark Architecture Study",
        url="https://example-roi.org/good-quantum-bench",
        excerpt="Measured latency and error correction threshold across 64 qubits.",
        domain="AI算力",
        concepts=["error-correction"],
    )
    env.usage.save_reading_evaluation(target_type="candidate", target_id=good_c, rating="high_value", reason="真实数据")
    cutoff = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(timespec="microseconds")

    env.sleep_review.run(day=today, start=fresh_start, cutoff=cutoff, use_model=True)

    with env.workspace.connection() as db:
        cooldowns = {
            r["term"]: dict(r)
            for r in db.execute("SELECT * FROM sleep_query_cooldowns").fetchall()
        }
        # 冷却词带方向版本前缀（version_of(direction,domain):term）
        assert any(key.endswith(":quantum") for key in cooldowns)
        assert any(key.endswith(":hype") for key in cooldowns)
        spawned_rows = db.execute("SELECT query FROM sleep_review_queries WHERE run_day=?", (today,)).fetchall()
        assert spawned_rows == []
        today_run = json.loads(
            db.execute("SELECT result_json FROM sleep_review_runs WHERE day=?", (today,)).fetchone()["result_json"]
        )
        assert "cooled_terms" in today_run

    # 3. 多通道：探针 insufficient / archive、深度情报 keep / dismiss、MCP mcp_fetched / mcp_miss
    client = _make_test_client(env)
    q1 = env.questions.create(text="448G SerDes 功耗边界？", keyword="448G-SerDes", domain="光互连")
    before_opt_floor = next(t for t in env.taste.current()["topics"] if t["name"] == "光互连")["depth_floor"]
    r_insuff = client.post(
        f"/api/v1/questions/{q1['id']}/insufficient",
        json={"revision_id": q1["revision_id"], "reason": "公开实测不足", "cooldown_days": 14},
    )
    assert r_insuff.status_code == 200
    assert r_insuff.json()["question"]["status"] == "insufficient"
    after_opt_floor = next(t for t in env.taste.current()["topics"] if t["name"] == "光互连")["depth_floor"]
    assert after_opt_floor == round(before_opt_floor + 0.3, 1)

    q2 = env.questions.create(text="CXL 交换机延迟？", keyword="cxl-switch", domain="AI算力")
    r_arch = client.post(
        f"/api/v1/questions/{q2['id']}/archive",
        json={"revision_id": q2["revision_id"]},
    )
    assert r_arch.status_code == 200
    assert r_arch.json()["question"]["status"] == "archived"

    # 深度情报 keep / dismiss
    f_keep_id = _id()
    f_dismiss_id = _id()
    ts_now = _now()
    with env.workspace.connection(write=True) as db:
        for fid, title, url in (
            (f_keep_id, "Silicon-Modulator 120GHz Bandwidth", "https://example-deep.org/modulator"),
            (f_dismiss_id, "Vendor-Hype-Brochure Without Data", "https://example-deep.org/brochure"),
        ):
            db.execute(
                """INSERT INTO deep_intel_findings
                   (id,target_type,target_id,target_title,domain,title,url,source,published_at,
                    impact,evidence_level,key_params,summary,why_relevant,suggested_action,status,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'new',?)""",
                (
                    fid,
                    "branch",
                    "branch-1",
                    "光互连",
                    "光互连",
                    title,
                    url,
                    "arXiv",
                    "2026-12-01",
                    "new_evidence",
                    "primary",
                    "120GHz",
                    f"Summary for {title}",
                    "命中专题",
                    "核对原文",
                    ts_now,
                ),
            )
    r_dk = client.post(f"/api/v1/deep-intel/{f_keep_id}/keep", json={})
    assert r_dk.status_code == 200
    assert r_dk.json()["status"] == "kept"

    r_dd = client.post(f"/api/v1/deep-intel/{f_dismiss_id}/dismiss", json={})
    assert r_dd.status_code == 200
    assert r_dd.json()["status"] == "dismissed"

    # MCP mcp_fetched / mcp_miss
    pub_item = env.workspace.import_item(
        filename="pub_optics.txt",
        title="Optical Switch Radix Scaling",
        domain="光互连",
        media_type="text/plain",
        data=b"Line 1: 64-port MEMS optical switch achieves 1.2dB insertion loss.",
        text="Line 1: 64-port MEMS optical switch achieves 1.2dB insertion loss.",
        origin="user_provided",
        origin_url="https://example-pub.org/optical-switch",
        visibility="public_source",
    )
    pub_rev = env.workspace.review_item(
        pub_item["id"],
        revision_id=pub_item["revision_id"],
        excerpt="Line 1: 64-port MEMS optical switch achieves 1.2dB insertion loss.",
    )
    pub_page = env.knowledge.publish(
        item_id=pub_item["id"],
        item_revision_id=pub_rev["revision_id"],
        conditions="64 端口光开关插损边界",
        title="64-Port MEMS Optical Switch",
        request_id="pub-mcp-page",
        confirm=True,
    )
    env.mcp.get_knowledge(id=pub_page["id"], client="test-mcp")
    private_query = "photonic-waveguide-gap"
    env.mcp.search_knowledge(query=private_query, domain="光互连")
    assert any(row["query"] == private_query for row in env.usage.top_misses())
    assert all(row["query"] != private_query for row in env.usage.top_misses(public_only=True))
    env.usage.record_miss(
        origin="mcp_miss", query="public-optical-switch-gap", domain="光互连", visibility="public_source",
    )

    evolved = env.taste.evolve_if_due(force=True, use_model=False)
    assert any("缺口：" in a for a in evolved["active_anchors"])
    assert evolved["concept_weights"]["silicon-modulator"]["pos"] > 0
    assert evolved["concept_weights"]["vendor-hype-brochure"]["neg"] > 0

    with env.workspace.connection() as db:
        actions = {
            r[0]
            for r in db.execute("SELECT DISTINCT action FROM usage_events").fetchall()
        }
        assert {
            "question_insufficient",
            "question_closed",
            "deep_intel_keep",
            "deep_intel_dismiss",
            "mcp_fetched",
        } <= actions

    # 4. 无 LLM 配置时（409 / 403 WorkspaceError）优雅降级为纯 30 天账本重算
    for err_status, offset_days in ((409, 1), (403, 2)):
        def _raise_no_llm(*_a: Any, status: int = err_status, **_kw: Any) -> dict[str, Any]:
            raise WorkspaceError("无可用模型配置", status)

        env.sleep_review.model = _StubReviewModel(_raise_no_llm)
        degraded_day = (datetime.now(timezone.utc) + timedelta(days=offset_days)).date().isoformat()
        start_d = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat(timespec="microseconds")
        cutoff_d = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat(timespec="microseconds")
        # 插入一条新反馈确保 samples 非空以触发 invoke_bounded_review
        c_deg = _seed_candidate(
            env,
            source_id=src["id"],
            title=f"Degraded Mode Article {err_status}",
            url=f"https://example-roi.org/degraded-{err_status}",
            excerpt="Measured 2.4pJ/bit link efficiency in testbed.",
            domain="光互连",
            concepts=[f"degraded-concept-{err_status}"],
        )
        env.usage.save_reading_evaluation(
            target_type="candidate",
            target_id=c_deg,
            rating="high_value",
            reason="降级测试",
        )
        env.sleep_review.run(day=degraded_day, start=start_d, cutoff=cutoff_d, use_model=True)

        with env.workspace.connection() as db:
            row = db.execute(
                "SELECT finished_at, result_json FROM sleep_review_runs WHERE day=?",
                (degraded_day,),
            ).fetchone()
            assert row is not None and row["finished_at"] is not None
            rjson = json.loads(row["result_json"])
            assert rjson["status"] == "degraded_no_llm"
            assert rjson["requests"] == 0
            assert isinstance(rjson["taste_revision"], int)
        assert env.taste.unseen_sleep_update() is not None


# ==============================================================================
# Stage 3 测试项
# ==============================================================================


def test_10_whitebox_preferences_and_409_optimistic_lock(tmp_path: Path) -> None:
    """Test 10: update_preferences 白盒调节（depth_floor/exploration_quota/增翻概念/遗忘形态/撤销睡梦条款）与 409 乐观锁。"""
    env = _make_env(tmp_path)
    _activate_profile(env, domains=["AI算力", "光互连"], depth="expert")

    # 先沉淀一次信号形态权重 + 睡梦变更（含新增概念、新增条款、深度变更）
    source = env.sources.add(
        title="AI Infra", domain="AI算力", url="https://example-infra.org/rss", adapter="rss",
    )
    cluster_id, _ = _seed_cluster(
        env, source_id=source["id"], domain="AI算力",
        title="AI Infra Overview",
        url="https://example-infra.org/overview",
        excerpt="Overview of tensor parallelism in inference infrastructure.",
        signal_type="trend",
        concepts=["tensor-parallel"],
    )
    env.briefing.submit_feedback(cluster_id, verdict="too_shallow")
    # P1 新协议：睡梦增量以 contributions 携带真实反馈票 ID（可溯源、可整条失效）
    with env.workspace.connection() as db:
        fb_id = db.execute(
            "SELECT id FROM feedback_records WHERE article_key=? AND actor='user' AND revoked_at IS NULL",
            ("https://example-infra.org/overview",),
        ).fetchone()[0]
    sleep_day = datetime.now(timezone.utc).date().isoformat()
    sleep_state = env.taste.consolidate_from_sleep(
        sleep_day=sleep_day,
        reviewed_articles=[],
        taste_updates={"contributions": [
            {
                "kind": "concept", "term": "sleep-term", "polarity": "prefer",
                "domain": "AI算力", "direction_id": "", "day": sleep_day,
                "feedback_ids": [fb_id], "reason": "睡梦测试",
            },
            {
                "kind": "rule", "polarity": "prefer", "text": "睡梦临时条款：待撤销测试",
                "domain": "AI算力", "direction_id": "", "day": sleep_day,
                "feedback_ids": [fb_id], "evidence": "睡梦测试",
            },
            {
                "kind": "depth", "delta": 0.4, "reason": "睡梦抬高",
                "domain": "光互连", "direction_id": "", "day": sleep_day,
                "feedback_ids": [fb_id],
            },
        ]},
        searches_spawned=[],
        source_signals={"proven_hosts": [], "noisy_hosts": []},
    )
    rev = sleep_state["revision"]
    sleep_rule_id = next(
        r["id"] for r in sleep_state["editorial_rules"] if r["text"] == "睡梦临时条款：待撤销测试"
    )
    before_opt_floor = next(
        dc["before"] for dc in sleep_state["change_log"]["depth_changes"] if dc["topic"] == "光互连"
    )

    # 1. 修改单主题 depth_floor（调低解锁浅层/调整 L4）与 exploration_quota
    s1 = env.taste.update_preferences(
        revision=rev,
        topic_updates=[{"name": "AI算力", "depth_floor": 2.0, "pinned": True}],
        exploration_quota=0.2,
    )
    ai_topic = next(t for t in s1["topics"] if t["name"] == "AI算力")
    assert ai_topic["depth_floor"] == pytest.approx(2.0)
    assert ai_topic["pinned"] is True
    assert s1["exploration_quota"] == pytest.approx(0.2)

    # 2. 传入过期 revision 抛出 409 WorkspaceError
    with pytest.raises(WorkspaceError) as exc_info:
        env.taste.update_preferences(revision=rev, exploration_quota=0.3)
    assert exc_info.value.status == 409

    # 3. 手动添加概念并翻转极性
    s2 = env.taste.update_preferences(
        revision=s1["revision"],
        add_concepts=[{"term": "silicon-photonics", "polarity": "prefer"}],
    )
    assert s2["concept_weights"]["silicon-photonics"]["score"] > 0
    assert s2["concept_weights"]["silicon-photonics"]["manual"] is True

    s3 = env.taste.update_preferences(
        revision=s2["revision"],
        flip_concept="silicon-photonics",
    )
    assert s3["concept_weights"]["silicon-photonics"]["pos"] == pytest.approx(0.0)
    assert s3["concept_weights"]["silicon-photonics"]["neg"] >= 1.5
    assert s3["concept_weights"]["silicon-photonics"]["score"] < 0

    # 4. 遗忘信息形态
    assert "trend" in s3["signal_type_weights"]
    s4 = env.taste.update_preferences(
        revision=s3["revision"],
        forget_signal_type="trend",
    )
    assert "trend" not in s4["signal_type_weights"]
    assert "trend" in s4["manual_overrides"]["forgotten_signal_types"]

    # 5. 撤销睡梦单条变更（concept / rule / depth）
    s5 = env.taste.update_preferences(
        revision=s4["revision"],
        undo_sleep_item={"kind": "concept", "value": "sleep-term"},
    )
    assert "sleep-term" not in s5["concept_weights"]

    s6 = env.taste.update_preferences(
        revision=s5["revision"],
        undo_sleep_item={"kind": "rule", "value": sleep_rule_id},
    )
    assert all(r["id"] != sleep_rule_id for r in s6["editorial_rules"])

    s7 = env.taste.update_preferences(
        revision=s6["revision"],
        undo_sleep_item={"kind": "depth", "value": "光互连"},
    )
    opt_topic = next(t for t in s7["topics"] if t["name"] == "光互连")
    assert opt_topic["depth_floor"] == pytest.approx(before_opt_floor)


def test_11_version_history_and_rollback(tmp_path: Path) -> None:
    """Test 11: history(limit=10) 返回 source 与 change_log；rollback 校验 409 后生成 source='rollback' 新版本并保留历史。"""
    env = _make_env(tmp_path)
    _activate_profile(env, domains=["AI算力"])

    v1 = env.taste.current()
    v2 = env.taste.update_preferences(
        revision=v1["revision"],
        exploration_quota=0.2,
        add_concepts=[{"term": "nvlink-c2c", "polarity": "prefer"}],
    )
    v3 = env.taste.update_preferences(
        revision=v2["revision"],
        exploration_quota=0.3,
        add_concepts=[{"term": "pcie-gen7", "polarity": "suppress"}],
    )

    hist = env.taste.history(limit=10)
    assert len(hist) >= 3
    assert hist[0]["revision"] == v3["revision"]
    assert all("source" in h and "change_log" in h for h in hist)

    # 过期 revision 触发 409 乐观锁
    with pytest.raises(WorkspaceError) as exc_info:
        env.taste.rollback(target_revision=v1["revision"], revision=v2["revision"])
    assert exc_info.value.status == 409

    # 正确回滚至 v1，生成新 revision 且保留全量历史
    rolled = env.taste.rollback(target_revision=v1["revision"], revision=v3["revision"])
    assert rolled["revision"] > v3["revision"]
    assert rolled["source"] == "rollback"
    assert rolled["change_log"]["rolled_back_to"] == v1["revision"]
    assert rolled["change_log"]["from_revision"] == v3["revision"]
    assert rolled["exploration_quota"] == pytest.approx(v1["exploration_quota"])
    assert rolled["concept_weights"] == {}

    hist_after = env.taste.history(limit=10)
    revs_after = {h["revision"] for h in hist_after}
    assert {v1["revision"], v2["revision"], v3["revision"], rolled["revision"]} <= revs_after


def test_12_exploration_quota_and_no_llm_concept_fallback(tmp_path: Path) -> None:
    """Test 12: exploration_quota=0.0 严格不插入探索槽，0.2 按配额插入；preprocess_batch 无 LLM 回退 extract_concepts。"""
    env = _make_env(tmp_path)
    _activate_profile(env, domains=["AI算力"])

    s1 = env.sources.add(title="AI Arxiv", domain="AI算力", url="https://arxiv.org/rss/cs.DC", adapter="academic_arxiv")
    s2 = env.sources.add(title="AI Releases", domain="AI算力", url="https://github.com/org/repo/releases.atom", adapter="git_releases")
    s3 = env.sources.add(title="Quantum Arxiv", domain="量子计算", url="https://arxiv.org/rss/quant-ph", adapter="academic_arxiv")

    ai_arxiv_titles = [
        "CUDA Kernel Fusion Matrix Tiling",
        "TensorRT Quantization Calibration Latency",
        "NCCL AllReduce Ring Topology",
    ]
    ai_git_titles = [
        "PyTorch Compiler Dynamo Graph",
        "Triton Warp Scheduling Throughput",
        "vLLM PagedAttention Memory Allocation",
    ]
    for i, (t_arxiv, t_git) in enumerate(zip(ai_arxiv_titles, ai_git_titles), 1):
        _seed_candidate(
            env,
            source_id=s1["id"],
            title=t_arxiv,
            url=f"https://arxiv.org/abs/2502.1000{i}",
            excerpt=f"Achieves 1.6Tbps throughput and 35% speedup in {t_arxiv}.",
            domain="AI算力",
            concepts=["kernel-fusion"],
            signal_type="benchmark",
            depth=4,
            relevance=4.6,
            novelty=4.2,
            metrics=["1.6Tbps 吞吐"],
            cluster_key=f"ai-arxiv-{i}",
        )
        _seed_candidate(
            env,
            source_id=s2["id"],
            title=t_git,
            url=f"https://github.com/org/repo/releases/tag/v{i}.0.0",
            excerpt=f"New runtime engine delivers 224Gbps interconnect throughput in {t_git}.",
            domain="AI算力",
            concepts=["runtime-engine"],
            signal_type="benchmark",
            depth=4,
            relevance=4.5,
            novelty=4.0,
            metrics=["224Gbps 速率"],
            cluster_key=f"ai-git-{i}",
        )

    quantum_titles = [
        "Topological Qubit Majorana Braiding",
        "Superconducting Transmon Flux Noise",
    ]
    for j, q_title in enumerate(quantum_titles, 1):
        _seed_candidate(
            env,
            source_id=s3["id"],
            title=q_title,
            url=f"https://arxiv.org/abs/2502.2000{j}",
            excerpt=f"Measures {q_title} coherence boundary in experiment.",
            domain="量子计算",
            concepts=["topological-qubit"],
            signal_type="deep_dive",
            depth=4,
            relevance=3.0,
            novelty=3.0,
            metrics=[],
            cluster_key=f"quantum-exp-{j}",
        )

    day = datetime.now(timezone.utc).date().isoformat()
    st0 = env.taste.update_preferences(revision=env.taste.current()["revision"], exploration_quota=0.0)
    env.briefing.build_due(force=True, day=day)
    with env.workspace.connection() as db:
        exp0 = db.execute(
            "SELECT id FROM signal_clusters WHERE day=? AND is_exploration=1",
            (day,),
        ).fetchall()
        assert len(exp0) == 0

    env.taste.update_preferences(revision=st0["revision"], exploration_quota=0.2)
    env.briefing.build_due(force=True, day=day)
    with env.workspace.connection() as db:
        exp2 = db.execute(
            "SELECT id, domain, tier, is_exploration FROM signal_clusters WHERE day=? AND is_exploration=1",
            (day,),
        ).fetchall()
        assert len(exp2) == 1
        assert exp2[0]["domain"] == "量子计算"
        assert exp2[0]["tier"] == "T1"

    # 无 LLM 时 preprocess_batch(..., use_model=False) 回退 extract_concepts 填充 IntelligenceBrief.concepts
    prompt_cfg = env.settings.get_domain_prompts()["value"]
    row = {
        "title": "448G-SerDes Co-Packaged Optics Link Margin Analysis",
        "excerpt": "Experiments measure 1.6Tbps throughput and PAM4 BER across optical channels.",
        "domain": "光互连",
        "adapter": "academic_arxiv",
        "url": "https://arxiv.org/abs/2502.99999",
    }
    entries = preprocess_batch(
        env.settings,
        [row],
        prompt_cfg,
        model_uid="",
        language="source",
        taste_context=env.taste.public_prompt_context(),
        use_model=False,
    )
    assert len(entries) == 1
    assert entries[0].decision == "selected"
    assert entries[0].brief is not None
    assert entries[0].brief.method == "source"
    expected_concepts = tuple(extract_concepts(f"{row['title']} {row['excerpt'][:200]}", limit=5))
    assert entries[0].brief.concepts == expected_concepts
    assert len(entries[0].brief.concepts) >= 2
    assert normalize_concept("448G-SerDes") == "448g-serdes"


def test_briefing_synthesis_excludes_local_explanations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _make_env(tmp_path)
    calls: list[dict[str, Any]] = []

    def capture(**kwargs: Any) -> dict[str, str]:
        calls.append(kwargs)
        return {"reply": '{"synthesis":"综合公开变化","ideas":[]}', "model_uid": "test"}

    monkeypatch.setattr(env.settings, "get_model_pool", lambda: {
        "models": [{"uid": "test", "enabled": True, "api_key_configured": True}],
        "active_model_uid": "test",
    })
    monkeypatch.setattr(env.settings, "invoke_pool_model", capture)
    cluster = {
        "id": "cluster", "domain": "AI算力", "title": "公开动态",
        "summary": "公开原文摘要", "why_you": "命中探针：本地私有标记", "score": 9.0,
    }
    env.briefing._synthesize_briefing([cluster], total_top=1, raw_candidates=1, filtered_count=0, lang="zh-CN")
    digest = json.loads(calls[0]["messages"][0]["content"])[0]
    assert digest["summary"] == cluster["summary"]
    assert "本地私有标记" not in str(calls[0])


def test_mcp_historical_revision_binds_body_and_verification(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    revisions = []
    for phase in ("Alpha", "Beta"):
        evidence = f"Dynamic batching results for {phase}."
        item = env.workspace.import_item(
            filename=f"{phase}.txt", title=phase, domain="AI算力", media_type="text/plain",
            data=evidence.encode(), text=evidence,
            visibility="public_source", origin_url=f"https://example.org/{phase.lower()}",
        )
        reviewed = env.workspace.review_item(item["id"], revision_id=item["revision_id"], excerpt=evidence)
        previous = revisions[-1] if revisions else None
        revisions.append(env.knowledge.publish(
            item_id=item["id"], item_revision_id=reviewed["revision_id"], conditions=f"Conditions for {phase}",
            title=phase, request_id=phase, confirm=True, page_id=previous["id"] if previous else None,
            base_revision_id=previous["revision_id"] if previous else None,
        ))

    old, current = revisions
    result = env.mcp.get_knowledge(id=old["id"], version=old["revision_id"])
    assert result["entry"]["revision_id"] == old["revision_id"]
    assert "Dynamic batching results for Alpha." in result["markdown"]
    assert "Dynamic batching results for Beta." not in result["markdown"]
    assert result["verification"]["id"] == old["verification_id"]
    assert env.mcp.get_knowledge(id=old["id"])["entry"]["revision_id"] == current["revision_id"]
    with pytest.raises(WorkspaceError) as exc:
        env.mcp.get_knowledge(id=old["id"], version="missing")
    assert exc.value.status == 404


def test_candidate_prepare_upgrades_excerpt_and_preserves_old_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    env = _make_env(tmp_path)
    src = env.sources.add(title="Public feed", domain="AI算力", url="https://example.org/rss", adapter="rss")
    cid = _seed_candidate(
        env, source_id=src["id"], title="Dynamic batching evidence",
        url="https://example.org/article", excerpt="Batching improves goodput.",
        domain="AI算力",
    )
    app = Starlette(routes=[Route("/reader/{target_type}/{target_id}/prepare", reading_prepare, methods=["POST"])])
    for name, value in vars(env).items():
        setattr(app.state, name, value)
    app.state.upload_slot = asyncio.Semaphore(1)
    url = f"/reader/candidate/{cid}/prepare"
    calls = []
    def web_text(candidate: Any) -> str:
        calls.append(candidate.id)
        return "" if len(calls) == 1 else "The full technical article contains this result and its methodology."

    monkeypatch.setattr("mica.api.reading_reports._web_text", web_text)
    with TestClient(app) as client:
        excerpt = client.post(url, json={"mode": "excerpt_only"}).raise_for_status().json()["source"]
        assert client.post(url, json={"mode": "full"}).raise_for_status().json()["source"] == excerpt
        full = client.post(url, json={"mode": "full"}).raise_for_status().json()["source"]
        assert client.post(url, json={"mode": "full"}).raise_for_status().json()["source"] == full
    assert calls == [cid, cid]
    assert excerpt["coverage"] == "excerpt"
    assert full["coverage"] == "full_text" and full["id"] != excerpt["id"]
    with env.workspace.connection() as db:
        assert db.execute("SELECT 1 FROM reading_source_revisions WHERE id=?", (excerpt["id"],)).fetchone()


def test_signal_depth_feedback_preserves_value_before_and_after_replay(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    _activate_profile(env, domains=["AI算力"], depth="overview")
    source = env.sources.add(title="Benchmarks", domain="AI算力", url="https://example.org/rss", adapter="rss")
    cluster_id, _ = _seed_cluster(
        env, source_id=source["id"], domain="AI算力", title="KV Cache Benchmark",
        url="https://example.org/benchmark", excerpt="KV cache evaluated across four request mixes.",
        signal_type="benchmark", concepts=["kv-cache"],
    )
    env.briefing.submit_feedback(cluster_id, verdict="high_value")
    env.briefing.submit_feedback(cluster_id, verdict="too_shallow")
    env.briefing.submit_feedback(cluster_id, verdict="too_shallow")
    # 五态互斥统一行：深度票回写可见评价（medium_value + 理由「太浅」），跨页可回显不再丢行
    depth_eval = env.usage.get_reading_evaluation("signal_cluster", cluster_id)
    assert depth_eval is not None
    assert depth_eval["rating"] == "medium_value"
    assert depth_eval["reason"] == "太浅"
    for state in (env.taste.current(), env.taste.evolve_if_due(force=True, use_model=False)):
        assert "kv-cache" not in state["concept_weights"]
        assert state["signal_type_weights"]["benchmark"]["neg"] == pytest.approx(0.4)
        assert state["topics"][0]["depth_floor"] == pytest.approx(1.5)
    env.briefing.submit_feedback(cluster_id, verdict="useful")
    for state in (env.taste.current(), env.taste.evolve_if_due(force=True, use_model=False)):
        assert state["concept_weights"]["kv-cache"]["pos"] == pytest.approx(0.6)
        assert state["signal_type_weights"]["benchmark"]["pos"] == pytest.approx(0.4)
        assert state["signal_type_weights"]["benchmark"]["neg"] == pytest.approx(0.0)
        assert state["topics"][0]["depth_floor"] == pytest.approx(1.0)


@pytest.mark.parametrize("domain", ["交换芯片技术", "AI 工程学"])
def test_known_is_an_article_fact_across_ranking_and_sleep(tmp_path: Path, domain: str) -> None:
    env = _make_env(tmp_path)
    snap = _activate_profile(env, domains=[domain], depth="overview")
    profile = {**snap["active"]["profile"], "discovery_directions": [
        {"id": "shared-focus", "domain": domain, "name": "Shared benchmark", "terms": ["benchmark"]},
    ]}
    draft = env.profiles.save(profile=profile, revision_id=snap["active"]["revision_id"])["draft"]
    reviewed = env.profiles.review(revision_id=draft["revision_id"])["draft"]
    env.profiles.activate(revision_id=reviewed["revision_id"])
    source = env.sources.add(title="Benchmarks", domain=domain, url="https://example.org/rss", adapter="rss")

    def seed(title: str, slug: str, claim: str, result: str, *, key: str, delta: str, commentary: str = "") -> str:
        excerpt = f"{claim} {result} {commentary}".strip()
        candidate = _seed_candidate(env, source_id=source["id"], title=title, url=f"https://example.org/{slug}",
                                    excerpt=excerpt, domain=domain, concepts=["benchmark"], cluster_key=key)
        with env.workspace.connection(write=True) as db:
            db.execute("""UPDATE discovery_screenings SET brief_json=json_set(brief_json,
                '$.core_claim_evidence',?,'$.core_result_evidence',?,'$.knowledge_delta',?),
                score_json=json_set(score_json,'$.knowledge_delta',?) WHERE candidate_id=?""",
                       (claim, result, delta, delta, candidate))
        return candidate

    claim = "The benchmark schedules requests using the previous generation's fixed controller."
    result = "A side-by-side baseline shows queue latency of 64 ms on the older hardware."
    old = seed("Benchmark for the fixed controller", "old", claim, result, key="fixed-controller", delta="routine")
    repeat = seed("Earlier evaluation reproduced in a digest", "reprint", claim, result,
                  key="previous-findings", delta="routine", commentary="This excerpt summarizes the published finding.")
    new = seed("New benchmark for the fixed controller", "new", claim,
               "The new accelerator comparison measured 37 ms under concurrent bursts.",
               key="fixed-controller", delta="data_update")
    counter = seed("Benchmark under adversarial bursts", "counter", "The benchmark invalidates the fixed controller for burst traffic.",
                   "Observed tail latency increased to 89 ms after switching controllers.",
                   key="fixed-controller", delta="counter_evidence")
    updated = seed("Updated benchmark of the controller", "old?utm_source=version", claim,
                   "Under sparse workloads on different silicon, the controller reached 52 ms.",
                   key="fixed-controller", delta="data_update")
    env.taste.rate_article("candidate", old, verdict="useful")
    day = env.briefing._local_day()

    def scores() -> dict[str, float]:
        env.briefing._refresh_local_ranking(day, create=True)
        with env.workspace.connection() as db:
            return dict(db.execute("""SELECT m.candidate_id,s.score FROM signal_cluster_members m
                JOIN signal_clusters s ON s.id=m.cluster_id WHERE s.day=? AND m.is_primary=1""", (day,)))

    def projection() -> tuple[Any, ...]:
        state = env.taste.current()
        return tuple(state[key] for key in ("topics", "concept_weights", "signal_type_weights", "source_signals"))

    before, original = scores(), projection()
    screening_revision = env.taste.current()["revision"]
    marked = env.taste.rate_article("candidate", old, verdict="known")
    assert marked["evaluation"]["verdict"] == "known"
    assert not marked["evaluation"]["taste_applied"]
    repeat_mark = env.taste.rate_article("candidate", old, verdict="known")
    assert repeat_mark["taste_revision"] == marked["taste_revision"]
    after = scores()
    assert after[old] < before[old] and after[repeat] < before[repeat]
    assert all(after[candidate] == before[candidate] for candidate in (new, counter, updated))
    assert projection() == original
    with env.workspace.connection() as db:
        assert env.discovery._screening_preferences_current(db, None, screening_revision, None)

    with env.workspace.connection(write=True) as db:
        db.execute("""UPDATE taste_models SET payload_json=json_set(payload_json,
            '$.projection_version',2,'$.topics[0].depth_floor',3.5) WHERE is_active=1""")
    env.taste.open()
    assert scores() == after
    assert projection() == original

    now = datetime.now(timezone.utc)
    window_start = (now - timedelta(hours=1)).isoformat()
    env.sleep_review.run(day=day, start=window_start, cutoff=now.isoformat(), use_model=False)
    assert scores() == after
    assert projection() == original
    restored = env.taste.restore_article("candidate", old)
    assert restored["evaluation"]["verdict"] == "useful"
    assert scores() == before
    assert projection() == original


_VOLATILE_PROJECTION_KEYS = frozenset({"computed_at", "revision", "recent_deltas", "updated_at", "at"})


def _stable_projection(state: dict[str, Any]) -> Any:
    """去掉易变字段并四舍五入浮点后的画像投影，用于跨环境比较。"""

    def clean(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: clean(item) for key, item in sorted(value.items()) if key not in _VOLATILE_PROJECTION_KEYS}
        if isinstance(value, list):
            return sorted(json.dumps(clean(item), ensure_ascii=False) for item in value)
        if isinstance(value, float):
            return round(value, 4)
        return value

    return clean({key: state.get(key) for key in ("topics", "concept_weights", "signal_type_weights", "source_signals")})


def _briefing_scores(env: SimpleNamespace) -> dict[str, float]:
    day = env.briefing._local_day()
    env.briefing._refresh_local_ranking(day, create=True)
    with env.workspace.connection() as db:
        return dict(db.execute("""SELECT c.url,s.score FROM signal_cluster_members m
            JOIN signal_clusters s ON s.id=m.cluster_id
            JOIN feed_candidates c ON c.id=m.candidate_id
            WHERE s.day=? AND m.is_primary=1""", (day,)))


def _make_eval_env(root: Path, domain: str) -> tuple[SimpleNamespace, str, str]:
    root.mkdir(parents=True, exist_ok=True)
    env = _make_env(root)
    snap = _activate_profile(env, domains=[domain], depth="overview")
    profile = {**snap["active"]["profile"], "discovery_directions": [
        {"id": "shared-focus", "domain": domain, "name": "Shared benchmark", "terms": ["benchmark"]},
    ]}
    draft = env.profiles.save(profile=profile, revision_id=snap["active"]["revision_id"])["draft"]
    reviewed = env.profiles.review(revision_id=draft["revision_id"])["draft"]
    env.profiles.activate(revision_id=reviewed["revision_id"])
    source = env.sources.add(title="Benchmarks", domain=domain, url="https://example.org/rss", adapter="rss")
    focused = _seed_candidate(env, source_id=source["id"], title="Benchmark for the shared focus",
                              url="https://example.org/focused",
                              excerpt="The benchmark measures tail latency of the shared controller under bursts.",
                              domain=domain, concepts=["benchmark"], cluster_key="focused")
    off = _seed_candidate(env, source_id=source["id"], title="Unrelated engineering note",
                          url="https://example.org/off",
                          excerpt="A general note about developer tooling and editor configurations.",
                          domain=domain, concepts=["tooling"], cluster_key="off")
    return env, focused, off


@pytest.mark.parametrize("final_verdict,first_verdict", [("high_value", "useful"), ("irrelevant", "useful")])
@pytest.mark.parametrize("domain", ["交换芯片技术", "AI 工程学"])
def test_change_verdict_matches_direct_path(
    tmp_path: Path, domain: str, final_verdict: str, first_verdict: str,
) -> None:
    direct_env, direct_focus, direct_off = _make_eval_env(tmp_path / "direct", domain)
    changed_env, changed_focus, changed_off = _make_eval_env(tmp_path / "changed", domain)

    direct_env.taste.rate_article("candidate", direct_focus, verdict=final_verdict)
    changed_env.taste.rate_article("candidate", changed_focus, verdict=first_verdict)
    changed_env.taste.rate_article("candidate", changed_focus, verdict=final_verdict)

    assert _stable_projection(changed_env.taste.current()) == _stable_projection(direct_env.taste.current())
    assert _briefing_scores(changed_env) == _briefing_scores(direct_env)

    # 再次提交同一 verdict 不重复计入：不产生新画像版本，画像保持不变。
    revision = changed_env.taste.current()["revision"]
    repeat = changed_env.taste.rate_article("candidate", changed_focus, verdict=final_verdict)
    assert repeat["taste_revision"] == revision
    assert _stable_projection(changed_env.taste.current()) == _stable_projection(direct_env.taste.current())


@pytest.mark.parametrize("domain", ["交换芯片技术", "AI 工程学"])
def test_restore_returns_to_never_evaluated_baseline(tmp_path: Path, domain: str) -> None:
    untouched_env, untouched_focus, _ = _make_eval_env(tmp_path / "untouched", domain)
    cycled_env, cycled_focus, _ = _make_eval_env(tmp_path / "cycled", domain)

    baseline = _stable_projection(untouched_env.taste.current())
    baseline_scores = _briefing_scores(untouched_env)

    cycled_env.taste.rate_article("candidate", cycled_focus, verdict="high_value")
    assert _stable_projection(cycled_env.taste.current()) != baseline

    cycled_env.taste.restore_article("candidate", cycled_focus)
    assert _stable_projection(cycled_env.taste.current()) == baseline
    assert _briefing_scores(cycled_env) == baseline_scores


@pytest.mark.parametrize("domain", ["交换芯片技术", "AI 工程学"])
def test_bootstrap_matches_empty_ledger_replay(tmp_path: Path, domain: str) -> None:
    env, focus, _ = _make_eval_env(tmp_path, domain)

    bootstrap = _stable_projection(env.taste.current())
    direction_topics = [topic for topic in env.taste.current()["topics"] if topic.get("direction_id")]
    assert direction_topics
    assert all(topic["affinity"] == DIRECTION_TOPIC_BASELINE_AFFINITY for topic in direction_topics)

    env.taste.rate_article("candidate", focus, verdict="useful")
    assert _stable_projection(env.taste.current()) != bootstrap
    env.taste.restore_article("candidate", focus)
    assert _stable_projection(env.taste.current()) == bootstrap


@pytest.mark.parametrize("other_domain,other_direction", [
    ("AI 工程学", ""), ("交换芯片技术", "other-focus"),
])
def test_ranking_weights_isolate_scopes_and_restore(
    tmp_path: Path, other_domain: str, other_direction: str,
) -> None:
    env, focused, _ = _make_eval_env(tmp_path, "交换芯片技术")
    active = env.profiles.current()
    profile = {**active["profile"], "domains": ["交换芯片技术", "AI 工程学"]}
    profile["discovery_directions"] = [*profile["discovery_directions"],
        {"id": "other-focus", "domain": "交换芯片技术", "name": "Tensor", "terms": ["tensor"]}]
    draft = env.profiles.save(profile=profile, revision_id=active["revision_id"])["draft"]
    reviewed = env.profiles.review(revision_id=draft["revision_id"])["draft"]
    env.profiles.activate(revision_id=reviewed["revision_id"])
    source = env.sources.add(title="Other", domain=other_domain, url="https://other.example/rss", adapter="rss")
    other = _seed_candidate(env, source_id=source["id"], title="Tensor measurements",
                            url="https://other.example/tensor", excerpt="Tensor latency under realistic load.",
                            domain=other_domain, concepts=["benchmark"])
    assert env.taste.current()["ranking_weights"] == {}
    env.taste.rate_article("candidate", focused, verdict="high_value")
    positive = env.taste.current()["ranking_weights"]["交换芯片技术"]["shared-focus"]
    assert positive["concept_weights"]["benchmark"]["score"] > 0
    assert positive["signal_type_weights"]["deep_dive"]["score"] > 0
    env.taste.rate_article("candidate", other, verdict="irrelevant")
    weights = env.taste.current()["ranking_weights"]
    assert weights["交换芯片技术"]["shared-focus"] == positive
    assert weights[other_domain][other_direction]["signal_type_weights"]["deep_dive"]["score"] < 0
    env.taste.restore_article("candidate", other)
    assert env.taste.current()["ranking_weights"] == {"交换芯片技术": {"shared-focus": positive}}
    env.taste.restore_article("candidate", focused)
    assert env.taste.current()["ranking_weights"] == {}


def test_usage_event_preserves_direction_ranking_and_forgetting(tmp_path: Path) -> None:
    def semantic(scope: dict) -> dict:
        # 时间戳是顺带产物，契约只约束语义权重
        return {kind: {k: {key: val for key, val in e.items() if key != "updated_at"}
                       for k, e in (weights or {}).items()} for kind, weights in scope.items()}

    env, focused, _ = _make_eval_env(tmp_path, "交换芯片技术")
    env.usage.record_event(target_type="candidate", target_id=focused, release_id="scope-test",
        action="cited_in_output", meta={"domain": "交换芯片技术", "direction_id": "shared-focus",
        "concepts": ["benchmark"], "signal_type": "deep_dive"}, on_learning_event=env.taste.apply_usage_event)
    scoped = semantic(env.taste.current()["ranking_weights"]["交换芯片技术"]["shared-focus"])
    assert scoped["concept_weights"]["benchmark"]["score"] > 0
    env.taste.recompute_local()
    assert semantic(env.taste.current()["ranking_weights"]["交换芯片技术"]["shared-focus"]) == scoped
    with env.workspace.connection(write=True) as db:
        db.execute("""UPDATE taste_models SET payload_json=json_remove(
            json_set(payload_json,'$.projection_version',3),'$.ranking_weights') WHERE is_active=1""")
    env.taste.open()
    assert semantic(env.taste.current()["ranking_weights"]["交换芯片技术"]["shared-focus"]) == scoped
    env.taste.forget_concept(revision=env.taste.current()["revision"], concept="benchmark")
    env.taste.update_preferences(revision=env.taste.current()["revision"], forget_signal_type="deep_dive")
    env.taste.recompute_local()
    scoped = env.taste.current()["ranking_weights"]["交换芯片技术"]["shared-focus"]
    assert scoped == {"concept_weights": {}, "signal_type_weights": {}}


def test_protected_candidates_normalizes_item_urls_and_skips_withdrawn(tmp_path: Path) -> None:
    """回归：_protected_candidates 以关键字调用 canonical_article_key（keyword-only 签名），
    items 的 origin_url 规范化后进入保护 URL 集，withdrawn 资料不进保护集。"""
    env = _make_env(tmp_path)
    kept = env.workspace.import_item(
        filename="arxiv_note.txt",
        title="Arxiv Protected Note",
        domain="光互连",
        media_type="text/plain",
        data=b"arxiv origin note",
        text="arxiv origin note",
        origin_url="https://arxiv.org/pdf/2401.12345v2?utm_source=feed",
        visibility="public_source",
    )
    plain = env.workspace.import_item(
        filename="blog_note.txt",
        title="Blog Protected Note",
        domain="光互连",
        media_type="text/plain",
        data=b"blog origin note",
        text="blog origin note",
        origin_url="https://example.com/post/?utm_source=feed&ref=x",
        visibility="public_source",
    )
    dropped = env.workspace.import_item(
        filename="gone_note.txt",
        title="Withdrawn Note",
        domain="光互连",
        media_type="text/plain",
        data=b"withdrawn note",
        text="withdrawn note",
        origin_url="https://example.com/withdrawn",
        visibility="public_source",
    )
    env.workspace.withdraw_item(dropped["id"], revision_id=dropped["revision_id"], reason="不再保留")

    with env.workspace.connection() as db:
        protected_ids, protected_urls = DiscoveryService._protected_candidates(db)

    assert protected_urls == {
        "https://arxiv.org/abs/2401.12345",  # arxiv 版本号剥离
        "https://example.com/post",  # 尾斜杠与 utm/ref 追踪参数剥离
    }
    assert "https://example.com/withdrawn" not in protected_urls
    assert kept["id"] not in protected_ids and dropped["id"] not in protected_ids


def test_sleep_configurable_budget_batching_and_failover(tmp_path: Path) -> None:
    """验收 1：调整输入预算与每晚调用上限，装批条数随之变化，超载留队次日补完；主备切换按备模容量重装批。"""
    env = _make_env(tmp_path, review_model=_StubReviewModel())
    _activate_profile(env, domains=["AI算力"])
    _enable_sleep_model_review(env)
    with env.workspace.connection(write=True) as db:
        app_row = db.execute("SELECT value FROM workspace_settings WHERE key='app_configs'").fetchone()
        app_cfg = json.loads(app_row[0]) if app_row else {}
        app_cfg.setdefault("sleep", {}).update(max_input_tokens=800, max_output_tokens=1200, timeout_seconds=45)
        db.execute("INSERT OR REPLACE INTO workspace_settings VALUES ('app_configs',?,?,?)", (_json(app_cfg), _id(), _now()))
        disc_row = db.execute("SELECT value FROM workspace_settings WHERE key='discovery'").fetchone()
        disc_cfg = json.loads(disc_row[0])
        disc_cfg["sleep"]["max_calls_per_night"] = 1
        db.execute("UPDATE workspace_settings SET value=? WHERE key='discovery'", (_json(disc_cfg),))

    src = env.sources.add(title="Perf Source", domain="AI算力", url="https://perf.example/rss", adapter="rss")
    start_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="microseconds")
    total_items = 10
    for i in range(total_items):
        cid = _seed_candidate(
            env,
            source_id=src["id"],
            title=f"Inference Kernel Benchmark Part {i} With Detailed Memory Footprint And Latency Profile",
            url=f"https://perf.example/p-{i}",
            excerpt=(
                f"Measured throughput {40 + i} tokens/s, p99 latency {12 + i}ms, and KV cache utilization "
                f"across batch sizes 1..64 on H100 cluster with tensor parallelism degree {2 + (i % 4)}."
            ),
            domain="AI算力",
            concepts=[f"kernel-{i}"],
        )
        env.usage.save_reading_evaluation(target_type="candidate", target_id=cid, rating="high_value", reason="实测")
    cutoff = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(timespec="microseconds")
    day1 = datetime.now(timezone.utc).date().isoformat()
    day2 = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()

    env.sleep_review.run(day=day1, start=start_ts, cutoff=cutoff, use_model=True)
    with env.workspace.connection() as db:
        r1 = json.loads(db.execute("SELECT result_json FROM sleep_review_runs WHERE day=?", (day1,)).fetchone()[0])
    assert r1["status"] == "reviewed"
    assert r1["requests"] == 1 and r1["ingested"] == total_items
    assert 0 < r1["articles"] < total_items
    assert r1["pending_after"] == total_items - r1["articles"]

    # 次日调用次数放宽后，自动从队列补完剩余积压且不重算首日已复盘条目
    with env.workspace.connection(write=True) as db:
        disc_cfg = json.loads(db.execute("SELECT value FROM workspace_settings WHERE key='discovery'").fetchone()[0])
        disc_cfg["sleep"]["max_calls_per_night"] = 6
        db.execute("UPDATE workspace_settings SET value=? WHERE key='discovery'", (_json(disc_cfg),))
    env.sleep_review.run(day=day2, start=start_ts, cutoff=cutoff, use_model=True)
    with env.workspace.connection() as db:
        r2 = json.loads(db.execute("SELECT result_json FROM sleep_review_runs WHERE day=?", (day2,)).fetchone()[0])
    assert r2["ingested"] == 0
    assert r2["articles"] == r1["pending_after"]
    assert r2["pending_after"] == 0

    # 验证备模容量收缩换算逻辑
    cap_small = SettingsStore._sleep_candidate_input_budget(
        {"max_input_tokens": 0, "context_window": 4096}, requested_budget=16000, max_output=1024,
    )
    cap_large = SettingsStore._sleep_candidate_input_budget(
        {"max_input_tokens": 64000, "context_window": 128000}, requested_budget=16000, max_output=2200,
    )
    assert cap_small < 4096 and cap_large == 16000


def test_sleep_timeout_restart_recovery_and_version_lock(tmp_path: Path) -> None:
    """验收 2：模型超时与进程重启可同日补跑，不重复计权；改评后仅新版本生效，撤销清理依赖贡献。"""
    def _raise_timeout(**_kw: Any) -> dict[str, Any]:
        raise WorkspaceError("request timed out", 504)

    env = _make_env(tmp_path, review_model=_StubReviewModel(_raise_timeout))
    _activate_profile(env, domains=["光互连"])
    _enable_sleep_model_review(env)
    src = env.sources.add(title="Optics Lab", domain="光互连", url="https://lab.optics/rss", adapter="rss")
    start_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="microseconds")
    c1 = _seed_candidate(env, source_id=src["id"], title="PAM4 Eye Diagram Measurement", url="https://lab.optics/p1",
                         excerpt="Measured 22dB insertion loss margin at 224Gbps.", domain="光互连", concepts=["pam4"])
    c2 = _seed_candidate(env, source_id=src["id"], title="CPO Laser Thermal Coupling", url="https://lab.optics/p2",
                         excerpt="Measured 4.1pJ/bit optical interconnect power.", domain="光互连", concepts=["cpo"])
    env.usage.save_reading_evaluation(target_type="candidate", target_id=c1, rating="high_value", reason="有用1")
    env.usage.save_reading_evaluation(target_type="candidate", target_id=c2, rating="high_value", reason="有用2")
    cutoff = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(timespec="microseconds")
    today = datetime.now(timezone.utc).date().isoformat()

    env.sleep_review.run(day=today, start=start_ts, cutoff=cutoff, use_model=True)
    with env.workspace.connection() as db:
        r_fail = json.loads(db.execute("SELECT result_json FROM sleep_review_runs WHERE day=?", (today,)).fetchone()[0])
    assert r_fail["status"] == "model_interrupted"
    assert r_fail["articles"] == 0 and r_fail["pending_after"] == 2

    # 模拟进程重启恢复（open 清理遗留 lease）并改用正常模型同日补跑
    env.sleep_review.open()
    env.sleep_review.model = _StubReviewModel()
    env.sleep_review.run(day=today, start=start_ts, cutoff=cutoff, use_model=True)
    with env.workspace.connection() as db:
        r_ok = json.loads(db.execute("SELECT result_json FROM sleep_review_runs WHERE day=?", (today,)).fetchone()[0])
        items = {r["article_key"]: dict(r) for r in db.execute("SELECT * FROM sleep_review_items").fetchall()}
    assert r_ok["status"] == "reviewed"
    assert r_ok["articles"] == 2 and r_ok["pending_after"] == 0
    assert all(it["status"] == "reviewed" for it in items.values())

    # 改评版本锁：将 c1 改为 irrelevant，队列切换到新 feedback_id 并触发次日重算
    with env.workspace.connection(write=True) as db:
        env.usage.save_article_feedback(db, target_type="candidate", target_id=c1, verdict="irrelevant", reason="改评没兴趣")
        new_fb = db.execute(
            "SELECT id, verdict FROM feedback_records WHERE actor='user' AND revoked_at IS NULL AND verdict='irrelevant' LIMIT 1"
        ).fetchone()
    day2 = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()
    cutoff2 = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat(timespec="microseconds")
    env.sleep_review.run(day=day2, start=start_ts, cutoff=cutoff2, use_model=True)
    with env.workspace.connection() as db:
        row = db.execute("SELECT feedback_id, verdict, status FROM sleep_review_items WHERE article_key='https://lab.optics/p1'").fetchone()
    assert row["feedback_id"] == new_fb["id"] and row["verdict"] == "irrelevant" and row["status"] == "reviewed"


def test_sleep_cross_night_citations_verdict_boundaries_and_known(tmp_path: Path) -> None:
    """验收 3：跨夜只读锚点联合归纳、两条太浅禁止推导出正向偏好规则、已知不入队且不误删原好评。"""
    def _joint_handler(*, messages: list[dict[str, str]], **_kw: Any) -> dict[str, Any]:
        payload = json.loads(messages[0]["content"])
        reviews = [[row[0], "high_value" if row[2] == "high_value" else "medium_value", row[2] == "too_shallow"] for row in payload["rows"]]
        readonly = payload.get("readonly_rows") or []
        rules = []
        prefer = []
        depth = []
        if payload["rows"] and readonly and payload["rows"][0][2] == "high_value":
            rules.append({"polarity": "prefer", "text": "跨夜联合规则：保留 800G/1.6T 实测报告", "refs": [payload["rows"][0][0], readonly[0][0]]})
        shallow_keys = [row[0] for row in payload["rows"] if row[2] == "too_shallow"]
        if len(shallow_keys) >= 2:
            # 故意测试模型试图从两条「太浅」推导 prefer 规则与 prefer 概念——解码器必须拦截，只保留深度上调
            rules.append({"polarity": "prefer", "text": "非法正向规则：不应从太浅推导", "refs": shallow_keys})
            prefer.append({"term": "surface-review", "refs": shallow_keys})
            depth.append({"refs": shallow_keys, "delta": 0.3, "reason": "两篇太浅提升深度"})
        return {
            "reply": json.dumps({
                "reviews": reviews, "searches": [],
                "taste_updates": {"prefer_concepts": prefer, "depth_adjustments": depth, "editorial_rules": rules},
            }, ensure_ascii=False),
            "input_tokens": 200, "output_tokens": 100,
        }

    env = _make_env(tmp_path, review_model=_StubReviewModel(_joint_handler))
    _activate_profile(env, domains=["光互连"])
    _enable_sleep_model_review(env)
    src = env.sources.add(title="Optics Feed", domain="光互连", url="https://optics.org/rss", adapter="rss")
    start_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="microseconds")

    # Night 1: c1 high_value
    c1 = _seed_candidate(env, source_id=src["id"], title="800G Pluggable Optical Transceiver Power",
                         url="https://optics.org/n1", excerpt="Measured 9.5W per 800G OSFP module.", domain="光互连", concepts=["800g-osfp"])
    env.usage.save_reading_evaluation(target_type="candidate", target_id=c1, rating="high_value", reason="实测好文")
    day1 = datetime.now(timezone.utc).date().isoformat()
    env.sleep_review.run(day=day1, start=start_ts, cutoff=(datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(timespec="microseconds"), use_model=True)

    # 在 c1 上点「已知」不应入队也不覆盖 c1 原先的 high_value 队列状态
    with env.workspace.connection(write=True) as db:
        env.usage.save_article_feedback(db, target_type="candidate", target_id=c1, verdict="known", reason="已看")
    c_known_only = _seed_candidate(env, source_id=src["id"], title="Known Only Optical Note",
                                   url="https://optics.org/known-only", excerpt="Already known survey.", domain="光互连")
    with env.workspace.connection(write=True) as db:
        env.usage.save_article_feedback(db, target_type="candidate", target_id=c_known_only, verdict="known", reason="已知")

    # Night 2: c2 high_value (联合 Night 1 readonly anchor c1) + 2 篇 too_shallow
    c2 = _seed_candidate(env, source_id=src["id"], title="1.6T Optical Link Budget Study",
                         url="https://optics.org/n2", excerpt="Measured 1.6Tbps BER margin.", domain="光互连", concepts=["1.6t-optics"])
    s1 = _seed_candidate(env, source_id=src["id"], title="Surface Review One On Optics",
                         url="https://optics.org/s1", excerpt="High-level surface-review without hardware test data.", domain="光互连")
    s2 = _seed_candidate(env, source_id=src["id"], title="Surface Review Two On Optics",
                         url="https://optics.org/s2", excerpt="Another brief surface-review lacking ablation.", domain="光互连")
    env.usage.save_reading_evaluation(target_type="candidate", target_id=c2, rating="high_value", reason="高价值2")
    with env.workspace.connection(write=True) as db:
        env.usage.save_article_feedback(db, target_type="candidate", target_id=s1, verdict="too_shallow", reason="太浅")
        env.usage.save_article_feedback(db, target_type="candidate", target_id=s2, verdict="too_shallow", reason="太浅")

    day2 = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()
    env.sleep_review.run(day=day2, start=start_ts, cutoff=(datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat(timespec="microseconds"), use_model=True)

    with env.workspace.connection() as db:
        q_keys = {r["article_key"] for r in db.execute("SELECT article_key FROM sleep_review_items").fetchall()}
        r2 = json.loads(db.execute("SELECT result_json FROM sleep_review_runs WHERE day=?", (day2,)).fetchone()[0])
    assert "https://optics.org/known-only" not in q_keys
    assert r2["ingested"] == 3 and r2["articles"] == 3
    rule_texts = {r["text"] for r in env.taste.current()["editorial_rules"]}
    assert "跨夜联合规则：保留 800G/1.6T 实测报告" in rule_texts
    assert "非法正向规则：不应从太浅推导" not in rule_texts
    assert "surface-review" not in (env.taste.current()["sleep_learning"].get("concepts") or {})


def test_sleep_replay_gate_calibration_gain_on_held_out_articles(tmp_path: Path) -> None:
    """验收 4：反事实门禁拦截误杀正例词、拟合校准参数并提升未评价新文前五对比排序增益。"""
    def _noisy_sleep_handler(*, messages: list[dict[str, str]], **_kw: Any) -> dict[str, Any]:
        payload = json.loads(messages[0]["content"])
        reviews = []
        pos_keys = []
        neg_keys = []
        for row in payload["rows"]:
            key, _sec, vote, _eng, title, _claim, _exc = row
            if vote == "high_value":
                pos_keys.append(key)
                reviews.append([key, "high_value", False])
            else:
                neg_keys.append(key)
                reviews.append([key, "no_value", False])
        # 模型错误提出把正例与负例共同出现词 "study" 当成 suppress_concept，门禁/grounding 应阻止负增益
        return {
            "reply": json.dumps({
                "reviews": reviews, "searches": [],
                "taste_updates": {
                    "suppress_concepts": [{"term": "benchmark", "refs": neg_keys[:2]}] if len(neg_keys) >= 2 else [],
                },
            }, ensure_ascii=False),
            "input_tokens": 300, "output_tokens": 120,
        }

    env = _make_env(tmp_path, review_model=_StubReviewModel(_noisy_sleep_handler))
    _activate_profile(env, domains=["AI算力"])
    _enable_sleep_model_review(env)
    good_src = env.sources.add(title="ArXiv Good", domain="AI算力", url="https://arxiv.org/rss/cs.LG", adapter="academic_arxiv")
    bad_src = env.sources.add(title="Fluff RSS", domain="AI算力", url="https://fluff.news/rss", adapter="rss")
    start_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="microseconds")

    for i in range(3):
        g = _seed_candidate(
            env, source_id=good_src["id"], domain="AI算力", depth=4, evidence_level="primary", metrics=[f"{20 + i}% faster"],
            title=f"Kernel Study {i} Measured On H100", url=f"https://arxiv.org/abs/2501.000{i}",
            excerpt="Measured 35% lower tail latency across 64 GPUs with ablation.", concepts=["kernel-opt", "benchmark"],
        )
        b = _seed_candidate(
            env, source_id=bad_src["id"], domain="AI算力", depth=1, evidence_level="secondary", metrics=[],
            title=f"AI Benchmark Hype Commentary {i}", url=f"https://fluff.news/post/{i}",
            excerpt="Generic industry commentary mentioning benchmark without code or hardware metrics.", concepts=["hype-opinion", "benchmark"],
        )
        env.usage.save_reading_evaluation(target_type="candidate", target_id=g, rating="high_value", reason="一手实证")
        env.usage.save_reading_evaluation(target_type="candidate", target_id=b, rating="no_value", reason="无数据空谈")

    # 在睡梦前保存「仅反馈」画像快照，并保留未参与反馈的 2 篇全新检验文
    state_only_feedback = env.taste.recompute_local()
    today = datetime.now(timezone.utc).date().isoformat()
    env.sleep_review.run(day=today, start=start_ts, cutoff=(datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(timespec="microseconds"), use_model=True)
    with env.workspace.connection() as db:
        run_res = json.loads(db.execute("SELECT result_json FROM sleep_review_runs WHERE day=?", (today,)).fetchone()[0])
    assert run_res["ingested"] == 6 and run_res["articles"] == 6 and run_res["pending_after"] == 0
    assert run_res["effective_changes"] > 0 and run_res["replay_gate"]["evaluated"] == 6
    state_after_sleep = env.taste.current()
    cal = state_after_sleep["sleep_learning"].get("calibration") or {}
    assert cal.get("source_biases", {}).get(good_src["id"], {}).get("weight", 0) > 0
    assert cal.get("source_biases", {}).get(bad_src["id"], {}).get("weight", 0) < 0

    from mica.knowledge.taste import prepare_taste_lookup, score_cluster_with_taste
    heldout_good = {"domain": "AI算力", "source_id": good_src["id"], "adapter": "academic_arxiv", "depth": 4, "metrics": ["28% gain"],
                    "title": "New Kernel Ablation Study", "summary": "Measured H100 latency.", "concepts": ["kernel-opt"], "evidence_level": "primary"}
    heldout_bad = {"domain": "AI算力", "source_id": bad_src["id"], "adapter": "rss", "depth": 2, "metrics": [],
                   "title": "New Generic Trend Article", "summary": "Short opinion piece.", "concepts": ["hype-opinion"], "evidence_level": "secondary"}
    l_fb = prepare_taste_lookup(state_only_feedback)
    l_sl = prepare_taste_lookup(state_after_sleep)
    gap_fb = score_cluster_with_taste(heldout_good, l_fb)["score"] - score_cluster_with_taste(heldout_bad, l_fb)["score"]
    gap_sl = score_cluster_with_taste(heldout_good, l_sl)["score"] - score_cluster_with_taste(heldout_bad, l_sl)["score"]
    assert gap_sl > gap_fb


def test_l1_empirical_admission_quota_guards_noise_and_admits_evidence() -> None:
    """验证 L1 仅因缺关键词被拦且含可信定量实证的文章在开模筛选时获得有限配额，硬噪音仍严挡。"""
    from mica.knowledge.intelligence import (
        L1_UNMATCHED_TOPIC_REASON, empirical_l1_admission_score, evaluate_l1_noise, select_l1_empirical_admissions,
    )
    cfg = {
        "high_keywords": ["448G-SerDes", "Coherent-DSP", "PAM4-BER", "CPO-Switch"],
        "exclude_keywords": ["webinar"],
        "policy": {"positive_gate_mode": "all", "broad_source_patterns": []},
    }
    row_emp = {
        "title": "Zero-Copy RDMA Transport Overlossless Fabrics",
        "excerpt": "Measured 2.3x throughput improvement and 18us tail latency reduction in ablation benchmarks with open-source code released.",
        "domain": "光互连", "adapter": "rss", "url": "https://systems.example/rdma",
    }
    row_roundup = {
        "title": "Weekly Industry Roundup On Cloud",
        "excerpt": "120Gbps summary roundup of recent vendor talks.",
        "domain": "光互连", "adapter": "rss", "url": "https://news.example/roundup",
    }
    reason_emp, _ = evaluate_l1_noise(row_emp, cfg)
    assert reason_emp == L1_UNMATCHED_TOPIC_REASON
    assert empirical_l1_admission_score(row_emp) >= 3
    assert empirical_l1_admission_score(row_roundup) == 0
    admitted = select_l1_empirical_admissions([(0, row_emp, L1_UNMATCHED_TOPIC_REASON), (1, row_roundup, L1_UNMATCHED_TOPIC_REASON)], total_count=12)
    assert admitted == {0}


def test_sleep_exponential_backoff_and_restart_recovery(tmp_path: Path) -> None:
    """验证同日失败写入指数退避并阻止重复空耗，重启清退避或跨日自动恢复。"""
    calls = 0

    def _fail_handler(**_kw: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        raise WorkspaceError("upstream timeout", 504)

    env = _make_env(tmp_path, review_model=_StubReviewModel(_fail_handler))
    _activate_profile(env, domains=["光互连"])
    _enable_sleep_model_review(env)
    src = env.sources.add(title="Optics Lab", domain="光互连", url="https://lab.optics/rss", adapter="rss")
    cid = _seed_candidate(env, source_id=src["id"], domain="光互连", title="224G PAM4 Link",
                          url="https://lab.optics/backoff", excerpt="Measured 22dB IL.")
    env.usage.save_reading_evaluation(target_type="candidate", target_id=cid, rating="high_value", reason="有用")
    start_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="microseconds")
    cutoff = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(timespec="microseconds")
    today = datetime.now(timezone.utc).date().isoformat()

    env.sleep_review.run(day=today, start=start_ts, cutoff=cutoff, use_model=True)
    assert calls == 1
    with env.workspace.connection(write=True) as db:
        row = db.execute("SELECT attempts, next_retry_at FROM sleep_review_items").fetchone()
        assert row["attempts"] == 1 and row["next_retry_at"] is not None
        # 重置同日运行 finished_at=NULL 模拟同日立即再触发（未重启）：应被 next_retry_at 拦截不发请求
        db.execute("DELETE FROM sleep_review_runs WHERE day=?", (today,))
    env.sleep_review.run(day=today, start=start_ts, cutoff=cutoff, use_model=True)
    assert calls == 1

    # 进程重启恢复（open）清除 next_retry_at 后，换正常模型同日即可补跑成功
    env.sleep_review.open()
    with env.workspace.connection(write=True) as db:
        db.execute("DELETE FROM sleep_review_runs WHERE day=?", (today,))
    env.sleep_review.model = _StubReviewModel()
    env.sleep_review.run(day=today, start=start_ts, cutoff=cutoff, use_model=True)
    with env.workspace.connection() as db:
        it = db.execute("SELECT status, next_retry_at FROM sleep_review_items").fetchone()
    assert it["status"] == "reviewed" and it["next_retry_at"] is None


def test_sleep_takeaway_persisted_and_reused_as_readonly_anchor(tmp_path: Path) -> None:
    """验证第 4 列简短结论落库并在次夜作为 readonly_rows 锚点传入模型，不再重复加权。"""
    seen_payloads: list[dict[str, Any]] = []

    def _takeaway_handler(*, messages: list[dict[str, str]], **_kw: Any) -> dict[str, Any]:
        payload = json.loads(messages[0]["content"])
        seen_payloads.append(payload)
        reviews = [[row[0], "high_value", True, f"实证结论:{row[4][:16]}"] for row in payload["rows"]]
        return {"reply": json.dumps({"reviews": reviews, "searches": [], "taste_updates": {}}, ensure_ascii=False),
                "input_tokens": 120, "output_tokens": 60}

    env = _make_env(tmp_path, review_model=_StubReviewModel(_takeaway_handler))
    _activate_profile(env, domains=["光互连"])
    _enable_sleep_model_review(env)
    src = env.sources.add(title="Optics Lab", domain="光互连", url="https://lab.optics/rss", adapter="rss")
    start_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="microseconds")
    c1 = _seed_candidate(env, source_id=src["id"], domain="光互连", title="Coherent DSP Testbench",
                         url="https://lab.optics/t1", excerpt="Measured OSNR sensitivity.")
    env.usage.save_reading_evaluation(target_type="candidate", target_id=c1, rating="high_value", reason="首夜")
    day1 = datetime.now(timezone.utc).date().isoformat()
    env.sleep_review.run(day=day1, start=start_ts, cutoff=(datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(timespec="microseconds"), use_model=True)

    with env.workspace.connection() as db:
        payload1 = json.loads(db.execute("SELECT payload_json FROM sleep_review_items WHERE article_key='https://lab.optics/t1'").fetchone()[0])
    assert payload1.get("takeaway", "").startswith("实证结论:")

    c2 = _seed_candidate(env, source_id=src["id"], domain="光互连", title="Second Coherent Bench",
                         url="https://lab.optics/t2", excerpt="Measured BER under 4.2pJ/bit.")
    env.usage.save_reading_evaluation(target_type="candidate", target_id=c2, rating="high_value", reason="次夜")
    day2 = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()
    env.sleep_review.run(day=day2, start=start_ts, cutoff=(datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat(timespec="microseconds"), use_model=True)

    assert len(seen_payloads) == 2
    assert any(row[5].startswith("实证结论:") for row in seen_payloads[1].get("readonly_rows", []))


def test_invoke_bounded_review_enforces_deadline_and_backup_repacking(tmp_path: Path, monkeypatch: Any) -> None:
    """验证整次请求硬截止时间拦截超时备模尝试，以及剩余充足时按备模容量重装批。"""
    import time as _time
    import httpx
    from mica.knowledge import settings as settings_mod

    env = _make_env(tmp_path)
    monkeypatch.setenv("PRIMARY_KEY", "sk-primary")
    monkeypatch.setenv("BACKUP_KEY", "sk-backup")
    pool = env.settings.get_model_pool()
    rev = pool["revision_id"]
    env.settings.save_model_pool({
        "revision_id": rev,
        "active_model_uid": "m1",
        "models": [
            {"uid": "m1", "label": "Primary", "model_id": "m-primary", "provider": "openai",
             "protocol": "openai", "base_url": "https://api.example.com/v1", "api_key_env": "PRIMARY_KEY",
             "is_private_boundary": False, "max_output_tokens": 2048, "timeout_seconds": 120,
             "max_input_tokens": 16000, "enabled": True},
            {"uid": "m2", "label": "Backup", "model_id": "m-backup", "provider": "openai",
             "protocol": "openai", "base_url": "https://api.example.com/v1", "api_key_env": "BACKUP_KEY",
             "is_private_boundary": False, "max_output_tokens": 512, "timeout_seconds": 60,
             "max_input_tokens": 3000, "enabled": True},
        ],
        "apps": {"sleep": ["m1", "m2"]},
        "app_configs": {"sleep": {"strategy": "primary_backup", "thinking": "default", "reasoning_effort": "default",
                                  "max_input_tokens": 16000, "max_output_tokens": 2048, "timeout_seconds": 30}},
    })

    # 1) 主模失败后耗时耗尽截止时间 -> 不得发起备模请求并抛出 504
    clock = [100.0]
    monkeypatch.setattr(settings_mod.time, "monotonic", lambda: clock[0])
    chat_calls: list[dict[str, Any]] = []

    def _timeout_on_primary(**kw: Any) -> str:
        chat_calls.append({"model_id": kw["model_id"], "timeout": kw["timeout"], "content": kw["messages"][0]["content"]})
        clock[0] += 29.0
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(env.settings, "_invoke_chat", _timeout_on_primary)
    try:
        env.settings.invoke_bounded_review(
            system="sys", messages=[{"role": "user", "content": "hi"}],
            max_input_tokens=16000, max_output_tokens=2048,
        )
        raise AssertionError("expected 504 deadline abort")
    except WorkspaceError as exc:
        assert exc.status == 504
    assert [c["model_id"] for c in chat_calls] == ["m-primary"]

    # 2) 主模快速失败（仅耗 5s），切换备模按更小 max_input_tokens=3000 重装批并继承剩余 25s 截止
    clock[0] = 200.0
    chat_calls.clear()
    repacked_budgets: list[int] = []

    def _prepare(budget: int) -> tuple[list[dict[str, str]], Any]:
        repacked_budgets.append(budget)
        return [{"role": "user", "content": f"packed@{budget}"}], {"budget": budget}

    def _fail_fast_then_ok(**kw: Any) -> str:
        chat_calls.append({"model_id": kw["model_id"], "timeout": kw["timeout"], "content": kw["messages"][0]["content"]})
        if kw["model_id"] == "m-primary":
            clock[0] += 5.0
            raise WorkspaceError("primary unavailable", 502)
        return '{"reviews":[],"searches":[]}'

    monkeypatch.setattr(env.settings, "_invoke_chat", _fail_fast_then_ok)
    out = env.settings.invoke_bounded_review(
        system="sys", messages=[{"role": "user", "content": "hi"}],
        max_input_tokens=16000, max_output_tokens=2048, prepare_messages=_prepare,
    )
    assert repacked_budgets == [16000, 3000]
    assert out["batch_context"] == {"budget": 3000}
    assert chat_calls[1]["model_id"] == "m-backup" and chat_calls[1]["timeout"] == 25
