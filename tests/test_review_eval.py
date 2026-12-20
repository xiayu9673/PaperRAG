"""Independent scoring and Studio isolation. Synthetic text and injected transports only."""

from __future__ import annotations

import json
import time
from pathlib import Path
from threading import Event

import pytest
from starlette.testclient import TestClient

from paper_rag import backup
from paper_rag.config import set_llm_config
from paper_rag.feedback import InputProblem
from paper_rag.review_eval import evaluate, replay, snapshot, transport
from paper_rag.review_eval.align import encode
from paper_rag.review_eval.judge import packets, select
from paper_rag.review_eval.metrics import template
from paper_rag.review_eval.offline import bundle, parse_reference, restore
from paper_rag.review_eval.report import build
from paper_rag.web_server import create_app
from tests.test_review_pipeline import _write_test_config, make_engine, post


def freeze(*pairs):
    return snapshot(
        project="P",
        doc="d",
        version="v",
        segments=[{"id": str(i), "original": a, "candidate": b} for i, (a, b) in enumerate(pairs)],
    )


def mark(a, original, *answers, action="correct"):
    return {
        "start": a,
        "end": a + len(original),
        "original": original,
        "accepted": list(answers),
        "action": action,
    }


def test_two_different_issues_in_one_turn_and_independent_votes():
    snap = freeze(("俺从新桥村回到新乔村。", "我从新桥村回到新乔村。"), ("那还用我去吗", "那还用我去吗？"))
    rows = template(snap)
    rows[0].update(reviewed=True, marks=[mark(2, "新桥村", "新乔村"), mark(0, "俺", action="keep")])
    rows[1].update(reviewed=True, marks=[mark(5, "吗", "嘛")])
    record = build(snap, rows)
    s = record["metrics"]["body"]
    assert s["correction"]["fn"] == 2 and s["touched"] == 1 and s["correction"]["fp"] == 2
    result = replay(record)
    assert len(result["points"]) == 4
    sites = {(p["segment_id"], p["start"], p["original"], p["candidate"]) for p in result["points"]}
    assert sites == {
        ("0", 0, "俺", "我"),
        ("0", 2, "新桥村", "新桥村"),
        ("1", 5, "吗", "吗"),
        ("1", 6, "", "？"),
    }
    blank = build(snap)
    assert blank["metrics"] is None
    batch = packets(snap, ["0", "1"])[0]
    issues = [
        {"kind": "M", "field": "body", "original": word, "candidate": word, "reason": "请核对读音。"}
        for word in ("新桥村", "吗")
    ]
    items = [{"id": r["visible"]["id"], "issues": [p]} for r, p in zip(batch.rows, issues)]
    points = batch.parse(encode({"segments": items}))
    votes = [
        {"type": "batch", "stage": k, "completed": batch.completed(), "points": v}
        for k, v in (("primary", points), ("secondary", []))
    ]
    result = replay(blank, votes)
    assert result["summary"]["conflicts"] == 4
    assert {p["start"] for p in result["points"] if "M" in p["labels"]} == {2, 5}
    assert result["metrics"] is None
    assert restore(bundle(blank, votes)) == result
    assert select(blank, votes, "targeted") == ["0", "1"]


