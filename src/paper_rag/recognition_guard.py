"""Provenance and conflict checks shared by local and remote PDF recognition."""
from __future__ import annotations

import hashlib
import os
import re
import threading
import unicodedata
from functools import lru_cache
from pathlib import Path

from .platform_utils import check_unlinked

CHANGED = "PDF 或识别稿已变化。未覆盖文件，请刷新后重新选择。"
COMMIT = threading.Lock()


def identity(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def digest(path: Path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def version(path: Path):
    check_unlinked(path)
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return identity(st), digest(path)


@lru_cache(maxsize=256)
def _pdf_digest(path, stamp):
    return digest(path)


def legacy_key(project, rel):
    """Share the same receipt across composed and decomposed filenames."""
    name = unicodedata.normalize("NFC", project + "\0" + rel)
    return "legacy-ocr:" + hashlib.sha256(name.encode()).hexdigest()


def generated_header(head):
    return any(x.encode() in head for x in ("本地离线 OCR 派生稿", "OXR 深度解析派生稿"))


def _indexed_pdf(store, pdf):
    row = store.indexed_source(str(pdf.resolve()))
    if row is None and pdf.suffix == ".pdf":
        # On case-insensitive filesystems resolve() may preserve the requested
        # spelling rather than the one stored by the directory scan.
        upper = pdf.with_suffix(".PDF")
        if upper.is_file() and upper.samefile(pdf):
            row = store.indexed_source(str(upper.resolve()))
    return row


def matches(side: Path, pdf: Path, store=None, project="", root=None, *, remember=False):
    """A generated sidecar must match its parent. Bind unmarked legacy pairs on sync."""
    try:
        with check_unlinked(side).open("rb") as f:
            head = f.read(4096)
        m = re.search(rb"(?m)^> - PaperRAG-PDF-SHA256: ([a-f0-9]{64})\r?$", head)
        verify_pdf = _pdf_digest.__wrapped__ if os.name == "nt" else _pdf_digest
        if m:
            if not check_unlinked(pdf).is_file():
                return False
            stamp = identity(pdf.stat())
            return m[1].decode() == verify_pdf(pdf, stamp) and identity(pdf.stat()) == stamp
        if b"PaperRAG-PDF-SHA256:" in head:
            return False
        if store is None or root is None:
            return True
        rel = side.relative_to(root).as_posix()
        key = legacy_key(project, rel)
        expected = store.get_meta(key)
        if not expected and not unicodedata.is_normalized("NFC", rel):
            expected = store.get_meta("legacy-ocr:" + hashlib.sha256((project + "\0" + rel).encode()).hexdigest())
        generated = generated_header(head)
        parent_hash, _, side_hash = expected.partition(":")
        if generated and not side_hash:
            # A PDF-only receipt does not authenticate a newly substituted
            # transcript. Recover both old hashes before the sync replaces
            # either index row, even if today's files fail verification.
            indexed = store.indexed_source(str(side.resolve()))
            prior = _indexed_pdf(store, pdf)
            if not indexed or indexed["project"] != project:
                return False
            if not parent_hash:
                if not prior or prior["project"] != project:
                    return False
                parent_hash = prior["file_hash"]
            side_hash = indexed["file_hash"]
        if side_hash:
            if remember and expected != f"{parent_hash}:{side_hash}":
                store.set_meta(key, f"{parent_hash}:{side_hash}")
            if verify_pdf(side, identity(side.stat())) != side_hash:
                return False
        if not check_unlinked(pdf).is_file():
            return not parent_hash and not generated
        current = verify_pdf(pdf, identity(pdf.stat()))
        if not parent_hash:
            prior = _indexed_pdf(store, pdf)
            indexed = store.indexed_source(str(side.resolve()))
            parent_hash = prior["file_hash"] if prior and indexed else current
            if remember:
                store.set_meta(key, parent_hash)
        return current == parent_hash
    except (OSError, ValueError):
        return False


def valid_record(store, record):
    rel = record["relative_path"]
    if not rel.lower().endswith((".ocr.md", ".oxr.md")):
        return True
    side = Path(record["source_path"])
    pdf = side.with_suffix("").with_suffix(".pdf")
    if not pdf.is_file() and pdf.with_suffix(".PDF").is_file():
        pdf = pdf.with_suffix(".PDF")
    parents = side.parents
    depth = len(Path(rel).parts) - 1
    return 0 <= depth < len(parents) and matches(side, pdf, store, record["project"], parents[depth])
