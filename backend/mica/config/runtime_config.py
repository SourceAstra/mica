"""分层运行参数中心：defaults.toml 随包内置，runtime.toml 按 mtime_ns 热生效。"""
from __future__ import annotations

import logging
import os
import threading
import tomllib
from copy import deepcopy
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger(__name__)
_DEFAULTS_PATH = Path(__file__).resolve().parent / "defaults.toml"
_LOCK = threading.RLock()
_DATA_ROOT: Path | None = None
_CACHE: dict[Path | None, tuple[int | None, dict[str, dict[str, Any]], list[dict[str, Any]], list[str]]] = {}

# (type, min, max, choices)
_Spec = tuple[type, int | float, int | float, tuple[Any, ...] | None]
SCHEMA: dict[tuple[str, str], _Spec] = {
    ("schedule", "slot_max_age_hours"): (int, 1, 168, None),
    ("studio", "temp_idea_retention_days"): (int, 1, 90, None),
    ("collection", "round_limit"): (int, 1, 100, None),
    ("collection", "manual_round_limit"): (int, 1, 500, None),
    ("collection", "concurrency"): (int, 1, 16, None),
    ("collection", "entries_per_source_run"): (int, 1, 100, None),
    ("collection", "initial_entries_per_source"): (int, 1, 100, None),
    ("collection", "arxiv_results"): (int, 1, 100, None),
    ("collection", "http_timeout_seconds"): (int, 1, 120, None),
    ("collection", "http_total_timeout_seconds"): (int, 5, 300, None),
    ("collection", "max_redirects"): (int, 0, 10, None),
    ("collection", "max_feed_bytes"): (int, 65536, 52_428_800, None),
    ("collection", "max_source_bytes"): (int, 1_048_576, 524_288_000, None),
    ("collection", "collection_lease_seconds"): (int, 15, 600, None),
    ("collection", "source_backoff_hours"): (int, 1, 168, None),
    ("collection", "source_backoff_max_hours"): (int, 1, 8760, None),
    ("collection", "candidate_retention_limit"): (int, 100, 20000, None),
    ("screening", "round_limit"): (int, 1, 1000, None),
    ("screening", "excerpt_limit"): (int, 0, 100, None),
    ("screening", "excerpt_attempts"): (int, 1, 20, None),
    ("screening", "excerpt_timeout_seconds"): (int, 3, 120, None),
    ("screening", "excerpt_backoff_minutes"): (int, 1, 1440, None),
    ("screening", "excerpt_backoff_max_minutes"): (int, 1, 10080, None),
    ("screening", "dedup_days"): (int, 1, 90, None),
    ("screening", "dedup_reference_limit"): (int, 10, 1000, None),
    ("jobs", "attempts"): (int, 1, 50, None),
    ("jobs", "backoff_minutes"): (int, 1, 120, None),
    ("jobs", "backoff_max_minutes"): (int, 1, 1440, None),
    ("jobs", "continuation_minutes"): (int, 1, 60, None),
    ("budget", "daily_requests_cap"): (int, 0, 100_000, None),
    ("sleep", "max_calls_per_night"): (int, 1, 32, None),
    ("sleep", "max_item_attempts"): (int, 1, 20, None),
    ("sleep", "tuning_window_days"): (int, 7, 14, (7, 14)),
    ("sleep", "tuning_cooldown_days"): (int, 1, 90, None),
    ("sleep", "tuning_max_calls_per_night"): (int, 1, 64, None),
    ("sleep", "tuning_max_tokens_per_night"): (int, 512, 2_000_000, None),
    ("workers", "question_batch_size"): (int, 1, 50, None),
    ("workers", "scheduler_interval_seconds"): (int, 5, 3600, None),
    ("workers", "material_batch_size"): (int, 16, 4096, None),
    ("workers", "delivery_background_batch_size"): (int, 1, 100, None),
    ("workers", "delivery_manual_batch_size"): (int, 1, 100, None),
    ("workers", "webhook_timeout_seconds"): (int, 1, 60, None),
    ("workers", "smtp_timeout_seconds"): (int, 1, 60, None),
    ("briefing", "head_candidate_limit"): (int, 1, 1000, None),
    ("briefing", "head_limit"): (int, 1, 200, None),
    ("briefing", "synthesis_candidate_limit"): (int, 1, 50, None),
    ("briefing", "idea_limit"): (int, 0, 20, None),
    ("briefing", "window_hours"): (int, 1, 720, None),
    ("briefing", "fallback_days"): (int, 1, 90, None),
    ("briefing", "feedback_days"): (int, 1, 365, None),
    ("briefing", "candidate_limit"): (int, 10, 2000, None),
    ("briefing", "fallback_candidate_limit"): (int, 10, 2000, None),
    ("briefing", "knowledge_page_limit"): (int, 10, 500, None),
    ("channels", "report_part_chars"): (int, 400, 10000, None),
    ("channels", "report_body_cap"): (int, 2000, 100_000, None),
    ("channels", "reading_wait_seconds"): (int, 10, 1800, None),
    ("channels", "reading_poll_seconds"): (int, 1, 30, None),
    ("channels", "peer_slot_keep"): (int, 5, 100, None),
    ("channels", "min_article_chars"): (int, 20, 2000, None),
    ("channels", "feishu_max_pdf_bytes"): (int, 1_048_576, 104_857_600, None),
    ("reading", "report_lease_seconds"): (int, 60, 7200, None),
    ("writing", "max_writing_tokens"): (int, 2000, 256_000, None),
    ("browser", "headless_idle_seconds"): (int, 30, 7200, None),
    ("chat", "retrieval_limit"): (int, 1, 200, None),
    ("chat", "max_retrieval_limit"): (int, 1, 500, None),
    ("chat", "context_chars"): (int, 2000, 500_000, None),
    ("chat", "excerpt_chars"): (int, 200, 10_000, None),
}


