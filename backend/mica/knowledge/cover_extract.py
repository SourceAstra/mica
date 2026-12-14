"""发现页信号卡片封面提取（三层回退的后端 Tier 1/2：网页首图、PDF Figure 1 与首页缩略图）。"""
from __future__ import annotations

import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import struct
from typing import Any
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from .sources import _https_get, public_url

MAX_COVER_BYTES = 2 * 1024 * 1024
MAX_COVER_WIDTH = 880
_SKIP_IMG_RE = re.compile(
    r"(?:avatar|logo|icon|favicon|qrcode|emoji|spacer|badge|pixel|tracker|blank|placeholder|spinner|gravatar|default-og|doubleclick)",
    re.I,
)
_ARXIV_ABS_RE = re.compile(r"^https?://(?:www\.)?arxiv\.org/abs/([0-9]{4}\.[0-9]{4,5}(?:v\d+)?)", re.I)
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def detect_cover_mime(data: bytes) -> str:
    """按文件魔数识别合法封面图片 MIME，非图片返回空串。"""
    if len(data) < 12:
        return ""
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return ""


def _image_size(data: bytes) -> tuple[int, int] | None:
    """零依赖读取常见位图尺寸（PNG/JPEG/GIF/WEBP），供无 fitz 环境或快速预检使用。"""
    mime = detect_cover_mime(data)
    if mime == "image/png" and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if mime == "image/gif" and len(data) >= 10:
        return struct.unpack("<HH", data[6:10])
    if mime == "image/webp" and len(data) >= 30:
        chunk = data[12:16]
        if chunk == b"VP8X" and len(data) >= 30:
            w = 1 + int.from_bytes(data[24:27], "little")
            h = 1 + int.from_bytes(data[27:30], "little")
            return w, h
        if chunk == b"VP8 " and len(data) >= 30:
            w, h = struct.unpack("<HH", data[26:30])
            return w & 0x3FFF, h & 0x3FFF
        if chunk == b"VP8L" and len(data) >= 25:
            bits = int.from_bytes(data[21:25], "little")
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if mime == "image/jpeg":
        i = 2
        n = len(data)
        while i + 9 < n:
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h, w = struct.unpack(">HH", data[i + 5 : i + 9])
                return w, h
            if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            seg_len = struct.unpack(">H", data[i + 2 : i + 4])[0]
            if seg_len < 2:
                break
            i += 2 + seg_len
    return None


