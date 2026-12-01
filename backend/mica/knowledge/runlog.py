"""Mica 运行状态日志：scan.log 风格，让采集/筛选/精读/模型调用全程可视。

格式：2026-11-30 18:20:01 [SCREEN] SHARD ok | 1/4 items=12 model=主力筛选 kept=3 (elapsed=31.4s)
输出到 stderr（deploy.sh 已重定向到 logs/mica.log），北京时间，elapsed 为进程启动后的累计秒数。
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

_T0 = time.monotonic()
_TZ = timezone(timedelta(hours=8))
_LOGGER = logging.getLogger("mica.runlog")
_HANDLER = logging.StreamHandler()
_HANDLER.setFormatter(logging.Formatter("%(message)s"))
_LOGGER.addHandler(_HANDLER)
_LOGGER.setLevel(logging.INFO)
_LOGGER.propagate = False


def _fmt(value: Any) -> str:
    return str(value).replace("|", "/").replace("\n", " ")[:180]


def log(stage: str, event: str, status: str = "", **kv: Any) -> None:
    """记一条结构化运行事件；kv 中值为 None 的键会被省略。"""
    head = f"[{stage}] {event} {status}".rstrip() if status else f"[{stage}] {event}"
    fields = " ".join(f"{k}={_fmt(v)}" for k, v in kv.items() if v is not None)
    tail = f" | {fields}" if fields else ""
    _LOGGER.info("%s %s%s (elapsed=%.1fs)", datetime.now(_TZ).strftime("%Y-%m-%d %H:%M:%S"),
                 head, tail, time.monotonic() - _T0)


class span:
    """计时区间：成功调 s.ok(...)，异常自动记 ✗ 并按原样抛出。"""

    def __init__(self, stage: str, event: str, **kv: Any):
        self.stage, self.event, self.kv = stage, event, kv
        self._t = 0.0

    def __enter__(self) -> "span":
        self._t = time.monotonic()
        log(self.stage, self.event, "started", **self.kv)
        return self

    def ok(self, status: str = "ok", **kv: Any) -> None:
        log(self.stage, self.event, status, dur=f"{time.monotonic() - self._t:.1f}s", **self.kv, **kv)

    def __exit__(self, exc_type, exc, _tb) -> bool:
        if exc is not None:
            log(self.stage, self.event, "✗", dur=f"{time.monotonic() - self._t:.1f}s",
                **self.kv, error=f"{type(exc).__name__}: {exc}"[:180])
        return False


__all__ = ["log", "span"]
