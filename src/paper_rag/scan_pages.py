"""Local page evidence. OCR hints and human-checked quotations never share a table."""
from __future__ import annotations

import base64
import hashlib
import re
import secrets
import time
from pathlib import Path

import pymupdf

from paper_rag.feedback import InputProblem
from paper_rag.indexer import compute_file_sha256
from paper_rag.pdf_worker import pdf_session
from paper_rag.platform_utils import check_unlinked
from paper_rag.reading import STALE
from paper_rag.studio_db import normalize_relative_path

LIMIT = 5000
SCOPE = "kb=? AND project=? AND relative_path=?"
PASSAGE = SCOPE + " AND chunk_index=?"
CHANGED = "影印件、识别稿或核验记录已变化。请同步后重新打开原文核对。"


class PageCache:
    """One bounded locator request. Only normalize and store the requested pages."""

    def __init__(self, studio, kb, project, relative_path):
        self.db = studio
        self.scope = kb, project if kb == "primary" else "", normalize_relative_path(relative_path)
        self.epoch = studio.scan_epoch

    def load(self, pdf, first, last, dpi, backend):
        self.version = f"2:{backend}:{dpi}:{compute_file_sha256(pdf)}"
        db = self.db
        with db._lock, db._conn:
            if self.epoch != db.scan_epoch:
                return {}
            db._conn.execute(f"DELETE FROM scan_page_cache WHERE {SCOPE} AND fingerprint<>?",
                             (*self.scope, self.version))
            params = (*self.scope, first, last)
            where = SCOPE + " AND page BETWEEN ? AND ?"
            rows = db._conn.execute(f"SELECT page,body FROM scan_page_cache WHERE {where}", params).fetchall()
            if rows:
                db._conn.execute(f"UPDATE scan_page_cache SET touched=? WHERE {where}", (time.time_ns(), *params))
            return {row["page"]: row["body"] for row in rows}

    def save(self, pages):
        db = self.db
        if not pages:
            return
        with db._lock, db._conn:
            if db.scan_epoch != self.epoch:
                return
            # A newer request may have loaded a different version while OCR ran.
            if db._conn.execute(f"SELECT 1 FROM scan_page_cache WHERE {SCOPE} AND fingerprint<>?",
                                (*self.scope, self.version)).fetchone():
                return
            now = time.time_ns()
            db._conn.executemany(
                "INSERT OR REPLACE INTO scan_page_cache VALUES(?,?,?,?,?,?,?)",
                [(*self.scope, self.version, p, text, now) for p, text in pages.items() if len(text) <= 60000],
            )
            db._conn.execute(
                "DELETE FROM scan_page_cache WHERE rowid IN "
                "(SELECT rowid FROM scan_page_cache ORDER BY touched DESC LIMIT -1 OFFSET ?)", (LIMIT,)
            )

    @staticmethod
    def status(db, clear=False):
        with db._lock, db._conn:
            if clear:
                db.scan_epoch += 1
                db._conn.execute("DELETE FROM scan_page_cache")
            pages, size = db._conn.execute(
                "SELECT count(*), coalesce(sum(length(CAST(body AS BLOB))),0) FROM scan_page_cache"
            ).fetchone()
            count = db._conn.execute("SELECT count(*) FROM scan_citations").fetchone()[0]
            return {"pages": pages, "text_bytes": size, "limit": LIMIT, "citations": count}


def _source(engine, kb, project, rel, doc_id, chunk):
    if kb == "theory" and not project:
        root = engine.config.theory_dir
    elif kb == "primary" and project:
        root = engine.config.resolve_primary_projects().get(project)
    else:
        raise InputProblem(STALE)
    if not root or not rel.lower().endswith((".ocr.md", ".oxr.md")) or any(
        part.startswith(".") for part in Path(rel).parts
    ):
        raise InputProblem(STALE)
    root = root.resolve()
    text = check_unlinked(root / rel, root)
    pdf = check_unlinked(text.with_suffix("").with_suffix(".pdf"), root)
    if not pdf.is_file() or not text.is_file():
        raise InputProblem(CHANGED)
    store = engine.get_store(kb)
    rec = store.indexed_source(str(text))
    book = store.indexed_source(str(pdf))
    if not rec or rec["doc_id"] != doc_id or rec["project"] != project or not book or book["project"] != project:
        raise InputProblem(STALE)
    if not re.search(r"\bPDF p\.\d+", chunk["location"]):
        raise InputProblem(STALE)
    for path, record in ((text, rec), (pdf, book)):
        if compute_file_sha256(path) != record["file_hash"]:
            raise InputProblem(CHANGED)
    # A rename can change database IDs. Match both files and this precise text span.
    raw = "\0".join([rec["file_hash"], book["file_hash"], chunk["location"], chunk["content"]])
    return pdf, hashlib.sha256(raw.encode()).hexdigest()


def _read(db, scope, revision, text, *, positions=False):
    with db._lock:
        rows = db._conn.execute(
            f"SELECT * FROM scan_citations WHERE {PASSAGE} AND revision=? ORDER BY start",
            (*scope, revision),
        ).fetchall()
    result = []
    for row in rows:
        page, printed = row["page"], row["printed"]
        label = (f"原书第 {printed} 页 · " if printed else "") + f"PDF 第 {page} 页 · 人工已核实"
        result.append(
            dict(
                quote=text[row["start"] : row["stop"]],
                page=page,
                printed=printed,
                label=label,
                token=row["token"],
                **({"start": row["start"], "end": row["stop"]} if positions else {}),
            )
        )
    return result


