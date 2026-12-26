"""Page-only local OCR. Reading, recognition and human confirmation are separate operations."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import secrets
import tempfile
import threading
import time
import unicodedata

import numpy as np
import pymupdf

from paper_rag.chunker import chunk_primary_document
from paper_rag.feedback import InputProblem
from paper_rag.local_ocr import _run_local_ocr_dispatch, is_local_ocr_available
from paper_rag.parsers import ParsedBlock, ParsedDocument, _DERIVED_PAGE, _pdf_reading_order, is_scan_page
from paper_rag.pdf_worker import pdf_session, pdf_task
from paper_rag.platform_utils import check_unlinked

STALE = "文件、目录或核对记录已变化。请同步资料后重新打开按页补扫。"
SECTION = "按页补扫"
MAX_TEXT = 30000


def record(raw, digest):
    saved = json.loads(raw) if raw else {}
    return saved if saved.get("hash") == digest else {}


def pending_warnings(warnings, state, total):
    remaining = len(state["pages"]) - len(state["ignored"]) - len(state["texts"])
    result = [s for s in warnings if "疑似扫描图片无文字层" not in s and "自动本地 OCR" not in s
              and "未能提取到可检索文本" not in s]
    if remaining:
        result.append(f"检测到 {remaining}/{total} 页疑似扫描图片无文字层，请按页核对。")
    return result


def make_chunks(engine, kb, path, texts):
    # Preserve reviewed punctuation and line breaks in both libraries. Never join two pages.
    cfg = engine.config.theory_chunking if kb == "theory" else engine.config.primary_chunking
    chunks = []
    for number in sorted(texts, key=int):
        page = int(number)
        block = ParsedBlock(text=texts[number], section=SECTION, page_start=page, page_end=page)
        doc = ParsedDocument(source_path=path, title=path.stem, blocks=[block])
        parts = chunk_primary_document(doc, chunk_size=cfg.chunk_size, chunk_overlap=cfg.chunk_overlap)
        if not parts:
            raise InputProblem(f"第 {page} 页没有可检索的内容。请检查后重试。")
        for part in parts:
            part.section = SECTION
            part.location = f"p.{page} · {SECTION}"
            part.chunk_index = len(chunks)
            chunks.append(part)
    if not chunks:
        return [], np.empty((0, 0), dtype=np.float32)
    vectors = engine.embedder.embed_documents([c.content for c in chunks])
    return chunks, np.asarray(vectors, dtype=np.float32)


def restore(engine, kb, project, rel, path, digest, total, warnings, chunks, vectors):
    """Recreate only hash-matched supplements after a move, force sync or lightweight restore."""
    state = record(engine.studio_store.page_ocr_record(kb, project, rel), digest)
    if not state:
        return warnings, vectors, False
    extra, embedded = make_chunks(engine, kb, path, state["texts"])
    if extra:
        vectors = np.vstack([vectors, embedded]) if chunks else embedded
        for chunk in extra:
            chunk.chunk_index = len(chunks)
            chunks.append(chunk)
    return pending_warnings(warnings, state, total), vectors, True


def file_hash(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def stamp(path):
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def inspect(path):
    def scan(doc, start):
        found = {}
        for i in range(start, min(len(doc), start + 10)):
            page = doc[i]
            text = _pdf_reading_order(page)
            if is_scan_page(page, text):
                found[i + 1] = text
        return found

    candidates = {}
    with pdf_session(path, "检查疑似扫描页") as (total, apply):
        for start in range(0, total, 10):
            candidates.update(apply(scan, start))
    return candidates


@pdf_task
def render(path, number, size):
    with pymupdf.open(path) as doc:
        if doc.needs_pass and not doc.authenticate(""):
            raise InputProblem("这份 PDF 需要密码。请先核对原件。")
        page = doc[number - 1]
        scale = min(size / max(page.rect.width, page.rect.height, 1), 4)
        return page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).tobytes("png")


def new_lines(text, existing):
    def normalize(s):
        return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s)).casefold()

    known = {normalize(s) for s in existing.splitlines()}
    return "\n".join(line for line in text.splitlines() if not line.strip() or normalize(line) not in known).strip()


def companion_stamps(path):
    return tuple(stamp(check_unlinked(p)) if p.exists() else None
                 for p in (path.with_suffix(".ocr.md"), path.with_suffix(".oxr.md")))


def existing_pages(path, candidates):
    # Never attribute a batch-wide passage to a specific page.
    pages, current = {}, None
    with path.open("r", encoding="utf-8-sig", errors="replace") as f:
        for line in f:
            marker = _DERIVED_PAGE.fullmatch(line.strip())
            if marker:
                first, last = marker.group(3, 4)
                current = int(first) if not last or first == last else None
            elif current in candidates and line.strip() and not line.lstrip().startswith("<!--"):
                pages.setdefault(current, []).append(line.strip())
    return {page: "\n".join(lines) for page, lines in pages.items()}


class PageReview:
    """A short-lived selection is bound to one library, project, PDF revision and set of pages."""

    def __init__(self, override=None):
        self.override = override
        self.sessions = {}
        self.lock = threading.RLock()
        self.recognizing = threading.Lock()

    def open(self, engine, kb, project, root, rel, read_only):
        from paper_rag.indexer import find_valid_derived_text

        path = check_unlinked(root / rel, root)
        if (not path.is_file() or path.suffix.lower() != ".pdf" or any(p.startswith(".") for p in Path(rel).parts)):
            raise InputProblem("请选择当前资料库内的 PDF 原件。")
        doc = engine.get_store(kb).indexed_source(str(path.resolve()))
        if not doc or doc["project"] != project or doc["relative_path"] != rel:
            raise InputProblem("请先同步这份 PDF，再打开按页补扫。")
        snapshot = stamp(path)
        if file_hash(path) != doc["file_hash"]:
            raise InputProblem(STALE)
        raw = engine.studio_store.page_ocr_record(kb, project, rel)
        saved = record(raw, doc["file_hash"])
        candidates = inspect(path)
        if snapshot != stamp(path):
            raise InputProblem(STALE)
        ignored = set(saved.get("ignored", []))
        texts = saved.get("texts", {})
        companions = companion_stamps(path)
        derived = find_valid_derived_text(path, root)
        whole = bool(derived)
        prior = existing_pages(check_unlinked(root / derived, root), candidates) if derived else {}
        if companions != companion_stamps(path):
            raise InputProblem(STALE)
        token = secrets.token_urlsafe(24)
        now = time.monotonic()
        with self.lock:
            self.sessions = {k: s for k, s in self.sessions.items() if s["until"] > now}
            while len(self.sessions) >= 24:
                self.sessions.pop(next(iter(self.sessions)))
            self.sessions[token] = dict(
                until=now + 3600, path=path, stamp=snapshot, raw=raw, doc=doc, candidates=candidates,
                kb=kb, project=project, rel=rel, root=root, engine=engine, tried=set(), read_only=read_only,
                companions=companions, prior=prior,
            )
        return dict(token=token, read_only=read_only, whole=whole, total=doc["page_count"],
                    available=bool(self.override or is_local_ocr_available()),
                    pages=[dict(page=n, existing=existing, prior=prior.get(n, ""), ignored=n in ignored, text=texts.get(str(n), ""))
                           for n, existing in candidates.items()])

    def run(self, engine, body, resolve):
        token, action = body.get("token"), body.get("action")
        with self.lock:
            s = self.sessions.get(token) if isinstance(token, str) else None
            if action == "close" and s and s["engine"] is engine:
                self.sessions.pop(token, None)
                return {"ok": True}
        if not s or s["engine"] is not engine or s["until"] <= time.monotonic():
            raise InputProblem("本次页面预览已过期，请重新打开按页补扫。")
        kb, project, rel, path = s["kb"], s["project"], s["rel"], s["path"]
        doc, candidates, before = s["doc"], s["candidates"], s["raw"]

        def verify(full=False):
            root, ro = resolve(engine, kb, project)
            if root != s["root"] or ro != s["read_only"] or stamp(check_unlinked(path, root)) != s["stamp"]:
                raise InputProblem(STALE)
            if companion_stamps(path) != s["companions"]:
                raise InputProblem(STALE)
            if full and file_hash(path) != doc["file_hash"]:
                raise InputProblem(STALE)

        verify()
        if action in ("image", "ocr"):
            page = body.get("page")
            if type(page) is not int or page not in candidates:
                raise InputProblem("请选择预览中的疑似扫描页。")
            if action == "image":
                png = render(path, page, 1500 if body.get("large") is True else 380)
                verify()
                return png
        if s["read_only"]:
            raise PermissionError("外部只读项目只支持预览。")
        old = record(before, doc["file_hash"])
        ignored, texts = set(old.get("ignored", [])), dict(old.get("texts", {}))
        pending = set(candidates) - ignored - set(map(int, texts))
        if action == "ocr":
            if page not in pending:
                raise InputProblem("这页已处理。请刷新后重新核对。")
            with self.recognizing, tempfile.TemporaryDirectory(prefix="studio-page-ocr-") as tmp:
                verify()
                image = Path(tmp) / "page.png"
                image.write_bytes(render(path, page, 3200))
                result = (self.override([image]) if self.override else
                          _run_local_ocr_dispatch([image], engine.config.model_cache_dir)[0])
                verify()
            if not result or not result[0].strip():
                raise InputProblem("没有识别到文字。可重试，或核对后标记为无需识别。")
            text = new_lines(result[0], candidates[page])
            if not text:
                raise InputProblem("只识别到已有文字。请核对是否需要识别。")
            with self.lock:
                s["tried"].add(page)
            return {"text": text}
        numbers = body.get("pages")
        if (action not in ("save", "ignore", "restore") or body.get("confirmed") is not True
                or not isinstance(numbers, list) or not numbers or any(type(p) is not int for p in numbers)
                or len(set(numbers)) != len(numbers) or not set(numbers) <= (ignored if action == "restore" else pending)):
            raise InputProblem("页面选择已变化，请重新核对后再确认。")
        additions = {}
        if action == "save":
            supplied = body.get("texts")
            if (not isinstance(supplied, dict) or set(supplied) != set(map(str, numbers))
                    or not set(numbers) <= s["tried"]):
                raise InputProblem("请先识别并核对所选页面。")
            for page in numbers:
                text = supplied[str(page)]
                if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT or "\x00" in text:
                    raise InputProblem(f"请核对第 {page} 页文字，每页最多 3 万字。")
                text = new_lines(text, candidates[page] + "\n" + s["prior"].get(page, ""))
                if not text:
                    raise InputProblem(f"第 {page} 页内容已存在。请只保留需要补充的文字，或取消勾选此页。")
                additions[str(page)] = text
            texts.update(additions)
        elif action == "ignore":
            ignored.update(numbers)
        else:
            ignored.difference_update(numbers)
        state = dict(hash=doc["file_hash"], pages=sorted(candidates), ignored=sorted(ignored), texts=texts)
        after = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
        if len(after.encode()) > 8_000_000:
            raise InputProblem("这份资料的补扫文字已超过保存范围，请改用整本识别。")
        warnings = pending_warnings(json.loads(doc["warnings_json"]), state, doc["page_count"])
        with (engine._theory_sync_lock if kb == "theory" else engine._primary_sync_lock):
            verify(True)
            store = engine.get_store(kb)
            chunks, vectors = make_chunks(engine, kb, path, additions)
            if chunks:
                store.ensure_embedding_model(engine.embedder.model_name, vectors.shape[1])
            verify()
            try:
                store.append_pdf_pages(engine.studio_store, doc, before, after, warnings, chunks, vectors, verify)
            except ValueError as exc:
                raise InputProblem("资料或索引已变化，未保存本次操作。请同步后重新核对。") from exc
            with self.lock:
                s["tried"].difference_update(numbers)
                s.update(raw=after, doc=dict(doc, chunk_count=doc["chunk_count"] + len(chunks),
                                             warnings_json=json.dumps(warnings)))
        return {"ok": True, "remaining": len(pending) - len(numbers) if action != "restore"
                else len(pending) + len(numbers), "indexed": len(chunks), "saved": additions}
