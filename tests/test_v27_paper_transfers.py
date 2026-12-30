"""Studio manuscript links, selected explanations and restore, using synthetic local data."""

import base64
import hashlib
import json
import secrets
from zipfile import ZipFile

import pytest

from paper_rag.config import load_config
from paper_rag.evidence_store import fingerprint
from tests.test_backup import archive_path, library as library, restore, run
from tests.test_evidence_workbench import Studio
from tests.test_research_notebook import connection
from tests.test_v27_anchors import word_bytes
from tests.test_v27_handoff import paged, recover
from tests.test_v27_link_integrity import document, entry

PREVIEW = "research/paper-preview"
CONFIRM = "research/paper-confirm"
DETACH = "research/paper-detach"
EXPLAIN = "research/explanation"
TABLE = "records/studio/research_annotations"
WORK = "正文"
CLAIM = "东站仅在周六试开过一次。"
NOTE = "东站值班记录及西站回函。"
DRAFT_ONLY = "本段仅留在外部稿件中。"
REASON = "个人决定理由只保存在本机"
MEMO = "内部代号备忘"
SUMMARY = "西站未试开，不能推及全市。"
CONDITION = "如有新增场站记录再复核。"
SOURCES = {"东站.md": "周六开了一次门。", "西站.md": "这边暂时未开放。"}
MANUSCRIPT = document(f"{CLAIM}[^甲]\n{DRAFT_ONLY}\n\n[^甲]: {NOTE}")


def proposal(library, *, work=WORK):
    engine, client, _ = library
    root = engine.config.primary_dir / "Alpha"
    for name, text in SOURCES.items():
        (root / name).write_text(text, encoding="utf8")
    assert not engine.sync_primary().errors
    s = Studio(client, engine.config)
    book = s.call("research/create", title="开放安排", works=[WORK, "简报"])["id"]
    evidence = [
        dict(id=s.save(name, text, edition="original", memo=MEMO), role=role)
        for (name, text), role in zip(SOURCES.items(), ("支持", "反例"), strict=True)
    ]
    data = dict(title="场站开放范围", statement=CLAIM, work=work, evidence=evidence)
    uid = s.call(
        "research/propose", book=book, kind="paraphrase", request_id="offer", data=data
    )["id"]
    return s, book, uid


def decide(s, book, uid, decision="accepted", previous=""):
    return s.call(
        "research/decision",
        book=book,
        entry_id=uid,
        decision=decision,
        previous=previous,
        reason=REASON,
        confirmed=True,
        request_id=decision + previous,
    )["id"]


@pytest.fixture
def accepted(library):
    s, book, uid = proposal(library)
    return s, book, uid, decide(s, book, uid)


def explanation(book, uid, decision, **changes):
    return (
        dict(
            book=book,
            entry_id=uid,
            decision_id=decision,
            confirmed=True,
            summary=SUMMARY,
            condition=CONDITION,
        )
        | changes
    )


def plan(s, book, uid, *, work=WORK, **source):
    args = dict(book=book, work=work, **(source or dict(document=MANUSCRIPT)))
    preview = s.call(PREVIEW, **args)
    assert preview["exportable"] == ("text" in args)
    assert preview["eligible"] == [uid]
    para = next(row for row in preview["paragraphs"] if row["text"] == CLAIM)
    assert para["suggestions"] == [uid]
    (note,) = para["notes"]
    assert note["content"] == NOTE and note["offset"] == len(CLAIM)
    selection = dict(
        entry=uid,
        paragraph=para["paragraph"],
        excerpt=CLAIM,
        numbers=[2, 1],
        note=dict(id=note["id"], kind=note["kind"]),
    )
    return dict(
        args, confirmed=True, preview=preview["preview"], selections=[selection]
    )


def audit(s, book, manuscript=MANUSCRIPT, *, work=WORK, **extras):
    return s.call("research/audit", book=book, document=manuscript, work=work, **extras)


def ticket(s):
    token = secrets.token_hex(32)
    response = s.client.post(
        "/api/evidence/research/bridge",
        json=dict(
            session=token,
            project=s.scope["project"],
            tool="get_research_brief",
            args={},
            readonly=True,
        ),
    )
    assert response.is_success and not response.json()["authorized"]
    return response.json()["connection"]


def denied(s, action, **args):
    response = s.request(action, **args)
    assert response.status_code in (400, 409), response.text[:200]
    assert response.json().get("error") and SUMMARY not in response.text


