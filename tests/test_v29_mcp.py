"""Actual local stdio clients and delayed inventory. No stored client profiles."""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import closing
from threading import Event

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters, stdio_client
from mcp.server.mcpserver.exceptions import ToolError
from starlette.testclient import TestClient

from paper_rag import mcp_server, sync_jobs
from paper_rag.feedback import InputProblem
from paper_rag.mcp_check import local_spec
from paper_rag.research import tools
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine
from tests.test_v28_sync_jobs import _wait
from tests.test_v28_sync_jobs import library as library


@pytest.mark.parametrize("locked", [True, False])
def test_bad_scope_rejected_before_access(tmp_path, monkeypatch, locked):
    def blocked(*args):
        pytest.fail("a bad request reached a data handler")

    monkeypatch.setattr(mcp_server, "get_engine", blocked)
    monkeypatch.setenv("PAPER_RAG_MCP_READ_ONLY", "1")
    srv = tools.server("A", blocked, studio=True) if locked else mcp_server.create_server()
    for tool, key, value, hint in (
        ("search_primary", "projectt", "secret", "project"),
        ("search_primary", "sub_kbb", "secret", "sub_kb"),
        ("search_primary", "editon", "confirmed", "edition"),
        ("search_primary", "topic", "secret", "sub_kb"),
        ("search_theory", "sub_kb", "secret", "topic"),
        ("verify_quotes", "project_name", "secret", "project"),
        ("read_document_excerpt", "revison", "secret", "revision"),
        ("sync_knowledge_base", "kb", "primary", "未写入"),
    ):
        with pytest.raises(ToolError, match=hint) as exc:
            anyio.run(srv.call_tool, tool, {key: value})
        assert "secret" not in str(exc.value)


def test_automatic_receipt_precedes_scan_and_same_id_does_not_repeat(library, monkeypatch):
    engine = library
    entered, release = Event(), Event()
    original = sync_jobs._inputs
    calls = []

    def inventory(*args):
        entered.set()
        calls.append(1)
        assert release.wait(10)
        return original(*args)

    monkeypatch.setattr(sync_jobs, "_inputs", inventory)
    req = dict(background="auto", request_id="batch_a", kb="primary", project="Alpha")
    with TestClient(create_app(engine=engine)) as client:
        try:
            first = client.post("/api/sync", json=req)
            assert first.is_success and entered.wait(3)
            tid = first.json()["task_id"]
            assert sync_jobs.query(engine, request_id="batch_a")["task_id"] == tid
            twice = client.post("/api/sync", json=req).json()
            assert twice["reused"] and twice["task_id"] == tid
            assert len(calls) == 1
            assert not client.post("/api/sync", json=dict(req, project="Beta")).is_success
            assert not client.post("/api/sync", json={"background": "auto"}).is_success
        finally:
            release.set()
        result = _wait(engine, tid)
        assert result["task"]["status"] == "done" and result["task"]["meta"]["searchable_count"] == 1
        assert result["task"]["meta"]["completed_count"] == 1
        assert sync_jobs.recent(engine)[0]["task_id"] == tid
        assert sync_jobs.submit(engine, source="mcp", **req)["reused"]
        assert len(calls) == 1
        assert "theory" in sync_jobs.submit(engine, source="mcp", kb="theory", background=False)


def test_death_before_auto_inventory_cannot_expand_retry(library):
    engine = library
    tid, new = sync_jobs.reserve(engine, source="mcp", defer_inventory=True, request_id="before_scan")
    assert new
    with sync_jobs._db(engine, write=True) as db:
        db.execute("UPDATE jobs SET claimed=1 WHERE id=?", (tid,))
    late = engine.config.theory_dir / "late.txt"
    late.write_text("应保留，不得通过重试纳入", "utf8")
    assert not sync_jobs.query(engine, task_id=tid)["task"]["meta"]["retryable"]
    assert not sync_jobs.recent(engine)[0]["meta"]["retryable"]
    with pytest.raises(InputProblem, match="清单"):
        sync_jobs.reserve(engine, source="mcp", retry_task_id=tid)
    assert not engine.theory_store.list_documents()


