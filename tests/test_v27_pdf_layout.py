"""Synthetic PDF geometry, with no OCR, local library, or model calls."""

import pymupdf
import pytest

from paper_rag.pdf_layout import iter_lines, ordered_lines, read_lines
from paper_rag.pdf_worker import pdf_task


def _line(page, x, y, text, size=11, font=None):
    page.insert_text(
        (x, y),
        text,
        fontsize=size,
        fontname=font or ("helv" if text.isascii() else "china-s"),
    )


def _parallel(page, y, x, left, right):
    # Store lines in reverse display order and with offset baselines.
    for i in reversed(range(len(left))):
        _line(page, x, y + i * 24 + 5, right[i])
        _line(page, 36, y + i * 24, left[i])


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("second", [188, 419])
@pdf_task
def test_offset_gutters_spans_crop_and_exact_page_coordinates(
    tmp_path, rotation, second
):
    path = tmp_path / "sections.pdf"
    a = ["甲段首行留存", "甲段二行留存", "甲段末行留存"]
    b = ["乙段首行留存", "乙段二行留存", "乙段末行留存"]
    long = "讨论了物候观察的边界与局限，保留尚未解决的疑点。"
    if second == 419:
        a[1] += long
    else:
        b[1] += long
    with pymupdf.open() as doc:
        page = doc.new_page(width=690, height=850)
        page.set_cropbox((28, 32, 628, 832))
        _line(page, 36, 24, "物候观察通讯", 8)
        _line(page, 207, 69, "ANNUAL NOTES", 19, "hebo")
        _parallel(page, 123, second, a, b)
        _line(page, 280, 235, "附记")
        _parallel(page, 288, second, ["丙一", "丙二"], ["丁一", "丁二"])
        _line(page, 44, 392, "图 1 月度记录（缺报另计）", 9)
        _parallel(page, 460, second, ["戊一", "戊二"], ["己一", "己二"])
        _line(page, 36, 712, "注：观察仅限春季。", 9)
        _line(page, 290, 777, "17", 8)
        page.set_rotation(rotation)
        doc.save(path)
    original = path.read_bytes()
    with pymupdf.open(path) as doc:
        page = doc[0]
        stream = page.read_contents()
        lines = read_lines(page)
        assert [s.text for s in lines] == [
            "物候观察通讯",
            "ANNUAL NOTES",
            *a,
            *b,
            "附记",
            "丙一",
            "丙二",
            "丁一",
            "丁二",
            "图 1 月度记录（缺报另计）",
            "戊一",
            "戊二",
            "己一",
            "己二",
            "注：观察仅限春季。",
            "17",
        ]
        assert lines[1].bold and lines[1].size == pytest.approx(19)
        assert [s.column for s in lines] == [
            0,
            0,
            1,
            1,
            1,
            2,
            2,
            2,
            0,
            1,
            1,
            2,
            2,
            0,
            1,
            1,
            2,
            2,
            0,
            0,
        ]
        assert all(not s.table for s in lines)
        assert list(iter_lines(lines)) == list(ordered_lines(page))
        # Derotation must not dirty the loaded PDF. Page.get_text on a
        # separate reference handle supplies MuPDF's unrotated rectangles.
        assert not doc.is_dirty and page.rotation == rotation
        assert stream == page.read_contents()
        with pymupdf.open(stream=original) as reference:
            boxes = {
                span["text"]: span["bbox"]
                for block in reference[0].get_text("dict")["blocks"]
                for row in block["lines"]
                for span in row["spans"]
            }
        for item in lines:
            assert item.box == pytest.approx(boxes[item.text], abs=0.0002)
            shown = pymupdf.Rect(item.box) * page.rotation_matrix
            assert shown in page.rect
    assert path.read_bytes() == original


