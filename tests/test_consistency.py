"""Synthetic multi-source checks. No personal library, account or audio is used."""

from __future__ import annotations

import json
import os
import time
from contextlib import closing
from threading import Event

import pytest
from starlette.testclient import TestClient

from paper_rag import backup
from paper_rag.config import set_llm_config
from paper_rag.consistency import agent, offline, scope
from paper_rag.consistency.ledger import Ledger
from paper_rag.evidence_store import fingerprint
from paper_rag.feedback import InputProblem
from paper_rag.review_core import ReviewCore
from paper_rag.review_eval import transport
from paper_rag.web_server import create_app
from tests.test_review_pipeline import _write_test_config, make_engine

FIRST = "🙂没领过。我说，没领过。"
SECOND = "我那年领过两次。"


@pytest.fixture
def fixture(tmp_path):
    with closing(make_engine(_write_test_config(tmp_path))) as engine:
        root = engine.config.primary_dir
        for p in ("Alpha", "Beta"):
            docs = root / p
            (docs / "03_政策与档案").mkdir(parents=True)
            for name, body in (
                ("甲", FIRST if p == "Alpha" else "另一个项目。"),
                ("乙", SECOND),
                ("丙", "慢病证的报销材料由松柏镇卫生院收取。"),
                ("备份", SECOND),
            ):
                (docs / (name + ".txt")).write_text(
                    "受访者 00:00:02\n" + body + "\n受访者 00:01:01\n没有选取的字句。", encoding="utf8"
                )
            (docs / "03_政策与档案/通知.txt").write_text(
                "慢病证报销材料应由县医院统一收取。", encoding="utf8"
            )
        assert not engine.sync_primary().errors
        c = ReviewCore(engine)
        refs = {}
        for n in ("甲", "乙"):
            ref = dict(project="Alpha", rel_path=n + ".txt")
            ref["version"] = c.handle("open", ref)["version"]
            c.handle("confirm", ref)
            refs[n] = ref
        ledger = Ledger(c)
        cat = ledger.open(dict(project="Alpha"))
        ctx = {k: cat[k] for k in ["space_id", "project", "generation"]}
        files = {r["rel_path"].split(".")[0]: r for r in cat["files"]}
        policy = cat["policies"][0]
        opt = ledger.handle("units", dict(ctx, **policy))
        files["政"] = dict(policy, rev=opt["rev"], units=[0])
        yield ledger, c, ctx, files, refs


def start(f, keys="甲乙丙政", **options):
    ledger, _, ctx, files, _ = f
    run = ledger.create(dict(ctx, sources=[files[k] for k in keys], **options))
    return dict(ctx, run_id=run["run_id"]), run


def add(f, b, run, left="甲", right="乙"):
    ledger = f[0]
    snap = run["snapshot"]

    def item(name):
        key = next(x["units"][0] for x in snap["sources"].values() if x["rel_path"].startswith(name))
        if name == "甲":
            return scope.end(snap, key, "没领过", FIRST.rindex("没领过"))
        return scope.end(snap, key, snap["units"][key]["text"])

    return ledger.handle("pair", dict(b, ends=[item(left), item(right)], kind="C", note="人工核对"))