def test_position_not_label_duplicate_candidates_unreviewed_optional_and_empty():
    snap = freeze(("🙂青何村，青何村", "🙂青河村，青何村"), ("语气", "语气。"), ("嗯", ""), ("未核", "乱改"))
    rows = template(snap)
    rows[0].update(reviewed=True, marks=[mark(5, "青何村", "青河村", "清河村")])
    rows[1].update(reviewed=True, marks=[mark(2, "", "。", action="allow")])
    rows[2].update(reviewed=True, marks=[mark(0, "嗯", "")])
    result, p = evaluate(snap, rows)
    s = result["body"]
    assert s["reviewed"] == 3 and s["correction"]["tp"] == 1 and s["correction"]["fp"] == 1
    assert {(i["kind"], i["start"]) for i in p} == {("M", 5), ("O", 2)}
    first = {
        "segment_id": "0",
        "type": "entity",
        "start": 5,
        "end": 8,
        "target": "corrected",
        "original": "青何村",
    }
    edits = [dict(first, suggestion=x) for x in ("青河村", "青荷村", "青河村")]
    s = evaluate(snap, rows, proposals=edits)[0]["body"]
    assert s["multiple"] == 1 and s["unambiguous"] == 0
    assert s["correction"]["tp"] == 1 and s["correction"]["fp"] == 1 and s["detection"]["fp"] == 0
    s = evaluate(snap, rows, proposals=[edits[1]])[0]["body"]
    assert s["correction"]["tp"] == 0 and s["detection"]["tp"] == 1
    for change in (
        {"project": "other"},
        {"version": "old"},
        {"text": "bad"},
        {"marks": [mark(2, "青何村", "新")]},
    ):
        with pytest.raises(InputProblem):
            evaluate(snap, [dict(rows[0], **change)])
    with pytest.raises(InputProblem):
        evaluate(snap, [rows[0], rows[0]])


def test_blinded_protocol_rejects_entire_batch_and_maps_split_offsets():
    snap = freeze(("嗯嗯", "嗯嗯"), ("最后吗", "最后吗？"))
    packet = packets(snap, ["0", "1"])[0]
    a, b = [{"id": r["visible"]["id"], "issues": []} for r in packet.rows]
    m = {"kind": "M", "field": "body", "original": "嗯", "candidate": "嗯", "reason": "疑似听错"}
    valid = dict(m, start=1, c_start=1)
    q = {"kind": "P", "field": "body", "original": "", "candidate": "？", "start": 3, "reason": "升调存疑"}
    for invalid in (
        [a],
        [a, a],
        [a, b, b],
        [a, dict(b, id="other")],
        [dict(a, issues=[m]), b],
        [dict(a, issues=[dict(valid, c_start=0)]), b],
        [a, dict(b, issues=[dict(q, start=2)])],
        [a, dict(b, issues=[q, q])],
        [dict(a, approved=True), b],
        [a, dict(b, issues=[dict(q, kind="Z")])],
    ):
        with pytest.raises(InputProblem):
            packet.parse(encode({"segments": invalid}))
    ok = packet.parse(encode({"segments": [dict(a, issues=[valid]), dict(b, issues=[q])]}))
    assert ok[0]["start"] == 1 and ok[1]["c_start"] == 3
    long = "🙃" * 4800 + "青何村"
    pieces = packets(freeze((long, long)), ["0"])
    assert len(pieces) > 1 and [i for b in pieces for i in b.completed()] == ["0"]
    part = pieces[-1]
    result = part.parse(
        encode(
            {
                "segments": [
                    {
                        "id": r["visible"]["id"],
                        "issues": [dict(m, original="青何村", candidate="青何村")] if r["last"] else [],
                    }
                    for r in part.rows
                ]
            }
        )
    )
    assert result[0]["start"] == 4800


class Model:
    def __init__(self):
        self.calls = []
        self.bad = 0
        self.gate = Event()
        self.gate.set()

    def __call__(self, **options):
        content = json.loads(options["messages"][-1]["content"])
        self.calls.append(content)
        assert self.gate.wait(4)
        items = [{"id": r["id"], "issues": []} for r in content["segments"]]
        if "青何村" in content["segments"][0]["original"]:
            items[0]["issues"] = [
                {
                    "kind": "M",
                    "field": "body",
                    "original": "青何村",
                    "candidate": "青何村",
                    "reason": "地名读音待核",
                }
            ]
        return encode({"segments": items[:-1] if self.bad == len(self.calls) else items})


@pytest.fixture
def studio(tmp_path):
    config = _write_test_config(tmp_path)
    price = {"provider": "openai_compatible", "model": "test-primary", "base_url": "https://example.test/v1"}
    set_llm_config(config, **price, api_key="secret-never-record")
    engine = make_engine(config)
    model = Model()
    for project in ("Alpha", "Beta"):
        folder = engine.config.primary_dir / project
        folder.mkdir()
        transcript = folder / "甲.txt"
        transcript.write_text("受访者：青何村。那还用我去吗\n" + "提问人：嗯。\n" * 21, encoding="utf-8")
    try:
        with TestClient(create_app(engine=engine, llm_transport_override=model)) as client:
            client.headers["X-PaperRAG-Library"] = backup.workspace(engine.config)
            scope = {"project": "Alpha", "rel_path": "甲.txt"}
            scope.update(version=post(client, "open", scope)["version"])
            post(client, "job_price", dict(**price, input=1.5, output=8, currency="CNY"))
            yield client, engine, model, scope
    finally:
        model.gate.set()
        engine.close()


