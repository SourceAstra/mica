"""模型单价配置、内置参考价目表与精确计费计算（SSOT，单位：人民币元 / 百万 Token）。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import math
import threading
from typing import Any

from .workspace import WorkspaceError

CURRENCY = "CNY"
_MAX_PRICE_PER_1M = 100_000.0

_RELAY_PREFIXES = (
    "pro/",
    "openai/",
    "anthropic/",
    "google/",
    "deepseek/",
    "deepseek-ai/",
    "qwen/",
    "alibaba/",
    "zhipuai/",
    "zhipu/",
    "moonshot/",
    "volcengine/",
    "ark/",
    "meta-llama/",
)


@dataclass(frozen=True)
class ModelPricing:
    input_per_1m: float
    output_per_1m: float
    cache_read_per_1m: float
    cache_write_per_1m: float
    source: str  # "custom" | "builtin" | "local_free" | "unpriced"
    matched_rule: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# (前缀, 常规输入, 输出, 缓存读取, 缓存写入) —— 单位：CNY / 1M tokens（美元模型按 7.25 折算）
# 匹配时按前缀长度降序优先，确保更具体的变体优先命中。
_BUILTIN_RULES: tuple[tuple[str, float, float, float, float], ...] = tuple(
    sorted(
        (
            # DeepSeek
            ("deepseek-reasoner", 4.0, 16.0, 1.0, 4.0),
            ("deepseek-r1", 4.0, 16.0, 1.0, 4.0),
            ("deepseek-chat", 2.0, 8.0, 0.2, 2.0),
            ("deepseek-v3", 2.0, 8.0, 0.2, 2.0),
            # 智谱 GLM
            ("glm-4.5-air", 0.8, 2.0, 0.16, 0.8),
            ("glm-4.5", 2.0, 8.0, 0.4, 2.0),
            ("glm-4-plus", 5.0, 5.0, 1.0, 5.0),
            ("glm-4-air", 0.5, 0.5, 0.1, 0.5),
            ("glm-4-flash", 0.0, 0.0, 0.0, 0.0),
            ("glm-z1-air", 0.5, 0.5, 0.1, 0.5),
            ("glm-z1-flash", 0.0, 0.0, 0.0, 0.0),
            ("glm-4", 5.0, 5.0, 1.0, 5.0),
            # 通义千问 Qwen
            ("qwen-max", 2.4, 9.6, 0.48, 2.4),
            ("qwen-plus", 0.8, 2.0, 0.16, 0.8),
            ("qwen-turbo", 0.3, 0.6, 0.06, 0.3),
            ("qwen-long", 0.5, 2.0, 0.1, 0.5),
            ("qwq", 1.6, 4.0, 0.32, 1.6),
            ("qwen3", 0.8, 2.4, 0.16, 0.8),
            ("qwen2.5", 0.8, 2.0, 0.16, 0.8),
            # Moonshot Kimi
            ("kimi-k2", 4.0, 16.0, 1.0, 4.0),
            ("moonshot-v1-8k", 2.0, 10.0, 0.5, 2.0),
            ("moonshot-v1-32k", 5.0, 20.0, 1.0, 5.0),
            ("moonshot-v1-128k", 10.0, 30.0, 2.0, 10.0),
            ("moonshot-v1", 4.0, 16.0, 1.0, 4.0),
            # 火山方舟 Doubao
            ("doubao-1-5-thinking", 1.5, 6.0, 0.3, 1.5),
            ("doubao-seed", 1.5, 6.0, 0.3, 1.5),
            ("doubao-1-5-pro", 0.8, 2.0, 0.16, 0.8),
            ("doubao-pro", 0.8, 2.0, 0.16, 0.8),
            ("doubao-1-5-lite", 0.3, 0.6, 0.06, 0.3),
            ("doubao-lite", 0.3, 0.6, 0.06, 0.3),
            # Anthropic Claude（cache_read = 0.1x, cache_write = 1.25x）
            ("claude-opus-4", 108.75, 543.75, 10.88, 135.94),
            ("claude-sonnet-4", 21.75, 108.75, 2.18, 27.19),
            ("claude-3-7-sonnet", 21.75, 108.75, 2.18, 27.19),
            ("claude-3-5-sonnet", 21.75, 108.75, 2.18, 27.19),
            ("claude-haiku-4", 5.80, 29.00, 0.58, 7.25),
            ("claude-3-5-haiku", 5.80, 29.00, 0.58, 7.25),
            # OpenAI
            ("gpt-5-mini", 1.81, 14.50, 0.18, 1.81),
            ("gpt-5-nano", 0.36, 2.90, 0.04, 0.36),
            ("gpt-5", 9.06, 72.50, 0.91, 9.06),
            ("gpt-4.1-nano", 0.73, 2.90, 0.18, 0.73),
            ("gpt-4.1-mini", 2.90, 11.60, 0.73, 2.90),
            ("gpt-4.1", 14.50, 58.00, 3.63, 14.50),
            ("gpt-4o-mini", 1.09, 4.35, 0.54, 1.09),
            ("gpt-4o", 18.13, 72.50, 9.06, 18.13),
            ("o4-mini", 7.98, 31.90, 1.99, 7.98),
            ("o3-mini", 7.98, 31.90, 1.99, 7.98),
            ("o3", 14.50, 58.00, 3.63, 14.50),
            # Google Gemini
            ("gemini-2.5-pro", 9.06, 72.50, 2.27, 9.06),
            ("gemini-3-pro", 9.06, 72.50, 2.27, 9.06),
            ("gemini-2.5-flash-lite", 0.73, 2.90, 0.18, 0.73),
            ("gemini-2.5-flash", 2.18, 18.13, 0.54, 2.18),
            ("gemini-3-flash", 2.18, 18.13, 0.54, 2.18),
            ("gemini-2.0-flash", 0.73, 2.90, 0.18, 0.73),
        ),
        key=lambda item: len(item[0]),
        reverse=True,
    )
)


_PRICING_LOCK = threading.RLock()
_CUSTOM_PRICING_RULES: dict[str, tuple[float, float, float, float]] = {}
_PROVIDER_PRICING_RULES: dict[str, dict[str, tuple[float, float, float, float]]] = {}


def register_pricing_rule(
    prefix: str,
    input_per_1m: float,
    output_per_1m: float,
    cache_read_per_1m: float | None = None,
    cache_write_per_1m: float | None = None,
) -> None:
    """动态注册或覆盖模型计费规则（供声明式厂商配置文件或插件调用）。"""
    key = (prefix or "").strip().lower()
    if not key:
        raise ValueError("pricing prefix 不能为空")
    inp = float(input_per_1m)
    out = float(output_per_1m)
    cr = inp if cache_read_per_1m is None else float(cache_read_per_1m)
    cw = inp if cache_write_per_1m is None else float(cache_write_per_1m)
    with _PRICING_LOCK:
        _CUSTOM_PRICING_RULES[key] = (inp, out, cr, cw)


def clear_custom_pricing_rules() -> None:
    with _PRICING_LOCK:
        _CUSTOM_PRICING_RULES.clear()
        _PROVIDER_PRICING_RULES.clear()


def set_provider_pricing(provider_id: str, rules: dict[str, tuple[float, float, float, float]]) -> None:
    """替换厂商文件所属费率；手工注册的覆盖项独立保留。"""
    with _PRICING_LOCK:
        if rules:
            _PROVIDER_PRICING_RULES[provider_id] = rules
        else:
            _PROVIDER_PRICING_RULES.pop(provider_id, None)


def _strip_relay_prefixes(model_id: str) -> str:
    norm = model_id.strip().lower()
    changed = True
    while changed:
        changed = False
        for prefix in _RELAY_PREFIXES:
            if norm.startswith(prefix):
                norm = norm[len(prefix):]
                changed = True
    return norm


def _parse_price(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WorkspaceError(f"{label}单价必须是数字", 422)
    num = float(value)
    if not math.isfinite(num) or num < 0 or num > _MAX_PRICE_PER_1M:
        raise WorkspaceError(f"{label}单价须在 0 至 {int(_MAX_PRICE_PER_1M)} 元/百万 Token 之间", 422)
    return round(num, 6)


def normalize_custom_pricing(raw: Any) -> dict[str, float] | None:
    """校验并规范化用户自定义单价；全空/None 返回 None（回退内置参考价）。"""
    if raw is None or raw == {}:
        return None
    if not isinstance(raw, dict):
        raise WorkspaceError("模型计费单价格式无效", 422)

    fields = ("input_per_1m", "output_per_1m", "cache_read_per_1m", "cache_write_per_1m")
    present = {k: raw.get(k) for k in fields if raw.get(k) not in (None, "")}
    if not present:
        return None
    if "input_per_1m" not in present and "output_per_1m" not in present:
        raise WorkspaceError("自定义模型单价请至少填写输入或输出单价", 422)

    input_price = _parse_price(present.get("input_per_1m", 0.0), "输入")
    output_price = _parse_price(present.get("output_per_1m", 0.0), "输出")
    cache_read = _parse_price(present["cache_read_per_1m"], "缓存读取") if "cache_read_per_1m" in present else input_price
    cache_write = _parse_price(present["cache_write_per_1m"], "缓存写入") if "cache_write_per_1m" in present else input_price
    return {
        "input_per_1m": input_price,
        "output_per_1m": output_price,
        "cache_read_per_1m": cache_read,
        "cache_write_per_1m": cache_write,
    }


def resolve_pricing(
    model_id: str,
    protocol: str = "",
    custom_pricing: dict[str, Any] | None = None,
) -> ModelPricing:
    """按优先级解析模型单价：用户自定义 -> Ollama 本地免费 -> 内置参考表 -> 未定价。"""
    if isinstance(custom_pricing, dict) and custom_pricing:
        try:
            normalized = normalize_custom_pricing(custom_pricing)
        except WorkspaceError:
            normalized = None
        if normalized is not None:
            return ModelPricing(
                input_per_1m=normalized["input_per_1m"],
                output_per_1m=normalized["output_per_1m"],
                cache_read_per_1m=normalized["cache_read_per_1m"],
                cache_write_per_1m=normalized["cache_write_per_1m"],
                source="custom",
                matched_rule="custom",
            )

    if protocol == "ollama":
        return ModelPricing(0.0, 0.0, 0.0, 0.0, source="local_free", matched_rule="ollama")

    norm = _strip_relay_prefixes(model_id)
    candidates = [norm]
    if "/" in norm:
        candidates.append(norm.rsplit("/", 1)[-1])

    with _PRICING_LOCK:
        merged_rules = {k: v for rules in _PROVIDER_PRICING_RULES.values() for k, v in rules.items()}
        merged_rules.update(_CUSTOM_PRICING_RULES)
        custom_rules = sorted(
            ((k, *v) for k, v in merged_rules.items()),
            key=lambda item: len(item[0]),
            reverse=True,
        )
    for cand in candidates:
        for prefix, inp, out, cache_r, cache_w in custom_rules:
            if cand == prefix or cand.startswith(prefix):
                return ModelPricing(
                    input_per_1m=inp,
                    output_per_1m=out,
                    cache_read_per_1m=cache_r,
                    cache_write_per_1m=cache_w,
                    source="registered",
                    matched_rule=prefix,
                )
        for prefix, inp, out, cache_r, cache_w in _BUILTIN_RULES:
            if cand == prefix or cand.startswith(prefix):
                return ModelPricing(
                    input_per_1m=inp,
                    output_per_1m=out,
                    cache_read_per_1m=cache_r,
                    cache_write_per_1m=cache_w,
                    source="builtin",
                    matched_rule=prefix,
                )

    return ModelPricing(0.0, 0.0, 0.0, 0.0, source="unpriced", matched_rule="")


def calculate_cost(
    *,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    pricing: ModelPricing,
) -> tuple[float, float]:
    """计算总费用（CNY）与缓存命中节省费用（CNY）。未定价模型返回 (0.0, 0.0)。"""
    if pricing.source == "unpriced":
        return 0.0, 0.0
    safe_in = max(0, int(input_tokens))
    safe_out = max(0, int(output_tokens))
    safe_cr = max(0, min(int(cache_read_tokens), safe_in))
    safe_cw = max(0, min(int(cache_write_tokens), max(0, safe_in - safe_cr)))
    uncached = max(0, safe_in - safe_cr - safe_cw)

    cost_cny = (
        uncached * pricing.input_per_1m
        + safe_cr * pricing.cache_read_per_1m
        + safe_cw * pricing.cache_write_per_1m
        + safe_out * pricing.output_per_1m
    ) / 1_000_000.0
    saved_cny = max(0.0, safe_cr * (pricing.input_per_1m - pricing.cache_read_per_1m) / 1_000_000.0)
    return round(cost_cny, 6), round(saved_cny, 6)
