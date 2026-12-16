"""睡梦调优验收测试（用例 09–16）：升级兼容、无模型可用、重启可撤回、试采零污染、提交重验、坏项过滤、窄屏回执、关闭调优隔离。"""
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
from mica.knowledge.settings import SettingsStore
from mica.main import create_app
from tests.test_sleep_tuning import grant_trial_receipt


def _iso_days_ago(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")


def _boot(tmp_path: Path):
    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    return create_app()


def test_09_inplace_upgrade_preserves_legacy_workspace_and_behavior(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """用例 09｜老用户升级：保留原有画像/手改排除词/锁定源/暂停源；未确认调优前采集与筛选行为不变、不自动启停来源。"""
    now = _iso_days_ago(1)
    # 1. 模拟上一正式版工作区：建立画像、手改排除词、锁定源、暂停源、活跃检索源与历史记录，再删除新版调优表模拟老版本 schema
    app_old = _boot(tmp_path)
    with TestClient(app_old):
        ws = app_old.state.workspace
        settings = app_old.state.settings
        pol_rev = settings.get_domain_prompts()["revision_id"]
        settings.update_domain_prompts({"exclude_keywords": ["手工广告词"], "revision_id": pol_rev}, domain="AI Systems")
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p09', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p09')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-active', 'rev-a', 'Active Search', 'https://export.arxiv.org/api/query?search_query=all:vllm&max_results=10', 'AI Systems', 'active', 24, ?, 'academic_arxiv', 0, '{}', 0)""",
                (now,),
            )
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-locked', 'rev-l', 'Locked Official', 'https://pytorch.org/feed.xml', 'AI Systems', 'active', 24, ?, 'rss', 1, '{}', 0)""",
                (now,),
            )
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-paused', 'rev-p', 'Paused Legacy', 'https://paused.example.com/rss', 'AI Systems', 'paused', 24, ?, 'rss', 0, '{}', 0)""",
                (now,),
            )
            for i in range(6):
                cid = f"c-old-{i}"
                db.execute(
                    "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, 'src-active', ?, ?, ?, ?, '', 'feed', 1)",
                    (cid, f"NoisePromo Legacy Article {i}", f"https://ex.com/old/{i}", now, now),
                )
                db.execute(
                    "INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES (?, 'filtered', '噪声', 'm', ?, 1)",
                    (cid, now),
                )
                db.execute(
                    "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, 'irrelevant', '噪声', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')",
                    (f"fb-old-{i}", cid, now, now, cid),
                )
            # 模拟上一正式版尚无新版调优表与 tuning_enabled 字段
            for tbl in ("sleep_tuning_batches", "sleep_query_cooldowns", "sleep_tuning_idempotency", "sleep_tuning_budget", "source_collect_outcomes"):
                db.execute(f"DROP TABLE IF EXISTS {tbl}")
            row_disc = db.execute("SELECT value FROM workspace_settings WHERE key='discovery'").fetchone()
            if row_disc:
                cfg = json.loads(row_disc["value"] or "{}")
                if isinstance(cfg.get("sleep"), dict):
                    cfg["sleep"].pop("tuning_enabled", None)
                db.execute("UPDATE workspace_settings SET value=? WHERE key='discovery'", (json.dumps(cfg, ensure_ascii=False),))

    # 2. 原地升级：用新版 create_app() 打开同一工作区
    app_new = _boot(tmp_path)
    with TestClient(app_new):
        ws = app_new.state.workspace
        settings = app_new.state.settings
        tuning = app_new.state.sleep_tuning
        sources = app_new.state.sources

        # 生成草案但用户不确认
        ref = tuning.refresh(use_model=False, force=True)
        assert ref["status"] == "refreshed"

        # 断言原有配置与历史完整保留
        pol = settings.get_domain_prompts()
        ai_excl = policy_for(pol, "AI Systems").get("exclude_keywords", [])
        assert ai_excl == ["手工广告词"], f"未确认调优前手改排除词不得变化: {ai_excl}"

        with ws.connection() as db:
            rows = {r["id"]: dict(r) for r in db.execute("SELECT id, url, status, locked FROM feed_sources").fetchall()}
            hist_cnt = db.execute("SELECT COUNT(*) FROM feedback_records").fetchone()[0]
        assert rows["src-active"]["status"] == "active"
        assert rows["src-active"]["url"] == "https://export.arxiv.org/api/query?search_query=all:vllm&max_results=10"
        assert rows["src-locked"]["status"] == "active" and rows["src-locked"]["locked"] == 1
        assert rows["src-paused"]["status"] == "paused"
        assert hist_cnt == 6

        # 未确认调优前：采集仍用原 URL，筛选仍按原排除词
        seen_urls: list[str] = []
        monkeypatch.setattr(sources_mod, "fetch_source", lambda adapter, url, **kw: (seen_urls.append(url) or []))
        sources.collect("src-active")
        assert seen_urls == ["https://export.arxiv.org/api/query?search_query=all:vllm&max_results=10"]
        ai_cfg = policy_for(pol, "AI Systems")
        assert evaluate_l1_noise({"title": "这是一篇手工广告词推文", "excerpt": "", "domain": "AI Systems", "adapter": "rss", "url": "https://ex.com/a"}, ai_cfg)[0] is not None
        assert evaluate_l1_noise({"title": "NoisePromo Legacy Article 99", "excerpt": "", "domain": "AI Systems", "adapter": "rss", "url": "https://ex.com/b"}, ai_cfg)[0] is None


