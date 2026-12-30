"""Synthetic print layouts, with independently specified physical positions."""

import json

import pymupdf
import pytest

from paper_rag.feedback import InputProblem
from paper_rag.pdf_worker import pdf_task
from paper_rag.research.reading import size
from paper_rag.table_layout import extract, from_regions
from paper_rag.table_review import calculate, deliver, review


def _text(page, x, y, value):
    for n, line in enumerate(value.splitlines()):
        page.insert_text((x, y + n * 13), line, fontname="china-s", fontsize=10)


def _grid(page, rows, spans=None, *, top=90):
    covered = set()
    for r, row in enumerate(rows):
        for c, word in enumerate(row):
            if (r, c) in covered:
                assert not word
                continue
            h, w = (spans or {}).get((r, c), (1, 1))
            x, y = 30 + 90 * c, top + 36 * r
            page.draw_rect((x, y, x + w * 90, y + h * 36))
            _text(page, x + 6, y + 15, word)
            covered.update((r + j, c + k) for j in range(h) for k in range(w))


def _read(page):
    gaps = []
    return dict(tables=extract(page, unresolved=gaps), unresolved_regions=gaps)


def _contains(page, box, x, y):
    px, py = pymupdf.Point(x, y) * page.rotation_matrix
    x0, y0, x1, y1 = box
    assert 0 <= x0 < px / page.rect.width < x1 <= 1
    assert 0 <= y0 < py / page.rect.height < y1 <= 1


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pdf_task
def test_appearance_streams_cannot_supply_or_replace_figures(rotation):
    with pymupdf.open() as doc:
        p = doc.new_page(width=450, height=380)
        p.set_cropbox((15, 30, 425, 350))
        _text(p, 35, 48, "表12 调度")
        _text(p, 35, 72, "单位：次")
        _grid(
            p,
            [["岗点", "调度", "补班"], ["江口", "14", ""], ["湖口", "7", ""]],
        )
        p.add_freetext_annot((215, 130, 285, 157), "8119")
        p.add_freetext_annot((126, 130, 190, 157), "5335")
        widget = pymupdf.Widget()
        widget.field_name = "work"
        widget.field_value = "6226"
        widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        widget.rect = pymupdf.Rect(215, 165, 290, 193)
        p.add_widget(widget)
        p.set_rotation(rotation)
        data = doc.tobytes()
    # Ordinary get_text temporarily resets /Rotate and dirties its own copy.
    with pymupdf.open(stream=data) as baseline:
        visible = baseline[0].get_text()
        assert all(token in visible for token in ("8119", "5335", "6226"))
    with pymupdf.open(stream=data) as doc:
        p = doc[0]
        page = _read(p)
        header, cells = review({1: page}, "annotations", {})
        assert [c["text"] for c in cells] == ["14", "", "7", ""]
        assert header["unresolved_count"] == 2
        assert all(token not in str(page) for token in ("8119", "5335", "6226"))
        _contains(p, cells[0]["box"], 130, 141)
        _contains(p, cells[3]["box"], 230, 176)
        assert calculate(cells[::2], "sum")["value"] == "21"
        with pytest.raises(InputProblem, match="空白"):
            calculate(cells[1::2], "sum")
        assert p.rotation == rotation and not doc.is_dirty
        assert p.first_widget.field_value == "6226"
        assert p.first_annot.info["content"] == "8119"


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pdf_task
def test_nested_measures_keep_their_own_locations_and_sibling_scope(rotation):
    with pymupdf.open() as doc:
        p = doc.new_page(width=620, height=470)
        _text(p, 36, 26, "表16 泵房巡检\n春汛期间\n分级供水情况表")
        _grid(
            p,
            [
                ["片区", "泵站", "观测量\n（单位：吨）", "", "", ""],
                ["", "", "2024年", "", "2025年", ""],
                ["", "", "净\n供水", "回流", "净供水", "回流"],
                ["高压", "桥边", "08", "", "08", "0"],
                ["", "坡下", "5", "3", "2", "1"],
                ["低压", "桥边", "08", "1", "08", "0"],
                ["", "坡下", "7", "0", "12", "1"],
            ],
            {
                (0, 0): (3, 1),
                (0, 1): (3, 1),
                (0, 2): (1, 4),
                (1, 2): (1, 2),
                (1, 4): (1, 2),
                (3, 0): (2, 1),
                (5, 0): (2, 1),
            },
        )
        _text(p, 36, 360, "注：低压片区春汛期，\n不含临时机组。")
        p.set_rotation(rotation)
        result, cells = review(
            {7: _read(p)}, "pump", {"query": "净供水 高压 桥边 2024"}
        )
        assert len(cells) == 16 and not result["verified"]
        (gap,) = result["unresolved_regions"]
        assert (gap["row"], gap["col"]) == (1, 4)
        a = cells[0]
        assert a["title"] == "表16 泵房巡检\n春汛期间\n分级供水情况表"
        assert a["notes"] == ["注：低压片区春汛期，", "不含临时机组。"]
        assert a["header"] == "观测量\n（单位：吨） / 2024年 / 净\n供水"
        assert (a["label"], a["text"], a["unit"]) == ("高压 / 桥边", "08", "吨")
        assert len(a["header_boxes"]) == len(a["caption_boxes"]) == 3
        for box, y in zip(a["caption_boxes"], (22, 35, 48)):
            _contains(p, box, 42, y)
        for box, y in zip(a["header_boxes"], (117, 137, 175)):
            _contains(p, box, 222, y)
        assert len(a["note_boxes"]) == 2
        _contains(p, a["note_boxes"][1], 42, 368)
        _contains(p, a["label_box"], 42, 242)
        _contains(p, a["context_boxes"][0], 130, 208)
        _contains(p, a["box"], 230, 208)
        get = {(c["row"], c["col"]): c for c in cells}
        assert get[1, 4]["text"] == "" and get[1, 6]["text"] == "0"
        assert calculate([a, get[2, 3]], "sum")["value"] == "13"
        assert calculate([a, get[1, 5]], "difference")["value"] == "0"
        for other in (get[3, 3], get[4, 3], get[1, 5], get[1, 6]):
            with pytest.raises(InputProblem):
                calculate([a, other], "sum")


