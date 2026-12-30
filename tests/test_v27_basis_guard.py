"""A changed survey population can make a mathematically valid difference misleading."""

import json

import pymupdf
import pytest

from paper_rag.feedback import InputProblem
from paper_rag.pdf_worker import pdf_task
from paper_rag.table_review import review, calculate
from tests.test_v27_compact_delivery import _isolated, _tools
from tests.test_v27_complex_tables import _text, _read
from tests.test_v27_periods import _sheet


@pdf_task
def turnout(note, *, next_page=False, path=None):
    with pymupdf.open() as d:
        page = _sheet(
            d,
            [["年份", "登记率"], ["2023年", "20"], ["2024年", "25"]],
            title="登记调查",
            unit="%",
            note="" if next_page else note,
        )
        pages = {1: page}
        if next_page:
            second = d.new_page()
            _text(second, 47, 54, note)
            pages[2] = _read(second)
        if path:
            d.save(path)
        return pages


@pytest.mark.parametrize(
    "note",
    [
        "注：分母由在校生改为应届生。",
        "注：两次统计口径不同。",
        "说明：不可直接同比。",
        "注：分母已调整。",
    ],
)
@pytest.mark.parametrize("next_page", [True, False])
def test_incompatible_rate_comparison(note, next_page):
    if next_page:
        note = "表9注：" + note.split("：")[1]
    pages = turnout(note, next_page=next_page)
    header, cells = review(pages, "survey", {})
    assert not header["verified"] and len(cells) == 2
    assert all("口径" in c["warning"] for c in cells)
    if next_page:
        assert all("第 2 页" in c["warning"] and not c["notes"] for c in cells)
        assert header["unresolved_regions"][0]["note"] == note
    else:
        assert cells[0]["notes"] == [note]
    for op in ("difference", "change"):
        with pytest.raises(InputProblem, match="口径"):
            review(pages, "survey", dict(op=op, ids=[c["id"] for c in cells]))


@pytest.mark.parametrize(
    "note",
    [
        "注：口径不变。",
        "注：分母未发生变化。",
        "注：同口径，可比。",
        "表19注：口径不同。",
    ],
)
def test_explicit_stable_basis_and_other_reference(note):
    _, cells = review(turnout(note, next_page=note.startswith("表")), "survey", {})
    res = calculate(cells, "difference")
    assert (res["value"], res["unit"]) == ("5", "百分点")


def test_mcp_same_number_note_is_a_review_lead_not_an_approved_link(tmp_path):
    with _isolated(tmp_path) as engine:
        (engine.config.primary_dir / "Alpha").mkdir()
        f = engine.config.theory_dir / "survey.pdf"
        turnout("表9注：分母改变，不可同比。", next_page=True, path=f)
        assert not engine.sync_theory().errors
        for project in (None, "Alpha"):
            read = _tools(project)["read_document_excerpt"]
            args = dict(kb="theory", relative_path=f.name)
            pin = json.loads(read(**args))["source"]
            args.update(
                layout=pin["layout"],
                revision=pin["revision"],
                page_start=1,
                page_end=2,
                max_bytes=6000,
            )
            rows = json.loads(read(**args, table_request={}))
            assert len(rows["cells"]) == 2 and all(
                "口径" in c["warning"] for c in rows["cells"]
            )
            outcome = json.loads(
                read(
                    **args,
                    table_request=dict(
                        op="difference", ids=[c["id"] for c in rows["cells"]]
                    ),
                )
            )
            assert "calculation" not in outcome and "口径" in str(outcome)
