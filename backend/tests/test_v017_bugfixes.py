"""v0.1.7 正式包 4 个确认 Bug 的回归测试（调优撤回归属 + Tigon/GaRAGe/SPT-3G 证据核验）。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from mica.knowledge.domain_policy import policy_for
from mica.knowledge.source_excerpt import (
    comparison_pairs,
    grounded_criterion_matches,
    verify_structured_claims,
)
from mica.knowledge.taste import _matching_sleep_rules
from mica.main import create_app
from tests.test_sleep_tuning import grant_trial_receipt


def _boot_app(tmp_path: Path):
    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    return create_app()


def _seed_storage_domain(ws: Any) -> None:
    now = "2026-12-09T08:00:00+00:00"
    payload = '{"profile":{"domains":["存储系统"],"discovery_directions":[{"id":"dir-storage","name":"存储系统","domain":"存储系统","keywords":["NVMe","CXL"],"depth":"inherit","examples":[],"avoid_terms":[],"focus_terms":[]}]}}'
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('prof-rev-1', ?, ?)",
            (now, payload),
        )
        db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'prof-rev-1')")


# ---------------------------------------------------------------------------
# Bug 1: 睡梦调优撤回绝不能删掉用户后来手工删后加回的排除词
# ---------------------------------------------------------------------------

def test_bug1_revert_preserves_manually_readded_exclude_term_and_reports_conflict(tmp_path: Path):
    app = _boot_app(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning
        _seed_storage_domain(ws)

        # ① 睡梦调优给「存储系统」加排除词「验收广告词」
        pol0 = settings.get_domain_prompts()
        apply_res = tuning.apply({
            "policy_revision_id": pol0["revision_id"],
            "screening_updates": [{"domain": "存储系统", "add_exclude": ["验收广告词"]}],
        })
        assert apply_res["applied"] is True
        batch_id = apply_res["batch_id"]
        assert "验收广告词" in policy_for(settings.get_domain_prompts(), "存储系统")["exclude_keywords"]

        # ② 到领域策略手动删掉「验收广告词」，再手动加回，同时新增「用户后加保留词」
        pol1 = settings.get_domain_prompts()
        eff1 = [w for w in policy_for(pol1, "存储系统")["exclude_keywords"] if w != "验收广告词"]
        settings.update_domain_prompts(
            {"exclude_keywords": eff1, "revision_id": pol1["revision_id"]},
            domain="存储系统",
        )
        pol2 = settings.get_domain_prompts()
        eff2 = policy_for(pol2, "存储系统")["exclude_keywords"] + ["验收广告词", "用户后加保留词"]
        settings.update_domain_prompts(
            {"exclude_keywords": eff2, "revision_id": pol2["revision_id"]},
            domain="存储系统",
        )

        # ③ 回调优页撤回第①步的旧批次：不能返回成功却删掉用户手加回的「验收广告词」
        rev_res = tuning.revert(batch_id)
        assert rev_res["reverted"] is False
        assert rev_res["results"][0]["status"] == "conflict"
        assert "验收广告词" in rev_res["results"][0].get("preserved_manual_terms", [])

        final_words = policy_for(settings.get_domain_prompts(), "存储系统")["exclude_keywords"]
        assert "验收广告词" in final_words
        assert "用户后加保留词" in final_words


def test_bug1_revert_mixed_batch_reverts_unmodified_and_keeps_readded_and_unrelated(tmp_path: Path):
    app = _boot_app(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning
        _seed_storage_domain(ws)

        # 批次同时添加两个词：「验收广告词」与「旧批次噪声词」
        pol0 = settings.get_domain_prompts()
        apply_res = tuning.apply({
            "policy_revision_id": pol0["revision_id"],
            "screening_updates": [{"domain": "存储系统", "add_exclude": ["验收广告词", "旧批次噪声词"]}],
        })
        batch_id = apply_res["batch_id"]

        # 用户仅删掉并手工加回「验收广告词」，同时新增无关词「用户后加保留词」；不动「旧批次噪声词」
        pol1 = settings.get_domain_prompts()
        eff1 = [w for w in policy_for(pol1, "存储系统")["exclude_keywords"] if w != "验收广告词"]
        settings.update_domain_prompts({"exclude_keywords": eff1, "revision_id": pol1["revision_id"]}, domain="存储系统")
        pol2 = settings.get_domain_prompts()
        eff2 = policy_for(pol2, "存储系统")["exclude_keywords"] + ["验收广告词", "用户后加保留词"]
        settings.update_domain_prompts({"exclude_keywords": eff2, "revision_id": pol2["revision_id"]}, domain="存储系统")

        # 撤回：仅撤回仍归属旧批次的「旧批次噪声词」，保留被手改的「验收广告词」与无关词「用户后加保留词」
        rev_res = tuning.revert(batch_id)
        assert rev_res["reverted"] is True
        assert "验收广告词" in rev_res["results"][0].get("preserved_manual_terms", [])

        final_words = policy_for(settings.get_domain_prompts(), "存储系统")["exclude_keywords"]
        assert "旧批次噪声词" not in final_words
        assert "验收广告词" in final_words
        assert "用户后加保留词" in final_words


# ---------------------------------------------------------------------------
# Bug 2: Tigon（数词修饰具体对照对象 + 禁止跨组借用基线）
# ---------------------------------------------------------------------------

def test_bug2_tigon_numeral_modified_baseline_and_no_cross_group_binding():
    tigon_quote = (
        "Tigon achieves up to 2.5× higher throughput over two optimized databases using CXL "
        "and up to 18.5× higher throughput over RDMA."
    )
    # 两组正确配对都通过
    ok_cxl = verify_structured_claims(
        [{"metric": "throughput", "value": "2.5×", "baseline": "two optimized databases using CXL", "verbatim_quote": tigon_quote}],
        tigon_quote,
    )
    ok_rdma = verify_structured_claims(
        [{"metric": "throughput", "value": "18.5×", "baseline": "RDMA", "verbatim_quote": tigon_quote}],
        tigon_quote,
    )
    assert len(ok_cxl) == 1
    assert len(ok_rdma) == 1

    # 两组交叉配对都拒绝
    bad_cross_1 = verify_structured_claims(
        [{"metric": "throughput", "value": "2.5×", "baseline": "RDMA", "verbatim_quote": tigon_quote}],
        tigon_quote,
    )
    bad_cross_2 = verify_structured_claims(
        [{"metric": "throughput", "value": "18.5×", "baseline": "two optimized databases using CXL", "verbatim_quote": tigon_quote}],
        tigon_quote,
    )
    assert bad_cross_1 == ()
    assert bad_cross_2 == ()


def test_bug2_unrecognized_first_baseline_never_borrows_next_group_baseline():
    # 第一组基线是空/模糊词被过滤掉时，2.5× 必须保持未核验，绝不能借用下一组的 RDMA
    quote = "SystemX achieves up to 2.5× higher throughput over previous average and up to 18.5× higher throughput over RDMA."
    assert verify_structured_claims(
        [{"metric": "throughput", "value": "2.5×", "baseline": "RDMA", "verbatim_quote": quote}],
        quote,
    ) == ()
    assert len(verify_structured_claims(
        [{"metric": "throughput", "value": "18.5×", "baseline": "RDMA", "verbatim_quote": quote}],
        quote,
    )) == 1


def test_bug2_general_numeral_modified_baseline_on_another_paper_and_threshold_rejection():
    # 另一篇含「数词+对照对象」的真实风格摘要（不依赖任何 Tigon 特例）
    other_paper = (
        "FlexServe outperforms three state-of-the-art LLM serving frameworks by 1.8× in throughput "
        "and achieves 42% lower tail latency compared to vLLM."
    )
    assert len(verify_structured_claims(
        [{"metric": "throughput", "value": "1.8×", "baseline": "three state-of-the-art LLM serving frameworks", "verbatim_quote": other_paper}],
        other_paper,
    )) == 1
    assert len(verify_structured_claims(
        [{"metric": "tail latency", "value": "42%", "baseline": "vLLM", "verbatim_quote": other_paper}],
        other_paper,
    )) == 1
    assert verify_structured_claims(
        [{"metric": "throughput", "value": "1.8×", "baseline": "vLLM", "verbatim_quote": other_paper}],
        other_paper,
    ) == ()
    assert verify_structured_claims(
        [{"metric": "tail latency", "value": "42%", "baseline": "three state-of-the-art LLM serving frameworks", "verbatim_quote": other_paper}],
        other_paper,
    ) == ()

    # 纯数量阈值仍须拒绝
    for thresh_quote in (
        "The job finishes in less than two hours with 15% memory usage.",
        "Training runs over ten million tokens and reaches 85% accuracy.",
        "The error rate stays lower than five percent across runs.",
    ):
        assert not grounded_criterion_matches("quantitative_comparison", thresh_quote, ("comparison_target",)), thresh_quote


# ---------------------------------------------------------------------------
# Bug 3: GaRAGe（"rather than" 行为从句不能当实验基线，不得触发 +0.35）
# ---------------------------------------------------------------------------

def test_bug3_garage_rather_than_rejected_and_scores_zero():
    garage_quote = (
        "Even the best models achieve only 60% factuality and 31% deflection, "
        "as they often hallucinate rather than ground their answers in retrieved evidence."
    )
    assert comparison_pairs(garage_quote) == ()
    assert verify_structured_claims(
        [{"metric": "factuality", "value": "60%", "baseline": "ground their answers in retrieved evidence", "verbatim_quote": garage_quote}],
        garage_quote,
    ) == ()
    assert not grounded_criterion_matches("quantitative_comparison", garage_quote, ("comparison_target",))

    # 固定、已放权的定量对照规则打分不得命中（不触发 +0.35）
    lookup = {"sleep_criteria": {("AI", "dir-rag"): (("", "quantitative_comparison", ("comparison_target",), "rule-quant"),)}}
    item = {
        "domain": "AI",
        "confirmed_direction_id": "dir-rag",
        "evidence_level": "primary",
        "grounded_quotes": (garage_quote,),
        "verified_claims": (),
    }
    assert _matching_sleep_rules(item, lookup) == []

    # 合法的 than 定量比较正例仍应通过
    valid_than = "Our retriever achieves 18% higher factuality than BM25 on multi-hop benchmarks."
    assert len(verify_structured_claims(
        [{"metric": "factuality", "value": "18%", "baseline": "BM25", "verbatim_quote": valid_than}],
        valid_than,
    )) == 1
    assert grounded_criterion_matches("quantitative_comparison", valid_than, ("comparison_target",))


# ---------------------------------------------------------------------------
# Bug 4: SPT-3G（科学计数法 2.12 × 10¹⁴ 及等价 LaTeX 不能被截成比较倍数）
# ---------------------------------------------------------------------------

def test_bug4_spt3g_scientific_notation_not_multiplier_and_scores_zero():
    spt_unicode = (
        "The sample has a median mass of 2.12 × 10¹⁴ M_sun and increases the cluster density "
        "by an order of magnitude compared to previous SPT catalogs."
    )
    spt_latex = (
        r"The sample has a median mass of $2.12 \times 10^{14}$ M_sun and increases the cluster density "
        "by an order of magnitude compared to previous SPT catalogs."
    )
    spt_ascii = (
        "The sample has a median mass of 2.12 x 10^14 M_sun and increases the cluster density "
        "by an order of magnitude compared to previous SPT catalogs."
    )
    lookup = {"sleep_criteria": {("Astro", "dir-astro"): (("", "quantitative_comparison", ("comparison_target",), "rule-quant"),)}}

    for quote in (spt_unicode, spt_latex, spt_ascii):
        assert comparison_pairs(quote) == (), quote
        assert verify_structured_claims(
            [{"metric": "density", "value": "2.12×", "baseline": "previous SPT catalogs", "verbatim_quote": quote}],
            quote,
        ) == (), quote
        assert not grounded_criterion_matches("quantitative_comparison", quote, ("comparison_target",)), quote
        item = {
            "domain": "Astro",
            "confirmed_direction_id": "dir-astro",
            "evidence_level": "primary",
            "grounded_quotes": (quote,),
            "verified_claims": (),
        }
        assert _matching_sleep_rules(item, lookup) == [], quote

    # 真正的比较倍数仍能识别
    real_mult = "Our kernel achieves 2.5× higher throughput than cuBLAS on 4 × 4 tiles."
    assert len(verify_structured_claims(
        [{"metric": "throughput", "value": "2.5×", "baseline": "cuBLAS", "verbatim_quote": real_mult}],
        real_mult,
    )) == 1
    assert verify_structured_claims(
        [{"metric": "throughput", "value": "4×", "baseline": "cuBLAS", "verbatim_quote": real_mult}],
        real_mult,
    ) == ()


# ---------------------------------------------------------------------------
# 追加实测必过用例 1: 正常采集一轮后改词仍可撤回；人工改词才触发冲突
# ---------------------------------------------------------------------------

def test_bug5_normal_collection_does_not_block_query_revert_while_manual_edit_conflicts(
    tmp_path: Path, monkeypatch
):
    from mica.knowledge import sources as sources_mod
    from mica.knowledge.query_codec import extract_query

    app = _boot_app(tmp_path)
    now = "2026-12-09T08:00:00+00:00"
    old_url = "https://export.arxiv.org/api/query?search_query=all:cxl&max_results=10"
    with TestClient(app):
        ws = app.state.workspace
        sources = app.state.sources
        tuning = app.state.sleep_tuning
        _seed_storage_domain(ws)
        with ws.connection(write=True) as db:
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, last_run_at, next_run_at, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-arxiv-rev', 'rev-init-1', 'ArXiv CXL', ?, '存储系统', 'active', 24, NULL, NULL, ?, 'academic_arxiv', 0, '{}', 0)""",
                (old_url, now),
            )

        # 1) 睡梦调优改词
        grant_trial_receipt(ws, "src-arxiv-rev", "rev-init-1", "all:cxl ANDNOT ti:survey")
        apply_res = tuning.apply({
            "source_actions": [{
                "action": "edit_query",
                "source_id": "src-arxiv-rev",
                "revision_id": "rev-init-1",
                "new_query": "all:cxl ANDNOT ti:survey",
            }],
        })
        assert apply_res["applied"] is True
        batch_id = apply_res["batch_id"]
        with ws.connection() as db:
            rev_after_apply = db.execute("SELECT revision_id FROM feed_sources WHERE id='src-arxiv-rev'").fetchone()[0]

        # 2) 正常采集一轮（返回 2 篇真实结构条目）
        monkeypatch.setattr(
            sources_mod,
            "fetch_source",
            lambda adapter, url, **kw: [
                {"title": "CXL Paper 1", "url": "https://arxiv.org/abs/2605.00001", "published_at": now, "excerpt": "ok"},
                {"title": "CXL Paper 2", "url": "https://arxiv.org/abs/2605.00002", "published_at": now, "excerpt": "ok"},
            ],
        )
        col_res = sources.collect("src-arxiv-rev")
        assert col_res["outcome"] == "ok"
        assert col_res["imported_count"] == 2
        with ws.connection() as db:
            rev_after_collect = db.execute("SELECT revision_id FROM feed_sources WHERE id='src-arxiv-rev'").fetchone()[0]
        assert rev_after_collect == rev_after_apply, "正常采集不得推进配置 revision_id"

        # 3) 采完一轮后撤回：必须成功恢复旧词
        rev_res = tuning.revert(batch_id)
        assert rev_res["reverted"] is True
        with ws.connection() as db:
            restored_url = db.execute("SELECT url FROM feed_sources WHERE id='src-arxiv-rev'").fetchone()[0]
        assert extract_query("academic_arxiv", restored_url).query == "all:cxl"

        # 4) 再次改词后，人工修改 URL -> 撤回必须明确报冲突，不能覆盖人工配置
        with ws.connection() as db:
            cur_rev = db.execute("SELECT revision_id FROM feed_sources WHERE id='src-arxiv-rev'").fetchone()[0]
        grant_trial_receipt(ws, "src-arxiv-rev", cur_rev, "all:cxl ANDNOT ti:workshop")
        apply_res2 = tuning.apply({
            "source_actions": [{
                "action": "edit_query",
                "source_id": "src-arxiv-rev",
                "revision_id": cur_rev,
                "new_query": "all:cxl ANDNOT ti:workshop",
            }],
        })
        assert apply_res2["applied"] is True
        with ws.connection() as db:
            rev_after_apply2 = db.execute("SELECT revision_id FROM feed_sources WHERE id='src-arxiv-rev'").fetchone()[0]
        manual_url = "https://export.arxiv.org/api/query?search_query=all:nvme&max_results=10"
        sources.update_url("src-arxiv-rev", revision_id=rev_after_apply2, url=manual_url)

        rev_conflict = tuning.revert(apply_res2["batch_id"])
        assert rev_conflict["reverted"] is False
        assert rev_conflict["results"][0]["status"] == "conflict"
        with ws.connection() as db:
            assert db.execute("SELECT url FROM feed_sources WHERE id='src-arxiv-rev'").fetchone()[0] == manual_url


