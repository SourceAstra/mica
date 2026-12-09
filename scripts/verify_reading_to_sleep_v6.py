"""伴读 → 睡梦端到端验收脚本（覆盖 v6 方案 A：提示词加固 + 睡梦仅消费原文直引）。

运行方式（在仓库根目录）：
    python3 scripts/verify_reading_to_sleep_v6.py
"""

from __future__ import annotations

import inspect
import json
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
_BACKEND_ROOT = _REPO_ROOT / "backend"
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from mica.knowledge import reading_reports as rr
from mica.knowledge import sleep_review as sr
from mica.knowledge.workspace import WorkspaceError


def _check_prompt_clauses() -> None:
    src = inspect.getsource(rr.ReadingReports.stream_markdown)
    required = (
        "事实忠实要求",
        "指标名与统计口径",
        "区间或上限夸大为全称",
        "跨句拼接或互换对照组",
    )
    for phrase in required:
        assert phrase in src, f"伴读提示词缺少关键约束: {phrase}"
    print("[PASS] 1. 伴读提示词已包含全部 4 条事实忠实约束")


def _check_reading_hard_floor() -> None:
    powertcp = (
        "PowerTCP reduces 99th-percentile latency by 80% compared to DCQCN and TIMELY, "
        "and by 33% compared to HPCC under bursty workloads."
    )
    passages = rr.all_passages(powertcp)
    valid_md = (
        "## 核心论点\n"
        "PowerTCP 相较 DCQCN 和 TIMELY 将 99 分位尾延迟降低 80% [p1]。\n"
        f"> {powertcp} [p1]\n"
        "## 核心结果\n"
        "相较 HPCC 降低 33% [p1]。\n"
        f"> {powertcp} [p1]\n"
    )
    ev = rr._verify_markdown_evidence(valid_md, passages, doc_kind="paper", had_verified=False)
    assert len(ev) >= 1 and "DCQCN and TIMELY" in ev[0]["quote"], "PowerTCP 合法结论被误杀"

    bad_num_md = (
        "## 核心论点\n尾延迟降低 91% [p1]。\n"
        f"> {powertcp} [p1]\n"
        "## 核心结果\n无\n"
    )
    try:
        rr._verify_markdown_evidence(bad_num_md, passages, doc_kind="paper", had_verified=False)
        raise AssertionError("凭空编造数字 91% 未被拦截")
    except WorkspaceError:
        pass

    bad_quote_md = (
        "## 核心论点\n尾延迟降低 80% [p1]。\n"
        "> PowerTCP reduces energy by 80% compared to HPCC [p1]\n"
        "## 核心结果\n无\n"
    )
    try:
        rr._verify_markdown_evidence(bad_quote_md, passages, doc_kind="paper", had_verified=False)
        raise AssertionError("篡改原文引用块未被拦截")
    except WorkspaceError:
        pass
    print("[PASS] 2. 确定性底线校验通过（PowerTCP 零误杀；编造数字 91% 与篡改引文均拦下）")


def _check_sleep_quotes_only_isolation() -> None:
    assert rr.CLAIM_VERIFICATION_VERSION == 6
    orig_quote = (
        "In our evaluation, p50 latency drops by 20% compared to FIFO "
        "and by 8% compared to priority scheduling across 30%-67% load."
    )
    adversarial_cases = [
        ("paper", "能耗下降 20%"),
        ("web", "能耗下降 20%"),
        ("paper", "p99 尾延迟下降 20%"),
        ("web", "网络吞吐量提升 20%"),
        ("paper", "对优先级调度器降 20%"),
        ("web", "每个负载都降 67%"),
        ("paper", "Jain 公平性指数下降 20%"),
        ("web", "相较 HPCC 降 80%"),
        ("paper", "延迟差距缩小 78%"),
    ]

    for doc_kind, bad_claim in adversarial_cases:
        reading = {
            "id": "rep-adv",
            "coverage": "full_text",
            "doc_kind": doc_kind,
            "claim_verification_version": 5,
            "evidence_claim": bad_claim,
            "core_result": bad_claim,
            "review_quotes": [orig_quote],
        }
        quotes = reading["review_quotes"]
        evidences = sr._review_evidences(*quotes)
        ev_norms = {sr._norm_evidence(q) for q in evidences}
        extra_quotes = [q for q in quotes if sr._norm_evidence(q) not in ev_norms]
        row: dict[str, Any] = {
            "id": f"fb-{doc_kind}",
            "vote": "high_value",
            "doc_kind": doc_kind,
            "evidences": evidences,
            "proof": evidences[0] if evidences else "",
            "review_quotes": quotes,
        }
        if extra_quotes:
            row["summary"] = "\n".join(extra_quotes)
        entry = sr.SleepReview._build_article_entry("A1", 1, row, {row["id"]}, ev_list=evidences)
        payload = json.dumps(entry, ensure_ascii=False)
        assert bad_claim not in payload, f"[{doc_kind}] 错误伴读句穿透进睡梦: {bad_claim}"
        assert "core_claim" not in entry and "core_result" not in entry
        assert orig_quote in payload

    sr_src = Path(inspect.getfile(sr)).read_text(encoding="utf-8")
    assert "evidence_claim" not in sr_src, "sleep_review.py 仍存在 evidence_claim 读取"
    assert 'reading.get("core_result")' not in sr_src, "sleep_review.py 仍存在 reading.core_result 读取"
    print(f"[PASS] 3. 睡梦侧 0 穿透验证通过（{len(adversarial_cases)} 组论文/网页对抗错句 + 旧库升级全隔离）")


def _check_qualitative_quote_fallback() -> None:
    qual_quote = "We introduce a lock-free zero-copy IPC mechanism for microkernels."
    evidences = sr._review_evidences(qual_quote)
    assert evidences == []
    row = {
        "id": "fb-qual", "vote": "high_value", "doc_kind": "web",
        "evidences": [], "proof": "", "review_quotes": [qual_quote],
        "summary": qual_quote,
    }
    entry = sr.SleepReview._build_article_entry("A2", 1, row, {"fb-qual"}, ev_list=[])
    assert entry.get("summary") == qual_quote
    assert "core_claim" not in entry and "core_result" not in entry
    print("[PASS] 4. 纯定性原文引文保留验证通过（不丢上下文、不混入改写句）")


def main() -> int:
    print("🚀 开始运行 v6 方案 A（伴读 → 睡梦）端到端验收...")
    _check_prompt_clauses()
    _check_reading_hard_floor()
    _check_sleep_quotes_only_isolation()
    _check_qualitative_quote_fallback()
    print("✅ 全部 4 项验收通过！")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
