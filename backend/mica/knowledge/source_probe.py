"""实证探针、自动协议嗅探与正向反馈顺藤摸瓜信源发现。"""

from __future__ import annotations

import logging
import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

from .discovery_preferences import assess_candidate
from .sources import (
    _COLLECTION_OPTIONS,
    PublicFeedAdapter,
    _discover_feed_urls,
    _https_get,
    fetch_source,
    public_url,
)
from .workspace import WorkspaceError
from .discovery_lineage import source_decision_allows
from .usage import UsageStore

LOGGER = logging.getLogger("mica.source_probe")

_AGGREGATOR_HOSTS = frozenset({
    "news.google.com", "www.google.com", "google.com",
    "mp.weixin.qq.com", "weixin.qq.com", "zhihu.com", "www.zhihu.com",
    "x.com", "twitter.com", "t.co", "youtube.com", "www.youtube.com",
    "arxiv.org", "export.arxiv.org", "pubmed.ncbi.nlm.nih.gov",
    "api.openalex.org", "openalex.org", "doi.org", "dx.doi.org",
})
_GITHUB_REPO_RE = re.compile(r"^/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)(?:/.*)?$")


def _parse_published_dt(value: str | None) -> datetime | None:
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(raw)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        pass
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", raw)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _detect_adapter(canonical_url: str, adapter: str) -> tuple[str, str]:
    """根据 URL 自动识别最合适的协议与规范化地址。"""
    requested = (adapter or "auto").strip()
    if requested != "auto":
        if requested == "git_releases" and "github.com/" in canonical_url and not canonical_url.endswith(".atom"):
            m = _GITHUB_REPO_RE.match(urlsplit(canonical_url).path)
            if m:
                return f"https://github.com/{m.group(1)}/{m.group(2)}/releases.atom", "git_releases"
        return canonical_url, requested

    parts = urlsplit(canonical_url)
    host = (parts.hostname or "").lower()
    if host == "api.openalex.org" and parts.path.startswith("/works"):
        return canonical_url, "openalex"
    if host == "eutils.ncbi.nlm.nih.gov":
        return canonical_url, "pubmed_eutils"
    if host == "export.arxiv.org" and "/api/query" in parts.path:
        return canonical_url, "academic_arxiv"
    if host == "api.tavily.com":
        return canonical_url, "tavily_search"
    if host == "github.com":
        m = _GITHUB_REPO_RE.match(parts.path)
        if m:
            return f"https://github.com/{m.group(1)}/{m.group(2)}/releases.atom", "git_releases"
    return canonical_url, "rss"


