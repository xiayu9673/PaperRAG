"""Isolated v2 support lifecycle, role/event checks and limited agent review."""

from __future__ import annotations

import json
import os
import time
from copy import deepcopy
from threading import Event

import pytest
from starlette.testclient import TestClient

from paper_rag import backup
from paper_rag.config import set_llm_config
from paper_rag.consistency import agent, comparison, offline, review, scope
from paper_rag.consistency.ledger import Ledger
from paper_rag.evidence_store import fingerprint
from paper_rag.feedback import InputProblem
from paper_rag.review_eval import transport
from paper_rag.web_server import create_app
from tests.test_consistency import FIRST, add, run, send, start, wait
from tests.test_consistency import fixture as fixture


def pair(report, pid):
    return next(x for x in report["pairs"] if x["id"] == pid)


def linked(f, source="S4.0", quote="县医院"):
    b, r = start(f)
    v = dict(b, pair_id=add(f, b, r)["pair_id"])
    e = scope.end(r["snapshot"], source, quote)
    req = dict(v, basis_revision=0, anchor=e, target="S1.0", purpose="scope")
    res = f[0].handle("attach", req)
    item = pair(res["report"], v["pair_id"])
    return dict(v, basis_revision=1), item, item["supports"][0]


def test_pending_withdrawal_and_independent_approval(fixture):
    ledger, c, ctx, files, refs = fixture
    v, it, r = linked(fixture)
    assert r["binding"]["source"] == "S4" and r["target"] == "S1.0"
    assert ledger.handle("locate", dict(v, support_id=r["id"]))["sides"][0]["source"]["edition"] == "policy"
    ledger.handle("decision", dict(v, choice="verify", note="需要补查", revision=0, depends=[]))
    ledger.handle("decision", dict(v, choice="conflict", note="查过原件", revision=1, depends=[r["id"]]))
    new = ledger.handle("withdraw", dict(v, support_id=r["id"]))["report"]
    current = pair(new, it["id"])
    assert not current["decision"] and current["must_review"] and not current["stale"]
    assert len(current["decisions"]) == 2 and current["decisions"][-1]["invalid"]
    assert not current["decisions"][0].get("invalid")
    with pytest.raises(InputProblem):
        ledger.handle("locate", dict(v, support_id=r["id"]))
    v.update(basis_revision=2, revision=2)
    with pytest.raises(InputProblem):
        ledger.handle("promote", dict(v, confirmed=True, title="题", reason="依据"))
    newer = ledger.handle("decision", dict(v, choice="undo"))["report"]
    assert pair(newer, it["id"])["decision"]["choice"] == "verify"
    ledger.handle("promote", dict(v, revision=3, confirmed=True, title="题", reason="根据两句主引"))
    assert c.db.execute("select count(*) from evidence_items").fetchone()[0] == 2
    assert c.db.execute("select count(*) from evidence_conflicts").fetchone()[0] == 0
    with pytest.raises(InputProblem):
        ledger.handle("decision", dict(v, basis_revision=0, choice="conflict", revision=3, note="test"))


def test_source_loss_preserves_primary_and_independent_opinions(fixture):
    ledger, c, ctx, files, refs = fixture
    v, it, r = linked(fixture)
    ledger.handle("decision", dict(v, choice="verify", note="敏感依据", revision=0, depends=[r["id"]]))
    path = c._project("Alpha") / files["政"]["rel_path"]
    stamp = path.stat()
    path.write_bytes(path.read_bytes().replace("县医院".encode(), "市医院".encode()))
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    it = pair(Ledger(c).get(v), it["id"])
    assert not it["stale"] and it["must_review"] and it["supports"][0]["stale"]
    assert ledger.handle("locate", v)["sides"][0]["proof"]["valid"]
    with pytest.raises(InputProblem):
        ledger.handle("promote", dict(v, revision=1, confirmed=True, title="测试", reason="不能存入"))
    pack = ledger.handle("export", dict(v, confirmed=True, include_supports=True))
    assert "敏感依据" not in json.dumps(pack, ensure_ascii=False) and "县医院" not in offline.html(pack)
    next_report = ledger.handle(
        "decision", dict(v, revision=1, depends=[], choice="compatible", note="仅依赖当前主句")
    )["report"]
    assert pair(next_report, it["id"])["decision"]["choice"] == "compatible"


