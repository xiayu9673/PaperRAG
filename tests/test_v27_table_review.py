"""Local synthetic fixtures exercised through both registered MCP entry points."""

from __future__ import annotations

import json
import pytest
import pymupdf

from paper_rag.feedback import InputProblem
from paper_rag.table_review import calculate, review
from tests.test_backup import library as library
from tests.test_research_notebook import connection
from tests.test_evidence_workbench import Studio
from tests.test_v27_compact_delivery import (
    _isolated,
    _tools,
    project as project,
    kb as kb,
)


def grid(path):
    with pymupdf.open() as doc:
        for n in range(3):
            p = doc.new_page(width=445, height=340)

            def put(x, y, t):
                p.insert_text((x, y), t, fontname="china-s", fontsize=11)

            title = (
                "表3 交接清单"
                if n == 0
                else "表3 交接清单（续）"
                if n == 1
                else "表4 交接清单（续）"
            )
            put(38, 46, title)
            put(38, 65, "单位：吨")
            rows = [
                ["区段", "2023年", "2024年"],
                ["西段", "12.00", "13.10"],
                ["东段", "12.00", "13.20"],
                ["合计", "24.00", "26.30"],
                ["待核", "", "0"],
            ]
            if n:
                rows[1][0] = "南段"
            for i in range(len(rows) + 1):
                p.draw_line((30, 80 + 32 * i), (405, 80 + 32 * i))
            for j in range(4):
                p.draw_line((30 + 125 * j, 80), (30 + 125 * j, 240))
            for r, items in enumerate(rows):
                for c, text in enumerate(items):
                    if text:
                        put(40 + 125 * c, 102 + 32 * r, text)
            put(38, 259, "注：不含在途。")
            if n == 1:
                p.set_rotation(90)
        doc.save(path)


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    with _isolated(tmp_path_factory.mktemp("table-review")) as engine:
        root = engine.config.primary_dir / "Alpha"
        root.mkdir()
        for folder in (root, engine.config.theory_dir):
            grid(folder / "cargo.pdf")
        assert not engine.sync_primary().errors and not engine.sync_theory().errors
        yield {p: _tools(p) for p in (None, "Alpha")}


def lookup(tool, kb):
    opts = dict(kb=kb, relative_path="cargo.pdf", max_bytes=10000)
    if kb == "primary":
        opts["project"] = "Alpha"
    data = json.loads(tool["read_document_excerpt"](**opts))
    src = data["source"]
    return dict(
        opts, revision=src["revision"], layout=src["layout"], page_start=1, page_end=3
    )


def test_mcp_grid(tools, kb, project):
    api = tools[project]
    opts = lookup(api, kb)

    def read(req, **extra):
        raw = api["read_document_excerpt"](**(opts | dict(table_request=req) | extra))
        assert len(raw.encode()) <= extra.get("max_bytes", 10000)
        return json.loads(raw)

    first = read({"query": "东段 2024"}, max_bytes=2400)
    assert first.get("cells"), first
    assert (
        first["cells"][0]["label"] == "东段" and first["cells"][0]["header"] == "2024年"
    )
    assert first["verified"] is False and first["next_cursor"]
    assert "error" in read({}, cursor=first["next_cursor"])
    got = []
    page = first
    while True:
        got.extend(page["cells"])
        if not page["next_cursor"]:
            break
        page = read({"query": "东段 2024"}, max_bytes=2400, cursor=page["next_cursor"])
    assert len(got) == len({c["id"] for c in got}) == 24
    cells = {(c["page"], c["row"], c["col"]): c for c in got}

    def calc(op, *positions, **extra):
        return read(dict(op=op, ids=[cells[k]["id"] for k in positions], **extra))

    a, b, c = (1, 1, 2), (1, 2, 2), (1, 3, 2)
    assert cells[a]["unit"] == "吨" and "在途" in str(cells[a]["notes"])
    assert cells[a]["text"] == cells[b]["text"] and cells[a]["box"] != cells[b]["box"]
    assert cells[a]["label_box"] and cells[a]["header_boxes"]
    assert cells[2, 1, 2]["origin"] == [1, 1] and cells[3, 1, 2]["warning"]
    assert calc("compare", a, b, c)["calculation"]["delta"] == "0.00"
    assert calc("sum", a, (2, 1, 2))["calculation"]["value"] == "24.00"
    assert (
        calc("difference", a, (1, 1, 3), direction="下降")["calculation"][
            "direction_matches"
        ]
        is False
    )
    for pair in [(a, a), (a, (1, 4, 2)), (a, c), (a, (3, 1, 2)), (a, (1, 1, 3))]:
        assert "error" in calc("sum", *pair)
    for args in (
        {"layout": "changed"},
        {"revision": "old"},
        {"page_end": 9},
        {"ranges": []},
        {"page_start": 0},
        {"project": "Beta"},
    ):
        if "project" not in args or kb == "primary":
            assert "error" in read({}, **args)
    assert "error" in read(
        {"op": "sum", "ids": [cells[a]["id"], cells[b]["id"]]}, page_end=1
    )
    assert "error" in read(
        {"op": "sum", "ids": ["fake", cells[b]["id"]], "value": "123"}
    )