def _extract_html_title(html: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
    if not m:
        return ""
    text = re.sub(r"<[^>]+>", "", m.group(1))
    return re.sub(r"\s+", " ", text).strip()[:160]


def _sniff_html_feed(canonical: str) -> tuple[str, str, str]:
    """若目标 URL 返回 HTML，尝试从中嗅探官方 RSS/Atom 链接与页面标题。"""
    body, final_url = _https_get(
        canonical,
        "application/atom+xml, application/rss+xml, application/xml, text/xml, text/html",
        deadline_seconds=6.0,
    )
    head = body.lstrip(b"\xef\xbb\xbf \t\r\n")[:160].lower()
    if not (head.startswith(b"<!doctype html") or head.startswith(b"<html")):
        return final_url, "rss", ""
    html_text = body.decode("utf-8", errors="replace")
    page_title = _extract_html_title(html_text)
    for feed_url in _discover_feed_urls(html_text, final_url, probe_common=True):
        try:
            f_body, f_canon = _https_get(
                feed_url,
                "application/atom+xml, application/rss+xml, application/xml, text/xml",
                deadline_seconds=5.0,
            )
            PublicFeedAdapter.parse(f_body, f_canon)
            return f_canon, "rss", page_title
        except WorkspaceError:
            continue
    return final_url, "web", page_title


def sniff_and_probe_url(
    raw_url: str,
    *,
    adapter: str = "auto",
    adapters: dict[str, Any] | None = None,
    profile: dict[str, Any] | None = None,
    domain: str = "",
    timeout_seconds: float = 8.0,
    web_list: Any = None,
) -> dict[str, Any]:
    """实时探测公开 URL 可达性、自动识别 RSS/适配器并抽取真实近期样本。"""
    t0 = time.monotonic()
    if adapter == "auto" and web_list is not None:
        adapter = "web"
    try:
        canonical = public_url((raw_url or "").strip())
    except WorkspaceError as exc:
        return {
            "ok": False,
            "item_count": 0,
            "error": str(exc),
            "resolved_url": raw_url,
            "resolved_adapter": adapter if adapter != "auto" else "rss",
            "latency_ms": int((time.monotonic() - t0) * 1000),
        }

    resolved_url, resolved_adapter = _detect_adapter(canonical, adapter)
    suggested_title = ""
    if adapters is None:
        from .sources import ArxivAdapter, GitReleasesAdapter, OpenAlexAdapter, PublicWebAdapter, PubMedEutilsAdapter
        adapters = {
            "rss": PublicFeedAdapter(),
            "web": PublicWebAdapter(),
            "academic_arxiv": ArxivAdapter(),
            "openalex": OpenAlexAdapter(),
            "pubmed_eutils": PubMedEutilsAdapter(),
            "git_releases": GitReleasesAdapter(),
        }

    options_token = _COLLECTION_OPTIONS.set({
        "http_timeout_seconds": min(timeout_seconds, 8.0),
        "deadline": time.monotonic() + timeout_seconds,
        "arxiv_results": 10,
    })
    try:
        if adapter == "auto" and resolved_adapter == "rss":
            try:
                sniffed_url, sniffed_adapter, page_title = _sniff_html_feed(resolved_url)
                resolved_url = sniffed_url
                resolved_adapter = sniffed_adapter
                suggested_title = page_title
            except WorkspaceError:
                pass
        impl = adapters.get(resolved_adapter)
        if impl is None:
            return {
                "ok": False,
                "item_count": 0,
                "error": f"当前协议 {resolved_adapter} 不支持离线探针",
                "resolved_url": resolved_url,
                "resolved_adapter": resolved_adapter,
                "latency_ms": int((time.monotonic() - t0) * 1000),
            }
        entries = fetch_source(impl, resolved_url, adapter_name=resolved_adapter, web_list=web_list)
    except WorkspaceError as exc:
        return {
            "ok": False,
            "item_count": 0,
            "error": str(exc),
            "resolved_url": resolved_url,
            "resolved_adapter": resolved_adapter,
            "suggested_title": suggested_title,
            "latency_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception:
        LOGGER.warning("探针检测异常 url=%s", resolved_url, exc_info=True)
        return {
            "ok": False,
            "item_count": 0,
            "error": "探针读取失败，请检查地址或稍后重试",
            "resolved_url": resolved_url,
            "resolved_adapter": resolved_adapter,
            "suggested_title": suggested_title,
            "latency_ms": int((time.monotonic() - t0) * 1000),
        }
    finally:
        _COLLECTION_OPTIONS.reset(options_token)

    now = datetime.now(timezone.utc)
    published_dates = [entry.get("publication_date") or entry.get("published_at") for entry in entries]
    parsed_dates = [
        dt for dt in map(_parse_published_dt, published_dates)
        if dt is not None and (resolved_adapter != "openalex" or dt <= now)
    ]
    latest_dt = max(parsed_dates) if parsed_dates else None
    cutoff = now - timedelta(days=180)
    today = now.date().isoformat()
    partial_dates = [
        value for value in published_dates if value and re.fullmatch(r"[0-9]{4}(?:-(?:0[1-9]|1[0-2]))?", value)
        and (resolved_adapter != "openalex" or value <= today[:len(value)])
    ]
    # 部分日期仅在同一精度下参与新鲜度比较，展示仍沿用来源提供的值。
    cutoff_day = cutoff.date().isoformat()
    fresh = (
        (latest_dt is None and not partial_dates)
        or (latest_dt is not None and latest_dt >= cutoff)
        or any(value >= cutoff_day[:len(value)] for value in partial_dates)
    )
    latest_day = latest_dt.date().isoformat() if latest_dt else ""
    latest_str = max(latest_day, max(partial_dates, default="")) or next((value for value in published_dates if value), None)
    sample_titles = [
        {
            "title": str(e.get("title") or "")[:240],
            "url": str(e.get("url") or "")[:500],
            "published_at": str(published_at or "")[:64] or None,
        }
        for e, published_at in zip(entries[:3], published_dates[:3])
        if str(e.get("title") or "").strip()
    ]
    fit_score: float | None = None
    if profile and (profile.get("discovery_directions") or []):
        target_domain = domain or (profile.get("domains") or [""])[0]
        hits = 0
        for idx, e in enumerate(entries[:10]):
            fit = assess_candidate(
                {
                    "id": f"probe-{idx}",
                    "material_revision": 0,
                    "domain": target_domain,
                    "title": e.get("title") or "",
                    "excerpt": e.get("excerpt") or "",
                    "url": e.get("url") or "",
                },
                profile,
            )
            if fit.status == "priority":
                hits += 1
        fit_score = round(hits / max(1, min(len(entries), 10)), 2)

    host = (urlsplit(resolved_url).hostname or "").lower().removeprefix("www.")
    if not suggested_title:
        if resolved_adapter == "git_releases":
            m = _GITHUB_REPO_RE.match(urlsplit(resolved_url).path)
            suggested_title = f"{m.group(1)}/{m.group(2)} Releases" if m else host
        else:
            suggested_title = host

    return {
        "ok": len(entries) > 0,
        "item_count": len(entries),
        "latest_published_at": latest_str,
        "fresh": fresh,
        "sample_titles": sample_titles,
        "fit_score": fit_score,
        "suggested_title": suggested_title,
        "resolved_url": resolved_url,
        "resolved_adapter": resolved_adapter,
        "latency_ms": int((time.monotonic() - t0) * 1000),
    }


def probe_candidates_batch(
    candidates: list[dict[str, Any]],
    *,
    adapters: dict[str, Any] | None = None,
    profile: dict[str, Any] | None = None,
    max_workers: int = 4,
    timeout_seconds: float = 8.0,
) -> list[dict[str, Any]]:
    """并发探针检验一批候选源，回填 probe 元数据与嗅探规范化地址。"""
    if not candidates:
        return []

    def _one(cand: dict[str, Any]) -> dict[str, Any]:
        adapter = str(cand.get("adapter") or "rss")
        if adapter == "tavily_search" and cand.get("web_list") is None:
            return {
                **cand,
                "probe": {
                    "ok": True,
                    "item_count": 0,
                    "fresh": True,
                    "sample_titles": [],
                    "resolved_url": cand.get("url"),
                    "resolved_adapter": adapter,
                },
            }
        probe = sniff_and_probe_url(
            str(cand.get("url") or ""),
            adapter=adapter,
            adapters=adapters,
            profile=profile,
            domain=str(cand.get("domain") or ""),
            timeout_seconds=timeout_seconds,
            web_list=cand.get("web_list"),
        )
        updated = {**cand, "probe": probe}
        if probe.get("ok") and probe.get("resolved_url"):
            updated["url"] = probe["resolved_url"]
        if probe.get("ok") and probe.get("resolved_adapter"):
            updated["adapter"] = probe["resolved_adapter"]
        return updated

    workers = max(1, min(max_workers, len(candidates)))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="source-probe") as pool:
        return list(pool.map(_one, candidates))


def discover_sources_from_feedback(
    db: Any,
    domains: list[str],
    existing_urls: set[str],
    *,
    adapters: dict[str, Any] | None = None,
    max_candidates: int = 6,
) -> list[dict[str, Any]]:
    """Use independent, current votes in one scope to find uncovered subscription endpoints."""
    if not domains:
        return []
    now = datetime.now(timezone.utc)
    signals = UsageStore.public_article_signals(db, (now - timedelta(days=30)).isoformat(), now.isoformat())
    existing_hosts = {urlsplit(url).hostname for url in existing_urls}
    groups: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for key, signal in signals.items():
        evidence = signal.get("evidence") or {}
        domain = evidence.get("domain") or signal.get("domain")
        if domain not in domains or signal["verdict"] not in ("high_value", "useful") or not key.startswith("https://"):
            continue
        parts = urlsplit(key)
        host = parts.hostname
        if not host or host in _AGGREGATOR_HOSTS:
            continue
        if host == "github.com":
            match = _GITHUB_REPO_RE.match(parts.path)
            if not match:
                continue
            name = f"{match[1]}/{match[2]}"
            url, adapter = f"https://github.com/{name}/releases.atom", "git_releases"
        else:
            if host in existing_hosts:
                continue
            url, adapter = f"https://{host}/", "auto"
        groups[(domain, evidence.get("direction_id") or "", url, adapter)].append({
            "article_key": key, "id": signal.get("feedback_id"), "candidate_id": evidence.get("candidate_id"),
            "title": evidence.get("title", "")[:120], "verdict": signal["verdict"], "batches": evidence.get("batches") or [],
        })

    out = []
    seen = set(existing_urls)
    for (domain, direction_id, url, adapter), refs in sorted(groups.items(), key=lambda item: (-len(item[1]), item[0])):
        if len(out) >= max_candidates:
            break
        if url in seen or len(refs) < 2 or not any(ref["verdict"] == "high_value" for ref in refs):
            continue
        basis = [ref["article_key"] for ref in refs]
        if not source_decision_allows(db, url, basis):
            continue
        probe = sniff_and_probe_url(url, adapter=adapter, adapters=adapters, timeout_seconds=6.0) if adapters else {}
        if adapters and (not probe.get("ok") or probe.get("resolved_adapter") not in ("rss", "web", "git_releases")):
            continue
        resolved = str(probe.get("resolved_url") or url)
        if resolved in seen or not source_decision_allows(db, resolved, basis):
            continue
        seen.add(resolved)
        title = str(probe.get("suggested_title") or urlsplit(resolved).hostname)
        out.append({
            "id": f"fb-{len(out) + 1}", "title": title, "url": resolved, "domain": domain,
            "direction_id": direction_id, "adapter": probe.get("resolved_adapter") or ("rss" if adapter == "auto" else adapter),
            "interval_hours": 24, "keywords": [], "selected": True, "origin": "feedback_discovered",
            "tier": "official" if adapter == "git_releases" else "authority",
            "source_kind": "release" if adapter == "git_releases" else "blog",
            "reason": f"同一方向有 {len(refs)} 篇独立材料获正向评价或采用，建议试采其更新入口。",
            "learning_refs": refs[:8], "basis_keys": basis, **({"probe": probe} if probe else {}),
        })
    return out
