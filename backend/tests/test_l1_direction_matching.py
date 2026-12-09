"""方向匹配与 L1/L2 准入回归。"""
import json
from dataclasses import asdict
from types import SimpleNamespace

import pytest

from mica.knowledge.discovery import DiscoveryService
from mica.knowledge.discovery_preferences import assess_candidate
from mica.knowledge.intelligence import evaluate_l1_noise, preprocess_batch

POLICY = {
    "exclude_keywords": ["游戏显卡", "娱乐八卦", "促销活动"],
    "high_keywords": ["SerDes", "224G", "448G", "CPO", "Tomahawk"],
    "policy": {"positive_gate_mode": "broad_sources", "min_depth": 2},
}
PROFILE = {"discovery_directions": [{
    "id": "dc-switch", "domain": "网络与互连", "name": "数据中心交换实现",
    "terms": ["data center networks", "datacenter network", "congestion control", "RDMA",
              "programmable switches", "switch pipeline", "switch buffer", "packet scheduling",
              "fabric", "lossless ethernet", "Scale-Up", "数据中心交换"],
    "avoid_terms": [], "depth": "inherit", "evidence": "any", "examples": [],
}]}
P4_TITLE = "On Temporal Verification of Stateful P4 Programs"
P4_EXCERPT = "Formal verification for stateful P4 programs offloading network states on packet-processing hardware."


def _row(title: str, excerpt: str) -> dict:
    return {"title": title, "excerpt": excerpt, "url": "https://example.org/r",
            "domain": "网络与互连", "adapter": "web", "id": "fixture", "material_revision": 1}


def _fit(title: str, excerpt: str):
    return assess_candidate(_row(title, excerpt), PROFILE)


def _l1_reason(title: str, excerpt: str) -> str | None:
    reason, _ = evaluate_l1_noise(_row(title, excerpt), POLICY, discovery_profile=PROFILE)
    return reason


# ── 最小五例（同验收包原断言）：对口放行、显式命中、缩写歧义、营销噪音、无关近邻 ──
def test_explicit_terms_are_priority():
    fit = _fit("RDMA congestion control with shared switch buffer measurements",
               "A controlled technical comparison of RDMA queue settings on Ethernet forwarding hardware.")
    assert (fit.status, fit.direction_id) == ("priority", "dc-switch")


def test_p4_alias_enters_review():
    fit = _fit("On Temporal Verification of Stateful P4 Programs",
               "A method to formally check network properties spanning multiple packets in stateful P4 programs for forwarding devices.")
    assert (fit.status, fit.direction_id) == ("review", "dc-switch")
    assert "候选待确认" in fit.reason


def test_p4_alias_passes_l1_gate():
    assert _l1_reason(P4_TITLE, P4_EXCERPT) is None


def test_p4_photo_contest_stays_blocked():
    title = "P4 introduces a monthly creative photography challenge"
    excerpt = "The P4 community introduces an abstract photo composition contest and scoring rubric."
    assert _fit(title, excerpt).direction_id == ""
    assert _l1_reason(title, excerpt)


def test_p4_webinar_blocked_by_noise():
    reason = _l1_reason("Register now for a free P4 webinar",
                        "A promotional registration announcement without technical evidence.")
    assert reason and "噪音" in reason


def test_irrelevant_neighbor_stays_blocked():
    assert _l1_reason("Mobile cloud gaming advances visual encoder quality",
                      "A mobile video encoder comparison with rendering metrics and visual quality results.")


def test_derived_scheduler_form_matches():
    assert _fit("Ranking flows with a fast packet scheduler",
                "A fast approximate rank assignment for high-speed queues.").direction_id == "dc-switch"


def test_regular_plural_form_matches():
    assert _fit("Programmable switch pipelines for consistent hashing",
                "Hash table placement across stages with bounded memory.").direction_id == "dc-switch"


