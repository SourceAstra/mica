"""平台无关 IM 通道核心引擎：白名单、P01 隐私红线、语义视图构造、槽位交互与 Mica 知识服务编排。"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from types import SimpleNamespace
from typing import Any

from mica.config import runtime_config
from mica.channels.commands import (
    ChannelCommandRegistry,
    IntentContext,
    SlotContext,
    handle_skill_command,
    parse_skill_command,
)
from mica.channels.control import ChannelController
from mica.channels.ingest import MOBILE_SUBMIT_SOURCE_ID, extract_urls, ingest_mobile_file, ingest_mobile_url
from mica.channels.intent import classify_intent
from mica.channels.protocol import (
    ActionResult,
    BriefingHeaderView,
    ChannelPlugin,
    ClipReceiptView,
    FeedNavView,
    HelpView,
    InboundAction,
    InboundMessage,
    InboxItemView,
    ReadingReportView,
    SignalCardView,
)
from mica.channels.store import ChannelStore
from mica.knowledge.discovery_papers import DiscoveryPapers, has_pdf_attachment
from mica.knowledge.reading_reports import ReadingSource
from mica.knowledge.workspace import WorkspaceError, _now

LOGGER = logging.getLogger(__name__)

VERDICT_LABELS: dict[str, str] = {
    "high_value": "高价值",
    "useful": "有用",
    "known": "已知",
    "too_shallow": "太浅",
    "irrelevant": "没用",
}

_P01_RESTRICTED_INBOX_CATEGORIES = frozenset(
    {"pending_review_item", "impact_notice", "disputed_knowledge"}
)

_REPORT_PART_OVERHEAD = 600  # 每条消息里标题、链接、操作提示等固定开销的预留
_LLM_DISABLED_READING_TIP = (
    "当前未开启手机端内置大模型能力，且该篇暂无已生成的伴读报告；可在设置中开启，或先在电脑端完成伴读后直接查看。"
)
_LLM_DISABLED_ASK_TIP = "当前未开启手机端内置大模型能力（单篇追问/自由问答），可在设置 → 手机通道中开启。"
_HEADING_LINE_RE = re.compile(r"#{1,6}\s+\S")


def _split_text(text: str, limit: int) -> list[str]:
    clean = (text or "").strip()
    if not clean:
        return []
    cap = max(400, limit)
    if len(clean) <= cap:
        return [clean]
    chunks: list[str] = []
    rest = clean
    while len(rest) > cap:
        cut = rest.rfind("\n", 0, cap)
        if cut < cap // 2:
            cut = cap
        chunks.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    if rest:
        chunks.append(rest)
    return chunks


def _split_report(md: str, *, budget: int, max_tables: int = 0) -> list[str]:
    """把精读 Markdown 切成多条消息：优先在小节标题处断开，不切断表格与代码块。

    `budget` 是单条正文的字符预算；`max_tables` 是单条消息的表格数上限（0 表示不限制）。
    """
    clean = (md or "").replace("\r", "").strip()
    if not clean:
        return []

    # 先按小节标题切块（代码围栏内的 # 不算标题）
    blocks: list[list[str]] = []
    current: list[str] = []
    in_fence = False
    for line in clean.split("\n"):
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
        if current and not in_fence and _HEADING_LINE_RE.match(line):
            blocks.append(current)
            current = []
        current.append(line)
    if current:
        blocks.append(current)

    # 超出预算的块再按空行（段落）拆；仍超出的按行硬切
    pieces: list[list[str]] = []
    for block in blocks:
        text = "\n".join(block)
        if len(text) <= budget:
            pieces.append(block)
            continue
        paragraphs: list[list[str]] = []
        chunk: list[str] = []
        for line in block:
            chunk.append(line)
            if not line.strip():
                paragraphs.append(chunk)
                chunk = []
        if chunk:
            paragraphs.append(chunk)
        for para in paragraphs:
            while len("\n".join(para)) > budget:
                joined = "\n".join(para)
                newline = joined.rfind("\n", 0, budget)
                cut = newline if newline > budget // 2 else budget
                pieces.append(joined[:cut].split("\n"))
                para = joined[cut:].lstrip("\n").split("\n") if joined[cut:].lstrip("\n") else []
            if para and any(line.strip() for line in para):
                pieces.append(para)

    def count_tables(part: list[str]) -> int:
        runs, prev_is_row = 0, False
        for line in part:
            is_row = line.lstrip().startswith("|")
            if is_row and not prev_is_row:
                runs += 1
            prev_is_row = is_row
        return runs

    parts: list[str] = []
    buffer: list[str] = []
    size = 0
    tables = 0
    for piece in pieces:
        text = "\n".join(piece)
        piece_tables = count_tables(piece)
        too_long = size + 1 + len(text) > budget
        too_many_tables = bool(max_tables) and tables + piece_tables > max_tables
        if buffer and (too_long or too_many_tables):
            parts.append("\n".join(buffer))
            buffer, size, tables = [], 0, 0
        buffer.extend(piece)
        size += 1 + len(text)
        tables += piece_tables
    if buffer:
        parts.append("\n".join(buffer))
    return [part.strip() for part in parts if part.strip()]


def _report_budget(plugin: ChannelPlugin) -> int:
    """单条精读消息的正文预算：不超过通用分段上限，并为标题、链接等固定开销留出余量。"""
    part_chars = int(runtime_config.get("channels", "report_part_chars"))
    cap = int(plugin.manifest.capabilities.max_text_len or 0)
    if cap <= 0:
        return part_chars
    return max(800, min(part_chars, cap - _REPORT_PART_OVERHEAD))


class ChannelEngine:
    def __init__(self, app_state: Any, store: ChannelStore, hub: Any):
        self.state = app_state
        self.store = store
        self.hub = hub
        self.commands = ChannelCommandRegistry()
        self.control = ChannelController(app_state, store, hub, commands=self.commands)
        self._reading_lock = threading.Lock()
        self._reading_inflight: set[tuple[str, str, str]] = set()
        self._register_default_intents()

    def _active_domains(self) -> list[str]:
        try:
            with self.state.workspace.connection() as db:
                rows = db.execute(
                    "SELECT domain, COUNT(*) AS cnt FROM signal_clusters WHERE dismissed=0 GROUP BY domain ORDER BY cnt DESC LIMIT 6"
                ).fetchall()
            return [str(r["domain"]) for r in rows if r["domain"]]
        except sqlite3.OperationalError:
            return []

    def _hydrate_cluster(self, cluster_id: str) -> dict[str, Any] | None:
        with self.state.workspace.connection() as db:
            row = db.execute("SELECT * FROM signal_clusters WHERE id=?", (cluster_id,)).fetchone()
            if row is None:
                return None
            hydrated = self.state.briefing._hydrate_clusters(db, [row])
            return hydrated[0] if hydrated else None

    def _has_builtin_model(self) -> bool:
        try:
            pool = self.state.settings.get_model_pool()
            models = pool.get("models") or []
            return any(bool(m.get("api_key_configured")) for m in models)
        except Exception:
            return False

    def _llm_enabled(self, cfg: dict[str, Any] | None) -> bool:
        return bool((cfg or {}).get("enable_builtin_llm", True)) and self._has_builtin_model()

    def _has_existing_reading_report(self, candidate_id: str) -> bool:
        if not candidate_id:
            return False
        try:
            ext = self.state.reading_sources.external_report("candidate", candidate_id)
            if ext and str(ext.get("external_report") or "").strip():
                return True
        except Exception:
            pass
        try:
            with self.state.workspace.connection() as db:
                row = db.execute(
                    """SELECT 1 FROM reading_reports rr
                       JOIN reading_source_revisions rs ON rs.id = rr.source_id
                       WHERE rs.target_type = 'candidate' AND rs.target_id = ? AND rr.status = 'ready'
                       LIMIT 1""",
                    (candidate_id,),
                ).fetchone()
                return row is not None
        except sqlite3.OperationalError:
            return False

    def _latest_sleep_note(self) -> str:
        try:
            with self.state.workspace.connection() as db:
                row = db.execute(
                    """SELECT day, result_json FROM sleep_review_runs
                       WHERE finished_at IS NOT NULL
                       ORDER BY finished_at DESC LIMIT 1"""
                ).fetchone()
        except sqlite3.OperationalError:
            return ""
        if row is None:
            return ""
        try:
            res = json.loads(row["result_json"] or "{}")
        except ValueError:
            return ""
        if not isinstance(res, dict) or res.get("status") == "failed":
            return ""
        summary = str(res.get("summary") or "").strip()
        if summary:
            return f"睡梦复盘（{row['day']}）：{summary[:120]}"
        reviewed = int(res.get("reviewed_count") or res.get("items_reviewed") or 0)
        migrated = int(res.get("migrated_count") or res.get("migrations") or 0)
        if reviewed or migrated:
            return f"睡梦复盘（{row['day']}）：复盘 {reviewed} 项，更新 {migrated} 条认知迁移"
        return ""

    @staticmethod
    def is_authorized(cfg: dict[str, Any], *, chat_type: str, peer_id: str) -> bool:
        if cfg.get("dm_only", True) and chat_type != "dm":
            return False
        allowed = cfg.get("allowed_peers") or []
        return bool(peer_id and peer_id in allowed)

    def resolve_target_peer(self, plugin: ChannelPlugin, peer_id: str | None = None) -> str:
        cfg = self.store.get_public_config(plugin.manifest)
        allowed = list(cfg.get("allowed_peers") or [])
        if peer_id:
            if peer_id not in allowed:
                raise WorkspaceError(f"目标 {plugin.manifest.peer_label} 不在允许的私聊白名单内", 403)
            return peer_id
        if not allowed:
            raise WorkspaceError(f"请先配置至少 1 个允许私聊的 {plugin.manifest.peer_label}", 422)
        return str(allowed[0])

    def _send_text_split(self, plugin: ChannelPlugin, peer_id: str, text: str, *, reply_to: str = "") -> str:
        last_id = ""
        chunks = _split_text(text, plugin.manifest.capabilities.max_text_len)
        for idx, chunk in enumerate(chunks):
            last_id = plugin.send_text(peer_id, chunk, reply_to=reply_to if idx == 0 else "")
        return last_id

    def _reading_claim_text(self, candidate_id: str) -> str:
        """若该候选已有 AI 伴读结果，优先提取伴读核心观点（reading_claim.text）。"""
        if not candidate_id:
            return ""
        rs = getattr(self.state, "reading_sources", None)
        ws = getattr(self.state, "workspace", None)
        if rs is None or ws is None or not hasattr(rs, "card_claim"):
            return ""
        try:
            with ws.connection() as db:
                claim = rs.card_claim(db, candidate_id)
            return str(claim.get("text") or "").strip() if isinstance(claim, dict) else ""
        except Exception:
            return ""

    def _to_signal_view(
        self,
        sig: dict[str, Any],
        *,
        slot: int | None = None,
        feedback_verdict: str | None = None,
        kept_override: bool | None = None,
        llm_enabled: bool = False,
    ) -> SignalCardView:
        members = sig.get("members") or []
        primary = members[0] if members else {}
        verdict = (
            feedback_verdict
            if feedback_verdict is not None
            else str(sig.get("user_verdict") or "")
        )
        kept = bool(sig.get("kept_item_id")) if kept_override is None else kept_override
        cand_id = str(primary.get("candidate_id") or "")
        src_url = str(primary.get("url") or "").strip()
        has_pdf = has_pdf_attachment(src_url)
        can_read = llm_enabled or self._has_existing_reading_report(cand_id)
        reading_claim_obj = sig.get("reading_claim")
        reading_claim_text = (
            str(reading_claim_obj.get("text") or "").strip()
            if isinstance(reading_claim_obj, dict)
            else self._reading_claim_text(cand_id)
        )
        effective_claim = reading_claim_text or str(sig.get("core_claim") or "").strip()
        return SignalCardView(
            cluster_id=str(sig.get("id") or ""),
            candidate_id=cand_id,
            title=str(sig.get("title") or sig.get("id") or ""),
            domain=str(sig.get("domain") or "未分类"),
            topic_branch=str(sig.get("topic_branch") or "").strip(),
            latest_day=str(sig.get("latest_seen_day") or sig.get("day") or "").strip(),
            tier=str(sig.get("tier") or "T1"),
            depth=int(sig.get("depth") or 1),
            score=float(sig.get("score") or 0.0),
            is_exploration=bool(sig.get("is_exploration")),
            evidence_level=str(sig.get("evidence_level") or ""),
            source_title=str(primary.get("source_title") or "").strip(),
            source_url=src_url,
            member_count=len(members),
            core_claim=effective_claim,
            summary=str(sig.get("summary") or "").strip(),
            metrics=[str(m).strip() for m in (sig.get("metrics") or []) if str(m).strip()],
            core_result=str(sig.get("core_result") or "").strip(),
            why_you=str(sig.get("why_you") or "").strip(),
            matched_probes=[str(p).strip() for p in (sig.get("matched_probes") or []) if str(p).strip()],
            conflict_summary=str(sig.get("conflict_summary") or "").strip(),
            user_verdict=verdict,
            kept=kept,
            slot=slot,
            has_pdf=has_pdf,
            can_read=can_read,
            llm_enabled=llm_enabled,
        )

    def _to_inbox_view(
        self,
        item: dict[str, Any],
        *,
        slot: int | None = None,
        snoozed: bool = False,
    ) -> InboxItemView:
        category = str(item.get("category") or "")
        restricted = bool(item.get("restricted")) or category in _P01_RESTRICTED_INBOX_CATEGORIES
        return InboxItemView(
            item_ref=str(item.get("item_ref") or ""),
            category=category,
            risk=str(item.get("risk") or "low").upper(),
            restricted=restricted,
            title="" if restricted else str(item.get("title") or item.get("item_ref") or ""),
            what_to_decide="" if restricted else str(item.get("what_to_decide") or ""),
            why_you="" if restricted else str(item.get("why_you") or ""),
            snoozed=snoozed,
            slot=slot,
        )

    def _build_help_view(self, plugin: ChannelPlugin, cfg: dict[str, Any] | None = None) -> HelpView:
        eff_cfg = cfg if cfg is not None else self.store.get_public_config(plugin.manifest)
        return HelpView(
            channel_name=plugin.manifest.name,
            peer_label=plugin.manifest.peer_label,
            interactive_cards=plugin.manifest.capabilities.interactive_cards,
            llm_enabled=self._llm_enabled(eff_cfg),
        )

    def send_test(self, plugin: ChannelPlugin, peer_id: str | None = None) -> dict[str, Any]:
        target = self.resolve_target_peer(plugin, peer_id)
        msg_id = plugin.render_and_send_help(target, self._build_help_view(plugin))
        self.store.log_delivery(plugin.manifest.id, target, "test", ref_id=msg_id)
        return {"ok": True, "channel_id": plugin.manifest.id, "peer_id": target, "message_id": msg_id}

    def push_today(self, plugin: ChannelPlugin, peer_id: str | None = None) -> dict[str, Any]:
        cfg = self.store.get_public_config(plugin.manifest)
        target = self.resolve_target_peer(plugin, peer_id)
        limit = max(1, min(10, int(cfg.get("briefing_card_limit", 5))))
        sent = self.send_feed_batch(plugin, target, scope="today", domain="", unrated_only=False, offset=0, limit=limit)
        self.store.log_delivery(plugin.manifest.id, target, "push_today", ref_id=f"limit={limit}")
        return {"ok": True, "channel_id": plugin.manifest.id, "peer_id": target, "limit": limit, "delivered": len(sent), "pushed_at": _now()}

    def push_markdown(
        self,
        plugin: ChannelPlugin,
        text: str,
        *,
        peer_id: str | None = None,
        kind: str = "topic_brief",
        ref_id: str = "",
        title: str = "",
        subtitle: str = "",
        tag: str = "",
    ) -> dict[str, Any]:
        body = (text or "").replace("\r", "").strip()
        if not body:
            raise WorkspaceError("简报内容为空，无法推送到手机", 400)
        target = self.resolve_target_peer(plugin, peer_id)
        lines = body.splitlines()
        head_title = title.strip()
        if lines and lines[0].startswith("# "):
            extracted = lines[0][2:].strip()
            head_title = head_title or extracted
            if extracted.startswith(head_title):
                lines = lines[1:]
                while lines and not lines[0].strip():
                    lines = lines[1:]
        head_sub = subtitle.strip()
        if lines and lines[0].startswith("> ") and (not head_sub or lines[0][2:].strip().startswith("归属专栏")):
            head_sub = head_sub or lines[0][2:].strip()
            lines = lines[1:]
        body = "\n".join(lines).strip() or body
        parts = _split_report(
            body, budget=_report_budget(plugin), max_tables=plugin.manifest.capabilities.max_tables_per_card
        ) or [body]
        if hasattr(plugin, "send_card"):
            from mica.channels.cards import CardDoc, CardTag

            base_title = f"📑 {head_title or '专题简报'}"
            tags = (CardTag(tag, "accent"),) if tag else ()
            msg_id = ""
            for idx, part_md in enumerate(parts, 1):
                card_title = f"{base_title}（{idx}/{len(parts)}）" if len(parts) > 1 else base_title
                card = CardDoc(
                    title=card_title,
                    subtitle=head_sub,
                    tone="info",
                    tags=tags,
                    markdown=part_md,
                    footer="内容未完，接下一条。" if idx < len(parts) else "来自 Mica 专题研究",
                    text_title=card_title,
                    text_meta=head_sub if idx == 1 else "",
                    hide_header_in_text=idx > 1,
                )
                msg_id = plugin.send_card(target, card) or msg_id
        else:
            msg_id = self._send_text_split(plugin, target, body)
        self.store.log_delivery(plugin.manifest.id, target, kind, ref_id=ref_id or msg_id)
        return {
            "ok": True,
            "channel_id": plugin.manifest.id,
            "channel_name": plugin.manifest.name,
            "peer_id": target,
            "message_id": msg_id,
            "pushed_at": _now(),
        }

    def send_feed_batch(
        self,
        plugin: ChannelPlugin,
        peer_id: str,
        *,
        scope: str = "today",
        domain: str = "",
        unrated_only: bool = False,
        offset: int = 0,
        limit: int = 5,
        exclude_cluster_ids: set[str] | None = None,
    ) -> list[str]:
        """下发一页信号并返回已展示的信号簇 ID，供主动推送去重。"""
        domains = self._active_domains()
        cid = plugin.manifest.id
        nav_only = plugin.manifest.capabilities.nav_list_cards
        header_view: BriefingHeaderView | None = None

        if scope == "today":
            briefing_data = self.state.briefing.today_briefing(domain=domain)
            if offset == 0 and not unrated_only:
                funnel = briefing_data.get("funnel") or {}
                today_stats = briefing_data.get("today_stats") or {}
                header_view = BriefingHeaderView(
                    day=str(briefing_data.get("day") or ""),
                    synthesis=str(briefing_data.get("synthesis") or ""),
                    domain_counts=dict(briefing_data.get("domain_counts") or {}),
                    scanned_sources=int(funnel.get("scanned_sources") or 0),
                    noise_filtered_pct=int(funnel.get("noise_filtered_pct") or 0),
                    distilled_count=int(funnel.get("distilled_count") or 0),
                    today_signal_count=int(today_stats.get("signal_count") or 0),
                    sleep_note=self._latest_sleep_note(),
                )
                if not nav_only:
                    plugin.render_and_send_briefing(peer_id, header_view)
            items = list(briefing_data.get("signals") or [])
            if not items:
                items = list(self.state.briefing.radar_clusters(domain=domain).get("clusters") or [])
                scope = "radar"
        else:
            items = list(self.state.briefing.radar_clusters(domain=domain).get("clusters") or [])

        excluded = {str(i) for i in (exclude_cluster_ids or ()) if i}
        if excluded:
            items = [s for s in items if str(s.get("id") or "") not in excluded]

        # 续翻同一浏览会话时按会话开始时的快照定位：评价、过滤或列表重排都不会让后面的条目前移
        peer_feed = self.store.get_peer_state(cid, peer_id).get("feed") or {}
        snapshot: list[str] | None = None
        if (
            offset > 0
            and not excluded
            and peer_feed.get("scope") == scope
            and peer_feed.get("domain") == domain
            and bool(peer_feed.get("unrated_only")) == unrated_only
            and isinstance(peer_feed.get("ids"), list)
        ):
            snapshot = [str(i) for i in peer_feed["ids"]]
        if snapshot is None:
            if unrated_only:
                items = [s for s in items if not s.get("user_verdict")]
            snapshot = [str(s.get("id") or "") for s in items]

        by_id = {str(s.get("id") or ""): s for s in items}
        total = len(snapshot)
        batch: list[dict[str, Any]] = []
        consumed = 0
        while True:
            page_ids = snapshot[offset + consumed : offset + consumed + limit]
            if not page_ids:
                break
            consumed += len(page_ids)
            for ident in page_ids:
                sig = by_id.get(ident) or self._hydrate_overlooked(ident)
                if sig is None or (unrated_only and sig.get("user_verdict")):
                    continue
                batch.append(sig)
            if batch:
                break

        if not batch and not nav_only:
            if excluded and offset == 0:
                return []  # 主动日报：头条已全部即时推送过，只保留简报头卡
            tip = "当前筛选条件下没有更多信号卡片。" if offset > 0 else "当前筛选条件下暂无信号卡片。"
            plugin.send_text(peer_id, tip)
            plugin.render_and_send_nav(
                peer_id,
                FeedNavView(
                    scope=scope,
                    domain=domain,
                    unrated_only=unrated_only,
                    offset=0,
                    shown=0,
                    total=total,
                    domains=domains,
                ),
            )
            return []

        nav = FeedNavView(
            scope=scope,
            domain=domain,
            unrated_only=unrated_only,
            offset=offset,
            shown=consumed,
            total=total,
            domains=domains,
        )
        feed = {
            "scope": scope,
            "domain": domain,
            "unrated_only": unrated_only,
            "next_offset": offset + consumed,
            "total": total,
            "ids": snapshot,
        }
        llm_on = self._llm_enabled(self.store.get_public_config(plugin.manifest))
        if nav_only:
            nav.briefing = header_view
            nav.signals = [
                self._to_signal_view(sig, slot=idx, llm_enabled=llm_on)
                for idx, sig in enumerate(batch, start=1)
            ]
            plugin.render_and_send_nav(peer_id, nav)
            slots = [self._signal_slot_entry(view, view.slot) for view in nav.signals]
            self.store.save_peer_state(cid, peer_id, {"slots": slots, "feed": feed})
            return [view.cluster_id for view in nav.signals]

        slots = []
        sent_ids: list[str] = []
        self.store.save_peer_state(cid, peer_id, {"slots": []})
        for idx, sig in enumerate(batch, start=1):
            view = self._to_signal_view(sig, slot=idx, llm_enabled=llm_on)
            entry = self._signal_slot_entry(view, idx)
            # 先登记槽位再发卡：一批中途失败时，已送达的卡片仍可按编号操作
            slots.append(entry)
            self.store.save_peer_state(cid, peer_id, {"slots": list(slots)})
            try:
                msg_id = plugin.render_and_send_signal(peer_id, view)
            except Exception:
                slots.pop()
                self.store.save_peer_state(cid, peer_id, {"slots": list(slots)})
                raise
            sent_ids.append(view.cluster_id)
            self._save_signal_context(cid, peer_id, msg_id, entry)

        self.store.save_peer_state(cid, peer_id, {"slots": slots, "feed": feed})
        plugin.render_and_send_nav(peer_id, nav)
        return sent_ids

    def send_inbox(self, plugin: ChannelPlugin, peer_id: str) -> None:
        res = self.state.inbox.list_items(limit=5)
        items = res.get("items") or []
        if not items:
            plugin.send_text(peer_id, "待审收件箱当前为空。")
            return
        cid = plugin.manifest.id
        slots: list[dict[str, Any]] = []
        self.store.save_peer_state(cid, peer_id, {"slots": []})
        for idx, item in enumerate(items, start=1):
            view = self._to_inbox_view(item, slot=idx)
            entry = {
                "slot": idx,
                "kind": "inbox",
                "item_ref": view.item_ref,
                "restricted": view.restricted,
                "title": view.title or "受限本地待审事项",
            }
            # 先登记槽位再发卡：一批中途失败时，已送达的卡片仍可按编号操作
            slots.append(entry)
            self.store.save_peer_state(cid, peer_id, {"slots": list(slots)})
            try:
                plugin.render_and_send_inbox(peer_id, view)
            except Exception:
                slots.pop()
                self.store.save_peer_state(cid, peer_id, {"slots": list(slots)})
                raise

    def _hydrate_overlooked(self, cluster_id: str) -> dict[str, Any] | None:
        """补取快照里已掉出当前列表的信号（如日报重排后让出头条）；已过滤的不再返回。"""
        with self.state.workspace.connection() as db:
            row = db.execute("SELECT * FROM signal_clusters WHERE id=? AND dismissed=0", (cluster_id,)).fetchone()
            if row is None:
                return None
            hydrated = self.state.briefing._hydrate_clusters(db, [row])
        return hydrated[0] if hydrated else None

    @staticmethod
    def _signal_slot_entry(view: SignalCardView, slot: int | None) -> dict[str, Any]:
        target_type = "candidate" if view.candidate_id else "signal_cluster"
        return {
            "slot": slot,
            "kind": "signal",
            "cluster_id": view.cluster_id,
            "candidate_id": view.candidate_id,
            "target_type": target_type,
            "target_id": view.candidate_id or view.cluster_id,
            "visibility": "public_source",
            "title": view.title,
            "source_url": view.source_url,
        }

    def _save_signal_context(
        self, channel_id: str, peer_id: str, message_id: str, entry: dict[str, Any],
    ) -> None:
        if message_id and entry["target_id"]:
            self.store.save_message_context(
                channel_id,
                message_id=message_id,
                root_id=message_id,
                peer_id=peer_id,
                target_type=entry["target_type"],
                target_id=entry["target_id"],
                visibility=entry["visibility"],
                title=entry["title"],
            )

    def _send_signal_detail(
        self, plugin: ChannelPlugin, peer_id: str, cluster_id: str, *, llm_enabled: bool,
    ) -> None:
        signal = self._hydrate_overlooked(cluster_id)
        if signal is None:
            plugin.send_text(peer_id, "该条信号已过滤或不存在。")
            return
        channel_id = plugin.manifest.id
        slot = next(
            (int(entry["slot"]) for entry in self._peer_slots(channel_id, peer_id)
             if entry.get("cluster_id") == cluster_id),
            None,
        )
        view = self._to_signal_view(signal, slot=slot, llm_enabled=llm_enabled)
        message_id = plugin.render_and_send_signal(peer_id, view)
        self._save_signal_context(channel_id, peer_id, message_id, self._signal_slot_entry(view, slot))

    def _peer_slots(self, channel_id: str, peer_id: str) -> list[dict[str, Any]]:
        return [e for e in (self.store.get_peer_state(channel_id, peer_id).get("slots") or []) if isinstance(e, dict)]

    def allocate_push_slot(self, plugin: ChannelPlugin, peer_id: str) -> int | None:
        """主动推送的信号卡在没有交互卡片的通道上要有编号才能评价、入库、精读。"""
        if plugin.manifest.capabilities.interactive_cards:
            return None
        def reserve(state: dict[str, Any]) -> dict[str, Any]:
            slots = list(state.get("slots") or [])
            slot = max((int(e.get("slot") or 0) for e in slots), default=0) + 1
            keep = int(runtime_config.get("channels", "peer_slot_keep"))
            return {"slots": [*slots, {"slot": slot}][-keep:]}

        state = self.store.save_peer_state(plugin.manifest.id, peer_id, reserve)
        return state["slots"][-1]["slot"]

    def register_signal_slot(self, plugin: ChannelPlugin, peer_id: str, view: SignalCardView, slot: int) -> None:
        """把一张已送达的信号卡追加到对端的编号槽位（沿用现有编号，只保留最近若干条）。"""
        cid = plugin.manifest.id
        keep = int(runtime_config.get("channels", "peer_slot_keep"))
        def register(state: dict[str, Any]) -> dict[str, Any]:
            slots = [entry for entry in state.get("slots", []) if entry.get("slot") != slot]
            slots.append(self._signal_slot_entry(view, slot))
            return {"slots": sorted(slots, key=lambda entry: int(entry["slot"]))[-keep:]}

        self.store.save_peer_state(cid, peer_id, register)

    def _claim_reading(self, key: tuple[str, str, str]) -> bool:
        with self._reading_lock:
            if key in self._reading_inflight:
                return False
            self._reading_inflight.add(key)
            return True

    def _release_reading(self, key: tuple[str, str, str]) -> None:
        with self._reading_lock:
            self._reading_inflight.discard(key)

    def _await_reading_report(
        self,
        source: ReadingSource,
        *,
        max_wait: float | None = None,
        interval: float | None = None,
    ) -> str:
        """等待别处持有的精读生成租约落库；租约已失效且没有结果时由本次任务重新生成。"""
        wait_sec = float(runtime_config.get("channels", "reading_wait_seconds")) if max_wait is None else max_wait
        pause = float(runtime_config.get("channels", "reading_poll_seconds")) if interval is None else interval
        deadline = time.monotonic() + wait_sec
        while True:
            view = self.state.reading_reports.get(source)
            md = str(view.get("markdown") or "")
            if view.get("status") == "ready" and md:
                return md
            if view.get("status") != "generating":
                retry = self.state.reading_reports.generate(source)
                return str(retry.get("markdown") or "") if retry.get("status") == "ready" else ""
            if time.monotonic() >= deadline:
                return ""
            time.sleep(pause)

    def _run_reading_job(
        self,
        plugin: ChannelPlugin,
        peer_id: str,
        cluster_id: str,
        candidate_id: str,
        *,
        slot: int | None = None,
    ) -> None:
        inflight: tuple[str, str, str] | None = None
        try:
            target_id = candidate_id
            if not target_id and cluster_id:
                sig = self._hydrate_cluster(cluster_id)
                members = (sig or {}).get("members") or []
                if members:
                    target_id = str(members[0].get("candidate_id") or "")
            if not target_id:
                plugin.send_text(peer_id, "该条信号暂未关联可精读的公开原文。")
                return

            # 同一端对同一篇的精读请求在途时不重复下发：连点「精读」只会收到一份报告
            key = (plugin.manifest.id, peer_id, target_id)
            if not self._claim_reading(key):
                return
            inflight = key

            cfg = self.store.get_public_config(plugin.manifest)
            llm_on = self._llm_enabled(cfg)

            # 第一步（0-Token、0 网络）：优先直出电脑端已贴回的外部伴读报告
            cand = self.state.reading_sources.candidate(target_id)
            ext = self.state.reading_sources.external_report("candidate", target_id)
            ext_md = (ext["external_report"] or {}).get("markdown", "").strip()

            if ext_md:
                source = SimpleNamespace(title=cand.title, url=cand.url, visibility="public_source")
                md = ext_md
            else:
                if not llm_on and not self._has_existing_reading_report(target_id):
                    plugin.send_text(peer_id, _LLM_DISABLED_READING_TIP)
                    return
                source = self.state.reading_sources.prepare(
                    "candidate", target_id, upgrade_excerpt=llm_on
                )
                if source.visibility != "public_source":
                    plugin.send_text(peer_id, "依据 P01 隐私红线，私有资料禁止通过外部 IM 生成与外发精读。")
                    return
                md = ""
                cached = self.state.reading_reports.get(source, saved_fallback=True)
                if cached.get("status") == "ready" and str(cached.get("markdown") or "").strip():
                    md = str(cached["markdown"]).strip()

                # 第二步：无现成伴读报告时，仅在 enable_builtin_llm 生效时复用既有 reading_reports.generate()
                if not md:
                    if not llm_on:
                        plugin.send_text(peer_id, _LLM_DISABLED_READING_TIP)
                        return
                    result = self.state.reading_reports.generate(source)
                    md = str(result.get("markdown") or "")
                    if result.get("status") != "ready":
                        # 别处（如网页伴读）正持有生成租约：等它落库再下发，不把「生成中」当成空报告
                        md = self._await_reading_report(source)
                    if not md:
                        plugin.send_text(peer_id, "这篇精读仍在生成中，请稍后重试，或先在 Mica 中打开原文查看。")
                        return
            if self.state.reading_sources.candidate(target_id).material_revision != cand.material_revision:
                plugin.send_text(peer_id, "原文已更新，请重新发起精读。")
                return
            self.state.usage.record_reading_completed(
                "candidate",
                target_id,
                visibility="public_source",
                release_id=str(cand.material_revision),
            )
            parts = _split_report(
                md,
                budget=_report_budget(plugin),
                max_tables=plugin.manifest.capabilities.max_tables_per_card,
            ) or [md]
            root_id = ""
            for idx, part_md in enumerate(parts, start=1):
                report_view = ReadingReportView(
                    candidate_id=target_id,
                    title=source.title,
                    domain="",
                    markdown=part_md,
                    source_url=source.url,
                    slot=slot,
                    part=idx,
                    parts_total=len(parts),
                    llm_enabled=llm_on,
                )
                msg_id = plugin.render_and_send_report(peer_id, report_view)
                if msg_id:
                    # 各段挂在同一条根消息下：引用回复任意一段都能定位到这篇
                    root_id = root_id or msg_id
                    self.store.save_message_context(
                        plugin.manifest.id,
                        message_id=msg_id,
                        root_id=root_id,
                        peer_id=peer_id,
                        target_type="candidate",
                        target_id=target_id,
                        visibility="public_source",
                        title=source.title,
                    )
            self.store.save_peer_state(
                plugin.manifest.id,
                peer_id,
                {
                    "active_reading": {
                        "target_type": "candidate",
                        "target_id": target_id,
                        "visibility": "public_source",
                        "title": source.title,
                    }
                },
            )
        except Exception as exc:
            LOGGER.warning("通道 %s 后台精读失败: %s", plugin.manifest.id, exc)
            plugin.send_text(peer_id, f"AI 精读失败：{exc}")
        finally:
            if inflight is not None:
                self._release_reading(inflight)

    def _apply_feedback(self, cluster_id: str, verdict: str, *, llm_enabled: bool = False) -> tuple[str, SignalCardView | None]:
        res = self.state.briefing.submit_feedback(cluster_id, verdict=verdict)
        sig = self._hydrate_cluster(cluster_id)
        final_verdict = str(res.get("verdict") or verdict)
        view = self._to_signal_view(sig, feedback_verdict=final_verdict, llm_enabled=llm_enabled) if sig else None
        label = VERDICT_LABELS.get(verdict, verdict)
        return f"已标记为「{label}」", view

    def _apply_restore(self, cluster_id: str, *, llm_enabled: bool = False) -> tuple[str, SignalCardView | None]:
        self.state.briefing.restore_signal(cluster_id)
        sig = self._hydrate_cluster(cluster_id)
        view = self._to_signal_view(sig, feedback_verdict="", llm_enabled=llm_enabled) if sig else None
        return "已撤销评价", view

    def _apply_keep(self, cluster_id: str, *, llm_enabled: bool = False) -> tuple[str, SignalCardView | None]:
        # 非画像领域（如手机投喂）：IM 上选不了领域/专题，不入库；留在发现页，由桌面端「存入智库」时再选。
        row = None
        with self.state.workspace.connection() as db:
            row = db.execute("SELECT domain FROM signal_clusters WHERE id=?", (cluster_id,)).fetchone()
        cluster_domain = str(row["domain"] or "").strip() if row else ""
        profile_domains = ((self.state.profiles.current() or {}).get("profile") or {}).get("domains") or []
        if cluster_domain and cluster_domain not in profile_domains:
            return "这条还没法直接入库：请在电脑端发现页「存入智库」时选择领域和专题", None
        # IM 端没有「先下载」入口，入库时自动取件
        res = self.state.briefing.keep_signal(cluster_id, require_original=False)
        self.state.reading_sources.link_kept_item("signal_cluster", cluster_id, res["item"])
        cand_id = res.pop("reading_candidate_id", None)
        mat_rev = res.pop("reading_material_revision", None)
        if not res.get("already_kept") and cand_id:
            self.state.usage.record_candidate_kept(cand_id, material_revision=mat_rev)
        sig = self._hydrate_cluster(cluster_id)
        view = self._to_signal_view(sig, kept_override=True, llm_enabled=llm_enabled) if sig else None
        msg = "此前已收入智库" if res.get("already_kept") else "已锚定并收入智库"
        return msg, view

    def _apply_snooze(self, item_ref: str) -> tuple[str, InboxItemView | None]:
        all_items = self.state.inbox.list_items(limit=5, show_all=True).get("items") or []
        matched = next((x for x in all_items if x.get("item_ref") == item_ref), None)
        self.state.inbox.snooze(item_ref, hours=24)
        view = self._to_inbox_view(matched, snoozed=True) if matched else None
        return "已延后 24 小时提醒", view

    def _ask_single_target(
        self,
        plugin: ChannelPlugin,
        peer_id: str,
        *,
        target_type: str,
        target_id: str,
        visibility: str,
        title: str,
        root_id: str,
        question: str,
        reply_to: str = "",
    ) -> None:
        if visibility != "public_source":
            plugin.send_text(peer_id, "依据 P01 隐私红线，私有资料禁止通过外部 IM 伴读追问。", reply_to=reply_to)
            return
        active_profile = self.state.profiles.current()
        self.state.usage.record_reader_followup(target_type, target_id, question)
        res = self.state.reader.ask(
            target_type,
            target_id,
            message=question,
            active_profile=active_profile,
        )
        reply_text = (res.get("assistant_message") or {}).get("content") or "（未生成有效回复）"
        sent_id = self._send_text_split(plugin, peer_id, reply_text, reply_to=reply_to)
        if sent_id:
            self.store.save_message_context(
                plugin.manifest.id,
                message_id=sent_id,
                root_id=root_id or reply_to or sent_id,
                peer_id=peer_id,
                target_type=target_type,
                target_id=target_id,
                visibility=visibility,
                title=title,
            )

    def _find_slot(self, channel_id: str, peer_id: str, slot_num: int) -> dict[str, Any] | None:
        peer_state = self.store.get_peer_state(channel_id, peer_id)
        for entry in peer_state.get("slots") or []:
            if isinstance(entry, dict) and int(entry.get("slot") or 0) == slot_num:
                return entry
        return None

    def _toggle_typing(self, plugin: ChannelPlugin, peer_id: str, typing: bool) -> None:
        if plugin.manifest.capabilities.typing_indicator and hasattr(plugin, "send_typing"):
            try:
                plugin.send_typing(peer_id, typing=typing)
            except Exception:
                pass

    def _send_clip_receipt(self, plugin: ChannelPlugin, peer_id: str, view: ClipReceiptView, *, reply_to: str = "") -> str:
        if hasattr(plugin, "render_and_send_clip_receipt"):
            return plugin.render_and_send_clip_receipt(peer_id, view, reply_to=reply_to)
        return plugin.send_text(peer_id, view.detail, reply_to=reply_to)

    def _run_send_pdf_job(self, plugin: ChannelPlugin, peer_id: str, cluster_id: str, candidate_id: str) -> None:
        if not hasattr(plugin, "send_file"):
            plugin.send_text(peer_id, "当前通道不支持文件直传，请在飞书使用「发 PDF」。")
            return
        try:
            target_id = candidate_id
            if not target_id and cluster_id:
                sig = self._hydrate_cluster(cluster_id)
                members = (sig or {}).get("members") or []
                if members:
                    target_id = str(members[0].get("candidate_id") or "")
            if not target_id:
                plugin.send_text(peer_id, "未找到对应的公开 PDF 候选条目。")
                return
            # P01 校验：仅放行 feed_candidates 中的公开来源条目，绝不外发本机私有资料
            with self.state.workspace.connection() as db:
                cand_row = db.execute("SELECT id FROM feed_candidates WHERE id=?", (target_id,)).fetchone()
            if cand_row is None:
                plugin.send_text(peer_id, "依据 P01 隐私红线，仅支持下发公开来源 PDF。")
                return
            papers = DiscoveryPapers(self.state.workspace)
            papers.download(target_id)
            paper = papers.read_download(target_id)
            max_pdf_bytes = int(runtime_config.get("channels", "feishu_max_pdf_bytes"))
            if len(paper.data) > max_pdf_bytes:
                plugin.send_text(peer_id, f"该公开 PDF 体积超过飞书 {max_pdf_bytes // (1024 * 1024)} MB 上限，已保存在电脑端资料库。")
                return
            msg_id = plugin.send_file(peer_id, paper.filename, paper.data)
            if msg_id:
                self.store.save_message_context(
                    plugin.manifest.id,
                    message_id=msg_id,
                    root_id=msg_id,
                    peer_id=peer_id,
                    target_type="candidate",
                    target_id=target_id,
                    visibility="public_source",
                    title=paper.title,
                )
        except WorkspaceError as exc:
            plugin.send_text(peer_id, f"PDF 下发未完成：{exc}")
        except Exception as exc:
            LOGGER.warning("通道 %s PDF 下发失败: %s", plugin.manifest.id, exc)
            plugin.send_text(peer_id, f"PDF 下发失败：{type(exc).__name__}")

    def _ingest_mobile_file(self, plugin: ChannelPlugin, msg: InboundMessage) -> None:
        downloader = getattr(plugin, "download_file", None)
        if downloader is None:
            plugin.send_text(msg.peer_id, "当前通道暂不支持下载文件附件。", reply_to=msg.message_id)
            return
        try:
            data = downloader(msg.message_id, msg.file_key)
            res = ingest_mobile_file(
                self.state, self.store,
                file_name=msg.file_name or "mobile_file",
                data=data, channel_id=plugin.manifest.id, note=msg.text,
            )
            plugin.send_text(
                msg.peer_id,
                f"📥 已存入电脑收件箱（默认私密，仅留本地）：《{res['title']}》",
                reply_to=msg.message_id,
            )
        except Exception as exc:
            plugin.send_text(msg.peer_id, f"文件存入收件箱失败：{exc}", reply_to=msg.message_id)

    def _local_public_search_reply(self, raw_query: str, *, limit: int = 5, supports_files: bool = True) -> str:
        """0-Token 本地公开库关键词检索（严守 P01，仅返回 public_source 条目与公开候选）。"""
        query = raw_query.strip()
        hits: list[tuple[str, str, str]] = []
        seen_titles: set[str] = set()
        if query:
            try:
                res = self.state.workspace.list_items(query=query[:120], topic="", offset=0)
                for it in res.get("items") or []:
                    if it.get("visibility") != "public_source":
                        continue
                    title = str(it.get("title") or it.get("filename") or "").strip()
                    if not title or title in seen_titles:
                        continue
                    seen_titles.add(title)
                    meta = " · ".join(p for p in (str(it.get("primary_topic") or ""), "公开智库") if p)
                    hits.append((title, meta, str(it.get("url") or "")))
                    if len(hits) >= limit:
                        break
            except Exception:
                pass
            if len(hits) < limit:
                terms = [t for t in query.split()[:4] if t]
                if terms:
                    try:
                        with self.state.workspace.connection() as db:
                            clauses = " AND ".join(["(title LIKE ? OR excerpt LIKE ?)"] * len(terms))
                            args: list[str] = []
                            for t in terms:
                                pat = f"%{t}%"
                                args.extend([pat, pat])
                            rows = db.execute(
                                f"SELECT title, url, excerpt FROM feed_candidates WHERE {clauses} ORDER BY seen_at DESC LIMIT ?",
                                (*args, limit - len(hits)),
                            ).fetchall()
                        for r in rows:
                            title = str(r["title"] or "").strip()
                            if not title or title in seen_titles:
                                continue
                            seen_titles.add(title)
                            excerpt = str(r["excerpt"] or "").strip().replace("\n", " ")[:70]
                            hits.append((title, excerpt or "公开采集", str(r["url"] or "")))
                    except Exception:
                        pass
        ingest_hint = "发送网页链接或文件将自动存入电脑收件箱" if supports_files else "发送网页链接或 PDF 链接将自动存入电脑收件箱"
        if hits:
            lines = [f"🔍 本地公开库检索「{query[:30]}」（0 Token，命中 {len(hits)} 条）："]
            for idx, (title, meta, url) in enumerate(hits, start=1):
                line = f"{idx}. {title}"
                if meta:
                    line += f"（{meta}）"
                if url:
                    line += f"\n   {url}"
                lines.append(line)
            lines.append(f"\n提示：当前未开启内置大模型对话；{ingest_hint}。")
            return "\n".join(lines)
        return (
            f"本地公开库未找到与「{query[:30]}」相关的条目（当前未开启内置大模型对话）。\n"
            f"{ingest_hint}，或发「帮助」查看可用指令。"
        )

    def _handle_mobile_urls(
        self, plugin: ChannelPlugin, msg: InboundMessage, urls: list[str], note: str, cfg: dict[str, Any],
    ) -> None:
        for raw_url in urls[:5]:
            res = ingest_mobile_url(
                self.state, self.store,
                raw_url=raw_url, title_hint=msg.title_hint, note=note, channel_id=plugin.manifest.id,
            )
            if res.get("track") == "rejected":
                plugin.send_text(msg.peer_id, f"链接未接收：{res.get('error') or '非法地址'}", reply_to=msg.message_id)
                continue
            status_tip = "已自动取回正文" if res.get("status") == "captured" else "待电脑伴读取回原文"
            note_tip = "，附言已保留" if note else ""
            view = ClipReceiptView(
                kind="inbox_link",
                title=str(res.get("title") or raw_url),
                url=str(res.get("url") or raw_url),
                note=note,
                clip_id=str(res.get("clip_id") or ""),
                detail=f"📥 已存入电脑收件箱（{status_tip}{note_tip}）：{res.get('title') or raw_url}",
            )
            self._send_clip_receipt(plugin, msg.peer_id, view, reply_to=msg.message_id)
        skipped = urls[5:]
        if skipped:
            lines = [f"单条消息最多处理 5 条链接，以下 {len(skipped)} 条未处理，请另发消息投喂："]
            lines.extend(f"- {u}" for u in skipped)
            plugin.send_text(msg.peer_id, "\n".join(lines), reply_to=msg.message_id)

    def handle_message(self, msg: InboundMessage) -> None:
        plugin = self.hub.get_plugin(msg.channel_id)
        if plugin is None:
            return
        if msg.event_id and not self.store.claim_event(msg.channel_id, msg.event_id):
            return

        cfg = self.store.get_public_config(plugin.manifest)
        if not cfg.get("enabled"):
            return
        if not self.is_authorized(cfg, chat_type=msg.chat_type, peer_id=msg.peer_id):
            self.hub.record_rejected(msg.channel_id, peer_id=msg.peer_id, chat_type=msg.chat_type)
            return

        if msg.context_token:
            self.store.save_peer_state(msg.channel_id, msg.peer_id, {"context_token": msg.context_token})

        self.hub.touch_event(msg.channel_id)
        if msg.msg_type not in ("text", "post", "interactive", "file"):
            self.hub.submit(
                plugin.send_text,
                msg.peer_id,
                "目前仅支持文本与链接分享；发送「帮助」查看可用命令。",
                reply_to=msg.message_id,
            )
            return

        if msg.msg_type == "file":
            if not msg.file_key:
                return
        elif not msg.text.strip() and not msg.urls:
            return

        self.hub.submit(self._process_message_safe, plugin, msg, cfg)

    def _process_message_safe(self, plugin: ChannelPlugin, msg: InboundMessage, cfg: dict[str, Any]) -> None:
        try:
            self._dispatch_message(plugin, msg, cfg)
        except WorkspaceError as exc:
            plugin.send_text(msg.peer_id, f"操作未完成：{exc}", reply_to=msg.message_id)
        except Exception as exc:
            LOGGER.exception("通道 %s 消息处理异常", plugin.manifest.id)
            plugin.send_text(msg.peer_id, f"处理异常：{type(exc).__name__}", reply_to=msg.message_id)

    def _register_default_intents(self) -> None:
        self.commands.register_intent("help", self._cmd_help, pre_control=True)
        self.commands.register_intent("inbox", self._cmd_inbox, pre_control=True)
        self.commands.register_intent("today", self._cmd_today)
        self.commands.register_intent("feed", self._cmd_feed)
        self.commands.register_intent("page_next", self._cmd_page_next)
        self.commands.register_intent("read", self._cmd_read)
        self.commands.register_slot_intent("slot_snooze", self._slot_snooze, inbox=True)
        self.commands.register_slot_intent("slot_url", self._slot_url)
        self.commands.register_slot_intent("slot_feedback", self._slot_feedback)
        self.commands.register_slot_intent("slot_restore", self._slot_restore)
        self.commands.register_slot_intent("slot_keep", self._slot_keep)
        self.commands.register_slot_intent("slot_read", self._slot_read)
        self.commands.register_slot_intent("slot_ask", self._slot_ask)

    def _cmd_help(self, ctx: IntentContext) -> None:
        ctx.plugin.render_and_send_help(
            ctx.msg.peer_id, self._build_help_view(ctx.plugin, ctx.cfg), reply_to=ctx.msg.message_id
        )

    def _cmd_inbox(self, ctx: IntentContext) -> None:
        self.send_inbox(ctx.plugin, ctx.msg.peer_id)

    def _cmd_today(self, ctx: IntentContext) -> None:
        self.send_feed_batch(
            ctx.plugin,
            ctx.msg.peer_id,
            scope="today",
            domain=str(ctx.params.get("domain") or ""),
            unrated_only=False,
            offset=0,
            limit=ctx.limit,
        )

    def _cmd_feed(self, ctx: IntentContext) -> None:
        self.send_feed_batch(
            ctx.plugin,
            ctx.msg.peer_id,
            scope="radar",
            domain=str(ctx.params.get("domain") or ""),
            unrated_only=bool(ctx.params.get("unrated_only")),
            offset=0,
            limit=ctx.limit,
        )

    def _cmd_page_next(self, ctx: IntentContext) -> None:
        peer_state = self.store.get_peer_state(ctx.cid, ctx.msg.peer_id)
        feed = peer_state.get("feed") or {}
        next_offset = int(feed.get("next_offset") or 0)
        total = int(feed.get("total") or 0)
        if total and next_offset >= total:
            ctx.plugin.send_text(
                ctx.msg.peer_id,
                "已经是最后一批了，发送「今日简报」或「信息流」重新查看。",
                reply_to=ctx.msg.message_id,
            )
            return
        self.send_feed_batch(
            ctx.plugin,
            ctx.msg.peer_id,
            scope=str(feed.get("scope") or "radar"),
            domain=str(feed.get("domain") or ""),
            unrated_only=bool(feed.get("unrated_only")),
            offset=next_offset,
            limit=ctx.limit,
        )

    def _cmd_read(self, ctx: IntentContext) -> None:
        ctx.plugin.send_text(ctx.msg.peer_id, "正在准备原文并生成 AI 精读报告…", reply_to=ctx.msg.message_id)
        self._toggle_typing(ctx.plugin, ctx.msg.peer_id, True)
        try:
            self._run_reading_job(ctx.plugin, ctx.msg.peer_id, "", str(ctx.params.get("candidate_id") or ""))
        finally:
            self._toggle_typing(ctx.plugin, ctx.msg.peer_id, False)

    def _slot_snooze(self, ctx: SlotContext) -> None:
        if ctx.entry.get("restricted"):
            ctx.plugin.send_text(
                ctx.msg.peer_id,
                "受限本地待审事项请直接在 Mica 网页工作区处理。",
                reply_to=ctx.msg.message_id,
            )
            return
        notice, _ = self._apply_snooze(str(ctx.entry.get("item_ref") or ""))
        ctx.plugin.send_text(ctx.msg.peer_id, f"[{ctx.slot_num}] {notice}", reply_to=ctx.msg.message_id)

    def _slot_url(self, ctx: SlotContext) -> None:
        title = str(ctx.entry.get("title") or "")
        url = str(ctx.entry.get("source_url") or "")
        reply = f"[{ctx.slot_num}] {title}\n原文链接：{url}" if url else f"[{ctx.slot_num}] {title}\n暂无可用原文链接。"
        ctx.plugin.send_text(ctx.msg.peer_id, reply, reply_to=ctx.msg.message_id)

    def _slot_feedback(self, ctx: SlotContext) -> None:
        cluster_id = str(ctx.entry.get("cluster_id") or "")
        title = str(ctx.entry.get("title") or "")
        notice, _ = self._apply_feedback(cluster_id, str(ctx.params.get("verdict") or ""))
        ctx.plugin.send_text(ctx.msg.peer_id, f"[{ctx.slot_num}] {notice}（{title}）", reply_to=ctx.msg.message_id)

    def _slot_restore(self, ctx: SlotContext) -> None:
        cluster_id = str(ctx.entry.get("cluster_id") or "")
        title = str(ctx.entry.get("title") or "")
        notice, _ = self._apply_restore(cluster_id)
        ctx.plugin.send_text(ctx.msg.peer_id, f"[{ctx.slot_num}] {notice}（{title}）", reply_to=ctx.msg.message_id)

    def _slot_keep(self, ctx: SlotContext) -> None:
        cluster_id = str(ctx.entry.get("cluster_id") or "")
        title = str(ctx.entry.get("title") or "")
        notice, _ = self._apply_keep(cluster_id)
        ctx.plugin.send_text(ctx.msg.peer_id, f"[{ctx.slot_num}] {notice}（{title}）", reply_to=ctx.msg.message_id)

    def _slot_read(self, ctx: SlotContext) -> None:
        cluster_id = str(ctx.entry.get("cluster_id") or "")
        candidate_id = str(ctx.entry.get("candidate_id") or "")
        title = str(ctx.entry.get("title") or "")
        ctx.plugin.send_text(
            ctx.msg.peer_id,
            f"正在为 [{ctx.slot_num}]《{title}》生成 AI 精读报告…",
            reply_to=ctx.msg.message_id,
        )
        self._toggle_typing(ctx.plugin, ctx.msg.peer_id, True)
        try:
            self._run_reading_job(ctx.plugin, ctx.msg.peer_id, cluster_id, candidate_id, slot=ctx.slot_num)
        finally:
            self._toggle_typing(ctx.plugin, ctx.msg.peer_id, False)

    def _slot_ask(self, ctx: SlotContext) -> None:
        if not ctx.llm_on:
            ctx.plugin.send_text(ctx.msg.peer_id, _LLM_DISABLED_ASK_TIP, reply_to=ctx.msg.message_id)
            return
        cluster_id = str(ctx.entry.get("cluster_id") or "")
        title = str(ctx.entry.get("title") or "")
        self._toggle_typing(ctx.plugin, ctx.msg.peer_id, True)
        try:
            self._ask_single_target(
                ctx.plugin,
                ctx.msg.peer_id,
                target_type=str(ctx.entry.get("target_type") or "signal_cluster"),
                target_id=str(ctx.entry.get("target_id") or cluster_id),
                visibility=str(ctx.entry.get("visibility") or "public_source"),
                title=title,
                root_id=ctx.msg.message_id,
                question=str(ctx.params.get("question") or ""),
                reply_to=ctx.msg.message_id,
            )
        finally:
            self._toggle_typing(ctx.plugin, ctx.msg.peer_id, False)

    def _run_control(self, plugin: ChannelPlugin, msg: InboundMessage, cmd: tuple[str, dict[str, Any]]) -> None:
        reply = self.control.execute(cmd[0], cmd[1], current_channel_id=plugin.manifest.id, peer_id=msg.peer_id)
        self._send_text_split(plugin, msg.peer_id, reply, reply_to=msg.message_id)

    def _dispatch_message(self, plugin: ChannelPlugin, msg: InboundMessage, cfg: dict[str, Any]) -> None:
        cid = plugin.manifest.id
        if msg.msg_type == "text" and msg.text.strip().startswith("工坊 "):
            from .studio_reports import command
            live = self.store.get_public_config(plugin.manifest)
            if live.get("enabled") and live.get("push_studio") and msg.chat_type == "dm" and msg.peer_id in live["allowed_peers"]:
                plugin.send_text(msg.peer_id, command(self.state, msg.text.strip()), reply_to=msg.message_id)
            return
        if msg.msg_type == "file" and msg.file_key:
            self._ingest_mobile_file(plugin, msg)
            return
        limit = max(1, min(10, int(cfg.get("briefing_card_limit", 5))))
        llm_on = self._llm_enabled(cfg)
        intent, params = classify_intent(text=msg.text, known_domains=self._active_domains())
        fast_cmd = self.control.parse_fast(msg.text, cid, peer_id=msg.peer_id)

        # 1. 高危二次确认与取消永远最先处理
        if fast_cmd is not None and fast_cmd[0] in ("ops.confirm", "ops.cancel"):
            self._run_control(plugin, msg, fast_cmd)
            return

        # 2. 手机链接投喂（0-Token 优先，保留附言）
        extracted_urls, note_text = extract_urls(msg.text)
        merged_urls = list(dict.fromkeys([*(msg.urls or []), *extracted_urls]))
        if merged_urls and not intent.startswith("slot_"):
            self._handle_mobile_urls(plugin, msg, merged_urls, note_text, cfg)
            return

        # 3. 引用回复已登记的信号/精读卡片：受 enable_builtin_llm 门控
        ctx = self.store.lookup_message_context(cid, msg.reply_to_id) or self.store.lookup_message_context(
            cid, msg.root_id
        )
        if ctx is not None and intent != "help" and not intent.startswith("slot_"):
            if not llm_on:
                plugin.send_text(msg.peer_id, _LLM_DISABLED_ASK_TIP, reply_to=msg.message_id)
                return
            self._toggle_typing(plugin, msg.peer_id, True)
            try:
                self._ask_single_target(
                    plugin,
                    msg.peer_id,
                    target_type=str(ctx["target_type"]),
                    target_id=str(ctx["target_id"]),
                    visibility=str(ctx["visibility"]),
                    title=str(ctx["title"]),
                    root_id=str(ctx["root_id"] or msg.message_id),
                    question=msg.text,
                    reply_to=msg.message_id,
                )
            finally:
                self._toggle_typing(plugin, msg.peer_id, False)
            return

        # 3.5 /skill 声明式技能查询命令（0-Token）
        skill_cmd = parse_skill_command(msg.text)
        if skill_cmd is not None:
            reply = handle_skill_command(self.state, skill_cmd)
            self._send_text_split(plugin, msg.peer_id, reply, reply_to=msg.message_id)
            return

        intent_ctx = IntentContext(
            plugin=plugin,
            msg=msg,
            cfg=cfg,
            cid=cid,
            limit=limit,
            llm_on=llm_on,
            params=params,
        )
        if self.commands.dispatch_pre_control_intent(intent, intent_ctx):
            return

        if fast_cmd is not None:
            self._run_control(plugin, msg, fast_cmd)
            return

        if self.commands.dispatch_intent(intent, intent_ctx):
            return

        # 编号槽位操作（适用于微信等纯文本端，亦兼容飞书）
        if intent.startswith("slot_"):
            slot_num = int(params.get("slot") or 0)
            entry = self._find_slot(cid, msg.peer_id, slot_num)
            if entry is None:
                plugin.send_text(
                    msg.peer_id,
                    f"未找到编号 [{slot_num}] 对应的近期项目；请先发送「今日简报」「信息流」或「待审」。",
                    reply_to=msg.message_id,
                )
                return

            slot_ctx = SlotContext(
                plugin=plugin,
                msg=msg,
                cid=cid,
                llm_on=llm_on,
                slot_num=slot_num,
                entry=entry,
                params=params,
            )
            if entry.get("kind") == "inbox":
                if not self.commands.dispatch_inbox_slot(intent, slot_ctx):
                    plugin.send_text(
                        msg.peer_id,
                        f"[{slot_num}] 为待审收件箱条目，支持指令：「{slot_num} 延后」。",
                        reply_to=msg.message_id,
                    )
                return

            if self.commands.dispatch_slot_intent(intent, slot_ctx):
                return

        # 未开启内置大模型时：纯文本不进收件箱，直接做 0-Token 本地公开库检索（严守 P01，不查私有资料）
        if not llm_on:
            reply = self._local_public_search_reply(msg.text, supports_files=getattr(plugin, "download_file", None) is not None)
            self._send_text_split(plugin, msg.peer_id, reply, reply_to=msg.message_id)
            return

        # 自然语言配置调度兜底（受 enable_builtin_llm 门控）
        if self.control.looks_like_control(msg.text):
            self._toggle_typing(plugin, msg.peer_id, True)
            try:
                llm_cmd = self.control.parse_llm(msg.text, cid)
                if llm_cmd is not None:
                    reply = self.control.execute(
                        llm_cmd[0], llm_cmd[1], current_channel_id=cid, peer_id=msg.peer_id
                    )
                    self._send_text_split(plugin, msg.peer_id, reply, reply_to=msg.message_id)
                    return
            finally:
                self._toggle_typing(plugin, msg.peer_id, False)

        # 自由提问：严格限定 public_source 全库有据问答（独立通道会话 `im:{cid}`）
        self._toggle_typing(plugin, msg.peer_id, True)
        try:
            active_profile = self.state.profiles.current()
            res = self.state.chat.send_message(
                f"im:{cid}",
                text=str(params.get("question") or msg.text),
                active_profile=active_profile,
                public_only=True,
            )
            assistant_msg = res.get("assistant_message") or {}
            reply = str(assistant_msg.get("content") or "（当前公开智库未找到相关证据）")
            citations = res.get("citations") or []
            if citations:
                refs = "\n".join(f"[{c['index']}] {c['title']}" for c in citations[:5])
                reply = f"{reply}\n\n参考来源：\n{refs}"
            self._send_text_split(plugin, msg.peer_id, reply, reply_to=msg.message_id)
        finally:
            self._toggle_typing(plugin, msg.peer_id, False)

    def handle_action(self, act: InboundAction) -> ActionResult:
        plugin = self.hub.get_plugin(act.channel_id)
        if plugin is None:
            return ActionResult("error", "未找到对应通道插件")

        cfg = self.store.get_public_config(plugin.manifest)
        if not act.peer_id or act.peer_id not in (cfg.get("allowed_peers") or []):
            self.hub.record_rejected(act.channel_id, peer_id=act.peer_id, chat_type="card")
            return ActionResult("error", f"未授权的 {plugin.manifest.peer_label} 操作")

        self.hub.touch_event(act.channel_id)
        limit = max(1, min(10, int(cfg.get("briefing_card_limit", 5))))
        payload = act.payload or {}

        try:
            if act.action == "studio":
                from .studio_reports import command
                if not cfg.get("enabled") or not cfg.get("push_studio"):
                    return ActionResult("error", "工坊通知未启用")
                text = f"工坊 {payload.get('op', '')} {payload.get('token', '')}"
                return ActionResult("info", command(self.state, text))
            if act.action == "cmd":
                cmd = str(payload.get("cmd") or "")
                if cmd == "inbox":
                    self.hub.submit(self.send_inbox, plugin, act.peer_id)
                else:
                    self.hub.submit(
                        self.send_feed_batch,
                        plugin,
                        act.peer_id,
                        scope="today",
                        domain="",
                        unrated_only=False,
                        offset=0,
                        limit=limit,
                    )
                return ActionResult("info", "正在下发内容到当前私聊…")

            if act.action == "feed":
                self.hub.submit(
                    self.send_feed_batch,
                    plugin,
                    act.peer_id,
                    scope=str(payload.get("scope") or "radar"),
                    domain=str(payload.get("domain") or ""),
                    unrated_only=bool(payload.get("unrated_only")),
                    offset=int(payload.get("offset") or 0),
                    limit=limit,
                )
                return ActionResult("info", "正在加载信号流卡片…")

            llm_on = self._llm_enabled(cfg)
            if act.action == "signal_detail":
                cluster_id = str(payload.get("cluster_id") or "")
                self.hub.submit(self._send_signal_detail, plugin, act.peer_id, cluster_id, llm_enabled=llm_on)
                return ActionResult("info", "正在发送该条信号的详情…")

            if act.action == "feedback":
                cid = str(payload.get("cluster_id") or "")
                verdict = str(payload.get("verdict") or "")
                notice, view = self._apply_feedback(cid, verdict, llm_enabled=llm_on)
                return ActionResult("success", notice, updated_view=view)

            if act.action == "restore":
                cid = str(payload.get("cluster_id") or "")
                notice, view = self._apply_restore(cid, llm_enabled=llm_on)
                return ActionResult("info", notice, updated_view=view)

            if act.action == "keep":
                cid = str(payload.get("cluster_id") or "")
                notice, view = self._apply_keep(cid, llm_enabled=llm_on)
                return ActionResult("success", notice, updated_view=view)

            if act.action == "snooze":
                item_ref = str(payload.get("item_ref") or "")
                notice, view = self._apply_snooze(item_ref)
                return ActionResult("info", notice, updated_view=view)

            if act.action == "read":
                cid = str(payload.get("cluster_id") or "")
                cand_id = str(payload.get("candidate_id") or "")
                self.hub.submit(self._run_reading_job, plugin, act.peer_id, cid, cand_id)
                return ActionResult("info", "正在获取伴读报告，稍后发给你…")

            if act.action == "send_pdf":
                cid = str(payload.get("cluster_id") or "")
                cand_id = str(payload.get("candidate_id") or "")
                self.hub.submit(self._run_send_pdf_job, plugin, act.peer_id, cid, cand_id)
                return ActionResult("info", "正在准备公开 PDF 并发送到当前私聊…")

            if act.action == "undo_clip":
                clip_id = str(payload.get("clip_id") or "")
                cand_id = str(payload.get("candidate_id") or "")
                if clip_id:
                    item = self.store.get_mobile_inbox_item(clip_id)
                    if item is None:
                        return ActionResult("warning", "该条目不存在或已撤回")
                    st = str(item.get("status") or "")
                    if st not in ("pending", "captured"):
                        if st == "dismissed":
                            return ActionResult("info", "该条目已在电脑端丢弃，无需撤回")
                        return ActionResult(
                            "warning",
                            "该条目已在电脑端入库，请前往电脑端「发现」或「智库」管理，不再从手机撤回",
                        )
                    removed = self.store.delete_mobile_inbox_item(clip_id)
                    return ActionResult("info" if removed else "warning", "已撤回该条手机投喂" if removed else "该条目不存在或已撤回")
                removed = False
                if cand_id:
                    with self.state.workspace.connection(write=True) as db:
                        cur = db.execute(
                            "DELETE FROM feed_candidates WHERE id=? AND source_id=?",
                            (cand_id, MOBILE_SUBMIT_SOURCE_ID),
                        )
                        removed = cur.rowcount == 1
                return ActionResult("info" if removed else "warning", "已撤回该条手机投喂" if removed else "该条目已处理或不存在")

            return ActionResult("warning", "未知卡片操作")
        except WorkspaceError as exc:
            return ActionResult("error", str(exc))
        except Exception as exc:
            LOGGER.exception("通道 %s 卡片回调处理异常", act.channel_id)
            return ActionResult("error", f"执行失败：{type(exc).__name__}")
