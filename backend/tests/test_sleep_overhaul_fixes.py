"""睡梦系统大改造回归测试：覆盖调度隔离、三态预算、L1 护栏、匿名零配置巩固、正词合流与三段漏斗寻源。"""

from __future__ import annotations

import json
import httpx
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from mica.config import runtime_config
from mica.knowledge.discovery import DiscoveryService
from mica.knowledge.settings import ModelProviderError
from mica.knowledge.gate import VerificationGate
from mica.knowledge.profile import ProfileStore
from mica.knowledge.questions import QuestionStore
from mica.knowledge.reading_sources import ReadingSources
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.settings import ReviewAttemptBudget, SettingsStore
from mica.knowledge.sleep_review import SleepReview
from mica.knowledge.sleep_tuning import SleepTuningService
from mica.knowledge.sources import DomainBranchStore, SourceStore
from mica.knowledge.taste import TasteModelService
from mica.knowledge.taste_scoring import prepare_taste_lookup, score_cluster_with_taste
from mica.knowledge.usage import UsageStore
from mica.knowledge.workspace import WorkspaceStore


def _iso_days_ago(days: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="microseconds")


def _setup_workspace(tmp_path: Path, domains: list[str] | None = None):
    ws = WorkspaceStore(tmp_path / "ws")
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
    branches = DomainBranchStore(ws)
    branches.open()
    reading_sources = ReadingSources(ws)
    reading_sources.open()
    questions = QuestionStore(ws, knowledge)
    questions.open()
    taste = TasteModelService(ws, profiles, usage, questions, settings)
    taste.open()
    review = SleepReview(ws, usage, settings, sources, reading_sources, taste=taste)
    review.open()
    tuning = SleepTuningService(
        ws, settings, sources,
        profile_provider=profiles.current,
        taste_provider=taste.screening_context,
        protected_terms_provider=taste._protected_concepts,
    )
    tuning.open()
    DiscoveryService(ws, sources, settings, sleep_review=review, sleep_tuning=tuning).open()
    saved = profiles.save(profile={
        "domains": domains or ["AI Systems"],
        "research_focus": ["KV-Cache"],
        "discovery_directions": [],
    })
    reviewed = profiles.review(revision_id=saved["draft"]["revision_id"])
    profiles.activate(revision_id=reviewed["draft"]["revision_id"])
    return ws, settings, profiles, sources, taste, review, tuning


def test_t1_t7_local_sleep_day_run_lease_and_fault_isolation(tmp_path: Path, monkeypatch):
    ws, settings, profiles, sources, taste, review, tuning = _setup_workspace(tmp_path)
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT OR REPLACE INTO workspace_settings (key, value, revision_id, updated_at) VALUES ('discovery', ?, 'rev-1', ?)",
            (json.dumps({"version": 1, "timezone": "Asia/Shanghai", "sleep": {"enabled": True, "time": "00:30", "use_model": False, "tuning_enabled": True}}), _iso_days_ago(0)),
        )

    calls = {"refresh": 0}
    orig_refresh = tuning.refresh

    def spy_refresh(*args: Any, **kwargs: Any):
        calls["refresh"] += 1
        return orig_refresh(*args, **kwargs)

    monkeypatch.setattr(tuning, "refresh", spy_refresh)
    first = tuning.run_if_due(use_model=False, day="2026-12-14")
    assert first["status"] in ("refreshed", "unchanged", "partial", "partial_retried", "budget_deferred")
    assert calls["refresh"] == 1

    # 同一个 sleep_day 再次触发必须 O(1) 返回 already_ran，不得重跑 refresh
    second = tuning.run_if_due(use_model=False, day="2026-12-14")
    assert second["status"] == "already_ran"
    assert calls["refresh"] == 1

    # 故障隔离：sleep_review.run 抛异常时，sleep_due 仍应继续调用 sleep_tuning.run_if_due
    engine = DiscoveryService(ws, sources, settings, sleep_review=review, sleep_tuning=tuning)
    monkeypatch.setattr(engine, "sleep_day", lambda: "2026-12-16")
    monkeypatch.setattr(review, "run", lambda **kwargs: (_ for _ in ()).throw(RuntimeError("simulated review outage")))
    monkeypatch.setattr(review, "collect_due", lambda *a, **kw: {"collected": 0})
    engine.sleep_due()
    assert calls["refresh"] == 2


