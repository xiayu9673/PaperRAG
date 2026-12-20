"""Real Studio API, generated sources and an isolated analysis MCP client."""

import asyncio
import json
import secrets
import socket
import sys
import threading
import time
import zipfile
from copy import deepcopy

import httpx
import pytest
import uvicorn
from starlette.testclient import TestClient

from paper_rag.config import load_config
from paper_rag.web_server import create_app
from tests.test_backup import archive_path, restore, run
from tests.test_backup import library as library  # noqa: PLC0414
from tests.test_qualitative_comparison import Fieldwork
from tests.test_review_pipeline import approve, post


class Assistant:
    def __init__(self, s):
        self.s = s
        self.session = secrets.token_hex(32)
        self.task = None

    def request(self, tool, **extra):
        payload = {"session": self.session, "tool": tool}
        if self.task and tool != "claim_analysis_task":
            payload.update(task=self.task)
        return self.s.client.post(
            "/api/evidence/analysis-bridge", json={**payload, **extra}
        )

    def tool(self, tool, **args):
        r = self.request(tool, **args)
        assert r.is_success, (tool, r.text[:250])
        return r.json()

    def claim(self):
        return self.tool("claim_analysis_task")["connection_code"]

    def bind(self, preview, **opts):
        self.task = self.s.call(
            "qa/ai/grant",
            ticket=preview["ticket"],
            code=self.claim(),
            confirmed=True,
            **opts,
        )["id"]
        grant = self.tool("claim_analysis_task")
        assert grant["task"] == self.task
        return grant

    def detail(self):
        return self.s.call("qa/ai/detail", task=self.task)

    def decide(self, candidate, decision, **kw):
        return self.s.call(
            "qa/ai/decide",
            task=self.task,
            rev=self.detail()["rev"],
            candidate=candidate,
            decision=decision,
            confirmed=True,
            **kw,
        )


def plan(s, **more):
    return s.call(
        "qa/ai/preview",
        **{"recipient": "模拟助手", "question": "是谁交的材料？", **more},
    )


def example(s):
    first = s.save(
        "甲.txt", "村名是什么", edition="original", memo="绝不发送的手写备注"
    )
    second = s.save("甲.txt", "青何村", edition="original")
    case = s.case("绝密案例", [first, second])
    code = s.create("地名", definition="指称地理单位", example="私人例子")
    s.create("不交给模型的编码")
    return first, second, case, code


def reply(batch, proposals=None):
    rows = [
        {
            "unit": u["unit"],
            "source_revision": u["source_revision"],
            "outcome": "none",
            "proposals": [],
            "reason": "与研究问题无关",
        }
        for u in batch["units"]
    ]
    if proposals:
        rows[0].update(outcome="suggest", proposals=proposals, reason="")
    return {
        "batch": batch["batch"],
        "attempt": batch["attempt"],
        "request_id": "r_" + batch["batch"],
        "codebook_revision": batch["codebook_revision"],
        "units": rows,
        "model": "synthetic",
    }


