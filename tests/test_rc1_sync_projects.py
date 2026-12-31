"""A project operation must not invalidate an admitted sync before its primary write."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event

import pytest
from starlette.testclient import TestClient

from paper_rag import cli, sync_jobs as jobs, sync_locks
from paper_rag.config import load_config
from paper_rag.feedback import InputProblem
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine


@pytest.fixture
def workspace(tmp_path):
    path = _write_test_config(tmp_path)
    with closing(make_engine(path)) as studio, closing(make_engine(path)) as worker:
        alpha = studio.config.primary_dir / "Alpha"
        alpha.mkdir()
        (alpha / "record.txt").write_text("Original primary document.", encoding="utf8")
        (studio.config.theory_dir / "paper.txt").write_text("Sample paper.", encoding="utf8")
        external = tmp_path / "external"
        external.mkdir()
        with TestClient(create_app(engine=studio, trash_dir_override=tmp_path / "trash")) as client:
            yield worker, client, external


def _edit(client, action, status, **data):
    result = client.post("/api/project/" + action, json=data)
    assert result.status_code == status, result.text
    if status == 409:
        assert result.json()["error"] == sync_locks.MUTATION_BUSY


@pytest.mark.parametrize("project", [None, "Alpha"])
def test_project_binding_during_theory_phase(workspace, project):
    engine, client, external = workspace
    cfg = engine.config
    tid, _ = jobs.reserve(engine, source="mcp", kb="all", project=project, request_id="running-1")
    ready, release = Event(), Event()

    def pause(kb, evt):
        if kb == "theory" and evt["substage"] == "parsing":
            ready.set()
            assert release.wait(30)

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(jobs.execute, engine, tid, pause)
        try:
            assert ready.wait(15)
            _edit(client, "rename", 409, old_project="Alpha", new_project="Moved")
            _edit(client, "delete", 409, project="Alpha")
            # A scoped job should not lock out unrelated changes to the project set.
            expected = 200 if project else 409
            _edit(client, "create", expected, project="Beta", apply_template=False)
            _edit(client, "mount", expected, project="External", directory=str(external))
            if project:
                _edit(client, "rename", 200, old_project="Beta", new_project="Gamma")
                _edit(client, "delete", 200, project="External")
                _edit(client, "delete", 200, project="Gamma")
            else:
                for cmd in (["mount-primary", "Extra", str(external)], ["seed-templates", "--project", "New"]):
                    args = cli.build_parser().parse_args(["--config", str(cfg.config_path), *cmd])
                    with pytest.raises(InputProblem, match="正在同步"):
                        args.func(args)
                assert not (cfg.primary_dir / "New").exists()
                assert not (cfg.primary_dir / "Beta").exists()
                assert not load_config(cfg.config_path).mounted_primary_projects
            assert jobs.query(engine, task_id=tid)["task"]["status"] == "running"
        finally:
            release.set()
        future.result(timeout=30)
    result = client.get("/api/sync/jobs?request_id=running-1").json()
    assert result["task"]["status"] == "done"
    assert {k: r["added_count"] for k, r in result["report"].items()} == {"theory": 1, "primary": 1}
    _edit(client, "create", 200, project="After", apply_template=False)


def test_pending_primary_protects_membership_until_interrupted(workspace, monkeypatch):
    engine, client, _ = workspace
    tid, _ = jobs.reserve(engine, source="cli", kb="primary")
    _edit(client, "create", 409, project="New")
    monkeypatch.setattr(jobs, "_START_TIMEOUT", -1)
    assert jobs.query(engine, task_id=tid)["task"]["stage"] == "interrupted"
    _edit(client, "create", 200, project="New", apply_template=False)
    jobs.execute(engine, tid)
    with jobs._db(engine) as db:
        row = db.execute("SELECT claimed,stage FROM jobs WHERE id=?", (tid,)).fetchone()
        assert tuple(row) == (0, "interrupted")


def test_theory_only_does_not_hold_project_membership(workspace):
    engine, client, _ = workspace
    tid, _ = jobs.reserve(engine, source="cli", kb="theory")
    _edit(client, "rename", 200, old_project="Alpha", new_project="New")
    jobs.execute(engine, tid)
    assert jobs.query(engine, task_id=tid)["task"]["status"] == "done"
