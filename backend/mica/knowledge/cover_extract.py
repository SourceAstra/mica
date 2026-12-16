"""发现页封面：优先正文插图，回退网页分享图或论文首页。"""
from __future__ import annotations

import base64
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import struct
from typing import Any
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from . import runlog
from .source_excerpt import _CONTENT_CONTAINER_CLASSES, _HEAVY_HTML_RE
from .sources import _https_get, public_url
from .workspace import WorkspaceError, _validate_figure_bytes

COVER_VERSION = 1
_FIGURE_NUMBER = re.compile(r"^\s*(?:fig(?:ure)?\.?|图)\s*\d+", re.I)
MAX_COVER_BYTES = 2 * 1024 * 1024
MAX_COVER_WIDTH = 880
_SKIP_IMG_RE = re.compile(
    r"(?<![a-z])(?:avatars?|logo|icon|favicon|qrcode|emoji|spacer|badge|pixel|tracker|blank|placeholder|spinner|gravatar|default-og|doubleclick)(?![a-z])",
    re.I,
)
_ARXIV_ABS_RE = re.compile(r"^https?://(?:www\.)?arxiv\.org/abs/([0-9]{4}\.[0-9]{4,5}(?:v\d+)?)", re.I)
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_DATA_IMG_RE = re.compile(r"data:image/(?:png|jpeg|webp|gif);base64,[A-Za-z0-9+/=]+", re.I)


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


def _encode_pixmap(pix: Any, *, max_width: int = MAX_COVER_WIDTH, quality: int = 82) -> bytes:
    """将 fitz.Pixmap 合成白底、按需等比缩放至宽 <= max_width 并编码。"""
    import fitz  # type: ignore[import-not-found]

    if pix.alpha or pix.width > max_width:
        scale = max_width / float(pix.width) if pix.width > max_width else 1.0
        nw, nh = max(1, int(round(pix.width * scale))), max(1, int(round(pix.height * scale)))
        tmp = fitz.open()
        try:
            page = tmp.new_page(width=nw, height=nh)
            page.insert_image(fitz.Rect(0, 0, nw, nh), pixmap=pix)
            pix = page.get_pixmap(dpi=72, alpha=False)
        finally:
            tmp.close()
    elif pix.n > 3 or pix.colorspace != fitz.csRGB:
        pix = fitz.Pixmap(fitz.csRGB, pix)
    for fmt, kwargs in (("jpg", {"jpg_quality": quality}), ("png", {})):
        try:
            encoded = pix.tobytes(fmt, **kwargs)
            if detect_cover_mime(encoded):
                return encoded
        except Exception:
            continue
    return b""


def compress_image(
    raw: bytes, mime: str = "", *, max_width: int = 1280, quality: int = 80, min_bytes: int = 60_000,
) -> tuple[bytes, str]:
    """按需缩放并白底压缩 PNG/JPEG；压缩未明显变小或异常时保留原图。"""
    detected = detect_cover_mime(raw)
    if detected:
        mime = detected
    if mime not in ("image/png", "image/jpeg") or len(raw) <= min_bytes:
        return raw, mime
    dims = _image_size(raw)
    if dims and (dims[0] > 16384 or dims[1] > 16384 or dims[0] * dims[1] > 32_000_000):
        return raw, mime
    try:
        import fitz  # type: ignore[import-not-found]

        pix = fitz.Pixmap(raw)
        encoded = _encode_pixmap(pix, max_width=max_width, quality=quality)
        if encoded and (len(encoded) < int(len(raw) * 0.85) or (pix.width > max_width and len(encoded) < len(raw))):
            return encoded, detect_cover_mime(encoded) or mime
    except Exception:
        pass
    return raw, mime


