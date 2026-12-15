"""全知识源检索词无状态编解码与语法/锚点门禁。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from mica.knowledge.discovery_preferences import is_profile_query_source as _dp_is_profile_query_source
from mica.knowledge.licensed_sources import PROVIDERS
from mica.knowledge.sources import public_url
from mica.knowledge.workspace import WorkspaceError

FIXED_STREAM_ADAPTERS = frozenset({"rss", "web", "git_releases"})
ENGLISH_ACADEMIC_ADAPTERS = frozenset({"academic_arxiv", "pubmed_eutils", *PROVIDERS.keys()})

_ADAPTER_PARAM_MAP: dict[str, tuple[str, ...]] = {
    "tavily_search": ("q", "query"),
    "academic_arxiv": ("search_query",),
    "openalex": ("search",),
    "pubmed_eutils": ("term", "q"),
}

_DEFAULT_BASES: dict[str, tuple[str, tuple[tuple[str, str], ...]]] = {
    "tavily_search": ("https://api.tavily.com/search", (("topic", "general"),)),
    "academic_arxiv": ("https://export.arxiv.org/api/query", (("start", "0"), ("max_results", "20"))),
    "openalex": ("https://api.openalex.org/works", (("per-page", "20"),)),
    "pubmed_eutils": ("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi", (("db", "pubmed"), ("retmax", "20"))),
}

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_TRAILING_OP_RE = re.compile(r"(?:^|\s)(?:AND|OR|NOT|ANDNOT)\s*$", re.IGNORECASE)
_LEADING_OP_RE = re.compile(r"^\s*(?:AND|OR|ANDNOT)(?:\s|$)", re.IGNORECASE)
_BOOL_OP_RE = re.compile(r"\b(?:AND|OR|ANDNOT)\b", re.IGNORECASE)
_NEG_TERM_RE = re.compile(r'(?:^|\s)-(?:"[^"]+"|\S+)')
_TOKEN_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._+-]{1,}|[\u4e00-\u9fff]{2,8}")
_ANCHOR_STOP = frozenset({
    "and", "or", "not", "andnot", "the", "for", "with", "from", "into", "using",
    "based", "via", "new", "study", "analysis", "research", "paper", "news",
    "update", "latest", "ti", "abs", "all", "cat", "au", "ts", "title", "key",
})


@dataclass(frozen=True)
class QuerySpec:
    editable: bool
    adapter: str
    query: str
    param_name: str


def _param_candidates(adapter: str) -> tuple[str, ...]:
    if adapter in _ADAPTER_PARAM_MAP:
        return _ADAPTER_PARAM_MAP[adapter]
    provider = PROVIDERS.get(adapter)
    if provider is not None:
        return (provider.query_field,)
    return ()


def adapter_syntax_hint(adapter: str) -> str:
    """返回面向大模型的 1 行适配器语法约束。"""
    if adapter == "tavily_search":
        return "Tavily 语义网页搜索：用更具体的中英文正向主题短语收窄范围，不要使用 -term 减号排除（去噪交由领域排除词处理）。"
    if adapter == "academic_arxiv":
        return "arXiv 学术检索：仅限英文，支持 ti:/abs:/all: 与 AND/OR/ANDNOT，禁止中文。"
    if adapter == "openalex":
        return "OpenAlex 学术搜索：仅改写纯关键词 search 表达式（不要写 filter 参数），推荐英文专业术语。"
    if adapter == "pubmed_eutils":
        return "PubMed 检索：仅限英文生物医学术语，支持 [Title/Abstract] 与 AND/OR/NOT，禁止中文。"
    if adapter in PROVIDERS:
        return f"{adapter} 付费学术检索：仅限英文核心主题表达式（不包裹外层模板），禁止中文。"
    return "固定流源（不支持检索词）。"


def is_profile_query_source(source: dict[str, Any] | Any) -> bool:
    """复用 discovery_preferences 判断知识源是否由人物画像方向派生。"""
    if not isinstance(source, dict):
        return False
    cfg = source.get("config") if isinstance(source.get("config"), dict) else source
    return bool(_dp_is_profile_query_source(source) or _dp_is_profile_query_source(cfg) or cfg.get("origin") == "direction_derived")


def extract_query(adapter: str, url: str) -> QuerySpec:
    """从知识源 URL 中抽取纯文本检索词；固定流源返回 editable=False。"""
    adapter_name = (adapter or "rss").strip()
    if adapter_name in FIXED_STREAM_ADAPTERS:
        return QuerySpec(False, adapter_name, "", "")
    candidates = _param_candidates(adapter_name)
    if not candidates:
        return QuerySpec(False, adapter_name, "", "")
    raw = (url or "").strip()
    if not raw:
        return QuerySpec(True, adapter_name, "", candidates[0])
    parts = urlsplit(raw)
    if not parts.scheme or not parts.netloc:
        # 兼容历史纯检索词格式（如 arXiv / PubMed / Tavily 旧记录）。
        return QuerySpec(True, adapter_name, raw, candidates[0])
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    for key in candidates:
        for k, v in pairs:
            if k == key:
                return QuerySpec(True, adapter_name, v.strip(), key)
    return QuerySpec(True, adapter_name, "", candidates[0])


def validate_query(adapter: str, query: str) -> str | None:
    """校验检索词语法、复杂度与语种约束；合法返回 None，非法返回错误原因。"""
    adapter_name = (adapter or "rss").strip()
    if adapter_name in FIXED_STREAM_ADAPTERS or not _param_candidates(adapter_name):
        return f"适配器「{adapter_name}」不支持编辑检索词"
    text = (query or "").strip()
    if not text:
        return "检索词不能为空"
    if len(text) > 600:
        return "检索词长度不能超过 600 字符"
    if _CONTROL_RE.search(text):
        return "检索词不能包含换行或控制字符"
    if adapter_name in ENGLISH_ACADEMIC_ADAPTERS and _CJK_RE.search(text):
        return f"学术检索源「{adapter_name}」仅支持英文检索词，禁止混入中文"
    depth = 0
    in_quote = False
    for ch in text:
        if ch == '"':
            in_quote = not in_quote
        elif not in_quote:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth < 0:
                    return "检索词圆括号不匹配"
    if in_quote:
        return "检索词双引号未闭合"
    if depth != 0:
        return "检索词圆括号未闭合"
    if _LEADING_OP_RE.search(text) or _TRAILING_OP_RE.search(text):
        return "检索词不能以逻辑运算符开头或结尾"
    if adapter_name == "tavily_search":
        neg_count = len(_NEG_TERM_RE.findall(text))
        if neg_count > 3:
            return f"Tavily 排除项过多（{neg_count} > 3），请精简或交由领域排除词兜底"
        clause_count = len(_BOOL_OP_RE.findall(text)) + 1
        if clause_count > 4:
            return f"Tavily 布尔子句过多（{clause_count} > 4），请保持精炼"
    return None


def _extract_anchor_tokens(text: str) -> set[str]:
    cleaned = _NEG_TERM_RE.sub(" ", text or "")
    tokens = set()
    for raw in _TOKEN_RE.findall(cleaned):
        low = raw.casefold()
        if low not in _ANCHOR_STOP and len(low) >= 2:
            tokens.add(low)
    return tokens


def check_anchor_preservation(
    old_query: str,
    new_query: str,
    *,
    domain_anchors: tuple[str, ...] | list[str] = (),
) -> bool:
    """校验改写后的检索词至少保留 1 个核心主题锚点，防止跑偏。"""
    new_low = (new_query or "").casefold()
    new_tokens = _extract_anchor_tokens(new_query)
    if not new_tokens:
        return False
    anchors = _extract_anchor_tokens(old_query)
    for item in domain_anchors:
        anchors.update(_extract_anchor_tokens(item))
    if not anchors:
        return True
    if anchors & new_tokens:
        return True
    # 兼容中文短语或复合词子串保留。
    return any(len(tok) >= 3 and tok in new_low for tok in anchors)


def rewrite_query(adapter: str, url: str, new_query: str) -> str:
    """校验并原地重写检索词，完整保留原 URL 的全部伴随参数。"""
    adapter_name = (adapter or "rss").strip()
    err = validate_query(adapter_name, new_query)
    if err:
        raise WorkspaceError(err, 422)
    cleaned = new_query.strip()
    spec = extract_query(adapter_name, url)
    raw = (url or "").strip()
    parts = urlsplit(raw)

    if not raw or not parts.scheme or not parts.netloc:
        if adapter_name in PROVIDERS:
            provider = PROVIDERS[adapter_name]
            built = provider.endpoint + "?" + urlencode((*provider.parameters, (provider.query_field, cleaned)))
            return public_url(built)
        base, defaults = _DEFAULT_BASES[adapter_name]
        built = base + "?" + urlencode((*defaults, (spec.param_name, cleaned)))
        return public_url(built)

    pairs = parse_qsl(parts.query, keep_blank_values=True)
    replaced = False
    updated_pairs: list[tuple[str, str]] = []
    for k, v in pairs:
        if k == spec.param_name and not replaced:
            updated_pairs.append((k, cleaned))
            replaced = True
        else:
            updated_pairs.append((k, v))
    if not replaced:
        updated_pairs.append((spec.param_name, cleaned))

    rebuilt = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(updated_pairs), parts.fragment))
    return public_url(rebuilt)
