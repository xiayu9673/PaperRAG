"""Synthetic audio only. No cloud credentials or user recordings."""
import asyncio
import base64
import io
import json
import sys
import threading
import time
import wave

import httpx
import numpy as np
import pytest
from starlette.testclient import TestClient

from paper_rag import backup
from paper_rag.feedback import InputProblem
from paper_rag.transcription import audio, qwen
from paper_rag.web_server import create_app
from tests.test_review_core import review  # noqa: F401


def recording(seconds=5, freq=440):
    data = io.BytesIO()
    with wave.open(data, "wb") as file:
        file.setparams((1, 2, audio.RATE, 0, "NONE", "not compressed"))
        file.writeframes((np.sin(np.arange(int(seconds * audio.RATE)) * (2*np.pi*freq/audio.RATE))
                          * 13000).astype("<i2").tobytes())
    return data.getvalue()


def event(text="原话。", a=120, b=560, **extra):
    return {"output": {"text": text, "sentence": dict(text=text, begin_time=a, end_time=b,
                                                       sentence_id=1, sentence_end=extra.pop("sentence_end", True), **extra)},
            "usage": {"total_tokens": 20, "input_tokens": 16, "output_tokens": 4}}


def test_cut_pause_and_lossless_reconstruction():
    wav = bytearray(recording(600))
    with wave.open(io.BytesIO(wav)) as reader:
        samples = reader.readframes(reader.getnframes())
    wav[44 + 202*32000:44 + 203*32000] = bytes(32000)
    rec = audio.prepare(io.BytesIO(wav), ".wav")
    try:
        assert len(rec.boundaries) == 4 and 202 < rec.boundaries[1]/audio.RATE < 203
        chunks = []
        for i in range(3):
            data = rec.clip(i)
            assert len(base64.b64encode(data)) < 10_000_000
            with wave.open(io.BytesIO(data)) as part:
                assert part.getnframes() <= 220 * audio.RATE
                chunks.append(part.readframes(part.getnframes()))
        assert b"".join(chunks) == wav[44:] and samples != wav[44:]
    finally:
        rec.pcm.close()


def test_sse_finalizes_word_offsets_and_never_concatenates_hypotheses():
    lines = [event("错", sentence_end=False), event("问？答。", words=[
        dict(begin_time=20, end_time=220, text="问", punctuation="？", fixed=True),
        dict(begin_time=300, end_time=600, text="答", punctuation="。", fixed=True)])]

    def send(req):
        assert str(req.url) == qwen.endpoint("ws-1")
        assert req.headers["Authorization"] == "Bearer secret_test" and req.headers["X-DashScope-SSE"] == "enable"
        body = json.loads(req.content)
        assert body["parameters"] == {"format":"wav", "sample_rate":"16000", "keep_dialect":True}
        assert body["model"] == qwen.MODEL
        assert body["input"]["messages"] == [{"role":"user", "content":[
            {"type":"input_audio", "input_audio":{"data":"data:audio/wav;base64,YQ=="}}]}]
        return httpx.Response(200, headers={"Content-Type":"text/event-stream; charset=utf-8"},
                              text="".join("data: " + json.dumps(e) + "\n\n" for e in lines))
    data = asyncio.run(qwen.recognize(b"a","ws-1","secret_test","dialect",2,210000,2000,
                                      transport=httpx.MockTransport(send)))
    assert [(r["text"], r["start_ms"], r["end_ms"]) for r in data["turns"]] == [
        ("问？",210020,210220), ("答。",210300,210600)]
    assert data["usage"]["total_tokens"] == 20
    lines.pop()
    with pytest.raises(InputProblem):
        asyncio.run(qwen.recognize(b"a","ws-1","secret_test","dialect",2,210000,2000,
                                   transport=httpx.MockTransport(send)))


def test_diarization_no_dialect_or_identity_guess_and_coarse_fallback():
    payload = event("答。", speaker_id=0)
    out = payload["output"]
    out.update(text="问？答。", sentences=[event("问？", 0, 100, speaker_id=1)["output"]["sentence"], out["sentence"]])

    def send(req):
        opts = json.loads(req.content)["parameters"]
        assert opts["speaker_diarization_enabled"] and "keep_dialect" not in opts
        return httpx.Response(200, json=payload)
    def run():
        return asyncio.run(qwen.recognize(b"","ws","test","speakers",3,300000,2000,
                                          transport=httpx.MockTransport(send)))["turns"]
    assert [r["speaker"] for r in run()] == ["片段 3 · 说话人 1","片段 3 · 说话人 0"]
    del out["sentences"]
    assert run() == [dict(text="问？答。", clip=3, start_ms=300000, end_ms=302000, timing="clip", speaker="")]


@pytest.mark.parametrize("workspace", ["", "a/path", "sk-example", "x@cn", "foo.com", "x:80", "-abc", "a\nh"])
def test_workspace_is_one_label(workspace):
    with pytest.raises(InputProblem):
        qwen.endpoint(workspace)


BASE = "/api/transcription/"


