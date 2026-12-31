"""Recover the OCR output produced by this sync, never a later same-name file."""

from contextlib import closing
import hashlib
import multiprocessing
import os

import pytest

from paper_rag import sync_jobs as jobs
from tests.test_p2_web import _make_scanned_pdf_bytes
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine


def _recognize(images):
    return ["合成扫描件正文和唯一检索词 SYNTHOCR795，核对识别结果。"] * len(images)


@pytest.fixture(params=("theory", "primary"))
def scan(tmp_path, request):
    cfg = _write_test_config(tmp_path)
    with cfg.open("a", encoding="utf8") as f:
        f.write("\n[parsing]\nauto_local_ocr_enabled=true\nauto_local_ocr_min_chars_per_page=10\n")
    kb = request.param
    with closing(make_engine(cfg)) as engine:
        engine._auto_ocr_fn = _recognize
        base = engine.config.theory_dir if kb == "theory" else engine.config.primary_dir / "Alpha"
        folder = base / "Sources"
        folder.mkdir(parents=True)
        pdf = folder / "study.1.PDF"
        pdf.write_bytes(_make_scanned_pdf_bytes(1))
        yield engine, kb, pdf, pdf.with_suffix(".ocr.md")


def _fail_output_write(scan, monkeypatch):
    engine, kb, _, _ = scan
    store = engine.get_store(kb)
    write = store.upsert_document

    def fail(**kwargs):
        if kwargs["relative_path"].endswith(".ocr.md"):
            raise OSError("synthetic write failure")
        return write(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(store, "upsert_document", fail)
        result = jobs.submit(engine, source="studio", kb=kb, request_id="first")
    assert result[kb]["failed_count"] == 1 and result[kb]["searchable_count"] == 0
    task = jobs.query(engine, request_id="first")["task"]
    assert task["status"] == "attention" and task["meta"]["retryable"]
    return task["task_id"]


def _check_resumed(scan, tid):
    engine, kb, pdf, side = scan
    before = pdf.read_bytes(), side.read_bytes(), side.stat().st_mtime_ns
    (pdf.parent / "later.txt").write_text("This other file is out of scope.", encoding="utf8")
    with closing(make_engine(engine.config.config_path)) as fresh:
        fresh._auto_ocr_fn = lambda _: pytest.fail("must not run OCR again")
        report = jobs.submit(fresh, source="cli", retry_task_id=tid, request_id="recovered")[kb]
        assert not report["errors"] and not report["warnings"] and report["searchable_count"] == 1
        assert jobs.query(fresh, request_id="recovered")["task"]["status"] == "done"
        assert fresh.get_store(kb).stats()["document_count"] == 2
        hits = getattr(fresh, "search_" + kb)("SYNTHOCR795", mode="keyword", rerank=False)
        assert any("SYNTHOCR795" in h.content and h.relative_path.endswith(".ocr.md") for h in hits)
    assert (pdf.read_bytes(), side.read_bytes(), side.stat().st_mtime_ns) == before


def test_retry_after_sidecar_write_failure(scan, monkeypatch):
    _check_resumed(scan, _fail_output_write(scan, monkeypatch))


def _die_on_publication(cfg, tid):
    from paper_rag import scan_proof

    def stop(*args):
        os._exit(42)  # OCR rename completed, neither document written to the index yet.

    scan_proof.store_ocr = stop
    with closing(make_engine(cfg)) as engine:
        engine._auto_ocr_fn = _recognize
        jobs.execute(engine, tid)


def test_retry_after_process_exit_before_pdf_commit(scan):
    engine, kb, _, side = scan
    tid, _ = jobs.reserve(engine, source="mcp", kb=kb, force_reindex=True)
    proc = multiprocessing.get_context("spawn").Process(
        target=_die_on_publication, args=(engine.config.config_path, tid)
    )
    proc.start()
    proc.join(40)
    if proc.is_alive():
        proc.kill()
        proc.join()
    assert proc.exitcode == 42 and side.is_file()
    assert jobs.query(engine, task_id=tid)["task"]["stage"] == "interrupted"
    assert not engine.get_store(kb).get_indexed_documents()
    _check_resumed(scan, tid)


def test_upgrade_preserves_queued_job_and_completed_pair(scan, monkeypatch):
    engine, kb, pdf, _ = scan
    (pdf.parent / "z.txt").write_text("Another source.", encoding="utf8")
    tid, _ = jobs.reserve(engine, source="cli", kb=kb, request_id="before-upgrade")
    with jobs._db(engine, write=True) as db:
        db.execute("DROP TABLE auto_ocr")
        db.execute("PRAGMA user_version=1")

    def interrupt(_, event):
        if event.get("file", "").endswith("z.txt") and event["substage"] == "parsing":
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        jobs.execute(engine, tid, interrupt)
    assert jobs.query(engine, request_id="before-upgrade")["task"]["stage"] == "interrupted"
    parse = engine._parse_checked

    def parse_remaining(path, *args, **kwargs):
        assert path.name == "z.txt"
        return parse(path, *args, **kwargs)

    monkeypatch.setattr(engine, "_parse_checked", parse_remaining)
    report = jobs.submit(engine, source="studio", retry_task_id=tid)[kb]
    assert not report["errors"] and report["skipped_count"] == 1
    assert report["searchable_count"] == 2


@pytest.mark.parametrize("replace", ("pdf", "side", "missing"))
def test_retry_requires_both_versions_and_keeps_receipts(scan, monkeypatch, replace):
    engine, kb, pdf, side = scan
    tid = _fail_output_write(scan, monkeypatch)
    before = engine.get_store(kb).get_indexed_documents()
    source, output = pdf.read_bytes(), side.read_bytes()
    if replace == "pdf":
        pdf.write_bytes(_make_scanned_pdf_bytes(2))
    elif replace == "side":
        side.write_bytes(output + b"changed")  # Header still identifies the right PDF.
    else:
        side.unlink()
    report = jobs.submit(engine, source="cli", retry_task_id=tid, request_id="again")[kb]
    assert report["failed_count"] == 1 and report["searchable_count"] == 0
    assert engine.get_store(kb).get_indexed_documents() == before
    if replace == "pdf":
        pdf.write_bytes(source)
    else:
        side.write_bytes(output)
    _check_resumed(scan, jobs.query(engine, request_id="again")["task_id"])


def test_unknown_later_sidecar_cannot_clear_warning_or_enter_index(scan, monkeypatch):
    engine, kb, pdf, side = scan
    tid, _ = jobs.reserve(engine, source="studio", kb=kb)
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise OSError("synthetic failure before OCR")

        patch.setattr(engine, "_parse_checked", fail)
        jobs.execute(engine, tid)
    assert not side.exists()
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    side.write_text(f"> - PaperRAG-PDF-SHA256: {digest}\n\nLater independent transcript.", encoding="utf8")
    report = jobs.submit(engine, source="cli", retry_task_id=tid, request_id="retry")[kb]
    assert report["warnings"] and not report["searchable_count"]
    assert jobs.query(engine, request_id="retry")["task"]["status"] == "attention"
    assert not engine.get_store(kb).indexed_source(str(side.resolve()))
