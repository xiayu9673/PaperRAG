"""All figures and captions here are synthetic. No OCR engine or local library."""

import json

import pymupdf
import pytest

from paper_rag.pdf_worker import pdf_task
from paper_rag.table_layout import extract, from_regions


def _text(page, x, y, value):
    if value:
        page.insert_text((x, y), value, fontname="china-s", fontsize=10)


def _draw(
    page,
    x=40,
    y=100,
    *,
    ruled=True,
    caption="表 7 物料记录（续）",
    unit="箱",
    note="注：样本不含退货",
):
    _text(page, x + 10, y - 48, caption)
    _text(page, x + 10, y - 21, "2026年3月")
    _text(page, x + 230, y - 21, f"单位：{unit}")
    for i, row in enumerate(
        [
            ["仓库", "入库", "出库"],
            ["北仓", "002.00", "002.00"],
            ["南仓", "", "0"],
            ["东仓", "—", "-6.70"],
        ]
    ):
        for j, value in enumerate(row):
            _text(page, x + j * 100 + 10, y + i * 28 + 19, value)
    if ruled:
        for i in range(4):
            page.draw_line((x + i * 100, y), (x + i * 100, y + 112))
        for i in range(5):
            page.draw_line((x, y + i * 28), (x + 300, y + i * 28))
    _text(page, x + 5, y + 132, note)


def _contents(table):
    return [[p["text"] for p in row] for row in table["rows"]]


def _check_table(table, ruled):
    assert table["method"] == ("grid" if ruled else "aligned")
    assert table["title"] == "表 7 物料记录（续）"
    assert table["unit"] == "箱" and table["date"] == "2026年3月"
    assert table["notes"] == ["注：样本不含退货"]
    assert [p["role"] for p in table["context"]] == ["title", "date", "unit", "note"]
    assert table["columns"] == ["仓库", "入库", "出库"]
    assert _contents(table) == [
        ["北仓", "002.00", "002.00"],
        ["南仓", "", "0"],
        ["东仓", "—", "-6.70"],
    ]
    assert (table["rows"][1][1]["box"] is not None) == ruled
    assert len({tuple(p["box"]) for p in table["rows"][0]}) == 3
    for i, row in enumerate(table["rows"], 1):
        for j, item in enumerate(row, 1):
            assert (item["row"], item["col"], item["header"]) == (
                i,
                j,
                table["columns"][j - 1],
            )


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("ruled", [True, False])
@pdf_task
def test_exact_lexemes_blanks_and_bounds_survive_crop_and_page_rotation(
    ruled, rotation
):
    with pymupdf.open() as doc:
        page = doc.new_page(width=500, height=400)
        page.set_cropbox((20, 30, 450, 350))
        _draw(page, ruled=ruled)
        page.set_rotation(rotation)
        original = page.read_contents()
        (table,) = json.loads(
            json.dumps(extract(page), ensure_ascii=False, allow_nan=False)
        )
        assert (
            page.rotation == rotation
            and page.read_contents() == original
            and len(doc) == 1
        )
        _check_table(table, ruled)
        assert table["rotation"] == rotation
        for item, x, y in [
            (table["rows"][1][2], 255, 171),
            (table["rows"][0][1], 155, 143),
            (table["headers"][0][1], 155, 115),
            (table["context"][0], 55, 47),
            (table["context"][-1], 50, 227),
        ]:
            px, py = pymupdf.Point(x, y) * page.rotation_matrix
            x0, y0, x1, y1 = item["box"]
            assert 0 <= x0 < px / page.rect.width < x1 <= 1
            assert 0 <= y0 < py / page.rect.height < y1 <= 1


@pytest.mark.parametrize("rotation", [90, 180, 270])
@pytest.mark.parametrize("ruled", [True, False])
@pdf_task
def test_sideways_table_on_upright_page(rotation, ruled):
    with pymupdf.open() as source, pymupdf.open() as doc:
        _draw(source.new_page(width=400, height=300), ruled=ruled)
        page = doc.new_page(width=600, height=600)
        page.show_pdf_page(pymupdf.Rect(30, 30, 570, 570), source, 0, rotate=rotation)
        _text(page, 50, 590, "正文另计")
        (table,) = extract(page)
        _check_table(table, ruled)
        assert table["rotation"] == (-rotation) % 360
        rect = page.search_for("北仓")[0]
        x0, y0, x1, y1 = table["rows"][0][0]["box"]
        assert x0 < (rect.x0 + rect.x1) / 1200 < x1
        assert y0 < (rect.y0 + rect.y1) / 1200 < y1


