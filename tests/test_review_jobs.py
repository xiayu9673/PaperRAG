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

    async def fake_launch(client_id, port, prompt, ready, report, choice=None):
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


def test_model_catalog_and_cli_flags(review, tmp_path, monkeypatch):
    client, *_ = review
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    cache = tmp_path / "models_cache.json"
    item = {"slug": "test-model", "visibility": "list", "default_reasoning_level": "medium",
            "supported_reasoning_levels": [{"effort": "low"}, {"effort": "medium"}],
            "model_instructions": "never expose"}
    cache.write_text(json.dumps({"models": [item, dict(item, visibility="hide", slug="hidden"),
                                             dict(item, slug="--bad")]}))
    assert post(client, "job_settings")["codex_models"] == [
        {"model": "test-model", "efforts": ["low", "medium"], "default": "medium"}]
    body = dict(AGENT, agent="codex", launch=True, choice=dict(model="test-model", effort="low"))
    preview = post(client, "job_preview", body)
    assert preview["choice"] == body["choice"] and preview["public_queries"] == []
    args, data = review_agent._invocation("codex", 8765, "secret", body["choice"])
    assert args[args.index("--model")+1] == "test-model"
    assert 'model_reasoning_effort="low"' in args and 'web_search="disabled"' in args
    assert "secret" not in str(args) and data == b"secret"
    for bad in (dict(launch=False), dict(agent="workbuddy"), dict(choice={"model": "test-model","effort":"high"}),
                dict(choice={"model":"--x","effort":"low"}), dict(public_queries=["http://example.com"]),
                dict(public_queries=["手机 13800000000"]), dict(public_queries=["受访者甲"]),
                dict(public_queries=["民法典"]*6)):
        assert not client.post(BASE+"job_preview",json={**body,**bad}).is_success
    cache.write_text(json.dumps({"models":[dict(item,slug="other")]}))
    assert not client.post(BASE+"job_start", json=dict(**SCOPE,ticket=preview["ticket"],confirmed=True)).is_success
    assert not post(client,"job_history",SCOPE)["jobs"]
    assert not review_agent.reported_settings('{"type":"item.completed","model":"x","reasoning_effort":"high"}')
    assert review_agent.reported_settings('{"type":"turn.started","model":"x","reasoning_effort":"high"}') == {
        "model":"x", "effort":"high"}


def test_source_is_observed_official_https_only():
    from paper_rag import review_web as web
    url = "https://www.gov.cn/abc/test.pdf"
    links = set(web._links([{"url": url+"#page=2"}, {"url":"https://www.gov.cn.evil.example/"}]))
    assert links == {url}
    assert web._source_url("https://WWW.GOV.CN/AbC#page=4")=="https://www.gov.cn/AbC"
    assert web._result(json.dumps(dict(url="https://WWW.GOV.CN/abc/test.pdf", title="公告",
                                      quote="原文", conclusion="样例")), links)["url"] == url
    assert not web._source_url("https://WWW.GOV.CN:444/file")
    result = dict(url=url+"#page=1", title="公告", quote="原文", conclusion="样例")
    assert web._result(json.dumps(result),links)["url"] == url
    for bad in ("javascript:alert(1)", "https://www.gov.cn@evil.example", "http://www.gov.cn/test",
                "https://127.0.0.1/x", "https://evil.example.gov.cn.example/", "https://www.gov.cn/other"):
        assert web._result(json.dumps(dict(result,url=bad)),links)["status"] == "unknown"
    assert web._result("not json",links)["status"] == "unknown"


