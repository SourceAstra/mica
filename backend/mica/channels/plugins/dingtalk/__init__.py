"""钉钉企业内部机器人（Stream 长连接）通道插件。"""

from mica.channels.plugins.dingtalk.plugin import DINGTALK_MANIFEST, DingtalkPlugin, create_plugin

__all__ = ["DINGTALK_MANIFEST", "DingtalkPlugin", "create_plugin"]