def api(session, action, body, fail=False, **kwargs):
    request = session.post("/api/review-eval/" + action, json={**body, **kwargs})
    if fail:
        assert request.status_code in (400, 409), request.text[:120]
        return
    assert request.is_success, request.text[:240]
    assert request.headers["Cache-Control"] == "no-store"
    return request.json()


def wait(client, scope):
    for _ in range(200):
        result = api(client, "get", scope)
        if not result["running"]:
            return result
        time.sleep(0.02)
    pytest.fail("评审未结束")


def test_scope_versions_approval_and_decision_are_separate(studio):
    client, _engine, model, scope = studio
    before = post(client, "open", scope)
    gold = parse_reference(api(client, "template", scope)["jsonl"])
    gold[0].update(reviewed=True, marks=[mark(0, "青何村", "青河村")])
    result = api(client, "create", scope, reference=encode(gold[0]))
    point = result["points"][0]
    assert result["metrics"]["body"]["correction"]["fn"] == 1
    body = dict(scope, run_id=result["run_id"])
    assert len(api(client, "list", scope)["runs"]) == 1
    api(client, "get", body, project="Beta", fail=True)
    beta = post(client, "open", dict(scope, project="Beta"))
    api(client, "get", body, project="Beta", version=beta["version"], fail=True)
    api(client, "export", body, fail=True)
    api(client, "decision", body, point_id="bad", choice="listen", fail=True)
    for choice in ("listen", "keep", "clear"):
        reply = api(client, "decision", body, point_id=point["id"], choice=choice, note="仅用于研究")
    assert len(reply["points"][0]["decisions"]) == 3
    export = api(client, "export", body, confirmed=True)
    assert restore(export)["points"] == reply["points"]
    assert post(client, "open", scope)["proposals"] == before["proposals"] == []
    post(
        client,
        "propose",
        dict(scope, type="entity", segment_id="S000001", original="青何村", suggestion="青河村"),
    )
    assert api(client, "get", body)["stale"]
    api(client, "decision", body, choice="listen", point_id=point["id"], fail=True)
    api(client, "preview", body, mode="primary", client="api", fail=True)
    latest = api(client, "create", scope)
    assert latest["snapshot"]["segments"][0]["candidate"] == before["segments"][0]["original"]
    assert not model.calls
    client.headers.pop("X-PaperRAG-Library")
    api(client, "get", body, fail=True)
    client.headers["X-PaperRAG-Library"] = "other"
    api(client, "get", body, fail=True)


