"""NotebookLM CLI 的子进程边界。"""

import os
import subprocess
from urllib.request import getproxies_environment


def run_notebooklm(cli: str, args: list[str], *, timeout: int) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    proxies = getproxies_environment()
    # HTTPX 会解析 ALL_PROXY，即使 HTTP/HTTPS 已有各自的代理。
    if proxies.get("all", "").lower().startswith("socks://") and all(
        proxies.get(protocol, "").lower().startswith(("http://", "https://"))
        for protocol in ("http", "https")
    ):
        env = {name: value for name, value in env.items() if name.lower() != "all_proxy"}
    return subprocess.run(
        [cli, *args], capture_output=True, text=True, timeout=timeout, env=env
    )
