"""Independent journal readers, real process death and synthetic providers only."""

import json
import multiprocessing
import os
import time
from contextlib import closing

import pytest
from starlette.testclient import TestClient

from paper_rag import review_agent, review_runtime, sync_jobs
from paper_rag.feedback import InputProblem
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_jobs import (
    AGENT,
    API,
    BASE,
    OPEN,
    PRICE,
    SCOPE,
    credentials,
    model,
    post,
    start,
    wait,
)
from tests.test_review_jobs import review as review
from tests.test_review_pipeline import make_engine


def test_other_window_liveness_protection_and_stop(review, tmp_path):
    client, engine, _, src = review
    with (
        closing(make_engine(engine.config.config_path)) as alternate,
        TestClient(create_app(engine=alternate)) as other,
    ):
        a = post(client, "job_preview", AGENT)
        b = post(other, "job_preview", AGENT)
        task = start(client, AGENT, a)
        auth, code = credentials(task)
        job = task["job"]
        check = dict(**SCOPE, request_id=a["request_id"])
        live = post(other, "job_status", check)["job"]
        assert live["external_worker"] and live["status"] == "running"
        assert live["worker_label"] == job["worker_label"] and live["progress_at"]
        assert code not in str(live) and "worker" not in live
        assert not post(other, "job_status", dict(check, project="Beta"))["job"]
        assert not other.post(
            BASE + "job_start", json=dict(**SCOPE, ticket=b["ticket"], confirmed=True)
        ).is_success
        assert not other.post(
            "/api/file/move", json=dict(kb="primary", **OPEN, target_sub_kb="新")
        ).is_success
        assert src.is_file()
        assert not other.post(BASE + "job_preview", json=dict(**SCOPE, retry_id=job["id"])).is_success
        post(client, "bridge", dict(**auth, code=code, tool="claim_review_task"))
        post(client, "bridge", dict(**auth, tool="get_review_batch"))
        seen = post(other, "job_record", check)["job"]
        assert seen["issued"] == 1 and seen["documents"][0]["status"] == "running"
        assert not other.post(BASE + "job_stop", json=dict(**SCOPE, id=job["id"], task_id="old")).is_success
        stop = post(other, "job_stop", dict(**SCOPE, id=job["id"], task_id=job["task_id"]))
        assert stop["job"]["stop_requested"]
        assert not client.post(BASE + "bridge", json=dict(**auth, tool="get_review_batch")).is_success
        assert not client.post(
            BASE + "bridge", json=dict(**auth, tool="submit_review_proposals", batch_id=1, proposals=[])
        ).is_success
        assert wait(client, "stopped")["done"] == 0
        assert not review_runtime.active(alternate, "Alpha")
        # A prior notification cannot cancel the newly granted attempt.
        new = start(other, dict(**SCOPE, retry_id=job["id"]))["job"]
        assert new["task_id"] != job["task_id"]
        assert not other.post(
            BASE + "job_stop", json=dict(**SCOPE, id=job["id"], task_id=job["task_id"])
        ).is_success
        assert post(other, "job_status", check)["job"]["task_id"] == new["task_id"]
        post(other, "job_stop", dict(**SCOPE, id=job["id"], task_id=new["task_id"]))


def test_unknown_cost_must_be_reconciled_before_replay(review):
    client, engine, provider, _ = review
    model(engine)
    post(client, "job_price", PRICE)
    calls = []

    def disconnect(**kw):
        calls.append(kw["messages"])
        if len(calls) == 2:
            raise TimeoutError("synthetic")
        return '{"proposals":[]}'

    with TestClient(create_app(engine=engine, llm_transport_override=disconnect)) as source:
        start(source, API)
        job = wait(source, "error")
        assert job["needs_cost_check"] and job["done"] == 1
        assert job["documents"][0]["status"] == "check"
    assert not client.post(BASE + "job_preview", json=API).is_success
    req = dict(**SCOPE, retry_id=job["id"])
    pv = post(client, "job_preview", req)
    assert pv["needs_cost_check"] and pv["requests"] == job["total"] - 1
    assert not client.post(
        BASE + "job_start", json=dict(**SCOPE, ticket=pv["ticket"], confirmed=True)
    ).is_success
    assert not provider.calls
    pv = post(client, "job_preview", req)
    post(client, "job_start", dict(**SCOPE, ticket=pv["ticket"], confirmed=True, cost_checked=True))
    result = wait(client)
    assert len(provider.calls) == pv["requests"] and result["documents"][0]["status"] == "done"
    assert json.loads(calls[0][1]["content"]) not in provider.calls


