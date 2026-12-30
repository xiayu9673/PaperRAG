"""Run user-confirmed summary batches serially per Studio, using the normal task dock."""
from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from paper_rag.indexer import compute_file_sha256, find_valid_derived_text, source_stamp
from paper_rag.llm_client import ModelServiceError
from paper_rag.platform_utils import check_unlinked
from paper_rag.task_tracker import TaskTracker

MAX_QUEUED_SUMMARY_BATCHES = 8


class SummaryTargetChanged(RuntimeError):
    """Stop a confirmed batch before it can use changed settings or a different scope."""


def summary_revision(root: Path, rel: str, derived: str | None, published: str | None,
                     page_revision: str = "") -> str:
    """Cheap, opaque identity for the file list, including the effective reading edition."""
    def stamp(name):
        st = check_unlinked(root / name, root).stat()
        return (name, st.st_dev, st.st_ino, source_stamp(st))

    value = (str(root), stamp(rel), stamp(derived) if derived else None, published, page_revision)
    return hashlib.sha256(repr(value).encode()).hexdigest()


@dataclass(frozen=True)
class SummarySource:
    """The scope approved at submission. Never enqueue the transcript itself."""

    revision: str
    published: str | None
    digests: tuple[str, ...]
    metadata: tuple[str, ...]

    @staticmethod
    def bibliography(annotation):
        return tuple(annotation.get(k, "") for k in ("title", "author_or_role", "year_or_date"))

    @classmethod
    def capture(cls, root, rel, published, annotation, listed_revision=None, store=None, project=""):
        source = check_unlinked(root / rel, root)
        derived = find_valid_derived_text(source, root, store, project)
        revision = summary_revision(root, rel, derived, published, annotation.get("page_revision", ""))
        if listed_revision is not None and listed_revision != revision:
            raise SummaryTargetChanged()
        paths = [source]
        if derived:
            paths.append(check_unlinked(root / derived, root))
        digests = tuple(compute_file_sha256(p) for p in paths)
        if summary_revision(root, rel, derived, published, annotation.get("page_revision", "")) != revision:
            raise SummaryTargetChanged()
        return cls(revision, published, digests, cls.bibliography(annotation))