def test_explicit_export_tampering_and_v1(fixture):
    ledger, c, *_ = fixture
    v, it, r = linked(fixture)
    ledger.handle("decision", dict(v, revision=0, choice="verify", note="附表核验说明"))
    base = dict(v, confirmed=True)
    hidden = ledger.handle("export", base)
    assert "附表核验说明" not in offline.html(hidden)
    full = ledger.handle("export", dict(base, include_supports=True))
    assert "县医院" in offline.html(full) and "附表核验说明" in offline.html(full)
    assert full["format"].endswith("/2")
    for field, value in [("target", "S2.0"), ("purpose", "identity"), ("id", "xxx")]:
        copy = deepcopy(full)
        p = pair(copy["report"], it["id"])
        p["supports"][0][field] = value
        copy["checksum"] = fingerprint(dict(format=copy["format"], report=copy["report"]))
        with pytest.raises(InputProblem):
            offline.restore(copy)
    for typ in ["position", "rev", "unit", "missing"]:
        copy = deepcopy(full)
        p = pair(copy["report"], it["id"])
        a = p["supports"][0]
        if typ == "position":
            a["anchor"]["start"] += 1
        if typ == "rev":
            copy["report"]["snapshot"]["sources"]["S4"]["rev"] = "fake"
        if typ == "unit":
            copy["report"]["snapshot"]["units"]["S4.0"]["unit"] += 1
        if typ == "missing":
            p["supports"] = []
        with pytest.raises(InputProblem):
            offline.restore(offline.pack(copy["report"]))
    legacy = dict(format=offline.LEGACY, report=hidden["report"])
    assert "旧版" in offline.html(dict(legacy, checksum=fingerprint(legacy)))
    legacy = dict(format=offline.LEGACY, report=full["report"])
    with pytest.raises(InputProblem):
        offline.restore(dict(legacy, checksum=fingerprint(legacy)))


def test_unselected_external_support_and_repeated_quote(fixture):
    ledger, c, ctx, files, refs = fixture
    b, r = start(fixture, "甲乙")
    pid = add(fixture, b, r)["pair_id"]
    e = scope.end(r["snapshot"], "S1.0", "没领过", FIRST.index("没领过"))
    body = dict(b, pair_id=pid, basis_revision=0, purpose="stage", target="S1.0", anchor=e)
    for bad in [
        dict(target="S3.0"),
        dict(project="Beta"),
        dict(anchor=dict(e, id="S4.0")),
        dict(anchor=dict(e, start=True)),
        dict(anchor=dict(e, start=FIRST.rindex("没领过"), stop=FIRST.rindex("没领过") + 3)),
    ]:
        with pytest.raises(InputProblem):
            ledger.handle("attach", dict(body, **bad))
    r = ledger.handle("attach", body)["report"]
    ref = pair(r, pid)["supports"][0]
    assert ledger.handle("locate", dict(body, support_id=ref["id"]))["sides"][0]["proof"]["before"] == "🙂"
    assert ledger.handle("suggest", body)["options"]
    with pytest.raises(InputProblem):
        ledger.handle("attach", dict(body, basis_revision=1))
    p = ledger.handle("export", dict(body, confirmed=True, include_supports=True))
    assert offline.restore(p)["pairs"]


def assess(a, b, policy=False, when="", supplement=()):
    sources = {}
    units = {}
    for k, text in enumerate((a, b)):
        sid = f"D{k}"
        archive = policy and k == 1
        sources[sid] = dict(
            edition="policy" if archive else "original",
            date=when if k == 0 else "",
            group="" if archive else sid,
            terms=[],
        )
        units[sid] = dict(text=text, source=sid)
    snap = dict(sources=sources, units=units)
    ends = [scope.end(snap, k, v["text"]) for k, v in units.items()]
    refs = [
        dict(
            id=str(i),
            purpose=kind,
            target=f"D{target}",
            binding=dict(edition="policy" if archive else "original", rev=str(i)),
            anchor=dict(exact=text),
        )
        for i, (target, kind, text, archive) in enumerate(supplement)
    ]
    return comparison.assess(snap, ends, refs)


