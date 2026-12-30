"""Offline checks for normalization and page boundaries in recognition sidecars."""
import pytest

from tests.test_research_scope import scoped as scoped
from tests.test_review_core import review as review
from tests.test_v27_literal import _add, _find


@pytest.mark.parametrize("name, placeholder", [
    ("档案.ocr.md", "<!-- 本地 OCR 未识别到文本内容 -->"),
    ("档案.oxr.md", "<!-- OXR 未识别到文本内容 -->"),
    ("空白.ocr.md", ""),
    ("跳页.ocr.md", None),
])
def test_scan_gaps_are_coverage_warnings_and_never_prose(scoped, name, placeholder):
    middle = "" if placeholder is None else f"## [原文页码 p.2-3]\n\n{placeholder}\n\n"
    body = f"## [原文页码 p.1]\n\n资料\n\n{middle}## [原文页码 p.4]\n\n小组"
    _add(scoped, body, name, "theory")
    assert not scoped.engine.sync_theory().errors
    for query in ("未识别到", "资料小组"):
        result = _find(scoped, query, "theory", normalized=True)
        assert result["partial"] and result["total"] == 0
        assert result["missing_page_count"] == 2 and not result["unread_count"]
        assert result["missing_pages"] == [
            {"relative_path": name, "page": n} for n in (2, 3)
        ]
    after, = _find(scoped, "小组", "theory")["hits"]
    assert after["page_start"] == after["page_end"] == 4
    assert after["context"] == "小组" and after["start"] == body.index("小组")


def test_adjacent_scan_pages_preserve_source_lines_offsets_and_delivery(scoped):
    body = ("## [原书页码 p.10 | PDF p.1]\r\n\r\n第一行\r\n资料\r\n\r\n"
            "## [原书页码 p.11 | PDF p.2]\r\n\r\n小组\r\n\r\n"
            "## [原书页码 p.12 | PDF p.3]\r\n\r\n上报")
    _add(scoped, body, "三页.ocr.md", "theory")
    assert not scoped.engine.sync_theory().errors
    for query, normalized in (("资料\n小组\n上报", False), ("资料小组上报", True)):
        result = _find(scoped, query, "theory", normalized=normalized)
        hit, = result["hits"]
        assert not result["partial"] and hit["text"] == "资料\n小组\n上报"
        assert (hit["line_start"], hit["line_end"]) == (4, 12)
        assert (hit["page_start"], hit["page_end"]) == (1, 3)
        assert (hit["start"], hit["end"]) == (body.index("资料"), len(body))
        start = hit["context_start"]
        assert body[start:start + len(hit["context"])] == hit["context"]
    assert not _find(scoped, "原书页码", "theory")["total"]
    assert not _find(scoped, "资料小组", "theory")["total"]


def test_normalized_accent_keeps_source_boundaries_and_overlaps(scoped):
    body = "Cafe\u0301 CAFÉ e\u0301ée\u0301"
    _add(scoped, body, "拼写.md", "theory")
    assert not scoped.engine.sync_theory().errors
    for query in ("CAFÉ", "Cafe\u0301"):
        hits = _find(scoped, query, "theory", normalized=True)["hits"]
        assert [h["text"] for h in hits] == ["Cafe\u0301", "CAFÉ"]
        assert all(body[h["start"]:h["end"]] == h["text"] for h in hits)
        assert _find(scoped, query, "theory")["total"] == 1
    hits = _find(scoped, "éé", "theory", normalized=True)["hits"]
    assert [h["text"] for h in hits] == ["É e\u0301", "e\u0301é", "ée\u0301"]
    assert not _find(scoped, "e", "theory", normalized=True)["total"]