def test_10_fresh_install_without_models_works_with_local_or_insufficient_badge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """用例 10｜没配置模型也能用：不报错、0 模型请求；明确显示「证据不足」或「本地建议」，不假装模型已分析。"""
    app = _boot(tmp_path)
    model_calls = 0

    def _forbidden_invoke(self: Any, *args: Any, **kwargs: Any):
        nonlocal model_calls
        model_calls += 1
        raise AssertionError("未配置模型时严禁发起任何模型请求")

    monkeypatch.setattr(SettingsStore, "invoke_bounded_review", _forbidden_invoke)

    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        ws = app.state.workspace
        now = _iso_days_ago(1)
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p10', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p10')")

        # 1. 刚安装无证据：打开调优页 + 点刷新 -> 不报错、0 模型请求、明确标示「证据不足」
        r_get = client.get("/api/v1/sleep/tuning")
        assert r_get.status_code == 200
        p0 = r_get.json()
        assert p0["mode"] == "local"
        assert p0["model_configured"] is False
        assert p0["analysis_badge"] == "证据不足"

        r_ref = client.post("/api/v1/sleep/tuning/refresh", json={"use_model": True, "force": True})
        assert r_ref.status_code == 200
        p1 = r_ref.json()["plan"]
        assert p1["mode"] == "local"
        assert p1["analysis_badge"] == "证据不足"
        assert model_calls == 0

        # 2. 有本地负评证据后再次刷新：0 模型请求、明确标示「本地建议」且返回本地建议项
        with ws.connection(write=True) as db:
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-10', 'rev-10', 'Noisy RSS', 'https://noisy10.example.com/rss', 'AI Systems', 'active', 24, ?, 'rss', 0, '{}', 0)""",
                (now,),
            )
            for i in range(6):
                cid = f"c10-{i}"
                db.execute(
                    "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, 'src-10', ?, ?, ?, ?, '', 'feed', 1)",
                    (cid, f"PromoSpam Newsletter #{i}", f"https://ex.com/10/{i}", now, now),
                )
                db.execute(
                    "INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES (?, 'filtered', '噪声', 'm', ?, 1)",
                    (cid, now),
                )
                db.execute(
                    "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, 'irrelevant', '噪声', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')",
                    (f"fb10-{i}", cid, now, now, cid),
                )

        r_ref2 = client.post("/api/v1/sleep/tuning/refresh", json={"use_model": True, "force": True})
        assert r_ref2.status_code == 200
        p2 = r_ref2.json()["plan"]
        assert p2["mode"] == "local"
        assert p2["model_configured"] is False
        assert p2["analysis_badge"] == "本地建议"
        assert p2["pending_count"] > 0
        assert model_calls == 0