def test_identity_needs_independent_links_and_issuers():
    a = "渡头镇的教师夏榆在2011年入职。"
    b = "东溪镇的医师夏榆在2014年入职。"
    assert assess(a, b)["criteria"][0]["status"] == "missing"
    linked = assess(a, b, supplement=[(1, "identity", "履历记载两处说的是同一人，后来调到医院。", False)])
    assert linked["criteria"][0]["status"] == "supported"
    other = assess(a, b, supplement=[(1, "identity", "这两位同名不同人。", False)])
    assert other["status"] == "excluded"
    assert assess("沙场工号七在场。", "工厂工号七没在场。")["status"] == "missing"
    assert assess("海桐镇职工号七在场。", "海桐镇职工号七离开了。")["status"] == "supported"


@pytest.mark.parametrize(
    "left,right",
    [
        ("2010年鹤亭工程开建。", "2012年鹤亭工程竣工。"),
        ("2020年育苗场试运营。", "2021年育苗场正式运营。"),
        ("去年林地窗口申请。", "去年林地窗口受理。"),
        ("去年产业补贴拨付。", "今年产业补贴到账。"),
        ("水厂按天计薪。", "水厂实际支付在月底。"),
        ("今年首批打进村账户。", "今年首批转到农户。"),
        ("税前每人一百元。", "税后每人八十元。"),
        ("本地年度销售一千斤。", "本地每月销售两百斤。"),
    ],
)
def test_event_comparability(left, right):
    assert assess(left, right, when="2024-12-03")["status"] == "excluded"


def test_calendar_and_unknown_anchor():
    assert comparison.date_span("去年二月", "2025-02-13")["end"] == "2024-02-29"
    assert comparison.date_span("2023年2月29日", "") is None
    assert comparison.date_span("初访日期未知，去年", "") is None
    assert comparison.date_span("农历2022年六月", "2020-01-01") is None
    assert assess("2016年正式开放", "2016年10月正式开放")["criteria"][1]["values"]["disjoint"] is False
    assert assess("去年开放", "2020年开放")["status"] == "missing"


def test_policies_require_real_rules_and_effective_scope():
    def check(a, b, **kw):
        return assess(a, b, True, **kw)["criteria"][2]

    assert assess("据说有这条政策。", "我听说不许。")["status"] == "missing"
    assert check("桃园镇每户收50元。", "只适用于淮海镇，每户不得收费。")["status"] == "excluded"
    assert check("2020年领取。", "2021年起生效，应免收。")["status"] == "excluded"
    assert check("2021年领取。", "2021年5月起生效，应免收。")["status"] == "missing"
    assert check("2021年领取。", "申请人应免收，适用附表缺失。")["status"] == "missing"
    assert check("实际领取九次。", "每户最多九次。")["values"]["risk"] is False
    assert check("实际领取十次。", "每户最多九次。")["values"]["risk"] is True
    assert check("每户报销三百元。", "每人最多报销四百元。")["status"] == "missing"
    assert (
        check("实际收费十元。", "每户至少五元。", supplement=[(1, "scope", "每户最多三元。", True)])["status"]
        == "missing"
    )
    assert check("每户实际两元。", "上限为两元。")["values"]["risk"] is False
    assert check("每户实际三元。", "上限为两元。")["values"]["risk"] is True