def test_isolation_precision_offline_and_never_write(fixture):
    ledger, c, ctx, files, refs = fixture
    before = c.handle("open", refs["甲"])
    b, run = start(fixture)
    assert run["snapshot"]["sources"]["S1"]["edition"] == "confirmed"
    assert run["snapshot"]["sources"]["S3"]["edition"] == "original"
    assert run["snapshot"]["sources"]["S4"]["edition"] == "policy"
    with pytest.raises(InputProblem):
        scope.end(run["snapshot"], "S1.0", "没领过")
    result = add(fixture, b, run)
    v = dict(b, pair_id=result["pair_id"])
    pair = next(q for q in result["report"]["pairs"] if q["id"] == v["pair_id"])
    assert pair["ends"][0]["start"] == 8
    status = ledger.handle("locate", v)
    assert status["sides"][0]["proof"]["before"] == FIRST[:8]
    assert "00:00:02" in status["sides"][0]["proof"]["location"]
    rev = ledger.handle("pair", dict(b, ends=pair["ends"][::-1], kind="U"))
    assert rev["pair_id"] == v["pair_id"]
    with pytest.raises(InputProblem):
        ledger.handle("pair", dict(b, ends=[pair["ends"][0]] * 2, kind="V"))
    log = dict(v, choice="listen", note="<script>禁止执行</script>", revision=0)
    ledger.handle("decision", log)
    with pytest.raises(InputProblem):
        ledger.handle("decision", log)
    data = ledger.handle("export", dict(v, confirmed=True))
    doc = offline.html(data)
    assert "<script>" not in doc and "&lt;script&gt;" in doc
    assert "另一个项目" not in doc
    assert data["report"]["pairs"] == Ledger(c).get(b)["pairs"]
    data["report"]["pairs"][0]["ends"][0]["start"] += 1
    data["checksum"] = fingerprint(dict(format=data["format"], report=data["report"]))
    with pytest.raises(InputProblem):
        offline.restore(data)
    other = ledger.open({"project": "Beta"})
    with pytest.raises(InputProblem):
        ledger.get(dict(b, project="Beta"))
    with pytest.raises(InputProblem):
        ledger.get(dict(other, run_id=b["run_id"]))
    assert c.handle("open", refs["甲"]) == before
    assert not c._record(ctx["project"], "丙.txt")


def test_scope_filters_and_revoke(fixture):
    ledger, c, ctx, files, refs = fixture
    for who in (("乙", "备份"), "甲", "甲政"):
        with pytest.raises(InputProblem):
            start(fixture, who)
    with pytest.raises(InputProblem):
        ledger.create(dict(ctx, sources=[dict(files["甲"], group="同源"), dict(files["乙"], group="同源")]))
    for broken in (
        dict(files["甲"], edition="readable"),
        dict(files["甲"], edition="original", version=""),
        dict(files["甲"], version="old"),
        dict(files["政"], units=[]),
        dict(files["政"], rev="fake"),
    ):
        with pytest.raises(InputProblem):
            ledger.create(dict(ctx, sources=[broken, files["乙"], files["丙"]]))
    b, run = start(fixture)
    a = add(fixture, b, run)["pair_id"]
    ok = add(fixture, b, run, "乙", "丙")["pair_id"]
    c.handle("unconfirm", refs["甲"])
    after = ledger.get(b)
    assert set(after["stale"]) == {"S1"}
    old = dict(b, pair_id=a, choice="listen", note="回听", revision=0)
    for act in ("locate", "decision", "promote"):
        with pytest.raises(InputProblem):
            ledger.handle(act, old)
    c.handle("confirm", refs["甲"])
    assert "S1" in ledger.get(b)["stale"]
    current = ledger.handle("export", dict(b, confirmed=True))["report"]
    assert "S1" not in current["snapshot"]["sources"] and ok in [i["id"] for i in current["pairs"]]
    path = c._project("Alpha") / "乙.txt"
    info = path.stat()
    path.write_bytes(path.read_bytes().replace("两次".encode(), "三次".encode()))
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
    assert path.stat().st_size == info.st_size and "S2" in ledger.get(b)["stale"]
    with pytest.raises(InputProblem):
        ledger.handle("locate", dict(b, pair_id=ok))


