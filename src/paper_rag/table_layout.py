"""Page-local table candidates. Call extract on the PDF worker.

Text and rulings are interpreted in the writing direction, then projected
onto the displayed CropBox. All coordinates returned use the same convention
as scan_proof. Neither a candidate nor an empty cell verifies the original.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, replace
import re
from statistics import median

import pymupdf

from paper_rag.ocr_geometry import normalized_box

_TITLE = re.compile(
    r"^(?:附?表\s*[-.\d一二三四五六七八九十百零〇A-Z]|续表|表\s+|table\s*\w|"
    r".{1,48}?(?:清册|统计表|汇总表|明细表|续表|一览表|报表|表格|情况表)(?:[ （(]|$))",
    re.I,
)
_TABLE_NO = re.compile(r"^(?:附?表|续表|table)\s*\d+(?:[.-]\d+)*(?![\d年])", re.I)
_UNIT = re.compile(
    r"(?<!填报)(?<!编制)(?<!工作)(?<!主管)(?<!用人)"
    r"(?:单位|\bunits?)\s*(?:[：:]|为|is\b)\s*([^\s，,。；;）)】]+)", re.I
)
# Without punctuation require the complete line, a standalone label and a
# concrete unit. A phrase such as “填报单位 名称” is not a measurement.
_SPACED_UNIT = re.compile(
    r"(?:计量|统计|本表)?单位\s+"
    r"([万亿]?元|千?克|公斤|万?吨|毫?升|平方公里|平方米|立方米|公顷|亩|米|公里|"
    r"万?(?:人次|人|户)|件|个|次|辆|台|处|只|家|箱|桶|百分点|[%％])"
)
# The caption, header and row label must use the same period vocabulary.
# Matching just the year in a half-year statement would join unlike tables.
_MONTH = r"(?:\d{1,2}|[一二三四五六七八九十]{1,2})"
_SUBYEAR = (
    rf"(?:{_MONTH}月?(?:至|到|[-~－—–～]){_MONTH}月|"
    rf"{_MONTH}月(?:\d{{1,2}}日|[初末底])?|"
    r"(?:第?[一二三四1-4]季度?|[Qq][1-4]|[上下]半年)(?:初|末|底)?|"
    r"年初至今|(?:年|月|季|期)(?:初|末|底)|全年|本月|本季(?:度)?|本期)"
)
_DATE = re.compile(
    rf"(?<!\d)(?:(?:19|20)\d{{2}}(?:[-./]\d{{1,2}}(?:[-./]\d{{1,2}})?"
    rf"|年(?:度|初至今|[初末底]|{_SUBYEAR})?|{_SUBYEAR})?|{_SUBYEAR})(?:累计)?(?!\d)"
)
_NOTE = re.compile(
    r"^(?:表?注(?:释|\s*\d*)|说明|附注|备注|口径|(?:资料|数据)?来源|notes?|sources?)\s*[：:．.\s]"
    r"|^(?:附?表\s*\d+(?:[.-]\d+)*\s*注|注[（(]附?表\s*\d+(?:[.-]\d+)*[）)])\s*[：:]"
    r"|^(?:[※*①-⑳]|\[\d+\]|页脚说明)",
    re.I,
)
_NUMBER = re.compile(
    r"^[+\-−（(]?(?:\d[\d,.，．]*|[.．]\d+)[%％‰）)]?"
    r"(?:\s*(?![年月日])[a-zA-Z一-龥]{1,4})?(?:[*①-⑳]|\[\d+\])?$"
)
_MISSING = re.compile(r"(?:[-—…－]+|缺测|未报|待核|不详|N/?A)", re.I)
_LIMIT = 4096  # Ambiguous or oversized structures fall back to the physical page.


@dataclass(frozen=True)
class _Part:
    text: str
    box: tuple
    rowspan: int = 1
    colspan: int = 1
    gap: str = " "
    fields: tuple = ()

    @property
    def height(self):
        return self.box[3] - self.box[1]

    @property
    def y(self):
        return (self.box[1] + self.box[3]) / 2

    @property
    def x(self):
        return (self.box[0] + self.box[2]) / 2


def _bounds(boxes):
    left, top, right, bottom = zip(*boxes)
    return min(left), min(top), max(right), max(bottom)


def _bands(parts):
    """Group observations on one baseline, independently of PDF content order."""
    groups = []
    for item in sorted(parts, key=lambda p: p.y):
        if not groups or item.y - groups[-1][0].y > 0.45 * min(
            item.height, groups[-1][0].height
        ):
            groups.append([])
        groups[-1].append(item)
    return [sorted(group, key=lambda p: p.x) for group in groups]


def _grid_boxes(page):
    # Never use form borders or annotation drawings as rulings. find_tables
    # can also temporarily rewrite /Rotate, so isolate those pages.
    if page.rotation or page.first_annot is not None or page.first_widget is not None:
        with pymupdf.open() as copy:
            copy.insert_pdf(
                page.parent,
                from_page=page.number,
                to_page=page.number,
                rotate=0,
                links=False,
                annots=False,
                widgets=False,
            )
            clean = copy[0]
            if (
                clean.rotation
                or clean.first_annot is not None
                or clean.first_widget is not None
            ):
                raise ValueError("unresolved grid")
            return _grid_boxes(clean)
    paths = page.get_drawings()
    if not paths:
        return []
    if sum(len(p["items"]) for p in paths) > _LIMIT:
        raise ValueError("complex drawing")
    try:
        tables = page.find_tables(use_layout=False, paths=paths)
    except TypeError:  # PyMuPDF 1.25 has no layout flag.
        tables = page.find_tables()
    if tables is None:
        raise ValueError("unresolved grid")
    return [list(t.cells) for t in tables.tables if t.cells]


def _inline_fields(text, chars, matrix):
    """Only split printed dividers when we have actual character rectangles."""
    stops = [-1, *(m.start() for m in re.finditer("[｜|]", text)), len(text)]
    if len(stops) == 2:
        return ()
    if stops[1] == 0 and stops[-2] == len(text) - 1:
        stops = stops[1:-1]
    fields = []
    for a, b in zip(stops, stops[1:]):
        token = text[a + 1 : b]
        if not token.strip():
            fields.append(None)
            continue
        start = a + 1 + len(token) - len(token.lstrip())
        rect = _bounds(c["bbox"] for c in chars[start : start + len(token.strip())])
        fields.append(_Part(token.strip(), tuple(pymupdf.Rect(rect) * matrix)))
    return tuple(fields) if len(fields) >= 2 else ()


def _native_parts(page):
    directions = {(1, 0): 0, (0, 1): 90, (-1, 0): 180, (0, -1): 270}
    parts = defaultdict(list)
    flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    # Read only printed content. Page.get_text() may include a FreeText
    # annotation or a form value even when the printed cell is empty.
    display = page.get_displaylist(annots=False)
    content = display.get_textpage(flags=flags)
    if not hasattr(content, "extractRAWDICT"):
        content = pymupdf.TextPage(content)
    unrotate = page.derotation_matrix
    for block in content.extractRAWDICT()["blocks"]:
        for line in block.get("lines", ()):
            direction = directions.get(tuple(round(x, 3) for x in line["dir"]))
            if direction is None or line.get("wmode"):
                continue
            angle = (direction - page.rotation) % 360
            chars = [c for s in line["spans"] for c in s["chars"]]
            text = "".join(c["c"] for c in chars)
            if len(chars) != len(text):
                continue
            # Preserve spaces in a label or value. Split only at real display
            # gaps. A single OCR rectangle has no such character geometry.
            # Display-list coordinates include /Rotate. Remove it before
            # the line's own rotation to meet the original grid coordinates.
            matrix = unrotate * pymupdf.Matrix(-angle)
            fields = _inline_fields(text, chars, matrix)
            pattern = r"\S.*" if fields else r"\S(?:[^\n]*?\S)?(?=\s{2,}|$)"
            prior = 0
            for match in re.finditer(pattern, text.rstrip()):
                rect = _bounds(c["bbox"] for c in chars[match.start() : match.end()])
                box = tuple(pymupdf.Rect(rect) * matrix)
                if box[0] < box[2] and box[1] < box[3]:
                    gap = text[prior : match.start()] or " "
                    parts[angle].append(_Part(match[0], box, gap=gap, fields=fields))
                prior = match.end()
    return parts


def _grid(cells, parts):
    """Map a whole observation to exactly one ruled cell, never slice a value."""
    xs = sorted({x for box in cells for x in box[::2]})
    ys = sorted({y for box in cells for y in box[1::2]})
    h, w = len(ys) - 1, len(xs) - 1
    if h < 2 or w < 2 or h * w > _LIMIT:
        return
    owners = {}
    spans = {}
    for box in cells:
        left, right = xs.index(box[0]), xs.index(box[2])
        top, bottom = ys.index(box[1]), ys.index(box[3])
        for r in range(top, bottom):
            for c in range(left, right):
                if (r, c) in owners:
                    return
                owners[r, c] = (top, left)
        spans[top, left] = box, bottom - top, right - left
    if len(owners) != h * w:
        return
    grouped = defaultdict(list)
    for p in parts:
        key = owners.get((bisect_right(ys, p.y) - 1, bisect_right(xs, p.x) - 1))
        if key is None:
            continue
        box = spans[key][0]
        if (
            p.box[0] < box[0] - 0.1 * p.height
            or p.box[2] > box[2] + 0.1 * p.height
            or p.box[1] < box[1] - 0.25 * p.height
            or p.box[3] > box[3] + 0.25 * p.height
        ):
            return
        grouped[key].append(p)
    matrix = [[None] * w for _ in range(h)]
    for (r, c), (box, rowspan, colspan) in spans.items():
        lines = _bands(grouped[r, c])
        if any(a.box[2] > b.box[0] for line in lines for a, b in zip(line, line[1:])):
            return
        text = "\n".join(
            line[0].text + "".join(p.gap + p.text for p in line[1:]) for line in lines
        )
        matrix[r][c] = _Part(text, box, rowspan, colspan)
    return matrix


def _metadata(text):
    if _NOTE.search(text):
        return "note"
    if _TITLE.search(text):
        return "title"
    standalone = re.sub(r"^(?:计量|统计|本表)\s*(?=单位)", "", text.lstrip("（("))
    if _UNIT.match(standalone) or _SPACED_UNIT.fullmatch(text):
        return "unit"
    if _DATE.fullmatch(text) or _DATE.search(text) and re.match(
        r"^(?:\d|日期|截[至止]|统计时|时间|时点|期间|"
        r"(?:统计|观测|调查|报告)(?:期|日期|年度|时间)|date|as of)",
        text,
        re.I,
    ):
        return "date"
    return ""


def _local_measurement(part, box, height):
    """A short explicit unit in this grid's own caption, never adjacent prose."""
    left, top, right, _ = box
    if (
        len(part.text) > 120
        or top - part.box[3] > 2.5 * height
        or part.box[0] < left - height
        or part.box[2] > right + height
        or re.search(
            r"上表|下表|前表|后表|左表|右表|上页|下页|上期|原单位|工作单位|用人单位|主管单位|本栏|此列|本列|其中|例如|举例|假设|换算|不含|另计|除外|。",
            part.text,
        )
    ):
        return False
    match = _UNIT.search(part.text)
    return bool(
        match
        and re.search(
            r"(?:[（(，,；;、【｜|·\s]|计量|统计|本表)$", part.text[: match.start()]
        )
    )


