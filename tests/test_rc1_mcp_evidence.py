"""Synthetic cross-connection checks for source labels, numeric reads and OCR coverage."""

import hashlib
import json
import os
import re
import sys
from pathlib import Path

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters, stdio_client
from mcp.server.mcpserver.exceptions import ToolError

from paper_rag import mcp_server
from paper_rag.feedback import InputProblem
from paper_rag.mcp_check import local_spec
from paper_rag.research import literal
from tests.test_rag_pipeline import _make_text_pdf
from tests.test_review_batch import draft
from tests.test_review_core import write
from tests.test_v27_compact_delivery import _isolated, _tools, project as project


def _pair(folder, suffix=".ocr.md", label="原文页码 p.3", *, header=True):
    pdf = folder / "packet.PDF"
    _make_text_pdf(pdf, ["Outside the requested scan."] * 5)
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    marker = f"> - PaperRAG-PDF-SHA256: {digest}\n\n" if header else ""
    side = pdf.with_suffix(suffix)
    side.write_text(f"{marker}## [{label}]\nArchive record.", encoding="utf8")
    return pdf, side


@pytest.fixture
def library(tmp_path):
    with _isolated(tmp_path) as engine:
        main = engine.config.primary_dir / "Alpha"
        main.mkdir()
        (main / "A.md").write_text("Archive agenda.", encoding="utf8")
        _pair(main)
        _make_text_pdf(main / "book.pdf", ["Archive published report."])
        core, _ = mcp_server.get_review_bundle()
        write(core, "说话人 1 00:01:00\nArchive respondent.", "review.txt", "Alpha")
        (main / "sub.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nArchive subtitles.\n", encoding="utf8")
        other = engine.config.primary_dir / "Beta"
        other.mkdir()
        write(core, "说话人 1 00:01:00\nArchive unrelated.", "A.md", "Beta")
        assert not engine.sync_primary().errors
        assert engine.primary_store.indexed_source(str(main / "A.md"))["doc_id"] == 1
        yield engine


def _paths(data, project):
    if project:
        return {h["relative_path"] for h in json.loads(data)["hits"]}
    return set(re.findall(r"^### .*?\(`([^`]+)`\)", data, re.M))


def _search(tier):
    return dict(query="Archive", project="Alpha", mode="keyword", rerank=False, top_k=15, source_tier=tier)


def test_source_filter_distinguishes_untyped_prose_from_legacy_interviews(library, project):
    search = _tools(project)["search_primary"]
    prose = search(**_search("unclassified"))
    raw = search(**_search("raw_transcript"))
    assert _paths(prose, project) == {"A.md", "book.pdf", "packet.ocr.md"}
    assert _paths(raw, project) == {"review.txt", "sub.srt"}
    assert "unrelated" not in prose + raw
    if not project:
        assert "证据层级=其他资料" in prose and "原始转录稿" not in prose
        assert "证据层级=原始转录稿" in raw


@pytest.mark.parametrize("mode,rerank", [("keyword", False), ("hybrid", True)])
def test_explicit_tier_is_not_starved_by_another_type(tmp_path, project, mode, rerank):
    with _isolated(tmp_path) as engine:
        root = engine.config.primary_dir / "Alpha"
        root.mkdir()
        for i in range(60):
            (root / f"memo-{i}.md").write_text("Archive " * 25, encoding="utf8")
        name = "respondent.txt"
        (root / name).write_text("受访人：Archive opened in 2020 after extended negotiations.", encoding="utf8")
        engine.studio_store.set_material_kind("Alpha", name, "interview")
        assert not engine.sync_primary().errors
        search = _tools(project)["search_primary"]
        for top_k in (1, 50):
            args = _search("raw_transcript") | dict(top_k=top_k, mode=mode, rerank=rerank)
            assert _paths(search(**args), project) == {name}
            assert not _paths(search(**args, doc_filter="memo"), project)


def test_explicit_tier_follows_publication_and_withdrawal(library, project):
    core, index = mcp_server.get_review_bundle()
    name = "version.txt"
    _, reference = draft(core, name, "青舟社区", project="Alpha")
    assert not library.sync_primary().errors
    search = _tools(project)["search_primary"]

    def find(edition, tier):
        return search(**(_search(tier) | dict(query="桥边", doc_filter=name, edition=edition)))

    assert "清合社区" in find("auto", "raw_transcript")
    core.handle("confirm", reference)
    index.refresh("Alpha", name)
    for edition in ("auto", "confirmed"):
        assert "青舟社区" in find(edition, "cleaned_transcript")
        assert not _paths(find(edition, "raw_transcript"), project)
    assert "清合社区" in find("original", "raw_transcript")
    assert not _paths(find("original", "cleaned_transcript"), project)
    core.handle("unconfirm", reference)
    assert not _paths(find("auto", "cleaned_transcript"), project)
    assert "清合社区" in find("auto", "raw_transcript")


