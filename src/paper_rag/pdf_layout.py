"""Read native PDF lines on the PDF worker, without changing the page.

A table flag is a reason to keep physical rows together, never a claim about
cell boundaries. Use table_layout for those. Boxes are relative to the
unrotated CropBox as expected by ocr_geometry.native_text.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
import re
from statistics import median

import pymupdf

Box = tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class Line:
    text: str
    box: Box
    size: float
    block: int
    bold: bool = False
    column: int = 0  # 1-based within a multi-column section, 0 if undivided
    table: bool = False
    baseline: float = 0
    horizontal: bool = True
    # Optional evidence for non-horizontal lines. These fields never change
    # reading order. Vertical writing and mixed inks are intentionally unknown.
    direction: tuple[float, float] | None = None
    ink: tuple[int, int] | None = None  # RGB, alpha (0..255)


def _reading_frame(page, blocks):
    """Find a strong writing direction in *display* coordinates.

    /Rotate can turn an upright text stream sideways or undo a sideways
    stream. Only a majority of horizontal-writing glyphs can define a new
    frame. Vertical writing and slanted text never vote for a quarter turn.
    """
    angles = {(1, 0): 0, (0, 1): 90, (-1, 0): 180, (0, -1): 270}
    votes = Counter()
    total = 0
    for block in blocks:
        for line in block.get("lines", ()):
            weight = min(64, sum(len(s["text"].strip()) for s in line["spans"]))
            total += weight
            if line["wmode"]:
                continue
            direction = tuple(round(v, 2) for v in line["dir"])
            if direction in angles:
                votes[angles[direction]] += weight
    angle = max(votes, key=votes.get, default=page.rotation)
    if votes[angle] * 2 <= total:
        angle = page.rotation
    upright = pymupdf.Matrix(-angle)
    bounds = page.rect * upright
    upright.e, upright.f = -bounds.x0, -bounds.y0
    return upright, bounds.width, bounds.height


def _observations(page):
    # get_text also reads the appearance streams of FreeText and form fields.
    # get_displaylist is content-only with annots=False and does not temporarily
    # rewrite /Rotate on the caller's page.
    flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    flags |= getattr(pymupdf, "TEXT_COLLECT_VECTORS", 0)
    display = page.get_displaylist(annots=False)
    content = display.get_textpage(flags=flags)
    if not hasattr(content, "extractDICT"):
        content = pymupdf.TextPage(content)
    blocks = content.extractDICT()["blocks"]
    upright, width, height = _reading_frame(page, blocks)
    transform = upright != pymupdf.Identity

    def box(rect):
        return tuple(pymupdf.Rect(rect) * upright) if transform else tuple(rect)

    lines, rules, seen = [], [], set()
    for block in blocks:
        if block["type"] == 3 and block.get("isrect"):
            left, top, right, bottom = box(block["bbox"])
            if bottom - top <= 4 and right - left > 30:
                rules.append((left, (top + bottom) / 2, right))

    # Preserve the old block-break convention independently of vector blocks.
    def block_order(block):
        left, _, _, bottom = box(block["bbox"])
        return bottom, left

    text_blocks = sorted((b for b in blocks if b["type"] == 0), key=block_order)
    for block_id, block in enumerate(text_blocks):
        for item in block["lines"]:
            spans = item["spans"]
            text = "".join(s["text"] for s in spans).rstrip()
            rect = box(item["bbox"])
            # Exactly coincident overprint only. Even a slight offset can
            # denote a different observation. Never deduplicate across cells.
            if not text.strip() or (text, rect) in seen:
                continue
            seen.add((text, rect))
            style = max(spans, key=lambda s: len(s["text"].strip()))
            origin = pymupdf.Point(style["origin"])
            direction = pymupdf.Point(item["dir"])
            if transform:
                origin *= upright
                direction *= upright
                direction -= pymupdf.Point(0, 0) * upright
            horizontal = not item["wmode"] and direction.x > 0.99
            slope = ink = None
            if not horizontal and not item["wmode"]:
                slope = (direction.x, direction.y)
                inks = {(s["color"], s.get("alpha", 255)) for s in spans if s["text"].strip()}
                if len(inks) == 1:
                    ink = inks.pop()
            lines.append(
                Line(
                    text,
                    rect,
                    style["size"],
                    block_id,
                    bold=bool(style["flags"] & pymupdf.TEXT_FONT_BOLD),
                    baseline=origin.y if horizontal else rect[1],
                    horizontal=horizontal,
                    direction=slope,
                    ink=ink,
                )
            )
    return lines, rules, width, height, ~upright


def _rows(lines):
    rows = []
    for line in sorted(lines, key=lambda s: s.baseline):
        if not rows or line.baseline - rows[-1][0].baseline > 0.36 * min(
            line.size, rows[-1][0].size
        ):
            rows.append([])
        rows[-1].append(line)
    for row in rows:
        row.sort(key=lambda s: s.box[0])
    return rows


_VALUE = re.compile(
    r"(?:[（(]?[+−\-±]?(?:[\d.,，．]+)(?:[%％‰]|[a-zA-Z一-龥]{1,3})?[）)]?[*①-⑳]*"
    r"|[—…－-]+|缺测|未报|N/?A)",
    re.I,
)
_TABLE = re.compile(r"^(?:续?表|附表|table)\s*[\d一二三四五六七八九十A-Z]", re.I)
_CAPTION = re.compile(
    r"^(?:图|附图|fig(?:ure)?\.?)\s*[\d一二三四五六七八九十A-Z]"
    r"|^(?:表?注释?|资料来源|来源|notes?|source)\s*[：:.]"
    r"|^[①-⑳※]",
    re.I,
)
_BAND_TITLE = re.compile(
    r"^(?:第\s*[\d一二三四五六七八九十百〇零]+\s*(?:章|节|篇|编|部分)|[一二三四五六七八九十]+、|"
    r"(?:part|chapter|section)\s+[\divxlcdm]+\b|\d+(?:[.．]\d+){1,3}\s*[^\d.．])",
    re.I,
)
_PAGE = re.compile(r"^(?:(?:第|p(?:age)?\.?)\s*)?[-—–]?\s*\d{1,5}\s*[-—–页]?$", re.I)


def _table_rows(rows, rules, em):
    """Start at aligned values or ruling pairs. Include nearby compact headers.

    Short strings alone are ambiguous: parallel two-column paragraphs often
    share all their baselines. Three narrow entries can be a yearbook row,
    while three broad sentences are evidence for prose columns.
    """

    def compact(row, limit):
        return all(
            s.box[2] - s.box[0] <= limit * em
            and not s.text.endswith(("。", "！", "？", "；", "!", "?"))
            for s in row
        )

    # Overprints and unresolved overlaps are observations, not adjacent cells.
    aligned = {
        i
        for i, row in enumerate(rows)
        if len(row) > 1 and all(a.box[2] <= b.box[0] for a, b in zip(row, row[1:]))
    }
    numeric = {
        i for i in aligned if any(_VALUE.fullmatch(s.text.strip()) for s in rows[i])
    }
    marked = set()
    # Keep work proportional to page text even for very detailed vector art.
    if len(rules) > 256:
        rules = []
    for i, row in enumerate(rows):
        if i not in aligned:
            continue
        left, right, y = row[0].box[0], row[-1].box[2], row[0].baseline
        bounds = [
            h
            for x, h, end in rules
            if x <= left and end >= right and abs(h - y) <= 4 * em
        ]
        titled = (
            i
            and y - rows[i - 1][0].baseline <= 4 * em
            and _TABLE.match(rows[i - 1][0].text.strip())
        )
        # Two isolated label/value pairs without headers, title or rules
        # also occur as parallel snippets. Keep their legacy order.
        neighbours = [
            j
            for j in (i - 1, i + 1)
            if j in aligned and abs(rows[j][0].baseline - y) < 3.3 * em
        ]
        supported = (
            len(row) > 2
            or len(neighbours) == 2
            or any(j not in numeric for j in neighbours)
        )
        if (
            bounds
            and min(bounds) < y < max(bounds)
            or titled
            or i in numeric
            and supported
            or len(row) >= 3
            and compact(row, 7)
        ):
            marked.add(i)
    for start in sorted(marked):
        # Include multi-level headers, sparse rows, and a blank cell between
        # values, but do not carry table membership into a separate paragraph.
        for step in (-1, 1):
            i = start + step
            while 0 <= i < len(rows) and i not in marked:
                row, prior = rows[i], rows[i - step]
                if abs(row[0].baseline - prior[0].baseline) > 3.3 * em:
                    break
                if i not in aligned or not compact(row, 12):
                    break
                if len(row) != len(prior) and i not in numeric:
                    break
                if abs(row[0].box[0] - prior[0].box[0]) >= em:
                    break
                marked.add(i)
                i += step
    return marked


def _starts(lines, width, em):
    """Locate repeated left edges instead of assuming a gutter at page centre."""
    clusters = []
    for line in sorted(lines, key=lambda s: s.box[0]):
        if not clusters or line.box[0] - clusters[-1][0].box[0] > em:
            clusters.append([])
        clusters[-1].append(line)
    edges = []
    for cluster in sorted(clusters, key=len, reverse=True):
        if len(cluster) < 2:
            break
        x = cluster[0].box[0]
        if max(s.baseline for s in cluster) - min(
            s.baseline for s in cluster
        ) >= em and all(abs(x - other) >= 0.16 * width for other in edges):
            edges.append(x)
            if len(edges) == 3:
                break
    return sorted(edges)


def _columns(lines, width, em):
    edges = _starts(lines, width, em)
    if len(edges) < 2:
        return lines
    # Require a clear gap before each new column. A line crossing it is a
    # local separator, so the next section can resume at the top left.
    cuts = [x - 0.5 * em for x in edges[1:]]
    ordered = []
    run = []

    def parallel(a, b):
        # Staggered quotations/indents can form two clusters with overlapping
        # vertical ranges but no lines actually beside each other.
        j = 0
        for left in a:
            while j < len(b) and b[j].baseline < left.baseline - em:
                j += 1
            if j < len(b) and abs(b[j].baseline - left.baseline) <= em:
                return True
        return False

    def flush():
        cols = [
            [s for s in run if x0 <= s.box[0] < x1]
            for x0, x1 in zip([-float("inf"), *cuts], [*cuts, float("inf")])
        ]
        cols = [c for c in cols if c]
        # No reordering based on an isolated cell, a hanging indent or two
        # non-overlapping runs at different heights.
        if (
            len(cols) > 1
            and all(c[-1].baseline - c[0].baseline >= em for c in cols)
            and min(c[-1].baseline for c in cols) > max(c[0].baseline for c in cols)
            and all(parallel(a, b) for a, b in zip(cols, cols[1:]))
        ):
            for i, column in enumerate(cols, 1):
                ordered.extend(replace(s, column=i) for s in column)
        else:
            ordered.extend(run)
        run.clear()

    for line in lines:
        if any(line.box[0] < cut < line.box[2] for cut in cuts):
            flush()
            ordered.append(line)
        else:
            run.append(line)
    flush()
    return ordered


def _between_columns(rows, i, width, em):
    """A short, isolated line can be a full-width divider in ragged columns.

    Require actual parallel text above and below. Each side can start its
    second column at a different x. Don't use a large vertical gap alone.
    """

    def parallel(side):
        left = min(s.box[0] for s in side)
        return any(s.box[0] - left >= 0.18 * width for s in side)

    y = rows[i][0].baseline
    for step in (-1, 1):
        # Include slightly staggered baselines but do not look past the next
        # pair of lines on either side.
        k = i + step
        if not 0 <= k < len(rows):
            return False
        near = rows[k][0].baseline
        if abs(y - near) > 12 * em:
            return False
        side = list(rows[k])
        k += step
        if 0 <= k < len(rows) and abs(near - rows[k][0].baseline) <= em:
            side.extend(rows[k])
        if not parallel(side):
            return False
    return True


def structure_lines(
    page: pymupdf.Page,
) -> tuple[list[Line], float, float, pymupdf.Matrix]:
    """Return ordered lines, width and height in reading coordinates plus
    the matrix taking a reading rectangle to the displayed page.
    """
    lines, rules, width, height, to_display = _observations(page)
    if not lines:
        return [], width, height, to_display
    em = max(1, median(s.size for s in lines))
    rows = _rows(lines)
    table = _table_rows(rows, rules, em)
    result, band = [], []
    for i, row in enumerate(rows):
        first = row[0]
        text = first.text.strip()
        centre = (first.box[0] + first.box[2]) / 2
        marginal = first.baseline <= 0.08 * height or first.baseline >= 0.92 * height
        gap = first.baseline - rows[i - 1][0].baseline if i else height
        after = (
            rows[i + 1][0].baseline - first.baseline if i + 1 < len(rows) else height
        )
        isolated = len(row) == 1 and min(gap, after) >= em
        # Keep margins, captions and standalone headings in place, including
        # centred headings shorter than the space between two uneven columns.
        separate = (
            i in table
            or any(not s.horizontal for s in row)
            or (
                marginal
                and (
                    first.size < 0.9 * em
                    or _PAGE.fullmatch(text)
                    or isolated
                    and min(gap, after) > 3 * em
                )
            )
            or isolated
            and (
                _TABLE.match(text)
                or _CAPTION.match(text)
                or (
                    _BAND_TITLE.match(text)
                    and not text.endswith(("。", "；", "！", "？", "."))
                    and min(gap, after) > 1.35 * em
                )
                or (
                    min(gap, after) >= 2.4 * em and _between_columns(rows, i, width, em)
                )
                or first.size >= 1.22 * em
                or first.bold
                and first.size > em
                or first.size < 0.9 * em
                and gap > 2 * em
                or abs(centre - width / 2) < 0.08 * width
                and first.box[0] > 0.18 * width
            )
        )
        if separate:
            if band:
                result.extend(_columns(band, width, em))
                band.clear()
            if i in table:
                row = [replace(s, table=True) for s in row]
            result.extend(row)
        else:
            band.extend(row)
    if band:
        result.extend(_columns(band, width, em))
    return result, width, height, to_display


def read_lines(page: pymupdf.Page) -> list[Line]:
    """Use the same reading order, with boxes in unrotated CropBox coordinates.

    Baselines and horizontal flags still describe the main writing direction.
    """
    lines, _, _, to_display = structure_lines(page)
    to_native = to_display * page.derotation_matrix
    if to_native == pymupdf.Identity:
        return lines
    return [replace(s, box=tuple(pymupdf.Rect(s.box) * to_native)) for s in lines]


def iter_lines(lines: Iterable[Line]) -> Iterator[tuple[str, Box | None]]:
    """Yield the legacy paragraph breaks without a second pass over the PDF."""
    previous = None
    for line in lines:
        if previous is not None and line.block != previous:
            yield "", None
        yield line.text, line.box
        previous = line.block


def ordered_lines(page: pymupdf.Page) -> Iterator[tuple[str, Box | None]]:
    yield from iter_lines(read_lines(page))
