"""统一知识包与目录加载器：支持大类、身份模板、领域与知识源三层热插拔。

数据分层：
- 内置底座层：backend/mica/packs/catalog.d/*.toml
- 官方样板包层：backend/mica/packs/catalog.d/packs/*.toml
- 用户扩展包层：<工作区根>/catalog.d/*.toml（热重载、坏文件跳过）

新增任何垂直领域、身份模板或扩展大类只需放置一个声明式 .toml 包，公共代码零修改。
"""

from __future__ import annotations

import logging
import threading
import re
import tomllib
import unicodedata
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from mica.knowledge.adapters import registered_adapter_names
from mica.knowledge.domain_policy import merge_policy_dicts, normalize_domain_policy
from mica.knowledge.licensed_sources import PROVIDERS
from mica.knowledge.web_list import normalize_web_list
from mica.knowledge.workspace import WorkspaceError

MAX_SOURCE_CANDIDATES = 30

log = logging.getLogger("mica.catalog")

BUILTIN_DIR = Path(__file__).parent / "catalog.d"

# 内置展示大类：顺序即前端分组顺序；扩展包可通过 [[category]] 追加新大类。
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

_ID_RE = re.compile(r"^[a-z0-9_]+$")
_SOURCE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_ROLE_DEPTHS = ("overview", "practical", "expert")
_ROLE_EVIDENCE = ("any", "primary", "measurement")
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
_CJK_SPACE_RE = re.compile(r"(?<=[\u3400-\u9fff])\s+|\s+(?=[\u3400-\u9fff])")


def _adapters() -> tuple[str, ...]:
    return registered_adapter_names()


def _normalize_domain(value: str) -> str:
    collapsed = " ".join(unicodedata.normalize("NFKC", value).casefold().split())
    return _CJK_SPACE_RE.sub("", collapsed)


def _user_catalog_dir(root: Any) -> Path | None:
    """工作区根 -> 用户目录层路径（root 是 runtime.sqlite 所在目录）。"""
    try:
        path = Path(root) if not isinstance(root, Path) else root
        if path.suffix == ".sqlite":
            path = path.parent
        return path / "catalog.d"
    except (TypeError, ValueError):
        return None


def _db_workspace_root(db: Any) -> Path | None:
    try:
        for row in db.execute("PRAGMA database_list").fetchall():
            if row[1] == "main" and row[2]:
                return Path(str(row[2])).parent
    except Exception:  # noqa: BLE001
        return None
    return None


def _iter_toml_files(base: Path | None) -> list[Path]:
    """确定性枚举 .toml 文件：根层底座优先，其次 packs/ 子目录扩展包。"""
    if base is None or not base.is_dir():
        return []
    files = sorted(base.glob("*.toml"))
    packs_dir = base / "packs"
    if packs_dir.is_dir():
        files.extend(sorted(packs_dir.glob("*.toml")))
    return files


def _validate_source(domain_id: str, raw: Any, errors: list[str], layer: str = "builtin") -> dict[str, Any] | None:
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
    if layer == "user":
        from mica.knowledge.sources import public_url

        try:
            public_url(url)
        except WorkspaceError as exc:
            errors.append(f"{domain_id}/{sid}: {exc}")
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
    sparse = data.get("name") in (None, "")
    missing = [f for f in DOMAIN_REQUIRED if data.get(f) in (None, "", [])]
    if missing and not (sparse and set(missing) <= {"name", "aliases"}):
        errors.append(f"{did}: 缺少必填字段 {','.join(missing)}")
        return None
    name = str(data.get("name") or "")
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
    if isinstance(data.get("policy"), dict) and data["policy"]:
        domain["policy"] = dict(data["policy"])
    seen_ids: set[str] = set()
    for raw in data.get("sources") or []:
        src = _validate_source(did, raw, errors, layer)
        if src is None:
            continue
        if src["id"] in seen_ids:
            errors.append(f"{did}: 源 id 重复 {src['id']}")
            continue
        seen_ids.add(src["id"])
        domain["sources"].append(src)
    return domain


