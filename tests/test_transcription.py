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
from paper_rag.transcription import audio, crosscheck, doubao, filetrans, hunyuan, ledger, qwen, service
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
        return asyncio.run(qwen.recognize(b"","ws-1","test","speakers",3,300000,2000,
                                          transport=httpx.MockTransport(send)))["turns"]
    assert [r["speaker"] for r in run()] == ["片段 3 · 说话人 1","片段 3 · 说话人 0"]
    del out["sentences"]
    assert run() == [dict(text="问？答。", clip=3, start_ms=300000, end_ms=302000, timing="clip", speaker="")]


@pytest.mark.parametrize("workspace", ["9779446", "a/path", "sk-example", "x@cn", "foo.com", "https://evil.example.com/v1", "x:80", "-abc", "a\nh", "bareword"])
def test_workspace_rejects_invalid_values(workspace):
    with pytest.raises(InputProblem):
        qwen.endpoint(workspace)


def test_workspace_standard_and_official_beijing_endpoints():
    assert qwen.endpoint("") == "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
    assert qwen.endpoint("https://dashscope.aliyuncs.com/compatible-mode/v1") == qwen.endpoint("")
    assert qwen.endpoint("https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1") == (
        "https://cn-beijing.maas.qianwenaiapi.com/api/v1/services/aigc/multimodal-generation/generation"
    )
    assert filetrans.endpoint("") == "https://dashscope.aliyuncs.com/api/v1/services/audio/asr/transcription"
    assert filetrans.endpoint("cn-beijing") == (
        "https://cn-beijing.maas.qianwenaiapi.com/api/v1/services/audio/asr/transcription"
    )
    assert qwen.endpoint("llm-abc12345") == "https://llm-abc12345.cn-beijing.maas.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
    assert qwen.endpoint("ws-1") == "https://ws-1.cn-beijing.maas.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"


def test_qwen_flash_400_raises_rejected_and_does_not_mark_billed():
    def send(_req):
        return httpx.Response(400, json={"code": "BadRequest.IllegalEndpoint", "message": "Workspace endpoint is invalid."})

    with pytest.raises(qwen.Rejected) as exc_info:
        asyncio.run(qwen.recognize(recording(1.0), "ws-1", "k", "dialect", 1, 0, 1000, transport=httpx.MockTransport(send)))
    assert "留空" in str(exc_info.value)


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


def test_session_key_works_with_empty_standard_workspace(review):
    with session(review) as client:
        s = client.post(BASE + "configure", json={"provider": "qwen", "workspace": "", "key": "qwen_std_key"}).json()
        assert s["workspace"] == ""
        assert s["endpoint_host"] == "dashscope.aliyuncs.com"
        assert s["session"] is True
        assert s["key_configured"] is True
        pv = preview(client, workspace="").json()
        assert pv["key_configured"] is True
        assert pv["endpoint"] == qwen.endpoint("")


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


def _filetrans_result(duration_ms=5000, sentences=None, full_text=None):
    if sentences is None:
        sentences = [
            dict(
                text="问：方言原话？",
                begin_time=100,
                end_time=1800,
                speaker_id=0,
                words=[
                    dict(begin_time=100, end_time=1800, text="问：方言原话", punctuation="？", fixed=True),
                ],
            ),
            dict(
                text="答：没问题。",
                begin_time=2100,
                end_time=4200,
                speaker_id=1,
            ),
        ]
    text = full_text if full_text is not None else "".join(s["text"] for s in sentences)
    return {
        "properties": {"original_duration_in_milliseconds": duration_ms},
        "transcripts": [{"channel_id": 0, "text": text, "sentences": sentences}],
    }


def _policy_payload(acl="private", host="https://dashscope-file-mgr.oss-cn-beijing.aliyuncs.com", upload_dir="temp/abc"):
    return {
        "data": {
            "upload_host": host,
            "upload_dir": upload_dir,
            "oss_access_key_id": "oss_id",
            "signature": "sig",
            "policy": "pol",
            "x_oss_object_acl": acl,
            "x_oss_forbid_overwrite": "true",
        }
    }


def test_long_form_audio_wav_and_aac_compaction(monkeypatch):
    wav = recording(3)
    rec = audio.prepare(io.BytesIO(wav), ".wav", long_form=True)
    try:
        assert rec.container == "wav"
        assert rec.boundaries == [0, 3 * audio.RATE]
        assert rec.byte_size == 44 + 3 * audio.RATE * 2
        with wave.open(rec.pcm, "rb") as reader:
            assert reader.getparams()[:3] == (1, 2, audio.RATE)
            assert reader.getnframes() == 3 * audio.RATE
    finally:
        rec.pcm.close()

    if sys.platform == "darwin":
        monkeypatch.setattr(audio, "TEMP_LIMIT", 50_000)
        compact = audio.prepare(io.BytesIO(wav), ".wav", long_form=True)
        try:
            assert compact.container == "m4a"
            assert 0 < compact.byte_size <= 50_000
            assert compact.boundaries == [0, 3 * audio.RATE]
            compact.pcm.seek(0)
            decoded = audio.prepare(compact.pcm, ".m4a", long_form=True)
            try:
                assert abs(decoded.boundaries[-1] - 3 * audio.RATE) < int(0.1 * audio.RATE)
            finally:
                decoded.pcm.close()
        finally:
            compact.pcm.close()


@pytest.mark.parametrize("bad_url", [
    "http://bucket.oss-cn-beijing.aliyuncs.com/a",
    "https://example.com/a",
    "https://oss-cn-beijing.aliyuncs.com.evil.com/a",
    "https://bucket.oss-cn-beijing.aliyuncs.com/a#frag",
    "https://bucket.oss-cn-beijing.aliyuncs.com/a?x=1",
    "https://bucket.oss-cn-beijing.aliyuncs.com\\a",
])
def test_filetrans_oss_url_validation(bad_url):
    with pytest.raises(InputProblem):
        filetrans._oss_url(bad_url, upload=True)


def test_filetrans_decode_unlocated_preserved_and_mismatch_rejected():
    payload = _filetrans_result(
        duration_ms=5000,
        sentences=[
            dict(text="有时间。", begin_time=100, end_time=1500, speaker_id=0),
            dict(text="无时间。", speaker_id=1),
        ],
    )
    decoded = filetrans._decode(payload, 5000, speakers=True, usage={"total_tokens": 88, "input_tokens": 60, "output_tokens": 28})
    assert decoded["usage"]["total_tokens"] == 88
    assert [(t["speaker"], t["timing"], t["start_ms"]) for t in decoded["turns"]] == [
        ("说话人 0", "sentence", 100),
        ("说话人 1", "unlocated", None),
    ]
    # Duration drift beyond 1500 ms rejected
    with pytest.raises(InputProblem):
        filetrans._decode(_filetrans_result(duration_ms=8000), 5000, speakers=False, usage={})
    # Missing sentence text coverage rejected
    with pytest.raises(InputProblem):
        filetrans._decode(_filetrans_result(full_text="有时间。漏掉了一整段内容。"), 5000, speakers=False, usage={})
    # Non-zero channel rejected
    bad_ch = _filetrans_result()
    bad_ch["transcripts"][0]["channel_id"] = 1
    with pytest.raises(InputProblem):
        filetrans._decode(bad_ch, 5000, speakers=False, usage={})


def test_filetrans_protocol_no_key_leak_and_private_acl_enforced():
    wav = recording(2)
    rec = audio.prepare(io.BytesIO(wav), ".wav", long_form=True)
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, str(req.url), req.headers.get("authorization", "")))
        if req.url.path == "/api/v1/uploads":
            assert req.headers["authorization"] == "Bearer secret_ft_key"
            return httpx.Response(200, json=_policy_payload())
        if req.url.host.endswith("aliyuncs.com") and req.method == "POST" and "maas" not in req.url.host:
            assert "authorization" not in req.headers
            body = req.read()
            assert "私密".encode() not in body and b"secret_ft_key" not in body
            return httpx.Response(200, text="")
        if req.url.path.endswith("/services/audio/asr/transcription"):
            assert req.headers["x-dashscope-async"] == "enable"
            assert req.headers["x-dashscope-ossresourceresolve"] == "enable"
            payload = json.loads(req.content)
            assert payload["model"] == filetrans.MODEL
            assert payload["parameters"] == {
                "channel_id": [0],
                "diarization_enabled": True,
                "keep_dialect": True,
                "speaker_count": 3,
            }
            return httpx.Response(200, json={"output": {"task_id": "task_ok_123"}})
        if req.url.path.endswith("/tasks/task_ok_123"):
            assert req.headers["authorization"] == "Bearer secret_ft_key"
            return httpx.Response(200, json={
                "output": {
                    "task_id": "task_ok_123",
                    "task_status": "SUCCEEDED",
                    "results": [{"subtask_status": "SUCCEEDED", "transcription_url": "https://res.oss-cn-beijing.aliyuncs.com/r.json?Expires=1&Signature=abc"}],
                },
                "usage": {"total_tokens": 42, "input_tokens": 30, "output_tokens": 12},
            })
        if req.url.host == "res.oss-cn-beijing.aliyuncs.com":
            assert "authorization" not in req.headers
            return httpx.Response(200, json=_filetrans_result(duration_ms=2000))
        raise AssertionError(f"Unexpected request {req.url}")

    draft = service.Draft(
        recording=rec, project="甲", folder="01_访谈转录", filename="试 · 转录稿.json",
        mode="both", workspace="ws-1", root_id=("", 0, 0), job="0" * 64, previous="",
        results=[], engine=service.ENGINE_FILETRANS, speaker_count=3,
    )
    checkpoints = []

    async def cp():
        checkpoints.append(dict(draft.remote))

    try:
        res = asyncio.run(filetrans.run(
            draft, "secret_ft_key", lambda *_: None, cp, lambda: None,
            transport=httpx.MockTransport(handler),
        ))
        assert [c["phase"] for c in checkpoints] == ["uncertain", "submitted"]
        assert checkpoints[-1]["task_id"] == "task_ok_123"
        assert res["usage"]["total_tokens"] == 42
        assert [t["speaker"] for t in res["turns"]] == ["说话人 0", "说话人 1"]
    finally:
        rec.pcm.close()

    # Non-private ACL rejected before upload
    rec2 = audio.prepare(io.BytesIO(wav), ".wav", long_form=True)
    draft2 = service.Draft(
        recording=rec2, project="甲", folder="01_访谈转录", filename="试 · 转录稿.json",
        mode="dialect", workspace="ws-1", root_id=("", 0, 0), job="1" * 64, previous="",
        results=[], engine=service.ENGINE_FILETRANS,
    )
    try:
        with pytest.raises(InputProblem, match="私有临时上传"):
            asyncio.run(filetrans.run(
                draft2, "secret_ft_key", lambda *_: None, cp, lambda: None,
                transport=httpx.MockTransport(lambda _: httpx.Response(200, json=_policy_payload(acl="public-read"))),
            ))
    finally:
        rec2.pcm.close()


def test_filetrans_uncertain_blocks_resubmit_and_401_reverts_ready(review, monkeypatch):
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    submit_status = [401]
    submits = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v1/uploads":
            return httpx.Response(200, json=_policy_payload())
        if req.method == "POST" and "maas" not in req.url.host:
            return httpx.Response(200, text="")
        if req.url.path.endswith("/services/audio/asr/transcription"):
            submits.append(submit_status[0])
            code = submit_status[0]
            if code == 401:
                return httpx.Response(401, text="bad_key")
            return httpx.Response(503, text="ambiguous_gateway_timeout")
        raise AssertionError(req.url)

    real_run = filetrans.run
    async def patched_run(*args, **kwargs):
        return await real_run(*args, transport=httpx.MockTransport(handler))
    monkeypatch.setattr(filetrans, "run", patched_run)

    with session(review) as client:
        # Invalid speaker_count rejected
        assert preview(client, engine="filetrans", mode="both", speaker_count="1").is_error
        assert preview(client, engine="filetrans", mode="both", speaker_count="101").is_error

        p1 = preview(client, engine="filetrans", mode="both", speaker_count="2").json()
        assert p1["engine"] == "filetrans" and p1["remote_phase"] == "ready" and p1["can_start"]
        t1 = wait(client, start(client, p1["token"]).json()["task_id"])
        assert t1["status"] == "error" and "访问授权无效" in t1["error"]
        pending = client.post(BASE + "list", json={"project": "甲"}).json()["pending"]
        assert pending[0]["remote_phase"] == "ready" and not pending[0]["direct_resume"]

        # Now trigger ambiguous 503 during submit -> locks to uncertain!
        submit_status[0] = 503
        p2 = preview(client, engine="filetrans", mode="both", speaker_count="2", resume=pending[0]["job"]).json()
        t2 = wait(client, start(client, p2["token"]).json()["task_id"])
        assert t2["status"] == "error" and "避免重复计费" in t2["error"]
        pending2 = client.post(BASE + "list", json={"project": "甲"}).json()["pending"]
        assert pending2[0]["remote_phase"] == "uncertain" and pending2[0]["direct_resume"]

        # Direct resume-preview shows blocked state and backend refuses start
        rp = client.post(BASE + "resume-preview", json={"project": "甲", "job": pending2[0]["job"]}).json()
        assert not rp["can_start"] and rp["remote_phase"] == "uncertain"
        assert start(client, rp["token"]).is_error
        assert len(submits) == 2

        # Discard clears uncertain job
        assert client.post(BASE + "discard", json={"project": "甲", "job": pending2[0]["job"], "confirmed": True}).is_success
        assert not client.post(BASE + "list", json={"project": "甲"}).json()["pending"]


