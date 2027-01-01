"""Opt-in file concurrency, with synthetic audio and local model doubles only."""

import asyncio
import threading
import time

import pytest
from starlette.testclient import TestClient

from paper_rag import resources, review_jobs
from paper_rag.feedback import InputProblem
from paper_rag.transcription import qwen
from paper_rag.web_server import create_app
from tests import test_review_core, test_review_jobs
from tests.test_review_jobs import (
    AGENT,
    API,
    BASE,
    PRICE,
    SCOPE,
    credentials,
    model,
    post,
    start,
    wait,
)
from tests.test_transcription import BASE as ASR
from tests.test_transcription import recording, session
from tests.test_transcription import wait as settle

audio = test_review_core.review
review = test_review_jobs.review


@pytest.fixture(autouse=True)
def calm(monkeypatch):
    monkeypatch.setattr(resources, "memory_pressure", lambda: False)
    monkeypatch.setattr(resources.Capacity, "_under_load", lambda self, now: False)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)


def prepare(review, config=API):
    client, engine, _, path = review
    other = path.with_name("三号.txt")
    other.write_text("说话人 1 00:03:21\n青何村。", encoding="utf8")
    if config["mode"] == "api":
        model(engine)
        post(client, "job_price", PRICE)
    return dict(config, paths=[path.name, "二号.txt", other.name], parallelism=3)


def record(client, job):
    return post(client, "job_record", dict(**SCOPE, id=job["id"]))["job"]


def test_only_distinct_files_per_slot_with_barrier_scope_and_retry(review):
    client = review[0]
    body = prepare(review, AGENT)
    for n in (0, 4, True, "2"):
        assert not client.post(BASE + "job_preview", json=dict(body, parallelism=n)).is_success
    task = start(client, body)
    auth, code = credentials(task)

    def call(tool, **args):
        return post(client, "bridge", dict(auth, tool=tool, **args))

    claim = call("claim_review_task", code=code)
    assert claim["available_slots"] == 3
    batches = [call("get_review_batch", slot=n) for n in (1, 2, 3)]
    numbers = [b["batch_id"] for b in batches]
    assert numbers[0] == 1 and numbers[1] > 2
    assert len({b["segments"][0]["segment_id"].split(".")[0] for b in batches}) == 3
    assert call("get_review_batch", slot=2) == batches[1]
    assert not client.post(BASE + "bridge", json=dict(auth, tool="get_review_context", batch_id=2)).is_success
    assert not client.post(BASE + "bridge", json=dict(auth, tool="get_review_batch", slot=4)).is_success

    def submit(n):
        return call("submit_review_proposals", batch_id=n, proposals=[])

    submit(numbers[2])
    submit(numbers[1])
    submit(numbers[2])
    assert call("get_review_batch", slot=3)["waiting"]
    r = record(client, task["job"])
    assert (
        r["done"] == 2 and r["batch_states"][0] == "delivered" and r["batch_states"][numbers[2] - 1] == "done"
    )
    assert "未选中" not in str(r)
    post(client, "job_stop", dict(**SCOPE, id=r["id"]))
    assert not client.post(BASE + "bridge", json=dict(auth, tool="get_review_batch")).is_success
    retry = dict(**SCOPE, retry_id=r["id"])
    preview = post(client, "job_preview", retry)
    assert preview["done"] == 2 and preview["batches"] + preview["checks"] == r["total"] - 2
    resumed = start(client, retry, preview)
    auth, code = credentials(resumed)
    call("claim_review_task", code=code)
    expected = [i for i in range(1, r["total"] + 1) if i not in numbers[1:]]
    for n in expected:
        b = call("get_review_batch")
        assert b["batch_id"] == n
        submit(n)
    call("finish_review_task")
    assert wait(client)["done"] == r["total"]


