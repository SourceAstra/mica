"""知识包无状态编解码与安全校验（TOML ↔ Pack JSON ↔ OPML，零外部依赖）。"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from mica.knowledge.workspace import WorkspaceError

from . import catalog

PACK_SCHEMA_VERSION = 2
SUPPORTED_EXPORT_FORMATS = ("toml", "json", "opml")
MAX_PACK_BYTES = 512 * 1024

FORBIDDEN_KEYS = frozenset({
    "api_key",
    "secret",
    "token",
    "password",
    "private_constraints",
    "usage_events",
    "local_only",
})
_FORBIDDEN_CODE_RE = re.compile(
    r"(?:__import__\s*\(|os\.system\s*\(|subprocess\.(?:run|popen|call|check_output|check_call)\s*\(|(?<![a-z0-9_])(?:eval|exec)\s*\()",
    re.I,
)
_FORBIDDEN_TOML_SECRET_RE = re.compile(r"(?im)^\s*(?:api_key|secret|token|password)\s*=")
_SAFE_TOML_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}\.toml$")
_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(value: str, prefix: str = "pack", *, sep: str = "-") -> str:
    ascii_part = _SLUG_RE.sub(sep, (value or "").lower()).strip(sep)
    if ascii_part and ascii_part[0].isalnum():
        return ascii_part[:48]
    digest = hashlib.sha1((value or prefix).encode("utf-8")).hexdigest()[:8]
    return f"{prefix}{sep}{digest}"


def safe_pack_filename(pack_id_or_name: str) -> str:
    raw = Path(pack_id_or_name or "").name.strip()
    if raw.endswith(".toml") and _SAFE_TOML_NAME_RE.match(raw):
        return raw
    stem = slugify(raw.removesuffix(".toml"), "custom-pack", sep="-")
    filename = f"{stem}.toml"
    if not _SAFE_TOML_NAME_RE.match(filename):
        raise WorkspaceError("扩展包文件名不合法", 422)
    return filename


def assert_safe_text(text: str) -> None:
    if len(text.encode("utf-8")) > MAX_PACK_BYTES:
        raise WorkspaceError("知识包体积不能超过 512KB", 422)
    if _FORBIDDEN_CODE_RE.search(text):
        raise WorkspaceError("知识包包含禁止的可执行片段", 403)
    if _FORBIDDEN_TOML_SECRET_RE.search(text):
        raise WorkspaceError("知识包禁止包含明文密钥字段，请改用 key_provider 引用", 422)


def assert_no_forbidden_keys(pack: dict[str, Any], *, status_code: int = 500) -> None:
    leaked: set[str] = set()

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                key_low = str(k).strip().lower()
                if key_low in FORBIDDEN_KEYS:
                    leaked.add(key_low)
                _walk(v)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(pack)
    if leaked:
        raise WorkspaceError(f"配置包脱敏校验失败，存在敏感字段：{sorted(leaked)}", status_code)


def _toml_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _toml_list(values: list[str]) -> str:
    return "[" + ", ".join(_toml_str(str(v)) for v in values) + "]"


def _guess_parent(domain_name: str) -> str:
    if any(k in domain_name for k in ("股", "财", "金融", "经济", "宏观", "投资", "证券")):
        return "econ"
    if any(k in domain_name for k in ("法", "司法", "合规", "监管", "政策", "税")):
        return "law"
    if any(k in domain_name for k in ("AI", "算法", "软件", "系统", "安全", "代码", "模型")):
        return "cs_ai"
    if any(k in domain_name for k in ("芯片", "硬件", "半导体", "封装", "电路")):
        return "hardware"
    if any(k in domain_name for k in ("医", "药", "临床", "生物", "健康")):
        return "life"
    return "humanities"


def safe_interval_hours(raw: Any) -> int:
    if raw is None or raw == "":
        return 24
    if isinstance(raw, bool):
        raise WorkspaceError("interval_hours 须为 1-720 的整数", 422)
    try:
        val = int(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise WorkspaceError("interval_hours 须为 1-720 的整数", 422) from exc
    return max(1, min(720, val))


def render_pack_toml(
    pack: dict[str, Any],
    *,
    builtin_domains: list[dict[str, Any]] | None = None,
) -> str:
    """将脱敏知识包渲染为标准可分享的 .toml 扩展包（自动识别内置领域做稀疏追加）。"""
    meta = pack.get("pack") if isinstance(pack.get("pack"), dict) else {}
    pack_name = str(meta.get("name") or pack.get("name") or "mica-pack")
    pack_id = str(meta.get("id") or slugify(pack_name, "pack", sep="-"))
    version = str(meta.get("version") or "1.0.0")
    license_name = str(meta.get("license") or pack.get("license") or "CC-BY-4.0")
    description = str(meta.get("description") or pack.get("description") or "")

    lines = [
        f"# Mica 知识扩展包：{pack_name}",
        "# 用法：在 Mica「设置 → 配置包」中上传即可安装与订阅，也可直接分享给他人。",
        "",
        "[pack]",
        f"id = {_toml_str(pack_id)}",
        f"name = {_toml_str(pack_name)}",
        f"version = {_toml_str(version)}",
        f"license = {_toml_str(license_name)}",
    ]
    if meta.get("author"):
        lines.append(f"author = {_toml_str(str(meta['author']))}")
    if description:
        lines.append(f"description = {_toml_str(description)}")
    lines.append("")

    # Optional roles
    for role in pack.get("roles") or []:
        if not isinstance(role, dict) or not role.get("id"):
            continue
        topics = [t[0] if isinstance(t, list) and t else str(t) for t in (role.get("topics") or [])]
        lines.extend([
            "[[role]]",
            f"id = {_toml_str(str(role['id']))}",
            f"occupation = {_toml_str(str(role.get('occupation') or role['id']))}",
            f"short_name = {_toml_str(str(role.get('shortName') or role.get('short_name') or role.get('occupation') or role['id']))}",
            f"goal = {_toml_str(str(role.get('goal') or ''))}",
            f"depth = {_toml_str(str(role.get('depth') or 'practical'))}",
            f"topics = {_toml_list(topics)}",
            f"focus = {_toml_str(str(role.get('focus') or ''))}",
            f"terms = {_toml_list([str(x) for x in (role.get('terms') or [])])}",
            f"avoid_terms = {_toml_list([str(x) for x in (role.get('avoidTerms') or role.get('avoid_terms') or [])])}",
            f"evidence = {_toml_str(str(role.get('evidence') or 'any'))}",
            "",
        ])

    builtin_list = builtin_domains if builtin_domains is not None else catalog.load_catalog(None)
    by_domain: dict[str, list[dict[str, Any]]] = {}
    for src in pack.get("sources") or []:
        by_domain.setdefault(str(src.get("domain") or "未分类"), []).append(src)

    used_dids: set[str] = set()
    for dname, sources in by_domain.items():
        if not sources:
            continue
        matched_builtin = catalog._match_catalog_entry(dname, builtin_list)
        if matched_builtin is not None and matched_builtin["id"] not in used_dids:
            # 命中内置领域 -> 输出稀疏追加片段，接收方无损并入，避免别名冲突。
            did = matched_builtin["id"]
            used_dids.add(did)
            lines.extend(["[[domain]]", f"id = {_toml_str(did)}", ""])
        else:
            did = slugify(dname, "dom", sep="_")
            while did in used_dids:
                did = f"{did}_x"
            used_dids.add(did)
            lines.extend([
                "[[domain]]",
                f"id = {_toml_str(did)}",
                f"name = {_toml_str(dname)}",
                f"parent = {_toml_str(_guess_parent(dname))}",
                f"aliases = [{_toml_str(dname)}]",
                f"description = {_toml_str(description or f'来自知识包「{pack_name}」的「{dname}」主题')}",
                "",
            ])

        used_sids: set[str] = set()
        for idx, src in enumerate(sources, start=1):
            sid = slugify(str(src.get("title") or f"src-{idx}"), f"src-{idx}", sep="-")
            while sid in used_sids:
                sid = f"{sid}-{idx}"
            used_sids.add(sid)
            tier = src.get("tier") if src.get("tier") in catalog.TIERS else "authority"
            kind = src.get("source_kind") if src.get("source_kind") in catalog.KINDS else "news"
            lines.extend([
                "[[domain.sources]]",
                f"id = {_toml_str(sid)}",
                f"title = {_toml_str(str(src.get('title') or sid))}",
                f"url = {_toml_str(str(src.get('url') or ''))}",
                f"adapter = {_toml_str(str(src.get('adapter') or 'rss'))}",
                f"interval_hours = {safe_interval_hours(src.get('interval_hours'))}",
                f"kind = {_toml_str(kind)}",
                f"tier = {_toml_str(tier)}",
                f"reason = {_toml_str(str(src.get('reason') or f'来自知识包「{pack_name}」'))}",
            ])
            if src.get("keywords"):
                lines.append(f"filter_keywords = {_toml_list([str(k) for k in src['keywords']])}")
            if isinstance(src.get("web_list"), dict):
                lines.append("")
                lines.append("[domain.sources.web_list]")
                for k, v in src["web_list"].items():
                    lines.append(f"{_toml_str(str(k))} = {_toml_str(str(v))}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_pack_opml(pack: dict[str, Any]) -> str:
    """将知识包中的 RSS 订阅渲染为标准 OPML 2.0 XML。"""
    opml = ET.Element("opml", {"version": "2.0"})
    head = ET.SubElement(opml, "head")
    ET.SubElement(head, "title").text = str(pack.get("name") or "Mica Knowledge Pack")
    if pack.get("exported_at"):
        ET.SubElement(head, "dateCreated").text = str(pack["exported_at"])
    body = ET.SubElement(opml, "body")
    by_domain: dict[str, list[dict[str, Any]]] = {}
    for src in pack.get("sources") or []:
        if src.get("adapter", "rss") != "rss":
            continue
        by_domain.setdefault(str(src.get("domain") or "未分类"), []).append(src)
    for dname, sources in by_domain.items():
        folder = ET.SubElement(body, "outline", {"text": dname, "title": dname})
        for src in sources:
            title = str(src.get("title") or src.get("url") or "")
            ET.SubElement(folder, "outline", {
                "type": "rss",
                "text": title,
                "title": title,
                "xmlUrl": str(src.get("url") or ""),
            })
    ET.indent(opml, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(opml, encoding="unicode") + "\n"


def parse_pack_text(
    raw_text: str,
    *,
    filename: str = "",
    default_domain: str = "未分类",
) -> tuple[dict[str, Any], str | None]:
    """将粘贴或上传的 JSON / TOML / OPML 统一解析为标准 Pack 对象，并返回原始 TOML（如有）。"""
    text = (raw_text or "").strip()
    if not text:
        raise WorkspaceError("导入内容不能为空", 422)
    assert_safe_text(text)
    lower_name = (filename or "").lower()

    # 1. JSON
    if lower_name.endswith(".json") or text.startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise WorkspaceError(f"JSON 解析失败：{exc.msg}", 422) from exc
        if not isinstance(data, dict):
            raise WorkspaceError("配置包内容应为 JSON 对象", 422)
        data.setdefault("source_format", "json")
        return data, None

    # 2. OPML / XML
    if lower_name.endswith((".opml", ".xml")) or text.startswith("<"):
        if re.search(r"<!(?:DOCTYPE|ENTITY)\b", text, re.I):
            raise WorkspaceError("OPML/XML 禁止包含 DOCTYPE 或实体声明", 422)
        try:
            root = ET.fromstring(text)
        except ET.ParseError as exc:
            raise WorkspaceError(f"OPML/XML 解析失败：{exc}", 422) from exc
        title_el = root.find("./head/title")
        pack_name = (title_el.text or "").strip() if title_el is not None else ""
        if not pack_name:
            pack_name = Path(filename).stem if filename else "OPML 导入包"
        sources: list[dict[str, Any]] = []
        domains_seen: list[str] = []

        def _walk(node: ET.Element, current_domain: str) -> None:
            for child in node.findall("outline"):
                xml_url = (child.attrib.get("xmlUrl") or child.attrib.get("xmlurl") or "").strip()
                label = (child.attrib.get("title") or child.attrib.get("text") or "").strip()
                if xml_url:
                    dom = current_domain or default_domain
                    if dom not in domains_seen:
                        domains_seen.append(dom)
                    sources.append({
                        "title": (label or xml_url)[:200],
                        "domain": dom[:200],
                        "url": xml_url,
                        "adapter": "rss",
                        "interval_hours": 24,
                        "tier": "authority",
                        "source_kind": "news",
                    })
                else:
                    _walk(child, label or current_domain)

        body = root.find("body")
        if body is not None:
            _walk(body, default_domain)
        if not sources:
            raise WorkspaceError("OPML 中未找到包含 xmlUrl 的 RSS 订阅条目", 422)
        return {
            "schema_version": PACK_SCHEMA_VERSION,
            "pack": {"id": slugify(pack_name, "opml", sep="-"), "name": pack_name, "version": "1.0.0"},
            "name": pack_name,
            "source_format": "opml",
            "domains": [{"name": d, "branches": []} for d in domains_seen],
            "sources": sources,
        }, None

    # 3. TOML
    try:
        parsed = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise WorkspaceError(f"无法识别的格式（支持 TOML / JSON / OPML）：{exc}", 422) from exc

    meta_raw = parsed.get("pack") if isinstance(parsed.get("pack"), dict) else {}
    pack_name = str(meta_raw.get("name") or (Path(filename).stem if filename else "TOML 知识扩展包")).strip()
    pack_id = str(meta_raw.get("id") or slugify(Path(filename).stem if filename else pack_name, "pack", sep="-")).strip()
    raw_domains = parsed.get("domain") if isinstance(parsed.get("domain"), list) else []
    raw_roles = parsed.get("role") if isinstance(parsed.get("role"), list) else []
    raw_cats = parsed.get("category") if isinstance(parsed.get("category"), list) else []
    if not (raw_domains or raw_roles or raw_cats):
        raise WorkspaceError("TOML 知识包缺少 [[domain]]、[[role]] 或 [[category]] 配置段", 422)

    builtin_by_id = {d["id"]: d["name"] for d in catalog.load_catalog(None)}
    sources = []
    domains_out: list[dict[str, Any]] = []
    for dom in raw_domains:
        if not isinstance(dom, dict):
            continue
        did = str(dom.get("id") or "").strip()
        dname = str(dom.get("name") or builtin_by_id.get(did) or did or default_domain).strip()
        if not dname:
            continue
        domains_out.append({"id": did, "name": dname, "branches": []})
        for src in dom.get("sources") or []:
            if not isinstance(src, dict) or src.get("enabled") is False:
                continue
            item: dict[str, Any] = {
                "title": str(src.get("title") or src.get("id") or "")[:200],
                "domain": dname[:200],
                "url": str(src.get("url") or ""),
                "adapter": str(src.get("adapter") or "rss"),
                "interval_hours": safe_interval_hours(src.get("interval_hours")),
            }
            if src.get("tier"):
                item["tier"] = str(src["tier"])
            if src.get("kind"):
                item["source_kind"] = str(src["kind"])
            if isinstance(src.get("filter_keywords"), list) and src["filter_keywords"]:
                item["keywords"] = [str(k) for k in src["filter_keywords"]]
            if isinstance(src.get("web_list"), dict):
                item["web_list"] = src["web_list"]
            sources.append(item)

    roles_out = [
        {"id": str(r.get("id") or ""), "occupation": str(r.get("occupation") or r.get("id") or "")}
        for r in raw_roles if isinstance(r, dict) and r.get("enabled") is not False and r.get("id")
    ]
    return {
        "schema_version": PACK_SCHEMA_VERSION,
        "pack": {
            "id": pack_id,
            "name": pack_name,
            "version": str(meta_raw.get("version") or "1.0.0"),
            "author": str(meta_raw.get("author") or ""),
            "license": str(meta_raw.get("license") or "CC-BY-4.0"),
            "description": str(meta_raw.get("description") or ""),
        },
        "name": pack_name,
        "source_format": "toml",
        "roles": roles_out,
        "domains": domains_out,
        "sources": sources,
    }, text