def test_filetrans_pause_poll_direct_resume_across_restart_and_cross_mode_comparison(review, monkeypatch):
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.setattr(filetrans, "POLL_INTERVAL", 0.05)
    root = review.engine.config.primary_dir / "甲"
    wav = recording(4)

    # First create a Flash transcript for the same audio
    async def fake_flash(*args):
        return dict(usage={"total_tokens": 10}, text="分片原话。", turns=[
            dict(start_ms=100, end_ms=900, text="分片原话。", timing="sentence", speaker="", clip=1),
        ])
    monkeypatch.setattr(qwen, "recognize", fake_flash)
    with session(review) as client:
        pf = preview(client, wav=wav).json()
        tf = wait(client, start(client, pf["token"]).json()["task_id"])
        assert tf["status"] == "done"
        flash_path = tf["meta"]["path"]

    # Now run Filetrans on the exact same recording: upload -> submit -> poll RUNNING -> pause -> restart -> direct resume -> SUCCEEDED
    uploads = []
    submits = []
    polls = []
    entered_poll = threading.Event()
    allow_succeed = threading.Event()

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v1/uploads":
            uploads.append(1)
            return httpx.Response(200, json=_policy_payload())
        if req.method == "POST" and "maas" not in req.url.host:
            return httpx.Response(200, text="")
        if req.url.path.endswith("/services/audio/asr/transcription"):
            submits.append(1)
            return httpx.Response(200, json={"output": {"task_id": "ft_resume_99"}})
        if req.url.path.endswith("/tasks/ft_resume_99"):
            polls.append(1)
            entered_poll.set()
            if not allow_succeed.is_set():
                return httpx.Response(200, json={"output": {"task_id": "ft_resume_99", "task_status": "RUNNING"}})
            return httpx.Response(200, json={
                "output": {
                    "task_id": "ft_resume_99",
                    "task_status": "SUCCEEDED",
                    "results": [{"subtask_status": "SUCCEEDED", "transcription_url": "https://res.oss-cn-beijing.aliyuncs.com/out.json"}],
                },
                "usage": {"total_tokens": 55, "input_tokens": 40, "output_tokens": 15},
            })
        if req.url.host == "res.oss-cn-beijing.aliyuncs.com":
            return httpx.Response(200, json=_filetrans_result(
                duration_ms=4000,
                sentences=[
                    dict(text="第一句原话。", begin_time=200, end_time=1400, speaker_id=0),
                    dict(text="第二句无码。", speaker_id=1),
                ],
            ))
        raise AssertionError(req.url)

    real_run = filetrans.run
    async def patched_run(*args, **kwargs):
        return await real_run(*args, transport=httpx.MockTransport(handler))
    monkeypatch.setattr(filetrans, "run", patched_run)

    with session(review) as client:
        pl = preview(client, engine="filetrans", mode="both", speaker_count="2", wav=wav).json()
        assert pl["repeated"] and len(pl["existing"]) == 1 and pl["existing"][0]["path"] == flash_path
        started = start(client, pl["token"]).json()
        assert entered_poll.wait(5)
        assert client.post(BASE + "stop", json={"project": "甲", "task_id": started["task_id"]}).is_success
        stopped = wait(client, started["task_id"])
        assert stopped["status"] == "stopped" and "暂停本机查询" in stopped["summary"]
        assert "可能继续运行并计费" in stopped["detail"]
        job_id = started["job"]

    # Simulate backend restart: direct resume without re-uploading audio
    allow_succeed.set()
    with session(review) as client:
        listed = client.post(BASE + "list", json={"project": "甲"}).json()["pending"]
        assert len(listed) == 1 and listed[0]["job"] == job_id and listed[0]["direct_resume"]
        rp = client.post(BASE + "resume-preview", json={"project": "甲", "job": job_id}).json()
        assert rp["estimate"] == [0, 0] and rp["remote_phase"] == "submitted" and rp["can_start"]
        done = wait(client, start(client, rp["token"]).json()["task_id"])
        assert done["status"] == "done" and done["meta"]["searchable"]
        assert len(uploads) == 1 and len(submits) == 1 and len(polls) >= 2
        assert done["meta"]["path"] != flash_path
        assert len(list(root.rglob("*.json"))) == 2
        assert "1 句缺少可靠时间码" in done["detail"]
        doc = review.handle("open", dict(project="甲", rel_path=done["meta"]["path"]))
        assert [(s["speaker"], s["original"], s.get("source_timing"), s["start"]) for s in doc["segments"]] == [
            ("说话人 0", "第一句原话。", "sentence", 0.2),
            ("说话人 1", "第二句无码。", "unlocated", None),
        ]


def test_filetrans_stop_upload_and_legacy_flash_pending_compat(review, monkeypatch):
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    root = review.engine.config.primary_dir / "甲"
    # 1. Stop during upload before submit -> zero submits, phase stays ready
    entered_upload = threading.Event()
    release_upload = threading.Event()
    submits = []

    async def upload_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v1/uploads":
            return httpx.Response(200, json=_policy_payload())
        if req.method == "POST" and "maas" not in req.url.host:
            entered_upload.set()
            await asyncio.to_thread(release_upload.wait, 5)
            async for _ in req.stream:
                pass
            return httpx.Response(200, text="")
        submits.append(1)
        return httpx.Response(200, json={"output": {"task_id": "should_not_happen"}})

    real_run = filetrans.run
    async def patched_run(*args, **kwargs):
        return await real_run(*args, transport=httpx.MockTransport(upload_handler))
    monkeypatch.setattr(filetrans, "run", patched_run)

    with session(review) as client:
        p = preview(client, engine="filetrans", mode="dialect").json()
        res = start(client, p["token"]).json()
        assert entered_upload.wait(5)
        assert client.post(BASE + "stop", json={"project": "甲", "task_id": res["task_id"]}).is_success
        release_upload.set()
        stopped = wait(client, res["task_id"])
        assert stopped["status"] == "stopped" and "停止上传" in stopped["summary"] and not submits
        assert client.post(BASE + "discard", json={"project": "甲", "job": res["job"], "confirmed": True}).is_success

    # 2. Legacy Phase 1 Flash pending file resumes cleanly
    wav = recording(4)
    monkeypatch.setattr(audio, "CLIP_SECONDS", 2)
    rec = audio.prepare(io.BytesIO(wav), ".wav", long_form=False)
    legacy_job = service._legacy_identity(rec.sha256, rec.boundaries, "dialect", "01_访谈转录")
    expected_total = len(rec.boundaries) - 1
    rec.pcm.close()
    cache = root / service.CACHE
    cache.mkdir(parents=True, exist_ok=True)
    (cache / f"{legacy_job}.pending").write_text(json.dumps({
        "id": legacy_job,
        "name": "私密 · 转录稿.json",
        "mode": "dialect",
        "folder": "01_访谈转录",
        "total": expected_total,
        "results": [dict(offset_ms=0, duration_ms=2000, usage={}, text="旧片1。", turns=[
            dict(start_ms=50, end_ms=800, text="旧片1。", timing="sentence", speaker="", clip=1),
        ])],
    }, ensure_ascii=False), encoding="utf-8")

    async def fake_flash(*args):
        return dict(usage={}, text=f"新片{args[4]}。", turns=[
            dict(start_ms=args[5] + 50, end_ms=args[5] + 800, text=f"新片{args[4]}。", timing="sentence", speaker="", clip=args[4]),
        ])
    monkeypatch.setattr(qwen, "recognize", fake_flash)
    with session(review) as client:
        listed = client.post(BASE + "list", json={"project": "甲"}).json()["pending"]
        assert len(listed) == 1 and listed[0]["job"] == legacy_job and listed[0]["engine"] == "flash"
        pr = preview(client, resume=legacy_job, wav=wav).json()
        assert pr["done"] == 1 and pr["total"] == expected_total
        done = wait(client, start(client, pr["token"]).json()["task_id"])
        assert done["status"] == "done"
        doc = review.handle("open", dict(project="甲", rel_path=done["meta"]["path"]))
        assert doc["segments"][0]["original"] == "旧片1。"
        assert len(doc["segments"]) == expected_total