@pytest.mark.parametrize("fault", ["empty", "crossing"])
@pdf_task
def test_unbound_leaf_does_not_inherit_a_group_or_cross_two_parent_columns(fault):
    with pymupdf.open() as doc:
        p = doc.new_page()
        spans = {(0, 0): (2, 1), (0, 1): (1, 2), (0, 3): (1, 2)}
        if fault == "crossing":
            spans[1, 2] = (1, 2)
        _text(p, 36, 65, "单位：户")
        _grid(
            p,
            [
                ["水系", "改造前", "", "改造后", ""],
                ["", "接通", "迁出", "", "接通"],
                ["溪流", "8", "2", "0", "8"],
                ["湖泊", "8", "3", "4", "1"],
            ],
            spans,
        )
        result, cells = review({1: _read(p)}, "header", {})
        bad = {4} if fault == "empty" else {3, 4}
        assert {g["col"] for g in result["unresolved_regions"]} == bad
        assert {c["col"] for c in cells if c.get("ambiguous")} == bad
        assert calculate([c for c in cells if c["col"] == 2], "sum")["value"] == "16"
        for col in bad:
            with pytest.raises(InputProblem, match="表头"):
                calculate([c for c in cells if c["col"] == col], "sum")


@pdf_task
def test_sibling_unit_columns_are_not_values_or_table_defaults():
    with pymupdf.open() as doc:
        p = doc.new_page()
        _grid(
            p,
            [
                ["渡口", "乘客", "", "车辆", ""],
                ["", "计量\n单位", "过江量", "单位", "过江量"],
                ["东岸", "人次", "11", "辆", "11"],
                ["西岸", "人次", "21", "", "0"],
            ],
            {(0, 0): (2, 1), (0, 1): (1, 2), (0, 3): (1, 2)},
        )
        result, cells = review({1: _read(p)}, "ferry", {})
        assert [(c["col"], c["unit"]) for c in cells] == [
            (3, "人次"),
            (5, "辆"),
            (3, "人次"),
            (5, ""),
        ]
        assert result["unresolved_count"] == 1
        _contains(p, cells[0]["context_boxes"][0], 130, 178)
        _contains(p, cells[1]["context_boxes"][0], 310, 178)
        assert calculate(cells[::2], "sum")["value"] == "32"
        with pytest.raises(InputProblem, match="单位"):
            calculate(cells[1::2], "sum")


