"""语义偏好协议 v4 解码契约：支撑引文必须逐字出自该篇 sources（同篇只算一篇），
任一证据不实整条作废；支撑不足两篇、无当轮样本、字段违规均拒。"""

from __future__ import annotations

import json

from mica.knowledge.sleep_review import SleepReview

GROUNDED = "(a) Score gains over the same model answering directly, by requirement type, with 95% confidence intervals."
GROUNDED_2 = ("With only the rubric swapped, the instrument transfers to persuasion for charitable donation, "
              "cutting prediction error by 27.0% in the final quartile.")
UNGROUNDED = "Experiments on edits to actions show that our method improves edit accuracy and preservation."


def _batch(articles: list[dict], *, existing: list[str] | None = None) -> dict:
    rows, samples = {}, {}
    for spec in articles:
        row = {"id": f"fb-{spec['id']}", "article_key": f"key-{spec['id']}", "title": f"Title {spec['id']}",
               "url": f"https://example.org/{spec['id']}", "material_revision": 1,
               "domain": "AI Systems", "direction_id": "d1", "topic_branch": "", "vote": spec["vote"]}
        rows[spec["id"]] = row
        if spec.get("current"):
            samples[spec["id"]] = row
    content = json.dumps({"scopes": [{"id": 1, "name": "公开方向", "goal": None, "existing": list(existing or [])}],
                          "articles": [{"id": a["id"], "scope_id": 1, "vote": a["vote"], "branch": None,
                                        "current": a.get("current", False), "sources": list(a["sources"])}
                                       for a in articles]})
    return {"content": content, "rows": rows, "samples": samples, "keys": list(samples),
            "outgoing": sorted(r["id"] for r in rows.values()), "deferred_groups": [], "minimum_input": None}


def _rule(support: list[tuple[str, str]], *, contrast: list[str] | None = None,
          counter: list[str] | None = None, **overrides) -> dict:
    rule = {"preference": "优先收录给出定量对照的可核验结果", "match_when": "新材料逐字原文给出与明确基线的对照数字",
            "not_enough": "仅复述数字而无对照对象或评估边界",
            "support": [{"id": aid, "quote": quote} for aid, quote in support],
            "contrast_ids": list(contrast or []), "counterexample_ids": list(counter or [])}
    return {**rule, **overrides}


def _decode(rules: list[dict], batch: dict, rejected: list[dict]) -> list[dict]:
    return SleepReview._decode(json.dumps({"rules": rules}), batch, rejected=rejected)


def test_valid_rule_keeps_verbatim_support_and_traceability():
    rejected: list[dict] = []
    batch = _batch([{"id": "E1", "sources": [GROUNDED], "vote": "high_value", "current": True},
                    {"id": "E2", "sources": [GROUNDED_2], "vote": "useful", "current": True},
                    {"id": "E3", "sources": ["Shallow overview without any measurement."], "vote": "too_shallow"}])
    kept = _decode([_rule([("E1", GROUNDED), ("E2", GROUNDED_2)], contrast=["E3"])], batch, rejected)
    assert not rejected
    rule, = kept
    assert (rule["criterion"], rule["polarity"]) == ("semantic_v1", "prefer")
    assert rule["text"] == "优先收录给出定量对照的可核验结果" and rule["direction_id"] == "d1"
    assert rule["feedback_ids"] == ["fb-E1", "fb-E2", "fb-E3"]
    refs = rule["evidence_refs"]
    assert [(r["id"], r["role"], r["excerpt"]) for r in refs[:2]] == [("E1", "support", GROUNDED), ("E2", "support", GROUNDED_2)]
    assert refs[2]["role"] == "contrast" and refs[2]["excerpt"] == ""


def test_ungrounded_support_kills_whole_rule():
    rejected: list[dict] = []
    batch = _batch([{"id": "E1", "sources": [GROUNDED], "vote": "useful", "current": True},
                    {"id": "E2", "sources": [GROUNDED_2], "vote": "useful", "current": True}])
    assert _decode([_rule([("E1", GROUNDED), ("E2", UNGROUNDED)])], batch, rejected) == []
    assert [r["reason"] for r in rejected] == ["invalid_or_duplicate_evidence"]


def test_fewer_than_two_supports_is_rejected():
    rejected: list[dict] = []
    batch = _batch([{"id": "E1", "sources": [GROUNDED], "vote": "useful", "current": True}])
    assert _decode([_rule([("E1", GROUNDED)])], batch, rejected) == []
    assert [r["reason"] for r in rejected] == ["missing_support"]


def test_support_resting_only_on_old_anchors_is_rejected():
    rejected: list[dict] = []
    batch = _batch([{"id": "E1", "sources": [GROUNDED], "vote": "useful"},
                    {"id": "E2", "sources": [GROUNDED_2], "vote": "useful"}])
    assert _decode([_rule([("E1", GROUNDED), ("E2", GROUNDED_2)])], batch, rejected) == []
    assert [r["reason"] for r in rejected] == ["missing_current_independent_pair"]


def test_identity_field_and_scope_violations():
    batch = _batch([{"id": "E1", "sources": [GROUNDED], "vote": "high_value", "current": True},
                    {"id": "E2", "sources": [GROUNDED_2], "vote": "useful", "current": True},
                    {"id": "E3", "sources": ["Shallow overview without any measurement."], "vote": "too_shallow"}])
    # 同篇凑两条支撑
    rejected: list[dict] = []
    assert _decode([_rule([("E1", GROUNDED), ("E1", GROUNDED)])], batch, rejected) == []
    assert rejected[0]["reason"] == "invalid_or_duplicate_evidence"
    # 对照引到正评
    rejected.clear()
    assert _decode([_rule([("E1", GROUNDED), ("E2", GROUNDED_2)], contrast=["E2"])], batch, rejected) == []
    assert rejected[0]["reason"] == "invalid_or_duplicate_evidence"
    # 字段超长
    rejected.clear()
    assert _decode([_rule([("E1", GROUNDED), ("E2", GROUNDED_2)], preference="长" * 121)], batch, rejected) == []
    assert rejected[0]["reason"] == "invalid_rule_fields"
    # 与已有偏好重复则静默跳过
    seen_batch = _batch([{"id": "E1", "sources": [GROUNDED], "vote": "useful", "current": True},
                         {"id": "E2", "sources": [GROUNDED_2], "vote": "useful", "current": True}],
                        existing=["优先收录给出定量对照的可核验结果"])
    rejected.clear()
    assert _decode([_rule([("E1", GROUNDED), ("E2", GROUNDED_2)])], seen_batch, rejected) == []
    assert not rejected
    # 顶层多余键 / 规则超过两条 → 整包无效
    for reply in (json.dumps({"rules": [], "searches": []}), json.dumps({"rules": [{}, {}, {}]})):
        rejected.clear()
        try:
            SleepReview._decode(reply, batch, rejected=rejected)
            raised = False
        except ValueError:
            raised = True
        assert raised