def test_filetrans_subtask_failure_and_long_diarization_warning(review, monkeypatch):
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.setattr(filetrans, "DIARIZATION_WARN_SECONDS", 2)

    def fail_subtask(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v1/uploads":
            return httpx.Response(200, json=_policy_payload())
        if req.method == "POST" and "maas" not in req.url.host:
            return httpx.Response(200, text="")
        if req.url.path.endswith("/services/audio/asr/transcription"):
            return httpx.Response(200, json={"output": {"task_id": "ft_fail_sub"}})
        if req.url.path.endswith("/tasks/ft_fail_sub"):
            return httpx.Response(200, json={
                "output": {
                    "task_id": "ft_fail_sub",
                    "task_status": "SUCCEEDED",
                    "results": [{"subtask_status": "FAILED"}],
                }
            })
        raise AssertionError(req.url)

    real_run = filetrans.run
    async def patched_run(*args, **kwargs):
        return await real_run(*args, transport=httpx.MockTransport(fail_subtask))
    monkeypatch.setattr(filetrans, "run", patched_run)

    with session(review) as client:
        p = preview(client, engine="filetrans", mode="speakers", wav=recording(3)).json()
        assert p["diarization_long_warning"] is True
        p_dialect = preview(client, engine="filetrans", mode="dialect", wav=recording(3)).json()
        assert p_dialect["diarization_long_warning"] is False
        client.post(BASE + "cancel-preview", json={"token": p_dialect["token"]})
        t = wait(client, start(client, p["token"]).json()["task_id"])
        assert t["status"] == "error" and "云端整段转写未成功" in t["error"]
        pending = client.post(BASE + "list", json={"project": "甲"}).json()["pending"]
        assert pending[0]["remote_phase"] == "failed" and pending[0]["direct_resume"]
        rp = client.post(BASE + "resume-preview", json={"project": "甲", "job": pending[0]["job"]}).json()
        assert not rp["can_start"] and start(client, rp["token"]).is_error


def test_project_hotwords_authorization_isolation_and_payload(review, monkeypatch):
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    # Add project glossary terms, a global term, and a per-file speaker rule
    review.handle("term_add", {"project": "甲", "canonical": "邓州", "alias": "登州", "kind": "地名", "term_scope": "project"})
    review.handle("term_add", {"project": "甲", "canonical": "网格员", "alias": "网哥员", "kind": "专名", "term_scope": "project"})
    review.handle("term_add", {"project": "甲", "canonical": "全局词", "alias": "全居词", "kind": "专名", "term_scope": "global"})

    seen_flash_params = []
    real_flash = qwen.recognize

    async def fake_flash(*args, **kwargs):
        def send(req):
            seen_flash_params.append(json.loads(req.content)["parameters"])
            return httpx.Response(200, json=event("邓州网格员。"))
        return await real_flash(*args, **kwargs, transport=httpx.MockTransport(send))

    monkeypatch.setattr(qwen, "recognize", fake_flash)
    with session(review) as client:
        listed = client.post(BASE + "list", json={"project": "甲"}).json()
        terms = [g["term"] for g in listed["glossary"]]
        assert set(terms) == {"邓州", "网格员"} and "全局词" not in terms
        # Unauthorized or global hotwords rejected
        assert preview(client, hotwords=json.dumps(["未收录词"])).is_error
        assert preview(client, hotwords=json.dumps(["全局词"])).is_error

        p_plain = preview(client).json()
        p_hw = preview(client, hotwords=json.dumps(["邓州", "网格员"])).json()
        assert p_hw["job"] != p_plain["job"]
        assert p_hw["hotwords"] == ["网格员", "邓州"]
        client.post(BASE + "cancel-preview", json={"token": p_plain["token"]})
        done = wait(client, start(client, p_hw["token"]).json()["task_id"])
        assert done["status"] == "done" and "使用 2 个项目热词" in done["detail"]
        assert seen_flash_params[0]["vocabulary"] == {"网格员": 4, "邓州": 4}
        saved = json.loads((review.engine.config.primary_dir / "甲" / done["meta"]["path"]).read_text())
        assert saved["source"]["hotwords"] == ["网格员", "邓州"]

    # Verify Filetrans passes parameters.vocabulary when hotwords are authorized
    seen_ft_params = []
    wav = recording(2)
    rec = audio.prepare(io.BytesIO(wav), ".wav", long_form=True)
    draft = service.Draft(
        recording=rec, project="甲", folder="01_访谈转录", filename="热词 · 转录稿.json",
        mode="dialect", workspace="ws-1", root_id=("", 0, 0), job="2" * 64, previous="",
        results=[], engine=service.ENGINE_FILETRANS, hotwords=["邓州"],
    )

    def ft_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v1/uploads":
            return httpx.Response(200, json=_policy_payload())
        if req.method == "POST" and "maas" not in req.url.host:
            return httpx.Response(200, text="")
        if req.url.path.endswith("/services/audio/asr/transcription"):
            seen_ft_params.append(json.loads(req.content)["parameters"])
            return httpx.Response(200, json={"output": {"task_id": "ft_hw_1"}})
        if req.url.path.endswith("/tasks/ft_hw_1"):
            return httpx.Response(200, json={
                "output": {"task_id": "ft_hw_1", "task_status": "SUCCEEDED",
                           "results": [{"subtask_status": "SUCCEEDED", "transcription_url": "https://res.oss-cn-beijing.aliyuncs.com/h.json"}]},
                "usage": {"total_tokens": 20, "input_tokens": 14, "output_tokens": 6},
            })
        if req.url.host == "res.oss-cn-beijing.aliyuncs.com":
            return httpx.Response(200, json=_filetrans_result(duration_ms=2000))
        raise AssertionError(req.url)

    async def noop():
        return None

    try:
        asyncio.run(filetrans.run(draft, "k", lambda *_: None, noop, lambda: None,
                                  transport=httpx.MockTransport(ft_handler)))
        assert seen_ft_params[0]["vocabulary"] == {"邓州": 4}
    finally:
        rec.pcm.close()


def test_recording_folder_picker_to_default_preview(review, monkeypatch, tmp_path):
    """Exercise the button endpoint with the real OS picker's keyword-only signature."""
    from unittest.mock import create_autospec
    from paper_rag import web_server

    folder = tmp_path / "录音 样本"
    nested = folder / "第二天"
    nested.mkdir(parents=True)
    (folder / "甲.wav").write_bytes(recording(2))
    (nested / "乙.WAV").write_bytes(recording(2, freq=520))
    (folder / ".隐藏.wav").write_bytes(recording(2))
    (folder / "笔记.txt").write_text("跳过非录音文件", encoding="utf8")
    picker = create_autospec(web_server.pick_local_directory_native,
                             side_effect=[None, RuntimeError("private-chooser-error"), folder])
    monkeypatch.setattr(web_server, "pick_local_directory_native", picker)
    with session(review) as client:
        assert client.post(BASE + "pick-folder", json={"project": "外部"}).is_error
        picker.assert_not_called()

        def select():
            return client.post(BASE + "pick-folder", json={"project": "甲"})

        cancelled = select()
        assert cancelled.status_code == 200 and cancelled.json()["cancelled"] is True
        error = select()
        assert error.status_code == 400 and "选择文件夹" in error.json()["user_message"]
        assert "private-chooser-error" not in error.text and "导入中断" not in error.text
        picked = select()
        assert picked.status_code == 200 and picked.json()["path"] == str(folder)
        assert picker.call_args.kwargs["prompt"] == "选择包含访谈录音的文件夹"
        response = client.post(BASE + "folder-preview", json={
            "project": "甲", "source_dir": picked.json()["path"], "engine": "filetrans",
            "mode": "speakers", "folder": "01_访谈转录", "workspace": "", "hotwords": [],
        })
        assert response.status_code == 200, response.text
        plan = response.json()
        assert plan["runnable_count"] == plan["total_files"] == 2
        assert {item["name"] for item in plan["items"]} == {"甲.wav", "第二天/乙.WAV"}
        assert not client.get("/api/tasks").json()["active"]
        assert client.post(BASE + "cancel-preview", json={"token": plan["token"]}).is_success
        assert not list(review.engine.config.primary_dir.rglob("*转录稿*.json"))


def test_batch_folder_import_failure_resume_and_multifile_upload(review, monkeypatch, tmp_path):
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    folder = tmp_path / "田野录音夹"
    folder.mkdir()
    (folder / "01_甲.wav").write_bytes(recording(2, freq=440))
    (folder / "02_乙.wav").write_bytes(recording(2, freq=520))
    (folder / "03_坏.wav").write_bytes(b"corrupted")
    (folder / ".隐藏.wav").write_bytes(recording(2, freq=600))

    calls = []
    fail_second = [True]

    async def fake_flash(*args, **kwargs):
        calls.append(len(calls) + 1)
        if len(calls) == 2 and fail_second[0]:
            raise InputProblem("千问没有接收本段录音。请核对模型开通情况，稍后重试。")
        return dict(usage={"total_tokens": 24, "input_tokens": 18, "output_tokens": 6},
                    text=f"批量第{len(calls)}条。", turns=[
                        dict(start_ms=50, end_ms=1000, text=f"批量第{len(calls)}条。", timing="sentence", speaker="", clip=1),
                    ])

    monkeypatch.setattr(qwen, "recognize", fake_flash)
    with session(review) as client:
        fp = client.post(BASE + "folder-preview", json={
            "project": "甲", "source_dir": str(folder), "engine": "flash",
            "mode": "dialect", "folder": "01_访谈转录", "workspace": "ws-1", "hotwords": [],
        }).json()
        assert fp["total_files"] == 3 and fp["runnable_count"] == 2 and fp["skipped_count"] == 1
        started = client.post(BASE + "batch-start", json={
            "project": "甲", "token": fp["token"], "key": "test_key_batch", "confirmed": True,
        }).json()
        partial = wait(client, started["task_id"])
        assert partial["status"] == "attention" and partial["meta"]["done_count"] == 1 and partial["meta"]["failed_count"] == 1
        assert len(calls) == 2

        # Resume batch: only failed item 02_乙.wav runs, 01_甲.wav is NOT re-sent!
        fail_second[0] = False
        listed = client.post(BASE + "list", json={"project": "甲"}).json()
        assert len(listed["batches"]) == 1 and listed["batches"][0]["batch_id"] == started["batch_id"]
        rp = client.post(BASE + "batch-resume-preview", json={"project": "甲", "batch_id": started["batch_id"]}).json()
        assert rp["done_count"] == 1 and rp["runnable_count"] == 1
        resumed = client.post(BASE + "batch-start", json={
            "project": "甲", "token": rp["token"], "key": "test_key_batch", "confirmed": True,
        }).json()
        done = wait(client, resumed["task_id"])
        assert done["meta"]["done_count"] == 2 and done["meta"]["failed_count"] == 0
        assert len(calls) == 3

        # Multi-file upload batch preview & clean completion
        up = client.post(
            BASE + "batch-preview?engine=flash",
            data={"project": "甲", "mode": "dialect", "folder": "01_访谈转录", "workspace": "ws-1", "hotwords": "[]"},
            files=[
                ("recording", ("多选1.wav", recording(2, freq=330), "audio/wav")),
                ("recording", ("多选2.wav", recording(2, freq=390), "audio/wav")),
            ],
        ).json()
        assert up["runnable_count"] == 2
        b2 = client.post(BASE + "batch-start", json={
            "project": "甲", "token": up["token"], "key": "test_key_batch", "confirmed": True,
        }).json()
        done2 = wait(client, b2["task_id"])
        assert done2["status"] == "done" and done2["meta"]["done_count"] == 2
        assert not any(b["batch_id"] == b2["batch_id"] for b in client.post(BASE + "list", json={"project": "甲"}).json()["batches"])


def test_batch_pause_and_auth_circuit_breaker(review, monkeypatch, tmp_path):
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    folder = tmp_path / "暂停测试"
    folder.mkdir()
    (folder / "a.wav").write_bytes(recording(2, freq=440))
    (folder / "b.wav").write_bytes(recording(2, freq=520))

    # 1. Auth error on first file immediately stops batch without calling second file
    auth_calls = []
    async def auth_fail(*args, **kwargs):
        auth_calls.append(1)
        raise InputProblem("千问没有接受本次授权。请核对北京地域的业务空间、密钥和模型权限。")
    monkeypatch.setattr(qwen, "recognize", auth_fail)
    with session(review) as client:
        fp = client.post(BASE + "folder-preview", json={
            "project": "甲", "source_dir": str(folder), "engine": "flash",
            "mode": "dialect", "folder": "01_访谈转录", "workspace": "ws-1",
        }).json()
        res = client.post(BASE + "batch-start", json={
            "project": "甲", "token": fp["token"], "key": "bad_key", "confirmed": True,
        }).json()
        t = wait(client, res["task_id"])
        assert len(auth_calls) == 1 and t["meta"]["paused_count"] == 1 and t["meta"]["failed_count"] == 1
        assert client.post(BASE + "batch-discard", json={"project": "甲", "batch_id": res["batch_id"], "confirmed": True}).is_success


def test_segment_retranscribe_and_usage_ledger_risks(review, monkeypatch):
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    review.handle("term_add", {"project": "甲", "canonical": "邓州", "alias": "登州", "kind": "地名", "term_scope": "project"})
    wav = recording(5, freq=440)

    # Verify clip extraction bounds
    clip_bytes, sha, clamped = audio.extract_clip(io.BytesIO(wav), ".wav", 1000, 3000)
    assert clamped == 3000 and len(sha) == 64
    with wave.open(io.BytesIO(clip_bytes), "rb") as w:
        assert w.getnframes() == 2 * audio.RATE
    with pytest.raises(InputProblem):
        audio.extract_clip(io.BytesIO(wav), ".wav", 3000, 1000)
    with pytest.raises(InputProblem):
        audio.extract_clip(io.BytesIO(wav), ".wav", 0, 200)
    with pytest.raises(InputProblem):
        audio.extract_clip(io.BytesIO(wav), ".wav", 9000, 10000)

    seen_offsets = []
    async def fake_flash(wav_data, workspace, key, mode, clip, offset, duration, *, hotwords=None):
        seen_offsets.append((offset, duration, hotwords))
        return dict(
            usage={"input_tokens": 500, "output_tokens": 100, "total_tokens": 600},
            text="邓州局部重转原话。",
            turns=[dict(start_ms=offset + 100, end_ms=offset + 1500, text="邓州局部重转原话。", timing="sentence", speaker="", clip=1)],
        )
    monkeypatch.setattr(qwen, "recognize", fake_flash)

    with session(review) as client:
        # Run Flash twice on same recording to trigger duplicate-request risk in ledger
        for _ in range(2):
            p = preview(client, wav=wav).json()
            t = wait(client, start(client, p["token"]).json()["task_id"])
            assert t["status"] == "done"
        saved_path = t["meta"]["path"]
        before_bytes = (review.engine.config.primary_dir / "甲" / saved_path).read_bytes()

        # Segment re-transcription on [1000, 3000] ms with authorized project hotword
        sp = client.post(
            BASE + "segment-preview",
            data={
                "project": "甲", "rel_path": saved_path, "segment_id": "S000001",
                "start_ms": "1000", "end_ms": "3000", "mode": "dialect",
                "workspace": "ws-1", "hotwords": json.dumps(["邓州"]),
            },
            files={"recording": ("原音.wav", wav, "audio/wav")},
        ).json()
        assert sp["start_ms"] == 1000 and sp["end_ms"] == 3000 and sp["hotwords"] == ["邓州"]
        sr = client.post(BASE + "segment-start", json={
            "project": "甲", "token": sp["token"], "key": "test_seg_key", "confirmed": True,
        }).json()
        assert sr["text"] == "邓州局部重转原话。" and sr["reported_cny"] == ledger.reported_cny(sr["usage"])
        assert seen_offsets[-1] == (1000, 2000, ["邓州"])
        # Original transcript file on disk untouched!
        assert (review.engine.config.primary_dir / "甲" / saved_path).read_bytes() == before_bytes

        # Usage summary groups by model and recording, and flags duplicate runs
        usage = client.post(BASE + "usage", json={"project": "甲"}).json()
        assert usage["total_runs"] == 3
        assert len(usage["by_model"]) == 1 and usage["by_model"][0]["model"] == qwen.MODEL
        assert usage["by_model"][0]["total_tokens"] == 1800 and usage["by_model"][0]["has_reported"]
        assert len(usage["by_recording"]) == 1
        rec_row = usage["by_recording"][0]
        assert rec_row["runs"] == 2 and rec_row["segment_runs"] == 1
        assert usage["risk_count"] >= 1 and any("累计已发起 2 次" in r for r in rec_row["risks"])


def test_hunyuan_tc3_signing_and_clip_verification(monkeypatch):
    monkeypatch.setattr(hunyuan, "POLL_INTERVAL", 0.01)
    actions = []
    poll_count = [0]

    def handler(req: httpx.Request) -> httpx.Response:
        act = req.headers["x-tc-action"]
        actions.append(act)
        assert req.headers["authorization"].startswith("TC3-HMAC-SHA256 Credential=AKID_TEST_1234/")
        assert "/asr/tc3_request, SignedHeaders=content-type;host;x-tc-action, Signature=" in req.headers["authorization"]
        body = json.loads(req.content)
        if act == "CreateRecTask":
            assert body["EngineModelType"] == "16k_zh_large"
            assert body["SourceType"] == 1 and body["FilterPunc"] == 0 and body["SpeakerDiarization"] == 1
            return httpx.Response(200, json={"Response": {"Data": {"TaskId": 987654}}})
        if act == "DescribeTaskStatus":
            assert body["TaskId"] == 987654
            poll_count[0] += 1
            if poll_count[0] == 1:
                return httpx.Response(200, json={"Response": {"Data": {"Status": 1}}})
            return httpx.Response(200, json={"Response": {"Data": {
                "Status": 2,
                "AudioDuration": 2.0,
                "ResultDetail": [
                    {"FinalSentence": "我们村里有这回事。", "StartMs": 100, "EndMs": 1400, "SpeakerId": 0},
                ],
            }}})
        raise AssertionError(act)

    res = asyncio.run(hunyuan.verify_clip(
        recording(2), "AKID_TEST_1234", "SEC_KEY_TEST_9999",
        speakers=True, offset_ms=1000, duration_ms=2000,
        transport=httpx.MockTransport(handler),
    ))
    assert actions == ["CreateRecTask", "DescribeTaskStatus", "DescribeTaskStatus"]
    assert res["provider"] == "hunyuan" and res["text"] == "我们村里有这回事。"
    assert res["turns"][0]["start_ms"] == 1100 and res["turns"][0]["speaker"] == "混元说话人 0"

    with pytest.raises(InputProblem, match="5 MB"):
        asyncio.run(hunyuan.verify_clip(b"x" * (hunyuan.MAX_WAV_BYTES + 1), "AKID_TEST_1234", "SEC_KEY_TEST_9999"))


def test_doubao_flash_api_and_unpunctuated_verbatim_preservation():
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.headers["x-api-key"] == "db_secret_key_12345"
        assert req.headers["x-api-resource-id"] == "volc.seedasr.auc"
        assert req.headers["x-api-sequence"] == "-1"
        body = json.loads(req.content)
        assert body["audio"]["format"] == "wav" and body["request"]["show_utterances"] is True
        return httpx.Response(200, headers={"X-Api-Status-Code": "20000000"}, json={
            "result": {"text": "我们村里没这回事总共二十户", "utterances": []},
            "audio_info": {"duration": 2000},
        })

    res = asyncio.run(doubao.verify_clip(
        recording(2), "db_secret_key_12345",
        offset_ms=1000, duration_ms=2000,
        transport=httpx.MockTransport(handler),
    ))
    assert res["provider"] == "doubao" and res["text"] == "我们村里没这回事总共二十户"
    diag = crosscheck.inspect_structure(res["text"], res["turns"])
    assert diag["raw_text"] == "我们村里没这回事总共二十户"
    assert not diag["has_punctuation"] and not diag["has_timestamps"]


def test_crosscheck_diff_classification_alignment_and_anti_majority_vote():
    hy_res = {
        "provider": "hunyuan",
        "label": "混元 Hy ASR 3.0",
        "model": "16k_zh_large",
        "text": "我们村里有这回事，总共三十户。",
        "turns": [{"text": "我们村里有这回事，总共三十户。", "speaker": "混元说话人 0", "start_ms": 1100, "end_ms": 2800, "timing": "sentence"}],
        "usage": {"duration": 2},
    }
    db_res = {
        "provider": "doubao",
        "label": "豆包录音文件识别 2.0",
        "model": "volc.seedasr.auc",
        "text": "我们村里没这回事总共二十户",
        "turns": [{"text": "我们村里没这回事总共二十户", "speaker": "", "start_ms": None, "end_ms": None, "timing": "unlocated"}],
        "usage": {"duration": 2},
    }
    report = crosscheck.align_and_diff(
        baseline_text="我们村里没这回事，总共二十户。",
        baseline_speaker="说话人 0",
        start_ms=1000,
        end_ms=3000,
        provider_results=[hy_res, db_res],
    )
    assert report["policy"] == "human_decision_required"
    assert "winner" not in report
    by_prov = {m["provider"]: m for m in report["models"]}
    assert by_prov["doubao"]["diff"]["kind"] == "punctuation_only"
    assert by_prov["doubao"]["raw_text"] == "我们村里没这回事总共二十户"
    assert not by_prov["doubao"]["diagnostics"]["has_punctuation"]
    assert by_prov["hunyuan"]["diff"]["kind"] == "substantive"
    assert "涉及否定词或语气反转" in by_prov["hunyuan"]["diff"]["risk_flags"]
    assert "涉及数字、日期或数量" in by_prov["hunyuan"]["diff"]["risk_flags"]
    assert report["summary"]["substantive_count"] == 1 and report["summary"]["punctuation_only_count"] == 1


def test_crosscheck_independent_auth_scoped_assistant_and_ledger(review, monkeypatch):
    monkeypatch.delenv("TENCENTCLOUD_SECRET_ID", raising=False)
    monkeypatch.delenv("TENCENTCLOUD_SECRET_KEY", raising=False)
    monkeypatch.delenv("VOLCENGINE_ASR_API_KEY", raising=False)

    # Enable configured LLM in test engine config with a mock transport
    from paper_rag.config import LlmConfig
    review.engine.config.llm = LlmConfig(
        provider="deepseek",
        base_url="https://api.deepseek.com/v1",
        api_key="llm_test_key_never_leak",
        model="deepseek-chat",
    )

    llm_calls = []
    def mock_llm(**kwargs):
        llm_calls.append(kwargs)
        return "重点回听「没/有」与「二十/三十」两处发音，请以原音为准。"

    async def mock_hy(wav, sid, skey, *, speakers=False, offset_ms=0, duration_ms=0, transport=None):
        assert sid == "AKID_HY_TEST01" and skey == "HY_SECRET_TEST01"
        return {
            "provider": "hunyuan", "label": "混元 Hy ASR 3.0", "model": hunyuan.MODEL,
            "offset_ms": offset_ms, "duration_ms": duration_ms,
            "text": "我们村里有这回事，总共三十户。",
            "turns": [{"text": "我们村里有这回事，总共三十户。", "speaker": "", "start_ms": offset_ms + 100, "end_ms": offset_ms + 1800, "timing": "sentence"}],
            "usage": {"duration": 2},
        }

    async def mock_db(wav, api_key, *, resource_id=doubao.DEFAULT_RESOURCE_ID, speakers=False, offset_ms=0, duration_ms=0, transport=None):
        assert api_key == "DB_SECRET_TEST01"
        return {
            "provider": "doubao", "label": "豆包录音文件识别 2.0", "model": resource_id,
            "offset_ms": offset_ms, "duration_ms": duration_ms,
            "text": "我们村里没这回事总共二十户",
            "turns": [{"text": "我们村里没这回事总共二十户", "speaker": "", "start_ms": None, "end_ms": None, "timing": "unlocated"}],
            "usage": {"duration": 2},
        }

    monkeypatch.setattr(hunyuan, "verify_clip", mock_hy)
    monkeypatch.setattr(doubao, "verify_clip", mock_db)

    app = create_app(engine=review.engine, llm_transport_override=mock_llm)
    with TestClient(app, headers={"X-PaperRAG-Library": backup.workspace(review.engine.config)}) as client:
        # Configuring Qwen does NOT configure Hunyuan or Doubao
        s = client.post(BASE + "configure", json={"provider": "qwen", "workspace": "ws-1", "key": "qwen_only_key"}).json()
        assert s["key_configured"] and not s["hunyuan"]["configured"] and not s["doubao"]["configured"]

        # Configure Hunyuan and Doubao independently in session memory
        s2 = client.post(BASE + "configure", json={"provider": "hunyuan", "secret_id": "AKID_HY_TEST01", "secret_key": "HY_SECRET_TEST01"}).json()
        assert s2["hunyuan"]["configured"] and s2["hunyuan"]["session"] and not s2["doubao"]["configured"]
        s3 = client.post(BASE + "configure", json={"provider": "doubao", "api_key": "DB_SECRET_TEST01", "resource_id": "volc.seedasr.auc"}).json()
        assert s3["doubao"]["configured"] and s3["doubao"]["session"]

        wav = recording(4)
        cp = client.post(
            BASE + "crosscheck-preview",
            data={
                "project": "甲", "rel_path": "01_访谈转录/稿.json", "segment_id": "S000001",
                "start_ms": "1000", "end_ms": "3000",
                "baseline_text": "我们村里没这回事，总共二十户。",
                "baseline_speaker": "说话人 0",
                "providers": json.dumps(["hunyuan", "doubao"]),
                "speakers": "0",
            },
            files={"recording": ("原音.wav", wav, "audio/wav")},
        ).json()
        assert len(cp["providers"]) == 2
        # Missing separate provider authorization rejected
        assert client.post(BASE + "crosscheck-start", json={
            "project": "甲", "token": cp["token"], "confirmed": True, "authorized_providers": ["hunyuan"],
        }).is_error
        res = client.post(BASE + "crosscheck-start", json={
            "project": "甲", "token": cp["token"], "confirmed": True, "authorized_providers": ["hunyuan", "doubao"],
        }).json()
        assert res["report"]["summary"]["substantive_count"] == 1
        assert res["report"]["summary"]["punctuation_only_count"] == 1
        assert not llm_calls  # Assistant is NEVER called automatically!

        # Scoped assistant preview & explicit run
        ap = client.post(BASE + "crosscheck-assist-preview", json={
            "project": "甲", "check_token": res["check_token"],
            "include_context": True, "context_before": "前一句问村里情况。", "context_after": "后一句继续聊。",
        }).json()
        assert "前一句问村里情况" in ap["authorized_text"] and "三十户" in ap["authorized_text"]
        assert "HY_SECRET_TEST01" not in ap["authorized_text"] and "DB_SECRET_TEST01" not in ap["authorized_text"]
        assert client.post(BASE + "crosscheck-assist-run", json={
            "project": "甲", "assist_token": ap["assist_token"], "confirmed": False,
        }).is_error
        ans = client.post(BASE + "crosscheck-assist-run", json={
            "project": "甲", "assist_token": ap["assist_token"], "confirmed": True,
        }).json()
        assert "二十/三十" in ans["advice"] and ans["policy"] == "human_decision_required"
        assert len(llm_calls) == 1 and "禁止按模型票数" in llm_calls[0]["messages"][0]["content"]

        # Usage ledger records both Hunyuan and Doubao distinctly
        usage = client.post(BASE + "usage", json={"project": "甲"}).json()
        models = {m["model"] for m in usage["by_model"]}
        assert hunyuan.MODEL in models and "volc.seedasr.auc" in models


def test_phase5_weak_network_filetrans_poll_recovery_and_zero_submit_retry(monkeypatch):
    monkeypatch.setattr(filetrans, "POLL_INTERVAL", 0.01)
    wav = recording(2)
    rec = audio.prepare(io.BytesIO(wav), ".wav", long_form=True)
    submits, polls = [], []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v1/uploads":
            return httpx.Response(200, json=_policy_payload())
        if req.method == "POST" and "maas" not in req.url.host:
            return httpx.Response(200, text="")
        if req.url.path.endswith("/services/audio/asr/transcription"):
            submits.append(1)
            return httpx.Response(200, json={"output": {"task_id": "ft_weak_net"}})
        if req.url.path.endswith("/tasks/ft_weak_net"):
            polls.append(1)
            if len(polls) == 1:
                raise httpx.ReadTimeout("simulated weak network")
            if len(polls) == 2:
                return httpx.Response(503, text="gateway hiccup")
            return httpx.Response(200, json={
                "output": {
                    "task_id": "ft_weak_net",
                    "task_status": "SUCCEEDED",
                    "results": [{"subtask_status": "SUCCEEDED", "transcription_url": "https://res.oss-cn-beijing.aliyuncs.com/wn.json"}],
                },
                "usage": {"total_tokens": 30, "input_tokens": 20, "output_tokens": 10},
            })
        if req.url.host == "res.oss-cn-beijing.aliyuncs.com":
            return httpx.Response(200, json=_filetrans_result(duration_ms=2000))
        raise AssertionError(req.url)

    draft = service.Draft(
        recording=rec, project="甲", folder="01_访谈转录", filename="弱网 · 转录稿.json",
        mode="dialect", workspace="ws-1", root_id=("", 0, 0), job="5" * 64, previous="",
        results=[], engine=service.ENGINE_FILETRANS,
    )
    async def noop():
        return None
    try:
        res = asyncio.run(filetrans.run(
            draft, "secret_weak_net", lambda *_: None, noop, lambda: None,
            transport=httpx.MockTransport(handler),
        ))
        assert len(submits) == 1 and len(polls) == 3 and res["usage"]["total_tokens"] == 30
    finally:
        rec.pcm.close()


def test_phase5_backup_excludes_pending_batch_ledger_and_audio_while_keeping_transcripts(review, monkeypatch, tmp_path):
    from zipfile import ZipFile
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    root = review.engine.config.primary_dir / "甲"
    wav = recording(2)

    async def fake_flash(*args, **kwargs):
        return dict(usage={"total_tokens": 20, "input_tokens": 14, "output_tokens": 6},
                    text="备份校验原话。", turns=[
                        dict(start_ms=50, end_ms=1000, text="备份校验原话。", timing="sentence", speaker="", clip=1),
                    ])
    monkeypatch.setattr(qwen, "recognize", fake_flash)
    with session(review) as client:
        p = preview(client, wav=wav).json()
        done = wait(client, start(client, p["token"]).json()["task_id"])
        assert done["status"] == "done"
        saved_rel = done["meta"]["path"]

    # Create hidden transcription artifacts and a stray original recording file under project
    cache = root / service.CACHE
    cache.mkdir(parents=True, exist_ok=True)
    (cache / ("a" * 64 + ".pending")).write_text('{"id":"' + "a" * 64 + '","results":[]}', encoding="utf-8")
    (cache / "batch-0123456789abcdef.batch").write_text('{"batch_id":"0123456789abcdef","items":[]}', encoding="utf-8")
    assert (cache / ledger.LEDGER).is_file()
    (root / "01_访谈转录" / "不应备份原录音.wav").write_bytes(wav)

    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    created = backup.create(review.engine.config, backup_dir, lambda *_: None, light=False)
    zip_path = backup_dir / created["name"]
    with ZipFile(zip_path) as zf:
        names = zf.namelist()
        assert f"primary/甲/{saved_rel}" in names
        assert not any(".paper-rag-transcription" in n for n in names)
        assert not any(n.endswith((".pending", ".batch", ".ledger", ".wav", ".mp3", ".m4a")) for n in names)
        for n in names:
            if n.endswith(".json"):
                text = zf.read(n).decode("utf-8", errors="ignore")
                assert "test_key_no_log" not in text


def test_phase5_revocation_readonly_mount_and_library_switch_isolation(review, monkeypatch, tmp_path):
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("TENCENTCLOUD_SECRET_ID", raising=False)
    monkeypatch.delenv("TENCENTCLOUD_SECRET_KEY", raising=False)
    monkeypatch.delenv("VOLCENGINE_ASR_API_KEY", raising=False)

    with session(review) as client:
        # Read-only external mount rejected across all endpoints
        assert client.post(BASE + "list", json={"project": "外部"}).is_error
        assert client.post(BASE + "usage", json={"project": "外部"}).is_error
        assert client.post(BASE + "folder-preview", json={
            "project": "外部", "source_dir": str(tmp_path), "engine": "flash",
            "mode": "dialect", "folder": "01_访谈转录", "workspace": "ws-1",
        }).is_error
        assert client.post(
            BASE + "segment-preview",
            data={"project": "外部", "rel_path": "a.json", "segment_id": "S000001",
                  "start_ms": "0", "end_ms": "1000", "mode": "dialect", "workspace": "ws-1"},
            files={"recording": ("a.wav", recording(2), "audio/wav")},
        ).is_error
        assert client.post(
            BASE + "crosscheck-preview",
            data={"project": "外部", "rel_path": "a.json", "segment_id": "S000001",
                  "start_ms": "0", "end_ms": "1000", "providers": '["doubao"]'},
            files={"recording": ("a.wav", recording(2), "audio/wav")},
        ).is_error

        # Configure credentials, open preview, then revoke -> preview invalidated immediately!
        client.post(BASE + "configure", json={"provider": "qwen", "workspace": "ws-1", "key": "session_k1"})
        client.post(BASE + "configure", json={"provider": "hunyuan", "secret_id": "AKID_REV_001", "secret_key": "HY_REV_KEY_01"})
        client.post(BASE + "configure", json={"provider": "doubao", "api_key": "DB_REV_KEY_01"})
        tok = preview(client).json()["token"]
        cleared = client.post(BASE + "configure", json={"provider": "qwen", "clear": True}).json()
        assert not cleared["key_configured"] and not cleared["session"]
        assert start(client, tok, key="").is_error

        # Clearing hunyuan & doubao revokes each independently
        c2 = client.post(BASE + "configure", json={"provider": "hunyuan", "clear": True}).json()
        assert not c2["hunyuan"]["configured"] and c2["doubao"]["configured"]
        c3 = client.post(BASE + "configure", json={"provider": "doubao", "clear": True}).json()
        assert not c3["doubao"]["configured"]

    # Direct unit verification of Transcriptions.switch clearing all credentials & previews
    svc = service.Transcriptions(review.engine, None, lambda x: x, lambda x: x, None)
    svc.session_workspace, svc.session_key = "ws-1", "k1"
    svc.session_hy_id, svc.session_hy_key = "AKID_SW_01", "HY_SW_01"
    svc.session_db_key, svc.session_db_resource = "DB_SW_01", "volc.seedasr.auc"
    svc.switch(review.engine)
    assert not any((svc.session_workspace, svc.session_key, svc.session_hy_id,
                    svc.session_hy_key, svc.session_db_key, svc.session_db_resource))


def test_phase5_running_batch_blocks_project_rename_and_delete(review, monkeypatch, tmp_path):
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    folder = tmp_path / "锁定夹"
    folder.mkdir()
    (folder / "1.wav").write_bytes(recording(2))
    entered = threading.Event()
    gate = threading.Event()

    async def slow_flash(*args, **kwargs):
        entered.set()
        await asyncio.to_thread(gate.wait, 5)
        return dict(usage={}, text="原话。", turns=[dict(start_ms=50, end_ms=900, text="原话。", timing="sentence", speaker="", clip=1)])

    monkeypatch.setattr(qwen, "recognize", slow_flash)
    with session(review) as client:
        fp = client.post(BASE + "folder-preview", json={
            "project": "甲", "source_dir": str(folder), "engine": "flash",
            "mode": "dialect", "folder": "01_访谈转录", "workspace": "ws-1",
        }).json()
        res = client.post(BASE + "batch-start", json={
            "project": "甲", "token": fp["token"], "key": "test_lock_key", "confirmed": True,
        }).json()
        assert entered.wait(5)
        assert client.post("/api/project/delete", json={"project": "甲"}).status_code == 409
        assert client.post("/api/project/rename", json={"old_project": "甲", "new_project": "甲改名"}).status_code == 409
        gate.set()
        done = wait(client, res["task_id"])
        assert done["status"] == "done"


def test_phase5_temp_dir_cleanup_after_success_and_error():
    import tempfile
    from pathlib import Path
    tmp_root = Path(tempfile.gettempdir())
    before = {p.name for p in tmp_root.glob("pr-audio-*")}
    wav = recording(2)
    rec = audio.prepare(io.BytesIO(wav), ".wav", long_form=True)
    rec.pcm.close()
    with pytest.raises(InputProblem):
        audio.prepare(io.BytesIO(b"not a wav"), ".wav", long_form=False)
    audio.extract_clip(io.BytesIO(wav), ".wav", 100, 1100)
    with pytest.raises(InputProblem):
        audio.extract_clip(io.BytesIO(wav), ".wav", 5000, 6000)
    after = {p.name for p in tmp_root.glob("pr-audio-*")}
    assert after - before == set()


def test_hunyuan_and_doubao_definite_refusals_raise_rejected():
    def hy_param(_req):
        return httpx.Response(200, json={"Response": {"Error": {"Code": "InvalidParameterValue.ErrorInvalidEngmodeltype", "Message": "bad"}}})

    with pytest.raises(hunyuan.Rejected) as exc1:
        asyncio.run(hunyuan.verify_clip(recording(1.0), "AKIDtest12345", "SecretKey12345", transport=httpx.MockTransport(hy_param)))
    assert "引擎" in str(exc1.value)

    def hy_unopened(_req):
        return httpx.Response(200, json={"Response": {"Error": {"Code": "FailedOperation.ServiceIsolate", "Message": "unopened"}}})

    with pytest.raises(hunyuan.Rejected) as exc2:
        asyncio.run(hunyuan.verify_clip(recording(1.0), "AKIDtest12345", "SecretKey12345", transport=httpx.MockTransport(hy_unopened)))
    assert "未开通" in str(exc2.value)

    def db_auth(_req):
        return httpx.Response(403, json={"message": "forbidden"})

    with pytest.raises(doubao.Rejected):
        asyncio.run(doubao.verify_clip(recording(1.0), "doubao_key_12345", transport=httpx.MockTransport(db_auth)))


def test_hunyuan_configurable_engine_model(review):
    assert hunyuan._validate_engine("") == "16k_zh_large"
    assert hunyuan._validate_engine("16k_zh_en_2.0") == "16k_zh_en_2.0"
    with pytest.raises(InputProblem):
        hunyuan._validate_engine("bad engine/path")
    with session(review) as client:
        s = client.post(BASE + "configure", json={
            "provider": "hunyuan", "secret_id": "AKID_CUSTOM_1234", "secret_key": "SEC_CUSTOM_9999",
            "engine_model": "16k_zh_en_2.0",
        }).json()
        assert s["hunyuan"]["engine_model"] == "16k_zh_en_2.0"
        assert s["hunyuan"]["configured"] is True

        # Updating only engine_model with empty credentials reuses saved session credentials
        s2 = client.post(BASE + "configure", json={
            "provider": "hunyuan", "secret_id": "", "secret_key": "", "engine_model": "16k_zh",
        }).json()
        assert s2["hunyuan"]["engine_model"] == "16k_zh"
        assert s2["hunyuan"]["session"] is True
        assert s2["hunyuan"]["secret_id_hint"] == "AKID…234"

        # Providing only SecretId without SecretKey must still be rejected
        bad = client.post(BASE + "configure", json={
            "provider": "hunyuan", "secret_id": "AKID_OTHER_5678", "secret_key": "", "engine_model": "16k_zh",
        })
        assert bad.status_code == 400 and bad.json().get("field") == "hunyuan_key"

        # Same partial-update behavior for Doubao resource_id and Qwen workspace
        d1 = client.post(BASE + "configure", json={
            "provider": "doubao", "api_key": "DB_PARTIAL_KEY_01", "resource_id": "volc.seedasr.auc",
        }).json()
        assert d1["doubao"]["resource_id"] == "volc.seedasr.auc"
        d2 = client.post(BASE + "configure", json={
            "provider": "doubao", "api_key": "", "resource_id": "volc.bigasr.auc",
        }).json()
        assert d2["doubao"]["session"] is True and d2["doubao"]["resource_id"] == "volc.bigasr.auc"

        q1 = client.post(BASE + "configure", json={
            "provider": "qwen", "workspace": "", "key": "qwen_partial_key_01",
        }).json()
        assert q1["session"] is True and q1["workspace"] == ""
        q2 = client.post(BASE + "configure", json={
            "provider": "qwen", "workspace": "cn-beijing", "key": "",
        }).json()
        assert q2["session"] is True and q2["workspace"] == "cn-beijing"


def test_persistent_credential_store_survives_restart_and_isolates_libraries(review, tmp_path):
    from types import SimpleNamespace
    from paper_rag.transcription import secrets_store

    store = secrets_store.DictCredentialStore()
    svc = service.Transcriptions(review.engine, None, lambda x: x, lambda x: x, None, credential_store=store)
    s1 = svc._configure({"provider": "qwen", "workspace": "", "key": "sk-persist-qwen-1"})
    s2 = svc._configure({"provider": "hunyuan", "secret_id": "AKID_PERSIST_01", "secret_key": "HY_PERSIST_KEY_1", "engine_model": "16k_zh"})
    s3 = svc._configure({"provider": "doubao", "api_key": "DB_PERSIST_KEY_1", "resource_id": "volc.seedasr.auc"})
    assert s1["persisted"] is True and s2["hunyuan"]["persisted"] is True and s3["doubao"]["persisted"] is True

    # Simulate backend restart: brand-new Transcriptions instance automatically restores all 3 providers
    restarted = service.Transcriptions(review.engine, None, lambda x: x, lambda x: x, None, credential_store=store)
    loaded = restarted._settings()
    assert loaded["session"] is True and loaded["persisted"] is True and loaded["key_configured"] is True
    assert loaded["hunyuan"]["configured"] is True and loaded["hunyuan"]["persisted"] is True
    assert loaded["hunyuan"]["engine_model"] == "16k_zh"
    assert loaded["doubao"]["configured"] is True and loaded["doubao"]["persisted"] is True
    assert restarted.session_key == "sk-persist-qwen-1"
    assert restarted.session_hy_id == "AKID_PERSIST_01"
    assert restarted.session_db_key == "DB_PERSIST_KEY_1"

    # Switching to another library loads an isolated scope (no leakage from library A)
    other_engine = SimpleNamespace(config=SimpleNamespace(config_path=tmp_path / "other_lib" / "config.toml"))
    restarted.switch(other_engine)
    other_state = restarted._settings()
    assert not other_state["session"] and not other_state["hunyuan"]["session"] and not other_state["doubao"]["session"]

    # Switching back restores library A's saved credentials
    restarted.switch(review.engine)
    assert restarted.session_hy_engine == "16k_zh" and restarted.session_key == "sk-persist-qwen-1"

    # Manual clear removes credentials both in memory and from persistent store
    restarted._configure({"provider": "qwen", "clear": True})
    restarted._configure({"provider": "hunyuan", "clear": True})
    restarted._configure({"provider": "doubao", "clear": True})
    assert store.load(restarted._cred_scope()) == {}

    after_clear = service.Transcriptions(review.engine, None, lambda x: x, lambda x: x, None, credential_store=store)
    assert not after_clear.session_key and not after_clear.session_hy_id and not after_clear.session_db_key

    # On macOS, verify the real Security.framework MacKeychainStore round-trip with an isolated test service
    if sys.platform == "darwin":
        kc = secrets_store.MacKeychainStore(service_name="PaperRAG.TranscriptionCredentials.pytest")
        test_scope = f"pytest-{tmp_path.name}"
        try:
            assert kc.save(test_scope, {"qwen": {"workspace": "", "key": "sk-kc-roundtrip"}}) is True
            assert kc.load(test_scope) == {"qwen": {"workspace": "", "key": "sk-kc-roundtrip"}}
            assert kc.save(test_scope, {"hunyuan": {"secret_id": "AKID_KC_1234", "secret_key": "SEC_KC_1234", "engine_model": "16k_zh"}}) is True
            assert kc.load(test_scope)["hunyuan"]["engine_model"] == "16k_zh"
        finally:
            assert kc.delete(test_scope) is True
            assert kc.load(test_scope) == {}


def test_serial_transcription_queue_fifo_cancel_dedup_and_failure_isolation(review, monkeypatch):
    """Uploading new recordings while one is transcribing queues them serially in notification center."""
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    entered_first = threading.Event()
    release_first = threading.Event()
    in_flight = [0]
    max_concurrent = [0]
    call_count = [0]
    order = []

    async def fake_recognize(wav_bytes, workspace, key, mode, clip, offset, duration, **kwargs):
        in_flight[0] += 1
        max_concurrent[0] = max(max_concurrent[0], in_flight[0])
        try:
            call_count[0] += 1
            call_idx = call_count[0]
            order.append(f"start-{call_idx}")
            if call_idx == 1:
                entered_first.set()
                await asyncio.to_thread(release_first.wait, 5)
            order.append(f"end-{call_idx}")
            return dict(
                usage={"total_tokens": 20, "input_tokens": 14, "output_tokens": 6},
                text=f"串行第{call_idx}份原话。",
                turns=[dict(start_ms=50, end_ms=900, text=f"串行第{call_idx}份原话。", timing="sentence", speaker="", clip=1)],
            )
        finally:
            in_flight[0] -= 1

    monkeypatch.setattr(qwen, "recognize", fake_recognize)

    wav1 = recording(2, freq=440)
    wav2 = recording(2, freq=520)
    wav3 = recording(2, freq=600)
    wav4 = recording(2, freq=680)
    wav5 = recording(2, freq=760)
    root = review.engine.config.primary_dir / "甲"

    with session(review) as client:
        # 1. Start task 1 immediately
        p1 = preview(client, wav=wav1).json()
        assert p1["will_queue"] is False
        r1 = start(client, p1["token"]).json()
        assert r1["queued"] is False
        assert entered_first.wait(5)

        # 2. While task 1 is running, list shows active + queue_busy_count and preview marks will_queue=True
        listed = client.post(BASE + "list", json={"project": "甲"}).json()
        assert listed["queue_busy_count"] == 1
        assert len(listed["active"]) == 1 and listed["active"][0]["queued"] is False

        # Duplicate submission of the currently running job is rejected
        p1_dup = preview(client, wav=wav1).json()
        assert start(client, p1_dup["token"]).status_code == 400
        client.post(BASE + "cancel-preview", json={"token": p1_dup["token"]})

        # 3. Queue task 2 behind task 1
        p2 = preview(client, wav=wav2).json()
        assert p2["will_queue"] is True and p2["queue_busy_count"] == 1
        r2 = start(client, p2["token"]).json()
        assert r2["queued"] is True

        # Duplicate submission of an already queued job is also rejected
        p2_dup = preview(client, wav=wav2).json()
        assert start(client, p2_dup["token"]).status_code == 400
        client.post(BASE + "cancel-preview", json={"token": p2_dup["token"]})

        # 4. Queue task 3, then cancel task 3 while still queued -> zero API calls & zero .pending file
        p3 = preview(client, wav=wav3).json()
        r3 = start(client, p3["token"]).json()
        assert r3["queued"] is True

        active_tasks = {t["task_id"]: t for t in client.get("/api/tasks").json()["active"]}
        assert active_tasks[r1["task_id"]]["stage"] != "queued"
        assert active_tasks[r2["task_id"]]["stage"] == "queued"
        assert active_tasks[r2["task_id"]]["stage_label"] == "排队等待中"
        assert active_tasks[r2["task_id"]]["meta"]["queued"] is True
        assert active_tasks[r3["task_id"]]["stage"] == "queued"

        # Cancel queued task 3 before it starts
        assert client.post(BASE + "stop", json={"project": "甲", "task_id": r3["task_id"]}).is_success
        t3 = wait(client, r3["task_id"])
        assert t3["status"] == "stopped" and t3["summary"] == "已取消排队"
        assert t3["meta"]["cancelled_from_queue"] is True and t3["meta"]["has_pending"] is False
        assert not (root / service.CACHE / f"{r3['job']}.pending").exists()

        # 5. Queue a 2-file batch behind task 2
        bp = client.post(
            BASE + "batch-preview?engine=flash",
            data={"project": "甲", "mode": "dialect", "folder": "01_访谈转录", "workspace": "ws-1", "hotwords": "[]"},
            files=[
                ("recording", ("排队批1.wav", wav4, "audio/wav")),
                ("recording", ("排队批2.wav", wav5, "audio/wav")),
            ],
        ).json()
        assert bp["will_queue"] is True and bp["runnable_count"] == 2
        rb = client.post(BASE + "batch-start", json={
            "project": "甲", "token": bp["token"], "key": "test_key_no_log", "confirmed": True,
        }).json()
        assert rb["queued"] is True

        # Project delete is blocked while tasks are running/queued
        assert client.post("/api/project/delete", json={"project": "甲"}).status_code == 409

        # Release task 1 -> task 1, then task 2, then batch (4, 5) execute strictly serially in FIFO order
        release_first.set()
        t1 = wait(client, r1["task_id"])
        t2 = wait(client, r2["task_id"])
        tb = wait(client, rb["task_id"])
        assert t1["status"] == "done" and t2["status"] == "done" and tb["status"] == "done"
        assert tb["meta"]["done_count"] == 2
        assert max_concurrent[0] == 1
        assert order == [
            "start-1", "end-1",
            "start-2", "end-2",
            "start-3", "end-3",
            "start-4", "end-4",
        ]
        assert len(list(root.rglob("*.json"))) == 4


def test_serial_queue_continues_after_preceding_failure(review, monkeypatch):
    """If the running transcription fails, the queued transcription behind it still executes cleanly."""
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    entered_first = threading.Event()
    release_first = threading.Event()
    calls = []

    async def flaky_recognize(*args, **kwargs):
        calls.append(len(calls) + 1)
        if calls[-1] == 1:
            entered_first.set()
            await asyncio.to_thread(release_first.wait, 5)
            raise InputProblem("模拟前序任务失败")
        return dict(
            usage={"total_tokens": 16, "input_tokens": 10, "output_tokens": 6},
            text="后序排队成功原话。",
            turns=[dict(start_ms=50, end_ms=800, text="后序排队成功原话。", timing="sentence", speaker="", clip=1)],
        )

    monkeypatch.setattr(qwen, "recognize", flaky_recognize)

    with session(review) as client:
        p1 = preview(client, wav=recording(2, freq=410)).json()
        r1 = start(client, p1["token"]).json()
        assert entered_first.wait(5)

        p2 = preview(client, wav=recording(2, freq=510)).json()
        r2 = start(client, p2["token"]).json()
        assert r2["queued"] is True

        release_first.set()
        t1 = wait(client, r1["task_id"])
        t2 = wait(client, r2["task_id"])
        assert t1["status"] == "error" and "模拟前序任务失败" in t1["error"]
        assert t2["status"] == "done" and t2["meta"]["path"]
        assert calls == [1, 2]


@pytest.mark.parametrize("batch", [False, True])
def test_saved_transcript_warns_if_playback_missing_without_resubmitting(review, monkeypatch, tmp_path, batch):
    calls = []
    original = recording(2)
    folder = tmp_path / "原音"
    folder.mkdir()
    source = folder / "甲.wav"
    source.write_bytes(original)

    async def fake_flash(*args, **kwargs):
        calls.append(1)
        return dict(usage={}, text="合成访谈。", turns=[
            dict(start_ms=0, end_ms=900, text="合成访谈。", timing="sentence", speaker="", clip=1),
        ])

    def no_space(*args, **kwargs):
        raise OSError("synthetic-private")

    monkeypatch.setattr(qwen, "recognize", fake_flash)
    with session(review) as client, monkeypatch.context() as patch:
        if batch:
            pv = client.post(BASE + "folder-preview", json=dict(
                project="甲", source_dir=str(folder), engine="flash", mode="dialect",
                folder="01_访谈转录", workspace="ws-1", hotwords=[])).json()
            # Replacement after confirmation preview must never be bound to the original transcript.
            source.write_bytes(recording(2, freq=720))
            run = client.post(BASE + "batch-start", json=dict(
                project="甲", token=pv["token"], confirmed=True, key="test_key_batch")).json()
        else:
            patch.setattr(service, "_persist_audio_binding", no_space)
            run = start(client, preview(client, wav=original).json()["token"]).json()
        task = wait(client, run["task_id"])
        meta = task["meta"]
        assert task["status"] == "attention" and "录音待关联" in task["summary"]
        assert "可回听" not in task["summary"] and "synthetic-private" not in str(task)
        assert meta["issues"][0]["file"] == meta["path"]
        assert "无需重新转写" in meta["issues"][0]["reason"]
        if batch:
            assert meta["done_count"] == 1 and not meta["failed_count"]
        else:
            assert meta["searchable"] and not meta["audio_bound"]
        scope = dict(project="甲", rel_path=meta["path"])
        opened = client.post("/api/review/open", json=scope).json()
        assert not opened["bound_audio"]["available"] and opened["bound_audio"]["audio_sha256"]
        patch.undo()
        rebound = client.post(BASE + "bind-audio", data=scope,
                              files={"recording": ("恢复.wav", original, "audio/wav")}).json()
        assert rebound["matched"] and rebound["bound_audio"]["available"]
        assert not client.post(BASE + "list", json={"project": "甲"}).json()["batches"]
        assert calls == [1]


def test_persistent_bound_audio_playback_retranscribe_folder_and_unbind(review, monkeypatch, tmp_path):
    """Transcribed recordings auto-bind in #review-player, support Range streaming, segment re-transcribe, folder zero-copy, and unbind/rebind."""
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    wav_single = recording(3, freq=440)
    wav_folder = recording(2, freq=520)

    async def fake_flash(*args, **kwargs):
        return dict(
            usage={"total_tokens": 18, "input_tokens": 12, "output_tokens": 6},
            text="访谈自动绑定录音原话。",
            turns=[
                dict(start_ms=0, end_ms=1200, text="我们村以前种水稻。", timing="sentence", speaker="说话人 1", clip=1),
                dict(start_ms=1300, end_ms=2500, text="嗯。", timing="sentence", speaker="说话人 2", clip=1),
                dict(start_ms=2600, end_ms=3000, text="后来办了村办企业。", timing="sentence", speaker="说话人 1", clip=1),
            ],
        )

    monkeypatch.setattr(qwen, "recognize", fake_flash)
    root = review.engine.config.primary_dir / "甲"

    with session(review) as client:
        lib = client.headers["X-PaperRAG-Library"]
        # 1. Single upload transcription -> persists local audio binding
        p = preview(client, wav=wav_single).json()
        done = wait(client, start(client, p["token"]).json()["task_id"])
        assert done["status"] == "done"
        rel = done["meta"]["path"]

        # 2. review/open returns bound_audio available=True
        opened = client.post(
            "/api/review/open",
            json={"project": "甲", "rel_path": rel},
        ).json()
        assert opened["bound_audio"]["available"] is True
        assert opened["bound_audio"]["name"] == "私密.wav"
        assert opened["bound_audio"]["ext"] == ".wav"

        # 3. GET bound-audio enforces lib token and supports Range 206 streaming
        bad_lib = client.get(
            "/api/transcription/bound-audio",
            params={"project": "甲", "rel_path": rel, "lib": "wrong"},
        )
        assert bad_lib.status_code == 403
        full = client.get(
            "/api/transcription/bound-audio",
            params={"project": "甲", "rel_path": rel, "lib": lib},
        )
        assert full.status_code == 200 and full.content == wav_single
        ranged = client.get(
            "/api/transcription/bound-audio",
            params={"project": "甲", "rel_path": rel, "lib": lib},
            headers={"Range": "bytes=0-99"},
        )
        assert ranged.status_code == 206 and len(ranged.content) == 100 and ranged.content == wav_single[:100]

        # 4. Segment re-transcription works with use_bound_audio=1 (no file re-upload!)
        seg_prev = client.post(
            BASE + "segment-preview",
            data={
                "project": "甲",
                "rel_path": rel,
                "segment_id": "S000001",
                "start_ms": "0",
                "end_ms": "1500",
                "mode": "dialect",
                "workspace": "ws-1",
                "hotwords": "[]",
                "use_bound_audio": "1",
            },
        )
        assert seg_prev.is_success
        assert seg_prev.json()["name"] == "私密.wav"

        # 5. Unbind detaches audio & prunes cached copy; re-bind rejects wrong file and accepts matching SHA-256
        assert client.post(BASE + "unbind-audio", json={"project": "甲", "rel_path": rel}).is_success
        after_unbind = client.post(
            "/api/review/open",
            json={"project": "甲", "rel_path": rel},
        ).json()
        assert after_unbind["bound_audio"]["available"] is False
        assert after_unbind["bound_audio"]["unlinked"]
        sha = after_unbind["bound_audio"]["audio_sha256"]
        meta_path = service._audio_meta_path(root, sha)
        assert json.loads(meta_path.read_bytes()) == {"sha256": sha, "unlinked_paths": [rel]}
        assert not (meta_path.parent / (sha + ".wav")).exists()

        # Using the same recording with a different draft must not undo an explicit unlink.
        other = "另一版.json"
        (root / other).write_bytes((root / rel).read_bytes())
        assert client.post(BASE + "bind-audio", data={"project": "甲", "rel_path": other},
                           files={"recording": ("同一原音.wav", wav_single, "audio/wav")}).json()["bound"]
        assert client.get(BASE + "bound-audio", params=dict(project="甲", rel_path=rel, lib=lib)).status_code == 404
        assert client.get(BASE + "bound-audio", params=dict(project="甲", rel_path=other, lib=lib)).content == wav_single

        wrong_bind = client.post(
            BASE + "bind-audio",
            data={"project": "甲", "rel_path": rel},
            files={"recording": ("错误.wav", wav_folder, "audio/wav")},
        ).json()
        assert wrong_bind["bound"] is False and wrong_bind["matched"] is False

        ok_bind = client.post(
            BASE + "bind-audio",
            data={"project": "甲", "rel_path": rel},
            files={"recording": ("原音回绑.wav", wav_single, "audio/wav")},
        ).json()
        assert ok_bind["bound"] is True and ok_bind["bound_audio"]["available"] is True
        assert ok_bind["bound_audio"]["name"] == "原音回绑.wav"
        # A damaged copy with a valid-looking filename must not survive a verified rebind.
        cached = root / service.CACHE / service.AUDIO_CACHE / (ok_bind["bound_audio"]["audio_sha256"] + ".wav")
        cached.write_bytes(b"truncated")
        rebound = client.post(BASE + "bind-audio", data={"project": "甲", "rel_path": rel},
                              files={"recording": ("原音回绑.wav", wav_single, "audio/wav")})
        assert rebound.json()["bound"] and cached.read_bytes() == wav_single

        # 6. Folder batch binds zero-copy via source_path without duplicating audio into cache dir
        folder_dir = tmp_path / "田野原音"
        folder_dir.mkdir()
        f_wav = folder_dir / "村干部.wav"
        f_wav.write_bytes(wav_folder)
        fp = client.post(BASE + "folder-preview", json={
            "project": "甲", "source_dir": str(folder_dir), "engine": "flash",
            "mode": "dialect", "folder": "01_访谈转录", "workspace": "ws-1", "hotwords": [],
        }).json()
        fb = wait(client, client.post(BASE + "batch-start", json={
            "project": "甲", "token": fp["token"], "key": "test_key_no_log", "confirmed": True,
        }).json()["task_id"])
        assert fb["status"] == "done"
        f_rel = fb["meta"]["path"]
        f_open = client.post(
            "/api/review/open",
            json={"project": "甲", "rel_path": f_rel},
        ).json()
        assert f_open["bound_audio"]["available"] is True and f_open["bound_audio"]["name"] == "村干部.wav"
        f_sha = f_open["bound_audio"]["audio_sha256"]
        assert not (root / service.CACHE / service.AUDIO_CACHE / f"{f_sha}.wav").exists()
        assert client.get(
            "/api/transcription/bound-audio",
            params={"project": "甲", "rel_path": f_rel, "lib": lib},
        ).content == wav_folder

        # 7. Backup still excludes all .paper-rag-transcription/audio artifacts
        from zipfile import ZipFile
        from paper_rag import backup as backup_mod
        bdir = tmp_path / "bk"
        bdir.mkdir()
        created = backup_mod.create(review.engine.config, bdir, lambda *_: None, light=False)
        with ZipFile(bdir / created["name"]) as zf:
            names = zf.namelist()
            assert not any(".paper-rag-transcription" in n for n in names)
            assert not any(n.endswith((".wav", ".mp3", ".m4a", ".binding")) for n in names)


def test_transcript_file_preview_defaults_to_readable_edition_and_allows_original_toggle(review, monkeypatch):
    """GET /api/file/preview renders transcripts as readable edition (applying approved edits/folds and merging turns), with ?edition=original fallback."""
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)

    async def fake_flash(*args, **kwargs):
        return dict(
            usage={"total_tokens": 20, "input_tokens": 12, "output_tokens": 8},
            text="测试易读整理稿。",
            turns=[
                dict(start_ms=0, end_ms=5000, text="我们以前住在开弦工村。", timing="sentence", speaker="说话人 1", clip=1),
                dict(start_ms=6000, end_ms=10000, text="村里水网很密。", timing="sentence", speaker="说话人 1", clip=1),
                dict(start_ms=11000, end_ms=12000, text="嗯嗯。", timing="sentence", speaker="说话人 2", clip=1),
                dict(start_ms=650000, end_ms=660000, text="后来发展了电商。", timing="sentence", speaker="说话人 1", clip=1),
            ],
        )

    monkeypatch.setattr(qwen, "recognize", fake_flash)

    with session(review) as client:
        p = preview(client, wav=recording(3, freq=460)).json()
        done = wait(client, start(client, p["token"]).json()["task_id"])
        rel = done["meta"]["path"]

        # Before any cleaning: default preview is still readable edition (same-speaker merged, outline built for >10min span)
        uncleaned = client.get(
            "/api/file/preview",
            params={"kb": "primary", "project": "甲", "rel_path": rel},
        ).json()
        assert uncleaned["preview_edition"] == "readable"
        assert "[00:00:00] 说话人 1：我们以前住在开弦工村。村里水网很密。" in uncleaned["preview_text"]
        assert len(uncleaned["preview_outline"]) == 2

        # Open in review, approve a speaker rename, a text correction, and a readable fold
        opened = client.post("/api/review/open", json={"project": "甲", "rel_path": rel}).json()
        ver = opened["version"]
        client.post("/api/review/propose", json={
            "project": "甲", "rel_path": rel, "version": ver,
            "segment_id": "S000001", "type": "speaker", "target": "corrected",
            "original": "说话人 1", "suggestion": "受访者周叔", "reason": "确认身份",
        })
        client.post("/api/review/propose", json={
            "project": "甲", "rel_path": rel, "version": ver,
            "segment_id": "S000001", "type": "entity", "target": "corrected",
            "original": "开弦工村", "suggestion": "开弦弓村", "reason": "地名校对",
        })
        client.post("/api/review/propose", json={
            "project": "甲", "rel_path": rel, "version": ver,
            "segment_id": "S000003", "type": "fold", "target": "readable",
            "original": "嗯嗯。", "suggestion": "", "reason": "口语短应答",
        })
        opened2 = client.post("/api/review/open", json={"project": "甲", "rel_path": rel}).json()
        for prop in opened2["proposals"]:
            assert client.post("/api/review/decide", json={
                "project": "甲", "rel_path": rel, "version": ver,
                "id": prop["id"], "status": "approved",
            }).is_success

        # Now default preview reflects approved readable edits and omits folded filler
        cleaned = client.get(
            "/api/file/preview",
            params={"kb": "primary", "project": "甲", "rel_path": rel},
        ).json()
        assert cleaned["preview_edition"] == "readable"
        assert cleaned["preview_readable_stats"]["has_review"] is True
        assert cleaned["preview_readable_stats"]["approved_count"] == 3
        assert cleaned["preview_readable_stats"]["folded_count"] == 1
        assert "受访者周叔：我们以前住在开弦弓村。" in cleaned["preview_text"]
        assert "嗯嗯。" not in cleaned["preview_text"]

        # Explicit ?edition=original returns raw uncleaned turns verbatim
        raw = client.get(
            "/api/file/preview",
            params={"kb": "primary", "project": "甲", "rel_path": rel, "edition": "original"},
        ).json()
        assert raw["preview_edition"] == "original"
        assert "开弦工村" in raw["preview_text"]
        assert "嗯嗯。" in raw["preview_text"]