def _compress_image_bytes(raw: bytes, *, min_w: int, min_h: int, min_ratio: float, max_ratio: float) -> bytes:
    """校验尺寸与比例，优先用 PyMuPDF 压缩缩放；无 PyMuPDF 时回退纯 stdlib 校验原图。"""
    mime = detect_cover_mime(raw)
    if not mime:
        return b""
    try:
        dims = _image_size(raw)
        if dims and (dims[0] > 16384 or dims[1] > 16384 or dims[0] * dims[1] > 32_000_000):
            return b""  # Pixmap 解码前拦截超高分辨率图，防 OOM。
        pix = None
        if mime == "image/webp":
            _validate_figure_bytes(".webp", raw)
        else:
            try:
                import fitz  # type: ignore[import-not-found]
            except ImportError:
                pass
            else:
                pix = fitz.Pixmap(raw)
                dims = pix.width, pix.height
        if not dims:
            return b""
        w, h = dims
        if w < min_w or h < min_h or not (min_ratio <= (w / float(h)) <= max_ratio):
            return b""
        if pix is not None:
            return _encode_pixmap(pix)
        return raw if len(raw) <= MAX_COVER_BYTES else b""
    except Exception:
        return b""


def _web_images(html: str, page_url: str) -> tuple[list[str], list[str]]:
    inline_map: dict[str, str] = {}

    def _stash_data_img(match: re.Match[str]) -> str:
        token = f"__mica_data_{len(inline_map)}__"
        inline_map[token] = match.group(0)
        return token

    compact = _DATA_IMG_RE.sub(_stash_data_img, html)
    soup = BeautifulSoup(_HEAVY_HTML_RE.sub(" ", compact)[:350_000], "html.parser")
    for node in soup.select("nav, header, footer, aside, [hidden], [role=banner], [role=navigation], .author, [itemprop=author]"):
        node.extract()
    selectors = ["#js_content", "[itemprop=articleBody]", "[role=article]"]
    selectors.extend(f".{name}, #{name}" for name in _CONTENT_CONTAINER_CLASSES)
    roots = [tag for tag in soup.select(", ".join(selectors)) if tag.find("img")]
    roots = roots or soup.select("article") or soup.select("main")
    root = max(roots, key=lambda tag: len(tag.get_text(strip=True)), default=soup)
    base = soup.find("base", href=True)
    ranked: dict[str, tuple[bool, ...]] = {}
    shares: list[str] = []

    def _url(src: str | None) -> str:
        if not src:
            return ""
        stripped = src.strip()
        if stripped in inline_map:
            return inline_map[stripped]
        if stripped.startswith("data:"):
            return ""
        try:
            url = urljoin(urljoin(page_url, base["href"]) if base else page_url, stripped)
            if urlsplit(url).path.lower().endswith((".svg", ".ico", ".avif")) or _SKIP_IMG_RE.search(url):
                return ""
            return public_url(url)
        except (ValueError, WorkspaceError):
            return ""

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

    for img in root.find_all("img", limit=96):
        figure = img.find_parent("figure")
        if not roots and not figure and not img.find_parent("p"):
            continue
        alt = str(img.get("alt", ""))
        if _SKIP_IMG_RE.search(" ".join([alt, *img.get("class", [])])) or img.find_parent(attrs={"rel": "author"}):
            continue
        width, height = str(img.get("width", ""))[:8], str(img.get("height", ""))[:8]
        if (width.isdecimal() and int(width) < 240) or (height.isdecimal() and int(height) < 120):
            continue
        sibling = img.find_next_sibling() or img.parent.find_next_sibling()
        caption = figure.find("figcaption") if figure else None
        label = caption or (sibling if sibling and not sibling.find("img") else None)
        numbered = bool(_FIGURE_NUMBER.match(alt) or (label and _FIGURE_NUMBER.match(label.get_text(strip=True)[:48])))
        rank = (numbered, bool(caption), bool(figure), bool(alt.strip()), width.isdecimal())
        picture = img.find_parent("picture")
        sources = picture.find_all("source", limit=3) if picture else []
        for src in (img.get("data-src"), img.get("data-original"), _best_srcset(img.get("srcset")),
                    *(_best_srcset(tag.get("srcset")) for tag in sources), img.get("src")):
            url = _url(src)
            if url:
                ranked[url] = max(rank, ranked.get(url, ()))
                break

    for tag in soup.select('meta[property="og:image"], meta[name="twitter:image"], meta[property="twitter:image"]'):
        url = _url(tag.get("content"))
        if url and url not in ranked and url not in shares:
            shares.append(url)
    return sorted(ranked, key=ranked.__getitem__, reverse=True), shares


