"""飞书 Card JSON 2.0 语义视图渲染器（消费 channels.protocol 语义视图 DTO）。"""

from __future__ import annotations

from typing import Any

from mica.channels.engine import VERDICT_LABELS
from mica.channels.protocol import (
    BriefingHeaderView,
    FeedNavView,
    HelpView,
    InboxItemView,
    ReadingReportView,
    SignalCardView,
)

CARD_VERDICT_LABELS: dict[str, str] = {
    "high_value": "🔥 高价值",
    "useful": "👌 有用",
    "known": "✓ 已知",
    "too_shallow": "📉 太浅",
    "irrelevant": "✕ 已过滤",
}

_REPORT_BODY_CAP = 20000  # 仅防异常超大正文撑爆卡片；正常精读由引擎分段，不会触及


def _clip(text: str, limit: int = 360) -> str:
    clean = (text or "").strip()
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)].rstrip() + "…"


def _clean_md(text: str) -> str:
    return (text or "").replace("\r", "").strip()


def _text_tag(content: str, color: str = "blue") -> dict[str, Any]:
    return {
        "tag": "text_tag",
        "text": {"tag": "plain_text", "content": _clip(content, 24)},
        "color": color,
    }


def _btn_callback(
    label: str,
    value: dict[str, Any],
    *,
    btn_type: str = "default",
    size: str = "small",
) -> dict[str, Any]:
    return {
        "tag": "button",
        "text": {"tag": "plain_text", "content": label},
        "type": btn_type,
        "size": size,
        "width": "fill",
        "behaviors": [{"type": "callback", "value": value}],
    }


def _btn_url(
    label: str,
    url: str,
    *,
    btn_type: str = "default",
    size: str = "small",
) -> dict[str, Any]:
    return {
        "tag": "button",
        "text": {"tag": "plain_text", "content": label},
        "type": btn_type,
        "size": size,
        "width": "fill",
        "behaviors": [{"type": "open_url", "default_url": url}],
    }


def _button_row(
    buttons: list[dict[str, Any]],
    *,
    weights: list[int] | None = None,
) -> dict[str, Any]:
    cols = [
        {
            "tag": "column",
            "width": "weighted",
            "weight": weights[idx] if weights and idx < len(weights) else 1,
            "vertical_align": "center",
            "elements": [btn],
        }
        for idx, btn in enumerate(buttons[:4])
    ]
    return {
        "tag": "column_set",
        "flex_mode": "none",
        "horizontal_spacing": "6px",
        "columns": cols,
    }


def _select_rating(cluster_id: str, verdict: str) -> dict[str, Any]:
    options: list[dict[str, Any]] = [
        {"text": {"tag": "plain_text", "content": "🔥 高价值"}, "value": "high_value"},
        {"text": {"tag": "plain_text", "content": "👌 有用"}, "value": "useful"},
        {"text": {"tag": "plain_text", "content": "✓ 已知"}, "value": "known"},
        {"text": {"tag": "plain_text", "content": "📉 太浅"}, "value": "too_shallow"},
        {"text": {"tag": "plain_text", "content": "✕ 过滤"}, "value": "irrelevant"},
    ]
    if verdict:
        options.append({"text": {"tag": "plain_text", "content": "↩ 撤销评价"}, "value": "__restore__"})
    comp: dict[str, Any] = {
        "tag": "select_static",
        "placeholder": {"tag": "plain_text", "content": "评价"},
        "width": "fill",
        "options": options,
        "behaviors": [
            {
                "type": "callback",
                "value": {"action": "rate", "cluster_id": cluster_id},
            }
        ],
    }
    if verdict:
        comp["initial_option"] = verdict
    return comp


def _notation(text: str) -> dict[str, Any]:
    return {"tag": "markdown", "content": text, "text_size": "notation"}


def _card_2(
    title: str,
    elements: list[dict[str, Any]],
    *,
    template: str = "blue",
    subtitle: str = "",
    tags: list[dict[str, Any]] | None = None,
    footer_note: str = "",
) -> dict[str, Any]:
    header: dict[str, Any] = {
        "template": template,
        "title": {"tag": "plain_text", "content": _clip(title, 80)},
    }
    if subtitle:
        header["subtitle"] = {"tag": "plain_text", "content": _clip(subtitle, 90)}
    if tags:
        header["text_tag_list"] = tags[:3]

    body_elements = list(elements)
    if footer_note:
        body_elements.append(_notation(footer_note))

    return {
        "schema": "2.0",
        "config": {"update_multi": True},
        "header": header,
        "body": {"elements": body_elements},
    }


