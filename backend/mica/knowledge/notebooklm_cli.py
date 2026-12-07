"""NotebookLM CLI 的跨平台发现、子进程边界与引导安装。"""

from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.request import getproxies_environment

from .cancellation import OperationCancelled
from .workspace import WorkspaceError

NOTEBOOKLM_MIN_VERSION = (0, 8, 0)
NOTEBOOKLM_MAX_VERSION = (1, 0, 0)
NOTEBOOKLM_REQUIREMENT = (
    f"notebooklm-py[browser]>={'.'.join(map(str, NOTEBOOKLM_MIN_VERSION))},"
    f"<{'.'.join(map(str, NOTEBOOKLM_MAX_VERSION))}"
)


def subprocess_text_kwargs() -> dict[str, Any]:
    """统一子进程 UTF-8 解码与 Win32 无控制台窗口标志（避免简体中文 Windows GBK 乱码与黑框闪烁）。"""
    kw: dict[str, Any] = {"encoding": "utf-8", "errors": "replace"}
    if sys.platform == "win32":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return kw


def utf8_env() -> dict[str, str]:
    env = os.environ.copy()
    proxies = getproxies_environment()
    # HTTPX 会解析 ALL_PROXY，即使 HTTP/HTTPS 已有各自的代理。
    if proxies.get("all", "").lower().startswith("socks://") and all(
        proxies.get(protocol, "").lower().startswith(("http://", "https://"))
        for protocol in ("http", "https")
    ):
        env = {name: value for name, value in env.items() if name.lower() != "all_proxy"}
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _tools_venv() -> Path:
    return Path.home() / ".mica" / "tools" / "notebooklm"


def _venv_python(venv_dir: Path) -> Path:
    return venv_dir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def _configured_cli_path(custom_path: str) -> str:
    return custom_path.strip() or os.environ.get("MICA_NOTEBOOKLM_CLI", "").strip()


def find_notebooklm_cli(custom_path: str = "") -> str:
    raw = _configured_cli_path(custom_path)
    if raw:
        p = Path(raw).expanduser()
        if p.is_dir():
            p = p / ("notebooklm.exe" if sys.platform == "win32" else "notebooklm")
        if p.is_file():
            return str(p)
        if custom_path.strip():
            return ""

    candidates: list[Path] = []
    if sys.platform == "win32":
        candidates.append(_tools_venv() / "Scripts" / "notebooklm.exe")
        if not getattr(sys, "frozen", False):
            candidates.append(Path(sys.executable).parent / "notebooklm.exe")
            candidates.append(Path(sys.executable).parent / "Scripts" / "notebooklm.exe")
        for base in (os.environ.get("APPDATA", ""), os.environ.get("LOCALAPPDATA", "")):
            if base:
                for match in sorted(glob.glob(str(Path(base) / "Python" / "Python*" / "Scripts" / "notebooklm.exe")), reverse=True):
                    candidates.append(Path(match))
                for match in sorted(glob.glob(str(Path(base) / "Programs" / "Python" / "Python*" / "Scripts" / "notebooklm.exe")), reverse=True):
                    candidates.append(Path(match))
        for conda in ("miniconda3", "anaconda3"):
            candidates.append(Path.home() / conda / "Scripts" / "notebooklm.exe")
    else:
        candidates.extend([
            _tools_venv() / "bin" / "notebooklm",
            Path.home() / ".local" / "bin" / "notebooklm",
            Path.home() / "bin" / "notebooklm",
            Path("/usr/local/bin/notebooklm"),
        ])

    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return shutil.which("notebooklm") or ""


def _is_isolated_python(py_path: str) -> bool:
    p = Path(py_path)
    if getattr(sys, "frozen", False) and p.resolve() == Path(sys.executable).resolve():
        return True
    if any(p.parent.glob("python*._pth")):
        return True
    return "/opt/mica/runtime/" in p.as_posix()


def find_cli_python(cli: str) -> str | None:
    if cli:
        p = Path(cli)
        if sys.platform == "win32":
            for cand in (p.parent / "python.exe", p.parent.parent / "python.exe"):
                if cand.is_file():
                    return str(cand)
        else:
            try:
                first = p.read_bytes().splitlines()[0].decode("utf-8", "ignore")
                if first.startswith("#!"):
                    interp = first[2:].strip().split()[0]
                    if Path(interp).is_file() and Path(interp).name.startswith("python"):
                        return interp
            except (OSError, IndexError):
                pass
    if not _is_isolated_python(sys.executable):
        return sys.executable
    return None


