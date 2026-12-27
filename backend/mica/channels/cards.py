"""平台无关卡片中间表示（CardDoc IR）、通用文本/Markdown 渲染与紧凑动作编解码。"""

from __future__ import annotations

from dataclasses import dataclass
import base64
import re
from typing import Any

from mica.config import runtime_config
from mica.channels.engine import VERDICT_LABELS
from mica.channels.protocol import (
    BriefingHeaderView,
    ClipReceiptView,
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
    "irrelevant": "✕ 没用",
}
# 信号卡评价档位与桌面端反馈条同一套词
CARD_RATING_LABELS: dict[str, str] = {"high_value": "高价值", "useful": "有用", "irrelevant": "没用"}

_FENCE_RE = re.compile(r"```[^\n]*\n?([\s\S]*?)```")
_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]*)\)")


@dataclass(frozen=True, slots=True)
class CardTag:
    text: str
    tone: str = "info"  # info | accent | warning | success | purple | muted | teal


@dataclass(frozen=True, slots=True)
class CardButton:
    label: str
    action: dict[str, Any] | None = None
    url: str = ""
    primary: bool = False
    solid: bool = False


@dataclass(frozen=True, slots=True)
class CardSelect:
    """单选下拉：选项值即回调值；没有下拉能力（或选中不回调）的通道退回 fallback 这组按钮。"""
    placeholder: str
    action: dict[str, Any]
    options: tuple[tuple[str, str], ...] = ()  # (回调值, 文案)
    initial: str = ""
    fallback: tuple[CardButton, ...] = ()


@dataclass(frozen=True, slots=True)
class CardListRow:
    title: str
    subtitle: str
    button: CardButton | None = None


@dataclass(frozen=True, slots=True)
class CardDoc:
    title: str
    markdown: str
    subtitle: str = ""
    tone: str = "info"  # info | accent | warning | success | purple | muted | teal
    tags: tuple[CardTag, ...] = ()
    rows: tuple[CardListRow, ...] = ()
    # 每行一排控件，下拉与按钮可混排
    button_rows: tuple[tuple[CardButton | CardSelect, ...], ...] = ()
    notes: tuple[str, ...] = ()
    footer: str = ""
    # 非交互卡片通道（纯文本 / Markdown）专用提示字段
    text_title: str = ""
    text_meta: str = ""
    text_footer: str = ""
    slot_hint: str = ""
    hide_header_in_text: bool = False


def clip_text(text: str, limit: int = 360) -> str:
    clean = (text or "").strip()
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)].rstrip() + "…"


def clean_md(text: str) -> str:
    return (text or "").replace("\r", "").strip()


def markdown_to_plain_text(text: str) -> str:
    clean = (text or "").replace("\r", "")
    clean = _FENCE_RE.sub(lambda m: m.group(1).strip(), clean)
    clean = _IMG_RE.sub("", clean)
    clean = _LINK_RE.sub(r"\1 (\2)", clean)
    clean = re.sub(r"(?m)^#{1,6}\s+", "", clean)
    clean = re.sub(r"\*\*([^*]+)\*\*", r"\1", clean)
    clean = re.sub(r"`([^`]+)`", r"\1", clean)
    clean = re.sub(r"(?m)^\|[ \t:|-]+\|[ \t]*$", "", clean)
    clean = re.sub(r"(?m)^\|(.+)\|[ \t]*$", lambda m: " · ".join(c.strip() for c in m.group(1).split("|")), clean)
    clean = re.sub(r"(?m)^>\s?", "", clean)
    clean = re.sub(r"\n{3,}", "\n\n", clean)
    return clean.strip()


# ---------------------------------------------------------------------------
# 7 个语义视图 → CardDoc IR（全平台单一文案与按钮状态源）
# ---------------------------------------------------------------------------