def test_11_restart_preserves_batch_history_and_revert_capability(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """用例 11｜重启不丢撤回能力：退出重启后仍可见该批实际应用明细；撤回后按旧配置采集和筛选；再次撤回不重复执行。"""
    now = _iso_days_ago(1)
    orig_url = "https://export.arxiv.org/api/query?search_query=all:vllm&max_results=10"

    # 进程 1：应用一批调优（加排除词 + 改 Query + 停源）
    app1 = _boot(tmp_path)
    with TestClient(app1, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as c1:
        ws = app1.state.workspace
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p11', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p11')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-q11', 'rev-q11', 'ArXiv vLLM', ?, 'AI Systems', 'active', 24, ?, 'academic_arxiv', 0, '{}', 0)""",
                (orig_url, now),
            )
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-m11', 'rev-m11', 'Noisy RSS', 'https://noisy11.example.com/rss', 'AI Systems', 'active', 24, ?, 'rss', 0, '{}', 0)""",
                (now,),
            )
            db.execute(
                "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES ('seed-m11', 'src-m11', 'Seed', 'https://noisy11.example.com/1', ?, ?, '', 'feed', 1)",
                (now, now),
            )
        pol_rev = app1.state.settings.get_domain_prompts()["revision_id"]
        grant_trial_receipt(app1.state.workspace, "src-q11", "rev-q11", "all:vllm ANDNOT ti:survey")
        r_app = c1.post("/api/v1/sleep/tuning/apply", json={
            "policy_revision_id": pol_rev,
            "screening_updates": [{"domain": "AI Systems", "add_exclude": ["噪音宣讲"]}],
            "source_actions": [
                {"action": "edit_query", "source_id": "src-q11", "revision_id": "rev-q11", "new_query": "all:vllm ANDNOT ti:survey"},
                {"action": "mute_source", "source_id": "src-m11", "revision_id": "rev-m11"},
            ],
        })
        assert r_app.status_code == 200
        batch_id = r_app.json()["batch_id"]
        assert r_app.json()["applied"] is True

    # 进程 2：完全退出并冷重启
    app2 = _boot(tmp_path)
    with TestClient(app2, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as c2:
        plan = c2.get("/api/v1/sleep/tuning").json()
        batches = plan["recent_batches"]
        assert len(batches) == 1 and batches[0]["batch_id"] == batch_id
        assert batches[0]["reverted"] is False
        kinds = {it["kind"] for it in batches[0]["items"]}
        assert kinds == {"domain_exclude", "edit_query", "mute_source"}, "重启后历史记录必须清晰展示该批实际应用明细"

        # 撤回该批次
        r_rev = c2.post(f"/api/v1/sleep/tuning/revert/{batch_id}", json={})
        assert r_rev.status_code == 200

        # 撤回后跑一轮采集与筛选：确认用旧词、恢复的源能采、排除词已撤销
        fetched_urls: list[str] = []
        monkeypatch.setattr(sources_mod, "fetch_source", lambda adapter, url, **kw: (fetched_urls.append(url) or []))
        app2.state.sources.collect("src-q11")
        app2.state.sources.collect("src-m11")
        assert orig_url in fetched_urls
        assert "https://noisy11.example.com/rss" in fetched_urls
        pol_after = app2.state.settings.get_domain_prompts()
        assert evaluate_l1_noise({"title": "噪音宣讲实测报告", "excerpt": "", "domain": "AI Systems", "adapter": "rss", "url": "https://ex.com/11"}, policy_for(pol_after, "AI Systems"))[0] is None

        # 再次撤回不得重复执行（返回 404）
        r_rev2 = c2.post(f"/api/v1/sleep/tuning/revert/{batch_id}", json={})
        assert r_rev2.status_code == 404


def test_12_trial_query_does_not_pollute_official_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """用例 12｜试采不污染正式数据：连续试采两次不应用，不进正式简报/不推游标/不写去重；正式采集仍用旧词并照常收录重叠文章。"""
    app = _boot(tmp_path)
    now = _iso_days_ago(1)
    orig_url = "https://export.arxiv.org/api/query?search_query=all:vllm&max_results=10"
    overlap_paper = {
        "title": "vLLM Overlap Paper for Trial Isolation",
        "url": "https://arxiv.org/abs/2605.12345",
        "published_at": now,
        "excerpt": "concrete benchmark",
    }

    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        ws = app.state.workspace
        sources = app.state.sources
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p12', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p12')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, last_run_at, next_run_at, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-12', 'rev-12', 'ArXiv vLLM', ?, 'AI Systems', 'active', 24, NULL, NULL, ?, 'academic_arxiv', 0, '{}', 0)""",
                (orig_url, now),
            )

        called_urls: list[str] = []

        def fake_fetch(adapter: Any, url: str, **kw: Any):
            called_urls.append(url)
            return [overlap_paper]

        monkeypatch.setattr(sources_mod, "fetch_source", fake_fetch)

        # 同一来源用新 Query 连续试采两次，均不应用
        for _ in range(2):
            r_tr = client.post("/api/v1/sleep/tuning/trial", json={
                "source_id": "src-12",
                "new_query": "all:vllm ANDNOT ti:survey",
            })
            assert r_tr.status_code == 200
            body = r_tr.json()
            assert body["persisted"] is False
            assert body["count"] == 1
            assert "ANDNOT" in body["trial_url"]

        # 验证数据库零污染：游标未推进、无候选/去重/采集结果记录、正式 URL 仍为旧词
        with ws.connection() as db:
            src_row = dict(db.execute("SELECT url, last_run_at, next_run_at, sampled_at FROM feed_sources WHERE id='src-12'").fetchone())
            cand_cnt = db.execute("SELECT COUNT(*) FROM feed_candidates").fetchone()[0]
            out_cnt = db.execute("SELECT COUNT(*) FROM source_collect_outcomes").fetchone()[0]
        assert src_row["url"] == orig_url
        assert src_row["last_run_at"] is None
        assert src_row["next_run_at"] is None
        assert src_row["sampled_at"] == now
        assert cand_cnt == 0
        assert out_cnt == 0

        # 执行正式采集：必须仍用旧词，并照常收录与试采重叠的文章
        official = sources.collect("src-12")
        assert called_urls[-1] == orig_url
        assert official["imported_count"] == 1
        with ws.connection() as db:
            titles = [r[0] for r in db.execute("SELECT title FROM feed_candidates WHERE source_id='src-12'").fetchall()]
        assert "vLLM Overlap Paper for Trial Isolation" in titles


