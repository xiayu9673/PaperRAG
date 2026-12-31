"""Synthetic only. Verify reconnect, crash recovery and isolation across sync clients."""

import asyncio
import json
import multiprocessing
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event

import pytest
from starlette.testclient import TestClient

from paper_rag import cli, mcp_server
from paper_rag import sync_jobs as jobs
from paper_rag.feedback import InputProblem
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine


@pytest.fixture
def library(tmp_path):
    with closing(make_engine(_write_test_config(tmp_path))) as engine:
        for name in ("Alpha", "Beta"):
            folder = engine.config.primary_dir / name
            folder.mkdir()
            (folder / "a.txt").write_text("Synthetic record of " + name, encoding="utf8")
        (engine.config.theory_dir / "a.txt").write_text("Synthetic theory.", encoding="utf8")
        yield engine


def _mcp(server, tool, **args):
    reply = asyncio.run(server.call_tool(tool, args))
    blocks = getattr(reply, "content", reply)
    return json.loads(blocks[0].text)


def _wait(engine, tid):
    deadline = time.monotonic() + 20
    while True:
        result = jobs.query(engine, task_id=tid)
        if result["task"]["status"] != "running":
            return result
        assert time.monotonic() < deadline
        time.sleep(0.02)


def test_studio_ack_lost_mcp_and_cli_reconnect(library, monkeypatch, capsys):
    e = library
    entered, release = Event(), Event()
    parse = e._parse_checked
    calls = []

    def block(path, *args, **kwargs):
        calls.append(path)
        entered.set()
        assert release.wait(20)
        return parse(path, *args, **kwargs)

    monkeypatch.setattr(e, "_parse_checked", block)
    monkeypatch.delenv("PAPER_RAG_MCP_READ_ONLY", raising=False)
    monkeypatch.delenv("PAPER_RAG_LOCKED_PROJECT", raising=False)
    with closing(make_engine(e.config.config_path)) as other, TestClient(create_app(engine=e)) as client:
        monkeypatch.setattr(mcp_server, "_engine", other)
        mcp = mcp_server.create_server()
        req = dict(kb="primary", project="Alpha", background=True, request_id="request-01")
        try:
            first = client.post("/api/sync", json=req).json()
            tid = first["task_id"]
            assert not first["reused"] and entered.wait(10)
            second = _mcp(mcp, "sync_knowledge_base", **dict(req, request_id="request-02"))
            assert second["already_running"] and second["reused"] and second["task_id"] == tid
            assert _mcp(mcp, "kb_status", request_id="request-01")["task"]["meta"]["remaining_count"] == 1
            assert client.get("/api/sync/jobs?request_id=request-02").json()["task_id"] == tid
            assert client.get("/api/sync/jobs?task_id=missing").status_code == 404
            assert len(client.get("/api/sync/jobs").json()["tasks"]) == 1
            with pytest.raises(InputProblem), jobs.transfer_guard(other):
                pytest.fail("transfer admitted during a sync")
        finally:
            release.set()
        end = _wait(other, tid)
        assert end["task"]["status"] == "done" and end["report"]["primary"]["searchable_count"] == 1
        assert end["task"]["meta"]["remaining_count"] == 0
        monkeypatch.setattr(jobs, "_inputs", lambda *_: pytest.fail("replaying a receipt rescanned inputs"))
        for replay in (
            _mcp(mcp, "sync_knowledge_base", **req),
            client.post("/api/sync", json=dict(req, background=False)).json(),
        ):
            assert replay["task_id"] == tid and replay["reused"] and not replay["already_running"]
        assert len(calls) == 1 and calls[0].parent.name == "Alpha"
        monkeypatch.setenv("PAPER_RAG_MCP_READ_ONLY", "1")
        readonly = mcp_server.create_server()
        assert _mcp(readonly, "kb_status", task_id=tid)["task"]["status"] == "done"
        assert "sync_knowledge_base" not in {t.name for t in asyncio.run(readonly.list_tools())}
        args = cli.build_parser().parse_args(
            ["--config", str(e.config.config_path), "status", "--request-id", "request-02"]
        )
        assert args.func(args) == 0
        assert json.loads(capsys.readouterr().out)["task_id"] == tid
        with jobs.transfer_guard(other):
            pass


