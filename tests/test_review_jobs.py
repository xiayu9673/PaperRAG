"""Synthetic transcript fixtures. Never use a provider account or launch an installed agent."""
import json
import re
from pathlib import Path
import sys
import time
import tomllib
from threading import Event
from types import SimpleNamespace

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters, stdio_client
from starlette.testclient import TestClient

from paper_rag import review_agent, review_mcp
from paper_rag.config import load_config, set_llm_config
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.llm_client import ModelServiceError
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import _write_test_config, DeterministicTestEmbedder, DeterministicTestReranker

BASE = "/api/review/"
SCOPE = {"project": "Alpha"}
OPEN = dict(**SCOPE, rel_path="一号.txt")
API = dict(**SCOPE, paths=["一号.txt"], mode="api")
AGENT = dict(API, mode="agent", agent="workbuddy")
PRICE = {"provider": "openai_compatible", "base_url": "https://example.test/v1",
         "model": "example", "input": 1.5, "output": 8, "currency": "CNY"}


def post(client, action, payload=None):
    response = client.post(BASE + action, json=payload or {})
    assert response.status_code == 200, response.text
    return response.json()


def proposal(segment):
    return dict(segment_id=segment["segment_id"], type="entity", target="corrected",
                original="青何村", suggestion="青河村", reason="地名同音")


class Provider:
    def __init__(self):
        self.calls = []
        self.fail = -1
        self.gate = Event()
        self.gate.set()

    def __call__(self, **kwargs):
        content = json.loads(kwargs["messages"][1]["content"])
        self.calls.append(content)
        assert self.gate.wait(5)
        if self.fail == len(self.calls):
            raise ModelServiceError("服务繁忙", "请稍后再试。")
        return json.dumps({"proposals": [
            proposal(s) for s in content["segments"] if "青何村" in s["text"]
        ]})


@pytest.fixture
def review(tmp_path):
    path = _write_test_config(tmp_path)
    cfg = load_config(path)
    engine = DualKnowledgeEngine(cfg, embedder=DeterministicTestEmbedder(),
                                 reranker=DeterministicTestReranker())
    folder = cfg.primary_dir / "Alpha"
    folder.mkdir(parents=True)
    transcript = folder / OPEN["rel_path"]
    transcript.write_text("说话人 1 00:03:21\n青何村。\n\n受访者：嗯。\n" + "完整文字。" * 1600 +
                          "\n问：这是多少亩？", encoding="utf8")
    (folder / "二号.txt").write_text("私密角色：青江镇。\n", encoding="utf8")
    (folder / "未选中.txt").write_text("保密材料，杜鹃村。\n", encoding="utf8")
    (cfg.primary_dir / "Beta").mkdir()
    (cfg.primary_dir / "Beta/一号.txt").write_text("其他项目。\n", encoding="utf8")
    service = Provider()
    try:
        with TestClient(create_app(engine=engine, llm_transport_override=service)) as client:
            yield client, engine, service, transcript
    finally:
        service.gate.set()
        engine.close()


def model(engine):
    set_llm_config(engine.config.config_path, provider=PRICE["provider"],
                   api_key="dummy-secret", model=PRICE["model"], base_url=PRICE["base_url"])


def start(client, body, preview=None):
    preview = preview or post(client, "job_preview", body)
    return post(client, "job_start", {**SCOPE, "ticket": preview["ticket"], "confirmed": True})


def wait(client, status="done"):
    for _ in range(500):
        job = post(client, "job_status", SCOPE)["job"]
        if job["status"] != "running":
            assert job["status"] == status, job
            return job
        time.sleep(.01)
    pytest.fail("review task did not complete")


def credentials(data):
    code = re.search("code=([a-zA-Z0-9_-]+)", data["prompt"])[1]
    return {"session": "a"*43, "task_id": data["job"]["id"]}, code


