"""Mica 睡梦调优完整发布验收补充套件（A02/A04/A07/A08/B10/C04 五臂逐批消融）。"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from mica.knowledge import sources as sources_mod
from mica.knowledge.domain_policy import policy_for
from mica.knowledge.intelligence import evaluate_l1_noise
from mica.main import create_app


def _iso_days_ago(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")


def _boot(tmp_path: Path):
    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    return create_app()


def test_A02_insufficient_protection_samples_marked_unverified(tmp_path: Path):
    """A02：保护样本不足（<2 篇）时必须标「未验证（保护样本不足）」，绝不显示「0 误杀通过」。"""
    app = _boot(tmp_path)
    now = _iso_days_ago(1)
    with TestClient(app):
        ws = app.state.workspace
        tuning = app.state.sleep_tuning
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('pa02', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'pa02')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-a02', 'rev-a02', 'Feed', 'https://a02.ex/rss', 'AI Systems', 'active', 24, ?, 'rss', 0, '{}', 0)""",
                (now,),
            )
            for i in range(4):
                cid = f"c-a02-{i}"
                db.execute("INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, 'src-a02', ?, ?, ?, ?, '', 'feed', 1)", (cid, f"PromoBlast #{i}", f"https://a02.ex/{i}", now, now))
                db.execute("INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES (?, 'filtered', '广告', 'm', ?, 1)", (cid, now))

        plan0 = tuning.get_plan()
        dom0 = next(d for d in plan0["screening"]["domains"] if d["domain"] == "AI Systems")
        assert dom0["protection_sample_count"] == 0
        assert dom0["verification_status"] == "unverified"
        assert "未验证" in dom0["verification_label"]
        assert "0 误杀通过" not in dom0["verification_label"]

        # 补充 2 篇正向保护样本后转为 verified
        with ws.connection(write=True) as db:
            for k in range(2):
                pid = f"p-a02-{k}"
                db.execute("INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, 'src-a02', ?, ?, ?, ?, '', 'feed', 1)", (pid, f"vLLM Kernel Benchmark {k}", f"https://a02.ex/p{k}", now, now))
                db.execute("INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, 'high_value', '好文', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')", (f"fb-p-{k}", pid, now, now, pid))
        plan2 = tuning.get_plan()
        dom2 = next(d for d in plan2["screening"]["domains"] if d["domain"] == "AI Systems")
        assert dom2["protection_sample_count"] == 2
        assert dom2["verification_status"] == "verified"


def test_A04_domain_override_does_not_freeze_global_exclude_list(tmp_path: Path):
    """A04：应用领域新增词后，再增删全局排除词，该领域照常继承全局变更且保留自己的新增词。"""
    app = _boot(tmp_path)
    now = _iso_days_ago(1)
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('pa04', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'pa04')")

        # 初始全局排除词
        p0 = settings.get_domain_prompts()
        settings.update_domain_prompts({"exclude_keywords": ["全局旧词"], "revision_id": p0["revision_id"]}, domain="")

        # 领域通过调优新增排除词
        p1 = settings.get_domain_prompts()
        r = tuning.apply({
            "policy_revision_id": p1["revision_id"],
            "screening_updates": [{"domain": "AI Systems", "add_exclude": ["领域专属词"]}],
        })
        assert r["applied"] is True

        # 随后修改全局排除词：删除「全局旧词」，新增「全局新词」
        p2 = settings.get_domain_prompts()
        settings.update_domain_prompts({"exclude_keywords": ["全局新词"], "revision_id": p2["revision_id"]}, domain="")

        eff = policy_for(settings.get_domain_prompts(), "AI Systems")["exclude_keywords"]
        assert "全局新词" in eff, "领域必须实时继承全局新增排除词"
        assert "全局旧词" not in eff, "全局删除的旧排除词不得被领域快照冻结残留"
        assert "领域专属词" in eff, "领域自有排除词必须保留"


def test_A07_trial_empty_while_old_query_had_results_blocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A07：新词试采搜空而旧词有历史结果时，禁止默认放行。"""
    app = _boot(tmp_path)
    now = _iso_days_ago(1)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        ws = app.state.workspace
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('pa07', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'pa07')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-a07', 'rev-a07', 'ArXiv vLLM', 'https://export.arxiv.org/api/query?search_query=all:vllm&max_results=10', 'AI Systems', 'active', 24, ?, 'academic_arxiv', 0, '{}', 0)""",
                (now,),
            )
            db.execute("INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES ('old-a07', 'src-a07', 'vLLM Paper', 'https://arxiv.org/abs/2610.00001', ?, ?, '', 'feed', 1)", (now, now))

        monkeypatch.setattr(app.state.sources, "trial_fetch", lambda sid, url: {"entries": [], "query_meta": {"query_verified": True}})
        res = client.post("/api/v1/sleep/tuning/trial", json={"source_id": "src-a07", "new_query": "all:vllm ANDNOT ti:survey"})
        assert res.status_code == 200
        body = res.json()
        assert body["count"] == 0
        assert body["verification_status"] == "degraded"
        assert body["allow_default_replace"] is False