class Probe:
    def __init__(self):
        self.wire = []
        self.hold = Event()
        self.hold.set()
        self.bad = None

    def __call__(self, **kw):
        data = json.loads(kw["messages"][1]["content"])
        self.wire.append(data)
        assert self.hold.wait(7)
        if "lines" in data:
            lines = data["lines"]
            q = [t[0] for t in lines]
            return json.dumps(dict(seen=q, request_pairs=[q[:2]]))
        if "directory" in data:
            return json.dumps({k: [t[0] for t in values[:2]] for k, values in data["directory"].items()})
        out = {}
        for k, a, b in data["pairs"]:
            ids = [z[0] for z in data["context"][k]]
            if self.bad == "omit":
                ids = []
            if self.bad == "foreign":
                ids = ["fake"]
            if self.bad == "duplicate":
                ids *= 2
            out[k] = ["N" if self.bad == "N" else "C", a[-1], b[-1], "需要查证的范围", ids]
        return json.dumps(out)


@pytest.fixture
def targeted(fixture):
    ledger, core, ctx, files, refs = fixture
    v, it, ref = linked(fixture)
    e = ledger.engine
    ledger.handle(
        "decision", dict(v, choice="verify", note="人工旧判断不外发", revision=0, depends=[ref["id"]])
    )
    reader = Probe()
    price = dict(provider="openai_compatible", model="second", base_url="https://example.test/v1")
    set_llm_config(e.config.config_path, **price, api_key="never-on-wire")
    try:
        with TestClient(
            create_app(engine=e, llm_transport_override=reader),
            headers={"X-PaperRAG-Library": backup.workspace(e.config)},
        ) as client:
            assert client.post(
                "/api/review/job_price", json=dict(price, input=1, output=3, currency="CNY")
            ).is_success
            yield (
                client,
                reader,
                dict(
                    v,
                    supplement="directory",
                    client="api",
                    protocol=review.PROTOCOL,
                    policy=True,
                    mode="local",
                    support_ids=[ref["id"]],
                ),
                ref,
            )
    finally:
        reader.hold.set()


def test_targeted_readback_authorization_and_history(targeted):
    client, reader, b, ref = targeted
    for extra in [
        dict(policy=False),
        dict(support_ids=["bogus"]),
        dict(request_limit=1),
        dict(basis_revision=3),
        dict(mode="agent"),
        dict(project="Beta"),
        dict(supplement="none"),
        dict(share_terms=True),
    ]:
        send(client, "preview", b, bad=True, **extra)
    grant = send(client, "preview", b)
    assert grant["requests"] == 2 and grant["targeted"] and grant["units"] == 3
    assert grant["links"][0]["anchor"]["exact"] == "县医院"
    send(client, "start", b, confirmed=True, ticket=grant["ticket"], supplement="bounded", bad=True)
    assert not reader.wire
    run(client, b)
    report = wait(client, b)
    assert report["log"][-1]["status"] == "done", report["log"][-1]
    assert len(reader.wire) == 2
    assert "县医院" not in str(reader.wire[0]) and "县医院" in str(reader.wire[1])
    wire = json.dumps(reader.wire, ensure_ascii=False)
    for banned in (
        "甲.txt",
        "Alpha",
        "没领过。我说",
        "松柏",
        "秘密",
        "通知",
        "应由",
        "人工旧判断",
        "never-on-wire",
        "手工对读",
        "第二次",
        ref["id"],
    ):
        assert banned not in wire
    it = pair(report, b["pair_id"])
    opinion = it["opinions"][-1]
    assert opinion["actor"].startswith("second") and opinion["depends"] == [ref["id"]]
    assert [q["exact"] for q in opinion["witness"]] == [q["exact"] for q in it["ends"]]
    # The same policy is a primary quote in a different pair. No dependency or
    # derived reason from this targeted review may be included without consent.
    hidden = send(client, "export", b, confirmed=True)
    assert not pair(hidden["report"], b["pair_id"])["supports"]
    assert "需要查证的范围" not in offline.html(hidden)
    assert "县医院" in offline.html(send(client, "export", b, confirmed=True, include_supports=True))
    out = send(client, "withdraw", b, support_id=ref["id"])["report"]
    it = pair(out, b["pair_id"])
    assert it["opinions"][-1]["invalid"] and it["must_review"]
    assert any(not o.get("invalid") for o in it["opinions"])
    assert "需要查证的范围" not in offline.html(
        send(client, "export", b, confirmed=True, include_supports=True)
    )


