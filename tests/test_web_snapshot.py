"""Offline page archives must be attributable, passive, versioned and searchable."""

from pathlib import Path

import pytest
from starlette.testclient import TestClient

from paper_rag.config import add_mounted_primary_project, load_config
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.web_server import create_app
from paper_rag.web_snapshot import MAX_REQUEST
from tests.clipper_support import clipper_headers
from tests.test_rag_pipeline import (
    DeterministicTestEmbedder, DeterministicTestReranker, _write_test_config,
)

SAVE = "/api/clipper/snapshot"
BODY = "关于农业用水分配的公告，片区议事联席会议决定优先修复东干渠。"


@pytest.fixture
def studio(tmp_path: Path):
    cfg = _write_test_config(tmp_path)
    mount = tmp_path / "external"
    mount.mkdir()
    add_mounted_primary_project(cfg, "external", mount)
    engine = DualKnowledgeEngine(
        load_config(cfg), embedder=DeterministicTestEmbedder(), reranker=DeterministicTestReranker()
    )
    engine.seed_primary_project_templates("survey")
    try:
        with TestClient(create_app(engine=engine, trash_dir_override=tmp_path / "trash")) as client:
            yield client, engine
    finally:
        engine.close()


def sample():
    return {
        "kb": "primary", "project": "survey", "sub_kb": "03_政策与档案",
        "sync_mode": "inline",
        "metadata": {"title": "东河公告", "journal": "东河水利局", "published": "2026-04-01"},
        "snapshot": {
            "url": "https://example.org/news?id=3&access_Token=private#secret",
            "tree": {"tag": "article", "focus": True, "children": [
                {"tag": "h1", "children": ["东河公告"], "css": {"font-size": "27px", "color": "url(unsafe)"}},
                {"tag": "p", "children": [BODY, "<script>unsafe()</script>"]},
                {"tag": "img", "alt": "水渠地图"},
                {"tag": "table", "children": [
                    {"tag": "tr", "children": [{"tag": "td", "children": ["累计灌溉面积"]}]}
                ]},
            ]},
        },
    }


@pytest.mark.parametrize("kb", ["theory", "primary"])
def test_capture_index_read_move_and_trash(studio, tmp_path, kb):
    client, engine = studio
    headers = clipper_headers()
    body = sample()
    if kb == "theory":
        body.update(kb=kb, project="", sub_kb="政策研究")
    project = body["project"]
    root = engine.config.primary_dir / project if project else engine.config.theory_dir
    response = client.post(SAVE, headers=headers, json=body)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["kind"] == "snapshot" and data["omitted_images"] == 1
    md = root / data["relative_path"]
    archive = md.with_suffix(".html")
    stored = md.read_text(encoding="utf-8")
    for value in ("东河水利局", "2026-04-01", data["captured_at"], "https://example.org/news?id=3", BODY):
        assert value in stored
    assert "private" not in stored and "#secret" not in stored
    hits = (engine.search_primary("联席会议", project=project, exact_phrase="东干渠", rerank=False)
            if project else engine.search_theory("联席会议", exact_phrase="东干渠", rerank=False))
    assert hits and {hit.relative_path for hit in hits} == {data["relative_path"]}
    args = {"kb": kb, "project": project, "rel_path": data["relative_path"]}
    preview = client.get("/api/file/preview", params=args).json()
    page = client.get(preview["snapshot_url"])
    assert page.content == archive.read_bytes()
    assert "sandbox" in page.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    embedded = client.get(preview["snapshot_url"] + "&embed=1")
    assert embedded.status_code == 200 and embedded.content == archive.read_bytes()
    assert "sandbox" in embedded.headers["content-security-policy"]
    assert "frame-ancestors 'self'" in embedded.headers["content-security-policy"]
    assert "<script" not in page.text and "url(unsafe)" not in page.text
    assert 'font-size:27px' in page.text and "<table>" in page.text and "水渠地图" in page.text
    assert client.get(preview["snapshot_url"] + "&download=1").headers["content-disposition"].startswith("attachment")
    # The same URL and title always retain both dated snapshots, even within one second.
    body["metadata"].pop("published")
    body["snapshot"]["tree"]["children"].append("追加内容")
    second = client.post(SAVE, headers=headers, json=body).json()
    assert second["relative_path"] != data["relative_path"]
    assert "发布时间：未知" in (root / second["relative_path"]).read_text(encoding="utf-8")
    assert "追加内容" not in md.read_text(encoding="utf-8")
    moved = client.post("/api/file/move", json={**args, "target_sub_kb": "归档"}).json()
    assert len(moved["moved_companions"]) == 1 and not archive.exists()
    args["rel_path"] = moved["new_rel_path"]
    assert client.get("/api/file/snapshot", params=args).content == page.content
    assert client.post("/api/file/trash", json=args).is_success
    assert (tmp_path / "trash" / archive.name).is_file()
    assert (tmp_path / "trash" / md.name).is_file()


