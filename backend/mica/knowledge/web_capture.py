"""网页正文获取的唯一入口：Mica 自持的浏览器实例（无头自动取、可见窗口人工取）与直连兜底。"""

from __future__ import annotations

import base64
import html as html_mod
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import nullcontext, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qsl, unquote, urlsplit

from mica.config import runtime_config
from . import runlog
from .cancellation import check_cancelled
from .cover_extract import compress_image, detect_cover_mime
from .source_excerpt import _matching_title, candidate_article_text
from .sources import _https_get, _is_fake_ip_tun, _public_address, _verify_direct_dns, public_url
from .workspace import WorkspaceError

PROFILE_DIR: Path | None = None  # main.py 指到工作区数据目录；未配置时落系统临时目录
_LOCK = threading.RLock()  # 浏览器实例与可见窗口会话全程独占
_NO_KERNEL = "未检测到可用的浏览器内核（需要 Chrome、Edge 或 Chromium）"
_KERNEL_LAUNCH_HINT = "未能启动本地浏览器内核，请将 Edge 或 Chrome 升级到最新版本后重试（也可直接粘贴网页正文继续伴读）。"
_DENIED = "站点拒绝当前浏览器访问"
_DENIED_HINT = f"{_DENIED}。可点「用浏览器打开」完成验证后取回正文，也可基于已有摘要伴读。"
_VERDICTS = (_DENIED, "人机验证", "标题与候选文章不匹配", "没有足够的对应文章正文")
_LINUX_KERNELS = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "microsoft-edge-stable")
_WIN_KERNELS = (
    ("PROGRAMFILES", "Microsoft/Edge/Application/msedge.exe"),
    ("PROGRAMFILES(X86)", "Microsoft/Edge/Application/msedge.exe"),
    ("LOCALAPPDATA", "Google/Chrome/Application/chrome.exe"),
    ("PROGRAMFILES", "Google/Chrome/Application/chrome.exe"),
    ("PROGRAMFILES(X86)", "Google/Chrome/Application/chrome.exe"),
)
_DENIED_DOM = r"""(((document.getElementById("cf-error-details") || /cloudflare/i.test(document.title))
  && /\byou\s+have\s+been\s+blocked\b/i.test(document.querySelector("h1")?.textContent || ""))
  || location.href.includes("wappoc_appmsgcaptcha")
  || (location.hostname === "mp.weixin.qq.com" && /环境异常|去验证/.test(document.body?.innerText || "")))"""
_PROBE = ("location.href + '|' + document.readyState + '|' + document.getElementsByTagName('*').length + '|' + "
          f"({_DENIED_DOM} ? {json.dumps(_DENIED)} : document.title)")