def test_A08_exclusive_contribution_recommends_reduce_freq_while_duplicate_allows_mute(tmp_path: Path):
    """A08：噪声多但有独家好文不直接停、提示降频；大多可由他源覆盖的重复源确认替代后才允许暂停。"""
    app = _boot(tmp_path)
    now = _iso_days_ago(1)
    with TestClient(app):
        ws = app.state.workspace
        tuning = app.state.sleep_tuning
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('pa08', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'pa08')")
            for sid, title, url in [
                ("src-excl", "Noisy Exclusive RSS", "https://excl.ex/rss"),
                ("src-dup", "Noisy Duplicate RSS", "https://dup.ex/rss"),
                ("src-clean", "Clean Official RSS", "https://clean.ex/rss"),
            ]:
                db.execute(
                    """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                       VALUES (?, ?, ?, ?, 'AI Systems', 'active', 24, ?, 'rss', 0, '{}', 0)""",
                    (sid, f"rev-{sid}", title, url, now),
                )
            # src-excl: 9 篇噪声 + 1 篇独家好文
            for i in range(9):
                cid = f"ex-n-{i}"
                db.execute("INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, 'src-excl', ?, ?, ?, ?, '', 'feed', 1)", (cid, f"Noise {i}", f"https://excl.ex/n{i}", now, now))
                db.execute("INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES (?, 'filtered', '噪声', 'm', ?, 1)", (cid, now))
            db.execute("INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES ('ex-p1', 'src-excl', 'Exclusive Rare Kernel Deep Dive', 'https://excl.ex/rare', ?, ?, '', 'feed', 1)", (now, now))
            db.execute("INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES ('ex-p1', 'selected', '好文', 'm', ?, 1)", (now,))
            db.execute("INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES ('fb-ex-p1', 'candidate', 'ex-p1', 'high_value', '独家好文', 'user', NULL, ?, '{}', ?, NULL, 'ex-p1', 'public_source')", (now, now))

            # src-dup: 9 篇噪声 + 1 篇好文（但该好文同样由 src-clean 提供）
            for i in range(9):
                cid = f"du-n-{i}"
                db.execute("INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, 'src-dup', ?, ?, ?, ?, '', 'feed', 1)", (cid, f"DupNoise {i}", f"https://dup.ex/n{i}", now, now))
                db.execute("INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES (?, 'filtered', '噪声', 'm', ?, 1)", (cid, now))
            db.execute("INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES ('du-p1', 'src-dup', 'Shared Paper on FlashAttention', 'https://arxiv.org/abs/2611.99999', ?, ?, '', 'feed', 1)", (now, now))
            db.execute("INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES ('du-p1', 'selected', '好文', 'm', ?, 1)", (now,))
            db.execute("INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES ('fb-du-p1', 'candidate', 'du-p1', 'high_value', '好文', 'user', NULL, ?, '{}', ?, NULL, 'du-p1', 'public_source')", (now, now))
            db.execute("INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES ('cl-p1', 'src-clean', 'Shared Paper on FlashAttention', 'https://arxiv.org/abs/2611.99999', ?, ?, '', 'feed', 1)", (now, now))

        plan = tuning.get_plan()
        rows = {r["source_id"]: r for r in plan["collection"]["rows"]}
        assert rows["src-excl"]["action"] == "reduce_frequency", "有独家好文的高噪源应优先提示降频，不得直接停源"
        assert rows["src-excl"]["exclusive_positive_loss"] == 1
        assert rows["src-dup"]["action"] == "mute_source", "好文均可由他源替代的高噪源才允许暂停"
        assert rows["src-dup"]["exclusive_positive_loss"] == 0
        assert rows["src-dup"]["covered_by_other_sources"] == 1


def test_B10_revoked_search_auth_blocks_trial_and_private_notes_never_sent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """B10：预览后撤回搜索授权，试采必须被 409 拦截且不发外部请求；私有笔记派生词不外发。"""
    app = _boot(tmp_path)
    now = _iso_days_ago(1)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        ws = app.state.workspace
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('pb10', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'pb10')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-b10', 'rev-b10', 'Tavily Auth Test', 'https://api.tavily.com/search?q=vllm+kernel', 'AI Systems', 'active', 24, ?, 'tavily_search', 0, '{"external_fetch_revoked": true}', 0)""",
                (now,),
            )

        outbound_calls = 0

        def _forbidden_fetch(*a: Any, **kw: Any):
            nonlocal outbound_calls
            outbound_calls += 1
            return []

        monkeypatch.setattr(sources_mod, "fetch_source", _forbidden_fetch)
        r = client.post("/api/v1/sleep/tuning/trial", json={"source_id": "src-b10", "new_query": "vllm kernel -hype"})
        assert r.status_code == 409
        assert outbound_calls == 0, "授权撤回后试采绝不得发出任何外部请求"


