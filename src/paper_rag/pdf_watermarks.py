"""Locate repeated diagonal overlays without changing any PDF or text layer.

The intervals are offsets in the exact native page used by evidence selection.
Discovery is local to a read, so no document text survives in a global cache.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from functools import lru_cache
import math
from pathlib import Path
import re

import pymupdf

from paper_rag.pdf_layout import iter_lines, structure_lines
from paper_rag.pdf_worker import pdf_task

Span = tuple[int, int]
_NOTICE = re.compile(
    r"水印|仅供(?:研究|科研|内部|个人|学习|参考|阅读|查阅|阅览|离线|教学|测试)"
    r"|(?:禁止|请勿|不得|严禁|切勿)(?:外传|传播|转载|复制)"
    r"|内部(?:资料|使用)|中国知网|万方数据|维普资讯"
    r"|watermark|downloaded (?:by|from)|do not (?:copy|distribute)|confidential",
    re.I,
)


def strip_marks(text: str, spans: Iterable[Span]) -> str:
    """Remove only the supplied native intervals, preserving intervening text."""
    pieces, cursor = [], 0
    for start, stop in spans:
        if not cursor <= start < stop <= len(text):
            return text.strip()
        pieces.append(text[cursor:start])
        cursor = stop
    pieces.append(text[cursor:])
    return "".join(pieces).strip()


def _observations(page):
    lines, width, height, _ = structure_lines(page)
    # Use the very same paragraph separators and strip as _pdf_reading_order.
    # Advancing in order distinguishes a genuine horizontal copy of the label.
    text = "\n".join(t for t, _ in iter_lines(lines)).strip()
    groups = defaultdict(dict)
    if not width or not height or not any(line.direction for line in lines):
        return text, {}
    # The layout reader groups a row of three identical short stamps like
    # compact table cells. Protect actual tables; only a repeated notice can
    # qualify below when every marked cell on this page is the same label.
    cells = {line.text.strip() for line in lines if line.table}
    cursor = 0
    for line in lines:
        while cursor < len(text) and text[cursor].isspace():
            cursor += 1
        label = line.text.strip()
        start, cursor = cursor, cursor + len(label)
        if text[start:cursor] != label:
            return text, {}
        if not line.direction or not line.ink or not 2 <= len(label) <= 160:
            continue
        if line.table and (len(cells) != 1 or not _NOTICE.search(label)):
            continue
        dx, dy = line.direction
        if min(abs(dx), abs(dy)) < 0.25 or not any(c.isalpha() for c in label):
            continue
        x0, y0, x1, y1 = line.box
        # Centres are percent positions in the upright reading frame. Keep
        # direction and ink separate even when two labels have the same text.
        centre = (round(50 * (x0 + x1) / width), round(50 * (y0 + y1) / height))
        key = (label, round(line.size, 1), round(math.degrees(math.atan2(dy, dx))), line.ink, line.table)
        sites = groups[key]
        # A slightly displaced overprint must never count as a second site.
        sites[centre] = (start, cursor) if centre not in sites else None
    return text, groups


def _eligible(key, sites, *, paired=False, scan=False):
    """Require separate page positions or a large, repeated central notice."""
    if not sites:
        return False
    label, size, _, (rgb, alpha), table = key
    pale = 0 < alpha <= 150 or min(rgb >> 16, (rgb >> 8) & 255, rgb & 255) >= 170
    notice = _NOTICE.search(label) is not None
    xs, ys = zip(*sites)
    dx, dy = max(xs) - min(xs), max(ys) - min(ys)
    if scan:
        # On image-backed pages, dense diagonal labels warrant checking the
        # facsimile even when opaque. This judgement leaves the raw text intact.
        return len(sites) >= 3 and max(dx, dy) >= 20
    if not alpha:
        return False
    if table:
        return pale and notice and len(sites) >= 6 and min(dx, dy) >= 20
    if paired and notice and pale:
        if len(sites) == 1:
            return size >= 16 and 20 <= xs[0] <= 80 and 20 <= ys[0] <= 80
        return max(dx, dy) >= 20
    # Unlabelled overlays need a distributed pattern, not an axis of chart
    # labels or a row of sloping table heads. A lone page needs both signals.
    tiled = len(sites) >= 4 and min(dx, dy) >= 15 and max(dx, dy) >= 30
    return tiled and ((notice and pale) or (paired and (notice or (pale and len(label) >= 6))))


def _hits(groups, neighbours=(), *, scan=False, single=False):
    spans = []
    for key, positions in groups.items():
        sites = {point for point, span in positions.items() if span}
        if scan or single:
            if _eligible(key, sites, scan=scan):
                spans.extend(positions[p] for p in sites)
            continue
        matched = set()
        for other in neighbours:
            common = {p for p in sites if other.get(key, {}).get(p)}
            if _eligible(key, common, paired=True):
                matched.update(common)
        spans.extend(positions[p] for p in matched)
    return sorted(spans)


@pdf_task
def detect(
    path: Path, first: int, last: int, *, native: dict[int, str] | None = None,
) -> dict[int, list[Span]]:
    """Return half-open, per-page character ranges for 1-based inclusive pages."""
    result = {}
    with pymupdf.open(path) as doc:
        if doc.needs_pass and not doc.authenticate(""):
            raise ValueError("这份 PDF 需要密码，请核对原件。")
        if not 1 <= first <= last <= len(doc):
            raise ValueError("请按 PDF 实际页数选择范围。")

        @lru_cache(maxsize=3)
        def sample(number):
            try:
                return _observations(doc[number - 1])
            except (RuntimeError, ValueError, OverflowError):
                # An unreadable neighbour cannot support folding and must
                # never prevent access to an otherwise readable source page.
                return "", {}

        for p in range(first, last + 1):
            text, current = sample(p)
            if not current or (native is not None and native.get(p) != text):
                continue
            nearby = [sample(q)[1] for q in (p - 1, p + 1) if 1 <= q <= len(doc)]
            spans = _hits(current, nearby, single=len(doc) == 1)
            if spans:
                result[p] = spans
    return result


def scan_body(page: pymupdf.Page, text: str) -> str:
    """Estimate readable text on an image-backed page, only for scan triage."""
    native, groups = _observations(page)
    if native != text or not (spans := _hits(groups, scan=True)):
        return text
    return "\n".join(s for s in strip_marks(text, spans).splitlines() if s.strip())