@pytest.mark.parametrize("why", ["timeout", "stop", "rate", "incomplete"])
def test_parallel_partial_and_retry(review, monkeypatch, why):
    client, engine, service, path = review
    body = prepare(review)
    calls = []
    gate = threading.Event()
    ready = threading.Event()
    failed = []

    def ask(plan, batch, transport):
        calls.append((batch.path, batch.check, batch.segments[0]["text"][:4]))
        if len(calls) == 3:
            ready.set()
        assert gate.wait(8)
        if batch.path == path.name and not failed and why != "stop":
            failed.append(True)
            if why == "timeout":
                raise TimeoutError()
            if why == "incomplete":
                raise review_jobs.packing.Incomplete()
            exc = RuntimeError("blocked")
            exc.stop_batch = True
            raise exc
        time.sleep(0.08)
        return []

    monkeypatch.setattr(review_jobs, "_ask", ask)
    pv = post(client, "job_preview", body)
    assert pv["parallelism"] == 3
    assert post(client, "job_preview", dict(body, parallelism=1))["requests"] == pv["requests"]
    try:
        task = start(client, body, pv)["job"]
        assert ready.wait(5), calls
        r = record(client, task)
        assert r["api_calls"] == 3 and len(r["active_paths"]) == 3
        assert len({row[0] for row in calls}) == 3
        if why == "stop":
            post(client, "job_stop", dict(**SCOPE, id=r["id"]))
    finally:
        gate.set()
    job = wait(client, "stopped" if why == "stop" else "error")
    assert job["done"] == (3 if why == "stop" else 2)
    before = record(client, job)
    assert before["batch_states"].count("done") == job["done"]
    assert len(calls) == 3
    if why != "stop":
        assert before["documents"][0]["status"] == ("check" if why == "timeout" else "error")
    assert before.get("needs_cost_check", False) == (why == "timeout")
    retry = dict(**SCOPE, retry_id=job["id"])
    with TestClient(create_app(engine=engine, llm_transport_override=service)) as other:
        next_pv = post(other, "job_preview", retry)
        if why == "rate":
            assert next_pv["effective_parallelism"] == 1
        if why == "incomplete":
            assert next_pv["requests"] > pv["requests"] - job["done"]
        else:
            assert next_pv["requests"] == pv["requests"] - job["done"]
        if why == "timeout":
            req = dict(**SCOPE, ticket=next_pv["ticket"], confirmed=True)
            assert not other.post(BASE + "job_start", json=req).is_success
            req.update(ticket=post(other, "job_preview", retry)["ticket"], cost_checked=True)
            post(other, "job_start", req)
        else:
            start(other, retry, next_pv)
        result = wait(other)
        assert len(calls) == next_pv["requests"] + 3
        assert result["done"] == result["total"]
        assert all(calls.count(row) == 1 for row in calls[:3] if row[0] != "一号.txt")
        assert record(other, result)["batch_states"] == ["done"] * result["total"]


def batch_preview(client, tmp_path, count):
    p = tmp_path / "录音"
    p.mkdir()
    for n in range(count):
        (p / f"录音{n}.wav").write_bytes(recording(2, freq=330 + 80 * n))
    (p / "重复.wav").write_bytes((p / "录音0.wav").read_bytes())
    return client.post(
        ASR + "folder-preview",
        json=dict(
            project="甲",
            source_dir=str(p),
            engine="flash",
            mode="dialect",
            folder="01_访谈转录",
            workspace="ws-1",
            hotwords=[],
        ),
    ).json()


def begin(client, pv, limit):
    return client.post(
        ASR + "batch-start",
        json=dict(project="甲", token=pv["token"], key="test-synthetic", confirmed=True, parallelism=limit),
    ).json()


def transcript(n):
    return dict(
        usage={"total_tokens": 24, "input_tokens": 18, "output_tokens": 6},
        text=f"试录{n}。",
        turns=[dict(start_ms=50, end_ms=1000, text=f"试录{n}。", timing="sentence", speaker="", clip=1)],
    )


@pytest.mark.parametrize(
    "limit,stop,pressure",
    [(1, False, False), (2, False, False), (3, False, False), (3, True, False), (3, False, True)],
)
def test_asr_parallel(audio, tmp_path, monkeypatch, limit, stop, pressure):
    monkeypatch.setattr(resources, "memory_pressure", lambda: pressure)
    live = set()
    calls = []
    level = []

    async def fake(data, *args, **kwargs):
        assert data not in live and data not in calls
        live.add(data)
        calls.append(data)
        level.append(len(live))
        seq = len(calls)
        await asyncio.sleep(0.22)
        live.remove(data)
        return transcript(seq)

    monkeypatch.setattr(qwen, "recognize", fake)
    with session(audio) as client:
        pv = batch_preview(client, tmp_path, 5)
        assert pv["runnable_count"] == 5
        job = begin(client, pv, limit)
        if stop:
            for _ in range(300):
                if len(live) == limit:
                    break
                time.sleep(0.01)
            assert len(live) == limit
            assert client.post(ASR + "stop", json=dict(project="甲", task_id=job["task_id"])).is_success
        result = settle(client, job["task_id"])
        assert max(level) == (1 if pressure else limit)
        if stop:
            assert len(calls) == limit and result["status"] in ("attention", "stopped")
            pv = client.post(
                ASR + "batch-resume-preview", json=dict(project="甲", batch_id=job["batch_id"])
            ).json()
            left = begin(client, pv, limit)
            result = settle(client, left["task_id"])
        assert result["meta"]["done_count"] == 5 and len(calls) == 5, result