def test_t3_t4_configurable_budget_and_three_way_failure_accounting(tmp_path: Path, monkeypatch):
    ws, settings, profiles, sources, taste, review, tuning = _setup_workspace(tmp_path)
    assert runtime_config.get("sleep", "tuning_max_calls_per_night") == 12
    assert runtime_config.get("sleep", "tuning_max_tokens_per_night") == 200000
    assert tuning.nightly_max_requests == 12
    assert tuning.nightly_max_tokens == 200000

    day = "2026-12-15"
    # 配置一个本地 ollama 候选模型以走完整 invoke_bounded_review 路径
    monkeypatch.setattr(
        settings,
        "_resolve_pool_candidates",
        lambda **kwargs: (
            [{
                "uid": "m-test", "protocol": "ollama", "base_url": "http://127.0.0.1:11434",
                "model_id": "test", "api_key_env": "", "request_max_tokens": 1000,
                "context_window": 32000, "timeout_seconds": 30, "reasoning_fields": False,
                "pricing": None, "user_agent": "",
            }],
            None,
            {"max_input_tokens": 16000, "timeout_seconds": 30},
        ),
    )
    attempt_budget = ReviewAttemptBudget(
        reserve=lambda db, tokens: tuning._reserve_nightly_budget(db, day, tokens),
        settle=lambda delta: tuning._settle_nightly_budget(day, delta),
        on_provider_reject=lambda: tuning._record_provider_reject(day),
        on_unknown_usage=lambda reserved: tuning._record_unknown_usage(day, reserved),
    )

    # 场景 A：HTTP 429 明确拒单且无 usage -> 退回 token 预留，保留 requests_used，记录 provider_rejects
    monkeypatch.setattr(
        settings,
        "_invoke_chat",
        lambda **kwargs: (_ for _ in ()).throw(ModelProviderError(429, "rate limited")),
    )
    try:
        settings.invoke_bounded_review(
            system="sys",
            messages=[{"role": "user", "content": "hello"}],
            max_output_tokens=1000,
            attempt_budget=attempt_budget,
        )
        assert False, "expected ModelProviderError"
    except ModelProviderError:
        pass
    with ws.connection() as db:
        b1 = dict(db.execute("SELECT requests_used, tokens_used, tokens_unknown, provider_rejects FROM sleep_tuning_budget WHERE day=?", (day,)).fetchone())
    assert b1["requests_used"] == 1
    assert b1["tokens_used"] == 0
    assert b1["provider_rejects"] == 1
    assert b1["tokens_unknown"] == 0

    # 场景 B：超时/断连且无 usage -> 保留保守预留，记入 tokens_unknown
    monkeypatch.setattr(
        settings,
        "_invoke_chat",
        lambda **kwargs: (_ for _ in ()).throw(httpx.ReadTimeout("read timed out")),
    )
    try:
        settings.invoke_bounded_review(
            system="sys",
            messages=[{"role": "user", "content": "hello"}],
            max_output_tokens=1000,
            attempt_budget=attempt_budget,
        )
        assert False, "expected WorkspaceError"
    except Exception:
        pass
    with ws.connection() as db:
        b2 = dict(db.execute("SELECT requests_used, tokens_used, tokens_unknown, provider_rejects FROM sleep_tuning_budget WHERE day=?", (day,)).fetchone())
    assert b2["requests_used"] == 2
    assert b2["tokens_used"] > 0
    assert b2["tokens_unknown"] > 0
    assert b2["provider_rejects"] == 1