def cell(text, unit="万元", label="甲", **extra):
    return dict(
        text=text,
        unit=unit,
        label=label,
        origin=[1, 1],
        header="支出",
        date="2024年",
        layer="native",
        col=2,
        box=[0, 0, 1, 1],
        **extra,
    )


def test_decimal_and_denominators():
    a = cell("1.23")
    b = cell("2,000", "元", "乙")
    assert calculate([a, b], "sum")["value"] == "1.4300"
    assert calculate([a, b, cell("1.44", label="合计")], "compare")["possible_rounding"]
    assert not calculate([a, b, cell("1.46", label="合计")], "compare")[
        "possible_rounding"
    ]
    for text in ("", "—", "1,2", "1.2*", "1万元/户", "1e12", "(30)"):
        with pytest.raises(InputProblem):
            calculate([a, cell(text, label="乙")], "sum")
    for other in ("人次", "样点", ""):
        with pytest.raises(InputProblem):
            calculate([cell("12", "人"), cell("19", other, "乙")], "difference")
    with pytest.raises(InputProblem):
        calculate([cell("0"), b], "change")
    change = [cell("21.0%", "%"), cell("42%", "%", "乙")]
    assert calculate(change, "difference")["unit"] == "百分点"
    assert calculate(change, "change")["value"] == "100"
    with pytest.raises(InputProblem):
        calculate(change, "sum")
    assert review({1: dict(tables=[], uncertain=False)}, "", {})[0][
        "unresolved_pages"
    ] == [1]


@pytest.mark.parametrize(
    "a,b",
    [
        ("2024-01", "2024-02"),
        ("1月", "2月"),
        ("2024年1月1日", "2024年1月2日"),
        ("第一季度", "第二季度"),
    ],
)
def test_periods_and_continuation_notes(a, b):
    from paper_rag.table_review import _PERIOD, _linked

    t = dict(
        title="表8 计量",
        columns=["地点", "净重"],
        date="",
        unit="吨",
        notes=["注：不含在途。"],
    )
    assert _linked(t, dict(t, title=t["title"] + "（续）"))
    assert not _linked(t, dict(t, title=t["title"] + "（续）", notes=["注：含在途。"]))
    assert _PERIOD.findall(a) == [a] and _PERIOD.findall(b) == [b]
    with pytest.raises(InputProblem):
        calculate(
            [dict(cell("12", label=a), date=a), dict(cell("13", label=b), date=b)],
            "sum",
        )


def test_footnotes_and_unsupported_scales():
    from paper_rag.table_review import _match, _unit

    assert not _match("48①") and not _match("10²")
    assert _match("１２.５") and _match("123.4万元")
    assert not _unit("20", "人均收入", "甲", "元")
    assert not _unit("20", "收入（元/户）", "甲", "元")
    assert _unit("20", "人数（人次）", "甲", "") == "人次"
    assert _unit("20", "支出（万元）", "甲", "元") == "万元"
    assert not _unit("20户", "人口", "甲", "人")


