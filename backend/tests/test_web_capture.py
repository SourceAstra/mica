"""网页正文获取引擎回归：浏览器协议、地址守卫、取文阶梯、可见窗口会话；假浏览器不依赖内核也不出网。"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import socket
import threading
import time
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import quote

import fitz
import pytest
from websockets.sync.server import serve

from mica.knowledge import cover_extract, web_capture
from mica.knowledge.workspace import WorkspaceError

_REAL_FIND_KERNEL = web_capture._find_kernel  # conftest 会把内核探测替换成「未安装」，这里留真实探测给集成用例
_URL = "https://example.org/a"
_TITLE = "Evidence on Dynamic Batching"
_TEXT = "\n\n".join(f"Paragraph {index} " + "detail " * 12 for index in (1, 2, 3))
_PARAGRAPHS = "\n\n".join(f"Paragraph {index} " + "detail " * 11 + "detail" for index in (1, 2, 3))
_SNAPSHOT = "<!DOCTYPE html><html><head></head><body><h1>Evidence on Dynamic Batching</h1></body></html>"


class _FakeKernel:
    """用本地 WebSocket 扮 CDP 服务端：按脚本回应指令，并在导航后推送子请求事件。"""

    def __init__(
        self, *, titles=(_TITLE,), text=_TEXT, paused=(), crash=False,
        snapshot_html: str = _SNAPSHOT, resources: dict[str, tuple[bytes, str]] | None = None,
    ) -> None:
        self.titles, self.text, self.paused, self.crash = list(titles), text, list(paused), crash
        self.snapshot_html, self.resources = snapshot_html, dict(resources or {})
        self.click = False  # True：注入取回按钮后立刻模拟用户点击
        self.bar_mounted = False
        self.calls: list[tuple[str, dict]] = []

    def start(self) -> "_FakeKernel":
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        self.server = serve(self._serve, sock=sock)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"ws://127.0.0.1:{sock.getsockname()[1]}/devtools/browser/fake"
        return self

    def _serve(self, connection) -> None:
        for message in connection:
            data = json.loads(message)
            method, params = data["method"], data.get("params") or {}
            self.calls.append((method, params))
            if self.crash:
                return
            reply: dict = {"id": data["id"], "sessionId": data.get("sessionId"), "result": {}}
            if method == "Target.createTarget":
                reply["result"] = {"targetId": "t1"}
            elif method == "Target.attachToTarget":
                reply["result"] = {"sessionId": "s1"}
            elif method == "Target.getTargets":
                reply["result"] = {"targetInfos": [{"type": "page", "targetId": "t1"}]}
            elif method == "Page.getResourceTree":
                res = [{"url": u, "type": "Image", "mimeType": m} for u, (_, m) in self.resources.items()]
                reply["result"] = {"frameTree": {"frame": {"id": "f1"}, "resources": res, "childFrames": []}}
            elif method == "Page.getResourceContent":
                item = self.resources.get(str(params.get("url") or ""))
                if item is None:
                    reply = {"id": data["id"], "sessionId": data.get("sessionId"), "error": {"code": -32000, "message": "Not found"}}
                else:
                    reply["result"] = {"content": base64.b64encode(item[0]).decode("ascii"), "base64Encoded": True}
            elif method == "Runtime.evaluate":
                expression = params["expression"]
                if expression == web_capture._PROBE:
                    value = f"{_URL}|complete|5000|{self.titles[-1]}"
                elif expression == web_capture._LAZY:
                    value = "true"
                elif expression.startswith("(async function ()"):
                    value = self.snapshot_html  # 快照脚本注入了自适应预算，按前缀识别
                elif expression == "document.readyState":
                    value = "complete"
                elif expression.startswith("Boolean("):
                    reply["result"] = {"result": {"type": "boolean", "value": False}}
                    connection.send(json.dumps(reply))
                    continue
                else:
                    value = json.dumps({"titles": self.titles, "text": self.text})
                reply["result"] = {"result": {"type": "string", "value": value}}
            connection.send(json.dumps(reply))
            if method == "Page.navigate":
                for url in (_URL, *self.paused):
                    event = {"method": "Fetch.requestPaused", "sessionId": "s1", "params": {"requestId": url, "request": {"url": url}}}
                    connection.send(json.dumps(event))
                connection.send(json.dumps({"method": "Page.javascriptDialogOpening", "sessionId": "s1", "params": {}}))

    def sent(self, method: str) -> list[dict]:
        return [params for called, params in self.calls if called == method]


class _Proc:
    """浏览器进程替身：alive=False 表示用户已关掉窗口。"""

    def __init__(self, alive: bool = True) -> None:
        self.alive = alive

    def poll(self):
        return None if self.alive else 1

    def terminate(self) -> None: ...
    def wait(self, timeout: float) -> None: ...


def _safe_send(connection, event) -> None:
    try:
        connection.send(json.dumps(event))
    except Exception:
        pass  # 连接已关（窗口已取回）时静默作废


def _install(monkeypatch: pytest.MonkeyPatch, fake: _FakeKernel, *, click: bool = False) -> _FakeKernel:
    """把自动取文与人工窗口两个实例都接到假内核上。"""
    monkeypatch.setattr(web_capture, "_find_kernel", lambda: "fake-chrome")
    fake.click = click

    def launch(browser, *, head: bool, url: str = "") -> None:
        browser.stop()
        browser.proc = _Proc()
        browser.cdp = web_capture._Cdp(fake.url)
        browser.visible = not head

    for browser in (web_capture._HEADLESS, web_capture._WINDOW):
        monkeypatch.setattr(browser, "launch", partial(launch, browser))
    return fake.start()


def test_capture_prefers_browser_and_extracts_paragraphs(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _install(monkeypatch, _FakeKernel())
    try:
        page = web_capture.capture(_URL, title=_TITLE)
        assert (page.text, page.html) == (_PARAGRAPHS, _SNAPSHOT)  # 文本送 AI，快照是原件
        assert fake.calls[:5] == [
            ("Target.createTarget", {"url": "about:blank"}),
            ("Target.attachToTarget", {"targetId": "t1", "flatten": True}),
            ("Page.enable", {}),
            ("Fetch.enable", {"patterns": [{"urlPattern": "*"}]}),
            ("Page.navigate", {"url": _URL}),
        ]
        extract = web_capture._EXTRACT % web_capture._readability()
        sent = [params["expression"] for params in fake.sent("Runtime.evaluate")]
        assert sent[-3] == extract and sent[-2] == web_capture._LAZY and sent[-1].startswith("(async function ()")  # 正文→懒加载→快照各一次
        assert fake.sent("Page.handleJavaScriptDialog") == [{"accept": False}]  # 页面弹出的对话框被自动关闭
    finally:
        web_capture.shutdown()


def test_guard_blocks_private_hosts_and_lets_public_through(monkeypatch: pytest.MonkeyPatch) -> None:
    private, public = "http://127.0.0.1/secret", "https://cdn.example.org/app.js"
    fake = _install(monkeypatch, _FakeKernel(paused=(private, public)))
    monkeypatch.setattr(web_capture, "_verify_direct_dns", lambda host: None)
    try:
        web_capture.capture(_URL, title=_TITLE)
    finally:
        web_capture.shutdown()
    verdicts = {params["requestId"]: method for method, params in fake.calls if method.startswith("Fetch.") and "requestId" in params}
    assert verdicts == {_URL: "Fetch.continueRequest", private: "Fetch.failRequest", public: "Fetch.continueRequest"}
    assert fake.sent("Fetch.continueRequest")[-1] == {"requestId": public}


def test_challenge_page_is_reported_without_direct_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, _FakeKernel(titles=("Just a moment...",)))
    monkeypatch.setattr(web_capture, "_http_text", lambda *_a: pytest.fail("人机验证页不应再走直连"))
    try:
        with pytest.raises(WorkspaceError) as exc:
            web_capture.capture(_URL, title=_TITLE)
    finally:
        web_capture.shutdown()
    assert "人机验证" in str(exc.value) and "用浏览器打开" in web_capture.friendly(exc.value)


def test_missing_kernel_falls_back_to_direct_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web_capture, "_http_text", lambda url, title, deadline: web_capture.Page("Direct text.", "<html></html>"))
    assert web_capture.capture(_URL) == web_capture.Page("Direct text.", "<html></html>")
    assert web_capture._HEADLESS.proc is None and web_capture._WINDOW.proc is None  # conftest 默认无内核：全程不碰浏览器


def test_kernel_failure_falls_back_and_keeps_browser_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, _FakeKernel(crash=True))

    def refused(url: str, title: str, deadline: float) -> str:
        raise WorkspaceError("来源返回 HTTP 403", 422)

    monkeypatch.setattr(web_capture, "_http_text", refused)
    try:
        with pytest.raises(WorkspaceError) as exc:
            web_capture.capture(_URL, title=_TITLE)
    finally:
        web_capture.shutdown()
    assert "连接已断开" in str(exc.value) and "HTTP 403" in str(exc.value.__cause__)


def test_direct_fallback_keeps_served_page_without_scripts(monkeypatch: pytest.MonkeyPatch) -> None:
    body = "".join(f"<p>Paragraph {index} " + "detail " * 12 + "</p>\n" for index in (1, 2, 3))
    served = f"<html><head><title>{_TITLE}</title></head><body><h1>{_TITLE}</h1>{body}<script>alert(1)</script></body></html>"
    monkeypatch.setattr(web_capture, "_https_get", lambda url, accept, **options: (served.encode(), _URL))
    page = web_capture._http_text(_URL, _TITLE, time.monotonic() + 5)
    assert page.html.startswith(f'<html><head><base href="{_URL}"><title>') and "<script" not in page.html
    assert page.text == f"# {_TITLE}\n\n{_PARAGRAPHS}"  # 直连兜底与浏览器抽取一致，保留 Markdown 标题行


def test_title_mismatch_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, _FakeKernel(titles=("Unrelated Page",)))
    monkeypatch.setattr(web_capture, "_http_text", lambda *_a: pytest.fail("标题不符不应再走直连"))
    try:
        with pytest.raises(WorkspaceError, match="标题与候选文章不匹配"):
            web_capture.capture(_URL, title=_TITLE)
    finally:
        web_capture.shutdown()


def test_paragraphs_keep_code_verbatim_and_merge_source_wrapping() -> None:
    raw = "  Wrapped line\n    continues here.\n\n\ndef step(batch):\u0001    return [run(x) for x in batch]\u0001\n\n  item one\n\n"
    expected = "Wrapped line continues here.\n\ndef step(batch):\n    return [run(x) for x in batch]\n\nitem one"
    assert web_capture._paragraphs(raw) == expected


def test_visible_window_saves_from_mica_button_and_reports_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _install(monkeypatch, _FakeKernel(titles=("Whatever the user opened",), text="  " + _TEXT))
    try:
        web_capture.open_visible(_URL)
        assert not fake.sent("Runtime.evaluate") and ("Runtime.enable", {}) not in fake.calls  # 验证期零 CDP 注入
        assert web_capture._WINDOW.visible and not web_capture._HEADLESS.visible
        page = web_capture.capture_visible()
        assert (page.text, page.html) == (_PARAGRAPHS, _SNAPSHOT)  # 人工档以人为准，不查标题
        assert not web_capture._WINDOW.visible and web_capture._WINDOW.proc is None  # 取回后窗口即关
        web_capture._WINDOW.visible, web_capture._WINDOW.proc = True, _Proc(alive=False)
        with pytest.raises(WorkspaceError, match="窗口已关闭"):
            web_capture.capture_visible()
    finally:
        web_capture.shutdown()


def test_other_captures_never_touch_the_visible_window(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, _FakeKernel())
    try:
        web_capture.open_visible(_URL)
        assert web_capture.capture(_URL, title=_TITLE).text == _PARAGRAPHS  # 自动取文走另一个实例
        assert web_capture._WINDOW.visible and web_capture._WINDOW.proc.poll() is None  # 弹出的窗口原样保留
    finally:
        web_capture.shutdown()


def test_vendored_readability_is_unmodified() -> None:
    asset = Path(web_capture.__file__).with_name("web_assets")
    assert hashlib.sha256((asset / "Readability.js").read_bytes()).hexdigest() == "34dcab3d0832d0019f02990eed6b6124e029e8c32b9f0c6f2550544ff8dff174"
    assert "Apache License" in (asset / "Readability.LICENSE.md").read_text()
    assert web_capture._readability().count("function Readability(") == 1


@pytest.mark.skipif(not _REAL_FIND_KERNEL(), reason="本机没有 Chrome/Edge/Chromium")
def test_real_kernel_extracts_article(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    page = """<html><head><title>Evidence on Dynamic Batching - Journal</title></head><body><nav>Home Archives Contact</nav>
    <article><h1>Evidence on Dynamic Batching</h1><p>Dynamic batching improves goodput whenever requests arrive with mixed
    sequence lengths, because the scheduler can refill each step without waiting for the longest sequence to finish.</p>
    <pre><code>def step(batch):
    return [run(x) for x in batch]</code></pre>
    <p>Across three production traces the tail latency dropped by a third while throughput stayed flat.</p></article>
    <footer>Copyright 2026</footer><div style="position:fixed;bottom:0">打开 App</div><script>console.log(1)</script></body></html>"""
    monkeypatch.setattr(web_capture, "_find_kernel", _REAL_FIND_KERNEL)
    monkeypatch.setattr(web_capture, "PROFILE_DIR", tmp_path / "profile")
    try:
        web_capture._HEADLESS.launch(head=True)
        target, session = web_capture._attach(web_capture._HEADLESS.cdp, "data:text/html," + quote(page))
        assert "|complete|" in web_capture._settle(web_capture._HEADLESS.cdp, session, time.monotonic() + 15)
        page = web_capture._extract(web_capture._HEADLESS.cdp, session, _TITLE, time.monotonic() + 15)
    finally:
        web_capture.shutdown()
    assert "<script" not in page.html.lower() and f'<base href="data:text/html' in page.html
    assert "position:fixed" not in page.html and "Copyright" in page.html
    assert page.text == "\n\n".join([
        "Dynamic batching improves goodput whenever requests arrive with mixed sequence lengths, because the scheduler can refill each step without waiting for the longest sequence to finish.",
        "def step(batch):\n    return [run(x) for x in batch]",
        "Across three production traces the tail latency dropped by a third while throughput stayed flat.",
    ])


def test_win32_port_file_permission_error_is_tolerated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Windows 写入 DevToolsActivePort 瞬间触发共享锁 PermissionError 时应重试而非直接失败。"""
    port_file = tmp_path / "DevToolsActivePort"
    port_file.write_text("9222\n/devtools/browser/abc\n", encoding="ascii")
    calls = {"n": 0}
    real_read_text = Path.read_text

    def flaky_read(self: Path, *args: Any, **kwargs: Any) -> str:
        if self == port_file:
            calls["n"] += 1
            if calls["n"] == 1:
                raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", flaky_read)
    assert web_capture._read_port_file(port_file) == ""
    assert "9222" in web_capture._read_port_file(port_file)