def render_briefing_header(view: BriefingHeaderView) -> dict[str, Any]:
    synthesis = _clip(_clean_md(view.synthesis or "今日暂无跨源综述。"), 1800)
    domain_summary = " · ".join(f"{k} {v} 条" for k, v in view.domain_counts.items())
    blocks = [synthesis]
    if domain_summary:
        blocks.append(f"\n**领域分布**：{domain_summary}")

    elements: list[dict[str, Any]] = [
        {"tag": "markdown", "content": "\n".join(blocks)},
        {"tag": "hr"},
    ]

    btns = [
        _btn_callback(
            "仅看未审",
            {"action": "feed", "scope": "today", "domain": "", "unrated_only": True, "offset": 0},
            btn_type="primary_filled",
        ),
        _btn_callback("收件箱", {"action": "cmd", "cmd": "inbox"}),
    ]
    if view.remote_enabled and view.base_url:
        btns.append(_btn_url("打开 Mica", f"{view.base_url}/#today"))
    elements.append(_button_row(btns))

    subtitle = (
        f"扫描 {view.scanned_sources} 源 · "
        f"滤除 {view.noise_filtered_pct}% 噪音 · "
        f"精选 {view.distilled_count} 条"
    )
    tags = [_text_tag(f"今日新信号 {view.today_signal_count}", "wathet")]
    return _card_2(
        f"Mica 今日简报 · {view.day}",
        elements,
        template="wathet",
        subtitle=subtitle,
        tags=tags,
        footer_note="以下将下发精选信号卡，可直接点击评价、入库或触发 AI 精读。",
    )


def render_signal(view: SignalCardView) -> dict[str, Any]:
    subtitle_parts = [view.domain]
    if view.topic_branch:
        subtitle_parts.append(_clip(view.topic_branch, 36))
    if view.latest_day:
        subtitle_parts.append(view.latest_day)

    tags: list[dict[str, Any]] = [
        _text_tag(f"{view.score:.1f}分", "orange" if view.score >= 8.0 else "blue"),
        _text_tag(
            f"{'探索' if view.is_exploration else view.tier} · L{view.depth}",
            "purple" if view.is_exploration else "wathet",
        ),
    ]
    if view.kept:
        tags.append(_text_tag("已入库", "green"))
    elif view.user_verdict:
        label = CARD_VERDICT_LABELS.get(view.user_verdict) or VERDICT_LABELS.get(view.user_verdict, view.user_verdict)
        tags.append(_text_tag(label, "neutral" if view.user_verdict == "irrelevant" else "turquoise"))

    md_lines: list[str] = []
    meta_bits: list[str] = []
    if view.source_title:
        meta_bits.append(f"来源：{view.source_title}")
    if view.member_count > 1:
        meta_bits.append(f"共 {view.member_count} 源聚簇")
    if view.evidence_level == "primary":
        meta_bits.append("一手源")
    if meta_bits:
        md_lines.append(" · ".join(meta_bits))

    if view.core_claim:
        md_lines.append(f"**核心结论**：{_clip(view.core_claim, 360)}")
    if view.summary and view.summary != view.core_claim:
        md_lines.append(f"> {_clip(view.summary, 360)}")
    if view.metrics:
        md_lines.append(f"**关键数据**：{' ｜ '.join(view.metrics[:4])}")
    if view.core_result:
        md_lines.append(f"**实证结果**：{_clip(view.core_result, 240)}")
    if view.why_you:
        md_lines.append(f"**推给你原因**：{_clip(view.why_you, 200)}")
    if view.matched_probes:
        md_lines.append(f"**命中探针**：{', '.join(view.matched_probes[:3])}")
    if view.conflict_summary:
        md_lines.append(f"**⚠️ 智库冲突**：{_clip(view.conflict_summary, 160)}")

    cid = view.cluster_id
    verdict = view.user_verdict
    controls: list[dict[str, Any]] = [
        _select_rating(cid, verdict),
        _btn_callback(
            "已入库" if view.kept else "入库",
            {"action": "keep", "cluster_id": cid},
            btn_type="default" if view.kept else "primary_filled",
        ),
        _btn_callback(
            "精读",
            {"action": "read", "cluster_id": cid, "candidate_id": view.candidate_id},
        ),
    ]
    weights = [3, 2, 2]
    if view.source_url.startswith(("http://", "https://")):
        controls.append(_btn_url("原文", view.source_url))
        weights.append(2)

    elements: list[dict[str, Any]] = [
        {"tag": "markdown", "content": "\n\n".join(md_lines) or "（暂无摘要）"},
        {"tag": "hr"},
        _button_row(controls, weights=weights),
    ]

    footer_note = "长按引用本卡片直接回复即可向 AI 追问"
    if view.remote_enabled and view.base_url:
        footer_note += f" · [在 Mica 打开]({view.base_url}/#discover)"

    template = (
        "grey"
        if verdict == "irrelevant"
        else ("green" if view.kept else ("orange" if view.tier == "T0" else "blue"))
    )
    prefix = f"[{view.slot}] " if view.slot else ""
    return _card_2(
        f"{prefix}{view.title}",
        elements,
        template=template,
        subtitle=" · ".join(subtitle_parts),
        tags=tags,
        footer_note=footer_note,
    )


