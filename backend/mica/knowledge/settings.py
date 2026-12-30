"""模型池、多厂商预设、环境变量与 API Key 动态发现、测试与自治配置。

密钥仅保存在工作区独占的 .secrets.json（0o600）或只读环境变量；API 永不回显明文密钥。
"""

from __future__ import annotations

import asyncio
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import contextmanager
from queue import Empty, SimpleQueue
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
import hashlib
import inspect
import json
import logging
import os
import re
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _json, _now
from mica.knowledge.licensed_sources import Credentials, provider_for

from . import budgets, model_pricing, model_reasoning, model_usage
from .settings_ops import (
    DEFAULT_AUTONOMY,
    DEFAULT_STUDIO_CHANNELS,
    DEFAULT_WECHAT_MP,
    AutonomyAndChannelsMixin,
)
from .settings_prompts import (
    DEFAULT_DOMAIN_PROMPTS,
    DomainPromptsMixin,
)
from .settings_tavily import (
    DEFAULT_SEARCH,
    TavilyPoolMixin,
    _key_fingerprint,
    _shanghai_month_bounds,
    _split_key_list,
    _tavily_failover_reason,
)
from . import runlog
from .domain_policy import (
    DEFAULT_DOMAIN_POLICY,
    domain_key,
    merge_policy_dicts,
    normalize_domain_policy as _normalize_domain_policy,
    policy_difference,
    policy_for,
)
from .cancellation import check_cancelled
from ..platform_compat import file_lock
from .output_language import DEFAULT as DEFAULT_OUTPUT_LANGUAGE, OPTIONS as OUTPUT_LANGUAGES, instruction as language_instruction, read_value as read_language_value, template_words

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReviewAttemptBudget:
    reserve: Callable[[sqlite3.Connection, int], None]
    settle: Callable[[int], None]
    on_provider_reject: Callable[[], None] | None = None
    on_unknown_usage: Callable[[int], None] | None = None


class ModelProviderError(WorkspaceError):
    def __init__(self, provider_status: int, detail: str):
        super().__init__(f"模型请求失败 (HTTP {provider_status})：{detail[:240]}", 502)
        self.provider_status = provider_status

    @property
    def retryable(self) -> bool:
        return self.provider_status == 408 or self.provider_status >= 500


_OPENROUTER_TEXT_PRICES = (
    "prompt", "completion", "request", "internal_reasoning",
    "input_cache_read", "input_cache_write", "input_cache_write_1h",
)

PROVIDER_PRESETS: list[dict[str, str]] = [
    {
        "id": "bigmodel_anthropic",
        "name": "智谱 GLM (Anthropic)",
        "provider": "bigmodel",
        "protocol": "anthropic",
        "base_url": "https://open.bigmodel.cn/api/anthropic",
        "default_user_agent": "claude-cli/1.0.0",
        "default_env": "BIGMODEL_API_KEY",
    },
    {
        "id": "bigmodel_openai",
        "name": "智谱 GLM (OpenAI)",
        "provider": "bigmodel_oai",
        "protocol": "openai",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "default_env": "BIGMODEL_API_KEY",
    },
    {
        "id": "deepseek",
        "name": "DeepSeek",
        "provider": "deepseek",
        "protocol": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "default_env": "DEEPSEEK_API_KEY",
    },
    {
        "id": "openai",
        "name": "OpenAI",
        "provider": "openai",
        "protocol": "openai",
        "base_url": "https://api.openai.com/v1",
        "default_env": "OPENAI_API_KEY",
    },
    {
        "id": "anthropic",
        "name": "Anthropic Claude",
        "provider": "anthropic",
        "protocol": "anthropic",
        "base_url": "https://api.anthropic.com",
        "default_env": "ANTHROPIC_API_KEY",
    },
    {
        "id": "gemini",
        "name": "Google Gemini (OpenAI 兼容)",
        "provider": "gemini",
        "protocol": "openai",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "default_env": "GEMINI_API_KEY",
    },
    {
        "id": "qwen",
        "name": "通义千问 DashScope",
        "provider": "qwen",
        "protocol": "openai",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "default_env": "DASHSCOPE_API_KEY",
    },
    {
        "id": "qwen_coding",
        "name": "通义百炼 Coding Plan",
        "provider": "qwen_coding",
        "protocol": "anthropic",
        "base_url": "https://coding.dashscope.aliyuncs.com/apps/anthropic",
        "default_env": "DASHSCOPE_API_KEY",
        "default_user_agent": "claude-cli/1.0.0",
    },
    {
        "id": "kimi",
        "name": "Moonshot Kimi",
        "provider": "kimi",
        "protocol": "openai",
        "base_url": "https://api.moonshot.cn/v1",
        "default_env": "MOONSHOT_API_KEY",
    },
    {
        "id": "kimi_coding",
        "name": "Kimi For Coding",
        "provider": "kimi_coding",
        "protocol": "anthropic",
        "base_url": "https://api.kimi.com/coding/v1",
        "default_env": "KIMI_CODING_API_KEY",
        "default_user_agent": "claude-cli/1.0.0",
    },
    {
        "id": "ark",
        "name": "火山方舟 Ark",
        "provider": "ark",
        "protocol": "openai",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "default_env": "ARK_API_KEY",
    },
    {
        "id": "ark_coding",
        "name": "火山方舟 Coding Plan",
        "provider": "ark_coding",
        "protocol": "openai",
        "base_url": "https://ark.cn-beijing.volces.com/api/coding/v3",
        "default_user_agent": "claude-cli/1.0.0",
        "default_env": "ARK_API_KEY",
    },
    {
        "id": "minimax",
        "name": "MiniMax (Anthropic)",
        "provider": "minimax",
        "protocol": "anthropic",
        "base_url": "https://api.minimaxi.com/anthropic",
        "default_env": "MINIMAX_API_KEY",
    },
    {
        "id": "qianfan",
        "name": "百度千帆 Qianfan",
        "provider": "qianfan",
        "protocol": "openai",
        "base_url": "https://qianfan.baidubce.com/v2",
        "default_env": "QIANFAN_API_KEY",
    },
    {
        "id": "qianfan_coding",
        "name": "百度千帆 Coding Plan",
        "provider": "qianfan_coding",
        "protocol": "anthropic",
        "base_url": "https://qianfan.baidubce.com/anthropic/coding",
        "default_env": "QIANFAN_API_KEY",
    },
    {
        "id": "siliconflow",
        "name": "SiliconFlow 硅基流动",
        "provider": "siliconflow",
        "protocol": "openai",
        "base_url": "https://api.siliconflow.cn/v1",
        "default_env": "SILICONFLOW_API_KEY",
    },
    {
        "id": "sensenova_token",
        "name": "商汤日日新 Token Plan",
        "provider": "sensenova_token",
        "protocol": "openai",
        "base_url": "https://token.sensenova.cn/v1",
        "default_env": "SENSENOVA_API_KEY",
        "default_model_id": "sensenova-6.8-flash-lite",
        "offer_label": "公测免费额度",
        "offer_url": "https://www.sensenova.cn/token-plan",
    },
    {
        "id": "openrouter",
        "name": "OpenRouter",
        "provider": "openrouter",
        "protocol": "openai",
        "base_url": "https://openrouter.ai/api/v1",
        "default_env": "OPENROUTER_API_KEY",
    },
    {
        "id": "ollama",
        "name": "Ollama 本地",
        "provider": "ollama",
        "protocol": "ollama",
        "base_url": "http://127.0.0.1:11434",
        "default_env": "",
    },
    {
        "id": "custom",
        "name": "自定义兼容网关",
        "provider": "custom",
        "protocol": "openai",
        "base_url": "",
        "default_env": "OPENAI_COMPAT_API_KEY",
    },
]

DEFAULT_MODEL = {
    "enabled": False,
    "provider": "openai_compatible",
    "endpoint": "",
    "model": "",
    "is_private_boundary": False,
}
DEFAULT_POOL = {
    "models": [],
    "active_model_uid": "",
}




