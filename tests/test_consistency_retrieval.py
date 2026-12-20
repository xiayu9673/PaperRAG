"""Fictional independent coverage checks. Does not use accounts or the user's database."""

import json
import os
from copy import deepcopy
from threading import Event

import pytest
from starlette.testclient import TestClient

from paper_rag import backup
from paper_rag.config import set_llm_config
from paper_rag.consistency import offline, scope
from paper_rag.consistency.ledger import Ledger
from paper_rag.evidence_store import fingerprint
from paper_rag.feedback import InputProblem
from paper_rag.web_server import create_app
from tests.test_consistency import add, send, start, wait
from tests.test_consistency import fixture as fixture  # noqa: PLC0414
from tests.test_consistency_support import pair


def test_record_resolve_withdraw_and_export(fixture):
    ledger = fixture[0]
    b, r = start(fixture)
    pid = add(fixture, b, r)["pair_id"]
    scope0 = dict(b, pair_id=pid, basis_revision=0, gap_revision=0)

    def cmd(action, **opts):
        return ledger.handle(action, dict(scope0, **opts))

    request = {
        "side": "L",
        "cause": "not_found",
        "purpose": "measure",
        "required": True,
        "note": "仅本机保留的口径备注",
    }
    p = pair(cmd("gap", **request)["report"], pid)
    assert p["gap_blocked"] and p["gap_revision"] == 1
    g = p["gaps"][0]
    assert g["target"] == "S1.0"
    with pytest.raises(InputProblem):
        cmd("gap", **request)
    scope0.update(gap_revision=1)
    with pytest.raises(InputProblem):
        cmd("decision", choice="conflict", revision=0, note="没有依据")
    opts = {"target": "S1.0", "purpose": "measure", "anchor": scope.end(r["snapshot"], "S1.1", "没有选取")}
    ref = pair(cmd("attach", **opts)["report"], pid)["supports"][0]
    scope0.update(basis_revision=1)
    p = pair(cmd("satisfy", support_id=ref["id"], gap_id=g["gap_id"])["report"], pid)
    assert not p["gap_blocked"] and p["gaps"][0]["status"] == "resolved"
    scope0.update(gap_revision=2)
    with pytest.raises(InputProblem):
        cmd("decision", choice="conflict", revision=0, depends=[], note="无引")
    p = pair(cmd("decision", choice="conflict", revision=0, note="只看这条依据")["report"], pid)
    assert p["decision"]
    p = pair(cmd("withdraw", support_id=ref["id"])["report"], pid)
    assert p["gaps"][0]["status"] == "stale" and p["gap_blocked"] and p["must_review"]
    scope0.update(basis_revision=2)
    with pytest.raises(InputProblem):
        cmd("promote", confirmed=True, revision=1, title="不能沿用", reason="已撤回")
    cmd("attach", **opts)
    scope0.update(basis_revision=3)
    p = pair(Ledger(ledger.core).get(b), pid)
    assert p["gap_blocked"] and p["must_review"]
    pack = cmd("export", confirmed=True)
    assert "仅本机" not in json.dumps(pack, ensure_ascii=False) and "口径与单位" in offline.html(pack)
    changed = deepcopy(pack)
    pair(changed["report"], pid)["gaps"][0]["target"] = "S2.0"
    changed["checksum"] = fingerprint({"format": pack["format"], "report": changed["report"]})
    with pytest.raises(InputProblem):
        offline.restore(changed)
    p = pair(cmd("retract", gap_id=g["gap_id"])["report"], pid)
    assert p["gaps"][0]["status"] == "withdrawn" and p["must_review"]
    with pytest.raises(InputProblem):
        cmd("satisfy", gap_revision=3, primary=True, resolution="主句充分", gap_id=g["gap_id"])


def test_old_source_bytes_do_not_revive_a_version(fixture):
    ledger, c, _, files, _ = fixture
    b, r = start(fixture)
    pid = add(fixture, b, r)["pair_id"]
    path = c._project("Alpha") / files["甲"]["rel_path"]
    raw = path.read_bytes()
    stamp = path.stat()
    path.write_bytes(raw.replace("没".encode(), "未".encode()))
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert pair(ledger.get(b), pid)["stale"]
    path.write_bytes(raw)
    assert pair(Ledger(c).get(b), pid)["stale"]
    with pytest.raises(InputProblem):
        ledger.handle("locate", dict(b, pair_id=pid))


