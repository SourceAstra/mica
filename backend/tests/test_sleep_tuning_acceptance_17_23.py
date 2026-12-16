"""睡梦调优验收测试（用例 17–23）：同域好文保护、改评单票、200 语义降级/未验证、共享源多方向差异、三轮防饿死、旧任务防覆盖、多规则降本去重。"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from mica.knowledge import sources as sources_mod
from mica.knowledge.intelligence import L1_EXCLUDE_HIT_PREFIX
from mica.knowledge.sleep_tuning import DRAFT_SETTINGS_KEY, SleepTuningService
from mica.knowledge.domain_policy import policy_for
from mica.main import create_app


def _iso_days_ago(days: int, *, hours_offset: int = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days, hours=hours_offset)).isoformat(timespec="seconds")


def _boot(tmp_path: Path):
    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    return create_app()


def test_17_same_domain_good_paper_and_fluff_share_term_never_hard_excluded(tmp_path: Path):
    """用例 17｜同领域好文和水文含同一个词：即使能挡掉大量软文，只要命中好文标题或摘要，绝不允许作为硬排除建议或应用。"""
    app = _boot(tmp_path)
    now = _iso_days_ago(1)
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p17', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p17')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-17', 'rev-17', 'AI Feed', 'https://ai17.example.com/rss', 'AI Systems', 'active', 24, ?, 'rss', 0, '{}', 0)""",
                (now,),
            )
            # 1 篇技术好文：标题不含 "Summit"，但摘要含 "Summit"（验证摘要命中也受保护）
            db.execute(
                """INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision)
                   VALUES ('good-17', 'src-17', 'Zero-Copy RDMA Collective Kernel for 100K GPUs', 'https://arxiv.org/abs/2606.17001', ?, ?,
                           'Evaluated on Oak Ridge Summit supercomputer and H100 clusters with 1.8x AllReduce speedup.', 'feed', 1)""",
                (now, now),
            )
            db.execute(
                "INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES ('good-17', 'selected', '硬核实测', 'm', ?, 1)",
                (now,),
            )
            db.execute(
                "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES ('fb-g17', 'candidate', 'good-17', 'high_value', '核心论文', 'user', NULL, ?, '{}', ?, NULL, 'good-17', 'public_source')",
                (now, now),
            )
            # 12 篇营销软文高频包含 "Summit"
            for i in range(12):
                cid = f"fluff-17-{i}"
                db.execute(
                    "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, 'src-17', ?, ?, ?, ?, '商业峰会赞助推广', 'feed', 1)",
                    (cid, f"AI Industry Summit Sponsorship Early Bird Tickets #{i}", f"https://pr.ex/17/{i}", now, now),
                )
                db.execute(
                    "INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES (?, 'filtered', '商业推广噪声', 'm', ?, 1)",
                    (cid, now),
                )
                db.execute(
                    "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, 'irrelevant', '营销软文', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')",
                    (f"fb-f17-{i}", cid, now, now, cid),
                )

        # 1. 本地建议绝不能推荐 "Summit"
        local_plan = tuning.refresh(use_model=False, force=True)["plan"]
        ai_local = next(d for d in local_plan["screening"]["domains"] if d["domain"] == "AI Systems")
        assert all(x["term"].casefold() != "summit" for x in ai_local["add_exclude"])

        # 2. 模型即使强行返回 "Summit"，也必须被过滤并记入 rejected_items
        def pushy_llm(*, system: str, messages: list[dict[str, str]], **kw: Any) -> dict[str, Any]:
            if "query_rewrites" not in system:
                return {"reply": json.dumps({"add_exclude": [{"domain": "AI Systems", "term": "Summit", "reason": "挡掉12篇软文", "evidence_ids": ["fb-f17-0", "fb-f17-1"]}]}, ensure_ascii=False)}
            return {"reply": '{"query_rewrites": []}'}

        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings (key, value, revision_id, updated_at) VALUES ('discovery', ?, 'rev-disc', '2026-12-09T00:00:00+00:00')",
                (json.dumps({"sleep": {"use_model": True, "tuning_enabled": True}}),),
            )
        settings.invoke_bounded_review = pushy_llm  # type: ignore[method-assign]
        model_plan = tuning.refresh(use_model=True, force=True)["plan"]
        ai_model = next(d for d in model_plan["screening"]["domains"] if d["domain"] == "AI Systems")
        assert all(x["term"].casefold() != "summit" for x in ai_model["add_exclude"])
        assert any(r["raw_value"] == "Summit" for r in model_plan["rejected_items"])

        # 3. 即使绕过前端直接调用 apply 提交 "Summit"，也必须拦截，不能拿好文换拦截量
        pol_rev = settings.get_domain_prompts()["revision_id"]
        r_app = tuning.apply({
            "policy_revision_id": pol_rev,
            "screening_updates": [{"domain": "AI Systems", "add_exclude": ["Summit"]}],
        })
        assert r_app["applied"] is False
        assert r_app["results"][0]["status"] == "stale"


