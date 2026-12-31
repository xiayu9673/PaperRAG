"""Missing-page summaries and exhaustive, authorized continuation on synthetic data."""
from __future__ import annotations

import json

import pymupdf
import pytest

from paper_rag.feedback import InputProblem
from paper_rag.research import literal, reading
from tests.test_backup import library as library
from tests.test_evidence_workbench import Studio
from tests.test_mcp_confirmed_edition import mcp_env as mcp_env
from tests.test_research_notebook import connection
from tests.test_research_scope import scoped as scoped
from tests.test_review_core import review as review
from tests.test_v27_literal import _add, _find
from tests.test_v27_literal_mcp import _call, _registry


def _scan(last, after="附录"):
    return f"## [原文页码 p.1]\n卷首\n## [原文页码 p.{last}]\n{after}"


def _pages(search, total, missing):
    cursor, count, pages = None, 0, []
    for index in range(100):
        budget = (1024, 1450, 2200)[index % 3]
        result = search(cursor=cursor, max_bytes=budget)
        assert reading.size(result) <= budget
        assert result["partial"] and result["missing_page_count"] == missing
        assert result["total"] == total and result["offset"] == count
        count += len(result["hits"])
        if count < total:
            assert result["hits"] and not result["missing_pages"] and not result["unread"]
        pages.append(result)
        cursor = result["next_cursor"]
        if not cursor:
            assert count == total
            return pages
        assert cursor not in {row["next_cursor"] for row in pages[:-1]}
    pytest.fail("Literal continuation did not terminate")


@pytest.mark.parametrize("kb", ["theory", "primary"])
def test_hits_precede_coverage_and_every_gap_is_recoverable(scoped, kb):
    # An earlier scan and an unread file must not bury a later correction.
    _add(scoped, _scan(202), "B.ocr.md", kb)
    _add(scoped, _scan(3, "改 改 改"), "C.oxr.md", kb)
    _add(scoped, "改 改", "D.txt", kb)
    sync = scoped.engine.sync_primary if kb == "primary" else scoped.engine.sync_theory
    assert not sync().errors
    _add(scoped, "改 尚未同步的私密内容", "A.txt", kb)
    compact = []
    for expand in (False, True):
        pages = _pages(
            lambda **opts: _find(scoped, "改", kb, expand_missing_pages=expand, **opts), 5, 201,
        )
        assert all(p["unread_count"] == 1 and "私密" not in str(p) for p in pages)
        assert [r["relative_path"] for p in pages for r in p["unread"]] == ["A.txt"]
        hits = [hit for p in pages for hit in p["hits"]]
        assert [(h["relative_path"], h["start"]) for h in hits] == (
            [("C.oxr.md", len(_scan(3, "")) + i) for i in (0, 2, 4)]
            + [("D.txt", 0), ("D.txt", 2)]
        )
        gaps = [row for p in pages for row in p["missing_pages"]]
        if expand:
            assert len(pages) > len(compact)
            assert gaps == ([dict(relative_path="B.ocr.md", page=i) for i in range(2, 202)]
                            + [dict(relative_path="C.oxr.md", page=2)])
        else:
            compact = pages
            assert gaps == [
                dict(relative_path="B.ocr.md", missing_page_count=200, sample_pages=[2, 3, 4]),
                dict(relative_path="C.oxr.md", missing_page_count=1, sample_pages=[2]),
            ]


def test_summary_pages_without_hits_keep_totals_and_validate_every_cursor(scoped):
    names = [f"卷{i:02d}.ocr.md" for i in range(21)]
    for name in names:
        _add(scoped, _scan(102), name, "theory")
    assert not scoped.engine.sync_theory().errors
    pages = _pages(lambda **opts: _find(scoped, "待查", "theory", **opts), 0, 2100)
    assert len(pages) > 1
    assert [row for p in pages for row in p["missing_pages"]] == [
        dict(relative_path=n, missing_page_count=100, sample_pages=[2, 3, 4]) for n in names
    ]
    cursor = pages[0]["next_cursor"]
    for change in (dict(expand_missing_pages=True), dict(doc_filter="卷00")):
        with pytest.raises(InputProblem, match="第一页"):
            _find(scoped, "待查", "theory", cursor=cursor, **change)
    # Same number of missing pages and same sample, different edition.
    _add(scoped, _scan(102, "后记"), names[-1], "theory")
    assert not scoped.engine.sync_theory().errors
    with pytest.raises(InputProblem, match="第一页"):
        _find(scoped, "待查", "theory", cursor=cursor)


def test_boundary_preserves_small_page_rows_and_counts_repeated_labels_once(scoped):
    marker = "## [原文页码 p.2-4]\n<!-- 本地 OCR 未识别到文本内容 -->\n"
    body = "## [原文页码 p.1]\n值\n" + marker * 2 + "## [原文页码 p.5]\n班"
    _add(scoped, body, "甲.ocr.md", "theory")
    assert not scoped.engine.sync_theory().errors
    result = _find(scoped, "值班", "theory", normalized=True)
    assert result["partial"] and not result["total"] and not result["next_cursor"]
    assert result["missing_page_count"] == 3
    assert result["missing_pages"] == [dict(relative_path="甲.ocr.md", page=n) for n in (2, 3, 4)]


