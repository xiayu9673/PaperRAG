"""Direct, local extension access without a per-browser credential."""

from pathlib import Path, PurePosixPath, PureWindowsPath
import sqlite3

import pytest
from starlette.testclient import TestClient

from paper_rag.clipper import unpacked_clipper_origin
from paper_rag.config import load_config
from paper_rag.web_server import create_app
from tests.clipper_support import clipper_headers
from tests.test_rag_pipeline import _write_test_config

TARGETS = "/api/clipper/targets"


@pytest.mark.parametrize(("directory", "extension_id"), [
    (PurePosixPath("/Applications/PaperRAG/browser_extension"), "kafdeabogamkamjhlfhaegnkhmfjdnmd"),
    (PureWindowsPath(r"d:\知识库\browser_extension"), "aamkhboopmchojniomhlpegnagpeiffo"),
    (PureWindowsPath(r"D:\知识库\browser_extension"), "aamkhboopmchojniomhlpegnagpeiffo"),
])
def test_platform_native_path_encoding(directory, extension_id):
    assert unpacked_clipper_origin(directory) == "chrome-extension://" + extension_id


def test_clean_install_and_upgrade_connect_directly(tmp_path: Path):
    cfg = load_config(_write_test_config(tmp_path))
    original = cfg.config_path.read_bytes()
    with TestClient(create_app(config=cfg)) as client:
        assert client.post(TARGETS, headers=clipper_headers()).json()["ok"]
        assert client.post("/api/clipper/pair", json={}).status_code == 404
        assert client.post("/api/settings/clipper", json={"action": "issue"}).status_code == 404
        response = client.post("/api/clipper/import", headers=clipper_headers(), json={
            "metadata": {"title": "直接采集测试"}, "auto_sync": False,
        })
        assert response.is_success
        document = cfg.theory_dir / response.json()["relative_path"]
        assert document.exists()
    with sqlite3.connect(cfg.studio_db_path) as conn:
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='clipper_devices'").fetchone() is None
        # An upgraded installation can retain its old table. It must no longer be queried.
        conn.execute("CREATE TABLE clipper_devices (obsolete_column TEXT)")
        conn.execute("INSERT INTO clipper_devices VALUES ('legacy')")
    conn.close()
    with TestClient(create_app(config=cfg)) as client:
        assert client.post(TARGETS, headers=clipper_headers()).is_success
        stale = {**clipper_headers(), "X-PaperRAG-Token": "stale"}
        assert client.post(TARGETS, headers=stale).is_success
        assert document.exists() and cfg.config_path.read_bytes() == original


@pytest.mark.parametrize("endpoint", [TARGETS, "/api/clipper/import", "/api/clipper/snapshot"])
def test_only_this_extension_can_use_clipper_routes(tmp_path, endpoint):
    cfg = load_config(_write_test_config(tmp_path))
    headers = clipper_headers()
    with TestClient(create_app(config=cfg)) as client:
        pf = client.options(endpoint, headers={"Origin": headers["Origin"]})
        assert pf.status_code == 204
        assert pf.headers["access-control-allow-origin"] == headers["Origin"]
        for origin in ("null", "http://testserver", "https://example.org", "http://localhost:9001",
                       "chrome-extension://" + "a" * 32, "chrome-extension://invalid", ""):
            wrong = {**headers, "Origin": origin, "X-PaperRAG-Token": "stale"}
            for response in (client.options(endpoint, headers=wrong), client.post(endpoint, headers=wrong)):
                assert response.status_code == 403
                assert "access-control-allow-origin" not in response.headers
        for partial in ({}, {"X-PaperRAG-Clipper": "1"}, {"Origin": headers["Origin"]},
                        {**headers, "X-PaperRAG-Clipper": "0"}):
            assert client.post(endpoint, headers=partial).status_code == 403
        duplicate = [*headers.items(), ("Origin", headers["Origin"])]
        assert client.post(endpoint, headers=duplicate).status_code == 400
        assert client.post("/api/clipper/reveal-extension", headers=headers).status_code == 403
        assert not list(cfg.theory_dir.rglob("*.md"))