def test_manual_binding_checks_source_and_survives_nested_rename_and_restore(review, tmp_path):
    root = review.engine.config.primary_dir / "甲"
    old = "A/子库/访谈.txt"
    new = "B/子库/访谈.txt"
    other = "AA/访谈.txt"
    wav = recording(1)
    for rel in (old, other):
        (root / rel).parent.mkdir(parents=True)
        (root / rel).write_text("说话人 1 00:00:00\n合成访谈。", encoding="utf8")
    with TestClient(create_app(engine=review.engine, trash_dir_override=tmp_path / "trash"),
                    headers={"X-PaperRAG-Library": backup.workspace(review.engine.config)}) as client:
        def opened(rel):
            return client.post("/api/review/open", json=dict(project="甲", rel_path=rel)).json()["bound_audio"]

        def stream(rel):
            return client.get(BASE + "bound-audio", params=dict(project="甲", rel_path=rel,
                                                               lib=client.headers["X-PaperRAG-Library"]))
        for rel in (old, other):
            assert not opened(rel)["available"]
            assert client.post(BASE+"bind-audio", data=dict(project="甲", rel_path=rel),
                               files={"recording": ("样本.wav", wav, "audio/wav")}).json()["bound"]
        args = dict(kb="primary", project="甲")
        assert client.post("/api/subkb/rename", json=dict(**args, old_sub_kb="A", new_sub_kb="B")).is_success
        assert opened(new)["available"] and opened(other)["available"]
        assert stream(new).content == wav
        (root / old).parent.mkdir(parents=True)
        (root / old).write_text("说话人 1 00:00:00\n不同的人。", encoding="utf8")
        assert not opened(old)["available"] and stream(old).status_code == 404
        assert client.post(BASE+"unbind-audio", json=dict(project="甲", rel_path=other)).is_success
        assert stream(new).content == wav and not opened(other)["available"]
        original = (root / new).read_bytes()
        (root / new).write_text("说话人 2 00:00:00\n同路径替换。", encoding="utf8")
        assert not opened(new)["available"] and stream(new).status_code == 404
        (root / new).write_bytes(original)
        assert stream(new).content == wav
        assert client.post("/api/file/trash", json=dict(**args, rel_path=new)).is_success
        assert stream(new).status_code == 404
        (root / new).write_bytes(original)
        assert opened(new)["available"] and stream(new).content == wav
        assert client.post(BASE+"unbind-audio", json=dict(project="甲", rel_path=new)).is_success
        assert not list((root / service.CACHE / service.AUDIO_CACHE).glob("*.wav"))
        (root/"空子库").mkdir()
        assert client.post("/api/subkb/delete", json=dict(**args, sub_kb="空子库")).is_success
        assert client.post("/api/subkb/delete", json=dict(**args, sub_kb="B")).status_code == 409