# ---------------------------------------------------------------------------
# 追加实测必过用例 2: arXiv 正常搜空归类 zero_results，且搜空/失败试采阻止应用落库
# ---------------------------------------------------------------------------

def test_bug6_arxiv_zero_results_distinct_from_syntax_and_blocks_apply_without_force(
    tmp_path: Path, monkeypatch
):
    from mica.knowledge import sources as sources_mod
    from mica.knowledge.sources import ArxivAdapter
    from mica.knowledge.workspace import WorkspaceError

    empty_atom = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">
  <title>ArXiv Query: search_query=all:nonexistent_xyz_999</title>
  <opensearch:totalResults>0</opensearch:totalResults>
  <opensearch:startIndex>0</opensearch:startIndex>
  <opensearch:itemsPerPage>10</opensearch:itemsPerPage>
</feed>"""

    error_atom = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/api/errors#incorrect_id_format</id>
    <title>Error</title>
    <summary>incorrect id format for query</summary>
  </entry>
</feed>"""

    # 1) ArxivAdapter 区分正常搜空 vs arXiv API 语法错误 vs 畸形 XML vs TLS 错误
    monkeypatch.setattr(sources_mod, "_https_get", lambda url, accept, **kw: (empty_atom, url))
    assert ArxivAdapter().fetch("https://export.arxiv.org/api/query?search_query=all:nonexistent_xyz_999&max_results=10") == []

    monkeypatch.setattr(sources_mod, "_https_get", lambda url, accept, **kw: (error_atom, url))
    try:
        ArxivAdapter().fetch("https://export.arxiv.org/api/query?search_query=bad&max_results=10")
        assert False, "arXiv API 错误条目应抛出 422"
    except WorkspaceError as exc:
        assert exc.status == 422

    monkeypatch.setattr(sources_mod, "_https_get", lambda url, accept, **kw: (b"<not-xml", url))
    try:
        ArxivAdapter().fetch("https://export.arxiv.org/api/query?search_query=bad&max_results=10")
        assert False, "畸形 XML 应抛出 422"
    except WorkspaceError as exc:
        assert exc.status == 422

    def _raise_tls(url, accept, **kw):
        raise WorkspaceError("TLS 证书校验失败", 502)

    monkeypatch.setattr(sources_mod, "_https_get", _raise_tls)
    try:
        ArxivAdapter().fetch("https://export.arxiv.org/api/query?search_query=all:cxl&max_results=10")
        assert False, "TLS 错误应透传 502"
    except WorkspaceError as exc:
        assert exc.status == 502

    # 2) 端到端：旧词已有 2 篇候选 -> 正式采集空 Atom 记为 zero_results（非 syntax_error）
    #    -> 新词试采返回 0 篇 -> 不加强制覆盖直接 apply 必须被后端拦截，旧词保留
    app = _boot_app(tmp_path)
    now = "2026-12-09T08:00:00+00:00"
    old_url = "https://export.arxiv.org/api/query?search_query=all:cxl&max_results=10"
    with TestClient(app):
        ws = app.state.workspace
        sources = app.state.sources
        tuning = app.state.sleep_tuning
        _seed_storage_domain(ws)
        with ws.connection(write=True) as db:
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, last_run_at, next_run_at, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-arxiv-zero', 'rev-zero-1', 'ArXiv CXL', ?, '存储系统', 'active', 24, NULL, NULL, ?, 'academic_arxiv', 0, '{}', 0)""",
                (old_url, now),
            )
            for idx in (1, 2):
                db.execute(
                    """INSERT INTO feed_candidates (id, source_id, url, title, published_at, seen_at, excerpt, excerpt_kind)
                       VALUES (?, 'src-arxiv-zero', ?, ?, ?, ?, 'excerpt', 'feed')""",
                    (f"cand-z-{idx}", f"https://arxiv.org/abs/2605.1000{idx}", f"CXL Paper {idx}", now, now),
                )

        # 模拟官方 Atom totalResults=0
        monkeypatch.setattr(sources_mod, "_https_get", lambda url, accept, **kw: (empty_atom, url))
        col_zero = sources.collect("src-arxiv-zero")
        assert col_zero["outcome"] == "zero_results"

        # 试采新词返回 0 篇，明确阻止默认替换
        new_q = "all:cxl ANDNOT ti:impossible_term_999"
        trial_res = tuning.trial_query("src-arxiv-zero", new_q)
        assert trial_res["count"] == 0
        assert trial_res["verification_status"] == "degraded"
        assert trial_res["allow_default_replace"] is False

        # 不加 force_override_warnings 直接提交同一个新词 -> 后端必须拦截，保留旧词
        apply_res = tuning.apply({
            "source_actions": [{
                "action": "edit_query",
                "source_id": "src-arxiv-zero",
                "revision_id": "rev-zero-1",
                "new_query": new_q,
            }],
        })
        assert apply_res["applied"] is False
        assert apply_res["results"][0]["status"] == "blocked"
        with ws.connection() as db:
            assert db.execute("SELECT url FROM feed_sources WHERE id='src-arxiv-zero'").fetchone()[0] == old_url


