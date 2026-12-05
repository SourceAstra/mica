"""NotebookLM CLI 的子进程边界。"""

import os
import subprocess
import time
from collections.abc import Callable
from urllib.request import getproxies_environment

from .cancellation import OperationCancelled


def run_notebooklm(
    cli: str,
    args: list[str],
    *,
    timeout: int,
    cancelled: Callable[[], bool] | None = None,
) -> subprocess.CompletedProcess[str]:
    """cancelled 传入时改为轮询子进程：用户点「停止」就立刻结束它，不再等到命令自己返回。"""
    env = os.environ.copy()
    proxies = getproxies_environment()
    # HTTPX 会解析 ALL_PROXY，即使 HTTP/HTTPS 已有各自的代理。
    if proxies.get("all", "").lower().startswith("socks://") and all(
        proxies.get(protocol, "").lower().startswith(("http://", "https://"))
        for protocol in ("http", "https")
    ):
        env = {name: value for name, value in env.items() if name.lower() != "all_proxy"}
    command = [cli, *args]
    if cancelled is None:
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout, env=env)
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    deadline = time.monotonic() + timeout
    while True:
        try:
            stdout, stderr = proc.communicate(timeout=0.5)
        except subprocess.TimeoutExpired:
            if cancelled():
                proc.kill()
                proc.communicate()
                raise OperationCancelled("演讲 PPT 生成已停止")
            if time.monotonic() >= deadline:
                proc.kill()
                proc.communicate()
                raise subprocess.TimeoutExpired(command, timeout) from None
            continue
        return subprocess.CompletedProcess(command, proc.returncode, stdout, stderr)