def preview(client, **options):
    payload = dict(project="甲", mode="dialect", folder="01_访谈转录", workspace="ws-1")
    raw = options.pop("wav", None)
    return client.post(BASE + "preview", data={**payload, **options},
                       files={"recording": ("私密.wav", raw if raw is not None else recording(), "audio/wav")})


def start(client, token, **patch):
    return client.post(BASE + "start", json={**dict(project="甲", confirmed=True,
                                                      key="test_key_no_log", token=token), **patch})


def wait(client, tid):
    for _ in range(500):
        for task in client.get("/api/tasks").json()["recent"]:
            if task["task_id"] == tid:
                return task
        time.sleep(.02)
    raise AssertionError("task did not settle")


def session(review):
    return TestClient(create_app(engine=review.engine), headers={"X-PaperRAG-Library":backup.workspace(review.engine.config)})


def test_grant_resume_after_restart_correct_audio_no_leaks(review, monkeypatch):
    monkeypatch.setattr(audio, "CLIP_SECONDS", 2)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    seen = []
    real = qwen.recognize

    async def fake(*args):
        def send(request):
            seen.append(args[4])
            assert "私密" not in request.content.decode()
            if seen == [1, 2]:
                return httpx.Response(401, text="test_key_no_log /private/server")
            return httpx.Response(200, json=event(f"第{args[4]}片。"))
        return await real(*args, transport=httpx.MockTransport(send))
    monkeypatch.setattr(qwen, "recognize", fake)
    root = review.engine.config.primary_dir / "甲"
    with session(review) as client:
        assert preview(client, project="外部").is_error
        assert preview(client, folder="02_政策与档案").is_error
        assert preview(client, folder="../其他").is_error
        assert preview(client, wav=b"wrong").is_error
        assert client.post(BASE+"list",json={"project":"甲"},headers={"X-PaperRAG-Library":"bad"}).is_error
        data = preview(client).json()
        assert data["done"] == 0 and data["total"] == 3
        token = data["token"]
        assert start(client, token, confirmed=False).is_error
        assert start(client, token, project="乙").is_error
        assert start(client, token, key="").is_error
        assert not seen
        response = start(client, token).json()
        assert start(client, token).is_error
        failure = wait(client, response["task_id"])
        assert failure["status"] == "error" and "1/3" in failure["error"]
        assert "test_key_no_log" not in str(failure) and "/private/server" not in str(failure)
        assert "test_key_no_log" not in next(root.rglob("*.pending")).read_text()
        assert not list(root.rglob("*.json"))
        assert not client.post(BASE+"list",json={"project":"乙"}).json()["pending"]
    with session(review) as client:
        job = client.post(BASE+"list",json={"project":"甲"}).json()["pending"][0]
        assert job["done"] == 1 and job["job"] == response["job"]
        assert preview(client, resume=job["job"], wav=recording(freq=120)).is_error
        assert preview(client, resume=job["job"], mode="speakers").is_error
        retry = preview(client, resume=job["job"]).json()
        assert retry["done"] == 1 and retry["start_ms"] > 0
        assert retry["estimate"][1] < data["estimate"][1]
        assert seen == [1,2]
        task = wait(client,start(client,retry["token"]).json()["task_id"])
        assert task["status"] == "done",task
        assert seen == [1,2,2,3]
        assert not list(root.rglob("*.pending"))
        assert len(list(root.rglob("*.json"))) == 1
        path = task["meta"]["path"]
        raw = (root / path).read_text()
        assert not any(k in raw for k in ("test_key_no_log", "base64", "DASHSCOPE"))
        doc = review.handle("open", dict(project="甲",rel_path=path))
        assert not doc["confirmed"] and doc["source_digest"] == task["meta"]["digest"]
        assert [t["original"] for t in doc["segments"]] == ["第1片。","第2片。","第3片。"]
        assert doc["segments"][1]["start"] == (retry["start_ms"] + 120)/1000
        assert review.handle("list",{"project":"甲"})["files"][0]["material_kind"] == "interview"


def test_stop_blocks_followup_and_guards_projects(review, monkeypatch):
    monkeypatch.setattr(audio,"CLIP_SECONDS",2)
    gate = threading.Event()
    entered = threading.Event()
    calls = []

    async def fake(*args):
        calls.append(args[4])
        entered.set()
        await asyncio.to_thread(gate.wait, 5)
        return dict(usage={}, text="问", turns=[dict(start_ms=10,end_ms=600,text="问",timing="sentence")])
    monkeypatch.setattr(qwen,"recognize",fake)
    with session(review) as client:
        token = preview(client).json()["token"]
        response = start(client,token).json()
        assert entered.wait(5)
        assert client.post("/api/project/delete",json={"project":"甲"}).status_code == 409
        stop = dict(project="甲",task_id=response["task_id"])
        assert client.post(BASE+"stop",json=stop).is_success
        gate.set()
        task = wait(client,stop["task_id"])
        assert task["status"]=="stopped" and task["current"] == 1 and calls == [1]
        drop = dict(project="甲",job=response["job"])
        assert client.post(BASE+"discard",json=drop).is_error
        assert client.post(BASE+"discard",json=dict(**drop,confirmed=True)).is_success
        assert not client.post(BASE+"list",json={"project":"甲"}).json()["pending"]


