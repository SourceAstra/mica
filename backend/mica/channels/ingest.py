"""IM 手机投喂采集分流：URL 归一化、虚拟来源 `im:mobile_submit` 与开放网页 / PDF / 收件箱三轨路由。"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from mica.channels.store import ChannelStore
from mica.knowledge import web_capture
from mica.knowledge.discovery_papers import DiscoveryPapers, has_pdf_attachment
from mica.knowledge.sources import public_url
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _now

LOGGER = logging.getLogger(__name__)

MOBILE_SUBMIT_SOURCE_ID = "im:mobile_submit"
MOBILE_SUBMIT_SOURCE_URL = "https://mica.local/im/mobile_submit"

RESTRICTED_DOMAINS: frozenset[str] = frozenset({"mp.weixin.qq.com", "weixin.qq.com"})

_URL_RE = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+", re.I)
_TRAILING_PUNCT = ".,;:!?)]}>'\"，。；：！？】）》、《」』…"
_TRACKING_PARAMS = frozenset(
    {
        "spm",
        "chksm",
        "scene",
        "subscene",
        "mpshare",
        "srcid",
        "sharer_shareinfo",
        "sharer_shareinfo_first",
        "from",
        "isappinstalled",
        "fbclid",
        "gclid",
        "ref",
        "ref_src",
    }
)
_MIN_ARTICLE_CHARS = 120


def extract_urls(text: str) -> tuple[list[str], str]:
    """从消息文本中提取公网 http(s) URL，并返回去除 URL 后的附言文本。"""
    urls: list[str] = []
    seen: set[str] = set()
    note_parts: list[str] = []
    pos = 0
    for m in _URL_RE.finditer(text or ""):
        note_parts.append(text[pos : m.start()])
        raw = m.group(0).rstrip(_TRAILING_PUNCT)
        pos = m.end()
        if raw and raw not in seen:
            seen.add(raw)
            urls.append(raw)
    note_parts.append((text or "")[pos:])
    note = re.sub(r"\s+", " ", "".join(note_parts)).strip()
    return urls, note


def normalize_url(raw_url: str) -> str:
    """剔除常见追踪参数与 fragment，生成跨通道去重用 URL。"""
    clean = (raw_url or "").strip().rstrip(_TRAILING_PUNCT)
    parts = urlsplit(clean)
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    kept_query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    ]
    path = parts.path.rstrip("/") or parts.path
    return urlunsplit((scheme, netloc, path, urlencode(kept_query, doseq=True), ""))


def is_restricted_url(url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return host in RESTRICTED_DOMAINS or any(host.endswith(f".{d}") for d in RESTRICTED_DOMAINS)


def ensure_mobile_submit_source(workspace: WorkspaceStore) -> str:
    """幂等确保 `im:mobile_submit` 虚拟采集源存在（paused 状态不参与定时 RSS 轮询）。"""
    ts = _now()
    with workspace.connection(write=True) as db:
        db.execute(
            """INSERT OR IGNORE INTO feed_sources
               (id, revision_id, title, url, domain, status, interval_hours, last_error,
                last_run_at, next_run_at, sampled_at, lease_token, lease_until, failures,
                adapter, locked, config_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                MOBILE_SUBMIT_SOURCE_ID,
                "im-v1",
                "手机投喂（飞书/微信）",
                MOBILE_SUBMIT_SOURCE_URL,
                "手机投喂",
                "collected",
                24,
                None,
                ts,
                None,
                ts,
                None,
                None,
                0,
                "im_submit",
                0,
                "{}",
            ),
        )
        db.execute("UPDATE feed_sources SET status='collected' WHERE id=? AND status='paused'", (MOBILE_SUBMIT_SOURCE_ID,))
    return MOBILE_SUBMIT_SOURCE_ID


def _upsert_feed_candidate(
    workspace: WorkspaceStore,
    *,
    url: str,
    title: str,
    excerpt: str,
    note: str = "",
) -> tuple[str, bool]:
    """写入或更新 `im:mobile_submit` 下的候选条目，返回 (candidate_id, created)。"""
    ensure_mobile_submit_source(workspace)
    now = _now()
    clean_title = (title or url).strip()[:300]
    body = f"[手机附言] {note.strip()}\n\n{excerpt}".strip() if note.strip() else excerpt.strip()
    body = body[:12000]
    with workspace.connection(write=True) as db:
        row = db.execute(
            "SELECT id, title, excerpt FROM feed_candidates WHERE source_id=? AND url=?",
            (MOBILE_SUBMIT_SOURCE_ID, url),
        ).fetchone()
        if row is not None:
            cand_id = str(row["id"])
            next_excerpt = body if len(body) > len(str(row["excerpt"] or "")) else str(row["excerpt"] or "")
            db.execute(
                "UPDATE feed_candidates SET title=?, excerpt=?, seen_at=? WHERE id=?",
                (clean_title or row["title"], next_excerpt, now, cand_id),
            )
            return cand_id, False
        cand_id = _id()
        db.execute(
            """INSERT INTO feed_candidates
               (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind)
               VALUES (?,?,?,?,?,?,?,?)""",
            (cand_id, MOBILE_SUBMIT_SOURCE_ID, clean_title, url, now, now, body, "mobile_submit"),
        )
        return cand_id, True


