"""Keep all Studio/MCP MuPDF operations on one thread per process.

Requests, background indexing and OCR use different thread pools. PyMuPDF
does not support concurrent use, even for unrelated documents. Dispatch
only the PDF work here, never network calls, recognition or embeddings.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from threading import local
from typing import Callable, ParamSpec, TypeVar

import pymupdf

P = ParamSpec("P")
T = TypeVar("T")
_state = local()


def _initialize() -> None:
    _state.on_worker = True


_worker = ThreadPoolExecutor(max_workers=1, initializer=_initialize, thread_name_prefix="paper-rag-pdf")


def run_pdf(fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs) -> T:
    if getattr(_state, "on_worker", False):
        return fn(*args, **kwargs)  # nested helpers must not wait on their own queue
    return _worker.submit(fn, *args, **kwargs).result()


def pdf_task(fn: Callable[P, T]) -> Callable[P, T]:
    @wraps(fn)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
        return run_pdf(fn, *args, **kwargs)
    return wrapped


@contextmanager
def pdf_session(path: Path, purpose: str):
    """Use a single open source across OCR batches without monopolizing the worker."""
    @pdf_task
    def start():
        doc = pymupdf.open(str(path))
        try:
            if doc.needs_pass and not doc.authenticate(""):
                raise ValueError(f"PDF 文件已加密（需要密码），无法执行{purpose}。")
            count = len(doc)
            if not count:
                raise ValueError(f"PDF 文件页数为 0，无法执行{purpose}。")
        except BaseException:
            doc.close()
            raise

        @pdf_task
        def apply(fn, *args, **kwargs):
            return fn(doc, *args, **kwargs)

        return count, apply

    pages, apply = start()
    try:
        yield pages, apply
    finally:
        apply(lambda doc: doc.close())
