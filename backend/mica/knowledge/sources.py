"""多协议公开知识源采集（RSS/Web/arXiv/Git Releases）与领域分支。"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import re
import ssl
import socket
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any, Callable, Protocol, runtime_checkable
from urllib.parse import parse_qs, parse_qsl, urlencode, quote, urljoin, urlsplit, urlunsplit

import httpx

from mica.config import runtime_config
from mica.core.ext import PluginRegistry
from mica.core.primitives import now_iso as _now
from mica.ingest.http_client import build_http_client as _build_http_client
from .adapters import get_adapter_cap, supplemental_adapter_names
from .budgets import BudgetExhausted, usage as budget_usage
from .discovery_limits import read_stage_limits
from .discovery_preferences import is_profile_query_source, profile_query_sources, query_sources
from .discovery_lineage import (
    approved_search_scope, collected_material, open_lineage, profile_query as source_query,
    query_version, record_batch, search_route, set_source_decision, source_direction, version_of,
)
from . import runlog
from .licensed_sources import Credentials, LicensedAdapter, PROVIDERS, is_licensed_api_url, provider_for
from .publication_dates import PUBLISHER_ISSUES, verify_openalex_dates
from .search_providers import source_search_enabled
from .source_excerpt import MAX_EXCERPT_CHARS, page_text, select_evidence_preserving_excerpt, source_text, specific_excerpt
from .web_list import extract_web_list, normalize_web_list
from .workspace import WorkspaceError, WorkspaceStore, _json, utc_now

def _collection_lease_hours() -> float:
    return int(runtime_config.get("collection", "collection_lease_seconds")) / 3600.0


MAX_ENTRIES = 100
ADAPTERS = ("rss", "web", "academic_arxiv", "openalex", "pubmed_eutils", "git_releases", "tavily_search", *PROVIDERS)
RSS_READER_USER_AGENT = "Mica/0.1 (public RSS reader)"
LOGGER = logging.getLogger(__name__)
_RESOLVER = ThreadPoolExecutor(max_workers=2, thread_name_prefix="feed-dns")
_DNS_SLOTS = threading.BoundedSemaphore(2)
_COLLECTION_OPTIONS = ContextVar("collection_options", default=None)
_AUTHENTICATED_FEED_REQUEST = ContextVar("authenticated_feed_request", default=False)
# IEEE Xplore requires its key in the outbound query. Keep HTTPX from logging that URL.
logging.getLogger("httpx").addFilter(lambda _: not _AUTHENTICATED_FEED_REQUEST.get())
_UNCHANGED = object()


# _now 统一复用 mica.core.primitives.now_iso


def _later(hours: float) -> str:
    return (utc_now() + timedelta(hours=hours)).isoformat(timespec="microseconds")


def _id() -> str:
    return uuid.uuid4().hex


def _next_collection(base: str, interval: int, failures: int, limits=None) -> str:
    limits = limits or {"source_backoff_hours": 1, "source_backoff_max_hours": 720}
    hours = max(interval, min(limits["source_backoff_max_hours"], limits["source_backoff_hours"] * 2 ** min(failures, 10))) if failures else interval
    return (datetime.fromisoformat(base) + timedelta(hours=hours)).isoformat(timespec="microseconds")


_LOCAL_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")
# 基准测试段（RFC 2544 / RFC 5180）：Clash/mihomo 类 TUN 的 fake-ip 模式会把域名解析到这两段
# （IPv6 段仅在代理开启 ipv6 时出现；回环/RFC1918/链路本地/ULA 仍严格拦截）。
from mica.ingest.http_client import (
    configured_http_proxy as _configured_http_proxy,
    is_fake_ip_tun as _is_fake_ip_tun,
    is_public_address as _public_address,
)


def public_url(value: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 2048
        or any(ord(c) < 33 for c in value)
        or "\\" in value
    ):
        raise WorkspaceError("请输入有效的公开 HTTPS 来源地址", 422)
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").encode("idna").decode("ascii").lower()
        if (
            parts.scheme != "https"
            or not host
            or host == "localhost"
            or host.endswith(_LOCAL_HOST_SUFFIXES)
            or parts.username is not None
            or parts.password is not None
            or parts.port not in (None, 443)
            or parts.fragment
        ):
            raise ValueError()
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if (
                "." not in host
                or host.endswith(".")
                or not all(c.isalnum() or c in ".-" for c in host)
            ):
                raise ValueError()
        else:
            if not _public_address(host):
                raise ValueError()
        authority = f"[{host}]" if ":" in host else host
        return urlunsplit(("https", authority, parts.path or "/", parts.query, ""))
    except (ValueError, UnicodeError) as exc:
        raise WorkspaceError("来源只允许无凭据的公开 HTTPS 地址与443端口", 422) from exc


def _public_entry_url(base_url: str, raw_link: str) -> str:
    joined = urljoin(base_url, raw_link.strip())
    parts = urlsplit(joined)
    if parts.scheme == "http" and parts.port in (None, 80) and parts.hostname:
        host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
        joined = urlunsplit(("https", host, parts.path, parts.query, ""))
    elif parts.fragment:
        joined = urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
    return public_url(joined)


def _verify_direct_dns(host: str) -> None:
    if not _DNS_SLOTS.acquire(blocking=False):
        raise WorkspaceError("DNS 解析繁忙，请稍后重试", 503)
    try:
        future = _RESOLVER.submit(socket.getaddrinfo, host, 443, type=socket.SOCK_STREAM)
    except BaseException:
        _DNS_SLOTS.release()
        raise
    future.add_done_callback(lambda _: _DNS_SLOTS.release())
    try:
        addresses = future.result(timeout=5)
    except (FutureTimeout, OSError) as exc:
        raise WorkspaceError("公开来源 DNS 解析失败或超时", 422) from exc
    if not addresses or any(
        not (_public_address(item[4][0]) or _is_fake_ip_tun(item[4][0]))
        for item in addresses
    ):
        raise WorkspaceError("DNS 包含非公网地址，已阻止访问", 422)


def _https_get(
    url: str,
    accept: str,
    *,
    deadline_seconds: float | None = None,
    check_dns: bool = False,
    max_bytes: int | None = None,
    too_large: Callable[[int], WorkspaceError] | None = None,
    allow_url: Callable[[str], bool] | None = None,
    auth_headers: dict[str, str] | None = None,
    auth_params: dict[str, str] | None = None,
    extra_headers: dict[str, str] | None = None,
    with_media_type: bool = False,
) -> tuple[bytes, str] | tuple[bytes, str, str]:
    options = _COLLECTION_OPTIONS.get() or {}
    timeout_seconds = options.get("http_timeout_seconds", int(runtime_config.get("collection", "http_timeout_seconds")))
    max_bytes = int(runtime_config.get("collection", "max_feed_bytes")) if max_bytes is None else max_bytes
    if too_large is None:
        def too_large(got: int) -> WorkspaceError:  # 通用抓取不套「系统设置」口径：上限可能由调用方写死
            return WorkspaceError(f"响应体大小 {got / 1048576:.1f} MB 超过 {max_bytes / 1048576:g} MB 安全上限", 422)
    max_redirects = int(runtime_config.get("collection", "max_redirects"))
    deadline = time.monotonic() + deadline_seconds if deadline_seconds is not None else None
    if options.get("deadline") is not None:
        deadline = min(deadline, options["deadline"]) if deadline is not None else options["deadline"]

    def check_deadline() -> None:
        if deadline is not None and time.monotonic() >= deadline:
            raise WorkspaceError("公开材料读取超过总时间上限", 422)

    current = public_url(url)
    authenticated = bool(auth_headers or auth_params)
    if authenticated and allow_url is None:
        raise WorkspaceError("认证请求必须限定供应商地址", 422)
    proxy = _configured_http_proxy()
    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": accept,
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip, identity",
        **(extra_headers or {}),
        **(auth_headers or {}),
    }
    tls_context = httpx.create_ssl_context(trust_env=False)
    tls_context.load_default_certs()
    client = _build_http_client(
        float(timeout_seconds),
        target_url=current,
        proxy=proxy,
        verify=tls_context,
        follow_redirects=False,
    )
    auth_log_token = _AUTHENTICATED_FEED_REQUEST.set(authenticated)
    try:
        for _ in range(max_redirects + 1):
            check_deadline()
            current = public_url(current)
            if not authenticated and is_licensed_api_url(current):
                raise WorkspaceError("授权数据库请在专用入口登记并试采", 422)
            if allow_url is not None and not allow_url(current):
                raise WorkspaceError("下载地址超出原文件来源范围", 422)
            target = urlsplit(current)
            host = target.hostname or ""
            if proxy is None or check_dns:
                _verify_direct_dns(host)
            check_deadline()
            request_timeout = timeout_seconds
            if deadline is not None:
                request_timeout = min(timeout_seconds, max(0.1, deadline - time.monotonic()))
            request_headers = headers
            if (
                (host == "groups.io" or host.endswith(".groups.io"))
                and target.path.startswith("/g/")
                and target.path.rstrip("/").endswith("/rss")
            ):
                request_headers = {**headers, "User-Agent": RSS_READER_USER_AGENT}
            try:
                request_url = current
                if auth_params:
                    query = urlencode([*parse_qsl(target.query, keep_blank_values=True), *auth_params.items()])
                    request_url = urlunsplit(target._replace(query=query))
                with client.stream("GET", request_url, headers=request_headers, timeout=request_timeout) as resp:
                    status = resp.status_code
                    challenge_error = WorkspaceError(
                        f"目标网站启用了人机验证/反爬保护（HTTP {status}），无法直接抓取网页。建议改用其官方 RSS/Atom 地址，或新建「网页搜索」源（检索词填 site:{host}）追踪",
                        422,
                    )
                    if (resp.headers.get("cf-mitigated") or "").strip().lower() == "challenge":
                        raise challenge_error
                    if status in (301, 302, 303, 307, 308):
                        if authenticated:
                            raise WorkspaceError("专业数据库重定向，请核对供应商 API 接口", 422)
                        loc = (resp.headers.get("location") or "").strip()
                        if not loc:
                            raise WorkspaceError(
                                f"来源返回 HTTP {status} 且缺少跳转地址", 422
                            )
                        current = public_url(urljoin(current, loc))
                        continue
                    if status != 200:
                        snippet = b""
                        for chunk in resp.iter_bytes(2048):
                            snippet = chunk[:2048]
                            break
                        low_err = snippet.decode("utf-8", errors="ignore").lower()
                        if any(
                            tok in low_err
                            for tok in ("just a moment", "cf-browser-verification", "attention required", "captcha")
                        ):
                            raise challenge_error
                        raise WorkspaceError(f"来源返回 HTTP {status}", 422)
                    length = resp.headers.get("content-length")
                    if length is not None and not length.isdecimal():
                        raise WorkspaceError("响应体大小声明无效，超过安全上限", 422)
                    if length is not None and int(length) > max_bytes:
                        raise too_large(int(length))
                    buf = bytearray()
                    for chunk in resp.iter_bytes(65536):
                        check_deadline()
                        buf.extend(chunk)
                        if len(buf) > max_bytes:
                            raise too_large(len(buf))
                    media_type = resp.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    if media_type in ("text/html", "application/xhtml+xml"):
                        head = re.search(rb"<head\b[^>]*>(.*?)</head\s*>", buf, re.I | re.S)
                        if head and (
                            re.search(rb"<title\b[^>]*>\s*Are we human\?\s*</title\s*>", head[1], re.I)
                            and re.search(rb"<script\b[^>]*\s+src\s*=\s*['\"]/_labrador/pow/slow\.js['\"]", head[1], re.I)
                        ):
                            raise challenge_error
                    if with_media_type:
                        return bytes(buf), current, media_type
                    return bytes(buf), current
            except WorkspaceError:
                raise
            except httpx.TimeoutException as exc:
                raise WorkspaceError("来源读取超时", 422) from exc
            except httpx.HTTPError as exc:
                if _has_tls_error_cause(exc):
                    raise WorkspaceError(
                        f"公开来源 TLS 证书校验或握手失败 ({type(exc).__name__})", 422
                    ) from exc
                raise WorkspaceError(
                    f"公开来源连接失败 ({type(exc).__name__})", 422
                ) from exc
    finally:
        _AUTHENTICATED_FEED_REQUEST.reset(auth_log_token)
        client.close()
    raise WorkspaceError(f"来源跳转超过 {max_redirects} 次，已拒绝", 422)


class FeedAdapter(Protocol):
    def fetch(self, url: str) -> list[dict[str, str | None]]: ...


@runtime_checkable
class WebListAdapter(Protocol):
    def fetch_list(self, url: str, rules: dict[str, str]) -> list[dict[str, str | None]]: ...


def fetch_source(
    adapter: FeedAdapter, url: str, *, adapter_name: str, web_list: Any = None,
) -> list[dict[str, str | None]]:
    rules = normalize_web_list(web_list, adapter_name)
    if rules is None:
        entries = adapter.fetch(url)
    elif not isinstance(adapter, WebListAdapter):
        raise WorkspaceError("当前采集器不支持 web_list 列表规则", 422)
    else:
        entries = adapter.fetch_list(url, rules)
    return _apply_time_window(entries)


def _window_cutoff() -> datetime | None:
    days = (_COLLECTION_OPTIONS.get() or {}).get("max_age_days")
    try:
        days = int(days)
    except (TypeError, ValueError):
        return None
    return utc_now().astimezone(timezone.utc) - timedelta(days=days) if days > 0 else None


def _entry_date(value: object) -> date | datetime | None:
    raw = str(value or "").strip()[:40]
    if not raw:
        return None
    try:
        if re.fullmatch(r"\d{4}(?:-\d{2}){0,2}", raw):
            return date.fromisoformat(raw + {4: "-01-01", 7: "-01", 10: ""}[len(raw)])
        parsed = datetime.fromisoformat(raw) if re.match(r"\d{4}-", raw) else parsedate_to_datetime(raw)
        return (parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _apply_time_window(entries: list[dict[str, str | None]]) -> list[dict[str, str | None]]:
    """条目层时间窗过滤：无日期条目保留（无法判定），其余早于窗口下限即丢弃。"""
    cutoff = _window_cutoff()
    if cutoff is None:
        return entries
    kept = []
    for entry in entries:
        authority = _entry_date(entry.get("publication_date"))
        published = _entry_date(entry.get("published_at"))
        parsed = authority or published
        if isinstance(published, datetime) and authority == published.date():
            parsed = published
        if parsed is None or (parsed >= cutoff if isinstance(parsed, datetime) else parsed >= cutoff.date()):
            kept.append(entry)
    return kept


def _normalize_max_age(value: Any) -> int | None:
    """文章时间窗（天）；空值=不限，合法范围 1–3650。"""
    if value in (None, "", 0, "0"):
        return None
    try:
        days = int(value)
    except (TypeError, ValueError) as exc:
        raise WorkspaceError("文章时间窗须为天数", 422) from exc
    if not 1 <= days <= 3650:
        raise WorkspaceError("文章时间窗须为1至3650天", 422)
    return days


class _BoundedTree(ET.TreeBuilder):
    def __init__(self) -> None:
        super().__init__()
        self.depth = self.nodes = 0

    def doctype(self, name: Any, pubid: Any, system: Any) -> None:
        raise WorkspaceError("feed 含 DTD 或实体声明，已拒绝", 422)

    def start(self, tag: str, attrs: dict[str, str]) -> Any:
        self.depth += 1
        self.nodes += 1
        if self.depth > 48 or self.nodes > 60000:
            raise WorkspaceError("feed 结构超过安全上限", 422)
        return super().start(tag, attrs)

    def end(self, tag: str) -> Any:
        self.depth -= 1
        return super().end(tag)


class _FeedLinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.feeds: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "link":
            return
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs}
        rel = attr_map.get("rel", "").lower().split()
        typ = attr_map.get("type", "").lower()
        href = attr_map.get("href", "").strip()
        if href and "alternate" in rel and ("rss+xml" in typ or "atom+xml" in typ):
            self.feeds.append(href)


def _discover_feed_urls(html_text: str, base_url: str, *, probe_common: bool = True) -> list[str]:
    candidates: list[str] = []
    seen: set[str] = set()

    def _push(raw: str) -> None:
        try:
            u = public_url(urljoin(base_url, raw))
        except WorkspaceError:
            return
        if u not in seen and u != base_url:
            seen.add(u)
            candidates.append(u)

    parser = _FeedLinkParser()
    try:
        parser.feed(html_text[:120_000])
    except Exception:
        pass
    for href in parser.feeds:
        _push(href)

    if not candidates and probe_common:
        parts = urlsplit(base_url)
        path_segs = [s for s in parts.path.split("/") if s]
        if len(path_segs) <= 1:
            root = f"https://{parts.netloc}"
            for suffix in ("/feed/", "/rss.xml", "/atom.xml"):
                _push(root + suffix)
    return candidates


_VOID_HTML_TAGS = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"})
_NAV_SKIP_TAGS = frozenset({"script", "style", "noscript", "nav", "header", "footer", "aside"})
_NAV_SKIP_ROLES = frozenset({"navigation", "banner", "contentinfo", "complementary", "search", "menubar", "menu"})
_NAV_SKIP_ATTR_RE = re.compile(
    r"(?:^|[\s_-])(nav|navbar|navigation|sidebar|toc|breadcrumb|breadcrumbs|menu|menubar|footer|header|masthead|toolbar|pagination|pager|skip)(?:$|[\s_-])",
    re.I,
)
_ARTICLE_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4"})
_NOISE_PATH_TOKENS = (
    "/tag/", "/tags/", "/category/", "/categories/", "/author/", "/topic/", "/topics/",
    "/api/", "/genindex", "/py-modindex", "/help", "/faq", "/careers", "/jobs", "/pricing",
    "/download", "/login", "/register", "/signin", "/about", "/contact", "/search",
    "/privacy", "/terms", "/index.html", "/numerical", ".rss", ".atom", ".xml",
    "/feed", "/feeds", "/license", "/copyright", "/contributing", "/changelog", "/sitemap",
    "/topic/", "/topics/", "/api/", "/pep-0000", "#", "javascript:", "mailto:",
)


class _ArticleListParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_stack: list[str] = []
        self.article_depth = 0
        self.heading_depth = 0
        self.td_depth = 0
        self.li_depth = 0
        self.current_href: str | None = None
        self.current_text: list[str] = []
        self.current_tier = 3
        self.links: list[tuple[str, str, int]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if self.skip_stack:
            if t == self.skip_stack[-1]:
                self.skip_stack.append(t)
            return
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs}
        if t not in _VOID_HTML_TAGS and (
            t in _NAV_SKIP_TAGS
            or attr_map.get("role", "").lower() in _NAV_SKIP_ROLES
            or _NAV_SKIP_ATTR_RE.search(f"{attr_map.get('class', '')} {attr_map.get('id', '')}")
        ):
            self.skip_stack.append(t)
            return
        if t == "article":
            self.article_depth += 1
        elif t in _ARTICLE_HEADING_TAGS:
            self.heading_depth += 1
        elif t == "td":
            self.td_depth += 1
        elif t == "li":
            self.li_depth += 1
        elif t == "a":
            href = attr_map.get("href", "")
            if href:
                self.current_href = href
                self.current_text = []
                if self.article_depth > 0 or self.heading_depth > 0:
                    self.current_tier = 0
                elif self.td_depth > 0:
                    self.current_tier = 1
                elif self.li_depth > 0:
                    self.current_tier = 2
                else:
                    self.current_tier = 3

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self.skip_stack:
            if t == self.skip_stack[-1]:
                self.skip_stack.pop()
            return
        if t == "article" and self.article_depth > 0:
            self.article_depth -= 1
        elif t in _ARTICLE_HEADING_TAGS and self.heading_depth > 0:
            self.heading_depth -= 1
        elif t == "td" and self.td_depth > 0:
            self.td_depth -= 1
        elif t == "li" and self.li_depth > 0:
            self.li_depth -= 1
        elif t == "a" and self.current_href is not None:
            txt = re.sub(r"\s+", " ", "".join(self.current_text)).strip()
            self.links.append((self.current_href, txt, self.current_tier))
            self.current_href = None
            self.current_text = []

    def handle_data(self, data: str) -> None:
        if not self.skip_stack and self.current_href is not None:
            self.current_text.append(data)


def _looks_like_article_title(title: str) -> bool:
    if not title or len(title) > 220:
        return False
    zh_chars = len(re.findall(r"[\u4e00-\u9fff]", title))
    if zh_chars >= 6:
        return True
    return len(title) >= 14 and " " in title


def _extract_web_articles(html_text: str, base_url: str) -> list[dict[str, str | None]]:
    parser = _ArticleListParser()
    try:
        parser.feed(html_text[:300_000])
    except Exception:
        return []
    base_host = (urlsplit(base_url).hostname or "").lower()
    seen_urls: set[str] = {base_url}
    out: list[dict[str, str | None]] = []
    # 优先采集结构化正文区域：article/标题(0) > 批量数据表行(1, >=5条时生效) > 列表项(2) > 段落内链(3)
    td_count = sum(1 for _h, t_txt, tier in parser.links if tier == 1 and _looks_like_article_title(source_text(t_txt, 300)))
    ordered = sorted(parser.links, key=lambda x: (2 if x[2] == 1 and td_count < 5 else x[2]))
    for raw_href, title, _prio in ordered:
        low_href = raw_href.lower()
        if any(tok in low_href for tok in _NOISE_PATH_TOKENS):
            continue
        title = source_text(title, 300)
        if not _looks_like_article_title(title):
            continue
        try:
            u = _public_entry_url(base_url, raw_href)
        except WorkspaceError:
            continue
        u_host = (urlsplit(u).hostname or "").lower()
        if u_host != base_host or u in seen_urls or urlsplit(u).path in ("", "/"):
            continue
        seen_urls.add(u)
        out.append(
            {
                "title": title,
                "url": u,
                "published_at": None,
                "version_tag": None,
                "excerpt": "",
                "excerpt_kind": "web",
            }
        )
        if len(out) >= 20:
            break
    return out


def _academic_excerpt(value: str | None) -> str:
    """在原有短摘预算内保留摘要完整句，优先保留带明确对照对象的完整定量对照句与验证机制。"""
    text = source_text(value, int(runtime_config.get("collection", "max_feed_bytes")))
    return select_evidence_preserving_excerpt(text, MAX_EXCERPT_CHARS) or source_text(value)


class PublicFeedAdapter:
    """RSS/Atom 公开源适配器（若误填网站首页则尝试自动发现 RSS）。"""

    def fetch(self, url: str) -> list[dict[str, str | None]]:
        body, canonical = _https_get(
            url, "application/atom+xml, application/rss+xml, application/xml, text/xml, text/html"
        )
        cleaned_head = body.lstrip(b"\xef\xbb\xbf \t\r\n")[:120].lower()
        if cleaned_head.startswith(b"<!doctype html") or cleaned_head.startswith(b"<html"):
            html_text = body.decode("utf-8", errors="replace")
            for feed_url in _discover_feed_urls(html_text, canonical, probe_common=True):
                try:
                    f_body, f_canon = _https_get(
                        feed_url,
                        "application/atom+xml, application/rss+xml, application/xml, text/xml",
                        deadline_seconds=6,
                    )
                    return self.parse(f_body, f_canon)
                except WorkspaceError:
                    continue
            articles = _extract_web_articles(html_text, canonical)
            if len(articles) >= 3:
                return articles
            raise WorkspaceError(
                "目标地址返回的是网页而非 RSS/Atom XML；建议删除后改选「网站 / 网页」类型重新添加",
                422,
            )
        return self.parse(body, canonical)

    @staticmethod
    def parse(body: bytes, url: str, *, allow_empty: bool = False) -> list[dict[str, str | None]]:
        cleaned_body = body.lstrip(b"\xef\xbb\xbf \t\r\n")
        low_head = cleaned_body[:120].lower()
        if low_head.startswith(b"<!doctype html") or low_head.startswith(b"<html"):
            raise WorkspaceError("目标地址返回的是网页而非 RSS/Atom XML", 422)
        try:
            root = ET.fromstring(cleaned_body, parser=ET.XMLParser(target=_BoundedTree()))
        except (ET.ParseError, ValueError) as exc:
            raise WorkspaceError("来源不是有效的 RSS/Atom XML", 422) from exc
        local = lambda tag: tag.rsplit("}", 1)[-1]
        if local(root.tag) not in ("rss", "RDF", "feed"):
            raise WorkspaceError("来源格式不受支持，仅支持 RSS/Atom", 422)
        results = []
        raw_entry_count = 0
        for entry in root.iter():
            if local(entry.tag) not in ("item", "entry"):
                continue
            raw_entry_count += 1
            fields: dict[str, str] = {}
            link = ""
            for child in entry:
                name = local(child.tag)
                if name in ("title", "pubDate", "published", "updated", "guid", "id"):
                    fields[name] = "".join(child.itertext()).strip()[:1000]
                if name in ("summary", "description", "encoded", "content"):
                    text = ET.tostring(child, encoding="unicode") if len(child) else child.text
                    is_arxiv_atom = local(root.tag) == "feed" and urlsplit(url).hostname in {"arxiv.org", "export.arxiv.org"}
                    excerpt = _academic_excerpt(text) if is_arxiv_atom and name == "summary" else source_text(text)
                    if excerpt:
                        fields.setdefault(name, excerpt)
                if name == "link" and child.get("rel", "alternate") == "alternate":
                    link = child.get("href") or (child.text or "").strip()
            title = source_text(fields.get("title"), 500)
            if allow_empty and "arxiv.org/api/errors" in (fields.get("id") or "").lower():
                err_detail = fields.get("summary") or title or "查询无效"
                raise WorkspaceError(f"arXiv 检索语法错误：{err_detail[:200]}", 422)
            if not title or not link:
                continue
            try:
                link = _public_entry_url(url, link)
            except WorkspaceError:
                continue
            results.append(
                {
                    "title": title,
                    "url": link,
                    "published_at": fields.get("published")
                    or fields.get("pubDate")
                    or fields.get("updated")
                    or entry.findtext("{http://purl.org/dc/elements/1.1/}date", "").strip()[:1000]
                    or None,
                    "version_tag": None,
                    "excerpt": next(
                        (fields[name] for name in ("summary", "description", "encoded", "content")
                         if specific_excerpt(fields.get(name, ""), title)),
                        "",
                    ),
                    "excerpt_kind": "feed",
                }
            )
            if len(results) == MAX_ENTRIES * 10:
                break
        if not results:
            if allow_empty or raw_entry_count == 0:
                return []
            raise WorkspaceError("feed 未提供可保存的公开 HTTPS 条目（需要标题和链接）", 422)
        return results


class PublicWebAdapter:
    """三级智能网站采集：1) 自动嗅探官网 RSS → 2) 提取网页文章列表 → 3) 单页内容指纹兜底。"""

    def fetch_list(self, url: str, rules: dict[str, str]) -> list[dict[str, str | None]]:
        body, canonical = _https_get(url, "text/html, application/xhtml+xml")
        return extract_web_list(
            body, source_url=url, page_url=canonical, rules=rules,
            canonicalize_url=public_url, limit=MAX_ENTRIES,
        )

    def fetch(self, url: str) -> list[dict[str, str | None]]:
        body, canonical = _https_get(
            url,
            "text/html, application/xhtml+xml, application/xml, application/rss+xml, application/atom+xml, text/plain",
        )
        cleaned_head = body.lstrip(b"\xef\xbb\xbf \t\r\n")[:120].lower()
        if cleaned_head.startswith(b"<?xml") or b"<rss" in cleaned_head or b"<feed" in cleaned_head:
            try:
                return PublicFeedAdapter.parse(body, canonical)
            except WorkspaceError:
                pass

        text = body.decode("utf-8", errors="replace")
        # Tier 1：自动发现网站声明的 RSS 或站点根路径常规 /feed/
        for feed_url in _discover_feed_urls(text, canonical, probe_common=True):
            try:
                f_body, f_canon = _https_get(
                    feed_url,
                    "application/atom+xml, application/rss+xml, application/xml, text/xml",
                    deadline_seconds=6,
                )
                return PublicFeedAdapter.parse(f_body, f_canon)
            except WorkspaceError:
                continue

        # Tier 2：抽取栏目/首页中的独立文章链接列表
        articles = _extract_web_articles(text, canonical)
        if len(articles) >= 3:
            return articles

        # Tier 3：回退为单页正文变更监控
        title_match = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
        title = source_text(title_match.group(1), 480) if title_match else canonical
        plain, excerpt = page_text(text)
        if not plain:
            raise WorkspaceError("网页未包含可提取的公开文本", 422)
        content_hash = hashlib.sha256(plain.encode("utf-8")).hexdigest()[:16]
        return [
            {
                "title": f"{title} [#{content_hash[:8]}]",
                "url": canonical,
                "published_at": None,
                "version_tag": None,
                "excerpt": specific_excerpt(excerpt, title),
                "excerpt_kind": "web",
            }
        ]


class ArxivAdapter:
    """arXiv Atom API 学术检索适配器（支持直接 arXiv API URL 或关键词查询）。"""

    def fetch(self, url: str) -> list[dict[str, str | None]]:
        results = (_COLLECTION_OPTIONS.get() or {}).get("arxiv_results", 15)
        if "export.arxiv.org/api/query" not in url:
            query_url = f"https://export.arxiv.org/api/query?search_query=all:{quote(url)}&start=0&max_results={results}"
        else:
            parts = urlsplit(url)
            query = parse_qsl(parts.query, keep_blank_values=True)
            if not any(key == "max_results" for key, _ in query):
                query.append(("max_results", str(results)))
            query_url = urlunsplit(parts._replace(query=urlencode(query)))
        body, canonical = _https_get(query_url, "application/atom+xml, application/xml")
        items = PublicFeedAdapter.parse(body, canonical, allow_empty=True)
        for item in items:
            m = re.search(r"(\d{4}\.\d{4,5}(?:v\d+)?)", item["url"] or "")
            if m:
                item["version_tag"] = m.group(1)
        return items


class GitReleasesAdapter:
    """公开 Git 仓库 Releases Atom 适配器（带显式版本 Tag，可用于 90 天真实 Diff）。"""

    def fetch(self, url: str) -> list[dict[str, str | None]]:
        canonical = public_url(url)
        if not canonical.endswith(".atom") and "github.com/" in canonical:
            canonical = canonical.rstrip("/") + "/releases.atom"
        body, canonical = _https_get(canonical, "application/atom+xml, application/xml")
        items = PublicFeedAdapter.parse(body, canonical)
        for item in items:
            m = re.search(r"/tag/([^/?#]+)", item["url"] or "")
            if m:
                item["version_tag"] = m.group(1)
        return items


def _reconstruct_openalex_abstract(inverted_index: Any) -> str:
    """将 OpenAlex abstract_inverted_index 还原为连续摘要文本。"""
    if not isinstance(inverted_index, dict) or not inverted_index:
        return ""
    tokens: list[tuple[int, str]] = []
    for word, positions in inverted_index.items():
        if not isinstance(word, str) or not isinstance(positions, list):
            continue
        for pos in positions:
            if isinstance(pos, int) and pos >= 0:
                tokens.append((pos, word))
    if not tokens:
        return ""
    tokens.sort(key=lambda pair: pair[0])
    return _academic_excerpt(" ".join(word for _, word in tokens))


class OpenAlexAdapter:
    """OpenAlex 官方免费 REST API 适配器（支持课题/顶刊/顶会/作者/机构全学科追踪）。"""

    @staticmethod
    def _normalize_query_url(url: str, per_page: int) -> str:
        raw = (url or "").strip()
        cutoff = _window_cutoff()
        date_filter = f",from_publication_date:{cutoff.date().isoformat()}" if cutoff else ""
        if "api.openalex.org/works" not in raw:
            return (
                "https://api.openalex.org/works?"
                + urlencode({
                    "search": raw,
                    "filter": f"is_paratext:false{date_filter}",
                    "sort": "publication_date:desc",
                    "per-page": str(per_page),
                })
            )
        parts = urlsplit(raw)
        query = parse_qsl(parts.query, keep_blank_values=True)
        has_per_page = any(k == "per-page" for k, _ in query)
        has_sort = any(k == "sort" for k, _ in query)
        updated: list[tuple[str, str]] = []
        saw_filter = False
        for k, v in query:
            if k == "filter":
                saw_filter = True
                if "is_paratext:" not in v:
                    v = f"{v},is_paratext:false" if v else "is_paratext:false"
                if date_filter and "from_publication_date" not in v:
                    v = f"{v}{date_filter}"
            updated.append((k, v))
        if not saw_filter:
            updated.append(("filter", f"is_paratext:false{date_filter}"))
        if not has_sort:
            updated.append(("sort", "publication_date:desc"))
        if not has_per_page:
            updated.append(("per-page", str(per_page)))
        return urlunsplit(parts._replace(query=urlencode(updated)))

    def fetch(self, url: str) -> list[dict[str, str | None]]:
        per_page = min(30, max(5, int((_COLLECTION_OPTIONS.get() or {}).get("arxiv_results", 20))))
        query_url = self._normalize_query_url(url, per_page)
        body, _ = _https_get(query_url, "application/json")
        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
        except ValueError as exc:
            raise WorkspaceError("OpenAlex 返回了无效的 JSON 响应", 422) from exc
        out: list[dict[str, str | None]] = []
        for item in (data.get("results") or [])[:MAX_ENTRIES]:
            if not isinstance(item, dict):
                continue
            title = source_text(item.get("display_name") or item.get("title"), 500)
            if not title:
                continue
            primary_loc = item.get("primary_location") or {}
            landing = primary_loc.get("landing_page_url") if isinstance(primary_loc, dict) else ""
            raw_link = str(landing or item.get("doi") or item.get("id") or "").strip()
            if not raw_link:
                continue
            try:
                link = public_url(raw_link)
            except WorkspaceError:
                fallback = str(item.get("doi") or item.get("id") or "").strip()
                try:
                    link = public_url(fallback)
                except WorkspaceError:
                    continue
            src_obj = primary_loc.get("source") if isinstance(primary_loc, dict) else None
            venue = str(src_obj.get("display_name") or "").strip() if isinstance(src_obj, dict) else ""
            cited = item.get("cited_by_count")
            pub_date = item.get("publication_date") or (
                str(item.get("publication_year")) if item.get("publication_year") else None
            )
            abstract = _reconstruct_openalex_abstract(item.get("abstract_inverted_index"))
            meta_parts: list[str] = []
            if venue:
                meta_parts.append(f"场所：{venue[:60]}")
            if isinstance(cited, int) and cited > 0:
                meta_parts.append(f"引用：{cited}")
            meta_prefix = "｜".join(meta_parts)
            combined_excerpt = f"{meta_prefix}。{abstract}" if (meta_prefix and abstract) else (abstract or meta_prefix)
            doi = str(item.get("doi") or "").strip()
            oid = str(item.get("id") or "").strip()
            version_tag = doi.replace("https://doi.org/", "") if doi else (oid.rsplit("/", 1)[-1] if oid else None)
            out.append(
                {
                    "title": title,
                    "url": link,
                    "published_at": str(pub_date) if pub_date else None,
                    "version_tag": version_tag or None,
                    "excerpt": specific_excerpt(combined_excerpt, title),
                    "excerpt_kind": "academic",
                }
            )
        if not out:
            raise WorkspaceError("OpenAlex 未取得可保存的公开文献条目", 422)
        indexed_dates = {
            doi.lower(): indexed_date for entry in out
            if (doi := entry["version_tag"]) and (indexed_date := entry["published_at"])
        }
        dates = verify_openalex_dates(
            indexed_dates, lambda url: _https_get(url, "application/json", deadline_seconds=4)[0],
        )
        for entry in out:
            entry["publication_date"], entry["publication_date_source"] = dates.get(
                (entry["version_tag"] or "").lower(), (None, None),
            )
        return out


def fetch_pubmed_eutils(query: str, max_results: int = 12) -> list[dict[str, str | None]]:
    """通过官方 NCBI E-utilities 检索 PubMed 生物医学一手文献（复用安全 HTTPS 边界）。"""
    q = (query or "").strip()
    if not q:
        return []
    limit = max(1, min(int(max_results), 25))
    cutoff = _window_cutoff()
    window_args = (
        {"datetype": "pdat", "mindate": cutoff.date().isoformat(),
         "maxdate": datetime.now(timezone.utc).date().isoformat()}
        if cutoff else {}
    )
    search_url = (
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?"
        + urlencode({"db": "pubmed", "retmode": "json", "sort": "pub+date", "retmax": str(limit), "term": q, **window_args})
    )
    body, _ = _https_get(search_url, "application/json", deadline_seconds=12, check_dns=True)
    data = json.loads(body.decode("utf-8", errors="replace"))
    idlist = [str(x).strip() for x in ((data.get("esearchresult") or {}).get("idlist") or []) if str(x).strip()]
    if not idlist:
        return []
    summary_url = (
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?"
        + urlencode({"db": "pubmed", "retmode": "json", "id": ",".join(idlist[:limit])})
    )
    sum_body, _ = _https_get(summary_url, "application/json", deadline_seconds=12, check_dns=True)
    sum_data = json.loads(sum_body.decode("utf-8", errors="replace")).get("result") or {}
    out: list[dict[str, str | None]] = []
    for pmid in idlist[:limit]:
        item = sum_data.get(pmid)
        if not isinstance(item, dict):
            continue
        title = source_text(str(item.get("title") or "").strip().rstrip("."), 500)
        if not title:
            continue
        journal = str(item.get("fulljournalname") or item.get("source") or "PubMed").strip()
        pubdate = str(item.get("pubdate") or "").strip() or None
        authors = ", ".join(
            str(a.get("name") or "") for a in (item.get("authors") or [])[:4] if isinstance(a, dict) and a.get("name")
        )
        link = public_url(f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/")
        excerpt = f"期刊：{journal}｜作者：{authors or '未列明'}｜PMID：{pmid}"
        out.append(
            {
                "title": title,
                "url": link,
                "published_at": pubdate,
                "version_tag": f"PMID:{pmid}",
                "excerpt": excerpt[:MAX_EXCERPT_CHARS],
                "excerpt_kind": "academic",
                "source": f"PubMed · {journal[:30]}",
            }
        )
    return out


class PubMedEutilsAdapter:
    """PubMed NCBI E-utilities 官方 API 适配器（绕过网页 Cloudflare 拦截）。"""

    def fetch(self, url: str) -> list[dict[str, str | None]]:
        raw = (url or "").strip()
        if "eutils.ncbi.nlm.nih.gov" in raw:
            qs = parse_qs(urlsplit(raw).query)
            q = (qs.get("term") or qs.get("q") or [""])[0].strip()
            raw_limit = (qs.get("retmax") or [""])[0].strip()
            max_results = int(raw_limit) if raw_limit.isdigit() else 15
        else:
            q = raw
            max_results = 15
        if not q:
            raise WorkspaceError("PubMed 检索源缺少 term 检索词参数", 422)
        items = fetch_pubmed_eutils(q, max_results=max_results)
        if not items:
            raise WorkspaceError("PubMed 未检索到匹配文献", 422)
        return items


class TavilySearchAdapter:
    """旧搜索来源标识保持兼容；执行时使用全局选中的公开搜索提供方。"""

    def __init__(self, settings: Any = None):
        self.settings = settings

    def fetch(self, url: str) -> list[dict[str, str | None]]:
        if self.settings is None:
            raise WorkspaceError("公开搜索服务尚未初始化", 500)
        qs = parse_qs(urlsplit(url).query)
        q = (qs.get("q") or qs.get("query") or [""])[0].strip()
        if not q:
            raise WorkspaceError("搜索源 URL 缺少 q 检索词参数", 422)
        topic = (qs.get("topic") or ["news"])[0].strip()
        raw_days = (qs.get("days") or [""])[0].strip()
        days = int(raw_days) if raw_days.isascii() and raw_days.isdigit() else None
        res = self.settings.search_query(
            q,
            topic=topic,
            days=days,
            search_depth="basic",
            legacy_source=True,
            purpose="source",
        )
        out: list[dict[str, str | None]] = []
        for item in res.get("results") or []:
            title = source_text(item.get("title"), 500)
            raw_link = str(item.get("url") or "").strip()
            if not title or not raw_link:
                continue
            try:
                link = public_url(raw_link)
            except WorkspaceError:
                continue
            out.append(
                {
                    "title": title,
                    "url": link,
                    "published_at": item.get("published_date") or None,
                    "version_tag": None,
                    "excerpt": specific_excerpt(source_text(item.get("content")), title),
                    "excerpt_kind": "search",
                    "search_provider": str(res.get("provider") or ""),
                }
            )
        if not out:
            raise WorkspaceError("本次搜索未取得符合安全地址要求的公开结果", 422)
        return out


def _iter_exc_chain(exc: BaseException | None) -> list[BaseException]:
    chain: list[BaseException] = []
    seen: set[int] = set()
    cur = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        chain.append(cur)
        cur = cur.__cause__ or cur.__context__
    return chain


def _has_tls_error_cause(exc: BaseException | None) -> bool:
    for err in _iter_exc_chain(exc):
        if isinstance(err, ssl.SSLError):
            return True
        msg = str(err).casefold()
        if any(k in msg for k in ("certificate_verify_failed", "ssl:", "sslerror", "tls", "证书校验", "证书验证")):
            return True
    return False


def _classify_collect_outcome(failure: str | None, exc: BaseException | None, entries_count: int) -> str:
    """将单次采集结果精确归类：ok / zero_results / timeout / rate_limited / tls_error / syntax_error / error。"""
    if failure is None or (entries_count == 0 and exc is None and "未取得" in failure):
        return "zero_results" if entries_count == 0 else "ok"
    low = failure.casefold()
    status = getattr(exc, "status", None) if exc is not None else None
    chain = _iter_exc_chain(exc)
    if isinstance(exc, TimeoutError) or any(isinstance(e, (TimeoutError, httpx.TimeoutException)) for e in chain) or status in (408, 504) or any(k in low for k in ("超时", "timeout", "timed out")):
        return "timeout"
    if status == 429 or any(k in low for k in ("429", "限流", "rate limit", "too many requests")):
        return "rate_limited"
    if _has_tls_error_cause(exc) or any(k in low for k in ("tls", "ssl", "certificate", "证书")):
        return "tls_error"
    if any(isinstance(e, (httpx.ConnectError, httpx.NetworkError, httpx.ProtocolError, OSError)) for e in chain) or any(k in low for k in ("连接失败", "dns", "connection", "connecterror", "network")):
        return "error"
    if "来源返回 http " in low and "http 400" not in low:
        return "error"
    if status in (400, 422) or any(k in low for k in ("语法", "syntax", "bad request", "invalid query", "400", "解析失败")):
        return "syntax_error"
    return "error"


SourceAdapterFactory = Callable[[Any], FeedAdapter]
SOURCE_ADAPTER_REGISTRY: PluginRegistry[SourceAdapterFactory] = PluginRegistry("source_adapter")


def _register_builtin_source_adapters() -> None:
    builtins: dict[str, SourceAdapterFactory] = {
        "rss": lambda _settings: PublicFeedAdapter(),
        "web": lambda _settings: PublicWebAdapter(),
        "academic_arxiv": lambda _settings: ArxivAdapter(),
        "openalex": lambda _settings: OpenAlexAdapter(),
        "pubmed_eutils": lambda _settings: PubMedEutilsAdapter(),
        "git_releases": lambda _settings: GitReleasesAdapter(),
        "tavily_search": lambda settings: TavilySearchAdapter(settings),
    }
    for name, factory in builtins.items():
        if name not in SOURCE_ADAPTER_REGISTRY:
            SOURCE_ADAPTER_REGISTRY.register(name, factory)


_register_builtin_source_adapters()


def register_source_adapter(name: str, factory: SourceAdapterFactory, *, replace: bool = False) -> None:
    """向全局源采集适配器注册表注册自定义协议适配器（热扩展无需修改 sources.py）。"""
    SOURCE_ADAPTER_REGISTRY.register(name, factory, override=replace)


def list_source_adapters() -> list[str]:
    return [*SOURCE_ADAPTER_REGISTRY.names(), *PROVIDERS.keys()]


class SourceStore:
    def __init__(
        self,
        workspace: WorkspaceStore,
        adapter: FeedAdapter | None = None,
        settings: Any = None,
    ):
        self.workspace = workspace
        self.custom_adapter = adapter
        self.settings = settings
        self._adapters: dict[str, FeedAdapter] = {
            name: (adapter or factory(settings))
            for name, factory in SOURCE_ADAPTER_REGISTRY.items()
        }
        for name, provider in PROVIDERS.items():
            self._adapters[name] = LicensedAdapter(provider, _https_get, public_url)
        self._collect_hooks: list[Callable[[dict[str, Any]], None]] = []

    def register_adapter(self, name: str, adapter: FeedAdapter, *, replace: bool = True) -> None:
        key = name.strip()
        if not key:
            raise WorkspaceError("适配器名称不能为空", 422)
        if not replace and key in self._adapters:
            raise WorkspaceError(f"采集适配器已存在：{key}", 409)
        self._adapters[key] = adapter

    def list_adapter_names(self) -> list[str]:
        return list(self._adapters.keys())

    def get_adapters(self) -> dict[str, FeedAdapter]:
        return {name: adapter for name, adapter in self._adapters.items() if name not in PROVIDERS}

    def licensed_provider_status(self) -> list[dict[str, Any]]:
        result = []
        with self.workspace.connection() as db:
            for name, provider in PROVIDERS.items():
                credentials = self.settings.licensed_credentials(db, name) if self.settings else Credentials()
                result.append({
                    "adapter": name, "title": provider.title, "access": provider.access,
                    "documentation": provider.documentation,
                    "accepts_institution_token": bool(provider.institution_header),
                    "key_configured": bool(credentials.api_key),
                    "institution_token_configured": bool(credentials.institution_token),
                })
        return result

    def set_licensed_credentials(self, adapter: str, credentials: Credentials) -> dict[str, Any]:
        provider_for(adapter)
        if self.settings is None:
            raise WorkspaceError("本机密钥存储不可用", 503)
        with self.workspace.connection(write=True) as db:
            current = self.settings.licensed_credentials(db, adapter)
            if current != credentials or not credentials.api_key:
                db.execute(
                    """UPDATE source_startups SET status='cancelled',error='数据库凭据已变更'
                       WHERE status IN ('queued','retry')
                         AND source_id IN (SELECT id FROM feed_sources WHERE adapter=?)""",
                    (adapter,),
                )
                db.execute(
                    """UPDATE feed_sources SET revision_id=lower(hex(randomblob(16))),
                       status=CASE WHEN status='pending' THEN 'pending' ELSE 'paused' END,
                       sampled_at=NULL,last_error=NULL,next_run_at=NULL,failures=0,lease_token=NULL,lease_until=NULL
                       WHERE adapter=?""",
                    (adapter,),
                )
                self.settings.write_licensed_credentials(db, adapter, credentials)
        return next(item for item in self.licensed_provider_status() if item["adapter"] == adapter)

    def _require_licensed_key(self, db: Any, adapter: str) -> Credentials:
        credentials = self.settings.licensed_credentials(db, adapter) if self.settings else Credentials()
        if not credentials.api_key:
            raise WorkspaceError("请先在知识源设置中配置数据库 API Key", 409)
        return credentials

    def add_collect_hook(self, hook: Callable[[dict[str, Any]], None]) -> None:
        self._collect_hooks.append(hook)

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS feed_sources (id TEXT PRIMARY KEY, revision_id TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL UNIQUE, domain TEXT NOT NULL, status TEXT NOT NULL, interval_hours INTEGER NOT NULL, last_error TEXT, last_run_at TEXT, next_run_at TEXT, sampled_at TEXT, lease_token TEXT, lease_until TEXT, failures INTEGER NOT NULL DEFAULT 0, adapter TEXT NOT NULL DEFAULT 'rss', locked INTEGER NOT NULL DEFAULT 0, config_json TEXT NOT NULL DEFAULT '{}')"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS source_collect_outcomes (id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL, outcome TEXT NOT NULL, detail TEXT, recorded_at TEXT NOT NULL)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_source_collect_outcomes_src_at ON source_collect_outcomes(source_id, recorded_at DESC)" 
            )
            cols = {r[1] for r in db.execute("PRAGMA table_info(feed_sources)")}
            if "adapter" not in cols:
                db.execute("ALTER TABLE feed_sources ADD COLUMN adapter TEXT NOT NULL DEFAULT 'rss'")
            if "locked" not in cols:
                db.execute("ALTER TABLE feed_sources ADD COLUMN locked INTEGER NOT NULL DEFAULT 0")
            if "config_json" not in cols:
                db.execute("ALTER TABLE feed_sources ADD COLUMN config_json TEXT NOT NULL DEFAULT '{}'")

            db.execute(
                "CREATE TABLE IF NOT EXISTS feed_candidates (id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES feed_sources(id), title TEXT NOT NULL, url TEXT NOT NULL, published_at TEXT, seen_at TEXT NOT NULL, UNIQUE(source_id,url))"
            )
            candidate_cols = {r[1] for r in db.execute("PRAGMA table_info(feed_candidates)")}
            for name, definition in (
                ("excerpt", "TEXT NOT NULL DEFAULT ''"),
                ("excerpt_kind", "TEXT NOT NULL DEFAULT ''"),
                ("material_revision", "INTEGER NOT NULL DEFAULT 0"),
                ("feed_excerpt", "TEXT"),
                ("feed_content_revision", "INTEGER NOT NULL DEFAULT 0"),
                ("publication_date", "TEXT"),
                ("publication_date_source", "TEXT"),
                ("title_origin", "TEXT NOT NULL DEFAULT ''"),
                ("cover_hash", "TEXT NOT NULL DEFAULT ''"),
                ("cover_kind", "TEXT NOT NULL DEFAULT ''"),
                ("cover_meta", "TEXT NOT NULL DEFAULT ''"),
                ("cover_checked_at", "TEXT"),
                ("cover_version", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if name not in candidate_cols:
                    db.execute(f"ALTER TABLE feed_candidates ADD COLUMN {name} {definition}")
            for doi, (indexed_date, month, source) in PUBLISHER_ISSUES.items():
                db.execute(
                    """UPDATE feed_candidates SET publication_date=?,publication_date_source=?
                       WHERE url=? AND published_at=? AND publication_date IS NULL
                         AND source_id IN (SELECT id FROM feed_sources WHERE adapter='openalex')""",
                    (month, source, f"https://doi.org/{doi}", indexed_date),
                )
            db.execute(
                """CREATE TABLE IF NOT EXISTS source_startups (
                    profile_revision TEXT NOT NULL, url TEXT NOT NULL, payload TEXT NOT NULL,
                    source_id TEXT, status TEXT NOT NULL DEFAULT 'queued', attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt_at TEXT NOT NULL, error TEXT,
                    PRIMARY KEY(profile_revision,url))"""
            )
            db.execute("CREATE INDEX IF NOT EXISTS source_startup_source ON source_startups(source_id)")
            db.execute("CREATE INDEX IF NOT EXISTS feed_due ON feed_sources(status,next_run_at)")
            db.execute("CREATE INDEX IF NOT EXISTS feed_candidate_url ON feed_candidates(url)")
            from mica.core.schema import ensure_shared_schema
            ensure_shared_schema(db)
            open_lineage(db)
            db.execute(
                """CREATE TABLE IF NOT EXISTS supplemental_searches (
                    query_id TEXT PRIMARY KEY, query TEXT NOT NULL, domain TEXT NOT NULL,
                    source_id TEXT, lease_token TEXT, status TEXT NOT NULL,
                    candidate_ids_json TEXT NOT NULL DEFAULT '[]', error TEXT,
                    updated_at TEXT NOT NULL
                )"""
            )

    @staticmethod
    def _row(db: Any, source_id: str, revision_id: str | None = None) -> Any:
        row = db.execute("SELECT * FROM feed_sources WHERE id=?", (source_id,)).fetchone()
        if row is None:
            raise WorkspaceError("来源不存在", 404)
        if revision_id is not None and revision_id != row["revision_id"]:
            raise WorkspaceError("来源版本已变化，请刷新后确认", 409)
        return row

    @staticmethod
    def _clean_keywords(raw: Any) -> list[str]:
        if isinstance(raw, str):
            seq = re.split(r"[,，、\n]+", raw)
        elif isinstance(raw, list):
            seq = [str(x) for x in raw]
        else:
            return []
        out: list[str] = []
        for s in seq:
            t = s.strip()[:80]
            if t and t not in out:
                out.append(t)
            if len(out) >= 30:
                break
        return out

    @staticmethod
    def _kw_match(kw: str, text: str) -> bool:
        k = (kw or "").strip().lower()
        if not k:
            return False
        t = (text or "").lower()
        if re.fullmatch(r"[a-z0-9.\-+_/ ]+", k):
            return bool(re.search(rf"(?<![a-z0-9]){re.escape(k)}(?![a-z0-9])", t))
        return k in t

    @staticmethod
    def _source_config(row: Any) -> dict[str, Any]:
        try:
            cfg = json.loads((row["config_json"] if "config_json" in row.keys() else "{}") or "{}")
        except ValueError:
            return {}
        return cfg if isinstance(cfg, dict) else {}

    @staticmethod
    def _view(db: Any, row: Any) -> dict[str, Any]:
        result = {
            key: row[key]
            for key in (
                "id",
                "revision_id",
                "title",
                "url",
                "domain",
                "status",
                "interval_hours",
                "last_error",
                "last_run_at",
                "next_run_at",
                "sampled_at",
            )
        }
        startup = db.execute(
            "SELECT status,error,next_attempt_at FROM source_startups WHERE source_id=? ORDER BY next_attempt_at DESC LIMIT 1",
            (row["id"],),
        ).fetchone()
        if startup:
            running = startup["status"] in ("queued", "retry") and (row["lease_until"] or "") > _now()
            result.update(
                startup_status="running" if running else startup["status"],
                startup_error=startup["error"],
                startup_next_attempt_at=startup["next_attempt_at"],
            )
        keys = set(row.keys())
        result["adapter"] = row["adapter"] if "adapter" in keys else "rss"
        result["locked"] = bool(row["locked"]) if "locked" in keys else False
        result["failures"] = int(row["failures"]) if "failures" in keys else 0
        cfg = SourceStore._source_config(row)
        kws = cfg.get("keywords")
        result["keywords"] = [str(x) for x in (kws or []) if str(x).strip()]
        if "web_list" in cfg:
            result["web_list"] = cfg["web_list"]
        result["tier"] = str(cfg.get("tier") or "")
        result["source_kind"] = str(cfg.get("source_kind") or "")
        result["origin"] = str(cfg.get("origin") or "")
        result["max_age_days"] = cfg.get("max_age_days")
        result["entry_count"] = db.execute(
            "SELECT COUNT(*) FROM feed_candidates WHERE source_id=?", (row["id"],)
        ).fetchone()[0]
        return result

    def list(self) -> list[dict[str, Any]]:
        with self.workspace.connection() as db:
            return [
                self._view(db, row)
                for row in db.execute("SELECT * FROM feed_sources ORDER BY title,id")
            ]

    def startup_states(self, revision_id: str) -> dict[str, str]:
        with self.workspace.connection() as db:
            return dict(db.execute(
                "SELECT url,status FROM source_startups WHERE profile_revision=?",
                (revision_id,),
            ))

    def startup_progress(self, revision_id: str) -> list[dict[str, Any]]:
        with self.workspace.connection() as db:
            rows = db.execute(
                """SELECT j.url, COALESCE(s.title, json_extract(j.payload, '$.title')) AS title,
                          CASE WHEN j.status IN ('queued','retry') AND s.lease_until>?
                               THEN 'running' ELSE j.status END AS status,
                          s.status AS source_status, j.error, j.next_attempt_at
                   FROM source_startups j LEFT JOIN feed_sources s ON s.id=j.source_id
                   WHERE j.profile_revision=? ORDER BY title,j.url""",
                (_now(), revision_id),
            ).fetchall()
            return [dict(row) for row in rows]

    def add(
        self,
        *,
        title: str,
        domain: str,
        url: str,
        interval_hours: int = 24,
        adapter: str = "rss",
        locked: bool = False,
        keywords: Any = None,
        profile_query: bool = False,
        startup_revision: str | None = None,
        tier: str = "",
        source_kind: str = "",
        origin: str = "",
        web_list: Any = None,
        max_age_days: Any = None,
        connection: Any = None,
    ) -> dict[str, Any]:
        if (
            not isinstance(title, str)
            or not isinstance(domain, str)
            or not title.strip()
            or not domain.strip()
            or max(len(title), len(domain)) > 500
        ):
            raise WorkspaceError("来源标题与领域必须为1至500字符", 422)
        if type(interval_hours) is not int or not 1 <= interval_hours <= 720:
            raise WorkspaceError("采集间隔须为1至720小时", 422)
        if adapter not in self._adapters:
            raise WorkspaceError(f"不支持的采集适配器（支持：{', '.join(self._adapters)}）", 422)
        rules = normalize_web_list(web_list, adapter)
        url = public_url(url)
        if adapter in PROVIDERS:
            if startup_revision:
                raise WorkspaceError("专业数据库需在知识源设置中单独试采并启用", 422)
            if not PROVIDERS[adapter].allows(url):
                raise WorkspaceError("专业数据库地址无效，请用知识源设置中的检索词创建来源", 422)
        elif is_licensed_api_url(url):
            raise WorkspaceError("授权数据库请在知识源设置的「专业数据库」入口登记", 422)
        cleaned_kws = self._clean_keywords(keywords)
        window = _normalize_max_age(max_age_days)
        with (nullcontext(connection) if connection is not None else self.workspace.connection(write=True)) as db:
            if startup_revision:
                job = self._startup(db, startup_revision, url)
                if job["source_id"]:
                    return self._view(db, self._row(db, job["source_id"]))
            if profile_query and (adapter, domain.strip(), url) not in self._approved_profile_queries(db):
                raise WorkspaceError("该定向检索词已变更或未获当前画像授权", 409)
            existing = db.execute("SELECT * FROM feed_sources WHERE url=?", (url,)).fetchone()
            if existing:
                if adapter in PROVIDERS and existing["adapter"] != adapter:
                    raise WorkspaceError("该地址已用其他采集方式登记", 409)
                if rules is not None and (
                    existing["adapter"] != adapter or self._source_config(existing).get("web_list") != rules
                ):
                    raise WorkspaceError("该地址已登记，需在现有来源上更新列表规则后重新试采", 422)
                if startup_revision:
                    db.execute("UPDATE source_startups SET source_id=? WHERE profile_revision=? AND url=?", (existing["id"], startup_revision, url))
                if (profile_query and existing["adapter"] == adapter and existing["domain"] == domain.strip()
                    and not self._source_config(existing).get("profile_query")):
                    cfg = {**self._source_config(existing), "profile_query": True}
                    db.execute("UPDATE feed_sources SET config_json=?,revision_id=? WHERE id=?",
                               (_json(cfg), _id(), existing["id"]))
                    existing = self._row(db, existing["id"])
                return self._view(db, existing)
            source_id = _id()
            cfg: dict[str, Any] = {"keywords": cleaned_kws} if cleaned_kws else {}
            if rules is not None:
                cfg["web_list"] = rules
            if profile_query:
                cfg["profile_query"] = True
            if window:
                cfg["max_age_days"] = window
            proposed = db.execute(
                "SELECT proposal_json FROM discovery_source_decisions WHERE url=? AND state='proposed'", (url,),
            ).fetchone()
            if proposed and proposed[0]:
                direction_id = json.loads(proposed[0]).get("direction_id")
                if direction_id:
                    cfg["learning_direction_id"] = direction_id
            if isinstance(tier, str) and tier.strip():
                cfg["tier"] = tier.strip()[:32]
            if isinstance(source_kind, str) and source_kind.strip():
                cfg["source_kind"] = source_kind.strip()[:32]
            if isinstance(origin, str) and origin.strip():
                cfg["origin"] = origin.strip()[:32]
            db.execute(
                """INSERT INTO feed_sources(
                    id,revision_id,title,url,domain,status,interval_hours,adapter,locked,config_json
                ) VALUES(?,?,?,?,?,'pending',?,?,?,?)""",
                (source_id, _id(), title.strip(), url, domain.strip(), interval_hours, adapter, int(bool(locked)), _json(cfg)),
            )
            set_source_decision(db, url, "registered", source_id=source_id)
            if startup_revision:
                db.execute("UPDATE source_startups SET source_id=? WHERE profile_revision=? AND url=?", (source_id, startup_revision, url))
            return self._view(db, self._row(db, source_id))

    @staticmethod
    def _startup(db: Any, revision: str, url: str) -> Any:
        job = db.execute("SELECT * FROM source_startups WHERE profile_revision=? AND url=?", (revision, url)).fetchone()
        if not job or job["status"] not in ("queued", "retry"):
            raise WorkspaceError("首次采集授权已结束或已撤回", 409)
        return job

    @staticmethod
    def _retry_startup(db: Any, job: Any, error: str, *, blocked: bool, limits: dict) -> None:
        attempts = job["attempts"] + (0 if blocked else 1)
        now = _now()
        if blocked:
            delay = timedelta(minutes=limits["continuation_minutes"])
            retry_at = (datetime.fromisoformat(now) + delay).isoformat(timespec="microseconds")
        else:
            retry_at = _next_collection(now, 1, attempts, limits)
        db.execute(
            """UPDATE source_startups SET attempts=?,status=?,next_attempt_at=?,error=?
               WHERE profile_revision=? AND url=? AND status IN ('queued','retry')
                 AND next_attempt_at=?""",
            (attempts, "failed" if attempts >= 5 else "retry", retry_at, error,
             job["profile_revision"], job["url"], job["next_attempt_at"]),
        )

    @staticmethod
    def _approved_profile_queries(db: Any) -> set[tuple[str, str, str]]:
        row = db.execute(
            "SELECT c.payload FROM profile_active a JOIN profile_configs c USING(revision_id) WHERE a.id=1"
        ).fetchone()
        profile = json.loads(row[0]).get("profile", {}) if row else {}
        return {(source["adapter"], source["domain"], public_url(source["url"])) for source in profile_query_sources(profile)}

    @staticmethod
    def _profile_bound(db: Any, row: Any) -> bool:
        cfg = SourceStore._source_config(row)
        if cfg.get("profile_query"):
            return True
        if cfg.get("origin") != "direction_derived":
            return False
        # Older academic subscriptions stored the generated identity in the approved startup payload.
        candidates = db.execute("SELECT payload FROM source_startups WHERE source_id=?", (row["id"],))
        return any(is_profile_query_source(json.loads(candidate[0])) for candidate in candidates)

    def pause_revoked_profile_queries(self, *, connection: Any = None) -> None:
        with (nullcontext(connection) if connection is not None else self.workspace.connection(write=True)) as db:
            allowed = self._approved_profile_queries(db)
            jobs = db.execute(
                "SELECT profile_revision,url,payload FROM source_startups WHERE status IN ('queued','retry')",
            ).fetchall()
            for job in jobs:
                source = json.loads(job["payload"])
                if is_profile_query_source(source) and (source["adapter"], source["domain"], job["url"]) not in allowed:
                    db.execute("""UPDATE source_startups SET status='cancelled',error='人物画像已撤回该查询授权'
                                WHERE profile_revision=? AND url=?""", (job["profile_revision"], job["url"]))
            rows = db.execute("SELECT * FROM feed_sources WHERE status<>'paused'").fetchall()
            for row in rows:
                if (row["adapter"], row["domain"], row["url"]) not in allowed and self._profile_bound(db, row):
                    db.execute("""UPDATE feed_sources SET revision_id=?,status='paused',next_run_at=NULL,
                               lease_token=NULL,lease_until=NULL,last_error='人物画像已撤回该查询授权' WHERE id=?""",
                               (_id(), row["id"]))
                    set_source_decision(db, row["url"], "revoked", source_id=row["id"])

    def _check_profile_query(self, db: Any, row: Any) -> None:
        if self._profile_bound(db, row) and (row["adapter"], row["domain"], row["url"]) not in self._approved_profile_queries(db):
            raise WorkspaceError("该查询未获当前人物画像授权", 409)

    def set_status(self, source_id: str, *, revision_id: str, active: bool, db: Any | None = None) -> dict[str, Any]:
        def _apply(conn: Any) -> dict[str, Any]:
            row = self._row(conn, source_id, revision_id)
            if active:
                if row["adapter"] in PROVIDERS:
                    self._require_licensed_key(conn, row["adapter"])
                self._check_profile_query(conn, row)
                has_entries = conn.execute("SELECT 1 FROM feed_candidates WHERE source_id=? LIMIT 1", (source_id,)).fetchone()
                if not row["sampled_at"] or row["last_error"] or not has_entries:
                    raise WorkspaceError("启用前须成功试采并确认", 409)
            conn.execute("UPDATE source_startups SET status='cancelled' WHERE source_id=? AND status IN ('queued','retry')", (source_id,))
            conn.execute(
                "UPDATE feed_sources SET revision_id=?,status=?,next_run_at=?,lease_token=NULL,lease_until=NULL WHERE id=?",
                (_id(), "active" if active else "paused", _now() if active else None, source_id),
            )
            set_source_decision(conn, row["url"], "adopted" if active else "revoked", source_id=source_id)
            return self._view(conn, self._row(conn, source_id))

        if db is not None:
            return _apply(db)
        with self.workspace.connection(write=True) as conn:
            return _apply(conn)

    def update_url(
        self,
        source_id: str,
        *,
        revision_id: str,
        url: str,
        db: Any | None = None,
    ) -> str:
        """校验修订号后原子更新知识源 URL，防重复并取消待跑的首次采集，返回新 revision_id。"""
        def _apply(conn: Any) -> str:
            self._row(conn, source_id, revision_id)
            if conn.execute("SELECT id FROM feed_sources WHERE url=? AND id<>?", (url, source_id)).fetchone():
                raise WorkspaceError("改写后的检索地址与已有知识源重复", 409)
            new_rev = _id()
            conn.execute(
                "UPDATE feed_sources SET url=?, revision_id=?, last_error=NULL, failures=0 WHERE id=?",
                (url, new_rev, source_id),
            )
            conn.execute(
                """UPDATE source_startups SET status='cancelled', error='检索词已调优，原首次采集已取消'
                   WHERE source_id=? AND status IN ('queued','retry')""",
                (source_id,),
            )
            return new_rev

        if db is not None:
            return _apply(db)
        with self.workspace.connection(write=True) as conn:
            return _apply(conn)

    def set_lock(self, source_id: str, *, revision_id: str, locked: bool) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            self._row(db, source_id, revision_id)
            db.execute(
                "UPDATE feed_sources SET revision_id=?, locked=? WHERE id=?",
                (_id(), int(bool(locked)), source_id),
            )
            return self._view(db, self._row(db, source_id))

    def update_source(
        self,
        source_id: str,
        *,
        revision_id: str,
        title: str,
        domain: str,
        interval_hours: int,
        keywords: Any = None,
        web_list: Any = _UNCHANGED,
        max_age_days: Any = _UNCHANGED,
    ) -> dict[str, Any]:
        if not title.strip() or not domain.strip() or max(len(title), len(domain)) > 500:
            raise WorkspaceError("来源标题与领域无效", 422)
        if type(interval_hours) is not int or not 1 <= interval_hours <= 720:
            raise WorkspaceError("采集间隔须为1至720小时", 422)
        with self.workspace.connection(write=True) as db:
            row = self._row(db, source_id, revision_id)
            cfg = self._source_config(row)
            rules_changed = False
            if web_list is not _UNCHANGED:
                rules = normalize_web_list(web_list, row["adapter"])
                rules_changed = rules != cfg.get("web_list")
                if rules is None:
                    cfg.pop("web_list", None)
                else:
                    cfg["web_list"] = rules
            cancelled = db.execute(
                """UPDATE source_startups SET status='cancelled', error='来源配置已修改，首次采集已取消'
                   WHERE source_id=? AND status IN ('queued','retry')""",
                (source_id,),
            ).rowcount
            if rules_changed:
                db.execute(
                    """UPDATE feed_sources SET status=CASE WHEN status='paused' THEN 'paused' ELSE 'pending' END,
                       sampled_at=NULL,last_error=NULL,failures=0,lease_token=NULL,lease_until=NULL WHERE id=?""",
                    (source_id,),
                )
            elif cancelled:
                db.execute("UPDATE feed_sources SET lease_token=NULL,lease_until=NULL WHERE id=?", (source_id,))
            if keywords is not None:
                cfg["keywords"] = self._clean_keywords(keywords)
            if max_age_days is not _UNCHANGED:
                if (window := _normalize_max_age(max_age_days)):
                    cfg["max_age_days"] = window
                else:
                    cfg.pop("max_age_days", None)
            next_run = None if rules_changed else row["next_run_at"]
            if next_run and row["last_run_at"] and interval_hours != row["interval_hours"]:
                next_run = _next_collection(row["last_run_at"], interval_hours, row["failures"], read_stage_limits(db, "collection"))
            db.execute(
                """UPDATE feed_sources SET revision_id=?, title=?, domain=?, interval_hours=?,
                   config_json=?, next_run_at=? WHERE id=?""",
                (_id(), title.strip(), domain.strip(), interval_hours, _json(cfg), next_run, source_id),
            )
            if domain.strip() != row["domain"]:
                if self._profile_bound(db, row):
                    raise WorkspaceError("定向来源的所属领域须在人物画像中修改", 409)
                db.execute(
                    "UPDATE feed_candidates SET material_revision=material_revision+1 WHERE source_id=?",
                    (source_id,),
                )
            return self._view(db, self._row(db, source_id))

    def delete_source(self, source_id: str, *, revision_id: str) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            row = self._row(db, source_id, revision_id)
            if bool(row["locked"]):
                raise WorkspaceError("锁定来源受保护，请先解锁再删除", 409)
            db.execute("UPDATE source_startups SET status='cancelled' WHERE source_id=?", (source_id,))
            db.execute("DELETE FROM feed_candidates WHERE source_id=?", (source_id,))
            set_source_decision(db, row["url"], "revoked", source_id=source_id)
            db.execute("DELETE FROM feed_sources WHERE id=?", (source_id,))
        return {"deleted": True, "id": source_id}

    @contextmanager
    def _keep_collection_lease(self, source_id: str, token: str):
        stopped = threading.Event()

        def renew() -> None:
            while not stopped.wait(int(runtime_config.get("collection", "collection_lease_seconds")) / 2):
                try:
                    with self.workspace.connection(write=True) as db:
                        changed = db.execute(
                            """UPDATE feed_sources SET lease_until=?
                               WHERE id=? AND lease_token=? AND lease_until>?""",
                            (_later(_collection_lease_hours()), source_id, token, _now()),
                        ).rowcount
                    if not changed:
                        break
                except Exception:
                    LOGGER.exception("续期知识源采集租约失败")
                    break

        renewal = threading.Thread(target=renew, name="feed-lease", daemon=True)
        renewal.start()
        try:
            yield
        finally:
            stopped.set()
            renewal.join()

    @staticmethod
    def _save_candidates(db: Any, source_id: str, entries: list, ts: str, limit: int) -> tuple[list, int, list[str]]:
        saved_entries, supplemented, candidate_ids = [], 0, []
        seen_urls = set()
        for entry in entries:
            if entry["url"] in seen_urls:
                continue
            seen_urls.add(entry["url"])
            candidate_id = hashlib.sha256(
                (source_id + "\n" + str(entry["url"])).encode()
            ).hexdigest()
            excerpt = (entry.get("excerpt") or "")[:MAX_EXCERPT_CHARS]
            excerpt_kind = (entry.get("excerpt_kind") or "") if excerpt else ""
            feed_excerpt = " ".join(excerpt.split()) if excerpt_kind == "feed" else None
            if len(saved_entries) < limit and db.execute(
                """INSERT OR IGNORE INTO feed_candidates
                   (id,source_id,title,url,published_at,seen_at,excerpt,excerpt_kind,
                    publication_date,publication_date_source,feed_excerpt)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (candidate_id, source_id, entry["title"], entry["url"], entry["published_at"],
                 ts, excerpt, excerpt_kind, entry.get("publication_date"), entry.get("publication_date_source"), feed_excerpt),
            ).rowcount:
                saved_entries.append(entry)
                candidate_ids.append(candidate_id)
                continue
            if "publication_date" in entry and entry["published_at"]:
                db.execute(
                    """UPDATE feed_candidates SET published_at=:published_at,
                           publication_date=COALESCE(:publication_date,publication_date),
                           publication_date_source=COALESCE(:publication_date_source,publication_date_source)
                       WHERE id=:id AND (published_at IS NOT :published_at OR
                           (:publication_date IS NOT NULL AND (publication_date IS NOT :publication_date OR
                            publication_date_source IS NOT :publication_date_source)))""",
                    {**entry, "id": candidate_id},
                )
            elif _entry_date(entry["published_at"]) is not None:
                db.execute("UPDATE feed_candidates SET published_at=? WHERE id=? AND published_at IS NULL",
                           (entry["published_at"], candidate_id))
            if feed_excerpt:
                current = db.execute("SELECT feed_excerpt,excerpt,excerpt_kind FROM feed_candidates WHERE id=?",
                                     (candidate_id,)).fetchone()
                if current is not None:
                    previous = current["feed_excerpt"] or (
                        " ".join(current["excerpt"].split()) if current["excerpt_kind"] == "feed" else ""
                    )
                    if previous and previous != feed_excerpt:
                        supplemented += db.execute(
                            """UPDATE feed_candidates SET title=?,excerpt=?,excerpt_kind='feed',seen_at=?,feed_excerpt=?,
                               feed_content_revision=material_revision+1,material_revision=material_revision+1 WHERE id=?""",
                            (entry["title"], excerpt, ts, feed_excerpt, candidate_id),
                        ).rowcount
                        continue
                    if current["feed_excerpt"] is None:
                        db.execute("UPDATE feed_candidates SET feed_excerpt=? WHERE id=?", (feed_excerpt, candidate_id))
            if excerpt:
                supplemented += db.execute(
                    """UPDATE feed_candidates SET title=?,excerpt=?,excerpt_kind=?,
                           published_at=COALESCE(?,published_at),material_revision=material_revision+1
                       WHERE id=? AND excerpt=''""",
                    (entry["title"], excerpt, excerpt_kind, entry["published_at"], candidate_id),
                ).rowcount
        return saved_entries, supplemented, candidate_ids

    @staticmethod
    def _supplement_scope(db: Any, query_id: str, query: str, direction_id: str,
                          baseline_version: str) -> dict[str, Any] | None:
        from .sleep_review import SleepReview

        flags = SleepReview._sleep_flags(db)
        if not (flags.get("enabled") and flags.get("auto_search")):
            return None
        plan = db.execute(
            """SELECT * FROM sleep_review_queries WHERE id=? AND direction_id=? AND baseline_version=?
               AND query=? AND status='running'""", (query_id, direction_id, baseline_version, query),
        ).fetchone()
        if not plan or not SleepReview._eligible_search(db, plan) or SleepReview._cooling(db, _now()[:10], plan):
            return None
        return approved_search_scope(db, direction_id, baseline_version)

    def collect_supplemental_search(
        self, *, query: str, domain: str, query_id: str, direction_id: str = "", baseline_version: str = "",
    ) -> dict[str, Any]:
        """以调用方任务 ID 幂等补充采集；不改变来源的采集周期或启停状态。"""
        query, domain, query_id = query.strip(), domain.strip(), query_id.strip()
        if not query or not domain or not query_id or max(len(query), len(domain), len(query_id)) > 500:
            raise WorkspaceError("补充检索需要有效的关键词、领域和任务 ID", 422)
        ts, token = _now(), _id()
        base = {"query_id": query_id, "candidate_ids": [], "imported_count": 0}
        with self.workspace.connection(write=True) as db:
            previous = db.execute("SELECT * FROM supplemental_searches WHERE query_id=?", (query_id,)).fetchone()
            if previous:
                if previous["query"] != query or previous["domain"] != domain:
                    raise WorkspaceError("补充检索任务 ID 已绑定其他查询", 409)
                if previous["status"] == "collected":
                    return {**base, "status": "already_collected", "source_id": previous["source_id"],
                            "candidate_ids": json.loads(previous["candidate_ids_json"])}
                running = db.execute(
                    "SELECT 1 FROM feed_sources WHERE id=? AND lease_token=? AND lease_until>?",
                    (previous["source_id"], previous["lease_token"], ts),
                ).fetchone()
                if running:
                    return {**base, "status": "busy", "error": "同一补充检索正在执行"}
            scope = self._supplement_scope(db, query_id, query, direction_id, baseline_version) if direction_id else None
            if direction_id and (not scope or scope["domain"] != domain):
                return {**base, "status": "inactive", "error": "补搜依据或公开检索授权已失效"}
            allowed_url = public_url(query_sources({"discovery_directions": [scope]}, set())[0]["url"]) if scope else None
            limits = read_stage_limits(db, "collection")
            if db.execute("SELECT COUNT(*) FROM feed_sources WHERE lease_until>?", (ts,)).fetchone()[0] >= limits["concurrency"]:
                return {**base, "status": "busy", "error": "采集并发已满"}
            setting = db.execute("SELECT value FROM workspace_settings WHERE key='search'").fetchone()
            search_enabled = self.settings is not None and source_search_enabled(json.loads(setting[0]) if setting else {})
            supp_adapters = supplemental_adapter_names(include_search=search_enabled)
            placeholders = ",".join("?" for _ in supp_adapters)
            candidates = (
                db.execute(
                    f"""SELECT * FROM feed_sources WHERE status='active' AND domain=?
                       AND adapter IN ({placeholders})
                       AND (? IS NULL OR (url=? AND json_extract(config_json,'$.profile_query')=1))
                       AND (lease_until IS NULL OR lease_until<=?)""",
                    (domain, *supp_adapters, allowed_url, allowed_url, ts),
                ).fetchall()
                if supp_adapters else []
            )
            row = min(
                candidates,
                key=lambda r: (get_adapter_cap(r["adapter"]).supplemental_priority, r["id"]),
                default=None,
            )
            if row is None:
                return {**base, "status": "unavailable", "error": "该领域没有可用的已启用搜索或学术检索来源"}
            source_id, adapter_name = row["id"], row["adapter"]
            try:
                if get_adapter_cap(adapter_name).uses_search_budget:
                    search_budget = budget_usage(db, ts[:10], "search")
                    if search_budget["used"] >= search_budget["cap"]:
                        raise BudgetExhausted("search", search_budget["cap"])
            except BudgetExhausted as exc:
                return {**base, "status": "failed", "error": str(exc)}
            db.execute("UPDATE feed_sources SET lease_token=?,lease_until=? WHERE id=?",
                       (token, _later(_collection_lease_hours()), source_id))
            db.execute(
                """INSERT INTO supplemental_searches(query_id,query,domain,source_id,lease_token,status,updated_at)
                   VALUES(?,?,?,?,?,'running',?) ON CONFLICT(query_id) DO UPDATE SET
                   source_id=excluded.source_id,lease_token=excluded.lease_token,status='running',error=NULL,
                   updated_at=excluded.updated_at""", (query_id, query, domain, source_id, token, ts),
            )
            if adapter_name == "tavily_search":
                parts = urlsplit(row["url"])
                params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in {"q", "query"}]
                url = urlunsplit(parts._replace(query=urlencode([*params, ("q", query)])))
            elif adapter_name == "openalex":
                url = "https://api.openalex.org/works?" + urlencode({
                    "search": query, "filter": "is_paratext:false", "sort": "publication_date:desc",
                    "per-page": str(limits["arxiv_results"]),
                })
            elif adapter_name == "pubmed_eutils":
                url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?" + urlencode({
                    "db": "pubmed", "term": query, "retmax": str(limits["arxiv_results"]),
                })
            else:
                url = "https://export.arxiv.org/api/query?" + urlencode({
                    "search_query": "all:" + query, "start": 0, "max_results": limits["arxiv_results"],
                })
        failure, entries = None, []
        options_token = _COLLECTION_OPTIONS.set({**limits, "deadline": time.monotonic() + limits["http_total_timeout_seconds"]})
        try:
            with self._keep_collection_lease(source_id, token):
                entries = self._adapters[adapter_name].fetch(url)
        except (WorkspaceError, BudgetExhausted) as exc:
            failure = str(exc)
        except Exception:
            LOGGER.exception("补充检索失败 query_id=%s", query_id)
            failure = "补充检索发生异常，请稍后重试"
        finally:
            _COLLECTION_OPTIONS.reset(options_token)
        with self.workspace.connection(write=True) as db:
            current = db.execute("SELECT * FROM feed_sources WHERE id=?", (source_id,)).fetchone()
            if current is None or current["lease_token"] != token:
                return {**base, "status": "failed", "error": "补充检索租约已失效"}
            if current["status"] != "active" or current["revision_id"] != row["revision_id"]:
                failure = "补充检索期间来源已变更"
            revoked = bool(direction_id and (not self._supplement_scope(db, query_id, query, direction_id, baseline_version)
                           or (entries and entries[0].get("search_provider") != scope["route"]["provider"])))
            if revoked:
                failure = "补搜期间依据或公开检索授权已失效"
            saved_entries, supplemented, candidate_ids = [], 0, []
            if failure is None:
                new_entries = [entry for entry in entries if not db.execute(
                    "SELECT 1 FROM feed_candidates WHERE url=? LIMIT 1", (entry["url"],),
                ).fetchone()]
                saved_entries, supplemented, candidate_ids = self._save_candidates(
                    db, source_id, new_entries, ts, limits["entries_per_source_run"]
                )
                db.execute(
                    "DELETE FROM feed_candidates WHERE source_id=? AND id NOT IN (SELECT id FROM feed_candidates WHERE source_id=? ORDER BY seen_at DESC,id LIMIT ?)",
                    (source_id, source_id, limits["candidate_retention_limit"]),
                )
            if failure is None:
                record_batch(
                    db, batch_id=query_id, kind="supplement", source_id=source_id,
                    provider=str(entries[0].get("search_provider") or adapter_name) if entries else adapter_name,
                    direction_id=direction_id, domain=domain, query=query,
                    query_id=query_version(direction_id, domain, scope["route"]["version"] if scope else adapter_name, query),
                    profile_revision=scope["profile_revision"] if scope else None, collected_at=ts,
                    hits=collected_material(db, source_id, entries, excerpt_cap=MAX_EXCERPT_CHARS,
                                            bind_urls={entry["url"] for entry in saved_entries}),
                    result={"imported": len(saved_entries), "returned": len(entries)},
                )
            status = "inactive" if revoked else "failed" if failure else "collected"
            db.execute(
                "UPDATE supplemental_searches SET status=?,candidate_ids_json=?,error=?,lease_token=NULL,updated_at=? WHERE query_id=? AND lease_token=?",
                (status, _json(candidate_ids), failure, _now(), query_id, token),
            )
            db.execute("UPDATE feed_sources SET lease_token=NULL,lease_until=NULL WHERE id=? AND lease_token=?", (source_id, token))
            result = {**base, "status": status, "source_id": source_id, "candidate_ids": candidate_ids,
                      "imported_count": len(saved_entries), "supplemented_count": supplemented, "error": failure,
                      "source": self._view(db, self._row(db, source_id))}
            runlog.log("COLLECT", adapter_name, "✗" if failure else "ok", query_id=query_id,
                       source=row["title"][:40], fetched=len(entries), new=len(saved_entries), error=failure)
        if saved_entries:
            for hook in self._collect_hooks:
                hook({**result, "entries": saved_entries})
        return result

    def trial_fetch(self, source_id: str, trial_url: str) -> list[dict[str, Any]]:
        """零副作用只读试采：按临时 URL 调用适配器抓取样本，不写库、不推进游标、不写去重或简报。"""
        with self.workspace.connection() as db:
            row = self._row(db, source_id)
            adapter_name = row["adapter"] if "adapter" in row.keys() else "rss"
            source_config = self._source_config(row)
            if self.settings is not None and adapter_name == "tavily_search":
                search_row = db.execute("SELECT value FROM workspace_settings WHERE key='search'").fetchone()
                search = json.loads(search_row[0]) if search_row else {}
                if not source_search_enabled(search):
                    raise WorkspaceError("公开搜索授权已撤回或关闭，已阻止试采外发请求", 409)
            if source_config.get("external_fetch_revoked") or (
                self.settings is not None
                and hasattr(self.settings, "is_local_external_forbidden")
                and self.settings.is_local_external_forbidden()
                and source_config.get("require_external_auth")
            ):
                raise WorkspaceError("外发抓取授权已撤回，已阻止试采外发请求", 409)
            web_list = source_config.get("web_list")
            limits = read_stage_limits(db, "collection")
            credentials = self._require_licensed_key(db, adapter_name) if adapter_name in PROVIDERS else None
        adapter = self._adapters.get(adapter_name, self._adapters["rss"])
        options_token = _COLLECTION_OPTIONS.set({
            **limits,
            "deadline": time.monotonic() + limits["http_total_timeout_seconds"],
            "max_age_days": source_config.get("max_age_days"),
        })
        try:
            if credentials is not None and isinstance(adapter, LicensedAdapter):
                return _apply_time_window(adapter.fetch_authorized(trial_url, credentials))
            return fetch_source(adapter, trial_url, adapter_name=adapter_name, web_list=web_list)
        finally:
            _COLLECTION_OPTIONS.reset(options_token)

    def collect(
        self,
        source_id: str,
        *,
        revision_id: str | None = None,
        sample: bool = False,
        scheduled: bool = False,
        daily_slot: str | None = None,
        startup_revision: str | None = None,
        confirm_licensed_sample: bool = False,
    ) -> dict[str, Any]:
        ts, token = _now(), _id()
        from .profile import ProfileStore

        credentials = None
        with self.workspace.connection(write=True) as db:
            row = self._row(db, source_id, revision_id)
            if startup_revision:
                job = self._startup(db, startup_revision, row["url"])
                if job["next_attempt_at"] > ts:
                    raise WorkspaceError("首次采集等待下次尝试", 409)
                if row["status"] not in ("pending", "ready"):
                    raise WorkspaceError("来源状态已变化，首次采集授权已结束", 409)
            if scheduled and (
                row["status"] != "active"
                or not row["next_run_at"]
                or row["next_run_at"] > ts
                or (daily_slot is not None and not row["failures"] and (row["last_run_at"] or "") >= daily_slot)
            ):
                return {"source": self._view(db, row), "imported_count": 0}
            if not sample and row["status"] != "active":
                raise WorkspaceError("请先确认启用来源后再采集", 409)
            if row["adapter"] in PROVIDERS:
                if startup_revision or (sample and not confirm_licensed_sample):
                    raise WorkspaceError("试采会使用数据库接口额度，请在设置中单独确认", 422)
                try:
                    credentials = self._require_licensed_key(db, row["adapter"])
                except WorkspaceError:
                    if not scheduled:
                        raise
                    db.execute(
                        """UPDATE feed_sources SET status='paused',revision_id=?,sampled_at=NULL,
                           next_run_at=NULL,lease_token=NULL,lease_until=NULL,last_error=? WHERE id=?""",
                        (_id(), "数据库 API Key 不可用，请重新配置并试采", source_id),
                    )
                    return {"source": self._view(db, self._row(db, source_id)), "imported_count": 0, "skipped": "key_required"}
            self._check_profile_query(db, row)
            if row["lease_until"] and row["lease_until"] > ts:
                raise WorkspaceError("来源正在采集中", 409)
            limits = read_stage_limits(db, "collection")
            concurrency = limits["concurrency"]
            day = ts[:10]
            if db.execute("SELECT COUNT(*) FROM feed_sources WHERE lease_until>?", (ts,)).fetchone()[0] >= concurrency:
                raise WorkspaceError(f"已达{concurrency}项采集并发上限，请稍后重试", 409)
            if self.settings is not None and row["adapter"] == "tavily_search":
                search_row = db.execute("SELECT value FROM workspace_settings WHERE key='search'").fetchone()
                search = json.loads(search_row[0]) if search_row else {}
                if not source_search_enabled(search):
                    if scheduled:
                        return {"source": self._view(db, row), "imported_count": 0, "skipped": "search_disabled"}
                    raise WorkspaceError("公开搜索已关闭；来源配置保持不变", 409)
                search_budget = budget_usage(db, day, "search")
                if search_budget["used"] >= search_budget["cap"]:
                    raise BudgetExhausted("search", search_budget["cap"])
            pre_cfg = self._source_config(row)
            if pre_cfg.get("external_fetch_revoked") or (
                self.settings is not None
                and hasattr(self.settings, "is_local_external_forbidden")
                and self.settings.is_local_external_forbidden()
                and pre_cfg.get("require_external_auth")
            ):
                if scheduled:
                    return {"source": self._view(db, row), "imported_count": 0, "skipped": "outbound_revoked", "attempted": False}
                raise WorkspaceError("外发抓取授权已撤回，已阻止发出新请求", 409)
            db.execute(
                "UPDATE feed_sources SET lease_token=?,lease_until=? WHERE id=?",
                (token, _later(_collection_lease_hours()), source_id),
            )
            url = row["url"]
            adapter_name = row["adapter"] if "adapter" in row.keys() else "rss"
            source_config = self._source_config(row)
            web_list = source_config.get("web_list")
            bound = ProfileStore._active(db) or {}
            route = search_route(db) if adapter_name == "tavily_search" else None
            query = source_query(url, adapter_name)
            prof = bound.get("profile", {})
            direction_id = (source_direction(prof, row["domain"], query, adapter_name)
                            if source_config.get("profile_query") else "")
            if direction_id and (parse_qs(urlsplit(url).query).get("topic") != ["general"]
                                 or parse_qs(urlsplit(url).query).get("days") or source_config.get("keywords")):
                direction_id = ""  # Only the exact direction route is comparable to the draft trial.
            source_version = query_version(direction_id, row["domain"], route["version"], query) if direction_id else version_of(
                row["domain"], adapter_name, url, source_config,
            )
            if not direction_id and adapter_name != "tavily_search":
                assigned = source_config.get("learning_direction_id")
                direction_id = next((d["id"] for d in prof.get("discovery_directions", [])
                                     if d["id"] == assigned and d["domain"] == row["domain"]), "")

        adapter = self._adapters.get(adapter_name, self._adapters["rss"])
        failure, failure_exc, entries = None, None, []
        collect_t0 = time.monotonic()
        options_token = _COLLECTION_OPTIONS.set({
            **limits,
            "deadline": time.monotonic() + limits["http_total_timeout_seconds"],
            "max_age_days": source_config.get("max_age_days"),
        })
        try:
            with self._keep_collection_lease(source_id, token):
                if credentials is not None and isinstance(adapter, LicensedAdapter):
                    entries = _apply_time_window(adapter.fetch_authorized(url, credentials))
                else:
                    entries = fetch_source(adapter, url, adapter_name=adapter_name, web_list=web_list)
        except BudgetExhausted:
            with self.workspace.connection(write=True) as db:
                db.execute("UPDATE feed_sources SET lease_token=NULL,lease_until=NULL WHERE id=? AND lease_token=?", (source_id, token))
            raise
        except WorkspaceError as exc:
            failure, failure_exc = str(exc), exc
        except TimeoutError as exc:
            failure, failure_exc = f"采集请求超时: {exc}", exc
        except Exception as exc:
            failure, failure_exc = "采集器发生异常；未保存本次结果，请稍后重试", exc
        finally:
            _COLLECTION_OPTIONS.reset(options_token)

        with self.workspace.connection(write=True) as db:
            row = self._row(db, source_id)
            if row["lease_token"] != token:
                return {"source": self._view(db, row), "imported_count": 0, "stale_discarded": True, "attempted": True}
            cur_cfg = self._source_config(row)
            stale_cfg = (
                row["url"] != url
                or (not sample and row["status"] != "active")
                or bool(cur_cfg.get("external_fetch_revoked"))
            )
            if stale_cfg:
                db.execute(
                    "UPDATE feed_sources SET lease_token=NULL,lease_until=NULL WHERE id=? AND lease_token=?",
                    (source_id, token),
                )
                return {
                    "source": self._view(db, self._row(db, source_id)),
                    "imported_count": 0,
                    "stale_discarded": True,
                    "attempted": True,
                }
            startup = self._startup(db, startup_revision, row["url"]) if startup_revision else None
            try:
                self._check_profile_query(db, row)
            except WorkspaceError as exc:
                failure = str(exc)
            actual_provider = str(entries[0].get("search_provider") or adapter_name) if entries else adapter_name
            if route and entries and (actual_provider != route["provider"] or search_route(db) != route):
                failure = "采集期间公开搜索配置已变更"
            saved_entries = []
            supplemented = 0
            if failure is None:
                src_kws = [
                    str(x).strip()
                    for x in (self._source_config(row).get("keywords") or [])
                    if str(x).strip()
                ]
                save_entries = entries if not src_kws else [
                    entry for entry in entries if any(
                        self._kw_match(keyword, f"{entry.get('title') or ''} {entry.get('excerpt') or ''}")
                        for keyword in src_kws
                    )
                ]
                if sample and not save_entries:
                    failure = "试采未取得匹配条目" if src_kws else "试采未取得可用条目"
                entry_limit = limits["initial_entries_per_source"] if sample else limits["entries_per_source_run"]
                saved_entries, supplemented, _ = self._save_candidates(
                    db, source_id, save_entries, ts, entry_limit
                )
                db.execute(
                    "DELETE FROM feed_candidates WHERE source_id=? AND id NOT IN (SELECT id FROM feed_candidates WHERE source_id=? ORDER BY seen_at DESC,id LIMIT ?)",
                    (source_id, source_id, limits["candidate_retention_limit"]),
                )
            if failure is None:
                record_batch(
                    db, batch_id=token, kind="source_trial" if sample else "collection", source_id=source_id,
                    provider=actual_provider, direction_id=direction_id, domain=row["domain"], query=query,
                    query_id=source_version, profile_revision=bound.get("revision_id"), collected_at=ts,
                    hits=collected_material(db, source_id, entries, excerpt_cap=MAX_EXCERPT_CHARS,
                                            bind_urls={entry["url"] for entry in save_entries}),
                    result={"imported": len(saved_entries), "returned": len(entries)},
                )
            failures = row["failures"] + 1 if failure else 0
            status = (
                "ready"
                if sample and failure is None and row["status"] == "pending"
                else row["status"]
            )
            if startup:
                if failure is None:
                    status = "active"
                    set_source_decision(db, row["url"], "adopted", source_id=source_id)
                    db.execute(
                        "UPDATE source_startups SET status='complete',error=NULL WHERE profile_revision=? AND url=?",
                        (startup_revision, row["url"]),
                    )
                else:
                    self._retry_startup(db, startup, failure, blocked=False, limits=limits)
            # 手动/试采不推进定时节奏：next_run 只由定时采集重算，避免手动全量把窗口节流推走一天
            if status != "active":
                next_run = None
            elif not scheduled and row["next_run_at"]:
                next_run = row["next_run_at"]
            else:
                next_run = _next_collection(_now(), row["interval_hours"], failures, limits)
            # 配置修订号与运行态解耦：仅当状态流转或首次试采成功时推进 revision_id，
            # 正常周期/手动采集不改变配置版本，避免阻断后续调优撤回。
            next_revision_id = _id() if (status != row["status"] or (sample and failure is None)) else row["revision_id"]
            db.execute(
                "UPDATE feed_sources SET revision_id=?,status=?,last_error=?,last_run_at=?,next_run_at=?,sampled_at=?,failures=?,lease_token=NULL,lease_until=NULL WHERE id=?",
                (
                    next_revision_id,
                    status,
                    failure,
                    ts,
                    next_run,
                    ts if sample and not failure else row["sampled_at"],
                    failures,
                    source_id,
                ),
            )
            outcome = _classify_collect_outcome(failure, failure_exc, len(entries))
            db.execute(
                "INSERT INTO source_collect_outcomes (source_id, outcome, detail, recorded_at) VALUES (?, ?, ?, ?)",
                (source_id, outcome, (failure or "")[:240], ts),
            )
            result = {
                "source": self._view(db, self._row(db, source_id)),
                "imported_count": len(saved_entries),
                "supplemented_count": supplemented,
                "batch_id": token if failure is None else None,
                "outcome": outcome,
                "scheduled": bool(scheduled),
                "attempted": True,
            }
            runlog.log("COLLECT", adapter_name, "ok" if failure is None else "✗",
                       source=row["title"][:40], adapter=adapter_name,
                       fetched=len(entries), new=len(saved_entries), enriched=supplemented,
                       error=failure[:120] if failure else None,
                       dur=f"{time.monotonic() - collect_t0:.1f}s")

        if saved_entries:
            for hook in self._collect_hooks:
                hook({**result, "entries": saved_entries})
        return result

    def run_startups(self, *, limit: int = 4) -> None:
        """只推进首次明确批准的订阅，沿用采集租约与预算；网络工作留在后台。"""
        now = _now()
        with self.workspace.connection() as db:
            jobs = db.execute(
                """SELECT j.* FROM source_startups j LEFT JOIN feed_sources s ON s.id=j.source_id
                   WHERE j.status IN ('queued','retry') AND j.next_attempt_at<=?
                     AND (s.lease_until IS NULL OR s.lease_until<=?)
                   ORDER BY j.next_attempt_at,j.url LIMIT ?""",
                (now, now, min(max(limit, 0), 4)),
            ).fetchall()
        if jobs:
            self.pause_revoked_profile_queries()
        for job in jobs:
            source_id = job["source_id"]
            try:
                if not source_id:
                    src = json.loads(job["payload"])
                    source = self.add(
                        title=src["title"], domain=src["domain"], url=job["url"],
                        interval_hours=src["interval_hours"], adapter=src["adapter"], keywords=src["keywords"],
                        profile_query=is_profile_query_source(src), startup_revision=job["profile_revision"],
                        tier=src.get("tier", ""), source_kind=src.get("source_kind", ""), origin=src.get("origin", ""),
                        web_list=src.get("web_list"),
                    )
                    source_id = source["id"]
                with self.workspace.connection(write=True) as db:
                    current = self._row(db, source_id)
                    if current["status"] in ("paused", "active"):
                        status = "complete" if current["status"] == "active" else "cancelled"
                        db.execute(
                            """UPDATE source_startups SET status=?,error=NULL
                               WHERE profile_revision=? AND url=? AND status IN ('queued','retry')""",
                            (status, job["profile_revision"], job["url"]),
                        )
                        continue
                self.collect(
                    source_id, revision_id=current["revision_id"], sample=True,
                    startup_revision=job["profile_revision"],
                )
            except (WorkspaceError, ValueError, TypeError) as exc:
                # 预算与并发阻塞不消耗失败次数；保留至下轮或下一预算日。
                blocked = isinstance(exc, BudgetExhausted) or (isinstance(exc, WorkspaceError) and exc.status == 409)
                with self.workspace.connection(write=True) as db:
                    limits = read_stage_limits(db, "collection")
                    self._retry_startup(db, job, str(exc), blocked=blocked, limits=limits)

    def enqueue_startup(self, source_id: str, *, profile_revision: str = "manual") -> bool:
        """为新增的待试采普通源写入首次试采队列（幂等跳过已存在任务或专业库）。"""
        now = _now()
        with self.workspace.connection(write=True) as db:
            row = self._row(db, source_id)
            if row["status"] != "pending" or row["adapter"] in PROVIDERS:
                return False
            payload = {
                "title": row["title"],
                "domain": row["domain"],
                "url": row["url"],
                "interval_hours": row["interval_hours"],
                "adapter": row["adapter"],
                **self._source_config(row),
            }
            cur = db.execute(
                """INSERT OR IGNORE INTO source_startups(profile_revision,url,payload,source_id,next_attempt_at)
                   VALUES(?,?,?,?,?)""",
                (profile_revision or "manual", row["url"], _json(payload), source_id, now),
            )
            return cur.rowcount == 1

    def _due_candidates(self, db: Any, now: str, daily_slot: str | None) -> list[str]:
        """共享到期源过滤：统一剔除不可用搜索源与外发撤回源，供 run_due 与定时攒批判断复用。"""
        search_enabled = True
        if self.settings is not None:
            row = db.execute("SELECT value FROM workspace_settings WHERE key='search'").fetchone()
            search_budget = budget_usage(db, now[:10], "search")
            search_enabled = source_search_enabled(json.loads(row[0]) if row else {}) and search_budget["used"] < search_budget["cap"]
        forbid_local = bool(
            self.settings is not None
            and hasattr(self.settings, "is_local_external_forbidden")
            and self.settings.is_local_external_forbidden()
        )
        rows = db.execute(
            """SELECT id, config_json FROM feed_sources
               WHERE status='active' AND next_run_at<=?
                 AND (lease_until IS NULL OR lease_until<=?)
                 AND (? IS NULL OR failures>0 OR last_run_at IS NULL OR last_run_at<?)
                 AND (adapter<>'tavily_search' OR ?)
               ORDER BY next_run_at,id""",
            (now, now, daily_slot, daily_slot, search_enabled),
        ).fetchall()
        out: list[str] = []
        for r in rows:
            cfg = self._source_config(r)
            if cfg.get("external_fetch_revoked") or (forbid_local and cfg.get("require_external_auth")):
                continue
            out.append(r["id"])
        return out

    def has_due_sources(self, daily_slot: str | None = None) -> bool:
        """当前定时档位是否还有正在采集或待轮询的到期可执行源。"""
        now = _now()
        with self.workspace.connection() as db:
            if db.execute("SELECT 1 FROM feed_sources WHERE status='active' AND lease_until>? LIMIT 1", (now,)).fetchone():
                return True
            return bool(self._due_candidates(db, now, daily_slot))

    def run_due(self, *, limit: int = 4, daily_slot: str | None = None) -> dict[str, int]:
        now = _now()
        with self.workspace.connection() as db:
            ids = self._due_candidates(db, now, daily_slot)[:min(max(limit, 0), 100)]
        counts = {"due": len(ids), "attempted": 0, "succeeded": 0, "budget_skipped": 0}
        for index, source_id in enumerate(ids):
            try:
                result = self.collect(source_id, scheduled=True, daily_slot=daily_slot)
            except BudgetExhausted:
                counts["budget_skipped"] += 1
            except WorkspaceError:
                continue
            else:
                counts["attempted"] += int(bool(result.get("attempted")))
                counts["succeeded"] += int(bool(result.get("batch_id")))
        return counts

    def candidates(self, source_id: str) -> list[dict[str, Any]]:
        with self.workspace.connection() as db:
            self._row(db, source_id)
            return [
                dict(row)
                for row in db.execute(
                    """SELECT id,title,url,COALESCE(publication_date,published_at) AS published_at,
                              publication_date_source,seen_at,excerpt,excerpt_kind FROM feed_candidates
                       WHERE source_id=? ORDER BY seen_at DESC,id LIMIT 100""",
                    (source_id,),
                )
            ]

    def keep(self, source_id: str, candidate_id: str, *, topics: list[str] | None = None,
             include_reading_binding: bool = False) -> dict[str, Any]:
        with self.workspace.connection() as db:
            source = self._row(db, source_id)
            row = db.execute(
                "SELECT * FROM feed_candidates WHERE source_id=? AND id=?",
                (source_id, candidate_id),
            ).fetchone()
            if row is None:
                raise WorkspaceError("候选条目不存在", 404)
        text = "\n".join(
            (
                "公开来源线索，内容与出处待核对。",
                row["title"],
                row["url"],
                "来源日期 " + (row["publication_date"] or row["published_at"] or "未提供"),
            )
        )
        if row["publication_date_source"]:
            text += "\n日期依据 " + row["publication_date_source"]
        if row["excerpt"]:
            text += "\n\n来源短摘：\n" + row["excerpt"]
        item = self.workspace.import_item(
            filename=f"feed-{candidate_id}.txt",
            title=row["title"],
            domain=source["domain"],
            media_type="text/plain",
            data=text.encode("utf-8"),
            text=text,
            origin="feed_metadata",
            origin_url=row["url"],
            visibility="public_source",
            topics=topics,
        )
        if include_reading_binding:
            return {"item": item, "reading_candidate_id": row["id"],
                    "reading_material_revision": row["material_revision"]}
        return item