class Reply:
    def __init__(self):
        self.calls = []
        self.kind = "U"
        self.use = []
        self.short = {}
        self.hold = Event()
        self.hold.set()

    def __call__(self, **payload):
        m = payload["messages"]
        self.calls.append(m)
        d = json.loads(m[1]["content"])
        self.hold.wait(timeout=8)
        refs = {k: v for k, _, _, v in d["rows"]}
        return json.dumps(
            {
                "kind": self.kind,
                "reason": "需要核对定义",
                "main": [d["main"][side][1] for side in "LR"],
                "used": [[q, self.short.get(q, refs.get(q, "未提供"))] for q in self.use],
                "gap": ["R", "stage", "search"] if self.kind == "U" else [],
            },
            ensure_ascii=False,
        )


@pytest.fixture
def flow(fixture, tmp_path):
    ledger, _core, _ctx, _files, _ = fixture
    b, r = start(fixture)
    pid = add(fixture, b, r)["pair_id"]
    fake = Reply()
    price = {"model": "fixture", "provider": "openai_compatible", "base_url": "https://fake.invalid/v1"}
    set_llm_config(ledger.engine.config.config_path, **price, api_key="irrelevant")
    app = create_app(
        engine=ledger.engine, llm_transport_override=fake, privacy_root_override=tmp_path / "vault"
    )
    with TestClient(app, headers={"X-PaperRAG-Library": backup.workspace(ledger.engine.config)}) as client:
        assert client.post(
            "/api/review/job_price", json=dict(price, input=1, output=2, currency="CNY")
        ).is_success
        try:
            yield (
                client,
                dict(
                    b,
                    pair_id=pid,
                    basis_revision=0,
                    gap_revision=0,
                    client="api",
                    mode="local",
                    reading="excerpt",
                    protocol="focus-2",
                ),
                fake,
            )
        finally:
            fake.hold.set()


def launch(c, b, grant=None):
    grant = grant or send(c, "preview", b)
    send(c, "start", b, ticket=grant["ticket"], version=grant["version"], confirmed=True)
    return grant


def test_limited_full_and_independent_authorizations(flow):
    c, b, fake = flow
    catalog = send(c, "suggest", b)
    assert {r["target"] for r in catalog["options"]} == {"S1.0", "S2.0"}
    first = dict(b, catalog_id=catalog["id"], candidate_ids=[0])
    grant = send(c, "preview", first)
    assert grant["requests"] == 1 and grant["units"] == 3
    d = json.loads(grant["messages"][1]["content"])
    assert len(d["rows"]) == 1 and "县医院" not in str(d) and "Alpha" not in str(d)
    assert not fake.calls
    send(
        c,
        "start",
        first,
        bad=True,
        ticket=grant["ticket"],
        confirmed=True,
        version=grant["version"],
        candidate_ids=[1],
    )
    assert not fake.calls
    fake.use = ["b1"]
    grant = launch(c, first)
    r = wait(c, first)
    p = pair(r, b["pair_id"])
    assert r["log"][-1]["status"] == "done", r["log"][-1]
    assert len(fake.calls) == 1 and fake.calls[0] == grant["messages"]
    assert p["opinions"][-1]["gap"]["request"] and p["opinions"][-1]["proposals"]
    assert not p["supports"]
    assert p["readings"][0]["verified"] and p["readings"][0]["cited"] == 1
    assert "没有选取的字句" not in json.dumps(send(c, "export", b, confirmed=True), ensure_ascii=False)
    send(c, "start", first, bad=True, ticket=grant["ticket"], version=grant["version"], confirmed=True)
    previous = p["readings"][0]["id"]
    more = send(c, "suggest", b, previous=previous, more=True, side="R", purpose="stage")
    assert len(more["options"]) == 1
    again = dict(b, previous=previous, catalog_id=more["id"], candidate_ids=[0])
    preview = send(c, "preview", again)
    assert preview["more"] and len(json.loads(preview["messages"][1]["content"])["rows"]) == 2
    assert len(fake.calls) == 1
    launch(c, again, preview)
    r = wait(c, b)
    assert len(pair(r, b["pair_id"])["readings"]) == 2
    send(c, "preview", again, bad=True)
    full = dict(b, reading="full")
    grant = send(c, "preview", full)
    assert grant["units"] == 4 and "县医院" not in str(grant["messages"])
    fake.use = []
    launch(c, full, grant)
    assert wait(c, b)["log"][-1]["status"] == "done"
    assert len(fake.calls) == 3 and all("需要核对定义" not in str(m) for m in fake.calls)