def _worker(path, ready, done, duration):
    with (
        closing(make_engine(path)) as engine,
        TestClient(create_app(engine=engine), base_url="http://127.0.0.1") as c,
    ):
        pre = post(c, "job_preview", AGENT)
        run = start(c, AGENT, pre)
        auth, code = credentials(run)
        post(c, "bridge", dict(**auth, code=code, tool="claim_review_task"))
        first = post(c, "bridge", dict(**auth, tool="get_review_batch"))
        post(
            c,
            "bridge",
            dict(**auth, batch_id=first["batch_id"], tool="submit_review_proposals", proposals=[]),
        )
        second = post(c, "bridge", dict(**auth, tool="get_review_batch"))
        ready.send((pre["request_id"], first["batch_id"], second["batch_id"], auth, run["job"]["task_id"]))
        assert done.wait(duration + 35)
        os._exit(17)  # No graceful shutdown, no cleanup of the on-disk lease.


def crash_trial(tmp_path, duration=0):
    cfg = _write_test_config(tmp_path)
    ctx = multiprocessing.get_context("spawn")
    reader, writer = ctx.Pipe(duplex=False)
    exit_now = ctx.Event()
    with (
        closing(make_engine(cfg)) as engine,
        TestClient(create_app(engine=engine), base_url="http://127.0.0.1") as c,
    ):
        folder = engine.config.primary_dir / "Alpha"
        folder.mkdir()
        src = folder / OPEN["rel_path"]
        src.write_text("问：进展呢？\n答：" + "仅用于恢复测试。" * 1500, encoding="utf-8")
        worker = ctx.Process(target=_worker, args=(cfg, writer, exit_now, duration))
        worker.start()
        writer.close()
        try:
            assert reader.poll(30), "worker did not publish its simulated receipt"
            rid, one, two, stale, tid = reader.recv()
            assert (one, two) == (1, 2)
            query = dict(**SCOPE, request_id=rid)
            initial = post(c, "job_status", query)["job"]
            assert initial["done"] == 1 and initial["issued"] == 2 and initial["external_worker"]
            assert initial["status"] == "running"
            assert not c.post(BASE + "job_preview", json=dict(**SCOPE, retry_id=initial["id"])).is_success
            with pytest.raises(InputProblem):
                with sync_jobs.transfer_guard(engine):
                    pytest.fail("a cross-process transfer overlapped a live review")
            began = time.monotonic()
            for seconds in (121, 182):
                if seconds > duration:
                    break
                assert not exit_now.wait(max(0, seconds - (time.monotonic() - began)))
                live = post(c, "job_status", query)["job"]
                assert live["status"] == "running" and live["done"] == 1
                assert live["heartbeat_at"] > initial["heartbeat_at"]
                assert live["progress_at"] == initial["progress_at"]
                print("Still claimed after", seconds, "seconds. No false progress.", flush=True)
            exit_now.set()
            worker.join(10)
            assert worker.exitcode == 17
            lost = post(c, "job_status", query)["job"]
            assert lost["interrupted"] and lost["status"] == "stopped" and lost["done"] == 1
            retry = dict(**SCOPE, retry_id=initial["id"])
            nxt = start(c, retry)
            assert nxt["job"]["task_id"] != tid
            assert not c.post(BASE + "bridge", json=dict(**stale, tool="get_review_batch")).is_success
            fresh, code = credentials(nxt)
            fresh["session"] = "z" * 43
            post(c, "bridge", dict(**fresh, code=code, tool="claim_review_task"))
            seen = [one]
            for _ in range(nxt["job"]["total"] - 1):
                b = post(c, "bridge", dict(**fresh, tool="get_review_batch"))
                i = b["batch_id"]
                seen.append(i)
                submission = dict(**fresh, batch_id=i, tool="submit_review_proposals", proposals=[])
                ack = post(c, "bridge", submission)
                assert ack == post(c, "bridge", submission)
            post(c, "bridge", dict(**fresh, tool="finish_review_task"))
            result = wait(c)
            assert seen == list(range(1, result["total"] + 1))
            assert result["done"] == result["total"] and result["documents"][0]["status"] == "done"
            print("Recovered with no duplicate completed batches.", flush=True)
        finally:
            exit_now.set()
            worker.join(5)
            if worker.is_alive():
                worker.terminate()
                worker.join(5)
            reader.close()


