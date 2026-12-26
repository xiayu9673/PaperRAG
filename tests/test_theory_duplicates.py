"""Keep different editions and scoped references while removing duplicate article hits."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from starlette.testclient import TestClient

from paper_rag.store import KnowledgeBaseStore
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import _make_text_pdf, _write_test_config
from tests.test_review_pipeline import make_engine


@pytest.fixture
def library(tmp_path):
    with closing(make_engine(_write_test_config(tmp_path))) as engine:
        yield engine


PAGES = ["Regional integration and canal management. " * 4, "Second page with field evidence. " * 4]


def test_reupload_same_pdf_scoped_and_concurrent(library, tmp_path):
    src = tmp_path / "original.pdf"
    _make_text_pdf(src, PAGES)
    data = src.read_bytes()
    with TestClient(create_app(engine=library)) as client:
        def submit(n, *, folder="articles", content=data, sync=False):
            response = client.post("/api/file/upload",
                data={"kb":"theory", "sub_kb":folder, "auto_sync":str(sync).lower()},
                files={"files":(f"record-{n}.pdf", content, "application/pdf")})
            assert response.is_success, response.text[:140]
            return response.json()

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(submit, range(6)))
        saved = [path for r in results for path in r["saved"]]
        assert len(saved) == 1
        assert [path for r in results for path in r["skipped_duplicates"]] == saved * 5
        assert submit(9, sync=True)["sync_report"]["saved_searchable_count"] == 1
        assert len(library.theory_store.get_indexed_documents()) == 1
        assert submit(9, folder="examples")["saved"] == ["examples/record-9.pdf"]
        _make_text_pdf(tmp_path / "revised.pdf", PAGES + ["This is another edition."])
        changed = submit(9, folder="examples", content=(tmp_path / "revised.pdf").read_bytes())
        assert changed["saved"] == ["examples/record-9_1.pdf"]
        assert src.read_bytes() == data


@pytest.mark.parametrize("mode", ["keyword", "semantic", "hybrid"])
def test_duplicate_search_respects_scope_tags_and_refresh(library, mode):
    root = library.config.theory_dir
    for name in ("examples", "research"):
        (root / name).mkdir()
    short = root / "examples" / "example.pdf"
    long = root / "research" / "descriptive-name.pdf"
    _make_text_pdf(short, PAGES, title="Example")
    _make_text_pdf(long, PAGES, title="Regional integration and canals")
    assert short.read_bytes() != long.read_bytes()
    library.studio_store.upsert_annotation(kb="theory", relative_path="examples/example.pdf", tags=["example-tag"])
    assert not library.sync_theory().errors
    with closing(KnowledgeBaseStore(library.config.theory_db_path, "theory")) as other:
        def run(**kw):
            return other.search("canal", mode=mode, embedder=library.embedder, top_k=30, **kw)
        unfiltered = run()
        assert unfiltered and len({r.relative_path for r in unfiltered}) == 1
        assert len({r.chunk_index for r in unfiltered}) == len(unfiltered)
        assert {r.topic for r in run(topic="examples")} == {"examples"}
        assert {r.topic for r in run(sub_kb="research")} == {"research"}
        assert {r.topic for r in run(doc_filter="example")} == {"examples"}
        assert {r.topic for r in library.search_theory("canal", tag="example-tag", mode=mode, rerank=False)} == {"examples"}
        assert len({r.doc_id for r in run(exact_phrase="canal")}) == 1
        assert len({r.doc_id for r in library.search_theory("canal", mode=mode, rerank=True)}) == 1
        assert len(library.theory_store.get_indexed_documents()) == 2
        # The cover and filename match, but the next page has changed.
        long.unlink()
        _make_text_pdf(long, [PAGES[0], "New results for river restoration. " * 4])
        assert not library.sync_theory().errors
        assert len({r.doc_id for r in run()}) == 2
        long.unlink()
        assert not library.sync_theory().errors
        assert {r.topic for r in run()} == {"examples"}


def test_identical_primary_files_stay_independent(library, tmp_path):
    pdf = tmp_path / "target.pdf"
    _make_text_pdf(pdf, PAGES)
    with TestClient(create_app(engine=library)) as client:
        for project in ("A", "B"):
            (library.config.primary_dir / project).mkdir()
            for n in range(2):
                response = client.post("/api/file/upload", data={"kb":"primary", "project":project},
                                       files={"files":(f"visit{n}.pdf", pdf.read_bytes(), "application/pdf")})
                assert response.is_success and response.json()["saved"] == [f"visit{n}.pdf"]
        assert not library.sync_primary().errors
        hits = library.search_primary("canal", mode="keyword", rerank=False, top_k=25)
        assert len({(h.project, h.relative_path) for h in hits}) == 4
