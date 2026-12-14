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
from mica.knowledge.settings import SettingsStore
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _now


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

    def _load_context(self, target_type: str, target_id: str, query: str = "") -> dict[str, Any]:
        from mica.knowledge.reading_sources import ReadingSources

        rs = ReadingSources(self.workspace)
        doc_kind = rs.doc_kind(target_type, target_id)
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
                "body_text": body[:28000],
                "doc_kind": doc_kind,
            }
        def focused_text(doc_key: str, text: str, budget: int) -> str:
            if not query.strip() or len(text) <= budget:
                return text[:budget]
            from mica.search.pipeline import get_search_runtime
            from mica.search.port import RetrievalFilter
            rt = get_search_runtime(self.workspace)
            rt.coordinator.ensure_indexed(sync_relations=False)
            result = rt.pipeline.search_chunks(
                query, RetrievalFilter(doc_keys=(doc_key,), scope="all"), limit=3, max_excerpt_chars=2200,
            )
            excerpts = list(dict.fromkeys(h.excerpt for h in result.hits if h.doc_key == doc_key and h.excerpt))
            if not excerpts:
                return text[:budget]
            tail = "\n\n原文相关段落\n" + "\n\n".join(excerpts)
            return text[:max(0, budget - len(tail))] + tail[:budget]

        if target_type == "item":
            doc = self.workspace.get_item(target_id)
            item = doc["item"]
            if item.get("withdrawn") or item.get("status") == "withdrawn":
                raise WorkspaceError("资料已撤回授权", 409)
            text = (doc.get("text") or "").strip()
            return {
                "title": item.get("title") or target_id,
                "domain": item.get("domain") or "",
                "visibility": item.get("visibility", "local_only"),
                "conditions": "",
                "body_text": focused_text(f"item:{target_id}", text, 24000) if text else (item.get("summary") or item.get("excerpt") or ""),
                "doc_kind": doc_kind,
            }
        detail = self.knowledge.get(target_id)
        entry = detail["entry"]
        if entry.get("evidence_status") == "unavailable" or entry.get("status") == "retracted":
            raise WorkspaceError("知识页已撤回或证据失效", 409)
        source_id = entry.get("source_item_id")
        parts = [focused_text(f"page:{target_id}", detail.get("markdown") or "", 12500 if source_id else 25000)]
        if source_id:
            try:
                src = self.workspace.get_item(source_id)
                raw_text = (src.get("text") or "").strip()
                if raw_text and src["item"].get("status") != "withdrawn":
                    budget = min(20000, 24950 - len(parts[0]))
                    parts.append("\n--- 绑定原始资料全文节选 ---\n" + focused_text(f"item:{source_id}", raw_text, budget))
            except WorkspaceError:
                pass
        return {
            "title": entry.get("title") or target_id,
            "domain": entry.get("domain") or "",
            "visibility": entry.get("visibility", "local_only"),
            "conditions": entry.get("conditions") or "",
            "body_text": "\n".join(p for p in parts if p)[:25000],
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