@pytest.mark.parametrize("bad", ["omit", "foreign", "duplicate", "N"])
def test_citation_contract_and_resume(targeted, bad):
    c, m, b, ref = targeted
    m.bad = bad
    run(c, b)
    r = wait(c, b)
    p = pair(r, b["pair_id"])
    if bad in ("foreign", "duplicate"):
        assert r["log"][-1]["status"] == "error"
        assert not any(o["actor"].startswith("second") for o in p["opinions"])
        m.bad = None
        grant = run(c, b)
        assert grant["requests"] == 1
        assert wait(c, b)["log"][-1]["status"] == "done"
        assert len(m.wire) == 3 and "context" in m.wire[-1]
    elif bad == "omit":
        assert p["opinions"][-1]["kind"] == "U" and p["opinions"][-1]["incomplete"]
    else:
        assert p["opinions"][-1]["kind"] == "N" and p["opinions"][-1]["depends"] == [ref["id"]]


def test_stopped_or_changed_authority_closes_inflight_result(targeted):
    c, m, b, r = targeted
    m.hold.clear()
    run(c, b)
    for _ in range(110):
        if m.wire:
            break
        time.sleep(0.02)
    assert len(m.wire) == 1
    send(c, "withdraw", b, support_id=r["id"])
    m.hold.set()
    after = wait(c, b)
    assert len(m.wire) == 1 and after["log"][-1]["status"] == "error"
    assert not any(e["type"] == "batch" for e in after["log"])


def test_full_discovery_and_automatic_cited_neighbours(targeted):
    c, m, b, r = targeted
    data = {k: v for k, v in b.items() if k not in ("pair_id", "support_ids", "basis_revision")}
    data.update(mode="agent", policy=False)
    grant = run(c, data)
    assert grant["discovery"] == 1 and grant["requests"] >= 3
    report = wait(c, b)
    assert report["log"][-1]["status"] == "done", report["log"][-1]
    assert len(m.wire) == 3
    assert "lines" in m.wire[0] and "directory" in m.wire[1] and "context" in m.wire[2]
    assert "县医院" not in str(m.wire)
    it = next(i for i in report["pairs"] if any(o["actor"].startswith("second") for o in i["opinions"]))
    assert all(not r["stale"] for r in it["supports"])
    assert len(it["opinions"][-1]["depends"]) == 2
    assert all(x["origin"] == "agent" for x in it["supports"])


def test_private_quote_only_and_no_accidental_entire_turn(fixture):
    ledger, core, ctx, files, refs = fixture
    f = core._project("Alpha") / "补充.txt"
    f.write_text("仅存在于补证段的内容。审议的是首批。保密后文。", encoding="utf8")
    info = ledger.open(ctx)
    extra = next(r for r in info["files"] if r["rel_path"] == "补充.txt")
    r = ledger.create(dict(ctx, sources=[files["甲"], files["乙"], extra]))
    b = dict(ctx, run_id=r["run_id"])
    pid = add(fixture, b, r)["pair_id"]
    e = scope.end(r["snapshot"], "S3.0", "审议的是首批")
    ledger.handle("attach", dict(b, pair_id=pid, anchor=e, target="S2.0", purpose="stage", basis_revision=0))
    for include in [False, True]:
        doc = ledger.handle("export", dict(b, confirmed=True, include_supports=include))
        rendered = offline.html(doc) + json.dumps(doc, ensure_ascii=False)
        assert include == ("审议的是首批" in rendered)
        assert "仅存在于补证段" not in rendered and "保密后文" not in rendered


def test_policy_expiry_and_negative_phase_and_source_issuer():
    def check(text):
        return assess(text, "本条有效期为2020年7月1日至2022年6月30日，每户最多两元。", True)["criteria"][2]

    assert check("2022年7月收费三元。")["status"] == "excluded"
    assert check("2022年收费三元。")["status"] == "missing"
    assert check("2022年6月30日收费三元。")["values"]["risk"]
    assert check("2020年7月1日收费两元。")["status"] == "supported"
    assert assess("指2010年动工，不是竣工。", "2013年竣工。")["status"] == "excluded"
    assert assess("2023年办理。", "本办法有效至2022年，每户免费。", True)["status"] == "excluded"