@pdf_task
def test_three_prose_columns_around_a_row_ordered_table():
    with pymupdf.open() as doc:
        page = doc.new_page(width=660, height=750)
        prose = [
            ["北岸监测站记录始于四月。", "雨季第一周未见明显积水。"],
            ["南岸观测员只在白天值班。", "另有一批设备仍未回收。"],
            ["两地的观测时点并不同步。", "以下按自然月分别汇总。"],
        ]
        for x, pair in zip((38, 250, 460), prose):
            for i, line in enumerate(pair):
                _line(page, x, 80 + 24 * i, line)
        _line(page, 38, 160, "表 2 分站记录")
        _line(page, 292, 190, "实收（份）")
        rows = [
            ["站点", "四月", "五月"],
            ["北岸", "012.0", "012.0"],
            ["南岸", "", "0"],
            ["东岸", "—", "-1.5"],
        ]
        for i, row in enumerate(rows):
            for x, cell in reversed(list(zip((38, 250, 460), row))):
                if cell:
                    _line(page, x, 215 + i * 25, cell)
        _line(page, 38, 323, "注：空白表示未报。", 9)
        _parallel(page, 400, 422, ["复查甲上", "复查甲下"], ["复查乙上", "复查乙下"])
        lines = read_lines(page)
        assert [s.text for s in lines] == [
            *(t for pair in prose for t in pair),
            "表 2 分站记录",
            "实收（份）",
            *(t for row in rows for t in row if t),
            "注：空白表示未报。",
            "复查甲上",
            "复查甲下",
            "复查乙上",
            "复查乙下",
        ]
        assert [s.column for s in lines[:6]] == [1, 1, 2, 2, 3, 3]
        assert all(s.table and not s.column for s in lines[8:-5])
        duplicates = [s for s in lines if s.text == "012.0"]
        assert [s.box[0] for s in duplicates] == [250, 460]


@pytest.mark.parametrize("ruled", [False, True])
@pdf_task
def test_two_column_table_retains_row_order(ruled):
    with pymupdf.open() as doc:
        page = doc.new_page(width=540, height=690)
        rows = [
            ("点位", "登记状态" if ruled else "份数"),
            ("绿洲", "补录" if ruled else "9"),
            ("鹭洲", "撤销" if ruled else "0"),
        ]
        for i, (left, right) in enumerate(rows):
            _line(page, 306, 99 + i * 24, right)
            _line(page, 45, 99 + i * 24, left)
        if ruled:
            for i in range(4):
                page.draw_line((30, 82 + 24 * i), (492, 82 + 24 * i))
            for x in (30, 285, 492):
                page.draw_line((x, 82), (x, 154))
        lines = read_lines(page)
        assert [s.text for s in lines] == [value for row in rows for value in row]
        assert all(s.table and not s.column for s in lines)


@pdf_task
def test_annotations_widgets_and_overlaps_do_not_replace_body_text():
    with pymupdf.open() as source:
        page = source.new_page(width=450, height=700)
        for x in (40, 40, 40.25, 228):
            _line(page, x, 68, "21.70")
        _line(page, 40, 68, "21.79")
        _line(page, 48, 240, "Printed under a note")
        page.add_freetext_annot((44, 222, 360, 253), "Private note")
        field = pymupdf.Widget()
        field.field_name = "extra"
        field.field_value = "Private field"
        field.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        field.rect = pymupdf.Rect(30, 300, 236, 339)
        page.add_widget(field)
        page.set_rotation(270)
        data = source.tobytes()
    with pymupdf.open(stream=data) as doc:
        page = doc[0]
        observations = read_lines(page)
        assert sorted(s.text for s in observations) == [
            "21.70",
            "21.70",
            "21.70",
            "21.79",
            "Printed under a note",
        ]
        assert [s.box[0] for s in observations if s.text == "21.70"] == [40, 40.25, 228]
        assert not doc.is_dirty and page.rotation == 270
        assert page.first_widget.field_value == "Private field"
        assert page.first_annot.info["content"] == "Private note"


@pdf_task
def test_blank_lines_follow_block_ids_and_staggered_indents_stay_in_order():
    with pymupdf.open() as doc:
        page = doc.new_page()
        assert list(ordered_lines(page)) == []
        page.insert_text((44, 60), "  Line 1\nLine 2", fontsize=12)
        page.insert_text((278, 150), "Indent 1\nIndent 2", fontsize=12)
        lines = read_lines(page)
        assert all(not line.column and not line.table for line in lines)
        assert [t for t, _ in iter_lines(lines)] == [
            "  Line 1",
            "Line 2",
            "",
            "Indent 1",
            "Indent 2",
        ]
        assert list(ordered_lines(page))[2] == ("", None)


@pdf_task
def test_adjacent_column_start_near_center_is_not_a_spanning_label():
    with pymupdf.open() as doc:
        page = doc.new_page(width=610, height=740)
        _line(page, 40, 23, "River log")
        _parallel(page, 88, 286, ["North A", "North B"], ["East A", "East B"])
        _line(
            page,
            36,
            195,
            "The next section starts here and spans the two unequal columns on this page.",
        )
        _parallel(page, 247, 431, ["West A", "West B"], ["South A", "South B"])
        _line(page, 36, 611, "[1] Missing dates excluded.", 8)
        _line(page, 36, 704, "River log")
        lines = read_lines(page)
        assert [s.text for s in lines] == [
            "River log",
            "North A",
            "North B",
            "East A",
            "East B",
            "The next section starts here and spans the two unequal columns on this page.",
            "West A",
            "West B",
            "South A",
            "South B",
            "[1] Missing dates excluded.",
            "River log",
        ]