def _wraps_note(previous, part):
    """A tight continuation can carry an exception even without a comma."""
    height = previous.height
    gap = part.box[1] - previous.box[3]
    indent = abs(part.box[0] - previous.box[0])
    if (
        _metadata(part.text)
        or _NUMBER.fullmatch(part.text)
        or part.fields
        or _UNIT.search(part.text)
        or previous.text.endswith(("。", ".", "！", "!", "？", "?"))
    ):
        return False
    if previous.text.endswith(("，", "、", "；", "：", ",", ":")):
        return gap < height and indent <= 3 * height
    return (
        gap <= 0.8 * height
        and indent < 0.5 * height
        and abs(part.height - height) < 0.15 * height
        and part.y - previous.y > 0.6 * height
    )


def _unit_pair(group):
    """Two printed runs separated by a small gap, never entire columns."""
    if len(group) != 2:
        return None
    label, value = group
    text = label.text + value.gap + value.text
    if (
        _SPACED_UNIT.fullmatch(text)
        and 0 <= value.box[0] - label.box[2] <= 4 * label.height
        and abs(value.height - label.height) <= 0.2 * label.height
    ):
        return _Part(text, _bounds((label.box, value.box)))
    return None


def _nearby(parts, box, height):
    """Stop at intervening text. Do not collect a neighbouring table's notes."""
    left, top, right, bottom = box
    nearby = [
        p
        for p in parts
        if left - height < p.x < right + height or left - height < p.box[0] < right
    ]
    before = _bands(p for p in nearby if p.y < top)
    after = _bands(p for p in nearby if p.y > bottom)
    found = []
    edge = top
    for i in reversed(range(max(0, len(before) - 5), len(before))):
        group = before[i]
        if pair := _unit_pair(group):
            group = [pair]
        # A continuation page may leave the unit/date line empty. Allow
        # that extra whitespace for a lone numbered caption over this grid.
        numbered = (
            not found
            and len(group) == 1
            and _TABLE_NO.match(group[0].text)
            and left - height <= group[0].box[0] < right
            and group[0].box[2] <= right + height
        )
        if edge - max(p.box[3] for p in group) > height * (5 if numbered else 3):
            break
        roles = [_metadata(p.text) for p in group]
        # A wrapped title can end in e.g. “情况表” (itself a possible
        # caption). Only join lines with a nearby, explicit numbered start.
        if len(group) == 1 and roles[0] in ("", "title"):
            lines = [group[0]]
            for above in reversed(before[max(0, i - 2) : i]):
                if _TABLE_NO.match(lines[0].text) or len(above) != 1:
                    break
                p = above[0]
                if (
                    lines[0].box[1] - p.box[3] > 1.5 * height
                    or min(abs(p.box[0] - lines[0].box[0]), abs(p.x - lines[0].x))
                    > 2 * height
                    or _metadata(p.text) not in ("", "title")
                    or re.search(r"[。！？]", lines[0].text)
                ):
                    break
                lines.insert(0, p)
                if _TABLE_NO.match(p.text):
                    found[:0] = [("title", item) for item in lines]
                    break
            if len(lines) > 1 and _TABLE_NO.match(lines[0].text):
                break
        if (
            roles == [""]
            and not found
            and group is before[-1]
            and _local_measurement(group[0], box, height)
        ):
            roles[0] = "unit"
        if any(role in ("note", "") for role in roles):
            break
        found[:0] = list(zip(roles, group))
        if "title" in roles:
            break
        edge = min(p.box[1] for p in group)
    edge = bottom
    title = next((p.text for key, p in found if key == "title"), "")
    identifier = _TABLE_NO.match(title)
    for group in after[:8]:
        p = group[0]
        gap = p.box[1] - edge
        # A smaller note can sit below a band of whitespace. Require an
        # explicit marker aligned to this grid and no intervening content.
        distant = (
            edge == bottom
            and len(group) == 1
            and _NOTE.search(p.text)
            and abs(p.box[0] - left) <= 2 * height
            and p.box[2] <= right + height
            and p.height <= 1.05 * height
        )
        if gap > height * (5 if distant else 2.5):
            break
        if _NOTE.search(p.text):
            ref = _TABLE_NO.match(p.text.lstrip("注（("))
            if ref and (
                not identifier
                or "".join(ref[0].split()) != "".join(identifier[0].split())
            ):
                break
        elif not (
            found
            and found[-1][0] == "note"
            and len(group) == 1
            and _wraps_note(found[-1][1], p)
        ):
            break
        found.extend(("note", p) for p in group)
        edge = max(p.box[3] for p in group)
    return found