@pytest.mark.parametrize("sparse", [False, True])
def test_second_aligned_ocr_line_is_not_a_data_row(sparse):
    text = ""
    regions = []
    rows = [
        ["表16 检验", "", "", ""],
        ["抽样点", "原浆", "沉淀物", "滤渣"],
        ["", "（吨）", "" if sparse else "（千克）", "（千克）"],
        ["一线", "31", "31", "7"],
        ["二线", "18", "0", "8"],
    ]
    for r, row in enumerate(rows):
        for c, name in enumerate(row):
            if name:
                x, y = 0.1 + c * 0.25, 0.1 + r * 0.06
                regions.append(
                    dict(
                        start=len(text),
                        end=len(text) + len(name),
                        box=[x, y, x + 0.12, y + 0.035],
                    )
                )
                text += name + "\n"
    tables = [dict(t, layer="ocr") for t in from_regions(text, regions)]
    result, cells = review({4: dict(tables=tables)}, "ocr", {})
    assert result["unresolved_pages"] == ([4] if sparse else [])
    assert [c["unit"] for c in cells] == ["吨", "" if sparse else "千克", "千克"] * 2
    assert [c["row"] for c in cells] == [1, 1, 1, 2, 2, 2]
    assert cells[0]["header_boxes"] == [regions[i]["box"] for i in (2, 5)]
    if sparse:
        assert [c["col"] for c in cells if c.get("ambiguous")] == [3, 3]
        assert cells[1]["header_boxes"] == [regions[3]["box"]]
        assert cells[2]["header_boxes"][1] == regions[6]["box"]
    assert "note_boxes" not in cells[0]


def _locks(doc, *, title=None, unit="次", header="开闸", note="注：不含试机", n=1):
    page = doc.new_page()
    _text(page, 35, 36, title or "表6 船闸" + ("（续）" if n > 1 else ""))
    if unit:
        _text(page, 35, 65, "单位：" + unit)
    rows = [["甲闸" if n == 1 else "乙闸", "22", "0"], ["检修", "4", "1"]]
    if header:
        rows.insert(0, ["站名", header, "异常"])
    _grid(page, rows)
    if note:
        _text(page, 35, 90 + 36 * len(rows) + 17, note)
    return _read(page)


@pytest.mark.parametrize("missing", ["header", "unit", "both", "on_first"])
@pdf_task
def test_missing_evidence_only_points_to_adjacent_table_never_fills_it_in(missing):
    with pymupdf.open() as doc:
        pages = {
            5: _locks(doc, unit="" if missing == "on_first" else "次"),
            6: _locks(
                doc,
                n=2,
                unit="" if missing in ("unit", "both") else "次",
                header="" if missing in ("header", "both") else "开闸",
            ),
        }
        result, cells = review(pages, "locks", {})
        a, b = cells[0], cells[4]
        assert b["label"] == "乙闸" and b["text"] == "22"
        assert b["origin"] == [6, 1] and b["warning"]
        assert b["previous_hint"] == {
            "page": 5,
            "table": 1,
            "box": pages[5]["tables"][0]["box"],
        }
        if missing in ("header", "both"):
            assert not b["header"] and not b["header_boxes"] and b["ambiguous"]
        if missing in ("unit", "both"):
            assert not b["unit"] and "单位" in b["warning"]
        assert result["unresolved_pages"] == [6]
        assert result["unresolved_regions"][-1]["previous_hint"] == b["previous_hint"]
        with pytest.raises(InputProblem):
            calculate([a, b], "sum")
        _, alone = review({6: pages[6]}, "locks", {})
        assert "previous_hint" not in alone[0]


@pytest.mark.parametrize(
    "change,hint",
    [
        ({"unit": "人次"}, True),
        ({"note": "注：包括试机"}, True),
        ({"header": "闭闸"}, True),
        ({"title": "表6 船闸副闸（续）"}, False),
        ({"title": "表60 船闸（续）"}, False),
        ({"title": "附表6 船闸（续）"}, False),
        ({"title": "表6 船闸"}, False),
        ({"title": "续表"}, False),
    ],
)
@pdf_task
def test_similar_metadata_is_not_a_basis_for_arithmetic(change, hint):
    with pymupdf.open() as doc:
        pages = {1: _locks(doc), 2: _locks(doc, n=2, **change)}
        _, cells = review(pages, "locks", {})
        a, b = cells[0], cells[4]
        assert b["origin"] == [2, 1]
        assert ("previous_hint" in b) == hint
        with pytest.raises(InputProblem):
            calculate([a, b], "sum")


@pdf_task
def test_same_number_competitor_disqualifies_a_link_even_with_different_units():
    with pymupdf.open() as doc:
        first = _locks(doc)
        other = _locks(doc, unit="个")
        first["tables"].extend(other["tables"])
        _, cells = review({1: first, 2: _locks(doc, n=2)}, "competing", {})
        assert cells[-1]["origin"] == [2, 1]
        assert cells[-1]["warning"] and "previous_hint" not in cells[-1]