def test_gap_and_malformed_receipts(flow):
    c, b, fake = flow
    fake.kind = "T"
    preview = send(c, "preview", b)
    req = send(c, "gap", b, cause="insufficient", purpose="date", required=True, side="R", note="本机备注")
    send(c, "start", b, ticket=preview["ticket"], version=preview["version"], confirmed=True, bad=True)
    assert not fake.calls
    b.update(gap_revision=1)
    a = launch(c, b)
    p = pair(wait(c, b), b["pair_id"])
    assert "本机备注" not in str(a["messages"])
    assert a["blocked"] and p["opinions"][-1]["reported_kind"] == "T" and p["opinions"][-1]["kind"] == "U"
    fake.use = ["fake"]
    launch(c, b)
    r = wait(c, b)
    assert r["log"][-1]["status"] == "error"
    assert not pair(r, b["pair_id"])["readings"][-1]["verified"]
    assert len(fake.calls) == 2
    assert req["report"]["summary"]["missing"] >= 1


def test_semantic_dissent_separate_from_missing(flow):
    c, b, fake = flow
    fake.kind = "T"
    launch(c, b)
    p = pair(wait(c, b), b["pair_id"])
    x = p["opinions"][-1]
    assert x["reported_kind"] == "T" and not x["incomplete"]
    assert "semantic_disagreement" in x


def test_projection_and_approval_revocation(flow, fixture):
    from paper_rag.privacy.service import Board
    from tests.test_privacy import SECRET, Work

    c, b, fake = flow
    _ledger, core, _, _, _ = fixture
    root = core.engine.config.config_path.parent / "vault"
    w = Work(Board(core, root=root))
    w.add("甲乙")
    doc, other = w.data["docs"]
    w.mark(doc, 8, 11)
    for i in (doc, other):
        w.approve(i)
    payload = {k: b[k] for k in ("project", "space_id", "generation")}
    res = c.post(
        "/api/privacy/unlock",
        headers={"origin": "http://127.0.0.1", "host": "127.0.0.1"},
        json=dict(payload, secret=SECRET, create=False, mode="password"),
    )
    assert res.is_success, res.text[:100]
    protected = dict(b, projected=True, privacy_session=res.json()["session"])
    send(c, "preview", b, bad=True, projected=True)
    g = send(c, "preview", protected)
    body = g["messages"]
    assert "没领过" not in str(body) and "〔人物" in str(body) and SECRET not in str(body)
    launch(c, protected, g)
    p = pair(wait(c, b), b["pair_id"])
    assert p["opinions"][-1]["witness"][0]["exact"] == "没领过" and not p["readings"][-1]["invalid"]
    other_grant = send(c, "preview", protected)
    w.ask("undo")
    send(
        c,
        "start",
        protected,
        ticket=other_grant["ticket"],
        version=other_grant["version"],
        confirmed=True,
        bad=True,
    )
    p = pair(send(c, "get", b), b["pair_id"])
    assert p["readings"][-1]["invalid"] and p["opinions"][-1]["invalid"]
    assert len(fake.calls) == 1


def test_inflight_and_exactly_one_grant(flow):
    import time

    c, b, fake = flow
    fake.hold.clear()
    try:
        grant = launch(c, b)
        for _ in range(100):
            if fake.calls:
                break
            time.sleep(0.025)
        assert len(fake.calls) == 1
        send(c, "gap", b, purpose="stage", side="R", cause="not_found", required=True)
        fake.hold.set()
        result = wait(c, b)
        assert result["log"][-1]["status"] == "error"
        item = pair(result, b["pair_id"])
        assert item["gap_blocked"] and not any(r["verified"] for r in item["readings"])
        assert not any(o.get("protocol") == "focus-2" for o in item["opinions"])
        send(c, "start", b, ticket=grant["ticket"], version=grant["version"], confirmed=True, bad=True)
    finally:
        fake.hold.set()


