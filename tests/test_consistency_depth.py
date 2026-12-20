"""Independent in-memory, synthetic cross-interview checks. No model clients are run."""

import json
from copy import deepcopy

import pytest

from paper_rag.consistency import facts, measures, offline, scope
from paper_rag.consistency.ledger import Ledger
from paper_rag.evidence_store import fingerprint
from paper_rag.feedback import InputProblem
from tests.test_consistency import add, send, start, wait
from tests.test_consistency import fixture as fixture  # noqa: PLC0414
from tests.test_consistency_retrieval import Reply, launch  # noqa: PLC0414
from tests.test_consistency_retrieval import flow as flow
from tests.test_consistency_support import pair


def read(a, b, extra=(), policy=-1, dates=("", "")):
    s = {"units": {}, "sources": {}}
    ends = []
    refs = []
    for i, t in enumerate([a, b]):
        sid = "LR"[i]
        s["sources"][sid] = dict(
            edition="policy" if i == policy else "original",
            rev="1",
            date=dates[i],
            group="" if i == policy else sid,
        )
        s["units"][sid] = dict(source=sid, text=t)
        ends.append(scope.end(s, sid, t))
    for n, (i, t) in enumerate(extra):
        sid = "LR"[i]
        k = str(n)
        s["units"][k] = dict(source=sid, text=t)
        refs.append(dict(id="ref" + k, target=sid, anchor=scope.end(s, k, t)))
    return facts.analyze(s, ends, refs, run="test", pair="test")


def test_question_answer_unicode_and_denial():
    payload = "🛟  问：是去年吗？答：没有领到。听说会补。假如明天来呢？"
    s = dict(sources={"L": dict(rev="v1", edition="original")}, units={"L": dict(source="L", text=payload)})
    e = scope.end(s, "L", payload[3:], 3)
    rows = facts.extract(s, [e], [], run="r", pair="p")
    assert [x["act"] for x in rows] == ["question", "answer", "hearsay", "question"]
    for x in rows:
        a = x["anchor"]
        assert payload[a["start"] : a["stop"]] == a["exact"]
        for f in x["fields"]:
            assert payload[f["start"] : f["stop"]] == f["word"]
    assert any(f["field"] == "negative" for f in rows[1]["fields"])
    assert facts.voice("这还不是领了三斤吗？") == "mixed"
    assert facts.voice("请问补贴有没有到账") == "question"
    assert facts.voice("如果每人都拿双份。") == "hypothesis"
    assert facts.voice("我没领到。") == "negative"
    assert facts.voice("我记不清了。") == "uncertain"
    assert facts.voice("起雾一天即可延期。", True) == "rule"
    assert len(list(facts.split("问：开了没有 答：没开"))) == 2
    assert rows[0]["key"] != facts.extract(s, [e], [], run="other", pair="p")[0]["key"]


def test_only_question_cannot_establish_an_event():
    p = read("服务站首次营业在2019年。", "服务站首次营业在2017年。", [(1, "是不是第一次售票？")])
    assert p["kind"] == "U" and p["checks"][0]["purpose"] == "question"
    x = read("问：是2019年首次营业吗？答：2018年首次正式营业。", "2017年首次正式营业。")
    assert x["kind"] == "T"
    assert x["clauses"][0]["key"] not in x["checks"][0]["facts"]


@pytest.mark.parametrize(
    "raw,result",
    [
        ("三", 3),
        ("两百四十", 240),
        ("七十二", 72),
        ("一千零五", 1005),
        ("二三", None),
        ("一百二", None),
        ("十几", None),
        ("１２", 12),
    ],
)
def test_strict_numbers(raw, result):
    assert measures.integer(raw) == result


@pytest.mark.parametrize(
    "rate,kind",
    [
        ("每两扎折一捆。", "N"),
        ("每扎折一捆。", "C"),
        ("每扎折一捆，每两扎折一捆。", "U"),
        ("没写明换算关系。", "U"),
    ],
)
def test_quantities(rate, kind):
    v = read("首批每户统一实领三捆麻绳。", "首批我家实领六扎麻绳。", [(0, rate), (1, "我们在同一批名册内。")])
    assert v["kind"] == kind
    if kind != "U":
        assert "六" not in v["checks"][0]["formula"] and "6扎" in v["checks"][0]["formula"]


