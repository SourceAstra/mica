"""个人微信纯文本/编号槽位语义视图渲染器（无 Markdown 杂音、适合手机竖屏阅读）。"""

from __future__ import annotations

import re

from mica.channels.engine import VERDICT_LABELS
from mica.channels.protocol import (
    BriefingHeaderView,
    FeedNavView,
    HelpView,
    InboxItemView,
    ReadingReportView,
    SignalCardView,
)

_FENCE_RE = re.compile(r"```[^\n]*\n?([\s\S]*?)```")
_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]*)\)")


def markdown_to_plain_text(text: str) -> str:
    clean = (text or "").replace("\r", "")
    clean = _FENCE_RE.sub(lambda m: m.group(1).strip(), clean)
    clean = _IMG_RE.sub("", clean)
    clean = _LINK_RE.sub(r"\1 (\2)", clean)
    clean = re.sub(r"(?m)^#{1,6}\s+", "", clean)
    clean = re.sub(r"\*\*([^*]+)\*\*", r"\1", clean)
    clean = re.sub(r"`([^`]+)`", r"\1", clean)
    clean = re.sub(r"(?m)^\|[\s:|-]+\|\s*$", "", clean)
    clean = re.sub(r"(?m)^>\s?", "", clean)
    clean = re.sub(r"\n{3,}", "\n\n", clean)
    return clean.strip()


def _clip(text: str, limit: int = 320) -> str:
    clean = markdown_to_plain_text(text)
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)].rstrip() + "…"


def render_briefing_header(view: BriefingHeaderView) -> str:
    lines = [
        f"📰 Mica 今日简报 · {view.day}",
        f"扫描 {view.scanned_sources} 源 | 降噪 {view.noise_filtered_pct}% | 精选 {view.distilled_count} 条 | 今日新信号 {view.today_signal_count}",
        "",
        _clip(view.synthesis or "今日暂无跨源综述。", 1200),
    ]
    if view.domain_counts:
        lines.append("")
        lines.append("领域分布：" + " · ".join(f"{k} {v} 条" for k, v in view.domain_counts.items()))
    if view.remote_enabled and view.base_url:
        lines.append(f"网页工作区：{view.base_url}/#today")
    return "\n".join(lines)


def render_signal(view: SignalCardView) -> str:
    slot_tag = f"[{view.slot}] " if view.slot else ""
    tier_tag = "探索" if view.is_exploration else view.tier
    status_bits = []
    if view.kept:
        status_bits.append("已入库")
    elif view.user_verdict:
        status_bits.append(VERDICT_LABELS.get(view.user_verdict, view.user_verdict))
    status_suffix = f" · {'/'.join(status_bits)}" if status_bits else ""

    lines = [
        f"{slot_tag}{view.title}",
        f"评分 {view.score:.1f} | {view.domain} | {tier_tag}·L{view.depth}{status_suffix}",
    ]
    if view.source_title:
        cluster_note = f"（共{view.member_count}源）" if view.member_count > 1 else ""
        lines.append(f"来源：{view.source_title}{cluster_note}")
    if view.core_claim:
        lines.append(f"结论：{_clip(view.core_claim, 280)}")
    if view.summary and view.summary != view.core_claim:
        lines.append(f"摘要：{_clip(view.summary, 240)}")
    if view.metrics:
        lines.append(f"数据：{' | '.join(view.metrics[:4])}")
    if view.core_result:
        lines.append(f"实证：{_clip(view.core_result, 200)}")
    if view.conflict_summary:
        lines.append(f"⚠ 冲突：{_clip(view.conflict_summary, 140)}")
    if view.source_url.startswith(("http://", "https://")):
        lines.append(f"原文：{view.source_url}")
    if view.slot:
        n = view.slot
        lines.append(f"操作：回复「{n} 高价值 / 有用 / 过滤 / 入库 / 精读 / 追问问题」")
    return "\n".join(lines)