def _numbers(row):
    return any(p and _NUMBER.fullmatch(p.text) for p in row[1:])


def _heading(row):
    values = [p.text for p in row[1:] if p and p.text]
    if any(_MISSING.fullmatch(s) for s in values):
        return False
    numbers = [s for s in values if _NUMBER.fullmatch(s)]
    # A single bare four-digit quantity is not evidence for a year column.
    if len(numbers) == len(values) == 1 and numbers[0].isdigit():
        return False
    return all(_DATE.fullmatch(s) for s in numbers)


def _year_subhead(upper, lower, first):
    """A repeated, unmerged year may have a labelled second header tier."""
    if (
        len(upper) < 3
        or not (lower[0] and lower[0].text and first[0] and first[0].text)
        or not _numbers(first)
        or not all(
            p and p.text and p.colspan == p.rowspan == 1
            for row in (upper, lower)
            for p in row[1:]
        )
    ):
        return False
    years = [p.text for p in upper[1:]]
    labels = [p.text for p in lower[1:]]
    if (
        len(set(years)) == len(years)
        or not all(re.fullmatch(r"(?:19|20)\d{2}(?:年度?)?", s) for s in years)
        or any(_NUMBER.fullmatch(s) for s in labels)
        or len(set(zip(years, labels))) != len(labels)
    ):
        return False
    # A named observation with categorical values must remain in the body.
    # Require a header stub and period cues, or an explicit metric axis.
    stub = lower[0].text
    if stub in {"指标", "指标名称", "统计指标", "时段", "时期"}:
        return True
    return (
        (upper[0] and upper[0].text in {"年度", "年份", "年", stub})
        or stub in {"项目", "名称", "类别", "品名", "地区", "区域", "分项"}
    ) and all(_DATE.search(s) or re.search(r"当期|累计|本年", s) for s in labels)


