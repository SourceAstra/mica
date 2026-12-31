"""Mica Studio：双模式首页、灵感池、独立审计、双锚点活文档、证据附录与多渠道发布。"""

from __future__ import annotations

from .output_language import IDEA, read_value as read_output_language, workspace_words

import hashlib
import html
import json
import re
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from sqlite3 import Connection
from typing import Any, Callable

from mica.config import runtime_config
from mica.knowledge import material_catalog as catalog
from mica.knowledge import runlog
from mica.knowledge.domain_policy import policy_for, single_policy_domain
from mica.knowledge.gate import VerificationGate
from mica.knowledge.settings import DEFAULT_DOMAIN_POLICY, DEFAULT_DOMAIN_PROMPTS
from mica.knowledge.source_recommendations import parse_model_object
from . import studio_evidence
from mica.knowledge.wechat_mp import WeChatRequestRejected
from mica.knowledge.workspace import guard_figures, object_writer, WorkspaceError, WorkspaceStore, _id, _json, _now
from mica.platform_compat import file_lock
from mica.skills.spec import validate_skill_name

RULE_VERSION = "mica.studio-audit/v0.3"
_IDEA_INSERT = """INSERT INTO studio_ideas(
    id,topic_key,title,angle,domain,origin,reason,score,score_breakdown,
    readiness_json,knowledge_refs,gaps_json,created_at,updated_at,pool,expires_at,saved)
VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""
DEFAULT_CREATOR_PROFILE = {
    "enabled": False,
    "identity": "专业研发 / 研究者",
    "channels": ["wechat_official_account", "markdown_blog"],
    "audiences": ["研发工程师", "技术专家"],
    "voice": "严谨、深入、结构化，优先解释原理与机制",
    "language": "zh-CN",
    "daily_ideas": {
        "enabled": True,
        "display_window": "08:30",
        "max_items": 5,
        "allow_history_synthesis": True,
        "excluded_topics": [],
    },
}


def brief_hash(brief):
    return hashlib.sha256(_json(brief).encode()).hexdigest()


def check_pending_push(db, output_id, *, automatic):
    if db.execute("""SELECT 1 FROM studio_wechat_pushes w WHERE w.output_id=? AND w.receipt_json IS NULL
        AND (? OR EXISTS(SELECT 1 FROM studio_pipeline_runs t
                         WHERE t.output_id=w.output_id AND t.wechat_attempt=w.attempt_id))""",
                  (output_id, automatic)).fetchone():
        raise WorkspaceError("上次提交结果不确定，请先核对公众号草稿箱", 409)


def page_topic_key(meta):
    return hashlib.sha256(f"{meta['primary_topic']}|{meta['id']}".encode()).hexdigest()[:20]


def _appear(db, batch_id, idea_id, day, rank):
    db.execute(
        "INSERT INTO studio_idea_appearances(id,batch_id,idea_id,local_date,rank) VALUES (?,?,?,?,?)",
        (_id(), batch_id, idea_id, day, rank + 1),
    )
    return rank + 1


def _idea_tombstoned(db, topic_key: str) -> bool:
    return db.execute("SELECT 1 FROM studio_idea_tombstones WHERE topic_key=?", (topic_key,)).fetchone() is not None


def strip_private_sections(body: str) -> str:
    return re.sub(r"(?m)^## (?:任务背景[^\n]*|[^\n]*`local_only`[^\n]*)\n[\s\S]*?(?=^## |\Z)", "", body).strip()


class StudioStore:
    def __init__(
        self,
        workspace: WorkspaceStore,
        gate: VerificationGate | None = None,
        usage: Any = None,
        settings: Any = None,
        *,
        on_usage_event: Callable[[dict[str, Any], Connection], None] | None = None,
    ):
        self.workspace = workspace
        self.gate = gate or VerificationGate(workspace)
        self.usage = usage
        self.settings = settings
        self._on_usage_event = on_usage_event
        self._impact_hooks: list[Callable[[dict[str, Any]], None]] = []

    def add_impact_hook(self, hook: Callable[[dict[str, Any]], None]) -> None:
        self._impact_hooks.append(hook)

    def open(self) -> None:
        self.gate.open()
        with self.workspace.connection(write=True) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='outputs'").fetchone():
                out_cols = {r[1] for r in db.execute("PRAGMA table_info(outputs)")}
                if "brief_json" not in out_cols:
                    db.execute("ALTER TABLE outputs ADD COLUMN brief_json TEXT NOT NULL DEFAULT '{}'")
            db.execute(
                """CREATE TABLE IF NOT EXISTS studio_audits (
                    id TEXT PRIMARY KEY, output_id TEXT NOT NULL REFERENCES outputs(id),
                    revision_id TEXT NOT NULL REFERENCES output_revisions(revision_id),
                    baseline_hash TEXT NOT NULL, object_hash TEXT NOT NULL)"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_studio_audits_lookup ON studio_audits(output_id, revision_id, baseline_hash)"
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS studio_evidence (
                    revision_id TEXT NOT NULL REFERENCES output_revisions(revision_id) ON DELETE CASCADE,
                    kind TEXT NOT NULL CHECK(kind IN ('review','applied')), payload TEXT NOT NULL,
                    PRIMARY KEY(revision_id,kind))"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS studio_releases (
                    id TEXT PRIMARY KEY, output_id TEXT NOT NULL REFERENCES outputs(id),
                    revision_id TEXT NOT NULL REFERENCES output_revisions(revision_id),
                    audit_id TEXT NOT NULL REFERENCES studio_audits(id), object_hash TEXT NOT NULL,
                    UNIQUE(output_id,revision_id))"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS creator_profile (
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    payload TEXT NOT NULL,
                    revision_id TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            db.execute(
                "INSERT OR IGNORE INTO creator_profile VALUES (1,?,?,?)",
                (_json(DEFAULT_CREATOR_PROFILE), _id(), _now()),
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS studio_idea_batches (
                    id TEXT PRIMARY KEY,
                    local_date TEXT NOT NULL,
                    trigger TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE NOT NULL,
                    status TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    baseline_release TEXT,
                    created_at TEXT NOT NULL
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS studio_ideas (
                    id TEXT PRIMARY KEY,
                    topic_key TEXT NOT NULL,
                    title TEXT NOT NULL,
                    angle TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    origin TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    score REAL NOT NULL,
                    score_breakdown TEXT NOT NULL,
                    readiness_json TEXT NOT NULL,
                    knowledge_refs TEXT NOT NULL,
                    gaps_json TEXT NOT NULL,
                    saved INTEGER NOT NULL DEFAULT 0,
                    dismissed INTEGER NOT NULL DEFAULT 0,
                    research_state TEXT NOT NULL DEFAULT 'not_started',
                    question_id TEXT,
                    project_ref TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    pool TEXT NOT NULL DEFAULT 'backup',
                    expires_at TEXT
                )"""
            )
            # 存量选题全部归备选区（升级不清任何数据）
            idea_cols = {r[1] for r in db.execute("PRAGMA table_info(studio_ideas)")}
            if "pool" not in idea_cols:
                db.execute("ALTER TABLE studio_ideas ADD COLUMN pool TEXT NOT NULL DEFAULT 'backup'")
            if "expires_at" not in idea_cols:
                db.execute("ALTER TABLE studio_ideas ADD COLUMN expires_at TEXT")
            db.execute(
                """CREATE TABLE IF NOT EXISTS studio_idea_appearances (
                    id TEXT PRIMARY KEY,
                    batch_id TEXT NOT NULL REFERENCES studio_idea_batches(id),
                    idea_id TEXT NOT NULL REFERENCES studio_ideas(id),
                    local_date TEXT NOT NULL,
                    rank INTEGER NOT NULL
                )"""
            )
            if "skipped" not in {r[1] for r in db.execute("PRAGMA table_info(studio_idea_appearances)")}:
                db.execute("ALTER TABLE studio_idea_appearances ADD COLUMN skipped INTEGER NOT NULL DEFAULT 0")
            db.execute("""CREATE TABLE IF NOT EXISTS studio_pipeline_runs(
                id TEXT PRIMARY KEY, source_key TEXT NOT NULL UNIQUE, output_id TEXT NOT NULL UNIQUE,
                revision_id TEXT NOT NULL, evidence TEXT NOT NULL, brief_hash TEXT NOT NULL,
                delivery TEXT NOT NULL, figures TEXT, profile_revision TEXT NOT NULL, target_length TEXT NOT NULL, max_rounds INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued', stage TEXT NOT NULL DEFAULT 'drafting',
                rounds INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL
            )""")
            run_columns = {r[1] for r in db.execute("PRAGMA table_info(studio_pipeline_runs)")}
            if "candidate_body" not in run_columns:
                db.execute("ALTER TABLE studio_pipeline_runs ADD COLUMN candidate_body TEXT")
            if "wechat_attempt" not in run_columns:
                db.execute("ALTER TABLE studio_pipeline_runs ADD COLUMN wechat_attempt TEXT")
            if "model_revision" in run_columns:
                db.execute("ALTER TABLE studio_pipeline_runs DROP COLUMN model_revision")
            db.execute("""CREATE TRIGGER IF NOT EXISTS studio_clear_candidate AFTER UPDATE OF revision_id ON outputs
                WHEN OLD.revision_id <> NEW.revision_id BEGIN
                    UPDATE studio_pipeline_runs SET candidate_body=NULL
                    WHERE output_id=NEW.id AND candidate_body IS NOT NULL;
                END""")
            if "idea_id" in run_columns:
                db.execute("ALTER TABLE studio_pipeline_runs RENAME COLUMN idea_id TO source_key")
            if "page_id" in run_columns:
                db.execute("ALTER TABLE studio_pipeline_runs RENAME COLUMN page_id TO evidence")
                db.execute("ALTER TABLE studio_pipeline_runs RENAME COLUMN page_revision TO brief_hash")
                for row in db.execute("""SELECT t.*,r.metadata FROM studio_pipeline_runs t
                        LEFT JOIN knowledge_revisions r ON r.revision_id=t.brief_hash""").fetchall():
                    page = json.loads(row["metadata"] or "{}")
                    refs = [dict(type="knowledge_page", id=row["evidence"], revision_id=row["brief_hash"],
                                 live_revision=page.get("source_revision_id"))]
                    brief = dict(target_length=row["target_length"], instructions=page.get("conditions"))
                    db.execute("UPDATE studio_pipeline_runs SET evidence=?,brief_hash=? WHERE id=?",
                               (_json(refs), brief_hash(brief), row["id"]))
            # 删除选题的墓碑：同 topic_key 的信号/专栏再刷新不重建
            db.execute(
                """CREATE TABLE IF NOT EXISTS studio_idea_tombstones (
                    topic_key TEXT PRIMARY KEY,
                    deleted_at TEXT NOT NULL
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS output_claim_refs (
                    id TEXT PRIMARY KEY,
                    output_id TEXT NOT NULL,
                    release_id TEXT NOT NULL,
                    page_id TEXT NOT NULL,
                    page_section_ref TEXT NOT NULL,
                    claim_id TEXT NOT NULL,
                    source_family_id TEXT NOT NULL,
                    evidence_item_id TEXT NOT NULL,
                    is_key INTEGER NOT NULL DEFAULT 1
                )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS claim_ref_lookup ON output_claim_refs(claim_id, evidence_item_id)"
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS impact_notices (
                    id TEXT PRIMARY KEY,
                    output_id TEXT NOT NULL,
                    release_id TEXT NOT NULL,
                    delta_id TEXT NOT NULL,
                    page_id TEXT NOT NULL,
                    affected_json TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    status TEXT NOT NULL,
                    valid_reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(output_id, release_id, delta_id)
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS channel_variants (
                    id TEXT PRIMARY KEY,
                    output_id TEXT NOT NULL,
                    release_id TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    status TEXT NOT NULL,
                    preflight_json TEXT NOT NULL,
                    approval_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS studio_wechat_pushes (
                    fingerprint TEXT PRIMARY KEY,
                    output_id TEXT NOT NULL REFERENCES outputs(id) ON DELETE CASCADE,
                    attempt_id TEXT NOT NULL,
                    receipt_json TEXT)"""
            )
            db.execute("CREATE INDEX IF NOT EXISTS studio_push_attempt ON studio_wechat_pushes(output_id,attempt_id)")
        self._migrate_studio_audits_drop_unique()
        self.workspace.inherit_revision = studio_evidence.inherit_applied

    def _migrate_studio_audits_drop_unique(self) -> None:
        """兼容存量库：移除早期 studio_audits 遗留的 UNIQUE(output_id, revision_id, baseline_hash) 约束。"""
        with self.workspace.connection(write=False) as db:
            row = db.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='studio_audits'"
            ).fetchone()
            if row is None or "unique" not in (row[0] or "").lower():
                return
            # 必须在无活跃事务时关闭外键检查，否则被 studio_releases 引用时无法 DROP 旧表
            db.execute("PRAGMA foreign_keys=OFF")
            try:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    """CREATE TABLE studio_audits_new (
                        id TEXT PRIMARY KEY, output_id TEXT NOT NULL REFERENCES outputs(id),
                        revision_id TEXT NOT NULL REFERENCES output_revisions(revision_id),
                        baseline_hash TEXT NOT NULL, object_hash TEXT NOT NULL)"""
                )
                db.execute(
                    "INSERT INTO studio_audits_new(id, output_id, revision_id, baseline_hash, object_hash) "
                    "SELECT id, output_id, revision_id, baseline_hash, object_hash FROM studio_audits"
                )
                db.execute("DROP TABLE studio_audits")
                db.execute("ALTER TABLE studio_audits_new RENAME TO studio_audits")
                db.execute(
                    "CREATE INDEX IF NOT EXISTS idx_studio_audits_lookup "
                    "ON studio_audits(output_id, revision_id, baseline_hash)"
                )
                db.commit()
            except BaseException:
                db.rollback()
                raise
            finally:
                db.execute("PRAGMA foreign_keys=ON")
            fk_issues = db.execute("PRAGMA foreign_key_check(studio_releases)").fetchall()
            if fk_issues:
                raise WorkspaceError("迁移 studio_audits 后检测到外键完整性异常", 500)
            runlog.log("STUDIO", "MIGRATE", "drop_audit_unique_ok")

    def _snapshot(
        self, db: Any, output_id: str, revision_id: str | None = None
    ) -> dict[str, Any]:
        current = self.workspace._output(db, output_id)
        revision = (
            current
            if revision_id is None
            else db.execute(
                "SELECT * FROM output_revisions WHERE output_id=? AND revision_id=?",
                (output_id, revision_id),
            ).fetchone()
        )
        if revision is None:
            raise WorkspaceError("工作产物修订不存在", 404)
        source = None
        live = None
        if revision["source_revision_id"]:
            row = db.execute(
                "SELECT * FROM item_revisions WHERE revision_id=?",
                (revision["source_revision_id"],),
            ).fetchone()
            if row:
                source = dict(row)
                live_row = self.workspace._item(db, row["item_id"])
                live = dict(live_row)
        return dict(
            revision=dict(revision),
            source=source,
            live=live,
            current_revision_id=current["revision_id"],
        )

    @staticmethod
    def _baseline(snapshot: dict[str, Any]) -> str:
        return hashlib.sha256(
            _json({key: snapshot[key] for key in ("revision", "source", "live")}).encode()
        ).hexdigest()

    def _studio_policy(self, domain: str = "") -> tuple[dict[str, str], dict[str, Any]]:
        if self.settings is not None:
            try:
                val = policy_for(self.settings.get_domain_prompts(), domain)
                prompts = val.get("prompts") if isinstance(val.get("prompts"), dict) else DEFAULT_DOMAIN_PROMPTS["prompts"]
                policy = val.get("policy") if isinstance(val.get("policy"), dict) else DEFAULT_DOMAIN_POLICY
                return prompts, policy
            except Exception:
                pass
        return DEFAULT_DOMAIN_PROMPTS["prompts"], DEFAULT_DOMAIN_POLICY

    def get_brief(self, output_id: str) -> dict[str, Any]:
        with self.workspace.connection() as db:
            row = db.execute("SELECT * FROM outputs WHERE id=?", (output_id,)).fetchone()
            if row is None:
                raise WorkspaceError("工作区文稿不存在", 404)
            metadata = json.loads(self.workspace._output(db, output_id)["metadata"])
            domain = self.workspace.output_policy_domain(db, metadata)
            _, policy = self._studio_policy(domain)
            doc_types = policy.get("doc_types") or DEFAULT_DOMAIN_POLICY["doc_types"]
            valid_ids = {item["id"] for item in doc_types}
            raw = row["brief_json"] if "brief_json" in row.keys() else "{}"
            try:
                parsed = json.loads(raw or "{}")
            except ValueError:
                parsed = {}
            doc_type = str(parsed.get("doc_type") or "tech_doc")
            if doc_type not in valid_ids and "tech_doc" in valid_ids:
                doc_type = "tech_doc"
            return {
                "output_id": output_id,
                "doc_type": doc_type,
                "doc_types": doc_types,
                "question": str(parsed.get("question") or ""),
                "audience": str(parsed.get("audience") or ""),
                "falsifier_and_gaps": str(parsed.get("falsifier_and_gaps") or ""),
                "instructions": str(parsed.get("instructions") or ""),
                "model_uid": str(parsed.get("model_uid") or ""),
                "skill_name": str(parsed.get("skill_name") or ""),
                "use_primary_as_draft": bool(parsed.get("use_primary_as_draft", False)),
                "primary_ref_id": str(parsed.get("primary_ref_id") or ""),
                "target_length": str(parsed.get("target_length") or ""),
                "evidence_brief": json.loads(row["evidence_brief_json"]) if ("evidence_brief_json" in row.keys() and row["evidence_brief_json"]) else None,
                "wechat_draft": parsed.get("wechat_draft") if isinstance(parsed.get("wechat_draft"), dict) else None,
                "external_drafts": parsed.get("external_drafts") if isinstance(parsed.get("external_drafts"), dict) else None,
                "updated_at": str(parsed.get("updated_at") or row["updated_at"]),
            }

    def _mutate_brief_json(
        self, db: Connection, output_id: str, mutator: Callable[[dict[str, Any]], None]
    ) -> dict[str, Any]:
        # 单事务内读改写，防止并发更新覆盖 wechat_draft / external_drafts 回执。
        row = db.execute("SELECT brief_json FROM outputs WHERE id=?", (output_id,)).fetchone()
        if row is None:
            raise WorkspaceError("工作区文稿不存在", 404)
        try:
            existing = json.loads((row["brief_json"] if "brief_json" in row.keys() else "{}") or "{}")
        except ValueError:
            existing = {}
        if not isinstance(existing, dict):
            existing = {}
        mutator(existing)
        if _json(existing) == row["brief_json"]:
            return existing
        existing["updated_at"] = _now()
        db.execute("UPDATE outputs SET brief_json=? WHERE id=?", (_json(existing), output_id))
        return existing

    def update_brief(self, output_id: str, body: dict[str, Any]) -> dict[str, Any]:
        def _apply(existing: dict[str, Any]) -> None:
            doc_type = str(body.get("doc_type") or existing.get("doc_type") or "tech_doc").strip()
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", doc_type):
                raise WorkspaceError("文档类型无效", 422)
            skill_name = str(body.get("skill_name") if "skill_name" in body else existing.get("skill_name", "")).strip()
            if skill_name:
                validate_skill_name(skill_name)
            payload = {
                "doc_type": doc_type,
                "question": str(body.get("question") if "question" in body else existing.get("question", "")).strip()[:500],
                "audience": str(body.get("audience") if "audience" in body else existing.get("audience", "")).strip()[:300],
                "falsifier_and_gaps": str(body.get("falsifier_and_gaps") if "falsifier_and_gaps" in body else existing.get("falsifier_and_gaps", "")).strip()[:800],
                "instructions": str(body.get("instructions") if "instructions" in body else existing.get("instructions", "")).strip()[:2000],
                "model_uid": str(body.get("model_uid") if "model_uid" in body else existing.get("model_uid", "")).strip()[:120],
                "skill_name": skill_name,
                "use_primary_as_draft": bool(body["use_primary_as_draft"]) if "use_primary_as_draft" in body else bool(existing.get("use_primary_as_draft", False)),
                "primary_ref_id": str(body.get("primary_ref_id") if "primary_ref_id" in body else existing.get("primary_ref_id", "")).strip()[:120],
                "target_length": str(body.get("target_length") if "target_length" in body else existing.get("target_length", "")).strip()[:16],
                "wechat_draft": existing.get("wechat_draft") if isinstance(existing.get("wechat_draft"), dict) else None,
                "external_drafts": existing.get("external_drafts") if isinstance(existing.get("external_drafts"), dict) else None,
            }
            existing.clear()
            existing.update(payload)

        with self.workspace.connection(write=True) as db:
            payload = self._mutate_brief_json(db, output_id, _apply)
        return {"output_id": output_id, **payload}

    def record_external_drafts(self, output_id: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        ts = _now()

        def _apply(existing: dict[str, Any]) -> None:
            drafts = dict(existing["external_drafts"]) if isinstance(existing.get("external_drafts"), dict) else {}
            for item in items:
                drafts[item["platform"]] = {
                    "display_name": item["display_name"],
                    "draft_url": item["draft_url"],
                    "synced_at": ts,
                    "revision_id": item["revision_id"],
                }
            existing["external_drafts"] = drafts

        with self.workspace.connection(write=True) as db:
            payload = self._mutate_brief_json(db, output_id, _apply)
        return payload["external_drafts"]

    @staticmethod
    def _unconfirmed_wechat_push(attempt_id: str) -> WorkspaceError:
        return WorkspaceError(
            "上次微信推送结果待核对。请先到公众号草稿箱确认该稿是否已存在。",
            409, code="wechat_draft_unconfirmed", details={"retry_token": attempt_id},
        )

    @contextmanager
    def _wechat_lock(self, output_id: str, busy_msg: str):
        lock = self.workspace.root / ".wechat-locks" / f"{output_id}.lock"
        try:
            with file_lock(lock, blocking=False):
                yield
        except BlockingIOError as exc:
            raise WorkspaceError(busy_msg, 409) from exc

    def send_wechat_draft(
        self, output_id: str, variant_id: str, app_id: str, fingerprint: str, retry_token: str,
        send: Callable[[Callable[[], None]], dict[str, Any]],
        *, validate_submission: Callable[[Connection, str], None] | None = None,
    ) -> dict[str, Any]:
        with self._wechat_lock(output_id, "此文稿正在推送微信草稿箱，请稍后查询结果。"):
            with self.workspace.connection() as db:
                check_pending_push(db, output_id, automatic=validate_submission is not None)
                row = db.execute(
                    "SELECT attempt_id, receipt_json FROM studio_wechat_pushes WHERE fingerprint=?", (fingerprint,)
                ).fetchone()
            if row and row["receipt_json"] is not None:
                draft = json.loads(row["receipt_json"])
                if draft.get("confirmed_by_user_at"):
                    raise WorkspaceError("此稿已人工确认送达，未重复提交", 409)
                with self.workspace.connection(write=True) as db:
                    if validate_submission:
                        validate_submission(db, row["attempt_id"])
                    self._record_wechat_push(db, output_id, variant_id, app_id, draft, reused=True)
                return {**draft, "reused": True}
            if row and retry_token != row["attempt_id"]:
                raise self._unconfirmed_wechat_push(row["attempt_id"])
            if not row and retry_token:
                raise WorkspaceError("文稿或公众号配置已变更，请重新确认推送。", 409)
            attempt_id = _id()
            submitted = False

            def reserve() -> None:
                nonlocal submitted
                with self.workspace.connection(write=True) as db:
                    if validate_submission:
                        validate_submission(db, attempt_id)
                    db.execute(
                        "INSERT OR REPLACE INTO studio_wechat_pushes VALUES (?,?,?,NULL)",
                        (fingerprint, output_id, attempt_id),
                    )
                submitted = True

            try:
                draft = send(reserve)
            except WeChatRequestRejected:
                if submitted:
                    with self.workspace.connection(write=True) as db:
                        db.execute("DELETE FROM studio_wechat_pushes WHERE fingerprint=?", (fingerprint,))
                raise
            except WorkspaceError as exc:
                if submitted:
                    raise self._unconfirmed_wechat_push(attempt_id) from exc
                raise
            with self.workspace.connection(write=True) as db:
                self._record_wechat_push(db, output_id, variant_id, app_id, draft)
                db.execute(
                    "UPDATE studio_wechat_pushes SET receipt_json=? WHERE fingerprint=?", (_json(draft), fingerprint)
                )
            return draft

    def delete_wechat_draft(
        self, output_id: str, delete_remote: Callable[[dict[str, Any]], dict[str, Any]]
    ) -> dict[str, Any]:
        with self._wechat_lock(output_id, "此文稿正在操作微信草稿箱，请稍后重试。"):
            draft = self.get_brief(output_id).get("wechat_draft")
            media_id = str(draft.get("media_id") or "").strip() if isinstance(draft, dict) else ""
            if not media_id:
                raise WorkspaceError("当前文稿没有可删除的微信公众号草稿记录", 404)
            res = delete_remote(draft)
            with self.workspace.connection(write=True) as db:
                self._mutate_brief_json(db, output_id, lambda existing: existing.__setitem__("wechat_draft", None))
                # 同步清理对应指纹缓存，避免删稿后再推同文时误复用已删除的 media_id。
                db.execute(
                    "DELETE FROM studio_wechat_pushes WHERE output_id=? AND json_extract(receipt_json, '$.media_id')=?",
                    (output_id, media_id),
                )
            return {**res, "wechat_draft": None}

    def _record_wechat_push(
        self, db: Connection, output_id: str, variant_id: str, app_id: str, draft: dict[str, Any], *, reused: bool = False
    ) -> None:
        if variant_id:
            row = db.execute("SELECT status, approval_json FROM channel_variants WHERE id=?", (variant_id,)).fetchone()
            if row is None:
                raise WorkspaceError("渠道派生稿不存在", 404)
            approval = json.loads(row["approval_json"])
            if approval.get("wechat_app_id") != app_id or (reused and row["status"] != "approved"):
                return
            approval.update(wechat_draft_media_id=draft["media_id"], wechat_draft_app_id=app_id, pushed_at=draft["pushed_at"])
            status = row["status"] if row["status"] == "published_manually" else "pushed_to_draft"
            db.execute(
                "UPDATE channel_variants SET status=?, approval_json=?, updated_at=? WHERE id=?",
                (status, _json(approval), _now(), variant_id),
            )
        else:
            def _apply(existing: dict[str, Any]) -> None:
                existing["wechat_draft"] = {
                    "media_id": draft["media_id"], "pushed_at": draft["pushed_at"], "title": draft["title"], "app_id": app_id,
                }

            self._mutate_brief_json(db, output_id, _apply)

    def check_illustration(self, output_id: str, revision_id: str) -> None:
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            snapshot = self._snapshot(db, output_id, revision_id)
        if snapshot["current_revision_id"] != revision_id:
            raise WorkspaceError("稿件版本已变化，请刷新后恢复", 409)
        _, findings, _ = self._inspect(snapshot, output_id=output_id, preparing_images=True)
        for finding in findings:
            if finding["severity"] == "block":
                raise WorkspaceError(finding["message"], 409)

    def _inspect(
        self, snapshot: dict[str, Any], *, output_id: str = "", preparing_images: bool = False
    ) -> tuple[str, list[dict[str, str]], dict[str, Any] | None]:
        findings: list[dict[str, str]] = []

        def block(message: str) -> None:
            findings.append(dict(message=message, severity="block"))

        row = snapshot["revision"]
        body = self.workspace.read_object(row["body_hash"]).decode("utf-8")
        if not body.strip():
            block("正文为空")
        if re.search(
            r"待补充|待补证|请回到原文核对摘录|\[配图占位\]|\bTODO\b|\bunknown\b",
            re.sub(r"(?m)^[ \t]*\[配图占位\]", "", body) if preparing_images else body, re.IGNORECASE
        ):
            block("正文存在明确的待补充、配图占位或未知标记，请完成后重新审计")
        if output_id:
            for ref_output, group, fig_name in self.workspace.figure_references(body):
                try:
                    if group:
                        self.workspace.get_shared_figure_path(group, fig_name)
                    elif ref_output == output_id:
                        self.workspace.get_figure_path(output_id, fig_name)
                except WorkspaceError:
                    block(f"正文引用的本地插图缺失：{fig_name}")

        source = snapshot["source"]
        evidence = None
        if source is None:
            findings.append(
                dict(
                    message="未绑定单一精确摘录（已按多文档/独立研发文档模式检查结构、图件与隐私边界）",
                    severity="warning",
                )
            )
        else:
            item = json.loads(source["metadata"])
            live = json.loads(snapshot["live"]["metadata"])
            for state in (item, live):
                if (
                    state.get("status") in ("revoked", "withdrawn", "invalid", "deleted")
                    or state.get("revoked")
                    or state.get("withdrawn")
                ):
                    block("绑定资料已撤回、撤权或失效")
            self.workspace.read_object(item["source_sha256"])
            text = self.workspace.read_object(source["text_hash"]).decode("utf-8")
            excerpt = item.get("excerpt")
            start = text.find(excerpt) if isinstance(excerpt, str) and excerpt else -1
            if item.get("status") != "excerpt_reviewed" or start < 0:
                findings.append(
                    dict(
                        message="绑定资料尚未完成精确摘录核对，建议补充引文锚点后再正式定稿",
                        severity="warning",
                    )
                )
            else:
                first = text.count("\n", 0, start) + 1
                last = text.count("\n", 0, start + len(excerpt) - 1) + 1
                if item.get("start_line") != first or item.get("end_line") != last:
                    block("绑定摘录行号与原文不匹配")
                if excerpt not in body:
                    findings.append(
                        dict(
                            message="正文已做深度改写，未原样保留全部绑定摘录原文；请确保关键数据可追溯",
                            severity="warning",
                        )
                    )
                evidence = dict(
                    item_id=item["id"],
                    revision_id=item["revision_id"],
                    title=item["title"],
                    domain=item.get("domain", ""),
                    visibility=item.get("visibility", "local_only"),
                    origin=item.get("origin", "user_provided"),
                    origin_url=item.get("origin_url"),
                    source_sha256=item["source_sha256"],
                    text_sha256=source["text_hash"],
                    start_line=first,
                    end_line=last,
                    excerpt=excerpt,
                )
            if live["revision_id"] != item["revision_id"]:
                findings.append(
                    dict(
                        message="资料已有新修订；本产物仍绑定原修订，请人工复核变化",
                        severity="warning",
                    )
                )
        return body, findings, evidence

    def current_audit_row(self, db: Connection, output_id: str, expected: str = ""):
        snap = self._snapshot(db, output_id)
        baseline = self._baseline(snap)
        # 补证必须核对该版最后一次审计，防止材料恢复后旧研判重新生效。
        rows = db.execute(
            """SELECT a.id,a.revision_id,a.object_hash,a.baseline_hash,s.audit_id AS release_audit
               FROM studio_audits a LEFT JOIN studio_releases s
                 ON s.output_id=a.output_id AND s.revision_id=a.revision_id AND s.audit_id=a.id
               WHERE a.output_id=? AND a.revision_id=? AND (? OR a.baseline_hash=?) ORDER BY a.rowid DESC""",
            (output_id, snap["current_revision_id"], bool(expected), baseline),
        )
        # 免审定稿凭据只用于追溯 release，不能遮住同版的真实审计。
        row = next((r for r in rows if not r["release_audit"] or
                    json.loads(self.workspace.read_object(r["object_hash"])).get("mode") != "manual_skip"), None)
        if expected and (not row or row["id"] != expected or row["baseline_hash"] != baseline):
            raise WorkspaceError("文稿、材料或审计已变化，请刷新后重新补证", 409)
        return row

    def get_audit(self, output_id: str, expected: str = "") -> dict[str, Any] | None:
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            row = self.current_audit_row(db, output_id, expected)
            if not row:
                return None
            review = studio_evidence.read_evidence(db, row["revision_id"], "review")
        audit = json.loads(self.workspace.read_object(row["object_hash"]))
        if review and review["audit_id"] == audit["id"]:
            audit["review"] = review
        return audit

    def hunt_focus(self, output_id: str, audit_id: str, index: int | None) -> dict[str, Any]:
        audit = self.get_audit(output_id, audit_id)
        if not audit:
            raise WorkspaceError("当前版本尚未审计，请先审计", 409)
        gaps = audit["missing_evidence"]
        if index is not None:
            if type(index) is not int or not 0 <= index < len(gaps):
                raise WorkspaceError("待补证项不存在", 422)
            gaps = [gaps[index]]
        queries = [g["suggested_query"] for g in gaps if g["suggested_query"]]
        if not queries:
            raise WorkspaceError("缺少可公开检索词，请先重新审计", 422)
        return dict(audit_queries=queries, audit_revision=audit["revision_id"])

    def get_audit_by_id(self, audit_id: str) -> dict[str, Any] | None:
        with self.workspace.connection() as db:
            row = db.execute(
                "SELECT object_hash FROM studio_audits WHERE id=?",
                (audit_id,),
            ).fetchone()
        return json.loads(self.workspace.read_object(row[0])) if row else None

    @object_writer
    def _store_audit(self, output_id: str, revision_id: str, baseline: str, audit: dict[str, Any]) -> None:
        digest = self.workspace.write_object(_json(audit).encode())
        with self.workspace.connection(write=True) as db:
            latest = self._snapshot(db, output_id)
            if latest["current_revision_id"] != revision_id or self._baseline(latest) != baseline:
                raise WorkspaceError("稿件或证据版本已变更，请重新审计", 409)
            db.execute(
                "INSERT INTO studio_audits VALUES (?,?,?,?,?)",
                (audit["id"], output_id, revision_id, baseline, digest),
            )

    def audit(
        self,
        output_id: str,
        *,
        revision_id: str,
        outlet: str = "internal",
        mode: str = "ai",
        pinned_context: str = "",
        pinned_local: bool = False,
        model_uid: str = "",
        verdict: str = "",
        note: str = "",
        allow_local: bool = False,
    ) -> dict[str, Any]:
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            snapshot = self._snapshot(db, output_id, revision_id)
            applied = studio_evidence.read_evidence(db, revision_id, "applied")
            refs = self.workspace._resolve_bound_references(db, json.loads(snapshot["revision"]["metadata"]))
            domain = single_policy_domain(ref.get("domain") for ref in refs)
        if snapshot["current_revision_id"] != revision_id:
            raise WorkspaceError("修订已更新，请对当前修订执行审计", 409)
        baseline = self._baseline(snapshot)
        body, findings, evidence = self._inspect(snapshot, output_id=output_id)
        if mode == "human":
            # 人工审计：只记录人的结论与备注；本地查出的客观阻断项（占位符、缺图、资料撤回）原样挂出提示
            if verdict not in ("pass", "revise"):
                raise WorkspaceError("人工审计结论只能为 pass 或 revise", 422)
            human = dict(
                id=_id(),
                revision_id=revision_id,
                revision_sha256=hashlib.sha256(_json(snapshot["revision"]).encode()).hexdigest(),
                body_sha256=snapshot["revision"]["body_hash"],
                baseline_sha256=baseline,
                status=verdict,
                overall_score=None,
                four_dim_scores=None,
                audit_weights=None,
                pass_score=None,
                summary=note.strip()[:500],
                issues=[],
                missing_evidence=[],
                findings=[f for f in findings if f["severity"] == "block"],
                evidence_baseline=evidence,
                verification_id="",
                verification_checks=[],
                outlet=outlet,
                mode="human",
                ai_error="",
                rule_version=RULE_VERSION,
                created_at=_now(),
                scope="human_review",
                model_uid="",
            )
            self._store_audit(output_id, revision_id, baseline, human)
            return human
        has_blocks = any(f["severity"] == "block" for f in findings)
        gate_policy = "studio_publication" if outlet == "external" else "work_output"
        gate_result = self.gate.evaluate(
            policy=gate_policy,
            target_type="output_revision",
            target_id=output_id,
            revision_id=revision_id,
            context={
                "source_sha256": evidence["source_sha256"] if evidence else None,
                "body_sha256": snapshot["revision"]["body_hash"],
                "excerpt_reviewed": evidence is not None,
                "start_line": evidence["start_line"] if evidence else None,
                "end_line": evidence["end_line"] if evidence else None,
                "excerpt_in_body": not has_blocks if evidence else False,
                "origin": evidence.get("origin", "user_provided") if evidence else "user_provided",
                "conditions": "内部工作产物约束条件" if evidence else "",
                "withdrawn": False,
                "has_unresolved_unknown": bool(
                    re.search(r"\bunknown\b|待补充|待补证|\[配图占位\]", body, re.IGNORECASE)
                ),
                "visibility": evidence.get("visibility", "local_only") if evidence else "local_only",
                "has_local_only": (evidence is not None and evidence.get("visibility") == "local_only"),
            },
        )
        brief = self.get_brief(output_id)
        prompts_cfg, policy_cfg = self._studio_policy(domain)
        raw_weights = policy_cfg.get("audit_weights") or DEFAULT_DOMAIN_POLICY["audit_weights"]
        weights = {k: max(0, int(raw_weights.get(k, 25))) for k in ("accuracy", "rigor", "depth", "clarity")}
        w_sum = sum(weights.values()) or 100
        pass_score = float(policy_cfg.get("audit_pass_score", 8.0))
        revise_floor = max(4.0, round(pass_score - 2.0, 1))
        doc_specs = {d["id"]: d for d in (policy_cfg.get("doc_types") or DEFAULT_DOMAIN_POLICY["doc_types"])}
        doc_spec = doc_specs.get(brief["doc_type"]) or next(iter(doc_specs.values()), {"label": brief["doc_type"], "rubric": ""})
        audit_rubric_custom = str(prompts_cfg.get("audit_rubric") or "").strip()

        ai_result: dict[str, Any] | None = None
        audit_scope = "local_structural"
        used_model = ""
        ai_error = ""
        if mode == "ai" and self.settings is not None:
            enabled = studio_evidence.available_models(self.settings)
            if enabled:
                pct = {k: round(100 * weights[k] / w_sum) for k in ("accuracy", "rigor", "depth", "clarity")}
                has_local = pinned_local or any(r["visibility"] == "local_only" for r in refs)
                has_local |= bool(evidence and evidence.get("visibility") == "local_only")
                aligned_evidence = pinned_context
                ledger = brief.get("evidence_brief") if refs else None
                if refs:
                    from mica.knowledge.releases import KnowledgeStore
                    from mica.knowledge.retrieval_evidence import assemble_references
                    assembled = assemble_references(
                        self.workspace, KnowledgeStore(self.workspace, self.gate), refs,
                        query=f"{brief['question']} {body[:1200]}".strip(), budget=20000, strict=False,
                        primary_ref_id=brief["primary_ref_id"], use_primary_as_draft=brief["use_primary_as_draft"],
                    )
                    if ledger and ledger.get("reference_signature") != studio_evidence.reference_signature(assembled["items"]):
                        ledger = None
                    has_local |= assembled["has_local_only"]
                    if assembled["corpus_text"]:
                        aligned_evidence = "\n\n".join(filter(None, (assembled["corpus_text"], pinned_context)))
                try:
                    reply = self.settings.invoke_pool_model(
                        app="writing",
                        usage_app="audit",
                        model_uid=model_uid if model_uid in enabled else "",
                        strict_model=False,
                        validate_reply=lambda raw: parse_model_object(raw, four_dim_scores=dict),
                        has_local_only=has_local or "local_only" in body.lower(),
                        allow_local=allow_local,
                        system=(
                            "你是 Mica 创作台的独立隔离多维质量审计官（不参与前面任何写稿对话，完全客观独立审查，适用于医学/科研/工程/金融等各类专业文档）。\n"
                            f"当前文档用途类型：{doc_spec.get('label', brief['doc_type'])}（本类文体评审侧重点：{doc_spec.get('rubric', '')}）\n"
                            + (f"所属领域核查准则：{audit_rubric_custom}\n" if audit_rubric_custom else "")
                            + (studio_evidence.RECHECK if applied else "")
                            + "须核对正文 [R#] 数值与适用条件是否忠实原文、是否把 [仅检索摘录] 冒充一手实测、是否存在简单逐篇复述拼盘。\n"
                            + f"请对以下文稿做四维打分（0.0-10.0 分）并加权计算 overall_score："
                            f"accuracy(事实准确性与溯源 {pct['accuracy']}%)、rigor(因果逻辑与边界严谨性 {pct['rigor']}%)、"
                            f"depth(专业深度与认知含金量 {pct['depth']}%)、clarity(结构节奏与表达质感 {pct['clarity']}%)。\n"
                            f"严格判定 verdict：overall_score >= {pass_score} 且无致命事实/逻辑错误为 'pass'；{revise_floor} <= overall_score < {pass_score} 为 'revise'；< {revise_floor} 或存在致命问题为 'block'。\n"
                            "必须只输出严格 JSON 对象：\n"
                            "{\n"
                            '  "overall_score": 8.4,\n'
                            '  "verdict": "pass|revise|block",\n'
                            '  "four_dim_scores": {"accuracy": 8.5, "rigor": 8.2, "depth": 8.6, "clarity": 8.3},\n'
                            '  "summary": "2-3句客观总评",\n'
                            '  "issues": [{"severity": "block|revise", "section": "涉及章节", "quote": "原句摘录", "problem": "具体问题", "fix_action": "可执行修改建议"}],\n'
                            + ('  "gap_checks": [{"index": 0, "status": "resolved|partial|unresolved", '
                               '"quote": "新版原句", "reason": "复核依据与剩余缺口"}],\n' if applied else "")
                            + '  "missing_evidence": [{"gap": "待补证的具体事实细节或样本/实验数据", "suggested_query": "2-6个脱敏英文/中文公开检索词"}]\n'
                            "}"
                        ),
                        messages=[
                            {
                                "role": "user",
                                "content": _json(
                                    {
                                        "brief": {
                                            "doc_type": brief["doc_type"],
                                            "doc_type_label": doc_spec.get("label", brief["doc_type"]),
                                            "question": brief["question"],
                                            "audience": brief["audience"],
                                            "falsifier_and_gaps": brief["falsifier_and_gaps"],
                                        },
                                        "pinned_evidence": aligned_evidence[:20000] if aligned_evidence else "",
                                        **({"evidence_brief": ledger} if ledger else {}),
                                        "draft_body": body,
                                        **({"evidence_review": applied} if applied else {}),
                                    }
                                ),
                            }
                        ],
                    )
                    parsed = reply.get("validated") or parse_model_object(reply["reply"], four_dim_scores=dict)
                    if isinstance(parsed, dict) and isinstance(parsed.get("four_dim_scores"), dict):
                        dims_raw = parsed["four_dim_scores"]
                        dims = {
                            k: round(max(0.0, min(10.0, float(dims_raw.get(k, 7.0)))), 1)
                            for k in ("accuracy", "rigor", "depth", "clarity")
                        }
                        calc_overall = round(
                            sum(weights[k] * dims[k] for k in ("accuracy", "rigor", "depth", "clarity")) / w_sum,
                            1,
                        )
                        verdict = "pass" if calc_overall >= pass_score else ("revise" if calc_overall >= revise_floor else "block")
                        raw_verdict = str(parsed.get("verdict") or verdict).strip().lower()
                        if raw_verdict in ("pass", "revise", "block"):
                            # 保守收敛：不允许虚高放过未达配置及格线的稿件
                            verdict = "revise" if (raw_verdict == "pass" and calc_overall < pass_score) else raw_verdict
                        issues = [
                            {
                                "severity": "block" if str(it.get("severity")).lower() == "block" else "revise",
                                "section": str(it.get("section") or "正文")[:80],
                                "quote": str(it.get("quote") or "")[:180],
                                "problem": str(it.get("problem") or "")[:280],
                                "fix_action": str(it.get("fix_action") or "")[:280],
                            }
                            for it in (parsed.get("issues") or [])[:8]
                            if isinstance(it, dict) and it.get("problem")
                        ]
                        missing_ev = [
                            {
                                "gap": str(me.get("gap") or "")[:220],
                                "suggested_query": str(me.get("suggested_query") or "")[:120],
                            }
                            for me in (parsed.get("missing_evidence") or [])[:6]
                            if isinstance(me, dict) and me.get("gap")
                        ]
                        ai_result = {
                            "overall_score": calc_overall,
                            "verdict": verdict,
                            "four_dim_scores": dims,
                            "summary": str(parsed.get("summary") or "")[:500],
                            "issues": issues,
                            "missing_evidence": missing_ev,
                            "gap_checks": studio_evidence.recheck(parsed, applied, body, missing_ev) if applied else [],
                        }
                        audit_scope = "ai_isolated"
                        used_model = str(reply.get("model_uid") or "")
                except WorkspaceError as exc:
                    # P01 隐私拦截（403）必须透传给前端触发单次确认弹窗，绝不能降级落库
                    if exc.status == 403:
                        raise
                    ai_result = None
                    ai_error = f"{type(exc).__name__}: {exc}"[:300]
                except Exception as exc:
                    ai_result = None
                    ai_error = f"{type(exc).__name__}: {exc}"[:300]
        if mode == "ai" and ai_result is None and not ai_error:
            ai_error = "未配置可用的对话模型"

        if ai_result is None:
            # 请求了 AI 审计却没拿到结果时不能判通过，否则 AI 撰稿会绕过独立审计门禁
            incomplete = mode == "ai"
            findings.append(
                dict(
                    message=(
                        f"AI 审计未能完成，仅完成本地结构与隐私边界快检：{ai_error}"
                        if incomplete
                        else "未启用隔离 AI 复核，仅完成本地结构与隐私边界快检（请勿当作深度内容背书）"
                    ),
                    severity="warning" if incomplete else "info",
                )
            )
            final_status = "block" if has_blocks else ("revise" if incomplete else "pass")
            overall_score = None
            four_dim = None
            ai_summary = ""
            issues = []
            missing_ev = []
        else:
            final_status = "block" if has_blocks else ai_result["verdict"]
            overall_score = ai_result["overall_score"]
            four_dim = ai_result["four_dim_scores"]
            ai_summary = ai_result["summary"]
            issues = ai_result["issues"]
            missing_ev = ai_result["missing_evidence"]
            findings.append(
                dict(
                    message=f"独立隔离 AI 审计完成（综合 {overall_score}/10 · 结论 {final_status}）：{ai_summary[:180]}",
                    severity="info" if final_status == "pass" else "warning",
                )
            )

        audit = dict(
            id=_id(),
            revision_id=revision_id,
            revision_sha256=hashlib.sha256(_json(snapshot["revision"]).encode()).hexdigest(),
            body_sha256=snapshot["revision"]["body_hash"],
            baseline_sha256=baseline,
            status=final_status,
            overall_score=overall_score,
            four_dim_scores=four_dim,
            audit_weights=weights,
            pass_score=pass_score,
            summary=ai_summary,
            issues=issues,
            missing_evidence=missing_ev,
            gap_checks=ai_result["gap_checks"] if ai_result else [],
            findings=findings,
            evidence_baseline=evidence,
            verification_id=gate_result["id"],
            verification_checks=gate_result["checks"],
            outlet=outlet,
            mode=mode,
            ai_error=ai_error,
            rule_version=RULE_VERSION,
            created_at=_now(),
            scope=audit_scope,
            model_uid=used_model,
        )
        self._store_audit(output_id, revision_id, baseline, audit)
        return audit

    @guard_figures
    @object_writer
    def finalize(
        self,
        output_id: str,
        *,
        revision_id: str,
        audit_id: str,
        confirm: bool,
        outlet: str = "internal",
        saved_time_band: str = "",
        key_claims: list[dict[str, Any]] | None = None,
        skip_audit: bool = False,
        before_release: Callable[[Connection], None] | None = None,
    ) -> dict[str, Any]:
        if confirm is not True:
            raise WorkspaceError("内部定稿需要明确确认", 422)
        if outlet not in ("internal", "external"):
            raise WorkspaceError("定稿出口只能为 internal 或 external", 422)
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            snapshot = self._snapshot(db, output_id, revision_id)
            metadata = json.loads(snapshot["revision"]["metadata"])
            requires_review = metadata.get("author_mode") == "ai" and not db.execute(
                "SELECT 1 FROM studio_releases WHERE output_id=? LIMIT 1", (output_id,)
            ).fetchone()
            if not skip_audit:
                record = db.execute(
                    "SELECT * FROM studio_audits WHERE id=? AND output_id=? AND revision_id=?",
                    (audit_id, output_id, revision_id),
                ).fetchone()
        if snapshot["current_revision_id"] != revision_id:
            raise WorkspaceError("稿件版本已变更，请刷新后重试", 409)
        if requires_review and skip_audit:
            raise WorkspaceError("AI 撰稿必须先经过独立审计通过后才可定稿", 422)
        baseline = self._baseline(snapshot)
        _, findings, evidence = self._inspect(snapshot, output_id=output_id)
        if any(f["severity"] == "block" for f in findings):
            raise WorkspaceError("证据或本地配图检查阻断定稿", 409)
        if skip_audit:
            audit_id = _id()
            audit = {
                "id": audit_id,
                "status": "pass",
                "mode": "manual_skip",
                "note": "人工撰稿/定稿流程直接定稿（无需强制 AI 审计）",
                "revision_sha256": hashlib.sha256(_json(snapshot["revision"]).encode()).hexdigest(),
                "evidence_baseline": evidence,
                "created_at": _now(),
            }
            audit_hash = self.workspace.write_object(_json(audit).encode())
        else:
            if record is None:
                raise WorkspaceError("审计与所选修订不匹配", 409)
            audit = json.loads(self.workspace.read_object(record["object_hash"]))
            if audit.get("mode") == "manual_skip" or audit["status"] != "pass" or baseline != record["baseline_hash"]:
                raise WorkspaceError("审计未通过或已失效，请重新审计当前修订", 409)
            if requires_review and audit.get("scope") not in ("ai_isolated", "human_review"):
                raise WorkspaceError("AI 撰稿须经 AI 审计或人工审计通过后才可定稿", 409)
        release = dict(
            id=_id(),
            output_id=output_id,
            revision_id=revision_id,
            audit_id=audit_id,
            created_at=_now(),
            scope=outlet,
            outlet=outlet,
            saved_time_band=saved_time_band.strip()[:64],
            title=metadata["title"],
            kind=metadata.get("kind", "research_memo"),
            body_sha256=snapshot["revision"]["body_hash"],
            revision_sha256=audit["revision_sha256"],
            evidence_baseline=audit["evidence_baseline"],
            baseline_sha256=baseline,
            derived_from="manual_skip_audit" if skip_audit else "studio_master_release",
        )
        if skip_audit:
            release["audit_skipped"] = True
        digest = self.workspace.write_object(_json(release).encode())

        # 查找关联正式知识页与 claim（用于双锚点反向索引）
        linked_refs: list[dict[str, Any]] = []
        if evidence:
            with self.workspace.connection() as db:
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_claims'"
                ).fetchone():
                    rows = db.execute(
                        """SELECT kc.* FROM knowledge_claims kc
                           JOIN knowledge_pages kp ON kp.id=kc.page_id AND kp.revision_id=kc.revision_id
                           JOIN knowledge_revisions kr ON kr.revision_id=kp.revision_id
                           WHERE json_extract(kr.metadata,'$.source_item_id')=?""",
                        (evidence["item_id"],),
                    ).fetchall()
                    for r in rows:
                        linked_refs.append(dict(r))
            if not linked_refs:
                linked_refs.append(
                    {
                        "page_id": "",
                        "page_section_ref": f"item:{evidence['item_id']}",
                        "claim_id": f"evidence:{evidence['item_id']}",
                        "source_family_id": evidence.get("origin_url")
                        or f"local:{evidence['source_sha256'][:16]}",
                        "is_key": 1,
                    }
                )
        if key_claims:
            for kc in key_claims:
                linked_refs.append(
                    {
                        "page_id": str(kc.get("page_id") or ""),
                        "page_section_ref": str(kc.get("page_section_ref") or ""),
                        "claim_id": str(kc.get("claim_id") or _id()),
                        "source_family_id": str(kc.get("source_family_id") or ""),
                        "is_key": 1 if kc.get("is_key", True) else 0,
                    }
                )

        with self.workspace.connection(write=True) as db:
            if before_release:
                before_release(db)
            latest = self._snapshot(db, output_id)
            if latest["current_revision_id"] != revision_id or self._baseline(latest) != baseline:
                raise WorkspaceError("稿件或证据版本已变更，请重新审计", 409)
            existing = db.execute(
                "SELECT object_hash FROM studio_releases WHERE output_id=? AND revision_id=?",
                (output_id, revision_id),
            ).fetchone()
            if not existing:
                if skip_audit:
                    db.execute(
                        "INSERT INTO studio_audits VALUES (?,?,?,?,?)",
                        (audit_id, output_id, revision_id, baseline, audit_hash),
                    )
                db.execute(
                    "INSERT INTO studio_releases VALUES (?,?,?,?,?)",
                    (release["id"], output_id, revision_id, audit_id, digest),
                )
                for ref in linked_refs:
                    db.execute(
                        "INSERT INTO output_claim_refs VALUES (?,?,?,?,?,?,?,?,?)",
                        (
                            _id(),
                            output_id,
                            release["id"],
                            ref.get("page_id", ""),
                            ref.get("page_section_ref", ""),
                            ref.get("claim_id", ""),
                            ref.get("source_family_id", ""),
                            evidence["item_id"] if evidence else "",
                            int(bool(ref.get("is_key", True))),
                        ),
                    )
                    if self.usage is not None and evidence and ref.get("page_id"):
                        self.usage.record_event(
                            target_type="knowledge_page",
                            target_id=ref["page_id"],
                            release_id=release["id"],
                            action="cited_in_output",
                            actor="studio",
                            context_ref=output_id,
                            visibility=evidence.get("visibility", "local_only"),
                            on_learning_event=self._on_usage_event,
                            connection=db,
                        )
        if skip_audit:
            runlog.log("STUDIO", "FINALIZE", "skip-audit", title=(metadata.get("title") or "")[:40])
        return json.loads(self.workspace.read_object(existing[0])) if existing else release

    def list_releases(self, output_id: str) -> list[dict[str, Any]]:
        with self.workspace.connection() as db:
            self.workspace._output(db, output_id)
            rows = db.execute(
                "SELECT object_hash FROM studio_releases WHERE output_id=? ORDER BY rowid DESC",
                (output_id,),
            ).fetchall()
        return [json.loads(self.workspace.read_object(row[0])) for row in rows]

    def finalized_content(self, output_id: str, doc: dict[str, Any]) -> str:
        """AI 撰稿强制核验最新修订已完成「审计 → 定稿」并读取定稿快照；人工撰稿读取已保存正文。"""
        out = doc["output"]
        if (out.get("author_mode") or "manual") != "ai":
            return doc.get("body") or ""
        rels = self.list_releases(output_id)
        if not rels:
            raise WorkspaceError("AI 撰稿必须先完成「撰稿 → 审计 → 定稿」后才可外发", 409)
        rel = rels[0]
        if out.get("revision_id") != rel.get("revision_id"):
            raise WorkspaceError("当前草稿自上次定稿后已有修改，请先完成「审计 → 定稿」后再外发", 409)
        return self.workspace.read_object(rel["body_sha256"]).decode("utf-8")

    def get_variant(self, variant_id: str) -> dict[str, Any]:
        with self.workspace.connection() as db:
            row = db.execute("SELECT * FROM channel_variants WHERE id=?", (variant_id,)).fetchone()
            if row is None:
                raise WorkspaceError("渠道派生稿不存在", 404)
        return self._variant_view(row)

    def require_variant_wechat_ready(self, variant_id: str, app_id: str) -> dict[str, Any]:
        v = self.get_variant(variant_id)
        if v["channel"] != "wechat_official_account":
            raise WorkspaceError("仅支持将微信公众号派生稿推送到公众号草稿箱", 422)
        if v["status"] not in ("approved", "pushed_to_draft") or not v["preflight"].get("passed"):
            raise WorkspaceError("请先对派生稿执行「发布预检 → 人工授权」，再推送到公众号草稿箱", 409)
        body_hash = hashlib.sha256(v["body"].encode("utf-8")).hexdigest()
        approval = v.get("approval") or {}
        if not str(approval.get("account_label") or "").strip() or approval.get("content_hash") != body_hash or v["preflight"].get("content_hash") != body_hash:
            raise WorkspaceError("派生稿正文与预检/授权快照不一致，请重新预检并授权", 409)
        if not app_id or approval.get("wechat_app_id") != app_id:
            raise WorkspaceError("派生稿未授权当前配置的公众号，请重新执行人工授权。", 409)
        return v

    def list_all_releases(self) -> list[dict[str, Any]]:
        with self.workspace.connection() as db:
            rows = db.execute(
                "SELECT object_hash FROM studio_releases ORDER BY rowid DESC"
            ).fetchall()
        return [json.loads(self.workspace.read_object(row[0])) for row in rows]

    def list_revisions(self, output_id: str) -> list[dict[str, Any]]:
        with self.workspace.connection() as db:
            self.workspace._output(db, output_id)
            rows = db.execute(
                "SELECT metadata,body_hash FROM output_revisions WHERE output_id=? ORDER BY rowid DESC",
                (output_id,),
            ).fetchall()
        return [
            dict(meta, created_at=meta["updated_at"], body_sha256=row["body_hash"])
            for row in rows
            for meta in [json.loads(row["metadata"])]
        ]

    def get_revision(self, output_id: str, revision_id: str) -> dict[str, Any]:
        with self.workspace.connection() as db:
            snapshot = self._snapshot(db, output_id, revision_id)
        return {
            "output": json.loads(snapshot["revision"]["metadata"]),
            "body": self.workspace.read_object(snapshot["revision"]["body_hash"]).decode("utf-8"),
            "body_sha256": snapshot["revision"]["body_hash"],
        }

    def export(
        self, output_id: str, release_id: str, *, format: str
    ) -> tuple[bytes, str, str]:
        if format not in ("markdown", "html"):
            raise WorkspaceError("导出格式仅支持 markdown 或 html", 422)
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT * FROM studio_releases WHERE output_id=? AND id=?",
                (output_id, release_id),
            ).fetchone()
            if row is None:
                raise WorkspaceError("内部定稿不存在", 404)
            snapshot = self._snapshot(db, output_id, row["revision_id"])
        release = json.loads(self.workspace.read_object(row["object_hash"]))
        body, findings, evidence = self._inspect(snapshot, output_id=output_id)
        block_msgs = [f["message"] for f in findings if f["severity"] == "block"]
        if block_msgs:
            raise WorkspaceError(f"绑定证据或本地配图不可核验，禁止导出（{'；'.join(block_msgs)}）", 409)
        appendix = (
            "\n\n---\n\n## 内部证据附录\n\n仅供内部使用；未执行事实语义或公开范围审查。\n\n"
            + "\n".join(
                f"{label}: {value}"
                for label, value in (
                    ("定稿", release_id),
                    ("修订", release["revision_id"]),
                    ("完整修订 SHA-256", release["revision_sha256"]),
                    ("正文 SHA-256", release["body_sha256"]),
                )
            )
        )
        if evidence:
            appendix += (
                "\n\n"
                + "\n".join(
                    f"{label}: {evidence[key]}"
                    for label, key in (
                        ("资料", "title"),
                        ("资料 ID", "item_id"),
                        ("资料修订", "revision_id"),
                        ("原文件 SHA-256", "source_sha256"),
                        ("抽取文本 SHA-256", "text_sha256"),
                        ("起始行", "start_line"),
                        ("结束行", "end_line"),
                    )
                )
                + "\n\n精确摘录：\n\n"
                + evidence["excerpt"]
            )
        content = body + appendix + "\n"
        if format == "html":
            content = (
                '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width,initial-scale=1">'
                '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">'
                "<title>"
                + html.escape(release["title"])
                + "</title><style>body{max-width:76ch;margin:40px auto;padding:0 20px;font:16px/1.8 system-ui;background:#faf9f6;color:#252525}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit}</style></head><body><pre>"
                + html.escape(content)
                + "</pre></body></html>"
            )
        return (
            content.encode("utf-8"),
            "text/html" if format == "html" else "text/markdown",
            f"mica-{release_id}.{'html' if format == 'html' else 'md'}",
        )

    # ---- 创作画像与灵感系统 ----

    def get_creator_profile(self) -> dict[str, Any]:
        with self.workspace.connection() as db:
            row = db.execute("SELECT * FROM creator_profile WHERE id=1").fetchone()
        return {
            "profile": json.loads(row["payload"]),
            "revision_id": row["revision_id"],
            "updated_at": row["updated_at"],
        }

    def update_creator_profile(self, body: dict[str, Any]) -> dict[str, Any]:
        current = self.get_creator_profile()["profile"]
        daily = body.get("daily_ideas") if isinstance(body.get("daily_ideas"), dict) else {}
        max_items = daily.get("max_items", current["daily_ideas"]["max_items"])
        if type(max_items) is not int or not 0 <= max_items <= 10:
            raise WorkspaceError("每日灵感上限须在 0–10 之间", 422)
        updated = {
            "enabled": bool(body.get("enabled", current["enabled"])),
            "identity": str(body.get("identity", current["identity"])).strip()[:200],
            "channels": [
                c
                for c in body.get("channels", current["channels"])
                if c in ("wechat_official_account", "markdown_blog", "weibo")
            ]
            or ["markdown_blog"],
            "audiences": [
                str(a).strip()[:100]
                for a in body.get("audiences", current["audiences"])
                if str(a).strip()
            ][:10],
            "voice": str(body.get("voice", current["voice"])).strip()[:500],
            "language": str(body.get("language", current["language"])).strip()[:20],
            "daily_ideas": {
                "enabled": bool(daily.get("enabled", current["daily_ideas"]["enabled"])),
                "display_window": str(
                    daily.get("display_window", current["daily_ideas"]["display_window"])
                )[:5],
                "max_items": max_items,
                "allow_history_synthesis": bool(
                    daily.get(
                        "allow_history_synthesis",
                        current["daily_ideas"]["allow_history_synthesis"],
                    )
                ),
                "excluded_topics": [
                    str(t).strip()[:100]
                    for t in daily.get("excluded_topics", current["daily_ideas"]["excluded_topics"])
                    if str(t).strip()
                ][:30],
            },
        }
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO creator_profile VALUES (1,?,?,?)",
                (_json(updated), _id(), _now()),
            )
        return self.get_creator_profile()

    @staticmethod
    def _temp_expiry() -> str:
        days = int(runtime_config.get("studio", "temp_idea_retention_days"))
        return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="microseconds")

    def get_today_ideas(self, local_date: str | None = None) -> dict[str, Any]:
        """纯只读，绝不触发生成；与 Today 首页共享同一数据源。"""
        day = local_date or datetime.now().strftime("%Y-%m-%d")
        creator = self.get_creator_profile()["profile"]
        with self.workspace.connection() as db:
            batch = db.execute(
                "SELECT * FROM studio_idea_batches WHERE local_date=? AND trigger!='pipeline' ORDER BY created_at DESC LIMIT 1",
                (day,),
            ).fetchone()
            items: list[dict[str, Any]] = []
            if batch:
                rows = db.execute(
                    """SELECT si.*, sia.rank FROM studio_idea_appearances sia
                       JOIN studio_ideas si ON si.id=sia.idea_id
                       WHERE sia.batch_id=? AND si.dismissed=0
                       ORDER BY sia.rank ASC""",
                    (batch["id"],),
                ).fetchall()
                items = [self._idea_view(r) for r in rows]
            active_projects = db.execute("SELECT COUNT(*) FROM outputs").fetchone()[0]
            unpublished = db.execute(
                "SELECT COUNT(*) FROM studio_releases sr WHERE NOT EXISTS (SELECT 1 FROM channel_variants cv WHERE cv.release_id=sr.id AND cv.status IN ('published_manually','published_confirmed'))"
            ).fetchone()[0]
        return {
            "local_date": day,
            "creator_enabled": creator["enabled"],
            "batch": dict(batch) if batch else None,
            "counts": {
                "ideas": len(items),
                "active_projects": active_projects,
                "unpublished_masters": unpublished,
            },
            "items": items,
        }

    @staticmethod
    def _idea_view(row: Any) -> dict[str, Any]:
        return {
            "id": row["id"],
            "topic_key": row["topic_key"],
            "title": row["title"],
            "angle": row["angle"],
            "domain": row["domain"],
            "origin": row["origin"],
            "reason": row["reason"],
            "score": row["score"],
            "score_breakdown": json.loads(row["score_breakdown"]),
            "readiness": json.loads(row["readiness_json"]),
            "knowledge_refs": json.loads(row["knowledge_refs"]),
            "gaps": json.loads(row["gaps_json"]),
            "saved": bool(row["saved"]),
            "dismissed": bool(row["dismissed"]),
            "research_state": row["research_state"],
            "question_id": row["question_id"],
            "project_ref": row["project_ref"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "pool": row["pool"],
            "expires_at": row["expires_at"],
        }

    def generate_idea_batch(
        self,
        *,
        trigger: str = "manual",
        request_id: str = "",
        local_date: str | None = None,
    ) -> dict[str, Any]:
        day = local_date or datetime.now().strftime("%Y-%m-%d")
        if trigger == "pipeline":
            raise WorkspaceError("请使用流水线入口", 422)
        creator = self.get_creator_profile()["profile"]
        max_items = int(creator["daily_ideas"]["max_items"])
        idem = (
            f"scheduled:{day}"
            if trigger == "scheduled"
            else f"manual:{day}:{request_id or _id()}"
        )
        with self.workspace.connection() as db:
            existing_batch = db.execute(
                "SELECT * FROM studio_idea_batches WHERE idempotency_key=?", (idem,)
            ).fetchone()
            if existing_batch:
                return self.get_today_ideas(day)
            language = read_output_language(db)["language"]
            idea_words = IDEA.get(language, IDEA["zh-CN"])
            pages = db.execute(
                "SELECT kr.* FROM knowledge_pages kp JOIN knowledge_revisions kr ON kr.revision_id=kp.revision_id WHERE kp.status IN ('active','disputed') ORDER BY kr.seq DESC LIMIT 20"
            ).fetchall()
            tables = {
                r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            high_signals = (
                db.execute(
                    "SELECT * FROM signal_clusters WHERE tier IN ('T0','T1') ORDER BY day DESC, score DESC LIMIT 10"
                ).fetchall()
                if "signal_clusters" in tables
                else []
            )

        batch_id = _id()
        if max_items == 0:
            with self.workspace.connection(write=True) as db:
                db.execute(
                    "INSERT INTO studio_idea_batches VALUES (?,?,?,?,?,?,NULL,?) ON CONFLICT(idempotency_key) DO NOTHING",
                    (batch_id, day, trigger, idem, "skipped", "每日推荐上限已设为 0", _now()),
                )
            return self.get_today_ideas(day)
        if not pages and not high_signals:
            with self.workspace.connection(write=True) as db:
                db.execute(
                    "INSERT INTO studio_idea_batches VALUES (?,?,?,?,?,?,NULL,?) ON CONFLICT(idempotency_key) DO NOTHING",
                    (batch_id, day, trigger, idem, "succeeded", "当前暂无已发布知识或高价值信号作为选题依据（不凑数）", _now()),
                )
            return self.get_today_ideas(day)
        ts = _now()
        baseline_release = json.loads(pages[0]["metadata"])["revision_id"] if pages else None
        excluded = {t.lower() for t in creator["daily_ideas"]["excluded_topics"]}

        with self.workspace.connection(write=True) as db:
            inserted = db.execute(
                "INSERT INTO studio_idea_batches VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(idempotency_key) DO NOTHING",
                (batch_id, day, trigger, idem, "succeeded", "基于高价值信号与已发布知识生成", baseline_release, ts),
            ).rowcount
            if not inserted:
                return self.get_today_ideas(day)
            rank = 0
            # V5：优先基于真实高分信号簇生成选题（不再纯靠硬编码假分数）
            for sig in high_signals:
                if rank >= max_items:
                    break
                if any(ex in sig["title"].lower() for ex in excluded):
                    continue
                topic_key = hashlib.sha256(f"sig|{sig['cluster_key']}".encode()).hexdigest()[:20]
                if _idea_tombstoned(db, topic_key):
                    continue
                existing_idea = db.execute(
                    "SELECT * FROM studio_ideas WHERE topic_key=? LIMIT 1", (topic_key,)
                ).fetchone()
                if existing_idea and (existing_idea["dismissed"] or existing_idea["project_ref"]):
                    continue
                score = round(min(99.0, float(sig["score"]) * 10.0), 1)
                readiness = {
                    "status": "ready" if sig["kept_item_id"] else "partial",
                    "covered": 1 if sig["kept_item_id"] else 0,
                    "required": 1,
                }
                breakdown = {
                    "relevance": round(float(sig["relevance"]) / 10.0, 2),
                    "novelty": round(float(sig["novelty"]) / 10.0, 2),
                    "depth": round(float(sig["depth"]) / 10.0, 2),
                }
                idea_id = existing_idea["id"] if existing_idea else _id()
                if existing_idea:
                    db.execute(
                        "UPDATE studio_ideas SET updated_at=?, readiness_json=?, score=? WHERE id=?",
                        (ts, _json(readiness), score, idea_id),
                    )
                else:
                    db.execute(
                        _IDEA_INSERT,
                        (
                            idea_id,
                            topic_key,
                            f"深度拆解：{sig['title'][:120]}",
                            sig["summary"][:280],
                            sig["domain"],
                            "high_signal",
                            sig["why_you"],
                            score,
                            _json(breakdown),
                            _json(readiness),
                            _json([]),
                            _json(["未收入智库 L2，开写时将自动锚定证据"] if not sig["kept_item_id"] else []),
                            ts,
                            ts,
                            "temp",
                            self._temp_expiry(), 0,
                        ),
                    )
                rank = _appear(db, batch_id, idea_id, day, rank)

            self._add_page_ideas(db, batch_id, day, ts, (json.loads(p["metadata"]) for p in pages),
                                 max_items, excluded, idea_words, rank)
        return self.get_today_ideas(day)

    def _add_page_ideas(self, db, batch_id, day, ts, pages, max_items, excluded, idea_words,
                        rank=0, *, pipeline=False, plans=None):
        groups = plans if plans is not None else (([page], None) for page in pages)
        for group, plan in groups:
            meta = group[0]
            if rank >= max_items:
                break
            if any(ex in meta["title"].lower() for ex in excluded):
                continue
            topic_key = page_topic_key(meta)
            if plan:
                topic_key = hashlib.sha256(("plan|" + "|".join(sorted(p["id"] for p in group))).encode()).hexdigest()[:20]
            if _idea_tombstoned(db, topic_key):
                continue
            existing_idea = db.execute(
                "SELECT * FROM studio_ideas WHERE topic_key=? LIMIT 1", (topic_key,)
            ).fetchone()
            if existing_idea and (
                existing_idea["dismissed"] or existing_idea["project_ref"]
            ):
                continue
            refs = [dict(page_id=p["id"], revision_id=p["revision_id"], title=p["title"]) for p in group]
            if pipeline and existing_idea and json.loads(existing_idea["knowledge_refs"]) != refs:
                continue
            is_today = meta.get("updated_at", "")[:10] == day
            origin = "delta" if is_today else "history_synthesis"
            idea_title = idea_words[0 if is_today else 1].format(title=meta['title'])
            # S02d：不虚构百分比，无完整论点列表时 readiness 标 unknown 或按实有证据计数
            claims = [claim for p in group for claim in p.get("claims") or []]
            readiness = (
                {
                    "status": "ready" if meta["status"] == "active" else "partial",
                    "covered": len(claims),
                    "required": len(claims),
                }
                if claims
                else {"status": "unknown", "covered": None, "required": None}
            )
            breakdown = {
                "relevance": 0.25,
                "novelty": 0.22 if is_today else 0.16,
                "readiness": 0.18 if meta["status"] == "active" else 0.1,
                "audience_value": 0.13,
                "feasibility": 0.09,
                "timeliness": 0.05 if is_today else 0.02,
            }
            score = round(sum(breakdown.values()) * 100, 1)
            if existing_idea:
                idea_id = existing_idea["id"]
                db.execute(
                    "UPDATE studio_ideas SET updated_at=?, readiness_json=?, score=? WHERE id=?",
                    (ts, _json(readiness), score, idea_id),
                )
            else:
                idea_id = _id()
                db.execute(
                    _IDEA_INSERT,
                    (
                        idea_id,
                        topic_key,
                        plan["title"] if plan else idea_title,
                        plan["angle"] if plan else ("" if pipeline else meta.get("conditions", "")),
                        meta["primary_topic"],
                        "pipeline_ai" if plan else origin,
                        plan["reason"] if plan else idea_words[2 if is_today else 3],
                        score,
                        _json(breakdown),
                        _json(readiness),
                        _json(refs),
                        _json([idea_words[4]] if meta["status"] != "active" else []),
                        ts,
                        ts,
                        "temp",
                        self._temp_expiry(), 0,
                    ),
                )
            rank = _appear(db, batch_id, idea_id, day, rank)
        return rank

    def generate_column_ideas(
        self,
        *,
        domain: str,
        count: int = 3,
    ) -> dict[str, Any]:
        domain = domain.strip()
        if not domain:
            raise WorkspaceError("请指定需要提炼选题的专栏名称", 422)
        target_count = max(1, min(5, int(count or 3)))

        from mica.knowledge.relations import (
            build_column_subtopics as _build_column_subtopics,
            is_near_dup_title as _is_near_dup_title,
            load_active_pages as _load_active_pages,
        )

        with self.workspace.connection() as db:
            rows = db.execute(
                f"""SELECT ir.metadata FROM items i
                   JOIN item_revisions ir ON ir.revision_id=i.revision_id
                   {catalog.JOIN}
                   WHERE {catalog.SCOPES['active']} AND {catalog.DOMAIN}
                   ORDER BY i.updated_at DESC""",
                catalog.domain_args(domain),
            ).fetchall()
            tables = {
                r[0]
                for r in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            pages_by_id = (
                _load_active_pages(db)
                if {"knowledge_pages", "knowledge_revisions"} <= tables
                else {}
            )

        from .relations import index_pages_by_source

        page_by_source = index_pages_by_source(pages_by_id)

        tier_rank = {"human_verified": 3, "ai_anchored": 2, "archived_vault": 1}
        raw_entries: list[tuple[dict[str, Any], dict[str, Any] | None, str, bool]] = []
        for r in rows:
            m = json.loads(r["metadata"])
            if m.get("status") in ("withdrawn", "revoked", "deleted"):
                continue
            page = page_by_source.get(m["id"])
            trust_tier = (
                page.get("trust_tier") or "ai_anchored" if page else "archived_vault"
            )
            raw_entries.append((m, page, trust_tier, True))

        ranked = sorted(
            raw_entries,
            key=lambda item: (
                tier_rank.get(item[2], 1),
                1 if item[0].get("summary") else 0,
                item[0].get("updated_at") or "",
            ),
            reverse=True,
        )

        col_docs: list[dict[str, Any]] = []
        seen_keys: list[str] = []
        seen_tokens: list[set[str]] = []
        for m, page, trust_tier, _ in ranked:
            title = m.get("title") or ""
            if _is_near_dup_title(title, seen_keys, seen_tokens):
                continue
            col_docs.append(
                {
                    "id": m["id"],
                    "page_id": page["id"] if page else None,
                    "title": title,
                    "summary": (m.get("summary") or m.get("excerpt") or "")[:200],
                    "trust_tier": trust_tier,
                    "visibility": m.get("visibility") or "local_only",
                }
            )
            if len(col_docs) >= 18:
                break

        if not col_docs:
            raise WorkspaceError(f"专栏「{domain}」暂无资料可用于提炼选题", 422)

        parsed_ideas: list[dict[str, Any]] = []
        mode = "cluster_fallback"
        if self.settings is not None:
            if studio_evidence.available_models(self.settings):
                doc_lines = "\n".join(
                    f"[{idx + 1}] [{d['trust_tier']}] {d['title']} | 摘要：{d['summary'] or '无'}"
                    for idx, d in enumerate(col_docs)
                )
                has_local = any(d["visibility"] == "local_only" for d in col_docs)
                try:
                    res = self.settings.invoke_pool_model(
                        app="writing",
                        has_local_only=has_local,
                        validate_reply=lambda raw: parse_model_object(raw, ideas=list),
                        system=(
                            f"你是专业技术智库主编。请基于「{domain}」专栏下真实入库资料，提炼 {target_count} 个互不重叠、具备清晰技术判断与写作张力的高价值融合创作选题。\n"
                            "严格只输出一个 JSON 对象，格式如下：\n"
                            "{\n"
                            '  "ideas": [\n'
                            "    {\n"
                            '      "title": "明确有观点的技术选题标题",\n'
                            '      "angle": "切入视角、核心矛盾与关键论证脉络（40-90字）",\n'
                            '      "doc_type": "tech_doc | wechat_article | comparison",\n'
                            '      "reason": "推荐理由（如存在工程权衡/演进拐点）",\n'
                            '      "doc_indices": [1, 3, 5]\n'
                            "    }\n"
                            "  ]\n"
                            "}"
                        ),
                        messages=[
                            {
                                "role": "user",
                                "content": f"专栏：{domain}\n可用资料清单：\n{doc_lines}",
                            }
                        ],
                    )
                    reply = res.get("reply") if isinstance(res, dict) else str(res)
                    obj = res.get("validated") or parse_model_object(reply, ideas=list)
                    raw_list = obj.get("ideas") if isinstance(obj, dict) else None
                    if isinstance(raw_list, list) and raw_list:
                        mode = "llm"
                        for row in raw_list[:target_count]:
                            if not isinstance(row, dict):
                                continue
                            t = str(row.get("title") or "").strip()[:140]
                            if not t:
                                continue
                            dt = str(row.get("doc_type") or "tech_doc").strip()
                            if dt not in ("tech_doc", "wechat_article", "comparison"):
                                dt = "tech_doc"
                            idxs = [
                                int(i) - 1
                                for i in (row.get("doc_indices") or [])
                                if isinstance(i, (int, float)) or (isinstance(i, str) and i.isdigit())
                            ]
                            chosen_docs = [
                                col_docs[i] for i in idxs if 0 <= i < len(col_docs)
                            ] or col_docs[:4]
                            parsed_ideas.append(
                                {
                                    "title": t,
                                    "angle": str(row.get("angle") or "")[:280],
                                    "reason": str(row.get("reason") or f"围绕专栏「{domain}」AI 提炼")[:200],
                                    "doc_type": dt,
                                    "docs": chosen_docs[:6],
                                }
                            )
                except Exception:
                    parsed_ideas = []

        if not parsed_ideas:
            subtopics = _build_column_subtopics(domain, ranked, max_topics=target_count)
            for sub in subtopics[:target_count]:
                parsed_ideas.append(
                    {
                        "title": sub["title"],
                        "angle": sub["angle"],
                        "reason": f"{sub.get('angle_type', '深度聚合')} · {sub.get('readiness_label', '高价值聚合')}",
                        "doc_type": sub.get("doc_type", "tech_doc"),
                        "docs": sub.get("docs") or [],
                    }
                )

        ts = _now()
        saved_views: list[dict[str, Any]] = []
        with self.workspace.connection(write=True) as db:
            for idx, item in enumerate(parsed_ideas):
                docs = item["docs"]
                refs = [
                    {
                        "type": "knowledge_page" if d.get("page_id") else "item",
                        "id": d.get("page_id") or d["id"],
                        "page_id": d.get("page_id"),
                        "item_id": d["id"],
                        "title": d["title"],
                        "trust_tier": d.get("trust_tier") or "archived_vault",
                    }
                    for d in docs
                ]
                topic_key = hashlib.sha256(
                    f"colai|{domain}|{item['title']}".encode()
                ).hexdigest()[:20]
                if _idea_tombstoned(db, topic_key):
                    continue
                existing = db.execute(
                    "SELECT * FROM studio_ideas WHERE topic_key=? LIMIT 1",
                    (topic_key,),
                ).fetchone()
                score = round(89.0 - idx * 2.0, 1)
                readiness = {
                    "status": "ready" if refs else "needs_research",
                    "covered": len(refs),
                    "required": max(1, len(refs)),
                    "doc_type": item["doc_type"],
                }
                breakdown = {
                    "relevance": 0.45,
                    "novelty": 0.25,
                    "depth": 0.30,
                }
                if existing:
                    idea_id = existing["id"]
                    db.execute(
                        "UPDATE studio_ideas SET angle=?, reason=?, score=?, readiness_json=?, knowledge_refs=?, dismissed=0, updated_at=? WHERE id=?",
                        (
                            item["angle"] or existing["angle"],
                            item["reason"],
                            score,
                            _json(readiness),
                            _json(refs),
                            ts,
                            idea_id,
                        ),
                    )
                else:
                    idea_id = _id()
                    db.execute(
                        _IDEA_INSERT,
                        (
                            idea_id,
                            topic_key,
                            item["title"],
                            item["angle"] or f"围绕专栏「{domain}」展开系统化论证",
                            domain,
                            "column_ai",
                            item["reason"],
                            score,
                            _json(breakdown),
                            _json(readiness),
                            _json(refs),
                            _json([]),
                            ts,
                            ts,
                            "temp",
                            self._temp_expiry(), 0,
                        ),
                    )
                row = db.execute(
                    "SELECT * FROM studio_ideas WHERE id=?", (idea_id,)
                ).fetchone()
                if row is not None:
                    saved_views.append(self._idea_view(row))

        return {"domain": domain, "mode": mode, "ideas": saved_views}

    def list_ideas(
        self,
        *,
        domain: str = "",
        saved_only: bool = False,
        include_dismissed: bool = False,
        offset: int = 0,
        pool: str = "",
    ) -> dict[str, Any]:
        clauses, args = [], []
        if pool in ("temp", "backup"):
            clauses.append("pool=?")
            args.append(pool)
        if domain:
            clauses.append("domain=?")
            args.append(domain)
        if saved_only:
            clauses.append("saved=1")
        if not include_dismissed:
            clauses.append("dismissed=0")
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.workspace.connection() as db:
            total = db.execute("SELECT COUNT(*) FROM studio_ideas" + where, args).fetchone()[0]
            rows = db.execute(
                "SELECT * FROM studio_ideas" + where + " ORDER BY updated_at DESC LIMIT 50 OFFSET ?",
                [*args, offset],
            ).fetchall()
        return {"ideas": [self._idea_view(r) for r in rows], "total": total}

    def create_idea(
        self, *, title: str, angle: str, domain: str, refs: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        title, angle, domain = title.strip(), angle.strip(), domain.strip()
        if not title or not domain:
            raise WorkspaceError("选题标题与领域不能为空", 422)
        with self.workspace.connection(write=True) as db:
            return self._insert_manual(db, title, angle, domain, refs)

    def _insert_manual(self, db, title, angle, domain, refs):
        idea_id, ts = _id(), _now()
        topic_key = hashlib.sha256(f"user|{domain}|{title}".encode()).hexdigest()[:20]
        db.execute(_IDEA_INSERT, (
            idea_id, topic_key, title, angle or "用户自建创作角度", domain, "user_manual", "用户手动提出选题",
            80.0, _json({"relevance": 0.25, "audience_value": 0.15}),
            _json({"status": "unknown", "covered": None, "required": None}),
            _json(refs or []), _json([] if refs else ["待关联已核验知识页与原文摘录"]), ts, ts, "backup", None, 1,
        ))
        row = db.execute("SELECT * FROM studio_ideas WHERE id=?", (idea_id,)).fetchone()
        return self._idea_view(row)

    def update_idea(
        self,
        idea_id: str,
        *,
        saved: bool | None = None,
        dismissed: bool | None = None,
        angle: str | None = None,
        pool: str | None = None,
    ) -> dict[str, Any]:
        if pool is not None and pool not in ("temp", "backup"):
            raise WorkspaceError("pool 只能是 temp 或 backup", 422)
        with self.workspace.connection(write=True) as db:
            row = db.execute("SELECT * FROM studio_ideas WHERE id=?", (idea_id,)).fetchone()
            if row is None:
                raise WorkspaceError("选题不存在", 404)
            new_saved = int(bool(saved)) if saved is not None else row["saved"]
            new_dismissed = int(bool(dismissed)) if dismissed is not None else row["dismissed"]
            new_angle = angle.strip()[:1000] if angle is not None else row["angle"]
            new_pool = pool if pool is not None else row["pool"]
            # 只有切到临时区才重置保留期；精选/删除/改角度不动过期时间
            new_expires = self._temp_expiry() if pool == "temp" else None if pool == "backup" else row["expires_at"]
            db.execute(
                "UPDATE studio_ideas SET saved=?, dismissed=?, angle=?, pool=?, expires_at=?, updated_at=? WHERE id=?",
                (new_saved, new_dismissed, new_angle, new_pool, new_expires, _now(), idea_id),
            )
            row = db.execute("SELECT * FROM studio_ideas WHERE id=?", (idea_id,)).fetchone()
        return self._idea_view(row)

    def delete_idea(self, idea_id: str) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            row = db.execute("SELECT * FROM studio_ideas WHERE id=?", (idea_id,)).fetchone()
            if row is None:
                raise WorkspaceError("选题不存在", 404)
            if row["topic_key"]:
                db.execute(
                    "INSERT OR IGNORE INTO studio_idea_tombstones(topic_key, deleted_at) VALUES(?,?)",
                    (row["topic_key"], _now()),
                )
            db.execute("DELETE FROM studio_idea_appearances WHERE idea_id=?", (idea_id,))
            db.execute("DELETE FROM studio_ideas WHERE id=?", (idea_id,))
            return self._idea_view(row)

    def dismiss_subtopic(self, domain: str, title: str) -> dict[str, Any]:
        domain, title = domain.strip(), title.strip()
        if not domain or not title:
            raise WorkspaceError("领域与子选题标题不能为空", 422)
        key = f"subtopic|{domain}|{title}"
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT OR IGNORE INTO studio_idea_tombstones(topic_key, deleted_at) VALUES(?,?)",
                (key, _now()),
            )
        return {"dismissed": True, "topic_key": key}

    def promote_idea(
        self,
        idea_id: str,
        *,
        request_id: str,
        kind: str = "research_memo",
        task_profile: dict[str, Any],
        validate: Callable[[Connection, dict], None] | None = None,
    ) -> dict[str, Any]:
        with self.workspace.connection() as db:
            row = db.execute("SELECT * FROM studio_ideas WHERE id=?", (idea_id,)).fetchone()
            if row is None:
                raise WorkspaceError("选题不存在", 404)
            if row["project_ref"]:
                return self.workspace.get_output(row["project_ref"])
            refs = json.loads(row["knowledge_refs"])
            source_id = None
            if refs:
                kr = db.execute(
                    "SELECT metadata FROM knowledge_revisions WHERE revision_id=?",
                    (refs[0].get("revision_id"),),
                ).fetchone()
                if kr:
                    source_id = json.loads(kr["metadata"]).get("source_item_id")

        def bind(db, output):
            if validate:
                validate(db, output)
            self.bind_idea(db, idea_id, row, output)

        return self.workspace.create_output(
            kind=kind,
            title=row["title"],
            source_id=source_id,
            request_id=request_id or f"promote:{idea_id}",
            task_profile=task_profile,
            references=[{"type": "knowledge_page", "id": r["page_id"]} for r in refs if r.get("page_id")] if validate else None,
            on_created=bind,
        )

    @staticmethod
    def bind_idea(db, idea_id, row, output):
        if not db.execute(
            """UPDATE studio_ideas SET project_ref=?, updated_at=? WHERE id=? AND project_ref IS NULL
               AND knowledge_refs=? AND title=?""",
            (output["id"], _now(), idea_id, row["knowledge_refs"], row["title"]),
        ).rowcount:
            raise WorkspaceError("选题已变化，请刷新", 409)

    # ---- P04 双锚点活文档 + 无 Delta 证据撤回反查 ----

    def _emit_impact(
        self,
        *,
        output_id: str,
        release_id: str,
        delta_id: str,
        page_id: str,
        affected: list[dict[str, Any]],
        severity: str,
    ) -> None:
        with self.workspace.connection(write=True) as db:
            exists = db.execute(
                "SELECT 1 FROM impact_notices WHERE output_id=? AND release_id=? AND delta_id=?",
                (output_id, release_id, delta_id),
            ).fetchone()
            if exists:
                return
            notice_id = _id()
            ts = _now()
            db.execute(
                "INSERT INTO impact_notices VALUES (?,?,?,?,?,?,?,'open','',?,?)",
                (
                    notice_id,
                    output_id,
                    release_id,
                    delta_id,
                    page_id,
                    _json(affected),
                    severity,
                    ts,
                    ts,
                ),
            )
            out_row = db.execute(
                "SELECT json_extract(metadata,'$.title') AS title FROM output_revisions WHERE output_id=? ORDER BY rowid DESC LIMIT 1",
                (output_id,),
            ).fetchone()
        words = workspace_words(self.workspace)
        notice = {
            "id": notice_id,
            "output_id": output_id,
            "output_title": out_row["title"] if out_row else output_id,
            "release_id": release_id,
            "delta_id": delta_id,
            "page_id": page_id,
            "affected": affected,
            "severity": severity,
            "status": "open",
            "summary": f"{words['impact']}: {len(affected)} {words['evidence']}",
        }
        for hook in self._impact_hooks:
            hook(notice)

    @staticmethod
    def _releases_using_item(db: Connection, item_id: str) -> list:
        # 多材料引用保存在定稿对应的修订上，不依赖当前草稿或知识页的最新绑定。
        return db.execute(
            """SELECT s.output_id, s.id AS release_id,
                      json_extract(r.metadata, '$.source_id') IS :item AS is_key
               FROM studio_releases s JOIN output_revisions r ON r.revision_id=s.revision_id
               WHERE json_extract(r.metadata, '$.source_id')=:item OR EXISTS (
                   SELECT 1 FROM json_each(r.metadata, '$.references') ref
                   WHERE json_extract(ref.value, '$.source_item_id')=:item
                      OR (json_extract(ref.value, '$.type')='item' AND json_extract(ref.value, '$.id')=:item)
               )""",
            {"item": item_id},
        ).fetchall()

    def detect_impact_from_delta(self, entry: dict[str, Any]) -> None:
        kind = entry.get("change_kind", "")
        if kind not in ("UPDATE", "SUPERSEDE", "CONTRADICT", "RETRACT"):
            return
        claim_ids = {c["claim_id"] for c in entry.get("claims", []) if c.get("claim_id")}
        claim_ids.update(
            c["target_claim_id"]
            for c in entry.get("claims", [])
            if c.get("target_claim_id")
        )
        if entry.get("target_claim_id"):
            claim_ids.add(entry["target_claim_id"])
        sec_ref = entry.get("target_page_section_id", "")
        family = entry.get("source_family_id", "")
        source_item_id = entry.get("source_item_id", "")

        with self.workspace.connection() as db:
            refs = db.execute("SELECT * FROM output_claim_refs").fetchall()
            bound = self._releases_using_item(db, source_item_id) if source_item_id else []
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for r in refs:
            hit_claim = bool(claim_ids and r["claim_id"] in claim_ids)
            hit_anchor = bool(
                r["is_key"]
                and sec_ref
                and family
                and r["page_section_ref"] == sec_ref
                and r["source_family_id"] == family
            )
            hit_evidence = bool(source_item_id and r["evidence_item_id"] == source_item_id)
            if hit_claim or hit_anchor or hit_evidence:
                grouped.setdefault((r["output_id"], r["release_id"]), []).append(dict(r))
        for rel in bound:
            grouped.setdefault((rel["output_id"], rel["release_id"]), [
                {"evidence_item_id": source_item_id, "is_key": rel["is_key"]}
            ])

        for (output_id, release_id), matched in grouped.items():
            has_key = any(bool(m["is_key"]) for m in matched)
            if has_key and kind in ("SUPERSEDE", "CONTRADICT", "RETRACT"):
                severity = "high"
            elif has_key and kind == "UPDATE":
                severity = "medium"
            else:
                severity = "low"
            self._emit_impact(
                output_id=output_id,
                release_id=release_id,
                delta_id=entry["revision_id"],
                page_id=entry["id"],
                affected=matched,
                severity=severity,
            )

    def detect_impact_from_withdrawal(self, item: dict[str, Any]) -> None:
        """P04: 无常规 Delta 时，资料撤权直接沿 evidence_item_id 反查全部定稿生成高危提醒。"""
        item_id = item["id"]
        with self.workspace.connection() as db:
            refs = db.execute(
                "SELECT * FROM output_claim_refs WHERE evidence_item_id=?", (item_id,)
            ).fetchall()
            releases = self._releases_using_item(db, item_id)

        grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for r in refs:
            grouped.setdefault((r["output_id"], r["release_id"]), []).append(dict(r))
        for rel in releases:
            grouped.setdefault((rel["output_id"], rel["release_id"]), []).append(
                {"evidence_item_id": item_id, "reason": item.get("withdrawn_reason", "资料已撤回授权")}
            )
        for (output_id, release_id), matched in grouped.items():
            self._emit_impact(
                output_id=output_id,
                release_id=release_id,
                delta_id=f"withdraw:{item['revision_id']}",
                page_id="",
                affected=matched,
                severity="high",
            )

    def list_impact_notices(self, status: str = "") -> list[dict[str, Any]]:
        with self.workspace.connection() as db:
            rows = (
                db.execute(
                    "SELECT * FROM impact_notices WHERE status=? ORDER BY created_at DESC",
                    (status,),
                ).fetchall()
                if status
                else db.execute(
                    "SELECT * FROM impact_notices ORDER BY created_at DESC"
                ).fetchall()
            )
            out = []
            for r in rows:
                out_row = db.execute(
                    "SELECT json_extract(metadata,'$.title') AS title FROM output_revisions WHERE output_id=? ORDER BY rowid DESC LIMIT 1",
                    (r["output_id"],),
                ).fetchone()
                out.append(
                    {
                        "id": r["id"],
                        "output_id": r["output_id"],
                        "output_title": out_row["title"] if out_row else r["output_id"],
                        "release_id": r["release_id"],
                        "delta_id": r["delta_id"],
                        "page_id": r["page_id"],
                        "affected": json.loads(r["affected_json"]),
                        "severity": r["severity"],
                        "status": r["status"],
                        "valid_reason": r["valid_reason"],
                        "created_at": r["created_at"],
                        "updated_at": r["updated_at"],
                    }
                )
        return out

    def mark_impact_valid(self, notice_id: str, *, reason: str) -> dict[str, Any]:
        reason = reason.strip()
        if not reason or len(reason) > 2000:
            raise WorkspaceError("标记「仍然有效」必须填写理由", 422)
        with self.workspace.connection(write=True) as db:
            cur = db.execute(
                "UPDATE impact_notices SET status='marked_valid', valid_reason=?, updated_at=? WHERE id=?",
                (reason, _now(), notice_id),
            )
            if cur.rowcount == 0:
                raise WorkspaceError("影响提醒不存在", 404)
        return next(n for n in self.list_impact_notices() if n["id"] == notice_id)

    def dismiss_impact(self, notice_id: str) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            cur = db.execute(
                "UPDATE impact_notices SET status='dismissed', updated_at=? WHERE id=?",
                (_now(), notice_id),
            )
            if cur.rowcount == 0:
                raise WorkspaceError("影响提醒不存在", 404)
        return next(n for n in self.list_impact_notices() if n["id"] == notice_id)

    def create_revision_from_impact(
        self, notice_id: str, *, request_id: str, task_profile: dict[str, Any]
    ) -> dict[str, Any]:
        """复用已有作品增强模式新建修订草稿，绝不自动改写已定稿或已公开作品。"""
        notices = self.list_impact_notices()
        notice = next((n for n in notices if n["id"] == notice_id), None)
        if notice is None:
            raise WorkspaceError("影响提醒不存在", 404)
        orig = self.workspace.get_output(notice["output_id"])
        words = workspace_words(self.workspace)
        title = f"{orig['output']['title']} ({words['impact']})"
        patched_body = (orig["body"] + f"\n\n## {words['impact']} ({notice_id})\n\n"
            + f"- {words['impact_event']}: {notice['delta_id']} ({notice['severity']})\n"
            + f"- {words['impact_advice']}\n")
        return self.workspace.create_output(
            kind=orig["output"].get("kind", "research_memo"), title=f"{orig['output']['title']}（影响复核修订）",
            source_id=orig["output"].get("source_id"), request_id=request_id or f"impact:{notice_id}",
            task_profile=task_profile, generated_body=patched_body, generated_title=title)

    # ---- 原生公信力组件（可核验证据附录 & P01 公开分享卡）----

    def generate_evidence_appendix(
        self, *, output_id: str, release_id: str, format: str = "markdown"
    ) -> dict[str, Any]:
        if format not in ("markdown", "html"):
            raise WorkspaceError("附录格式仅支持 markdown 或 html", 422)
        with self.workspace.connection() as db:
            row = db.execute(
                "SELECT * FROM studio_releases WHERE output_id=? AND id=?",
                (output_id, release_id),
            ).fetchone()
            if row is None:
                raise WorkspaceError("定稿版本不存在", 404)
        release = json.loads(self.workspace.read_object(row["object_hash"]))
        ev = release.get("evidence_baseline") or {}
        is_local = (ev.get("visibility", "local_only") == "local_only")
        verdict = self.gate.evaluate(
            policy="redistribution",
            target_type="evidence_appendix",
            target_id=release_id,
            revision_id=release["revision_id"],
            context={
                "source_sha256": ev.get("source_sha256"),
                "excerpt_reviewed": bool(ev.get("excerpt")),
                "start_line": ev.get("start_line"),
                "end_line": ev.get("end_line"),
                "origin": ev.get("origin", "user_provided"),
                "conditions": "已脱敏去除 local_only 私有约束",
                "visibility": ev.get("visibility", "local_only"),
                "has_local_only": is_local,
                "license_status": "public_cc" if not is_local else "unknown",
            },
        )
        words = workspace_words(self.workspace)
        with self.workspace.connection() as db:
            language = read_output_language(db)["language"]
        language = "zh-CN" if language == "source" else language
        scope_note = words["scope_local" if is_local else "scope_public"]
        md = (
            f"# {words['appendix']}: {release['title']}\n\n> {scope_note}\n\n"
            f"| {words['evidence']} | {words['source']} | SHA-256 | {words['verdict']} |\n"
            "|---|---|---|---|\n"
            f"| {release['title']} | {ev.get('title', 'unknown')} ({words['line']} {ev.get('start_line', '?')}–{ev.get('end_line', '?')}) | `{str(ev.get('source_sha256', ''))[:16]}...` | {verdict['factual_verdict']} / {words['distribution']}: {verdict['decision']} |\n"
        )
        content = (
            md
            if format == "markdown"
            else f'<!doctype html><html lang="{language}"><head><meta charset="utf-8"><title>{html.escape(words["appendix"])} · {html.escape(release["title"])}</title><style>body{{max-width:780px;margin:32px auto;font:15px/1.7 system-ui;padding:0 16px;color:#192522}}pre{{white-space:pre-wrap;background:#f7f8f7;padding:16px;border-radius:12px}}</style></head><body><pre>{html.escape(md)}</pre></body></html>'
        )
        return {
            "release_id": release_id,
            "format": format,
            "distribution_verdict": verdict["distribution_verdict"],
            "decision": verdict["decision"],
            "content": content,
        }

    def generate_share_card(
        self, *, kind: str, target_id: str, confirm_public: bool
    ) -> dict[str, Any]:
        """P01：严禁对混合 local_only 私有推演结果仅删字段外发，必须基于公开来源独立生成。"""
        if confirm_public is not True:
            raise WorkspaceError("生成公开分享卡前必须人工确认对外范围", 422)
        if kind == "knowledge_diff":
            with self.workspace.connection() as db:
                row = db.execute(
                    "SELECT r.* FROM knowledge_pages p JOIN knowledge_revisions r ON r.revision_id=p.revision_id WHERE p.id=?",
                    (target_id,),
                ).fetchone()
            if row is None:
                raise WorkspaceError("知识页不存在", 404)
            entry = json.loads(row["metadata"])
            if entry.get("visibility", "local_only") != "public_source":
                raise WorkspaceError(
                    "P01 隐私拦截：该知识页绑定了 local_only 私有资料，禁止仅删字段外发公开分享卡；请基于公开来源单独创建公开条目。",
                    403,
                )
            words = workspace_words(self.workspace)
            md = (
                f"# Mica {words['change']}\n\n"
                f"**{entry['title']}**（{entry['primary_topic']} · {entry.get('change_kind', 'NEW')}）\n\n"
                f"- {words['conditions']}: {entry['conditions']}\n"
                f"- {words['line']}: {entry['start_line']}–{entry['end_line']} (SHA-256 `{entry['source_sha256'][:16]}`)\n"
                f"- {words['verdict']}: {entry.get('factual_verdict', 'PASS')}\n"
            )
            return {"kind": kind, "target_id": target_id, "markdown": md}

        if kind == "comparison_matrix":
            out = self.workspace.get_output(target_id)
            if any(ref["visibility"] != "public_source" for ref in out["bound_references"]):
                raise WorkspaceError(
                    "P01 隐私拦截：该对比矩阵关联了 local_only 资料与私有约束，严禁仅靠删除字段外发；请基于可公开证据独立生成。",
                    403,
                )
            if "本机约束" in out["body"] or "local_only" in out["body"]:
                raise WorkspaceError(
                    "P01 隐私拦截：对比矩阵包含本机私有约束推演内容，禁止直接生成公开分享卡。",
                    403,
                )
            return {"kind": kind, "target_id": target_id, "markdown": self.finalized_content(target_id, out)}

        raise WorkspaceError("分享卡类型仅支持 knowledge_diff 或 comparison_matrix", 422)

    # ---- 多渠道发布中心（微信公众号等）----

    def create_variant(
        self, *, output_id: str, release_id: str, channel: str
    ) -> dict[str, Any]:
        if channel not in ("wechat_official_account", "markdown_blog", "weibo"):
            raise WorkspaceError("不支持的发布渠道", 422)
        with self.workspace.connection() as db:
            row = db.execute(
                "SELECT * FROM studio_releases WHERE output_id=? AND id=?",
                (output_id, release_id),
            ).fetchone()
            if row is None:
                raise WorkspaceError("定稿母稿不存在", 404)
            snapshot = self._snapshot(db, output_id, row["revision_id"])
        release = json.loads(self.workspace.read_object(row["object_hash"]))
        body = self.workspace.read_object(snapshot["revision"]["body_hash"]).decode("utf-8")
        # 剥离本地隐私提醒块，保留语义正文
        cleaned_body = strip_private_sections(body)
        if channel == "weibo":
            cleaned_body = cleaned_body[:1400] + "\n\n" + workspace_words(self.workspace)["appendix"]
        variant_id = _id()
        ts = _now()
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT INTO channel_variants VALUES (?,?,?,?,?,?,'variant_draft','{}','{}',?,?)",
                (
                    variant_id,
                    output_id,
                    release_id,
                    channel,
                    release["title"],
                    cleaned_body,
                    ts,
                    ts,
                ),
            )
            created = db.execute(
                "SELECT * FROM channel_variants WHERE id=?", (variant_id,)
            ).fetchone()
        return self._variant_view(created)

    @staticmethod
    def _variant_view(row: Any) -> dict[str, Any]:
        return {
            "id": row["id"],
            "output_id": row["output_id"],
            "release_id": row["release_id"],
            "channel": row["channel"],
            "title": row["title"],
            "body": row["body"],
            "status": row["status"],
            "preflight": json.loads(row["preflight_json"]),
            "approval": json.loads(row["approval_json"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list_variants(self) -> list[dict[str, Any]]:
        with self.workspace.connection() as db:
            rows = db.execute(
                "SELECT * FROM channel_variants ORDER BY updated_at DESC"
            ).fetchall()
        return [self._variant_view(r) for r in rows]

    def preflight_variant(self, variant_id: str) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            row = db.execute(
                "SELECT * FROM channel_variants WHERE id=?", (variant_id,)
            ).fetchone()
            if row is None:
                raise WorkspaceError("渠道派生稿不存在", 404)
            body = row["body"]
            issues = []
            if re.search(r"local_only|本机约束|私有约束", body, re.IGNORECASE):
                issues.append("检测到疑似私有约束关键词，禁止对外发布")
            if not body.strip():
                issues.append("派生稿正文为空")
            passed = len(issues) == 0
            content_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
            preflight = {
                "passed": passed,
                "issues": issues,
                "checked_at": _now(),
                "content_hash": content_hash,
            }
            approval = json.loads(row["approval_json"] or "{}")
            if row["status"] in ("pushed_to_draft", "published_manually"):
                new_status = row["status"]
            elif row["status"] == "approved" and passed:
                same_content = bool(approval.get("content_hash")) and approval.get("content_hash") == content_hash
                same_account = True
                if row["channel"] == "wechat_official_account" and self.settings is not None:
                    current_app_id = str(self.settings.get_wechat_mp().get("app_id") or "").strip()
                    approved_app_id = str(approval.get("wechat_app_id") or "").strip()
                    same_account = current_app_id == approved_app_id
                new_status = "approved" if (same_content and same_account) else "preflight_passed"
            else:
                new_status = "preflight_passed" if passed else "variant_draft"
            db.execute(
                "UPDATE channel_variants SET status=?, preflight_json=?, updated_at=? WHERE id=?",
                (new_status, _json(preflight), _now(), variant_id),
            )
            row = db.execute(
                "SELECT * FROM channel_variants WHERE id=?", (variant_id,)
            ).fetchone()
        return self._variant_view(row)

    def render_variant_html(self, variant_id: str) -> dict[str, Any]:
        from mica.knowledge.wechat_mp import _parse_markdown_blocks

        with self.workspace.connection() as db:
            row = db.execute(
                "SELECT * FROM channel_variants WHERE id=?", (variant_id,)
            ).fetchone()
            if row is None:
                raise WorkspaceError("渠道派生稿不存在", 404)
        render_mode = "wechat" if row["channel"] == "wechat_official_account" else "share"
        rendered_blocks = "".join(_parse_markdown_blocks(row["body"], mode=render_mode, target_blank=True))
        safe_html = (
            f"<section style='max-width:677px;margin:0 auto;padding:18px;background:#ffffff;font-family:-apple-system,BlinkMacSystemFont,sans-serif'>"
            f"<h1 style='font-size:22px;color:#192522;margin:0 0 16px'>{html.escape(row['title'])}</h1>"
            f"{rendered_blocks}"
            f"<hr style='border:0;border-top:1px solid #e1e7e3;margin:20px 0'/>"
            f"<p style='font-size:12px;color:#61716A'>由 Mica Studio 生成 · 母稿定稿 {html.escape(row['release_id'])}</p>"
            f"</section>"
        )
        return {
            "variant_id": variant_id,
            "channel": row["channel"],
            "safe_html": safe_html,
            "markdown": row["body"],
        }

    def approve_variant(
        self, variant_id: str, *, account_label: str, confirm: bool
    ) -> dict[str, Any]:
        if confirm is not True or not account_label.strip():
            raise WorkspaceError("公开发布授权必须指定账号说明并明确确认", 422)
        with self.workspace.connection(write=True) as db:
            row = db.execute(
                "SELECT * FROM channel_variants WHERE id=?", (variant_id,)
            ).fetchone()
            if row is None:
                raise WorkspaceError("渠道派生稿不存在", 404)
            preflight = json.loads(row["preflight_json"])
            if not preflight.get("passed"):
                raise WorkspaceError("请先通过渠道预检（preflight）再授权", 409)
            approval = json.loads(row["approval_json"])
            approval.update(
                account_label=account_label.strip()[:100],
                content_hash=hashlib.sha256(row["body"].encode("utf-8")).hexdigest(),
                approved_at=_now(),
            )
            if row["channel"] == "wechat_official_account" and self.settings is not None:
                approval["wechat_app_id"] = str(self.settings.get_wechat_mp().get("app_id") or "").strip()
            status = row["status"]
            app_id = approval.get("wechat_app_id")
            has_draft = status == "pushed_to_draft" and app_id and app_id == approval.get("wechat_draft_app_id")
            if status != "published_manually" and not has_draft:
                status = "approved"
            db.execute(
                "UPDATE channel_variants SET status=?, approval_json=?, updated_at=? WHERE id=?",
                (status, _json(approval), _now(), variant_id),
            )
            row = db.execute(
                "SELECT * FROM channel_variants WHERE id=?", (variant_id,)
            ).fetchone()
        return self._variant_view(row)

    def mark_published_manually(
        self, variant_id: str, *, note: str = ""
    ) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            row = db.execute(
                "SELECT * FROM channel_variants WHERE id=?", (variant_id,)
            ).fetchone()
            if row is None:
                raise WorkspaceError("渠道派生稿不存在", 404)
            if row["status"] not in ("approved", "pushed_to_draft"):
                raise WorkspaceError("请先完成发布预检与人工授权，再记录已手动发布", 409)
            approval = json.loads(row["approval_json"])
            approval["manual_publish_note"] = note.strip()[:500]
            approval["published_manually_at"] = _now()
            db.execute(
                "UPDATE channel_variants SET status='published_manually', approval_json=?, updated_at=? WHERE id=?",
                (_json(approval), _now(), variant_id),
            )
            row = db.execute(
                "SELECT * FROM channel_variants WHERE id=?", (variant_id,)
            ).fetchone()
        return self._variant_view(row)