MAX_EXTRA_KEYWORDS = 4  # 每个补充关键字各多一次联网检索，封顶控制单次深挖的检索次数


def normalize_keywords(raw: Any) -> list[str]:
    """补充关键字：去空白、大小写不敏感去重；超上限报错而不是悄悄截断。"""
    out: list[str] = []
    for item in raw if isinstance(raw, list) else []:
        text = str(item).strip()
        if text and text.casefold() not in {k.casefold() for k in out}:
            out.append(text)
    if len(out) > MAX_EXTRA_KEYWORDS:
        raise WorkspaceError(f"补充关键字最多 {MAX_EXTRA_KEYWORDS} 个", 422)
    return out


def _public_branch_clause(db: Any) -> str:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='topic_research_scope'").fetchone():
        return "1"
    return """NOT EXISTS (SELECT 1 FROM topic_research_scope s
        WHERE s.branch_id=domain_branches.id AND json_extract(s.scope_json,'$.private'))"""


def list_active_domain_branches(
    db: Any,
    *,
    domain: str = "",
    locked_only: bool = False,
    has_baseline: bool = False,
    order_by: str = "locked DESC, created_at ASC",
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """统一读取未归档活跃专题，兼容缺省列的旧测试表结构。"""
    cols = {r[1] for r in db.execute("PRAGMA table_info(domain_branches)").fetchall()}
    if not cols or (has_baseline and "baseline_page_id" not in cols):
        return []
    clauses: list[str] = []
    params: list[Any] = []
    if "archived_at" in cols:
        clauses.append("archived_at IS NULL")
    clauses.append(_public_branch_clause(db))
    if domain:
        clauses.append("domain=?")
        params.append(domain)
    if locked_only:
        clauses.append("locked=1")
    if has_baseline:
        clauses.append("baseline_page_id IS NOT NULL")
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    limit_sql = " LIMIT ?" if limit is not None else ""
    if limit is not None:
        params.append(int(limit))
    rows = db.execute(f"SELECT * FROM domain_branches{where} ORDER BY {order_by}{limit_sql}", params).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        keys = set(r.keys())
        raw_kws = r["keywords"] if "keywords" in keys else "[]"
        try:
            kws = json.loads(raw_kws or "[]")
        except ValueError:
            kws = []
        out.append({
            "id": r["id"],
            "domain": r["domain"],
            "name": r["name"],
            "locked": bool(r["locked"]),
            "baseline_page_id": r["baseline_page_id"] if "baseline_page_id" in keys else None,
            "keywords": kws if isinstance(kws, list) else [],
            "created_at": r["created_at"],
        })
    return out


class DomainBranchStore:
    """DomainMap 分支管理与基线页关联。"""

    def __init__(self, workspace: WorkspaceStore):
        self.workspace = workspace

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS domain_branches (
                    id TEXT PRIMARY KEY,
                    domain TEXT NOT NULL,
                    name TEXT NOT NULL,
                    locked INTEGER NOT NULL DEFAULT 0,
                    baseline_page_id TEXT,
                    created_at TEXT NOT NULL,
                    keywords TEXT NOT NULL DEFAULT '[]',
                    archived_at TEXT,
                    column_name TEXT NOT NULL DEFAULT '',
                    subtopic_title TEXT NOT NULL DEFAULT '',
                    UNIQUE(domain, name)
                )"""
            )
            cols = {row["name"] for row in db.execute("PRAGMA table_info(domain_branches)")}
            if "keywords" not in cols:
                db.execute("ALTER TABLE domain_branches ADD COLUMN keywords TEXT NOT NULL DEFAULT '[]'")
            if "archived_at" not in cols:
                db.execute("ALTER TABLE domain_branches ADD COLUMN archived_at TEXT")
            if "column_name" not in cols:
                db.execute("ALTER TABLE domain_branches ADD COLUMN column_name TEXT NOT NULL DEFAULT ''")
            if "subtopic_title" not in cols:
                db.execute("ALTER TABLE domain_branches ADD COLUMN subtopic_title TEXT NOT NULL DEFAULT ''")

    @staticmethod
    def _branch(row: Any) -> dict[str, Any]:
        keys = set(row.keys())
        archived_at = row["archived_at"] if "archived_at" in keys else None
        return dict(row) | {
            "locked": bool(row["locked"]),
            "keywords": json.loads((row["keywords"] if "keywords" in keys else "[]") or "[]"),
            "archived_at": archived_at,
            "archived": bool(archived_at),
            "column_name": str(row["column_name"] or "") if "column_name" in keys else "",
            "subtopic_title": str(row["subtopic_title"] or "") if "subtopic_title" in keys else "",
        }

    def list(self, domain: str = "", *, include_archived: bool = False, public_only: bool = False, db: Any = None) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if not include_archived:
            clauses.append("archived_at IS NULL")
        if domain:
            clauses.append("domain=?")
            params.append(domain)
        order = "archived_at IS NOT NULL, created_at, name" if domain else "archived_at IS NOT NULL, domain, created_at, name"
        with (self.workspace.connection() if db is None else nullcontext(db)) as conn:
            if public_only:
                clauses.append(_public_branch_clause(conn))
            where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = conn.execute(f"SELECT * FROM domain_branches{where} ORDER BY {order}", params).fetchall()
        return [self._branch(r) for r in rows]

    def get(self, branch_id: str) -> dict[str, Any] | None:
        with self.workspace.connection() as db:
            row = db.execute("SELECT * FROM domain_branches WHERE id=?", (branch_id,)).fetchone()
        return self._branch(row) if row is not None else None

    def create(
        self,
        *,
        domain: str,
        name: str,
        locked: bool = False,
        keywords: list[str] | None = None,
        column_name: str = "",
        subtopic_title: str = "",
        db: Any = None,
        reject_existing: bool = False,
    ) -> dict[str, Any]:
        domain, name = domain.strip(), name.strip()
        if not domain or not name or max(len(domain), len(name)) > 200:
            raise WorkspaceError("领域与分支名称须为1至200字符", 422)
        clean_kws = normalize_keywords(keywords) if keywords is not None else None
        col_name = (column_name or "").strip()[:200]
        sub_title = (subtopic_title or "").strip()[:200] if col_name else ""
        branch_id = _id()
        ts = _now()
        with (self.workspace.connection(write=True) if db is None else nullcontext(db)) as db:
            existing = db.execute(
                "SELECT * FROM domain_branches WHERE domain=? AND name=?",
                (domain, name),
            ).fetchone()
            if existing:
                if reject_existing:
                    raise WorkspaceError("专题已存在，请刷新专题列表后重试", 409)
                sets: list[str] = []
                params: list[Any] = []
                if existing["archived_at"]:
                    sets.append("archived_at=NULL")
                    if locked:
                        sets.append("locked=1")
                if clean_kws and (existing["archived_at"] or not json.loads(existing["keywords"] or "[]")):
                    sets.append("keywords=?")
                    params.append(json.dumps(clean_kws, ensure_ascii=False))
                if col_name:
                    sets.extend(["column_name=?", "subtopic_title=?"])
                    params.extend([col_name, sub_title])
                if sets:
                    db.execute(f"UPDATE domain_branches SET {', '.join(sets)} WHERE id=?", (*params, existing["id"]))
                    existing = db.execute("SELECT * FROM domain_branches WHERE id=?", (existing["id"],)).fetchone()
                return self._branch(existing)
            db.execute(
                "INSERT INTO domain_branches (id, domain, name, locked, baseline_page_id, created_at, keywords, archived_at, column_name, subtopic_title) "
                "VALUES (?,?,?,?,NULL,?,?,NULL,?,?)",
                (branch_id, domain, name, int(bool(locked)), ts, json.dumps(clean_kws or [], ensure_ascii=False), col_name, sub_title),
            )
            row = db.execute("SELECT * FROM domain_branches WHERE id=?", (branch_id,)).fetchone()
        return self._branch(row)

    def _update(self, branch_id: str, assignment: str, params: tuple[Any, ...], *, allow_archived: bool = False, db: Any = None) -> dict[str, Any]:
        with (self.workspace.connection(write=True) if db is None else nullcontext(db)) as db:
            row = db.execute("SELECT * FROM domain_branches WHERE id=?", (branch_id,)).fetchone()
            if row is None:
                raise WorkspaceError("知识分支不存在", 404)
            if not allow_archived and row["archived_at"]:
                raise WorkspaceError("已归档专题请先恢复追踪后再修改", 409)
            db.execute(f"UPDATE domain_branches SET {assignment} WHERE id=?", (*params, branch_id))
            row = db.execute("SELECT * FROM domain_branches WHERE id=?", (branch_id,)).fetchone()
        return self._branch(row)

    def set_lock(self, branch_id: str, *, locked: bool) -> dict[str, Any]:
        return self._update(branch_id, "locked=?", (int(bool(locked)),))

    def set_keywords(self, branch_id: str, keywords: list[str]) -> dict[str, Any]:
        return self._update(branch_id, "keywords=?", (json.dumps(keywords, ensure_ascii=False),))

    def bind_column(self, branch_id: str, *, column_name: str = "", subtopic_title: str = "") -> dict[str, Any]:
        col = (column_name or "").strip()[:200]
        sub = (subtopic_title or "").strip()[:200] if col else ""
        with self.workspace.connection(write=True) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='topic_research_scope'").fetchone():
                db.execute("""UPDATE topic_research_scope
                    SET scope_json=json_set(scope_json,'$.retired',json('true'))
                    WHERE branch_id=? AND EXISTS (
                        SELECT 1 FROM domain_branches b WHERE b.id=branch_id AND b.column_name<>?)""", (branch_id, col))
            return self._update(branch_id, "column_name=?, subtopic_title=?", (col, sub), allow_archived=True, db=db)

    def attach_baseline(self, domain: str, name: str, page_id: str) -> dict[str, Any]:
        return self._update(self.create(domain=domain, name=name)["id"], "baseline_page_id=?", (page_id,))

    def archive(self, branch_id: str) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            row = db.execute("SELECT * FROM domain_branches WHERE id=?", (branch_id,)).fetchone()
            if row is None:
                raise WorkspaceError("知识分支不存在", 404)
            if bool(row["locked"]):
                raise WorkspaceError("重点追踪专题需先取消钉选再归档", 409)
            if not row["archived_at"]:
                db.execute("UPDATE domain_branches SET archived_at=? WHERE id=?", (_now(), branch_id))
                row = db.execute("SELECT * FROM domain_branches WHERE id=?", (branch_id,)).fetchone()
        return self._branch(row)

    def restore(self, branch_id: str) -> dict[str, Any]:
        return self._update(branch_id, "archived_at=NULL", (), allow_archived=True)

    def delete(self, branch_id: str) -> dict[str, Any]:
        archived = self.archive(branch_id)
        return {"deleted": True, "archived": True, "id": branch_id, "branch": archived}
