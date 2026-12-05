"""Mica 跨平台统一启动入口（`python -m mica` 或独立可执行包）。"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from mica import __version__


def _open_browser_when_ready(url: str, attempts: int = 40) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    health_url = f"{url}/api/v1/health"
    for attempt in range(attempts):
        try:
            with opener.open(health_url, timeout=1.0) as resp:
                health = json.loads(resp.read(4096))
                if (
                    isinstance(health, dict)
                    and health.get("ok") is True
                    and health.get("app") == "mica"
                    and health.get("version") == __version__
                ):
                    webbrowser.open(f"{url}/")
                    return True
        except (OSError, ValueError):
            pass
        if attempt + 1 < attempts:
            time.sleep(0.5)
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="启动 Mica 本地 AI 智库服务")
    parser.add_argument("--host", default="127.0.0.1", help="监听主机（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8961, help="监听端口（默认 8961）")
    parser.add_argument("--data-dir", default="", help="工作区数据目录（覆盖默认 .data）")
    parser.add_argument("--frontend-dir", default="", help="前端静态产物目录（覆盖默认 frontend/build）")
    parser.add_argument("--open", action="store_true", help="服务就绪后自动在默认浏览器打开")
    args = parser.parse_args(argv)

    if args.data_dir:
        os.environ["MICA_DATA_DIR"] = str(Path(args.data_dir).expanduser().resolve())
    if args.frontend_dir:
        os.environ["MICA_FRONTEND_DIR"] = str(Path(args.frontend_dir).expanduser().resolve())

    url = None
    if args.open:
        browser_host = "127.0.0.1" if args.host in ("0.0.0.0", "::", "") else args.host
        url = f"http://{browser_host}:{args.port}"

    if sys.platform == "win32" and url and _open_browser_when_ready(url, attempts=1):
        return 0

    if sys.platform == "win32" and (sys.stdout is None or sys.stderr is None):
        data_dir = os.environ.get("MICA_DATA_DIR", "").strip()
        install_dir = Path(data_dir).expanduser().resolve().parent if data_dir else Path(__file__).resolve().parents[2]
        log_dir = install_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = (log_dir / "mica.log").open("a", encoding="utf-8", buffering=1)

    if url:
        threading.Thread(target=_open_browser_when_ready, args=(url,), daemon=True).start()

    import uvicorn
    from mica.main import create_app

    uvicorn.run(
        create_app(),
        host=args.host,
        port=args.port,
        proxy_headers=False,
        access_log=False,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
