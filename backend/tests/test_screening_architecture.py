"""v3.2 采集与筛选底座重构验收套件：老用户零退化 + 跨 4 学科 Golden Benchmark + 睡梦联动 + 零硬编码守卫。"""

from __future__ import annotations

from pathlib import Path

from mica.knowledge.adapters import (
    CI_BUILD_TAG_REASON,
    get_adapter_cap,
    is_primary_source,
    run_pre_filter,
    supplemental_adapter_names,
)
from mica.knowledge.domain_policy import (
    DEFAULT_DOMAIN_POLICY,
    merge_policy_dicts,
    normalize_domain_policy,
    policy_for,
)
from mica.knowledge.screening_rules import (
    L1_UNMATCHED_TOPIC_REASON,
    empirical_l1_admission_score,
    evaluate_l1_verdict,
    evaluate_l2_verdict,
)
from mica.knowledge.sleep_tuning import SleepTuningService
from mica.packs.catalog import domain_policy_baseline


def test_old_user_zero_regression_inherits_catalog_baseline_and_preserves_partial_saves():
    """老用户升级零迁移：旧 overrides 无新字段时自动从目录继承芯片/AI 同义词与实证单位，部分保存绝不擦除。"""
    legacy_record = {
        "value": {
            "high_keywords": ["CPO", "SerDes", "RDMA", "交换芯片"],
            "exclude_keywords": [],
            "prompts": {"digest_filter": "聚焦实测"},
            "policy": {
                "positive_gate_mode": "broad_sources",
                "min_relevance": 3.0,
                "min_depth": 2,
            },
        },
        "overrides": {
            "网络与互连": {
                "policy": {"min_relevance": 3.5},
            },
        },
    }
    eff = policy_for(legacy_record, "网络与互连")
    pol = eff["policy"]
    assert pol["min_relevance"] == 3.5  # 老用户手工阈值绝对优先
    assert "cpo" in pol["term_synonyms"]  # 自动从 cs_ai.toml Layer 1 继承
    assert "serdes" in pol["term_synonyms"]
    assert pol["empirical_hints"]["quant_patterns"]
    assert "benchmark" in pol["empirical_hints"]["cues"]

    # 用同义词命中正向门禁（老用户写 "CPO"，文章写 "Co-Packaged Optics"）
    row = {
        "title": "New Co-Packaged Optics optical engine study",
        "excerpt": "Detailed link budget measurement for datacenter switches.",
        "domain": "网络与互连",
        "adapter": "rss",
        "url": "https://example.org/post/1",
    }
    verdict, _ = evaluate_l1_verdict(row, eff)
    assert verdict is None

    # 嵌套字典 1 层合并：只覆写 pseudo_evidence 不擦除 depth_scale
    merged = merge_policy_dicts(
        pol,
        {"evidence_rubric": {"pseudo_evidence": "自定义伪实证规则"}},
        explicit_override=True,
    )
    assert merged["evidence_rubric"]["pseudo_evidence"] == "自定义伪实证规则"
    assert merged["evidence_rubric"]["depth_scale"] == pol["evidence_rubric"]["depth_scale"]

    # 前端/睡梦部分提交保底：省略高级字段时 fallback 完整保留
    saved = normalize_domain_policy({"min_relevance": 3.2}, fallback=pol)
    assert saved["min_relevance"] == 3.2
    assert saved["term_synonyms"] == pol["term_synonyms"]
    assert saved["evidence_rubric"] == pol["evidence_rubric"]
    assert saved["empirical_hints"] == pol["empirical_hints"]