def _python_supports(py: str, modules: str) -> bool:
    try:
        check = subprocess.run(
            [py, "-c", f"import sys, {modules}; raise SystemExit(sys.version_info < (3, 10))"],
            capture_output=True, text=True, timeout=10, **subprocess_text_kwargs(),
        )
        return check.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _find_host_python() -> str | None:
    cands: list[str] = []
    if not _is_isolated_python(sys.executable):
        cands.append(sys.executable)
    for name in ("python3", "python"):
        found = shutil.which(name)
        if found:
            cands.append(found)
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            cands.extend(sorted(glob.glob(str(Path(local_app) / "Programs" / "Python" / "Python*" / "python.exe")), reverse=True))
        py_launcher = shutil.which("py")
        if py_launcher:
            try:
                res = subprocess.run([py_launcher, "-3", "-c", "import sys; print(sys.executable)"],
                                     capture_output=True, text=True, timeout=10, **subprocess_text_kwargs())
                if res.returncode == 0 and res.stdout.strip():
                    cands.append(res.stdout.strip())
            except (OSError, subprocess.SubprocessError):
                pass
    seen: set[str] = set()
    for py in cands:
        if py in seen or _is_isolated_python(py):
            continue
        seen.add(py)
        if _python_supports(py, "venv, ensurepip"):
            return py
    return None


def find_system_browser() -> str:
    if sys.platform == "win32":
        roots = [Path(os.environ.get(k, "")) for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA") if os.environ.get(k)]
        if any((r / "Google/Chrome/Application/chrome.exe").is_file() for r in roots) or shutil.which("chrome"):
            return "chrome"
        if any((r / "Microsoft/Edge/Application/msedge.exe").is_file() for r in roots) or shutil.which("msedge"):
            return "msedge"
        return ""
    for name in ("google-chrome", "google-chrome-stable"):
        if shutil.which(name):
            return "chrome"
    if shutil.which("microsoft-edge"):
        return "msedge"
    return ""


def _managed_cli_python() -> str | None:
    py = _venv_python(_tools_venv())
    return str(py) if py.is_file() and _python_supports(str(py), "pip") else None


def can_auto_install(custom_path: str = "") -> bool:
    return not _configured_cli_path(custom_path) and bool(_managed_cli_python() or _find_host_python())


def browser_install_python(cli: str) -> str | None:
    py = find_cli_python(cli) if cli else None
    return py if py and _python_supports(py, "playwright.sync_api") else None


def can_launch_login() -> bool:
    return sys.platform == "win32" or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def install_notebooklm(*, step: str = "all", custom_path: str = "") -> dict[str, Any]:
    cli = find_notebooklm_cli(custom_path)
    venv = _tools_venv()
    vpy = _venv_python(venv)
    if step == "browser":
        require_notebooklm_version(cli)
        py = browser_install_python(cli)
        if not py:
            raise WorkspaceError("当前 CLI 的 Python 缺少 Playwright，请在 CLI 环境安装 browser 依赖后重试", 422)
    else:
        if _configured_cli_path(custom_path):
            raise WorkspaceError("请更新指定的 NotebookLM CLI，或清除路径后使用一键安装", 422)
        py = _managed_cli_python()
    if not py:
        host_py = _find_host_python()
        if not host_py:
            raise WorkspaceError("未检测到外部 Python 3.10+（或 pip/venv），请先安装 Python 3.12+ 并勾选 Add to PATH，或手动指定已有 notebooklm 路径", 422)
        venv.parent.mkdir(parents=True, exist_ok=True)
        res = subprocess.run([host_py, "-m", "venv", str(venv)], capture_output=True, text=True, timeout=120, **subprocess_text_kwargs())
        if res.returncode != 0 or not vpy.is_file():
            raise WorkspaceError(f"创建工具环境失败：{(res.stderr or res.stdout).strip()[-200:]}", 502)
        py = str(vpy)
    env = utf8_env()
    if step in ("cli", "all"):
        res = subprocess.run([py, "-m", "pip", "install", "-U", NOTEBOOKLM_REQUIREMENT],
                             capture_output=True, text=True, timeout=300, env=env, **subprocess_text_kwargs())
        if res.returncode != 0:
            raise WorkspaceError(f"安装 notebooklm-py 失败：{(res.stderr or res.stdout).strip()[-260:]}", 502)
        cli = find_notebooklm_cli()
        require_notebooklm_version(cli)
    if step == "browser" or (step == "all" and not find_system_browser()):
        res = subprocess.run([py, "-m", "playwright", "install", "chromium"],
                             capture_output=True, text=True, timeout=300, env=env, **subprocess_text_kwargs())
        if res.returncode != 0:
            raise WorkspaceError(f"安装 Chromium 内核失败：{(res.stderr or res.stdout).strip()[-260:]}", 502)
    return {"ok": True, "cli_path": cli, "message": "NotebookLM 运行环境已就绪"}


def launch_notebooklm_login(cli: str, *, browser_ready: bool = False) -> dict[str, Any]:
    if not cli:
        raise WorkspaceError("请先安装 NotebookLM CLI", 422)
    if not can_launch_login():
        raise WorkspaceError("当前为无图形桌面环境，请在本地终端运行 notebooklm login", 422)
    require_notebooklm_version(cli)
    args = [cli, "login"]
    if not browser_ready:
        sys_browser = find_system_browser()
        if sys_browser:
            args += ["--browser", sys_browser]
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as err_f:
        kwargs: dict[str, Any] = {"env": utf8_env(), "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": err_f}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(args, **kwargs)
        try:
            code = proc.wait(timeout=0.8)
            err_f.seek(0)
            detail = err_f.read().strip()[-240:]
            raise WorkspaceError(f"浏览器登录进程异常退出（{code}）：{detail or '请检查图形环境或浏览器依赖'}", 502)
        except subprocess.TimeoutExpired:
            pass
    return {"ok": True, "message": "已拉起浏览器登录窗口，请在浏览器完成 Google 登录后点击「重新检测」"}


def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            )
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        proc.kill()
    except OSError:
        pass
    proc.communicate()


