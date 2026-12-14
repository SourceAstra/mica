"""纯 0-Token 筛选规则引擎（L1 声明式规则链 + 领域实证放行 + L2 后置安全闸门）。

高内聚、低耦合、零 LLM、零 DB：
- 仅依赖 adapters、domain_policy、discovery_preferences 与 source_excerpt 纯函数；
- 所有拦截均返回带 rule_id 的 FilterVerdict，同时保持历史 reason 字面量 100% 兼容；
- 源码中严禁出现任何特定学科/行业的术语、单位、同义词或域名硬编码。
"""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from .adapters import get_adapter_cap, is_primary_source, parse_source_tier, run_pre_filter
from .discovery_preferences import PROFILE_EXCLUDED_REASON, assess_candidate
from .domain_policy import DEFAULT_BLOCKED_URL_PATHS, domain_key
from .source_excerpt import source_ranking_quotes

LEGACY_TASTE_FILTER_PREFIX = "画像降噪 · 命中「"
TASTE_SUPPRESSION_REASON = "手动概念排除"
L1_EXCLUDE_HIT_PREFIX = "命中排除词「"
L1_UNMATCHED_TOPIC_REASON = "未命中活跃专题或核心关注词（0-Token 前置降噪）"
L1_BLOCKED_DOMAIN_PATH_PREFIX = "命中域级黑名单或非正文路径「"
L1_SHORT_EXCERPT_REASON = "摘要过短且非一手来源（0-Token 前置降噪）"

_L1_EXCLUDE_HIT_RE = re.compile(r"命中排除词「([^」]+)」")

# 严格仅保留跨学科通用的营销/招聘/带货/软文噪音；金融/财报/行业词由各领域策略声明
_UNIVERSAL_NOISE_PATTERNS = tuple(
    re.compile(pat, re.I)
    for pat in (
        r"\bmarketplace\s+billing\b",
        r"\bwebinar\b",
        r"\bregister\s+now\b",
        r"\bcall\s+for\s+papers\b",
        r"\bwelcoming\s+.{1,40}\s+to\b",
        r"\bjoins\s+our\s+team\b",
        r"\bhiring\b",
        r"娱乐八卦",
        r"促销活动",
        r"网红带货",
        r"卖课",
        r"招聘启事",
        r"参会邀约",
        r"新品促销",
    )
)

# 商业公关/赞助软文标题（L1 可拦截，豁免 primary）；周报/汇总仅限实证加分内部排除，绝不进 L1 硬拦截
_COMMERCIAL_SPAM_TITLE_RE = re.compile(r"\b(?:press\s+release|sponsored)\b|赞助推广|商业软文", re.I)
_ROUNDUP_TITLE_RE = re.compile(
    r"\b(?:roundup|weekly|digest|newsletter|webinar|press\s+release|sponsored|hype)\b|周报|快讯|盘点|汇总",
    re.I,
)

# 跨学科通用量化与实证底盘（不含任何特定行业单位或工程词；学科增量由 policy.empirical_hints 提供）
_BASE_EMPIRICAL_QUANT_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:%|x)\b|\d+(?:\.\d+)?\s*倍",
    re.I,
)
_BASE_EMPIRICAL_CUES_RE = re.compile(
    r"\b(?:dataset|baseline|outperform|measured|evidence|randomized|cohort|statistically|open-?source)\b"
    r"|实测|对照|样本|统计|原文|实证|开源",
    re.I,
)

_STOP_BRANCH_WORDS = frozenset({
    "the", "and", "for", "with", "from", "into", "that", "this", "over", "under", "via",
    "与", "的", "及", "中", "和", "面向", "基于", "时代", "之争", "与可", "基础", "经典",
})


@dataclass(frozen=True)
class FilterVerdict:
    rule_id: str
    reason: str
    reopenable: bool = False


def extract_l1_excluded_term(reason: str) -> str:
    """从 L1 降噪理由中解析命中的排除词；未命中返回空串。"""
    m = _L1_EXCLUDE_HIT_RE.search(reason or "")
    return m.group(1).strip() if m else ""


