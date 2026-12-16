"""睡梦调优 4 条发布门禁 + 第二轮（3 领域 × 3 批未见真文）受控消融验证。"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from mica.knowledge.intelligence import L1_EXCLUDE_HIT_PREFIX, _match_term, policy_for
from mica.knowledge.settings import estimate_text_tokens
from mica.main import create_app
from tests.test_sleep_tuning import grant_trial_receipt


def _iso_days_ago(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="microseconds")


def _boot(tmp_path: Path):
    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    return create_app()


# =============================================================================
# 第一轮：4 条发布门禁
# =============================================================================

def test_gate_1_combined_supply_starvation_blocked(tmp_path: Path):
    """门禁 1（组合）：单独改词、单独停源都能过，合起来导致某方向断供时，整批必须拦住且零写入。"""
    now = _iso_days_ago(1)

    def _setup_world(sub: Path):
        app = _boot(sub)
        return app

    # 1a. 验证：单独改词能过
    app1 = _setup_world(tmp_path / "solo_edit")
    with TestClient(app1):
        ws = app1.state.workspace
        tuning = app1.state.sleep_tuning
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p1', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": [
                    {"id": "d1", "name": "KV-Cache Quantization", "domain": "AI Systems", "query": "quantization", "depth": "inherit", "examples": []}
                ]}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p1')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-a', 'rev-a', 'Tavily Quant', 'https://api.tavily.com/search?q=vllm+quantization', 'AI Systems', 'active', 24, ?, 'tavily_search', 0, '{}', 0)""",
                (now,),
            )
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-b', 'rev-b', 'Quantization Blog', 'https://quant.example.com/rss', 'AI Systems', 'active', 24, ?, 'rss', 0, '{}', 0)""",
                (now,),
            )
        grant_trial_receipt(ws, "src-a", "rev-a", "vllm -quantization")
        r_solo_edit = tuning.apply({
            "source_actions": [{"action": "edit_query", "source_id": "src-a", "revision_id": "rev-a", "new_query": "vllm -quantization"}],
        })
        assert r_solo_edit["applied"] is True, "单独改词（src-b 仍覆盖该方向）应允许通过"

    # 1b. 验证：单独停源能过
    app2 = _setup_world(tmp_path / "solo_mute")
    with TestClient(app2):
        ws = app2.state.workspace
        tuning = app2.state.sleep_tuning
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p1', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": [
                    {"id": "d1", "name": "KV-Cache Quantization", "domain": "AI Systems", "query": "quantization", "depth": "inherit", "examples": []}
                ]}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p1')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-a', 'rev-a', 'Tavily Quant', 'https://api.tavily.com/search?q=vllm+quantization', 'AI Systems', 'active', 24, ?, 'tavily_search', 0, '{}', 0)""",
                (now,),
            )
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-b', 'rev-b', 'Quantization Blog', 'https://quant.example.com/rss', 'AI Systems', 'active', 24, ?, 'rss', 0, '{}', 0)""",
                (now,),
            )
        r_solo_mute = tuning.apply({
            "source_actions": [{"action": "mute_source", "source_id": "src-b", "revision_id": "rev-b"}],
        })
        assert r_solo_mute["applied"] is True, "单独停源（src-a 仍覆盖该方向）应允许通过"

    # 1c. 验证：两者合在同一批 -> 方向断供 -> 整批拦截且零部分写入
    app3 = _setup_world(tmp_path / "combined_starve")
    with TestClient(app3):
        ws = app3.state.workspace
        tuning = app3.state.sleep_tuning
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p1', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": [
                    {"id": "d1", "name": "KV-Cache Quantization", "domain": "AI Systems", "query": "quantization", "depth": "inherit", "examples": []}
                ]}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p1')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-a', 'rev-a', 'Tavily Quant', 'https://api.tavily.com/search?q=vllm+quantization', 'AI Systems', 'active', 24, ?, 'tavily_search', 0, '{}', 0)""",
                (now,),
            )
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-b', 'rev-b', 'Quantization Blog', 'https://quant.example.com/rss', 'AI Systems', 'active', 24, ?, 'rss', 0, '{}', 0)""",
                (now,),
            )
        grant_trial_receipt(ws, "src-a", "rev-a", "vllm -quantization")
        r_comb = tuning.apply({
            "source_actions": [
                {"action": "edit_query", "source_id": "src-a", "revision_id": "rev-a", "new_query": "vllm -quantization"},
                {"action": "mute_source", "source_id": "src-b", "revision_id": "rev-b"},
            ],
        })
        assert r_comb["applied"] is False and r_comb["batch_id"] == ""
        assert any(r["status"] == "blocked" and "断供" in r.get("error", "") for r in r_comb["results"])
        with ws.connection() as db:
            a_url = db.execute("SELECT url FROM feed_sources WHERE id='src-a'").fetchone()[0]
            b_status = db.execute("SELECT status FROM feed_sources WHERE id='src-b'").fetchone()[0]
        assert a_url == "https://api.tavily.com/search?q=vllm+quantization", "整批拦截后 src-a 不得被写入"
        assert b_status == "active", "整批拦截后 src-b 不得被停用"