def _header_depth(matrix):
    """Cross a baseline only if it continues the header, never a data span."""
    if not _heading(matrix[0]):
        return 0
    depth = 1
    reach = 1
    for i, row in enumerate(matrix[:-1]):
        following = matrix[i + 1]
        reach = max(reach, max((i + p.rowspan for p in row if p), default=0))
        if not _heading(following):
            break
        # An aligned second line often has no repeated row-name heading.
        # Require visible subheadings and a numeric row below. Missing
        # subheadings remain unresolved in _conflicts.
        wrapped = (
            i + 2 < len(matrix)
            and not (following[0] and following[0].text)
            and any(p and p.text for p in following[1:])
            and _numbers(matrix[i + 2])
        )
        if not (
            reach > depth
            or any(p and p.colspan > 1 for p in row)
            or wrapped
            or (i == 0 and len(matrix) >= 3 and _year_subhead(row, following, matrix[2]))
        ):
            break
        depth += 1
    return depth


def _conflicts(headers, width):
    """A merged child cannot choose between two parent paths.

    Likewise an empty leaf is not another name for its parent. Keep its
    position and visible text available for review, but do not calculate.
    """
    bad = set()
    previous = [None] * width
    covered_until = [0] * width
    for i, level in enumerate(headers):
        for col, part in enumerate(level):
            if not part:
                if i and col and covered_until[col] <= i:
                    bad.add(col + 1)
                continue
            end = col + part.colspan
            if (
                not part.text.strip()
                or (part.colspan > 1 and i + part.rowspan == len(headers))
                or (i and len(set(previous[col:end])) > 1)
            ):
                bad.update(range(col + 1, end + 1))
            previous[col:end] = [(i, col)] * part.colspan
            covered_until[col:end] = [i + part.rowspan] * part.colspan
    return sorted(bad)