@pdf_task
def test_explicit_detached_note_is_a_location_only_never_applied_to_another_grid():
    with pymupdf.open() as doc:
        first = _locks(doc)
        _locks(doc, title="表60 船闸", note="")
        page = doc[1]
        _text(page, 35, 215, "表6注：夜间航次另列。")
        second = _read(page)
        result, cells = review({8: first, 9: second}, "footnote", {})
        (gap,) = result["unresolved_regions"]
        assert gap["page"] == 9 and gap["previous_hint"]["page"] == 8
        assert gap["note"] == "表6注：夜间航次另列。"
        _contains(page, gap["box"], 48, 210)
        assert not cells[-1]["notes"] and "note_boxes" not in cells[-1]
        assert "夜间" not in str(cells)


@pdf_task
def test_exact_table_number_and_notes_rank_without_filtering_other_candidates():
    with pymupdf.open() as doc:
        pages = {
            3: _locks(doc, title="表60 船闸"),
            4: _locks(doc, note="注：样机另计"),
        }
        for query in ["表6 船闸", "样机另计"]:
            _, cells = review(pages, "ranking", {"query": query})
            assert len(cells) == 8 and cells[0]["page"] == 4


@pdf_task
def test_wrapping_is_preserved_but_does_not_break_exact_continuations_or_budgets():
    with pymupdf.open() as doc:
        pages = {
            1: _locks(doc, header="开\n闸"),
            2: _locks(doc, n=2),
            3: _locks(doc, n=3),
        }
        result, cells = review(pages, "binding", {})
        assert not result["unresolved_pages"]
        assert cells[0]["header"] == "开\n闸"
        assert all(c["origin"] == [1, 1] for c in cells)
        assert calculate([cells[0], cells[4]], "sum")["value"] == "44"
        seen = []
        cursor = None
        while True:
            answer = deliver(result, cells, 1200, cursor, {}, "binding")
            assert size(answer) <= 1200
            seen.extend(answer["cells"])
            cursor = answer["next_cursor"]
            if not cursor:
                break
        assert seen == cells
        op = dict(op="sum", ids=[cells[i]["id"] for i in (0, 4)])
        summary, chosen = review(pages, "binding", op)
        with pytest.raises(InputProblem, match="max_bytes"):
            deliver(summary, chosen, 1200, None, op, "binding")
        assert deliver(summary, chosen, 3000, None, op, "binding")["cells"] == chosen


@pdf_task
def test_multiple_embedded_caption_and_source_rows_never_become_measurements():
    with pymupdf.open() as doc:
        p = doc.new_page()
        _grid(
            p,
            [
                ["表6 船闸", "", ""],
                ["单位：次", "", ""],
                ["闸口", "开闸", "检修"],
                ["甲", "8", "2"],
                ["乙", "6", "3"],
                ["注：不含加班", "", ""],
                ["资料来源：值班簿", "", ""],
            ],
            {(r, 0): (1, 3) for r in (0, 1, 5, 6)},
        )
        header, cells = review({1: _read(p)}, "embedded", {})
        assert not header["unresolved_count"] and len(cells) == 4
        a = cells[0]
        assert (a["unit"], a["title"], a["label"]) == ("次", "表6 船闸", "甲")
        assert a["notes"] == ["注：不含加班", "资料来源：值班簿"]
        _contains(p, a["caption_boxes"][1], 65, 138)
        _contains(p, a["note_boxes"][1], 65, 320)


@pytest.mark.parametrize(
    "unit,header",
    [
        ("元", "开销（美元）"),
        ("元", "户数\n（箱）"),
        ("元", "每百人"),
        ("元", "单价（元/车）"),
        ("元", "差错率"),
        ("元，户", "支出"),
        ("元 / 户", "支出"),
    ],
)
@pdf_task
def test_do_not_apply_a_partial_or_incompatible_unit(unit, header):
    with pymupdf.open() as doc:
        page = _locks(doc, unit=unit, header=header)
        _, cells = review({1: page}, "units", {})
        assert cells[0]["unit"] == cells[2]["unit"] == ""
        with pytest.raises(InputProblem, match="单位或分母不明"):
            calculate(cells[::2], "sum")