# ---------------------------------------------------------------------------
# 追加实测新问题 1: 停源会损失独家好文时，普通应用必须默认拦截（除非显式强制覆盖）
# ---------------------------------------------------------------------------

def test_bug7_mute_source_with_exclusive_positive_blocked_unless_force_override(tmp_path: Path):
    import json

    app = _boot_app(tmp_path)
    now = "2026-12-09T08:00:00+00:00"
    with TestClient(app):
        ws = app.state.workspace
        tuning = app.state.sleep_tuning
        _seed_storage_domain(ws)
        with ws.connection(write=True) as db:
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, last_run_at, next_run_at, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-rust', 'rev-rust', 'Rust Blog', 'https://blog.rust-lang.org/feed.xml', '存储系统', 'active', 24, ?, NULL, ?, 'rss', 0, '{}', 0)""",
                (now, now),
            )
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, last_run_at, next_run_at, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-python', 'rev-py', 'Python Blog', 'https://blog.python.org/feeds/posts/default', '存储系统', 'active', 24, ?, NULL, ?, 'rss', 0, '{}', 0)""",
                (now, now),
            )
            db.execute(
                """INSERT INTO feed_candidates (id, source_id, url, title, published_at, seen_at, excerpt, excerpt_kind)
                   VALUES ('cand-rust-1', 'src-rust', 'https://blog.rust-lang.org/2026/10/15/Rust-1.99.1/', 'Announcing Rust 1.99.1', ?, ?, 'Rust 1.99.1 release notes', 'feed')""",
                (now, now),
            )
        app.state.usage.record_feedback(
            target_type="candidate",
            target_id="cand-rust-1",
            verdict="high_value",
        )

        prev = tuning.preview({"mute_checks": ["src-rust"]})
        assert prev["mute_checks"][0]["exclusive_positive_loss"] == 1
        assert prev["mute_checks"][0]["covered_by_other_sources"] == 0

        # 普通提交（未传 force_override_warnings）必须默认拦截，Rust 源保持 active
        blocked = tuning.apply({
            "source_actions": [{"action": "mute_source", "source_id": "src-rust", "revision_id": "rev-rust"}],
        })
        assert blocked["applied"] is False
        assert blocked["results"][0]["status"] == "blocked"
        assert blocked["results"][0]["exclusive_positive_loss"] == 1
        with ws.connection() as db:
            assert db.execute("SELECT status FROM feed_sources WHERE id='src-rust'").fetchone()[0] == "active"

        # 用户在明确知晓损失后强制覆盖才允许停源
        forced = tuning.apply({
            "force_override_warnings": True,
            "source_actions": [{"action": "mute_source", "source_id": "src-rust", "revision_id": "rev-rust"}],
        })
        assert forced["applied"] is True
        with ws.connection() as db:
            assert db.execute("SELECT status FROM feed_sources WHERE id='src-rust'").fetchone()[0] == "paused"


