"""Cross-process index coordination, retry isolation and durable per-file progress."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import hashlib
import multiprocessing
import os
import sqlite3
import threading
import zipfile

import pytest

from paper_rag import indexer
from paper_rag.sync_locks import hold
from tests.test_rag_pipeline import _make_text_pdf, _write_test_config
from tests.test_review_pipeline import make_engine
from tests.test_v27_restore_identity import archive_path, create, restored


@pytest.fixture(params=["theory", "primary"])
def library(tmp_path, request):
    kb = request.param
    with closing(make_engine(_write_test_config(tmp_path))) as engine:
        folder = engine.config.theory_dir if kb == "theory" else engine.config.primary_dir / "Alpha"
        folder.mkdir(exist_ok=True)
        yield engine, kb, getattr(engine, "sync_" + kb), folder, "" if kb == "theory" else "Alpha/"


def _write(folder, name, value="Synthetic field record."):
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf8")
    return path


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _count_embeddings(engine, count):
    original = engine.embedder.embed_documents

    def encode(texts):
        with count.get_lock():
            count.value += 1
        return original(texts)

    engine.embedder.embed_documents = encode


def _writer(cfg, kb, paused=None, release=None, count=None):
    with closing(make_engine(cfg)) as engine:
        if count is not None:
            _count_embeddings(engine, count)

        def event(evt):
            if paused is None and evt["substage"] == "file_done" and evt["success"]:
                os._exit(27)  # Real exit between two writes. No Python cleanup.
            if evt["substage"] == "writing_db" and paused is not None:
                paused.set()
                assert release.wait(45)

        assert not getattr(engine, "sync_" + kb)(force_reindex=True, event_cb=event).errors


def _join(child):
    child.join(30)
    if child.is_alive():
        child.terminate()
        child.join(5)
        pytest.fail("the synthetic writer did not exit")


def test_second_process_waits_before_preflight_then_reuses_committed_rows(library, monkeypatch):
    engine, kb, sync, folder, prefix = library
    _write(folder, "a.txt")
    context = multiprocessing.get_context("spawn")
    paused, release = context.Event(), context.Event()
    queued, preflight = threading.Event(), threading.Event()
    original = engine._preflight_embedding_model

    def observe(*args, **kwargs):
        preflight.set()
        return original(*args, **kwargs)

    def event(evt):
        if evt["substage"] == "queued":
            queued.set()

    monkeypatch.setattr(engine, "_preflight_embedding_model", observe)
    count = context.Value("i", 0)
    _count_embeddings(engine, count)
    child = context.Process(target=_writer, args=(engine.config.config_path, kb, paused, release, count))
    child.start()
    try:
        with ThreadPoolExecutor(1) as pool:
            try:
                assert paused.wait(30)
                waiter = pool.submit(sync, event_cb=event)
                assert queued.wait(10) and not preflight.is_set()
                other = "primary" if kb == "theory" else "theory"
                with hold(engine.config.index_dir, other) as free:
                    assert free
            finally:
                release.set()
            report = waiter.result(timeout=30)
    finally:
        _join(child)
    assert child.exitcode == 0 and preflight.is_set() and count.value == 1
    assert not report.errors and report.skipped == 1 and report.searchable == {prefix + "a.txt"}


def test_process_exit_releases_lock_and_force_resume_does_not_recompute(library, monkeypatch):
    engine, kb, sync, folder, prefix = library
    a, b = _write(folder, "a.txt"), _write(folder, "b.txt")
    # Both rows already exist with the very same bytes before the interrupted
    # rebuild. Only the first one will have a receipt from that rebuild.
    assert not sync().errors
    child = multiprocessing.get_context("spawn").Process(target=_writer, args=(engine.config.config_path, kb))
    child.start()
    _join(child)
    assert child.exitcode == 27
    with hold(engine.config.index_dir, kb) as free:
        assert free
    events = []
    original = engine._parse_checked
    parsed = []

    def observe(path, *args, **kwargs):
        parsed.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(engine, "_parse_checked", observe)
    report = sync(force_reindex=True, completed_files={prefix + a.name: _digest(a)}, event_cb=events.append)
    assert parsed == [b]
    assert report.skipped == 1 and report.updated == [prefix + b.name] and not report.errors
    scan, done = (e for e in events if e["substage"] in ("scanning", "file_done"))
    assert (scan["file_total"], scan["skipped"], scan["searchable_count"], scan["failed_count"]) == (1, 1, 1, 0)
    assert done["success"] and done["file_hash"] == _digest(b) and done["searchable_count"] == 2


@pytest.mark.parametrize("force", [True, False])
def test_durable_progress_includes_failures_after_write_and_counts_skips(library, monkeypatch, force):
    engine, kb, sync, folder, prefix = library
    _write(folder, "old.txt")
    assert not sync().errors
    files = [_write(folder, name) for name in ("a.txt", "b.txt", "c.txt")]
    store = engine.get_store(kb)
    events = []
    original = store.upsert_document

    def write(**kwargs):
        if kwargs["relative_path"] == "b.txt":
            raise OSError("synthetic failure")
        return original(**kwargs)

    def last_step(**kwargs):
        if kwargs["rel_path"] == "c.txt":
            raise ValueError("synthetic metadata failure")

    def event(evt):
        if evt["substage"] == "file_done" and evt["success"]:
            assert store.indexed_source(str(files[0].resolve()))["file_hash"] == evt["file_hash"]
        events.append(evt)

    with monkeypatch.context() as failing:
        failing.setattr(store, "upsert_document", write)
        failing.setattr(engine, "_propagate_derived_metadata", last_step)
        report = sync(event_cb=event)
    assert [e["file"] for e in report.errors] == [prefix + f.name for f in files[1:]]
    scan, *done = [e for e in events if e["substage"] in ("scanning", "file_done")]
    assert (scan["file_total"], scan["skipped"], scan["searchable_count"], scan["failed_count"]) == (3, 1, 1, 0)
    assert [(e["file_index"], e["file_total"], e["success"], e["searchable_count"], e["failed_count"])
            for e in done] == [(1, 3, True, 2, 0), (2, 3, False, 2, 1), (3, 3, False, 3, 2)]
    assert [(e["file"], e["file_hash"]) for e in done] == [(prefix + f.name, _digest(f)) for f in files]

    # Both the failed commit and the failed post-processing must run again.
    # A successful SQL upsert of c.txt was not a completion receipt.
    receipts = {e["file"]: e["file_hash"] for e in done if e["success"]}
    retry = sync(force_reindex=force, only_files={err["file"] for err in report.errors}, completed_files=receipts)
    assert not retry.errors and not retry.skipped
    assert retry.added == [prefix + "b.txt"] and retry.updated == [prefix + "c.txt"]


def test_retry_selects_only_named_sources_and_cannot_prune_or_finish_migration(library, monkeypatch):
    engine, kb, sync, folder, prefix = library
    name = "附录/a.txt"
    target = _write(folder, name)
    other = _write(folder, "other.txt")
    missing = _write(folder, "gone.txt")
    if kb == "primary":
        _write(folder.parent / "Beta", name)
    assert not sync().errors
    store = engine.get_store(kb)
    marker = "physical_page_overlap" + (":Alpha" if kb == "primary" else "")
    store.set_meta(marker, "old")
    before = store.get_indexed_documents()
    missing.unlink()
    other.write_text("Do not reindex this.", encoding="utf8")
    target.write_text("Changed.", encoding="utf8")
    _write(folder, "later.txt")
    observed = []
    original = indexer.compute_file_sha256

    def digest(path):
        observed.append(path)
        return original(path)

    def fail(*args, **kwargs):
        pytest.fail("a partial retry attempted a full-library operation")

    monkeypatch.setattr(indexer, "compute_file_sha256", digest)
    monkeypatch.setattr(engine.studio_store, "prune_automatic_metadata", fail)
    monkeypatch.setattr(engine.studio_store, "prune_unused_templates", fail)
    monkeypatch.setattr(store, "clear_all", fail)
    events = []
    report = sync(only_files={prefix + name, prefix + missing.name}, force_reindex=True, event_cb=events.append)
    assert set(observed) == {target}
    assert report.updated == [prefix + name] and report.searchable == {prefix + name}
    assert not (report.deleted or report.skipped or report.added or report.model_reset)
    assert [err["file"] for err in report.errors] == [prefix + missing.name]
    assert next(e for e in events if e["substage"] == "scanning")["failed_count"] == 1
    after = store.get_indexed_documents()
    assert before.keys() == after.keys()
    assert [path for path in before if before[path] != after[path]] == [str(target.resolve())]
    assert store.get_meta(marker) == "old"
    assert not sync(only_files=set(), force_reindex=True).errors
    assert store.get_indexed_documents() == after


@pytest.mark.parametrize("change", ["name", "dimension_after_embedding"])
def test_retry_refuses_known_and_late_model_mismatch_without_reset(library, change):
    engine, kb, sync, folder, prefix = library
    _write(folder, "a.txt")
    _write(folder, "b.txt")
    assert not sync().errors
    store = engine.get_store(kb)
    before = store.get_indexed_documents()
    if change == "name":
        engine.embedder.model_name += "-different"
    else:
        engine.embedder._dim += 1  # This embedder does not advertise dim before inference.
    with pytest.raises(RuntimeError, match="was indexed with model"):
        sync(only_files={prefix + "a.txt"}, force_reindex=True)
    assert store.get_indexed_documents() == before and not store.incomplete_documents()


@pytest.mark.parametrize("change", ["source", "receipt", "legacy_write", "incomplete", "rechunk", "missing"])
def test_force_resume_requires_same_live_bytes_settings_and_complete_rows(library, change):
    engine, kb, sync, folder, prefix = library
    src = _write(folder, "a.txt", "Synthetic material. " * 40)
    key = prefix + src.name
    events = []
    assert not sync(force_reindex=True, event_cb=events.append).errors
    receipts = {e["file"]: e["file_hash"] for e in events if e["substage"] == "file_done" and e["success"]}
    assert receipts == {key: _digest(src)}
    store = engine.get_store(kb)
    if change == "source":
        src.write_text("Replacement", encoding="utf8")
    elif change == "receipt":
        receipts[key] = "wrong"
    elif change == "legacy_write":
        with closing(sqlite3.connect(store.db_path)) as old, old:
            old.execute("UPDATE documents SET indexed_at=indexed_at")
    elif change == "incomplete":
        with store._conn:
            store._conn.execute("DELETE FROM chunks_fts")
    elif change == "rechunk":
        attr = kb + "_chunking"
        setattr(engine.config, attr, replace(getattr(engine.config, attr), chunk_overlap=5))
    else:
        assert store.delete_document_by_source(str(src.resolve()))
        assert not store._conn.execute("SELECT 1 FROM document_index_settings").fetchall()
    report = sync(force_reindex=True, completed_files=receipts)
    assert not report.errors and not report.skipped and report.updated + report.added == [key]
    assert sync().skipped == 1


def test_changed_chunking_rebuilds_affected_documents_and_legacy_cache_is_optional(library):
    engine, kb, sync, folder, prefix = library
    src = _write(folder, "a.txt", "Synthetic material. " * 40)
    assert not sync().errors
    attr = kb + "_chunking"
    setattr(engine.config, attr, replace(getattr(engine.config, attr), chunk_size=100))
    assert sync().updated == [prefix + src.name]
    store = engine.get_store(kb)
    with store._conn:
        store._conn.execute("DELETE FROM document_index_settings")
    assert sync().skipped == 1
    assert sync(force_reindex=True, completed_files={prefix + src.name: _digest(src)}).updated == [prefix + src.name]


def test_long_pdf_force_resume_uses_its_own_receipt_before_migration_finishes(library):
    engine, kb, sync, folder, prefix = library
    src = folder / "a.pdf"
    _make_text_pdf(src, ["Long synthetic page of published material."] * 5)
    engine.config.parsing = replace(engine.config.parsing, long_pdf_threshold_pages=3)
    key = prefix + src.name
    assert not sync(force_reindex=True, only_files={key}).errors
    done = {key: _digest(src)}
    assert sync(force_reindex=True, completed_files=done).skipped == 1
    engine.config.parsing = replace(engine.config.parsing, pdf_batch_pages=5)
    assert sync(force_reindex=True, completed_files=done).updated == [key]


def test_backup_excludes_local_receipts_and_tracks_settings_after_restore(library, tmp_path):
    from paper_rag.web_server import create_app

    engine, kb, sync, folder, prefix = library
    create_app(engine=engine)  # Install the normal Studio schema for backup.
    _write(folder, "a.txt")
    assert not sync().errors
    archive = create(engine, tmp_path, False)
    with zipfile.ZipFile(archive_path(archive)) as z:
        assert not any("document_index_settings" in name for name in z.namelist())
        assert engine.sync_index_signature(kb, pdf=False).encode() not in z.read(f"records/{kb}/meta")
    with restored(engine, archive) as (copy, _):
        again = getattr(copy, "sync_" + kb)
        assert again().skipped == 1
        attr = kb + "_chunking"
        setattr(copy.config, attr, replace(getattr(copy.config, attr), chunk_overlap=11))
        assert again().updated == [prefix + "a.txt"]


def test_bad_ocr_pair_and_missing_targets_stay_retryable_without_path_escape(library, tmp_path):
    engine, kb, sync, folder, prefix = library
    outside = _write(tmp_path, "outside.txt")
    side = _write(folder, "a.ocr.md", "> - PaperRAG-PDF-SHA256: " + "0" * 64)
    requested = {prefix + side.name, prefix + "../outside.txt", str(outside)}
    report = sync(only_files=requested, force_reindex=True)
    assert {error["file"] for error in report.errors} == requested
    assert not report.added and not engine.get_store(kb).get_indexed_documents()
    if kb == "primary":
        wrong = sync(project="Missing", only_files={"Missing/a.txt"})
        assert [e["file"] for e in wrong.errors] == ["Missing/a.txt"]


def test_failure_to_commit_settings_rolls_back_chunks_and_signature_together(library):
    engine, kb, sync, folder, prefix = library
    src = _write(folder, "a.txt")
    assert not sync().errors
    store = engine.get_store(kb)
    before = store.get_indexed_documents(with_settings=True)
    # Abort at the end of upsert, after chunks and FTS rows have been written.
    store._conn.execute("""
        CREATE TEMP TRIGGER abort_signature BEFORE INSERT ON document_index_settings
        WHEN NEW.signature <> '' BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END
    """)
    _write(folder, src.name, "New document.")
    report = sync()
    assert [e["file"] for e in report.errors] == [prefix + src.name]
    assert store.get_indexed_documents(with_settings=True) == before
    assert not store.incomplete_documents()
    assert store._conn.execute("SELECT content FROM chunks").fetchone()[0] == "Synthetic field record."


def test_retrying_ocr_text_does_not_modify_unselected_parent(library):
    engine, kb, sync, folder, prefix = library
    pdf = folder / "paper.pdf"
    _make_text_pdf(pdf, ["Synthetic parent PDF text."])
    header = "> - PaperRAG-PDF-SHA256: " + _digest(pdf) + "\n\n"
    side = _write(folder, "paper.ocr.md", header + "First scan.")
    assert not sync().errors
    project = prefix.rstrip("/")
    engine.studio_store.set_metadata_probed(kb=kb, relative_path=pdf.name, project=project, probed=True)
    before = engine.studio_store.get_annotation(kb, pdf.name, project)
    _write(folder, side.name, header + "A new scan.")
    report = sync(only_files={prefix + side.name})
    assert not report.errors and report.updated == [prefix + side.name]
    assert engine.studio_store.get_annotation(kb, pdf.name, project) == before
