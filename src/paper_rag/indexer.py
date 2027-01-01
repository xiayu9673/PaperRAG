"""Incremental sync, live filesystem inventory, and dual-KB coordination engine."""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np

from paper_rag import evidence_order, journal_index, journal_pdf, page_ocr, recognition_guard, source_roles
from paper_rag.chunker import TextChunk, chunk_primary_document, chunk_theory_document
from paper_rag.cleaning import CleaningWorkbenchService
from paper_rag.config import MountConflict, RagConfig, load_config, validate_project_name
from paper_rag.embedder import DEFAULT_QWEN3_MODEL, EmbedderProtocol, LocalEmbedder
from paper_rag.parsers import (
    ParsedBlock,
    ParsedDocument,
    clean_author_metadata,
    extract_file_front_metadata,
    get_pdf_page_count,
    is_junk_author,
    iter_indexable_files,
    iter_pdf_page_batches,
    needs_derived_page_index,
    parse_document,
)
from paper_rag.feedback import InputProblem, document_issue, explain, validate_query
from paper_rag.platform_utils import is_path_within
from paper_rag.research.literal_cache import LiteralCache
from paper_rag.ranking import (
    Memo, SearchStopped, admit_supplements, batch_key, batches, by_library, combine, digest, needs_more,
    rank_primary_hits, recall_size, FOCUS_CUTOFF, finish_weak, recall_focus,
)
from paper_rag.reranker import DEFAULT_RERANKER_MODEL, LocalReranker, RerankerProtocol
from paper_rag.store import KnowledgeBaseStore, SearchHit, normalize_nfc
from paper_rag.studio_db import (
    PRIMARY_STARTER_SUBKBS,
    PRIMARY_OUTPUT_SUBKB,
    is_policy_path,
    THEORY_STARTER_SUBKBS,
    StudioStore,
)
from paper_rag.sync_locks import writer_lock
from paper_rag.resources import Activity, foreground


@dataclass
class SyncReport:
    kb: str
    project: str | None = None
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    skipped: int = 0
    deleted: list[str] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    errors: list[dict[str, str]] = field(default_factory=list)
    batched_files: list[dict[str, Any]] = field(default_factory=list)
    model_reset: bool = False
    bibliography_scanned: int = 0
    bibliography_repaired: int = 0
    bibliography_failed: int = 0
    # Includes unchanged documents. A saved file or a document row alone is not searchable.
    searchable: set[str] = field(default_factory=set, repr=False)
    # Upload verification needs individual paths, the progress display counts sources.
    searchable_sources: set[str] = field(default_factory=set, repr=False)

    def note_searchable(self, name: str, path: Path) -> None:
        self.searchable.add(name)
        source = name
        if name.lower().endswith((".ocr.md", ".oxr.md")):
            # Only called after the normal lineage check. Standalone notes
            # with similar filenames still count separately.
            parent = path.with_suffix("").with_suffix(".pdf")
            if parent.is_file() or parent.with_suffix(".PDF").is_file():
                source = name[:-7] + ".pdf"
        elif name.lower().endswith(".pdf"):
            source = name[:-4] + ".pdf"
        self.searchable_sources.add(source)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kb": self.kb,
            "project": self.project,
            "searchable_count": len(self.searchable_sources),
            "failed_count": len(self.errors),
            "added_count": len(self.added),
            "updated_count": len(self.updated),
            "skipped_count": self.skipped,
            "deleted_count": len(self.deleted),
            "added": self.added,
            "updated": self.updated,
            "deleted": self.deleted,
            "warnings": self.warnings,
            "errors": self.errors,
            "batched_files": self.batched_files,
            "model_reset": self.model_reset,
            "bibliography_scanned": self.bibliography_scanned,
            "bibliography_repaired": self.bibliography_repaired,
            "bibliography_failed": self.bibliography_failed,
        }


_PLACEHOLDER_ONLY_RE = re.compile(r"<!--\s*(?:OXR|本地\s*OCR)\s*未识别到文本内容\s*-->")
_YAML_FRONTMATTER_RE = re.compile(r"\A---\s*\r?\n.*?\r?\n---\s*(?:\r?\n|\Z)", re.DOTALL)
_DERIVED_HR_RE = re.compile(r"(?m)^---\s*$")
_HR_ONLY_RE = re.compile(r"^-{3,}$")
_TAIL_BOUNDARY_RE = re.compile(r"(?:\n{2,}|\n|[。！？；!?]\s*|\.\s+)")


