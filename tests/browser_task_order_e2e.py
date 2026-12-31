"""Late HTTP task reads must not replace a newer terminal notification from SSE."""
from unittest.mock import patch

from playwright.sync_api import expect

from tests import browser_research_e2e as harness


def run():
    create = harness.create_app
    trackers = []

    def app(*args, **kwargs):
        server = create(*args, **kwargs)
        trackers.append(server.app.state.task_tracker)
        return server

    def exercise(page, engine, base, requests):
        tracker, = trackers
        page.goto(base, wait_until="domcontentloaded")
        page.wait_for_function("state.tasks.eventSource?.readyState === 1 && state.tasks.receivedSnapshot")
        page.locator("#btn-notifications").click()
        task = tracker.start_task("transcription", "合成转写", steps=[], stage_label="正在转写第 2 片",
                                  meta={"job": "synthetic", "project": "Alpha"})
        card = page.locator(f'#task-dock [data-task-id="{task.task_id}"]')
        expect(card).to_contain_text("正在转写第 2 片")

        # Let the server generate the real response, but hold its delivery.
        page.evaluate("""async () => {
            const oldFetch = window.fetch;
            let capture;
            const captured = new Promise(resolve => { capture = resolve; });
            const gate = new Promise(resolve => { window.releaseTaskRead = resolve; });
            window.fetch = async (...args) => {
                if (args[0] !== "/api/tasks") return oldFetch(...args);
                window.fetch = oldFetch;
                const response = await oldFetch(...args);
                capture();
                await gate;
                return response;
            };
            window.pendingTaskRead = refreshTasksOnce();
            await captured;
        }""")
        tracker.fail_task(task.task_id, "千问没有接收本段录音。")
        expect(card).to_contain_text("千问没有接收本段录音")
        prior = page.evaluate("() => { releaseTaskRead(); return pendingTaskRead; }")
        assert any(t["task_id"] == task.task_id for t in prior["active"])
        assert "千问没有接收本段录音" in card.inner_text()
        assert not page.evaluate("state.tasks.active.length")
        assert not requests
        print("PASS: late progress cannot overwrite the transcription failure delivered by SSE")

    with patch.object(harness, "create_app", app):
        harness.main(exercise)


if __name__ == "__main__":
    run()