@pytest.mark.parametrize("title,excerpt,weak", [
    ("Empower Programmable Pipeline for Advanced Stateful Packet Processing", "Stateful packet processing on a programmable pipeline.", True),
    ("Unlocking ECMP Programmability for Precise Traffic Control", "Network switch programmability enables flexible traffic control.", True),
    ("State-Compute Replication: Parallelizing High-Speed Stateful Packet Processing", "Stateful packet processing replicated across network switches.", True),
    ("Scaling IP lookup to large databases", "Line-rate lookup on Intel Tofino and similar memory chips.", False),
    ("Unlocking precise traffic control", "Flows spread across ECMP next-hop groups.", False),
    ("Efficient topologies for collective communication", "Direct-connect designs trade degree for latency.", False),
    ("Portable programs across NIC generations", "Porting programs across SmartNIC vendors is costly.", False),
    ("Parallelizing high-speed packet work", "Stateful packet processing scaled across CPU cores.", False),
    ("Benchmarking DPU accelerators", "The compiler speeds up image classification on an FPGA.", False),
    ("Scaling cloud applications", "The runtime scales up applications by migrating threads.", False),
    ("P4s program verification", "Formal verification of programs on data plane processors.", False),
])
def test_related_evidence_is_contextual_and_never_confirms(title, excerpt, weak):
    reason, fit = evaluate_l1_noise(_row(title, excerpt), POLICY, discovery_profile=PROFILE)
    assert (reason is None) is weak
    assert fit.weak_match is weak
    assert fit.status == ("review" if weak else "unchanged")
    assert fit.confirmed_direction_id == ""


# ── 禁用裸词钉：对照样本零碰撞的边界（裸 data center / topology 会误放近邻）──
def test_bare_datacenter_and_topology_do_not_admit():
    assert _fit("Backpressure mitigation for multi-tier applications",
                "Retry storms across data centers degrade tail latency.").direction_id == ""
    assert _fit("Caching in microservice graphs",
                "Service topology informs placement and invalidation.").direction_id == ""


def test_single_context_word_insufficient():
    assert _fit("P4 verification toolchain release",
                "Release notes for the new toolchain.").direction_id == ""


def test_equivalent_forms_use_normalized_term_keys():
    direction, = PROFILE["discovery_directions"]
    profile = {"discovery_directions": [{**direction, "terms": ["PROGRAMMABLE_SWITCHES"]}]}
    fit = assess_candidate(_row("A programmable switch", "The design shares memory across stages."), profile)
    assert fit.confirmed_direction_id == "dc-switch"
    assert "等价词形" in fit.reason


def test_explicit_dpu_stays_literal_in_an_ai_accelerator_direction():
    direction, = PROFILE["discovery_directions"]
    profile = {"discovery_directions": [{**direction, "domain": "AI 工程学", "terms": ["DPU"]}]}
    row = {**_row("Benchmarking DPU accelerators", "The compiler speeds up image classification."), "domain": "AI 工程学"}
    assert assess_candidate(row, profile).confirmed_direction_id == direction["id"]
    row = {**row, "title": "Scaling IP lookup to large databases", "excerpt": "Line-rate lookup on Intel Tofino."}
    assert assess_candidate(row, profile).status == "unchanged"


def test_multiple_weak_directions_admit_without_assigning_one():
    direction, = PROFILE["discovery_directions"]
    profile = {"discovery_directions": [direction, {**direction, "id": "pipeline"}]}
    reason, fit = evaluate_l1_noise(_row(P4_TITLE, P4_EXCERPT), POLICY, discovery_profile=profile)
    assert (reason, fit.status, fit.weak_match, fit.direction_id) == (None, "review", True, "")


def test_manual_exclusion_has_priority_over_a_weak_match():
    context = {"hard_suppressions": [{"manual": True, "term": "P4"}]}
    reason, fit = evaluate_l1_noise(_row(P4_TITLE, P4_EXCERPT), POLICY, taste_context=context, discovery_profile=PROFILE)
    assert fit.weak_match and reason and "手动概念排除" in reason


