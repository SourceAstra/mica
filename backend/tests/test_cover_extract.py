"""发现页信号卡片三层封面提取与只读接口单元测试。"""
from __future__ import annotations

import os
import struct
import sys
import types
import zlib
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient

from mica.knowledge import cover_extract
from mica.knowledge.workspace import WorkspaceStore


def _make_png(width: int, height: int) -> bytes:
    """纯标准库生成合法 PNG（带非单色条纹像素），零第三方依赖。"""
    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    # 轻量扫描线：每行固定过滤字节 0 + 渐变 RGB
    row_a = b"\x00" + (b"\x17\x59\x4a\xf0\xf4\xf2" * ((width + 1) // 2))[: width * 3]
    raw = row_a * height
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw, 1)) + _chunk(b"IEND", b"")


def test_web_cover_filters_noise_falls_back_og_and_blocks_ssrf(tmp_path: Path):
    ws = WorkspaceStore(tmp_path / "ws")
    good_png = _make_png(480, 300)
    small_png = _make_png(120, 80)

    # 1. 过滤 avatar/logo/qrcode/小图，命中正文 data-src 首图
    html_main = """
    <html><head><meta property="og:image" content="https://cdn.example.com/og.png"></head>
    <body>
      <div id="js_content">
        <img src="https://cdn.example.com/avatar.png" width="400" height="300" />
        <img src="https://cdn.example.com/qrcode_wx.png" width="400" height="300" />
        <img src="https://cdn.example.com/tiny.png" width="120" height="80" />
        <img data-src="https://cdn.example.com/hero_arch.png" />
      </div>
    </body></html>
    """
    fetched: list[tuple[str, dict | None]] = []

    def fake_get(url, accept, **kwargs):
        fetched.append((url, kwargs.get("extra_headers")))
        if "hero_arch.png" in url:
            return good_png, url
        return small_png, url

    with patch.object(cover_extract, "_https_get", side_effect=fake_get):
        h, kind, meta = cover_extract.extract_web_cover(ws, html_main, "https://mp.weixin.qq.com/s/demo")
    assert h and cover_extract.is_valid_cover_hash(h)
    assert kind == "web_image" and meta == ""
    assert [u for u, _ in fetched[:2]] == ["https://cdn.example.com/og.png", "https://cdn.example.com/hero_arch.png"]
    assert fetched[1][1] == {"Referer": "https://mp.weixin.qq.com/"}

    # 2. 正文无合格图时回退 og:image
    html_og = """
    <html><head><meta property="og:image" content="https://cdn.example.com/og_banner.png"></head>
    <body><article><img src="data:image/svg+xml;base64,PHN2Zz4=" /><img src="/logo.png" /></article></body></html>
    """
    with patch.object(cover_extract, "_https_get", return_value=(good_png, "https://cdn.example.com/og_banner.png")):
        h2, kind2, _ = cover_extract.extract_web_cover(ws, html_og, "https://blog.example.com/post")
    assert h2 and kind2 == "web_image"

    # 3. 拒绝内网/回环地址（SSRF）
    html_ssrf = '<html><body><article><img src="http://127.0.0.1:8080/secret.png" /><img src="http://192.168.1.5/a.png" /></article></body></html>'
    called = []
    with patch.object(cover_extract, "_https_get", side_effect=lambda *a, **kw: called.append(a)):
        assert cover_extract.extract_web_cover(ws, html_ssrf, "https://example.com/a") == ("", "", "")
    assert not called


