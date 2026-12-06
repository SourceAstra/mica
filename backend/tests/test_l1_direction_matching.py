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
P4_EXCERPT = "Formal verification for stateful P4 programs running on packet-processing hardware."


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
               "A method to formally check properties spanning multiple packets in stateful P4 programs for forwarding devices.")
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
    ("Scaling IP lookup to large databases", "Line-rate lookup on Intel Tofino and similar memory chips.", True),
    ("Unlocking precise traffic control", "Flows spread across ECMP next-hop groups.", False),
    ("Efficient topologies for collective communication", "Direct-connect designs trade degree for latency.", False),
    ("Portable programs across NIC generations", "Porting programs across SmartNIC vendors is costly.", True),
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