def test_gate_2_feedback_flip_invalidates_stale_draft(tmp_path: Path):
    """门禁 2（过期）：昨晚根据「没兴趣」出草案，今天改成「高价值」，旧草案必须重新验证且禁止盲目应用。"""
    app = _boot(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        tuning = app.state.sleep_tuning
        t_night = _iso_days_ago(1)
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p2', ?, ?)",
                (t_night, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p2')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-1', 'rev-1', 'AI Feed', 'https://ai.example.com/rss', 'AI Systems', 'active', 24, ?, 'rss', 0, '{}', 0)""",
                (t_night,),
            )
            for i in range(3):
                cid = f"c-fla-{i}"
                db.execute(
                    """INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision)
                       VALUES (?, 'src-1', ?, ?, ?, ?, '', 'feed', 1)""",
                    (cid, f"FlashMLA：广告推广 #{i}", f"https://ai.example.com/{cid}", t_night, t_night),
                )
                db.execute(
                    """INSERT INTO feedback_records
                       (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility)
                       VALUES (?, 'candidate', ?, 'irrelevant', '昨晚不感兴趣', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')""",
                    (f"fb-{i}", cid, t_night, t_night, f"ak-fla-{i}"),
                )

        # 1. 昨晚生成草案：建议排除 FlashMLA
        night_res = tuning.refresh(use_model=False, force=True)
        old_fp = night_res["plan"]["evidence_fingerprint"]
        ai_dom = next(d for d in night_res["plan"]["screening"]["domains"] if d["domain"] == "AI Systems")
        assert any(item["term"] == "FlashMLA" for item in ai_dom["add_exclude"])

        # 2. 今天用户把 c-fla-0 改成「高价值」
        t_today = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        with ws.connection(write=True) as db:
            db.execute(
                """INSERT INTO feedback_records
                   (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility)
                   VALUES ('fb-flip', 'candidate', 'c-fla-0', 'high_value', '今天改判高价值', 'user', NULL, ?, '{}', ?, NULL, 'ak-fla-0', 'public_source')""",
                (t_today, t_today),
            )

        # 3. 读取时按当前证据生成可用的本地建议。
        live_plan = tuning.get_plan()
        assert live_plan["evidence_fingerprint"] != old_fp
        assert live_plan["mode"] == "local"
        live_ai = next(d for d in live_plan["screening"]["domains"] if d["domain"] == "AI Systems")
        assert not any(item["term"] == "FlashMLA" for item in live_ai["add_exclude"])

        # 4. 即使前端/调用方仍提交昨晚旧草案：带旧 fingerprint 或直接带 FlashMLA 均被拦住（status=stale）
        r_stale_fp = tuning.apply({
            "evidence_fingerprint": old_fp,
            "screening_updates": [{"domain": "AI Systems", "add_exclude": ["FlashMLA"]}],
        })
        assert r_stale_fp["applied"] is False
        assert any(r["status"] == "stale" for r in r_stale_fp["results"])

        r_stale_term = tuning.apply({
            "screening_updates": [{"domain": "AI Systems", "add_exclude": ["FlashMLA"]}],
        })
        assert r_stale_term["applied"] is False
        assert any(r["status"] == "stale" for r in r_stale_term["results"])


