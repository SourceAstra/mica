"""测试 Tavily 语义检索词试采验证口径统一：纯正向短语非空通过、带布尔减号无解释拦截、搜空拦截。"""

from __future__ import annotations

from pathlib import Path

from mica.knowledge.adapters import get_adapter_cap
from mica.knowledge.sleep_tuning import SleepTuningService


def test_tavily_does_not_enable_auto_negative_query() -> None:
    assert get_adapter_cap("tavily_search").supports_negative_query is False


def test_inspect_trial_semantics_distinguishes_plain_phrase_vs_boolean_ops() -> None:
    # 1. 纯正向关键词/短语（无 -term / NOT / 字段限定）且无降级 -> 直接通过
    status, label, warnings, allow = SleepTuningService._inspect_trial_semantics(
        "tavily_search",
        "co-packaged optics 800G 1.6T switch SerDes silicon photonics",
        {},
    )
    assert status == "verified"
    assert label == "试采通过"
    assert warnings == []
    assert allow is True

    # 2. 带 -term 布尔排除但上游未返回查询解释 -> 未验证并阻止替换
    status2, label2, warnings2, allow2 = SleepTuningService._inspect_trial_semantics(
        "tavily_search",
        "co-packaged optics 800G 1.6T switch SerDes -network",
        {},
    )
    assert status2 == "unverified"
    assert label2 == "未验证"
    assert warnings2
    assert allow2 is False

    # 3. 带 NOT 但上游返回了保留 NOT 的 translated_query -> 已验证通过
    status3, label3, warnings3, allow3 = SleepTuningService._inspect_trial_semantics(
        "pubmed_eutils",
        "single cell foundation model NOT survey",
        {"translated_query": "single cell foundation model NOT survey[All Fields]"},
    )
    assert status3 == "verified"
    assert label3 == "已验证"
    assert warnings3 == []
    assert allow3 is True

    # 4. 带字段限定但无查询解释 -> 未验证并阻止替换
    status4, _, _, allow4 = SleepTuningService._inspect_trial_semantics(
        "academic_arxiv",
        "ti:serdes 224G",
        {},
    )
    assert status4 == "unverified"
    assert allow4 is False