def _load_defaults() -> dict[str, dict[str, Any]]:
    raw = tomllib.loads(_DEFAULTS_PATH.read_text(encoding="utf-8"))
    return {sec: dict(vals) for sec, vals in raw.items() if isinstance(vals, dict)}


_DEFAULTS = _load_defaults()


def set_data_root(root: Path | None) -> None:
    global _DATA_ROOT
    with _LOCK:
        _DATA_ROOT = Path(root).resolve() if root is not None else None


def reset_cache() -> None:
    with _LOCK:
        _CACHE.clear()


def _resolve_root(data_root: Path | None) -> Path | None:
    if data_root is not None:
        return Path(data_root).resolve()
    if _DATA_ROOT is not None:
        return _DATA_ROOT
    env = os.environ.get("MICA_DATA_DIR", "").strip()
    return Path(env).expanduser().resolve() if env else None


def _valid_value(spec: _Spec, value: Any) -> bool:
    expected_type, low, high, choices = spec
    if isinstance(value, bool) or not isinstance(value, expected_type):
        return False
    if choices is not None and value not in choices:
        return False
    return low <= value <= high


def _load_state(data_root: Path | None = None) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], list[str], Path | None]:
    root = _resolve_root(data_root)
    runtime_path = (root / "runtime.toml") if root is not None else None
    mtime_ns: int | None = None
    if runtime_path is not None:
        try:
            mtime_ns = runtime_path.stat().st_mtime_ns
        except FileNotFoundError:
            mtime_ns = None
        except OSError as exc:
            mtime_ns = -1
            LOGGER.warning("读取 runtime.toml 状态失败，回退默认值：%s", exc)
    with _LOCK:
        cached = _CACHE.get(root)
        if cached and cached[0] == mtime_ns:
            return cached[1], cached[2], cached[3], runtime_path

        merged = deepcopy(_DEFAULTS)
        overrides: list[dict[str, Any]] = []
        warnings: list[str] = []
        if runtime_path is not None and mtime_ns is not None and mtime_ns >= 0:
            try:
                parsed = tomllib.loads(runtime_path.read_text(encoding="utf-8"))
            except (OSError, tomllib.TOMLDecodeError) as exc:
                msg = f"runtime.toml 解析失败，已整体回退默认值：{exc}"
                LOGGER.warning(msg)
                warnings.append(msg)
                parsed = {}
            if isinstance(parsed, dict):
                for sec, entries in parsed.items():
                    if sec not in merged or not isinstance(entries, dict):
                        msg = f"runtime.toml 包含未知配置段 [{sec}]，已忽略"
                        LOGGER.warning(msg)
                        warnings.append(msg)
                        continue
                    for key, val in entries.items():
                        spec = SCHEMA.get((sec, key))
                        if spec is None:
                            msg = f"runtime.toml 包含未知配置项 {sec}.{key}，已忽略"
                            LOGGER.warning(msg)
                            warnings.append(msg)
                            continue
                        if not _valid_value(spec, val):
                            msg = f"runtime.toml 配置项 {sec}.{key}={val!r} 类型或范围越界，已回退默认值 {merged[sec][key]!r}"
                            LOGGER.warning(msg)
                            warnings.append(msg)
                            continue
                        default_val = merged[sec][key]
                        merged[sec][key] = val
                        if val != default_val:
                            overrides.append({"key": f"{sec}.{key}", "value": val, "default": default_val})
        _CACHE[root] = (mtime_ns, merged, overrides, warnings)
        return merged, overrides, warnings, runtime_path


def get(section_name: str, key: str, *, data_root: Path | None = None) -> Any:
    values, _, _, _ = _load_state(data_root)
    return values[section_name][key]


def section(section_name: str, *, data_root: Path | None = None) -> dict[str, Any]:
    values, _, _, _ = _load_state(data_root)
    return dict(values.get(section_name) or {})


def all_values(*, data_root: Path | None = None) -> dict[str, dict[str, Any]]:
    values, _, _, _ = _load_state(data_root)
    return deepcopy(values)


def diagnostics(*, data_root: Path | None = None) -> dict[str, Any]:
    _, overrides, warnings, path = _load_state(data_root)
    return {
        "path": str(path) if path is not None else "",
        "exists": bool(path and path.is_file()),
        "overrides": list(overrides),
        "warnings": list(warnings),
    }
