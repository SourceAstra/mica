"""工作区每日预算及原有 UTC 用量账本（含每日模型费用熔断）。"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from typing import Any

from mica.config import runtime_config

from . import model_usage
from .model_pricing import resolve_pricing
from .workspace import WorkspaceError, WorkspaceStore, _id, _json, _now


DAILY_DEFAULTS = {"model": 500, "search": 100}
DEFAULT_DAILY_COST_CAP_CNY = 1.0
_MAX_COST_CAP_CNY = 100_000.0
_FIELDS = {
    "model": ("model", "daily_requests_cap"),
    "search": ("search", "daily_search_cap"),
}
_CONFIGURABLE_KINDS = ("search",)
_LABELS = {"model": "模型调用", "search": "搜索"}
_MAX_SAFE_INTEGER = 2**53 - 1


class BudgetExhausted(WorkspaceError):
    def __init__(self, kind: str, cap: int | float, *, reason: str = "count", used: float | None = None):
        if reason == "cost":
            msg = (
                f"今日模型费用预算已达上限（已用 ¥{(used or 0.0):.2f} / 上限 ¥{float(cap):.2f}），"
                "请在「设置 → 模型与费用」调整每日费用上限"
            )
        else:
            msg = f"今日{_LABELS[kind]}预算已达上限（{cap} 次）"
        super().__init__(msg, 429)
        self.kind = kind
        self.reason = reason


def validate_limit(kind: str, value: Any) -> int:
    if type(value) is not int or not 0 <= value <= _MAX_SAFE_INTEGER:
        raise WorkspaceError(f"{_LABELS[kind]}每日上限须为 0 至 {_MAX_SAFE_INTEGER} 的整数", 422)
    return value


def validate_cost_limit(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WorkspaceError("每日模型费用上限须为数字（人民币元）", 422)
    num = float(value)
    if not math.isfinite(num) or num < 0 or num > _MAX_COST_CAP_CNY:
        raise WorkspaceError(f"每日模型费用上限须在 0 至 {int(_MAX_COST_CAP_CNY)} 元之间", 422)
    return round(num, 2)


def read_limit(db: sqlite3.Connection, kind: str) -> int:
    if kind == "model":
        # 模型每日请求次数兜底仅读 TOML，避免老库 SQLite 残留 100 遮蔽配置中心。
        return int(runtime_config.get("budget", "daily_requests_cap"))
    key, field = _FIELDS[kind]
    try:
        row = db.execute("SELECT value FROM workspace_settings WHERE key=?", (key,)).fetchone()
    except sqlite3.OperationalError as exc:
        if str(exc) != "no such table: workspace_settings":
            raise
        row = None
    return int(json.loads(row[0]).get(field, DAILY_DEFAULTS[kind])) if row else DAILY_DEFAULTS[kind]


def read_cost_limit(db: sqlite3.Connection) -> float:
    try:
        row = db.execute("SELECT value FROM workspace_settings WHERE key='model'").fetchone()
    except sqlite3.OperationalError as exc:
        if str(exc) != "no such table: workspace_settings":
            raise
        row = None
    if not row:
        return DEFAULT_DAILY_COST_CAP_CNY
    raw = json.loads(row[0]).get("daily_cost_cap_cny", DEFAULT_DAILY_COST_CAP_CNY)
    try:
        return round(max(0.0, float(raw)), 2)
    except (TypeError, ValueError):
        return DEFAULT_DAILY_COST_CAP_CNY


def usage(db: sqlite3.Connection, day: str, kind: str) -> dict[str, int]:
    row = db.execute("SELECT used FROM budget_ledger WHERE day=? AND kind=?", (day, kind)).fetchone()
    return {"used": row[0] if row else 0, "cap": read_limit(db, kind)}


def _charge(kind: str, current: dict[str, int], amount: int) -> int:
    if type(amount) is not int or amount <= 0:
        raise WorkspaceError("预算扣减数必须为正整数", 422)
    used = current["used"] + amount
    if used > current["cap"]:
        raise BudgetExhausted(kind, current["cap"])
    return used


def reserve(
    db: sqlite3.Connection,
    kind: str,
    amount: int,
    *,
    custom_pricing_map: dict[Any, Any] | None = None,
    model_id: str = "",
    protocol: str = "",
    custom_pricing: dict[str, Any] | None = None,
    estimated_input_tokens: int = 0,
) -> dict[str, Any]:
    if kind not in _FIELDS:
        raise WorkspaceError("预算类别无效", 422)
    day = _now()[:10]
    if kind == "model":
        cost_cap = read_cost_limit(db)
        if cost_cap > 0:
            cost_info = model_usage.today_cost(db, day, custom_pricing_map=custom_pricing_map)
            min_call_cost = 0.0
            if model_id or protocol:
                effective_custom = custom_pricing or model_usage._lookup_custom_pricing(
                    custom_pricing_map, model_id, protocol
                )
                pricing = resolve_pricing(model_id, protocol, effective_custom)
                # 未定价与本机免费模型统一按 ¥0 计入金额护栏（仍受每日请求次数限制）。
                if pricing.source not in ("unpriced", "local_free") and estimated_input_tokens > 0:
                    min_call_cost = max(0, int(estimated_input_tokens)) * pricing.input_per_1m / 1_000_000.0
            if cost_info["cost_cny"] >= cost_cap or (
                min_call_cost > 0 and cost_info["cost_cny"] + min_call_cost > cost_cap
            ):
                raise BudgetExhausted("model", cost_cap, reason="cost", used=cost_info["cost_cny"])
    current = usage(db, day, kind)
    used, cap = _charge(kind, current, amount), current["cap"]
    db.execute("DELETE FROM budget_ledger WHERE day<?", (day,))
    db.execute(
        """INSERT INTO budget_ledger (day,kind,used,cap) VALUES (?,?,?,?)
           ON CONFLICT(day,kind) DO UPDATE SET used=excluded.used,cap=excluded.cap""",
        (day, kind, used, cap),
    )
    return {"day": day, "kind": kind, "used": used, "cap": cap}


def summary(db: sqlite3.Connection, *, custom_pricing_map: dict[Any, Any] | None = None) -> dict[str, Any]:
    day = _now()[:10]
    cost_info = model_usage.today_cost(db, day, custom_pricing_map=custom_pricing_map)
    return {
        "day": day,
        **{kind: usage(db, day, kind) for kind in _FIELDS},
        "cost": {
            "used": round(cost_info["cost_cny"], 4),
            "cap": read_cost_limit(db),
            "saved": round(cost_info["cache_saved_cny"], 4),
            "currency": "CNY",
            "unpriced_models": cost_info.get("unpriced_models", []),
        },
    }


def _revision(limits: dict[str, Any]) -> str:
    return hashlib.sha256(_json(limits).encode()).hexdigest()


def record(db: sqlite3.Connection, *, custom_pricing_map: dict[Any, Any] | None = None) -> dict[str, Any]:
    budget = summary(db, custom_pricing_map=custom_pricing_map)
    caps: dict[str, Any] = {kind: budget[kind]["cap"] for kind in _CONFIGURABLE_KINDS}
    caps["cost"] = budget["cost"]["cap"]
    return {"revision_id": _revision(caps), "budget": budget}


def configure(
    workspace: WorkspaceStore,
    body: dict[str, Any],
    *,
    custom_pricing_map: dict[Any, Any] | None = None,
) -> dict[str, Any]:
    limits = body.get("limits")
    allowed_keys = set(_CONFIGURABLE_KINDS) | {"cost"}
    if not isinstance(limits, dict) or not limits or limits.keys() - allowed_keys:
        raise WorkspaceError("请提供要调整的每日预算", 422)
    changes: dict[str, int] = {
        kind: validate_limit(kind, value)
        for kind, value in limits.items()
        if kind in _CONFIGURABLE_KINDS
    }
    cost_change = validate_cost_limit(limits["cost"]) if "cost" in limits else None

    expected = body.get("revision_id")
    if not isinstance(expected, str):
        raise WorkspaceError("请刷新每日预算后再保存", 422)
    with workspace.connection(write=True) as db:
        current: dict[str, Any] = {kind: read_limit(db, kind) for kind in _CONFIGURABLE_KINDS}
        current_cost = read_cost_limit(db)
        current["cost"] = current_cost
        if _revision(current) != expected:
            raise WorkspaceError("每日预算已变化，请重新加载后保存", 409)

        model_updates: dict[str, Any] = {}
        for kind, cap in changes.items():
            if cap == current[kind]:
                continue
            key, field = _FIELDS[kind]
            if key == "model":
                model_updates[field] = cap
            else:
                row = db.execute("SELECT value FROM workspace_settings WHERE key=?", (key,)).fetchone()
                value = json.loads(row[0]) if row else {}
                value[field] = cap
                db.execute(
                    """INSERT INTO workspace_settings (key,value,revision_id,updated_at) VALUES (?,?,?,?)
                       ON CONFLICT(key) DO UPDATE SET value=excluded.value,
                         revision_id=excluded.revision_id,updated_at=excluded.updated_at""",
                    (key, _json(value), _id(), _now()),
                )

        if cost_change is not None and cost_change != current_cost:
            model_updates["daily_cost_cap_cny"] = cost_change

        if model_updates:
            row = db.execute("SELECT value FROM workspace_settings WHERE key='model'").fetchone()
            value = json.loads(row[0]) if row else {}
            value.update(model_updates)
            db.execute(
                """INSERT INTO workspace_settings (key,value,revision_id,updated_at) VALUES ('model',?,?,?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value,
                     revision_id=excluded.revision_id,updated_at=excluded.updated_at""",
                (_json(value), _id(), _now()),
            )
        return record(db, custom_pricing_map=custom_pricing_map)