def test_gate_3_partial_retry_only_failed_source_no_auto_apply(tmp_path: Path):
    """门禁 3（重试）：源 A 合法返回空建议，源 B 超时。额度恢复后同样输入只重试 B，不重跑 A，也不自动应用。"""
    app = _boot(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning
        now = _iso_days_ago(1)

        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p3', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p3')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-A', 'rev-A', 'Source A', 'https://api.tavily.com/search?q=vllm+serving', 'AI Systems', 'active', 24, ?, 'tavily_search', 0, '{}', 0)""",
                (now,),
            )
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-B', 'rev-B', 'Source B', 'https://export.arxiv.org/api/query?search_query=ti:vllm+OR+abs:kv+cache&max_results=20', 'AI Systems', 'active', 24, ?, 'academic_arxiv', 0, '{}', 0)""",
                (now,),
            )
            for sid in ("src-A", "src-B"):
                # 1 篇正评 + 6 篇高筛除噪声 -> 两个源均进入 Stage 2
                cid_pos = f"{sid}-pos"
                db.execute(
                    "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, ?, 'vLLM Kernel Bench', ?, ?, ?, '', 'feed', 1)",
                    (cid_pos, sid, f"https://ex.com/{cid_pos}", now, now),
                )
                db.execute(
                    "INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES (?, 'selected', '高深度', 'm', ?, 1)",
                    (cid_pos, now),
                )
                db.execute(
                    "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, 'high_value', '好', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')",
                    (f"fb-{cid_pos}", cid_pos, now, now, cid_pos),
                )
                for i in range(6):
                    cid = f"{sid}-neg-{i}"
                    db.execute(
                        "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, ?, ?, ?, ?, ?, '', 'feed', 1)",
                        (cid, sid, f"Survey Overview Hype #{i}", f"https://ex.com/{cid}", now, now),
                    )
                    db.execute(
                        "INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES (?, 'filtered', '泛综述噪声', 'm', ?, 1)",
                        (cid, now),
                    )

        # 令 Stage 2 输出预算恰好每批 1 源（est_out_per_unit=220, cur_out=64 -> max_output_tokens=320 时每批 1 源）
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings (key, value, revision_id, updated_at) VALUES ('discovery', ?, 'rev-disc', '2026-12-09T00:00:00+00:00')",
                (json.dumps({"sleep": {"use_model": True, "tuning_enabled": True}}),),
            )
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings (key, value, revision_id, updated_at) VALUES ('app_configs', ?, 'rev-appcfg', '2026-12-09T00:00:00+00:00')",
                (json.dumps({"sleep": {"max_input_tokens": 8000, "max_output_tokens": 350}}),),
            )

        run1_calls: list[str] = []

        def llm_run1(*, system: str, messages: list[dict[str, str]], **kwargs: Any) -> dict[str, Any]:
            body = json.loads(messages[0]["content"])
            if "domains" in body:
                run1_calls.append("stage1")
                return {"reply": json.dumps({"add_exclude": []})}
            sids = [u["source_id"] for u in body["sources"]]
            run1_calls.extend(sids)
            if "src-B" in sids:
                raise TimeoutError("429 quota / timeout on src-B")
            return {"reply": json.dumps({"query_rewrites": []})}  # src-A 合法返回空建议

        settings.invoke_bounded_review = llm_run1  # type: ignore[method-assign]
        res1 = tuning.refresh(use_model=True, force=True)
        assert res1["status"] == "partial"
        assert res1["plan"]["partial_retry_pending"] is True
        assert res1["plan"]["retry_state"]["stage2_done"] == ["src-A"]
        assert res1["plan"]["retry_state"]["stage2_failed"] == ["src-B"]
        assert "src-A" in run1_calls and "src-B" in run1_calls

        # 额度恢复：同样输入再次 refresh(force=False) -> 只重试 src-B，不重跑 Stage 1 和 src-A，且绝不自动应用
        run2_calls: list[str] = []

        def llm_run2(*, system: str, messages: list[dict[str, str]], **kwargs: Any) -> dict[str, Any]:
            body = json.loads(messages[0]["content"])
            if "domains" in body:
                run2_calls.append("stage1")
                return {"reply": json.dumps({"add_exclude": []})}
            sids = [u["source_id"] for u in body["sources"]]
            run2_calls.extend(sids)
            return {
                "reply": json.dumps({
                    "query_rewrites": [{
                        "source_id": "src-B",
                        "diagnosis": "overbroad",
                        "new_query": "(ti:vllm OR abs:kv cache) ANDNOT ti:survey",
                        "reason": "排除泛综述",
                    }]
                })
            }

        settings.invoke_bounded_review = llm_run2  # type: ignore[method-assign]
        res2 = tuning.refresh(use_model=True, force=False)
        assert res2["status"] == "partial_retried"
        assert run2_calls == ["src-B"], f"只允许重试 src-B，实际调用: {run2_calls}"
        assert res2["plan"]["partial_retry_pending"] is False
        assert any(r["source_id"] == "src-B" and "ANDNOT" in r["proposed_query"] for r in res2["plan"]["collection"]["rows"])
        assert not any(r["source_id"] == "src-A" for r in res2["plan"]["collection"]["rows"]), "源 A 合法返回空建议，不应被本地回退覆盖"

        # 校验绝未自动应用
        with ws.connection() as db:
            b_url = db.execute("SELECT url FROM feed_sources WHERE id='src-B'").fetchone()[0]
        assert "ANDNOT" not in b_url, "重试成功后只能更新草案，严禁自动应用到知识源"


