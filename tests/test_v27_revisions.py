"""Offline, synthetic comparisons against the v2.6 revision formula."""
from pathlib import Path

import pytest

from paper_rag.evidence_store import Records, fingerprint
from paper_rag.feedback import InputProblem
from paper_rag.research.catalog import Scope
from paper_rag.research.reading import pin
from paper_rag.research.verification import verify
from tests.test_research_scope import scoped as scoped
from tests.test_research_verification import confirm
from tests.test_review_core import review as review
from tests.test_review_core import write


def reopen(s):
    return Scope(s.engine, s.core, s.index, s.project)


def legacy(s, cat, info):
    db = s.index.store if info["edition"] == "confirmed" else cat.raw
    row = db._conn.execute("SELECT * FROM documents WHERE doc_id=?", (info["doc_id"],)).fetchone()
    return fingerprint([s.binding, cat.project, cat.kb, info["relative_path"], info["edition"],
                        row["file_hash"], row["chunk_count"], row["doc_id"],
                        row["source_stamp"], row["indexed_at"]])


def simulate_reboot(monkeypatch):
    stat = Path.stat

    class Renumbered:
        def __init__(self, rec):
            self.rec = rec
            self.st_dev = rec.st_dev + 13

        def __getattr__(self, key):
            return getattr(self.rec, key)

    monkeypatch.setattr(Path, "stat", lambda p, **kw: Renumbered(stat(p, **kw)))


def example(s):
    path, scope, _ = write(s.core, "受访者：只试行了一次。", "回访.txt")
    assert not s.engine.sync_primary().errors
    confirm(s, scope)
    return path, scope


def test_reboot_separates_citations_from_sessions(scoped, monkeypatch):
    s = scoped
    path, _ = example(s)
    cat = s.catalog("primary")
    infos = [cat.inspect(path.name, ed) for ed in ("original", "confirmed")]
    old = [legacy(s, cat, info) for info in infos]
    simulate_reboot(monkeypatch)
    with pytest.raises(InputProblem):
        s.ensure()
    new = reopen(s)
    assert new.binding != s.binding
    current = new.catalog("primary")
    for i, info in enumerate(infos):
        live = current.inspect(path.name, info["edition"])
        assert legacy(new, current, live) != old[i]
        assert live["revision"] == info["revision"]
    assert infos[0]["revision"] != infos[1]["revision"]


def test_same_bytes_reindex_and_same_name_other_library(scoped):
    s = scoped
    path, _ = example(s)
    before = s.catalog("primary").inspect(path.name, "original")
    assert not s.engine.sync_primary(force_reindex=True).errors
    after = reopen(s).catalog("primary").inspect(path.name, "original")
    assert before["revision"] == after["revision"]
    path.write_text("受访者：不止试行一次。", encoding="utf8")
    assert not s.engine.sync_primary().errors
    with pytest.raises(InputProblem):
        reopen(s).catalog("primary").resolve(path.name, revision=before["revision"], edition="original")


def test_legacy_prefix_is_not_a_verdict(scoped):
    s = scoped
    path, _ = example(s)
    cat = s.catalog("primary")
    info = cat.inspect(path.name)
    old = legacy(s, cat, info)
    req = dict(pin(info), quote="只试行了一次。", revision=old)
    ref = verify(cat, [req])["results"][0]
    assert ref["verified"]
    short = verify(cat, [dict(req, revision=old[:14])])["results"][0]
    assert not short["verified"] and short["status"] == "needs_recheck"
    assert ref["previous_revision"] == old and ref["revision"] != old


def test_layout_is_separate_and_old_coordinates_are_not_silently_reused(scoped):
    s = scoped
    path, _ = example(s)
    first = s.catalog("primary")
    old = first.inspect(path.name, "original")
    assert not s.engine.sync_primary(force_reindex=True).errors
    second = s.catalog("primary")
    live = second.resolve(path.name, edition="original", revision=old["revision"])
    assert first.layout(old) != second.layout(live)
    with pytest.raises(InputProblem):
        first.validate()