def test_t6_l1_exclude_guardrails_domain_branches_and_schema_validation(tmp_path: Path):
    ws, settings, profiles, sources, taste, review, tuning = _setup_workspace(tmp_path, domains=["AI Systems"])
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT INTO domain_branches (id, domain, name, locked, baseline_page_id, created_at, keywords) VALUES ('br-1', 'AI Systems', 'Photonic Interconnect', 1, NULL, ?, ?)",
            (_iso_days_ago(5), json.dumps(["Lumentum", "Co-Packaged Optics"])),
        )
        db.execute(
            "INSERT INTO feed_sources (id, revision_id, title, url, domain, adapter, status, locked, config_json, interval_hours) VALUES ('s1', 'r1', 'AI Feed', 'https://example.com/rss', 'AI Systems', 'rss', 'active', 0, '{}', 24)",
        )
        # 仅 2 篇人工 irrelevant 样本（不足 3 篇），但有 1 篇正评
        ts = _iso_days_ago(1)
        for cid, title, verdict in [
            ("n1", "Exclusive Startup Funding Roundup #1", "irrelevant"),
            ("n2", "Exclusive Startup Funding Roundup #2", "irrelevant"),
            ("n3", "Lumentum Photonic Interconnect News #1", "irrelevant"),
            ("n4", "Lumentum Photonic Interconnect News #2", "irrelevant"),
            ("n5", "Lumentum Photonic Interconnect News #3", "irrelevant"),
            ("p1", "vLLM KV-Cache Quantization Kernel", "high_value"),
        ]:
            db.execute(
                "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, 's1', ?, ?, ?, ?, '', 'feed', 1)",
                (cid, title, f"https://example.com/{cid}", ts, ts),
            )
            db.execute(
                "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, ?, 'reason', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')",
                (f"fb-{cid}", cid, verdict, ts, ts, cid),
            )
        db.execute(
            "INSERT OR REPLACE INTO workspace_settings (key, value, revision_id, updated_at) VALUES ('discovery', ?, 'rev-d', ?)",
            (json.dumps({"sleep": {"use_model": True, "tuning_enabled": True}}), ts),
        )

    # 验证 domain_branches 的 name 与 keywords 自动受保护
    with ws.connection() as db:
        snap = tuning._collect_snapshot(db, window_days=30)
    protected = snap["protected"]
    assert "photonic interconnect" in protected
    assert "lumentum" in protected
    assert "co-packaged optics" in protected

    # 模型返回：1) 仅命中 2 篇人工 irrelevant 的 Funding Roundup -> 应被拒；2) 命中 3 篇但属于专题保护词的 Lumentum -> 应被拒
    settings.invoke_bounded_review = lambda **kwargs: {  # type: ignore[method-assign]
        "reply": json.dumps({
            "add_exclude": [
                {"domain": "AI Systems", "term": "Funding Roundup", "reason": "融资", "evidence_ids": ["n1", "n2"]},
                {"domain": "AI Systems", "term": "Lumentum", "reason": "误提", "evidence_ids": ["n3", "n4", "n5"]},
            ]
        })
    }
    res = tuning.refresh(use_model=True, force=True)
    dom_plan = res["plan"]["screening"]["domains"][0]
    suggested_terms = {x["term"] for x in dom_plan["add_exclude"]}
    assert "Funding Roundup" not in suggested_terms
    assert "Lumentum" not in suggested_terms
    assert "未验证" in dom_plan["verification_label"]

    # 模型返回空 JSON {}（缺必需键 add_exclude/domains）-> 应被严格校验拒绝而非静默通过
    settings.invoke_bounded_review = lambda **kwargs: {"reply": "{}"}  # type: ignore[method-assign]
    res_bad = tuning.refresh(use_model=True, force=True)
    assert res_bad["plan"]["partial_retry_pending"] is True


