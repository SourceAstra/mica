"""Resolve saved domain overrides on top of the workspace policy."""

from collections.abc import Iterable
from typing import Any
from unicodedata import normalize

_SECTIONS = ("prompts", "policy")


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


def policy_for(record: dict[str, Any], domain: str | None = None) -> dict[str, Any]:
    shared = record.get("value") or {}
    overrides = domain_override(record, domain)
    if not overrides:
        return shared
    value = {**shared, **overrides}
    for section in _SECTIONS:
        value[section] = {**(shared.get(section) or {}), **(overrides.get(section) or {})}
    return value


def policy_difference(shared: dict[str, Any], value: dict[str, Any]) -> dict[str, Any]:
    overrides = {key: item for key, item in value.items() if key not in _SECTIONS and shared.get(key) != item}
    for section in _SECTIONS:
        base = shared.get(section) or {}
        difference = {key: item for key, item in (value.get(section) or {}).items() if base.get(key) != item}
        if difference:
            overrides[section] = difference
    return overrides
