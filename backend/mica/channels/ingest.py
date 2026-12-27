"""IM 手机投喂统一入收件箱：URL 归一化、0-Token 预抓取（网页/PDF）与文件附件暂存。"""

from __future__ import annotations

import html as html_lib
import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from mica.config import runtime_config
from mica.channels.store import ChannelStore
from mica.knowledge import web_capture
from mica.knowledge.discovery_papers import arxiv_id, has_pdf_attachment
from mica.knowledge.reading_sources import ReadingSources
from mica.knowledge.sources import _https_get, public_url
from mica.knowledge.workspace import object_writer, WorkspaceError, WorkspaceStore, _id, _now, max_source_bytes, source_too_large

LOGGER = logging.getLogger(__name__)

MOBILE_SUBMIT_SOURCE_ID = "im:mobile_submit"
MOBILE_SUBMIT_SOURCE_URL = "https://mica.local/im/mobile_submit"
RESTRICTED_DOMAINS: frozenset[str] = frozenset({"mp.weixin.qq.com", "weixin.qq.com"})

_URL_RE = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+", re.I)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_TRAILING_PUNCT = ".,;:!?)]}>'\"，。；：！？】）》、《」』…"
_TRACKING_PARAMS = frozenset({
    "spm", "chksm", "scene", "subscene", "mpshare", "srcid",
    "sharer_shareinfo", "sharer_shareinfo_first", "from",
    "isappinstalled", "fbclid", "gclid", "ref", "ref_src",
})


def extract_urls(text: str) -> tuple[list[str], str]:
    """从消息文本中提取公网 http(s) URL，并返回去除 URL 后的附言文本。"""
    urls, seen, note_parts, pos = [], set(), [], 0
    for m in _URL_RE.finditer(text or ""):
        note_parts.append(text[pos : m.start()])
        raw = m.group(0).rstrip(_TRAILING_PUNCT)
        pos = m.end()
        if raw and raw not in seen:
            seen.add(raw)
            urls.append(raw)
    note_parts.append((text or "")[pos:])
    return urls, re.sub(r"\s+", " ", "".join(note_parts)).strip()


def normalize_url(raw_url: str) -> str:
    """剔除常见追踪参数与 fragment，生成跨通道去重用 URL。"""
    parts = urlsplit((raw_url or "").strip().rstrip(_TRAILING_PUNCT))
    kept_query = [
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    ]
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/") or parts.path, urlencode(kept_query, doseq=True), ""))


