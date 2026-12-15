"""采集适配器声明式能力注册表与纯函数前置过滤器（SSOT，零内部依赖）。

所有下游模块（sources / usage / briefing / screening_rules / sleep_tuning /
sleep_review / packs.catalog）统一从此处读取适配器元数据，禁止跨文件散落
``if adapter == ...`` 或硬编码列表。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Literal
from urllib.parse import unquote, urlsplit

_CI_TAG = re.compile(r"(?:ciflow/.+|viable/strict/\d+|trunk/[0-9a-f]{7,64})\Z", re.I)
_PRE_RELEASE_TAG = re.compile(
    r"v?\d+(?:\.\d+)+[._-]?(?:rc|alpha|beta|preview|dev|nightly)(?:\d|[.+_-]|$)", re.I,
)
_PATCH_FOUR_TAG = re.compile(r"^v?\d+\.\d+\.\d+\.\d+(?:[._-].*)?$", re.I)
_MAJOR_RELEASE_HINTS = re.compile(
    r"\b(?:breaking|major|security|cve|benchmark|architecture|deprecated|removed)\b|破坏性|架构|安全漏洞",
    re.I,
)
_GIT_TRAILER = re.compile(
    r"(?:signed-off-by|co-authored-by|reviewed-by):[^@<>]+?<?[^\s<>]+@[^\s<>]+>?"
    r"(?:\s+\(cherry picked from commit [0-9a-f]+\))?\s*",
    re.I,
)

# 与 sleep_review.py 历史坏源统计 SQL 严格保持字面一致
CI_BUILD_TAG_REASON = "持续集成或分支构建标签"


def release_noise_reason(url: str, excerpt: str, title: str = "") -> str:
    """Git Release 适配器专属 0-Token 噪声过滤器（纯函数）。"""
    repo, marker, tag = unquote(urlsplit(url).path).partition("/releases/tag/")
    if not marker or not tag:
        return ""
    if _CI_TAG.fullmatch(tag):
        return CI_BUILD_TAG_REASON
    if _PRE_RELEASE_TAG.match(tag):
        return "候选版本或预发布标签"
    clean_title = (title or "").strip()
    if (_PATCH_FOUR_TAG.match(tag) or _PATCH_FOUR_TAG.match(clean_title)) and not _MAJOR_RELEASE_HINTS.search(
        f"{clean_title}\n{excerpt[:1200]}"
    ):
        return "例行维护小补丁版本，无重大架构或破坏性变更"
    text = excerpt.strip("#*` .。:").casefold()
    version = tag.casefold()
    project = repo.rsplit("/", 1)[-1].casefold()
    if text in {version, f"{project} {version}", f"release {version}"}:
        return "发布记录只包含版本号，缺少变更内容"
    if text == "[ghstack-poisoned]" or (text and not _GIT_TRAILER.sub("", text).strip()):
        return "发布摘录只包含提交元数据"
    return ""


PreFilterFn = Callable[[str, str, str], str]


@dataclass(frozen=True)
class AdapterCapabilities:
    name: str
    is_primary: bool = False
    is_broad_source: bool = False
    uses_search_budget: bool = False
    supports_supplemental: bool = False
    supports_negative_query: bool = False
    query_syntax: Literal["none", "keywords", "boolean"] = "none"
    default_signal_type: str = ""
    supplemental_priority: int = 10
    pre_filter: PreFilterFn | None = None


_DEFAULT_CAP = AdapterCapabilities(name="unknown")

ADAPTER_REGISTRY: dict[str, AdapterCapabilities] = {
    cap.name: cap
    for cap in (
        AdapterCapabilities(name="rss", is_broad_source=True),
        AdapterCapabilities(name="web", is_broad_source=True),
        AdapterCapabilities(
            name="academic_arxiv",
            is_primary=True,
            supports_supplemental=True,
            query_syntax="boolean",
            default_signal_type="deep_dive",
            supplemental_priority=3,
        ),
        AdapterCapabilities(
            name="openalex",
            is_primary=True,
            supports_supplemental=True,
            query_syntax="keywords",
            default_signal_type="deep_dive",
            supplemental_priority=1,
        ),
        AdapterCapabilities(
            name="pubmed_eutils",
            is_primary=True,
            supports_supplemental=True,
            query_syntax="boolean",
            default_signal_type="deep_dive",
            supplemental_priority=2,
        ),
        AdapterCapabilities(
            name="git_releases",
            is_primary=True,
            default_signal_type="breaking_change",
            supplemental_priority=5,
            pre_filter=release_noise_reason,
        ),
        AdapterCapabilities(
            name="tavily_search",
            uses_search_budget=True,
            supports_supplemental=True,
            supports_negative_query=False,
            query_syntax="keywords",
            supplemental_priority=0,
        ),
        AdapterCapabilities(
            name="scopus_api",
            is_primary=True,
            query_syntax="boolean",
            default_signal_type="deep_dive",
            supplemental_priority=4,
        ),
        AdapterCapabilities(
            name="wos_starter",
            is_primary=True,
            query_syntax="boolean",
            default_signal_type="deep_dive",
            supplemental_priority=4,
        ),
        AdapterCapabilities(
            name="ieee_xplore",
            is_primary=True,
            query_syntax="boolean",
            default_signal_type="deep_dive",
            supplemental_priority=4,
        ),
    )
}


def get_adapter_cap(name: str | None) -> AdapterCapabilities:
    return ADAPTER_REGISTRY.get((name or "").strip(), _DEFAULT_CAP)


def registered_adapter_names() -> tuple[str, ...]:
    return tuple(ADAPTER_REGISTRY.keys())


def primary_adapter_names() -> frozenset[str]:
    return frozenset(name for name, cap in ADAPTER_REGISTRY.items() if cap.is_primary)


def search_budget_adapter_names() -> tuple[str, ...]:
    return tuple(name for name, cap in ADAPTER_REGISTRY.items() if cap.uses_search_budget)


def supplemental_adapter_names(*, include_search: bool = True) -> tuple[str, ...]:
    return tuple(
        name
        for name, cap in ADAPTER_REGISTRY.items()
        if cap.supports_supplemental and (include_search or not cap.uses_search_budget)
    )


def run_pre_filter(adapter: str | None, url: str, excerpt: str, title: str = "") -> str:
    cap = get_adapter_cap(adapter)
    if cap.pre_filter is None or not url:
        return ""
    return cap.pre_filter(url, excerpt, title)


def is_primary_source(adapter: str | None, tier: str = "") -> bool:
    """判定某来源是否属于一手权威来源（由适配器能力表与 tier 共同决定）。"""
    return get_adapter_cap(adapter).is_primary or (tier or "").strip() == "primary"


def parse_source_tier(raw_cfg: object) -> str:
    """从 feed_sources.config_json 安全解析 tier 字段。"""
    if not raw_cfg:
        return ""
    if isinstance(raw_cfg, dict):
        return str(raw_cfg.get("tier") or "").strip()
    if isinstance(raw_cfg, str):
        import json
        try:
            data = json.loads(raw_cfg)
        except ValueError:
            return ""
        return str(data.get("tier") or "").strip() if isinstance(data, dict) else ""
    return ""
