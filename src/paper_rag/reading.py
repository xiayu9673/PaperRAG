"""Read-only, bounded windows around a verified Studio search result."""
from __future__ import annotations

import re
from pathlib import Path

import pymupdf

from paper_rag.feedback import InputProblem
from paper_rag.indexer import compute_file_sha256, source_stamp
from paper_rag.parsers import _pdf_reading_order, _read_text_with_fallback, parse_document
from paper_rag.pdf_worker import pdf_task

STALE = "原件或检索记录已变化。请先增量同步，再重新检索并核对原文。"
WINDOW = 2400
PARAGRAPH = re.compile(r"^¶(\d+)(?:-¶(\d+))?$")


def _align(source, text):
    """Map the indexer's added paragraph breaks back to the actual source."""
    start = source.find(text)
    if start >= 0:
        # Repeated text within one long split line is ambiguous. Use the actual
        # indexed neighbours instead of pretending the first occurrence was hit.
        return (start, start + len(text)) if source.find(text, start + 1) < 0 else None
    needle = "".join(text.split())
    dense = "".join(source.split())
    i = dense.find(needle)
    if not needle or i < 0 or dense.find(needle, i + 1) >= 0:
        return None
    offsets = [pos for pos, c in enumerate(source) if not c.isspace()]
    return offsets[i], offsets[i + len(needle) - 1] + 1


def _text_window(path, hit, offset):
    if path.suffix.lower() in {".docx", ".srt", ".vtt", ".json"}:
        blocks = parse_document(path).blocks
        lines = [b.text for b in blocks]
        para = PARAGRAPH.match(hit["location"])
        if not para:
            return None
        first, last = int(para[1]), int(para[2] or para[1])
        join = "\n\n"
    else:
        lines = _read_text_with_fallback(path)[0].splitlines()
        first, last = hit["line_start"], hit["line_end"]
        join = "\n"
    if not first or not last or not 1 <= first <= last <= len(lines):
        return None
    region = join.join(lines[first-1:last])
    bounds = _align(region, hit["content"])
    if not bounds:
        return None
    start, end = bounds
    if hit["line_start"]:
        line = first + region.count("\n", 0, start)
        end_line = line + region.count("\n", start, end)
        label = f"L{line}" + (f"-L{end_line}" if line != end_line else "")
        hit["location"] = re.sub(r"L\d+(?:-L\d+)?$", label, hit["location"])
    before = join.join(lines[:first-1]) + (join if first > 1 else "") + region[:start]
    after = region[end:] + (join if last < len(lines) else "") + join.join(lines[last:])
    left, right = max(0, -offset) * WINDOW, max(0, offset) * WINDOW
    return {
        "text": region[start:end],
        "before": before[max(0, len(before)-left-WINDOW):max(0, len(before)-left)],
        "after": after[right:right+WINDOW],
        "earlier": len(before) > left + WINDOW, "later": len(after) > right + WINDOW,
    }


def _indexed_window(store, context, hit, offset):
    """PDF and older indexes without usable line numbers retain the indexed excerpt."""
    idx, total = hit["chunk_index"], context["total_chunks"]
    first, last = idx - 2 * (1 + max(0, -offset)), idx + 2 * (1 + max(0, offset))
    chunks = context["chunks"]
    if offset:
        start = first if offset < 0 else last - 1
        excerpt = store.read_document_excerpt(context["doc_id"], max(start, 0), 2)
        chunks = (excerpt or {}).get("chunks", [])
    # Supplements are appended for stable citation IDs, not physically adjacent to the last page.
    supplement = hit.get("section") == "按页补扫"
    chunks = [c for c in chunks if (c.get("section") == "按页补扫") == supplement
              and (not supplement or c["location"] == hit["location"])]
    return {
        "text": hit["content"],
        "before": "".join(c["content"] + "\n\n" for c in chunks
                          if first <= c["chunk_index"] < min(first + 2, idx)),
        "after": "".join("\n\n" + c["content"] for c in chunks
                         if max(idx, last - 2) < c["chunk_index"] <= last),
        "earlier": first > 0 and any(c["chunk_index"] <= first for c in chunks),
        "later": last + 1 < total and any(c["chunk_index"] >= last for c in chunks), "excerpt": True,
    }


@pdf_task
def _page_bodies(path: Path, first: int, last: int, *, scan_candidates: set[int] | None = None) -> list[str]:
    from paper_rag.parsers import is_scan_page

    result = []
    with pymupdf.open(path) as pdf:
        for i in range(first, last + 1):
            page = pdf[i - 1]
            text = _pdf_reading_order(page)
            if scan_candidates is not None and is_scan_page(page, text):
                scan_candidates.add(i)
            result.append(text)
    return result


def focused_reading(store, path: Path, record, params):
    try:
        doc_id, chunk_id, index = (int(params[k]) for k in ("doc_id", "chunk_id", "chunk_index"))
        offset = int(params.get("offset", 0))
    except (TypeError, ValueError, KeyError):
        raise InputProblem(STALE) from None
    if (not record or record["doc_id"] != doc_id or not 0 <= index < record["chunk_count"]
            or not 0 < chunk_id < 2**63 or abs(offset) > 10**7):
        raise InputProblem(STALE)
    context = store.get_chunk_context(doc_id, index)
    if not context or context["source_path"] != record["source_path"]:
        raise InputProblem(STALE)
    hit = next((c for c in context["chunks"] if c["is_target"] and c["chunk_id"] == chunk_id), None)
    if not hit:
        raise InputProblem(STALE)
    stamp = source_stamp(path.stat())
    if (stamp != record["source_stamp"] or path.suffix.lower() != ".pdf" or "offset" in params) and (
        compute_file_sha256(path) != record["file_hash"]
    ):
        raise InputProblem(STALE)
    is_pdf = path.suffix.lower() == ".pdf"
    focus = None if is_pdf else _text_window(path, hit, offset)
    if not focus:
        focus = _indexed_window(store, context, hit, offset)
    focus.update(location=hit["location"], page=hit["page_start"], end_page=hit["page_end"])
    if is_pdf and not offset and hit["page_start"] and hit["page_start"] < hit["page_end"]:
        # Only send spans belonging to the target chunk, never whole pages for a long range.
        spans = []
        text = "".join(hit["content"].split())
        pos = 0
        first = hit["page_start"]
        for page, content in enumerate(_page_bodies(path, first, min(hit["page_end"], first + 8)), first):
            body = "".join(content.split())
            if not body:
                continue
            k = min(len(body), len(text) - pos)
            while k and not body.endswith(text[pos:pos+k]):
                k -= 1
            if k:
                spans.append({"page": page, "text": text[pos:pos+k]})
                pos += k
            if text[pos:] and text[pos:] in body and page == hit["page_end"]:
                spans.append({"page": page, "text": text[pos:]})
        focus["page_spans"] = spans
    if source_stamp(path.stat()) != stamp:
        raise InputProblem(STALE)
    return focus
