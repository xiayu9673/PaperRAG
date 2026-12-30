"""Read-only PDF TOC inspection and lossless page-range splitting helpers."""

from __future__ import annotations

import os
import re
import tempfile
import traceback
from pathlib import Path
from typing import Any, Callable

import pymupdf

from paper_rag.feedback import InputProblem
from paper_rag.parsers import _pdf_reading_order, is_scan_page
from paper_rag.pdf_worker import pdf_task

_CHAPTER_HINT_RE = re.compile(r"^(?:卷[一二三四五六七八九十百千\d]+|第[一二三四五六七八九十百千\d]+[篇卷章])")


def _normalize_toc_hierarchy(toc: list[list[Any]]) -> list[list[Any]]:
    """Renormalize sliced PDF TOC levels so item 0 is level 1 and no level jumps > +1."""
    if not toc:
        return []
    normalized: list[list[Any]] = []
    # Stack of (original_level, mapped_level) maintaining strictly increasing original_level
    stack: list[tuple[int, int]] = []
    for item in toc:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        try:
            orig_lvl = max(1, int(item[0]))
            bm_title = str(item[1] or "")
            bm_page = int(item[2])
        except (TypeError, ValueError):
            continue
        if bm_page < 1:
            continue
        while stack and stack[-1][0] >= orig_lvl:
            stack.pop()
        mapped_lvl = 1 if not stack else stack[-1][1] + 1
        stack.append((orig_lvl, mapped_lvl))
        normalized.append([mapped_lvl, bm_title, bm_page])
    return normalized


@pdf_task
def printed_start_hint(pdf_path: Path) -> int | None:
    """Suggest an offset only when PaperRAG's own slice metadata fits this PDF."""
    try:
        with pymupdf.open(str(pdf_path)) as doc:
            subject = str((doc.metadata or {}).get("subject") or "")
            match = re.fullmatch(
                r"节选自 .+（PDF 第 (\d{1,8})-(\d{1,8}) 页，原书印刷第 (\d{1,8})-(\d{1,8}) 页）", subject
            )
            if match:
                first, last, start, end = map(int, match.groups())
                if min(first, start) > 0 and last - first == end - start == len(doc) - 1:
                    return start
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _open_pdf(path: Path) -> pymupdf.Document:
    try:
        return pymupdf.open(str(path))
    except pymupdf.FileDataError as exc:
        # On a failed constructor MuPDF's stream can be held by an exception
        # frame, preventing Windows from removing the uploaded temporary file.
        traceback.clear_frames(exc.__traceback__)
        if exc.__cause__ is not None:
            traceback.clear_frames(exc.__cause__.__traceback__)
        raise