def test_only_current_author_approval_can_be_linked_and_preview_is_atomic(library):
    s, book, uid = proposal(library)
    args = dict(book=book, work=WORK, document=MANUSCRIPT)
    pending = s.call(PREVIEW, **args)
    assert pending["eligible"] == []
    denied(s, EXPLAIN, **explanation(book, uid, ""))
    first = decide(s, book, uid)
    assert not s.call(PREVIEW, **dict(args, work="简报"))["eligible"]
    before = entry(s, book)
    ready = plan(s, book, uid)
    (valid,) = ready["selections"]
    for changes in [
        dict(confirmed=False),
        dict(preview=pending["preview"]),
        dict(work="简报"),
        dict(document=document("新段落\n" + CLAIM)),
        dict(selections=[]),
    ]:
        denied(s, CONFIRM, **(ready | changes))
    for change in [
        dict(numbers=[3]),
        dict(numbers=[1, 1]),
        dict(numbers=[True]),
        dict(paragraph=True),
        dict(excerpt=DRAFT_ONLY),
        dict(note=dict(kind="footnote", id="乙")),
    ]:
        denied(s, CONFIRM, **dict(ready, selections=[valid, valid | change]))
    assert entry(s, book) == before
    withdrawn = decide(s, book, uid, "withdrawn", first)
    decide(s, book, uid, previous=withdrawn)
    denied(s, CONFIRM, **ready)
    fresh = plan(s, book, uid)
    result = s.call(CONFIRM, **dict(fresh, selections=[valid, valid]))
    (link,) = result["ids"]
    assert "docx" not in result
    assert (
        result["version"]
        == hashlib.sha256(base64.b64decode(MANUSCRIPT["data"])).hexdigest()
    )
    denied(s, CONFIRM, **fresh)
    assert s.call(CONFIRM, **plan(s, book, uid))["ids"] == [link]
    (anchor,) = entry(s, book)["paper_links"]
    assert anchor["current"] and anchor["id"] == link and anchor["numbers"] == [2, 1]
    assert anchor["note_id"] == "甲" and anchor["note_offset"] == len(CLAIM)


@pytest.mark.parametrize("kind", ["footnote", "endnote"])
def test_export_and_reaudit_use_note_content_and_original_evidence_order(
    accepted, kind
):
    s, book, uid, _ = accepted
    draft = dict(text=f"{CLAIM}[^合引]\n{DRAFT_ONLY}", notes={"合引": NOTE}, kind=kind)
    ready = plan(s, book, uid, **draft)
    denied(s, CONFIRM, **dict(ready, notes={"合引": "更改后的注文"}))
    result = s.call(CONFIRM, **ready)
    raw = base64.b64decode(result["docx"])
    assert result["version"] == hashlib.sha256(raw).hexdigest()
    (link,) = result["ids"]
    original = dict(suffix=".docx", data=result["docx"])
    (binding,) = audit(s, book, original)["bindings"]
    assert (
        binding["link_id"] == link
        and binding["status"] == "located"
        and binding["text_match"]
    )
    assert binding["meaning"] == "needs_review" and binding["note_kind"] == kind
    assert binding["source_numbers"] == binding["available"] == [2, 1]
    assert binding["roles"] == ["反例", "支持"]
    marker = "^" if kind == "footnote" else "~"
    notes = {1: "另一处材料", 4: NOTE}
    revised = word_bytes(
        f"导语[{marker}1]",
        f"所有场站已普遍开放。[{marker}4]",
        table=[2],
        definitions=notes if kind == "footnote" else {},
        endnotes=notes if kind == "endnote" else {},
    )
    current = dict(suffix=".docx", data=base64.b64encode(revised).decode("ascii"))
    (moved,) = audit(s, book, current, baseline=original)["bindings"]
    assert moved["paragraph"] == 2 and moved["note_id"] == "4" and moved["table"]
    assert moved["status"] == "review" and not moved["text_match"]
    assert "重新编号" in str(moved["warnings"]) and "扩大" in str(moved["warnings"])
    assert entry(s, book)["paper_links"][0]["version"] == result["version"]
    assert base64.b64decode(original["data"]) == raw


def test_grants_are_scoped_and_detaching_invalidates_live_and_pending_audits(
    accepted, library
):
    s, book, uid, decision = accepted
    engine, client, _ = library
    (engine.config.primary_dir / "Beta").mkdir()
    beta = Studio(client, engine.config, "Beta")
    (link,) = s.call(CONFIRM, **plan(s, book, uid))["ids"]
    ready = plan(s, book, uid)
    note = s.call(EXPLAIN, **explanation(book, uid, decision))["id"]
    report = audit(s, book)
    detach = dict(book=book, entry_id=uid, link_id=link, confirmed=True)
    denied(s, DETACH, **dict(detach, confirmed=False))
    denied(s, DETACH, **dict(detach, link_id=note))
    for other in (s, beta):
        target = other.call("research/create", title="同名稿", works=[WORK])["id"]
        denied(other, CONFIRM, **dict(ready, book=target))
        denied(other, DETACH, **dict(detach, book=target))
        denied(other, EXPLAIN, **explanation(target, uid, decision, previous=note))
        grant = dict(book=target, confirmed=True, connection=ticket(other))
        denied(other, "research/grant", **grant, share_decisions=[note])
        denied(other, "research/grant", **grant, manuscript=report["version"])
        assert not other.call("research/brief", book=target)["entries"]
        assert not audit(other, target)["bindings"]
    denied(beta, "research/brief", book=book)
    denied(
        s,
        "research/grant",
        book=book,
        connection=ticket(beta),
        confirmed=True,
        share_decisions=[note],
    )
    reader = connection(client, s, book, readonly=True, manuscript=report["version"])
    args = dict(version=report["version"], section="bindings")
    shared = reader("audit_manuscript_citations", **args)
    assert shared["bindings"] == report["bindings"]
    assert all(value not in str(shared) for value in (SUMMARY, CONDITION, REASON, MEMO))
    assert s.call(DETACH, **detach)["removed"]
    denied(s, DETACH, **detach)
    assert reader("audit_manuscript_citations", **args)["ok"] is False
    assert reader("get_research_brief")["report_stale"]
    denied(
        s,
        "research/grant",
        connection=ticket(s),
        book=book,
        confirmed=True,
        manuscript=report["version"],
    )
    saved = entry(s, book)
    assert saved["decision"] == "accepted" and not saved.get("paper_links")
    assert saved["public_note"]["id"] == note
    assert link not in str(audit(s, book)["bindings"])


