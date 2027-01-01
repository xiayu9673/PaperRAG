"""Extract labelled passages in the same coordinate system as the PDF reader.

Opening pages are evidence, not a source of free-form summary guesses. A
catalogue card, OCR and a stored model summary never become printed abstracts.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, replace

from paper_rag import journal_index, page_ocr, parsers
from paper_rag.evidence_resolver import canonical, relative
from paper_rag.evidence_store import check, fingerprint
from paper_rag.feedback import InputProblem
from paper_rag.reading import _page_bodies

from .catalog import CHANGED
from .reading import size

OPENING = 6
MAX_PASSAGE = 16000
_SPACE = r"[ \t\u3000]*"
_ABS = r"(?:中\s*文\s*|内\s*容\s*)?(?:摘\s*要|提\s*要)|abstract"
_KEYS = r"关\s*键\s*[词字]|主\s*题\s*词|key[\s-]*words?"
_LABEL = re.compile(
    r"(?P<left>[\[（(【［〈]?)"
    + _SPACE
    + r"(?P<label>"
    + _ABS
    + "|"
    + _KEYS
    + ")"
    + _SPACE
    + r"(?P<right>[\]）)】］〉]?)"
    + _SPACE
    + r"(?P<sep>[:：—]?)"
    + _SPACE,
    re.I,
)
_INLINE = re.compile(
    r"(?<![A-Za-z])(?:[\[【（(［]?\s*(?:"
    + _KEYS
    + r")\s*[\]】）)］]?\s*[:：]|[\[【（(［](?:"
    + _KEYS
    + r")[\]】）)］])",
    re.I,
)
_BOUNDARY = re.compile(
    r"^(?:[\[【（(［]?\s*(?:中图分类|分类号|文章编号|文献标[识志]码?|作者简介|作者信息|作者单位|通讯作者|通信作者|"
    r"基金项目|收稿日期|修回日期|网络首发|资助项目|项目来源|引用格式|编者按|致谢|DOI\s*[:：]|JEL\s+|"
    r"Introduction\b|Background\b|References\b|Received\s*:|Corresponding author\b|Copyright\b)|"
    r"(?:[一二三四五六七八九十百]+[、.．]|第[〇零一二三四五六七八九十0-9]+[节章]|[0-9]{1,2}(?:[．.、]\s*|\s+)(?!\d))\S|"
    r"(?:引言|绪论|前言|问题的提出|导论|正文|参考文献)(?:$|[:：\s]))",
    re.I,
)
_START_BODY = re.compile(
    r"^(?:第[〇零一二三四五六七八九十0-9]+[节章]|[一二三四五六七八九十百]+[、.．]|(?:引言|前言|正文|导论|研究背景|研究方法|结语|introduction|conclusions?)(?:$|\b|[\s:：]))",
    re.I,
)
_FOLIO = re.compile(r"^(?:[-—－·•]\s*)?\d{1,4}(?:\s*[-—－·•])?$")
_RUNNING = re.compile(
    r"^(?:《[^》]{2,30}》)?\s*(?:19|20)\d{2}\s*年\s*第?\s*\d+\s*期\s*$|^第\s*\d+\s*卷\s*第\s*\d+\s*期$|^[（(]?总第?\s*\d+\s*期[）)]?$"
)
_END = re.compile(r"[。！？!?\.][”’）)\]]*$")
_NEW_ARTICLE = re.compile(
    r"^(?:参考文献|references|目\s*录|contents|文献综述|文摘汇编|英文摘要汇编)\s*[:：]?$", re.I
)
_PRIVATE = re.compile(
    r"^(?:#{1,6}\s*|[-*]\s*)?(?:AI\s*摘要|智能摘要|笔记|批注|备注|阅读笔记|notes?)\s*(?:[:：]|$)", re.I
)


@dataclass(frozen=True)
class Passage:
    kind: str
    origin: str
    language: str
    value: str
    page: int | None = None
    start: int = 0
    line: int | None = None
    page_end: int | None = None

    def slice(self, start, count):
        value = self.value[start : start + count]
        result = dict(origin=self.origin, language=self.language, text=value)
        if self.page_end is not None:
            result.update(page_start=self.page, page_end=self.page_end)
        elif self.page is not None:
            result["page"] = self.page
        if self.origin == "publication":
            a = self.start + start
            result["selection"] = dict(unit=self.page - 1, page=self.page, start=a, stop=a + len(value))
        else:
            result["offset"] = self.start + start
            if self.line:
                result["line"] = self.line + self.value[:start].count("\n")
        return result


def _label(line):
    match = _LABEL.match(line)
    if not match:
        return None
    if bool(match["left"]) != bool(match["right"]):
        return None
    if not (match["right"] or match["sep"] or match.end() == len(line) or line[match.end() - 1].isspace()):
        return None
    key = re.sub(r"\s+", "", match["label"]).lower()
    if key.startswith(("摘要", "内容摘要")) and line[match.end() :].startswith(("如下", "见第")):
        return None
    return (
        "keywords" if re.fullmatch(_KEYS, key, re.I) else "abstracts",
        "en" if key.isascii() else "zh",
        match.end(),
    )


def _lines(pages):
    """Omit running headers only at page edges. Never search for a line by text."""
    seen = Counter()
    grouped = []
    for number, body in pages:
        local = []
        pos = 0
        for raw in body.splitlines(keepends=True):
            line = raw.strip()
            if line:
                left = pos + len(raw) - len(raw.lstrip())
                local.append((number, left, left + len(line), line))
            pos += len(raw)
        edges = {x[-1] for x in local[:1] + local[-1:]}
        seen.update(edges)
        grouped.append(local)
    for rows in grouped:
        for i, (n, left, right, line) in enumerate(rows):
            if not _label(line):
                if i in (0, len(rows) - 1) and (
                    _FOLIO.fullmatch(line) or (seen[line] > 1 and len(line) <= 52 and not _END.search(line))
                ):
                    continue
                if (i < 3 or i == len(rows) - 1) and _RUNNING.match(line):
                    continue
            if (marker := _INLINE.search(line)) and line[: marker.start()].strip():
                before = line[: marker.start()].rstrip()
                yield n, left, left + len(before), before
                line = marker.group().lstrip() + line[marker.end() :]
                left = right - len(line)
            yield n, left, right, line


def labelled(pages, origin="publication"):
    """Detect closed abstract/keyword blocks. Do not consume the rest of a paper."""
    raw = dict(pages)
    active = None
    blocks = []
    uncertain = False
    seen = Counter()
    pieces = []
    length = 0

    def finish(closed):
        nonlocal active, uncertain, length, pieces
        if active:
            kind, language = active
            if pieces and closed and length <= MAX_PASSAGE:
                seen[active] += 1
                blocks.extend(Passage(kind, origin, language, raw[n][a:b], n, a) for n, a, b in pieces)
            elif kind == "abstracts":
                uncertain = True
        active = None
        pieces = []
        length = 0

    previous = None
    blocked = False
    for n, a, b, line in _lines(pages):
        if previous is not None and n != previous and (n != previous + 1 or not raw[previous].strip()):
            finish(False)
        previous = n
        if _NEW_ARTICLE.match(line):
            # A references heading alone does not delimit a published
            # abstract. The unlabeled text before it may be the whole article.
            finish(bool(active and active[0] == "keywords"))
            blocked = True
            continue
        if _START_BODY.match(line) and not active and not seen:
            blocked = True
        if _PRIVATE.match(line) and not active:
            blocked = True
        label = _label(line)
        if blocked:
            # A labelled abstract inside the paper's body or reference list
            # cannot be substituted for the article's own opening summary.
            continue
        if label:
            finish(True)
            kind, language, offset = label
            active = (kind, language)
            a += offset
            if a >= b:
                continue
        elif _BOUNDARY.search(line) or _START_BODY.match(line) or _PRIVATE.search(line):
            finish(True)
            continue
        elif not active:
            continue
        elif active[0] == "keywords":
            # After a complete keyword line do not annex the introduction.
            if pieces:
                p, x, y = pieces[-1]
                if p != n or not raw[p][x:y].rstrip().endswith((";", "；", "、", ",", "，")):
                    finish(True)
                    continue
        if pieces and pieces[-1][0] == n and not raw[n][pieces[-1][2] : a].strip():
            pieces[-1] = (n, pieces[-1][1], b)
        else:
            pieces.append((n, a, b))
        length += b - a
    # At an unmarked boundary even a sentence ending in a full stop could
    # belong to an introduction. It is not safe to infer an entire abstract.
    finish(bool(active and active[0] == "keywords"))
    if any(count > 1 for count in seen.values()):
        return "conflict", []
    if uncertain:
        if any(r.kind == "abstracts" for r in blocks):
            return "partial_boundary", blocks
        return "uncertain_boundary", []
    if any(r.kind == "abstracts" for r in blocks):
        return "found", blocks
    return "not_found_in_scope", []


_CARD_FIELD = re.compile(r"^- (作者|年份|出处|卷期页码|DOI|链接|关键词)：(.+)$")


def card(text):
    """Only the fenced-in bibliographic section of a generated RIS/clipper card."""
    lines = text.splitlines(keepends=True)
    if not lines or not lines[0].startswith("# "):
        return []
    fields = {}
    for i, line in enumerate(lines[1:], 1):
        if not line.strip():
            continue
        if line.strip() == "## 摘要":
            break
        match = _CARD_FIELD.fullmatch(line.strip())
        if not match:
            return []
        fields[match[1]] = (i, match[2])
    else:
        return []
    if not fields.keys() & {"作者", "年份", "出处", "DOI", "卷期页码", "链接"}:
        return []
    first = i + 1
    while first < len(lines) and not lines[first].strip():
        first += 1
    end = first
    while (
        end < len(lines)
        and not lines[end].lstrip().startswith("#")
        and not _PRIVATE.match(lines[end].strip())
    ):
        end += 1
    body = "".join(lines[first:end]).rstrip()
    if not body or len(body) > MAX_PASSAGE:
        return []
    result = [Passage("abstracts", "bibliography", "und", body, line=first + 1)]
    if "关键词" in fields:
        pos, keys = fields["关键词"]
        result.append(Passage("keywords", "bibliography", "und", keys, line=pos + 1))
    return result


def _recognized(text):
    """Page numbers on transcriptions may be ranges. Never create native PDF selectors."""
    from .literal import _SCAN_HEADING

    # Bibliography offsets refer to the decoded, universal-newline text
    # (as for a Markdown card), never to source bytes or physical PDF glyphs.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    markers = list(_SCAN_HEADING.finditer(text))
    bodies = []
    offsets = {}
    previous = 0
    for n, mark in enumerate(markers[:OPENING]):
        header = parsers._DERIVED_PAGE.fullmatch(mark[0].strip())
        if not header:
            return "uncertain_boundary", []
        first, last = int(header[3]), int(header[4] or header[3])
        if not previous < first <= last or first > OPENING:
            break
        stop = markers[n + 1].start() if n + 1 < len(markers) else len(text)
        piece = text[mark.end() : stop].lstrip("\r\n")
        bodies.append((first, piece))
        offsets[first] = (stop - len(piece), last)
        previous = last
    if not bodies:
        bodies = [(1, text)]
        offsets[1] = (0, None)
    status, items = labelled(bodies, "recognition")
    if status != "found":
        return status, []
    result = []
    for item in items:
        prev, last = offsets[item.page]
        pos = prev + item.start
        result.append(
            replace(
                item,
                start=pos,
                line=text.count("\n", 0, pos) + 1,
                page=item.page if last else None,
                page_end=last if last != item.page else None,
            )
        )
    return "ocr_only", result


def inspect(cat, info, ann, *, include_abstracts, include_ai_summary):
    rel = info["relative_path"]
    rows = []
    flags = {}
    if include_abstracts:
        status = "not_applicable"
        if rel.lower().endswith(".pdf"):
            count = min(info["page_count"], OPENING)
            flags["checked_pages"] = [1, count] if count else []
            if count:
                scans = set()
                with journal_index.checked_copy(cat.s.path(cat.kb, rel), info["source_version"]) as path:
                    texts = _page_bodies(path, 1, count, scan_candidates=scans)
                status, rows = labelled(list(enumerate(texts, 1)))
                if status in ("not_found_in_scope", "uncertain_boundary") and (
                    scans or not any(x.strip() for x in texts)
                ):
                    status = "needs_scan"
                if status in ("not_found_in_scope", "needs_scan"):
                    state = page_ocr.record(
                        cat.s.db.page_ocr_record(cat.kb, cat.project, rel), info["source_version"]
                    )
                    pages = [
                        (n, state["texts"][str(n)])
                        for n in range(1, count + 1)
                        if state.get("texts", {}).get(str(n))
                    ]
                    if pages:
                        candidate, extra = labelled(pages, "recognition")
                        if candidate == "found":
                            status, rows = "ocr_only", extra
                if scans:
                    flags["check_scans"] = sorted(scans)
            else:
                status = "unreadable"
        elif rel.lower().endswith((".oxr.md", ".ocr.md")):
            with journal_index.checked_copy(cat.s.path(cat.kb, rel), info["source_version"]) as snapshot:
                text, warnings = parsers._read_text_with_fallback(snapshot)
                if warnings:
                    raise InputProblem(CHANGED)
                status, rows = _recognized(text)
                flags["recognition_only"] = True
        elif rel.lower().endswith((".md", ".markdown")):
            path = cat.s.path(cat.kb, rel)
            if path.stat().st_size < 2 * 1024 * 1024:
                with journal_index.checked_copy(path, info["source_version"]) as snapshot:
                    rows = card(snapshot.read_text(encoding="utf-8-sig"))
            if rows:
                status = "bibliography_only"
        flags["publication_status"] = status
    if include_ai_summary:
        value = ann.get("ai_summary", "")
        if value:
            rows.append(Passage("abstracts", "ai", "und", value))
        else:
            flags["ai_summary_missing"] = True
    return flags, rows


_CURSOR = "题录、稿本、授权或摘要已变化。请保留原选择，从这批的第一页重新核对。"
_SMALL = "当前预算不足以同时显示题录和出处。请提高 max_bytes 或按单篇重试。"


def _positions(cursor, signature, count):
    if cursor is None:
        return [0] * count
    check(
        isinstance(cursor, str)
        and re.fullmatch(r"b5:[a-f0-9]{24}:(?:-1|\d{1,10})(?:,(?:-1|\d{1,10})){0,7}", cursor),
        _CURSOR,
    )
    _, key, indices = cursor.split(":")
    values = [int(n) for n in indices.split(",")]
    check(
        len(values) == count and key == fingerprint([signature, values])[:24] and any(n >= 0 for n in values),
        _CURSOR,
    )
    return values


def _fields(entry):
    """Attach the evidence to each field. Never separate a value from its source."""
    keys = [
        "number",
        "relative_path",
        "kb",
        "revision",
        "edition",
        "layout",
        "publication_status",
        "checked_pages",
        "check_scans",
        "ai_summary_missing",
        "recognition_only",
    ]
    head = {k: entry[k] for k in keys if k in entry}
    notes = ("provenance", "conflicts", "confirmed_fields")
    fields = [k for k in entry if k not in head and k not in notes]
    for k in notes:
        for field in entry.get(k, ()):
            if field not in fields:
                fields.append(field)
    # Reading order must not depend on the order in which a database
    # driver replayed the JSON object after a restart.
    priority = ("title", "author", "year", "venue", "volume", "issue", "journal_page_range", "doi")
    fields.sort(key=lambda k: (priority.index(k) if k in priority else len(priority), k))
    return head, fields


def _add_field(entry, key, part):
    result = part.copy()
    if key in entry:
        result[key] = entry[key]
    for k in ("provenance", "conflicts"):
        if key in entry.get(k, {}):
            result[k] = dict(part.get(k, {}), **{key: entry[k][key]})
    if key in entry.get("confirmed_fields", ()):
        result["confirmed_fields"] = [*part.get("confirmed_fields", ()), key]
    return result


def _fit(entry, rows, position, budget):
    """Positions count intact metadata fields then raw text code points."""
    if entry.get("status") == "unavailable":
        return (entry, -1) if size(entry) <= budget else (None, position)
    result, fields = _fields(entry)
    result["status"] = "complete"
    if position:
        result["continued"] = True
    total = len(fields) + sum(len(p.value) for p in rows)
    check(position < total, _CURSOR)
    pos = position
    while pos < len(fields):
        candidate = _add_field(entry, fields[pos], result)
        if size(candidate) > budget:
            break
        result = candidate
        pos += 1
    if pos >= len(fields):
        skip = pos - len(fields)
        for part in rows:
            if skip >= len(part.value):
                skip -= len(part.value)
                continue
            left_in_piece = len(part.value) - skip
            # A printed piece can be passed directly to verify_quotes.
            chars = min(4000, left_in_piece)

            def trial(n, part=part, skip=skip, result=result):
                return dict(result, **{part.kind: [*result.get(part.kind, ()), part.slice(skip, n)]})

            candidate = trial(chars)
            if size(candidate) > budget:
                low, high = 0, chars - 1
                while low < high:
                    mid = (low + high + 1) // 2
                    if size(trial(mid)) <= budget:
                        low = mid
                    else:
                        high = mid - 1
                if low:
                    result = trial(low)
                    pos += low
                break
            result = candidate
            pos += chars
            if chars < left_in_piece:
                break
            skip = 0
    if pos == position:
        return None, position
    if pos == total:
        return result, -1
    result["status"] = "partial"
    return result, pos


def overview(
    cat,
    relative_paths,
    topic,
    probe,
    offset,
    limit,
    max_bytes,
    cursor,
    include_abstracts,
    include_ai_summary,
    receipt,
):
    from .verification import _bibliography_entry

    check(cat.kb == "theory", "原刊摘要仅适用于理论文献。")
    check(type(max_bytes) is int and 1024 <= max_bytes <= 60000, "max_bytes 请填写 1024 至 60000。")
    check(
        type(offset) is int and type(limit) is int and offset >= 0 and 1 <= limit <= 50,
        "请用 offset 选择起点，limit 取 1 至 50。",
    )
    check(relative_paths is None or topic is None, "请只按相对路径或按主题选取。")
    if relative_paths is not None:
        check(
            isinstance(relative_paths, list) and 1 <= len(relative_paths) <= 5000,
            "请提供理论库内的相对路径列表。",
        )
        paths = list(dict.fromkeys(relative(p) for p in relative_paths))
    else:
        if topic is not None:
            relative(topic)
        paths = cat.names(topic=topic)
    # Bound native reads per call, even for a very large topic.
    chosen = paths[offset : offset + min(limit, 8)]
    summaries = []
    anchors = []
    checks = []
    cat.s.ensure()
    for number, rel in enumerate(chosen, offset + 1):
        try:
            info = cat.resolve(rel)
            ann = cat.ann(rel)
            entry = _bibliography_entry(cat, rel, probe, compare=True)
            entry.update(number=number, layout=cat.layout(info))
            ocr = (
                cat.s.db.page_ocr_record("theory", "", rel)
                if include_abstracts and rel.lower().endswith(".pdf")
                else ""
            )
            ai = ann.get("ai_summary", "") if include_ai_summary else ""
            checks.append((rel, fingerprint([ocr, ai, cat.s.db.bibliography_state(rel)])))
            anchors.append([entry, checks[-1][1]])
            summaries.append((entry, info, ann))
        except (InputProblem, OSError, ValueError, RuntimeError, IndexError, OverflowError):
            entry = dict(number=number, status="unavailable")
            summaries.append((entry, None, None))
            anchors.append(entry)
    scope = cat.s
    signature = fingerprint(
        [
            scope.binding,
            scope.library_id,
            scope.project,
            scope.epoch,
            scope.space,
            topic,
            paths,
            offset,
            limit,
            include_abstracts,
            include_ai_summary,
            probe,
            anchors,
        ]
    )
    values = _positions(cursor, signature, len(chosen))
    data = dict(
        view="abstracts",
        total_count=len(paths),
        entries=[],
        delivered_count=0,
        next_offset=offset + len(chosen) if offset + len(chosen) < len(paths) else None,
        next_cursor=None,
        remaining=0,
    )
    if not paths:
        if topic:
            from .reading import empty_theory_hint

            data.update(empty_theory_hint(cat.s.engine, topic, None))
        data.setdefault("empty_reason", "empty")
    active = [i for i, x in enumerate(values) if x != -1]
    reserve_cursor = 32 + len(chosen) * 11
    budget = max_bytes - (52 if receipt else 0)
    space = budget - size(data) - reserve_cursor
    for j, index in enumerate(active):
        entry, info, ann = summaries[index]
        if space < 110 and data["entries"]:
            break
        if info and space < 300 and data["entries"]:
            continue
        parts = []
        if info:
            try:
                flags, parts = inspect(
                    cat, info, ann, include_abstracts=include_abstracts, include_ai_summary=include_ai_summary
                )
                entry.update(flags)
            except (InputProblem, OSError, ValueError, RuntimeError, IndexError, OverflowError):
                if values[index] > 0:
                    raise InputProblem(_CURSOR) from None
                entry["publication_status"] = "unreadable"
        allowance = space // (len(active) - j) - 1
        row, pos = _fit(entry, parts, values[index], allowance)
        if row is None and not data["entries"]:
            row, pos = _fit(entry, parts, values[index], space - 1)
        if row is None:
            if data["entries"]:
                continue
            # A single overlong title or author list must not suppress other papers.
            row = dict(number=entry["number"], status="needs_budget", error=_SMALL)
            pos = -1
        values[index] = pos
        data["entries"].append(row)
        space -= size(row) + 1
    data["delivered_count"] = len(data["entries"])
    data["remaining"] = sum(x >= 0 for x in values)
    if data["remaining"]:
        data["next_cursor"] = "b5:" + fingerprint([signature, values])[:24] + ":" + ",".join(map(str, values))
    cat.validate()
    for rel, expected in checks:
        ocr = (
            scope.db.page_ocr_record("theory", "", rel)
            if include_abstracts and rel.lower().endswith(".pdf")
            else ""
        )
        ai = (
            scope.db.get_annotation("theory", canonical(rel)).get("ai_summary", "")
            if include_ai_summary
            else ""
        )
        check(expected == fingerprint([ocr, ai, scope.db.bibliography_state(rel)]), _CURSOR)
    scope.ensure()
    check(size(data) <= budget, _SMALL)
    return data