def build_briefing_header_card(view: BriefingHeaderView) -> CardDoc:
    synthesis = clip_text(clean_md(view.synthesis or "今日暂无跨源综述。"), 1800)
    domain_summary = " · ".join(f"{k} {v} 条" for k, v in view.domain_counts.items())
    blocks = [synthesis]
    if domain_summary:
        blocks.append(f"\n**领域分布**：{domain_summary}")
    if view.sleep_note:
        blocks.append(f"\n🌙 {clip_text(view.sleep_note, 180)}")

    subtitle = (
        f"扫描 {view.scanned_sources} 源 · "
        f"滤除 {view.noise_filtered_pct}% 噪音 · "
        f"精选 {view.distilled_count} 条"
    )
    btns = (
        CardButton(
            "仅看未审",
            action={"action": "feed", "scope": "today", "domain": "", "unrated_only": True, "offset": 0},
            solid=True,
        ),
        CardButton("收件箱", action={"action": "cmd", "cmd": "inbox"}),
    )
    return CardDoc(
        title=f"Mica 今日简报 · {view.day}",
        subtitle=subtitle,
        tone="accent",
        tags=(CardTag(f"今日新信号 {view.today_signal_count}", "accent"),),
        markdown="\n".join(blocks),
        button_rows=(btns,),
        footer="以下将下发精选信号卡，可直接筛选高价值、入库或获取公开 PDF。",
        text_title=f"📰 Mica 今日简报 · {view.day}",
        text_meta=f"{subtitle} · 今日新信号 {view.today_signal_count}",
    )


def build_signal_card(view: SignalCardView) -> CardDoc:
    subtitle_parts = [view.domain]
    if view.topic_branch:
        subtitle_parts.append(clip_text(view.topic_branch, 36))
    if view.latest_day:
        subtitle_parts.append(view.latest_day)

    tags: list[CardTag] = [
        CardTag(f"{view.score:.1f}分", "warning" if view.score >= 8.0 else "info"),
        CardTag(
            f"{'探索' if view.is_exploration else view.tier} · L{view.depth}",
            "purple" if view.is_exploration else "accent",
        ),
    ]
    if view.kept:
        tags.append(CardTag("已入库", "success"))
    elif view.user_verdict:
        label = CARD_VERDICT_LABELS.get(view.user_verdict) or VERDICT_LABELS.get(view.user_verdict, view.user_verdict)
        tags.append(CardTag(label, "muted" if view.user_verdict == "irrelevant" else "teal"))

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
        md_lines.append(f"**核心结论**：{clip_text(view.core_claim, 360)}")
    elif view.summary:
        md_lines.append(f"> {clip_text(view.summary, 360)}")
    else:
        md_lines.append("（暂无摘要）")
    if view.why_you:
        md_lines.append(f"**推给你原因**：{clip_text(view.why_you, 200)}")
    if view.matched_probes:
        md_lines.append(f"**命中探针**：{', '.join(view.matched_probes[:3])}")
    if view.conflict_summary:
        md_lines.append(f"**⚠️ 智库冲突**：{clip_text(view.conflict_summary, 160)}")
    if view.source_url.startswith(("http://", "https://")):
        md_lines.append(f"🔗 [查看原文]({view.source_url})")

    cid = view.cluster_id
    verdict = view.user_verdict
    options = [(key, label) for key, label in CARD_RATING_LABELS.items()]
    if verdict:
        options.append(("__restore__", "撤销评价"))
    rating = CardSelect(
        placeholder="评价这条信号",
        action={"action": "rate", "cluster_id": cid},
        options=tuple(options),
        initial=verdict if verdict in CARD_RATING_LABELS else "",
        fallback=tuple(
            CardButton(
                f"✓ {label}" if verdict == key else label,
                action={"action": "restore" if verdict == key else "feedback", "cluster_id": cid, "verdict": key},
                primary=verdict == key,
            )
            for key, label in CARD_RATING_LABELS.items()
        ),
    )
    actions: list[CardButton] = [
        CardButton(
            "已入库" if view.kept else "入库",
            action={"action": "keep", "cluster_id": cid},
            solid=not (view.kept or view.has_pdf),
        )
    ]
    if view.has_pdf:
        actions.append(
            CardButton(
                "发 PDF",
                action={"action": "send_pdf", "cluster_id": cid, "candidate_id": view.candidate_id},
                solid=True,
            )
        )
    if view.can_read:
        actions.append(
            CardButton(
                "精读",
                action={"action": "read", "cluster_id": cid, "candidate_id": view.candidate_id},
            )
        )

    slot_hint = ""
    if view.slot:
        ops = [*CARD_RATING_LABELS.values(), "入库"]
        if view.can_read:
            ops.append("精读")
        if view.llm_enabled:
            ops.append("追问问题")
        slot_hint = f"操作：回复「{view.slot} {' / '.join(ops)}」"

    tone = (
        "muted"
        if verdict == "irrelevant"
        else ("success" if view.kept else ("warning" if view.tier == "T0" else "info"))
    )
    prefix = f"[{view.slot}] " if view.slot else ""
    tier_tag = "探索" if view.is_exploration else view.tier
    status_bit = ""
    if view.kept:
        status_bit = " · 已入库"
    elif verdict:
        status_bit = f" · {VERDICT_LABELS.get(verdict, verdict)}"
    return CardDoc(
        title=f"{prefix}{view.title}",
        subtitle=" · ".join(subtitle_parts),
        tone=tone,
        tags=tuple(tags),
        markdown="\n\n".join(md_lines),
        button_rows=((rating, *actions),),
        footer="长按引用本卡片直接回复即可向 AI 追问" if view.llm_enabled else "",
        text_meta=f"评分 {view.score:.1f} | {view.domain} | {tier_tag}·L{view.depth}{status_bit}",
        slot_hint=slot_hint,
    )