def test_authorize_once_failure_retry_and_blind_secondary(studio, monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "synthetic"))
    client, _engine, model, scope = studio
    gold = parse_reference(api(client, "template", scope)["jsonl"])
    gold[0].update(reviewed=True, marks=[mark(0, "青何村", "独立参照不能发")])
    result = api(client, "create", scope, reference=encode(gold[0]), context={"S000001": "逐段授权笔记"})
    body = dict(scope, run_id=result["run_id"], mode="primary", client="api")
    api(client, "preview", body, mode="targeted", fail=True)
    first = api(client, "preview", body)
    assert first["context_ids"] == []
    api(client, "start", body, ticket=first["ticket"], confirmed=True, share_context=True, fail=True)
    preview = api(client, "preview", body)
    assert not model.calls and preview["segments"] == 22 and preview["remaining"] == 3
    model.bad = 2
    api(client, "start", body, ticket=preview["ticket"], fail=True)
    api(client, "start", body, ticket=preview["ticket"], confirmed=True)
    partial = wait(client, body)
    assert partial["coverage"] == {"primary": 10} and partial["attempts"][-1]["status"] == "error"
    assert len(model.calls) == 2
    api(client, "start", body, ticket=preview["ticket"], confirmed=True, fail=True)
    preview = api(client, "preview", body)
    assert preview["done"] == 1 and preview["segments"] == 12
    api(client, "start", body, ticket=preview["ticket"], confirmed=True)
    reviewed = wait(client, body)
    assert reviewed["coverage"] == {"primary": 22}
    assert model.calls[1] == model.calls[2] and len(model.calls) == 4
    assert not any(
        x in encode(model.calls)
        for x in ("独立参照不能发", "Alpha", "甲.txt", "S0000", "地名读音待核", "逐段授权笔记")
    )
    api(client, "preview", body, fail=True)
    api(client, "preview", body, mode="full", fail=True)
    monkeypatch.setattr(transport.review_agent, "_cli", lambda _: "/synthetic")

    async def silent(client, packet, unused):
        content = encode(packet.messages())
        assert "独立参照不能发" not in content and "地名读音待核" not in content
        assert content.count("逐段授权笔记") == 1
        return encode({"segments": [{"id": r["visible"]["id"], "issues": []} for r in packet.rows]}), {}

    monkeypatch.setattr(transport, "deliver", silent)
    second = dict(body, mode="targeted", client="claude", share_context=True)
    grant = api(client, "preview", second)
    assert grant["segments"] == 4 and grant["context_ids"] == ["S000001"]
    api(client, "start", second, ticket=grant["ticket"], confirmed=True)
    out = wait(client, body)
    assert out["coverage"]["secondary"] == 4
    assert out["points"][0]["silent"] == ["secondary"] and out["points"][0]["disagreement"]
    assert out["metrics"] == result["metrics"]
    exported = api(client, "export", body, confirmed=True)
    assert "secret-never-record" not in encode(exported)
    assert restore(exported)["points"] == out["points"]
    assert not post(client, "open", scope)["proposals"]


def test_revocation_stops_new_requests_and_discards_inflight(studio):
    client, _engine, model, scope = studio
    body = dict(scope, run_id=api(client, "create", scope)["run_id"], mode="primary", client="api")
    model.gate.clear()
    preview = api(client, "preview", body)
    api(client, "start", body, ticket=preview["ticket"], confirmed=True)
    for _ in range(100):
        if model.calls:
            break
        time.sleep(0.01)
    assert model.calls
    api(client, "stop", body)
    model.gate.set()
    result = wait(client, body)
    assert len(model.calls) == 1 and not result["coverage"]
    assert result["attempts"][-1]["status"] == "stopped"
    grant = api(client, "preview", body)
    post(
        client,
        "propose",
        dict(scope, type="entity", segment_id="S000001", original="青何村", suggestion="青河村"),
    )
    api(client, "start", body, ticket=grant["ticket"], confirmed=True, fail=True)
    assert len(model.calls) == 1


def test_rival_pending_approval_and_published_editions(studio):
    from paper_rag.review_core import ReviewCore

    client, engine, model, scope = studio
    core = ReviewCore(engine)
    proposals = [
        {
            "segment_id": "S000001",
            "type": "entity",
            "original": "青何村",
            "suggestion": name,
            "target": "corrected",
        }
        for name in ["清河村", "青河村"]
    ]
    core.add_proposals(scope["project"], scope["rel_path"], scope["version"], proposals, "api")
    rows = parse_reference(api(client, "template", scope)["jsonl"])
    rows[0].update(
        reviewed=True, marks=[dict(mark(0, "青何村", "青河村", "清河村"), kind="entity", known=False)]
    )
    reference = encode(rows[0])
    proposals = post(client, "open", scope)["proposals"]
    assert len(proposals) == 2
    for p in proposals:
        alone = api(client, "create", scope, edition="candidate", proposal_id=p["id"], reference=reference)
        assert alone["snapshot"]["segments"][0]["candidate"].startswith(p["suggestion"])
        assert alone["metrics"]["body"]["correction"]["tp"] == 1
        queue = alone["queue"]["api"]["body"]
        assert (queue["detection"]["tp"], queue["detection"]["fp"]) == (1, 0)
        assert queue["multiple"] == 1 and queue["unknown_hits"] == 0 and queue["unambiguous"] == 0
    assert post(client, "open", scope)["pending"] == 2
    post(client, "decide", dict(scope, id=proposals[0]["id"], status="approved", suggestion="青荷村"))
    pub = post(client, "confirm", scope)["published_id"]
    live = api(client, "create", scope, edition="published", publication=pub, reference=reference)
    assert live["metrics"]["body"]["correction"]["tp"] == 0
    assert live["queue"]["api"]["body"]["correction"]["tp"] == 1
    assert live["snapshot"]["segments"][0]["candidate"].startswith("青荷村")
    assert live["snapshot"]["proposals"][0]["history"][0]["suggestion"] == "清河村"
    assert live["snapshot"]["proposals"][0]["history"][1]["suggestion"] == "青荷村"
    post(client, "unconfirm", scope)
    assert api(client, "get", scope, run_id=live["run_id"])["stale"]
    api(client, "create", scope, edition="published", publication=pub, fail=True)
    api(client, "create", scope, edition="candidate", proposal_id=proposals[0]["id"], fail=True)
    api(client, "create", scope, reference=encode(dict(rows[0], revision="another-library")), fail=True)
    assert not model.calls


