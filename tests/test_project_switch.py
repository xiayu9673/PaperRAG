"""Use disposable projects with identical relative paths to exercise stale writes."""
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from paper_rag.config import add_mounted_primary_project
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine


@pytest.fixture
def desktop(tmp_path):
    engine = make_engine(_write_test_config(tmp_path))
    try:
        for project in ("First", "Second"):
            engine.seed_primary_project_templates(project)
            (engine.config.primary_dir / project / "same.txt").write_text(project, "utf8")
        with TestClient(create_app(engine=engine, trash_dir_override=tmp_path / "trash")) as client:
            yield engine, client
    finally:
        engine.close()


def identity(client, name):
    projects = client.get("/api/overview").json()["primary"]["projects"]
    return next(p["project_ref"] for p in projects if p["project"] == name)


def reject_writes(client, project, **extra):
    data = dict(kb="primary", project=project, **extra)
    expected = 409 if "project_ref" in data else 400
    assert client.put("/api/annotations", json=dict(data, relative_path="same.txt", note="wrong")).status_code == expected
    assert client.post("/api/gaps", json=dict(data, title="wrong")).status_code == expected
    assert client.put("/api/subkb/settings", json=dict(data, sub_kb="test", description="wrong")).status_code == expected
    assert not client.post("/api/subkb/create", json=dict(data, sub_kb="test")).is_success
    assert not client.post("/api/file/upload", data=data, files={"files": ("bad.txt", b"wrong")}).is_success


def test_stale_writes_and_same_path(desktop):
    engine, client = desktop
    first, second = (identity(client, p) for p in ("First", "Second"))
    assert first and second and first != second
    for name in ("", "removed"):
        reject_writes(client, name)
    reject_writes(client, "Second", project_ref=first)
    stale = dict(kb="primary", project="Second", project_ref=first, rel_path="same.txt")
    for endpoint in ("file/move", "file/trash", "subkb/delete", "subkb/rename",
                     "ai/summarize-doc", "ai/summarize-batch", "file/local-ocr", "file/oxr-parse"):
        assert client.post("/api/" + endpoint, json=stale).status_code == 409, endpoint
    assert client.post("/api/project/rename", json=dict(old_project="Second", new_project="Third",
                                                       project_ref=first)).status_code == 409
    assert client.post("/api/project/delete", json=dict(project="Second", project_ref=first)).status_code == 409
    assert client.put("/api/annotations", json=dict(kb="primary", project="Second", rel_path="missing.txt",
                                                    note="gone")).status_code == 400
    assert not engine.studio_store.list_gaps()
    assert not (engine.config.primary_dir / "Second" / "test").exists()
    assert not (engine.config.primary_dir / "Second" / "bad.txt").exists()
    for project, ref in (("First", first), ("Second", second)):
        scope = dict(kb="primary", project=project, project_ref=ref)
        assert client.put("/api/annotations", json=dict(scope, relative_path="same.txt",
                          reading_note=project, tags=[project])).is_success
        assert client.post("/api/gaps", json=dict(scope, title=project)).is_success
    for project, ref in (("First", first), ("Second", second)):
        scope = dict(kb="primary", project=project)
        preview = client.get("/api/file/preview", params=dict(scope, rel_path="same.txt")).json()
        assert preview["project_ref"] == ref
        assert preview["annotation"]["reading_note"] == project
        assert preview["annotation"]["tags"] == [project]
        assert [g["title"] for g in client.get("/api/gaps", params=scope).json()["gaps"]] == [project]


def test_old_form_cannot_write_into_reused_mount(desktop, tmp_path: Path):
    engine, client = desktop
    folder = tmp_path / "outside"
    folder.mkdir()
    original = folder / "same.txt"
    original.write_text("unchanged", "utf8")
    name = "External"
    add_mounted_primary_project(engine.config.config_path, name, folder)
    old = identity(client, name)
    assert client.post("/api/project/delete", json={"project": name}).is_success
    reject_writes(client, name)
    add_mounted_primary_project(engine.config.config_path, name, folder)
    new = identity(client, name)
    assert new and old != new
    reject_writes(client, name, project_ref=old)
    assert not engine.studio_store.list_gaps(kb="primary", project=name)
    assert not engine.studio_store.get_annotation("primary", "same.txt", name)["note"]
    assert client.put("/api/annotations", json=dict(kb="primary", project=name, relative_path="same.txt",
                      project_ref=new, note="new")).is_success
    assert original.read_text("utf8") == "unchanged"