@pytest.mark.parametrize("title,confirmed", [(P4_TITLE, False), ("RDMA queue measurements", True)])
def test_weak_fit_uses_domain_depth_in_screening_and_rejudgment(title, confirmed):
    row = _row(title, P4_EXCERPT)
    profile = {**PROFILE, "depth": "expert"}
    domain = row["domain"]
    context = {"direction_depths": {"dc-switch": 3}, "domain_depths": {domain: 2},
               "learned_concepts": {(domain, "dc-switch"): ["rdma"]}}
    sent = []

    def reply(**request):
        item, = json.loads(request["messages"][0]["content"])
        sent.append(item)
        return {"reply": json.dumps([{"index": item["index"], "keep": True, "reason": "Relevant mechanism",
                                      "title": "Packet state checks", "summary": "The method checks state between packets.",
                                      "relevance": 4.0, "depth": 1, "evidence_level": "primary", "signal_type": "deep_dive"}])}

    models = SimpleNamespace(get_model_pool=dict, invoke_pool_model=reply)
    assert assess_candidate(row, profile).status == "review"
    entry, = preprocess_batch(models, [row], POLICY, "stub", "source", taste_context=context, discovery_profile=profile)
    item, = sent
    assert bool(item.get("matches_confirmed_focus")) is confirmed
    assert item["depth_floor"] == (3 if confirmed else 2)
    assert bool(item.get("learned_concepts")) is confirmed
    expected = "selected" if confirmed else "filtered"
    assert entry.decision == expected and entry.brief is not None

    previous = {**row, "decision": "selected", "reason": "", "brief_json": json.dumps(asdict(entry.brief)),
                "score_json": None, "profile_revision_id": None, "taste_revision": None}
    db = SimpleNamespace(execute=lambda *_args: None)
    assert DiscoveryService._rejudge_brief(db, previous, POLICY, {"profile": profile}, context)[0] == expected


def test_compositional_weak_match_generalizes_without_domain_hardcoding():
    swe_profile = {"discovery_directions": [{
        "id": "swe", "domain": "AI 工程学", "name": "AI 研发智能体评测",
        "terms": ["software engineering agents", "coding agents", "agent harness",
                  "SWE-bench", "repository-level", "test generation", "agent evaluation"],
        "avoid_terms": [], "depth": "inherit", "evidence": "any", "examples": [],
    }]}
    row_ok = {**_row(
        "Terminal-Bench: Benchmarking Agents on Hard, Realistic Tasks in Command Line Interfaces",
        "We evaluate autonomous agents with a reproducible test harness across realistic tasks.",
    ), "domain": "AI 工程学"}
    fit_ok = assess_candidate(row_ok, swe_profile)
    assert (fit_ok.status, fit_ok.direction_id, fit_ok.weak_match) == ("review", "swe", True)

    row_off = {**_row(
        "GPQA: A Graduate-Level Google-Proof Q&A Benchmark",
        "A challenging dataset of multiple-choice questions written by domain experts in biology, physics, and chemistry.",
    ), "domain": "AI 工程学"}
    assert assess_candidate(row_off, swe_profile).direction_id == ""

    # 离线视频控制/传输不应被网络交换方向弱匹配误放
    assert _fit(
        "Mowgli: Passively Learned Rate Control for Real-Time Video",
        "Rate control algorithms match dynamic network characteristics for video conferencing quality.",
    ).direction_id == ""
    assert _fit(
        "GRACE: Loss-Resilient Real-Time Video through Neural Codecs",
        "In real-time video communication, retransmitting lost packets over high-latency networks is not viable.",
    ).direction_id == ""