def test_atomic_promotion_and_reuse(fixture):
    ledger, c, ctx, files, refs = fixture
    b, run = start(fixture)
    pid = add(fixture, b, run)["pair_id"]
    v = dict(b, pair_id=pid, title="领取问题", reason="口径待比对", confirmed=True, revision=0)
    with pytest.raises(InputProblem):
        ledger.handle("promote", v)
    ledger.handle("decision", dict(v, choice="conflict", note="保留说法"))
    v.update(revision=1)
    with pytest.raises(InputProblem):
        ledger.handle("promote", dict(v, roles=["支持", "不存在"]))
    for term in ("topics", "items", "uses", "conflicts"):
        assert c.db.execute(f"select count(*) from evidence_{term}").fetchone()[0] == 0
    res = ledger.handle("promote", dict(v, roles=["反例", "背景"]))["report"]
    topic = res["topics"][0]
    duplicate = ledger.handle("promote", dict(v, roles=["反例", "背景"]))["report"]
    assert duplicate["topics"] == res["topics"]
    assert len(next(x for x in duplicate["pairs"] if x["id"] == pid)["saved"]) == 1
    ledger.handle("promote", dict(v, topic_id=topic["id"], statement_rev=topic["statement_rev"]))
    for name, count in (("topics", 1), ("items", 2), ("uses", 2), ("conflicts", 1)):
        assert c.db.execute(f"select count(*) from evidence_{name}").fetchone()[0] == count
    assert set(r[0] for r in c.db.execute("SELECT exact FROM evidence_items")) == {"没领过", SECOND}
    assert not c.handle("open", refs["甲"])["proposals"]
    undo = ledger.handle("decision", dict(v, choice="undo"))["report"]
    assert not next(x for x in undo["pairs"] if x["id"] == pid)["decision"]
    c.store.delete_project_references("Alpha")
    for table in ("runs", "pairs", "events", "sources"):
        assert c.db.execute(f"select count(*) from consistency_{table}").fetchone()[0] == 0


def send(client, action, b, bad=False, **changes):
    result = client.post("/api/consistency/" + action, json=dict(b, **changes))
    if bad:
        assert result.status_code in (400, 409), result.text[:80]
        return
    assert result.status_code == 200, result.text[:120]
    assert result.headers["cache-control"] == "no-store"
    return result.json()


class Reader:
    def __init__(self):
        self.requests = []
        self.malformed = False
        self.gate = Event()
        self.gate.set()

    def __call__(self, **request):
        data = json.loads(request["messages"][1]["content"])
        self.requests.append(data)
        assert self.gate.wait(6)
        if "lines" in data:
            rows = data["lines"]
            ids = [x[0] for x in rows]
            return json.dumps(
                dict(
                    seen=ids[:-1] if self.malformed else ids,
                    request_pairs=[[ids[0], ids[1]], [ids[0], ids[2]]],
                )
            )
        out = {}
        for token, a, b in data["pairs"]:
            if getattr(self, "negative", False):
                out[token] = ["N"]
            elif "松柏" in b[-1] and self.malformed == "quote":
                out[token] = ["U", "伪造文字", b[-1], "依据不足"]
            else:
                out[token] = ["C", a[-1][-4:], b[-1], "说法有分歧", len(a[-1]) - 4, 0]
        return json.dumps(out)


@pytest.fixture
def api_fixture(fixture):
    ledger, c, ctx, files, refs = fixture
    model = Reader()
    e = ledger.engine
    price = dict(provider="openai_compatible", model="synthetic", base_url="https://example.test/v1")
    set_llm_config(e.config.config_path, **price, api_key="not-for-output")
    headers = {"X-PaperRAG-Library": backup.workspace(e.config)}
    try:
        with TestClient(create_app(engine=e, llm_transport_override=model), headers=headers) as client:
            assert client.post(
                "/api/review/job_price", json=dict(price, input=1, output=2, currency="CNY")
            ).is_success
            cat = send(client, "open", dict(project="Alpha"))
            assert len(cat["files"]) == 4
            selected = []
            for name in "甲乙丙":
                f = files[name]
                r = send(client, "units", dict(ctx, **f))
                selected.append(dict(f, units=[0], rev=r["rev"]))
            r = send(client, "create", dict(ctx, sources=selected + [files["政"]]))
            yield client, dict(ctx, run_id=r["run_id"], client="api", mode="agent"), model
    finally:
        model.gate.set()


def run(client, b):
    grant = send(client, "preview", b)
    send(client, "start", b, confirmed=True, ticket=grant["ticket"])
    return grant


def wait(client, b):
    for _ in range(300):
        if not send(client, "status", b)["running"]:
            return send(client, "get", b)
        time.sleep(0.015)
    pytest.fail("核对任务未结束")


