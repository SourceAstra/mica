"""睡梦调优深度复用契约、边界条件与对抗场景测试。"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from mica.knowledge.query_codec import is_profile_query_source
from mica.knowledge.workspace import WorkspaceError
from mica.main import create_app
from tests.test_sleep_tuning import grant_trial_receipt


def _iso_days_ago(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="microseconds")


def _boot(tmp_path: Path):
    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    return create_app()


def test_source_store_update_url_lock_uniqueness_and_startup_cancel(tmp_path: Path):
    """验证复用的 SourceStore.update_url 具备乐观锁、URL 唯一性校验、重置错误计数与取消首次采集。"""
    app = _boot(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        sources = app.state.sources
        now = _iso_days_ago(1)
        with ws.connection(write=True) as db:
            db.execute(
                """INSERT INTO feed_sources
                   (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, last_error, failures)
                   VALUES ('s1', 'rev-1', 'Tavily 1', 'https://api.tavily.com/search?q=llm', 'AI', 'active', 24, ?, 'tavily_search', 0, '{}', 'timeout', 3)""",
                (now,),
            )
            db.execute(
                """INSERT INTO feed_sources
                   (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('s2', 'rev-2', 'Tavily 2', 'https://api.tavily.com/search?q=existing', 'AI', 'active', 24, ?, 'tavily_search', 0, '{}', 0)""",
                (now,),
            )
            db.execute(
                """INSERT INTO source_startups
                   (profile_revision, url, payload, source_id, status, attempts, next_attempt_at, error)
                   VALUES ('p-1', 'https://api.tavily.com/search?q=llm', '{}', 's1', 'queued', 0, ?, NULL)""",
                (now,),
            )

        # 1. 陈旧 revision_id 触发 409 乐观锁
        with pytest.raises(WorkspaceError) as exc_stale:
            sources.update_url("s1", revision_id="stale-rev", url="https://api.tavily.com/search?q=llm+-ads")
        assert getattr(exc_stale.value, "status", 0) == 409

        # 2. 与已有源 URL 重复触发 409 冲突
        with pytest.raises(WorkspaceError) as exc_dup:
            sources.update_url("s1", revision_id="rev-1", url="https://api.tavily.com/search?q=existing")
        assert getattr(exc_dup.value, "status", 0) == 409

        # 3. 正常更新：返回新 revision_id、清空 last_error/failures、取消 queued startup
        new_rev = sources.update_url("s1", revision_id="rev-1", url="https://api.tavily.com/search?q=llm+-ads")
        assert new_rev and new_rev != "rev-1"
        with ws.connection() as db:
            s1 = db.execute("SELECT url, revision_id, last_error, failures FROM feed_sources WHERE id='s1'").fetchone()
            st = db.execute("SELECT status FROM source_startups WHERE source_id='s1'").fetchone()
        assert s1["url"] == "https://api.tavily.com/search?q=llm+-ads"
        assert s1["revision_id"] == new_rev
        assert s1["last_error"] is None and s1["failures"] == 0
        assert st["status"] == "cancelled"


def test_reuse_usage_store_adoption_taste_protected_branches_and_json_repair(tmp_path: Path):
    """验证复用链路：UsageStore 采纳保护 0 误杀、taste 锁定专题保护词、parse_json_block 残缺 JSON 修复、画像派生源识别。"""
    assert is_profile_query_source({"id": "dir-openalex-123"})
    assert is_profile_query_source({"id": "focus-ai-1"})
    assert is_profile_query_source({"config": {"origin": "direction_derived"}})
    assert not is_profile_query_source({"id": "rss-custom-1", "config": {}})

    app = _boot(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning
        now = _iso_days_ago(1)

        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p-adv', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p-adv')")
            # 锁定专题：KernelFusion 必须进入 taste._protected_concepts() 保护集
            db.execute(
                """INSERT INTO domain_branches (id, domain, name, locked, created_at)
                   VALUES ('br-1', 'AI Systems', 'KernelFusion', 1, ?)""",
                (now,),
            )
            db.execute(
                """INSERT INTO feed_sources
                   (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-adv', 'rev-adv', 'Adv Search', 'https://api.tavily.com/search?q=llm+kernel', 'AI Systems', 'active', 24, ?, 'tavily_search', 0, '{}', 0)""",
                (now,),
            )
            # 1 条仅通过 usage_events(kept_to_vault) 采纳的正向文章（无显式 feedback_records），含词 "BenchmarkLab"
            db.execute(
                """INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision)
                   VALUES ('c-kept', 'src-adv', 'BenchmarkLab Deep Dive on FP8 GEMM', 'https://ex.com/kept', ?, ?, 'real measurements', 'feed', 1)""",
                (now, now),
            )
            db.execute(
                """INSERT INTO usage_events (id, target_type, target_id, release_id, action, weight, actor, context_ref, at, visibility, meta_json)
                   VALUES ('ue-1', 'candidate', 'c-kept', 'rel-1', 'kept_to_vault', 1.0, 'user', 'c-kept', ?, 'public_source', ?)""",
                (now, json.dumps({"article_key": "ak-kept", "candidate_id": "c-kept", "title": "BenchmarkLab Deep Dive on FP8 GEMM", "domain": "AI Systems", "source_id": "src-adv"})),
            )
            # 1 条已撤销的负评（revoked_at IS NOT NULL）不应生效
            db.execute(
                """INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision)
                   VALUES ('c-revoked', 'src-adv', 'RevokedNoiseTerm 广告', 'https://ex.com/rev', ?, ?, '', 'feed', 1)""",
                (now, now),
            )
            db.execute(
                """INSERT INTO feedback_records
                   (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility)
                   VALUES ('fb-rev', 'candidate', 'c-revoked', 'irrelevant', '撤销测试', 'user', NULL, ?, '{}', ?, ?, 'ak-rev', 'public_source')""",
                (now, now, now),
            )
            # 4 条公开负评（含合法噪声词 "PromoWire"、受保护专题词 "KernelFusion"、以及会被采纳文章误杀的 "BenchmarkLab"）
            for i in range(4):
                cid = f"c-neg-{i}"
                db.execute(
                    """INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision)
                       VALUES (?, 'src-adv', ?, ?, ?, ?, '', 'feed', 1)""",
                    (cid, f"PromoWire KernelFusion BenchmarkLab 营销推广 #{i}", f"https://ex.com/n{i}", now, now),
                )
                db.execute(
                    """INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision)
                       VALUES (?, 'filtered', '营销广告噪声', 'test-model', ?, 1)""",
                    (cid, now),
                )
                db.execute(
                    """INSERT INTO feedback_records
                       (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility)
                       VALUES (?, 'candidate', ?, 'irrelevant', '广告噪声', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')""",
                    (f"fb-n-{i}", cid, now, now, f"ak-n-{i}"),
                )

        # 模拟模型返回带前缀废话 + Markdown 代码块 + 尾部多余逗号的残缺 JSON（测试 parse_json_block 修复能力）
        def noisy_json_llm(*, system: str, messages: list[dict[str, str]], **kwargs: Any) -> dict[str, Any]:
            if "query_rewrites" not in system:
                return {
                    "reply": (
                        "好的，以下是提炼结果：\n```json\n"
                        '{"add_exclude": [\n'
                        '  {"domain": "AI Systems", "term": "PromoWire", "reason": "高频营销稿", "evidence_ids": ["fb-n-0", "fb-n-1"]},\n'
                        '  {"domain": "AI Systems", "term": "KernelFusion", "reason": "尝试误杀锁定专题", "evidence_ids": ["fb-n-0"]},\n'
                        '  {"domain": "AI Systems", "term": "BenchmarkLab", "reason": "尝试误杀已入库正向文章", "evidence_ids": ["fb-n-0"]},\n'
                        '],}\n```'
                    )
                }
            return {"reply": '```json\n{"query_rewrites": [],}\n```'}

        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings (key, value, revision_id, updated_at) VALUES ('discovery', ?, 'rev-disc', '2026-12-09T00:00:00+00:00')",
                (json.dumps({"sleep": {"use_model": True, "tuning_enabled": True}}),),
            )
        settings.invoke_bounded_review = noisy_json_llm  # type: ignore[method-assign]
        res = tuning.refresh(use_model=True, force=True)
        ai_dom = next(d for d in res["plan"]["screening"]["domains"] if d["domain"] == "AI Systems")
        terms = {item["term"] for item in ai_dom["add_exclude"]}
        assert "PromoWire" in terms, "残缺 JSON 应经 parse_json_block 修复并保留合法噪声词"
        assert "KernelFusion" not in terms, "taste._protected_concepts 中的锁定专题词必须被拦截"
        assert "BenchmarkLab" not in terms, "UsageStore kept_to_vault 采纳的正向文章必须触发 0 误杀门禁"