def _web_cover_bytes(html: str, page_url: str, *, body_only: bool = False) -> tuple[bytes, str, str]:
    candidates, shares = _web_images(html, page_url)
    is_arxiv_fig = False
    arxiv = _ARXIV_ABS_RE.match(page_url)
    failed = False
    if arxiv:
        arxiv_html_url = f"https://arxiv.org/html/{arxiv.group(1)}"
        try:
            raw_html, _ = _https_get(
                public_url(arxiv_html_url), "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
                deadline_seconds=4.5, check_dns=True, max_bytes=512 * 1024,
            )
            figures, _ = _web_images(raw_html.decode("utf-8", errors="ignore"), arxiv_html_url + "/")
            if figures:
                candidates = figures
                is_arxiv_fig = True
        except Exception:
            failed = True
    parsed = urlsplit(page_url)
    extra = {"Referer": f"{parsed.scheme}://{parsed.netloc}/"}
    if body_only:
        shares = []
    # 最多试六张，给分享图保留兜底机会。
    shares = shares[:2]
    for img_url in candidates[:6 - len(shares)] + shares:
        try:
            if img_url.startswith("data:image/"):
                raw = base64.b64decode(img_url.split(",", 1)[1], validate=False)
            else:
                raw, _ = _https_get(
                    img_url, "image/webp,image/jpeg,image/png,image/*;q=0.8,*/*;q=0.5",
                    deadline_seconds=6.0, check_dns=True, max_bytes=MAX_COVER_BYTES, extra_headers=extra,
                )
        except Exception:
            failed = True
            continue
        encoded = _compress_image_bytes(raw, min_w=240, min_h=120, min_ratio=0.35, max_ratio=3.5)
        if encoded:
            if img_url in shares:
                return encoded, "web_image", "share"
            return encoded, ("pdf_figure" if is_arxiv_fig else "web_image"), ""
    if body_only and failed:
        raise WorkspaceError("正文图读取失败，保留原封面", 422)
    return b"", "", ""


def extract_web_cover(workspace: Any, html: str, page_url: str) -> tuple[str, str, str]:
    try:
        return _store_cover(workspace, _web_cover_bytes(html, page_url))
    except Exception:
        return "", "", ""


def _captioned_figure(page: Any, fitz: Any) -> bytes:
    captions = [fitz.Rect(b[:4]) for b in page.get_text("blocks", sort=True) if _FIGURE_NUMBER.match(b[4])]
    if not captions:
        return b""
    graphics = [fitz.Rect(img["bbox"]) for img in page.get_image_info()]
    paths = page.get_drawings()
    if 0 < len(paths) <= 2000 and hasattr(page, "cluster_drawings"):
        graphics.extend(page.cluster_drawings(drawings=paths, x_tolerance=10, y_tolerance=10))
    for caption in captions:
        # 只合并同栏且紧贴图注上方的图形，保留坐标轴和图内文字。
        nearby = [r for r in graphics if -2 <= caption.y0 - r.y1 <= 36 and r.height >= 40
                  and caption.x0 - 10 <= (r.x0 + r.x1) / 2 <= caption.x1 + 10]
        if not nearby:
            continue
        clip = fitz.Rect(caption.x0, min(r.y0 for r in nearby) - 6, caption.x1, caption.y0)
        for rect in nearby:
            clip |= rect
        clip &= page.rect
        if clip.width < 120 or clip.height < 60 or not 0.38 <= clip.width / clip.height <= 3.2:
            continue
        scale = min(3, MAX_COVER_WIDTH / clip.width)
        pix = page.get_pixmap(clip=clip, matrix=fitz.Matrix(scale, scale), alpha=False)
        if not _is_low_variance_rgb(pix.samples, pix.n):
            return _encode_pixmap(pix)
    return b""


