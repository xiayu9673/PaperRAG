"""Sync receipts, reconnects, and selective retry in Studio, using an isolated local index."""

import subprocess
import sys
import threading
import time
from unittest.mock import patch

from playwright.sync_api import expect

from paper_rag.sync_jobs import recent
from paper_rag.sync_locks import hold
from tests.browser_research_e2e import main


def exercise_other_clients(page, base):
    """Simulate snapshots from two sources and the older SSE client arriving out of order."""
    loc = page.locator
    queued = {
        "task_id": "sync_peer", "kind": "sync", "title": "同步一手资料库 · 测试项目",
        "stage": "queued", "stage_label": "同步排队中", "status": "running", "percent": None,
        "meta": {"source": "mcp", "kb": "primary", "project": "测试项目"},
    }
    interrupted = {
        "task_id": "sync_lost", "kind": "sync", "title": "同步理论文献库",
        "stage": "interrupted", "stage_label": "同步已中断", "status": "error",
        "error": "已入库的资料仍保留。", "meta": {"source": "cli", "kb": "theory", "retryable": True},
    }
    done = {
        "task_id": "sync_done", "kind": "sync", "title": "同步双库",
        "stage": "done", "stage_label": "同步完成", "status": "done",
        "meta": {"kb": "all", "source": "studio", "no_changes": True},
    }
    tasks = [queued, interrupted, done, {**done, "task_id": "sync_older"}]

    def snapshot(route):
        if "?task_id=sync_peer" in route.request.url:
            return route.fulfill(json={"ok": True, "task": queued})
        route.fulfill(json={"ok": True, "tasks": tasks})

    page.route("**/api/sync/jobs*", snapshot)
    page.set_viewport_size({"width": 850, "height": 760})
    page.goto(base, wait_until="domcontentloaded")
    loc("#btn-notifications").click()
    cards = loc("#task-dock .task-card")
    expect(cards).to_have_count(3)
    peer = cards.filter(has_text="MCP 助手")
    lost = cards.filter(has_text="命令行")
    expect(lost).to_contain_text("已入库的资料仍保留")
    expect(lost.get_by_role("button", name="重试未完成项")).to_be_enabled()
    expect(peer).to_contain_text("排队中")
    expect(peer).not_to_contain_text("%")
    expect(cards.filter(has_text="工作台")).to_have_attribute("data-task-id", "sync_done")
    page.evaluate("task => applyTaskSnapshot({active:[task], recent:[]})", queued)
    expect(peer).to_have_count(1)
    loc("#btn-task-clear").click()
    expect(cards).to_have_count(2)
    peer.locator("summary").focus()
    page.keyboard.press("Enter")
    expect(peer).to_contain_text("sync_peer")
    queued.update(stage="embedding", stage_label="正在计算向量", detail="长文件名" * 25 + ".md",
                  current=1, total=4, percent=25)
    with page.expect_response("**/api/sync/jobs?task_id=sync_peer"):
        peer.get_by_role("button", name="重新查询").click()
    expect(peer).to_contain_text("1/4")
    expect(peer).to_contain_text("25%")
    expect(peer.locator("details")).to_have_attribute("open", "")
    assert loc(".notification-feed").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    lost.get_by_role("button", name="知道了，关闭").click()
    page.reload(wait_until="domcontentloaded")
    loc("#btn-notifications").click()
    expect(peer).to_contain_text("25%")
    expect(cards).to_have_count(1)
    page.unroute("**/api/sync/jobs*")
    page.set_viewport_size({"width": 1280, "height": 820})
    print("PASS: shared task IDs, sources, queue, progress, narrow view and dismissed records", flush=True)