# ---------------------------------------------------------------------------
# 追加实测新问题 2: 超过 7/14 天调优窗口（如 16 天前）的有效高价值文章仍受保护
# ---------------------------------------------------------------------------

def test_bug8_aged_high_value_verdict_outside_window_still_protected(tmp_path: Path):
    import json
    from datetime import datetime, timedelta, timezone

    app = _boot_app(tmp_path)
    old_16d = (datetime.now(timezone.utc) - timedelta(days=16)).isoformat(timespec="microseconds")
    now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning
        _seed_storage_domain(ws)
        with ws.connection(write=True) as db:
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, last_run_at, next_run_at, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-rust-old', 'rev-rust-old', 'Rust Blog', 'https://blog.rust-lang.org/feed.xml', '存储系统', 'active', 24, ?, NULL, ?, 'rss', 0, '{}', 0)""",
                (now, now),
            )
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, last_run_at, next_run_at, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-py-old', 'rev-py-old', 'Python Blog', 'https://blog.python.org/feeds/posts/default', '存储系统', 'active', 24, ?, NULL, ?, 'rss', 0, '{}', 0)""",
                (now, now),
            )
            db.execute(
                """INSERT INTO feed_candidates (id, source_id, url, title, published_at, seen_at, excerpt, excerpt_kind)
                   VALUES ('cand-rust-16d', 'src-rust-old', 'https://blog.rust-lang.org/2026/10/15/Rust-1.99.1/', 'Announcing Rust 1.99.1', ?, ?, 'Rust 1.99.1 release notes', 'feed')""",
                (old_16d, old_16d),
            )
        app.state.usage.record_feedback(
            target_type="candidate",
            target_id="cand-rust-16d",
            verdict="high_value",
        )
        # 仅把有效评价的时间移到 16 天前，不改文章和评价
        with ws.connection(write=True) as db:
            db.execute("UPDATE feedback_records SET at = ?", (old_16d,))
            db.execute("UPDATE reading_evaluations SET updated_at = ?", (old_16d,))

        # 1) 16 天前的有效高价值文章：预览加排除词 "Rust" 必须仍有误杀警告
        prev = tuning.preview({"exclude_checks": [{"domain": "存储系统", "term": "Rust"}]})
        assert len(prev["exclude_warnings"]) == 1
        assert prev["exclude_warnings"][0]["false_kill_count"] == 1

        # 2) 普通提交加排除词 "Rust" 必须被后端拦截，不能放行硬排除
        pol = settings.get_domain_prompts()
        blocked_exc = tuning.apply({
            "policy_revision_id": pol["revision_id"],
            "screening_updates": [{"domain": "存储系统", "add_exclude": ["Rust"]}],
        })
        assert blocked_exc["applied"] is False
        assert "Rust" not in policy_for(settings.get_domain_prompts(), "存储系统")["exclude_keywords"]

        # 3) 停源门禁同样受这篇 16 天前有效高价值文章保护
        blocked_mute = tuning.apply({
            "source_actions": [{"action": "mute_source", "source_id": "src-rust-old", "revision_id": "rev-rust-old"}],
        })
        assert blocked_mute["applied"] is False
        assert blocked_mute["results"][0]["status"] == "blocked"
        assert blocked_mute["results"][0]["exclusive_positive_loss"] == 1


