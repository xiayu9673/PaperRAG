"""Phase eight uses isolated synthetic materials through the real project boundary."""

import pytest

from paper_rag.config import load_config
from tests.test_backup import library as library  # noqa: PLC0414
from tests.test_backup import restore, run
from tests.test_qualitative_ai import Assistant, plan
from tests.test_qualitative_comparison import Fieldwork, example
from tests.test_qualitative_findings import freeze, preview, render


def request(s, q):
    return s.write("explore/draft", question=q)


def program(d):
    return {k: d[k] for k in ("query", "view", "unit")}


def execute(s, d, **kw):
    v = s.write("explore/preview", plan=program(d))
    return s.write("explore/run", ticket=v["ticket"], confirmed=True, **kw)["result"]


def test_readable_draft_review_gate_and_matrix_parity(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    _i, _j, _parent, a, b, x, y = example(s)
    d = request(
        s, "按条形图比较甲村、乙村同一发言段中同时出现“干部代办”和“本人少跑”的资料数"
    )
    assert d["query"]["columns"] == [b] and d["query"]["cases"] == [x, y]
    assert d["unit"] == "sources" and d["view"] == "bar"
    v = s.write("explore/preview", plan=program(d))
    assert "同一发言段" in v["scope"] and v["cases"] == ["乙村", "甲村"]
    assert (
        s.request(
            "qa/explore/run", serial=s.book()["serial"], ticket=v["ticket"]
        ).status_code
        == 409
    )
    manual = s.matrix({"range": "segment", "intersect": a}, cases=[x, y], columns=[b])
    result = s.write("explore/run", confirmed=True, ticket=v["ticket"])["result"]
    assert result["rows"] == manual["rows"] and result["counts"] == manual["counts"]
    assert (
        s.request(
            "qa/explore/run",
            serial=s.book()["serial"],
            ticket=v["ticket"],
            confirmed=True,
        ).status_code
        == 409
    )
    d = request(s, "对比设点后区位为近的村庄，干部代办或本人少跑，按赋码次数做热力图")
    assert d["view"] == "heat" and d["unit"] == "marks"
    assert d["query"]["columns"] == [b, a]
    assert [r["case_id"] for r in execute(s, d)["rows"]] == [x]


def test_negative_boundaries_exclusion_and_missed_coverage(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    i, j, _, a, _b, _x, _y = example(s)
    d = request(s, "找出甲村中有干部代办、却没有提到自己少跑的材料")
    assert d["negative"] and d["excluded"] == [a] and d["warnings"]
    f = d["query"]["filters"]
    f["search"] = {"without": [a], "absence": "item"}
    assert execute(s, d)["counts"]["items"] == 1
    f["search"]["absence"] = "case"
    assert not execute(s, d)["counts"]["items"]
    f["search"]["absence"] = "source"
    v = execute(s, d)
    assert len(v["read_pending"]) == 1 and not v["counts"]["items"]
    s.write("explore/reading", id=i, complete=True, confirmed=True)
    assert not execute(s, d)["read_pending"]
    assert not execute(s, d)["counts"]["items"]
    s.mark(i, a, "withdraw")
    assert execute(s, d)["counts"]["items"] == 2
    s.write("explore/reading", id=j, complete=False, confirmed=True)
    assert not execute(s, d)["counts"]["items"]
    assert (
        s.request(
            "qa/explore/reading", id=i, complete=True, serial=s.book()["serial"]
        ).status_code
        == 409
    )
    (e.config.primary_dir / "Alpha" / "甲.txt").write_text("新版", "utf8")
    assert (
        s.request(
            "qa/explore/reading",
            id=i,
            complete=True,
            confirmed=True,
            serial=s.book()["serial"],
        ).status_code
        == 409
    )


def test_ambiguous_labels_phrase_and_untrusted_query(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    _i, _j, _, a, _b, _x, _y = example(s)
    p = s.create("时间负担")
    dup = s.create("本人少跑", p)
    d = request(s, "找出本人少跑的例子")
    assert set(d["ambiguities"][0]["codes"]) == {a, dup} and not d["query"]["columns"]
    d = request(s, "列出甲村干部代办且原句包含“青何村”的明细")
    assert execute(s, d)["counts"]["items"] == 1
    old = s.write("explore/preview", plan=program(d))
    s.create("后来建立")
    assert (
        s.request(
            "qa/explore/run",
            serial=s.book()["serial"],
            ticket=old["ticket"],
            confirmed=True,
        ).status_code
        == 409
    )
    for change in [{"view": "script"}, {"sql": "anything"}, {"unit": "people"}]:
        assert (
            s.request(
                "qa/explore/preview",
                plan={**program(d), **change},
                serial=s.book()["serial"],
            ).status_code
            == 409
        )
    (e.config.primary_dir / "Beta").mkdir()
    other = Fieldwork(c, e.config, "Beta")
    assert (
        other.request(
            "qa/explore/preview", plan=program(d), serial=other.book()["serial"]
        ).status_code
        == 409
    )


def test_agent_only_proposes_using_granted_aliases(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    i, _j, _, a, _b, x, _y = example(s)
    agent = Assistant(s)
    agent.bind(plan(s, items=[i], codes=[a], cases=[x]))
    request = {"columns": ["K1"], "cases": ["C1"], "view": "bar"}
    for bad in [
        {"columns": ["K2"]},
        {"cases": ["C2"]},
        {"view": "<html>"},
        {"sql": "arbitrary"},
    ]:
        assert (
            agent.request(
                "propose_analysis_plan", proposal="草案", query={**request, **bad}
            ).status_code
            == 409
        )
    result = agent.tool("propose_analysis_plan", proposal="草案", query=request)
    assert result == {"recorded": True, "scope_changed": False}
    entry = next(x for x in agent.detail()["audit"] if x["event"] == "助手建议")
    assert entry["data"]["query"]["query"]["columns"] == [a]
    assert s.write("explore/list")["queries"] == []
    s.call("qa/ai/revoke", task=agent.task, turn=1, confirmed=True)
    assert (
        agent.request(
            "propose_analysis_plan", proposal="草案", query=request
        ).status_code
        == 409
    )


def draw(s, edges, **opts):
    return s.write(
        "diagram/save",
        title="代办与出行",
        kind="mechanism",
        edges=edges,
        confirmed=True,
        **opts,
    )


def link(a, b, i, relation="促成"):
    return {
        "left": a,
        "right": b,
        "relation": relation,
        "decision": "有依据",
        "why": "现场口述",
        "refs": [{"id": i, "role": "支持"}],
    }


def test_graph_versions_and_source_guard(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    i, _j, _p, a, b, *_ = example(s)
    edges = [
        link("code:" + b, "code:" + a, i),
        {"left": "code:" + a, "right": "term:代办者的额外负担", "relation": "相关"},
    ]
    d = draw(s, edges)
    assert not s.write("diagram/detail", **d)["issue"]
    v = preview(s, diagrams=[d["id"]])
    assert list(v["report"]["sources"]) == [i]
    for fmt in ("md", "docx", "csv"):
        assert render(s, v, fmt).status_code == 200
    saved = freeze(s, v)
    s.apply("edit", a, definition="只看本人")
    assert s.write("diagram/detail", **d)["issue"]
    assert not preview(s, diagrams=[d["id"]])["report"]["rows"]
    assert render(s, v).status_code == 409
    assert (
        s.request(
            "qa/diagram/save",
            serial=s.book()["serial"],
            kind="mechanism",
            edges=edges,
            title="草稿",
            confirmed=True,
            **d,
        ).status_code
        == 409
    )
    newer = draw(s, edges, reviewed=True, **d)
    assert len(s.write("diagram/history", **d)["versions"]) == 2
    assert s.call("qa/snapshot", id=saved)["report"] == v["report"]
    older = s.write("diagram/archive", confirmed=True, **newer)
    assert s.write("diagram/detail", **older)["archived"]
    s.write("diagram/archive", confirmed=True, **older)
    (e.config.primary_dir / "Alpha" / "甲.txt").write_text("替换后", "utf8")
    assert s.write("diagram/detail", **d)["issue"]


def test_cycle_direction_and_human_control(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    i, j, _p, a, b, *_ = example(s)
    left, right = "code:" + a, "code:" + b
    edge = link(left, right, i, "先于")
    for invalid in [
        [edge, link(right, left, i, "先于")],
        [dict(edge, refs=[])],
        [dict(edge, decision="存在反例")],
        [dict(edge, left=right)],
        [dict(edge, relation="已证明因果")],
        [dict(edge, refs=[{"id": i, "role": "待核"}])],
    ]:
        assert (
            s.request(
                "qa/diagram/save",
                serial=s.book()["serial"],
                kind="concept",
                title="检验",
                edges=invalid,
                confirmed=True,
            ).status_code
            == 409
        )
    assert not s.write("diagram/list")["diagrams"]
    d = draw(s, [edge, link(right, left, j, "反馈")])
    (e.config.primary_dir / "Beta").mkdir()
    other = Fieldwork(c, e.config, "Beta")
    assert (
        other.request(
            "qa/diagram/detail", serial=other.book()["serial"], **d
        ).status_code
        == 409
    )
    assert (
        other.request(
            "qa/diagram/save",
            serial=other.book()["serial"],
            kind="concept",
            title="外来",
            edges=[edge],
            confirmed=True,
        ).status_code
        == 409
    )


@pytest.mark.parametrize("light", [True, False])
def test_queries_graph_backup_and_readings(library, light):
    from tests.test_qualitative_arguments import assertion, point

    e, c, _ = library
    s = Fieldwork(c, e.config)
    i, j, _p, a, _b, *_ = example(s)
    r = assertion(s, point(i))
    edges = [link("code:" + a, "argument:" + r["id"] + ":0", j)]
    d = draw(s, edges)
    q = request(s, "按条形图比较干部代办和本人少跑")
    s.write("explore/reading", id=i, complete=True, confirmed=True)
    m = execute(s, q, save="对照")
    snap = freeze(s, preview(s, matrix=True, query=q["query"], diagrams=[d["id"]]))
    backup = run(c, "create", light=light)
    assert backup["format"] == "PaperRAG/10"
    assert restore(c, backup)["switched"]
    s = Fieldwork(c, load_config(e.config.config_path))
    saved = s.write("explore/list")["queries"][0]
    assert (
        saved["name"] == "对照" and execute(s, saved["plan"])["counts"] == m["counts"]
    )
    assert s.write("explore/reading", id=i)["complete"]
    assert not s.write("diagram/detail", **d)["issue"]
    assert s.call("qa/snapshot", id=snap)["report"]["sources"]
    assertion(s, dict(point(i), text="范围变化"), **r)
    assert s.write("diagram/detail", **d)["issue"]


def test_negative_document_must_include_unlinked_marks_and_pending(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    first = s.save("甲.txt", "村名")
    second = s.save("甲.txt", "青何村")
    a, b = s.create("补件"), s.create("本人少跑")
    s.assign(first, a)
    s.case("一", [first])
    s.assign(second, b)
    s.write("explore/reading", id=first, complete=True, confirmed=True)
    d = request(s, "补件")
    d["query"]["filters"]["search"] = {"without": [b], "absence": "source"}
    assert not execute(s, d)["counts"]["items"]
    s.apply("edit", b, definition="改变定义")
    result = execute(s, d)
    assert (
        not result["counts"]["items"]
        and "待复核" in result["rows"][0]["cells"][0]["empty"]
    )
    d["query"]["filters"]["search"] = {"without": [b], "absence": "case"}
    assert execute(s, d)["counts"]["items"] == 1


def test_schedule_and_versioned_predicates(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    i, _j, _parent, a, _b, _x, _y = example(s)
    s.write("explore/reading", id=i, complete=True, confirmed=True)
    d = request(s, "列出甲村已通读的干部代办原话")
    assert execute(s, d)["counts"]["items"] == 2
    v = preview(s, matrix=True, query=d["query"])
    saved = freeze(s, v)
    s.write("explore/reading", id=i, complete=False, confirmed=True)
    assert not execute(s, d)["counts"]["items"]
    assert render(s, v).status_code == 409
    assert s.call("qa/snapshot", id=saved)["report"]["matrix"]["counts"]["items"] == 2
    s.apply("archive", a)
    assert (
        s.request(
            "qa/explore/preview",
            serial=s.book()["serial"],
            plan={"view": "matrix", "unit": "items", "query": {"columns": [a]}},
        ).status_code
        == 409
    )


def test_diagram_origin_and_attachment_deletion(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    i, j, _parent, a, _b, _x, _y = example(s)
    event = s.write(
        "process-save", kind="event", title="试点", start="2023", claims=[{"id": i}]
    )
    d = draw(s, [link("event:" + event["id"], "code:" + a, j)])
    s.write(
        "process-save",
        kind="event",
        title="试点调整",
        start="2024",
        claims=[{"id": i}],
        **event,
    )
    assert s.write("diagram/detail", **d)["issue"]
    draw(s, [link("event:" + event["id"], "code:" + a, j)], reviewed=True, **d)
    target = {"kind": "item", "id": j, "rev": s.call("qa/item", id=j)["item"]["rev"]}
    p = s.call("removal/preview", **target)
    assert p["diagrams"] == 1
    s.call("removal/confirm", ticket=p["ticket"], confirmed=True)
    assert s.write("diagram/detail", **d)["issue"]
    assert not preview(s, diagrams=[d["id"]])["report"]["rows"]


def test_readonly_project_removal_preserves_original(tmp_path):
    from contextlib import closing

    from starlette.testclient import TestClient

    from paper_rag.config import add_mounted_primary_project
    from paper_rag.qualitative import EXPLORATION_TABLES
    from paper_rag.web_server import create_app
    from tests.test_rag_pipeline import _write_test_config
    from tests.test_review_pipeline import make_engine

    folder = tmp_path / "只读来源"
    folder.mkdir()
    source = folder / "甲.txt"
    raw = "村名是什么？\n\n原来叫青何村。".encode()
    source.write_bytes(raw)
    cfg = _write_test_config(tmp_path)
    add_mounted_primary_project(cfg, "仅核对", folder)
    with closing(make_engine(cfg)) as e, TestClient(create_app(engine=e)) as c:
        s = Fieldwork(c, e.config, "仅核对")
        i, j, _p, a, b, *_ = example(s)
        s.write("explore/reading", id=i, complete=True, confirmed=True)
        execute(s, request(s, "列出本人少跑的原话"), save="本地测试")
        draw(s, [link("code:" + a, "code:" + b, j)])
        impact = s.call("impact")
        assert impact["diagrams"] == impact["queries"] == impact["readings"] == 1
        assert c.post(
            "/api/project/delete", json={"project": "仅核对", "confirmed": True}
        ).is_success
        for table in EXPLORATION_TABLES:
            assert not e.studio_store._conn.execute(
                f"SELECT 1 FROM {table} WHERE space_id=?", (s.scope["space_id"],)
            ).fetchone()
        assert source.read_bytes() == raw and list(folder.iterdir()) == [source]


def test_number_of_cases_and_aliases_never_silently_resolve_negation(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    i, _j, _, a, _b, _x, _y = example(s)
    new = s.create("需要补件")
    s.assign(i, new)
    q = request(s, "找出两个村中有人提到补件、却没有提到自己少跑的访谈")
    assert q["query"]["columns"] == [new] and q["excluded"] == [a]
    assert q["negative"] and q["warnings"] and not q["query"]["cases"]
    assert q["query"]["filters"]["search"]["interview"]
    assert not request(s, "只看直接赋码，不含子码的办事负担")["negative"]


def test_instructions_surfaces():
    from pathlib import Path

    from scripts.pack_macos_lite import README_MAC_FULL_TXT, README_MAC_TEST_TXT

    root = Path(__file__).resolve().parents[1]
    for text in (
        README_MAC_FULL_TXT,
        README_MAC_TEST_TXT,
        *(
            (root / page).read_text("utf8")
            for page in [
                "README.md",
                "USAGE.md",
                "安装与体验指南.md",
                ".github/workflows/release.yml",
                "docs/CHANGELOG_2026-12-20_v2.3.0.md",
            ]
        ),
    ):
        for word in ["组合查询", "机制图", "热力图"]:
            assert word in text, word
    assert "browser_explore_e2e" in (root / ".github/workflows/ci.yml").read_text(
        "utf8"
    )
