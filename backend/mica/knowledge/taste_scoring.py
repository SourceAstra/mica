"""个人动态认知画像无状态评分引擎与排序评估函数（TasteModelService 领域子模块）。"""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from typing import Any
from urllib.parse import urlsplit

from mica.knowledge.source_excerpt import (
    EVIDENCE_CONDITIONS,
    SCREENING_CRITERIA,
    evidence_conditions as _evidence_conditions,
    grounded_criterion_matches as _grounded_criterion_matches,
    is_verified_claim_record as _is_verified_claim_record,
)
from mica.knowledge.usage import canonical_verdict, is_primary_source
from mica.knowledge.workspace import utc_now

HALF_LIFE_DAYS = 30.0
DECAY_LAMBDA = math.log(2.0) / HALF_LIFE_DAYS
TASTE_PROJECTION_VERSION = 9
KNOWN_FEEDBACK_REVISION_SOURCE = "known_feedback"
# 方向 topic 的唯一基线亲和度：从未评价、评过又撤销、改评后三个状态共用同一默认值。
DIRECTION_TOPIC_BASELINE_AFFINITY = 0.55
KEYWORD_MIN_ARTICLES = 3
KEYWORD_MAX_PENALTY = 0.35
SLEEP_CONCEPT_WEIGHT = 0.45

DEPTH_LABELS = {
    1: "L1 概览与新闻",
    2: "L2 工程实践与特性",
    3: "L3 架构权衡与复盘",
    4: "L4 源码/论文实证与边界",
}

_EN_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "using", "based", "paper",
    "model", "models", "results", "show", "shows", "study", "analysis", "via", "into",
    "over", "more", "than", "also", "such", "between", "under", "method", "methods",
    "approach", "framework", "system", "systems", "performance", "data", "task", "tasks",
    "new", "high", "low", "large", "small", "first", "two", "three", "one", "time",
    "cost", "rate", "mean", "test", "tests", "code", "edit", "edits", "extra", "best",
    "can", "are", "was", "were", "been", "have", "has", "not", "its", "our", "their",
    "which", "where", "when", "while", "what", "both", "each", "some", "many", "most",
    "very", "only", "well", "even", "still", "after", "before", "about", "other",
    "these", "those", "onto", "upon", "within", "without", "across", "through", "propose",
    "proposed", "evaluate", "evaluated", "evaluation", "improve", "improved", "improves",
    "present", "achieve", "achieves", "existing", "recent", "work", "use", "used",
    "of", "to", "in", "on", "at", "by", "as", "is", "it", "be", "or", "an",
    "we", "us", "no", "so", "up", "do", "if", "my", "he", "vs", "et", "al",
    "http", "https", "www", "com", "org", "net", "edu", "io", "gov", "pdf",
    "html", "htm", "php", "asp", "arxiv", "abs", "cs", "ni", "cl", "lg", "cv",
    "se", "dc", "ar", "github", "gitlab", "medium", "zhihu", "weixin", "qq",
    "mp", "blog", "news", "post", "docs", "doc", "url", "link", "ref", "src",
    "general", "evidence", "source", "level", "confidence", "score", "tier",
    "id", "key", "tag", "tags", "title", "summary", "note", "notes", "file",
    "md", "txt", "json", "png", "jpg", "svg", "api", "v1", "v2", "v3", "v4",
    "v5", "release", "releases", "trunk", "main", "master", "issue", "issues",
    "pull", "pr", "mica", "awiki", "topic", "topics", "chatgpt", "deep",
    "update", "updates", "diverse", "alternative", "brief", "report", "reports",
    "overview", "survey", "review", "benchmark", "benchmarks", "towards", "toward",
})

_ZH_STOPWORDS = frozenset({
    "研究", "方法", "模型", "系统", "框架", "实验", "结果", "性能", "提升", "降低",
    "通过", "基于", "提出", "针对", "表明", "显示", "进行", "实现", "以及", "可以",
    "相比", "平均", "问题", "论文", "文章", "动态", "技术", "方案", "能力", "效果",
    "支持", "同时", "其中", "包括", "关于", "目前", "显著", "主要", "利用", "不同",
})

# 通用词形归一化（不含任何领域/硬件/光模块同义词硬编码）