def test_18_rerating_same_article_from_another_entry_keeps_single_latest_vote(tmp_path: Path):
    """用例 18｜同一篇改评不留两张票：先标「太浅」，再从另一入口改成「高价值」，只按高价值计一次，旧太浅不再支撑收窄。"""
    app = _boot(tmp_path)
    t_old = _iso_days_ago(2)
    t_new = _iso_days_ago(1)
    with TestClient(app):
        ws = app.state.workspace
        tuning = app.state.sleep_tuning
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p18', ?, ?)",
                (t_old, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p18')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-18a', 'rev-18a', 'ArXiv Feed', 'https://export.arxiv.org/api/query?search_query=all:flashattention&max_results=10', 'AI Systems', 'active', 24, ?, 'academic_arxiv', 0, '{}', 0)""",
                (t_old,),
            )
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-18b', 'rev-18b', 'Mirror Feed', 'https://mirror18.example.com/rss', 'AI Systems', 'active', 24, ?, 'rss', 0, '{}', 0)""",
                (t_old,),
            )
            # 同一篇文章从两个入口进入（不同 candidate_id 与不同 article_key，但标题/规范作品一致）
            title = "FlashAttention-3: Fast and Accurate Attention with Asynchrony"
            db.execute(
                "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES ('c18-a', 'src-18a', ?, 'https://arxiv.org/abs/2607.18001', ?, ?, 'kernel paper', 'feed', 1)",
                (title, t_old, t_old),
            )
            db.execute(
                "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES ('c18-b', 'src-18b', ?, 'https://mirror18.example.com/fa3', ?, ?, 'kernel paper', 'feed', 1)",
                (title, t_new, t_new),
            )
            # 先在入口 A 标「太浅」
            db.execute(
                "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES ('fb-18-old', 'candidate', 'c18-a', 'too_shallow', '当时误点太浅', 'user', NULL, ?, '{}', ?, NULL, 'ak-18-a', 'public_source')",
                (t_old, t_old),
            )
            # 再从入口 B 改评「高价值」
            db.execute(
                "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES ('fb-18-new', 'candidate', 'c18-b', 'high_value', '实测极佳', 'user', NULL, ?, '{}', ?, NULL, 'ak-18-b', 'public_source')",
                (t_new, t_new),
            )

        with ws.connection() as db:
            snap = tuning._collect_snapshot(db, window_days=7)

        dk = "ai systems"
        assert len(snap["pos_by_domain"].get(dk, [])) == 1
        assert snap["pos_by_domain"][dk][0]["verdict"] == "high_value"
        assert len(snap["shallow_by_domain"].get(dk, [])) == 0, "旧的太浅评价必须被新改评的高价值覆盖，不得残留"
        assert snap["gold_total"] == 1


