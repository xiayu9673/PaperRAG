"""Run a single user-confirmed summary batch per Studio, using the normal task dock."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from paper_rag.llm_client import ModelServiceError
from paper_rag.task_tracker import TaskTracker


class SummaryTargetChanged(RuntimeError):
    """Stop a confirmed batch before it can use changed settings or a different scope."""


class SummaryBatch:
    def __init__(self, tracker: TaskTracker):
        self.tracker = tracker
        self.task_id = ""
        self.stopping = False
        self._task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def cancel(self, task_id: str) -> bool:
        if not self.running or self.task_id != task_id:
            return False
        self.stopping = True
        self.tracker.update_task(task_id, stage_label="正在停止，等待当前请求结束", meta_update={"stopping": True})
        return True

    async def close(self) -> None:
        if self.cancel(self.task_id):
            await self._task

    def start(
        self, paths: list[str], concurrency: int, model: str,
        summarize: Callable[[str], Awaitable[bool]],
    ) -> str:
        if self.running:
            raise RuntimeError("已有批量摘要任务在执行，请稍后再试。")
        self.stopping = False
        total = len(paths)
        job = self.tracker.start_task(
            "summary_batch", f"批量 AI 摘要 · {total} 份", steps=[("summary", "正在生成")],
            meta={"model": model, "concurrency": concurrency},
        )
        self.task_id = job.task_id
        self.tracker.update_task(job.task_id, total=total, current=0)
        self._task = asyncio.create_task(self._run(paths, concurrency, summarize))
        return self.task_id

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
                        reason = "资料范围或模型配置已变更，请重新确认"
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