def render_feed_nav(view: FeedNavView) -> str:
    start = view.offset + 1 if view.shown else 0
    end = view.offset + view.shown
    scope_label = "今日简报" if view.scope == "today" else "信息流雷达"
    lines = [
        f"📌 {scope_label}（第 {start}–{end} 条 / 共 {view.total} 条）",
        f"当前筛选：领域={view.domain or '全部'} | {'仅未审' if view.unrated_only else '含已审'}",
    ]
    cmds = []
    if end < view.total:
        cmds.append("「下一批」")
    cmds.append("「全部」" if view.unrated_only else "「仅未审」")
    cmds.append("「今日简报」")
    if view.domains:
        cmds.append("或发送领域关键词如「" + view.domains[0] + " 信息流」")
    lines.append("快捷指令：" + " · ".join(cmds))
    if view.remote_enabled and view.base_url:
        lines.append(f"网页直连：{view.base_url}/#discover")
    return "\n".join(lines)


def render_reading_report(view: ReadingReportView) -> str:
    multi = view.parts_total > 1
    part = view.part if multi else 1
    lines: list[str] = []
    if part <= 1:
        lines.append(f"📖 AI 精读 · {view.title}")
        if view.source_url.startswith(("http://", "https://")):
            lines.append(f"原文：{view.source_url}")
        lines.append("")
    lines.append(markdown_to_plain_text(view.markdown) or "（暂无精读内容）")
    if multi and part < view.parts_total:
        lines.append("")
        lines.append("（内容未完，接下一条）")
    elif view.slot:
        lines.append("")
        lines.append(f"可继续回复「{view.slot} 你的问题」基于本文追问。")
    return "\n".join(lines)


def render_inbox(view: InboxItemView) -> str:
    slot_tag = f"[{view.slot}] " if view.slot else ""
    if view.restricted:
        lines = [
            f"{slot_tag}[{view.risk}] 受限本地待审事项（{view.category}）",
            "依据 P01 隐私红线已脱敏，请在 Mica 网页工作区查看处置。",
        ]
        if view.remote_enabled and view.base_url:
            lines.append(f"前往处理：{view.base_url}/#inbox")
        return "\n".join(lines)

    lines = [
        f"{slot_tag}[{view.risk}] {view.title}",
        f"待决策：{_clip(view.what_to_decide, 200)}",
    ]
    if view.why_you:
        lines.append(f"原因：{_clip(view.why_you, 160)}")
    if view.snoozed:
        lines.append("状态：已延后 24 小时提醒")
    elif view.slot:
        lines.append(f"操作：回复「{view.slot} 延后」暂缓 24 小时")
    return "\n".join(lines)


def render_help(view: HelpView) -> str:
    remote_line = (
        f"手机网页直连：{view.base_url}（{view.remote_state}）"
        if view.remote_enabled
        else "手机网页直连：未启用（可在 Mica 设置页「手机 → 私有访问」中配置 EasyTier 组网）"
    )
    return "\n".join(
        [
            f"👋 {view.channel_name} · Mica 个人知识助手",
            "",
            "常用指令（直接发送文字）：",
            "• 「今日简报」— 获取今日综述 + 编号精选信号",
            "• 「信息流」/「未审」/「下一批」— 分页浏览雷达与筛选未评价条目",
            "• 「1 高价值」「1 有用」「1 过滤」「1 入库」「1 精读」「1 原文」— 按编号快速处理对应信号",
            "• 「1 延迟数据是怎么测的」— 对编号 [1] 信号直接单篇伴读追问",
            "• 「待审」— 查看收件箱待决策事项（严格执行 P01 隐私脱敏）",
            "• 「网址」— 获取 EasyTier 手机直连地址",
            "• 「查看配置」「打开或重启远程访问」「每日简报改到 09:00」— 对话修改 Mica 设置",
            "• 「体检」「查看模型」「切换模型」「重启电脑」（60秒验证码确认）— 手机轻运维",
            "• 直接输入问题 — 基于公开智库有据问答",
            "",
            remote_line,
        ]
    )
