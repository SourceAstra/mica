"""发现条目的 PDF 原件下载与智库收藏。"""

from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlsplit

from . import runlog
from .sources import _https_get, public_url
from .workspace import WorkspaceError, WorkspaceStore, max_source_bytes, source_too_large

_ARXIV_HOSTS = ("arxiv.org", "www.arxiv.org", "export.arxiv.org")
_ARXIV_PATH = re.compile(
    r"/(?:abs|html|pdf)/((?:[0-9]{4}\.[0-9]{4,5}|[a-z-]+(?:\.[A-Z]{2})?/[0-9]{7})"
    r"(?:v[1-9][0-9]*)?)(?:\.pdf)?"
)
_ARXIV_VERSION = re.compile(r"v[1-9][0-9]*$")


def arxiv_id(url: str) -> str | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc.lower() not in _ARXIV_HOSTS:
        return None
    match = _ARXIV_PATH.fullmatch(parts.path)
    if match is None:
        return None
    identifier = match[1]
    archive, separator, number = identifier.partition("/")
    return f"{archive.split('.')[0]}/{number}" if separator else identifier



def _is_public_url(url: str) -> bool:
    try:
        return bool(public_url(url))
    except WorkspaceError:
        return False


def has_pdf_attachment(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return bool(arxiv_id(url)) or (parts.scheme == "https" and parts.path.lower().endswith(".pdf"))


def paper_state(
    candidate_id: str, source_hash: str | None, item_id: str | None
) -> dict[str, Any]:
    return {"candidate_id": candidate_id, "downloaded": bool(source_hash), "item_id": item_id}


def download_arxiv_pdf_bytes(url: str, title: str = "") -> tuple[bytes, str]:
    """下载并校验 arXiv/公开 PDF 原件字节流，返回 (data, filename)。"""
    identifier = arxiv_id(url) or url
    arxiv = arxiv_id(url)
    target_url = f"https://arxiv.org/pdf/{arxiv}" if arxiv else url
    runlog.log("PAPER", "DOWNLOAD", "started", arxiv=arxiv, title=title[:60])
    t0 = time.monotonic()

    def same_paper_pdf(next_url: str) -> bool:
        if not urlsplit(next_url).path.startswith("/pdf/"):
            return False
        target_id = arxiv_id(next_url)
        return target_id == identifier or (
            target_id is not None and _ARXIV_VERSION.sub("", target_id) == identifier
        )

    try:
        data, _ = _https_get(
            target_url,
            "application/pdf",
            deadline_seconds=30,
            check_dns=True,
            max_bytes=max_source_bytes(),
            too_large=source_too_large,
            allow_url=same_paper_pdf if arxiv else None,
        )
        if not data.startswith(b"%PDF-") or not data[-1024:].rstrip().endswith(b"%%EOF"):
            raise WorkspaceError("未返回完整的 PDF，请从来源页确认原件", 422)
    except WorkspaceError as exc:
        runlog.log("PAPER", "DOWNLOAD", "✗", arxiv=arxiv,
                   error=str(exc)[:120], dur=f"{time.monotonic() - t0:.1f}s")
        raise
    runlog.log("PAPER", "DOWNLOAD", "ok", arxiv=arxiv,
               size=f"{len(data) / 1048576:.2f}MiB", dur=f"{time.monotonic() - t0:.1f}s")
    title_stem = re.sub(r'[\\/:*?"<>|\s]+', "_", (title or "").strip()).strip("._")[:80]
    filename = (
        f"arxiv-{arxiv.replace('/', '-')}.pdf"
        if arxiv
        else f"{title_stem}.pdf" if (not _is_public_url(url) and title_stem) else "original.pdf"
    )
    return data, filename


@dataclass(frozen=True)
class DownloadedPaper:
    candidate_id: str
    source_hash: str
    item_id: str | None
    filename: str
    title: str
    domain: str
    origin_url: str
    data: bytes


class DiscoveryPapers:
    def __init__(self, workspace: WorkspaceStore):
        self.workspace = workspace

    @staticmethod
    def _candidate(db: sqlite3.Connection, candidate_id: str) -> tuple[sqlite3.Row, str]:
        row = db.execute(
            """SELECT c.title, c.url, s.domain, p.source_hash, p.item_id
               FROM feed_candidates c JOIN feed_sources s ON s.id=c.source_id
               LEFT JOIN paper_downloads p ON p.candidate_id=c.id WHERE c.id=?""",
            (candidate_id,),
        ).fetchone()
        if row is None:  # 深挖证据不在订阅候选表，同键回退（口径与 ReadingSources._candidate 一致）
            row = db.execute(
                """SELECT f.title, f.url, f.domain, p.source_hash, p.item_id
                   FROM deep_intel_findings f LEFT JOIN paper_downloads p ON p.candidate_id=f.id
                   WHERE f.id=?""",
                (candidate_id,),
            ).fetchone()
        if row is None:
            raise WorkspaceError("这条发现记录已不存在", 404)
        if not has_pdf_attachment(row["url"]):
            raise WorkspaceError("这条发现记录没有可下载的 PDF 原件", 422)
        identifier = arxiv_id(row["url"]) or row["url"]
        return row, identifier

    def download(self, candidate_id: str) -> dict[str, Any]:
        with self.workspace.connection() as db:
            row, identifier = self._candidate(db, candidate_id)
        if row["source_hash"]:
            self.workspace.read_object(row["source_hash"])
            return paper_state(candidate_id, row["source_hash"], row["item_id"])

        data, _ = download_arxiv_pdf_bytes(row["url"], row["title"])

        with self.workspace.object_maintenance(exclusive=False), self.workspace.connection(write=True) as db:
            row, current_id = self._candidate(db, candidate_id)
            if current_id != identifier:
                raise WorkspaceError("论文来源已更新，请刷新后重试", 409)
            digest = row["source_hash"]
            if not digest:
                digest = self.workspace.write_object(data)
                db.execute(
                    "INSERT INTO paper_downloads(candidate_id,source_hash) VALUES (?,?)",
                    (candidate_id, digest),
                )
        from .cover_extract import save_candidate_cover
        save_candidate_cover(self.workspace, candidate_id, pdf_bytes=data)
        return paper_state(candidate_id, digest, row["item_id"])

    def read_download(self, candidate_id: str) -> DownloadedPaper:
        with self.workspace.connection() as db:
            row, _ = self._candidate(db, candidate_id)
        if not row["source_hash"]:
            raise WorkspaceError("请先下载论文 PDF", 409)
        arxiv = arxiv_id(row["url"])
        title_stem = re.sub(r'[\\/:*?"<>|\s]+', "_", (row["title"] or "").strip()).strip("._")[:80]
        filename = (f"arxiv-{arxiv.replace('/', '-')}.pdf" if arxiv
                    else f"{title_stem}.pdf" if (not _is_public_url(row["url"]) and title_stem) else "original.pdf")
        return DownloadedPaper(
            candidate_id=candidate_id,
            source_hash=row["source_hash"],
            item_id=row["item_id"],
            filename=filename,
            title=row["title"],
            domain=row["domain"],
            origin_url=row["url"],
            data=self.workspace.read_object(row["source_hash"]),
        )

    def keep(self, paper: DownloadedPaper, text: str, *, topics: list[str] | None = None, domain_hint: str = "",
             extraction: dict[str, Any] | None = None,
             on_imported: Callable[[sqlite3.Connection, dict[str, Any]], None] | None = None) -> dict[str, Any]:
        def link_item(db: sqlite3.Connection, item: dict[str, Any]) -> None:
            if item["media_type"] != "application/pdf":
                raise WorkspaceError("同一原件已有不同的资料格式，请在智库核对", 409)
            updated = db.execute(
                """UPDATE paper_downloads SET item_id=?
                   WHERE candidate_id=? AND source_hash=? AND (item_id IS NULL OR item_id=?)""",
                (item["id"], paper.candidate_id, paper.source_hash, item["id"]),
            )
            if not updated.rowcount:
                raise WorkspaceError("论文收藏状态已更新，请刷新后重试", 409)
            if on_imported is not None:
                on_imported(db, item)

        is_public = _is_public_url(paper.origin_url)
        with self.workspace.object_maintenance(exclusive=False):
            item = self.workspace.import_item(
                filename=paper.filename,
                title=paper.title,
                domain=(domain_hint or "").strip() or paper.domain,
                media_type="application/pdf",
                data=paper.data,
                text=text, extraction=extraction,
                origin="external_readonly" if is_public else "user_provided",
                origin_url=paper.origin_url if is_public else None,
                visibility="public_source" if is_public else "local_only",
                topics=topics,
                on_imported=link_item,
            )
        runlog.log("PAPER", "KEEP", "ok", arxiv=arxiv_id(paper.origin_url) or paper.origin_url[:40],
                   item=item["id"][:12], text_chars=len(text))
        return paper_state(paper.candidate_id, paper.source_hash, item["id"])