def l1_can_reopen(reason: str) -> bool:
    """识别可随画像或领域策略变化而放行的历史前置拒绝。"""
    return reason == PROFILE_EXCLUDED_REASON or reason.startswith((
        TASTE_SUPPRESSION_REASON + " · ",
        LEGACY_TASTE_FILTER_PREFIX,
        L1_EXCLUDE_HIT_PREFIX,
        "未命中活跃专题或核心关注词",
        L1_BLOCKED_DOMAIN_PATH_PREFIX,
        L1_SHORT_EXCERPT_REASON,
        "命中通用营销/招聘/公告噪音「earnings call」",
    ))


def _match_term(term: str, text_lower: str) -> bool:
    clean = term.strip().casefold()
    if not clean or len(clean) < 2:
        return False
    if clean.isascii():
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(clean)}(?![a-z0-9])", text_lower))
    return clean in text_lower


def taste_suppression(row: Any, context: dict[str, Any]) -> str:
    text = f"{row['title']} {row['excerpt'] or ''}".casefold()
    term = next(
        (rule["term"] for rule in context.get("hard_suppressions", [])
         if rule.get("manual") and _match_term(rule["term"], text)),
        "",
    )
    return f"{TASTE_SUPPRESSION_REASON} · 命中「{term}」" if term else ""


def _extract_positive_terms(
    high_kws: list[str],
    taste_context: dict[str, Any] | None,
    term_synonyms: dict[str, list[str]] | None = None,
) -> list[str]:
    terms: dict[str, None] = {}
    for kw in high_kws:
        k = str(kw).strip()
        if len(k) >= 2:
            terms[k] = None
    if taste_context:
        for kw in taste_context.get("preferred_concepts") or []:
            k = str(kw).strip()
            if len(k) >= 2:
                terms[k] = None
        for b in taste_context.get("branches") or []:
            text = f"{b.get('domain', '')} {b.get('name', '')}"
            for tok in re.findall(r"[a-zA-Z0-9][a-zA-Z0-9.+-]{1,24}|[\u4e00-\u9fff]{2,24}", text):
                low = tok.casefold()
                if low not in _STOP_BRANCH_WORDS and len(low) >= 2:
                    terms[tok] = None
        for anchor in taste_context.get("active_anchors") or []:
            for tok in re.findall(r"[a-zA-Z0-9][a-zA-Z0-9.+-]{1,24}|[\u4e00-\u9fff]{2,24}", str(anchor)):
                low = tok.casefold()
                if low not in _STOP_BRANCH_WORDS and len(low) >= 2:
                    terms[tok] = None
    syn_map = term_synonyms if isinstance(term_synonyms, dict) else {}
    if syn_map:
        for term in list(terms):
            for syn in syn_map.get(term.casefold()) or ():
                if str(syn).strip():
                    terms.setdefault(str(syn).strip(), None)
    return list(terms.keys())


@functools.lru_cache(maxsize=128)
def _compile_regex_cached(pattern: str) -> re.Pattern[str] | None:
    try:
        return re.compile(pattern, re.I)
    except re.error:
        return None


def _row_get(row: Any, key: str, default: Any = "") -> Any:
    if isinstance(row, dict):
        return row.get(key, default)
    fields = row.keys() if hasattr(row, "keys") else ()
    return row[key] if key in fields else default


def _match_blocked_domain_or_path(url: str, policy: dict[str, Any], *, primary: bool, locked: bool) -> str:
    if not url:
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    host = (parts.netloc or "").split(":", 1)[0].strip().lower().removeprefix("www.")
    for blocked in policy.get("blocked_domains") or ():
        dom = str(blocked).strip().lower().lstrip(".").removeprefix("www.")
        if dom and (host == dom or host.endswith(f".{dom}")):
            return dom
    if primary or locked:
        return ""
    path = (parts.path or "").lower()
    if not path or path == "/":
        return ""
    paths = policy.get("blocked_url_paths")
    if paths is None:
        paths = DEFAULT_BLOCKED_URL_PATHS
    for raw_seg in paths:
        seg = str(raw_seg).strip().lower().strip("/")
        if not seg:
            continue
        if re.search(rf"(?:^|/){re.escape(seg)}(?:/|$)", path):
            return f"/{seg}"
    return ""