@pdf_task
def test_alternating_indents_without_parallel_prose_are_not_columns():
    with pymupdf.open() as doc:
        page = doc.new_page()
        for i in range(6):
            _line(page, 44 if i % 2 == 0 else 207, 45 + i * 23, f"Line {i}")
        lines = read_lines(page)
        assert [s.text for s in lines] == [f"Line {i}" for i in range(6)]
        assert all(s.column == 0 for s in lines)


@pdf_task
def test_table_caption_can_disambiguate_text_only_aligned_entries():
    with pymupdf.open() as doc:
        page = doc.new_page()
        _line(page, 50, 66, "表 12 登记进度")
        for i, (a, b) in enumerate(
            [("点位", "复查"), ("绿洲", "待定"), ("鹭洲", "结束")]
        ):
            _line(page, 337, 93 + i * 24, b)
            _line(page, 50, 93 + i * 24, a)
        lines = read_lines(page)
        assert [s.text for s in lines] == [
            "表 12 登记进度",
            "点位",
            "复查",
            "绿洲",
            "待定",
            "鹭洲",
            "结束",
        ]
        assert all(s.table for s in lines[1:])


@pdf_task
def test_two_columns_whole_section_heading_and_three_field_table_share_offsets(
    tmp_path,
):
    from paper_rag.ocr_geometry import native_text
    from paper_rag.parsers import parse_document

    path = tmp_path / "notes.pdf"
    title = "第三章 春季巡护结果与观测点的差异"
    before = ["西段沿线保留了四处样方。", "连续三天均有记录。"]
    other = ["东段另有两处临时样方。", "临时样方未计入下表。"]
    cells = [("样方", "清晨", "傍晚"), ("杉林", "00.7", "00.7"), ("竹林", "0", "")]
    note = "注：空白表示设备未开启。"
    with pymupdf.open() as source:
        page = source.new_page(width=560, height=680)
        _parallel(page, 66, 235, before, other)
        _line(page, 113, 153, title, 17)
        _line(page, 36, 202, "表 3 各时段观测值")
        for i, row in enumerate(cells):
            for x, value in zip((36, 235, 412), row):
                if value:
                    _line(page, x, 230 + 24 * i, value)
        _line(page, 36, 304, note, 9)
        page.add_freetext_annot((405, 262, 465, 284), "99.9")
        source.save(path)
    expected = [
        *before,
        *other,
        title,
        "表 3 各时段观测值",
        *(s for row in cells for s in row if s),
        note,
    ]
    (block,) = parse_document(path).blocks
    with pymupdf.open(path) as doc:
        mapped = native_text(doc[0])
        assert mapped == block.text
        assert [mapped[r["start"] : r["end"]] for r in mapped.regions] == expected
        assert (mapped.index(title), title) in block.section_spans
        assert mapped.count("00.7") == 2 and "99.9" not in mapped
        for region in mapped.regions:
            x0, y0, x1, y1 = region["box"]
            if mapped[region["start"] : region["end"]] == title:
                assert x0 < 235 / 560 < x1 and y0 < 153 / 680 < y1


@pdf_task
def test_unlabelled_table_does_not_absorb_adjacent_prose():
    with pymupdf.open() as doc:
        page = doc.new_page(width=600, height=740)
        rows = [
            ["北区先报。", "南区后报。"],
            ["按月核对。", "仅含一季。"],
            ["站点", "一月", "二月"],
            ["柳树", "20", "5"],
            ["松树", "40", "15"],
            ["北区未定。", "南区已核。"],
            ["暂缓合计。", "仅供复核。"],
        ]
        for i, row in enumerate(rows):
            for x, text in zip((37, 237, 428), row):
                _line(page, x, 72 + i * 24, text)
        lines = read_lines(page)
        assert [s.text for s in lines] == [
            "北区先报。",
            "按月核对。",
            "南区后报。",
            "仅含一季。",
            *(s for row in rows[2:5] for s in row),
            "北区未定。",
            "暂缓合计。",
            "南区已核。",
            "仅供复核。",
        ]
        assert [s.table for s in lines] == [False] * 4 + [True] * 9 + [False] * 4