def test_matching_checks_inputs_flags_scope_and_ids(library):
    e = library
    options = dict(source="studio", kb="primary", project="Alpha")
    a, created = jobs.reserve(e, request_id="request01", **options)
    assert created and jobs.reserve(e, **options) == (a, False)
    for change in (dict(project="Beta"), dict(force_reindex=True), dict(kb="all")):
        with pytest.raises(InputProblem, match="编号"):
            jobs.reserve(e, request_id="request01", **dict(options, **change))
        b, new = jobs.reserve(e, **dict(options, **change))
        assert new and b != a
    (e.config.primary_dir / "Alpha" / "a.txt").write_text("Updated.", encoding="utf8")
    assert jobs.reserve(e, **options)[1]
    assert jobs.reserve(e, request_id="request01", **options) == (a, False)
    with pytest.raises(InputProblem):
        jobs.query(e, task_id=a, request_id="request01")
    with pytest.raises(InputProblem):
        jobs.reserve(e, source="mcp", project="Unknown", kb="all")
    assert e.theory_store.stats()["document_count"] == 0


@pytest.mark.parametrize("bad", ["", "a", "../escape", "r" * 65, "含空格 key", 4])
def test_bad_request_key_fails_before_admission(library, bad):
    with pytest.raises(InputProblem):
        jobs.reserve(library, source="cli", request_id=bad)
    assert not jobs.recent(library)


def test_scope_replaced_or_config_switched(library):
    e = library
    folder = e.config.primary_dir / "Alpha"
    tid, _ = jobs.reserve(e, kb="primary", project="Alpha", source="mcp", request_id="named-01")
    folder.rename(folder.with_name("_old"))
    folder.mkdir()
    (folder / "a.txt").write_text("Other content.", encoding="utf8")
    jobs.execute(e, tid)
    assert not jobs.recent(e)
    for opts in (dict(task_id=tid), dict(request_id="named-01")):
        with pytest.raises(InputProblem):
            jobs.query(e, **opts)
    assert e.primary_store.stats()["document_count"] == 0
    cfg = e.config.config_path
    cfg.write_text(cfg.read_text(encoding="utf8").replace("kb/.index", "other/.index"), encoding="utf8")
    with pytest.raises(InputProblem, match="设置"):
        jobs.reserve(e, source="studio")
    assert not (cfg.parent / "other").exists()


def test_setting_changed_while_waiting(library):
    e = library
    tid, _ = jobs.reserve(e, kb="theory", source="mcp")
    cfg = e.config.config_path
    cfg.write_text(cfg.read_text(encoding="utf8").replace("240", "300") + "\n", encoding="utf8")
    jobs.execute(e, tid)
    task = jobs.query(e, task_id=tid)["task"]
    assert task["status"] == "error" and "设置" in task["error"]
    assert not task["meta"]["retryable"]
    assert e.theory_store.stats()["document_count"] == 0
    with pytest.raises(InputProblem, match="设置"):
        jobs.reserve(e, source="studio", retry_task_id=tid)


def test_queued_in_pool_outlives_launch_window(library, monkeypatch):
    e = library
    release = Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(release.wait, 10)
        try:
            tid = jobs.submit(e, kb="theory", source="studio", background=True, executor=pool)["task_id"]
            monkeypatch.setattr(jobs, "_START_TIMEOUT", -1)
            task = jobs.query(e, task_id=tid)["task"]
            assert task["status"] == "running" and task["stage"] == "queued"
            assert jobs.reserve(e, kb="theory", source="mcp") == (tid, False)
            with pytest.raises(InputProblem), jobs.transfer_guard(e):
                pytest.fail("transfer admitted while a job was queued")
        finally:
            release.set()
    assert jobs.query(e, task_id=tid)["task"]["status"] == "done"


def test_unclaimed_and_launch_errors_are_recoverable(library, monkeypatch):
    e = library
    tid, _ = jobs.reserve(e, kb="theory", source="mcp")
    monkeypatch.setattr(jobs, "_START_TIMEOUT", -1)
    assert jobs.query(e, task_id=tid)["task"]["stage"] == "interrupted"
    monkeypatch.setattr(jobs, "_START_TIMEOUT", 60)

    def fail(*args, **kwargs):
        raise OSError("/private/oauth-example")

    monkeypatch.setattr(jobs.subprocess, "Popen", fail)
    with pytest.raises(InputProblem, match="启动"):
        jobs.submit(
            e, kb="primary", project="Alpha", source="cli", request_id="failed-launch", background=True
        )
    receipt = jobs.query(e, request_id="failed-launch")
    assert receipt["task"]["meta"]["retryable"] and "oauth" not in str(receipt)
    assert jobs.submit(e, source="studio", retry_task_id=receipt["task_id"])["primary"]["added_count"] == 1