def test_snapshot_requires_local_extension_and_checks_scope(studio, tmp_path):
    client, engine = studio
    body = sample()
    assert client.post(SAVE, headers={"Origin": clipper_headers()["Origin"]}, json=body).status_code == 403
    headers = clipper_headers()
    assert client.post(SAVE, headers=headers, json={**body, "project": "external"}).status_code == 403
    assert not list((tmp_path / "external").iterdir())
    assert client.post(SAVE, headers=headers, json={**body, "sub_kb": "../other"}).status_code == 400
    assert client.post(SAVE, headers={**headers, "content-length": str(MAX_REQUEST + 1)}, json=body).status_code == 413
    assert client.post(SAVE, headers=headers, json={**body, "local_downloaded_path": "file.pdf"}).status_code == 400
    for url in ("file:///text", "http://127.0.0.1:8765/", "https://user:pass@example.org/"):
        body["snapshot"]["url"] = url
        assert client.post(SAVE, headers=headers, json=body).status_code == 400
    for node in ({"tag":"script"}, {"tag":"input"}, {"tag":"img", "data":"https://example.org/pixel"}):
        body = sample()
        body["snapshot"]["tree"]["children"].append(node)
        assert client.post(SAVE, headers=headers, json=body).status_code == 400
    headers["Origin"] = "chrome-extension://" + "b" * 32
    assert client.post(SAVE, headers=headers, json=sample()).status_code == 403
    assert not list(engine.config.primary_dir.rglob("*.snapshot.*"))


def test_archive_integrity_and_failed_write_rollback(studio, tmp_path, monkeypatch):
    client, engine = studio
    headers = clipper_headers()
    body = {**sample(), "auto_sync": False}
    root = engine.config.primary_dir / "survey"
    with monkeypatch.context() as patch:
        def fail(**kwargs):
            raise OSError("test disk full")
        patch.setattr(engine.studio_store, "upsert_annotation", fail)
        assert client.post(SAVE, headers=headers, json=body).status_code == 400
        assert not list(root.rglob("*.snapshot.*"))
    result = client.post(SAVE, headers=headers, json=body).json()
    md = root / result["relative_path"]
    page = md.with_suffix(".html")
    args = {"kb":"primary", "project":"survey", "rel_path":result["relative_path"]}
    page.write_text("<script>bad()</script>", encoding="utf-8")
    assert client.get("/api/file/snapshot", params=args).status_code == 400
    page.unlink()
    assert client.get("/api/file/snapshot", params=args).status_code == 404
    other = tmp_path / "external.html"
    other.write_text("external", encoding="utf-8")
    try:
        page.symlink_to(other)
    except OSError:
        return
    assert client.get("/api/file/snapshot", params=args).status_code == 404
    assert client.post("/api/file/trash", json=args).is_success
    assert other.read_text(encoding="utf-8") == "external"