def _top_level(upper, lower, first):
    """Accept centred parent headings only when they partition all subcolumns."""
    if (
        len(upper) < 2
        or len(upper) > len(lower)
        or any(_metadata(p.text) not in ("", "date") for p in upper)
        or not _heading(upper)
        or not _heading(lower)
        or not _numbers(first)
    ):
        return
    # A leftmost label may run across both heading lines.
    shared = len(first) == len(lower) + 1 and upper[0].box[2] < lower[0].box[0]
    leaves = [upper[0], *lower] if shared else lower
    if len(first) != len(leaves) or len(upper) >= len(leaves):
        return
    height = median(p.height for p in leaves)
    if lower[0].y - upper[0].y > 3 * height:
        return
    owners = defaultdict(list)
    lone_label = leaves[0].box[2] < upper[0].box[0]
    for c, leaf in enumerate(leaves):
        if not c and lone_label:
            continue
        dist = sorted((abs(leaf.x - p.x), i) for i, p in enumerate(upper))
        if dist[1][0] - dist[0][0] < height / 2:
            return
        owners[dist[0][1]].append(c)
    top = [None] * len(leaves)
    for i, parent in enumerate(upper):
        children = owners[i]
        if not children or (i and len(children) < 2):
            return
        center = (leaves[children[0]].x + leaves[children[-1]].x) / 2
        if abs(center - parent.x) > height:
            return
        top[children[0]] = replace(
            parent, colspan=len(children), rowspan=2 if shared and i == 0 else 1
        )
    return leaves, [top, [None, *lower] if shared else lower]


def _sections(parts):
    """Keep side-by-side captions separate only with a visible empty gutter."""
    cuts = set()
    titles = [p for p in parts if _TITLE.search(p.text)]
    for band in _bands(titles):
        for left, right in zip(band, band[1:]):
            start = right.box[0] - right.height
            if left.box[2] > start or any(p.box[0] < start < p.box[2] for p in parts):
                return
            cuts.add(start)
    sections = defaultdict(list)
    cuts = sorted(cuts)
    for p in parts:
        sections[bisect_right(cuts, p.x)].append(p)
    yield from sections.values()