def test_roles_time_insertion_readable_and_overlap_are_independent(studio):
    client, _engine, _model, scope = studio
    first = post(client, "open", scope)["segments"][0]
    post(
        client,
        "propose",
        dict(scope, type="speaker", segment_id=first["id"], original=first["speaker"], suggestion="提问人"),
    )
    p = post(client, "open", scope)["proposals"][0]
    post(client, "decide", dict(scope, id=p["id"], status="approved"))
    speaker = parse_reference(api(client, "template", scope)["jsonl"])[1]
    speaker.update(reviewed=True, marks=[mark(0, first["speaker"], action="keep")])
    result = api(client, "create", scope, reference=encode(speaker))
    assert "body" not in result["metrics"] and result["metrics"]["speaker"]["touched"] == 1
    assert result["points"][0]["high"] and not result["points"][0]["disagreement"]
    assert result["snapshot"]["segments"][0]["time"] == ""
    api(client, "create", scope, edition="readable", reference=encode(speaker), fail=True)
    snap = freeze(("那还用我去吗", "那还用我去吗？"))
    gold = template(snap)
    gold[0].update(reviewed=True, marks=[mark(6, "", action="keep")])
    assert build(snap, gold)["metrics"]["body"]["touched"] == 1
    pkt = packets(snap, ["0"])[0]
    item = {"kind": "P", "original": "吗", "candidate": "吗？", "reason": "语气", "field": "body"}

    def ballot(stage, issues):
        raw = encode({"segments": [{"id": pkt.rows[0]["visible"]["id"], "issues": issues}]})
        return {"type": "batch", "stage": stage, "completed": ["0"], "points": pkt.parse(raw)}

    votes = [
        ballot("primary", [item, dict(item, kind="U", original="用我", candidate="用我")]),
        ballot("secondary", [dict(item, kind="U", original="用我去", candidate="用我去")]),
    ]
    result = replay(build(snap), votes)
    assert len(result["points"]) == 3 and result["summary"]["boundaries"] == 2
    assert result["points"][0]["candidate"] == "？" and result["points"][0]["silent"] == ["secondary"]
    assert all(not p["disagreement"] and not p["silent"] for p in result["points"][1:])


def test_offline_reading_copy_does_not_execute_transcript():
    from paper_rag.review_eval.reader import html

    snap = freeze(("<script>alert(1)</script>没去", "去了"))
    doc = html(replay(build(snap)))
    assert "<script>" not in doc and "&lt;script&gt;" in doc and "default-src 'none'" in doc