def test_api_price_ticket_and_scope(review):
    client, engine, service, transcript = review
    model(engine)
    assert not client.post(BASE + "job_preview", json=API).is_success
    for rate in ["NaN", -10, None, "0.0000000001", "Infinity"]:
        assert not client.post(BASE + "job_price", json={**PRICE, "input": rate}).is_success
    config = post(client, "job_price", PRICE)
    assert config["price"]["input"] == 1.5 and config["price"]["updated_at"]
    assert "dummy-secret" not in str(config)
    post(client, "term_add", dict(**SCOPE, canonical="青河村", alias="青何村", reason="私密来源", kind="地名"))
    payload = dict(API, paths=["一号.txt", "二号.txt"], include_terms=True)
    info = post(client, "job_preview", payload)
    assert info["files"] == 2 and info["chars"] > 8000 and info["checks"] >= 2
    assert info["requests"] == info["batches"] + info["checks"]
    assert 0 < info["cost_min"] < info["cost_max"] and info["terms"] == 1
    assert not client.post(BASE+"job_start", json={**SCOPE, "ticket": info["ticket"]}).is_success
    post(client, "job_price", {**PRICE, "input": 2})
    assert not client.post(BASE+"job_start", json={**SCOPE, "ticket": info["ticket"], "confirmed": True}).is_success
    assert not service.calls
    before = transcript.read_bytes()
    started = start(client, payload)
    job = wait(client)
    assert job["done"] == info["requests"] == len(service.calls)
    assert job["added"] == 1
    assert not started["prompt"]
    full = "".join(s["text"] for batch in service.calls if batch["stage"]=="逐段校对"
                   for s in batch["segments"])
    assert full.count("完整文字。") == 1600
    assert "青江镇" in str(service.calls) and "其他项目" not in str(service.calls)
    assert not any(v in str(service.calls) for v in ("未选中", "杜鹃村", "私密来源", "一号.txt"))
    assert any("青江镇" in str(b["context"]) and "私密角色" not in str(b["context"])
               for b in service.calls if b["stage"]=="一致性检查")
    assert transcript.read_bytes() == before
    doc = post(client, "open", OPEN)
    assert not doc["confirmed"] and doc["proposals"][0]["status"] == "pending"
    assert doc["segments"][0]["original"] == doc["segments"][0]["corrected"]
    assert post(client, "job_status", {"project": "Beta", "id": job["id"]})["job"] is None


@pytest.mark.parametrize("failure", ["stop", "second", "merge"])
def test_api_checkpoint_restart_and_retry(review, failure):
    client, engine, service, _ = review
    model(engine)
    post(client, "job_price", PRICE)
    info = post(client, "job_preview", API)
    service.fail = 2 if failure == "second" else info["requests"] if failure == "merge" else -1
    if failure == "stop":
        service.gate.clear()
    job = start(client, API, info)["job"]
    if failure == "stop":
        for _ in range(100):
            if service.calls:
                break
            time.sleep(.01)
        post(client, "job_stop", dict(**SCOPE, id=job["id"]))
        service.gate.set()
    before = wait(client, "stopped" if failure == "stop" else "error")
    assert before["done"] == (info["requests"]-1 if failure == "merge" else 1)
    assert before["added"] == 1
    with TestClient(create_app(engine=engine, llm_transport_override=service)) as fresh:
        request = dict(**SCOPE, retry_id=before["id"])
        remaining = post(fresh, "job_preview", request)
        assert remaining["requests"] == info["requests"]-before["done"]
        start(fresh, request, remaining)
        after = wait(fresh)
        assert after["done"] == info["requests"] and len(service.calls) == info["requests"] + (failure != "stop")
        assert service.calls.count(service.calls[0]) == 1


@pytest.mark.parametrize("agent", ["codex", "antigravity", "workbuddy"])
def test_mcp_bound_session_and_no_approval(review, agent):
    client, engine, service, _ = review
    info = post(client, "job_preview", dict(AGENT, agent=agent))
    assert info["cost_min"] is None and info["requests"] is None
    started = start(client, AGENT, info)
    auth, code = credentials(started)
    assert "青何村" not in started["prompt"] and code not in str(post(client, "job_status", SCOPE))
    assert code not in str(client.get("/api/tasks").json())
    claim = {**auth, "tool": "claim_review_task", "code": code}
    def rejected(body):
        assert not client.post(BASE+"bridge", json={**auth, **body}).is_success
    rejected({"tool":"get_review_batch"})
    rejected({**claim, "code": "bad"})
    assert not client.post(BASE+"bridge", json=claim, headers={"Origin": "http://testserver"}).is_success
    post(client, "bridge", claim)
    rejected({**claim, "session":"b"*43})
    rejected({"tool":"finish_review_task"})
    rejected({"tool":"confirm"})
    rejected({"tool":"submit_review_proposals", "batch_id":1, "proposals":[]})
    def tool(name, **fields):
        return post(client, "bridge", {**auth, "tool": name, **fields})
    for n in range(1, started["job"]["total"]+1):
        current = tool("get_review_batch")
        assert current["batch_id"] == n and "rel_path" not in str(current)
        assert "其他项目" not in str(tool("get_review_context", batch_id=n))
        assert tool("lookup_review_terms", batch_id=n)["terms"] == []
        items = []
        if n == 1:
            p = proposal(current["segments"][0])
            for suffix in [{"status":"approved"}, {"segment_id":"X"}, {"original":"编造原句"}]:
                rejected({"tool":"submit_review_proposals","batch_id":n,"proposals":[{**p, **suffix}]})
            items.append(p)
        result = tool("submit_review_proposals", batch_id=n, proposals=items)
        assert result == tool("submit_review_proposals", batch_id=n, proposals=items)
    assert tool("get_review_progress")["done"] == n
    assert tool("finish_review_task")["added"] == 1
    rejected({"tool":"get_review_batch"})
    job = wait(client)
    assert job["chars_sent"] == info["chars"] and job["usage"] is None
    assert not service.calls


