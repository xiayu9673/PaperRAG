"""Native wire formats and opt-in per-scope summary jobs, with synthetic material only."""
import json
import os
import time
import tomllib
from threading import Event, Lock

import anyio
import httpx
from mcp import ClientSession, StdioServerParameters, stdio_client
import pytest
from starlette.testclient import TestClient

from paper_rag.config import LLM_PRESETS, LlmConfig, load_config, set_llm_config
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.llm_client import (
    ModelServiceError,
    generate_document_summary, generate_gaps_and_writing_advice,
    model_endpoint, test_llm_connection as probe,
)
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import DeterministicTestEmbedder, DeterministicTestReranker, _write_test_config


@pytest.mark.parametrize("provider", ["gemini", "anthropic"])
def test_native_transport_for_probe_summary_and_gaps(monkeypatch, tmp_path, provider):
    calls = []
    answer = ["连接成功", "摘要内容", json.dumps({"writing_advice": "补一组案例", "gaps": []})]
    secret = "dummy-provider-secret"
    cfg_path = _write_test_config(tmp_path)
    preset = LLM_PRESETS[provider]
    cfg = set_llm_config(cfg_path, provider=provider, base_url=preset["base_url"],
                         model=preset["model"], api_key=secret)
    assert load_config(cfg_path).llm == cfg

    def fake_post(self, url, headers, json):
        assert secret not in url and secret not in str(json)
        assert "Authorization" not in headers
        payload = answer[len(calls)]
        calls.append(url)
        if provider == "gemini":
            assert url == f"https://generativelanguage.googleapis.com/v1beta/models/{cfg.model}:generateContent"
            assert headers["x-goog-api-key"] == secret
            assert json["systemInstruction"]["parts"][0]["text"]
            assert json["contents"][0]["role"] == "user"
            assert "messages" not in json and json["generationConfig"]["maxOutputTokens"] > 0
            parts = [{"thought": True, "text": "omit"}, {"text": payload}]
            result = {"candidates": [{"content": {"parts": parts}, "finishReason": "STOP"}]}
        else:
            assert url == "https://api.anthropic.com/v1/messages"
            assert headers["x-api-key"] == secret and headers["anthropic-version"]
            assert json["system"] and json["model"] == cfg.model and "temperature" not in json
            assert [x["role"] for x in json["messages"]] == ["user"]
            result = {"stop_reason": "end_turn", "content": [
                {"type": "thinking", "text": "omit"}, {"type": "text", "text": payload},
            ]}
        return httpx.Response(200, json=result)

    monkeypatch.setattr(httpx.Client, "post", fake_post)
    assert probe(cfg)["preview"] == answer[0]
    assert generate_document_summary(cfg, title="试验", kb="theory", sub_kb="", author="",
                                     year="", excerpt_text="示例") == answer[1]
    result = generate_gaps_and_writing_advice(cfg, scope_label="本库", default_kb="theory",
                                               default_sub_kb="", research_topic="",
                                               theory_inventory=[{"title": "演示"}],
                                               primary_inventory=[], existing_gaps=[])
    assert result["writing_advice"] == "补一组案例"
    assert len(calls) == 3
    with pytest.raises(ValueError, match="API Key"):
        set_llm_config(cfg_path, provider="openai_compatible", base_url=cfg.base_url, model=cfg.model)


@pytest.mark.parametrize("base", ["https://relay.example.test/v1", "http://127.0.0.1:11434/v1"])
def test_openai_compatible_label_and_endpoints(batch, base):
    client, _, calls, *_ = batch
    preset = client.get("/api/settings/llm").json()["presets"]["openai_compatible"]
    assert preset["label"] == "OpenAI 兼容接口"
    result = client.post("/api/settings/llm/test", json={
        "provider": "openai_compatible", "base_url": base, "api_key": "dummy", "model": "example",
    })
    assert result.is_success and calls[0]["url"] == base + "/chat/completions"