@pytest.mark.parametrize(
    "a,b,kind",
    [
        ("首批每户实领三斤大米。", "我家在册，首批实领四斤大米。", "C"),
        ("首批每户实领三斤大米。", "我家在册，首批实领四斤面粉。", "U"),
        ("首批每户实领三斤大米。", "首批每人实领四斤大米。", "U"),
        ("首批每户实领三斤大米。", "首批拿到了六斤大米，两户合计。", "N"),
        ("首批每户实领三斤大米。", "首批每户实领三四斤大米。", "U"),
        ("首批每户实领三斤大米。", "首批每户实领大约四斤大米。", "U"),
        ("首批每户实领三斤大米。", "如果每户领四斤大米。", "U"),
        ("首批每户实领三斤大米。", "我家实领四斤大米。", "U"),
        ("首批每户实领三斤大米。", "我家没领到四斤大米。", "U"),
        ("首批名单上每户都领到了通行券，没有例外。", "我家也在首批名单，我没拿到通行券。", "C"),
        ("首批每户都领到了通行券，没有例外。", "我家是不是在首批名单我没查到。", "U"),
        ("北厂张师傅退休在2014年。", "南厂张师傅退休在2016年。", "U"),
        ("北厂张师傅退休在2014年。", "南厂张师傅退休在2016年，同名不同人。", "N"),
        ("首班车2019年空车调试。", "首班车2018年正式载客。", "N"),
        ("甲线首次正式载客在2020年。", "甲线首次正式载客在2021年。", "T"),
        ("一号店首次开门是2018年。", "一号店首次开门是2021年。", "U"),
        ("一号店去年首次正式营业。", "一号店去年首次正式营业。", "U"),
    ],
)
def test_local_conditions(a, b, kind):
    assert read(a, b)["kind"] == kind
    assert read(b, a)["kind"] == kind


def test_dates_and_approval():
    a = "甲厅第一次正式营业在去年。"
    assert read(a, a, dates=("2023-01-01", "2022-01-01"))["kind"] == "T"
    v = read(
        "何丽2019年首次退休。",
        "何丽2021年首次退休。",
        [(0, "我说的是递交申请。"), (1, "同一人，我说的是审批通过。")],
    )
    assert v["kind"] == "N"


@pytest.mark.parametrize(
    "policy,actual,kind",
    [
        ("附页明确残缺，规定最高收五十元。", "收了六十元。", "U"),
        ("附表规定可以领取一百元。", "只领了八十元。", "U"),
        ("办理费最高收五十元，自2022年起按本条办理。", "2023年办事收了六十元。", "R"),
        ("办理费最多收五十元，自2025年五月适用本条。", "2025年六月办理费收了五十元。", "N"),
        ("领取证件必须本人到场。", "2023年别人代领。", "U"),
        ("2019年起实施，不追溯。本户不得收费。", "2018年收费了。", "N"),
        ("窗口不得保管证明原件过夜。", "我把证明放在柜里。", "U"),
        ("窗口不得保管证明原件过夜。", "证明原件放了两晚，钥匙只在经办人手里。", "R"),
        ("窗口不得保管证明原件过夜，只许留存复印件。", "留的是复印件，原件当场退给我。", "N"),
    ],
)
def test_policy(policy, actual, kind):
    assert read(actual, policy, policy=1)["kind"] == kind
    assert read(policy, actual, policy=0)["kind"] == kind