def run_notebooklm(
    cli: str,
    args: list[str],
    *,
    timeout: int,
    cancelled: Callable[[], bool] | None = None,
) -> subprocess.CompletedProcess[str]:
    """cancelled 传入时改为轮询子进程：用户点「停止」就立刻结束它，不再等到命令自己返回。"""
    env = utf8_env()
    command = [cli, *args]
    kw = subprocess_text_kwargs()
    if cancelled is None:
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout, env=env, **kw)
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, **kw)
    deadline = time.monotonic() + timeout
    while True:
        try:
            stdout, stderr = proc.communicate(timeout=0.5)
        except subprocess.TimeoutExpired:
            if cancelled():
                _kill_process_tree(proc)
                raise OperationCancelled("演讲 PPT 生成已停止")
            if time.monotonic() >= deadline:
                _kill_process_tree(proc)
                raise subprocess.TimeoutExpired(command, timeout) from None
            continue
        return subprocess.CompletedProcess(command, proc.returncode, stdout, stderr)


def require_notebooklm_version(cli: str) -> str:
    if not cli:
        raise WorkspaceError("请先安装 NotebookLM CLI", 422)
    try:
        proc = run_notebooklm(cli, ["--version"], timeout=10)
    except subprocess.TimeoutExpired as exc:
        raise WorkspaceError("NotebookLM CLI 版本检测超时", 504) from exc
    except OSError as exc:
        raise WorkspaceError("无法启动 NotebookLM CLI，请检查配置路径", 422) from exc
    label = (proc.stdout or proc.stderr or "").strip()[:60]
    match = re.search(r"(?<![\w.])(\d+)\.(\d+)\.(\d+)(?:\.post\d+)?(?:\+[\w.-]+)?(?=\s|$)", label)
    version = tuple(map(int, match.groups())) if match else (0, 0, 0)
    if proc.returncode or not NOTEBOOKLM_MIN_VERSION <= version < NOTEBOOKLM_MAX_VERSION:
        raise WorkspaceError(
            f"NotebookLM CLI 版本不兼容，需 {NOTEBOOKLM_REQUIREMENT}（检测到 {label or '未知版本'}）",
            422, code="notebooklm_cli_version",
        )
    return label
