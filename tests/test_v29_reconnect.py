"""CLI/Studio receipts describe only a registry, never a library or grant."""

import copy
import json
from types import SimpleNamespace as NS

import pytest
from starlette.testclient import TestClient

from paper_rag import backup, mcp_server
from paper_rag import connection_report as report
from paper_rag import mcp_check as check
from paper_rag.feedback import InputProblem
from paper_rag.web_server import create_app
from tests import test_v28_mcp_check
from tests.test_review_pipeline import make_engine
from tests.test_v28_mcp_check import URL, safe

cfg = test_v28_mcp_check.cfg


@pytest.fixture
def current(monkeypatch):
    monkeypatch.setenv("PAPER_RAG_MCP_READ_ONLY", "1")
    data = check.identity(mcp_server.create_server(), "general", "read")
    return data, dict(server=data.copy(), registration="standard", visible_count=16, missing_fields=[])


def test_same_counts_and_names_different_types_stale_visible_definition(current):
    fresh, obs = current
    fresh["passed"] = True
    a = {"kb_status": {"properties": {"connection_only": {"type": "boolean"}}}}
    b = {"kb_status": {"properties": {"connection_only": {"type": "string"}}}}
    assert check._signature(a) == check._signature(b)
    assert report.schema_signature(a) != report.schema_signature(b)

    def code():
        return report.compare(report.parse(json.dumps(obs)), fresh)["code"]

    assert code() == "match"
    obs["visible_signature"] = report.schema_signature(b)
    assert code() == "client_schema"
    obs.pop("visible_signature")
    obs["missing_fields"] = ["get_document_outline.documents"]
    assert code() == "client_schema"
    obs["missing_fields"] = []
    obs["visible_count"] = 14
    assert code() == "client_schema"
    obs["visible_count"] = 16
    obs["server"]["schema_signature"] = report.schema_signature(b)
    assert code() == "server_schema"
    obs["server"].pop("schema_signature")
    assert code() == "partial"
    obs["server"]["installation"] = "f" * 12
    assert code() == "installation"
    obs["server"]["version"] = "2.8.0"
    assert code() == "version"
    obs["server"]["mode"] = "full"
    assert code() == "mode"
    obs["server"]["scope"] = "project"
    assert code() == "scope"
    fresh["passed"] = False
    assert code() == "blocked"


def test_offline_unknown_and_named_registration_are_independent_of_permissions(current):
    fresh, obs = current
    fresh["passed"] = True
    assert report.compare({}, fresh)["code"] == "unverified"
    for registration in ("expired", "missing", "disabled", "legacy", "disconnected"):
        assert report.compare(report.parse(dict(registration=registration)), fresh)["code"] == registration
    obs["registration"] = "alias"
    assert "别名" in report.compare(report.parse(obs), fresh)["message"]
    assert report.compare(report.parse(obs["server"]), fresh)["code"] == "partial"


def test_status_schema_must_safely_accept_connection_only(monkeypatch):
    monkeypatch.setenv("PAPER_RAG_MCP_READ_ONLY", "1")
    server = mcp_server.create_server()
    tools = [
        NS(name=t.name, input_schema=copy.deepcopy(t.parameters)) for t in server._tool_manager.list_tools()
    ]
    status = next(t for t in tools if t.name == "kb_status")
    status.input_schema["properties"]["connection_only"] = {"type": "string"}
    with pytest.raises(check._Stop, match="schema"):
        check._Probe("read", "unknown").verify_tools(tools)


@pytest.mark.parametrize(
    "bad",
    [
        '{"visible_count":12,"visible_count":20}',
        "[" * 1500,
        {"server": {"service": "private"}},
        {"visible_count": True},
        {"registration": "arbitrary-name"},
        {"key": "private"},
        {"server": {}},
        {"missing_fields": [{}]},
        {"visible_signature": {}},
        [],
        None,
    ],
)
def test_input_is_never_used_as_configuration(bad):
    if bad is None:
        assert not report.parse(None)
    else:
        with pytest.raises(InputProblem):
            report.parse(bad)


def test_studio_roundtrip_does_not_copy_receipt_or_touch_daily_library(cfg, current):
    stored = cfg.read_bytes()
    initial, obs = current
    engine = make_engine(cfg)
    try:
        hdr = {"X-PaperRAG-Library": backup.workspace(engine.config)}
        with TestClient(create_app(engine=engine), headers=hdr) as client:
            r = client.post(URL, json={"observed": json.dumps(obs)}).json()
            assert r["comparison"]["code"] == "match", r
            assert r["fresh_version"] == initial["version"]
            safe(r, cfg)
            assert initial["installation"] not in r["copy_text"]
            assert "verify_quotes.include_context" in r["assistant_prompt"]
            bad = client.post(URL, json={"observed": dict(obs, config="/private/hidden")})
            assert bad.status_code == 400 and "hidden" not in bad.text
        assert stored == cfg.read_bytes()
    finally:
        engine.close()
