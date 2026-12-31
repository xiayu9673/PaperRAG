"""Thread-safe task tracker with real-time SSE broadcast and legacy progress bridge."""

from __future__ import annotations

import asyncio
import copy
import re
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, AsyncIterator

_SAFE_TASK_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{4,64}$")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_task_id(raw: str | None) -> str:
    if raw:
        cleaned = raw.strip()
        if _SAFE_TASK_ID_RE.match(cleaned):
            return cleaned
    return f"t_{uuid.uuid4().hex[:12]}"


@dataclass
class TaskStep:
    id: str
    label: str
    status: str = "pending"  # "pending" | "running" | "done" | "error"
    detail: str = ""
    elapsed_ms: int = 0
    _started_mono: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "status": self.status,
            "detail": self.detail,
            "elapsed_ms": self.elapsed_ms,
        }


@dataclass
class TrackedTask:
    task_id: str
    kind: str
    title: str
    status: str = "running"  # "running" | "done" | "attention" | "error"
    stage: str = ""
    stage_label: str = ""
    percent: float | None = 0.0
    detail: str = ""
    current: int = 0
    total: int = 0
    show_in_dock: bool = True
    steps: list[TaskStep] = field(default_factory=list)
    started_at: str = field(default_factory=_utc_now_iso)
    updated_at: str = field(default_factory=_utc_now_iso)
    finished_at: str = ""
    elapsed_ms: int = 0
    eta_ms: int | None = None
    summary: str = ""
    error: str = ""
    meta: dict[str, Any] = field(default_factory=dict)
    _started_mono: float = field(default_factory=time.monotonic)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "kind": self.kind,
            "title": self.title,
            "status": self.status,
            "stage": self.stage,
            "stage_label": self.stage_label,
            "percent": None if self.percent is None else round(float(self.percent), 1),
            "detail": self.detail,
            "current": self.current,
            "total": self.total,
            "show_in_dock": self.show_in_dock,
            "steps": [s.to_dict() for s in self.steps],
            "started_at": self.started_at,
            "updated_at": self.updated_at,
            "finished_at": self.finished_at,
            "elapsed_ms": self.elapsed_ms,
            "eta_ms": self.eta_ms,
            "summary": self.summary,
            "error": self.error,
            "meta": dict(self.meta),
        }