def test_selected_explanation_is_versioned_separately_from_private_reasons_and_grants(
    accepted,
):
    s, book, uid, decision = accepted
    long = SUMMARY * 60
    initial = explanation(book, uid, decision, summary=long)
    denied(s, EXPLAIN, **dict(initial, confirmed=False))
    denied(s, EXPLAIN, **dict(initial, decision_id=uid))
    note = s.call(EXPLAIN, **initial)["id"]
    report = audit(s, book)
    ordinary = connection(
        s.client, s, book, evidence="quotes", manuscript=report["version"]
    )
    brief = ordinary("get_research_brief")
    detail = paged(ordinary, entry_id=uid)
    assert all(
        secret not in str([brief, detail])
        for secret in (SUMMARY, CONDITION, REASON, MEMO, note)
    )
    grant = dict(book=book, confirmed=True, connection=ticket(s))
    for choice in [[note, "0" * 32], [note, note], [decision], note]:
        denied(s, "research/grant", **grant, share_decisions=choice)
    assert ordinary("get_research_brief") == brief

    read = connection(s.client, s, book, readonly=True, share_decisions=[note])
    assert ordinary("get_research_brief")["authorized"] is False
    wide = read("get_research_brief", max_bytes=60000)
    (row,) = wide["entries"]
    assert row["shared_decision"] == dict(
        summary=long, condition=CONDITION, decision="accepted", history_only=False
    )
    assert not wide["can_submit"] and not row["sources"]
    assert (
        read(
            "audit_manuscript_citations", version=report["version"], section="bindings"
        )["ok"]
        is False
    )
    short = read("get_research_brief", max_bytes=1024)
    (compact,) = short["entries"]
    assert (
        compact["shared_decision_omitted"]
        and compact["detail_required"]
        and SUMMARY not in str(short)
    )
    parts = paged(read, entry_id=uid, budget=1024)
    assert json.loads(recover(parts, "shared_decision")) == row["shared_decision"]
    assert all(
        secret not in str([wide, parts])
        for secret in (REASON, MEMO, note, *SOURCES, *SOURCES.values())
    )
    cursor = read("get_research_brief", view="detail", entry_id=uid, max_bytes=1024)[
        "next_cursor"
    ]
    assert cursor
    denied(s, EXPLAIN, **dict(initial, summary="旧窗口覆盖"))
    denied(s, EXPLAIN, **dict(initial, previous=note, summary=""))
    assert entry(s, book)["public_note"]["id"] == note
    updated = s.call(EXPLAIN, **explanation(book, uid, decision, previous=note))["id"]
    assert updated != note and entry(s, book)["reason"] == REASON
    assert (
        read("get_research_brief", view="detail", entry_id=uid, cursor=cursor)["ok"]
        is False
    )
    assert "shared_decision" not in read("get_research_brief")["entries"][0]
    assert SUMMARY not in str(paged(read, entry_id=uid))
    denied(s, "research/grant", **grant, share_decisions=[note])
    reader = connection(s.client, s, book, readonly=True, share_decisions=[updated])
    assert (
        reader("get_research_brief")["entries"][0]["shared_decision"]["summary"]
        == SUMMARY
    )
    remove = explanation(book, uid, decision, previous=updated, remove=True)
    denied(s, EXPLAIN, **dict(remove, previous=note))
    assert s.call(EXPLAIN, **remove)["removed"]
    assert "public_note" not in entry(s, book)
    assert SUMMARY not in str(reader("get_research_brief"))
    assert s.call("research/revoke")["stopped"]
    assert (
        reader("get_research_brief", view="detail", entry_id=uid)["authorized"] is False
    )