def test_restart_keeps_verified_batches_but_not_grants(studio):
    client, engine, model, scope = studio
    model.bad = 2
    b = dict(scope, run_id=api(client, "create", scope)["run_id"], mode="primary", client="api")
    ticket = api(client, "preview", b)["ticket"]
    api(client, "start", b, ticket=ticket, confirmed=True)
    assert wait(client, b)["coverage"] == {"primary": 10}
    expired = api(client, "preview", b)["ticket"]
    with TestClient(create_app(engine=engine, llm_transport_override=model)) as fresh:
        fresh.headers["X-PaperRAG-Library"] = backup.workspace(engine.config)
        assert api(fresh, "get", b)["coverage"] == {"primary": 10}
        api(fresh, "start", b, ticket=expired, confirmed=True, fail=True)
        grant = api(fresh, "preview", b)
        assert grant["done"] == 1 and grant["remaining"] == 2 and len(model.calls) == 2
        api(fresh, "start", b, ticket=grant["ticket"], confirmed=True)
        assert wait(fresh, b)["coverage"] == {"primary": 22}
        assert len(model.calls) == 4 and model.calls[1] == model.calls[2]


def test_bad_reference_and_invalid_approval_never_mark_complete():
    snap = freeze(("不对", "不对"))
    values = template(snap)
    values[0].update(reviewed=True, marks=[mark(0, "不", action="keep"), mark(0, "不", "")])
    with pytest.raises(InputProblem):
        build(snap, values)
    with pytest.raises(InputProblem):
        build(snap, context={"another": "超范围"})
    with pytest.raises(InputProblem):
        restore(
            bundle(
                build(snap), [{"type": "batch", "stage": "primary", "completed": ["0", "0"], "points": []}]
            )
        )
    with pytest.raises(InputProblem):
        restore(bundle(build(snap), [{"type": "decision", "choice": "keep", "point_id": "missing"}]))
    with pytest.raises(InputProblem):
        snapshot(
            project="p",
            doc="d",
            version="v",
            segments=[
                {"id": "0", "original": "不对", "candidate": "不对", "patches": {"body": [[0, 1, "没"]]}}
            ],
        )


def test_cli_clients_only_accept_text_and_reported_counters():
    coder = transport.Client("codex", "synthetic", "CLI", "codex")
    claude = transport.Client("claude", "synthetic", "CLI", "claude")
    for client in (coder, claude):
        args = transport._command(client)
        assert "--no-subagents" in args or "--strict-mcp-config" in args
        assert "read-only" in args or args[args.index("--tools") + 1] == ""
    lines = [
        {"type": "item.completed", "item": {"type": "agent_message", "text": "{}"}},
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 12, "output_tokens": 4, "cached_input_tokens": 1},
        },
    ]
    assert transport._answer(coder, "\n".join(map(encode, lines)))[1]["usage"]["cache_tokens"] == 1
    lines[0]["item"]["type"] = "command_execution"
    with pytest.raises(InputProblem):
        transport._answer(coder, "\n".join(map(encode, lines)))
    reply = {
        "type": "result",
        "modelUsage": {"synthetic": {}},
        "result": "{}",
        "usage": {"input_tokens": 1, "output_tokens": 4},
    }
    assert transport._answer(claude, encode(reply))[1]["reported"] == "synthetic"
    with pytest.raises(InputProblem):
        transport._answer(claude, encode(dict(reply, modelUsage={"substitute": {}})))