def _classify_fail_reason(exc: Exception) -> str:
    msg = str(exc)
    if any(k in msg for k in ("验证", "captcha", "环境异常")):
        return "captcha_required"
    if any(k in msg for k in ("超时", "timeout", "timed out")):
        return "timeout"
    if any(k in msg for k in ("拒绝", "403", "登录", "权限")):
        return "access_denied"
    return "capture_failed"


def ingest_mobile_url(
    app_state: Any,
    store: ChannelStore,
    *,
    raw_url: str,
    title_hint: str = "",
    note: str = "",
    channel_id: str = "feishu",
) -> dict[str, Any]:
    """按三轨（开放网页 / 公开 PDF / 封闭或失败兜底）处理手机投喂链接。"""
    norm_url = normalize_url(raw_url)
    try:
        norm_url = public_url(norm_url)
    except WorkspaceError as exc:
        return {"track": "rejected", "error": str(exc), "url": norm_url}

    # 轨道 C（0 秒熔断）：强封闭域直接进待办收件箱
    if is_restricted_url(norm_url):
        item = store.upsert_mobile_inbox_link(
            url=norm_url,
            raw_url=raw_url.strip(),
            title_hint=title_hint,
            note=note,
            channel_id=channel_id,
            fail_reason="wechat_mp_restricted",
        )
        return {
            "track": "inbox",
            "clip_id": item["id"],
            "url": norm_url,
            "title": item["title_hint"] or norm_url,
            "fail_reason": "wechat_mp_restricted",
        }

    # 轨道 B：公开 PDF（arXiv / .pdf）走 DiscoveryPapers 下载缓存并入候选队列
    if has_pdf_attachment(norm_url):
        cand_id, _ = _upsert_feed_candidate(
            app_state.workspace,
            url=norm_url,
            title=title_hint or norm_url,
            excerpt=f"公开 PDF 链接：{norm_url}",
            note=note,
        )
        try:
            DiscoveryPapers(app_state.workspace).download(cand_id)
            return {
                "track": "pdf",
                "candidate_id": cand_id,
                "url": norm_url,
                "title": title_hint or norm_url,
                "has_pdf": True,
            }
        except Exception as exc:
            LOGGER.info("手机投喂 PDF 下载回退至待办收件箱 (%s): %s", norm_url, exc)
            reason = _classify_fail_reason(exc)
            item = store.upsert_mobile_inbox_link(
                url=norm_url,
                raw_url=raw_url.strip(),
                title_hint=title_hint,
                note=note,
                channel_id=channel_id,
                fail_reason=reason,
            )
            return {
                "track": "inbox",
                "clip_id": item["id"],
                "url": norm_url,
                "title": item["title_hint"] or norm_url,
                "fail_reason": reason,
            }

    # 轨道 A：开放网页短超时抓正文摘要写入 feed_candidates；失败则落轨道 C
    try:
        page = web_capture.capture(norm_url, title=title_hint, budget=10.0)
        text = (page.text or "").strip()
        if len(text) < _MIN_ARTICLE_CHARS:
            raise WorkspaceError("没有足够的对应文章正文", 422)
        resolved_title = (page.title or title_hint or norm_url).strip()
        cand_id, _ = _upsert_feed_candidate(
            app_state.workspace,
            url=norm_url,
            title=resolved_title,
            excerpt=text[:4000],
            note=note,
        )
        return {
            "track": "feed",
            "candidate_id": cand_id,
            "url": norm_url,
            "title": resolved_title,
            "has_pdf": False,
        }
    except Exception as exc:
        LOGGER.info("手机投喂网页抓取回退至待办收件箱 (%s): %s", norm_url, exc)
        reason = _classify_fail_reason(exc)
        item = store.upsert_mobile_inbox_link(
            url=norm_url,
            raw_url=raw_url.strip(),
            title_hint=title_hint,
            note=note,
            channel_id=channel_id,
            fail_reason=reason,
        )
        return {
            "track": "inbox",
            "clip_id": item["id"],
            "url": norm_url,
            "title": item["title_hint"] or norm_url,
            "fail_reason": reason,
        }
