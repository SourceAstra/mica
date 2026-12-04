"""平台无关的自然语言与编号槽位指令解析器。"""

from __future__ import annotations

import re
from typing import Any

_TODAY_RE = re.compile(
    r"((今日|今天|当日|每日).*(简报|日报|信息|信号|动态|新闻|汇总|推送|内容|有哪些|有什么|看啥)"
    r"|(看看|查看|看下|发一下|推一下).*(今日|今天|简报|日报))",
    re.I,
)
_FEED_KEYWORDS = ("信息流", "信号流", "发现", "雷达", "探索", "/feed")
_SLOT_RE = re.compile(r"^[\[\【]?\s*(\d{1,2})\s*[\]\】]?\s+(.+)$", re.S)
_SLOT_ONLY_RE = re.compile(r"^[\[\【]?\s*(\d{1,2})\s*[\]\】]?$")

_SLOT_VERDICT_MAP: list[tuple[tuple[str, ...], str]] = [
    (("高价值", "高分", "精选", "赞", "喜欢", "star", "high"), "high_value"),
    (("有用", "不错", "ok", "好", "useful"), "useful"),
    (("已知", "看过了", "知道", "known"), "known"),
    (("太浅", "浅", "水", "shallow"), "too_shallow"),
    (("过滤", "无关", "跳过", "不看", "屏蔽", "mute", "bad"), "irrelevant"),
]


def _match_domain(text: str, known_domains: list[str]) -> str:
    low = text.lower()
    for dom in known_domains:
        if dom and dom.lower() in low:
            return dom
    for dom in known_domains:
        d_low = dom.lower()
        for token in re.findall(r"[\u4e00-\u9fff]{2,}|[a-z0-9]{2,}", low):
            if token in d_low and token not in ("信息", "信号", "今日", "今天", "看看", "有哪些", "技术", "工程"):
                return dom
    return ""


def _parse_slot_tail(slot: int, tail: str) -> tuple[str, dict[str, Any]]:
    clean = tail.strip()
    low = clean.lower()

    if low in ("精读", "ai精读", "ai 精读", "深读", "read", "详情"):
        return "slot_read", {"slot": slot}
    if low in ("入库", "收藏", "锚定", "keep", "save"):
        return "slot_keep", {"slot": slot}
    if low in ("撤销", "撤回", "取消", "undo", "restore"):
        return "slot_restore", {"slot": slot}
    if low in ("原文", "链接", "地址", "url", "link"):
        return "slot_url", {"slot": slot}
    if low in ("延后", "延后24小时", "延后24h", "24h", "稍后", "snooze"):
        return "slot_snooze", {"slot": slot}

    for aliases, verdict in _SLOT_VERDICT_MAP:
        if low in aliases:
            return "slot_feedback", {"slot": slot, "verdict": verdict}

    # `1 这个方案怎么测延迟的？` -> 对第 1 条信号/精读进行单篇伴读追问
    return "slot_ask", {"slot": slot, "question": clean}


def classify_intent(text: str, known_domains: list[str]) -> tuple[str, dict[str, Any]]:
    """将纯文本口语或编号槽位指令路由为确定性意图。"""
    clean = text.strip()
    low = clean.lower()

    if low in ("帮助", "help", "/help", "?", "？", "指令", "命令", "菜单", "怎么用", "你能做什么", "你会什么"):
        return "help", {}

    if low in ("网址", "链接", "/url", "远程访问", "网页版", "访问地址") or (
        "手机" in low and any(k in low for k in ("网址", "链接", "访问"))
    ):
        return "url", {}

    if low in ("待审", "收件箱", "待办", "/inbox", "看看待审", "有哪些待审", "查看收件箱"):
        return "inbox", {}

    if low in ("下一批", "下批", "换一批", "下一页", "更多", "n", "next", "/next"):
        return "page_next", {}

    if low in ("仅未审", "未审", "未评", "没评", "看未审", "看未评"):
        return "feed", {"domain": "", "unrated_only": True}

    if low in ("全部", "看全部", "all"):
        return "feed", {"domain": "", "unrated_only": False}

    m_only = _SLOT_ONLY_RE.match(clean)
    if m_only:
        return "slot_url", {"slot": int(m_only.group(1))}

    m_slot = _SLOT_RE.match(clean)
    if m_slot:
        return _parse_slot_tail(int(m_slot.group(1)), m_slot.group(2))

    for prefix in ("精读 ", "/read "):
        if low.startswith(prefix):
            arg = clean[len(prefix) :].strip()
            if arg.isdigit():
                return "slot_read", {"slot": int(arg)}
            if arg:
                return "read", {"candidate_id": arg}

    matched_domain = _match_domain(clean, known_domains)
    unrated_only = any(k in low for k in ("未审", "未评", "没评", "没看"))

    if low in ("今日", "简报", "日报", "/today") or (_TODAY_RE.search(clean) and not unrated_only):
        return "today", {"domain": matched_domain}

    if any(k in low for k in _FEED_KEYWORDS) or unrated_only or (
        matched_domain and any(k in low for k in ("看", "推", "信息", "信号", "动态", "新闻"))
    ):
        return "feed", {"domain": matched_domain, "unrated_only": unrated_only}

    return "chat", {"question": clean[5:].strip() if low.startswith("/ask ") else clean}