def _die_on_second(cfg, tid):
    with closing(make_engine(cfg)) as engine:
        parse = engine._parse_checked

        def crash(path, *args, **kwargs):
            if path.name == "c.txt":
                os._exit(41)
            return parse(path, *args, **kwargs)

        engine._parse_checked = crash
        jobs.execute(engine, tid)


@pytest.mark.parametrize("targeted", [False, True])
def test_abrupt_exit_and_retry_of_retry(library, monkeypatch, targeted):
    e = library
    folder = e.config.primary_dir / "Alpha"
    for name in ("b.txt", "c.txt"):
        (folder / name).write_text("Evidence " + name, encoding="utf8")
    parse = e._parse_checked

    def partial(path, *args, **kwargs):
        if path.name != "a.txt":
            raise ValueError("failed to parse")
        return parse(path, *args, **kwargs)

    if targeted:
        monkeypatch.setattr(e, "_parse_checked", partial)
        report = jobs.submit(e, kb="primary", project="Alpha", source="studio", request_id="first-run")
        first = jobs.query(e, request_id="first-run")
        assert report["primary"]["failed_count"] == 2 and first["task"]["status"] == "attention"
        (folder / "z.txt").write_text("Do not retry this extra document.", encoding="utf8")
        tid, _ = jobs.reserve(e, source="cli", retry_task_id=first["task_id"])
    else:
        tid, _ = jobs.reserve(e, source="cli", kb="primary", project="Alpha", force_reindex=True)
    proc = multiprocessing.get_context("spawn").Process(
        target=_die_on_second, args=(e.config.config_path, tid)
    )
    proc.start()
    proc.join(30)
    if proc.is_alive():
        proc.kill()
        proc.join()
    assert proc.exitcode == 41
    task = jobs.query(e, task_id=tid)["task"]
    assert task["stage"] == "interrupted" and task["meta"]["remaining_count"] == 1
    (folder / "d.txt").write_text("Created after the crash, not in this job.", encoding="utf8")
    calls = []

    def record(path, *args, **kwargs):
        calls.append(path.name)
        return parse(path, *args, **kwargs)

    monkeypatch.setattr(e, "_parse_checked", record)
    child, created = jobs.reserve(e, source="mcp", retry_task_id=tid, request_id="try-again")
    assert created
    jobs.execute(e, child)
    assert calls == ["c.txt"]
    assert jobs.query(e, task_id=child)["task"]["status"] == "done"
    assert not jobs.query(e, task_id=tid)["task"]["meta"]["retryable"]
    assert jobs.reserve(e, source="studio", retry_task_id=tid) == (child, False)
    assert e.primary_store.stats()["document_count"] == 3


def test_retention_does_not_clear_live_jobs(library):
    e = library
    jobs.submit(e, source="cli", kb="theory", request_id="old-alias")
    past = jobs.query(e, request_id="old-alias")["task_id"]
    with jobs._db(e, write=True) as db:
        db.execute("UPDATE jobs SET finished=1 WHERE id=?", (past,))
    fresh, _ = jobs.reserve(e, source="cli", kb="theory")
    assert jobs.query(e, task_id=fresh)["task"]["status"] == "running"
    with pytest.raises(InputProblem):
        jobs.query(e, request_id="old-alias")
    assert not (e.config.index_dir / ".sync" / (jobs._job_key(past) + ".lock")).exists()


def test_unscanned_scope_cannot_expand_on_recovery(library):
    e = library
    tid, _ = jobs.reserve(e, source="mcp")
    with jobs._db(e, write=True) as db:
        db.execute("UPDATE jobs SET claimed=1 WHERE id=?", (tid,))
    (e.config.theory_dir / "new.txt").write_text("Added later.", encoding="utf8")
    with pytest.raises(InputProblem, match="目录已变化"):
        jobs.reserve(e, source="cli", retry_task_id=tid)
    assert e.theory_store.stats()["document_count"] == 0


def test_normal_interruption_recovers_postprocessing_not_new_or_deleted(library, monkeypatch):
    e = library
    root = e.config.theory_dir
    extra = root / "old.txt"
    extra.write_text("Old document.", encoding="utf8")
    assert e.sync_theory().added == ["a.txt", "old.txt"]
    for name in ("b.txt", "c.txt", "d.txt"):
        (root / name).write_text("New " + name, encoding="utf8")
    after = e._auto_fill_doc_annotation

    def fail_after_commit(**kwargs):
        if kwargs["rel_path"] == "b.txt":
            raise OSError("Simulated metadata failure")
        return after(**kwargs)

    tid, _ = jobs.reserve(e, kb="theory", source="studio")

    def stop(_, evt):
        if evt.get("file") == "d.txt" and evt["substage"] == "parsing":
            raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(e, "_auto_fill_doc_annotation", fail_after_commit)
        with pytest.raises(KeyboardInterrupt):
            jobs.execute(e, tid, stop)
    assert jobs.query(e, task_id=tid)["task"]["stage"] == "interrupted"
    assert e.theory_store.stats()["document_count"] == 4
    extra.unlink()
    (root / "other.txt").write_text("A later addition.", encoding="utf8")
    report = jobs.submit(e, retry_task_id=tid, source="studio")["theory"]
    assert report["added"] == ["d.txt"] and report["updated"] == ["b.txt"]
    assert not report["deleted"] and not report["errors"]
    assert e.theory_store.stats()["document_count"] == 5