def _is_low_variance_rgb(samples: bytes, stride: int) -> bool:
    """抽样检测纯黑/纯白/单色图（替代 Pillow ImageStat.stddev）。"""
    total_px = len(samples) // max(stride, 1)
    if total_px < 16 or stride < 3:
        return True
    step = max(1, total_px // 256)
    vals: list[float] = []
    for idx in range(0, total_px, step):
        off = idx * stride
        vals.append(0.299 * samples[off] + 0.587 * samples[off + 1] + 0.114 * samples[off + 2])
    mean = sum(vals) / len(vals)
    var = sum((v - mean) ** 2 for v in vals) / len(vals)
    return math.sqrt(var) < 6.0


def _encode_pixmap(pix: Any, *, max_width: int = MAX_COVER_WIDTH) -> bytes:
    """将 fitz.Pixmap 转为 RGB、按需等比缩放至宽 <= max_width 并编码（优先 WebP，回退 JPEG/PNG）。"""
    import fitz  # type: ignore[import-not-found]

    if pix.alpha or pix.n > 3 or pix.colorspace != fitz.csRGB:
        pix = fitz.Pixmap(fitz.csRGB, pix)
    if pix.width > max_width:
        scale = max_width / float(pix.width)
        nw, nh = max(1, int(round(pix.width * scale))), max(1, int(round(pix.height * scale)))
        tmp = fitz.open()
        try:
            page = tmp.new_page(width=nw, height=nh)
            page.insert_image(fitz.Rect(0, 0, nw, nh), pixmap=pix)
            pix = page.get_pixmap(dpi=72, alpha=False)
        finally:
            tmp.close()
    for fmt, kwargs in (("webp", {"jpg_quality": 82}), ("jpg", {"jpg_quality": 82}), ("png", {})):
        try:
            encoded = pix.tobytes(fmt, **kwargs)
            if detect_cover_mime(encoded):
                return encoded
        except Exception:
            continue
    return b""


def _compress_image_bytes(raw: bytes, *, min_w: int, min_h: int, min_ratio: float, max_ratio: float) -> bytes:
    """校验尺寸与比例，优先用 PyMuPDF 压缩缩放；无 PyMuPDF 时回退纯 stdlib 校验原图。"""
    if not detect_cover_mime(raw):
        return b""
    try:
        import fitz  # type: ignore[import-not-found]

        dims = _image_size(raw)
        if dims and (dims[0] > 16384 or dims[1] > 16384 or dims[0] * dims[1] > 32_000_000):
            return b""  # Pixmap 解码前拦截超高分辨率图，防 OOM。
        pix = fitz.Pixmap(raw)
        w, h = pix.width, pix.height
        if w < min_w or h < min_h or not (min_ratio <= (w / float(h)) <= max_ratio):
            return b""
        return _encode_pixmap(pix)
    except ImportError:
        dims = _image_size(raw)
        if not dims:
            return b""
        w, h = dims
        if w < min_w or h < min_h or not (min_ratio <= (w / float(h)) <= max_ratio):
            return b""
        return raw if len(raw) <= MAX_COVER_BYTES else b""
    except Exception:
        return b""


def _candidate_web_image_urls(html: str, page_url: str) -> list[str]:
    """按正文容器（#js_content/article/main）首图 → og:image / twitter:image 顺序收集候选图 URL。"""
    if not html or not page_url:
        return []
    soup = BeautifulSoup(html[:350_000], "html.parser")
    urls: list[str] = []
    seen: set[str] = set()

    def _add(raw_src: str) -> None:
        s = (raw_src or "").strip()
        if not s or s.startswith("data:"):
            return
        full = urljoin(page_url, s)
        low = full.lower()
        path = urlsplit(low).path
        if path.endswith((".svg", ".ico")) or _SKIP_IMG_RE.search(low):
            return
        if full not in seen:
            seen.add(full)
            urls.append(full)

    def _dim_ok(val: Any, minimum: int) -> bool:
        if val is None:
            return True
        m = re.match(r"^\s*(\d+)", str(val))
        return not m or int(m.group(1)) >= minimum

    # 优先社交分享头图（GitHub / 博客 / Substack 通常质量显著高于正文首张杂图）
    for attr, key in (("property", "og:image"), ("name", "twitter:image"), ("property", "twitter:image")):
        tag = soup.find("meta", attrs={attr: re.compile(f"^{re.escape(key)}$", re.I)})
        if tag and tag.get("content"):
            _add(str(tag["content"]))

    def _best_srcset(srcset_val: Any) -> str:
        best_url, best_w = "", -1
        for part in str(srcset_val or "").split(","):
            tokens = part.strip().split()
            if not tokens:
                continue
            cand_u = tokens[0]
            w = 0
            if len(tokens) >= 2:
                mw = re.match(r"^(\d+)(?:w|x)$", tokens[1], re.I)
                if mw:
                    w = int(mw.group(1))
            if w >= best_w:
                best_w, best_url = w, cand_u
        return best_url

    containers = soup.select("#js_content, article, main, figure") or [soup]
    for box in containers:
        for src_tag in box.find_all("source", limit=12):
            if src_tag.get("srcset"):
                _add(_best_srcset(src_tag.get("srcset")))
                if len(urls) >= 6:
                    break
        for img in box.find_all("img", limit=24):
            if not (_dim_ok(img.get("width"), 240) and _dim_ok(img.get("height"), 120)):
                continue
            raw_src = (
                img.get("data-src")
                or img.get("data-original")
                or _best_srcset(img.get("srcset"))
                or img.get("src")
                or ""
            )
            _add(str(raw_src))
            if len(urls) >= 6:
                break
        if len(urls) >= 6:
            break
    return urls


def extract_web_cover(workspace: Any, html: str, page_url: str) -> tuple[str, str, str]:
    """从网页 HTML 提取首张合格大图或 og:image（arXiv /abs/ 自动尝试 /html/ 首图），SSRF 校验+防盗链拉取并写入对象库。"""
    try:
        candidates = _candidate_web_image_urls(html, page_url)
        effective_url = page_url
        is_arxiv_fig = False
        if not candidates:
            m_arxiv = _ARXIV_ABS_RE.match((page_url or "").strip())
            if m_arxiv:
                arxiv_html_url = f"https://arxiv.org/html/{m_arxiv.group(1)}"
                try:
                    raw_html, _ = _https_get(
                        public_url(arxiv_html_url),
                        "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
                        deadline_seconds=4.5,
                        check_dns=True,
                        max_bytes=512 * 1024,
                    )
                    candidates = _candidate_web_image_urls(
                        raw_html.decode("utf-8", errors="ignore"),
                        arxiv_html_url + "/",
                    )
                    if candidates:
                        effective_url = arxiv_html_url + "/"
                        is_arxiv_fig = True
                except Exception:
                    pass
        if not candidates:
            return "", "", ""
        parsed = urlsplit(effective_url)
        referer = f"{parsed.scheme}://{parsed.netloc}/" if parsed.scheme and parsed.netloc else ""
        extra = {"Referer": referer} if referer else None
        for img_url in candidates[:6]:
            try:
                safe_url = public_url(img_url)
                raw, _ = _https_get(
                    safe_url,
                    "image/webp,image/jpeg,image/png,image/*;q=0.8,*/*;q=0.5",
                    deadline_seconds=6.0,
                    check_dns=True,
                    max_bytes=MAX_COVER_BYTES,
                    extra_headers=extra,
                )
            except Exception:
                continue
            encoded = _compress_image_bytes(raw, min_w=240, min_h=120, min_ratio=0.35, max_ratio=3.5)
            if encoded:
                digest = workspace.write_object(encoded)
                return digest, ("pdf_figure" if is_arxiv_fig else "web_image"), ""
    except Exception:
        return "", "", ""
    return "", "", ""


def extract_pdf_cover(workspace: Any, pdf_bytes: bytes) -> tuple[str, str, str]:
    """从 PDF 提取前 3 页首张合格内嵌大图（pdf_figure），否则渲染首页上半 3:2 缩略图（pdf_page1）。"""
    if not pdf_bytes or not pdf_bytes.startswith(b"%PDF-"):
        return "", "", ""
    try:
        import fitz  # type: ignore[import-not-found]
    except ImportError:
        return "", "", ""
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    except Exception:
        return "", "", ""
    try:
        page_count = len(doc)
        if page_count <= 0:
            return "", "", ""
        meta = str(page_count)
        seen_xrefs: set[int] = set()
        for page_idx in range(min(4, page_count)):
            page = doc[page_idx]
            for info in page.get_images(full=True):
                xref, smask, w, h = info[0], info[1], info[2], info[3]
                if xref in seen_xrefs or w < 260 or h < 150 or not (0.38 <= (w / float(h)) <= 3.2):
                    continue
                seen_xrefs.add(xref)
                try:
                    if smask:
                        rects = page.get_image_rects(xref)
                        if not rects:
                            continue
                        pix = page.get_pixmap(clip=rects[0], dpi=150, alpha=False)
                    else:
                        pix = fitz.Pixmap(doc, xref)
                        if pix.alpha or pix.n > 3 or pix.colorspace != fitz.csRGB:
                            pix = fitz.Pixmap(fitz.csRGB, pix)
                    if _is_low_variance_rgb(pix.samples, pix.n):
                        continue
                    encoded = _encode_pixmap(pix)
                    if encoded:
                        return workspace.write_object(encoded), "pdf_figure", meta
                except Exception:
                    continue

        page0 = doc[0]
        rect = page0.rect
        clip = fitz.Rect(0, 0, rect.width, min(rect.height, rect.width * 0.72))
        pix0 = page0.get_pixmap(dpi=110, clip=clip, alpha=False)
        encoded = _encode_pixmap(pix0)
        if encoded:
            return workspace.write_object(encoded), "pdf_page1", meta
    except Exception:
        return "", "", ""
    finally:
        doc.close()
    return "", "", ""


def save_candidate_cover(
    workspace: Any, candidate_id: str, *, html: str = "", page_url: str = "", pdf_bytes: bytes = b"",
    pdf_hash: str = "", material_revision: int | None = None,
) -> tuple[str, str, str]:
    """统一挂载入口：若候选尚未有封面，静默提取并回写 feed_candidates（绝不抛异常）。"""
    try:
        with workspace.connection() as db:
            cols = {r[1] for r in db.execute("PRAGMA table_info(feed_candidates)")}
            if "cover_hash" not in cols:
                return "", "", ""
            row = db.execute("SELECT cover_hash FROM feed_candidates WHERE id=?", (candidate_id,)).fetchone()
            if row is None or str(row["cover_hash"] or "").strip():
                return "", "", ""
        with workspace.object_maintenance(exclusive=False):
            if pdf_hash:
                pdf_bytes = workspace.read_object(pdf_hash)
            if pdf_bytes:
                cover_hash, cover_kind, cover_meta = extract_pdf_cover(workspace, pdf_bytes)
            elif html and page_url:
                cover_hash, cover_kind, cover_meta = extract_web_cover(workspace, html, page_url)
            else:
                return "", "", ""
            if not cover_hash:
                return "", "", ""
            with workspace.connection(write=True) as db:
                attached = db.execute(
                    """UPDATE feed_candidates SET cover_hash=?, cover_kind=?, cover_meta=?
                       WHERE id=? AND cover_hash='' AND (? IS NULL OR material_revision=?)
                         AND (?='' OR EXISTS (
                             SELECT 1 FROM paper_downloads WHERE candidate_id=feed_candidates.id AND source_hash=?
                         ))""",
                    (
                        cover_hash, cover_kind, cover_meta, candidate_id,
                        material_revision, material_revision, pdf_hash, pdf_hash,
                    ),
                ).rowcount
        return (cover_hash, cover_kind, cover_meta) if attached else ("", "", "")
    except Exception:
        return "", "", ""


def is_valid_cover_hash(cover_hash: str) -> bool:
    return bool(_HEX64_RE.fullmatch(cover_hash or ""))


_WEB_COVER_COOLDOWN_SEC = 6 * 3600
_WEB_COVER_LOCK = threading.Lock()
_WEB_COVER_ATTEMPTS: dict[str, float] = {}
_WEB_COVER_EXECUTOR: ThreadPoolExecutor | None = None


def _cover_executor() -> ThreadPoolExecutor:
    global _WEB_COVER_EXECUTOR
    if _WEB_COVER_EXECUTOR is None:
        _WEB_COVER_EXECUTOR = ThreadPoolExecutor(max_workers=3, thread_name_prefix="mica-cover")
    return _WEB_COVER_EXECUTOR


def fetch_web_cover_for_url(workspace: Any, candidate_id: str, page_url: str) -> tuple[str, str, str]:
    """为仅有链接/短摘的网页候选补抓页面 HTML 并提取封面图（含 SSRF 校验，绝不抛异常）。"""
    clean_url = str(page_url or "").strip()
    if not candidate_id or not clean_url.startswith(("http://", "https://")):
        return "", "", ""
    try:
        with workspace.connection() as db:
            cols = {r[1] for r in db.execute("PRAGMA table_info(feed_candidates)")}
            if "cover_hash" not in cols:
                return "", "", ""
            row = db.execute("SELECT cover_hash FROM feed_candidates WHERE id=?", (candidate_id,)).fetchone()
            if row is None or str(row["cover_hash"] or "").strip():
                return "", "", ""
        fetched = _https_get(
            clean_url,
            "text/html,application/xhtml+xml,*/*;q=0.8",
            deadline_seconds=5.0,
            check_dns=True,
            max_bytes=1_500_000,
        )
        if not fetched:
            return "", "", ""
        raw_html, final_url = fetched
        html_text = raw_html.decode("utf-8", errors="ignore")
        if not html_text.strip():
            return "", "", ""
        return save_candidate_cover(workspace, candidate_id, html=html_text, page_url=final_url or clean_url)
    except Exception:
        return "", "", ""


def schedule_web_cover_backfill(
    workspace: Any,
    items: list[tuple[str, str]],
    *,
    max_items: int = 8,
) -> int:
    """后台异步为缺封面的网页信号补抓封面图，带 6 小时冷却去重，不阻塞列表接口。"""
    now = time.monotonic()
    picked: list[tuple[str, str]] = []
    with _WEB_COVER_LOCK:
        if len(_WEB_COVER_ATTEMPTS) > 2048:
            cutoff = now - _WEB_COVER_COOLDOWN_SEC
            for k in [k for k, ts in _WEB_COVER_ATTEMPTS.items() if ts < cutoff]:
                _WEB_COVER_ATTEMPTS.pop(k, None)
        for cid, url in items:
            if len(picked) >= max_items:
                break
            if not cid or not str(url or "").startswith(("http://", "https://")):
                continue
            last = _WEB_COVER_ATTEMPTS.get(cid)
            if last is not None and (now - last) < _WEB_COVER_COOLDOWN_SEC:
                continue
            _WEB_COVER_ATTEMPTS[cid] = now
            picked.append((cid, url))
    if not picked:
        return 0
    ex = _cover_executor()
    for cid, url in picked:
        try:
            ex.submit(fetch_web_cover_for_url, workspace, cid, url)
        except RuntimeError:
            break
    return len(picked)
