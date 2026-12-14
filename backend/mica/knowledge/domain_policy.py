"""领域策略单一事实源（SSOT）：Schema、归一化保底、嵌套合并与目录基线解析。

合并优先级（由低到高）：
Layer 0: DEFAULT_DOMAIN_POLICY（领域无关全局默认）
Layer 1: 目录/扩展包 [domain.policy] 只读基线（老用户零迁移自动继承）
Layer 2: 工作区共享策略 shared + 领域覆盖 overrides（用户配置绝对优先）
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any
from unicodedata import normalize
from urllib.parse import urlsplit

_SECTIONS = ("prompts", "policy")
_DELTA_LIST_FIELDS = ("exclude_keywords",)
_NESTED_POLICY_KEYS = ("evidence_rubric", "empirical_hints", "term_synonyms")

DEFAULT_BLOCKED_URL_PATHS: tuple[str, ...] = (
    "/jobs/",
    "/careers/",
    "/pricing",
    "/webinar",
    "/register",
)

DEFAULT_DOMAIN_POLICY: dict[str, Any] = {
    "positive_gate_mode": "broad_sources",  # "broad_sources" | "all" | "off"
    "broad_source_patterns": [],
    "min_relevance": 3.0,
    "min_depth": 2,
    "dedup_threshold": 0.78,
    "drop_routine_signals": True,
    "drop_shallow_secondary": True,
    "min_excerpt_chars": 0,  # 0=关闭，不主动拦截既有短摘源
    "blocked_domains": [],
    "blocked_url_paths": list(DEFAULT_BLOCKED_URL_PATHS),
    "evidence_rubric": {
        "primary_examples": "",
        "depth_scale": "",
        "pseudo_evidence": "",
    },
    "empirical_hints": {
        "quant_patterns": [],
        "cues": [],
    },
    "term_synonyms": {},
    "academic_engine": "auto",  # "auto" | "pubmed" | "arxiv" | "both" | "none"
    "audit_pass_score": 8.0,
    "audit_weights": {"accuracy": 30, "rigor": 25, "depth": 25, "clarity": 20},
    "doc_types": [
        {"id": "tech_doc", "label": "专业文档 / 报告", "rubric": "侧重核心依据、参数/样本口径统一、边界条件与落地可执行性。"},
        {"id": "architecture_rfc", "label": "深度方案 / 规范 / 路径", "rubric": "侧重关键权衡取舍、风险与边界/禁忌披露、验证标准与回退机制。"},
        {"id": "paper_review", "label": "文献 / 论文精读", "rubric": "侧重用本领域专业语言直观讲透核心机制、前置假设、样本与实验局限。"},
        {"id": "comparison", "label": "多方案 / 路线对比", "rubric": "侧重同一任务与测量口径下正面对比、量化指标对齐、代价与适用拐点。"},
        {"id": "wechat_article", "label": "深度长文 / 公众科普", "rubric": "侧重首段直击核心问题、结构节奏清晰、专业严谨与可读性平衡。"},
    ],
}


def _clamp_num(raw: Any, low: float, high: float, default: float, *, as_int: bool = False) -> Any:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        val = max(low, min(high, float(raw)))
        return int(round(val)) if as_int else round(val, 2)
    return int(default) if as_int else default


def _clean_str_list(raw: Any, *, lower: bool = False, max_items: int = 30, max_len: int = 100) -> list[str]:
    if isinstance(raw, str):
        items = [s.strip() for s in re.split(r"[,，、\n]+", raw) if s.strip()]
    elif isinstance(raw, list):
        items = [str(s).strip() for s in raw if str(s).strip()]
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        val = (item.lower() if lower else item)[:max_len]
        key = val.casefold()
        if val and key not in seen:
            out.append(val)
            seen.add(key)
        if len(out) >= max_items:
            break
    return out


def _clean_domain_list(raw: Any) -> list[str]:
    hosts: list[str] = []
    seen: set[str] = set()
    for item in _clean_str_list(raw, lower=True, max_items=50, max_len=120):
        try:
            host = urlsplit(item if "://" in item else f"https://{item}").netloc or item
        except ValueError:
            continue
        host = host.split(":", 1)[0].strip().lstrip(".").removeprefix("www.")
        if host and "." in host and host not in seen:
            hosts.append(host)
            seen.add(host)
    return hosts


# 拒绝反向引用、分组内含无界量词再被无界重复、过大重复上限（灾难性回溯来源）。
_UNSAFE_REGEX_RE = re.compile(r"\\[1-9]|\((?:[^()\\]|\\.)*[+*](?:[^()\\]|\\.)*\)(?:[+*]|\{\d+,\})|\{\d{3,}")


def _clean_regex_list(raw: Any) -> list[str]:
    items = raw if isinstance(raw, list) else ([raw] if isinstance(raw, str) else [])
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        pat = str(item or "").strip()
        if not pat or len(pat) > 160 or pat in seen or _UNSAFE_REGEX_RE.search(pat):
            continue
        try:
            re.compile(pat, re.I)
        except re.error:
            continue
        out.append(pat)
        seen.add(pat)
        if len(out) >= 12:
            break
    return out


def _normalize_rubric(raw: Any, fallback: dict[str, str] | None = None) -> dict[str, str]:
    fb = fallback if isinstance(fallback, dict) else {}
    src = raw if isinstance(raw, dict) else {}
    out: dict[str, str] = {}
    for key in ("primary_examples", "depth_scale", "pseudo_evidence"):
        if key in src:
            out[key] = str(src.get(key) or "").strip()[:300]
        else:
            out[key] = str(fb.get(key) or "").strip()[:300]
    return out


def _normalize_empirical_hints(raw: Any, fallback: dict[str, Any] | None = None) -> dict[str, list[str]]:
    fb = fallback if isinstance(fallback, dict) else {}
    src = raw if isinstance(raw, dict) else {}
    q_raw = src["quant_patterns"] if "quant_patterns" in src else fb.get("quant_patterns")
    c_raw = src["cues"] if "cues" in src else fb.get("cues")
    return {
        "quant_patterns": _clean_regex_list(q_raw),
        "cues": _clean_str_list(c_raw, lower=False, max_items=30, max_len=60),
    }


def _normalize_term_synonyms(raw: Any, fallback: dict[str, Any] | None = None) -> dict[str, list[str]]:
    src = raw if isinstance(raw, dict) else (fallback if isinstance(fallback, dict) else {})
    out: dict[str, list[str]] = {}
    for k, v in src.items():
        key = str(k).strip().casefold()[:40]
        if len(key) < 2:
            continue
        vals = _clean_str_list(v, lower=True, max_items=8, max_len=60)
        if vals:
            out[key] = vals
        if len(out) >= 40:
            break
    return out


def normalize_domain_policy(raw: Any, *, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    """校验并归一化领域策略；当 raw 省略某新字段时自动继承 fallback，防止前端/睡梦部分提交擦除配置。"""
    src = raw if isinstance(raw, dict) else {}
    fb = fallback if isinstance(fallback, dict) else {}

    gate_mode = str(src.get("positive_gate_mode") or fb.get("positive_gate_mode") or DEFAULT_DOMAIN_POLICY["positive_gate_mode"]).strip()
    if gate_mode not in ("broad_sources", "all", "off"):
        gate_mode = "broad_sources"
    acad = str(src.get("academic_engine") or fb.get("academic_engine") or DEFAULT_DOMAIN_POLICY["academic_engine"]).strip().lower()
    if acad not in ("auto", "pubmed", "arxiv", "both", "none"):
        acad = "auto"

    dedup_pats = (
        _clean_str_list(src.get("broad_source_patterns"), lower=True, max_items=30, max_len=100)
        if "broad_source_patterns" in src
        else _clean_str_list(fb.get("broad_source_patterns"), lower=True, max_items=30, max_len=100)
    )
    blocked_domains = (
        _clean_domain_list(src.get("blocked_domains"))
        if "blocked_domains" in src
        else _clean_domain_list(fb.get("blocked_domains"))
    )
    if "blocked_url_paths" in src:
        blocked_paths = _clean_str_list(src.get("blocked_url_paths"), lower=True, max_items=30, max_len=80)
    elif "blocked_url_paths" in fb:
        blocked_paths = _clean_str_list(fb.get("blocked_url_paths"), lower=True, max_items=30, max_len=80)
    else:
        blocked_paths = list(DEFAULT_BLOCKED_URL_PATHS)

    default_docs = {d["id"]: dict(d) for d in DEFAULT_DOMAIN_POLICY["doc_types"]}
    raw_docs = src.get("doc_types") if "doc_types" in src else fb.get("doc_types")
    merged_docs: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    if isinstance(raw_docs, list):
        for item in raw_docs:
            if not isinstance(item, dict):
                continue
            did = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(item.get("id") or "").strip()).strip("_")[:40]
            if not did or did in seen_ids:
                continue
            dflt = default_docs.get(did, {"label": did, "rubric": ""})
            label = str(item.get("label") or dflt["label"]).strip()[:60] or dflt["label"]
            rubric = str(item.get("rubric") or dflt["rubric"]).strip()[:400]
            merged_docs.append({"id": did, "label": label, "rubric": rubric})
            seen_ids.add(did)
            if len(merged_docs) >= 12:
                break
    for did, dflt in default_docs.items():
        if did not in seen_ids and not raw_docs:
            merged_docs.append(dict(dflt))
    if not merged_docs:
        merged_docs = [dict(d) for d in DEFAULT_DOMAIN_POLICY["doc_types"]]

    def _bool(key: str, default: bool) -> bool:
        if isinstance(src.get(key), bool):
            return src[key]
        if isinstance(fb.get(key), bool):
            return fb[key]
        return default

    raw_weights = src.get("audit_weights") if isinstance(src.get("audit_weights"), dict) else (
        fb.get("audit_weights") if isinstance(fb.get("audit_weights"), dict) else {}
    )
    default_weights = DEFAULT_DOMAIN_POLICY["audit_weights"]
    audit_weights = {
        k: _clamp_num(raw_weights.get(k), 0, 100, default_weights[k], as_int=True)
        for k in default_weights
    }
    if sum(audit_weights.values()) <= 0:
        audit_weights = dict(default_weights)

    return {
        "positive_gate_mode": gate_mode,
        "broad_source_patterns": dedup_pats,
        "min_relevance": _clamp_num(src.get("min_relevance", fb.get("min_relevance")), 0.0, 5.0, 3.0),
        "min_depth": _clamp_num(src.get("min_depth", fb.get("min_depth")), 1, 4, 2, as_int=True),
        "dedup_threshold": _clamp_num(
            src.get("dedup_threshold", fb.get("dedup_threshold")),
            0.5,
            0.98,
            DEFAULT_DOMAIN_POLICY["dedup_threshold"],
        ),
        "drop_routine_signals": _bool("drop_routine_signals", True),
        "drop_shallow_secondary": _bool("drop_shallow_secondary", True),
        "min_excerpt_chars": _clamp_num(src.get("min_excerpt_chars", fb.get("min_excerpt_chars")), 0, 500, 0, as_int=True),
        "blocked_domains": blocked_domains,
        "blocked_url_paths": blocked_paths,
        "evidence_rubric": _normalize_rubric(src.get("evidence_rubric"), fb.get("evidence_rubric")),
        "empirical_hints": _normalize_empirical_hints(src.get("empirical_hints"), fb.get("empirical_hints")),
        "term_synonyms": _normalize_term_synonyms(
            src["term_synonyms"] if "term_synonyms" in src else None,
            fb.get("term_synonyms"),
        ),
        "academic_engine": acad,
        "audit_pass_score": _clamp_num(src.get("audit_pass_score", fb.get("audit_pass_score")), 5.0, 9.8, 8.0),
        "audit_weights": audit_weights,
        "doc_types": merged_docs,
    }


def merge_policy_dicts(base: dict[str, Any], overlay: dict[str, Any], *, explicit_override: bool = False) -> dict[str, Any]:
    """合并两层 policy 字典；对 evidence_rubric / empirical_hints / term_synonyms 做 1 层递归合并。"""
    if not base:
        return dict(overlay or {})
    if not overlay:
        return dict(base)
    merged = dict(base)
    for key, val in overlay.items():
        if key == "evidence_rubric" and isinstance(val, dict):
            prev = dict(merged.get(key) or {}) if isinstance(merged.get(key), dict) else {}
            for sk, sv in val.items():
                if isinstance(sv, str) and (sv.strip() or explicit_override):
                    prev[sk] = sv
            merged[key] = prev
        elif key == "empirical_hints" and isinstance(val, dict):
            prev = dict(merged.get(key) or {}) if isinstance(merged.get(key), dict) else {}
            for sk in ("quant_patterns", "cues"):
                if sk in val and (val[sk] or explicit_override):
                    prev[sk] = list(val[sk])
            merged[key] = prev
        elif key == "term_synonyms" and isinstance(val, dict):
            prev = dict(merged.get(key) or {}) if isinstance(merged.get(key), dict) else {}
            if val or explicit_override:
                merged[key] = {**prev, **val} if not (explicit_override and not val) else {}
        elif key in ("blocked_domains", "broad_source_patterns") and isinstance(val, list):
            if val or explicit_override:
                merged[key] = list(val)
        elif key == "blocked_url_paths" and isinstance(val, list):
            if explicit_override or key not in merged or val != list(DEFAULT_BLOCKED_URL_PATHS):
                merged[key] = list(val)
        elif val is not None:
            if explicit_override or key not in merged or val != DEFAULT_DOMAIN_POLICY.get(key):
                merged[key] = val
    return merged


def _catalog_policy_baseline(domain: str | None) -> dict[str, Any]:
    if not (domain or "").strip():
        return {}
    try:
        from mica.packs.catalog import domain_policy_baseline
        return domain_policy_baseline(domain)
    except Exception:  # pragma: no cover - 目录未加载时静默回退
        return {}


def domain_key(domain: str | None) -> str:
    return normalize("NFC", (domain or "").strip()).casefold()


def single_policy_domain(domains: Iterable[str | None]) -> str:
    names = {domain_key(name): (name or "").strip() for name in domains}
    if len(names) != 1 or "" in names or "未分类" in names:
        return ""
    return next(iter(names.values()))


def domain_override(record: dict[str, Any], domain: str | None) -> dict[str, Any]:
    key = domain_key(domain)
    confirmed = record.get("confirmed_domains")
    if confirmed is not None and key not in confirmed:
        return {}
    return (record.get("overrides") or {}).get(key) or {}


def _apply_delta_list(shared_items: list[Any], added: list[Any], removed: list[Any]) -> list[str]:
    removed_cf = {str(w).strip().casefold() for w in removed if str(w).strip()}
    result: list[str] = []
    seen: set[str] = set()
    for item in shared_items:
        text = str(item).strip()
        cf = text.casefold()
        if text and cf not in removed_cf and cf not in seen:
            result.append(text)
            seen.add(cf)
    for item in added:
        text = str(item).strip()
        cf = text.casefold()
        if text and cf not in seen:
            result.append(text)
            seen.add(cf)
    return result


def policy_for(record: dict[str, Any], domain: str | None = None) -> dict[str, Any]:
    shared = record.get("value") or {}
    overrides = domain_override(record, domain)
    pack_policy = _catalog_policy_baseline(domain)

    if not overrides and not pack_policy:
        return shared

    value = {**shared, **overrides} if overrides else dict(shared)
    for field in _DELTA_LIST_FIELDS:
        add_key = f"{field}_add"
        rem_key = f"{field}_remove"
        if overrides and (add_key in overrides or rem_key in overrides):
            value[field] = _apply_delta_list(
                list(shared.get(field) or []),
                list(overrides.get(add_key) or []),
                list(overrides.get(rem_key) or []),
            )
            value.pop(add_key, None)
            value.pop(rem_key, None)

    if overrides:
        value["prompts"] = {**(shared.get("prompts") or {}), **(overrides.get("prompts") or {})}

    # Layer 1 (catalog [domain.policy]) -> Layer 2a (shared.policy) -> Layer 2b (overrides.policy)
    eff_policy = merge_policy_dicts(pack_policy, shared.get("policy") or {}, explicit_override=False)
    if overrides and isinstance(overrides.get("policy"), dict):
        eff_policy = merge_policy_dicts(eff_policy, overrides["policy"], explicit_override=True)
    value["policy"] = eff_policy
    return value


def policy_difference(shared: dict[str, Any], value: dict[str, Any]) -> dict[str, Any]:
    overrides: dict[str, Any] = {}
    for key, item in value.items():
        if key in _SECTIONS:
            continue
        if key in _DELTA_LIST_FIELDS and isinstance(item, list):
            base_list = [str(w).strip() for w in (shared.get(key) or []) if str(w).strip()]
            val_list = [str(w).strip() for w in item if str(w).strip()]
            base_cf = {w.casefold() for w in base_list}
            val_cf = {w.casefold() for w in val_list}
            added = [w for w in val_list if w.casefold() not in base_cf]
            removed = [w for w in base_list if w.casefold() not in val_cf]
            if added:
                overrides[f"{key}_add"] = added
            if removed:
                overrides[f"{key}_remove"] = removed
            continue
        if shared.get(key) != item:
            overrides[key] = item
    for section in _SECTIONS:
        base = shared.get(section) or {}
        difference = {key: item for key, item in (value.get(section) or {}).items() if base.get(key) != item}
        if difference:
            overrides[section] = difference
    return overrides
