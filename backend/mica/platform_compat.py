"""跨平台文件锁与持久化原语（兼容 Linux / macOS / Win32）。"""

from __future__ import annotations

import errno
import os
import threading
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Iterator

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None  # type: ignore[assignment]

_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[str, threading.RLock] = {}


def _thread_lock_for(path: Path) -> threading.RLock:
    key = str(path.resolve())
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _THREAD_LOCKS[key] = lock
        return lock


@contextmanager
def file_lock(path: Path, *, exclusive: bool = True, blocking: bool = True) -> Iterator[None]:
    """基于锁文件的跨平台进程/线程互斥锁；非阻塞竞争失败时抛出 BlockingIOError。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    if fcntl is not None:
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            flags = mode if blocking else (mode | fcntl.LOCK_NB)
            fcntl.flock(fd, flags)
            try:
                yield
            finally:
                with suppress(OSError):
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
        return

    if msvcrt is not None:  # pragma: no cover - Windows
        tlock = _thread_lock_for(path)
        if not tlock.acquire(blocking=blocking):
            raise BlockingIOError("文件锁正被占用")
        try:
            open_flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0)
            fd = os.open(path, open_flags, 0o600)
            try:
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"\x00")
                os.lseek(fd, 0, os.SEEK_SET)
                mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
                try:
                    msvcrt.locking(fd, mode, 1)
                except OSError as exc:
                    if not blocking and exc.errno in (errno.EACCES, errno.EDEADLK):
                        raise BlockingIOError(str(exc)) from exc
                    raise
                try:
                    yield
                finally:
                    with suppress(OSError):
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            finally:
                os.close(fd)
        finally:
            tlock.release()
        return

    # 极端无 flock/msvcrt 环境的进程内兜底
    tlock = _thread_lock_for(path)
    if not tlock.acquire(blocking=blocking):
        raise BlockingIOError("文件锁正被占用")
    try:
        yield
    finally:
        tlock.release()


def sync_dir(path: Path) -> None:
    """POSIX 下刷新目录元数据到磁盘；Windows 无 O_DIRECTORY 时安全跳过。"""
    o_dir = getattr(os, "O_DIRECTORY", None)
    if o_dir is None:
        return
    fd = os.open(path, os.O_RDONLY | o_dir)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def fsync_file(path: Path) -> None:
    """以兼容 Windows 与 POSIX 的方式对已落盘文件执行 fsync。"""
    with path.open("r+b") as stream:
        os.fsync(stream.fileno())