def test_scanned_attachment_requires_the_same_page_and_confirmation(fixture):
    import pymupdf

    ledger, c, ctx, files, refs = fixture
    folder = c._project("Alpha") / "03_政策与档案"
    with pymupdf.open() as doc:
        for i in range(3):
            page = doc.new_page()
            if i == 1:
                page.insert_text((45, 55), "水渠档案记载。", fontname="china-s")
        doc.save(folder / "补证.pdf")
    path = folder / "补证.oxr.md"
    path.write_bytes("## [原书页码 p.21-23 | PDF p.1-3]\n\n水渠档案记载。地点在原村。".encode())
    assert not ledger.engine.sync_primary().errors
    info = ledger.open(ctx)
    pol = next(v for v in info["policies"] if v["rel_path"].endswith("补证.oxr.md"))
    opt = ledger.handle("units", dict(ctx, **pol))
    row = next(v for v in opt["units"] if "水渠档案记载。" in v["text"])
    r = ledger.create(
        dict(ctx, sources=[files["甲"], files["乙"], dict(pol, units=[row["unit"]], rev=opt["rev"])])
    )
    b = dict(ctx, run_id=r["run_id"])
    pid = add(fixture, b, r)["pair_id"]
    q = "水渠档案记载。"
    body = dict(
        b,
        pair_id=pid,
        anchor=scope.end(r["snapshot"], f"S3.{row['unit']}", q),
        target="S1.0",
        purpose="identity",
        basis_revision=0,
    )
    with pytest.raises(InputProblem):
        ledger.handle("attach", body)
    with TestClient(create_app(engine=ledger.engine)) as client:
        hits = client.post(
            "/api/search",
            json=dict(kb="primary", project="Alpha", query="水渠档案", exact_phrase="水渠档案", rerank=False),
        ).json()["hits"]
        hit = next(x for x in hits if x["relative_path"] == pol["rel_path"])
        ref = dict(
            kb="primary",
            project="Alpha",
            rel_path=pol["rel_path"],
            doc_id=hit["doc_id"],
            chunk_id=hit["chunk_id"],
            chunk_index=hit["chunk_index"],
        )
        api = "/api/file/scan-citation"
        initial = client.post(api, json=dict(ref, action="get"))
        assert initial.is_success, initial.text[:180]
        version = initial.json()["revision"]
        ref.update(revision=version, confirmed=True)
        result = client.post(api, json=dict(ref, action="confirm", quote=q, page=2, printed="22"))
        assert result.is_success
        proof = result.json()["citations"][0]
        p = pair(ledger.handle("attach", body)["report"], pid)
        assert p["supports"][0]["citation"]["page"] == 2
        assert "原书第 22 页" in offline.html(
            ledger.handle("export", dict(b, confirmed=True, include_supports=True))
        )
        assert client.post(api, json=dict(ref, action="revoke", token=proof["token"])).is_success
        assert pair(ledger.get(b), pid)["supports"][0]["stale"]
        assert client.post(api, json=dict(ref, action="confirm", quote=q, page=3, printed="23")).is_success
        assert pair(ledger.get(b), pid)["supports"][0]["stale"]
        with pytest.raises(InputProblem):
            ledger.handle("locate", dict(body, support_id=p["supports"][0]["id"]))
        assert q not in offline.html(ledger.handle("export", dict(b, confirmed=True, include_supports=True)))


def test_local_origin_links_are_limited_to_the_saving_project(fixture):
    ledger, core, ctx, files, refs = fixture
    v, it, ref = linked(fixture)
    ledger.handle("decision", dict(v, choice="verify", note="根据附表核对", revision=0, depends=[ref["id"]]))
    rep = ledger.handle("promote", dict(v, revision=1, title="身份", reason="查明资料", confirmed=True))[
        "report"
    ]
    saved = pair(rep, it["id"])["saved"][0]
    for key in saved["items"]:
        origin = ledger.handle("origins", dict(ctx, item_id=key))["links"]
        assert len(origin) == 1 and origin[0]["run"] == v["run_id"] and origin[0]["id"] == v["pair_id"]
        assert "根据附表核对" not in str(origin)
        wrong = ledger.open(dict(project="Beta"))
        with pytest.raises(InputProblem):
            ledger.handle("origins", dict(wrong, item_id=key))


