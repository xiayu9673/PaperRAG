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


def test_locate_batch_page_disambiguates_caches_and_guards_api(tmp_path):
    from paper_rag.config import add_mounted_primary_project
    from paper_rag.local_ocr import locate_batch_page

    cfg_path = _write_test_config(tmp_path)
    mounted = tmp_path / "ext_scans"
    mounted.mkdir()
    pdf_path = mounted / "地方志批次.pdf"
    doc = pymupdf.open()
    for _ in range(6):
        doc.new_page()
    doc.save(pdf_path)
    doc.close()

    add_mounted_primary_project(cfg_path, "外挂", mounted)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    engine = DualKnowledgeEngine(cfg, embedder=DeterministicTestEmbedder())

    ocr_calls: list[list[str]] = []
    fake_pages = {
        "page_0001.png": "卷首目录与凡例说明。",
        "page_0002.png": "脚注略提水渠工程，未展开。",
        "page_0003.png": "关于水渠工程的详细修建记录，民国二十三年秋动工，全村集资修筑。",
        "page_0004.png": "次年春竣工验收，灌溉农田三百亩。",
        "page_0005.png": "后附村规民约摘录。",
        "page_0006.png": "附录统计表。",
    }

    def fake_ocr(img_paths):
        names = [p.name for p in img_paths]
        ocr_calls.append(names)
        return [fake_pages.get(name, "") for name in names]

    try:
        # Disambiguates p.3 over p.2 even though both mention "水渠工程"
        r1 = locate_batch_page(
            pdf_path,
            page_start=1,
            page_end=6,
            phrase="水渠工程",
            snippet="关于水渠工程的详细修建记录，民国二十三年秋动工，全村集资修筑。",
            ocr_images_fn=fake_ocr,
        )
        assert r1["matched"] is True and r1["page"] == 3 and r1["cached"] is False
        assert r1["candidate_pages"] == [2, 3]
        first_call_count = len(ocr_calls)

        # Second call within same batch hits memory cache (0 new OCR invocations)
        r2 = locate_batch_page(
            pdf_path,
            page_start=1,
            page_end=6,
            phrase="农田三百亩",
            snippet="次年春竣工验收，灌溉农田三百亩。",
            ocr_images_fn=fake_ocr,
        )
        assert r2["matched"] is True and r2["page"] == 4 and r2["cached"] is True
        assert len(ocr_calls) == first_call_count

        # Unmatched phrase falls back cleanly to page_start without guessing
        r3 = locate_batch_page(
            pdf_path,
            page_start=2,
            page_end=4,
            phrase="不存在的词条",
            snippet="完全无关的另一段内容",
            ocr_images_fn=fake_ocr,
        )
        assert r3["matched"] is False and r3["page"] == 2

        # API works on read-only mounted project and enforces range & path guardrails
        with TestClient(create_app(engine=engine, local_ocr_override=fake_ocr)) as client:
            ok = client.post(
                "/api/file/locate-page",
                json={
                    "kb": "primary",
                    "project": "外挂",
                    "rel_path": pdf_path.name,
                    "page_start": 1,
                    "page_end": 6,
                    "phrase": "水渠工程",
                    "snippet": "关于水渠工程的详细修建记录，民国二十三年秋动工，全村集资修筑。",
                },
            )
            assert ok.is_success, ok.text
            assert ok.json()["matched"] is True and ok.json()["page"] == 3

            # Reject excessive range (>50 pages) and path traversal
            assert client.post(
                "/api/file/locate-page",
                json={"kb": "primary", "project": "外挂", "rel_path": pdf_path.name, "page_start": 1, "page_end": 80},
            ).status_code == 400
            assert client.post(
                "/api/file/locate-page",
                json={"kb": "primary", "project": "外挂", "rel_path": "../secret.pdf", "page_start": 1, "page_end": 2},
            ).status_code == 403
    finally:
        engine.close()


def test_batch_page_locator_checks_later_pages_even_after_a_cached_match(tmp_path):
    from paper_rag.local_ocr import locate_batch_page
    path = tmp_path / "scan.pdf"
    with pymupdf.open() as pdf:
        for _ in range(7):
            pdf.new_page()
        pdf.save(path)
    pages = {"page_0001.png": "河道工程补贴的试点开始实施",
             "page_0007.png": "河道工程补贴的试点开始实施，统一组织清理，水利站负责验收。"}
    def ocr(images):
        return [pages.get(p.name, "") for p in images]
    first = locate_batch_page(path, page_start=1, page_end=2, phrase="河道工程", ocr_images_fn=ocr)
    assert first["page"] == 1
    found = locate_batch_page(path, page_start=1, page_end=7, phrase="河道工程",
                              snippet=pages["page_0007.png"], ocr_images_fn=ocr)
    assert found["page"] == 7 and found["candidate_pages"] == [1, 7]
    assert not found["cached"]
