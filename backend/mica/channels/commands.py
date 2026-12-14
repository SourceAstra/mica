"""IM 通道统一命令与动作注册表（消除 engine.py / control.py 硬编码分发链，并提供 /skill 桥接）。"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from mica.core.ext import PluginRegistry
from mica.core.primitives import WorkspaceError

_SKILL_CMD_RE = re.compile(r"^/(?:skills?|技能)(?:\s+(.*))?$", re.IGNORECASE)


@dataclass(slots=True)
class IntentContext:
    plugin: Any
    msg: Any
    cfg: dict[str, Any]
    cid: str
    limit: int
    llm_on: bool
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class SlotContext:
    plugin: Any
    msg: Any
    cid: str
    llm_on: bool
    slot_num: int
    entry: dict[str, Any]
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ActionContext:
    params: dict[str, Any]
    current_channel_id: str
    peer_id: str = ""


IntentHandler = Callable[[IntentContext], None]
SlotHandler = Callable[[SlotContext], None]
ActionHandler = Callable[[ActionContext], str]


class ChannelCommandRegistry:
    """统一管理 IM 意图处理器、槽位处理器与控制台动作处理器。"""

    def __init__(self) -> None:
        self._pre_control_intents: PluginRegistry[IntentHandler] = PluginRegistry("im.intent.pre_control")
        self._intents: PluginRegistry[IntentHandler] = PluginRegistry("im.intent")
        self._slot_intents: PluginRegistry[SlotHandler] = PluginRegistry("im.slot")
        self._inbox_slot_intents: PluginRegistry[SlotHandler] = PluginRegistry("im.inbox_slot")
        self._actions: PluginRegistry[ActionHandler] = PluginRegistry("im.action")

    # -- Intent registration & dispatch (ChannelEngine) --

    def register_intent(
        self,
        intent: str,
        handler: IntentHandler,
        *,
        pre_control: bool = False,
        override: bool = True,
    ) -> None:
        reg = self._pre_control_intents if pre_control else self._intents
        reg.register(intent, handler, override=override)

    def dispatch_pre_control_intent(self, intent: str, ctx: IntentContext) -> bool:
        handler = self._pre_control_intents.get(intent)
        if handler is None:
            return False
        handler(ctx)
        return True

    def dispatch_intent(self, intent: str, ctx: IntentContext) -> bool:
        handler = self._intents.get(intent)
        if handler is None:
            return False
        handler(ctx)
        return True

    def list_intents(self) -> list[str]:
        return sorted({*self._pre_control_intents.names(), *self._intents.names()})

    # -- Slot intent registration & dispatch --

    def register_slot_intent(
        self,
        intent: str,
        handler: SlotHandler,
        *,
        inbox: bool = False,
        override: bool = True,
    ) -> None:
        reg = self._inbox_slot_intents if inbox else self._slot_intents
        reg.register(intent, handler, override=override)

    def dispatch_inbox_slot(self, intent: str, ctx: SlotContext) -> bool:
        handler = self._inbox_slot_intents.get(intent)
        if handler is None:
            return False
        handler(ctx)
        return True

    def dispatch_slot_intent(self, intent: str, ctx: SlotContext) -> bool:
        handler = self._slot_intents.get(intent)
        if handler is None:
            return False
        handler(ctx)
        return True

    # -- Control action registration & dispatch (ChannelController) --

    def register_action(
        self,
        action: str,
        handler: ActionHandler,
        *,
        override: bool = True,
    ) -> None:
        self._actions.register(action, handler, override=override)

    def dispatch_action(self, action: str, ctx: ActionContext) -> str | None:
        handler = self._actions.get(action)
        if handler is None:
            return None
        return handler(ctx)

    def list_actions(self) -> list[str]:
        return self._actions.names()


def parse_skill_command(text: str) -> dict[str, str] | None:
    """解析 IM /skill 命令：
    - `/skill` 或 `/skill list [slot]` -> 列出可用技能
    - `/skill <slot>/<name>` 或 `/skill show <slot> <name>` -> 查看指定技能详情
    """
    m = _SKILL_CMD_RE.match((text or "").strip())
    if not m:
        return None
    rest = (m.group(1) or "").strip()
    if not rest:
        return {"op": "list", "slot": ""}
    parts = rest.split()
    head = parts[0].lower()
    if head in ("list", "ls"):
        return {"op": "list", "slot": parts[1].lower() if len(parts) > 1 else ""}
    if head in ("show", "get", "info") and len(parts) >= 3:
        return {"op": "show", "slot": parts[1].lower(), "name": parts[2]}
    if "/" in parts[0]:
        slot, name = parts[0].split("/", 1)
        return {"op": "show", "slot": slot.lower(), "name": name}
    if len(parts) == 1:
        return {"op": "list", "slot": head}
    return {"op": "show", "slot": head, "name": parts[1]}


def handle_skill_command(app_state: Any, cmd: dict[str, str]) -> str:
    """执行 /skill 命令并返回面向 IM 的纯文本摘要。"""
    registry = getattr(app_state, "skills", None)
    if registry is None:
        workspace = getattr(app_state, "workspace", None)
        root = getattr(workspace, "root", None)
        if root is None:
            return "当前工作区尚未初始化技能注册表。"
        from mica.skills import SkillRegistry

        registry = SkillRegistry(root)

    op = cmd.get("op", "list")
    slot = cmd.get("slot", "")
    try:
        if op == "show":
            spec = registry.resolve(slot, cmd.get("name", ""))
            preview = spec.body if len(spec.body) <= 600 else spec.body[:600].rstrip() + "\n…（已截断）"
            return (
                f"🧩 技能 {spec.slot}/{spec.name}（{spec.title} | {spec.source} | v{spec.version}）\n"
                f"说明：{spec.description}\n\n"
                f"{preview}"
            )
        listing = registry.list_skills(slot)
        slots = listing.get("slots") or {}
        lines = ["🧩 当前可用技能（SKILL.md）"]
        for sl, items in slots.items():
            if not items:
                continue
            lines.append(f"\n[{sl}]")
            for item in items:
                tag = "用户" if item.get("source") == "user" else "内置"
                lines.append(f"• {sl}/{item['name']}（{tag}）— {item.get('title', item['name'])}")
        lines.append("\n发送 `/skill <slot>/<name>` 可查看详情。")
        return "\n".join(lines)
    except WorkspaceError as exc:
        return f"技能指令执行失败：{str(exc)}"
