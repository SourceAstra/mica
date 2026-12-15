"""伴读 → 睡梦 v4 语义偏好契约门禁：
改写/杜撰的伴读句只能以背景字段（summary/core_claim/core_result）外发，支撑引文只能逐字出自 sources；
sources 仅由伴读逐字引文与筛选证据句构成；定性引文也是合法逐字证据。"""
from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import pytest

from mica.knowledge import reading_reports as rr
from mica.knowledge import sleep_review as sr
from mica.knowledge.workspace import WorkspaceError

_POWERTCP = ("PowerTCP reduces 99th-percentile latency by 80% compared to DCQCN and TIMELY, "
             "and by 33% compared to HPCC under bursty workloads.")
_ORIG_QUOTE = ("In our evaluation, p50 latency drops by 20% compared to FIFO "
               "and by 8% compared to priority scheduling across 30%-67% load.")
_ADVERSARIAL = [
    ("paper", "能耗下降 20%"), ("web", "能耗下降 20%"),
    ("paper", "p99 尾延迟下降 20%"), ("web", "网络吞吐量提升 20%"),
    ("paper", "对优先级调度器降 20%"), ("web", "每个负载都降 67%"),
    ("paper", "Jain 公平性指数下降 20%"), ("web", "相较 HPCC 降 80%"),
    ("paper", "延迟差距缩小 78%"),
]


def test_stream_markdown_prompt_keeps_fact_fidelity_clauses() -> None:
    src = inspect.getsource(rr.ReadingReports.stream_markdown)
    for phrase in ("事实忠实要求", "指标名与统计口径", "区间或上限夸大为全称", "跨句拼接或互换对照组"):
        assert phrase in src, f"伴读提示词缺少关键约束: {phrase}"


def _evidence(md: str) -> list[dict[str, str]]:
    return rr._verify_markdown_evidence(md, rr.all_passages(_POWERTCP), doc_kind="paper", had_verified=False)


def test_evidence_floor_passes_legitimate_conclusion() -> None:
    valid_md = (
        "## 核心论点\n"
        "PowerTCP 相较 DCQCN 和 TIMELY 将 99 分位尾延迟降低 80% [p1]。\n"
        f"> {_POWERTCP} [p1]\n"
        "## 核心结果\n"
        "相较 HPCC 降低 33% [p1]。\n"
        f"> {_POWERTCP} [p1]\n"
    )
    ev = _evidence(valid_md)
    assert len(ev) >= 1 and "DCQCN and TIMELY" in ev[0]["quote"]


def test_evidence_floor_blocks_fabricated_number_and_tampered_quote() -> None:
    bad_num = "## 核心论点\n尾延迟降低 91% [p1]。\n" + f"> {_POWERTCP} [p1]\n" + "## 核心结果\n无\n"
    with pytest.raises(WorkspaceError):
        _evidence(bad_num)
    tampered = ("## 核心论点\n尾延迟降低 80% [p1]。\n"
                "> PowerTCP reduces energy by 80% compared to HPCC [p1]\n"
                "## 核心结果\n无\n")
    with pytest.raises(WorkspaceError):
        _evidence(tampered)


def _review_row(ident: str, vote: str, *, evidences: list[str], summary: str = "") -> dict[str, Any]:
    return {"id": f"fb-{ident}", "article_key": f"key-{ident}", "actor": "user", "material_revision": 1,
            "domain": "网络", "direction_id": "", "topic_branch": "", "vote": vote,
            "evidences": evidences, "summary": summary}


def _pack(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return sr.SleepReview._pack_batch(sr._review_groups(rows, {}, {}, []), input_budget=8192)


@pytest.mark.parametrize("doc_kind,bad_claim", _ADVERSARIAL)
def test_rewritten_claims_never_become_rule_evidence(doc_kind: str, bad_claim: str) -> None:
    rows = [_review_row(f"{doc_kind}-1", "high_value", evidences=[_ORIG_QUOTE], summary=bad_claim),
            _review_row(f"{doc_kind}-2", "useful", evidences=[_POWERTCP])]
    packed = _pack(rows)
    entry = next(a for a in json.loads(packed["content"])["articles"] if a.get("summary") == bad_claim)
    assert entry["sources"] == [_ORIG_QUOTE], f"[{doc_kind}] sources 混入非逐字引文"
    assert bad_claim not in json.dumps(entry["sources"]), f"[{doc_kind}] 改写句穿透进 sources"
    # 即使作为背景外发，也不能成为规则支撑：引文核验必须逐字命中 sources
    rejected: list[dict] = []
    reply = json.dumps({"rules": [{"preference": "p", "match_when": "m", "not_enough": "n",
                                   "support": [{"id": entry["id"], "quote": bad_claim},
                                               {"id": "E2", "quote": _POWERTCP[:60]}],
                                   "contrast_ids": [], "counterexample_ids": []}]})
    assert sr.SleepReview._decode(reply, packed, rejected=rejected) == []
    assert rejected[0]["reason"] == "invalid_or_duplicate_evidence"


def test_reading_claims_outbound_only_as_background() -> None:
    assert rr.CLAIM_VERIFICATION_VERSION == 6  # 版本不符的旧库回执整体隔离（quotes 刷新门）
    sr_src = Path(inspect.getfile(sr)).read_text(encoding="utf-8")
    # v4 契约反转：伴读论点/结果作为背景字段外发，但支撑只经 sources 逐字核验
    assert 'core_claim=reading.get("evidence_claim")' in sr_src
    assert 'verified_preference_quote(raw, article["sources"])' in sr_src


def test_qualitative_quote_counts_as_verbatim_evidence() -> None:
    qual_quote = "We introduce a lock-free zero-copy IPC mechanism for microkernels."
    assert sr._review_evidences(qual_quote) == [qual_quote]
    rows = [_review_row("qual-1", "high_value", evidences=[qual_quote], summary=qual_quote),
            _review_row("qual-2", "useful", evidences=[_POWERTCP])]
    packed = _pack(rows)
    entry = next(a for a in json.loads(packed["content"])["articles"] if a["id"] == "E1")
    assert entry["sources"] == [qual_quote]
    assert "summary" not in entry  # 与 sources 重复的背景字段被剔除
    rejected: list[dict] = []
    reply = json.dumps({"rules": [{"preference": "p", "match_when": "m", "not_enough": "n",
                                   "support": [{"id": "E1", "quote": qual_quote},
                                               {"id": "E2", "quote": _POWERTCP[:60]}],
                                   "contrast_ids": [], "counterexample_ids": []}]})
    kept = sr.SleepReview._decode(reply, packed, rejected=rejected)
    assert not rejected and kept[0]["evidence_refs"][0]["excerpt"] == qual_quote