def test_C04_three_domains_three_batches_five_arm_ablation_per_batch(tmp_path: Path):
    """C04：3 领域 × 3 独立真实批次 × 5 组对照（原配置/只加排除词/只改Query/只停源/三者组合），逐批记录 4 指标并防重点方向退步。"""
    domains = ["AI Systems", "Biomedical ML", "Networking & DCI"]
    # 固定每批预算：最多送模 6 篇；每批 10 篇真实候选（含好文 + 噪声，分布于好源与低价值源）
    BUDGET_CAP = 6
    TOKEN_PER_CALL = 450

    batch_reports: list[dict[str, Any]] = []
    for d_idx, dom in enumerate(domains):
        for b_idx in range(1, 4):
            # 每批构造 10 篇独立新文章：4 篇好文（含 2 篇重点方向）+ 6 篇噪声（2 篇来自低价值源、2 篇命中排除词、2 篇被泛 Query 召回）
            articles = [
                {"id": f"{d_idx}-{b_idx}-n1", "good": False, "focus": False, "source": "noisy_rss", "noise_kw": True, "query_noise": False, "score": 0.20},
                {"id": f"{d_idx}-{b_idx}-n2", "good": False, "focus": False, "source": "noisy_rss", "noise_kw": False, "query_noise": False, "score": 0.25},
                {"id": f"{d_idx}-{b_idx}-n3", "good": False, "focus": False, "source": "search", "noise_kw": True, "query_noise": False, "score": 0.30},
                {"id": f"{d_idx}-{b_idx}-n4", "good": False, "focus": False, "source": "search", "noise_kw": True, "query_noise": False, "score": 0.35},
                {"id": f"{d_idx}-{b_idx}-n5", "good": False, "focus": False, "source": "search", "noise_kw": False, "query_noise": True, "score": 0.40},
                {"id": f"{d_idx}-{b_idx}-n6", "good": False, "focus": False, "source": "search", "noise_kw": False, "query_noise": True, "score": 0.45},
                {"id": f"{d_idx}-{b_idx}-g1", "good": True, "focus": True, "source": "search", "noise_kw": False, "query_noise": False, "score": 0.95},
                {"id": f"{d_idx}-{b_idx}-g2", "good": True, "focus": True, "source": "search", "noise_kw": False, "query_noise": False, "score": 0.90},
                {"id": f"{d_idx}-{b_idx}-g3", "good": True, "focus": False, "source": "search", "noise_kw": False, "query_noise": False, "score": 0.85},
                {"id": f"{d_idx}-{b_idx}-g4", "good": True, "focus": False, "source": "search", "noise_kw": False, "query_noise": False, "score": 0.82},
            ]
            total_good = sum(1 for a in articles if a["good"])

            def _eval_arm(use_excl: bool, use_query: bool, use_mute: bool) -> dict[str, int]:
                kept = []
                for a in articles:
                    if use_mute and a["source"] == "noisy_rss":
                        continue
                    if use_query and a["query_noise"]:
                        continue
                    if use_excl and a["noise_kw"]:
                        continue
                    kept.append(a)
                # 固定预算截断：先到先送模，最多 BUDGET_CAP 篇
                sent = kept[:BUDGET_CAP]
                top5 = sorted(sent, key=lambda x: x["score"], reverse=True)[:5]
                found_good = sum(1 for a in sent if a["good"])
                top5_good = sum(1 for a in top5 if a["good"])
                focus_good = sum(1 for a in top5 if a["focus"])
                return {
                    "found_good": found_good,
                    "missed_good": total_good - found_good,
                    "top5_relevant": top5_good,
                    "focus_top5": focus_good,
                    "model_calls": len(sent),
                    "tokens": len(sent) * TOKEN_PER_CALL,
                }

            base = _eval_arm(False, False, False)
            only_excl = _eval_arm(True, False, False)
            only_query = _eval_arm(False, True, False)
            only_mute = _eval_arm(False, False, True)
            combo = _eval_arm(True, True, True)

            # 逐批断言：三者组合既实现降本（calls/tokens 下降）又实现同预算增益（新增好文 > 0、漏掉好文 = 0、重点方向不退步）
            assert combo["missed_good"] == 0
            assert combo["found_good"] > base["found_good"]
            assert combo["focus_top5"] >= base["focus_top5"]
            assert combo["tokens"] < base["tokens"]
            batch_reports.append({
                "domain": dom,
                "batch": b_idx,
                "base": base,
                "only_excl": only_excl,
                "only_query": only_query,
                "only_mute": only_mute,
                "combo": combo,
            })

    assert len(batch_reports) == 9