def test_13_preview_pass_then_modified_submit_revalidated_by_backend(tmp_path: Path):
    """用例 13｜预览改过，提交必须重验：先预览通过，再改宽排除词或改坏 Query 直接提交，后端必须按最终内容重验并拦截。"""
    app = _boot(tmp_path)
    now = _iso_days_ago(1)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        ws = app.state.workspace
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p13', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p13')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-13', 'rev-13', 'ArXiv vLLM', 'https://export.arxiv.org/api/query?search_query=ti:vllm+OR+abs:kv&max_results=10', 'AI Systems', 'active', 24, ?, 'academic_arxiv', 0, '{}', 0)""",
                (now,),
            )
            db.execute(
                "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES ('pos-13', 'src-13', 'vLLM FP8 KV-Cache Kernel', 'https://ex.com/p13', ?, ?, '', 'feed', 1)",
                (now, now),
            )
            db.execute(
                "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES ('fb-13', 'candidate', 'pos-13', 'high_value', '好文', 'user', NULL, ?, '{}', ?, NULL, 'pos-13', 'public_source')",
                (now, now),
            )

        # 1. 先预览并通过
        r_prev = client.post("/api/v1/sleep/tuning/preview", json={
            "exclude_checks": [{"domain": "AI Systems", "term": "融资广告"}],
            "query_checks": [{"source_id": "src-13", "new_query": "(ti:vllm OR abs:kv) ANDNOT ti:survey"}],
        })
        assert r_prev.status_code == 200
        assert r_prev.json()["exclude_warnings"] == []
        assert r_prev.json()["query_checks"][0]["ok"] is True

        pol_rev = app.state.settings.get_domain_prompts()["revision_id"]

        # 2a. 把排除词改宽为会误杀正向好文的 "vLLM"，直接提交 -> 必须拦截
        r_wide = client.post("/api/v1/sleep/tuning/apply", json={
            "policy_revision_id": pol_rev,
            "screening_updates": [{"domain": "AI Systems", "add_exclude": ["vLLM"]}],
        })
        assert r_wide.status_code == 200
        assert r_wide.json()["applied"] is False
        assert r_wide.json()["results"][0]["status"] == "stale"

        # 2b. 把 Query 改成丢锚点或非法中文语法，直接提交 -> 必须拦截
        for bad_q in ("cooking pasta recipe", "ti:vllm 中文检索"):
            r_badq = client.post("/api/v1/sleep/tuning/apply", json={
                "source_actions": [{
                    "action": "edit_query",
                    "source_id": "src-13",
                    "revision_id": "rev-13",
                    "new_query": bad_q,
                }],
            })
            assert r_badq.status_code == 200
            assert r_badq.json()["applied"] is False
            assert r_badq.json()["results"][0]["status"] == "blocked"


