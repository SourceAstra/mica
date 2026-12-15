"""L1 LLM 运行时公共能力（Token 估算与双预算装箱 / 多模型池路由 / 结构化 JSON 容错提取）。"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from mica.core.ext import PluginRegistry
from mica.core.primitives import WorkspaceError, json_dumps


# --- Token 估算与双预算装箱 ---

TokenEstimator = Callable[[str], int]
PackerFn = Callable[..., list[list[Any]]]

_CUSTOM_TOKEN_ESTIMATOR: TokenEstimator | None = None
PACKER_REGISTRY: PluginRegistry[PackerFn] = PluginRegistry("llm.packer")


def set_token_estimator(estimator: TokenEstimator | None) -> None:
    """单点替换全局文本 Token 估算器（如接入 tiktoken 或分模型 tokenizer；设为 None 恢复内置保守估算）。"""
    global _CUSTOM_TOKEN_ESTIMATOR
    _CUSTOM_TOKEN_ESTIMATOR = estimator


def _builtin_estimate_text_tokens(text: str) -> int:
    """保守估算中英混排文本 Token，避免 ASCII 转义字节误杀中文。"""
    if not text:
        return 0
    non_ascii = sum(1 for ch in text if ord(ch) > 127)
    return max(1, int(non_ascii * 1.25 + (len(text) - non_ascii) * 0.3) + 1)


def estimate_text_tokens(text: str) -> int:
    if _CUSTOM_TOKEN_ESTIMATOR is not None:
        return _CUSTOM_TOKEN_ESTIMATOR(text)
    return _builtin_estimate_text_tokens(text)


def estimate_payload_tokens(payload: dict[str, Any]) -> int:
    """发送前复验的输入估算：按消息正文逐段估算，避免嵌套 JSON 二次转义高估 Token。"""
    total = 64
    has_structured = False
    if isinstance(payload.get("system"), str):
        total += estimate_text_tokens(payload["system"])
        has_structured = True
    msgs = payload.get("messages")
    if isinstance(msgs, list):
        has_structured = True
        for m in msgs:
            if isinstance(m, dict):
                total += estimate_text_tokens(str(m.get("content") or "")) + 8
            else:
                total += estimate_text_tokens(str(m))
    if not has_structured:
        total += estimate_text_tokens(json_dumps(payload))
    return total


def input_budget_for(chosen: dict[str, Any], requested_input: int, request_max_tokens: int) -> int:
    """候选模型声明了上下文窗口时按「窗口−输出余量」收紧预算，保证输入+输出不超过窗口。"""
    window = int(chosen.get("context_window") or 0)
    if window <= 0:
        return requested_input
    out_reserve = min(int(request_max_tokens or 0), window // 2)
    return max(256, min(requested_input, window - out_reserve))


def _greedy_dual_budget_pack(
    units: list[Any],
    *,
    fixed_tokens: int,
    input_budget: int,
    output_budget: int,
    est_out: int | Callable[[Any], int],
    measure: Callable[[Any, list[Any]], int],
    max_units: int = 0,
) -> list[list[Any]]:
    """双预算贪心装箱：输入按逐条实测累加、输出按 est_out 从 64 起算；单条装不下也独立成片。"""
    shards: list[list[Any]] = []
    batch: list[Any] = []
    used_in, used_out = fixed_tokens, 64
    for unit in units:
        cost = measure(unit, batch)
        output_cost = est_out(unit) if callable(est_out) else est_out
        if batch and (
            used_in + cost > input_budget
            or used_out + output_cost > output_budget
            or (max_units and len(batch) >= max_units)
        ):
            shards.append(batch)
            batch, used_in, used_out = [], fixed_tokens, 64
            cost = measure(unit, batch)
        batch.append(unit)
        used_in += cost
        used_out += output_cost
    if batch:
        shards.append(batch)
    return shards


PACKER_REGISTRY.register("greedy_dual_budget", _greedy_dual_budget_pack, override=True)


def register_packer(name: str, packer: PackerFn, *, override: bool = True) -> None:
    """注册自定义上下文装箱策略（如优先级装箱、语义分簇装箱）。"""
    PACKER_REGISTRY.register(name, packer, override=override)


def pack_units(
    units: list[Any],
    *,
    fixed_tokens: int,
    input_budget: int,
    output_budget: int,
    est_out: int | Callable[[Any], int],
    measure: Callable[[Any, list[Any]], int],
    max_units: int = 0,
    strategy: str = "greedy_dual_budget",
) -> list[list[Any]]:
    """按指定装箱策略执行双预算分片，默认使用 greedy_dual_budget。"""
    fn = PACKER_REGISTRY.get(strategy) or _greedy_dual_budget_pack
    return fn(
        units,
        fixed_tokens=fixed_tokens,
        input_budget=input_budget,
        output_budget=output_budget,
        est_out=est_out,
        measure=measure,
        max_units=max_units,
    )


# --- 多模型池路由策略 ---

@dataclass(slots=True)
class PoolRouteContext:
    app: str
    models: list[dict[str, Any]]
    rr_cursor: int = 0
    inflight: dict[str, int] = field(default_factory=dict)
    app_config: dict[str, Any] = field(default_factory=dict)


PoolRouter = Callable[[PoolRouteContext], list[dict[str, Any]]]
POOL_STRATEGY_REGISTRY: PluginRegistry[PoolRouter] = PluginRegistry("llm.pool_strategy")


def _route_primary_backup(ctx: PoolRouteContext) -> list[dict[str, Any]]:
    """主备有序策略：严格保持用户在模型池中排列的优先级顺序。"""
    return list(ctx.models)


def _route_pool_balanced(ctx: PoolRouteContext) -> list[dict[str, Any]]:
    """模型池均衡策略：按轮询起点旋转后，优先调度在途并发数最少的模型。"""
    if len(ctx.models) <= 1:
        return list(ctx.models)
    offset = ctx.rr_cursor % len(ctx.models)
    rotated = ctx.models[offset:] + ctx.models[:offset]
    return sorted(rotated, key=lambda m: ctx.inflight.get(m["uid"], 0))


def _route_context_first(ctx: PoolRouteContext) -> list[dict[str, Any]]:
    """长上下文优先策略：按声明的 context_window 降序排列，适合长文融合与深度伴读。"""
    return sorted(
        ctx.models,
        key=lambda m: (-int(m.get("context_window") or 0), ctx.inflight.get(m["uid"], 0)),
    )


POOL_STRATEGY_REGISTRY.register("primary_backup", _route_primary_backup, override=True)
POOL_STRATEGY_REGISTRY.register("pool", _route_pool_balanced, override=True)
POOL_STRATEGY_REGISTRY.register("context_first", _route_context_first, override=True)


def register_pool_strategy(name: str, router: PoolRouter, *, override: bool = True) -> None:
    """注册自定义模型池路由策略（如 cost_first / latency_first / weighted）。"""
    POOL_STRATEGY_REGISTRY.register(name, router, override=override)


def list_pool_strategies() -> list[str]:
    return POOL_STRATEGY_REGISTRY.names()


def route_pool_candidates(strategy: str, ctx: PoolRouteContext) -> list[dict[str, Any]]:
    """按注册策略排布候选模型顺序，未知策略安全回退至 primary_backup。"""
    fn = POOL_STRATEGY_REGISTRY.get(strategy) or _route_primary_backup
    return fn(ctx)


# --- 结构化 JSON 容错提取 ---

_CUSTOM_JSON_PARSER: Callable[[str], Any] | None = None


def set_json_parser(parser: Callable[[str], Any] | None) -> None:
    """允许在运行期或测试期替换全局 JSON 块解析策略（设为 None 恢复内置实现）。"""
    global _CUSTOM_JSON_PARSER
    _CUSTOM_JSON_PARSER = parser


def repair_json_text(text: str) -> str:
    """修复常见 LLM JSON 输出瑕疵（尾随逗号、非法反斜杠转义）。"""
    cleaned = re.sub(r",(\s*[}\]])", r"\1", text)
    return re.sub(
        r'\\(["\\/bfnrt]|u[0-9a-fA-F]{4})?',
        lambda m: m.group(0) if m.group(1) else r"\\\\",
        cleaned,
    )


def _builtin_parse_json_block(raw: str) -> Any:
    text = (raw or "").strip()
    fence = re.search(r"```(?:[a-zA-Z0-9_-]+)?\s*\n?([\s\S]*?)\n?```", text)
    if fence:
        text = fence.group(1).strip()
    candidates = [text]
    m = re.search(r"(\{[\s\S]*\}|\[[\s\S]*\])", text)
    if m and m.group(1) != text:
        candidates.append(m.group(1))
    last_exc: ValueError | None = None
    decoder = json.JSONDecoder()
    for cand in candidates:
        for variant in (cand, repair_json_text(cand)):
            try:
                return json.loads(variant)
            except ValueError as exc:
                last_exc = exc
        for start_ch in ("{", "["):
            pos = cand.find(start_ch)
            if pos >= 0:
                for variant in (cand[pos:], repair_json_text(cand[pos:])):
                    try:
                        obj, _ = decoder.raw_decode(variant)
                        return obj
                    except ValueError as exc:
                        last_exc = exc
    raise last_exc or ValueError("empty JSON response")


def parse_json_block(raw: str) -> Any:
    """从模型自由文本或 Markdown 代码块中提取并解析首个合法 JSON 对象/数组。"""
    if _CUSTOM_JSON_PARSER is not None:
        return _CUSTOM_JSON_PARSER(raw)
    return _builtin_parse_json_block(raw)


def parse_model_object(raw: str, **required: type) -> dict[str, Any]:
    """解析并校验模型返回的 JSON 对象及其必需字段类型。"""
    try:
        data = parse_json_block(raw)
    except ValueError as exc:
        raise WorkspaceError("模型返回的 JSON 格式无效", 502) from exc
    if not isinstance(data, dict) or any(
        not isinstance(data.get(key), kind) for key, kind in required.items()
    ):
        raise WorkspaceError("模型返回的 JSON 缺少所需字段", 502)
    if any(not data[key].strip() for key, kind in required.items() if kind is str):
        raise WorkspaceError("模型返回的 JSON 正文为空", 502)
    return data


def invoke_json(
    settings: Any,
    *,
    required: dict[str, type] | None = None,
    **invoke_kwargs: Any,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """通过 SettingsStore 模型网关调用并强制校验返回 JSON 对象，返回 (parsed_obj, raw_reply_meta)。"""
    req = required or {}
    reply = settings.invoke_pool_model(
        validate_reply=lambda raw: parse_model_object(raw, **req),
        **invoke_kwargs,
    )
    parsed = reply.get("validated") or parse_model_object(reply.get("reply", ""), **req)
    return parsed, reply
