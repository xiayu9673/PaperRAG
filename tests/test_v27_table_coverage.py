"""Synthetic omissions are review locations, never proof that a table is complete."""

import json

import pymupdf
import pytest

from paper_rag.feedback import InputProblem
from paper_rag.pdf_worker import pdf_task
from paper_rag.research import reading
from paper_rag.table_layout import extract, from_regions
from paper_rag.table_review import calculate, deliver, review
from tests.test_ocr_concurrency import library
from tests.test_v27_scan_proof import opened, proof, reject
from tests.test_v27_table_layout import _ocr


def _draw(page, top, title, fault=None):
    """Three columns and three data rows. The gap is in the second data row."""

    def put(x, y, text):
        if text:
            page.insert_text((x, y), text, fontname="china-s", fontsize=10)

    put(45, top - 35, title)
    put(45, top - 17, "单位：件")
    rows = [
        ["仓区", "到件", "到件" if fault == "duplicate" else "发件"],
        ["松", "15", "18"],
        ["竹", "718" if fault == "merge" else "21", "23"],
        ["梅", "0", "41"],
    ]
    if fault in {"merge", "blank"}:
        rows[2][2] = ""
    if fault == "rowspan":
        rows[3][0] = ""
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            put(45 + 115 * c, top + 16 + r * 25, value)
    if fault == "overlap":
        put(259, top + 67, "90124")
    for i in range(5):
        y = top + i * 25
        page.draw_line((155 if fault == "rowspan" and i == 3 else 40, y), (385, y))
    for i in range(4):
        x = 40 + i * 115
        if fault == "merge" and i == 2:
            page.draw_line((x, top), (x, top + 50))
            page.draw_line((x, top + 75), (x, top + 100))
        else:
            page.draw_line((x, top), (x, top + 100))


def _page(page):
    gaps = []
    tables = extract(page, unresolved=gaps)
    return dict(tables=tables, unresolved_regions=gaps, uncertain=False)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pdf_task
def test_mixed_page_keeps_ordinary_slots_and_withholds_merged_span(rotation):
    with pymupdf.open() as doc:
        page = doc.new_page(width=480, height=560)
        page.set_cropbox((20, 25, 450, 480))
        _draw(page, 70, "表2 入站记录")
        _draw(page, 280, "表3 出站记录", "merge")
        page.set_rotation(rotation)
        result, cells = review({2: _page(page)}, "one", {})
        assert result["verified"] is False and result["unresolved_pages"] == [2]
        assert result["unresolved_count"] == 1
        (gap,) = result["unresolved_regions"]
        assert (gap["page"], gap["layer"]) == (2, "native")
        assert gap["table"] == (1 if rotation in (90, 180) else 2)
        assert (gap["row"], gap["col"], gap["rowspan"], gap["colspan"]) == (2, 2, 1, 2)
        assert "合并" in gap["reason"] and gap["title"] == "表3 出站记录"
        x0, y0, x1, y1 = gap["box"]
        for x in (160, 350):
            px, py = pymupdf.Point(x, 341) * page.rotation_matrix
            assert x0 < px / page.rect.width < x1 and y0 < py / page.rect.height < y1
        assert "id" not in gap and all(c["text"] != "718" for c in cells)
        assert len(cells) == 10
        safe = [c for c in cells if c["table"] == gap["table"] and c["col"] == 2]
        assert all(c["title"] == gap["title"] for c in safe)
        assert [(c["row"], c["text"]) for c in safe] == [(1, "15"), (3, "0")]
        assert calculate(safe, "sum")["value"] == "15"
        with pytest.raises(InputProblem):
            other = next(c for c in cells if c["table"] != gap["table"])
            calculate([other, safe[-1]], "sum")