def is_restricted_url(url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return host in RESTRICTED_DOMAINS or any(host.endswith(f".{d}") for d in RESTRICTED_DOMAINS)


from mica.ingest.html_clean import extract_html_title as _extract_html_title


def ensure_mobile_submit_source(workspace: WorkspaceStore) -> str:
    """幂等确保 `im:mobile_submit` 虚拟采集源存在（不参与定时 RSS 轮询）。"""
    ts = _now()
    with workspace.connection(write=True) as db:
        db.execute(
            """INSERT OR IGNORE INTO feed_sources
               (id, revision_id, title, url, domain, status, interval_hours, last_error,
                last_run_at, next_run_at, sampled_at, lease_token, lease_until, failures,
                adapter, locked, config_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (MOBILE_SUBMIT_SOURCE_ID, "im-v1", "手机投喂（飞书/微信）", MOBILE_SUBMIT_SOURCE_URL,
             "手机投喂", "collected", 24, None, ts, None, ts, None, None, 0, "im_submit", 0, "{}"),
        )
        db.execute("UPDATE feed_sources SET status='collected' WHERE id=? AND status='paused'", (MOBILE_SUBMIT_SOURCE_ID,))
    return MOBILE_SUBMIT_SOURCE_ID


def _upsert_feed_candidate(
    workspace: WorkspaceStore, *, url: str, title: str, excerpt: str, note: str = "",
) -> tuple[str, bool]:
    """写入或更新 `im:mobile_submit` 下的候选条目，返回 (candidate_id, created)。"""
    ensure_mobile_submit_source(workspace)
    now = _now()
    clean_title = (title or url).strip()[:300]
    body = f"[手机附言] {note.strip()}\n\n{excerpt}".strip() if note.strip() and note.strip() not in excerpt else excerpt.strip()
    body = body[:12000]
    with workspace.connection(write=True) as db:
        row = db.execute("SELECT id, title, excerpt FROM feed_candidates WHERE source_id=? AND url=?", (MOBILE_SUBMIT_SOURCE_ID, url)).fetchone()
        if row is not None:
            cand_id = str(row["id"])
            next_excerpt = body if len(body) > len(str(row["excerpt"] or "")) else str(row["excerpt"] or "")
            db.execute("UPDATE feed_candidates SET title=?, excerpt=?, seen_at=? WHERE id=?", (clean_title or row["title"], next_excerpt, now, cand_id))
            return cand_id, False
        cand_id = _id()
        db.execute(
            "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind) VALUES (?,?,?,?,?,?,?,?)",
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


@object_writer
def ingest_mobile_url(
    app_state: Any, store: ChannelStore, *,
    raw_url: str, title_hint: str = "", note: str = "", channel_id: str = "feishu",
) -> dict[str, Any]:
    """统一将手机投喂的网页 / 公开 PDF / 受限链接落入收件箱，0-Token 顺手预抓取原件。"""
    from mica.ingest.doc_extract import extract_pdf_text as _pdf_text_python

    norm_url = normalize_url(raw_url)
    try:
        norm_url = public_url(norm_url)
    except WorkspaceError as exc:
        return {"track": "rejected", "error": str(exc), "url": norm_url}

    def _save_pending(reason: str) -> dict[str, Any]:
        item = store.upsert_mobile_inbox_link(
            url=norm_url, raw_url=raw_url.strip(), title_hint=title_hint, note=note,
            channel_id=channel_id, fail_reason=reason, status="pending",
        )
        return {"track": "inbox", "clip_id": item["id"], "url": norm_url,
                "title": item["title_hint"] or norm_url, "status": "pending", "fail_reason": reason}

    if is_restricted_url(norm_url):
        return _save_pending("wechat_mp_restricted")

    if has_pdf_attachment(norm_url):
        try:
            aid = arxiv_id(norm_url)
            pdf_url = f"https://arxiv.org/pdf/{aid}.pdf" if aid else norm_url
            data, final_url = _https_get(pdf_url, "application/pdf, application/octet-stream", max_bytes=max_source_bytes(), too_large=source_too_large, check_dns=True)
            if not data or not data[:5].startswith(b"%PDF"):
                raise WorkspaceError("返回内容不是有效 PDF 文件", 422)
            original_hash = app_state.workspace.write_object(data)
            try:
                text = _pdf_text_python(data)
            except Exception:
                text = ""
            resolved_title = (title_hint or Path(urlsplit(final_url).path).name or norm_url).strip()
            item = store.upsert_mobile_inbox_link(
                url=norm_url, raw_url=final_url or raw_url.strip(), title_hint=resolved_title,
                note=note, content=text, channel_id=channel_id,
                original_hash=original_hash, media_type="application/pdf", status="captured",
            )
            return {"track": "inbox", "clip_id": item["id"], "url": norm_url,
                    "title": item["title_hint"] or norm_url, "status": "captured", "has_pdf": True}
        except Exception as exc:
            LOGGER.info("手机投喂 PDF 预下载失败 (%s): %s", norm_url, exc)
            return _save_pending(_classify_fail_reason(exc))

    try:
        page = web_capture.capture(norm_url, title=title_hint, budget=10.0)
        ReadingSources._verify_captured_page(norm_url, page)
        text = (page.text or "").strip()
        if len(text) < int(runtime_config.get("channels", "min_article_chars")):
            raise WorkspaceError("没有足够的对应文章正文", 422)
        html_raw = (page.html or "").strip()
        original_hash = app_state.workspace.write_object(html_raw.encode("utf-8")) if html_raw else ""
        resolved_title = (getattr(page, "title", "") or _extract_html_title(html_raw) or title_hint or norm_url).strip()
        item = store.upsert_mobile_inbox_link(
            url=norm_url, raw_url=(page.url or raw_url).strip(), title_hint=resolved_title,
            note=note, content=text, channel_id=channel_id,
            original_hash=original_hash, media_type="text/html", status="captured",
        )
        return {"track": "inbox", "clip_id": item["id"], "url": norm_url,
                "title": item["title_hint"] or norm_url, "status": "captured", "has_pdf": False}
    except Exception as exc:
        LOGGER.info("手机投喂网页预抓取失败 (%s): %s", norm_url, exc)
        return _save_pending(_classify_fail_reason(exc))


@object_writer
def ingest_mobile_file(
    app_state: Any, store: ChannelStore, *,
    file_name: str, data: bytes, channel_id: str = "feishu", note: str = "",
) -> dict[str, Any]:
    """统一将手机上传的文件附件暂存至本地 CAS + 收件箱（默认勾选私密）。"""
    from mica.ingest.doc_extract import MEDIA_TYPES, extract_docx_text as _docx_text, extract_pdf_text as _pdf_text_python

    clean_name = (file_name or "mobile_file").replace("\\", "/").rsplit("/", 1)[-1].strip()
    ext = Path(clean_name).suffix.lower()
    if ext not in MEDIA_TYPES:
        raise WorkspaceError(f"暂仅支持 PDF / DOCX / MD / TXT / HTML 等文档格式（收到：{clean_name}）", 415)
    if not data:
        raise WorkspaceError("文件为空", 422)
    if len(data) > max_source_bytes():
        raise source_too_large(len(data), 422)

    original_hash = app_state.workspace.write_object(data)
    try:
        text = _pdf_text_python(data) if ext == ".pdf" else (_docx_text(data) if ext == ".docx" else data.decode("utf-8", errors="ignore"))
    except Exception:
        text = ""

    title = Path(clean_name).stem[:120] or clean_name
    item = store.upsert_mobile_inbox_file(
        file_name=clean_name, title_hint=title, media_type=MEDIA_TYPES[ext],
        original_hash=original_hash, content=text, note=note, channel_id=channel_id, is_private=True,
    )
    return {"track": "inbox", "clip_id": item["id"], "title": item["title_hint"] or title,
            "file_name": clean_name, "status": "captured", "is_private": True}
