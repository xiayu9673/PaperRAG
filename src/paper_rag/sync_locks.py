"""Kernel-owned locks for the local index. Files are never mistaken for ownership.

A process exit releases the lock even if Python cannot run a finally block.
Writers lock before reading their index snapshot, not just before committing it.
"""

from __future__ import annotations

import errno
import os
import stat
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from .feedback import InputProblem
from .platform_utils import check_unlinked

if os.name == "nt":
    import msvcrt
else:
    import fcntl


def directory(index_dir: Path, *, create=True) -> Path:
    root = check_unlinked(Path(index_dir))
    folder = check_unlinked(root / ".sync", root)
    if create:
        folder.mkdir(mode=0o700, exist_ok=True)
    return folder


def _attempt(fd, shared=False):
    try:
        if os.name == "nt":
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        return True
    except OSError as exc:
        if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            raise
        return False


@contextmanager
def hold(index_dir, key, *, wait=False, queued=None, create=True, shared=False):
    root = directory(index_dir, create=create)
    path = check_unlinked(root / (key + ".lock"), root)
    try:
        fd = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | (os.O_CREAT if create else 0), 0o600)
    except FileNotFoundError:
        if create:
            raise
        yield None  # A probe distinguishes a missing lock from a held one.
        return
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise InputProblem("同步锁文件异常，请检查索引目录。")
        owns = _attempt(fd, shared)
        if wait and not owns:
            if queued:
                queued()
            while not owns:
                time.sleep(0.08)
                owns = _attempt(fd, shared)
        yield owns
    finally:
        # Closing the descriptor releases both flock and Windows region locks.
        os.close(fd)


_guard = ContextVar("paperrag_sync_guard", default=None)


@contextmanager
def guard_writers(check):
    token = _guard.set(check)
    try:
        yield
    finally:
        _guard.reset(token)


@contextmanager
def writer_lock(index_dir, kb, event_cb=None):
    if kb not in ("theory", "primary"):
        raise ValueError("未知资料库")

    def queued():
        if event_cb:
            event_cb({"stage": "sync", "substage": "queued", "kb": kb})

    with hold(index_dir, kb, wait=True, queued=queued):
        check = _guard.get()
        if check:
            check()
        yield


MUTATION_BUSY = "资料库正在同步或调整文件，本次未改动。请等当前操作结束后重试。"


@contextmanager
def mutation_lock(config, kb, thread_lock=None):
    """Same order as sync. A user edit must never queue behind a long rebuild."""
    from .config import load_config

    if kb not in ("theory", "primary"):
        raise ValueError("未知资料库")
    if thread_lock is not None and not thread_lock.acquire(blocking=False):
        yield False
        return
    try:
        # A CLI mount can precede opening the first Studio session.
        check_unlinked(config.index_dir).mkdir(parents=True, exist_ok=True)
        with hold(config.index_dir, kb) as owns:
            if owns and config.config_path.is_file():
                live = load_config(config.config_path)
                if (live.index_dir, live.primary_dir, live.theory_dir) != (
                    config.index_dir,
                    config.primary_dir,
                    config.theory_dir,
                ):
                    raise InputProblem("已切换资料库，请重新打开工作台或重新运行命令。")
            yield owns
    finally:
        if thread_lock is not None:
            thread_lock.release()