_READS = ("get_document_outline", "get_chunk_context", "read_document_excerpt")


def _args(name, doc_id):
    return dict(kb="primary", project="Alpha", doc_id=doc_id, **({"chunk_index": 0} if name == "get_chunk_context" else {}))


def test_sdk_cannot_coerce_booleans_or_text_to_another_document(library, project):
    server = mcp_server.create_server(project)
    for name in _READS:
        for value in (True, "1", 1.0):
            with pytest.raises(ToolError, match="doc_id"):
                anyio.run(server.call_tool, name, _args(name, value))


def test_real_readonly_stdio_rejects_boolean_id_and_preserves_integer_reads(library, project):
    async def check():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-IB", "-m", "paper_rag.mcp_server"] + (["--project", project] if project else []),
            cwd=str(Path(sys.executable).absolute().parent),
            env=local_spec(library.config.config_path, "read")["env"],
        )
        with open(os.devnull, "w") as sink:
            async with stdio_client(params, errlog=sink) as streams:
                async with ClientSession(*streams) as client:
                    await client.initialize()
                    for name in _READS:
                        bad = await client.call_tool(name, _args(name, True))
                        assert bad.is_error and "doc_id" in bad.content[0].text and "A.md" not in bad.content[0].text
                    good = await client.call_tool("read_document_excerpt", _args("read_document_excerpt", 1))
                    assert not good.is_error and "Archive agenda" in good.content[0].text
                    found = await client.call_tool("search_primary", _search("unclassified"))
                    assert _paths(found.content[0].text, project) == {"A.md", "book.pdf", "packet.ocr.md"}
                    scan = await client.call_tool("search_primary", dict(
                        query="Archive", project="Alpha", mode="literal", doc_filter="packet.ocr.md",
                    ))
                    assert json.loads(scan.content[0].text)["missing_page_count"] == 4

    anyio.run(check)


@pytest.mark.parametrize("kb", ["primary", "theory"])
@pytest.mark.parametrize("suffix,label", [
    (".ocr.md", "原文页码 p.3"),
    (".oxr.md", "原书页码 p.99 | PDF p.3"),
])
def test_verified_scan_reports_both_outer_ranges_without_reading_pdf_text(
    tmp_path, monkeypatch, project, kb, suffix, label
):
    with _isolated(tmp_path) as engine:
        main = engine.config.primary_dir / "Alpha"
        main.mkdir()
        pdf, side = _pair(main if kb == "primary" else engine.config.theory_dir, suffix, label)
        assert not getattr(engine, "sync_" + kb)().errors
        monkeypatch.setattr(literal, "_pdf", lambda *_: pytest.fail("unrequested PDF extraction"))
        search = _tools(project)["search_" + kb]
        args = dict(mode="literal", query="Archive", doc_filter=side.name)
        if kb == "primary":
            args["project"] = "Alpha"
        result = json.loads(search(**args))
        assert result["total"] == result["scanned"] == 1
        assert result["partial"] and result["missing_page_count"] == 4
        assert result["missing_pages"] == [
            dict(relative_path=side.name, missing_page_count=4, sample_pages=[1, 2, 4])
        ]
        full = json.loads(search(**args, expand_missing_pages=True))
        assert [r["page"] for r in full["missing_pages"]] == [1, 2, 4, 5]
        pdf.write_bytes(b"changed original")
        changed = json.loads(search(**args))
        assert changed["partial"] and changed["unread_count"] == 1
        assert not changed["missing_pages"] and not changed["hits"]


@pytest.mark.parametrize("header,label", [(False, "原文页码 p.3"), (True, "原书页码 p.99")])
def test_no_inferred_outer_pages_without_provenance_or_physical_labels(tmp_path, header, label):
    with _isolated(tmp_path) as engine:
        _, side = _pair(engine.config.theory_dir, label=label, header=header)
        assert not engine.sync_theory().errors
        data = json.loads(_tools(None)["search_theory"](query="Archive", mode="literal", doc_filter=side.name))
        assert data["total"] == 1 and not data["missing_pages"]


def test_outer_ranges_obey_the_same_limit_as_internal_gaps():
    digest = "a" * 64
    text = f"> - PaperRAG-PDF-SHA256: {digest}\n## [原文页码 p.50001]\nFound."
    with pytest.raises(InputProblem, match="页码范围"):
        literal._scan_bodies(text, [0], [], dict(page_count=100002, file_hash=digest))