def test_side_quota_long_ranges_and_deduplication():
    from paper_rag.consistency import retrieval

    long = "丙" * 415 + "。" + "丙" * 25 + "。"
    lines = [
        ["桥洞第一次投入使用是2014年。", "该桥洞的首次投入使用指的是内部试用。"]
        + ["该桥洞的首次投入使用指的是内部试用。"] * 8
        + ["路上很热。"] * 56
        + ["桥洞首次投入使用指的是第一次正式营业。", long],
        ["桥洞第一次投入使用是2017年。", "其他的事。"]
        + ["闲话。"] * 43
        + [
            "这里说的桥洞投入使用，专指行人能通行。",
            "桥洞的使用不是指行人能通行。",
            "只在未获准的片段里出现的桥洞介绍。",
        ],
    ]
    snap = {"sources": {}, "units": {}}
    for ix, values in enumerate(lines):
        source = f"S{ix}"
        snap["sources"][source] = {"units": [], "group": source, "rev": "fixed"}
        for j, t in enumerate(values):
            key = f"{source}.{j}"
            snap["units"][key] = {"text": t, "unit": j, "source": source}
            snap["sources"][source]["units"].append(key)
    ends = [scope.end(snap, f"S{i}.0", v[0]) for i, v in enumerate(lines)]
    idx = retrieval.LocalIndex(None)
    permitted = set(snap["units"]) - {"S1.47"}
    ranked = idx.search(snap, ends, identity="test", allowed=permitted)
    items = ranked["options"]
    assert all(0 < sum(r["side"] == s for r in items) <= 3 for s in "LR")
    assert all(r["id"] in permitted for r in items)
    assert len({r["exact"] for r in items}) == len(items)
    assert any(r["distance"] > 40 and r["side"] == "R" for r in items)
    assert list(retrieval.chunks(long)) == [(0, 416), (416, len(long))]
    for a, b in (
        ("三户各领两箱", "三户各领三箱"),
        ("领到钱了", "没有领到钱了"),
        ("五月试车", "五月正式营业"),
    ):
        assert not retrieval.duplicate(a, b)
    assert retrieval.duplicate("我说过，五月试车。", "我说过五月试车")
    assert retrieval.duplicate("我说过，呃，五月试车。", "我说过五月试车")
    assert not retrieval.duplicate("李红" + long, "李虹" + long)
    assert not retrieval.duplicate("每月3.5元", "每月35元")
    next_left = idx.search(
        snap,
        ends,
        identity="test",
        side="L",
        more=True,
        allowed=permitted,
        excluded=[scope.end(snap, "S0.1", lines[0][1])],
    )
    assert next_left["summary"][0]["duplicates"] >= 8
    assert not any(opt["exact"] == lines[0][1] for opt in next_left["options"])
    assert any("正式营业" in opt["exact"] for opt in next_left["options"])
    subset = idx.search(
        snap,
        ends,
        identity="test",
        side="R",
        purpose="stage",
        more=True,
        allowed=permitted,
        excluded=[{k: r[k] for k in ("id", "start", "stop")} for r in items],
    )
    assert not {x["id"] for x in subset["options"]} & {r["id"] for r in items}


def test_policy_version_and_projected_scope_guards(flow, fixture):
    c, b, fake = flow
    ledger = fixture[0]
    report = send(c, "get", b)
    a = scope.end(report["snapshot"], "S4.0", "县医院")
    link = send(c, "attach", b, target="S1.0", purpose="scope", anchor=a, required=True)
    ref = pair(link["report"], b["pair_id"])["supports"][0]
    b.update(basis_revision=1)
    authorized = dict(b, support_ids=[ref["id"]])
    send(c, "preview", authorized, bad=True)
    allowed = send(c, "preview", authorized, policy=True)
    assert "县医院" in str(allowed["messages"]) and "卫生院" not in str(allowed["messages"])
    # An explicitly omitted requirement must remain absent from the model payload.
    fake.kind = "N"
    p = launch(c, b)
    assert "县医院" not in str(p["messages"]) and p["blocked"][0]["cause"] == "permission"
    out = pair(wait(c, b), b["pair_id"])["opinions"][-1]
    assert out["kind"] == "U" and out["reported_kind"] == "N"
    for params in (
        {"project": "Beta"},
        {"reading": "full", "projected": True},
        {"protocol": "cited-1", "projected": True},
    ):
        send(c, "preview", b, bad=True, **params)
    assert len(fake.calls) == 1 and not ledger.engine.config.mounted_primary_projects


