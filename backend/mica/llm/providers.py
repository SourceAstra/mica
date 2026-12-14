"""L1 声明式大模型厂商配置注册表（TOML/JSON 配置文件热加载，零代码改动接入新厂商）。"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import threading
import tomllib
from typing import Any
from urllib.parse import urlsplit

from mica.core.ext import HotDirectoryLoader
from mica.knowledge.model_pricing import normalize_custom_pricing, set_provider_pricing
from mica.knowledge.model_reasoning import (
    Control,
    set_provider_reasoning,
)


@dataclass(frozen=True)
class LLMProviderSpec:
    id: str
    name: str
    provider: str
    protocol: str
    base_url: str
    default_env: str = ""
    default_user_agent: str = ""
    default_model_id: str = ""
    offer_label: str = ""
    hosts: tuple[str, ...] = ()
    reasoning_rules: tuple[dict[str, Any], ...] = ()
    pricing: tuple[dict[str, Any], ...] = ()
    source: str = "builtin"
    extra: dict[str, Any] = field(default_factory=dict)

    def to_preset_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "provider": self.provider,
            "protocol": self.protocol,
            "base_url": self.base_url,
            "default_env": self.default_env,
        }
        if self.default_user_agent:
            out["default_user_agent"] = self.default_user_agent
        if self.default_model_id:
            out["default_model_id"] = self.default_model_id
        if self.offer_label:
            out["offer_label"] = self.offer_label
        if self.extra:
            for k, v in self.extra.items():
                if k not in out:
                    out[k] = v
        return out


_LOCK = threading.RLock()
_BUILTIN_PROVIDERS: dict[str, LLMProviderSpec] = {}
_CUSTOM_PROVIDERS: dict[str, LLMProviderSpec] = {}
_FILE_PROVIDERS: dict[str, LLMProviderSpec] = {}
_DIR_LOADERS: dict[str, tuple[HotDirectoryLoader[list[LLMProviderSpec]], HotDirectoryLoader[list[LLMProviderSpec]]]] = {}
_DIR_PROVIDER_IDS: dict[str, set[str]] = {}


def _pricing_float(pr: dict[str, Any], primary: str, alias: str, default: float) -> float:
    if primary in pr and pr[primary] is not None:
        return float(pr[primary])
    if alias in pr and pr[alias] is not None:
        return float(pr[alias])
    return float(default)


def _coerce_spec(raw: dict[str, Any], *, source: str) -> LLMProviderSpec:
    pid = str(raw.get("id") or "").strip()
    if not pid:
        raise ValueError("厂商配置缺少 id 字段")
    name = str(raw.get("name") or pid).strip()
    provider = str(raw.get("provider") or pid).strip()
    protocol = str(raw.get("protocol") or "openai").strip().lower()
    base_url = str(raw.get("base_url") or "").strip()
    default_env = str(raw.get("default_env") or "").strip()
    default_ua = str(raw.get("default_user_agent") or "").strip()
    default_model = str(raw.get("default_model_id") or "").strip()
    offer_label = str(raw.get("offer_label") or "").strip()

    hosts_list: list[str] = []
    for h in raw.get("hosts") or ():
        hs = str(h).strip().lower()
        if hs and hs not in hosts_list:
            hosts_list.append(hs)
    url_host = (urlsplit(base_url).hostname or "").lower()
    if url_host and url_host not in hosts_list:
        hosts_list.append(url_host)

    for key in ("reasoning_rules", "pricing"):
        entries = raw.get(key) or ()
        if not isinstance(entries, (list, tuple)) or any(not isinstance(entry, dict) for entry in entries):
            raise ValueError(f"{key} 必须为对象列表")
    rules = tuple(raw.get("reasoning_rules") or ())
    pricing = tuple(raw.get("pricing") or ())
    known = {
        "id", "name", "provider", "protocol", "base_url", "default_env",
        "default_user_agent", "default_model_id", "offer_label",
        "hosts", "reasoning_rules", "pricing",
    }
    extra = {k: v for k, v in raw.items() if k not in known}
    spec = LLMProviderSpec(
        id=pid,
        name=name,
        provider=provider,
        protocol=protocol,
        base_url=base_url,
        default_env=default_env,
        default_user_agent=default_ua,
        default_model_id=default_model,
        offer_label=offer_label,
        hosts=tuple(hosts_list),
        reasoning_rules=rules,
        pricing=pricing,
        source=source,
        extra=extra,
    )
    _provider_effects(spec)
    return spec


def _provider_effects(spec: LLMProviderSpec) -> tuple[dict[str, str], dict[str, list[tuple[str, Control]]], dict[str, tuple[float, float, float, float]]]:
    vendor_key = (spec.provider or spec.id).strip().lower()
    hosts = {host: vendor_key for host in spec.hosts}
    rules: list[tuple[str, Control]] = []
    prices: dict[str, tuple[float, float, float, float]] = {}
    for rule in spec.reasoning_rules:
        pattern = str(rule.get("pattern") or "").strip()
        wire = str(rule.get("wire") or "type").strip()
        if not pattern:
            raise ValueError("思考规则缺少 pattern")
        re.compile(pattern)
        raw_levels = rule.get("levels")
        levels: tuple[str, str, str] | None = None
        if isinstance(raw_levels, (list, tuple)) and len(raw_levels) == 3:
            levels = (str(raw_levels[0]), str(raw_levels[1]), str(raw_levels[2]))
        elif raw_levels is not None:
            raise ValueError("思考规则 levels 须有三个档位")
        raw_pmap = rule.get("payload_map")
        pmap: dict[str, dict[str, Any]] | None = None
        if isinstance(raw_pmap, dict) and raw_pmap:
            if any(not isinstance(value, dict) for value in raw_pmap.values()):
                raise ValueError("payload_map 的每个档位必须为对象")
            pmap = {str(k).strip().lower(): dict(v) for k, v in raw_pmap.items() if isinstance(v, dict)}
            if wire == "type" and not rule.get("wire"):
                wire = "template"
        elif raw_pmap is not None:
            raise ValueError("思考规则 payload_map 必须为非空对象")
        ctrl = Control(
            wire=wire,
            levels=levels,
            mandatory=bool(rule.get("mandatory", False)),
            min_budget=int(rule.get("min_budget") or 0),
            default_level=str(rule.get("default_level") or "medium"),
            payload_map=pmap,
        )
        if ctrl.min_budget < 0:
            raise ValueError("思考预算不能为负数")
        rules.insert(0, (pattern, ctrl))
    for pr in spec.pricing:
        prefix = str(pr.get("prefix") or "").strip()
        if not prefix:
            raise ValueError("计费规则缺少 prefix")
        inp = _pricing_float(pr, "input_per_1m", "input_per_m", 0.0)
        out = _pricing_float(pr, "output_per_1m", "output_per_m", 0.0)
        cr = _pricing_float(pr, "cache_read_per_1m", "cache_read_per_m", inp)
        cw = _pricing_float(pr, "cache_write_per_1m", "cache_write_per_m", inp)
        normalized = normalize_custom_pricing(dict(zip(
            ("input_per_1m", "output_per_1m", "cache_read_per_1m", "cache_write_per_1m"),
            (inp, out, cr, cw),
        )))
        prices[prefix.lower()] = tuple(normalized[key] for key in (
            "input_per_1m", "output_per_1m", "cache_read_per_1m", "cache_write_per_1m",
        ))
    return hosts, ({vendor_key: rules} if rules else {}), prices


def _apply_provider_side_effects(provider_id: str) -> None:
    spec = _CUSTOM_PROVIDERS.get(provider_id) or _FILE_PROVIDERS.get(provider_id)
    hosts, rules, prices = _provider_effects(spec) if spec else ({}, {}, {})
    set_provider_reasoning(provider_id, hosts, rules)
    set_provider_pricing(provider_id, prices)


def register_provider_spec(raw_or_spec: LLMProviderSpec | dict[str, Any], *, builtin: bool = False) -> LLMProviderSpec:
    """注册一个大模型厂商（内置与用户配置文件统一走同一注册通道，重复注册幂等）。"""
    spec = raw_or_spec if isinstance(raw_or_spec, LLMProviderSpec) else _coerce_spec(
        raw_or_spec, source="builtin" if builtin else "custom"
    )
    if not builtin:
        _provider_effects(spec)
    with _LOCK:
        if builtin:
            _BUILTIN_PROVIDERS[spec.id] = spec
        else:
            prev = _CUSTOM_PROVIDERS.get(spec.id)
            _CUSTOM_PROVIDERS[spec.id] = spec
            if prev != spec:
                _apply_provider_side_effects(spec.id)
    return spec


def unregister_custom_provider(provider_id: str) -> None:
    with _LOCK:
        pid = (provider_id or "").strip()
        target = _CUSTOM_PROVIDERS if pid in _CUSTOM_PROVIDERS else _FILE_PROVIDERS
        target.pop(pid, None)
        _apply_provider_side_effects(pid)


def clear_custom_providers() -> None:
    with _LOCK:
        provider_ids = set(_CUSTOM_PROVIDERS) | set(_FILE_PROVIDERS)
        _CUSTOM_PROVIDERS.clear()
        _FILE_PROVIDERS.clear()
        for pid in provider_ids:
            _apply_provider_side_effects(pid)
        _DIR_LOADERS.clear()
        _DIR_PROVIDER_IDS.clear()


def parse_provider_config_file(path: Path) -> list[LLMProviderSpec]:
    """解析单个 .toml 或 .json 大模型厂商配置文件（支持单厂商或 [[providers]] 列表）。"""
    text = path.read_text(encoding="utf-8")
    data = tomllib.loads(text) if path.suffix.lower() == ".toml" else json.loads(text)
    if not isinstance(data, dict):
        raise ValueError(f"厂商配置文件顶层必须是对象：{path.name}")
    items = data.get("providers") if isinstance(data.get("providers"), list) else [data]
    return [_coerce_spec(item, source=str(path)) for item in items if isinstance(item, dict)]


def sync_provider_directory(data_root: Path, *, force: bool = False) -> list[LLMProviderSpec]:
    """热扫描 <data_root>/llm_providers/*.{toml,json}，支持新增、修改与删除反注册。"""
    pdir = Path(data_root) / "llm_providers"
    key = str(pdir.resolve())
    if not pdir.is_dir():
        with _LOCK:
            stale = _DIR_PROVIDER_IDS.pop(key, set())
            for pid in stale:
                _FILE_PROVIDERS.pop(pid, None)
                _apply_provider_side_effects(pid)
            _DIR_LOADERS.pop(key, None)
        return []
    with _LOCK:
        loaders = _DIR_LOADERS.get(key)
        if loaders is None:
            loaders = (
                HotDirectoryLoader(pattern="*.toml", parser=parse_provider_config_file),
                HotDirectoryLoader(pattern="*.json", parser=parse_provider_config_file),
            )
            _DIR_LOADERS[key] = loaders
    loaded: list[LLMProviderSpec] = []
    seen_ids: set[str] = set()
    for loader in loaders:
        scanned = loader.scan([pdir], force=force)
        for specs in scanned.values():
            for spec in specs:
                with _LOCK:
                    if _FILE_PROVIDERS.get(spec.id) != spec:
                        _FILE_PROVIDERS[spec.id] = spec
                        _apply_provider_side_effects(spec.id)
                loaded.append(spec)
                seen_ids.add(spec.id)
    with _LOCK:
        prev_ids = _DIR_PROVIDER_IDS.get(key, set())
        for removed_id in prev_ids - seen_ids:
            _FILE_PROVIDERS.pop(removed_id, None)
            _apply_provider_side_effects(removed_id)
        _DIR_PROVIDER_IDS[key] = seen_ids
    return loaded


def list_provider_presets() -> list[dict[str, Any]]:
    """返回合并后的全部厂商预设（用户配置文件可按 id 覆盖内置厂商）。"""
    with _LOCK:
        merged: dict[str, LLMProviderSpec] = dict(_BUILTIN_PROVIDERS)
        merged.update(_FILE_PROVIDERS)
        merged.update(_CUSTOM_PROVIDERS)
        return [spec.to_preset_dict() for spec in merged.values()]