def render_feed_nav(view: FeedNavView) -> dict[str, Any]:
    start = view.offset + 1 if view.shown else 0
    end = view.offset + view.shown
    has_next = end < view.total
    scope_label = "今日简报" if view.scope == "today" else "信息流雷达"
    filter_bits = [f"领域：{view.domain or '全部'}", "仅未评价" if view.unrated_only else "含已评价"]

    content = (
        f"**{scope_label}** · 当前展示第 **{start}–{end}** 条（共 **{view.total}** 条）\n"
        f"筛选条件：{' · '.join(filter_bits)}"
    )

    row1: list[dict[str, Any]] = []
    if has_next:
        row1.append(
            _btn_callback(
                f"下 {min(view.total - end, max(1, view.shown))} 条",
                {
                    "action": "feed",
                    "scope": view.scope,
                    "domain": view.domain,
                    "unrated_only": view.unrated_only,
                    "offset": end,
                },
                btn_type="primary_filled",
            )
        )
    row1.append(
        _btn_callback(
            "看全部" if view.unrated_only else "仅未审",
            {
                "action": "feed",
                "scope": view.scope,
                "domain": view.domain,
                "unrated_only": not view.unrated_only,
                "offset": 0,
            },
        )
    )
    row1.append(_btn_callback("今日简报", {"action": "cmd", "cmd": "today"}))

    elements: list[dict[str, Any]] = [
        {"tag": "markdown", "content": content},
        {"tag": "hr"},
        _button_row(row1),
    ]

    domain_btns: list[dict[str, Any]] = []
    for d in view.domains[:2]:
        domain_btns.append(
            _btn_callback(
                _clip(d, 6),
                {
                    "action": "feed",
                    "scope": "radar",
                    "domain": d,
                    "unrated_only": view.unrated_only,
                    "offset": 0,
                },
                btn_type="primary_filled" if view.domain == d else "default",
            )
        )
    if view.domain or view.domains:
        domain_btns.append(
            _btn_callback(
                "全部领域",
                {
                    "action": "feed",
                    "scope": "radar",
                    "domain": "",
                    "unrated_only": view.unrated_only,
                    "offset": 0,
                },
                btn_type="primary_filled" if not view.domain else "default",
            )
        )
    if domain_btns:
        elements.append(_button_row(domain_btns))

    footer_note = f"[在 Mica 网页打开]({view.base_url}/#discover)" if (view.remote_enabled and view.base_url) else ""
    return _card_2("信息流导航", elements, template="indigo", footer_note=footer_note)


def render_reading_report(view: ReadingReportView) -> dict[str, Any]:
    multi = view.parts_total > 1
    part = view.part if multi else 1
    is_last = not multi or part >= view.parts_total

    # 正文由引擎按小节分段（见 engine._split_report），这里的上限只是异常输入的兜底
    body_text = _clean_md(view.markdown).strip()[:_REPORT_BODY_CAP] or "（暂无精读内容）"
    elements: list[dict[str, Any]] = [{"tag": "markdown", "content": body_text}]

    btns: list[dict[str, Any]] = []
    if is_last:
        if view.source_url.startswith(("http://", "https://")):
            btns.append(_btn_url("🔗 查看原文", view.source_url, btn_type="primary_filled"))
        if view.remote_enabled and view.base_url:
            btns.append(_btn_url("🖥️ 在 Mica 伴读", f"{view.base_url}/#discover"))
    if btns:
        elements.append({"tag": "hr"})
        elements.append(_button_row(btns))

    title = f"📖 AI 精读 · {view.title}"
    if multi:
        # 分段标记放在标题前部，避免被标题长度截掉
        title = f"📖 AI 精读（{part}/{view.parts_total}）· {view.title}"
    return _card_2(
        title,
        elements,
        template="green",
        subtitle=view.domain or "公开信息流",
        footer_note=(
            "长按引用本精读卡片直接回复问题，可继续基于原文单篇追问。"
            if is_last
            else "内容未完，接下一条消息。"
        ),
    )


