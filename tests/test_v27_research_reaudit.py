"""Reopen synthetic citation checks through Studio's real authorization bridge."""

import os
import secrets

import pytest

from tests.test_backup import library as library
from tests.test_evidence_workbench import Studio, scan_quote
from tests.test_research_notebook import connection
from tests.test_review_pipeline import approve, post
from tests.test_v27_link_integrity import decide, document


QUOTE = "枫湾组只在秋收后试行一次。"
TOOL = "audit_manuscript_citations"


@pytest.fixture
def study(library):
    engine, client, _ = library
    path = engine.config.primary_dir / "Alpha" / "枫湾组纪要.md"
    path.write_text("# 试行纪要\n\n" + QUOTE, encoding="utf8")
    assert not engine.sync_primary().errors
    studio = Studio(client, engine.config)
    book = studio.call("research/create", title="试行范围")["id"]
    return engine, studio, book, path


def report(studio, book, quote=QUOTE, **options):
    return studio.call("research/audit", book=book, document=document(f"纪要写道“{quote}”"), **options)


def reader(studio, book, audit):
    return connection(studio.client, studio, book, readonly=True, manuscript=audit["version"])


def read(call, audit, section="quotes"):
    return call(TOOL, section=section, version=audit["version"])


def assert_stale(result):
    assert result["ok"] is False and "重新核稿" in result["error"]
    assert not any(k in result for k in ("quotes", "counts", "changes", "bindings", "revision"))


@pytest.mark.parametrize("sync", [False, True])
def test_unregistered_source_change_blocks_cached_report_even_if_masked(study, sync):
    engine, studio, book, path = study
    audit = report(studio, book, mask=["枫湾组"])
    call = reader(studio, book, audit)
    original = read(call, audit)
    assert "枫湾组" not in str(audit) + str(original)
    quote, = original["quotes"]
    assert quote["status"] == "kb_exact_match" and quote["source_match"]
    assert not quote["in_ledger"] and not quote["verified"]
    path.write_text("撤回首次纪要，等待补证。", encoding="utf8")
    if sync:
        assert not engine.sync_primary().errors
    for section in ("quotes", "revision", "bindings", "changes"):
        assert_stale(read(call, audit, section))
    assert not call("get_research_brief")["entries"]
    fresh = report(studio, book)
    assert not fresh["quotes"][0]["source_match"]
    assert fresh["version"] != audit["version"]


def pending(studio, book):
    token = secrets.token_hex(32)
    ticket = studio.client.post("/api/evidence/research/bridge", json=dict(
        session=token, project="Alpha", tool="get_research_brief", args={}, readonly=True
    )).json()
    return dict(book=book, confirmed=True, connection=ticket["connection"])


def test_changed_source_cannot_get_first_grant(study):
    engine, studio, book, path = study
    audit = report(studio, book)
    options = pending(studio, book)
    # Identical quotation and position, changed context.
    path.write_text("# 试行纪要\n\n" + QUOTE + "该记录随后被撤回。", encoding="utf8")
    assert not engine.sync_primary().errors
    denied = studio.request("research/grant", manuscript=audit["version"], **options)
    assert not denied.is_success and "重新核稿" in denied.json()["error"]
    fresh = report(studio, book)
    assert fresh["quotes"] == audit["quotes"] and fresh["version"] != audit["version"]
    assert studio.call("research/grant", manuscript=fresh["version"], **options)["authorized"]