@pytest.mark.parametrize("fault", ["overlap", "rowspan", "blank", "duplicate"])
@pdf_task
def test_rejected_grid_missing_label_empty_cell_and_repeated_header(fault):
    with pymupdf.open() as doc:
        page = doc.new_page()
        _draw(page, 70, "表2 入站记录")
        _draw(page, 280, "表3 出站记录", fault)
        result, cells = review({1: _page(page)}, "two", {})
    assert result["unresolved_pages"] == [1]
    assert len([c for c in cells if c["table"] == 1]) == 6
    gap = result["unresolved_regions"][0]
    assert gap["box"] and gap["title"] == "表3 出站记录"
    second = [c for c in cells if c["table"] == 2]
    if fault == "overlap":
        assert not second and "行列" in gap["reason"] and "row" not in gap
    elif fault == "rowspan":
        assert gap["rowspan"] == 2 and gap["col"] == 1
        assert {c["row"] for c in second} == {1}
    elif fault == "blank":
        assert (gap["row"], gap["col"]) == (2, 3)
        assert second[3]["text"] == "" and second[3]["box"] == gap["box"]
        with pytest.raises(InputProblem):
            calculate([second[1], second[3]], "sum")
    else:
        assert [x["col"] for x in result["unresolved_regions"]] == [2, 3]
        with pytest.raises(InputProblem):
            calculate([second[0], second[2]], "sum")


@pytest.mark.parametrize(
    "fault", ["gap", "merge", "uncertain", "layer", "competing", "orphan"]
)
@pdf_task
def test_ambiguous_or_discontinuous_pages_do_not_create_a_chain(fault):
    with pymupdf.open() as doc:
        pages = {}
        for i in range(1, 4):
            p = doc.new_page()
            title = "表2 入站记录" + ("（续）" if i > 1 or fault == "orphan" else "")
            _draw(p, 70, title, "merge" if i == 2 and fault == "merge" else None)
            if fault == "competing" and i == 2:
                _draw(p, 280, title, "overlap")
            pages[i] = _page(p)
        if fault == "gap":
            del pages[2]
        elif fault == "uncertain":
            pages[2]["uncertain"] = True
        elif fault == "layer":
            pages[2]["tables"][0]["layer"] = "ocr"
        result, cells = review(pages, "three", {})
    assert 3 in result["unresolved_pages"]
    assert all(c["origin"] == [c["page"], c["table"]] for c in cells)
    assert all(c["warning"] for c in cells if c["page"] != 1)
    with pytest.raises(InputProblem):
        calculate([cells[0], cells[-2]], "sum")


def test_ocr_missing_slot_keeps_its_index_without_fabricating_a_rectangle():
    text, regions = _ocr()
    page = dict(tables=[dict(t, layer="ocr") for t in from_regions(text, regions)])
    result, cells = review({4: page}, "ocr", {})
    (gap,) = result["unresolved_regions"]
    assert (gap["page"], gap["layer"], gap["row"], gap["col"]) == (4, "ocr", 2, 2)
    assert gap["box"] is None and cells[-1]["text"] == "0"
    assert [(c["row"], c["col"]) for c in cells] == [(1, 2), (1, 3), (2, 3)]
    assert cells[-1]["box"] == pytest.approx(regions[-1]["box"])
    for broken in ([], regions[:-1], regions[::-1]):
        gaps = []
        assert from_regions(text, broken, unresolved=gaps) == []
        assert len(gaps) == 1 and gaps[0]["box"] is None


def test_coverage_paginates_separately_without_displacing_cells_or_calculation():
    text, regions = _ocr()
    page = dict(
        tables=from_regions(text, regions),
        unresolved_regions=[
            dict(layer="extra", box=None, reason="未能核对", row=i)
            for i in range(1, 90)
        ],
    )
    page["tables"][0]["unit"] = "件"
    pages, args = {1: page}, {"query": "补数"}
    header, rows = review(pages, "four", args)
    bare = {
        k: v
        for k, v in header.items()
        if k not in ("unresolved_count", "unresolved_regions")
    }
    budget = 1200
    expected = reading.page(bare, "cells", rows, budget)
    actual = deliver(header, rows, budget, None, args, "four")
    assert actual["cells"] == expected["cells"] and actual["next_cursor"]
    assert actual["unresolved_count"] == 90 > len(actual["unresolved_regions"])
    assert reading.size(actual) <= budget
    opts = {"coverage": True}
    coverage, empty = review(pages, "four", opts)
    with pytest.raises(InputProblem):
        deliver(coverage, empty, budget, actual["next_cursor"], opts, "four")
    seen, cursor = [], None
    while True:
        data = deliver(coverage, empty, budget, cursor, opts, "four")
        assert not data["cells"] and reading.size(data) <= budget
        assert data["offset"] == len(seen) and data["total"] == 90
        seen.extend(data["unresolved_regions"])
        cursor = data["next_cursor"]
        if not cursor:
            break
        with pytest.raises(InputProblem):
            deliver(coverage, empty, budget, cursor, opts, "other")
        budget = 2150
    assert seen == header["unresolved_regions"]
    op = dict(op="difference", ids=[c["id"] for c in rows if c["col"] == 3])
    output, chosen = review(pages, "four", op)
    exact = reading.size(dict(bare, calculation=output["calculation"], cells=chosen))
    data = deliver(output, chosen, exact, None, op, "four")
    assert data["cells"] == chosen and data["calculation"]["value"] == "-7"
    assert reading.size(data) == exact and "unresolved_pages" in data