def test_14_model_draft_with_bad_items_filters_them_and_keeps_valid_ones(tmp_path: Path):
    """用例 14｜模型草案有坏项：坏项（不存在领域/无效证据ID/不属于本批来源）不进可应用清单且有明确拒绝原因，合规项保留。"""
    app = _boot(tmp_path)
    now = _iso_days_ago(1)
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p14', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p14')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-ok', 'rev-ok', 'ArXiv vLLM', 'https://export.arxiv.org/api/query?search_query=ti:vllm+OR+abs:inference&max_results=10', 'AI Systems', 'active', 24, ?, 'academic_arxiv', 0, '{}', 0)""",
                (now,),
            )
            db.execute(
                "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES ('c14-pos', 'src-ok', 'vLLM FP8 KV-Cache Real Kernel', 'https://ex.com/14/pos', ?, ?, '', 'feed', 1)",
                (now, now),
            )
            db.execute(
                "INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES ('c14-pos', 'selected', '高价值', 'm', ?, 1)",
                (now,),
            )
            db.execute(
                "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES ('fb14-pos', 'candidate', 'c14-pos', 'high_value', '核心好文', 'user', NULL, ?, '{}', ?, NULL, 'c14-pos', 'public_source')",
                (now, now),
            )
            for i in range(6):
                cid = f"c14-{i}"
                db.execute(
                    "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, 'src-ok', ?, ?, ?, ?, '', 'feed', 1)",
                    (cid, f"PromoBlast Survey Noise #{i}", f"https://ex.com/14/{i}", now, now),
                )
                db.execute(
                    "INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES (?, 'filtered', '噪声', 'm', ?, 1)",
                    (cid, now),
                )
                db.execute(
                    "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, 'irrelevant', '噪声', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')",
                    (f"fb14-{i}", cid, now, now, cid),
                )

        def mixed_bad_llm(*, system: str, messages: list[dict[str, str]], **kw: Any) -> dict[str, Any]:
            if "query_rewrites" not in system:
                return {
                    "reply": json.dumps({
                        "add_exclude": [
                            {"domain": "AI Systems", "term": "PromoBlast", "reason": "合规噪声词", "evidence_ids": ["fb14-0", "fb14-1"]},
                            {"domain": "GhostDomain", "term": "GhostTerm", "reason": "不存在的领域", "evidence_ids": ["c14-0"]},
                            {"domain": "AI Systems", "term": "FakeEvidenceTerm", "reason": "无效证据", "evidence_ids": ["nonexistent-id-999"]},
                        ]
                    }, ensure_ascii=False)
                }
            return {
                "reply": json.dumps({
                    "query_rewrites": [
                        {"source_id": "src-ok", "diagnosis": "overbroad", "new_query": "(ti:vllm OR abs:inference) ANDNOT ti:survey", "reason": "合规改词"},
                        {"source_id": "src-foreign-999", "diagnosis": "overbroad", "new_query": "ti:vllm ANDNOT ti:blog", "reason": "不属于该批源"},
                    ]
                }, ensure_ascii=False)
            }

        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings (key, value, revision_id, updated_at) VALUES ('discovery', ?, 'rev-disc', '2026-12-09T00:00:00+00:00')",
                (json.dumps({"sleep": {"use_model": True, "tuning_enabled": True}}),),
            )
        settings.invoke_bounded_review = mixed_bad_llm  # type: ignore[method-assign]
        res = tuning.refresh(use_model=True, force=True)
        plan = res["plan"]

        ai_dom = next(d for d in plan["screening"]["domains"] if d["domain"] == "AI Systems")
        excl_terms = [x["term"] for x in ai_dom["add_exclude"]]
        assert excl_terms == ["PromoBlast"], f"可应用排除词清单只应保留合规项，实际: {excl_terms}"

        row_sids = [r["source_id"] for r in plan["collection"]["rows"] if r["action"] == "edit_query"]
        assert row_sids == ["src-ok"], f"可应用改词清单只应保留本批合规源，实际: {row_sids}"

        rejected = plan["rejected_items"]
        assert len(rejected) >= 3
        reasons_joined = " | ".join(f"{r['target']}:{r['reason']}" for r in rejected)
        assert "GhostDomain" in reasons_joined and "不存在" in reasons_joined
        assert "evidence_ids" in reasons_joined or "证据" in reasons_joined
        assert "src-foreign-999" in reasons_joined and "不属于" in reasons_joined


