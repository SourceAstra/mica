"""智库文档 AI 深度伴读服务：面向工程师对英文论文/原始资料/知识页做技术细节拆解、通俗解读与追问。"""

from __future__ import annotations

import json
from typing import Any, Iterator

from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.settings import SettingsStore
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _now

READER_PRESETS: dict[str, tuple[str, str]] = {
    "deep_breakdown": (
        "一键技术精读",
        "请用一线工程师易读的中文对这篇文章做结构化深度精读：\n"
        "1. **解决什么核心痛点**：面临的物理/系统/算法瓶颈是什么；\n"
        "2. **核心机制与技术细节**：分模块拆解关键设计（英文专业术语请保留原词并解释）；\n"
        "3. **关键量化数据与实验条件**：提炼基线对比、收益幅度与测试约束；\n"
        "4. **潜在边界与工程落地疑问**：哪些假设很强、实际部署会遇到什么坑。",
    ),
    "plain_language": (
        "工程师大白话讲透",
        "请脱离论文晦涩八股，用最直观的工程类比和大白话把这篇文章讲透："
        "它本质上改了什么地方？为什么以前做不到、现在能做到？有什么直观代价或取舍？",
    ),
    "formulas_metrics": (
        "拆解细节、参数与边界",
        "请重点拆解文中所有关键技术参数、架构细节、算法流程/公式含义、实验配置以及结论成立的边界条件。"
        "若原文未给出某些细节，请明确指出缺失，不要臆测。",
    ),
    "engineering_tradeoffs": (
        "工程落地权衡与对比",
        "请站在工程实践/系统架构师视角评估该方案的落地可行性：对比传统做法在时延、吞吐、成本、复杂度、兼容性上的得失与适用场景。",
    ),
}


