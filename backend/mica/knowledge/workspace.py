"""本地候选资料、原文摘录与工作草稿的版本化仓储。"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import uuid
from contextlib import ExitStack, contextmanager
from functools import wraps
from threading import local
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from mica.config import runtime_config

from .domain_policy import single_policy_domain
from .output_language import read_value as read_output_language, workspace_words, template_words, PROFILE_LABELS
from .material_briefs import BRIEF_COLUMNS, ITEMS as MATERIAL_ITEMS, MATERIAL_TABLE
from . import material_catalog as catalog
from mica.core.primitives import (
    WorkspaceError,
    json_dumps as _json,
    new_id as _id,
    now_iso as _now,
    utc_now,
    workspace_clock,
)
from mica.core.schema import ensure_shared_schema, track_search_changes
from . import versiondiff
from ..platform_compat import file_lock, sync_dir


PAGE_SIZE = 50
PREVIEW_SIZE = 100_000
MAX_TEXT_BYTES = 2 * 1024 * 1024
MAX_OUTPUT_BYTES = 2 * 1024 * 1024


def max_source_bytes() -> int:
    """原件/资料/配图共享的本地字节上限，随系统设置（collection.max_source_bytes）可调。"""
    return int(runtime_config.get("collection", "max_source_bytes"))


def source_too_large(got: int, status: int = 413) -> WorkspaceError:
    """超限统一提示（带实际大小与系统设置上限）；走 _https_get 的下载方经 too_large 参数传入。"""
    return WorkspaceError(
        f"文件大小 {got / 1048576:.1f} MB 超过系统设置 {max_source_bytes() / 1048576:g} MB 限制", status
    )
FIGURE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif")
KINDS = {
    "research_memo": (
        "调研备忘",
        ("研究问题", "资料摘录", "观察与待核验判断", "证据缺口", "下一步"),
    ),
    "comparison": (
        "方案对比",
        ("比较目标与约束", "资料摘录", "候选方案", "比较维度", "待补证据"),
    ),
    "decision_record": (
        "决策记录",
        ("决策问题", "资料摘录", "备选路径", "判断依据与未知项", "决策与复核条件"),
    ),
    "briefing": (
        "专题讲义",
        ("主题与受众", "资料摘录", "核心概念", "讨论问题", "参考与待核验项"),
    ),
    "creation_studio": (
        "创作台",
        ("选题与核心论点", "资料摘录", "正文草稿", "配图与图表", "审计与定稿说明"),
    ),
}


# 基础原语（WorkspaceError / utc_now / workspace_clock / _now / _json / _id）已收口至 mica.core.primitives 并在此兼容导出。


def _ts(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat(timespec="seconds")


def _validate_figure_bytes(ext: str, data: bytes) -> None:
    """零外部依赖校验配图完整性（SVG/PNG/JPEG/GIF/WEBP），损坏或截断直接 422。"""
    import struct
    import zlib
    import xml.etree.ElementTree as ET

    if ext == ".svg":
        try:
            root = ET.fromstring(data.decode("utf-8"))
            if not root.tag.lower().endswith("svg"):
                raise ValueError("not svg")
        except Exception as exc:
            raise WorkspaceError("SVG 图片内容无效或已损坏", 422) from exc
        return
    try:
        if ext == ".png":
            if len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n":
                raise ValueError("bad png sig")
            pos, seen_ihdr, seen_iend, idats = 8, False, False, []
            while pos + 12 <= len(data):
                length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
                end = pos + 12 + length
                if end > len(data):
                    raise ValueError("truncated png chunk")
                payload = data[pos + 8:pos + 8 + length]
                crc, = struct.unpack(">I", data[pos + 8 + length:end])
                if (zlib.crc32(ctype + payload) & 0xFFFFFFFF) != crc:
                    raise ValueError("bad png crc")
                if ctype == b"IHDR":
                    if length != 13 or pos != 8:
                        raise ValueError("bad ihdr")
                    w, h = struct.unpack(">II", payload[:8])
                    if w <= 0 or h <= 0 or w > 16384 or h > 16384 or w * h > 64_000_000:
                        raise ValueError("bad png dims")
                    seen_ihdr = True
                elif ctype == b"IDAT":
                    idats.append(payload)
                elif ctype == b"IEND":
                    seen_iend = True
                    break
                pos = end
            if not (seen_ihdr and seen_iend and idats):
                raise ValueError("incomplete png")
            inflated = zlib.decompressobj().decompress(b"".join(idats), 32 * 1024 * 1024 + 1)
            if len(inflated) > 32 * 1024 * 1024:
                raise ValueError("png decompressed too large")
        elif ext in (".jpg", ".jpeg"):
            if len(data) < 4 or data[:2] != b"\xff\xd8":
                raise ValueError("bad jpeg soi")
            pos, has_sof, has_eoi = 2, False, False
            sof_markers = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
            while pos + 1 < len(data):
                if data[pos] != 0xFF:
                    raise ValueError("bad jpeg marker")
                while pos < len(data) and data[pos] == 0xFF:
                    pos += 1
                if pos >= len(data):
                    break
                marker = data[pos]
                pos += 1
                if marker == 0xD9:
                    has_eoi = True
                    break
                if marker == 0xDA:
                    if b"\xff\xd9" in data[pos:]:
                        has_eoi = True
                    break
                if marker in (0x01, *range(0xD0, 0xD9)):
                    continue
                if pos + 2 > len(data):
                    raise ValueError("truncated jpeg seg")
                seg_len, = struct.unpack(">H", data[pos:pos + 2])
                if seg_len < 2 or pos + seg_len > len(data):
                    raise ValueError("bad jpeg seg len")
                if marker in sof_markers and seg_len >= 7:
                    h, w = struct.unpack(">HH", data[pos + 3:pos + 7])
                    if w > 0 and h > 0:
                        has_sof = True
                pos += seg_len
            if not (has_sof and has_eoi):
                raise ValueError("incomplete jpeg")
        elif ext == ".gif":
            if len(data) < 14 or data[:6] not in (b"GIF87a", b"GIF89a"):
                raise ValueError("bad gif header")
            w, h = struct.unpack("<HH", data[6:10])
            if w <= 0 or h <= 0 or not data.rstrip(b"\x00").endswith(b";"):
                raise ValueError("incomplete gif")
        elif ext == ".webp":
            if len(data) < 20 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
                raise ValueError("bad webp header")
            riff_sz, = struct.unpack("<I", data[4:8])
            if riff_sz + 8 > len(data) or data[12:16] not in (b"VP8 ", b"VP8L", b"VP8X"):
                raise ValueError("incomplete webp")
    except Exception as exc:
        raise WorkspaceError("图片文件已损坏或无法解码", 422) from exc


def object_writer(func):
    """首次落盘才取共享锁，直到引用事务结束；嵌套写入共用最外层作用域。"""
    @wraps(func)
    def protected(owner, *args, **kwargs):
        workspace = owner if isinstance(owner, WorkspaceStore) else owner.workspace
        scope = workspace._object_scope
        if hasattr(scope, "stack"):
            return func(owner, *args, **kwargs)
        with ExitStack() as scope.stack:
            try:
                return func(owner, *args, **kwargs)
            finally:
                del scope.stack

    return protected


def guard_figures(func):
    @wraps(func)
    def guarded(owner, *args, **kwargs):
        workspace = owner if isinstance(owner, WorkspaceStore) else owner.workspace
        with file_lock(workspace.root / ".figures.lock"):
            return func(owner, *args, **kwargs)
    return guarded


class WorkspaceStore:
    """每次操作独立连接；CAS 先持久化，SQLite 短事务只提交引用。"""

    def __init__(self, root: Path):
        from mica.config import runtime_config

        self.root = Path(root)
        self._object_scope = local()
        runtime_config.set_data_root(self.root)
        self.db_path = self.root / "runtime.sqlite"
        self.objects = self.root / "objects" / "sha256"
        self._withdraw_hooks: list[Callable[[dict[str, Any]], None]] = []
        self.inherit_revision: Callable[[sqlite3.Connection, str, str], None] | None = None
        self.search_page_entry: Callable[..., dict[str, Any]] | None = None

    def sync_search(self, *, item_id: str = "", page_id: str = "", reconcile: bool = False,
                    sync_relations: bool = True) -> None:
        """主库已提交，派生索引失败交给下一次对账，不中断业务事件。"""
        from . import runlog
        from mica.search.pipeline import get_search_runtime

        try:
            with get_search_runtime(self).coordinator.committed_update() as coord:
                if item_id:
                    coord.upsert_item(item_id, sync_relations=sync_relations)
                if page_id:
                    coord.upsert_page(page_id, sync_relations=sync_relations)
                if reconcile:
                    coord.ensure_indexed(sync_relations=sync_relations)
        except Exception as exc:
            runlog.log("SEARCH", "sync", "deferred", item=item_id, page=page_id, error=type(exc).__name__)

    def add_withdraw_hook(self, hook: Callable[[dict[str, Any]], None]) -> None:
        self._withdraw_hooks.append(hook)

    @staticmethod
    def _migrate_curation_revision(db: sqlite3.Connection, item_id: str, revision_id: str) -> None:
        db.execute(
            "UPDATE library_curation SET revision_id=? WHERE item_id=?",
            (revision_id, item_id),
        )

    def mark_item_verified(
        self,
        item_id: str,
        *,
        db: sqlite3.Connection | None = None,
        update_status: bool = False,
        sync_index: bool = True,
    ) -> bool:
        """items.trust_tier='human_verified' 的单一事实源写入入口，自动保持 item_revisions 与检索索引同步。"""
        def _apply(conn: sqlite3.Connection) -> bool:
            row = conn.execute(
                """SELECT i.id, i.revision_id, i.trust_tier, r.metadata, r.text_hash
                   FROM items i
                   JOIN item_revisions r ON r.item_id=i.id AND r.revision_id=i.revision_id
                   WHERE i.id=?""",
                (item_id,),
            ).fetchone()
            if row is None:
                return False
            meta = json.loads(row["metadata"]) if row["metadata"] else {}
            if meta.get("withdrawn") or meta.get("status") in {"withdrawn", "deleted", "revoked", "text_unavailable", "metadata_only"}:
                raise WorkspaceError("当前资料无法核验", 409)
            changed = (
                row["trust_tier"] != "human_verified"
                or meta.get("trust_tier") != "human_verified"
                or meta.get("verification_state") != "human_verified"
            )
            if update_status and meta.get("status") == "ai_anchored":
                meta["status"] = "excerpt_reviewed"
                changed = True
            if not changed:
                return False
            ts = _now()
            meta["trust_tier"] = "human_verified"
            meta["verification_state"] = "human_verified"
            meta["updated_at"] = ts
            meta["revision_id"] = _id()
            conn.execute("INSERT INTO item_revisions VALUES (?,?,?,?)",
                         (meta["revision_id"], item_id, _json(meta), row["text_hash"]))
            conn.execute("UPDATE items SET revision_id=?, trust_tier='human_verified', updated_at=? WHERE id=?",
                         (meta["revision_id"], ts, item_id))
            self._migrate_curation_revision(conn, item_id, meta["revision_id"])
            return True

        if db is not None:
            updated = _apply(db)
        else:
            with self.connection(write=True) as conn:
                updated = _apply(conn)
        if updated and sync_index and db is None:
            self.sync_search(item_id=item_id)
        return updated

    def record_paper_download(self, candidate_id: str, source_hash: str) -> None:
        """记录候选条目的已下载原文对象哈希（供收件箱与伴读共用）。"""
        with self.connection(write=True) as db:
            db.execute(
                """INSERT INTO paper_downloads(candidate_id, source_hash) VALUES(?,?)
                   ON CONFLICT(candidate_id) DO UPDATE SET source_hash=excluded.source_hash""",
                (candidate_id, source_hash),
            )

    @staticmethod
    def _sync_dir(path: Path) -> None:
        sync_dir(path)

    @contextmanager
    def object_maintenance(self, *, exclusive: bool) -> Iterator[None]:
        scope = self._object_scope
        if not exclusive and getattr(scope, "shared", False):
            yield
            return
        try:
            with file_lock(self.root / ".gc-maintenance.lock", exclusive=exclusive, blocking=False):
                scope.shared = not exclusive
                try:
                    yield
                finally:
                    del scope.shared
        except BlockingIOError as exc:
            raise WorkspaceError("对象存储正在读写或维护，请稍后重试", 409) from exc

    def _mkdir(self, path: Path) -> None:
        if path.exists():
            return
        self._mkdir(path.parent)
        path.mkdir(mode=0o700, exist_ok=True)
        self._sync_dir(path)
        self._sync_dir(path.parent)

    @contextmanager
    def connection(self, *, write: bool = False, deferred: bool = False) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.db_path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            if write:
                db.execute("BEGIN" if deferred else "BEGIN IMMEDIATE")
            yield db
            db.commit()
        except sqlite3.OperationalError as exc:
            db.rollback()
            if deferred and getattr(exc, "sqlite_errorcode", 0) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_BUSY_SNAPSHOT):
                raise WorkspaceError("复核期间数据已变化，请重试", 409) from exc
            raise
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def open(self) -> None:
        self._mkdir(self.objects)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > 2:
                raise WorkspaceError("工作区版本高于当前程序支持范围", 409)
            for statement in (
                """CREATE TABLE IF NOT EXISTS items (
                    id TEXT PRIMARY KEY, revision_id TEXT NOT NULL, source_hash TEXT NOT NULL,
                    primary_topic TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(source_hash, primary_topic),
                    FOREIGN KEY (id, revision_id) REFERENCES item_revisions(item_id, revision_id)
                        DEFERRABLE INITIALLY DEFERRED
                )""",
                """CREATE TABLE IF NOT EXISTS item_groups (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, topic TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
                    UNIQUE(topic, name)
                )""",
                """CREATE TABLE IF NOT EXISTS item_revisions (
                    revision_id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id),
                    metadata TEXT NOT NULL, text_hash TEXT NOT NULL, UNIQUE(item_id, revision_id)
                )""",
                MATERIAL_TABLE,
                """CREATE TABLE IF NOT EXISTS outputs (
                    id TEXT PRIMARY KEY, revision_id TEXT NOT NULL, updated_at TEXT NOT NULL,
                    brief_json TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY (id, revision_id) REFERENCES output_revisions(output_id, revision_id)
                        DEFERRABLE INITIALLY DEFERRED
                )""",
                """CREATE TABLE IF NOT EXISTS output_revisions (
                    revision_id TEXT PRIMARY KEY, output_id TEXT NOT NULL REFERENCES outputs(id),
                    metadata TEXT NOT NULL, body_hash TEXT NOT NULL,
                    source_revision_id TEXT REFERENCES item_revisions(revision_id),
                    UNIQUE(output_id, revision_id)
                )""",
                """CREATE TABLE IF NOT EXISTS requests (
                    request_id TEXT PRIMARY KEY, payload_hash TEXT NOT NULL,
                    revision_id TEXT NOT NULL REFERENCES output_revisions(revision_id)
                )""",
                """CREATE TABLE IF NOT EXISTS user_notes (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL,
                    topic TEXT NOT NULL, citations_json TEXT NOT NULL,
                    bookmarked INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                )""",
                """CREATE TABLE IF NOT EXISTS output_chat_messages (
                    id TEXT PRIMARY KEY, output_id TEXT NOT NULL REFERENCES outputs(id),
                    role TEXT NOT NULL, content TEXT NOT NULL,
                    model TEXT, duration_ms INTEGER, created_at TEXT NOT NULL
                )""",
                """CREATE TABLE IF NOT EXISTS figure_groups (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL
                )""",
                "CREATE INDEX IF NOT EXISTS items_recent ON items(updated_at DESC,id)",
                "CREATE INDEX IF NOT EXISTS outputs_recent ON outputs(updated_at DESC,id)",
                "CREATE INDEX IF NOT EXISTS user_notes_recent ON user_notes(updated_at DESC,id)",
                "CREATE INDEX IF NOT EXISTS output_chat_idx ON output_chat_messages(output_id, created_at ASC)",
            ):
                db.execute(statement)
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='items'").fetchone():
                item_cols = {r[1] for r in db.execute("PRAGMA table_info(items)")}
                if "group_id" not in item_cols:
                    db.execute("ALTER TABLE items ADD COLUMN group_id TEXT NOT NULL DEFAULT ''")
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='item_groups'").fetchone():
                grp_cols = {r[1] for r in db.execute("PRAGMA table_info(item_groups)")}
                if "domain" not in grp_cols:
                    db.execute(
                        """CREATE TABLE item_groups_v2 (
                            id TEXT PRIMARY KEY, name TEXT NOT NULL, topic TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
                            UNIQUE(topic, name)
                        )"""
                    )
                    for grow in db.execute("SELECT id, name, created_at FROM item_groups").fetchall():
                        dom_row = db.execute(
                            "SELECT primary_topic AS topic FROM items WHERE group_id=? AND primary_topic<>'' GROUP BY primary_topic ORDER BY COUNT(*) DESC LIMIT 1",
                            (grow[0],),
                        ).fetchone()
                        inferred_domain = str(dom_row[0]) if dom_row else ""
                        db.execute(
                            "INSERT OR IGNORE INTO item_groups_v2 (id, name, topic, created_at) VALUES (?,?,?,?)",
                            (grow[0], grow[1], inferred_domain, grow[2]),
                        )
                    db.execute("DROP TABLE item_groups")
                    db.execute("ALTER TABLE item_groups_v2 RENAME TO item_groups")
            # 检索索引已独立迁至 search_index.db（由 SearchRuntime 托管）
            if version < 2:
                # v2：领域/专题分家——旧 items.domain / knowledge_pages.domain 实际存的是主专题，统一改名。
                v2_tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "items" in v2_tables:
                    old_cols = {r[1] for r in db.execute("PRAGMA table_info(items)")}
                    if "domain" in old_cols and "primary_topic" not in old_cols:
                        db.execute("ALTER TABLE items RENAME COLUMN domain TO primary_topic")
                if "knowledge_pages" in v2_tables:
                    kp_cols = {r[1] for r in db.execute("PRAGMA table_info(knowledge_pages)")}
                    if "domain" in kp_cols and "primary_topic" not in kp_cols:
                        db.execute("ALTER TABLE knowledge_pages RENAME COLUMN domain TO primary_topic")
                        db.execute("DROP INDEX IF EXISTS knowledge_current")
                        db.execute("CREATE INDEX knowledge_current ON knowledge_pages(status,primary_topic)")
                for rev_table in ("item_revisions", "knowledge_revisions"):
                    if rev_table in v2_tables:
                        db.execute(
                            f"""UPDATE {rev_table} SET metadata=json_remove(
                                    json_set(metadata, '$.primary_topic', json_extract(metadata, '$.domain')), '$.domain')
                                WHERE json_extract(metadata, '$.domain') IS NOT NULL"""
                        )
            item_cols = {r[1] for r in db.execute("PRAGMA table_info(items)")}
            if "trust_tier" not in item_cols:
                db.execute(
                    "ALTER TABLE items ADD COLUMN trust_tier TEXT NOT NULL DEFAULT 'human_verified'"
                )
            if "anchor_confidence" not in item_cols:
                db.execute(
                    "ALTER TABLE items ADD COLUMN anchor_confidence TEXT NOT NULL DEFAULT 'exact'"
                )
            out_cols = {r[1] for r in db.execute("PRAGMA table_info(outputs)")}
            if "evidence_brief_json" not in out_cols:
                db.execute("ALTER TABLE outputs ADD COLUMN evidence_brief_json TEXT")
            for statement in catalog.SCHEMA:
                db.execute(statement)
            ensure_shared_schema(db)
            # notes/分组表的 domain 列历史上装的是专题名：幂等改名（v2 后启动的库也补齐）。
            for legacy_table in ("user_notes", "item_groups"):
                legacy_cols = {r[1] for r in db.execute(f"PRAGMA table_info({legacy_table})")}
                if "domain" in legacy_cols and "topic" not in legacy_cols:
                    db.execute(f"ALTER TABLE {legacy_table} RENAME COLUMN domain TO topic")
            if version < 2:
                self._migrate_topic_bindings(db, v2_tables)
            track_search_changes(db, "items", "item_revisions", "item_topics", "library_curation")
            db.execute("PRAGMA user_version=2")
        self.reconcile_item_texts()
        self._sync_dir(self.root)

    def _path(self, digest: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise WorkspaceError("对象摘要无效", 500)
        return self.objects / digest[:2] / digest[2:]

    def _object_size(self, digest: str | None) -> int:
        try:
            return self._path(digest).stat().st_size if digest else 0
        except (OSError, WorkspaceError):
            return 0

    def read_object(self, digest: str) -> bytes:
        try:
            data = self._path(digest).read_bytes()
        except OSError as exc:
            raise WorkspaceError("引用对象不可读取；资料保持不可核验状态", 409) from exc
        if hashlib.sha256(data).hexdigest() != digest:
            raise WorkspaceError("引用对象完整性校验失败", 409)
        return data

    def write_object(self, data: bytes) -> str:
        scope = self._object_scope
        if hasattr(scope, "stack") and not getattr(scope, "shared", False):
            scope.stack.enter_context(self.object_maintenance(exclusive=False))
        digest = hashlib.sha256(data).hexdigest()
        target = self._path(digest)
        self._mkdir(target.parent)
        fd, name = tempfile.mkstemp(prefix=".pending-", dir=target.parent)
        temp = Path(name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temp, target)  # 原子排他安装，不覆盖既有不可变对象。
            except FileExistsError:
                self.read_object(digest)
            self._sync_dir(target.parent)
            self._sync_dir(self.objects)
        finally:
            temp.unlink(missing_ok=True)
            self._sync_dir(target.parent)
        return digest

    @staticmethod
    def _knowledge_tables(db: sqlite3.Connection) -> bool:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return {"knowledge_pages", "knowledge_revisions"} <= tables

    @staticmethod
    def _item(db: sqlite3.Connection, item_id: str) -> sqlite3.Row:
        row = db.execute(
            "SELECT r.* FROM items i JOIN item_revisions r ON r.revision_id=i.revision_id WHERE i.id=?",
            (item_id,),
        ).fetchone()
        if row is None:
            raise WorkspaceError("资料不存在", 404)
        return row

    @staticmethod
    def _inert(meta: dict[str, Any]) -> bool:
        """撤回/吊销/已删条目一律惰性：不升级、不对账，也不当作导入成功返回。"""
        return meta.get("status") in ("withdrawn", "revoked", "deleted") or bool(meta.get("withdrawn"))

    @staticmethod
    def _output(db: sqlite3.Connection, output_id: str) -> sqlite3.Row:
        row = db.execute(
            "SELECT r.* FROM outputs o JOIN output_revisions r ON r.revision_id=o.revision_id WHERE o.id=?",
            (output_id,),
        ).fetchone()
        if row is None:
            raise WorkspaceError("工作产物不存在", 404)
        return row

    def overview(self) -> dict[str, Any]:
        with self.connection() as db:
            db.execute("BEGIN")
            language_policy = read_output_language(db)
            items = [
                catalog.catalog_item_view(r, policy=language_policy)
                for r in db.execute(
                    f"SELECT {BRIEF_COLUMNS},{catalog.COLUMNS} {MATERIAL_ITEMS} {catalog.JOIN} WHERE {catalog.SCOPES['active']} ORDER BY i.updated_at DESC,i.id LIMIT ?",
                    (PAGE_SIZE,),
                )
            ]
            topics_map = catalog.load_item_topics_map(db, [it["id"] for it in items])
            for it in items:
                it["topics"] = catalog.merge_topics(
                    it.get("primary_topic") or "", topics_map.get(it["id"])
                )
            outputs = [
                json.loads(r[0])
                for r in db.execute(
                    "SELECT r.metadata FROM outputs o JOIN output_revisions r ON r.revision_id=o.revision_id ORDER BY o.updated_at DESC,o.id LIMIT ?",
                    (PAGE_SIZE,),
                )
            ]
            counts = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(json_extract(r.metadata,'$.status')='pending_review'),0) FROM items i JOIN item_revisions r ON r.revision_id=i.revision_id "
                + catalog.JOIN + " WHERE " + catalog.SCOPES["active"]
            ).fetchone()
            return {
                "items": items,
                "outputs": outputs,
                # 领域只来自专题绑定（画像领域各有一个同名专题），不再混入专题名。
                "domains": [
                    r[0]
                    for r in db.execute(
                        "SELECT DISTINCT domain FROM library_topics WHERE domain<>'' AND domain<>'未分类' ORDER BY domain"
                    )
                ],
                "item_count": counts[0],
                "review_count": counts[1],
                "output_count": db.execute("SELECT COUNT(*) FROM outputs").fetchone()[
                    0
                ],
            }

    def list_items(self, *, query: str, topic: str, offset: int, scope: str = "active") -> dict[str, Any]:
        if offset < 0 or len(query) > 500:
            raise WorkspaceError("检索参数超出范围")
        if scope not in catalog.SCOPES:
            raise WorkspaceError("资料范围无效", 400)
        clauses, args = [catalog.SCOPES[scope]], []
        if topic:
            clauses.append(catalog.DOMAIN)
            args.extend(catalog.domain_args(topic))
        if query.strip():
            from mica.search.pipeline import get_search_runtime
            from mica.search.port import RetrievalFilter

            rt = get_search_runtime(self)
            rt.coordinator.ensure_indexed()
            flt = RetrievalFilter(domains=(topic,) if topic else (), scope=scope)
            res = rt.pipeline.search_docs(query, flt, limit=500)
            matched_ids: list[str] = []
            seen_ids: set[str] = set()
            for cand in res.hits:
                mid = (
                    str(cand.meta.get("source_id") or "")
                    if cand.meta.get("source_type") == "item"
                    else str(cand.meta.get("source_item_id") or "")
                )
                if mid and mid not in seen_ids:
                    seen_ids.add(mid)
                    matched_ids.append(mid)
            if matched_ids:
                ph = ",".join("?" for _ in matched_ids)
                clauses.append(f"i.id IN ({ph})")
                args.extend(matched_ids)
            else:
                # 极短标点/单字精确文件名兜底（不扫正文）
                clauses.append(
                    "instr(lower(json_extract(r.metadata,'$.title') || ' ' || coalesce(json_extract(r.metadata,'$.filename'),'')), lower(?)) > 0"
                )
                args.append(query.strip())
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.connection() as db:
            db.execute("BEGIN")
            total = db.execute("SELECT COUNT(*) " + MATERIAL_ITEMS + catalog.JOIN + where, args).fetchone()[
                0
            ]
            rows = db.execute(
                f"SELECT {BRIEF_COLUMNS},{catalog.COLUMNS} {MATERIAL_ITEMS} {catalog.JOIN}"
                + where
                + " ORDER BY i.updated_at DESC,i.id LIMIT ? OFFSET ?",
                [*args, PAGE_SIZE, offset],
            ).fetchall()
            language_policy = read_output_language(db)
            items = [catalog.catalog_item_view(r, policy=language_policy) for r in rows]
            topics_map = catalog.load_item_topics_map(db, [it["id"] for it in items])
            for it in items:
                it["topics"] = catalog.merge_topics(
                    it.get("primary_topic") or "", topics_map.get(it["id"])
                )
        return {
            "items": items,
            "total": total,
            "next_offset": offset + len(items) if offset + len(items) < total else None,
        }

    def get_item(self, item_id: str) -> dict[str, Any]:
        with self.connection() as db:
            language_policy = read_output_language(db)
            row = db.execute(
                f"SELECT {BRIEF_COLUMNS},r.text_hash,{catalog.COLUMNS} {MATERIAL_ITEMS} {catalog.JOIN} WHERE i.id=?",
                (item_id,),
            ).fetchone()
            if row is None:
                raise WorkspaceError("资料不存在", 404)
            topics_map = catalog.load_item_topics_map(db, [item_id])
        item = catalog.catalog_item_view(row, detail=True, policy=language_policy)
        item["topics"] = catalog.merge_topics(
            item.get("primary_topic") or "", topics_map.get(item_id)
        )
        self.read_object(item["source_sha256"])
        text = self.read_object(row["text_hash"]).decode("utf-8")
        return {
            "item": item,
            "text": text[:PREVIEW_SIZE],
            "truncated": len(text) > PREVIEW_SIZE,
        }

    def get_original(self, item_id: str) -> tuple[Path, str, str]:
        with self.connection() as db:
            item = json.loads(self._item(db, item_id)["metadata"])
        self.read_object(item["source_sha256"])
        return self._path(item["source_sha256"]), item["filename"], item["media_type"]

    @object_writer
    def import_item(
        self,
        *,
        filename: str,
        title: str,
        domain: str,
        media_type: str,
        data: bytes,
        text: str,
        origin: str = "user_provided",
        origin_url: str | None = None,
        visibility: str = "local_only",
        license_status: str = "unknown",
        legacy: dict[str, Any] | None = None,
        topics: list[str] | None = None,
        on_imported: Callable[[sqlite3.Connection, dict[str, Any]], None] | None = None,
        extraction: dict[str, Any] | None = None,
        reject_withdrawn: bool = False,
    ) -> dict[str, Any]:
        selected = self.clean_topics(topics) if topics is not None else []
        filename = filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
        title, domain = title.strip(), domain.strip()
        # 主专题：选了专题用首位；没选则进该领域同名默认专题。领域不落库，由专题绑定派生。
        primary = selected[0] if selected else domain
        if (
            not filename
            or not title
            or not primary
            or max(len(filename), len(title), len(primary)) > 500
        ):
            raise WorkspaceError("文件名、标题与专题必须有效且不超过500字符")
        if origin not in (
            "user_provided",
            "feed_metadata",
            "external_readonly",
            "studio_derived",
            "signal_snapshot",
        ):
            raise WorkspaceError("资料来源类别无效")
        if visibility not in ("local_only", "public_source"):
            raise WorkspaceError("资料可见性取值无效")
        if media_type == "application/pdf" and extraction is None and not text.strip():
            from mica.ingest.doc_extract import extract_pdf_structured
            result = extract_pdf_structured(data)
            text, extraction = result.text, result.metadata
        extraction = self._store_extraction(extraction)
        text = text if text.strip() else ""  # 纯空白正文归一为空串：空正文哈希是各处「无可读正文」守卫的判据
        text_bytes = text.encode("utf-8")
        if legacy is not None:
            if legacy.get("schema") != 1 or not legacy.get("path"):
                raise WorkspaceError("旧版资料迁移元数据无效")
            origin, visibility = "external_readonly", "local_only"
            text_bytes = text_bytes[:MAX_TEXT_BYTES].decode("utf-8", errors="ignore").encode("utf-8")
            text = text_bytes.decode("utf-8")
        source_limit = 64 * 1024 * 1024 if legacy is not None else max_source_bytes()
        if len(data) > source_limit or len(text_bytes) > MAX_TEXT_BYTES:
            if legacy is None and len(data) > source_limit:
                raise source_too_large(len(data))
            raise WorkspaceError("资料超过本地导入上限", 413)
        source_hash, text_hash = self.write_object(data), self.write_object(text_bytes)
        ts = _now()
        status = "pending_review" if text.strip() else "text_unavailable"
        if origin == "feed_metadata":
            status = "metadata_only"
        if legacy is not None:
            status = "archived" if text.strip() else "text_unavailable"
        item = dict(
            id=_id(),
            revision_id=_id(),
            title=title,
            filename=filename,
            primary_topic=primary,
            media_type=media_type or "application/octet-stream",
            origin=origin,
            origin_url=origin_url,
            visibility=visibility,
            license_status=license_status,
            created_at=ts,
            updated_at=ts,
            status=status,
            trust_tier="archived_vault",
            verification_state="unverified",
            summary=text[:240],
            excerpt=None,
            size_bytes=len(data),
            source_sha256=source_hash,
            start_line=None,
            end_line=None,
        )
        if extraction is not None:
            item["extraction"] = extraction
        # 主专题永远占首位：没有显式专题时写同名默认专题行，画像覆盖与检索合并都以专题行为准。
        selected = selected or [primary]
        item["topics"] = selected
        if legacy is not None:
            item.update(legacy=dict(legacy, migrated_at=ts),
                        created_at=legacy["created_at"], updated_at=legacy["updated_at"])
            ts = item["updated_at"]
        with self.connection(write=True) as db:
            primary, primary_dom = self._resolve_topic(db, primary, domain)
            self._ensure_topic_bindings(db, selected, domain_hint=domain, fallback_domain=primary_dom)
            existing = db.execute(
                "SELECT id FROM items WHERE source_hash=? AND primary_topic=?",
                (source_hash, primary),
            ).fetchone()
            if existing:
                current = self._item(db, existing[0])
                if reject_withdrawn and self._inert(json.loads(current["metadata"])):
                    raise WorkspaceError("这份资料此前已撤回授权，未重新入库；如需重新使用，请先在资料列表删除原记录", 409)
                item = self._imported_item(db, existing[0], selected)
                if text.strip() and current["text_hash"] == hashlib.sha256(b"").hexdigest():
                    item = self.upgrade_item_text(existing[0], text_hash=text_hash, text=text,
                                                  source_hash=source_hash, extraction=extraction, db=db) or item
            else:
                db.execute(
                    "INSERT INTO items(id,revision_id,source_hash,primary_topic,updated_at,trust_tier,anchor_confidence) VALUES (?,?,?,?,?,?,?)",
                    (item["id"], item["revision_id"], source_hash, primary, ts, "archived_vault", "exact"),
                )
                db.execute(
                    "INSERT INTO item_revisions VALUES (?,?,?,?)",
                    (item["revision_id"], item["id"], _json(item), text_hash),
                )
                self._write_topic_rows(db, item["id"], selected, ts)
            if on_imported is not None:
                on_imported(db, item)
        self.sync_search(item_id=item["id"])
        return item

    def review_item(
        self, item_id: str, *, revision_id: str, excerpt: str
    ) -> dict[str, Any]:
        if not excerpt.strip() or len(excerpt) > 20_000:
            raise WorkspaceError("请提供不超过20000字符的精确摘录")
        with self.connection() as db:
            row = self._item(db, item_id)
        item = json.loads(row["metadata"])
        if item["revision_id"] != revision_id:
            raise WorkspaceError("资料版本已变更，请刷新后核对", 409)
        if item.get("withdrawn") or item.get("status") == "withdrawn":
            raise WorkspaceError("资料已撤回授权", 409)
        if item.get("origin") == "feed_metadata":
            raise WorkspaceError("这条记录是来源线索。核对摘录前请导入原始资料", 422)
        self.read_object(item["source_sha256"])
        text = self.read_object(row["text_hash"]).decode("utf-8")
        start = text.find(excerpt)
        if start < 0:
            raise WorkspaceError("摘录不是当前版本抽取文本的精确子串", 422)
        item.update(
            revision_id=_id(),
            updated_at=_now(),
            status="excerpt_reviewed",
            trust_tier="human_verified",
            verification_state="human_verified",
            excerpt=excerpt,
            start_line=text.count("\n", 0, start) + 1,
            end_line=text.count("\n", 0, start + len(excerpt) - 1) + 1,
        )
        with self.connection(write=True) as db:
            if self._item(db, item_id)["revision_id"] != revision_id:
                raise WorkspaceError("资料版本已变更，请刷新后核对", 409)
            db.execute(
                "INSERT INTO item_revisions VALUES (?,?,?,?)",
                (item["revision_id"], item_id, _json(item), row["text_hash"]),
            )
            db.execute(
                "UPDATE items SET revision_id=?,updated_at=?,trust_tier='human_verified' WHERE id=?",
                (item["revision_id"], item["updated_at"], item_id),
            )
            self._migrate_curation_revision(db, item_id, item["revision_id"])
        self.sync_search(item_id=item_id)
        return item

    def _store_extraction(self, extraction: dict[str, Any] | None) -> dict[str, Any] | None:
        if extraction is None:
            return None
        compact = dict(extraction)
        positions = {key: compact.pop(key) for key in ("page_offsets", "blocks", "tables") if key in compact}
        if positions:
            compact["structure_hash"] = self.write_object(_json(positions).encode("utf-8"))
        return compact

    @staticmethod
    def _human_verified(meta: dict[str, Any]) -> bool:
        if meta.get("verification_state"):
            return meta["verification_state"] == "human_verified"
        return meta.get("status") == "excerpt_reviewed" or (
            meta.get("trust_tier") == "human_verified"
            and meta.get("status") not in ("pending_review", "metadata_only", "archived", "text_unavailable")
        )

    def upgrade_item_text(
        self, item_id: str, *, text_hash: str, summary: str | None = None,
        source_hash: str | None = None, text_origin: str = "reading_full_text",
        extraction: dict[str, Any] | None = None, text: str | None = None,
        expected_revision: str | None = None, sync_index: bool = True,
        db: sqlite3.Connection | None = None,
    ) -> dict[str, Any] | None:
        """追加不可变修订；新正文必须重新接地核验，历史凭据保持原版本。"""
        body = text if text is not None else self.read_object(text_hash).decode("utf-8")
        if text is not None and hashlib.sha256(text.encode("utf-8")).hexdigest() != text_hash:
            raise WorkspaceError("正文与引用哈希不一致", 409)
        extraction = self._store_extraction(extraction)

        def _apply(conn: sqlite3.Connection) -> dict[str, Any] | None:
            row = conn.execute(
                """SELECT i.revision_id, i.source_hash, i.trust_tier, r.text_hash, r.metadata
                   FROM items i JOIN item_revisions r ON r.revision_id=i.revision_id WHERE i.id=?""", (item_id,),
            ).fetchone()
            if row is None:
                return None
            if expected_revision and row["revision_id"] != expected_revision:
                raise WorkspaceError("资料版本已变更，请重试", 409)
            meta = json.loads(row["metadata"])
            if self._inert(meta):
                return None
            if not body.strip() and text_hash != row["text_hash"]:
                return None
            previous_source = meta.get("source_sha256") or row["source_hash"]
            target_source = source_hash or previous_source
            excerpt = meta.get("excerpt")
            pos = body.find(excerpt) if isinstance(excerpt, str) and excerpt.strip() else -1
            human = self._human_verified(meta)
            anchored = meta.get("status") == "ai_anchored"
            verified = human and (pos >= 0 or (not excerpt and text_hash == row["text_hash"]
                                  and meta.get("trust_tier") == "human_verified"))
            tier = "human_verified" if verified else "ai_anchored" if anchored and pos >= 0 else "archived_vault"
            state = tier if tier != "archived_vault" else "unverified"
            if (row["text_hash"] == text_hash and meta.get("source_sha256") == target_source
                    and meta.get("trust_tier") == tier and row["trust_tier"] == tier
                    and meta.get("verification_state") == state
                    and (extraction is None or meta.get("extraction") == extraction)):
                return None
            ts, new_rev = _now(), _id()
            meta.update(captured_source_hash=meta.get("captured_source_hash") or row["source_hash"],
                        source_sha256=target_source, revision_id=new_rev, updated_at=ts,
                        text_origin=text_origin, summary=summary if summary is not None else body[:240],
                        trust_tier=tier, verification_state=state)
            if extraction is not None:
                meta["extraction"] = extraction
            elif text_hash != row["text_hash"] or target_source != previous_source:
                meta.pop("extraction", None)
            if pos >= 0:
                meta.update(start_line=body.count("\n", 0, pos) + 1,
                            end_line=body.count("\n", 0, pos + len(excerpt) - 1) + 1)
            elif excerpt:
                meta.update(excerpt=None, start_line=None, end_line=None)
            if (human or anchored) and tier == "archived_vault" or meta.get("status") in ("metadata_only", "text_unavailable") and body.strip():
                meta["status"] = "pending_review"
            conn.execute("INSERT INTO item_revisions VALUES (?,?,?,?)", (new_rev, item_id, _json(meta), text_hash))
            conn.execute("UPDATE items SET revision_id=?, updated_at=?, trust_tier=? WHERE id=?", (new_rev, ts, tier, item_id))
            self._migrate_curation_revision(conn, item_id, new_rev)
            return meta

        if db is not None:
            return _apply(db)
        with self.connection(write=True) as wdb:
            updated = _apply(wdb)
        if updated is not None and sync_index:
            self.sync_search(item_id=item_id)
        return updated

    @object_writer
    def reconcile_item_texts(self) -> None:
        """信任元数据按批迁移，仅正文变化时读取 CAS；并发冲突保留重试入口。"""
        from . import runlog

        marker, after, failed = "item_text_contract_v1", "", False
        with self.connection() as db:
            if db.execute("SELECT 1 FROM workspace_meta WHERE key=?", (marker,)).fetchone():
                return
            linked = bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reading_item_sources'").fetchone())
        while True:
            with self.connection() as db:
                join = """LEFT JOIN reading_item_sources l ON l.item_id=i.id
                    AND l.item_source_hash=json_extract(r.metadata,'$.source_sha256')
                    LEFT JOIN reading_source_revisions s ON s.id=l.source_id AND s.coverage='full_text'
                    AND s.source_hash<>s.text_hash""" if linked else ""
                capture = ("s.id AS captured_id, s.text_hash AS captured_text, s.source_hash AS captured_source"
                           if linked else "NULL AS captured_text, NULL AS captured_source")
                rows = db.execute(f"""SELECT i.id, i.revision_id, i.trust_tier, r.text_hash, r.metadata, {capture}
                    FROM items i JOIN item_revisions r ON r.revision_id=i.revision_id {join}
                    WHERE i.id>? ORDER BY i.id LIMIT 100""", (after,)).fetchall()
            if not rows:
                break
            trust_updates = []
            for row in rows:
                after = row["id"]
                meta = json.loads(row["metadata"])
                if self._inert(meta):
                    continue
                try:
                    text_hash, source_hash = row["text_hash"], meta.get("source_sha256")
                    changed = row["captured_text"] and (row["captured_text"] != text_hash or row["captured_source"] != source_hash)
                    empty_pdf = text_hash == hashlib.sha256(b"").hexdigest() and meta.get("media_type") == "application/pdf"
                    if not changed and not empty_pdf:
                        human = self._human_verified(meta)
                        tier = "human_verified" if human else "ai_anchored" if meta.get("status") == "ai_anchored" else "archived_vault"
                        state = tier if tier != "archived_vault" else "unverified"
                        if row["trust_tier"] != tier or meta.get("trust_tier") != tier or meta.get("verification_state") != state:
                            meta.update(revision_id=_id(), trust_tier=tier, verification_state=state)
                            trust_updates.append((row, meta))
                        continue
                    if changed:
                        self.read_object(row["captured_source"])
                        text_hash, source_hash = row["captured_text"], row["captured_source"]
                    body = self.read_object(text_hash).decode("utf-8")
                    extraction = None
                    if not body.strip() and meta.get("media_type") == "application/pdf":
                        from mica.ingest.doc_extract import extract_pdf_structured
                        result = extract_pdf_structured(self.read_object(source_hash))
                        body, extraction = result.text, result.metadata
                        text_hash = self.write_object(body.encode("utf-8"))
                        extraction = self._store_extraction(extraction)
                    with self.connection(write=True) as db:
                        updated = self.upgrade_item_text(row["id"], text_hash=text_hash, text=body, source_hash=source_hash,
                                                         extraction=extraction, expected_revision=row["revision_id"], db=db)
                        if updated and changed and text_hash == row["captured_text"]:
                            db.execute("""INSERT OR IGNORE INTO reading_item_sources(item_id,item_source_hash,source_id)
                                          VALUES (?,?,?)""", (row["id"], source_hash, row["captured_id"]))
                except (WorkspaceError, UnicodeError) as exc:
                    runlog.log("WORKSPACE", "reconcile_text", "deferred", item=row["id"], error=type(exc).__name__)
                    failed = True
            if trust_updates:
                with self.connection(write=True) as db:
                    for row, meta in trust_updates:
                        current = db.execute("SELECT revision_id FROM items WHERE id=?", (row["id"],)).fetchone()
                        if not current or current[0] != row["revision_id"]:
                            failed = True
                            continue
                        db.execute("INSERT INTO item_revisions VALUES (?,?,?,?)", (meta["revision_id"], row["id"], _json(meta), row["text_hash"]))
                        db.execute("UPDATE items SET revision_id=?, trust_tier=? WHERE id=?", (meta["revision_id"], meta["trust_tier"], row["id"]))
                        self._migrate_curation_revision(db, row["id"], meta["revision_id"])
            if len(rows) < 100:
                break
        if not failed:
            with self.connection(write=True) as db:
                db.execute("INSERT OR IGNORE INTO workspace_meta(key,value) VALUES (?,?)", (marker, "1"))

    @object_writer
    def import_anchored_item(
        self,
        *,
        filename: str,
        title: str,
        domain: str,
        data: bytes,
        text: str,
        excerpt: str,
        origin_url: str | None = None,
        anchor_confidence: str = "exact",
        topics: list[str] | None = None,
        media_type: str = "text/plain",
    ) -> dict[str, Any]:
        """一键 L2 沉淀：写入原文快照并自动计算精确摘录起止行号（免除人工复制摘录）。"""
        selected = self.clean_topics(topics) if topics is not None else []
        filename, title, domain = filename.strip(), title.strip(), domain.strip()
        primary = selected[0] if selected else domain  # 未选专题进该领域同名默认专题
        if not filename or not title or not primary:
            raise WorkspaceError("文件名、标题与专题不能为空", 422)
        if anchor_confidence not in ("exact", "fuzzy"):
            anchor_confidence = "exact"
        text_bytes = text.encode("utf-8")
        if len(data) > max_source_bytes():
            raise source_too_large(len(data))
        if len(text_bytes) > MAX_TEXT_BYTES:
            raise WorkspaceError("资料超过本地导入上限", 413)
        start = text.find(excerpt) if excerpt.strip() else -1
        if start < 0:
            raise WorkspaceError("自动锚定的摘录不是当前文本子串", 422)
        start_line = text.count("\n", 0, start) + 1
        end_line = text.count("\n", 0, start + len(excerpt) - 1) + 1
        source_hash = self.write_object(data)
        text_hash = self.write_object(text_bytes)
        ts = _now()
        item = dict(
            id=_id(),
            revision_id=_id(),
            title=title[:500],
            filename=filename[:500],
            primary_topic=primary[:500],
            media_type=media_type,
            origin="signal_snapshot",
            origin_url=origin_url,
            visibility="public_source",
            license_status="public_source",
            created_at=ts,
            updated_at=ts,
            status="ai_anchored",
            trust_tier="ai_anchored",
            verification_state="ai_anchored",
            anchor_confidence=anchor_confidence,
            summary=text[:240],
            excerpt=excerpt,
            size_bytes=len(data),
            source_sha256=source_hash,
            start_line=start_line,
            end_line=end_line,
        )
        selected = selected or [primary]  # 主专题永远占首位
        item["topics"] = selected
        with self.connection(write=True) as db:
            primary, primary_dom = self._resolve_topic(db, primary, domain)
            self._ensure_topic_bindings(db, selected, domain_hint=domain, fallback_domain=primary_dom)
            existing = db.execute(
                "SELECT id FROM items WHERE source_hash=? AND primary_topic=?",
                (source_hash, primary[:500]),
            ).fetchone()
            if existing:
                return self._imported_item(db, existing[0], selected)
            db.execute(
                "INSERT INTO items(id,revision_id,source_hash,primary_topic,updated_at,trust_tier,anchor_confidence) VALUES (?,?,?,?,?,?,?)",
                (
                    item["id"],
                    item["revision_id"],
                    source_hash,
                    primary[:500],
                    ts,
                    "ai_anchored",
                    anchor_confidence,
                ),
            )
            db.execute(
                "INSERT INTO item_revisions VALUES (?,?,?,?)",
                (item["revision_id"], item["id"], _json(item), text_hash),
            )
            self._write_topic_rows(db, item["id"], selected, ts)
        self.sync_search(item_id=item["id"])
        return item

    @staticmethod
    def _delete_pages_in_tx(
        db: sqlite3.Connection, tables: set[str], page_ids: list[str]
    ) -> None:
        if not page_ids or "knowledge_pages" not in tables:
            return
        ph = ",".join("?" for _ in page_ids)
        rev_ids = (
            [
                r[0]
                for r in db.execute(
                    f"SELECT revision_id FROM knowledge_revisions WHERE page_id IN ({ph})",
                    page_ids,
                ).fetchall()
            ]
            if "knowledge_revisions" in tables
            else []
        )
        if "knowledge_claims" in tables:
            db.execute(f"DELETE FROM knowledge_claims WHERE page_id IN ({ph})", page_ids)
        if "impact_notices" in tables:
            db.execute(f"DELETE FROM impact_notices WHERE page_id IN ({ph})", page_ids)
        if "output_claim_refs" in tables:
            db.execute(f"DELETE FROM output_claim_refs WHERE page_id IN ({ph})", page_ids)
        if "domain_branches" in tables:
            db.execute(
                f"UPDATE domain_branches SET baseline_page_id=NULL WHERE baseline_page_id IN ({ph})",
                page_ids,
            )
        if "signal_clusters" in tables:
            db.execute(
                f"UPDATE signal_clusters SET conflict_page_id=NULL WHERE conflict_page_id IN ({ph})",
                page_ids,
            )
        if rev_ids and "knowledge_requests" in tables:
            rph = ",".join("?" for _ in rev_ids)
            db.execute(
                f"DELETE FROM knowledge_requests WHERE revision_id IN ({rph})", rev_ids
            )
        if "knowledge_revisions" in tables:
            db.execute(f"DELETE FROM knowledge_revisions WHERE page_id IN ({ph})", page_ids)
        db.execute(f"DELETE FROM knowledge_pages WHERE id IN ({ph})", page_ids)

    @staticmethod
    def clean_topics(topics: list[str]) -> list[str]:
        clean: list[str] = []
        seen: set[str] = set()
        for raw in topics:
            if not isinstance(raw, str):
                continue
            t = raw.strip()[:80]
            if t and t not in seen:
                seen.add(t)
                clean.append(t)
            if len(clean) >= 12:
                break
        if not clean:
            raise WorkspaceError("请至少保留一个专题标签", 422)
        return clean

    def update_item_topics(self, item_id: str, *, topics: list[str], domain: str = "") -> dict[str, Any]:
        clean = self.clean_topics(topics)
        with self.connection(write=True) as db:
            meta = self._imported_item(db, item_id, clean, domain_hint=domain)
        self.sync_search(item_id=item_id, reconcile=True)
        return meta

    def update_item_visibility(self, item_id: str, *, visibility: str) -> dict[str, Any]:
        if visibility not in ("local_only", "public_source"):
            raise WorkspaceError("资料可见性取值无效")
        with self.connection(write=True) as db:
            meta = json.loads(self._item(db, item_id)["metadata"])
            if meta.get("visibility") == visibility:
                return meta
            ts = _now()
            meta.update(visibility=visibility, updated_at=ts)
            db.execute("UPDATE item_revisions SET metadata=? WHERE revision_id=?", (_json(meta), meta["revision_id"]))
            if visibility == "local_only":
                catalog.invalidate_item_derivations(db, item_id)
            # 派生知识页随源资料声明同步：可见性是其从本条资料继承的严格化结果
            if self._knowledge_tables(db):
                pages = db.execute(
                    """SELECT kp.revision_id, kr.metadata FROM knowledge_pages kp
                       JOIN knowledge_revisions kr ON kr.revision_id=kp.revision_id
                       WHERE json_extract(kr.metadata,'$.source_item_id')=? AND json_extract(kr.metadata,'$.visibility')<>?""",
                    (item_id, visibility),
                ).fetchall()
                for page in pages:
                    page_meta = json.loads(page["metadata"])
                    page_meta.update(visibility=visibility, updated_at=ts)
                    db.execute("UPDATE knowledge_revisions SET metadata=? WHERE revision_id=?",
                               (_json(page_meta), page["revision_id"]))
        self.sync_search(item_id=item_id, reconcile=True)
        return meta

    @staticmethod
    def _write_topic_rows(db: sqlite3.Connection, item_id: str, topics: list[str], ts: str) -> None:
        db.executemany(
            "INSERT INTO item_topics(item_id,topic,is_primary,created_at) VALUES (?,?,?,?)",
            ((item_id, topic, int(index == 0), ts) for index, topic in enumerate(topics)),
        )

    def _resolve_topic(self, db: sqlite3.Connection, topic: str, domain: str) -> tuple[str, str]:
        """专题必须挂领域：已绑定用原绑定；新专题绑定到给定领域（缺省同名）。"""
        topic = (topic or "未分类").strip()[:80] or "未分类"
        domain = (domain or topic).strip()[:500] or "未分类"
        row = db.execute("SELECT domain FROM library_topics WHERE topic=?", (topic,)).fetchone()
        if row is not None:
            return topic, str(row[0])
        db.execute("INSERT OR IGNORE INTO library_topics VALUES (?,?,?)", (topic, domain, _now()))
        return topic, domain

    def _ensure_topic_bindings(
        self, db: sqlite3.Connection, topics: list[str], *, domain_hint: str, fallback_domain: str,
    ) -> None:
        """给未绑定的专题落绑定：优先提示领域，其次主专题的领域；已有绑定不动。"""
        for t in topics:
            if db.execute("SELECT 1 FROM library_topics WHERE topic=?", (t,)).fetchone() is not None:
                continue
            bound = ((domain_hint or "").strip() or (fallback_domain or "").strip() or t)[:500]
            db.execute("INSERT OR IGNORE INTO library_topics VALUES (?,?,?)", (t, bound, _now()))

    def ensure_default_topics(self, domains: list[str]) -> None:
        """画像生效：每个领域默认建一个同名专题，未选专题的资料进这里。"""
        clean = [str(d).strip()[:80] for d in domains if str(d).strip()][:12]
        if not clean:
            return
        ts = _now()
        with self.connection(write=True) as db:
            for dom in clean:
                db.execute("INSERT OR IGNORE INTO library_topics VALUES (?,?,?)", (dom, dom, ts))

    @staticmethod
    def _topic_bound_domain(db: sqlite3.Connection, topic: object) -> str:
        if not topic:
            return ""
        row = db.execute("SELECT domain FROM library_topics WHERE topic=?", (str(topic),)).fetchone()
        return str(row[0]) if row else ""

    def _imported_item(
        self, db: sqlite3.Connection, item_id: str, topics: list[str], *, domain_hint: str = "",
    ) -> dict[str, Any]:
        row = self._item(db, item_id)
        meta = json.loads(row["metadata"])
        if not topics or meta.get("topics") == topics:
            return meta
        primary, ts = topics[0], _now()
        current_primary = str(meta.get("primary_topic") or "")
        crow = (
            db.execute("SELECT domain FROM library_topics WHERE topic=?", (current_primary,)).fetchone()
            if current_primary else None
        )
        self._ensure_topic_bindings(db, topics, domain_hint=domain_hint, fallback_domain=str(crow[0]) if crow else "")
        if primary != current_primary:
            conflict = db.execute(
                "SELECT id FROM items WHERE source_hash=? AND primary_topic=? AND id<>?",
                (meta["source_sha256"], primary, item_id),
            ).fetchone()
            if conflict is not None:
                raise WorkspaceError(f"专题「{primary}」下已存在相同原文资料", 409)
        meta.update(primary_topic=primary, topics=topics, updated_at=ts)
        db.execute("UPDATE items SET primary_topic=?, updated_at=? WHERE id=?", (primary, ts, item_id))
        db.execute("UPDATE item_revisions SET metadata=? WHERE revision_id=?", (_json(meta), meta["revision_id"]))
        db.execute("DELETE FROM item_topics WHERE item_id=?", (item_id,))
        self._write_topic_rows(db, item_id, topics, ts)

        if self._knowledge_tables(db):
            linked = db.execute(
                """SELECT kp.id, kp.revision_id, kr.metadata
                   FROM knowledge_pages kp
                   JOIN knowledge_revisions kr ON kr.revision_id=kp.revision_id
                   WHERE json_extract(kr.metadata,'$.source_item_id')=?""",
                (item_id,),
            )
            for page in linked:
                page_meta = json.loads(page["metadata"])
                page_meta.update(primary_topic=primary, topics=topics, updated_at=ts)
                db.execute("UPDATE knowledge_pages SET primary_topic=? WHERE id=?", (primary, page["id"]))
                db.execute("UPDATE knowledge_revisions SET metadata=? WHERE revision_id=?",
                           (_json(page_meta), page["revision_id"]))
        return meta

    def rename_library_topic(self, topic: str, *, new_topic: str) -> dict[str, Any]:
        """整专题重命名：改写条目主专题/标签与检索索引，独立知识页一并跟进。"""
        old = (topic or "").strip()
        if not old:
            raise WorkspaceError("原专题名不能为空", 422)
        new = self.clean_topics([new_topic])[0]
        if new == old:
            return {"topic": old, "new_topic": new, "items": 0, "skipped_items": 0, "pages": 0}
        renamed_items: set[str] = set()
        skipped_items: set[str] = set()
        pages = 0
        with self.connection(write=True) as db:
            item_rows = db.execute(
                """SELECT i.id AS item_id, ir.metadata AS metadata FROM items i
                   JOIN item_revisions ir ON ir.revision_id=i.revision_id
                   WHERE i.primary_topic=? OR EXISTS (
                       SELECT 1 FROM item_topics it WHERE it.item_id=i.id AND it.topic=?)""",
                (old, old),
            ).fetchall()
            for row in item_rows:
                meta = json.loads(row["metadata"])
                topics = [new if t == old else t for t in (meta.get("topics") or [meta.get("primary_topic") or old])]
                if new not in topics:
                    topics.append(new)  # 仅以标签挂在旧专题上的条目也要跟进新名
                try:
                    self._imported_item(db, row["item_id"], self.clean_topics(topics))
                except WorkspaceError as exc:
                    if exc.status != 409:
                        raise
                    skipped_items.add(row["item_id"])
                    continue
                renamed_items.add(row["item_id"])
            if not self._knowledge_tables(db):
                page_rows = []
            else:
                page_rows = db.execute(
                    """SELECT kp.id AS page_id, kp.revision_id AS revision_id, kr.metadata AS metadata
                       FROM knowledge_pages kp JOIN knowledge_revisions kr ON kr.revision_id=kp.revision_id
                       WHERE kp.primary_topic=? OR kr.metadata LIKE ?""",
                    (old, f'%"{old}"%'),
                ).fetchall()
            ts = _now()
            for row in page_rows:
                entry = json.loads(row["metadata"])
                source_item_id = entry.get("source_item_id")
                if source_item_id in renamed_items or source_item_id in skipped_items:
                    continue
                if entry.get("primary_topic") != old and old not in (entry.get("topics") or []):
                    continue  # LIKE 预筛的误报
                entry["topics"] = self.clean_topics([new if t == old else t for t in (entry.get("topics") or [entry.get("primary_topic") or old])])
                if entry.get("primary_topic") == old:
                    entry["primary_topic"] = new
                entry["updated_at"] = ts
                entry.pop("seq", None)
                db.execute("UPDATE knowledge_pages SET primary_topic=? WHERE id=? AND primary_topic=?", (new, row["page_id"], old))
                db.execute(
                    "UPDATE knowledge_revisions SET metadata=? WHERE revision_id=?",
                    (_json(entry), row["revision_id"]),
                )
                pages += 1
            # 绑定跟随改名；合并到已有专题时，仍有资料挂在旧名（撞车跳过的）则保留旧绑定，否则删除。
            if db.execute("SELECT 1 FROM library_topics WHERE topic=?", (new,)).fetchone():
                still = db.execute(
                    """SELECT 1 FROM items i WHERE i.primary_topic=? OR EXISTS (
                         SELECT 1 FROM item_topics it WHERE it.item_id=i.id AND it.topic=?) LIMIT 1""",
                    (old, old),
                ).fetchone()
                if still is None:
                    db.execute("DELETE FROM library_topics WHERE topic=?", (old,))
            else:
                db.execute("UPDATE library_topics SET topic=? WHERE topic=?", (new, old))
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='topic_column_suggest_cache'").fetchone():
                db.execute("DELETE FROM topic_column_suggest_cache WHERE column_name IN (?,?)", (old, new))
            if not db.execute("SELECT 1 FROM library_topics WHERE topic=?", (old,)).fetchone():
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='domain_branches'").fetchone():
                    db.execute("UPDATE domain_branches SET column_name=? WHERE column_name=?", (new, old))
                db.execute("UPDATE user_notes SET topic=? WHERE topic=?", (new, old))
                try:
                    db.execute("UPDATE item_groups SET topic=? WHERE topic=?", (new, old))
                except sqlite3.IntegrityError as exc:
                    raise WorkspaceError("目标专栏存在同名分组，请先重命名分组", 409) from exc
        if renamed_items or pages:
            self.sync_search(reconcile=True)
        return {"topic": old, "new_topic": new, "items": len(renamed_items), "skipped_items": len(skipped_items), "pages": pages}

    def list_library_topics(self) -> list[dict[str, str]]:
        """专题清单即绑定表：每个专题带所属领域，未分类不入清单。"""
        with self.connection() as db:
            rows = db.execute("SELECT topic, domain FROM library_topics ORDER BY topic COLLATE NOCASE").fetchall()
            return [{"topic": r["topic"], "domain": r["domain"]} for r in rows if r["topic"] and r["topic"] != "未分类"]

    @staticmethod
    def _active_profile_domains(db: sqlite3.Connection) -> list[str]:
        """当前生效（无则草稿）画像的领域清单，供专题绑定与回填使用。"""
        for table in ("profile_active", "profile_draft"):
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is None:
                continue
            row = db.execute(
                f"SELECT payload FROM profile_configs WHERE revision_id=(SELECT revision_id FROM {table} WHERE id=1)"
            ).fetchone()
            if row is None:
                continue
            try:
                domains = (json.loads(row[0]).get("profile") or {}).get("domains") or []
            except ValueError:
                continue
            clean = [str(d).strip() for d in domains if str(d).strip()]
            if clean:
                return clean
        return []

    def _migrate_topic_bindings(self, db: sqlite3.Connection, tables: set[str]) -> None:
        """v2 一次性回填：画像领域各建同名专题；存量专题按来源记录反查领域，查不到归首个领域。"""
        domains = self._active_profile_domains(db)
        ts = _now()
        for dom in domains:
            db.execute("INSERT OR IGNORE INTO library_topics VALUES (?,?,?)", (dom, dom, ts))
        names = {
            str(r[0] or "").strip()
            for r in db.execute(f"SELECT primary_topic FROM items i {catalog.JOIN} WHERE {catalog.SCOPES['active']}")
        }
        if "item_topics" in tables:
            names |= {str(r[0] or "").strip() for r in db.execute("SELECT topic FROM item_topics")}
        names -= {"", "未分类"}
        if not names:
            return
        dom_set = set(domains)
        votes: dict[str, dict[str, int]] = {}

        def _vote(topic: str, dom: str) -> None:
            if topic in names and dom in dom_set:
                votes.setdefault(topic, {})
                votes[topic][dom] = votes[topic].get(dom, 0) + 1

        cluster_dom: dict[str, str] = {}
        if "signal_clusters" in tables:
            cluster_dom = {
                str(r[0]): str(r[1] or "").strip()
                for r in db.execute("SELECT kept_item_id, domain FROM signal_clusters WHERE kept_item_id IS NOT NULL")
            }
        url_dom: dict[str, dict[str, int]] = {}
        if {"feed_candidates", "feed_sources"} <= tables:
            for r in db.execute(
                "SELECT fc.url AS url, fs.domain AS domain FROM feed_candidates fc"
                " JOIN feed_sources fs ON fs.id=fc.source_id WHERE fc.url<>''"
            ):
                dom = str(r["domain"] or "").strip()
                if dom in dom_set:
                    bucket = url_dom.setdefault(str(r["url"]), {})
                    bucket[dom] = bucket.get(dom, 0) + 1
        if cluster_dom or url_dom:
            item_topics_map: dict[str, set[str]] = {}
            if "item_topics" in tables:
                for r in db.execute("SELECT item_id, TRIM(topic) AS topic FROM item_topics"):
                    item_topics_map.setdefault(str(r["item_id"]), set()).add(str(r["topic"] or "").strip())
            for r in db.execute(f"SELECT i.id, TRIM(i.primary_topic) AS topic FROM items i {catalog.JOIN} WHERE {catalog.SCOPES['active']}"):
                item_topics_map.setdefault(str(r["id"]), set()).add(str(r["topic"] or "").strip())
            for iid, tops in item_topics_map.items():
                dom = cluster_dom.get(iid, "")
                if dom:
                    for t in tops:
                        _vote(t, dom)
                    continue
                if not url_dom:
                    continue
                row = db.execute(
                    "SELECT json_extract(metadata,'$.origin_url') FROM item_revisions"
                    " WHERE revision_id=(SELECT revision_id FROM items WHERE id=?)",
                    (iid,),
                ).fetchone()
                for dom in (url_dom.get(str(row[0] or "").strip()) or {}):
                    for t in tops:
                        _vote(t, dom)
        for topic in sorted(names):
            cands = votes.get(topic) or {}
            dom = max(cands, key=lambda d: cands[d]) if cands else (domains[0] if domains else "")
            if dom:
                db.execute("INSERT OR IGNORE INTO library_topics VALUES (?,?,?)", (topic, dom, ts))
        # 只有主专题、没有专题行的存量条目补一行
        if "item_topics" in tables:
            for r in db.execute(
                f"SELECT i.id, TRIM(i.primary_topic) AS topic FROM items i {catalog.JOIN} WHERE {catalog.SCOPES['active']}"
            ).fetchall():
                topic = str(r["topic"] or "").strip()
                if topic and db.execute(
                    "SELECT 1 FROM item_topics WHERE item_id=? AND topic=?", (r["id"], topic)
                ).fetchone() is None:
                    db.execute("INSERT OR IGNORE INTO item_topics VALUES (?,?,1,?)", (r["id"], topic, ts))

    @staticmethod
    def anchored_items_by_url(db: sqlite3.Connection, urls: list[str]) -> dict[str, str]:
        urls = list(dict.fromkeys(url for url in urls if url))
        if not urls:
            return {}
        placeholders = ",".join("?" for _ in urls)
        matches = db.execute(
            f"""SELECT i.id, json_extract(r.metadata,'$.origin_url') AS url
                FROM items i JOIN item_revisions r ON r.revision_id=i.revision_id
                WHERE json_extract(r.metadata,'$.origin')='signal_snapshot'
                  AND (json_extract(r.metadata,'$.filename') GLOB 'signal-*.*'
                       OR json_extract(r.metadata,'$.filename') GLOB 'candidate-*.*')
                  AND json_extract(r.metadata,'$.origin_url') IN ({placeholders})
                ORDER BY i.updated_at DESC, i.id""",
            urls,
        )
        items: dict[str, str] = {}
        for row in matches:
            items.setdefault(row["url"], row["id"])
        return items

    # ---- 智库资料分组与改名（按专栏隔离）----
    def list_item_groups(self, topic: str = "") -> list[dict[str, Any]]:
        dom = (topic or "").strip()
        with self.connection() as db:
            if dom:
                rows = db.execute(
                    "SELECT * FROM item_groups WHERE topic=? ORDER BY created_at,name",
                    (dom,),
                ).fetchall()
                counts = {
                    r[0]: r[1]
                    for r in db.execute(
                        "SELECT group_id, COUNT(*) FROM items WHERE group_id<>'' AND primary_topic=? GROUP BY group_id",
                        (dom,),
                    ).fetchall()
                }
            else:
                rows = db.execute("SELECT * FROM item_groups ORDER BY created_at,name").fetchall()
                counts = {
                    r[0]: r[1]
                    for r in db.execute(
                        "SELECT group_id, COUNT(*) FROM items WHERE group_id<>'' GROUP BY group_id"
                    ).fetchall()
                }
        return [
            {"id": r["id"], "name": r["name"], "topic": r["topic"], "count": counts.get(r["id"], 0)}
            for r in rows
        ]

    def create_item_group(self, name: str, topic: str = "") -> dict[str, Any]:
        name = name.strip()
        dom = (topic or "").strip()
        if not name or len(name) > 60:
            raise WorkspaceError("分组名须为1至60字符", 422)
        gid = _id()
        with self.connection(write=True) as db:
            if db.execute(
                "SELECT 1 FROM item_groups WHERE topic=? AND name=?",
                (dom, name),
            ).fetchone():
                raise WorkspaceError("当前专栏下同名分组已存在", 409)
            db.execute(
                "INSERT INTO item_groups (id, name, topic, created_at) VALUES (?,?,?,?)",
                (gid, name, dom, _now()),
            )
        return {"id": gid, "name": name, "topic": dom, "count": 0}

    def rename_item_group(self, group_id: str, name: str) -> dict[str, Any]:
        name = name.strip()
        if not name or len(name) > 60:
            raise WorkspaceError("分组名须为1至60字符", 422)
        with self.connection(write=True) as db:
            row = db.execute("SELECT topic FROM item_groups WHERE id=?", (group_id,)).fetchone()
            if not row:
                raise WorkspaceError("分组不存在", 404)
            if db.execute(
                "SELECT 1 FROM item_groups WHERE topic=? AND name=? AND id<>?",
                (row["topic"], name, group_id),
            ).fetchone():
                raise WorkspaceError("当前专栏下同名分组已存在", 409)
            db.execute("UPDATE item_groups SET name=? WHERE id=?", (name, group_id))
        return {"id": group_id, "name": name}

    def delete_item_group(self, group_id: str) -> dict[str, Any]:
        with self.connection(write=True) as db:
            if not db.execute("SELECT 1 FROM item_groups WHERE id=?", (group_id,)).fetchone():
                raise WorkspaceError("分组不存在", 404)
            db.execute("DELETE FROM item_groups WHERE id=?", (group_id,))
            db.execute("UPDATE items SET group_id='' WHERE group_id=?", (group_id,))
        return {"deleted": group_id}

    def set_item_group(self, item_id: str, group_id: str) -> dict[str, Any]:
        with self.connection(write=True) as db:
            self._item(db, item_id)
            if group_id and not db.execute(
                "SELECT 1 FROM item_groups WHERE id=?", (group_id,)
            ).fetchone():
                raise WorkspaceError("分组不存在", 404)
            db.execute("UPDATE items SET group_id=? WHERE id=?", (group_id or "", item_id))
        return {"item_id": item_id, "group_id": group_id or ""}

    def rename_item_title(self, item_id: str, title: str) -> dict[str, Any]:
        title = title.strip()
        if not title or len(title) > 500:
            raise WorkspaceError("标题须为1至500字符", 422)
        with self.connection(write=True) as db:
            row = self._item(db, item_id)
            meta = json.loads(row["metadata"])
            meta["title"] = title
            meta["updated_at"] = _now()
            db.execute(
                "UPDATE item_revisions SET metadata=? WHERE revision_id=?",
                (_json(meta), row["revision_id"]),
            )
            db.execute("UPDATE items SET updated_at=? WHERE id=?", (_now(), item_id))
        self.sync_search(item_id=item_id)
        return {"item": meta}

    def delete_item(self, item_id: str) -> dict[str, Any]:
        with self.connection(write=True) as db:
            self._item(db, item_id)
            rev_ids = [
                r[0]
                for r in db.execute(
                    "SELECT revision_id FROM item_revisions WHERE item_id=?",
                    (item_id,),
                ).fetchall()
            ]
            tables = {
                r[0]
                for r in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            linked_page_ids: list[str] = []
            if {"knowledge_pages", "knowledge_revisions"} <= tables:
                linked_page_ids = [
                    r[0]
                    for r in db.execute(
                        """SELECT DISTINCT kp.id FROM knowledge_pages kp
                           JOIN knowledge_revisions kr ON kr.revision_id=kp.revision_id
                           WHERE json_extract(kr.metadata,'$.source_item_id')=?""",
                        (item_id,),
                    ).fetchall()
                ]
                self._delete_pages_in_tx(db, tables, linked_page_ids)

            if "library_curation" in tables:
                db.execute(
                    "DELETE FROM library_curation WHERE item_id=? OR canonical_item_id=?",
                    (item_id, item_id),
                )
            if "material_briefs" in tables:
                db.execute("DELETE FROM material_briefs WHERE item_id=?", (item_id,))
            if "item_topics" in tables:
                db.execute("DELETE FROM item_topics WHERE item_id=?", (item_id,))
            if rev_ids and "output_revisions" in tables:
                rph = ",".join("?" for _ in rev_ids)
                db.execute(
                    f"UPDATE output_revisions SET source_revision_id=NULL WHERE source_revision_id IN ({rph})",
                    rev_ids,
                )
            if "output_claim_refs" in tables:
                db.execute(
                    "DELETE FROM output_claim_refs WHERE evidence_item_id=?",
                    (item_id,),
                )
            if "signal_clusters" in tables:
                db.execute(
                    "UPDATE signal_clusters SET kept_item_id=NULL WHERE kept_item_id=?",
                    (item_id,),
                )
            if "paper_downloads" in tables:
                db.execute(
                    "UPDATE paper_downloads SET item_id=NULL WHERE item_id=?",
                    (item_id,),
                )
            if "delivery_receipts" in tables:
                db.execute("DELETE FROM delivery_receipts WHERE item_id=?", (item_id,))
            db.execute("DELETE FROM item_revisions WHERE item_id=?", (item_id,))
            catalog.invalidate_item_derivations(db, item_id)
            db.execute("DELETE FROM items WHERE id=?", (item_id,))
        self.sync_search(item_id=item_id, reconcile=bool(linked_page_ids))
        return {"deleted": item_id, "deleted_page_ids": linked_page_ids}

    @staticmethod
    def _output_preview(body_text: str) -> tuple[int, str]:
        char_count = len(re.sub(r"\s+", "", body_text))
        lines: list[str] = []
        for raw in body_text.splitlines():
            s = raw.strip()
            if not s or s.startswith("<!--"):
                continue
            s = re.sub(r"^#{1,6}\s+", "", s)
            s = re.sub(r"^[-*+>\d.)\s]+", "", s).strip()
            if s:
                lines.append(s)
            if len(" ".join(lines)) >= 140:
                break
        excerpt = re.sub(r"\s+", " ", " ".join(lines)).strip()[:120]
        return char_count, excerpt

    def list_outputs(self, *, offset: int) -> dict[str, Any]:
        if offset < 0:
            raise WorkspaceError("分页偏移无效")
        with self.connection() as db:
            db.execute("BEGIN")
            total = db.execute("SELECT COUNT(*) FROM outputs").fetchone()[0]
            out_cols = {r[1] for r in db.execute("PRAGMA table_info(outputs)")}
            has_brief_col = "brief_json" in out_cols
            raw_rows = db.execute(
                (
                    "SELECT o.id, o.brief_json, r.metadata, r.body_hash FROM outputs o JOIN output_revisions r ON r.revision_id=o.revision_id ORDER BY o.updated_at DESC,o.id LIMIT ? OFFSET ?"
                    if has_brief_col
                    else "SELECT o.id, r.metadata, r.body_hash FROM outputs o JOIN output_revisions r ON r.revision_id=o.revision_id ORDER BY o.updated_at DESC,o.id LIMIT ? OFFSET ?"
                ),
                (PAGE_SIZE, offset),
            ).fetchall()
            outputs: list[dict[str, Any]] = []
            if raw_rows:
                ids = [r["id"] for r in raw_rows]
                ph = ",".join("?" for _ in ids)
                tables = {
                    r[0]
                    for r in db.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                rev_counts = {
                    r[0]: r[1]
                    for r in db.execute(
                        f"SELECT output_id, COUNT(*) FROM output_revisions WHERE output_id IN ({ph}) GROUP BY output_id",
                        ids,
                    ).fetchall()
                }
                rel_counts = (
                    {
                        r[0]: r[1]
                        for r in db.execute(
                            f"SELECT output_id, COUNT(*) FROM studio_releases WHERE output_id IN ({ph}) GROUP BY output_id",
                            ids,
                        ).fetchall()
                    }
                    if "studio_releases" in tables
                    else {}
                )
                var_counts: dict[str, tuple[int, int]] = {}
                if "channel_variants" in tables:
                    for r in db.execute(
                        f"SELECT output_id, COUNT(*), COALESCE(SUM(CASE WHEN status IN ('published_manually','pushed_to_draft') THEN 1 ELSE 0 END), 0) FROM channel_variants WHERE output_id IN ({ph}) GROUP BY output_id",
                        ids,
                    ).fetchall():
                        var_counts[r[0]] = (r[1], r[2])
                impact_counts = (
                    {
                        r[0]: r[1]
                        for r in db.execute(
                            f"SELECT output_id, COUNT(*) FROM impact_notices WHERE status='open' AND output_id IN ({ph}) GROUP BY output_id",
                            ids,
                        ).fetchall()
                    }
                    if "impact_notices" in tables
                    else {}
                )
                claim_counts = (
                    {
                        r[0]: r[1]
                        for r in db.execute(
                            f"SELECT output_id, COUNT(DISTINCT claim_id) FROM output_claim_refs WHERE output_id IN ({ph}) GROUP BY output_id",
                            ids,
                        ).fetchall()
                    }
                    if "output_claim_refs" in tables
                    else {}
                )
                for r in raw_rows:
                    meta = json.loads(r["metadata"])
                    oid = r["id"]
                    try:
                        body_text = self.read_object(r["body_hash"]).decode("utf-8", errors="ignore")
                        char_count, excerpt = self._output_preview(body_text)
                    except WorkspaceError:
                        char_count, excerpt = 0, ""
                    v_total, v_pub = var_counts.get(oid, (0, 0))
                    wechat_pushed = False
                    ext_count = 0
                    if has_brief_col:
                        try:
                            brief_obj = json.loads(r["brief_json"] or "{}")
                            wd = brief_obj.get("wechat_draft") or {}
                            wechat_pushed = bool(wd.get("media_id") and wd.get("pushed_at"))
                            ed = brief_obj.get("external_drafts")
                            ext_count = len(ed) if isinstance(ed, dict) else 0
                        except ValueError:
                            wechat_pushed = False
                            ext_count = 0
                    meta.setdefault("author_mode", "manual")
                    meta["has_local_source"] = any(ref.get("visibility") == "local_only" for ref in self._resolve_bound_references(db, meta))
                    meta["revision_count"] = rev_counts.get(oid, 1)
                    meta["char_count"] = char_count
                    meta["excerpt"] = excerpt
                    meta["release_count"] = rel_counts.get(oid, 0)
                    meta["variant_count"] = v_total
                    meta["published_count"] = max(v_pub, (1 if wechat_pushed else 0) + ext_count)
                    meta["open_impact_count"] = impact_counts.get(oid, 0)
                    meta["claim_ref_count"] = claim_counts.get(oid, 0)
                    outputs.append(meta)
        return {
            "outputs": outputs,
            "total": total,
            "next_offset": offset + len(outputs)
            if offset + len(outputs) < total
            else None,
        }

    def _resolve_bound_references(
        self, db: sqlite3.Connection, output: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """汇总带入创作平台的参考材料（知识页与原始资料），并补齐领域、可见性与摘要。"""
        out: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        raw_refs = list(output.get("references") or [])
        source_id = str(output.get("source_id") or "").strip()
        covered_items = {
            str(r.get("id") or "")
            for r in raw_refs
            if r.get("type") == "item"
        } | {
            str(r.get("source_item_id") or "")
            for r in raw_refs
            if r.get("source_item_id")
        }
        if source_id and source_id not in covered_items:
            raw_refs.append({"type": "item", "id": source_id})

        for ref in raw_refs:
            ref_type = str(ref.get("type") or "").strip()
            ref_id = str(ref.get("id") or "").strip()
            if ref_type not in ("knowledge_page", "item", "note") or not ref_id:
                continue
            key = (ref_type, ref_id)
            if key in seen:
                continue
            seen.add(key)
            if ref_type == "note":
                row = db.execute("SELECT * FROM user_notes WHERE id=?", (ref_id,)).fetchone()
                if row is not None:
                    out.append(
                        {
                            "type": "note",
                            "id": ref_id,
                            "title": row["title"] or ref.get("title") or "精读笔记",
                            # 政策领域由笔记专题的绑定派生（user_notes.topic 存的是专题名）。
                            "domain": self._topic_bound_domain(db, row["topic"]) or "未分类",
                            "source_item_id": None,
                            "excerpt": str(row["body"] or "")[:300],
                            "trust_tier": "ai_anchored",
                            "visibility": "local_only",
                        }
                    )
                    continue
            elif ref_type == "knowledge_page":
                row = db.execute(
                    """SELECT kr.metadata FROM knowledge_pages kp
                       JOIN knowledge_revisions kr ON kr.revision_id=kp.revision_id WHERE kp.id=?""",
                    (ref_id,),
                ).fetchone()
                if row is not None:
                    meta = json.loads(row["metadata"])
                    sid = meta.get("source_item_id") or ref.get("source_item_id")
                    src_origin, src_url, src_bytes = "", "", 0
                    if sid:
                        srow = db.execute(
                            "SELECT ir.metadata, ir.text_hash FROM items it JOIN item_revisions ir ON ir.revision_id=it.revision_id WHERE it.id=?",
                            (sid,),
                        ).fetchone()
                        if srow is not None:
                            smeta = json.loads(srow["metadata"])
                            src_origin, src_url = str(smeta.get("origin") or ""), str(smeta.get("origin_url") or "")
                            src_bytes = self._object_size(srow["text_hash"])
                    out.append(
                        {
                            "type": "knowledge_page",
                            "id": ref_id,
                            "title": meta.get("title") or ref.get("title") or "未命名知识页",
                            "domain": self._topic_bound_domain(db, meta.get("primary_topic")) or "未分类",
                            "source_item_id": sid,
                            "origin": src_origin,
                            "origin_url": src_url,
                            "text_chars": src_bytes,
                            "excerpt": (meta.get("conditions") or meta.get("excerpt") or ref.get("excerpt") or "")[:300],
                            "trust_tier": meta.get("trust_tier") or "ai_anchored",
                            "visibility": meta.get("visibility") or "local_only",
                        }
                    )
                    continue
            else:
                row = db.execute(
                    """SELECT ir.metadata, ir.text_hash FROM items it
                       JOIN item_revisions ir ON ir.revision_id=it.revision_id WHERE it.id=?""",
                    (ref_id,),
                ).fetchone()
                if row is not None:
                    meta = json.loads(row["metadata"])
                    text_bytes = self._object_size(row["text_hash"])
                    out.append(
                        {
                            "type": "item",
                            "id": ref_id,
                            "title": meta.get("title") or ref.get("title") or "未命名资料",
                            "domain": self._topic_bound_domain(db, meta.get("primary_topic")) or "未分类",
                            "source_item_id": ref_id,
                            "media_type": meta.get("media_type") or "",
                            "origin": str(meta.get("origin") or ""),
                            "origin_url": str(meta.get("origin_url") or ""),
                            "text_chars": text_bytes,
                            "excerpt": (meta.get("summary") or meta.get("excerpt") or ref.get("excerpt") or "")[:300],
                            "trust_tier": meta.get("trust_tier") or "ai_anchored",
                            "visibility": meta.get("visibility") or "local_only",
                        }
                    )
                    continue
            out.append(
                {
                    "type": ref_type,
                    "id": ref_id,
                    "title": ref.get("title") or ("知识页" if ref_type == "knowledge_page" else "资料"),
                    "domain": "未分类",
                    "source_item_id": ref.get("source_item_id"),
                    "excerpt": (ref.get("excerpt") or "")[:300],
                    "trust_tier": "ai_anchored",
                    "visibility": "local_only",
                }
            )
        return out

    def get_output(self, output_id: str) -> dict[str, Any]:
        with self.connection() as db:
            row = self._output(db, output_id)
            res = self._output_response(row)
            res["bound_references"] = self._resolve_bound_references(db, res["output"])
            res["policy_domain"] = single_policy_domain(ref.get("domain") for ref in res["bound_references"])
        return res

    def output_policy_domain(self, db: sqlite3.Connection, metadata: dict[str, Any]) -> str:
        return single_policy_domain(ref.get("domain") for ref in self._resolve_bound_references(db, metadata))

    def _output_response(self, row: sqlite3.Row) -> dict[str, Any]:
        meta = json.loads(row["metadata"])
        meta.setdefault("author_mode", "manual")
        return {
            "output": meta,
            "body": self.read_object(row["body_hash"]).decode("utf-8"),
        }

    @staticmethod
    def _created_revision(
        db: sqlite3.Connection, request_id: str, payload_hash: str
    ) -> sqlite3.Row | None:
        row = db.execute(
            """SELECT r.metadata, r.body_hash, q.payload_hash
               FROM requests q JOIN output_revisions r ON r.revision_id=q.revision_id
               WHERE q.request_id=?""",
            (request_id,),
        ).fetchone()
        if row is not None and row["payload_hash"] != payload_hash:
            raise WorkspaceError("请求标识已用于不同内容", 409)
        return row

    @staticmethod
    def _normalize_output_title(title: str) -> str:
        return " ".join((title or "").strip().split()).casefold()

    @classmethod
    def _existing_output_titles(cls, db: sqlite3.Connection, *, exclude_id: str | None = None) -> set[str]:
        rows = db.execute(
            """SELECT json_extract(r.metadata, '$.title') AS title
               FROM outputs o
               JOIN output_revisions r ON r.output_id = o.id AND r.revision_id = o.revision_id
               WHERE (? IS NULL OR o.id <> ?)""",
            (exclude_id, exclude_id),
        ).fetchall()
        return {
            norm
            for row in rows
            if (norm := cls._normalize_output_title(str(row["title"] or "")))
        }

    @object_writer
    def create_output(
        self,
        *,
        kind: str,
        title: str,
        source_id: str | None,
        request_id: str,
        task_profile: dict[str, Any],
        generated_body: str | None = None,
        generated_title: str | None = None,
        references: list[dict[str, Any]] | None = None,
        author_mode: str = "manual",
        ai_draft_state: str | None = None,
        on_created: Callable[[sqlite3.Connection, dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        words = workspace_words(self)
        title = title.strip()
        explicit_title = bool(title)
        source_id = source_id or None
        author_mode = (author_mode or "manual").strip()
        if author_mode not in ("manual", "ai"):
            raise WorkspaceError("撰稿模式只能为 manual 或 ai", 422)
        if (
            kind not in KINDS
            or len(title) > 500
            or not request_id
            or len(request_id) > 200
        ):
            raise WorkspaceError("产物类型、标题或请求标识无效")
        # 多材料引用：入口「带入创作平台」时把知识页/资料/笔记挂进草稿。
        clean_refs = self._normalize_refs(references, source_id=source_id)
        payload_hash = hashlib.sha256(
            _json(
                dict(
                    kind=kind,
                    title=title,
                    source_id=source_id,
                    references=clean_refs,
                    author_mode=author_mode,
                )
            ).encode()
        ).hexdigest()
        with self.connection() as db:
            language = read_output_language(db)["language"]
            words = template_words(language)
            receipt = self._created_revision(db, request_id, payload_hash)
            source = (
                json.loads(self._item(db, source_id)["metadata"])
                if source_id and receipt is None
                else None
            )
            if receipt is None and clean_refs:
                clean_refs = self._resolve_clean_refs(db, clean_refs)
        if receipt:
            return self._output_response(receipt)

        title = generated_title if generated_title is not None else title or words[kind]
        if not isinstance(title, str) or not title.strip() or len(title) > 500:
            raise WorkspaceError("生成标题须为1至500字符", 422)
        title = title.strip()
        source_revision_id = None
        source_note = words["pending"]
        if source:
            self.read_object(source["source_sha256"])
            source_revision_id = source["revision_id"]
            source_note = (
                f"{source['title']}\n\n{words['source']} ID {source['id']}\n{words['version']} {source_revision_id}\n"
                f"SHA-256 {source['source_sha256']}\n\n"
                + (source["excerpt"] or words["unverified"])
            )
        profile = task_profile["profile"]
        labels = PROFILE_LABELS.get(language, PROFILE_LABELS["zh-CN"]).split("|")
        depth = {"overview": "概览理解", "practical": "专业实践", "expert": "深入研究"}
        languages = {"zh": "中文", "en": "英文"}
        chinese_default = language in ("zh-CN", "source")
        values = (
            profile["task_title"], profile["goal"], profile["occupation"], "、".join(profile["domains"]),
            depth[profile["depth"]] if chinese_default else profile["depth"],
            "、".join(languages[code] for code in profile["languages"]) if chinese_default else ", ".join(profile["languages"]),
            profile["task_question"], profile["private_constraints"],
        )
        task_context = "\n\n".join(f"**{label}**\n{value}" for label, value in zip(labels, values, strict=True) if value)
        section_keys = {
            "creation_studio": ("question", "evidence", "solutions", "tradeoffs", "next"),
            "research_memo": ("question", "evidence", "open_questions", "missing", "next"),
            "comparison": ("conditions", "evidence", "solutions", "matrix", "missing"),
            "decision_record": ("question", "evidence", "solutions", "conditions", "next"),
            "briefing": ("context", "evidence", "mechanism", "open_questions", "source"),
        }
        sections = [f"## {words['context']} (`local_only`)\n\n{task_context}"]
        if clean_refs:
            ref_lines = "\n".join(
                f"- {'[L2 知识页]' if r['type'] == 'knowledge_page' else '[原始资料]'} {r['title']}"
                + (f"（{r['excerpt']}）" if r.get("excerpt") else "")
                for r in clean_refs
            )
            sections.append(f"## 参考材料（带入创作平台）\n\n{ref_lines}")
        sections += [
            f"## {KINDS[kind][1][index] if words['creation_studio'] == '创作草稿' else words[key]}\n\n{source_note if key == 'evidence' else words['pending']}"
            for index, key in enumerate(section_keys[kind])
        ]
        body = generated_body if generated_body is not None else (
            f"# {title}\n\n> {words['draft_notice']}\n\n" + "\n\n".join(sections) + "\n"
        )
        if len(body.encode("utf-8")) > MAX_OUTPUT_BYTES:
            raise WorkspaceError("产物正文超过本地上限", 413)
        digest = self.write_object(body.encode("utf-8"))
        ts = _now()
        output = dict(
            id=_id(),
            revision_id=_id(),
            title=title,
            kind=kind,
            source_id=source_id,
            source_revision_id=source_revision_id,
            profile_revision_id=task_profile["revision_id"],
            visibility="local_only",
            created_at=ts,
            updated_at=ts,
            references=clean_refs,
            author_mode=author_mode,
            ai_draft_state=ai_draft_state if author_mode == "ai" else None,
        )
        with self.connection(write=True) as db:
            receipt = self._created_revision(db, request_id, payload_hash)
            if receipt is None:
                if (
                    source_id
                    and self._item(db, source_id)["revision_id"] != source_revision_id
                ):
                    raise WorkspaceError("来源版本已变更，请重试", 409)
                existing_titles = self._existing_output_titles(db)
                if self._normalize_output_title(title) in existing_titles:
                    if explicit_title:
                        raise WorkspaceError(f"已存在同名文章「{title}」，请更换标题或直接编辑原稿", 409)
                    base_title = title
                    suffix = 2
                    while self._normalize_output_title(f"{base_title} ({suffix})") in existing_titles:
                        suffix += 1
                    title = f"{base_title} ({suffix})"
                    output["title"] = title
                    if generated_body is None and body.startswith(f"# {base_title}\n"):
                        body = f"# {title}\n" + body[len(f"# {base_title}\n"):]
                        digest = self.write_object(body.encode("utf-8"))
                db.execute(
                    "INSERT INTO outputs (id,revision_id,updated_at) VALUES (?,?,?)",
                    (output["id"], output["revision_id"], ts),
                )
                db.execute(
                    "INSERT INTO output_revisions VALUES (?,?,?,?,?)",
                    (
                        output["revision_id"],
                        output["id"],
                        _json(output),
                        digest,
                        source_revision_id,
                    ),
                )
                db.execute(
                    "INSERT INTO requests VALUES (?,?,?)",
                    (request_id, payload_hash, output["revision_id"]),
                )
                if on_created:
                    on_created(db, output)
        return (
            self._output_response(receipt)
            if receipt is not None
            else {"output": output, "body": body}
        )

    @object_writer
    def update_output(
        self,
        output_id: str,
        *,
        revision_id: str,
        title: str,
        body: str,
        ai_draft_state: str | None = None,
        on_revision: Callable[[sqlite3.Connection, dict[str, Any]], Callable[[], None] | None] | None = None,
    ) -> dict[str, Any]:
        title = title.strip()
        body_bytes = body.encode("utf-8")
        if not title or len(title) > 500 or len(body_bytes) > MAX_OUTPUT_BYTES:
            raise WorkspaceError("标题或正文超出范围", 413)
        digest = self.write_object(body_bytes)
        with self.connection(write=True) as db:
            output = json.loads(self._output(db, output_id)["metadata"])
            if output["revision_id"] != revision_id:
                raise WorkspaceError("工作产物版本已变更，请刷新后保存", 409)
            if self._normalize_output_title(title) in self._existing_output_titles(db, exclude_id=output_id):
                raise WorkspaceError(f"已存在同名文章「{title}」，请更换标题", 409)
            output.update(revision_id=_id(), title=title, updated_at=_now())
            if ai_draft_state is not None:
                output.update(author_mode="ai", ai_draft_state=ai_draft_state)
            elif output.get("author_mode") == "ai" and output.get("ai_draft_state") == "pending" and body.strip():
                output["ai_draft_state"] = "done"
            db.execute(
                "INSERT INTO output_revisions VALUES (?,?,?,?,?)",
                (
                    output["revision_id"],
                    output_id,
                    _json(output),
                    digest,
                    output["source_revision_id"],
                ),
            )
            after_commit = on_revision(db, output) if on_revision else None
            if ai_draft_state is None and self.inherit_revision:
                self.inherit_revision(db, revision_id, output["revision_id"])
            db.execute(
                "UPDATE outputs SET revision_id=?,updated_at=? WHERE id=?",
                (output["revision_id"], output["updated_at"], output_id),
            )
        if after_commit:
            after_commit()
        return {"output": output, "body": body}

    @staticmethod
    def _normalize_refs(references: list[dict[str, Any]] | None, *, source_id: str | None = None) -> list[dict[str, Any]]:
        clean: list[dict[str, Any]] = []
        for ref in (references or [])[:24]:
            if not isinstance(ref, dict):
                continue
            ref_type = str(ref.get("type") or ref.get("target_type") or "").strip()
            ref_id = str(ref.get("id") or "").strip()
            if ref_type not in ("knowledge_page", "item", "note") or not ref_id or ref_id == source_id:
                continue
            if not any(r["id"] == ref_id and r["type"] == ref_type for r in clean):
                clean.append({"type": ref_type, "id": ref_id})
        return clean

    @staticmethod
    def _resolve_clean_refs(db: sqlite3.Connection, clean_refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        resolved: list[dict[str, Any]] = []
        for ref in clean_refs:
            if ref["type"] == "note":
                row = db.execute("SELECT * FROM user_notes WHERE id=?", (ref["id"],)).fetchone()
                if row is not None:
                    resolved.append({"type": "note", "id": ref["id"], "title": row["title"] or "精读笔记",
                                     "source_item_id": None, "excerpt": str(row["body"] or "")[:300]})
            elif ref["type"] == "knowledge_page":
                row = db.execute(
                    "SELECT kr.metadata FROM knowledge_pages kp JOIN knowledge_revisions kr ON kr.revision_id=kp.revision_id WHERE kp.id=?",
                    (ref["id"],),
                ).fetchone()
                if row is not None:
                    meta = json.loads(row["metadata"])
                    resolved.append({"type": "knowledge_page", "id": ref["id"], "title": meta.get("title") or "未命名知识页",
                                     "source_item_id": meta.get("source_item_id"), "excerpt": (meta.get("conditions") or "")[:300]})
            else:
                row = db.execute(
                    "SELECT metadata FROM item_revisions WHERE revision_id=(SELECT revision_id FROM items WHERE id=?)",
                    (ref["id"],),
                ).fetchone()
                if row is not None:
                    meta = json.loads(row["metadata"])
                    resolved.append({"type": "item", "id": ref["id"], "title": meta.get("title") or "未命名资料",
                                     "source_item_id": meta.get("id"), "excerpt": (meta.get("summary") or "")[:300]})
        return resolved

    def update_output_references(self, output_id: str, references: list[dict[str, Any]]) -> dict[str, Any]:
        with self.connection(write=True) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='studio_pipeline_runs'").fetchone():
                if db.execute("SELECT 1 FROM studio_pipeline_runs WHERE output_id=? AND status IN ('queued','running')",
                              (output_id,)).fetchone():
                    raise WorkspaceError("自动流水线运行中，请先暂停或取消后再调整参考材料", 409)
            row = self._output(db, output_id)
            output = json.loads(row["metadata"])
            old_rev, sid = output["revision_id"], output.get("source_id")
            clean_refs = self._resolve_clean_refs(db, self._normalize_refs(references))
            keep_source = bool(sid) and any(
                (r["type"] == "item" and r["id"] == sid) or r.get("source_item_id") == sid for r in clean_refs
            )
            new_sid, new_srev = (sid, output.get("source_revision_id")) if keep_source else (None, None)
            if keep_source:
                clean_refs = [r for r in clean_refs if not (r["type"] == "item" and r["id"] == sid)]
            if clean_refs == (output.get("references") or []) and new_sid == sid:
                return self.get_output(output_id)
            output.update(revision_id=_id(), references=clean_refs, source_id=new_sid, source_revision_id=new_srev, updated_at=_now())
            db.execute("INSERT INTO output_revisions VALUES (?,?,?,?,?)",
                       (output["revision_id"], output_id, _json(output), row["body_hash"], new_srev))
            if self.inherit_revision:
                self.inherit_revision(db, old_rev, output["revision_id"])
            db.execute("UPDATE outputs SET revision_id=?,updated_at=?,evidence_brief_json=NULL WHERE id=?",
                       (output["revision_id"], output["updated_at"], output_id))
        return self.get_output(output_id)

    def withdraw_item(
        self, item_id: str, *, revision_id: str, reason: str
    ) -> dict[str, Any]:
        """撤回本地或外部授权资料，触发依赖检查并从检索中移除。"""
        reason = reason.strip()
        if not reason or len(reason) > 10_000:
            raise WorkspaceError("请填写不超过10000字符的撤回原因", 422)
        with self.connection(write=True) as db:
            row = self._item(db, item_id)
            item = json.loads(row["metadata"])
            if item["revision_id"] != revision_id:
                raise WorkspaceError("资料版本已变更，请刷新后操作", 409)
            if item.get("status") == "withdrawn":
                raise WorkspaceError("资料已撤回授权", 409)
            ts = _now()
            item.update(
                revision_id=_id(),
                updated_at=ts,
                status="withdrawn",
                withdrawn=True,
                withdrawn_reason=reason,
                withdrawn_at=ts,
                excerpt=None,
                start_line=None,
                end_line=None,
            )
            db.execute(
                "INSERT INTO item_revisions VALUES (?,?,?,?)",
                (item["revision_id"], item_id, _json(item), row["text_hash"]),
            )
            db.execute(
                "UPDATE items SET revision_id=?,updated_at=? WHERE id=?",
                (item["revision_id"], ts, item_id),
            )
            db.execute("DELETE FROM material_briefs WHERE item_id=?", (item_id,))
            catalog.invalidate_item_derivations(db, item_id)
        self.sync_search(item_id=item_id, reconcile=True)
        for hook in self._withdraw_hooks:
            hook(item)
        return item

    def list_notes(
        self,
        *,
        query: str = "",
        topic: str = "",
        bookmarked_only: bool = False,
        offset: int = 0,
    ) -> dict[str, Any]:
        if offset < 0 or len(query) > 500:
            raise WorkspaceError("检索参数超出范围", 422)
        clauses, args = [], []
        if topic:
            clauses.append("topic=?")
            args.append(topic)
        if bookmarked_only:
            clauses.append("bookmarked=1")
        for term in query.split():
            clauses.append("(title LIKE ? ESCAPE '\\' OR body LIKE ? ESCAPE '\\')")
            pat = "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            args.extend([pat, pat])
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.connection() as db:
            total = db.execute("SELECT COUNT(*) FROM user_notes" + where, args).fetchone()[0]
            rows = db.execute(
                "SELECT * FROM user_notes" + where + " ORDER BY updated_at DESC,id LIMIT ? OFFSET ?",
                [*args, PAGE_SIZE, offset],
            ).fetchall()
        notes = [
            {
                "id": r["id"],
                "title": r["title"],
                "body": r["body"],
                "topic": r["topic"],
                "citations": json.loads(r["citations_json"]),
                "bookmarked": bool(r["bookmarked"]),
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
                "owner": "user_owned",
            }
            for r in rows
        ]
        return {
            "notes": notes,
            "total": total,
            "next_offset": offset + len(notes) if offset + len(notes) < total else None,
        }

    @staticmethod
    def _note_citations(value: Any) -> list[dict[str, Any]]:
        if not isinstance(value, list) or any(not isinstance(c, dict) or not isinstance(c.get("excerpt", ""), str) for c in value):
            raise WorkspaceError("笔记引用应为对象数组，摘录应为文本", 422)
        return value

    def create_note(
        self,
        *,
        title: str,
        body: str,
        topic: str = "",
        citations: list[dict[str, Any]] | None = None,
        bookmarked: bool = False,
    ) -> dict[str, Any]:
        title, body, topic = title.strip(), body.strip(), topic.strip()
        if not title:
            words = workspace_words(self)
            title = words["qa_note" if citations else "note"]
        if not title or not body or len(title) > 500 or len(body) > MAX_TEXT_BYTES:
            raise WorkspaceError("笔记标题与正文不能为空或超出长度限制", 422)
        ts = _now()
        note_id = _id()
        clean_citations = self._note_citations(citations if citations is not None else [])
        with self.connection(write=True) as db:
            db.execute(
                "INSERT INTO user_notes VALUES (?,?,?,?,?,?,?,?)",
                (note_id, title, body, topic or "未分类", _json(clean_citations), int(bool(bookmarked)), ts, ts),
            )
        return {
            "id": note_id,
            "title": title,
            "body": body,
            "topic": topic or "未分类",
            "citations": clean_citations,
            "bookmarked": bool(bookmarked),
            "created_at": ts,
            "updated_at": ts,
            "owner": "user_owned",
        }

    def update_note(
        self,
        note_id: str,
        *,
        title: str | None = None,
        body: str | None = None,
        topic: str | None = None,
        bookmarked: bool | None = None,
    ) -> dict[str, Any]:
        with self.connection(write=True) as db:
            row = db.execute("SELECT * FROM user_notes WHERE id=?", (note_id,)).fetchone()
            if row is None:
                raise WorkspaceError("笔记不存在", 404)
            new_title = (title if title is not None else row["title"]).strip()
            new_body = (body if body is not None else row["body"]).strip()
            new_topic = (topic if topic is not None else row["topic"]).strip() or "未分类"
            new_bookmarked = int(bool(bookmarked)) if bookmarked is not None else row["bookmarked"]
            if not new_title or not new_body or len(new_title) > 500:
                raise WorkspaceError("笔记标题与正文不能为空", 422)
            ts = _now()
            db.execute(
                "UPDATE user_notes SET title=?,body=?,topic=?,bookmarked=?,updated_at=? WHERE id=?",
                (new_title, new_body, new_topic, new_bookmarked, ts, note_id),
            )
            return {
                "id": note_id,
                "title": new_title,
                "body": new_body,
                "topic": new_topic,
                "citations": json.loads(row["citations_json"]),
                "bookmarked": bool(new_bookmarked),
                "created_at": row["created_at"],
                "updated_at": ts,
                "owner": "user_owned",
            }

    def delete_note(self, note_id: str) -> dict[str, Any]:
        with self.connection(write=True) as db:
            cur = db.execute("DELETE FROM user_notes WHERE id=?", (note_id,))
            if cur.rowcount == 0:
                raise WorkspaceError("笔记不存在", 404)
        return {"deleted": True, "id": note_id}

    def promote_note_to_output(
        self,
        note_id: str,
        *,
        request_id: str,
        task_profile: dict[str, Any],
    ) -> dict[str, Any]:
        with self.connection() as db:
            row = db.execute("SELECT * FROM user_notes WHERE id=?", (note_id,)).fetchone()
            if row is None:
                raise WorkspaceError("笔记不存在", 404)
        words = workspace_words(self)
        citations = self._note_citations(json.loads(row["citations_json"]))
        source_id = next((c.get("source_item_id") for c in citations if c.get("source_item_id")), None)
        title = f"{words['research_memo']}: {row['title']}"
        cite_lines = "\n".join(
            f"- {c.get('title', words['quote'])} ({c.get('page_id', c.get('source_item_id', ''))}; {words['line']} {c.get('start_line', '?')}–{c.get('end_line', '?')}): {c.get('excerpt', '')[:200]}"
            for c in citations
        )
        body = f"# {title}\n\n> {words['draft_notice']}\n\n## {words['note']}\n\n{row['body']}\n"
        if cite_lines:
            body += f"\n## {words['evidence']}\n\n{cite_lines}\n"
        return self.create_output(kind="research_memo", title=f"调研备忘：{row['title']}", source_id=source_id,
            references=[{"type": "note", "id": note_id}],
            request_id=request_id, task_profile=task_profile, generated_body=body, generated_title=title)

    def create_comparison_output(
        self,
        *,
        title: str,
        knowledge_entries: list[dict[str, Any]],
        request_id: str,
        task_profile: dict[str, Any],
    ) -> dict[str, Any]:
        """多选知识页生成方案对比矩阵：缺失标 unknown，适用条件不同标不可比。"""
        words = workspace_words(self)
        supplied_title = title.strip()
        title = supplied_title or words["comparison"]
        if not knowledge_entries:
            raise WorkspaceError("至少需要一条知识页", 422)
        conditions_set = {str(e.get("conditions") or "").strip() for e in knowledge_entries}
        incomparable = len({value for value in conditions_set if value}) > 1
        rows_md = []
        for entry in knowledge_entries:
            condition = str(entry.get("conditions") or "").strip() or "unknown"
            excerpt = str(entry.get("excerpt") or "").strip() or "unknown"
            verdict = words["no_compare" if incomparable else "comparable"]
            rows_md.append(f"| {entry.get('title', 'unknown')} | {condition} | {excerpt[:120].replace('|', '/')} | {verdict} | {entry.get('id')}@{entry.get('revision_id', '')[:8]} |")
        constraints = task_profile.get("profile", {}).get("private_constraints") or "unknown"
        matrix = (
            f"# {title}\n\n> {words['draft_notice']}\n\n"
            f"## {words['local_constraints']} (`local_only`)\n\n{constraints}\n\n"
            f"## {words['matrix']}\n\n"
            + (f"**{words['no_compare']}**\n\n" if incomparable else "")
            + f"| {words['solutions']} | {words['conditions']} | {words['quote']} | {words['verdict']} | {words['version']} |\n"
            + "|---|---|---|---|---|\n" + "\n".join(rows_md)
            + f"\n\n## {words['missing']}\n\n{words['unverified']}\n"
        )
        return self.create_output(
            kind="comparison",
            title=supplied_title,
            source_id=knowledge_entries[0].get("source_item_id"),
            request_id=request_id,
            task_profile=task_profile,
            generated_body=matrix,
            generated_title=title,
            references=[
                {"type": "knowledge_page", "id": e["id"]}
                for e in knowledge_entries
                if e.get("id")
            ],
        )

    @staticmethod
    def _line_diff_rows(a_text: str, b_text: str) -> list[dict[str, Any]]:
        a_lines = a_text.splitlines()
        b_lines = b_text.splitlines()
        sm = difflib.SequenceMatcher(None, a_lines, b_lines)
        rows: list[dict[str, Any]] = []
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                for k in range(i2 - i1):
                    rows.append(
                        {
                            "op": "equal",
                            "ln_a": i1 + k + 1,
                            "ln_b": j1 + k + 1,
                            "a": a_lines[i1 + k],
                            "b": b_lines[j1 + k],
                        }
                    )
            else:
                span = max(i2 - i1, j2 - j1)
                for k in range(span):
                    rows.append(
                        {
                            "op": tag,
                            "ln_a": i1 + k + 1 if i1 + k < i2 else None,
                            "ln_b": j1 + k + 1 if j1 + k < j2 else None,
                            "a": a_lines[i1 + k] if i1 + k < i2 else "",
                            "b": b_lines[j1 + k] if j1 + k < j2 else "",
                        }
                    )
        return rows

    def diff_output_revisions_structured(
        self, output_id: str, *, from_revision_id: str, to_revision_id: str
    ) -> dict[str, Any]:
        with self.connection() as db:
            self._output(db, output_id)
            rev_rows = db.execute(
                "SELECT revision_id, metadata, body_hash FROM output_revisions WHERE output_id=? ORDER BY rowid ASC",
                (output_id,),
            ).fetchall()
        ver_map: dict[str, tuple[int, dict[str, Any], str]] = {}
        for idx, row in enumerate(rev_rows):
            ver_map[row["revision_id"]] = (idx + 1, json.loads(row["metadata"]), row["body_hash"])
        if from_revision_id not in ver_map or to_revision_id not in ver_map:
            raise WorkspaceError("对比版本不存在", 404)
        ver_a, meta_a, hash_a = ver_map[from_revision_id]
        ver_b, meta_b, hash_b = ver_map[to_revision_id]
        text_a = self.read_object(hash_a).decode("utf-8")
        text_b = self.read_object(hash_b).decode("utf-8")
        structured = versiondiff.diff_texts(text_a, text_b)
        structured["a"] = {
            "revision_id": from_revision_id,
            "version": f"v{ver_a}",
            "title": meta_a.get("title") or "",
            "updated_at": meta_a.get("updated_at") or "",
        }
        structured["b"] = {
            "revision_id": to_revision_id,
            "version": f"v{ver_b}",
            "title": meta_b.get("title") or "",
            "updated_at": meta_b.get("updated_at") or "",
        }
        return {
            "rows": self._line_diff_rows(text_a, text_b),
            "diff": structured,
        }

    def delete_output_revisions(
        self, output_id: str, *, revision_ids: list[str]
    ) -> dict[str, Any]:
        if not revision_ids:
            raise WorkspaceError("请选择要删除的草稿版本", 422)
        with self.connection(write=True) as db:
            all_rows = db.execute(
                "SELECT revision_id FROM output_revisions WHERE output_id=? ORDER BY rowid ASC",
                (output_id,),
            ).fetchall()
            if not all_rows:
                raise WorkspaceError("工作产物不存在", 404)
            all_ids = [r["revision_id"] for r in all_rows]
            target_set = set(revision_ids) & set(all_ids)
            if len(target_set) >= len(all_ids):
                raise WorkspaceError("至少须保留一份历史草稿版本", 409)
            protected = {
                r[0]
                for r in db.execute(
                    "SELECT revision_id FROM studio_releases WHERE output_id=?",
                    (output_id,),
                )
            }
            if target_set & protected:
                raise WorkspaceError("已定稿版本受保护，禁止删除", 409)
            for rid in target_set:
                db.execute("DELETE FROM requests WHERE revision_id=?", (rid,))
                db.execute("DELETE FROM studio_audits WHERE revision_id=?", (rid,))
                db.execute(
                    "DELETE FROM output_revisions WHERE output_id=? AND revision_id=?",
                    (output_id, rid),
                )
            remaining = [rid for rid in all_ids if rid not in target_set]
            latest_id = remaining[-1]
            db.execute(
                """UPDATE outputs SET revision_id=?, updated_at=?,
                   evidence_brief_json=CASE WHEN revision_id=? THEN evidence_brief_json END WHERE id=?""",
                (latest_id, _now(), latest_id, output_id),
            )
        return {
            "deleted": sorted(target_set),
            "remaining_count": len(remaining),
            "current_revision_id": latest_id,
        }

    def delete_output(self, output_id: str) -> dict[str, Any]:
        with self.connection(write=True) as db:
            self._output(db, output_id)
            rev_ids = [
                r[0]
                for r in db.execute(
                    "SELECT revision_id FROM output_revisions WHERE output_id=?",
                    (output_id,),
                ).fetchall()
            ]
            tables = {
                r[0]
                for r in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "channel_variants" in tables:
                db.execute("DELETE FROM channel_variants WHERE output_id=?", (output_id,))
            if "impact_notices" in tables:
                db.execute("DELETE FROM impact_notices WHERE output_id=?", (output_id,))
            if "output_claim_refs" in tables:
                db.execute("DELETE FROM output_claim_refs WHERE output_id=?", (output_id,))
            if "studio_releases" in tables:
                db.execute("DELETE FROM studio_releases WHERE output_id=?", (output_id,))
            if "studio_audits" in tables:
                db.execute("DELETE FROM studio_audits WHERE output_id=?", (output_id,))
            if "studio_pipeline_runs" in tables:
                if db.execute("SELECT 1 FROM studio_pipeline_runs WHERE output_id=? AND status IN ('queued','running')",
                              (output_id,)).fetchone():
                    raise WorkspaceError("请先取消自动写作或等待任务结束", 409)
                db.execute("DELETE FROM studio_pipeline_runs WHERE output_id=?", (output_id,))
            if "studio_ideas" in tables:
                db.execute(
                    "UPDATE studio_ideas SET project_ref=NULL, updated_at=? WHERE project_ref=?",
                    (_now(), output_id),
                )
            for rid in rev_ids:
                db.execute("DELETE FROM requests WHERE revision_id=?", (rid,))
            db.execute("DELETE FROM output_chat_messages WHERE output_id=?", (output_id,))
            db.execute("DELETE FROM output_revisions WHERE output_id=?", (output_id,))
            db.execute("DELETE FROM outputs WHERE id=?", (output_id,))
        if re.fullmatch(r"[0-9a-f]{32}", output_id):
            fig_dir = self.root / "figures" / output_id
            if fig_dir.is_dir() and not fig_dir.is_symlink():
                shutil.rmtree(fig_dir, ignore_errors=True)
        return {"deleted": output_id}

    def _figure_dir(self, output_id: str, *, create: bool = True) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", output_id):
            raise WorkspaceError("产物标识无效", 422)
        d = self.root / "figures" / output_id
        if create:
            d.mkdir(parents=True, exist_ok=True)
        return d

    def list_figures(self, output_id: str) -> list[dict[str, Any]]:
        with self.connection() as db:
            self._output(db, output_id)
        d = self._figure_dir(output_id)
        out = []
        for p in sorted(d.iterdir()):
            if p.suffix.lower() in FIGURE_EXTENSIONS and p.is_file() and not p.is_symlink():
                out.append(
                    {
                        "name": p.name,
                        "path": f"/api/v1/outputs/{output_id}/figures/{p.name}",
                        "size": p.stat().st_size,
                    }
                )
        return out

    def save_figure(
        self, output_id: str, *, filename: str, data: bytes
    ) -> dict[str, Any]:
        with self.connection() as db:
            self._output(db, output_id)
        if not data:
            raise WorkspaceError("配图文件为空", 413)
        if len(data) > max_source_bytes():
            raise source_too_large(len(data))
        raw_name = Path(filename.replace("\\", "/")).name
        ext = Path(raw_name).suffix.lower()
        if ext not in FIGURE_EXTENSIONS:
            raise WorkspaceError("仅支持 png/jpg/webp/svg/gif 图片格式", 422)
        _validate_figure_bytes(ext, data)
        stem = Path(raw_name).stem
        if not stem or stem.lower() in ("image", "blob", "pasted", "screenshot", "clipboard"):
            fname = f"paste_{_now()[:19].replace(':', '').replace('-', '').replace('T', '_')}_{_id()[:4]}{ext}"
        else:
            clean = re.sub(r'[\\/:*?"<>|\s]+', "_", stem).strip("._")[:60] or "fig"
            fname = f"{clean}{ext}"
        d = self._figure_dir(output_id)
        target = d / fname
        if target.exists():
            fname = f"{target.stem}_{_id()[:4]}{ext}"
            target = d / fname
        target.write_bytes(data)
        return {
            "name": fname,
            "path": f"/api/v1/outputs/{output_id}/figures/{fname}",
            "size": len(data),
        }

    def get_figure_path(self, output_id: str, name: str) -> Path:
        clean = Path(name.replace("\\", "/")).name
        if not clean or clean in (".", ".."):
            raise WorkspaceError("配图名称无效", 400)
        d = self._figure_dir(output_id)
        target = d / clean
        if not target.is_file() or target.is_symlink():
            raise WorkspaceError("配图不存在", 404)
        return target

    @staticmethod
    def figure_references(body: str) -> Iterator[tuple[str, str, str]]:
        from urllib.parse import unquote

        for match in re.finditer(r"!\[[^\]]*\]\(/api/v1/(?:outputs/([^/]+)/figures|figures/shared/([^/]+))/([^)\s]+)\)", body):
            output, group, name = match.groups()
            yield output, group, Path(unquote(name.split("?", 1)[0]).replace("\\", "/")).name

    def _check_figure_references(self, owner: str, names: set[str] | None = None, *, shared: bool = True) -> None:

        with self.connection() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='studio_releases'").fetchone():
                return
            rows = db.execute("""SELECT DISTINCT r.body_hash FROM studio_releases s
                                 JOIN output_revisions r ON r.revision_id=s.revision_id""").fetchall()
        for (digest,) in rows:
            for output, group, name in self.figure_references(self.read_object(digest).decode("utf-8")):
                if (group if shared else output) == owner and (names is None or name in names):
                    raise WorkspaceError(f"配图「{name}」已被定稿版本引用，禁止删除", 409)

    @guard_figures
    def delete_figure(self, output_id: str, name: str) -> dict[str, Any]:
        target = self.get_figure_path(output_id, name)
        self._check_figure_references(output_id, {target.name}, shared=False)
        target.unlink()
        return {"deleted": target.name}

    # ===== 公共图库：按分组管理的共享配图，可被任意文章引用插入 =====
    # 物理目录 figures/_shared/<group_id>/；与文章专属目录（32 位 hex）天然隔离，
    # _figure_dir 的 hex 校验保证文章级 API 无法越界访问公共图。
    _SHARED_FIG_ROOT = "_shared"

    def _shared_root(self) -> Path:
        return self.root / "figures" / self._SHARED_FIG_ROOT

    def _shared_group_dir(self, group_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", group_id or ""):
            raise WorkspaceError("配图分组标识无效", 422)
        d = self._shared_root() / group_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    @staticmethod
    def _shared_url(group_id: str, name: str) -> str:
        from urllib.parse import quote

        return f"/api/v1/figures/shared/{group_id}/{quote(name)}"

    def list_figure_groups(self) -> list[dict[str, Any]]:
        with self.connection() as db:
            rows = db.execute("SELECT * FROM figure_groups ORDER BY created_at,name").fetchall()
        out = []
        for r in rows:
            d = self._shared_root() / r["id"]
            count = sum(1 for p in d.iterdir() if p.is_file() and not p.is_symlink()) if d.is_dir() else 0
            out.append({"id": r["id"], "name": r["name"], "count": count})
        return out

    def create_figure_group(self, name: str) -> dict[str, Any]:
        name = name.strip()
        if not name or len(name) > 60:
            raise WorkspaceError("分组名须为1至60字符", 422)
        gid = _id()
        with self.connection(write=True) as db:
            if db.execute("SELECT 1 FROM figure_groups WHERE name=?", (name,)).fetchone():
                raise WorkspaceError("同名配图分组已存在", 409)
            db.execute("INSERT INTO figure_groups VALUES (?,?,?)", (gid, name, _now()))
        self._shared_group_dir(gid)
        return {"id": gid, "name": name, "count": 0}

    def rename_figure_group(self, group_id: str, name: str) -> dict[str, Any]:
        name = name.strip()
        if not name or len(name) > 60:
            raise WorkspaceError("分组名须为1至60字符", 422)
        with self.connection(write=True) as db:
            if db.execute("SELECT 1 FROM figure_groups WHERE id=?", (group_id,)).fetchone() is None:
                raise WorkspaceError("配图分组不存在", 404)
            db.execute("UPDATE figure_groups SET name=? WHERE id=?", (name, group_id))
        return {"id": group_id, "name": name, "count": self._shared_count(group_id)}

    def _shared_count(self, group_id: str) -> int:
        d = self._shared_root() / group_id
        return sum(1 for p in d.iterdir() if p.is_file() and not p.is_symlink()) if d.is_dir() else 0

    @guard_figures
    def delete_figure_group(self, group_id: str, *, delete_files: bool = True) -> dict[str, Any]:
        if not re.fullmatch(r"[0-9a-f]{32}", group_id or ""):
            raise WorkspaceError("配图分组标识无效", 422)
        if delete_files:
            self._check_figure_references(group_id)
        with self.connection(write=True) as db:
            if db.execute("SELECT 1 FROM figure_groups WHERE id=?", (group_id,)).fetchone() is None:
                raise WorkspaceError("配图分组不存在", 404)
            db.execute("DELETE FROM figure_groups WHERE id=?", (group_id,))
        removed = 0
        d = self._shared_root() / group_id
        if delete_files and d.is_dir() and not d.is_symlink():
            removed = self._shared_count(group_id)
            shutil.rmtree(d, ignore_errors=True)
        return {"deleted": group_id, "removed_files": removed}

    def list_shared_figures(self, group_id: str | None = None) -> list[dict[str, Any]]:
        """列出公共图；group_id 为空时返回全部分组的图（带 group_id/group_name）。"""
        with self.connection() as db:
            groups = {
                r["id"]: r["name"]
                for r in db.execute("SELECT id, name FROM figure_groups").fetchall()
            }
        out: list[dict[str, Any]] = []
        targets = [group_id] if group_id else list(groups)
        for gid in targets:
            if gid not in groups:
                raise WorkspaceError("配图分组不存在", 404)
            d = self._shared_root() / gid
            if not d.is_dir():
                continue
            for p in sorted(d.iterdir(), key=lambda x: x.stat().st_mtime if x.exists() else 0, reverse=True):
                if p.is_file() and not p.is_symlink():
                    out.append(
                        {
                            "name": p.name,
                            "group_id": gid,
                            "group_name": groups[gid],
                            "path": self._shared_url(gid, p.name),
                            "size": p.stat().st_size,
                            "updated_at": _ts(p.stat().st_mtime),
                        }
                    )
        return out

    def save_shared_figure(self, group_id: str, *, filename: str, data: bytes) -> dict[str, Any]:
        with self.connection() as db:
            if db.execute("SELECT 1 FROM figure_groups WHERE id=?", (group_id,)).fetchone() is None:
                raise WorkspaceError("配图分组不存在", 404)
        if not data:
            raise WorkspaceError("配图文件为空", 413)
        if len(data) > max_source_bytes():
            raise source_too_large(len(data))
        raw_name = Path(filename.replace("\\", "/")).name
        ext = Path(raw_name).suffix.lower()
        if ext not in (".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif"):
            raise WorkspaceError("仅支持 png/jpg/webp/svg/gif 图片格式", 422)
        stem = Path(raw_name).stem
        if not stem or stem.lower() in ("image", "blob", "pasted", "screenshot", "clipboard"):
            fname = f"paste_{_now()[:19].replace(':', '').replace('-', '').replace('T', '_')}_{_id()[:4]}{ext}"
        else:
            clean = re.sub(r'[\\/:*?"<>|\s]+', "_", stem).strip("._")[:60] or "fig"
            fname = f"{clean}{ext}"
        d = self._shared_group_dir(group_id)
        target = d / fname
        if target.exists():
            fname = f"{target.stem}_{_id()[:4]}{ext}"
            target = d / fname
        target.write_bytes(data)
        return {
            "name": fname,
            "group_id": group_id,
            "path": self._shared_url(group_id, fname),
            "size": len(data),
        }

    def get_shared_figure_path(self, group_id: str, name: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", group_id or ""):
            raise WorkspaceError("配图分组标识无效", 422)
        clean = Path(name.replace("\\", "/")).name
        if not clean or clean in (".", ".."):
            raise WorkspaceError("配图名称无效", 400)
        d = self._shared_root() / group_id
        target = d / clean
        if not target.is_file() or target.is_symlink():
            raise WorkspaceError("配图不存在", 404)
        return target

    @guard_figures
    def delete_shared_figures(self, group_id: str, names: list[str]) -> dict[str, Any]:
        if not re.fullmatch(r"[0-9a-f]{32}", group_id or ""):
            raise WorkspaceError("配图分组标识无效", 422)
        deleted: list[str] = []
        missing: list[str] = []
        targets = [Path(str(n).replace("\\", "/")).name for n in names[:200]]
        self._check_figure_references(group_id, set(targets))
        for clean in targets:
            try:
                target = self.get_shared_figure_path(group_id, clean)
            except WorkspaceError:
                missing.append(clean)
                continue
            target.unlink()
            deleted.append(clean)
        return {"deleted": deleted, "missing": missing}

    def list_output_chat(self, output_id: str) -> list[dict[str, Any]]:
        with self.connection() as db:
            self._output(db, output_id)
            rows = db.execute(
                "SELECT * FROM output_chat_messages WHERE output_id=? ORDER BY created_at ASC",
                (output_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def append_output_chat(
        self,
        output_id: str,
        *,
        role: str,
        content: str,
        model: str = "",
        duration_ms: int = 0,
    ) -> dict[str, Any]:
        msg = {
            "id": _id(),
            "output_id": output_id,
            "role": role,
            "content": content,
            "model": model,
            "duration_ms": duration_ms,
            "created_at": _now(),
        }
        with self.connection(write=True) as db:
            db.execute(
                "INSERT INTO output_chat_messages VALUES (?,?,?,?,?,?,?)",
                (
                    msg["id"],
                    output_id,
                    role,
                    content,
                    model,
                    duration_ms,
                    msg["created_at"],
                ),
            )
        return msg

    def clear_output_chat(self, output_id: str) -> dict[str, Any]:
        with self.connection(write=True) as db:
            db.execute("DELETE FROM output_chat_messages WHERE output_id=?", (output_id,))
        return {"cleared": True}
