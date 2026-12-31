"""Release-only checks with real offline models and no existing user library."""
import asyncio
import json
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, stdio_client

from paper_rag.config import load_config
from paper_rag.mcp_check import local_spec
from paper_rag.sync_locks import hold
from tests.test_rag_pipeline import _write_test_config


def index(cfg):
    """Submit while the writer is blocked, release it after both CLI clients exit."""
    def invoke(*args):
        return json.loads(subprocess.check_output(
            [sys.executable, "-IB", "-X", "utf8", "-m", "paper_rag.cli", "--config", str(cfg.config_path), *args],
            timeout=90,
        ))

    def submit(key):
        return invoke("sync", "--kb", "primary", "--background", "--request-id", key)

    keys = ["rc-one", "rc-two"]
    with hold(cfg.index_dir, "primary") as held, ThreadPoolExecutor(2) as pool:
        assert held
        receipts = list(pool.map(submit, keys))
        assert sum(not row["reused"] for row in receipts) == 1
        tid, = {row["task_id"] for row in receipts}

    deadline = time.monotonic() + 180
    for key in keys:
        while True:
            state = invoke("status", "--request-id", key)
            assert state["task_id"] == tid
            if state["task"]["status"] != "running":
                break
            assert time.monotonic() < deadline, state
            time.sleep(1)
        assert state["task"]["status"] == "done", state
        assert state["report"]["primary"]["searchable_count"] == 3
    print("PASS: detached sync, two CLI receipts, one worker, three searchable sources", flush=True)


async def read(config_path):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-IB", "-X", "utf8", "-m", "paper_rag.mcp_server"],
        cwd=str(config_path.parent),
        env={**local_spec(config_path, "read")["env"], "PYTHONUTF8": "1"},
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()

        async def find(query):
            reply = await client.call_tool("search_primary", dict(
                project="Alpha", queries=[query, "垫付"], mode="hybrid", rerank=True, top_k=2,
            ))
            text = reply.content[0].text
            assert not reply.is_error and "rerank=" in text and "vec=" in text, text
            assert "RC_CANAL" in text and "RC_LEDGER" in text and "RC_OTHER_PROJECT" not in text, text
            return time.monotonic(), text.index("RC_CANAL") < text.index("RC_LEDGER")

        for label in ("cold", "warm"):
            start = time.monotonic()
            results = await asyncio.gather(*(find(q) for q in ("修渠", "工程款", "财政补助")))
            elapsed = [end - start for end, _ in results]
            ranking = [first for _, first in results]
            if label == "cold":
                baseline = ranking
            else:
                assert ranking == baseline
            print(f"PASS: {label} read-only MCP, 3 concurrent requests, "
                  f"first={min(elapsed):.2f}s all={max(elapsed):.2f}s", flush=True)


def run():
    cache = Path("knowledge_base/.cache").resolve()
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve() / "离线协作 RC"
        root.mkdir()
        cfg = load_config(_write_test_config(root, model_cache_dir=cache))
        cfg.ensure_directories()
        for project, entries in (
            ("Alpha", ["村里先垫付了修渠工程款，财政补助还没到账。 RC_CANAL",
                       "财务台账标明工程款和垫付日期，另列财政补助。 RC_LEDGER"]),
            ("Beta", ["修渠工程款垫付，财政补助。 RC_OTHER_PROJECT"]),
        ):
            folder = cfg.primary_dir / project
            folder.mkdir()
            for n, line in enumerate(entries):
                (folder / f"记录{n}.txt").write_text(line, encoding="utf8")
        index(cfg)
        asyncio.run(asyncio.wait_for(read(cfg.config_path), timeout=240))


if __name__ == "__main__":
    run()
