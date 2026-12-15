"""领域级寻源缺口：逐领域明确授权才外发；缺口身份去重与贴标签共用；好词字段与阶段 2 对齐。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mica.knowledge import source_recommendations as sr
from mica.knowledge.discovery import DiscoveryService
from mica.knowledge.discovery_lineage import gap_scope
from tests.test_sleep_overhaul_fixes import _setup_workspace


def test_gap_scope_identity():
    assert gap_scope({"direction_id": "dir-1", "domain": "DomA"}) == "dir-1"
    assert gap_scope({"direction_id": "", "domain": " DomA "}) == gap_scope({"domain": "doma"}) == "domain:doma"


def test_configure_keeps_only_explicit_domain_grants(tmp_path: Path):
    ws, settings, profiles, sources, taste, review, tuning = _setup_workspace(tmp_path)
    discovery = DiscoveryService(ws, sources, settings, sleep_review=review, sleep_tuning=tuning)
    before = discovery.overview()
    saved = discovery.configure({
        "revision_id": before["revision_id"], "timezone": before["value"]["timezone"],
        "collection": before["value"]["collection"],
        "sleep": {**before["value"]["sleep"], "domain_search": [" AI Systems ", "AI Systems", "", 3]},
    })
    assert saved["value"]["sleep"]["domain_search"] == ["AI Systems"]
    assert discovery.overview()["value"]["sleep"]["domain_search"] == ["AI Systems"]


def test_domain_gaps_tag_their_own_recommended_sources(tmp_path: Path, monkeypatch):
    ws, settings, *_ = _setup_workspace(tmp_path, domains=["DomA", "DomB"])
    monkeypatch.setattr(sr, "query_sources", lambda *a, **k: [])
    monkeypatch.setattr(sr, "academic_direction_sources", lambda *a, **k: [])

    def feed(dom: str) -> dict[str, Any]:
        return {"title": f"{dom} Journal Feed", "url": f"https://{dom.lower()}.org/rss.xml", "domain": dom, "adapter": "rss",
                "tier": "primary", "source_kind": "journal_toc", "interval_hours": 24, "reason": "r"}

    monkeypatch.setattr(settings, "invoke_pool_model",
                        lambda **kw: {"reply": json.dumps([feed("DomA"), feed("DomB")]), "model_uid": "stub"})
    res = sr.recommend_sources_for_profile(
        settings, {"domains": ["DomA", "DomB"], "languages": ["zh"], "depth": "practical", "discovery_directions": []},
        existing_urls=set(), probe_fn=None, feedback_sources=[],
        review_focus=[
            {"direction_id": "", "domain": "DomA", "query": "", "query_version": "gap-A", "suggestion": "A 供给偏少", "samples": []},
            {"direction_id": "", "domain": "DomB", "query": "", "query_version": "gap-B", "suggestion": "B 供给偏少", "samples": []},
        ],
    )
    assert {s["domain"]: (s.get("query_version"), s.get("learning_reason")) for s in res["sources"]} == {
        "DomA": ("gap-A", "A 供给偏少"), "DomB": ("gap-B", "B 供给偏少"),
    }


def test_stage2_unit_carries_expansion_support(tmp_path: Path, monkeypatch):
    ws, settings, profiles, sources, taste, review, tuning = _setup_workspace(tmp_path)
    captured: list[list[dict[str, Any]]] = []
    monkeypatch.setattr(tuning, "_invoke_tuning_batches", lambda units, **kwargs: (captured.append(units), ([], []))[1])
    src = {"id": "s1", "title": "Feed", "domain_key": "ai systems", "adapter": "rss", "current_query": "q",
           "editable_query": True, "status": "active"}
    snap = {"pos_by_source": {}, "neg_by_source": {}, "silver_by_source": {}, "sources_by_id": {"s1": src},
            "expansion_terms_by_dk": {"ai systems": [{"term": "RadixAttention", "topic_branch": "", "articles": 2}]}}
    tuning._run_model_stage2_queries(snap, [{"source": src, "diagnosis": "noisy", "stats": {}}], {},
                                     max_input_tokens=8000, max_output_tokens=2000)
    assert captured[0][0]["positive_expansion_terms"] == [{"term": "RadixAttention", "support": 2}]