def _aligned(parts, *, partial=False):
    """Match actual x intervals to a header. Never compact a sparse data row."""
    groups = _bands(parts)
    i = 0
    while i < len(groups):
        header = groups[i]
        i += 1
        if _unit_pair(header):
            continue
        if len(header) == 1 and header[0].fields:
            matrix = [header[0].fields]
            while i < len(groups) and len(groups[i]) == 1 and groups[i][0].fields:
                if groups[i][0].y - groups[i - 1][0].y > 4 * header[0].height:
                    break
                matrix.append(groups[i][0].fields)
                i += 1
            end = next(
                (j for j, row in enumerate(matrix) if len(row) != len(matrix[0])),
                len(matrix),
            )
            # Preserve the prefix only if its caller can report the omitted
            # suffix. Without coverage metadata keep the strict legacy result.
            if (partial or end == len(matrix)) and end * len(matrix[0]) <= _LIMIT:
                yield matrix[:end]
            continue
        tier = i + 1 < len(groups) and _top_level(header, groups[i], groups[i + 1])
        if tier:
            header, matrix = tier
            i += 1
        elif (
            len(header) < 2
            or not _heading(header)
            or all(_metadata(p.text) for p in header)
            or any(_metadata(p.text) in ("title", "note") for p in header)
        ):
            continue
        else:
            matrix = [header]
        height = median(p.height for p in header)
        bad = False
        while i < len(groups):
            group = groups[i]
            if group[0].y - groups[i - 1][0].y > 4 * height or _metadata(
                group[0].text
            ) in ("title", "note", "unit"):
                break
            if len(group) == 1 and not _NUMBER.fullmatch(group[0].text):
                break
            if not _numbers(group) and len(group) == len(header) and len(matrix) > 1:
                if i + 1 < len(groups) and _numbers(groups[i + 1]) and _heading(group):
                    break
            i += 1
            row = [None] * len(header)
            for p in group:
                matches = [
                    j
                    for j, head in enumerate(header)
                    if min(p.box[2], head.box[2]) > max(p.box[0], head.box[0])
                ]
                if len(matches) != 1 or row[matches[0]] is not None:
                    bad = True
                    break
                row[matches[0]] = p
            matrix.append(row)
            if bad or len(matrix) * len(header) > _LIMIT:
                bad = True
                break
        if not bad and len(matrix) >= 2 and any(_numbers(row) for row in matrix[1:]):
            yield matrix


def _row_groups(body, paths, method, project):
    """Read a ruled parent cell once. Never propagate a measure or an empty label."""
    if method != "grid" or len(paths) < 3 or not all(paths[:2]) or paths[0] == paths[1]:
        return []
    # If either heading denotes a measure, date or unit we cannot establish
    # that the first two fields identify the observation.
    if any(
        _DATE.fullmatch(h)
        or re.search(
            r"单位|金额|合计|数值|单价|比例|总计|百分|价格|比率|数量|日期|年月|年度|%|％|"
            r"\b(?:unit|count|total|amount|rate|date|price)\b",
            h,
            re.I,
        )
        for h in paths[:2]
    ):
        return []
    groups = []

    def is_name(p):
        return (
            p
            and p.colspan == 1
            and p.text.strip()
            and not _NUMBER.fullmatch(p.text)
            and not _MISSING.fullmatch(p.text)
            and not _DATE.fullmatch(p.text)
            and re.search(r"[A-Za-z\u3400-\u9fff]", p.text)
            and not re.fullmatch(r"[零〇一二三四五六七八九十百千万亿点两]+", p.text)
        )

    for i, row in enumerate(body):
        parent = row[0]
        if not is_name(parent) or parent.rowspan <= 1 or i + parent.rowspan > len(body):
            continue
        children = body[i : i + parent.rowspan]
        if any(r[0] is not None for r in children[1:]):
            continue
        if not all(is_name(r[1]) and r[1].rowspan == 1 for r in children):
            continue
        if len({"".join(r[1].text.split()).casefold() for r in children}) != len(
            children
        ):
            continue
        groups.append(
            dict(
                row=i + 1,
                rowspan=parent.rowspan,
                text=parent.text,
                box=project(parent.box),
            )
        )
    return groups


