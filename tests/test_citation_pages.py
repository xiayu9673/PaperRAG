"""Printed and slice-page provenance on local OCR and provider output."""
from pathlib import Path

import pymupdf
import pytest
from starlette.testclient import TestClient

from paper_rag.chunker import chunk_primary_document, chunk_theory_document
from paper_rag.config import load_config, OxrConfig
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.mcp_server import _format_hits
from paper_rag.oxr_client import parse_pdf_with_oxr
from paper_rag.parsers import parse_document
from paper_rag.pdf_tools import printed_start_hint, slice_pdf_pages
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import DeterministicTestEmbedder, DeterministicTestReranker, _write_test_config


def _pdf(path: Path, pages=5):
    with pymupdf.open() as doc:
        for _ in range(pages):
            doc.new_page()
        doc.save(path)


@pytest.mark.parametrize("chunk", [chunk_theory_document, chunk_primary_document])
@pytest.mark.parametrize("suffix", ["ocr", "oxr"])
def test_markers_survive_nested_headings_and_overlap(tmp_path, chunk, suffix):
    source = tmp_path / f"村志.{suffix}.md"
    source.write_text(
        "# 卷七\n\n## [原书页码 p.510 | PDF p.1]\n\n上页材料\n\n"
        "## [原书页码 p.511 | PDF p.2]\n\n### 水利\n\n" + "水利委员会。" * 55 +
        "\n\n## [原书页码 p.512-514 | PDF p.3-5]\n\n村史汇编\n",
        encoding="utf-8",
    )
    doc = parse_document(source)
    pieces = chunk(doc, chunk_size=120, chunk_overlap=35)
    assert doc.page_count == 5
    matched = [c for c in pieces if "委员会" in c.content]
    assert len(matched) > 1
    for part in matched:
        assert "原书页码 p.511 | PDF p.2 · L" in part.location
        assert part.page_start == part.page_end == 2
        assert "上页材料" not in part.content and "村史" not in part.content
    assert "p.512-514 | PDF p.3-5（批次范围）" in pieces[-1].location
    other = tmp_path / "ordinary.md"
    other.write_bytes(source.read_bytes())
    assert parse_document(other).page_count == 0
    assert all(c.location.startswith("L") for c in chunk(parse_document(other)))


def test_oxr_explicit_page_content_and_unordered_fallback(tmp_path):
    pdf = tmp_path / "原书.pdf"
    _pdf(pdf, 2)
    pages = [{"page_number": 1, "markdown": "第一部分"}, {"page_number": 2, "text": "第二部分"}]
    def transport(**kwargs):
        return {"data": {"result": {"outputs": {"pages": pages, "markdown": "仅有范围"}}}}
    for ordered in (True, False):
        result = parse_pdf_with_oxr(pdf, OxrConfig(), printed_page_start=201, transport_fn=transport)
        output = result.output_md.read_text(encoding="utf-8")
        if ordered:
            assert "原书页码 p.202 | PDF p.2]\n\n第二部分" in output
        else:
            assert "原书页码 p.201-202 | PDF p.1-2]\n\n仅有范围" in output
        pages.reverse()


@pytest.mark.parametrize("kb", ["theory", "primary"])
def test_slice_and_search_citations_on_incremental_upgrade(tmp_path, kb):
    cfg = load_config(_write_test_config(tmp_path))
    cfg.ensure_directories()
    engine = DualKnowledgeEngine(cfg, embedder=DeterministicTestEmbedder(),
                                 reranker=DeterministicTestReranker())
    project = "local" if kb == "primary" else ""
    root = cfg.primary_dir / project if project else cfg.theory_dir
    root.mkdir(exist_ok=True)
    src = tmp_path / "书.pdf"
    _pdf(src)
    dest = root / "农业.节选.pdf"
    slice_pdf_pages(src, dest, page_start=3, page_end=5, printed_page_start=201)
    assert printed_start_hint(dest) == 201
    result = parse_pdf_with_oxr(dest, OxrConfig(), batch_pages=1, printed_page_start=201,
                                transport_fn=lambda **kw: {"markdown": "柳堤村水费征收" if "_p2-2." in kw["filename"] else "其他地名"})
    sync = engine.sync_primary if project else engine.sync_theory
    store = engine.get_store(kb)
    try:
        assert not sync().errors
        with store._lock, store._conn:
            store._conn.execute("UPDATE documents SET page_count=0 WHERE source_path=?",
                                (str(result.output_md.resolve()),))
        report = sync()
        assert len(report.updated) == 1 and not report.errors
        assert not sync().updated
        with TestClient(create_app(engine=engine)) as client:
            payload = {"kb": kb, "project": project, "query": "柳堤村水费", "exact_phrase": "柳堤村水费"}
            response = client.post("/api/search", json=payload)
            assert response.is_success, response.text
            hit = response.json()["hits"][0]
            assert "原书页码 p.202 | PDF p.2" in hit["location"]
            assert hit["scan_pdf"] == dest.name
            hits = engine.search_primary("柳堤村水费", project=project) if project else engine.search_theory("柳堤村水费")
            assert "原书页码 p.202 | PDF p.2" in _format_hits(hits, kb)
            assert client.get("/api/file/preview", params={"kb":kb, "project":project,
                               "rel_path":dest.name}).json()["printed_start_hint"] == 201
    finally:
        engine.close()
