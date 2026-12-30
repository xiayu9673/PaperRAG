"""Conservative heading anchors in the verbatim, ordered native PDF layer.

The display label may join title lines. Never splice it into the evidence.
Only detached line data crosses batch boundaries or leaves the PDF worker.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re

import pymupdf

from paper_rag.pdf_layout import Line, iter_lines, structure_lines
from paper_rag.pdf_worker import pdf_session

_CHAPTER = re.compile(
    r"^第\s*[一二三四五六七八九十百〇零两\d][一二三四五六七八九十百〇零两\d\s]*(部分|章|节|篇|编)"
)
_LIST = re.compile(r"^[一二三四五六七八九十百]+[、．]")
_SUB = re.compile(r"^[（(][一二三四五六七八九十百]+[）)]")
_NUMBER = re.compile(
    r"^(\d{1,2}(?:[.．]\d{1,2}){0,4})(?:[.．、](?!\d)\s*|\s+|(?:(?<=[.．]\d)|(?<=[.．]\d\d))(?=[\u3400-\u9fff])|$)"
)
_EN = re.compile(r"^(chapter|part|section|appendix)\s+(?:\d+|[ivxlcdm]+|[a-z])\b", re.I)
_NAMED = re.compile(
    r"Abstract|Introduction|Literature Review|Theoretical Framework|Methodology|Methods|Data|"
    r"Findings|Results|Discussion|Conclusions?|References|Appendix|"
    r"摘要|引言|导论|问题提出|文献综述|理论框架|研究方法|研究设计|研究发现|讨论|结语|结论|参考文献",
    re.I,
)
_NON = re.compile(
    r"^(?:[图表附]\s*[图表]?\s*[\d一二三四五六七八九十]|续表|注[：:]|资料来源|来源[：:]|"
    r"图注|表注|单位[：:]|table\s+\w+|fig(?:ure)?\.?\s*\d|source:|doi\b|https?://|\[\d+\])",
    re.I,
)
_PAGENO = re.compile(
    r"[-—–·\s]*(?:第\s*|p(?:age)?\.?\s*)?\d{1,5}\s*页?(?:\s*(?:/|of|共)\s*\d+\s*页?)?[-—–·\s]*",
    re.I,
)
_TOC = re.compile(r"(?:\.{3,}|…+|·{3,}|⋯+|_{3,}|\s{4,})\s*\d+\s*$")
_CONTENTS = re.compile(r"目\s*录|续\s*目\s*录|(?:table of )?contents", re.I)
# A number separated by a space may still be a measurement. Only strip
# explicitly labelled or decorated folios from a running title.
_FOLIO = r"(?:第\s*\d+\s*页|p(?:age)?\.?\s*\d+|[—–-]\s*\d+\s*[—–-])"
_INLINE_FOLIO = re.compile(rf"(?:^{_FOLIO}\s+|\s+{_FOLIO}$)", re.I)
_NOTICE = re.compile(
    r"[\d：:；;。！？，,（）()％%±≈=<>≤≥]|"
    r"更正|修正|勘误|纠正|改为|应为|撤销|撤回|作废|不|未|非|无|仅|限于|除外|至少|至多|尚待|"
    r"\b(?:correction|errat(?:a|um)|revised|withdrawn|except|only|not|no|excluding|limited)\b",
    re.I,
)
_END = re.compile(r"[。！？；.!?;,，]$")
_UNIT = re.compile(
    r"^(?:[%％‰]|(?:万|亿|千|百)?(?:元|户|吨|人|克|米|里|天|项|例|个|名|座|次|年|月|日|时|点|分|秒|周|公顷|公里|公斤|千瓦|美元)|kg\b|km\b|[\d.])"
)


@dataclass(frozen=True)
class Heading:
    title: str
    level: int
    page: int
    title_end_page: int
    offset: int
    top: float
    first: bool


@dataclass
class Sheet:
    text: str
    lines: list[Line]
    width: float
    height: float
    body: float
    edges: set
    to_display: pymupdf.Matrix


def _edge(line, height):
    if line.box[1] < height * 0.1 or line.box[3] > height * 0.91:
        name = _INLINE_FOLIO.sub("", line.text.strip()).casefold()
        return (name, round(line.box[1] / height * 50), round(line.size))


def _margin_evidence(line):
    # A qualifier can repeat verbatim on consecutive pages. Keep ambiguous
    # notes in the preceding section even when not eligible as title lines.
    name = _INLINE_FOLIO.sub("", line.text.strip())
    # A repeated chapter number belongs to its running title.
    if prefix := _CHAPTER.match(name) or _EN.match(name):
        name = name[prefix.end():].strip()
    return bool(line.table or _NOTICE.search(name) or _END.search(name) or _NON.match(name))


def _sheet(page):
    lines, width, height, to_display = structure_lines(page)
    height = max(1, height)
    sizes = Counter()
    prose = Counter()
    edges = set()
    for line in lines:
        if key := _edge(line, height):
            edges.add(key)
        if (
            not line.table
            and line.horizontal
            and not _PAGENO.fullmatch(line.text.strip())
        ):
            sizes[round(line.size, 1)] += min(40, len(line.text.strip()))
            # On chapter openers the largest text can contain more glyphs
            # than the body. Prefer recurrent sentence typography there.
            if (
                not key
                and _END.search(line.text.strip())
                and not _NON.match(line.text.strip())
            ):
                prose[round(line.size, 1)] += 1
    size = sizes.most_common(1)[0][0] if sizes else 0
    if prose and prose.most_common(1)[0][1] >= 2:
        size = prose.most_common(1)[0][0]
    return Sheet(
        "\n".join(t for t, _ in iter_lines(lines)).strip(),
        lines,
        width,
        height,
        size,
        edges,
        to_display,
    )


def _level(text):
    if m := _CHAPTER.match(text):
        return (2 if m[1] == "节" else 1), m.end()
    if m := _LIST.match(text):
        return 2, m.end()
    if m := _SUB.match(text):
        return 3, m.end()
    if m := _EN.match(text):
        return (2 if m[1].lower() == "section" else 1), m.end()
    if m := _NUMBER.match(text):
        tail = text[m.end() :]
        measure = _UNIT.match(tail)
        if measure and not m[0].rstrip().endswith((".", "．", "、")):
            # An isolated unit and a calendar date are observations. The
            # same character can begin a heading, e.g. 1.12 分组依据.
            if (
                measure.end() == len(tail)
                or tail[measure.end()].isspace()
                or measure[0]
                in ("年", "月", "日", "吨", "千克", "公里", "万元", "亿元")
            ):
                return 0, 0
        return len(re.split(r"[.．]", m[1])), m.end()
    if _NAMED.fullmatch(text):
        return 1, 0
    return 0, 0


def _contents_offsets(rows, width):
    """Suppress individual contents entries, never all headings on a page.

    A continued contents list may have neither a label nor leaders. Work in
    physical rows, as PDF text order can put folios after all entry names.
    """
    omit, folios = set(), {}
    label = None
    for start, line, text in rows:
        if line.table or not line.horizontal:
            label = None
            continue
        if _CONTENTS.fullmatch(text):
            omit.add(start)
            label = line
            continue
        # Inline folios may be spaced instead of dotted. A lone amount
        # right-padded with spaces after a note is not a contents entry.
        if label and (
            not 0 <= line.baseline - label.baseline <= 6 * max(label.size, line.size)
            or line.size > 1.2 * label.size
        ):
            label = None
        if _level(text)[0] and (
            _TOC.search(text) or (label and re.search(r"\s+\d{1,5}$", text))
        ):
            omit.add(start)
            label = line if label else None
        elif not _PAGENO.fullmatch(text):
            label = None
        if line.box[0] > 0.72 * width and _PAGENO.fullmatch(text):
            folios[round(line.baseline)] = (start, line)
    if len(folios) < 2:
        return omit
    pairs = []
    for start, line, text in rows:
        if (
            line.table
            or not line.horizontal
            or line.box[0] >= 0.5 * width
            or not _level(text)[0]
        ):
            continue
        for j in (0, -1, 1):
            match = folios.get(round(line.baseline) + j)
            if match and line.box[2] < match[1].box[0]:
                pairs.append((start, line, *match))
                break
    pairs.sort(key=lambda item: item[1].baseline)
    for left, right in zip(pairs, pairs[1:]):
        a, b = left[1], right[1]
        em = max(a.size, b.size)
        if (
            0 < b.baseline - a.baseline <= 6 * em
            and abs(left[3].box[2] - right[3].box[2]) <= 2 * em
        ):
            omit.update((left[0], left[2], right[0], right[2]))
    return omit


def _eligible(sheet, neighbours):
    # Ignore running matter for navigation only. Preserve every source line.
    eligible = []
    offset = 0
    for line in sheet.lines:
        text = line.text.strip()
        start = sheet.text.find(text, offset)
        if start < 0:
            raise ValueError("无法确认标题在原页的位置。")
        offset = start + len(text)
        edge = _edge(line, sheet.height)
        if edge and (
            _PAGENO.fullmatch(text)
            or (edge in neighbours and not _margin_evidence(line))
        ):
            continue
        eligible.append((start, line, text))
    omit = _contents_offsets(eligible, sheet.width)
    return [row for row in eligible if row[0] not in omit]


def _title_line(line, text):
    return (
        not line.table
        and line.horizontal
        and 0 < len(text) <= 120
        and not _NON.match(text)
        and not _TOC.search(text)
        and not _PAGENO.fullmatch(text)
        and not _END.search(text)
    )


def _join(a, b):
    space = a[-1].isascii() and a[-1].isalnum() and b[0].isascii() and b[0].isalnum()
    return a + (" " if space else "") + b


def _continues(label, line, row, sheet, next_sheet, bare):
    _, other, text = row
    if (
        not _title_line(other, text)
        or (_level(text)[0] and not (bare and _NAMED.fullmatch(text)))
        or len(label) + len(text) > 150
    ):
        return False
    if next_sheet:
        if (
            other.size < line.size
            and other.size <= next_sheet.body
            and _edge(other, next_sheet.height)
            and _margin_evidence(other)
        ):
            return False
        if (line.box[3] < sheet.height * 0.68 and not bare) or other.box[
            1
        ] > next_sheet.height * 0.28:
            return False
    elif (
        line.column != other.column
        or not 0 < other.baseline - line.baseline <= line.size * 2.2
    ):
        return False
    body = min(sheet.body, next_sheet.body) if next_sheet else sheet.body
    prominent = min(line.size, other.size) > body * 1.1 or (line.bold and other.bold)
    explicit = label.endswith(
        ("：", ":", "—", "及", "与", "和", "的")
    ) or text.startswith(("——", "—", "–"))
    aligned = (
        min(
            abs(line.box[0] - other.box[0]),
            abs(sum(line.box[::2]) - sum(other.box[::2])) / 2,
        )
        <= 2 * line.size
    )
    # A smaller subtitle can continue a prominent heading; never absorb
    # a normal-size first paragraph simply because a line ends in a colon.
    if abs(other.size - line.size) > max(1, 0.18 * line.size):
        if other.size < line.size * 0.68 or other.size > line.size * 1.4:
            return False
        if not (
            bare
            or (prominent and (explicit or next_sheet or line.block == other.block))
        ):
            return False
    return (aligned or bare or (explicit and prominent)) and (
        bare or explicit or prominent
    )


def _running_candidate(row, sheet, heading):
    """Only bridge small marginal matter for a title. Never drop it from reading."""
    _, line, text = row
    return (
        not line.table
        and line.size < 0.83 * heading.size
        and line.size <= sheet.body
        and not text.startswith(("—", "–"))
        and _edge(line, sheet.height)
        and not _margin_evidence(line)
        and not _level(text)[0]
    )


def _depth(text, level, parents):
    # Chinese interview papers can begin directly at 一、. A book can place
    # the same numbering under a chapter and again under a numbered section.
    m = _CHAPTER.match(text)
    if m:
        rank = 1 if m[1] == "节" else 0
    elif _LIST.match(text):
        rank = 2
    elif _SUB.match(text):
        rank = 3
    else:
        if level == 1:
            parents.clear()
        return level
    while parents and parents[-1] >= rank:
        parents.pop()
    parents.append(rank)
    return len(parents)


class Structure:
    """One-page lookahead, including across a reopen at an indexing batch boundary."""

    def __init__(self):
        self.section = ""
        self._ahead = None
        self._previous = set()
        self._parents = []
        self._skip = set()

    def read(self, doc, index):
        if self._ahead is not None and self._ahead[0] == index:
            _, sheet = self._ahead
        else:
            sheet = _sheet(doc[index])
        self._ahead = None
        following = None
        if index + 1 < len(doc):
            try:
                following = _sheet(doc[index + 1])
                self._ahead = (index + 1, following)
            except Exception:
                pass  # The next iteration retries and reports its own page error.
        rows = _eligible(
            sheet, self._previous | (following.edges if following else set())
        )
        self._previous = sheet.edges
        skip, self._skip = self._skip, set()
        headings = []
        i = 0
        page = doc[index]
        while i < len(rows):
            start, line, text = rows[i]
            i += 1
            level, prefix = _level(text)
            bare = prefix and not text[prefix:].strip(" ：:.-、")
            if (
                (index, start) in skip
                or line.table
                or not line.horizontal
                or not (bare or _title_line(line, text))
                or len(text) > 120
                or (
                    _edge(line, sheet.height)
                    and line.size < 0.86 * sheet.body
                    and not line.bold
                )
            ):
                continue
            # Do not interpret bare numeric cells or ordinary quantitative prose as section numbers.
            if _PAGENO.fullmatch(text) or (
                level == 1
                and re.match(r"^\d{1,2}\s", text)
                and not line.bold
                and line.size <= sheet.body
                and not _NAMED.fullmatch(text[prefix:])
            ):
                continue
            if not level:
                # Typography alone needs a convincing body-size contrast.
                if (
                    line.size < 1.25 * sheet.body
                    or len(text) > 65
                    or len(text) < 2
                    or re.match(r"^[\d%％]", text)
                    or re.search(r"[。；！？]", text)
                    or not (
                        line.bold
                        or line.size >= sheet.body * 1.45
                        or abs(line.box[0] + line.box[2] - sheet.width) < line.size * 3
                    )
                ):
                    continue
                level = 1
            elif (
                line.size < 0.82 * sheet.body
                and not line.bold
                and not _CHAPTER.match(text)
            ):
                continue
            last = index + 1
            first = i == 1
            end_line = line
            # Allow a number, main title and subtitle on distinct lines.
            for _ in range(2):
                if i >= len(rows) or not _continues(
                    text, end_line, rows[i], sheet, None, bare
                ):
                    break
                text = _join(text, rows[i][2])
                end_line = rows[i][1]
                i += 1
                bare = False
            if (
                following
                and len(rows) - i <= 3
                and all(_running_candidate(row, sheet, end_line) for row in rows[i:])
            ):
                nxt = _eligible(following, sheet.edges)
                for j, row in enumerate(nxt[:4]):
                    if _running_candidate(row, following, end_line):
                        continue
                    if _continues(text, end_line, row, sheet, following, bare):
                        text = _join(text, row[2])
                        self._skip.add((index + 1, row[0]))
                        last += 1
                        bare = False
                        if j + 1 < len(nxt) and _continues(
                            text, row[1], nxt[j + 1], following, None, False
                        ):
                            text = _join(text, nxt[j + 1][2])
                            self._skip.add((index + 1, nxt[j + 1][0]))
                    break
            if bare:
                continue
            level = _depth(text, level, self._parents)
            box = pymupdf.Rect(line.box) * sheet.to_display
            headings.append(
                Heading(
                    text,
                    level,
                    index + 1,
                    last,
                    start,
                    round(max(0, min(1, box.y0 / max(1, page.rect.height))), 6),
                    first,
                )
            )
        spans = [(0, self.section)]
        for h in headings:
            self.section = h.title
            if h.first:
                spans.clear()
            spans.append((0 if h.first else h.offset, h.title))
        return sheet.text, tuple(spans), headings


def _ranges(headings, count):
    pending, result = [], []
    for h in headings:
        while pending and pending[-1]["level"] >= h.level:
            prev = pending.pop()
            if h.first and prev["page_start"] < h.page:
                prev.update(page_end=h.page - 1)
            else:
                prev.update(page_end=h.page, end_offset=h.offset)
        entry = dict(
            section=h.title,
            level=h.level,
            page_start=h.page,
            page_end=count,
            title_end_page=h.title_end_page,
            start_offset=h.offset,
            top=h.top,
            origin="layout",
            start_chunk=0,
        )
        pending.append(entry)
        result.append(entry)
    return result


@lru_cache(maxsize=12)
def _anchors(path, revision, identity):
    with pdf_session(path, "读取章节") as (count, apply):
        structure = Structure()
        headings = []

        def scan(doc, start):
            for i in range(start, min(count, start + 12)):
                headings.extend(structure.read(doc, i)[2])

        for start in range(0, count, 12):
            apply(scan, start)
        return tuple(headings), count


def outline(path: Path, revision: str):
    # Caller rechecks authorization and content. Cache anchors, never page text
    # or a file handle. A replace, restore or resync invalidates cached offsets.
    def key():
        st = path.stat()
        return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns

    identity = key()
    headings, count = _anchors(path, revision, identity)
    if key() != identity:
        raise ValueError("文献已变化，请同步后重新打开。")
    return _ranges(headings, count)
