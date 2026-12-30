"""Fictitious sources through Studio, author decisions and a fresh read-only connection."""

import base64

from tests.test_backup import library as library
from tests.test_evidence_workbench import scan_quote
from tests.test_research_notebook import connection
from tests.test_v27_import_flow import COMMIT, QUOTE, SOURCE, claim, preview, selection, setup_book


def document(text):
    return dict(suffix=".md", data=base64.b64encode(text.encode()).decode("ascii"))


def entry(studio, book):
    row, = studio.call("research/brief", book=book)["entries"]
    return row


def imported(studio, book, row):
    staged = preview(studio, book, row)
    assert studio.call(COMMIT, book=book, **selection(staged))["added"] == 1
    return entry(studio, book)["id"]


def propose(studio, book, key, *roles, kind="paraphrase", title="原始标题"):
    data = dict(title=title, statement="原始建议", evidence=[dict(id=key, role=r) for r in roles])
    return studio.call("research/propose", book=book, kind=kind, request_id="idea", data=data)["id"]


def decide(studio, book, uid, request="d1", decision="accepted", previous="", **edits):
    return studio.call(
        "research/decision", book=book, entry_id=uid, request_id=request, confirmed=True,
        decision=decision, previous=previous, edits=edits,
    )["id"]


def shared_section(studio, book, section):
    report = studio.call("research/audit", book=book, work="甲稿", document=document("匿名转述。"))
    reader = connection(studio.client, studio, book, readonly=True, manuscript=report["version"])
    assert reader("get_research_brief")["entries"] == []
    remote = reader("audit_manuscript_citations", version=report["version"], section=section)
    assert section in remote, remote
    return remote


def test_unreviewed_import_is_private_in_shared_bindings(library):
    studio, book = setup_book(library)
    title = "内部核对提纲甲"
    uid = imported(studio, book, dict(claim(), title=title))
    assert entry(studio, book)["decision"] == "ai_proposed"
    shared = shared_section(studio, book, "bindings")
    assert title not in str(shared) and uid not in str(shared)


def test_changed_source_does_not_disclose_identity_rule_in_shared_affected(library):
    engine, _, _ = library
    studio, book = setup_book(library)
    key = studio.save(SOURCE["relative_path"], QUOTE, edition="original")
    title = "内部代号甲对应虚构访谈员乙"
    uid = propose(studio, book, key, "支持", kind="entity_rule", title=title)
    decide(studio, book, uid)
    path = engine.config.primary_dir / "Alpha" / SOURCE["relative_path"]
    path.write_text("另一份纪要。", encoding="utf8")
    assert not engine.sync_primary().errors
    assert entry(studio, book)["state"] == "needs_recheck"
    shared = shared_section(studio, book, "affected")
    assert title not in str(shared) and uid not in str(shared)


def test_source_only_handover_hides_imported_personal_filename(library):
    engine, client, _ = library
    studio, book = setup_book(library)
    path = engine.config.primary_dir / "Alpha" / "虚构访谈员乙的记录.md"
    quote = "到场的是第一组。"
    path.write_text("# 记录\n\n" + quote, encoding="utf8")
    assert not engine.sync_primary().errors
    draft = dict(claim(), locators=[dict(SOURCE, relative_path=path.name, quote=quote, role="限定")])
    uid = imported(studio, book, draft)
    decide(studio, book, uid)
    assert entry(studio, book)["references"][0]["relative_path"] == path.name
    reader = connection(client, studio, book, readonly=True, evidence="sources")
    brief, page = reader("get_research_brief"), reader("get_research_brief", view="evidence")
    assert brief["entries"][0]["decision"] == "accepted"
    assert page["evidence"][0]["roles"] == ["限定"]
    for result in (brief, page):
        assert path.stem not in str(result) and quote not in str(result)


def test_second_acceptance_preserves_original_proposal_and_roles(library):
    studio, book = setup_book(library)
    key = studio.save(SOURCE["relative_path"], QUOTE, edition="original")
    uid = propose(studio, book, key, "支持")
    first = decide(studio, book, uid, title="第一轮", statement="第一次修订", roles=["限定"])
    withdrawn = decide(studio, book, uid, "d2", "withdrawn", first)
    assert not studio.call("query")["items"][0].get("paper_uses")
    decide(studio, book, uid, "d3", previous=withdrawn, title="第二轮", statement="第二次修订", roles=["反例"])
    row = entry(studio, book)
    assert row["statement"] == "第二次修订" and row["references"][0]["role"] == "反例"
    assert [x["decision"] for x in row["history"]] == ["accepted", "withdrawn", "accepted"]
    assert row["original"]["title"] == "原始标题"
    assert row["original"]["statement"] == "原始建议" and row["original"]["roles"] == ["支持"]