def test_blind_discovery_and_recheck(api_fixture, fixture):
    c, b, m = api_fixture
    assert not c.post(
        "/api/consistency/open", headers={"X-PaperRAG-Library": "another"}, json={"project": "Alpha"}
    ).is_success
    send(c, "get", b, bad=True, project="Beta")
    grant = send(c, "preview", b)
    assert grant["units"] == 3 and grant["requests"] == 2 and not m.requests
    send(c, "start", b, bad=True, confirmed=True, ticket=grant["ticket"], policy=True)
    assert not m.requests
    g = run(c, b)
    out = wait(c, b)
    assert out["coverage"][0]["judged"] == 2 and out["coverage"][0]["unseen"] == ["S4.0"]
    assert len(m.requests) == 2 and out["log"][-1]["status"] == "done", out["log"]
    assert out["log"][-1]["judged"] == 2
    assert "lines" in m.requests[0] and "pairs" in m.requests[1]
    assert len(m.requests[1]["pairs"]) == 2
    wire = json.dumps(m.requests, ensure_ascii=False)
    for secret in [
        "Alpha",
        "Beta",
        "甲.txt",
        "S000001",
        "没有选取的字句",
        "县医院",
        "不应传输",
        "not-for-output",
    ]:
        assert secret not in wire
    assert "not-for-output" not in json.dumps(out)
    assert sum(o["actor"].startswith("synthetic") for p in out["pairs"] for o in p["opinions"]) == 2
    send(c, "start", b, bad=True, ticket=g["ticket"], confirmed=True)
    send(c, "preview", b, bad=True)
    assert not fixture[1].handle("open", fixture[4]["甲"])["proposals"]


def test_failed_batches_resume_with_verified_checkpoints(api_fixture, fixture):
    c, b, m = api_fixture
    m.malformed = True
    run(c, b)
    bad = wait(c, b)
    assert bad["log"][-1]["status"] == "error" and len(m.requests) == 1
    assert bad["log"][-1]["delivered"] == 0
    m.malformed = False

    def reply(**request):
        if "pairs" in json.loads(request["messages"][1]["content"]):
            m.malformed = "quote"
        return m(**request)

    with TestClient(
        create_app(engine=fixture[0].engine, llm_transport_override=reply),
        headers={"X-PaperRAG-Library": backup.workspace(fixture[0].engine.config)},
    ) as other:
        run(other, b)
        partial = wait(other, b)
        assert partial["log"][-1]["status"] == "error" and partial["log"][-1]["judged"] == 1, partial["log"]
        assert "伪造文字" not in json.dumps(partial, ensure_ascii=False)
    m.malformed = False
    grant = run(c, b)
    assert grant["verified_pairs"] == 1 and grant["discovery"] == 0
    result = wait(c, b)
    assert len(m.requests) == 4 and len(m.requests[-1]["pairs"]) == 1
    assert result["log"][-1]["judged"] == 2
    assert sum(o["actor"].startswith("synthetic") for p in result["pairs"] for o in p["opinions"]) == 2


def test_inflight_stop_and_stale_response(api_fixture, fixture):
    c, b, m = api_fixture
    for i in range(2):
        m.gate.clear()
        run(c, b)
        for _ in range(150):
            if len(m.requests) > i:
                break
            time.sleep(0.01)
        assert len(m.requests) == i + 1
        if not i:
            send(c, "stop", b, bad=True, project="Beta")
            send(c, "stop", b)
        else:
            core = fixture[1]
            core.handle("unconfirm", fixture[4]["甲"])
        m.gate.set()
        result = wait(c, b)
        assert len(m.requests) == i + 1
        assert result["log"][-1]["status"] == ("error" if i else "stopped")
        assert not any(r["type"] == "batch" for r in result["log"])


def test_read_only_mount_never_modifies_external_source(tmp_path):
    from paper_rag.config import (
        add_mounted_primary_project,
        remove_mounted_primary_project,
    )

    folder = tmp_path / "mount"
    folder.mkdir()
    config = _write_test_config(tmp_path)
    for n, year in enumerate([2021, 2022]):
        (folder / f"test{n}.txt").write_text(f"东坡村委会成立时间是{year}年。", encoding="utf8")
    add_mounted_primary_project(config, "Mount", folder)
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()}
    with closing(make_engine(config)) as e:
        assert not e.sync_primary().errors
        ledger = Ledger(ReviewCore(e))
        cat = ledger.open({"project": "Mount"})
        assert cat["read_only"]
        ctx = {x: cat[x] for x in ("project", "generation", "space_id")}
        res = ledger.create(dict(ctx, sources=cat["files"]))
        assert res["pairs"]
        ctx["run_id"] = res["run_id"]
        assert ledger.handle("export", dict(ctx, confirmed=True))
        remove_mounted_primary_project(config, "Mount")
        with pytest.raises(InputProblem):
            ledger.get(ctx)
    assert {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()} == before