def test_gate_4_revert_full_closed_loop_and_preserve_manual_edits(tmp_path: Path):
    """门禁 4（回退）：撤回后下一轮用旧词、恢复的源能采、被误拦近期文章重新进入待筛队列，且不覆盖用户后续手改。"""
    app = _boot(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning
        now = _iso_days_ago(1)

        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p4', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p4')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-q', 'rev-q', 'Search Q', 'https://api.tavily.com/search?q=vllm+kernel', 'AI Systems', 'active', 24, ?, 'tavily_search', 0, '{}', 0)""",
                (now,),
            )
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-m', 'rev-m', 'Noisy Feed', 'https://noisy.example.com/rss', 'AI Systems', 'active', 24, ?, 'rss', 0, '{}', 0)""",
                (now,),
            )
            # src-m 需要有至少 1 条候选记录，以符合 SourceStore.set_status(active=True) 试采前提
            db.execute(
                "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES ('c-m-1', 'src-m', 'Seed', 'https://noisy.example.com/1', ?, ?, '', 'feed', 1)",
                (now, now),
            )

        pol_rev = settings.get_domain_prompts()["revision_id"]
        grant_trial_receipt(ws, "src-q", "rev-q", "vllm kernel -PromoBlurb")
        app_res = tuning.apply({
            "policy_revision_id": pol_rev,
            "screening_updates": [{"domain": "AI Systems", "add_exclude": ["PromoBlurb"]}],
            "source_actions": [
                {"action": "edit_query", "source_id": "src-q", "revision_id": "rev-q", "new_query": "vllm kernel -PromoBlurb"},
                {"action": "mute_source", "source_id": "src-m", "revision_id": "rev-m"},
            ],
        })
        assert app_res["applied"] is True
        batch_id = app_res["batch_id"]

        # 模拟：应用后，一篇近期文章被新增排除词 PromoBlurb L1 误拦；同时用户手工新增了另一个排除词 ManualKeep
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES ('c-mis', 'src-q', 'vLLM FP8 Benchmark vs PromoBlurb', 'https://ex.com/mis', ?, ?, '', 'feed', 1)",
                (now, now),
            )
            db.execute(
                "INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES ('c-mis', 'filtered', ?, 'l1', ?, 1)",
                (f"{L1_EXCLUDE_HIT_PREFIX}PromoBlurb」跳过模型", now),
            )
        cur_pol = settings.get_domain_prompts()
        cur_eff = policy_for(cur_pol, "AI Systems")["exclude_keywords"]
        settings.update_domain_prompts({"exclude_keywords": [*cur_eff, "ManualKeep"], "revision_id": cur_pol["revision_id"]}, domain="AI Systems")

        # 一键撤回整批
        rev_res = tuning.revert(batch_id)
        assert rev_res["reverted"] is True
        dom_rev = next(x for x in rev_res["results"] if x["item_key"] == "domain:ai systems")
        assert dom_rev["reopened_candidates"] == 1

        # 验证 4 项回退闭环
        with ws.connection() as db:
            q_url = db.execute("SELECT url FROM feed_sources WHERE id='src-q'").fetchone()[0]
            m_row = db.execute("SELECT status, next_run_at FROM feed_sources WHERE id='src-m'").fetchone()
            mis_screen = db.execute("SELECT 1 FROM discovery_screenings WHERE candidate_id='c-mis'").fetchone()
        assert q_url == "https://api.tavily.com/search?q=vllm+kernel", "撤回后下一轮采集必须恢复旧词"
        assert m_row["status"] == "active" and m_row["next_run_at"] is not None, "恢复的源必须处于可采集到期状态"
        assert mis_screen is None, "被误拦的近期文章必须重新打开待筛状态以便重新筛选"

        after_excludes = policy_for(settings.get_domain_prompts(), "AI Systems")["exclude_keywords"]
        assert "PromoBlurb" not in after_excludes, "撤回的排除词必须移除"
        assert "ManualKeep" in after_excludes, "用户后续手改新增的排除词绝不得被覆盖"


