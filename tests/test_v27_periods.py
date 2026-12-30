"""Synthetic physical tables with independently specified periods and measures."""

import json

import pymupdf
import pytest

from paper_rag.feedback import InputProblem
from paper_rag.pdf_worker import pdf_task
from paper_rag.table_layout import extract
from paper_rag.table_review import calculate, review
from tests.test_v27_compact_delivery import _isolated, _tools


def _sheet(doc, rows, *, date="", unit="吨", continued=False, title="收储", note=""):
    page = doc.new_page(width=640, height=410)

    def text(x, y, value):
        if value:
            page.insert_text((x, y), value, fontname="china-s", fontsize=10)

    text(38, 33, "表9 " + title + ("（续）" if continued else ""))
    text(38, 50, "统计期：" + date if date else "")
    text(38, 69, "单位：" + unit if unit else "")
    for i, row in enumerate(rows):
        for j, value in enumerate(row):
            x, y = 30 + 145 * j, 88 + i * 32
            page.draw_rect((x, y, x + 145, y + 32))
            text(x + 8, y + 20, value)
    text(38, 106 + len(rows) * 32, note)
    gaps = []
    return dict(tables=extract(page, unresolved=gaps), unresolved_regions=gaps)


def _records(rows, **params):
    with pymupdf.open() as doc:
        data = _sheet(doc, rows, **params)
    return review({1: data}, "grain", {})[1]


@pytest.mark.parametrize(
    "start,end",
    [
        ("2025年上半年", "2025年下半年"),
        ("2025年初", "2025年末"),
        ("年初", "年末"),
        ("2025年第一季度", "2025年第二季度"),
        ("2025Q2", "2025Q3"),
        ("2025年1—3月累计", "2025年3月"),
        ("2025年1月", "2025年11月"),
        ("2025年3月1日", "2025年3月2日"),
        ("2025-03-01", "2025-03-02"),
        ("2025年", "2026年"),
    ],
)
@pdf_task
def test_unlike_periods_never_link_or_add(start, end):
    with pymupdf.open() as doc:
        pages = {
            1: _sheet(doc, [["库区", "入库"], ["北区", "24"]], date=start),
            2: _sheet(doc, [["库区", "入库"], ["南区", "32"]], date=end, continued=True),
        }
    result, (a, b) = review(pages, "changes", {})
    assert [a["date"], b["date"]] == [start, end]
    assert a["origin"] != b["origin"] and b["previous_hint"]["page"] == 1
    assert result["unresolved_pages"] == [2] and "续表" in b["warning"]
    assert b["date_evidence"] == ["统计期：" + end] and b["caption_boxes"]
    with pytest.raises(InputProblem, match="日期|时点|期间"):
        review(pages, "changes", dict(op="sum", ids=[a["id"], b["id"]]))


@pytest.mark.parametrize("period", ["2025年末", "2025年3月31日", "2025-03-31"])
@pdf_task
def test_same_stock_snapshot_allows_totals_and_a_unit_conversion(period):
    cells = _records(
        [["库区", "单位", "库存"], ["西库", "吨", "2"], ["东库", "千克", "800"],
         ["合计", "吨", "2.8"]],
        date=period,
        unit="",
    )
    assert all(c["measure_kind"] == "时点存量" and not c["warning"] for c in cells)
    calculation = calculate(cells, "compare")
    assert calculation["conversion"] and calculation["delta"] == "0.000"