def test_antigravity_fails_closed_and_checks_model_usage(monkeypatch, tmp_path):
    exe = tmp_path / "agy"
    exe.write_bytes(b"placeholder")
    monkeypatch.setattr(transport, "_agy_executable", lambda: str(exe))
    client = transport.resolve(None, "antigravity", None)
    assert client.model == "gemini-4-neon-xhigh"
    cmd = transport._command(client)
    assert "--no-server" in cmd and "--sandbox" in cmd and "--disable-slash-commands" in cmd
    assert cmd[cmd.index("--input-format") + 1] == cmd[cmd.index("--output-format") + 1] == "stream-json"
    policy = json.loads(cmd[cmd.index("--settings") + 1])
    assert not policy["allowNonWorkspaceAccess"]
    for k in ("mcp", "read_file", "write_file", "read_url", "command", "unsandboxed"):
        assert k + "(*)" in policy["permissions"]["deny"]
    event = {"event": "step_update", "step_update": {"state": "DONE", "step_type": "user_input"}}
    result = {
        "status": "SUCCESS",
        "num_turns": 1,
        "response": "{}",
        "usage": {"input_tokens": 14, "output_tokens": 5, "cache_read_tokens": 2},
    }

    def answer(**updates):
        return encode({"event": "result", "result": {**result, **updates}})

    response, meta = transport._answer(client, encode(event) + "\n" + answer())
    assert response == "{}" and meta["reported"] is None
    # Observed agy 1.6.1 text-only stream. Deltas are not the authoritative final answer.
    stream = [encode({"event": "init"}), encode(event)]
    for state in ("ACTIVE", "DONE"):
        step = {"step_type": "agent_response", "state": state, "text_delta": "untrusted"}
        stream.append(encode({"event": "step_update", "step_update": step}))
    assert transport._answer(client, "\n".join([*stream, answer()])) == (response, meta)
    assert meta["usage"] == {"input_tokens": 14, "output_tokens": 5, "cache_tokens": 2}
    tool = encode({"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "read_file"}})
    for bad in (
        tool + "\n" + answer(),
        encode({"event": "step_update", "step_update": dict(step, tool_name="read_file")}) + "\n" + answer(),
        answer() + "\n" + answer(),
        answer(status="ERROR"),
        answer(error="failed"),
        answer(num_turns=2),
        answer(model="unapproved"),
        encode(event),
        encode({"event": "tool_call"}) + "\n" + answer(),
    ):
        with pytest.raises(InputProblem):
            transport._answer(client, bad)
    with pytest.raises(InputProblem):
        transport.resolve(None, "antigravity", "--model=bad")
    with pytest.raises(InputProblem):
        transport.resolve(None, "antigravity", "other-service")
    monkeypatch.setattr(transport, "_agy_executable", lambda: None)
    with pytest.raises(InputProblem):
        transport.resolve(None, "antigravity", None)


def test_antigravity_direct_text_only_and_revocable(studio, monkeypatch, tmp_path):
    import asyncio

    c, _engine, model, scope = studio
    exe = tmp_path / "agy"
    exe.write_text("stub")
    monkeypatch.setattr(transport, "_agy_executable", lambda: str(exe))
    received = []
    wait_signal = Event()
    cleanup = Event()

    class Fake:
        returncode = None

        async def communicate(self, stdin):
            event = json.loads(stdin)
            assert event["event"] == "user"
            body = json.loads(event["message"]["content"].split("\n\n")[-1])
            received.append(body)
            if len(received) == 2:
                wait_signal.set()
                await asyncio.sleep(30)
            ans = encode({"segments": [{"id": v["id"], "issues": []} for v in body["segments"]]})
            self.returncode = 0
            return encode(
                {"event": "result", "result": {"status": "SUCCESS", "num_turns": 1, "response": ans}}
            ).encode(), None

        def kill(self):
            self.returncode = -1

        async def wait(self):
            cleanup.set()

    async def start(*cmd, **options):
        assert cmd[0] == str(exe) and "青何村" not in str(cmd)
        assert options["stdin"] == asyncio.subprocess.PIPE and not any(Path(options["cwd"]).iterdir())
        assert "API_KEY" not in str(options["env"].keys()) and "PAPER_RAG" not in str(options["env"].keys())
        return Fake()

    monkeypatch.setattr(transport.asyncio, "create_subprocess_exec", start)
    body = dict(scope, run_id=api(c, "create", scope)["run_id"], mode="primary", client="antigravity")
    grant = api(c, "preview", body)
    assert grant["recipient"] == "Google Antigravity CLI" and not received
    api(c, "start", body, ticket=grant["ticket"], confirmed=True, model="gemini-4-neon-high", fail=True)
    assert not received
    grant = api(c, "preview", body)
    api(c, "start", body, ticket=grant["ticket"], confirmed=True)
    assert wait_signal.wait(timeout=3)
    api(c, "stop", body)
    assert cleanup.wait(timeout=3)
    partial = wait(c, body)
    assert len(received) == 2 and partial["coverage"] == {"primary": 10}
    assert partial["attempts"][-1]["status"] == "stopped"
    assert not model.calls and not post(c, "open", scope)["proposals"]