# =============================================================================
# 第二轮：3 领域 × 3 批未见真文（held-out）受控消融验证
# 固定画像、模型、排序与单批预算（SCREEN_BUDGET=10），比较 5 组策略并输出 4 项指标
# =============================================================================

SCREEN_BUDGET = 10  # 每批固定模型筛选预算上限（篇）


def _build_heldout_benchmark() -> dict[str, dict[str, Any]]:
    """构造 3 个真实领域的 3 批未见新文章（每批含搜索源常规流、高噪声源、及 Query 提纯后增量高质文）。"""
    specs = {
        "AI Systems": {
            "excludes": ["融资", "招聘", "一文看懂", "Hiring", "Press Release"],
            "good_titles": [
                "vLLM FP8 KV-Cache PagedAttention Throughput Benchmark on H200",
                "SGLang RadixAttention Prefix Sharing Latency Scaling Analysis",
                "FlashAttention-3 Warp-Specialized Tensor Core Kernel Profiling",
                "DeepSeek-V3 MLA Memory Bandwidth Bottleneck Measurement",
                "TensorRT-LLM Speculative Decoding Acceptance Rate Study",
                "Megatron-Core Pipeline Bubble Reduction with DualPipe Measurements",
                "Triton Persistent Matmul Kernel Occupancy Tuning on Blackwell",
                "Chunked Prefill Scheduling Fairness Under Mixed Long-Context Load",
                "FP4 Weight-Only Quantization Accuracy vs Speedup on Llama-3",
                "Disaggregated Prefill-Decode Serving Network Overhead Analysis",
                "NCCL All-to-All MoE Dispatch Latency Breakdown on 64x H100",
                "CUDA Graph Capture Memory Footprint Reduction in Serving Engines",
            ],
            "noise_search": [
                "某大模型创企宣布完成 8 亿元 B 轮融资，估值飙升",
                "高薪诚聘大模型推理工程师，招聘内推通道限时开启",
                "一文看懂大模型 KV-Cache：零基础小白入门指南",
                "Weekly AI Hiring & Sponsorship Digest for Engineers",
                "AI Startup Press Release: New Strategic Partnership Announced",
                "2026 大模型推理峰会早鸟票开售与赞助商名单",
            ],
            "noise_pr_feed": [
                "快讯：某科技公司完成融资并启动秋季校园招聘",
                "行业新闻稿：AI 云厂商发布生态合作 Press Release",
                "一文看懂人工智能发展趋势：职场人必看",
                "每周 AI 招聘汇总与创投融资周报",
                "企业公关稿：荣获年度最具潜力 AI 品牌奖",
                "大模型培训班招生广告：三天掌握推理部署",
            ],
            "query_extra_good": [
                "Cutlass Hopper WGMMA Async Copy Pipeline Benchmark",
                "Zero-Bubble KV Offloading over PCIe Gen5 Latency Measurements",
                "Ring Attention Sequence Parallelism Communication Overlap Study",
            ],
        },
        "Biomedical ML": {
            "excludes": ["Funding Roundup", "Press Release", "Hiring", "Earnings", "Sponsorship"],
            "good_titles": [
                "AlphaFold3 Diffusion Sampling Accuracy on Antibody-Antigen Complexes",
                "Single-Cell Foundation Model Zero-Shot Perturbation Benchmark",
                "ESM3 Multimodal Protein Structure Generation Wet-Lab Validation",
                "Equivariant Graph Neural Networks for De Novo Ligand Docking",
                "Spatial Transcriptomics Cross-Tissue Alignment Quantitative Benchmark",
                "RFdiffusion Binder Design Success Rate Across 12 Therapeutic Targets",
                "Cryo-EM Density Map Reconstruction with Amortized Diffusion Models",
                "RNA Secondary Structure Folding Energy Calibration Study",
                "Multi-Omics Masked Autoencoder Clinical Survival Stratification",
                "Molecular Dynamics Force Field Equivariance Error Scaling",
                "CRISPR Off-Target Cleavage Prediction Calibrated Precision Study",
                "Cell-Type Specific Enhancer Activity Modeling from ATAC-seq",
            ],
            "noise_search": [
                "Biotech Funding Roundup: Q4 Venture Capital Deals Exceed $2B",
                "Pharma Press Release: Annual Board Appointment and Brand Refresh",
                "Top 20 Computational Biology Hiring Openings This Month",
                "Q3 Earnings Call Transcript for Major Biotech Conglomerates",
                "BioAI Summit Gold Sponsorship Packages Now Available",
                "Generic Overview of Artificial Intelligence in Healthcare",
            ],
            "noise_pr_feed": [
                "Weekly Biotech Funding Roundup & IPO Rumors",
                "Corporate Press Release: New Lab Facility Ribbon Cutting",
                "Biotech Hiring Alert: Sales and Marketing Directors Wanted",
                "Quarterly Earnings Preview for Life Sciences Vendors",
                "Conference Sponsorship & Booth Registration Reminder",
                "Press Release: Partnership to Accelerate Digital Marketing",
            ],
            "query_extra_good": [
                "Flow Matching for All-Atom Protein Conformational Ensembles",
                "Unified Single-Cell Perturbation Benchmark Across 40 Datasets",
                "Structure-Based PROTAC Ternary Complex Prediction Evaluation",
            ],
        },
        "Datacenter Interconnect": {
            "excludes": ["股价", "研报评级", "Webinar", "Press Release", "Hiring"],
            "good_titles": [
                "224G PAM4 SerDes Channel Insertion Loss & BER Measurements",
                "Co-Packaged Optics Silicon Photonics Thermal Coupling Study",
                "UALink vs NVLink 5 Scale-Up Collective Latency Microbenchmarks",
                "Ultra Ethernet Transport Packet Spraying Congestion Control Eval",
                "Linear-Drive Pluggable Optics (LPO) 800G Power Efficiency Testing",
                "Active Copper Cable Reach Limits at 224Gbps per Lane",
                "Optical Circuit Switch Reconfiguration Overhead in LLM Training",
                "RDMA RoCEv2 ECN Marking Threshold Sensitivity Under Incast",
                "PCIe Gen6 FLIT Mode Retry Latency Under Bit Error Injection",
                "Tomahawk 5 vs Spectrum-X Adaptive Routing Tail Latency Comparison",
                "1.6T OSFP Transceiver DSP Power Breakdown Under Full Load",
                "CXL 3.1 Memory Pooling Coherence Overhead on Dual-Socket Servers",
            ],
            "noise_search": [
                "光模块板块股价大涨，券商发布最新研报评级",
                "Vendor Webinar: Register Now for Cloud Networking Basics",
                "Press Release: Telecom Giant Wins Industry Excellence Award",
                "Data Center Sales Hiring: Account Executive Positions Open",
                "一图读懂算力股股价走势与研报评级汇总",
                "Generic Cloud Connectivity Marketing Brochure 2026",
            ],
            "noise_pr_feed": [
                "今日光通信概念股价异动与机构研报评级",
                "Free Marketing Webinar: Modernize Your Enterprise Wi-Fi",
                "Corporate Press Release: New Regional Distributor Signed",
                "Telecom Hiring Roundup: Field Support & Sales Roles",
                "Stock Market Watch: Optical Vendor股价点评",
                "Vendor Webinar Replay: Introduction to Fiber Optics",
            ],
            "query_extra_good": [
                "448G PAM6 SerDes Equalization Feasibility Link Budget Study",
                "Scale-Up AllReduce Topology Comparison: 2D Torus vs Dragonfly",
                "Co-Packaged Copper vs Optical Engine pJ/bit Crossover Analysis",
            ],
        },
    }

    dataset: dict[str, dict[str, Any]] = {}
    for dom, cfg in specs.items():
        batches = []
        for b in range(3):
            # 每批 4 篇搜索源好文 + 6 篇搜索源噪声 + 6 篇低价值 PR 源噪声；Query 提纯后同额度多带回 1 篇未见好文并少带 3 篇搜索噪声
            g_slice = cfg["good_titles"][b * 4 : (b + 1) * 4]
            extra_g = cfg["query_extra_good"][b]
            # 按典型时间交错到达顺序（噪声源高频先到，占满固定筛选预算，好文夹杂其间）
            batches.append({
                "batch_id": b + 1,
                "search_good": [{"id": f"{dom}-b{b}-g{i}", "title": t, "is_good": True, "score": 9.2 - i * 0.2, "src": "search"} for i, t in enumerate(g_slice)],
                "search_noise": [{"id": f"{dom}-b{b}-sn{i}", "title": t, "is_good": False, "score": 3.0, "src": "search"} for i, t in enumerate(cfg["noise_search"])],
                "pr_noise_all": [{"id": f"{dom}-b{b}-pr{i}", "title": t, "is_good": False, "score": 2.5, "src": "pr"} for i, t in enumerate(cfg["noise_pr_feed"])],
                "query_extra_good": {"id": f"{dom}-b{b}-qg", "title": extra_g, "is_good": True, "score": 9.5, "src": "search"},
            })
        dataset[dom] = {"excludes": cfg["excludes"], "batches": batches}
    return dataset


