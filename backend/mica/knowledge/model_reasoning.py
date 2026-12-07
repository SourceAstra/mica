"""Translate Mica's three reasoning levels into chat endpoint parameters."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any
from urllib.parse import urlsplit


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


def _control(base_url: str, protocol: str, model: str, catalog: Any) -> Control | None:
    host = urlsplit(base_url).hostname
    if protocol == "ollama" or (protocol == "openai" and host in OPENROUTER_HOSTS):
        return _catalog_control(protocol, model, catalog)
    vendor = _HOSTS.get(host or "", "")
    model = model.rsplit("/", 1)[-1] if vendor == "siliconflow" else model
    rules = _RULES.get(vendor, ())
    if vendor == "siliconflow" and protocol == "openai":
        rules += _RULES["qwen"]
    for pattern, control in rules:
        if re.match(pattern, model):
            return control
    return None


def _budget(max_tokens: int, minimum: int, level: int) -> int:
    if max_tokens <= minimum:
        raise ReasoningError("输出上限过小，无法容纳模型的最小思考预算")
    target = min((1024, 4096, 8192)[level], max_tokens * (level + 1) // 4)
    return max(minimum, target)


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
    wire = control.wire
    if thinking == "off":
        if control.mandatory:
            raise ReasoningError("模型强制思考，无法关闭")
        if wire == "router":
            return {"reasoning": {"enabled": False}, "provider": {"require_parameters": True}}
        if wire == "effort":
            return {"reasoning_effort": "none"}
        if wire == "flag":
            return {"thinking": {"type": "disabled"}} if protocol == "anthropic" else {"enable_thinking": False}
        return {"thinking": {"type": "disabled"}}

    chosen = control.levels[level] if control.levels and effort in LEVELS else ""
    budget = _budget(max_tokens, control.min_budget, level) if control.min_budget and not control.levels else 0
    if wire == "router":
        reasoning: dict[str, Any] = {"enabled": True}
        if chosen:
            reasoning["effort"] = chosen
        if budget:
            reasoning["max_tokens"] = budget
        return {"reasoning": reasoning, "provider": {"require_parameters": True}}
    if wire == "effort":
        return {"reasoning_effort": chosen or control.default_level} if chosen or not control.mandatory else {}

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
