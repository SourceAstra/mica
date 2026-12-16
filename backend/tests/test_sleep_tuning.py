"""睡梦调优（Sleep Tuning）功能测试、规格测试与 HTTP API 测试。"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from mica.config import runtime_config
from mica.knowledge.intelligence import policy_for
from mica.knowledge.query_codec import (
    adapter_syntax_hint,
    check_anchor_preservation,
    extract_query,
    rewrite_query,
    validate_query,
)
from mica.knowledge.workspace import WorkspaceError
from mica.main import create_app


def _iso_days_ago(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).replace(microsecond=0).isoformat()


def _boot_app(tmp_path: Path):
    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    app = create_app()
    return app


def grant_trial_receipt(ws: Any, source_id: str, revision_id: str, query: str, *, count: int = 3) -> None:
    """离线桩：直插一张已通过的试采回执（12-15 起改词必须先试采，真实 trial_query 会出网）。"""
    with ws.connection(write=True) as db:
        row = db.execute("SELECT value FROM workspace_settings WHERE key='sleep_tuning_trials'").fetchone()
        receipts = json.loads(row["value"]) if row else {}
        receipts[f"{source_id}|{revision_id}|{query.strip()}"] = {
            "ok": True, "allow_default_replace": True, "status": "verified", "count": count,
            "old_captured": 0, "error": "", "recorded_at": _iso_days_ago(0),
        }
        db.execute(
            "INSERT OR REPLACE INTO workspace_settings (key, value, revision_id, updated_at) VALUES ('sleep_tuning_trials', ?, 'rev-trial', ?)",
            (json.dumps(receipts), _iso_days_ago(0)),
        )


def _seed_profile(ws: Any, domains: list[str], directions: list[dict[str, Any]] | None = None) -> None:
    payload = {
        "profile": {
            "domains": domains,
            "discovery_directions": directions or [],
        }
    }
    now = _iso_days_ago(1)
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('prof-rev-1', ?, ?)",
            (now, json.dumps(payload, ensure_ascii=False)),
        )
        db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'prof-rev-1')")


def _insert_source(
    ws: Any,
    sid: str,
    *,
    title: str,
    url: str,
    domain: str,
    adapter: str,
    locked: int = 0,
    config: dict[str, Any] | None = None,
) -> str:
    rev = f"rev-{sid}"
    with ws.connection(write=True) as db:
        db.execute(
            """INSERT INTO feed_sources
               (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
               VALUES (?, ?, ?, ?, ?, 'active', 24, '2026-12-01T00:00:00+00:00', ?, ?, ?, 0)""",
            (sid, rev, title, url, domain, adapter, locked, json.dumps(config or {}, ensure_ascii=False)),
        )
    return rev


def _insert_candidate_and_screening(
    ws: Any,
    cid: str,
    *,
    source_id: str,
    title: str,
    excerpt: str = "",
    decision: str = "filtered",
    reason: str = "推广营销噪声内容",
    days_ago: int = 2,
    verdict: str | None = None,
    fb_reason: str = "",
    visibility: str = "public_source",
) -> None:
    ts = _iso_days_ago(days_ago)
    with ws.connection(write=True) as db:
        db.execute(
            """INSERT INTO feed_candidates
               (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'feed', 1)""",
            (cid, source_id, title, f"https://example.com/{cid}", ts, ts, excerpt),
        )
        db.execute(
            """INSERT INTO discovery_screenings
               (candidate_id, decision, reason, model_uid, screened_at, material_revision)
               VALUES (?, ?, ?, 'test-model', ?, 1)""",
            (cid, decision, reason, ts),
        )
        if verdict:
            db.execute(
                """INSERT INTO feedback_records
                   (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility)
                   VALUES (?, 'candidate', ?, ?, ?, 'user', NULL, ?, '{}', ?, NULL, ?, ?)""",
                (f"fb-{cid}", cid, verdict, fb_reason, ts, ts, cid, visibility),
            )


# ---------------------------------------------------------------------------
# 1. query_codec 规格测试
# ---------------------------------------------------------------------------

def test_query_codec_all_adapters_and_param_preservation():
    # Tavily
    t_url = "https://api.tavily.com/search?q=LLM+inference&topic=news&days=7"
    spec = extract_query("tavily_search", t_url)
    assert spec.editable and spec.query == "LLM inference" and spec.param_name == "q"
    rewritten = rewrite_query("tavily_search", t_url, "LLM inference -融资 -招聘")
    assert "topic=news" in rewritten and "days=7" in rewritten
    assert extract_query("tavily_search", rewritten).query == "LLM inference -融资 -招聘"

    # arXiv
    a_url = "https://export.arxiv.org/api/query?search_query=ti:vllm+OR+abs:kv+cache&start=0&max_results=20&sortBy=submittedDate"
    spec_a = extract_query("academic_arxiv", a_url)
    assert spec_a.editable and spec_a.param_name == "search_query"
    rewritten_a = rewrite_query("academic_arxiv", a_url, "(ti:vllm OR abs:kv cache) ANDNOT ti:survey")
    assert "sortBy=submittedDate" in rewritten_a and "max_results=20" in rewritten_a

    # OpenAlex (保留 filter=is_paratext:false)
    o_url = "https://api.openalex.org/works?search=protein+folding&filter=is_paratext:false&per-page=25"
    rewritten_o = rewrite_query("openalex", o_url, "protein folding diffusion")
    assert "filter=is_paratext%3Afalse" in rewritten_o or "filter=is_paratext:false" in rewritten_o
    assert "per-page=25" in rewritten_o

    # PubMed
    p_url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed&term=crispr+delivery&retmax=30"
    rewritten_p = rewrite_query("pubmed_eutils", p_url, "crispr delivery[Title/Abstract] NOT review[Publication Type]")
    assert "db=pubmed" in rewritten_p and "retmax=30" in rewritten_p

    # Licensed providers (scopus / wos / ieee)
    for prov, param in (("scopus_api", "query"), ("wos_starter", "q"), ("ieee_xplore", "querytext")):
        built = rewrite_query(prov, "", "quantum error correction")
        assert f"{param}=" in built
        assert extract_query(prov, built).query == "quantum error correction"

    # Fixed streams
    for fixed in ("rss", "web", "git_releases"):
        assert not extract_query(fixed, "https://example.com/feed.xml").editable
        assert validate_query(fixed, "anything") is not None
        assert "固定流" in adapter_syntax_hint(fixed)


def test_query_codec_guardrails_syntax_cjk_complexity_and_anchor():
    assert validate_query("academic_arxiv", "vLLM 推理优化") is not None
    assert validate_query("pubmed_eutils", "单细胞测序") is not None
    assert validate_query("scopus_api", "大模型") is not None

    assert validate_query("academic_arxiv", "(ti:vllm OR abs:cache") is not None
    assert validate_query("tavily_search", '"unclosed quote') is not None
    assert validate_query("tavily_search", "AND llm inference") is not None
    assert validate_query("tavily_search", "llm inference OR") is not None
    assert validate_query("tavily_search", "llm\ninference") is not None

    assert validate_query("tavily_search", "llm -a -b -c") is None
    assert validate_query("tavily_search", "llm -a -b -c -d") is not None
    assert validate_query("tavily_search", "a OR b OR c OR d") is None
    assert validate_query("tavily_search", "a OR b OR c OR d OR e") is not None

    assert check_anchor_preservation("vLLM KV cache quantization", "vLLM quantization benchmark")
    assert not check_anchor_preservation("vLLM KV cache quantization", "cooking recipes pasta")
    assert check_anchor_preservation("old query", "AI Systems kernel optimization", domain_anchors=["AI Systems"])


# ---------------------------------------------------------------------------
# 2. 观察窗口（7/14d）校验测试
# ---------------------------------------------------------------------------

def test_tuning_window_days_policy_validation(tmp_path: Path):
    runtime_config.reset_cache()
    app = _boot_app(tmp_path)
    with TestClient(app):
        ws, tuning = app.state.workspace, app.state.sleep_tuning
        cfg_path = tmp_path / "runtime.toml"
        with ws.connection() as db:
            assert tuning._window_days(db) == 7

        cfg_path.write_text("[sleep]\ntuning_window_days = 14\n", encoding="utf-8")
        runtime_config.reset_cache()
        with ws.connection() as db:
            assert tuning._window_days(db) == 14

        for bad in (3, 30, 60, 90):
            cfg_path.write_text(f"[sleep]\ntuning_window_days = {bad}\n", encoding="utf-8")
            runtime_config.reset_cache()
            with ws.connection() as db:
                assert tuning._window_days(db) == 7
            assert any("tuning_window_days" in w for w in runtime_config.diagnostics(data_root=tmp_path)["warnings"])


# ---------------------------------------------------------------------------
# 3. 证据隔离、0 误杀、policy_for 继承、锁定源保护、差量撤销、冷却测试
# ---------------------------------------------------------------------------

def test_sleep_tuning_core_guardrails_and_delta_revert(tmp_path: Path):
    app = _boot_app(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning

        _seed_profile(
            ws,
            domains=["AI Systems"],
            directions=[{"id": "dir-ai-1", "name": "LLM Inference", "domain": "AI Systems", "depth": "inherit", "query": "LLM inference", "examples": []}],
        )

        # 全局共享排除词，验证 overrides[domain] 继承合并不会丢失全局排除词
        base_pol = settings.get_domain_prompts()
        settings.update_domain_prompts(
            {"exclude_keywords": ["广告推广"], "revision_id": base_pol["revision_id"]},
            domain="",
        )

        rev_tavily = _insert_source(
            ws, "src-tavily",
            title="AI Inference Search",
            url="https://api.tavily.com/search?q=LLM+inference&topic=news",
            domain="AI Systems",
            adapter="tavily_search",
        )
        rev_noisy = _insert_source(
            ws, "src-noisy",
            title="Noisy PR Feed",
            url="https://noisy.example.com/rss",
            domain="AI Systems",
            adapter="rss",
            locked=0,
        )
        rev_locked = _insert_source(
            ws, "src-locked",
            title="Locked Official Feed",
            url="https://locked.example.com/rss",
            domain="AI Systems",
            adapter="rss",
            locked=1,
        )

        _insert_candidate_and_screening(
            ws, "pos-1", source_id="src-tavily",
            title="vLLM PagedAttention Kernel Benchmark", decision="selected", reason="高深度实测",
            verdict="high_value",
        )
        for i in range(6):
            _insert_candidate_and_screening(
                ws, f"known-{i}", source_id="src-tavily",
                title=f"已知基础教程 Transformer {i}", decision="selected", reason="正常选中",
                verdict="known",
            )
        for i in range(6):
            _insert_candidate_and_screening(
                ws, f"shallow-{i}", source_id="src-tavily",
                title=f"LLM inference 浅显科普 {i}", decision="selected", reason="正常选中",
                verdict="too_shallow",
            )
        for i in range(10):
            _insert_candidate_and_screening(
                ws, f"noise-{i}", source_id="src-noisy",
                title=f"大模型公司融资招聘宣讲会第{i}期",
                decision="filtered", reason="推广营销噪声",
                verdict="irrelevant" if i < 5 else None,
            )
        for i in range(10):
            _insert_candidate_and_screening(
                ws, f"lnoise-{i}", source_id="src-locked",
                title=f"官方活动赞助推广公告 {i}",
                decision="filtered", reason="推广营销噪声",
                verdict="irrelevant" if i < 5 else None,
            )
        for i in range(5):
            _insert_candidate_and_screening(
                ws, f"dup-{i}", source_id="src-tavily",
                title=f"重复抓取测试词条 {i}",
                decision="filtered", reason="重复文章 duplicate",
            )

        # 1. 本地刷新
        ref = tuning.refresh(use_model=False, force=True)
        assert ref["status"] == "refreshed"
        plan = ref["plan"]
        assert plan["window_days"] == 7

        # 2. evidence_fingerprint 去重命中 unchanged
        ref2 = tuning.refresh(use_model=False, force=False)
        assert ref2["status"] == "unchanged"

        # 3. mute_source 判定 + locked 保护
        rows_by_id = {r["source_id"]: r for r in plan["collection"]["rows"]}
        assert rows_by_id["src-noisy"]["action"] == "mute_source" and not rows_by_id["src-noisy"]["locked"]
        assert rows_by_id["src-locked"]["action"] == "mute_source" and rows_by_id["src-locked"]["locked"]

        # 4. 实时预演：误杀告警 + 丢锚点拦截
        prev = tuning.preview({
            "exclude_checks": [
                {"domain": "AI Systems", "term": "vLLM"},
                {"domain": "AI Systems", "term": "融资招聘"},
            ],
            "query_checks": [
                {"source_id": "src-tavily", "new_query": "cooking pasta"},
                {"source_id": "src-tavily", "new_query": "LLM inference -融资"},
            ],
        })
        assert len(prev["exclude_warnings"]) == 1
        assert prev["exclude_warnings"][0]["term"] == "vLLM"
        assert prev["exclude_warnings"][0]["false_kill_count"] == 1
        assert any(not c["ok"] for c in prev["query_checks"])
        assert any(c["ok"] for c in prev["query_checks"])

        # 5. 修订号冲突 + 锁定源屏蔽拦截
        conflict_res = tuning.apply({
            "policy_revision_id": "stale-rev-999",
            "screening_updates": [{"domain": "AI Systems", "add_exclude": ["宣讲会"]}],
            "source_actions": [
                {"action": "mute_source", "source_id": "src-locked", "revision_id": rev_locked},
                {"action": "mute_source", "source_id": "src-noisy", "revision_id": "stale-src-rev"},
            ],
        })
        assert not conflict_res["applied"]
        statuses = {(r["kind"], r["target_id"]): r["status"] for r in conflict_res["results"]}
        assert statuses[("domain_exclude", "AI Systems")] == "conflict"
        assert statuses[("mute_source", "src-locked")] == "blocked"
        assert statuses[("mute_source", "src-noisy")] == "conflict"

        # 6. 正常应用：领域排除词继承合并、独立来源改词和停源。
        grant_trial_receipt(ws, "src-tavily", rev_tavily, "LLM inference -融资")
        apply_res = tuning.apply({
            "policy_revision_id": plan["policy_revision_id"],
            "screening_updates": [{"domain": "AI Systems", "add_exclude": ["宣讲会", "融资榜单"]}],
            "source_actions": [
                {"action": "edit_query", "source_id": "src-tavily", "revision_id": rev_tavily, "new_query": "LLM inference -融资"},
                {"action": "mute_source", "source_id": "src-noisy", "revision_id": rev_noisy},
            ],
        })
        assert apply_res["applied"]
        batch_id = apply_res["batch_id"]
        assert batch_id

        eff = policy_for(settings.get_domain_prompts(), "AI Systems")
        assert "广告推广" in eff["exclude_keywords"]
        assert "宣讲会" in eff["exclude_keywords"] and "融资榜单" in eff["exclude_keywords"]

        with ws.connection() as db:
            prow = db.execute(
                "SELECT c.revision_id, c.payload FROM profile_active a JOIN profile_configs c ON c.revision_id=a.revision_id WHERE a.id=1"
            ).fetchone()
            assert prow["revision_id"] == "prof-rev-1"
            assert json.loads(prow["payload"])["profile"]["discovery_directions"][0]["query"] == "LLM inference"
            url = db.execute("SELECT url FROM feed_sources WHERE id='src-tavily'").fetchone()[0]
            assert extract_query("tavily_search", url).query == "LLM inference -融资"
            srow = db.execute("SELECT status FROM feed_sources WHERE id='src-noisy'").fetchone()
            assert srow["status"] != "active"

        # 7. 中间用户手加“手加词”后差量撤销：保留“手加词”，仅撤回本批新增词并写 14 天冷却
        mid_pol = settings.get_domain_prompts()
        mid_eff = policy_for(mid_pol, "AI Systems")
        settings.update_domain_prompts(
            {"exclude_keywords": mid_eff["exclude_keywords"] + ["手加词"], "revision_id": mid_pol["revision_id"]},
            domain="AI Systems",
        )

        rev_res = tuning.revert(batch_id)
        assert rev_res["reverted"]
        after_eff = policy_for(settings.get_domain_prompts(), "AI Systems")
        assert "广告推广" in after_eff["exclude_keywords"]
        assert "手加词" in after_eff["exclude_keywords"]
        assert "宣讲会" not in after_eff["exclude_keywords"]
        assert "融资榜单" not in after_eff["exclude_keywords"]

        with ws.connection() as db:
            assert db.execute("SELECT status FROM feed_sources WHERE id='src-noisy'").fetchone()["status"] == "active"
            prow2 = db.execute(
                "SELECT c.payload FROM profile_active a JOIN profile_configs c ON c.revision_id=a.revision_id WHERE a.id=1"
            ).fetchone()
            assert json.loads(prow2["payload"])["profile"]["discovery_directions"][0]["query"] == "LLM inference"
            cools = [r["term"] for r in db.execute("SELECT term FROM sleep_query_cooldowns").fetchall()]
            assert any(c.startswith("tune:exclude:") for c in cools)
            assert any(c.startswith("tune:mute:") for c in cools)


# ---------------------------------------------------------------------------
# 4. 双阶段模型调用、隐私隔离（仅 public_source）与 0 误杀门禁测试
# ---------------------------------------------------------------------------

def test_model_stage1_stage2_privacy_and_isolation(tmp_path: Path):
    app = _boot_app(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning

        _seed_profile(ws, domains=["AI Systems"])
        _insert_source(
            ws, "src-arxiv",
            title="arXiv Inference",
            url="https://export.arxiv.org/api/query?search_query=ti:vllm+OR+abs:inference&max_results=20",
            domain="AI Systems",
            adapter="academic_arxiv",
        )

        _insert_candidate_and_screening(
            ws, "priv-1", source_id="src-arxiv",
            title="SECRET_INTERNAL_CODENAME_XYZ 私有文档",
            decision="filtered", reason="推广噪声",
            verdict="irrelevant", visibility="local_only",
        )
        _insert_candidate_and_screening(
            ws, "pub-pos", source_id="src-arxiv",
            title="vLLM FP8 KV-Cache Optimization",
            decision="selected", reason="高深度实测",
            verdict="high_value", visibility="public_source",
        )
        for i in range(6):
            _insert_candidate_and_screening(
                ws, f"pub-neg-{i}", source_id="src-arxiv",
                title=f"Survey of General AI Marketing Hype {i}",
                decision="filtered", reason="营销推广噪声",
                verdict="irrelevant" if i < 4 else None,
                visibility="public_source",
            )

        captured_prompts: list[str] = []

        def fake_invoke_bounded_review(*, system: str, messages: list[dict[str, str]], **kwargs: Any) -> dict[str, Any]:
            user_msg = messages[0]["content"]
            captured_prompts.append(system + "\n" + user_msg)
            assert "SECRET_INTERNAL_CODENAME_XYZ" not in user_msg
            if "query_rewrites" not in system:
                return {
                    "reply": json.dumps({
                        "domains": [{
                            "domain": "AI Systems",
                            "add_exclude": [
                                {"term": "Marketing Hype", "reason": "高频营销噪声"},
                                {"term": "vLLM", "reason": "恶意误杀测试词"},
                            ],
                        }]
                    }, ensure_ascii=False)
                }
            return {
                "reply": json.dumps({
                    "query_rewrites": [{
                        "source_id": "src-arxiv",
                        "diagnosis": "overbroad",
                        "new_query": "(ti:vllm OR abs:inference) ANDNOT ti:survey",
                        "reason": "排除泛泛综述，聚焦推理实现",
                    }]
                }, ensure_ascii=False)
            }

        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings (key, value, revision_id, updated_at) VALUES ('discovery', ?, 'rev-disc', '2026-12-09T00:00:00+00:00')",
                (json.dumps({"sleep": {"use_model": True, "tuning_enabled": True}}),),
            )
        settings.invoke_bounded_review = fake_invoke_bounded_review  # type: ignore[method-assign]
        res = tuning.refresh(use_model=True, force=True)
        assert res["status"] == "refreshed"
        assert len(captured_prompts) >= 2

        dom_plan = res["plan"]["screening"]["domains"][0]
        suggested_terms = [x["term"] for x in dom_plan["add_exclude"]]
        assert "Marketing Hype" in suggested_terms
        assert "vLLM" not in suggested_terms

        q_rows = [r for r in res["plan"]["collection"]["rows"] if r["action"] == "edit_query"]
        assert len(q_rows) == 1
        assert q_rows[0]["proposed_query"] == "(ti:vllm OR abs:inference) ANDNOT ti:survey"


# ---------------------------------------------------------------------------
# 5. Starlette 5 个 HTTP API 路由集成测试
# ---------------------------------------------------------------------------

def test_sleep_tuning_http_api_routes(tmp_path: Path):
    app = _boot_app(tmp_path)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        _seed_profile(app.state.workspace, domains=["AI Systems"])
        r_get = client.get("/api/v1/sleep/tuning")
        assert r_get.status_code == 200
        body = r_get.json()
        assert body["window_days"] in (7, 14)
        assert "screening" in body and "collection" in body

        r_ref = client.post("/api/v1/sleep/tuning/refresh", json={"use_model": False, "force": True})
        assert r_ref.status_code == 200
        assert r_ref.json()["status"] == "refreshed"

        r_prev = client.post("/api/v1/sleep/tuning/preview", json={"exclude_checks": [], "query_checks": []})
        assert r_prev.status_code == 200
        assert r_prev.json() == {"exclude_warnings": [], "query_checks": []}

        r_app = client.post("/api/v1/sleep/tuning/apply", json={})
        assert r_app.status_code == 200
        assert r_app.json()["applied"] is False

        r_rev = client.post("/api/v1/sleep/tuning/revert/nonexistent-batch", json={})
        assert r_rev.status_code == 404


def test_sleep_due_exception_isolation(tmp_path: Path):
    app = _boot_app(tmp_path)
    with TestClient(app):
        discovery = app.state.discovery
        called = {"consolidation": 0, "tuning": 0}

        def ok_consolidation(**kwargs: Any) -> dict[str, Any]:
            called["consolidation"] += 1
            return {"status": "rules_only"}

        def broken_tuning(**kwargs: Any) -> dict[str, Any]:
            called["tuning"] += 1
            raise RuntimeError("simulated sleep_tuning failure")

        discovery.sleep_review.run = ok_consolidation  # type: ignore[method-assign]
        discovery.sleep_tuning.run_if_due = broken_tuning  # type: ignore[method-assign]
        # 强制触发窗口到期逻辑不抛出异常
        try:
            discovery.sleep_tuning.run_if_due(use_model=False)
            assert False, "expected RuntimeError"
        except RuntimeError:
            pass
        # 通过 sleep_due 外层隔离验证不崩
        discovery.sleep_due()
        assert called["tuning"] >= 1

def test_shared_contracts_l1_reason_profile_updater_and_cooldown_monotonic(tmp_path: Path):
    """验证去重重构后跨模块共用契约：L1 命中解析、ProfileStore 方向词更新、冷却单调不缩短。"""
    from mica.knowledge.intelligence import L1_EXCLUDE_HIT_PREFIX, extract_l1_excluded_term
    from mica.knowledge.discovery_lineage import query_version, search_route

    # 1. L1 排除词命中前缀与解析函数同源
    assert extract_l1_excluded_term(f"{L1_EXCLUDE_HIT_PREFIX}融资快讯」跳过模型") == "融资快讯"
    assert extract_l1_excluded_term("正常筛选通过") == ""

    app = _boot_app(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        profiles = app.state.profiles
        tuning = app.state.sleep_tuning

        _seed_profile(
            ws,
            domains=["AI Systems"],
            directions=[{
                "id": "dir-1",
                "name": "LLM Serving",
                "domain": "AI Systems",
                "depth": "inherit",
                "query": "vllm serving",
                "public_search": True,
                "examples": [],
            }],
        )

        # 2. 历史撤销只恢复曾经生效的正式检索词。
        with ws.connection(write=True) as db:
            version = query_version("dir-1", "AI Systems", search_route(db)["version"], "vllm serving -hiring")
            db.execute(
                "INSERT INTO discovery_query_decisions (profile_revision,direction_id,query_version,state,changed_at) VALUES ('prior','dir-1',?,'adopted',?)",
                (version, _iso_days_ago(1)),
            )
        new_rev = profiles.update_direction_query("AI Systems", "vllm serving", "vllm serving -hiring")
        assert new_rev
        active = profiles.current() or {}
        dirs = (active.get("profile") or {}).get("discovery_directions") or []
        assert dirs[0]["query"] == "vllm serving -hiring"
        # 无匹配方向时返回 None 且不产生新 revision
        assert profiles.update_direction_query("AI Systems", "nonexistent query", "other") is None

        # 3. _add_cooldown 与 sleep_review 对齐：不会缩短已存在的更长冷却期
        with ws.connection(write=True) as db:
            tuning._add_cooldown(db, "tune:exclude:ai systems:广告", "AI Systems", "long_cooldown", "2026-12-20T00:00:00+00:00")
            row_long = db.execute(
                "SELECT cooled_until FROM sleep_query_cooldowns WHERE term = ?",
                ("tune:exclude:ai systems:广告",),
            ).fetchone()
            tuning._add_cooldown(db, "tune:exclude:ai systems:广告", "AI Systems", "shorter_should_not_override", "2026-12-10T00:00:00+00:00")
            row_after = db.execute(
                "SELECT cooled_until FROM sleep_query_cooldowns WHERE term = ?",
                ("tune:exclude:ai systems:广告",),
            ).fetchone()
        assert row_long and row_after
        assert row_after["cooled_until"] == row_long["cooled_until"]
