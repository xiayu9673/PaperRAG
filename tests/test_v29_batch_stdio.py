"""Exercise stage-five methods using the packaged MCP entry points, with no model calls."""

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
from tests.benchmark_v29_comparison import TOPIC, exercise, seed
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine
from tests.test_v27_compact_delivery import _isolated, _tools
from tests.test_v27_compact_delivery import project as project


@pytest.mark.parametrize("locked", [False, True])
def test_paired_multi_study_keeps_every_counterexample(tmp_path, locked):
    with _isolated(tmp_path) as e:
        expected = seed(e)
        api = _tools("Alpha" if locked else None)

        def get(name, params):
            return api[name](**params)

        baseline = exercise(get, expected, batch=False)
        observed = exercise(get, expected, batch=True)
        assert (
            observed["checked"] == baseline["checked"] == 24
            and observed["verified"] == baseline["verified"] == 6
        )
        assert observed["calls"] <= baseline["calls"] * 0.7


async def protocol(cfg, locked, text_only):
    env = local_spec(cfg, "read")["env"]
    if locked:
        env["PAPER_RAG_LOCKED_PROJECT"] = "Alpha"
    if text_only:
        env["PAPER_RAG_MCP_TEXT_ONLY"] = "1"
    params = StdioServerParameters(
        command=sys.executable,
        args=["-IB", "-X", "utf8", "-m", "paper_rag.mcp_server"],
        cwd=str(cfg.parent),
        env={**env, "PYTHONUTF8": "1", "HF_HUB_OFFLINE": "1"},
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        table = {tool.name: tool for tool in (await client.list_tools()).tools}
        assert "save_research_entry" not in table and "sync_knowledge_base" not in table
        for name, field in (
            ("get_bibliography", "include_abstracts"),
            ("get_bibliography", "include_ai_summary"),
            ("get_document_outline", "documents"),
            ("verify_quotes", "include_context"),
        ):
            assert field in table[name].input_schema["properties"]
        for name, key, fields in [
            ("get_document_outline", "documents", ("relative_path", "revision", "layout", "cursor")),
            (
                "read_document_excerpt",
                "ranges",
                ("section_filter", "section_index", "start_chunk", "page_start", "window"),
            ),
        ]:
            schema = table[name].input_schema["properties"][key]
            assert all(f in str(schema) for f in fields)
            assert '"maxItems": 8' in json.dumps(schema)

        async def ask(name, **params):
            reply = await client.call_tool(name, params)
            text = reply.content[0].text
            assert not reply.is_error, text[:140]
            assert not any(
                secret in text
                for secret in ["日常工作资料", "私有批注", "不应越章交付"]
                if name != "get_document_outline"
            )
            assert len(text.encode()) <= params.get("max_bytes", 8192)
            return json.loads(text)

        name = f"{TOPIC}/论文2.pdf"
        old = await ask("get_bibliography", relative_paths=[name])
        assert "abstracts" not in old["entries"][0]
        listed = await ask("get_bibliography", include_abstracts=True, relative_paths=[name])
        (first,) = listed["entries"]
        assert first["publication_status"] == "found" and "已有研究梗概" not in str(listed)
        ai = await ask("get_bibliography", include_ai_summary=True, relative_paths=[name])
        assert ai["entries"][0]["abstracts"][0]["origin"] == "ai"
        assert "已有研究梗概" in str(ai)
        mixed = await ask(
            "get_document_outline", kb="theory", documents=[name, {"relative_path": "临时缺件.pdf"}]
        )
        article, error = mixed["documents"]
        assert error["status"] == "error" and article["status"] == "complete"
        loc = article["document"]
        (ch,) = [t for t in article["sections"] if t["section"] == "比较与限制"]
        data = await ask(
            "read_document_excerpt",
            kb="theory",
            ranges=[dict(loc, section_index=ch["section_index"], section_filter="比较与限制")],
        )
        assert not data["partial"] and "外来人员仍需" in str(data)
        assert data["ranges"][0]["source"]["revision"] == first["revision"]
        span = first["abstracts"][0]
        q = dict(loc, quote=span["text"], selection=span["selection"])
        reply = await ask("verify_quotes", kb="theory", quotes=[q], include_context=True)
        assert reply["results"][0]["verified"]
        assert reply["results"][0]["context"][0]["page"] == span["page"] == 2
        heads = await ask("list_kb_overview", kb="theory", detail="sources", topic=TOPIC)
        assert heads["total"] == 6 and heads["participant_count"] is None
        wrong = await client.call_tool("get_bibliography", dict(include_ai_summary="false"))
        assert wrong.is_error and "已有研究梗概" not in wrong.content[0].text


@pytest.mark.parametrize("locked", [False, True])
@pytest.mark.parametrize("text_only", [False, True])
def test_protocol_and_schema(tmp_path, locked, text_only):
    cfg = _write_test_config(tmp_path)
    with closing(make_engine(cfg)) as e:
        seed(e)
        e.studio_store.upsert_annotation(
            kb="theory", relative_path=f"{TOPIC}/论文2.pdf", note="私有批注", ai_summary="已有研究梗概"
        )
    asyncio.run(asyncio.wait_for(protocol(cfg, locked, text_only), timeout=60))


def test_refuse_unknown_old_workspace_without_widening_a_requested_view(monkeypatch):
    requests = []

    def relay(self, url, json):
        requests.append(json["args"])
        return httpx.Response(
            200,
            headers={"X-PaperRAG-Research": "draft-filter"},
            json={"ok": True, "ignored": "服务忽略了明确筛选"},
        )

    monkeypatch.setattr(httpx.Client, "post", relay)
    remote = tools.remote("Alpha", 8765, True)
    handlers = {r.name: r.fn for r in remote._tool_manager.list_tools()}
    for name, defaults, new in [
        ("get_document_outline", dict(kb="theory"), dict(documents=["研究.pdf"])),
        ("read_document_excerpt", dict(kb="theory"), dict(ranges=[dict(section_filter="方法")])),
        ("get_bibliography", {}, dict(include_abstracts=True)),
        ("get_bibliography", {}, dict(include_ai_summary=True)),
        ("verify_quotes", dict(quotes=["核对"]), dict(include_context=True)),
        ("get_research_brief", {}, dict(view="reading")),
        ("list_kb_overview", {}, dict(kb="primary", detail="sources")),
    ]:
        response = json.loads(handlers[name](**defaults))
        assert response["ok"]
        assert not set(requests[-1]) & {
            "documents",
            "include_ai_summary",
            "include_abstracts",
            "include_context",
        }
        result = handlers[name](**defaults, **new)
        assert not json.loads(result)["ok"] and "服务忽略" not in result