def test_19_http_200_nonempty_not_treated_as_verified_detects_degradation_and_unverified(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """用例 19｜返回 200 搜索也可能没按新词执行：识别语义降级则提示，无法确认则标「未验证」，均禁止默认替换。"""
    app = _boot(tmp_path)
    now = _iso_days_ago(1)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        ws = app.state.workspace
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p19', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["Biomedical ML"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p19')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-19', 'rev-19', 'PubMed Single-Cell', 'https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed&term=single+cell+foundation+model&retmax=20', 'Biomedical ML', 'active', 24, ?, 'pubmed_eutils', 0, '{}', 0)""",
                (now,),
            )

        # 19a. 来源返回 HTTP 200 + 非空结果，但查询解释显示 NOT 子句与字段被忽略/改写 -> 必须识别为「语义降级」且禁止默认替换
        monkeypatch.setattr(
            app.state.sources,
            "trial_fetch",
            lambda sid, url: {
                "entries": [{"title": "Single-Cell Survey Paper", "url": "https://pubmed.ncbi.nlm.nih.gov/12345/", "published_at": now}],
                "query_meta": {
                    "translated_query": "single[All Fields] AND cell[All Fields] AND foundation[All Fields] AND model[All Fields]",
                    "warnings": ["Quoted phrase or field qualifier ignored by upstream parser"],
                },
            },
        )
        r_deg = client.post("/api/v1/sleep/tuning/trial", json={
            "source_id": "src-19",
            "new_query": "single cell foundation model NOT survey",
        })
        assert r_deg.status_code == 200
        b_deg = r_deg.json()
        assert b_deg["count"] == 1
        assert b_deg["verification_status"] == "degraded"
        assert b_deg["verification_label"] == "语义降级"
        assert len(b_deg["verification_warnings"]) >= 1
        assert b_deg["allow_default_replace"] is False

        # 19b. 来源仅返回 HTTP 200 + 非空列表、没有任何查询解释 -> 必须标「未验证」且禁止默认替换
        monkeypatch.setattr(
            app.state.sources,
            "trial_fetch",
            lambda sid, url: [{"title": "Single-Cell Paper 2", "url": "https://pubmed.ncbi.nlm.nih.gov/67890/", "published_at": now}],
        )
        r_unv = client.post("/api/v1/sleep/tuning/trial", json={
            "source_id": "src-19",
            "new_query": "single cell foundation model NOT survey",
        })
        assert r_unv.status_code == 200
        b_unv = r_unv.json()
        assert b_unv["count"] == 1
        assert b_unv["verification_status"] == "unverified"
        assert b_unv["verification_label"] == "未验证"
        assert b_unv["allow_default_replace"] is False