def test_win32_headless_new_falls_back_to_legacy_headless_and_next_kernel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """主内核不支持 --headless=new 时自动回退 --headless；主内核全部失败时切到下一个已安装内核并隔离 profile。"""
    edge = tmp_path / "msedge.exe"
    chrome = tmp_path / "chrome.exe"
    edge.write_text("", encoding="utf-8")
    chrome.write_text("", encoding="utf-8")

    monkeypatch.setattr(web_capture, "_find_kernels", lambda: [str(edge), str(chrome)])
    monkeypatch.setattr(web_capture, "PROFILE_DIR", tmp_path / "profiles")

    attempts: list[tuple[str, str, str]] = []

    def fake_launch_once(
        self: web_capture._Browser, kernel: str, profile: Path, *, head: bool, url: str, headless_flag: str = "--headless=new"
    ) -> tuple[int | None, str]:
        attempts.append((Path(kernel).name, profile.name, headless_flag))
        if Path(kernel).name == "msedge.exe":
            return 1, "unknown flag --headless=new" if headless_flag == "--headless=new" else "policy blocked"
        self.cdp = object()  # type: ignore[assignment]
        return None, ""

    monkeypatch.setattr(web_capture._Browser, "_launch_once", fake_launch_once)
    browser = web_capture._Browser("headless")
    browser.launch(head=True)
    assert attempts == [
        ("msedge.exe", "headless", "--headless=new"),
        ("msedge.exe", "headless", "--headless"),
        ("chrome.exe", "headless-chrome", "--headless=new"),
    ]
    assert browser.cdp is not None