def test_studio_uses_the_same_binding_for_cells_and_gap_review(tmp_path):
    with library(tmp_path) as (engine, client, folder, scope):
        path = folder / "inventory.pdf"
        with pymupdf.open() as doc:
            p = doc.new_page()
            _draw(p, 70, "表2 入站记录")
            _draw(p, 280, "表3 出站记录", "merge")
            doc.new_page()
            doc.save(path)
        assert not engine.sync_theory().errors
        pinned = opened(client, dict(scope, rel_path=path.name))
        params = dict(page=1, last=2, table_request={"coverage": True})
        data = proof(client, pinned, "tables", **params)
        assert data["total"] == data["unresolved_count"] == 2
        assert data["unresolved_pages"] == [1, 2] and data["cells"] == []
        assert data["unresolved_regions"][1]["box"] is None
        assert str(tmp_path) not in json.dumps(data) and "_layers" not in data
        normal = proof(client, pinned, "tables", page=1, last=2)
        assert normal["unresolved_regions"] == data["unresolved_regions"]
        assert normal["total"] == 10
        reject(client, dict(pinned, binding="other"), "tables", **params)
        for invalid in ({"coverage": 1}, {"coverage": True, "ids": []}):
            reject(client, pinned, "tables", page=1, table_request=invalid)
        with pymupdf.open(path) as doc:
            doc[0].insert_text((45, 480), "revision")
            doc.saveIncr()
        reject(client, pinned, "tables", **params)


@pytest.mark.parametrize("project", [None, "Alpha"])
def test_registered_mcp_coverage_and_cells_have_independent_cursors(tmp_path, project):
    from tests.test_v27_compact_delivery import _isolated, _tools

    with _isolated(tmp_path) as engine:
        root = engine.config.primary_dir / "Alpha"
        root.mkdir()
        path = root / "stock.pdf"
        with pymupdf.open() as doc:
            for i in range(4):
                p = doc.new_page()
                _draw(p, 70, "表2 分站记录")
                _draw(p, 280, "表3 归档记录", "merge")
                _draw(p, 490, "表4 配件记录", "blank")
            doc.save(path)
        assert not engine.sync_primary().errors
        read = _tools(project)["read_document_excerpt"]
        params = dict(kb="primary", relative_path=path.name, project="Alpha")
        source = json.loads(read(**params))["source"]
        params.update(
            revision=source["revision"],
            layout=source["layout"],
            page_start=1,
            page_end=4,
        )

        def request(budget=1800, **extra):
            raw = read(
                **(
                    params
                    | dict(max_bytes=budget, table_request={"coverage": True})
                    | extra
                )
            )
            assert len(raw.encode()) <= budget
            return json.loads(raw)

        ordinary = request(table_request={}, budget=2400)
        assert ordinary["cells"] and ordinary["unresolved_count"] == 8
        first = request()
        assert first["cells"] == [] and first["next_cursor"]
        assert first["total"] == first["unresolved_count"] == 8
        assert "error" in request(cursor=first["next_cursor"], table_request={})
        assert "error" in request(cursor=first["next_cursor"], page_start=2)
        assert "error" in request(cursor=ordinary["next_cursor"])
        assert "error" in request(cursor=first["next_cursor"], project="Other")
        assert "error" in request(cursor=first["next_cursor"], layout="stale")
        last = request(budget=8192, cursor=first["next_cursor"])
        assert not last["next_cursor"]
        all_gaps = first["unresolved_regions"] + last["unresolved_regions"]
        assert all_gaps == request(budget=8192)["unresolved_regions"]
        assert len({(g["page"], g["table"]) for g in all_gaps}) == 8