def test_exact_scope_and_optional_revocation(flow):
    c, b, fake = flow
    a = send(c, "get", b)["snapshot"]
    refs = []
    for i in (1, 2):
        x = send(
            c,
            "attach",
            b,
            target=f"S{i}.0",
            purpose="stage",
            required=False,
            anchor=scope.end(a, f"S{i}.1", "没有选取"),
        )
        b["basis_revision"] += 1
        refs.append(pair(x["report"], b["pair_id"])["supports"][-1]["id"])
    fake.use = ["b1"]
    grant = launch(c, dict(b, support_ids=refs))
    wait(c, b)
    assert "字句" not in str(grant["messages"])
    item = pair(send(c, "withdraw", b, support_id=refs[1])["report"], b["pair_id"])
    assert not item["opinions"][-1].get("invalid")
    b["basis_revision"] += 1
    item = pair(send(c, "withdraw", b, support_id=refs[0])["report"], b["pair_id"])
    assert item["opinions"][-1]["invalid"]
    assert len(fake.calls) == 1


def test_full_limit_rejects_without_silent_truncation(flow, monkeypatch):
    from paper_rag.consistency import focused

    c, b, fake = flow
    n = send(c, "preview", b, reading="full")
    assert all(r["code"] in ("L", "R") or r["code"].startswith("b") for r in n["positions"])
    monkeypatch.setattr(focused, "MAX_CHARS", n["chars"] - 1)
    send(c, "preview", b, reading="full", bad=True)
    assert not fake.calls


def test_direct_stale_request_blocks_rollback(fixture):
    ledger, c, _, files, _ = fixture
    b, r = start(fixture)
    pid = add(fixture, b, r)["pair_id"]
    file = c._project("Alpha") / files["乙"]["rel_path"]
    old = file.read_bytes()
    file.write_bytes(old.replace("两次".encode(), "三次".encode()))
    with pytest.raises(InputProblem):
        ledger.handle("suggest", dict(b, pair_id=pid))
    file.write_bytes(old)
    assert pair(Ledger(c).get(b), pid)["stale"]


def test_candidate_identity_foreign_and_too_many_refs(flow):
    c, b, fake = flow
    original = send(c, "suggest", b)
    for change in (
        {"candidate_ids": [12]},
        {"candidate_ids": [-1]},
        {"candidate_ids": [1, 1]},
        {"candidate_ids": [True]},
        {"candidate_ids": [0], "reading": "full"},
    ):
        send(c, "preview", dict(b, catalog_id=original["id"]), bad=True, **change)
    report = send(c, "get", b)
    for i, (key, part, target) in enumerate(
        [("S1.1", "没有", "S1.0"), ("S1.1", "选取", "S1.0"), ("S2.1", "字句", "S2.0")]
    ):
        send(
            c,
            "attach",
            b,
            anchor=scope.end(report["snapshot"], key, part),
            target=target,
            purpose="question",
            required=True,
        )
        b["basis_revision"] = i + 1
    send(c, "preview", b, catalog_id=original["id"], candidate_ids=[0], bad=True)
    x = pair(send(c, "get", b), b["pair_id"])
    params = dict(b, support_ids=[s["id"] for s in x["supports"]])
    grant = send(c, "preview", params)
    assert grant["blocked"][0]["cause"] == "limit"
    fake.use = ["b1", "b2"]
    fake.kind = "N"
    launch(c, params, grant)
    out = pair(wait(c, b), b["pair_id"])
    assert out["opinions"][-1]["gap"]["cause"] == "limit" and out["opinions"][-1]["kind"] == "U"
    assert out["readings"][-1]["used"] == ["b1", "b2"]
    fake.use = ["b1", "b2", "b3"]
    launch(c, params)
    assert wait(c, b)["log"][-1]["status"] == "error"


def test_reject_context_and_duplicate_citations(flow):
    c, b, fake = flow
    full = dict(b, reading="full")
    preview = send(c, "preview", full)
    ctx = json.loads(preview["messages"][1]["content"])["rows"]
    fake.use = [v[0] for v in ctx if v[2].endswith("主句所在段，仅供理解")]
    assert fake.use
    launch(c, full, preview)
    assert wait(c, b)["log"][-1]["status"] == "error"
    fake.use = ["b2", "b2"]
    launch(c, full)
    assert wait(c, b)["log"][-1]["status"] == "error"


