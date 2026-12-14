"""正式知识发布、四节结构化页面、KeyAssertion、Knowledge Diff、有据问答与冷启动基线。"""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from . import material_catalog as catalog
from .output_language import QA, read_value as read_output_language, workspace_words, template_words
from mica.core.schema import track_search_changes
from mica.knowledge.gate import VerificationGate
from mica.knowledge.workspace import PAGE_SIZE, WorkspaceError, WorkspaceStore, _id, _json, _now

CHANGE_KINDS = {
    "NEW",
    "UPDATE",
    "STRENGTHEN",
    "CONTRADICT",
    "SUPERSEDE",
    "NO_CHANGE",
    "SUPPLEMENT",
    "CONNECT",
    "GAP",
}
PHASES = {"baseline", "baseline_recent", "steady"}


def _strictest_visibility(*values: str | None) -> str:
    cleaned = [v for v in values if v]
    if cleaned and all(v == "public_source" for v in cleaned):
        return "public_source"
    return "local_only"


class KnowledgeStore:
    def __init__(
        self,
        workspace: WorkspaceStore,
        gate: VerificationGate | None = None,
    ):
        self.workspace = workspace
        self.gate = gate or VerificationGate(workspace)
        self._publish_hooks: list[Callable[[dict[str, Any]], None]] = []

    def add_publish_hook(self, hook: Callable[[dict[str, Any]], None]) -> None:
        self._publish_hooks.append(hook)

    def open(self) -> None:
        self.gate.open()
        with self.workspace.connection(write=True) as db:
            for sql in (
                "CREATE TABLE IF NOT EXISTS knowledge_pages (id TEXT PRIMARY KEY, revision_id TEXT NOT NULL, domain TEXT NOT NULL, status TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS knowledge_revisions (seq INTEGER PRIMARY KEY AUTOINCREMENT, revision_id TEXT UNIQUE NOT NULL, page_id TEXT NOT NULL REFERENCES knowledge_pages(id), metadata TEXT NOT NULL, body_hash TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS knowledge_requests (request_id TEXT PRIMARY KEY, payload_hash TEXT NOT NULL, revision_id TEXT NOT NULL REFERENCES knowledge_revisions(revision_id))",
                "CREATE INDEX IF NOT EXISTS knowledge_current ON knowledge_pages(status,domain)",
                """CREATE TABLE IF NOT EXISTS knowledge_claims (
                    claim_id TEXT PRIMARY KEY,
                    page_id TEXT NOT NULL REFERENCES knowledge_pages(id),
                    revision_id TEXT NOT NULL,
                    page_section_ref TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    assertion TEXT NOT NULL,
                    qualifiers TEXT NOT NULL,
                    source_family_id TEXT NOT NULL,
                    target_claim_id TEXT,
                    is_key INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL
                )""",
                "CREATE INDEX IF NOT EXISTS claims_page_idx ON knowledge_claims(page_id, revision_id)",
                """CREATE TABLE IF NOT EXISTS probe_triggers (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    topic_key TEXT NOT NULL,
                    public_query TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )""",
            ):
                db.execute(sql)
            page_cols = {r[1] for r in db.execute("PRAGMA table_info(knowledge_pages)")}
            if "trust_tier" not in page_cols:
                db.execute(
                    "ALTER TABLE knowledge_pages ADD COLUMN trust_tier TEXT NOT NULL DEFAULT 'human_verified'"
                )
            track_search_changes(db, "knowledge_pages", "knowledge_revisions")
        self.workspace.search_page_entry = self._read_entry

    @staticmethod
    def _current(db: Any, page_id: str) -> Any:
        row = db.execute(
            "SELECT r.* FROM knowledge_pages p JOIN knowledge_revisions r ON r.revision_id=p.revision_id WHERE p.id=?",
            (page_id,),
        ).fetchone()
        if row is None:
            raise WorkspaceError("知识页不存在", 404)
        return row

    @staticmethod
    def _entry(row: Any) -> dict[str, Any]:
        meta = json.loads(row["metadata"])
        meta.setdefault("trust_tier", "human_verified")
        return {**meta, "seq": row["seq"]}

    def rename_title(self, page_id: str, title: str) -> dict[str, Any]:
        title = title.strip()
        if not title or len(title) > 500:
            raise WorkspaceError("标题须为1至500字符", 422)
        with self.workspace.connection(write=True) as db:
            row = self._current(db, page_id)
            meta = json.loads(row["metadata"])
            meta["title"] = title
            meta["updated_at"] = _now()
            db.execute("UPDATE knowledge_revisions SET metadata=? WHERE revision_id=?", (_json(meta), row["revision_id"]))
        if meta.get("source_item_id"):
            try:
                self.workspace.rename_item_title(meta["source_item_id"], title)
            except WorkspaceError:
                pass
        self.workspace.sync_search(page_id=page_id)
        return {"entry": meta}

    def _read_entry(self, row: Any, *, source_db: Any = None) -> dict[str, Any]:
        entry = self._entry(row)
        try:
            self.workspace.read_object(row["body_hash"])
            with (nullcontext(source_db) if source_db is not None else self.workspace.connection()) as db:
                item = self._evidence(
                    db, entry["source_item_id"], entry["source_revision_id"]
                )
            if any(
                entry.get(key) != item.get(key)
                for key in ("excerpt", "source_sha256", "start_line", "end_line")
            ):
                raise WorkspaceError("知识与原文绑定不匹配", 409)
            entry["visibility"] = _strictest_visibility(
                entry.get("visibility", "local_only"),
                item.get("visibility", "local_only"),
            )
        except WorkspaceError as exc:
            if exc.status not in (404, 409):
                raise
            return {
                **entry,
                "excerpt": "",
                "conditions": "",
                "status": "retracted",
                "evidence_status": "unavailable",
                "visibility": _strictest_visibility(entry.get("visibility", "local_only")),
                "warning": "来源已撤回或证据失效，原文已停止提供",
            }
        return entry

    def _receipt(
        self, db: Any, request_id: str, payload_hash: str
    ) -> dict[str, Any] | None:
        row = db.execute(
            "SELECT r.*,q.payload_hash FROM knowledge_requests q JOIN knowledge_revisions r ON r.revision_id=q.revision_id WHERE q.request_id=?",
            (request_id,),
        ).fetchone()
        if row is None:
            return None
        if row["payload_hash"] != payload_hash:
            raise WorkspaceError("请求标识已用于不同内容", 409)
        return self._read_entry(row)

    @staticmethod
    def _request(payload: dict[str, Any], request_id: str, confirm: bool) -> str:
        if confirm is not True or not request_id or len(request_id) > 200:
            raise WorkspaceError("需要明确确认与有效请求标识", 422)
        return hashlib.sha256(_json(payload).encode("utf-8")).hexdigest()

    def _evidence(self, db: Any, item_id: str, revision_id: str) -> dict[str, Any]:
        row = db.execute(
            "SELECT r.*,i.source_hash,c.metadata AS current_metadata FROM items i JOIN item_revisions r ON r.item_id=i.id JOIN item_revisions c ON c.revision_id=i.revision_id WHERE i.id=? AND r.revision_id=?",
            (item_id, revision_id),
        ).fetchone()
        if row is None:
            raise WorkspaceError("资料版本不存在", 409)
        item, current = json.loads(row["metadata"]), json.loads(row["current_metadata"])
        if current.get("status") == "withdrawn" or current.get("origin") == "feed_metadata":
            raise WorkspaceError("来源已撤回授权，原文不可继续使用", 409)
        if item.get("origin") == "feed_metadata" or item.get("status") not in (
            "excerpt_reviewed",
            "ai_anchored",
        ):
            raise WorkspaceError("仅允许发布已核对或已自动锚定的原文摘录", 409)
        if (
            item.get("id") != item_id
            or item.get("revision_id") != revision_id
            or item.get("source_sha256") != row["source_hash"]
            or current.get("source_sha256") != row["source_hash"]
        ):
            raise WorkspaceError("资料身份与原始对象绑定不匹配", 409)
        self.workspace.read_object(item["source_sha256"])
        try:
            text = self.workspace.read_object(row["text_hash"]).decode("utf-8")
        except UnicodeError as exc:
            raise WorkspaceError("原文文本编码损坏", 409) from exc
        excerpt = item.get("excerpt")
        start = text.find(excerpt) if isinstance(excerpt, str) and excerpt.strip() else -1
        if (
            start < 0
            or item.get("start_line") != text.count("\n", 0, start) + 1
            or item.get("end_line") != text.count("\n", 0, start + len(excerpt) - 1) + 1
        ):
            raise WorkspaceError("摘录与当前原文定位不匹配", 409)
        effective_vis = _strictest_visibility(
            item.get("visibility", "local_only"),
            current.get("visibility", "local_only"),
        )
        if item.get("visibility") != effective_vis:
            return {**item, "visibility": effective_vis}
        return item

    @staticmethod
    def _default_sections(
        *,
        conditions: str,
        excerpt: str,
        sections: dict[str, str] | None = None,
        words: dict[str, str] | None = None,
    ) -> dict[str, str]:
        raw = sections if isinstance(sections, dict) else {}
        words = words or template_words("zh-CN")
        return {
            "mechanism": str(raw.get("mechanism") or excerpt[:500]).strip(),
            "solutions_conditions": str(raw.get("solutions_conditions") or conditions).strip(),
            "tradeoffs": str(raw.get("tradeoffs") or words["unverified"]).strip(),
            "open_questions": str(raw.get("open_questions") or words["missing"]).strip(),
        }

    @staticmethod
    def _markdown(entry: dict[str, Any]) -> str:
        words = template_words(entry.get("output_language", "zh-CN"))
        quote = "\n".join("> " + line for line in entry["excerpt"].split("\n"))
        sections = entry.get("sections") or {}
        claims_block = "\n".join(
            f"- [{claim.get('claim_id')}] is_key: {bool(claim.get('is_key'))} | {claim.get('assertion')} | {words['conditions']}: {claim.get('qualifiers')} | source_family_id: {claim.get('source_family_id')}"
            for claim in entry.get("claims") or []
        )
        result = f"# {entry['title']}\n\n{words['publication']} · Mica {entry.get('verification_decision', 'allow')}\n\n"
        for key, label in (("mechanism", "mechanism"), ("solutions_conditions", "conditions"), ("tradeoffs", "tradeoffs"), ("open_questions", "open_questions")):
            value = sections.get(key, "")
            if key == "solutions_conditions":
                value = entry['conditions'] + "\n\n" + value
            result += f"## {words[label]}\n\n{value}\n\n"
        if claims_block:
            result += f"## {words['claims']}\n\n{claims_block}\n\n"
        result += (f"## {words['quote']}\n\n{quote}\n\n## {words['source']}\n\n"
            f"{words['source']}: {entry['source_item_id']}\n\n{words['version']}: {entry['source_revision_id']}\n\n"
            f"SHA-256: {entry['source_sha256']}\n\n{words['line']}: {entry['start_line']}–{entry['end_line']}\n\n"
            f"source_family_id: {entry.get('source_family_id', '')}\n\n"
            f"{words['phase']}: {entry.get('phase', 'steady')} · {words['change']}: {entry.get('change_kind', 'NEW')} · {words['status']}: {entry['status']}\n\n"
            f"{words['visibility']}: {entry.get('visibility', 'local_only')}\n")
        if entry.get('retraction_reason'):
            result += f"\nretraction_reason: {entry['retraction_reason']}\n"
        return result

    def publish(
        self,
        *,
        item_id: str,
        item_revision_id: str,
        conditions: str,
        request_id: str,
        confirm: bool,
        title: str = "",
        page_id: str | None = None,
        base_revision_id: str | None = None,
        sections: dict[str, str] | None = None,
        change_kind: str = "",
        phase: str = "steady",
        source_family_id: str = "",
        target_page_section_id: str = "",
        target_claim_id: str | None = None,
        claims: list[dict[str, Any]] | None = None,
        allow_disputed: bool = False,
        branch: str = "",
        version_tag: str = "",
        generated_title: str | None = None,
        trust_tier: str = "human_verified",
    ) -> dict[str, Any]:
        if trust_tier not in ("ai_anchored", "human_verified"):
            raise WorkspaceError("可信分层取值无效", 422)
        title, conditions = title.strip(), conditions.strip()
        if (
            not conditions
            or len(conditions) > 10000
            or len(title) > 500
            or not item_id
            or not item_revision_id
        ):
            raise WorkspaceError("请填写有效资料、适用条件与标题", 422)
        if phase not in PHASES:
            raise WorkspaceError("知识阶段必须为 baseline / baseline_recent / steady", 422)
        if change_kind and change_kind not in CHANGE_KINDS:
            raise WorkspaceError("知识变更类型无效", 422)

        payload = dict(
            action="publish",
            item_id=item_id,
            item_revision_id=item_revision_id,
            conditions=conditions,
            title=title,
            page_id=page_id,
            base_revision_id=base_revision_id,
            change_kind=change_kind,
            phase=phase,
        )
        digest = self._request(payload, request_id, confirm)
        with self.workspace.connection() as db:
            receipt = self._receipt(db, request_id, digest)
            if receipt is not None:
                return receipt
            item = self._evidence(db, item_id, item_revision_id)
            if WorkspaceStore._item(db, item_id)["revision_id"] != item_revision_id:
                raise WorkspaceError("资料版本已变化，请重新核对后发布", 409)
            previous_row = self._current(db, page_id) if page_id else None
            previous = self._entry(previous_row) if previous_row else None
            if previous_row is not None:
                self.workspace.read_object(previous_row["body_hash"])
        if previous and base_revision_id != previous["revision_id"]:
            raise WorkspaceError("知识基线已变化，请刷新后重新核对", 409)
        if not page_id and base_revision_id:
            raise WorkspaceError("新知识页不能指定已有基线", 422)

        resolved_kind = change_kind or ("UPDATE" if previous else "NEW")
        if previous and not change_kind and all(
            previous.get(key) == (title or item["title"] if key == "title" else item[key] if key in ("domain", "excerpt") else conditions)
            for key in ("title", "domain", "excerpt", "conditions")
        ):
            resolved_kind = (
                "SUPPLEMENT"
                if previous.get("source_revision_id") != item_revision_id
                else "NO_CHANGE"
            )

        family = source_family_id.strip() or (
            previous.get("source_family_id") if previous else None
        ) or item.get("origin_url") or f"local:{item['source_sha256'][:16]}"
        resolved_page_id = page_id or _id()
        section_ref = target_page_section_id.strip() or f"{resolved_page_id}#solutions_conditions"
        resolved_target_claim = target_claim_id or (
            previous["claims"][0]["claim_id"]
            if previous and previous.get("claims")
            else None
        )

        effective_visibility = (
            _strictest_visibility(previous.get("visibility", "local_only"), item.get("visibility", "local_only"))
            if previous
            else _strictest_visibility(item.get("visibility", "local_only"))
        )

        # P02: 调用统一七维 VerificationGate（严禁伪造语义 PASS）
        verification = self.gate.evaluate(
            policy="engine_knowledge",
            target_type="knowledge_page",
            target_id=resolved_page_id,
            revision_id=item_revision_id,
            context={
                "source_sha256": item["source_sha256"],
                "excerpt_reviewed": True,
                "start_line": item["start_line"],
                "end_line": item["end_line"],
                "origin": item.get("origin", "user_provided"),
                "conditions": conditions,
                "withdrawn": item.get("status") == "withdrawn",
                "has_conflict": resolved_kind == "CONTRADICT",
                "change_kind": resolved_kind,
                "visibility": effective_visibility,
                "license_status": item.get("license_status", "unknown"),
                "independent_source_count": 2 if resolved_kind == "STRENGTHEN" else 1,
            },
        )
        if verification["decision"] == "block":
            raise WorkspaceError("证据门禁阻断发布：存在不可接受的完整性、撤权或派生循环风险", 409)
        if verification["factual_verdict"] == "CONFLICT" and not allow_disputed:
            raise WorkspaceError("存在冲突证据，请显式勾选以「争议记录」发布", 409)

        final_status = (
            "disputed"
            if verification["factual_verdict"] == "CONFLICT" or resolved_kind == "CONTRADICT"
            else "active"
        )
        rev_id = _id()
        with self.workspace.connection() as db:
            output_language = read_output_language(db)["language"]
        normalized_sections = self._default_sections(
            conditions=conditions, excerpt=item["excerpt"], sections=sections, words=template_words(output_language)
        )

        claim_rows: list[dict[str, Any]] = []
        raw_claims = claims if isinstance(claims, list) and claims else [
            {
                "subject": title or item["title"],
                "assertion": item["excerpt"][:300],
                "qualifiers": conditions,
                "is_key": True,
                "page_section_ref": section_ref,
            }
        ]
        for c in raw_claims[:10]:
            claim_rows.append(
                {
                    "claim_id": str(c.get("claim_id") or _id()),
                    "page_id": resolved_page_id,
                    "revision_id": rev_id,
                    "page_section_ref": str(c.get("page_section_ref") or section_ref),
                    "subject": str(c.get("subject") or (title or item["title"]))[:200],
                    "assertion": str(c.get("assertion") or item["excerpt"][:300])[:1000],
                    "qualifiers": str(c.get("qualifiers") or conditions)[:500],
                    "source_family_id": family,
                    "target_claim_id": c.get("target_claim_id") or resolved_target_claim,
                    "is_key": bool(c.get("is_key", True)),
                    "status": final_status,
                }
            )

        if generated_title is not None and (not isinstance(generated_title, str) or not generated_title.strip() or len(generated_title) > 500):
            raise WorkspaceError("生成标题须为1至500字符", 422)
        entry = dict(
            id=resolved_page_id,
            revision_id=rev_id,
            base_revision_id=previous["revision_id"] if previous else None,
            title=generated_title if generated_title is not None else title or item["title"],
            output_language=output_language,
            domain=item["domain"],
            branch=branch.strip() or previous.get("branch", "") if previous else branch.strip(),
            version_tag=version_tag.strip(),
            excerpt=item["excerpt"],
            conditions=conditions,
            sections=normalized_sections,
            claims=claim_rows,
            source_item_id=item_id,
            source_revision_id=item_revision_id,
            source_sha256=item["source_sha256"],
            source_family_id=family,
            target_page_section_id=section_ref,
            target_claim_id=resolved_target_claim,
            start_line=item["start_line"],
            end_line=item["end_line"],
            updated_at=_now(),
            status=final_status,
            change_kind=resolved_kind,
            phase=phase,
            visibility=effective_visibility,
            verification_id=verification["id"],
            verification_decision=verification["decision"],
            factual_verdict=verification["factual_verdict"],
            verification_scope="structured_excerpt_with_gate",
            trust_tier=trust_tier,
        )
        if item.get("topics"):
            entry["topics"] = item["topics"]

        same = (
            previous is not None
            and resolved_kind == "NO_CHANGE"
            and all(
                previous.get(k) == entry.get(k)
                for k in ("title", "domain", "excerpt", "conditions", "sections")
            )
        )
        body_hash = (
            self.workspace.write_object(self._markdown(entry).encode("utf-8"))
            if not same
            else None
        )
        with self.workspace.connection(write=True) as db:
            receipt = self._receipt(db, request_id, digest)
            if receipt is not None:
                return receipt
            self._evidence(db, item_id, item_revision_id)
            if WorkspaceStore._item(db, item_id)["revision_id"] != item_revision_id:
                raise WorkspaceError("资料版本已变化，请重新核对后发布", 409)
            if page_id and self._current(db, page_id)["revision_id"] != base_revision_id:
                raise WorkspaceError("知识基线已变化，请刷新后重新核对", 409)
            if same:
                db.execute(
                    "INSERT INTO knowledge_requests VALUES (?,?,?)",
                    (request_id, digest, previous["revision_id"]),
                )
                return previous
            self.workspace.read_object(body_hash)
            if not page_id:
                db.execute(
                    "INSERT INTO knowledge_pages(id,revision_id,domain,status,trust_tier) VALUES (?,?,?,?,?)",
                    (entry["id"], entry["revision_id"], entry["domain"], entry["status"], trust_tier),
                )
            db.execute(
                "INSERT INTO knowledge_revisions(revision_id,page_id,metadata,body_hash) VALUES (?,?,?,?)",
                (entry["revision_id"], entry["id"], _json(entry), body_hash),
            )
            for claim in claim_rows:
                db.execute(
                    "INSERT INTO knowledge_claims VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        claim["claim_id"],
                        claim["page_id"],
                        claim["revision_id"],
                        claim["page_section_ref"],
                        claim["subject"],
                        claim["assertion"],
                        claim["qualifiers"],
                        claim["source_family_id"],
                        claim["target_claim_id"],
                        int(claim["is_key"]),
                        claim["status"],
                    ),
                )
            db.execute(
                "UPDATE knowledge_pages SET revision_id=?,domain=?,status=?,trust_tier=? WHERE id=?",
                (entry["revision_id"], entry["domain"], entry["status"], trust_tier, entry["id"]),
            )
            db.execute(
                "INSERT INTO knowledge_requests VALUES (?,?,?)",
                (request_id, digest, entry["revision_id"]),
            )
            saved_entry = self._entry(self._current(db, entry["id"]))

        self.workspace.sync_search(page_id=saved_entry["id"])
        for hook in self._publish_hooks:
            hook(saved_entry)
        return saved_entry

    def publish_baseline(
        self,
        *,
        domain: str,
        branch: str,
        item_id: str,
        item_revision_id: str,
        conditions: str,
        request_id: str,
        has_explicit_version: bool = False,
        version_tag: str = "",
        newer_item_id: str = "",
        newer_item_revision_id: str = "",
        newer_conditions: str = "",
        newer_version_tag: str = "",
    ) -> dict[str, Any]:
        """冷启动领域基线构建：先现状、后变化；无版本号普通网页绝不伪造 90 天 Diff（V03f）。"""
        domain, branch = domain.strip(), branch.strip()
        if not domain or not branch:
            raise WorkspaceError("领域与分支名称不能为空", 422)
        if newer_item_id and not has_explicit_version:
            raise WorkspaceError(
                "普通无版本号网页不允许构造 90 天对比基线，请仅建立现状页或提供带显式版本号的权威规范",
                422,
            )
        words = workspace_words(self.workspace)
        base_entry = self.publish(
            item_id=item_id,
            item_revision_id=item_revision_id,
            conditions=conditions,
            title=f"[{branch}] 领域现状基线" + (f" ({version_tag})" if version_tag else ""),
            generated_title=f"[{branch}] {words['baseline']}" + (f" ({version_tag})" if version_tag else ""),
            request_id=f"{request_id}:base",
            confirm=True,
            phase="baseline",
            branch=branch,
            version_tag=version_tag,
            sections={
                "mechanism": f"{words['mechanism']}: {branch}",
                "solutions_conditions": conditions,
                "tradeoffs": words["unverified"],
                "open_questions": words["open_questions"],
            },
        )
        recent_entry = None
        if has_explicit_version and newer_item_id and newer_item_revision_id:
            recent_entry = self.publish(
                item_id=newer_item_id,
                item_revision_id=newer_item_revision_id,
                conditions=newer_conditions or conditions,
                title=f"[{branch}] 领域现状基线" + (f" ({newer_version_tag})" if newer_version_tag else ""),
                generated_title=f"[{branch}] {words['baseline']}" + (f" ({newer_version_tag})" if newer_version_tag else ""),
                page_id=base_entry["id"],
                base_revision_id=base_entry["revision_id"],
                request_id=f"{request_id}:recent",
                confirm=True,
                change_kind="UPDATE",
                phase="baseline_recent",
                branch=branch,
                version_tag=newer_version_tag,
            )
        return {
            "baseline_entry": base_entry,
            "recent_entry": recent_entry,
            "versioned_diff_created": recent_entry is not None,
        }

    def verify_to_l3(self, page_id: str, *, revision_id: str) -> dict[str, Any]:
        """将 L2 (ai_anchored) 知识页及底层原文摘录原地升格为 L3 (human_verified)。"""
        with self.workspace.connection(write=True) as db:
            row = self._current(db, page_id)
            entry = self._entry(row)
            if revision_id and entry["revision_id"] != revision_id:
                raise WorkspaceError("知识版本已变化，请刷新后再核验", 409)
            if entry.get("status") == "retracted":
                raise WorkspaceError("已撤回的知识不能升格为权威", 409)
            self._evidence(db, entry["source_item_id"], entry["source_revision_id"])
            item_row = WorkspaceStore._item(db, entry["source_item_id"])
            item_meta = json.loads(item_row["metadata"])
            self.workspace.mark_item_verified(
                item_meta["id"], db=db, update_status=True, sync_index=False
            )
            entry["trust_tier"] = "human_verified"
            entry["updated_at"] = _now()
            db.execute(
                "UPDATE knowledge_revisions SET metadata=? WHERE revision_id=?",
                (_json(entry), entry["revision_id"]),
            )
            db.execute(
                "UPDATE knowledge_pages SET trust_tier='human_verified' WHERE id=?",
                (page_id,),
            )
            verified = self._read_entry(self._current(db, page_id))
        self.workspace.sync_search(item_id=entry.get("source_item_id") or "", page_id=page_id)
        return verified

    def diff(
        self,
        page_id: str,
        *,
        from_revision_id: str | None = None,
        to_revision_id: str | None = None,
    ) -> dict[str, Any]:
        """结构化 Claim 与四节条件对齐 Diff，而非原始字符串 Diff。"""
        with self.workspace.connection() as db:
            rows = db.execute(
                "SELECT * FROM knowledge_revisions WHERE page_id=? ORDER BY seq ASC",
                (page_id,),
            ).fetchall()
            if not rows:
                raise WorkspaceError("知识页不存在", 404)
            by_rev = {r["revision_id"]: self._read_entry(r) for r in rows}
            target_rev = to_revision_id or rows[-1]["revision_id"]
            if target_rev not in by_rev:
                raise WorkspaceError("目标知识修订不存在", 404)
            target = by_rev[target_rev]
            if from_revision_id:
                if from_revision_id not in by_rev:
                    raise WorkspaceError("基线知识修订不存在", 404)
                base = by_rev[from_revision_id]
            else:
                idx = [r["revision_id"] for r in rows].index(target_rev)
                base = by_rev[rows[idx - 1]["revision_id"]] if idx > 0 else None

        base_sections = (base or {}).get("sections") or {}
        curr_sections = target.get("sections") or {}
        section_labels = {
            "mechanism": "原理与机制",
            "solutions_conditions": "方案与适用条件",
            "tradeoffs": "技术取舍",
            "open_questions": "开放问题",
        }
        section_diffs = []
        for key, label in section_labels.items():
            old_v = str(base_sections.get(key) or "")
            new_v = str(curr_sections.get(key) or "")
            if old_v != new_v:
                section_diffs.append(
                    {"section": key, "label": label, "before": old_v, "after": new_v}
                )

        base_claims = {c["claim_id"]: c for c in (base or {}).get("claims", [])}
        claim_diffs = []
        for c in target.get("claims", []):
            prev_c = base_claims.get(c.get("target_claim_id") or c["claim_id"])
            claim_diffs.append(
                {
                    "claim_id": c["claim_id"],
                    "target_claim_id": c.get("target_claim_id"),
                    "is_key": c.get("is_key", False),
                    "before_assertion": prev_c["assertion"] if prev_c else None,
                    "after_assertion": c["assertion"],
                    "before_qualifiers": prev_c["qualifiers"] if prev_c else None,
                    "after_qualifiers": c["qualifiers"],
                    "source_family_id": c.get("source_family_id"),
                }
            )

        return {
            "page_id": page_id,
            "title": target["title"],
            "domain": target["domain"],
            "base_release_id": base["revision_id"] if base else None,
            "current_release_id": target["revision_id"],
            "change_kind": target.get("change_kind", "NEW"),
            "phase": target.get("phase", "steady"),
            "status": target.get("status"),
            "conditions_before": base.get("conditions") if base else None,
            "conditions_after": target.get("conditions"),
            "excerpt_before": base.get("excerpt") if base else None,
            "excerpt_after": target.get("excerpt"),
            "section_diffs": section_diffs,
            "claim_diffs": claim_diffs,
            "evidence_refs": [
                {
                    "source_item_id": target["source_item_id"],
                    "source_revision_id": target["source_revision_id"],
                    "source_sha256": target["source_sha256"],
                    "start_line": target["start_line"],
                    "end_line": target["end_line"],
                }
            ],
            "verification_id": target.get("verification_id"),
            "verification_decision": target.get("verification_decision"),
        }

    @staticmethod
    def _public_terms(query: str) -> str:
        """从用户问题提取脱敏后的通用公开词根作为探针候选词（P01 边界）。"""
        tokens = re.findall(r"[A-Za-z0-9_.\-/]{2,}|[\u4e00-\u9fff]{2,}", query)
        stop = {"我们", "当前", "本地", "内部", "请问", "如何", "怎么", "有哪些", "是否"}
        kept = [t for t in tokens if t not in stop][:6]
        return " ".join(kept) if kept else query[:80]

    def qa(
        self,
        *,
        query: str,
        domain: str = "",
        session_id: str = "default",
        usage: Any = None,
    ) -> dict[str, Any]:
        """本地有据问答；证据不足明确返回 unknown 并触发 1h 去重的 Q1 探针建议。"""
        with self.workspace.connection() as db:
            language = read_output_language(db)["language"]
        phrases = QA.get(language, QA["zh-CN"])
        query = query.strip()
        if not query or len(query) > 1000:
            raise WorkspaceError("请输入不超过1000字符的问题", 422)
        terms = [t.lower() for t in re.split(r"[\s,，。？?、]+", query) if len(t) >= 2]
        if not terms:
            terms = [query.lower()]

        data = self.list_entries(domain=domain, query="", offset=0)
        scored: list[tuple[int, dict[str, Any]]] = []
        for entry in data["entries"]:
            hay = " ".join(
                [
                    entry.get("title", ""),
                    entry.get("conditions", ""),
                    entry.get("excerpt", ""),
                    " ".join((entry.get("sections") or {}).values()),
                ]
            ).lower()
            hits = sum(1 for t in terms if t in hay)
            if hits > 0:
                scored.append((hits, entry))
        scored.sort(key=lambda pair: pair[0], reverse=True)

        # 从当前智库的入库资料补充有据问答候选。
        item_citations: list[dict[str, Any]] = []
        if len(scored) < 5 and terms:
            need = 5 - len(scored)
            covered_sources = {e.get("source_item_id") for _, e in scored if e.get("source_item_id")}
            from mica.search.pipeline import get_search_runtime
            from mica.search.port import RetrievalFilter

            rt = get_search_runtime(self.workspace)
            rt.coordinator.ensure_indexed()
            flt = RetrievalFilter(domains=(domain,) if domain else (), scope="active")
            doc_res = rt.pipeline.search_docs(query, flt, limit=24)
            cand_item_ids = [
                str(c.meta.get("source_id") or "")
                for c in doc_res.hits
                if c.meta.get("source_type") == "item" and c.meta.get("source_id")
            ]
            cand_rows: list[Any] = []
            with self.workspace.connection() as db:
                if cand_item_ids:
                    ph = ",".join("?" for _ in cand_item_ids)
                    cand_rows = db.execute(
                        f"""SELECT ir.metadata FROM items i
                           JOIN item_revisions ir ON ir.revision_id=i.revision_id
                           {catalog.JOIN}
                           WHERE i.id IN ({ph}) AND {catalog.SCOPES['active']}""",
                        cand_item_ids,
                    ).fetchall()
                if not cand_rows:
                    cand_rows = db.execute(
                        f"""SELECT ir.metadata FROM items i
                           JOIN item_revisions ir ON ir.revision_id=i.revision_id
                           {catalog.JOIN}
                           WHERE (?='' OR i.domain=?)
                             AND {catalog.SCOPES['active']}
                             AND instr(lower(json_extract(ir.metadata,'$.title') || ' ' || coalesce(json_extract(ir.metadata,'$.summary'),'')), lower(?)) > 0
                           LIMIT 20""",
                        (domain, domain, terms[0]),
                    ).fetchall()
            item_scored: list[tuple[int, dict[str, Any]]] = []
            for r in cand_rows:
                m = json.loads(r["metadata"])
                if m["id"] in covered_sources or m.get("status") in ("withdrawn", "revoked", "deleted"):
                    continue
                if domain and m.get("domain") != domain:
                    continue
                hay = f"{m.get('title', '')} {m.get('summary', '')} {m.get('excerpt', '')}".lower()
                hits = sum(1 for t in terms if t in hay)
                if hits > 0:
                    item_scored.append((hits, m))
            item_scored.sort(key=lambda pair: pair[0], reverse=True)
            for _, m in item_scored[:need]:
                item_citations.append(
                    {
                        "page_id": "",
                        "revision_id": m.get("revision_id") or "",
                        "title": m["title"],
                        "domain": m.get("domain") or "未分类",
                        "conditions": "已入库研究资料",
                        "excerpt": (m.get("excerpt") or m.get("summary") or m["title"])[:260],
                        "source_item_id": m["id"],
                        "start_line": m.get("start_line") or 1,
                        "end_line": m.get("end_line") or 1,
                    }
                )

        if scored or item_citations:
            top = [entry for _, entry in scored[:5]]
            citations = (
                [
                    {
                        "page_id": e["id"],
                        "revision_id": e["revision_id"],
                        "title": e["title"],
                        "domain": e["domain"],
                        "conditions": e["conditions"],
                        "excerpt": e["excerpt"],
                        "source_item_id": e["source_item_id"],
                        "start_line": e["start_line"],
                        "end_line": e["end_line"],
                        "visibility": e.get("visibility", "local_only"),
                    }
                    for e in top
                ]
                + item_citations
            )[:5]
            if usage is not None:
                for entry in top:
                    usage.record_event(
                        target_type="knowledge_page",
                        target_id=entry["id"],
                        release_id=entry["revision_id"],
                        action="cited_in_answer",
                        actor="user",
                        visibility=entry.get("visibility", "local_only"),
                    )
            answer_lines = [
                phrases[0].format(count=len(citations)) + "\n"
            ]
            for idx, c in enumerate(citations, 1):
                answer_lines.append(
                    f"{idx}. **{c['title']}** ({phrases[1]}: {c['conditions']})\n   {phrases[2].format(start=c['start_line'], end=c['end_line'])}: {c['excerpt'][:220]}"
                )
            return {
                "answer_status": "answered",
                "output_language": language, "language_mode": "template",
                "query": query,
                "domain": domain,
                "answer": "\n\n".join(answer_lines),
                "citations": citations,
                "probe_suggestion": None,
            }

        # 证据不足：记录未命中并在同会话 1h 内合并提示 1 次 Q1 探针
        if usage is not None:
            usage.record_miss(origin="qa_miss", query=query, domain=domain)
        topic_key = hashlib.sha256(
            f"{domain}|{' '.join(sorted(terms))}".encode("utf-8")
        ).hexdigest()[:24]
        one_hour_ago = (
            datetime.now(timezone.utc) - timedelta(hours=1)
        ).isoformat(timespec="microseconds")
        public_query = self._public_terms(query)
        with self.workspace.connection(write=True) as db:
            recent = db.execute(
                "SELECT id FROM probe_triggers WHERE session_id=? AND topic_key=? AND created_at>=? LIMIT 1",
                (session_id or "default", topic_key, one_hour_ago),
            ).fetchone()
            if recent is None:
                db.execute(
                    "INSERT INTO probe_triggers VALUES (?,?,?,?,?)",
                    (_id(), session_id or "default", topic_key, public_query, _now()),
                )
                probe = {
                    "should_prompt": True,
                    "origin": "qa_miss",
                    "text": query,
                    "public_query": public_query,
                    "domain": domain,
                    "session_id": session_id or "default",
                }
            else:
                probe = {
                    "should_prompt": False,
                    "deduplicated": True,
                    "reason": "同会话 1 小时内近似追问已合并提示过待解问题探针",
                }
        return {
            "answer_status": "unknown",
            "query": query,
            "domain": domain,
            "answer": phrases[3],
            "output_language": language, "language_mode": "template",
            "citations": [],
            "probe_suggestion": probe,
        }

    def retract(
        self,
        page_id: str,
        *,
        revision_id: str,
        reason: str,
        request_id: str,
        confirm: bool,
    ) -> dict[str, Any]:
        reason = reason.strip()
        if not reason or len(reason) > 10000:
            raise WorkspaceError("请填写不超过10000字符的撤回原因", 422)
        digest = self._request(
            dict(action="retract", page_id=page_id, revision_id=revision_id, reason=reason),
            request_id,
            confirm,
        )
        with self.workspace.connection() as db:
            receipt = self._receipt(db, request_id, digest)
            if receipt is not None:
                return receipt
            row = self._current(db, page_id)
            entry = self._entry(row)
            self.workspace.read_object(row["body_hash"])
        if entry["revision_id"] != revision_id:
            raise WorkspaceError("知识版本已变化", 409)
        if entry["status"] == "retracted":
            raise WorkspaceError("知识页已撤回", 409)
        entry.update(
            revision_id=_id(),
            updated_at=_now(),
            status="retracted",
            change_kind="RETRACT",
            retraction_reason=reason,
        )
        entry.pop("seq", None)
        body_hash = self.workspace.write_object(self._markdown(entry).encode("utf-8"))
        with self.workspace.connection(write=True) as db:
            receipt = self._receipt(db, request_id, digest)
            if receipt is not None:
                return receipt
            if self._current(db, page_id)["revision_id"] != revision_id:
                raise WorkspaceError("知识版本已变化", 409)
            self.workspace.read_object(body_hash)
            db.execute(
                "INSERT INTO knowledge_revisions(revision_id,page_id,metadata,body_hash) VALUES (?,?,?,?)",
                (entry["revision_id"], page_id, _json(entry), body_hash),
            )
            db.execute(
                "UPDATE knowledge_pages SET revision_id=?,status='retracted' WHERE id=?",
                (entry["revision_id"], page_id),
            )
            db.execute(
                "INSERT INTO knowledge_requests VALUES (?,?,?)",
                (request_id, digest, entry["revision_id"]),
            )
            retracted = self._entry(self._current(db, page_id))
        self.workspace.sync_search(page_id=page_id)
        for hook in self._publish_hooks:
            hook(retracted)
        return retracted

    def update_page_topics(self, page_id: str, *, topics: list[str]) -> dict[str, Any]:
        clean = self.workspace.clean_topics(topics)
        primary = clean[0]
        ts = _now()
        with self.workspace.connection() as db:
            row = self._current(db, page_id)
            entry = self._entry(row)
        source_item_id = entry.get("source_item_id")
        if source_item_id:
            try:
                self.workspace.update_item_topics(source_item_id, topics=clean)
                return self.get(page_id)["entry"]
            except WorkspaceError as exc:
                if exc.status != 404:
                    raise
        with self.workspace.connection(write=True) as db:
            row = self._current(db, page_id)
            entry = self._entry(row)
            entry["domain"] = primary
            entry["topics"] = clean
            entry["updated_at"] = ts
            entry.pop("seq", None)
            db.execute(
                "UPDATE knowledge_pages SET domain=? WHERE id=?",
                (primary, page_id),
            )
            db.execute(
                "UPDATE knowledge_revisions SET metadata=? WHERE revision_id=?",
                (_json(entry), row["revision_id"]),
            )
            updated = self._entry(self._current(db, page_id))
            updated["topics"] = clean
        self.workspace.sync_search(page_id=page_id)
        return updated

    def delete_page(
        self, page_id: str, *, delete_source_item: bool = False
    ) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            row = self._current(db, page_id)
            entry = self._entry(row)
            source_item_id = entry.get("source_item_id")
            tables = {
                r[0]
                for r in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            self.workspace._delete_pages_in_tx(db, tables, [page_id])
        deleted_source_item_id = None
        if delete_source_item and source_item_id:
            try:
                self.workspace.delete_item(source_item_id)
                deleted_source_item_id = source_item_id
            except WorkspaceError as exc:
                if exc.status != 404:
                    raise
        self.workspace.sync_search(page_id=page_id)
        return {
            "deleted": page_id,
            "deleted_source_item_id": deleted_source_item_id,
        }

    def list_entries(
        self,
        *,
        domain: str = "",
        query: str = "",
        offset: int = 0,
        include_disputed: bool = False,
        phase: str = "",
        public_only: bool = False,
    ) -> dict[str, Any]:
        statuses = "('active','disputed')" if include_disputed else "('active')"
        where, args = f"p.status IN {statuses}", []
        if public_only:
            where += " AND json_extract(r.metadata,'$.visibility')='public_source'"
        if phase:
            where += " AND json_extract(r.metadata,'$.phase')=?"
            args.append(phase)
        if offset < 0 or len(query) > 500 or len(domain) > 500:
            raise WorkspaceError("检索参数超出范围", 422)
        for term in query.split():
            where += " AND (json_extract(r.metadata,'$.title') LIKE ? ESCAPE '\\' OR json_extract(r.metadata,'$.excerpt') LIKE ? ESCAPE '\\' OR json_extract(r.metadata,'$.conditions') LIKE ? ESCAPE '\\')"
            pattern = (
                "%"
                + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                + "%"
            )
            args.extend([pattern] * 3)
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            if domain:
                has_item_topics = bool(
                    db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='item_topics'"
                    ).fetchone()
                )
                if has_item_topics:
                    where += " AND (p.domain=? OR EXISTS (SELECT 1 FROM item_topics it WHERE it.item_id=json_extract(r.metadata,'$.source_item_id') AND it.topic=?))"
                    args.extend([domain, domain])
                else:
                    where += " AND p.domain=?"
                    args.append(domain)
            total = db.execute(
                "SELECT COUNT(*) FROM knowledge_pages p JOIN knowledge_revisions r ON r.revision_id=p.revision_id WHERE "
                + where,
                args,
            ).fetchone()[0]
            rows = db.execute(
                "SELECT r.* FROM knowledge_pages p JOIN knowledge_revisions r ON r.revision_id=p.revision_id WHERE "
                + where
                + " ORDER BY r.seq DESC LIMIT ? OFFSET ?",
                (*args, PAGE_SIZE, offset),
            ).fetchall()
            topics_map = catalog.load_item_topics_map(db)
        entries = []
        for row in rows:
            entry = self._read_entry(row)
            if entry.get("evidence_status") == "unavailable":
                continue
            if public_only and entry.get("visibility") != "public_source":
                total = max(0, total - 1)
                continue
            sid = entry.get("source_item_id") or ""
            entry["topics"] = catalog.merge_topics(
                entry.get("domain") or "",
                [*(entry.get("topics") or []), *(topics_map.get(sid) or [])],
            )
            entries.append(entry)
        return dict(
            entries=entries,
            total=total,
            next_offset=offset + len(entries) if offset + len(entries) < total else None,
        )

    def changes(self, *, after: int = 0, public_only: bool = False) -> dict[str, Any]:
        if type(after) is not int or after < 0:
            raise WorkspaceError("变化游标无效", 400)
        sql = (
            "SELECT * FROM knowledge_revisions WHERE seq>? AND json_extract(metadata,'$.visibility')='public_source' ORDER BY seq LIMIT ?"
            if public_only
            else "SELECT * FROM knowledge_revisions WHERE seq>? ORDER BY seq LIMIT ?"
        )
        with self.workspace.connection() as db:
            rows = db.execute(sql, (after, PAGE_SIZE)).fetchall()
        entries = []
        for r in rows:
            entry = self._read_entry(r)
            if public_only and entry.get("visibility") != "public_source":
                continue
            entries.append(entry)
        return dict(
            entries=entries,
            next_after=rows[-1]["seq"] if rows else after,
        )

    def get(self, page_id: str, *, revision_id: str | None = None) -> dict[str, Any]:
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            rows = db.execute(
                "SELECT * FROM knowledge_revisions WHERE page_id=? ORDER BY seq DESC",
                (page_id,),
            ).fetchall()
            row = (
                next((r for r in rows if r["revision_id"] == revision_id), None)
                if revision_id
                else self._current(db, page_id)
            )
            if row is None:
                raise WorkspaceError("指定知识版本不存在", 404)
            entry = self._read_entry(row)
            history = [
                dict(entry) if r["revision_id"] == row["revision_id"] else self._read_entry(r)
                for r in rows
            ]
            if not revision_id:
                sid = entry.get("source_item_id") or ""
                topics_map = catalog.load_item_topics_map(db, [sid]) if sid else {}
                entry["topics"] = catalog.merge_topics(
                    entry.get("domain") or "",
                    [*(entry.get("topics") or []), *(topics_map.get(sid) or [])],
                )
        markdown = (
            "来源已撤回或证据失效，原文已停止提供。"
            if entry.get("evidence_status") == "unavailable"
            else self.workspace.read_object(row["body_hash"]).decode("utf-8")
        )
        verification = (
            self.gate.get(entry["verification_id"])
            if entry.get("verification_id")
            else None
        )
        return dict(
            entry=entry,
            history=history,
            markdown=markdown,
            verification=verification,
        )

    def export(
        self, page_id: str, revision_id: str | None = None
    ) -> tuple[str, str]:
        with self.workspace.connection() as db:
            row = (
                self._current(db, page_id)
                if revision_id is None
                else db.execute(
                    "SELECT * FROM knowledge_revisions WHERE page_id=? AND revision_id=?",
                    (page_id, revision_id),
                ).fetchone()
            )
            if row is None:
                raise WorkspaceError("知识版本不存在", 404)
        if self._read_entry(row).get("evidence_status") == "unavailable":
            raise WorkspaceError("来源已撤回或证据失效，禁止导出原文", 409)
        return (
            self.workspace.read_object(row["body_hash"]).decode("utf-8"),
            f"mica-knowledge-{row['revision_id']}.md",
        )