def test_win32_orphan_cleanup_is_scoped_and_graceful(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Windows 残留进程清理仅匹配本 profile 与 --remote-debugging-port=0，且 PowerShell 失败时不阻塞启动。"""
    monkeypatch.setattr(web_capture.sys, "platform", "win32")
    monkeypatch.setattr(web_capture.shutil, "which", lambda name: "C:\\Windows\\powershell.exe" if name == "powershell" else None)
    seen_cmd: list[list[str]] = []

    def fake_run(cmd: list[str], **_kw: Any) -> Any:
        seen_cmd.append(cmd)
        raise OSError("powershell blocked by policy")

    monkeypatch.setattr(web_capture.subprocess, "run", fake_run)
    prof = tmp_path / "headless"
    web_capture._stop_orphaned_browser(prof)  # 不应抛异常
    assert len(seen_cmd) == 1
    assert "--remote-debugging-port=0" in seen_cmd[0][-1]
    assert str(prof) in seen_cmd[0][-1]


def test_all_kernels_failed_prompts_browser_upgrade(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """所有浏览器内核均启动失败时，向用户展示升级 Edge/Chrome 的友好提示，不暴露生硬报错。"""
    edge = tmp_path / "msedge.exe"
    edge.write_text("", encoding="utf-8")
    monkeypatch.setattr(web_capture, "_find_kernels", lambda: [str(edge)])
    monkeypatch.setattr(web_capture, "PROFILE_DIR", tmp_path / "profiles")
    monkeypatch.setattr(web_capture._Browser, "_launch_once", lambda *a, **kw: (1, "unsupported version"))
    browser = web_capture._Browser("headless")
    with pytest.raises(WorkspaceError) as exc:
        browser.launch(head=True)
    msg = web_capture.friendly(exc.value)
    assert "升级到最新版本" in msg and "Edge" in msg and "Chrome" in msg
    assert "unsupported version" not in msg


def test_snapshot_inlines_and_compresses_cdp_images_and_cleans_picture_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    """CDP 抓图应压缩透明大图、清理 picture/source 与 srcset，并将伪图/超预算图回退为干净外链。"""
    # 构造 >60KB 的左侧透明、右侧连续渐变 PNG，确保触发白底合成与 JPEG 缩放压缩
    w, h = 1600, 200
    buf = bytearray(w * h * 4)
    for y in range(h):
        row = y * w * 4
        gy = int(127.5 + 127.5 * math.sin(y / 17.0))
        for x in range(200, w):
            off = row + x * 4
            buf[off] = (x * 3 + y * 5) & 255
            buf[off + 1] = (gy + (x // 7)) & 255
            buf[off + 2] = int(127.5 + 127.5 * math.cos((x + y) / 23.0))
            buf[off + 3] = 255
    big_png = fitz.Pixmap(fitz.csRGB, w, h, bytes(buf), 1).tobytes("png")
    assert len(big_png) > 60_000

    # 超单图预算且不可再缩的小高宽比 GIF（不重编码直接触发 _IMG_SINGLE_CAP 回退）
    over_gif = b"GIF89a\x01\x00\x01\x00" + b"\x00" * (web_capture._IMG_SINGLE_CAP + 32)
    fake_html_img = b"<html><body>Just a moment...</body></html>"
    u_good = "https://cdn.example.org/fig1.png?token=1&v=2"
    u_fake = "https://cdn.example.org/blocked.png"
    u_over = "https://cdn.example.org/huge.gif"
    snap = (
        "<!DOCTYPE html><html><head></head><body>"
        f'<picture><source srcset="{u_good}" data-mica-for="{u_good.replace("&", "&amp;")}">'
        f'<img src="https://cdn.example.org/placeholder.png" srcset="{u_good} 2x" loading="lazy" '
        f'data-mica-src="{u_good.replace("&", "&amp;")}" alt="fig1"></picture>'
        f'<img src="{u_fake}" data-mica-src="{u_fake}" alt="fake">'
        f'<img src="{u_over}" data-mica-src="{u_over}" alt="over">'
        "</body></html>"
    )
    fake = _install(monkeypatch, _FakeKernel(
        snapshot_html=snap,
        resources={u_good: (big_png, "image/png"), u_fake: (fake_html_img, "image/png"), u_over: (over_gif, "image/gif")},
    ))
    try:
        web_capture.open_visible(_URL)
        page = web_capture.capture_visible()
    finally:
        web_capture.shutdown()

    assert fake.sent("Runtime.evaluate")[-2]["expression"] == web_capture._LAZY
    assert "data-mica-" not in page.html and "<source" not in page.html and "srcset=" not in page.html and "loading=" not in page.html
    assert 'src="data:image/jpeg;base64,' in page.html
    b64_part = page.html.split('src="data:image/jpeg;base64,', 1)[1].split('"', 1)[0]
    compressed = base64.b64decode(b64_part)
    assert len(compressed) < len(big_png)
    out_pix = fitz.Pixmap(compressed)
    assert out_pix.width == 1280 and out_pix.pixel(40, 40) == (255, 255, 255)  # 透明背景已合成为纯白
    assert f'src="{u_fake}"' in page.html and f'src="{u_over}"' in page.html


def test_cover_extract_reads_inlined_data_image_without_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """长 data:image/png 内联图不应挤占封面解析窗口，且可直接解码为封面图而无需外网。"""
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 400, 240), 0)
    for x in range(0, 400, 20):
        pix.set_rect(fitz.IRect(x, 0, x + 10, 240), ((x * 5) % 255, 80, 180))
    raw_png = pix.tobytes("png")
    data_uri = "data:image/png;base64," + base64.b64encode(raw_png).decode("ascii")
    filler = "A" * 400_000  # 故意超过 350_000 窗口，验证 _web_images 先折叠 data URI 再截断
    html = (
        f'<html><body><article><p>正文引言。</p>'
        f'<figure><img src="{data_uri}" alt="Figure 1"><figcaption>Figure 1 arch</figcaption></figure>'
        f'<p data-pad="{filler}">结尾。</p></article></body></html>'
    )
    monkeypatch.setattr(cover_extract, "_https_get", lambda *a, **kw: pytest.fail("内联图封面不应触发外网请求"))
    encoded, kind, source = cover_extract._web_cover_bytes(html, _URL)
    assert encoded and kind == "web_image" and source == ""