def test_public_worker_has_no_interview_or_mcp_access(monkeypatch):
    from paper_rag import review_web
    events, tokens = [], []
    class Input:
        def write(self, data):
            assert "民法典" in data.decode() and "访谈样例私密" not in data.decode()
        async def drain(self):
            pass
        def close(self):
            pass

    async def output():
        for line in (b"checking cli version", b"", b"null", b"[]", b'{"type":"item.completed","item":"skip"}'):
            yield line
        url="https://www.gov.cn/test"
        item=dict(type="web_search",id="1",results=[{"url":url}])
        for obj in (item,item,dict(type="agent_message",text=json.dumps(
                dict(url=url,title="样例",quote="短引",conclusion="核对")))):
            yield json.dumps(dict(type="item.completed",item=obj))
        yield json.dumps(dict(type="turn.completed",usage=dict(input_tokens=80,output_tokens=5)))

    async def spawn(exe,*args,**kw):
        assert exe=="codex" and "mcp_servers" not in str(args) and "民法典" not in str(args)
        assert 'web_search="live"' in args and 'features.shell_tool=false' in args
        assert "--ignore-user-config" in args and "--ephemeral" in args and "read-only" in args
        assert "OPENAI_API_KEY" not in kw["env"]
        async def wait():
            return 0
        return SimpleNamespace(stdin=Input(), stdout=output(), wait=wait, returncode=0)
    monkeypatch.setenv("OPENAI_API_KEY","访谈样例私密")
    monkeypatch.setattr(review_agent,"_cli",lambda _: "codex")
    monkeypatch.setattr(review_agent,"_check",lambda *_:None)
    monkeypatch.setattr(review_web.asyncio,"create_subprocess_exec",spawn)
    result = anyio.run(review_web.verify,"民法典",None,lambda:events.append(1),tokens.append)
    assert result["status"]=="source" and events==[1] and tokens[0]["input_tokens"]==80


@pytest.mark.parametrize("cancel", [False, True])
def test_codex_clean_then_public_only_resume(review, monkeypatch, cancel):
    from paper_rag import review_web
    client, engine, service, original = review
    initial = original.read_bytes()
    options=dict(model="demo",effort="high")
    qs=["政策试点年份","民法典施行日期"]
    launches, lookups = [], []
    complete, checking = Event(), Event()
    monkeypatch.setattr(review_agent,"codex_models",lambda:[dict(model="demo",efforts=["high"])])
    async def launch(agent,port,prompt,ready,report,choice):
        assert choice==options and agent=="codex" and qs[0] not in prompt
        launches.append(prompt)
        ready.set_result("")
        while not complete.is_set():
            await anyio.sleep(.01)
        report(dict(input_tokens=2,output_tokens=3,cache_tokens=None))
    async def verify(question,choice,on_search,on_usage):
        assert choice==options
        lookups.append(question)
        on_search()
        if len(lookups)==2:
            checking.set()
            if cancel:
                await anyio.sleep(100)
            raise TimeoutError()
        on_usage(dict(input_tokens=10,output_tokens=3))
        return dict(status="source",title="公告",quote="短引",conclusion="请核对",url="https://www.gov.cn/test")
    monkeypatch.setattr(review_agent,"launch",launch)
    monkeypatch.setattr(review_web,"verify",verify)
    payload=dict(AGENT,agent="codex",launch=True,choice=options,public_queries=qs)
    preview=post(client,"job_preview",payload)
    assert preview["public_queries"]==qs and not launches and not lookups
    denied = client.post(BASE+"job_start", json=dict(**SCOPE, ticket=preview["ticket"], confirmed=True,
                                                    confirm_web=False, public_queries=[]))
    assert denied.status_code == 400 and "单独确认" in denied.text and not launches and not lookups
    preview = post(client, "job_preview", payload)
    created=post(client,"job_start",dict(**SCOPE,ticket=preview["ticket"],confirmed=True,
                                        confirm_web=True,public_queries=["改词"]))
    jid=created["job"]["id"]
    auth,code=credentials(dict(created,prompt=launches[0]))
    def tool(name,**fields):
        return post(client,"bridge",dict(**auth,tool=name,**fields))
    tool("claim_review_task",code=code)
    for n in range(created["job"]["total"]):
        tool("get_review_batch")
        tool("submit_review_proposals",batch_id=n+1,proposals=[])
    assert not lookups
    tool("finish_review_task")
    complete.set()
    assert checking.wait(5)
    assert not client.post(BASE+"bridge",json=dict(**auth,tool="get_review_progress")).is_success
    if cancel:
        post(client,"job_stop",dict(**SCOPE,id=jid))
    wait(client,"stopped" if cancel else "error")
    req=dict(**SCOPE,retry_id=jid)
    retry=post(client,"job_preview",req)
    assert retry["public_queries"]==qs[1:] and retry["checks"]==retry["batches"]==0
    denied = client.post(BASE+"job_start", json=dict(**SCOPE,ticket=retry["ticket"],confirmed=True))
    assert denied.status_code == 400 and "单独确认" in denied.text and lookups == qs
    retry = post(client, "job_preview", req)
    assert not post(client, "job_start", dict(**SCOPE,ticket=retry["ticket"],confirmed=True,confirm_web=True))["prompt"]
    wait(client)
    assert lookups==qs+qs[1:] and len(launches)==1 and original.read_bytes()==initial
    assert not service.calls and not post(client,"job_history",dict(project="Beta"))["jobs"]
    assert not client.post(BASE+"job_record",json=dict(project="Beta",id=jid)).is_success
    record=post(client,"job_record",dict(**SCOPE,id=jid))["job"]
    assert len(record["results"])==2 and record["web_calls"]==1 and record["execution"]=="web"
    old=record["attempts"][0]
    assert old["tools"]["get_review_batch"]==record["total"] and old["web_calls"]==2
    assert old["usage"]["input_tokens"]==2 and old["web_usage"][0]["input_tokens"]==10
    assert record["events"] and record["ended_at"] and "青何村" not in str(record)
    assert code not in str(record) and auth["session"] not in str(record)
    doc=post(client,"open",OPEN)
    post(client,"scan",dict(**OPEN,version=doc["version"]))
    assert post(client,"job_history",SCOPE)["jobs"][0]["mode"]=="local"
    assert post(client,"job_status",SCOPE)["job"]["id"]==jid


