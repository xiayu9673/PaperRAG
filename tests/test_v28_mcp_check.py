"""Local MCP diagnosis never needs knowledge-base content or a particular client."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing
from pathlib import Path
from threading import Event
from types import SimpleNamespace as NS

import anyio
import mcp
import pytest
from starlette.testclient import TestClient

from paper_rag import backup, mcp_server, web_server
from paper_rag import mcp_check as probe
from paper_rag.config import load_config
from paper_rag.research import tools as project_tools
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine

URL = "/api/settings/mcp/check"
SECRET = "private-sentinel-9346"
ISSUE = "server name paper-rag not found"


def run(path, mode="read", symptom="unknown", **opts):
    async def call():
        return await probe.diagnose(path, mode, symptom, **opts)

    return anyio.run(call)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    path = _write_test_config(tmp_path)
    with path.open("a", encoding="utf8") as f:
        f.write(f'\n[llm]\napi_key="{SECRET}"\n')
    monkeypatch.setenv("PAPER_RAG_CONFIG", str(path))
    monkeypatch.delenv("PAPER_RAG_LOCKED_PROJECT", raising=False)
    monkeypatch.delenv("PAPER_RAG_MCP_READ_ONLY", raising=False)
    return path


def safe(data, cfg):
    raw = json.dumps(data, ensure_ascii=False)
    for token in (
        SECRET,
        str(cfg.parent),
        str(Path(sys.executable).parent),
        str(Path.home()),
        "Traceback",
        "api_key",
        "PAPER_RAG_CONFIG",
    ):
        assert token not in raw
    assert not data["library_checked"] and not data["client_registration_checked"]


@pytest.mark.parametrize("mode,count", [("read", 16), ("full", 20)])
def test_actual_stdio_only_checks_registry_and_config(cfg, mode, count):
    before = cfg.read_bytes()
    observed = run(cfg, mode, "not_found")
    assert observed["passed"] and observed["code"] == "ok", observed
    assert [x["state"] for x in observed["checks"]] == ["pass"] * 5
    assert observed["mode"] == mode and observed["tool_count"] == observed["expected_count"] == count
    assert "注册" in observed["copy_text"] and "connection_only=true" in observed["assistant_prompt"]
    assert re.fullmatch("[0-9a-f]{12}", observed["tool_signature"])
    assert observed["tool_signature"] in observed["copy_text"]
    assert "尚未核实" in observed["summary"]
    safe(observed, cfg)
    assert not (cfg.parent / "kb").exists() and cfg.read_bytes() == before


def test_cli_works_when_studio_is_down_and_does_not_enumerate_a_library(cfg):
    args = [
        sys.executable,
        "-IB",
        "-m",
        "paper_rag.cli",
        "--config",
        str(cfg),
        "mcp-check",
        "--json",
        "--mode",
        "full",
    ]

    def check():
        result = subprocess.run(
            args, timeout=30, text=True, encoding="utf8", capture_output=True, cwd=cfg.parent
        )
        assert SECRET not in result.stderr and SECRET not in result.stdout
        obj = json.loads(result.stdout)
        safe(obj, cfg)
        return result.returncode, obj

    code, ok = check()
    assert code == 0 and ok["passed"]
    cfg.write_text("[bad " + SECRET, encoding="utf8")
    code, error = check()
    assert code == 1 and not error["passed"] and error["code"] == "config"
    assert not (cfg.parent / "kb").exists()


def test_old_session_diagnostic_is_distinct_from_data_access(cfg, monkeypatch):
    def blocked(*a, **kw):
        pytest.fail("connection-only call entered the data path")

    monkeypatch.setattr(mcp_server, "get_engine", blocked)
    signatures = []
    for mode in ["0", "1"]:
        monkeypatch.setenv("PAPER_RAG_MCP_READ_ONLY", mode)
        server = mcp_server.create_server()
        fn = next(t.fn for t in server._tool_manager.list_tools() if t.name == "kb_status")
        info = json.loads(fn(connection_only=True))
        assert info["scope"] == "general" and info["tool_count"] == (20 if mode == "0" else 16)
        assert info["mode"] == ("full" if mode == "0" else "read")
        signatures.append(info["tool_signature"])
        safe(info, cfg)
        for selector in ({"task_id": "task-demo"}, {"request_id": "request-demo"}):
            assert not json.loads(fn(connection_only=True, **selector))["ok"]
    assert len(set(signatures)) == 2
    assert not (cfg.parent / "kb").exists()


def test_studio_registry_check_never_requests_or_implies_a_grant(cfg):
    def forbidden(*a, **kw):
        pytest.fail("probe attempted a bridge call")

    registry = project_tools.server(SECRET, forbidden, write=False, studio=True)
    tools = {t.name: t.fn for t in registry._tool_manager.list_tools()}
    info = json.loads(tools["kb_status"](connection_only=True))
    safe(info, cfg)
    assert info["scope"] == "studio" and info["mode"] == "read" and info["tool_count"] == len(tools)
    assert "authorized" not in info


def test_local_project_registry_respects_revocation(cfg, monkeypatch):
    with closing(make_engine(cfg)) as engine:
        folder = engine.config.primary_dir / SECRET
        folder.mkdir()
        monkeypatch.setattr(mcp_server, "_engine", engine)
        monkeypatch.setattr(mcp_server, "_review_bundle", None)
        try:
            registry = mcp_server.create_server(SECRET)
            fn = next(t.fn for t in registry._tool_manager.list_tools() if t.name == "kb_status")
            info = json.loads(fn(connection_only=True))
            assert info["scope"] == "project" and info["tool_count"] == 19
            safe(info, cfg)
            with engine.studio_store._lock, engine.studio_store._conn:
                engine.studio_store._invalidate_research(SECRET)
            assert not json.loads(fn(connection_only=True))["ok"]
        finally:
            mcp_server._review_bundle[2].close()


@pytest.mark.parametrize("symptom", list(probe.SYMPTOMS))
def test_client_symptoms_are_not_presented_as_verified(symptom, cfg):
    data = probe._Probe("read", symptom)
    answer = data.finish("ok")
    safe(answer, cfg)
    next_steps = " ".join(answer["next_steps"])
    assert next_steps and "助手" in answer["summary"]
    if symptom == "not_found":
        assert "注册名" in next_steps and "paper-rag" in next_steps
    elif symptom == "timeout":
        assert "原任务" in next_steps and "不要重复" in next_steps
    elif symptom == "permission":
        assert "只读" in next_steps and "授权" in next_steps


def fake_protocol(monkeypatch, fault):
    server = mcp_server.create_server()
    tools = [NS(name=t.name, input_schema=t.parameters) for t in server._tool_manager.list_tools()]
    calls = []

    @asynccontextmanager
    async def connection(*a, **kw):
        yield None, None

    class Fake:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def initialize(self):
            if fault == "handshake":
                raise ExceptionGroup("bad", [RuntimeError(SECRET)])
            if fault == "timeout":
                await anyio.sleep(2)
            return NS(
                server_info=NS(
                    name=SECRET if fault == "wrong_service" else probe.SERVICE,
                    version=SECRET if fault == "version" else probe.__version__,
                )
            )

        async def list_tools(self, params=None):
            if fault == "tools":
                raise OSError(SECRET)
            if fault == "tool_set":
                tools[0].name = SECRET
            if fault == "schema":
                next(t for t in tools if t.name == "kb_status").input_schema = {"properties": {}}
            if not params:
                return NS(tools=tools[:5], next_cursor="continue")
            assert params.cursor == "continue"
            return NS(tools=tools[5:], next_cursor=None)

        async def call_tool(self, name, args):
            calls.append((name, args))
            payload = probe.identity(server, "general", "full")
            if fault == "reply":
                payload.update(secret=SECRET)
            return NS(content=[NS(text=json.dumps(payload))], is_error=False)

    monkeypatch.setattr(mcp, "stdio_client", connection)
    monkeypatch.setattr(mcp, "ClientSession", Fake)
    return calls


@pytest.mark.parametrize(
    "fault",
    ["handshake", "wrong_service", "version", "tools", "tool_set", "schema", "reply", "timeout", "ok"],
)
def test_failure_localization_and_dont_probe_old_schema(fault, cfg, monkeypatch):
    calls = fake_protocol(monkeypatch, fault)
    result = run(cfg, "full", "not_found", timeout=0.08 if fault == "timeout" else 3)
    assert result["code"] == fault
    safe(result, cfg)
    assert result["passed"] == (fault == "ok")
    assert calls == ([("kb_status", {"connection_only": True})] if fault in ("reply", "ok") else [])
    if fault != "ok":
        states = [x["state"] for x in result["checks"]]
        assert states.count("fail") == 1
        assert all(x == "skip" for x in states[states.index("fail") + 1 :])


def test_actual_failed_spawn_timeout_cleanup_and_retry(cfg, monkeypatch):
    original = probe.local_spec
    with monkeypatch.context() as patch:
        patch.setattr(
            probe, "local_spec", lambda *a: dict(command=str(cfg.parent / SECRET), args=[], env={})
        )
        failed = run(cfg)
        assert failed["code"] == "launch"
        safe(failed, cfg)
        marker = cfg.parent / "closed"
        script = "import sys,pathlib;sys.stdin.read();pathlib.Path(sys.argv[1]).touch()"
        patch.setattr(
            probe,
            "local_spec",
            lambda *a: dict(command=sys.executable, args=["-IB", "-c", script, str(marker)], env={}),
        )
        expired = run(cfg, timeout=1)
        assert expired["code"] == "timeout" and marker.is_file(), expired
        assert sum(c["state"] == "fail" for c in expired["checks"]) == 1
        safe(expired, cfg)
    assert probe.local_spec is original
    assert run(cfg)["passed"]


def test_config_change_missing_and_wrong_mask(cfg, monkeypatch):
    fake_protocol(monkeypatch, "ok")
    live = load_config(cfg)
    cfg.write_text(cfg.read_text("utf8").replace("kb/.index", "other/.index"), "utf8")
    assert run(cfg, "full", active=live)["code"] == "config_changed"
    cfg.unlink()
    assert run(cfg, "full")["code"] == "config_missing"
    assert not cfg.exists() and not (cfg.parent / "other").exists()


def test_studio_endpoint_fixed_target_duplicate_close_and_retry(cfg, monkeypatch):
    with closing(make_engine(cfg)) as engine, TestClient(web_server.create_app(engine=engine)) as client:
        headers = {"X-PaperRAG-Library": backup.workspace(engine.config)}
        assert client.post(URL, json={}).status_code == 409
        assert client.post(URL, json={}, headers={"X-PaperRAG-Library": "stale"}).status_code == 409
        for body in (
            dict(command="bad"),
            dict(env={}),
            dict(project="bad"),
            dict(timeout=1200),
            dict(mode=[]),
            dict(symptom="invented"),
        ):
            assert client.post(URL, json=body, headers=headers).status_code == 400
        started, release = Event(), Event()
        real = probe.diagnose

        async def slow(*a, **kw):
            started.set()
            while not release.is_set():
                await anyio.sleep(0.01)
            return await real(*a, **kw)

        monkeypatch.setattr(probe, "diagnose", slow)
        changes = engine.studio_store._conn.total_changes
        with ThreadPoolExecutor(1) as pool:
            first = pool.submit(client.post, URL, json={}, headers=headers)
            try:
                assert started.wait(5)
                assert client.post(URL, json={}, headers=headers).status_code == 409
            finally:
                release.set()
            res = first.result(timeout=25)
        assert res.status_code == 200 and res.json()["passed"]
        safe(res.json(), cfg)
        assert "no-store" in res.headers["cache-control"]
        assert client.post(URL, json={"mode": "full"}, headers=headers).json()["tool_count"] == 20
        assert changes == engine.studio_store._conn.total_changes


def test_bad_stdout_or_stderr_cannot_escape_via_sdk_logs(cfg, monkeypatch, caplog, capfd):
    import logging

    script = f"import sys;print('{SECRET}',file=sys.stderr);print('{SECRET}',flush=True)"
    monkeypatch.setattr(
        probe, "local_spec", lambda *_: dict(command=sys.executable, args=["-IB", "-c", script], env={})
    )
    error = run(cfg, timeout=2)
    assert error["code"] in ("handshake", "timeout")
    safe(error, cfg)
    assert SECRET not in caplog.text and SECRET not in str(capfd.readouterr())
    with probe._private_stdio():
        logger = logging.getLogger("mcp.client.stdio")
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(logger.error, "visible outside the probe").result(2)
        logger.error(SECRET)
    logger.error("visible after the probe")
    assert "visible outside" in caplog.text and "visible after" in caplog.text and SECRET not in caplog.text


@pytest.mark.parametrize("tool", ["search_theory", "search_primary"])
def test_studio_bridge_no_new_default_argument_and_never_widen(tool):
    recorded = []

    def observe(name, args):
        recorded.append((name, args.copy()))
        return {}

    server = project_tools.server("Synthetic", observe, studio=True)
    tools = {t.name: t.fn for t in server._tool_manager.list_tools()}
    tools[tool](query="q")
    tools[tool](query="q", mode="literal")
    tools[tool](query="q", mode="literal", expand_missing_pages=True)
    tools["kb_status"]()
    assert "expand_missing_pages" not in recorded[0][1] and "expand_missing_pages" not in recorded[1][1]
    assert recorded[2][1]["expand_missing_pages"] is True and recorded[3] == ("kb_status", {})


@pytest.mark.parametrize("locked", [True, False])
def test_unknown_connection_parameter_never_becomes_unscoped_read(cfg, monkeypatch, locked):
    from mcp.server.mcpserver.exceptions import ToolError

    def blocked(*a, **kw):
        pytest.fail("malformed probe entered ordinary lookup")

    monkeypatch.setattr(mcp_server, "get_engine", blocked)
    server = project_tools.server("Example", blocked, studio=True) if locked else mcp_server.create_server()
    with pytest.raises(ToolError, match="connection_only"):
        anyio.run(server.call_tool, "kb_status", {"connectionOnly": True})
    assert not (cfg.parent / "kb").exists()


def test_protocol_and_filesystem_timeouts_use_same_deadline(cfg, monkeypatch):
    import time

    async def slow_closing(probe, spec):
        probe.passed("launch", "launched")
        probe.passed("handshake", "hello")
        probe.passed("tools", "listed")
        with anyio.CancelScope(shield=True):
            await anyio.sleep(0.22)

    with monkeypatch.context() as p:
        p.setattr(probe, "_exchange", slow_closing)
        data = run(cfg, timeout=0.12)
        assert data["code"] == "timeout" and data["checks"][3]["state"] == "fail"
    fake_protocol(monkeypatch, "ok")
    with monkeypatch.context() as p:
        p.setattr(probe, "_config_check", lambda *_: time.sleep(0.22))
        data = run(cfg, "full", timeout=0.12)
        assert data["code"] == "timeout" and data["checks"][4]["state"] == "fail"
    cfg.write_text("[llm]\ntimeout_seconds=inf\n", encoding="utf8")
    assert run(cfg, "full")["code"] == "config"


def test_legacy_project_bridge_warns_without_silently_weakening_explicit_filters(monkeypatch):
    import httpx

    recorded = []

    def dispatch(self, url, json):
        recorded.append(json["args"])
        return httpx.Response(200, json={"hits": []})

    monkeypatch.setattr(httpx.Client, "post", dispatch)
    server = project_tools.remote("Alpha", 8765, True)
    tools = {t.name: t.fn for t in server._tool_manager.list_tools()}
    result = json.loads(tools["search_primary"](query="Q"))
    assert "exclude_drafts" not in recorded[-1] and "作者旧稿" in result["draft_notice"]
    tools["search_primary"](query="Q", exclude_drafts=True)
    assert recorded[-1]["exclude_drafts"] is True
    result = json.loads(tools["search_theory"](query="Q"))
    assert "draft_notice" not in result