def build_feed_nav_card(view: FeedNavView) -> CardDoc:
    start = view.offset + 1 if view.shown else 0
    end = view.offset + view.shown
    has_next = end < view.total
    scope_label = "今日简报" if view.scope == "today" else "信息流雷达"
    filter_bits = [f"领域：{view.domain or '全部'}", "仅未评价" if view.unrated_only else "含已评价"]

    content = (
        f"**{scope_label}** · 当前展示第 **{start}–{end}** 条（共 **{view.total}** 条）\n"
        f"筛选条件：{' · '.join(filter_bits)}"
    )
    if view.signals is not None:
        content = (
            f"本页 **{len(view.signals)}** 条，共 {view.total} 条 · {' · '.join(filter_bits)}"
            if view.signals
            else "当前筛选条件下暂无可查看的信号。"
        )
        if view.briefing and view.scope == "radar":
            content = f"今日暂无精选，已切换到近期信号。\n\n{content}"

    row1: list[CardButton] = []
    if has_next:
        row1.append(
            CardButton(
                f"下 {min(view.total - end, max(1, view.shown))} 条",
                action={
                    "action": "feed",
                    "scope": view.scope,
                    "domain": view.domain,
                    "unrated_only": view.unrated_only,
                    "offset": end,
                },
                solid=True,
            )
        )
    row1.append(
        CardButton(
            "看全部" if view.unrated_only else "仅未审",
            action={
                "action": "feed",
                "scope": view.scope,
                "domain": view.domain,
                "unrated_only": not view.unrated_only,
                "offset": 0,
            },
        )
    )
    if view.briefing:
        row1.append(CardButton("收件箱", action={"action": "cmd", "cmd": "inbox"}))
    else:
        row1.append(CardButton("今日简报", action={"action": "cmd", "cmd": "today"}))

    button_rows: list[tuple[CardButton, ...]] = [tuple(row1)]
    domain_btns: list[CardButton] = [
        CardButton(
            clip_text(d, 6),
            action={
                "action": "feed",
                "scope": "radar",
                "domain": d,
                "unrated_only": view.unrated_only,
                "offset": 0,
            },
            solid=view.domain == d,
        )
        for d in view.domains[:2]
    ]
    if view.domain or view.domains:
        domain_btns.append(
            CardButton(
                "全部领域",
                action={
                    "action": "feed",
                    "scope": "radar",
                    "domain": "",
                    "unrated_only": view.unrated_only,
                    "offset": 0,
                },
                solid=not view.domain,
            )
        )
    if domain_btns:
        button_rows.append(tuple(domain_btns))

    rows = tuple(
        CardListRow(
            title=f"[{sig.slot}] {clip_text(sig.title, 120)}",
            subtitle=f"{sig.score:.1f} 分 · {clip_text(sig.domain, 30)}",
            button=CardButton("详情", action={"action": "signal_detail", "cluster_id": sig.cluster_id}),
        )
        for sig in (view.signals or ())
    )
    notes = (
        tuple(
            clip_text(note, 180)
            for note in (view.briefing.synthesis, view.briefing.sleep_note)
            if note
        )
        if view.briefing
        else ()
    )

    cmds: list[str] = []
    if has_next:
        cmds.append("「下一批」")
    cmds.append("「全部」" if view.unrated_only else "「仅未审」")
    cmds.append("「今日简报」")
    if view.domains:
        cmds.append(f"或发送领域关键词如「{view.domains[0]} 信息流」")

    return CardDoc(
        title="今日简报 · 信息流导航" if view.briefing else "信息流导航",
        subtitle=view.briefing.day if view.briefing else "",
        tone="indigo",
        markdown=content,
        rows=rows,
        notes=notes,
        button_rows=tuple(button_rows),
        text_title=f"📌 {scope_label}（第 {start}–{end} 条 / 共 {view.total} 条）",
        slot_hint="快捷指令：" + " · ".join(cmds),
    )


