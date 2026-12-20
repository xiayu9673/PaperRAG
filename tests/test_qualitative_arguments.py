"""End-to-end local research judgments, evidence contexts and scoped second reads."""

import pytest

from paper_rag.config import load_config
from tests.test_backup import library as library  # noqa: PLC0414
from tests.test_backup import restore, run
from tests.test_qualitative_comparison import Fieldwork, cell, summary
from tests.test_qualitative_findings import freeze, preview, render


def point(i, decision="支持"):
    return {
        "text": "本人少跑",
        "decision": decision,
        "why": "当事人亲述",
        "refs": [{"id": i, "role": "支持", "reason": "未再进城"}],
    }


def assertion(s, *points, **kw):
    return s.write(
        "argument/save", title="代办成本", points=list(points), confirmed=True, **kw
    )


def sample(s):
    i = s.save("甲.txt", "村名")
    j = s.save("甲.txt", "原来")
    return i, j


def test_checks_and_history(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    i, j = sample(s)
    first = point(i)
    other = {
        "text": "家庭负担减少",
        "decision": "需补证",
        "gap": "亲属的车费",
        "refs": [{"id": j, "role": "可能反例"}],
    }
    record = assertion(s, first, other)
    for data in [
        dict(first, refs=[]),
        dict(first, refs=first["refs"] + other["refs"]),
        dict(first, why=""),
        dict(first, decision="存在反例"),
        dict(other, gap=""),
        dict(first, decision="有条件支持"),
        dict(first, refs=first["refs"] * 2),
    ]:
        assert (
            s.request(
                "qa/argument/save",
                serial=s.book()["serial"],
                title="命题",
                points=[data],
                confirmed=True,
            ).status_code
            == 409
        )
    view = preview(s, arguments=[record["id"]])
    assert len(view["report"]["sources"]) == 2
    assert render(s, view).status_code == 200
    snap = freeze(s, view)
    new = assertion(s, dict(first, decision="有条件支持", scope="前期"), **record)
    assert render(s, view).status_code == 409
    assert len(s.write("argument/history", id=record["id"])["versions"]) == 2
    assert s.write("argument/detail", id=record["id"])["points"][0]["scope"] == "前期"
    assert (
        s.request(
            "qa/argument/archive", serial=s.book()["serial"], confirmed=True, **record
        ).status_code
        == 409
    )
    s.write("argument/archive", confirmed=True, **new)
    assert not preview(s, arguments=[new["id"]])["report"]["rows"]
    assert s.call("qa/snapshot", id=snap)["report"] == view["report"]


def test_argument_stale_sources_and_notes(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    i, j = sample(s)
    n = s.write("note", kind="分析", title="证据", body="观察", items=[i])
    arg = assertion(s, point(i), origin={"kind": "note", "id": n["id"], "rev": 1})
    s.write(
        "note", kind="分析", title="证据更新", body="观察", items=[i], id=n["id"], rev=1
    )
    assert s.write("argument/detail", id=arg["id"])["upstream"]
    assert not preview(s, arguments=[arg["id"]])["report"]["rows"]
    (e.config.primary_dir / "Beta").mkdir()
    b = Fieldwork(c, e.config, "Beta")
    assert (
        b.request(
            "qa/argument/detail", id=arg["id"], serial=b.book()["serial"]
        ).status_code
        == 409
    )
    assert (
        b.request(
            "qa/argument/save",
            confirmed=True,
            title="外来",
            points=[point(i)],
            serial=b.book()["serial"],
        ).status_code
        == 409
    )
    (e.config.primary_dir / "Alpha" / "甲.txt").write_text("已替换", "utf8")
    assert i in s.write("argument/detail", id=arg["id"])["issues"]
    assert (
        s.request(
            "qa/argument/save",
            serial=s.book()["serial"],
            confirmed=True,
            title="命题",
            points=[point(j)],
        ).status_code
        == 409
    )


@pytest.mark.parametrize("light", [True, False])
def test_restore_argument(library, light):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    i, _j = sample(s)
    a = assertion(s, point(i))
    saved = freeze(s, preview(s, arguments=[a["id"]]))
    package = run(c, "create", light=light)
    assert package["format"] == "PaperRAG/9"
    assert restore(c, package)["switched"]
    s = Fieldwork(c, load_config(e.config.config_path))
    assert s.write("argument/detail", id=a["id"])["points"][0]["why"] == "当事人亲述"
    assert s.call("qa/snapshot", id=saved)["report"]["rows"][0]["section"] == "研究论证"


def test_intersections_and_changed_cell(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    path = e.config.primary_dir / "Alpha"
    (path / "原句.txt").write_text("甲乙丙丁戊己庚辛。\n\n原文第二段", "utf8")
    one, two, three, four, five, six = [
        s.save("原句.txt", x)
        for x in ("甲乙丙丁", "丁戊己", "乙丙", "戊己", "庚辛", "第二段")
    ]
    foreign = s.save("甲.txt", "村名")
    a, b, d, _f = [s.create(k) for k in ("负担", "代办", "亲属", "无关")]
    for i in [one, two, three, five, six, foreign]:
        s.assign(i, a)
    s.assign(two, b)
    s.assign(three, d)
    s.assign(four, d)
    case = s.case("一", [one, two, three, four, five, six, foreign])
    other = s.case("二", [foreign])

    def cross(mode, also=None):
        return s.matrix(
            {"intersect": b, "range": mode, "also": also or []}, columns=[a]
        )

    for mode, n in [
        ("item", 1),
        ("overlap", 2),
        ("segment", 4),
        ("source", 5),
        ("case", 6),
    ]:
        v = cross(mode)
        assert cell(v, case, a)["counts"]["items"] == n
        assert cell(v, other, a)["counts"]["items"] == 0
    # one intersects two and three, but there is no common nonempty interval.
    assert [x["id"] for x in cell(cross("overlap", [d]), case, a)["evidence"]] == [two]
    m = cross("source", [d])
    anchor = cell(m, case, a)
    assert {r["id"] for r in anchor["witnesses"]} == {two, three, four}
    s.write("summary", **summary(m, case, a))
    detail = preview(s, matrix=True, query={"filters": m["filters"], "columns": [a]})
    assert four in detail["report"]["sources"]
    record = assertion(
        s,
        point(two),
        origin={
            "kind": "cell",
            "filters": m["filters"],
            "basis": anchor["basis"],
            "case_id": case,
            "code_id": a,
        },
    )
    assert not s.write("argument/detail", id=record["id"])["upstream"]
    s.mark(four, d, "withdraw")
    assert s.write("argument/detail", id=record["id"])["upstream"]
    assert cell(cross("source", [d]), case, a)["outdated"]


def test_directed_review_scope_no_answers_and_resume(library):
    from tests.test_qualitative_ai import Assistant, plan, reply
    from tests.test_qualitative_insights import insights, setup, setup_task

    engine, client, _ = library
    s, _src, opts = setup(engine, client)
    a = setup_task(s, opts)
    a.tool("finish_analysis_task", insights=insights())
    rows = s.call("qa/ai/focus", task=a.task)
    assert rows["available"] == 2
    assert "归纳和比较均引用" in rows["rows"][0]["flags"]
    assert sum("按来源抽查" in x["flags"] for x in rows["rows"]) == 1
    extra = s.save("甲.txt", "原来")
    code = s.create("交件", definition="向窗口交材料", example="保密示例")
    focus = {
        "parent": a.task,
        "rev": rows["rev"],
        "kind": "反例复核",
        "groups": [1],
        "extras": [extra],
    }
    kwargs = {
        "codes": [code],
        "goals": ["verify"],
        "claim": "材料都交到了窗口",
        "focus": focus,
    }
    v = plan(s, **kwargs)
    assert v["focus"]["total"] == 2 and v["focus"]["selected"] == 1
    b = Assistant(s)
    grant = b.bind(v)
    assert grant["stage"] == "review" and "focus" not in grant
    batch = b.tool("get_analysis_batch")
    assert [x["text"] for x in batch["units"]] == [
        "𠮷说，村干部替我交。村干部替我交。",
        "原来",
    ]
    assert batch["units"][1]["supplement"]
    assert all(not x["cases"] for x in batch["units"])
    for hidden in (a.task, "保密示例", "乙有自交", "我是自己去的", "甲.txt", "甲组"):
        assert hidden not in repr((grant, batch, b.tool("get_codebook")))
    assert b.request("get_analysis_context", unit="U1").status_code == 409
    b.tool("submit_analysis_batch", **reply(batch))
    response = {
        "kind": "verify",
        "title": "待确认",
        "statement": "可能为亲属代交",
        "limit": "尚缺身份",
        "refs": [{"unit": "U2", "role": "可能反例", "whole": True}],
    }
    assert b.request("finish_analysis_task", insights=[response]).status_code == 409
    response["refs"].append({"unit": "U1", "role": "待核", "whole": True})
    b.tool("finish_analysis_task", insights=[response])
    assert b.detail()["focus"]["received"] == b.detail()["focus"]["extra_received"] == 1
    assert not s.catalog()["notes"]
    assert (
        s.request(
            "qa/ai/preview",
            **dict(
                kwargs,
                question="覆盖",
                recipient="测试",
                focus={**focus, "groups": [4]},
            ),
        ).status_code
        == 409
    )
    package = run(client, "create")
    assert package["format"] == "PaperRAG/9" and restore(client, package)["switched"]
    fresh = Fieldwork(client, load_config(engine.config.config_path))
    assert fresh.call("qa/ai/detail", task=b.task)["focus"]["total"] == 2


def test_argument_focus_and_stale_preview(library):
    from tests.test_qualitative_ai import Assistant, plan

    e, c, _ = library
    s = Fieldwork(c, e.config)
    i, j = sample(s)
    a = assertion(s, point(i))
    focus = {"argument": a["id"], "rev": 1, "point": 0, "items": [i], "extras": [j]}
    p = plan(s, focus=focus)
    assert p["goals"] == ["verify"] and p["claim"] == "本人少跑"
    assert (
        s.request(
            "qa/ai/preview",
            question="核验",
            recipient="接收方",
            focus={**focus, "items": [j]},
        ).status_code
        == 409
    )
    assertion(s, dict(point(i), text="变更命题"), **a)
    assistant = Assistant(s)
    assert (
        s.request(
            "qa/ai/grant", ticket=p["ticket"], code=assistant.claim(), confirmed=True
        ).status_code
        == 409
    )


def test_focus_full_subset_sampling_extra_and_fresh_identity(library):
    from tests.test_qualitative_ai import Assistant, plan, reply

    e, c, _ = library
    s = Fieldwork(c, e.config)
    path = e.config.primary_dir / "Alpha" / "新访谈.txt"
    path.write_text("\n\n".join(f"本人原话 {i} 必须核实。" for i in range(19)), "utf8")
    assert not e.sync_primary().errors
    a = Assistant(s)
    v = plan(s, mode="full", documents=[{"path": path.name, "edition": "original"}])
    a.bind(v)
    for k in v["batches"]:
        a.tool("submit_analysis_batch", **reply(a.tool("get_analysis_batch", batch=k)))
    a.tool("finish_analysis_task")
    q = s.call("qa/ai/focus", task=a.task)
    assert len(q["rows"]) == 19
    extra = s.save("甲.txt", "原来")
    selected = list(range(2, 13))
    spec = {
        "parent": a.task,
        "rev": q["rev"],
        "kind": "分层抽查",
        "groups": selected,
        "extras": [extra],
    }
    initial = plan(s, focus=spec)
    b = Assistant(s)
    b.bind(initial)
    batch = b.tool("get_analysis_batch")
    assert (
        batch["units"][0]["unit"] == "U1"
        and batch["units"][0]["text"] == "本人原话 1 必须核实。"
    )
    b.tool("submit_analysis_batch", **reply(batch))
    s.call("qa/ai/revoke", task=b.task, confirmed=True, turn=1)
    assert b.request("get_analysis_batch").status_code == 409
    resume = plan(s, task=b.task)
    assert resume["batches"] == ["B2"] and resume["focus"]["received"] == 8
    other = Assistant(s)
    other.bind(resume)
    last = other.tool("get_analysis_batch")
    assert len(last["units"]) == 4 and last["units"][-1]["supplement"]
    other.tool("submit_analysis_batch", **reply(last))
    other.tool("finish_analysis_task")
    assert other.detail()["focus"]["received"] == 11
    backup = run(c, "create", light=True)
    assert restore(c, backup)["switched"]


def test_temporal_conflicts_are_not_synonyms():
    from paper_rag.qualitative.nearby import rank, signals

    a, b, c, d = [
        {"name": name, "id": str(n)}
        for n, name in enumerate(["评审前反馈", "评审后反馈", "本人递交", "自己提交"])
    ]
    assert "时点" in signals(a, b)
    assert "时点" in signals({"name": "搬迁以前"}, {"name": "搬迁之后"})
    pairs, _ = rank([a, b, c, d])
    assert pairs[0]["relation"] == "可能同义"
    assert pairs[-1]["relation"] == "可能相反"
    assert (
        rank(
            [
                {"id": "1", "name": "制度"},
                {"id": "2", "name": "制度实施", "parent_id": "1"},
            ]
        )[0][0]["relation"]
        == "可能上下位"
    )


def test_manual_supplements_are_separate_and_archive_safe(library):
    from tests.test_qualitative_insights import insights, setup, setup_task

    e, c, _ = library
    s, _path, opts = setup(e, c)
    a = setup_task(s, opts)
    a.tool("finish_analysis_task", insights=insights())
    accept = {
        "task": a.task,
        "ordinal": 3,
        "decision_rev": 0,
        "decision": "accept",
        "title": "范围",
        "body": "我记录的判断",
        "confirmed": True,
    }
    for keys in (["U2"], ["U1", "U1"], ["U42"]):
        assert (
            s.request("qa/ai/insight-decide", supplements=keys, **accept).status_code
            == 409
        )
    s.call("qa/ai/insight-decide", supplements=["U1"], **accept)
    entry = a.detail()["insights"][2]
    assert len(entry["refs"]) == 1
    assert entry["history"][0]["details"]["supplements"] == ["U1"]
    assert len(s.catalog()["notes"][0]["items"]) == 2
    backup = run(c, "create")
    assert restore(c, backup)["switched"]


def test_cross_checked_scope_without_revealing_disagreements(library):
    from tests.test_qualitative_ai import Assistant, plan
    from tests.test_qualitative_curation import Tidy, rounds

    e, c, _ = library
    s = Tidy(c, e.config)
    a, b = rounds(s)
    review = s.call("qa/ai/focus", task=a.task, other=b.task)
    assert sum("两轮有分歧" in row["flags"] for row in review["rows"]) == 2
    focus = {
        "parent": a.task,
        "rev": review["rev"],
        "groups": [1, 2],
        "kind": "码本应用",
    }
    assert (
        s.request(
            "qa/ai/preview", focus=focus, recipient="助手", question="核对"
        ).status_code
        == 409
    )
    code = s.create("地点")
    agent = Assistant(s)
    grant = agent.bind(plan(s, focus=focus, codes=[code]))
    assert grant["stage"] == "apply"
    batch = agent.tool("get_analysis_batch")
    assert all("flags" not in u and u["cases"] == [] for u in batch["units"])
    assert "村名记录" not in repr((grant, batch)) and a.task not in repr(grant)


def test_original_claim_change_invalidates_active_lease_and_confirmed_export(library):
    from tests.test_qualitative_ai import Assistant, plan

    e, c, _ = library
    s = Fieldwork(c, e.config)
    i, j = sample(s)
    arg = assertion(s, point(i))
    current = preview(s, arguments=[arg["id"]], quotes=True)
    for fmt in ("md", "csv", "docx"):
        assert render(s, current, fmt).status_code == 200
    agent = Assistant(s)
    agent.bind(
        plan(
            s,
            focus={
                "argument": arg["id"],
                "rev": 1,
                "point": 0,
                "items": [i],
                "extras": [j],
            },
        )
    )
    assertion(s, dict(point(i), text="改动判断"), **arg)
    assert agent.request("get_analysis_batch").status_code == 409
    assert render(s, current, "docx").status_code == 409


def test_external_argument_teardown_and_item_deletion(tmp_path):
    from contextlib import closing

    from starlette.testclient import TestClient

    from paper_rag.config import add_mounted_primary_project
    from paper_rag.web_server import create_app
    from tests.test_rag_pipeline import _write_test_config
    from tests.test_review_pipeline import make_engine

    root = tmp_path / "只读"
    root.mkdir()
    path = root / "甲.txt"
    raw = "村名是什么？\n\n原来叫青何村。".encode()
    path.write_bytes(raw)
    cfg = _write_test_config(tmp_path)
    add_mounted_primary_project(cfg, "挂载", root)
    with (
        closing(make_engine(cfg)) as engine,
        TestClient(create_app(engine=engine)) as c,
    ):
        s = Fieldwork(c, engine.config, "挂载")
        i, _j = sample(s)
        record = assertion(s, point(i))
        assert s.call("impact")["arguments"] == 1
        target = {
            "kind": "item",
            "id": i,
            "rev": s.call("qa/item", id=i)["item"]["rev"],
        }
        p = s.call("removal/preview", **target)
        assert p["arguments"] == 1
        s.call("removal/confirm", ticket=p["ticket"], confirmed=True)
        assert i in s.write("argument/detail", id=record["id"])["issues"]
        assert not preview(s, arguments=[record["id"]])["report"]["rows"]
        assert c.post(
            "/api/project/delete", json={"project": "挂载", "confirmed": True}
        ).is_success
        assert not engine.studio_store._conn.execute(
            "SELECT 1 FROM qa_arguments"
        ).fetchone()
        assert path.read_bytes() == raw and list(root.iterdir()) == [path]
