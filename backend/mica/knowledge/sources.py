"""多协议公开知识源采集（RSS/Web/arXiv/Git Releases）、领域分支与监视目标。"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import re
import socket
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from contextvars import ContextVar
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any, Callable, Protocol
from urllib.parse import parse_qs, parse_qsl, urlencode, quote, urljoin, urlsplit, urlunsplit

import httpx

from .budgets import BudgetExhausted, FEED_BUDGET_TABLE, reserve_feed, usage as budget_usage
from .discovery_limits import read_stage_limits
from .discovery_preferences import query_sources
from . import runlog
from .search_providers import source_search_enabled
from .source_excerpt import MAX_EXCERPT_CHARS, page_text, source_text, specific_excerpt
from .workspace import WorkspaceError, WorkspaceStore, _json

MAX_FEED_BYTES = 2 * 1024 * 1024
MAX_ENTRIES = 100
FETCH_SECONDS = 20
MAX_REDIRECTS = 3
COLLECTION_LEASE_SECONDS = 60
ADAPTERS = ("rss", "web", "academic_arxiv", "git_releases", "tavily_search")
RSS_READER_USER_AGENT = "Mica/0.1 (public RSS reader)"
LOGGER = logging.getLogger(__name__)
_RESOLVER = ThreadPoolExecutor(max_workers=2, thread_name_prefix="feed-dns")
_DNS_SLOTS = threading.BoundedSemaphore(2)
_COLLECTION_OPTIONS = ContextVar("collection_options", default=None)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _later(hours: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat(timespec="microseconds")


def _id() -> str:
    return uuid.uuid4().hex


def _next_collection(base: str, interval: int, failures: int, limits=None) -> str:
    limits = limits or {"source_backoff_hours": 1, "source_backoff_max_hours": 720}
    hours = max(interval, min(limits["source_backoff_max_hours"], limits["source_backoff_hours"] * 2 ** min(failures, 10))) if failures else interval
    return (datetime.fromisoformat(base) + timedelta(hours=hours)).isoformat(timespec="microseconds")


_LOCAL_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")
_FAKE_IP_NET_V4 = ipaddress.ip_network("198.18.0.0/15")


def _public_address(value: str) -> bool:
    address = ipaddress.ip_address(value)
    return (
        address.is_global
        and not address.is_multicast
        and not address.is_reserved
        and not getattr(address, "sixtofour", None)
        and not getattr(address, "teredo", None)
        and "%" not in value
    )


def _is_fake_ip_tun(value: str) -> bool:
    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        return False
    return isinstance(addr, ipaddress.IPv4Address) and addr in _FAKE_IP_NET_V4


def _configured_http_proxy() -> str | None:
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        raw = (os.environ.get(key) or "").strip()
        if raw.startswith(("http://", "https://")):
            return raw
    return None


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
    max_bytes: int = MAX_FEED_BYTES,
    allow_url: Callable[[str], bool] | None = None,
) -> tuple[bytes, str]:
    options = _COLLECTION_OPTIONS.get() or {}
    timeout_seconds = options.get("http_timeout_seconds", FETCH_SECONDS)
    deadline = time.monotonic() + deadline_seconds if deadline_seconds is not None else None
    if options.get("deadline") is not None:
        deadline = min(deadline, options["deadline"]) if deadline is not None else options["deadline"]

    def check_deadline() -> None:
        if deadline is not None and time.monotonic() >= deadline:
            raise WorkspaceError("公开材料读取超过总时间上限", 422)

    current = public_url(url)
    proxy = _configured_http_proxy()
    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": accept,
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip, identity",
    }
    client = httpx.Client(
        proxy=proxy,
        trust_env=False,
        timeout=float(timeout_seconds),
        follow_redirects=False,
    )
    try:
        for _ in range(MAX_REDIRECTS + 1):
            check_deadline()
            current = public_url(current)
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
                with client.stream("GET", current, headers=request_headers, timeout=request_timeout) as resp:
                    status = resp.status_code
                    challenge_error = WorkspaceError(
                        f"目标网站启用了人机验证/反爬保护（HTTP {status}），无法直接抓取网页。建议改用其官方 RSS/Atom 地址，或新建「网页搜索」源（检索词填 site:{host}）追踪",
                        422,
                    )
                    if (resp.headers.get("cf-mitigated") or "").strip().lower() == "challenge":
                        raise challenge_error
                    if status in (301, 302, 303, 307, 308):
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
                    if length is not None and (
                        not length.isdecimal() or int(length) > max_bytes
                    ):
                        raise WorkspaceError("响应体大小超过安全上限", 422)
                    buf = bytearray()
                    for chunk in resp.iter_bytes(65536):
                        check_deadline()
                        buf.extend(chunk)
                        if len(buf) > max_bytes:
                            raise WorkspaceError("响应体大小超过安全上限", 422)
                    media_type = resp.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    if media_type in ("text/html", "application/xhtml+xml"):
                        head = re.search(rb"<head\b[^>]*>(.*?)</head\s*>", buf, re.I | re.S)
                        if head and (
                            re.search(rb"<title\b[^>]*>\s*Are we human\?\s*</title\s*>", head[1], re.I)
                            and re.search(rb"<script\b[^>]*\s+src\s*=\s*['\"]/_labrador/pow/slow\.js['\"]", head[1], re.I)
                        ):
                            raise challenge_error
                    return bytes(buf), current
            except WorkspaceError:
                raise
            except httpx.TimeoutException as exc:
                raise WorkspaceError("来源读取超时", 422) from exc
            except httpx.HTTPError as exc:
                raise WorkspaceError(
                    f"公开来源连接或 TLS 读取失败 ({type(exc).__name__})", 422
                ) from exc
    finally:
        client.close()
    raise WorkspaceError(f"来源跳转超过 {MAX_REDIRECTS} 次，已拒绝", 422)


class FeedAdapter(Protocol):
    def fetch(self, url: str) -> list[dict[str, str | None]]: ...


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


_NAV_SKIP_TAGS = frozenset({"script", "style", "noscript", "nav", "header", "footer", "aside"})
_ARTICLE_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4"})
_NOISE_PATH_TOKENS = (
    "/tag/", "/tags/", "/category/", "/categories/", "/author/",
    "/login", "/register", "/signin", "/about", "/contact", "/search",
    "/privacy", "/terms", "#", "javascript:", "mailto:",
)


class _ArticleListParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.article_depth = 0
        self.heading_depth = 0
        self.current_href: str | None = None
        self.current_text: list[str] = []
        self.current_in_article = False
        self.current_in_heading = False
        self.links: list[tuple[str, str, bool]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in _NAV_SKIP_TAGS:
            self.skip_depth += 1
            return
        if self.skip_depth > 0:
            return
        if t == "article":
            self.article_depth += 1
        elif t in _ARTICLE_HEADING_TAGS:
            self.heading_depth += 1
        elif t == "a":
            attr_map = {k.lower(): (v or "").strip() for k, v in attrs}
            href = attr_map.get("href", "")
            if href:
                self.current_href = href
                self.current_text = []
                self.current_in_article = self.article_depth > 0
                self.current_in_heading = self.heading_depth > 0

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _NAV_SKIP_TAGS and self.skip_depth > 0:
            self.skip_depth -= 1
            return
        if self.skip_depth > 0:
            return
        if t == "article" and self.article_depth > 0:
            self.article_depth -= 1
        elif t in _ARTICLE_HEADING_TAGS and self.heading_depth > 0:
            self.heading_depth -= 1
        elif t == "a" and self.current_href is not None:
            txt = re.sub(r"\s+", " ", "".join(self.current_text)).strip()
            priority = self.current_in_article or self.current_in_heading
            self.links.append((self.current_href, txt, priority))
            self.current_href = None
            self.current_text = []

    def handle_data(self, data: str) -> None:
        if self.skip_depth == 0 and self.current_href is not None:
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
    # 先收高优先级（article / heading 内链接），再收普通正文长链接
    ordered = sorted(parser.links, key=lambda x: not x[2])
    for raw_href, title, _prio in ordered:
        low_href = raw_href.lower()
        if any(tok in low_href for tok in _NOISE_PATH_TOKENS):
            continue
        title = source_text(title, 300)
        if not _looks_like_article_title(title):
            continue
        try:
            u = public_url(urljoin(base_url, raw_href))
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
    """在原有短摘预算内保留摘要完整句，优先实验结论、限制与机制。"""
    text = source_text(value, MAX_FEED_BYTES)
    if len(text) <= MAX_EXCERPT_CHARS:
        return text
    sentences = re.split(r"(?<=[.!?。！？])\s+(?=[A-Z\u3400-\u9fff])", text)
    def priority(sentence: str) -> int:
        if re.search(r"\b(?:results?|outperforms?|achieves?|reduces?|improves?|accuracy|latency|cost|overhead|limitations?|trade.off|however)\b", sentence, re.I):
            return 0
        if re.search(r"\b(?:propose|introduce|mechanism|framework|method|approach|design)\b", sentence, re.I):
            return 1
        return 2
    selected: list[int] = []
    used = 0
    for index in sorted(range(len(sentences)), key=lambda n: (priority(sentences[n]), n)):
        size = len(sentences[index]) + bool(selected)
        if used + size <= MAX_EXCERPT_CHARS:
            selected.append(index)
            used += size
    # 不制造半句；若原文没有可容纳的完整句，保留既有短摘行为。
    return " ".join(sentences[n] for n in sorted(selected)) or source_text(value)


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
    def parse(body: bytes, url: str) -> list[dict[str, str | None]]:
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
        for entry in root.iter():
            if local(entry.tag) not in ("item", "entry"):
                continue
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
            if not title or not link:
                continue
            try:
                link = public_url(urljoin(url, link))
            except WorkspaceError:
                continue
            results.append(
                {
                    "title": title,
                    "url": link,
                    "published_at": fields.get("published")
                    or fields.get("pubDate")
                    or fields.get("updated")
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
            if len(results) == MAX_ENTRIES:
                break
        if not results:
            raise WorkspaceError("feed 未提供可保存的公开 HTTPS 条目（需要标题和链接）", 422)
        return results


class PublicWebAdapter:
    """三级智能网站采集：1) 自动嗅探官网 RSS → 2) 提取网页文章列表 → 3) 单页内容指纹兜底。"""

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
        items = PublicFeedAdapter.parse(body, canonical)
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
                }
            )
        if not out:
            raise WorkspaceError("本次搜索未取得符合安全地址要求的公开结果", 422)
        return out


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
            "rss": adapter or PublicFeedAdapter(),
            "web": adapter or PublicWebAdapter(),
            "academic_arxiv": adapter or ArxivAdapter(),
            "git_releases": adapter or GitReleasesAdapter(),
            "tavily_search": adapter or TavilySearchAdapter(settings),
        }
        self._collect_hooks: list[Callable[[dict[str, Any]], None]] = []

    def add_collect_hook(self, hook: Callable[[dict[str, Any]], None]) -> None:
        self._collect_hooks.append(hook)

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS feed_sources (id TEXT PRIMARY KEY, revision_id TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL UNIQUE, domain TEXT NOT NULL, status TEXT NOT NULL, interval_hours INTEGER NOT NULL, last_error TEXT, last_run_at TEXT, next_run_at TEXT, sampled_at TEXT, lease_token TEXT, lease_until TEXT, failures INTEGER NOT NULL DEFAULT 0, adapter TEXT NOT NULL DEFAULT 'rss', locked INTEGER NOT NULL DEFAULT 0, config_json TEXT NOT NULL DEFAULT '{}')"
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
            ):
                if name not in candidate_cols:
                    db.execute(f"ALTER TABLE feed_candidates ADD COLUMN {name} {definition}")
            db.execute("CREATE INDEX IF NOT EXISTS feed_due ON feed_sources(status,next_run_at)")
            db.execute("CREATE INDEX IF NOT EXISTS feed_candidate_url ON feed_candidates(url)")
            db.execute(
                """CREATE TABLE IF NOT EXISTS paper_downloads (
                    candidate_id TEXT PRIMARY KEY REFERENCES feed_candidates(id) ON DELETE CASCADE,
                    source_hash TEXT NOT NULL,
                    item_id TEXT REFERENCES items(id) ON DELETE SET NULL
                )"""
            )
            db.execute("CREATE INDEX IF NOT EXISTS paper_downloads_item ON paper_downloads(item_id)")
            db.execute(FEED_BUDGET_TABLE)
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
        keys = set(row.keys())
        result["adapter"] = row["adapter"] if "adapter" in keys else "rss"
        result["locked"] = bool(row["locked"]) if "locked" in keys else False
        result["failures"] = int(row["failures"]) if "failures" in keys else 0
        try:
            cfg = json.loads((row["config_json"] if "config_json" in keys else "{}") or "{}")
            kws = cfg.get("keywords") if isinstance(cfg, dict) else []
        except ValueError:
            kws = []
        result["keywords"] = [str(x) for x in (kws or []) if str(x).strip()]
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
        if adapter not in ADAPTERS:
            raise WorkspaceError(f"不支持的采集适配器（支持：{', '.join(ADAPTERS)}）", 422)
        url = public_url(url)
        cleaned_kws = self._clean_keywords(keywords)
        with self.workspace.connection(write=True) as db:
            if profile_query and (adapter != "tavily_search" or url not in self._approved_profile_query_urls(db)):
                raise WorkspaceError("该定向检索词已变更或未获当前画像授权", 409)
            existing = db.execute("SELECT * FROM feed_sources WHERE url=?", (url,)).fetchone()
            if existing:
                return self._view(db, existing)
            max_sources = read_stage_limits(db, "collection")["max_sources"]
            if db.execute("SELECT COUNT(*) FROM feed_sources").fetchone()[0] >= max_sources:
                raise WorkspaceError(f"知识源数量已达上限（{max_sources} 个）", 422)
            source_id = _id()
            cfg = {"keywords": cleaned_kws} if cleaned_kws else {}
            if profile_query:
                cfg["profile_query"] = True
            db.execute(
                """INSERT INTO feed_sources(
                    id,revision_id,title,url,domain,status,interval_hours,adapter,locked,config_json
                ) VALUES(?,?,?,?,?,'pending',?,?,?,?)""",
                (source_id, _id(), title.strip(), url, domain.strip(), interval_hours, adapter, int(bool(locked)), _json(cfg)),
            )
            return self._view(db, self._row(db, source_id))

    @staticmethod
    def _approved_profile_query_urls(db: Any) -> set[str]:
        row = db.execute(
            "SELECT c.payload FROM profile_active a JOIN profile_configs c USING(revision_id) WHERE a.id=1"
        ).fetchone()
        profile = json.loads(row[0]).get("profile", {}) if row else {}
        return {public_url(source["url"]) for source in query_sources(profile, set())}

    def pause_revoked_profile_queries(self) -> None:
        with self.workspace.connection(write=True) as db:
            rows = db.execute(
                """SELECT id, url FROM feed_sources WHERE status<>'paused'
                   AND json_valid(config_json) AND json_extract(config_json,'$.profile_query')=1"""
            ).fetchall()
            if not rows:
                return
            allowed = self._approved_profile_query_urls(db)
            db.executemany(
                """UPDATE feed_sources SET revision_id=?, status='paused', next_run_at=NULL,
                   lease_token=NULL, lease_until=NULL, last_error='人物画像已撤回该查询授权' WHERE id=?""",
                [(_id(), row["id"]) for row in rows if row["url"] not in allowed],
            )

    def _check_profile_query(self, db: Any, row: Any) -> None:
        cfg = json.loads(row["config_json"] or "{}")
        if isinstance(cfg, dict) and cfg.get("profile_query") and row["url"] not in self._approved_profile_query_urls(db):
            raise WorkspaceError("该查询未获当前人物画像授权", 409)

    def set_status(self, source_id: str, *, revision_id: str, active: bool) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            row = self._row(db, source_id, revision_id)
            if active:
                self._check_profile_query(db, row)
            if active and not row["sampled_at"]:
                raise WorkspaceError("启用前须成功试采并确认", 409)
            db.execute(
                "UPDATE feed_sources SET revision_id=?,status=?,next_run_at=?,lease_token=NULL,lease_until=NULL WHERE id=?",
                (_id(), "active" if active else "paused", _now() if active else None, source_id),
            )
            return self._view(db, self._row(db, source_id))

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
    ) -> dict[str, Any]:
        if not title.strip() or not domain.strip() or max(len(title), len(domain)) > 500:
            raise WorkspaceError("来源标题与领域无效", 422)
        if type(interval_hours) is not int or not 1 <= interval_hours <= 720:
            raise WorkspaceError("采集间隔须为1至720小时", 422)
        with self.workspace.connection(write=True) as db:
            row = self._row(db, source_id, revision_id)
            try:
                cfg = json.loads((row["config_json"] if "config_json" in row.keys() else "{}") or "{}")
                if not isinstance(cfg, dict):
                    cfg = {}
            except ValueError:
                cfg = {}
            if keywords is not None:
                cfg["keywords"] = self._clean_keywords(keywords)
            next_run = row["next_run_at"]
            if next_run and row["last_run_at"] and interval_hours != row["interval_hours"]:
                next_run = _next_collection(row["last_run_at"], interval_hours, row["failures"], read_stage_limits(db, "collection"))
            db.execute(
                """UPDATE feed_sources SET revision_id=?, title=?, domain=?, interval_hours=?,
                   config_json=?, next_run_at=? WHERE id=?""",
                (_id(), title.strip(), domain.strip(), interval_hours, _json(cfg), next_run, source_id),
            )
            if domain.strip() != row["domain"]:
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
            db.execute("DELETE FROM feed_candidates WHERE source_id=?", (source_id,))
            db.execute("DELETE FROM feed_sources WHERE id=?", (source_id,))
        return {"deleted": True, "id": source_id}

    @contextmanager
    def _keep_collection_lease(self, source_id: str, token: str):
        stopped = threading.Event()

        def renew() -> None:
            while not stopped.wait(COLLECTION_LEASE_SECONDS / 2):
                try:
                    with self.workspace.connection(write=True) as db:
                        changed = db.execute(
                            """UPDATE feed_sources SET lease_until=?
                               WHERE id=? AND lease_token=? AND lease_until>?""",
                            (_later(COLLECTION_LEASE_SECONDS / 3600), source_id, token, _now()),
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
        for entry in entries[:limit]:
            candidate_id = hashlib.sha256(
                (source_id + "\n" + str(entry["url"])).encode()
            ).hexdigest()
            excerpt = (entry.get("excerpt") or "")[:MAX_EXCERPT_CHARS]
            excerpt_kind = (entry.get("excerpt_kind") or "") if excerpt else ""
            cursor = db.execute(
                """INSERT OR IGNORE INTO feed_candidates
                   (id,source_id,title,url,published_at,seen_at,excerpt,excerpt_kind)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (candidate_id, source_id, entry["title"], entry["url"], entry["published_at"],
                 ts, excerpt, excerpt_kind),
            )
            if cursor.rowcount:
                saved_entries.append(entry)
                candidate_ids.append(candidate_id)
            elif excerpt:
                supplemented += db.execute(
                    """UPDATE feed_candidates SET title=?,excerpt=?,excerpt_kind=?,
                           published_at=COALESCE(?,published_at),material_revision=material_revision+1
                       WHERE id=? AND excerpt=''""",
                    (entry["title"], excerpt, excerpt_kind, entry["published_at"], candidate_id),
                ).rowcount
        return saved_entries, supplemented, candidate_ids

    def collect_supplemental_search(self, *, query: str, domain: str, query_id: str) -> dict[str, Any]:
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
            limits = read_stage_limits(db, "collection")
            if db.execute("SELECT COUNT(*) FROM feed_sources WHERE lease_until>?", (ts,)).fetchone()[0] >= limits["concurrency"]:
                return {**base, "status": "busy", "error": "采集并发已满"}
            setting = db.execute("SELECT value FROM workspace_settings WHERE key='search'").fetchone()
            search_enabled = self.settings is not None and source_search_enabled(json.loads(setting[0]) if setting else {})
            row = db.execute(
                """SELECT * FROM feed_sources WHERE status='active' AND domain=?
                   AND (adapter='academic_arxiv' OR (adapter='tavily_search' AND ?))
                   AND (lease_until IS NULL OR lease_until<=?)
                   ORDER BY CASE adapter WHEN 'tavily_search' THEN 0 ELSE 1 END,id LIMIT 1""",
                (domain, search_enabled, ts),
            ).fetchone()
            if row is None:
                return {**base, "status": "unavailable", "error": "该领域没有可用的已启用搜索或 arXiv 来源"}
            source_id, adapter_name = row["id"], row["adapter"]
            try:
                if adapter_name == "tavily_search":
                    search_budget = budget_usage(db, ts[:10], "search")
                    if search_budget["used"] >= search_budget["cap"]:
                        raise BudgetExhausted("search", search_budget["cap"])
                reserve_feed(db, ts[:10])
            except BudgetExhausted as exc:
                return {**base, "status": "failed", "error": str(exc)}
            db.execute("UPDATE feed_sources SET lease_token=?,lease_until=? WHERE id=?",
                       (token, _later(COLLECTION_LEASE_SECONDS / 3600), source_id))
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
            status = "failed" if failure else "collected"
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

    def collect(
        self,
        source_id: str,
        *,
        revision_id: str | None = None,
        sample: bool = False,
        scheduled: bool = False,
        daily_slot: str | None = None,
    ) -> dict[str, Any]:
        ts, token = _now(), _id()
        with self.workspace.connection(write=True) as db:
            row = self._row(db, source_id, revision_id)
            if scheduled and (
                row["status"] != "active"
                or not row["next_run_at"]
                or row["next_run_at"] > ts
                or (daily_slot is not None and not row["failures"] and (row["last_run_at"] or "") >= daily_slot)
            ):
                return {"source": self._view(db, row), "imported_count": 0}
            if not sample and row["status"] != "active":
                raise WorkspaceError("请先确认启用来源后再采集", 409)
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
            reserve_feed(db, day)
            db.execute(
                "UPDATE feed_sources SET lease_token=?,lease_until=? WHERE id=?",
                (token, _later(COLLECTION_LEASE_SECONDS / 3600), source_id),
            )
            url = row["url"]
            adapter_name = row["adapter"] if "adapter" in row.keys() else "rss"

        adapter = self._adapters.get(adapter_name, self._adapters["rss"])
        failure, entries = None, []
        collect_t0 = time.monotonic()
        options_token = _COLLECTION_OPTIONS.set({**limits, "deadline": time.monotonic() + limits["http_total_timeout_seconds"]})
        try:
            with self._keep_collection_lease(source_id, token):
                entries = adapter.fetch(url)
        except BudgetExhausted:
            with self.workspace.connection(write=True) as db:
                db.execute("UPDATE feed_sources SET lease_token=NULL,lease_until=NULL WHERE id=? AND lease_token=?", (source_id, token))
            raise
        except WorkspaceError as exc:
            failure = str(exc)
        except Exception:
            failure = "采集器发生异常；未保存本次结果，请稍后重试"
        finally:
            _COLLECTION_OPTIONS.reset(options_token)

        with self.workspace.connection(write=True) as db:
            row = self._row(db, source_id)
            if row["lease_token"] != token:
                return {"source": self._view(db, row), "imported_count": 0}
            saved_entries = []
            supplemented = 0
            if failure is None:
                try:
                    src_cfg = json.loads((row["config_json"] if "config_json" in row.keys() else "{}") or "{}")
                    src_kws = [
                        str(x).strip()
                        for x in (src_cfg.get("keywords") or [])
                        if str(x).strip()
                    ] if isinstance(src_cfg, dict) else []
                except ValueError:
                    src_kws = []
                if src_kws:
                    kw_hits = [
                        e
                        for e in entries
                        if any(self._kw_match(k, str(e.get("title") or "")) for k in src_kws)
                    ]
                    save_entries = kw_hits if (kw_hits or not sample) else entries[:5]
                else:
                    save_entries = entries
                saved_entries, supplemented, _ = self._save_candidates(
                    db, source_id, save_entries, ts, limits["entries_per_source_run"]
                )
                db.execute(
                    "DELETE FROM feed_candidates WHERE source_id=? AND id NOT IN (SELECT id FROM feed_candidates WHERE source_id=? ORDER BY seen_at DESC,id LIMIT ?)",
                    (source_id, source_id, limits["candidate_retention_limit"]),
                )
            failures = row["failures"] + 1 if failure else 0
            status = (
                "ready"
                if sample and failure is None and row["status"] == "pending"
                else row["status"]
            )
            next_run = (
                _next_collection(_now(), row["interval_hours"], failures, limits)
                if status == "active"
                else None
            )
            db.execute(
                "UPDATE feed_sources SET revision_id=?,status=?,last_error=?,last_run_at=?,next_run_at=?,sampled_at=?,failures=?,lease_token=NULL,lease_until=NULL WHERE id=?",
                (
                    _id(),
                    status,
                    failure,
                    ts,
                    next_run,
                    ts if sample and not failure else row["sampled_at"],
                    failures,
                    source_id,
                ),
            )
            result = {
                "source": self._view(db, self._row(db, source_id)),
                "imported_count": len(saved_entries),
                "supplemented_count": supplemented,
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

    def run_due(self, *, limit: int = 4, daily_slot: str | None = None) -> int:
        now = _now()
        with self.workspace.connection() as db:
            feed_budget = budget_usage(db, now[:10], "feed")
            if feed_budget["used"] >= feed_budget["cap"]:
                return 0
            search_enabled = True
            if self.settings is not None:
                row = db.execute("SELECT value FROM workspace_settings WHERE key='search'").fetchone()
                search_budget = budget_usage(db, now[:10], "search")
                search_enabled = source_search_enabled(json.loads(row[0]) if row else {}) and search_budget["used"] < search_budget["cap"]
            ids = [
                r[0]
                for r in db.execute(
                    """SELECT id FROM feed_sources
                       WHERE status='active' AND next_run_at<=?
                         AND (lease_until IS NULL OR lease_until<=?)
                         AND (? IS NULL OR failures>0 OR last_run_at IS NULL OR last_run_at<?)
                         AND (adapter<>'tavily_search' OR ?)
                       ORDER BY next_run_at,id LIMIT ?""",
                    (now, now, daily_slot, daily_slot, search_enabled, min(max(limit, 0), 100)),
                )
            ]
        for source_id in ids:
            try:
                self.collect(source_id, scheduled=True, daily_slot=daily_slot)
            except WorkspaceError:
                continue
        return len(ids)

    def candidates(self, source_id: str) -> list[dict[str, Any]]:
        with self.workspace.connection() as db:
            self._row(db, source_id)
            return [
                dict(row)
                for row in db.execute(
                    """SELECT id,title,url,published_at,seen_at,excerpt,excerpt_kind FROM feed_candidates
                       WHERE source_id=? ORDER BY seen_at DESC,id LIMIT 100""",
                    (source_id,),
                )
            ]

    def keep(self, source_id: str, candidate_id: str, *, topics: list[str] | None = None) -> dict[str, Any]:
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
                "来源日期（自报）: " + (row["published_at"] or "未提供"),
            )
        )
        if row["excerpt"]:
            text += "\n\n来源短摘：\n" + row["excerpt"]
        return self.workspace.import_item(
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
                    UNIQUE(domain, name)
                )"""
            )

    def list(self, domain: str = "") -> list[dict[str, Any]]:
        with self.workspace.connection() as db:
            rows = (
                db.execute(
                    "SELECT * FROM domain_branches WHERE domain=? ORDER BY created_at, name",
                    (domain,),
                ).fetchall()
                if domain
                else db.execute(
                    "SELECT * FROM domain_branches ORDER BY domain, created_at, name"
                ).fetchall()
            )
        return [dict(r) | {"locked": bool(r["locked"])} for r in rows]

    def create(self, *, domain: str, name: str, locked: bool = False) -> dict[str, Any]:
        domain, name = domain.strip(), name.strip()
        if not domain or not name or max(len(domain), len(name)) > 200:
            raise WorkspaceError("领域与分支名称须为1至200字符", 422)
        branch_id = _id()
        ts = _now()
        with self.workspace.connection(write=True) as db:
            existing = db.execute(
                "SELECT * FROM domain_branches WHERE domain=? AND name=?",
                (domain, name),
            ).fetchone()
            if existing:
                return dict(existing) | {"locked": bool(existing["locked"])}
            db.execute(
                "INSERT INTO domain_branches VALUES (?,?,?,?,NULL,?)",
                (branch_id, domain, name, int(bool(locked)), ts),
            )
        return {
            "id": branch_id,
            "domain": domain,
            "name": name,
            "locked": bool(locked),
            "baseline_page_id": None,
            "created_at": ts,
        }

    def set_lock(self, branch_id: str, *, locked: bool) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            row = db.execute("SELECT * FROM domain_branches WHERE id=?", (branch_id,)).fetchone()
            if row is None:
                raise WorkspaceError("知识分支不存在", 404)
            db.execute(
                "UPDATE domain_branches SET locked=? WHERE id=?", (int(bool(locked)), branch_id)
            )
            row = db.execute("SELECT * FROM domain_branches WHERE id=?", (branch_id,)).fetchone()
        return dict(row) | {"locked": bool(row["locked"])}

    def attach_baseline(self, domain: str, name: str, page_id: str) -> dict[str, Any]:
        branch = self.create(domain=domain, name=name)
        with self.workspace.connection(write=True) as db:
            db.execute(
                "UPDATE domain_branches SET baseline_page_id=? WHERE id=?",
                (page_id, branch["id"]),
            )
            row = db.execute("SELECT * FROM domain_branches WHERE id=?", (branch["id"],)).fetchone()
        return dict(row) | {"locked": bool(row["locked"])}

    def delete(self, branch_id: str) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            row = db.execute("SELECT * FROM domain_branches WHERE id=?", (branch_id,)).fetchone()
            if row is None:
                raise WorkspaceError("知识分支不存在", 404)
            if bool(row["locked"]):
                raise WorkspaceError("锁定分支不可删除", 409)
            db.execute("DELETE FROM domain_branches WHERE id=?", (branch_id,))
        return {"deleted": True, "id": branch_id}


class WatchTargetStore:
    """监视目标（特定标准、仓库、作者等），支持紧急标记与 T0 R5。"""

    def __init__(self, workspace: WorkspaceStore):
        self.workspace = workspace

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS watch_targets (
                    id TEXT PRIMARY KEY,
                    domain TEXT NOT NULL,
                    title TEXT NOT NULL,
                    target_type TEXT NOT NULL,
                    url TEXT NOT NULL,
                    urgent INTEGER NOT NULL DEFAULT 0,
                    active INTEGER NOT NULL DEFAULT 1,
                    last_event_at TEXT,
                    created_at TEXT NOT NULL
                )"""
            )

    def list(self) -> list[dict[str, Any]]:
        with self.workspace.connection() as db:
            rows = db.execute("SELECT * FROM watch_targets ORDER BY created_at DESC").fetchall()
        return [
            dict(r) | {"urgent": bool(r["urgent"]), "active": bool(r["active"])}
            for r in rows
        ]

    def create(
        self,
        *,
        domain: str,
        title: str,
        target_type: str = "spec",
        url: str = "",
        urgent: bool = False,
    ) -> dict[str, Any]:
        domain, title = domain.strip(), title.strip()
        if not domain or not title:
            raise WorkspaceError("监视目标标题与领域不能为空", 422)
        if target_type not in ("spec", "repo", "author", "journal", "product"):
            raise WorkspaceError("监视目标类型无效", 422)
        clean_url = public_url(url) if url.strip() else ""
        watch_id = _id()
        ts = _now()
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT INTO watch_targets VALUES (?,?,?,?,?,?,1,NULL,?)",
                (watch_id, domain, title, target_type, clean_url, int(bool(urgent)), ts),
            )
        return {
            "id": watch_id,
            "domain": domain,
            "title": title,
            "target_type": target_type,
            "url": clean_url,
            "urgent": bool(urgent),
            "active": True,
            "last_event_at": None,
            "created_at": ts,
        }

    def toggle(self, watch_id: str, *, active: bool | None = None, urgent: bool | None = None) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            row = db.execute("SELECT * FROM watch_targets WHERE id=?", (watch_id,)).fetchone()
            if row is None:
                raise WorkspaceError("监视目标不存在", 404)
            new_active = int(bool(active)) if active is not None else row["active"]
            new_urgent = int(bool(urgent)) if urgent is not None else row["urgent"]
            db.execute(
                "UPDATE watch_targets SET active=?, urgent=? WHERE id=?",
                (new_active, new_urgent, watch_id),
            )
            row = db.execute("SELECT * FROM watch_targets WHERE id=?", (watch_id,)).fetchone()
        return dict(row) | {"urgent": bool(row["urgent"]), "active": bool(row["active"])}

    def match_for_entry(self, entry: dict[str, Any]) -> list[dict[str, Any]]:
        title = str(entry.get("title") or "").lower()
        domain = str(entry.get("domain") or "")
        family = str(entry.get("source_family_id") or "").lower()
        with self.workspace.connection() as db:
            rows = db.execute("SELECT * FROM watch_targets WHERE active=1").fetchall()
        matched = []
        for r in rows:
            if r["domain"] == domain and (
                r["title"].lower() in title or (r["url"] and r["url"].lower() in family)
            ):
                matched.append(dict(r) | {"urgent": bool(r["urgent"]), "active": True})
        return matched