def test_zero_hardcoding_generalizes_across_bio_db_zh_and_short_codes():
    from mica.knowledge.discovery_preferences import sleep_evidence_admission

    def _prof(domain: str, terms: list[str]) -> dict:
        return {"discovery_directions": [{
            "id": "d1", "domain": domain, "name": domain,
            "terms": terms, "avoid_terms": [], "depth": "inherit", "evidence": "any", "examples": [],
        }]}

    # 1. 数据库与存储（组合弱匹配 + 负例拦截）
    db_prof = _prof("数据库与存储", ["LSM-tree", "compaction overhead", "write amplification", "NVMe SSD", "key-value store", "index compression"])
    db_ok = assess_candidate({**_row("Reducing Write Overhead via Learned Compaction in Storage",
                                     "We lower amplification across NVMe key-value storage engines."), "domain": "数据库与存储"}, db_prof)
    assert (db_ok.status, db_ok.weak_match) == ("review", True)
    db_off = assess_candidate({**_row("Soil Compaction and Water Retention in Agricultural Fields",
                                      "Heavy machinery increases topsoil compaction and reduces crop yield."), "domain": "数据库与存储"}, db_prof)
    assert db_off.direction_id == "" and not db_off.weak_match

    # 2. 计算生物（字面/弱匹配放行 + 跨义词拦截）
    bio_prof = _prof("计算生物", ["protein folding", "molecular docking", "binding affinity", "de novo protein design"])
    bio_off = assess_candidate({**_row("Ship Docking Scheduling at Container Ports",
                                       "Optimizing berth allocation and vessel docking turnaround times."), "domain": "计算生物"}, bio_prof)
    assert bio_off.direction_id == "" and not bio_off.weak_match

    # 3. 中文画像（具身智能）
    zh_prof = _prof("具身智能", ["具身智能", "机械臂抓取", "视觉语言动作", "端到端控制", "灵巧手操作"])
    zh_ok = assess_candidate({**_row("基于视觉语言模型的灵巧手多指抓取策略",
                                     "本文提出一种面向复杂物体的机械臂端到端抓取与操作方法。"), "domain": "具身智能"}, zh_prof)
    assert (zh_ok.status, zh_ok.weak_match) == ("review", True)
    zh_off = assess_candidate({**_row("大语言模型在智能客服中的多轮对话评估",
                                      "对比多个通用语言模型在客服问答场景的准确率。"), "domain": "具身智能"}, zh_prof)
    assert zh_off.direction_id == "" and not zh_off.weak_match

    # 4. 非网络领域短字母数字代号（V8 / L2）防歧义
    v8_prof = _prof("编译器与运行时", ["V8", "JavaScript engine", "JIT compiler", "garbage collection", "bytecode interpreter"])
    assert assess_candidate({**_row("2026 Ford Mustang V8 Engine Exhaust Review",
                                    "The naturally aspirated V8 delivers 500 horsepower on the track."), "domain": "编译器与运行时"}, v8_prof).direction_id == ""
    l2_prof = _prof("区块链扩容", ["L2", "zero-knowledge rollup", "validity proof", "sequencer", "state transition"])
    assert assess_candidate({**_row("L2 Language Acquisition in Bilingual Children",
                                    "Second-language (L2) vocabulary growth in early childhood education."), "domain": "区块链扩容"}, l2_prof).direction_id == ""

    # 5. 跨领域睡梦方向门：数据库抽象约束放行、纯指标拦截、多复合词画像下孤立单词拦截
    db_sleep = _prof("数据库与存储", ["compaction", "write amplification"])
    fit_silk = assess_candidate({**_row("Silk: Preventing Latency Spikes in Log-Structured Merge Key-Value Stores",
                                        "Background compaction creates severe I/O bottlenecks. We design a scheduler that prevents compaction interference while cutting p99 latency by 3.2x compared to RocksDB."), "domain": "数据库与存储"}, db_sleep)
    ok_silk, _, ev_silk = sleep_evidence_admission(
        fit_silk,
        title="Silk: Preventing Latency Spikes in Log-Structured Merge Key-Value Stores",
        excerpt="Background compaction creates severe I/O bottlenecks. We design a scheduler that prevents compaction interference while cutting p99 latency by 3.2x compared to RocksDB.",
        quotes=("cutting p99 latency by 3.2x compared to RocksDB",), metrics=("3.2x",),
    )
    assert ok_silk and "compaction" in ev_silk.casefold()

    fit_graph = assess_candidate({**_row("Fast Graph Partitioning for Social Analytics",
                                         "We propose a streaming vertex-cut partitioner. Our evaluation shows it reduces write amplification by 18% compared to Metis."), "domain": "数据库与存储"}, db_sleep)
    ok_graph, _, _ = sleep_evidence_admission(
        fit_graph,
        title="Fast Graph Partitioning for Social Analytics",
        excerpt="We propose a streaming vertex-cut partitioner. Our evaluation shows it reduces write amplification by 18% compared to Metis.",
        quotes=("Our evaluation shows it reduces write amplification by 18% compared to Metis.",),
        metrics=("write amplification 18%",),
    )
    assert not ok_graph