def test_local_api_dependency_and_replay(fixture):
    ledger, core, _, _, _ = fixture
    b, r = start(fixture)
    b.update(pair_id=add(fixture, b, r)["pair_id"], basis_revision=0, gap_revision=0)

    def cmd(action, **change):
        return ledger.handle(action, dict(b, **change))

    first = cmd("facts")
    assert first["version"] == facts.VERSION
    with pytest.raises(InputProblem):
        cmd("facts", project="Beta")
    req = pair(
        cmd("gap", side="R", purpose="date", cause="permission", required=True, note="私人说明")["report"],
        b["pair_id"],
    )
    with pytest.raises(InputProblem):
        cmd("facts")
    b["gap_revision"] = 1
    v = cmd("facts")
    assert v["blocked"] and v["explicit"][0]["state"] == "unavailable" and "私人说明" not in str(v)
    a = scope.end(r["snapshot"], "S2.1", "没有选取")
    link = cmd("attach", anchor=a, target="S2.0", purpose="date")
    x = pair(link["report"], b["pair_id"])["supports"][0]["id"]
    b["basis_revision"] = 1
    cmd("satisfy", support_id=x, gap_id=req["gaps"][0]["gap_id"])
    b["gap_revision"] = 2
    v = cmd("facts")
    assert not v["blocked"] and v["explicit"][0]["state"] == "settled"
    assert v["clauses"][-1]["ref"] == x and v["clauses"][0]["key"] == first["clauses"][0]["key"]
    cmd("decision", choice="compatible", revision=0, note="核对后记下")
    out = cmd("export", confirmed=True, include_supports=True)
    assert "当时的逐项核对" in offline.html(out) and "私人说明" not in json.dumps(out, ensure_ascii=False)
    edited = deepcopy(out)
    p = pair(edited["report"], b["pair_id"])
    p["decision"]["fact_record"]["positions"][0]["start"] += 1
    edited["checksum"] = fingerprint(dict(format=edited["format"], report=edited["report"]))
    with pytest.raises(InputProblem):
        offline.restore(edited)
    assert x not in str(cmd("export", confirmed=True))
    cmd("withdraw", support_id=x)
    b["basis_revision"] = 2
    v = Ledger(core).handle("facts", b)
    assert v["blocked"] and v["explicit"][0]["state"] == "stale" and v["retired"][0]["state"] == "withdrawn"
    assert not any(q["ref"] == x for q in v["clauses"])
    assert pair(cmd("get"), b["pair_id"])["must_review"]


def patch_receiver(monkeypatch, checks):
    process = Reply.__call__

    def respond(self, **body):
        reply = json.loads(process(self, **body))
        reply["checks"] = checks
        return json.dumps(reply, ensure_ascii=False)

    monkeypatch.setattr(Reply, "__call__", respond)


def test_preview_changes_revoke_ticket_and_reading_scope(flow, monkeypatch):
    c, b, receiver = flow
    opt = dict(b, fact_protocol=facts.VERSION)
    plain = send(c, "preview", b)
    grant = send(c, "preview", opt)
    assert plain["messages"][1] == grant["messages"][1]
    assert plain["version"] != grant["version"]
    send(c, "start", b, ticket=grant["ticket"], version=grant["version"], confirmed=True, bad=True)
    send(c, "preview", opt, bad=True, protocol="cited-1")
    send(c, "preview", opt, bad=True, fact_protocol="facts-2")
    assert not receiver.calls
    patch_receiver(monkeypatch, [["stage", "missing", ["L", "R"]]])
    launch(c, opt)
    p = pair(wait(c, b), b["pair_id"])
    history = p["readings"][-1]
    assert history["fact_protocol"] == "facts-1" and history["verified"]
    assert p["opinions"][-1]["fact_review"]["conditions"] == [
        dict(purpose="stage", state="missing", codes=["L", "R"])
    ]
    m = send(c, "suggest", opt, side="R", purpose="stage", more=True, previous=history["id"])
    assert m["options"]
    more = dict(b, previous=history["id"], catalog_id=m["id"], candidate_ids=[0])
    send(c, "preview", more, bad=True)
    launch(c, dict(more, fact_protocol=facts.VERSION))
    assert len(pair(wait(c, b), b["pair_id"])["readings"]) == 2
    assert len(receiver.calls) == 2


@pytest.mark.parametrize(
    "claims",
    [
        [["stage", "missing", ["L", "R", "b999"]]],
        [["stage", "missing", ["L", "R", "L"]]],
        [["stage", "missing", ["L"]]],
        [["stage", "matched", ["L", "R"]]],
        [["stage", "missing", ["L", "R"]], ["stage", "missing", ["L", "R"]]],
        [["scope", "missing", ["L", "R"]]],
        [["stage", "missing", ["L", "R", "b1"]]],
    ],
)
def test_reject_invalid_condition_receipts(flow, monkeypatch, claims):
    c, b, receiver = flow
    patch_receiver(monkeypatch, claims)
    launch(c, dict(b, fact_protocol=facts.VERSION, reading="full"))
    r = wait(c, b)
    assert r["log"][-1]["status"] == "error"
    p = pair(r, b["pair_id"])
    assert not p["readings"][-1]["verified"] and not any(v.get("fact_review") for v in p["opinions"])