def _discover(client, monkeypatch, drafts=None):
    # Exercise the real bridge via the instruction fallback, without a signed-in client.
    monkeypatch.setattr(review_agent, "_cli", lambda *_: None)
    args = dict(AGENT, agent="codex", launch=True, discover=True, draft_queries=drafts or [])
    pre = post(client, "job_preview", args)
    assert pre["discover"] and not pre["public_queries"]
    data = start(client, args, pre)
    auth, code = credentials(data)

    def tool(name, **kw):
        return post(client, "bridge", dict(**auth, tool=name, **kw))

    tool("claim_review_task", code=code)
    for i in range(data["job"]["total"]):
        batch = tool("get_review_batch")
        assert 'type="verify"' in batch["instructions"]
        items = []
        if i == 0:
            seg = batch["segments"][0]
            item = dict(proposal(seg), type="verify", reason="政策时间", suggestion="民法典 施行时间")
            wrong = dict(item, original="虚构的话")
            assert not client.post(BASE+"bridge", json=dict(**auth,tool="submit_review_proposals",
                                    batch_id=1, proposals=[wrong])).is_success
            items = [item, dict(item,suggestion="《中华人民共和国民法典》 施行时间"),
                     dict(item,suggestion="手机号 13800000000"), proposal(seg)]
        tool("submit_review_proposals", batch_id=i+1, proposals=items)
    tool("finish_review_task")
    row = wait(client)
    assert row["review_pending"] and row["added"] == 1 and not row["web_calls"]
    assert "candidates" not in row and "draft_queries" not in row
    assert not client.post(BASE+"bridge",json=dict(**auth,tool="get_review_progress")).is_success
    return dict(**SCOPE, id=row["id"])


def test_public_discovery_two_consents_edit_scope_restart_and_skip(review, monkeypatch):
    from paper_rag import review_web
    client, engine, service, path = review
    original = path.read_bytes()
    queries = []
    async def search(term,choice,on_search,on_usage):
        queries.append(term)
        on_search()
        return dict(status="unknown",conclusion="无依据")
    monkeypatch.setattr(review_web, "verify", search)
    bad = dict(AGENT, agent="codex", launch=True, discover=True, public_queries=["政策施行日期"])
    for body in (bad, dict(bad, launch=False, public_queries=[]), dict(bad, agent="workbuddy", public_queries=[])):
        assert not client.post(BASE+"job_preview", json=body).is_success
    args = _discover(client,monkeypatch,["公开统计年鉴"])
    assert queries == [] and not service.calls
    with TestClient(create_app(engine=engine)) as fresh:
        row = post(fresh,"job_record",args)["job"]
        assert row["review_pending"] and len(row["candidates"])==2
        assert "青何村" not in str(row)
        candidates = post(fresh,"job_candidates",args)["candidates"]
        assert candidates[1]["refs"][0]["excerpt"].startswith("青何村")
        assert len(candidates[1]["refs"])==1 and candidates[1]["query"]=="《中华人民共和国民法典》 施行时间"
        picked = dict(**args, items=[dict(index=1, query="民法典 施行日期")])
        for action in ("job_web_preview", "job_candidates", "job_skip"):
            assert not fresh.post(BASE+action,json={**picked,"project":"Beta"}).is_success
        for items in ([],[dict(index=3,query="公开文件")],[dict(index=0,query="手机号 13800000000")],
                      [dict(index=None,query="公开文件")]*6):
            assert not fresh.post(BASE+"job_web_preview",json=dict(**args,items=items)).is_success
        pre = post(fresh,"job_web_preview",picked)
        assert pre["public_queries"]==["民法典 施行日期"] and not pre["batches"]
        assert not fresh.post(BASE+"job_start",json=dict(**SCOPE,ticket=pre["ticket"],confirmed=True)).is_success
        assert not queries
        pre = post(fresh,"job_web_preview",picked)
        confirm = dict(**SCOPE,ticket=pre["ticket"],confirmed=True,confirm_web=True,public_queries=["另一个词"])
        post(fresh,"job_start",confirm)
        assert not fresh.post(BASE+"job_start",json=confirm).is_success
        finished=wait(fresh)
        assert queries==["民法典 施行日期"] and path.read_bytes()==original
        assert finished["candidate_count"]==1 and finished["review_pending"]
        assert not fresh.post(BASE+"job_web_preview",json=picked).is_success
        more = post(fresh,"job_web_preview",dict(**args,items=[dict(index=0,query="公开统计年鉴")]))
        assert not post(fresh,"job_skip",args)["job"]["review_pending"]
        assert not fresh.post(BASE+"job_start",json={**confirm,"ticket":more["ticket"]}).is_success
        assert len(queries)==1