@pdf_task
def test_period_columns_are_not_quantities_or_substrings():
    cells = _records(
        [["库区", "年份", "月份", "入库"], ["甲", "2024", "1", "14"],
         ["甲", "2024", "11", "28"], ["乙", "2025", "1", "45"]]
    )
    assert [c["date"] for c in cells] == ["2024年1月", "2024年11月", "2025年1月"]
    assert calculate(cells[:2], "change")["value"] == "100"
    for other in cells[1:]:
        with pytest.raises(InputProblem, match="统计期间"):
            calculate([cells[0], other], "sum")
    conflict, valid = _records(
        [["库区", "月份", "1月入库"], ["北", "11月", "1"], ["南", "1月", "2"]],
        date="2024年",
    )
    assert conflict["date"] == "待核" and "11月" in conflict["date_evidence"]
    assert "时点" in conflict["warning"] and valid["date"] == "2024年1月"
    with pytest.raises(InputProblem, match="时点"):
        calculate([conflict, valid], "difference")


@pdf_task
def test_two_points_can_be_compared_but_different_period_bases_cannot():
    cells = _records(
        [["库区", "年初库存", "年末库存"], ["南区", "8", "12"]], date="2025年"
    )
    assert [c["date"] for c in cells] == ["2025年初", "2025年末"]
    assert calculate(cells, "difference")["value"] == "4"
    with pytest.raises(InputProblem, match="时点"):
        calculate(cells, "sum")
    mixed = _records(
        [["库区", "2025年1—3月累计", "2025年3月"], ["新库", "9", "3"]]
    )
    for op in ["sum", "difference", "change"]:
        with pytest.raises(InputProblem, match="口径|期间"):
            calculate(mixed, op)


@pdf_task
def test_periods_on_the_row_axis_do_not_hide_the_subject():
    cells = _records(
        [["日期", "地区", "出库"], ["2024年", "西", "12"],
         ["2025年", "西", "18"], ["2025年", "东", "11"]]
    )
    assert calculate(cells[:2], "difference")["value"] == "6"
    assert calculate(cells[1:], "sum")["value"] == "29"
    with pytest.raises(InputProblem, match="对象"):
        calculate([cells[0], cells[2]], "change")
    with pytest.raises(InputProblem, match="期间"):
        calculate([cells[0], cells[2]], "sum")


@pytest.mark.parametrize("first", ["2024年第一季度", "2024年1—3月", "2024年上半年"])
@pdf_task
def test_reject_single_month_against_a_longer_reporting_window(first):
    records = _records([["片区", first, "2024年4月"], ["东", "15", "10"]])
    with pytest.raises(InputProblem, match="统计期间"):
        calculate(records, "difference")


@pdf_task
def test_period_evidence_in_row_names_and_same_basis_cumulative_totals():
    first, second, third = _records(
        [["项目", "收货"], ["上半年北站", "7"], ["下半年北站", "10"], ["下半年南站", "11"]],
        date="2025年",
    )
    assert calculate([first, second], "difference")["value"] == "3"
    assert calculate([second, third], "sum")["value"] == "21"
    with pytest.raises(InputProblem, match="统计期间"):
        calculate([first, third], "sum")
    cells = _records(
        [["分区", "累计收货"], ["东", "17"], ["西", "13"], ["总计", "30"]],
        date="2025年1至9月",
    )
    assert calculate(cells, "compare")["delta"] == "0"


@pytest.mark.parametrize("measure", ["平均重量", "单价", "单产", "中位数", "最高值", "指数"])
@pdf_task
def test_nonadditive_statistics_remain_comparable(measure):
    cells = _records(
        [["产区", measure], ["东", "7"], ["西", "9"], ["合计", "8"]],
        date="2026年上半年",
        unit="元" if measure == "单价" else "克",
    )
    assert all("不能直接加总" in c["warning"] for c in cells)
    assert calculate(cells[:2], "difference")["value"] == "2"
    with pytest.raises(InputProblem, match="加总"):
        calculate(cells[:2], "sum")
    with pytest.raises(InputProblem, match="加总"):
        calculate(cells, "compare")