def test_15_narrow_mobile_selection_matches_payload_and_receipt(tmp_path: Path):
    """用例 15｜窄屏不误操作：3 项建议取消停源仅保留改词与排除词，提交内容与勾选一致、停源未执行，前端具备窄屏防误触与清晰回执。"""
    # 1. 验证前端组件具备窄屏自适应与结构化执行回执（改了哪一项、未执行哪一项、如何撤回）
    panel_src = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "workspace" / "SleepTuningPanel.tsx").read_text(encoding="utf-8")
    assert 'minmax(min(220px, 100%), 1fr)' in panel_src
    assert 'overflowX: "hidden"' in panel_src
    assert 'data-testid="tuning-receipt"' in panel_src
    assert "已生效：" in panel_src and "未执行：" in panel_src and "立即撤回本批" in panel_src

    # 2. 验证前后端提交契约：草稿含 3 项（排除词 + 改词 + 停源），取消停源后提交，仅执行前 2 项、停源未执行
    app = _boot(tmp_path)
    now = _iso_days_ago(1)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        ws = app.state.workspace
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p15', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p15')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-edit-15', 'rev-e15', 'ArXiv vLLM', 'https://export.arxiv.org/api/query?search_query=all:vllm&max_results=10', 'AI Systems', 'active', 24, ?, 'academic_arxiv', 0, '{}', 0)""",
                (now,),
            )
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-mute-15', 'rev-m15', 'Noisy RSS', 'https://noisy15.example.com/rss', 'AI Systems', 'active', 24, ?, 'rss', 0, '{}', 0)""",
                (now,),
            )

        pol_rev = app.state.settings.get_domain_prompts()["revision_id"]
        # 取消勾选 src-mute-15，只提交排除词 + 改词
        grant_trial_receipt(ws, "src-edit-15", "rev-e15", "all:vllm ANDNOT ti:survey")
        r_apply = client.post("/api/v1/sleep/tuning/apply", json={
            "policy_revision_id": pol_rev,
            "screening_updates": [{"domain": "AI Systems", "add_exclude": ["促销软文"]}],
            "source_actions": [{
                "action": "edit_query",
                "source_id": "src-edit-15",
                "revision_id": "rev-e15",
                "new_query": "all:vllm ANDNOT ti:survey",
            }],
        })
        assert r_apply.status_code == 200
        body = r_apply.json()
        assert body["applied"] is True
        applied_kinds = {(r["kind"], r["target_id"]) for r in body["results"] if r["status"] == "applied"}
        assert applied_kinds == {("domain_exclude", "AI Systems"), ("edit_query", "src-edit-15")}

        with ws.connection() as db:
            mute_status = db.execute("SELECT status FROM feed_sources WHERE id='src-mute-15'").fetchone()[0]
        assert mute_status == "active", "取消勾选的停源项绝对不得执行"