@pytest.mark.parametrize("decision", ["rejected", "withdrawn"])
def test_history_is_opt_in_and_reacceptance_never_inherits_a_note_or_link(
    library, decision
):
    s, book, uid = proposal(library)
    first = ""
    if decision == "withdrawn":
        first = decide(s, book, uid)
        (link,) = s.call(CONFIRM, **plan(s, book, uid))["ids"]
        note = s.call(EXPLAIN, **explanation(book, uid, first))["id"]
        old = connection(s.client, s, book, readonly=True, share_decisions=[note])
        assert SUMMARY in str(old("get_research_brief"))
    chosen = decide(s, book, uid, decision, first)
    if first:
        assert SUMMARY not in str(old("get_research_brief", include_rejected=True))
        denied(
            s,
            "research/grant",
            connection=ticket(s),
            book=book,
            confirmed=True,
            share_decisions=[note],
        )
        (anchor,) = entry(s, book)["paper_links"]
        assert anchor["id"] == link and not anchor["current"]
    assert not audit(s, book)["bindings"]
    assert not s.call(PREVIEW, book=book, work=WORK, document=MANUSCRIPT)["eligible"]
    why = s.call(EXPLAIN, **explanation(book, uid, chosen))["id"]
    read = connection(s.client, s, book, readonly=True, share_decisions=[why])
    assert read("get_research_brief")["entries"] == []
    assert read("get_research_brief", view="detail", entry_id=uid)["ok"] is False
    (past,) = read("get_research_brief", include_rejected=True)["entries"]
    assert past["history_only"] and past["decision"] == decision
    assert past["shared_decision"] == dict(
        summary=SUMMARY, condition=CONDITION, decision=decision, history_only=True
    )
    parts = paged(read, entry_id=uid, include_rejected=True)
    assert recover(parts, "shared_decision") == past["shared_decision"]
    assert REASON not in str([parts, past])
    current = decide(s, book, uid, previous=chosen)
    row = entry(s, book)
    assert row["decision_id"] == current and "public_note" not in row
    assert [d["id"] for d in row["history"]] == ([first] if first else []) + [
        chosen,
        current,
    ]
    if first:
        assert not row["paper_links"][0]["current"] and link not in str(
            audit(s, book)["bindings"]
        )
    assert (
        "shared_decision"
        not in read("get_research_brief", include_rejected=True)["entries"][0]
    )
    denied(
        s,
        "research/grant",
        connection=ticket(s),
        book=book,
        confirmed=True,
        share_decisions=[why],
    )


def test_replaced_source_invalidates_preview_report_and_note_but_preserves_other_evidence(
    accepted, library
):
    s, book, uid, decision = accepted
    engine, client, _ = library
    (link,) = s.call(CONFIRM, **plan(s, book, uid))["ids"]
    note = s.call(EXPLAIN, **explanation(book, uid, decision))["id"]
    ready = plan(s, book, uid)
    report = audit(s, book)
    read = connection(
        client,
        s,
        book,
        readonly=True,
        manuscript=report["version"],
        share_decisions=[note],
    )
    assert SUMMARY in str(read("get_research_brief"))
    path = engine.config.primary_dir / "Alpha" / "西站.md"
    path.write_text("替换后的不同记录。", encoding="utf8")
    assert not engine.sync_primary().errors
    denied(s, CONFIRM, **ready)
    denied(
        s,
        "research/grant",
        book=book,
        confirmed=True,
        connection=ticket(s),
        share_decisions=[note],
    )
    stale = read("get_research_brief")
    assert stale["report_stale"] and stale["entries"][0]["state"] == "needs_recheck"
    assert SUMMARY not in str([stale, paged(read, entry_id=uid)])
    assert (
        read(
            "audit_manuscript_citations", version=report["version"], section="bindings"
        )["ok"]
        is False
    )
    (changed,) = audit(s, book)["bindings"]
    assert (
        changed["link_id"] == link
        and changed["available"] == [1]
        and changed["status"] == "review"
    )
    assert [issue["number"] for issue in changed["issues"]] == [2]
    assert (
        SOURCES["东站.md"]
        in s.call("research/context", book=book, entry_id=uid, number=1)["text"]
    )
    denied(s, "research/context", book=book, entry_id=uid, number=2)
    assert entry(s, book)["public_note"]["id"] == note


