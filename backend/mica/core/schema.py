"""跨模块共享表 DDL 统一注册与幂等初始化入口。"""

from __future__ import annotations

import sqlite3
from typing import Callable

SchemaMigrator = Callable[[sqlite3.Connection], None]

_SHARED_MIGRATORS: dict[str, SchemaMigrator] = {}


def register_shared_schema(name: str, migrator: SchemaMigrator) -> None:
    """注册跨模块共享表迁移器（按名称幂等覆盖，保持注册顺序）。"""
    clean = name.strip()
    if not clean:
        raise ValueError("shared schema name must be non-empty")
    _SHARED_MIGRATORS[clean] = migrator


def ensure_shared_schema(db: sqlite3.Connection) -> list[str]:
    """确保所有已注册的跨模块共享表均已创建，返回已执行的注册项名称列表。"""
    applied: list[str] = []
    for name, migrator in list(_SHARED_MIGRATORS.items()):
        migrator(db)
        applied.append(name)
    return applied


def track_search_changes(db: sqlite3.Connection, *tables: str) -> None:
    """计数随原事务提交或回滚，覆盖等长编辑、原地更新与跨进程写入。"""
    db.execute("CREATE TABLE IF NOT EXISTS search_generation (id INTEGER PRIMARY KEY, version INTEGER NOT NULL)")
    db.execute("INSERT OR IGNORE INTO search_generation VALUES (1, 0)")
    for table in tables:
        if not table.isidentifier():
            raise ValueError("invalid table name")
        for op in ("INSERT", "UPDATE", "DELETE"):
            db.execute(
                f"""CREATE TRIGGER IF NOT EXISTS search_{table}_{op} AFTER {op} ON {table}
                    BEGIN UPDATE search_generation SET version=version+1 WHERE id=1; END"""
            )


def _ensure_workspace_settings(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS workspace_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            revision_id TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )


def _ensure_paper_downloads(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS paper_downloads (
            candidate_id TEXT PRIMARY KEY REFERENCES feed_candidates(id) ON DELETE CASCADE,
            source_hash TEXT NOT NULL,
            item_id TEXT REFERENCES items(id) ON DELETE SET NULL
        )"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS paper_downloads_item ON paper_downloads(item_id)")


def _ensure_item_topics(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS item_topics (
            item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
            topic TEXT NOT NULL,
            is_primary INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            PRIMARY KEY (item_id, topic)
        )"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS item_topics_topic ON item_topics(topic, item_id)")


register_shared_schema("workspace_settings", _ensure_workspace_settings)
register_shared_schema("paper_downloads", _ensure_paper_downloads)
register_shared_schema("item_topics", _ensure_item_topics)