def _parse_category(data: Any, errors: list[str]) -> dict[str, str] | None:
    if not isinstance(data, dict):
        errors.append("大类条目必须是表")
        return None
    cid = str(data.get("id") or "")
    label = str(data.get("label") or "").strip()
    if not _ID_RE.match(cid) or not label:
        errors.append(f"大类条目缺少合法 id 或 label: {cid!r}")
        return None
    return {"id": cid, "label": label}


def _parse_role(data: Any, errors: list[str]) -> dict[str, Any] | None:
    if not isinstance(data, dict):
        errors.append("身份模板条目必须是表")
        return None
    rid = str(data.get("id") or "")
    if not _SOURCE_ID_RE.match(rid):
        errors.append(f"身份模板 id 非法: {rid!r}")
        return None
    if data.get("enabled") is False:
        return {"id": rid, "enabled": False}
    occupation = str(data.get("occupation") or "").strip()
    goal = str(data.get("goal") or "").strip()
    focus = str(data.get("focus") or "").strip()
    if not occupation or not goal or not focus:
        errors.append(f"role/{rid}: 缺少 occupation / goal / focus")
        return None
    depth = str(data.get("depth") or "practical")
    if depth not in _ROLE_DEPTHS:
        errors.append(f"role/{rid}: depth 必须是 {'/'.join(_ROLE_DEPTHS)}")
        return None
    evidence = str(data.get("evidence") or "any")
    if evidence not in _ROLE_EVIDENCE:
        errors.append(f"role/{rid}: evidence 必须是 {'/'.join(_ROLE_EVIDENCE)}")
        return None
    raw_topics = data.get("topics") or []
    topics: list[list[str]] = []
    if isinstance(raw_topics, list):
        for item in raw_topics:
            if isinstance(item, str) and item.strip():
                topics.append([item.strip(), item.strip()])
            elif isinstance(item, list) and len(item) >= 2 and str(item[0]).strip():
                topics.append([str(item[0]).strip(), str(item[1]).strip()])
    if not topics:
        errors.append(f"role/{rid}: topics 至少需要一个领域")
        return None
    return {
        "id": rid,
        "occupation": occupation,
        "shortName": str(data.get("short_name") or data.get("shortName") or occupation).strip(),
        "goal": goal,
        "depth": depth,
        "topics": topics,
        "focus": focus,
        "terms": [str(t).strip() for t in (data.get("terms") or []) if str(t).strip()],
        "avoidTerms": [str(t).strip() for t in (data.get("avoid_terms") or data.get("avoidTerms") or []) if str(t).strip()],
        "evidence": evidence,
        "enabled": True,
    }


def _parse_pack_meta(path: Path, data: dict[str, Any]) -> dict[str, Any]:
    raw = data.get("pack") if isinstance(data.get("pack"), dict) else {}
    return {
        "id": str(raw.get("id") or path.stem).strip(),
        "name": str(raw.get("name") or path.stem).strip(),
        "version": str(raw.get("version") or "1.0.0").strip(),
        "author": str(raw.get("author") or "").strip(),
        "license": str(raw.get("license") or "CC-BY-4.0").strip(),
        "description": str(raw.get("description") or "").strip(),
        "tags": [str(t) for t in (raw.get("tags") or []) if str(t).strip()],
        "filename": path.name,
    }