def test_legacy_audio_link_requires_reselection_and_stale_pending_bind_is_rejected(review):
    root = review.engine.config.primary_dir / "甲"
    rel = "演示.txt"
    target = root / rel
    target.write_text("说话人 1 00:00:00\n原来如此。", encoding="utf8")
    scope = dict(project="甲", rel_path=rel)
    wav = recording(1)
    with session(review) as client:
        opened = client.post("/api/review/open", json=scope).json()
        operation = dict(scope, audio_epoch=opened["audio_epoch"], audio_writer="a"*32,
                         version=opened["version"], source_digest=opened["source_digest"])

        def bind(n, content=wav):
            return client.post(BASE+"bind-audio", data=dict(operation, audio_order=n),
                               files={"recording": ("音频.wav", content, "audio/wav")})

        first = bind(1).json()["bound_audio"]
        link = service._manual_binding_path(root, rel)
        link.write_text(json.dumps(dict(audio_sha256=first["audio_sha256"], rel_path=rel)), encoding="utf8")
        reopened = client.post("/api/review/open", json=scope).json()
        assert reopened["bound_audio"] == {"available": False, "needs_rebind": True}
        assert link.is_file() and bind(2).json()["bound"]
        assert client.post(BASE+"unbind-audio", json=dict(operation, audio_order=4)).is_success
        assert not bind(3).is_success
        assert not client.post("/api/review/open", json=scope).json()["bound_audio"]["available"]
        second = bind(6, recording(1, freq=660)).json()["bound_audio"]
        assert not bind(5).is_success and second["audio_sha256"] != first["audio_sha256"]
        assert client.post("/api/review/open", json=scope).json()["bound_audio"] == second
        target.write_text("说话人 2 00:00:00\n替换版本。", encoding="utf8")
        assert not bind(7).is_success
    target.write_text("说话人 1 00:00:00\n原来如此。", encoding="utf8")
    with session(review) as client:
        assert not bind(8).is_success
        assert client.post("/api/review/open", json=scope).json()["bound_audio"] == second