def test_pdf_cover_figure_and_page1_fallback(tmp_path: Path):
    ws = WorkspaceStore(tmp_path / "ws")
    good_png = _make_png(480, 300)

    class _FakeRect:
        def __init__(self, x0=0, y0=0, width=600, height=800):
            self.width, self.height = width, height

    class _FakePixmap:
        def __init__(self, *args, **kwargs):
            self.width, self.height, self.alpha, self.n = 480, 300, 0, 3
            self.colorspace = "RGB"
            # 非单色样本
            self.samples = bytes([10, 80, 120, 240, 220, 200] * 100)

        def tobytes(self, fmt="png", **kwargs):
            return good_png

    class _FakePage:
        def __init__(self, images):
            self._images = images
            self.rect = _FakeRect()

        def get_images(self, full=True):
            return self._images

        def get_pixmap(self, **kwargs):
            return _FakePixmap()

    class _FakeDoc:
        def __init__(self, pages):
            self._pages = pages

        def __len__(self):
            return len(self._pages)

        def __getitem__(self, idx):
            return self._pages[idx]

        def close(self):
            pass

    fake_fitz = types.ModuleType("fitz")
    fake_fitz.csRGB = "RGB"
    fake_fitz.Rect = _FakeRect
    fake_fitz.Pixmap = _FakePixmap

    # 1. 含合格内嵌大图 -> 命中 pdf_figure（跳过 smask 与小图）
    pages_with_fig = [_FakePage([(1, 1, 500, 300), (2, 0, 100, 100), (3, 0, 640, 400)]), _FakePage([])]
    fake_fitz.open = lambda stream=None, filetype=None: _FakeDoc(pages_with_fig)
    with patch.dict(sys.modules, {"fitz": fake_fitz}):
        h, kind, meta = cover_extract.extract_pdf_cover(ws, b"%PDF-1.7\n%%EOF")
    assert h and kind == "pdf_figure" and meta == "2"

    # 2. 纯矢量/无位图 PDF -> 自动回退 pdf_page1 并返回正确页数
    pages_vector = [_FakePage([]), _FakePage([]), _FakePage([]), _FakePage([])]
    fake_fitz.open = lambda stream=None, filetype=None: _FakeDoc(pages_vector)
    with patch.dict(sys.modules, {"fitz": fake_fitz}):
        h2, kind2, meta2 = cover_extract.extract_pdf_cover(ws, b"%PDF-1.7\n%%EOF")
    assert h2 and kind2 == "pdf_page1" and meta2 == "4"


def test_cover_timeout_or_corrupt_bytes_degrades_silently(tmp_path: Path):
    ws = WorkspaceStore(tmp_path / "ws")
    html = '<html><body><article><img src="https://cdn.example.com/pic.png" /></article></body></html>'

    with patch.object(cover_extract, "_https_get", side_effect=TimeoutError("timed out")):
        assert cover_extract.extract_web_cover(ws, html, "https://example.com/a") == ("", "", "")

    with patch.object(cover_extract, "_https_get", return_value=(b"not-a-valid-image-bytes", "https://cdn.example.com/pic.png")):
        assert cover_extract.extract_web_cover(ws, html, "https://example.com/a") == ("", "", "")

    assert cover_extract.extract_pdf_cover(ws, b"corrupt-pdf") == ("", "", "")


def test_discovery_cover_api_validation_isolation_and_cache_headers(tmp_path: Path):
    from mica.channels.ingest import _upsert_feed_candidate
    from mica.main import create_app

    with patch.dict(os.environ, {"MICA_DATA_DIR": str(tmp_path / "ws")}), TestClient(
        create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers={"Origin": "http://127.0.0.1"}
    ) as client:
        ws = client.app.state.workspace
        briefing = client.app.state.briefing
        client.app.state.profiles.current = lambda: {"id": "test", "name": "Test"}

        # 非法 hash -> 400
        assert client.get("/api/v1/discovery/covers/not-a-valid-hash").status_code == 400

        # 对象库中存在但未登记在 feed_candidates.cover_hash 的私密对象 -> 404（防越权读取）
        private_hash = ws.write_object(b"private-secret-document-bytes")
        assert client.get(f"/api/v1/discovery/covers/{private_hash}").status_code == 404

        # 合法登记的封面图 -> 200 + 不可变缓存头 + 发现页透传
        good_png = _make_png(480, 300)
        cid, _ = _upsert_feed_candidate(ws, url="https://example.com/article-1", title="测试封面文章", excerpt="正文摘要")
        with patch.object(cover_extract, "_https_get", return_value=(good_png, "https://cdn.example.com/hero.png")):
            h, kind, _ = cover_extract.save_candidate_cover(
                ws, cid, html='<article><img src="https://cdn.example.com/hero.png"/></article>', page_url="https://example.com/article-1",
            )
        assert h and kind == "web_image"

        resp = client.get(f"/api/v1/discovery/covers/{h}")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("image/")
        assert "immutable" in resp.headers.get("cache-control", "")
        assert resp.headers.get("x-content-type-options") == "nosniff"
        # patch3 生产侧入库经 _compress_image_bytes 归一化重编码，不再承诺原字节透传；断言与存储对象一致
        assert resp.content == ws.read_object(h)

        cluster_id = briefing.promote_candidate_to_signal(cid)
        assert cluster_id
        with ws.connection() as db:
            row = db.execute("SELECT * FROM signal_clusters WHERE id=?", (cluster_id,)).fetchone()
            hydrated = briefing._hydrate_clusters(db, [row])
        assert hydrated[0]["cover_hash"] == h
        assert hydrated[0]["cover_kind"] == "web_image"