def test_fact_review_disagreement_history_export(flow, monkeypatch):
    c, b, fake = flow
    patch_receiver(monkeypatch, [["stage", "matched", ["L", "R"]]])
    fake.kind = "T"
    launch(c, dict(b, fact_protocol=facts.VERSION))
    out = wait(c, b)
    op = pair(out, b["pair_id"])["opinions"][-1]
    assert op["reported_kind"] == "T" and op["fact_review"]["local"] in ("U", "T", "C", "N")
    assert not pair(out, b["pair_id"])["decision"]
    packet = send(c, "export", b, confirmed=True)
    assert "逐项复核" in offline.html(packet)
    assert "fact_review" not in str(packet)
    assert all("conditions" not in str(o) for o in pair(packet["report"], b["pair_id"])["opinions"])
    altered = deepcopy(packet)
    t = pair(altered["report"], b["pair_id"])["opinions"][-1]["condition_summary"][0]
    t["sides"] = ["Z"]
    altered["checksum"] = fingerprint(dict(format=altered["format"], report=altered["report"]))
    with pytest.raises(InputProblem):
        offline.restore(altered)


def test_fact_locator_requires_same_pair_and_revision(fixture):
    ledger = fixture[0]
    b, r = start(fixture)
    first = add(fixture, b, r)["pair_id"]
    b.update(pair_id=first, basis_revision=0, gap_revision=0)
    row = ledger.handle("facts", b)["clauses"][0]
    result = ledger.handle("facts", dict(b, fact_id=row["key"]))
    assert result["anchor"] == row["anchor"] and result["proof"]["valid"]
    assert row["anchor"]["start"] == 8
    with pytest.raises(InputProblem):
        ledger.handle("facts", dict(b, fact_id="fake"))
    other = add(fixture, b, r, right="丙")["pair_id"]
    with pytest.raises(InputProblem):
        ledger.handle("facts", dict(b, fact_id=row["key"], pair_id=other))


def test_invariant_decision_when_unrelated_evidence_is_removed():
    result = read(
        "这次首批每户实际领了三匹布。",
        "首批我们家实际领了四匹布。",
        [(1, "我们在同一批名册内。"), (0, "墙上有照片。")],
    )
    step = next(v for v in result["checks"] if v["purpose"] == "measure")
    assert result["kind"] == "C"
    assert step["depends"] == ["ref0"]
    assert all(row["key"] not in step["facts"] for row in result["clauses"] if row["ref"] == "ref1")


def test_directed_prompt_bound_to_catalog_and_again_request(flow, monkeypatch):
    c, b, receiver = flow
    opt = dict(b, fact_protocol=facts.VERSION)
    patch_receiver(monkeypatch, [["stage", "missing", ["L", "R"]]])
    menu = send(c, "suggest", opt, side="R", purpose="stage")
    req = dict(opt, catalog_id=menu["id"])
    first = send(c, "preview", req)
    assert first["focus"] == dict(side="R", purpose="stage")
    assert "右侧的动作与阶段" in first["messages"][0]["content"]
    assert "甲.txt" not in str(first["messages"])
    launch(c, req, first)
    state = pair(wait(c, b), b["pair_id"])
    previous = state["readings"][-1]["id"]
    m = send(c, "suggest", opt, side="R", purpose="date", more=True, previous=previous)
    send(c, "preview", opt, catalog_id=m["id"], previous=previous, candidate_ids=[0], bad=True)
    assert len(receiver.calls) == 1


def test_clipped_question_does_not_turn_into_positive_claim():
    from types import SimpleNamespace

    from paper_rag.consistency import fact_review

    parts = {
        "L": {"text": "请问，是交给经办人吗？", "source": "L", "side": "L"},
        "R": {"text": "他从没交过。", "source": "R", "side": "R"},
    }
    plan = SimpleNamespace(
        parts=parts, snap={"sources": {k: dict(edition="original", group=k) for k in parts}}
    )
    obj = dict(
        kind="C", main=["交给经办人", "他从没交过。"], used=[], checks=[["custody", "matched", ["L", "R"]]]
    )
    trace, block = fact_review.inspect(plan, obj, [], None)
    assert trace["version"] == facts.VERSION and block["side"] == "L" and block["purpose"] == "question"


