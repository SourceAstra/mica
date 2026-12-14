"""L1 外部安全 HTTP 客户端、代理与公网地址校验公共底座（支持单点替换传输工厂）。"""

from __future__ import annotations

import ipaddress
import os
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import httpx

_FAKE_IP_NET_V4 = ipaddress.ip_network("198.18.0.0/15")
_FAKE_IP_NET_V6 = ipaddress.ip_network("2001:2::/48")
_UNSET = object()

HttpClientFactory = Callable[..., Any]
_CUSTOM_CLIENT_FACTORY: HttpClientFactory | None = None


def set_http_client_factory(factory: HttpClientFactory | None) -> None:
    """允许在运行期或测试期单点替换全库外部 HTTP 客户端构造策略（设为 None 恢复默认）。"""
    global _CUSTOM_CLIENT_FACTORY
    _CUSTOM_CLIENT_FACTORY = factory


def is_public_address(value: str) -> bool:
    """判断 IP 字符串是否为允许外发访问的公网单播地址（防 SSRF）。"""
    address = ipaddress.ip_address(value)
    return (
        address.is_global
        and not address.is_multicast
        and not address.is_reserved
        and not getattr(address, "sixtofour", None)
        and not getattr(address, "teredo", None)
        and "%" not in value
    )


def is_fake_ip_tun(value: str) -> bool:
    """判断 IP 是否落在透明代理常见 Fake-IP 网段（198.18.0.0/15 或 2001:2::/48）。"""
    if "%" in value:
        return False
    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        return False
    net = _FAKE_IP_NET_V4 if isinstance(addr, ipaddress.IPv4Address) else _FAKE_IP_NET_V6
    return addr in net


def configured_http_proxy() -> str | None:
    """读取环境变量中显式配置的 HTTP(S) 代理地址。"""
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        raw = (os.environ.get(key) or "").strip()
        if raw.startswith(("http://", "https://")):
            return raw
    return None


def build_http_client(
    timeout: float,
    *,
    target_url: str = "",
    allow_proxy: bool = True,
    follow_redirects: bool = False,
    proxy: Any = _UNSET,
    verify: Any = _UNSET,
    client_type: Any = None,
) -> Any:
    """统一构造安全 HTTP 客户端：默认禁用环境隐式代理与自动重定向，支持单点替换工厂。"""
    resolved_type = client_type or httpx.Client
    if _CUSTOM_CLIENT_FACTORY is not None:
        factory_kwargs: dict[str, Any] = {
            "target_url": target_url,
            "allow_proxy": allow_proxy,
            "client_type": resolved_type,
        }
        if follow_redirects:
            factory_kwargs["follow_redirects"] = True
        if proxy is not _UNSET:
            factory_kwargs["proxy"] = proxy
        if verify is not _UNSET:
            factory_kwargs["verify"] = verify
        return _CUSTOM_CLIENT_FACTORY(timeout, **factory_kwargs)

    if proxy is _UNSET:
        host = (urlsplit(target_url).hostname or "").lower() if target_url else ""
        resolved_proxy: str | None = None
        if allow_proxy and host not in ("127.0.0.1", "localhost", "::1"):
            resolved_proxy = configured_http_proxy()
    else:
        resolved_proxy = proxy

    kwargs: dict[str, Any] = {
        "proxy": resolved_proxy,
        "trust_env": False,
        "timeout": float(timeout),
        "follow_redirects": follow_redirects,
    }
    if verify is not _UNSET:
        kwargs["verify"] = verify
    return resolved_type(**kwargs)