def test_redteam_excerpt_splitting_comparison_targets_and_concept_plurals():
    from mica.knowledge.source_excerpt import split_sentences, is_complete_quote, grounded_criterion_matches
    from mica.knowledge.taste import normalize_concept

    s1 = "Our method achieves 82% accuracy w.r.t. baseline (vs. 65% in Fig. 3 and Tab. 2, resp.). Next sentence."
    parts = split_sentences(s1)
    assert len(parts) == 2 and "82%" in parts[0] and "65%" in parts[0]

    assert not is_complete_quote("CoverUp achieves 80% coverage vs.")
    assert not is_complete_quote("Our system reduces p99 latency by 40% compared to RocksDB and")
    assert not is_complete_quote("Our system reduces p99 latency by 40% (vs. 12% in")

    for q in (
        "CoverUp achieves 80% (vs. 47%).",
        "Silk achieves 3.2x lower p99 latency than RocksDB.",
        "Our model outperforms BERT by 12.4% on F1.",
        "Our kernel delivers 2.4x speedup over PyTorch.",
        "相比传统方案，本系统将尾延迟降低 45%，吞吐提升 2.3 倍。",
    ):
        assert grounded_criterion_matches("quantitative_comparison", q, ("comparison_target",)), q

    assert normalize_concept("switches") == "switch"
    assert normalize_concept("queries") == "query"
    assert normalize_concept("caches") == "cache"
    assert normalize_concept("lossless") == "lossless"
    assert normalize_concept("kv_cache") == "kv-cache"
    assert normalize_concept("series") == "series"
    assert normalize_concept("species") == "species"
    assert normalize_concept("lens") == "lens"
    assert normalize_concept("news") == "news"
    assert normalize_concept("optics") == "optics"
    assert not is_complete_quote("CoverUp achieves 80% coverage compared to CodaMosa...")
    assert not is_complete_quote("CoverUp achieves 80% coverage compared to CodaMosa…")
    assert not is_complete_quote('The paper states "we reduce latency by 40% compared to baseline')
    assert not is_complete_quote("Our method improves F1 by 12% compared to BERT using")
    assert not grounded_criterion_matches("quantitative_comparison", "Our approach promises to reduce latency by 50% compared to existing systems.")
    assert not grounded_criterion_matches("quantitative_comparison", "Our model might outperform GPT-4 by 10% on this benchmark.")