def test_resource_limit_never_cancels_active_tasks(tmp_path, monkeypatch):
    activity = resources.Activity(tmp_path)
    other = resources.Activity(tmp_path)
    shape = type("Engine", (), {"activity": activity})
    with other.reading():
        assert not (tmp_path / ".sync").exists()
    cap = resources.Capacity(shape, 3)
    assert cap.current() == 3
    with other.reading(), other.reading():
        assert cap.current() == 1
        assert "查阅" in cap.reason
    assert other._held
    other.close()
    monkeypatch.setattr(resources.time, "monotonic", lambda: 1_000_000_000)
    assert cap.current() == 3
    cap.reduce("请求受限")
    assert cap.current() == 1


def test_sibling_cost_entries_serialized_and_receipts_idempotent(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from paper_rag.transcription import ledger

    original = ledger.load_entries

    def slow(root):
        current = original(root)
        time.sleep(0.02)
        return current

    monkeypatch.setattr(ledger, "load_entries", slow)

    def save(n):
        return ledger.append_entry(
            tmp_path,
            kind="batch",
            entry_id=str(n),
            status="done" if n % 2 else "failed",
            recording_name=f"录音{n}",
            audio_sha256=str(n) * 64,
            duration_ms=2200,
            range_ms=[0, 2200],
            engine="flash",
            model="local",
            mode="dialect",
            hotword_count=0,
            requests_planned=1,
            requests_sent=1,
            estimate_cny=[0, 1],
            usage=dict(input_tokens=3, output_tokens=1),
        )

    with ThreadPoolExecutor(3) as pool:
        list(pool.map(save, [1, 2, 3, 1, 4, 3, 5, 6, 6]))
    saved = ledger.load_entries(tmp_path)
    assert {row["id"] for row in saved} == set("123456")
    assert sum(row["requests_sent"] for row in saved) == 6


def test_agent_slot_requires_modern_claim(monkeypatch):
    from paper_rag import review_mcp

    pending = []
    modern = False

    class LocalClient:
        def __init__(self, **kw):
            assert kw["trust_env"] is False

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def post(self, url, json):
            pending.append(json["tool"])
            data = {"ok": True}
            if modern:
                data.update(available_slots=2, parallelism=2, slot=json.get("slot"))
            return type("Reply", (), dict(is_success=True, json=lambda self: data))()

    monkeypatch.setattr(review_mcp.httpx, "Client", LocalClient)
    tools = {t.name: t.fn for t in review_mcp.create_server()._tool_manager.list_tools()}

    def multi(id):
        import json

        return json.loads(tools["get_review_batch"](id, slot=2))["ok"]

    tools["claim_review_task"]("legacy", "code")
    assert not multi("legacy") and pending == ["claim_review_task"]
    modern = True
    tools["claim_review_task"]("granted", "another")
    assert multi("granted") and not multi("other")
    tools["finish_review_task"]("granted")
    assert not multi("granted") and pending.count("get_review_batch") == 1


def test_quota_stops_new_files_and_multiple_clips_keep_order(audio, tmp_path, monkeypatch):
    from paper_rag.transcription import audio as clips
    from paper_rag.transcription import ledger

    monkeypatch.setattr(clips, "CLIP_SECONDS", 1)
    attempts = []
    first = set()

    async def service(data, *args, **kw):
        number = args[3]
        attempts.append(number)
        if number == 1:
            first.add(data)
        if len(attempts) == 1:
            await asyncio.sleep(0.1)
            raise qwen.Rejected("千问暂时无法继续。请检查账户额度，或稍后重试。")
        await asyncio.sleep(0.2)
        return transcript(number)

    monkeypatch.setattr(qwen, "recognize", service)
    with session(audio) as client:
        pv = batch_preview(client, tmp_path, 5)
        job = begin(client, pv, 3)
        result = settle(client, job["task_id"])
        assert 1 <= len(first) <= 3 and 2 not in attempts
        assert result["meta"]["failed_count"] == 1
        assert result["meta"]["paused_count"] >= 2
        entries = ledger.load_entries(audio.engine.config.primary_dir / "甲")
        assert sum(row["requests_sent"] for row in entries) == len(first) - 1


def test_recovery_refuses_count_shift_between_files():
    from types import SimpleNamespace as NS

    from paper_rag.review_parallel import resume

    batches = [NS(path=key, check=False) for key in ("甲", "甲", "乙")]
    summary = dict(
        batch_states=["done", "pending", "pending"],
        done=1,
        documents=[dict(path="甲", done=1), dict(path="乙", done=0)],
    )
    assert resume(summary, batches) == summary["batch_states"]
    for change in (
        ["pending", "pending", "done"],
        ["pending", "done", "pending"],
        ["done", "done", "pending"],
    ):
        with pytest.raises(InputProblem):
            resume(dict(summary, batch_states=change), batches)


def test_parallel_multiclip_qwen4_keeps_each_recordings_context_and_order(audio, tmp_path, monkeypatch):
    import io
    import wave

    import numpy as np

    from paper_rag.transcription import audio as clips
    from paper_rag.transcription import ledger

    monkeypatch.setattr(clips, "CLIP_SECONDS", 2)
    folder = tmp_path / "不同频率"
    folder.mkdir()
    frequencies = (360, 520, 680)
    for hz in frequencies:
        (folder / f"{hz}.wav").write_bytes(recording(6, freq=hz))
    seen = {n: [] for n in frequencies}
    active = set()
    sizes = []

    async def fake(wav, ws, key, mode, clip, offset, duration, **opts):
        with wave.open(io.BytesIO(wav), "rb") as file:
            signal = np.frombuffer(file.readframes(file.getnframes()), dtype="<i2")
            hz = round(np.abs(np.fft.rfft(signal)).argmax() * file.getframerate() / len(signal))
        assert hz in seen and hz not in active
        active.add(hz)
        sizes.append(len(active))
        assert opts["model"] == qwen.MODEL_V4
        assert opts["context_text"] == (seen[hz][-1] if seen[hz] else None)
        assert len(seen[hz]) == clip - 1
        await asyncio.sleep(hz / 6200)
        text = f"合成声音{hz}的第{clip}片。"
        seen[hz].append(text)
        active.remove(hz)
        return dict(
            usage={"duration": 2},
            text=text,
            turns=[
                dict(
                    start_ms=offset, end_ms=offset + 500, text=text, timing="sentence", speaker="", clip=clip
                ),
            ],
        )

    monkeypatch.setattr(qwen, "recognize", fake)
    with session(audio) as c:
        pv = c.post(
            ASR + "folder-preview",
            json=dict(
                project="甲",
                folder="01_访谈转录",
                source_dir=str(folder),
                engine="qwen4",
                workspace="ws-1",
                mode="both",
                carry_context=True,
            ),
        ).json()
        # The energy-based cutter can choose shorter pieces near a pause.
        assert pv["total_requests"] >= 9
        for invalid in (0, True, 4, 1.5):
            assert "task_id" not in begin(c, pv, invalid)
        task = begin(c, pv, 3)
        outcome = settle(c, task["task_id"])
        assert outcome["status"] == "done" and max(sizes) == 3
        assert min(map(len, seen.values())) >= 3
        assert sum(map(len, seen.values())) == pv["total_requests"]
        rows = ledger.load_entries(audio.engine.config.primary_dir / "甲")
        assert len(rows) == 3 and sum(r["requests_sent"] for r in rows) == pv["total_requests"]
        assert all(r["usage"]["duration"] == 2 * r["requests_sent"] for r in rows)


def test_temporary_resource_pressure_throttle_and_recovery(monkeypatch):
    now = [10.0]
    high = [False]
    memory = [False]
    monkeypatch.setattr(resources.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(resources.Capacity, "_under_load", lambda self, t: high[0])
    monkeypatch.setattr(resources, "memory_pressure", lambda: memory[0])
    cap = resources.Capacity(None, 3)
    high[0] = True
    assert cap.current() == 3
    now[0] += 6
    assert cap.current() == 1 and "繁忙" in cap.reason
    high[0] = False
    assert cap.current() == 3
    memory[0] = True
    assert cap.current() == 1 and "内存" in cap.reason
    memory[0] = False
    now[0] += 9
    assert cap.current() == 1
    now[0] += 7
    assert cap.current() == 3 and not cap.reason