# 实时回响与账本回放共用五态权重。
_VERDICT_WEIGHTS: dict[str, dict[str, Any]] = {
    "high_value": {
        "c_pos": 1.5, "c_neg": 0.0, "t_pos": 1.0, "t_neg": 0.0,
        "aff": 0.04, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "verify_l3": {
        "c_pos": 1.5, "c_neg": 0.0, "t_pos": 1.0, "t_neg": 0.0,
        "aff": 0.04, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "deep_intel_keep": {
        "c_pos": 1.5, "c_neg": 0.0, "t_pos": 1.0, "t_neg": 0.0,
        "aff": 0.04, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "wechat_pushed": {
        "c_pos": 1.5, "c_neg": 0.0, "t_pos": 1.0, "t_neg": 0.0,
        "aff": 0.04, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "mcp_fetched": {
        "c_pos": 1.2, "c_neg": 0.0, "t_pos": 0.8, "t_neg": 0.0,
        "aff": 0.04, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "cited_in_output": {
        "c_pos": 2.0, "c_neg": 0.0, "t_pos": 1.2, "t_neg": 0.0,
        "aff": 0.06, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "kept_to_vault": {
        "c_pos": 0.6, "c_neg": 0.0, "t_pos": 0.4, "t_neg": 0.0,
        "aff": 0.02, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "useful": {
        "c_pos": 0.6, "c_neg": 0.0, "t_pos": 0.4, "t_neg": 0.0,
        "aff": 0.02, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "cited_in_answer": {
        "c_pos": 0.6, "c_neg": 0.0, "t_pos": 0.4, "t_neg": 0.0,
        "aff": 0.02, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "opened_original": {
        "c_pos": 0.3, "c_neg": 0.0, "t_pos": 0.2, "t_neg": 0.0,
        "aff": 0.01, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "idea_adopted": {
        "c_pos": 0.8, "c_neg": 0.0, "t_pos": 0.0, "t_neg": 0.0,
        "aff": 0.03, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "irrelevant": {
        "c_pos": 0.0, "c_neg": 0.0, "t_pos": 0.0, "t_neg": 0.6,
        "aff": -0.03, "depth": 0.0, "known_inc": 0, "streak_aff": True,
    },
    "retract": {
        "c_pos": 0.0, "c_neg": 1.2, "t_pos": 0.0, "t_neg": 0.8,
        "aff": -0.03, "depth": 0.0, "known_inc": 0, "streak_aff": True,
    },
    "archive_cleanup": {
        "c_pos": 0.0, "c_neg": 1.0, "t_pos": 0.0, "t_neg": 0.6,
        "aff": -0.03, "depth": 0.0, "known_inc": 0, "streak_aff": True,
    },
    "deep_intel_dismiss": {
        "c_pos": 0.0, "c_neg": 1.0, "t_pos": 0.0, "t_neg": 0.6,
        "aff": -0.03, "depth": 0.0, "known_inc": 0, "streak_aff": True,
    },
    "question_dismiss": {
        "c_pos": 0.0, "c_neg": 0.8, "t_pos": 0.0, "t_neg": 0.0,
        "aff": -0.03, "depth": 0.0, "known_inc": 0, "streak_aff": True,
    },
    "idea_dismissed": {
        "c_pos": 0.0, "c_neg": 0.4, "t_pos": 0.0, "t_neg": 0.0,
        "aff": 0.0, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "too_shallow": {
        "c_pos": 0.0, "c_neg": 0.0, "t_pos": 0.0, "t_neg": 0.0,
        "aff": 0.0, "depth": 0.5, "known_inc": 0, "streak_aff": False,
    },
    "insufficient": {
        "c_pos": 0.0, "c_neg": 0.0, "t_pos": 0.0, "t_neg": 0.4,
        "aff": 0.0, "depth": 0.3, "known_inc": 0, "streak_aff": False,
    },
    "question_insufficient": {
        "c_pos": 0.0, "c_neg": 0.0, "t_pos": 0.0, "t_neg": 0.4,
        "aff": 0.0, "depth": 0.3, "known_inc": 0, "streak_aff": False,
    },
}

_VALUE_EVENT_TO_VERDICT: dict[str, str] = {
    "cited_in_output": "cited_in_output",
    "kept_to_vault": "kept_to_vault",
    "cited_in_answer": "cited_in_answer",
    "opened_original": "opened_original",
    "mcp_fetched": "mcp_fetched",
    "verify_l3": "verify_l3",
    "retract": "retract",
    "archive_cleanup": "archive_cleanup",
    "deep_intel_keep": "deep_intel_keep",
    "deep_intel_dismiss": "deep_intel_dismiss",
    "question_insufficient": "question_insufficient",
    "question_dismiss": "question_dismiss",
    "idea_adopted": "idea_adopted",
    "idea_dismissed": "idea_dismissed",
    "wechat_pushed": "wechat_pushed",
    "external_synced": "wechat_pushed",
}


def normalize_concept(term: str) -> str:
    """标准化概念词：小写、空白/下划线转连字符、去首尾标点、同义词归一，长度 2–40。"""
    if not isinstance(term, str):
        return ""
    cleaned = term.strip().strip(".,;:!?'\"`()[]{}、。，；：！？【】（）“”‘’-_/+*#@")
    if not cleaned:
        return ""
    cleaned = re.sub(r"[\s_]+", "-", cleaned.lower())
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-")
    cleaned = cleaned.replace("_", "-")
    if cleaned.isascii() and "-" not in cleaned and len(cleaned) >= 5:
        if cleaned.endswith("ies") and not cleaned.endswith(("series", "species")):
            cleaned = cleaned[:-3] + "y"
        elif cleaned.endswith(("tches", "shes", "xes", "zes", "sses")):
            cleaned = cleaned[:-2]
        elif cleaned.endswith("s") and not cleaned.endswith(("ss", "us", "is", "os", "ics", "series", "species")):
            cleaned = cleaned[:-1]
    if len(cleaned) > 40:
        cleaned = cleaned[:40].rstrip("-")
    if len(cleaned) < 2 or cleaned.isdigit():
        return ""
    return cleaned


def extract_concepts(text: str, *, limit: int | None = 8) -> list[str]:
    """从标题与摘要中提取去停用词后的高区分度英文/中文技术概念，保留出现顺序（委托至 text_primitives）。"""
    from mica.search.primitives import extract_concepts as _extract_concepts

    return _extract_concepts(text, limit=limit)


def _bayesian_score(pos: float, neg: float) -> float:
    return round((pos - neg) / (pos + neg + 2.0), 3)


_UTILITY_SCORE = {"high_value": 1.0, "useful": 0.55, "too_shallow": -0.35, "irrelevant": -1.0}


def rule_branch_matches(required: str, actual: str | None, *, strict: bool) -> bool:
    """None 表示尚未判定，调用方须用条件提示承载规则。"""
    return actual is None or required == actual or (not strict and not required)


def verified_preference_quote(value: Any, sources: list[str]) -> str:
    quote = value.strip() if isinstance(value, str) else ""
    return quote if 12 <= len(quote) <= 240 and any(quote in s for s in sources) else ""


def semantic_preference(rule: dict[str, Any]) -> bool:
    if (rule.get("criterion") != "semantic_v1" or rule.get("origin") != "sleep"
            or rule.get("polarity") != "prefer" or not rule.get("domain") or not rule.get("id")
            or not rule.get("accepted_at") or not rule.get("match_when") or not rule.get("not_enough")
            or (rule.get("replay") or {}).get("status") == "rejected"
            or (rule.get("expires_on") or "") < utc_now().date().isoformat()):
        return False
    refs = rule.get("evidence_refs") or []
    return (set(rule.get("feedback_ids") or []) == {r["feedback_id"] for r in refs}
            and len({r["article_key"] for r in refs if r.get("role") == "support"
                     and r.get("excerpt") and r.get("material_revision") is not None}) >= 2)


def preference_scope_matches(rule: dict[str, Any], domain: str, direction: str, branch: str | None) -> bool:
    return (rule["domain"] == domain and (rule.get("direction_id") or "") == direction
            and (rule.get("scope_kind") == "domain"
                 or rule_branch_matches(rule.get("topic_branch") or "", branch, strict=True)))


def preference_observation(rule: dict[str, Any], item: dict[str, Any]) -> tuple[str, str] | None:
    if not preference_scope_matches(rule, item.get("domain", ""), item.get("confirmed_direction_id") or "",
                                    item.get("topic_branch") or ""):
        return None
    for record in item.get("preference_matches") or ():
        if not isinstance(record, dict) or record.get("rule_id") != rule["id"]:
            continue
        status = record.get("status")
        if status == "miss":
            return status, ""
        quote = verified_preference_quote(record.get("quote"), [item.get("excerpt") or ""])
        if status == "match" and quote:
            return status, quote
    return None


def preference_bonus(rule: dict[str, Any]) -> float:
    replay = rule.get("replay") or {}
    if replay.get("status") == "improved":
        return min(1.2, max(0.0, replay.get("bonus", 0.35)))
    if replay.get("status") == "pending" and rule.get("criterion") == "semantic_v1":
        net = replay.get("matched", 0) - 2 * replay.get("false_matches", 0)
        return min(0.3, max(0, 1 + net) * 0.1)
    return 0.0


def _semantic_matches(item: dict[str, Any], lookup: dict[str, Any], shadow: bool) -> list[tuple[str, str]]:
    if (item.get("known_penalty") or item.get("excl_hits") or item.get("evidence_preference_blocked")
            or item.get("evidence_level") not in ("primary", "secondary")):
        return []
    return [(rule["id"], obs[1]) for rule in lookup.get("preferences", ())
            if (preference_bonus(rule) > 0) != shadow
            and (obs := preference_observation(rule, item)) and obs[0] == "match"]


def _matching_sleep_matches(item: dict[str, Any], lookup: dict[str, Any], *, shadow: bool = False) -> list[tuple[str, str]]:
    matches = _semantic_matches(item, lookup, shadow)
    domain, direction = item.get("domain"), (item.get("confirmed_direction_id") or item.get("evidence_direction_id") or "")
    if (not domain or item.get("evidence_level") != "primary" or item.get("known_penalty")
            or item.get("excl_hits") or item.get("evidence_preference_blocked")):
        return matches
    branch = str(item.get("topic_branch") or "")
    quotes = item.get("grounded_quotes") or ()
    verified_claims = item.get("verified_claims") or ()
    bucket = "shadow_sleep_criteria" if shadow else "sleep_criteria"
    criteria_map = lookup.get(bucket, {})
    criteria: list[tuple[bool, str, str, tuple[str, ...], str]] = []
    if direction:
        criteria.extend((False, rb, name, conds, rid) for rb, name, conds, rid in criteria_map.get((domain, direction), ()))
    # 无方向规则按 (domain, "") 索引，严格精确匹配 topic_branch（空分支只配空分支，绝不暗扩整域）
    criteria.extend((True, rb, name, conds, rid) for rb, name, conds, rid in criteria_map.get((domain, ""), ()))
    for strict_branch, required_branch, name, conditions, rule_id in criteria:
        if not rule_branch_matches(required_branch, branch, strict=strict_branch):
            continue
        hit_quote = ""
        if name == "quantitative_comparison" and verified_claims:
            extra_conds = set(conditions) - {"comparison_target"}
            hit_quote = next(
                (
                    c["verbatim_quote"] for c in verified_claims
                    if _is_verified_claim_record(c)
                    and (not extra_conds or extra_conds <= _evidence_conditions(c["verbatim_quote"]).keys())
                ),
                "",
            )
        if not hit_quote:
            hit_quote = next(
                (q for q in quotes if isinstance(q, str) and _grounded_criterion_matches(name, q, conditions)),
                "",
            )
        if hit_quote:
            matches.append((rule_id, hit_quote))
    return matches


def _matching_sleep_rules(item: dict[str, Any], lookup: dict[str, Any]) -> list[str]:
    return [rule_id for rule_id, _ in _matching_sleep_matches(item, lookup)]


def prepare_taste_lookup(taste_state: dict[str, Any]) -> dict[str, Any]:
    """预构建供简报排序与睡梦反事实回放复用的品味索引。"""
    learning = taste_state.get("sleep_learning") or {}
    scoped_pos: dict[tuple[str, str, str], float] = {}
    scoped_neg: dict[tuple[str, str, str], float] = {}
    for entry in scoped_concepts(taste_state):
        skey = (entry["domain"], entry.get("direction_id", ""), entry["term"])
        weight = float(entry["weight"])
        if weight >= 0:
            scoped_pos[skey] = min(0.65, scoped_pos.get(skey, 0.0) + weight)
        else:
            scoped_neg[skey] = max(-0.65, scoped_neg.get(skey, 0.0) + weight)
    topics = taste_state.get("topics") or []
    source_signals = taste_state.get("source_signals") or {}
    criteria: dict[tuple[str, str], list[tuple[str, str, tuple[str, ...], str]]] = defaultdict(list)
    shadow_criteria: dict[tuple[str, str], list[tuple[str, str, tuple[str, ...], str]]] = defaultdict(list)
    today = utc_now().date().isoformat()
    for rule in (taste_state.get("editorial_rules") or []):
        direction, name = str(rule.get("direction_id") or ""), rule.get("criterion")
        replay_status = (rule.get("replay") or {}).get("status", "pending")
        if (rule.get("domain") and rule.get("origin") == "sleep" and rule.get("polarity") == "prefer"
                and name in SCREENING_CRITERIA and replay_status != "rejected"
                and rule.get("expires_on", today) >= today
                and len(set(rule.get("feedback_ids") or ())) >= 2):
            conditions = tuple(rule.get("conditions") or ())
            if set(conditions) <= EVIDENCE_CONDITIONS.keys():
                entry = (rule.get("topic_branch") or "", name, conditions, rule.get("id", ""))
                if replay_status == "improved":
                    criteria[(rule["domain"], direction)].append(entry)
                else:
                    shadow_criteria[(rule["domain"], direction)].append(entry)
    return {
        "preferences": [r for r in taste_state.get("editorial_rules") or () if semantic_preference(r)],
        "sleep_criteria": criteria,
        "shadow_sleep_criteria": shadow_criteria,
        "scoped_pos": scoped_pos,
        "scoped_neg": scoped_neg,
        "topic_map": {(t.get("parent_domain") or t["name"], t["name"].casefold()): t for t in topics if not t.get("direction_id")},
        "direction_topics": {t["direction_id"]: t for t in topics if t.get("direction_id") and not t.get("hidden")},
        "manual_concepts": {term: w for term, w in (taste_state.get("concept_weights") or {}).items() if w.get("manual")},
        "ranking_weights": taste_state.get("ranking_weights") or {},
        "calibration": learning.get("calibration") or {},
        "proven_hosts": {str(h).lower() for h in (source_signals.get("proven_hosts") or []) if h},
        "noisy_hosts": {str(h).lower() for h in (source_signals.get("noisy_hosts") or []) if h},
    }


def score_cluster_with_taste(item: dict[str, Any], lookup: dict[str, Any]) -> dict[str, Any]:
    """统一执行五因子与睡梦校准参数打分，保障生产排序与离线回放严格同源。"""
    domain = item.get("domain") or ""
    confirmed_dir = item.get("confirmed_direction_id") or item.get("direction_id") or ""
    topic_branch = (item.get("topic_branch") or "").strip()
    branch_key = topic_branch.casefold()
    topic_label = (item.get("topic") or topic_branch or domain).casefold()
    topic_entry = (
        lookup["direction_topics"].get(confirmed_dir)
        or (lookup["topic_map"].get((domain, branch_key)) if branch_key else None)
        or lookup["topic_map"].get((domain, topic_label))
        or lookup["topic_map"].get((domain, domain.casefold()))
    )
    affinity = float(topic_entry.get("affinity", 0.65)) if topic_entry else float(
        item.get("baseline_affinity", DIRECTION_TOPIC_BASELINE_AFFINITY)
    )
    depth_floor = float(topic_entry.get("depth_floor", 2.0)) if topic_entry else 2.0

    adapter = item.get("adapter") or ""
    source_tier = item.get("source_tier") or ""
    title = item.get("title") or ""
    summary = item.get("summary") or ""
    depth = float(item.get("depth", 2.0))
    metrics = item.get("metrics") or []
    sig_type = item.get("signal_type") or "trend"
    ev_level = item.get("evidence_level") or "secondary"
    is_auth = is_primary_source(adapter, source_tier)
    is_minor_patch = bool(adapter == "git_releases" and re.search(r"\bv?\d+\.\d+\.\d+\.\d+\b", title))
    detail_bonus = min(0.35, max(0.0, (len(summary) - 80) / 400.0))
    ev_adj = 0.45 if ev_level == "primary" else (-1.2 if ev_level == "noise" else 0.0)
    unique_sources = list(item.get("unique_sources") or ([item["source_id"]] if item.get("source_id") else []))
    quality_score = round(max(0.4, min(
        4.0,
        0.55 * depth
        + (0.55 if metrics else 0.0)
        + (0.35 if (is_auth and not is_minor_patch) else 0.0)
        + (-0.45 if is_minor_patch else 0.0)
        + (0.25 if sig_type in ("benchmark", "contradiction") else 0.0)
        + ev_adj + detail_bonus
        + 0.55 * min(2, max(0, len(unique_sources) - 1))
        - 0.7 * max(0.0, depth_floor - depth),
    )), 2)

    scope_weights = lookup["ranking_weights"].get(domain, {}).get(confirmed_dir, {})
    concept_weights = scope_weights.get("concept_weights", {})
    type_weights = scope_weights.get("signal_type_weights", {})
    manual_concepts = lookup["manual_concepts"]
    scoped_pos, scoped_neg = lookup["scoped_pos"], lookup["scoped_neg"]
    card_concepts = list(item.get("concepts") or [])
    card_set = set(card_concepts)
    text_terms = [normalize_concept(t) or t.lower() for t in extract_concepts(f"{title} {summary[:200]}", limit=10)]
    all_terms = list(dict.fromkeys([*card_concepts, *(t for t in text_terms if t)]))
    matched_concepts: list[str] = []
    suppressed_concepts: list[str] = []
    pos_scores: list[float] = []
    neg_scores: list[float] = []
    for term in all_terms:
        in_card = term in card_set
        manual = manual_concepts.get(term) if in_card else None
        base_score = float((manual or concept_weights.get(term) or {}).get("score", 0.0)) if in_card else 0.0
        learned_p = scoped_pos.get((domain, confirmed_dir, term), 0.0) if confirmed_dir else 0.0
        learned_n = scoped_neg.get((domain, confirmed_dir, term), 0.0)
        if not learned_n and confirmed_dir:
            learned_n = scoped_neg.get((domain, "", term), 0.0)
        if manual:
            sc = base_score
        elif learned_p > 0 and base_score > 0:
            # 确认方向正偏好与实时正权重取较大值，避免重复叠加。
            sc = max(base_score, learned_p) + learned_n
        else:
            sc = base_score + learned_p + learned_n
        if sc >= 0.08:
            pos_scores.append(sc)
            if sc >= 0.12:
                matched_concepts.append(term)
        elif sc <= -0.08:
            neg_scores.append(sc)
            if sc <= -0.12:
                suppressed_concepts.append(term)
    pos_top = sorted(pos_scores, reverse=True)[:3]
    neg_top = sorted(neg_scores)[:3]
    pos_adj = (sum(pos_top) / len(pos_top) * 2.2) if pos_top else 0.0
    concept_adj = max(-1.8, min(2.0, pos_adj + sum(neg_top) * 2.2))
    kw_adj = min(1.0, 0.45 * len(item.get("kw_hits") or ())) - 1.2 * len(item.get("excl_hits") or ())
    st_score = float((type_weights.get(sig_type) or {}).get("score", 0.0))
    st_adj = max(-0.5, min(0.6, st_score * 0.8))
    domain_adj = max(-0.3, min(0.5, (affinity - 0.5) * 1.0))
    fit_weight = float(item.get("fit_weight", 0.0))
    taste_score = round(max(-2.5, min(3.2, concept_adj + st_adj + domain_adj + kw_adj + fit_weight)), 2)

    age_hours = float(item.get("age_hours", 24.0))
    time_adj = 0.3 if age_hours <= 24 else (0.1 if age_hours <= 72 else (-0.3 if age_hours > 168 else 0.0))
    trust_counts = item.get("src_trust_counts")
    if trust_counts is not None and unique_sources:
        tvals = [(trust_counts.get(sid, [0, 0])[0] + 2.0) / (sum(trust_counts.get(sid, [0, 0])) + 4.0) for sid in unique_sources]
        avg_trust = sum(tvals) / len(tvals)
    else:
        avg_trust = 0.5
    snr_adj = ((float(item.get("avg_snr", 65.0)) - 50.0) / 100.0) * 0.25
    proven_hosts = item.get("proven_hosts", lookup["proven_hosts"])
    noisy_hosts = item.get("noisy_hosts", lookup["noisy_hosts"])
    primary_host = (urlsplit(item.get("url") or "").hostname or "").lower()
    host_signal_adj = 0.35 if primary_host in proven_hosts else (-0.45 if primary_host in noisy_hosts else 0.0)
    freshness_score = round(max(-0.6, min(0.6, time_adj + (avg_trust - 0.5) * 0.7 + snr_adj)) + host_signal_adj, 2)

    cal = lookup["calibration"]
    sb = cal.get("source_biases") or {}
    db_map = cal.get("domain_biases") or {}
    fw = cal.get("feature_weights") or {}
    src_vals = [float((sb.get(sid) or {}).get("weight", 0.0)) for sid in unique_sources if sid in sb]
    src_bias = max(-0.75, min(0.75, sum(src_vals) / len(src_vals))) if src_vals else 0.0
    subscope = confirmed_dir or topic_branch
    dom_entry = (db_map.get(f"{domain}|{subscope}") if subscope else None) or db_map.get(f"{domain}|")
    dom_bias = max(-0.55, min(0.55, float((dom_entry or {}).get("weight", 0.0))))
    feat_adj = max(-0.45, min(
        0.45,
        float(fw.get("metrics", 0.0)) * (1.0 if metrics else 0.0)
        + float(fw.get("primary_source", 0.0)) * (1.0 if (is_auth and not is_minor_patch) else 0.0)
        + float(fw.get("depth", 0.0)) * (depth - 2.5) * 0.5,
    ))
    calibration_adj = round(max(-1.2, min(1.2, src_bias + dom_bias + feat_adj)), 2)

    vault_score = float(item.get("vault_score", 0.0))
    anchor_score = float(item.get("anchor_score", 0.0))
    known_penalty = float(item.get("known_penalty", 0.0))
    matched_sleep = _matching_sleep_matches(item, lookup)
    bonuses = {r["id"]: preference_bonus(r) for r in lookup.get("preferences", ())}
    matched_sleep.sort(key=lambda hit: bonuses.get(hit[0], 0.35), reverse=True)
    matched_sleep_rules = [rule_id for rule_id, _ in matched_sleep]
    matched_sleep_quote = next((q for _, q in matched_sleep if q), "")
    matched_shadow = _matching_sleep_matches(item, lookup, shadow=True)
    shadow_sleep_rules = [rule_id for rule_id, _ in matched_shadow]
    shadow_sleep_quote = next((q for _, q in matched_shadow if q), "")
    sleep_scale = max(0.0, min(1.0, float(item.get("sleep_evidence_scale", 1.0))))
    evidence_bonus = round(sleep_scale * bonuses.get(matched_sleep_rules[0], 0.35), 2) if matched_sleep_rules else 0.0
    score = round(
        max(1.0, min(9.9, 2.7 + quality_score + taste_score + vault_score + anchor_score + freshness_score
                     + calibration_adj + evidence_bonus) - known_penalty),
        2,
    )
    return {
        "score": score,
        "quality": quality_score,
        "taste": taste_score,
        "freshness": freshness_score,
        "calibration": calibration_adj,
        "sleep_evidence": evidence_bonus,
        "sleep_rule_ids": [rule_id for rule_id in matched_sleep_rules if rule_id],
        "sleep_evidence_quote": matched_sleep_quote,
        "shadow_sleep_rule_ids": [rule_id for rule_id in shadow_sleep_rules if rule_id],
        "shadow_sleep_evidence_quote": shadow_sleep_quote,
        "host_signal_adj": host_signal_adj,
        "matched_concepts": matched_concepts,
        "suppressed_concepts": suppressed_concepts,
        "topic_entry": topic_entry,
        "is_auth": is_auth,
    }


_HOLDOUT_REL = {"high_value": 3.0, "useful": 2.0, "too_shallow": 1.0, "irrelevant": 0.0}


def _score_evals(evals: list[dict[str, Any]], state: dict[str, Any]) -> list[tuple[float, float, float]]:
    lookup = prepare_taste_lookup(state)
    return [
        (
            score_cluster_with_taste(
                {**ev, "concepts": [normalize_concept(c) or c.lower() for c in (ev.get("concepts") or ())], "baseline_affinity": 0.65},
                lookup,
            )["score"],
            _UTILITY_SCORE.get(ev.get("verdict", ""), 0.0),
            _HOLDOUT_REL.get(ev.get("verdict", ""), 0.0),
        )
        for ev in evals
    ]


def _eval_ranking_objective(evals: list[dict[str, Any]], state: dict[str, Any]) -> float:
    """基于近 30 日人工裁决计算成对排序分离度与 Top-K 效用，作反事实门禁目标函数。"""
    if len(evals) < 4:
        return 0.0
    scored = _score_evals(evals, state)
    pair_sum = 0.0
    pairs = 0
    for i, (si, ui, _) in enumerate(scored):
        for sj, uj, _ in scored[i + 1:]:
            if abs(ui - uj) < 0.25:
                continue
            diff = (si - sj) if ui > uj else (sj - si)
            win = 1.0 if diff > 0.02 else (0.5 if abs(diff) <= 0.02 else 0.0)
            pair_sum += 0.65 * win + 0.35 * max(-1.0, min(1.0, diff / 1.5))
            pairs += 1
    if not pairs:
        return 0.0
    top_k = min(5, len(scored))
    ranked = sorted(scored, key=lambda x: x[0], reverse=True)[:top_k]
    top_util = sum(u for _, u, _ in ranked) / top_k
    return 0.7 * (pair_sum / pairs) + 0.3 * top_util


def _eval_holdout_ranking(evals: list[dict[str, Any]], state: dict[str, Any]) -> tuple[float, float]:
    """计算留出集上的纯排序质量 (成对胜率, 同分期望 NDCG@5)，不受同序分差拉大干扰。"""
    if len(evals) < 4:
        return 0.0, 0.0
    scored = _score_evals(evals, state)
    wins = 0.0
    pairs = 0
    for i, (si, ui, _) in enumerate(scored):
        for sj, uj, _ in scored[i + 1:]:
            if abs(ui - uj) < 0.25:
                continue
            diff = (si - sj) if ui > uj else (sj - si)
            wins += 1.0 if diff > 0.02 else (0.5 if abs(diff) <= 0.02 else 0.0)
            pairs += 1
    win_rate = (wins / pairs) if pairs else 0.0

    # 同分期望 DCG@5：把分差 <= 0.02 的同分桶按桶内平均增益分摊到对应名次，避免假同分或 URL 破平制造伪增益
    ordered = sorted(scored, key=lambda x: x[0], reverse=True)
    k = min(5, len(ordered))
    dcg = 0.0
    idx = 0
    while idx < len(ordered) and idx < k:
        end = idx + 1
        while end < len(ordered) and abs(ordered[end][0] - ordered[idx][0]) <= 0.02:
            end += 1
        avg_gain = sum((2.0 ** r - 1.0) for _, _, r in ordered[idx:end]) / (end - idx)
        for rank in range(idx, min(end, k)):
            dcg += avg_gain / math.log2(rank + 2)
        idx = end
    ideal_rels = sorted((r for _, _, r in scored), reverse=True)[:k]
    idcg = sum((2.0 ** r - 1.0) / math.log2(rank + 2) for rank, r in enumerate(ideal_rels))
    ndcg = (dcg / idcg) if idcg > 0 else 0.0
    return round(win_rate, 6), round(ndcg, 6)


def _normalize_terms(raw_terms: list[str] | None, *, fallback_text: str = "", limit: int = 6) -> list[str]:
    source = list(raw_terms) if raw_terms else extract_concepts(fallback_text, limit=limit)
    seen: set[str] = set()
    out: list[str] = []
    for raw in source:
        norm = normalize_concept(str(raw))
        if not norm:
            low = str(raw).strip().lower()
            norm = low if 2 <= len(low) <= 40 and not low.isdigit() else ""
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
        if len(out) >= limit:
            break
    return out


def _json_obj(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}





def scoped_concepts(state: dict[str, Any]) -> list[dict[str, Any]]:
    forbidden = (state.get("manual_overrides") or {}).get("forgotten_concepts") or {}
    learning = state.get("sleep_learning") or {}
    learned = [entry for entry in (learning.get("concepts") or {}).values()
               if entry.get("polarity") in ("prefer", "suppress") and entry.get("weight")
               and entry.get("day", "") > forbidden.get(entry["term"], "")[:10]]
    rank_penalties = [entry for entry in learning.get("keyword_feedback") or [] if entry["weight"] < 0
                      and entry["latest_vote_at"] > forbidden.get(entry["term"], "")]
    return [*learned, *rank_penalties]
