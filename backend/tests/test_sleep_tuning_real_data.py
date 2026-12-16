"""真实多领域中英双语数据端到端闭环测试（Seed → 筛选/反馈 → 调优 → 预演 → 应用 → 真实 L1 拦截验证 → 差量撤销）。"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from mica.knowledge.intelligence import _match_term, policy_for
from mica.knowledge.query_codec import extract_query
from mica.main import create_app
from tests.test_sleep_tuning import grant_trial_receipt


def _iso_days_ago(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).replace(microsecond=0).isoformat()


def test_real_world_bilingual_e2e_closed_loop(tmp_path: Path):
    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    app = create_app()
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning

        now = _iso_days_ago(1)
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('real-prof-1', ?, ?)",
                (now, json.dumps({
                    "profile": {
                        "domains": ["AI Systems", "Biomedical ML"],
                        "discovery_directions": [
                            {"id": "dir-ai-1", "name": "LLM Inference", "domain": "AI Systems", "depth": "inherit", "query": "LLM inference serving", "examples": []},
                            {"id": "dir-bio-1", "name": "Protein Folding", "domain": "Biomedical ML", "depth": "inherit", "query": "protein folding diffusion", "examples": []},
                        ],
                    }
                }, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'real-prof-1')")

        real_sources = [
            ("src-arxiv-ai", "arXiv AI Inference", "https://export.arxiv.org/api/query?search_query=ti:vllm+OR+abs:kv+cache&start=0&max_results=20&sortBy=submittedDate", "AI Systems", "academic_arxiv", 0, {}),
            ("src-openalex-bio", "OpenAlex Protein Folding", "https://api.openalex.org/works?search=protein+folding+diffusion&filter=is_paratext:false,from_publication_date:2025-01-01&per-page=20", "Biomedical ML", "openalex", 0, {"profile_query": True}),
            ("src-pubmed-bio", "PubMed Single-Cell", "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed&term=single+cell+foundation+model&retmax=20", "Biomedical ML", "pubmed_eutils", 0, {}),
            ("src-tavily-ai", "Tavily LLM Serving", "https://api.tavily.com/search?q=LLM+inference+serving&topic=news&days=7", "AI Systems", "tavily_search", 0, {"profile_query": True}),
            ("src-rss-pr", "AI 行业快讯聚合站", "https://noisy-pr-wire.example.com/feed.xml", "AI Systems", "rss", 0, {}),
            ("src-rss-locked", "PyTorch Official Blog", "https://pytorch.org/feed.xml", "AI Systems", "rss", 1, {}),
        ]
        with ws.connection(write=True) as db:
            for sid, title, url, dom, adapter, locked, cfg in real_sources:
                db.execute(
                    """INSERT INTO feed_sources
                       (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                       VALUES (?, ?, ?, ?, ?, 'active', 24, '2026-12-01T00:00:00+00:00', ?, ?, ?, 0)""",
                    (sid, f"rev-{sid}", title, url, dom, adapter, locked, json.dumps(cfg, ensure_ascii=False)),
                )

        real_positives = [
            ("p1", "src-arxiv-ai", "PagedAttention and vLLM FP8 KV-Cache Quantization on Hopper GPUs"),
            ("p2", "src-tavily-ai", "FlashAttention-3: Fast and Accurate Attention with Asynchrony and Low-precision"),
            ("p3", "src-tavily-ai", "SGLang RadixAttention: Prefix Caching Benchmarks for Structured LLM Serving"),
            ("p4", "src-openalex-bio", "AlphaFold3 Diffusion Architecture for Biomolecular Interaction Prediction"),
            ("p5", "src-pubmed-bio", "Single-Cell Foundation Models: Zero-Shot Perturbation Benchmarks"),
        ]
        real_noise = [
            ("n1", "src-tavily-ai", "某大模型创企完成 5 亿元 B 轮融资，估值翻倍"),
            ("n2", "src-tavily-ai", "一文看懂大模型推理部署：小白入门必看"),
            ("n2b", "src-tavily-ai", "一文看懂 GPU 集群组网：零基础科普"),
            ("n2c", "src-tavily-ai", "一文看懂 Transformer 注意力机制入门"),
            ("n3", "src-tavily-ai", "Weekly AI Hiring & Sponsorship Roundup #42"),
            ("n3b", "src-tavily-ai", "AI Infra Team Hiring Digest Q2"),
            ("n3c", "src-tavily-ai", "Remote Systems Hiring Board & Career Newsletter"),
            ("n4", "src-tavily-ai", "高薪诚聘大模型推理架构师，招聘内推通道开启"),
            ("n5", "src-arxiv-ai", "A Comprehensive Survey on LLM Inference Systems in 2026"),
            ("n6", "src-arxiv-ai", "A Survey of Prompt Engineering and Chatbot Wrappers"),
            ("n6b", "src-arxiv-ai", "Survey of General LLM Trends and Overview 2026"),
            ("n6c", "src-arxiv-ai", "Broad Survey on Generative AI Applications"),
            ("n7", "src-openalex-bio", "Biotech Weekly Hiring and Clinical Trial Press Release"),
            ("n8", "src-openalex-bio", "Startup Funding Roundup for AI Drug Discovery Q4"),
            ("n8b", "src-openalex-bio", "Pharma Press Release: Q4 Earnings and Hiring Update"),
            ("n8c", "src-openalex-bio", "Biotech Funding Roundup and Conference Sponsorship"),
            ("n8d", "src-openalex-bio", "Q2 Life Sciences Funding Roundup & Press Release Digest"),
        ]
        pr_noise = [
            (f"pr{i}", "src-rss-pr", f"AI 快讯：某某科技发布新品并宣布完成融资招聘第 {i} 期")
            for i in range(9)
        ]

        with ws.connection(write=True) as db:
            for cid, sid, title in real_positives:
                ts = _iso_days_ago(2)
                db.execute(
                    "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, ?, ?, ?, ?, ?, '', 'feed', 1)",
                    (cid, sid, title, f"https://real.example.com/{cid}", ts, ts),
                )
                db.execute(
                    "INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES (?, 'selected', '高深度实测', 'test-model', ?, 1)",
                    (cid, ts),
                )
                db.execute(
                    "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, 'high_value', '核心架构干货', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')",
                    (f"fb-{cid}", cid, ts, ts, cid),
                )

            for cid, sid, title in real_noise + pr_noise:
                ts = _iso_days_ago(1)
                db.execute(
                    "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, ?, ?, ?, ?, ?, '', 'feed', 1)",
                    (cid, sid, title, f"https://real.example.com/{cid}", ts, ts),
                )
                db.execute(
                    "INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES (?, 'filtered', '商业融资/招聘/泛综述噪声', 'test-model', ?, 1)",
                    (cid, ts),
                )
                if cid.startswith("n") or cid in ("pr0", "pr1", "pr2", "pr3", "pr4"):
                    db.execute(
                        "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, 'irrelevant', '非技术硬核内容', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')",
                        (f"fb-{cid}", cid, ts, ts, cid),
                    )

        def realistic_llm(*, system: str, messages: list[dict[str, str]], **kwargs: Any) -> dict[str, Any]:
            if "query_rewrites" not in system:
                return {
                    "reply": json.dumps({
                        "add_exclude": [
                            {"domain": "AI Systems", "term": "融资", "reason": "高频创投融资快讯噪声", "evidence_ids": ["n1", "pr0"]},
                            {"domain": "AI Systems", "term": "招聘", "reason": "高频岗位招聘广告", "evidence_ids": ["n4", "pr0"]},
                            {"domain": "AI Systems", "term": "一文看懂", "reason": "浅层入门营销标题", "evidence_ids": ["n2"]},
                            {"domain": "AI Systems", "term": "Hiring", "reason": "英文招聘周报噪声", "evidence_ids": ["n3"]},
                            {"domain": "Biomedical ML", "term": "Funding Roundup", "reason": "生物医药融资新闻", "evidence_ids": ["n8", "n8c"]},
                            {"domain": "Biomedical ML", "term": "Press Release", "reason": "公关新闻稿", "evidence_ids": ["n7", "n8b"]},
                        ]
                    }, ensure_ascii=False)
                }
            return {
                "reply": json.dumps({
                    "query_rewrites": [
                        {
                            "source_id": "src-arxiv-ai",
                            "diagnosis": "overbroad", "new_query": "(ti:vllm OR abs:kv cache) ANDNOT ti:survey",
                            "reason": "排除泛泛综述，保留推理内核与量化实测",
                        },
                        {
                            "source_id": "src-tavily-ai",
                            "diagnosis": "overbroad", "new_query": "LLM inference serving -融资 -招聘 -Hiring",
                            "reason": "在 Tavily 检索层剔除融资与招聘噪声",
                        },
                        {
                            "source_id": "src-openalex-bio",
                            "diagnosis": "overbroad", "new_query": "protein folding diffusion benchmark",
                            "reason": "聚焦蛋白质折叠扩散模型实测论文",
                        },
                    ]
                }, ensure_ascii=False)
            }

        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings (key, value, revision_id, updated_at) VALUES ('discovery', ?, 'rev-disc', '2026-12-09T00:00:00+00:00')",
                (json.dumps({"sleep": {"use_model": True, "tuning_enabled": True}}),),
            )
        settings.invoke_bounded_review = realistic_llm  # type: ignore[method-assign]
        ref = tuning.refresh(use_model=True, force=True)
        assert ref["status"] == "refreshed"
        plan = ref["plan"]

        prev = tuning.preview({
            "exclude_checks": [{"domain": "AI Systems", "term": "vLLM"}],
            "query_checks": [{"source_id": "src-arxiv-ai", "new_query": "vLLM 推理优化"}],
        })
        assert prev["exclude_warnings"][0]["false_kill_count"] == 1
        assert prev["query_checks"][0]["ok"] is False

        screening_updates = [
            {"domain": d["domain"], "add_exclude": [x["term"] for x in d["add_exclude"]], "remove_exclude": []}
            for d in plan["screening"]["domains"]
            if d["add_exclude"]
        ]
        profile_suggestions = {row["source_id"] for row in plan["collection"]["rows"] if row.get("profile_query")}
        assert {"src-openalex-bio", "src-tavily-ai"} <= profile_suggestions
        source_actions = []
        for row in plan["collection"]["rows"]:
            if row["action"] == "edit_query" and not row.get("profile_query"):
                grant_trial_receipt(ws, row["source_id"], row["revision_id"], row["proposed_query"])
                source_actions.append({
                    "action": "edit_query",
                    "source_id": row["source_id"],
                    "revision_id": row["revision_id"],
                    "new_query": row["proposed_query"],
                })
            elif row["action"] == "mute_source" and not row["locked"]:
                source_actions.append({
                    "action": "mute_source",
                    "source_id": row["source_id"],
                    "revision_id": row["revision_id"],
                })

        app_res = tuning.apply({
            "policy_revision_id": plan["policy_revision_id"],
            "evidence_fingerprint": plan["evidence_fingerprint"],
            "screening_updates": screening_updates,
            "source_actions": source_actions,
        })
        assert app_res["applied"], app_res["results"]
        batch_id = app_res["batch_id"]

        with ws.connection() as db:
            u_arxiv = db.execute("SELECT url FROM feed_sources WHERE id='src-arxiv-ai'").fetchone()["url"]
            u_oa = db.execute("SELECT url FROM feed_sources WHERE id='src-openalex-bio'").fetchone()["url"]
            u_tav = db.execute("SELECT url FROM feed_sources WHERE id='src-tavily-ai'").fetchone()["url"]
            s_pr = db.execute("SELECT status FROM feed_sources WHERE id='src-rss-pr'").fetchone()["status"]
            s_lock = db.execute("SELECT status FROM feed_sources WHERE id='src-rss-locked'").fetchone()["status"]

        assert "sortBy=submittedDate" in u_arxiv and "max_results=20" in u_arxiv
        assert extract_query("academic_arxiv", u_arxiv).query == "(ti:vllm OR abs:kv cache) ANDNOT ti:survey"
        assert "is_paratext" in u_oa and "2025-01-01" in u_oa and "per-page=20" in u_oa
        assert "topic=news" in u_tav and "days=7" in u_tav
        assert extract_query("openalex", u_oa).query == "protein folding diffusion"
        assert extract_query("tavily_search", u_tav).query == "LLM inference serving"
        assert s_pr != "active"
        assert s_lock == "active"

        ai_excludes = policy_for(settings.get_domain_prompts(), "AI Systems")["exclude_keywords"]
        bio_excludes = policy_for(settings.get_domain_prompts(), "Biomedical ML")["exclude_keywords"]

        incoming_ai_noise = [
            "独家：某 AI 推理公司获 2 亿美元融资",
            "2026 大模型推理岗位春季招聘启事",
            "一文看懂 KV-Cache 原理（零基础图文）",
            "Weekly AI Systems Hiring Digest",
        ]
        incoming_ai_gold = [
            "vLLM v0.9 Speculative Decoding Kernel Throughput Analysis",
            "FlashAttention-4 Shared Memory Scheduling on Blackwell",
            "TensorRT-LLM vs SGLang Disaggregated Prefill-Decode Benchmarks",
        ]
        for title in incoming_ai_noise:
            assert any(_match_term(term, title.casefold()) for term in ai_excludes), f"噪声未被 L1 拦截: {title}"
        for title in incoming_ai_gold:
            assert not any(_match_term(term, title.casefold()) for term in ai_excludes), f"正向高价值文章被 L1 误杀: {title}"

        assert any(_match_term(term, "Q1 Biotech Funding Roundup & Press Release".casefold()) for term in bio_excludes)
        assert not any(_match_term(term, "Equivariant Diffusion for De Novo Protein Folding".casefold()) for term in bio_excludes)

        rev_res = tuning.revert(batch_id)
        assert rev_res["reverted"]
        assert policy_for(settings.get_domain_prompts(), "AI Systems")["exclude_keywords"] == []
        with ws.connection() as db:
            assert db.execute("SELECT status FROM feed_sources WHERE id='src-rss-pr'").fetchone()["status"] == "active"
            assert extract_query("academic_arxiv", db.execute("SELECT url FROM feed_sources WHERE id='src-arxiv-ai'").fetchone()["url"]).query == "ti:vllm OR abs:kv cache"