def test_bad_expansion_is_rejected_before_enumerating_files(scoped, monkeypatch):
    monkeypatch.setattr(literal, "_names", lambda *_: pytest.fail("Unexpected source enumeration"))
    for flag in ("false", 1, None):
        with pytest.raises(InputProblem, match="expand_missing_pages"):
            _find(scoped, "待查", "theory", expand_missing_pages=flag)


def test_pdf_gaps_include_only_uncovered_pages_and_recheck_saved_ocr(scoped, monkeypatch):
    path = scoped.roots["theory"] / "册.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((30, 40), "Archive")
        for _ in range(36):
            doc.new_page()
        doc.save(path)
    assert not scoped.engine.sync_theory().errors
    version = scoped.catalog("theory").inspect(path.name)["source_version"]
    saved = dict(hash=version, texts={"3": "补扫"}, drafts={"4": "未保存"})
    monkeypatch.setattr(scoped.db, "page_ocr_record", lambda *_: json.dumps(saved))
    result = _find(scoped, "补扫", "theory")
    assert result["hits"][0]["page_start"] == 3 and result["partial"]
    assert result["missing_pages"] == [
        dict(relative_path=path.name, missing_page_count=35, sample_pages=[2, 4, 5]),
    ]
    opts = dict(kb="theory", expand_missing_pages=True, max_bytes=1024)
    page = _find(scoped, "未保存", **opts)
    assert not page["hits"] and page["next_cursor"] and page["missing_page_count"] == 35
    saved["texts"]["37"] = "人工校对"
    with pytest.raises(InputProblem, match="第一页"):
        _find(scoped, "未保存", cursor=page["next_cursor"], **opts)


def test_registered_general_and_locked_search_tools_on_both_libraries(mcp_env, monkeypatch):
    engine, _, _ = mcp_env
    monkeypatch.setenv("PAPER_RAG_MCP_READ_ONLY", "1")
    for root in (engine.config.primary_dir / "Alpha", engine.config.theory_dir):
        (root / "存档.ocr.md").write_bytes(_scan(122, "补记").encode())
    assert not engine.sync_primary().errors and not engine.sync_theory().errors
    for project in (None, "Alpha"):
        tools = _registry(project)
        for kb in ("theory", "primary"):
            fn = tools["search_" + kb]
            opts = dict(query="补记", doc_filter="存档")
            if kb == "primary" and not project:
                opts["project"] = "Alpha"
            summary = _call(fn, **opts)
            assert summary["hits"][0]["page_start"] == 122
            assert summary["missing_pages"] == [
                dict(relative_path="存档.ocr.md", missing_page_count=120, sample_pages=[2, 3, 4]),
            ]
            full = _call(fn, expand_missing_pages=True, **opts)
            assert not full["next_cursor"] and full["hits"] == summary["hits"]
            assert full["missing_pages"] == [dict(relative_path="存档.ocr.md", page=n) for n in range(2, 122)]
            for mode, expand in [("keyword", True), ("literal", 1)]:
                error = json.loads(fn(mode=mode, expand_missing_pages=expand, **opts))
                assert not error["ok"] and "expand_missing_pages" in error["error"]
            if kb == "primary":
                error = json.loads(fn(cross_interview=True, expand_missing_pages=True, **opts))
                assert not error["ok"] and "expand_missing_pages" in error["error"]


def test_studio_expansion_only_receipts_for_hits_and_revocation(library):
    engine, client, _ = library
    for root in (engine.config.primary_dir / "Alpha", engine.config.theory_dir):
        (root / "资料.ocr.md").write_bytes(_scan(82, "补记").encode())
    assert not engine.sync_primary().errors and not engine.sync_theory().errors
    studio = Studio(client, engine.config)
    book = studio.call("research/create", title="缺页核对")["id"]
    call = connection(client, studio, book)
    opts = dict(query="补记", mode="literal", doc_filter="资料")
    for name in ("search_theory", "search_primary"):
        summary = call(name, **opts)
        assert summary["missing_pages"][0]["sample_pages"] == [2, 3, 4]
        pages = _pages(lambda **kw: call(name, expand_missing_pages=True, **opts, **kw), 1, 80)
        assert pages[0]["hits"] and pages[0]["delivery_id"] == summary["delivery_id"]
        assert all("delivery_id" not in p for p in pages[1:])
        assert [r["page"] for p in pages for r in p["missing_pages"]] == list(range(2, 82))
    assert call("get_research_brief")["delivery_count"] == 2
    studio.call("research/revoke")
    denied = call("search_primary", **opts, expand_missing_pages=True, cursor=pages[0]["next_cursor"])
    assert not denied["authorized"] and "missing_pages" not in denied