def test_local_terms_relevant_changes_and_policy_replacement(fixture):
    ledger, c, ctx, files, refs = fixture
    c.handle(
        "term_add", dict(refs["甲"], alias="受访者", canonical="本地代号", kind="speaker", term_scope="file")
    )
    c.handle("term_add", dict(refs["甲"], alias="没领过", canonical="领过两次", term_scope="file"))
    b, r = start(fixture, terms=True)
    snap = r["snapshot"]
    assert len(snap["sources"]["S1"]["terms"]) == 1 and not snap["sources"]["S2"]["terms"]
    assert any(o["kind"] == "V" for item in r["pairs"] for o in item["opinions"])
    c.handle("term_add", dict(project="Alpha", alias="另一个项目", canonical="未被选入的别名"))
    assert not ledger.get(b)["stale"]
    c.handle("term_add", dict(project="Alpha", alias="卫生院", canonical="社区服务站"))
    assert set(ledger.get(b)["stale"]) == {"S3"}
    path = c._project("Alpha") / files["政"]["rel_path"]
    path.write_text("新版本取消通知。", encoding="utf8")
    assert set(ledger.get(b)["stale"]) == {"S3", "S4"}


def test_gated_policy_local_only_modes_and_invalid_receipts(fixture):
    ledger, c, ctx, files, refs = fixture
    b, r = start(fixture, terms=False)
    snap = r["snapshot"]
    client = transport.Client("codex", "synthetic", "dummy")
    a = "S1.0@0"
    z = "S2.0@0"
    y = "S3.0@0"
    p = "S4.0@0"
    menu = {"menu": [[a, z], [y, p]]}
    local = agent.Plan(dict(b, mode="local"), client, snap, menu, [])
    assert list(local.preview()["fragments"]) == [a, z]
    assert "县医院" not in local.pending()[0].messages()[1]["content"]
    union = agent.Plan(dict(b, mode="union", policy=True), client, snap, menu, [])
    q = union.pending()[0]
    m = q.messages()[1]["content"]
    assert "县医院" in m and "通知.txt" not in m and "受访者" not in m
    for bad in ([[a, y], [y, a]], [[a, "S1.1@0"]]):
        with pytest.raises(InputProblem):
            q.parse(
                json.dumps(dict(seen=list(q.refs), request_pairs=[[q.names[x], q.names[v]] for x, v in bad]))
            )
    saved, _ = q.parse(json.dumps(dict(seen=list(q.refs), request_pairs=[[q.names[a], q.names[y]]])))
    union.apply(dict(saved, key=q.key))
    assert union.decisions() == {(a, y), (a, z), (y, p)}
    packet = union.pending()[0]
    with pytest.raises(InputProblem):
        packet.parse('{"x1":["N"],"x1":["N"],"x2":["N"],"x3":["N"]}')
    with pytest.raises(InputProblem):
        packet.parse('{"x1":["N"],"x2":["N"]}')
    done, hits = packet.parse('{"x1":["N"],"x2":["N"],"x3":["N"]}')
    assert not hits and len(done["judgments"]) == 3
    union.apply(dict(done, key=packet.key))
    assert not union.pending()


