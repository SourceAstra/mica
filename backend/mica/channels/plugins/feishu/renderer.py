"""飞书 Card JSON 2.0 渲染适配器（消费 channels.cards 统一 CardDoc IR）。"""

from __future__ import annotations

from typing import Any

from mica.channels.cards import (
    CARD_VERDICT_LABELS,
    CardButton,
    CardDoc,
    CardListRow,
    CardSelect,
    CardTag,
    build_briefing_header_card,
    build_clip_receipt_card,
    build_feed_nav_card,
    build_help_card,
    build_inbox_card,
    build_reading_report_card,
    build_signal_card,
    clip_text,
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
    "CARD_VERDICT_LABELS",
    "render_card",
    "render_briefing_header",
    "render_signal",
    "render_feed_nav",
    "render_reading_report",
    "render_inbox",
    "render_clip_receipt",
    "render_help",
]

_TONE_TO_COLOR: dict[str, str] = {
    "info": "blue",
    "accent": "wathet",
    "warning": "orange",
    "success": "green",
    "purple": "purple",
    "muted": "grey",
    "teal": "turquoise",
    "indigo": "indigo",
}

_TAG_TONE_TO_COLOR: dict[str, str] = {
    **_TONE_TO_COLOR,
    "muted": "neutral",
}


def _render_tag(tag: CardTag) -> dict[str, Any]:
    return {
        "tag": "text_tag",
        "text": {"tag": "plain_text", "content": clip_text(tag.text, 24)},
        "color": _TAG_TONE_TO_COLOR.get(tag.tone, "blue"),
    }


def _render_button(btn: CardButton) -> dict[str, Any]:
    btn_type = "primary_filled" if btn.solid else ("primary" if btn.primary else "default")
    behavior: dict[str, Any] = (
        {"type": "open_url", "default_url": btn.url}
        if btn.url
        else {"type": "callback", "value": btn.action or {}}
    )
    return {
        "tag": "button",
        "text": {"tag": "plain_text", "content": btn.label},
        "type": btn_type,
        "size": "small",
        "width": "fill",
        "behaviors": [behavior],
    }


def _render_select(sel: CardSelect) -> dict[str, Any]:
    # 回调里 action.value 取 behaviors 的 value，action.option 取所选选项的 value
    comp: dict[str, Any] = {
        "tag": "select_static",
        "placeholder": {"tag": "plain_text", "content": sel.placeholder},
        "width": "fill",
        "options": [{"text": {"tag": "plain_text", "content": label}, "value": value} for value, label in sel.options],
        "behaviors": [{"type": "callback", "value": sel.action}],
    }
    if sel.initial:
        comp["initial_option"] = sel.initial
    return comp


def _column_row(components: list[dict[str, Any]], *, weights: list[int] | None = None) -> dict[str, Any]:
    return {
        "tag": "column_set",
        "flex_mode": "none",
        "horizontal_spacing": "6px",
        "columns": [
            {
                "tag": "column",
                "width": "weighted",
                "weight": weights[idx] if weights and idx < len(weights) else 1,
                "vertical_align": "center",
                "elements": [comp],
            }
            for idx, comp in enumerate(components[:4])
        ],
    }


def _render_list_row(row: CardListRow) -> dict[str, Any]:
    comps: list[dict[str, Any]] = [
        {"tag": "div", "text": {"tag": "plain_text", "content": f"{row.title}\n{row.subtitle}"}}
    ]
    weights = [4]
    if row.button is not None:
        comps.append(_render_button(row.button))
        weights.append(1)
    return _column_row(comps, weights=weights)


def render_card(doc: CardDoc) -> dict[str, Any]:
    """将平台无关 CardDoc 映射为飞书 Card JSON 2.0 载荷。"""
    header: dict[str, Any] = {
        "template": _TONE_TO_COLOR.get(doc.tone, "blue"),
        "title": {"tag": "plain_text", "content": clip_text(doc.title, 80)},
    }
    if doc.subtitle:
        header["subtitle"] = {"tag": "plain_text", "content": clip_text(doc.subtitle, 90)}
    if doc.tags:
        header["text_tag_list"] = [_render_tag(t) for t in doc.tags[:3]]

    elements: list[dict[str, Any]] = [{"tag": "markdown", "content": doc.markdown or "（暂无内容）"}]
    elements.extend(_render_list_row(row) for row in doc.rows)
    elements.extend({"tag": "markdown", "content": note, "text_size": "notation"} for note in doc.notes if note)
    if doc.button_rows:
        elements.append({"tag": "hr"})
        for row_btns in doc.button_rows:
            if row_btns:
                elements.append(_column_row(
                    [_render_button(b) if isinstance(b, CardButton) else _render_select(b) for b in row_btns],
                    weights=[3 if isinstance(b, CardSelect) else 2 for b in row_btns],
                ))
    if doc.footer:
        elements.append({"tag": "markdown", "content": doc.footer, "text_size": "notation"})

    return {
        "schema": "2.0",
        "config": {"update_multi": True},
        "header": header,
        "body": {"elements": elements},
    }


def render_briefing_header(view: BriefingHeaderView) -> dict[str, Any]:
    return render_card(build_briefing_header_card(view))


def render_signal(view: SignalCardView) -> dict[str, Any]:
    return render_card(build_signal_card(view))


def render_feed_nav(view: FeedNavView) -> dict[str, Any]:
    return render_card(build_feed_nav_card(view))


def render_reading_report(view: ReadingReportView) -> dict[str, Any]:
    return render_card(build_reading_report_card(view))


def render_inbox(view: InboxItemView) -> dict[str, Any]:
    return render_card(build_inbox_card(view))


def render_clip_receipt(view: ClipReceiptView) -> dict[str, Any]:
    return render_card(build_clip_receipt_card(view))


def render_help(view: HelpView) -> dict[str, Any]:
    return render_card(build_help_card(view))