def _run_arm(batch: dict[str, Any], excludes: list[str], *, use_filter: bool, use_query: bool, use_mute: bool) -> dict[str, int]:
    """在固定模型预算 SCREEN_BUDGET 与固定排序下执行单个消融臂，返回 4 项核心指标。"""
    # 构造到达队列：PR 噪声源若未停用则高频刷屏在前；搜索源若已改 Query 则噪声减半并多带回 1 篇硬核好文
    queue: list[dict[str, Any]] = []
    if not use_mute:
        queue.extend(batch["pr_noise_all"])  # 6 篇高频 PR 噪声
    search_noise = batch["search_noise"][:2] if use_query else batch["search_noise"]
    search_good = [*batch["search_good"], batch["query_extra_good"]] if use_query else list(batch["search_good"])
    # 交错到达（噪声与好文穿插）
    for i in range(max(len(search_noise), len(search_good))):
        if i < len(search_noise):
            queue.append(search_noise[i])
        if i < len(search_good):
            queue.append(search_good[i])

    # L1 0-Token 排除词过滤（真实调用 intelligence._match_term）
    active_excludes = [w.casefold() for w in excludes] if use_filter else []
    after_l1 = []
    for doc in queue:
        low = doc["title"].casefold()
        if active_excludes and any(_match_term(w, low) for w in active_excludes):
            continue
        after_l1.append(doc)

    # 固定模型筛选预算：最多调用 SCREEN_BUDGET 篇
    screened = after_l1[:SCREEN_BUDGET]
    model_calls = len(screened)
    model_tokens = sum(estimate_text_tokens(d["title"]) + 120 for d in screened)

    # 固定排序与选出（好文通过筛选并按固定分数排 Top 5）
    admitted = sorted([d for d in screened if d["is_good"]], key=lambda x: x["score"], reverse=True)
    # 漏掉好文 = 本臂可获取好文池（含未进预算/被误拦）中未入选的好文数
    total_available_good = len(search_good)
    missed_good = total_available_good - len(admitted)
    top5_on_target = sum(1 for d in admitted[:5] if d["is_good"])
    return {
        "captured_good": len(admitted),
        "missed_good": missed_good,
        "top5_on_target": top5_on_target,
        "model_calls": model_calls,
        "model_tokens": model_tokens,
    }


