"""公开 HTML 栏目的配置校验和条目提取。"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import urldefrag, urljoin, urlsplit

from .source_excerpt import MAX_EXCERPT_CHARS, specific_excerpt
from .workspace import WorkspaceError

if TYPE_CHECKING:
    from bs4 import Tag
    from soupsieve import SoupSieve


_SELECTOR_FIELDS = ("item_selector", "link_selector", "title_selector", "date_selector", "excerpt_selector")
_FIELDS = (*_SELECTOR_FIELDS, "url_path_prefix", "encoding")
_LOCAL_DATE = re.compile(r"(?<!\d)(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})(?!\d)")


def _compile_selector(field: str, value: str) -> SoupSieve:
    try:
        from soupsieve import SelectorSyntaxError, compile as compile_selector
    except ImportError as exc:
        raise WorkspaceError("列表页解析依赖缺失，请更新 Mica 后端依赖", 503) from exc
    try:
        return compile_selector(value)
    except (SelectorSyntaxError, NotImplementedError, ValueError) as exc:
        raise WorkspaceError(f"web_list.{field} 的 CSS 选择器无效", 422) from exc


def normalize_web_list(raw: Any, adapter: str) -> dict[str, str] | None:
    if raw is None:
        return None
    if adapter != "web":
        raise WorkspaceError("web_list 仅适用于 web 适配器", 422)
    if not isinstance(raw, dict) or "item_selector" not in raw:
        raise WorkspaceError("web_list 须为含 item_selector 的配置对象", 422)
    if raw.keys() - set(_FIELDS):
        raise WorkspaceError("web_list 包含未知字段，请核对列表规则", 422)

    rules: dict[str, str] = {}
    for field in _FIELDS:
        if field not in raw:
            continue
        value = raw[field]
        if not isinstance(value, str) or not value.strip() or len(value) > 256:
            raise WorkspaceError(f"web_list.{field} 须为 1 至 256 字符的文本", 422)
        rules[field] = value.strip()
        if field in _SELECTOR_FIELDS:
            _compile_selector(field, rules[field])
    prefix = rules.get("url_path_prefix", "/")
    if not prefix.startswith("/") or prefix.startswith("//") or any(
        c.isspace() or c in "?#\\" for c in prefix
    ):
        raise WorkspaceError("web_list.url_path_prefix 须为以 / 开头的 URL 路径前缀", 422)
    if encoding := rules.get("encoding"):
        try:
            "a".encode(encoding)
        except (LookupError, UnicodeError) as exc:
            raise WorkspaceError("web_list.encoding 须为有效的文本编码", 422) from exc
    rules.setdefault("link_selector", "a[href]")
    return rules


def _select(node: Tag, selector: SoupSieve | None) -> Tag | None:
    if selector is None:
        return None
    return node if selector.match(node) else selector.select_one(node)


def _attribute(node: Tag | None, key: str) -> str:
    value = node.get(key) if node is not None else None
    return value.strip() if isinstance(value, str) else ""


def _text(node: Tag | None, limit: int) -> str:
    return " ".join(node.get_text(" ", strip=True).split())[:limit].rstrip() if node is not None else ""


def _published_at(node: Tag | None) -> str | None:
    value = _attribute(node, "datetime") or _text(node, 120)
    if not value or len(value) > 120:
        return None
    try:
        datetime.fromisoformat(value)
    except ValueError:
        match = _LOCAL_DATE.search(value)
        if match:
            try:
                return date(*(int(part) for part in match.groups())).isoformat()
            except ValueError:
                pass
        return None
    return value


def extract_web_list(
    body: bytes,
    *,
    source_url: str,
    page_url: str,
    rules: dict[str, str],
    canonicalize_url: Callable[[str], str],
    limit: int,
) -> list[dict[str, str | None]]:
    from bs4 import BeautifulSoup, FeatureNotFound, UnicodeDammit

    try:
        markup = (
            body.decode(rules["encoding"]) if "encoding" in rules
            else UnicodeDammit(body, is_html=True).unicode_markup
        )
    except UnicodeError as exc:
        raise WorkspaceError("列表页与配置的 web_list.encoding 不匹配", 422) from exc
    if not markup:
        raise WorkspaceError("栏目响应未包含可解码的 HTML", 422)
    try:
        page = BeautifulSoup(markup, "html5lib")
    except FeatureNotFound as exc:
        raise WorkspaceError("列表页解析依赖缺失，请更新 Mica 后端依赖", 503) from exc
    for template in page.find_all("template"):
        if not template.decomposed:
            template.decompose()
    selectors = {field: _compile_selector(field, rules[field]) for field in _SELECTOR_FIELDS if field in rules}
    base = page_url
    if base_href := _attribute(page.find("base", href=True), "href"):
        try:
            base = urljoin(page_url, base_href)
        except ValueError:
            pass
    netloc = urlsplit(page_url).netloc
    prefix = rules.get("url_path_prefix", "/")
    seen_urls = {source_url, page_url}
    entries: list[dict[str, str | None]] = []
    matched = False
    for item in selectors["item_selector"].iselect(page):
        matched = True
        link = _select(item, selectors["link_selector"])
        href = _attribute(link, "href")
        if not href or href.startswith("#"):
            continue
        try:
            url = canonicalize_url(urldefrag(urljoin(base, href)).url)
        except (ValueError, WorkspaceError):
            continue
        parts = urlsplit(url)
        if url in seen_urls or parts.netloc != netloc or not parts.path.startswith(prefix):
            continue
        title_node = _select(item, selectors["title_selector"]) if "title_selector" in selectors else link
        title = _text(title_node, 500) or _attribute(title_node, "title")[:500]
        if not title:
            continue
        excerpt = _text(_select(item, selectors.get("excerpt_selector")), MAX_EXCERPT_CHARS)
        entries.append({
            "title": title,
            "url": url,
            "published_at": _published_at(_select(item, selectors.get("date_selector"))),
            "version_tag": None,
            "excerpt": specific_excerpt(excerpt, title),
            "excerpt_kind": "web",
        })
        seen_urls.add(url)
        if len(entries) >= limit:
            break
    if not entries:
        reason = "栏目规则未匹配到条目，请核对 item_selector" if not matched else (
            "栏目条目缺少有效标题或同站 HTTPS 链接，请核对列内选择器及路径前缀"
        )
        raise WorkspaceError(reason, 422)
    return entries