def _parse_file(path: Path, errors: list[str], layer: str = "builtin") -> tuple[dict[str, Any], bool]:
    empty = {"pack": _parse_pack_meta(path, {}), "categories": [], "roles": [], "domains": []}
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        errors.append(f"{path.name}: 解析失败 {exc}")
        return empty, True

    raw_domains = data.get("domain")
    raw_roles = data.get("role")
    raw_categories = data.get("category")
    has_domains = isinstance(raw_domains, list) and bool(raw_domains)
    has_roles = isinstance(raw_roles, list) and bool(raw_roles)
    has_categories = isinstance(raw_categories, list) and bool(raw_categories)
    if not (has_domains or has_roles or has_categories):
        errors.append(f"{path.name}: 缺少 [[domain]]、[[role]] 或 [[category]] 配置段")
        return empty, True

    categories: list[dict[str, str]] = []
    if has_categories:
        for raw in raw_categories:
            cat = _parse_category(raw, errors)
            if cat is not None:
                categories.append(cat)

    roles: list[dict[str, Any]] = []
    seen_roles: set[str] = set()
    if has_roles:
        for raw in raw_roles:
            role = _parse_role(raw, errors)
            if role is None:
                continue
            if role["id"] in seen_roles:
                errors.append(f"{path.name}: 同文件内身份 id 重复 {role['id']}，已跳过后者")
                continue
            seen_roles.add(role["id"])
            roles.append(role)

    domains: list[dict[str, Any]] = []
    seen_in_file: set[str] = set()
    if has_domains:
        for raw in raw_domains:
            domain = _parse_domain(raw, errors, layer)
            if domain is None:
                continue
            if domain["id"] in seen_in_file:
                errors.append(f"{path.name}: 同文件内领域 id 重复 {domain['id']}，已跳过后者")
                continue
            seen_in_file.add(domain["id"])
            domain["_file"] = path.name
            domains.append(domain)

    return {
        "pack": _parse_pack_meta(path, data),
        "categories": categories,
        "roles": roles,
        "domains": domains,
    }, False


def _merge_bundle(layers: list[tuple[str, list[dict[str, Any]]]]) -> tuple[dict[str, Any], list[str]]:
    """按层与文件名顺序合并大类、身份模板与领域：
    - 稀疏领域片段无论同层还是跨层均对 aliases/keywords/exclude_keywords 去重追加；
    - 非稀疏完整条目按非空字段覆盖；
    - 同 source.id 整体替换，新 source.id 追加。
    """
    problems: list[str] = []

    # 1. Categories
    cat_map: dict[str, dict[str, str]] = {c["id"]: dict(c) for c in CATEGORIES}
    cat_order: list[str] = [c["id"] for c in CATEGORIES]
    for _layer_name, files in layers:
        for parsed in files:
            for cat in parsed["categories"]:
                if cat["id"] not in cat_map:
                    cat_order.append(cat["id"])
                cat_map[cat["id"]] = dict(cat)
    categories = [cat_map[cid] for cid in cat_order]
    valid_cat_ids = set(cat_map)

    # 2. Roles
    role_order: list[str] = []
    role_map: dict[str, dict[str, Any]] = {}
    for _layer_name, files in layers:
        for parsed in files:
            for role in parsed["roles"]:
                rid = role["id"]
                if rid not in role_map:
                    role_order.append(rid)
                role_map[rid] = dict(role)
    roles = [role_map[rid] for rid in role_order if role_map[rid].get("enabled") is not False]

    # 3. Domains
    order: list[str] = []
    merged: dict[str, dict[str, Any]] = {}
    for layer_name, files in layers:
        for parsed in files:
            for domain in parsed["domains"]:
                did = domain["id"]
                existing = merged.get(did)
                if existing is None:
                    if domain.get("sparse"):
                        problems.append(f"稀疏领域片段没有可合并的既有领域: {did}，已跳过")
                        continue
                    if not domain.get("parent") or domain["parent"] not in valid_cat_ids:
                        if domain.get("parent"):
                            problems.append(f"领域 {did} 的 parent={domain['parent']!r} 未知，已归入默认大类 cs_ai")
                        domain["parent"] = "cs_ai"
                    domain["_layer"] = layer_name
                    merged[did] = domain
                    order.append(did)
                    continue
                if not domain.get("sparse"):
                    for field in DOMAIN_SCALARS:
                        if domain.get(field):
                            if field == "parent" and domain[field] not in valid_cat_ids:
                                problems.append(f"领域 {did} 的 parent={domain[field]!r} 未知，已忽略")
                                continue
                            existing[field] = domain[field]
                for field in DOMAIN_LIST_FIELDS:
                    if field in domain and domain[field]:
                        if domain.get("sparse"):
                            existing[field] = list(dict.fromkeys([*existing[field], *domain[field]]))
                        else:
                            existing[field] = domain[field]
                if "enabled" in domain:
                    existing["enabled"] = domain["enabled"]
                if isinstance(domain.get("policy"), dict) and domain["policy"]:
                    existing["policy"] = merge_policy_dicts(
                        existing.get("policy") or {}, domain["policy"], explicit_override=False,
                    )
                by_id = {s["id"]: s for s in existing["sources"]}
                for src in domain["sources"]:
                    by_id[src["id"]] = src
                existing["sources"] = list(by_id.values())
                existing["_layer"] = layer_name

    domains_out: list[dict[str, Any]] = []
    for did in order:
        domain = merged[did]
        domain.pop("_file", None)
        if domain.get("enabled") is False:
            continue
        domain["sources"] = [s for s in domain["sources"] if s.get("enabled") is not False]
        if not domain["aliases"] and not domain.get("name"):
            continue
        domains_out.append(domain)

    # Resolve role topic fallback labels against loaded domains
    domain_names = {d["id"]: d["name"] for d in domains_out}
    for role in roles:
        resolved_topics: list[list[str]] = []
        for pair in role.get("topics") or []:
            tid = pair[0]
            fallback = domain_names.get(tid) or pair[1]
            resolved_topics.append([tid, fallback])
        role["topics"] = resolved_topics

    return {"categories": categories, "roles": roles, "domains": domains_out}, problems