def test_dedicated_scope_no_auto_accept_and_undo(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    first, second, case, code = example(s)
    a = Assistant(s)
    p = plan(s, items=[second], codes=[code], cases=[case])
    assert p["groups"] == 1 and p["chars"] == 3 and p["context_chars"] == 0
    assert "私人例子" not in str(p)
    assert a.request("get_analysis_batch").status_code == 409
    assert (
        s.request("qa/ai/grant", ticket=p["ticket"], code=a.claim()).status_code == 409
    )
    a.bind(p)
    assert a.request("list_evidence").status_code == 409
    assert a.request("get_analysis_context", unit="U1").status_code == 409
    assert a.request("finish_analysis_task").status_code == 409
    batch = a.tool("get_analysis_batch")
    permitted = str([batch, a.tool("get_analysis_plan"), a.tool("get_codebook")])
    assert "青何村" in permitted and "指称地理单位" in permitted
    for token in (
        first,
        second,
        "甲.txt",
        "绝密案例",
        "私人例子",
        "绝不发送",
        "不交给",
        "村名是什么",
        "原来",
        a.session,
    ):
        assert token not in permitted
    assert a.tool("preview_analysis_query", case="C1")["characters"] == 3
    assert a.request("preview_analysis_query", case="C2").status_code == 409
    assert a.request("get_analysis_context", unit="U1").status_code == 409
    assert a.request("get_analysis_batch", batch="B2").status_code == 409
    assert (
        a.tool("propose_analysis_plan", proposal="复查代办称呼")["scope_changed"]
        is False
    )
    good = reply(
        batch,
        [{"code": "K1", "start": 0, "stop": 3, "quote": "青何村", "reason": "村名"}],
    )
    assert a.tool("submit_analysis_batch", **good)["accepted"]
    assert a.tool("submit_analysis_batch", **good)["repeated"]
    assert a.tool("finish_analysis_task")["finished"]
    assert a.request("get_codebook").status_code == 409
    assert not s.code(code)["count"]
    candidate = a.detail()["candidates"][0]
    a.decide(candidate["id"], "defer")
    assert not s.code(code)["count"]
    accepted = a.decide(candidate["id"], "accept", note="已与原音核对")
    assert accepted["item"] == second and s.code(code)["count"] == 1
    assert s.matrix()["counts"]["items"] == 1
    a.decide(candidate["id"], "revoke")
    assert not s.code(code)["count"]
    assert len(a.detail()["candidates"][0]["history"]) == 3
    assert not s.call("query")["items"][0].get("candidates")
    assert "复查代办" not in str(s.call("output/preview"))


def test_atomic_rejection_batch_spoof_and_replay(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    i, j, _case, code = example(s)
    a = Assistant(s)
    a.bind(plan(s, items=[i, j], context=True, stage="apply", codes=[code]))
    assert a.request("get_analysis_context", unit="U2").status_code == 409
    b = a.tool("get_analysis_batch")
    assert "原来" in str(a.tool("get_analysis_context", unit="U2"))
    valid = reply(
        b, [{"code": "K1", "start": 0, "stop": 2, "quote": "村名", "reason": "原词"}]
    )
    for op in (
        "missing",
        "duplicate",
        "code",
        "offset",
        "injection",
        "version",
        "source",
        "attempt",
        "new",
        "approval",
        "other",
        "bool",
    ):
        bad = deepcopy(valid)
        u = bad["units"][0]
        p = u["proposals"][0]
        if op == "missing":
            bad["units"].pop()
        if op == "duplicate":
            bad["units"][1] = u
        if op == "code":
            p["code"] = "K2"
        if op == "offset":
            p["start"] = 1
        if op == "bool":
            p["start"] = False
        if op == "injection":
            p["quote"] = "交给"
        if op == "version":
            bad["codebook_revision"] = "fake"
        if op == "source":
            u["source_revision"] = "fake"
        if op == "attempt":
            bad["attempt"] = "fake"
        if op == "new":
            p.pop("code")
            p["new"] = {"name": "越权", "definition": "不可"}
        if op == "approval":
            p["approved"] = True
        if op == "other":
            bad["decision"] = "accept"
        assert a.request("submit_analysis_batch", **bad).status_code == 409
        assert a.detail()["coverage"]["received"] == 0
    valid["units"][1].update(outcome="needs_context", reason="缺少背景")
    assert a.tool("submit_analysis_batch", **valid)["accepted"]
    assert (
        a.request("submit_analysis_batch", **dict(valid, model="other")).status_code
        == 409
    )
    d = a.detail()
    assert len(d["candidates"]) == 2 and d["coverage"]["received"] == 2
    assert (
        d["coverage"]["outcomes"]["needs_context"] == 1
        and not d["coverage"]["processed"]
    )
    assert any(x["event"] == "整批拒收" for x in d["audit"])
    a.decide("U1.1", "reject")
    a.decide("U2.1", "checked")
    assert a.detail()["coverage"]["processed"] == 2 and not s.code(code)["count"]


def test_full_long_segments_and_switch_clients_without_resending(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    file = e.config.primary_dir / "Alpha" / "长稿.txt"
    body = "𠮷代办。" * 2800
    file.write_text("说话人 1 00:01:10\n" + body, "utf8")
    before = file.read_bytes()
    a = Assistant(s)
    p = plan(s, mode="full", documents=[{"path": file.name, "edition": "original"}])
    assert p["groups"] == 1 and p["chars"] == len(body) and len(p["batches"]) >= 3
    assert s.rows()["total"] == 0
    a.bind(p)
    batch = a.tool("get_analysis_batch")
    proposal = {
        "start": 1,
        "stop": 3,
        "quote": "代办",
        "reason": "原句有代办",
        "new": {"name": "有人代办", "definition": "代他人办事"},
    }
    a.tool("submit_analysis_batch", **reply(batch, [proposal]))
    second = a.tool("get_analysis_batch")
    d = a.detail()
    assert d["coverage"]["partial"] == 1 and not d["coverage"]["received"]
    assert d["coverage"]["unknown_batches"] == [second["batch"]]
    p2 = plan(s, task=a.task, recipient="另一客户端")
    assert p2["switching"] and p2["repeat"] == ["B2"] and "B1" not in p2["batches"]
    b = Assistant(s)
    assert (
        s.request(
            "qa/ai/grant", ticket=p2["ticket"], code=b.claim(), confirmed=True
        ).status_code
        == 409
    )
    b.bind(p2, resend=True)
    assert a.request("get_analysis_batch").status_code == 409
    assert b.request("get_analysis_batch", batch="B1").status_code == 409
    assert b.request("submit_analysis_batch", **reply(second)).status_code == 409
    for bid in p2["batches"]:
        delivered = b.tool("get_analysis_batch")
        assert delivered["batch"] == bid
        b.tool("submit_analysis_batch", **reply(delivered))
    assert b.tool("finish_analysis_task")["received"] == 1
    assert not s.book()["codes"] and s.rows()["total"] == 0
    accepted = b.decide(
        "U1.1", "accept", new={"name": "原话中的代办", "definition": "包含代办一词"}
    )
    assert s.call("qa/item", id=accepted["item"])["item"]["exact"] == "代办"
    assert b.detail()["candidates"][0]["proposal"]["new"]["name"] == "有人代办"
    assert s.book()["codes"][0]["name"] == "原话中的代办"
    assert file.read_bytes() == before


def test_restart_revoke_and_empty_receipt(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    first, second, _case, _code = example(s)
    a = Assistant(s)
    p = plan(s, items=[second, first])
    a.bind(p)
    a.tool("get_analysis_batch")
    s.call("qa/ai/revoke", task=a.task, turn=1, confirmed=True)
    assert a.request("get_analysis_batch").status_code == 409
    assert not a.detail()["active"]
    a.bind(plan(s, task=a.task), resend=True)
    with TestClient(create_app(engine=e)) as reboot:
        new = Fieldwork(reboot, e.config)
        assert not new.call("qa/ai/detail", task=a.task)["active"]
        assert (
            reboot.post(
                "/api/evidence/analysis-bridge",
                json={"session": a.session, "tool": "get_codebook", "task": a.task},
            ).status_code
            == 409
        )
        assert new.call("qa/ai/list")["tasks"][0]["coverage"]["received"] == 0


def test_scope_replay_approval_and_source_changes(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    i, j, _case, code = example(s)
    (e.config.primary_dir / "Beta").mkdir()
    other = Fieldwork(c, e.config, "Beta")
    a = Assistant(s)
    p = plan(s, items=[i], codes=[code])
    assert (
        other.request(
            "qa/ai/grant", ticket=p["ticket"], code=a.claim(), confirmed=True
        ).status_code
        == 409
    )
    assert (
        other.request(
            "qa/ai/preview", recipient="模拟", question="?", items=[i]
        ).status_code
        == 409
    )
    a.bind(p)
    assert other.request("qa/ai/detail", task=a.task).status_code == 409
    assert (
        s.request(
            "qa/ai/grant",
            ticket=p["ticket"],
            confirmed=True,
            code=a.claim() if not a.detail()["active"] else "fake",
        ).status_code
        == 409
    )
    s.apply("edit", code, definition="新口径")
    assert a.request("get_analysis_batch").status_code == 409
    d = approve(c)
    version = post(c, "confirm", d)["published_id"]
    k = s.save("甲.txt", "青河村", edition="confirmed", review_version=version)
    b = Assistant(s)
    b.bind(plan(s, items=[k], codes=[code]))
    batch = b.tool("get_analysis_batch")
    b.tool(
        "submit_analysis_batch",
        **reply(
            batch,
            [
                {
                    "start": 0,
                    "stop": 3,
                    "quote": "青河村",
                    "code": "K1",
                    "reason": "地名",
                }
            ],
        ),
    )
    post(c, "unconfirm", d)
    assert (
        s.request(
            "qa/ai/decide",
            task=b.task,
            rev=b.detail()["rev"],
            candidate="U1.1",
            decision="accept",
            confirmed=True,
        ).status_code
        == 409
    )
    assert not s.code(code)["count"]
    partial = plan(s, items=[k, j])
    assert len(partial["excluded"]) == 1 and partial["groups"] == 1


@pytest.mark.parametrize("light", [True, False])
def test_backup_restores_analysis_records_never_live_authority(library, light):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    _i, k, case, code = example(s)
    a = Assistant(s)
    v = plan(s, items=[k], codes=[code], cases=[case])
    connection = a.claim()
    a.bind(v)
    b = a.tool("get_analysis_batch")
    a.tool(
        "submit_analysis_batch",
        **reply(
            b,
            [
                {
                    "code": "K1",
                    "start": 0,
                    "stop": 3,
                    "quote": "青何村",
                    "reason": "测试",
                }
            ],
        ),
    )
    a.decide("U1.1", "accept")
    info = run(c, "create", light=light)
    assert info["format"] == "PaperRAG/6"
    with zipfile.ZipFile(archive_path(info)) as z:
        raw = b"\n".join(z.read(path) for path in z.namelist())
    for val in (connection, a.session, v["ticket"], "source-secret"):
        assert val.encode() not in raw
    assert restore(c, info)["switched"]
    t = Fieldwork(c, load_config(e.config.config_path))
    assert a.request("get_analysis_plan").status_code == 409
    assert s.request("qa/ai/detail", task=a.task).status_code == 409
    frozen = t.call("qa/ai/detail", task=a.task)
    assert not frozen["active"] and frozen["coverage"]["received"] == 1
    assert (
        t.code(code)["count"] == 1
        and frozen["candidates"][0]["history"][0]["decision"] == "accept"
    )


def test_real_stdio_authorization_and_receipt(library):
    from mcp import ClientSession, StdioServerParameters, stdio_client

    e, _, _ = library
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        app = create_app(engine=e)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.03)
            assert server.started
            with httpx.Client(
                base_url=f"http://127.0.0.1:{port}", trust_env=False
            ) as client:
                s = Fieldwork(client, e.config)
                _i, k, _case, code = example(s)

                async def exercise():
                    params = StdioServerParameters(
                        command=sys.executable,
                        args=["-m", "paper_rag.qualitative_mcp", "--port", str(port)],
                    )
                    async with (
                        stdio_client(params) as streams,
                        ClientSession(*streams) as mcp,
                    ):
                        await mcp.initialize()
                        assert {t.name for t in (await mcp.list_tools()).tools} == {
                            "claim_analysis_task",
                            "get_analysis_plan",
                            "propose_analysis_plan",
                            "get_codebook",
                            "get_analysis_batch",
                            "get_analysis_context",
                            "preview_analysis_query",
                            "submit_analysis_batch",
                            "get_analysis_progress",
                            "finish_analysis_task",
                        }

                        async def ask(name, **kw):
                            result = await mcp.call_tool(name, kw)
                            assert not result.is_error, result.content[0].text
                            return json.loads(result.content[0].text)

                        session = await ask("claim_analysis_task")
                        assert not session["authorized"] and "青何村" not in str(
                            session
                        )
                        v = plan(s, items=[k], codes=[code])
                        grant = s.call(
                            "qa/ai/grant",
                            ticket=v["ticket"],
                            confirmed=True,
                            code=session["connection_code"],
                        )
                        task = grant["id"]
                        assert (await ask("claim_analysis_task"))["task"] == task
                        assert (await ask("get_codebook", task=task))["codes"][0][
                            "code"
                        ] == "K1"
                        b = await ask("get_analysis_batch", task=task)
                        assert b["units"][0]["text"] == "青何村" and "原来" not in str(
                            b
                        )
                        data = reply(
                            b,
                            [
                                {
                                    "code": "K1",
                                    "start": 0,
                                    "stop": 3,
                                    "quote": "青何村",
                                    "reason": "核对村名",
                                }
                            ],
                        )
                        assert (await ask("submit_analysis_batch", task=task, **data))[
                            "accepted"
                        ]
                        assert (await ask("get_analysis_progress", task=task))[
                            "received"
                        ] == 1
                        assert not s.code(code)["count"]
                        s.call("qa/ai/revoke", task=task, turn=1, confirmed=True)
                        assert "error" in await ask("get_analysis_progress", task=task)

                asyncio.run(exercise())
        finally:
            server.should_exit = True
            thread.join(10)


def test_access_timeout_replay_does_not_delete_history(library, monkeypatch):
    from types import SimpleNamespace

    from paper_rag.qualitative import analysis

    e, c, _ = library
    s = Fieldwork(c, e.config)
    _i, j, _case, _code = example(s)
    clock = [1000]
    monkeypatch.setattr(analysis, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    a = Assistant(s)
    preview = plan(s, items=[j])
    code = a.claim()
    clock[0] += 301
    assert (
        s.request(
            "qa/ai/grant", confirmed=True, ticket=preview["ticket"], code=code
        ).status_code
        == 409
    )
    a.bind(preview)
    b = a.tool("get_analysis_batch")
    clock[0] += 1801
    assert a.request("submit_analysis_batch", **reply(b)).status_code == 409
    assert not a.detail()["active"] and a.detail()["coverage"]["unknown_batches"] == [
        "B1"
    ]
    a.bind(plan(s, task=a.task), resend=True)
    for _ in range(4):
        clock[0] += 1600
        assert a.tool("get_analysis_progress")["received"] == 0
    clock[0] += 801
    assert a.request("get_analysis_batch").status_code == 409


def test_parallel_review_keeps_unrelated_returns_and_rejects_stale_decision(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    src = e.config.primary_dir / "Alpha" / "持续访谈.txt"
    src.write_text(
        "\n".join(f"说话人 1 00:00:{n:02d}\n第{n}次跑腿。" for n in range(15)), "utf8"
    )
    code = s.create("跑腿")
    a = Assistant(s)
    a.bind(
        plan(
            s,
            mode="full",
            documents=[{"path": src.name, "edition": "original"}],
            codes=[code],
        )
    )
    first = a.tool("get_analysis_batch")
    a.tool(
        "submit_analysis_batch",
        **reply(
            first,
            [
                {
                    "start": 3,
                    "stop": 5,
                    "quote": "跑腿",
                    "reason": "当事人说明",
                    "code": "K1",
                }
            ],
        ),
    )
    d = a.detail()
    pending = {
        "task": a.task,
        "rev": d["rev"],
        "decision_rev": 0,
        "candidate": "U1.1",
        "decision": "accept",
        "confirmed": True,
    }
    assert d["coverage"]["received"] == 8 and d["coverage"]["total"] == 15
    b = a.tool("get_analysis_batch")
    a.tool("submit_analysis_batch", **reply(b))
    receipt = s.call("qa/ai/decide", **pending)
    assert s.request("qa/ai/decide", **pending).status_code == 409
    item = s.call("qa/item", id=receipt["item"])["item"]
    assert (
        item["exact"] == "跑腿" and item["changes"][0]["action"] == "人工采纳助手建议"
    )
    s.mark(item["id"], code, "confirm", memo="后续独立核对")
    assert (
        s.request(
            "qa/ai/decide",
            task=a.task,
            rev=a.detail()["rev"],
            decision="revoke",
            candidate="U1.1",
            confirmed=True,
        ).status_code
        == 409
    )
    s.call("qa/ai/delete", task=a.task, confirmed=True, rev=a.detail()["rev"])
    assert s.code(code)["count"] == 1
    assert (
        not s.call("qa/ai/list")["tasks"]
        and a.request("get_analysis_progress").status_code == 409
    )


def test_frozen_grant_uses_only_explicit_current_input(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    i, j, case, code = example(s)
    a = Assistant(s)
    opts = {"items": [j], "cases": [case], "codes": [code]}
    a.bind(plan(s, **opts))
    current = s.record("case", case)
    s.write("case", **dict(current, name="修订名称"))
    assert a.request("get_analysis_batch").status_code == 409
    assert not a.detail()["active"]
    a.bind(plan(s, items=[i]))
    (e.config.primary_dir / "Alpha" / "甲.txt").write_text("材料后来变化。", "utf8")
    assert a.request("get_analysis_plan").status_code == 409
    assert not a.detail()["active"]
    assert (
        s.request(
            "qa/ai/preview",
            recipient="未知",
            question="核对",
            mode="full",
            documents=[{"path": "../Beta/无关.txt", "edition": "original"}],
        ).status_code
        == 409
    )


def test_scan_excerpt_cannot_select_partial_unverified_words(library):
    from tests.test_evidence_workbench import scan_quote

    e, c, _ = library
    s = Fieldwork(c, e.config)
    k, ref, proof = scan_quote(s, c)
    a = Assistant(s)
    code = s.create("县志")
    a.bind(plan(s, items=[k], codes=[code]))
    b = a.tool("get_analysis_batch")
    p = {"start": 0, "stop": 2, "quote": "水渠", "reason": "工程", "code": "K1"}
    assert a.request("submit_analysis_batch", **reply(b, [p])).status_code == 409
    p.update(stop=len(proof["quote"]), quote=proof["quote"])
    a.tool("submit_analysis_batch", **reply(b, [p]))
    assert c.post(
        "/api/file/scan-citation", json=dict(ref, action="revoke", token=proof["token"])
    ).is_success
    assert a.request("get_analysis_plan").status_code == 409
    assert (
        s.request(
            "qa/ai/decide",
            task=a.task,
            rev=a.detail()["rev"],
            candidate="U1.1",
            decision="accept",
            confirmed=True,
        ).status_code
        == 409
    )
    assert s.code(code)["count"] == 0


def test_receipt_corruption_rejected_before_restore(library):
    import hashlib

    e, c, _ = library
    s = Fieldwork(c, e.config)
    _i, j, _case, _code = example(s)
    a = Assistant(s)
    a.bind(plan(s, items=[j]))
    b = a.tool("get_analysis_batch")
    a.tool("submit_analysis_batch", **reply(b))
    info = run(c, "create")
    file = archive_path(info)
    with zipfile.ZipFile(file) as z:
        files = {path: z.read(path) for path in z.namelist()}
    name = "records/studio/qa_receipts"
    r = json.loads(files[name])
    data = json.loads(r["result"])
    data["units"][0]["reason"] = "补写理由"
    r["result"] = json.dumps(data)
    files[name] = json.dumps(r).encode() + b"\n"
    manifest = json.loads(files["manifest.json"])
    manifest["hashes"][name] = hashlib.sha256(files[name]).hexdigest()
    files["manifest.json"] = json.dumps(manifest).encode()
    with zipfile.ZipFile(file, "w") as z:
        for path, raw in files.items():
            z.writestr(path, raw)
    run(c, "inspect", 400, name=info["name"])
    assert a.detail()["coverage"]["received"] == 1


def test_120_turns_recover_pending_only_after_backup(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    path = e.config.primary_dir / "Alpha" / "百段.txt"
    path.write_text(
        "\n".join(
            f"说话人 1 00:{i // 60:02d}:{i % 60:02d}\n第{i}次尝试。" for i in range(120)
        ),
        "utf8",
    )
    a = Assistant(s)
    p = plan(s, mode="full", documents=[{"path": path.name, "edition": "original"}])
    assert p["groups"] == 120 and len(p["batches"]) == 15
    a.bind(p)
    seen = set()
    for _ in range(4):
        b = a.tool("get_analysis_batch")
        seen.update(x["unit"] for x in b["units"])
        a.tool("submit_analysis_batch", **reply(b))
    assert a.detail()["coverage"]["received"] == 32
    assert restore(c, run(c, "create", light=True))["switched"]
    t = Fieldwork(c, load_config(e.config.config_path))
    assert a.request("get_analysis_plan").status_code == 409
    resumed = plan(t, task=a.task)
    assert resumed["groups"] == 88 and not {x["unit"] for x in resumed["units"]} & seen
    agent = Assistant(t)
    agent.bind(resumed)
    for batch_id in reversed(resumed["batches"]):
        b = agent.tool("get_analysis_batch", batch=batch_id)
        assert not seen.intersection(x["unit"] for x in b["units"])
        seen.update(x["unit"] for x in b["units"])
        agent.tool("submit_analysis_batch", **reply(b))
    assert len(seen) == 120
    assert agent.tool("finish_analysis_task")["received"] == 120
    coverage = agent.detail()["coverage"]
    assert (
        coverage["total"] == coverage["received"] == coverage["outcomes"]["none"] == 120
    )
    assert (
        not coverage["processed"]
        and not s.client.post("/api/evidence/qa/ai/list", json=t.scope).is_success
    )
    assert not t.rows()["total"]


def test_mount_teardown_stops_analysis_and_cleans_ledger(tmp_path):
    from contextlib import closing

    from paper_rag.config import add_mounted_primary_project
    from paper_rag.qualitative import TASK_TABLES
    from tests.test_rag_pipeline import _write_test_config
    from tests.test_review_pipeline import make_engine

    folder = tmp_path / "外部"
    folder.mkdir()
    doc = folder / "访问.txt"
    raw = "电动车代送。".encode()
    doc.write_bytes(raw)
    config = _write_test_config(tmp_path)
    add_mounted_primary_project(config, "资料", folder)
    with closing(make_engine(config)) as e, TestClient(create_app(engine=e)) as c:
        s = Fieldwork(c, e.config, "资料")
        k = s.save(doc.name, "代送")
        a = Assistant(s)
        a.bind(plan(s, items=[k]))
        b = a.tool("get_analysis_batch")
        a.tool("submit_analysis_batch", **reply(b))
        a.decide("U1.1", "checked")
        assert s.call("impact")["tasks"] == 1
        assert c.post(
            "/api/project/delete", json={"project": "资料", "confirmed": True}
        ).is_success
        assert a.request("get_analysis_plan").status_code == 409
        for table in TASK_TABLES:
            assert not e.studio_store._conn.execute(
                f"SELECT 1 FROM {table} WHERE space_id=?", (s.scope["space_id"],)
            ).fetchone()
        assert list(folder.iterdir()) == [doc] and doc.read_bytes() == raw


def test_analysis_entry_point_and_consistent_instructions():
    import tomllib
    from pathlib import Path

    from scripts.pack_macos_lite import README_MAC_FULL_TXT, README_MAC_TEST_TXT

    root = Path(__file__).resolve().parents[1]
    config = tomllib.loads((root / "pyproject.toml").read_text("utf8"))
    assert (
        config["project"]["scripts"]["paper-rag-qualitative"]
        == "paper_rag.qualitative_mcp:main"
    )
    guides = (
        "README.md",
        "USAGE.md",
        "安装与体验指南.md",
        ".github/workflows/release.yml",
        "docs/CHANGELOG_2026-12-20_v2.3.0.md",
    )
    for doc in (
        README_MAC_FULL_TXT,
        README_MAC_TEST_TXT,
        *((root / p).read_text("utf8") for p in guides),
    ):
        for term in ("AI 辅助分析", "paper-rag-qualitative", "授权"):
            assert term in doc
