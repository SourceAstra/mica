"""Mica for macOS —— 菜单栏启动器（PyInstaller 打包入口）。

把 Mica 本地工作区服务包成可双击的 macOS 应用，不改动 mica 包本身：
- 数据与日志放在 ~/Library/Application Support/Mica，替换或升级应用不会丢数据
- 菜单栏常驻入口：打开界面 / 打开数据目录 / 退出
- 重复启动不会报错：已在运行时只把界面打开
- 退出、注销、关机都会先让服务正常收尾

命令行参数与 `python -m mica` 一致（--host / --port / --data-dir / --frontend-dir / --open）；
不带参数启动等同于 --open，也就是访达双击的效果。
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import AppKit
import Foundation
from Foundation import NSObject

from mica import __version__

APP_NAME = "Mica"
SUPPORT_DIR = Path.home() / "Library" / "Application Support" / APP_NAME
LOG_ROTATE_BYTES = 20 * 1024 * 1024
# 访达启动的应用拿不到 shell 的 PATH：补上常见安装位置，便于找到 notebooklm 等外部命令行工具。
PATH_EXTRAS = ("/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin", "~/.local/bin", "~/.cargo/bin")
# 对应 Windows 版自动发现 Edge / Chrome；应用只驱动 Chromium 系内核，启动失败会自行退回直连。
BROWSERS = (
    "Google Chrome.app/Contents/MacOS/Google Chrome",
    "Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "Chromium.app/Contents/MacOS/Chromium",
)
OPEN = ("/usr/bin/open",)


def _paths() -> tuple[Path, Path]:
    """(状态目录, 日志文件)。状态目录默认在 Application Support，可用 MICA_MACOS_STATE_DIR 改写以便调试。"""
    state = Path(os.environ.get("MICA_MACOS_STATE_DIR") or SUPPORT_DIR).expanduser()
    return state, state / "logs" / "mica.log"


def _augment_path() -> list[str]:
    """补上常见安装位置；返回实际新增的目录（调用方记进日志，便于排查找不到外部命令的问题）。"""
    parts = [part for part in os.environ.get("PATH", "").split(os.pathsep) if part]
    added = []
    for raw in PATH_EXTRAS:
        candidate = os.path.expanduser(raw)
        if os.path.isdir(candidate) and candidate not in parts:
            parts.append(candidate)
            added.append(candidate)
    if added:
        os.environ["PATH"] = os.pathsep.join(parts)
    return added


def _detect_browser() -> str:
    """返回应用将使用的浏览器内核路径：尊重用户已有的设置，找不到返回空串。"""
    configured = os.environ.get("MICA_BROWSER_PATH", "").strip()
    if configured:
        return configured
    for relative in BROWSERS:
        for root in ("/Applications", Path.home() / "Applications"):
            candidate = Path(root) / relative
            if candidate.is_file():
                os.environ["MICA_BROWSER_PATH"] = str(candidate)
                return str(candidate)
    return ""


def _discarded(stream: object) -> bool:
    """窗口应用的标准输出可能不存在，也可能指向 /dev/null——两种情况写出去的日志都会丢。"""
    if stream is None:
        return True
    try:
        actual, null = os.fstat(stream.fileno()), os.stat(os.devnull)
    except (AttributeError, OSError, ValueError):
        return False
    return (actual.st_dev, actual.st_ino) == (null.st_dev, null.st_ino)


def _redirect_output(log_path: Path) -> None:
    if not (_discarded(sys.stdout) or _discarded(sys.stderr)):
        return
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if log_path.exists() and log_path.stat().st_size > LOG_ROTATE_BYTES:
            os.replace(log_path, log_path.with_name(log_path.name + ".1"))
        stream = open(log_path, "a", encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        return
    sys.stdout = sys.stderr = stream


def _report(message: str, silent: bool) -> None:
    """把启动失败告诉用户并记进日志；访达启动时输出被丢弃，只能再弹一个系统对话框。"""
    print(f"[mica-macos] {message}", flush=True)
    if silent:
        alert = AppKit.NSAlert.alloc().init()
        alert.setMessageText_(f"{APP_NAME} 未能启动")
        alert.setInformativeText_(message)
        alert.setAlertStyle_(AppKit.NSAlertStyleCritical)
        alert.runModal()


def _health(url: str) -> dict | None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"{url}/api/v1/health", timeout=1.0) as response:
            return json.loads(response.read(4096))
    except (OSError, ValueError):
        return None


def _is_mica(health: dict | None) -> bool:
    return isinstance(health, dict) and health.get("ok") is True and health.get("app") == "mica"


def _open_browser(url: str) -> None:
    subprocess.Popen([*OPEN, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _open_when_ready(url: str, stop: threading.Event) -> None:
    for attempt in range(60):
        if stop.is_set():
            return
        health = _health(url)
        if _is_mica(health) and health.get("version") == __version__:
            _open_browser(url)
            return
        if attempt < 59:
            time.sleep(0.5)


def _port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        target = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
        return probe.connect_ex((target, port)) == 0


def _acquire_lock(state_dir: Path, data_dir: Path, port: int) -> int | None:
    """同一数据目录、同一端口只保留一个实例；已被占用时返回 None。"""
    key = hashlib.sha1(f"{data_dir}\n{port}".encode()).hexdigest()[:16]
    lock_path = state_dir / "locks" / f"mica-{port}-{key}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(handle)
        return None
    return handle


class Server:
    """在后台线程运行 Mica 服务；主线程留给 macOS 界面事件循环。"""

    def __init__(self, host: str, port: int) -> None:
        self.host, self.port = host, port
        shown = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
        self.url = f"http://{shown}:{port}"
        self.thread: threading.Thread | None = None
        self.error = ""

    def start(self) -> None:
        import uvicorn

        from mica.main import create_app

        config = uvicorn.Config(
            create_app(), host=self.host, port=self.port, proxy_headers=False, access_log=False
        )
        self._server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self._run, name="mica-server", daemon=True)
        self.thread.start()

    def stop(self, timeout: float = 20.0) -> None:
        """让 uvicorn 走完整的 lifespan 收尾（停调度器、关数据库），而不是被直接杀掉。"""
        if self.thread is not None and self.thread.is_alive():
            self._server.should_exit = True
            self.thread.join(timeout)

    def _run(self) -> None:
        try:
            self._server.run()
        except SystemExit as exc:  # 端口被占用时 uvicorn 会在启动流程里 sys.exit(1)
            if not self._server.started:
                reason = "已被其它程序占用" if _port_in_use(self.host, self.port) else f"启动失败（退出码 {exc.code}）"
                self.error = f"端口 {self.port} {reason}。"
        except BaseException as exc:
            self.error = f"服务异常退出：{type(exc).__name__}: {exc}".rstrip()
        else:
            if self._server.started and not self._server.should_exit:
                self.error = "服务意外停止。"
        if self.error:
            print(f"[mica-macos] {self.error}", flush=True)

    def alive(self) -> bool:
        return self.thread is not None and self.thread.is_alive()


def _manifest() -> dict | None:
    """构建时写入的清单：源码树里有哪些模块、决定随包哪些依赖。没有它就退回自动枚举。"""
    path = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / "mica-build-manifest.json"
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, ValueError):
        return None


def self_check() -> list[str]:
    """逐个导入构建清单里的全部模块，再把应用用到的 PDF 功能实际跑一遍，暴露打包漏掉的依赖或数据文件。"""
    import importlib
    import pkgutil

    manifest = _manifest()
    if manifest:
        # 源码树里的模块清单来自构建机：漏打包的模块在包里枚举不到，必须对着源码清单逐个点名验证。
        names, extra = list(manifest["mica_modules"]), list(manifest["imports"])
    else:
        import mica

        names = [info.name for info in pkgutil.walk_packages(mica.__path__, "mica.")]
        extra = ["uvicorn", "starlette", "httpx", "multipart", "bs4", "html5lib", "certifi", "zoneinfo",
                 "pymupdf", "fitz", "websockets", "cryptography", "lark_oapi", "yaml", "AppKit", "Foundation"]
    failures: list[str] = []
    for name in [*names, *extra]:
        try:
            importlib.import_module(name)
        except Exception:
            kind, value = sys.exc_info()[:2]
            failures.append(f"{name}: {kind.__name__}: {str(value)[:160]}")
    try:  # 与 cover_extract.py、api/workspace.py 用到的 fitz 能力一一对应
        import fitz

        with fitz.open() as document:
            page = document.new_page()
            page.insert_text((72, 72), "Mica self check")
            page.draw_rect(fitz.Rect(100, 100, 200, 160), color=(0.2, 0.4, 0.3), fill=(0.8, 0.9, 0.85))
            assert "self check" in page.get_text("text")
            pixmap = page.get_pixmap(colorspace=fitz.csRGB)
            assert pixmap.tobytes("png")[:8] == b"\x89PNG\r\n\x1a\n"
            assert isinstance(page.get_images(), list)
    except Exception:
        kind, value = sys.exc_info()[:2]
        failures.append(f"fitz smoke test: {kind.__name__}: {str(value)[:160]}")
    return [f"modules checked: {len(names) + len(extra)}", *failures]


def _build_menu(delegate: NSObject, holder: dict[str, object], url: str) -> None:
    item = AppKit.NSStatusBar.systemStatusBar().statusItemWithLength_(AppKit.NSVariableStatusItemLength)
    button = item.button()
    button.setTitle_(APP_NAME)
    button.setToolTip_(f"{APP_NAME} 正在运行 · {url}")
    menu = AppKit.NSMenu.alloc().init()
    menu.setAutoenablesItems_(False)
    for title, action in (
        (f"打开 {APP_NAME}", "openMica:"),
        ("打开数据目录", "revealData:"),
        (None, None),
        (f"退出 {APP_NAME}", "quitMica:"),
    ):
        if title is None:
            menu.addItem_(AppKit.NSMenuItem.separatorItem())
            continue
        menu_item = menu.addItemWithTitle_action_keyEquivalent_(title, action, "q" if action == "quitMica:" else "")
        menu_item.setTarget_(delegate)
        menu_item.setEnabled_(True)
    item.setMenu_(menu)
    holder["status_item"] = item  # 必须持有引用，否则菜单栏项会被回收


def _wake_event() -> AppKit.NSEvent:
    return AppKit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
        AppKit.NSEventTypeApplicationDefined, Foundation.NSMakePoint(0, 0), 0, 0, 0, None, 0, 0, 0
    )


def run_app(server: Server, data_dir: Path, log_path: Path, open_browser: bool, silent: bool) -> int:
    stop = threading.Event()
    pending: dict[str, object] = {"signal": None}
    ui: dict[str, object] = {}

    def on_signal(number, _frame) -> None:
        pending["signal"] = number

    def failure_text() -> str:
        return f"{server.error}\n\n日志：{log_path}" if log_path.exists() else server.error

    def request_quit(status: int) -> None:
        # 不用 terminate:——它会在框架内部直接 exit(0)，启动器就拿不到自定义退出码了。
        # stop: 只让当前这轮事件循环结束，而且要再来一个事件才会真正返回。
        ui["status"] = status
        server.stop()
        stop.set()
        application.stop_(None)
        application.postEvent_atStart_(_wake_event(), True)

    class Delegate(NSObject):
        def applicationDidFinishLaunching_(self, _notification) -> None:
            print(f"[mica-macos] 启动 {__version__} url={server.url} data_dir={data_dir}", flush=True)
            try:
                _build_menu(self, ui, server.url)
            except BaseException as exc:  # 连菜单栏项都建不出来：不能留下一个看不见也退不掉的进程
                server.error = f"应用界面初始化失败：{type(exc).__name__}: {exc}".rstrip()
                _report(server.error, silent)
                request_quit(1)
                return
            try:
                server.start()
            except BaseException as exc:
                server.error = f"服务启动失败：{type(exc).__name__}: {exc}".rstrip()
            if not server.error and open_browser:
                threading.Thread(target=_open_when_ready, args=(server.url, stop), daemon=True).start()
            Foundation.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                0.5, self, "tick:", None, True
            )

        def tick_(self, _timer) -> None:
            # 事件循环里 Python 只在这里定期拿到执行权：信号处理与启动失败的提示都由此驱动。
            number = pending["signal"]
            if number is not None:
                pending["signal"] = None
                print(f"[mica-macos] 收到信号 {number}，正在退出", flush=True)
                request_quit(0)
                return
            if ui.get("failed"):
                return  # 提示期间定时器会重入：失败只处理一次
            if not server.alive():
                server.error = server.error or "服务意外停止。"
                ui["failed"] = True
                _report(failure_text(), silent)
                request_quit(1)

        def applicationShouldTerminate_(self, _sender) -> int:
            request_quit(0)  # 系统或用户发起的退出（注销、关机）
            return AppKit.NSTerminateCancel  # 实际结束交给 request_quit，这样服务能收尾、退出码也正确

        def openMica_(self, _sender) -> None:
            _open_browser(server.url)

        def revealData_(self, _sender) -> None:
            data_dir.mkdir(parents=True, exist_ok=True)
            subprocess.Popen([*OPEN, str(data_dir)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)

        def quitMica_(self, _sender) -> None:
            request_quit(0)

    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(number, on_signal)

    application = AppKit.NSApplication.sharedApplication()
    application.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)  # 菜单栏应用：不占程序坞
    application.setDelegate_(Delegate.alloc().init())
    application.run()
    print("[mica-macos] 已退出", flush=True)
    status = ui.get("status")
    return status if isinstance(status, int) else (1 if server.error else 0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=APP_NAME, description="启动 Mica 本地 AI 智库服务（macOS 应用）")
    parser.add_argument("--host", default="127.0.0.1", help="监听主机（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8961, help="监听端口（默认 8961）")
    parser.add_argument("--data-dir", default="", help="工作区数据目录（覆盖默认 .data）")
    parser.add_argument("--frontend-dir", default="", help="前端静态产物目录（覆盖默认 frontend/build）")
    parser.add_argument("--open", action="store_true", help="服务就绪后自动在默认浏览器打开")
    parser.add_argument("--self-check", action="store_true", help="只做依赖自检并退出（打包验证用）")
    parser.add_argument("--report", default="", help="--self-check 时把结果写入该文件")
    given = sys.argv[1:] if argv is None else argv
    args = parser.parse_args(given)

    if args.data_dir:
        os.environ["MICA_DATA_DIR"] = str(Path(args.data_dir).expanduser().resolve())
    if args.frontend_dir:
        os.environ["MICA_FRONTEND_DIR"] = str(Path(args.frontend_dir).expanduser().resolve())

    if args.self_check:
        results = self_check()
        failures = [line for line in results if not line.startswith("modules checked:")]
        text = "\n".join([*results, f"result: {'FAIL' if failures else 'OK'} ({len(failures)} failure(s))"]) + "\n"
        if args.report:
            Path(args.report).write_text(text, encoding="utf-8")
        stream = sys.stderr if sys.stderr is not None else sys.stdout
        if stream is not None:
            stream.write(text)
        return 1 if failures else 0

    state_dir, log_path = _paths()
    # 访达启动时输出被丢弃，启动失败只能弹对话框；从终端或脚本启动时写到输出即可。
    silent = _discarded(sys.stdout) or _discarded(sys.stderr)
    data_dir = Path(os.environ.get("MICA_DATA_DIR") or SUPPORT_DIR / ".data").expanduser().resolve()
    if not os.environ.get("MICA_DATA_DIR"):
        os.environ["MICA_DATA_DIR"] = str(data_dir)
    open_browser = args.open or not given  # 不带参数启动 = 访达双击，直接打开界面
    added_path = _augment_path()
    browser = _detect_browser()
    _redirect_output(log_path)
    print(f"[mica-macos] 浏览器内核：{browser or '未找到（网页采集退回直连）'}", flush=True)
    if added_path:
        print(f"[mica-macos] PATH 补全：{os.pathsep.join(added_path)}", flush=True)

    server = Server(args.host, args.port)
    health = _health(server.url)
    if _is_mica(health):
        if health.get("version") == __version__:  # 已有同版本实例在服务：只把界面打开
            print(f"[mica-macos] {server.url} 上已有 Mica 在运行", flush=True)
            if open_browser:
                _open_browser(server.url)
            return 0
        _report(f"端口 {args.port} 上运行着另一个版本的 Mica（{health.get('version')}）。\n"
                f"请先从菜单栏退出它，再打开这一个。", silent)
        return 1
    lock = _acquire_lock(state_dir, data_dir, args.port)
    if lock is None:  # 另一个本应用实例正在用同一数据目录与端口启动
        if open_browser:
            _open_browser(server.url)
        return 0
    try:
        return run_app(server, data_dir, log_path, open_browser, silent)
    finally:
        os.close(lock)


if __name__ == "__main__":
    raise SystemExit(main())
