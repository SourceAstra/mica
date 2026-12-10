"""Resolve saved domain overrides on top of the workspace policy."""

from collections.abc import Iterable
from typing import Any
from unicodedata import normalize

_SECTIONS = ("prompts", "policy")
_DELTA_LIST_FIELDS = ("exclude_keywords",)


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
    if not overrides:
        return shared
    value = {**shared, **overrides}
    for field in _DELTA_LIST_FIELDS:
        add_key = f"{field}_add"
        rem_key = f"{field}_remove"
        if add_key in overrides or rem_key in overrides:
            value[field] = _apply_delta_list(
                list(shared.get(field) or []),
                list(overrides.get(add_key) or []),
                list(overrides.get(rem_key) or []),
            )
            value.pop(add_key, None)
            value.pop(rem_key, None)
    for section in _SECTIONS:
        value[section] = {**(shared.get(section) or {}), **(overrides.get(section) or {})}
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