@pdf_task
def test_half_table_keeps_well_bounded_prefix_and_reports_unassigned_tail():
    with pymupdf.open() as doc:
        page = doc.new_page()
        _draw(page, 70, "表2 正常记录")
        for i, line in enumerate(
            ["表3 归档记录", "仓区｜到件｜发件", "松｜15｜18", "竹｜12｜17｜37"]
        ):
            page.insert_text((45, 290 + i * 25), line, fontname="china-s", fontsize=10)
        result, cells = review({1: _page(page)}, "partial", {})
    assert [c["text"] for c in cells if c["table"] == 2] == ["15", "18"]
    assert result["unresolved_pages"] == [1]
    assert all(x["box"][1] > 0.4 for x in result["unresolved_regions"])


def test_missing_ocr_mapping_next_to_native_table_is_a_page_level_gap(tmp_path):
    from tests.test_page_ocr import accepted

    with library(tmp_path) as (engine, client, folder, scope):
        path = folder / "stock.pdf"
        with pymupdf.open() as doc, pymupdf.open() as scan:
            p = doc.new_page()
            image = scan.new_page()
            image.insert_text((45, 380), "Extra image text")
            p.insert_image(p.rect, stream=image.get_pixmap().tobytes("png"))
            p.insert_text((45, 505), "watermark")
            _draw(p, 70, "表2 正常记录")
            doc.save(path)
        assert not engine.sync_theory().errors
        scope.update(rel_path=path.name)
        token = accepted(client, "open", **scope)["token"]
        accepted(client, "ocr", token=token, page=1)
        accepted(
            client,
            "save",
            token=token,
            pages=[1],
            confirmed=True,
            texts={"1": "表6 另录数据"},
        )
        data = proof(client, opened(client, scope), "tables", page=1)
        assert len(data["cells"]) == 6
        (gap,) = data["unresolved_regions"]
        assert gap["layer"] == "extra" and gap["box"] is None
        assert data["unresolved_pages"] == [1] and data["verified"] is False


@pdf_task
def test_orphan_number_and_unlabelled_numeric_first_column():
    with pymupdf.open() as doc:
        for lines, expected in [
            (["表1 往来", "仓区｜到件｜发件", "松｜15｜18", "竹"], "未能确定行列"),
            (["表1 往来", "到件｜发件", "15｜18", "21｜37"], "首列为数值"),
        ]:
            page = doc.new_page()
            for i, line in enumerate(lines):
                page.insert_text(
                    (40, 60 + 20 * i), line, fontsize=10, fontname="china-s"
                )
            if "仓区" in lines[1]:
                page.insert_text((74, 140), "37", fontsize=10, fontname="china-s")
            response, items = review({1: _page(page)}, "binding", {})
            assert response["unresolved_pages"] == [1]
            assert any(
                expected in gap["reason"] and gap["box"]
                for gap in response["unresolved_regions"]
            )
            assert all(c["label"] not in {"15", "21"} for c in items)