def test_non_bmp_range_translation_and_partial_mask_rejection():
    from paper_rag.consistency import focused

    raw = "🙂阿青和小程不同人。"
    changed = "🙂〔甲〕和小程不同人。"
    row = {
        "text": raw,
        "copy": changed,
        "approved": True,
        "omit": False,
        "copy_map": [
            {"start": 0, "stop": 1, "begin": 0, "end": 1, "changed": False},
            {"start": 1, "stop": 3, "begin": 1, "end": 4, "changed": True},
            {"start": 3, "stop": len(raw), "begin": 4, "end": len(changed), "changed": False},
        ],
    }
    payload, table = focused.project_segment(raw, row, 0, len(raw))
    snap = {"units": {"S1.2": {"text": raw}}}
    part = {"id": "S1.2", "text": payload, "map": table}
    assert focused.quote(snap, part, "〔甲〕和小程")["exact"] == "阿青和小程"
    assert focused.quote(snap, part, ["小程", 5])["start"] == 4
    with pytest.raises(InputProblem):
        focused.quote(snap, part, "甲")
    with pytest.raises(InputProblem):
        focused.project_segment(raw, row, 2, 5)
    with pytest.raises(InputProblem):
        focused.project_segment(raw, dict(row, omit=True), 0, 1)


def test_two_manual_citations_from_one_side(flow):
    c, b, fake = flow
    snap = send(c, "get", b)["snapshot"]
    for part in ["没有选取", "字句"]:
        change = send(
            c,
            "attach",
            b,
            target="S1.0",
            purpose="question",
            required=True,
            anchor=scope.end(snap, "S1.1", part),
        )
        b["basis_revision"] += 1
    refs = [s["id"] for s in pair(change["report"], b["pair_id"])["supports"]]
    fake.use = ["b1", "b2"]
    grant = launch(c, dict(b, support_ids=refs))
    rows = json.loads(grant["messages"][1]["content"])["rows"]
    assert [row[1] for row in rows] == ["L", "L"]
    p = pair(wait(c, b), b["pair_id"])
    assert p["readings"][-1]["cited"] == 2
    op = p["opinions"][-1]
    assert set(op["depends"]) == set(refs) and not op["proposals"]
    assert not op["blocks"]
    fake.kind = "N"
    fake.short["b1"] = "没有"
    launch(c, dict(b, support_ids=refs))
    op = pair(wait(c, b), b["pair_id"])["opinions"][-1]
    assert op["kind"] == "U" and op["gap"]["cause"] == "insufficient"


def test_primary_can_resolve_and_retract_without_reuse(flow):
    c, b, _ = flow
    p = pair(
        send(c, "gap", b, side="R", purpose="date", cause="insufficient", required=True)["report"],
        b["pair_id"],
    )
    g = p["gaps"][0]["gap_id"]
    b["gap_revision"] = 1
    send(c, "satisfy", b, primary=True, gap_id=g, bad=True)
    p = pair(send(c, "satisfy", b, primary=True, gap_id=g, resolution="主句已有日期")["report"], b["pair_id"])
    assert not p["gap_blocked"] and p["gaps"][0]["status"] == "resolved"
    b["gap_revision"] = 2
    p = pair(send(c, "retract", b, gap_id=g)["report"], b["pair_id"])
    assert p["gaps"][0]["status"] == "withdrawn" and not p["gap_blocked"]


def test_reject_short_quote_without_negation_or_full_number():
    from paper_rag.consistency import focused

    raw = "他没有在2021年提交，不超过50人。"
    payload, table = focused.project_segment(raw, None, 0, len(raw))
    snap = {"units": {"S1.2": {"text": raw}}}
    part = {"id": "S1.2", "text": payload, "map": table}
    for q in ("在2021年提交", "50人", "202", "021年", ["21", 6]):
        with pytest.raises(InputProblem):
            focused.quote(snap, part, q)
    assert focused.quote(snap, part, "没有在2021年提交")["exact"] == "没有在2021年提交"


def test_expired_grant_and_legacy_projection_refused(flow, monkeypatch):
    from types import SimpleNamespace

    from paper_rag.consistency import service

    c, b, fake = flow
    send(c, "preview", b, protocol="cited-1", projected=True, bad=True)
    send(c, "preview", b, protocol="cited-1", privacy_session="never-copy", bad=True)
    send(c, "preview", b, project="Beta", bad=True)
    grant = send(c, "preview", b)
    with monkeypatch.context() as m:
        now = service.time.monotonic()
        m.setattr(service, "time", SimpleNamespace(monotonic=lambda: now + 301))
        send(c, "start", b, confirmed=True, ticket=grant["ticket"], version=grant["version"], bad=True)
    assert not fake.calls