@pytest.mark.parametrize("light", [False, True])
def test_format_15_restores_links_and_explanations_without_reactivating_grants(
    accepted, library, light
):
    s, book, uid, decision = accepted
    engine, client, _ = library
    cfg = engine.config
    originals = {
        cfg.primary_dir / "Alpha" / name: content.encode()
        for name, content in SOURCES.items()
    }
    (link,) = s.call(CONFIRM, **plan(s, book, uid))["ids"]
    note = s.call(EXPLAIN, **explanation(book, uid, decision))["id"]
    before = entry(s, book)
    report = audit(s, book)
    read = connection(
        client,
        s,
        book,
        readonly=True,
        share_decisions=[note],
        manuscript=report["version"],
    )
    assert SUMMARY in str(read("get_research_brief"))
    archive = run(client, "create", light=light)
    assert (
        archive["format"] == "PaperRAG/15"
        and archive["counts"]["research_annotations"] == 2
    )
    with ZipFile(archive_path(archive)) as z:
        rows = [json.loads(line) for line in z.read(TABLE).splitlines()]
        assert {r["id"]: r["kind"] for r in rows} == {
            link: "anchor",
            note: "explanation",
        }
        assert not any(
            text.encode() in z.read(TABLE) for text in (REASON, MEMO, *SOURCES.values())
        )
        records = b"".join(
            z.read(n) for n in z.namelist() if n.startswith("records/studio/")
        )
        assert all(
            text.encode() not in records
            for text in (NOTE, DRAFT_ONLY, MANUSCRIPT["data"], report["version"])
        )
    assert restore(client, archive)["switched"]
    assert read("get_research_brief")["authorized"] is False
    denied(s, DETACH, book=book, entry_id=uid, link_id=link, confirmed=True)
    restored_cfg = load_config(cfg.config_path)
    restored = Studio(client, restored_cfg)
    if light:
        assert client.post(
            "/api/sync", headers=restored.headers, json=dict(kb="all")
        ).is_success
    after = entry(restored, book)
    assert after["state"] == "accepted"
    for key in ("paper_links", "public_note", "history", "decision_id", "reason"):
        assert before[key] == after[key]
    reader = connection(client, restored, book, readonly=True, evidence="quotes")
    assert SUMMARY not in str(reader("get_research_brief"))
    denied(
        restored,
        "research/grant",
        connection=ticket(restored),
        confirmed=True,
        book=book,
        manuscript=report["version"],
    )
    fresh = audit(restored, book)
    assert fresh["bindings"] == report["bindings"]
    new = connection(
        client,
        restored,
        book,
        readonly=True,
        share_decisions=[note],
        manuscript=fresh["version"],
    )
    assert (
        new("get_research_brief")["entries"][0]["shared_decision"]["condition"]
        == CONDITION
    )
    shared = new(
        "audit_manuscript_citations", section="bindings", version=fresh["version"]
    )
    assert shared["bindings"] == fresh["bindings"]
    for path, original in originals.items():
        assert (
            path.read_bytes()
            == (restored_cfg.primary_dir / "Alpha" / path.name).read_bytes()
            == original
        )


@pytest.mark.parametrize("scan", [False, True])
def test_absent_or_detached_annotations_keep_the_older_format(accepted, library, scan):
    s, book, uid, decision = accepted
    engine, client, _ = library
    expected = "PaperRAG/14" if scan else "PaperRAG/13"
    if scan:
        from tests.test_v27_scan_proof import API, part, pdf

        pdf(engine.config.theory_dir / "附表.pdf", "Count 310")
        assert not engine.sync_theory().errors
        scope = dict(kb="theory", project="", rel_path="附表.pdf")
        page = client.post(
            API, headers=s.headers, json=dict(scope, action="page", page=1)
        ).json()
        saved = client.post(
            API,
            headers=s.headers,
            json=dict(
                scope,
                action="confirm",
                binding=page["binding"],
                confirmed=True,
                parts=[part(page, "310")],
            ),
        )
        assert saved.is_success and saved.json()["verified"]
    assert run(client, "create", light=True)["format"] == expected
    (link,) = s.call(CONFIRM, **plan(s, book, uid))["ids"]
    assert run(client, "create", light=True)["format"] == "PaperRAG/15"
    s.call(DETACH, entry_id=uid, link_id=link, confirmed=True, book=book)
    note = s.call(EXPLAIN, **explanation(book, uid, decision))["id"]
    annotated = run(client, "create", light=True)
    assert annotated["format"] == "PaperRAG/15" and annotated["counts"][
        "scan_quotes"
    ] == int(scan)
    s.call(EXPLAIN, **explanation(book, uid, decision, previous=note, remove=True))
    archive = run(client, "create")
    assert (
        archive["format"] == expected
        and "research_annotations" not in archive["counts"]
    )
    with ZipFile(archive_path(archive)) as z:
        assert TABLE not in z.namelist()
    restore(client, archive)
    row = entry(Studio(client, load_config(engine.config.config_path)), book)
    assert (
        row["decision_id"] == decision
        and "paper_links" not in row
        and "public_note" not in row
    )