def test_window_sizes_long_segments_order_resume_and_exact_preview(fixture):
    ledger, c, ctx, files, refs = fixture
    directory = c._project("Alpha")
    for n, size in enumerate((94, 13, 8)):

        def body(i):
            return (
                "🙂"
                + str(i)
                + "第一处"
                + ("甲" * 217 + "。" + "乙" * 200 + "。" + "丙" * 120 if not i else "某段" * 37)
            )

        (directory / f"长稿{n}.txt").write_text(
            "\n".join(f"说话人 {n} 00:{i // 60:02d}:{i % 60:02d}\n" + body(i) for i in range(size)),
            encoding="utf8",
        )
    files = ledger.open(ctx)["files"]
    selected = [f for f in files if f["rel_path"].startswith("长稿")]
    run = ledger.create(dict(ctx, sources=selected))
    b = dict(ctx, run_id=run["run_id"])
    snap = run["snapshot"]
    assert list(snap["units"])[:13] == [f"S1.{i}" for i in range(13)]
    client = transport.Client("codex", "synthetic", "dummy")
    menu = {"menu": [["S1.93@0", "S3.7@0"]]}
    plan = agent.Plan(b, client, snap, menu, [])
    grant = plan.preview()
    assert grant["units"] == 115 and grant["discovery"] > 3
    assert (
        sum(grant["fragments"].values())
        == grant["chars"]
        == sum(len(t["text"]) for t in snap["units"].values())
    )
    assert 200 < grant["fragments"]["S1.0@0"] < 420
    assert any(set(menu["menu"][0]) <= set(pkt.entries) for pkt in plan.pending())
    assert all(
        len(p.entries) <= 32 and sum(len(plan.parts[k]["text"]) for k in p.entries) <= 5600
        for p in plan.pending()
    )
    first = plan.pending()[0]
    out, _ = first.parse(json.dumps(dict(seen=list(first.refs), request_pairs=[])))
    resumed = agent.Plan(
        b,
        client,
        snap,
        menu,
        [dict(out, key=first.key, type="batch", signature=plan.signature, batch_id="fake", attempt="first")],
    )
    assert resumed.preview()["discovery"] == grant["discovery"] - 1
    while resumed.pending():
        pkt = resumed.pending()[0]
        assert len({snap["units"][resumed.parts[i]["id"]]["source"] for i in pkt.entries}) >= 2
        out, _ = pkt.parse(json.dumps(dict(seen=list(pkt.refs), request_pairs=[])))
        resumed.apply(dict(out, key=pkt.key))
    assert resumed.seen == set(plan.parts)
    anchor = next(k for k in plan.parts if k.startswith("S1.0@") and plan.parts[k]["offset"])
    e = first.anchor(anchor, "乙乙", 0)
    assert e["start"] == grant["fragments"]["S1.0@0"]


def test_preview_not_valid_after_change_or_library_switch(api_fixture, fixture):
    c, b, m = api_fixture
    ticket = send(c, "preview", b)["ticket"]
    assert not c.post(
        "/api/consistency/start",
        json=dict(b, confirmed=True, ticket=ticket),
        headers={"X-PaperRAG-Library": "new-root"},
    ).is_success
    fixture[1].handle("unconfirm", fixture[4]["甲"])
    send(c, "start", b, bad=True, confirmed=True, ticket=ticket)
    assert not m.requests


def test_local_date_and_event_cues():
    from paper_rag.consistency import native

    assert native._date("前年六月十二日", "2024-12-20") == (2022, 6, 12)
    assert native._date("去年", "") is None
    assert native._date("2021年到2023年", "") is None
    assert native._date("二〇二五年十一月", "") == (2025, 11, None)

    def kinds(a, b):
        src = {"date": "", "group": "G"}
        return {
            k
            for k, _ in native._suggest(
                a, b, src, src, native._grams(a) & native._grams(b), False, False, 0.89
            )
        }

    assert "T" not in kinds("河东的泵站是2018年签约。", "河东的泵站是2022年竣工。")
    assert "T" in kinds("河东的泵站是2018年竣工。", "河东的泵站是2022年竣工。")
    assert "C" not in kinds("第一轮投票七个人参加。", "第一轮投票7个人参加。")
    assert "C" not in kinds("我没有见过票据。", "我家里还放着票据。")
    assert "C" in kinds("河东的申请户全都领了钱。", "河东有一户申请后没领到钱。")


