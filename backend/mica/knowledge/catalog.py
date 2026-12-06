"""内置知识源目录：数据层（catalog.d/*.toml）+ 加载器。

在确立人物画像后零 Token 成本即可展开对应领域的公开知识源与关注关键词，
无需每次强制消耗大模型；大模型推荐作为按需增强通道保留。

目录数据不在本模块硬编码：
- 内置层：backend/mica/knowledge/catalog.d/*.toml（随包分发，CI 强校验）
- 用户层：<工作区根>/catalog.d/*.toml（加领域/补源/覆盖/停用，坏文件跳过）
合并语义见 docs/mica_catalog_design.md §6；密钥只允许按 provider 名引用
（key_provider），密钥值永不进入目录数据，实际读取走 SettingsStore。
"""

from __future__ import annotations

import logging
import re
import tomllib
import unicodedata
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from .discovery_limits import read_stage_limits
from .licensed_sources import PROVIDERS
from .web_list import normalize_web_list
from .workspace import WorkspaceError

MAX_SOURCE_CANDIDATES = 30

log = logging.getLogger("mica.catalog")

BUILTIN_DIR = Path(__file__).parent / "catalog.d"

# 展示大类：顺序即前端分组顺序；领域通过 parent 字段归入大类。
CATEGORIES: list[dict[str, str]] = [
    {"id": "cs_ai", "label": "计算机与人工智能"},
    {"id": "hardware", "label": "电子与硬件"},
    {"id": "natural", "label": "自然科学与数学"},
    {"id": "life", "label": "生命科学与健康"},
    {"id": "engineering", "label": "工程与制造"},
    {"id": "econ", "label": "经济、金融与管理"},
    {"id": "law", "label": "法律、政策与社会"},
    {"id": "humanities", "label": "人文、设计与公共议题"},
]
_CATEGORY_LABELS = {c["id"]: c["label"] for c in CATEGORIES}

_ID_RE = re.compile(r"^[a-z0-9_]+$")
_SOURCE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
DOMAIN_REQUIRED = ("id", "name", "aliases")
DOMAIN_LIST_FIELDS = ("aliases", "keywords", "exclude_keywords")
DOMAIN_SCALARS = ("name", "description", "parent")
SOURCE_REQUIRED = ("id", "title", "url", "adapter", "interval_hours", "kind", "tier", "reason")
KINDS = ("topic", "journal_toc", "preprint", "proceedings", "working_paper",
         "standard", "release", "news", "blog", "search")
VENUE_KINDS = frozenset(("journal_toc", "proceedings"))
TIERS = ("primary", "authority", "official", "vendor", "search")
_TIER_RANK = {tier: idx for idx, tier in enumerate(TIERS)}
# 源可引用的密钥提供方；与 knowledge.search_providers.OPTIONS 保持一致（测试同步校验）。
KEY_PROVIDERS = ("tavily", "brave", "searxng")
_BIOMED_DOMAIN_RE = re.compile(
    r"医|临床|病|药|肿瘤|生物|基因|细胞|免疫|神经|解剖|病理|"
    r"(?<![a-z0-9])(?:clinical|medical|medicine|biomed|bio|oncology|neuro|pharma|genomic)(?![a-z0-9])",
    re.I,
)


def _adapters() -> tuple[str, ...]:
    try:
        from .sources import ADAPTERS
        return tuple(ADAPTERS)
    except Exception:  # pragma: no cover - 仅在依赖缺失时降级
        return ("rss", "web", "academic_arxiv", "openalex", "pubmed_eutils", "git_releases", "tavily_search")


def _user_catalog_dir(root: Any) -> Path | None:
    """工作区根 -> 用户目录层路径（root 是 runtime.sqlite 所在目录）。"""
    try:
        path = Path(root) if not isinstance(root, Path) else root
        if path.suffix == ".sqlite":  # 允许直接传 db 文件
            path = path.parent
        return path / "catalog.d"
    except (TypeError, ValueError):
        return None


def _db_workspace_root(db: Any) -> Path | None:
    try:
        for row in db.execute("PRAGMA database_list").fetchall():
            if row[1] == "main" and row[2]:
                return Path(str(row[2])).parent
    except Exception:  # noqa: BLE001 - 目录推导失败按无用户层处理
        return None
    return None


