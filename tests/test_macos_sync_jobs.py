"""Two fresh macOS web views recover the same sync without shared client storage."""

import platform
import socket
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest
import uvicorn

from paper_rag import sync_jobs
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine

# The existing offscreen host captures a single download and then exits.
# Send just the opaque task ID as proof of which notification was opened.
COMMON = r"""
const find = async (selector, text = "") => {
  const end = Date.now() + 12000;
  do {
    const item = document.querySelector(selector);
    if (item && !item.disabled && item.textContent.includes(text)) return item;
    await new Promise(resolve => setTimeout(resolve, 60));
  } while (Date.now() < end);
  throw Error(selector + " " + text + document.querySelector("#task-dock")?.innerText);
};
const record = card => {
  card.querySelector("summary").click();
  const id = card.dataset.taskId;
  if (!id || !card.querySelector("details[open]")?.textContent.includes(id)) throw Error("No ID");
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([id], {type:"text/plain"}));
  link.download = "receipt.txt";
  document.body.appendChild(link);
  link.click();
};
"""
START = (
    COMMON
    + r"""
(await find("#btn-sync-all")).click();
(await find("#btn-sync-all", "查看双库同步进度")).click();
const button = await find("#task-dock [data-sync-action=query]");
record(button.closest(".task-card"));
return "passed";
"""
)
RETRY = (
    COMMON
    + r"""
(await find("#btn-notifications")).click();
const retry = await find("#task-dock [data-sync-action=retry]");
const card = retry.closest(".task-card");
if (!card.textContent.includes("b.txt")) throw Error("Missing failed file");
retry.click();
// A backgrounded WKWebView suspends its polling timer. Exercise the same
// explicit query button that a researcher can use while the task is running.
for (let i=0; i<40 && !document.querySelector("#task-dock .task-card.done"); i++) {
  await new Promise(resolve=>setTimeout(resolve,100));
  document.querySelector("#task-dock [data-sync-action=query]:not(:disabled)")?.click();
}
const done = await find("#task-dock .task-card.done", "同步完成");
if (!done.textContent.includes(card.dataset.taskId)) throw Error("Retry lost its parent");
record(done);
return "passed";
"""
)


@pytest.mark.skipif(
    sys.platform != "darwin" or int(platform.mac_ver()[0].split(".")[0]) < 12,
    reason="requires macOS WebKit with native downloads",
)
def test_resuming_sync_across_native_windows(tmp_path, monkeypatch):
    exe = tmp_path / "check_sync"
    subprocess.run(
        [
            "xcrun",
            "clang",
            "-fobjc-arc",
            "-mmacosx-version-min=12.0",
            "-framework",
            "Cocoa",
            "-framework",
            "WebKit",
            str(Path(__file__).with_name("macos_qualitative.m")),
            "-o",
            str(exe),
        ],
        check=True,
        timeout=45,
    )
    with closing(make_engine(_write_test_config(tmp_path))) as engine, socket.socket() as sock:
        for name in ["a.txt", "b.txt"]:
            (engine.config.theory_dir / name).write_text("Synthetic document " + name, encoding="utf8")
        original = engine._parse_checked
        attempts = []
        resume = threading.Event()

        def parse(path, *args, **kwargs):
            attempts.append(path.name)
            if path.name == "b.txt" and attempts.count(path.name) == 1:
                assert resume.wait(40)
                raise ValueError("Synthetic failure")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(engine, "_parse_checked", parse)
        app = create_app(engine=engine, privacy_root_override=tmp_path / "vault")
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}/"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=3))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()

        def view(js, name):
            target = tmp_path / name
            subprocess.run([str(exe), url, js, str(target)], check=True, timeout=35, stdout=subprocess.PIPE)
            return target.read_text(encoding="utf8")

        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            parent = view(START, "first.txt")
            assert sync_jobs.query(engine, task_id=parent)["task"]["status"] == "running"
            resume.set()
            child = view(RETRY, "second.txt")
            task = sync_jobs.query(engine, task_id=child)["task"]
            assert task["meta"]["retry_of"] == parent and task["status"] == "done"
            assert attempts == ["a.txt", "b.txt", "b.txt"]
            assert engine.theory_store.stats()["document_count"] == 2
        finally:
            resume.set()
            server.should_exit = True
            thread.join(10)
            assert not thread.is_alive()