@pdf_task
def inspect_pdf_toc(pdf_path: Path) -> dict[str, Any]:
    """Inspect a PDF's page count, scanned likelihood, metadata, and TOC bookmarks."""
    resolved = pdf_path.resolve()
    if not resolved.exists() or not resolved.is_file():
        raise FileNotFoundError(f"PDF 文件不存在：{resolved}")
    if resolved.suffix.lower() != ".pdf":
        raise ValueError("仅支持 PDF 文件。")

    with _open_pdf(resolved) as doc:
        if doc.needs_pass and not doc.authenticate(""):
            raise ValueError(
                f"PDF 文件已加密（需要密码保护），无法读取目录或切分：{resolved.name}"
            )
        page_count = len(doc)
        meta = doc.metadata or {}
        raw_toc = doc.get_toc() or []

        # Sample up to 6 spread pages to detect image-only scans quickly
        is_scanned_likely = False
        if page_count > 0:
            sample_count = min(6, page_count)
            step = max(1, page_count // sample_count)
            sample_indices = list(range(0, page_count, step))[:sample_count]
            scanned_hits = 0
            for idx in sample_indices:
                page = doc[idx]
                txt = _pdf_reading_order(page)
                if is_scan_page(page, txt):
                    scanned_hits += 1
            is_scanned_likely = scanned_hits >= max(1, int(len(sample_indices) * 0.8))

    toc_entries: list[dict[str, Any]] = []
    for item in raw_toc:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        try:
            lvl = max(1, int(item[0]))
            title = str(item[1] or "").strip()
            pno = int(item[2])
        except (TypeError, ValueError):
            continue
        # Skip invalid or out-of-range bookmark page targets (e.g. -1, 0, > page_count)
        if page_count <= 0 or pno < 1 or pno > page_count:
            continue
        toc_entries.append(
            {
                "index": len(toc_entries),
                "level": lvl,
                "title": title,
                "page": pno,
            }
        )

    # Heuristic suggested chapter/volume boundaries (sorted by page to tolerate out-of-order TOCs)
    anchors: list[dict[str, Any]] = []
    for entry in toc_entries:
        t = entry["title"]
        if entry["level"] == 1 and (
            _CHAPTER_HINT_RE.match(t) or "前言" in t or "概述" in t or "大事记" in t
        ):
            anchors.append(entry)
    if not anchors:
        anchors = [e for e in toc_entries if e["level"] == 1][:40]

    ordered_anchors = sorted(anchors, key=lambda e: (e["page"], e["index"]))
    suggested_chapters: list[dict[str, Any]] = []
    for i, cur in enumerate(ordered_anchors):
        p_start = cur["page"]
        if i + 1 < len(ordered_anchors):
            next_page = ordered_anchors[i + 1]["page"]
            p_end = max(p_start, min(page_count, next_page - 1))
        else:
            p_end = page_count
        if p_end < p_start:
            p_end = p_start
        suggested_chapters.append(
            {
                "title": cur["title"],
                "page_start": p_start,
                "page_end": p_end,
                "page_count": p_end - p_start + 1,
            }
        )

    return {
        "filename": resolved.name,
        "size_bytes": resolved.stat().st_size,
        "page_count": page_count,
        "is_scanned_likely": is_scanned_likely,
        "metadata": {
            "title": (meta.get("title") or "").strip(),
            "author": (meta.get("author") or "").strip(),
        },
        "toc_count": len(toc_entries),
        "toc": toc_entries,
        "suggested_chapters": suggested_chapters,
        "bookmark_tip": (
            "提示：部分扫描地方志的目录书签会跳过分卷扉页与卷首总述（通常在书签页前 1~2 页），"
            "且下一卷起始书签前也可能有 1~2 页属于下一卷扉页/总述，切分前建议核对起止页码。"
        ),
    }


@pdf_task
def slice_pdf_pages(
    src_path: Path,
    dest_path: Path,
    *,
    page_start: int,
    page_end: int,
    title: str | None = None,
    printed_page_start: int | None = None,
    include_toc: bool = True,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Extract `[page_start, page_end]` (1-based inclusive) into `dest_path` read-only."""
    resolved_src = src_path.resolve()
    if not resolved_src.exists() or not resolved_src.is_file():
        raise FileNotFoundError(f"源 PDF 不存在：{resolved_src}")
    if resolved_src.suffix.lower() != ".pdf":
        raise ValueError("仅支持切分 PDF 文件。")

    resolved_dest = dest_path.resolve()
    if resolved_dest == resolved_src:
        raise ValueError("目标输出路径不能与源 PDF 相同，禁止覆盖原始文件。")
    if resolved_dest.exists():
        if resolved_dest.is_dir():
            raise ValueError(f"目标输出路径是目录而非文件：{resolved_dest}")
        try:
            if os.path.samefile(resolved_dest, resolved_src):
                raise ValueError("目标输出路径不能与源 PDF 相同，禁止覆盖原始文件。")
        except OSError:
            pass

    with _open_pdf(resolved_src) as doc:
        if doc.needs_pass and not doc.authenticate(""):
            raise ValueError(
                f"源 PDF 已加密（需要密码保护），无法执行切分：{resolved_src.name}"
            )
        total_pages = len(doc)
        if total_pages == 0:
            raise ValueError("源 PDF 页数为 0，无法切分。")
        p_start = int(page_start)
        p_end = int(page_end)
        if p_start < 1 or p_end < p_start or p_end > total_pages:
            raise InputProblem(f"请填写 1 到 {total_pages} 之间的页码，结束页不能早于起始页。", "page_end")

        orig_meta = doc.metadata or {}
        orig_toc = doc.get_toc() or []

        dest_path.parent.mkdir(parents=True, exist_ok=True)
        if progress_cb is not None:
            progress_cb(
                {
                    "stage": "pdf_slice",
                    "substage": "slicing",
                    "page_start": p_start,
                    "page_end": p_end,
                    "page_count": p_end - p_start + 1,
                }
            )
        out_doc = pymupdf.open()
        out_closed = False
        tmp_path: Path | None = None
        try:
            out_doc.insert_pdf(doc, from_page=p_start - 1, to_page=p_end - 1)
            reindexed_toc: list[list[Any]] = []
            if include_toc and orig_toc:
                sliced_raw: list[list[Any]] = []
                for item in orig_toc:
                    if not isinstance(item, (list, tuple)) or len(item) < 3:
                        continue
                    try:
                        lvl, bm_title, bm_page = int(item[0]), str(item[1] or ""), int(item[2])
                    except (TypeError, ValueError):
                        continue
                    if p_start <= bm_page <= p_end:
                        sliced_raw.append([lvl, bm_title, bm_page - p_start + 1])
                reindexed_toc = _normalize_toc_hierarchy(sliced_raw)
                if reindexed_toc:
                    try:
                        out_doc.set_toc(reindexed_toc)
                    except Exception:
                        reindexed_toc = []

            clean_title = (title or "").strip() or dest_path.stem
            subject = f"节选自 {resolved_src.name}（PDF 第 {p_start}-{p_end} 页"
            if printed_page_start is not None and int(printed_page_start) >= 1:
                ps = int(printed_page_start)
                pe = ps + (p_end - p_start)
                subject += f"，原书印刷第 {ps}-{pe} 页"
            subject += "）"

            out_doc.set_metadata(
                {
                    "title": clean_title,
                    "author": (orig_meta.get("author") or "").strip(),
                    "subject": subject,
                }
            )
            if progress_cb is not None:
                progress_cb(
                    {
                        "stage": "pdf_slice",
                        "substage": "saving",
                        "page_start": p_start,
                        "page_end": p_end,
                        "page_count": p_end - p_start + 1,
                        "toc_count": len(reindexed_toc),
                    }
                )
            tmp_fd, tmp_name = tempfile.mkstemp(
                prefix=f".{dest_path.stem}_",
                suffix=".tmp.pdf",
                dir=str(dest_path.parent),
            )
            os.close(tmp_fd)
            tmp_path = Path(tmp_name)
            out_doc.save(str(tmp_path), garbage=4, deflate=True)
            out_doc.close()
            out_closed = True
            os.replace(str(tmp_path), str(dest_path))
            tmp_path = None
        finally:
            if not out_closed:
                out_doc.close()
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    return {
        "output_path": str(dest_path),
        "filename": dest_path.name,
        "page_start": p_start,
        "page_end": p_end,
        "page_count": p_end - p_start + 1,
        "size_bytes": dest_path.stat().st_size,
        "toc_count": len(reindexed_toc),
        "printed_page_start": (
            int(printed_page_start)
            if (printed_page_start is not None and int(printed_page_start) >= 1)
            else None
        ),
    }