_CHALLENGE = re.compile(r"just a moment|attention required|安全验证|人机验证|访问验证|环境异常|去验证|wappoc_appmsgcaptcha", re.I)
_READABILITY: str | None = None
_EXTRACT = r"""(function (module) {
if (__DENIED_DOM__) return JSON.stringify({accessDenied: true});
%s
const clean = (root) => {
  root.querySelectorAll("script,style,noscript,template,nav,footer,header,aside,form,svg,#mica-capture-bar").forEach((node) => node.remove());
  root.querySelectorAll(".katex").forEach((node) => node.replaceWith(node.querySelector("annotation")?.textContent || node.textContent));
  root.querySelectorAll("table").forEach((tbl) => {
    const rows = [...tbl.querySelectorAll("tr")].map((tr) =>
      [...tr.querySelectorAll("th,td")].map((c) => (c.textContent || "").replace(/\s+/g, " ").trim().replace(/\|/g, "\\|"))
    ).filter((r) => r.some(Boolean));
    if (!rows.length) return;
    const cols = Math.max(...rows.map((r) => r.length));
    const md = [];
    rows.forEach((r, idx) => {
      const pad = r.concat(Array(Math.max(0, cols - r.length)).fill(""));
      md.push("| " + pad.join(" | ") + " |");
      if (idx === 0) md.push("| " + Array(cols).fill("---").join(" | ") + " |");
    });
    tbl.replaceWith("\n\n" + md.join("\u0001") + "\n\n");
  });
  root.querySelectorAll("br").forEach((node) => node.replaceWith("\n"));
  root.querySelectorAll("pre").forEach((node) => { node.textContent = node.textContent.replace(/\n/g, "\u0001"); });
  root.querySelectorAll("h1,h2,h3,h4,h5,h6").forEach((node) => {
    const lvl = parseInt(node.tagName.slice(1), 10) || 2;
    const txt = (node.textContent || "").replace(/\s+/g, " ").trim();
    if (txt) node.textContent = "#".repeat(lvl) + " " + txt;
  });
  root.querySelectorAll("h1,h2,h3,h4,h5,h6,p,li,pre,blockquote,figcaption,div,hr,section,article")
    .forEach((node) => { node.prepend("\n\n"); node.append("\n\n"); });
  return root.textContent;
};
const titles = [...document.querySelectorAll("h1")].map((node) => node.textContent.trim())
  .concat(document.querySelector('meta[property="og:title"]')?.content || "", document.title).filter(Boolean);
let text = "";
try {
  const parsed = new Readability(document.cloneNode(true)).parse();
  if (parsed && parsed.length >= 250) text = clean(new DOMParser().parseFromString(parsed.content, "text/html").body);
} catch (error) {}
return JSON.stringify({ titles, text: text || clean(document.body.cloneNode(true)) });
})()""".replace("__DENIED_DOM__", _DENIED_DOM)
_SNAPSHOT = r"""(async function () {
  if (__DENIED_DOM__) return "";
  const budget = __BUDGET_MS__;  // 自适应剩余取文预算（毫秒），由 Python 按剩余时间注入
  const page = document.documentElement.cloneNode(true);
  const readSheet = (sheet) => {
    try {
      return [...(sheet?.cssRules || [])].map((r) => (r.styleSheet ? (readSheet(r.styleSheet) || r.cssText) : r.cssText)).join("\n");
    } catch (error) { return ""; }
  };
  const liveLinks = [...document.querySelectorAll('link[rel="stylesheet"][href]')];
  const timeout = Math.min(4000, Math.max(1500, budget * 0.5));
  await Promise.allSettled([...page.querySelectorAll('link[rel="stylesheet"][href]')].map(async (link, idx) => {
    let css = readSheet(liveLinks[idx]?.sheet);  // 优先复用浏览器已解析的样式表（零网络请求）
    if (!css) {
      const url = new URL(link.getAttribute("href"), location.href);
      css = await Promise.race([
        fetch(url.href, { mode: "cors" }).then((response) => response.ok ? response.text() : Promise.reject()),
        new Promise((_, reject) => setTimeout(() => reject(new Error("css timeout")), timeout)),
      ]);
    }
    if (!css) return;
    const style = document.createElement("style");
    style.textContent = css;
    link.replaceWith(style);
  }));
  const liveImgs = [...document.querySelectorAll("img")], copyImgs = [...page.querySelectorAll("img")];
  liveImgs.forEach((img, idx) => {
    const u = img.currentSrc || img.src || "";
    if (!/^https?:\/\//i.test(u) || !img.complete || Math.max(img.naturalWidth, img.clientWidth) < 16 || Math.max(img.naturalHeight, img.clientHeight) < 16) return;
    copyImgs[idx].setAttribute("data-mica-src", u);
    const pic = copyImgs[idx].parentElement?.tagName === "PICTURE" ? copyImgs[idx].parentElement : null;
    pic?.querySelectorAll("source").forEach((s) => s.setAttribute("data-mica-for", u));
  });
  const live = [...document.querySelectorAll("body *")], copy = page.querySelectorAll("body *");
  live.forEach((node, index) => {
    const position = getComputedStyle(node).position;
    if ((position === "fixed" || position === "sticky") && node.textContent.length < 800) copy[index].remove();
  });
  page.querySelectorAll("script,link[rel=preload],link[rel=modulepreload],meta[http-equiv],base,#mica-capture-bar").forEach((node) => node.remove());
  const base = document.createElement("base");
  base.href = location.href;
  const csp = document.createElement("meta");
  csp.httpEquiv = "Content-Security-Policy";
  csp.content = "script-src 'none'";
  page.querySelector("head")?.prepend(base, csp);
  return "<!DOCTYPE html>" + page.outerHTML;
})()""".replace("__DENIED_DOM__", _DENIED_DOM)
_LAZY = """(async () => {
  document.querySelectorAll("img").forEach((img) => {
    const lazy = img.getAttribute("data-src") || img.getAttribute("data-lazy-src") || img.getAttribute("data-original");
    if (lazy && (!img.currentSrc || img.currentSrc.startsWith("data:") || img.naturalWidth === 0)) img.src = lazy;
    if (img.loading === "lazy") img.loading = "eager";
  });
  for (let step = 0; step < 10; step++) {
    const before = window.scrollY;
    window.scrollBy(0, window.innerHeight * 2);
    await new Promise((resolve) => setTimeout(resolve, 120));
    if (window.scrollY === before) break;
  }
  window.scrollTo(0, 0);
  const pending = [...document.querySelectorAll("img")].filter((img) => !img.complete && /^https?:/i.test(img.currentSrc || img.src || ""));
  if (pending.length) {
    await Promise.race([
      Promise.allSettled(pending.map((img) => new Promise((res) => {
        img.addEventListener("load", res, { once: true });
        img.addEventListener("error", res, { once: true });
      }))),
      new Promise((res) => setTimeout(res, 1500)),
    ]);
  }
  return true;
})()"""
_SCRIPT = re.compile(r"<script\b[^>]*>[\s\S]*?</script\s*>|<script\b[^>]*/>", re.I)
_HEAD = re.compile(r"<head\b[^>]*>", re.I)
_IMG_SINGLE_CAP = 600 * 1024
_IMG_TOTAL_CAP = 6 * 1024 * 1024
_IMG_RAW_CAP = 12 * 1024 * 1024
_SVG_CAP = 300 * 1024
_DATA_MICA_SRC_RE = re.compile(r'\bdata-mica-src="([^"]+)"')
_IMG_MARKED_RE = re.compile(r'<img\b[^>]*\bdata-mica-src="([^"]+)"[^>]*>', re.I)
_SOURCE_MARKED_RE = re.compile(r'<source\b[^>]*\bdata-mica-for="([^"]+)"[^>]*>', re.I)
_IMG_DROP_ATTR_RE = re.compile(r"""\s+(?:src|srcset|loading|data-mica-src)\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.I)
_MICA_ATTR_ONLY_RE = re.compile(r'\s+data-mica-(?:src|for)="[^"]*"', re.I)


@dataclass(frozen=True)
class Page:
    text: str  # 送给 AI 伴读与检索的全文
    html: str = ""  # 原件：渲染后的网页快照；没有快照时为空
    url: str = ""  # 捕获页最终 URL；用于交接边界核对，防止错存他文
    opened_url: str = ""  # 本次抓取实际发起的起始 URL
    resolved_url: str = ""  # 本次抓取经服务端/首次加载跳转实际落地的 URL


_VISIBLE_OPENED_URL = ""
_BASE_HREF_RE = re.compile(r'<base\b[^>]*\bhref=["\'](https?://[^"\']+)["\']', re.I)
_ARXIV_ID_RE = re.compile(r"^/(?:abs|pdf|html)/([^/?#]+?)(?:\.pdf)?$", re.I)
_LOCALE_SEG_RE = re.compile(r"^[a-z]{2}(?:-[a-z]{2})?$", re.I)


def visible_opened_url() -> str:
    with _LOCK:
        return _VISIBLE_OPENED_URL


def captured_page_url(page: Page) -> str:
    if page.url and page.url.strip().startswith(("http://", "https://")):
        return page.url.strip()
    if page.html:
        m = _BASE_HREF_RE.search(page.html[:4096])
        if m:
            return m.group(1).strip()
    return ""


def _norm_host(host: str) -> str:
    h = (host or "").strip().lower().rstrip(".")
    for prefix in ("www.", "m.", "mobile."):
        if h.startswith(prefix) and len(h) > len(prefix):
            h = h[len(prefix):]
    return h


def _norm_path(path: str) -> str:
    p = unquote(path or "").strip()
    if p.lower().endswith("/index.html"):
        p = p[:-11]
    p = p.rstrip("/")
    return p.lower()


def same_article_url(expected: str, actual: str) -> bool:
    """核对捕获页最终 URL 是否属于目标文章（允许合法跳转，拒绝跨文章错存）。"""
    e, a = urlsplit((expected or "").strip()), urlsplit((actual or "").strip())
    if not e.hostname or not a.hostname:
        return False
    eh, ah = _norm_host(e.hostname), _norm_host(a.hostname)
    ep, ap = _norm_path(e.path), _norm_path(a.path)
    # arXiv /abs <-> /html <-> /pdf（含 ar5iv）同论文 ID 允许互通
    if eh in ("arxiv.org", "ar5iv.labs.arxiv.org") and ah in ("arxiv.org", "ar5iv.labs.arxiv.org"):
        em, am = _ARXIV_ID_RE.match(ep), _ARXIV_ID_RE.match(ap)
        if em and am:
            return em.group(1).split("v")[0] == am.group(1).split("v")[0]
    if eh != ah:
        return False
    # 若同路径依赖查询参数区分文章身份（如 ?id= / ?v= / ?mid=），参数值不同则拒绝
    e_q = {k.lower(): v for k, v in parse_qsl(e.query, keep_blank_values=False)}
    a_q = {k.lower(): v for k, v in parse_qsl(a.query, keep_blank_values=False)}
    for id_key in ("id", "v", "p", "mid", "sn", "article_id", "doc_id", "page_id"):
        if id_key in e_q and id_key in a_q and e_q[id_key] != a_q[id_key]:
            return False
    if ep == ap:
        return True
    # 允许仅多/少一级语言前缀（如 /en/... 或 /zh-cn/...），其余路径段必须完全一致
    e_segs = [s for s in ep.split("/") if s]
    a_segs = [s for s in ap.split("/") if s]
    if e_segs and _LOCALE_SEG_RE.fullmatch(e_segs[0]) and e_segs[1:] == a_segs:
        return True
    if a_segs and _LOCALE_SEG_RE.fullmatch(a_segs[0]) and a_segs[1:] == e_segs:
        return True
    return False


def _find_kernel() -> str:
    """定位系统浏览器内核；找不到返回空串，调用方退回直连。"""
    if (custom := os.environ.get("MICA_BROWSER_PATH")) and Path(custom).is_file():
        return custom
    if sys.platform == "win32":
        for var, tail in _WIN_KERNELS:
            if (root := os.environ.get(var)) and (cand := Path(root) / tail).is_file():
                return str(cand)
        return next((found for name in ("msedge", "chrome", "chromium") if (found := shutil.which(name))), "")
    return next((found for name in _LINUX_KERNELS if (found := shutil.which(name))), "")


def _find_kernels() -> list[str]:
    """按优先级列出所有可用浏览器内核；主内核启动失败时自动回退到下一个已安装内核。"""
    primary = _find_kernel()
    if not primary:
        return []
    candidates: list[str] = [primary]
    if Path(primary).is_file():
        if sys.platform == "win32":
            for var, tail in _WIN_KERNELS:
                if (root := os.environ.get(var)) and (cand := Path(root) / tail).is_file():
                    candidates.append(str(cand))
            for name in ("msedge", "chrome", "chromium"):
                if found := shutil.which(name):
                    candidates.append(found)
        else:
            for name in _LINUX_KERNELS:
                if found := shutil.which(name):
                    candidates.append(found)
    seen: set[str] = set()
    unique: list[str] = []
    for item in candidates:
        key = os.path.normcase(str(Path(item).resolve())) if Path(item).is_file() else item
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def _stop_orphaned_browser(profile: Path) -> None:
    if sys.platform == "win32":
        ps = shutil.which("powershell") or shutil.which("pwsh")
        if not ps:
            return
        prof_lit = str(profile).replace("'", "''")
        script = (
            f"$p='--user-data-dir={prof_lit}'; "
            "Get-CimInstance Win32_Process | Where-Object { "
            "$_.CommandLine -and $_.CommandLine.Contains($p) -and $_.CommandLine.Contains('--remote-debugging-port=0') "
            "} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        )
        with suppress(Exception):
            subprocess.run(
                [ps, "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True, text=True, timeout=3,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            )
        return
    pkill, pgrep = shutil.which("pkill"), shutil.which("pgrep")
    if not pkill or not pgrep:
        return
    literal = re.sub(r"([\\.^$*+?{}\[\]()|])", r"\\\1", str(profile))
    pattern = f" --user-data-dir={literal} --remote-debugging-port=0 --no-first-run([[:space:]]|$)"
    options = ["-u", str(os.geteuid()), "-P", "1", "-f", "--", pattern]
    try:
        sent = subprocess.run([pkill, *options], capture_output=True, text=True, timeout=2)
        if sent.returncode not in (0, 1):
            raise WorkspaceError(f"清理残留浏览器进程失败（pkill {sent.returncode}）：{sent.stderr.strip()[:160]}", 502)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            active = subprocess.run([pgrep, *options], capture_output=True, text=True, timeout=1)
            if active.returncode == 1:
                return
            if active.returncode != 0:
                raise WorkspaceError(f"检查残留浏览器进程失败（pgrep {active.returncode}）：{active.stderr.strip()[:160]}", 502)
            time.sleep(0.1)
    except subprocess.TimeoutExpired as exc:
        raise WorkspaceError("清理残留浏览器进程超时", 502) from exc
    raise WorkspaceError("残留浏览器进程未退出", 502)


def _readability() -> str:
    global _READABILITY
    if _READABILITY is None:
        # @mozilla/readability 0.6.0 原样拷贝（Apache-2.0，许可见同目录 Readability.LICENSE.md）
        _READABILITY = (Path(__file__).with_name("web_assets") / "Readability.js").read_text(encoding="utf-8")
    return _READABILITY


class _Cdp:
    """CDP 会话：专职线程独占读取，指令按 id 领取回复、事件进队列；事件回调只允许 send。

    不能让多个线程轮流 recv：短超时轮询会抱着锁微秒级抢回，饿死等锁的取文线程。
    """

    def __init__(self, endpoint: str) -> None:
        from websockets.sync.client import connect  # 延迟导入：缺依赖时应用照常启动，只是浏览器档退回直连

        self._ws = connect(endpoint, max_size=64 * 1024 * 1024, open_timeout=10, proxy=None)
        self.closed = False  # 连接断开后实例作废，下次取文重新拉起浏览器
        self._seq = 0
        self._id_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._pending: dict[int, queue.SimpleQueue[dict[str, Any]]] = {}
        self._events: queue.SimpleQueue[dict[str, Any] | None] = queue.SimpleQueue()
        self._handlers: dict[str, dict[str, list[Callable[[dict[str, Any]], None]]]] = {}
        threading.Thread(target=self._read, daemon=True, name="mica-cdp-reader").start()

    def _message(self, method: str, params: dict[str, Any] | None, session: str) -> dict[str, Any]:
        with self._id_lock:
            self._seq += 1
            message: dict[str, Any] = {"id": self._seq, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        return message

    def _transmit(self, message: dict[str, Any]) -> None:
        try:
            with self._send_lock:
                self._ws.send(json.dumps(message))
        except Exception:
            self.closed = True
            raise WorkspaceError("内嵌浏览器连接已断开", 502) from None

    def send(self, method: str, params: dict[str, Any] | None = None, *, session: str = "") -> None:
        self._transmit(self._message(method, params, session))

    def call(self, method: str, params: dict[str, Any] | None = None, *, session: str = "", timeout: float = 30.0) -> dict[str, Any]:
        message = self._message(method, params, session)
        reply_q: queue.SimpleQueue[dict[str, Any]] = queue.SimpleQueue()
        with self._id_lock:
            self._pending[message["id"]] = reply_q  # 先登记再发送，回复到达时必然能领取
        self._transmit(message)
        deadline = time.monotonic() + timeout
        while True:
            check_cancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._pending.pop(message["id"], None)
                raise WorkspaceError("内嵌浏览器响应超时", 502)
            try:
                reply = reply_q.get(timeout=min(0.5, remaining))
            except queue.Empty:
                continue
            if "error" in reply:
                raise WorkspaceError(f"内嵌浏览器指令失败（{method}）", 502)
            if reply.get("closed"):
                raise WorkspaceError("内嵌浏览器连接已断开", 502)
            return reply.get("result") or {}

    def on(self, session: str, event: str, handler: Callable[[dict[str, Any]], None]) -> None:
        self._handlers.setdefault(session, {}).setdefault(event, []).append(handler)

    def forget(self, session: str) -> None:
        self._handlers.pop(session, None)

    def next_event(self, timeout: float) -> dict[str, Any] | None:
        """事件监听线程用：等到任意事件就返回，超时或连接已断开返回 None。"""
        try:
            return self._events.get(timeout=timeout)
        except queue.Empty:
            return None

    def _read(self) -> None:
        try:
            while True:
                message = json.loads(self._ws.recv())
                if "id" in message:
                    q = self._pending.pop(message["id"], None)
                    if q is not None:
                        q.put(message)
                    continue
                session = str(message.get("sessionId") or "")
                for handler in self._handlers.get(session, {}).get(str(message.get("method")), ()):
                    with suppress(Exception):
                        handler(message)
                self._events.put(message)
        except Exception:
            pass
        self.closed = True
        for q in self._pending.values():
            q.put({"closed": True})
        self._pending.clear()
        self._events.put(None)


def _read_port_file(port_file: Path) -> str:
    try:
        return port_file.read_text(encoding="ascii", errors="replace") if port_file.exists() else ""
    except OSError:
        return ""  # Windows 上浏览器写入 DevToolsActivePort 瞬间可能触发共享锁 [WinError 32]，下轮重试


class _Browser:
    def __init__(self, name: str) -> None:
        self.name = name  # 自动取文与人工窗口各用独立实例和 profile，互不抢占、互不关闭
        self.proc: subprocess.Popen | None = None
        self.cdp: _Cdp | None = None
        self.visible = False  # True：可见窗口已打开，等用户取回
        self._idle: threading.Timer | None = None
        self._profile: Path | None = None

    def launch(self, *, head: bool, url: str = "") -> None:
        try:
            self._launch(head=head, url=url)
        except OSError as exc:
            with suppress(OSError):
                self.stop()
            runlog.log("WEB_CAPTURE", self.name, "launch_failed", error=str(exc)[:160])
            raise WorkspaceError(_KERNEL_LAUNCH_HINT, 502) from exc

    def _launch_once(self, kernel: str, profile: Path, *, head: bool, url: str, headless_flag: str = "--headless=new") -> tuple[int | None, str]:
        """单次尝试启动指定内核；成功返回 (None, '')，失败返回 (退出码, 诊断摘要)。"""
        self.stop()
        profile = profile.resolve()
        profile.mkdir(parents=True, exist_ok=True)
        self._profile = profile
        _stop_orphaned_browser(profile)
        port_file = profile / "DevToolsActivePort"
        with suppress(OSError):
            port_file.unlink()
        previous_address = _read_port_file(port_file)
        args = [
            kernel, f"--user-data-dir={profile}", "--remote-debugging-port=0", "--remote-allow-origins=*",
            "--no-first-run", "--no-default-browser-check",
            "--disable-extensions", "--disable-sync", "--disable-component-update", "--disable-background-networking",
            "--disable-background-mode", "--disable-breakpad", "--password-store=basic",
            "--disable-features=Translate,TranslateUI", "--disable-blink-features=AutomationControlled",
        ]
        if head:
            args.append(headless_flag)
            if sys.platform == "win32":
                args.append("--disable-gpu")
        else:
            args.append(url)
        popen_kw: dict[str, Any] = {}
        if sys.platform == "win32" and head:
            popen_kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        stderr_file = tempfile.TemporaryFile()
        try:
            self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=stderr_file, **popen_kw)
            port, path, deadline = "", "", time.monotonic() + (20 if sys.platform == "win32" else 15)
            returncode: int | None = None
            while not (port and path):
                address = _read_port_file(port_file)
                cand_port, _, cand_path = address.partition("\n")
                if address != previous_address and cand_port.strip() and cand_path.strip():
                    port, path = cand_port.strip(), cand_path.strip()
                    break
                returncode = self.proc.poll()
                # Windows Edge may exit its launcher before the browser publishes the CDP port.
                if returncode is not None and (sys.platform != "win32" or returncode != 0):
                    detail = self._stderr_tail(stderr_file)
                    self.stop()
                    return returncode, detail or f"exit={returncode}"
                if time.monotonic() > deadline:
                    detail = self._stderr_tail(stderr_file)
                    self.stop()
                    return returncode, detail or "等待调试端口超时"
                time.sleep(0.1)
            last_err: Exception | None = None
            for host in ("127.0.0.1", "[::1]"):
                try:
                    self.cdp = _Cdp(f"ws://{host}:{port}{path}")
                    self.visible = not head
                    return None, ""
                except ModuleNotFoundError as exc:
                    self.stop()
                    raise WorkspaceError("缺少 websockets 依赖，内嵌浏览器不可用", 502) from exc
                except Exception as exc:
                    last_err = exc
            detail = self._stderr_tail(stderr_file)
            self.stop()
            return returncode, detail or str(last_err or "CDP 连接失败")[:160]
        finally:
            with suppress(OSError):
                stderr_file.close()

    @staticmethod
    def _stderr_tail(handle: Any) -> str:
        try:
            handle.seek(0)
            raw = handle.read(4096).decode("utf-8", errors="replace").strip()
            if not raw:
                return ""
            lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
            return lines[-1][:180] if lines else ""
        except Exception:
            return ""

    def _launch(self, *, head: bool, url: str) -> None:
        kernels = _find_kernels()
        if not kernels:
            raise WorkspaceError(_NO_KERNEL, 422)
        base_profile = (PROFILE_DIR or Path(tempfile.gettempdir()) / "mica-browser") / self.name
        errors: list[str] = []
        for idx, kernel in enumerate(kernels):
            stem = re.sub(r"[^a-z0-9_-]+", "", Path(kernel).stem.lower()) or f"k{idx}"
            profile = base_profile if idx == 0 else base_profile.with_name(f"{self.name}-{stem}")
            flags = ("--headless=new", "--headless") if head else ("",)
            for flag in flags:
                try:
                    rc, detail = self._launch_once(kernel, profile, head=head, url=url, headless_flag=flag)
                except OSError as exc:
                    rc, detail = -1, str(exc.strerror or exc)[:160]
                    self.stop()
                if rc is None and not detail:
                    return
                errors.append(f"{Path(kernel).name}({flag or 'window'}): {detail}")
                runlog.log("WEB_CAPTURE", self.name, "launch_retry", kernel=Path(kernel).name, flag=flag or "window", error=detail[:160])
                if head and flag == "--headless=new" and rc not in (None, 0):
                    continue  # 旧版 Chromium (<112) 不支持 --headless=new，自动回退 --headless
                break
        runlog.log("WEB_CAPTURE", self.name, "launch_failed", error=" | ".join(errors)[:240])
        raise WorkspaceError(_KERNEL_LAUNCH_HINT, 502)

    def stop(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        cdp, proc, profile = self.cdp, self.proc, self._profile
        self.cdp, self.proc, self.visible, self._profile = None, None, False, None
        cdp_alive = cdp is not None and not cdp.closed
        if cdp is not None:
            with suppress(WorkspaceError):
                cdp.send("Browser.close")
            try:
                cdp._ws.close()
            except Exception:
                pass
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                proc.kill()
        elif sys.platform == "win32" and profile is not None and (proc is not None or cdp is not None) and not cdp_alive:
            # Windows 上 Edge 启动器会先以 0 退出，若 CDP 未连上或已断开，需按 profile 清理残留子进程
            _stop_orphaned_browser(profile)

    def arm(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
        self._idle = threading.Timer(float(runtime_config.get("browser", "headless_idle_seconds")), self.stop)
        self._idle.daemon = True
        self._idle.start()


_HEADLESS = _Browser("headless")
_WINDOW = _Browser("window")


def _attach(cdp: _Cdp, url: str = "about:blank") -> tuple[str, str]:
    target = cdp.call("Target.createTarget", {"url": url})["targetId"]
    return target, cdp.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]


def _guard(cdp: _Cdp, session: str) -> None:
    """页面子请求逐个过公网地址守卫：浏览器不得被页面引去访问内网。"""
    checked: set[str] = set()
    checked_lock = threading.Lock()

    def paused(message: dict[str, Any]) -> None:
        # 校验挪到工作线程：读取线程若在这里做 DNS，整条 CDP 流水线会被页面几十个资源请求串行卡死
        threading.Thread(target=_vet_request, args=(cdp, session, message, checked, checked_lock), daemon=True).start()

    cdp.on(session, "Fetch.requestPaused", paused)
    cdp.call("Fetch.enable", {"patterns": [{"urlPattern": "*"}]}, session=session)


def _vet_request(cdp: _Cdp, session: str, message: dict[str, Any], checked: set[str], checked_lock: threading.Lock) -> None:
    params = message.get("params") or {}
    request_id = params.get("requestId")
    try:
        parts = urlsplit((params.get("request") or {}).get("url", ""))
        scheme = (parts.scheme or "").lower()
        if scheme not in ("http", "https", "data", "blob"):
            raise WorkspaceError("不支持的协议", 422)
        if scheme in ("http", "https"):
            host = (parts.hostname or "").lower()
            if not host:
                raise WorkspaceError("缺少主机名", 422)
            with checked_lock:
                unseen = host not in checked
            if unseen:
                try:
                    if not _public_address(host) and not _is_fake_ip_tun(host):
                        raise WorkspaceError("非公网地址", 422)
                except ValueError:
                    _verify_direct_dns(host)
                with checked_lock:
                    checked.add(host)
        method, verdict = "Fetch.continueRequest", {"requestId": request_id}
    except (WorkspaceError, ValueError):
        method, verdict = "Fetch.failRequest", {"requestId": request_id, "errorReason": "BlockedByClient"}
    try:
        cdp.send(method, verdict, session=session)
    except WorkspaceError:
        pass


def _probe(cdp: _Cdp, session: str, deadline: float) -> str:
    result = cdp.call("Runtime.evaluate", {"expression": _PROBE, "returnByValue": True}, session=session,
                      timeout=max(0.01, deadline - time.monotonic()))["result"]
    return str(result.get("value") or "")


def _settle(cdp: _Cdp, session: str, deadline: float, *, allow_challenge: bool = False) -> str:
    """等渲染稳定，返回最终探测串「地址|状态|DOM 规模|标题」；人机验证页不等，直接判失败。"""
    last, same, value = "", 0, ""
    while True:
        try:
            value = _probe(cdp, session, deadline)
        except WorkspaceError:
            value = ""  # 导航提交的瞬间执行上下文尚未就绪
        label = value.rpartition("|")[2]
        if label == _DENIED:
            raise WorkspaceError(_DENIED_HINT, 422)
        if not allow_challenge and _CHALLENGE.search(label):
            raise WorkspaceError("目标网站要求人机验证，自动取文被拦", 422)
        same = same + 1 if value == last and not value.startswith(("about:blank|", "|")) else 0
        if same >= 2 and "|complete|" in value or time.monotonic() >= deadline:
            return value
        last = value
        time.sleep(0.3)


def _paragraphs(raw: str) -> str:
    # 块级边界统一成空行分段供 all_passages 引用；\u0001 是 pre 内的换行，还原后保留缩进，其余空白一律合并。
    blocks = []
    for block in raw.split("\n\n"):
        if "\u0001" in block:
            block = "\n".join(line.rstrip() for line in block.replace("\u0001", "\n").strip().split("\n"))
        else:
            block = " ".join(block.split())
        if block:
            blocks.append(block)
    return "\n\n".join(blocks)


def _extract_text(cdp: _Cdp, session: str, title: str, deadline: float) -> str:
    result = cdp.call("Runtime.evaluate", {"expression": _EXTRACT % _readability(), "returnByValue": True},
                      session=session, timeout=max(1.0, deadline - time.monotonic()))["result"]
    if result.get("subtype") == "error":
        raise WorkspaceError("网页正文提取失败", 502)
    data = json.loads(str(result.get("value") or "{}"))
    if data.get("accessDenied"):
        raise WorkspaceError(_DENIED_HINT, 422)
    if title and not any(_matching_title(title, known) for known in data.get("titles") or [] if known):
        raise WorkspaceError("页面标题与候选文章不匹配，未保存通用页面文案", 422)
    text = _paragraphs(data.get("text") or "")
    if sum(len(line) for line in text.split("\n") if len(line) >= 40) < 120:
        raise WorkspaceError("页面没有足够的对应文章正文，未使用站点介绍代替摘要", 422)
    return text


def _inline_images(cdp: _Cdp, session: str, html: str, deadline: float) -> str:
    """从浏览器已加载资源表取图并压缩内联为 data URI，未命中或超限则保留原外链。"""
    urls = list(dict.fromkeys(html_mod.unescape(u) for u in _DATA_MICA_SRC_RE.findall(html)))
    if not urls:
        return html
    with suppress(WorkspaceError):
        cdp.call("Page.enable", session=session, timeout=min(3.0, max(0.5, deadline - time.monotonic())))
    try:
        tree = cdp.call("Page.getResourceTree", session=session, timeout=min(3.0, max(0.5, deadline - time.monotonic()))).get("frameTree") or {}
    except WorkspaceError:
        return _MICA_ATTR_ONLY_RE.sub("", html)
    main_frame_id = str((tree.get("frame") or {}).get("id") or "")
    res_map: dict[str, tuple[str, str]] = {}

    def _walk(node: dict[str, Any]) -> None:
        fid = str((node.get("frame") or {}).get("id") or "")
        for res in node.get("resources") or ():
            rurl = str(res.get("url") or "")
            if rurl and fid and (res.get("type") == "Image" or rurl not in res_map):
                res_map[rurl] = (fid, str(res.get("mimeType") or ""))
        for child in node.get("childFrames") or ():
            _walk(child)

    _walk(tree)
    inlined: dict[str, str] = {}
    used = 0
    for url in urls:
        if time.monotonic() >= deadline - 1.5 or used >= _IMG_TOTAL_CAP:
            break
        fid, mime = res_map.get(url) or (main_frame_id, "")
        if not fid:
            continue
        try:
            res = cdp.call("Page.getResourceContent", {"frameId": fid, "url": url}, session=session,
                           timeout=min(3.0, max(0.5, deadline - time.monotonic())))
            content = str(res.get("content") or "")
            raw = base64.b64decode(content) if res.get("base64Encoded") else content.encode("utf-8")
        except (WorkspaceError, ValueError):
            continue
        if not raw or len(raw) > _IMG_RAW_CAP:
            continue
        out_mime = detect_cover_mime(raw)
        if not out_mime:
            if mime == "image/svg+xml" or b"<svg" in raw[:512].lower():
                out_mime = "image/svg+xml"
            else:
                continue
        if out_mime == "image/svg+xml":
            if len(raw) > _SVG_CAP:
                continue
            out_bytes = raw
        else:
            out_bytes, out_mime = compress_image(raw, out_mime, max_width=1280, quality=80)
        if not out_bytes or not out_mime or len(out_bytes) > _IMG_SINGLE_CAP or used + len(out_bytes) > _IMG_TOTAL_CAP:
            continue
        inlined[url] = f"data:{out_mime};base64,{base64.b64encode(out_bytes).decode('ascii')}"
        used += len(out_bytes)

    def _sub_img(match: re.Match[str]) -> str:
        data_uri = inlined.get(html_mod.unescape(match.group(1)))
        if not data_uri:
            return _MICA_ATTR_ONLY_RE.sub("", match.group(0))
        cleaned = _IMG_DROP_ATTR_RE.sub("", match.group(0))
        return f'<img src="{data_uri}"{cleaned[4:]}'

    def _sub_source(match: re.Match[str]) -> str:
        return "" if html_mod.unescape(match.group(1)) in inlined else _MICA_ATTR_ONLY_RE.sub("", match.group(0))

    return _SOURCE_MARKED_RE.sub(_sub_source, _IMG_MARKED_RE.sub(_sub_img, html))


def _snapshot_html(cdp: _Cdp, session: str, deadline: float) -> str:
    with suppress(WorkspaceError):
        cdp.call("Runtime.evaluate", {"expression": _LAZY, "awaitPromise": True}, session=session,
                 timeout=min(15.0, max(2.0, deadline - time.monotonic() - 2.0)))
    remaining_ms = max(2000, int((deadline - time.monotonic()) * 1000) - 2000)  # 留 2s 序列化余量
    expression = _SNAPSHOT.replace("__BUDGET_MS__", str(remaining_ms))
    result = cdp.call("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True},
                      session=session, timeout=max(3.0, deadline - time.monotonic()))["result"]
    if result.get("subtype") == "error":
        return ""  # 网页快照是加分项，取不到不影响全文
    html = str(result.get("value") or "")
    return _inline_images(cdp, session, html, deadline) if html else ""


def _extract(
    cdp: _Cdp, session: str, title: str, deadline: float,
    *, final_url: str = "", opened_url: str = "", resolved_url: str = "",
) -> Page:
    text = _extract_text(cdp, session, title, deadline)
    return Page(text, _snapshot_html(cdp, session, deadline), final_url, opened_url, resolved_url)


def _http_text(url: str, title: str, deadline: float) -> Page:
    body, final_url = _https_get(url, "text/html, application/xhtml+xml", deadline_seconds=max(1.0, deadline - time.monotonic()), check_dns=True)
    if body.startswith(b"%PDF-") or b"\x00" in body[:2048]:
        return Page("")
    html = body.decode("utf-8", errors="replace")
    original = _SCRIPT.sub("", _HEAD.sub(lambda match: match[0] + f'<base href="{final_url}">', html, count=1))
    return Page(candidate_article_text(html, title, url, final_url, markdown=True), original, final_url, url, final_url)


def _browser_text(url: str, title: str, deadline: float) -> Page:
    if _HEADLESS.cdp is None or _HEADLESS.cdp.closed:
        _HEADLESS.launch(head=True)
    cdp, target, session = _HEADLESS.cdp, "", ""
    try:
        target, session = _attach(cdp)
        cdp.call("Page.enable", session=session)
        # 页面一打开就弹的对话框会卡住后续所有指令，一律取消关闭。
        cdp.on(session, "Page.javascriptDialogOpening", lambda _: cdp.send("Page.handleJavaScriptDialog", {"accept": False}, session=session))
        _guard(cdp, session)
        if error := cdp.call("Page.navigate", {"url": url}, session=session).get("errorText"):
            raise WorkspaceError(f"网页打开失败：{error}", 422)
        final = _settle(cdp, session, deadline - 5).partition("|")[0]
        if not final:
            raise WorkspaceError("网页加载超时", 502)
        public_url(final)  # 跳转之后也必须停在公开 HTTPS 地址
        while True:  # SPA 站点正文在 load 之后才由前端渲染：轻量取正文，不足就等一拍再取，预算用完为止
            try:
                text = _extract_text(cdp, session, title, deadline)
                break
            except WorkspaceError as exc:
                error = str(exc)
                if _DENIED in error or "标题与候选文章不匹配" in error or time.monotonic() >= deadline - 2:
                    raise
                time.sleep(1)
        return Page(text, _snapshot_html(cdp, session, deadline), final, url, final)
    finally:
        _HEADLESS.arm()
        if cdp is not None:
            cdp.forget(session)
            with suppress(Exception):
                cdp.send("Target.closeTarget", {"targetId": target})


def friendly(exc: Exception) -> str:
    if _KERNEL_LAUNCH_HINT in str(exc):
        return _KERNEL_LAUNCH_HINT
    if _DENIED in str(exc):
        return _DENIED_HINT
    if any(token in str(exc) for token in (*_VERDICTS, "HTTP 403", "HTTP 429")):
        return "网站限制自动提取或需要登录，可点「用浏览器打开」完成验证后取回正文。"
    return f"未能拉取网页原文：{exc}"


def capture(url: str, *, title: str = "", budget: float | None = None, http_only: bool = False) -> Page:
    """默认优先无头浏览器，再尝试 HTTPS。http_only 直接使用 HTTPS。"""
    url = public_url(url)
    host, started = urlsplit(url).hostname or "", time.monotonic()
    deadline = started + (20.0 if budget is None else budget)
    with (nullcontext() if http_only else _LOCK):
        method, failure = "browser", None
        if not http_only and _find_kernel():
            try:
                page = _browser_text(url, title, deadline)
            except WorkspaceError as exc:
                if any(token in str(exc) for token in _VERDICTS):
                    runlog.log("WEB_CAPTURE", method, "fail", host=host, error=str(exc)[:160])
                    raise
                failure = exc
            else:
                runlog.log("WEB_CAPTURE", method, "ok", host=host, chars=len(page.text), snapshot=len(page.html), seconds=round(time.monotonic() - started, 1))
                return page
        method = "http"
        try:
            page = _http_text(url, title, deadline)
        except (WorkspaceError, ValueError) as exc:
            runlog.log("WEB_CAPTURE", method, "fail", host=host, error=str(failure or exc)[:160])
            raise failure or WorkspaceError(friendly(exc), 422) from exc
        if not page.text:
            raise failure or WorkspaceError("未能从目标网页提取到足够的正文内容", 422)
        runlog.log("WEB_CAPTURE", method, "ok", host=host, chars=len(page.text), snapshot=len(page.html), seconds=round(time.monotonic() - started, 1))
        return page


def _page(cdp: _Cdp) -> dict[str, Any]:
    for _ in range(15):  # 窗口刚拉起时页面目标可能还没登记，稍等片刻
        pages = [info for info in cdp.call("Target.getTargets").get("targetInfos", []) if info["type"] == "page"]
        if pages:
            return pages[-1]
        time.sleep(0.2)
    raise WorkspaceError("内嵌浏览器窗口内没有可读取的页面", 409)


def open_visible(url: str) -> None:
    """人工档：以纯净正常窗口打开原文，避免验证期间暴露 CDP 注入；取回时再按需附着。"""
    global _VISIBLE_OPENED_URL
    target = public_url(url)
    with _LOCK:
        _VISIBLE_OPENED_URL = target
        _WINDOW.launch(head=False, url=target)


def _wait_ready(cdp: _Cdp, session: str, timeout: float) -> None:
    """窗口里点得太早（页面还在加载）时等它就绪，取文不落在半截页面上。"""
    deadline = time.monotonic() + timeout
    while True:
        try:
            state = cdp.call("Runtime.evaluate", {"expression": "document.readyState", "returnByValue": True},
                             session=session, timeout=5)["result"].get("value")
            if state == "complete":
                time.sleep(0.5)  # 渲染收尾
                return
        except WorkspaceError:
            pass
        if time.monotonic() >= deadline:
            return
        time.sleep(0.3)


def capture_visible() -> Page:
    global _VISIBLE_OPENED_URL
    with _LOCK:
        browser = _WINDOW
        if not browser.visible or browser.cdp is None or browser.cdp.closed:
            _VISIBLE_OPENED_URL = ""
            browser.stop()
            raise WorkspaceError("内嵌浏览器窗口已关闭，请重新打开", 409)
        target_info = _page(browser.cdp)
        session = browser.cdp.call("Target.attachToTarget", {"targetId": target_info["targetId"], "flatten": True})["sessionId"]
        try:
            _wait_ready(browser.cdp, session, 8)
            if browser.cdp.call("Runtime.evaluate", {"expression": f"Boolean({_DENIED_DOM})", "returnByValue": True},
                                session=session, timeout=5)["result"].get("value"):
                browser.cdp.call("Page.reload", {}, session=session)
                _wait_ready(browser.cdp, session, 8)
            live_href = ""
            try:
                val = browser.cdp.call("Runtime.evaluate", {"expression": "location.href", "returnByValue": True},
                                       session=session, timeout=5)["result"].get("value")
                if isinstance(val, str) and val.startswith(("http://", "https://")):
                    live_href = val
            except WorkspaceError:
                pass
            if not live_href and isinstance(target_info.get("url"), str) and target_info["url"].startswith(("http://", "https://")):
                live_href = target_info["url"]
            resolved_url = ""
            with suppress(WorkspaceError):
                hist = browser.cdp.call("Page.getNavigationHistory", {}, session=session, timeout=5)
                for entry in hist.get("entries") or ():
                    u = str(entry.get("url") or "").strip()
                    if u.startswith(("http://", "https://")):
                        resolved_url = u
                        break
            if _VISIBLE_OPENED_URL and live_href and not (
                same_article_url(_VISIBLE_OPENED_URL, live_href)
                or (resolved_url and same_article_url(resolved_url, live_href))
            ):
                raise WorkspaceError("浏览器当前页面与本次打开的文章地址不匹配，未保存", 409)
            page = _extract(
                browser.cdp, session, "", time.monotonic() + 25,
                final_url=live_href, opened_url=_VISIBLE_OPENED_URL, resolved_url=resolved_url,
            )
        except Exception as exc:
            runlog.log("WEB_CAPTURE", "visible", "fail", error=str(exc)[:160])
            browser.cdp.forget(session)  # 提取失败保留窗口（可能还停在登录页），按钮可再点一次
            raise
        _VISIBLE_OPENED_URL = ""
        browser.stop()
    runlog.log("WEB_CAPTURE", "visible", "ok", chars=len(page.text), snapshot=len(page.html))
    return page


def shutdown() -> None:
    global _VISIBLE_OPENED_URL
    _VISIBLE_OPENED_URL = ""
    _HEADLESS.stop()
    _WINDOW.stop()
