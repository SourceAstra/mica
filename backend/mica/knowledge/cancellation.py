"""用户主动停止进行中的 AI 操作：取消令牌、登记表与检查点。

前端给每个 AI 请求带一个 operation id（X-Mica-Operation 请求头），点「停止」时调
POST /api/v1/operations/{id}/cancel。这里登记令牌，模型网关在每次调用前后检查：
停止之后不再发起模型调用，在途调用的结果也作废。流式调用按块检查，能及时关掉上游连接。
萃取这类后台任务不走请求头，由任务自己绑定令牌（见 DiscoveryService._run）。
"""

from __future__ import annotations

import contextvars
import logging
import inspect
from functools import wraps
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

STOPPED_MESSAGE = "操作已停止"


class OperationCancelled(BaseException):
    """用户主动停止了当前操作。

    直接继承 BaseException 而不是 WorkspaceError：停止必须一路穿透到入口，不能被沿途
    `except Exception` / `except WorkspaceError` 当成模型故障吞掉后继续走兜底分支或落库。
    """

    def __init__(self, message: str = STOPPED_MESSAGE) -> None:
        super().__init__(message)
        self.status = 499


class CancelToken:
    __slots__ = ("_event",)

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()


_current: contextvars.ContextVar[CancelToken | None] = contextvars.ContextVar(
    "mica_operation_cancel", default=None
)


def is_cancelled() -> bool:
    token = _current.get()
    return token is not None and token.cancelled


def check_cancelled() -> None:
    if is_cancelled():
        raise OperationCancelled()


@contextmanager
def bind_token(token: CancelToken) -> Iterator[CancelToken]:
    """把令牌绑到当前线程/任务的上下文，退出时还原。

    run_in_threadpool 会把上下文复制进工作线程，所以请求线程里绑定的令牌在业务代码里可见；
    自己起的线程（SSE 工作线程、分片线程池）要显式带上，见 current_token / copy_token_context。
    """
    reset = _current.set(token)
    try:
        yield token
    finally:
        _current.reset(reset)


def current_token() -> CancelToken | None:
    return _current.get()


def adopt_token(token: CancelToken | None) -> None:
    """在自起的线程里绑定令牌（新线程的上下文是空的，拿不到请求的令牌）。"""
    _current.set(token)


def copy_token_context() -> contextvars.Context:
    """给要提交到线程池的任务各复制一份上下文（同一个 Context 不能被两个线程同时进入）。"""
    return contextvars.copy_context()


class OperationRegistry:
    """operation id → 令牌。请求结束时注销；晚到的取消请求查不到令牌时静默返回 False。"""

    # 流式响应异常断开时，收尾可能被推迟到 GC 才跑；这里按时间兜底清理，注册表不会无限增长。
    _TTL_SECONDS = 24 * 3600

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._operations: dict[str, tuple[CancelToken, float]] = {}

    def begin(self, operation: str) -> CancelToken:
        token = CancelToken()
        now = time.monotonic()
        with self._lock:
            stale = [k for k, (_, t0) in self._operations.items() if now - t0 > self._TTL_SECONDS]
            for key in stale:
                self._operations.pop(key, None)
            self._operations[operation] = (token, now)
        return token

    def finish(self, operation: str) -> None:
        with self._lock:
            self._operations.pop(operation, None)

    def token_for(self, operation: str) -> CancelToken | None:
        with self._lock:
            entry = self._operations.get(operation)
            return entry[0] if entry else None

    def cancel(self, operation: str) -> bool:
        if (token := self.token_for(operation)) is None:
            return False
        token.cancel()
        return True


OPERATIONS = OperationRegistry()


class LeaseHeartbeat:
    def __init__(self, renew: Callable[[], bool], interval: float) -> None:
        self._renew = renew
        self._interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                if not self._renew():
                    return
            except Exception:
                logging.getLogger(__name__).exception("租约续期失败")


_task_lock = threading.Lock()
_active_tasks: set[tuple] = set()


def exclusive_task(key: Callable):
    def decorate(function):
        @contextmanager
        def claim(args, kwargs):
            from .workspace import WorkspaceError
            identity = (id(args[0]), function.__name__, key(*args, **kwargs))
            with _task_lock:
                if identity in _active_tasks:
                    raise WorkspaceError("该任务正在进行，请等待当前任务完成", 409)
                _active_tasks.add(identity)
            try:
                yield
            finally:
                with _task_lock:
                    _active_tasks.discard(identity)

        @wraps(function)
        def call(*args, **kwargs):
            with claim(args, kwargs):
                return function(*args, **kwargs)

        @wraps(function)
        def stream(*args, **kwargs):
            with claim(args, kwargs):
                yield from function(*args, **kwargs)

        return stream if inspect.isgeneratorfunction(function) else call
    return decorate
