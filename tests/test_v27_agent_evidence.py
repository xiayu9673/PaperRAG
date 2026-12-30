"""Two permissions, two assistants, independent books, synthetic excerpts only."""
import base64
import json

import pytest

from paper_rag import mcp_server
from tests.test_backup import library as library
from tests.test_evidence_workbench import Studio
from tests.test_research_notebook import connection


def scenario(library):
    engine, client, _ = library
    quote = "本组仅试行一次。"
    path = engine.config.primary_dir / "Alpha" / "甲地匿名资料.md"
    path.write_text("活动记录。"+quote, encoding="utf8")
    assert not engine.sync_primary().errors
    studio = Studio(client, engine.config)
    key = studio.save(path.name, quote, edition="original", memo="私人备忘甲")
    return studio, key, quote, path


def candidate(key, title="试行", role="支持"):
    return dict(title=title, statement="一个小组试过。", excerpt="一组试过。",
                paragraph="1", note_id="3", evidence=[dict(id=key, role=role)])


def test_direct_read_before_any_book_is_read_only(library, monkeypatch):
    engine, _, _ = library
    studio, uid, quote, _ = scenario(library)
    monkeypatch.setattr(mcp_server, "_engine", engine)
    monkeypatch.setattr(mcp_server, "_review_bundle", None)
    monkeypatch.setenv("PAPER_RAG_MCP_READ_ONLY", "1")
    try:
        for project in ("Alpha", None):
            tools = {t.name:t.fn for t in mcp_server.create_server(project)._tool_manager.list_tools()}
            assert "save_research_entry" not in tools
            args = {} if project else dict(project="Alpha")
            result = json.loads(tools["get_research_brief"](**args, view="evidence"))
            assert result["evidence"][0]["id"] == uid and quote in str(result)
            assert "私人备忘甲" not in str(result)
        assert not studio.call("research/open")["books"]
    finally:
        if mcp_server._review_bundle is not None:
            mcp_server._review_bundle[2].close()


def test_project_links_and_idempotent_batch(library):
    _, client, _ = library
    studio, uid, quote, path = scenario(library)
    book = studio.call("research/create", title="甲稿")["id"]
    second = studio.call("research/create", title="另一稿")["id"]
    denied = connection(client, studio, book)
    assert "evidence" not in denied("get_research_brief", view="evidence")
    read = connection(client, studio, book, evidence="sources")
    result = read("get_research_brief", view="evidence")
    assert result["evidence"][0]["id"] == uid
    assert all(s not in str(result) for s in (quote, path.name, "私人备忘甲"))
    offer = dict(kind="paraphrase", data=candidate(uid), request_id="a1")
    assert not read("save_research_entry", **offer)["ok"]
    author = connection(client, studio, book, evidence="quotes")
    result = author("get_research_brief", view="evidence")
    assert quote in str(result) and "私人备忘甲" not in str(result)
    batch = dict(kind="batch", request_id="run_1", data={"entries":[
        dict(key="para", kind="paraphrase", data=candidate(uid)),
        dict(key="missing", kind="counter", data=candidate("f"*32)),
    ]})
    first = author("save_research_entry", **batch)
    assert (first["added"], first["failed"]) == (1, 1)
    assert author("save_research_entry", **batch)["reused"] == 1
    batch["data"]["entries"] = [dict(key="missing", kind="counter", data=candidate(uid,"反例","反例"))]
    repaired = author("save_research_entry", **batch)
    assert (repaired["added"], repaired["failed"]) == (1, 0)
    item = first["entries"][0]["id"]
    assert not studio.call("query")["items"][0].get("paper_uses")
    assert not studio.request("research/decision", book=second, entry_id=item, decision="accepted",
                              request_id="bad", confirmed=True).is_success
    studio.call("research/decision", book=book, entry_id=item, decision="accepted", request_id="a2",
                confirmed=True, edits=dict(roles=["限定"], statement="仅一次。"))
    studio.call("research/decision", book=book, entry_id=repaired["entries"][0]["id"],
                decision="rejected", confirmed=True, request_id="a3")
    uses = studio.call("query")["items"][0]["paper_uses"]
    assert len(uses) == 1 and uses[0]["role"] == "限定"
    new = connection(client, studio, book, evidence="quotes", readonly=True)
    assert author("get_research_brief")["authorized"] is False
    entry, = new("get_research_brief")["entries"]
    assert entry["statement"] == "仅一次。" and entry["evidence_ids"] == [uid]
    assert new("get_research_brief",view="evidence")["evidence"][0]["paper_uses"] == [
        dict(entry=item, role="限定")
    ]
    other = connection(client, studio, second, evidence="quotes", readonly=True)
    assert not other("get_research_brief",view="evidence")["evidence"][0]["paper_uses"]
    assert not other("get_research_brief")["entries"]
    assert not other("save_research_entry",**offer).get("id")
    studio.call("research/revoke")
    assert not other("get_research_brief", view="evidence")["authorized"]


def test_cached_audit_does_not_outlive_its_verified_source(library):
    _, client, _ = library
    studio, uid, _, path = scenario(library)
    book = studio.call("research/create", title="改稿")["id"]
    eid = studio.call("research/propose", book=book, kind="paraphrase", data=candidate(uid),
                      request_id="p1")["id"]
    studio.call("research/decision", book=book, entry_id=eid, decision="accepted",
                confirmed=True, request_id="accept")
    md = "一组试过。[^3]\n\n[^3]: 访谈记录。"
    report = studio.call("research/audit", book=book, document=dict(
        suffix=".md", data=base64.b64encode(md.encode()).decode()))
    call = connection(client, studio, book, manuscript=report["version"])
    def audit():
        return call("audit_manuscript_citations", version=report["version"], section="bindings")
    assert audit()["bindings"][0]["available"] == [1]
    path.write_text("已经换件。", encoding="utf8")
    assert "bindings" not in audit()


def test_paged_evidence_binds_cursor_to_snapshot_and_book(library):
    engine, client, _ = library
    studio = Studio(client, engine.config)
    root = engine.config.theory_dir
    path = root / "多项记录.md"
    parts = [f"第{n:03}项原句。" for n in range(52)]
    path.write_text("".join(parts), encoding="utf8")
    assert not engine.sync_theory().errors
    for text in parts[:51]:
        studio.save(path.name, text, kb="theory")
    a = studio.call("research/create", title="甲")["id"]
    b = studio.call("research/create", title="乙")["id"]
    first = studio.call("research/brief", book=a)
    cursor = first["evidence_cursor"]
    assert len(first["evidence"]) == 50 and first["evidence_total"] == 51
    assert not studio.request("research/evidence-page", book=b, cursor=cursor).is_success
    last = studio.call("research/evidence-page", book=a, cursor=cursor)
    assert not last["next_cursor"] and len(last["evidence"]) == 1
    assert {r["quote"] for r in first["evidence"] + last["evidence"]} == set(parts[:51])
    reader = connection(client, studio, a, evidence="sources", readonly=True)
    page = reader("get_research_brief", view="evidence", max_bytes=1500)
    assert page["next_cursor"] and "原句。" not in str(page)
    studio.save(path.name, parts[-1], kb="theory")
    assert not studio.request("research/evidence-page", book=a, cursor=cursor).is_success
    assert not reader("get_research_brief", view="evidence", cursor=page["next_cursor"]).get("evidence")