def build_reading_report_card(view: ReadingReportView) -> CardDoc:
    multi = view.parts_total > 1
    part = view.part if multi else 1
    is_last = not multi or part >= view.parts_total

    body_text = clean_md(view.markdown)[:int(runtime_config.get("channels", "report_body_cap"))] or "（暂无精读内容）"
    has_url = view.source_url.startswith(("http://", "https://"))
    button_rows = (
        ((CardButton("🔗 查看原文", url=view.source_url, solid=True),),)
        if (is_last and has_url)
        else ()
    )

    title = (
        f"📖 AI 精读（{part}/{view.parts_total}）· {view.title}"
        if multi
        else f"📖 AI 精读 · {view.title}"
    )
    footer = (
        ("长按引用本精读卡片直接回复问题，可继续基于原文单篇追问。" if view.llm_enabled else "")
        if is_last
        else "内容未完，接下一条消息。"
    )
    text_footer = ""
    if multi and part < view.parts_total:
        text_footer = "（内容未完，接下一条）"
    elif view.slot and view.llm_enabled:
        text_footer = f"可继续回复「{view.slot} 你的问题」基于本文追问。"

    return CardDoc(
        title=title,
        subtitle=view.domain or "公开信息流",
        tone="success",
        markdown=body_text,
        button_rows=button_rows,
        footer=footer,
        text_title=f"📖 AI 精读 · {view.title}",
        text_meta=f"原文：{view.source_url}" if (part <= 1 and has_url) else "",
        text_footer=text_footer,
        hide_header_in_text=part > 1,
    )


def build_inbox_card(view: InboxItemView) -> CardDoc:
    btns: list[CardButton] = []
    prefix = f"[{view.slot}] " if view.slot else ""
    slot_hint = ""
    if view.restricted:
        content = (
            f"**{prefix}[{view.risk}] 受限本地待审事项**\n"
            f"类别：`{view.category}`\n\n"
            "涉及本机私有资料或智库内部产物，依据 P01 隐私红线已脱敏，请在电脑端打开 Mica 处理。"
        )
        tone = "warning" if view.risk == "HIGH" else "muted"
    else:
        content = (
            f"**[{view.risk}] {prefix}{clip_text(view.title, 120)}**\n"
            f"**待决策**：{clip_text(view.what_to_decide, 220)}\n"
            f"**原因**：{clip_text(view.why_you, 180)}"
        )
        if view.snoozed:
            content += "\n\n_状态：已延后 24 小时提醒_"
        else:
            btns.append(CardButton("⏰ 延后 24 小时", action={"action": "snooze", "item_ref": view.item_ref}))
            if view.slot:
                slot_hint = f"操作：回复「{view.slot} 延后」暂缓 24 小时"
        tone = "muted" if view.snoozed else "info"

    return CardDoc(
        title="Mica 待审收件箱",
        tone=tone,
        markdown=content,
        button_rows=(tuple(btns),) if btns else (),
        slot_hint=slot_hint,
    )


