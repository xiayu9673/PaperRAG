"""Unmerged annual headings in synthetic horizontal tables."""

import pytest

from paper_rag.feedback import InputProblem
from paper_rag.pdf_worker import pdf_task
from paper_rag.table_review import calculate
from tests.test_v27_periods import _records


@pytest.mark.parametrize(
    "year,stub,a,b",
    [
        ("2028年", "项目", "上半年过磅", "下半年过磅"),
        ("2029", "时段", "第一季度收货", "第二季度收货"),
        ("2030年度", "指标", "年初库存", "年末库存"),
    ],
)
@pdf_task
def test_repeated_year_has_a_named_period_header(year, stub, a, b):
    rows = _records(
        [
            ["年度", year, year],
            [stub, a, b],
            ["木材", "31", "38"],
            ["陶器", "20", "42"],
        ]
    )
    assert [c["text"] for c in rows] == ["31", "38", "20", "42"]
    assert [c["header"] for c in rows[:2]] == [year + " / " + x for x in (a, b)]
    assert all(len(c["header_boxes"]) == 2 and not c.get("ambiguous") for c in rows)
    assert rows[0]["date"] != rows[1]["date"]
    assert calculate(rows[:2], "difference")["value"] == "7"
    assert calculate(rows[::2], "sum")["value"] == "51"
    with pytest.raises(InputProblem, match="期间"):
        calculate(rows[:2], "sum")


@pdf_task
def test_year_headers_do_not_relax_metric_or_period_checks():
    rows = _records(
        [
            ["物料", "2027年", "2027年", "2027年"],
            ["指标", "2月进场", "3月出场", "1—3月累计进场"],
            ["木片", "17", "11", "26"],
        ]
    )
    assert [c["text"] for c in rows] == ["17", "11", "26"]
    for other in rows[1:]:
        for op in ("sum", "difference"):
            with pytest.raises(InputProblem):
                calculate([rows[0], other], op)


@pytest.mark.parametrize(
    "second",
    [
        ["木料", "优等", "普通"],
        ["甲柜", "2023", "2024"],
        ["指标", "上半年", ""],
        ["项目", "上半年", "上半年"],
        ["指标", "1", "2"],
    ],
)
@pdf_task
def test_duplicate_years_alone_do_not_erase_the_first_observation(second):
    records = _records([["货架", "2027年", "2027年"], second, ["丙柜", "9", "3"]])
    assert [c["text"] for c in records[:2]] == second[1:]
    assert all(c.get("ambiguous") for c in records)
    with pytest.raises(InputProblem):
        calculate(records[-2:], "sum")