def test_candidate_stale_after_secondary_preview(review,monkeypatch):
    client, _, _, path = review
    args = _discover(client,monkeypatch)
    pre=post(client,"job_web_preview",dict(**args,items=[dict(index=0,query="政策施行日期")]))
    path.write_text("新版访谈",encoding="utf8")
    assert not client.post(BASE+"job_start",json=dict(**SCOPE,ticket=pre["ticket"],
                                                       confirmed=True,confirm_web=True)).is_success
    assert post(client,"job_record",args)["job"]["web_calls"]==0


def test_candidate_retry_never_resends_original_or_successful_terms(review,monkeypatch):
    from paper_rag import review_web
    client, *_ = review
    args = _discover(client,monkeypatch)
    sent=[]
    async def web(q,*_):
        sent.append(q)
        if len(sent)==2:
            raise TimeoutError()
        return dict(status="unknown",conclusion="无法核实")
    monkeypatch.setattr(review_web,"verify",web)
    preview=post(client,"job_web_preview",dict(**args,items=[
        dict(index=0,query="公开政策"),dict(index=None,query="公开统计")]))
    def confirm(pre):
        created=post(client,"job_start",dict(**SCOPE,ticket=pre["ticket"],confirmed=True,confirm_web=True))
        assert not created["prompt"] and created["job"]["execution"]=="web"
    confirm(preview)
    wait(client,"error")
    retry=post(client,"job_preview",dict(**SCOPE,retry_id=args["id"]))
    assert retry["public_queries"]==["公开统计"] and not retry["batches"]
    confirm(retry)
    assert not wait(client)["review_pending"]
    assert sent==["公开政策","公开统计","公开统计"]


def _archive_fixture(review):
    client, engine, _, source = review
    path = source.parent / "03_政策与档案/项目文件/治理公告.md"
    path.parent.mkdir(parents=True)
    path.write_text("青河村治理公告。水利建设补贴按县级标准实施。本项目档案编号甲。", encoding="utf8")
    second = engine.config.primary_dir / "Beta/政策与档案/公告.md"
    second.parent.mkdir()
    second.write_text("水利建设补贴不得串入乙项目。", encoding="utf8")
    source.write_text("说话人 1 00:03:21\n青何村的水利建设补贴是年前到位的吗？", encoding="utf8")
    assert not engine.sync_primary().errors
    return path