def test_cancel_and_changed_file(review, monkeypatch):
    client, _, _, transcript = review
    for action in ("stop","stale","expired"):
        started = start(client, AGENT)
        auth, code = credentials(started)
        post(client, "bridge", {**auth, "code": code, "tool": "claim_review_task"})
        batch = {**auth, "tool":"get_review_batch"}
        if action=="stop":
            post(client,"job_stop",{**SCOPE,"id":auth["task_id"]})
        elif action=="expired":
            # Only adjust this module's monotonic clock.
            from paper_rag import review_jobs
            monkeypatch.setattr(review_jobs, "time", SimpleNamespace(monotonic=lambda: time.monotonic()+4000))
        else:
            transcript.write_text("原件已变",encoding="utf-8")
        assert not client.post(BASE+"bridge", json=batch).is_success
        if action=="stale":
            post(client, "rebase", {**OPEN, "version":post(client,"open",OPEN)["version"]})


def test_agent_templates_and_launch_policy(review):
    client, *_ = review
    cfg = post(client, "job_settings")
    spec = json.loads(cfg["json"])["mcpServers"]["paper-rag-review"]
    assert spec == tomllib.loads(cfg["toml"])["mcp_servers"]["paper-rag-review"]
    assert "config.toml" not in str(spec) and "api_key" not in str(spec)
    assert all(tool in cfg["skill"] for tool in review_mcp.TOOLS)
    for agent in ("codex","antigravity"):
        command, data = review_agent._invocation(agent, 18765, "only-in-stdin")
        assert b"only-in-stdin" in data and "only-in-stdin" not in str(command)
        assert not any("dangerously" in arg for arg in command)
        assert "paper-rag-review" in str(command) and "--sandbox" in command
        if agent == "antigravity":
            policy = json.loads(command[command.index("--settings")+1])
            assert policy["agentMode"] == "" and policy["toolPermission"] == "request-review"
            assert "mcp(paper-rag/*)" in policy["permissions"]["deny"]
            assert len(policy["permissions"]["allow"]) == 7
    assert review_agent.usage_event("codex", '{"type":"turn.completed","usage":{"input_tokens":23,"output_tokens":2}}') == {
        "input_tokens":23, "output_tokens":2, "cache_tokens":None}
    assert review_agent.usage_event("antigravity", '{"event":"result","result":{"usage":{"input_tokens":79,"output_tokens":4,"cache_read_tokens":5}}}')["cache_tokens"] == 5
    assert review_agent.usage_event("codex", "transcript fragment") is None


def test_review_stdio_catalog_isolated():
    async def check():
        params = StdioServerParameters(command=sys.executable, args=["-m","paper_rag.review_mcp"],
            env={"PYTHONPATH":str(Path(review_mcp.__file__).resolve().parents[1]),"PYTHONUTF8":"1"})
        async with stdio_client(params) as streams:
            async with ClientSession(*streams) as session:
                await session.initialize()
                names = {t.name for t in (await session.list_tools()).tools}
                assert names == set(review_mcp.TOOLS)
    anyio.run(check)