def test_external_imported_transcript_persistent_audio_bind_move_and_unbind(review, tmp_path):
    """Externally imported .srt/.txt transcripts persist local audio bindings across reload, survive sub-KB move, and prune on unbind."""
    root = review.engine.config.primary_dir / "甲"
    sub_a = root / "01_访谈转录"
    sub_b = root / "02_复核访谈"
    sub_a.mkdir(parents=True, exist_ok=True)
    sub_b.mkdir(parents=True, exist_ok=True)
    rel_a = "01_访谈转录/外部听悟访谈.srt"
    (root / rel_a).write_text(
        "1\n00:00:00,000 --> 00:00:02,000\n说话人 1：这是外部导入的字幕稿。\n",
        encoding="utf-8",
    )
    wav_a = recording(2, freq=480)
    wav_b = recording(2, freq=620)

    with session(review) as client:
        lib = client.headers["X-PaperRAG-Library"]
        # Initially no bound audio
        opened0 = client.post("/api/review/open", json={"project": "甲", "rel_path": rel_a}).json()
        assert opened0["bound_audio"]["available"] is False

        # Bind audio to external .srt transcript
        b1 = client.post(
            BASE + "bind-audio",
            data={"project": "甲", "rel_path": rel_a},
            files={"recording": ("外部原音A.wav", wav_a, "audio/wav")},
        ).json()
        assert b1["bound"] is True and b1["manual"] is True
        assert b1["bound_audio"]["available"] is True
        assert b1["bound_audio"]["name"] == "外部原音A.wav"
        sha_a = b1["bound_audio"]["audio_sha256"]

        # Re-open returns persistent bound audio and Range-streamable content
        opened1 = client.post("/api/review/open", json={"project": "甲", "rel_path": rel_a}).json()
        assert opened1["bound_audio"]["available"] is True
        assert opened1["bound_audio"]["manual"] is True
        streamed = client.get(
            "/api/transcription/bound-audio",
            params={"project": "甲", "rel_path": rel_a, "lib": lib},
        )
        assert streamed.status_code == 200 and streamed.content == wav_a

        # Replacing with another recording updates binding and prunes old cached audio copy
        b2 = client.post(
            BASE + "bind-audio",
            data={"project": "甲", "rel_path": rel_a},
            files={"recording": ("外部原音B.wav", wav_b, "audio/wav")},
        ).json()
        assert b2["bound"] is True and b2["bound_audio"]["name"] == "外部原音B.wav"
        sha_b = b2["bound_audio"]["audio_sha256"]
        assert sha_b != sha_a
        assert not (root / service.CACHE / service.AUDIO_CACHE / f"{sha_a}.wav").exists()

        # Moving transcript across sub-KBs preserves manual audio binding
        mv = client.post(
            "/api/file/move",
            json={"kb": "primary", "project": "甲", "rel_path": rel_a, "target_sub_kb": "02_复核访谈"},
        )
        assert mv.status_code == 200, mv.text
        rel_b = mv.json()["new_rel_path"]
        opened2 = client.post("/api/review/open", json={"project": "甲", "rel_path": rel_b}).json()
        assert opened2["bound_audio"]["available"] is True
        assert opened2["bound_audio"]["name"] == "外部原音B.wav"
        assert client.get(
            "/api/transcription/bound-audio",
            params={"project": "甲", "rel_path": rel_b, "lib": lib},
        ).content == wav_b

        # No .json files leaked under .paper-rag-transcription/
        assert not list((root / service.CACHE).rglob("*.json"))

        # Unbind removes link and prunes cached audio copy
        assert client.post(BASE + "unbind-audio", json={"project": "甲", "rel_path": rel_b}).is_success
        opened3 = client.post("/api/review/open", json={"project": "甲", "rel_path": rel_b}).json()
        assert opened3["bound_audio"]["available"] is False
        assert not (root / service.CACHE / service.AUDIO_CACHE / f"{sha_b}.wav").exists()