def test_legacy_studio_does_not_finish_another_operation(library):
    app = create_app(engine=library)
    tracker = app.app.state.task_tracker
    original = tracker.start_task(
        "upload", "Test upload", steps=[("save", "Save")], task_id="another-operation"
    )
    with TestClient(app) as client:
        res = client.post("/api/sync", headers={"X-Task-Id": original.task_id}, json={"kb": "theory"})
        assert res.status_code == 200 and res.json()["task_id"] != original.task_id
        assert tracker.get_task(original.task_id)["status"] == "running"
        assert tracker.get_task(res.json()["task_id"])["status"] == "done"
        tracker.finish_task(original.task_id, summary="Finished")


def test_ledger_has_no_plaintext_or_key_material(library):
    e = library
    (e.config.theory_dir / "a.txt").write_text("Sensitive synthetic transcript contents.", encoding="utf8")
    jobs.submit(e, source="studio")
    folder = e.config.index_dir / ".sync"
    assert b"Sensitive synthetic" not in (folder / "jobs.sqlite3").read_bytes()
    data = jobs.recent(e)
    assert all("inputs" not in item and "binding" not in item for item in data)
    assert str(e.config.index_dir) not in json.dumps(data)


def test_ledger_does_not_follow_links(library, tmp_path):
    e = library
    external = tmp_path / "other"
    external.mkdir()
    try:
        (e.config.index_dir / ".sync").symlink_to(external, target_is_directory=True)
    except OSError:
        pytest.skip("requires local link creation privileges")
    with pytest.raises(PermissionError):
        jobs.submit(e, source="studio")
    assert not list(external.iterdir())


@pytest.mark.parametrize("kb", ["theory", "primary"])
def test_searchable_counts_sources_but_preserves_file_receipts(library, kb):
    import hashlib

    from tests.test_rag_pipeline import _make_text_pdf

    folder = library.config.theory_dir if kb == "theory" else library.config.primary_dir / "Alpha"
    pdf = folder / "original.pdf"
    _make_text_pdf(pdf, ["A synthetic paper with ordinary native text."])
    sha = hashlib.sha256(pdf.read_bytes()).hexdigest()
    for suffix in ("ocr", "oxr"):
        (folder / f"original.{suffix}.md").write_text(
            f"> - PaperRAG-PDF-SHA256: {sha}\n\nSynthetic supplement.", encoding="utf8"
        )
    opts = {"kb": kb, "source": "studio"}
    if kb == "primary":
        opts["project"] = "Alpha"
    for ident in ("initial", "incremental"):
        result = jobs.submit(library, request_id=ident, **opts)
        assert not result[kb]["errors"]
        # a.txt is a separate work. The PDF and both sidecars represent one source.
        assert result[kb]["searchable_count"] == 2
        assert jobs.query(library, request_id=ident)["task"]["meta"]["searchable_count"] == 2
    assert result[kb]["skipped_count"] == 4


@pytest.mark.parametrize("light", [True, False])
def test_request_logs_never_follow_backups(library, tmp_path, light):
    import zipfile

    from paper_rag import backup
    from tests.test_v27_restore_identity import archive_path, create, restored

    create_app(engine=library)
    jobs.submit(library, source="studio", request_id="local-only-test")
    with jobs.transfer_guard(library):
        archive = create(library, tmp_path, light)
    with zipfile.ZipFile(archive_path(archive)) as z:
        assert not any(".sync/" in name or "jobs.sqlite3" in name for name in z.namelist())
    with restored(library, archive) as (copy, _):
        with pytest.raises(InputProblem):
            jobs.recent(copy)  # This copy has not been activated yet.
        with jobs.transfer_guard(library):
            backup.activate(library.config, copy.config)
        with pytest.raises(InputProblem):
            jobs.recent(library)
        assert jobs.recent(copy) == []
        with pytest.raises(InputProblem):
            jobs.query(copy, request_id="local-only-test")