def test_c1_c2_zero_config_anonymous_grouping_and_strict_branch_isolation(tmp_path: Path):
    ws, settings, profiles, sources, taste, review, tuning = _setup_workspace(tmp_path, domains=["SecretInternalProject"])
    captured_payloads: list[str] = []

    def fake_review_llm(*, system: str, messages: list[dict[str, str]], **kwargs: Any) -> dict[str, Any]:
        captured_payloads.append(messages[0]["content"])
        return {
            "reply": json.dumps({
                "scopes": [
                    {
                        "scope_id": 1,
                        "add_rules": [
                            {
                                "kind": "prefer",
                                "label": "kernel benchmarks",
                                "keywords": ["kernel", "benchmark"],
                                "quote": "Detailed kernel benchmark results on Hopper GPUs",
                                "reason": "high signal",
                            }
                        ],
                    }
                ]
            })
        }

    settings.invoke_bounded_review = fake_review_llm  # type: ignore[method-assign]
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT INTO feed_sources (id, revision_id, title, url, domain, adapter, status, locked, config_json, interval_hours) VALUES ('s1', 'r1', 'Pub', 'https://example.com/rss', 'SecretInternalProject', 'rss', 'active', 0, '{}', 24)"
        )
        ts = _iso_days_ago(1)
        for cid, title, excerpt, verdict in [
            ("c1", "Kernel Benchmark A", "Our Hopper GPU kernel achieves 35% lower latency compared to baseline in testbed experiments.", "high_value"),
            ("c2", "Kernel Benchmark B", "Speculative decoding improves throughput by 2.4x compared to baseline in production benchmark evaluation.", "useful"),
            ("c3", "Fluff News C", "Press release about marketing event with zero technical data.", "irrelevant"),
        ]:
            db.execute(
                "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, 's1', ?, ?, ?, ?, ?, 'feed', 1)",
                (cid, title, f"https://example.com/{cid}", ts, ts, excerpt),
            )
            db.execute(
                "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, ?, 'ok', 'user', NULL, ?, ?, ?, NULL, ?, 'public_source')",
                (
                    f"fb-{cid}",
                    cid,
                    verdict,
                    ts,
                    json.dumps({
                        "candidate_id": cid,
                        "material_revision": 1,
                        "domain": "SecretInternalProject",
                        "topic_branch": "SecretBranchName",
                        "title": title,
                        "url": f"https://example.com/{cid}",
                        "quotes": [excerpt],
                    }),
                    ts,
                    cid,
                ),
            )
        db.execute(
            "INSERT OR REPLACE INTO workspace_settings (key, value, revision_id, updated_at) VALUES ('discovery', ?, 'rev-d', ?)",
            (json.dumps({"version": 1, "timezone": "Asia/Shanghai", "sleep": {"enabled": True, "time": "00:30", "use_model": True, "auto_search": False}}), ts),
        )

    review.run(day=datetime.now(timezone.utc).date().isoformat(), start=_iso_days_ago(7), cutoff=_iso_days_ago(0), use_model=True)
    # 必须真实触发零配置匿名出站载荷，且绝不能泄露私有领域名或专题名
    assert len(captured_payloads) >= 1
    for payload in captured_payloads:
        assert "SecretInternalProject" not in payload
        assert "SecretBranchName" not in payload

    # C2：严格专题隔离 —— topic_branch="" 的规则不得命中非空 topic_branch="Optics" 的文章
    taste_lookup = prepare_taste_lookup({
        "revision": "rev-t1",
        "topics": [],
        "sources": [],
        "keywords": [],
        "editorial_rules": [
            {
                "id": "r-empty-branch",
                "domain": "AI Systems",
                "direction_id": "",
                "topic_branch": "",
                "origin": "sleep",
                "polarity": "prefer",
                "criterion": "quantitative_comparison",
                "conditions": ["comparison_target"],
                "replay": {"status": "improved"},
                "feedback_ids": ["f1", "f2"],
            }
        ],
    })
    base_item = {
        "domain": "AI Systems",
        "confirmed_direction_id": "",
        "topic": "AI Systems",
        "title": "Kernel Throughput Study",
        "summary": "Kernel benchmark study",
        "concepts": ["kernel"],
        "depth": 0.7,
        "metrics": ["120 tok/s"],
        "grounded_quotes": ("Latency is 35% lower compared to baseline on Hopper GPUs.",),
        "verified_claims": (),
        "evidence_direction_id": "",
        "evidence_preference_blocked": False,
        "sleep_evidence_scale": 1.0,
        "adapter": "rss",
        "source_tier": "secondary",
        "signal_type": "engineering",
        "evidence_level": "primary",
        "source_id": "s1",
        "unique_sources": ["s1"],
        "kw_hits": ["kernel"],
    }
    res_same = score_cluster_with_taste({**base_item, "topic_branch": ""}, taste_lookup)
    res_other = score_cluster_with_taste({**base_item, "topic_branch": "Optics"}, taste_lookup)
    assert res_same["score"] > res_other["score"]