def _one(matrix, parts, project, method, rotation):
    if not matrix:
        return
    width = len(matrix[0])
    embedded = []
    for end, roles in ((0, ("title", "date", "unit")), (-1, ("note",))):
        while (
            matrix and (p := matrix[end][0]) and p.colspan == width and p.rowspan == 1
        ):
            role = _metadata(p.text)
            if role not in roles:
                break
            embedded.append((role, p))
            matrix = matrix[1:] if end == 0 else matrix[:-1]
    if len(matrix) < 2:
        return
    depth = _header_depth(matrix)
    headers, body = matrix[:depth], matrix[depth:]
    if any(p and i + p.rowspan > depth for i, row in enumerate(headers) for p in row):
        return  # The header itself crosses the proposed data boundary.
    if not any(_numbers(row) for row in body) and not (
        method == "grid" and headers and any(row[0] and row[0].text for row in body)
    ):
        return
    # Keep the original positions of independently bounded cells. A merged
    # body value cannot be attributed to any of the rows/columns it spans.
    merged = [
        dict(row=r, col=c, rowspan=p.rowspan, colspan=p.colspan, box=project(p.box))
        for r, row in enumerate(body, 1)
        for c, p in enumerate(row, 1)
        if p and (p.colspan > 1 or p.rowspan > 1)
    ]
    blocked = {
        (r, c)
        for span in merged
        for r in range(span["row"], span["row"] + span["rowspan"])
        for c in range(span["col"], span["col"] + span["colspan"])
    }
    pieces = [p for row in matrix for p in row if p]
    bounds = _bounds(p.box for p in pieces + [p for _, p in embedded])
    scale = median(p.height for p in parts)
    context = _nearby(parts, bounds, scale)
    if embedded:
        context = [
            (key, p)
            for key, p in context
            if key == "note" or key not in dict(embedded)
        ]
        context.extend(embedded)
    context.sort(key=lambda v: (v[1].y, v[1].x))
    title = "\n".join(p.text for key, p in context if key == "title")
    columns = [[] for _ in range(width)]
    head_rows = []
    for r, row in enumerate(headers, 1):
        level = []
        for c, p in enumerate(row):
            if p is None:
                continue
            if p.text:
                for j in range(c, c + p.colspan):
                    columns[j].append(p.text)
            level.append(
                dict(
                    text=p.text,
                    box=project(p.box),
                    row=r,
                    col=c + 1,
                    colspan=p.colspan,
                    rowspan=p.rowspan,
                )
            )
        head_rows.append(level)
    paths = [" / ".join(names) for names in columns]
    conflicts = _conflicts(headers, width)
    groups = _row_groups(body, paths, method, project)
    group_starts = {g["row"] for g in groups}
    merged = [m for m in merged if m["col"] != 1 or m["row"] not in group_starts]
    labels = [p.text for role, p in context if role != "note"]
    dates = {m[0] for label in labels for m in _DATE.finditer(_TABLE_NO.sub("", label))}
    # A date or unit attached to just one column is not a table-wide default.
    column_dates = [{m[0] for m in _DATE.finditer(path)} for path in paths[1:]]
    if all(column_dates):
        dates.update(*column_dates)
    # “单位：元，户” or “单位：元 / 户” is not a safe table-wide 元.
    units = set()
    for label in labels:
        if spaced := _SPACED_UNIT.fullmatch(label):
            units.add(spaced[1])
        for m in _UNIT.finditer(label):
            units.add(m[1])
            if re.match(
                r"\s*[,，、/／;；]| +(?:每|[万亿]?元|人|次|户|吨|箱|公斤|千克|件|亩)",
                label[m.end() :],
            ):
                units.add("")
    return dict(
        **({"merged": merged} if merged else {}),
        **({"label_groups": groups} if groups else {}),
        **({"ambiguous_columns": conflicts} if conflicts else {}),
        title=title,
        unit=next(iter(units)) if len(units) == 1 else "",
        date=next(iter(dates)) if len(dates) == 1 else "",
        box=project(bounds),
        notes=[p.text for role, p in context if role == "note"],
        context=[
            dict(
                role=role, text=p.text, box=project(p.box),
                **({"has_unit": True} if role == "title" and _UNIT.search(p.text) else {}),
            )
            for role, p in context
        ],
        columns=paths,
        headers=head_rows,
        method=method,
        rotation=rotation,
        rows=[
            [
                dict(
                    text=p.text if p and (r, c + 1) not in blocked else "",
                    box=project(p.box) if p and (r, c + 1) not in blocked else None,
                    **({"blocked": True} if (r, c + 1) in blocked else {}),
                    row=r,
                    col=c + 1,
                    header=paths[c],
                )
                for c, p in enumerate(row)
            ]
            for r, row in enumerate(body, 1)
        ],
    )


def _collect(parts, grids, project, rotation, method, unresolved, *, partial=False):
    """Account for rejected grids and unassigned table-like text separately.

    A failed grid stays out of alignment inference: ignoring rulings could
    turn a merged value into a plausible but wrongly attributed number.
    """
    tables = []
    claimed = set()
    outside = parts
    for cells, ambiguous in grids:
        bounds = _bounds(cells)
        x0, y0, x1, y1 = bounds
        outside = [p for p in outside if not (x0 <= p.x <= x1 and y0 <= p.y <= y1)]
        matrix = None if ambiguous else _grid(cells, parts)
        if table := _one(matrix, parts, project, "grid", rotation):
            tables.append(table)
            continue
        context = _nearby(parts, bounds, median(p.height for p in parts))
        title = "\n".join(p.text for role, p in context if role == "title")
        claimed.update(tuple(project(p.box)) for _, p in context)
        gap = dict(box=project(bounds), reason="表格的行列归属不清，请核对原图")
        if title:
            gap["title"] = title[:80]
        if gap not in unresolved:
            unresolved.append(gap)
    for section in _sections(outside):
        for matrix in _aligned(section, partial=partial):
            if table := _one(matrix, section, project, method, rotation):
                tables.append(table)
                claimed.update(
                    tuple(project(p.box)) for row in matrix for p in row if p
                )
    for t in tables:
        claimed.update(tuple(item["box"]) for item in t["context"])
    # Also catch an unruled second table or an unassigned tail of a table.
    # A leftover observation is a lead, never an inferred cell or row number.
    for band in _bands(outside):
        group = [
            p
            for p in band
            if not any(tuple(project(q.box)) in claimed for q in p.fields or (p,) if q)
        ]
        if not group:
            continue
        for p in group:
            role = _metadata(p.text)
            if role == "title":
                unresolved.append(
                    dict(
                        box=project(p.box),
                        title=p.text[:80],
                        reason="疑似表题，未能对应到表格",
                    )
                )
            elif role in ("unit", "note"):
                unresolved.append(
                    dict(
                        box=project(p.box),
                        reason="单位或注释未能对应到表格",
                        **({"note": p.text[:120]} if role == "note" else {}),
                    )
                )
        # This is an unassigned band, not a data row. There is no known
        # label column to skip, and a lone value may be the missing tail.
        orphan = bool(tables or grids) and _NUMBER.fullmatch(group[0].text)
        if (
            orphan
            or _numbers(group)
            or any(p.fields or re.search(r"[｜|].*\d|\d\s+\d", p.text) for p in group)
        ):
            unresolved.append(
                dict(
                    box=project(_bounds(p.box for p in group)),
                    reason="疑似表内文字，未能确定行列",
                )
            )
    return tables