def test_qwen_audio_4_asr_protocol_and_top_level_response():
    seen_bodies = []

    def send_sse(request):
        body = json.loads(request.content.decode("utf-8"))
        seen_bodies.append(body)
        # Official Qwen-Audio-4-ASR top-level response (no "output" wrapper)
        payload = {
            "sentence": {
                "sentence_id": 1,
                "begin_time": 0,
                "end_time": 1800,
                "text": "青泉新村推进片区化建设。",
                "channel_id": 0,
                "speaker_id": 0,
                "sentence_end": True,
            },
            "text": "青泉新村推进片区化建设。",
            "sentences": [
                {
                    "sentence_id": 1,
                    "begin_time": 0,
                    "end_time": 1800,
                    "text": "青泉新村推进片区化建设。",
                    "channel_id": 0,
                    "speaker_id": 0,
                    "sentence_end": True,
                }
            ],
            "usage": {"duration": 2, "input_tokens": 18, "output_tokens": 0, "total_tokens": 18},
        }
        sse = f"data: {json.dumps(payload, ensure_ascii=False)}\n\ndata: [DONE]\n\n"
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    long_ctx = "上文背景" * 120  # > 400 chars; must be trimmed safely under official limit
    res = asyncio.run(
        qwen.recognize(
            b"RIFF", "ws-1", "secret_test", "both", 2, 220000, 2000,
            model=qwen.MODEL_V4,
            hotwords=["青泉新村", "沿河堤"],
            context_text=long_ctx,
            acoustic_scene="far_field",
            transport=httpx.MockTransport(send_sse),
        )
    )
    assert len(seen_bodies) == 1
    req = seen_bodies[0]
    assert req["model"] == "qwen-audio-4-asr"
    params = req["parameters"]
    assert params["diarization_enabled"] is True
    assert params["keep_dialect"] is True
    assert params["acoustic_scene"] == "far_field"
    assert "speaker_diarization_enabled" not in params
    assert params["vocabulary"] == {"青泉新村": 4, "沿河堤": 4}
    msgs = req["input"]["messages"]
    assert len(msgs) == 3
    assert msgs[0]["role"] == "user" and msgs[0]["content"][0]["type"] == "input_text"
    assert msgs[1]["role"] == "assistant" and msgs[1]["content"][0]["type"] == "text"
    assert msgs[2]["role"] == "user" and msgs[2]["content"][0]["type"] == "input_audio"
    assert len(msgs[0]["content"][0]["text"]) + len(msgs[1]["content"][0]["text"]) <= 400

    assert res["text"] == "青泉新村推进片区化建设。"
    assert res["usage"]["duration"] == 2
    assert len(res["turns"]) == 1
    assert res["turns"][0]["speaker"] == "片段 2 · 说话人 0"
    assert res["turns"][0]["start_ms"] == 220000 and res["turns"][0]["end_ms"] == 221800

    assert qwen.estimate(100, qwen.MODEL_V4) == [0.02, 0.02]
    assert ledger.reported_cny({"duration": 100, "input_tokens": 0, "output_tokens": 0}, model=qwen.MODEL_V4) == 0.02