@pytest.mark.parametrize("page_rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("text_rotation", [0, 90, 180, 270])
@pdf_task
def test_text_and_page_rotation_are_independent(text_rotation, page_rotation):
    from paper_rag.ocr_geometry import native_text
    from paper_rag.pdf_layout import structure_lines
    from paper_rag.pdf_structure import Structure

    # The four equal-angle pairs render identically. Off-diagonal cases
    # include /Rotate only and a rotated text stream on an upright page.
    w, h = (842, 595) if text_rotation % 180 else (595, 842)
    items = [
        (45, 90, "第二章物候", 17),
        (45, 138, "早春的观察从山脚开始。", 11),
        (45, 168, "高处仍有积雪。", 11),
        (320, 138, "溪畔已经发芽。", 11),
        (320, 168, "山顶的记录另存。", 11),
        (45, 312, "第三章山顶记录", 17),
        (45, 349, "山顶的春季来得较晚。", 11),
    ]
    with pymupdf.open() as source:
        page = source.new_page(width=w + 42, height=h + 75)
        page.set_cropbox((18, 31, w + 18, h + 31))
        page.set_rotation(text_rotation)
        for x, y, text, size in reversed(items):
            origin = pymupdf.Point(x, y) * page.derotation_matrix
            page.insert_text(
                origin, text, fontname="china-s", fontsize=size, rotate=text_rotation
            )
        page.set_rotation(page_rotation)
        data = source.tobytes()
    with pymupdf.open(stream=data) as reference:
        native_boxes = {
            span["text"]: span["bbox"]
            for block in reference[0].get_text("dict")["blocks"]
            for row in block["lines"]
            for span in row["spans"]
        }
    with pymupdf.open(stream=data) as doc:
        page = doc[0]
        structured, width, height, to_display = structure_lines(page)
        assert (width, height) == (595, 842)
        lines = read_lines(page)
        assert (
            [s.text for s in lines]
            == [s.text for s in structured]
            == [t for _, _, t, _ in items]
        )
        assert [s.column for s in lines] == [0, 1, 1, 2, 2, 0, 0]
        assert all(s.horizontal for s in lines)
        for s, printed, (x, y, text, _) in zip(structured, lines, items, strict=True):
            assert (s.box[0], s.baseline) == pytest.approx((x, y), abs=0.0002)
            assert printed.box == pytest.approx(native_boxes[text], abs=0.0002)
            on_screen = pymupdf.Rect(native_boxes[text]) * page.rotation_matrix
            assert tuple(pymupdf.Rect(s.box) * to_display) == pytest.approx(
                tuple(on_screen), abs=0.0002
            )
        raw, _, headings = Structure().read(doc, 0)
        assert native_text(page) == raw
        assert [entry.title for entry in headings] == [items[0][2], items[5][2]]
        for entry in headings:
            visible = pymupdf.Rect(native_boxes[entry.title]) * page.rotation_matrix
            assert entry.top == pytest.approx(
                visible.y0 / page.rect.height, abs=0.000002
            )
        assert not doc.is_dirty and page.rotation == page_rotation


@pdf_task
def test_true_vertical_writing_never_becomes_a_horizontal_heading():
    from paper_rag.pdf_layout import structure_lines

    with pymupdf.open() as doc:
        page = doc.new_page(width=508, height=720)
        page.insert_font(fontname="china-s", wmode=1)
        _line(page, 122, 86, "春夏秋冬")
        page.set_rotation(270)
        lines, width, height, _ = structure_lines(page)
        assert (width, height) == (508, 720)
        assert "".join(s.text for s in lines) == "春夏秋冬"
        assert all(not s.horizontal and not s.column for s in lines)


@pdf_task
def test_short_divider_between_offset_columns_keeps_local_order():
    with pymupdf.open() as d:
        p = d.new_page(width=620, height=720)
        _parallel(
            p, 90, 193, ["早班开门。", "接通设备。"], ["采样开始。", "首轮结束。"]
        )
        _line(p, 44, 174, "现场过程补记")
        _parallel(
            p, 237, 394, ["晚班复核。", "位置相同。"], ["恢复供电。", "次轮结束。"]
        )
        assert [line.text for line in read_lines(p)] == [
            "早班开门。",
            "接通设备。",
            "采样开始。",
            "首轮结束。",
            "现场过程补记",
            "晚班复核。",
            "位置相同。",
            "恢复供电。",
            "次轮结束。",
        ]