@pytest.mark.parametrize(
    "damage", ["digest", "unrelated_decision", "invalid_source", "unknown_field"]
)
def test_damaged_annotation_fails_rehearsal_without_switching_the_live_library(
    accepted, library, damage
):
    s, book, uid, decision = accepted
    engine, client, _ = library
    config = engine.config.config_path
    before = config.read_bytes()
    s.call(CONFIRM, **plan(s, book, uid))
    s.call(EXPLAIN, **explanation(book, uid, decision))
    current = entry(s, book)
    archive = run(client, "create", light=True)
    path = archive_path(archive)
    with ZipFile(path) as z:
        files = {name: z.read(name) for name in z.namelist()}
    rows = [json.loads(line) for line in files[TABLE].splitlines()]
    target = "explanation" if damage == "unknown_field" else "anchor"
    (item,) = [row for row in rows if row["kind"] == target]
    data = json.loads(item["payload"])
    if damage == "digest":
        item["digest"] = "0" * 64
    else:
        if damage == "unrelated_decision":
            item["decision"] = (
                uid  # Exists in this book, but is a proposal, not its human decision.
            )
        elif damage == "invalid_source":
            data["numbers"] = [3]
        else:
            data["reason"] = REASON
        item["digest"] = fingerprint(
            [item["entry"], item["decision"], item["kind"], data]
        )
        item["payload"] = json.dumps(data)
    # Keep the ZIP and manifest internally consistent to reach the semantic checks.
    files[TABLE] = "".join(json.dumps(row) + "\n" for row in rows).encode()
    manifest = json.loads(files["manifest.json"])
    manifest["hashes"][TABLE] = hashlib.sha256(files[TABLE]).hexdigest()
    files["manifest.json"] = json.dumps(manifest).encode()
    with ZipFile(path, "w") as z:
        for name, raw in files.items():
            z.writestr(name, raw)
    failed = run(client, "inspect", expected=400, name=archive["name"])
    assert "ticket" not in failed and REASON not in str(failed)
    assert config.read_bytes() == before and entry(s, book) == current
    for name, text in SOURCES.items():
        assert (
            engine.config.primary_dir / "Alpha" / name
        ).read_bytes() == text.encode()


def test_distinct_occurrences_keep_their_own_sources_when_revision_is_ambiguous(
    accepted,
):
    s, book, uid, _ = accepted
    original = document(f"{CLAIM}[^甲]\n{CLAIM}\n\n[^甲]: {NOTE}")
    ready = plan(s, book, uid, document=original)
    (chosen,) = ready["selections"]
    first = dict(chosen, numbers=[1])
    second = dict(chosen, numbers=[2], paragraph=2, note=None)
    links = s.call(CONFIRM, **dict(ready, selections=[first, second]))["ids"]
    assert len(set(links)) == 2
    bindings = {row["link_id"]: row for row in audit(s, book, original)["bindings"]}
    for index, key in enumerate(links, 1):
        assert bindings[key]["paragraph"] == index and bindings[key][
            "source_numbers"
        ] == [index]
        assert bindings[key]["status"] == "located"
    before = entry(s, book)
    for text in [f"{CLAIM}\n{CLAIM}", f"{CLAIM}\n其他文字[^甲]\n\n[^甲]: {NOTE}"]:
        updated = audit(s, book, document(text), baseline=original)
        linked = next(b for b in updated["bindings"] if b["link_id"] == links[0])
        assert linked["status"] == "ambiguous" and linked["paragraph"] is None
    split = audit(s, book, document(CLAIM[:4] + "\n" + CLAIM[4:]), baseline=original)
    assert len(split["bindings"]) == 2
    assert all(
        b["status"] == "missing" and b["possible_paragraphs"] == [[1, 2]]
        for b in split["bindings"]
    )
    assert entry(s, book) == before
    s.call(DETACH, book=book, entry_id=uid, link_id=links[0], confirmed=True)
    (remaining,) = audit(s, book, original)["bindings"]
    assert remaining["link_id"] == links[1] and remaining["roles"] == ["反例"]


def test_same_paragraph_and_note_in_new_table_need_context_review(accepted):
    s, book, uid, _ = accepted

    def draft(table):
        raw = word_bytes(f"{CLAIM}[^1]", definitions={1: NOTE}, table=table)
        return dict(suffix=".docx", data=base64.b64encode(raw).decode("ascii"))

    original = draft([])
    s.call(CONFIRM, **plan(s, book, uid, document=original))
    (same,) = audit(s, book, original, baseline=original)["bindings"]
    assert same["status"] == "located" and not same["table"]
    current = draft([1])
    for extras in (dict(baseline=original), {}):
        (moved,) = audit(s, book, current, **extras)["bindings"]
        assert moved["table"] and moved["text_match"] and moved["paragraph"] == 1
        assert moved["status"] == "review" and moved["warnings"], moved