def exercise_unconfirmed(page, base):
    """Simulate temporary disconnection, delayed admission and a lookup returning a different ID."""
    loc = page.locator
    posts, reads = [], []
    available = False

    def unconfirmed(route):
        posts.append(route.request.post_data_json)
        route.abort("timedout")

    def lookup(route):
        if "?request_id=" not in route.request.url:
            return route.fulfill(json={"ok": True, "tasks": []})
        reads.append(route.request.url.split("=")[-1])
        if len(reads) == 1:
            return route.abort("failed")
        if not available:
            return route.fulfill(status=404, json={"user_message": "尚未找到记录"})
        route.fulfill(json={"ok": True, "task": {
            "task_id": "sync_original", "kind": "sync", "status": "done", "stage": "done",
            "stage_label": "同步完成", "title": "同步双库", "meta": {"kb": "all", "source": "mcp"},
        }})

    page.route("**/api/sync", unconfirmed)
    page.route("**/api/sync/jobs*", lookup)
    page.goto(base, wait_until="domcontentloaded")
    loc("#btn-sync-all").click()
    loc("#btn-notifications").click()
    cards = loc("#task-dock .task-card")
    expect(cards).to_contain_text("未重复提交")
    expect(cards.locator("[data-sync-action=retry]")).to_have_count(0)
    page.reload(wait_until="domcontentloaded")
    loc("#btn-notifications").click()
    expect(cards).to_contain_text("未查到原请求", timeout=10000)
    expect(cards.locator("[data-sync-action=retry]")).to_have_count(0)
    available = True
    cards.get_by_role("button", name="重新查询").click()
    expect(cards).to_have_attribute("data-task-id", "sync_original")
    expect(cards).to_contain_text("MCP 助手")
    assert len(posts) == 1 and set(reads) == {posts[0]["request_id"]}
    page.unroute("**/api/sync")
    page.unroute("**/api/sync/jobs*")
    print("PASS: unconfirmed submission survives reload, read-only recovery without a duplicate POST", flush=True)

    # A late task with the same ID can replace the pending card entirely.
    # The stale submission must not keep the sync button blocked after that.
    late = {}
    attempts = []
    def delayed(route):
        if "?request_id=" not in route.request.url:
            return route.fulfill(json={"ok": True, "tasks": [late] if late else []})
        attempts.append(route.request.url.split("=")[-1])
        if not late:
            return route.fulfill(status=404, json={"user_message":"尚未生成清单"})
        route.fulfill(json={"ok":True, "task":late})
    page.route("**/api/sync", unconfirmed)
    page.route("**/api/sync/jobs*", delayed)
    page.reload(wait_until="domcontentloaded")
    loc("#btn-sync-all").click()
    loc("#btn-notifications").click()
    expect(cards).to_contain_text("未查到原请求", timeout=15000)
    assert len(attempts) >= 3
    key = posts[-1]["request_id"]
    late.update(task_id=key, kind="sync", title="同步双库", status="done", stage_label="同步完成",
                meta={"kb":"all","source":"studio"})
    page.evaluate("() => SyncJobs.refresh()")
    expect(cards).to_contain_text("同步完成")
    expect(loc("#btn-sync-all")).not_to_have_text("查看双库同步进度")
    assert page.evaluate("id => !SyncJobs.active('all') && !JSON.stringify(sessionStorage).includes(id)", key)
    assert len(posts) == 2 and set(attempts) == {key}
    page.unroute("**/api/sync")
    page.unroute("**/api/sync/jobs*")
    print("PASS: late completed receipt clears the pending ID and releases sync", flush=True)

    # The server may coalesce a repeated request after the original already finished.
    for status, label in (("done", "同步完成"), ("error", "需处理")):
        task = {
            "task_id": "sync_" + status + "_again", "kind": "sync", "title": "同步双库",
            "status": status, "stage_label": label, "meta": {"kb": "all", "source": "studio"},
        }
        page.route("**/api/sync", lambda route, _request, task=task: route.fulfill(json={
            "ok": True, "already_running": True, "task_id": task["task_id"], "task": task,
        }))
        loc("#btn-sync-all").click()
        expect(loc("#notification-label")).to_have_text(label)
        expect(loc("#btn-notifications")).to_have_attribute("title", "已找回原任务，未重复提交。" + label)
        expect(loc("#btn-sync-all")).not_to_have_text("查看双库同步进度")
        page.unroute("**/api/sync")
    print("PASS: duplicate requests display final state, including a failed prior attempt", flush=True)