@pytest.mark.parametrize("agent", ["codex", "antigravity"])
def test_auto_launch_exit_resume_and_final_accounting(review, monkeypatch, agent):
    client, _, service, _ = review
    started = Event()
    allow_exit = Event()
    forwarded = []

    async def fake_launch(client_id, port, prompt, ready, report):
        assert client_id == agent and "青何村" not in prompt and "dummy-secret" not in prompt
        forwarded.append(prompt)
        ready.set_result("")
        if not started.is_set():
            started.set()
            return
        report({"input_tokens": 42, "output_tokens": 5, "cache_tokens": None})
        while not allow_exit.is_set():
            await anyio.sleep(.01)
        report({"input_tokens": 88, "output_tokens": 17, "cache_tokens": 5})

    monkeypatch.setattr(review_agent, "launch", fake_launch)
    body = dict(AGENT, agent=agent, launch=True)
    start(client, body)
    failed = wait(client, "error")
    assert "已退出" in failed["detail"]
    retry = post(client, "job_preview", dict(**SCOPE, retry_id=failed["id"]))
    assert not retry["launch"] and retry["requests"] is None
    data = start(client, body)
    assert not data["prompt"]
    auth, code = credentials(dict(data, prompt=forwarded[-1]))
    def tool(name, **fields):
        return post(client, "bridge", {**auth, "tool":name, **fields})
    try:
        tool("claim_review_task", code=code)
        for i in range(data["job"]["total"]):
            tool("get_review_batch")
            tool("submit_review_proposals",batch_id=i+1,proposals=[])
        assert post(client, "job_status", SCOPE)["job"]["usage"]["input_tokens"] == 42
        tool("finish_review_task")
        assert not client.post(BASE+"bridge",json={**auth, "tool":"get_review_batch"}).is_success
    finally:
        allow_exit.set()
    assert wait(client)["usage"]["output_tokens"] == 17
    assert not service.calls


def test_agent_missing_cli_has_manual_fallback(review, monkeypatch):
    client, *_ = review
    monkeypatch.setattr(review_agent, "_cli", lambda *_: None)
    created = start(client, dict(AGENT, agent="codex", launch=True))
    assert "指令" in created["launch_error"] and "claim_review_task" in created["prompt"]
    assert post(client, "job_status", SCOPE)["job"]["status"] == "running"
    post(client, "job_stop", {**SCOPE, "id":created["job"]["id"]})


def test_cli_preflight_no_secrets(monkeypatch):
    monkeypatch.setenv("PAPER_RAG_CONFIG", "test-config-never-inherit")
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-secret")
    calls = []
    def probe(command, **kwargs):
        calls.append(command)
        assert not kwargs["shell"] and "OPENAI_API_KEY" not in kwargs["env"]
        assert "PAPER_RAG_CONFIG" not in kwargs["env"]
        assert kwargs["stderr"] == review_agent.subprocess.STDOUT
        output = "--ignore-user-config --ephemeral --sandbox --input-format --settings --output-format --disable-slash-commands"
        if "list" in command:
            output = "paper-rag-review stdio active"
        return SimpleNamespace(returncode=0, stdout=output)
    monkeypatch.setattr(review_agent.subprocess, "run", probe)
    review_agent._check("agy", "antigravity", ".")
    review_agent._check("codex", "codex", ".")
    assert ["agy","login","--status"] in calls
    assert ["codex","login","status"] in calls
    assert ["agy","mcp","list"] in calls


@pytest.mark.parametrize("online", [False, True])
def test_workbuddy_authorized_instruction_only(review, monkeypatch, online):
    import httpx
    client, _, service, _ = review
    monkeypatch.setenv("PAPER_RAG_WORKBUDDY_OPENAPI_TOKEN", "access-fixture")
    ops = []
    def route(request):
        assert request.headers["Authorization"] == "Bearer access-fixture"
        assert request.url.host == "www.workbuddy.cn"
        ops.append(request.method)
        if request.method == "GET":
            assert request.url.path == "/openapi/v2/localassistant"
            return httpx.Response(200, json={"code": 0, "data": {"online": online}})
        assert request.url.path == "/openapi/v2/localassistant/message"
        content = json.loads(request.content)
        assert content["msg_type"] == "text" and "claim_review_task" in content["content"]
        assert "青何村" not in content["content"] and "一号.txt" not in content["content"]
        return httpx.Response(200, json={"code": 0, "data": {"message_id": "accepted"}})
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(route), **kw))
    settings = post(client, "job_settings")
    assert "access-fixture" not in str(settings)
    assert next(a for a in settings["agents"] if a["id"] == "workbuddy")["available"]
    args = dict(AGENT, launch=True)
    preview = post(client, "job_preview", args)
    assert not ops and not preview["requests"]
    data = start(client, args, preview)
    assert ops == (["GET", "POST"] if online else ["GET"])
    assert bool(data["launch_error"]) != online and bool(data["prompt"]) != online
    assert not data["job"]["claimed"] and not service.calls
    post(client, "job_stop", {**SCOPE, "id": data["job"]["id"]})
