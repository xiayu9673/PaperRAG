"""Read-only PDF TOC inspection and lossless page-range splitting helpers."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable

import pymupdf

_CHAPTER_HINT_RE = re.compile(r"^(?:卷[一二三四五六七八九十百千\d]+|第[一二三四五六七八九十百千\d]+[篇卷章])")


def inspect_pdf_toc(pdf_path: Path) -> dict[str, Any]:
    """Inspect a PDF's page count, scanned likelihood, metadata, and TOC bookmarks."""
    resolved = pdf_path.resolve()
    if not resolved.exists() or not resolved.is_file():
        raise FileNotFoundError(f"PDF 文件不存在：{resolved}")
    if resolved.suffix.lower() != ".pdf":
        raise ValueError("仅支持 PDF 文件。")

    with pymupdf.open(str(resolved)) as doc:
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
                txt = (page.get_text("text") or "").strip()
                imgs = page.get_images(full=False)
                if len(txt) < 20 and len(imgs) >= 1:
                    scanned_hits += 1
            is_scanned_likely = scanned_hits >= max(1, int(len(sample_indices) * 0.8))

    toc_entries: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_toc):
        lvl, title, pno = int(item[0]), str(item[1]).strip(), int(item[2])
        if page_count > 0:
            pno = max(1, min(pno, page_count))
        toc_entries.append(
            {
                "index": idx,
                "level": lvl,
                "title": title,
                "page": pno,
            }
        )

    # Heuristic suggested chapter/volume boundaries
    anchors: list[dict[str, Any]] = []
    for entry in toc_entries:
        t = entry["title"]
        if entry["level"] == 1 and (
            _CHAPTER_HINT_RE.match(t) or "前言" in t or "概述" in t or "大事记" in t
        ):
            anchors.append(entry)
    if not anchors:
        anchors = [e for e in toc_entries if e["level"] == 1][:40]

    suggested_chapters: list[dict[str, Any]] = []
    for i, cur in enumerate(anchors):
        p_start = cur["page"]
        p_end = (anchors[i + 1]["page"] - 1) if (i + 1 < len(anchors)) else page_count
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

    with pymupdf.open(str(resolved_src)) as doc:
        total_pages = len(doc)
        if total_pages == 0:
            raise ValueError("源 PDF 页数为 0，无法切分。")
        p_start = int(page_start)
        p_end = int(page_end)
        if p_start < 1 or p_end < p_start or p_end > total_pages:
            raise ValueError(
                f"页码范围无效：{p_start}-{p_end}（全书共 {total_pages} 页）。"
            )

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
        try:
            out_doc.insert_pdf(doc, from_page=p_start - 1, to_page=p_end - 1)
            reindexed_toc: list[list[Any]] = []
            if include_toc and orig_toc:
                for item in orig_toc:
                    lvl, bm_title, bm_page = int(item[0]), str(item[1]), int(item[2])
                    if p_start <= bm_page <= p_end:
                        reindexed_toc.append([lvl, bm_title, bm_page - p_start + 1])
                if reindexed_toc:
                    out_doc.set_toc(reindexed_toc)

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
            out_doc.save(str(dest_path), garbage=4, deflate=True)
        finally:
            out_doc.close()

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
