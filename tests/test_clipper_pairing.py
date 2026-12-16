"""End-to-end API tests with disposable configs, databases and browser identities."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from paper_rag import clipper_pairing
from paper_rag.config import load_config
from paper_rag.web_server import create_app
from tests.clipper_support import EXT_ORIGIN, STUDIO, paired_headers, studio_action
from tests.test_rag_pipeline import _write_test_config

EXT = {"Origin": EXT_ORIGIN}
OTHER = "chrome-extension://" + "b" * 32
PAIR = "/api/clipper/pair"
TARGETS = "/api/clipper/targets"
IMPORT = "/api/clipper/import"


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.delenv("PAPER_RAG_CLIPPER_TOKEN", raising=False)
    return load_config(_write_test_config(tmp_path))


@pytest.fixture
def client(config):
    with TestClient(create_app(config=config)) as session:
        yield session


def redeem(client, code, origin=EXT_ORIGIN):
    return client.post(PAIR, headers={"Origin": origin}, json={"code": code})


def test_only_studio_can_manage_and_only_paired_extensions_can_import(client, config):
    for origin in ("", "null", "https://example.org", "http://localhost:9001", EXT_ORIGIN):
        headers = {"Origin": origin} if origin else {}
        for action in ("status", "issue", "cancel", "revoke"):
            assert client.post(STUDIO, headers=headers, json={"action": action}).status_code == 403
    for origin in ("http://testserver", "null", "https://example.org", "chrome-extension://invalid"):
        assert redeem(client, "12345678", origin).status_code == 403
    assert client.post(PAIR, json={"code": "12345678"}).status_code == 403
    for headers in ({}, EXT, {**EXT, "X-PaperRAG-Clipper": "1"}, {**EXT, "X-PaperRAG-Token": "bad"}):
        assert client.get(TARGETS, headers=headers).status_code == 403
        assert client.post(TARGETS, headers=headers).status_code == 403
        assert client.post(IMPORT, headers=headers, json={"metadata": {"title": "blocked"}}).status_code == 403
    assert not list(config.theory_dir.rglob("*.md"))
    assert client.options(PAIR, headers=EXT).status_code == 204
    assert client.options(PAIR, headers={"Origin": "https://example.org"}).status_code == 403
    assert client.post(PAIR, headers=EXT, json={"code": "x" * 520}).status_code == 413
    assert client.post(PAIR, headers=EXT, json={"code": 12345678}).status_code == 400
    assert client.post(STUDIO, headers={"Origin": "http://testserver"}, json={"action": "bogus"}).status_code == 400


def test_expiry_rotation_attempt_limit_and_single_use(client, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(clipper_pairing, "time", type("Clock", (), {"monotonic": lambda: now[0]}))
    first = studio_action(client, "issue")
    assert first.headers["cache-control"] == "no-store"
    data = first.json()
    assert len(data["code"]) == 8 and data["code"].isdigit()
    assert data["remaining"] == 300
    assert "code" not in studio_action(client, "status").json()
    assert data["code"] not in client.get("/api/overview").text
    now[0] += 300
    assert redeem(client, data["code"]).status_code == 403
    old = studio_action(client, "issue").json()
    new = studio_action(client, "issue").json()
    studio_action(client, "cancel", challenge=old["challenge"])
    assert studio_action(client, "status").json()["challenge"] == new["challenge"]
    assert redeem(client, old["code"]).status_code == 403
    studio_action(client, "cancel", challenge=new["challenge"])
    assert redeem(client, new["code"]).status_code == 403
    code = studio_action(client, "issue").json()["code"]
    wrong = "00000000" if code != "00000000" else "00000001"
    for _ in range(5):
        assert redeem(client, wrong).status_code == 403
    assert redeem(client, code).status_code == 403
    code = studio_action(client, "issue").json()["code"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: redeem(client, code), range(4)))
    assert sorted(r.status_code for r in responses) == [200, 403, 403, 403]
    assert [r for r in responses if r.is_success][0].headers["cache-control"] == "no-store"
    assert len(studio_action(client, "status").json()["devices"]) == 1


def test_profile_isolation_restart_and_revocation(config, caplog):
    with TestClient(create_app(config=config)) as client:
        a = paired_headers(client)
        first = studio_action(client, "status").json()["devices"][0]
        b = paired_headers(client)
        assert a != b
        pending = studio_action(client, "issue").json()["code"]
        assert client.post(TARGETS, headers=a).status_code == 200
        assert client.get(TARGETS, headers={**a, "Origin": OTHER}).status_code == 403
        assert client.post(IMPORT, headers={**a, "Origin": OTHER}, json={}).status_code == 403
        assert client.get(TARGETS, headers={"X-PaperRAG-Token": a["X-PaperRAG-Token"]}).status_code == 403
        assert client.post(STUDIO, headers=a, json={"action": "issue"}).status_code == 403
        assert client.get(TARGETS, headers=[("Origin", OTHER), *a.items()]).status_code == 400
        assert client.post(IMPORT, headers=a, json={
            "metadata": {"title": "配对后保存"}, "auto_sync": False
        }).status_code == 200
    token = a["X-PaperRAG-Token"]
    assert token not in caplog.text
    for path in (config.config_path, config.studio_db_path):
        assert token.encode() not in Path(path).read_bytes()
    with TestClient(create_app(config=config)) as client:
        assert redeem(client, pending).status_code == 403
        assert client.post(TARGETS, headers=a).status_code == 200
        status = studio_action(client, "status")
        assert len(status.json()["devices"]) == 2
        assert token not in status.text and "token_hash" not in status.text
        assert token not in client.get("/api/overview").text
        assert studio_action(client, "revoke", id=first["id"]).status_code == 200
        assert client.get(TARGETS, headers=a).status_code == 403
        assert client.post(IMPORT, headers=a, json={}).status_code == 403
        assert client.post(TARGETS, headers=b).status_code == 200
        assert client.post(TARGETS, headers=paired_headers(client, OTHER)).status_code == 200


def test_explicit_admin_token_takes_precedence(client, monkeypatch):
    headers = paired_headers(client)
    monkeypatch.setenv("PAPER_RAG_CLIPPER_TOKEN", "managed-test-secret")
    status = studio_action(client, "status")
    assert status.json()["manual"] is True and "managed-test-secret" not in status.text
    assert studio_action(client, "issue").status_code == 409
    assert redeem(client, "12345678").status_code == 403
    assert client.post(TARGETS, headers=headers).json()["code"] == "manual_token_required"
    assert client.post(TARGETS, headers={**EXT, "X-PaperRAG-Token": "managed-test-secret"}).is_success
