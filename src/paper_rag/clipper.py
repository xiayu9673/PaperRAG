"""Browser Clipper importer for Paper RAG Studio (CNKI, PDF tabs, and academic pages).

Reuses Zotero/RIS deduplication, annotation merging, and Markdown card rendering while
enforcing strict `~/Downloads` containment and Trash-safe cleanup when handing over
manually downloaded PDFs (such as CNKI CAPTCHA / WebVPN downloads).
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import threading
from pathlib import Path, PurePath, PureWindowsPath
from typing import Any, Callable

from paper_rag.parsers import SUPPORTED_EXTENSIONS
from paper_rag.platform_utils import get_downloads_dir, is_path_within
from paper_rag.ris_importer import (
    RisRecord,
    _sha256_bytes,
    _sha256_file,
    _unique_dest_path,
    _upsert_ris_annotation_non_destructive,
    render_ris_markdown_card,
    sanitize_stem,
)
from paper_rag.studio_db import StudioStore

logger = logging.getLogger("paper_rag.clipper")

_DEST_LOCKS_GUARD = threading.Lock()
_DEST_LOCKS: dict[str, threading.Lock] = {}


def unpacked_clipper_origin(directory: PurePath) -> str:
    """Match Chromium's GenerateIdForPath for our unpacked, keyless extension.

    Chrome and Edge use the native absolute path bytes (UTF-16LE on Windows).
    This narrows browser origins; it is not authentication of native processes.
    """
    path = str(directory)
    if isinstance(directory, PureWindowsPath):
        if path[1:2] == ":":
            path = path[0].upper() + path[1:]
        raw = path.encode("utf-16-le")
    else:
        raw = os.fsencode(path)
    digest = hashlib.sha256(raw).hexdigest()[:32]
    return "chrome-extension://" + digest.translate(
        str.maketrans("0123456789abcdef", "abcdefghijklmnop")
    )


def _get_dest_lock(dest_dir: Path) -> threading.Lock:
    """Return a per-destination-directory lock to serialize concurrent clipper dedup/writes."""
    key = os.path.normcase(str(dest_dir.resolve()))
    with _DEST_LOCKS_GUARD:
        lock = _DEST_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _DEST_LOCKS[key] = lock
        return lock


def _try_trash_source(
    src: Path,
    trash_downloaded_source: bool,
    trash_fn: Callable[[Path], Path] | None,
) -> tuple[str, str]:
    """Best-effort Trash cleanup for handover source PDF; never aborts an already-imported item."""
    if not trash_downloaded_source or trash_fn is None:
        return "", ""
    try:
        return str(trash_fn(src)), ""
    except Exception as exc:
        warning_msg = f"原下载文件移入废纸篓失败（文献已成功入库，可手动清理下载目录）：{exc}"
        logger.warning("Failed to trash downloaded PDF %s after import: %s", src, exc)
        return "", warning_msg


def build_clipper_filename(
    *,
    title: str,
    authors: list[str],
    year: str,
    ext: str = ".pdf",
    fallback_name: str = "",
) -> str:
    """Format a normalized filename such as `作者 - 2026 - 论文标题.pdf`."""
    clean_title = (title or "").strip()
    clean_year = (year or "").strip()
    first_author = authors[0].strip() if authors and authors[0].strip() else ""
    if len(authors) > 1 and first_author:
        first_author = f"{first_author} 等"

    parts = [p for p in (first_author, clean_year, clean_title) if p]
    if parts and clean_title:
        stem = sanitize_stem(" - ".join(parts), max_len=110)
    elif fallback_name:
        stem = sanitize_stem(Path(fallback_name).stem, max_len=110)
    else:
        stem = sanitize_stem(clean_title or "captured_paper", max_len=110)

    clean_ext = ext if ext.startswith(".") else f".{ext}"
    return f"{stem}{clean_ext.lower()}"


def validate_downloads_pdf_path(
    raw_path: str,
    *,
    allowed_downloads_dir: Path | None = None,
) -> Path:
    """Validate that `raw_path` is an existing non-empty `.pdf` inside `~/Downloads`."""
    downloads_root = (allowed_downloads_dir or get_downloads_dir()).resolve()
    raw = str(raw_path or "").strip()
    if not raw:
        raise ValueError("缺少本地下载文件路径。")

    cand = Path(raw).expanduser().resolve()
    if not is_path_within(cand, downloads_root):
        raise PermissionError(
            f"安全护栏：仅允许接管下载目录（{downloads_root}）内的 PDF 文件。"
        )

    if not cand.exists() or not cand.is_file():
        raise FileNotFoundError(f"未在下载目录找到文件：{cand.name}")
    if cand.suffix.lower() != ".pdf":
        raise ValueError(f"仅支持导入 PDF 文件，暂不支持 {cand.suffix or '该格式'}。")
    if cand.stat().st_size <= 0:
        raise ValueError(f"下载文件为空，无法导入：{cand.name}")
    return cand


def _assert_pdf_magic(header: bytes) -> None:
    if not header.lstrip()[:5].startswith(b"%PDF-"):
        raise ValueError(
            "获取的内容不是有效 PDF 文件（可能遇到验证码或登录页拦截），"
            "请改用「等待页面下载自动接管」或「仅存摘要卡」。"
        )


def _scan_dest_hashes(dest_dir: Path, resolved_root: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    if not dest_dir.exists():
        return hashes
    for p in dest_dir.iterdir():
        try:
            if not p.is_file() or p.name.startswith(".") or p.suffix.lower() not in SUPPORTED_EXTENSIONS:
                continue
            hashes[_sha256_file(p)] = p.resolve().relative_to(resolved_root).as_posix()
        except (OSError, ValueError):
            continue
    return hashes


def import_clipped_item(
    *,
    root: Path,
    dest_dir: Path,
    kb: str,
    project: str,
    studio_store: StudioStore,
    title: str,
    authors: list[str] | None = None,
    year: str = "",
    journal: str = "",
    doi: str = "",
    url: str = "",
    keywords: list[str] | None = None,
    abstract: str = "",
    volume: str = "",
    issue: str = "",
    pages: str = "",
    snippet: str = "",
    platform: str = "",
    pdf_bytes: bytes | None = None,
    downloaded_pdf_path: Path | None = None,
    trash_downloaded_source: bool = True,
    trash_fn: Callable[[Path], Path] | None = None,
    fallback_filename: str = "",
) -> dict[str, Any]:
    """Save a browser-clipped PDF (direct upload or Downloads handover) or `.md` card."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    resolved_root = root.resolve()
    clean_authors = [str(a).strip() for a in (authors or []) if str(a).strip()]
    clean_keywords = [str(k).strip() for k in (keywords or []) if str(k).strip()]
    clean_title = str(title or "").strip()
    if not clean_title and fallback_filename:
        clean_title = Path(fallback_filename).stem.strip()
    if not clean_title:
        clean_title = "未命名网页文献"

    notes = []
    source = {"wanfang": "万方", "vip": "维普", "scholar": "Google Scholar"}.get(platform)
    if source:
        notes.append(f"采集来源：{source}")
        if url and (pdf_bytes is not None or downloaded_pdf_path is not None):
            notes.append(f"文献链接：{url}")
        if snippet.strip():
            notes.append(f"检索片段（非完整摘要）：{snippet.strip()[:2000]}")
    rec = RisRecord(
        index=0,
        entry_type="JOUR",
        title=clean_title,
        authors=clean_authors,
        year=str(year or "").strip(),
        publication=str(journal or "").strip(),
        volume=volume.strip(),
        issue=issue.strip(),
        pages=pages.strip(),
        notes=notes,
        doi=str(doi or "").strip(),
        url=str(url or "").strip(),
        abstract=str(abstract or "").strip(),
        keywords=clean_keywords,
    )

    with _get_dest_lock(dest_dir):
        existing_hashes = _scan_dest_hashes(dest_dir, resolved_root)
        trashed_download = ""
        trash_warning = ""

        if downloaded_pdf_path is not None:
            src = downloaded_pdf_path.resolve()
            with src.open("rb") as f:
                _assert_pdf_magic(f.read(64))
            file_hash = _sha256_file(src)
            if file_hash in existing_hashes:
                rel_path = existing_hashes[file_hash]
                _upsert_ris_annotation_non_destructive(
                    studio_store, kb=kb, project=project, rel_path=rel_path, record=rec
                )
                trashed_download, trash_warning = _try_trash_source(
                    src, trash_downloaded_source, trash_fn
                )
                out: dict[str, Any] = {
                    "ok": True,
                    "duplicate": True,
                    "kind": "pdf",
                    "relative_path": rel_path,
                    "filename": Path(rel_path).name,
                    "title": rec.title,
                    "trashed_download": trashed_download,
                }
                if trash_warning:
                    out["trash_warning"] = trash_warning
                return out

            target_name = build_clipper_filename(
                title=clean_title,
                authors=clean_authors,
                year=rec.year,
                ext=".pdf",
                fallback_name=src.name,
            )
            dest_path = _unique_dest_path(dest_dir, target_name)
            shutil.copy2(src, dest_path)
            if not dest_path.exists() or dest_path.stat().st_size != src.stat().st_size:
                raise OSError("拷贝 PDF 到知识库校验失败，已保留下载目录原文件。")
            rel_path = dest_path.resolve().relative_to(resolved_root).as_posix()
            _upsert_ris_annotation_non_destructive(
                studio_store, kb=kb, project=project, rel_path=rel_path, record=rec
            )
            trashed_download, trash_warning = _try_trash_source(
                src, trash_downloaded_source, trash_fn
            )
            out = {
                "ok": True,
                "duplicate": False,
                "kind": "pdf",
                "relative_path": rel_path,
                "filename": dest_path.name,
                "title": rec.title,
                "trashed_download": trashed_download,
            }
            if trash_warning:
                out["trash_warning"] = trash_warning
            return out

        if pdf_bytes is not None:
            _assert_pdf_magic(pdf_bytes[:64])
            file_hash = _sha256_bytes(pdf_bytes)
            if file_hash in existing_hashes:
                rel_path = existing_hashes[file_hash]
                _upsert_ris_annotation_non_destructive(
                    studio_store, kb=kb, project=project, rel_path=rel_path, record=rec
                )
                return {
                    "ok": True,
                    "duplicate": True,
                    "kind": "pdf",
                    "relative_path": rel_path,
                    "filename": Path(rel_path).name,
                    "title": rec.title,
                    "trashed_download": "",
                }

            target_name = build_clipper_filename(
                title=clean_title,
                authors=clean_authors,
                year=rec.year,
                ext=".pdf",
                fallback_name=fallback_filename,
            )
            dest_path = _unique_dest_path(dest_dir, target_name)
            dest_path.write_bytes(pdf_bytes)
            rel_path = dest_path.resolve().relative_to(resolved_root).as_posix()
            _upsert_ris_annotation_non_destructive(
                studio_store, kb=kb, project=project, rel_path=rel_path, record=rec
            )
            return {
                "ok": True,
                "duplicate": False,
                "kind": "pdf",
                "relative_path": rel_path,
                "filename": dest_path.name,
                "title": rec.title,
                "trashed_download": "",
            }

        # Metadata-only Markdown bibliographic card
        md_bytes = render_ris_markdown_card(rec).encode("utf-8")
        md_hash = _sha256_bytes(md_bytes)
        if md_hash in existing_hashes:
            rel_path = existing_hashes[md_hash]
            _upsert_ris_annotation_non_destructive(
                studio_store, kb=kb, project=project, rel_path=rel_path, record=rec
            )
            return {
                "ok": True,
                "duplicate": True,
                "kind": "card",
                "relative_path": rel_path,
                "filename": Path(rel_path).name,
                "title": rec.title,
                "trashed_download": "",
            }

        card_name = build_clipper_filename(
            title=clean_title,
            authors=clean_authors,
            year=rec.year,
            ext=".md",
            fallback_name=fallback_filename,
        )
        dest_path = _unique_dest_path(dest_dir, card_name)
        dest_path.write_bytes(md_bytes)
        rel_path = dest_path.resolve().relative_to(resolved_root).as_posix()
        _upsert_ris_annotation_non_destructive(
            studio_store, kb=kb, project=project, rel_path=rel_path, record=rec
        )
        return {
            "ok": True,
            "duplicate": False,
            "kind": "card",
            "relative_path": rel_path,
            "filename": dest_path.name,
            "title": rec.title,
            "trashed_download": "",
        }