# =============================================================================
# Bug 14: 重启不把当前版本有意走本地复盘的「太浅」反馈重新排队
# =============================================================================

def test_bug14_restart_does_not_requeue_local_too_shallow_review(tmp_path: Path) -> None:
    import json
    from datetime import datetime, timedelta, timezone
    from tests.test_v5_1_taste_sleep_loop import _activate_profile, _make_env, _seed_candidate

    env = _make_env(tmp_path)
    _activate_profile(env, domains=["AI算力", "光互连", "系统架构"])  # 补评审计要求样本领域在活跃画像内

    # 显式关闭在线模型（走本地规则复盘）
    with env.workspace.connection(write=True) as db:
        row = db.execute("SELECT value FROM workspace_settings WHERE key='discovery'").fetchone()
        disc = json.loads(row[0]) if row else {}
        disc.setdefault("sleep", {})["use_model"] = False
        db.execute(
            "INSERT OR REPLACE INTO workspace_settings(key,value,revision_id,updated_at) VALUES('discovery',?,?,?)",
            (json.dumps(disc), "rev-local-only", datetime.now(timezone.utc).isoformat()),
        )

    src = env.sources.add(
        title="Rust Blog",
        url="https://blog.rust-lang.org/feed.xml",
        adapter="rss",
        domain="系统架构",
    )
    src_id = src["id"]
    c1 = _seed_candidate(
        env,
        source_id=src_id,
        domain="系统架构",
        title="Rust 1.99.1 Release Notes",
        url="https://blog.rust-lang.org/2026/10/15/Rust-1.99.1/",
        excerpt="Rust 1.99.1 addresses a regression in cargo build caching and clippy diagnostics.",
    )
    c2 = _seed_candidate(
        env,
        source_id=src_id,
        domain="系统架构",
        title="Rust Compiler Diagnostics Update",
        url="https://blog.rust-lang.org/2026/10/20/diagnostics/",
        excerpt="Rust compiler improves borrow checker error spans for async closures.",
    )
    # 补评审计（12-15 起）只回灌能成组的正评（同域 ≥2 篇），故须有两篇正评
    c3 = _seed_candidate(
        env,
        source_id=src_id,
        domain="系统架构",
        title="Cargo Workspace Layout Field Notes",
        url="https://blog.rust-lang.org/2026/10/18/cargo-workspace/",
        excerpt="Field notes on cargo workspace layout improving incremental build cache reuse.",
    )

    env.taste.rate_article("candidate", c1, verdict="too_shallow")
    env.taste.rate_article("candidate", c2, verdict="useful")
    env.taste.rate_article("candidate", c3, verdict="useful")

    now = datetime.now(timezone.utc)
    day1 = (now - timedelta(days=1)).date().isoformat()
    day2 = now.date().isoformat()

    # 首夜复盘（关闭在线模型 -> requests=0，本地复盘完成）
    env.sleep_review.run(
        day=day1,
        start=(now - timedelta(hours=2)).isoformat(timespec="microseconds"),
        cutoff=(now + timedelta(minutes=1)).isoformat(timespec="microseconds"),
        use_model=False,
    )
    with env.workspace.connection() as db:
        r1 = json.loads(db.execute("SELECT result_json FROM sleep_review_runs WHERE day=?", (day1,)).fetchone()[0])
        pending_after_n1 = db.execute("SELECT COUNT(*) FROM sleep_review_items WHERE status='pending'").fetchone()[0]
    assert r1["requests"] == 0
    assert r1["articles"] == 3
    assert r1["review_schema"] == 4  # 12-15 起语义偏好协议 v4，schema 随之升版
    assert r1["use_model"] is False
    assert pending_after_n1 == 0

    # 模拟服务重启（再次 open() 触发 backfill_legacy_missed_reviews）
    env.sleep_review.open()
    with env.workspace.connection() as db:
        pending_after_restart = db.execute("SELECT COUNT(*) FROM sleep_review_items WHERE status='pending'").fetchone()[0]
    assert pending_after_restart == 0

    # 次夜无新增反馈：应处理 0 条
    env.sleep_review.run(
        day=day2,
        start=(now + timedelta(minutes=2)).isoformat(timespec="microseconds"),
        cutoff=(now + timedelta(minutes=5)).isoformat(timespec="microseconds"),
        use_model=False,
    )
    with env.workspace.connection() as db:
        r2 = json.loads(db.execute("SELECT result_json FROM sleep_review_runs WHERE day=?", (day2,)).fetchone()[0])
    assert r2["articles"] == 0
    assert r2["pending_after"] == 0

    # 对照：明确属于旧版本（无 review_schema 且无 use_model 标记）的零送模记录仍可被迁移补回
    # （12-15 起补评守卫要求模型归纳开着——补回的样本是要送模的，关模用户不补，故此处显式开模）
    with env.workspace.connection(write=True) as db:
        legacy_res = {k: v for k, v in r1.items() if k not in ("review_schema", "use_model")}
        db.execute("UPDATE sleep_review_runs SET result_json=? WHERE day=?", (json.dumps(legacy_res), day1))
        row = db.execute("SELECT value FROM workspace_settings WHERE key='discovery'").fetchone()
        disc = json.loads(row[0]) if row else {}
        disc.setdefault("sleep", {})
        disc["sleep"]["enabled"] = True
        disc["sleep"]["use_model"] = True
        db.execute("UPDATE workspace_settings SET value=? WHERE key='discovery'", (json.dumps(disc),))
    bf = env.sleep_review.backfill_legacy_missed_reviews()
    assert bf["backfilled"] >= 1


# =============================================================================
# Bug 15: 网页捕获交接核对最终 URL 与会话，拒绝把文章 B 存到文章 A 下
# =============================================================================

