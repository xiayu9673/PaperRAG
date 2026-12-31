"""Exercise merged notifications for polling and streaming clients."""
import asyncio
from contextlib import aclosing
from unittest.mock import patch

from paper_rag.task_tracker import TaskTracker


def test_progress_reads_are_ordered_even_on_same_clock_tick():
    tracker = TaskTracker()
    with patch("paper_rag.task_tracker.time.monotonic_ns", return_value=1234000):
        first = tracker.snapshot()
        tid = tracker.start_task("sync", "等待同步", steps=[]).task_id
        active = tracker.snapshot()
        tracker.fail_task(tid, "已停止")
        result = tracker.snapshot()
    assert first["snapshot_order"] < active["snapshot_order"] < result["snapshot_order"] < 2**53
    assert active["active"][0]["status"] == "running"
    assert not result["active"] and result["recent"][0]["status"] == "error"


def test_sse_out_of_order_wakeups_deliver_latest_state():
    async def check():
        tracker = TaskTracker()
        async with aclosing(tracker.subscribe()) as stream:
            before = await anext(stream)
            loop = asyncio.get_running_loop()
            callbacks = []
            with patch.object(loop, "call_soon_threadsafe", side_effect=callbacks.append):
                tid = tracker.start_task("transcription", "合成转写", steps=[]).task_id
                tracker.fail_task(tid, "未接收")
            assert len(callbacks) == 2
            for callback in reversed(callbacks):
                callback()
            message = await asyncio.wait_for(anext(stream), timeout=2)
            assert message["snapshot_order"] > before["snapshot_order"]
            assert not message["active"]
            assert message["recent"][0]["error"] == "未接收"
        assert not tracker._subscribers

    asyncio.run(check())
