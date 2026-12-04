"""授权题录数据库的默认检索式预设（内置常量）。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from mica.knowledge import licensed_sources


def _domain(domain_id: str) -> dict[str, Any]:
    return {"id": domain_id, "name": f"名称 {domain_id}", "aliases": ["别名"], "parent_label": "类别"}


def test_topic_presets_follow_input_order_and_skip_domains_without_topic() -> None:
    rows = licensed_sources.topic_presets(
        [_domain("econometrics"), _domain("unknown_domain"), _domain("ml_research")]
    )
    assert [row["id"] for row in rows] == ["econometrics", "ml_research"], "无检索式的领域应跳过，顺序跟随入参"
    first = rows[0]
    assert first["topic"] == licensed_sources.RESEARCH_TOPICS["econometrics"]
    assert first["domain"] == "名称 econometrics"
    assert first["aliases"] == ["别名"]
    assert first["category"] == "类别"


def test_topic_presets_gate_ieee_adapter_by_domain() -> None:
    by_id = {row["id"]: row["adapters"] for row in licensed_sources.topic_presets(
        [_domain("ml_research"), _domain("econometrics")]
    )}
    assert by_id["ml_research"] == ["scopus_api", "wos_starter", "ieee_xplore"], "IEEE 覆盖的领域才提供 ieee_xplore"
    assert by_id["econometrics"] == ["scopus_api", "wos_starter"], "IEEE 未覆盖的领域不应出现 ieee_xplore"


def test_research_topic_tables_are_consistent() -> None:
    assert licensed_sources.IEEE_XPLORE_DOMAINS <= licensed_sources.RESEARCH_TOPICS.keys(), (
        "IEEE 领域清单里出现了没有检索式的领域"
    )
    assert all(topic.strip() for topic in licensed_sources.RESEARCH_TOPICS.values())


def test_topic_presets_empty_input() -> None:
    assert licensed_sources.topic_presets([]) == []