def test_registered_table_read_delivers_the_previous_location_and_note_boxes(tmp_path):
    from tests.test_v27_compact_delivery import _isolated, _tools

    with _isolated(tmp_path) as engine:
        with pymupdf.open() as doc:
            _locks(doc)
            _locks(doc, n=2, unit="")
            doc.save(engine.config.theory_dir / "gates.pdf")
        assert not engine.sync_theory().errors
        read = _tools(None)["read_document_excerpt"]
        opts = dict(kb="theory", relative_path="gates.pdf")
        pin = json.loads(read(**opts))["source"]
        opts.update(
            page_start=1,
            page_end=2,
            revision=pin["revision"],
            layout=pin["layout"],
            max_bytes=2400,
        )
        raw = read(**opts, table_request={"query": "乙闸"})
        data = json.loads(raw)
        assert len(raw.encode()) <= 2400 and data["next_cursor"]
        first = data["cells"][0]
        assert first["caption_boxes"] and first["note_boxes"]
        assert first["previous_hint"]["page"] == 1
        coverage = json.loads(read(**opts, table_request={"coverage": True}))
        (gap,) = coverage["unresolved_regions"]
        assert gap["previous_hint"] == first["previous_hint"]


def _canopy(doc, *, month=4, continued=False, unit="毫升", heading="收集", aside=""):
    page = doc.new_page()
    _text(page, 35, 22, "表45 雨棚\n采液清册" + ("（续）" if continued else ""))
    _text(page, 35, 54, f"观测日期：2025年{month}月")
    _text(page, 35, 74, "计量单位：" + unit)
    _grid(
        page,
        [
            ["棚号", heading, "备用"],
            ["乙棚" if continued else "甲棚", "120", "0"],
            ["样本", "15", "4"],
        ],
    )
    for y, text in [(250, "注：记录按季度复查"), (262, "不计尚未回收的容器。")]:
        page.insert_text((35, y), text, fontname="china-s", fontsize=8)
    if aside:
        page.insert_text((35, 274), aside, fontname="china-s", fontsize=8)
    return page


@pytest.mark.parametrize("changed", [False, True])
@pdf_task
def test_standalone_measurement_and_date_do_not_hide_an_explicit_continuation(changed):
    with pymupdf.open() as doc:
        first = _read(_canopy(doc))
        second = _canopy(doc, month=5 if changed else 4, continued=True)
        second.set_rotation(270)
        pages = {4: first, 5: _read(second)}
        _, cells = review(pages, "canopy", {})
        a, b = cells[0], cells[4]
        assert b["title"] == "表45 雨棚\n采液清册（续）"
        assert b["unit"] == "毫升" and a["date"] == "2025年4月"
        assert b["notes"] == ["注：记录按季度复查", "不计尚未回收的容器。"]
        assert len(b["caption_boxes"]) == 4
        _contains(second, b["caption_boxes"][3], 39, 69)
        _contains(second, b["note_boxes"][1], 39, 259)
        if changed:
            assert b["date"] == "2025年5月"
            assert b["origin"] == [5, 1] and b["previous_hint"]["page"] == 4
            with pytest.raises(InputProblem):
                calculate([a, b], "sum")
        else:
            assert b["origin"] == [4, 1] and not b["warning"]
            assert calculate([a, b], "sum")["value"] == "240"


@pdf_task
def test_small_note_stops_at_sentence_and_cannot_absorb_the_following_table():
    with pymupdf.open() as doc:
        p = _canopy(doc, aside="下方为单独轮班记录。")
        _text(p, 35, 293, "表46 雨棚值班")
        _text(p, 35, 310, "计量单位：人次")
        _grid(p, [["棚号", "白班"], ["甲棚", "8"], ["乙棚", "11"]], top=325)
        a, b = _read(p)["tables"]
        assert a["notes"] == ["注：记录按季度复查", "不计尚未回收的容器。"]
        assert a["unit"] == "毫升" and "人次" not in str(a)
        assert (b["title"], b["unit"], b["notes"]) == ("表46 雨棚值班", "人次", [])


@pytest.mark.parametrize(
    "unit,heading,expected",
    [
        ("测定份", "收集", "测定份"),
        ("毫升", "收集（千克）", ""),
        ("毫升", "每瓶收集", ""),
        ("毫升 / 瓶", "收集", ""),
        ("毫升", "收集（未知份）", ""),
    ],
)
@pdf_task
def test_conflicting_or_unknown_units_retain_printed_words_and_locations(
    unit, heading, expected
):
    with pymupdf.open() as doc:
        p = _canopy(doc, unit=unit, heading=heading)
        _, cells = review({1: _read(p)}, "canopy", {})
        a = cells[0]
        assert a["unit"] == expected and unit in a["warning"]
        assert a["unit_evidence"][0]["text"] == "计量单位：" + unit
        _contains(p, a["unit_evidence"][0]["box"], 42, 70)
        if heading != "收集":
            assert a["unit_evidence"][1]["text"] == heading
            _contains(p, a["unit_evidence"][1]["box"], 136, 102)
        with pytest.raises(InputProblem, match="单位"):
            calculate(cells[::2], "sum")