def extract(page: pymupdf.Page, *, unresolved=None) -> list[dict]:
    """Extract read-only candidates on one PDF page. [] means use page review."""
    partial = unresolved is not None
    if unresolved is None:
        unresolved = []
    try:
        groups = _native_parts(page)
        if not groups:
            return []
        if sum(map(len, groups.values())) > _LIMIT:
            unresolved.append(dict(box=None, reason="原页文字过密，请核对版面"))
            return []
        grids = _grid_boxes(page)
        points = (
            {
                a: [pymupdf.Point(p.x, p.y) * pymupdf.Matrix(a) for p in parts]
                for a, parts in groups.items()
            }
            if grids and len(groups) > 1
            else {}
        )
        directions = []
        for grid in grids:
            bounds = pymupdf.Rect(_bounds(grid))
            directions.append(
                {
                    a
                    for a, positions in points.items()
                    if any(pos in bounds for pos in positions)
                }
                if points
                else set(groups)
            )
        tables = []
        for angle, parts in groups.items():
            to_display = pymupdf.Matrix(angle) * page.rotation_matrix

            def project(box):
                rect = pymupdf.Rect(box) * to_display
                result = normalized_box(rect, page.rect.width, page.rect.height)
                if not result:
                    raise ValueError("off page")
                return result

            upright = pymupdf.Matrix(-angle)
            cells = [
                ([tuple(pymupdf.Rect(box) * upright) for box in grid], len(angles) != 1)
                for grid, angles in zip(grids, directions)
                if angle in angles or (not angles and angle == next(iter(groups)))
            ]
            tables.extend(
                _collect(
                    parts,
                    cells,
                    project,
                    (angle + page.rotation) % 360,
                    "aligned",
                    unresolved,
                    partial=partial,
                )
            )
        return sorted(tables, key=lambda t: (t["box"][1], t["box"][0]))
    except (ValueError, RuntimeError, TypeError, OverflowError):
        unresolved.append(dict(box=None, reason="原页版面未能可靠定位"))
        return []


def from_regions(text: str, regions: list[dict], *, unresolved=None) -> list[dict]:
    """Use one already version-checked OCR layer. Unmapped text can hide a cell."""
    if unresolved is None:
        unresolved = []
    parts = _ocr_parts(text, regions)
    if not parts:
        unresolved.append(dict(box=None, reason="识别文字与原图位置无法逐项对应"))
        return []
    tables = _collect(parts, [], list, 0, "ocr", unresolved)
    if not tables and not unresolved:
        unresolved.append(dict(box=None, reason="识别稿未能确定行列"))
    return tables


def _ocr_parts(text, regions):
    if (
        not isinstance(text, str)
        or not isinstance(regions, list)
        or len(regions) > _LIMIT
    ):
        return []
    parts = []
    last = 0
    for region in regions:
        if not isinstance(region, dict):
            return []
        a, b = region.get("start"), region.get("end")
        box = normalized_box(region.get("box"))
        if (
            type(a) is not int
            or type(b) is not int
            or not last <= a < b <= len(text)
            or text[last:a].strip()
            or not box
            or not text[a:b].strip()
        ):
            return []
        parts.append(_Part(text[a:b], tuple(box)))
        last = b
    if text[last:].strip():
        return []
    return parts
