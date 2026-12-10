"""统一待办收件箱（SSOT 派生视图，§6.9）。

直接聚合各业务对象中待决策状态，仅持久化 InboxSnooze(item_ref, until)。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _now

RISK_WEIGHT = {"high": 3.0, "medium": 2.0, "low": 1.0}


class InboxService:
    def __init__(self, workspace: WorkspaceStore):
        self.workspace = workspace

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS inbox_snooze (
                    item_ref TEXT PRIMARY KEY,
                    until TEXT NOT NULL
                )"""
            )

    def snooze(self, item_ref: str, *, hours: int = 24) -> dict[str, Any]:
        if not item_ref.strip() or hours < 1 or hours > 720:
            raise WorkspaceError("延后参数无效", 422)
        until = (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat(
            timespec="microseconds"
        )
        with self.workspace.connection(write=True) as db:
            db.execute("INSERT OR REPLACE INTO inbox_snooze VALUES (?,?)", (item_ref, until))
        return {"item_ref": item_ref, "until": until}

    def list_items(
        self, *, limit: int = 5, show_all: bool = False, high_only: bool = False
    ) -> dict[str, Any]:
        now = _now()
        entries: list[dict[str, Any]] = []
        with self.workspace.connection() as db:
            snoozed = {
                r["item_ref"]: r["until"]
                for r in db.execute("SELECT item_ref, until FROM inbox_snooze WHERE until>?", (now,))
            }
            tables = {
                r[0]
                for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }

            # 1. 高/中危活文档影响提醒
            if "impact_notices" in tables:
                for r in db.execute(
                    "SELECT * FROM impact_notices WHERE status='open'"
                ).fetchall():
                    sev = r["severity"]
                    risk = "high" if sev == "high" else "medium"
                    ref = f"impact:{r['id']}"
                    entries.append(
                        {
                            "item_ref": ref,
                            "category": "impact_notice",
                            "title": f"定稿成果受影响（{sev}）",
                            "risk": risk,
                            "impact_score": RISK_WEIGHT[risk] * 2.0,
                            "what_to_decide": "审阅知识变化或撤权对已定稿产物的影响，决定生成修订草稿或声明仍然有效。",
                            "why_you": "命中已定稿成果的反向引用锚点。",
                            "consequence_if_ignored": "已定稿结论可能依据过时或撤回证据；不会自动改写原稿。",
                            "default_action_and_deadline": "高危提醒永不自动批准，保持待审。",
                            "route_hint": "outputs",
                            "target_id": r["output_id"],
                            "created_at": r["created_at"],
                        }
                    )

            # 2. 争议 Delta 知识页
            if "knowledge_pages" in tables:
                for r in db.execute(
                    "SELECT p.id, p.domain, kr.metadata FROM knowledge_pages p JOIN knowledge_revisions kr ON kr.revision_id=p.revision_id WHERE p.status='disputed'"
                ).fetchall():
                    meta = json.loads(r["metadata"])
                    ref = f"disputed:{r['id']}"
                    entries.append(
                        {
                            "item_ref": ref,
                            "category": "disputed_knowledge",
                            "title": f"存在冲突证据：{meta.get('title', r['id'])}",
                            "risk": "medium",
                            "impact_score": RISK_WEIGHT["medium"] * 1.5,
                            "what_to_decide": "核查冲突条件与双方原文证据，确认是否保留条件化并列或补充新证。",
                            "why_you": "Verification Gate 检测到相反或冲突证据。",
                            "consequence_if_ignored": "该条目仅作为争议记录展示，不作为已核实事实供回答或定稿。",
                            "default_action_and_deadline": "保持争议隔离状态，不自动升格。",
                            "route_hint": "library",
                            "target_id": r["id"],
                            "created_at": meta.get("updated_at", now),
                        }
                    )

            # 3. 锁定来源持续失败
            if "feed_sources" in tables:
                for r in db.execute(
                    "SELECT * FROM feed_sources WHERE locked=1 AND failures>=3"
                ).fetchall():
                    ref = f"source_fail:{r['id']}"
                    entries.append(
                        {
                            "item_ref": ref,
                            "category": "locked_source_failed",
                            "title": f"锁定来源连续失败：{r['title']}",
                            "risk": "medium",
                            "impact_score": RISK_WEIGHT["medium"] * 1.4,
                            "what_to_decide": "检查锁定权威源入口 URL、网络状态或切换为手工导入。",
                            "why_you": f"该锁定来源已连续失败 {r['failures']} 次（{r['last_error'] or '网络异常'}）。",
                            "consequence_if_ignored": "系统会指数退避，但绝不会自动删除锁定来源。",
                            "default_action_and_deadline": "保留锁定状态并指数退避。",
                            "route_hint": "discover",
                            "target_id": r["id"],
                            "created_at": r["last_run_at"] or now,
                        }
                    )

                # 待启用来源（试采通过未启用）
                for r in db.execute(
                    "SELECT * FROM feed_sources WHERE status='ready'"
                ).fetchall():
                    ref = f"source_ready:{r['id']}"
                    entries.append(
                        {
                            "item_ref": ref,
                            "category": "source_ready",
                            "title": f"待启用知识源：{r['title']}",
                            "risk": "low",
                            "impact_score": RISK_WEIGHT["low"] * 1.2,
                            "what_to_decide": "确认是否将试采通过的公开来源正式启用为周期采集。",
                            "why_you": "试采已通过安全与样本验证，等待正式授权。",
                            "consequence_if_ignored": "保持暂停，不触发自动周期采集。",
                            "default_action_and_deadline": "无自动强制启用。",
                            "route_hint": "discover",
                            "target_id": r["id"],
                            "created_at": r["sampled_at"] or now,
                        }
                    )

            # 4. 打扰治理提案
            if "delivery_proposals" in tables:
                for r in db.execute(
                    "SELECT * FROM delivery_proposals WHERE status='pending'"
                ).fetchall():
                    ref = f"proposal:{r['id']}"
                    entries.append(
                        {
                            "item_ref": ref,
                            "category": "delivery_proposal",
                            "title": r["title"],
                            "risk": "low",
                            "impact_score": RISK_WEIGHT["low"] * 1.1,
                            "what_to_decide": "确认是否将该 T0 规则降级为 T1 每日精选，以减少打扰。",
                            "why_you": r["reason"],
                            "consequence_if_ignored": "继续按原规则触发，不自动静默重要规则。",
                            "default_action_and_deadline": "保持等待确认。",
                            "route_hint": "settings",
                            "target_id": r["id"],
                            "created_at": r["created_at"],
                        }
                    )

            # 5. 待核对摘录资料（仅限用户主动导入的资料；AI 自动锚定的 L2 资料不作为待办打扰）
            if not high_only:
                for r in db.execute(
                    """SELECT r.metadata FROM items i JOIN item_revisions r ON r.revision_id=i.revision_id
                       WHERE json_extract(r.metadata,'$.status')='pending_review'
                         AND COALESCE(json_extract(r.metadata,'$.origin'),'user_provided')='user_provided'
                       ORDER BY i.updated_at DESC LIMIT 30"""
                ).fetchall():
                    meta = json.loads(r["metadata"])
                    ref = f"item:{meta['id']}"
                    entries.append(
                        {
                            "item_ref": ref,
                            "category": "pending_review_item",
                            "title": f"待核对原文摘录：{meta['title']}",
                            "risk": "low",
                            "impact_score": RISK_WEIGHT["low"],
                            "what_to_decide": "阅读本地原文并复制核对精确摘录，方可发布为 L3 权威知识或用于对外定稿。",
                            "why_you": "已导入本机但尚未完成摘录绑定。",
                            "consequence_if_ignored": "资料仅保存在本机参考库，不能作为对外定稿依据。",
                            "default_action_and_deadline": "保持本地待核对状态。",
                            "route_hint": "library",
                            "target_id": meta["id"],
                            "created_at": meta["updated_at"],
                        }
                    )

            # 6. 手机待整理条目（封闭链接兜底 + 关闭内置模型时的零前缀纯文本）
            if not high_only and "mobile_inbox_items" in tables:
                channel_names = {"feishu": "飞书", "weixin": "微信"}
                reason_labels = {
                    "wechat_mp_restricted": "微信公众号页面需本机浏览器验证",
                    "captcha_required": "目标站点触发人机验证",
                    "timeout": "自动抓取超时",
                    "access_denied": "目标站点拒绝自动访问",
                    "plain_text_capture": "手机端无前缀纯文本直收",
                }
                for r in db.execute(
                    "SELECT * FROM mobile_inbox_items WHERE kind='link' AND status IN ('pending', 'captured') ORDER BY updated_at DESC LIMIT 50"
                ).fetchall():
                    kind = str(r["kind"] or "link")
                    ch_name = channel_names.get(str(r["channel_id"] or ""), str(r["channel_id"] or "手机"))
                    reason_text = reason_labels.get(str(r["fail_reason"] or ""), "需在电脑端处理")
                    is_text = kind == "text"
                    m_status = str(r["status"] or "pending")
                    is_captured = (not is_text) and m_status == "captured"
                    raw_content = str(r["content"] or "")
                    title_raw = str(r["title_hint"] or "").strip() or (
                        str(r["content"] or "").strip()[:50] if is_text else str(r["url"] or "")
                    )
                    entries.append(
                        {
                            "item_ref": f"mobile_clip:{r['id']}",
                            "category": "mobile_clip",
                            "title": f"{'手机随手记' if is_text else ('待评价原文' if is_captured else '手机待补抓链接')}：{title_raw[:90]}",
                            "risk": "low",
                            "impact_score": RISK_WEIGHT["low"] * 1.15,
                            "what_to_decide": (
                                "确认是否转存为 Mica 笔记，或直接忽略清理。"
                                if is_text
                                else "用本机浏览器打开完成验证取回正文，或重试抓取 / 忽略。"
                            ),
                            "why_you": f"来自{ch_name}（{reason_text}）。",
                            "consequence_if_ignored": "仅保留在待办列表中，不会自动写入资料库或触发网络抓取。",
                            "default_action_and_deadline": "无自动动作，按需清理。",
                            "route_hint": "inbox",
                            "target_id": str(r["id"]),
                            "created_at": str(r["updated_at"] or r["created_at"] or now),
                            "mobile_kind": kind,
                            "mobile_status": m_status,
                            "url": str(r["raw_url"] or r["url"] or ""),
                            "content": raw_content[:260] if is_captured else raw_content,
                            "captured_char_count": len(raw_content) if is_captured else 0,
                            "channel_id": str(r["channel_id"] or ""),
                            "fail_reason": str(r["fail_reason"] or ""),
                        }
                    )

        visible = [
            e for e in entries
            if e["item_ref"] not in snoozed and (not high_only or e["risk"] in ("high", "medium"))
        ]
        visible.sort(key=lambda e: (e["impact_score"], e["created_at"]), reverse=True)
        capped = visible if show_all else visible[: max(1, min(limit, 5))]
        return {
            "items": capped,
            "total": len(visible),
            "snoozed_count": len(entries) - len(visible),
            "truncated": len(visible) > len(capped),
        }