def _pdf_cover_bytes(pdf_bytes: bytes) -> tuple[bytes, str, str]:
    """先找前四页带图注的插图，再退到内嵌位图和首页。"""
    if not pdf_bytes or not pdf_bytes.startswith(b"%PDF-"):
        return b"", "", ""
    try:
        import fitz  # type: ignore[import-not-found]
    except ImportError:
        return b"", "", ""
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    except Exception:
        return b"", "", ""
    try:
        page_count = len(doc)
        if page_count <= 0:
            return b"", "", ""
        meta = str(page_count)
        for page_idx in range(min(4, page_count)):
            try:
                encoded = _captioned_figure(doc[page_idx], fitz)
                if encoded:
                    return encoded, "pdf_figure", meta
            except Exception as exc:
                runlog.log("COVER", "caption", "skipped", page=page_idx + 1, error=type(exc).__name__)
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
                        return encoded, "pdf_figure", meta
                except Exception:
                    continue

        page0 = doc[0]
        rect = page0.rect
        clip = fitz.Rect(0, 0, rect.width, min(rect.height, rect.width * 0.72))
        pix0 = page0.get_pixmap(dpi=110, clip=clip, alpha=False)
        encoded = _encode_pixmap(pix0)
        if encoded:
            return encoded, "pdf_page1", meta
    except Exception:
        return b"", "", ""
    finally:
        doc.close()
    return b"", "", ""


def extract_pdf_cover(workspace: Any, pdf_bytes: bytes) -> tuple[str, str, str]:
    return _store_cover(workspace, _pdf_cover_bytes(pdf_bytes))


def _store_cover(workspace: Any, selected: tuple[bytes, str, str]) -> tuple[str, str, str]:
    data, kind, meta = selected
    return (workspace.write_object(data), kind, meta) if data else ("", "", "")


def save_candidate_cover(
    workspace: Any, candidate_id: str, *, html: str = "", page_url: str = "", pdf_bytes: bytes = b"",
    pdf_hash: str = "", material_revision: int | None = None,
) -> tuple[str, str, str]:
    """在存储锁外选图，提交时复核原封面、材料版本及论文原件。"""
    try:
        with workspace.connection() as db:
            row = db.execute(
                "SELECT cover_hash, cover_kind, cover_meta, cover_version, material_revision FROM feed_candidates WHERE id=?",
                (candidate_id,),
            ).fetchone()
        if row is None or (material_revision is not None and material_revision != row["material_revision"]):
            return "", "", ""
        previous = row["cover_hash"]
        if previous and row["cover_kind"] == "pdf_figure":
            return "", "", ""
        if pdf_hash or pdf_bytes:
            if row["cover_kind"] == "pdf_page1" and row["cover_version"] >= COVER_VERSION:
                return "", "", ""
            selected = _pdf_cover_bytes(workspace.read_object(pdf_hash) if pdf_hash else pdf_bytes)
            if not selected[0]:
                return "", "", ""
            if previous and selected[1] != "pdf_figure":
                selected = (b"", "", "")
        elif html and page_url:
            if previous and (row["cover_kind"] != "web_image" or (
                row["cover_version"] >= COVER_VERSION and row["cover_meta"] != "share"
            )):
                return "", "", ""
            selected = _web_cover_bytes(html, page_url, body_only=bool(previous))
        else:
            return "", "", ""
        if not selected[0] and not previous:
            return "", "", ""
        with workspace.object_maintenance(exclusive=False):
            digest, kind, meta = _store_cover(workspace, selected) if selected[0] else (
                previous, row["cover_kind"], row["cover_meta"],
            )
            with workspace.connection(write=True) as db:
                attached = db.execute(
                    """UPDATE feed_candidates SET cover_version=?, cover_hash=?, cover_kind=?, cover_meta=?
                       WHERE id=? AND cover_hash=? AND material_revision=? AND cover_version=?
                         AND (?='' OR EXISTS (
                             SELECT 1 FROM paper_downloads WHERE candidate_id=feed_candidates.id AND source_hash=?
                         ))""",
                    (COVER_VERSION, digest, kind, meta,
                     candidate_id, previous, row["material_revision"], row["cover_version"], pdf_hash, pdf_hash),
                ).rowcount
        if attached and selected[0]:
            return digest, kind, meta
    except Exception as exc:
        runlog.log("COVER", "select", "failed", candidate=candidate_id[:12], error=type(exc).__name__)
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
            row = db.execute("SELECT cover_hash, material_revision FROM feed_candidates WHERE id=?", (candidate_id,)).fetchone()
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
        return save_candidate_cover(workspace, candidate_id, html=html_text, page_url=final_url or clean_url,
                                    material_revision=row["material_revision"])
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
