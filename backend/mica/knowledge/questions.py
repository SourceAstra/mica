"""显式待解问题追踪（Question Tracking）与月度关注回顾（§8.3–§8.5，P04）。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _json, _now
from mica.search.port import RetrievalFilter
from mica.search.primitives import query_token_coverage

STATUS_MAP_LEGACY = {
    "open": "active",
    "candidate": "active",
    "answered": "satisfied",
    "archived": "closed",
}


def _passes_coverage(pq: Any, hay: str) -> bool:
    anchor_cov, cjk_cov = query_token_coverage(pq, hay)
    n_anchors = sum(1 for t in pq.fts_tokens if t.isascii())
    n_cjk = len(pq.fts_tokens) - n_anchors
    # 中英混合查询：多个 ASCII 专业锚点强命中时允许英文原文通过，不被中文修饰词误杀
    if n_anchors >= 2 and anchor_cov >= 0.6:
        return True
    if n_anchors > 0 and n_cjk == 0:
        return anchor_cov >= 0.5
    if n_cjk > 0 and n_anchors == 0:
        return cjk_cov >= 0.4
    return anchor_cov >= 0.5 and cjk_cov >= 0.4


class QuestionStore:
    def __init__(self, workspace: WorkspaceStore, knowledge: KnowledgeStore):
        self.workspace, self.knowledge = workspace, knowledge
        self._satisfied_hooks: list[Callable[[dict[str, Any]], None]] = []

    def add_satisfied_hook(self, hook: Callable[[dict[str, Any]], None]) -> None:
        self._satisfied_hooks.append(hook)

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS knowledge_questions (id TEXT PRIMARY KEY, revision_id TEXT NOT NULL, metadata TEXT NOT NULL, checked_seq INTEGER NOT NULL DEFAULT 0)"
            )

    @staticmethod
    def _row(db: Any, question_id: str) -> Any:
        row = db.execute(
            "SELECT * FROM knowledge_questions WHERE id=?", (question_id,)
        ).fetchone()
        if row is None:
            raise WorkspaceError("问题不存在", 404)
        return row

    @staticmethod
    def _normalize(q: dict[str, Any]) -> dict[str, Any]:
        raw_status = q.get("status", "active")
        q.setdefault("origin", "user")
        q.setdefault("public_query", q.get("keyword", ""))
        q.setdefault("public_query_confirmed", q.get("origin") == "user")
        q.setdefault("private_context_ref", None)
        q.setdefault("signal_refs", [])
        q.setdefault("notify_on_satisfied", q.get("origin") in ("qa_miss", "studio_gap"))
        q.setdefault("satisfied_by", [])
        q.setdefault("cooldown_until", None)
        q.setdefault("suppressed_until", None)
        q.setdefault("progress_matches", [])
        q["demand_state"] = STATUS_MAP_LEGACY.get(raw_status, raw_status)
        return q

    def list_questions(self, *, refresh: bool = True) -> dict[str, Any]:
        if refresh:
            with self.workspace.connection() as db:
                active = db.execute(
                    "SELECT id,revision_id FROM knowledge_questions "
                    "WHERE json_extract(metadata,'$.status') NOT IN ('archived','closed','dismissed','suggested') "
                    "AND checked_seq<(SELECT COALESCE(MAX(seq),0) FROM knowledge_revisions)"
                ).fetchall()
            for row in active:
                try:
                    self.check(row["id"], revision_id=row["revision_id"])
                except WorkspaceError as exc:
                    if exc.status != 409:
                        raise
        with self.workspace.connection() as db:
            rows = db.execute(
                "SELECT metadata FROM knowledge_questions ORDER BY json_extract(metadata,'$.updated_at') DESC,id"
            ).fetchall()
        return {"questions": [self._normalize(json.loads(row[0])) for row in rows]}

    def create(
        self,
        *,
        text: str,
        keyword: str,
        domain: str = "",
        origin: str = "user",
        private_context_ref: str | None = None,
        signal_refs: list[str] | None = None,
        notify_on_satisfied: bool = True,
    ) -> dict[str, Any]:
        text, keyword, domain = text.strip(), keyword.strip(), domain.strip()
        if (
            not text
            or not keyword
            or len(text) > 4000
            or len(keyword) > 500
            or len(domain) > 500
        ):
            raise WorkspaceError("问题与公开检索词不能为空或超过长度限制", 422)
        if origin not in ("user", "qa_miss", "studio_gap"):
            raise WorkspaceError("探针来源类型无效", 422)
        with self.workspace.connection(write=True) as db:
            for row in db.execute(
                "SELECT metadata FROM knowledge_questions WHERE json_extract(metadata,'$.status') IN ('open','candidate','active','suggested')"
            ):
                question = json.loads(row[0])
                if (question["text"], question.get("public_query") or question["keyword"], question["domain"]) == (
                    text,
                    keyword,
                    domain,
                ):
                    return self._normalize(question)
            question = dict(
                id=_id(),
                revision_id=_id(),
                text=text,
                keyword=keyword,
                public_query=keyword,
                public_query_confirmed=origin == "user",
                domain=domain,
                origin=origin,
                private_context_ref=private_context_ref,
                signal_refs=signal_refs or [],
                notify_on_satisfied=bool(notify_on_satisfied),
                satisfied_by=[],
                cooldown_until=None,
                suppressed_until=None,
                status="open",
                matches=[],
                progress_matches=[],
                updated_at=_now(),
            )
            db.execute(
                "INSERT INTO knowledge_questions VALUES (?,?,?,0)",
                (question["id"], question["revision_id"], _json(question)),
            )
        return self._normalize(question)

    def suggest(
        self,
        *,
        text: str,
        public_query: str,
        domain: str = "",
        origin: str = "qa_miss",
        session_id: str = "default",
        private_context_ref: str | None = None,
        signal_ref: str = "",
    ) -> dict[str, Any]:
        """创建待用户确认公开检索词的 suggested 探针（遵守 90 天抑制与 1h 去重）。"""
        text, public_query, domain = text.strip(), public_query.strip(), domain.strip()
        if not text or not public_query:
            raise WorkspaceError("问题与公开检索词不能为空", 422)
        if origin not in ("qa_miss", "studio_gap", "user"):
            raise WorkspaceError("探针来源无效", 422)
        now = _now()
        with self.workspace.connection(write=True) as db:
            for row in db.execute("SELECT metadata FROM knowledge_questions"):
                q = json.loads(row[0])
                if (q["text"], q["domain"]) == (text, domain) and q.get("status") in (
                    "open",
                    "candidate",
                    "active",
                    "suggested",
                ):
                    return self._normalize(q)
                if (
                    q.get("status") == "dismissed"
                    and q.get("suppressed_until")
                    and q["suppressed_until"] > now
                    and q["text"] == text
                    and origin != "qa_miss"
                ):
                    return self._normalize(q)
            question = dict(
                id=_id(),
                revision_id=_id(),
                text=text,
                keyword=public_query,
                public_query=public_query,
                domain=domain,
                origin=origin,
                session_id=session_id,
                private_context_ref=private_context_ref,
                signal_refs=[signal_ref] if signal_ref else [],
                notify_on_satisfied=True,
                satisfied_by=[],
                cooldown_until=None,
                suppressed_until=None,
                status="suggested",
                matches=[],
                progress_matches=[],
                updated_at=now,
            )
            db.execute(
                "INSERT INTO knowledge_questions VALUES (?,?,?,0)",
                (question["id"], question["revision_id"], _json(question)),
            )
        return self._normalize(question)

    def accept(
        self,
        question_id: str,
        *,
        revision_id: str,
        public_query: str,
        confirm: bool,
    ) -> dict[str, Any]:
        """用户预览并确认公开检索词后，将探针激活为监听状态（P01）。"""
        if confirm is not True:
            raise WorkspaceError("请确认将公开检索词用于持续监听", 422)
        public_query = public_query.strip()
        if not public_query or len(public_query) > 500:
            raise WorkspaceError("公开检索词须为1至500字符", 422)
        with self.workspace.connection(write=True) as db:
            q = json.loads(self._row(db, question_id)["metadata"])
            if q["revision_id"] != revision_id:
                raise WorkspaceError("探针版本已变化，请刷新", 409)
            q.update(
                revision_id=_id(),
                keyword=public_query,
                public_query=public_query,
                public_query_confirmed=True,
                status="open",
                cooldown_until=None,
                suppressed_until=None,
                updated_at=_now(),
            )
            db.execute(
                "UPDATE knowledge_questions SET revision_id=?, metadata=? WHERE id=?",
                (q["revision_id"], _json(q), question_id),
            )
        return self.check(question_id, revision_id=q["revision_id"])

    def dismiss(
        self, question_id: str, *, revision_id: str, reason: str = ""
    ) -> dict[str, Any]:
        """忽略探针建议并写入 90 天抑制期。"""
        until = (datetime.now(timezone.utc) + timedelta(days=90)).isoformat(
            timespec="microseconds"
        )
        with self.workspace.connection(write=True) as db:
            q = json.loads(self._row(db, question_id)["metadata"])
            if q["revision_id"] != revision_id:
                raise WorkspaceError("探针版本已变化，请刷新", 409)
            q.update(
                revision_id=_id(),
                status="dismissed",
                suppressed_until=until,
                dismiss_reason=reason.strip()[:500],
                updated_at=_now(),
            )
            db.execute(
                "UPDATE knowledge_questions SET revision_id=?, metadata=? WHERE id=?",
                (q["revision_id"], _json(q), question_id),
            )
        return self._normalize(q)

    def mark_insufficient(
        self, question_id: str, *, revision_id: str, reason: str = "", cooldown_days: int = 14
    ) -> dict[str, Any]:
        """无公开资料或预算耗尽时转 insufficient，进入 14–30 天冷却期。"""
        days = min(max(int(cooldown_days), 14), 30)
        until = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(
            timespec="microseconds"
        )
        with self.workspace.connection(write=True) as db:
            q = json.loads(self._row(db, question_id)["metadata"])
            if q["revision_id"] != revision_id:
                raise WorkspaceError("探针版本已变化，请刷新", 409)
            q.update(
                revision_id=_id(),
                status="insufficient",
                cooldown_until=until,
                insufficient_reason=reason.strip()[:500] or "当前公开证据不足",
                updated_at=_now(),
            )
            db.execute(
                "UPDATE knowledge_questions SET revision_id=?, metadata=? WHERE id=?",
                (q["revision_id"], _json(q), question_id),
            )
        return self._normalize(q)

    def _valid_matches(self, question: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
        # P04: 召回已发布知识页与资料库入库线索，同域 0 命中时跨领域回退检索
        kw = (question.get("public_query") or question.get("keyword") or "").strip()
        ans_page_id = str((question.get("answer") or {}).get("knowledge_id") or "")
        if not kw:
            with self.workspace.connection() as db:
                seq = db.execute("SELECT COALESCE(MAX(seq),0) FROM knowledge_revisions").fetchone()[0]
            return [], seq

        from mica.search.pipeline import get_search_runtime

        rt = get_search_runtime(self.workspace)
        rt.coordinator.ensure_indexed(sync_relations=False)
        pq = rt.processor.build_query(kw)
        dom = (question.get("domain") or "").strip()

        def _resolve_hits(doc_hits: list[Any], *, strict_domain: bool) -> tuple[list[dict[str, Any]], int]:
            page_ids = list(dict.fromkeys(
                str(h.meta.get("source_id") or "") for h in doc_hits
                if h.meta.get("source_id") and (h.meta.get("source_type") or "knowledge_page") == "knowledge_page"
            ))
            item_ids = list(dict.fromkeys(
                str(h.meta.get("source_id") or "") for h in doc_hits
                if h.meta.get("source_id") and h.meta.get("source_type") == "item"
            ))
            if ans_page_id and ans_page_id not in page_ids:
                page_ids.append(ans_page_id)

            with self.workspace.connection() as db:
                db.execute("BEGIN")
                seq = db.execute("SELECT COALESCE(MAX(seq),0) FROM knowledge_revisions").fetchone()[0]
                page_matches: list[dict[str, Any]] = []
                covered_items: set[str] = set()
                if page_ids:
                    ph = ",".join("?" for _ in page_ids)
                    rows = db.execute(
                        f"SELECT r.* FROM knowledge_pages p JOIN knowledge_revisions r ON r.revision_id=p.revision_id "
                        f"WHERE p.status='active' AND p.id IN ({ph})",
                        page_ids,
                    ).fetchall()
                    by_id = {r["page_id"]: r for r in rows}
                    for pid in page_ids:
                        row = by_id.get(pid)
                        if row is None:
                            continue
                        entry = self.knowledge._entry(row)
                        if strict_domain and dom and entry.get("primary_topic") != dom:
                            continue
                        if entry.get("verification_decision") == "block":
                            continue
                        try:
                            body_bytes = self.workspace.read_object(row["body_hash"])
                            item = self.knowledge._evidence(db, entry["source_item_id"], entry["source_revision_id"])
                        except WorkspaceError as exc:
                            if exc.status in (404, 409):
                                continue
                            raise
                        if any(entry.get(k) != item.get(k) for k in ("excerpt", "source_sha256", "start_line", "end_line")):
                            continue
                        hay = "\n".join((entry.get("title", ""), entry.get("excerpt", ""), entry.get("conditions", ""), body_bytes.decode("utf-8", errors="replace")))
                        if not _passes_coverage(pq, hay):
                            continue
                        covered_items.add(str(entry["source_item_id"]))
                        page_matches.append(entry | {"source_type": "knowledge_page"})

                item_matches: list[dict[str, Any]] = []
                cand_items = [iid for iid in item_ids if iid not in covered_items]
                if cand_items:
                    ph = ",".join("?" for _ in cand_items)
                    i_rows = db.execute(
                        f"SELECT i.id, i.revision_id, i.primary_topic, r.metadata, r.text_hash, "
                        f"COALESCE(c.disposition, 'keep') AS disposition "
                        f"FROM items i JOIN item_revisions r ON r.revision_id=i.revision_id "
                        f"LEFT JOIN library_curation c ON c.item_id=i.id AND c.revision_id=i.revision_id "
                        f"WHERE i.id IN ({ph})",
                        cand_items,
                    ).fetchall()
                    by_iid = {r["id"]: r for r in i_rows}
                    topic_map: dict[str, set[str]] = {}
                    if strict_domain and dom:
                        for tr in db.execute(f"SELECT item_id, topic FROM item_topics WHERE item_id IN ({ph})", cand_items).fetchall():
                            topic_map.setdefault(str(tr["item_id"]), set()).add(str(tr["topic"]))
                    for iid in cand_items:
                        row = by_iid.get(iid)
                        if row is None or row["disposition"] == "archive":
                            continue
                        meta = json.loads(row["metadata"] or "{}")
                        if meta.get("status") in ("withdrawn", "archived", "revoked", "deleted") or meta.get("withdrawn"):
                            continue
                        if strict_domain and dom and row["primary_topic"] != dom and dom not in topic_map.get(iid, ()):
                            continue
                        body_text = ""
                        if row["text_hash"]:
                            try:
                                body_text = self.workspace.read_object(row["text_hash"]).decode("utf-8", errors="replace")[:16000]
                            except WorkspaceError as exc:
                                if exc.status not in (404, 409):
                                    raise
                        hay = "\n".join((str(meta.get("title") or ""), str(meta.get("excerpt") or ""), str(meta.get("summary") or ""), body_text))
                        if not _passes_coverage(pq, hay):
                            continue
                        item_matches.append({
                            "id": row["id"],
                            "revision_id": row["revision_id"],
                            "source_type": "item",
                            "title": str(meta.get("title") or row["id"]),
                            "primary_topic": str(row["primary_topic"] or ""),
                            "excerpt": str(meta.get("excerpt") or "")[:240],
                            "status": str(meta.get("status") or ""),
                        })
            return page_matches + item_matches, seq

        dom_hits = (
            rt.pipeline.search_docs(kw, RetrievalFilter(domains=(dom,), scope="active", source_types=("knowledge_page", "item")), limit=10).hits
            if dom
            else []
        )
        all_hits = rt.pipeline.search_docs(
            kw, RetrievalFilter(domains=(), scope="active", source_types=("knowledge_page", "item")), limit=20
        ).hits
        seen_keys: set[tuple[str, str]] = set()
        merged_hits: list[Any] = []
        for h in [*dom_hits, *all_hits]:
            key = (str(h.meta.get("source_type") or "knowledge_page"), str(h.meta.get("source_id") or ""))
            if key[1] and key not in seen_keys:
                seen_keys.add(key)
                merged_hits.append(h)
        matches, seq = _resolve_hits(merged_hits, strict_domain=False)
        if dom:
            matches.sort(key=lambda m: 0 if m.get("primary_topic") == dom else 1)
        return matches[:15], seq

    def check(self, question_id: str, *, revision_id: str) -> dict[str, Any]:
        with self.workspace.connection() as db:
            question = json.loads(self._row(db, question_id)["metadata"])
        if question["revision_id"] != revision_id:
            raise WorkspaceError("问题版本已变化，请刷新", 409)
        if question["status"] in ("archived", "closed"):
            raise WorkspaceError("已归档问题不能检查", 409)
        if question["status"] == "suggested":
            return self._normalize(question)

        prev_progress = set(question.get("progress_matches") or [])
        matches, seq = self._valid_matches(question)
        new_hits = [m for m in matches if m["revision_id"] not in prev_progress]
        answer = question.get("answer")
        if answer and not any(
            m.get("source_type", "knowledge_page") == "knowledge_page"
            and m["id"] == answer["knowledge_id"]
            and m["revision_id"] == answer["knowledge_revision_id"]
            for m in matches
        ):
            question.setdefault("answer_history", []).append(
                {**answer, "withdrawn_at": _now(), "reason": "证据修订已变化、撤回或不再有效"}
            )
            question.pop("answer", None)
            answer = None

        # P04：相关但不足的证据记录进展；仅确认/完整过门禁后才转 answered/satisfied
        new_status = "answered" if answer else ("candidate" if matches else "open")
        if question.get("status") == "insufficient":
            now = _now()
            if question.get("cooldown_until") and question["cooldown_until"] > now and not matches:
                new_status = "insufficient"

        question.update(
            matches=matches,
            progress_matches=[m["revision_id"] for m in matches],
            status=new_status,
        )
        with self.workspace.connection(write=True) as db:
            current = self._row(db, question_id)
            if current["revision_id"] != revision_id:
                raise WorkspaceError("问题版本已变化，请刷新", 409)
            if _json(question) != current["metadata"]:
                question.update(revision_id=_id(), updated_at=_now())
            db.execute(
                "UPDATE knowledge_questions SET revision_id=?,metadata=?,checked_seq=? WHERE id=?",
                (question["revision_id"], _json(question), seq, question_id),
            )
        normalized = self._normalize(question)
        # 无人值守模式：首次命中新过门禁修订即触发「问题回响」，同修订靠 progress_matches 幂等去重
        if (
            not answer
            and new_hits
            and question.get("status") != "dismissed"
            and normalized.get("notify_on_satisfied", True)
        ):
            for hook in self._satisfied_hooks:
                hook(normalized)
        return normalized

    def answer(
        self,
        question_id: str,
        *,
        revision_id: str,
        knowledge_id: str,
        knowledge_revision_id: str,
        confirm: bool,
    ) -> dict[str, Any]:
        """P04: 固定 release 重跑门禁验证后转 satisfied，并触发 T0 问题回响。"""
        if confirm is not True:
            raise WorkspaceError("需要明确确认该修订回答了问题", 422)
        with self.workspace.connection() as db:
            question = json.loads(self._row(db, question_id)["metadata"])
        if question["revision_id"] != revision_id or question["status"] in ("archived", "closed"):
            raise WorkspaceError("问题版本已变化或已归档", 409)
        matches, seq = self._valid_matches(question)
        matched = next(
            (entry for entry in matches if entry["id"] == knowledge_id and entry["revision_id"] == knowledge_revision_id),
            None,
        )
        if matched is None:
            raise WorkspaceError("答复证据不是当前有效的匹配修订，请重新检查", 409)
        if matched.get("source_type", "knowledge_page") != "knowledge_page":
            raise WorkspaceError("资料库线索需精读发布为知识页后再确认回答", 409)
        with self.workspace.connection(write=True) as db:
            if self._row(db, question_id)["revision_id"] != revision_id:
                raise WorkspaceError("问题版本已变化，请刷新", 409)
            current = self.knowledge._current(db, knowledge_id)
            entry = self.knowledge._entry(current)
            if current["revision_id"] != knowledge_revision_id or entry["status"] != "active":
                raise WorkspaceError("答复知识版本已变化或非正式已发布状态", 409)
            self.workspace.read_object(current["body_hash"])
            self.knowledge._evidence(db, entry["source_item_id"], entry["source_revision_id"])
            question.update(
                revision_id=_id(),
                updated_at=_now(),
                status="answered",
                matches=matches,
                satisfied_by=[knowledge_revision_id],
                answer=dict(
                    knowledge_id=knowledge_id,
                    knowledge_revision_id=knowledge_revision_id,
                    title=entry.get("title", ""),
                ),
            )
            db.execute(
                "UPDATE knowledge_questions SET revision_id=?,metadata=?,checked_seq=? WHERE id=?",
                (question["revision_id"], _json(question), seq, question_id),
            )
        normalized = self._normalize(question)
        for hook in self._satisfied_hooks:
            hook(normalized)
        return normalized

    def reopen(self, question_id: str, *, revision_id: str) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            question = json.loads(self._row(db, question_id)["metadata"])
            if question["revision_id"] != revision_id:
                raise WorkspaceError("问题版本已变化，请刷新", 409)
            answer = question.pop("answer", None)
            if answer:
                question.setdefault("answer_history", []).append(
                    {**answer, "withdrawn_at": _now(), "reason": "用户撤回答复"}
                )
            question.update(
                revision_id=_id(),
                updated_at=_now(),
                status="open",
                cooldown_until=None,
                suppressed_until=None,
                satisfied_by=[],
                matches=[],
            )
            db.execute(
                "UPDATE knowledge_questions SET revision_id=?,metadata=?,checked_seq=0 WHERE id=?",
                (question["revision_id"], _json(question), question_id),
            )
        return self._normalize(question)

    def archive(self, question_id: str, *, revision_id: str) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            question = json.loads(self._row(db, question_id)["metadata"])
            if question["revision_id"] != revision_id:
                raise WorkspaceError("问题版本已变化，请刷新", 409)
            if question["status"] != "archived":
                question.update(revision_id=_id(), updated_at=_now(), status="archived")
                db.execute(
                    "UPDATE knowledge_questions SET revision_id=?,metadata=? WHERE id=?",
                    (question["revision_id"], _json(question), question_id),
                )
        return self._normalize(question)

    def refresh_due(self, limit: int | None = None) -> None:
        from .worker_settings import get_settings as get_worker_settings

        if limit is None:
            limit = get_worker_settings(self.workspace)["value"]["question_batch_size"]
        limit = max(0, min(limit, 20))
        with self.workspace.connection() as db:
            rows = db.execute(
                "SELECT id,revision_id FROM knowledge_questions WHERE json_extract(metadata,'$.status') NOT IN ('archived','closed','dismissed','suggested') AND checked_seq<(SELECT COALESCE(MAX(seq),0) FROM knowledge_revisions) ORDER BY checked_seq,id LIMIT ?",
                (limit,),
            ).fetchall()
        for row in rows:
            try:
                self.check(row["id"], revision_id=row["revision_id"])
            except WorkspaceError as exc:
                if exc.status != 409:
                    raise

    def monthly_focus_review(self, usage_store: Any, branch_store: Any) -> dict[str, Any]:
        """§8.5 月度关注回顾：Top-5 未命中、60天冷分支（锁定仅提示不删）、探针闭环与来源贡献。"""
        top_misses = usage_store.top_misses(days=30, limit=5)
        source_contribs = usage_store.source_contributions()
        all_q = self.list_questions()["questions"]
        satisfied_count = sum(1 for q in all_q if q["demand_state"] == "satisfied")
        insufficient_count = sum(1 for q in all_q if q["demand_state"] == "insufficient")
        active_count = sum(1 for q in all_q if q["demand_state"] == "active")

        sixty_days_ago = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat(
            timespec="microseconds"
        )
        cold_branches = []
        for b in branch_store.list():
            has_recent = False
            with self.workspace.connection() as db:
                if db.execute(
                    "SELECT 1 FROM knowledge_revisions WHERE json_extract(metadata,'$.primary_topic')=? AND json_extract(metadata,'$.branch')=? AND json_extract(metadata,'$.updated_at')>=? LIMIT 1",
                    (b["domain"], b["name"], sixty_days_ago),
                ).fetchone():
                    has_recent = True
            if not has_recent:
                cold_branches.append(
                    {
                        **b,
                        "suggestion": "锁定分支仅提示观察，不建议删除"
                        if b["locked"]
                        else "连续 60 天无变化，建议降低采集频率或归档观察",
                    }
                )
        return {
            "generated_at": _now(),
            "top_misses": top_misses,
            "cold_branches": cold_branches,
            "probe_stats": {
                "active": active_count,
                "satisfied": satisfied_count,
                "insufficient": insufficient_count,
            },
            "source_contributions": source_contribs,
        }