def test_no_revision_reuse_between_libraries_or_projects(scoped):
    s = scoped
    example(s)
    write(s.core, "受访者：只试行了一次。", "回访.txt", "乙")
    assert not s.engine.sync_primary().errors
    rev = s.catalog("primary").inspect("回访.txt", "original")["revision"]
    other = Scope(s.engine, s.core, s.index, "乙")
    with pytest.raises(InputProblem):
        other.catalog("primary").resolve("回访.txt", edition="original", revision=rev)
    with s.db._conn:
        s.db._conn.execute("UPDATE research_identity SET library_id=lower(hex(randomblob(16)))")
    with pytest.raises(InputProblem):
        s.ensure()
    with pytest.raises(InputProblem):
        reopen(s).catalog("primary").resolve("回访.txt", edition="original", revision=rev)


def test_legacy_published_proof_rechecked_without_changing_history(scoped, monkeypatch):
    from paper_rag.research.tools import _local_notebook
    from paper_rag.evidence_store import binding
    from paper_rag import evidence_store

    s = scoped
    # A volume UUID persists across renumbering, including in simulated tests on other OSes.
    monkeypatch.setattr(evidence_store, "_volume_uuid", lambda _: "volume-A")
    path, state = example(s)
    db, cfg = s.db._conn, s.engine.config
    with db:
        rec = Records(db, cfg, dict(project=s.project), create=True)
        db.execute("UPDATE evidence_spaces SET binding=?", (binding(cfg, s.project),))
        Records(db, cfg, dict(project=s.project), create=True)
    book, _ = _local_notebook(s, auto_create_title="研究问题")
    cat = s.catalog("primary")
    info = cat.inspect(path.name)
    req = dict(pin(info), quote="只试行了一次。", revision=legacy(s, cat, info))
    hit = verify(cat, [req])["results"][0]
    data = dict(title="试行", statement="仅一次", references=[dict(req, proof=hit["proof"])])
    entry = book.propose("fact", data, "old1")
    book.decide(dict(decision="accepted", confirmed=True, entry_id=entry["id"], request_id="h1"))
    raw = [tuple(x) for x in db.execute("SELECT * FROM research_entries")]
    simulate_reboot(monkeypatch)
    with pytest.raises(InputProblem):
        book.brief()
    new = reopen(s)
    current, _ = _local_notebook(new, book.book)
    for _ in range(2):
        row = current.brief()["entries"][0]
        assert row["state"] == "accepted" and not row["issues"]
        assert row["revision_links"][0]["previous_revision"] == req["revision"]
        assert row["references"][0]["revision"] == info["revision"]
        assert row["references"][0]["proof"] == hit["proof"]
    assert raw == [tuple(x) for x in db.execute("SELECT * FROM research_entries")]
    assert verify(new.catalog("primary"), [req])["results"][0]["status"] == "needs_recheck"
    with pytest.raises(InputProblem):
        current.propose("fact", data, "fake_new")
    new.core.handle("unconfirm", state)
    view = current.brief()["entries"][0]
    assert view["state"] == "needs_recheck" and view["decision"] == "accepted"
    assert "revision_links" not in view
    monkeypatch.setattr(evidence_store, "_volume_uuid", lambda _: "different-volume")
    with pytest.raises(InputProblem):
        reopen(new)


def test_change_outside_exact_quote_invalidates_old_proof(scoped):
    from paper_rag.research.tools import _local_notebook

    s = scoped
    f = s.roots["theory"] / "材料.md"
    f.write_text("只试行了一次。\n\n补充甲。", encoding="utf8")
    assert not s.engine.sync_theory().errors
    cat = s.catalog("theory")
    info = cat.inspect(f.name)
    req = dict(pin(info), quote="只试行了一次。", revision=legacy(s, cat, info))
    hit = verify(cat, [req])["results"][0]
    book, _ = _local_notebook(s, auto_create_title="测试")
    book.propose("fact", dict(title="试行", statement="待核", references=[
        dict(req, proof=hit["proof"])
    ]), "prior")
    f.write_text("只试行了一次。\n\n补充乙。", encoding="utf8")
    assert not s.engine.sync_theory().errors
    row = book.brief()["entries"][0]
    assert row["state"] == "needs_recheck" and "revision_links" not in row


