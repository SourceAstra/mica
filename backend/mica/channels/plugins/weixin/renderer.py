"""个人微信纯文本渲染门面（委托给 channels.cards 通用纯文本渲染器）。"""

from __future__ import annotations

from mica.channels.cards import (
    build_briefing_header_card,
    build_clip_receipt_card,
    build_feed_nav_card,
    build_help_card,
    build_inbox_card,
    build_reading_report_card,
    build_signal_card,
    markdown_to_plain_text,
    render_card_plain_text,
)
from mica.channels.protocol import (
    BriefingHeaderView,
    ClipReceiptView,
    FeedNavView,
    HelpView,
    InboxItemView,
    ReadingReportView,
    SignalCardView,
)

__all__ = [
    "SignalCardView",
    "markdown_to_plain_text",
    "render_briefing_header",
    "render_signal",
    "render_feed_nav",
    "render_reading_report",
    "render_inbox",
    "render_clip_receipt",
    "render_help",
]


def render_briefing_header(view: BriefingHeaderView) -> str:
    return render_card_plain_text(build_briefing_header_card(view))


def render_signal(view: SignalCardView) -> str:
    return render_card_plain_text(build_signal_card(view))


def render_feed_nav(view: FeedNavView) -> str:
    return render_card_plain_text(build_feed_nav_card(view))


def render_reading_report(view: ReadingReportView) -> str:
    return render_card_plain_text(build_reading_report_card(view))


def render_inbox(view: InboxItemView) -> str:
    return render_card_plain_text(build_inbox_card(view))


def render_clip_receipt(view: ClipReceiptView) -> str:
    return render_card_plain_text(build_clip_receipt_card(view))


def render_help(view: HelpView) -> str:
    return render_card_plain_text(build_help_card(view))
