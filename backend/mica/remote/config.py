"""A2 EasyTier 私有组网远程访问配置（SSOT）。"""

from __future__ import annotations

import ipaddress
import json
import re
from typing import Any
from urllib.parse import urlsplit

from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _json, _now

REMOTE_ACCESS_KEY = "remote_access"
_SERVICE_UNIT_RE = re.compile(r"^(?:(user|system):)?[a-zA-Z0-9_.@-]{1,80}$")

DEFAULT_REMOTE_ACCESS: dict[str, Any] = {
    "enabled": False,
    "mode": "off",
    "bind_ip": "",
    "bind_port": 8961,
    "allowed_cidrs": [],
    "public_base_url": "",
    "service_unit": "",
}

_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")


def _read_setting(workspace: WorkspaceStore, key: str, default: dict[str, Any]) -> dict[str, Any]:
    with workspace.connection() as db:
        row = db.execute("SELECT value FROM workspace_settings WHERE key=?", (key,)).fetchone()
    if row is None:
        return dict(default)
    try:
        parsed = json.loads(row["value"])
        if isinstance(parsed, dict):
            return {**default, **parsed}
    except ValueError:
        pass
    return dict(default)


def _write_setting(workspace: WorkspaceStore, key: str, value: dict[str, Any]) -> None:
    with workspace.connection(write=True) as db:
        db.execute(
            "INSERT OR REPLACE INTO workspace_settings VALUES (?,?,?,?)",
            (key, _json(value), _id(), _now()),
        )


def _is_private_or_cgnat(net: ipaddress.IPv4Network | ipaddress.IPv6Network) -> bool:
    if net.num_addresses == 0 or net.prefixlen == 0:
        return False
    if isinstance(net, ipaddress.IPv4Network):
        return (net.is_private and not net.is_loopback and not net.is_link_local) or net.subnet_of(_CGNAT_NET)
    return net.is_private and not net.is_loopback and not net.is_link_local


def _clean_cidrs(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        items = [part.strip() for part in raw.replace("\n", ",").split(",")]
    elif isinstance(raw, list):
        items = [str(part).strip() for part in raw]
    else:
        raise WorkspaceError("允许网段格式无效", 422)
    out: list[str] = []
    seen: set[str] = set()
    for entry in items:
        if not entry:
            continue
        try:
            net = ipaddress.ip_network(entry, strict=False)
        except ValueError as exc:
            raise WorkspaceError(f"无效的 CIDR 网段：{entry}", 422) from exc
        if not _is_private_or_cgnat(net):
            raise WorkspaceError(f"只允许配置私网或 CGNAT 网段（禁止公网/全零网段）：{entry}", 422)
        norm = str(net)
        if norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out[:16]


def _clean_bind_ip(raw: str) -> str:
    ip_text = raw.strip()
    if not ip_text:
        return ""
    try:
        addr = ipaddress.ip_address(ip_text)
    except ValueError as exc:
        raise WorkspaceError(f"监听 IP 格式无效：{ip_text}", 422) from exc
    if addr.is_unspecified or addr.is_multicast or addr.is_loopback:
        raise WorkspaceError("私有访问监听 IP 不得为 0.0.0.0、:: 或回环地址", 422)
    if not (addr.is_private or (isinstance(addr, ipaddress.IPv4Address) and addr in _CGNAT_NET)):
        raise WorkspaceError("私有访问监听 IP 必须为 EasyTier/私网/CGNAT 地址", 422)
    return str(addr)


def _clean_base_url(raw: str) -> str:
    text = raw.strip().rstrip("/")
    if not text:
        return ""
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise WorkspaceError("远程访问基址必须是有效的 http:// 或 https:// 地址", 422)
    return text[:200]


def clean_service_unit(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if not _SERVICE_UNIT_RE.match(text):
        raise WorkspaceError(
            "systemd 服务名格式无效（仅支持可选前缀 user:/system: 与字母数字、._@-）：" + text[:40],
            422,
        )
    return text


def get_remote_access_config(workspace: WorkspaceStore) -> dict[str, Any]:
    cfg = _read_setting(workspace, REMOTE_ACCESS_KEY, DEFAULT_REMOTE_ACCESS)
    mode = str(cfg.get("mode") or "off")
    if mode not in ("off", "private_cidr"):
        mode = "off"
    enabled = bool(cfg.get("enabled")) and mode != "off"
    return {
        "enabled": enabled,
        "mode": mode if enabled else "off",
        "bind_ip": str(cfg.get("bind_ip") or "").strip(),
        "bind_port": max(1024, min(65535, int(cfg.get("bind_port", 8961)))),
        "allowed_cidrs": list(cfg.get("allowed_cidrs") or []),
        "public_base_url": str(cfg.get("public_base_url") or "").strip().rstrip("/"),
        "service_unit": str(cfg.get("service_unit") or "").strip(),
    }


def update_remote_access_config(workspace: WorkspaceStore, body: dict[str, Any]) -> dict[str, Any]:
    cur = get_remote_access_config(workspace)
    enabled = bool(body.get("enabled")) if "enabled" in body else bool(cur["enabled"])
    mode = str(body.get("mode") if body.get("mode") is not None else cur["mode"]).strip()
    if mode not in ("off", "private_cidr"):
        raise WorkspaceError("远程访问模式仅支持 off 或 private_cidr", 422)
    if not enabled:
        mode = "off"
    elif mode == "off":
        mode = "private_cidr"

    bind_ip = _clean_bind_ip(str(body.get("bind_ip") if body.get("bind_ip") is not None else cur["bind_ip"]))
    raw_port = body.get("bind_port", cur["bind_port"])
    if type(raw_port) is not int or not 1024 <= raw_port <= 65535:
        raise WorkspaceError("远程监听端口须在 1024–65535 之间", 422)
    allowed_cidrs = (
        _clean_cidrs(body["allowed_cidrs"])
        if "allowed_cidrs" in body
        else list(cur["allowed_cidrs"])
    )
    raw_base = body.get("public_base_url") if body.get("public_base_url") is not None else cur["public_base_url"]
    base_url = _clean_base_url(str(raw_base))
    if not base_url and bind_ip:
        base_url = f"http://{bind_ip}:{raw_port}"
    service_unit = (
        clean_service_unit(body["service_unit"])
        if "service_unit" in body
        else cur["service_unit"]
    )

    if enabled:
        if not bind_ip:
            raise WorkspaceError("启用 EasyTier 私有访问时必须指定虚拟网卡 IP（如 10.126.126.1）", 422)
        if not allowed_cidrs:
            raise WorkspaceError("启用 EasyTier 私有访问时至少须配置 1 个允许网段（如 10.126.126.0/24）", 422)

    value = {
        "enabled": enabled,
        "mode": mode,
        "bind_ip": bind_ip,
        "bind_port": raw_port,
        "allowed_cidrs": allowed_cidrs,
        "public_base_url": base_url,
        "service_unit": service_unit,
    }
    _write_setting(workspace, REMOTE_ACCESS_KEY, value)
    return get_remote_access_config(workspace)


def public_base_url(workspace: WorkspaceStore) -> str:
    """返回当前生效的工作区基址；未启用私有组网时回退本机回环地址。"""
    cfg = get_remote_access_config(workspace)
    if cfg["enabled"] and cfg["public_base_url"]:
        return cfg["public_base_url"].rstrip("/")
    return "http://127.0.0.1:8961"