class SummaryBatch:
    def __init__(self, tracker: TaskTracker):
        self.tracker = tracker
        self.task_id = ""
        self.stopping = False
        self._closing = False
        self._current_key: tuple[Any, ...] | None = None
        self._queue: list[dict[str, Any]] = []
        self._task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def is_queued(self, task_id: str) -> bool:
        return any(item["task_id"] == task_id for item in self._queue)

    def cancel(self, task_id: str) -> bool:
        for idx, item in enumerate(self._queue):
            if item["task_id"] == task_id:
                self._queue.pop(idx)
                self.tracker.finish_task(
                    task_id,
                    summary="已取消排队",
                    detail="尚未开始执行，已从队列移除",
                    stopped=True,
                    meta_update={"queued": False, "cancelled_from_queue": True},
                )
                return True
        if not self.running or self.task_id != task_id:
            return False
        self.stopping = True
        self.tracker.update_task(task_id, stage_label="正在停止，等待当前请求结束", meta_update={"stopping": True})
        return True

    async def close(self) -> None:
        self._closing = True
        while self._queue:
            item = self._queue.pop(0)
            self.tracker.finish_task(
                item["task_id"],
                summary="已取消排队",
                detail="后台正在关闭，未开始的排队任务已取消",
                stopped=True,
                meta_update={"queued": False, "cancelled_from_queue": True},
            )
        if self.cancel(self.task_id) and self._task is not None:
            await self._task

    def start(
        self, paths: list[str], concurrency: int, model: str,
        summarize: Callable[[str], Awaitable[bool]],
        *,
        scope_key: tuple[Any, ...] | None = None,
    ) -> str:
        key = scope_key if scope_key is not None else (tuple(sorted(paths)),)
        if (self.running and self._current_key == key) or any(item["key"] == key for item in self._queue):
            raise RuntimeError("相同范围的批量摘要任务已在执行或排队中，请到通知中心查看，无需重复提交。")
        if self.running and len(self._queue) >= MAX_QUEUED_SUMMARY_BATCHES:
            raise RuntimeError(f"排队中的批量摘要任务已达上限（{MAX_QUEUED_SUMMARY_BATCHES} 项），请等前序完成后再添加。")

        total = len(paths)
        queued_behind = self.running
        job = self.tracker.start_task(
            "summary_batch", f"批量 AI 摘要 · {total} 份", steps=[("summary", "正在生成")],
            stage="queued" if queued_behind else "summary",
            stage_label="排队等待中" if queued_behind else "正在生成",
            indeterminate=queued_behind,
            meta={"model": model, "concurrency": concurrency, "queued": queued_behind},
        )
        if queued_behind:
            self._queue.append({
                "task_id": job.task_id,
                "key": key,
                "paths": list(paths),
                "concurrency": concurrency,
                "summarize": summarize,
            })
            return job.task_id

        self.stopping = False
        self.task_id = job.task_id
        self._current_key = key
        self.tracker.update_task(job.task_id, total=total, current=0)
        self._task = asyncio.create_task(self._run(list(paths), concurrency, summarize))
        return self.task_id

    def _drain_next(self) -> None:
        if self._closing or not self._queue:
            self._current_key = None
            return
        nxt = self._queue.pop(0)
        self.stopping = False
        self.task_id = nxt["task_id"]
        self._current_key = nxt["key"]
        total = len(nxt["paths"])
        self.tracker.update_task(
            self.task_id,
            stage="summary",
            stage_label="正在生成",
            total=total,
            current=0,
            percent=0.0,
            meta_update={"queued": False},
            force=True,
        )
        self._task = asyncio.create_task(self._run(nxt["paths"], nxt["concurrency"], nxt["summarize"]))

    async def _run(self, paths: list[str], concurrency: int, summarize: Callable[[str], Awaitable[bool]]) -> None:
        queue = iter(paths)
        total = len(paths)
        counts = {"succeeded": 0, "skipped": 0, "failed": 0}
        failures: list[dict[str, str]] = []
        job_id = self.task_id

        def stats() -> str:
            return f"生成 {counts['succeeded']} · 跳过 {counts['skipped']} · 失败 {counts['failed']}"

        async def worker() -> None:
            while not self.stopping:
                path = next(queue, None)
                if path is None:
                    return
                try:
                    saved = await summarize(path)
                    counts["succeeded" if saved else "skipped"] += 1
                except Exception as exc:
                    counts["failed"] += 1
                    # Never copy upstream response bodies, document text or keys into the event stream.
                    if isinstance(exc, SummaryTargetChanged):
                        reason = "资料或接收服务已变化，请刷新列表后重新选择"
                        self.stopping = True
                    elif isinstance(exc, ModelServiceError):
                        reason = str(exc)
                        if exc.stop_batch:
                            self.stopping = True
                    elif isinstance(exc, FileNotFoundError):
                        reason = "文件已移动或不存在"
                    elif isinstance(exc, PermissionError):
                        reason = "文件不可访问"
                    elif isinstance(exc, ValueError):
                        reason = "无法读取正文，请检查文件或先识别文字"
                    else:
                        reason = "处理失败，请单篇重试"
                    failures.append({"path": path, "reason": reason})
                done = sum(counts.values())
                self.tracker.update_task(
                    job_id, current=done, total=total, percent=100 * done / total, detail=stats(),
                    stage_label="正在停止" if self.stopping else f"已处理 {done}/{total} 份",
                    meta_update={**counts, "stopping": self.stopping},
                )

        try:
            await asyncio.gather(*(worker() for _ in range(min(concurrency, total))))
            left = total - sum(counts.values())
            detail = stats() + (f" · 未启动 {left}" if left else "")
            self.tracker.update_task(job_id, meta_update={**counts, "cancelled": left, "failures": failures})
            if failures:
                self.tracker.fail_task(job_id, detail)
            else:
                self.tracker.finish_task(job_id, summary="已停止批量摘要" if left else "已完成批量摘要", detail=detail)
        except BaseException:
            self.tracker.fail_task(job_id, "批量摘要中断，已生成的摘要已保留。")
            raise
        finally:
            if self.task_id == job_id:
                self._drain_next()