def test_native_endpoint_validation_and_failures(monkeypatch):
    assert model_endpoint("gemini", "https://example.test/", "models/gemini-x").endswith(
        "/v1beta/models/gemini-x:generateContent")
    assert model_endpoint("anthropic", "https://example.test/v1/messages", "c").endswith("/v1/messages")
    for base, model in (("https://example.test?key=bad", "m"), ("https://test", "../x"),
                        ("http://example.test", "m"), ("https://u:p@example.test", "m")):
        with pytest.raises(ValueError):
            model_endpoint("gemini", base, model)
    cfg = LlmConfig("gemini", "https://host.test", "test-llm-secret-abc", "gemini-x")
    for code, data in [
        (200, {"candidates": [{"finishReason": "SAFETY", "content": {"parts": [{"text": "blocked"}]}}]}),
        (200, {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": "partial"}]}}]}),
        (200, {"error": {"message": cfg.api_key}}), (429, {}), (403, {}),
    ]:
        monkeypatch.setattr(httpx.Client, "post", lambda *_a, **_kw: httpx.Response(code, json=data))
        with pytest.raises(RuntimeError) as err:
            probe(cfg)
        assert cfg.api_key not in str(err.value)


@pytest.mark.parametrize("status,code,expected", [
    (503, "model_not_found", "模型暂时不可用"),
    (200, "model_not_found", "模型暂时不可用"),
    (503, "overloaded_error", "服务暂时无法响应"),
    (401, "authentication_error", "密钥"),
    (403, "permission_error", "有权使用"),
    (404, "not_found", "服务地址和模型名称"),
    (429, "insufficient_quota", "可用额度不足"),
    (429, "rate_limit_exceeded", "使用上限"),
    (400, "context_length_exceeded", "内容太长"),
    (504, "", "没有及时回复"),
])
def test_model_service_messages_do_not_quote_upstream(monkeypatch, status, code, expected):
    cfg = LlmConfig("openai_compatible", "https://relay.example.test/v1", "fake-secret", "sample")
    response = httpx.Response(status, json={"error": {
        "code": code, "message": "private-group fake-secret request id 123 <b>secret text</b>",
    }})
    monkeypatch.setattr(httpx.Client, "post", lambda *_a, **_kw: response)
    with pytest.raises(ModelServiceError) as caught:
        probe(cfg)
    assert expected in str(caught.value) and caught.value.advice
    assert all(t not in str(caught.value) for t in ("HTTP", "fake-secret", "private-group", "request id", "<b>"))


@pytest.mark.parametrize("status,body,title", [
    (503, "No available channel for model example under group [hidden]", "模型暂时不可用"),
    (502, "<html>Bad Gateway</html>", "服务暂时无法响应"),
    (200, "<html>Bad Gateway</html>", "没有收到可用的 AI 回复"),
])
def test_service_non_json_error(monkeypatch, status, body, title):
    cfg = LlmConfig("deepseek", "https://relay.example.test/v1", "dummy", "example")
    monkeypatch.setattr(httpx.Client, "post", lambda *_a, **_kw: httpx.Response(status, text=body))
    with pytest.raises(ModelServiceError, match=title) as caught:
        probe(cfg)
    assert body not in str(caught.value)


@pytest.fixture
def batch(tmp_path):
    cfg_path = _write_test_config(tmp_path)
    set_llm_config(cfg_path, provider="gemini", base_url=LLM_PRESETS["gemini"]["base_url"],
                   model="gemini-test", api_key="dummy-secret-key")
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    engine = DualKnowledgeEngine(cfg, embedder=DeterministicTestEmbedder(),
                                 reranker=DeterministicTestReranker())
    for root in (cfg.theory_dir, cfg.primary_dir / "proj"):
        for name in ("书目/甲.md", "书目/乙.md", "书目/丙.md", "书目/子类/丁.md", "别处/戊.txt"):
            f = root / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(f"原始测试材料 {name}", encoding="utf-8")
    engine.studio_store.upsert_annotation(kb="theory", relative_path="书目/甲.md", note="不覆盖", ai_summary="已有")
    calls = []
    gate = Event()
    gate.set()
    entered = Event()
    lock = Lock()

    def transport(**kw):
        with lock:
            calls.append(kw)
        entered.set()
        gate.wait(4)
        if "丙.md" in kw["messages"][-1]["content"]:
            raise RuntimeError("测试失败 dummy-secret-key")
        return "模拟摘要"

    try:
        with TestClient(create_app(engine=engine, llm_transport_override=transport)) as client:
            yield client, engine, calls, gate, entered
            gate.set()
    finally:
        engine.close()


def _finish(client, tid):
    for _ in range(250):
        snap = client.get("/api/tasks").json()
        for task in snap["recent"]:
            if task["task_id"] == tid:
                return task
        time.sleep(0.02)
    pytest.fail("summary job did not finish")

BATCH = "/api/ai/summarize-batch"


@pytest.mark.parametrize("change", ["replace", "same_size", "revoke", "confirm", "replace_ocr", "new_ocr", "metadata"])
def test_batch_rechecks_selected_edition_before_sending(batch, change):
    from paper_rag.review_core import ReviewCore

    client, engine, calls, gate, entered = batch
    root = engine.config.primary_dir / "proj"
    scope = dict(kb="primary", project="proj", confirm_primary=True)
    path = "书目/甲.md"
    source = root / path
    if change in ("replace_ocr", "new_ocr"):
        import pymupdf
        path = "书目/扫描.pdf"
        source = root / path
        with pymupdf.open() as pdf:
            pdf.new_page()
            pdf.save(source)
        if change == "replace_ocr":
            source.with_suffix(".ocr.md").write_text("扫描原始测试文字。", encoding="utf8")
    core = ReviewCore(engine)
    if change in ("revoke", "confirm"):
        selected = dict(project="proj", rel_path=path)
        selected["version"] = core.handle("open", selected)["version"]
        if change == "revoke":
            core.handle("confirm", selected)
    gate.clear()
    try:
        first = client.post(BATCH, json=dict(scope, paths=["书目/乙.md"]))
        assert first.status_code == 202 and entered.wait(3)
        queued = client.post(BATCH, json=dict(scope, paths=[path]))
        assert queued.status_code == 202 and queued.json()["queued"]
        if change == "replace":
            source.rename(root / "移走的原稿.md")
            source.write_text("未经授权的另一份材料", encoding="utf8")
        elif change == "same_size":
            st = source.stat()
            source.write_bytes(b"x" * st.st_size)
            os.utime(source, ns=(st.st_atime_ns, st.st_mtime_ns))
        elif change == "metadata":
            engine.studio_store.upsert_annotation(kb="primary", relative_path=path, project="proj", title="新的访谈对象")
        elif change in ("revoke", "confirm"):
            core.handle("unconfirm" if change == "revoke" else "confirm", selected)
        else:
            source.with_suffix(".ocr.md").write_text("不在授权范围的识别稿。", encoding="utf8")
    finally:
        gate.set()
    report = _finish(client, queued.json()["task_id"])
    assert len(calls) == 1 and report["meta"]["failed"] == 1
    assert "重新选择" in report["meta"]["failures"][0]["reason"]
    assert not engine.studio_store.get_annotation("primary", path, "proj")["ai_summary"]
    assert engine.studio_store.get_annotation("primary", "书目/乙.md", "proj")["ai_summary"] == "模拟摘要"


def test_batch_revision_covers_list_to_submit_and_read_to_send(batch, monkeypatch):
    client, engine, calls, *_ = batch
    path = "书目/甲.md"
    source = engine.config.primary_dir / "proj" / path
    data = dict(kb="primary", project="proj", confirm_primary=True, paths=[path])
    listing = client.get("/api/files", params=dict(kb="primary", project="proj")).json()["files"]
    item = next(x for x in listing if x["relative_path"] == path)
    source.write_text("新版本", encoding="utf8")
    assert client.post(BATCH, json=dict(data, revisions={path:item["summary_revision"]})).status_code == 409
    from paper_rag.summary_batch import SummarySource
    capture = SummarySource.capture
    checks = 0

    def change_before_send(*args):
        nonlocal checks
        checks += 1
        if checks == 2:
            source.write_text("发送前变化", encoding="utf8")
        return capture(*args)

    monkeypatch.setattr(SummarySource, "capture", staticmethod(change_before_send))
    job = client.post(BATCH, json=data).json()
    assert _finish(client, job["task_id"])["meta"]["failed"] == 1
    assert not calls


def test_batch_selection_skip_scope_failures_and_overwrite(batch):
    client, engine, calls, _, _ = batch
    base = {"kb": "theory", "sub_kb": "书目"}
    for bad in (
        {}, {**base, "paths": []}, {**base, "paths": ["别处/戊.txt"]},
        {**base, "paths": ["../config.toml"]}, {**base, "paths": ["书目/乙.md"], "concurrency": 8},
        {**base, "paths": ["书目/乙.md"], "overwrite": "false"},
        {"kb": "primary", "project": "proj", "paths": ["书目/乙.md"]},
    ):
        assert client.post(BATCH, json=bad).status_code in (400, 403)
    assert calls == []
    r = client.post(BATCH, json={**base, "paths": ["书目/甲.md", "书目/乙.md", "书目/乙.md", "书目/丙.md"]})
    assert r.status_code == 202, r.text
    report = _finish(client, r.json()["task_id"])
    assert report["meta"]["succeeded"] == 1 and report["meta"]["skipped"] == 1
    assert report["meta"]["failed"] == 1 and report["meta"]["failures"][0]["path"] == "书目/丙.md"
    assert "dummy-secret-key" not in json.dumps(report)
    assert len(calls) == 2
    ann = engine.studio_store.get_annotation
    assert ann("theory", "书目/甲.md")["ai_summary"] == "已有"
    assert ann("theory", "书目/乙.md")["ai_summary"] == "模拟摘要"
    assert not ann("theory", "书目/子类/丁.md")["ai_summary"]
    r = client.post(BATCH, json={**base, "all_in_scope": True, "overwrite": True, "concurrency": 2})
    assert r.status_code == 202
    assert _finish(client, r.json()["task_id"])["meta"]["succeeded"] == 3
    assert ann("theory", "书目/甲.md")["note"] == "不覆盖"
    assert not ann("theory", "别处/戊.txt")["ai_summary"]


def test_batch_confirm_cancel_and_single_active_run(batch):
    client, engine, calls, gate, entered = batch
    gate.clear()
    payload = {"kb": "primary", "project": "proj", "sub_kb": "书目", "all_in_scope": True,
               "confirm_primary": True, "concurrency": 1}
    res = client.post(BATCH, json=payload)
    assert res.status_code == 202 and entered.wait(3)
    tid = res.json()["task_id"]
    assert client.post(BATCH, json=payload).status_code == 409
    assert client.post(f"{BATCH}/{tid}/cancel").is_success
    gate.set()
    finished = _finish(client, tid)
    assert finished["meta"]["cancelled"] == 3
    assert len(calls) == 1
    assert "一手" in calls[0]["messages"][0]["content"]
    assert all(not engine.studio_store.get_annotation("theory", name)["ai_summary"]
               for name in ["书目/丙.md", "书目/子类/丁.md"])
    assert client.post(f"{BATCH}/{tid}/cancel").status_code == 404


def test_missing_model_stops_batch_without_echoing_provider_error(batch, monkeypatch):
    client, engine, calls, *_ = batch

    def unavailable(*args, **kwargs):
        calls.append(1)
        response = httpx.Response(503, json={"error": {
            "code": "model_not_found", "message": "No available channel for model example under group hidden-group",
        }})
        with monkeypatch.context() as patch:
            patch.setattr(httpx.Client, "post", lambda *_a, **_kw: response)
            probe(engine.config.llm)

    monkeypatch.setattr("paper_rag.web_server.generate_document_summary", unavailable)
    r = client.post(BATCH, json={"kb": "theory", "sub_kb": "书目", "all_in_scope": True,
                                "concurrency": 1, "overwrite": True})
    report = _finish(client, r.json()["task_id"])
    assert len(calls) == 1
    assert report["meta"]["cancelled"] == 3
    assert "模型暂时不可用" in report["meta"]["failures"][0]["reason"]
    assert "hidden-group" not in json.dumps(report)
    assert engine.studio_store.get_annotation("theory", "书目/甲.md")["ai_summary"] == "已有"


def test_config_endpoint_does_not_forward_key_to_other_provider(batch):
    client, engine, calls, *_ = batch
    cur = engine.config.llm
    data = {"provider": "anthropic", "model": "example", "base_url": cur.base_url}
    assert client.post("/api/settings/llm/test", json=data).status_code == 400
    assert client.put("/api/settings/llm", json=data).status_code == 400
    assert "dummy-secret-key" not in client.get("/api/settings/llm").text
    assert calls == []


def test_changed_destination_rejected_and_edited_document_not_overwritten(batch):
    client, engine, calls, gate, entered = batch
    path = "书目/乙.md"
    fields = {"kb": "theory", "paths": [path]}
    assert client.post(BATCH, json={**fields, "destination": {"model": "old"}}).status_code == 409
    assert not calls
    assert not engine.sync_theory().errors
    file = engine.config.theory_dir / path
    file.write_text("节选应来自此次修改", encoding="utf-8")
    os.utime(file, (file.stat().st_atime, file.stat().st_mtime + 1))
    gate.clear()
    response = client.post(BATCH, json=fields)
    assert response.status_code == 202 and entered.wait(3)
    assert "此次修改" in calls[0]["messages"][-1]["content"]
    file.write_text("生成期间再次修改的资料，不应关联旧摘要", encoding="utf-8")
    gate.set()
    task = _finish(client, response.json()["task_id"])
    assert task["meta"]["failed"] == 1
    assert not engine.studio_store.get_annotation("theory", path)["ai_summary"]


def test_batch_stops_before_sending_more_after_provider_change(batch):
    client, engine, calls, gate, entered = batch
    gate.clear()
    response = client.post(BATCH, json={"kb": "theory", "paths": ["书目/乙.md", "书目/子类/丁.md", "别处/戊.txt"]})
    assert response.status_code == 202 and entered.wait(3)
    changed = client.put("/api/settings/llm", json={
        "provider": "anthropic", "api_key": "other-test-key",
    })
    assert changed.is_success and changed.json()["llm"]["model"] == LLM_PRESETS["anthropic"]["model"]
    gate.set()
    task = _finish(client, response.json()["task_id"])
    assert len(calls) == 1
    assert task["meta"]["succeeded"] == task["meta"]["failed"] == task["meta"]["cancelled"] == 1


@pytest.mark.parametrize("mode", ["read", "full"])
def test_copied_mcp_configs_run_the_correct_tools(batch, mode):
    client, engine, calls, *_ = batch
    result = client.get("/api/settings/mcp", params={"mode": mode})
    assert result.status_code == 200
    assert "dummy-secret-key" not in result.text and "no-store" in result.headers["cache-control"]
    spec = json.loads(result.json()["json"])["mcpServers"]["paper-rag"]
    assert tomllib.loads(result.json()["toml"])["mcp_servers"]["paper-rag"] == spec
    assert spec["env"]["PAPER_RAG_CONFIG"] == str(engine.config.config_path.resolve())
    assert spec["env"]["PAPER_RAG_MCP_READ_ONLY"] == ("1" if mode == "read" else "0")

    async def verify():
        params = StdioServerParameters(command=spec["command"], args=spec["args"],
                                       env={**os.environ, **spec["env"]})
        async with stdio_client(params) as streams:
            async with ClientSession(*streams) as session:
                await session.initialize()
                names = {tool.name for tool in (await session.list_tools()).tools}
                assert "search_theory" in names and "search_primary" in names
                assert len(names) == (16 if mode == "read" else 20)
                for name in ("sync_knowledge_base", "add_kb_gap"):
                    assert (name in names) == (mode == "full")
                if mode == "full":
                    script = client.get("/assets/app.js").text
                    prompt = script.split("function mcpAgentPrompt(", 1)[1].split("return paragraphs.join", 1)[0]
                    assert all(name in prompt for name in names)
                    assert "PAPER_RAG_MCP_READ_ONLY=0" in prompt
    anyio.run(verify)
    assert calls == []


def test_batch_summary_serial_queue_and_cancel_from_queue(batch):
    """Distinct summary batches queue serially behind active run, reject duplicate scope with 409, and allow cancelling queued jobs."""
    client, engine, calls, gate, entered = batch
    gate.clear()
    r1 = client.post(BATCH, json={"kb": "theory", "paths": ["书目/乙.md"], "concurrency": 1})
    assert r1.status_code == 202 and entered.wait(3)
    assert r1.json()["queued"] is False
    tid1 = r1.json()["task_id"]

    # Second distinct batch queues cleanly
    r2 = client.post(BATCH, json={"kb": "theory", "paths": ["书目/子类/丁.md"], "concurrency": 1})
    assert r2.status_code == 202 and r2.json()["queued"] is True
    tid2 = r2.json()["task_id"]

    # Third distinct batch queues cleanly and is cancelled before starting
    r3 = client.post(BATCH, json={"kb": "theory", "paths": ["别处/戊.txt"], "concurrency": 1})
    assert r3.status_code == 202 and r3.json()["queued"] is True
    tid3 = r3.json()["task_id"]

    # Duplicate of queued scope is still rejected with 409
    assert client.post(BATCH, json={"kb": "theory", "paths": ["书目/子类/丁.md"], "concurrency": 1}).status_code == 409

    # Cancel tid3 while still queued
    assert client.post(f"{BATCH}/{tid3}/cancel").is_success
    t3_done = _finish(client, tid3)
    assert t3_done["meta"].get("cancelled_from_queue") is True

    # Release gate -> tid1 finishes, then tid2 runs automatically
    gate.set()
    t1_done = _finish(client, tid1)
    t2_done = _finish(client, tid2)
    assert t1_done["meta"]["succeeded"] == 1
    assert t2_done["meta"]["succeeded"] == 1
    assert engine.studio_store.get_annotation("theory", "书目/乙.md")["ai_summary"] == "模拟摘要"
    assert engine.studio_store.get_annotation("theory", "书目/子类/丁.md")["ai_summary"] == "模拟摘要"
    assert not engine.studio_store.get_annotation("theory", "别处/戊.txt")["ai_summary"]
