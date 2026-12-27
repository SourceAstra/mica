"""技术精读的不可变原文与发现、智库资料之间的引用。"""

from __future__ import annotations

import hashlib
import html
import json
import re
import sqlite3
import threading
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any

from .discovery_papers import DiscoveryPapers, arxiv_id, download_arxiv_pdf_bytes, has_pdf_attachment
from mica.core.schema import track_search_changes
from mica.ingest.doc_extract import extract_pdf_structured
from . import runlog, web_capture
from .cover_extract import COVER_VERSION, save_candidate_cover
from .output_language import read_value
from .reading_reports import CLAIM_VERIFICATION_VERSION, ReadingReports, ReadingSource, is_placeholder_title, report_card_thesis, report_card_title, report_review_quotes, report_review_sections
from .releases import KnowledgeStore
from .sources import public_url
from .workspace import object_writer, MAX_TEXT_BYTES, WorkspaceError, WorkspaceStore, _json, _now, max_source_bytes, utc_now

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


def reading_doc_kind(*, candidate_url: str = "", external_revision: str = "") -> str:
    return "paper" if has_pdf_attachment(candidate_url) or external_revision.startswith("original:") else "web"


@dataclass(frozen=True)
class ReadingCandidate:
    id: str
    title: str
    url: str
    excerpt: str
    material_revision: int = 0
    feed_content_revision: int = 0

    @property
    def origin(self) -> str:
        return _normalized_origin(self.url) or self.url

    @property
    def excerpt_hash(self) -> str:
        return hashlib.sha256(self.excerpt.encode("utf-8")).hexdigest()

    @property
    def capture_key(self) -> str:
        return f"feed:{self.id}:{self.feed_content_revision}" if self.feed_content_revision else self.excerpt_hash