def exercise_server(page, engine, base):
    loc = page.locator
    theory = engine.config.theory_dir
    kept, retry = "合成资料保留甲", "合成资料重试乙"
    for marker in (kept, retry):
        (theory / f"{marker}.md").write_text(marker + "正文", encoding="utf-8")
    posts, receipts, calls = [], [], []
    release = threading.Event()
    embed = engine.embedder.embed_documents

    def transient_failure(texts):
        for marker in (kept, retry):
            if any(marker in text for text in texts):
                calls.append(marker)
                if marker == retry and calls.count(marker) == 1:
                    assert release.wait(30)
                    raise OSError("synthetic-private")
        return embed(texts)

    def submit(route):
        posts.append(route.request.post_data_json)
        if len(posts) == 1:
            # The server accepted the sync. Lose only its acknowledgement.
            response = route.fetch()
            assert response.ok, response.status
            receipts.append(response.json())
            return route.abort("timedout")
        route.continue_()

    page.route("**/api/sync", submit)
    page.goto(base, wait_until="domcontentloaded")
    cards = loc("#task-dock .task-card")
    with patch.object(engine.embedder, "embed_documents", transient_failure):
        try:
            with page.expect_response("**/api/sync/jobs?request_id=*") as event:
                loc("#btn-sync-all").click()
            assert posts[0]["background"] is True
            assert event.value.url.endswith("?request_id=" + posts[0]["request_id"])
            original = receipts[0]["task_id"]
            assert event.value.json()["task"]["task_id"] == original
            expect(loc("#btn-sync-all")).to_have_text("查看双库同步进度")
            loc("#btn-sync-all").click()
            expect(cards).to_have_count(1)
            expect(cards).to_contain_text("工作台")
            expect(cards).to_have_attribute("data-task-id", original)
            page.reload(wait_until="domcontentloaded")
            expect(loc("#btn-sync-all")).to_have_text("查看双库同步进度")
            loc("#btn-sync-all").click()
            expect(cards).to_have_attribute("data-task-id", original)
            assert len(posts) == 1
        finally:
            release.set()
        failed = loc("#task-dock .task-card.attention")
        expect(failed).to_contain_text("1 份失败", timeout=15000)
        failed.locator("summary").click()
        expect(failed).to_contain_text(retry + ".md")
        expect(failed).not_to_contain_text("synthetic-private")
        page.reload(wait_until="domcontentloaded")
        loc("#btn-notifications").click()
        btn = failed.get_by_role("button", name="重试未完成项")
        expect(btn).to_be_enabled()
        # Two immediate clicks must have only one effect, even across a card re-render.
        btn.evaluate("el => {el.click(); el.click()}")
        expect(loc("#task-dock .task-card.done")).to_contain_text("同步完成", timeout=15000)
        expect(cards).to_have_count(1)
        assert len(posts) == 2
        assert set(posts[1]) == {"background", "retry_task_id", "request_id"}
        assert posts[1]["retry_task_id"] == original and posts[1]["background"] is True
        assert posts[1]["request_id"] != posts[0]["request_id"]
        assert calls.count(kept) == 1 and calls.count(retry) == 2, calls
        loc("#btn-task-clear").click()
        with page.expect_response("**/api/sync/jobs"):
            page.reload(wait_until="domcontentloaded")
        loc("#btn-notifications").click()
        expect(loc("#notification-empty")).to_be_visible()
        expect(cards).to_have_count(0)
    print("PASS: lost acknowledgement, lookup by request ID, reload and retry only the failed file", flush=True)


def mcp_worker():
    """A separate process invokes the registered tool against the same temporary index."""
    import json
    from contextlib import closing
    from pathlib import Path

    from paper_rag import mcp_server
    from paper_rag.config import load_config
    from paper_rag.indexer import DualKnowledgeEngine
    from tests.test_rag_pipeline import DeterministicTestEmbedder, DeterministicTestReranker

    peer = DualKnowledgeEngine(load_config(Path(sys.argv[1])), embedder=DeterministicTestEmbedder(dim=1024),
                               reranker=DeterministicTestReranker())
    with closing(peer), patch.object(mcp_server, "get_engine", return_value=peer):
        tools = {t.name: t.fn for t in mcp_server.create_server()._tool_manager.list_tools()}
        report = json.loads(tools["sync_knowledge_base"](request_id="peer_jobs_01"))
        assert report["theory"]["added_count"] == 1, report


def exercise_mcp(page, engine, base):
    (engine.config.theory_dir / "外部同步演练.md").write_text("离线模拟工作台显示另一个进程的任务。", encoding="utf-8")
    page.unroute("**/api/sync")
    page.goto(base, wait_until="domcontentloaded")
    code = "from tests.browser_sync_jobs_e2e import mcp_worker; mcp_worker()"
    with hold(engine.config.index_dir, "theory") as owns:
        assert owns
        child = subprocess.Popen([sys.executable, "-B", "-c", code, str(engine.config.config_path)])
        try:
            deadline = time.monotonic() + 30
            while not any(t["meta"]["source"] == "mcp" and t["stage"] == "queued" for t in recent(engine)):
                assert child.poll() is None and time.monotonic() < deadline
                time.sleep(0.1)
            page.reload(wait_until="domcontentloaded")
            expect(page.locator("#btn-sync-all")).to_have_text("查看双库同步进度")
            page.locator("#btn-sync-all").click()
            card = page.locator("#task-dock .task-card").filter(has_text="MCP 助手")
            expect(card).to_contain_text("排队中")
            task_id = card.get_attribute("data-task-id")
        except BaseException:
            child.terminate()
            child.wait(10)
            raise
    try:
        assert child.wait(30) == 0
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(10)
    expect(card).to_contain_text("同步完成", timeout=10000)
    expect(card).to_contain_text("新增 1 份")
    expect(card).to_have_attribute("data-task-id", task_id)
    print("PASS: registered MCP tool in a separate process, queued writer and completion in Studio", flush=True)


def exercise(page, engine, base, requests):
    exercise_other_clients(page, base)
    exercise_unconfirmed(page, base)
    exercise_server(page, engine, base)
    exercise_mcp(page, engine, base)
    assert not requests


if __name__ == "__main__":
    main(exercise)