_CACHE_LOCK = threading.RLock()
_CACHE_BY_DIR: dict[str | None, tuple[tuple, dict[str, Any]]] = {}
_LAST_USER_DIR: Path | None = None


def clear_catalog_cache() -> None:
    global _LAST_USER_DIR
    with _CACHE_LOCK:
        _CACHE_BY_DIR.clear()
        _POLICY_BASELINE_CACHE.clear()
        _LAST_USER_DIR = None


def _dir_signature(dirs: list[Path | None]) -> tuple:
    sig: list[tuple[str, int]] = []
    for d in dirs:
        for f in _iter_toml_files(d):
            try:
                sig.append((str(f), f.stat().st_mtime_ns))
            except OSError:
                continue
    return tuple(sig)


def load_catalog_bundle(user_dir: Path | None = None) -> dict[str, Any]:
    """加载并合并内置底座、官方样板包与用户扩展包（mtime 变化自动重载，线程安全分目录缓存）。"""
    global _LAST_USER_DIR
    key = _dir_signature([BUILTIN_DIR, user_dir])
    user_key = str(user_dir) if user_dir else None
    with _CACHE_LOCK:
        if user_dir is not None:
            _LAST_USER_DIR = user_dir
        cached = _CACHE_BY_DIR.get(user_key)
        if cached is not None and cached[0] == key:
            return cached[1]

    layers: list[tuple[str, list[dict[str, Any]]]] = []
    for layer, path in (("builtin", BUILTIN_DIR), ("user", user_dir)):
        files = _iter_toml_files(path)
        if not files:
            continue
        parsed_files: list[dict[str, Any]] = []
        for f in files:
            errors: list[str] = []
            parsed, file_skipped = _parse_file(f, errors, layer=layer)
            if errors:
                level = logging.ERROR if layer == "builtin" else logging.WARNING
                action = "已跳过整个文件" if file_skipped else "已跳过其中的非法条目"
                for e in errors:
                    log.log(level, "目录文件 %s（%s 层）%s: %s", f.name, layer, action, e)
            if not file_skipped:
                parsed_files.append(parsed)
        layers.append((layer, parsed_files))

    bundle, problems = _merge_bundle(layers)
    for p in problems:
        log.warning("%s", p)
    if not bundle["domains"]:
        log.error("内置目录为空：catalog.d 加载失败或缺失")
    with _CACHE_LOCK:
        _CACHE_BY_DIR[user_key] = (key, bundle)
        if len(_CACHE_BY_DIR) > 16:
            oldest = next(k for k in _CACHE_BY_DIR if k != user_key and k is not None)
            _CACHE_BY_DIR.pop(oldest, None)
    return bundle