@pdf_task
def mineral_groups(path, *, fault="", rotation=0):
    with pymupdf.open() as doc:
        page = doc.new_page(width=530, height=350)

        def word(x, y, t):
            if t:
                page.insert_text((x, y), t, fontname="china-s", fontsize=11)

        word(38, 27, "表8 样品清单")
        word(38, 49, "单位：千克")
        for i in range(6):
            page.draw_line(
                (150 if i in (2, 4) else 30, 70 + i * 37), (510, 70 + i * 37)
            )
        for j in range(5):
            if j == 3 and fault == "merged-value":
                page.draw_line((390, 70), (390, 107))
                page.draw_line((390, 144), (390, 255))
            else:
                page.draw_line((30 + 120 * j, 70), (30 + 120 * j, 255))
        parent = "123" if fault == "numeric" else "西矿"
        child = {"blank": "", "same": "花岗岩"}.get(fault, "石英")
        for i, items in enumerate(
            [
                ("矿区", "样品", "到站净重", "退回净重"),
                (parent, "花岗岩", "18.1", "" if fault == "merged-value" else "0"),
                ("", child, "2.9", "1"),
                ("南矿", "花岗岩", "8.2", "0"),
                ("", "石英", "6.5", "1"),
            ]
        ):
            for j, t in enumerate(items):
                word(39 + 120 * j, 94 + i * 37, t)
        page.set_rotation(rotation)
        doc.save(path)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pdf_task
def test_parent_name_is_context_only(tmp_path, rotation):
    path = tmp_path / "minerals.pdf"
    mineral_groups(path, rotation=rotation)
    with pymupdf.open(path) as doc:
        response, records = review({1: _page(doc[0])}, "labels", {})
        assert not response["unresolved_pages"]
        assert len(records) == 8
        first, second = records[0], records[2]
        assert first["label"] == "西矿 / 花岗岩" and second["label"] == "西矿 / 石英"
        assert records[4]["label"] == "南矿 / 花岗岩"
        assert (
            first["label_box"] == second["label_box"]
            and first["context_boxes"] != second["context_boxes"]
        )
        assert (
            first["box"] != second["box"]
            and second["parent_row"] == 1
            and second["parent_rowspan"] == 2
        )
        assert second["col"] == 3 and second["row"] == 2
        assert calculate([first, second], "sum")["value"] == "21.0"


@pytest.mark.parametrize("fault", ["blank", "same", "numeric", "merged-value"])
@pdf_task
def test_never_propagate_ambiguous_parent_or_numeric_cells(tmp_path, fault):
    path = tmp_path / "partial.pdf"
    mineral_groups(path, fault=fault)
    with pymupdf.open(path) as doc:
        response, records = review({1: _page(doc[0])}, "labels", {})
        assert response["unresolved_pages"] == [1]
        assert len([c for c in records if c["row"] > 2]) == 4
        if fault == "merged-value":
            assert not any(c["row"] == 1 for c in records)
            assert {c["text"] for c in records if c["row"] == 2} == {"2.9", "1"}
        else:
            assert all(c["row"] > 2 for c in records)


@pytest.mark.parametrize(
    "unit,message", [("", "单位或分母不明"), ("自定量纲", "暂不支持按此单位复算")]
)
def test_units_needing_manual_review_are_distinguished(unit, message):
    from tests.test_v27_table_review import cell

    with pytest.raises(InputProblem, match=message):
        calculate([cell("25", unit, "东侧"), cell("30", unit, "西侧")], "sum")


@pytest.mark.parametrize(
    "caption,unit",
    [
        ("入厂计量（单位：吨）", "吨"),
        ("出厂记录 · 单位：千克", "千克"),
        ("本批计量单位：件", "件"),
        ("历年 上表单位：户", ""),
        ("说明：上期统计单位：元", ""),
        ("填报单位：人", ""),
        ("此处仅举例（单位：元）", ""),
        ("", ""),
    ],
)
@pdf_task
def test_caption_belongs_to_this_grid_only(caption, unit):
    with pymupdf.open() as doc:
        page = doc.new_page()
        _draw(page, 70, "表2 台账")
        if caption:
            page.insert_text((45, 232), caption, fontsize=10, fontname="china-s")
        for r in range(4):
            page.draw_line((40, 250 + r * 25), (385, 250 + r * 25))
        for c in range(4):
            page.draw_line((40 + c * 115, 250), (40 + c * 115, 325))
        for r, items in enumerate(
            [["地点", "登记", "退回"], ["甲", "41", "0"], ["乙", "31", "20"]]
        ):
            for c, word in enumerate(items):
                page.insert_text(
                    (45 + c * 115, 266 + r * 25), word, fontsize=10, fontname="china-s"
                )
        one, two = extract(page)
        assert one["unit"] == "件" and two["unit"] == unit