def test_bug15_web_capture_rejects_mismatched_article_and_allows_legit_redirects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pytest
    from mica.knowledge import web_capture
    from mica.knowledge.workspace import WorkspaceError
    from tests.test_v5_1_taste_sleep_loop import _make_env, _seed_candidate

    url_a = "https://blog.rust-lang.org/2026/10/15/Rust-1.99.1/"
    url_b = "https://blog.rust-lang.org/2026/10/20/diagnostics/"

    # 合法跳转核对
    assert web_capture.same_article_url(url_a, "https://blog.rust-lang.org/2026/10/15/Rust-1.99.1?utm_source=rss#top")
    assert web_capture.same_article_url("https://blog.rust-lang.org/2026/10/15/Rust-1.99.1", "https://www.blog.rust-lang.org/2026/10/15/Rust-1.99.1/")
    assert web_capture.same_article_url("https://arxiv.org/abs/2401.12345v1", "https://arxiv.org/html/2401.12345v2")
    assert not web_capture.same_article_url(url_a, url_b)

    env = _make_env(tmp_path)
    src = env.sources.add(title="Rust Blog", url="https://blog.rust-lang.org/feed.xml", adapter="rss", domain="系统架构")
    cid_a = _seed_candidate(
        env, source_id=src["id"], domain="系统架构",
        title="Rust 1.99.1 Release Notes", url=url_a, excerpt="Rust 1.99.1 excerpt",
    )

    page_b = web_capture.Page(
        text="Rust compiler diagnostics article body B " * 10,
        html=f'<!DOCTYPE html><html><head><base href="{url_b}"></head><body><p>Article B</p></body></html>',
        url=url_b,
    )
    monkeypatch.setattr(web_capture, "capture_visible", lambda: page_b)
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: page_b)

    # 1) 对 A 点人工保存，捕获端返回 B -> 必须 409 拒绝且不写入
    with pytest.raises(WorkspaceError) as exc_vis:
        env.reading_sources.prepare("candidate", cid_a, visible=True, strict=True)
    assert exc_vis.value.status == 409
    assert env.reading_sources.captured_candidate(cid_a) is None

    # 2) 自动抓取时返回 B（即使 strict=False）也必须拒绝，不能把 B 存到 A 下
    with pytest.raises(WorkspaceError) as exc_auto:
        env.reading_sources.prepare("candidate", cid_a, strict=False)
    assert exc_auto.value.status == 409
    assert env.reading_sources.captured_candidate(cid_a) is None

    # 3) 可见窗口会话打开的是 B，对 A 点保存 -> 会话不匹配直接 409 拒绝
    page_a_ok = web_capture.Page(
        text="Rust 1.99.1 release notes full body A " * 10,
        html=f'<!DOCTYPE html><html><head><base href="{url_a}"></head><body><p>Article A</p></body></html>',
        url=url_a + "?utm_source=feed",
    )
    monkeypatch.setattr(web_capture, "capture_visible", lambda: page_a_ok)
    monkeypatch.setattr(web_capture, "visible_opened_url", lambda: url_b)
    with pytest.raises(WorkspaceError) as exc_sess:
        env.reading_sources.prepare("candidate", cid_a, visible=True, strict=True)
    assert exc_sess.value.status == 409
    assert env.reading_sources.captured_candidate(cid_a) is None

    # 4) 会话和最终 URL 均匹配 A（含合法 query 跳转）-> 正常保存
    monkeypatch.setattr(web_capture, "visible_opened_url", lambda: url_a)
    saved = env.reading_sources.prepare("candidate", cid_a, visible=True, strict=True)
    assert saved.coverage == "full_text"
    _, digest = env.reading_sources.html_original("candidate", cid_a)
    assert b"Article A" in env.workspace.read_object(digest)


# =============================================================================
# Bug 16: 智库已有网页快照时重抓更新当前原件指针，同时保留历史版本
# =============================================================================

def test_bug16_item_recapture_updates_current_original_and_preserves_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mica.knowledge import web_capture
    from tests.test_v5_1_taste_sleep_loop import _make_env

    url = "https://blog.rust-lang.org/2026/10/15/Rust-1.99.1/"
    env = _make_env(tmp_path)
    rs = env.reading_sources
    item = env.workspace.import_item(
        filename="rust-1991.txt", title="Rust 1.99.1 Release Notes", domain="系统架构",
        media_type="text/plain", data=b"initial excerpt", text="initial excerpt",
        origin="feed_metadata", origin_url=url, visibility="public_source",
    )

    page_v1 = web_capture.Page(
        text="Rust 1.99.1 snapshot v1 body " * 10,
        html=f'<!DOCTYPE html><html><head><base href="{url}"></head><body><p>Snapshot V1</p></body></html>',
        url=url,
    )
    page_v2 = web_capture.Page(
        text="Rust 1.99.1 snapshot v2 updated body " * 10,
        html=f'<!DOCTYPE html><html><head><base href="{url}"></head><body><p>Snapshot V2</p></body></html>',
        url=url,
    )

    monkeypatch.setattr(web_capture, "capture", lambda _u, **_kw: page_v1)
    first = rs.prepare("item", item["id"], strict=True)
    rev1, digest1 = rs.html_original("item", item["id"])
    assert b"Snapshot V1" in rs.read_html_original("item", item["id"], revision=rev1)

    # 明确重抓（refresh=True）提供第二次快照 -> 更新当前原件指针到 V2
    monkeypatch.setattr(web_capture, "capture", lambda _u, **_kw: page_v2)
    second = rs.prepare("item", item["id"], refresh=True, strict=True)
    assert second.id != first.id
    rev2, digest2 = rs.html_original("item", item["id"])
    assert rev2 != rev1 and digest2 != digest1
    assert b"Snapshot V2" in rs.read_html_original("item", item["id"], revision=rev2)

    # 历史版本 V1 仍完整保留在 reading_source_revisions 与对象库中供旧引用核验
    with env.workspace.connection() as db:
        old_row = db.execute("SELECT id, source_hash FROM reading_source_revisions WHERE id=?", (first.id,)).fetchone()
    assert old_row is not None
    assert b"Snapshot V1" in env.workspace.read_object(old_row["source_hash"])


# =============================================================================
# Bug 17: 智库直接导入网页不再因 _https_get 返回值解包数量不匹配而 500
# =============================================================================

