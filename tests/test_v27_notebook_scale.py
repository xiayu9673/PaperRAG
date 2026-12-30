"""Bound the work per notebook request without caching a grant or a judgement."""

from copy import deepcopy

import pytest

from paper_rag.evidence_resolver import Source
from paper_rag.feedback import InputProblem
from paper_rag.research import ledger, reading
from paper_rag.research.catalog import Scope
from paper_rag.research.portal import Session
from paper_rag.research.tools import _local_notebook
from paper_rag.research.verification import verify
from tests.test_research_scope import scoped as scoped
from tests.test_review_core import review as review


@pytest.fixture
def book(scoped):
    return _local_notebook(scoped, auto_create_title="Reading", works=["A", "B"])[0]


def quotations(book, files):
    scope = book.scope
    for name, lines in files.items():
        (scope.roots["theory"] / name).write_text(" ".join(lines), encoding="utf8")
    assert not scope.engine.sync_theory().errors
    refs = []
    for path, lines in files.items():
        queries = [
            dict(kb="theory", edition="original", relative_path=path, quote=text) for text in lines
        ]
        hits = []
        for start in range(0, len(queries), 50):
            page = verify(scope.catalog("theory"), queries[start:start + 50], max_bytes=60000)
            hits.extend(page["results"])
        for query, hit in zip(queries, hits, strict=True):
            assert hit["verified"]
            refs.append(dict(query, proof=hit["proof"], revision=hit["revision"]))
    return refs


def propose(book, name, refs, *, replaces=None):
    data = dict(title=name, statement="附录仍须单独核对。" * 75, references=refs, work="A")
    return book.propose("claim", data, name, supersedes=replaces)["id"]


def decide(book, uid, key, action="accepted", previous="", **edits):
    return book.decide(dict(
        entry_id=uid, request_id=key, decision=action, previous=previous, edits=edits,
        reason="private judgement", confirmed=True,
    ))["id"]


def test_detail_is_local_and_pages_share_only_request_local_reads(book, monkeypatch):
    a, b, c = quotations(book, {
        "a.txt": ["北区第一组。", "北区第二组。"],
        "b.txt": ["南区第一组。"],
    })
    for n in range(5):
        propose(book, f"r{n}", [a, b, dict(a, role="限定")])
    uid = propose(book, "single", [c])
    call = Session(book, write=False, report=None, evidence="quotes")
    opened = []
    original = Source.__init__

    def observe(self, *args, **kwargs):
        original(self, *args, **kwargs)
        opened.append(self.rel)

    monkeypatch.setattr(Source, "__init__", observe)

    def read(**args):
        page = call("get_research_brief", dict(max_bytes=1400, **args))
        assert reading.size(page) <= 1400
        return page

    assert read(view="detail")["parts"] and not opened
    one = read(view="detail", entry_id=uid)
    assert opened == ["b.txt"] and one["next_cursor"]
    read(view="detail", entry_id=uid, cursor=one["next_cursor"])
    assert opened == ["b.txt"] * 2
    opened.clear()
    first = read()
    assert first["total"] == 6 and first["states"] == {"ai_proposed": 6}
    assert sorted(opened) == ["a.txt", "b.txt"]
    second = read(cursor=first["next_cursor"])
    assert second["offset"] == len(first["entries"]) and len(opened) == 4

    # An off-page replacement must invalidate the whole-book cursor while
    # leaving the unaffected entry available for targeted reading.
    (book.scope.roots["theory"] / "a.txt").write_text("新版本。", encoding="utf8")
    with pytest.raises(InputProblem):
        read(cursor=first["next_cursor"])
    assert read()["states"] == {"ai_proposed": 1, "needs_recheck": 5}
    assert read(view="detail", entry_id=uid)["state"] == "ai_proposed"


def test_sibling_acceptance_withdrawal_and_history_match_full_projection(book):
    ref, = quotations(book, {"item.txt": ["记录修订后保留附件。"]})
    first = propose(book, "first", [ref])
    decide(book, first, "approve")
    left = propose(book, "left", [ref], replaces=first)
    right = propose(book, "right", [ref], replaces=first)
    approved = decide(book, left, "left_yes", statement="本次修订仅保留甲附件。")
    with pytest.raises(InputProblem):
        decide(book, right, "right_yes")
    assert not book.detail(first)["entries"]
    withdrawn = decide(book, left, "cancel", "withdrawn", approved)
    assert book.detail(first)["entries"][0]["state"] == "accepted"
    assert not book.detail(left)["entries"]
    decide(book, right, "right_yes", statement="本次修订还包括乙附件。")
    with pytest.raises(InputProblem):
        decide(book, left, "retry", previous=withdrawn)
    new = propose(book, "third", [ref], replaces=right)
    decide(book, new, "final")
    for include in (True, False):
        rows = book.brief(include)["entries"]
        for uid in (first, left, right, new):
            detail = book.detail(uid, include)["entries"]
            assert detail == [x for x in rows if x["id"] == uid]
            assert "private judgement" not in str(detail)
    full = ledger.current(book.db, book.sid, book.book)
    assert full[left]["history"][-1]["id"] == withdrawn
    assert full[left]["statement"] == "本次修订仅保留甲附件。"
    assert full[first]["replaced_by"] == right and full[right]["replaced_by"] == new


