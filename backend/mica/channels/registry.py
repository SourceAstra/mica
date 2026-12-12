"""IM 通道插件自动发现与注册表：内置插件 + Python entry_points('mica.channels')。"""

from __future__ import annotations

from importlib import import_module
from importlib.metadata import entry_points
import logging

from mica.channels.protocol import ChannelPlugin

LOGGER = logging.getLogger(__name__)

_BUILTIN_PLUGIN_PATHS = (
    ("feishu", "mica.channels.plugins.feishu:create_plugin"),
    ("weixin", "mica.channels.plugins.weixin:create_plugin"),
    ("wecom", "mica.channels.plugins.wecom:create_plugin"),
    ("dingtalk", "mica.channels.plugins.dingtalk:create_plugin"),
)


def _instantiate_from_spec(spec: str) -> ChannelPlugin:
    mod_path, _, attr = spec.partition(":")
    module = import_module(mod_path)
    factory = getattr(module, attr or "create_plugin")
    plugin = factory()
    if not isinstance(plugin, ChannelPlugin):
        raise TypeError(f"{spec} 返回对象未实现 ChannelPlugin 协议")
    return plugin


def discover_plugins() -> dict[str, ChannelPlugin]:
    plugins: dict[str, ChannelPlugin] = {}

    for name, spec in _BUILTIN_PLUGIN_PATHS:
        try:
            plugin = _instantiate_from_spec(spec)
            plugins[plugin.manifest.id] = plugin
        except Exception as exc:
            LOGGER.warning("跳过内置 IM 通道插件 %s（%s）", name, exc)

    for ep in entry_points(group="mica.channels"):
        if ep.name in plugins:
            continue
        try:
            factory = ep.load()
            plugin = factory() if callable(factory) else factory
            if isinstance(plugin, ChannelPlugin):
                plugins[plugin.manifest.id] = plugin
        except Exception as exc:
            LOGGER.warning("跳过外部 IM 通道插件 %s（%s）", ep.name, exc)

    return plugins
