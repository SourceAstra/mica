"""针对 5 项代码审查缺陷与 2 项清理重构的专项回归测试。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from sqlite3 import IntegrityError
from typing import Any

import pytest
from starlette.testclient import TestClient

from mica.main import create_app
from mica.knowledge.sleep_tuning import DRAFT_SETTINGS_KEY, SleepTuningService


def _iso_days_ago(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).replace(microsecond=0).isoformat()


def _boot(tmp_path: Path):
    import os
    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    return create_app()


def _enable_sleep_model(ws: Any, *, use_model: bool = True, max_in: int = 8000, max_out: int = 1024) -> None:
    now = _iso_days_ago(0)
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT OR REPLACE INTO workspace_settings (key, value, revision_id, updated_at) VALUES ('discovery', ?, 'rev-disc-rf', ?)",
            (json.dumps({"version": 1, "sleep": {"enabled": True, "time": "00:30", "use_model": use_model, "tuning_enabled": True}}), now),
        )
        db.execute(
            "UPDATE workspace_settings SET value=json_set(value, '$.app_configs.sleep', json(?)), updated_at=? WHERE key='model_pool'",
            (json.dumps({"max_input_tokens": max_in, "max_output_tokens": max_out}), now),
        )


def _seed_basic_domain(ws: Any, *, domain: str = "AI Systems", source_id: str = "src-rf-1", url: str = "https://export.arxiv.org/api/query?search_query=ti:vllm&max_results=10", adapter: str = "academic_arxiv", cfg: dict[str, Any] | None = None, directions: list[dict[str, Any]] | None = None) -> None:
    now = _iso_days_ago(1)
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('prof-rf', ?, ?)",
            (now, json.dumps({"profile": {"domains": [domain], "discovery_directions": directions or []}}, ensure_ascii=False)),
        )
        db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'prof-rf')")
        db.execute(
            """INSERT OR REPLACE INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
               VALUES (?, 'rev-rf-1', 'ArXiv vLLM', ?, ?, 'active', 24, ?, ?, 0, ?, 0)""",
            (source_id, url, domain, now, adapter, json.dumps(cfg or {}, ensure_ascii=False)),
        )
        db.execute(
            "INSERT OR REPLACE INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES ('c-pos', ?, 'vLLM FP8 KV-Cache Real Kernel', 'https://ex.com/pos', ?, ?, '实测数据', 'feed', 1)",
            (source_id, now, now),
        )
        db.execute(
            "INSERT OR REPLACE INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES ('c-pos', 'selected', '硬核', 'm', ?, 1)",
            (now,),
        )
        db.execute(
            "INSERT OR REPLACE INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES ('fb-pos', 'candidate', 'c-pos', 'high_value', 'SECRET_LOCAL_NOTE_POS', 'user', NULL, ?, '{}', ?, NULL, 'c-pos', 'public_source')",
            (now, now),
        )
        for i in range(6):
            cid = f"c-neg-{i}"
            db.execute(
                "INSERT OR REPLACE INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, ?, ?, ?, ?, ?, '商业广告', 'feed', 1)",
                (cid, source_id, f"PromoBlast Marketing Noise #{i}", f"https://ex.com/neg/{i}", now, now),
            )
            db.execute(
                "INSERT OR REPLACE INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES (?, 'filtered', '噪声', 'm', ?, 1)",
                (cid, now),
            )
            db.execute(
                "INSERT OR REPLACE INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, 'irrelevant', 'SECRET_LOCAL_NOTE_NEG', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')",
                (f"fb-neg-{i}", cid, now, now, cid),
            )


def test_review_1_reply_validated_app_configs_and_all_failed_not_labeled_model(tmp_path: Path):
    """缺陷 1：消费真实 reply/validated 字段，读取 app_configs.sleep，且全部批次失败时不得标为 model。"""
    app = _boot(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning
        _seed_basic_domain(ws)
        _enable_sleep_model(ws, use_model=True, max_in=4321, max_out=512)

        seen_limits: list[tuple[int, int]] = []

        def real_contract_llm(*, system: str, messages: list[dict[str, str]], max_input_tokens: int = 0, max_output_tokens: int = 0, validate_reply=None, **kwargs: Any) -> dict[str, Any]:
            seen_limits.append((max_input_tokens, max_output_tokens))
            if "query_rewrites" not in system:
                reply = json.dumps({
                    "add_exclude": [{"domain": "AI Systems", "term": "PromoBlast", "reason": "高频噪声", "evidence_ids": ["fb-neg-0", "fb-neg-1"]}],
                }, ensure_ascii=False)
            else:
                reply = json.dumps({
                    "query_rewrites": [{"source_id": "src-rf-1", "diagnosis": "overbroad", "new_query": "ti:vllm ANDNOT ti:promo", "reason": "收窄"}],
                }, ensure_ascii=False)
            return {
                "model_uid": "m-test",
                "input_tokens": 120,
                "output_tokens": 60,
                "reply": reply,
                "validated": validate_reply(reply) if validate_reply else None,
            }

        settings.invoke_bounded_review = real_contract_llm  # type: ignore[method-assign]
        res = tuning.refresh(use_model=True, force=True)
        assert res["status"] == "refreshed"
        assert res["plan"]["mode"] == "model"
        assert seen_limits and all(x == (4321, 512) for x in seen_limits)
        ai_dom = next(d for d in res["plan"]["screening"]["domains"] if d["domain"] == "AI Systems")
        pb = next(x for x in ai_dom["add_exclude"] if x["term"] == "PromoBlast")
        assert pb["blocked_est"] == 6, "blocked_est 应基于实际负样本重放，而非 len(evidence_ids)=2"
        assert "other_editable_sources" not in res["plan"]["collection"]

        # 全部批次失败时，不得将草案误标为 generation_mode == "model"
        def always_fail_llm(**kwargs: Any) -> dict[str, Any]:
            raise RuntimeError("upstream 503")

        settings.invoke_bounded_review = always_fail_llm  # type: ignore[method-assign]
        res_fail = tuning.refresh(use_model=True, force=True)
        assert res_fail["status"] == "partial"
        assert res_fail["plan"]["mode"] == "local"


def test_review_2_switch_no_reason_leak_and_before_send_budget_cap(tmp_path: Path):
    """缺陷 2：遵守 sleep.use_model 开关、出站不含本地 reason 备注、before_send 发送前预留防穿透预算。"""
    app = _boot(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning
        _seed_basic_domain(ws)

        # 1. 显式关闭 sleep.use_model=False：即使手动传 use_model=True，也绝不调用模型
        _enable_sleep_model(ws, use_model=False)
        calls = 0

        def forbidden_llm(**kwargs: Any) -> dict[str, Any]:
            nonlocal calls
            calls += 1
            return {"reply": "{}"}

        settings.invoke_bounded_review = forbidden_llm  # type: ignore[method-assign]
        res_off = tuning.refresh(use_model=True, force=True)
        assert calls == 0
        assert res_off["plan"]["mode"] == "local"

        # 2. 开启 sleep.use_model=True：检查出站报文绝不含本地 reason 备注，且 before_send 拦住备用模型超预算
        _enable_sleep_model(ws, use_model=True)
        tuning.nightly_max_requests = 2
        tuning.nightly_max_tokens = 900

        outbound_payloads: list[str] = []
        before_send_blocked = False

        def guarded_llm(*, messages: list[dict[str, str]], attempt_budget, **kwargs: Any) -> dict[str, Any]:
            nonlocal before_send_blocked
            with ws.connection(write=True) as db:
                attempt_budget.reserve(db, 500)
            outbound_payloads.append(messages[0]["content"])
            attempt_budget.settle(-150)
            # 备用模型的输入可容纳，输入与输出上限相加超额。
            try:
                with ws.connection(write=True) as db:
                    attempt_budget.reserve(db, 600)
            except Exception as exc:
                if "模型预算不足" in str(exc):
                    before_send_blocked = True
                raise
            return {"reply": '{"add_exclude": []}'}

        settings.invoke_bounded_review = guarded_llm  # type: ignore[method-assign]
        res_on = tuning.refresh(use_model=True, force=True)
        assert outbound_payloads, "开启开关后应发出模型请求"
        for payload in outbound_payloads:
            assert "SECRET_LOCAL_NOTE_POS" not in payload
            assert "SECRET_LOCAL_NOTE_NEG" not in payload
            assert '"reason"' not in payload
        assert before_send_blocked is True, "备用模型超预算前必须被 before_send 拦截"
        assert res_on["status"] == "budget_deferred"
        assert res_on["budget"]["requests_used"] == 1
        assert res_on["budget"]["tokens_used"] == 350


def test_review_3_profile_query_uses_profile_confirmation(tmp_path: Path):
    """调优只定位画像建议，正式检索词由画像确认。"""
    app = _boot(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        tuning = app.state.sleep_tuning
        orig_url = "https://api.tavily.com/search?q=llm+inference"
        _seed_basic_domain(
            ws,
            source_id="src-prof-miss",
            url=orig_url,
            adapter="tavily_search",
            cfg={"profile_query": True, "direction_id": "dir-b"},
            directions=[
                {"id": "dir-a", "name": "Dir A", "domain": "AI Systems", "depth": "inherit", "query": "llm inference", "public_search": True, "examples": []},
                {"id": "dir-b", "name": "Dir B", "domain": "AI Systems", "depth": "inherit", "query": "llm inference", "public_search": True, "examples": []},
            ],
        )
        with ws.connection() as db:
            source = tuning._collect_snapshot(db, window_days=7)["sources_by_id"]["src-prof-miss"]
        assert source["profile_direction_id"] == "dir-b"
        res = tuning.apply({
            "source_actions": [{
                "action": "edit_query",
                "source_id": "src-prof-miss",
                "revision_id": "rev-rf-1",
                "new_query": "llm inference -promo",
            }],
        })
        assert not res["applied"]
        assert res["results"][0]["status"] == "blocked"
        with ws.connection() as db:
            cur_url = db.execute("SELECT url FROM feed_sources WHERE id='src-prof-miss'").fetchone()["url"]
        assert cur_url == orig_url
        active = app.state.profiles.current()
        dirs = {d["id"]: d["query"] for d in active["profile"]["discovery_directions"]}
        assert dirs["dir-a"] == "llm inference"
        assert dirs["dir-b"] == "llm inference"


def test_review_4_reduce_frequency_rejected_never_mutes_source(tmp_path: Path):
    """缺陷 4：后端拒绝将 reduce_frequency 作为停源动作提交，独家好文源保持 active。"""
    app = _boot(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        tuning = app.state.sleep_tuning
        _seed_basic_domain(ws, source_id="src-excl")

        res = tuning.apply({
            "source_actions": [{
                "action": "reduce_frequency",
                "source_id": "src-excl",
                "revision_id": "rev-rf-1",
            }],
        })
        assert not res["applied"]
        assert any("降频" in (c.get("error", "") or c.get("reason", "")) for c in res["results"])
        with ws.connection() as db:
            st = db.execute("SELECT status FROM feed_sources WHERE id='src-excl'").fetchone()["status"]
        assert st == "active"


def test_review_5_restart_generation_continuity_and_atomic_apply(tmp_path: Path):
    """缺陷 5：重启后从 SQLite 继承 draft_generation 不被判旧丢弃；apply 写配置与批次记录同事务原子回滚。"""
    app = _boot(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        tuning = app.state.sleep_tuning
        _seed_basic_domain(ws)

        # 1. 写入已有代次 5，构造全新 SleepTuningService 模拟进程重启
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings (key, value, revision_id, updated_at) VALUES (?, ?, 'rev-d5', ?)",
                (DRAFT_SETTINGS_KEY, json.dumps({"draft_generation": 5, "window_days": 7}), _iso_days_ago(0)),
            )
        restarted = SleepTuningService(
            ws,
            settings=app.state.settings,
            sources=app.state.sources,
            profile_provider=app.state.profiles.current,
        )
        res = restarted.refresh(use_model=False, force=True)
        assert res["status"] == "refreshed"
        assert res["plan"]["draft_generation"] == 6

        # 2. 通过 SQLite BEFORE INSERT 触发器模拟 sleep_tuning_batches 写入失败，验证 mute_source 与 domain_exclude 均原子回滚
        with ws.connection(write=True) as db:
            db.execute("""INSERT INTO feed_sources (id,revision_id,title,url,domain,status,interval_hours)
                          VALUES ('other','rev-other','Other','https://other.example.org/feed','AI Systems','active',24)""")
            db.execute(
                """CREATE TRIGGER fail_batch_insert BEFORE INSERT ON sleep_tuning_batches
                   BEGIN SELECT RAISE(ABORT, 'injected_batch_failure'); END;"""
            )
        with pytest.raises(IntegrityError, match="injected_batch_failure"):
            tuning.apply({"screening_updates": [{"domain": "AI Systems", "add_exclude": ["PromoBlast"]}]})
        with pytest.raises(IntegrityError, match="injected_batch_failure"):
            tuning.apply({"force_override_warnings": True, "source_actions": [{"action": "mute_source", "source_id": "src-rf-1", "revision_id": "rev-rf-1"}]})
        with ws.connection(write=True) as db:
            db.execute("DROP TRIGGER IF EXISTS fail_batch_insert")
            st = db.execute("SELECT status FROM feed_sources WHERE id='src-rf-1'").fetchone()["status"]
            pol_row = db.execute("SELECT value FROM workspace_settings WHERE key='domain_prompts'").fetchone()
        assert st == "active", "批次表写入失败时 feed_sources.status 必须同事务回滚"
        if pol_row and pol_row["value"]:
            assert "PromoBlast" not in pol_row["value"], "批次表写入失败时 domain_prompts 必须同事务回滚"


def test_cleanup_cluster_feedback_sql_join_and_draft_reuse(tmp_path: Path):
    """无标题的聚类反馈可通过主成员继续用于调优，同一证据窗口复用草案。"""
    app = _boot(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        tuning = app.state.sleep_tuning
        _seed_basic_domain(ws)
        now = _iso_days_ago(1)

        with ws.connection(write=True) as db:
            db.execute(
                """INSERT INTO signal_clusters (id, cluster_key, day, domain, title, summary, signal_type, why_you, created_at, updated_at)
                   VALUES ('cl-1', 'ck-1', ?, 'AI Systems', 'PromoCluster', 'sum', 'noise', 'test', ?, ?)""",
                (now[:10], now, now),
            )
            db.execute(
                """INSERT INTO signal_cluster_members (cluster_id, candidate_id, is_primary)
                   VALUES ('cl-1', 'c-neg-0', 1)"""
            )
            db.execute(
                """INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility)
                   VALUES ('fb-cl-1', 'signal_cluster', 'cl-1', 'irrelevant', '聚类负评', 'user', NULL, ?, '{}', ?, NULL, 'cluster-work-1', 'public_source')""",
                (now, now),
            )

        with ws.connection() as db:
            feedback = tuning._collect_snapshot(db, window_days=7)["irr_by_domain"]["ai systems"]
        assert any(item["id"] == "fb-cl-1" and item["source_id"] == "src-rf-1" for item in feedback)
        r1 = tuning.refresh(use_model=False, force=True)
        assert r1["status"] == "refreshed"

        r2 = tuning.refresh(use_model=False, force=False)
        assert r2["status"] == "unchanged"
        assert r1["plan"]["evidence_fingerprint"] == r2["plan"]["evidence_fingerprint"]


def test_refresh_plan_carries_recent_batches(tmp_path: Path):
    """立即重算返回的 plan 会被前端整体替换，须与 get_plan 同口径带上 recent_batches，否则撤销按钮消失。"""
    app = _boot(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        tuning = app.state.sleep_tuning
        _seed_basic_domain(ws)
        assert tuning.apply({"screening_updates": [{"domain": "AI Systems", "add_exclude": ["PromoBlast"]}]})["applied"]
        batch_id = tuning.get_plan()["recent_batches"][0]["batch_id"]
        refreshed = tuning.refresh(use_model=False, force=True)
        assert refreshed["status"] == "refreshed"
        assert [batch["batch_id"] for batch in refreshed["plan"]["recent_batches"]] == [batch_id]
