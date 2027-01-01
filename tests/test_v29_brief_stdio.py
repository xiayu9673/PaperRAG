"""End-to-end: real JSON-RPC stdio in temporary libraries, no agent accounts."""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import closing

import httpx
import pytest
from mcp import ClientSession, StdioServerParameters, stdio_client

from paper_rag.mcp_check import local_spec
from paper_rag.research import tools
from tests.benchmark_v29_brief import CHANGE, COUNTER, FIRST, LEAD, SCOPE, seed
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine
from tests.test_v29_brief import full_text


async def exercise(cfg, locked, text_only):
    env = local_spec(cfg, "read")["env"]
    if locked:
        env["PAPER_RAG_LOCKED_PROJECT"] = "Alpha"
    if text_only:
        env["PAPER_RAG_MCP_TEXT_ONLY"] = "1"
    params = StdioServerParameters(
        command=sys.executable,
        cwd=str(cfg.parent),
        args=["-IB", "-X", "utf8", "-m", "paper_rag.mcp_server"],
        env={**env, "PYTHONUTF8": "1", "HF_HUB_OFFLINE": "1"},
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as c:
        await c.initialize()
        all_tools = (await c.list_tools()).tools
        table = {t.name: t for t in all_tools}
        assert not (
            {"save_research_entry", "sync_knowledge_base", "add_kb_gap", "update_kb_gap"} & set(table)
        )
        for name in ("search_primary", "search_theory", "list_kb_overview"):
            schema = table[name].input_schema["properties"]["detail"]
            assert "brief" in schema["enum"] and schema["default"] == "auto"
            assert bool(table[name].output_schema) == (not text_only)

        async def call(name, **params):
            reply = await c.call_tool(name, {"detail": "brief", **params})
            text = reply.content[0].text
            assert len(reply.content) == 1 and not reply.is_error, str(text)[:110]
            if text_only:
                assert not reply.structured_content
            else:
                assert reply.structured_content["result"] == text
            assert "另一个项目" not in text
            return json.loads(text)

        response = await call(
            "search_primary",
            project="Alpha",
            sub_kb="水运",
            mode="keyword",
            rerank=False,
            query="早班轮渡",
            queries=["晚班末次"],
            group_by_source=True,
            top_k=2,
        )
        assert all(q in full_text([response]) for q in (FIRST, SCOPE, CHANGE, COUNTER, LEAD))
        assert len(response["documents"]) == response["selected_count"] == 2
        for row in response["hits"]:
            doc = response["documents"][row["ref"]]
            assert not any(k in doc for k in ("absolute_path", "path", "source_path"))
            reply = await c.call_tool(
                "get_chunk_context",
                dict(
                    kb="primary",
                    project="Alpha",
                    chunk_index=row["chunk_index"],
                    window=0,
                    **{k: doc[k] for k in ("relative_path", "edition", "revision", "layout")},
                ),
            )
            assert not reply.is_error
            assert any(q in reply.content[0].text for q in (CHANGE, COUNTER))
        page = await call("search_theory", mode="literal", query="班次EX", max_bytes=1500)
        assert page["position_count"] == 161 and page["next_cursor"]
        counts = await call("list_kb_overview", project="Alpha", kb="primary", sub_kb="水运")
        assert counts["primary"]["sources"] == 5 and "theory" not in counts
        issues = await call("list_kb_overview", project="Alpha", detail="issues", kb="primary", sub_kb="水运")
        assert "issues" in issues and "theory" not in issues
        bad = await c.call_tool(
            "search_theory", dict(mode="literal", detail="brief", query="班次EX", projet="Alpha")
        )
        assert bad.is_error and "未识别" in bad.content[0].text and "hits" not in bad.content[0].text
        if locked:
            bad = await call("list_kb_overview", project="Beta", detail="files", kb="primary")
            assert not bad["ok"] and "files" not in bad


@pytest.mark.parametrize("locked", [False, True])
@pytest.mark.parametrize("text_only", [False, True])
def test_opt_in_transport_does_not_change_tool_scope(tmp_path, locked, text_only):
    cfg = _write_test_config(tmp_path)
    with closing(make_engine(cfg)) as engine:
        seed(engine)
    asyncio.run(asyncio.wait_for(exercise(cfg, locked, text_only), timeout=55))


def test_legacy_studio_cannot_turn_detail_request_into_default_or_full_library(monkeypatch):
    seen = []

    def dispatch(self, url, json):
        seen.append(json)
        return httpx.Response(
            200,
            headers={"X-PaperRAG-Research": "draft-filter"},
            json={"total": 1, "hits": [{"text": "错误范围的内容"}]},
        )

    monkeypatch.setattr(httpx.Client, "post", dispatch)
    remote = tools.remote("Alpha", 8765, True)
    for name in ("search_theory", "search_primary", "list_kb_overview"):
        fn = remote._tool_manager.get_tool(name).fn
        args = {} if name == "list_kb_overview" else dict(query="航运")
        old = json.loads(fn(**args))
        assert old["total"] == 1
        if not args:
            assert "detail" not in str(seen[-1])
        data = fn(**args, detail="brief")
        assert not json.loads(data)["ok"] and "紧凑" in data
        assert "错误范围" not in data
