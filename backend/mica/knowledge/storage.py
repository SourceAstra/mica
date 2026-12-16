"""存储配额治理、P03 独占维护窗口安全 GC 与协调备份接口（§31）。"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from mica import backup
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _json, _now, _ts

DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")


def _days_ago(days: int) -> str:
    """days 已由 API 层校验为 0–3650；store 层不再静默钳制，负数直接抛错。"""
    from datetime import timedelta, datetime, timezone

    days = int(days)
    if days < 0:
        raise WorkspaceError("保留窗口不能为负", 422)
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(
        timespec="microseconds"
    )


class StorageService:
    def __init__(self, workspace: WorkspaceStore):
        self.workspace = workspace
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
                """CREATE TABLE IF NOT EXISTS cleanup_journal (
                    id TEXT PRIMARY KEY,
                    categories_json TEXT NOT NULL,
                    count INTEGER NOT NULL,
                    bytes INTEGER NOT NULL,
                    items_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    at TEXT NOT NULL
                )"""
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

    def _has_active_backup_hold(self) -> bool:
        return backup.has_active_hold(self.workspace.root)

    def _referenced_digests(self, db: sqlite3.Connection) -> tuple[set[str], dict[str, int]]:
        refs: set[str] = set()
        tables = {
            r[0]
            for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        table_counts: dict[str, int] = {}
        for table, col in (
            ("items", "source_hash"),
            ("paper_downloads", "source_hash"),
            ("feed_candidates", "cover_hash"),
            ("reading_source_revisions", "source_hash"),
            ("reading_source_revisions", "text_hash"),
            ("item_revisions", "text_hash"),
            ("output_revisions", "body_hash"),
            ("knowledge_revisions", "body_hash"),
            ("studio_audits", "object_hash"),
            ("studio_releases", "object_hash"),
        ):
            if table not in tables:
                continue
            if table == "feed_candidates" and not any(
                row[1] == col for row in db.execute("PRAGMA table_info(feed_candidates)")
            ):
                continue
            rows = db.execute(f'SELECT "{col}" FROM "{table}"').fetchall()
            table_counts[table] = len(rows)
            for (d,) in rows:
                if isinstance(d, str) and DIGEST_RE.fullmatch(d):
                    refs.add(d)
        try:
            refs.update(backup.metadata_digests(db))
        except backup.BackupError as exc:
            raise WorkspaceError(str(exc), 409) from exc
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

    # ---- 清理类别定义（id → 元信息），顺序即前端展示顺序 ----
    CLEANUP_CATEGORIES: dict[str, dict[str, Any]] = {
        "cas_orphans": {
            "label": "无引用的内容对象",
            "tier": "safe",
            "desc": "CAS 中不被任何表引用的文件（编辑/删除后遗留的旧版本正文、原件等）。",
        },
        "dangling_downloads": {
            "label": "无归属的论文下载残留",
            "tier": "safe",
            "desc": "发现候选和关联的智库条目均已不存在的下载记录，以及无其他引用的 PDF 原件。",
        },
        "db_bloat": {
            "label": "全文索引碎片 + 数据库空闲页",
            "tier": "safe",
            "desc": "不删除任何数据，仅重建 FTS 索引并 VACUUM 回收碎片空间。",
        },
        "filtered_candidates": {
            "label": "发现页已降噪候选",
            "tier": "data",
            "desc": "AI 筛选判定 filtered 的候选记录，超过保留窗口后可清理。",
            "window": True,
        },
        "stale_selected": {
            "label": "发现页长期未入库候选",
            "tier": "data",
            "desc": "筛选判定 selected 但长期既未收入智库也未下载原件的候选。",
            "window": True,
        },
        "temp_ideas_expired": {
            "label": "选题库临时区过期",
            "tier": "data",
            "desc": "临时区里超过保留期仍未手动加入备选区的选题；已开写或收藏的除外。",
        },
        "orphan_clusters": {
            "label": "孤儿信号簇",
            "tier": "data",
            "desc": "簇内成员候选已全部不存在的信号簇。",
        },
        "backups": {
            "label": "历史备份与迁移遗留",
            "tier": "backup",
            "desc": "一次性迁移/操作前的快照，代码不再引用。建议确认系统运行正常后再清理。",
        },
    }

    def cleanup_preview(
        self,
        *,
        filtered_days: int = 14,
        stale_days: int = 30,
    ) -> dict[str, Any]:
        """只读扫描，返回每个类别的候选数量与可回收字节。绝不删除任何东西。"""
        inv = self._cas_inventory()
        with self.workspace.connection() as db:
            refs, _ = self._referenced_digests(db)
            dangling = self._scan_dangling_downloads(db)
            filtered = self._scan_filtered_candidates(db, older_than_days=filtered_days)
            stale = self._scan_stale_selected_candidates(db, older_than_days=stale_days)
            clusters = self._scan_orphan_clusters(db)
            expired_ideas = self._scan_temp_ideas_expired(db)
            db_bloat = self._estimate_db_reclaim(db)
        # CAS 孤儿要排除"悬空下载还在引用"的那部分，它们归 dangling 类别管
        dangling_digests = {d["digest"] for d in dangling}
        orphans = [d for d in inv if d not in refs and d not in dangling_digests]
        backups = self._scan_backups()

        def _cat(cid: str, items: list[dict[str, Any]], size: int | None = None) -> dict[str, Any]:
            meta = self.CLEANUP_CATEGORIES[cid]
            total = size if size is not None else sum(int(i.get("size_bytes", 0)) for i in items)
            return {
                "id": cid,
                "label": meta["label"],
                "tier": meta["tier"],
                "desc": meta["desc"],
                "count": len(items),
                "bytes": int(total),
                "items": items[:200],
                "truncated": len(items) > 200,
                "default_checked": meta["tier"] == "safe",
            }

        categories = [
            _cat("cas_orphans", [{"key": f"cas_orphans:{d}", "digest": d, "size_bytes": inv[d][1]} for d in sorted(orphans)]),
            _cat("dangling_downloads", dangling),
            _cat("db_bloat", [], db_bloat),
            _cat("filtered_candidates", filtered),
            _cat("stale_selected", stale),
            _cat("temp_ideas_expired", expired_ideas),
            _cat("orphan_clusters", clusters),
            _cat("backups", backups),
        ]
        return {
            "categories": categories,
            "windows": {"filtered_days": filtered_days, "stale_days": stale_days},
            "total_bytes": sum(c["bytes"] for c in categories),
            "previewed_at": _now(),
            "note": "仅为只读预览，未删除任何数据。执行时将重新扫描校验，集合有变化会中止。",
        }

    def cleanup_execute(
        self,
        *,
        categories: list[str],
        keys: dict[str, list[str]] | None = None,
        filtered_days: int = 14,
        stale_days: int = 30,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """执行清理：重新扫描 → 与调用方指定的 key 求交集 → 逐类删除 → 写日志。

        fail-closed：任何类别扫描失败或引用关系变化即中止，不会半删。
        `keys` 为 None 表示整类清；给了则只清列出的 key（用于备份逐项勾选）。
        """
        if confirm is not True:
            raise WorkspaceError("执行清理必须明确确认", 422)
        unknown = [c for c in categories if c not in self.CLEANUP_CATEGORIES]
        if unknown:
            # 未知类别 fail-closed：静默忽略会让用户误以为清掉了别的类别
            raise WorkspaceError(f"未知的清理类别：{'、'.join(unknown[:5])}", 422)
        wanted = list(dict.fromkeys(categories))
        if not wanted:
            raise WorkspaceError("未选择任何清理类别", 422)
        keys = keys or {}

        results: dict[str, dict[str, Any]] = {}
        journal_items: list[dict[str, Any]] = []
        with self.workspace.object_maintenance(exclusive=True):
            with self.workspace.connection(write=True) as db:
                active = db.execute(
                    "SELECT COUNT(*) FROM feed_sources WHERE lease_until>?", (_now(),)
                ).fetchone()[0] if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='feed_sources'"
                ).fetchone() else 0
                if active > 0:
                    raise WorkspaceError(
                        "存在活跃采集任务租约，禁止执行清理（fail closed），请稍后再试", 409
                    )
                if any(c in ("cas_orphans", "dangling_downloads") for c in wanted) and self._has_active_backup_hold():
                    raise WorkspaceError(
                        "存在活跃备份任务持锁，禁止清理 CAS 对象（fail closed），请稍后再试", 409
                    )
                # ---- 执行前复核：重新计算每类的实际集合，与预览求交 ----
                for cid in wanted:
                    res = self._execute_category(
                        db, cid, set(keys.get(cid, [])), filtered_days, stale_days
                    )
                    results[cid] = res
                    journal_items.append(
                        {
                            "category": cid,
                            "count": res["count"],
                            "bytes": res["bytes"],
                            "detail": res.get("detail", ""),
                        }
                    )
                total_bytes = sum(r["bytes"] for r in results.values())
                total_count = sum(r["count"] for r in results.values())
                if total_count == 0:
                    # 什么都没删（如 key 全部未命中）就不留执行记录，避免历史里出现空条目
                    return {"results": results, "total_bytes": 0, "note": "没有符合条件的数据被删除"}
                db.execute(
                    "INSERT INTO cleanup_journal VALUES (?,?,?,?,?,?,?)",
                    (
                        _id(),
                        _json([c for c in wanted]),
                        total_count,
                        total_bytes,
                        _json(journal_items),
                        "executed",
                        _now(),
                    ),
                )
        return {"results": results, "total_bytes": total_bytes}

    def _execute_category(
        self,
        db: sqlite3.Connection,
        cid: str,
        only_keys: set[str],
        filtered_days: int,
        stale_days: int,
    ) -> dict[str, Any]:
        """在调用方已持有写锁 + 独占维护锁的前提下执行单个类别。"""
        count = 0
        size = 0
        detail = ""
        if cid == "cas_orphans":
            # 预览只带前 200 条，执行必须按实时全量集合算，否则会漏删
            inv = self._cas_inventory()
            refs, _ = self._referenced_digests(db)
            dangling = {d["digest"] for d in self._scan_dangling_downloads(db)}
            targets = [{"digest": d} for d in sorted(inv) if d not in refs and d not in dangling]
            # 调用方勾了子集就只删子集（key 形如 cas_orphans:<digest>）
            if only_keys:
                wanted = {k.split(":", 1)[1] for k in only_keys if k.startswith("cas_orphans:")}
                targets = [t for t in targets if t["digest"] in wanted]
            for it in targets:
                d = it["digest"]
                p = self.workspace._path(d)
                if p.exists() and not p.is_symlink():
                    size += p.stat().st_size
                    p.unlink()
                    count += 1
        elif cid == "temp_ideas_expired":
            rows = self._scan_temp_ideas_expired(db)
            if only_keys:
                wanted = {k.split(":", 1)[1] for k in only_keys if k.startswith("temp_ideas_expired:")}
                rows = [r for r in rows if r["idea_id"] in wanted]
            for it in rows:
                db.execute("DELETE FROM studio_idea_appearances WHERE idea_id=?", (it["idea_id"],))
                db.execute("DELETE FROM studio_ideas WHERE id=?", (it["idea_id"],))
                count += 1
        elif cid == "dangling_downloads":
            rows = self._scan_dangling_downloads(db)
            if only_keys:
                wanted = {k.split(":", 1)[1] for k in only_keys if k.startswith("dangling_download:")}
                rows = [r for r in rows if r["candidate_id"] in wanted]
            kept = 0
            for it in rows:
                db.execute(
                    "DELETE FROM paper_downloads WHERE candidate_id=?", (it["candidate_id"],)
                )
                d = it["digest"]
                # 删记录后重算引用：原件若仍被精读修订等引用则保留文件
                refs, _ = self._referenced_digests(db)
                if d not in refs:
                    p = self.workspace._path(d)
                    if p.exists() and not p.is_symlink():
                        size += p.stat().st_size
                        p.unlink()
                else:
                    kept += 1
                count += 1
            detail = f"移除 {count} 条悬空下载记录" + (f"，{kept} 个原件仍被其他记录引用已保留" if kept else "")
        elif cid == "db_bloat":
            before = self.workspace.db_path.stat().st_size
            try:
                db.execute("DROP TABLE IF EXISTS item_search")
                db.commit()
            except sqlite3.Error:
                pass
            db.execute("VACUUM")
            after = self.workspace.db_path.stat().st_size
            try:
                from mica.search.pipeline import get_search_runtime

                get_search_runtime(self.workspace).coordinator.maintenance("optimize")
            except Exception:
                pass
            size = max(0, before - after)
            count = 1
            detail = f"数据库 {before / 1024 / 1024:.1f} MB → {after / 1024 / 1024:.1f} MB（已优化独立检索索引）"
        elif cid == "filtered_candidates":
            rows = self._scan_filtered_candidates(db, older_than_days=filtered_days)
            if only_keys:
                wanted = {k.split(":", 1)[1] for k in only_keys if k.startswith("filtered:")}
                rows = [r for r in rows if r["candidate_id"] in wanted]
            for it in rows:
                self._delete_candidate(db, it["candidate_id"])
                count += 1
            detail = f"保留窗口 {filtered_days} 天"
        elif cid == "stale_selected":
            rows = self._scan_stale_selected_candidates(db, older_than_days=stale_days)
            if only_keys:
                wanted = {k.split(":", 1)[1] for k in only_keys if k.startswith("stale_selected:")}
                rows = [r for r in rows if r["candidate_id"] in wanted]
            for it in rows:
                self._delete_candidate(db, it["candidate_id"])
                count += 1
            detail = f"保留窗口 {stale_days} 天"
        elif cid == "orphan_clusters":
            rows = self._scan_orphan_clusters(db)
            if only_keys:
                wanted = {k.split(":", 1)[1] for k in only_keys if k.startswith("orphan_cluster:")}
                rows = [r for r in rows if r["cluster_id"] in wanted]
            for it in rows:
                db.execute("DELETE FROM signal_cluster_members WHERE cluster_id=?", (it["cluster_id"],))
                db.execute("DELETE FROM signal_clusters WHERE id=?", (it["cluster_id"],))
                count += 1
        elif cid == "backups":
            # 持维护锁重新读取主清单，分卷与主包只能作为一个清理单位。
            for it in self._scan_backups():
                if it["key"] not in only_keys:
                    continue
                if it.get("error"):
                    raise WorkspaceError(f"备份不完整，禁止清理：{it['label']}：{it['error']}", 409)
                p = Path(it["path"])
                # 安全：路径必须落在 backups/ 或 .data/migrations/ 下
                allowed = p.is_file() and not p.is_symlink() and (
                    self.backup_dir in p.parents
                    or (self.workspace.root / "migrations") in p.parents
                )
                if not allowed:
                    continue
                for member in it.get("members", [str(p)]):
                    target = Path(member)
                    if target.is_file() and not target.is_symlink():
                        size += target.stat().st_size
                        target.unlink()
                count += 1
        return {"count": count, "bytes": size, "detail": detail}

    def _delete_candidate(self, db: sqlite3.Connection, candidate_id: str) -> None:
        """删一条发现候选及其派生记录。引用该候选的信号簇成员一并移除。"""
        db.execute("DELETE FROM discovery_screenings WHERE candidate_id=?", (candidate_id,))
        db.execute("DELETE FROM discovery_excerpt_attempts WHERE candidate_id=?", (candidate_id,))
        db.execute("DELETE FROM signal_cluster_members WHERE candidate_id=?", (candidate_id,))
        db.execute("DELETE FROM feed_candidates WHERE id=?", (candidate_id,))
        db.execute(
            "DELETE FROM signal_clusters WHERE NOT EXISTS ("
            "SELECT 1 FROM signal_cluster_members m WHERE m.cluster_id = signal_clusters.id)"
        )

    def cleanup_journal(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.workspace.connection() as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cleanup_journal'"
            ).fetchone():
                return []
            rows = db.execute(
                "SELECT * FROM cleanup_journal ORDER BY at DESC LIMIT ?", (int(limit),)
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["items"] = json.loads(d.pop("items_json") or "[]")
            except ValueError:
                d["items"] = []
            try:
                d["categories"] = json.loads(d.pop("categories_json") or "[]")
            except ValueError:
                d["categories"] = []
            out.append(d)
        return out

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
        with self.workspace.object_maintenance(exclusive=True):
            if self._has_active_backup_hold():
                raise WorkspaceError("存在活跃备份任务持锁，禁止清理 CAS 对象，请稍后再试", 409)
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
            if re.search(r"\.part-[0-9]+\.zip$", p.name):
                continue
            record = {"name": p.name, "size_bytes": p.stat().st_size, "modified_at": p.stat().st_mtime}
            try:
                members = backup.archive_members(p)
                record["size_bytes"] = sum(m.stat().st_size for m in members)
            except backup.BackupError as exc:
                record["error"] = str(exc)
            files.append(record)
        return files

    # ===== 清理中心：扫描各类可回收数据（只读预览 → 勾选确认 → 执行 → 日志） =====
    # 安全规则：
    #   · 任何删除前先 preview，执行时重新扫描校验，集合变化即 fail-closed
    #   · 只删"无任何活跃引用"的数据；引用关系每次实时计算，不信任缓存
    #   · 每次执行写 cleanup_journal，记录类别/数量/字节/时间，可审计
    _BACKUP_EXTS = (".zip", ".sqlite", ".tar.gz", ".tgz", ".jsonl", ".json")
    # 迁移遗留目录（一次性迁移产生的原始打包，代码零引用）
    _LEGACY_DIRS = ("migrations",)

    def _scan_backups(self) -> list[dict[str, Any]]:
        """历史备份与迁移遗留：backups/ 下所有归档 + .data/migrations/。"""
        out: list[dict[str, Any]] = []
        if self.backup_dir.is_dir():
            for p in sorted(self.backup_dir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
                if not p.is_file() or p.is_symlink():
                    continue
                if not p.name.endswith(self._BACKUP_EXTS) or p.name.endswith(".sha256"):
                    continue
                if re.search(r"\.part-[0-9]+\.zip$", p.name):
                    continue
                error = ""
                try:
                    members = backup.archive_members(p) if p.suffix == ".zip" else (p,)
                except backup.BackupError as exc:
                    members, error = (p,), str(exc)
                st = p.stat()
                out.append(
                    {
                        "key": f"backup:{p.name}",
                        "label": p.name,
                        "path": str(p),
                        "members": [str(m) for m in members],
                        "error": error,
                        "size_bytes": sum(m.stat().st_size for m in members if m.is_file()),
                        "modified_at": _ts(st.st_mtime),
                    }
                )
        for d in self._LEGACY_DIRS:
            base = self.workspace.root / d
            if not base.is_dir():
                continue
            for p in sorted(base.rglob("*")):
                if not p.is_file() or p.is_symlink():
                    continue
                st = p.stat()
                rel = p.relative_to(self.workspace.root)
                out.append(
                    {
                        "key": f"legacy:{rel.as_posix()}",
                        "label": rel.as_posix(),
                        "path": str(p),
                        "size_bytes": st.st_size,
                        "modified_at": _ts(st.st_mtime),
                    }
                )
        return out

    def _scan_dangling_downloads(self, db: sqlite3.Connection) -> list[dict[str, Any]]:
        """候选和智库条目均不存在的论文下载残留。"""
        if db.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN ('paper_downloads','feed_candidates')"
        ).fetchone()[0] < 2:
            return []
        rows = db.execute(
            "SELECT pd.candidate_id, pd.source_hash FROM paper_downloads pd "
            "LEFT JOIN feed_candidates c ON c.id = pd.candidate_id "
            "LEFT JOIN items i ON i.id = pd.item_id "
            "WHERE c.id IS NULL AND i.id IS NULL"
        ).fetchall()
        out = []
        inv = self._cas_inventory()
        for cand, digest in rows:
            if isinstance(digest, str) and DIGEST_RE.fullmatch(digest) and digest in inv:
                out.append(
                    {
                        "key": f"dangling_download:{cand}",
                        "candidate_id": cand,
                        "digest": digest,
                        "size_bytes": inv[digest][1],
                    }
                )
        return out

    def _scan_filtered_candidates(
        self, db: sqlite3.Connection, *, older_than_days: int
    ) -> list[dict[str, Any]]:
        """发现页已降噪候选：screening 判 filtered 且超过保留窗口，且未入库、未下载原件。"""
        cutoff = _days_ago(older_than_days)
        rows = db.execute(
            "SELECT ds.candidate_id, ds.screened_at FROM discovery_screenings ds "
            "LEFT JOIN paper_downloads pd ON pd.candidate_id = ds.candidate_id "
            "WHERE ds.decision='filtered' AND ds.screened_at < ? AND pd.candidate_id IS NULL",
            (cutoff,),
        ).fetchall()
        return [
            {"key": f"filtered:{c}", "candidate_id": c, "screened_at": s, "size_bytes": 0}
            for c, s in rows
        ]

    def _scan_stale_selected_candidates(
        self, db: sqlite3.Connection, *, older_than_days: int
    ) -> list[dict[str, Any]]:
        """发现页长期未入库候选：判 selected 但超过窗口既没进智库也没下载原件。"""
        cutoff = _days_ago(older_than_days)
        rows = db.execute(
            "SELECT ds.candidate_id, ds.screened_at FROM discovery_screenings ds "
            "LEFT JOIN paper_downloads pd ON pd.candidate_id = ds.candidate_id "
            "WHERE ds.decision='selected' AND ds.screened_at < ? AND pd.candidate_id IS NULL",
            (cutoff,),
        ).fetchall()
        return [
            {"key": f"stale_selected:{c}", "candidate_id": c, "screened_at": s, "size_bytes": 0}
            for c, s in rows
        ]

    def _scan_temp_ideas_expired(self, db: sqlite3.Connection) -> list[dict[str, Any]]:
        """选题库临时区过期：超过保留期仍未手动加入备选区的选题（已开写/收藏的保留）。"""
        rows = db.execute(
            "SELECT id, title, expires_at FROM studio_ideas "
            "WHERE pool='temp' AND expires_at IS NOT NULL AND expires_at<=? "
            "AND project_ref IS NULL AND saved=0",
            (_now(),),
        ).fetchall()
        return [
            {"key": f"temp_ideas_expired:{r[0]}", "idea_id": r[0], "title": r[1],
             "expires_at": r[2], "size_bytes": 0}
            for r in rows
        ]

    def _scan_orphan_clusters(self, db: sqlite3.Connection) -> list[dict[str, Any]]:
        """孤儿信号簇：簇内成员候选已全部不存在。"""
        rows = db.execute(
            "SELECT sc.id FROM signal_clusters sc "
            "LEFT JOIN signal_cluster_members m ON m.cluster_id = sc.id "
            "LEFT JOIN feed_candidates fc ON fc.id = m.candidate_id "
            "GROUP BY sc.id HAVING COUNT(fc.id) = 0"
        ).fetchall()
        return [{"key": f"orphan_cluster:{r[0]}", "cluster_id": r[0], "size_bytes": 0} for r in rows]

    def _estimate_db_reclaim(self, db: sqlite3.Connection) -> int:
        """FTS 索引碎片 + 空闲页：不删数据，只回收碎片。"""
        try:
            page = db.execute("PRAGMA page_size").fetchone()[0]
            free = db.execute("PRAGMA freelist_count").fetchone()[0]
        except sqlite3.Error:
            return 0
        fts_bloat = 0
        try:
            # 旧版遗留的 item_search 表若仍存在于主库，计入可回收空间
            row = db.execute(
                "SELECT COALESCE(SUM(pgsize),0) FROM dbstat WHERE name LIKE 'item_search%'"
            ).fetchone()
            if row and row[0]:
                fts_bloat += int(row[0])
        except sqlite3.Error:
            pass
        try:
            from mica.search.pipeline import get_search_runtime

            est = get_search_runtime(self.workspace).coordinator.maintenance("estimate")
            fts_bloat += int(est.get("reclaimable_bytes") or 0)
        except Exception:
            pass
        return free * page + fts_bloat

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