@pdf_task
def test_multi_level_header_and_wrapped_caption():
    with pymupdf.open() as doc:
        p = doc.new_page(width=520, height=320)
        _text(p, 30, 40, "表 11 秋季轮换")
        _text(p, 30, 57, "分区记录（单位为千箱）")
        for i in range(6):
            p.draw_line(
                (30 + 90 * i, 80 if i not in (2, 4) else 110), (30 + 90 * i, 200)
            )
        for i in range(5):
            p.draw_line((120 if i == 1 else 30, 80 + i * 30), (480, 80 + i * 30))
        for i, row in enumerate(
            [
                ["站点", "2025年", "", "2026年", ""],
                ["", "春季", "秋季", "春季", "秋季"],
                ["山站", "101", "", "101", "0"],
                ["海站", "99", "101", "101", "1"],
            ]
        ):
            for j, value in enumerate(row):
                _text(p, 40 + j * 90, 100 + i * 30, value)
        (table,) = extract(p)
        assert table["title"] == "表 11 秋季轮换\n分区记录（单位为千箱）"
        assert table["unit"] == "千箱" and table["date"] == ""
        assert table["columns"] == [
            "站点",
            "2025年 / 春季",
            "2025年 / 秋季",
            "2026年 / 春季",
            "2026年 / 秋季",
        ]
        assert [[h["col"] for h in row] for row in table["headers"]] == [
            [1, 2, 4],
            [2, 3, 4, 5],
        ]
        assert (
            table["headers"][0][0]["rowspan"] == table["headers"][0][1]["colspan"] == 2
        )
        assert _contents(table)[0] == ["山站", "101", "", "101", "0"]
        assert table["rows"][1][3]["header"] == "2026年 / 春季"


@pytest.mark.parametrize("side_by_side", [False, True])
@pytest.mark.parametrize("ruled", [False, True])
@pdf_task
def test_two_tables_do_not_share_numbers_notes_or_units(side_by_side, ruled):
    with pymupdf.open() as doc:
        page = doc.new_page(width=850, height=600)
        _draw(page, ruled=ruled)
        _draw(
            page,
            445 if side_by_side else 40,
            100 if side_by_side else 385,
            ruled=ruled,
            caption="表 8 物料记录",
            unit="件",
            note="注：含退货",
        )
        first, second = extract(page)
        _check_table(first, ruled)
        assert (second["title"], second["unit"], second["notes"]) == (
            "表 8 物料记录",
            "件",
            ["注：含退货"],
        )
        assert _contents(second) == _contents(first)


def _ocr():
    text = ""
    regions = []
    for r, row in enumerate(
        [["表 5 统计"], ["地区", "件数", "补数"], ["南", "7", "7"], ["北", "", "0"]]
    ):
        for c, value in enumerate(row):
            if not value:
                continue
            a, x, y = len(text), 0.1 + c * 0.24, 0.15 + r * 0.07
            text += value + "\n"
            regions.append(
                dict(start=a, end=a + len(value), box=[x, y, x + 0.12, y + 0.035])
            )
    return text, regions


def test_one_ocr_layer_keeps_observed_rectangles_and_rejects_incomplete_mapping():
    text, regions = _ocr()
    (table,) = from_regions(text, regions)
    assert table["method"] == "ocr" and table["title"] == "表 5 统计"
    assert _contents(table) == [["南", "7", "7"], ["北", "", "0"]]
    assert table["rows"][1][1]["box"] is None
    assert table["rows"][1][2]["box"] == pytest.approx(regions[-1]["box"])
    assert not from_regions(text, [])
    assert not from_regions(text, regions[1:])
    assert not from_regions(text, regions[:-1])
    assert not from_regions(text, regions[::-1])
    for box in (None, [0, 0, 1, 0], [0, 0, 1, float("nan")], [0.1, 0.35, 0.6, 0.39]):
        assert not from_regions(text, [*regions[:-1], dict(regions[-1], box=box)])


@pdf_task
def test_no_geometry_for_prose_or_cells_straddling_two_columns():
    with pymupdf.open() as doc:
        p = doc.new_page()
        assert extract(p) == []
        for i, words in enumerate(
            [["过去的记录", "这是一段"], ["说明问题", "另一段文字"]]
        ):
            for j, word in enumerate(words):
                _text(p, 20 + j * 120, 25 + i * 20, word)
        assert extract(p) == []
        _draw(p, x=40, y=200)
        _text(p, 225, 275, "12345")
        assert extract(p) == []