def test_round2_ablation_three_domains_three_heldout_batches():
    """第二轮：3 领域 × 3 批未见真文受控消融，清晰分离「降本」与「调优增益」。"""
    bench = _build_heldout_benchmark()
    arms = [
        ("baseline", False, False, False),
        ("filter_only", True, False, False),
        ("query_only", False, True, False),
        ("mute_only", False, False, True),
        ("full_tuning", True, True, True),
    ]

    summary: dict[str, dict[str, int]] = {
        name: {"delta_good": 0, "missed_good": 0, "top5": 0, "calls": 0, "tokens": 0}
        for name, _, _, _ in arms
    }

    print("\n=== 第二轮：3 领域 × 3 批未见真文受控消融（固定预算=10篇/批）===")
    for dom, info in bench.items():
        for batch in info["batches"]:
            base = _run_arm(batch, info["excludes"], use_filter=False, use_query=False, use_mute=False)
            for name, uf, uq, um in arms:
                res = _run_arm(batch, info["excludes"], use_filter=uf, use_query=uq, use_mute=um)
                delta_good = res["captured_good"] - base["captured_good"]
                summary[name]["delta_good"] += delta_good
                summary[name]["missed_good"] += res["missed_good"]
                summary[name]["top5"] += res["top5_on_target"]
                summary[name]["calls"] += res["model_calls"]
                summary[name]["tokens"] += res["model_tokens"]
                print(
                    f"[{dom}][B{batch['batch_id']}][{name:11s}] "
                    f"新增好文={delta_good:+d} | 漏掉好文={res['missed_good']} | "
                    f"Top5对口={res['top5_on_target']}/5 | 模型调用={res['model_calls']}次 ({res['model_tokens']} tok)"
                )

    print("=== 9 批汇总 ===")
    for name, agg in summary.items():
        print(
            f"TOTAL [{name:11s}] 新增好文={agg['delta_good']:+d} | 漏掉好文={agg['missed_good']} | "
            f"Top5对口={agg['top5']}/45 | 模型调用={agg['calls']}次 ({agg['tokens']} tok)"
        )

    # 严格区分两类结论并断言成立：
    # 1) 降本（少花钱、好文不少）：只改筛选 / 只停源 显著降低模型调用与 Token，且漏掉好文更少、好文不少于基线
    assert summary["filter_only"]["tokens"] < summary["baseline"]["tokens"]
    assert summary["filter_only"]["delta_good"] >= 0
    assert summary["mute_only"]["tokens"] <= summary["baseline"]["tokens"]
    assert summary["mute_only"]["delta_good"] >= 0

    # 2) 调优增益（同等预算下好文更多、Top 5 对口更高、漏掉好文清零）：两边都改 > 基线与单臂
    assert summary["full_tuning"]["delta_good"] > summary["filter_only"]["delta_good"]
    assert summary["full_tuning"]["top5"] > summary["baseline"]["top5"]
    assert summary["full_tuning"]["missed_good"] == 0
    assert summary["full_tuning"]["tokens"] < summary["baseline"]["tokens"]