def _extract_batch_tail_overlap(text: str, max_chars: int) -> str:
    """Extract a clean trailing context snippet up to `max_chars` to bridge PDF page batches."""
    if max_chars <= 0 or not text:
        return ""
    cleaned = text.strip()
    if not cleaned:
        return ""
    if len(cleaned) <= max_chars:
        return cleaned
    tail = cleaned[-max_chars:]
    min_keep = max(16, max_chars // 3)
    for match in _TAIL_BOUNDARY_RE.finditer(tail):
        remaining = len(tail) - match.end()
        if remaining >= min_keep:
            candidate = tail[match.end() :].strip()
            if candidate:
                return candidate
    prev_ch = cleaned[-max_chars - 1]
    if prev_ch.isascii() and prev_ch.isalnum() and tail[0].isascii() and tail[0].isalnum():
        space_idx = tail.find(" ")
        if 0 < space_idx < min(30, len(tail) - min_keep):
            candidate = tail[space_idx + 1 :].strip()
            if candidate:
                return candidate
    return tail.strip()


def _strip_ocr_header(text: str) -> str:
    """Strip only leading YAML frontmatter or PaperRAG derived OCR/OXR preamble."""
    if not text:
        return ""
    m_yaml = _YAML_FRONTMATTER_RE.match(text)
    if m_yaml:
        return text[m_yaml.end() :]

    leading = text.lstrip()
    if leading.startswith("#") or leading.startswith(">"):
        m_hr = _DERIVED_HR_RE.search(leading)
        if m_hr is not None:
            head = leading[: m_hr.start()]
            if (
                "OXR 深度解析派生稿" in head
                or "本地离线 OCR 派生稿" in head
            ):
                return leading[m_hr.end() :]
    return text


def _has_real_ocr_body(md_path: Path) -> bool:
    """Return True if a derived `.oxr.md` / `.ocr.md` has real text beyond placeholder comments."""
    try:
        if not md_path.is_file() or md_path.stat().st_size == 0:
            return False
        text = md_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    body = _strip_ocr_header(text)
    stripped_lines: list[str] = []
    for line in body.splitlines():
        s = line.strip()
        if (
            not s
            or s.startswith("## [")
            or _HR_ONLY_RE.fullmatch(s)
            or _PLACEHOLDER_ONLY_RE.fullmatch(s)
        ):
            continue
        stripped_lines.append(s)
    return bool(stripped_lines)


def find_valid_derived_text(pdf_path: Path, root_dir: Path, store=None, project="") -> str | None:
    """Return relative path to valid `.oxr.md` or `.ocr.md` sibling if present and inside `root_dir`."""
    if pdf_path.suffix.lower() != ".pdf":
        return None
    for suffix in (".oxr.md", ".ocr.md"):
        cand = pdf_path.with_name(f"{pdf_path.stem}{suffix}")
        if cand.is_symlink() or not is_path_within(cand, root_dir):
            continue
        if _has_real_ocr_body(cand) and recognition_guard.matches(cand, pdf_path, store, project, root_dir):
            try:
                return normalize_nfc(cand.relative_to(root_dir).as_posix())
            except ValueError:
                return normalize_nfc(cand.name)
    return None


def _companion_parent_pdf(path: Path) -> Path | None:
    """Return parent `.pdf` path if `path` is a sibling `.oxr.md` or `.ocr.md` companion."""
    lower = path.name.lower()
    for suffix in (".oxr.md", ".ocr.md"):
        if lower.endswith(suffix):
            parent_pdf = path.with_name(path.name[: -len(suffix)] + ".pdf")
            if not parent_pdf.is_symlink() and parent_pdf.is_file():
                return parent_pdf
    return None


def _expand_pdf_derived_keys(
    keys: set[tuple[str, str]] | None,
) -> set[tuple[str, str]] | None:
    """Include `.oxr.md`/`.ocr.md` keys whenever a parent `.pdf` matches annotation filters."""
    if keys is None:
        return None
    expanded: set[tuple[str, str]] = set()
    for proj, rel in keys:
        norm_proj = normalize_nfc(proj)
        norm_rel = normalize_nfc(rel)
        expanded.add((norm_proj, norm_rel))
        if norm_rel.lower().endswith(".pdf"):
            stem = norm_rel[:-4]
            expanded.add((norm_proj, f"{stem}.oxr.md"))
            expanded.add((norm_proj, f"{stem}.ocr.md"))
    return expanded


def _normalize_annotations_map(
    annotations: dict[tuple[str, str], dict[str, Any]],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Index annotation records by NFC-normalized `(project, relative_path)` keys."""
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for (proj, rel), rec in annotations.items():
        out[(normalize_nfc(proj), normalize_nfc(rel))] = rec
    return out


def filter_scanned_warnings(
    warnings: list[str], has_valid_derived: bool
) -> tuple[list[str], list[str]]:
    """Suppress redundant scanned-PDF warnings once valid OCR/OXR text exists."""
    if not has_valid_derived or not warnings:
        return warnings, []
    active: list[str] = []
    suppressed: list[str] = []
    for w in warnings:
        if "疑似扫描图片无文字层" in w or "未能提取到可检索文本" in w:
            suppressed.append(w)
        else:
            active.append(w)
    return active, suppressed


def _accepts_kwarg(fn: Any, name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    if name in sig.parameters:
        return True
    return any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


def _call_embed_documents(
    embedder: EmbedderProtocol,
    texts: list[str],
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> np.ndarray:
    if isinstance(embedder, LocalEmbedder):
        return embedder.embed_index(texts, progress_cb)
    if progress_cb is not None and _accepts_kwarg(embedder.embed_documents, "progress_cb"):
        return embedder.embed_documents(texts, progress_cb=progress_cb)
    return embedder.embed_documents(texts)


def _call_embed_query(
    embedder: EmbedderProtocol,
    query: str,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> np.ndarray:
    if progress_cb is not None and _accepts_kwarg(embedder.embed_query, "progress_cb"):
        return embedder.embed_query(query, progress_cb=progress_cb)
    return embedder.embed_query(query)


def _call_rerank_score(
    reranker: RerankerProtocol,
    query: str,
    documents: list[str],
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> list[float]:
    if progress_cb is not None and _accepts_kwarg(reranker.score, "progress_cb"):
        return reranker.score(query, documents, progress_cb=progress_cb)
    return reranker.score(query, documents)


def _stop_check(cancelled):
    def check():
        if cancelled is not None and cancelled.is_set():
            raise SearchStopped()
    return check


class _SyncPlan:
    """One locked scan. A task receipt alone is never proof of a usable index."""

    def __init__(self, engine, report, force, only_files, completed_files, event_cb, ocr_outputs=None):
        self.engine = engine
        self.report = report
        self.event_cb = event_cb
        self.legacy = []
        self.force = force
        self.allow_reset = force and only_files is None
        self.pending = None if only_files is None else {normalize_nfc(f) for f in only_files}
        self.completed = completed_files or {}
        self.ocr_outputs = dict(ocr_outputs or {})
        self.signatures = {pdf: engine.sync_index_signature(report.kb, pdf=pdf) for pdf in (False, True)}

    def select(self, name):
        # Match only files discovered by the normal, link-safe walk. Never
        # resolve a caller's retry path against the filesystem directly.
        if self.pending is None:
            return True
        if name not in self.pending:
            return False
        self.pending.remove(name)
        return True

    def signature(self, path):
        pdf = path.suffix.lower() == ".pdf"
        if self.signatures[pdf] != self.engine.sync_index_signature(self.report.kb, pdf=pdf):
            raise InputProblem("同步期间索引设置已变化，请重新同步。")
        return self.signatures[pdf]

    def record_ocr(self, name, pdf_hash, staged):
        # The sibling is generated after the scan. Bind it to this PDF before
        # the atomic rename, using the exact bytes on disk (including CRLF).
        pair = pdf_hash, recognition_guard.digest(staged)
        self.ocr_outputs[name] = pair
        if self.event_cb is not None:
            self.event_cb({"stage": "sync", "substage": "local_ocr", "file": name, "auto_ocr": pair})

    def check_ocr(self, name, path, file_hash):
        """Only the original job's own output may accompany a PDF-only retry."""
        if name not in self.ocr_outputs:
            return None
        pdf_hash, side_hash = self.ocr_outputs[name]
        side = path.with_suffix(".ocr.md")
        version = recognition_guard.version(side) if file_hash == pdf_hash else None
        if not version or version[1] != side_hash or not recognition_guard.matches(side, path):
            raise InputProblem("原 PDF 或自动识别稿已变化或移走。请核对文件后重新同步。")
        return side

    def has_derived(self, path, root, project):
        if path.suffix.lower() != ".pdf":
            return False
        store = self.engine.get_store(self.report.kb)
        rel = find_valid_derived_text(path, root, store, project)
        if not rel:
            return False
        if self.pending is None:
            return True
        # On a partial retry a newly appeared sidecar is outside our worklist.
        # Its presence on disk alone must not suppress the scan warning.
        side = root / rel
        indexed = store.indexed_source(str(side.resolve()))
        return bool(indexed and indexed["chunk_count"] and indexed["project"] == project
                    and indexed["file_hash"] == compute_file_sha256(side))

    def reusable(self, prev, path, name, file_hash, old_pages, broken, existing):
        if (prev["file_hash"] != file_hash or not prev.get("native_layout", 1)
                or prev["doc_id"] in broken or needs_derived_page_index(path, prev)):
            return False
        pdf = path.suffix.lower() == ".pdf"
        signature = self.signatures[pdf]
        signed = prev["index_signature"]
        if self.force or self.pending is not None:
            # A previous attempt may have committed chunks, then failed during
            # metadata updates. Only a finished file can be skipped on retry.
            if self.completed.get(name) != file_hash or signed != signature:
                return False
            if name in self.ocr_outputs:
                side = existing.get(str(path.with_suffix(".ocr.md").resolve()))
                if (not side or side["project"] != prev["project"]
                        or side["file_hash"] != self.ocr_outputs[name][1] or not side["chunk_count"]
                        or side["doc_id"] in broken or side["index_signature"] != self.signatures[False]):
                    return False
                self.report.note_searchable(name, path)
            # A late dimension mismatch must never erase already resumed rows.
            self.allow_reset = False
            return True
        if old_pages and pdf and prev["page_count"] >= min(50, self.engine.config.parsing.long_pdf_threshold_pages):
            return False
        if signed is None:
            # Upgrade/restore may predate the cache. Preserve existing indexes
            # now, but detect changes made after this first observation.
            self.legacy.append((signature, prev["doc_id"], file_hash, prev["indexed_at"]))
            return True
        return signed in (signature, "legacy:" + signature)

    def scanned(self, total, work=()):
        if self.legacy:
            self.engine.get_store(self.report.kb).observe_legacy_settings(self.legacy)
        for name in sorted(self.pending or ()):
            self.report.errors.append({"file": name, "error": "未找到可同步的文件，请检查文件位置和挂载状态。"})
        if self.event_cb is not None:
            self.event_cb({
                "stage": "sync", "substage": "scanning", "kb": self.report.kb,
                "file_total": total, "skipped": self.report.skipped,
                # Only for the local coordinator. No source text, no client-supplied paths.
                "worklist": [*work, *(e["file"] for e in self.report.errors)],
                "searchable_count": len(self.report.searchable_sources), "failed_count": len(self.report.errors),
            })

    def finished(self, name, file_hash, index, total, success):
        if self.event_cb is not None:
            self.event_cb({
                "stage": "sync", "substage": "file_done", "kb": self.report.kb,
                "file": name, "file_hash": file_hash, "file_index": index, "file_total": total,
                "success": success, "searchable_count": len(self.report.searchable_sources),
                "failed_count": len(self.report.errors),
            })


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            block = f.read(65536)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def _unchanged(path, original, expected):
    if (path.is_symlink() or recognition_guard.identity(path.stat()) != recognition_guard.identity(original)
            or compute_file_sha256(path) != expected
            or recognition_guard.identity(path.stat()) != recognition_guard.identity(original)):
        raise InputProblem("同步时文件已变化。本次未入库，请重新同步。")


def _selected_ocr_file(path, pair):
    if path in pair:
        return True
    # macOS may enumerate a decomposed filename for an NFC request.
    for selected in pair:
        if normalize_nfc(str(path)) == normalize_nfc(str(selected)):
            try:
                return path.samefile(selected)
            except OSError:
                return False
    return False


def _lineage_ok(path, root, project, store, report, *, retry=False):
    if not path.name.lower().endswith((".ocr.md", ".oxr.md")):
        return True
    pdf = path.with_suffix("").with_suffix(".pdf")
    if not pdf.is_file() and pdf.with_suffix(".PDF").is_file():
        pdf = pdf.with_suffix(".PDF")
    if recognition_guard.matches(path, pdf, store, project, root, remember=True):
        return True
    rel = normalize_nfc(path.relative_to(root).as_posix())
    name = (project + "/" if project else "") + rel
    message = "原 PDF 或旧识别稿已变化、移走，或缺少版本凭据。旧稿已保留，请找回配套原件与识别稿后同步，或核对后重新识别。"
    if retry:
        report.errors.append({"file": name, "error": message})
    else:
        report.warnings.append({"file": name, "warnings": [message]})
    return False


def _discover_sub_kb_dirs(root_dir: Path, max_depth: int = 2) -> list[str]:
    """Return sorted relative POSIX paths of non-hidden subdirectories up to max_depth."""
    if not root_dir.exists():
        return []
    found: list[str] = []

    def _walk(cur: Path, depth: int) -> None:
        if depth > max_depth:
            return
        for child in sorted(cur.iterdir()):
            if child.is_symlink() or child.is_junction() or not child.is_dir():
                continue
            if child.name.startswith(".") or child.name.startswith("__"):
                continue
            rel = normalize_nfc(child.relative_to(root_dir).as_posix())
            found.append(rel)
            if depth < max_depth:
                _walk(child, depth + 1)

    _walk(root_dir, 1)
    return found


def gap_destination(root_dir: Path, proposed: str) -> str:
    """Resolve only exact visible ancestors inside the selected library or project."""
    requested = normalize_nfc(proposed.strip().replace("\\", "/").strip("/"))
    if not requested:
        return ""
    visible = set(_discover_sub_kb_dirs(root_dir))
    while requested and requested not in visible:
        requested = requested.rpartition("/")[0]
    return requested


def source_stamp(stat: os.stat_result) -> str:
    # Preserve nanoseconds without rounding to a SQLite float. Hash verification remains in sync.
    return f"{stat.st_size}:{stat.st_mtime_ns}:{stat.st_ctime_ns}"


def _logical_file(path: str, pdfs: dict[str, str]) -> str:
    """Associate a sidecar with its real PDF spelling, leaving standalone files separate."""
    for suffix in (".ocr.md", ".oxr.md"):
        if path.lower().endswith(suffix):
            return pdfs.get(path[:-len(suffix)], path)
    return path


class DualKnowledgeEngine:
    """Coordinates Theory KB, Project-Scoped Primary KB, Studio DB, and Cleaning Hooks."""

    def __init__(
        self,
        config: RagConfig,
        embedder: EmbedderProtocol | None = None,
        reranker: RerankerProtocol | None = None,
    ) -> None:
        self.config = config
        self.config.ensure_directories()
        self._config_fingerprint: tuple[int, int] | None = self._read_config_fingerprint()
        self.embedder: EmbedderProtocol = embedder or LocalEmbedder(
            model_name=config.embedding.model_name,
            cache_dir=config.model_cache_dir,
            idle_unload_seconds=config.embedding.idle_unload_seconds,
        )
        self.reranker: RerankerProtocol = reranker or LocalReranker(
            model_name=config.reranker.model_name,
            cache_dir=config.model_cache_dir,
            idle_unload_seconds=config.reranker.idle_unload_seconds,
        )
        self.theory_store = KnowledgeBaseStore(
            db_path=config.theory_db_path,
            kb_type="theory",
            retrieval_cfg=config.retrieval,
        )
        self.primary_store = KnowledgeBaseStore(
            db_path=config.primary_db_path,
            kb_type="primary",
            retrieval_cfg=config.retrieval,
        )
        self.studio_store = StudioStore(db_path=config.studio_db_path)
        self.cleaning = CleaningWorkbenchService(self.studio_store)
        self.activity = Activity(config.index_dir)
        self._vectors = Memo(64)
        self._scores = Memo(2048)
        self.literal_cache = LiteralCache()
        # Local BGE already serializes scores. Avoid repeatedly handing the
        # CPU to another cold multi-question RPC between every group of eight.
        self._primary_queries_lock = threading.RLock()
        self._theory_sync_lock = threading.RLock()
        self._primary_sync_lock = threading.RLock()
        self._auto_ocr_fn: Callable[[list[Path]], list[str]] | None = None

    def close(self) -> None:
        self.activity.close()
        self._vectors.clear()
        self._scores.clear()
        self.literal_cache.clear()
        self.theory_store.close()
        self.primary_store.close()
        self.studio_store.close()
        if hasattr(self.embedder, "unload"):
            self.embedder.unload()
        if hasattr(self.reranker, "unload"):
            self.reranker.unload()

    def _read_config_fingerprint(self) -> tuple[int, int] | None:
        """Return `(st_mtime_ns, st_size)` for config file, or None if missing/inaccessible."""
        try:
            st = self.config.config_path.stat()
            return (int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            return None

    def reload_config_if_changed(self) -> None:
        """Pick up newly mounted `[primary_projects]` or config changes without restarting server."""
        fingerprint = self._read_config_fingerprint()
        if fingerprint is None:
            return
        if fingerprint != self._config_fingerprint:
            fresh = load_config(self.config.config_path)
            self._vectors.clear()
            self._scores.clear()
            self.literal_cache.clear()
            self.config.mounted_primary_projects = fresh.mounted_primary_projects
            self.config.embedding = fresh.embedding
            self.config.model_profile = fresh.model_profile
            self.config.theory_chunking = fresh.theory_chunking
            self.config.primary_chunking = fresh.primary_chunking
            self.config.retrieval = fresh.retrieval
            self.config.reranker = fresh.reranker
            self.config.oxr = fresh.oxr
            self.config.parsing = fresh.parsing
            self.config.llm = fresh.llm
            self.theory_store.retrieval_cfg = fresh.retrieval
            self.primary_store.retrieval_cfg = fresh.retrieval
            if isinstance(self.embedder, LocalEmbedder):
                if fresh.embedding.model_name != self.embedder.model_name:
                    self.embedder.unload()
                    self.embedder = LocalEmbedder(
                        model_name=fresh.embedding.model_name,
                        cache_dir=self.config.model_cache_dir,
                        idle_unload_seconds=fresh.embedding.idle_unload_seconds,
                    )
                else:
                    self.embedder.update_idle_unload_seconds(
                        fresh.embedding.idle_unload_seconds
                    )
            if isinstance(self.reranker, LocalReranker):
                if fresh.reranker.model_name != self.reranker.model_name:
                    self.reranker.unload()
                    self.reranker = LocalReranker(
                        model_name=fresh.reranker.model_name,
                        cache_dir=self.config.model_cache_dir,
                        idle_unload_seconds=fresh.reranker.idle_unload_seconds,
                    )
                else:
                    self.reranker.update_idle_unload_seconds(
                        fresh.reranker.idle_unload_seconds
                    )
            if not fresh.reranker.enabled and hasattr(self.reranker, "unload"):
                self.reranker.unload()
            self._config_fingerprint = fingerprint

    def get_store(self, kb: str) -> KnowledgeBaseStore:
        norm = kb.strip().lower()
        if norm in {"theory", "theory_kb"}:
            return self.theory_store
        if norm in {"primary", "primary_kb"}:
            return self.primary_store
        raise ValueError(f"Unknown kb {kb!r}. Expected 'theory' or 'primary'.")

    # ------------------------------------------------------------------
    # Starter Sub-KB Template Seeding
    # ------------------------------------------------------------------
    def seed_theory_templates(self) -> list[str]:
        created: list[str] = []
        self.config.ensure_directories()
        for name, desc, target in THEORY_STARTER_SUBKBS:
            d = self.config.theory_dir / name
            if not d.exists():
                d.mkdir(parents=True, exist_ok=True)
                created.append(name)
            self.studio_store.upsert_sub_kb_setting(
                kb="theory",
                sub_kb=name,
                project="",
                description=desc,
                target_count=target,
                only_if_absent=True,
            )
        return created

    def seed_primary_project_templates(self, project: str, *, preserve_existing=False) -> list[str]:
        self.reload_config_if_changed()
        clean_project = validate_project_name(project)
        projects = self.config.resolve_primary_projects()
        if self.config.has_mounted_name(clean_project):
            raise PermissionError(
                f"项目 '{clean_project}' 为外部只读挂载目录，不允许写入模板文件夹。"
            )
        primary_root = self.config.primary_dir.resolve()
        candidate_dir = projects.get(clean_project) or (primary_root / clean_project)
        proj_dir = candidate_dir.resolve()
        if not is_path_within(proj_dir, primary_root) or proj_dir == primary_root:
            raise ValueError(f"项目目录越界：{project!r}")
        existing = proj_dir.is_dir()
        proj_dir.mkdir(parents=True, exist_ok=True)
        output = source_roles.output_folder(_discover_sub_kb_dirs(proj_dir, max_depth=1))
        created: list[str] = []
        for name, desc, target in PRIMARY_STARTER_SUBKBS:
            # Installers also seed 'default' during upgrades. Adding this new
            # folder to an existing project is a deliberate Studio action.
            if name == PRIMARY_OUTPUT_SUBKB and (output or existing and preserve_existing):
                continue
            d = proj_dir / name
            if not d.exists():
                d.mkdir(parents=True, exist_ok=True)
                created.append(name)
            self.studio_store.upsert_sub_kb_setting(
                kb="primary",
                project=clean_project,
                sub_kb=name,
                description=desc,
                target_count=target,
                only_if_absent=True,
            )
        return created

    # ------------------------------------------------------------------
    # Incremental Sync
    # ------------------------------------------------------------------
    def _auto_fill_doc_annotation(
        self,
        *,
        kb: str,
        project: str,
        rel_path: str,
        year: str,
        author: str,
        respect_touched: bool = False,
    ) -> bool:
        """Auto-populate empty or junk year/author fields without overwriting user edits."""
        clean_year = str(year or "").strip()
        clean_author = clean_author_metadata(author)
        if not clean_year and not clean_author:
            return False

        cur = self.studio_store.get_annotation(kb, rel_path, project)
        if respect_touched and cur.get("updated_at"):
            has_any_user_data = bool(
                cur.get("year_or_date")
                or (cur.get("author_or_role") and not is_junk_author(cur.get("author_or_role")))
                or cur.get("tags")
                or cur.get("note")
                or cur.get("clean_status", "raw") != "raw"
            )
            if has_any_user_data:
                return False

        fill_year = clean_year if (clean_year and not cur.get("year_or_date")) else None
        cur_author = cur.get("author_or_role") or ""
        fill_author = (
            clean_author
            if (clean_author and (not cur_author or is_junk_author(cur_author)))
            else None
        )
        if fill_year is None and fill_author is None:
            return False

        self.studio_store.upsert_annotation(
            kb=kb,
            project=project,
            relative_path=rel_path,
            year_or_date=fill_year,
            author_or_role=fill_author,
            _from_indexer=True,
        )
        return True

    def _propagate_derived_metadata(
        self,
        *,
        kb: str,
        project: str,
        root_dir: Path,
        file_path: Path,
        rel_path: str,
        year: str,
        author: str,
        include_parent: bool = True,
    ) -> None:
        """When an OXR/OCR derived file yields year/author, also fill its sibling source PDF."""
        parent_pdf = _companion_parent_pdf(file_path) if include_parent else None
        if parent_pdf is None or not parent_pdf.is_file():
            return
        try:
            pdf_rel = normalize_nfc(parent_pdf.relative_to(root_dir).as_posix())
        except ValueError:
            return
        self._auto_fill_doc_annotation(
            kb=kb,
            project=project,
            rel_path=pdf_rel,
            year=year,
            author=author,
            respect_touched=False,
        )

    def _clear_metadata_probed_on_change(
        self,
        *,
        kb: str,
        project: str,
        root_dir: Path,
        file_path: Path,
        rel_path: str,
        prev: dict[str, Any] | None,
        file_hash: str,
        include_parent: bool = True,
    ) -> None:
        """Clear `metadata_probed` when file content changes so metadata is re-probed."""
        if prev is not None and prev.get("file_hash") != file_hash:
            self.studio_store.set_metadata_probed(
                kb=kb, relative_path=rel_path, project=project, probed=False
            )
            parent_pdf = _companion_parent_pdf(file_path) if include_parent else None
            if parent_pdf is not None and parent_pdf.is_file():
                try:
                    pdf_rel = normalize_nfc(parent_pdf.relative_to(root_dir).as_posix())
                    self.studio_store.set_metadata_probed(
                        kb=kb, relative_path=pdf_rel, project=project, probed=False
                    )
                except ValueError:
                    pass

    def _maybe_backfill_front_metadata(
        self,
        *,
        kb: str,
        project: str,
        root_dir: Path,
        file_path: Path,
        rel_path: str,
        include_parent: bool = True,
    ) -> None:
        """Fast backfill on skipped files that have not yet had year/author populated."""
        cur = self.studio_store.get_annotation(kb, rel_path, project)
        parent_pdf = _companion_parent_pdf(file_path) if include_parent else None
        pdf_rel = ""
        cur_pdf: dict[str, Any] | None = None
        if parent_pdf is not None and parent_pdf.is_file():
            try:
                pdf_rel = normalize_nfc(parent_pdf.relative_to(root_dir).as_posix())
                cur_pdf = self.studio_store.get_annotation(kb, pdf_rel, project)
            except ValueError:
                pdf_rel = ""

        def _needs_fill(ann_rec: dict[str, Any]) -> bool:
            if ann_rec.get("metadata_probed"):
                return False
            missing = (
                not ann_rec.get("year_or_date")
                or not ann_rec.get("author_or_role")
                or is_junk_author(ann_rec.get("author_or_role"))
            )
            if not missing:
                return False
            if not ann_rec.get("updated_at"):
                return True
            return not (
                ann_rec.get("year_or_date")
                or (
                    ann_rec.get("author_or_role")
                    and not is_junk_author(ann_rec.get("author_or_role"))
                )
                or ann_rec.get("tags")
                or ann_rec.get("note")
                or ann_rec.get("clean_status", "raw") != "raw"
            )

        need_self = _needs_fill(cur)
        need_pdf = cur_pdf is not None and _needs_fill(cur_pdf)
        if not need_self and not need_pdf:
            return

        meta = extract_file_front_metadata(file_path)
        if meta["year"] or meta["author"]:
            if need_self:
                self._auto_fill_doc_annotation(
                    kb=kb,
                    project=project,
                    rel_path=rel_path,
                    year=meta["year"],
                    author=meta["author"],
                    respect_touched=True,
                )
            if pdf_rel and need_pdf:
                self._auto_fill_doc_annotation(
                    kb=kb,
                    project=project,
                    rel_path=pdf_rel,
                    year=meta["year"],
                    author=meta["author"],
                    respect_touched=True,
                )

        if need_self:
            self.studio_store.set_metadata_probed(
                kb=kb, relative_path=rel_path, project=project, probed=True
            )
        if pdf_rel and need_pdf:
            self.studio_store.set_metadata_probed(
                kb=kb, relative_path=pdf_rel, project=project, probed=True
            )

    def _track_material(self, kb, project, rel, root, file_stat, digest, prev,
                        annotations, origins, changes, report):
        key = project, rel
        base = root.stat()
        ident = f"{base.st_dev}:{base.st_ino}:{file_stat.st_dev}:{file_stat.st_ino}"
        prior = origins.get(key)
        if prior == (digest, ident):
            return
        changes.append((*key, digest, ident))
        # A replaced project or directory entry must not inherit a different
        # work's notes. Normal in-place edits retain their annotation history.
        old_hash = prior[0] if prior else (prev or {}).get("file_hash")
        changed = old_hash and old_hash != digest and (not prior or prior[1] != ident or not prev)
        archived = (project, ".paper-rag-history/" + digest + "/" + rel)
        if (kb == "theory" and key in annotations and prior and prior[0] != digest
                and (archived in annotations or self.studio_store.bibliography_state(rel))):
            # Bibliographic decisions apply to one exact PDF, even when an
            # editor saves a different work in place without changing inode.
            changed = True
        if (changed and key in annotations) or archived in annotations:
            self.studio_store.separate_reused_path(kb, project, rel, old_hash if changed else "", digest)
            annotations[key] = self.studio_store.get_annotation(kb, rel, project)
            if changed:
                report.warnings.append({"file": rel, "warnings": [
                    "此位置已换成不同资料。旧批注已单独保留，恢复相同原件并同步可重新关联。"]})

    def _parse_checked(self, path, digest, *, previous=None, journal=None, **kwargs):
        """Use exactly the bytes that were hashed, even if a live path is swapped twice."""
        with journal_index.checked_copy(path, digest) as snapshot:
            if journal is not None:
                try:
                    journal.update(journal_pdf.extract(snapshot) or {})
                except (OSError, ValueError, RuntimeError, IndexError, OverflowError):
                    pass  # Keep the normal text extraction available. Report a retry below.
            if previous and not previous.get("native_layout", 1):
                store = self.get_store(kwargs["kb_type"])
                kwargs["reuse"] = store.previous_pdf_vectors(previous, digest, self.embedder.model_name)
            return self._parse_chunk_embed_file(file_path=snapshot, **kwargs)

    def _parse_chunk_embed_file(
        self,
        *,
        file_path: Path,
        kb_type: str,
        reuse: dict[str, np.ndarray] | None = None,
        display_name: str,
        file_index: int = 1,
        file_total: int = 1,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
        event_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> tuple[
        str,
        str,
        int,
        list[str],
        list[TextChunk],
        np.ndarray,
        dict[str, Any] | None,
        str,
    ]:
        """Parse, chunk, and embed one file; long PDFs (>= threshold) auto-run in page batches and merge."""
        def encode(chunks, callback):
            texts = [c.content for c in chunks]
            if not reuse or not texts:
                return _call_embed_documents(self.embedder, texts, progress_cb=callback)
            missing = [t for t in texts if t not in reuse]
            fresh = iter(_call_embed_documents(self.embedder, missing, progress_cb=callback)) if missing else iter(())
            return np.stack([reuse[t] if t in reuse else next(fresh) for t in texts])

        threshold = self.config.parsing.long_pdf_threshold_pages
        batch_pages = self.config.parsing.pdf_batch_pages
        chunk_fn = (
            chunk_theory_document if kb_type == "theory" else chunk_primary_document
        )
        chunk_cfg = (
            self.config.theory_chunking
            if kb_type == "theory"
            else self.config.primary_chunking
        )

        if file_path.suffix.lower() == ".pdf" and get_pdf_page_count(file_path) >= threshold:
            merged_chunks: list[TextChunk] = []
            emb_parts: list[np.ndarray] = []
            warnings: list[str] = []
            total_scanned = 0
            title = file_path.stem
            author = ""
            year = ""
            page_count = 0
            total_batches = 0
            carry_section = ""
            carry_overlap_block: ParsedBlock | None = None
            max_carry_chars = min(
                int(chunk_cfg.chunk_overlap),
                max(0, int(chunk_cfg.chunk_size * 0.35) - 2),
            )

            for batch in iter_pdf_page_batches(file_path, batch_pages=batch_pages):
                title = batch.title
                author = batch.author
                year = batch.year
                page_count = batch.page_count
                total_batches = batch.total_batches
                total_scanned += batch.scanned_pages
                warnings.extend(batch.warnings)

                if event_cb is not None:
                    event_cb(
                        {
                            "stage": "sync",
                            "substage": "parsing",
                            "file": display_name,
                            "file_index": file_index,
                            "file_total": file_total,
                            "batch_index": batch.batch_index,
                            "total_batches": batch.total_batches,
                            "page_start": batch.page_start,
                            "page_end": batch.page_end,
                            "page_count": batch.page_count,
                            "chunks_done": len(merged_chunks),
                            "chunks_total": len(merged_chunks),
                        }
                    )

                if batch.blocks:
                    normalized_blocks: list[ParsedBlock] = []
                    for blk in batch.blocks:
                        sec = blk.section.strip() if blk.section else ""
                        if sec:
                            carry_section = sec
                        elif carry_section:
                            sec = carry_section
                        normalized_blocks.append(
                            ParsedBlock(
                                text=blk.text,
                                section=sec,
                                section_spans=blk.section_spans,
                                starts_section=blk.starts_section,
                                page_start=blk.page_start,
                                page_end=blk.page_end,
                                line_start=blk.line_start,
                                line_end=blk.line_end,
                                para_start=blk.para_start,
                                para_end=blk.para_end,
                            )
                        )

                    carry_marker = ""
                    if carry_overlap_block is not None:
                        effective_blocks = [carry_overlap_block, *normalized_blocks]
                        carry_marker = carry_overlap_block.text.strip()
                    else:
                        effective_blocks = normalized_blocks

                    batch_doc = ParsedDocument(
                        source_path=file_path,
                        title=title,
                        author=author,
                        page_count=page_count,
                        blocks=effective_blocks,
                    )
                    batch_chunks = chunk_fn(
                        batch_doc,
                        chunk_size=chunk_cfg.chunk_size,
                        chunk_overlap=chunk_cfg.chunk_overlap,
                    )
                    if (
                        carry_marker
                        and carry_overlap_block is not None
                        and len(batch_chunks) > 1
                    ):
                        first_ch = batch_chunks[0]
                        first_new_page = normalized_blocks[0].page_start
                        is_pure_carry = first_ch.content.strip() == carry_marker or (
                            carry_overlap_block.page_end is not None
                            and first_new_page is not None
                            and first_ch.page_end == carry_overlap_block.page_end
                            and first_ch.page_end < first_new_page
                        )
                        if is_pure_carry:
                            batch_chunks = batch_chunks[1:]

                    if batch_chunks:
                        for ch in batch_chunks:
                            if ch.section:
                                carry_section = ch.section
                        last_ch = batch_chunks[-1]
                        # Preserve ranking context while carrying the actual first
                        # page touched by the suffix, not merely the chunk end.
                        tail_text = _extract_batch_tail_overlap(
                            last_ch.content, max_carry_chars
                        )
                        if tail_text:
                            carry_overlap_block = ParsedBlock(
                                text=tail_text,
                                section=last_ch.section or carry_section,
                                page_start=last_ch.suffix_page(tail_text),
                                page_end=last_ch.page_end,
                                line_start=last_ch.line_end,
                                line_end=last_ch.line_end,
                            )
                        else:
                            carry_overlap_block = None

                        base_chunks_done = len(merged_chunks)
                        for ch in batch_chunks:
                            ch.chunk_index = len(merged_chunks)
                            merged_chunks.append(ch)
                        batch_total_chunks = len(merged_chunks)

                        def _on_long_pdf_emb(evt: dict[str, Any]) -> None:
                            if event_cb is None:
                                return
                            ev_type = evt.get("event")
                            if ev_type == "model_loading":
                                event_cb(
                                    {
                                        "stage": "sync",
                                        "substage": "model_loading",
                                        "model": evt.get("model", ""),
                                        "file": display_name,
                                        "file_index": file_index,
                                        "file_total": file_total,
                                        "batch_index": batch.batch_index,
                                        "total_batches": batch.total_batches,
                                        "page_start": batch.page_start,
                                        "page_end": batch.page_end,
                                        "page_count": batch.page_count,
                                        "chunks_done": base_chunks_done,
                                        "chunks_total": batch_total_chunks,
                                    }
                                )
                            elif ev_type == "embedding":
                                event_cb(
                                    {
                                        "stage": "sync",
                                        "substage": "embedding",
                                        "file": display_name,
                                        "file_index": file_index,
                                        "file_total": file_total,
                                        "batch_index": batch.batch_index,
                                        "total_batches": batch.total_batches,
                                        "page_start": batch.page_start,
                                        "page_end": batch.page_end,
                                        "page_count": batch.page_count,
                                        "chunks_done": base_chunks_done + int(evt.get("done", 0)),
                                        "chunks_total": batch_total_chunks,
                                    }
                                )

                        batch_emb = encode(batch_chunks, _on_long_pdf_emb)
                        if batch_emb.shape[0] > 0:
                            emb_parts.append(batch_emb)
                else:
                    carry_overlap_block = None

                batch_done_evt = {
                    "stage": "sync",
                    "substage": "batch_done",
                    "file": display_name,
                    "file_index": file_index,
                    "file_total": file_total,
                    "batch_index": batch.batch_index,
                    "total_batches": batch.total_batches,
                    "page_start": batch.page_start,
                    "page_end": batch.page_end,
                    "page_count": batch.page_count,
                    "chunks_done": len(merged_chunks),
                    "chunks_total": len(merged_chunks),
                }
                if progress_cb is not None:
                    progress_cb(batch_done_evt)
                if event_cb is not None:
                    event_cb(batch_done_evt)

            if total_scanned > 0:
                warnings.append(
                    f"检测到 {total_scanned}/{page_count} 页疑似扫描图片无文字层，建议 OCR 处理后再重新同步。"
                )
            if not merged_chunks and not warnings:
                warnings.append("未能提取到可检索文本（可能为空白 PDF、纯扫描件或受加密保护）。")

            merged_emb = (
                np.vstack(emb_parts).astype(np.float32, copy=False)
                if emb_parts
                else np.zeros((0, 0), dtype=np.float32)
            )
            batch_meta = {
                "file": display_name,
                "page_count": page_count,
                "batches": total_batches,
                "batch_pages": batch_pages,
                "chunks": len(merged_chunks),
            }
            return title, author, page_count, warnings, merged_chunks, merged_emb, batch_meta, year

        if event_cb is not None:
            event_cb(
                {
                    "stage": "sync",
                    "substage": "parsing",
                    "file": display_name,
                    "file_index": file_index,
                    "file_total": file_total,
                    "chunks_done": 0,
                    "chunks_total": 0,
                }
            )
        parsed = parse_document(
            file_path, batch_pages=batch_pages, long_pdf_threshold=threshold
        )
        chunks = chunk_fn(
            parsed,
            chunk_size=chunk_cfg.chunk_size,
            chunk_overlap=chunk_cfg.chunk_overlap,
        )
        total_chunks = len(chunks)
        if event_cb is not None and total_chunks > 0:
            event_cb(
                {
                    "stage": "sync",
                    "substage": "embedding",
                    "file": display_name,
                    "file_index": file_index,
                    "file_total": file_total,
                    "chunks_done": 0,
                    "chunks_total": total_chunks,
                }
            )

        def _on_std_emb(evt: dict[str, Any]) -> None:
            if event_cb is None:
                return
            ev_type = evt.get("event")
            if ev_type == "model_loading":
                event_cb(
                    {
                        "stage": "sync",
                        "substage": "model_loading",
                        "model": evt.get("model", ""),
                        "file": display_name,
                        "file_index": file_index,
                        "file_total": file_total,
                        "chunks_done": 0,
                        "chunks_total": total_chunks,
                    }
                )
            elif ev_type == "embedding":
                event_cb(
                    {
                        "stage": "sync",
                        "substage": "embedding",
                        "file": display_name,
                        "file_index": file_index,
                        "file_total": file_total,
                        "chunks_done": int(evt.get("done", 0)),
                        "chunks_total": total_chunks,
                    }
                )

        embeddings = encode(chunks, _on_std_emb)
        return (
            parsed.title,
            parsed.author,
            parsed.page_count,
            parsed.warnings,
            chunks,
            embeddings,
            None,
            parsed.year,
        )

    def _maybe_auto_local_ocr(
        self,
        *,
        plan: _SyncPlan,
        file_hash: str,
        file_path: Path,
        root_dir: Path,
        read_only: bool,
        page_reviewed: bool = False,
        source_project: str = "",
        page_count: int,
        warnings: list[str],
        display_name: str,
        file_index: int,
        file_total: int,
        event_cb: Callable[[dict[str, Any]], None] | None,
    ) -> tuple[Path | None, list[str]]:
        """Auto-run local offline OCR for short pure-scanned PDFs in writable dirs; fallback on low quality."""
        if display_name in plan.ocr_outputs:
            return plan.check_ocr(display_name, file_path, file_hash), warnings
        cfg = self.config.parsing
        if (
            read_only or page_reviewed
            or not cfg.auto_local_ocr_enabled
            or cfg.auto_local_ocr_max_pages <= 0
            or file_path.suffix.lower() != ".pdf"
            or page_count <= 0
            or page_count > cfg.auto_local_ocr_max_pages
            or not warnings
        ):
            return None, warnings

        m = re.search(r"检测到 (\d+)/(\d+) 页疑似扫描图片", " ".join(warnings))
        if not m:
            return None, warnings
        scanned_pages = int(m.group(1))
        total_pages = max(1, int(m.group(2)))
        if (scanned_pages / total_pages) < cfg.auto_local_ocr_min_scanned_ratio:
            return None, warnings
        if find_valid_derived_text(file_path, root_dir) is not None:
            return None, warnings

        from paper_rag.local_ocr import (
            count_effective_ocr_chars,
            is_local_ocr_available,
            parse_pdf_with_local_ocr,
        )

        if self._auto_ocr_fn is None:
            if os.environ.get("PYTEST_CURRENT_TEST") or not is_local_ocr_available():
                return None, warnings

        out_path = file_path.with_name(f"{file_path.stem}.ocr.md")
        # An unverified historical sidecar belongs to the researcher too.
        if out_path.exists():
            return None, warnings

        def validate_auto(staged, pages):
            if out_path.exists() or count_effective_ocr_chars(staged) < max(1, pages) * cfg.auto_local_ocr_min_chars_per_page:
                raise ValueError("自动识别内容不足或已有识别稿。")
            plan.record_ocr(display_name, file_hash, staged)

        def _on_auto_ocr(evt: dict[str, Any]) -> None:
            if event_cb is None:
                return
            event_cb(
                {
                    "stage": "sync",
                    "substage": "local_ocr",
                    "file": display_name,
                    "file_index": file_index,
                    "file_total": file_total,
                    "batch_index": int(evt.get("batch_index", 0) or 0),
                    "total_batches": int(evt.get("total_batches", 1) or 1),
                    "page_start": int(evt.get("page_start", 0) or 0),
                    "page_end": int(evt.get("page_end", 0) or 0),
                    "page_count": int(evt.get("page_count", page_count) or page_count),
                    "chunks_done": int(evt.get("recognized_pages", 0) or 0),
                    "chunks_total": page_count,
                }
            )

        if event_cb is not None:
            _on_auto_ocr({"batch_index": 0, "total_batches": 1, "page_count": page_count})

        try:
            epoch = self.studio_store.scan_epoch
            res = parse_pdf_with_local_ocr(
                file_path,
                cache_dir=self.config.model_cache_dir,
                batch_pages=min(10, page_count),
                progress_cb=_on_auto_ocr,
                ocr_images_fn=self._auto_ocr_fn,
                validate_output=validate_auto,
            )
            from paper_rag.scan_proof import store_ocr
            store_ocr(self.studio_store, "primary" if source_project else "theory", source_project,
                      normalize_nfc(file_path.relative_to(root_dir).as_posix()), res, epoch)
            return plan.check_ocr(display_name, file_path, file_hash), warnings
        except Exception:
            if display_name in plan.ocr_outputs:
                # Once output has been staged, a publication or bookkeeping
                # failure must leave this PDF eligible for recovery.
                raise
            updated = list(warnings)
            updated.append("自动本地 OCR 识别失败，建议改用云端 OXR 深度解析。")
            return None, updated

    def sync_index_signature(self, kb: str, *, pdf: bool = True) -> str:
        """Stable across model load/unload. Vector dimensions are checked separately."""
        if kb not in ("theory", "primary"):
            raise ValueError("未知资料库")
        chunking = self.config.theory_chunking if kb == "theory" else self.config.primary_chunking
        settings = ("index-v1", kb, self.config.embedding.model_name, self.embedder.model_name,
                    chunking.chunk_size, chunking.chunk_overlap)
        if pdf:
            parsing = self.config.parsing
            settings += ("pdf-overlap-v2", parsing.long_pdf_threshold_pages, parsing.pdf_batch_pages)
        return hashlib.sha256(json.dumps(settings).encode()).hexdigest()

    def sync_theory(
        self,
        force_reindex: bool = False,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
        event_cb: Callable[[dict[str, Any]], None] | None = None,
        *,
        ocr_pair: tuple[Path, Path] | None = None,
        only_files: set[str] | None = None,
        completed_files: dict[str, str] | None = None,
        ocr_outputs: dict[str, tuple[str, str]] | None = None,
    ) -> SyncReport:
        """Sync theory sources. Targeted retries take the relative names in report.errors."""
        if ocr_pair is not None and force_reindex:
            raise ValueError("批量识别仅限当前资料的增量同步。")
        acquired = self._theory_sync_lock.acquire(blocking=False)
        if not acquired:
            if event_cb is not None:
                event_cb({"stage": "sync", "substage": "queued", "kb": "theory"})
            self._theory_sync_lock.acquire()
        try:
            with writer_lock(self.config.index_dir, "theory", event_cb):
                return self._sync_theory_locked(
                    force_reindex=force_reindex,
                    progress_cb=progress_cb,
                    event_cb=event_cb,
                    ocr_pair=ocr_pair,
                    only_files=only_files,
                    completed_files=completed_files,
                    ocr_outputs=ocr_outputs,
                )
        finally:
            self._theory_sync_lock.release()

    def _preflight_embedding_model(
        self,
        store: KnowledgeBaseStore,
        *,
        force_reindex: bool,
        report: SyncReport,
        scoped_project: str | None = None,
    ) -> tuple[bool, bool]:
        """Validate embedding model compatibility before parsing/embedding any document.

        Returns `(pre_reset, model_checked)`:
        - If stored model/dim mismatches and `force_reindex=False`, raises `RuntimeError`
          immediately so zero files are parsed or embedded.
        - If stored model/dim mismatches and `force_reindex=True`, clears the store
          upfront BEFORE any file (including 0-chunk files with warnings) is written.
        """
        stored_model = store.get_meta("embedding_model", "")
        stored_dim = store.get_meta("embedding_dim", "")
        current_model = self.embedder.model_name
        known_dim = getattr(self.embedder, "dim", None)

        model_mismatch = bool(stored_model and stored_model != current_model)
        dim_mismatch = bool(
            stored_dim and known_dim is not None and str(known_dim) != stored_dim
        )
        if not model_mismatch and not dim_mismatch:
            return False, False

        if not force_reindex:
            dim_suffix = f" (dim={known_dim})" if known_dim is not None else ""
            raise RuntimeError(
                f"Knowledge base '{store.kb_type}' was indexed with model "
                f"{stored_model!r} (dim={stored_dim}), but current config uses "
                f"{current_model!r}{dim_suffix}. Run sync with force_reindex=True to rebuild."
            )

        store.clear_all()
        store.set_meta("embedding_model", current_model)
        store.set_meta("embedding_dim", str(known_dim) if known_dim is not None else "")
        report.model_reset = True
        if scoped_project is not None:
            report.warnings.append(
                {
                    "file": f"[{scoped_project}]",
                    "warnings": [
                        "检索模型已更换，已完成库级重置。请同步其他项目，恢复其检索功能。"
                    ],
                }
            )
        return True, (known_dim is not None)

    def _sync_theory_locked(
        self,
        *,
        force_reindex: bool = False,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
        event_cb: Callable[[dict[str, Any]], None] | None = None,
        ocr_pair: tuple[Path, Path] | None = None,
        only_files: set[str] | None = None,
        completed_files: dict[str, str] | None = None,
        ocr_outputs: dict[str, tuple[str, str]] | None = None,
    ) -> SyncReport:
        self.reload_config_if_changed()
        self.config.ensure_directories()
        report = SyncReport(kb="theory")

        plan = _SyncPlan(self, report, force_reindex, only_files, completed_files, event_cb, ocr_outputs)
        if only_files is not None and not only_files:
            plan.scanned(0)
            return report
        pre_reset, model_checked = self._preflight_embedding_model(
            self.theory_store,
            force_reindex=plan.allow_reset,
            report=report,
        )

        existing = {} if pre_reset else self.theory_store.get_indexed_documents(with_settings=True)
        annotations = _normalize_annotations_map(self.studio_store.list_annotations("theory"))
        broken = self.theory_store.incomplete_documents() if existing else frozenset()
        origins = self.studio_store.material_origins("theory")
        changes = []
        current_files = list(iter_indexable_files(self.config.theory_dir))
        seen_sources: set[str] = set()
        dirty_items: list[tuple[Path, str, str, str, str, os.stat_result, dict[str, Any] | None]] = []
        zero_chunk_upserts: list[dict[str, Any]] = []

        old_pages = self.theory_store.get_meta("physical_page_overlap") != "2"
        for file_path in current_files:
            if ocr_pair is not None and not _selected_ocr_file(file_path, ocr_pair):
                continue
            rel_path = normalize_nfc(file_path.relative_to(self.config.theory_dir).as_posix())
            if not plan.select(rel_path):
                continue
            if not _lineage_ok(file_path, self.config.theory_dir, "", self.theory_store, report,
                               retry=only_files is not None):
                continue
            source_str = str(file_path.resolve())
            seen_sources.add(source_str)
            rel_parent = file_path.relative_to(self.config.theory_dir).parent
            topic = "" if str(rel_parent) == "." else normalize_nfc(rel_parent.as_posix())

            try:
                file_hash = compute_file_sha256(file_path)
                file_stat = file_path.stat()
                plan.check_ocr(rel_path, file_path, file_hash)
            except (OSError, InputProblem) as exc:
                report.errors.append({"file": rel_path, "error": explain(exc, "index")})
                continue

            prev = existing.get(source_str)
            self._track_material("theory", "", rel_path, self.config.theory_dir, file_stat,
                                 file_hash, prev, annotations, origins, changes, report)
            imported_title = annotations.get(("", rel_path), {}).get("title")
            if (file_path.suffix.lower() == ".pdf" and imported_title
                    and journal_index.is_placeholder(imported_title) and not imported_title.isdecimal()):
                imported_title = None
            if (
                prev is not None
                and prev["topic"] == topic
                and prev["relative_path"] == rel_path
                and (file_path.suffix.lower() == ".pdf" or not imported_title or prev["title"] == imported_title)
                and plan.reusable(prev, file_path, rel_path, file_hash, old_pages, broken, existing)
            ):
                if prev.get("source_stamp") != source_stamp(file_stat):
                    self.theory_store.update_document_mtime(source_str, file_stat.st_mtime, source_stamp(file_stat))
                try:
                    article = file_path.suffix.lower() == ".pdf" and journal_index.refresh(
                        self, file_path, rel_path, file_hash, file_stat, report, existing=prev,
                        imported_title=imported_title, event_cb=event_cb,
                    )
                    if not article:
                        self._maybe_backfill_front_metadata(
                            include_parent=only_files is None,
                            kb="theory", project="", root_dir=self.config.theory_dir,
                            file_path=file_path, rel_path=rel_path,
                        )
                except (InputProblem, OSError, ValueError) as exc:
                    report.bibliography_failed += 1
                    report.errors.append({"file": rel_path, "error": explain(exc, "index")})
                    continue
                if prev["chunk_count"]:
                    report.note_searchable(rel_path, file_path)
                # A restored RIS title is an update in the import contract,
                # even when only its BM25 tokens and no vectors changed.
                if (imported_title and prev["title"] != normalize_nfc(imported_title)
                        and (self.theory_store.indexed_source(source_str) or {}).get("title")
                        == normalize_nfc(imported_title)):
                    report.updated.append(rel_path)
                else:
                    report.skipped += 1
                continue

            dirty_items.append(
                (file_path, source_str, rel_path, topic, file_hash, file_stat, prev)
            )

        self.studio_store.record_origins(report.kb, changes, self.config)
        file_total = len(dirty_items)
        plan.scanned(file_total, (item[2] for item in dirty_items))

        for file_idx, (
            file_path,
            source_str,
            rel_path,
            topic,
            file_hash,
            file_stat,
            prev,
        ) in enumerate(dirty_items, 1):
            try:
                journal = {} if file_path.suffix.lower() == ".pdf" else None
                (
                    title,
                    author,
                    page_count,
                    warnings,
                    chunks,
                    embeddings,
                    batch_meta,
                    year,
                ) = self._parse_checked(
                    file_path, file_hash,
                    kb_type="theory",
                    journal=journal,
                    previous=None if force_reindex else prev,
                    display_name=rel_path,
                    file_index=file_idx,
                    file_total=file_total,
                    progress_cb=progress_cb,
                    event_cb=event_cb,
                )
                reviewed = False
                page_guard = None
                if file_path.suffix.lower() == ".pdf":
                    warnings, embeddings, reviewed, page_guard = page_ocr.restore(
                        self, "theory", "", rel_path, file_path, file_hash, page_count, warnings, chunks, embeddings
                    )
                if chunks and not model_checked:
                    actual_dim = int(embeddings.shape[1])
                    if pre_reset and not self.theory_store.get_meta("embedding_dim", ""):
                        self.theory_store.set_meta("embedding_dim", str(actual_dim))
                        model_checked = True
                    else:
                        did_reset = self.theory_store.ensure_embedding_model(
                            self.embedder.model_name,
                            actual_dim,
                            force_reset=plan.allow_reset,
                        )
                        model_checked = True
                        if did_reset:
                            report.model_reset = True
                            existing = {}
                            for saved_zero in zero_chunk_upserts:
                                self.theory_store.upsert_document(**saved_zero)
                            zero_chunk_upserts.clear()

                if event_cb is not None:
                    event_cb(
                        {
                            "stage": "sync",
                            "substage": "writing_db",
                            "file": rel_path,
                            "file_index": file_idx,
                            "file_total": file_total,
                            "chunks_done": len(chunks),
                            "chunks_total": len(chunks),
                        }
                    )

                _unchanged(file_path, file_stat, file_hash)
                derived_ocr_md, warnings = self._maybe_auto_local_ocr(
                    plan=plan, file_hash=file_hash,
                    page_reviewed=reviewed or bool(prev and not prev.get("native_layout", 1)
                                                   and prev["file_hash"] == file_hash),
                    file_path=file_path,
                    root_dir=self.config.theory_dir,
                    read_only=only_files is not None,
                    page_count=page_count,
                    warnings=warnings,
                    display_name=rel_path,
                    file_index=file_idx,
                    file_total=file_total,
                    event_cb=event_cb,
                )
                if journal:
                    title = journal_index.preferred_title(
                        annotations.get(("", rel_path), {}).get("title"), journal, title, file_path
                    )
                    author = journal["fields"].get("author") or journal_index.fallback_author(author, journal)
                if journal is not None:
                    title, author = journal_index.reviewed_heading(
                        self.studio_store, rel_path, file_hash, title, author)
                upsert_kwargs: dict[str, Any] = {
                    "source_path": source_str,
                    "relative_path": rel_path,
                    "file_hash": file_hash,
                    "index_signature": plan.signature(file_path),
                    "file_mtime": file_stat.st_mtime,
                    "source_stamp": source_stamp(file_stat),
                    "title": title if journal is not None else annotations.get(("", rel_path), {}).get("title") or title,
                    "author": author,
                    "topic": topic,
                    "project": "",
                    "sub_kb": topic,
                    "page_count": page_count,
                    "warnings": warnings,
                    "chunks": chunks,
                    "embeddings": embeddings,
                }
                _unchanged(file_path, file_stat, file_hash)
                page_ocr.write_index(self, "theory", upsert_kwargs, page_guard)
                if chunks:
                    report.note_searchable(rel_path, file_path)
                if not chunks and not model_checked:
                    zero_chunk_upserts.append(upsert_kwargs)
                if batch_meta is not None:
                    report.batched_files.append(batch_meta)

                if derived_ocr_md is not None:
                    d_source = str(derived_ocr_md.resolve())
                    seen_sources.add(d_source)
                    d_rel = normalize_nfc(derived_ocr_md.relative_to(self.config.theory_dir).as_posix())
                    d_hash = plan.ocr_outputs[rel_path][1]
                    d_stat = derived_ocr_md.stat()
                    (
                        d_title, d_author, d_pages, d_warn, d_chunks, d_emb, _, _,
                    ) = self._parse_checked(
                        derived_ocr_md, d_hash,
                        kb_type="theory",
                        display_name=d_rel,
                        file_index=file_idx,
                        file_total=file_total,
                        progress_cb=progress_cb,
                        event_cb=event_cb,
                    )
                    if d_chunks and not model_checked:
                        actual_dim = int(d_emb.shape[1])
                        if pre_reset and not self.theory_store.get_meta("embedding_dim", ""):
                            self.theory_store.set_meta("embedding_dim", str(actual_dim))
                            model_checked = True
                        else:
                            did_reset = self.theory_store.ensure_embedding_model(
                                self.embedder.model_name, actual_dim, force_reset=plan.allow_reset,
                            )
                            model_checked = True
                            if did_reset:
                                report.model_reset = True
                                existing = {}
                                for saved_zero in zero_chunk_upserts:
                                    self.theory_store.upsert_document(**saved_zero)
                                zero_chunk_upserts.clear()
                    _unchanged(derived_ocr_md, d_stat, d_hash)
                    _unchanged(file_path, file_stat, file_hash)
                    self.theory_store.upsert_document(
                        source_path=d_source,
                        relative_path=d_rel,
                        file_hash=d_hash,
                        index_signature=plan.signature(derived_ocr_md),
                        file_mtime=d_stat.st_mtime,
                        source_stamp=source_stamp(d_stat),
                        title=d_title,
                        author=d_author,
                        topic=topic,
                        project="",
                        sub_kb=topic,
                        page_count=d_pages,
                        warnings=d_warn,
                        chunks=d_chunks,
                        embeddings=d_emb,
                    )
                    if d_chunks:
                        report.note_searchable(rel_path, file_path)
                        report.note_searchable(d_rel, derived_ocr_md)
                    eff_warnings, _ = filter_scanned_warnings(upsert_kwargs["warnings"], True)
                    if eff_warnings:
                        report.warnings.append({"file": rel_path, "warnings": eff_warnings})
                elif upsert_kwargs["warnings"]:
                    has_derived = plan.has_derived(file_path, self.config.theory_dir, "")
                    eff_warnings, _ = filter_scanned_warnings(upsert_kwargs["warnings"], has_derived)
                    if eff_warnings:
                        report.warnings.append({"file": rel_path, "warnings": eff_warnings})

                if prev is None:
                    report.added.append(rel_path)
                else:
                    report.updated.append(rel_path)

                self._clear_metadata_probed_on_change(
                    include_parent=only_files is None,
                    kb="theory",
                    project="",
                    root_dir=self.config.theory_dir,
                    file_path=file_path,
                    rel_path=rel_path,
                    prev=prev,
                    file_hash=file_hash,
                )
                if journal is None or not journal_index.refresh(
                    self, file_path, rel_path, file_hash, file_stat, report, extracted=journal
                ):
                    self._auto_fill_doc_annotation(
                        kb="theory", project="", rel_path=rel_path, year=year,
                        author=author, respect_touched=False,
                    )
                self._propagate_derived_metadata(
                    include_parent=only_files is None,
                    kb="theory",
                    project="",
                    root_dir=self.config.theory_dir,
                    file_path=file_path,
                    rel_path=rel_path,
                    year=year,
                    author=author,
                )
            except Exception as exc:
                report.errors.append({"file": rel_path, "error": explain(exc, "index")})
                plan.finished(rel_path, file_hash, file_idx, file_total, False)
                if isinstance(exc, RuntimeError) and "was indexed with model" in str(exc):
                    raise
            else:
                plan.finished(rel_path, file_hash, file_idx, file_total, True)

        # A partial scan cannot infer deletions or finish a library migration.
        if ocr_pair is not None or only_files is not None:
            return report

        for old_source, old_rec in existing.items():
            if old_source not in seen_sources:
                if self.theory_store.delete_document_by_source(old_source):
                    report.deleted.append(str(old_rec["relative_path"]))

        if not report.errors:
            if old_pages:
                self.theory_store.set_meta("physical_page_overlap", "2")
            self.studio_store.prune_automatic_metadata("theory", {"": self.config.theory_dir}, seen_sources)
        return report

    def sync_primary(
        self,
        project: str | None = None,
        force_reindex: bool = False,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
        event_cb: Callable[[dict[str, Any]], None] | None = None,
        *,
        ocr_pair: tuple[Path, Path] | None = None,
        only_files: set[str] | None = None,
        completed_files: dict[str, str] | None = None,
        ocr_outputs: dict[str, tuple[str, str]] | None = None,
    ) -> SyncReport:
        """Incrementally sync project-scoped primary source folders into `primary.db` (serialized).

        Targeted retries take project-prefixed names in report.errors. They
        cannot reset the store, even if the original request was a rebuild.
        When `project` is specified with `force_reindex=True`, only that project's
        documents are rebuilt while all other projects remain untouched — UNLESS the
        global embedding model or vector dimension actually changed, in which case a
        store-wide reset is required and explicitly reported in `report.warnings`.
        """
        if ocr_pair is not None and (force_reindex or not project):
            raise ValueError("批量识别仅限当前资料的增量同步。")
        acquired = self._primary_sync_lock.acquire(blocking=False)
        if not acquired:
            if event_cb is not None:
                event_cb({"stage": "sync", "substage": "queued", "kb": "primary"})
            self._primary_sync_lock.acquire()
        try:
            with writer_lock(self.config.index_dir, "primary", event_cb):
                return self._sync_primary_locked(
                    project=project,
                    force_reindex=force_reindex,
                    progress_cb=progress_cb,
                    event_cb=event_cb,
                    ocr_pair=ocr_pair,
                    only_files=only_files,
                    completed_files=completed_files,
                    ocr_outputs=ocr_outputs,
                )
        finally:
            self._primary_sync_lock.release()

    def _sync_primary_locked(
        self,
        *,
        project: str | None = None,
        force_reindex: bool = False,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
        event_cb: Callable[[dict[str, Any]], None] | None = None,
        ocr_pair: tuple[Path, Path] | None = None,
        only_files: set[str] | None = None,
        completed_files: dict[str, str] | None = None,
        ocr_outputs: dict[str, tuple[str, str]] | None = None,
    ) -> SyncReport:
        self.reload_config_if_changed()
        self.config.ensure_directories()
        report = SyncReport(kb="primary", project=project)
        plan = _SyncPlan(self, report, force_reindex, only_files, completed_files, event_cb, ocr_outputs)
        if only_files is not None and not only_files:
            plan.scanned(0)
            return report

        all_projects = self.config.resolve_primary_projects()
        if project is not None:
            norm_req_proj = normalize_nfc(project)
            matched_key = next(
                (k for k in all_projects if normalize_nfc(k) == norm_req_proj),
                None,
            )
            if matched_key is None:
                if only_files is not None:
                    plan.scanned(0)
                    return report
                raise ValueError(
                    f"Primary project {project!r} not found. "
                    f"Available projects: {list(all_projects.keys())}"
                )
            project = normalize_nfc(matched_key)
            report.project = project
            target_projects = {matched_key: all_projects[matched_key]}
        else:
            target_projects = all_projects

        pre_reset, model_checked = self._preflight_embedding_model(
            self.primary_store,
            force_reindex=plan.allow_reset,
            report=report,
            scoped_project=project,
        )

        existing = (
            {} if pre_reset else self.primary_store.get_indexed_documents(project=project, with_settings=True)
        )
        annotations = _normalize_annotations_map(
            self.studio_store.list_annotations("primary", project)
        )
        seen_sources: set[str] = set()
        broken = self.primary_store.incomplete_documents() if existing else frozenset()
        origins = self.studio_store.material_origins("primary", project)
        changes = []
        unavailable_projects: set[str] = set()
        dirty_items: list[
            tuple[Path, Path, str, str, str, str, str, str, os.stat_result, dict[str, Any] | None]
        ] = []
        zero_chunk_upserts: list[dict[str, Any]] = []

        selected_projects = {name.partition("/")[0] for name in plan.pending or ()}
        for raw_proj_name, proj_dir in target_projects.items():
            proj_name = normalize_nfc(raw_proj_name)
            if only_files is not None and proj_name not in selected_projects:
                continue
            if not proj_dir.exists() or not proj_dir.is_dir():
                unavailable_projects.add(proj_name)
                report.warnings.append(
                    {
                        "file": f"[{proj_name}]",
                        "warnings": ["挂载目录不可用。请检查硬盘连接后再同步，已有索引已保留。"],
                    }
                )
                continue

            archived = self.studio_store.archived_review_paths(proj_name)
            old_pages = self.primary_store.get_meta("physical_page_overlap:" + proj_name) != "2"
            for file_path in iter_indexable_files(proj_dir):
                if ocr_pair is not None and not _selected_ocr_file(file_path, ocr_pair):
                    continue
                rel_path = normalize_nfc(file_path.relative_to(proj_dir).as_posix())
                display_name = f"{proj_name}/{rel_path}"
                if not plan.select(display_name):
                    continue
                if not _lineage_ok(file_path, proj_dir, proj_name, self.primary_store, report,
                                   retry=only_files is not None):
                    continue
                source_str = str(file_path.resolve())
                seen_sources.add(source_str)
                rel_parent = file_path.relative_to(proj_dir).parent
                sub_kb = "" if str(rel_parent) == "." else normalize_nfc(rel_parent.as_posix())

                try:
                    file_hash = compute_file_sha256(file_path)
                    file_stat = file_path.stat()
                    plan.check_ocr(display_name, file_path, file_hash)
                except (OSError, InputProblem) as exc:
                    report.errors.append({"file": display_name, "error": explain(exc, "index")})
                    continue

                prev = existing.get(source_str)
                self._track_material("primary", proj_name, rel_path, proj_dir, file_stat,
                                     file_hash, prev, annotations, origins, changes, report)
                if rel_path in archived and self.studio_store.restore_review(proj_name, rel_path, file_hash):
                    annotations[(proj_name, rel_path)] = self.studio_store.get_annotation("primary", rel_path, proj_name)
                imported_title = annotations.get((proj_name, rel_path), {}).get("title")
                if (
                    prev is not None
                    and prev["project"] == proj_name
                    and prev.get("sub_kb", "") == sub_kb
                    and prev["relative_path"] == rel_path
                    and (not imported_title or prev["title"] == imported_title)
                    and plan.reusable(prev, file_path, display_name, file_hash, old_pages, broken, existing)
                ):
                    if prev.get("source_stamp") != source_stamp(file_stat):
                        self.primary_store.update_document_mtime(source_str, file_stat.st_mtime, source_stamp(file_stat))
                    self._maybe_backfill_front_metadata(
                        include_parent=only_files is None,
                        kb="primary",
                        project=proj_name,
                        root_dir=proj_dir,
                        file_path=file_path,
                        rel_path=rel_path,
                    )
                    if prev["chunk_count"]:
                        report.note_searchable(display_name, file_path)
                    report.skipped += 1
                    continue

                dirty_items.append(
                    (
                        file_path,
                        proj_dir,
                        source_str,
                        rel_path,
                        proj_name,
                        sub_kb,
                        display_name,
                        file_hash,
                        file_stat,
                        prev,
                    )
                )

        self.studio_store.record_origins(report.kb, changes, self.config)
        file_total = len(dirty_items)
        plan.scanned(file_total, (item[6] for item in dirty_items))

        for file_idx, (
            file_path,
            item_proj_dir,
            source_str,
            rel_path,
            proj_name,
            sub_kb,
            display_name,
            file_hash,
            file_stat,
            prev,
        ) in enumerate(dirty_items, 1):
            try:
                (
                    title,
                    author,
                    page_count,
                    warnings,
                    chunks,
                    embeddings,
                    batch_meta,
                    year,
                ) = self._parse_checked(
                    file_path, file_hash,
                    kb_type="primary",
                    previous=None if force_reindex else prev,
                    display_name=display_name,
                    file_index=file_idx,
                    file_total=file_total,
                    progress_cb=progress_cb,
                    event_cb=event_cb,
                )
                reviewed = False
                page_guard = None
                if file_path.suffix.lower() == ".pdf":
                    warnings, embeddings, reviewed, page_guard = page_ocr.restore(
                        self, "primary", proj_name, rel_path, file_path, file_hash, page_count, warnings, chunks, embeddings
                    )
                if chunks and not model_checked:
                    actual_dim = int(embeddings.shape[1])
                    if pre_reset and not self.primary_store.get_meta("embedding_dim", ""):
                        self.primary_store.set_meta("embedding_dim", str(actual_dim))
                        model_checked = True
                    else:
                        did_reset = self.primary_store.ensure_embedding_model(
                            self.embedder.model_name,
                            actual_dim,
                            force_reset=plan.allow_reset,
                        )
                        model_checked = True
                        if did_reset:
                            report.model_reset = True
                            existing = {}
                            if project is not None:
                                report.warnings.append(
                                    {
                                        "file": f"[{project}]",
                                        "warnings": [
                                            "检索模型已更换，已完成库级重置。请同步其他项目，恢复其检索功能。"
                                        ],
                                    }
                                )
                            for saved_zero in zero_chunk_upserts:
                                self.primary_store.upsert_document(**saved_zero)
                            zero_chunk_upserts.clear()

                if event_cb is not None:
                    event_cb(
                        {
                            "stage": "sync",
                            "substage": "writing_db",
                            "file": display_name,
                            "file_index": file_idx,
                            "file_total": file_total,
                            "chunks_done": len(chunks),
                            "chunks_total": len(chunks),
                        }
                    )

                _unchanged(file_path, file_stat, file_hash)
                derived_ocr_md, warnings = self._maybe_auto_local_ocr(
                    plan=plan, file_hash=file_hash,
                    page_reviewed=reviewed or bool(prev and not prev.get("native_layout", 1)
                                                   and prev["file_hash"] == file_hash),
                    file_path=file_path,
                    root_dir=item_proj_dir,
                    source_project=proj_name,
                    read_only=only_files is not None or self.config.has_mounted_name(proj_name),
                    page_count=page_count,
                    warnings=warnings,
                    display_name=display_name,
                    file_index=file_idx,
                    file_total=file_total,
                    event_cb=event_cb,
                )
                upsert_kwargs = {
                    "source_path": source_str,
                    "relative_path": rel_path,
                    "file_hash": file_hash,
                    "index_signature": plan.signature(file_path),
                    "file_mtime": file_stat.st_mtime,
                    "source_stamp": source_stamp(file_stat),
                    "title": annotations.get((proj_name, rel_path), {}).get("title") or title,
                    "author": author,
                    "topic": "",
                    "project": proj_name,
                    "sub_kb": sub_kb,
                    "page_count": page_count,
                    "warnings": warnings,
                    "chunks": chunks,
                    "embeddings": embeddings,
                }
                _unchanged(file_path, file_stat, file_hash)
                page_ocr.write_index(self, "primary", upsert_kwargs, page_guard)
                if chunks:
                    report.note_searchable(display_name, file_path)
                if not chunks and not model_checked:
                    zero_chunk_upserts.append(upsert_kwargs)
                if batch_meta is not None:
                    report.batched_files.append(batch_meta)

                if derived_ocr_md is not None:
                    d_source = str(derived_ocr_md.resolve())
                    seen_sources.add(d_source)
                    d_rel = normalize_nfc(derived_ocr_md.relative_to(item_proj_dir).as_posix())
                    d_display = f"{proj_name}/{d_rel}"
                    d_hash = plan.ocr_outputs[display_name][1]
                    d_stat = derived_ocr_md.stat()
                    (
                        d_title, d_author, d_pages, d_warn, d_chunks, d_emb, _, _,
                    ) = self._parse_checked(
                        derived_ocr_md, d_hash,
                        kb_type="primary",
                        display_name=d_display,
                        file_index=file_idx,
                        file_total=file_total,
                        progress_cb=progress_cb,
                        event_cb=event_cb,
                    )
                    if d_chunks and not model_checked:
                        actual_dim = int(d_emb.shape[1])
                        if pre_reset and not self.primary_store.get_meta("embedding_dim", ""):
                            self.primary_store.set_meta("embedding_dim", str(actual_dim))
                            model_checked = True
                        else:
                            did_reset = self.primary_store.ensure_embedding_model(
                                self.embedder.model_name, actual_dim, force_reset=plan.allow_reset,
                            )
                            model_checked = True
                            if did_reset:
                                report.model_reset = True
                                existing = {}
                                for saved_zero in zero_chunk_upserts:
                                    self.primary_store.upsert_document(**saved_zero)
                                zero_chunk_upserts.clear()
                    _unchanged(derived_ocr_md, d_stat, d_hash)
                    _unchanged(file_path, file_stat, file_hash)
                    self.primary_store.upsert_document(
                        source_path=d_source,
                        relative_path=d_rel,
                        file_hash=d_hash,
                        index_signature=plan.signature(derived_ocr_md),
                        file_mtime=d_stat.st_mtime,
                        source_stamp=source_stamp(d_stat),
                        title=d_title,
                        author=d_author,
                        topic="",
                        project=proj_name,
                        sub_kb=sub_kb,
                        page_count=d_pages,
                        warnings=d_warn,
                        chunks=d_chunks,
                        embeddings=d_emb,
                    )
                    if d_chunks:
                        report.note_searchable(display_name, file_path)
                        report.note_searchable(d_display, derived_ocr_md)
                    eff_warnings, _ = filter_scanned_warnings(upsert_kwargs["warnings"], True)
                    if eff_warnings:
                        report.warnings.append({"file": display_name, "warnings": eff_warnings})
                elif upsert_kwargs["warnings"]:
                    has_derived = plan.has_derived(file_path, item_proj_dir, proj_name)
                    eff_warnings, _ = filter_scanned_warnings(upsert_kwargs["warnings"], has_derived)
                    if eff_warnings:
                        report.warnings.append({"file": display_name, "warnings": eff_warnings})

                if prev is None:
                    report.added.append(display_name)
                else:
                    report.updated.append(display_name)

                self._clear_metadata_probed_on_change(
                    include_parent=only_files is None,
                    kb="primary",
                    project=proj_name,
                    root_dir=item_proj_dir,
                    file_path=file_path,
                    rel_path=rel_path,
                    prev=prev,
                    file_hash=file_hash,
                )
                self._auto_fill_doc_annotation(
                    kb="primary",
                    project=proj_name,
                    rel_path=rel_path,
                    year=year,
                    author=author,
                    respect_touched=False,
                )
                self._propagate_derived_metadata(
                    include_parent=only_files is None,
                    kb="primary",
                    project=proj_name,
                    root_dir=item_proj_dir,
                    file_path=file_path,
                    rel_path=rel_path,
                    year=year,
                    author=author,
                )
            except Exception as exc:
                report.errors.append({"file": display_name, "error": explain(exc, "index")})
                plan.finished(display_name, file_hash, file_idx, file_total, False)
                if isinstance(exc, RuntimeError) and "was indexed with model" in str(exc):
                    raise
            else:
                plan.finished(display_name, file_hash, file_idx, file_total, True)

        # A partial scan cannot infer deletions or finish a library migration.
        if ocr_pair is not None or only_files is not None:
            return report

        for old_source, old_rec in existing.items():
            if old_rec.get("project") in unavailable_projects:
                continue
            if old_source not in seen_sources:
                if self.primary_store.delete_document_by_source(old_source):
                    report.deleted.append(
                        f"{old_rec['project']}/{old_rec['relative_path']}"
                    )

        if not report.errors:
            scanned = {normalize_nfc(name): root for name, root in target_projects.items()
                       if normalize_nfc(name) not in unavailable_projects}
            for name in scanned:
                marker = "physical_page_overlap:" + name
                if self.primary_store.get_meta(marker) != "2":
                    self.primary_store.set_meta(marker, "2")
            self.studio_store.prune_automatic_metadata("primary", scanned, seen_sources)
            if project is None and not unavailable_projects:
                self.reload_config_if_changed()
                self.studio_store.prune_unused_templates(
                    self.config.primary_dir, set(all_projects) | set(self.config.resolve_primary_projects())
                )
        return report

    # ------------------------------------------------------------------
    # Search (Enhanced with sub_kb, tag, clean_status, rerank)
    # ------------------------------------------------------------------
    def _apply_rerank(
        self, query, hits, top_k, progress_cb=None, *, mode="hybrid", preview=None, cancelled=None,
        stats=None, reserve=None, followups=None, evidence_query="",
    ):
        check = _stop_check(cancelled)
        check()
        if not hits or not query.strip():
            return hits[:top_k]
        if preview:
            preview(evidence_order.prefer_evidence(evidence_query, hits)[:top_k])
        check()
        pools = by_library(hits)
        model = self.reranker
        model_query = (model.model_name, digest(query))
        total = len(hits)
        done = cached = 0

        def progress():
            if progress_cb:
                progress_cb(dict(stage="search", substage="reranking", done=done, total=total,
                                 expanded=total > len(hits)))

        def loading(evt):
            if progress_cb and evt.get("event") == "reranker_loading":
                progress_cb(dict(stage="search", substage="reranker_loading", model=model.model_name))

        def compute(group):
            raw = _call_rerank_score(model, query, [h.content for h in group], progress_cb=loading)
            values = tuple(round(float(x), 4) for x in raw)
            if len(values) != len(group):
                raise ValueError("精排返回的片段数不完整，请重新检索。")
            return values

        def score(pool):
            nonlocal done, cached
            for group in batches(pool):
                check()
                key = batch_key(model_query, group)
                values, reused = self._scores.get_or_compute(
                    key, model, lambda: compute(group), check if cancelled is not None else None,
                )
                if reused:
                    cached += len(group)
                for hit, value in zip(group, values, strict=True):
                    hit.rerank_score = value
                done += len(group)
                if done < total:
                    progress()

        progress()
        for pool in pools.values():
            score(pool)
        check()
        # Score any additional evidence separately, without changing the batches
        # of the original candidates or exposing another project to the search.
        additions = {kb: extra for kb, extra in by_library(reserve or []).items()
                     if needs_more(model.model_name, mode, pools.get(kb))}
        if additions:
            total += sum(map(len, additions.values()))
            progress()
            for extra in additions.values():
                score(extra)
            admit_supplements(pools, additions)
        check()
        focused = []
        weak = (followups and model.model_name == DEFAULT_RERANKER_MODEL
                and mode in {"hybrid", "semantic"}
                and max(h.rerank_score for h in hits + (reserve or [])
                        if h.rerank_score is not None) < FOCUS_CUTOFF)
        if weak:
            for kb, recall in followups.items():
                previous = [h for h in hits if h.kb == kb] + additions.get(kb, [])
                if len(previous) < 50:  # Entire eligible collection already scored.
                    continue
                check()
                extra = recall(previous, check)
                check()
                if extra:
                    total += len(extra)
                    progress()
                    score(extra)
                    focused.extend(extra)
        check()
        progress()
        if stats is not None:
            stats.update(rerank_candidates=total, cached_scores=cached, expanded_candidates=total - len(hits),
                         focused_candidates=len(focused))
        cfg = getattr(self, "config", None)
        priority_cfg = cfg.retrieval.primary_priority if cfg is not None else None
        studio = getattr(self, "studio_store", None)
        cleaned_keys = (
            studio.cleaned_primary_keys()
            if (studio is not None and priority_cfg is not None and priority_cfg.enabled and "primary" in pools)
            else None
        )
        if weak:
            result = finish_weak(
                combine(
                    pools,
                    len(hits) + len(reserve or []),
                    priority_cfg=priority_cfg,
                    cleaned_keys=cleaned_keys,
                ),
                focused,
                top_k,
                mode,
                priority_cfg=priority_cfg,
                cleaned_keys=cleaned_keys,
                evidence_query=evidence_query,
                stats=stats,
            )
            return result
        ranked = combine(
            pools,
            max(5, top_k) if evidence_query else top_k,
            priority_cfg=priority_cfg,
            cleaned_keys=cleaned_keys,
        )
        return evidence_order.prefer_evidence(evidence_query, ranked, stats)[:top_k]

    def _focus_callback(self, search, query, q_vec, mode, **filters):
        # Use the same filters and the same original/confirmed choice. No
        # generated query, external model or new persisted index is involved.
        def recall(previous, check):
            def encode(part):
                return self._compute_query_vec_with_progress(part, "semantic", None, check=check)[0]
            return recall_focus(search, query, q_vec, mode, previous, encode, check, **filters)
        return recall

    def _compute_query_vec_with_progress(
        self,
        query: str,
        mode: str,
        progress_cb: Callable[[dict[str, Any]], None] | None,
        *,
        check=None,
        prefetch=False,
    ) -> tuple[np.ndarray | None, float]:
        if mode not in {"hybrid", "semantic"} or not query.strip():
            return None, 0.0
        t0 = time.perf_counter()
        if progress_cb is not None:
            progress_cb(
                {
                    "stage": "search",
                    "substage": "query_embedding",
                    "model": self.embedder.model_name,
                }
            )

        def _on_q_emb(evt: dict[str, Any]) -> None:
            if progress_cb is not None and evt.get("event") == "model_loading":
                progress_cb(
                    {
                        "stage": "search",
                        "substage": "embed_loading",
                        "model": evt.get("model", ""),
                    }
                )

        embedder = self.embedder
        key = embedder.model_name, digest(query)
        def compute():
            if prefetch and type(self.reranker) is LocalReranker and not self.reranker.is_loaded and prefetch():
                from paper_rag.model_loading import prefetch_reranker
                prefetch_reranker(embedder, self.reranker)
            return _call_embed_query(embedder, query, progress_cb=_on_q_emb).copy()

        q_vec, _ = self._vectors.get_or_compute(key, embedder, compute, check)
        return q_vec.copy(), (time.perf_counter() - t0) * 1000.0

    @foreground
    def search_theory(
        self,
        query: str,
        *,
        source_keys: set[tuple[str, str]] | None = None,
        top_k: int = 6,
        topic: str | None = None,
        doc_filter: str | None = None,
        exclude_doc_filter: str | None = None,
        tag: str | None = None,
        mode: str = "hybrid",
        exact_phrase: str | None = None,
        rerank: bool | None = None,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
        timing_out: dict[str, Any] | None = None,
        preview=None,
        cancelled=None,
        reserve=None,
        followups=None,
        defer_evidence=False,
    ) -> list[SearchHit]:
        validate_query(query, exact_phrase)
        t_all = time.perf_counter()
        self.reload_config_if_changed()
        top_k = max(1, min(int(top_k), 50))
        topic = normalize_nfc(topic) if topic else topic
        doc_filter = normalize_nfc(doc_filter) if doc_filter else doc_filter
        allowed_keys: set[tuple[str, str]] | None = None
        if tag:
            allowed_keys = _expand_pdf_derived_keys(
                self.studio_store.filter_matching_paths(
                    kb="theory",
                    project="",
                    tag=tag,
                )
            )
        use_rerank = (
            self.config.reranker.enabled if rerank is None else bool(rerank)
        ) and bool(query.strip())
        fetch_k = (
            recall_size(top_k, self.config.reranker.candidate_multiplier)
            if use_rerank
            else top_k
        )

        question = evidence_order.question(
            query, exact_phrase, doc_filter, self.config.retrieval.prefer_evidence
        ) if not defer_evidence and reserve is None and followups is None else ""
        if use_rerank:
            reserve, followups = [], {}
        elif question:
            fetch_k = max(fetch_k, 5)
        if source_keys is not None:
            allowed_keys = source_keys if allowed_keys is None else allowed_keys & source_keys
        q_vec, embed_ms = self._compute_query_vec_with_progress(
            query, mode, progress_cb, check=_stop_check(cancelled) if cancelled is not None else None,
            prefetch=reserve is not None and not exact_phrase and
                     (lambda: self.theory_store.has_candidates(
                         topic=topic, doc_filter=doc_filter, exclude_doc_filter=exclude_doc_filter,
                         allowed_doc_keys=allowed_keys)),
        )
        if progress_cb is not None:
            progress_cb({"stage": "search", "substage": "hybrid_recall", "kb": "theory"})
        t_rec = time.perf_counter()
        search = self.theory_store.search
        filters = dict(
            topic=topic,
            doc_filter=doc_filter,
            exclude_doc_filter=exclude_doc_filter,
            exact_phrase=exact_phrase,
            allowed_doc_keys=allowed_keys,
        )
        hits = search(
            query=query, embedder=self.embedder if mode != "keyword" else None,
            top_k=fetch_k, mode=mode, query_vec=q_vec, reserve=reserve, **filters,
        )
        if (followups is not None and q_vec is not None and not exact_phrase
                and self.embedder.model_name == DEFAULT_QWEN3_MODEL):
            followups["theory"] = self._focus_callback(search, query, q_vec, mode, **filters)
        recall_ms = (time.perf_counter() - t_rec) * 1000.0

        rerank_ms = 0.0
        candidates = len(hits)
        if use_rerank and hits:
            t_rr = time.perf_counter()
            out_hits = self._apply_rerank(
                query, hits, top_k, progress_cb, reserve=reserve, mode=mode, followups=followups,
                preview=preview, cancelled=cancelled, stats=timing_out, evidence_query=question)
            rerank_ms = (time.perf_counter() - t_rr) * 1000.0
        else:
            out_hits = evidence_order.prefer_evidence(question, hits, timing_out)[:top_k]

        if timing_out is not None:
            timing_out.update(
                {
                    "embed_ms": round(embed_ms, 1),
                    "recall_ms": round(recall_ms, 1),
                    "rerank_ms": round(rerank_ms, 1),
                    "candidates": candidates,
                    "total_ms": round((time.perf_counter() - t_all) * 1000.0, 1),
                }
            )
        return out_hits

    @foreground
    def search_primary(
        self,
        query: str,
        *,
        source_keys: set[tuple[str, str]] | None = None,
        project: str | None = None,
        sub_kb: str | None = None,
        top_k: int = 6,
        doc_filter: str | None = None,
        exclude_doc_filter: str | None = None,
        tag: str | None = None,
        clean_status: str | None = None,
        mode: str = "hybrid",
        exact_phrase: str | None = None,
        rerank: bool | None = None,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
        review_index=None,
        draft_scope: str = "exclude",
        timing_out: dict[str, Any] | None = None,
        preview=None,
        cancelled=None,
        reserve=None,
        followups=None,
        defer_evidence=False,
    ) -> list[SearchHit]:
        validate_query(query, exact_phrase)
        t_all = time.perf_counter()
        self.reload_config_if_changed()
        top_k = max(1, min(int(top_k), 50))
        self.config.resolve_primary_projects()
        project = normalize_nfc(project) if project else None
        sub_kb = normalize_nfc(sub_kb) if sub_kb else sub_kb
        doc_filter = normalize_nfc(doc_filter) if doc_filter else doc_filter
        allowed_keys: set[tuple[str, str]] | None = None
        if tag or clean_status:
            allowed_keys = _expand_pdf_derived_keys(
                self.studio_store.filter_matching_paths(
                    kb="primary",
                    project=project,
                    tag=tag,
                    clean_status=clean_status,
                )
            )
        if clean_status == "verified" and not tag:
            allowed_keys.update((d["project"], d["relative_path"])
                                for d in self.primary_store.get_indexed_documents(project).values()
                                if is_policy_path(d["relative_path"]))
        priority_cfg = self.config.retrieval.primary_priority
        use_rerank = (
            self.config.reranker.enabled if rerank is None else bool(rerank)
        ) and bool(query.strip())
        defer_to_rerank = use_rerank or reserve is not None or followups is not None
        fetch_k = (
            recall_size(top_k, self.config.reranker.candidate_multiplier)
            if use_rerank
            else (
                top_k
                if defer_to_rerank
                else (min(50, max(top_k * 2, top_k)) if priority_cfg.enabled else top_k)
            )
        )

        question = evidence_order.question(
            query, exact_phrase, doc_filter, self.config.retrieval.prefer_evidence
        ) if not defer_evidence and reserve is None and followups is None else ""
        if use_rerank:
            reserve, followups = [], {}
        elif question:
            fetch_k = max(fetch_k, 5)
        if source_keys is not None:
            allowed_keys = source_keys if allowed_keys is None else allowed_keys & source_keys
        eligible, drafts, excluded = source_roles.selection(self, project, sub_kb, draft_scope)
        if timing_out is not None and excluded:
            timing_out["drafts_excluded"] = True
        if eligible is not None:
            allowed_keys = eligible if allowed_keys is None else allowed_keys & eligible
        if eligible is not None and not allowed_keys:
            return []
        q_vec, embed_ms = self._compute_query_vec_with_progress(
            query, mode, progress_cb, check=_stop_check(cancelled) if cancelled is not None else None,
            prefetch=defer_to_rerank and not exact_phrase and
                     (lambda: self.primary_store.has_candidates(
                         project=project, sub_kb=sub_kb, doc_filter=doc_filter,
                         exclude_doc_filter=exclude_doc_filter, allowed_doc_keys=allowed_keys)),
        )
        if progress_cb is not None:
            progress_cb({"stage": "search", "substage": "hybrid_recall", "kb": "primary"})
        t_rec = time.perf_counter()
        run = (review_index or self.primary_store).search
        def search(**options):
            group = run(**options)
            if drafts:
                for hit in [*group, *(options.get("reserve") or ())]:
                    if hit.kb == "primary":
                        hit.draft_basis = drafts.get((hit.project, hit.relative_path), "")
            return group
        filters = dict(
            project=project,
            sub_kb=sub_kb,
            doc_filter=doc_filter,
            exclude_doc_filter=exclude_doc_filter,
            exact_phrase=exact_phrase,
            allowed_doc_keys=allowed_keys,
        )
        hits = search(
            query=query, embedder=self.embedder if mode != "keyword" else None,
            top_k=fetch_k, mode=mode, query_vec=q_vec, reserve=reserve, **filters,
        )
        if (followups is not None and q_vec is not None and not exact_phrase
                and self.embedder.model_name == DEFAULT_QWEN3_MODEL):
            followups["primary"] = self._focus_callback(search, query, q_vec, mode, **filters)
        recall_ms = (time.perf_counter() - t_rec) * 1000.0

        rerank_ms = 0.0
        candidates = len(hits)
        if use_rerank and hits:
            t_rr = time.perf_counter()
            out_hits = self._apply_rerank(
                query, hits, top_k, progress_cb, reserve=reserve, mode=mode, followups=followups,
                preview=preview, cancelled=cancelled, stats=timing_out, evidence_query=question)
            rerank_ms = (time.perf_counter() - t_rr) * 1000.0
        else:
            if not defer_to_rerank and priority_cfg.enabled and hits:
                cleaned_keys = self.studio_store.cleaned_primary_keys(project=project)
                hits = rank_primary_hits(hits, priority_cfg, cleaned_keys, mode=mode)
            out_hits = evidence_order.prefer_evidence(question, hits, timing_out)[:top_k]

        if timing_out is not None:
            timing_out.update(
                {
                    "embed_ms": round(embed_ms, 1),
                    "recall_ms": round(recall_ms, 1),
                    "rerank_ms": round(rerank_ms, 1),
                    "candidates": candidates,
                    "total_ms": round((time.perf_counter() - t_all) * 1000.0, 1),
                }
            )
        source_roles.verify_hits(self.studio_store,out_hits)
        return out_hits

    # ------------------------------------------------------------------
    # Live Filesystem + Index Merged Inventory (for Studio UI & MCP Overview)
    # ------------------------------------------------------------------
    def _build_file_records(
        self,
        *,
        kb: str,
        root_dir: Path,
        project: str,
        indexed_by_source: dict[str, dict[str, Any]],
        annotations: dict[tuple[str, str], dict[str, Any]],
        scoped_health: bool = False,
    ) -> tuple[list[dict[str, Any]], int]:
        records: list[dict[str, Any]] = []
        seen_sources: set[str] = set()
        pending: set[str] = set()
        broken = (
            self.get_store(kb).incomplete_documents(project=project if scoped_health else None)
            if indexed_by_source
            else frozenset()
        )
        norm_annotations = _normalize_annotations_map(annotations)
        norm_project = normalize_nfc(project)

        files = [(p, str(p.resolve())) for p in iter_indexable_files(root_dir)]
        # Include removed sources when counting pending deletions. Prefer the
        # literal .pdf when two case-distinct PDFs exist on a case-sensitive disk.
        pdfs = {}
        for src in indexed_by_source:
            if src.lower().endswith(".pdf"):
                pdfs[src[:-4]] = src
        live_pdfs = {src for _, src in files if src.lower().endswith(".pdf")}
        for src in sorted(live_pdfs):
            if src.endswith(".pdf") or pdfs.get(src[:-4]) not in live_pdfs:
                pdfs[src[:-4]] = src
        if files:
            primary_items: list[tuple[Path, str, Any, dict[str, Any] | None, str]] = []
            companions_by_pdf: dict[str, list[tuple[Path, str, dict[str, Any] | None]]] = {}

            for file_path, src in files:
                seen_sources.add(src)
                stat = file_path.stat()
                idx_rec = indexed_by_source.get(src)

                if idx_rec is None:
                    sync_status = "pending_new"
                elif not idx_rec.get("native_layout", 1) or idx_rec["doc_id"] in broken:
                    sync_status = "pending_modified"
                elif (idx_rec.get("source_stamp") != source_stamp(stat)
                      if idx_rec.get("source_stamp") else float(idx_rec["file_mtime"]) != stat.st_mtime):
                    sync_status = "pending_modified"
                else:
                    sync_status = "synced"

                logical = _logical_file(src, pdfs)
                if sync_status != "synced":
                    pending.add(logical)
                if logical != src and logical in live_pdfs:
                    companions_by_pdf.setdefault(logical, []).append(
                        (file_path, sync_status, idx_rec)
                    )
                else:
                    primary_items.append((file_path, src, stat, idx_rec, sync_status))

            for file_path, src, stat, idx_rec, sync_status in primary_items:
                rel = normalize_nfc(file_path.relative_to(root_dir).as_posix())
                rel_parent = file_path.relative_to(root_dir).parent
                sub_kb = "" if str(rel_parent) == "." else normalize_nfc(rel_parent.as_posix())

                ann = norm_annotations.get(
                    (norm_project, rel),
                    {
                        "year_or_date": "",
                        "author_or_role": "",
                        "tags": [],
                        "clean_status": "raw",
                        "note": "",
                    },
                )
                raw_warnings = (
                    json.loads(str(idx_rec["warnings_json"]))
                    if (idx_rec and idx_rec.get("warnings_json"))
                    else []
                )
                if idx_rec and not idx_rec.get("native_layout", 1):
                    raw_warnings.append("这份 PDF 的版面索引待更新。请关闭旧版工作台和旧版助手连接，再运行增量同步。")
                elif idx_rec and idx_rec["doc_id"] in broken:
                    raw_warnings.append("检索索引不完整，请运行增量同步以修复此文档。")
                derived_rel = (
                    find_valid_derived_text(file_path, root_dir, self.get_store(kb), norm_project)
                    if file_path.suffix.lower() == ".pdf"
                    else None
                )
                derived_kind = (
                    "oxr"
                    if (derived_rel and derived_rel.lower().endswith(".oxr.md"))
                    else "ocr"
                    if (derived_rel and derived_rel.lower().endswith(".ocr.md"))
                    else ""
                )

                pdf_chunks = int(idx_rec["chunk_count"]) if idx_rec and idx_rec.get("native_layout", 1) else 0
                derived_chunks = 0
                effective_sync_status = sync_status
                companions = companions_by_pdf.get(src, [])
                if companions:
                    chosen_comp = companions[0]
                    if derived_rel:
                        for comp in companions:
                            if normalize_nfc(comp[0].relative_to(root_dir).as_posix()) == derived_rel:
                                chosen_comp = comp
                                break
                    if chosen_comp[2] is not None:
                        derived_chunks = int(chosen_comp[2]["chunk_count"])
                    if effective_sync_status == "synced" and any(
                        c_status != "synced" for _, c_status, _ in companions
                    ):
                        effective_sync_status = "pending_modified"

                warnings, suppressed_warnings = filter_scanned_warnings(
                    raw_warnings, bool(derived_rel)
                )
                pending_pages = page_ocr.warned_pages(warnings, idx_rec["page_count"] if idx_rec else 0)
                drafts = 0
                if idx_rec and ann.get("page_revision") and file_path.suffix.lower() == ".pdf" and sync_status == "synced":
                    saved = page_ocr.record(
                        self.studio_store.page_ocr_record(kb, norm_project, rel), idx_rec["file_hash"])
                    if saved:
                        summary = page_ocr.review_summary(saved, pending_pages, idx_rec["page_count"])
                        drafts = summary.get("drafts", 0)
                        pending_pages = max(0, summary["total"] - summary["done"] - summary["ignored"] - drafts)
                display_title = ann.get("title") or (str(idx_rec["title"]) if idx_rec else file_path.stem)
                display_author = ann.get("author_or_role") or ""
                if kb == "theory" and idx_rec and file_path.suffix.lower() == ".pdf":
                    display_title = journal_index.preferred_title(display_title, None, idx_rec["title"], file_path)
                    if journal_index.is_placeholder(display_author):
                        display_author = ""
                records.append(
                    {
                        "kb": kb,
                        "project": project,
                        "sub_kb": sub_kb,
                        "relative_path": rel,
                        "filename": file_path.name,
                        "extension": file_path.suffix.lower(),
                        "source_path": src,
                        "size_bytes": stat.st_size,
                        "mtime": stat.st_mtime,
                        "sync_status": effective_sync_status,
                        "doc_id": int(idx_rec["doc_id"]) if idx_rec else None,
                        "title": display_title,
                        "author": (
                            display_author
                            or (clean_author_metadata(str(idx_rec["author"])) if idx_rec else "")
                        ),
                        "page_count": int(idx_rec["page_count"]) if idx_rec else 0,
                        "chunk_count": pdf_chunks if pdf_chunks > 0 else derived_chunks,
                        "derived_chunk_count": derived_chunks,
                        "ocr_pending_pages": pending_pages,
                        "ocr_draft_pages": drafts,
                        "warning_kind": document_issue(warnings)[0],
                        "warnings": document_issue(warnings)[1],
                        "suppressed_warnings": document_issue(suppressed_warnings)[1],
                        "has_warning": bool(warnings),
                        "derived_text_rel_path": derived_rel,
                        "derived_text_kind": derived_kind,
                        "page_revision": ann.get("page_revision", ""),
                        "year_or_date": ann["year_or_date"],
                        "author_or_role": ann["author_or_role"],
                        "tags": ann["tags"],
                        "draft_label": (source_roles.LABELS.get(source_roles.basis(rel, ann), "")
                                        if kb == "primary" else ""),
                        "clean_status": "verified" if kb == "primary" and is_policy_path(rel) else ann["clean_status"],
                        "material_kind": ann.get("material_kind", ""),
                        "has_ai_summary": bool((ann.get("ai_summary") or "").strip()),
                        "note": ann["note"],
                    }
                )

        # Detect deleted files still lingering in SQLite index
        for src in indexed_by_source:
            if src not in seen_sources:
                pending.add(_logical_file(src, pdfs))
        for item in records:
            if item["sync_status"] == "synced" and _logical_file(item["source_path"], pdfs) in pending:
                item["sync_status"] = "pending_modified"
        return records, len(pending)

    def get_studio_overview(self, *, include_ocr=False, project=None) -> dict[str, Any]:
        """Return live hierarchy, optionally limited to one project and the theory library."""
        self.reload_config_if_changed()
        if project is None:
            self.config.ensure_directories()
        else:
            wanted = normalize_nfc(project.strip())
            project = next(
                (key for key in self.config.resolve_primary_projects() if normalize_nfc(key) == wanted), None
            )
            if not project:
                raise InputProblem("未找到指定的一手资料项目，请先核对 project。")

        # --- 1. Theory KB ---
        t_indexed = self.theory_store.get_indexed_documents()
        t_anns = self.studio_store.list_annotations("theory", project="")
        t_files, t_pending = self._build_file_records(
            kb="theory",
            root_dir=self.config.theory_dir,
            project="",
            indexed_by_source=t_indexed,
            annotations=t_anns,
        )
        # Only the local Studio needs per-document counters for its task banner.
        # Keep file names, drafts and identifiers out of the MCP overview.
        ocr_items = []

        def collect_ocr(files):
            ocr_items.extend(
                {key: f[key] for key in ("kb", "project", "doc_id", "ocr_pending_pages", "ocr_draft_pages")}
                for f in files if f["doc_id"] and f["warning_kind"] == "扫描件"
                and f["sync_status"] == "synced" and not f["derived_text_rel_path"]
            )

        if include_ocr:
            collect_ocr(t_files)
        t_settings = {
            s["sub_kb"]: s
            for s in self.studio_store.list_sub_kb_settings(kb="theory", project="")
        }
        t_gaps = self.studio_store.list_gaps(kb="theory", project="")
        t_dirs = _discover_sub_kb_dirs(self.config.theory_dir, max_depth=2)
        t_sub_names = sorted(
            set(t_dirs) | {f["sub_kb"] for f in t_files if f["sub_kb"]}
        )

        theory_sub_kbs: list[dict[str, Any]] = []
        for sub in t_sub_names:
            direct_and_nested = [
                f
                for f in t_files
                if f["sub_kb"] == sub or f["sub_kb"].startswith(f"{sub}/")
            ]
            setting = t_settings.get(sub, {"description": ""})
            open_gaps = [
                g for g in t_gaps if g["sub_kb"] == sub and g["status"] == "open"
            ]
            theory_sub_kbs.append(
                {
                    "sub_kb": sub,
                    "depth": sub.count("/") + 1,
                    "parent": sub.rsplit("/", 1)[0] if "/" in sub else "",
                    "name": sub.rsplit("/", 1)[-1],
                    "description": setting.get("description", ""),
                    "file_count": len(direct_and_nested),
                    "synced_count": sum(
                        1 for f in direct_and_nested if f["sync_status"] == "synced"
                    ),
                    "warning_count": sum(
                        1 for f in direct_and_nested if f["has_warning"]
                    ),
                    "open_gap_count": len(open_gaps),
                    "is_empty": len(direct_and_nested) == 0,
                }
            )
        t_root_files = [f for f in t_files if not f["sub_kb"]]

        # --- 2. Primary KB (Projects -> Sub-KBs) ---
        conflict = ""
        try:
            projects_map = self.config.resolve_primary_projects()
        except MountConflict as exc:
            # Keep Studio and the theory library usable; never silently choose a winner.
            projects_map = {}
            conflict = str(exc)
        if project is not None:
            if project not in projects_map:
                raise InputProblem("指定项目已变化，请先核对项目名称。")
            projects_map = {project: projects_map[project]}
        p_all_gaps = self.studio_store.list_gaps(kb="primary", project=project)
        primary_projects: list[dict[str, Any]] = []
        total_p_files = 0
        total_p_pending = 0
        total_p_warnings = 0

        for proj_name, proj_dir in projects_map.items():
            is_ext = proj_name in self.config.mounted_primary_projects
            p_indexed = self.primary_store.get_indexed_documents(project=proj_name)
            p_anns = self.studio_store.list_annotations("primary", project=proj_name)
            p_files, p_pending = self._build_file_records(
                kb="primary",
                root_dir=proj_dir,
                project=proj_name,
                indexed_by_source=p_indexed,
                annotations=p_anns,
                scoped_health=project is not None,
            )
            total_p_files += len(p_files)
            total_p_pending += p_pending
            if not is_ext:
                total_p_warnings += sum(1 for f in p_files if f["has_warning"])
                if include_ocr:
                    collect_ocr(p_files)

            p_settings = {
                s["sub_kb"]: s
                for s in self.studio_store.list_sub_kb_settings(
                    kb="primary", project=proj_name
                )
            }
            p_gaps = [g for g in p_all_gaps if g["project"] == proj_name]
            p_dirs = _discover_sub_kb_dirs(proj_dir, max_depth=2)
            p_sub_names = sorted(
                set(p_dirs) | {f["sub_kb"] for f in p_files if f["sub_kb"]}
            )

            sub_kbs_info: list[dict[str, Any]] = []
            for sub in p_sub_names:
                matched = [
                    f
                    for f in p_files
                    if f["sub_kb"] == sub or f["sub_kb"].startswith(f"{sub}/")
                ]
                setting = p_settings.get(sub, {"description": ""})
                open_gaps = [
                    g for g in p_gaps if g["sub_kb"] == sub and g["status"] == "open"
                ]
                sub_kbs_info.append(
                    {
                        "sub_kb": sub,
                        "depth": sub.count("/") + 1,
                        "parent": sub.rsplit("/", 1)[0] if "/" in sub else "",
                        "name": sub.rsplit("/", 1)[-1],
                        "description": setting.get("description", ""),
                        "file_count": len(matched),
                        "synced_count": sum(
                            1 for f in matched if f["sync_status"] == "synced"
                        ),
                        "warning_count": sum(1 for f in matched if f["has_warning"]),
                        "open_gap_count": len(open_gaps),
                        "is_empty": len(matched) == 0,
                    }
                )

            primary_projects.append(
                {
                    "project": proj_name,
                    "directory": str(proj_dir),
                    "exists_on_disk": proj_dir.exists(),
                    "is_external_mount": is_ext,
                    "read_only": is_ext,
                    "file_count": len(p_files),
                    "working_draft_count": sum(bool(f["draft_label"]) for f in p_files),
                    "output_sub_kb": source_roles.output_folder(p_dirs),
                    "root_file_count": sum(1 for f in p_files if not f["sub_kb"]),
                    "pending_sync_count": p_pending,
                    "warning_count": sum(1 for f in p_files if f["has_warning"]),
                    "open_gap_count": sum(1 for g in p_gaps if g["status"] == "open"),
                    "sub_kbs": sub_kbs_info,
                }
            )

        all_open_gaps = [g for g in (t_gaps + p_all_gaps) if g["status"] == "open"]
        return {
            "summary": {
                "theory_file_count": len(t_files),
                "primary_file_count": total_p_files,
                "working_draft_count": sum(p["working_draft_count"] for p in primary_projects),
                "pending_sync_count": t_pending + total_p_pending,
                **({"ocr_items": ocr_items} if include_ocr else {}),
                "warning_count": sum(1 for f in t_files if f["has_warning"])
                + total_p_warnings,
                "open_gap_count": len(all_open_gaps),
                "ai_gap_count": sum(1 for g in all_open_gaps if g["source"] == "ai"),
                "empty_sub_kb_count": sum(1 for s in theory_sub_kbs if s["is_empty"])
                + sum(
                    1
                    for p in primary_projects
                    for s in p["sub_kbs"]
                    if s["is_empty"]
                ),
            },
            "embedding": {
                "model_name": self.embedder.model_name,
                "is_loaded_in_memory": self.embedder.is_loaded,
                "idle_unload_seconds": self.config.embedding.idle_unload_seconds,
            },
            "reranker": {
                "enabled": self.config.reranker.enabled,
                "model_name": self.reranker.model_name,
                "is_loaded_in_memory": self.reranker.is_loaded,
                "idle_unload_seconds": self.config.reranker.idle_unload_seconds,
            },
            "parsing": {
                "long_pdf_threshold_pages": self.config.parsing.long_pdf_threshold_pages,
                "pdf_batch_pages": self.config.parsing.pdf_batch_pages,
            },
            "theory": {
                "directory": str(self.config.theory_dir),
                "file_count": len(t_files),
                "root_file_count": len(t_root_files),
                "pending_sync_count": t_pending,
                "warning_count": sum(1 for f in t_files if f["has_warning"]),
                "open_gap_count": sum(1 for g in t_gaps if g["status"] == "open"),
                "sub_kbs": theory_sub_kbs,
            },
            "primary": {
                "directory": str(self.config.primary_dir),
                "project_count": len(primary_projects),
                "mount_conflict": conflict,
                "file_count": total_p_files,
                "pending_sync_count": total_p_pending,
                "projects": primary_projects,
            },
        }

    def list_live_files(
        self,
        *,
        kb: str,
        project: str = "",
        sub_kb: str | None = None,
    ) -> list[dict[str, Any]]:
        """List merged filesystem + index + annotation file records for a KB scope."""
        self.reload_config_if_changed()
        if kb == "theory":
            root_dir = self.config.theory_dir
            indexed = self.theory_store.get_indexed_documents()
            anns = self.studio_store.list_annotations("theory", project="")
            files, _ = self._build_file_records(
                kb="theory",
                root_dir=root_dir,
                project="",
                indexed_by_source=indexed,
                annotations=anns,
            )
        elif kb == "primary":
            projects = self.config.resolve_primary_projects()
            norm_proj = normalize_nfc(project)
            matched_key = next(
                (k for k in projects if normalize_nfc(k) == norm_proj),
                None,
            )
            if matched_key is None:
                return []
            root_dir = projects[matched_key]
            indexed = self.primary_store.get_indexed_documents(project=norm_proj)
            anns = self.studio_store.list_annotations("primary", project=norm_proj)
            files, _ = self._build_file_records(
                kb="primary",
                root_dir=root_dir,
                project=norm_proj,
                indexed_by_source=indexed,
                annotations=anns,
            )
        else:
            raise ValueError(f"Unknown kb: {kb}")

        if sub_kb is not None:
            norm_sub_kb = normalize_nfc(sub_kb)
            if norm_sub_kb == "__root__":
                files = [f for f in files if not f["sub_kb"]]
            elif norm_sub_kb != "":
                files = [
                    f
                    for f in files
                    if f["sub_kb"] == norm_sub_kb or f["sub_kb"].startswith(f"{norm_sub_kb}/")
                ]
        return files

    def list_primary_projects(self) -> list[dict[str, Any]]:
        self.reload_config_if_changed()
        configured = self.config.resolve_primary_projects()
        indexed_stats = {
            p["project"]: p for p in self.primary_store.stats().get("projects", [])
        }
        all_names = sorted(set(configured.keys()) | set(indexed_stats.keys()))
        result: list[dict[str, Any]] = []
        for name in all_names:
            dir_path = configured.get(name)
            st = indexed_stats.get(name, {})
            sub_dirs = _discover_sub_kb_dirs(dir_path, max_depth=2) if (dir_path and dir_path.exists()) else []
            result.append(
                {
                    "project": name,
                    "directory": str(dir_path) if dir_path else "(仅存于索引，磁盘目录未配置)",
                    "exists_on_disk": bool(dir_path and dir_path.exists()),
                    "is_external_mount": name in self.config.mounted_primary_projects,
                    "sub_kbs": sub_dirs,
                    "document_count": int(st.get("document_count", 0)),
                    "chunk_count": int(st.get("chunk_count", 0)),
                }
            )
        return result

    def status(self) -> dict[str, Any]:
        self.reload_config_if_changed()
        return {
            "config_path": str(self.config.config_path),
            "theory_dir": str(self.config.theory_dir),
            "primary_dir": str(self.config.primary_dir),
            "studio_db_path": str(self.config.studio_db_path),
            "embedding": {
                "model_name": self.embedder.model_name,
                "is_loaded_in_memory": self.embedder.is_loaded,
                "idle_unload_seconds": self.config.embedding.idle_unload_seconds,
            },
            "reranker": {
                "enabled": self.config.reranker.enabled,
                "model_name": self.reranker.model_name,
                "is_loaded_in_memory": self.reranker.is_loaded,
                "idle_unload_seconds": self.config.reranker.idle_unload_seconds,
            },
            "parsing": {
                "long_pdf_threshold_pages": self.config.parsing.long_pdf_threshold_pages,
                "pdf_batch_pages": self.config.parsing.pdf_batch_pages,
            },
            "theory_kb": self.theory_store.stats(),
            "primary_kb": self.primary_store.stats(),
            "primary_projects": self.list_primary_projects(),
            "open_gaps": len(self.studio_store.list_gaps(status="open")),
            "cleaning_workbench": self.cleaning.get_workbench_overview()["status"],
        }
