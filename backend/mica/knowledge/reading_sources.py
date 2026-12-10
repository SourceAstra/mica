"""技术精读的不可变原文与发现、智库资料之间的引用。"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
from dataclasses import dataclass, replace
from typing import Any

from .discovery_papers import DiscoveryPapers, arxiv_id, has_pdf_attachment
from . import runlog, web_capture
from .output_language import read_value
from .reading_reports import CLAIM_VERIFICATION_VERSION, ReadingReports, ReadingSource, report_card_thesis, report_review_quotes
from .releases import KnowledgeStore
from .sources import public_url
from .workspace import MAX_SOURCE_BYTES, MAX_TEXT_BYTES, WorkspaceError, WorkspaceStore, _json, _now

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
        return ReadingSource(row["id"], row["title"], row["url"], row["coverage"], row["text_hash"], visibility, row["source_hash"])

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
        row = db.execute("SELECT * FROM feed_candidates WHERE id=?", (candidate_id,)).fetchone()
        if row is None:
            raise WorkspaceError("这条发现记录已不存在", 404)
        return ReadingCandidate(row["id"], row["title"], row["url"], row["excerpt"].strip(),
                                row["material_revision"], row["feed_content_revision"])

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
            # 睡梦学习仅消费经原文子串校验的逐字引文（review_quotes），不再透传伴读改写句。
            projection.update(
                doc_kind=doc_kind,
                evidence_claim="",
                core_result="",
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
                saved = db.execute("""INSERT INTO external_reading_reports(revision,markdown,updated_at) VALUES(?,?,?)
                    ON CONFLICT(revision) DO NOTHING""", (revision, report["markdown"], report["updated_at"]))
                if not saved.rowcount:
                    raise WorkspaceError("伴读结果已导入，请重新打开后编辑", 409)
        return {"external_report": report}

    def edit_report(self, target_type: str, target_id: str, *, kind: str, revision: str, version: str, markdown: str) -> None:
        markdown = markdown.strip()
        if not markdown or len(markdown.encode("utf-8")) > MAX_TEXT_BYTES:
            raise WorkspaceError("伴读结果不能为空且不能超过正文大小上限", 422)
        if kind not in ("internal", "external") or target_type not in ("candidate", "item", "knowledge_page"):
            raise WorkspaceError("伴读类型无效", 422)
        if not revision or not version:
            raise WorkspaceError("缺少原文或伴读版本", 422)
        with self.workspace.connection(write=True) as db:
            if kind == "external":
                if self._external_revision(db, target_type, target_id) != revision:
                    raise WorkspaceError("原文版本已变化，请重新打开后编辑", 409)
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
                ReadingReports.edit_cached(db, source, version, markdown)

    @staticmethod
    def _captured_by_origin(db: sqlite3.Connection, origin: str, excerpt_hash: str, *,
                            match_full_text: bool = True) -> ReadingSource | None:
        row = db.execute("""SELECT r.* FROM reading_source_captures c
            JOIN reading_source_revisions r ON r.id=c.source_id
            WHERE c.origin=? AND (c.excerpt_hash=? OR (? AND c.excerpt_hash='')) ORDER BY c.excerpt_hash LIMIT 1""",
            (origin, excerpt_hash, match_full_text)).fetchone()
        return ReadingSources._source_from_row(row, "public_source") if row else None

    def _captured(self, db: sqlite3.Connection, candidate: ReadingCandidate) -> ReadingSource | None:
        if has_pdf_attachment(candidate.url):
            paper = db.execute("SELECT source_hash FROM paper_downloads WHERE candidate_id=?", (candidate.id,)).fetchone()
            if paper and paper["source_hash"]:
                return self._pdf_source(db, candidate, paper["source_hash"])
        direct = self._captured_by_origin(db, candidate.origin, candidate.capture_key,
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
        return self._source_from_row(row, "public_source") if row else None

    def captured_candidate(self, candidate_id: str) -> ReadingSource | None:
        with self.workspace.connection() as db:
            return self._captured(db, self._candidate(db, candidate_id))

    def page_url(self, target_type: str, target_id: str) -> str:
        """目标对应的公开网页地址，供可见窗口打开。"""
        if target_type == "candidate":
            url = self.candidate(target_id).url
            if has_pdf_attachment(url):
                raise WorkspaceError("这篇是 PDF，请先下载原件", 409)
            return public_url(url)
        with self.workspace.connection() as db:
            return self._item_source(db, target_type, target_id)[0].url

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
            text = original_hash = ""
            try:
                if has_pdf_attachment(candidate.url):
                    if preserve_external:
                        raise WorkspaceError("请先手动下载 PDF 原件", 409)
                    from mica.api.workspace import _pdf_text_python  # 知识层不静态依赖 API 层，沿用 IM 引擎既有做法

                    papers = DiscoveryPapers(self.workspace)
                    papers.download(target_id)
                    paper = papers.read_download(target_id)
                    original_hash = paper.source_hash
                    text = self.extracted_pdf_text(original_hash)
                    if text is None:
                        text = _pdf_text_python(paper.data)
                else:
                    page = self._fetch_verified_page(candidate.url, title=candidate.title, visible=visible, budget=budget)
                    text, original_hash = page.text, self._write_original(page.html)
            except (WorkspaceError, ValueError) as exc:
                if isinstance(exc, WorkspaceError) and exc.status == 409:
                    raise
                if strict:
                    raise WorkspaceError(web_capture.friendly(exc), 422) from exc
                if not candidate.excerpt:
                    raise WorkspaceError(f"未取得可精读的原文：{exc}", 422) from exc
            if strict and not text.strip():
                raise WorkspaceError("未能从目标网页提取到足够的正文内容", 422)
            return self.capture(
                candidate, text, original_hash=original_hash, force=refresh or legacy_refresh or visible, preserve_external=preserve_external,
            )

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
        return self.workspace.write_object(data) if data and len(data) <= MAX_SOURCE_BYTES else ""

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

    def _attach_full_text(
        self, item: dict[str, Any], url: str, text: str, original_hash: str, *, force: bool = False
    ) -> ReadingSource:
        """把已取到的全文登记为原文版本并挂到条目上；无原件时以全文哈希充当标识。"""
        text_hash = self.workspace.write_object(text.encode("utf-8"))
        original_hash = original_hash or text_hash
        source = ReadingSource(self._identity(original_hash, text_hash, "full_text", url), item["title"],
                               url, "full_text", text_hash, "public_source", original_hash)
        with self.workspace.object_maintenance(exclusive=False), self.workspace.connection(write=True) as db:
            self._insert(db, source, original_hash)
            self.link_item(db, item, source, force=force)
        return source

    def _prepare_item(self, target_type: str, target_id: str, *, strict: bool, visible: bool, refresh: bool = False, budget: float | None) -> ReadingSource:
        """智库条目取全文：只对带公开 HTTPS 出处的公开资料取，取到即登记并挂到条目。"""
        with self._prepare_lock:
            with self.workspace.connection() as db:
                item_id, item = self._origin_item(db, target_type, target_id)
                source, _ = self._item_source(db, target_type, target_id)
                url = _public_origin(item.get("origin_url") or "")
                shared = self._captured_by_origin(db, url, "") if url and source.coverage != "full_text" else None
            if shared and not shared.has_original:
                shared = None  # 复用的是旧壳全文（无原件）：不照搬，走重取升级
            if shared:  # 发现页已取到的全文直接复用，不重复抓
                with self.workspace.connection(write=True) as db:
                    self.link_item(db, {"id": item_id, "source_sha256": item["source_sha256"]}, shared)
                return shared
            if source.coverage != "full_text" and strict and has_pdf_attachment(item.get("origin_url") or ""):
                raise WorkspaceError("这篇是 PDF 论文，全文请在发现页下载原件后伴读", 422)
            # 已有全文且带原件才算齐；旧全文缺原件或明确重抓/人工保存时重取升级（与发现条目同一语义）
            settled = source.coverage == "full_text" and source.has_original and not (refresh or visible)
            if settled or source.visibility != "public_source" or not url or has_pdf_attachment(item.get("origin_url") or ""):
                return self.item_source(target_type, target_id, register=True)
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
            if (current.url != candidate.url or current.feed_content_revision != candidate.feed_content_revision
                    or (coverage == "excerpt" and current.excerpt != candidate.excerpt)):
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
                                   candidate.title, url, coverage, text_hash, "public_source", source_hash)
            self._insert(db, source, source_hash)
            excerpt_hash = current.capture_key if current.feed_content_revision or coverage == "excerpt" else ""
            db.execute("""INSERT INTO reading_source_captures(origin,excerpt_hash,source_id) VALUES(?,?,?)
                ON CONFLICT(origin,excerpt_hash) DO UPDATE SET source_id=excluded.source_id""",
                (candidate.origin, excerpt_hash, source.id))
        return source

    @staticmethod
    def link_item(
        db: sqlite3.Connection, item: dict[str, Any], source: ReadingSource, *, force: bool = False
    ) -> None:
        db.execute("""INSERT INTO reading_item_sources(item_id,item_source_hash,source_id) VALUES(?,?,?)
            ON CONFLICT(item_id,item_source_hash) DO UPDATE SET source_id=excluded.source_id
            WHERE (SELECT coverage FROM reading_source_revisions WHERE id=excluded.source_id)='full_text'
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
            return self._pdf_source(db, self._candidate(db, candidate_id), source_hash)

    @staticmethod
    def _pdf_source(db: sqlite3.Connection, candidate: ReadingCandidate, source_hash: str) -> ReadingSource | None:
        row = db.execute("""SELECT * FROM reading_source_revisions WHERE source_hash=? AND url=?
            ORDER BY (coverage='full_text') DESC,created_at DESC LIMIT 1""",
            (source_hash, candidate.origin)).fetchone()
        return ReadingSources._source_from_row(row, "public_source") if row else None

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
        is_pdf = item.get("media_type") == "application/pdf" or str(item.get("filename") or "").lower().endswith(".pdf")
        linked = db.execute("""SELECT r.* FROM reading_item_sources l
            JOIN reading_source_revisions r ON r.id=l.source_id
            WHERE l.item_id=? AND l.item_source_hash=?""", (target_id, source_hash)).fetchone()
        if linked and (not is_pdf or linked["source_hash"] == source_hash):
            return self._source_from_row(linked, visibility), linked["source_hash"]
        url = _normalized_origin(item.get("origin_url") or "")
        if visibility == "public_source" and url and not is_pdf:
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
        if text_hash == _EMPTY_TEXT:
            raise WorkspaceError("资料暂无可读正文，无法生成精读", 409)
        coverage = "excerpt" if item.get("origin") in ("signal_snapshot", "feed_metadata") else "full_text"
        source = ReadingSource(self._identity(source_hash, text_hash, coverage, url), item["title"],
                               url, coverage, text_hash, visibility, source_hash)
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