def load_catalog(user_dir: Path | None = None) -> list[dict[str, Any]]:
    """返回合并后的领域列表（含内置底座、官方扩展包与用户扩展包）。"""
    return load_catalog_bundle(user_dir)["domains"]


def list_catalog_roles(user_dir: Path | None = None) -> list[dict[str, Any]]:
    """返回合并后的预设身份模板列表（零硬编码，随扩展包动态增长）。"""
    return [
        {k: v for k, v in role.items() if k != "enabled"}
        for role in load_catalog_bundle(user_dir)["roles"]
    ]


def inspect_user_catalog_files(user_dir: Path | None) -> list[dict[str, Any]]:
    """列出用户层 catalog.d/*.toml 的解析状态、元数据、告警与别名重叠提示。"""
    if user_dir is None or not user_dir.is_dir():
        return []
    builtin_bundle = load_catalog_bundle(None)["domains"]
    domain_name_by_id = {d["id"]: d["name"] for d in builtin_bundle}
    builtin_aliases: dict[str, str] = {}
    for d in builtin_bundle:
        for term in (d["id"], d["name"], *d["aliases"]):
            builtin_aliases[_normalize_domain(term)] = d["name"]

    out: list[dict[str, Any]] = []
    for f in sorted(user_dir.glob("*.toml")):
        errors: list[str] = []
        warnings: list[str] = []
        parsed, skipped = _parse_file(f, errors, layer="user")
        for d in parsed["domains"]:
            if not d.get("sparse"):
                for term in d.get("aliases") or []:
                    owner = builtin_aliases.get(_normalize_domain(term))
                    if owner and owner != d.get("name"):
                        warnings.append(f"别名「{term}」与内置主题「{owner}」重叠，匹配时将优先归属本包")
        meta = parsed["pack"]
        out.append({
            "filename": f.name,
            "pack_id": meta["id"],
            "name": meta["name"],
            "version": meta["version"],
            "author": meta["author"],
            "description": meta["description"],
            "source": "user",
            "removable": True,
            "ok": not skipped and bool(parsed["domains"] or parsed["roles"] or parsed["categories"]),
            "domain_count": len(parsed["domains"]),
            "role_count": len(parsed["roles"]),
            "source_count": sum(len(d.get("sources") or []) for d in parsed["domains"]),
            "domain_names": [d["name"] or domain_name_by_id.get(d["id"], d["id"]) for d in parsed["domains"]],
            "role_names": [r.get("occupation") or r["id"] for r in parsed["roles"] if r.get("enabled") is not False],
            "errors": errors,
            "warnings": warnings,
        })
    return out


def inspect_builtin_packs() -> list[dict[str, Any]]:
    """列出内置官方扩展包（catalog.d/packs/*.toml）的元数据与摘要，随目录文件自动发现。"""
    packs_dir = BUILTIN_DIR / "packs"
    if not packs_dir.is_dir():
        return []
    domain_name_by_id = {d["id"]: d["name"] for d in load_catalog_bundle(None)["domains"]}
    out: list[dict[str, Any]] = []
    for f in sorted(packs_dir.glob("*.toml")):
        errors: list[str] = []
        parsed, skipped = _parse_file(f, errors, layer="builtin")
        meta = parsed["pack"]
        out.append({
            "filename": f.name,
            "pack_id": meta["id"],
            "name": meta["name"],
            "version": meta["version"],
            "author": meta["author"],
            "description": meta["description"],
            "source": "builtin",
            "removable": False,
            "ok": not skipped and bool(parsed["domains"] or parsed["roles"] or parsed["categories"]),
            "domain_count": len(parsed["domains"]),
            "role_count": len(parsed["roles"]),
            "source_count": sum(len(d.get("sources") or []) for d in parsed["domains"]),
            "domain_names": [d["name"] or domain_name_by_id.get(d["id"], d["id"]) for d in parsed["domains"]],
            "role_names": [r.get("occupation") or r["id"] for r in parsed["roles"] if r.get("enabled") is not False],
            "errors": errors,
            "warnings": [],
        })
    return out