def test_selecting_one_note_never_exposes_a_second_note_or_identity_rule(accepted):
    s, book, uid, decision = accepted
    chosen = s.call(EXPLAIN, **explanation(book, uid, decision))["id"]
    private = "这条未选中的说明不应交接。"
    hidden = "本机单独保存的代号对应表"
    second = s.call(
        "research/propose",
        book=book,
        kind="checkpoint",
        request_id="later",
        data=dict(title="下一轮", statement="复核两站回函。"),
    )["id"]
    deferred = decide(s, book, second, "deferred")
    other = s.call(EXPLAIN, **explanation(book, second, deferred, summary=private))[
        "id"
    ]
    rule = s.call(
        "research/propose",
        book=book,
        kind="entity_rule",
        request_id="rule",
        data=dict(title=hidden, statement="甲乙为虚构编码。"),
    )["id"]
    rule_id = s.call(
        "research/decision",
        book=book,
        entry_id=rule,
        decision="accepted",
        request_id="accept_rule",
        confirmed=True,
    )["id"]
    denied(s, EXPLAIN, **explanation(book, rule, rule_id))
    assert s.call(PREVIEW, book=book, work=WORK, document=MANUSCRIPT)["eligible"] == [
        uid
    ]
    read = connection(s.client, s, book, readonly=True, share_decisions=[chosen])
    brief = read("get_research_brief", include_rejected=True)
    visible = {row["id"]: row for row in brief["entries"]}
    assert visible.keys() == {uid, second}
    assert (
        visible[uid]["shared_decision"]["summary"] == SUMMARY
        and "shared_decision" not in visible[second]
    )
    parts = paged(read, entry_id=second, include_rejected=True)
    assert all(
        value not in str([brief, parts]) for value in (other, private, hidden, REASON)
    )
    assert (
        read("get_research_brief", view="detail", entry_id=rule, include_rejected=True)[
            "ok"
        ]
        is False
    )
    next_reader = connection(s.client, s, book, readonly=True, share_decisions=[other])
    rows = next_reader("get_research_brief")["entries"]
    assert SUMMARY not in str(rows)
    (later,) = [row for row in rows if row["id"] == second]
    assert (
        later["shared_decision"]["decision"] == "deferred"
        and later["shared_decision"]["summary"] == private
    )


def test_detach_and_relink_same_selection_never_revives_old_audit_authority(accepted):
    s, book, uid, _ = accepted
    (original,) = s.call(CONFIRM, **plan(s, book, uid))["ids"]
    before = audit(s, book)
    read = connection(s.client, s, book, readonly=True, manuscript=before["version"])
    args = dict(section="bindings", version=before["version"])
    assert (
        read("audit_manuscript_citations", **args)["bindings"][0]["link_id"] == original
    )
    s.call(DETACH, book=book, entry_id=uid, link_id=original, confirmed=True)
    (rebound,) = s.call(CONFIRM, **plan(s, book, uid))["ids"]
    assert rebound != original
    stale = read("audit_manuscript_citations", **args)
    assert stale.get("ok") is False and "bindings" not in stale
    assert read("get_research_brief")["report_stale"]
    denied(
        s,
        "research/grant",
        book=book,
        connection=ticket(s),
        confirmed=True,
        manuscript=before["version"],
    )
    after = audit(s, book)
    assert after["version"] != before["version"]
    renewed = connection(s.client, s, book, readonly=True, manuscript=after["version"])
    (binding,) = renewed(
        "audit_manuscript_citations", section="bindings", version=after["version"]
    )["bindings"]
    assert binding["link_id"] == rebound


@pytest.mark.parametrize("selected", ["", WORK, "简报"])
def test_paper_link_only_matches_the_selected_work_even_on_a_general_entry(
    library, selected
):
    # The notebook entry is reusable. Its paragraph and footnote belong to only one manuscript.
    s, book, uid = proposal(library, work="")
    decide(s, book, uid)
    (link,) = s.call(CONFIRM, **plan(s, book, uid, work=selected))["ids"]
    for other in ("", WORK, "简报"):
        bindings = audit(s, book, work=other)["bindings"]
        assert [x["link_id"] for x in bindings] == (
            [link] if selected == other else []
        ), (selected, other)


def test_reused_note_marker_in_another_paragraph_needs_review(accepted):
    s, book, uid, _ = accepted
    s.call(CONFIRM, **plan(s, book, uid))
    revised = document(f"{CLAIM}[^甲]\n{DRAFT_ONLY}[^甲]\n\n[^甲]: {NOTE}")
    (duplicate,) = audit(s, book, revised, baseline=MANUSCRIPT)["bindings"]
    assert duplicate["status"] in ("review", "ambiguous") and duplicate["warnings"]
    (original,) = audit(s, book)["bindings"]
    assert original["status"] == "located" and original["note_id"] == "甲"


def test_renumbered_note_without_baseline_does_not_disclose_old_private_label(accepted):
    s, book, uid, _ = accepted
    old_label = "受访者内部标识甲号"
    old = document(f"{CLAIM}[^{old_label}]\n\n[^{old_label}]: {NOTE}")
    s.call(CONFIRM, **plan(s, book, uid, document=old))
    current = document(f"{CLAIM}[^7]\n\n[^7]: {NOTE}")
    report = audit(s, book, current)
    assert report["baseline"] is None
    (binding,) = report["bindings"]
    assert binding["note_id"] == "7" and binding["status"] == "review"
    assert "重新编号" in str(binding["warnings"])
    read = connection(s.client, s, book, readonly=True, manuscript=report["version"])
    shared = read(
        "audit_manuscript_citations", section="bindings", version=report["version"]
    )
    assert shared["bindings"][0]["note_id"] == "7"
    assert old_label not in str([report, shared, read("get_research_brief")])
    assert entry(s, book)["paper_links"][0]["note_id"] == old_label