async def run_stdio(cfg, locked):
    env = local_spec(cfg, "read")["env"]
    if locked:
        env["PAPER_RAG_LOCKED_PROJECT"] = "Alpha"
    params = StdioServerParameters(
        command=sys.executable,
        cwd=str(cfg.parent),
        args=["-IB", "-X", "utf8", "-m", "paper_rag.mcp_server"],
        env={**env, "PYTHONUTF8": "1"},
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        names = {t.name for t in (await client.list_tools()).tools}
        assert not ({"sync_knowledge_base", "save_research_entry"} & names)

        async def call(name, **args):
            reply = await client.call_tool(name, args)
            text = reply.content[0].text
            assert not (locked and "不可见项目" in text)
            assert not reply.is_error, text
            return json.loads(text)

        bad = await client.call_tool("list_primary_sources", {"projct": "Alpha"})
        assert bad.is_error and "project" in bad.content[0].text and "不可见项目" not in str(bad)
        denied = await client.call_tool("sync_knowledge_base", {"kb": "primary"})
        assert denied.is_error and "未写入" in denied.content[0].text
        if not locked:
            data = await call("verify_quotes", quotes=["字句"])
            assert data["recovery"]["code"] == "choose_project"
            ex = data["recovery"]["example"]
            assert ex["tool"] in names and (await call(ex["tool"], **ex["arguments"]))["projects"]
        if locked:
            bad_project = await call("list_primary_sources", project="Beta")
            assert bad_project["recovery"]["code"] == "check_access"
        empty = await call("list_primary_sources", project="Alpha", sub_kb="范文")
        assert empty["empty_reason"] == "no_directory" and not empty["documents"]
        ex = empty["recovery"]["example"]
        assert ex["tool"] in names and (await call(ex["tool"], **ex["arguments"]))["total_count"] == 1
        args = dict(project="Alpha", mode="literal", query="字句")
        hits = await call("search_primary", **args)
        assert hits["total"] == 2
        view = await call("search_primary", **args, literal_view="sources", max_bytes=2048)
        assert (view["total"], view["files"], view["sources"], view["position_count"]) == (2, 2, 1, 2)
        assert len(view["hits"]) == view["delivered_count"]
        key = view["hits"][0]["literal_source"]
        detail = await call("search_primary", **args, literal_source=key)
        assert detail["total"] == detail["scanned"] == 1
        assert detail["hits"][0]["relative_path"] == view["hits"][0]["relative_path"]
        invalid = await call("search_primary", **dict(args, query="另一问"), literal_source=key)
        assert not invalid["ok"] and not invalid.get("hits")
        wrong = await call("search_primary", **args, literal_view="sources", sub_kb="范文")
        assert wrong["empty_reason"] == "no_directory" and wrong["scanned"] == 0
        bad_cursor = await call("search_primary", **args, cursor="bad")
        assert bad_cursor["recovery"]["code"] == "restart_page", bad_cursor
        issue = await call("search_primary", **args, max_bytes=10)
        assert issue.get("recovery", {}).get("code") == "adjust_budget", issue
        assert (await call("search_primary", **args, max_bytes=4096))["total"] == 2
        checked = await call(
            "verify_quotes",
            project="Alpha",
            quotes=[dict(quote="合成字句。", relative_path=h["relative_path"]) for h in hits["hits"]],
        )
        assert checked["verified"] == 1 and checked["text_matches"] == 2
        assert sum(row["evidence_status"] == "working_draft" for row in checked["results"]) == 1


@pytest.mark.parametrize("locked", [True, False])
def test_recovery_suggestions_work_over_stdio(tmp_path, locked):
    cfg = _write_test_config(tmp_path)
    with closing(make_engine(cfg)) as engine:
        (engine.config.theory_dir / "范文").mkdir()
        (engine.config.theory_dir / "范文/a.txt").write_text("独立合成题。", "utf8")
        p = engine.config.primary_dir
        for name in ("Alpha/05_阶段学术成果", "Alpha/03_政策与档案", "Beta/不可见项目"):
            (p / name).mkdir(parents=True)
            (p / name / "a.txt").write_text("合成字句。", "utf8")
        assert not engine.sync_primary().errors and not engine.sync_theory().errors
    asyncio.run(asyncio.wait_for(run_stdio(cfg, locked), timeout=45))


def test_legacy_studio_without_role_verification_never_proves_an_author_draft(monkeypatch):
    import httpx

    def dispatch(self, url, json):
        return httpx.Response(
            200,
            headers={"X-PaperRAG-Research": "draft-filter"},
            json={
                "verified": 1,
                "results": [{"status": "exact_match", "verified": True, "source_notice": "作者旧稿"}],
            },
        )

    monkeypatch.setattr(httpx.Client, "post", dispatch)
    server = tools.remote("Alpha", 8765, True)
    fn = server._tool_manager.get_tool("verify_quotes").fn
    result = json.loads(fn(quotes=[{"quote": "合成句子", "relative_path": "demo.txt"}]))
    assert result["ok"] is False and "重新核引" in result["error"]
    assert "verified" not in result


def test_old_bridge_cannot_silently_expand_another_source(monkeypatch):
    import httpx

    def dispatch(self, url, json):
        return httpx.Response(
            200,
            headers={"X-PaperRAG-Research": "draft-filter"},
            json={"total": 1, "hits": [{"text": "仅允许在原来的逐项查找中出现"}]},
        )

    monkeypatch.setattr(httpx.Client, "post", dispatch)
    server = tools.remote("Alpha", 8765, True)
    for name in ("search_theory", "search_primary"):
        fn = server._tool_manager.get_tool(name).fn
        args = dict(query="合成字句", mode="literal")
        assert len(json.loads(fn(**args))["hits"]) == 1
        for specific in (dict(literal_view="sources"), dict(literal_source="a" * 24 + "." + "b" * 24)):
            blocked = json.loads(fn(**args, **specific))
            assert blocked["ok"] is False and "按篇" in blocked["error"]
            assert "hits" not in blocked
