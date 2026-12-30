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

import numpy as np
import pymupdf

from paper_rag.ocr_geometry import clean_ocr_text
from paper_rag.scan_proof import geometry, page_mapping, regions_for
from paper_rag.chunker import chunk_primary_document
from paper_rag.feedback import InputProblem, OperationProblem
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


def warned_pages(warnings, total):
    """Use the largest valid count, never sum repeated warnings for one PDF."""
    counts = []
    for warning in warnings:
        match = re.search(r"(\d{1,7})/(\d{1,7}) 页疑似扫描图片", warning)
        if match and int(match[2]) == total and int(match[1]) <= total:
            counts.append(int(match[1]))
    return max(counts, default=None)


def review_summary(state, warning_count, page_count):
    """Stored warnings count unresolved pages, including unconfirmed drafts."""
    done, ignored = len(state["texts"]), len(state["ignored"])
    total = min(page_count, max(len(state["pages"]), done + ignored + (warning_count or 0)))
    result = dict(done=done, ignored=ignored, total=total)
    if state.get("drafts"):
        result["drafts"] = len(state["drafts"])
    return result


def pending_warnings(warnings, state, total):
    # Reindexing can reveal additional image pages previously masked by dense
    # watermarks. Keep prior manual decisions and count only the unseen pages.
    count = max(len(state["pages"]), warned_pages(warnings, total) or 0)
    remaining = count - len(state["ignored"]) - len(state["texts"])
    result = [s for s in warnings if "疑似扫描图片无文字层" not in s and "自动本地 OCR" not in s
              and "未能提取到可检索文本" not in s]
    if remaining:
        result.append(f"检测到 {remaining}/{total} 页疑似扫描图片无文字层，请按页核对。")
    return result


def make_chunks(engine, kb, path, texts, progress=None):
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
    passages = [c.content for c in chunks]
    if progress and hasattr(engine.embedder, "embed_page_edits"):
        vectors = engine.embedder.embed_page_edits(passages, progress)
    elif hasattr(engine.embedder, "embed_index"):
        vectors = engine.embedder.embed_index(passages)
    else:
        vectors = engine.embedder.embed_documents(passages)
    return chunks, np.asarray(vectors, dtype=np.float32)


def restore(engine, kb, project, rel, path, digest, total, warnings, chunks, vectors):
    """Recreate only hash-matched supplements after a move, force sync or lightweight restore."""
    raw = engine.studio_store.page_ocr_record(kb, project, rel)
    guard = (raw, len(chunks))
    state = record(raw, digest)
    if not state:
        return warnings, vectors, False, guard
    extra, embedded = make_chunks(engine, kb, path, state["texts"])
    if extra:
        vectors = np.vstack([vectors, embedded]) if chunks else embedded
        for chunk in extra:
            chunk.chunk_index = len(chunks)
            chunks.append(chunk)
    return pending_warnings(warnings, state, total), vectors, True, guard


def write_index(engine, kb, values, guard):
    """A concurrent save must survive even the last instant of a full reindex."""
    from paper_rag.store import PageRecordChanged

    store = engine.get_store(kb)
    if guard is None:
        return store.upsert_document(**values)
    path = Path(values["source_path"])
    for attempt in range(3):
        raw, native = guard
        try:
            return store.upsert_document(**values, page_guard=(engine.studio_store, raw))
        except PageRecordChanged:
            if attempt == 2:
                raise InputProblem("补扫记录持续变化，已保留当前索引。请稍后同步。") from None
            # Only recompute supplements, never the expensive native PDF.
            del values["chunks"][native:]
            warnings, vectors, _, guard = restore(
                engine, kb, values["project"], values["relative_path"], path,
                values["file_hash"], values["page_count"], values["warnings"],
                values["chunks"], values["embeddings"][:native],
            )
            if file_hash(check_unlinked(path)) != values["file_hash"]:
                raise InputProblem(STALE)
            values.update(warnings=warnings, embeddings=vectors)