def test_negated_steps_and_adjacent_eligibility(fixture):
    result = assess(
        "工程第一次是2011年。",
        "工程2014年才弄好。",
        supplement=[(0, "stage", "当时说的是动工，不是完成。", False), (1, "stage", "我指竣工。", False)],
    )
    assert result["status"] == "excluded"
    ledger, c, ctx, files, _ = fixture
    choices = []
    for who in "甲乙":
        z = ledger.handle("units", dict(ctx, **files[who]))
        choices.append(dict(files[who], units=[0], rev=z["rev"]))
    r = ledger.create(dict(ctx, sources=choices))
    b = dict(ctx, run_id=r["run_id"])
    pid = add(fixture, b, r)["pair_id"]
    assert not ledger.handle("suggest", dict(b, pair_id=pid))["options"]
    with pytest.raises(InputProblem):
        ledger.handle(
            "attach",
            dict(
                b,
                pair_id=pid,
                basis_revision=0,
                purpose="question",
                target="S1.0",
                anchor=dict(id="S1.1", start=0, stop=1, exact="没"),
            ),
        )


def test_directory_cannot_borrow_from_another_pair_and_long_policy_fails_closed(fixture):
    b, report = start(fixture)
    snap = report["snapshot"]
    snap["units"]["S4.0"]["text"] = "通知附则" * 120
    menu = {"menu": [["S1.0@0", "S4.0@0"], ["S2.0@0", "S3.0@0"]]}
    opts = dict(b, policy=True, mode="local", supplement="none")
    model = transport.Client("codex", "synthetic", "dummy")
    plan = agent.Plan(opts, model, snap, menu, [], reader=review.Reader(opts, None))
    packet = plan.pending()[0]
    data = json.loads(packet.messages()[1]["content"])
    reply = {
        k: ["R" if a[3] == "P" or c[3] == "P" else "N", a[-1], c[-1], "结果", []] for k, a, c in data["pairs"]
    }
    _, hits = packet.parse(json.dumps(reply))
    assert any(x["kind"] == "U" and x["incomplete"] for x in hits)
    opts.update(supplement="directory")
    menu["menu"].extend([["S1.1@0", "S2.1@0"], ["S3.1@0", "S2.0@0"]])
    plan = agent.Plan(opts, model, snap, menu, [], reader=review.Reader(opts, None))
    q = plan.pending()[0]
    assert q.stage == "select" and len(q.options) > 1
    decision = {x: [] for x in q.options}
    decision["x1"] = [next(iter(q.options["x2"]))]
    with pytest.raises(InputProblem):
        q.parse(json.dumps(decision))


def test_same_person_can_hold_different_jobs_and_units_do_not_define_identity():
    r = assess("青明镇的教师景文在2002年入职。", "尧云镇的教师景文是2007年入职。")
    assert r["criteria"][0]["status"] == "missing"
    assert r["criteria"][1]["status"] == "excluded"
    assert r["status"] == "excluded"
    s = assess("石田村的出纳景文2013年生平首次任职。", "平谷村的出纳景文2014年生平首次任职。")
    assert s["criteria"][1]["status"] != "excluded"
    assert assess("后来去上班的楚云，鹿山厂2012年上班。", "苏渠厂楚云2018年参加工作。")["status"] == "missing"
    assert comparison.incompatible_goods("西田春季发放每户两袋。", "西田春季发放我家领到四袋。")
    assert not comparison.incompatible_goods("西田春季每户发两箱。", "我家实际收到二箱。")
    assert not comparison.incompatible_goods("西田春季每户发两箱。", "实际发了二十袋。")
    assert not comparison.incompatible_goods("西田春季每户发两箱。", "全村合计发放二十箱。")