def test_c3_expansion_terms_pipe_to_stage2_while_keeping_auto_search(tmp_path: Path):
    ws, settings, profiles, sources, taste, review, tuning = _setup_workspace(tmp_path, domains=["AI Systems"])
    ts = _iso_days_ago(1)
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT INTO feed_sources (id, revision_id, title, url, domain, adapter, status, locked, config_json, interval_hours) VALUES ('s-tav', 'r1', 'AI Tavily', 'https://api.tavily.com/search?q=LLM+inference&topic=news', 'AI Systems', 'tavily_search', 'active', 0, '{}', 24)"
        )
        for cid, title, verdict in [
            ("h1", "Speculative Decoding and RadixAttention on Blackwell", "high_value"),
            ("h2", "RadixAttention Prefix Caching Benchmarks in Production", "high_value"),
            ("s1", "ShallowTerm Intro Overview for Beginners", "too_shallow"),
            ("s2", "ShallowTerm Quick Guide 101", "too_shallow"),
        ]:
            db.execute(
                "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, 's-tav', ?, ?, ?, ?, '', 'feed', 1)",
                (cid, title, f"https://example.com/{cid}", ts, ts),
            )
            db.execute(
                "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, ?, 'ok', 'user', NULL, ?, ?, ?, NULL, ?, 'public_source')",
                (
                    f"fb-{cid}",
                    cid,
                    verdict,
                    ts,
                    json.dumps({"candidate_id": cid, "material_revision": 1, "domain": "AI Systems", "title": title, "concepts": ["RadixAttention"] if verdict == "high_value" else ["ShallowTerm"]}),
                    ts,
                    cid,
                ),
            )

    review.run(day=datetime.now(timezone.utc).date().isoformat(), start=_iso_days_ago(7), cutoff=_iso_days_ago(0), use_model=False)
    with ws.connection() as db:
        out = json.loads(db.execute("SELECT result_json FROM sleep_review_runs ORDER BY day DESC LIMIT 1").fetchone()[0])
    exp = out.get("expansion_terms") or []
    ai_terms = {str(x["term"]).casefold() for x in exp if x.get("domain") == "AI Systems"}
    assert "radixattention" in ai_terms
    assert "shallowterm" not in ai_terms

    with ws.connection() as db:
        loaded = tuning._load_expansion_terms(db)
    assert "radixattention" in {str(t["term"]).casefold() for t in loaded.get("ai systems", [])}


def test_c4_domain_level_three_stage_funnel_and_source_focus(tmp_path: Path):
    ws, settings, profiles, sources, taste, review, tuning = _setup_workspace(
        tmp_path, domains=["UnreadDom", "BrokenDom", "ShortfallDom", "LowYieldDom"]
    )
    ts = _iso_days_ago(2)
    with ws.connection(write=True) as db:
        # 1) UnreadDom: 6 篇已抓、0 篇评价 -> insufficient_feedback（绝不触发寻源）
        db.execute("INSERT INTO feed_sources (id, revision_id, title, url, domain, adapter, status, locked, config_json, interval_hours) VALUES ('su', 'r1', 'U', 'https://u.example/rss', 'UnreadDom', 'rss', 'active', 0, '{}', 24)")
        for i in range(6):
            db.execute("INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, 'su', ?, ?, ?, ?, '', 'feed', 1)",
                       (f"u{i}", f"U {i}", f"https://u.example/{i}", ts, ts))

        # 2) BrokenDom: 3 个源全部报错、0 篇采集 -> collection_failure（绝不触发寻源）
        for i in range(3):
            db.execute("INSERT INTO feed_sources (id, revision_id, title, url, domain, adapter, status, locked, config_json, last_error, interval_hours) VALUES (?, 'r1', 'B', ?, 'BrokenDom', 'rss', 'active', 0, '{}', 'HTTP 500', 24)",
                       (f"sb{i}", f"https://b{i}.example/rss"))

        # 3) ShortfallDom: 1 篇采集、0 报错 -> supply_shortfall（进入 source_focus）
        db.execute("INSERT INTO feed_sources (id, revision_id, title, url, domain, adapter, status, locked, config_json, interval_hours) VALUES ('ss', 'r1', 'S', 'https://s.example/rss', 'ShortfallDom', 'rss', 'active', 0, '{}', 24)")
        db.execute("INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES ('ss0', 'S0', 'https://s.example/0', ?, ?, '', 'feed', 1)".replace("'S0'", "'ss', 'S0'"), (ts, ts))

        # 4) LowYieldDom: 6 篇采集、6 篇已评且 0 篇正评 -> low_positive_yield（进入 source_focus）
        db.execute("INSERT INTO feed_sources (id, revision_id, title, url, domain, adapter, status, locked, config_json, interval_hours) VALUES ('sl', 'r1', 'L', 'https://l.example/rss', 'LowYieldDom', 'rss', 'active', 0, '{}', 24)")
        for i in range(6):
            db.execute("INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, 'sl', ?, ?, ?, ?, '', 'feed', 1)",
                       (f"l{i}", f"L {i}", f"https://l.example/{i}", ts, ts))
            db.execute("INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, 'irrelevant', 'bad', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')",
                       (f"fbl{i}", f"l{i}", ts, ts, f"l{i}"))

    review.run(day=datetime.now(timezone.utc).date().isoformat(), start=_iso_days_ago(7), cutoff=_iso_days_ago(0), use_model=False)
    with ws.connection() as db:
        res = json.loads(db.execute("SELECT result_json FROM sleep_review_runs ORDER BY day DESC LIMIT 1").fetchone()[0])
    by_dom = {item["domain"]: item for item in res["direction_diagnostics"]["items"]}
    assert "UnreadDom" in by_dom, f"got diagnostics: {res.get('direction_diagnostics')}"
    assert by_dom["UnreadDom"]["classification"] == "insufficient_feedback"
    assert by_dom["BrokenDom"]["classification"] == "collection_failure"
    assert by_dom["ShortfallDom"]["classification"] == "supply_shortfall"
    assert by_dom["LowYieldDom"]["classification"] == "low_positive_yield"

    today = datetime.now(timezone.utc).date().isoformat()
    with ws.connection(write=True) as db:
        raw = json.loads(db.execute("SELECT value FROM workspace_settings WHERE key='discovery'").fetchone()[0])
        raw.setdefault("sleep", {}).update(auto_search=True, domain_search=[])
        db.execute("UPDATE workspace_settings SET value=? WHERE key='discovery'", (json.dumps(raw),))
    # 只开 auto_search、未逐领域授权：领域名属私有配置，缺口绝不外发
    assert review.source_focus(today) == []
    # 逐领域授权后仅 shortfall / low_positive_yield 进入，且不把领域名当 query、版本号不含日期
    with ws.connection(write=True) as db:
        raw = json.loads(db.execute("SELECT value FROM workspace_settings WHERE key='discovery'").fetchone()[0])
        raw["sleep"]["domain_search"] = ["ShortfallDom", "LowYieldDom"]
        db.execute("UPDATE workspace_settings SET value=? WHERE key='discovery'", (json.dumps(raw),))
    focus = review.source_focus(today)
    focus_doms = {item["domain"] for item in focus}
    assert "ShortfallDom" in focus_doms
    assert "LowYieldDom" in focus_doms
    assert "UnreadDom" not in focus_doms
    assert "BrokenDom" not in focus_doms
    for item in focus:
        assert item["query"] == ""
        assert today not in item["query_version"]


