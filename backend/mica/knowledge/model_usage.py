"""按 UTC 统计实际模型响应报告的 Token，无请求正文或凭据。"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from .workspace import WorkspaceStore

APP_LABELS = {
    "": "历史未归因",
    "other": "其他模型调用",
    "default": "默认模型调用",
    "chat": "工作区对话",
    "reading": "精读伴读",
    "studio_chat": "工坊对话",
    "writing": "工坊写作",
    "collection": "来源推荐",
    "screening": "AI 筛选与提炼",
    "briefing": "每日简报",
    "research": "专题深挖",
    "audit": "成稿审计",
    "visual": "配图诊断",
    "sleep": "睡梦复盘",
    "profile": "人物画像分析",
    "domain_policy": "领域策略生成",
    "connection_test": "模型连通测试",
}

SCHEMA = """CREATE TABLE IF NOT EXISTS model_token_usage_daily (
    day TEXT NOT NULL,
    model_id TEXT NOT NULL,
    protocol TEXT NOT NULL,
    app TEXT NOT NULL DEFAULT '',
    requests INTEGER NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    input_reports INTEGER NOT NULL,
    output_reports INTEGER NOT NULL,
    PRIMARY KEY (day, model_id, protocol, app)
)"""


def ensure_app_dimension(db: sqlite3.Connection) -> None:
    """旧表无 app 维度时原地重建；历史用量统一记为未标注（''），总量不受影响。"""
    cols = {row[1] for row in db.execute("PRAGMA table_info(model_token_usage_daily)")}
    if "app" in cols:
        return
    db.execute("ALTER TABLE model_token_usage_daily RENAME TO model_token_usage_daily_old")
    db.execute(SCHEMA)
    db.execute(
        """INSERT INTO model_token_usage_daily
               (day, model_id, protocol, app, requests, input_tokens, output_tokens, input_reports, output_reports)
           SELECT day, model_id, protocol, '', requests, input_tokens, output_tokens, input_reports, output_reports
           FROM model_token_usage_daily_old"""
    )
    db.execute("DROP TABLE model_token_usage_daily_old")


def _count(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else None


def _tokens(protocol: str, usage: Any) -> tuple[int | None, int | None]:
    if not isinstance(usage, dict):
        return None, None
    if protocol != "anthropic":
        return _count(usage.get("prompt_tokens")), _count(usage.get("completion_tokens"))

    # Messages 的 input_tokens 是未命中、也未写入缓存的部分。
    input_tokens = _count(usage.get("input_tokens"))
    for field in ("cache_read_input_tokens", "cache_creation_input_tokens"):
        if input_tokens is not None and usage.get(field) is not None:
            cached = _count(usage[field])
            input_tokens = _count(input_tokens + cached) if cached is not None else None
    return input_tokens, _count(usage.get("output_tokens"))


def record(workspace: WorkspaceStore, *, day: str, model_id: str, protocol: str, usage: Any,
           app: str = "") -> None:
    input_tokens, output_tokens = _tokens(protocol, usage)
    with workspace.connection(write=True) as db:
        db.execute(
            """INSERT INTO model_token_usage_daily
                   (day, model_id, protocol, app, requests, input_tokens, output_tokens, input_reports, output_reports)
               VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?)
               ON CONFLICT(day, model_id, protocol, app) DO UPDATE SET
                   requests=model_token_usage_daily.requests+1,
                   input_tokens=model_token_usage_daily.input_tokens+excluded.input_tokens,
                   output_tokens=model_token_usage_daily.output_tokens+excluded.output_tokens,
                   input_reports=model_token_usage_daily.input_reports+excluded.input_reports,
                   output_reports=model_token_usage_daily.output_reports+excluded.output_reports""",
            (day, model_id, protocol, app or "other", input_tokens or 0, output_tokens or 0,
             int(input_tokens is not None), int(output_tokens is not None)),
        )


def summary(db: sqlite3.Connection, days: int) -> dict[str, Any]:
    today = datetime.now(timezone.utc).date()
    start = (today - timedelta(days=days - 1)).isoformat()
    end = today.isoformat()
    models = [
        dict(row)
        for row in db.execute(
            """SELECT model_id, protocol, SUM(requests) AS requests,
                      SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens,
                      SUM(input_reports) AS input_reports, SUM(output_reports) AS output_reports
               FROM model_token_usage_daily WHERE day BETWEEN ? AND ?
               GROUP BY model_id, protocol
               ORDER BY SUM(input_tokens+output_tokens) DESC, model_id, protocol""",
            (start, end),
        )
    ]
    apps = [
        {**dict(row), "label": APP_LABELS.get(row["app"], row["app"])}
        for row in db.execute(
            """SELECT app, SUM(requests) AS requests,
                      SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens,
                      SUM(input_reports) AS input_reports, SUM(output_reports) AS output_reports
               FROM model_token_usage_daily WHERE day BETWEEN ? AND ?
               GROUP BY app
               ORDER BY SUM(input_tokens+output_tokens) DESC, app""",
            (start, end),
        )
    ]
    totals = {
        key: sum(row[key] for row in models)
        for key in ("requests", "input_tokens", "output_tokens", "input_reports", "output_reports")
    }
    return {"start_day": start, "end_day": end, "models": models, "apps": apps, **totals}