class ReadingSources:
    def __init__(self, workspace: WorkspaceStore):
        self.workspace = workspace
        self._prepare_lock = threading.Lock()  # 取原文与登记串行，发现页、智库、IM 共用同一把锁

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS external_reading_reports (
                revision TEXT PRIMARY KEY,
                markdown TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                original_markdown TEXT
            )""")
            if "original_markdown" not in {row["name"] for row in db.execute("PRAGMA table_info(external_reading_reports)")}:
                db.execute("ALTER TABLE external_reading_reports ADD COLUMN original_markdown TEXT")
            db.execute("""CREATE TABLE IF NOT EXISTS reading_source_revisions (
                id TEXT PRIMARY KEY,
                source_hash TEXT NOT NULL,
                text_hash TEXT NOT NULL,
                url TEXT NOT NULL,
                title TEXT NOT NULL,
                coverage TEXT NOT NULL CHECK(coverage IN ('full_text','excerpt')),
                created_at TEXT NOT NULL
            )""")
            if "extraction_json" not in {row["name"] for row in db.execute("PRAGMA table_info(reading_source_revisions)")}:
                db.execute("ALTER TABLE reading_source_revisions ADD COLUMN extraction_json TEXT NOT NULL DEFAULT '{}'")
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
            db.execute("CREATE INDEX IF NOT EXISTS reading_items_by_source ON reading_item_sources(source_id)")
            db.execute("CREATE INDEX IF NOT EXISTS reading_items_by_hash ON reading_item_sources(item_source_hash)")
            db.execute("""CREATE TABLE IF NOT EXISTS reading_item_external_revisions (
                item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
                item_source_hash TEXT NOT NULL,
                external_revision TEXT NOT NULL,
                PRIMARY KEY (item_id,item_source_hash)
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS reading_items_by_external ON reading_item_external_revisions(external_revision)")
            track_search_changes(db, "reading_item_sources", "reading_source_revisions",
                                 "external_reading_reports", "reading_item_external_revisions")

    @staticmethod
    def _source_from_row(row: sqlite3.Row, visibility: str) -> ReadingSource:
        return ReadingSource(row["id"], row["title"], row["url"], row["coverage"], row["text_hash"], visibility, row["source_hash"], json.loads(row["extraction_json"]) or None)

    @staticmethod
    def _identity(source_hash: str, text_hash: str, coverage: str, url: str) -> str:
        return hashlib.sha256(_json([source_hash, text_hash, coverage, url]).encode()).hexdigest()

    @staticmethod
    def _insert(db: sqlite3.Connection, source: ReadingSource, source_hash: str, extraction: dict | None = None) -> None:
        db.execute("""INSERT INTO reading_source_revisions(id,source_hash,text_hash,url,title,coverage,created_at,extraction_json)
            VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET extraction_json=excluded.extraction_json
            WHERE reading_source_revisions.extraction_json='{}' AND excluded.extraction_json<>'{}'""",
            (source.id, source_hash, source.text_hash, source.url, source.title, source.coverage, _now(), _json(extraction or source.extraction or {})))

    @staticmethod
    def _candidate(db: sqlite3.Connection, candidate_id: str) -> ReadingCandidate:
        row = db.execute("SELECT * FROM feed_candidates WHERE id=?", (candidate_id,)).fetchone()
        if row is not None:
            return ReadingCandidate(row["id"], row["title"], row["url"], row["excerpt"].strip(),
                                    row["material_revision"], row["feed_content_revision"])
        frow = db.execute(
            "SELECT id, title, url, summary FROM deep_intel_findings WHERE id=?",
            (candidate_id,),
        ).fetchone()
        if frow is not None:
            return ReadingCandidate(frow["id"], frow["title"], frow["url"], str(frow["summary"] or "").strip(), 0, 0)
        raise WorkspaceError("这条发现记录已不存在", 404)

    def candidate(self, candidate_id: str) -> ReadingCandidate:
        with self.workspace.connection() as db:
            return self._candidate(db, candidate_id)

    def card_claim(self, db: sqlite3.Connection, candidate_id: str, *, observed_id: str = "") -> dict[str, Any]:
        candidate = self._candidate(db, candidate_id)
        short_id = f"short:{candidate.id}:{candidate.material_revision}"
        short = {"id": short_id, "text": "", "coverage": "short", "report_key": None}
        if observed_id == short_id:
            return short
        revision = self._candidate_default_revision(db, candidate)
        source = self._captured(db, candidate)
        if revision.startswith("original:") and source and source.source_hash != revision.removeprefix("original:"):
            source = None
        row = ReadingReports.cached_row(db, source, read_value(db)["language"], saved_fallback=True) if source else None
        report = json.loads(row["report_json"]) if row and row["report_json"] else {}
        coverage, report_key = "external", None
        if report and source:
            counts = re.search(r"passages=(\d+)/(\d+)", report.get("coverage_note") or "")
            selected = report.get("selected_passages", int(counts[1]) if counts else None)
            total = report.get("total_passages", int(counts[2]) if counts else None)
            coverage = ("excerpt" if source.coverage == "excerpt" else "unknown" if not total else
                        "full_text" if selected == total else "sampled")
            report_key = report.get("id")
        else:
            revision = self._external_revision(db, "candidate", candidate_id)
            saved = db.execute("SELECT markdown,updated_at FROM external_reading_reports WHERE revision=?", (revision,)).fetchone()
            if saved is None:
                return short
            report = {"markdown": saved["markdown"]}
            report_key = saved["updated_at"]
        claim = report_card_thesis(report)
        if not claim:
            return short
        version = hashlib.sha256(_json([candidate.id, candidate.material_revision, revision,
                                        source.id if source else None, report]).encode()).hexdigest()
        projection = {"id": version, "text": claim, "coverage": coverage, "report_key": report_key}
        if rep_title := report_card_title(report):
            projection["title"] = rep_title
        if not observed_id:
            projection["markdown"] = report_card_thesis(report, formatted=True)
        if observed_id == version and coverage != "external":
            original = ""
            if source and report.get("markdown") and "review_evidence" not in report:
                try:
                    original = self.workspace.read_object(source.text_hash).decode("utf-8", errors="replace")
                except WorkspaceError:
                    pass
            doc_kind = reading_doc_kind(candidate_url=candidate.url, external_revision=revision)
            claim_context, result_context = report_review_sections({**report, "edited_markdown": ""}, doc_kind=doc_kind)
            # 内置报告原稿提供语义上下文，用户改写不出站；事实依据仍取逐字引文。
            projection.update(
                doc_kind=doc_kind,
                evidence_claim=claim_context,
                core_result=result_context,
                claim_verification_version=CLAIM_VERIFICATION_VERSION,
                review_quotes=report_review_quotes(report, original, doc_kind=doc_kind),
            )
        return projection

    def item_card_claim(self, db: sqlite3.Connection, target_type: str, target_id: str, candidate_id: str, *,
                        observed_id: str = "") -> dict[str, Any] | None:
        source, _ = self._item_source(db, target_type, target_id)
        if source.visibility != "public_source":
            return None
        row = ReadingReports.cached_row(db, source, read_value(db)["language"], saved_fallback=True)
        report_key = json.loads(row["report_json"]).get("id") if row and row["report_json"] else None
        if not report_key:
            return None
        claim = self.card_claim(db, candidate_id, observed_id=observed_id)
        return claim if claim["coverage"] not in ("external", "short") and claim["report_key"] == report_key else None

    def _shared_external_revision(self, db: sqlite3.Connection, origin: str) -> str | None:
        if not origin:
            return None
        saved = {r["revision"] for r in db.execute("SELECT revision FROM external_reading_reports ORDER BY updated_at DESC").fetchall()}
        if not saved:
            return None
        for row in db.execute("SELECT source_id FROM reading_source_captures WHERE origin=? AND excerpt_hash NOT LIKE 'feed:%'", (origin,)).fetchall():
            if (rev := "source:" + row["source_id"]) in saved:
                return rev
        for row in db.execute("SELECT id,url,excerpt,material_revision FROM feed_candidates WHERE feed_content_revision=0 ORDER BY id DESC").fetchall():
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
        captured = ReadingSources._captured_by_origin(db, candidate.origin, candidate.capture_key,
                                                      match_full_text=not candidate.feed_content_revision)
        if captured:
            return "source:" + captured.id
        return "candidate:" + hashlib.sha256(
            _json([candidate.id, candidate.material_revision, candidate.url, candidate.excerpt_hash]).encode()
        ).hexdigest()

    def _external_revision(self, db: sqlite3.Connection, target_type: str, target_id: str) -> str:
        if target_type == "candidate":
            candidate = self._candidate(db, target_id)
            default_rev = self._candidate_default_revision(db, candidate)
            if candidate.feed_content_revision or has_pdf_attachment(candidate.url) or default_rev.startswith("original:") or db.execute(
                "SELECT 1 FROM external_reading_reports WHERE revision=?", (default_rev,),
            ).fetchone():
                return default_rev
            return self._shared_external_revision(db, _normalized_origin(candidate.url)) or default_rev
        if target_type not in ("item", "knowledge_page"):
            raise WorkspaceError("伴读目标类型无效", 422)
        source, source_hash = self._item_source(db, target_type, target_id)
        # 已捕获网页沿既有 source 映射复用；PDF 以真实原件哈希跨发现/智库复用。
        item_id, _row, metadata, entry, visibility = self._resolve_reading_item(db, target_type, target_id)
        is_pdf = metadata.get("media_type") == "application/pdf" or str(metadata.get("filename") or "").lower().endswith(".pdf")
        # 摘要快照后补的 PDF 原件同样按原件哈希复用；链接像 PDF 但原件是网页快照的不算
        healed = source.has_original and has_pdf_attachment(source.url) and not self._is_html(source.source_hash)
        if is_pdf or healed:
            return "original:" + source_hash
        hashes = [h for h in dict.fromkeys((metadata.get("source_sha256"), entry.get("source_sha256") if entry else None)) if h]
        linked = (
            db.execute(
                f"""SELECT external_revision FROM reading_item_external_revisions
                    WHERE item_id=? AND item_source_hash IN ({",".join("?" * len(hashes))})
                    ORDER BY CASE WHEN item_source_hash=? THEN 0 ELSE 1 END LIMIT 1""",
                (item_id, *hashes, hashes[0]),
            ).fetchone()
            if hashes
            else None
        )
        default_rev = linked["external_revision"] if linked else "source:" + source.id
        if db.execute("SELECT 1 FROM external_reading_reports WHERE revision=?", (default_rev,)).fetchone():
            return default_rev
        if visibility == "public_source":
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

    def _sync_search_target(self, target_type: str, target_id: str) -> None:
        if target_type == "candidate":
            self.workspace.sync_search(reconcile=True, sync_relations=False)
            return
        if target_type not in ("item", "knowledge_page"):
            return
        try:
            item_id = target_id
            if target_type == "knowledge_page":
                with self.workspace.connection() as db:
                    entry = KnowledgeStore._entry(KnowledgeStore._current(db, target_id))
                    item_id = str(entry.get("source_item_id") or "")
            if not item_id:
                return
            self.workspace.sync_search(item_id=item_id, sync_relations=False)
        except Exception as exc:
            runlog.log("SEARCH", "target", "deferred", target=target_id, error=type(exc).__name__)

    def save_external_report(self, target_type: str, target_id: str, *, revision: str, markdown: str | None) -> dict[str, Any]:
        candidate = None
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
                saved = db.execute("""INSERT INTO external_reading_reports(revision,markdown,updated_at) VALUES(?,?,?)
                    ON CONFLICT(revision) DO NOTHING""", (revision, report["markdown"], report["updated_at"]))
                if not saved.rowcount:
                    raise WorkspaceError("伴读结果已导入，请重新打开后编辑", 409)
                if target_type == "candidate":
                    candidate = self._candidate(db, target_id)
                    self._backfill_candidate_summary(
                        db, target_id, page_title=report_card_title(report["markdown"]), title_origin="reading_inferred",
                    )
                    rows = db.execute(  # 已收藏的同地址条目一并锚定，之后重抓原文报告也不失联
                        """SELECT i.id, i.source_hash FROM items i JOIN item_revisions ir ON ir.revision_id=i.revision_id
                           WHERE json_extract(ir.metadata,'$.origin_url')=? AND json_extract(ir.metadata,'$.visibility')='public_source'
                             AND COALESCE(json_extract(ir.metadata,'$.status'),'')!='withdrawn'""",
                        (candidate.url,),
                    ).fetchall()
                else:
                    iid = target_id if target_type == "item" else str(KnowledgeStore._entry(KnowledgeStore._current(db, target_id)).get("source_item_id") or "")
                    rows = db.execute("SELECT id, source_hash FROM items WHERE id=?", (iid,)).fetchall() if iid else []
                for row in rows:  # 报告锚定在条目上：条目改挂别的原文版本后仍可见、可检索
                    db.execute(
                        """INSERT INTO reading_item_external_revisions(item_id,item_source_hash,external_revision)
                           VALUES(?,?,?) ON CONFLICT(item_id,item_source_hash) DO UPDATE SET external_revision=excluded.external_revision""",
                        (row["id"], row["source_hash"], revision),
                    )
        self._sync_search_target(target_type, target_id)
        return {"external_report": report, **({"material_revision": candidate.material_revision} if candidate else {})}

    def edit_report(self, target_type: str, target_id: str, *, kind: str, revision: str, version: str, markdown: str) -> None:
        markdown = markdown.strip()
        if not markdown or len(markdown.encode("utf-8")) > MAX_TEXT_BYTES:
            raise WorkspaceError("伴读结果不能为空且不能超过正文大小上限", 422)
        if kind not in ("internal", "external") or target_type not in ("candidate", "item", "knowledge_page"):
            raise WorkspaceError("伴读类型无效", 422)
        if not revision or not version:
            raise WorkspaceError("缺少原文或伴读版本", 422)
        with self.workspace.connection(write=True) as db:
            prev_report_title = ""
            if kind == "external":
                if self._external_revision(db, target_type, target_id) != revision:
                    raise WorkspaceError("原文版本已变化，请重新打开后编辑", 409)
                prev_row = db.execute(
                    "SELECT markdown FROM external_reading_reports WHERE revision=? AND updated_at=?",
                    (revision, version),
                ).fetchone()
                if prev_row and prev_row["markdown"]:
                    prev_report_title = report_card_title(prev_row["markdown"])
                saved = db.execute(
                    """UPDATE external_reading_reports
                       SET original_markdown=COALESCE(original_markdown,markdown),markdown=?,updated_at=?
                       WHERE revision=? AND updated_at=?""",
                    (markdown, _now(), revision, version),
                )
                if not saved.rowcount:
                    raise WorkspaceError("伴读版本已变化，请重新打开后编辑", 409)
            else:
                source = (
                    self._captured(db, self._candidate(db, target_id)) if target_type == "candidate"
                    else self._item_source(db, target_type, target_id)[0]
                )
                if source is None or source.id != revision:
                    raise WorkspaceError("原文版本已变化，请重新打开后编辑", 409)
                prev_row = ReadingReports.cached_row(db, source, read_value(db)["language"], saved_fallback=True)
                if prev_row and prev_row["report_json"]:
                    prev_report_title = report_card_title(json.loads(prev_row["report_json"]))
                ReadingReports.edit_cached(db, source, version, markdown)
            if target_type == "candidate":
                self._backfill_candidate_summary(
                    db, target_id, page_title=report_card_title(markdown),
                    title_origin="reading_inferred", replaceable_title=prev_report_title,
                )
        self._sync_search_target(target_type, target_id)

    @staticmethod
    def _captured_by_origin(db: sqlite3.Connection, origin: str, excerpt_hash: str, *,
                            match_full_text: bool = True) -> ReadingSource | None:
        row = db.execute("""SELECT r.* FROM reading_source_captures c
            JOIN reading_source_revisions r ON r.id=c.source_id
            WHERE c.origin=? AND (c.excerpt_hash=? OR (? AND c.excerpt_hash='')) ORDER BY c.excerpt_hash LIMIT 1""",
            (origin, excerpt_hash, match_full_text)).fetchone()
        return ReadingSources._source_from_row(row, "public_source") if row else None

    @classmethod
    def _captured(cls, db: sqlite3.Connection, candidate: ReadingCandidate) -> ReadingSource | None:
        if has_pdf_attachment(candidate.url):
            paper = db.execute("SELECT source_hash FROM paper_downloads WHERE candidate_id=?", (candidate.id,)).fetchone()
            if paper and paper["source_hash"]:
                return cls._pdf_source(db, candidate, paper["source_hash"])
        direct = cls._captured_by_origin(db, candidate.origin, candidate.capture_key,
                                         match_full_text=not candidate.feed_content_revision)
        if direct or candidate.feed_content_revision:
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
        return cls._source_from_row(row, "public_source") if row else None

    def captured_candidate(self, candidate_id: str) -> ReadingSource | None:
        with self.workspace.connection() as db:
            return self._captured(db, self._candidate(db, candidate_id))

    @classmethod
    def ready_for_keep(cls, db: sqlite3.Connection, candidate_id: str) -> bool:
        """桌面端入库不联网：网页须已取回全文；PDF 另走论文下载/快照路径，入库本身不联网。"""
        candidate = cls._candidate(db, candidate_id)
        if has_pdf_attachment(candidate.url):
            return True
        source = cls._captured(db, candidate)
        return bool(source and source.coverage == "full_text")

    def page_url(self, target_type: str, target_id: str) -> str:
        """目标对应的公开网页地址，供可见窗口打开。"""
        if target_type == "candidate":
            url = self.candidate(target_id).url
            if has_pdf_attachment(url):
                raise WorkspaceError("这篇是 PDF，请先下载原件", 409)
            return public_url(url)
        with self.workspace.connection() as db:
            return self._item_source(db, target_type, target_id)[0].url

    @object_writer
    def prepare(
        self, target_type: str, target_id: str, *, upgrade_excerpt: bool = False, strict: bool = False,
        preserve_external: bool = False, visible: bool = False, refresh: bool = False, budget: float | None = None,
    ) -> ReadingSource:
        """取原文的唯一入口（发现条目、智库条目与 IM 共用）：PDF 下载、网页走 web_capture，取不到退回短摘并登记。"""
        if target_type != "candidate":
            return self._prepare_item(target_type, target_id, strict=strict, visible=visible, refresh=refresh, budget=budget)
        with self._prepare_lock:
            existing, candidate = self.captured_candidate(target_id), self.candidate(target_id)
            # 只存了全文、没存网页快照的旧版本：按需重取一次把原件补上
            legacy_refresh = bool(upgrade_excerpt and existing and existing.coverage == "full_text" and not existing.has_original and not has_pdf_attachment(candidate.url))
            if existing and not (refresh or legacy_refresh or visible) and (existing.coverage == "full_text" or not upgrade_excerpt):
                return existing
            text = original_hash = page_title = page_html = ""
            extraction = None
            try:
                if has_pdf_attachment(candidate.url):
                    if preserve_external:
                        raise WorkspaceError("请先手动下载 PDF 原件", 409)
                    papers = DiscoveryPapers(self.workspace)
                    papers.download(target_id)
                    paper = papers.read_download(target_id)
                    original_hash = paper.source_hash
                    cached = self.candidate_pdf_source(target_id, original_hash)
                    if cached and cached.coverage == "full_text" and cached.extraction:
                        text = self.workspace.read_object(cached.text_hash).decode("utf-8")
                        extraction = cached.extraction
                    else:
                        result = extract_pdf_structured(paper.data)
                        text, extraction = result.text, result.metadata
                else:
                    page = self._fetch_verified_page(candidate.url, title=candidate.title, visible=visible, budget=budget)
                    page_html = page.html or ""
                    text, original_hash, page_title = page.text, self._write_original(page_html), self._html_title(page_html)
            except (WorkspaceError, ValueError) as exc:
                if isinstance(exc, WorkspaceError) and exc.status == 409:
                    raise
                if strict:
                    raise WorkspaceError(web_capture.friendly(exc), 422) from exc
                if not candidate.excerpt:
                    raise WorkspaceError(f"未取得可精读的原文：{exc}", 422) from exc
            if strict and not text.strip():
                if extraction:
                    message = "PDF 需要文字识别" if extraction.get("needs_ocr") else "PDF 正文抽取失败"
                    raise WorkspaceError(message, 422)
                raise WorkspaceError("未能从目标网页提取到足够的正文内容", 422)
            captured = self.capture(
                candidate, text, original_hash=original_hash, force=refresh or legacy_refresh or visible,
                preserve_external=preserve_external, page_title=page_title, extraction=extraction,
            )
            if page_html:
                save_candidate_cover(self.workspace, candidate.id, html=page_html, page_url=page.url or candidate.url,
                                     material_revision=candidate.material_revision)
            return captured

    @staticmethod
    def _verify_captured_page(expected_url: str, page: web_capture.Page) -> None:
        if not expected_url:
            return
        if page.opened_url and not web_capture.same_article_url(expected_url, page.opened_url):
            raise WorkspaceError("当前浏览器会话打开的不是目标文章，已拒绝写入", 409)
        actual = web_capture.captured_page_url(page)
        if not actual or web_capture.same_article_url(expected_url, actual):
            return
        if page.opened_url and page.resolved_url and web_capture.same_article_url(page.resolved_url, actual):
            return
        raise WorkspaceError("捕获页面地址与目标文章不匹配，已拒绝写入", 409)

    @classmethod
    def _fetch_verified_page(
        cls, expected_url: str, *, title: str, visible: bool, budget: float | None
    ) -> web_capture.Page:
        if visible:
            opened = web_capture.visible_opened_url()
            if opened and expected_url and not web_capture.same_article_url(expected_url, opened):
                raise WorkspaceError("当前浏览器会话打开的不是目标文章，请重新打开后再保存", 409)
        page = web_capture.capture_visible() if visible else web_capture.capture(expected_url, title=title, budget=budget)
        cls._verify_captured_page(expected_url, page)
        return page

    def _write_original(self, html: str) -> str:
        """网页快照作为原件入库；没有快照或超过原件上限时视为无原件。"""
        data = html.encode("utf-8")
        return self.workspace.write_object(data) if data and len(data) <= max_source_bytes() else ""

    def open_visible(self, target_type: str, target_id: str) -> None:
        """人工档入口：用纯净可见窗口打开原文，用户完成验证后回 Mica 点「保存正文」取回。"""
        web_capture.open_visible(self.page_url(target_type, target_id))

    def capture_visible_page(self) -> tuple[web_capture.Page, str]:
        """人工档共用取回与原件落库：提取可见浏览器页面并将 HTML 快照写入对象库。"""
        page = web_capture.capture_visible()
        return page, self._write_original(page.html)

    def _origin_item(self, db: sqlite3.Connection, target_type: str, target_id: str) -> tuple[str, dict[str, Any]]:
        item_id = target_id
        if target_type == "knowledge_page":
            item_id = KnowledgeStore._entry(KnowledgeStore._current(db, target_id)).get("source_item_id") or ""
        return item_id, json.loads(WorkspaceStore._item(db, item_id)["metadata"])

    def _adopt_source(self, item: dict[str, Any], source: ReadingSource) -> None:
        if source.coverage != "full_text" or not source.has_original:
            return
        text = self.workspace.read_object(source.text_hash).decode("utf-8")
        self.workspace.read_object(source.source_hash)
        if not text.strip():
            raise WorkspaceError("原件尚未抽取出可读正文，保留已有原文版本", 422)
        extraction = source.extraction
        with self.workspace.object_maintenance(exclusive=False), self.workspace.connection(write=True) as db:
            current = json.loads(WorkspaceStore._item(db, item["id"])["metadata"])
            if current["revision_id"] != item["revision_id"] or current.get("status") in ("withdrawn", "revoked", "deleted") or current.get("withdrawn"):
                raise WorkspaceError("资料版本或授权已变化，请刷新后重试", 409)
            self._insert(db, source, source.source_hash, extraction)
            updated = self.workspace.upgrade_item_text(item["id"], text_hash=source.text_hash, text=text,
                source_hash=source.source_hash, extraction=extraction, expected_revision=item["revision_id"], db=db)
            self.link_item(db, updated or current, source, force=True)
        if updated is not None:
            self.workspace.sync_search(item_id=item["id"])

    def _attach_full_text(
        self, item: dict[str, Any], url: str, text: str, original_hash: str, *, force: bool = False,
        extraction: dict | None = None,
    ) -> ReadingSource:
        if not text.strip() or not original_hash:
            raise WorkspaceError("未取得完整原件与可读正文，保留已有原文版本", 422)
        text_hash = self.workspace.write_object(text.encode("utf-8"))
        source = ReadingSource(self._identity(original_hash, text_hash, "full_text", url), item["title"],
                               url, "full_text", text_hash, str(item.get("visibility") or "public_source"), original_hash,
                               self.workspace._store_extraction(extraction))
        self._adopt_source(item, source)
        return source

    def _prepare_item(self, target_type: str, target_id: str, *, strict: bool, visible: bool, refresh: bool = False, budget: float | None) -> ReadingSource:
        """智库条目与知识页取全文：只对带公开 HTTPS 出处的公开资料取，取到即登记并挂到条目。"""
        with self._prepare_lock:
            with self.workspace.connection() as db:
                item_id, item = self._origin_item(db, target_type, target_id)
                source, _ = self._item_source(db, target_type, target_id)
                url = _public_origin(item.get("origin_url") or "")
                shared = (self._captured_by_origin(db, url, "")
                          if url and source.visibility == "public_source" and source.coverage != "full_text" and not (refresh or visible) else None)
            if shared and not shared.has_original:
                shared = None  # 复用的是旧壳全文（无原件）：不照搬，走重取升级
            if shared:
                self._adopt_source(item, shared)
                return shared
            pdf = has_pdf_attachment(url)
            original_pdf = source.has_original and self.workspace.read_object(source.source_hash).startswith(b"%PDF-") if pdf else False
            settled = source.coverage == "full_text" and source.has_original and not (refresh or visible)
            if settled and (not pdf or original_pdf):
                if source.text_hash == _EMPTY_TEXT or (source.extraction and source.extraction.get("status") in ("needs_ocr", "failed")):
                    raise WorkspaceError("PDF 正文提取失败或暂无可读正文，无法准备精读", 422)
                self._adopt_source(item, source)
                return self.item_source(target_type, target_id, register=True)
            can_fetch_local = source.visibility == "local_only" and item.get("origin") in ("signal_snapshot", "feed_metadata")
            if (source.visibility != "public_source" and not can_fetch_local) or not url:
                if source.text_hash == _EMPTY_TEXT:
                    raise WorkspaceError("PDF 正文提取失败或暂无可读正文，无法准备精读", 422)
                return self.item_source(target_type, target_id, register=True)
            if pdf:
                pdf_bytes = self.workspace.read_object(source.source_hash) if original_pdf else download_arxiv_pdf_bytes(url, item["title"])[0]
                result = extract_pdf_structured(pdf_bytes)
                return self._attach_full_text(item, url, result.text, self.workspace.write_object(pdf_bytes),
                                              force=True, extraction=result.metadata)
            try:
                page = self._fetch_verified_page(url, title=item["title"], visible=visible, budget=budget)
            except WorkspaceError as exc:
                if exc.status == 409:
                    raise
                if strict or visible:
                    raise WorkspaceError(web_capture.friendly(exc), 422) from exc
                return self.item_source(target_type, target_id, register=True)
            return self._attach_full_text(
                item, url, page.text, self._write_original(page.html), force=refresh or visible
            )

    def html_original(self, target_type: str, target_id: str) -> tuple[str, str]:
        """伴读当前展示的原版本号及其网页快照哈希；PDF 原件或没有快照时哈希为空。"""
        with self.workspace.connection() as db:
            source = (self._captured(db, self._candidate(db, target_id)) if target_type == "candidate"
                      else self._item_source(db, target_type, target_id)[0])
        if source is None or source.source_hash in ("", source.text_hash):
            return "", ""
        return "source:" + source.id, source.source_hash if self._is_html(source.source_hash) else ""

    def backfill_web_covers(self) -> None:
        now = utc_now()
        cutoff = (now - timedelta(days=1)).isoformat(timespec="microseconds")
        with self.workspace.connection(write=True) as db:
            rows = db.execute(
                """SELECT c.id, c.url, c.title, c.material_revision, c.cover_kind, p.source_hash AS pdf_hash
                   FROM feed_candidates c LEFT JOIN paper_downloads p ON p.candidate_id=c.id
                   WHERE c.url LIKE 'https://%'
                     AND ((c.cover_hash='' AND p.source_hash IS NULL)
                          OR (c.cover_version<? AND (c.cover_kind='web_image'
                              OR (c.cover_kind='pdf_page1' AND p.source_hash IS NOT NULL))))
                     AND (c.cover_checked_at IS NULL OR c.cover_checked_at<?)
                     AND EXISTS (
                         SELECT 1 FROM signal_cluster_members m JOIN signal_clusters sc ON sc.id=m.cluster_id
                         WHERE m.candidate_id=c.id AND m.is_primary=1 AND sc.dismissed=0
                     )
                   ORDER BY c.cover_checked_at, c.seen_at DESC, c.id LIMIT 3""",
                (COVER_VERSION, cutoff),
            ).fetchall()
            db.executemany(
                "UPDATE feed_candidates SET cover_checked_at=? WHERE id=?",
                ((now.isoformat(timespec="microseconds"), row["id"]) for row in rows),
            )
        for row in rows:
            url = row["url"]
            if row["pdf_hash"]:
                save_candidate_cover(self.workspace, row["id"], pdf_hash=row["pdf_hash"],
                                     material_revision=row["material_revision"])
                continue
            if has_pdf_attachment(url) and not (row["cover_kind"] == "web_image" and arxiv_id(url)):
                continue
            try:
                _, digest = self.html_original("candidate", row["id"])
                if digest:
                    source_html = self.workspace.read_object(digest).decode("utf-8", errors="replace")
                else:
                    page = web_capture.capture(url, title=row["title"], budget=4, http_only=True)
                    self._verify_captured_page(url, page)
                    source_html, url = page.html, page.url
            except (OSError, WorkspaceError):
                continue
            save_candidate_cover(
                self.workspace, row["id"], html=source_html, page_url=url, material_revision=row["material_revision"],
            )

    def read_html_original(self, target_type: str, target_id: str, *, revision: str) -> bytes:
        current, digest = self.html_original(target_type, target_id)
        if revision and current != revision:  # 带版本号才做守卫；不带（如智库详情页）直接取当前原件
            raise WorkspaceError("伴读的原文版本已变化，请重新打开工作台", 409)
        if not digest:
            raise WorkspaceError("这条资料没有网页原件快照", 404)
        return self.workspace.read_object(digest)

    def _is_html(self, digest: str) -> bool:
        with self.workspace._path(digest).open("rb") as handle:
            head = handle.read(2048).lower()
        return b"%pdf" not in head and (b"<html" in head or b"<body" in head)

    @staticmethod
    def _html_title(raw_html: str) -> str:
        from mica.ingest.html_clean import extract_html_title
        return extract_html_title(raw_html, max_len=300)

    @staticmethod
    def _merge_summary(cur: str, snippet: str, title: str, url: str, is_mobile: bool) -> str:
        s = (cur or "").strip()
        is_ph = (
            not s
            or s.endswith("（待打开伴读取回原文）")
            or s in ("来自飞书投喂", "来自微信投喂", "来自企业微信投喂", "来自钉钉投喂", "来自其他来源", title.strip(), url.strip())
            or s.startswith(("http://", "https://"))
        )
        if is_ph:
            return snippet
        if is_mobile and snippet[:40] not in s and len(s) < 120:
            return f"{s}｜{snippet}"[:260]
        return cur

    @staticmethod
    def _upgrade_title(
        cur: str, page_title: str, *, cur_origin: str = "", replaceable_title: str = "",
    ) -> str:
        pt = " ".join((page_title or "").split())[:300]
        if not pt or is_placeholder_title(pt):
            return cur
        if (
            is_placeholder_title(cur)
            or cur_origin == "reading_inferred"
            or (bool(replaceable_title) and (cur or "").strip() == replaceable_title.strip())
        ):
            return pt
        return cur

    def backfill_candidate_title(self, candidate_id: str, markdown: str) -> str:
        """内置伴读完成时，从伴读结果提取标题并回填候选与发现信号（不覆盖原文权威标题）。"""
        title = report_card_title(markdown)
        if not title:
            return ""
        with self.workspace.connection(write=True) as db:
            return self._backfill_candidate_summary(db, candidate_id, page_title=title, title_origin="reading_inferred")

    def _backfill_candidate_summary(
        self, db: sqlite3.Connection, candidate_id: str, text: str = "", *,
        page_title: str = "", title_origin: str = "source_page", replaceable_title: str = "",
    ) -> str:
        """伴读取回全文或产出/编辑伴读报告后，同步回填候选标题/短摘、发现精选与筛选简报。"""
        snippet = " ".join((text or "").strip().split())[:260]
        clean_title = " ".join((page_title or "").split())[:300]
        if not snippet and (not clean_title or is_placeholder_title(clean_title)):
            return ""
        cols = {r[1] for r in db.execute("PRAGMA table_info(feed_candidates)")}
        has_origin = "title_origin" in cols
        row = db.execute(
            f"SELECT title, url, excerpt, excerpt_kind{', title_origin' if has_origin else ''} FROM feed_candidates WHERE id=?",
            (candidate_id,),
        ).fetchone()
        if row is None:
            return ""
        url, old_title, old_ex = str(row["url"] or ""), str(row["title"] or ""), str(row["excerpt"] or "")
        cur_origin = str(row["title_origin"] or "") if has_origin else ""
        if not cur_origin and not replaceable_title and title_origin == "source_page" and clean_title and not is_placeholder_title(clean_title):
            # 兼容旧库升级：若当前标题与已有伴读报告标题完全一致，视为可被原网页权威标题纠正的伴读推断标题
            existing_claim = self.card_claim(db, candidate_id)
            if existing_claim and (existing_claim.get("title") or "").strip() == old_title.strip():
                replaceable_title = old_title
        is_mob = str(row["excerpt_kind"] or "") == "mobile_submit"
        new_title = self._upgrade_title(old_title, clean_title, cur_origin=cur_origin, replaceable_title=replaceable_title)
        new_origin = title_origin if (new_title != old_title or (cur_origin == "reading_inferred" and title_origin == "source_page" and clean_title and not is_placeholder_title(clean_title))) else cur_origin
        new_ex = self._merge_summary(old_ex, snippet, old_title, url, is_mob) if snippet else old_ex
        if new_title != old_title or new_ex != old_ex or new_origin != cur_origin:
            if has_origin:
                db.execute(
                    "UPDATE feed_candidates SET title=?, excerpt=?, title_origin=? WHERE id=?",
                    (new_title, new_ex, new_origin, candidate_id),
                )
            else:
                db.execute("UPDATE feed_candidates SET title=?, excerpt=? WHERE id=?", (new_title, new_ex, candidate_id))

        sync_origin = "reading_inferred" if (cur_origin == "reading_inferred" or new_title != old_title) else ""
        sync_replace = replaceable_title or (old_title if new_title != old_title else "")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if {"signal_clusters", "signal_cluster_members"} <= tables:
            now = _now()
            for cl in db.execute(
                "SELECT sc.id, sc.title, sc.summary FROM signal_clusters sc JOIN signal_cluster_members m ON m.cluster_id=sc.id WHERE m.candidate_id=?",
                (candidate_id,),
            ).fetchall():
                nt = self._upgrade_title(cl["title"], new_title or clean_title, cur_origin=sync_origin, replaceable_title=sync_replace)
                ns = self._merge_summary(cl["summary"], snippet, cl["title"], url, is_mob) if snippet else cl["summary"]
                if nt != cl["title"] or ns != cl["summary"]:
                    db.execute("UPDATE signal_clusters SET title=?, summary=?, updated_at=? WHERE id=?", (nt, ns, now, cl["id"]))

        if "discovery_screenings" in tables:
            scr = db.execute("SELECT brief_json FROM discovery_screenings WHERE candidate_id=?", (candidate_id,)).fetchone()
            if scr and scr["brief_json"]:
                try:
                    brief = json.loads(scr["brief_json"])
                except Exception:
                    brief = None
                if isinstance(brief, dict):
                    nt = self._upgrade_title(str(brief.get("title") or ""), new_title or clean_title, cur_origin=sync_origin, replaceable_title=sync_replace)
                    ns = self._merge_summary(str(brief.get("summary") or ""), snippet, nt or old_title, url, is_mob) if snippet else str(brief.get("summary") or "")
                    if nt != brief.get("title") or ns != brief.get("summary"):
                        brief["title"], brief["summary"] = nt, ns
                        db.execute("UPDATE discovery_screenings SET brief_json=? WHERE candidate_id=?", (json.dumps(brief, ensure_ascii=False), candidate_id))
        return new_title

    @object_writer
    def capture(
        self, candidate: ReadingCandidate, text: str, *, original_hash: str = "", force: bool = False,
        preserve_external: bool = False,
        material_revision: int | None = None,
        page_title: str = "",
        extraction: dict | None = None,
    ) -> ReadingSource:
        # 保留 PDF 中的分页符和精确原文行，以便报告可定位。
        coverage = "full_text" if text.strip() else "excerpt"
        encoded = (text if coverage == "full_text" else candidate.excerpt).encode("utf-8")
        if not encoded:
            raise WorkspaceError("尚未取得这条线索的正文或摘要，请从来源页核对", 409)
        if len(encoded) > MAX_TEXT_BYTES:
            raise WorkspaceError("原文超过本地可读正文大小上限", 413)
        extraction = self.workspace._store_extraction(extraction)
        if original_hash:
            self.workspace.read_object(original_hash)
        text_hash = self.workspace.write_object(encoded)
        with self.workspace.object_maintenance(exclusive=False), self.workspace.connection(write=True) as db:
            current = self._candidate(db, candidate.id)
            if (current.url != candidate.url or current.feed_content_revision != candidate.feed_content_revision
                    or (coverage == "excerpt" and current.excerpt != candidate.excerpt)):
                raise WorkspaceError("来源内容已更新，请刷新后再精读", 409)
            if material_revision is not None and material_revision != current.material_revision:
                raise WorkspaceError("原文版本已变更，请重新打开后导入正文", 409)
            existing = self._captured(db, current)
            if not force and existing and (existing.coverage == "full_text" or coverage == "excerpt"):
                return existing
            bound = db.execute("SELECT revision FROM external_reading_reports WHERE revision=?",
                               (self._external_revision(db, "candidate", current.id),)).fetchone()
            old = db.execute("SELECT text_hash FROM reading_source_revisions WHERE id=?",
                             (bound["revision"].removeprefix("source:"),)).fetchone() if bound else None
            # 版本即将前移：首次取到全文是同一篇文章、文本未变（如旧壳补原件）时报告跟着走，正文变了则留在原版本
            carry = bool(bound) and (bound["revision"].startswith("candidate:")
                                      or (old is not None and old["text_hash"] == text_hash))
            if bound and not carry and preserve_external:
                raise ExternalReadingBound()
            source_hash = original_hash or text_hash
            url = _public_origin(candidate.origin)
            title = self._backfill_candidate_summary(db, candidate.id, text, page_title=page_title) if coverage == "full_text" else ""
            source = ReadingSource(self._identity(source_hash, text_hash, coverage, candidate.origin),
                                   title or candidate.title, url, coverage, text_hash, "public_source", source_hash, extraction)
            self._insert(db, source, source_hash, extraction)
            excerpt_hash = current.capture_key if current.feed_content_revision or coverage == "excerpt" else ""
            db.execute("""INSERT INTO reading_source_captures(origin,excerpt_hash,source_id) VALUES(?,?,?)
                ON CONFLICT(origin,excerpt_hash) DO UPDATE SET source_id=excluded.source_id""",
                (candidate.origin, excerpt_hash, source.id))
            if carry:
                new_revision = self._external_revision(db, "candidate", current.id)
                db.execute("UPDATE external_reading_reports SET revision=? WHERE revision=?", (new_revision, bound["revision"]))
                db.execute("UPDATE reading_item_external_revisions SET external_revision=? WHERE external_revision=?",
                           (new_revision, bound["revision"]))
        return source

    @staticmethod
    def link_item(
        db: sqlite3.Connection, item: dict[str, Any], source: ReadingSource, *, force: bool = False
    ) -> None:
        db.execute("""INSERT INTO reading_item_sources(item_id,item_source_hash,source_id) VALUES(?,?,?)
            ON CONFLICT(item_id,item_source_hash) DO UPDATE SET source_id=excluded.source_id
            WHERE reading_item_sources.source_id<>excluded.source_id
              AND (SELECT coverage FROM reading_source_revisions WHERE id=excluded.source_id)='full_text'
              AND (? OR EXISTS (SELECT 1 FROM reading_source_revisions old, reading_source_revisions new
                                WHERE old.id=reading_item_sources.source_id AND new.id=excluded.source_id
                                  AND (old.coverage='excerpt'
                                       OR (old.source_hash=old.text_hash AND new.source_hash<>new.text_hash))))""",
            (item["id"], item["source_sha256"], source.id, int(force)))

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
                if db.execute(
                    "SELECT 1 FROM external_reading_reports WHERE revision=?", (revision,),
                ).fetchone():
                    db.execute("""INSERT INTO reading_item_external_revisions
                        (item_id,item_source_hash,external_revision) VALUES(?,?,?)
                        ON CONFLICT(item_id,item_source_hash) DO NOTHING""",
                        (item["id"], item["source_sha256"], revision))
        if captured and captured.coverage == "full_text" and captured.has_original:
            self._adopt_source(current, captured)
        self._sync_search_target("item", str(item["id"]))

    def extracted_pdf_text(self, source_hash: str) -> str | None:
        with self.workspace.connection() as db:
            row = db.execute("""SELECT text_hash FROM reading_source_revisions
                WHERE source_hash=? AND coverage='full_text' ORDER BY created_at DESC LIMIT 1""",
                (source_hash,)).fetchone()
        return self.workspace.read_object(row["text_hash"]).decode("utf-8") if row else None

    def candidate_pdf_source(self, candidate_id: str, source_hash: str) -> ReadingSource | None:
        with self.workspace.connection() as db:
            return self._pdf_source(db, self._candidate(db, candidate_id), source_hash)

    @staticmethod
    def _pdf_source(db: sqlite3.Connection, candidate: ReadingCandidate, source_hash: str) -> ReadingSource | None:
        row = db.execute(
            """SELECT r.* FROM reading_source_captures c
               JOIN reading_source_revisions r ON r.id=c.source_id
               WHERE c.origin=? AND r.source_hash=?
               ORDER BY (r.coverage='full_text') DESC, r.created_at DESC LIMIT 1""",
            (candidate.origin, source_hash),
        ).fetchone()
        if row is None and (pub := _public_origin(candidate.origin)):
            row = db.execute(
                """SELECT * FROM reading_source_revisions WHERE source_hash=? AND url=?
                   ORDER BY (coverage='full_text') DESC, created_at DESC LIMIT 1""",
                (source_hash, pub),
            ).fetchone()
        return ReadingSources._source_from_row(row, "public_source") if row else None

    @staticmethod
    def _resolve_reading_item(
        db: sqlite3.Connection, target_type: str, target_id: str
    ) -> tuple[str, sqlite3.Row, dict[str, Any], dict[str, Any] | None, str]:
        entry = None
        item_id = target_id
        if target_type == "knowledge_page":
            entry = KnowledgeStore._entry(KnowledgeStore._current(db, target_id))
            if entry.get("status") == "retracted":
                raise WorkspaceError("知识页已撤回", 409)
            item_id = entry.get("source_item_id") or ""
        current = WorkspaceStore._item(db, item_id)
        current_item = json.loads(current["metadata"])
        if current_item.get("withdrawn") or current_item.get("status") in {"withdrawn", "deleted", "revoked"}:
            raise WorkspaceError("资料已撤回授权", 409)
        visibility = current_item.get("visibility", "local_only")
        if not entry:
            return item_id, current, current_item, None, visibility
        if entry.get("visibility") != "public_source":
            visibility = "local_only"
        pinned = db.execute(
            "SELECT * FROM item_revisions WHERE item_id=? AND revision_id=?",
            (item_id, entry.get("source_revision_id")),
        ).fetchone()
        if pinned is None:
            raise WorkspaceError("知识页绑定的原文版本不可读取", 409)
        pinned_item = json.loads(pinned["metadata"])
        if pinned_item.get("source_sha256") != entry.get("source_sha256"):
            raise WorkspaceError("知识页绑定的原文版本不一致", 409)
        # 底层条目已升级为伴读全文原件时，阅读工作台展示最新全文（不篡改知识页审计锚点）
        if current["revision_id"] != pinned["revision_id"] and current_item.get("text_origin") == "reading_full_text":
            return item_id, current, current_item, entry, visibility
        return item_id, pinned, pinned_item, entry, visibility

    def _item_source(self, db: sqlite3.Connection, target_type: str, target_id: str) -> tuple[ReadingSource, str]:
        target_id, row, item, entry, visibility = self._resolve_reading_item(db, target_type, target_id)
        source_hash, text_hash = item["source_sha256"], row["text_hash"]
        is_pdf = item.get("media_type") == "application/pdf" or str(item.get("filename") or "").lower().endswith(".pdf")
        linked = db.execute("""SELECT r.* FROM reading_item_sources l
            JOIN reading_source_revisions r ON r.id=l.source_id
            WHERE l.item_id=? AND l.item_source_hash=?""", (target_id, source_hash)).fetchone()
        if linked and (not entry or linked["text_hash"] == text_hash) and (
            not is_pdf or (linked["source_hash"] == source_hash and linked["text_hash"] == text_hash)
        ):
            source = self._source_from_row(linked, visibility)
            if is_pdf and item.get("extraction"):
                source = replace(source, extraction=item["extraction"])
            return source, linked["source_hash"]
        url = _normalized_origin(item.get("origin_url") or "")
        if not entry and visibility == "public_source" and url and not is_pdf:
            shared = db.execute(
                """SELECT r.* FROM reading_source_captures c
                   JOIN reading_source_revisions r ON r.id=c.source_id
                   JOIN reading_reports rr ON rr.source_id=r.id AND rr.status='ready' AND rr.report_json IS NOT NULL
                   WHERE c.origin=? AND c.excerpt_hash NOT LIKE 'feed:%'
                   ORDER BY (r.coverage='full_text') DESC, rr.created_at DESC LIMIT 1""",
                (url,),
            ).fetchone()
            if shared:
                return self._source_from_row(shared, visibility), shared["source_hash"]
        if text_hash == _EMPTY_TEXT and not (is_pdf and item.get("extraction")):
            raise WorkspaceError("资料暂无可读正文，无法生成精读", 409)
        partial = item.get("origin") in ("signal_snapshot", "feed_metadata") and item.get("text_origin") != "reading_full_text"
        coverage = "excerpt" if partial else "full_text"
        source = ReadingSource(self._identity(source_hash, text_hash, coverage, url), item["title"],
                               url, coverage, text_hash, visibility, source_hash, item.get("extraction"))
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

    def doc_kind(self, target_type: str, target_id: str) -> str:
        """伴读文档类型：paper=带 PDF 原件（论文/预印本/白皮书），web=网页技术情报；伴读提示词按此分流。"""
        if target_type == "candidate":
            return reading_doc_kind(candidate_url=self.candidate(target_id).url)
        with self.workspace.connection() as db:
            return reading_doc_kind(external_revision=self._external_revision(db, target_type, target_id))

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