def test_annotated_value_and_two_possible_successors(tmp_path):
    from paper_rag.table_layout import extract
    from paper_rag.table_review import cells

    path = tmp_path / "marks.pdf"
    grid(path)
    with pymupdf.open(path) as doc:
        p = doc[0]
        p.add_freetext_annot((160, 215, 185, 236), "234", fontsize=10)
        p.add_freetext_annot((38, 265, 260, 292), "Note: private text", fontsize=10)
        assert "234" in p.get_text()
        first = extract(p)
        assert first[0]["rows"][-1][1]["text"] == "" and "private text" not in str(
            first
        )
        second = extract(doc[1])
        output = cells({1: {"tables": first}, 2: {"tables": second + second}}, "test")
        assert {tuple(c["origin"]) for c in output} == {(1, 1), (2, 1), (2, 2)}
        assert all(c["warning"] for c in output if c["page"] == 2)


def test_separate_year_column_not_a_quantity(tmp_path):
    from paper_rag.table_layout import extract
    from paper_rag.table_review import cells

    path = tmp_path / "years.pdf"
    grid(path)
    with pymupdf.open(path) as doc:
        table = extract(doc[0])[0]
    table["columns"][1:] = ["年份", "库存"]
    table["rows"] = table["rows"][:2]
    for n, row in enumerate(table["rows"]):
        row[1].update(text=str(2021 + n), header="年份")
        row[2].update(header="库存")
    results = cells({1: {"tables": [table]}}, "test")
    assert [(r["date"], r["col"]) for r in results] == [("2021", 3), ("2022", 3)]
    with pytest.raises(InputProblem):
        calculate(results, "sum")
    with pytest.raises(InputProblem):
        calculate([cell("10"), cell("5", label="其中乙")], "compare")


def test_table_receipts_cover_only_visible_coordinates_and_stop_at_revocation(library):
    engine, client, _ = library
    grid(engine.config.theory_dir / "cargo.pdf")
    assert not engine.sync_theory().errors
    studio = Studio(client, engine.config)
    book = studio.call("research/create", title="核对原表")["id"]
    reader = connection(client, studio, book, readonly=True)
    opts = dict(kb="theory", relative_path="cargo.pdf")
    source = reader("read_document_excerpt", **opts)["source"]
    assert "delivery_id" not in source
    params = dict(
        opts,
        revision=source["revision"],
        layout=source["layout"],
        page_start=1,
        page_end=3,
        max_bytes=2400,
        table_request={},
    )
    data = reader("read_document_excerpt", **params)
    assert data["cells"] and data.get("next_cursor") and "delivery_id" not in data
    assert reader("get_research_brief")["delivery_count"] == 0
    writer = connection(client, studio, book)
    seen = writer("read_document_excerpt", **params)
    locations = studio.call("research/brief", book=book)["last_read"][0]["locations"]
    assert all(key not in str(locations) for key in ["交接清单", "在途", "12.00"])
    assert [x["cell_id"] for x in locations] == [c["id"] for c in seen["cells"]]
    studio.call("research/revoke")
    assert not writer("read_document_excerpt", cursor=seen["next_cursor"], **params)[
        "authorized"
    ]
    assert not writer("search_primary", query="村名", cross_interview=True)[
        "authorized"
    ]


def test_cells_cannot_be_reused_after_replacement_or_across_projects(tmp_path):
    from tests.test_ocr_concurrency import library as isolated
    from tests.test_v27_scan_proof import opened, proof, reject

    with isolated(tmp_path, "primary") as (engine, client, folder, scope):
        rel = "cargo.pdf"
        path = folder / rel
        grid(path)
        other = engine.config.primary_dir / "Other"
        other.mkdir()
        (other / rel).write_bytes(path.read_bytes())
        assert not engine.sync_primary().errors
        scope.update(rel_path=rel)
        pinned = opened(client, scope)
        rows = proof(client, pinned, "tables", page=1)["cells"]
        opts = dict(
            page=1,
            table_request={"op": "difference", "ids": [c["id"] for c in rows[:2]]},
        )
        assert proof(client, pinned, "tables", **opts)["calculation"]["value"] == "1.10"
        reject(client, pinned, "tables", cursor="unknown", **opts)
        second = opened(client, dict(scope, project="Other"))
        reject(client, second, "tables", **opts)
        reject(client, scope, "tables", research_binding="external", **opts)
        with pymupdf.open(path) as doc:
            doc[0].insert_text((80, 310), "Changed")
            doc.saveIncr()
        reject(client, pinned, "tables", **opts)
        assert not engine.sync_primary().errors
        reject(client, opened(client, scope), "tables", **opts)