def test_cross_domain_golden_benchmark_zero_false_positives():
    """跨 4 学科防误杀基准：财经财报、权威周刊、法律无 metrics 深度解析、locked/primary 源均 0 误杀。"""
    # 1. 财经/A股域：stock price / dividend / earnings call / 股价涨跌 不再被全局误杀
    fin_cfg = policy_for({"value": {"high_keywords": ["财报", "股息", "ROE", "earnings call"], "exclude_keywords": [], "policy": DEFAULT_DOMAIN_POLICY}}, "A股与国内资本市场")
    for title, excerpt in (
        ("Q4 Earnings Call Transcript: 宁德时代毛利率与现金流分析", "管理层披露股息分红率提升与 ROE 变化。"),
        ("银行板块股价涨跌与高股息策略回测", "近五年 dividend yield 与市净率对比。"),
    ):
        v, _ = evaluate_l1_verdict(
            {"title": title, "excerpt": excerpt, "domain": "A股与国内资本市场", "adapter": "rss", "url": "https://stcn.com/a/1"},
            fin_cfg,
        )
        assert v is None, f"Finance article falsely blocked: {title} -> {v}"

    # 2. 权威周刊源 (tier=authority)：标题含 周报/Weekly 不被 L1 硬拦截
    ai_cfg = policy_for({"value": {"high_keywords": ["LLM", "KV Cache", "推理", "架构"], "exclude_keywords": [], "policy": DEFAULT_DOMAIN_POLICY}}, "大模型与推理系统")
    for title in ("科技爱好者周刊（第 340 期）：大模型推理架构演进", "LWN Weekly Edition: Linux kernel scheduling for LLM workloads"):
        v, _ = evaluate_l1_verdict(
            {
                "title": title,
                "excerpt": "深入拆解推理调度与 KV Cache 内存管理。",
                "domain": "大模型与推理系统",
                "adapter": "rss",
                "url": "https://lwn.net/Articles/1",
                "source_config_json": '{"tier": "authority"}',
            },
            ai_cfg,
        )
        assert v is None, f"Authority weekly falsely blocked: {title} -> {v}"

    # 3. 法律/政策域：无量化 metrics 但有 core_result/key_points 的二手深度解析不被 l2.shallow_secondary 误杀
    law_pol = policy_for({"value": {"policy": DEFAULT_DOMAIN_POLICY}}, "中国法律与司法实务")["policy"]
    l2_ok = evaluate_l2_verdict(
        {
            "evidence_level": "secondary",
            "depth": 2,
            "relevance": 3.2,
            "signal_type": "deep_dive",
            "metrics": [],
            "core_result": "最高法明确公司法司法解释关于股东出资加速到期的适用边界。",
            "key_points": ["依据公司法第五十四条规定，公司不能清偿到期债务时债权人可主张提前缴纳出资。"],
        },
        law_pol,
    )
    assert l2_ok is None

    # 4. locked=1 与 primary 源豁免 /pricing /events 路径黑名单
    for extra in ({"locked": True, "adapter": "rss"}, {"adapter": "academic_arxiv"}):
        v, _ = evaluate_l1_verdict(
            {
                "title": "KV Cache quantization benchmark",
                "excerpt": "Detailed throughput analysis.",
                "domain": "大模型与推理系统",
                "url": "https://example.org/events/2026-workshop",
                **extra,
            },
            ai_cfg,
        )
        assert v is None


