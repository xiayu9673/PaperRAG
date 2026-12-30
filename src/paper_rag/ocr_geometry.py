"""Link exact page text to the displayed, cropped and rotated PDF raster.

Offsets are Python Unicode code points, half open. Rectangles use fractions
of the displayed width/height with the origin at the top left. A rectangle
describes the engine's observation, not necessarily a single table cell.
"""
from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable, Sequence
import math
from numbers import Real
import re

import pymupdf


def _unit_rect(rect, width=1, height=1) -> list[float] | None:
    """Reject missing, degenerate and off-page coordinates, allowing rounding at edges."""
    try:
        x0, y0, x1, y1 = rect
        if not all(isinstance(v, Real) and not isinstance(v, bool) and math.isfinite(v)
                   for v in (x0, y0, x1, y1, width, height)) or width <= 0 or height <= 0:
            return None
        coords = (x0 / width, y0 / height, x1 / width, y1 / height)
        if min(coords) < -1e-6 or max(coords) > 1 + 1e-6:
            return None
        box = [min(1., max(0., float(v))) for v in coords]
        return box if box[0] < box[2] and box[1] < box[3] else None
    except (TypeError, ValueError, OverflowError):
        return None


def normalized_box(rect, width=1, height=1) -> list[float] | None:
    """Round only the final coordinates for storage, never an intermediate transform."""
    box = _unit_rect(rect, width, height)
    if box is None:
        return None
    box = [round(v, 6) for v in box]
    return box if box[0] < box[2] and box[1] < box[3] else None


def quad_box(points, width, height) -> list[float] | None:
    """Bound an OCR detector's four ordered pixel corners in the original image."""
    try:
        if len(points) != 4:
            return None
        xs, ys = zip(*points, strict=True)
        if not all(isinstance(v, Real) and not isinstance(v, bool) and math.isfinite(v) for v in xs + ys):
            return None
        # Reject collinear points and crossed edges, even when extrema look plausible.
        edges = [(float(xs[i]) - xs[i - 1], float(ys[i]) - ys[i - 1]) for i in range(4)]
        turns = [edges[i - 1][0] * y - edges[i - 1][1] * x for i, (x, y) in enumerate(edges)]
        if not (min(turns) > 0 or max(turns) < 0):
            return None
        return normalized_box((min(xs), min(ys), max(xs), max(ys)), width, height)
    except (TypeError, ValueError, OverflowError):
        return None


def restore_box(box, *, crop=(0, 0, 1, 1), rotation=0, perspective=None) -> list[float] | None:
    """Map a region from a processed image back to its original displayed page.

    Forward order: extract a normalized crop (or one piece of a split page),
    rotate clockwise by a multiple of 90 degrees, then apply an optional
    3x3 homography on normalized column vectors [x, y, 1]. Invert all four
    corners before taking bounds. An unknown transform has no safe fallback.
    """
    src, area = _unit_rect(box), _unit_rect(crop)
    if (not src or not area or isinstance(rotation, bool) or not isinstance(rotation, int)
            or rotation % 90):
        return None
    left, top, right, bottom = area
    points = [(x, y) for x in src[::2] for y in src[1::2]]
    if perspective is not None:
        import numpy as np

        try:
            matrix = np.asarray(perspective, dtype=float)
            if matrix.shape != (3, 3) or not np.isfinite(matrix).all() or np.linalg.cond(matrix) > 1e10:
                return None
            px, py, w = np.linalg.solve(matrix, np.array([(x, y, 1.) for x, y in points]).T)
            # A pole inside the rectangle makes the envelope unbounded.
            if not (np.all(w > 0) or np.all(w < 0)):
                return None
            points = list(zip(px / w, py / w))
        except (np.linalg.LinAlgError, ValueError, TypeError, OverflowError):
            return None
    for _ in range((rotation % 360) // 90):
        points = [(y, 1 - x) for x, y in points]
    xs, ys = zip(*points)
    local = _unit_rect((min(xs), min(ys), max(xs), max(ys)))
    if not local:
        return None
    return normalized_box((left + local[0] * (right - left), top + local[1] * (bottom - top),
                           left + local[2] * (right - left), top + local[3] * (bottom - top)))


class RegionText(str):
    """Keep the old string API. Serialization of the text alone omits geometry."""

    regions: list[dict]

    def __new__(cls, text: str, regions: Iterable[dict] = ()):
        result = super().__new__(cls, text)
        result.regions = []
        for item in regions:
            if not isinstance(item, dict):
                continue
            start, end = item.get("start"), item.get("end")
            if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(result):
                continue
            box = normalized_box(item.get("box"))
            if box is not None and result[start:end].strip():
                result.regions.append(dict(start=start, end=end, box=box))
        return result

    def strip(self, chars=None, /) -> RegionText:
        clean = super().strip(chars)
        if len(clean) == len(self):
            return self
        offset = len(self) - len(self.lstrip(chars))
        return RegionText(clean, (
            dict(start=r["start"] - offset, end=r["end"] - offset, box=r["box"])
            for r in self.regions if offset <= r["start"] and r["end"] <= offset + len(clean)
        ))

    @classmethod
    def from_segments(cls, text: str, segments: Sequence[dict]) -> RegionText:
        """Align in reading order, never by looking up the first equal string.

        Native engines may insert spaces or line breaks between observations.
        A missing or changed non-space token makes the mapping ambiguous.
        """
        text = text.strip()
        cursor, regions = 0, []
        for part in segments:
            if not isinstance(part, dict) or not isinstance(part.get("text"), str):
                return cls(text)
            token = part["text"].strip()
            if not token:
                continue
            while cursor < len(text) and text[cursor].isspace():
                cursor += 1
            if not text.startswith(token, cursor):
                return cls(text)
            end = cursor + len(token)
            regions.append(dict(start=cursor, end=end, box=part.get("box")))
            cursor = end
        return cls(text, regions if cursor == len(text) else ())


def clean_ocr_text(text: str | None) -> str:
    """Use the same LF offsets for drafts, textarea edits and sidecar reads.

    Keep raw engine strings intact. Only CRs in CRLF pairs shorten the text.
    Remap both endpoints before strip() adjusts for leading whitespace.
    """
    if text is None:
        return ""
    if "\r" not in text:
        return text.strip()
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if not isinstance(text, RegionText):
        return normalized.strip()
    removed = [match.start() for match in re.finditer("\r\n", text)]

    def offset(index):
        return index - bisect_left(removed, index)

    return RegionText(normalized, (
        dict(start=offset(r["start"]), end=offset(r["end"]), box=r["box"])
        for r in text.regions
    )).strip()


def native_text(page: pymupdf.Page) -> RegionText:
    """Call on the PDF worker. Share line order and paragraph breaks with the index."""
    from paper_rag.parsers import _pdf_ordered_lines

    bounds, matrix = page.rect, page.rotation_matrix
    segments = []
    for text, rect in _pdf_ordered_lines(page):
        box = None
        if rect is not None:
            # MuPDF text is relative to the unrotated CropBox. The viewer
            # and OCR both see get_pixmap(), which includes page rotation.
            displayed = pymupdf.Rect(rect) * matrix
            box = normalized_box(displayed, bounds.width, bounds.height)
        segments.append(dict(text=text, box=box))
    return RegionText.from_segments("\n".join(item["text"] for item in segments), segments)