def test_bug17_import_library_url_unpacks_media_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx
    from starlette.testclient import TestClient
    from mica.main import create_app
    from mica.knowledge import sources as sources_mod

    html_body = (
        b"<!DOCTYPE html><html><head><title>Announcing Rust 1.100.0 | Rust Blog</title></head>"
        b"<body><article><h1>Announcing Rust 1.100.0</h1>"
        b"<p>The Rust team is happy to announce a new version of Rust, 1.100.0.</p></article></body></html>"
    )
    target_url = "https://blog.rust-lang.org/2026/10/15/Rust-1.100.0/"
    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, content=html_body, headers={"Content-Type": "text/html; charset=utf-8"})
    )
    real_client = httpx.Client

    def _fake_client(*args, **kwargs):
        kwargs.pop("proxy", None)
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(sources_mod, "_verify_direct_dns", lambda host: None)
    monkeypatch.setattr(sources_mod.httpx, "Client", _fake_client)

    # 1) 验证 _https_get 默认仍返回 2 元组（兼容既有调用方），with_media_type=True 返回 3 元组
    raw2, url2 = sources_mod._https_get(target_url, "text/html")
    assert raw2 == html_body and url2 == target_url
    raw3, url3, ctype3 = sources_mod._https_get(target_url, "text/html", with_media_type=True)
    assert raw3 == html_body and url3 == target_url and ctype3 == "text/html"

    # 2) 验证真实 HTTP 路由 POST /api/v1/library/import-url 回归网页、PDF、Markdown、Word (.docx)
    import io, zipfile

    md_body = b"# Rust 1.100.0 Notes\n\nComplete markdown release notes for Rust 1.100.0."
    # Minimal valid single-page PDF with extractable text
    pdf_body = (
        b"%PDF-1.4\n1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n"
        b"2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n"
        b"3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 144] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>endobj\n"
        b"4 0 obj<< /Length 44 >>stream\nBT /F1 12 Tf 10 100 Td (Rust PDF test) Tj ET\nendstream\nendobj\n"
        b"5 0 obj<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>endobj\n"
        b"xref\n0 6\n0000000000 65535 f \n0000000009 00000 n \n0000000058 00000 n \n0000000115 00000 n \n0000000241 00000 n \n0000000334 00000 n \n"
        b"trailer<< /Size 6 /Root 1 0 R >>\nstartxref\n404\n%%EOF\n"
    )
    docx_buf = io.BytesIO()
    with zipfile.ZipFile(docx_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '</Types>',
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '</Relationships>',
        )
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:p><w:r><w:t>Rust 1.100.0 Word document notes</w:t></w:r></w:p></w:body></w:document>',
        )
    docx_body = docx_buf.getvalue()

    routes = {
        target_url: (html_body, "text/html; charset=utf-8"),
        "https://blog.rust-lang.org/files/rust-1.100.0.pdf": (pdf_body, "application/pdf"),
        "https://blog.rust-lang.org/files/rust-1.100.0.md": (md_body, "text/markdown; charset=utf-8"),
        "https://blog.rust-lang.org/files/rust-1.100.0.docx": (
            docx_body,
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
    }
    multi_transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            content=routes[str(req.url)][0],
            headers={"Content-Type": routes[str(req.url)][1]},
        )
    )

    def _fake_multi_client(*args, **kwargs):
        kwargs.pop("proxy", None)
        kwargs["transport"] = multi_transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(sources_mod.httpx, "Client", _fake_multi_client)

    monkeypatch.setenv("MICA_DATA_DIR", str(tmp_path / "app_data"))
    app = create_app()
    with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000)) as client:
        _seed_storage_domain(app.state.workspace)
        for url_i, expected_suffix in [
            (target_url, ".html"),
            ("https://blog.rust-lang.org/files/rust-1.100.0.pdf", ".pdf"),
            ("https://blog.rust-lang.org/files/rust-1.100.0.md", ".md"),
            ("https://blog.rust-lang.org/files/rust-1.100.0.docx", ".docx"),
        ]:
            resp = client.post(
                "/api/v1/library/import-url",
                json={"url": url_i, "domain": "存储系统"},
            )
            assert resp.status_code == 200, f"{url_i}: {resp.text}"
            item = resp.json()["item"]
            assert item["origin_url"] == url_i
            assert item["filename"].endswith(expected_suffix)


# =============================================================================
# Bug 18: 筛选去重保留完整版本号，不把不同版本误判为重复
# =============================================================================

def test_bug18_screening_dedup_preserves_versions_and_allows_distinct_releases(
    tmp_path: Path,
) -> None:
    import json
    from datetime import datetime, timezone
    from mica.knowledge import briefing, discovery
    from tests.test_v5_1_taste_sleep_loop import _make_env, _seed_candidate

    # 1) 分词保留完整点分版本号，不丢弃首尾单数字
    toks_0 = discovery._norm_title_tokens("Announcing Rust 1.100.0")
    toks_1 = discovery._norm_title_tokens("Announcing Rust 1.100.1")
    assert "1.100.0" in toks_0 and "1.100.1" in toks_1
    assert toks_0 != toks_1
    assert "1.100.0" in briefing._title_tokens("Announcing Rust 1.100.0")

    # 2) 即使其余标题完全一致且很长，只要显式版本号不同就不得判重；同版本仍判重
    long_a = "Announcing Rust 1.100.0 with new compiler diagnostics and cargo workspace updates"
    long_b = "Announcing Rust 1.100.1 with new compiler diagnostics and cargo workspace updates"
    long_a_dup = "Announcing Rust v1.100.0 with new compiler diagnostics and cargo workspace updates"
    assert not discovery._is_duplicate_title(
        discovery._norm_title_tokens(long_a),
        discovery._extract_version_tokens(long_a),
        discovery._norm_title_tokens(long_b),
        discovery._extract_version_tokens(long_b),
        0.78,
    )
    assert discovery._is_duplicate_title(
        discovery._norm_title_tokens(long_a),
        discovery._extract_version_tokens(long_a),
        discovery._norm_title_tokens(long_a_dup),
        discovery._extract_version_tokens(long_a_dup),
        0.78,
    )

    # 3) 端到端筛选：已入选 Announcing Rust 1.100.1，新候选 Announcing Rust 1.100.0 不被去重拦截
    env = _make_env(tmp_path)
    src = env.sources.add(title="Rust Blog", url="https://blog.rust-lang.org/feed.xml", adapter="rss", domain="系统架构")
    cid_1001 = _seed_candidate(
        env, source_id=src["id"], domain="系统架构",
        title="Announcing Rust 1.100.1",
        url="https://blog.rust-lang.org/2026/10/20/Rust-1.100.1/",
        excerpt="Rust 1.100.1 release notes fixing compiler regression in borrow checker.",
    )
    cid_1000 = _seed_candidate(
        env, source_id=src["id"], domain="系统架构",
        title="Announcing Rust 1.100.0",
        url="https://blog.rust-lang.org/2026/10/15/Rust-1.100.0/",
        excerpt="Rust 1.100.0 release notes introducing new standard library APIs and compiler improvements.",
    )
    cid_1001_dup = _seed_candidate(
        env, source_id=src["id"], domain="系统架构",
        title="Announcing Rust 1.100.1",
        url="https://blog.rust-lang.org/2026/10/20/Rust-1.100.1-mirror/",
        excerpt="Rust 1.100.1 release notes mirror copy.",
    )
    now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    brief_json = json.dumps(
        {"headline": "Rust 1.100.1 发布", "summary": "修复借用检查回归", "why_it_matters": "重要安全与稳定性修复"},
        ensure_ascii=False,
    )
    with env.workspace.connection(write=True) as db:
        db.execute(
            """INSERT OR REPLACE INTO discovery_screenings(
                   candidate_id, material_revision, decision, reason, model_uid, brief_json, score_json,
                   profile_revision_id, taste_revision, screened_at
               ) VALUES(?, 1, 'selected', 'ok', '', ?, '{}', 'rev1', 1, ?)""",
            (cid_1001, brief_json, now),
        )
        db.execute("DELETE FROM discovery_screenings WHERE candidate_id IN (?, ?)", (cid_1000, cid_1001_dup))

    env.discovery.screen_due()
    with env.workspace.connection() as db:
        row_1000 = db.execute(
            "SELECT decision, reason FROM discovery_screenings WHERE candidate_id=?",
            (cid_1000,),
        ).fetchone()
        row_dup = db.execute(
            "SELECT decision, reason FROM discovery_screenings WHERE candidate_id=?",
            (cid_1001_dup,),
        ).fetchone()
    # 同版本镜像应被送模前去重拦截，不同版本 1.100.0 必须通过送模前去重（进入待模型筛选队列，而非被判重）
    assert row_dup is not None and row_dup["decision"] == "filtered" and "重复" in (row_dup["reason"] or "")
    assert row_1000 is None or "重复" not in (row_1000["reason"] or "")