def test_project_archives_are_evidence_not_transcripts(review):
    client, engine, service, source = review
    archive = _archive_fixture(review)
    raw = archive.read_bytes()
    rel = archive.relative_to(source.parent).as_posix()
    state = post(client,"list",SCOPE)
    assert state["policy_count"]==1 and rel not in [f["rel_path"] for f in state["files"]]
    assert post(client,"list",dict(project="Beta"))["policy_count"]==1
    for action in ("open","confirm","scan","propose"):
        assert not client.post(BASE+action,json=dict(**SCOPE,rel_path=rel)).is_success
    assert not client.post(BASE+"job_preview",json=dict(AGENT,paths=[rel])).is_success
    assert any(hit.relative_path==rel for hit in engine.search_primary(
        "水利建设补贴",project="Alpha",clean_status="verified",mode="keyword",rerank=False))
    assert next(f for f in engine.list_live_files(kb="primary",project="Alpha")
                if f["relative_path"]==rel)["clean_status"]=="verified"
    opened = post(client,"open",OPEN)
    doc = dict(**OPEN,version=opened["version"])
    hit = dict(**doc,segment_id=opened["segments"][0]["id"],query="水利建设补贴")
    matches = post(client,"evidence",hit)["hits"]
    assert matches[0]["authoritative"] and matches[0]["rel_path"]==rel
    assert "乙项目" not in str(matches)
    post(client,"term_add",dict(**SCOPE,canonical="青河村",alias="青何村",kind="地名"))
    post(client,"scan",doc)
    assert any("治理公告" in item["evidence"] for item in post(client,"open",doc)["proposals"])
    assert archive.read_bytes()==raw and not service.calls
    archive.write_text("变更，未同步。",encoding="utf8")
    assert not any(h.get("authoritative") for h in post(client,"evidence",hit)["hits"])


def test_references_shared_only_as_previewed_and_validated(review):
    client, engine, service, _ = review
    archive = _archive_fixture(review)
    model(engine)
    post(client,"job_price",PRICE)
    assert not post(client,"job_preview",API)["policy_references"]
    start(client,API)
    wait(client)
    assert "本项目档案编号" not in str(service.calls)
    service.calls.clear()
    args = dict(API,include_policy=True)
    pre = post(client,"job_preview",args)
    assert pre["policy_references"] and "本项目档案编号" in str(pre) and "乙项目" not in str(pre)
    assert not service.calls
    start(client,args,pre)
    wait(client)
    assert service.calls[0]["policy_references"] and "本项目档案编号" in str(service.calls)
    assert "乙项目" not in str(service.calls) and "rel_path" not in str(service.calls)
    created = start(client,dict(AGENT,include_policy=True))
    auth, code = credentials(created)
    def tool(name,**kw):
        return post(client,"bridge",dict(**auth,tool=name,**kw))
    tool("claim_review_task",code=code)
    batch = tool("get_review_batch")
    ref = batch["policy_references"][0]
    item = dict(proposal(batch["segments"][0]),reference_id="unknown")
    assert not client.post(BASE+"bridge",json=dict(**auth,tool="submit_review_proposals",batch_id=1,
                                                   proposals=[item])).is_success
    item.update(reference_id=ref["id"],type="fact",suggestion="请核对政策和到账时间。")
    tool("submit_review_proposals",batch_id=1,proposals=[item])
    assert any("治理公告" in p["evidence"] for p in post(client,"open",OPEN)["proposals"])
    archive.write_text("政策已更新",encoding="utf8")
    assert not client.post(BASE+"bridge",json=dict(**auth,tool="get_review_batch")).is_success
    wait(client,"error")


def test_reclassify_preserves_ids_review_and_retry(review):
    client,engine,service,source=review
    assert not engine.sync_primary().errors
    first=engine.primary_store.get_indexed_documents("Alpha")[str(source.resolve())]
    model(engine)
    post(client,"job_price",PRICE)
    service.fail=2
    job=start(client,API)["job"]
    failed=wait(client,"error")
    assert failed["done"]==1
    data=post(client,"open",OPEN)
    target="01_访谈转录"
    moved=client.post("/api/file/move",json=dict(**OPEN,kb="primary",target_sub_kb=target))
    assert moved.is_success and moved.json()["index_preserved"]
    rel=moved.json()["new_rel_path"]
    new=source.parent/rel
    after=engine.primary_store.get_indexed_documents("Alpha")[str(new.resolve())]
    assert (first["doc_id"],first["chunk_count"])==(after["doc_id"],after["chunk_count"])
    assert after["sub_kb"]==target and after["relative_path"]==rel
    assert engine.search_primary("青何村",project="Alpha",sub_kb=target,mode="keyword",rerank=False)
    current=post(client,"open",dict(**SCOPE,rel_path=rel))
    assert current["version"]==data["version"] and current["proposals"]==data["proposals"]
    assert post(client,"job_record",dict(**SCOPE,id=job["id"]))["job"]["paths"]==[rel]
    for renamed in ("访谈/一组", "整理"):
        response = client.post("/api/subkb/rename", json=dict(**SCOPE,kb="primary",
                               old_sub_kb=target,new_sub_kb=renamed))
        assert response.is_success, response.text
        target = renamed
        assert post(client,"job_record",dict(**SCOPE,id=job["id"]))["job"]["paths"]==[target+"/"+source.name]
    start(client,dict(**SCOPE,retry_id=failed["id"]))
    assert wait(client)["done"]==failed["total"]
    assert len(service.calls) == failed["total"] + 1