def test_cross_batch_uses_are_all_checked_and_keep_their_original_order(book, monkeypatch):
    refs = quotations(book, {"series.txt": [f"第{i}张回单。" for i in range(55)]})
    expected = []
    for i in range(0, len(refs), 15):
        items = refs[i:i + 15] + [dict(refs[0], role="反例")]
        propose(book, f"group{i}", items)
        expected.insert(0, items)
    original = ledger.verify
    sizes = []

    def count(cat, batch, **kwargs):
        sizes.append(len(batch))
        return original(cat, batch, **kwargs)

    monkeypatch.setattr(ledger, "verify", count)
    records = book.brief()["entries"]
    assert sizes == [50, 5]
    assert [entry["references"] for entry in records] == expected
    assert not any(row["issues"] for row in records)


def test_recent_delivery_hints_are_bounded_but_counts_include_the_whole_notebook(book):
    receipts = [
        book.delivered("read_document_excerpt", {"parts": [dict(text="sample", offset=n)]})
        for n in range(11)
    ]
    used = [receipts[1], receipts[-1]]
    for i in range(2):
        data = dict(title="待核", statement="同一批只算一次。", deliveries=used)
        book.propose("checkpoint", data, f"receipt{i}")
    brief = book.brief()
    assert (brief["delivery_count"], brief["remaining_count"], brief["received_count"]) == (11, 9, 2)
    assert [row["id"] for row in brief["last_read"]] == receipts[9:3:-1]


def test_invalid_reference_or_partial_batch_never_lends_a_proof(book, monkeypatch):
    refs = quotations(book, {"logs.txt": [f"第{i}号附单。" for i in range(8)]})
    original = ledger.verify
    truncated = []

    def small_page(cat, queries, **kwargs):
        data = original(cat, queries, max_bytes=1024)
        if data["next_cursor"]:
            truncated.append(len(data["results"]))
        return data

    monkeypatch.setattr(ledger, "verify", small_page)
    batch = refs + [
        dict(refs[0], proof="0" * 64),
        dict(refs[1], quote=" "),
        dict(refs[2], speaker_hint="错人"),
        dict(refs[0], role="反例"),
        dict(refs[0], selection=dict(unit=0, start=3, stop=3 + len(refs[0]["quote"]))),
    ]
    data = {"references": batch}
    before = deepcopy(data)
    assert ledger.recheck(book.scope, data, saved=True, book=book) == [
        {"number": 9, "reason": "stale"},
        {"number": 10, "reason": "unavailable"},
        {"number": 11, "reason": "unknown_speaker"},
        {"number": 13, "reason": "location_mismatch"},
    ]
    assert data == before and truncated


def test_repeated_selection_keeps_distinct_roles_and_selection_pins(book, monkeypatch):
    ref, = quotations(book, {"box.txt": ["核查外箱标签。"]})
    uid = propose(book, "pin", [ref])
    decide(book, uid, "use")
    item = book.detail(uid)["entries"][0]["references"][0]
    selected = dict(evidence_id=item["linked_id"], selection_key=item["selection_key"])
    payload = dict(references=[
        dict(selected, role="反例"),
        dict(selected, role="支持"),
        dict(selected, selection_key="0" * 64, role="限定"),
        dict(item, selection_key="0" * 64),
        item,
    ])
    resolves = []
    original = ledger.collab.resolve_existing

    def watch(*args):
        resolves.append(args[-1]["selection_key"])
        return original(*args)

    monkeypatch.setattr(ledger.collab, "resolve_existing", watch)
    assert ledger.recheck(book.scope, payload, saved=True, book=book) == [
        dict(number=3, reason="unavailable"), dict(number=4, reason="unavailable")
    ]
    assert resolves == [selected["selection_key"], "0" * 64]
    a, b, bad = payload["references"][:3]
    assert (a["role"], b["role"]) == ("反例", "支持")
    assert a["quote"] == b["quote"] == ref["quote"] and "quote" not in bad