def _validate_source(domain_id: str, raw: Any, errors: list[str]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        errors.append(f"{domain_id}: 源条目必须是表")
        return None
    missing = [f for f in SOURCE_REQUIRED if raw.get(f) in (None, "")]
    if missing:
        errors.append(f"{domain_id}/{raw.get('id', '?')}: 缺少必填字段 {','.join(missing)}")
        return None
    sid = str(raw["id"])
    if not _SOURCE_ID_RE.match(sid):
        errors.append(f"{domain_id}/{sid}: 源 id 只允许小写字母、数字、连字符与下划线")
        return None
    url = str(raw["url"])
    if not url.startswith(("http://", "https://")):
        errors.append(f"{domain_id}/{sid}: url 必须是 http(s)")
        return None
    if str(raw["adapter"]) not in _adapters():
        errors.append(f"{domain_id}/{sid}: 不支持的适配器 {raw['adapter']}")
        return None
    if raw["adapter"] in PROVIDERS:
        errors.append(f"{domain_id}/{sid}: 授权数据库请通过专业数据库设置登记")
        return None
    interval = raw["interval_hours"]
    if type(interval) is not int or not 1 <= interval <= 720:
        errors.append(f"{domain_id}/{sid}: interval_hours 须为 1-720 的整数")
        return None
    if str(raw["kind"]) not in KINDS:
        errors.append(f"{domain_id}/{sid}: kind 必须是 {'/'.join(KINDS)}")
        return None
    if str(raw["tier"]) not in TIERS:
        errors.append(f"{domain_id}/{sid}: tier 必须是 {'/'.join(TIERS)}")
        return None
    key_provider = str(raw.get("key_provider") or "")
    if key_provider and key_provider not in KEY_PROVIDERS:
        errors.append(f"{domain_id}/{sid}: key_provider 必须是 {'/'.join(KEY_PROVIDERS)}")
        return None
    out: dict[str, Any] = {
        k: raw[k] for k in ("id", "title", "url", "adapter", "interval_hours", "kind", "tier", "reason")
    }
    try:
        web_list = normalize_web_list(raw.get("web_list"), out["adapter"])
    except WorkspaceError as exc:
        errors.append(f"{domain_id}/{sid}: {exc}")
        return None
    if web_list is not None:
        out["web_list"] = web_list
    if isinstance(raw.get("tags"), list) and raw["tags"]:
        out["tags"] = [str(k) for k in raw["tags"]]
    if isinstance(raw.get("filter_keywords"), list) and raw["filter_keywords"]:
        out["filter_keywords"] = [str(k) for k in raw["filter_keywords"]]
    elif isinstance(raw.get("keywords"), list) and raw["keywords"]:
        # 兼容旧用户层配置中的 keywords 过滤写法；内置目录已全部迁移至 tags，不再误做标题截杀。
        out["filter_keywords"] = [str(k) for k in raw["keywords"]]
    if key_provider:
        out["key_provider"] = key_provider
    if raw.get("enabled") is False:
        out["enabled"] = False
    return out


def _parse_domain(data: Any, errors: list[str], layer: str = "builtin") -> dict[str, Any] | None:
    if not isinstance(data, dict):
        errors.append("领域条目必须是表")
        return None
    did = str(data.get("id") or "")
    if not _ID_RE.match(did):
        errors.append(f"领域 id 非法: {data.get('id', '?')!r}")
        return None
    # 允许稀疏片段（仅给 id + sources，name/aliases 留空由先加载文件或内置层提供）。
    sparse = data.get("name") in (None, "")
    missing = [f for f in DOMAIN_REQUIRED if data.get(f) in (None, "", [])]
    if missing and not (sparse and set(missing) <= {"name", "aliases"}):
        errors.append(f"{did}: 缺少必填字段 {','.join(missing)}")
        return None
    name = str(data.get("name") or "")
    # 别名去掉与 id/名称重复的项，避免误报别名冲突。
    aliases: list[str] = []
    seen_terms = {_normalize_domain(did), _normalize_domain(name)} if name else {_normalize_domain(did)}
    for alias in data.get("aliases") or []:
        text = str(alias)
        norm = _normalize_domain(text)
        if norm in seen_terms:
            continue
        seen_terms.add(norm)
        aliases.append(text)
    domain: dict[str, Any] = {
        "id": did,
        "name": name,
        "aliases": aliases,
        "keywords": [],
        "exclude_keywords": [],
        "description": str(data.get("description") or ""),
        "parent": str(data.get("parent") or ""),
        "sources": [],
    }
    if sparse:
        domain["sparse"] = True
    for field in ("keywords", "exclude_keywords"):
        if isinstance(data.get(field), list):
            domain[field] = [str(k) for k in data[field]]
    if "enabled" in data and isinstance(data["enabled"], bool):
        domain["enabled"] = data["enabled"]
    seen_ids: set[str] = set()
    for raw in data.get("sources") or []:
        src = _validate_source(did, raw, errors)
        if src is None:
            continue
        if src["id"] in seen_ids:
            errors.append(f"{did}: 源 id 重复 {src['id']}")
            continue
        seen_ids.add(src["id"])
        domain["sources"].append(src)
    return domain


def _parse_file(path: Path, errors: list[str], layer: str = "builtin") -> tuple[list[dict[str, Any]], bool]:
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        errors.append(f"{path.name}: 解析失败 {exc}")
        return [], True
    domains: list[dict[str, Any]] = []
    raw_domains = data.get("domain")
    if not isinstance(raw_domains, list) or not raw_domains:
        errors.append(f"{path.name}: 缺少 [[domain]] 表数组")
        return domains, True
    seen_in_file: set[str] = set()
    for raw in raw_domains:
        domain = _parse_domain(raw, errors, layer=layer)
        if domain is None:
            continue
        if domain["id"] in seen_in_file:
            errors.append(f"{path.name}: 同文件内领域 id 重复 {domain['id']}，已跳过后者")
            continue
        seen_in_file.add(domain["id"])
        domain["_file"] = path.name
        domains.append(domain)
    return domains, False


def _merge(layers: list[tuple[str, list[dict[str, Any]]]]) -> tuple[list[dict[str, Any]], list[str]]:
    """按层与文件名顺序合并领域：跨文件按 domain.id 合并；同层同字段后加载者覆盖，同 source.id 整体替换。"""
    problems: list[str] = []
    order: list[str] = []
    merged: dict[str, dict[str, Any]] = {}
    for layer_name, domains in layers:
        for domain in domains:
            did = domain["id"]
            existing = merged.get(did)
            if existing is None:
                if domain.get("sparse"):
                    problems.append(f"稀疏领域片段没有可合并的既有领域: {did}，已跳过")
                    continue
                if not domain.get("parent"):
                    domain["parent"] = "cs_ai"
                domain["_layer"] = layer_name
                merged[did] = domain
                order.append(did)
                continue
            # 跨文件或跨层合并：稀疏片段只追加/替换源与非空列表；完整条目按非空字段覆盖。
            if not domain.get("sparse"):
                for field in DOMAIN_SCALARS:
                    if domain.get(field):
                        existing[field] = domain[field]
            for field in DOMAIN_LIST_FIELDS:
                if field in domain and domain[field]:
                    if domain.get("sparse") and existing.get("_layer") == layer_name:
                        existing[field] = list(dict.fromkeys([*existing[field], *domain[field]]))
                    else:
                        existing[field] = domain[field]
            if "enabled" in domain:
                existing["enabled"] = domain["enabled"]
            by_id = {s["id"]: s for s in existing["sources"]}
            for src in domain["sources"]:
                by_id[src["id"]] = src  # 同 id 整体替换，新 id 追加
            existing["sources"] = list(by_id.values())
            existing["_layer"] = layer_name
    out: list[dict[str, Any]] = []
    for did in order:
        domain = merged[did]
        domain.pop("_layer", None)
        domain.pop("_file", None)
        if domain.get("enabled") is False:
            continue
        domain["sources"] = [s for s in domain["sources"] if s.get("enabled") is not False]
        if not domain["aliases"]:
            continue
        out.append(domain)
    return out, problems


_CACHE: dict[str, Any] = {"key": None, "domains": []}


def _dir_signature(dirs: list[Path | None]) -> tuple:
    sig: list[tuple[str, int]] = []
    for d in dirs:
        if d is None or not d.is_dir():
            continue
        for f in sorted(d.glob("*.toml")):
            try:
                sig.append((str(f), f.stat().st_mtime_ns))
            except OSError:
                continue
    return tuple(sig)


def load_catalog(user_dir: Path | None = None) -> list[dict[str, Any]]:
    """加载并合并内置层与用户层目录（mtime 变化自动重载）。"""
    key = _dir_signature([BUILTIN_DIR, user_dir])
    if _CACHE["key"] == key and _CACHE.get("user_dir") == (str(user_dir) if user_dir else None):
        return _CACHE["domains"]
    layers: list[tuple[str, list[dict[str, Any]]]] = []
    for layer, path in (("builtin", BUILTIN_DIR), ("user", user_dir)):
        if path is None or not path.is_dir():
            continue
        domains: list[dict[str, Any]] = []
        for f in sorted(path.glob("*.toml")):
            errors: list[str] = []
            parsed, file_skipped = _parse_file(f, errors, layer=layer)
            if errors:
                level = logging.ERROR if layer == "builtin" else logging.WARNING
                action = "已跳过整个文件" if file_skipped else "已跳过其中的非法条目"
                for e in errors:
                    log.log(level, "目录文件 %s（%s 层）%s: %s", f.name, layer, action, e)
            domains.extend(parsed)
        layers.append((layer, domains))
    domains, problems = _merge(layers)
    for p in problems:
        log.warning("%s", p)
    if not domains:
        log.error("内置目录为空：catalog.d 加载失败或缺失")
    _CACHE["key"] = key
    _CACHE["user_dir"] = str(user_dir) if user_dir else None
    _CACHE["domains"] = domains
    return domains


def _source_order(source: dict[str, Any]) -> tuple[bool, int, bool]:
    return (
        bool(source.get("key_provider")),
        _TIER_RANK[source["tier"]],
        source["kind"] not in VENUE_KINDS,
    )


def list_catalog_domains(user_dir: Path | None = None) -> list[dict[str, Any]]:
    """返回分组概要；目录候选不会自动授权或启动采集。"""
    out: list[dict[str, Any]] = []
    for d in load_catalog(user_dir):
        parent = d.get("parent") or "cs_ai"
        label = _CATEGORY_LABELS.get(parent, "其他领域")
        sources = sorted(d["sources"], key=_source_order)
        public_sources = [s for s in sources if not s.get("key_provider")]
        out.append({
            "id": d["id"],
            "name": d["name"],
            "parent": parent,
            "parent_label": label,
            "group": parent,
            "group_label": label,  # 兼容旧字段名
            "description": d.get("description") or "",
            "aliases": list(d["aliases"]),
            "keywords": list(d["keywords"]),
            "source_count": len(sources),
            "public_source_count": len(public_sources),
            "primary_count": sum(1 for s in public_sources if s.get("tier") == "primary"),
            "authority_count": sum(1 for s in public_sources if s.get("tier") == "authority"),
            "official_count": sum(1 for s in public_sources if s.get("tier") == "official"),
            "preview_titles": [s["title"] for s in public_sources[:3]],
            "preview_sources": [
                {"title": s["title"], "tier": s.get("tier") or "official",
                 "kind": s.get("kind") or "blog", "adapter": s["adapter"]}
                for s in public_sources[:3]
            ],
        })
    return out


_CJK_SPACE_RE = re.compile(r"(?<=[\u3400-\u9fff])\s+|\s+(?=[\u3400-\u9fff])")


def _normalize_domain(value: str) -> str:
    collapsed = " ".join(unicodedata.normalize("NFKC", value).casefold().split())
    return _CJK_SPACE_RE.sub("", collapsed)


def _match_catalog_entry(user_domain: str, domains: list[dict[str, Any]]) -> dict[str, Any] | None:
    target = _normalize_domain(user_domain)
    # 只接受明确名称、ID 或别名；关键词不是领域身份，不做包含或模糊猜测。
    return next((cat for cat in domains
                 if target in {_normalize_domain(t) for t in [cat["id"], cat["name"], *cat["aliases"]]}), None)


def match_catalog_for_domains(
    domains: list[str], *, existing_urls: set[str] | None = None,
    source_limit: int | None = None, existing_source_count: int | None = None,
    user_dir: Path | None = None, key_status: Callable[[str], bool] | None = None
) -> dict[str, Any]:
    """本地匹配候选；不调用模型、搜索服务或采集器。"""
    clean_domains = list(dict.fromkeys(str(d).strip() for d in domains if str(d).strip()))
    catalog = load_catalog(user_dir)
    seen_urls = set(existing_urls or ())
    by_domain: list[list[dict[str, Any]]] = []
    preset_keywords: list[str] = []
    exclude_keywords: list[str] = []
    matched_ids: list[str] = []
    for user_dom in clean_domains:
        cat = _match_catalog_entry(user_dom, catalog)
        candidates: list[dict[str, Any]] = []
        if cat is not None:
            if cat["id"] not in matched_ids:
                matched_ids.append(cat["id"])
            for kw in cat["keywords"]:
                if kw not in preset_keywords:
                    preset_keywords.append(kw)
            for kw in cat["exclude_keywords"]:
                if kw not in exclude_keywords:
                    exclude_keywords.append(kw)
            for src in sorted(cat["sources"], key=_source_order):
                needs_key = bool(src.get("key_provider"))
                configured = key_status(src["key_provider"]) if needs_key and key_status else None
                is_vendor = src.get("tier") == "vendor"
                candidates.append({
                    **src,
                    "keywords": list(src.get("filter_keywords") or []),
                    "tags": list(src.get("tags") or []),
                    "domain": user_dom,
                    "selected": (not needs_key and not is_vendor) or configured is True,
                    "origin": "builtin_catalog",
                    "requires_search_key": needs_key,
                    "key_configured": configured,
                    "kind": "topic_search" if needs_key else "publisher_feed",
                    "source_kind": src.get("kind"),
                    "tier": src.get("tier"),
                    "provider": str(src["key_provider"]) if needs_key else (
                        "OpenAlex 索引" if src["adapter"] == "openalex" else "公开出版方"
                    ),
                    "reason": src["reason"] + (
                        f"；需要 {src['key_provider']} Key" + ("（已配置）" if configured else "（未配置，勾选前请先在设置里配置）")
                        if needs_key else ""
                    ),
                })
        else:
            # 未知领域：以 OpenAlex 全学科一手课题流为骨干（零 Key、支持中英文）；生物医学叠加 PubMed；ASCII 词叠加 arXiv。
            q = quote(user_dom, safe="")
            openalex_url = (
                "https://api.openalex.org/works?search=" + q
                + "&filter=is_paratext:false&sort=publication_date:desc&per-page=20"
            )
            candidates.append({
                "id": "openalex-topic",
                "title": f"OpenAlex 学术课题流「{user_dom}」",
                "url": openalex_url,
                "domain": user_dom,
                "adapter": "openalex",
                "interval_hours": 24,
                "keywords": [],
                "selected": True,
                "origin": "builtin_catalog",
                "kind": "publisher_feed",
                "source_kind": "topic",
                "tier": "primary",
                "provider": "OpenAlex",
                "requires_search_key": False,
                "reason": "未知领域的全学科一手学术骨干源（2.5亿+ 文献，覆盖期刊/会议/预印本，零 Key）。",
            })
            if _BIOMED_DOMAIN_RE.search(user_dom):
                pubmed_url = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed&term={q}"
                candidates.append({
                    "id": "pubmed-topic",
                    "title": f"PubMed 生物医学课题流「{user_dom}」",
                    "url": pubmed_url,
                    "domain": user_dom,
                    "adapter": "pubmed_eutils",
                    "interval_hours": 24,
                    "keywords": [],
                    "selected": True,
                    "origin": "builtin_catalog",
                    "kind": "publisher_feed",
                    "source_kind": "topic",
                    "tier": "primary",
                    "provider": "PubMed",
                    "requires_search_key": False,
                    "reason": "生物医学官方 E-utilities 检索流，覆盖临床与生命科学一手文献。",
                })
            if user_dom.isascii():
                arxiv_url = (
                    "https://export.arxiv.org/api/query?search_query=all:%22" + q
                    + "%22&sortBy=submittedDate&sortOrder=descending&max_results=20"
                )
                candidates.append({
                    "id": "arxiv-topic",
                    "title": f"arXiv 预印本检索「{user_dom}」",
                    "url": arxiv_url,
                    "domain": user_dom,
                    "adapter": "academic_arxiv",
                    "interval_hours": 24,
                    "keywords": [],
                    "selected": True,
                    "origin": "builtin_catalog",
                    "kind": "publisher_feed",
                    "source_kind": "topic",
                    "tier": "primary",
                    "provider": "arXiv",
                    "requires_search_key": False,
                    "reason": "英文理工课题预印本追踪，可在确认后调整检索表达式。",
                })
            google_url = f"https://news.google.com/rss/search?q={q}&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"
            if len(google_url) <= 2048:
                candidates.append({
                    "id": "google-news-topic",
                    "title": f"Google 新闻主题检索「{user_dom}」",
                    "url": google_url,
                    "domain": user_dom,
                    "adapter": "rss",
                    "interval_hours": 24,
                    "keywords": [],
                    "selected": False,
                    "origin": "builtin_catalog",
                    "kind": "topic_search",
                    "source_kind": "news",
                    "tier": "search",
                    "provider": "Google 新闻",
                    "requires_search_key": False,
                    "query_disclosure": f"授权采集后，检索词「{user_dom}」将发送给 Google 新闻。",
                    "reason": "Google 新闻聚合检索（新闻密度较低，默认不勾选，作为学术源的补充）。",
                })
            if user_dom not in preset_keywords:
                preset_keywords.append(user_dom)
        by_domain.append(candidates)

    # 轮询各主题候选；草案候选池与工作区登记容量分开计算。
    sources: list[dict[str, Any]] = []
    for index in range(max((len(items) for items in by_domain), default=0)):
        for items in by_domain:
            if index >= len(items):
                continue
            src = items[index]
            if src["url"] in seen_urls:
                continue
            seen_urls.add(src["url"])
            sources.append({"id": f"cat-candidate-{len(sources) + 1}", **src})
    sources.sort(key=lambda source: not source["selected"])
    candidate_limit = MAX_SOURCE_CANDIDATES
    source_count = existing_source_count if existing_source_count is not None else len(existing_urls or ())
    available_slots = max(0, source_limit - source_count) if source_limit is not None else None
    capacity = min(candidate_limit, available_slots) if available_slots is not None else candidate_limit
    return {"sources": sources[:capacity], "preset_keywords": preset_keywords,
            "exclude_keywords": exclude_keywords, "matched_catalog_ids": matched_ids,
            "candidate_count": len(sources), "omitted_source_count": max(0, len(sources) - capacity),
            "candidate_limit": candidate_limit, "source_limit": source_limit,
            "available_slots": available_slots,
            "omitted_by_candidate_limit": max(0, len(sources) - candidate_limit),
            "omitted_by_source_capacity": max(0, min(len(sources), candidate_limit) - capacity)}


def match_workspace_catalog(
    db: Any, domains: list[str], *, settings: Any = None
) -> dict[str, Any]:
    source_limit = read_stage_limits(db, "collection")["max_sources"]
    urls = {row[0] for row in db.execute("SELECT url FROM feed_sources")}
    key_status = getattr(settings, "search_key_configured", None) if settings is not None else None
    return match_catalog_for_domains(
        domains, existing_urls=urls, source_limit=source_limit,
        user_dir=_user_catalog_dir(_db_workspace_root(db)), key_status=key_status)


# 兼容导出：外部模块曾直接 import 这两个变量；指向内置层加载产物（仅作兼容，勿新增依赖）。
DOMAIN_CATALOG: list[dict[str, Any]] = load_catalog()
GENERAL_CATALOG: list[dict[str, Any]] = [d for d in DOMAIN_CATALOG if d.get("parent") == "humanities"]
