"""睡梦规则接地核验：同篇多引只算一篇、未接地的引用（含子句编号回落到所属文章）剔除而非整条作废；接地不足两篇或本轮样本未接地仍拒。"""

from __future__ import annotations

import json

from mica.knowledge.sleep_review import SleepReview

GROUNDED = "(a) Score gains over the same model answering directly, by requirement type, with 95% confidence intervals."
GROUNDED_2 = ("With only the rubric swapped, the instrument transfers to persuasion for charitable donation, where the outcome is a "
              "human's decision to donate, cutting prediction error by 27.0% in the final quartile while the generic rubric under that same judge does no better than the base rate.")
UNGROUNDED = "Experiments on edits to actions show that our method improves edit accuracy and preservation compared with open video editors and commercial video generation models."


def _batch(quotes: dict[str, str | list[str]], current: set[str] | None = None) -> dict:
    articles, rows, samples = [], {}, {}
    for ident, quote in quotes.items():
        parts = [quote] if isinstance(quote, str) else quote
        articles.append({"id": ident, "scope_id": 1, "vote": "useful", "current": ident in (current or quotes), "conclusion": parts[0],
                         **({"evidence_items": [{"id": f"{ident}.{i}", "quote": q} for i, q in enumerate(parts, 1)]} if len(parts) > 1 else {})})
        rows[ident] = {"id": f"fb-{ident}", "article_key": f"key-{ident}", "title": f"Title {ident}",
                       "url": f"https://example.org/{ident}", "material_revision": 1,
                       "domain": "AI Systems", "direction_id": "", "topic_branch": ""}
        if ident in (current or quotes):
            samples[ident] = rows[ident]
    scope = {"id": 1, "available_rules": [{"criterion": "quantitative_comparison", "conditions": ["comparison_target"]}]}
    return {"content": json.dumps({"scopes": [scope], "articles": articles}), "rows": rows, "samples": samples, "keys": list(rows)}


def _reply(*refs: str) -> str:
    return json.dumps({"rules": [{"scope_id": 1, "criterion": "quantitative_comparison",
                                  "conditions": ["comparison_target"], "evidence_ids": list(refs)}]})


def test_extra_ungrounded_ref_is_dropped_not_fatal():
    rejected: list[dict] = []
    batch = _batch({"E1": UNGROUNDED, "E2": GROUNDED, "E3": GROUNDED_2})
    kept = SleepReview._decode(_reply("E1", "E2", "E3"), batch, rejected=rejected)
    assert [ref["id"] for ref in kept[0]["evidence_refs"]] == ["E2", "E3"] and not rejected


def test_fewer_than_two_grounded_refs_is_rejected():
    rejected: list[dict] = []
    kept = SleepReview._decode(_reply("E1", "E2"), _batch({"E1": UNGROUNDED, "E2": GROUNDED}), rejected=rejected)
    assert kept == [] and [r["reason"] for r in rejected] == ["ungrounded_evidence_or_scope_mismatch"]


def test_rule_resting_only_on_old_anchors_is_rejected():
    rejected: list[dict] = []
    batch = _batch({"E1": GROUNDED, "E2": GROUNDED_2, "E3": UNGROUNDED}, current={"E3"})
    kept = SleepReview._decode(_reply("E1", "E2", "E3"), batch, rejected=rejected)
    assert kept == [] and rejected[0]["reason"] == "rule_not_in_available_scope_or_missing_current"


def test_sub_quote_ref_falls_back_to_its_article_and_same_article_counts_once():
    rejected: list[dict] = []
    kept = SleepReview._decode(_reply("E1.1", "E1.2", "E2"), _batch({"E1": [UNGROUNDED, GROUNDED], "E2": GROUNDED_2}), rejected=rejected)
    assert not rejected and [(r["id"], r["excerpt"]) for r in kept[0]["evidence_refs"]] == [("E1", GROUNDED), ("E2", GROUNDED_2)]


def test_article_without_any_grounded_quote_is_still_rejected():
    rejected: list[dict] = []
    kept = SleepReview._decode(_reply("E1.1", "E2"), _batch({"E1": [UNGROUNDED, "No benchmark appears in training."], "E2": GROUNDED}), rejected=rejected)
    assert kept == [] and [r["reason"] for r in rejected] == ["ungrounded_evidence_or_scope_mismatch"]