class TaskTracker:
    """Thread-safe registry for long-running Studio tasks with asyncio SSE pub-sub."""

    def __init__(self, max_recent: int = 12) -> None:
        self._lock = threading.RLock()
        self._active: dict[str, TrackedTask] = {}
        self._recent: deque[dict[str, Any]] = deque(maxlen=max(1, int(max_recent)))
        self._subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[None]]] = set()
        self._last_notify_mono: float = 0.0
        self._snapshot_order = 0

    def _refresh_timing(self, task: TrackedTask) -> None:
        now_m = time.monotonic()
        elapsed = max(0, int((now_m - task._started_mono) * 1000))
        task.elapsed_ms = elapsed
        task.updated_at = _utc_now_iso()
        if task.status == "running" and task.percent is not None and 5.0 <= task.percent < 100.0:
            rem = int(elapsed * (100.0 - task.percent) / max(task.percent, 0.1))
            task.eta_ms = max(0, rem)
        elif task.status != "running":
            task.eta_ms = 0
        else:
            task.eta_ms = None

        for step in task.steps:
            if step.status == "running" and step._started_mono > 0:
                step.elapsed_ms = max(0, int((now_m - step._started_mono) * 1000))

    def start_task(
        self,
        kind: str,
        title: str,
        *,
        steps: list[tuple[str, str]],
        task_id: str | None = None,
        show_in_dock: bool = True,
        meta: dict[str, Any] | None = None,
        stage: str | None = None,
        stage_label: str | None = None,
        indeterminate: bool = False,
    ) -> TrackedTask:
        base_tid = _sanitize_task_id(task_id)
        now_m = time.monotonic()
        step_objs = [TaskStep(id=sid, label=lbl) for sid, lbl in steps]
        if step_objs:
            step_objs[0].status = "running"
            step_objs[0]._started_mono = now_m

        with self._lock:
            tid = base_tid
            if tid in self._active:
                prefix = base_tid[:55]
                while True:
                    cand = f"{prefix}_{uuid.uuid4().hex[:8]}"
                    if cand not in self._active:
                        tid = cand
                        break

            task = TrackedTask(
                task_id=tid,
                kind=kind,
                title=title,
                status="running",
                stage=stage if stage is not None else (step_objs[0].id if step_objs else kind),
                stage_label=stage_label if stage_label is not None else (step_objs[0].label if step_objs else title),
                percent=None if (indeterminate or not step_objs) else 0.0,
                show_in_dock=show_in_dock,
                steps=step_objs,
                meta=dict(meta or {}),
                _started_mono=now_m,
            )
            self._active[tid] = task
        self._notify(force=True)
        return task

    def set_step(
        self,
        task_id: str,
        step_id: str,
        *,
        status: str = "running",
        detail: str | None = None,
        stage_label: str | None = None,
        percent: float | None = None,
        current: int | None = None,
        total: int | None = None,
        auto_complete_previous: bool = True,
        indeterminate: bool = False,
        meta_update: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            task = self._active.get(task_id)
            if task is None:
                return
            now_m = time.monotonic()
            found_idx = -1
            for idx, st in enumerate(task.steps):
                if st.id == step_id:
                    found_idx = idx
                    break
            if found_idx >= 0:
                if auto_complete_previous:
                    for prev in task.steps[:found_idx]:
                        if prev.status in ("pending", "running"):
                            if prev.status == "running" and prev._started_mono > 0:
                                prev.elapsed_ms = max(0, int((now_m - prev._started_mono) * 1000))
                            prev.status = "done"
                cur_step = task.steps[found_idx]
                if status == "running" and cur_step.status != "running":
                    cur_step._started_mono = now_m
                elif status != "running" and cur_step.status == "running" and cur_step._started_mono > 0:
                    cur_step.elapsed_ms = max(0, int((now_m - cur_step._started_mono) * 1000))
                cur_step.status = status
                if detail is not None:
                    cur_step.detail = detail
                task.stage = cur_step.id
                task.stage_label = stage_label if stage_label is not None else cur_step.label
            elif stage_label is not None:
                task.stage = step_id
                task.stage_label = stage_label

            if detail is not None:
                task.detail = detail
            if indeterminate:
                task.percent = None
            elif percent is not None:
                task.percent = max(0.0, min(100.0, float(percent)))
            if current is not None:
                task.current = int(current)
            if total is not None:
                task.total = int(total)
            if meta_update:
                task.meta.update(meta_update)
            self._refresh_timing(task)
        self._notify()

    def update_task(
        self,
        task_id: str,
        *,
        stage: str | None = None,
        stage_label: str | None = None,
        percent: float | None = None,
        detail: str | None = None,
        current: int | None = None,
        total: int | None = None,
        step_id: str | None = None,
        step_detail: str | None = None,
        indeterminate: bool = False,
        meta_update: dict[str, Any] | None = None,
        force: bool = False,
    ) -> None:
        with self._lock:
            task = self._active.get(task_id)
            if task is None:
                return
            if stage is not None:
                task.stage = stage
            if stage_label is not None:
                task.stage_label = stage_label
            if detail is not None:
                task.detail = detail
            if indeterminate:
                task.percent = None
            elif percent is not None:
                task.percent = max(0.0, min(100.0, float(percent)))
            if current is not None:
                task.current = int(current)
            if total is not None:
                task.total = int(total)
            if step_id is not None:
                for st in task.steps:
                    if st.id == step_id:
                        if step_detail is not None:
                            st.detail = step_detail
                        elif detail is not None:
                            st.detail = detail
                        break
            if meta_update:
                task.meta.update(meta_update)
            self._refresh_timing(task)
        self._notify(force=force)

    def finish_task(
        self,
        task_id: str,
        *,
        summary: str = "",
        detail: str = "",
        stopped: bool = False,
        meta_update: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            task = self._active.pop(task_id, None)
            if task is None:
                return None
            now_m = time.monotonic()
            for st in task.steps:
                if st.status in ("pending", "running"):
                    if st.status == "running" and st._started_mono > 0:
                        st.elapsed_ms = max(0, int((now_m - st._started_mono) * 1000))
                    st.status = "done"
            task.status = "attention" if (meta_update or {}).get("issues") else "done"
            if stopped:
                task.status = "stopped"
            else:
                task.percent = 100.0
            task.eta_ms = 0
            task.finished_at = _utc_now_iso()
            if summary:
                task.summary = summary
                task.stage_label = summary
            if detail:
                task.detail = detail
            if meta_update:
                task.meta.update(meta_update)
            self._refresh_timing(task)
            snap = task.to_dict()
            if task.kind == "sync" and task.status == "done" and task.meta.get("no_changes"):
                # Remove redundant successes before they can evict failures from the bounded feed.
                scope = (task.meta.get("kb"), task.meta.get("project"))
                for previous in tuple(self._recent):
                    meta = previous.get("meta") or {}
                    if (previous["kind"] == "sync" and previous["status"] == "done"
                            and meta.get("no_changes") and (meta.get("kb"), meta.get("project")) == scope):
                        self._recent.remove(previous)
            self._recent.appendleft(snap)
        self._notify(force=True)
        return snap

    def fail_task(self, task_id: str, error_msg: str) -> dict[str, Any] | None:
        with self._lock:
            task = self._active.pop(task_id, None)
            if task is None:
                return None
            now_m = time.monotonic()
            for st in task.steps:
                if st.status == "running":
                    if st._started_mono > 0:
                        st.elapsed_ms = max(0, int((now_m - st._started_mono) * 1000))
                    st.status = "error"
                    st.detail = error_msg
                    break
            task.status = "error"
            task.stage_label = "任务未完成"
            task.error = error_msg
            task.detail = error_msg
            task.eta_ms = None
            task.finished_at = _utc_now_iso()
            self._refresh_timing(task)
            snap = task.to_dict()
            self._recent.appendleft(snap)
        self._notify(force=True)
        return snap

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            t = self._active.get(task_id)
            if t is not None:
                self._refresh_timing(t)
                return t.to_dict()
            for r in self._recent:
                if r.get("task_id") == task_id:
                    return copy.deepcopy(r)
            return None

    def clear_recent(self) -> None:
        """Completed messages can refer to files in a previous workspace."""
        with self._lock:
            self._recent.clear()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            active_list: list[dict[str, Any]] = []
            for t in self._active.values():
                self._refresh_timing(t)
                active_list.append(t.to_dict())
            # The local HTTP endpoint and SSE share this ordering, including
            # across service restarts on the same boot. Microseconds fit JS integers.
            self._snapshot_order = max(self._snapshot_order + 1, time.monotonic_ns() // 1000)
            return {
                "snapshot_order": self._snapshot_order,
                "active": active_list,
                "recent": [copy.deepcopy(r) for r in self._recent],
                "server_time": _utc_now_iso(),
            }

    def legacy_sync_progress(self) -> dict[str, Any]:
        """Backward-compatible projection for `GET /api/sync/progress`."""
        with self._lock:
            dock_tasks = [t for t in self._active.values() if t.show_in_dock]
            if not dock_tasks:
                return {
                    "running": False,
                    "stage": "sync",
                    "file": "",
                    "batch_index": 0,
                    "total_batches": 0,
                    "page_start": 0,
                    "page_end": 0,
                    "page_count": 0,
                    "chunks_done": 0,
                }
            latest = dock_tasks[-1]
            m = latest.meta
            return {
                "running": True,
                "stage": latest.stage or latest.kind,
                "file": str(m.get("file", latest.title)),
                "batch_index": int(m.get("batch_index", 0)),
                "total_batches": int(m.get("total_batches", 0)),
                "page_start": int(m.get("page_start", 0)),
                "page_end": int(m.get("page_end", 0)),
                "page_count": int(m.get("page_count", 0)),
                "chunks_done": int(m.get("chunks_done", latest.current)),
            }

    def _notify(self, *, force: bool = False) -> None:
        now_m = time.monotonic()
        with self._lock:
            if not force and (now_m - self._last_notify_mono) < 0.08:
                return
            self._last_notify_mono = now_m
            subs = list(self._subscribers)
        if not subs:
            return
        for loop, q in subs:
            # Notify, don't enqueue state. Different workers can schedule
            # callbacks out of order. Read current state when the client drains it.
            def _push(queue: asyncio.Queue[None] = q) -> None:
                if not queue.full():
                    queue.put_nowait(None)

            try:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(_push)
            except RuntimeError:
                pass

    async def subscribe(self) -> AsyncIterator[dict[str, Any] | None]:
        """Yield state snapshots whenever tasks update, or `None` on 15s keepalive."""
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[None] = asyncio.Queue(maxsize=1)
        entry = (loop, q)
        with self._lock:
            self._subscribers.add(entry)
        try:
            yield self.snapshot()
            while True:
                try:
                    await asyncio.wait_for(q.get(), timeout=15.0)
                    yield self.snapshot()
                except asyncio.TimeoutError:
                    yield None
        finally:
            with self._lock:
                self._subscribers.discard(entry)
