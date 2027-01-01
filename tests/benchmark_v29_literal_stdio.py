"""Time the local MCP protocol separately from search using synthetic files only.

The client never opens a knowledge-base file. The instrumented server records
only tool durations inside the disposable directory. No remote model or UI.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from time import perf_counter

from mcp import ClientSession, StdioServerParameters, stdio_client

from paper_rag.mcp_check import local_spec
from tests.benchmark_v29_literal import _fixture, _summary
from tests.test_v27_compact_delivery import _isolated

SERVER = """
from paper_rag import mcp_server
from paper_rag.mcp_registry import KnowledgeServer
from time import perf_counter
original=KnowledgeServer.call_tool
async def measured(self,name,*args,**kwargs):
    start=perf_counter()
    result=await original(self,name,*args,**kwargs)
    elapsed=(perf_counter()-start)*1000
    with open("measurements.txt","a",encoding="ascii") as f:
        print(elapsed,file=f)
    return result
KnowledgeServer.call_tool=measured
mcp_server.main()
"""


async def measure(root):
    with _isolated(root) as engine:
        expected = _fixture(engine, 350)
        assert not engine.sync_theory().errors
        env = local_spec(engine.config.config_path, "read")["env"]
    params = StdioServerParameters(
        command=sys.executable,
        cwd=str(root),
        args=["-IB", "-X", "utf8", "-c", SERVER],
        env={**env, "PYTHONUTF8": "1", "HF_HUB_OFFLINE": "1"},
    )
    started = perf_counter()
    samples = []
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        options = next(t.input_schema for t in (await client.list_tools()).tools if t.name == "search_theory")
        assert "literal_view" in options["properties"]
        startup = (perf_counter() - started) * 1000

        async def request(term="P9", **kw):
            args = dict(query=term, mode="literal", max_bytes=8192, **kw)
            begin = perf_counter()
            reply = await client.call_tool("search_theory", args)
            payload = reply.content[0].text
            assert not reply.is_error and len(payload.encode()) <= args["max_bytes"]
            data = json.loads(payload)
            samples.append((perf_counter() - begin) * 1000)
            assert not data.get("error") and not data["partial"]
            return data

        pages = []
        cursor = None
        seen = []
        while True:
            data = await request(cursor=cursor)
            assert data["scanned"] == 350 and data["total"] == len(expected)
            seen.extend(r["relative_path"] for r in data["hits"])
            pages.append(samples[-1])
            cursor = data["next_cursor"]
            if not cursor:
                break
        assert sorted(seen) == sorted(expected)
        warm = []
        repeats = []
        for n in range(20):
            assert (await request(f"Case-{n:04d}"))["total"] == 2
            warm.append(samples[-1])
            assert (await request())["total"] == len(expected)
            repeats.append(samples[-1])
        view = await request(literal_view="sources")
        lead = view["hits"][0]
        assert view["position_count"] == view["files"] == len(expected)
        hit = await request(literal_source=lead["literal_source"])
        assert hit["scanned"] == hit["total"] == 1
        assert hit["hits"][0]["relative_path"] == lead["relative_path"]
    costs = [float(line) for line in (root / "measurements.txt").read_text("ascii").splitlines()]
    overhead = [outer - inner for outer, inner in zip(samples, costs, strict=True)]
    assert min(overhead) >= 0
    print(
        json.dumps(
            dict(
                process_and_tools_ms=round(startup, 2),
                cold_ms=round(pages[0], 2),
                pages=len(pages),
                all_pages_ms=round(sum(pages), 2),
                last_ms=round(pages[-1], 2),
                warm=_summary(warm),
                replay=_summary(repeats),
                overview_ms=round(samples[-2], 2),
                expand_ms=round(samples[-1], 2),
                outside_handler_ms=_summary(overhead),
            )
        )
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as location:
        asyncio.run(measure(Path(location).resolve()))