def test_move_busy_conflict_rollback(review,monkeypatch):
    client,engine,_,source=review
    original=source.read_bytes()
    assert not engine.sync_primary().errors
    dest = source.parent / "01_访谈转录" / source.name
    payload = dict(**OPEN,kb="primary",target_sub_kb=dest.parent.name)
    job=start(client,AGENT)["job"]
    assert client.post("/api/file/move",json=payload).status_code==409
    post(client,"job_stop",dict(**SCOPE,id=job["id"]))
    assert not dest.parent.exists()
    dest.parent.mkdir()
    dest.write_bytes(b"prior")
    assert client.post("/api/file/move",json=payload).status_code==409
    assert dest.read_bytes()==b"prior" and source.read_bytes()==original
    dest.unlink()
    def fail(*_,**kw):
        raise OSError()
    monkeypatch.setattr(engine.studio_store,"move_annotation",fail)
    assert not client.post("/api/file/move",json=payload).is_success
    assert source.read_bytes()==original and not dest.exists()
    assert str(source.resolve()) in engine.primary_store.get_indexed_documents("Alpha")


@pytest.mark.parametrize("sidecar", [".ocr.md", ".oxr.md"])
def test_protect_policy_scan_and_transcript_during_review(review, sidecar):
    import pymupdf
    client, engine, _, source = review
    archive = _archive_fixture(review)
    archive.unlink()
    pdf = archive.with_suffix(".pdf")
    with pymupdf.open() as doc:
        doc.new_page()
        doc.save(pdf)
    recognition = pdf.with_suffix(sidecar)
    recognition.write_text("# 公告\n\n水利建设补贴按县级标准实施。", encoding="utf8")
    root = source.parent
    (root/"访谈/一组").mkdir(parents=True)
    (root/"访谈备份").mkdir()
    path = "访谈/一组/" + source.name
    source.rename(root/path)
    assert not engine.sync_primary().errors
    args = dict(AGENT, include_policy=True, paths=[path])
    pre = post(client, "job_preview", args)
    assert "水利建设补贴" in str(pre["policy_references"])
    job = start(client, args, pre)["job"]
    for item in (pdf, recognition, root/path):
        payload = dict(**SCOPE, kb="primary", rel_path=item.relative_to(root).as_posix(), target_sub_kb="新分类")
        for action in ("move", "trash"):
            assert client.post("/api/file/"+action, json=payload).status_code == 409
            assert item.is_file() and not (root/"新分类").exists()

    def rename(folder):
        return client.post("/api/subkb/rename", json=dict(**SCOPE,kb="primary",old_sub_kb=folder,new_sub_kb="另"+folder))

    for folder in ("访谈", "访谈/一组", "03_政策与档案", "03_政策与档案/项目文件"):
        assert rename(folder).status_code == 409
    assert rename("访谈备份").is_success
    post(client, "job_stop", dict(**SCOPE, id=job["id"]))
    assert rename("访谈").is_success
    assert post(client, "job_record", dict(**SCOPE, id=job["id"]))["job"]["paths"] == ["另"+path]
    moved = client.post("/api/file/move", json=dict(**SCOPE,kb="primary",
                        rel_path=pdf.relative_to(root).as_posix(),target_sub_kb="新分类"))
    assert moved.is_success and (root/"新分类"/pdf.name).exists() and (root/"新分类"/recognition.name).exists()


def test_rename_keeps_candidate_evidence_and_consent(review, monkeypatch):
    client, _, _, source = review
    job = _discover(client, monkeypatch)
    moved = client.post("/api/file/move",json=dict(**OPEN,kb="primary",target_sub_kb="访谈/一组"))
    assert moved.is_success
    assert client.post("/api/subkb/rename",json=dict(**SCOPE,kb="primary",
                       old_sub_kb="访谈",new_sub_kb="录音")).is_success
    candidates = post(client, "job_candidates", job)["candidates"]
    assert candidates[0]["refs"][0]["path"] == "录音/一组/" + source.name
    picked = dict(**job, items=[dict(index=0, query="民法典 施行日期")])
    assert post(client, "job_web_preview", picked)["public_queries"] == ["民法典 施行日期"]