def test_16_disable_tuning_keeps_sleep_consolidation_and_confirmed_configs(tmp_path: Path):
    """用例 16｜关闭调优，原睡梦照跑：不生成新调优草案、不消耗调优额度；巩固/反馈/简报照常；已确认配置不被静默撤回。"""
    app = _boot(tmp_path)
    now = _iso_days_ago(1)
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning
        discovery = app.state.discovery

        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p16', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p16')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-16', 'rev-16', 'ArXiv vLLM', 'https://export.arxiv.org/api/query?search_query=all:vllm&max_results=10', 'AI Systems', 'active', 24, ?, 'academic_arxiv', 0, '{}', 0)""",
                (now,),
            )

        # 1. 先确认一批调优配置
        pol_rev = settings.get_domain_prompts()["revision_id"]
        grant_trial_receipt(ws, "src-16", "rev-16", "all:vllm ANDNOT ti:survey")
        r_app = tuning.apply({
            "policy_revision_id": pol_rev,
            "screening_updates": [{"domain": "AI Systems", "add_exclude": ["已确认广告词"]}],
            "source_actions": [{
                "action": "edit_query",
                "source_id": "src-16",
                "revision_id": "rev-16",
                "new_query": "all:vllm ANDNOT ti:survey",
            }],
        })
        assert r_app["applied"] is True

        # 清空已有草案，用于验证关闭后绝不会再生成新草案
        with ws.connection(write=True) as db:
            db.execute("DELETE FROM workspace_settings WHERE key='sleep_tuning_draft'")

        # 2. 保留睡梦巩固，仅关闭调优开关
        rec = discovery._policy()
        cur = rec["value"]
        discovery.configure({
            **cur,
            "revision_id": rec["revision_id"],
            "sleep": {**cur["sleep"], "enabled": True, "tuning_enabled": False},
        })

        tuning_calls = 0

        def _spy_model(*args: Any, **kwargs: Any):
            nonlocal tuning_calls
            tuning_calls += 1
            return {"text": "{}"}

        settings.invoke_bounded_review = _spy_model  # type: ignore[method-assign]

        # 3. 触发夜间睡梦任务（run_if_due + sleep_due），验证原有睡梦巩固确实照常执行
        consolidate_called = 0
        orig_run = discovery.sleep_review.run

        def _wrapped_sleep_review(*a: Any, **kw: Any):
            nonlocal consolidate_called
            consolidate_called += 1
            return orig_run(*a, **kw)

        discovery.sleep_review.run = _wrapped_sleep_review  # type: ignore[method-assign]
        due_res = tuning.run_if_due(use_model=True)
        assert due_res["status"] == "disabled"
        discovery.sleep_due()
        assert consolidate_called >= 1, "关闭调优后原有睡梦巩固链路必须照常运行" 

        # 4. 断言：未生成新调优草案、0 调优额度消耗、已确认配置完整保留、次日筛选/反馈仍按已确认配置生效
        with ws.connection() as db:
            draft_row = db.execute("SELECT value FROM workspace_settings WHERE key='sleep_tuning_draft'").fetchone()
            budget_rows = db.execute("SELECT * FROM sleep_tuning_budget").fetchall()
            cur_url = db.execute("SELECT url FROM feed_sources WHERE id='src-16'").fetchone()[0]
        assert draft_row is None, "关闭调优后不得生成新调优草案"
        assert len(budget_rows) == 0 and tuning_calls == 0, "关闭调优后不得消耗任何调优额度或发起模型调用"
        assert "ANDNOT" in cur_url, "之前用户已确认的 Query 配置不得被静默撤回"
        pol_after = settings.get_domain_prompts()
        ai_cfg16 = policy_for(pol_after, "AI Systems")
        assert "已确认广告词" in ai_cfg16.get("exclude_keywords", [])
        assert evaluate_l1_noise({"title": "这是一篇已确认广告词软文", "excerpt": "", "domain": "AI Systems", "adapter": "rss", "url": "https://ex.com/16"}, ai_cfg16)[0] is not None