def test_partial_conflict_idempotent_double_revert_manual_edit_protection_and_readonly_get(tmp_path: Path):
    """对抗测试：部分冲突批次、双次撤销 404、中间手改后防覆盖冲突、GET 严格只读零副作用。"""
    app = _boot(tmp_path)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        ws = app.state.workspace
        sources = app.state.sources
        tuning = app.state.sleep_tuning
        now = _iso_days_ago(1)

        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p-ro', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p-ro')")
            db.execute(
                """INSERT INTO feed_sources
                   (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-q1', 'rev-q1', 'Q1', 'https://api.tavily.com/search?q=vllm', 'AI Systems', 'active', 24, ?, 'tavily_search', 0, '{}', 0)""",
                (now,),
            )
            db.execute(
                """INSERT INTO feed_sources
                   (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-q2', 'rev-q2', 'Q2', 'https://api.tavily.com/search?q=sglang', 'AI Systems', 'active', 24, ?, 'tavily_search', 0, '{}', 0)""",
                (now,),
            )
            db.execute(
                """INSERT INTO feed_sources
                   (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-lock', 'rev-lk', 'Locked', 'https://pytorch.org/feed.xml', 'AI Systems', 'active', 24, ?, 'rss', 1, '{}', 0)""",
                (now,),
            )

        # 1. GET /api/v1/sleep/tuning 严格只读：调用前后数据库核心表行数与修订号完全不变
        def _db_signature() -> tuple[int, int, int, str]:
            with ws.connection() as db:
                b = db.execute("SELECT COUNT(*) FROM sleep_tuning_batches").fetchone()[0]
                c = db.execute("SELECT COUNT(*) FROM sleep_query_cooldowns").fetchone()[0]
                s = db.execute("SELECT COUNT(*) FROM workspace_settings").fetchone()[0]
                r = db.execute("SELECT revision_id FROM feed_sources WHERE id='src-q1'").fetchone()[0]
                return (b, c, s, r)

        sig_before = _db_signature()
        r_get = client.get("/api/v1/sleep/tuning")
        assert r_get.status_code == 200
        assert _db_signature() == sig_before, "GET /api/v1/sleep/tuning 不得产生任何数据库写副作用"

        # 2. 混合批次：合法排除词 + 合法改 Query + 撞车 URL + 陈旧 revision + 试图屏蔽 locked 源
        pol_rev = r_get.json()["policy_revision_id"]
        grant_trial_receipt(ws, "src-q1", "rev-q1", "vllm -广告")
        grant_trial_receipt(ws, "src-q2", "rev-q2", "sglang -广告")  # 回执按源当前 revision；提交带错 revision 仍应在执行期报 conflict
        r_apply = client.post(
            "/api/v1/sleep/tuning/apply",
            json={
                "policy_revision_id": pol_rev,
                "screening_updates": [{"domain": "AI Systems", "add_exclude": ["广告软文"]}],
                "source_actions": [
                    {"action": "edit_query", "source_id": "src-q1", "revision_id": "rev-q1", "new_query": "vllm -广告"},
                    {"action": "edit_query", "source_id": "src-q2", "revision_id": "wrong-rev", "new_query": "sglang -广告"},
                    {"action": "mute_source", "source_id": "src-lock", "revision_id": "rev-lk"},
                ],
            },
        )
        assert r_apply.status_code == 200
        body = r_apply.json()
        assert body["applied"] is True and body["batch_id"]
        by_target = {x["target_id"]: x["status"] for x in body["results"]}
        assert by_target["AI Systems"] == "applied"
        assert by_target["src-q1"] == "applied"
        assert by_target["src-q2"] == "conflict"
        assert by_target["src-lock"] == "blocked"

        # 3. 模拟用户在调优后手工再次修改 src-q1，撤销时 src-q1 必须报 conflict 不覆盖用户手改，但排除词仍正常撤销
        with ws.connection() as db:
            cur_q1_rev = db.execute("SELECT revision_id FROM feed_sources WHERE id='src-q1'").fetchone()[0]
        sources.update_url("src-q1", revision_id=cur_q1_rev, url="https://api.tavily.com/search?q=vllm+manual+edit")

        r_rev1 = client.post(f"/api/v1/sleep/tuning/revert/{body['batch_id']}", json={})
        assert r_rev1.status_code == 200
        rev_map = {x["item_key"]: x["status"] for x in r_rev1.json()["results"]}
        assert rev_map["domain:ai systems"] == "reverted"
        assert rev_map["query:src-q1"] == "conflict"
        with ws.connection() as db:
            assert db.execute("SELECT url FROM feed_sources WHERE id='src-q1'").fetchone()[0].endswith("manual+edit")

        # 4. 仅撤销已回滚过的 domain item -> 404（幂等，防重复回滚）
        r_rev_dup = client.post(
            f"/api/v1/sleep/tuning/revert/{body['batch_id']}",
            json={"item_key": "domain:ai systems"},
        )
        assert r_rev_dup.status_code == 404

        # 5. 非法窗口参数 / 锁源校验
        r_bad_win = client.put("/api/v1/settings/discovery", json={"tuning_window_days": 30})
        assert r_bad_win.status_code in (400, 422)
