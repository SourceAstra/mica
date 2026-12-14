"""发现阶段运行参数（已收口至 TOML 分层配置中心，保留公共签名避免调用点散改）。"""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from mica.config import runtime_config

JOB_LEASE = timedelta(minutes=20)
_STAGE_BUSINESS_KEYS = {"collection": ("enabled", "times", "auto_recommend"), "screening": ()}


def stage_limits(name: str, current: Any = None, patch: Any = None, *, data_root: Path | None = None) -> dict[str, Any]:
    if name not in _STAGE_BUSINESS_KEYS:
        raise KeyError(name)
    value: dict[str, Any] = {}
    for src in (current, patch):
        if isinstance(src, dict):
            for key in _STAGE_BUSINESS_KEYS[name]:
                if key in src:
                    value[key] = src[key]
    jobs = runtime_config.section("jobs", data_root=data_root)
    value.update(runtime_config.section(name, data_root=data_root))
    value.update(
        job_attempts=jobs["attempts"],
        job_backoff_minutes=jobs["backoff_minutes"],
        job_backoff_max_minutes=jobs["backoff_max_minutes"],
        continuation_minutes=jobs["continuation_minutes"],
    )
    return value


def backoff_minutes(stage: dict[str, Any], prefix: str, failures: int) -> int:
    return min(stage[f"{prefix}_backoff_max_minutes"], stage[f"{prefix}_backoff_minutes"] * 2 ** min(failures, 20))


def read_stage_limits(_db: Any, name: str) -> dict[str, Any]:
    return stage_limits(name)