def test_t6_edit_query_requires_successful_trial_when_enforced(tmp_path: Path, monkeypatch):
    ws, settings, profiles, sources, taste, review, tuning = _setup_workspace(tmp_path, domains=["AI Systems"])
    ts = _iso_days_ago(1)
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT INTO feed_sources (id, revision_id, title, url, domain, adapter, status, locked, config_json, interval_hours) VALUES ('s-tav', 'rev-1', 'AI Tavily', 'https://api.tavily.com/search?q=LLM+inference&topic=news', 'AI Systems', 'tavily_search', 'active', 0, '{}', 24)"
        )

    # 1) 未试采直接应用且开启 require_trial -> 必须拦截
    blocked = tuning.apply({
        "require_trial": True,
        "source_actions": [{"action": "edit_query", "source_id": "s-tav", "revision_id": "rev-1", "new_query": "LLM inference -融资"}],
    })
    assert blocked["applied"] is False
    assert blocked["results"][0]["status"] == "blocked"
    assert "试采验证" in blocked["results"][0]["error"]

    # 2) 试采成功并写入通过回执后 -> 允许应用
    monkeypatch.setattr(
        sources,
        "trial_fetch",
        lambda sid, url: {
            "entries": [{"title": "vLLM Kernel", "url": "https://example.com/1", "published_at": ts}],
            "query_meta": {"query_verified": True},
        },
    )
    tr = tuning.trial_query("s-tav", "LLM inference -融资")
    assert tr["allow_default_replace"] is True

    # 3) 试采后再改动检索词 -> 原回执不匹配，重新拦截
    changed = tuning.apply({
        "require_trial": True,
        "source_actions": [{"action": "edit_query", "source_id": "s-tav", "revision_id": "rev-1", "new_query": "LLM inference -招聘"}],
    })
    assert changed["applied"] is False
    assert changed["results"][0]["status"] == "blocked"

    # 4) 按已试采通过的词提交 -> 成功生效
    ok = tuning.apply({
        "require_trial": True,
        "source_actions": [{"action": "edit_query", "source_id": "s-tav", "revision_id": "rev-1", "new_query": "LLM inference -融资"}],
    })
    assert ok["applied"] is True
