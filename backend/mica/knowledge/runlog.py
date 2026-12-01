"""Mica 运行状态日志：scan.log 风格，让采集/筛选/精读/模型调用全程可视。

格式：2026-11-30 18:20:01 [Screen & Extract] shard ok | 1/4 items=12 model=glm2(d0b3cb01) kept=3 (elapsed=31.4s)
方括号内是英文任务名（见 TASK_NAMES / APP_NAMES），大模型的每次调用都标明所属任务。日志一律用英文，不用中文。
输出到 stderr（deploy.sh 已重定向到 logs/mica.log），北京时间，elapsed 为进程启动后的累计秒数。
"""
from __future__ import annotations

import contextvars
import logging
import re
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


# 模型池 uid → 别名。settings 读模型池时注册，日志里的裸 uid 会自动显示成「别名(uid 前 8 位)」。
# uid 既可能是 32 位 hex，也可能是 provider:model_id 这类带符号的形式，所以按已登记的精确值匹配。
_MODEL_LABELS: dict[str, str] = {}
_UID_RE: re.Pattern[str] | None = None


def register_models(models: list[dict[str, Any]]) -> None:
    """登记模型池条目的 uid→别名，供日志把 uid 翻译成可读标识。"""
    global _UID_RE
    for m in models:
        uid = str(m.get("uid") or "")
        label = str(m.get("label") or m.get("model_id") or "").strip()
        if uid and label:
            _MODEL_LABELS[uid] = label
    uids = sorted(_MODEL_LABELS, key=len, reverse=True)
    _UID_RE = re.compile("|".join(re.escape(u) for u in uids)) if uids else None


def _readable_uid(match: re.Match[str]) -> str:
    uid = match.group(0)
    label = _MODEL_LABELS.get(uid)
    # 长 uid(随机 hex) 取前 8 位；provider:model_id 这类可读 uid 去掉 provider 前缀即可。
    tail = uid[:8] if re.fullmatch(r"[0-9a-f]{32}", uid) else uid.split(":", 1)[-1]
    return f"{label}({tail})" if label else uid


def _fmt(value: Any) -> str:
    text = str(value).replace("|", "/").replace("\n", " ")
    return (_UID_RE.sub(_readable_uid, text) if _UID_RE else text)[:180]


# 内部代号 → 日志任务名。方括号一律输出英文任务名，保证任何大模型操作都能一眼看出属于哪次任务；
# 未知代号原样透传。
TASK_NAMES: dict[str, str] = {
    "SCREEN": "Screen & Extract",
    "COLLECT": "Collect",
    "READ": "Reading",
    "PAPER": "Paper",
    "KEEP": "Keep",
    "STUDIO": "Studio",
    "BOOT": "Boot",
}
# LLM 行的 event 是应用名（settings.invoke_pool_model 的 app 参数），映射到该应用的任务名。
APP_NAMES: dict[str, str] = {
    "screening": "Screen & Extract",
    "reading": "Reading",
    "writing": "Writing",
    "collection": "Collect",
    "default": "Default",
}


def task_name(stage: str, event: str) -> str:
    """把 stage/event 代号翻译成英文任务名；无法翻译时返回原代号。"""
    if stage == "LLM":
        base = event[:-len("~stream")] if event.endswith("~stream") else event
        return APP_NAMES.get(base, base)
    return TASK_NAMES.get(stage, stage)


def _event_name(stage: str, event: str) -> str:
    """LLM 行的 event 是应用名，已进了方括号，这里显示调用类型；全大写的固定事件统一转小写。"""
    if stage == "LLM":
        if event in APP_NAMES or event.endswith("~stream"):
            return "stream" if event.endswith("~stream") else "invoke"
        return event.lower()
    return event.lower() if event.isupper() else event


# 当前模型调用所属的应用名。invoke_pool_model 入口设置，供协议层（无 app 参数）打 TOKENS 行时标注任务。
_current_app: contextvars.ContextVar[str] = contextvars.ContextVar("runlog_app", default="")


def bind_app(app: str) -> contextvars.Token[str]:
    """绑定当前线程/协程的模型应用名；返回 token 供 reset。"""
    return _current_app.set(app or "")


def unbind_app(token: contextvars.Token[str]) -> None:
    _current_app.reset(token)


# 当前模型调用的计费归属应用名。默认跟随日志应用名，个别调用可用 bind_usage_app 单独标注
# （如睡梦复盘走 screening 模型池但计费记到 sleep）。
_current_usage_app: contextvars.ContextVar[str] = contextvars.ContextVar("runlog_usage_app", default="")


def bind_usage_app(app: str) -> contextvars.Token[str]:
    return _current_usage_app.set(app or "")


def unbind_usage_app(token: contextvars.Token[str]) -> None:
    _current_usage_app.reset(token)


def usage_app() -> str:
    """模型 Token 用量统计的归属应用名；未单独标注时回退到日志应用名。"""
    return _current_usage_app.get() or _current_app.get()


def log(stage: str, event: str, status: str = "", **kv: Any) -> None:
    """记一条结构化运行事件；kv 中值为 None 的键会被省略。"""
    label = event
    if stage == "LLM":
        # 应用名进方括号；event 本身是应用名时改显示调用类型，TOKENS 这类固定事件借用上下文应用名。
        is_app_event = event in APP_NAMES or event.endswith("~stream")
        task = task_name("LLM", (event if is_app_event else _current_app.get()) or "default")
        label = _event_name("LLM", event)
    else:
        task = task_name(stage, event)
        label = _event_name(stage, event)
    head = f"[{task}] {label} {status}".rstrip() if status else f"[{task}] {label}"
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
