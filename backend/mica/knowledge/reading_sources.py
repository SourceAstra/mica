"""技术精读的不可变原文与发现、智库资料之间的引用。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, replace
from typing import Any

from .discovery_papers import arxiv_id
from . import runlog
from .reading_reports import ReadingSource
from .releases import KnowledgeStore
from .sources import public_url
from .workspace import MAX_TEXT_BYTES, WorkspaceError, WorkspaceStore, _json, _now

_EMPTY_TEXT = hashlib.sha256(b"").hexdigest()


class ExternalReadingBound(WorkspaceError):
    def __init__(self) -> None:
        super().__init__("已保留现有伴读结果绑定的原文版本", 409)


def _public_origin(url: str) -> str:
    try:
        return public_url(url)
    except WorkspaceError:
        return ""


def _normalized_origin(url: str) -> str:
    identifier = arxiv_id(url)
    return f"https://arxiv.org/abs/{identifier}" if identifier else _public_origin(url)


@dataclass(frozen=True)
class ReadingCandidate:
    id: str
    title: str
    url: str
    excerpt: str
    material_revision: int = 0

    @property
    def origin(self) -> str:
        return _normalized_origin(self.url) or self.url

    @property
    def excerpt_hash(self) -> str:
        return hashlib.sha256(self.excerpt.encode("utf-8")).hexdigest()


class ReadingSources:
    def __init__(self, workspace: WorkspaceStore):
        self.workspace = workspace

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS external_reading_reports (
                revision TEXT PRIMARY KEY,
                markdown TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS reading_source_revisions (
                id TEXT PRIMARY KEY,
                source_hash TEXT NOT NULL,
                text_hash TEXT NOT NULL,
                url TEXT NOT NULL,
                title TEXT NOT NULL,
                coverage TEXT NOT NULL CHECK(coverage IN ('full_text','excerpt')),
                created_at TEXT NOT NULL
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS reading_source_hashes
                ON reading_source_revisions(source_hash,text_hash,coverage)""")
            db.execute("""CREATE TABLE IF NOT EXISTS reading_source_captures (
                origin TEXT NOT NULL,
                excerpt_hash TEXT NOT NULL,
                source_id TEXT NOT NULL REFERENCES reading_source_revisions(id),
                PRIMARY KEY (origin,excerpt_hash)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS reading_item_sources (
                item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
                item_source_hash TEXT NOT NULL,
                source_id TEXT NOT NULL REFERENCES reading_source_revisions(id),
                PRIMARY KEY (item_id,item_source_hash)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS reading_item_external_revisions (
                item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
                item_source_hash TEXT NOT NULL,
                external_revision TEXT NOT NULL,
                PRIMARY KEY (item_id,item_source_hash)
            )""")

    @staticmethod
    def _source_from_row(row: sqlite3.Row, visibility: str) -> ReadingSource:
        return ReadingSource(row["id"], row["title"], row["url"], row["coverage"], row["text_hash"], visibility)

    @staticmethod
    def _identity(source_hash: str, text_hash: str, coverage: str, url: str) -> str:
        return hashlib.sha256(_json([source_hash, text_hash, coverage, url]).encode()).hexdigest()

    @staticmethod
    def _insert(db: sqlite3.Connection, source: ReadingSource, source_hash: str) -> None:
        db.execute("""INSERT INTO reading_source_revisions(id,source_hash,text_hash,url,title,coverage,created_at)
            VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
            (source.id, source_hash, source.text_hash, source.url, source.title, source.coverage, _now()))

    @staticmethod
    def _candidate(db: sqlite3.Connection, candidate_id: str) -> ReadingCandidate:
        row = db.execute("SELECT id,title,url,excerpt,material_revision FROM feed_candidates WHERE id=?", (candidate_id,)).fetchone()
        if row is None:
            raise WorkspaceError("这条发现记录已不存在", 404)
        return ReadingCandidate(row["id"], row["title"], row["url"], row["excerpt"].strip(), row["material_revision"])

    def candidate(self, candidate_id: str) -> ReadingCandidate:
        with self.workspace.connection() as db:
            return self._candidate(db, candidate_id)

    def _shared_external_revision(self, db: sqlite3.Connection, origin: str) -> str | None:
        if not origin:
            return None
        saved = {r["revision"] for r in db.execute("SELECT revision FROM external_reading_reports ORDER BY updated_at DESC").fetchall()}
        if not saved:
            return None
        for row in db.execute("SELECT source_id FROM reading_source_captures WHERE origin=?", (origin,)).fetchall():
            if (rev := "source:" + row["source_id"]) in saved:
                return rev
        for row in db.execute("SELECT id,url,excerpt,material_revision FROM feed_candidates ORDER BY id DESC").fetchall():
            if _normalized_origin(row["url"]) != origin:
                continue
            cand = ReadingCandidate(row["id"], "", row["url"], row["excerpt"].strip(), row["material_revision"])
            if (rev := self._candidate_default_revision(db, cand)) in saved:
                return rev
        for row in db.execute(
            """SELECT i.id AS id, ir.text_hash AS text_hash, ir.metadata AS metadata
               FROM items i JOIN item_revisions ir ON ir.revision_id=i.revision_id
               WHERE json_extract(ir.metadata,'$.visibility')='public_source'
                 AND COALESCE(json_extract(ir.metadata,'$.status'),'')!='withdrawn'"""
        ).fetchall():
            meta = json.loads(row["metadata"])
            src_sha = meta.get("source_sha256")
            if not src_sha or _normalized_origin(meta.get("origin_url") or "") != origin:
                continue
            linked = db.execute("SELECT external_revision FROM reading_item_external_revisions WHERE item_id=? AND item_source_hash=?", (row["id"], src_sha)).fetchone()
            item_src = db.execute("SELECT source_id FROM reading_item_sources WHERE item_id=? AND item_source_hash=?", (row["id"], src_sha)).fetchone()
            cov = "excerpt" if meta.get("origin") in ("signal_snapshot", "feed_metadata") else "full_text"
            for rev in (
                linked["external_revision"] if linked else "",
                f"source:{item_src['source_id']}" if item_src else f"source:{self._identity(src_sha, row['text_hash'], cov, origin)}",
            ):
                if rev and rev in saved:
                    return rev
        return None

    @staticmethod
    def _candidate_default_revision(db: sqlite3.Connection, candidate: ReadingCandidate) -> str:
        paper = db.execute("SELECT source_hash FROM paper_downloads WHERE candidate_id=?", (candidate.id,)).fetchone()
        if paper and paper["source_hash"]:
            return "original:" + paper["source_hash"]
        captured = ReadingSources._captured_by_origin(db, candidate.origin, candidate.excerpt_hash)
        if captured:
            return "source:" + captured.id
        return "candidate:" + hashlib.sha256(
            _json([candidate.id, candidate.material_revision, candidate.url, candidate.excerpt_hash]).encode()
        ).hexdigest()

    def _external_revision(self, db: sqlite3.Connection, target_type: str, target_id: str) -> str:
        if target_type == "candidate":
            candidate = self._candidate(db, target_id)
            default_rev = self._candidate_default_revision(db, candidate)
            if db.execute("SELECT 1 FROM external_reading_reports WHERE revision=?", (default_rev,)).fetchone():
                return default_rev
            return self._shared_external_revision(db, _normalized_origin(candidate.url)) or default_rev
        if target_type not in ("item", "knowledge_page"):
            raise WorkspaceError("伴读目标类型无效", 422)
        source, source_hash = self._item_source(db, target_type, target_id)
        # 已捕获网页沿既有 source 映射复用；PDF 以真实原件哈希跨发现/智库复用。
        entry: dict[str, Any] = {}
        row = WorkspaceStore._item(db, target_id) if target_type == "item" else None
        if target_type == "knowledge_page":
            entry = KnowledgeStore._entry(KnowledgeStore._current(db, target_id))
            row = db.execute("SELECT metadata FROM item_revisions WHERE item_id=? AND revision_id=?",
                             (entry.get("source_item_id"), entry.get("source_revision_id"))).fetchone()
        metadata = json.loads(row["metadata"]) if row else {}
        if metadata.get("media_type") == "application/pdf" or str(metadata.get("filename") or "").lower().endswith(".pdf"):
            return "original:" + source_hash
        item_id = target_id if target_type == "item" else entry.get("source_item_id")
        linked = db.execute("""SELECT external_revision FROM reading_item_external_revisions
            WHERE item_id=? AND item_source_hash=?""", (item_id, metadata.get("source_sha256"))).fetchone()
        default_rev = linked["external_revision"] if linked else "source:" + source.id
        if db.execute("SELECT 1 FROM external_reading_reports WHERE revision=?", (default_rev,)).fetchone():
            return default_rev
        if metadata.get("visibility") == "public_source":
            shared = self._shared_external_revision(db, _normalized_origin(metadata.get("origin_url") or ""))
            if shared:
                return shared
        return default_rev

    def external_report(self, target_type: str, target_id: str) -> dict[str, Any]:
        with self.workspace.connection() as db:
            revision = self._external_revision(db, target_type, target_id)
            row = db.execute("SELECT markdown,updated_at FROM external_reading_reports WHERE revision=?", (revision,)).fetchone()
        return {"external_revision": revision, "external_report": dict(row) if row else None}

    def read_pdf_original(self, target_type: str, target_id: str, *, revision: str) -> bytes:
        with self.workspace.object_maintenance(exclusive=False), self.workspace.connection() as db:
            db.execute("BEGIN")
            current = self._external_revision(db, target_type, target_id)
            if current != revision:
                raise WorkspaceError("伴读的原文版本已变化，请重新打开工作台", 409)
            if not current.startswith("original:"):
                raise WorkspaceError("这条资料暂无可用 PDF 原件", 404)
            data = self.workspace.read_object(current.removeprefix("original:"))
        if not data.startswith(b"%PDF-"):
            raise WorkspaceError("绑定的原件不是有效 PDF", 422)
        return data

    def save_external_report(self, target_type: str, target_id: str, *, revision: str, markdown: str | None) -> dict[str, Any]:
        if markdown is not None and (not markdown.strip() or len(markdown.encode("utf-8")) > MAX_TEXT_BYTES):
            raise WorkspaceError("外部报告不能为空且不能超过正文大小上限", 422)
        with self.workspace.connection(write=True) as db:
            if self._external_revision(db, target_type, target_id) != revision:
                raise WorkspaceError("原文版本已变化，请刷新伴读后重新导入", 409)
            if markdown is None:
                db.execute("DELETE FROM external_reading_reports WHERE revision=?", (revision,))
                report = None
            else:
                report = {"markdown": markdown.strip(), "updated_at": _now()}
                db.execute("""INSERT INTO external_reading_reports VALUES(?,?,?)
                    ON CONFLICT(revision) DO UPDATE SET markdown=excluded.markdown,updated_at=excluded.updated_at""",
                    (revision, report["markdown"], report["updated_at"]))
        return {"external_report": report}

    @staticmethod
    def _captured_by_origin(db: sqlite3.Connection, origin: str, excerpt_hash: str) -> ReadingSource | None:
        row = db.execute("""SELECT r.* FROM reading_source_captures c
            JOIN reading_source_revisions r ON r.id=c.source_id
            WHERE c.origin=? AND c.excerpt_hash IN ('',?) ORDER BY c.excerpt_hash LIMIT 1""",
            (origin, excerpt_hash)).fetchone()
        return ReadingSources._source_from_row(row, "public_source") if row else None

    def _captured(self, db: sqlite3.Connection, candidate: ReadingCandidate) -> ReadingSource | None:
        direct = self._captured_by_origin(db, candidate.origin, candidate.excerpt_hash)
        if direct:
            return direct
        # 对称复用同源智库资料已生成的内置伴读原件，避免跨端重复伴读。
        origin = _normalized_origin(candidate.url)
        if not origin:
            return None
        row = db.execute(
            """SELECT r.* FROM items i
               JOIN item_revisions ir ON ir.revision_id=i.revision_id
               JOIN reading_item_sources l ON l.item_id=i.id
               JOIN reading_source_revisions r ON r.id=l.source_id
               JOIN reading_reports rr ON rr.source_id=r.id AND rr.status='ready' AND rr.report_json IS NOT NULL
               WHERE json_extract(ir.metadata,'$.visibility')='public_source'
                 AND COALESCE(json_extract(ir.metadata,'$.status'),'')!='withdrawn'
                 AND r.url=?
               ORDER BY (r.coverage='full_text') DESC, rr.created_at DESC LIMIT 1""",
            (origin,),
        ).fetchone()
        return self._source_from_row(row, "public_source") if row else None

    def captured_candidate(self, candidate_id: str) -> ReadingSource | None:
        with self.workspace.connection() as db:
            return self._captured(db, self._candidate(db, candidate_id))

    def capture(
        self, candidate: ReadingCandidate, text: str, *, original_hash: str = "", force: bool = False,
        preserve_external: bool = False,
        material_revision: int | None = None,
    ) -> ReadingSource:
        # 保留 PDF 中的分页符和精确原文行，以便报告可定位。
        coverage = "full_text" if text.strip() else "excerpt"
        encoded = (text if coverage == "full_text" else candidate.excerpt).encode("utf-8")
        if not encoded:
            raise WorkspaceError("尚未取得这条线索的正文或摘要，请从来源页核对", 409)
        if len(encoded) > MAX_TEXT_BYTES:
            raise WorkspaceError("原文超过本地可读正文大小上限", 413)
        with self.workspace.object_maintenance(exclusive=False), self.workspace.connection(write=True) as db:
            current = self._candidate(db, candidate.id)
            if current.url != candidate.url or (coverage == "excerpt" and current.excerpt != candidate.excerpt):
                raise WorkspaceError("来源内容已更新，请刷新后再精读", 409)
            if material_revision is not None and material_revision != current.material_revision:
                raise WorkspaceError("原文版本已变更，请重新打开后导入正文", 409)
            existing = self._captured(db, current)
            if not force and existing and (existing.coverage == "full_text" or coverage == "excerpt"):
                return existing
            if preserve_external and db.execute(
                "SELECT 1 FROM external_reading_reports WHERE revision=?",
                (self._external_revision(db, "candidate", current.id),),
            ).fetchone():
                raise ExternalReadingBound()
            if original_hash:
                self.workspace.read_object(original_hash)
            text_hash = self.workspace.write_object(encoded)
            source_hash = original_hash or text_hash
            url = _public_origin(candidate.origin)
            source = ReadingSource(self._identity(source_hash, text_hash, coverage, candidate.origin),
                                   candidate.title, url, coverage, text_hash, "public_source")
            self._insert(db, source, source_hash)
            excerpt_hash = current.excerpt_hash if coverage == "excerpt" else ""
            db.execute("""INSERT INTO reading_source_captures(origin,excerpt_hash,source_id) VALUES(?,?,?)
                ON CONFLICT(origin,excerpt_hash) DO UPDATE SET source_id=excluded.source_id""",
                (candidate.origin, excerpt_hash, source.id))
        return source

    @staticmethod
    def link_item(db: sqlite3.Connection, item: dict[str, Any], source: ReadingSource) -> None:
        db.execute("""INSERT INTO reading_item_sources(item_id,item_source_hash,source_id) VALUES(?,?,?)
            ON CONFLICT(item_id,item_source_hash) DO NOTHING""",
            (item["id"], item["source_sha256"], source.id))

    def link_kept_item(
        self, target_type: str, target_id: str, item: dict[str, Any], *,
        reading_candidate_id: str | None = None, material_revision: int | None = None,
    ) -> None:
        """按收藏生产者版本绑定原文及已有伴读，复用同一份报告。"""
        candidate_id = reading_candidate_id or target_id
        with self.workspace.connection(write=True) as db:
            if target_type == "signal_cluster" and not reading_candidate_id:
                row = db.execute(
                    """SELECT candidate_id FROM signal_cluster_members WHERE cluster_id=?
                       ORDER BY is_primary DESC, candidate_id LIMIT 1""",
                    (target_id,),
                ).fetchone()
                if row is None:
                    return
                candidate_id = row["candidate_id"]
            candidate = self._candidate(db, candidate_id)
            if material_revision is not None and candidate.material_revision != material_revision:
                return
            if not candidate.url or candidate.url != item.get("origin_url"):
                return
            current = json.loads(WorkspaceStore._item(db, item["id"])["metadata"])
            if (current.get("source_sha256") != item.get("source_sha256")
                    or current.get("visibility") != "public_source"
                    or current.get("status") == "withdrawn"
                    or current.get("origin_url") != candidate.url):
                return
            captured = self._captured(db, candidate)
            if captured:
                self.link_item(db, item, captured)
                runlog.log("KEEP", target_type, "ok", target=target_id[:12], item=item["id"][:12],
                           reading_linked=captured.id[:12], coverage=captured.coverage)
            if reading_candidate_id and material_revision is not None:
                revision = self._external_revision(db, "candidate", candidate_id)
                if revision.startswith("candidate:") and db.execute(
                    "SELECT 1 FROM external_reading_reports WHERE revision=?", (revision,),
                ).fetchone():
                    db.execute("""INSERT INTO reading_item_external_revisions
                        (item_id,item_source_hash,external_revision) VALUES(?,?,?)
                        ON CONFLICT(item_id,item_source_hash) DO NOTHING""",
                        (item["id"], item["source_sha256"], revision))

    def extracted_pdf_text(self, source_hash: str) -> str | None:
        with self.workspace.connection() as db:
            row = db.execute("""SELECT text_hash FROM reading_source_revisions
                WHERE source_hash=? AND coverage='full_text' ORDER BY created_at DESC LIMIT 1""",
                (source_hash,)).fetchone()
        return self.workspace.read_object(row["text_hash"]).decode("utf-8") if row else None

    def candidate_pdf_source(self, candidate_id: str, source_hash: str) -> ReadingSource | None:
        with self.workspace.connection() as db:
            candidate = self._candidate(db, candidate_id)
            row = db.execute("""SELECT * FROM reading_source_revisions WHERE source_hash=? AND url=?
                ORDER BY (coverage='full_text') DESC,created_at DESC LIMIT 1""",
                (source_hash, candidate.origin)).fetchone()
        return self._source_from_row(row, "public_source") if row else None

    def _item_source(self, db: sqlite3.Connection, target_type: str, target_id: str) -> tuple[ReadingSource, str]:
        entry = None
        if target_type == "knowledge_page":
            entry = KnowledgeStore._entry(KnowledgeStore._current(db, target_id))
            if entry.get("status") == "retracted":
                raise WorkspaceError("知识页已撤回", 409)
            target_id = entry.get("source_item_id") or ""
        current = WorkspaceStore._item(db, target_id)
        item = json.loads(current["metadata"])
        if item.get("status") == "withdrawn":
            raise WorkspaceError("资料已撤回授权", 409)
        visibility = item.get("visibility", "local_only")
        if entry:
            if entry.get("visibility") != "public_source":
                visibility = "local_only"
            row = db.execute("SELECT * FROM item_revisions WHERE item_id=? AND revision_id=?",
                             (target_id, entry.get("source_revision_id"))).fetchone()
            if row is None:
                raise WorkspaceError("知识页绑定的原文版本不可读取", 409)
            item = json.loads(row["metadata"])
            if item.get("source_sha256") != entry.get("source_sha256"):
                raise WorkspaceError("知识页绑定的原文版本不一致", 409)
        else:
            row = current
        source_hash, text_hash = item["source_sha256"], row["text_hash"]
        linked = db.execute("""SELECT r.* FROM reading_item_sources l
            JOIN reading_source_revisions r ON r.id=l.source_id
            WHERE l.item_id=? AND l.item_source_hash=?""", (target_id, source_hash)).fetchone()
        if linked:
            return self._source_from_row(linked, visibility), linked["source_hash"]
        url = _normalized_origin(item.get("origin_url") or "")
        if visibility == "public_source" and url:
            shared = db.execute(
                """SELECT r.* FROM reading_source_captures c
                   JOIN reading_source_revisions r ON r.id=c.source_id
                   JOIN reading_reports rr ON rr.source_id=r.id AND rr.status='ready' AND rr.report_json IS NOT NULL
                   WHERE c.origin=?
                   ORDER BY (r.coverage='full_text') DESC, rr.created_at DESC LIMIT 1""",
                (url,),
            ).fetchone()
            if shared:
                return self._source_from_row(shared, visibility), shared["source_hash"]
        if text_hash == _EMPTY_TEXT:
            raise WorkspaceError("资料暂无可读正文，无法生成精读", 409)
        coverage = "excerpt" if item.get("origin") in ("signal_snapshot", "feed_metadata") else "full_text"
        source = ReadingSource(self._identity(source_hash, text_hash, coverage, url), item["title"],
                               url, coverage, text_hash, visibility)
        existing = db.execute("SELECT * FROM reading_source_revisions WHERE id=?", (source.id,)).fetchone()
        if existing:
            source = replace(source, title=existing["title"])
        return source, source_hash

    def item_source(self, target_type: str, target_id: str, *, register: bool = False) -> ReadingSource:
        if target_type not in ("item", "knowledge_page"):
            raise WorkspaceError("伴读目标类型无效", 422)
        with self.workspace.connection(write=register) as db:
            source, source_hash = self._item_source(db, target_type, target_id)
            if register:
                self._insert(db, source, source_hash)
        return source

    def has_saved_reading(self, target_type: str, target_id: str) -> bool:
        """检查目标是否已在任意入口保存过外部或内置伴读结果。"""
        with self.workspace.connection() as db:
            rev = self._external_revision(db, target_type, target_id)
            if db.execute("SELECT 1 FROM external_reading_reports WHERE revision=?", (rev,)).fetchone():
                return True
            src = (
                self._captured(db, self._candidate(db, target_id))
                if target_type == "candidate"
                else self._item_source(db, target_type, target_id)[0]
            )
            if src and db.execute(
                "SELECT 1 FROM reading_reports WHERE source_id=? AND status='ready' AND report_json IS NOT NULL LIMIT 1",
                (src.id,),
            ).fetchone():
                return True
        return False