def render_inbox(view: InboxItemView) -> dict[str, Any]:
    if view.restricted:
        content = (
            f"**[{view.risk}] 受限本地待审事项**\n"
            f"类别：`{view.category}`\n\n"
            "涉及本机私有资料或智库内部产物，依据 P01 隐私红线已脱敏，请在 Mica 工作区查看并处置。"
        )
        btns = (
            [_btn_url("🖥️ 前往 Mica 处理", f"{view.base_url}/#inbox", btn_type="primary_filled")]
            if (view.remote_enabled and view.base_url)
            else []
        )
        tpl = "orange" if view.risk == "HIGH" else "grey"
    else:
        prefix = f"[{view.slot}] " if view.slot else ""
        content = (
            f"**[{view.risk}] {prefix}{_clip(view.title, 120)}**\n"
            f"**待决策**：{_clip(view.what_to_decide, 220)}\n"
            f"**原因**：{_clip(view.why_you, 180)}"
        )
        if view.snoozed:
            content += "\n\n_状态：已延后 24 小时提醒_"
        btns = []
        if not view.snoozed:
            btns.append(_btn_callback("⏰ 延后 24 小时", {"action": "snooze", "item_ref": view.item_ref}))
        if view.remote_enabled and view.base_url:
            btns.append(_btn_url("🖥️ 在 Mica 处理", f"{view.base_url}/#inbox"))
        tpl = "grey" if view.snoozed else "blue"

    elements: list[dict[str, Any]] = [{"tag": "markdown", "content": content}]
    if btns:
        elements.append({"tag": "hr"})
        elements.append(_button_row(btns))
    elif view.restricted:
        elements.append(_notation("当前未启用远程网页直连，请在电脑端打开 Mica 查看详情。"))

    return _card_2("Mica 待审收件箱", elements, template=tpl)


def render_help(view: HelpView) -> dict[str, Any]:
    remote_line = (
        f"- **手机网页直连（A2 EasyTier）**：`{view.base_url}`（状态：`{view.remote_state}`）"
        if view.remote_enabled
        else "- **手机网页直连（A2 EasyTier）**：未启用（可先在设置页配置虚拟网卡 IP 与允许网段）"
    )
    text = "\n".join(
        [
            "**私聊指令与自然语言**：",
            "- `今日简报` / `今天有什么信息` — 下发综述 + 精选信号卡",
            "- `信息流` / `看未审的` / `交换芯片信息流` — 分页浏览并筛选",
            "- `待审` / `收件箱` — 查看待决策事项（P01 脱敏）",
            "- `网址` / `链接` — 获取当前手机访问地址",
            "- `查看配置` / `打开或重启远程访问` / `每日简报改到 09:00` — 对话配置 Mica 运行参数",
            "- `体检` / `查看模型` / `切换模型` / `重启电脑`（60秒验证码确认）— 手机轻运维",
            "- **引用卡片回复** — 对信号卡或精读卡直接追问单篇细节",
            "- **直接提问** — 基于公开智库有据问答",
            "",
            remote_line,
        ]
    )
    btns = [
        _btn_callback("今日简报", {"action": "cmd", "cmd": "today"}, btn_type="primary_filled"),
        _btn_callback("未审信号", {"action": "feed", "scope": "radar", "domain": "", "unrated_only": True, "offset": 0}),
    ]
    if view.remote_enabled and view.base_url:
        btns.append(_btn_url("打开 Mica", view.base_url))

    return _card_2(
        f"{view.channel_name} · Mica 飞书助手",
        [
            {"tag": "markdown", "content": text},
            {"tag": "hr"},
            _button_row(btns),
        ],
        template="wathet",
    )
