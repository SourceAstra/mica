"""存储配额治理、P03 独占维护窗口安全 GC 与协调备份接口（§31）。"""

from __future__ import annotations

import fcntl
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

from mica import backup
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _json, _now

DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")


class StorageService:
    def __init__(self, workspace: WorkspaceStore):
        self.workspace = workspace
        self.lock_file = workspace.root / ".gc-maintenance.lock"
        self.backup_dir = workspace.root.parent / "backups"

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS storage_quota (
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    soft_limit_mb INTEGER NOT NULL,
                    hard_limit_mb INTEGER NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            db.execute(
                "INSERT OR IGNORE INTO storage_quota VALUES (1, 10240, 20480, ?)",
                (_now(),),
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS gc_plans (
                    id TEXT PRIMARY KEY,
                    policy_version TEXT NOT NULL,
                    candidate_count INTEGER NOT NULL,
                    reclaim_bytes INTEGER NOT NULL,
                    candidates_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    executed_at TEXT
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS gc_journal (
                    id TEXT PRIMARY KEY,
                    plan_id TEXT NOT NULL,
                    digest TEXT NOT NULL,
                    rel_path TEXT NOT NULL,
                    state TEXT NOT NULL,
                    at TEXT NOT NULL
                )"""
            )

    def _referenced_digests(self, db: sqlite3.Connection) -> tuple[set[str], dict[str, int]]:
        refs: set[str] = set()
        tables = {
            r[0]
            for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        table_counts: dict[str, int] = {}
        for table, col in (
            ("items", "source_hash"),
            ("item_revisions", "text_hash"),
            ("output_revisions", "body_hash"),
            ("knowledge_revisions", "body_hash"),
            ("studio_audits", "object_hash"),
            ("studio_releases", "object_hash"),
        ):
            if table not in tables:
                continue
            rows = db.execute(f'SELECT "{col}" FROM "{table}"').fetchall()
            table_counts[table] = len(rows)
            for (d,) in rows:
                if isinstance(d, str) and DIGEST_RE.fullmatch(d):
                    refs.add(d)
        for table in ("item_revisions", "knowledge_revisions"):
            if table not in tables:
                continue
            for (raw,) in db.execute(f'SELECT metadata FROM "{table}"'):
                try:
                    d = json.loads(raw).get("source_sha256")
                    if isinstance(d, str) and DIGEST_RE.fullmatch(d):
                        refs.add(d)
                except ValueError:
                    continue
        return refs, table_counts

    def _cas_inventory(self) -> dict[str, tuple[Path, int]]:
        objects: dict[str, tuple[Path, int]] = {}
        root = self.workspace.objects
        if not root.is_dir():
            return objects
        for prefix in root.iterdir():
            if prefix.is_symlink() or not prefix.is_dir() or not re.fullmatch(r"[0-9a-f]{2}", prefix.name):
                continue
            for path in prefix.iterdir():
                if path.name.startswith(".pending-") or path.is_symlink() or not path.is_file():
                    continue
                if not re.fullmatch(r"[0-9a-f]{62}", path.name):
                    continue
                digest = prefix.name + path.name
                objects[digest] = (path, path.stat().st_size)
        return objects

    def usage(self) -> dict[str, Any]:
        inv = self._cas_inventory()
        physical_bytes = sum(size for _, size in inv.values())
        with self.workspace.connection() as db:
            refs, _ = self._referenced_digests(db)
            quota = db.execute("SELECT * FROM storage_quota WHERE id=1").fetchone()
        protected_bytes = sum(inv[d][1] for d in refs if d in inv)
        orphan_digests = [d for d in inv if d not in refs]
        reclaim_bytes = sum(inv[d][1] for d in orphan_digests)
        db_bytes = self.workspace.db_path.stat().st_size if self.workspace.db_path.exists() else 0
        total_mb = round((physical_bytes + db_bytes) / (1024 * 1024), 2)
        soft_mb = int(quota["soft_limit_mb"])
        hard_mb = int(quota["hard_limit_mb"])
        return {
            "object_count": len(inv),
            "referenced_count": len(refs),
            "orphan_count": len(orphan_digests),
            "physical_bytes": physical_bytes,
            "db_bytes": db_bytes,
            "protected_bytes": protected_bytes,
            "reclaimable_bytes": reclaim_bytes,
            "total_mb": total_mb,
            "soft_limit_mb": soft_mb,
            "hard_limit_mb": hard_mb,
            "quota_status": "hard_exceeded"
            if total_mb >= hard_mb
            else ("soft_exceeded" if total_mb >= soft_mb else "ok"),
        }

    def update_quota(self, *, soft_limit_mb: int, hard_limit_mb: int) -> dict[str, Any]:
        if (
            type(soft_limit_mb) is not int
            or type(hard_limit_mb) is not int
            or soft_limit_mb < 64
            or hard_limit_mb < soft_limit_mb
        ):
            raise WorkspaceError("软硬配额须满足 64 <= 软限额 <= 硬限额（MB）", 422)
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO storage_quota VALUES (1,?,?,?)",
                (soft_limit_mb, hard_limit_mb, _now()),
            )
        return self.usage()

    def gc_preview(self) -> dict[str, Any]:
        """在线只读 dry-run 预览；绝不删除任何磁盘文件。"""
        inv = self._cas_inventory()
        with self.workspace.connection() as db:
            refs, _ = self._referenced_digests(db)
        candidates = [
            {
                "digest": d,
                "rel_path": f"objects/sha256/{d[:2]}/{d[2:]}",
                "size": inv[d][1],
            }
            for d in sorted(inv)
            if d not in refs
        ]
        reclaim_bytes = sum(c["size"] for c in candidates)
        plan_id = _id()
        ts = _now()
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT INTO gc_plans VALUES (?,?,?,?,?,'previewed',?,NULL)",
                (
                    plan_id,
                    "mica.gc-exclusive/v0.1",
                    len(candidates),
                    reclaim_bytes,
                    _json(candidates),
                    ts,
                ),
            )
        return {
            "id": plan_id,
            "status": "previewed",
            "candidate_count": len(candidates),
            "reclaim_bytes": reclaim_bytes,
            "candidates": candidates[:100],
            "note": "仅预览未删除任何文件。执行清理需要独占维护窗口且确认无活跃采集租约。",
        }

    def gc_execute(self, plan_id: str, *, confirm: bool) -> dict[str, Any]:
        """P03 独占维护窗口安全清理：独占锁 + 无活跃租约校验 + fail closed。"""
        if confirm is not True:
            raise WorkspaceError("执行维护清理必须明确确认", 422)
        fd = os.open(self.lock_file, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise WorkspaceError("无法获取独占维护窗口锁，请稍后重试", 409) from exc

            with self.workspace.connection(write=True) as db:
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='feed_sources'"
                ).fetchone():
                    active_leases = db.execute(
                        "SELECT COUNT(*) FROM feed_sources WHERE lease_until>?", (_now(),)
                    ).fetchone()[0]
                    if active_leases > 0:
                        raise WorkspaceError("存在活跃采集任务租约，禁止执行破坏性 GC（fail closed）", 409)
                plan = db.execute(
                    "SELECT * FROM gc_plans WHERE id=?", (plan_id,)
                ).fetchone()
                if plan is None:
                    raise WorkspaceError("GC 计划不存在", 404)
                if plan["status"] == "executed":
                    raise WorkspaceError("该 GC 计划已执行", 409)
                candidates = json.loads(plan["candidates_json"])
                refs, _ = self._referenced_digests(db)
                safe_candidates = [c for c in candidates if c["digest"] not in refs]
                if len(safe_candidates) != len(candidates):
                    raise WorkspaceError("引用集合已发生变更（fail closed），请重新 preview", 409)
                ts = _now()
                for c in safe_candidates:
                    db.execute(
                        "INSERT INTO gc_journal VALUES (?,?,?,?,'pending_unlink',?)",
                        (_id(), plan_id, c["digest"], c["rel_path"], ts),
                    )
                db.execute(
                    "UPDATE gc_plans SET status='executed', executed_at=? WHERE id=?",
                    (ts, plan_id),
                )

            deleted = 0
            for c in safe_candidates:
                target = self.workspace._path(c["digest"])
                if target.exists() and not target.is_symlink():
                    target.unlink()
                    deleted += 1
            with self.workspace.connection(write=True) as db:
                db.execute(
                    "UPDATE gc_journal SET state='unlinked' WHERE plan_id=?", (plan_id,)
                )
            return {"plan_id": plan_id, "status": "executed", "deleted_objects": deleted}
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def create_backup(self) -> dict[str, Any]:
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = _now().replace(":", "-").replace(".", "-")
        archive = self.backup_dir / f"workspace-backup-{stamp}.zip"
        try:
            result = backup.create(archive, self.workspace.root)
            return result
        except backup.BackupError as exc:
            raise WorkspaceError(str(exc), 409) from exc

    def list_backups(self) -> list[dict[str, Any]]:
        if not self.backup_dir.is_dir():
            return []
        files = []
        for p in sorted(self.backup_dir.glob("*.zip"), reverse=True):
            files.append(
                {
                    "name": p.name,
                    "size_bytes": p.stat().st_size,
                    "modified_at": p.stat().st_mtime,
                }
            )
        return files

    def verify_backup(self, filename: str) -> dict[str, Any]:
        if "/" in filename or "\\" in filename or not filename.endswith(".zip"):
            raise WorkspaceError("备份文件名无效", 422)
        target = self.backup_dir / filename
        if not target.is_file():
            raise WorkspaceError("备份文件不存在", 404)
        try:
            return backup.verify(target)
        except backup.BackupError as exc:
            raise WorkspaceError(str(exc), 409) from exc