def test_edit_cannot_duplicate_same_excerpt_and_role(library):
    studio, book = setup_book(library)
    key = studio.save(SOURCE["relative_path"], QUOTE, edition="original")
    uid = propose(studio, book, key, "支持", "反例")
    reply = studio.request(
        "research/decision", book=book, entry_id=uid, request_id="d1", confirmed=True,
        decision="accepted", edits=dict(roles=["限定", "限定"]),
    )
    item, = studio.call("query")["items"]
    if reply.is_success:
        assert [x["role"] for x in item["paper_uses"]] == ["限定"]
    else:
        assert reply.status_code in (400, 409, 422)
        assert not item.get("paper_uses") and not entry(studio, book)["history"]


def test_two_roles_on_one_selection_do_not_make_the_quote_ambiguous(library):
    studio, book = setup_book(library)
    key = studio.save(SOURCE["relative_path"], QUOTE, edition="original")
    uid = propose(studio, book, key, "支持", "限定")
    decide(studio, book, uid)
    item, = studio.call("query")["items"]
    assert sorted(x["role"] for x in item["paper_uses"]) == sorted(["支持", "限定"])
    report = studio.call("research/audit", book=book, document=document(f"原文提到“{QUOTE}”"))
    match, = report["quotes"]
    assert match["in_ledger"] and match["status"] != "ambiguous" and match["source_match"]


def test_repeated_locator_cannot_reimport_a_rejected_candidate(library):
    studio, book = setup_book(library)
    uid = imported(studio, book, claim())
    decide(studio, book, uid, decision="rejected")
    repeated = preview(studio, book, claim(), claim())
    result = studio.call(COMMIT, book=book, **selection(repeated))
    assert result["added"] == 0 and result["reused"] == 1 and result["failed"] == 0
    row = entry(studio, book)
    assert row["id"] == uid and row["decision"] == "rejected"


def test_rebound_scan_does_not_inherit_the_old_paper_use(library):
    _, client, _ = library
    studio, book = setup_book(library)
    key, ref, proof = scan_quote(studio, client)
    uid = propose(studio, book, key, "支持")
    decide(studio, book, uid)
    assert entry(studio, book)["state"] == "accepted"
    api = "/api/file/scan-citation"
    assert client.post(api, json=dict(ref, action="revoke", token=proof["token"])).is_success
    new = client.post(api, json=dict(ref, action="confirm", page=3, quote=proof["quote"])).json()["citations"][0]
    studio.call("recheck", id=key, rev=1, confirmed=True, proof=new["token"])
    assert entry(studio, book)["state"] == "needs_recheck"
    reader = connection(client, studio, book, readonly=True, evidence="quotes")
    evidence, = reader("get_research_brief", view="evidence")["evidence"]
    assert evidence["valid"] and "第 3 页" in evidence["location"]
    assert "支持" not in evidence["roles"]
    assert not any(not x.get("pending") for x in evidence.get("paper_uses", []))


def test_delete_preview_counts_paper_links_and_handover_omits_deleted_id(library):
    _, client, _ = library
    studio, book = setup_book(library)
    uid = imported(studio, book, claim())
    decide(studio, book, uid)
    key = entry(studio, book)["references"][0]["linked_id"]
    impact = studio.call("removal/preview", kind="item", id=key, rev=1)
    assert impact["paper_uses"] == 1
    studio.call("removal/confirm", ticket=impact["ticket"])
    assert studio.call("query")["total"] == 0
    reader = connection(client, studio, book, readonly=True, evidence="quotes")
    row, = reader("get_research_brief")["entries"]
    assert row["id"] == uid and row["decision"] == "accepted"
    assert key not in row.get("evidence_ids", [])


def test_pending_scan_selection_requires_new_review_after_page_change(library):
    _, client, _ = library
    studio, book = setup_book(library)
    key, ref, proof = scan_quote(studio, client)
    uid = propose(studio, book, key, "支持")
    api = "/api/file/scan-citation"
    assert client.post(api, json=dict(ref, action="revoke", token=proof["token"])).is_success
    new = client.post(api, json=dict(ref, action="confirm", page=3, quote=proof["quote"])).json()["citations"][0]
    studio.call("recheck", id=key, rev=1, confirmed=True, proof=new["token"])
    assert entry(studio, book)["state"] == "needs_recheck"
    assert not studio.request("research/decision", book=book, entry_id=uid, confirmed=True,
                              request_id="changed", decision="accepted").is_success
