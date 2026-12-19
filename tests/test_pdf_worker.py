"""Native PDF code must be serialized across otherwise independent Studio jobs."""
from concurrent.futures import ThreadPoolExecutor
import threading

import pymupdf
import pytest

from paper_rag.config import OxrConfig
from paper_rag.local_ocr import parse_pdf_with_local_ocr
from paper_rag.oxr_client import parse_pdf_with_oxr
from paper_rag.parsers import extract_file_front_metadata, get_pdf_page_count, iter_pdf_page_batches
from paper_rag.pdf_tools import inspect_pdf_toc, printed_start_hint, slice_pdf_pages
from paper_rag.pdf_worker import run_pdf
from paper_rag.reading import _page_bodies


@pytest.fixture
def sample(tmp_path):
    path = tmp_path / "sample.pdf"
    with pymupdf.open() as doc:
        for index in range(3):
            doc.new_page(width=200, height=200).insert_text((20, 40), f"Page {index + 1}")
        doc.save(path)
    return path


def test_pdf_operations_share_one_worker(sample, monkeypatch):
    expected = run_pdf(threading.get_ident)
    seen = set()
    original_open = pymupdf.open

    def checked_open(*args, **kwargs):
        seen.add(threading.get_ident())
        return original_open(*args, **kwargs)

    monkeypatch.setattr(pymupdf, "open", checked_open)
    barrier = threading.Barrier(6, timeout=10)

    def read(index):
        barrier.wait()
        assert get_pdf_page_count(sample) == 3
        assert inspect_pdf_toc(sample)["page_count"] == 3
        assert _page_bodies(sample, 2, 2)[0].strip() == "Page 2"
        assert extract_file_front_metadata(sample)["author"] == ""
        output = sample.with_name(f"slice-{index}.pdf")
        slice_pdf_pages(sample, output, page_start=2, page_end=3, printed_page_start=4)
        assert printed_start_hint(output) == 4
        batches = iter_pdf_page_batches(sample, batch_pages=1)
        assert next(batches).page_start == 1
        if index % 2:
            assert [batch.page_end for batch in batches] == [2, 3]
        batches.close()

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(read, range(6)))
    assert seen == {expected}
    assert run_pdf(get_pdf_page_count, sample) == 3  # nested submission
    with pytest.raises(pymupdf.FileNotFoundError):
        get_pdf_page_count(sample.with_name("missing.pdf"))
    assert get_pdf_page_count(sample) == 3


@pytest.mark.parametrize("remote", [False, True])
def test_recognition_wait_does_not_block_another_pdf(sample, remote):
    started, proceed = threading.Event(), threading.Event()
    other = sample.with_name("other.pdf")
    other.write_bytes(sample.read_bytes())

    def recognize(images=None, **kwargs):
        started.set()
        assert proceed.wait(10)
        if remote:
            assert kwargs["pdf_bytes"].startswith(b"%PDF")
            return {"markdown": "test"}
        return ["test" for _ in images]

    with ThreadPoolExecutor(max_workers=2) as pool:
        if remote:
            job = pool.submit(parse_pdf_with_oxr, sample, OxrConfig(), transport_fn=recognize)
        else:
            job = pool.submit(parse_pdf_with_local_ocr, sample, cache_dir=sample.parent,
                              ocr_images_fn=recognize, batch_pages=1)
        try:
            assert started.wait(5)
            assert pool.submit(get_pdf_page_count, other).result(timeout=3) == 3
        finally:
            proceed.set()
        assert job.result(timeout=10).total_pages == 3