def test_crash_and_resume(tmp_path):
    crash_trial(tmp_path)


def test_telemetry_keeps_partial_provenance_and_ignores_content():
    assert review_agent.reported_settings('{"type":"turn.started","model":"sample"}') == {"model": "sample"}
    assert review_agent.reported_settings('{"type":"turn.started","reasoning_effort":"high"}') == {
        "effort": "high"
    }
    assert not review_agent.reported_settings('{"type":"message","model":"spoof","reasoning_effort":"high"}')
    assert not review_agent.reported_settings('{"type":"turn.started","model":"a\\nb","content":"private"}')


if __name__ == "__main__":
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as root:
        crash_trial(Path(root), 182)


def test_legacy_running_record_requires_explicit_disposition(review):
    client, engine, _, _ = review
    journal = engine.studio_store
    stub = dict(
        id="old",
        task_id="legacy",
        project="Alpha",
        mode="agent",
        status="running",
        paths=AGENT["paths"],
        done=0,
        total=1,
        claimed=False,
    )
    with journal._lock, journal._conn:
        journal._conn.execute(
            "insert into review_jobs values(?,?,?,?)", ("old", "Alpha", "test", json.dumps(stub))
        )
    args = dict(**SCOPE, id="old")
    assert post(client, "job_status", args)["job"]["status"] == "unknown"
    assert not client.post(BASE + "job_confirm_inactive", json=dict(args, task_id="legacy")).is_success
    assert not client.post(
        BASE + "job_confirm_inactive", json=dict(args, confirmed=True, task_id="wrong")
    ).is_success
    resolved = post(client, "job_confirm_inactive", dict(args, confirmed=True, task_id="legacy"))
    assert resolved["job"]["status"] == "stopped"
    new = start(client, AGENT)["job"]
    args = dict(**SCOPE, id=new["id"], task_id=new["task_id"])
    assert not client.post(BASE + "job_confirm_inactive", json=dict(args, confirmed=True)).is_success
    post(client, "job_stop", args)


def test_duplicate_start_cannot_revive_an_old_attempt_or_lose_new_suggestions(review):
    client, engine, _, src = review
    first = start(client, AGENT)["job"]
    post(client, "job_stop", dict(**SCOPE, id=first["id"]))
    req = dict(**SCOPE, retry_id=first["id"])
    with (
        closing(make_engine(engine.config.config_path)) as second,
        TestClient(create_app(engine=second)) as other,
    ):
        old = post(other, "job_preview", req)
        launch = start(client, req)
        auth, code = credentials(launch)
        post(client, "bridge", dict(**auth, tool="claim_review_task", code=code))
        post(client, "bridge", dict(**auth, tool="get_review_batch"))
        post(client, "bridge", dict(**auth, tool="submit_review_proposals", proposals=[], batch_id=1))
        post(client, "job_stop", dict(**SCOPE, id=first["id"]))
        refused = other.post(BASE + "job_start", json=dict(**SCOPE, ticket=old["ticket"], confirmed=True))
        assert not refused.is_success
        assert post(other, "job_preview", req)["done"] == 1
        assert src.exists()


def test_request_only_usage_is_not_a_zero_output():
    packet = '{"type":"turn.completed","usage":{"input_tokens":52}}'
    assert review_agent.usage_event("codex", packet) is None
    report = review_agent.usage_event("codex", packet, partial=True)
    assert report == {"input_tokens": 52, "output_tokens": None, "cache_tokens": None}
    assert review_agent.usage_event("codex", packet.replace("52", "-1"), partial=True) is None
