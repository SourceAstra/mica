"""可插拔多平台 IM 通道子系统：契约、公共引擎、插件注册表与调度中心。"""

from mica.channels.api import channel_routes
from mica.channels.hub import ChannelHub
from mica.channels.protocol import (
    ActionResult,
    BriefingHeaderView,
    ChannelCapabilities,
    ChannelManifest,
    ChannelPlugin,
    ChannelRuntime,
    FeedNavView,
    FieldSpec,
    HelpView,
    InboundAction,
    InboundMessage,
    InboxItemView,
    QrLoginState,
    ReadingReportView,
    SignalCardView,
)

__all__ = [
    "ActionResult",
    "BriefingHeaderView",
    "ChannelCapabilities",
    "ChannelHub",
    "ChannelManifest",
    "ChannelPlugin",
    "ChannelRuntime",
    "FeedNavView",
    "FieldSpec",
    "HelpView",
    "InboundAction",
    "InboundMessage",
    "InboxItemView",
    "QrLoginState",
    "ReadingReportView",
    "SignalCardView",
    "channel_routes",
]