def verified(engine, kb, project, rel, doc_id, chunk, *, positions=False):
    """Only attach labels to their checked words, never to an entire spanning chunk."""
    if not rel.lower().endswith((".ocr.md", ".oxr.md")):
        return []
    db = engine.studio_store
    scope = kb, project, normalize_relative_path(rel), chunk["chunk_index"]
    with db._lock:
        if not db._conn.execute(f"SELECT 1 FROM scan_citations WHERE {PASSAGE}", scope).fetchone():
            return []
    try:
        _, version = _source(engine, *scope[:3], doc_id, chunk)
    except (ValueError, OSError):
        return []
    return _read(db, scope, version, chunk["content"], positions=positions)


def hit_citations(engine, hit):
    return verified(engine, hit.kb, hit.project, hit.relative_path, hit.doc_id, vars(hit))


def _thumbnail(document, page):
    source = document[page - 1]
    scale = 1800 / max(source.rect.width, source.rect.height)
    image = source.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False, annots=False)
    return base64.b64encode(image.tobytes("png")).decode("ascii")


def citation(engine, body):
    """Load, explicitly approve, revise, revoke or copy a single exact quotation."""
    engine.reload_config_if_changed()
    db = engine.studio_store
    epoch = db.scan_epoch
    kb, project = body.get("kb"), body.get("project") or ""
    if kb not in ("theory", "primary") or not isinstance(project, str):
        raise InputProblem(STALE)
    rel = body.get("rel_path")
    if not isinstance(rel, str) or rel != normalize_relative_path(rel) or Path(rel).is_absolute():
        raise InputProblem(STALE)
    doc_id, idx, chunk_id = (body.get(k) for k in ("doc_id", "chunk_index", "chunk_id"))
    if any(type(v) is not int or v < 0 or v >= 2**63 for v in (doc_id, idx, chunk_id)):
        raise InputProblem(STALE)
    ctx = engine.get_store(kb).get_chunk_context(doc_id, idx, 0)
    if not ctx or not ctx["chunks"] or ctx["project"] != project or ctx["relative_path"] != rel:
        raise InputProblem(STALE)
    ch = ctx["chunks"][0]
    if ch["chunk_id"] != chunk_id or not ch["page_start"] or not ch["page_end"]:
        raise InputProblem(STALE)
    pdf, version = _source(engine, kb, project, rel, doc_id, ch)
    scope = kb, project, rel, idx
    text = ch["content"]
    action = body.get("action")
    if action == "get":
        return dict(revision=version, text=text, citations=_read(db, scope, version, text),
                    first=ch["page_start"], last=ch["page_end"])
    if body.get("revision") != version or action not in ("confirm", "revoke", "copy", "preview"):
        raise InputProblem(CHANGED)
    if action in ("confirm", "revoke") and body.get("confirmed") is not True:
        raise InputProblem("请先对照影印页，确认要保存或撤销的出处。")
    token = body.get("token")
    if action in ("confirm", "preview"):
        quote = body.get("quote")
        if not isinstance(quote, str) or not quote.strip() or quote not in text:
            raise InputProblem("请从命中原文中摘取连续文字，保留原有标点。")
        start = text.index(quote)
        if text.find(quote, start + 1) >= 0:
            raise InputProblem("这段文字出现了多次，请多选几个字以区分出处。")
        stop = start + len(quote)
        page, printed = body.get("page"), body.get("printed", "")
        if type(page) is not int or not ch["page_start"] <= page <= ch["page_end"]:
            raise InputProblem("请填写当前批次范围内的 PDF 页码。")
        if not isinstance(printed, str) or not re.fullmatch(r"[0-9A-Za-z一二三四五六七八九十百千〇零两上下中卷附甲乙丙丁-]{0,16}", printed):
            raise InputProblem("原书页码请填写影印件上标注的数字或编号，无法确认时留空。")
        with pdf_session(pdf, "核对出处") as (count, render):
            if page > count:
                raise InputProblem("这个页码超出了 PDF 的实际页数，请重新核对。")
            if action == "preview":
                return dict(image=render(_thumbnail, page))
    with db._lock, db._conn:
        if db.scan_epoch != epoch:
            raise InputProblem(CHANGED)
        if action == "copy" or action == "revoke" or token:
            saved = next((item for item in _read(db, scope, version, text) if item["token"] == token), None)
            if not saved:
                raise InputProblem(CHANGED)
            if action == "copy":
                return dict(citation=saved, source=pdf.name)
            db._conn.execute(f"DELETE FROM scan_citations WHERE {PASSAGE} AND revision=? AND token=?",
                             (*scope, version, token))
        if action == "confirm":
            if db._conn.execute(
                f"SELECT 1 FROM scan_citations WHERE {PASSAGE} AND revision=? AND start=? AND stop=?",
                (*scope, version, start, stop),
            ).fetchone():
                raise InputProblem("这条引文已有出处，请使用「修改」核对页码。")
            db._conn.execute("INSERT INTO scan_citations VALUES(?,?,?,?,?,?,?,?,?,?)",
                             (*scope, version, start, stop, page, printed, secrets.token_hex(12)))
        return dict(citations=_read(db, scope, version, text))
