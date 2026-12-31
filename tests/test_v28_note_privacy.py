"""MCP may share structured locator candidates, never Studio's free-text annotation."""
from __future__ import annotations

import json

import pytest

from paper_rag import mcp_server
from paper_rag.ris_importer import RisRecord, build_annotation_payload
from tests.test_mcp_confirmed_edition import mcp_env as mcp_env


def test_annotation_privacy_across_registered_tools(mcp_env, monkeypatch):
    engine, _, _ = mcp_env
    monkeypatch.setenv("PAPER_RAG_CONFIG", str(engine.config.config_path))
    monkeypatch.setenv("PAPER_RAG_MCP_READ_ONLY", "1")
    monkeypatch.delenv("PAPER_RAG_LOCKED_PROJECT", raising=False)
    general, locked = [
        {t.name: t.fn for t in mcp_server.create_server(project)._tool_manager.list_tools()}
        for project in (None, "Alpha")
    ]
    path = engine.config.theory_dir / "合成.txt"
    path.write_text("水文观测结果。", encoding="utf8")
    assert not engine.sync_theory().errors
    db = engine.studio_store
    private = "周五回访赵老师"
    ris = build_annotation_payload(RisRecord(
        0, publication="水文记录学报（季刊）", volume="12", issue="3", pages="15-22",
        doi="10.1234/example.7", notes=[private, "DOI: 10.1111/hidden"],
    ))
    loc = "Vol.12(3):15-22"
    doi = "10.1234/example.7"
    # The import format and a handwritten lookalike are indistinguishable.
    # Never disclose the first unlabelled field, even with a complete locator.
    for note, summary in (
        (private, ""),
        (f"{private} · 另有约定", ""),
        (f"{private}研究 · {loc}", loc),
        (f"水文记录学报 · {private} · {loc}", ""),
        (f"{private} · 水文记录学报 · {loc}", ""),
        (f"水文记录学报 · {loc} · {private}", ""),
        (f"备注：{private} · {loc} · DOI: 10.1111/hidden", ""),
        (ris["note"], f"{loc} · DOI: {doi}"),
    ):
        db.upsert_annotation(kb="theory", relative_path=path.name, note=note,
                             reading_note="读书笔记不可分享", author_or_role="合成作者",
                             year_or_date="2025", tags=["气候"])
        before = db.get_annotation("theory", path.name)
        for compact in (True, False):
            listing = general["list_theory_sources"](compact=compact)
            hit = general["search_theory"](
                query="水文观测", mode="keyword", rerank=False, detail="compact" if compact else "full",
            )
            doc, = json.loads(listing)["documents"]
            assert doc["relative_path"] == path.name and "水文观测结果" in hit
            assert doc["tags"] == ["气候"] and "合成作者" in hit and "2025" in hit
            assert doc.get("venue_note", "") == summary
            assert ("题录=" in hit) == bool(summary)
            if summary:
                assert f"题录={summary}" in hit
            for secret in (private, "水文记录学报", "读书笔记不可分享", "10.1111/hidden"):
                assert secret not in listing and secret not in hit
        for registry in (general, locked):
            raw = registry["get_bibliography"](relative_paths=[path.name])
            ref, = json.loads(raw)["entries"]
            assert ref["author"] == "合成作者" and ref["year"] == "2025"
            assert "venue" in ref["missing_fields"] and "venue" not in ref
            assert ref.get("journal_page_range") == ("15-22" if summary else None)
            assert ref.get("doi") == (doi if doi in summary else None)
            if summary:
                assert "候选" in ref["provenance"]["journal_page_range"]
            for secret in (private, "水文记录学报", "读书笔记不可分享", "10.1111/hidden"):
                assert secret not in raw
        assert db.get_annotation("theory", path.name) == before


@pytest.mark.parametrize("note", [
    "人文地理", "Journal of Rural Studies", "同事的提醒", "(31)", ":2",
    "笔记: Vol.5(2):10-11", "NOTE：DOI: 10.1234/hidden",
    "随手记 · 10.1111/hidden", "整理 · 下期回访 · DOI: 10.1234/hidden",
    "Vol.5(2):10-11 私下核对", "Vol.5(2):10-11 · Vol.6(3):21-22",
    "DOI: 10.1234/name · DOI: 10.9999/hidden", "DOI: 10.1234/name · Vol.5(2):10-11",
    "DOI: 10.1234/name;hidden", "DOI: 10.1234/name:secret",
    "DOI: 10.1234/name.note:secret", "DOI: 10.1234/name.备注:私密",
    "DOI: 10.1234/name(private)", "DOI: 10.1234/name\n隐私",
    "DOI: 10.1234/name\u200bprivate", "DOI: 10.1234/ſecret",
    "DOI: 10.1234/" + "x" * 1000, "Vol.1(3):" + "9" * 60,
])
def test_no_raw_or_partially_matched_annotation(note):
    assert mcp_server._sanitize_venue_note(note) == ""


@pytest.mark.parametrize("suffix", [
    " · 笔记: 以下为备忘", " · 备注：回访 · DOI: 10.2345/secret",
    " nOtE: call next week", "\n备注: Vol.11(2):88-90",
])
def test_explicit_private_suffix_terminates_metadata(suffix):
    note = "任意自由文字 · Vol.7(1):21–28 · DOI: 10.1234/sample.1"
    assert mcp_server._sanitize_venue_note(note + suffix) == "Vol.7(1):21–28 · DOI: 10.1234/sample.1"


def test_display_is_rebuilt_from_typed_values_only():
    note = "未知来源·Vol.15(7):45 - 52·doi:10.1234/abc(23)4321-5."
    assert mcp_server._sanitize_venue_note(note) == "Vol.15(7):45-52 · DOI: 10.1234/abc(23)4321-5"
    assert mcp_server._sanitize_venue_note("DOI: 10.1234/sample") == "DOI: 10.1234/sample"