@pytest.mark.skipif(sys.platform != "darwin",reason="macOS Core Audio conversion")
def test_macos_m4a_decode_from_real_native_encoder(tmp_path):
    import subprocess
    wav = tmp_path / "原件.wav"
    m4a = tmp_path / "原录音.m4a"
    wav.write_bytes(recording(3))
    subprocess.run(["/usr/bin/afconvert","-f","m4af","-d","aac",str(wav),str(m4a)], check=True)
    original = m4a.read_bytes()
    with m4a.open("rb") as stream:
        track = audio.prepare(stream, ".m4a")
    try:
        assert abs(track.boundaries[-1]/audio.RATE-3) < .03
        assert len(track.clip(0)) > 94000 and m4a.read_bytes() == original
    finally:
        track.pcm.close()


def test_cancel_changed_project_and_external_link_blocked_before_send(review, monkeypatch, tmp_path):
    calls = []
    async def unexpected(*args):
        calls.append(args[4])
    monkeypatch.setattr(qwen,"recognize",unexpected)
    root = review.engine.config.primary_dir / "甲"
    with session(review) as client:
        token = preview(client).json()["token"]
        assert client.post(BASE+"cancel-preview",json=dict(token=token)).is_success
        assert start(client, token).is_error
        old = preview(client).json()["token"]
        root.rename(root.with_name("改名前的甲"))
        root.mkdir()
        assert start(client, old).is_error
        if sys.platform != "win32":
            token = preview(client).json()["token"]
            (root/"01_访谈转录").symlink_to(tmp_path,target_is_directory=True)
            assert start(client,token).is_error
            assert preview(client).is_error
        assert not calls


def test_durable_last_receipt_local_only_retry_and_name_collision(review, monkeypatch):
    root = review.engine.config.primary_dir / "甲"
    folder = root/"01_访谈转录"
    folder.mkdir()
    existing = folder/"私密 · 转录稿.json"
    previous = b'{"time_unit":"ms","sentences":[{"start_ms":1,"text":"prior"}]}'
    existing.write_bytes(previous)
    seen = []
    async def fake(*args):
        seen.append(args[4])
        return dict(usage={},text="问：原话",turns=[
            dict(start_ms=0,end_ms=5000,text="问：原话",timing="clip")])
    monkeypatch.setattr(qwen,"recognize",fake)
    with session(review) as client:
        token = preview(client).json()["token"]
        second = preview(client).json()["token"]
        with monkeypatch.context() as m:
            def fail(*args):
                raise PermissionError("private local data")
            m.setattr(review.engine.studio_store,"set_material_kind",fail)
            task = wait(client, start(client,token).json()["task_id"])
        assert task["status"]=="error" and "1/1" in task["error"]
        assert "private local data" not in task["error"]
        assert start(client,second).is_error
        assert [existing] == list(folder.glob("*.json"))
        p = preview(client).json()
        assert p["done"]==p["total"]==1 and p["estimate"]==[0,0]
        task = wait(client, start(client,p["token"],key="").json()["task_id"])
        assert task["status"]=="done" and task["meta"]["searchable"]
        assert seen == [1] and existing.read_bytes() == previous
        assert len(list(folder.glob("*.json"))) == 2
        doc = review.handle("open",dict(project="甲",rel_path=task["meta"]["path"]))
        assert doc["segments"][0]["source_timing"] == "clip"
        assert doc["segments"][0]["original"] == "问：原话"
        assert preview(client).json()["repeated"]


def test_successful_transcript_still_available_after_sync_problem(review,monkeypatch):
    async def fake(*args):
        return dict(usage={},text="原话",turns=[dict(start_ms=50,end_ms=1400,text="原话",timing="sentence")])
    def failed_sync(**kwargs):
        raise RuntimeError("secret detail")
    monkeypatch.setattr(qwen,"recognize",fake)
    monkeypatch.setattr(review.engine,"sync_primary",failed_sync)
    with session(review) as client:
        task = wait(client,start(client,preview(client).json()["token"]).json()["task_id"])
        assert task["status"]=="attention" and not task["meta"]["searchable"]
        assert "secret detail" not in str(task)
        assert not client.post(BASE+"list",json={"project":"甲"}).json()["pending"]
        doc = review.handle("open",dict(project="甲",rel_path=task["meta"]["path"]))
        assert doc["segments"][0]["original"]=="原话"


def test_vendor_redirect_rejected_without_forwarding_authorization():
    urls = []
    def redirect(request):
        urls.append(request.url.host)
        return httpx.Response(307,headers={"Location":"https://example.invalid/"})
    with pytest.raises(InputProblem):
        asyncio.run(qwen.recognize(b"a","ws-1","secret_test","dialect",1,0,1000,
                                   transport=httpx.MockTransport(redirect)))
    assert urls == ["ws-1.cn-beijing.maas.aliyuncs.com"]