def test_deterministic_noise_blocking_and_four_domain_empirical_admission():
    """0-Token 确定性垃圾 100% 拦截 + L2 空洞二手拦截 + 4 学科一手实证 100% 触发加分。"""
    ai_cfg = policy_for({"value": {"high_keywords": ["LLM", "KV Cache", "推理", "算子"], "exclude_keywords": [], "policy": DEFAULT_DOMAIN_POLICY}}, "大模型与推理系统")

    # 1. 确定性域名/路径/商业软文 100% 在 L1 拦截
    for url, title, expected_rule in (
        ("https://www.prnewswire.com/news-releases/ai-hype.html", "LLM platform launch", "l1.blocked_domain_path"),
        ("https://blog.example.com/careers/ml-engineer", "LLM inference role", "l1.blocked_domain_path"),
        ("https://blog.example.com/pricing/", "LLM API tiers", "l1.blocked_domain_path"),
        ("https://news.example.com/post/99", "Sponsored: Best LLM tool in 2026", "l1.universal_spam"),
    ):
        v, _ = evaluate_l1_verdict(
            {"title": title, "excerpt": "LLM inference details.", "domain": "大模型与推理系统", "adapter": "rss", "url": url},
            ai_cfg,
        )
        assert v is not None and v.rule_id == expected_rule, f"Expected {expected_rule} for {url}/{title}, got {v}"

    # 2. 空洞二手浅层内容（无 core_result 且无 key_points）被 l2.shallow_secondary 拦截
    l2_bad = evaluate_l2_verdict(
        {
            "evidence_level": "secondary",
            "depth": 2,
            "relevance": 3.1,
            "signal_type": "trend",
            "metrics": [],
            "core_result": "",
            "key_points": [],
        },
        ai_cfg["policy"],
    )
    assert l2_bad is not None and l2_bad.rule_id == "l2.shallow_secondary"

    # 3. 跨 4 学科缺词实证放行全部 >= 3
    samples = [
        ("网络与互连", "224G optical link measured BER", "Measured 112 Gbps per lane at 2.1 pJ/bit with 18% lower latency benchmark."),
        ("A股与国内资本市场", "龙头公司年报盈利质量复盘", "报告期营收 320.5 亿元，同比增长 18.5%，ROE 提升 2.3 个百分点。"),
        ("中国法律与司法实务", "最高人民法院司法解释适用研究", "依据民法典第584条与指导性案例裁判要旨，涉案标的 500 万元，支持率达 72%。"),
        ("国内政策与产业动态", "工信部印发算力基础设施行动计划", "提出到 2027 年产业规模突破 1.2 万亿元，较上年增长 25%，配套实施意见落地。"),
    ]
    for domain, title, excerpt in samples:
        pol = domain_policy_baseline(domain)
        sc = empirical_l1_admission_score({"title": title, "excerpt": excerpt, "adapter": "rss"}, policy=pol)
        assert sc >= 3, f"Empirical admission failed for {domain}: score={sc}"


def test_sleep_tuning_domain_aware_query_rewrite_and_adapter_ssot():
    """睡梦调优按学科注入 empirical_hints.cues，不再对法律/财经硬塞 benchmark OR evaluation。"""
    svc = SleepTuningService.__new__(SleepTuningService)
    # 仅验证 _local_query_rewrite 拼词逻辑（mock _build_query_rewrite 返回最终 query）
    captured: list[tuple[str, str]] = []
    svc._build_query_rewrite = lambda snap, item, new_q, reason, origin="local": (captured.append((item["source"]["domain"], new_q)) or {"new_query": new_q})  # type: ignore[method-assign]

    snap = {"window_days": 7, "policy_record": {"value": {"policy": DEFAULT_DOMAIN_POLICY}, "overrides": {}}}
    for dom, adapter, old_q, must_have, must_not in (
        ("A股与国内资本市场", "tavily_search", "A股 银行 业绩", "ROE", "benchmark"),
        ("中国法律与司法实务", "tavily_search", "公司法 股东出资", "司法解释", "benchmark"),
        ("大模型与推理系统", "academic_arxiv", "ti:transformer", "benchmark", "ROE"),
    ):
        item = {
            "source": {"id": f"s-{dom}", "domain": dom, "adapter": adapter, "current_query": old_q},
            "diagnosis": "too_shallow",
            "stats": {"filter_rate": 0.6},
        }
        res = svc._local_query_rewrite(snap, item)
        assert res is not None
        assert must_have in res["new_query"], f"{dom}: expected {must_have} in {res['new_query']}"
        assert must_not not in res["new_query"], f"{dom}: unexpected {must_not} in {res['new_query']}"

    # 适配器 SSOT 断言
    assert is_primary_source("academic_arxiv")
    assert not is_primary_source("rss")
    assert get_adapter_cap("tavily_search").uses_search_budget
    assert get_adapter_cap("git_releases").default_signal_type == "breaking_change"
    assert "tavily_search" in supplemental_adapter_names(include_search=True)
    assert "tavily_search" not in supplemental_adapter_names(include_search=False)
    assert run_pre_filter("git_releases", "https://github.com/org/repo/releases/tag/ciflow/1234", "") == CI_BUILD_TAG_REASON


