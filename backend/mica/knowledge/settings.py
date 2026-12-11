"""模型池、多厂商预设、环境变量与 API Key 动态发现、测试与自治配置。

密钥仅保存在工作区独占的 .secrets.json（0o600）或只读环境变量；API 永不回显明文密钥。
"""

from __future__ import annotations

import asyncio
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
from . import runlog
from .domain_policy import domain_key, policy_difference, policy_for
from .cancellation import check_cancelled
from ..platform_compat import file_lock
from .output_language import DEFAULT as DEFAULT_OUTPUT_LANGUAGE, OPTIONS as OUTPUT_LANGUAGES, instruction as language_instruction, read_value as read_language_value, template_words

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReviewAttemptBudget:
    reserve: Callable[[sqlite3.Connection, int], None]
    settle: Callable[[int], None]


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
    "daily_requests_cap": budgets.DAILY_DEFAULTS["model"],
}
DEFAULT_SEARCH = {
    "version": 2,
    "enabled": False,
    "provider": "tavily",
    "endpoint": "https://api.tavily.com/search",
    "public_terms_only": True,
    "daily_search_cap": budgets.DAILY_DEFAULTS["search"],
    "active_fingerprint": "",
}

try:
    _TAVILY_TZ = ZoneInfo("Asia/Shanghai")
except ZoneInfoNotFoundError:
    _TAVILY_TZ = timezone.utc