@pytest.mark.parametrize(
    "a,b,topic",
    [
        ("今年北站王新已经退休。", "南站王新退休了。有人说他们不是一个人。", "identity"),
        ("甲线第一次正式载客在2016年。", "乙线第一次正式载客在2018年。", "event"),
        ("工号十一的白工退休。", "工号十一曾经编号复用，同名的白工调到了厂里。", "identity"),
        ("有两位同名员工在车间。", "小吴当时在二班。", "identity"),
        ("第一次开通是2019年。刚才说错了。", "第一次开通在2020年。", "question"),
        ("首批每户实收三箱牛奶。", "第二批每户实收五箱牛奶。", "measure"),
    ],
)
def test_requires_independent_condition(a, b, topic):
    ret = read(a, b)
    assert ret["kind"] == "U" and any(c["purpose"] == topic for c in ret["checks"])


def test_mutually_incompatible_identity_statements_are_retained():
    v = read("陈新在学校上过班。", "陈新从来没教过书。", [(0, "是同一个人。"), (1, "不是同一人。")])
    assert v["kind"] == "U" and "异人" in v["reason"]
    assert len(v["checks"][0]["depends"]) == 2


@pytest.mark.parametrize(
    "text,policy,side,purpose",
    [
        ("实际收了十五元。", "验收后最多收十元，只管常住登记户。", "L", "scope"),
        ("实际收了十五元。", "登记费最多收十元。", "L", "measure"),
        ("实际收了八元。", "站务费最高五元，特殊航线按附则办理。", "R", "scope"),
        ("交了五十元。", "资料费最高四十元，草案。", "R", "date"),
    ],
)
def test_policy_supplement_is_not_assumed(text, policy, side, purpose):
    v = read(text, policy, policy=1)
    assert v["kind"] == "U" and v["checks"][0]["side"] == side and v["checks"][0]["purpose"] == purpose


def test_calendar_and_disclosure_limits():
    p = "《到场办法》非节假日必须开到十七点，自2021年起施行。"
    a = "2022年5月一个周三十六点就关门，当日是普通工作日。"
    assert read(p, a, policy=0)["kind"] == "R"
    assert read(p.replace("，自2021年起施行", ""), a, policy=0)["kind"] == "U"
    assert read("登记过一百户。", "实际发米只发到九十户。")["kind"] == "N"
    assert (
        read("甲站首笔安置款首次进村账是2017年。", "甲站安置款第一次划入村集体账户是在2019年。")["kind"]
        == "T"
    )
    assert read("徐云出生于1998年。", "徐云生于1997年。")["kind"] == "U"


def test_refused_answer_and_unapproved_source_code():
    from paper_rag.consistency.fact_review import validate

    with pytest.raises(InputProblem):
        validate(
            [["measure", "matched", ["L", "b1"]], ["identity", "matched", ["R"]]],
            {"L": "L", "R": "R", "b1": "R"},
            "C",
            None,
        )
    v = read("受访者：他是同一人。", "有人说他是另一个人。")
    assert v["kind"] == "U" and any(x["act"] == "hearsay" for x in v["clauses"])


def test_stale_fact_coordinate_denied_when_file_replaced(fixture):
    ledger, core, _, files, _ = fixture
    b, r = start(fixture)
    b.update(pair_id=add(fixture, b, r)["pair_id"], basis_revision=0, gap_revision=0)
    row = ledger.handle("facts", b)["clauses"][0]
    path = core._project("Alpha") / files["乙"]["rel_path"]
    initial = path.read_bytes()
    try:
        path.write_bytes(initial.replace("两次".encode(), "三次".encode()))
        with pytest.raises(InputProblem):
            ledger.handle("facts", dict(b, fact_id=row["key"]))
    finally:
        path.write_bytes(initial)
    with pytest.raises(InputProblem):
        Ledger(core).handle("facts", b)
