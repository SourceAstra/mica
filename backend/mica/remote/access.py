"""A2 EasyTier 私有加密组网访问守卫与单网卡安全桥接。"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import re
import subprocess
import sys
from typing import Any
from urllib.parse import urlsplit

from starlette.requests import Request

from mica.knowledge.workspace import WorkspaceStore
from mica.remote.config import get_remote_access_config

LOGGER = logging.getLogger(__name__)

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_PROXY_HEADERS = (
    "forwarded",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-real-ip",
)
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_SERVICE_SPEC_RE = re.compile(r"^(?:(user|system):)?([a-zA-Z0-9_.@-]{1,80})$")


def parse_service_unit(spec: str) -> tuple[str, str] | None:
    match = _SERVICE_SPEC_RE.match(str(spec or "").strip())
    if not match:
        return None
    return (match.group(1) or "user"), match.group(2)


def run_service_action(spec: str, action: str) -> tuple[bool, str]:
    """仅以固定 argv（shell=False）调度预登记 systemd 服务，严禁拼接任意命令。"""
    if action not in ("start", "restart", "stop", "is-active"):
        return False, "不支持的服务操作"
    parsed = parse_service_unit(spec)
    if parsed is None:
        return False, "未配置有效的 systemd 服务名"
    scope, unit = parsed
    if not sys.platform.startswith("linux"):
        return False, "当前系统不支持 systemd 服务联动"

    argv = (
        ["systemctl", "--user", action, unit]
        if scope == "user"
        else ["systemctl", action, unit]
    )
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)
        out = (proc.stdout or proc.stderr or "").strip()
        if proc.returncode != 0 and scope == "system" and action != "is-active":
            low = out.lower()
            if "interactive" in low or "permission" in low or "denied" in low or "access" in low:
                proc2 = subprocess.run(
                    ["sudo", "-n", "systemctl", action, unit],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                out2 = (proc2.stdout or proc2.stderr or "").strip()
                if proc2.returncode == 0:
                    return True, out2 or "ok"
                return False, out2 or out or f"exit={proc2.returncode}"
        return proc.returncode == 0, out or ("ok" if proc.returncode == 0 else f"exit={proc.returncode}")
    except Exception as exc:
        return False, str(exc)


def _extract_host_name(raw_host: str) -> str:
    host = raw_host.strip().lower()
    if not host:
        return ""
    if host.startswith("["):
        end = host.find("]")
        return host[1:end] if end != -1 else ""
    if ":" in host:
        return host.split(":", 1)[0]
    return host


def _parse_cidrs(cidrs: list[str]) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for raw in cidrs:
        with contextlib.suppress(ValueError):
            nets.append(ipaddress.ip_network(raw, strict=False))
    return nets


def _ip_in_cidrs(ip_str: str, nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network]) -> bool:
    if not ip_str or not nets:
        return False
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return any(addr in net for net in nets)


def detect_private_ips() -> list[dict[str, str]]:
    """探测本机可用于 EasyTier / 私有组网的非回环、非容器私网地址。"""
    results: list[dict[str, str]] = []
    if sys.platform.startswith("linux"):
        try:
            proc = subprocess.run(
                ["ip", "-4", "-o", "addr", "show"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    parts = line.split()
                    if len(parts) < 4 or "inet" not in parts:
                        continue
                    iface = parts[1]
                    if iface == "lo" or iface.startswith(("docker", "br-", "veth", "virbr")):
                        continue
                    cidr = parts[parts.index("inet") + 1]
                    ip_only = cidr.split("/", 1)[0]
                    try:
                        addr = ipaddress.ip_address(ip_only)
                    except ValueError:
                        continue
                    if addr.is_private or addr in _CGNAT_NET:
                        net = ipaddress.ip_network(cidr, strict=False)
                        results.append({"iface": iface, "ip": str(addr), "cidr": str(net)})
        except Exception:
            pass
    return results


class RemoteAccessGuard:
    """替代固定 TrustedHost 与 LocalWorkspaceAccess 的对称边界守卫。"""

    @staticmethod
    def check_request(workspace: WorkspaceStore, request: Request) -> tuple[int, str] | None:
        raw_host = request.headers.get("host", "")
        host_name = _extract_host_name(raw_host)
        cfg = get_remote_access_config(workspace)

        allowed_hosts = set(_LOOPBACK_HOSTS)
        if cfg["enabled"] and cfg["mode"] == "private_cidr":
            if cfg["bind_ip"]:
                allowed_hosts.add(cfg["bind_ip"].lower())
            if cfg["public_base_url"]:
                parsed = urlsplit(cfg["public_base_url"])
                if parsed.hostname:
                    allowed_hosts.add(parsed.hostname.lower())

        if not host_name or host_name not in allowed_hosts:
            return 400, "Invalid host header"

        if any(header in request.headers for header in _PROXY_HEADERS):
            return 403, "此工作区禁止代理转发请求"

        peer = request.client.host if request.client else ""
        if peer not in ("127.0.0.1", "::1"):
            if not (cfg["enabled"] and cfg["mode"] == "private_cidr"):
                return 403, "此工作区只允许本机访问"
            nets = _parse_cidrs(cfg["allowed_cidrs"])
            if not _ip_in_cidrs(peer, nets):
                return 403, "来访地址不在已授权私有网段内"

        if request.url.path.startswith("/api/"):
            origin = request.headers.get("origin")
            if (
                origin is not None
                and origin not in (f"http://{raw_host}", f"https://{raw_host}")
            ) or (request.headers.get("sec-fetch-site") == "cross-site"):
                return 403, "此请求需要来自当前工作区"

        return None


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except (OSError, asyncio.CancelledError):
        pass
    finally:
        with contextlib.suppress(OSError):
            if writer.can_write_eof():
                writer.write_eof()


class PrivateTcpBridge:
    """A2 EasyTier 专用单网卡透明桥接：只绑定虚拟网卡 IP，放行已授权 CIDR，转发至本机回环。"""

    def __init__(self, workspace: WorkspaceStore, *, local_port: int = 8961):
        self.workspace = workspace
        self.local_port = local_port
        self._server: asyncio.AbstractServer | None = None
        self._state = "stopped"
        self._error = ""
        self._service_error = ""
        self._bind_ip = ""
        self._bind_port = local_port
        self._nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
        self._active_tasks: set[asyncio.Task[Any]] = set()

    async def start(self) -> None:
        await self.reconfigure()

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
            self._server = None
        for task in list(self._active_tasks):
            task.cancel()
        if self._active_tasks:
            with contextlib.suppress(Exception):
                await asyncio.gather(*self._active_tasks, return_exceptions=True)
        self._active_tasks.clear()
        self._state = "stopped"
        self._error = ""

    async def reconfigure(self, *, service_action: str = "") -> dict[str, Any]:
        await self.stop()
        self._service_error = ""
        cfg = get_remote_access_config(self.workspace)
        unit = str(cfg.get("service_unit") or "").strip()

        if not cfg["enabled"] or cfg["mode"] != "private_cidr":
            self._state = "disabled"
            self._bind_ip = ""
            self._nets = []
            if service_action == "stop" and unit:
                ok, detail = await asyncio.to_thread(run_service_action, unit, "stop")
                if not ok:
                    self._service_error = f"停止服务 {unit} 失败：{detail}"
            return self.status()

        bind_ip = cfg["bind_ip"]
        bind_port = int(cfg["bind_port"])
        nets = _parse_cidrs(cfg["allowed_cidrs"])
        if not bind_ip or not nets:
            self._state = "misconfigured"
            self._error = "缺少虚拟网卡 IP 或允许网段配置"
            return self.status()

        if service_action in ("start", "restart") and unit:
            ok, detail = await asyncio.to_thread(run_service_action, unit, service_action)
            if not ok:
                self._service_error = f"联动服务 {unit} ({service_action}) 失败：{detail}"
                LOGGER.warning("EasyTier 服务联动失败：%s", self._service_error)

        self._bind_ip = bind_ip
        self._bind_port = bind_port
        self._nets = nets
        attempts = 4 if (service_action in ("start", "restart") and unit) else 1
        last_exc: OSError | None = None
        for idx in range(attempts):
            try:
                self._server = await asyncio.start_server(
                    self._handle_client,
                    host=bind_ip,
                    port=bind_port,
                )
                self._state = "listening"
                self._error = ""
                LOGGER.info("EasyTier 私有桥接已监听 %s:%s -> 127.0.0.1:%s", bind_ip, bind_port, self.local_port)
                return self.status()
            except OSError as exc:
                last_exc = exc
                if idx < attempts - 1:
                    await asyncio.sleep(0.8)

        self._server = None
        self._state = "waiting_interface"
        self._error = f"虚拟网卡 {bind_ip}:{bind_port} 暂不可绑定（{last_exc}）；请确认 EasyTier 已启动并分配该 IP"
        LOGGER.warning("EasyTier 私有桥接未绑定：%s", self._error)
        return self.status()

    async def _handle_client(
        self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
    ) -> None:
        peer_info = client_writer.get_extra_info("peername")
        peer_ip = peer_info[0] if isinstance(peer_info, tuple) and peer_info else ""
        if not _ip_in_cidrs(peer_ip, self._nets):
            client_writer.close()
            with contextlib.suppress(Exception):
                await client_writer.wait_closed()
            return

        upstream_writer: asyncio.StreamWriter | None = None
        tasks: tuple[asyncio.Task[Any], ...] = ()
        try:
            upstream_reader, upstream_writer = await asyncio.open_connection("127.0.0.1", self.local_port)
            t1 = asyncio.create_task(_pipe(client_reader, upstream_writer))
            t2 = asyncio.create_task(_pipe(upstream_reader, client_writer))
            tasks = (t1, t2)
            self._active_tasks.update(tasks)
            await asyncio.gather(t1, t2, return_exceptions=True)
        except (OSError, asyncio.CancelledError):
            pass
        finally:
            for t in tasks:
                self._active_tasks.discard(t)
            for writer in (upstream_writer, client_writer):
                if writer is not None:
                    writer.close()
                    with contextlib.suppress(Exception):
                        await writer.wait_closed()

    def status(self) -> dict[str, Any]:
        cfg = get_remote_access_config(self.workspace)
        unit = str(cfg.get("service_unit") or "").strip()
        service_state = ""
        if unit:
            ok, detail = run_service_action(unit, "is-active")
            service_state = detail if ok else (detail or "inactive")
        return {
            "enabled": cfg["enabled"],
            "mode": cfg["mode"],
            "state": self._state,
            "error": self._error,
            "bind_ip": cfg["bind_ip"],
            "bind_port": cfg["bind_port"],
            "allowed_cidrs": cfg["allowed_cidrs"],
            "public_base_url": cfg["public_base_url"],
            "service_unit": unit,
            "service_state": service_state,
            "service_error": self._service_error,
            "detected_ips": detect_private_ips(),
        }