def test_negative_review_and_overlapping_evidence_retain_both_sides(api_fixture, fixture):
    c, b, m = api_fixture
    run(c, b)
    before = wait(c, b)
    m.negative = True
    other = dict(b, mode="union")
    run(c, other)
    after = wait(c, b)
    assert {p["id"] for p in before["pairs"]} == {p["id"] for p in after["pairs"]}
    targeted = [p for p in after["pairs"] if any(o["actor"].startswith("synthetic") for o in p["opinions"])]
    assert len(targeted) == 2
    assert all(p["disagreement"] and p["checks"][0]["kind"] == "N" for p in targeted)
    assert after["coverage"][-1]["negative"] >= 2
    page = offline.html(send(c, "export", b, confirmed=True))
    assert "未提示" in page and "分歧" in page
    assert set(after["coverage"][-1]["unseen"]) == {"S4.0"}
    assert not any("县医院" in str(r) for r in m.requests)


def test_offline_command_from_json(fixture, tmp_path):
    import subprocess
    import sys

    ledger = fixture[0]
    b, data = start(fixture)
    add(fixture, b, data)
    snapshot = ledger.handle("export", dict(b, confirmed=True))
    path = tmp_path / "comparison.json"
    path.write_text(json.dumps(snapshot), encoding="utf8")
    out = path.with_suffix(".html")
    cmd = [sys.executable, "-m", "paper_rag.consistency", str(path), "--out", str(out)]
    subprocess.run(cmd, check=True, capture_output=True)
    assert out.read_text(encoding="utf8") == offline.html(snapshot)
    assert subprocess.run(cmd, capture_output=True).returncode != 0


def test_transitive_source_group_exclusion_and_draft_change(fixture):
    ledger, c, ctx, files, refs = fixture
    src = [
        dict(files[n], group=g)
        for n, g in (("乙", "录音A"), ("甲", "录音B"), ("备份", "录音B"), ("丙", "录音B"))
    ]
    with pytest.raises(InputProblem):
        ledger.create(dict(ctx, sources=src))
    b, r = start(fixture)
    d = c.handle("open", refs["甲"])
    c.handle(
        "propose",
        dict(
            refs["甲"],
            segment_id=d["segments"][0]["id"],
            type="text",
            original="我说",
            suggestion="我讲",
            target="corrected",
        ),
    )
    q = c.handle("open", refs["甲"])["proposals"][-1]
    c.handle("decide", dict(refs["甲"], id=q["id"], status="approved"))
    assert next(f for f in ledger.open(ctx)["files"] if f["rel_path"] == "甲.txt")["dirty"]
    assert not ledger.get(b)["stale"]
    assert ledger.get(b)["snapshot"]["units"]["S1.0"]["text"] == FIRST
    c.handle("confirm", refs["甲"])
    assert set(ledger.get(b)["stale"]) == {"S1"}


def test_no_results_replays_counts_without_disclosing_the_transcript(fixture):
    ledger, core, ctx, files, _ = fixture
    path = core._project(ctx["project"])
    docs = []
    for name, line in (("雨", "窗外刚下过雨。"), ("书", "第二册已经借完了。")):
        (path / (name + ".txt")).write_text(line, encoding="utf8")
        docs.append(name + ".txt")
    selected = [f for f in ledger.open(ctx)["files"] if f["rel_path"] in docs]
    r = ledger.create(dict(ctx, sources=selected))
    assert not r["pairs"]
    b = dict(ctx, confirmed=True, run_id=r["run_id"])
    pack = ledger.handle("export", b)
    assert "未产生" in offline.html(pack) and "窗外" not in json.dumps(pack, ensure_ascii=False)
    (path / docs[0]).unlink()
    with pytest.raises(InputProblem):
        ledger.handle("export", b)


