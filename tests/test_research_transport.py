"""Actual stdio subprocess and loopback Studio. No external model or personal data."""

import asyncio
import json
import socket
import sys
import threading
import time

import httpx
import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from paper_rag import backup
from paper_rag.web_server import create_app
from tests.test_review_core import review as review
from tests.test_review_core import write


def test_native_stdio_and_revocation(review):
    engine = review.engine
    write(review, "受访者：共同询价，仍需补证。", "同名.txt")
    write(review, "受访者：绝不交付乙项目。", "同名.txt", "乙")
    assert not engine.sync_primary().errors
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        app = create_app(engine=engine)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs=dict(sockets=[sock]), daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(0.025)
            assert server.started
            asyncio.run(exchange(engine.config, sock.getsockname()[1]))
        finally:
            server.should_exit = True
            thread.join(10)


async def exchange(cfg, port):
    async with httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{port}",
        trust_env=False,
        headers={"X-PaperRAG-Library": backup.workspace(cfg)},
    ) as http:
        scope = dict(project="甲")

        async def post(name, **kw):
            r = await http.post("/api/evidence/" + name, json=scope | kw)
            assert r.is_success, r.text[:300]
            return r.json()

        scope.update({k: v for k, v in (await post("open")).items() if k in ("space_id", "generation")})
        book = (await post("research/create", title="检验论点"))["id"]
        prep = await post("prepare", kb="primary", source_project="甲", rel_path="同名.txt",
                          edition="original", hint="共同询价")
        begin = prep["text"].index("共同询价")
        eid = (await post("items", ticket=prep["ticket"], start=begin, stop=begin + 4,
                          exact="共同询价", memo="只保存在工作台的研究者备忘"))["id"]
        for studio in [False, True]:
            args = ["-I", "-m", "paper_rag.mcp_server", "--project", "甲"]
            if studio:
                args += ["--studio-port", str(port)]
            params = StdioServerParameters(
                command=sys.executable,
                args=args,
                env={
                    "HF_HUB_OFFLINE": "1",
                    "PAPER_RAG_CONFIG": str(cfg.config_path),
                    "PYTHONUTF8": "1",
                },
            )
            async with (
                stdio_client(params) as (read, write_stream),
                ClientSession(read, write_stream) as session,
            ):
                await session.initialize()
                listing = {t.name: t for t in (await session.list_tools()).tools}
                assert "sync_knowledge_base" not in listing
                assert (
                    "verify_quotes" in listing
                    and "queries" in listing["search_primary"].input_schema["properties"]
                )

                async def call(name, **body):
                    r = await session.call_tool(name, body)
                    assert not r.is_error, r.content
                    return json.loads(r.content[0].text)

                if studio:
                    c = await call("get_research_brief")
                    await post(
                        "research/grant",
                        connection=c["connection"],
                        confirmed=True,
                        book=book,
                        submit=True,
                        evidence="quotes",
                    )
                    assert (await call("get_research_brief"))["notebook"]["id"] == book
                page = await call("get_research_brief", view="evidence")
                assert page["evidence"][0]["id"] == eid and "共同询价" in str(page)
                assert "只保存在工作台" not in str(page)
                if not studio:
                    proposed = await call("save_research_entry", kind="batch", request_id="group1",
                                          notebook_id=book, data={"entries":[
                        dict(key="a", kind="paraphrase", data=dict(title="询价主体",
                             statement="共同决定。", evidence=[dict(id=eid, role="支持")],
                             note_id="9", paragraph="2", excerpt="仅共同询价。"))
                    ]})
                    assert proposed["added"] == 1
                    await post("research/decision", book=book, entry_id=proposed["entries"][0]["id"],
                               decision="accepted", confirmed=True, request_id="decide1",
                               edits=dict(statement="仅有共同询价记录。", roles=["限定"]))
                else:
                    assert page["evidence"][0]["paper_uses"][0]["role"] == "限定"
                    items = (await call("get_research_brief"))["entries"]
                    used = next(e for e in items if e["kind"] == "paraphrase")
                    assert used["statement"] == "仅有共同询价记录。" and used["evidence_ids"] == [eid]
                info = await call("list_primary_projects")
                assert info["projects"] == ["甲"]
                exact = await call("search_primary", query="共同询价", mode="literal")
                assert exact["mode"] == "literal" and exact["total"] == exact["files"] == 1
                assert exact["hits"][0]["text"] == "共同询价" and "绝不交付" not in str(exact)
                assert ("delivery_id" in exact) == studio
                hits = await call("search_primary", query="共同询价", mode="keyword", rerank=False)
                assert hits["hits"] and "绝不交付" not in str(hits)
                if studio:
                    res = await call(
                        "save_research_entry",
                        request_id="checkpoint1",
                        kind="checkpoint",
                        data=dict(title="测试交接", statement="权力变化尚待核实"),
                    )
                    assert res["submitted_as"] == "ai_proposed"
                    await post("research/revoke")
                    assert not (await call("kb_status"))["authorized"]
                else:
                    assert "save_research_entry" in listing
                    assert "get_research_brief" in listing
                    assert "audit_manuscript_citations" in listing
                    assert "add_kb_gap" in listing and "update_kb_gap" in listing
                    res = await call(
                        "save_research_entry",
                        request_id="local_cp1",
                        kind="checkpoint",
                        data=dict(title="本地直连交接", statement="直连模式同样仅提交候选"),
                    )
                    assert res["submitted_as"] == "ai_proposed" and res["notebook_id"]
                    brief = await call("get_research_brief", notebook_id=res["notebook_id"])
                    assert any(e["title"] == "本地直连交接" for e in brief["entries"])