@pytest.mark.parametrize("shared", [True, False])
@pdf_task
def test_centered_unruled_parent_headings_are_not_mistaken_for_rows(shared):
    with pymupdf.open() as doc:
        p = doc.new_page(width=540, height=320)
        _text(p, 45, 35, "表 9 运量")
        if shared:
            _text(p, 45, 65, "站名")
        else:
            _text(p, 45, 90, "站名")
        for x, label in [(175, "2024年"), (375, "2025年")]:
            _text(p, x, 65, label)
        for j, label in enumerate(["春", "秋", "春", "秋"]):
            _text(p, 145 + 100 * j, 90, label)
        for i, row in enumerate(
            [["甲", "9", "6", "7", "3"], ["乙", "6", "9", "", "9"]]
        ):
            for j, value in enumerate(row):
                _text(p, 45 + 100 * j, 120 + 30 * i, value)
        (table,) = extract(p)
        assert table["columns"] == [
            "站名",
            "2024年 / 春",
            "2024年 / 秋",
            "2025年 / 春",
            "2025年 / 秋",
        ]
        assert table["date"] == "" and table["title"] == "表 9 运量"
        assert _contents(table) == [
            ["甲", "9", "6", "7", "3"],
            ["乙", "6", "9", "", "9"],
        ]


@pdf_task
def test_column_specific_units_and_dates_are_not_table_defaults():
    with pymupdf.open() as doc:
        p = doc.new_page()
        for i, row in enumerate(
            [
                ["车站", "2024年（单位：吨）", "件数"],
                ["甲站", "2.5吨", "25件"],
                ["乙站", "0.9吨", "11件"],
            ]
        ):
            for j, value in enumerate(row):
                _text(p, 30 + 140 * j, 85 + i * 26, value)
        (table,) = extract(p)
        assert table["columns"][1] == "2024年（单位：吨）"
        assert table["unit"] == table["date"] == ""
        assert _contents(table)[0] == ["甲站", "2.5吨", "25件"]


def test_ocr_keeps_unicode_minus_and_never_splits_a_line_by_character_count():
    text, regions = _ocr()
    text = text[:-2] + "−0.50\n"
    regions[-1]["end"] = len(text) - 1
    (table,) = from_regions(text, regions)
    assert table["rows"][1][2]["text"] == "−0.50"
    assert from_regions(text, [dict(start=0, end=len(text), box=[0, 0, 1, 1])]) == []


@pdf_task
def test_printed_dividers_use_character_bounds_and_preserve_empty_slot():
    with pymupdf.open() as doc:
        p = doc.new_page()
        for i, text in enumerate(
            ["表 8 样点记录", "样点｜昨日｜今日", "河谷北｜103.2｜103.2", "南岸｜｜0"]
        ):
            _text(p, 50, 60 + 24 * i, text)
        (table,) = extract(p)
        assert table["columns"] == ["样点", "昨日", "今日"]
        assert _contents(table) == [["河谷北", "103.2", "103.2"], ["南岸", "", "0"]]
        assert table["rows"][0][1]["box"][2] < table["rows"][0][2]["box"][0]
        assert table["rows"][1][1]["box"] is None
        _text(p, 50, 60 + 24 * 4, "东岸｜2｜1｜8")
        assert extract(p) == []


@pdf_task
def test_ruled_text_only_cells_keep_internal_spaces_and_missing_marks():
    with pymupdf.open() as doc:
        p = doc.new_page(width=470, height=340)
        for i, row in enumerate(
            [
                ["Sample  site", "Status", "Sample"],
                ["North  Bay", "Open", "N/A"],
                ["Coast", "", "Pending"],
            ]
        ):
            for j, value in enumerate(row):
                x, y = 20 + 140 * j, 60 + 28 * i
                p.draw_rect((x, y, x + 140, y + 28))
                if value:
                    p.insert_text((x + 4, y + 18), value)
        (table,) = extract(p)
        assert table["columns"] == ["Sample  site", "Status", "Sample"]
        assert _contents(table) == [
            ["North  Bay", "Open", "N/A"],
            ["Coast", "", "Pending"],
        ]
        assert table["rows"][1][1]["box"]


@pdf_task
def test_a_missing_marker_neither_ends_an_unruled_table_nor_starts_a_new_header():
    with pymupdf.open() as doc:
        p = doc.new_page()
        for i, value in enumerate(["总数", "103", "—", "0"]):
            _text(p, 40, 60 + i * 24, ["地区", "甲", "乙", "丙"][i])
            _text(p, 180, 60 + i * 24, value)
        (table,) = extract(p)
        assert _contents(table) == [["甲", "103"], ["乙", "—"], ["丙", "0"]]


@pdf_task
def test_no_calendar_year_from_table_number_or_unlabelled_four_digit_quantity():
    with pymupdf.open() as doc:
        p = doc.new_page()
        _text(p, 45, 40, "表 2024 生产记录")
        for r, row in enumerate([["西库", "2025"], ["东库", "1011"]]):
            for c, value in enumerate(row):
                x, y = 40 + 120 * c, 65 + 28 * r
                p.draw_rect((x, y, x + 120, y + 28))
                _text(p, x + 5, y + 19, value)
        (table,) = extract(p)
        assert table["title"] == "表 2024 生产记录" and table["date"] == ""
        assert table["headers"] == [] and table["columns"] == ["", ""]
        assert _contents(table) == [["西库", "2025"], ["东库", "1011"]]