def mask_secret_value(val: str) -> str:
    s = (val or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "******"
    return f"{s[:3]}...{s[-4:]}"


def detect_protocol(base_url: str, protocol: str = "") -> str:
    p = (protocol or "").strip().lower()
    if p in ("openai", "anthropic", "ollama"):
        return p
    if p == "openai_compatible":
        return "openai"
    if p == "local_ollama":
        return "ollama"
    u = (base_url or "").strip().lower()
    if "/anthropic" in u or "api.anthropic.com" in u:
        return "anthropic"
    if "11434" in u or "ollama" in u:
        return "ollama"
    return "openai"


_COMPAT_USER_AGENTS: tuple[str, ...] = ("claude-cli/1.0.0", "KimiCLI/1.0")


def _extract_env_name(raw: str) -> str:
    s = (raw or "").strip()
    if s.startswith("${") and s.endswith("}") and len(s) > 3:
        return s[2:-1].strip()
    if s.startswith("$") and len(s) > 1:
        return s[1:].strip()
    return ""



from mica.ingest.http_client import build_http_client as _build_http_client


class _ModelIO:
    def __init__(self, timeout: float, url: str):
        self.client = _build_http_client(timeout, target_url=url, client_type=httpx.AsyncClient)
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        try:
            self.wait(self.client.aclose(), cancellable=False)
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join()
            self.loop.close()

    def drain(self):
        async def finish():
            await asyncio.gather(*(task for task in asyncio.all_tasks()
                                   if task is not asyncio.current_task()), return_exceptions=True)
        asyncio.run_coroutine_threadsafe(finish(), self.loop).result()

    def wait(self, operation, *, cancellable=True):
        future = asyncio.run_coroutine_threadsafe(operation, self.loop)
        try:
            while True:
                if cancellable:
                    check_cancelled()
                try:
                    return future.result(timeout=0.25)
                except FutureTimeout:
                    if future.done():
                        return future.result()
        except BaseException:
            future.cancel()
            self.drain()
            raise

    @contextmanager
    def stream(self, endpoint, headers, payload):
        request = self.client.build_request("POST", endpoint, headers=headers, json=payload)
        response = self.wait(self.client.send(request, stream=True))
        try:
            yield response
        finally:
            self.wait(response.aclose(), cancellable=False)

    def lines(self, response):
        queue = SimpleQueue()

        async def receive():
            try:
                async for line in response.aiter_lines():
                    queue.put((line, None))
            except BaseException as exc:
                queue.put((None, exc))
            finally:
                queue.put((None, None))

        future = asyncio.run_coroutine_threadsafe(receive(), self.loop)
        try:
            while True:
                check_cancelled()
                try:
                    line, error = queue.get(timeout=0.25)
                except Empty:
                    continue
                if error is not None:
                    raise error
                if line is None:
                    return
                yield line
        finally:
            future.cancel()
            self.drain()


def _post_before_deadline(url: str, endpoint: str, headers: dict[str, str],
                          payload: dict[str, Any], deadline: float) -> httpx.Response:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise WorkspaceError("模型调用已达请求截止时间", 504)
    with _ModelIO(remaining, url) as io:
        async def post():
            async with asyncio.timeout(remaining):
                return await io.client.post(endpoint, headers=headers, json=payload)
        try:
            return io.wait(post())
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise WorkspaceError("模型调用已达请求截止时间", 504) from exc


def _truncated_reason(data: Any) -> str | None:
    if not isinstance(data, dict):
        return None
    choice = (data.get("choices") or [{}])[0]
    delta = data.get("delta")
    for reason in (
        choice.get("finish_reason") if isinstance(choice, dict) else None,
        data.get("stop_reason"),
        delta.get("stop_reason") if isinstance(delta, dict) else None,
        data.get("done_reason"),
        data.get("status"),
    ):
        if reason in ("length", "max_tokens", "incomplete", "content_filter"):
            return str(reason)
    return None


def _truncated_reply_error(reason: str, max_tokens: int) -> WorkspaceError:
    hint = f"（{reason}，max_tokens={max_tokens}）" if max_tokens > 0 else f"（{reason}）"
    return WorkspaceError(
        f"模型输出被截断{hint}，结果未保存", 502,
        code="model_output_limit",
    )


def _reject_truncated_reply(data: Any, *, max_tokens: int = 0) -> None:
    reason = _truncated_reason(data)
    if reason:
        raise _truncated_reply_error(reason, max_tokens)


def _normalize_base_url(base_url: str) -> str:
    """规范化模型服务 Base URL：去首尾空白与末尾斜杠，并剥离误贴的终结点后缀。"""
    raw = (base_url or "").strip().rstrip("/")
    for suffix in ("/chat/completions", "/messages", "/responses", "/api/tags", "/models"):
        if raw.endswith(suffix):
            raw = raw[: -len(suffix)].rstrip("/")
            break
    return raw


@lru_cache(maxsize=64)
def _reasoning_catalog(url: str, model_id: str, _window: int) -> dict[str, Any]:
    try:
        with _build_http_client(4.0, target_url=url) as client:
            if model_id:
                response = client.post(f"{url.removesuffix('/v1')}/api/show", json={"model": model_id})
            else:
                parsed = urlsplit(url)
                response = client.get(f"{parsed.scheme}://{parsed.netloc}/api/v1/models")
            response.raise_for_status()
            data = response.json()
    except (httpx.HTTPError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    if model_id:
        return data
    rows = data.get("data")
    return {row["id"]: row for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)} if isinstance(rows, list) else {}


def _normalize_user_agent(user_agent: str) -> str:
    """规范化可选的自定义 User-Agent：清理换行防 Header 注入并限制长度。"""
    return (user_agent or "").replace("\r", "").replace("\n", "").strip()[:200]


def _extract_provider_error(payload: Any) -> str:
    """从通用网关错误响应体中提取可读错误摘要。"""
    if not isinstance(payload, dict):
        return ""
    err = payload.get("error")
    if isinstance(err, dict):
        msg = err.get("message") or err.get("msg") or err.get("detail")
        if isinstance(msg, str) and msg.strip():
            return msg.strip()
    elif isinstance(err, str) and err.strip():
        return err.strip()
    for key in ("msg", "message", "detail"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip() and val.strip().lower() not in ("success", "ok"):
            return val.strip()
    return ""


def _zero_catalog_price(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return False
    try:
        return Decimal(str(value)).is_zero()
    except InvalidOperation:
        return False


def _is_openrouter_free_text_model(item: Any) -> bool:
    if not isinstance(item, dict):
        return False
    architecture = item.get("architecture")
    if not isinstance(architecture, dict) or architecture.get("output_modalities") != ["text"]:
        return False
    inputs = architecture.get("input_modalities")
    if not isinstance(inputs, list) or "text" not in inputs:
        return False
    endpoints = item.get("endpoints")
    if endpoints is not None and (
        not isinstance(endpoints, list) or "/api/v1/chat/completions" not in endpoints
    ):
        return False

    pricing = item.get("pricing")
    if not isinstance(pricing, dict) or not {"prompt", "completion"}.issubset(pricing):
        return False
    overrides = pricing.get("overrides", [])
    return isinstance(overrides, list) and all(
        isinstance(rates, dict) and all(
            _zero_catalog_price(rates[field]) for field in _OPENROUTER_TEXT_PRICES if field in rates
        )
        for rates in (pricing, *overrides)
    )


def _extract_model_ids(
    payload: Any, *, keyword: str = "", include: Callable[[Any], bool] | None = None
) -> list[str]:
    items: list[Any] = []
    if isinstance(payload, dict):
        for key in ("data", "models"):
            if isinstance(payload.get(key), list):
                items.extend(payload[key])
    elif isinstance(payload, list):
        items = payload

    out: set[str] = set()
    for item in items:
        if include is not None and not include(item):
            continue
        mid = ""
        if isinstance(item, str):
            mid = item.strip()
        elif isinstance(item, dict):
            for k in ("id", "name", "model"):
                v = item.get(k)
                if isinstance(v, str) and v.strip():
                    mid = v.strip()
                    break
        if mid.startswith("models/"):
            mid = mid[len("models/") :]
        names: tuple[Any, ...] = (mid,)
        if keyword and isinstance(item, dict):
            names += tuple(item.get(key) for key in ("name", "display_name", "displayName", "canonical_slug"))
        if mid and (not keyword or any(isinstance(name, str) and keyword in name.casefold() for name in names)):
            out.add(mid)
    return sorted(out)


from mica.llm.runtime import (
    estimate_payload_tokens,
    estimate_text_tokens,
    input_budget_for,
    pack_units,
)
from mica.llm.providers import (
    list_provider_presets,
    register_provider_spec,
    sync_provider_directory,
)
from mica.llm.runtime import (
    PoolRouteContext,
    list_pool_strategies,
    route_pool_candidates,
)

for _builtin_preset in PROVIDER_PRESETS:
    register_provider_spec(_builtin_preset, builtin=True)


class SettingsStore(TavilyPoolMixin, DomainPromptsMixin, AutonomyAndChannelsMixin):
    _build_http_client = staticmethod(_build_http_client)
    _mask_secret_value = staticmethod(mask_secret_value)
    _detect_protocol = staticmethod(detect_protocol)
    # 应用模型路由：每个应用可绑定一组有序模型池与独立推理/装箱参数；未配置的应用沿用全局默认模型。
    MODEL_APPS = {
        "screening": "信息处理（AI筛选与提炼、摘要提纯与信号聚簇）",
        "reading": "精读伴读（技术伴读、追问与资料简报）",
        "chat": "智库搜索（AI 智库对话、有据问答与多文档推导）",
        "writing": "工坊写作（多文档融合创作与画像提炼）",
        "research": "专题研究（专题深挖精筛、增量去重与库内外合流研判）",
        "sleep": "睡梦复盘（夜间品味反思、方向校准与 AI 寻源推荐）",
    }

    APP_STRATEGIES = ("primary_backup", "pool")

    DEFAULT_APP_CONFIGS: dict[str, dict[str, Any]] = {
        "screening": {
            "strategy": "primary_backup",
            "thinking": "default",
            "reasoning_effort": "low",
            "retries": 1,
            "max_output_tokens": 8192,
            "timeout_seconds": 120,
            "max_input_tokens": 64000,
            "max_item_chars": 4000,
            "workers": 1,
        },
        "reading": {
            "strategy": "primary_backup",
            "thinking": "default",
            "reasoning_effort": "default",
            "retries": 1,
            "max_output_tokens": 16000,
            "timeout_seconds": 240,
            "max_input_tokens": 128000,
            "max_item_chars": 80000,
            "workers": 1,
        },
        "writing": {
            "strategy": "primary_backup",
            "thinking": "default",
            "reasoning_effort": "default",
            "retries": 1,
            "max_output_tokens": 16000,
            "timeout_seconds": 180,
            "max_input_tokens": 128000,
            "max_item_chars": 40000,
            "workers": 1,
        },
        "research": {
            "strategy": "primary_backup",
            "thinking": "default",
            "reasoning_effort": "default",
            "retries": 1,
            "max_output_tokens": 12000,
            "timeout_seconds": 600,
            "max_input_tokens": 128000,
            "max_item_chars": 40000,
            "workers": 1,
        },
        "sleep": {
            "strategy": "primary_backup",
            "thinking": "default",
            "reasoning_effort": "low",
            "retries": 1,
            "max_output_tokens": 4096,
            "timeout_seconds": 120,
            "max_input_tokens": 32000,
            "max_item_chars": 4000,
            "workers": 1,
        },
        "chat": {
            "strategy": "primary_backup",
            "thinking": "default",
            "reasoning_effort": "low",
            "retries": 1,
            "max_output_tokens": 8192,
            "timeout_seconds": 180,
            "max_input_tokens": 128000,
            "max_item_chars": 80000,
            "workers": 1,
        },
    }

    estimate_text_tokens = staticmethod(estimate_text_tokens)

    @classmethod
    def _normalize_app_configs(
        cls,
        raw_configs: Any,
        legacy_workers: Any = None,
        legacy_routes: dict[str, list[str]] | None = None,
    ) -> dict[str, dict[str, Any]]:
        configs: dict[str, dict[str, Any]] = {}
        raw_map = raw_configs if isinstance(raw_configs, dict) else {}
        legacy_map = legacy_workers if isinstance(legacy_workers, dict) else {}
        for app, defaults in cls.DEFAULT_APP_CONFIGS.items():
            src = raw_map.get(app) if isinstance(raw_map.get(app), dict) else {}
            thinking = str(src.get("thinking") or defaults["thinking"]).strip().lower()
            if thinking not in ("default", "off", "on"):
                thinking = defaults["thinking"]
            effort = str(src.get("reasoning_effort") or defaults["reasoning_effort"]).strip().lower()
            if effort not in ("default", *model_reasoning.LEVELS):
                effort = defaults["reasoning_effort"]
            default_strategy = "pool" if (legacy_routes or {}).get(app) else defaults["strategy"]
            strategy = str(src.get("strategy") or default_strategy).strip().lower()
            if strategy not in cls.APP_STRATEGIES and strategy not in list_pool_strategies():
                strategy = defaults["strategy"]

            def _clamp_int(val: Any, fallback: int, lo: int, hi: int, *, allow_zero: bool = False) -> int:
                try:
                    n = int(val)
                except (TypeError, ValueError):
                    return fallback
                if allow_zero and n == 0:
                    return 0
                return max(lo, min(n, hi))

            workers_src = src.get("workers") if "workers" in src else legacy_map.get(app, defaults["workers"])
            workers = _clamp_int(workers_src, defaults["workers"], 1, 8)
            configs[app] = {
                "strategy": "pool" if app == "screening" and workers > 1 else strategy,
                "thinking": thinking,
                "reasoning_effort": effort,
                "retries": _clamp_int(src.get("retries", defaults["retries"]), defaults["retries"], 0, 3),
                "max_output_tokens": _clamp_int(
                    src.get("max_output_tokens", defaults["max_output_tokens"]),
                    defaults["max_output_tokens"],
                    256,
                    65536,
                    allow_zero=True,
                ),
                "timeout_seconds": _clamp_int(
                    src.get("timeout_seconds", defaults["timeout_seconds"]),
                    defaults["timeout_seconds"],
                    10,
                    1800,
                    allow_zero=True,
                ),
                "max_input_tokens": _clamp_int(
                    src.get("max_input_tokens", defaults["max_input_tokens"]),
                    defaults["max_input_tokens"],
                    2000 if app == "sleep" else 4000,
                    256000,
                ),
                "max_item_chars": _clamp_int(
                    src.get("max_item_chars", defaults["max_item_chars"]),
                    defaults["max_item_chars"],
                    500,
                    120000,
                ),
                "workers": workers,
            }
            if app == "sleep":
                configs[app].update({key: defaults[key] for key in ("retries", "max_item_chars", "workers")})
        return configs

    @staticmethod
    def _stored_app_routes(pool: dict[str, Any]) -> dict[str, list[str]]:
        apps = pool.get("apps") or {}
        if "sleep" not in apps and "sleep" not in (pool.get("app_configs") or {}) and apps.get("screening"):
            return {**apps, "sleep": apps["screening"]}
        return apps

    def __init__(self, workspace: WorkspaceStore, *, profile_provider: Callable[[], dict[str, Any] | None] | None = None):
        self.workspace = workspace
        self.profile_provider = profile_provider
        self.secrets_path = workspace.root / ".secrets.json"
        self.env_file = workspace.root.parent / "config" / "secrets.env"
        self._pool_lock = threading.Lock()
        self._pool_rr: dict[str, int] = {}
        self._pool_inflight: dict[str, int] = {}

    def open(self) -> None:
        self._load_env_file()
        with self.workspace.connection(write=True) as db:
            from mica.core.schema import ensure_shared_schema
            ensure_shared_schema(db)
            db.execute(
                """CREATE TABLE IF NOT EXISTS autonomy_logs (
                    id TEXT PRIMARY KEY,
                    action_type TEXT NOT NULL,
                    target_ref TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    before_state TEXT NOT NULL,
                    after_state TEXT NOT NULL,
                    undone INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS budget_ledger (
                    day TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    used INTEGER NOT NULL,
                    cap INTEGER NOT NULL,
                    PRIMARY KEY (day, kind)
                )"""
            )
            db.execute(model_usage.SCHEMA)
            model_usage.ensure_app_dimension(db)
            db.execute(
                """CREATE TABLE IF NOT EXISTS tavily_key_pool_state (
                    fingerprint TEXT PRIMARY KEY,
                    jailed_month TEXT NOT NULL DEFAULT '',
                    jailed_until TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT '',
                    last_status INTEGER NOT NULL DEFAULT 0,
                    last_used_at TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                )"""
            )
            for key, default in (
                ("model", DEFAULT_MODEL),
                ("search", DEFAULT_SEARCH),
                ("autonomy", DEFAULT_AUTONOMY),
                ("model_pool", DEFAULT_POOL),
                ("domain_prompts", DEFAULT_DOMAIN_PROMPTS),
                ("output_language", DEFAULT_OUTPUT_LANGUAGE),
                ("wechat_mp", DEFAULT_WECHAT_MP),
                ("studio_channels", DEFAULT_STUDIO_CHANNELS),
            ):
                db.execute(
                    "INSERT OR IGNORE INTO workspace_settings VALUES (?,?,?,?)",
                    (key, _json(default), _id(), _now()),
                )
            self._apply_defaults_upgrade(db)

    def _apply_defaults_upgrade(self, db: Any) -> None:
        """默认值升级迁移（v2→v5）：仅把等于旧版默认的值改为新默认，用户自定义保留；幂等。"""
        ver_row = db.execute("SELECT value FROM workspace_settings WHERE key='defaults_version'").fetchone()
        cur_ver = json.loads(ver_row[0]) if ver_row else 0
        if isinstance(cur_ver, int) and cur_ver >= 5:
            return
        ts = _now()

        def _update(key: str, value: Any) -> None:
            db.execute("UPDATE workspace_settings SET value=?,updated_at=? WHERE key=?", (_json(value), ts, key))

        if not isinstance(cur_ver, int) or cur_ver < 2:
            row = db.execute("SELECT value FROM workspace_settings WHERE key='search'").fetchone()
            if row:
                value = json.loads(row[0])
                if isinstance(value, dict) and value.get("daily_search_cap") == 20:
                    value["daily_search_cap"] = 100
                    _update("search", value)
            # 模型池：0.1.1 旧默认输出 4096/8192/16000、超时 120/180 → 32768/300
            row = db.execute("SELECT value FROM workspace_settings WHERE key='model_pool'").fetchone()
            if row:
                pool = json.loads(row[0])
                changed = False
                models = pool.get("models")
                for item in models if isinstance(models, list) else []:
                    if not isinstance(item, dict):
                        continue
                    if item.get("max_output_tokens") in (4096, 8192, 16000):
                        item["max_output_tokens"] = 32768
                        changed = True
                    if item.get("timeout_seconds") in (120, 180):
                        item["timeout_seconds"] = 300
                        changed = True
                if changed:
                    _update("model_pool", pool)
            # 文章时间窗：新默认 90 天，存量未设置的源一次性写入
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "feed_sources" in tables:
                for row in db.execute("SELECT id, config_json FROM feed_sources").fetchall():
                    cfg = json.loads(row["config_json"] or "{}")
                    if "max_age_days" in cfg:
                        continue
                    cfg["max_age_days"] = 90
                    db.execute("UPDATE feed_sources SET config_json=? WHERE id=?", (_json(cfg), row["id"]))

        if not isinstance(cur_ver, int) or cur_ver < 4:
            pool_row = db.execute("SELECT value FROM workspace_settings WHERE key='model_pool'").fetchone()
            if pool_row:
                pool = json.loads(pool_row[0])
                sleep_cfg = (pool.get("app_configs") or {}).get("sleep")
                if isinstance(sleep_cfg, dict) and sleep_cfg.get("max_input_tokens") == 4500:
                    sleep_cfg["max_input_tokens"] = 16000
                    _update("model_pool", pool)

        db.execute(
            "INSERT OR REPLACE INTO workspace_settings VALUES ('defaults_version',?,?,?)",
            (_json(5), _id(), ts),
        )

    def get_output_language(self) -> dict[str, Any]:
        with self.workspace.connection() as db:
            row = db.execute("SELECT * FROM workspace_settings WHERE key='output_language'").fetchone()
            value = read_language_value(db)
        if row is None:
            return {"value": dict(DEFAULT_OUTPUT_LANGUAGE), "revision_id": "", "updated_at": None, "options": OUTPUT_LANGUAGES, "default_titles": {key: template_words(value["language"])[key] for key in ("creation_studio", "research_memo", "comparison", "decision_record", "briefing", "impact", "qa_note")}}
        return {"value": value, "revision_id": row["revision_id"], "updated_at": row["updated_at"], "options": OUTPUT_LANGUAGES, "default_titles": {key: template_words(value["language"])[key] for key in ("creation_studio", "research_memo", "comparison", "decision_record", "briefing", "impact", "qa_note")}}

    def update_output_language(self, body: dict[str, Any]) -> dict[str, Any]:
        language, model_uid = body.get("language"), body.get("private_model_uid", "")
        if not isinstance(language, str) or language not in {item["id"] for item in OUTPUT_LANGUAGES} or not isinstance(model_uid, str):
            raise WorkspaceError("输出语言或私有模型配置无效", 422)
        with self.workspace.connection(write=True) as db:
            row = db.execute("SELECT * FROM workspace_settings WHERE key='output_language'").fetchone()
            if row is None or row["revision_id"] != body.get("revision_id"):
                raise WorkspaceError("输出语言配置已变更，请刷新后保存", 409)
            pool = db.execute("SELECT value FROM workspace_settings WHERE key='model_pool'").fetchone()
            models = json.loads(pool[0])["models"] if pool else []
            if model_uid and not any(m["uid"] == model_uid and m.get("enabled") and m.get("is_private_boundary") for m in models):
                raise WorkspaceError("本地资料只能选择已启用且标记为私有边界的模型", 422)
            value = {"version": 1, "language": language, "private_model_uid": model_uid}
            db.execute("UPDATE workspace_settings SET value=?,revision_id=?,updated_at=? WHERE key='output_language'", (_json(value), _id(), _now()))
        return self.get_output_language()

    def _load_env_file(self) -> dict[str, str]:
        loaded: dict[str, str] = {}
        if not self.env_file.is_file():
            return loaded
        try:
            for raw in self.env_file.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k:
                    loaded[k] = v
                    if k not in os.environ and v:
                        os.environ[k] = v
        except OSError:
            pass
        return loaded

    def available_env_keys(self) -> list[dict[str, Any]]:
        """返回已检测到值的环境变量名称列表（脱敏显示，不返回明文）。"""
        self._load_env_file()
        sync_provider_directory(self.workspace.root)
        candidates = {p["default_env"] for p in list_provider_presets() if p.get("default_env")}
        candidates.update(
            {
                "BIGMODEL_API_KEY",
                "BIGMODEL2_API_KEY",
                "OPENAI_COMPAT_API_KEY",
                "DEEPSEEK_API_KEY",
                "OPENAI_API_KEY",
                "ANTHROPIC_API_KEY",
                "GEMINI_API_KEY",
                "DASHSCOPE_API_KEY",
                "MOONSHOT_API_KEY",
                "ARK_API_KEY",
                "SILICONFLOW_API_KEY",
                "OPENROUTER_API_KEY",
            }
        )
        for k in os.environ:
            if k.endswith(("_API_KEY", "_KEY")) and not k.startswith("TAVILY_"):
                if "SECRET" not in k and "PASSWORD" not in k:
                    candidates.add(k)
        out = []
        for k in sorted(candidates):
            val = os.environ.get(k, "").strip()
            if val:
                out.append({"name": k, "masked": mask_secret_value(val)})
        return out

    def _read_secrets(self) -> dict[str, str]:
        if not self.secrets_path.exists():
            return {}
        try:
            data = json.loads(self.secrets_path.read_text("utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_secret(self, name: str, value: str) -> None:
        self._write_secrets({name: value})

    def licensed_credentials(self, db: Any, adapter: str) -> Credentials:
        provider_for(adapter)
        name = f"licensed_{adapter}"
        row = db.execute("SELECT revision_id FROM workspace_settings WHERE key=?", (name,)).fetchone()
        secrets = self._read_secrets()
        if row is None or row[0] != secrets.get(f"{name}_revision"):
            return Credentials()
        return Credentials(secrets.get(f"{name}_api_key", ""), secrets.get(f"{name}_institution_token", ""))

    def write_licensed_credentials(self, db: Any, adapter: str, credentials: Credentials) -> None:
        provider_for(adapter)
        name = f"licensed_{adapter}"
        revision = _id() if credentials.api_key else ""
        self._write_secrets({
            f"{name}_revision": revision,
            f"{name}_api_key": credentials.api_key,
            f"{name}_institution_token": credentials.institution_token,
        })
        if revision:
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings VALUES (?,?,?,?)",
                (name, "{}", revision, _now()),
            )
        else:
            db.execute("DELETE FROM workspace_settings WHERE key=?", (name,))

    def _write_secrets(self, changes: dict[str, str]) -> None:
        if not changes:
            return
        with file_lock(self.secrets_path.with_suffix(".lock"), exclusive=True, blocking=True):
            secrets = self._read_secrets()
            for name, value in changes.items():
                if value:
                    secrets[name] = value
                else:
                    secrets.pop(name, None)
            staged: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=self.secrets_path.parent, prefix=".secrets-", delete=False,
                ) as stream:
                    staged = Path(stream.name)
                    json.dump(secrets, stream, ensure_ascii=False, indent=2)
                    stream.flush()
                    os.fsync(stream.fileno())
                # 先关闭临时文件句柄再替换，避免 Windows 上因文件仍被打开导致 PermissionError。
                os.replace(staged, self.secrets_path)
                self.workspace._sync_dir(self.secrets_path.parent)
            finally:
                if staged is not None:
                    staged.unlink(missing_ok=True)

    def get_setting(self, key: str) -> dict[str, Any]:
        with self.workspace.connection() as db:
            row = db.execute(
                "SELECT value, revision_id, updated_at FROM workspace_settings WHERE key=?",
                (key,),
            ).fetchone()
        if row is None:
            raise WorkspaceError("配置项不存在", 404)
        if key == "search":
            from .search_providers import SearchProviders
            return SearchProviders(self).view()
        payload = json.loads(row["value"])
        secrets = self._read_secrets()
        if key == "model":
            payload["api_key_configured"] = bool(secrets.get("model_api_key"))
        return {
            "key": key,
            "value": payload,
            "revision_id": row["revision_id"],
            "updated_at": row["updated_at"],
        }

    def _resolve_key(
        self,
        *,
        raw_key: str = "",
        api_key_env: str = "",
        existing_uid: str = "",
        expected_base_url: str = "",
    ) -> str:
        self._load_env_file()
        rk = (raw_key or "").strip()
        if rk:
            env_ref = _extract_env_name(rk)
            return os.environ.get(env_ref, "").strip() if env_ref else rk
        env_name = (api_key_env or "").strip()
        if not env_name and existing_uid:
            pool = self.get_setting("model_pool")["value"]
            existing = next((m for m in pool.get("models", []) if m["uid"] == existing_uid), None)
            if existing is not None and (
                not expected_base_url
                or _normalize_base_url(existing.get("base_url", "")) == _normalize_base_url(expected_base_url)
            ):
                env_name = existing.get("api_key_env", "")
                if not env_name:
                    return self._read_secrets().get(f"pool_model_{existing_uid}", "").strip()
        if env_name:
            return os.environ.get(env_name, "").strip()
        return ""

    def get_model_pool(self) -> dict[str, Any]:
        self._load_env_file()
        record = self.get_setting("model_pool")
        pool = record["value"]
        secrets = self._read_secrets()
        runlog.register_models(pool.get("models", []))
        models = []
        for m in pool.get("models", []):
            uid = m["uid"]
            env_name = m.get("api_key_env", "")
            env_val = os.environ.get(env_name, "").strip() if env_name else ""
            sec_val = secrets.get(f"pool_model_{uid}", "").strip()
            raw_val = env_val if env_name else sec_val
            proto = detect_protocol(m.get("base_url", ""), m.get("protocol", ""))
            custom_pricing = m.get("pricing") if isinstance(m.get("pricing"), dict) else None
            resolved_pricing = model_pricing.resolve_pricing(m.get("model_id", ""), proto, custom_pricing).to_dict()
            models.append(
                {
                    **m,
                    "protocol": proto,
                    "user_agent": _normalize_user_agent(str(m.get("user_agent") or "")),
                    "max_output_tokens": int(m.get("max_output_tokens") or 32768),
                    "timeout_seconds": int(m.get("timeout_seconds") or 300),
                    "api_key_configured": bool(raw_val) or proto == "ollama",
                    "api_key_masked": mask_secret_value(raw_val),
                    "pricing": custom_pricing,
                    "resolved_pricing": resolved_pricing,
                }
            )
        known = {m["uid"] for m in models}
        saved_apps = self._stored_app_routes(pool)
        apps = {
            app: [u for u in saved_apps[app] if u in known]
            for app in self.MODEL_APPS
            if app in saved_apps
        }
        app_configs = self._normalize_app_configs(
            pool.get("app_configs"), pool.get("app_workers"), apps,
        )
        return {
            "models": models,
            "active_model_uid": pool.get("active_model_uid", ""),
            "apps": apps,
            "app_labels": self.MODEL_APPS,
            "app_configs": app_configs,
            "app_reasoning_recommendations": {
                **{
                    app: {key: defaults[key] for key in ("thinking", "reasoning_effort")}
                    for app, defaults in self.DEFAULT_APP_CONFIGS.items()
                },
                "reading": {"thinking": "on", "reasoning_effort": "low"},
                "writing": {"thinking": "on", "reasoning_effort": "medium"},
                "research": {"thinking": "on", "reasoning_effort": "medium"},
            },
            "app_workers": {"screening": app_configs["screening"]["workers"]},
            "revision_id": record["revision_id"],
            "presets": (sync_provider_directory(self.workspace.root), list_provider_presets())[1],
            "available_envs": self.available_env_keys(),
            "env_base_url": os.environ.get("OPENAI_COMPAT_BASE_URL", "").strip(),
        }

    def save_model_pool(self, body: dict[str, Any]) -> dict[str, Any]:
        raw_models = body.get("models")
        if not isinstance(raw_models, list) or len(raw_models) > 100:
            raise WorkspaceError("模型池列表格式无效", 422)
        active_uid = str(body.get("active_model_uid") or "").strip()
        candidates: list[tuple[dict[str, Any], str, str]] = []
        seen: set[str] = set()
        for item in raw_models:
            if not isinstance(item, dict):
                continue
            model_id = str(item.get("model_id") or "").strip()
            base_url = str(item.get("base_url") or "").strip().rstrip("/")
            if not model_id or not base_url:
                continue
            parts = urlsplit(base_url)
            if parts.scheme not in ("http", "https") or not parts.netloc:
                raise WorkspaceError(f"模型 {model_id} 的 Base URL 无效", 422)
            if parts.scheme == "http" and parts.hostname not in (
                "127.0.0.1",
                "localhost",
                "::1",
            ):
                raise WorkspaceError(f"非本机模型地址必须使用 HTTPS：{base_url}", 422)
            provider = str(item.get("provider") or "").strip()[:64] or "custom"
            proto = detect_protocol(base_url, str(item.get("protocol") or ""))
            uid = str(item.get("uid") or "").strip() or _id()
            if uid in seen:
                raise WorkspaceError("模型接入 ID 重复，请为每组凭据使用独立 ID", 422)
            seen.add(uid)
            env_name = str(item.get("api_key_env") or "").strip()
            new_key = str(item.get("new_api_key") or "").strip()
            if new_key.startswith("$"):
                env_name = _extract_env_name(new_key)
                new_key = ""
            if new_key:
                env_name = ""
            copy_key_from_uid = "" if (new_key or env_name) else str(item.get("copy_key_from_uid") or "").strip()
            is_private = bool(item.get("is_private_boundary", False))
            if parts.hostname in ("127.0.0.1", "localhost", "::1"):
                is_private = bool(item.get("is_private_boundary", True))
            custom_pricing = model_pricing.normalize_custom_pricing(item.get("pricing"))
            user_agent = _normalize_user_agent(str(item.get("user_agent") or ""))
            entry_dict: dict[str, Any] = {
                "uid": uid,
                "label": str(item.get("label") or model_id).strip()[:120],
                "model_id": model_id[:200],
                "provider": provider,
                "protocol": proto,
                "base_url": base_url,
                "api_key_env": env_name[:120],
                "is_private_boundary": is_private,
                "max_output_tokens": max(256, min(int(item.get("max_output_tokens") or 32768), 65536)),
                "timeout_seconds": max(5, min(int(item.get("timeout_seconds") or 300), 1800)),
                "enabled": bool(item.get("enabled", True)),
            }
            if item.get("context_window") not in (None, "", 0):
                try:
                    entry_dict["context_window"] = max(2000, min(int(item["context_window"]), 2_000_000))
                except (TypeError, ValueError):
                    pass
            if user_agent:
                entry_dict["user_agent"] = user_agent
            if custom_pricing is not None:
                entry_dict["pricing"] = custom_pricing
            candidates.append((entry_dict, new_key, copy_key_from_uid))

        with self.workspace.connection(write=True) as db:
            old = db.execute("SELECT value, revision_id FROM workspace_settings WHERE key='model_pool'").fetchone()
            expected = body.get("revision_id")
            if expected is not None and (old is None or old["revision_id"] != expected):
                raise WorkspaceError("模型池已变化，请刷新后重新编辑", 409)
            previous_pool = json.loads(old["value"]) if old else {}
            prev_by_uid = {m["uid"]: m for m in previous_pool.get("models", [])}
            existing_ids = set(prev_by_uid)
            secrets = self._read_secrets()
            draft_by_uid = {m["uid"]: (m, k) for m, k, _ in candidates}
            resolved_candidates: list[tuple[dict[str, Any], str]] = []
            for model, key, src_uid in candidates:
                if src_uid and not key and not model["api_key_env"]:
                    src_model = prev_by_uid.get(src_uid) or (draft_by_uid.get(src_uid) or (None, ""))[0]
                    if src_model is not None and _normalize_base_url(src_model.get("base_url", "")) == _normalize_base_url(model["base_url"]):
                        src_env = str(src_model.get("api_key_env") or "").strip()
                        if src_env:
                            model["api_key_env"] = src_env[:120]
                        else:
                            src_secret = secrets.get(f"pool_model_{src_uid}", "").strip() or (draft_by_uid.get(src_uid) or (None, ""))[1]
                            if src_secret:
                                key = src_secret
                resolved_candidates.append((model, key))
            changes: dict[str, str] = {}
            cleaned: list[dict[str, Any]] = []

            def account(model: dict[str, Any], key: str) -> tuple[str, ...]:
                env = model["api_key_env"]
                secret = ("env", env) if env else ("key", key or secrets.get(f"pool_model_{model['uid']}", ""))
                return (model["provider"], model["protocol"], model["base_url"], model["model_id"], *secret)

            # 保留已有 ID 的外部引用，只合并新导入的同账户条目。
            accounts: dict[tuple[str, ...], dict[str, Any]] = {}
            for model, key in resolved_candidates:
                if model["uid"] in existing_ids:
                    accounts.setdefault(account(model, key), model)
            for model, key in resolved_candidates:
                uid = model["uid"]
                identity = account(model, key)
                if uid not in existing_ids and identity in accounts:
                    original = accounts[identity]
                    if uid == active_uid:
                        active_uid = original["uid"]
                    original["enabled"] = original["enabled"] or model["enabled"]
                    continue
                accounts.setdefault(identity, model)
                cleaned.append(model)
                slot = f"pool_model_{uid}"
                if key or (model["api_key_env"] and slot in secrets):
                    changes[slot] = key

            seen_aliases: set[str] = set()
            for model in cleaned:
                if not model["enabled"]:
                    continue
                display = (model.get("label") or model["model_id"]).strip()
                norm = display.lower()
                if norm in seen_aliases:
                    raise WorkspaceError(
                        f"模型别名「{display}」重复，请为不同密钥的模型设置唯一别名", 422
                    )
                seen_aliases.add(norm)

            chosen = next((m for m in cleaned if m["enabled"] and m["uid"] == active_uid), None)
            chosen = chosen or next((m for m in cleaned if m["enabled"]), None)
            active_uid = chosen["uid"] if chosen else ""
            # 应用模型路由：只保留指向现存模型的有序池，丢弃停用/删除造成的悬空引用。
            previous_apps = self._stored_app_routes(previous_pool)
            raw_apps = body.get("apps", previous_apps)
            apps: dict[str, list[str]] = {}
            if isinstance(raw_apps, dict):
                saved_ids = {m["uid"] for m in cleaned}
                for app, uids in raw_apps.items():
                    if app not in self.MODEL_APPS or not isinstance(uids, list):
                        continue
                    ordered: list[str] = []
                    for uid in uids:
                        uid = str(uid).strip()
                        if uid in saved_ids and uid not in ordered:
                            ordered.append(uid)
                    if ordered:
                        apps[app] = ordered[:16]
            app_configs = self._normalize_app_configs(
                body.get("app_configs", previous_pool.get("app_configs")),
                body.get("app_workers", previous_pool.get("app_workers")), previous_apps,
            )
            app_workers = {"screening": app_configs["screening"]["workers"]}
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings VALUES ('model_pool',?,?,?)",
                (_json({"models": cleaned, "active_model_uid": active_uid, "apps": apps,
                        "app_configs": app_configs, "app_workers": app_workers}), _id(), _now()),
            )
            # 同步更新基础 model 视图配置，保持单一真实源联动
            if chosen:
                base_cfg = {
                    "enabled": True,
                    "provider": chosen["protocol"],
                    "endpoint": chosen["base_url"],
                    "model": chosen["model_id"],
                    "is_private_boundary": chosen["is_private_boundary"],
                    "daily_cost_cap_cny": budgets.read_cost_limit(db),
                }
                db.execute(
                    "INSERT OR REPLACE INTO workspace_settings VALUES ('model',?,?,?)",
                    (_json(base_cfg), _id(), _now()),
                )
            self._write_secrets(changes)
        return self.get_model_pool()

    def discover_models(
        self,
        *,
        base_url: str,
        protocol: str = "",
        api_key: str = "",
        api_key_env: str = "",
        existing_uid: str = "",
        user_agent: str = "",
        model_filter: str | None = None,
        keyword: str = "",
    ) -> dict[str, Any]:
        """探测 OpenAI / Anthropic / Ollama 兼容端点的可用模型列表（禁止 3xx 泄露密钥）。"""
        raw_url = _normalize_base_url(base_url)
        parsed = urlsplit(raw_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return {"ok": False, "models": [], "error": "请填写合法的 HTTP(S) 服务地址 (Base URL)"}
        if parsed.scheme == "http" and parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            return {"ok": False, "models": [], "error": "非本机模型地址必须使用 HTTPS"}

        public_catalog = model_filter is not None and parsed.hostname in model_reasoning.OPENROUTER_HOSTS
        include = _is_openrouter_free_text_model if public_catalog and model_filter == "free" else None
        keyword = keyword.strip().casefold()
        key = "" if public_catalog else self._resolve_key(
            raw_key=api_key, api_key_env=api_key_env, existing_uid=existing_uid, expected_base_url=raw_url
        )
        proto = detect_protocol(raw_url, protocol)
        if proto == "ollama":
            paths = ["/api/tags", "/v1/models", "/models"]
        elif raw_url.endswith("/v1"):
            paths = ["/models"]
        elif not parsed.path.strip("/"):
            # 纯域名优先探测标准 /v1/models，再回退 /models
            paths = ["/v1/models", "/models"]
        else:
            paths = ["/models", "/v1/models"]

        headers: dict[str, str] = {}
        if key:
            headers["Authorization"] = f"Bearer {key}"
            headers["x-api-key"] = key
            headers["anthropic-version"] = "2023-06-01"
        explicit_ua = _normalize_user_agent(user_agent)
        if explicit_ua:
            headers["User-Agent"] = explicit_ua

        # 优先级记录错误，避免高价值错误（如 401/403）被后续候选路径的 404 覆盖
        best_err: tuple[int, str] = (-1, "")

        def record_err(priority: int, msg: str) -> None:
            nonlocal best_err
            if priority >= best_err[0]:
                best_err = (priority, msg)

        with _build_http_client(15.0, target_url=raw_url) as client:
            for suffix in paths:
                active_ua = explicit_ua
                compat_idx = 0
                req_headers = dict(headers)
                while True:
                    try:
                        resp = client.get(f"{raw_url}{suffix}", headers=req_headers)
                    except Exception as exc:
                        record_err(1, f"请求失败: {exc}")
                        break

                    if 300 <= resp.status_code < 400:
                        return {
                            "ok": False,
                            "models": [],
                            "error": f"发现接口返回重定向（HTTP {resp.status_code}），已拒绝跟随以保护 API Key，请填写最终地址。",
                        }

                    # 自动模式下遇到 403 客户端拦截，依次尝试通用兼容客户端标识（不绑定具体厂商域名）
                    if resp.status_code == 403 and not explicit_ua and compat_idx < len(_COMPAT_USER_AGENTS):
                        active_ua = _COMPAT_USER_AGENTS[compat_idx]
                        compat_idx += 1
                        req_headers["User-Agent"] = active_ua
                        continue

                    body: Any = None
                    try:
                        body = resp.json()
                    except ValueError:
                        body = None

                    if resp.status_code in (401, 403):
                        detail = _extract_provider_error(body)
                        hint = "（如使用 Coding 订阅网关，请在高级/自定义连接切换其他客户端标识）" if resp.status_code == 403 else ""
                        msg = f"身份验证失败 (HTTP {resp.status_code})：{detail or '请检查 API Key 或环境变量是否有效'}{hint}"
                        record_err(3, msg)
                        break
                    if resp.status_code >= 400:
                        detail = _extract_provider_error(body)
                        prio = 0 if resp.status_code == 404 else 2
                        record_err(prio, f"接口返回 HTTP {resp.status_code}" + (f"：{detail}" if detail else ""))
                        break

                    if body is None:
                        record_err(2, "接口返回非 JSON 格式内容")
                        break

                    if isinstance(body, dict) and (
                        body.get("success") is False
                        or (body.get("msg") and str(body.get("msg")).lower() not in ("success", "ok"))
                        or (body.get("error") is not None and not body.get("data") and not body.get("models"))
                    ):
                        record_err(2, _extract_provider_error(body) or "端点拒绝请求")
                        break

                    found = _extract_model_ids(body)
                    if found:
                        if keyword or include is not None:
                            found = _extract_model_ids(body, keyword=keyword, include=include)
                        res: dict[str, Any] = {"ok": True, "models": found, "protocol": proto}
                        if active_ua:
                            res["user_agent"] = active_ua
                        return res
                    break

        last_err = best_err[1] or "端点未返回模型列表（部分网关关闭了 /models，可直接在下方手动添加模型 ID）"
        return {"ok": False, "models": [], "error": last_err, "protocol": proto}

    def test_model_entry(self, body: dict[str, Any]) -> dict[str, Any]:
        t0 = time.monotonic()
        uid = str(body.get("uid") or body.get("existing_uid") or "").strip()
        model_id = str(body.get("model_id") or "").strip()
        base_url = _normalize_base_url(str(body.get("base_url") or ""))
        proto = detect_protocol(base_url, str(body.get("protocol") or ""))
        parsed = urlsplit(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc or not model_id:
            return {
                "ok": False,
                "model": model_id,
                "protocol": proto,
                "latency_ms": 0,
                "category": "configuration",
                "error": "Base URL 格式无效或未填写 Model ID",
            }
        key = self._resolve_key(
            raw_key=str(body.get("new_api_key") or body.get("api_key") or ""),
            api_key_env=str(body.get("api_key_env") or ""),
            existing_uid=uid,
            expected_base_url=base_url,
        )
        if proto != "ollama" and not key:
            return {
                "ok": False,
                "model": model_id,
                "protocol": proto,
                "latency_ms": 0,
                "category": "auth",
                "error": "未配置 API Key 或环境变量为空",
            }
        explicit_ua = _normalize_user_agent(str(body.get("user_agent") or ""))
        pricing = body.get("pricing") if isinstance(body.get("pricing"), dict) else None

        def run_probe(probe_proto: str, probe_ua: str) -> str:
            return self._invoke_chat(
                base_url=base_url,
                protocol=probe_proto,
                model_id=model_id,
                api_key=key,
                system="这是一次连通性测试，请直接回答。",
                messages=[{"role": "user", "content": "请用50字左右简单介绍一下你自己。"}],
                usage_app="connection_test",
                max_tokens=256,
                timeout=30,
                custom_pricing=pricing,
                user_agent=probe_ua,
            )

        tried: set[tuple[str, str]] = set()
        queue: list[tuple[str, str]] = [(proto, explicit_ua)]
        last_exc: WorkspaceError | None = None
        while queue:
            probe_proto, probe_ua = queue.pop(0)
            if (probe_proto, probe_ua) in tried:
                continue
            tried.add((probe_proto, probe_ua))
            try:
                reply = run_probe(probe_proto, probe_ua)
                out: dict[str, Any] = {
                    "ok": True,
                    "model": model_id,
                    "protocol": probe_proto,
                    "latency_ms": int((time.monotonic() - t0) * 1000),
                    "reply": reply[:80],
                    "reply_preview": reply[:120],
                    "category": "connected",
                }
                if probe_ua:
                    out["user_agent"] = probe_ua
                return out
            except WorkspaceError as exc:
                last_exc = exc
                err_text = str(exc)
                if "HTTP 403" in err_text and not explicit_ua:
                    for compat_ua in _COMPAT_USER_AGENTS:
                        queue.append((probe_proto, compat_ua))
                elif "HTTP 404" in err_text and probe_proto in ("openai", "anthropic"):
                    alt_proto = "anthropic" if probe_proto == "openai" else "openai"
                    queue.append((alt_proto, probe_ua))

        return {
            "ok": False,
            "model": model_id,
            "protocol": proto,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "category": "provider_error",
            "error": str(last_exc) if last_exc else "测试失败",
        }

    def _prepare_chat_request(
        self,
        *,
        base_url: str,
        protocol: str,
        model_id: str,
        api_key: str,
        system: str,
        messages: list[dict[str, str]],
        max_tokens: int = 4096,
        reasoning_fields: dict[str, Any] | None = None,
        user_agent: str = "",
    ) -> tuple[str, str, dict[str, str], dict[str, Any]]:
        url = _normalize_base_url(base_url)
        headers = {"Content-Type": "application/json"}
        ua = _normalize_user_agent(user_agent)
        if ua:
            headers["User-Agent"] = ua
        parsed = urlsplit(url)
        token_field = "max_completion_tokens" if protocol == "openai" and parsed.hostname == "api.openai.com" else "max_tokens"
        payload: dict[str, Any] = {"model": model_id, token_field: max_tokens}
        if protocol == "anthropic":
            endpoint = url if url.endswith("/messages") else (f"{url}/messages" if url.endswith("/v1") else f"{url}/v1/messages")
            headers.update({"x-api-key": api_key, "anthropic-version": "2023-06-01"})
            payload.update(system=system, messages=messages)
        else:
            has_path = bool(parsed.path.strip("/"))
            endpoint = (
                url
                if url.endswith("/chat/completions")
                else (
                    f"{url}/v1/chat/completions"
                    if (protocol == "ollama" and not url.endswith("/v1") and "/v1/" not in url)
                    or (protocol != "ollama" and not has_path)
                    else f"{url}/chat/completions"
                )
            )
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            payload["messages"] = [{"role": "system", "content": system}, *messages]
        payload.update(reasoning_fields or {})
        return url, endpoint, headers, payload

    @staticmethod
    def _extract_nonstream_reply(protocol: str, data: Any) -> str:
        if not isinstance(data, dict):
            return ""
        if protocol == "anthropic":
            blocks = data.get("content")
            return "".join(
                block["text"]
                for block in blocks if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
            ).strip() if isinstance(blocks, list) else ""
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            return ""
        message = choices[0].get("message")
        content = message.get("content") if isinstance(message, dict) else None
        return content.strip() if isinstance(content, str) else ""

    def _record_usage_safe(
        self,
        *,
        day: str,
        model_id: str,
        protocol: str,
        usage: Any,
        usage_app: str,
        custom_pricing: dict[str, Any] | None = None,
    ) -> None:
        if isinstance(usage, dict):
            try:
                info = model_usage.extract_usage(protocol, usage)
                used_in = info["input_tokens"]
                used_out = info["output_tokens"]
                cached = info["cache_read_tokens"]
            except Exception:
                used_in = used_out = cached = None
            tok_summary = f"{used_in if used_in is not None else '?'}/{used_out if used_out is not None else '?'}"
            if isinstance(cached, int) and cached > 0:
                tok_summary += f" (cache:{cached})"
            runlog.log("LLM", "TOKENS", "", model=model_id, tokens=tok_summary, app=usage_app)
        try:
            model_usage.record(
                self.workspace,
                day=day,
                model_id=model_id,
                protocol=protocol,
                usage=usage if isinstance(usage, dict) else None,
                app=usage_app,
                custom_pricing=custom_pricing,
            )
        except sqlite3.Error as exc:
            LOGGER.warning("模型 Token 用量写入失败（%s）", type(exc).__name__)

    def _invoke_chat(
        self,
        *,
        base_url: str,
        protocol: str,
        model_id: str,
        api_key: str,
        system: str,
        messages: list[dict[str, str]],
        usage_app: str,
        max_tokens: int = 4096,
        timeout: int = 120,
        reasoning_fields: dict[str, Any] | None = None,
        usage_result: dict[str, Any] | None = None,
        max_payload_bytes: int = 0,
        custom_pricing: dict[str, Any] | None = None,
        user_agent: str = "",
        deadline: float | None = None,
        require_complete: bool = False,
    ) -> str:
        url, endpoint, headers, payload = self._prepare_chat_request(
            base_url=base_url,
            protocol=protocol,
            model_id=model_id,
            api_key=api_key,
            system=system,
            messages=messages,
            max_tokens=max_tokens,
            reasoning_fields=reasoning_fields,
            user_agent=user_agent,
        )
        if max_payload_bytes:
            estimated = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            if estimated > max_payload_bytes:
                raise WorkspaceError("请求载荷超过物理安全字节上限", 422)
            if usage_result is not None:
                usage_result["estimated_input_tokens"] = estimated
        check_cancelled()
        data = None
        day = _now()[:10]
        try:
            resp = _post_before_deadline(
                url, endpoint, headers, payload,
                deadline if deadline is not None else time.monotonic() + timeout,
            )
            if resp.status_code >= 400:
                raise ModelProviderError(resp.status_code, resp.text)
            try:
                data = resp.json()
            except ValueError as exc:
                raise WorkspaceError("模型响应不是有效的 JSON", 502) from exc
            if usage_result is not None:
                used_in, used_out = model_usage._tokens(
                    protocol, data.get("usage") if isinstance(data, dict) else None
                )
                usage_result.update(input_tokens=used_in, output_tokens=used_out)
        finally:
            self._record_usage_safe(
                day=day,
                model_id=model_id,
                protocol=protocol,
                usage=data.get("usage") if isinstance(data, dict) else None,
                usage_app=usage_app,
                custom_pricing=custom_pricing,
            )
        # 调用期间用户点了停止：这次结果作废，不让后续流程拿去落库（用量已在上面照常记账）。
        check_cancelled()
        if require_complete:
            _reject_truncated_reply(data, max_tokens=max_tokens)
        reply = self._extract_nonstream_reply(protocol, data)
        if not reply:
            raise WorkspaceError("模型返回正文为空", 502)
        return reply

    def _invoke_chat_stream(
        self,
        *,
        base_url: str,
        protocol: str,
        model_id: str,
        api_key: str,
        system: str,
        messages: list[dict[str, str]],
        usage_app: str,
        max_tokens: int = 4096,
        timeout: int = 120,
        reasoning_fields: dict[str, Any] | None = None,
        custom_pricing: dict[str, Any] | None = None,
        user_agent: str = "",
        require_complete: bool = False,
        on_reasoning: Callable[[str], None] | None = None,
    ) -> Iterator[str]:
        def emit_reasoning(value: Any) -> None:
            if on_reasoning and isinstance(value, str) and value:
                on_reasoning(value)

        url, endpoint, headers, payload = self._prepare_chat_request(
            base_url=base_url,
            protocol=protocol,
            model_id=model_id,
            api_key=api_key,
            system=system,
            messages=messages,
            max_tokens=max_tokens,
            reasoning_fields=reasoning_fields,
            user_agent=user_agent,
        )
        stream_payload: dict[str, Any] = {**payload, "stream": True}
        if protocol == "openai":
            stream_payload["stream_options"] = {"include_usage": True}
        day = _now()[:10]
        usage_acc: dict[str, Any] = {}
        check_cancelled()
        try:
            with _ModelIO(float(timeout), url) as io:
                active_payload = stream_payload
                retried_without_stream_opts = False
                while True:
                    with io.stream(endpoint, headers, active_payload) as resp:
                        if resp.status_code >= 400:
                            err_text = io.wait(resp.aread()).decode("utf-8", errors="replace")
                            if (
                                not retried_without_stream_opts
                                and resp.status_code == 400
                                and "stream_options" in active_payload
                                and "stream_options" in err_text.lower()
                            ):
                                active_payload = {k: v for k, v in active_payload.items() if k != "stream_options"}
                                retried_without_stream_opts = True
                                continue
                            raise ModelProviderError(resp.status_code, err_text)
                        ctype = (resp.headers.get("content-type") or "").lower()
                        if "application/json" in ctype:
                            try:
                                data = json.loads(io.wait(resp.aread()).decode("utf-8", errors="replace"))
                            except ValueError as exc:
                                raise WorkspaceError("模型流式响应不是有效的 JSON", 502) from exc
                            if isinstance(data, dict) and isinstance(data.get("usage"), dict):
                                usage_acc.update(data["usage"])
                            if require_complete:
                                _reject_truncated_reply(data, max_tokens=max_tokens)
                            full = self._extract_nonstream_reply(protocol, data)
                            if full:
                                yield full
                            return
                        truncated_reason: str | None = None
                        for raw_line in io.lines(resp):
                            line = raw_line.strip()
                            if not line or line.startswith(":"):
                                continue
                            if line.startswith("event:"):
                                continue
                            if line.startswith("data:"):
                                line = line[5:].strip()
                            if not line or line == "[DONE]":
                                continue
                            try:
                                event = json.loads(line)
                            except json.JSONDecodeError:
                                continue
                            if not isinstance(event, dict):
                                continue
                            if require_complete and not truncated_reason:
                                truncated_reason = _truncated_reason(event)
                            if event.get("error") and protocol != "anthropic":
                                raise WorkspaceError(f"模型流式返回错误：{_extract_provider_error(event) or '未知错误'}", 502)
                            if protocol == "anthropic":
                                ev_type = event.get("type")
                                if ev_type == "message_start":
                                    msg_usage = (event.get("message") or {}).get("usage")
                                    if isinstance(msg_usage, dict):
                                        usage_acc.update(msg_usage)
                                elif ev_type == "message_delta":
                                    delta_usage = event.get("usage")
                                    if isinstance(delta_usage, dict):
                                        usage_acc.update(delta_usage)
                                elif ev_type == "content_block_delta":
                                    delta = event.get("delta") or {}
                                    if delta.get("type") == "thinking_delta":
                                        emit_reasoning(delta.get("thinking"))
                                    if delta.get("type") == "text_delta" and isinstance(delta.get("text"), str):
                                        if delta["text"]:
                                            yield delta["text"]
                                elif ev_type == "error":
                                    err = event.get("error") or {}
                                    raise WorkspaceError(f"模型流式返回错误：{err.get('message') or '未知错误'}", 502)
                            else:
                                if isinstance(event.get("usage"), dict):
                                    usage_acc.update(event["usage"])
                                choices = event.get("choices")
                                if isinstance(choices, list) and choices:
                                    delta = (choices[0] or {}).get("delta") or {}
                                    emit_reasoning(delta.get("reasoning_content") or delta.get("reasoning"))
                                    piece = delta.get("content")
                                    if isinstance(piece, str) and piece:
                                        yield piece
                                    else:
                                        msg = (choices[0] or {}).get("message") or {}
                                        if isinstance(msg.get("content"), str) and msg["content"]:
                                            yield msg["content"]
                                elif isinstance((event.get("message") or {}).get("content"), str):
                                    piece = event["message"]["content"]
                                    if piece:
                                        yield piece
                        if require_complete and truncated_reason:
                            raise _truncated_reply_error(truncated_reason, max_tokens)
                        break
        finally:
            self._record_usage_safe(
                day=day,
                model_id=model_id,
                protocol=protocol,
                usage=usage_acc or None,
                usage_app=usage_app,
                custom_pricing=custom_pricing,
            )

    def _app_pool(self, pool: dict[str, Any], app: str, enabled: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """解析应用绑定的模型池并委托给 mica.llm.runtime 可插拔策略注册表调度。"""
        uids = (pool.get("apps") or {}).get(app) or []
        by_uid = {m["uid"]: m for m in enabled}
        models = [by_uid[u] for u in uids if u in by_uid]
        if len(models) <= 1:
            return models
        app_cfg = (pool.get("app_configs") or {}).get(app) or {}
        strategy = str(app_cfg.get("strategy") or "primary_backup").strip().lower()
        with self._pool_lock:
            cursor = self._pool_rr.get(app, 0)
            if strategy == "pool":
                self._pool_rr[app] = cursor + 1
            inflight_snap = dict(self._pool_inflight)
        return route_pool_candidates(
            strategy,
            PoolRouteContext(
                app=app,
                models=models,
                rr_cursor=cursor,
                inflight=inflight_snap,
                app_config=app_cfg,
            ),
        )

    def _resolve_pool_candidates(
        self,
        *,
        model_uid: str = "",
        app: str = "",
        has_local_only: bool = False,
        allow_local: bool = False,
        strict_model: bool = False,
        max_tokens_override: int = 0,
        require_pool: bool = False,
    ) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
        pool = self.get_model_pool()
        enabled = [m for m in pool["models"] if m.get("enabled")]
        specified = next((m for m in enabled if m["uid"] == model_uid), None) if model_uid else None
        if model_uid and strict_model and specified is None:
            raise WorkspaceError("指定模型已停用或删除，请重新选择阶段模型", 409)
        # 显式指定的模型优先；非严格模式下失败可继续切换到该应用绑定的模型池。
        candidates: list[dict[str, Any]] = []
        if specified is not None:
            candidates.append(specified)
        use_route = not strict_model and app in self.MODEL_APPS
        if use_route:
            bound = set((pool.get("apps") or {}).get(app, []))
            candidates.extend(m for m in enabled if m["uid"] in bound and m is not specified)
        app_cfg = (pool.get("app_configs") or {}).get(app, {})
        if require_pool and (model_uid or not candidates or app_cfg.get("strategy") != "pool"):
            raise WorkspaceError("信息处理并发需要启用的模型池，请按当前设置重新处理", 409)
        forbid_local = has_local_only and self.is_local_external_forbidden()
        enforce_private = has_local_only and (forbid_local or not allow_local)
        fallback = ([m for m in enabled if m.get("is_private_boundary")] or enabled) if enforce_private else enabled
        if not candidates and pool.get("active_model_uid"):
            chosen = next(
                (m for m in fallback if m["uid"] == pool["active_model_uid"]), None
            )
            if chosen is not None:
                candidates.append(chosen)
        if not candidates and fallback:
            candidates.append(fallback[0])
        if not candidates:
            raise WorkspaceError(
                "尚未配置可用的启用模型，请前往设置 → 模型与预算中导入并启用模型。",
                409,
            )
        if enforce_private:
            candidates = [m for m in candidates if m.get("is_private_boundary")]
            if not candidates:
                msg = (
                    "P01 绝对禁止：系统已开启「绝对禁止外发本地私有资料」，候选模型均未标记私有执行边界，无法发送。"
                    if forbid_local
                    else "P01 隐私拦截：当前文稿关联了 local_only 本地私有资料或约束，候选模型均未标记私有执行边界（可仅本次确认外发，或在全局开启绝对禁止）。"
                )
                raise WorkspaceError(msg, 403)
        policy = self.get_output_language()["value"]
        thinking = app_cfg.get("thinking", "default")
        effort = app_cfg.get("reasoning_effort", "default")
        eligible, rejected = [], []
        for model in candidates:
            model_name = model.get("label") or model["model_id"]
            if not model.get("api_key_configured", True):
                rejected.append(f"{model_name}（缺少可用 API Key）")
                continue
            model_max_out = int(model.get("max_output_tokens") or 0)
            max_tokens = max_tokens_override or int(app_cfg.get("max_output_tokens") or model_max_out or 4096)
            if model_max_out > 0:
                max_tokens = min(max_tokens, model_max_out)
            model_window = int(model.get("context_window") or 0)
            if model_window > 0:
                max_tokens = min(max_tokens, max(256, model_window // 2))
            url = _normalize_base_url(model["base_url"])
            protocol, model_id = model["protocol"], model["model_id"]
            catalog = None
            if thinking != "default" or effort in model_reasoning.LEVELS:
                check_cancelled()
                window = int(time.monotonic()) // 300
                if protocol == "ollama":
                    catalog = _reasoning_catalog(url, model_id, window)
                elif protocol == "openai" and urlsplit(url).hostname in model_reasoning.OPENROUTER_HOSTS:
                    catalog = _reasoning_catalog(url, "", window).get(model_id)
            try:
                fields = model_reasoning.request_fields(url, protocol, model_id, thinking, effort, max_tokens, catalog=catalog)
            except model_reasoning.ReasoningError as exc:
                rejected.append(f"{model_name}（{exc}）")
                continue
            eligible.append({**model, "request_max_tokens": max_tokens, "reasoning_fields": fields})
        if rejected:  # 被跳过的候选必须可见，否则用户选的主模型会被静默换成备模
            LOGGER.warning("模型候选被跳过 app=%s：%s", app, "；".join(rejected))
        if not eligible:
            raise WorkspaceError("候选模型不可用：" + "、".join(rejected), 409)
        if use_route:
            pinned = [m for m in eligible if specified and m["uid"] == specified["uid"]]
            others = [m for m in eligible if m not in pinned]
            eligible = pinned + (self._app_pool(pool, app, others) or others)
        return eligible, policy, app_cfg

    def _fit_candidate(
        self, chosen: dict[str, Any], key: str, *, system: str, messages: list[dict[str, str]],
        requested_input: int, prepare_messages: Callable[[int], tuple[list[dict[str, str]], Any]] | None = None,
    ) -> tuple[list[dict[str, str]], Any, int, int]:
        """预算层（睡梦与筛选共用）：按候选模型容量定输入预算、按需重装并复验；返回（消息、重装上下文、估算输入、生效预算）。"""
        effective_input = input_budget_for(chosen, requested_input, chosen["request_max_tokens"])
        attempt_messages, batch_ctx = messages, None
        if prepare_messages is not None:
            n_params = len(inspect.signature(prepare_messages).parameters)
            if n_params >= 2:
                attempt_messages, batch_ctx = prepare_messages(effective_input, chosen["request_max_tokens"])  # type: ignore[call-arg]
            else:
                attempt_messages, batch_ctx = prepare_messages(effective_input)
            if not attempt_messages:
                raise WorkspaceError("当前候选容量不足以装入最小批次", 422)
        self._prepare_chat_request(
            base_url=chosen["base_url"], protocol=chosen["protocol"], model_id=chosen["model_id"],
            api_key=key, system=system, messages=attempt_messages,
            max_tokens=chosen["request_max_tokens"], reasoning_fields=chosen["reasoning_fields"],
        )
        est_in = estimate_payload_tokens({"messages": [{"content": system}, *attempt_messages]})
        if est_in > effective_input:
            raise WorkspaceError(f"估算输入 {est_in} Token 超过候选模型预算 {effective_input}", 422)
        window = int(chosen.get("context_window") or 0)
        if window > 0 and est_in + chosen["request_max_tokens"] > window:
            chosen["request_max_tokens"] = max(1, window - est_in)
        return attempt_messages, batch_ctx, est_in, effective_input

    def invoke_bounded_review(
        self,
        *,
        system: str,
        messages: list[dict[str, str]],
        max_input_tokens: int = 0,
        max_output_tokens: int = 0,
        before_send: Callable[[sqlite3.Connection], None] | None = None,
        validate_reply: Callable[[str], Any] | None = None,
        attempt_usage: dict[str, Any] | None = None,
        prepare_messages: Callable[[int], tuple[list[dict[str, str]], Any]] | None = None,
        timeout_override: int = 0,
        attempt_budget: ReviewAttemptBudget | None = None,
    ) -> dict[str, Any]:
        """按睡梦应用路由尝试候选，支持故障切换按备模容量重装批及独立计量。"""
        if not 0 <= max_input_tokens <= 256000 or not 0 <= max_output_tokens <= 65536:
            raise WorkspaceError("睡梦复盘输入预算须为 0（跟随设置）或 1–256000 Token，输出上限须为 0–65536 Token", 422)
        candidates, _, app_cfg = self._resolve_pool_candidates(
            app="sleep", max_tokens_override=max_output_tokens,
        )
        requested_input = max_input_tokens or int(app_cfg.get("max_input_tokens") or 16000)
        totals = attempt_usage if attempt_usage is not None else {}
        totals.update(requests=0, estimated_input_tokens=0, input_tokens=0, output_tokens=0)
        total_timeout_s = int(timeout_override or app_cfg.get("timeout_seconds") or 0)
        deadline = (time.monotonic() + total_timeout_s) if total_timeout_s > 0 else None
        last_error: WorkspaceError | None = None
        for index, chosen in enumerate(candidates):
            key = self._resolve_key(api_key_env=chosen.get("api_key_env", ""), existing_uid=chosen["uid"])
            if chosen["protocol"] != "ollama" and not key:
                last_error = WorkspaceError(f"模型 {chosen['uid']} 缺少可用 API Key", 409)
                continue
            max_tokens = chosen["request_max_tokens"]
            try:
                attempt_messages, batch_ctx, est_in, effective_input = self._fit_candidate(
                    chosen, key, system=system, messages=messages, requested_input=requested_input,
                    prepare_messages=prepare_messages,
                )
            except WorkspaceError as exc:
                last_error = exc
                continue
            window = int(chosen.get("context_window") or 0)
            if window > 0:
                max_tokens = min(max_tokens, max(1, window - est_in))
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    last_error = WorkspaceError("睡梦复盘已达整次请求截止时间", 504)
                    break
                req_timeout = max(1, int(rem))
            else:
                req_timeout = chosen["timeout_seconds"]
            check_cancelled()

            def authorize(db: sqlite3.Connection) -> None:
                if before_send is not None:
                    before_send(db)
                if attempt_budget is not None:
                    attempt_budget.reserve(db, est_in + max_tokens)

            try:
                self.consume_budget("model", 1, model=chosen, estimated_input_tokens=est_in,
                                    before_send=authorize if attempt_budget is not None else before_send)
            except WorkspaceError as exc:
                if exc.status != 409:
                    raise
                last_error = exc
                continue
            totals["requests"] += 1
            totals["estimated_input_tokens"] += est_in
            result: dict[str, Any] = {"model_uid": chosen["uid"], "input_tokens": None, "output_tokens": None}
            attempt_exc: Exception | None = None
            t0 = time.monotonic()
            attempt_deadline = deadline if deadline is not None else t0 + req_timeout
            with self._pool_lock:
                self._pool_inflight[chosen["uid"]] = self._pool_inflight.get(chosen["uid"], 0) + 1
            try:
                result["reply"] = self._invoke_chat(
                    base_url=chosen["base_url"], protocol=chosen["protocol"],
                    model_id=chosen["model_id"], api_key=key, system=system, messages=attempt_messages,
                    max_tokens=max_tokens,
                    timeout=req_timeout,
                    reasoning_fields=chosen["reasoning_fields"], usage_result=result,
                    max_payload_bytes=max(262_144, effective_input * 8), usage_app="sleep",
                    custom_pricing=chosen.get("pricing"),
                    user_agent=str(chosen.get("user_agent") or ""),
                    deadline=attempt_deadline,
                )
                if validate_reply is not None:
                    result["validated"] = validate_reply(result["reply"])
                if time.monotonic() >= attempt_deadline:
                    raise WorkspaceError("睡梦复盘已达整次请求截止时间", 504)
            except (httpx.HTTPError, WorkspaceError) as exc:
                attempt_exc = exc
                last_error = exc if isinstance(exc, WorkspaceError) else WorkspaceError(str(exc), 502)
                expired = deadline is not None and time.monotonic() >= deadline
                if expired:
                    last_error = WorkspaceError("睡梦复盘已达整次请求截止时间", 504)
                next_model = candidates[index + 1]["uid"] if not expired and index + 1 < len(candidates) else None
                runlog.log("LLM", "sleep", "✗", model=chosen["uid"],
                           dur=f"{time.monotonic() - t0:.1f}s", error=str(last_error)[:120], fallback=next_model)
                if expired:
                    break
                continue
            finally:
                for field in ("input_tokens", "output_tokens"):
                    total, used = totals[field], result[field]
                    totals[field] = total + used if total is not None and used is not None else None
                with self._pool_lock:
                    self._pool_inflight[chosen["uid"]] = max(0, self._pool_inflight.get(chosen["uid"], 1) - 1)
                if attempt_budget is not None:
                    reserved_total = est_in + max_tokens
                    has_usage = result["input_tokens"] is not None or result["output_tokens"] is not None
                    if has_usage:
                        used_in = result["input_tokens"] if result["input_tokens"] is not None else est_in
                        used_out = result["output_tokens"] if result["output_tokens"] is not None else max_tokens
                        attempt_budget.settle(used_in + used_out - reserved_total)
                    elif isinstance(attempt_exc, ModelProviderError) and attempt_exc.provider_status == 429:
                        # 供应商明确限流拒单且无生成用量：释放生成预留，不扣虚拟 Token（物理尝试数仍保留）
                        attempt_budget.settle(-reserved_total)
                        if attempt_budget.on_provider_reject is not None:
                            attempt_budget.on_provider_reject()
                    else:
                        # 超时/断连等无用量读数失败：保守保留预留，并显式记入未知用量账目，不假定零费用
                        if attempt_budget.on_unknown_usage is not None:
                            attempt_budget.on_unknown_usage(reserved_total)
            runlog.log("LLM", "sleep", "✓", model=chosen["uid"],
                       dur=f"{time.monotonic() - t0:.1f}s", reply_chars=len(result["reply"]))
            out = {**result, **totals}
            if prepare_messages is not None:
                out["batch_context"] = batch_ctx
            return out
        raise last_error or WorkspaceError("无可用睡梦模型", 409)

    def invoke_pool_model(
        self,
        *,
        model_uid: str = "",
        app: str = "",
        usage_app: str = "",
        system: str,
        messages: list[dict[str, str]],
        has_local_only: bool = False,
        allow_local: bool = False,
        strict_model: bool = False,
        validate_reply: Callable[[str], Any] | None = None,
        require_pool: bool = False,
        require_complete: bool = False,
        max_input_tokens: int = 0,
        before_send: Callable[[sqlite3.Connection], None] | None = None,
    ) -> dict[str, Any]:
        candidates, policy, app_cfg = self._resolve_pool_candidates(
            model_uid=model_uid,
            app=app,
            has_local_only=has_local_only,
            allow_local=allow_local,
            strict_model=strict_model,
            require_pool=require_pool,
        )
        system = system + "\n\n" + language_instruction(policy["language"])
        retries = max(0, min(int(app_cfg.get("retries", 0) or 0), 3))
        last_error = "无可用模型"
        blocked: set[str] = set()
        for attempt in range(1 + retries):
            for index, chosen in enumerate(candidates):
                if chosen["uid"] in blocked:
                    continue
                key = self._resolve_key(
                    api_key_env=chosen.get("api_key_env", ""), existing_uid=chosen["uid"]
                )
                if chosen["protocol"] != "ollama" and not key:
                    last_error = f"模型 {chosen['uid']} 缺少可用 API Key"
                    if index == len(candidates) - 1 and attempt == retries:
                        raise WorkspaceError(last_error, 409)
                    continue
                check_cancelled()
                est_chars = len(system) + sum(len(m.get("content", "")) for m in messages)
                est_in = estimate_payload_tokens({"system": system, "messages": messages})
                if max_input_tokens:
                    # 调用方给了输入预算才复验：超过候选模型容量的请求不发，交给下一候选或调用方拆条重试
                    try:
                        _, _, est_in, _ = self._fit_candidate(
                            chosen, key, system=system, messages=messages, requested_input=max_input_tokens,
                        )
                    except WorkspaceError as exc:
                        last_error = str(exc)
                        continue
                try:
                    self.consume_budget("model", 1, model=chosen, estimated_input_tokens=est_in, before_send=before_send)
                except WorkspaceError as exc:
                    if getattr(exc, "status", 0) == 409 and index < len(candidates) - 1:
                        last_error = str(exc)
                        continue
                    raise
                t0 = time.monotonic()
                max_tokens = chosen["request_max_tokens"]
                window = int(chosen.get("context_window") or 0)
                if window > 0:
                    max_tokens = min(max_tokens, max(1, window - est_in))
                timeout = int(app_cfg.get("timeout_seconds") or 0) or chosen["timeout_seconds"]
                runlog.log("LLM", app or "default", "→", model=chosen["uid"],
                           chars=est_chars, max_out=max_tokens, timeout=f"{timeout}s",
                           reasoning_effort=chosen["reasoning_fields"].get("reasoning_effort"),
                           attempt=f"{attempt + 1}/{retries + 1}")
                with self._pool_lock:
                    self._pool_inflight[chosen["uid"]] = self._pool_inflight.get(chosen["uid"], 0) + 1
                try:
                    reply = self._invoke_chat(
                        base_url=chosen["base_url"],
                        protocol=chosen["protocol"],
                        model_id=chosen["model_id"],
                        api_key=key,
                        system=system,
                        messages=messages,
                        usage_app=usage_app or app or "other",
                        max_tokens=max_tokens,
                        timeout=timeout,
                        reasoning_fields=chosen["reasoning_fields"],
                        custom_pricing=chosen.get("pricing"),
                        user_agent=str(chosen.get("user_agent") or ""),
                        **({"require_complete": True} if require_complete else {}),
                    )
                    validated = validate_reply(reply) if validate_reply is not None else None
                except (httpx.HTTPError, WorkspaceError) as exc:
                    if getattr(exc, "status", 0) in (403, 409, 429):
                        runlog.log("LLM", app or "default", "✗", model=chosen["uid"],
                                   dur=f"{time.monotonic() - t0:.1f}s", error=f"HTTP {exc.status} 不重试"[:120])
                        raise
                    last_error = str(exc)
                    output_limit = getattr(exc, "code", "") == "model_output_limit"
                    if output_limit or (isinstance(exc, ModelProviderError) and not exc.retryable):
                        blocked.add(chosen["uid"])
                    next_model = self._next_pool_model(candidates, index, attempt < retries, blocked)
                    runlog.log("LLM", app or "default", "✗", model=chosen["uid"],
                               dur=f"{time.monotonic() - t0:.1f}s",
                               error=last_error[:120], fallback=next_model)
                    if next_model is None:
                        attempted = "、".join(m["uid"] for m in candidates)
                        raise WorkspaceError(
                            f"已尝试模型 {attempted} 均失败；最后错误：{last_error}", 502,
                            code="model_output_limit" if output_limit else "",
                        ) from exc
                    continue
                finally:
                    with self._pool_lock:
                        self._pool_inflight[chosen["uid"]] = max(0, self._pool_inflight.get(chosen["uid"], 1) - 1)
                runlog.log("LLM", app or "default", "✓", model=chosen["uid"],
                           dur=f"{time.monotonic() - t0:.1f}s", reply_chars=len(reply))
                return {
                    "reply": reply,
                    "model_uid": chosen["uid"],
                    "duration_ms": int((time.monotonic() - t0) * 1000),
                    "output_language": policy["language"],
                    **({"validated": validated} if validate_reply is not None else {}),
                }
        raise WorkspaceError(last_error, 502)

    @staticmethod
    def _next_pool_model(candidates: list[dict[str, Any]], index: int, retry: bool, blocked: set[str]) -> str | None:
        remaining = candidates[index + 1:]
        if retry:
            remaining += candidates[:index + 1]
        return next((model["uid"] for model in remaining if model["uid"] not in blocked), None)

    def stream_pool_model(
        self,
        *,
        model_uid: str = "",
        app: str = "",
        usage_app: str = "",
        system: str,
        messages: list[dict[str, str]],
        has_local_only: bool = False,
        allow_local: bool = False,
        strict_model: bool = False,
        require_complete: bool = False,
        on_reasoning: Callable[[str], None] | None = None,
    ) -> Iterator[dict[str, Any]]:
        candidates, policy, app_cfg = self._resolve_pool_candidates(
            model_uid=model_uid,
            app=app,
            has_local_only=has_local_only,
            allow_local=allow_local,
            strict_model=strict_model,
        )
        system = system + "\n\n" + language_instruction(policy["language"])
        retries = max(0, min(int(app_cfg.get("retries", 0) or 0), 3))
        last_error = "无可用模型"
        blocked: set[str] = set()
        for attempt in range(1 + retries):
            for index, chosen in enumerate(candidates):
                if chosen["uid"] in blocked:
                    continue
                key = self._resolve_key(
                    api_key_env=chosen.get("api_key_env", ""), existing_uid=chosen["uid"]
                )
                if chosen["protocol"] != "ollama" and not key:
                    last_error = f"模型 {chosen['uid']} 缺少可用 API Key"
                    if index == len(candidates) - 1 and attempt == retries:
                        raise WorkspaceError(last_error, 409)
                    continue
                check_cancelled()
                est_chars = len(system) + sum(len(m.get("content", "")) for m in messages)
                est_in = estimate_payload_tokens({"system": system, "messages": messages})
                try:
                    self.consume_budget(
                        "model", 1, model=chosen,
                        estimated_input_tokens=est_in,
                    )
                except WorkspaceError as exc:
                    if getattr(exc, "status", 0) == 409 and index < len(candidates) - 1:
                        last_error = str(exc)
                        continue
                    raise
                t0 = time.monotonic()
                max_tokens = chosen["request_max_tokens"]
                window = int(chosen.get("context_window") or 0)
                if window > 0:
                    max_tokens = min(max_tokens, max(1, window - est_in))
                timeout = int(app_cfg.get("timeout_seconds") or 0) or chosen["timeout_seconds"]
                runlog.log("LLM", f"{app or 'default'}~stream", "→", model=chosen["uid"],
                           chars=est_chars, max_out=max_tokens, timeout=f"{timeout}s",
                           attempt=f"{attempt + 1}/{retries + 1}")
                emitted_any = False
                parts: list[str] = []
                with self._pool_lock:
                    self._pool_inflight[chosen["uid"]] = self._pool_inflight.get(chosen["uid"], 0) + 1
                try:
                    for chunk in self._invoke_chat_stream(
                        base_url=chosen["base_url"],
                        protocol=chosen["protocol"],
                        model_id=chosen["model_id"],
                        api_key=key,
                        system=system,
                        messages=messages,
                        usage_app=usage_app or app or "other",
                        max_tokens=max_tokens,
                        timeout=timeout,
                        reasoning_fields=chosen["reasoning_fields"],
                        custom_pricing=chosen.get("pricing"),
                        user_agent=str(chosen.get("user_agent") or ""),
                        **({"require_complete": True} if require_complete else {}),
                        **({"on_reasoning": on_reasoning} if on_reasoning else {}),
                    ):
                        parts.append(chunk)
                        if not emitted_any:
                            if not chunk.strip():
                                continue
                            emitted_any = True
                            yield {
                                "type": "start",
                                "model_uid": chosen["uid"],
                                "output_language": policy["language"],
                            }
                            chunk = "".join(parts)
                        yield {"type": "delta", "text": chunk}
                    if not emitted_any:
                        raise WorkspaceError("模型返回正文为空", 502)
                except (httpx.HTTPError, WorkspaceError) as exc:
                    if emitted_any or getattr(exc, "status", 0) in (403, 409, 429):
                        reason = "已流式输出，不可切换" if emitted_any else f"HTTP {getattr(exc, 'status', 0)} 不重试"
                        detail = (str(exc) or type(exc).__name__).strip()
                        runlog.log("LLM", f"{app or 'default'}~stream", "✗", model=chosen["uid"],
                                   dur=f"{time.monotonic() - t0:.1f}s",
                                   error=f"{detail}（{reason}）"[:180])
                        raise
                    last_error = str(exc)
                    if getattr(exc, "code", "") == "model_output_limit" or (isinstance(exc, ModelProviderError) and not exc.retryable):
                        blocked.add(chosen["uid"])
                    next_model = self._next_pool_model(candidates, index, attempt < retries, blocked)
                    runlog.log("LLM", f"{app or 'default'}~stream", "✗", model=chosen["uid"],
                               dur=f"{time.monotonic() - t0:.1f}s",
                               error=last_error[:120], fallback=next_model)
                    if next_model is None:
                        attempted = "、".join(m["uid"] for m in candidates)
                        raise WorkspaceError(
                            f"已尝试模型 {attempted} 均失败；最后错误：{last_error}", 502,
                            code=getattr(exc, "code", ""),
                        ) from exc
                    continue
                finally:
                    with self._pool_lock:
                        self._pool_inflight[chosen["uid"]] = max(0, self._pool_inflight.get(chosen["uid"], 1) - 1)
                runlog.log("LLM", f"{app or 'default'}~stream", "✓", model=chosen["uid"],
                           dur=f"{time.monotonic() - t0:.1f}s", reply_chars=len("".join(parts)))
                yield {
                    "type": "done",
                    "reply": "".join(parts).strip(),
                    "model_uid": chosen["uid"],
                    "duration_ms": int((time.monotonic() - t0) * 1000),
                    "output_language": policy["language"],
                }
                return
        raise WorkspaceError(last_error, 502)

    def update_model(self, body: dict[str, Any]) -> dict[str, Any]:
        provider = str(body.get("provider", "openai_compatible")).strip()
        if provider not in (
            "openai_compatible",
            "openai",
            "anthropic",
            "local_ollama",
            "ollama",
            "disabled",
        ):
            raise WorkspaceError("不支持的模型协议", 422)
        endpoint = str(body.get("endpoint", "")).strip()
        if endpoint:
            parts = urlsplit(endpoint)
            if parts.scheme not in ("http", "https") or not parts.netloc:
                raise WorkspaceError("模型 Endpoint 格式无效", 422)
            if parts.scheme == "http" and parts.hostname not in (
                "127.0.0.1",
                "localhost",
                "::1",
            ):
                raise WorkspaceError("非本机模型地址必须使用 HTTPS", 422)
        is_private = bool(body.get("is_private_boundary", False))
        if endpoint and urlsplit(endpoint).hostname in ("127.0.0.1", "localhost", "::1"):
            is_private = bool(body.get("is_private_boundary", True))
        payload = {
            "enabled": bool(body.get("enabled", False)) and provider != "disabled",
            "provider": provider,
            "endpoint": endpoint,
            "model": str(body.get("model", "")).strip()[:200],
            "is_private_boundary": is_private,
        }
        if isinstance(body.get("api_key"), str) and body["api_key"].strip():
            self._write_secret("model_api_key", body["api_key"].strip())
        elif body.get("clear_api_key") is True:
            self._write_secret("model_api_key", "")
        with self.workspace.connection(write=True) as db:
            payload["daily_cost_cap_cny"] = budgets.read_cost_limit(db)
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings VALUES ('model',?,?,?)",
                (_json(payload), _id(), _now()),
            )
        return self.get_setting("model")