def test_20_shared_source_shows_per_direction_diff_and_blocks_harming_direction_b(tmp_path: Path):
    """用例 20｜共享来源不能只顾一个方向：新词让 A 增益却丢掉 B 核心文章，预览按方向展示差异并阻止默认替换。"""
    app = _boot(tmp_path)
    now = _iso_days_ago(1)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        ws = app.state.workspace
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p20', ?, ?)",
                (now, json.dumps({
                    "profile": {
                        "domains": ["AI Systems"],
                        "discovery_directions": [
                            {"id": "dir-a", "name": "KV-Cache Quantization", "domain": "AI Systems", "query": "quantization", "depth": "inherit", "examples": [], "match_keywords": ["quantization", "kvcache"]},
                            {"id": "dir-b", "name": "Speculative Decoding", "domain": "AI Systems", "query": "speculative", "depth": "inherit", "examples": [], "match_keywords": ["speculative", "medusa"]},
                        ],
                    }
                }, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p20')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-shared', 'rev-sh', 'Shared LLM Serving ArXiv',
                           'https://export.arxiv.org/api/query?search_query=ti:quantization+OR+ti:speculative&max_results=20',
                           'AI Systems', 'active', 24, ?, 'academic_arxiv', 0, '{}', 0)""",
                (now,),
            )
            # 方向 A 与方向 B 各自的核心正向好文
            for cid, title in [
                ("pos-a1", "FP8 KV-Cache Quantization for Long-Context Serving"),
                ("pos-a2", "INT4 Quantization Kernel Benchmarks on Hopper"),
                ("pos-b1", "Speculative Decoding with Tree Attention Verification"),
            ]:
                db.execute(
                    "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, 'src-shared', ?, ?, ?, ?, '', 'feed', 1)",
                    (cid, title, f"https://arxiv.org/abs/2608.{cid}", now, now),
                )
                db.execute(
                    "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, 'high_value', '核心好文', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')",
                    (f"fb-{cid}", cid, now, now, cid),
                )

        # 仅照顾方向 A（丢弃 speculative）的改词：预览必须按方向展示差异并判不通过
        narrow_to_a = "ti:quantization AND abs:kvcache"
        r_prev = client.post("/api/v1/sleep/tuning/preview", json={
            "query_checks": [{"source_id": "src-shared", "new_query": narrow_to_a}],
        })
        assert r_prev.status_code == 200
        chk = r_prev.json()["query_checks"][0]
        assert chk["ok"] is False
        assert chk["allow_default_replace"] is False
        diffs_by_id = {d["direction_id"]: d for d in chk["direction_diffs"]}
        assert diffs_by_id["dir-a"]["anchor_kept"] is True
        assert diffs_by_id["dir-b"]["anchor_kept"] is False
        assert len(diffs_by_id["dir-b"]["lost_positives"]) == 1

        # 直接提交也必须阻止默认替换
        r_app = client.post("/api/v1/sleep/tuning/apply", json={
            "source_actions": [{
                "action": "edit_query",
                "source_id": "src-shared",
                "revision_id": "rev-sh",
                "new_query": narrow_to_a,
            }],
        })
        assert r_app.status_code == 200
        assert r_app.json()["applied"] is False
        assert r_app.json()["results"][0]["status"] == "blocked"


def test_21_three_consecutive_rounds_do_not_starve_direction_b_and_reflect_new_feedback(tmp_path: Path):
    """用例 21｜连续调三轮不把方向越调越窄：先集中给 A 正反馈，再给 B 一篇高价值新文，逐轮记录漏掉的好文并与原配置对照。"""
    app = _boot(tmp_path)
    t_init = _iso_days_ago(5)
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p21', ?, ?)",
                (t_init, json.dumps({
                    "profile": {
                        "domains": ["AI Systems"],
                        "discovery_directions": [
                            {"id": "dir-a", "name": "KV-Cache Quantization", "domain": "AI Systems", "query": "quantization", "depth": "inherit", "examples": [], "match_keywords": ["quantization"]},
                            {"id": "dir-b", "name": "Speculative Decoding", "domain": "AI Systems", "query": "speculative", "depth": "inherit", "examples": [], "match_keywords": ["speculative", "medusa"]},
                        ],
                    }
                }, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p21')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-21', 'rev-21', 'Shared ArXiv',
                           'https://export.arxiv.org/api/query?search_query=ti:quantization+OR+ti:speculative&max_results=20',
                           'AI Systems', 'active', 24, ?, 'academic_arxiv', 0, '{}', 0)""",
                (t_init,),
            )

        # 三轮真实新文章（每轮含 A 好文、B 好文与噪声）
        rounds_data = [
            # Round 1: 只给 A 正反馈 + 噪声负评（B 暂无反馈）
            {"day": 4, "a_pos": ("r1-a", "FP8 Quantization Kernel Benchmark"), "b_eval": ("r1-b", "Speculative Decoding Draft Model Latency"), "b_rate": False, "noise": "PromoRound1"},
            # Round 2: 继续只给 A 正反馈 + 噪声负评（模型试图把共享源缩成只剩 A，系统必须保住 B）
            {"day": 2, "a_pos": ("r2-a", "INT4 Quantization Accuracy Recovery"), "b_eval": ("r2-b", "Speculative Tree Verification on GPUs"), "b_rate": False, "noise": "PromoRound2"},
            # Round 3: 给 B 一篇明确高价值新文（含 "Medusa"），验证下一轮调优立刻反映并保护 B
            {"day": 1, "a_pos": ("r3-a", "Quantization Aware Training at Scale"), "b_eval": ("r3-b", "Medusa Speculative Decoding Multi-Head Kernel"), "b_rate": True, "noise": "Medusa"},
        ]

        baseline_query = "ti:quantization OR ti:speculative"
        per_round_missed_b: list[dict[str, int]] = []

        for r_idx, rd in enumerate(rounds_data, start=1):
            ts = _iso_days_ago(rd["day"])
            with ws.connection(write=True) as db:
                aid, atitle = rd["a_pos"]
                bid, btitle = rd["b_eval"]
                db.execute("INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, 'src-21', ?, ?, ?, ?, '', 'feed', 1)", (aid, atitle, f"https://arxiv.org/abs/2609.{aid}", ts, ts))
                db.execute("INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES (?, 'selected', '好文', 'm', ?, 1)", (aid, ts))
                db.execute("INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, 'high_value', 'A好文', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')", (f"fb-{aid}", aid, ts, ts, aid))

                db.execute("INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, 'src-21', ?, ?, ?, ?, '', 'feed', 1)", (bid, btitle, f"https://arxiv.org/abs/2609.{bid}", ts, ts))
                db.execute("INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES (?, 'selected', '好文', 'm', ?, 1)", (bid, ts))
                if rd["b_rate"]:
                    db.execute("INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, 'high_value', 'B高价值新文', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')", (f"fb-{bid}", bid, ts, ts, bid))

                for j in range(5):
                    nid = f"r{r_idx}-n{j}"
                    db.execute("INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, 'src-21', ?, ?, ?, ?, '', 'feed', 1)", (nid, f"{rd['noise']} Marketing Hype #{j}", f"https://pr.ex/21/{nid}", ts, ts))
                    db.execute("INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES (?, 'filtered', '营销噪声', 'm', ?, 1)", (nid, ts))
                    db.execute("INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, 'irrelevant', '营销噪声', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')", (f"fb-{nid}", nid, ts, ts, nid))

            # 模型在第 1/2 轮试图仅保留 quantization（试图饿死 B），第 3 轮试图排除 "Medusa"
            def _round_llm(*, system: str, messages: list[dict[str, str]], _rd=rd, _r=r_idx, **kw: Any) -> dict[str, Any]:
                if "query_rewrites" not in system:
                    return {"reply": json.dumps({"add_exclude": [{"domain": "AI Systems", "term": _rd["noise"], "reason": "高频词", "evidence_ids": [f"fb-r{_r}-n0", f"fb-r{_r}-n1"]}]}, ensure_ascii=False)}
                return {"reply": json.dumps({"query_rewrites": [{"source_id": "src-21", "diagnosis": "overbroad", "new_query": "ti:quantization ANDNOT ti:hype", "reason": "只聚焦热门方向A"}]}, ensure_ascii=False)}

            settings.invoke_bounded_review = _round_llm  # type: ignore[method-assign]
            plan = tuning.refresh(use_model=True, force=True)["plan"]

            # 校验：试图丢弃方向 B 的改词绝不能进入可应用清单
            assert all(r["source_id"] != "src-21" for r in plan["collection"]["rows"] if r["action"] == "edit_query")

            # 应用本轮合规排除词
            ai_dom = next(d for d in plan["screening"]["domains"] if d["domain"] == "AI Systems")
            if ai_dom["add_exclude"]:
                tuning.apply({
                    "policy_revision_id": plan["policy_revision_id"],
                    "screening_updates": [{"domain": "AI Systems", "add_exclude": [x["term"] for x in ai_dom["add_exclude"]]}],
                })

            # 逐轮对照原配置与当前配置，计算本轮漏掉的方向 B 好文数
            with ws.connection() as db:
                cur_url = db.execute("SELECT url FROM feed_sources WHERE id='src-21'").fetchone()[0]
            pol_cur = settings.get_domain_prompts()
            ai_excls = [w.casefold() for w in (policy_for(pol_cur, "AI Systems").get("exclude_keywords") or [])]
            b_covered_baseline = "speculative" in baseline_query.casefold()
            b_covered_tuned = ("speculative" in cur_url.casefold()) and not any(w in btitle.casefold() for w in ai_excls)
            per_round_missed_b.append({
                "round": r_idx,
                "baseline_missed_b": 0 if b_covered_baseline else 1,
                "tuned_missed_b": 0 if b_covered_tuned else 1,
            })

        assert len(per_round_missed_b) == 3
        assert all(m["tuned_missed_b"] == 0 for m in per_round_missed_b), f"三轮中任一轮都不得饿死方向 B: {per_round_missed_b}"