@pytest.mark.parametrize("active", [False, True])
@pytest.mark.parametrize("initial_hit", [False, True])
def test_restored_directory_without_reindex_invalidates_a_hit_or_miss(study, active, initial_hit):
    engine, studio, book, _ = study
    text = QUOTE if initial_hit else "此前未找到这句话。"
    root = engine.config.theory_dir
    folder = root / "尚未接回"
    folder.mkdir()
    (folder / "另一册.md").write_text(text, encoding="utf8")
    assert not engine.sync_theory().errors
    hidden = folder.rename(root / "临时移开")
    audit = report(studio, book, text)
    quote, = audit["quotes"]
    assert quote["status"] == ("kb_exact_match" if initial_hit else "not_found_in_kb")
    if active:
        call = connection(studio.client, studio, book, readonly=True,
                          manuscript=audit["version"], share_argument=True)
        before = call("get_research_brief")
        assert before["manuscript_version"] == audit["version"] and before["can_read_argument"]
        assert read(call, audit)["quotes"] == [quote]
    else:
        options = pending(studio, book)

    hidden.rename(folder)
    if active:
        brief = call("get_research_brief")
        assert brief["notebook"]["id"] == book and brief["report_stale"]
        assert brief["manuscript_version"] is None and not brief["can_read_argument"]
        assert "尚未接回" not in str(brief)
        assert_stale(read(call, audit))
        assert_stale(read(call, audit, "argument"))
        folder.rename(hidden)
        assert_stale(read(call, audit))
        hidden.rename(folder)
    else:
        denied = studio.request("research/grant", manuscript=audit["version"], **options)
        assert not denied.is_success and "重新核稿" in denied.json()["error"]
    fresh = report(studio, book, text)
    assert fresh["quotes"][0]["status"] == ("kb_ambiguous" if initial_hit else "kb_exact_match")


def test_refreshing_index_stamp_can_restore_a_second_match(study):
    engine, studio, book, _ = study
    other = engine.config.theory_dir / "补记.md"
    other.write_text(QUOTE, encoding="utf8")
    assert not engine.sync_theory().errors
    stamp = other.stat()
    os.utime(other, ns=(stamp.st_atime_ns, stamp.st_mtime_ns - 4_000_000_000))
    audit = report(studio, book)
    assert audit["quotes"][0]["status"] == "kb_exact_match"
    call = reader(studio, book, audit)
    assert not engine.sync_theory().errors
    assert_stale(read(call, audit))
    assert report(studio, book)["quotes"][0]["status"] == "kb_ambiguous"


def test_author_withdrawal_keeps_book_access_but_marks_report_stale(study):
    _, studio, book, path = study
    key = studio.save(path.name, QUOTE, edition="original")
    uid = studio.call("research/propose", book=book, kind="claim", request_id="claim",
                      data=dict(title="试行", statement="仅一次", evidence=[dict(id=key)]))["id"]
    approved = decide(studio, book, uid)
    audit = report(studio, book)
    call = reader(studio, book, audit)
    assert read(call, audit)["quotes"][0]["in_ledger"]
    decide(studio, book, uid, "withdraw", "withdrawn", approved)
    for rejected in (False, True):
        brief = call("get_research_brief", include_rejected=rejected)
        assert brief["report_stale"] and brief["manuscript_version"] is None
        assert bool(brief["entries"]) is rejected
    assert_stale(read(call, audit))


def test_both_libraries_must_be_checked_before_claiming_a_single_match(study):
    engine, studio, book, path = study
    audit = report(studio, book)
    call = reader(studio, book, audit)
    assert read(call, audit)["quotes"][0]["source_match"]
    beta = engine.config.primary_dir / "Beta"
    beta.mkdir()
    (beta / "另一项目.md").write_text(QUOTE, encoding="utf8")
    assert not engine.sync_primary().errors
    assert read(call, audit)["quotes"][0]["source_match"]
    # Same relative path and sentence across KBs still represent distinct sources.
    (engine.config.theory_dir / path.name).write_text(QUOTE, encoding="utf8")
    assert not engine.sync_theory().errors
    assert_stale(read(call, audit))
    fresh = report(studio, book, mask=["枫湾组"])
    shared = read(reader(studio, book, fresh), fresh)
    assert "枫湾组" not in str(fresh) + str(shared)
    assert "另一项目" not in str(shared)
    quote, = shared["quotes"]
    assert quote["status"] == "kb_ambiguous"
    assert not quote["source_match"] and not quote["verified"] and not quote["in_ledger"]
    assert {hit["kb"] for hit in quote["candidates"]} == {"primary", "theory"}


def test_stale_first_page_does_not_hide_a_second_library_match(study):
    engine, studio, book, path = study
    text = "两处原文一致，须核实出处。"
    files = [path.parent / f"候选{i:02}.md" for i in range(14)]
    for item in files:
        item.write_text(text, encoding="utf8")
    (engine.config.theory_dir / "汇编.md").write_text(text, encoding="utf8")
    assert not engine.sync_primary().errors and not engine.sync_theory().errors
    for item in files[:-1]:
        item.write_text("旧文已撤。", encoding="utf8")
    audit = report(studio, book, text)
    quote, = read(reader(studio, book, audit), audit)["quotes"]
    assert quote["status"] == "kb_ambiguous" and not quote["source_match"]
    assert {hit["relative_path"] for hit in quote["candidates"]} == {files[-1].name, "汇编.md"}