def test_bug15_same_site_child_path_rejected_and_existing_snapshot_preserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pytest
    from mica.knowledge import web_capture
    from mica.knowledge.workspace import WorkspaceError
    from tests.test_v5_1_taste_sleep_loop import _make_env, _seed_candidate

    url_a = "https://docs.python.org/3/"
    url_b = "https://docs.python.org/3/library/asyncio.html"

    # 同站父子路径不能当成同一篇；同路径不同文章 ID 参数也拒绝
    assert not web_capture.same_article_url(url_a, url_b)
    assert not web_capture.same_article_url("https://docs.python.org/3/index.html", url_b)
    assert not web_capture.same_article_url("https://news.ycombinator.com/item?id=100", "https://news.ycombinator.com/item?id=200")
    # 合法跳转（尾部斜杠、www、utm、语言前缀）仍放行
    assert web_capture.same_article_url(url_a, "https://docs.python.org/3/index.html?utm_source=rss")
    assert web_capture.same_article_url(url_a, "https://docs.python.org/zh-cn/3/")

    env = _make_env(tmp_path)
    src = env.sources.add(title="Python Docs", url="https://docs.python.org/3/rss.xml", adapter="rss", domain="系统架构")
    cid_a = _seed_candidate(
        env, source_id=src["id"], domain="系统架构",
        title="Python 3 Documentation", url=url_a, excerpt="Python 3 docs home",
    )

    page_a = web_capture.Page(
        text="Python 3.13 documentation home overview " * 10,
        html=f'<!DOCTYPE html><html><head><base href="{url_a}"></head><body><h1>Python 3 Documentation</h1><p>Home A</p></body></html>',
        url=url_a,
    )
    page_b = web_capture.Page(
        text="asyncio Asynchronous I/O library reference " * 10,
        html=f'<!DOCTYPE html><html><head><base href="{url_b}"></head><body><h1>asyncio</h1><p>Subpage B</p></body></html>',
        url=url_b,
    )

    # ① A 打开后直接保存：成功且原件是 A
    monkeypatch.setattr(web_capture, "visible_opened_url", lambda: url_a)
    monkeypatch.setattr(web_capture, "capture_visible", lambda: page_a)
    saved_a = env.reading_sources.prepare("candidate", cid_a, visible=True, strict=True)
    rev_a, digest_a = env.reading_sources.html_original("candidate", cid_a)
    assert b"Home A" in env.workspace.read_object(digest_a)

    # ② 从 A 点进同站子页 B 后回到 A 点取回正文：明确 409 拒绝，原有快照 A 不变
    monkeypatch.setattr(web_capture, "capture_visible", lambda: page_b)
    with pytest.raises(WorkspaceError) as exc:
        env.reading_sources.prepare("candidate", cid_a, visible=True, strict=True)
    assert exc.value.status == 409
    rev_after, digest_after = env.reading_sources.html_original("candidate", cid_a)
    assert rev_after == rev_a and digest_after == digest_a
    assert b"Home A" in env.workspace.read_object(digest_after)
    assert saved_a.id == env.reading_sources.captured_candidate(cid_a).id


def test_bug15_redirect_chain_allows_official_redirects_and_blocks_doi_bypass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pytest
    from mica.knowledge import web_capture
    from mica.knowledge.workspace import WorkspaceError
    from tests.test_v5_1_taste_sleep_loop import _make_env, _seed_candidate

    doi_url = "https://doi.org/10.1145/3600000.3600001"
    paper_url = "https://dl.acm.org/doi/10.1145/3600000.3600001"
    unrelated_url = "https://example.com/unrelated-news"
    py_no_ext = "https://docs.python.org/3/library/asyncio"
    py_html = "https://docs.python.org/3/library/asyncio.html"
    go_old = "https://golang.org/doc/effective_go"
    go_new = "https://go.dev/doc/effective_go"

    # P1: 不再按 DOI/短链域名盲目放行无关页面
    assert not web_capture.same_article_url(doi_url, unrelated_url)
    assert not web_capture.same_article_url("https://t.co/abc123", unrelated_url)

    env = _make_env(tmp_path)
    rs = env.reading_sources

    # P1 校验：DOI 目标传入无跳转链背书的无关页面 -> 409 拒绝
    with pytest.raises(WorkspaceError) as exc_doi:
        rs._verify_captured_page(doi_url, web_capture.Page("body", f'<base href="{unrelated_url}">', url=unrelated_url))
    assert exc_doi.value.status == 409

    # P1 校验：DOI 实际落地到 dl.acm.org，用户切去无关页面 -> 409 拒绝
    with pytest.raises(WorkspaceError) as exc_doi_away:
        rs._verify_captured_page(
            doi_url,
            web_capture.Page("body", f'<base href="{unrelated_url}">', url=unrelated_url, opened_url=doi_url, resolved_url=paper_url),
        )
    assert exc_doi_away.value.status == 409

    # P2 校验：官方跳转（docs.python.org 无 .html -> .html、golang.org -> go.dev、doi.org -> dl.acm.org）经真实跳转链落地 -> 放行
    rs._verify_captured_page(py_no_ext, web_capture.Page("body", "", url=py_html, opened_url=py_no_ext, resolved_url=py_html))
    rs._verify_captured_page(go_old, web_capture.Page("body", "", url=go_new, opened_url=go_old, resolved_url=go_new))
    rs._verify_captured_page(doi_url, web_capture.Page("body", "", url=paper_url, opened_url=doi_url, resolved_url=paper_url))

    # 端到端三条验收：官方跳转可保存；随后切去别的文章被拒且不覆盖旧快照
    src = env.sources.add(title="Python Docs", url="https://docs.python.org/3/rss.xml", adapter="rss", domain="系统架构")
    cid = _seed_candidate(
        env, source_id=src["id"], domain="系统架构",
        title="asyncio", url=py_no_ext, excerpt="asyncio docs",
    )
    page_ok = web_capture.Page(
        text="asyncio official documentation content " * 10,
        html=f'<!DOCTYPE html><html><head><base href="{py_html}"></head><body><h1>asyncio</h1><p>Official</p></body></html>',
        url=py_html, opened_url=py_no_ext, resolved_url=py_html,
    )
    monkeypatch.setattr(web_capture, "visible_opened_url", lambda: py_no_ext)
    monkeypatch.setattr(web_capture, "capture_visible", lambda: page_ok)
    saved = rs.prepare("candidate", cid, visible=True, strict=True)
    rev1, digest1 = rs.html_original("candidate", cid)
    assert b"Official" in env.workspace.read_object(digest1)

    # 切去别的页面（os.html）再保存 -> 409 拒绝且旧快照不变
    other_url = "https://docs.python.org/3/library/os.html"
    page_other = web_capture.Page(
        text="os module documentation " * 10,
        html=f'<!DOCTYPE html><html><head><base href="{other_url}"></head><body><h1>os</h1><p>Other</p></body></html>',
        url=other_url, opened_url=py_no_ext, resolved_url=py_html,
    )
    monkeypatch.setattr(web_capture, "capture_visible", lambda: page_other)
    with pytest.raises(WorkspaceError) as exc_other:
        rs.prepare("candidate", cid, visible=True, strict=True)
    assert exc_other.value.status == 409
    rev2, digest2 = rs.html_original("candidate", cid)
    assert rev2 == rev1 and digest2 == digest1 and saved.id == rs.captured_candidate(cid).id
