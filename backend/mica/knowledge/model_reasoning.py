"""Translate Mica's three reasoning levels into chat endpoint parameters."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import re
import threading
from typing import Any
from urllib.parse import urlsplit

from mica.core.ext import PluginRegistry


OPENROUTER_HOSTS = ("openrouter.ai", "eu.openrouter.ai", "us.openrouter.ai")
LEVELS = ("low", "medium", "high")
_DEEPSEEK = ("low", "high", "max")
_TWO_LEVELS = ("high", "high", "max")
_GEMINI_PRO = ("low", "low", "high")
_LEVEL_ORDER = ("minimal", "low", "medium", "high", "xhigh", "max", "ultra")


class ReasoningError(ValueError):
    pass


@dataclass(frozen=True)
class Control:
    wire: str
    levels: tuple[str, str, str] | None = None
    mandatory: bool = False
    min_budget: int = 0
    default_level: str = "medium"
    payload_map: dict[str, dict[str, Any]] | None = None


_NONE = Control("none")
_TYPE = Control("type")
_REQUIRED = Control("type", mandatory=True)
_EFFORT = Control("effort", LEVELS)
_DEEPSEEK_TYPE = Control("type", _DEEPSEEK, default_level="high")
_QWEN_BUDGET = Control("flag", min_budget=1)
_MANUAL = Control("manual", min_budget=1024)
_ADAPTIVE = Control("adaptive", LEVELS)

# Order specific model families before their broader aliases.
_RULES = {
    "openai": (
        (r"gpt-(4|3\.5)", _NONE),
        (r"o1-(preview|mini)", _REQUIRED),
        (r"o1|o3|o4-mini|gpt-5(?:-(?:mini|nano|\d{4})|$)", Control("effort", LEVELS, True)),
        (r"gpt-5\.[1-6](?:$|-)", _EFFORT),
        (r"gpt-6(?:\.1|\.2)?-(?:astra|sol)", Control("effort", LEVELS, True)),
    ),
    "claude": (
        (r"claude-(?:fable-5|mythos-5|opus-5-5|sonnet-5-5)", Control("adaptive", LEVELS, True)),
        (r"claude-(?:opus-4-[678]|sonnet-4-6|(?:opus|sonnet|haiku)-5)", _ADAPTIVE),
        (r"claude-(?:3-7|opus-4|sonnet-4|haiku-4-5)", _MANUAL),
        (r"claude-3", _NONE),
    ),
    "glm": (
        (r"glm-5\.[34]", Control("type", _DEEPSEEK, True)),
        (r"glm-5\.2", Control("type", _TWO_LEVELS)),
        (r"glm-(?:5|4\.[567])", _TYPE),
    ),
    "deepseek": ((r"deepseek-(?:v4|flash|chat$|reasoner$)", _DEEPSEEK_TYPE),),
    "gemini": (
        (r"gemini-2\.5-flash", _EFFORT),
        (r"gemini-3-pro", Control("effort", _GEMINI_PRO, True)),
        (r"gemini-(?:2\.5-pro|[34])", Control("effort", LEVELS, True)),
        (r"gemini-(?:2\.0-flash(?!.*thinking)|1\.5)", _NONE),
    ),
    "qwen": (
        (r"qwen4-max", Control("flag", ("low", "high", "xhigh"))),
        (r"qwen3-coder|qwen3.*instruct", _NONE),
        (r"qwen3.*thinking|qwq", Control("flag", mandatory=True, min_budget=1)),
        (r"qwen3", _QWEN_BUDGET),
        (r"qwen-plus|qwen-flash", Control("flag")),
    ),
    "kimi": (
        (r"kimi-k3", Control("effort", _DEEPSEEK, True)),
        (r"kimi-k2\.[56]", _TYPE),
        (r"kimi-k2-thinking|kimi-k2\.7-code", _REQUIRED),
        (r"moonshot-v1|kimi-k2-(?:0905|turbo)", _NONE),
    ),
    "kimi_coding": (
        (r"(?:kimi-)?k3\.1-pro|kimi-for-coding-highspeed", Control("type", _DEEPSEEK, True)),
        (r"(?:kimi-)?k3|k2\.8|kimi-for-coding", _DEEPSEEK_TYPE),
        (r"k2\.7-code-highspeed", _TYPE),
    ),
    "minimax": (
        (r"minimax-m(?:4|3\.1-flash)", Control("adaptive", LEVELS, True)),
        (r"minimax-m3", Control("adaptive")),
        (r"minimax-m2", _REQUIRED),
    ),
    "ark": (
        (r"doubao-seed-[12][.-](?:8|0)", Control("type", LEVELS)),
        (r"doubao-seed-1[.-]6", _TYPE),
        (r"deepseek-v4[.-]1", _DEEPSEEK_TYPE),
        (r"deepseek-v4", Control("type", _TWO_LEVELS)),
        (r"kimi-k3-1-pro", Control("effort", _DEEPSEEK, True)),
    ),
    "qianfan": (
        (r"deepseek-v4", Control("type", _TWO_LEVELS)),
        (r"ernie-5\.5-flash-preview", Control("type", LEVELS)),
        (r"ernie-light-dt-1\.0", _DEEPSEEK_TYPE),
        (r"ernie-5\.1", Control("flag", min_budget=100)),
        (r"deepseek-r1", _REQUIRED),
        (r"qwen3.*instruct", _NONE),
        (r"qwen3.*thinking", _REQUIRED),
        (r"qwen3", Control("flag")),
    ),
    "siliconflow": ((r"deepseek-v4(?:-flash)?$|glm-5\.2$", Control("flag", _TWO_LEVELS)),),
    "sensenova": (
        (r"sensenova-6\.8-flash-lite$", _EFFORT),
        (r"sensenova-6\.8-flash$", Control("effort", LEVELS, True)),
    ),
}
_HOSTS = {
    "api.openai.com": "openai", "api.anthropic.com": "claude",
    "generativelanguage.googleapis.com": "gemini", "open.bigmodel.cn": "glm",
    "api.deepseek.com": "deepseek", "dashscope.aliyuncs.com": "qwen",
    "coding.dashscope.aliyuncs.com": "qwen", "api.moonshot.cn": "kimi", "api.moonshot.ai": "kimi",
    "api.kimi.com": "kimi_coding", "api.kimi.ai": "kimi_coding",
    "api.minimaxi.com": "minimax", "api.minimax.cn": "minimax", "api.minimax.io": "minimax",
    "ark.cn-beijing.volces.com": "ark", "qianfan.baidubce.com": "qianfan",
    "api.siliconflow.cn": "siliconflow", "token.sensenova.cn": "sensenova", "token.sensetime.com": "sensenova",
}


def _rank_levels(values: Any) -> tuple[str, str, str] | None:
    if not isinstance(values, list):
        return None
    if all(level in values for level in LEVELS):
        return LEVELS
    allowed = [level for level in _LEVEL_ORDER if level in values]
    if not allowed:
        return None
    return allowed[0], allowed[(len(allowed) - 1) // 2], allowed[-1]


def _catalog_control(protocol: str, model: str, data: Any) -> Control | None:
    if protocol == "ollama":
        if model.startswith("gpt-oss"):
            return Control("effort", LEVELS, True)
        if not isinstance(data, dict):
            return None
        thinking = data.get("thinking")
        values = thinking.get("values") if isinstance(thinking, dict) else None
        if isinstance(values, list):
            levels = _rank_levels(values)
            if levels or any(value is True for value in values):
                return Control("effort", levels, not any(value is False or value == "none" for value in values))
            if any(value is False for value in values):
                return _NONE
        caps = data.get("capabilities")
        if isinstance(caps, list) and caps:
            return Control("effort") if "thinking" in caps else _NONE
        return None
    if model in ("openrouter/auto", "openrouter/free"):
        return None
    row = data if isinstance(data, dict) else {}
    thinking = row.get("reasoning")
    if isinstance(thinking, dict):
        levels = thinking.get("supported_efforts")
        ranks = LEVELS if "supported_efforts" in thinking and levels is None else _rank_levels(levels)
        budget = 1024 if model.startswith("anthropic/") else 1
        return Control("router", ranks, thinking.get("mandatory") is True, budget if thinking.get("supports_max_tokens") is True else 0)
    params = row.get("supported_parameters")
    if isinstance(params, list) and params and not any(p in params for p in ("reasoning", "reasoning_effort", "include_reasoning")):
        return _NONE
    return Control("router", LEVELS)


_REGISTRY_LOCK = threading.RLock()
_CUSTOM_HOSTS: dict[str, str] = {}
_CUSTOM_RULES: dict[str, list[tuple[str, Control]]] = {}
_PROVIDER_REASONING: dict[str, tuple[dict[str, str], dict[str, list[tuple[str, Control]]]]] = {}

WireTranslator = Callable[[Control, str, str, str, int, int], dict[str, Any]]
WIRE_TRANSLATORS: PluginRegistry[WireTranslator] = PluginRegistry("llm.reasoning_wire")


def register_reasoning_host(host: str, vendor: str, *, override: bool = True) -> None:
    """将自定义中转站或企业内网网关域名映射到厂商规则集（无需改源码）。"""
    h = (host or "").strip().lower()
    v = (vendor or "").strip().lower()
    if not h or not v:
        raise ValueError("host 与 vendor 不能为空")
    with _REGISTRY_LOCK:
        if not override and (h in _CUSTOM_HOSTS or h in _HOSTS or any(h in hosts for hosts, _ in _PROVIDER_REASONING.values())):
            raise ValueError(f"host 已注册：{h}")
        _CUSTOM_HOSTS[h] = v


def unregister_reasoning_host(host: str) -> None:
    with _REGISTRY_LOCK:
        _CUSTOM_HOSTS.pop((host or "").strip().lower(), None)


def register_reasoning_rule(
    vendor: str,
    pattern: str,
    control: Control,
    *,
    prepend: bool = True,
) -> None:
    """动态注册或覆盖某厂商的模型推理思考规则（默认优先于内置规则，便于热修适配错误）。"""
    v = (vendor or "").strip().lower()
    if not v or not pattern:
        raise ValueError("vendor 与 pattern 不能为空")
    with _REGISTRY_LOCK:
        bucket = _CUSTOM_RULES.setdefault(v, [])
        bucket[:] = [(p, c) for p, c in bucket if p != pattern]
        entry = (pattern, control)
        if prepend:
            bucket.insert(0, entry)
        else:
            bucket.append(entry)


def clear_custom_reasoning_rules() -> None:
    with _REGISTRY_LOCK:
        _CUSTOM_HOSTS.clear()
        _CUSTOM_RULES.clear()
        _PROVIDER_REASONING.clear()


def set_provider_reasoning(
    provider_id: str,
    hosts: dict[str, str],
    rules: dict[str, list[tuple[str, Control]]],
) -> None:
    """替换厂商文件所属规则；手工注册的覆盖项独立保留。"""
    with _REGISTRY_LOCK:
        if hosts or rules:
            _PROVIDER_REASONING[provider_id] = (hosts, rules)
        else:
            _PROVIDER_REASONING.pop(provider_id, None)


def register_wire_translator(wire: str, translator: WireTranslator, *, override: bool = True) -> None:
    """注册或替换自定义思考参数线协议翻译器（新增全新 wire 格式无需改 request_fields）。"""
    WIRE_TRANSLATORS.register(wire, translator, override=override)


def _control(base_url: str, protocol: str, model: str, catalog: Any) -> Control | None:
    host = (urlsplit(base_url).hostname or "").lower()
    with _REGISTRY_LOCK:
        provider_hosts: dict[str, str] = {}
        provider_rules: dict[str, list[tuple[str, Control]]] = {}
        for hosts, rules in _PROVIDER_REASONING.values():
            provider_hosts.update(hosts)
            for vendor, entries in rules.items():
                provider_rules[vendor] = [*entries, *provider_rules.get(vendor, ())]
        custom_vendor = _CUSTOM_HOSTS.get(host, provider_hosts.get(host))
        if custom_vendor is None:
            if protocol == "ollama" or (protocol == "openai" and host in OPENROUTER_HOSTS):
                return _catalog_control(protocol, model, catalog)
            vendor = _HOSTS.get(host, "")
        else:
            vendor = custom_vendor
        custom_rules = [*_CUSTOM_RULES.get(vendor, ()), *provider_rules.get(vendor, ())]
        wildcard_rules = [*_CUSTOM_RULES.get("*", ()), *provider_rules.get("*", ())]

    stripped = model.rsplit("/", 1)[-1] if "/" in model else model
    candidates = (stripped,) if vendor == "siliconflow" else ((model, stripped) if stripped != model else (model,))
    rules: list[tuple[str, Control]] = [*custom_rules, *_RULES.get(vendor, ())]
    if vendor == "siliconflow" and protocol == "openai":
        rules.extend(_RULES["qwen"])
    rules.extend(wildcard_rules)
    for cand in candidates:
        for pattern, control in rules:
            if re.match(pattern, cand):
                return control
    return None


def _budget(max_tokens: int, minimum: int, level: int) -> int:
    if max_tokens <= minimum:
        raise ReasoningError("输出上限过小，无法容纳模型的最小思考预算")
    target = min((1024, 4096, 8192)[level], max_tokens * (level + 1) // 4)
    return max(minimum, target)


def _translate_router(
    control: Control, protocol: str, thinking: str, effort: str, level: int, max_tokens: int
) -> dict[str, Any]:
    if thinking == "off":
        return {} if control.mandatory else {"reasoning": {"enabled": False}, "provider": {"require_parameters": True}}
    chosen = control.levels[level] if control.levels and effort in LEVELS else ""
    budget = _budget(max_tokens, control.min_budget, level) if control.min_budget and not control.levels else 0
    reasoning: dict[str, Any] = {"enabled": True}
    if chosen:
        reasoning["effort"] = chosen
    if budget:
        reasoning["max_tokens"] = budget
    return {"reasoning": reasoning, "provider": {"require_parameters": True}}


def _translate_effort(
    control: Control, protocol: str, thinking: str, effort: str, level: int, max_tokens: int
) -> dict[str, Any]:
    if thinking == "off":
        return {} if control.mandatory else {"reasoning_effort": "none"}
    chosen = control.levels[level] if control.levels and effort in LEVELS else ""
    return {"reasoning_effort": chosen or control.default_level} if chosen or not control.mandatory else {}


def _translate_standard(
    control: Control, protocol: str, thinking: str, effort: str, level: int, max_tokens: int
) -> dict[str, Any]:
    wire = control.wire
    if thinking == "off":
        if control.mandatory:
            return {}
        if wire == "flag":
            return {"thinking": {"type": "disabled"}} if protocol == "anthropic" else {"enable_thinking": False}
        return {"thinking": {"type": "disabled"}}
    chosen = control.levels[level] if control.levels and effort in LEVELS else ""
    budget = _budget(max_tokens, control.min_budget, level) if control.min_budget and not control.levels else 0
    payload: dict[str, Any] = {}
    if wire == "adaptive":
        payload["thinking"] = {"type": "adaptive"}
    elif wire == "flag" and protocol == "openai":
        if not control.mandatory:
            payload["enable_thinking"] = True
    elif not control.mandatory:
        payload["thinking"] = {"type": "enabled"}
    if budget:
        if protocol == "anthropic":
            payload.setdefault("thinking", {"type": "enabled"})["budget_tokens"] = budget
        else:
            payload["thinking_budget"] = budget
    if chosen:
        if protocol == "anthropic":
            payload["output_config"] = {"effort": chosen}
        else:
            payload["reasoning_effort"] = chosen
    return payload


def _translate_template(
    control: Control, protocol: str, thinking: str, effort: str, level: int, max_tokens: int
) -> dict[str, Any]:
    """声明式载荷模板翻译器：支持任意非标 JSON 键名、嵌套结构或整数/字符串档位映射。"""
    pmap = control.payload_map or {}
    if thinking == "off":
        if control.mandatory:
            return {}
        return dict(pmap.get("off") or {})
    key = effort if effort in LEVELS else control.default_level
    chosen = pmap.get(key) or pmap.get("on") or pmap.get("medium") or {}
    return dict(chosen)


for _wire_name, _fn in (
    ("router", _translate_router),
    ("effort", _translate_effort),
    ("flag", _translate_standard),
    ("type", _translate_standard),
    ("manual", _translate_standard),
    ("adaptive", _translate_standard),
    ("template", _translate_template),
):
    WIRE_TRANSLATORS.register(_wire_name, _fn, override=True)


def request_fields(
    base_url: str, protocol: str, model_id: str, thinking: str, effort: str, max_tokens: int, *, catalog: Any = None,
) -> dict[str, Any]:
    level = LEVELS.index(effort) if effort in LEVELS else 1
    if thinking == "default" and effort not in LEVELS:
        return {}
    control = _control(base_url, protocol, model_id.lower(), catalog)
    if control is None:
        raise ReasoningError("模型的思考控制未确认，可选择「跟随模型」或更换模型")
    if control.wire == "none":
        if thinking == "on":
            raise ReasoningError("模型不支持深度思考")
        return {}
    translator = WIRE_TRANSLATORS.get(control.wire)
    if translator is None:
        raise ReasoningError(f"未注册的思考参数线协议：{control.wire}")
    return translator(control, protocol, thinking, effort, level, max_tokens)
