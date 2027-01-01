"""Local resource signals. No process inspection, network access or user data."""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from contextlib import ExitStack, contextmanager, nullcontext
from functools import wraps

from . import sync_locks
from .feedback import InputProblem


def memory_pressure() -> bool | None:
    """Return an OS pressure signal or unknown. An unknown reading is not 'low memory'."""
    try:
        if sys.platform == "darwin":
            value = ctypes.c_int()
            size = ctypes.c_size_t(ctypes.sizeof(value))
            read = ctypes.CDLL(None).sysctlbyname
            read.argtypes = [
                ctypes.c_char_p,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_size_t),
                ctypes.c_void_p,
                ctypes.c_size_t,
            ]
            if (
                read(b"kern.memorystatus_vm_pressure_level", ctypes.byref(value), ctypes.byref(size), None, 0)
                == 0
            ):
                return bool(value.value & 6)
        elif os.name == "nt":

            class MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("length", ctypes.c_uint32),
                    ("load", ctypes.c_uint32),
                    ("physical", ctypes.c_uint64),
                    ("available", ctypes.c_uint64),
                    ("other", ctypes.c_uint64 * 5),
                ]

            info = MemoryStatus()
            info.length = ctypes.sizeof(info)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(info)):
                return info.load >= 92 or info.available < 512 * 1024 * 1024
        else:
            available = os.sysconf("SC_AVPHYS_PAGES")
            total = os.sysconf("SC_PHYS_PAGES")
            if total > 0 and available >= 0:
                return available / total < 0.04
    except (AttributeError, ValueError, OSError, TypeError):
        pass
    return None