def _source_order(source: dict[str, Any]) -> tuple[bool, int, bool]:
    return (
        bool(source.get("key_provider")),
        _TIER_RANK[source["tier"]],
        source["kind"] not in VENUE_KINDS,
    )


def list_catalog_domains(user_dir: Path | None = None) -> list[dict[str, Any]]:
    """返回分组概要；目录候选不会自动授权或启动采集。"""
    bundle = load_catalog_bundle(user_dir)
    cat_labels = {c["id"]: c["label"] for c in bundle["categories"]}
    out: list[dict[str, Any]] = []
    for d in bundle["domains"]:
        parent = d.get("parent") or "cs_ai"
        label = cat_labels.get(parent, "其他领域")
        sources = sorted(d["sources"], key=_source_order)
        public_sources = [s for s in sources if not s.get("key_provider")]
        out.append({
            "id": d["id"],
            "name": d["name"],
            "parent": parent,
            "parent_label": label,
            "group": parent,
            "group_label": label,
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


def _match_catalog_entry(user_domain: str, domains: list[dict[str, Any]]) -> dict[str, Any] | None:
    target = _normalize_domain(user_domain)
    # 别名重叠时，用户层扩展包优先于内置层命中。
    ordered = sorted(domains, key=lambda d: d.get("_layer") != "user")
    return next((cat for cat in ordered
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
    urls = {row[0] for row in db.execute("SELECT url FROM feed_sources")}
    key_status = getattr(settings, "search_key_configured", None) if settings is not None else None
    return match_catalog_for_domains(
        domains, existing_urls=urls,
        user_dir=_user_catalog_dir(_db_workspace_root(db)), key_status=key_status)


def find_catalog_source_by_url(db: Any, url: str) -> dict[str, Any] | None:
    """按 URL 从内置与扩展目录反查源元数据，供删除/撤回恢复时补全。"""
    for cat in load_catalog(_user_catalog_dir(_db_workspace_root(db))):
        for src in cat["sources"]:
            if src["url"] == url:
                return {**src, "domain": cat["name"], "keywords": list(src.get("filter_keywords") or []),
                        "selected": True, "origin": "builtin_catalog", "source_kind": src.get("kind")}
    return None


_POLICY_BASELINE_CACHE: dict[int, tuple[dict[str, Any], dict[str, dict[str, Any]]]] = {}  # 持有 bundle 引用防止 id 复用命中陈旧索引


def domain_policy_baseline(domain: str | None, *, workspace_root: Any = None) -> dict[str, Any]:
    """按领域名/ID/别名从目录与扩展包读取 [domain.policy] 只读基线（Layer 1，O(1) 缓存命中）。"""
    norm = _normalize_domain(str(domain or ""))
    if not norm:
        return {}
    with _CACHE_LOCK:
        user_dir = _user_catalog_dir(workspace_root) if workspace_root is not None else _LAST_USER_DIR
    bundle = load_catalog_bundle(user_dir=user_dir)
    sig = id(bundle)
    with _CACHE_LOCK:
        entry = _POLICY_BASELINE_CACHE.get(sig)
    index = entry[1] if entry is not None and entry[0] is bundle else None
    if index is None:
        index = {}
        for dom in bundle.get("domains") or ():
            raw_pol = dom.get("policy")
            if not isinstance(raw_pol, dict) or not raw_pol:
                continue
            normalized = normalize_domain_policy(raw_pol)
            scoped = {k: normalized[k] for k in raw_pol if k in normalized}
            for cand in (dom.get("id", ""), dom.get("name", ""), *(dom.get("aliases") or ())):
                ck = _normalize_domain(str(cand))
                if ck:
                    index[ck] = scoped
        with _CACHE_LOCK:
            if len(_POLICY_BASELINE_CACHE) > 16:
                _POLICY_BASELINE_CACHE.clear()
            _POLICY_BASELINE_CACHE[sig] = (bundle, index)
    hit = index.get(norm)
    return dict(hit) if hit else {}