def _shanghai_month_bounds() -> tuple[str, str]:
    now = datetime.now(_TAVILY_TZ)
    month = now.strftime("%Y-%m")
    if now.month == 12:
        nxt = now.replace(year=now.year + 1, month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        nxt = now.replace(month=now.month + 1, day=1, hour=0, minute=0, second=0, microsecond=0)
    return month, nxt.isoformat(timespec="seconds")


def _key_fingerprint(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _split_key_list(raw: str) -> list[str]:
    out: list[str] = []
    for tok in re.split(r"[\s,;]+", raw or ""):
        k = tok.strip().strip("\"'")
        if k and k not in out:
            out.append(k)
    return out


def _tavily_failover_reason(status_code: int, body_text: str) -> tuple[bool, bool, str]:
    """返回 (是否顺延切换下一组, 是否关入本月小黑屋, 人类可读原因)。"""
    if status_code == 432:
        return True, True, "HTTP 432 本月额度已耗尽"
    if status_code == 429:
        return True, True, "HTTP 429 配额/限流耗尽"
    if status_code in (401, 403):
        return True, True, f"HTTP {status_code} 密钥无效或无权限"
    low = (body_text or "").lower()
    if status_code >= 400 and any(
        tok in low
        for tok in ("quota", "usage limit", "plan limit", "credit", "exhausted", "exceeded", "rate limit")
    ):
        return True, True, f"HTTP {status_code} 额度耗尽"
    if status_code >= 500:
        return True, False, f"HTTP {status_code} 服务端临时异常"
    return False, False, f"Tavily HTTP {status_code}: {(body_text or '')[:180]}"
DEFAULT_AUTONOMY = {
    "mode": "auto_default",
    "forbid_local_external": False,
}
# 创作台专属渠道配置：演讲 PPT 经 NotebookLM（notebooklm-py CLI）按需生成，不改写正文。
DEFAULT_STUDIO_CHANNELS = {
    "ppt": {
        "enabled": False,
        "format": "pptx",  # pptx | pdf
        "style": "detailed",  # detailed | presenter
        "prompt": "",  # 自定义生成提示词；留空用 NotebookLM 默认
        "auto_delete_notebook": True,
        "cli_path": "",  # 可选：自定义 notebooklm 可执行文件路径，留空自动探测
    },
}
DEFAULT_WECHAT_MP = {
    "enabled": False,
    "app_id": "",
    "author": "",
    "default_thumb_media_id": "",
    "need_open_comment": 1,
    "only_fans_can_comment": 0,
}
DEFAULT_POOL = {
    "models": [],
    "active_model_uid": "",
}
DEFAULT_DOMAIN_POLICY: dict[str, Any] = {
    "positive_gate_mode": "broad_sources",  # "broad_sources" | "all" | "off"
    "broad_source_patterns": [],
    "min_relevance": 3.0,
    "min_depth": 2,
    "dedup_threshold": 0.78,
    "drop_routine_signals": True,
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

DEFAULT_DOMAIN_PROMPTS = {
    "high_keywords": [],
    "exclude_keywords": [],
    "generated_for_domains": [],
    "prompts": {
        "source_discovery": (
            "根据人物画像所属行业与学科范式匹配高信噪比一手来源（如医学领域用 PubMed/NEJM/ClinicalTrials RSS + Tavily 定向搜索，"
            "工程领域用官方发布/论文检索 RSS + Tavily 定向搜索，金融/法务用监管公告/官方研究 + Tavily 定向搜索）。"
            "每个关注领域优先配置稳定可解析的 RSS/API 与至少 1 条 Tavily 联网检索源，避免推荐无列表的纯首页链接。"
        ),
        "digest_filter": (
            "按当前领域核心决策口径提炼严谨要点，优先抽取可核对的量化指标、条件边界、实验/临床样本或版本发布变化，"
            "主动过滤八卦、股票行情、营销软文与非相关行业噪音。"
        ),
        "deep_intel": (
            "围绕目标专题核心问题与待补证缺口筛选真正构成知识增量的一手证据（规范/指南/同行评审论文/官方发布/可核验实测或临床样本/反例纠偏），"
            "严禁凑数，无实质增量返回空列表。"
        ),
        "studio_coauthor": (
            "你是 Mica 创作台的深度共创编辑助手，兼顾逻辑严谨性、结构节奏与可读性。"
            "严格依据已知证据与设定受众展开分析，不编造未经核实的指标、引用或文献编号；明确区分事实结论与条件推演。"
        ),
        "audit_rubric": (
            "核查核心判断是否具备可核验的一手/二级来源支撑，论证因果是否成立，边界条件、适用范围与限制假设是否明确披露，"
            "确认无残留占位符或与已知资料矛盾的断言。"
        ),
        "visual_director": (
            "从读者认知卡点出发，诊断最需要图表降维解释的 2 至 4 个节点（如机制通路、诊疗/工作决策流、系统架构、时序交互或状态演进），"
            "输出规范 Mermaid 代码，不编造数据、不插入占位符。"
        ),
    },
    "policy": DEFAULT_DOMAIN_POLICY,
}


def _clamp_num(raw: Any, low: float, high: float, default: float, *, as_int: bool = False) -> Any:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        val = max(low, min(high, float(raw)))
        return int(round(val)) if as_int else round(val, 2)
    return int(default) if as_int else default


def _normalize_domain_policy(raw: Any) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    gate_mode = str(src.get("positive_gate_mode") or DEFAULT_DOMAIN_POLICY["positive_gate_mode"]).strip()
    if gate_mode not in ("broad_sources", "all", "off"):
        gate_mode = "broad_sources"
    acad = str(src.get("academic_engine") or DEFAULT_DOMAIN_POLICY["academic_engine"]).strip().lower()
    if acad not in ("auto", "pubmed", "arxiv", "both", "none"):
        acad = "auto"

    raw_pats = src.get("broad_source_patterns")
    if isinstance(raw_pats, str):
        pats = [s.strip().lower()[:100] for s in re.split(r"[,，、\n]+", raw_pats) if s.strip()]
    elif isinstance(raw_pats, list):
        pats = [str(s).strip().lower()[:100] for s in raw_pats if str(s).strip()]
    else:
        pats = []
    dedup_pats = list(dict.fromkeys(pats))[:30]

    default_docs = {d["id"]: dict(d) for d in DEFAULT_DOMAIN_POLICY["doc_types"]}
    raw_docs = src.get("doc_types")
    merged_docs: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    if isinstance(raw_docs, list):
        for item in raw_docs:
            if not isinstance(item, dict):
                continue
            did = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(item.get("id") or "").strip()).strip("_")[:40]
            if not did or did in seen_ids:
                continue
            fallback = default_docs.get(did, {"label": did, "rubric": ""})
            label = str(item.get("label") or fallback["label"]).strip()[:60] or fallback["label"]
            rubric = str(item.get("rubric") or fallback["rubric"]).strip()[:400]
            merged_docs.append({"id": did, "label": label, "rubric": rubric})
            seen_ids.add(did)
            if len(merged_docs) >= 12:
                break
    for did, dflt in default_docs.items():
        if did not in seen_ids and not raw_docs:
            merged_docs.append(dict(dflt))
    if not merged_docs:
        merged_docs = [dict(d) for d in DEFAULT_DOMAIN_POLICY["doc_types"]]

    return {
        "positive_gate_mode": gate_mode,
        "broad_source_patterns": dedup_pats,
        "min_relevance": _clamp_num(src.get("min_relevance"), 0.0, 5.0, 3.0),
        "min_depth": _clamp_num(src.get("min_depth"), 1, 4, 2, as_int=True),
        "dedup_threshold": DEFAULT_DOMAIN_POLICY["dedup_threshold"],  # 内部常量，不对外配置
        "drop_routine_signals": (
            src["drop_routine_signals"]
            if isinstance(src.get("drop_routine_signals"), bool)
            else True
        ),
        "academic_engine": acad,
        "audit_pass_score": _clamp_num(src.get("audit_pass_score"), 5.0, 9.8, 8.0),
        "audit_weights": dict(DEFAULT_DOMAIN_POLICY["audit_weights"]),  # 内部常量，不对外配置
        "doc_types": merged_docs,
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



def _build_http_client(timeout: float, *, target_url: str = "", allow_proxy: bool = True,
                       client_type: Any = httpx.Client) -> Any:
    """统一构造安全客户端：禁止跟随重定向，仅在允许代理且非环回地址时透传 HTTP(S) 代理。"""
    host = (urlsplit(target_url).hostname or "").lower() if target_url else ""
    proxy: str | None = None
    if allow_proxy and host not in ("127.0.0.1", "localhost", "::1"):
        for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
            raw = (os.environ.get(key) or "").strip()
            if raw.startswith(("http://", "https://")):
                proxy = raw
                break
    return client_type(
        proxy=proxy,
        trust_env=False,
        timeout=float(timeout),
        follow_redirects=False,
    )


def _post_before_deadline(url: str, endpoint: str, headers: dict[str, str],
                          payload: dict[str, Any], deadline: float) -> httpx.Response:
    async def post() -> httpx.Response:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        async with asyncio.timeout(remaining):
            async with _build_http_client(remaining, target_url=url, client_type=httpx.AsyncClient) as client:
                return await client.post(endpoint, headers=headers, json=payload)

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(post())
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise WorkspaceError("睡梦复盘已达整次请求截止时间", 504) from exc
    finally:
        loop.close()


def _reject_truncated_reply(data: Any) -> None:
    if not isinstance(data, dict):
        return
    choice = (data.get("choices") or [{}])[0]
    delta = data.get("delta")
    reasons = (choice.get("finish_reason") if isinstance(choice, dict) else None, data.get("stop_reason"),
               delta.get("stop_reason") if isinstance(delta, dict) else None, data.get("done_reason"), data.get("status"))
    if any(reason in ("length", "max_tokens", "incomplete", "content_filter") for reason in reasons):
        raise WorkspaceError("模型提前结束伴读报告，结果未保存", 502)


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


def estimate_text_tokens(text: str) -> int:
    """保守估算中英混排文本 Token，避免 ASCII 转义字节误杀中文。"""
    if not text:
        return 0
    non_ascii = sum(1 for ch in text if ord(ch) > 127)
    return max(1, int(non_ascii * 1.25 + (len(text) - non_ascii) * 0.3) + 1)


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
        total += estimate_text_tokens(_json(payload))
    return total


def input_budget_for(chosen: dict[str, Any], requested_input: int, request_max_tokens: int) -> int:
    """候选模型声明了上下文窗口时按「窗口−输出余量」收紧预算，保证输入+输出不超过窗口。"""
    window = int(chosen.get("context_window") or 0)
    if window <= 0:
        return requested_input
    out_reserve = min(int(request_max_tokens or 0), window // 2)
    return max(256, min(requested_input, window - out_reserve))


def pack_units(
    units: list[Any], *, fixed_tokens: int, input_budget: int, output_budget: int,
    est_out: int, measure: Callable[[Any, list[Any]], int], max_units: int = 0,
) -> list[list[Any]]:
    """双预算装箱：输入按逐条实测累加、输出按 est_out 从 64 起算；单条装不下也独立成片。"""
    shards: list[list[Any]] = []
    batch: list[Any] = []
    used_in, used_out = fixed_tokens, 64
    for unit in units:
        cost = measure(unit, batch)
        if batch and (used_in + cost > input_budget or used_out + est_out > output_budget
                      or (max_units and len(batch) >= max_units)):
            shards.append(batch)
            batch, used_in, used_out = [], fixed_tokens, 64
            cost = measure(unit, batch)  # 换新批后按空批重测：批内开销（如逐域口径）消失
        batch.append(unit)
        used_in += cost
        used_out += est_out
    if batch:
        shards.append(batch)
    return shards


class SettingsStore:
    # 应用模型路由：每个应用可绑定一组有序模型池与独立推理/装箱参数；未配置的应用沿用全局默认模型。
    MODEL_APPS = {
        "collection": "信息采集（AI 寻源推荐与知识源拓展）",
        "screening": "信息处理（AI筛选与提炼、摘要提纯与信号聚簇）",
        "reading": "精读伴读（技术伴读、追问、资料简报与问答）",
        "writing": "工坊写作（多文档融合创作、专题深挖与画像提炼）",
        "sleep": "睡梦复盘（夜间品味反思与方向校准）",
    }

    APP_STRATEGIES = ("primary_backup", "pool")

    DEFAULT_APP_CONFIGS: dict[str, dict[str, Any]] = {
        "collection": {
            "strategy": "primary_backup",
            "thinking": "default",
            "reasoning_effort": "default",
            "retries": 1,
            "max_output_tokens": 4096,
            "timeout_seconds": 120,
            "max_input_tokens": 32000,
            "max_item_chars": 8000,
            "workers": 1,
        },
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
            "timeout_seconds": 180,
            "max_input_tokens": 64000,
            "max_item_chars": 40000,
            "workers": 1,
        },
        "writing": {
            "strategy": "primary_backup",
            "thinking": "default",
            "reasoning_effort": "default",
            "retries": 1,
            "max_output_tokens": 16000,
            "timeout_seconds": 180,
            "max_input_tokens": 64000,
            "max_item_chars": 24000,
            "workers": 1,
        },
        "sleep": {
            "strategy": "primary_backup",
            "thinking": "default",
            "reasoning_effort": "low",
            "retries": 0,
            "max_output_tokens": 2048,
            "timeout_seconds": 120,
            "max_input_tokens": 16000,
            "max_item_chars": 4000,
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
            if strategy not in cls.APP_STRATEGIES:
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
                    600,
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
            db.execute(
                """CREATE TABLE IF NOT EXISTS workspace_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    revision_id TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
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
            db.execute(
                """UPDATE workspace_settings SET value=json_remove(value,'$.briefing_min_head_count'),
                   revision_id=?,updated_at=? WHERE key='worker_settings'
                   AND json_type(value,'$.briefing_min_head_count') IS NOT NULL""",
                (_id(), _now()),
            )

    def _apply_defaults_upgrade(self, db: Any) -> None:
        """默认值升级迁移（v2→v3）：仅把等于旧版默认的值改为新默认，用户自定义保留；幂等。"""
        ver_row = db.execute("SELECT value FROM workspace_settings WHERE key='defaults_version'").fetchone()
        cur_ver = json.loads(ver_row[0]) if ver_row else 0
        if isinstance(cur_ver, int) and cur_ver >= 4:
            return
        ts = _now()

        def _update(key: str, value: Any) -> None:
            db.execute("UPDATE workspace_settings SET value=?,updated_at=? WHERE key=?", (_json(value), ts, key))

        if not isinstance(cur_ver, int) or cur_ver < 2:
            # 预算：0.1.1 旧默认 50/20 → 100/100（抓取旧新一致 200，不动）
            for key, field, old, new in (
                ("model", "daily_requests_cap", 50, 100),
                ("search", "daily_search_cap", 20, 100),
            ):
                row = db.execute("SELECT value FROM workspace_settings WHERE key=?", (key,)).fetchone()
                if row:
                    value = json.loads(row[0])
                    if isinstance(value, dict) and value.get(field) == old:
                        value[field] = new
                        _update(key, value)
            # 调度：0.1.1 旧默认 采集空/筛选03:00 → 01:30/03:30（睡梦 00:30 一致）
            row = db.execute("SELECT value FROM workspace_settings WHERE key='discovery'").fetchone()
            if row:
                value = json.loads(row[0])
                changed = False
                stage = value.get("collection")
                if isinstance(stage, dict) and not str(stage.get("time") or "").strip():
                    stage["time"] = "01:30"
                    changed = True
                stage = value.get("screening")
                if isinstance(stage, dict) and stage.get("time") == "03:00":
                    stage["time"] = "03:30"
                    changed = True
                if changed:
                    _update("discovery", value)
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

        # v3→v4：升级睡梦自动补搜及 16,000 Token 建议预算（用户自定义非旧默认保留）
        row = db.execute("SELECT value FROM workspace_settings WHERE key='discovery'").fetchone()
        if row:
            value = json.loads(row[0])
            sleep = value.get("sleep")
            if isinstance(sleep, dict):
                changed = False
                if sleep.get("auto_search") is False and (not isinstance(cur_ver, int) or cur_ver < 3):
                    sleep["auto_search"] = True
                    changed = True
                if "max_calls_per_night" not in sleep:
                    sleep["max_calls_per_night"] = 4
                    changed = True
                if changed:
                    _update("discovery", value)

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
            (_json(4), _id(), ts),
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
        candidates = {p["default_env"] for p in PROVIDER_PRESETS if p["default_env"]}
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
            if existing is not None:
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
            },
            "app_workers": {"screening": app_configs["screening"]["workers"]},
            "revision_id": record["revision_id"],
            "presets": PROVIDER_PRESETS,
            "available_envs": self.available_env_keys(),
            "env_base_url": os.environ.get("OPENAI_COMPAT_BASE_URL", "").strip(),
        }

    def save_model_pool(self, body: dict[str, Any]) -> dict[str, Any]:
        raw_models = body.get("models")
        if not isinstance(raw_models, list) or len(raw_models) > 100:
            raise WorkspaceError("模型池列表格式无效", 422)
        active_uid = str(body.get("active_model_uid") or "").strip()
        candidates: list[tuple[dict[str, Any], str]] = []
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
                "timeout_seconds": max(5, min(int(item.get("timeout_seconds") or 300), 600)),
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
            candidates.append((entry_dict, new_key))

        with self.workspace.connection(write=True) as db:
            old = db.execute("SELECT value, revision_id FROM workspace_settings WHERE key='model_pool'").fetchone()
            expected = body.get("revision_id")
            if expected is not None and (old is None or old["revision_id"] != expected):
                raise WorkspaceError("模型池已变化，请刷新后重新编辑", 409)
            previous_pool = json.loads(old["value"]) if old else {}
            existing_ids = {m["uid"] for m in previous_pool.get("models", [])}
            secrets = self._read_secrets()
            changes: dict[str, str] = {}
            cleaned: list[dict[str, Any]] = []

            def account(model: dict[str, Any], key: str) -> tuple[str, ...]:
                env = model["api_key_env"]
                secret = ("env", env) if env else ("key", key or secrets.get(f"pool_model_{model['uid']}", ""))
                return (model["provider"], model["protocol"], model["base_url"], model["model_id"], *secret)

            # 保留已有 ID 的外部引用，只合并新导入的同账户条目。
            accounts: dict[tuple[str, ...], dict[str, Any]] = {}
            for model, key in candidates:
                if model["uid"] in existing_ids:
                    accounts.setdefault(account(model, key), model)
            for model, key in candidates:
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
                    "daily_requests_cap": budgets.read_limit(db, "model"),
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
            raw_key=api_key, api_key_env=api_key_env, existing_uid=existing_uid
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
        uid = str(body.get("uid") or "").strip()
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
            if deadline is None:
                with _build_http_client(float(timeout), target_url=url) as client:
                    resp = client.post(endpoint, headers=headers, json=payload)
            else:
                resp = _post_before_deadline(url, endpoint, headers, payload, deadline)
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
    ) -> Iterator[str]:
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
            with _build_http_client(float(timeout), target_url=url) as client:
                active_payload = stream_payload
                retried_without_stream_opts = False
                while True:
                    with client.stream("POST", endpoint, headers=headers, json=active_payload) as resp:
                        if resp.status_code >= 400:
                            err_text = resp.read().decode("utf-8", errors="replace")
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
                                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                            except ValueError as exc:
                                raise WorkspaceError("模型流式响应不是有效的 JSON", 502) from exc
                            if isinstance(data, dict) and isinstance(data.get("usage"), dict):
                                usage_acc.update(data["usage"])
                            if require_complete:
                                _reject_truncated_reply(data)
                            full = self._extract_nonstream_reply(protocol, data)
                            if full:
                                yield full
                            return
                        for raw_line in resp.iter_lines():
                            # 逐块检查停止：一旦取消就关掉上游连接，模型不再继续生成。
                            check_cancelled()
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
                            if require_complete:
                                _reject_truncated_reply(event)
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
        """解析应用绑定的模型池；主备策略保持用户排序，模型池策略轮询起点递进并按在途请求数均衡。"""
        uids = (pool.get("apps") or {}).get(app) or []
        by_uid = {m["uid"]: m for m in enabled}
        models = [by_uid[u] for u in uids if u in by_uid]
        if len(models) <= 1:
            return models
        if (pool.get("app_configs") or {}).get(app, {}).get("strategy") != "pool":
            return models
        with self._pool_lock:
            offset = self._pool_rr.get(app, 0) % len(models)
            self._pool_rr[app] = self._pool_rr.get(app, 0) + 1
            rotated = models[offset:] + models[:offset]
            return sorted(rotated, key=lambda m: self._pool_inflight.get(m["uid"], 0))

    def _resolve_pool_candidates(
        self,
        *,
        model_uid: str = "",
        app: str = "",
        has_local_only: bool = False,
        allow_local: bool = False,
        strict_model: bool = False,
        max_tokens_override: int = 0,
        max_tokens_cap: int = 0,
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
            if max_tokens_cap > 0:
                max_tokens = min(max_tokens, max_tokens_cap)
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
            chosen = {**chosen, "request_max_tokens": max(1, window - est_in)}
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
                    used_in = result["input_tokens"] if result["input_tokens"] is not None else est_in
                    used_out = result["output_tokens"] if result["output_tokens"] is not None else max_tokens
                    attempt_budget.settle(used_in + used_out - est_in - max_tokens)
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
        max_input_tokens: int = 0,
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
                    self.consume_budget("model", 1, model=chosen, estimated_input_tokens=est_in)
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
                    )
                    validated = validate_reply(reply) if validate_reply is not None else None
                except (httpx.HTTPError, WorkspaceError) as exc:
                    if getattr(exc, "status", 0) in (403, 409, 429):
                        runlog.log("LLM", app or "default", "✗", model=chosen["uid"],
                                   dur=f"{time.monotonic() - t0:.1f}s", error=f"HTTP {exc.status} 不重试"[:120])
                        raise
                    last_error = str(exc)
                    if isinstance(exc, ModelProviderError) and not exc.retryable:
                        blocked.add(chosen["uid"])
                    next_model = self._next_pool_model(candidates, index, attempt < retries, blocked)
                    runlog.log("LLM", app or "default", "✗", model=chosen["uid"],
                               dur=f"{time.monotonic() - t0:.1f}s",
                               error=last_error[:120], fallback=next_model)
                    if next_model is None:
                        attempted = "、".join(m["uid"] for m in candidates)
                        raise WorkspaceError(
                            f"已尝试模型 {attempted} 均失败；最后错误：{last_error}", 502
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
        max_tokens_cap: int = 0,
        require_complete: bool = False,
    ) -> Iterator[dict[str, Any]]:
        candidates, policy, app_cfg = self._resolve_pool_candidates(
            model_uid=model_uid,
            app=app,
            has_local_only=has_local_only,
            allow_local=allow_local,
            strict_model=strict_model,
            max_tokens_cap=max_tokens_cap,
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
                try:
                    self.consume_budget(
                        "model", 1, model=chosen,
                        estimated_input_tokens=estimate_payload_tokens({"system": system, "messages": messages}),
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
                        runlog.log("LLM", f"{app or 'default'}~stream", "✗", model=chosen["uid"],
                                   dur=f"{time.monotonic() - t0:.1f}s",
                                   error=("已流式输出，不可切换" if emitted_any else f"HTTP {getattr(exc, 'status', 0)} 不重试")[:120])
                        raise
                    last_error = str(exc)
                    if isinstance(exc, ModelProviderError) and not exc.retryable:
                        blocked.add(chosen["uid"])
                    next_model = self._next_pool_model(candidates, index, attempt < retries, blocked)
                    runlog.log("LLM", f"{app or 'default'}~stream", "✗", model=chosen["uid"],
                               dur=f"{time.monotonic() - t0:.1f}s",
                               error=last_error[:120], fallback=next_model)
                    if next_model is None:
                        attempted = "、".join(m["uid"] for m in candidates)
                        raise WorkspaceError(
                            f"已尝试模型 {attempted} 均失败；最后错误：{last_error}", 502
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
        cap = budgets.validate_limit("model", body["daily_requests_cap"]) if "daily_requests_cap" in body else None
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
            payload["daily_requests_cap"] = budgets.read_limit(db, "model") if cap is None else cap
            payload["daily_cost_cap_cny"] = budgets.read_cost_limit(db)
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings VALUES ('model',?,?,?)",
                (_json(payload), _id(), _now()),
            )
        return self.get_setting("model")

    def _raw_search_setting(self) -> dict[str, Any]:
        from .search_providers import normalize
        with self.workspace.connection() as db:
            row = db.execute("SELECT value FROM workspace_settings WHERE key='search'").fetchone()
        config = normalize(json.loads(row["value"]) if row else dict(DEFAULT_SEARCH))
        return {**config, "endpoint": config["providers"]["tavily"]["endpoint"], "api_key_env": config["providers"]["tavily"].get("api_key_env", "")}

    def search_query(self, query: str, **options: Any) -> dict[str, Any]:
        from .search_providers import SearchProviders
        return SearchProviders(self).query(query, **options)

    def search_key_configured(self, provider: str) -> bool:
        """目录源按 provider 名引用密钥；此处只回答是否已配置，不返回密钥值。"""
        provider = (provider or "").strip().lower()
        if provider == "tavily":
            return bool(self._collect_tavily_keys())
        from .search_providers import DEFAULTS
        meta = DEFAULTS.get(provider) or {}
        self._load_env_file()
        env_name = str(meta.get("api_key_env") or f"SEARCH_{provider.upper()}_API_KEY")
        if os.environ.get(env_name, "").strip():
            return True
        if provider == "searxng":
            endpoint = str((self._raw_search_setting().get("providers") or {}).get("searxng", {}).get("endpoint") or "").strip()
            return bool(endpoint)
        return bool(self._read_secrets().get(f"search_{provider}_api_key", "").strip())

    def _collect_tavily_keys(self) -> list[dict[str, str]]:
        """汇总工作区多Key/单Key及 config/secrets.env 环境变量中的 Tavily 资源池（保序去重）。"""
        self._load_env_file()
        secrets = self._read_secrets()
        candidates: list[tuple[str, str]] = []
        configured_env = self._raw_search_setting().get("api_key_env", "")
        if configured_env:
            for k in _split_key_list(os.environ.get(configured_env, "")):
                candidates.append((k, f"env:{configured_env}"))
        for k in _split_key_list(secrets.get("search_api_keys", "")):
            candidates.append((k, "工作区密钥池"))
        for k in _split_key_list(secrets.get("search_api_key", "")):
            candidates.append((k, "工作区单密钥"))
        for k in _split_key_list(os.environ.get("TAVILY_API_KEYS", "")):
            candidates.append((k, "env:TAVILY_API_KEYS"))
        for k in _split_key_list(os.environ.get("TAVILY_API_KEY", "")):
            candidates.append((k, "env:TAVILY_API_KEY"))
        for idx in range(2, 11):
            env_name = f"TAVILY_API_KEY_{idx}"
            for k in _split_key_list(os.environ.get(env_name, "")):
                candidates.append((k, f"env:{env_name}"))

        entries: list[dict[str, str]] = []
        seen: set[str] = set()
        for raw, source in candidates:
            if raw in seen:
                continue
            seen.add(raw)
            entries.append(
                {
                    "key": raw,
                    "fingerprint": _key_fingerprint(raw),
                    "masked": mask_secret_value(raw),
                    "source": source,
                }
            )
        return entries

    def _set_active_tavily_fp(self, fp: str) -> None:
        # 资源池状态不回写配置快照，避免搜索期间覆盖新选中的提供方/地址。
        with self.workspace.connection(write=True) as db:
            db.execute("UPDATE workspace_settings SET value=json_set(value,'$.active_fingerprint',?) WHERE key='search'", (fp,))

    def get_tavily_pool_status(self) -> dict[str, Any]:
        cfg = self._raw_search_setting()
        entries = self._collect_tavily_keys()
        month, next_reset = _shanghai_month_bounds()
        with self.workspace.connection() as db:
            rows = {
                r["fingerprint"]: dict(r)
                for r in db.execute("SELECT * FROM tavily_key_pool_state").fetchall()
            }
        active_fp = str(cfg.get("active_fingerprint") or "")
        slots: list[dict[str, Any]] = []
        avail = 0
        jailed = 0
        for idx, item in enumerate(entries, start=1):
            fp = item["fingerprint"]
            st = rows.get(fp) or {}
            in_jail = bool(st.get("jailed_month")) and st.get("jailed_month") == month
            if in_jail:
                jailed += 1
            else:
                avail += 1
            slots.append(
                {
                    "index": idx,
                    "fingerprint": fp,
                    "masked": item["masked"],
                    "source": item["source"],
                    "status": "jailed" if in_jail else "available",
                    "is_active": bool(active_fp and active_fp == fp and not in_jail),
                    "jailed_month": month if in_jail else "",
                    "jailed_until": (st.get("jailed_until") or next_reset) if in_jail else "",
                    "reason": (st.get("reason") or "") if in_jail else "",
                    "last_used_at": st.get("last_used_at") or "",
                }
            )
        if not any(s["is_active"] for s in slots):
            first_ok = next((s for s in slots if s["status"] == "available"), None)
            if first_ok:
                first_ok["is_active"] = True
                active_fp = first_ok["fingerprint"]
        return {
            "current_month": month,
            "next_reset_at": next_reset,
            "total_keys": len(entries),
            "available_keys": avail,
            "jailed_keys": jailed,
            "active_fingerprint": active_fp,
            "endpoint": cfg.get("endpoint") or "https://api.tavily.com/search",
            "enabled": bool(cfg.get("enabled", False)),
            "daily_search_cap": int(cfg.get("daily_search_cap", budgets.DAILY_DEFAULTS["search"])),
            "keys": slots,
        }

    def jail_tavily_key(
        self, fingerprint: str, *, reason: str = "手动移入本月小黑屋", last_status: int = 0
    ) -> dict[str, Any]:
        fp = (fingerprint or "").strip()
        entries = self._collect_tavily_keys()
        if not fp or not any(e["fingerprint"] == fp for e in entries):
            raise WorkspaceError("未找到对应的 Tavily Key 槽位", 404)
        month, next_reset = _shanghai_month_bounds()
        now = _now()
        with self.workspace.connection(write=True) as db:
            prev = db.execute(
                "SELECT last_used_at FROM tavily_key_pool_state WHERE fingerprint=?",
                (fp,),
            ).fetchone()
            last_used = prev["last_used_at"] if prev else ""
            db.execute(
                """INSERT OR REPLACE INTO tavily_key_pool_state
                   (fingerprint, jailed_month, jailed_until, reason, last_status, last_used_at, updated_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (fp, month, next_reset, reason[:240], int(last_status), last_used, now),
            )
        return self.get_tavily_pool_status()

    def release_tavily_keys(
        self, *, fingerprint: str = "", release_all: bool = False
    ) -> dict[str, Any]:
        fp = (fingerprint or "").strip()
        with self.workspace.connection(write=True) as db:
            if release_all or not fp:
                db.execute(
                    "UPDATE tavily_key_pool_state SET jailed_month='', jailed_until='', reason='', updated_at=?",
                    (_now(),),
                )
            else:
                db.execute(
                    "UPDATE tavily_key_pool_state SET jailed_month='', jailed_until='', reason='', updated_at=? WHERE fingerprint=?",
                    (_now(), fp),
                )
        return self.get_tavily_pool_status()

    def _mark_tavily_success(self, fp: str) -> None:
        now = _now()
        with self.workspace.connection(write=True) as db:
            db.execute(
                """INSERT OR REPLACE INTO tavily_key_pool_state
                   (fingerprint, jailed_month, jailed_until, reason, last_status, last_used_at, updated_at)
                   VALUES (?,'','','',200,?,?)""",
                (fp, now, now),
            )
        self._set_active_tavily_fp(fp)

    def tavily_search(
        self,
        query: str,
        *,
        max_results: int | None = None,
        topic: str = "general",
        search_depth: str = "basic",
        days: int | None = None,
        consume_budget: bool = True,
        only_fingerprint: str = "",
    ) -> dict[str, Any]:
        """执行 Tavily 检索；配额耗尽(429/432)或鉴权失效时关入本月小黑屋并无缝切换下一组 Key。"""
        if not isinstance(query, str) or not query.strip() or len(query) > 1000:
            raise WorkspaceError("请提供不超过1000字符的公开搜索关键词", 422)
        q = query.strip()
        cfg = self._raw_search_setting()
        parameters = cfg["parameters"]
        endpoint = str(cfg.get("endpoint") or "https://api.tavily.com/search").strip()
        parts = urlsplit(endpoint)
        if parts.scheme != "https" or not parts.netloc:
            raise WorkspaceError("Tavily 搜索接口必须使用合法 HTTPS 地址", 422)

        entries = self._collect_tavily_keys()
        if not entries:
            raise WorkspaceError("尚未配置任何 Tavily API Key（请在工作区或 config/secrets.env 中配置）", 409)

        pool = self.get_tavily_pool_status()
        status_map = {s["fingerprint"]: s for s in pool["keys"]}
        fp_only = (only_fingerprint or "").strip()
        if fp_only:
            target = next((e for e in entries if e["fingerprint"] == fp_only), None)
            if target is None:
                raise WorkspaceError("指定的 Tavily Key 不存在", 404)
            ordered = [(i + 1, e) for i, e in enumerate(entries) if e["fingerprint"] == fp_only]
        else:
            healthy = [
                (i + 1, e)
                for i, e in enumerate(entries)
                if status_map[e["fingerprint"]]["status"] == "available"
            ]
            if not healthy:
                raise WorkspaceError(
                    f"本月（{pool['current_month']}）全部 {len(entries)} 组 Tavily Key 均已耗尽并关入小黑屋，将于 {pool['next_reset_at'][:10]} 自动重置，或点击「移出小黑屋」/补充新 Key。",
                    429,
                )
            active_fp = pool["active_fingerprint"]
            start = next((idx for idx, (_, e) in enumerate(healthy) if e["fingerprint"] == active_fp), 0)
            ordered = healthy[start:] + healthy[:start]

        req_payload: dict[str, Any] = {
            "query": q,
            "topic": topic if topic in ("general", "news", "finance") else "general",
            "search_depth": "advanced" if search_depth == "advanced" else "basic",
            "max_results": max(1, min(int(max_results or parameters["default_results"]), 10)),
            "include_answer": True,
            "days": max(1, min(int(days or parameters["tavily_days"]), 30)),
        }

        if consume_budget:
            self.consume_budget("search", 1)
        client = _build_http_client(parameters["http_timeout_seconds"], target_url=endpoint)
        failover_events: list[str] = []
        last_err = "Tavily 请求失败"
        try:
            for slot_idx, item in ordered:
                api_key = item["key"]
                fp = item["fingerprint"]
                masked = item["masked"]
                try:
                    resp = client.post(
                        endpoint,
                        headers={
                            "Content-Type": "application/json",
                            "Authorization": f"Bearer {api_key}",
                        },
                        json={**req_payload, "api_key": api_key},
                    )
                except httpx.HTTPError as exc:
                    msg = f"Key#{slot_idx}({masked}) 网络异常: {type(exc).__name__}"
                    failover_events.append(msg)
                    last_err = msg
                    continue

                if resp.status_code >= 400:
                    should_failover, should_jail, reason = _tavily_failover_reason(
                        resp.status_code, resp.text[:260]
                    )
                    if should_jail:
                        self.jail_tavily_key(fp, reason=reason, last_status=resp.status_code)
                        msg = f"Key#{slot_idx}({masked}) {reason}，已关入本月小黑屋"
                        failover_events.append(msg)
                        last_err = msg
                        continue
                    if should_failover:
                        msg = f"Key#{slot_idx}({masked}) {reason}，已顺延下一组"
                        failover_events.append(msg)
                        last_err = msg
                        continue
                    raise WorkspaceError(reason, 502)

                try:
                    data = resp.json()
                except ValueError as exc:
                    raise WorkspaceError("Tavily 返回内容不是合法 JSON", 502) from exc

                self._mark_tavily_success(fp)
                results = [
                    {
                        "title": str(r.get("title") or "").strip(),
                        "url": str(r.get("url") or "").strip(),
                        "content": str(r.get("content") or "")[:900],
                        "score": r.get("score") or 0,
                        "published_date": str(r.get("published_date") or "")[:40],
                    }
                    for r in (data.get("results") or [])
                    if isinstance(r, dict)
                ]
                return {
                    "ok": True,
                    "query": q,
                    "answer": str(data.get("answer") or ""),
                    "results": results,
                    "used_key_index": slot_idx,
                    "used_key_fingerprint": fp,
                    "used_key_masked": masked,
                    "failover_events": failover_events,
                    "pool": self.get_tavily_pool_status(),
                }
        finally:
            client.close()

        raise WorkspaceError(
            f"{last_err}（已尝试 {len(ordered)} 组 Key；可用池请检查小黑屋状态）",
            429,
        )

    def test_tavily_pool(
        self, *, fingerprint: str = "", query: str = "open source knowledge base"
    ) -> dict[str, Any]:
        try:
            res = self.tavily_search(
                query,
                max_results=2,
                topic="general",
                search_depth="basic",
                consume_budget=False,
                only_fingerprint=fingerprint,
            )
            switch_tip = (
                f"（期间自动切换：{' -> '.join(res['failover_events'])}）"
                if res["failover_events"]
                else ""
            )
            return {
                "ok": True,
                "used_key_index": res["used_key_index"],
                "used_key_fingerprint": res["used_key_fingerprint"],
                "used_key_masked": res["used_key_masked"],
                "result_count": len(res["results"]),
                "failover_events": res["failover_events"],
                "pool": res["pool"],
                "message": f"Key#{res['used_key_index']}（{res['used_key_masked']}）检索成功，返回 {len(res['results'])} 条结果{switch_tip}",
            }
        except WorkspaceError as exc:
            return {
                "ok": False,
                "error": exc.message,
                "failover_events": [],
                "pool": self.get_tavily_pool_status(),
                "message": exc.message,
            }

    def update_search(self, body: dict[str, Any]) -> dict[str, Any]:
        from .search_providers import SearchProviders
        return SearchProviders(self).update(body)

    @staticmethod
    def _clean_kw_list(raw: Any) -> list[str]:
        items: list[str] = []
        if isinstance(raw, str):
            seq = re.split(r"[,，、\n]+", raw)
        elif isinstance(raw, list):
            seq = [str(x) for x in raw]
        else:
            seq = []
        for s in seq:
            t = s.strip()[:100]
            if t and t not in items:
                items.append(t)
            if len(items) >= 50:
                break
        return items

    @staticmethod
    def _domain_prompt_record(row: sqlite3.Row | None) -> dict[str, Any]:
        raw = json.loads(row["value"]) if row else {}
        merged_prompts = dict(DEFAULT_DOMAIN_PROMPTS["prompts"])
        if isinstance(raw.get("prompts"), dict):
            for key in merged_prompts:
                value = raw["prompts"].get(key)
                if isinstance(value, str) and value.strip():
                    merged_prompts[key] = value.strip()[:4000]
        overrides = raw.get("overrides")
        raw_term_revs = raw.get("exclude_term_revisions")
        term_revs = (
            {
                str(dk): {str(tw): str(rv) for tw, rv in rev_map.items() if str(tw).strip() and str(rv).strip()}
                for dk, rev_map in raw_term_revs.items()
                if isinstance(rev_map, dict)
            }
            if isinstance(raw_term_revs, dict) else {}
        )
        return {
            "key": "domain_prompts",
            "value": {
                "high_keywords": SettingsStore._clean_kw_list(raw.get("high_keywords")),
                "exclude_keywords": SettingsStore._clean_kw_list(raw.get("exclude_keywords")),
                "generated_for_domains": [
                    str(value)[:120] for value in (raw.get("generated_for_domains") or []) if str(value).strip()
                ][:30],
                "prompts": merged_prompts,
                "policy": _normalize_domain_policy(raw.get("policy")),
            },
            "overrides": overrides if isinstance(overrides, dict) else {},
            "exclude_term_revisions": term_revs,
            "revision_id": row["revision_id"] if row else "",
            "updated_at": row["updated_at"] if row else _now(),
        }

    def get_domain_prompts(self) -> dict[str, Any]:
        with self.workspace.connection() as db:
            row = db.execute(
                "SELECT value, revision_id, updated_at FROM workspace_settings WHERE key='domain_prompts'"
            ).fetchone()
        record = self._domain_prompt_record(row)
        active = self.profile_provider() if self.profile_provider else None
        domains = ((active or {}).get("profile") or {}).get("domains") or []
        record["confirmed_domains"] = {domain_key(domain) for domain in domains}
        return record

    def _patch_domain_prompts(
        self, current: dict[str, Any], body: dict[str, Any], fallback: dict[str, Any],
    ) -> dict[str, Any]:
        if body.get("reset_default") is True:
            return fallback
        raw_prompts = body.get("prompts")
        if raw_prompts is None:
            raw_prompts = {}
        if not isinstance(raw_prompts, dict):
            raise WorkspaceError("领域提示词 prompts 必须为对象", 422)
        prompts = dict(current["prompts"])
        for key in prompts.keys() & raw_prompts.keys():
            value = raw_prompts[key]
            if not isinstance(value, str) or len(value) > 4000:
                raise WorkspaceError(f"提示词 {key} 须为不超过 4000 字符的文本", 422)
            prompts[key] = value.strip() or fallback["prompts"][key]
        policy = dict(current["policy"])
        if isinstance(body.get("policy"), dict):
            policy.update(body["policy"])
        generated = body.get("generated_for_domains")
        return {
            **current,
            **{key: self._clean_kw_list(body[key]) for key in ("high_keywords", "exclude_keywords") if key in body},
            "generated_for_domains": (
                [str(value)[:120] for value in generated if str(value).strip()][:30]
                if isinstance(generated, list) else current["generated_for_domains"]
            ),
            "prompts": prompts,
            "policy": _normalize_domain_policy(policy),
        }

    def update_domain_prompts(self, body: dict[str, Any], domain: str = "", *, db: Any | None = None) -> dict[str, Any]:
        key = domain_key(domain)

        def _apply(conn: Any) -> dict[str, Any]:
            row = conn.execute(
                "SELECT value, revision_id, updated_at FROM workspace_settings WHERE key='domain_prompts'"
            ).fetchone()
            record = self._domain_prompt_record(row)
            expected = body.get("revision_id")
            if expected is not None and expected != record["revision_id"]:
                raise WorkspaceError("领域策略已在其他窗口修改，请重新加载", 409)
            shared = record["value"]
            overrides = dict(record["overrides"])
            term_revs = {dk: dict(rmap) for dk, rmap in (record.get("exclude_term_revisions") or {}).items()}
            new_rev = _id()
            now_iso = _now()

            def _sync_term_revs(dk: str, prev_words: list[Any], next_words: list[Any]) -> None:
                prev_low = {str(w).strip().casefold() for w in (prev_words or []) if str(w).strip()}
                next_low = {str(w).strip().casefold() for w in (next_words or []) if str(w).strip()}
                dmap = {w: r for w, r in (term_revs.get(dk) or {}).items() if w in next_low}
                for w in next_low - prev_low:
                    dmap[w] = new_rev
                if dmap:
                    term_revs[dk] = dmap
                else:
                    term_revs.pop(dk, None)

            if key:
                prev_eff = policy_for(record, domain)
                effective = self._patch_domain_prompts(prev_eff, body, shared)
                difference = policy_difference(shared, effective)
                if difference:
                    overrides[key] = difference
                else:
                    overrides.pop(key, None)
                _sync_term_revs(key, prev_eff.get("exclude_keywords") or [], effective.get("exclude_keywords") or [])
            else:
                prev_shared_exc = list(shared.get("exclude_keywords") or [])
                tracked_domains = set(overrides) | (set(term_revs) - {""})
                prev_by_dk = {dk: list(policy_for(record, dk).get("exclude_keywords") or []) for dk in tracked_domains}
                shared = self._patch_domain_prompts(shared, body, DEFAULT_DOMAIN_PROMPTS)
                _sync_term_revs("", prev_shared_exc, shared.get("exclude_keywords") or [])
                next_rec = {"value": shared, "overrides": overrides}
                for dk in tracked_domains:
                    _sync_term_revs(dk, prev_by_dk[dk], policy_for(next_rec, dk).get("exclude_keywords") or [])
            conn.execute(
                "INSERT OR REPLACE INTO workspace_settings VALUES ('domain_prompts',?,?,?)",
                (_json({**shared, "version": 2, "overrides": overrides, "exclude_term_revisions": term_revs}), new_rev, now_iso),
            )
            return {
                "key": "domain_prompts",
                "value": shared,
                "overrides": overrides,
                "exclude_term_revisions": term_revs,
                "revision_id": new_rev,
                "updated_at": now_iso,
            }

        if db is not None:
            return _apply(db)
        with self.workspace.connection(write=True) as conn:
            _apply(conn)
        return self.get_domain_prompts()

    def generate_domain_prompts(self, profile: dict[str, Any]) -> dict[str, Any]:
        """根据公开人物画像维度（剥离 private_constraints）用领域无关元提示词生成专属提示词与全套策略包。"""
        domains = profile.get("domains") or []
        if not isinstance(domains, list) or not domains:
            raise WorkspaceError("请先配置人物画像及关注领域，再生成专属提示词", 409)
        public_persona = {
            "occupation": profile.get("occupation", ""),
            "goal": profile.get("goal", ""),
            "domains": domains,
            "depth": profile.get("depth", "practical"),
            "languages": profile.get("languages", ["zh"]),
            "task_title": profile.get("task_title", ""),
        }
        system = (
            "你是跨学科知识工程与主动情报架构师。"
            "请根据给定的人物画像，为其生成完全贴合所属行业/学科范式（例如临床医学、生物医药、芯片硬件、AI工程、金融研究、法务合规等）的搜索词、提示词与采集/审计策略包。\n"
            "严格只输出单个 JSON 对象（不要额外解释）：\n"
            "{\n"
            '  "high_keywords": ["8至15个该领域高精度核心关键词或术语（中英文结合）"],\n'
            '  "exclude_keywords": ["5至12个该领域常见低质量/营销/消费级/无关噪声排除词（中英文结合）"],\n'
            '  "prompts": {\n'
            '    "source_discovery": "该领域寻找权威一手来源的指令（说明优先采用哪些学科主流 RSS/API/机构源与检索词风格）",\n'
            '    "digest_filter": "该领域每日情报去噪与核心参数/证据提纯口径",\n'
            '    "deep_intel": "针对该领域专题缺口做定向深挖时的严苛增量筛选标准",\n'
            '    "studio_coauthor": "该领域创作台 AI 共创编辑的人设、行文风格与核证规则",\n'
            '    "audit_rubric": "该领域成稿独立审计的硬核核查准绳与反例边界",\n'
            '    "visual_director": "该领域最常见的可视化认知图谱类型（如医学为病理通路/诊疗决策树/试验设计流程；工程为架构图/时序图）"\n'
            "  },\n"
            '  "policy": {\n'
            '    "academic_engine": "临床医学/生物医药填 pubmed；计算机/理工填 arxiv；医学AI交叉填 both；纯商业/法务填 none",\n'
            '    "broad_source_patterns": ["至多4个该领域偏泛的综合站点或分类标识，如 medrxiv.org 或 huggingface.co"],\n'
            '    "doc_types": [\n'
            '      {"id": "tech_doc", "label": "贴合该行业的专业文档/综述名", "rubric": "针对该文体的审计侧重点"},\n'
            '      {"id": "architecture_rfc", "label": "贴合该行业的深度方案/指南路径名", "rubric": "针对该文体的审计侧重点"},\n'
            '      {"id": "paper_review", "label": "贴合该行业的文献/论文精读名", "rubric": "针对该文体的审计侧重点"},\n'
            '      {"id": "comparison", "label": "贴合该行业的多方案/疗法/器件对比名", "rubric": "针对该文体的审计侧重点"},\n'
            '      {"id": "wechat_article", "label": "贴合该行业的深度长文/科普名", "rubric": "针对该文体的审计侧重点"}\n'
            "    ]\n"
            "  }\n"
            "}"
        )
        res = self.invoke_pool_model(
            app="writing",
            usage_app="domain_policy",
            model_uid="",
            system=system,
            messages=[
                {
                    "role": "user",
                    "content": f"人物画像（已脱敏）：\n{json.dumps(public_persona, ensure_ascii=False)}",
                }
            ],
            has_local_only=False,
        )
        raw_reply = (res["reply"] or "").strip()
        if raw_reply.startswith("```"):
            raw_reply = re.sub(r"^```[a-zA-Z0-9_-]*\n?", "", raw_reply)
            raw_reply = re.sub(r"\n?```$", "", raw_reply).strip()
        try:
            parsed = json.loads(raw_reply)
        except ValueError:
            m = re.search(r"\{[\s\S]*\}", raw_reply)
            if not m:
                raise WorkspaceError("大模型返回的提示词策略不是有效 JSON", 502)
            parsed = json.loads(m.group(0))
        if not isinstance(parsed, dict):
            raise WorkspaceError("大模型返回的提示词策略格式无效", 502)

        raw_prompts = parsed.get("prompts") if isinstance(parsed.get("prompts"), dict) else {}
        merged_prompts = dict(DEFAULT_DOMAIN_PROMPTS["prompts"])
        for k in merged_prompts:
            v = raw_prompts.get(k)
            if isinstance(v, str) and v.strip():
                merged_prompts[k] = v.strip()[:4000]
        raw_policy = parsed.get("policy") if isinstance(parsed.get("policy"), dict) else {}
        return {
            "model_uid": res["model_uid"],
            "value": {
                "high_keywords": self._clean_kw_list(parsed.get("high_keywords")),
                "exclude_keywords": self._clean_kw_list(parsed.get("exclude_keywords")),
                "generated_for_domains": [str(d)[:120] for d in domains],
                "prompts": merged_prompts,
                "policy": _normalize_domain_policy(raw_policy),
            },
        }

    def get_autonomy(self) -> dict[str, Any]:
        raw = self.get_setting("autonomy")
        val = {**DEFAULT_AUTONOMY, **(raw.get("value") or {})}
        return {**raw, "value": val}

    def is_local_external_forbidden(self) -> bool:
        try:
            return bool(self.get_autonomy()["value"].get("forbid_local_external", False))
        except WorkspaceError:
            return False

    def set_autonomy(
        self,
        *,
        mode: str = "",
        forbid_local_external: bool | None = None,
        revision_id: str | None = None,
    ) -> dict[str, Any]:
        cur = self.get_autonomy()["value"]
        next_mode = mode or str(cur.get("mode") or "auto_default")
        if next_mode not in ("auto_default", "manual_strict"):
            raise WorkspaceError("自治模式仅支持 auto_default 或 manual_strict", 422)
        next_forbid = bool(forbid_local_external) if forbid_local_external is not None else bool(cur.get("forbid_local_external", False))
        with self.workspace.connection(write=True) as db:
            row = db.execute(
                "SELECT revision_id, value FROM workspace_settings WHERE key='autonomy'"
            ).fetchone()
            if revision_id and row and row["revision_id"] != revision_id:
                raise WorkspaceError("自治配置已在其他窗口变更，请刷新", 409)
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings VALUES ('autonomy',?,?,?)",
                (_json({"mode": next_mode, "forbid_local_external": next_forbid}), _id(), _now()),
            )
        return self.get_autonomy()

    def log_auto_action(
        self,
        *,
        action_type: str,
        target_ref: str,
        summary: str,
        before_state: dict[str, Any],
        after_state: dict[str, Any],
    ) -> dict[str, Any]:
        entry = {
            "id": _id(),
            "action_type": action_type,
            "target_ref": target_ref,
            "summary": summary,
            "before_state": before_state,
            "after_state": after_state,
            "undone": False,
            "created_at": _now(),
        }
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT INTO autonomy_logs VALUES (?,?,?,?,?,?,0,?)",
                (
                    entry["id"],
                    action_type,
                    target_ref,
                    summary,
                    _json(before_state),
                    _json(after_state),
                    entry["created_at"],
                ),
            )
        return entry

    def list_autonomy_logs(self, limit: int = 30) -> list[dict[str, Any]]:
        with self.workspace.connection() as db:
            rows = db.execute(
                "SELECT * FROM autonomy_logs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {
                "id": r["id"],
                "action_type": r["action_type"],
                "target_ref": r["target_ref"],
                "summary": r["summary"],
                "before_state": json.loads(r["before_state"]),
                "after_state": json.loads(r["after_state"]),
                "undone": bool(r["undone"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def undo_autonomy_log(self, log_id: str) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            row = db.execute(
                "SELECT * FROM autonomy_logs WHERE id=?", (log_id,)
            ).fetchone()
            if row is None:
                raise WorkspaceError("自动处理日志不存在", 404)
            if row["undone"]:
                raise WorkspaceError("该自动处理记录已撤销", 409)
            before = json.loads(row["before_state"])
            action_type = row["action_type"]
            target_ref = row["target_ref"]
            if action_type == "source_interval_adjust":
                interval = int(before.get("interval_hours", 24))
                db.execute(
                    "UPDATE feed_sources SET interval_hours=?, revision_id=? WHERE id=?",
                    (interval, _id(), target_ref),
                )
            elif action_type == "source_auto_probation":
                db.execute(
                    "UPDATE feed_sources SET status='paused', next_run_at=NULL, revision_id=? WHERE id=?",
                    (_id(), target_ref),
                )
            elif action_type == "delivery_rule_update":
                db.execute(
                    "INSERT OR REPLACE INTO workspace_settings VALUES ('delivery_rules',?,?,?)",
                    (_json(before), _id(), _now()),
                )
            db.execute("UPDATE autonomy_logs SET undone=1 WHERE id=?", (log_id,))
        return {
            "id": log_id,
            "undone": True,
            "action_type": action_type,
            "target_ref": target_ref,
        }

    def _custom_pricing_map(self, db: sqlite3.Connection) -> dict[tuple[str, str], dict[str, Any]]:
        try:
            row = db.execute("SELECT value FROM workspace_settings WHERE key='model_pool'").fetchone()
        except sqlite3.OperationalError:
            return {}
        if not row:
            return {}
        pool = json.loads(row[0])
        mapping: dict[tuple[str, str], dict[str, Any]] = {}
        for item in pool.get("models", []):
            if not isinstance(item, dict):
                continue
            pricing = item.get("pricing")
            model_id = str(item.get("model_id") or "").strip()
            if isinstance(pricing, dict) and model_id:
                proto = detect_protocol(str(item.get("base_url") or ""), str(item.get("protocol") or ""))
                mapping[(model_id, proto)] = pricing
        return mapping

    def consume_budget(
        self,
        kind: str,
        amount: int = 1,
        *,
        model: dict[str, Any] | None = None,
        estimated_input_tokens: int = 0,
        before_send: Callable[[sqlite3.Connection], None] | None = None,
    ) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            pricing_map = self._custom_pricing_map(db) if kind == "model" else None
            kwargs: dict[str, Any] = {}
            if kind == "model" and model is not None:
                kwargs["model_id"] = str(model.get("model_id") or "").strip()
                kwargs["protocol"] = detect_protocol(
                    str(model.get("base_url") or ""), str(model.get("protocol") or ""),
                )
                kwargs["custom_pricing"] = model.get("pricing") if isinstance(model.get("pricing"), dict) else None
                kwargs["estimated_input_tokens"] = estimated_input_tokens
            if before_send is not None:
                before_send(db)
            return budgets.reserve(db, kind, amount, custom_pricing_map=pricing_map, **kwargs)

    def budget_summary(self) -> dict[str, Any]:
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            return budgets.summary(db, custom_pricing_map=self._custom_pricing_map(db))

    def get_budgets(self) -> dict[str, Any]:
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            return budgets.record(db, custom_pricing_map=self._custom_pricing_map(db))

    def model_usage_summary(self, days: int) -> dict[str, Any]:
        with self.workspace.connection() as db:
            return model_usage.summary(
                db,
                days,
                custom_pricing_map=self._custom_pricing_map(db),
                daily_cost_cap_cny=budgets.read_cost_limit(db),
            )

    def update_budgets(self, body: dict[str, Any]) -> dict[str, Any]:
        with self.workspace.connection() as db:
            pricing_map = self._custom_pricing_map(db)
        return budgets.configure(self.workspace, body, custom_pricing_map=pricing_map)

    def test_connection(self, kind: str) -> dict[str, Any]:
        if kind not in ("model", "search"):
            raise WorkspaceError("连接测试类型仅支持 model 或 search", 422)
        if kind == "model":
            pool = self.get_model_pool()
            active = next(
                (m for m in pool["models"] if m["uid"] == pool.get("active_model_uid")),
                None,
            )
            if active:
                res = self.test_model_entry(active)
                return {
                    "ok": res["ok"],
                    "status": res.get("category", "ok"),
                    "message": (
                        f"模型 {active['uid']} 连通正常（{res['latency_ms']}ms · {res.get('reply', 'OK')}）"
                        if res["ok"]
                        else res.get("error", "测试失败")
                    ),
                }
        if kind == "search":
            res = self.search_query("Mica public search connectivity", max_results=1, diagnostic=True)
            return {"ok": True, "status": "ok", "message": f"{res['provider']} 搜索连接正常"}
        setting = self.get_setting(kind)["value"]
        endpoint = setting.get("endpoint", "")
        if not endpoint:
            return {"ok": False, "status": "unconfigured", "message": "尚未配置 Endpoint"}
        res = self.discover_models(
            base_url=endpoint,
            protocol=setting.get("provider", ""),
            api_key=self._read_secrets().get(
                "model_api_key" if kind == "model" else "search_api_key", ""
            ),
        )
        return {
            "ok": res["ok"],
            "status": "ok" if res["ok"] else "error",
            "message": f"发现 {len(res['models'])} 个模型" if res["ok"] else res.get("error", "连接失败"),
        }

    def get_wechat_mp(self) -> dict[str, Any]:
        self._load_env_file()
        raw = self.get_setting("wechat_mp")
        cfg = {**DEFAULT_WECHAT_MP, **(raw.get("value") or {})}
        secret = (
            self._read_secrets().get("wechat_mp_app_secret")
            or os.environ.get("WECHAT_MP_APP_SECRET")
            or ""
        ).strip()
        return {
            **cfg,
            "secret_configured": bool(secret),
            "secret_masked": mask_secret_value(secret) if secret else "",
            "revision_id": raw.get("revision_id", ""),
            "updated_at": raw.get("updated_at"),
        }

    def update_wechat_mp(self, body: dict[str, Any]) -> dict[str, Any]:
        cur = self.get_wechat_mp()
        app_id = str(body.get("app_id") if body.get("app_id") is not None else cur["app_id"]).strip()[:120]
        author = str(body.get("author") if body.get("author") is not None else cur["author"]).strip()[:60]
        thumb_id = str(
            body.get("default_thumb_media_id")
            if body.get("default_thumb_media_id") is not None
            else cur["default_thumb_media_id"]
        ).strip()[:200]
        enabled = bool(body.get("enabled")) if "enabled" in body else bool(cur["enabled"])
        need_comment = 1 if body.get("need_open_comment", cur["need_open_comment"]) else 0
        only_fans = 1 if body.get("only_fans_can_comment", cur["only_fans_can_comment"]) else 0

        if isinstance(body.get("app_secret"), str) and body["app_secret"].strip():
            self._write_secret("wechat_mp_app_secret", body["app_secret"].strip())
        elif body.get("clear_secret") is True:
            self._write_secret("wechat_mp_app_secret", "")

        value = {
            "enabled": enabled,
            "app_id": app_id,
            "author": author,
            "default_thumb_media_id": thumb_id,
            "need_open_comment": need_comment,
            "only_fans_can_comment": only_fans,
        }
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings VALUES ('wechat_mp',?,?,?)",
                (_json(value), _id(), _now()),
            )
        return self.get_wechat_mp()

    def get_studio_channels(self) -> dict[str, Any]:
        from mica.knowledge.notebooklm_cli import find_notebooklm_cli
        from mica.knowledge.studio_ppt import _libreoffice

        raw = self.get_setting("studio_channels")
        stored = (raw.get("value") or {}).get("ppt") or {}
        ppt = {key: stored.get(key, default) for key, default in DEFAULT_STUDIO_CHANNELS["ppt"].items()}
        cli = find_notebooklm_cli(str(ppt.get("cli_path") or ""))
        cli_err = f"自定义 notebooklm CLI 路径无效：{ppt['cli_path']}" if str(ppt.get("cli_path") or "").strip() and not cli else ""
        return {
            "ppt": ppt,
            "ppt_cli_available": bool(cli),
            "ppt_cli_path": cli,
            "ppt_cli_error": cli_err,
            "libreoffice_available": _libreoffice() is not None,
            "revision_id": raw.get("revision_id", ""),
            "updated_at": raw.get("updated_at"),
        }

    def update_studio_channels(self, body: dict[str, Any]) -> dict[str, Any]:
        cur = self.get_studio_channels()["ppt"]
        raw_prompt = body.get("prompt") if body.get("prompt") is not None else cur.get("prompt", "")
        raw_cli = body.get("cli_path") if body.get("cli_path") is not None else cur.get("cli_path", "")
        ppt = {
            "enabled": bool(body.get("enabled")) if "enabled" in body else bool(cur["enabled"]),
            "format": body.get("format") if body.get("format") in ("pptx", "pdf") else cur["format"],
            "style": body.get("style") if body.get("style") in ("detailed", "presenter") else cur["style"],
            "prompt": str(raw_prompt).strip()[:4000],
            "auto_delete_notebook": bool(body.get("auto_delete_notebook"))
            if "auto_delete_notebook" in body else bool(cur["auto_delete_notebook"]),
            "cli_path": str(raw_cli).strip()[:500],
        }
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings VALUES ('studio_channels',?,?,?)",
                (_json({"ppt": ppt}), _id(), _now()),
            )
        return self.get_studio_channels()

    def resolve_wechat_credentials(self) -> tuple[str, str, dict[str, Any]]:
        self._load_env_file()
        cfg = self.get_wechat_mp()
        secret = (
            self._read_secrets().get("wechat_mp_app_secret")
            or os.environ.get("WECHAT_MP_APP_SECRET")
            or ""
        ).strip()
        return cfg.get("app_id", ""), secret, cfg