def test_qwen4_end_to_end_multi_clip_context_and_segment_retranscribe(review, monkeypatch):
    monkeypatch.setattr(audio, "CLIP_SECONDS", 2)
    captured = []
    real = qwen.recognize

    async def fake(*args, **kwargs):
        clip_no = args[4]

        def send(request):
            body = json.loads(request.content.decode("utf-8"))
            captured.append(body)
            txt = f"第{clip_no}片青泉原话。"
            payload = {
                "sentence": {
                    "sentence_id": 1,
                    "begin_time": 0,
                    "end_time": 1500,
                    "text": txt,
                    "channel_id": 0,
                    "speaker_id": 0,
                    "sentence_end": True,
                },
                "text": txt,
                "sentences": [
                    {
                        "sentence_id": 1,
                        "begin_time": 0,
                        "end_time": 1500,
                        "text": txt,
                        "channel_id": 0,
                        "speaker_id": 0,
                        "sentence_end": True,
                    }
                ],
                "usage": {"duration": 2, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
            }
            return httpx.Response(200, json=payload)

        return await real(*args, transport=httpx.MockTransport(send), **kwargs)

    monkeypatch.setattr(qwen, "recognize", fake)
    wav_5s = recording(5.0)
    with session(review) as client:
        pv = client.post(
            BASE + "preview?engine=qwen4",
            data={"project": "甲", "folder": "01_访谈转录", "engine": "qwen4", "mode": "both", "workspace": "ws-1"},
            files={"recording": ("青泉四代测试.wav", wav_5s, "audio/wav")},
        )
        assert pv.status_code == 200, pv.text
        pdata = pv.json()
        assert pdata["engine"] == "qwen4"
        assert pdata["model"] == "qwen-audio-4-asr"
        assert pdata["mode"] == "both"
        assert pdata["estimate"][0] == pdata["estimate"][1] and pdata["estimate"][0] > 0

        st = start(client, pdata["token"]).json()
        done_task = wait(client, st["task_id"])
        assert done_task["status"] == "done", done_task
        assert "回报 6 秒" in done_task["detail"]

        # Clip 1 has no prior context; clip 2 carries clip 1 text; clip 3 carries clip 2 text.
        assert len(captured) == 3
        assert len(captured[0]["input"]["messages"]) == 1
        assert len(captured[1]["input"]["messages"]) == 3
        assert "第1片青泉原话。" in captured[1]["input"]["messages"][0]["content"][0]["text"]
        assert "第2片青泉原话。" in captured[2]["input"]["messages"][0]["content"][0]["text"]

        # Saved transcript metadata & ledger usage
        rel_path = done_task["meta"]["path"]
        saved_json = json.loads((review.engine.config.primary_dir / "甲" / rel_path).read_bytes())
        assert saved_json["source"]["engine"] == "qwen4"
        assert saved_json["source"]["model"] == "qwen-audio-4-asr"
        assert saved_json["source"]["mode"] == "both"

        usage_summary = client.post(BASE + "usage", json={"project": "甲"}).json()
        v4_rows = [m for m in usage_summary["by_model"] if m["model"] == "qwen-audio-4-asr"]
        assert len(v4_rows) == 1
        assert v4_rows[0]["duration"] == 6
        assert v4_rows[0]["reported_cny"] == round(6 * qwen.DURATION_RATE_CNY, 6)

        # Segment retranscribe with engine=qwen4 and mode=both
        seg_pv = client.post(
            BASE + "segment-preview",
            data={
                "project": "甲",
                "rel_path": rel_path,
                "segment_id": "seg-1",
                "start_ms": "0",
                "end_ms": "2000",
                "engine": "qwen4",
                "mode": "both",
                "workspace": "ws-1",
                "use_bound_audio": "1",
            },
        )
        assert seg_pv.status_code == 200, seg_pv.text
        sp = seg_pv.json()
        assert sp["engine"] == "qwen4" and sp["model"] == "qwen-audio-4-asr"
        seg_res = client.post(
            BASE + "segment-start",
            json={"project": "甲", "token": sp["token"], "key": "secret_test", "confirmed": True},
        )
        assert seg_res.status_code == 200, seg_res.text
        sr = seg_res.json()
        assert sr["model"] == "qwen-audio-4-asr"
        assert sr["reported_cny"] == round(2 * qwen.DURATION_RATE_CNY, 6)


def test_qwen4_resume_counts_each_receipt_once_and_skips_context_after_silence(review, monkeypatch):
    monkeypatch.setattr(audio, "CLIP_SECONDS", 2)
    calls = []

    async def fake(*args, **kw):
        n = args[4]
        calls.append((n, kw.get("context_text")))
        assert kw["model"] == qwen.MODEL_V4 and kw["acoustic_scene"] == "far_field"
        if len(calls) == 2:
            raise qwen.Rejected("拒收")
        spoken = "" if n == 2 else "片段" + str(n)
        return dict(usage={"duration": 2}, text=spoken, turns=[
            dict(start_ms=args[5], end_ms=args[5]+600, text=spoken, timing="sentence")
        ] if spoken else [])

    monkeypatch.setattr(qwen, "recognize", fake)
    with session(review) as client:
        pre = preview(client, engine="qwen4").json()
        first = start(client, pre["token"]).json()
        assert wait(client, first["task_id"])["status"] == "error"
        assert not preview(client, engine="flash", resume=first["job"]).is_success
    with session(review) as client:
        retry = preview(client, engine="qwen4", resume=first["job"]).json()
        assert retry["done"] == 1 and retry["estimate"][0] < pre["estimate"][0]
        last = wait(client, start(client, retry["token"]).json()["task_id"])
        assert last["status"] == "done"
        assert calls == [(1, None), (2, "片段1"), (2, "片段1"), (3, None)]
        data = client.post(BASE+"usage", json={"project":"甲"}).json()
        record, = data["by_model"]
        assert record["duration"] == 6 and record["reported_cny"] == 0.0012
        assert record["requests_sent"] == 3


def test_qwen4_near_field_without_previous_text_is_pinned_to_preview(review, monkeypatch, tmp_path):
    monkeypatch.setattr(audio, "CLIP_SECONDS", 2)
    seen = []

    async def fake(*args, **kwargs):
        seen.append((args[4], kwargs["acoustic_scene"], kwargs.get("context_text")))
        return dict(usage={"duration": 2}, text="测试。", turns=[
            dict(start_ms=args[5], end_ms=args[5] + 500, text="测试。", timing="sentence")
        ])

    monkeypatch.setattr(qwen, "recognize", fake)
    folder = tmp_path / "synthetic"
    folder.mkdir()
    for n in range(2):
        (folder / f"test{n}.wav").write_bytes(recording(3, freq=440 + n * 30))
    data = dict(project="甲", source_dir=str(folder), engine="qwen4", mode="both",
                folder="01_访谈转录", workspace="ws-1", acoustic_scene="near_field", carry_context=False)
    with session(review) as client:
        for bad in (dict(acoustic_scene="any"), dict(carry_context="wrong")):
            assert not client.post(BASE+"folder-preview", json={**data, **bad}).is_success
        plan = client.post(BASE+"folder-preview", json=data).json()
        assert plan["acoustic_scene"] == "near_field" and not plan["carry_context"] and not seen
        # A start message cannot extend the original preview.
        task = client.post(BASE+"batch-start", json=dict(project="甲", token=plan["token"],
                           key="test_key", confirmed=True, acoustic_scene="far_field", carry_context=True))
        assert wait(client, task.json()["task_id"])["status"] == "done"
        assert seen == [(1, "near_field", None), (2, "near_field", None)] * 2
        files = list((review.engine.config.primary_dir / "甲").rglob("*转录稿*.json"))
        assert len(files) == 2
        for file in files:
            source = json.loads(file.read_bytes())["source"]
            assert source["acoustic_scene"] == "near_field" and not source["carry_context"]