def test_only_explicit_paper_contents_and_notes_are_delivered(accepted):
    s, book, uid, _ = accepted
    raw = (
        f"临时审阅批注\n<paper>\n{CLAIM}[^合]\n\n[^合]: {NOTE}\n</paper>\n内部复核细节"
    )
    args = dict(book=book, work=WORK, text=raw)
    result = s.call(PREVIEW, **args)
    assert "内部复核" not in str(result) and "临时审阅" not in str(result)
    assert result["paragraphs"][0]["text"] == CLAIM
    row = s.call(CONFIRM, **args, confirmed=True, preview=result["preview"])
    doc = base64.b64decode(row["docx"])
    from paper_rag.research.manuscript import parse

    data = parse(doc, ".docx")
    assert "临时审阅" not in str(data) and "内部复核" not in str(data)
    assert data["paragraphs"][0]["notes"][0]["content"] == NOTE
    for bad in (
        raw + raw,
        raw.split("</paper>")[0],
        raw.replace("<paper>", ""),
        "<paper> </paper>",
    ):
        denied(s, PREVIEW, **dict(args, text=bad))


def test_duplicate_note_text_is_distinct_in_the_verified_original(accepted):
    s, book, uid, _ = accepted
    args = dict(
        book=book,
        work=WORK,
        text=f"{CLAIM}[^一]另有安排。[^二]\n\n[^一]: {NOTE}\n[^二]: {NOTE}",
    )
    preview = s.call(PREVIEW, **args)
    note = preview["paragraphs"][0]["notes"][1]
    picked = dict(
        entry=uid,
        paragraph=1,
        excerpt="另有安排。",
        note=dict(kind=note["kind"], id=note["id"]),
    )
    value = s.call(
        CONFIRM, **args, confirmed=True, preview=preview["preview"], selections=[picked]
    )
    (bound,) = audit(s, book, dict(suffix=".docx", data=value["docx"]))["bindings"]
    assert bound["status"] == "located" and bound["note_id"] == note["id"]
    revised = word_bytes(
        f"{CLAIM}[^1]另有安排。[^2]", "补充段。", definitions={1: NOTE, 2: NOTE}
    )
    (changed,) = audit(
        s, book, dict(suffix=".docx", data=base64.b64encode(revised).decode())
    )["bindings"]
    assert changed["status"] != "located"


@pytest.mark.parametrize("second_link", [False, True])
def test_same_words_do_not_substitute_for_a_broken_link(library, second_link):
    engine, client, _ = library
    root = engine.config.primary_dir / "Alpha"
    words = "检修时请使用替代通道。"
    copies = ["上游通知.md", "下游记录.md"]
    for name in copies:
        (root / name).write_text(words, encoding="utf8")
    assert not engine.sync_primary().errors
    s = Studio(client, engine.config)
    book = s.call("research/create", title="同文来源")["id"]
    ids = []
    for n, name in enumerate(copies[: 2 if second_link else 1]):
        key = s.save(name, words, edition="original")
        uid = s.call(
            "research/propose",
            book=book,
            kind="claim",
            request_id=f"idea{n}",
            data={
                "title": name,
                "statement": words,
                "evidence": [dict(id=key, role="支持")],
            },
        )["id"]
        s.call(
            "research/decision",
            book=book,
            entry_id=uid,
            decision="accepted",
            confirmed=True,
            request_id=f"ok{n}",
        )
        ids.append(uid)
    args = dict(
        book=book,
        text="北线记录。[^a]\n\n南线记录。[^b]",
        notes={"a": f"上游写道“{words}”", "b": f"下游写道“{words}”"},
    )
    initial = s.call(PREVIEW, **args)
    chosen = [
        dict(
            entry=uid,
            paragraph=n + 1,
            excerpt=initial["paragraphs"][n]["text"],
            note=dict(kind="footnote", id=str(n + 1)),
        )
        for n, uid in enumerate(ids)
    ]
    out = s.call(
        CONFIRM, **args, selections=chosen, confirmed=True, preview=initial["preview"]
    )
    data = dict(suffix=".docx", data=out["docx"])
    good = audit(s, book, data, work="")
    assert good["quotes"][0]["entry"] == ids[0]
    (root / copies[0]).write_text("此处改为正常通行。", encoding="utf8")
    assert not engine.sync_primary().errors
    changed = audit(s, book, data, work="")
    a, b = changed["quotes"]
    assert (
        a["status"] == "binding_review" and not a["source_match"] and "entry" not in a
    )
    assert changed["affected"][0]["positions"][0]["note_id"] == "1"
    if second_link:
        assert b["entry"] == ids[1] and b["source_match"]
    else:
        assert b["status"] == "kb_exact_match"
