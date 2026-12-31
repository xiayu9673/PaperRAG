"""Compact PDF display with reversible, native page offsets for every run."""

from paper_rag.evidence_store import check


def folded_page(native, left, right, spans):
    """Never join across an omitted interval, even when a sentence looks continuous."""
    segments, notices = [], {}
    pos = left
    for a, b in spans:
        if not pos <= a < b <= right:
            return {}
        if native[pos:a].strip():
            segments.append([pos, native[pos:a]])
        label = native[a:b]
        notices[label] = notices.get(label, 0) + 1
        pos = b
    if native[pos:right].strip():
        segments.append([pos, native[pos:right]])
    # If there is nothing to consolidate, keep the original representation.
    if len(notices) == len(spans):
        return {}
    return dict(segments=segments, notices=list(notices), folded_watermarks=len(spans))


def fit_segments(row, offset, available, size, max_chars=None):
    """Cursor positions are page character indices. Only split a contiguous run."""
    runs = row["segments"]
    if not runs:
        return (row if size(row) <= available else None), 0
    start = 0
    if offset:
        start = next((i for i, (pos, text) in enumerate(runs) if pos <= offset < pos + len(text)), None)
        check(start is not None, "折叠范围已变化，请重新读取原页。")
    piece = dict(row, segments=[], offset=offset or runs[0][0], continues=False)
    if offset:
        # The notice was already supplied in the first fragment of this page.
        # Repeating a long notice in every byte-limited fragment can stall a read.
        piece.pop("notices")
    remaining = available - size(piece)
    for i in range(start, len(runs)):
        pos, text = runs[i]
        if i == start and offset:
            text = text[offset - pos:]
            pos = offset
        room = remaining - int(bool(piece["segments"]))
        cost = size([pos, text])
        if cost <= room and (max_chars is None or len(text) <= max_chars):
            piece["segments"].append([pos, text])
            remaining = room - cost
            if max_chars is not None:
                max_chars -= len(text)
            continue
        lo, hi = 0, min(len(text), max(0, room))
        if max_chars is not None:
            hi = min(hi, max_chars)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if size([pos, text[:mid]]) <= room:
                lo = mid
            else:
                hi = mid - 1
        if lo:
            piece["segments"].append([pos, text[:lo]])
        if not piece["segments"]:
            return None, 0
        piece["continues"] = True
        return piece, pos + lo
    return piece, 0