def file_hash(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def stamp(path):
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def inspect_pages(path, progress=None):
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
            if progress:
                progress(dict(substage="inspecting", page_count=total, checked=min(start + 10, total)))
    return total, candidates


def persist(engine, kb, doc, before, state, additions, verify, progress=None):
    """Prepare outside locks. Revalidate the file and page decisions inside the transaction."""
    after = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
    if len(after.encode()) > 8_000_000:
        raise InputProblem("这份资料的补扫文字已超过保存范围，请改用整本识别。")
    verify()
    store = engine.get_store(kb)
    if progress and additions:
        progress("embedding", "正在生成补扫页的检索向量")
    chunks, vectors = make_chunks(engine, kb, Path(doc["source_path"]), additions, progress)
    if chunks:
        store.ensure_embedding_model(engine.embedder.model_name, vectors.shape[1])
    verify()
    if progress:
        progress("writing", "正在核对原件并写入补扫记录")
    try:
        store.append_pdf_pages(
            engine.studio_store, doc, before, after,
            lambda warnings: pending_warnings(warnings, state, doc["page_count"]),
            chunks, vectors, verify,
        )
    except InputProblem:
        raise
    except ValueError as exc:
        raise InputProblem("资料或核对记录已变化，未保存本次操作。请保留修改并重新打开核对。") from exc
    return after, len(chunks)


@pdf_task
def render(path, number, size):
    with pymupdf.open(path) as doc:
        if doc.needs_pass and not doc.authenticate(""):
            raise InputProblem("这份 PDF 需要密码。请先核对原件。")
        page = doc[number - 1]
        scale = min(size / max(page.rect.width, page.rect.height, 1), 4)
        return page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False, annots=False).tobytes("png")


def companion_stamps(path):
    return tuple(stamp(check_unlinked(p)) if p.exists() else None
                 for p in (path.with_suffix(".ocr.md"), path.with_suffix(".oxr.md")))