def empirical_l1_admission_score(row: Any, policy: dict[str, Any] | None = None) -> int:
    """对仅缺关键词而被 L1 拦截的候选评估领域实证信号强度（兼容单参调用）。"""
    title, excerpt = str(_row_get(row, "title") or ""), str(_row_get(row, "excerpt") or "")
    if not title or _ROUNDUP_TITLE_RE.search(title):
        return 0
    text = f"{title} {excerpt[:800]}"
    text_lower = text.casefold()

    q_hits = {m.group(0).casefold() for m in _BASE_EMPIRICAL_QUANT_RE.finditer(text)}
    e_hits = {m.group(0).casefold() for m in _BASE_EMPIRICAL_CUES_RE.finditer(text)}

    hints = (policy or {}).get("empirical_hints") if isinstance(policy, dict) else None
    if isinstance(hints, dict):
        for pat in hints.get("quant_patterns") or ():
            compiled = _compile_regex_cached(str(pat))
            if compiled is not None:
                q_hits.update(m.group(0).casefold() for m in compiled.finditer(text))
        for cue in hints.get("cues") or ():
            if _match_term(str(cue), text_lower):
                e_hits.add(str(cue).strip().casefold())

    q, e = len(q_hits), len(e_hits)
    adapter = str(_row_get(row, "adapter") or "")
    tier = parse_source_tier(_row_get(row, "source_config_json"))
    primary = is_primary_source(adapter, tier)
    if not ((q >= 1 and e >= 1) or (q >= 2 and len(excerpt.strip()) >= 120)):
        return 3 if primary and source_ranking_quotes(excerpt) else 0
    sc = min(2, q) + min(3, e) + int(primary)
    return sc if sc >= 3 else 0


