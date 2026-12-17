"""智库全库多轮科研对话与有据检索服务：面向全局研究提问、引用溯源与多轮深度推导。"""

from __future__ import annotations

import json
import re
from typing import Any

from mica.config import runtime_config
from mica.knowledge.relations import library_stats_snapshot
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.retrieval_evidence import citation, record_citation
from mica.search.pipeline import RetrievalPipeline, get_search_runtime
from mica.search.port import RetrievalFilter
from mica.knowledge.settings import SettingsStore
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _json, _now

_COUNT_QUERY_RE = re.compile(
    r"(?:(?:有|收录了?|存了?|共(?:有|收录了?)?)\s*(?:多少|几)\s*(?:篇|个|份|条)?\s*(?:文章|文档|资料|文献|知识页)"
    r"|(?:文章|文档|资料|文献)\s*(?:总数|数量|有多少|有几篇))"
)
_ANALYSIS_HINT_RE = re.compile(
    r"对比|比较|分析|总结|梳理|介绍|推荐|列出|哪些|什么|为什么|如何|怎么|区别|差异|观点|结论|润色|生成|帮我"
)


class ResearchChatService:
    def __init__(
        self,
        workspace: WorkspaceStore,
        knowledge: KnowledgeStore,
        settings: SettingsStore,
        usage: Any = None,
        retrieval: RetrievalPipeline | None = None,
        retrieval_getter: Any = None,
    ):
        self.workspace = workspace
        self.knowledge = knowledge
        self.settings = settings
        self.usage = usage
        self._retrieval = retrieval
        self._retrieval_getter = retrieval_getter

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute(
                """CREATE TABLE IF NOT EXISTS research_chat_sessions (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    scope_domain TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS research_chat_messages (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL REFERENCES research_chat_sessions(id) ON DELETE CASCADE,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    citations_json TEXT NOT NULL DEFAULT '[]',
                    model TEXT NOT NULL DEFAULT '',
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_research_chat_msgs ON research_chat_messages(session_id, created_at ASC)"
            )

    @staticmethod
    def _session_view(row: Any, msg_count: int = 0) -> dict[str, Any]:
        return {
            "id": row["id"],
            "title": row["title"],
            "scope_domain": row["scope_domain"] or "",
            "message_count": msg_count,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _message_view(row: Any) -> dict[str, Any]:
        try:
            citations = json.loads(row["citations_json"] or "[]")
        except Exception:
            citations = []
        return {
            "id": row["id"],
            "session_id": row["session_id"],
            "role": row["role"],
            "content": row["content"],
            "citations": citations if isinstance(citations, list) else [],
            "model": row["model"] or "",
            "duration_ms": row["duration_ms"] or 0,
            "created_at": row["created_at"],
        }

    def list_sessions(self, *, limit: int = 50) -> list[dict[str, Any]]:
        lim = max(1, min(100, int(limit or 50)))
        with self.workspace.connection() as db:
            rows = db.execute(
                """SELECT s.*, (
                       SELECT COUNT(*) FROM research_chat_messages m WHERE m.session_id=s.id
                   ) AS msg_count
                   FROM research_chat_sessions s
                   ORDER BY s.updated_at DESC, s.created_at DESC
                   LIMIT ?""",
                (lim,),
            ).fetchall()
        return [self._session_view(r, int(r["msg_count"] or 0)) for r in rows]

    def create_session(
        self, *, title: str = "", scope_domain: str = ""
    ) -> dict[str, Any]:
        ts = _now()
        sid = _id()
        clean_title = (title or "").strip()[:80] or "新科研对话"
        clean_domain = (scope_domain or "").strip()[:120]
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT INTO research_chat_sessions(id,title,scope_domain,created_at,updated_at) VALUES (?,?,?,?,?)",
                (sid, clean_title, clean_domain, ts, ts),
            )
            row = db.execute(
                "SELECT * FROM research_chat_sessions WHERE id=?", (sid,)
            ).fetchone()
        return self._session_view(row, 0)

    def delete_session(self, session_id: str) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            db.execute("PRAGMA foreign_keys=ON")
            row = db.execute(
                "SELECT id FROM research_chat_sessions WHERE id=?", (session_id,)
            ).fetchone()
            if row is None:
                raise WorkspaceError("对话会话不存在", 404)
            db.execute(
                "DELETE FROM research_chat_messages WHERE session_id=?", (session_id,)
            )
            db.execute("DELETE FROM research_chat_sessions WHERE id=?", (session_id,))
        return {"deleted": session_id}

    def list_messages(self, session_id: str) -> list[dict[str, Any]]:
        with self.workspace.connection() as db:
            sess = db.execute(
                "SELECT id FROM research_chat_sessions WHERE id=?", (session_id,)
            ).fetchone()
            if sess is None:
                if session_id == "default":
                    return []
                raise WorkspaceError("对话会话不存在", 404)
            rows = db.execute(
                "SELECT * FROM research_chat_messages WHERE session_id=? ORDER BY created_at ASC",
                (session_id,),
            ).fetchall()
        return [self._message_view(r) for r in rows]

    @staticmethod
    def _chat_limit(limit: int | None) -> int:
        default_lim = int(runtime_config.get("chat", "retrieval_limit"))
        max_lim = max(default_lim, int(runtime_config.get("chat", "max_retrieval_limit")))
        if limit is not None and int(limit) > 0:
            return max(1, min(max_lim, int(limit)))
        return default_lim

    def _retrieve_context(
        self,
        query: str,
        *,
        scope_domain: str = "",
        limit: int | None = None,
        public_only: bool = False,
    ) -> list[dict[str, Any]]:
        q = query.strip()
        if not q:
            return []
        eff_limit = self._chat_limit(limit)
        excerpt_chars = int(runtime_config.get("chat", "excerpt_chars"))
        dom_filter = scope_domain.strip()
        if self._retrieval is not None:
            pipeline = self._retrieval() if callable(self._retrieval) else self._retrieval
        else:
            rt = get_search_runtime(self.workspace)
            rt.coordinator.ensure_indexed(sync_relations=False)
            pipeline = self._retrieval_getter() if callable(self._retrieval_getter) else rt.pipeline

        flt = RetrievalFilter(
            domains=(dom_filter,) if dom_filter else (),
            visibility="public_source" if public_only else None,
            scope="active",
        )
        res = pipeline.search_chunks(
            q, flt, limit=max(240, eff_limit * 2), max_excerpt_chars=excerpt_chars
        )
        by_work = {}
        for hit in res.hits:
            if not hit.evidence_text or (public_only and hit.visibility != "public_source"):
                continue
            work_key = hit.work_key or hit.doc_key
            prior = by_work.get(work_key)
            if prior is None or (prior.doc_key.startswith("report:") and not hit.doc_key.startswith("report:")):
                by_work[work_key] = hit
        picked = []
        for hit in list(by_work.values())[:eff_limit]:
            context = f"【{hit.section_path}】\n" if hit.section_path else ""
            picked.append({**citation(hit), "score": round(hit.score, 4), "updated_at": hit.updated_at,
                           "body_snippet": context + hit.excerpt})
        return picked

    def _context_char_budget(self, model_uid: str = "") -> int:
        budget = int(runtime_config.get("chat", "context_chars"))
        try:
            pool = self.settings.get_model_pool() if self.settings is not None else None
        except Exception:
            return budget
        if not isinstance(pool, dict):
            return budget
        chat_route = (pool.get("apps") or {}).get("chat") or []
        target_uid = model_uid or (chat_route[0] if chat_route else "") or str(pool.get("active_model_uid") or "")
        chosen = next((m for m in (pool.get("models") or []) if isinstance(m, dict) and m.get("uid") == target_uid), None)
        win = chosen.get("context_window") if isinstance(chosen, dict) else None
        if isinstance(win, int) and not isinstance(win, bool) and win > 0:
            return min(budget, max(6000, int(win * 1.2)))
        return budget

    @staticmethod
    def _pack_evidence(retrieved: list[dict[str, Any]], budget: int) -> tuple[list[dict[str, Any]], list[str]]:
        kept, blocks = [], []
        remaining = max(2000, int(budget or runtime_config.get("chat", "context_chars")))
        for idx, d in enumerate(retrieved, 1):
            head = f"[[{idx}]] 《{d.get('title') or ''}》（专栏：{d.get('domain') or ''} · 层级：{d.get('trust_tier') or ''}）\n"
            if remaining < len(head) + 120:
                break
            block = head + str(d.get("body_snippet") or d.get("excerpt") or "")[: max(0, remaining - len(head))]
            kept.append(d)
            blocks.append(block)
            remaining -= len(block) + 2
        return kept, blocks

    @staticmethod
    def _stats_summary(stats: dict[str, Any] | None, scope_domain: str, public_only: bool) -> tuple[str, str, str]:
        if not stats:
            return "", "", ""
        tiers = f"L3 权威 {stats['l3_count']} / L2 锚定 {stats['l2_count']} / 沉淀 {stats['archived_vault_count']}"
        lead = (
            f"公开智库有效文档共 **{stats['all_total']}** 篇（{tiers}）"
            if public_only
            else f"全库有效文档共 **{stats['all_total']}** 篇（公开 {stats['public_count']} / 本地私有 {stats['local_count']}；{tiers}）"
        )
        topics = "、".join(f"{name}({cnt})" for name, cnt in (stats.get("by_topic") or [])[:25]) or "暂无"
        scoped = f"当前限定专题「{scope_domain}」有效文档：{stats['scoped_total']} 篇" if scope_domain else ""
        return lead, topics, scoped

    @classmethod
    def _format_library_stats(cls, stats: dict[str, Any] | None, scope_domain: str, public_only: bool) -> str:
        lead, topics, scoped = cls._stats_summary(stats, scope_domain, public_only)
        if not lead:
            return ""
        title = "=== 公开智库实时统计快照 ===" if public_only else "=== 智库实时统计快照 ==="
        lines = [title, f"- {lead}", f"- 各专栏分布：{topics}"]
        if scoped:
            lines.append(f"- {scoped}")
        return "\n".join(lines)

    @staticmethod
    def _build_system_prompt(
        *, role_hint: str, domains_hint: str, evidence: list[str], stats_block: str, skipped_local: int = 0
    ) -> str:
        head = f"你是 Mica 个人智库的智能助手，面向背景为【{role_hint}】（当前聚焦：{domains_hint}）的用户。\n"
        if skipped_local > 0:
            head += f"注意：当前模型未标记私有执行边界，按 P01 隐私规则已跳过 {skipped_local} 篇本地私有（local_only）资料，仅基于公开资料、统计快照与通用知识作答。\n"
        stats_rule = "若用户询问库内文档总数或各专栏篇数，请直接依据下方「智库实时统计快照」中的准确数值作答。\n" if stats_block else ""
        if evidence:
            body = (
                "回答规范：\n"
                "1. **智库优先、有据引用**：优先基于下方 `[[1]]..[[N]]` 智库原文作答，在引用到的论据或数据后紧跟 `[1]`、`[2]` 标明来源编号；"
                "标题标有「伴读报告」的内容仅作解读线索，须说明来自伴读，不得当作原文引述或独立证据。\n"
                "2. **自由补充、边界清晰**：如果问题超出下方智库片段（例如通用技术概念、文本润色、方案讨论），可自然结合通用知识完整作答，但须区分哪些来自智库原文、哪些属于通用分析，严禁杜撰不存在的本地数据或引用编号；\n"
                f"3. **工程师清晰表达**：保留英文核心技术术语原词，结论先行，结构清晰易读。\n{stats_rule}"
            )
        else:
            body = (
                "当前提问未命中可用智库文档片段，请直接进入自由对话模式：\n"
                "1. **直接自然作答**：充分发挥通用知识与推理能力，直接回答问题、讨论方案、润色文本或头脑风暴，不要生硬回复「现有智库证据未提及」；\n"
                "2. **严守诚实边界**：不要伪造 `[1]`、`[2]` 等智库引用编号，也不要编造本地文档中不存在的私人记录或实验数据；若用户明确在查个人本地资料而未命中，简短说明即可；\n"
                f"3. **工程师清晰表达**：保留英文核心技术术语原词，结论先行，简洁实用。\n{stats_rule}"
            )
        parts = [head, body]
        if stats_block:
            parts.append(stats_block)
        if evidence:
            parts.append(f"=== 智库召回证据（共 {len(evidence)} 篇） ===\n" + "\n\n".join(evidence))
        return "\n\n".join(parts)

    @classmethod
    def _try_local_stats_answer(
        cls, query: str, stats: dict[str, Any] | None, *, scope_domain: str, public_only: bool
    ) -> str | None:
        if not stats or "\n" in query or len(query) > 48 or _ANALYSIS_HINT_RE.search(query) or not _COUNT_QUERY_RE.search(query):
            return None
        lead, topics, _ = cls._stats_summary(stats, scope_domain, public_only)
        by_topic = stats.get("by_topic") or []
        if scope_domain:
            lead = f"当前限定专题「{scope_domain}」共有 **{stats['scoped_total']}** 篇有效文档（全库共 {stats['all_total']} 篇）。"
        elif (matched := next(((n, c) for n, c in by_topic if n and n.lower() in query.lower()), None)):
            lead = f"专题「{matched[0]}」当前共有 **{matched[1]}** 篇有效文档（全库共 {stats['all_total']} 篇）。"
        return f"{lead}\n\n- 各专栏分布：{topics}"

    def _ask_model(
        self,
        *,
        query: str,
        clean_domain: str,
        eff_limit: int,
        model_uid: str,
        active_profile: dict[str, Any] | None,
        public_only: bool,
        history_rows: list[Any],
        stats: dict[str, Any] | None,
    ) -> tuple[str, str, int, list[dict[str, Any]]]:
        stats_block = self._format_library_stats(stats, clean_domain, public_only)
        char_budget = self._context_char_budget(model_uid)
        initial_retrieved = self._retrieve_context(query, scope_domain=clean_domain, limit=eff_limit, public_only=public_only)
        retrieved, evidence = self._pack_evidence(initial_retrieved, char_budget)
        prof = (active_profile or {}).get("profile") or {}
        role_hint = str(prof.get("occupation") or prof.get("role") or "资深研发 / 科研人员").strip()
        domains_hint = clean_domain or "、".join(prof.get("domains") or []) or "全智库领域"
        messages = [
            {"role": r["role"], "content": r["content"]}
            for r in history_rows[-8:]
            if r["role"] in ("user", "assistant")
        ] + [{"role": "user", "content": query}]
        has_local_only = any(d.get("visibility") != "public_source" for d in retrieved)

        def _invoke(ev: list[str], local_flag: bool, skipped: int = 0) -> dict[str, Any]:
            prompt = self._build_system_prompt(
                role_hint=role_hint, domains_hint=domains_hint, evidence=ev, stats_block=stats_block, skipped_local=skipped
            )
            return self.settings.invoke_pool_model(
                app="chat", usage_app="chat", model_uid=model_uid,
                system=prompt, messages=messages, has_local_only=local_flag,
            )

        try:
            try:
                res = _invoke(evidence, has_local_only)
            except WorkspaceError as exc:
                if not (has_local_only and not public_only and (exc.status == 403 or "P01" in str(exc))):
                    raise
                skipped_local = sum(1 for d in retrieved if d.get("visibility") != "public_source")
                pub_raw = self._retrieve_context(query, scope_domain=clean_domain, limit=eff_limit, public_only=True)
                retrieved, evidence = self._pack_evidence(pub_raw, char_budget)
                res = _invoke(evidence, False, skipped_local)
            return (res.get("reply") or "").strip(), res.get("model_uid") or model_uid or "pool", int(res.get("duration_ms") or 0), retrieved
        except Exception as exc:
            retrieved = retrieved or initial_retrieved
            if not retrieved:
                return f"当前模型服务暂不可用（`{exc}`），且本地智库暂未检索到直接匹配的文档片段。你可以切换顶部「直搜原文库」模式，或在「设置 → 模型与预算」检查模型配置。", "local-retrieval", 0, []
            lines = [f"已为你从本地智库检索到 **{len(retrieved)}** 篇高相关资料（当前未启用可用大模型推理，原因：`{exc}`）：\n"]
            for idx, d in enumerate(retrieved, 1):
                snippet = (d.get("excerpt") or d.get("body_snippet") or "").strip()[:180]
                lines.append(f"- **[{idx}] 《{d['title']}》**（{d['domain']}）：{snippet}")
            lines.append("\n> 点击上方任意引用胶囊可直达全文；在「设置 → 模型与预算」完成配置后即可开启多轮 AI 深度推理。")
            return "\n".join(lines), "local-retrieval", 0, retrieved

    def _local_search_reply(self, query: str, clean_domain: str, eff_limit: int, public_only: bool) -> tuple[str, list[dict[str, Any]]]:
        hits = self._retrieve_context(query, scope_domain=clean_domain, limit=eff_limit, public_only=public_only)
        if not hits:
            return "本地智库暂未检索到匹配的文档片段，建议尝试更精简的关键词或切换为 AI 智能融合模式。", []
        lines = [f"本地智库共检索到 **{len(hits)}** 篇相关文档（0 Token 本地检索）：\n"]
        for idx, d in enumerate(hits, 1):
            snippet = (d.get("excerpt") or d.get("body_snippet") or "").strip()[:180]
            lines.append(f"- **[{idx}] 《{d['title']}》**（{d['domain']}）：{snippet}")
        lines.append("\n> 点击下方引用或右侧「关联参考文章」可直达全文。")
        return "\n".join(lines), hits

    def send_message(
        self,
        session_id: str,
        *,
        text: str,
        scope_domain: str = "",
        model_uid: str = "",
        active_profile: dict[str, Any] | None = None,
        public_only: bool = False,
        limit: int | None = None,
        local_only: bool = False,
    ) -> dict[str, Any]:
        query = text.strip()
        if not query or len(query) > 4000:
            raise WorkspaceError("请输入不超过 4000 字符的提问内容", 422)
        clean_domain = (scope_domain or "").strip()[:120]
        eff_limit = self._chat_limit(limit)
        ts = _now()

        with self.workspace.connection(write=True) as db:
            sess = db.execute("SELECT * FROM research_chat_sessions WHERE id=?", (session_id,)).fetchone()
            if sess is None:
                if session_id in ("default", "feishu-dm") or session_id.startswith("im:"):
                    db.execute(
                        "INSERT INTO research_chat_sessions(id,title,scope_domain,created_at,updated_at) VALUES (?,?,?,?,?)",
                        (session_id, query[:28], clean_domain, ts, ts),
                    )
                    sess = db.execute("SELECT * FROM research_chat_sessions WHERE id=?", (session_id,)).fetchone()
                else:
                    raise WorkspaceError("对话会话不存在", 404)
            history_rows = db.execute(
                "SELECT role, content FROM research_chat_messages WHERE session_id=? ORDER BY created_at ASC", (session_id,)
            ).fetchall()

        try:
            stats = library_stats_snapshot(self.workspace, scope_domain=clean_domain, public_only=public_only)
        except Exception:
            stats = None

        local_stats_reply = self._try_local_stats_answer(query, stats, scope_domain=clean_domain, public_only=public_only)
        if local_stats_reply is not None:
            answer_text, used_model, duration_ms, retrieved = local_stats_reply, "local-stats", 0, []
        elif local_only:
            answer_text, retrieved = self._local_search_reply(query, clean_domain, eff_limit, public_only)
            used_model, duration_ms = "local-search", 0
        else:
            answer_text, used_model, duration_ms, retrieved = self._ask_model(
                query=query, clean_domain=clean_domain, eff_limit=eff_limit, model_uid=model_uid,
                active_profile=active_profile, public_only=public_only, history_rows=history_rows, stats=stats,
            )

        cited = {int(n) for n in re.findall(r"(?<!\[)\[([1-9]\d{0,2})\](?!\]|\()", answer_text)}
        citations = [
            {"index": idx, "cited": idx in cited, **{k: v for k, v in d.items() if k != "body_snippet"}}
            for idx, d in enumerate(retrieved, 1)
        ]
        ts_msg = _now()
        user_msg = {"id": _id(), "session_id": session_id, "role": "user", "content": query, "citations_json": "[]", "model": "", "duration_ms": 0, "created_at": ts}
        assistant_msg = {"id": _id(), "session_id": session_id, "role": "assistant", "content": answer_text, "citations_json": _json(citations), "model": used_model, "duration_ms": duration_ms, "created_at": ts_msg}

        with self.workspace.connection(write=True) as db:
            for m in (user_msg, assistant_msg):
                db.execute("INSERT INTO research_chat_messages VALUES (?,?,?,?,?,?,?,?)", (m["id"], m["session_id"], m["role"], m["content"], m["citations_json"], m["model"], m["duration_ms"], m["created_at"]))
            old_title = (sess["title"] or "").strip()
            new_title = query[:28] if (not history_rows and (not old_title or old_title.startswith(("新科研对话", "默认科研对话")))) else old_title
            db.execute(
                "UPDATE research_chat_sessions SET title=?, scope_domain=?, updated_at=? WHERE id=?",
                (new_title, clean_domain or sess["scope_domain"], ts_msg, session_id),
            )
            updated_sess = db.execute(
                "SELECT s.*, (SELECT COUNT(*) FROM research_chat_messages m WHERE m.session_id=s.id) AS msg_count FROM research_chat_sessions s WHERE s.id=?",
                (session_id,),
            ).fetchone()

        if self.usage is not None:
            if not retrieved and used_model != "local-stats":
                self.usage.record_miss(origin="qa_miss", query=text, domain=scope_domain)
            else:
                for ref in citations:
                    if ref.get("cited"):
                        record_citation(self.usage, ref)

        return {
            "session": self._session_view(updated_sess, int(updated_sess["msg_count"] or 0)),
            "user_message": {**{k: v for k, v in user_msg.items() if k != "citations_json"}, "citations": []},
            "assistant_message": {**{k: v for k, v in assistant_msg.items() if k != "citations_json"}, "citations": citations},
        }