def test_new_timeline_parser_does_not_rewrite_or_reuse_old_confirmation(fixture, monkeypatch):
    from paper_rag import review_text

    ledger, c, ctx, files, refs = fixture
    root = c._project("Alpha")
    names = ("周岚", "AC")
    lines = []
    for clock in ("00:11", "23:17", "58:39", "01:01:13", "01:07:59"):
        for name in names:
            lines.extend([name + "  " + clock, "这段是测试发言。"])
    path = root / "跨小时复访.txt"
    raw = "\n".join(lines).encode()
    path.write_bytes(raw)
    # Simulate a version saved by the prior parser. An upgrade may never silently
    # move a previously approved speaker, clock or quote to a new paragraph.
    ctx2 = dict(project=ctx["project"], rel_path=path.name)
    with monkeypatch.context() as m:
        m.setattr(review_text, "_short_cue_lines", lambda lines: {})
        doc = c.handle("open", ctx2)
        ref = dict(ctx2, version=doc["version"])
        pub = c.handle("confirm", ref)["published_id"]
        old = c._record(ctx["project"], path.name)
        progress = json.loads(old["progress_json"])
        progress["clock_parser"] = 2
        with c.db:
            c.db.execute(
                "UPDATE review_documents SET progress_json=? WHERE id=?", (json.dumps(progress), old["id"])
            )
    assert c.handle("open", ref)["clock_repair"]
    item = next(r for r in ledger.open(ctx)["files"] if r["rel_path"] == path.name)
    assert item["clock_repair"] and item["stale"]
    with pytest.raises(InputProblem):
        c.published(ctx["project"], path.name)
    assert c._record(ctx["project"], path.name)["published_id"] == pub
    c.handle("rebase", ref)
    new = c.handle("open", ctx2)
    assert not new["confirmed"] and new["version"] != doc["version"]
    assert path.read_bytes() == raw
    assert [z["speaker"] for z in new["segments"]] == list(names) * 5
    assert all(z["original"] == "这段是测试发言。" for z in new["segments"])


def test_mixed_short_and_full_docx_clocks_require_multiple_ordered_cues(tmp_path):
    from docx import Document

    from paper_rag.review_text import parse_turns

    doc = Document()
    for stamp in ("02:14", "07:28", "55:00", "01:02:12", "01:33:00"):
        doc.add_paragraph("小戴  " + stamp)
        doc.add_paragraph("几点上班？我说的是 8:30。")
    for line in ("钟楼 08:30", "答：08:30", "小戴：11:10开始。", "小戴 12:10起床"):
        doc.add_paragraph(line)
    path = tmp_path / "a.docx"
    doc.save(path)
    rows = parse_turns(path)
    assert [r["start"] for r in rows[:5]] == [134, 448, 3300, 3732, 5580]
    assert [r["line_start"] for r in rows[:5]] == [1, 3, 5, 7, 9]
    assert all("8:30" in r["original"] for r in rows[:5])
    assert all(r["start"] is None for r in rows[5:])
    assert rows[5]["original"] == "钟楼 08:30"
    path = tmp_path / "counter.txt"
    path.write_text(
        "\n".join("用户甲 " + t + "\n内容" for t in ["01:20", "09:00", "00:05", "01:21:03", "01:24:01"]),
        encoding="utf8",
    )
    assert parse_turns(path)[0]["original"] == "用户甲 01:20"


def test_no_conflict_for_same_name_different_roles_and_satisfied_policy_bounds():
    from paper_rag.consistency.native import _grams, _suggest

    def tags(a, b, policy=False):
        first = {"date": "", "group": "X"}
        second = {"date": "", "group": "" if policy else "Y"}
        return {k for k, _ in _suggest(a, b, first, second, _grams(a) & _grams(b), False, False, 0.91)}

    assert not tags("桥头的会计梁冬是2001年入职。", "新镇的教师梁冬是2011年入职。")
    assert not tags("北区的叶松同名，我说的叶松没出席。", "那位叶松出席了。")
    assert "T" in tags("桥头的会计梁冬是2001年入职。", "桥头的会计梁冬是2011年入职。")
    assert not tags("粮仓实际清点了四次。", "粮仓每周必须至少清点三次。", True)
    assert "R" in tags("粮仓本周清点过两次。", "粮仓每周必须至少清点三次。", True)
    assert not tags("保管费实际每人收取3元。", "保管费每人不得多于五元。", True)
    assert "R" in tags("保管费实际每人收取8元。", "保管费每人不得多于五元。", True)
    assert "C" in tags("小楠道全线长四公里。", "小楠道全线长五公里。")
    assert "C" not in tags("小楠道全线长四公里。", "小楠道全线长4公里。")
