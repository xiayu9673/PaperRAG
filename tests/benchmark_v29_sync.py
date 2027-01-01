"""Queue a real offline sync beyond both observed client timeouts.

Only a disposable project, local stdio connections and preinstalled model
weights are used. No running desktop process, API or client profile.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from time import monotonic

from mcp import ClientSession, StdioServerParameters, stdio_client

from paper_rag.config import load_config
from paper_rag.mcp_check import local_spec
from paper_rag.sync_locks import hold
from tests.test_rag_pipeline import _write_test_config


async def request(cfg, *, submit=False):
    spec = StdioServerParameters(
        command=sys.executable,
        args=["-IB", "-X", "utf8", "-m", "paper_rag.mcp_server"],
        cwd=str(cfg.config_path.parent),
        env={
            **local_spec(cfg.config_path, "full" if submit else "read")["env"],
            "PYTHONUTF8": "1",
            "HF_HUB_OFFLINE": "1",
        },
    )
    async with stdio_client(spec) as streams, ClientSession(*streams) as client:
        await client.initialize()
        args = dict(request_id="reconnect-v29")
        tool = "sync_knowledge_base" if submit else "kb_status"
        if submit:
            args.update(background="auto", project="Alpha", kb="primary")
        result = await asyncio.wait_for(client.call_tool(tool, args), 10)
        text = result.content[0].text
        assert not result.is_error, text
        reply = json.loads(text)
        assert reply["ok"] and reply["task"]["meta"]["project"] == "Alpha"
        return reply


async def run(root):
    cfg = load_config(_write_test_config(root, model_cache_dir=Path("knowledge_base/.cache").resolve()))
    cfg.ensure_directories()
    folder = cfg.primary_dir / "Alpha"
    folder.mkdir()
    (folder / "mock.txt").write_text("合成的供水记录。", "utf8")
    with hold(cfg.index_dir, "primary") as held:
        assert held
        start = monotonic()
        first = await request(cfg, submit=True)
        tid = first["task_id"]
        assert not first["reused"]
        print("Posted and disconnected in", round(monotonic() - start, 2), "seconds", flush=True)
        for limit in (121, 182):
            await asyncio.sleep(max(0, limit - (monotonic() - start)))
            state = await request(cfg)
            assert state["task_id"] == tid and state["task"]["status"] == "running"
            assert state["task"]["meta"]["searchable_count"] == 0
            print("Independent read-only connection after", limit, "seconds found the live task", flush=True)
        again = await request(cfg, submit=True)
        assert again["reused"] and again["task_id"] == tid
    for _ in range(35):
        state = await request(cfg)
        assert state["task_id"] == tid
        if state["task"]["status"] != "running":
            break
        await asyncio.sleep(1)
    assert state["task"]["status"] == "done", state["task"]["status"]
    assert state["report"]["primary"]["added_count"] == 1
    assert state["task"]["meta"]["searchable_count"] == 1
    assert (await request(cfg, submit=True))["reused"]
    print("PASS: one durable receipt, one searchable document, no duplicate job")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        asyncio.run(run(Path(folder).resolve()))