@pytest.mark.parametrize("change", ["replace", "withdraw", "revoke"])
def test_change_during_request_aborts_the_projection(book, monkeypatch, change):
    ref, = quotations(book, {"copy.txt": ["编号另列。"]})
    uid = propose(book, "y", [ref])
    previous = decide(book, uid, "yes")
    original = ledger.verify

    def mutate(*args, **kwargs):
        page = original(*args, **kwargs)
        if change == "replace":
            (book.scope.roots["theory"] / "copy.txt").write_text("更正。", encoding="utf8")
        elif change == "withdraw":
            decide(book, uid, "no", "withdrawn", previous)
        else:
            book.scope.closed = True
        return page

    with monkeypatch.context() as patch:
        patch.setattr(ledger, "verify", mutate)
        with pytest.raises(InputProblem):
            book.detail(uid)
    if change == "replace":
        assert book.detail(uid)["entries"][0]["state"] == "needs_recheck"
    elif change == "withdraw":
        assert not book.detail(uid)["entries"]
    else:
        with pytest.raises(InputProblem):
            book.detail(uid)


def test_focus_uses_space_and_book_even_if_the_id_is_known(book):
    uid = book.propose("checkpoint", dict(title="工作", statement="内部草稿"), "origin")["id"]
    scope = book.scope
    other = Scope(scope.engine, scope.core, scope.index, "乙")
    second, _ = _local_notebook(other, auto_create_title="Reading")
    assert not second.detail(uid, True)["entries"]
    with pytest.raises(InputProblem):
        ledger.Notebook(other, book.identity, book.book)
    with pytest.raises(InputProblem):
        ledger.Notebook(scope, book.identity, second.book)


@pytest.mark.parametrize("change", ["delete", "edit", "narrow"])
def test_shared_note_compression_and_changed_grant_invalidate_both_cursors(book, change):
    from paper_rag.research import paper_links

    ref, = quotations(book, {"guide.txt": ["最终仅保留第一组。"]})
    ids = []
    book.propose("checkpoint", dict(title="早期记录", statement="后续待核。" * 20), "pending")
    summary = "只适用于已登记的班组。" * 88
    condition = "若找到登记表原件，应重新核对。" * 25
    for n in range(2):
        entry = propose(book, f"new{n}", [ref])
        decision = decide(book, entry, f"accept{n}")
        body = dict(
            entry_id=entry, decision_id=decision, confirmed=True,
            summary=summary, condition=condition,
        )
        ids.append(paper_links.edit_note(book, body)["id"])
    paper_links.grant(book, ids)
    call = Session(book, write=False, report=None)
    detail = dict(view="detail", entry_id=entry)

    def read(**args):
        value = call("get_research_brief", {"max_bytes": 1024, **args})
        assert reading.size(value) <= args.get("max_bytes", 1024)
        return value

    for budget in (1024, 1400, 8192):
        short = read(max_bytes=budget)
        if budget == 8192:
            assert short["entries"][0]["shared_decision"]["condition"] == condition
            continue
        row = short["entries"][0]
        assert row["shared_decision_omitted"] and row["detail_required"]
        assert "statement" not in row and "detail" in short["next_action"]
    before = read()["next_cursor"], read(**detail)["next_cursor"]
    assert all(before)
    if change == "narrow":
        revised, _ = _local_notebook(book.scope, book.book)
        paper_links.grant(revised, ids[-1:])
        call = Session(revised, write=False, report=None)
        assert read(max_bytes=60000)["entries"][0]["shared_decision"]["summary"] == summary
    else:
        paper_links.edit_note(book, dict(
            body, previous=ids[-1], remove=change == "delete", summary="更新后只核对第一组。",
        ))
        wide = read(max_bytes=60000)["entries"]
        assert "shared_decision" not in wide[0] and "shared_decision" in wide[1]
    for query, cursor in zip(({}, detail), before, strict=True):
        with pytest.raises(InputProblem):
            read(**query, cursor=cursor)
    local, _ = _local_notebook(book.scope, book.book)
    call = Session(local, write=False, report=None)
    assert "shared_decision" not in str(read(max_bytes=60000))


def test_default_byte_budget_does_not_hide_a_long_shared_condition(book):
    from paper_rag.research import paper_links

    ref, = quotations(book, {"notes.txt": ["仅核对第一批。"]})
    payload = dict(title="初稿", statement="已核对。", scope_limit="限" * 800, references=[ref])
    entry = book.propose("fact", payload, "initial")["id"]
    decision = decide(book, entry, "yes")
    note = paper_links.edit_note(book, dict(
        entry_id=entry, decision_id=decision, confirmed=True,
        summary="说" * 1200, condition="若" * 600,
    ))["id"]
    paper_links.grant(book, [note])
    call = Session(book, write=False, report=None)
    brief = call("get_research_brief", {})
    row, = brief["entries"]
    assert reading.size(brief) <= 8192
    assert row["detail_required"] and row["shared_decision_omitted"]
    assert row["scope_limit"] == payload["scope_limit"] and "statement" not in row
    assert "detail" in brief["next_action"]