def build_clip_receipt_card(view: ClipReceiptView) -> CardDoc:
    lines = [view.detail]
    if view.url:
        lines.append(f"🔗 {clip_text(view.url, 180)}")
    if view.note:
        lines.append(f"> {clip_text(view.note, 220)}")

    btns: list[CardButton] = []
    if view.has_pdf and view.candidate_id:
        btns.append(
            CardButton(
                "把 PDF 发我手机",
                action={"action": "send_pdf", "cluster_id": "", "candidate_id": view.candidate_id},
                solid=True,
            )
        )
    if view.can_read and view.candidate_id:
        btns.append(
            CardButton(
                "精读",
                action={"action": "read", "cluster_id": "", "candidate_id": view.candidate_id},
            )
        )
    if view.clip_id or view.candidate_id:
        btns.append(
            CardButton(
                "撤回",
                action={"action": "undo_clip", "clip_id": view.clip_id, "candidate_id": view.candidate_id},
            )
        )

    return CardDoc(
        title=f"手机投喂 · {clip_text(view.title, 48)}",
        tone="success" if view.kind in ("feed", "pdf") else "info",
        markdown="\n\n".join(lines),
        button_rows=(tuple(btns),) if btns else (),
    )


def build_updated_card(view: Any) -> CardDoc | None:
    """将 ActionResult.updated_view 统一转换为可原地刷新的 CardDoc。"""
    if isinstance(view, SignalCardView):
        return build_signal_card(view)
    if isinstance(view, InboxItemView):
        return build_inbox_card(view)
    return None


def build_help_card(view: HelpView) -> CardDoc:
    if view.interactive_cards:
        lines = [
            "**高频动作（0-Token 直达）**：",
            "- `今日简报` / `信息流` / `仅未审` — 浏览并筛选高价值信号",
            "- **直接发链接或文件** — 网页、公开 PDF、公众号与文档附件均 0 Token 存入电脑「待办」收件箱（文件默认仅留本地）",
            "- `待审` / `收件箱` — 查看待决策事项（P01 脱敏）",
            "- `体检` / `查看模型` / `切换模型` / `重启电脑`（60秒确认）— 零 Token 远程运维",
        ]
        if view.llm_enabled:
            lines.extend(
                [
                    "- **引用卡片回复** — 对信号卡或精读卡直接追问单篇细节",
                    "- **直接提问** — 基于公开智库有据问答",
                ]
            )
        else:
            lines.append("- **直接发关键词** — 0 Token 检索本地公开库（开启内置大模型后可自由问答）")
        btns = (
            CardButton("今日简报", action={"action": "cmd", "cmd": "today"}, solid=True),
            CardButton(
                "未审信号",
                action={"action": "feed", "scope": "radar", "domain": "", "unrated_only": True, "offset": 0},
            ),
        )
        return CardDoc(
            title=f"{view.channel_name} · Mica 助手",
            tone="accent",
            markdown="\n".join(lines),
            button_rows=(btns,),
        )

    lines = [
        "常用操作（0-Token 直达）：",
        "• 直接发网页 / PDF / 公众号链接 — 0 Token 存入电脑「待办」收件箱（暂不支持原生文件附件）",
        "• 「今日简报」/「信息流」/「未审」/「下一批」— 浏览与筛选信号",
        "• 「1 高价值」「1 有用」「1 没用」「1 入库」「1 原文」— 按编号快速处理对应信号",
        "• 「待审」— 查看收件箱待决策事项（严格执行 P01 隐私脱敏）",
    ]
    if view.llm_enabled:
        lines.extend(
            [
                "• 「1 精读」/「1 你的问题」— 获取伴读报告或单篇追问",
                "• 直接输入问题 — 基于公开智库有据问答",
            ]
        )
    else:
        lines.append("• 直接发关键词 — 0 Token 检索本地公开库（开启内置大模型后可自由问答）")
    return CardDoc(
        title=f"👋 {view.channel_name} · Mica 个人知识助手",
        tone="accent",
        markdown="\n".join(lines),
    )


# ---------------------------------------------------------------------------
# 通用纯文本 & Markdown 渲染器（微信 / 钉钉 / 任意非卡片通道直接复用）
# ---------------------------------------------------------------------------


def render_card_plain_text(card: CardDoc) -> str:
    lines: list[str] = []
    if not card.hide_header_in_text:
        header = card.text_title or card.title
        if header:
            lines.append(header)
        if card.text_meta:
            lines.append(card.text_meta)
        elif card.subtitle:
            lines.append(card.subtitle)
        if lines:
            lines.append("")

    body = markdown_to_plain_text(card.markdown)
    if body:
        lines.append(body)

    if card.rows:
        lines.append("")
        for row in card.rows:
            lines.append(f"{row.title}（{row.subtitle}）")

    for note in card.notes:
        clean_note = markdown_to_plain_text(note)
        if clean_note:
            lines.append(clean_note)

    if card.slot_hint:
        lines.append(card.slot_hint)
    if card.text_footer:
        lines.append("")
        lines.append(card.text_footer)
    return "\n".join(lines).strip()