@pdf_task
def test_litre_scale_conversion_requires_explicit_units_for_each_row():
    with pymupdf.open() as doc:
        p = doc.new_page()
        _grid(
            p,
            [
                ["灌装点", "单位", "余量"],
                ["甲线", "升", "1.5"],
                ["乙线", "毫升", "500"],
                ["丙线", "桶", "4"],
            ],
        )
        _, cells = review({1: _read(p)}, "filling", {})
        answer = calculate(cells[:2], "sum")
        assert answer["unit"] == "升" and answer["value"] == "2.000"
        assert "桶" in cells[2]["warning"]
        with pytest.raises(InputProblem, match="暂不支持"):
            calculate(cells[1:], "sum")


@pytest.mark.parametrize(
    "printed,expected",
    [
        ("单位　克", "克"),
        ("单位  克", "克"),
        ("计量单位 千克", "千克"),
        ("上表单位　克", ""),
        ("填报单位　克", ""),
        ("单位　说明", ""),
        ("单位　克/份", ""),
        ("单位　克、升", ""),
        ("单位       克", ""),
        ("", ""),
    ],
)
@pdf_task
def test_spaced_measurement_requires_its_own_label_and_nearby_value(printed, expected):
    with pymupdf.open() as doc:
        p = doc.new_page()
        _text(p, 36, 50, "表11 成品")
        _text(p, 36, 70, "单位　升")
        rows = [["工位", "结余"], ["甲", "14"], ["乙", "20"]]
        _grid(p, rows)
        _text(p, 36, 215, "注：不计预制品。")
        _text(p, 36, 232, "表12 粉料")
        _text(p, 36, 250, printed)
        _grid(p, rows, top=270)
        page = _read(p)
        first, second = page["tables"]
        assert first["unit"] == "升" and first["notes"] == ["注：不计预制品。"]
        assert second["unit"] == expected and not second["notes"]
        _, cells = review({1: page}, "weighing", {})
        if expected:
            assert second["title"] == "表12 粉料"
            assert calculate(cells[2:], "sum")["unit"] == expected
            _contains(p, cells[2]["caption_boxes"][-1], 39, 246)
        else:
            with pytest.raises(InputProblem):
                calculate(cells[2:], "sum")


@pdf_task
def test_categorical_words_do_not_take_units_from_values_or_the_rest_of_the_column():
    with pymupdf.open() as d:
        p = d.new_page()
        _text(p, 36, 63, "单位：米")
        _grid(
            p,
            [
                ["路段", "施工方式", "增设长度"],
                ["西线", "半幅封闭", "20"],
                ["南线", "绕行", "0"],
                ["东线", "封闭", ""],
                ["北线", "未报", "未报"],
            ],
        )
        _, cells = review({1: _read(p)}, "routes", {})
        assert [c["text"] for c in cells[:4]] == ["半幅封闭", "20", "绕行", "0"]
        assert not cells[0]["unit"] and cells[0]["value_kind"] == "text"
        assert not cells[2]["unit"] and not cells[4]["unit"]
        assert [c["unit"] for c in cells[1::2]] == ["米"] * 4
        with pytest.raises(InputProblem, match="文字"):
            calculate(cells[:2], "sum")
        assert calculate([cells[1], cells[3]], "sum")["value"] == "20"


@pdf_task
def test_values_with_uncertain_subject_stay_locatable_but_cannot_be_selected(tmp_path):
    from tests.test_v27_table_coverage import mineral_groups

    path = tmp_path / "unknown.pdf"
    mineral_groups(path, fault="blank")
    with pymupdf.open(path) as doc:
        header, cells = review({1: _read(doc[0])}, "grid", {})
        pending = [g for g in header["unresolved_regions"] if g.get("observed_text")]
        assert pending and all(g["box"] and "归属待核" in g["reason"] for g in pending)
        assert all(c["row"] > 2 for c in cells)
        assert not {c["row"] for c in cells}.intersection(g["row"] for g in pending)