@pytest.mark.parametrize(
    "metric,kwargs,reason",
    [
        ("库存", {}, "时点"),
        ("存量", {"date": "2024年"}, "时点"),
        ("库存", {"date": "2025年2月29日"}, "时点"),
        ("累计进货", {}, "累计"),
        ("进货", {"note": "注：分项有交叉，不得直接相加。"}, "表注"),
        ("进货", {"note": "注：各项均为平均值。"}, "平均"),
        ("进货", {"title": "平均进货量"}, "平均"),
    ],
)
@pdf_task
def test_scope_is_checked_even_outside_the_column(metric, kwargs, reason):
    cells = _records([["地点", metric], ["北", "20"], ["南", "18"]], **kwargs)
    assert reason in cells[0]["warning"]
    with pytest.raises(InputProblem, match=reason):
        calculate(cells, "sum")


@pytest.mark.parametrize(
    "metric,kwargs,marker",
    [
        ("每公顷产量", {}, "每公顷"),
        ("每平方米产量", {}, "每平方米"),
        ("入库（单位箱）", {}, "单位箱"),
        ("产量", {"title": "每公顷产量"}, "每公顷"),
        ("产量", {"note": "注：按每公顷计。"}, "每公顷"),
        ("入库", {"note": "注：单位为千克。"}, "千克"),
    ],
)
@pdf_task
def test_local_unit_qualifiers_never_inherit_a_conflicting_default(metric, kwargs, marker):
    cells = _records(
        [["地点", metric], ["北", "20"], ["南", "18"]], date="2025年末", **kwargs
    )
    for c in cells:
        assert not c["unit"] and "单位" in c["warning"]
        evidence = c["unit_evidence"]
        assert any(marker in e["text"] and e["box"] for e in evidence)
    with pytest.raises(InputProblem, match="单位或分母"):
        calculate(cells, "sum")


@pytest.mark.parametrize("project", [None, "Alpha"], ids=["general", "locked"])
def test_registered_reads_return_raw_periods_and_recheck_selected_ids(tmp_path, project):
    with _isolated(tmp_path) as engine:
        folder = engine.config.primary_dir / "Alpha"
        folder.mkdir()
        with pymupdf.open() as doc:
            for i, (period, zone) in enumerate(
                [("2026年上半年", "西"), ("2026年上半年", "南"), ("2026年下半年", "北")]
            ):
                _sheet(
                    doc,
                    [["片区", "出库", "每公顷产量"], [zone + "库", "21", "17"]],
                    date=period,
                    continued=i > 0,
                )
            doc.save(folder / "outbound.pdf")
        assert not engine.sync_primary().errors
        fn = _tools(project)["read_document_excerpt"]
        opts = dict(kb="primary", project="Alpha", relative_path="outbound.pdf")
        pin = json.loads(fn(**opts))["source"]
        opts.update(revision=pin["revision"], layout=pin["layout"], page_start=1, page_end=3)

        def read(req, cursor=None, budget=2400):
            raw = fn(**opts, table_request=req, max_bytes=budget, cursor=cursor)
            assert len(raw.encode()) <= budget
            return json.loads(raw)

        request = {"query": "北库 出库"}
        first = read(request)
        assert first["next_cursor"] and first["verified"] is False
        assert "error" in read({}, first["next_cursor"])
        cells, page = [], first
        while True:
            cells.extend(page["cells"])
            if not page["next_cursor"]:
                break
            page = read(request, page["next_cursor"])
        assert len(cells) == len({c["id"] for c in cells}) == 6
        by_pos = {(c["page"], c["col"]): c for c in cells}
        assert by_pos[3, 2]["date_evidence"] == ["统计期：2026年下半年"]
        assert by_pos[3, 2]["warning"] and by_pos[3, 2]["previous_hint"]["page"] == 2
        assert "每公顷" in by_pos[1, 3]["warning"]

        def add(*keys):
            return read(dict(op="sum", ids=[by_pos[k]["id"] for k in keys]), budget=8000)

        assert add((1, 2), (2, 2))["calculation"]["value"] == "42"
        assert "error" in add((1, 2), (3, 2))
        assert "error" in add((1, 3), (2, 3))