def render_card_markdown(card: CardDoc) -> str:
    lines: list[str] = []
    if not card.hide_header_in_text:
        header = card.text_title or card.title
        if header:
            lines.append(f"### {header}")
        meta = card.text_meta or card.subtitle
        if meta:
            lines.append(f"> {meta}")
        if lines:
            lines.append("")

    body = clean_md(card.markdown)
    if body:
        lines.append(body)

    if card.rows:
        lines.append("")
        for row in card.rows:
            lines.append(f"- **{row.title}**（{row.subtitle}）")

    for note in card.notes:
        if note.strip():
            lines.append(f"\n> {note.strip()}")

    if card.slot_hint:
        lines.append(f"\n{card.slot_hint}")
    if card.text_footer:
        lines.append(f"\n{card.text_footer}")
    return "\n".join(lines).strip()


# ---------------------------------------------------------------------------
# 紧凑按钮回调编解码（单一声明表，供企微 template_card key / Telegram callback_data 共用）
# ---------------------------------------------------------------------------

_ACTION_SPECS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("feedback", "fb", ("cluster_id", "verdict")),
    ("restore", "rs", ("cluster_id", "verdict")),
    ("keep", "kp", ("cluster_id",)),
    ("send_pdf", "pdf", ("cluster_id", "candidate_id")),
    ("read", "rd", ("cluster_id", "candidate_id")),
    ("signal_detail", "dt", ("cluster_id",)),
    ("snooze", "sn", ("item_ref",)),
    ("undo_clip", "uc", ("clip_id", "candidate_id")),
    ("cmd", "cm", ("cmd",)),
    ("feed", "fd", ("scope", "domain", "unrated_only", "offset")),
)
_ACT_TO_SPEC = {act: (code, fields) for act, code, fields in _ACTION_SPECS}
_CODE_TO_SPEC = {code: (act, fields) for act, code, fields in _ACTION_SPECS}
_HEX32_RE = re.compile(r"[0-9a-f]{32}")


def _pack_field(value: str) -> str:
    """32 位 hex ID 无损压至 23 字符；其余值转义分隔符与前缀标记。"""
    if _HEX32_RE.fullmatch(value):
        return "~" + base64.urlsafe_b64encode(bytes.fromhex(value)).rstrip(b"=").decode("ascii")
    return value.replace("%", "%25").replace("|", "%7C").replace("~", "%7E")


def _unpack_field(value: str) -> str:
    if len(value) == 23 and value[0] == "~":
        return base64.urlsafe_b64decode(value[1:] + "==").hex()
    return value.replace("%7C", "|").replace("%7E", "~").replace("%25", "%")


def encode_action_key(payload: dict[str, Any]) -> str:
    """将标准按钮 action dict 编码为短字符串（<= 64 字节）。"""
    act = str(payload.get("action") or "")
    spec = _ACT_TO_SPEC.get(act)
    if not spec:
        return act
    code, fields = spec
    vals: list[str] = [code]
    for f in fields:
        v = payload.get(f, "")
        if f == "unrated_only":
            vals.append("1" if v else "0")
        elif f == "offset":
            vals.append(str(int(v or 0)))
        else:
            vals.append(_pack_field(str(v or "")))
    return "|".join(vals)


def decode_action_key(key: str) -> tuple[str, dict[str, Any]]:
    """将紧凑按钮 key 还原为 (action_name, payload_dict)。"""
    parts = (key or "").split("|")
    code = parts[0] if parts else ""
    spec = _CODE_TO_SPEC.get(code)
    if not spec or len(parts) < len(spec[1]) + 1:
        return code, {"action": code}
    act, fields = spec
    out: dict[str, Any] = {"action": act}
    for idx_f, f in enumerate(fields, start=1):
        raw = parts[idx_f]
        if f == "unrated_only":
            out[f] = raw == "1"
        elif f == "offset":
            out[f] = int(raw) if raw.isdigit() else 0
        else:
            out[f] = _unpack_field(raw)
    return act, out
