"""更新检查：按本机平台挑安装包直链；亮点只取本次更新并保留粗体标题。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

import mica.ingest.http_client as http_client
from mica.api import settings as api_settings

_NOTES = """# Mica v9.9.9 发布说明

> 发布日期：2026-12-14

## 更新内容

- **信源全面升级**：4 个官方样板包
- **修复与打磨**：Clash TUN IPv6 采集误拦

## 历史版本

- **v0.1.9（2026-12-12）**：手机连接全面升级
"""
_ASSETS = {
    "win32-x64": "https://gitee.example/Mica-Setup-9.9.9-x64.zip",
    "linux-amd64": "https://github.example/mica_9.9.9_amd64.deb",
    "linux-arm64": "https://github.example/mica_9.9.9_arm64.deb",
}
_HIGHLIGHTS = ["**信源全面升级**：4 个官方样板包", "**修复与打磨**：Clash TUN IPv6 采集误拦"]


def _fake_machine(monkeypatch: pytest.MonkeyPatch, system: str, machine: str) -> None:
    monkeypatch.setattr(api_settings.sys, "platform", system)
    monkeypatch.setattr(api_settings.platform, "machine", lambda: machine)


def test_highlights_keep_bold_titles_and_skip_date_and_history() -> None:
    assert api_settings._extract_release_highlights(_NOTES) == _HIGHLIGHTS
    assert api_settings._extract_release_highlights(["a", "", "b "]) == ["a", "b"]
    assert api_settings._extract_release_highlights(None) == []


@pytest.mark.parametrize(
    ("system", "machine", "expected"),
    [
        ("win32", "AMD64", (_ASSETS["win32-x64"], "下载 Windows 版")),
        ("linux", "x86_64", (_ASSETS["linux-amd64"], "下载 Linux 版")),
        ("linux", "aarch64", (_ASSETS["linux-arm64"], "下载 Linux 版")),
        ("darwin", "arm64", ("", "")),  # 清单里没有对应安装包：前端改指发布页
    ],
)
def test_platform_download_picks_the_installer_for_this_machine(
    monkeypatch: pytest.MonkeyPatch, system: str, machine: str, expected: tuple[str, str]
) -> None:
    _fake_machine(monkeypatch, system, machine)
    assert api_settings._platform_download(_ASSETS) == expected
    assert api_settings._platform_download(None) == ("", "")


def test_updates_check_carries_download_link_and_highlights(monkeypatch: pytest.MonkeyPatch) -> None:
    class Response:
        def __init__(self, payload: dict[str, Any]) -> None:
            self.payload, self.status_code = payload, 200

        def json(self) -> dict[str, Any]:
            return self.payload

    class Client:
        def __init__(self, manifest: dict[str, Any]) -> None:
            self.manifest = manifest

        def __enter__(self) -> "Client":
            return self

        def __exit__(self, *_exc: object) -> bool:
            return False

        def get(self, url: str, headers: dict[str, str] | None = None) -> Response:
            return Response(self.manifest)

    manifest = {"version": "9.9.9", "date": "2026-12-14", "assets": _ASSETS, "notes": _NOTES}
    monkeypatch.setattr(http_client, "build_http_client", lambda *_a, **_k: Client(manifest))
    monkeypatch.setattr(api_settings, "_UPDATE_CACHE", {"at": 0.0, "payload": None})
    _fake_machine(monkeypatch, "linux", "x86_64")

    response = asyncio.run(api_settings.updates_check(SimpleNamespace(query_params={"force": "1"})))
    body = json.loads(response.body)
    assert (body["state"], body["latest"], body["has_update"]) == ("ok", "9.9.9", True)
    assert body["download_url"] == _ASSETS["linux-amd64"] and body["download_label"] == "下载 Linux 版"
    assert body["highlights"] == _HIGHLIGHTS