class DocumentReaderService:
    def __init__(
        self,
        workspace: WorkspaceStore,
        knowledge: KnowledgeStore,
        settings: SettingsStore,
    ):
        self.workspace = workspace
        self.knowledge = knowledge
        self.settings = settings

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS document_reader_chats (
                    id TEXT PRIMARY KEY,
                    target_type TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    model TEXT NOT NULL DEFAULT '',
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_reader_chats_target ON document_reader_chats(target_type, target_id, created_at)"
            )

    def list_chat(self, target_type: str, target_id: str) -> list[dict[str, Any]]:
        if target_type not in ("candidate", "item", "knowledge_page"):
            raise WorkspaceError("伴读目标类型无效", 422)
        with self.workspace.connection() as db:
            rows = db.execute(
                "SELECT * FROM document_reader_chats WHERE target_type=? AND target_id=? ORDER BY created_at ASC",
                (target_type, target_id),
            ).fetchall()
        return [dict(r) for r in rows]

    def clear_chat(self, target_type: str, target_id: str) -> dict[str, Any]:
        if target_type not in ("candidate", "item", "knowledge_page"):
            raise WorkspaceError("伴读目标类型无效", 422)
        with self.workspace.connection(write=True) as db:
            db.execute(
                "DELETE FROM document_reader_chats WHERE target_type=? AND target_id=?",
                (target_type, target_id),
            )
        return {"cleared": True}

    def _load_context(self, target_type: str, target_id: str) -> dict[str, Any]:
        if target_type == "candidate":
            from mica.knowledge.reading_sources import ReadingSources

            rs = ReadingSources(self.workspace)
            cand = rs.candidate(target_id)
            captured = rs.captured_candidate(target_id)
            body = ""
            if captured:
                try:
                    body = self.workspace.read_object(captured.text_hash).decode("utf-8", errors="replace").strip()
                except WorkspaceError:
                    body = ""
            if not body:
                body = cand.excerpt
            with self.workspace.connection() as db:
                row = db.execute(
                    "SELECT s.domain FROM feed_candidates c JOIN feed_sources s ON s.id=c.source_id WHERE c.id=?",
                    (target_id,),
                ).fetchone()
            return {
                "title": cand.title or target_id,
                "domain": row["domain"] if row else "",
                "visibility": "public_source",
                "conditions": "",
                "body_text": body[:28000],
            }
        if target_type == "item":
            doc = self.workspace.get_item(target_id)
            item = doc["item"]
            text = (doc.get("text") or "").strip()
            return {
                "title": item.get("title") or target_id,
                "domain": item.get("domain") or "",
                "visibility": item.get("visibility", "local_only"),
                "conditions": "",
                "body_text": text[:24000] if text else (item.get("summary") or item.get("excerpt") or ""),
            }
        detail = self.knowledge.get(target_id)
        entry = detail["entry"]
        parts = [detail.get("markdown") or ""]
        source_id = entry.get("source_item_id")
        if source_id:
            try:
                src = self.workspace.get_item(source_id)
                raw_text = (src.get("text") or "").strip()
                if raw_text:
                    parts.append(f"\n--- 绑定原始资料全文节选 ---\n{raw_text[:20000]}")
            except WorkspaceError:
                pass
        return {
            "title": entry.get("title") or target_id,
            "domain": entry.get("domain") or "",
            "visibility": entry.get("visibility", "local_only"),
            "conditions": entry.get("conditions") or "",
            "body_text": "\n".join(p for p in parts if p)[:25000],
        }

    def _prepare_ask(
        self,
        target_type: str,
        target_id: str,
        *,
        message: str = "",
        preset: str = "",
        active_profile: dict[str, Any] | None = None,
    ) -> tuple[str, str, list[dict[str, str]], bool, dict[str, Any]]:
        if target_type not in ("candidate", "item", "knowledge_page"):
            raise WorkspaceError("伴读目标类型无效", 422)
        user_display = message.strip()
        prompt_text = user_display
        if preset:
            if preset not in READER_PRESETS:
                raise WorkspaceError("无效的精读指令预设", 422)
            label, instr = READER_PRESETS[preset]
            user_display = user_display or label
            prompt_text = f"{instr}\n\n{message.strip()}" if message.strip() else instr
        if not prompt_text:
            raise WorkspaceError("请输入你想向 AI 追问的文档问题", 422)

        ctx = self._load_context(target_type, target_id)
        has_local_only = ctx["visibility"] != "public_source"
        prof = (active_profile or {}).get("profile") or {}
        role_hint = str(prof.get("role") or "资深技术研发工程师").strip()
        domains_hint = "、".join(prof.get("domains") or []) or ctx["domain"]

        system_prompt = (
            f"你是 Mica 智库专属「技术伴读工程师」，正在协助一位背景为【{role_hint}】（关注：{domains_hint}）的用户精读以下资料。\n"
            "原则：\n"
            "1. 严格以提供的文档内容为依据，讲清原理、关键机制、量化数据、约束与工程权衡；英文术语保留原词并给出中文精准解释；\n"
            "2. 文档中未提及的实验数据或实现细节，必须直言「原文未明确提及」，严禁杜撰；\n"
            "3. 使用清晰的分点 Markdown 排版，让工程师一眼读懂。\n\n"
            f"=== 文档标题：{ctx['title']}（领域：{ctx['domain']}） ===\n"
            + (f"=== 适用条件：{ctx['conditions']} ===\n" if ctx["conditions"] else "")
            + f"\n{ctx['body_text']}"
        )

        history = self.list_chat(target_type, target_id)[-10:]
        messages = [
            {"role": m["role"], "content": m["content"]}
            for m in history
            if m["role"] in ("user", "assistant")
        ]
        messages.append({"role": "user", "content": prompt_text})
        return user_display, system_prompt, messages, has_local_only, ctx

    def _save_chat_turn(
        self,
        target_type: str,
        target_id: str,
        user_display: str,
        reply: str,
        model_uid: str,
        duration_ms: int,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        user_msg = {
            "id": _id(),
            "target_type": target_type,
            "target_id": target_id,
            "role": "user",
            "content": user_display,
            "model": "",
            "duration_ms": 0,
            "created_at": _now(),
        }
        assistant_msg = {
            "id": _id(),
            "target_type": target_type,
            "target_id": target_id,
            "role": "assistant",
            "content": reply,
            "model": model_uid,
            "duration_ms": duration_ms,
            "created_at": _now(),
        }
        with self.workspace.connection(write=True) as db:
            for msg in (user_msg, assistant_msg):
                db.execute(
                    "INSERT INTO document_reader_chats VALUES (?,?,?,?,?,?,?,?)",
                    (
                        msg["id"],
                        msg["target_type"],
                        msg["target_id"],
                        msg["role"],
                        msg["content"],
                        msg["model"],
                        msg["duration_ms"],
                        msg["created_at"],
                    ),
                )
        return user_msg, assistant_msg

    def ask(
        self,
        target_type: str,
        target_id: str,
        *,
        message: str = "",
        preset: str = "",
        model_uid: str = "",
        active_profile: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        user_display, system_prompt, messages, has_local_only, ctx = self._prepare_ask(
            target_type, target_id, message=message, preset=preset, active_profile=active_profile
        )
        res = self.settings.invoke_pool_model(
            app="reading",
            model_uid=model_uid,
            system=system_prompt,
            messages=messages,
            has_local_only=has_local_only,
        )
        user_msg, assistant_msg = self._save_chat_turn(
            target_type, target_id, user_display, res["reply"], res["model_uid"], res["duration_ms"]
        )
        return {
            "user_message": user_msg,
            "assistant_message": assistant_msg,
            "model_uid": res["model_uid"],
            "duration_ms": res["duration_ms"],
            "visibility": ctx["visibility"],
            "domain": ctx["domain"],
        }

    def stream_ask(
        self,
        target_type: str,
        target_id: str,
        *,
        message: str = "",
        preset: str = "",
        model_uid: str = "",
        active_profile: dict[str, Any] | None = None,
    ) -> Iterator[dict[str, Any]]:
        user_display, system_prompt, messages, has_local_only, ctx = self._prepare_ask(
            target_type, target_id, message=message, preset=preset, active_profile=active_profile
        )
        active_model = model_uid
        reply = ""
        duration_ms = 0
        for ev in self.settings.stream_pool_model(
            app="reading",
            model_uid=model_uid,
            strict_model=bool(model_uid),
            system=system_prompt,
            messages=messages,
            has_local_only=has_local_only,
        ):
            if ev["type"] == "start":
                active_model = ev["model_uid"]
                yield {"type": "meta", "model_uid": active_model, "user_display": user_display}
            elif ev["type"] == "delta":
                yield {"type": "delta", "text": ev["text"]}
            elif ev["type"] == "done":
                reply = ev["reply"]
                active_model = ev["model_uid"]
                duration_ms = ev["duration_ms"]
        user_msg, assistant_msg = self._save_chat_turn(
            target_type, target_id, user_display, reply, active_model, duration_ms
        )
        yield {
            "type": "done",
            "user_message": user_msg,
            "assistant_message": assistant_msg,
            "model_uid": active_model,
            "duration_ms": duration_ms,
            "visibility": ctx["visibility"],
            "domain": ctx["domain"],
        }