def test_expanded_mcp_agents_claude_and_deepseek_harness(review, monkeypatch):
    import yaml
    from paper_rag.feedback import InputProblem

    client, _, _, _ = review
    cfg = post(client, "job_settings", {})
    ids = [entry["id"] for entry in cfg["agents"]]
    assert ids == list(review_agent.CLIENTS)
    for expected in ("codex", "claude", "antigravity", "workbuddy", "deepseek_harness",
                     "trae", "qwen_code", "kimi", "cursor", "other"):
        assert expected in ids

    # Verify frontend clients map stays in exact sync with backend CLIENTS
    review_js = (Path(__file__).resolve().parents[1] / "src/paper_rag/web/review.js").read_text(encoding="utf-8")
    m_clients = re.search(r"const clients=\{(.*?)\};", review_js, re.S)
    assert m_clients
    js_keys = re.findall(r"([a-z_]+)\s*:", m_clients.group(1))
    assert js_keys == list(review_agent.CLIENTS)

    # DeepSeek Harness YAML patch is valid YAML with @deepseek-ai/dsh-mcp-client
    parsed_yaml = yaml.safe_load(cfg["dsh_yaml"])
    assert isinstance(parsed_yaml, list) and parsed_yaml[0]["insert"][0]["name"] == "@deepseek-ai/dsh-mcp-client"
    dsh_cfg = parsed_yaml[0]["insert"][0]["config"]
    assert dsh_cfg["serverName"] == "paper-rag-review" and dsh_cfg["transport"] == "stdio"
    assert "--port" in dsh_cfg["args"]

    # Claude Code isolated invocation keeps one-time code off argv and restricts tools strictly
    args, stdin_data = review_agent._invocation("claude", 8765, "secret-code-123")
    assert "secret-code-123" not in " ".join(args) and b"secret-code-123" in stdin_data
    assert "--strict-mcp-config" in args and "--no-session-persistence" in args and "--disable-slash-commands" in args
    assert args[args.index("--tools") + 1] == ""
    mcp_cfg = json.loads(args[args.index("--mcp-config") + 1])
    assert list(mcp_cfg["mcpServers"]) == ["paper-rag-review"]
    allowed = args[args.index("--allowedTools") + 1].split(",")
    assert allowed == [f"mcp__paper-rag-review__{tool}" for tool in review_agent.TOOLS]

    # Claude Code usage event parsing
    usage = review_agent.usage_event(
        "claude",
        json.dumps({"type": "result", "usage": {"input_tokens": 1200, "output_tokens": 345, "cache_read_input_tokens": 800}}),
    )
    assert usage == {"input_tokens": 1200, "output_tokens": 345, "cache_tokens": 800}

    # Claude Code preflight check rejects unauthenticated or missing-flag builds
    def fake_probe_logged_out(exe, probe_args, cwd):
        if probe_args == ["--version"]:
            return "2.1.0"
        if probe_args == ["--help"]:
            return "--strict-mcp-config --mcp-config --allowedTools --tools --disable-slash-commands --no-session-persistence --output-format"
        if probe_args == ["auth", "status"]:
            return '{"loggedIn": false}'
        return ""

    monkeypatch.setattr(review_agent, "_probe", fake_probe_logged_out)
    with pytest.raises(InputProblem, match="尚未登录"):
        review_agent._check("claude", "claude", ".")

    # Copy-instruction agents work end-to-end via job_preview & job_start and refuse direct launch
    for agent_id in ("deepseek_harness", "trae", "qwen_code", "kimi", "cursor", "other"):
        cap = next(a for a in cfg["agents"] if a["id"] == agent_id)
        assert cap["available"] is False
        with pytest.raises(InputProblem):
            review_agent._invocation(agent_id, 8765, "p")
        pre = post(client, "job_preview", dict(AGENT, agent=agent_id, launch=False))
        assert pre["agent"] == agent_id and not pre["launch"]
        started = start(client, dict(AGENT, agent=agent_id, launch=False), pre)
        assert "paper-rag-review" in started["prompt"]
        post(client, "job_stop", dict(**SCOPE, id=started["job"]["id"]))
