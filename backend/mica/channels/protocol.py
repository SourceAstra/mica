"""多平台 IM 插件化通道契约：配置 Schema、语义视图 DTO 与插件协议（SSOT）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class FieldSpec:
    name: str
    label: str
    field_type: Literal["boolean", "text", "secret", "list", "integer", "readonly"]
    default: Any = None
    required: bool = False
    placeholder: str = ""
    help: str = ""
    min_value: int | None = None
    max_value: int | None = None
    max_items: int = 20

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "field_type": self.field_type,
            "default": self.default,
            "required": self.required,
            "placeholder": self.placeholder,
            "help": self.help,
            "min_value": self.min_value,
            "max_value": self.max_value,
            "max_items": self.max_items,
        }


@dataclass(frozen=True, slots=True)
class ChannelCapabilities:
    interactive_cards: bool = False
    in_place_update: bool = False
    reply_quote: bool = False
    qr_login: bool = False
    typing_indicator: bool = False
    max_text_len: int = 3800
    max_tables_per_card: int = 0  # 单条消息内 Markdown 表格数上限；0 表示不限制
    nav_list_cards: bool = False  # 渲染器能把简报与信号列表完整放进单张导航卡（飞书）

    def to_dict(self) -> dict[str, Any]:
        return {
            "interactive_cards": self.interactive_cards,
            "in_place_update": self.in_place_update,
            "reply_quote": self.reply_quote,
            "qr_login": self.qr_login,
            "typing_indicator": self.typing_indicator,
            "max_text_len": self.max_text_len,
            "max_tables_per_card": self.max_tables_per_card,
            "nav_list_cards": self.nav_list_cards,
        }


@dataclass(frozen=True, slots=True)
class ChannelManifest:
    id: str
    name: str
    description: str
    peer_label: str
    capabilities: ChannelCapabilities
    config_schema: tuple[FieldSpec, ...]
    default_config: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "peer_label": self.peer_label,
            "capabilities": self.capabilities.to_dict(),
            "config_schema": [f.to_dict() for f in self.config_schema],
        }


COMMON_PUSH_SCHEMA: tuple[FieldSpec, ...] = (
    FieldSpec("push_daily_briefing", "主动推送：每日简报", "boolean", default=True),
    FieldSpec("push_t0_signals", "主动推送：T0 高优即时信号", "boolean", default=True),
    FieldSpec("push_inbox_digest", "主动推送：待审收件箱提醒", "boolean", default=False),
    FieldSpec("push_studio", "主动推送：工坊公开选题及私聊处置", "boolean", default=False),
    FieldSpec("push_weekly_review", "主动推送：每周趋势复盘", "boolean", default=False),
    FieldSpec("briefing_card_limit", "每日简报推送条数上限", "integer", default=5, min_value=1, max_value=10),
)

COMMON_PUSH_DEFAULTS: dict[str, Any] = {
    "enable_builtin_llm": True,
    "push_daily_briefing": True,
    "push_t0_signals": True,
    "push_inbox_digest": False,
    "push_weekly_review": False,
    "push_studio": False,
    "briefing_card_limit": 5,
}


@dataclass(slots=True)
class InboundMessage:
    channel_id: str
    event_id: str
    peer_id: str
    chat_type: str  # "dm" | "group" | "unknown"
    message_id: str
    reply_to_id: str = ""
    root_id: str = ""
    msg_type: str = "text"
    text: str = ""
    urls: list[str] = field(default_factory=list)
    title_hint: str = ""
    file_key: str = ""
    file_name: str = ""
    context_token: str = ""
    raw: Any = None


@dataclass(slots=True)
class InboundAction:
    channel_id: str
    peer_id: str
    action: str
    payload: dict[str, Any] = field(default_factory=dict)
    message_id: str = ""
    raw: Any = None


@dataclass(slots=True)
class BriefingHeaderView:
    day: str
    synthesis: str
    domain_counts: dict[str, int]
    scanned_sources: int
    noise_filtered_pct: int
    distilled_count: int
    today_signal_count: int
    sleep_note: str = ""


@dataclass(slots=True)
class SignalCardView:
    cluster_id: str
    candidate_id: str
    title: str
    domain: str
    topic_branch: str
    latest_day: str
    tier: str
    depth: int
    score: float
    is_exploration: bool
    evidence_level: str
    source_title: str
    source_url: str
    member_count: int
    core_claim: str
    summary: str
    metrics: list[str]
    core_result: str
    why_you: str
    matched_probes: list[str]
    conflict_summary: str
    user_verdict: str
    kept: bool
    slot: int | None = None
    has_pdf: bool = False
    can_read: bool = False
    llm_enabled: bool = False


@dataclass(slots=True)
class FeedNavView:
    scope: str
    domain: str
    unrated_only: bool
    offset: int
    shown: int
    total: int
    domains: list[str]
    signals: list[SignalCardView] | None = None
    briefing: BriefingHeaderView | None = None


@dataclass(slots=True)
class ReadingReportView:
    candidate_id: str
    title: str
    domain: str
    markdown: str
    source_url: str
    slot: int | None = None
    part: int = 0  # 分段下发时的序号，从 1 起；parts_total 为 0 表示整篇一条
    parts_total: int = 0
    llm_enabled: bool = False


@dataclass(slots=True)
class InboxItemView:
    item_ref: str
    category: str
    risk: str
    restricted: bool
    title: str
    what_to_decide: str
    why_you: str
    snoozed: bool
    slot: int | None = None


@dataclass(slots=True)
class HelpView:
    channel_name: str
    peer_label: str
    interactive_cards: bool
    llm_enabled: bool = False


@dataclass(slots=True)
class ClipReceiptView:
    kind: str  # "feed" | "pdf" | "inbox_link" | "inbox_text"
    title: str
    detail: str
    url: str = ""
    note: str = ""
    clip_id: str = ""
    candidate_id: str = ""
    has_pdf: bool = False
    can_read: bool = False


@dataclass(slots=True)
class ActionResult:
    toast_type: str  # "info" | "success" | "warning" | "error"
    toast_text: str
    updated_view: SignalCardView | InboxItemView | None = None


@dataclass(slots=True)
class QrLoginState:
    status: str  # "wait" | "scaned" | "scaned_but_redirect" | "confirmed" | "expired" | "error" | "idle"
    qr_id: str = ""
    qr_url: str = ""
    qr_data_url: str = ""
    bot_id: str = ""
    user_id: str = ""
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "qr_id": self.qr_id,
            "qr_url": self.qr_url,
            "qr_data_url": self.qr_data_url,
            "bot_id": self.bot_id,
            "user_id": self.user_id,
            "message": self.message,
        }


class ChannelRuntime(Protocol):
    def submit(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None: ...

    def get_config(self, channel_id: str) -> dict[str, Any]: ...

    def get_secret(self, channel_id: str, field_name: str) -> str: ...

    def save_config_raw(self, channel_id: str, config: dict[str, Any]) -> None: ...

    def allow_peer(self, channel_id: str, peer_id: str) -> dict[str, Any]: ...

    def save_secret(self, channel_id: str, field_name: str, value: str) -> None: ...

    def claim_event(self, channel_id: str, event_id: str) -> bool: ...

    def save_message_context(
        self,
        channel_id: str,
        *,
        message_id: str,
        root_id: str,
        peer_id: str,
        target_type: str,
        target_id: str,
        visibility: str,
        title: str = "",
    ) -> None: ...

    def lookup_message_context(self, channel_id: str, message_id: str) -> dict[str, Any] | None: ...

    def get_peer_state(self, channel_id: str, peer_id: str) -> dict[str, Any]: ...

    def save_peer_state(self, channel_id: str, peer_id: str, patch: dict[str, Any]) -> dict[str, Any]: ...

    def record_rejected(self, channel_id: str, *, peer_id: str, chat_type: str) -> None: ...

    def touch_event(self, channel_id: str) -> None: ...

    def set_connection_state(self, channel_id: str, *, connected: bool, error: str = "") -> None: ...

    def on_message(self, msg: InboundMessage) -> None: ...

    def on_action(self, act: InboundAction) -> ActionResult: ...


@runtime_checkable
class ChannelPlugin(Protocol):
    manifest: ChannelManifest

    def bind(self, runtime: ChannelRuntime) -> None: ...

    def validate_config(self, config: dict[str, Any], secrets: dict[str, str]) -> None: ...

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def status(self) -> dict[str, Any]: ...

    def send_text(self, peer_id: str, text: str, *, reply_to: str = "") -> str: ...

    def render_and_send_briefing(self, peer_id: str, view: BriefingHeaderView, *, reply_to: str = "") -> str: ...

    def render_and_send_signal(self, peer_id: str, view: SignalCardView, *, reply_to: str = "") -> str: ...

    def render_and_send_nav(self, peer_id: str, view: FeedNavView, *, reply_to: str = "") -> str: ...

    def render_and_send_report(self, peer_id: str, view: ReadingReportView, *, reply_to: str = "") -> str: ...

    def render_and_send_inbox(self, peer_id: str, view: InboxItemView, *, reply_to: str = "") -> str: ...

    def render_and_send_help(self, peer_id: str, view: HelpView, *, reply_to: str = "") -> str: ...