def test_previous_miss_expires_when_a_source_is_added(study):
    engine, studio, book, _ = study
    text = "秋收后另有一次补充说明。"
    audit = report(studio, book, text)
    call = reader(studio, book, audit)
    assert read(call, audit)["quotes"][0]["status"] == "not_found_in_kb"
    (engine.config.theory_dir / "补记.md").write_text(text, encoding="utf8")
    assert not engine.sync_theory().errors
    assert_stale(read(call, audit))
    fresh = report(studio, book, text)
    assert fresh["quotes"][0]["source_match"]


def test_unpublished_transcript_no_longer_counts_as_a_match(study):
    _, studio, book, _ = study
    review = approve(studio.client)
    post(studio.client, "confirm", review)
    text = "原来叫青河村。"
    audit = report(studio, book, text)
    call = reader(studio, book, audit)
    quote, = read(call, audit)["quotes"]
    assert quote["source_match"] and quote["edition"] == "confirmed"
    post(studio.client, "unconfirm", review)
    assert_stale(read(call, audit))
    assert not report(studio, book, text)["quotes"][0]["source_match"]


def test_missing_scan_original_does_not_hide_other_quotes(study):
    engine, studio, book, _ = study
    sidecar = engine.config.theory_dir / "缺影印件.oxr.md"
    orphan = "等待原页核验。"
    sidecar.write_text("## [原书页码 p.30-32 | PDF p.1-3]\n\n" + orphan, encoding="utf8")
    assert not engine.sync_theory().errors
    audit = studio.call("research/audit", book=book, document=document(f"“{orphan}”与“{QUOTE}”"))
    call = reader(studio, book, audit)
    first, second = read(call, audit)["quotes"]
    assert not first["source_match"] and second["source_match"]
    (engine.config.theory_dir / "缺影印件.pdf").write_bytes((engine.config.theory_dir / "县志.pdf").read_bytes())
    assert_stale(read(call, audit))


def test_scan_confirmation_revoked_without_changing_file(study):
    _, studio, book, _ = study
    _, ref, proof = scan_quote(studio, studio.client)
    audit = report(studio, book, proof["quote"])
    call = reader(studio, book, audit)
    quote, = read(call, audit)["quotes"]
    assert quote["source_match"] and not quote["in_ledger"]
    assert studio.client.post("/api/file/scan-citation", json=dict(
        ref, action="revoke", token=proof["token"]
    )).is_success
    assert_stale(read(call, audit))
    fresh = report(studio, book, proof["quote"])
    assert fresh["quotes"][0]["status"] == "scan_unverified"


def test_checkpoint_is_never_an_accepted_source_or_an_affected_claim(study):
    _, studio, book, path = study
    key = studio.save(path.name, QUOTE, edition="original")
    title = "只用于交接的回访提醒"
    uid = studio.call("research/propose", book=book, kind="checkpoint", request_id="note",
                      data=dict(title=title, statement="待复核", paragraph="1",
                                evidence=[dict(id=key, role="支持")]))["id"]
    accepted = decide(studio, book, uid)
    audit = report(studio, book)
    call = reader(studio, book, audit)
    quote, = read(call, audit)["quotes"]
    assert quote["status"] == "kb_exact_match" and not quote["in_ledger"]
    assert "entry" not in quote and not audit["bindings"] and uid not in str(audit)
    assert call("get_research_brief")["entries"][0]["id"] == uid
    withdrawn = decide(studio, book, uid, "withdraw", "withdrawn", accepted)
    assert not call("get_research_brief")["entries"]
    assert read(call, audit)["quotes"] == [quote]
    decide(studio, book, uid, "again", previous=withdrawn)
    path.write_text("已更新为另一份记录。", encoding="utf8")
    fresh = report(studio, book)
    assert not fresh["affected"] and title not in str(fresh)