def test_chinese_equivalent_comparison_phrasings_and_bilingual_aliases():
    from mica.knowledge.discovery_preferences import normalize_directions, sleep_evidence_admission
    from mica.knowledge.source_excerpt import evidence_conditions, grounded_criterion_matches

    # 1. 中文等义对照句式一致性（键值存储、多语种语音识别、模型推理服务）
    equivalent_quotes = [
        "相比 RocksDB，SpanDB 将尾延迟降低 45%。",
        "与 RocksDB 相比，SpanDB 将尾延迟降低 45%。",
        "和 RocksDB 相比，SpanDB 将尾延迟降低 45%。",
        "较 RocksDB，SpanDB 将尾延迟降低 45%。",
        "SpanDB 比 RocksDB 的尾延迟降低 45%。",
        "与 RocksDB 相比，SpanDB 吞吐提升 2.3 倍。",
        "与 Whisper 相比，本模型词错误率下降 18%。",
        "相较于 vLLM，本系统吞吐提升 1.8 倍。",
        "本系统比 vLLM 提速 2.1 倍。",
        "在长上下文负载下，与 vLLM 相比，首字延迟缩短 35%。",
        "与 RocksDB 相比，吞吐翻了 2.3 倍。",
        "在临床试验中，相比对照组，副作用发生率下降 32%。",
    ]
    for q in equivalent_quotes:
        assert grounded_criterion_matches("quantitative_comparison", q, ("comparison_target",)), (
            f"failed on: {q} | conds={evidence_conditions(q)}"
        )
    assert "evaluation_scope" in evidence_conditions("在长上下文负载下，与 vLLM 相比，首字延迟缩短 35%。")

    # 非对照「比如/比例」与展望句「计划将」必须被拦下
    assert not grounded_criterion_matches("quantitative_comparison", "本文比如采用 50% 的样本比例进行分析。")
    assert not grounded_criterion_matches("quantitative_comparison", "计划将延迟降低 40%，与 RocksDB 相比具有潜力。")

    # 2. 画像可编辑双语 aliases：中文主词 + 英文别名，跨领域隔离且仍严格走原文证据门
    dirs = normalize_directions(
        [{
            "id": "kv", "domain": "存储系统", "name": "键值存储",
            "terms": ["键值存储", "混合存储引擎"],
            "aliases": ["KV store", "LSM-tree"],
            "avoid_terms": [], "depth": "inherit", "evidence": "any", "examples": [],
        }],
        ["存储系统"],
        "",
    )
    assert dirs[0]["aliases"] == ["KV store", "LSM-tree"]
    prof = {"discovery_directions": dirs}

    spandb = {**_row(
        "SpanDB: A Fast, Cost-Effective LSM-tree Based KV Store on Hybrid Storage",
        "We design SpanDB, a high-speed LSM-tree KV store that reduces tail latency by 45% compared to RocksDB.",
    ), "domain": "存储系统"}
    fit_ok = assess_candidate(spandb, prof)
    assert fit_ok.confirmed_direction_id == "kv" and "别名命中" in fit_ok.reason
    ok_sleep, _, ev_sleep = sleep_evidence_admission(
        fit_ok, title=spandb["title"], excerpt=spandb["excerpt"],
        quotes=("reduces tail latency by 45% compared to RocksDB",), metrics=("45%",),
    )
    assert ok_sleep and "SpanDB" in ev_sleep

    # 仅在对比从句顺带提到别名，仍被方向门拦下
    bg_only = {**_row(
        "Fast Graph Streaming on NVMe Arrays",
        "Unlike LSM-tree systems, our graph engine streams edges sequentially and cuts latency by 30% compared to GraphChi.",
    ), "domain": "存储系统"}
    fit_bg = assess_candidate(bg_only, prof)
    ok_bg, _, _ = sleep_evidence_admission(
        fit_bg, title=bg_only["title"], excerpt=bg_only["excerpt"],
        quotes=("cuts latency by 30% compared to GraphChi",), metrics=("30%",),
    )
    assert not ok_bg

    # 语音识别论文在存储画像下为 0
    whisper = {**_row(
        "Robust Multilingual Speech Recognition at Scale",
        "We train a multilingual ASR model reducing word error rate by 18% compared to Whisper.",
    ), "domain": "存储系统"}
    assert assess_candidate(whisper, prof).direction_id == ""