def test_web_cover_srcset_largest_and_arxiv_html_fallback(tmp_path: Path):
    ws = WorkspaceStore(tmp_path / "ws")
    good_png = _make_png(640, 400)

    # 1. srcset 优先选择最大宽度图，而非最小缩略图
    html_srcset = """
    <html><body><article>
      <img srcset="https://cdn.example.com/fig-200.png 200w, https://cdn.example.com/fig-1200.png 1200w, https://cdn.example.com/fig-600.png 600w" />
    </article></body></html>
    """
    seen: list[str] = []

    def fake_get_srcset(url, accept, **kwargs):
        seen.append(url)
        return good_png, url

    with patch.object(cover_extract, "_https_get", side_effect=fake_get_srcset):
        h, kind, _ = cover_extract.extract_web_cover(ws, html_srcset, "https://blog.example.com/post")
    assert h and kind == "web_image"
    assert seen[0] == "https://cdn.example.com/fig-1200.png"

    # 2. arXiv /abs/<id> 无正文图时自动探测 /html/<id> 提取论文原图并标记 pdf_figure
    arxiv_abs_html = "<html><body><div id='abs'><h1>RFold</h1></div></body></html>"
    arxiv_html_ver = '<html><body><figure><img src="extracted/fig1.png" /></figure></body></html>'

    def fake_get_arxiv(url, accept, **kwargs):
        if url == "https://arxiv.org/html/2501.12345v1":
            return arxiv_html_ver.encode("utf-8"), url
        if url.endswith("extracted/fig1.png"):
            return good_png, url
        return None

    with patch.object(cover_extract, "_https_get", side_effect=fake_get_arxiv):
        h2, kind2, _ = cover_extract.extract_web_cover(ws, arxiv_abs_html, "https://arxiv.org/abs/2501.12345v1")
    assert h2 and kind2 == "pdf_figure"


def test_fetch_web_cover_for_url_backfills_tavily_or_web_candidate(tmp_path: Path):
    from mica.channels.ingest import _upsert_feed_candidate
    from mica.main import create_app

    good_png = _make_png(640, 400)
    page_html = '<html><head><meta property="og:image" content="https://cdn.example.com/harness-hero.png" /></head><body><p>hi</p></body></html>'

    def fake_get(url, accept, *, deadline_seconds=None, check_dns=False, max_bytes=0, extra_headers=None):
        if url == "https://blog.example.com/agent-harness":
            return page_html.encode("utf-8"), url
        if url == "https://cdn.example.com/harness-hero.png":
            return good_png, url
        return None

    with patch.dict(os.environ, {"MICA_DATA_DIR": str(tmp_path / "ws")}), TestClient(
        create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers={"Origin": "http://127.0.0.1"}
    ) as client:
        ws = client.app.state.workspace
        cid, _ = _upsert_feed_candidate(ws, url="https://blog.example.com/agent-harness", title="Anthropic Harness", excerpt="short excerpt")
        with patch.object(cover_extract, "_https_get", side_effect=fake_get):
            h, kind, _ = cover_extract.fetch_web_cover_for_url(ws, cid, "https://blog.example.com/agent-harness")
        assert h and cover_extract.is_valid_cover_hash(h)
        assert kind == "web_image"
        with ws.connection() as db:
            row = db.execute("SELECT cover_hash, cover_kind FROM feed_candidates WHERE id=?", (cid,)).fetchone()
        assert row["cover_hash"] == h and row["cover_kind"] == "web_image"