class IdleModel:
    """One owner-checked timer per local model. Inference holds the same lock.

    The timer samples memory while a model is resident and never extends the
    original deadline when a preference changes. A cancelled timer can already
    be waiting for the lock; its owner check prevents a second timer chain.
    """

    load_count = 0
    release_reason = ""
    _pressure_interval = 30

    def _cancel_timer(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _schedule_idle_check(self):
        if self._timer is not None or self._model is None or self._idle_unload_seconds <= 0:
            return
        remaining = self._idle_unload_seconds - (time.monotonic() - self._last_used_at)

        def wake():
            self._maybe_unload(timer)

        timer = threading.Timer(max(0.05, min(remaining, self._pressure_interval)), wake)
        timer.daemon = True
        self._timer = timer
        try:
            timer.start()
        except RuntimeError:
            self._timer = None

    def _maybe_unload(self, owner=None):
        with self._lock:
            if owner is not None and self._timer is not owner:
                return
            self._cancel_timer()
            if self._model is None or self._idle_unload_seconds <= 0:
                return
            elapsed = time.monotonic() - self._last_used_at
            if elapsed >= self._idle_unload_seconds - 0.05:
                self.unload()
                self.release_reason = "idle"
            elif elapsed >= 10 and memory_pressure():
                self.unload()
                self.release_reason = "pressure"
            else:
                self._schedule_idle_check()

    def update_idle_unload_seconds(self, seconds: int):
        with self._lock:
            self._idle_unload_seconds = max(0, int(seconds))
            self._cancel_timer()
            self._schedule_idle_check()

    def residency(self):
        loaded = self.is_loaded
        elapsed = max(0, int(time.monotonic() - self._last_used_at)) if loaded else None
        return dict(
            loaded=loaded,
            idle_seconds=elapsed,
            timeout=self._idle_unload_seconds,
            loads=self.load_count,
            last_release=self.release_reason or None,
        )


def requested(value, count):
    if type(value) is not int or value not in (1, 2, 3):
        raise InputProblem("请选择同时处理 1、2 或 3 份文件。")
    return min(value, max(1, count))


_SIGNAL = "interactive-reading"
_GRACE = 6.0


class Activity:
    """No queries or paths in the signal. A read alone never creates a lock file."""

    def __init__(self, index_dir):
        self.index_dir = index_dir
        self.readers = 0
        self.recent = 0.0
        self.lock = threading.Lock()
        self._leases = ExitStack()
        self._timer = None
        self._held = False
        self._closed = False
        self._signal = False

    def enable_signal(self):
        try:
            with sync_locks.hold(self.index_dir, _SIGNAL) as _:
                self._signal = True
        except (InputProblem, OSError):
            pass

    @contextmanager
    def reading(self):
        with self.lock:
            self.readers += 1
            if self.readers == 1 and not self._held and not self._closed:
                try:
                    if not self._signal:
                        self._signal = (self.index_dir / ".sync" / (_SIGNAL + ".lock")).exists()
                    if self._signal:
                        self._held = bool(
                            self._leases.enter_context(
                                sync_locks.hold(self.index_dir, _SIGNAL, create=False, shared=True)
                            )
                        )
                        if not self._held:
                            self._leases.close()
                except (OSError, InputProblem):
                    # Losing a scheduling hint cannot block a read.
                    self._signal = False
        try:
            yield
        finally:
            with self.lock:
                self.readers -= 1
                self.recent = time.monotonic() + _GRACE
                if self.readers == 0 and self._held and not self._timer:
                    self._release_later(_GRACE)

    def _release_later(self, delay):
        # Let a separate Studio notice short reads between two long calls.
        # Coalesce a writing session into one lease, without touching file times.
        def release():
            with self.lock:
                self._timer = None
                if self._closed or self.readers:
                    return
                left = self.recent - time.monotonic()
                if left > 0:
                    self._release_later(left)
                else:
                    self._leases.close()
                    self._held = False

        self._timer = threading.Timer(delay, release)
        self._timer.daemon = True
        try:
            self._timer.start()
        except RuntimeError:
            self._timer = None
            self._leases.close()
            self._held = False

    def close(self):
        with self.lock:
            self._closed = True
            if self._timer:
                self._timer.cancel()
                self._timer = None
            self._leases.close()
            self._held = False

    def busy(self):
        with self.lock:
            if self.readers or self.recent > time.monotonic():
                return True
        try:
            with sync_locks.hold(self.index_dir, _SIGNAL, create=False) as owns:
                if owns is False:
                    self.recent = time.monotonic() + _GRACE
                    return True
        except (OSError, InputProblem):
            return True
        return False


def foreground(method):
    first = method.__code__.co_varnames[0]

    @wraps(method)
    def call(*args, **kw):
        target = args[0] if args else kw.get(first)
        scope = getattr(target, "s", target)
        activity = getattr(getattr(scope, "engine", scope), "activity", None)
        with activity.reading() if activity else nullcontext():
            return method(*args, **kw)

    return call


class Capacity:
    """Bound only *new* work. Never cancel a request that may already have been billed."""

    def __init__(self, engine, limit):
        self.limit = limit
        self.activity = getattr(engine, "activity", None)
        self.blocked = ""
        self.high_since = None
        self._last_cpu = None
        self._high_cpu = False
        self.recent_until = 0.0
        self.reason = ""
        if limit > 1 and self.activity:
            self.activity.enable_signal()

    def reduce(self, reason):
        self.blocked = reason

    def _under_load(self, now):
        if os.name != "nt":
            return os.getloadavg()[0] > (os.cpu_count() or 2) * 1.25
        if self._last_cpu and now - self._last_cpu[0] < 1:
            return self._high_cpu
        idle, kernel, user = ctypes.c_uint64(), ctypes.c_uint64(), ctypes.c_uint64()
        if not ctypes.windll.kernel32.GetSystemTimes(
            ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
        ):
            return False
        total = kernel.value + user.value
        if self._last_cpu:
            _, prev, total_prev = self._last_cpu
            self._high_cpu = total > total_prev and idle.value - prev < 0.08 * (total - total_prev)
        self._last_cpu = (now, idle.value, total)
        return self._high_cpu

    def current(self):
        if self.limit == 1:
            return 1
        now = time.monotonic()
        if self.blocked:
            self.reason = self.blocked
        elif memory_pressure():
            self.reason = "内存紧张"
            self.recent_until = now + 15
        elif self.activity and self.activity.busy():
            self.reason = "正在查阅资料"
            self.recent_until = max(self.recent_until, now + _GRACE)
        elif now >= self.recent_until:
            try:
                sustained = self._under_load(now)
            except (AttributeError, OSError):
                sustained = False
            self.high_since = (self.high_since or now) if sustained else None
            self.reason = "系统持续繁忙" if self.high_since and now - self.high_since >= 5 else ""
        return 1 if self.reason else self.limit
