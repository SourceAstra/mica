"""工作区每日预算及原有 UTC 用量账本。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from .workspace import WorkspaceError, WorkspaceStore, _id, _json, _now


DAILY_DEFAULTS = {"model": 50, "search": 20, "feed": 200}
_FIELDS = {
    "model": ("model", "daily_requests_cap"),
    "search": ("search", "daily_search_cap"),
    "feed": ("feed_budget", "daily_requests_cap"),
}
_LABELS = {"model": "模型调用", "search": "搜索", "feed": "公开来源抓取"}
_MAX_SAFE_INTEGER = 2**53 - 1
FEED_BUDGET_TABLE = "CREATE TABLE IF NOT EXISTS feed_daily_budget (day TEXT PRIMARY KEY, attempts INTEGER NOT NULL)"


class BudgetExhausted(WorkspaceError):
    def __init__(self, kind: str, cap: int):
        super().__init__(f"今日{_LABELS[kind]}预算已达上限（{cap} 次）", 429)
        self.kind = kind


def validate_limit(kind: str, value: Any) -> int:
    if type(value) is not int or not 0 <= value <= _MAX_SAFE_INTEGER:
        raise WorkspaceError(f"{_LABELS[kind]}每日上限须为 0 至 {_MAX_SAFE_INTEGER} 的整数", 422)
    return value


def read_limit(db: sqlite3.Connection, kind: str) -> int:
    key, field = _FIELDS[kind]
    try:
        row = db.execute("SELECT value FROM workspace_settings WHERE key=?", (key,)).fetchone()
    except sqlite3.OperationalError as exc:
        if str(exc) != "no such table: workspace_settings":
            raise
        row = None
    return int(json.loads(row[0]).get(field, DAILY_DEFAULTS[kind])) if row else DAILY_DEFAULTS[kind]


def usage(db: sqlite3.Connection, day: str, kind: str) -> dict[str, int]:
    if kind == "feed":
        row = db.execute("SELECT attempts FROM feed_daily_budget WHERE day=?", (day,)).fetchone()
    else:
        row = db.execute("SELECT used FROM budget_ledger WHERE day=? AND kind=?", (day, kind)).fetchone()
    return {"used": row[0] if row else 0, "cap": read_limit(db, kind)}


def _charge(kind: str, current: dict[str, int], amount: int) -> int:
    if type(amount) is not int or amount <= 0:
        raise WorkspaceError("预算扣减数必须为正整数", 422)
    used = current["used"] + amount
    if used > current["cap"]:
        raise BudgetExhausted(kind, current["cap"])
    return used


def reserve_feed(db: sqlite3.Connection, day: str, amount: int = 1) -> dict[str, int]:
    """与来源或补摘租约在同一个写事务中扣减。"""
    current = usage(db, day, "feed")
    used = _charge("feed", current, amount)
    db.execute("DELETE FROM feed_daily_budget WHERE day<?", (day,))
    db.execute(
        "INSERT INTO feed_daily_budget VALUES (?,?) ON CONFLICT(day) DO UPDATE SET attempts=excluded.attempts",
        (day, used),
    )
    return {"used": used, "cap": current["cap"]}


def reserve(db: sqlite3.Connection, kind: str, amount: int) -> dict[str, Any]:
    if kind not in _FIELDS:
        raise WorkspaceError("预算类别无效", 422)
    day = _now()[:10]
    if kind == "feed":
        return {"day": day, "kind": kind, **reserve_feed(db, day, amount)}
    current = usage(db, day, kind)
    used, cap = _charge(kind, current, amount), current["cap"]
    db.execute("DELETE FROM budget_ledger WHERE day<?", (day,))
    db.execute(
        """INSERT INTO budget_ledger (day,kind,used,cap) VALUES (?,?,?,?)
           ON CONFLICT(day,kind) DO UPDATE SET used=excluded.used,cap=excluded.cap""",
        (day, kind, used, cap),
    )
    return {"day": day, "kind": kind, "used": used, "cap": cap}


def summary(db: sqlite3.Connection) -> dict[str, Any]:
    day = _now()[:10]
    return {"day": day, **{kind: usage(db, day, kind) for kind in _FIELDS}}


def _revision(limits: dict[str, int]) -> str:
    return hashlib.sha256(_json(limits).encode()).hexdigest()


def record(db: sqlite3.Connection) -> dict[str, Any]:
    budget = summary(db)
    return {"revision_id": _revision({kind: budget[kind]["cap"] for kind in _FIELDS}), "budget": budget}


def configure(workspace: WorkspaceStore, body: dict[str, Any]) -> dict[str, Any]:
    limits = body.get("limits")
    if not isinstance(limits, dict) or not limits or limits.keys() - _FIELDS.keys():
        raise WorkspaceError("请提供要调整的每日预算", 422)
    changes = {kind: validate_limit(kind, value) for kind, value in limits.items()}
    expected = body.get("revision_id")
    if not isinstance(expected, str):
        raise WorkspaceError("请刷新每日预算后再保存", 422)
    with workspace.connection(write=True) as db:
        current = {kind: read_limit(db, kind) for kind in _FIELDS}
        if _revision(current) != expected:
            raise WorkspaceError("每日预算已变化，请重新加载后保存", 409)
        for kind, cap in changes.items():
            if cap == current[kind]:
                continue
            key, field = _FIELDS[kind]
            row = db.execute("SELECT value FROM workspace_settings WHERE key=?", (key,)).fetchone()
            value = json.loads(row[0]) if row else {}
            value[field] = cap
            db.execute(
                """INSERT INTO workspace_settings (key,value,revision_id,updated_at) VALUES (?,?,?,?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value,
                     revision_id=excluded.revision_id,updated_at=excluded.updated_at""",
                (key, _json(value), _id(), _now()),
            )
        return record(db)