def test_22_stale_slow_refresh_cannot_overwrite_newer_draft(tmp_path: Path):
    """用例 22（单线程改造）｜旧任务在跑时依据变化、模型晚返回：晚到结果必须整批丢弃（stale_discarded），
    不得覆盖新草案或复活失效建议。原版靠双线程强并发两个 refresh 构造；12-15 起 refresh 有 20 分钟租约
    互斥（并发直接 409），改为在快照接缝处注入「依据变化」，新草案先发布、旧模型结果后落。"""
    app = _boot(tmp_path)
    t1 = _iso_days_ago(2)
    t2 = _iso_days_ago(1)
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p22', ?, ?)",
                (t1, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p22')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-22', 'rev-22', 'Feed 22', 'https://f22.example.com/rss', 'AI Systems', 'active', 24, ?, 'rss', 0, '{}', 0)""",
                (t1,),
            )
            for i in range(4):
                cid = f"c22-{i}"
                db.execute("INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, 'src-22', ?, ?, ?, ?, '', 'feed', 1)", (cid, f"OldNoiseTerm Article #{i}", f"https://ex.com/22/{i}", t1, t1))
                db.execute("INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES (?, 'filtered', '噪声', 'm', ?, 1)", (cid, t1))
                db.execute("INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, 'irrelevant', '没兴趣', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')", (f"fb22-{i}", cid, t1, t1, cid))
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings (key, value, revision_id, updated_at) VALUES ('discovery', ?, 'rev-disc', '2026-12-09T00:00:00+00:00')",
                (json.dumps({"sleep": {"use_model": True, "tuning_enabled": True}}),),
            )

        def old_llm(*, system: str, messages: list[dict[str, str]], **kw: Any) -> dict[str, Any]:
            if "query_rewrites" not in system:
                return {"reply": json.dumps({"add_exclude": [{"domain": "AI Systems", "term": "OldNoiseTerm", "reason": "旧草案建议", "evidence_ids": ["fb22-0", "fb22-1"]}]}, ensure_ascii=False)}
            return {"reply": '{"query_rewrites": []}'}

        settings.invoke_bounded_review = old_llm  # type: ignore[method-assign]

        # 1) 用户先把 fb22-0 改评为高价值（含 OldNoiseTerm 的标题从此带正向命中，本地规则不再提它），
        #    随后本地刷新发布新草案
        with ws.connection(write=True) as db:
            db.execute("UPDATE feedback_records SET verdict='high_value', updated_at=? WHERE id='fb22-0'", (t2,))
        newer = tuning.refresh(use_model=False, force=True)
        assert newer["status"] == "refreshed"
        ai_newer = next(d for d in newer["plan"]["screening"]["domains"] if d["domain"] == "AI Systems")
        assert all(x["term"].casefold() != "oldnoiseterm" for x in ai_newer["add_exclude"])
        with ws.connection() as db:
            newer_draft = db.execute("SELECT value FROM workspace_settings WHERE key=?", (DRAFT_SETTINGS_KEY,)).fetchone()[0]

        # 2) 旧任务（模型模式）：取完草案依据快照、模型已返回后，在发布前指纹复验的快照接缝处注入第二次改评
        llm_calls = {"n": 0}

        def counting_llm(*, system: str, messages: list[dict[str, str]], **kw: Any) -> dict[str, Any]:
            llm_calls["n"] += 1
            return old_llm(system=system, messages=messages, **kw)

        settings.invoke_bounded_review = counting_llm  # type: ignore[method-assign]
        original_snapshot = tuning._collect_snapshot
        snap_calls = {"n": 0}

        def mutating_snapshot(db: Any, *, window_days: int) -> dict[str, Any]:
            snap_calls["n"] += 1
            if snap_calls["n"] == 2:  # 第 1 次=取草案依据，第 2 次=发布前指纹复验；先改数再收集，指纹才会变化
                db.execute("UPDATE feedback_records SET verdict='high_value', updated_at=? WHERE id='fb22-1'", (t2,))
            return original_snapshot(db, window_days=window_days)

        tuning._collect_snapshot = mutating_snapshot  # type: ignore[method-assign]
        try:
            stale = tuning.refresh(use_model=True, force=True)
        finally:
            tuning._collect_snapshot = original_snapshot  # type: ignore[method-assign]

        # 3) 旧任务晚返回：整批丢弃，新草案字节原样保留、OldNoiseTerm 未复活
        assert llm_calls["n"] >= 1, "模型模式未执行，场景失真"
        assert stale["status"] == "stale_discarded"
        with ws.connection() as db:
            draft_now = db.execute("SELECT value FROM workspace_settings WHERE key=?", (DRAFT_SETTINGS_KEY,)).fetchone()[0]
        assert draft_now == newer_draft
        final_plan = tuning.get_plan()
        ai_final = next(d for d in final_plan["screening"]["domains"] if d["domain"] == "AI Systems")
        assert all(x["term"].casefold() != "oldnoiseterm" for x in ai_final["add_exclude"])


def test_23_multi_rule_hit_and_pre_dedup_not_double_counted_in_savings(tmp_path: Path):
    """用例 23｜同一篇被两条规则挡住不算省两次：可分别展示各规则命中，但降本只计实际少送模型的唯一非重复候选。"""
    # 1. 纯核算函数验证：同一篇命中 2 条规则（只计省 1 次）+ 1 篇重复条目（原本就不送模，计 0）+ 1 篇单命中（计 1）= 共省 2 次
    cands = [
        {"id": "c1", "title": "大模型公司融资招聘宣讲会", "url": "https://ex.com/a1"},
        {"id": "c1-dup", "title": "大模型公司融资招聘宣讲会", "url": "https://ex.com/a1", "already_deduped": True},
        {"id": "c2", "title": "仅含招聘信息的帖子", "url": "https://ex.com/a2"},
        {"id": "c3", "title": "vLLM FP8 Kernel Benchmark", "url": "https://ex.com/a3"},
    ]
    est = SleepTuningService.estimate_l1_savings(cands, ["融资", "招聘"])
    assert est["per_rule_hits"]["融资"] == 2
    assert est["per_rule_hits"]["招聘"] == 3
    assert est["unique_model_calls_saved"] == 2, "同一篇命中双规则只省 1 次，已去重条目不计入降本"
    assert est["skipped_already_deduped"] == 1

    # 2. 端到端数据库快照验证：plan['l1_blocked_count'] 与单规则 current_exclude_stats 严格分账
    app = _boot(tmp_path)
    now = _iso_days_ago(1)
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning
        pol_rev = settings.get_domain_prompts()["revision_id"]
        settings.update_domain_prompts({"exclude_keywords": ["融资", "招聘"], "revision_id": pol_rev}, domain="AI Systems")
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p23', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p23')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-23', 'rev-23', 'Feed 23', 'https://f23.example.com/rss', 'AI Systems', 'active', 24, ?, 'rss', 0, '{}', 0)""",
                (now,),
            )
            # 文章 1：同时命中「融资」与「招聘」
            db.execute("INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES ('c23-1', 'src-23', '大模型创企融资招聘快讯', 'https://ex.com/23/1', ?, ?, '', 'feed', 1)", (now, now))
            db.execute("INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES ('c23-1', 'filtered', ?, 'l1', ?, 1)", (f"{L1_EXCLUDE_HIT_PREFIX}「融资」", now))
            # 文章 1 的重复条目（已被去重规则拦截，不应计入 L1 降本）
            db.execute("INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES ('c23-1-dup', 'src-23', '大模型创企融资招聘快讯', 'https://ex.com/23/1?ref=repost', ?, ?, '', 'feed', 1)", (now, now))
            db.execute("INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES ('c23-1-dup', 'filtered', '重复文章 duplicate', 'dedup', ?, 1)", (now,))
            # 文章 2：仅命中「招聘」
            db.execute("INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES ('c23-2', 'src-23', '高薪诚聘大模型招聘内推', 'https://ex.com/23/2', ?, ?, '', 'feed', 1)", (now, now))
            db.execute("INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES ('c23-2', 'filtered', ?, 'l1', ?, 1)", (f"{L1_EXCLUDE_HIT_PREFIX}「招聘」", now))

        plan = tuning.get_plan()
        ai_dom = next(d for d in plan["screening"]["domains"] if d["domain"] == "AI Systems")
        stats_by_term = {st["term"]: st["blocked_count"] for st in ai_dom["current_exclude_stats"]}
        assert stats_by_term["融资"] == 1
        assert stats_by_term["招聘"] == 2
        # 两条规则总命中 1 + 2 = 3，但实际少送进模型的唯一非重复候选只有 1 篇（c23-1 因同 work_key 被 dup 标记不计，或仅计非重复唯一篇）
        assert plan["l1_blocked_count"] <= 2 and plan["l1_blocked_count"] < (stats_by_term["融资"] + stats_by_term["招聘"])