def test_v1_space_first_open_after_reboot_requires_receipt(scoped, monkeypatch):
    import os

    from paper_rag import evidence_store
    from paper_rag.research.tools import _local_notebook

    s = scoped
    path, _ = example(s)
    cfg = s.engine.config
    with s.db._lock, s.db._conn as db:
        rec = Records(db, cfg, dict(project=s.project), create=True)
        old_key = evidence_store.binding(cfg, s.project)
        db.execute("UPDATE evidence_spaces SET binding=?", (old_key,))
        # A second device receipt is irrelevant even when seen first.
        db.execute("INSERT INTO material_origins VALUES('primary',?,'0.txt',?,?)",
                   (s.project, "0"*64, "1:2:1:3"))
    book, _ = _local_notebook(s, auto_create_title="移交")
    cat = s.catalog("primary")
    info = cat.inspect(path.name)
    q = dict(pin(info), quote="只试行了一次。", revision=legacy(s, cat, info))
    hit = verify(cat, [q])["results"][0]
    entry = book.propose("claim", dict(title="试行", statement="一次", references=[
        dict(q, proof=hit["proof"])
    ]), "candidate")
    monkeypatch.setattr(evidence_store, "_volume_uuid", lambda _: "volume-A")
    simulate_reboot(monkeypatch)
    # Simulate the same volume renumbering on file descriptors too.
    real = os.fstat
    proxy = type(path.stat())
    monkeypatch.setattr(os, "fstat", lambda fd: proxy(real(fd)))
    s2 = reopen(s)
    reopened, _ = _local_notebook(s2, book.book)
    assert reopened.brief()["entries"][0]["state"] == "ai_proposed"
    assert verify(s2.catalog("primary"), [q])["verified"] == 1
    assert not verify(s2.catalog("primary"), [dict(q, revision=q["revision"][:14])])["verified"]
    with s.db._lock, db:
        db.execute("DELETE FROM material_origins WHERE relative_path=?", (path.name,))
    with pytest.raises(InputProblem):
        reopen(s)
    with s.db._lock, db:
        st = path.stat()
        old_dev = st.st_dev - 13
        identity = f"{old_dev}:{path.parent.stat().st_ino}:{old_dev}:{st.st_ino}"
        db.execute("INSERT INTO material_origins VALUES('primary',?,?,?,?)",
                   (s.project, path.name, cat.turns[path.name]["digest"], identity))
        Records(db, cfg, dict(project=s.project), create=True)
        assert db.execute("SELECT binding FROM evidence_spaces WHERE id=?", (rec.sid,)).fetchone()[0].startswith("v2-")
        db.execute("DELETE FROM material_origins")
    assert not verify(s2.catalog("primary"), [q])["verified"]
    approved = reopened.decide(dict(decision="accepted", confirmed=True,
                                    entry_id=entry["id"], request_id="review"))
    assert approved["id"] and reopened.brief()["entries"][0]["state"] == "accepted"


def test_no_layout_alias_overwrite(scoped):
    s = scoped
    path = s.roots["theory"] / "记录.md"
    path.write_text("春季记录", encoding="utf8")
    s.engine.sync_theory()
    cat = s.catalog("theory")
    cat.inspect(path.name)
    s.engine.sync_theory(force_reindex=True)
    with pytest.raises(InputProblem):
        cat.inspect(path.name, "original")
    with pytest.raises(InputProblem):
        cat.validate()


