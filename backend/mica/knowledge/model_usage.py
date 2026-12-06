"""按 UTC 统计实际模型响应报告的 Token、缓存命中与费用（CNY），无请求正文或凭据。"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from .model_pricing import CURRENCY, calculate_cost, resolve_pricing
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
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    cache_reports INTEGER NOT NULL DEFAULT 0,
    cost_cny REAL NOT NULL DEFAULT 0.0,
    cache_saved_cny REAL NOT NULL DEFAULT 0.0,
    cost_reports INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, model_id, protocol, app)
)"""

_MIGRATE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("cache_read_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("cache_write_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("cache_reports", "INTEGER NOT NULL DEFAULT 0"),
    ("cost_cny", "REAL NOT NULL DEFAULT 0.0"),
    ("cache_saved_cny", "REAL NOT NULL DEFAULT 0.0"),
    ("cost_reports", "INTEGER NOT NULL DEFAULT 0"),
)


def ensure_app_dimension(db: sqlite3.Connection) -> None:
    """兼容旧版表结构：无 app 维度则原地重建，缺少缓存/计费列则原地追加。"""
    cols = {row[1] for row in db.execute("PRAGMA table_info(model_token_usage_daily)")}
    if "app" not in cols:
        db.execute("ALTER TABLE model_token_usage_daily RENAME TO model_token_usage_daily_old")
        db.execute(SCHEMA)
        db.execute(
            """INSERT INTO model_token_usage_daily
                   (day, model_id, protocol, app, requests, input_tokens, output_tokens, input_reports, output_reports)
               SELECT day, model_id, protocol, '', requests, input_tokens, output_tokens, input_reports, output_reports
               FROM model_token_usage_daily_old"""
        )
        db.execute("DROP TABLE model_token_usage_daily_old")
        cols = {row[1] for row in db.execute("PRAGMA table_info(model_token_usage_daily)")}

    for col_name, col_def in _MIGRATE_COLUMNS:
        if col_name not in cols:
            db.execute(f"ALTER TABLE model_token_usage_daily ADD COLUMN {col_name} {col_def}")


