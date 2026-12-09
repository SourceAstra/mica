"""伴读 → 睡梦 v6 契约门禁（scripts/verify_reading_to_sleep_v6.py 平移）：
提示词事实忠实四条款、确定性底线校验零误杀、睡梦仅消费逐字引文的对抗隔离、定性引文兜底。"""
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


@pytest.mark.parametrize("doc_kind,bad_claim", _ADVERSARIAL)
def test_sleep_entry_consumes_verbatim_quotes_only(doc_kind: str, bad_claim: str) -> None:
    quotes = [_ORIG_QUOTE]
    evidences = sr._review_evidences(*quotes)
    ev_norms = {sr._norm_evidence(q) for q in evidences}
    extra_quotes = [q for q in quotes if sr._norm_evidence(q) not in ev_norms]
    row: dict[str, Any] = {
        "id": f"fb-{doc_kind}", "vote": "high_value", "doc_kind": doc_kind,
        "evidences": evidences, "proof": evidences[0] if evidences else "", "review_quotes": quotes,
    }
    if extra_quotes:
        row["summary"] = "\n".join(extra_quotes)
    entry = sr.SleepReview._build_article_entry("A1", 1, row, {row["id"]}, ev_list=evidences)
    payload = json.dumps(entry, ensure_ascii=False)
    assert bad_claim not in payload, f"[{doc_kind}] 错误伴读句穿透进睡梦: {bad_claim}"
    assert "core_claim" not in entry and "core_result" not in entry
    assert _ORIG_QUOTE in payload


def test_sleep_review_source_stops_reading_rewritten_claims() -> None:
    assert rr.CLAIM_VERIFICATION_VERSION == 6  # 版本不符的旧库回执整体隔离
    sr_src = Path(inspect.getfile(sr)).read_text(encoding="utf-8")
    assert "evidence_claim" not in sr_src, "sleep_review.py 仍存在 evidence_claim 读取"
    assert 'reading.get("core_result")' not in sr_src, "sleep_review.py 仍存在 reading.core_result 读取"


def test_qualitative_quote_falls_back_to_verbatim_summary() -> None:
    qual_quote = "We introduce a lock-free zero-copy IPC mechanism for microkernels."
    assert sr._review_evidences(qual_quote) == []
    row = {"id": "fb-qual", "vote": "high_value", "doc_kind": "web",
           "evidences": [], "proof": "", "review_quotes": [qual_quote], "summary": qual_quote}
    entry = sr.SleepReview._build_article_entry("A2", 1, row, {"fb-qual"}, ev_list=[])
    assert entry.get("summary") == qual_quote
    assert "core_claim" not in entry and "core_result" not in entry