def test_filter_prunes_before_preflight_and_keeps_edition_scope(scoped, monkeypatch):
    from paper_rag.research import reading

    s = scoped
    path, _ = example(s)
    for i in range(80):
        (path.parent / f"其他{i}.md").write_text("没有异议", encoding="utf8")
    title = path.parent / "字面_%.md"
    title.write_text("议事安排", encoding="utf8")
    assert not s.engine.sync_primary().errors
    for query, name, ed in [("试行", "回访", "confirmed"), ("议事", "_%", "original")]:
        cat = s.catalog("primary")
        original = cat.prepare_original
        seen = []
        def observe(rel, parents):
            seen.append(rel)
            return original(rel, parents)
        monkeypatch.setattr(cat, "prepare_original", observe)
        r = reading.search(cat, query=query, doc_filter=name, mode="keyword", rerank=False)
        assert seen == [r["hits"][0]["relative_path"]]
        assert r["hits"][0]["edition"] == ed
        assert reading.search(s.catalog("primary"), query=query, doc_filter="空范围",
                              mode="keyword", rerank=False)["hits"] == []


def test_other_connection_unmount_invalidates_scope_even_before_first_notebook(scoped):
    from paper_rag.studio_db import StudioStore

    s = scoped
    assert s.space is None
    db = StudioStore(s.engine.config.studio_db_path)
    try:
        db.delete_project_references("乙")
        s.ensure()
        # Same path, inode and settings at the next call, but the old grant ended.
        db.delete_project_references(s.project)
        with pytest.raises(InputProblem):
            s.ensure()
        assert s.closed
        reopen(s).ensure()
    finally:
        db.close()


@pytest.mark.parametrize("first", ["sync", "reindex", "replace"])
def test_first_call_after_upgrade_and_idempotent_receipt(scoped, monkeypatch, first):
    import os
    from paper_rag import evidence_store
    from paper_rag.research.tools import _local_notebook

    monkeypatch.setattr(evidence_store, "_volume_uuid", lambda _: "test-volume")
    path, _ = example(scoped)
    with monkeypatch.context() as previous:
        simulate_reboot(previous)
        proxy, real = type(path.stat()), os.fstat
        previous.setattr(os, "fstat", lambda fd: proxy(real(fd)))
        s = reopen(scoped)
        assert not s.engine.sync_primary().errors
        with s.db._lock, s.db._conn as db:
            Records(db, s.engine.config, dict(project=s.project), create=True)
            db.execute("UPDATE evidence_spaces SET binding=?",
                       (evidence_store.binding(s.engine.config, s.project),))
        b, _ = _local_notebook(s, auto_create_title="待复核")
        cat = s.catalog("primary")
        info = cat.inspect(path.name)
        ref = dict(pin(info), quote="只试行了一次。", revision=legacy(s, cat, info))
        ref["proof"] = verify(cat, [ref])["results"][0]["proof"]
        data = dict(title="次数", statement="一次", references=[ref])
        entry = b.propose("claim", data, "a1")
        b.decide(dict(decision="accepted", confirmed=True, entry_id=entry["id"], request_id="h1"))
        if first == "replace":
            with s.db._lock, db:
                Records(db, s.engine.config, dict(project=s.project), create=True)
    if first == "replace":
        changed = path.with_name("替换.txt")
        changed.write_bytes(path.read_bytes() + b"test")
        changed.replace(path)
    assert not s.engine.sync_primary(force_reindex=first == "reindex").errors
    s2 = reopen(s)
    book, _ = _local_notebook(s2, b.book)
    expected = "needs_recheck" if first == "replace" else "accepted"
    assert book.brief()["entries"][0]["state"] == expected
    if first != "reindex":
        assert verify(s2.catalog("primary"), [ref])["verified"] == int(first == "sync")
    assert book.propose("claim", data, "a1")["repeated"]
    with pytest.raises(InputProblem):
        book.propose("claim", dict(data, statement="多次"), "a1")