def _count(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else None


def extract_usage(protocol: str, usage: Any) -> dict[str, int | bool | None]:
    """统一抽取 OpenAI / Anthropic / 国产模型响应中的输入、输出与缓存 Token。"""
    if not isinstance(usage, dict):
        return {
            "input_tokens": None,
            "output_tokens": None,
            "cache_read_tokens": None,
            "cache_write_tokens": None,
            "has_cache": False,
        }

    if protocol == "anthropic":
        # Messages API 的 input_tokens 是未命中且未写入缓存的部分，总输入需合并缓存读写。
        raw_in = _count(usage.get("input_tokens"))
        cache_read = _count(usage.get("cache_read_input_tokens"))
        cache_write = _count(usage.get("cache_creation_input_tokens"))
        total_in = raw_in
        for part in (cache_read, cache_write):
            if total_in is not None and part is not None:
                total_in = _count(total_in + part)
        return {
            "input_tokens": total_in,
            "output_tokens": _count(usage.get("output_tokens")),
            "cache_read_tokens": cache_read,
            "cache_write_tokens": cache_write,
            "has_cache": (cache_read is not None) or (cache_write is not None),
        }

    total_in = _count(usage.get("prompt_tokens"))
    if total_in is None:
        total_in = _count(usage.get("input_tokens"))
    out = _count(usage.get("completion_tokens"))
    if out is None:
        out = _count(usage.get("output_tokens"))

    details = usage.get("prompt_tokens_details") if isinstance(usage.get("prompt_tokens_details"), dict) else None
    cache_read = _count(details.get("cached_tokens")) if details else None
    if cache_read is None:
        cache_read = _count(usage.get("prompt_cache_hit_tokens"))
    if cache_read is None:
        cache_read = _count(usage.get("cached_tokens"))

    cache_write = _count(details.get("cache_creation_tokens")) if details else None
    if cache_write is None:
        cache_write = _count(usage.get("cache_creation_input_tokens"))

    has_cache = (cache_read is not None) or (cache_write is not None) or (details is not None)
    if total_in is not None:
        if cache_read is not None:
            cache_read = min(cache_read, total_in)
        if cache_write is not None:
            cache_write = min(cache_write, max(0, total_in - (cache_read or 0)))

    return {
        "input_tokens": total_in,
        "output_tokens": out,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "has_cache": has_cache,
    }


def _tokens(protocol: str, usage: Any) -> tuple[int | None, int | None]:
    extracted = extract_usage(protocol, usage)
    in_tok = extracted["input_tokens"]
    out_tok = extracted["output_tokens"]
    return (
        in_tok if isinstance(in_tok, int) else None,
        out_tok if isinstance(out_tok, int) else None,
    )


def record(
    workspace: WorkspaceStore,
    *,
    day: str,
    model_id: str,
    protocol: str,
    usage: Any,
    app: str = "",
    custom_pricing: dict[str, Any] | None = None,
) -> None:
    info = extract_usage(protocol, usage)
    in_tok = info["input_tokens"] if isinstance(info["input_tokens"], int) else None
    out_tok = info["output_tokens"] if isinstance(info["output_tokens"], int) else None
    cr_tok = info["cache_read_tokens"] if isinstance(info["cache_read_tokens"], int) else 0
    cw_tok = info["cache_write_tokens"] if isinstance(info["cache_write_tokens"], int) else 0
    has_cache = bool(info["has_cache"])

    pricing = resolve_pricing(model_id, protocol, custom_pricing)
    cost_reported = int(
        pricing.source != "unpriced"
        and (in_tok is not None or out_tok is not None or pricing.source == "local_free")
    )
    cost_cny, saved_cny = (
        calculate_cost(
            input_tokens=in_tok or 0,
            output_tokens=out_tok or 0,
            cache_read_tokens=cr_tok,
            cache_write_tokens=cw_tok,
            pricing=pricing,
        )
        if cost_reported
        else (0.0, 0.0)
    )

    with workspace.connection(write=True) as db:
        db.execute(
            """INSERT INTO model_token_usage_daily
                   (day, model_id, protocol, app, requests, input_tokens, output_tokens,
                    input_reports, output_reports, cache_read_tokens, cache_write_tokens,
                    cache_reports, cost_cny, cache_saved_cny, cost_reports)
               VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(day, model_id, protocol, app) DO UPDATE SET
                   requests=model_token_usage_daily.requests+1,
                   input_tokens=model_token_usage_daily.input_tokens+excluded.input_tokens,
                   output_tokens=model_token_usage_daily.output_tokens+excluded.output_tokens,
                   input_reports=model_token_usage_daily.input_reports+excluded.input_reports,
                   output_reports=model_token_usage_daily.output_reports+excluded.output_reports,
                   cache_read_tokens=model_token_usage_daily.cache_read_tokens+excluded.cache_read_tokens,
                   cache_write_tokens=model_token_usage_daily.cache_write_tokens+excluded.cache_write_tokens,
                   cache_reports=model_token_usage_daily.cache_reports+excluded.cache_reports,
                   cost_cny=model_token_usage_daily.cost_cny+excluded.cost_cny,
                   cache_saved_cny=model_token_usage_daily.cache_saved_cny+excluded.cache_saved_cny,
                   cost_reports=model_token_usage_daily.cost_reports+excluded.cost_reports""",
            (
                day,
                model_id,
                protocol,
                app or "other",
                in_tok or 0,
                out_tok or 0,
                int(in_tok is not None),
                int(out_tok is not None),
                cr_tok,
                cw_tok,
                int(has_cache),
                cost_cny,
                saved_cny,
                cost_reported,
            ),
        )


def _lookup_custom_pricing(
    custom_pricing_map: dict[Any, Any] | None,
    model_id: str,
    protocol: str,
) -> dict[str, Any] | None:
    if not custom_pricing_map:
        return None
    if (model_id, protocol) in custom_pricing_map:
        return custom_pricing_map[(model_id, protocol)]
    return custom_pricing_map.get(model_id)


def _row_cost(
    row: dict[str, Any],
    custom_pricing_map: dict[Any, Any] | None,
) -> tuple[float, float, bool, Any]:
    pricing = resolve_pricing(
        row["model_id"],
        row["protocol"],
        _lookup_custom_pricing(custom_pricing_map, row["model_id"], row["protocol"]),
    )
    cost_reports = int(row.get("cost_reports") or 0)
    if cost_reports > 0:
        return float(row.get("cost_cny") or 0.0), float(row.get("cache_saved_cny") or 0.0), False, pricing
    in_tok = int(row.get("input_tokens") or 0)
    out_tok = int(row.get("output_tokens") or 0)
    if pricing.source != "unpriced" and (in_tok > 0 or out_tok > 0):
        est_cost, est_saved = calculate_cost(
            input_tokens=in_tok,
            output_tokens=out_tok,
            cache_read_tokens=int(row.get("cache_read_tokens") or 0),
            cache_write_tokens=int(row.get("cache_write_tokens") or 0),
            pricing=pricing,
        )
        return est_cost, est_saved, True, pricing
    return 0.0, 0.0, False, pricing


def today_cost(
    db: sqlite3.Connection,
    day: str,
    *,
    custom_pricing_map: dict[Any, Any] | None = None,
) -> dict[str, Any]:
    """返回指定 UTC 日的累计费用、缓存节省金额（CNY）及未定价模型列表；缺表或旧列安全返回 0。"""
    try:
        rows = [
            dict(r)
            for r in db.execute(
                """SELECT model_id, protocol, requests, input_tokens, output_tokens,
                          cache_read_tokens, cache_write_tokens,
                          cost_cny, cache_saved_cny, cost_reports
                   FROM model_token_usage_daily WHERE day=?""",
                (day,),
            )
        ]
    except sqlite3.OperationalError:
        return {"cost_cny": 0.0, "cache_saved_cny": 0.0, "unpriced_models": []}

    total_cost = 0.0
    total_saved = 0.0
    unpriced_set: set[str] = set()
    for row in rows:
        cost_cny, saved_cny, _, pricing = _row_cost(row, custom_pricing_map)
        total_cost += cost_cny
        total_saved += saved_cny
        if pricing.source == "unpriced" and int(row.get("requests") or 0) > 0 and row.get("model_id"):
            unpriced_set.add(str(row["model_id"]))
    return {
        "cost_cny": round(total_cost, 6),
        "cache_saved_cny": round(total_saved, 6),
        "unpriced_models": sorted(unpriced_set),
    }


def _empty_bucket() -> dict[str, Any]:
    return {
        "requests": 0,
        "input_tokens": 0,
        "uncached_input_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "output_tokens": 0,
        "input_reports": 0,
        "output_reports": 0,
        "cache_reports": 0,
        "cost_cny": 0.0,
        "cache_saved_cny": 0.0,
        "cost_reports": 0,
        "estimated_history": False,
    }


def _accumulate(bucket: dict[str, Any], row: dict[str, Any], cost_cny: float, saved_cny: float, est_hist: bool) -> None:
    in_tok = int(row.get("input_tokens") or 0)
    cr_tok = int(row.get("cache_read_tokens") or 0)
    cw_tok = int(row.get("cache_write_tokens") or 0)
    bucket["requests"] += int(row.get("requests") or 0)
    bucket["input_tokens"] += in_tok
    bucket["cache_read_tokens"] += cr_tok
    bucket["cache_write_tokens"] += cw_tok
    bucket["uncached_input_tokens"] += max(0, in_tok - cr_tok - cw_tok)
    bucket["output_tokens"] += int(row.get("output_tokens") or 0)
    bucket["input_reports"] += int(row.get("input_reports") or 0)
    bucket["output_reports"] += int(row.get("output_reports") or 0)
    bucket["cache_reports"] += int(row.get("cache_reports") or 0)
    bucket["cost_cny"] += cost_cny
    bucket["cache_saved_cny"] += saved_cny
    bucket["cost_reports"] += int(row.get("cost_reports") or 0)
    if est_hist:
        bucket["estimated_history"] = True


def _finalize_bucket(bucket: dict[str, Any]) -> dict[str, Any]:
    in_tok = bucket["input_tokens"]
    cr_tok = bucket["cache_read_tokens"]
    bucket["cost_cny"] = round(bucket["cost_cny"], 6)
    bucket["cache_saved_cny"] = round(bucket["cache_saved_cny"], 6)
    bucket["cache_hit_rate"] = round(cr_tok / in_tok, 4) if in_tok > 0 else 0.0
    return bucket


def summary(
    db: sqlite3.Connection,
    days: int,
    *,
    custom_pricing_map: dict[Any, Any] | None = None,
    daily_cost_cap_cny: float = 0.0,
) -> dict[str, Any]:
    today = datetime.now(timezone.utc).date()
    start_date = today - timedelta(days=days - 1)
    start = start_date.isoformat()
    end = today.isoformat()

    rows = [
        dict(r)
        for r in db.execute(
            """SELECT day, model_id, protocol, app, requests, input_tokens, output_tokens,
                      input_reports, output_reports, cache_read_tokens, cache_write_tokens,
                      cache_reports, cost_cny, cache_saved_cny, cost_reports
               FROM model_token_usage_daily WHERE day BETWEEN ? AND ?""",
            (start, end),
        )
    ]

    model_buckets: dict[tuple[str, str], dict[str, Any]] = {}
    app_buckets: dict[str, dict[str, Any]] = {}
    day_buckets: dict[str, dict[str, Any]] = {
        (start_date + timedelta(days=offset)).isoformat(): _empty_bucket()
        for offset in range(days)
    }
    totals = _empty_bucket()

    for row in rows:
        cost_cny, saved_cny, est_hist, pricing = _row_cost(row, custom_pricing_map)
        mkey = (row["model_id"], row["protocol"])
        mb = model_buckets.setdefault(
            mkey,
            {"model_id": row["model_id"], "protocol": row["protocol"], "pricing": pricing.to_dict(), **_empty_bucket()},
        )
        _accumulate(mb, row, cost_cny, saved_cny, est_hist)

        app_name = row["app"]
        ab = app_buckets.setdefault(
            app_name,
            {"app": app_name, "label": APP_LABELS.get(app_name, app_name), **_empty_bucket()},
        )
        _accumulate(ab, row, cost_cny, saved_cny, est_hist)

        if row["day"] in day_buckets:
            _accumulate(day_buckets[row["day"]], row, cost_cny, saved_cny, est_hist)

        _accumulate(totals, row, cost_cny, saved_cny, est_hist)

    models = sorted(
        (_finalize_bucket(b) for b in model_buckets.values()),
        key=lambda r: (-(r["input_tokens"] + r["output_tokens"]), r["model_id"], r["protocol"]),
    )
    apps = sorted(
        (_finalize_bucket(b) for b in app_buckets.values()),
        key=lambda r: (-(r["input_tokens"] + r["output_tokens"]), r["app"]),
    )
    daily = [{"day": day_key, **_finalize_bucket(b)} for day_key, b in sorted(day_buckets.items())]
    _finalize_bucket(totals)

    today_info = today_cost(db, end, custom_pricing_map=custom_pricing_map)
    unpriced_models = [
        {"model_id": m["model_id"], "protocol": m["protocol"]}
        for m in models
        if m["pricing"]["source"] == "unpriced" and m["requests"] > 0
    ]

    return {
        "start_day": start,
        "end_day": end,
        "currency": CURRENCY,
        "today_cost_cny": today_info["cost_cny"],
        "today_saved_cny": today_info["cache_saved_cny"],
        "daily_cost_cap_cny": round(float(daily_cost_cap_cny), 2),
        "unpriced_models": unpriced_models,
        "models": models,
        "apps": apps,
        "daily": daily,
        **totals,
    }
