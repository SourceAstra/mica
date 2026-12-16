"""智库文档 AI 深度伴读服务：面向工程师对英文论文/原始资料/知识页做技术细节拆解、通俗解读与追问。

提示词（system_prompt 与追问预设）来自 reader_prompts 双层配置（内置常量 +
工作区根 reader_prompts.toml 覆盖层），放同名文件即可覆盖，保存即热生效；详见 reader_prompts.py。
"""

from __future__ import annotations

from typing import Any, Callable, Iterator

from mica.knowledge.reader_prompts import (
    TASTE_PROFILE_LABELS,
    prompts_for,
    render_prompt,
    render_system_prompt,
)
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.retrieval_evidence import bound_context, item_context, scoped_context
from mica.knowledge.settings import SettingsStore
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _now


def _bound_domain(workspace: WorkspaceStore, topic: object) -> str:
    """领域由专题绑定派生；未绑定返回空串。"""
    if not topic:
        return ""
    with workspace.connection() as db:
        row = db.execute("SELECT domain FROM library_topics WHERE topic=?", (str(topic),)).fetchone()
        return str(row[0]) if row else ""


class DocumentReaderService:
    def __init__(
        self,
        workspace: WorkspaceStore,
        knowledge: KnowledgeStore,
        settings: SettingsStore,
        *,
        taste_context: Callable[[], dict[str, Any]],
    ):
        self.workspace = workspace
        self.knowledge = knowledge
        self.settings = settings
        self.taste_context = taste_context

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

    def _reading_char_cap(self) -> int:
        app_cfg = (self.settings.get_model_pool().get("app_configs") or {}).get("reading") or {}
        return max(4000, int(app_cfg.get("max_item_chars") or 80000))

    def _load_context(self, target_type: str, target_id: str, query: str = "") -> dict[str, Any]:
        from mica.knowledge.reading_sources import ReadingSources

        rs = ReadingSources(self.workspace)
        doc_kind = rs.doc_kind(target_type, target_id)
        cap = self._reading_char_cap()
        if target_type == "candidate":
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
                "body_text": body[:cap],
                "doc_kind": doc_kind,
            }

        if target_type == "item":
            doc = self.workspace.get_item(target_id)
            item = doc["item"]
            return {
                "title": item.get("title") or target_id,
                "domain": _bound_domain(self.workspace, item.get("primary_topic")),
                "visibility": item.get("visibility", "local_only"),
                "conditions": "",
                **item_context(self.workspace, doc, query, cap),
                "doc_kind": doc_kind,
            }
        detail = self.knowledge.get(target_id)
        entry = detail["entry"]
        if entry.get("evidence_status") == "unavailable" or entry.get("status") == "retracted":
            raise WorkspaceError("知识页已撤回或证据失效", 409)
        source_id = entry.get("source_item_id")
        context = scoped_context(self.workspace, f"page:{target_id}", entry["revision_id"],
                                 detail.get("markdown") or "", query, cap // 2 if source_id else cap)
        if source_id:
            budget = cap - len(context["body_text"]) - 50
            original = bound_context(self.workspace, entry, query, budget)
            context["body_text"] += "\n--- 绑定原文节选 ---\n" + original.pop("body_text")
            context["source_context"] = original
        return {
            "title": entry.get("title") or target_id,
            "domain": _bound_domain(self.workspace, entry.get("primary_topic")),
            "visibility": entry.get("visibility", "local_only"),
            "conditions": entry.get("conditions") or "",
            **context,
            "doc_kind": doc_kind,
        }

    def _prompts(self) -> dict[str, Any]:
        """加载双层提示词配置（内置常量 + 工作区根 reader_prompts.toml 覆盖层，覆盖文件热生效）。"""
        return prompts_for(self.workspace)

    def list_presets(self) -> list[dict[str, Any]]:
        """追问预设清单（供前端渲染按钮，顺序即内置配置顺序，用户新增的预设追加在后）。"""
        return [
            {"id": pid, "label": p["label"], "followup": p["followup"]}
            for pid, p in self._prompts()["presets"].items()
        ]

    def preset_prompt(self, preset: str, *, config: dict[str, Any] | None = None) -> tuple[str, str]:
        entry = (config if config is not None else self._prompts())["presets"].get(preset)
        if entry is None:
            raise WorkspaceError("无效的精读指令预设", 422)
        instruction = entry["instruction"]
        if "{taste_context}" in instruction:
            context = self.taste_context()
            fields = {key: context[key] for key in TASTE_PROFILE_LABELS}
            fields["topics"] = [f"{t['name']}(深度 {t['depth_floor']:g})" for t in context["topics"]]
            lines = [f"{label}：{'、'.join(fields[key])}" for key, label in TASTE_PROFILE_LABELS.items() if fields[key]]
            instruction = render_prompt(instruction, {"taste_context": "\n".join(lines)})
        return entry["label"], instruction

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
        prompts_cfg = self._prompts()
        user_display = message.strip()
        prompt_text = user_display
        if preset:
            label, instr = self.preset_prompt(preset, config=prompts_cfg)
            user_display = user_display or label
            prompt_text = f"{instr}\n\n{message.strip()}" if message.strip() else instr
        if not prompt_text:
            raise WorkspaceError("请输入你想向 AI 追问的文档问题", 422)

        ctx = self._load_context(target_type, target_id, message)
        has_local_only = ctx["visibility"] != "public_source"
        prof = (active_profile or {}).get("profile") or {}
        role_hint = str(prof.get("role") or "资深技术研发工程师").strip()
        domains_hint = "、".join(prof.get("domains") or []) or ctx["domain"]

        context_block = f"=== 文档标题：{ctx['title']}（领域：{ctx['domain']}） ===\n"
        if ctx["conditions"]:
            context_block += f"=== 适用条件：{ctx['conditions']} ===\n"
        context_block += f"\n{ctx['body_text']}"
        system_prompt = render_system_prompt(
            prompts_cfg[f"system_prompt_{ctx['doc_kind']}"],
            role_hint=role_hint,
            domains_hint=domains_hint,
            context_block=context_block,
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
        ctx: dict[str, Any],
    ) -> dict[str, Any]:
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
        return {
            "user_message": user_msg, "assistant_message": assistant_msg,
            "model_uid": model_uid, "duration_ms": duration_ms,
            **{k: ctx[k] for k in ("visibility", "domain", "match_mode", "evidence", "source_context") if k in ctx},
        }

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
        return self._save_chat_turn(
            target_type, target_id, user_display, res["reply"], res["model_uid"], res["duration_ms"], ctx
        )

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
        yield {
            "type": "done",
            **self._save_chat_turn(target_type, target_id, user_display, reply, active_model, duration_ms, ctx),
        }