def select_l1_empirical_admissions(
    blocked: list[tuple[int, Any, str]],
    *,
    total_count: int,
    policies: dict[str, dict[str, Any]] | None = None,
) -> set[int]:
    """为仅缺关键词但含可信实证的候选分配少量二筛配额（硬噪音/排除项仍拦截）。"""
    if total_count <= 0 or not blocked:
        return set()
    scored: list[tuple[int, int]] = []
    for idx, row, reason in blocked:
        if reason != L1_UNMATCHED_TOPIC_REASON:
            continue
        dom = str(_row_get(row, "domain") or "")
        pol = (policies.get(dom) or {}).get("policy") if policies else None
        sc = empirical_l1_admission_score(row, policy=pol)
        if sc >= 3:
            scored.append((sc, idx))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return {idx for _, idx in scored[: min(3, max(1, total_count // 12))]}


def evaluate_l1_verdict(
    row: Any,
    config: dict[str, Any],
    *,
    taste_context: dict[str, Any] | None = None,
    discovery_profile: dict[str, Any] | None = None,
) -> tuple[FilterVerdict | None, Any]:
    """L1 0-Token 声明式规则链（SSOT）：返回 (FilterVerdict 或 None, assess_candidate 结果)。"""
    taste_context = taste_context or {}
    title = str(_row_get(row, "title") or "")
    excerpt = str(_row_get(row, "excerpt") or "")
    adapter = str(_row_get(row, "adapter") or "")
    url = str(_row_get(row, "url") or "")
    domain = str(_row_get(row, "domain") or "")
    tier = parse_source_tier(_row_get(row, "source_config_json"))
    primary = is_primary_source(adapter, tier)
    locked = bool(_row_get(row, "source_locked", False) or _row_get(row, "locked", False))

    policy = config.get("policy") or {}
    excludes = [str(word).casefold() for word in (config.get("exclude_keywords") or [])]
    high_kws = list(config.get("high_keywords") or [])
    gate_mode = str(policy.get("positive_gate_mode") or "broad_sources")
    broad_patterns = [str(p).strip().lower() for p in (policy.get("broad_source_patterns") or []) if str(p).strip()]
    head_lower = f"{title} {excerpt[:400]}".casefold()

    # 规则 1：人物画像显式排除
    fit = assess_candidate(row, discovery_profile or {})
    if fit.status == "excluded":
        return FilterVerdict("l1.profile_excluded", fit.reason, reopenable=True), fit

    # 规则 2：适配器声明式前置过滤（如 git_releases 的 CI/补丁噪音）
    if url:
        pre_reason = run_pre_filter(adapter, url, excerpt, title)
        if pre_reason:
            return FilterVerdict("l1.adapter_prefilter", pre_reason, reopenable=False), fit

    # 规则 3：确定性域级黑名单域名与非正文路径（路径拦截豁免 primary 与 locked=1 源）
    blocked_hit = _match_blocked_domain_or_path(url, policy, primary=primary, locked=locked)
    if blocked_hit:
        return FilterVerdict(
            "l1.blocked_domain_path",
            f"{L1_BLOCKED_DOMAIN_PATH_PREFIX}{blocked_hit}」（0-Token 前置降噪）",
            reopenable=True,
        ), fit

    # 规则 4：可选最短摘要阈值（默认 0 关闭，豁免 primary 源）
    min_chars = int(policy.get("min_excerpt_chars") or 0)
    if min_chars > 0 and not primary and len(excerpt.strip()) < min_chars:
        return FilterVerdict("l1.short_excerpt", L1_SHORT_EXCERPT_REASON, reopenable=True), fit

    # 规则 5：中英双语领域排除词（未归类或跨领域严禁误套）
    raw_dom = domain.strip()
    domain_assigned = bool(raw_dom) and raw_dom.casefold() not in ("unclassified", "unknown", "pending", "none")
    scoped_dom = str(config.get("domain") or policy.get("domain") or "").strip()
    allow_domain_excludes = domain_assigned and (not scoped_dom or domain_key(raw_dom) == domain_key(scoped_dom))
    hit = next((word for word in excludes if _match_term(word, head_lower)), None) if allow_domain_excludes else None
    if hit:
        return FilterVerdict("l1.exclude_keyword", f"{L1_EXCLUDE_HIT_PREFIX}{hit}」（0-Token 前置降噪）", reopenable=True), fit

    # 规则 6：用户手动概念抑制
    suppression = taste_suppression(row, taste_context)
    if suppression:
        return FilterVerdict("l1.taste_suppress", suppression, reopenable=True), fit

    # 规则 7：跨学科通用营销/招聘/带货/商业软文（不含财经/行业词，商业标题豁免 primary）
    gen_hit = next((pat.search(head_lower) for pat in _UNIVERSAL_NOISE_PATTERNS if pat.search(head_lower)), None)
    if gen_hit:
        return FilterVerdict(
            "l1.universal_spam",
            f"命中通用营销/招聘/公告噪音「{gen_hit.group(0)}」（0-Token 前置降噪）",
            reopenable=False,
        ), fit
    if not primary:
        spam_title = _COMMERCIAL_SPAM_TITLE_RE.search(title)
        if spam_title:
            return FilterVerdict(
                "l1.universal_spam",
                f"命中通用营销/招聘/公告噪音「{spam_title.group(0)}」（0-Token 前置降噪）",
                reopenable=False,
            ), fit

    # 规则 8：宽泛来源正向专题相关性门禁（同义词由 policy.term_synonyms 动态注入）
    scoped_taste = {
        **taste_context,
        "branches": [
            branch for branch in (taste_context.get("branches") or [])
            if domain_key(branch.get("domain")) == domain_key(domain)
        ],
    }
    positive_terms = _extract_positive_terms(high_kws, scoped_taste, policy.get("term_synonyms"))
    probe_text = f"{title} {excerpt[:600]}".casefold()
    url_low = url.lower()
    is_broad = get_adapter_cap(adapter).is_broad_source or any(pat in url_low for pat in broad_patterns)
    apply_pos_gate = (gate_mode == "all") or (gate_mode == "broad_sources" and is_broad)
    if apply_pos_gate and not (fit.direction_id or fit.weak_match) and len(positive_terms) >= 4:
        domain_tokens = [
            t for t in re.findall(r"[a-zA-Z0-9]{2,}|[\u4e00-\u9fff]{2,24}", domain)
            if t.casefold() not in _STOP_BRANCH_WORDS
        ]
        if not any(_match_term(t, probe_text) for t in positive_terms) and not any(
            _match_term(t, probe_text) for t in domain_tokens
        ):
            return FilterVerdict("l1.unmatched_topic", L1_UNMATCHED_TOPIC_REASON, reopenable=True), fit

    return None, fit


def evaluate_l1_noise(
    row: Any,
    config: dict[str, Any],
    *,
    taste_context: dict[str, Any] | None = None,
    discovery_profile: dict[str, Any] | None = None,
) -> tuple[str | None, Any]:
    """L1 0-Token 前置降噪原语（返回 (reason 或 None, fit)，保持全仓调用签名兼容）。"""
    verdict, fit = evaluate_l1_verdict(
        row, config, taste_context=taste_context, discovery_profile=discovery_profile,
    )
    return (verdict.reason if verdict else None), fit


def evaluate_l2_verdict(
    brief_data: dict[str, Any],
    policy: dict[str, Any],
    *,
    confirmed_focus: bool = False,
    raw_reason: str = "",
) -> FilterVerdict | None:
    """L2 代码硬门槛原语（SSOT）：返回结构化 FilterVerdict 或 None。"""
    min_rel = float(policy.get("min_relevance", 3.0))
    min_dep = int(policy.get("min_depth", 2))
    drop_routine = bool(policy.get("drop_routine_signals", True))
    drop_shallow_sec = bool(policy.get("drop_shallow_secondary", True))
    evidence_level = str(brief_data.get("evidence_level") or "").strip().lower()
    try:
        relevance = float(brief_data.get("relevance", 0.0))
    except (TypeError, ValueError):
        relevance = 0.0
    try:
        depth = int(brief_data.get("depth", 0))
    except (TypeError, ValueError):
        depth = 0
    signal_type = str(brief_data.get("signal_type") or "").strip().lower()

    if evidence_level == "noise":
        suffix = f"（{raw_reason[:80]}）" if raw_reason else ""
        return FilterVerdict("l2.noise", f"证据等级判定为噪音/软文，已自动过滤{suffix}")
    if relevance < min_rel or (depth < min_dep and not confirmed_focus):
        return FilterVerdict("l2.below_floor", f"相关性({relevance})或深度({depth})低于配置底线({min_rel}/{min_dep})")
    if drop_routine and signal_type == "routine" and relevance < max(min_rel + 0.8, 3.8):
        return FilterVerdict("l2.routine", "例行常规动态，无显著认知增量")
    if drop_shallow_sec and evidence_level == "secondary" and depth <= 2 and relevance < min_rel + 0.5:
        core_result = str(brief_data.get("core_result") or "").strip()
        key_points = [p for p in (brief_data.get("key_points") or []) if str(p).strip()]
        if not core_result and not key_points:
            return FilterVerdict("l2.shallow_secondary", "浅层二手动态且缺乏核心结论与原文依据")
    return None


def evaluate_l2_gate(
    brief_data: dict[str, Any],
    policy: dict[str, Any],
    *,
    confirmed_focus: bool = False,
    raw_reason: str = "",
) -> str | None:
    """L2 代码硬门槛原语（返回 reason 或 None，保持全仓调用签名兼容）。"""
    verdict = evaluate_l2_verdict(brief_data, policy, confirmed_focus=confirmed_focus, raw_reason=raw_reason)
    return verdict.reason if verdict else None