def draft_batch(engine, kb, project, root, rel, digest, validate, progress, override,
                batch_pages, dpi, fallback=None):
    """Return None only for a wholly scanned PDF with no page decisions.

    Mixed PDFs keep their native index. Machine drafts are never passages.
    Some adapters give us text without coordinates. Identical lines may belong
    to different cells, so keep them for comparison in the page review UI.
    """
    path = check_unlinked(root / rel, root)
    identity, companions = stamp(path), companion_stamps(path)
    before = engine.studio_store.page_ocr_record(kb, project, rel)
    saved = record(before, digest)

    def verify():
        if stamp(check_unlinked(path, root)) != identity or companion_stamps(path) != companions:
            raise InputProblem(STALE)

    total, candidates = inspect_pages(path, progress)
    verify()
    validate()
    if len(candidates) == total and not saved:
        return None
    drafts = dict(saved.get("drafts", {}))
    maps = dict(saved.get("regions", {}))
    ignored = list(saved.get("ignored", []))
    cloud_drafts = set(saved.get("oxr_drafts", []))
    texts = saved.get("texts", {})
    todo = sorted(set(candidates) - set(ignored) - set(map(int, texts)) - set(map(int, drafts)))
    if not todo:
        return {"status": "skipped"}
    doc = engine.get_store(kb).indexed_source(str(path.resolve()))
    if (not doc or doc["file_hash"] != digest or doc["relative_path"] != rel
            or doc["project"] != project or doc["page_count"] != total):
        raise InputProblem("请先同步这份混合 PDF，再补扫缺字页。")

    def render_selected(pdf, pages, folder):
        images = []
        for number in pages:
            image = folder / f"page_{number:04d}.png"
            page = pdf[number - 1]
            scale = min(dpi / 72, 4000 / max(page.rect.width, page.rect.height, 1))
            page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False, annots=False).save(str(image))
            images.append(image)
        return images

    added = 0
    for start in range(0, len(todo), batch_pages):
        pages = todo[start:start + batch_pages]
        verify()
        progress(dict(substage="supplement", checked=start, page_count=len(todo), page_start=pages[0]))
        with tempfile.TemporaryDirectory(prefix="studio-scan-") as folder:
            with pdf_session(path, "批量按页补扫") as (_, apply):
                images = apply(render_selected, pages, Path(folder))
            verify()
            results = (override(images) if override else
                       _run_local_ocr_dispatch(images, engine.config.model_cache_dir)[0])
            verify()
            if len(results) != len(pages):
                raise InputProblem("识别结果页数不符，未保存本次草稿。")
            for number, result in zip(pages, results, strict=True):
                text = clean_ocr_text(result)
                if text and len(text) <= MAX_TEXT and "\x00" not in text:
                    drafts[str(number)] = text
                    if mapping := geometry(text):
                        maps[str(number)] = page_mapping(mapping, digest, number)
                    added += 1
    confirmed_empty = 0
    issue = ""
    if fallback:
        missing = [n for n in todo if str(n) not in drafts]
        for i, number in enumerate(missing):
            progress(dict(substage="cloud_page", page_start=number, checked=i, page_count=len(missing)))
            validate()
            try:
                result = fallback(path, number, verify)
            except OperationProblem as exc:
                issue = str(exc)
                break
            verify()
            text = result.strip()
            if text:
                drafts[str(number)] = text
                cloud_drafts.add(number)
                added += 1
            else:
                ignored.append(number)
                confirmed_empty += 1
    if not added and not confirmed_empty:
        if issue:
            raise OperationProblem(issue)
        raise InputProblem("未读到可补充的文字，请在「按页补扫」中核对原图。")
    state = dict(hash=digest, pages=sorted(candidates), ignored=sorted(ignored), texts=texts, drafts=drafts)
    if maps:
        state["regions"] = maps
    if cloud_drafts:
        state["oxr_drafts"] = sorted(cloud_drafts)
    progress(dict(substage="drafts", checked=added, page_count=len(todo)))
    validate()
    persist(engine, kb, doc, before, state, {}, verify)
    return {"status": "drafted" if added else "ignored", "draft_pages": added,
            "ignored_pages": confirmed_empty, "missing_pages": len(todo) - added - confirmed_empty,
            "issue": issue}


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
        _, candidates = inspect_pages(path)
        if snapshot != stamp(path):
            raise InputProblem(STALE)
        ignored = set(saved.get("ignored", []))
        texts = saved.get("texts", {})
        drafts = saved.get("drafts", {})
        companions = companion_stamps(path)
        derived = find_valid_derived_text(path, root, engine.get_store(kb), project)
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
                kb=kb, project=project, rel=rel, root=root, engine=engine, tried=set(map(int, drafts)), read_only=read_only,
                companions=companions, maps=dict(saved.get("regions", {})),
            )
        return dict(token=token, read_only=read_only, whole=whole, total=doc["page_count"],
                    available=bool(self.override or is_local_ocr_available()),
                    pages=[dict(page=n, existing=existing, prior=prior.get(n, ""), ignored=n in ignored,
                                text=texts.get(str(n), ""), draft=drafts.get(str(n)),
                                regions=regions_for(texts.get(str(n)) or drafts.get(str(n)) or "",
                                                    saved.get("regions", {}).get(str(n)),page=n,pdf=doc["file_hash"]),
                                cloud_draft=n in saved.get("oxr_drafts", []))
                           for n, existing in candidates.items()])

    def run(self, engine, body, resolve, progress=None):
        token, action = body.get("token"), body.get("action")
        with self.lock:
            s = self.sessions.get(token) if isinstance(token, str) else None
            if action == "close" and s and s["engine"] is engine:
                self.sessions.pop(token, None)
                return {"ok": True}
        if not s or s["engine"] is not engine or s["until"] <= time.monotonic():
            raise InputProblem("本次页面预览已过期，请重新打开按页补扫。")
        kb, project, path = s["kb"], s["project"], s["path"]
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
            text = clean_ocr_text(result[0])
            mapping = page_mapping(geometry(text), doc["file_hash"], page)
            with self.lock:
                s["tried"].add(page)
                s["maps"][str(page)] = mapping
            return {"text": text, "regions": regions_for(text, mapping)}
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
                # The researcher decides which lines to keep. The pending-page
                # check and the transactional record guard prevent duplicate saves.
                additions[str(page)] = text
            texts.update(additions)
        elif action == "ignore":
            ignored.update(numbers)
        else:
            ignored.difference_update(numbers)
        state = dict(hash=doc["file_hash"], pages=sorted(candidates), ignored=sorted(ignored), texts=texts)
        drafts = dict(old.get("drafts", {}))
        for number in numbers:
            drafts.pop(str(number), None)
        if drafts:
            state["drafts"] = drafts
            cloud = [n for n in old.get("oxr_drafts", []) if str(n) in drafts]
            if cloud:
                state["oxr_drafts"] = cloud
        # The server alone supplies coordinates. Never bind a typed edit to
        # the previous OCR result, even if the same number occurs elsewhere.
        maps = dict(old.get("regions", {}))
        for number in numbers:
            key = str(number)
            maps.pop(key, None)
            mapping = s["maps"].get(key)
            if key in additions and regions_for(additions[key], mapping, page=number,pdf=doc["file_hash"]):
                maps[key] = mapping
        if maps:
            state["regions"] = maps
        verify(True)
        after, indexed = persist(engine, kb, doc, before, state, additions, verify, progress)
        with self.lock:
            s["tried"].difference_update(numbers)
            s["raw"] = after
        return {"ok": True, "remaining": len(pending) - len(numbers) if action != "restore"
                else len(pending) + len(numbers), "indexed": indexed, "saved": additions}