def test_zero_industry_hardcoding_in_core_screening_and_sleep_modules():
    """静态防回流守卫：核心筛选与睡梦调优源码中严禁再次出现特定行业词或全局财经拦截词。"""
    root = Path(__file__).resolve().parents[1] / "mica" / "knowledge"
    forbidden = ("448g-serdes", "co-packaged optics", "benchmark OR evaluation", "股价涨跌", "股票行情")
    for fname in ("screening_rules.py", "intelligence.py", "sleep_tuning.py", "sleep_review.py"):
        text = (root / fname).read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"Forbidden domain hardcoding {token!r} found in {fname}"


def test_malformed_inputs_and_concurrency_resilience():
    """畸形 URL、非法/超长正则与 8 线程并发压测不崩溃、无越界。"""
    import concurrent.futures

    evil = normalize_domain_policy({
        "blocked_domains": ["https://www.Evil.COM/foo", "http://[::1", "badhost"],
        "empirical_hints": {"quant_patterns": ["[unclosed", "x" * 200, r"\d+\s*%"], "cues": [f"c{i}" for i in range(60)]},
        "min_excerpt_chars": 999999,
    })
    assert evil["blocked_domains"] == ["evil.com"]
    assert evil["empirical_hints"]["quant_patterns"] == [r"\d+\s*%"]
    assert len(evil["empirical_hints"]["cues"]) == 30
    assert evil["min_excerpt_chars"] == 500

    cfg = policy_for({"value": {"policy": DEFAULT_DOMAIN_POLICY}}, "大模型与推理系统")
    for bad_url in ("", "http://[::1", "javascript:void(0)", "not a url", "https://中文.域名/pricing/测试"):
        evaluate_l1_verdict({"title": "LLM benchmark", "excerpt": "test", "domain": "大模型与推理系统", "adapter": "rss", "url": bad_url}, cfg)

    domains = ("大模型与推理系统", "网络与互连", "A股与国内资本市场", "中国法律与司法实务")
    rec = {"value": {"high_keywords": ["LLM", "CPO", "ROE", "司法解释"], "policy": DEFAULT_DOMAIN_POLICY}, "overrides": {}}

    def _work(tid: int) -> int:
        for i in range(200):
            d = domains[(tid + i) % 4]
            c = policy_for(rec, d)
            evaluate_l1_verdict({"title": "test", "excerpt": "test", "domain": d, "adapter": "rss", "url": "https://example.org/1"}, c)
        return 200

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        assert sum(ex.map(_work, range(8))) == 1600


def test_fake_ip_tun_allows_rfc2544_and_rfc5180_only():
    """Clash/mihomo TUN fake-ip 放行 IPv4 198.18.0.0/15 与 IPv6 2001:2::/48，严禁放行私网/回环/ULA。"""
    from mica.knowledge.sources import _is_fake_ip_tun, _public_address

    for allowed in ("198.18.0.48", "198.19.255.254", "2001:2::30", "2001:2::1", "2001:2:0:ffff::1"):
        assert _is_fake_ip_tun(allowed), f"should allow fake-ip {allowed}"

    for blocked in (
        "127.0.0.1",
        "::1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.1.1",
        "fe80::1",
        "fc00::1",
        "fd12:3456::1",
        "2001:2::30%en0",
        "2001:db8::1",
        "not-an-ip",
    ):
        assert not _is_fake_ip_tun(blocked), f"must reject {blocked}"
        if blocked != "not-an-ip" and "%" not in blocked:
            assert not _public_address(blocked), f"must not be public {blocked}"
