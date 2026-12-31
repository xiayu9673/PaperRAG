"""Studio and CLI edits must not race the writer of the same local index."""

from contextlib import closing
import multiprocessing

import pytest
from starlette.testclient import TestClient

from paper_rag import cli, sync_locks
from paper_rag.config import load_config
from paper_rag.feedback import InputProblem
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine


@pytest.fixture
def desktop(tmp_path):
    with closing(make_engine(_write_test_config(tmp_path))) as engine:
        (engine.config.primary_dir / "Local").mkdir()
        with TestClient(create_app(engine=engine, trash_dir_override=tmp_path / "trash")) as client:
            yield engine, client


def _pause_before_write(config_path, ready, release):
    with closing(make_engine(config_path)) as worker:
        def checkpoint(event):
            if event["substage"] == "writing_db":
                ready.set()
                assert release.wait(40)

        report = worker.sync_primary(project="Mounted", event_cb=checkpoint, force_reindex=True)
        assert not report.errors and report.updated == ["Mounted/source.txt"]


def _busy(client, endpoint, data):
    response = client.post("/api/" + endpoint, json=data)
    assert response.status_code == 409, response.text
    assert response.json()["error"] == sync_locks.MUTATION_BUSY


def test_detached_writer_blocks_unmount_rename_create_and_cli_mount(desktop, tmp_path):
    engine, client = desktop
    external, other = tmp_path / "external", tmp_path / "other"
    external.mkdir()
    other.mkdir()
    path = external / "source.txt"
    path.write_text("Synthetic record.", encoding="utf8")
    cfg = engine.config.config_path
    assert client.post("/api/project/mount", json=dict(project="Mounted", directory=str(external))).is_success
    assert not engine.sync_primary().errors
    rows = engine.primary_store.get_indexed_documents()
    config_before = cfg.read_bytes()
    context = multiprocessing.get_context("spawn")
    ready, release = context.Event(), context.Event()
    proc = context.Process(target=_pause_before_write, args=(cfg, ready, release))
    rename = dict(old_project="Mounted", new_project="Renamed")
    proc.start()
    try:
        assert ready.wait(30)
        _busy(client, "project/rename", rename)
        _busy(client, "project/delete", dict(project="Mounted"))
        _busy(client, "project/create", dict(project="New"))
        _busy(client, "project/mount", dict(project="Additional", directory=str(other)))
        args = cli.build_parser().parse_args(["--config", str(cfg), "mount-primary", "Other", str(other)])
        with pytest.raises(InputProblem, match="正在同步"):
            args.func(args)
        assert engine.primary_store.get_indexed_documents() == rows
        assert cfg.read_bytes() == config_before
        assert not (engine.config.primary_dir / "New").exists()
        # Reads and writes to the other physical index remain usable.
        assert client.get("/api/health").is_success
        assert client.post("/api/subkb/create", json=dict(kb="theory", sub_kb="Notes")).is_success
    finally:
        release.set()
        proc.join(30)
        if proc.is_alive():
            proc.terminate()
            proc.join(5)
    assert proc.exitcode == 0
    assert client.post("/api/project/rename", json=rename).is_success
    assert engine.primary_store.indexed_source(str(path.resolve()))["project"] == "Renamed"
    assert client.post("/api/project/delete", json=dict(project="Renamed")).is_success
    assert not engine.primary_store.get_indexed_documents()
    assert path.read_text(encoding="utf8") == "Synthetic record."
    assert not load_config(cfg).mounted_primary_projects


@pytest.mark.parametrize("kb", ["theory", "primary"])
@pytest.mark.parametrize("owner", ["thread", "kernel"])
def test_busy_index_preserves_files_and_folders_then_accepts_edits(desktop, kb, owner):
    engine, client = desktop
    cfg = engine.config
    root = cfg.theory_dir if kb == "theory" else cfg.primary_dir / "Local"
    (root / "Notes").mkdir()
    (root / "Empty").mkdir()
    path = root / "Notes" / "a.txt"
    path.write_text("Synthetic notes.", encoding="utf8")
    assert not getattr(engine, "sync_" + kb)().errors
    original = engine.get_store(kb).get_indexed_documents()
    scope = dict(kb=kb, project="Local" if kb == "primary" else "")
    file = dict(scope, rel_path="Notes/a.txt", target_sub_kb="Moved")
    rename = dict(scope, old_sub_kb="Notes", new_sub_kb="Archive")
    empty = dict(scope, sub_kb="Empty")
    local = getattr(engine, "_" + kb + "_sync_lock")
    with (local if owner == "thread" else sync_locks.hold(cfg.index_dir, kb)) as acquired:
        assert acquired
        _busy(client, "file/move", file)
        _busy(client, "file/trash", file)
        _busy(client, "subkb/rename", rename)
        _busy(client, "subkb/delete", empty)
        assert not (root / "Moved").exists() and not (root / "Archive").exists()
        assert (root / "Empty").exists() and path.is_file()
        assert engine.get_store(kb).get_indexed_documents() == original
    assert client.post("/api/subkb/delete", json=empty).is_success
    assert client.post("/api/subkb/rename", json=rename).is_success
    assert client.post("/api/file/move", json=dict(file, rel_path="Archive/a.txt")).is_success
    assert client.post("/api/file/trash", json=dict(file, rel_path="Moved/a.txt")).is_success
    assert not (root / "Moved/a.txt").exists()
    assert not engine.get_store(kb).get_indexed_documents()


def test_cli_mount_releases_lock_before_optional_sync(tmp_path, monkeypatch):
    cfg = _write_test_config(tmp_path)
    outside = tmp_path / "external"
    outside.mkdir()
    (outside / "a.txt").write_text("External synthetic record.", encoding="utf8")
    args = cli.build_parser().parse_args(["--config", str(cfg), "mount-primary", "Mounted", str(outside), "--sync"])
    monkeypatch.setattr(cli, "DualKnowledgeEngine", lambda conf: make_engine(conf.config_path))
    original = cli.sync_jobs.submit

    def submit(engine, **kwargs):
        with sync_locks.hold(engine.config.index_dir, "primary") as available:
            assert available
        return original(engine, **kwargs)

    monkeypatch.setattr(cli.sync_jobs, "submit", submit)
    assert args.func(args) == 0
    with closing(make_engine(cfg)) as engine:
        assert len(engine.primary_store.get_indexed_documents("Mounted")) == 1
