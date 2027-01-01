"""R1. Read the authorized edition itself, never index snippets or ranked candidates.

Offsets are half-open character ranges in decoded text, extracted Word/PDF body
or one utterance. PDF pages and Word paragraphs are joined by one LF. Gaps,
different speakers and excluded regions are hard boundaries, even in folded mode.
Cursors convey no authority. Check each source before reusing text or offsets.
"""
from __future__ import annotations

from paper_rag.resources import foreground
from paper_rag import source_roles

import hashlib
import re
import unicodedata
from array import array
from bisect import bisect_right
from dataclasses import dataclass
from zipfile import BadZipFile

from docx.text.paragraph import Paragraph

from paper_rag import page_ocr, parsers
from paper_rag.evidence_resolver import canonical, relative, structured_as_document, structured_body
from paper_rag.evidence_store import check, fingerprint, string
from paper_rag.feedback import InputProblem
from paper_rag.indexer import _strip_ocr_header, compute_file_sha256
from paper_rag.office_input import read_word
from paper_rag.pdf_worker import pdf_session
from paper_rag.research.catalog import CHANGED, PENDING, UNINDEXED, allows_speaker
from paper_rag.research.literal_cache import occurrences, parsed_cost
from paper_rag.research.literal_summary import fit_context, representative
from paper_rag.research.reading import empty_primary_hint, empty_theory_hint, pin, size
from paper_rag.review_text import mark_times, parse_turns, seconds, time_label
from paper_rag.store import normalize_nfc
from paper_rag.web_snapshot import read_snapshot

_CURSOR = "筛选范围、资料版本或缺页展开方式发生变化，请从第一页重新查找。"
_BUDGET = "本页无法容纳一条完整记录，请提高 max_bytes 或缩小范围。"
_PUNCT = str.maketrans("“”‘’，。！？：；", "\"\"'',.!?:;")
# In this subset every non-space code point folds to one character. Leave
# expansions, combining sequences and other scripts to the span-aware loop.
_SIMPLE = re.compile(r"[\x00-\x7f\u3400-\u4dbf\u4e00-\u9fff“”‘’，。！？：；、　《》【】]*")
_SCAN = (".ocr.md", ".oxr.md")
_EMPTY_SCAN = {"<!-- 本地 OCR 未识别到文本内容 -->", "<!-- OXR 未识别到文本内容 -->"}
_SCAN_HEADING = re.compile(r"(?m)^## \[.*?\]\r?$")
_PAGE_SAMPLE = 3


def _fold(text):
    """Normalize a base and its combining accents together, preserving the full source span."""
    if len(text) >= 256 and _SIMPLE.fullmatch(text):
        # Use whole-string operations for long runs of plain Han/ASCII.
        # Positions are rebuilt from this request's verified original.
        folded = text.casefold()
        for src, dst in _PUNCT.items():
            folded = folded.replace(chr(src), chr(dst))
        if not re.search(r"\s", folded):
            return folded, range(len(text)), {}
        origins = array("I")
        for run in re.finditer(r"\S+", folded):
            origins.extend(range(*run.span()))
        return "".join(folded.split()), origins, {}
    chars, origins, ends = [], array("I"), {}
    start = 0
    for i, char in enumerate(text):
        if i + 1 < len(text) and unicodedata.combining(text[i + 1]):
            continue
        if i != start:
            char = text[start:i + 1]
            ends[start] = i + 1
        for c in unicodedata.normalize("NFKC", char).casefold().translate(_PUNCT):
            if not c.isspace():
                chars.append(c)
                origins.append(start)
        start = i + 1
    return "".join(chars), origins, ends


def _matches(text, needle, normalized):
    origins = None
    if normalized:
        text, origins, ends = _fold(text)
    pos = text.find(needle)
    while pos >= 0:
        stop = pos + len(needle)
        if origins is None:
            yield pos, stop
        elif ((not pos or origins[pos - 1] != origins[pos])
              and (stop == len(text) or origins[stop - 1] != origins[stop])):
            # "ss" can locate "ß", but a single "s" must not count it twice.
            last = origins[stop - 1]
            yield origins[pos], ends.get(last, last + 1)
        pos = text.find(needle, pos + 1)


@dataclass
class _Body:
    text: str
    kind: str
    starts: list
    first: int = 1
    base: int = 0
    meta: dict | None = None
    supplements: tuple = ()

    def hit(self, start, end, *, lower=0, upper=None):
        result = dict(self.meta or {})
        if self.starts:
            lo = bisect_right(self.starts, start) + self.first - 1
            hi = bisect_right(self.starts, end - 1) + self.first - 1
            result[self.kind + "_start"] = lo
            result[self.kind + "_end"] = hi
            if any(lo <= p <= hi for p in self.supplements):
                result["page_check"] = "含按页补扫，请对照影印页。"
            label = {"line": "L", "paragraph": "¶", "page": "PDF p."}[self.kind]
            result["location"] = label + str(lo) + (f"–{hi}" if hi != lo else "")
        left = max(lower, start - 32)
        right = min(start + 4096, end + 32, len(self.text) if upper is None else upper)
        result.update(
            start=self.base + start, end=self.base + end,
            text=self.text[start:min(start + 4096, end)],
            context_start=self.base + left, context=self.text[left:right],
        )
        if end - start > 4096:
            result["truncated"] = True
        return result


def _joined(parts, kind, first=1, base=0, meta=None):
    starts, pos = [], 0
    for part in parts:
        starts.append(pos)
        pos += len(part) + 1
    return _Body("\n".join(parts), kind, starts, first, base, meta)


def _pdf_batch(doc, start):
    for_page = []
    for i in range(start, min(len(doc), start + 16)):
        page = doc[i]
        text = parsers._pdf_reading_order(page)
        for_page.append((i + 1, text, not text or parsers.is_scan_page(page, text)))
    return for_page


def _pdf(cat, path, info, gaps, saved):
    rel = info["relative_path"]
    raw = cat.s.db.page_ocr_record(cat.kb, cat.project, rel)
    saved[rel] = fingerprint(raw)
    extra = page_ocr.record(raw, info["source_version"]).get("texts", {})
    # Do not infer continuity across a page with no usable text, even if it
    # has a printed page number or watermark. Draft OCR is never consulted.
    bodies, run = [], []
    first, base = 1, 0

    def flush():
        nonlocal base
        if run:
            body = _joined(run, "page", first, base)
            body.supplements = tuple(p for p in range(first, first + len(run)) if str(p) in extra)
            bodies.append(body)
            base += len(body.text) + 1
            run.clear()

    with pdf_session(path, "查找正文") as (count, apply):
        check(count == info["page_count"], CHANGED)
        for start in range(0, count, 16):
            for number, native, possible_gap in apply(_pdf_batch, start):
                supplement = extra.get(str(number), "")
                text = (native + "\n" + supplement).strip() if supplement else native
                if possible_gap and not supplement:
                    gaps.append(number)
                    flush()
                    if text:
                        bodies.append(_joined([text], "page", number, base))
                        base += len(text) + 1
                    else:
                        base += 1
                    first = number + 1
                else:
                    run.append(text)
    flush()
    return bodies


def _turns(cat, path, info, speaker, lower, upper):
    confirmed = info["edition"] == "confirmed"
    if confirmed:
        pub = cat.s.core.published(cat.project, info["relative_path"])
        check(pub and pub["version"] == info["review_version"], CHANGED)
        turns = pub["segments"]
    else:
        turns = parse_turns(path)
        mark_times(turns, {})
    bodies, unknown = [], []
    timed = lower is not None or upper is not None
    for turn in turns:
        who = turn.get("corrected_speaker", turn["speaker"]) if confirmed else turn["speaker"]
        when = None if turn.get("time_warning") else turn["start"]
        # A known mismatch excludes the turn even if the other filter is
        # undecidable. Report only uncertain turns, without their contents.
        if speaker and who and speaker != who:
            continue
        if when is not None and ((lower is not None and when < lower) or (upper is not None and when >= upper)):
            continue
        reasons = []
        if speaker and not who:
            reasons.append("缺少发言人")
        if timed and when is None:
            reasons.append("时码有误" if turn.get("time_warning") else "缺少起始时码")
        if reasons:
            unknown.append((turn["id"], turn["location"], when, "、".join(reasons)))
            continue
        text = turn["corrected" if confirmed else "original"]
        meta = dict(segment_id=turn["id"], speaker=who, time=time_label(when), location=turn["location"])
        bodies.append(_Body(text, "turn", [], meta=meta))
    return bodies, unknown


class _ScanRun:
    """Search adjacent OCR bodies with one LF, but locate hits in the original Markdown."""
    def __init__(self, raw, pages):
        self.raw, self.pages = raw, pages
        self.starts, parts, offset = [], [], 0
        for a, b, _, _ in pages:
            self.starts.append(offset)
            parts.append(raw.text[a:b])
            offset += b - a + 1
        self.text = "\n".join(parts)

    def hit(self, start, end):
        i = bisect_right(self.starts, start) - 1
        j = bisect_right(self.starts, end - 1) - 1
        left, _, first, _ = self.pages[i]
        origin, right, _, last = self.pages[j]
        lo = left + start - self.starts[i]
        hi = origin + end - self.starts[j]
        if hi > right:  # A literal query ending on the LF between pages.
            hi = right = right + (2 if self.raw.text.startswith("\r\n", right) else 1)
        hit = self.raw.hit(lo, hi, lower=left, upper=right)
        hit.update(page_start=first, page_end=last, text=self.text[start:min(start + 4096, end)])
        if i != j:
            # The receipt covers exactly the returned raw context, including
            # the page heading. Only the searchable passage skips that heading.
            hit["page_check"] = "跨页识别稿，命中文字略去页标，位置按原稿计算。请对照原页。"
        return hit


def _scan_bodies(text, breaks, gaps, parent=None):
    raw = _Body(text, "line", breaks, meta=dict(page_check="识别稿仅作线索，请逐句对照原页。"))
    start = len(text) - len(_strip_ocr_header(text))
    # A sibling name alone does not prove that a scan covers this edition.
    # The catalog has checked the live pair and its stored source stamps.
    # Use only its page count, never extract text from an unrequested PDF.
    marker_hash = re.search(r"(?m)^> - PaperRAG-PDF-SHA256: ([a-f0-9]{64})\r?$", text[:4096])
    page_count = parent["page_count"] if parent and marker_hash and marker_hash[1] == parent["file_hash"] else 0
    labels = []
    for marker in _SCAN_HEADING.finditer(text, start):
        if match := parsers._DERIVED_PAGE.fullmatch(marker[0].strip()):
            first, last = int(match[3]), int(match[4] or match[3])
            if match[1] and (int(match[1]) < 1 or int(match[2] or match[1]) - int(match[1]) != last - first):
                page_count = 0
            if labels and first <= labels[-1][3]:
                page_count = 0
            labels.append((marker.start(), marker.end(), first, last))
        elif marker[0].startswith(("## [原书页码", "## [原文页码", "## [PDF")):
            # An unpaired print label does not establish a physical page.
            page_count = 0
    bodies, pages = [], []
    stop = labels[0][0] if labels else len(text)
    prefix = text[start:stop].strip()
    if prefix and prefix not in _EMPTY_SCAN:
        first = bisect_right(breaks, start)
        offsets = [n - start for n in breaks[first - 1:bisect_right(breaks, stop)]]
        bodies.append(_Body(text[start:stop], "line", offsets, first, start, raw.meta))
    def add_gaps(numbers):
        # Bound expansion of untrusted Markdown ranges and the two outer gaps.
        check(len(gaps) + len(numbers) <= 100_000, "请核对识别稿页码范围。")
        gaps.extend(numbers)

    for i, (_, a, first, last) in enumerate(labels):
        check(0 < first <= last and (not page_count or last <= page_count), CHANGED)
        previous = labels[i - 1][3] if i else (0 if page_count else first - 1)
        b = labels[i + 1][0] if i + 1 < len(labels) else len(text)
        section = text[a:b].lstrip("\r\n")
        a = b - len(section)
        clean = section.strip()
        empty = not clean or clean in _EMPTY_SCAN
        if pages and (empty or first != previous + 1):
            bodies.append(_ScanRun(raw, pages))
            pages = []
        # A skipped label and an explicit empty page both interrupt coverage.
        add_gaps(range(min(previous + 1, first), last + 1 if empty else first))
        if not empty:
            pages.append((a, a + len(section.rstrip("\r\n")), first, last))
    if pages:
        bodies.append(_ScanRun(raw, pages))
    if page_count and labels:
        add_gaps(range(labels[-1][3] + 1, page_count + 1))
    check(bodies or gaps, "未读到可靠正文。")
    return bodies


def _text(path, root, gaps, parent, expected):
    # Decode the very bytes we verified, even on a temporary same-size swap.
    # Literal search preserves CRLF in offsets, unlike bibliography excerpts.
    raw = path.read_bytes()
    check(hashlib.sha256(raw).hexdigest() == expected, CHANGED)
    text, warnings = parsers.decode_text_bytes(raw)
    del raw
    check(not warnings and text.strip(), "未读到可靠正文。")
    breaks = [0] + [m.end() for m in re.finditer(r"\r\n?|\n", text)]
    if path.name.lower().endswith(_SCAN):
        return _scan_bodies(text, breaks, gaps, parent)
    start = 0
    if path.name.lower().endswith(".snapshot.md"):
        read_snapshot(path, root)
        marker = re.search(r"(?m)^## 网页正文\r?\n", text)
        check(marker, CHANGED)
        start = marker.end()
    check(text[start:].strip(), "未读到可靠正文。")
    first = bisect_right(breaks, start)
    offsets = [n - start for n in breaks[first - 1:]]
    return [_Body(text[start:], "line", offsets, first, start)]


def _extract(cat, info, path, speaker, lower, upper, gaps, saved, parent):
    rel = info["relative_path"]
    if info["edition"] == "confirmed":
        # Location (for example a field-notes sublibrary) is a retrieval
        # priority, never a reason to substitute the original transcript.
        return _turns(cat, path, info, speaker, lower, upper)
    filtered = bool(speaker) or lower is not None or upper is not None
    transcript = cat.is_transcript(info, include_unclassified=filtered)
    structured = structured_as_document(cat.kb, rel, cat.ann(rel).get("material_kind"))
    ext = path.suffix.lower()
    # Text can authenticate its exact in-memory buffer before decoding.
    # Path-based parsers must also check the source before opening it.
    if transcript or structured or ext in (".pdf", ".docx"):
        check(compute_file_sha256(path) == info["source_version"], CHANGED)
    if transcript:
        return _turns(cat, path, info, speaker, lower, upper)
    check(not filtered, "缺少发言人或时码。")
    if structured:
        return [
            _Body(unit["text"], "turn", [], meta=dict(location=unit["location"], segment_id=unit["segment_id"]))
            for unit in structured_body(path)
        ], ()
    if ext == ".pdf":
        return _pdf(cat, path, info, gaps, saved), ()
    if ext == ".docx":
        items = parsers._iter_docx_items(read_word(path))
        parts = [x.text if isinstance(x, Paragraph) else parsers._format_docx_table(x) for x in items]
        parts = [x for x in parts if x.strip()]
        check(parts, "未提取到正文。")
        return [_joined(parts, "paragraph")], ()
    check(ext in (".txt", ".md", ".markdown"), "缺少可读的正文。")
    return _text(path, cat.s.roots[cat.kb], gaps, parent, info["source_version"]), ()


_SOURCE_CHANGED = "这篇资料的范围、版本或用途已变化。请在原授权范围重新获取篇目。"


def _read(cat, info, speaker, lower, upper, gaps, saved, parent, key):
    """Only after fresh enumeration and Catalog.inspect. No result or grant cache."""
    cache = cat.s.engine.literal_cache
    rel = info["relative_path"]
    # Original bytes are still authenticated on every page. Confirmed
    # editions were checked by the review core in inspect and will be
    # checked again by validate before any position can leave this call.
    path = cat.s.path(cat.kb, rel)
    memo = cache.parsed.get(key)
    if memo is not None and info["edition"] != "confirmed":
        check(compute_file_sha256(path) == info["source_version"], CHANGED)
    if memo is None:
        overlay = saved.get(rel)
        before = path.stat()
        bodies, unknown = _extract(cat, info, path, speaker, lower, upper, gaps, saved, parent)
        after = path.stat()
        # Do not retain a result if the file or supplement moved under the
        # parser. Catalog.validate will still check the entire set at delivery.
        check(saved.get(rel) == overlay and before.st_ino == after.st_ino and before.st_dev == after.st_dev
              and before.st_size == after.st_size and before.st_ctime_ns == after.st_ctime_ns
              and before.st_mtime_ns == after.st_mtime_ns, CHANGED)
        # st_ctime can be the creation time on Windows. A write may leave
        # all of the above values unchanged. Verify the live original again
        # before admitting a new parse or any derived offsets to the cache.
        if info["edition"] != "confirmed":
            check(compute_file_sha256(cat.s.path(cat.kb, rel)) == info["source_version"], CHANGED)
        size = parsed_cost(bodies, gaps, unknown)
        # Offset arrays point into this particular parse. They can outlive
        # a parsed entry in their separate memory window; never apply them
        # to a reparse, even if it has the same catalog revision.
        generation = object()
        if size > 8 << 20 or not cache.parsed.put(key, (bodies, unknown, tuple(gaps), generation), size):
            generation = None
        return bodies, unknown, generation
    if rel.lower().endswith(".snapshot.md"):
        read_snapshot(path, cat.s.roots[cat.kb])
    bodies, unknown, missing, generation = memo
    gaps.extend(missing)
    return bodies, unknown, generation


def _names(cat, edition, topic, sub_kb, doc_filter):
    # No exact_phrase SQL filter: that would lose cross-chunk matches.
    names = set(cat.search_names(topic, sub_kb, edition, None, doc_filter))
    if cat.project and edition != "original":
        # Confirming a transcript does not require an existing raw index.
        # Include the publication even while the confirmed index is pending:
        # inspect() will then report missing coverage, not a false zero.
        prefix = normalize_nfc(sub_kb or "").casefold()
        token = normalize_nfc(doc_filter or "").casefold()
        for rel, turn in cat.turns.items():
            if not turn.get("published_id") or (prefix and not rel.casefold().startswith(prefix + "/")):
                continue
            if not token or token in rel.casefold() or token in (cat.ann(rel).get("title") or "").casefold():
                names.add(rel)
    if edition == "confirmed":
        return sorted(n for n in names if cat.turns.get(n, {}).get("published_id"))
    # An unsynced file cannot be assigned a revision. Surface its name, never
    # its contents, and do not silently turn an empty index into a full scan.
    root = cat.s.roots[cat.kb]
    folder = normalize_nfc(topic or sub_kb or "").strip("/").casefold()
    needle = normalize_nfc(doc_filter or "").casefold()
    def inaccessible(_):
        raise InputProblem("目录不可读取，无法确认查找范围。请核对权限或缩小范围。")

    # is_indexable_file reads JSON to distinguish transcripts. Filter first.
    for directory, dirs, files in root.walk(on_error=inaccessible):
        dirs[:] = [d for d in dirs if not d.startswith(".") and not (directory / d).is_symlink()
                   and not (directory / d).is_junction()]
        if folder:
            prefix = normalize_nfc(directory.relative_to(root).as_posix()).casefold()
            if prefix == "." or folder.startswith(prefix + "/"):
                sub = folder if prefix == "." else folder[len(prefix) + 1:]
                dirs[:] = [d for d in dirs if normalize_nfc(d).casefold() == sub.split("/")[0]]
                continue
        for filename in files:
            path = directory / filename
            rel = normalize_nfc(path.relative_to(root).as_posix())
            if rel not in names and needle in rel.casefold() and parsers.is_indexable_file(path):
                names.add(rel)
    return sorted(names)


_DOCUMENT_FIELDS = frozenset(
    {
        "relative_path",
        "revision",
        "layout",
        "edition",
        "source_group",
        "source_tier",
        "draft_basis",
        "source_notice",
        "state",
        "review_version",
    }
)


def _compact_hit(row):
    # A multi-page OCR match can skip page markers. Only omit repeated text
    # when the exact match can be recovered from the raw, delivered context.
    fields = {k: v for k, v in row.items() if k not in _DOCUMENT_FIELDS and k != "kb"}
    if "title" in fields and not fields.get("title_truncated"):
        name = row["relative_path"].rsplit("/", 1)[-1].rsplit(".", 1)[0]
        if not fields["title"] or fields["title"] == name:
            del fields["title"]
    text = row.get("text", "")
    start = row["start"] - row["context_start"]
    if (
        len(text) > 48
        and not row.get("truncated")
        and row["end"] - row["start"] == len(text)
        and start >= 0
        and row["context"][start : start + len(text)] == text
    ):
        del fields["text"]
        fields["text_in_context"] = True
    return fields


class _Window:
    """Keep only the rows that could be delivered in this request."""

    def __init__(self, skip, budget, *, brief=False):
        self.brief = brief
        self.skip, self.left = skip, budget
        self.count, self.rows = 0, []

    def append(self, key, row):
        if self.count >= self.skip and self.left > 0:
            # Only charge the minimum row cost during the scan. Shared
            # metadata is charged precisely once at the page boundary.
            cost = size(_compact_hit(row) if self.brief else row) + 1
            self.rows.append((key, row, cost))
            self.left -= cost
        self.count += 1

    def pages(self, rel, numbers):
        # Skip an arbitrarily long prefix/suffix without building page rows.
        stop = self.count + len(numbers)
        index = min(len(numbers), max(0, self.skip - self.count))
        self.count += index
        while index < len(numbers) and self.left > 0:
            self.append("missing_pages", dict(relative_path=rel, page=numbers[index]))
            index += 1
        self.count = stop


class _Results:
    """Scan once per request. Keep diagnostics separate so they never displace hits."""

    def __init__(self, cursor, budget, *, brief=False, receipt=False):
        self.receipt = receipt
        self.brief = brief
        position, self.diagnostics_only = 0, False
        if cursor is not None:
            match = isinstance(cursor, str) and re.fullmatch(r"[a-f0-9]{24}:(d?)(\d{1,15})", cursor)
            check(match, _CURSOR)
            self.diagnostics_only, position = bool(match[1]), int(match[2])
        self.hits = _Window(0, 0) if self.diagnostics_only else _Window(position, budget, brief=brief)
        self.diagnostics = _Window(position if self.diagnostics_only else 0, budget)
        self.unread = self.missing = 0
        self.summaries = []
        self.positions = 0

    def add_gaps(self, rel, gaps, expand):
        if not gaps:
            return
        # Overlapping or repeated OCR labels do not represent extra pages.
        pages = sorted(set(gaps))
        self.missing += len(pages)
        if expand:
            self.diagnostics.pages(rel, pages)
        else:
            self.summaries.append(dict(
                relative_path=rel, missing_page_count=len(pages), sample_pages=pages[:_PAGE_SAMPLE],
            ))

    def finish_gaps(self):
        # The entire response uses one row format. Preserve legacy rows for
        # small totals, even if they belong to several different files.
        for row in self.summaries:
            if self.missing > _PAGE_SAMPLE:
                self.diagnostics.append("missing_pages", row)
            else:
                self.diagnostics.pages(row["relative_path"], row["sample_pages"])

    def scan(self, bodies, needle, normalized, source, *, memo, key, overview=None):
        hits = self.hits
        before = hits.count
        packed = memo.get(key) if memo else None
        if packed is not None:
            # Advance directly to the first result needed for this page.
            # Long runs of the same short word must not be re-enumerated.
            count = len(packed) // 3
            if overview is None:
                i = max(0, hits.skip - before) * 3
                while i < len(packed) and hits.left > 0:
                    hits.count = before + i // 3
                    body = bodies[packed[i]]
                    hits.append("hits", dict(source, **body.hit(packed[i+1], packed[i+2])))
                    i += 3
                hits.count = before + count
            elif count:
                if hits.count >= hits.skip and hits.left > 0:
                    _, hit = representative((bodies[packed[i]], packed[i+1], packed[i+2])
                                             for i in range(0, len(packed), 3))
                    hits.append("hits", {**source, **overview, **hit})
                else:
                    hits.count += 1
            self.positions += count
            return count > 0
        matches = occurrences(bodies, needle, normalized, _matches, memo, key)
        if overview is not None:
            if hits.count < hits.skip or hits.left <= 0:
                count = sum(1 for _ in matches)
                hits.count += int(count > 0)
            else:
                count, hit = representative(matches)
                if count:
                    hits.append("hits", {**source, **overview, **hit})
            self.positions += count
        else:
            for body, start, end in matches:
                if hits.count >= hits.skip and hits.left > 0:
                    hits.append("hits", dict(source, **body.hit(start, end)))
                else:
                    hits.count += 1
            self.positions += hits.count - before
        return hits.count > before

    def page(self, cursor, budget, signature, **data):
        def token(window, position):
            suffix = ("d" if window is self.diagnostics else "") + str(position)
            return fingerprint([signature, suffix])[:24] + ":" + suffix

        windows = (self.diagnostics,) if self.diagnostics_only else (self.hits, self.diagnostics)
        first = windows[0]
        check(cursor is None or (first.skip < first.count and cursor == token(first, first.skip)), _CURSOR)
        offset = self.hits.count if self.diagnostics_only else self.hits.skip
        data.update(total=self.hits.count, offset=offset, unread_count=self.unread,
                    missing_page_count=self.missing, hits=[], unread=[], missing_pages=[],
                    unknown_ranges=[], next_cursor=None)
        overview = data.get("literal_view") == "sources"
        if self.brief:
            data.update(detail="brief", documents={}, literal_view="sources" if overview else "positions")
            if not data.get("normalized"):
                data.pop("normalized", None)
        if overview or self.brief:
            data.update(position_count=self.positions, delivered_count=self.hits.count)
        documents = {}
        reserve = 64
        cursor_room = 46
        if self.brief:
            # Empty diagnostic collections carry no information beyond their
            # explicit counters. Keep the keys whenever outstanding gaps exist.
            for count, name in [
                (self.unread, "unread"),
                (self.missing, "missing_pages"),
                (data["unknown_segments"], "unknown_ranges"),
            ]:
                if not count:
                    del data[name]
            reserve = 51 if self.receipt else 0
            cursor_room = 40 if sum(w.count - w.skip for w in windows) > 1 else 0
        left = budget - size(data) - reserve - cursor_room
        delivered = 0
        for window in windows:
            position = window.skip
            for key, row, cost in window.rows:
                doc = None
                if self.brief and key == "hits":
                    rel = row["relative_path"]
                    ref = documents.get(rel)
                    if ref is None:
                        ref = f"d{len(documents) + 1}"
                        doc = {k: v for k, v in row.items() if k in _DOCUMENT_FIELDS}
                        left -= size({ref: doc}) - 2 + int(bool(documents))
                    row = dict(ref=ref, **_compact_hit(row))
                    cost = size(row) + 1
                if cost > left and not delivered and key == "hits":
                    # Prefer a complete sentence over optional summaries.
                    if overview:
                        row = dict(row)
                        for optional in ("title", "other_signals", "signals"):
                            if cost <= left:
                                break
                            if optional == "title":
                                row.pop("title", None)
                                row.pop("title_truncated", None)
                            elif row.pop(optional, None) and row["occurrences"] > 1:
                                row["check_other_positions"] = True
                            cost = size(row) + 1
                    if cost > left:
                        row = fit_context(row, left - 1, overview=overview)
                        cost = size(row) + 1
                        # The pre-existing positions contract also allows
                        # a bare match when even the excerpt flag cannot fit.
                        if self.brief:
                            # A clipped context is not an entire delivered
                            # sentence, even if every position has been counted.
                            row["excerpt"] = True
                            cost = size(row) + 1
                        elif not overview and cost > left:
                            row.pop("excerpt", None)
                            cost = size(row) + 1
                if cost > left:
                    break
                if doc is not None:
                    data["documents"][ref] = doc
                    documents[rel] = ref
                data[key].append(row)
                left -= cost
                delivered += 1
                position += 1
            if position < window.count:
                check(delivered, _BUDGET)
                data["next_cursor"] = token(window, position)
                break
        if overview or self.brief:
            data["delivered_count"] = len(data["hits"])
        check(size(data) <= budget - reserve, _BUDGET)
        return data


def _clock(value):
    if value is None:
        return None
    result = seconds(value) if isinstance(value, str) else None
    check(result is not None, "请用 HH:MM:SS 或 MM:SS 填写发言起始时间。")
    return result


def options(args, *, default_grouping):
    """Drop only defaults belonging to ranked modes. Never widen a filtered request."""
    params = args.copy()
    if params.get("detail") == "brief":
        params.pop("detail")
        params["brief"] = True
    elif params.get("detail") == "auto":
        params.pop("detail")
    ranked = {
        "queries": None, "top_k": 6, "exact_phrase": None, "exclude_doc_filter": None,
        "tag": None, "clean_status": None, "source_tier": None, "use_glossary_aliases": False,
        "detail": "compact", "max_chars": 10000, "group_by_source": default_grouping,
    }
    unsupported = [key for key, value in ranked.items() if params.pop(key, value) != value]
    if params.pop("rerank", None) not in (None, False):
        unsupported.append("rerank")
    check(not unsupported, "literal 不支持 " + "、".join(unsupported)
          + "。请只用 query 指定原文，按 max_bytes 续页，或改用其他模式。")
    return params


@foreground
def search(
    cat,
    query,
    *,
    edition="auto",
    sub_kb=None,
    topic=None,
    doc_filter=None,
    speaker=None,
    start_time=None,
    end_time=None,
    normalized=False,
    cursor=None,
    max_bytes=8192,
    exclude_drafts=None,
    expand_missing_pages=False,
    literal_view="positions",
    literal_source=None,
    brief=False,
    receipt=False,
):
    """Find every occurrence, including overlaps. Time filters apply to utterance starts."""
    string(query, 4096, required=True)
    check(literal_view in ("positions", "sources"), "literal_view 请选 positions 或 sources。")
    if literal_source is not None:
        check(literal_view == "positions" and isinstance(literal_source, str)
              and re.fullmatch(r"[a-f0-9]{24}\.[a-f0-9]{24}", literal_source), _SOURCE_CHANGED)
    check(type(normalized) is bool and edition in ("auto", "original", "confirmed"),
          "请核对检索方式和稿本。")
    check(type(expand_missing_pages) is bool, "expand_missing_pages 请用 true 或 false。")
    check(type(max_bytes) is int and 1024 <= max_bytes <= 60000, "请将返回上限设为 1024 至 60000 字节。")
    for value in (topic, sub_kb, doc_filter, speaker):
        if value is not None:
            string(value, 1000, required=True)
    if topic or sub_kb:
        relative(topic or sub_kb)
    lower, upper = _clock(start_time), _clock(end_time)
    check(upper is None or upper > (lower or 0), "结束时间应晚于开始时间。")
    check(not topic if cat.project else not (sub_kb or speaker or lower is not None or upper is not None
                                             or edition == "confirmed"), "请核对资料库与筛选条件。")
    needle = _fold(query)[0] if normalized else query
    check(needle, "请输入有效的检索文字。")
    output = _Results(cursor, max_bytes, brief=brief, receipt=receipt)
    scope = cat.s
    scope.ensure()
    names = _names(cat, edition, topic, sub_kb, doc_filter)
    scans, versions, saved, groups = set(), [], {}, set()
    draft_groups, non_draft_groups = set(), set()
    files = unknown = excluded_by_type = 0
    by_turn = bool(speaker) or lower is not None or upper is not None
    exclude=source_roles.mode(exclude_drafts,literal=True)=="exclude"
    excluded_drafts=0
    # A source selector binds a specific file and edition to the exact
    # original request. The query itself is never cached as a key.
    scope_id = fingerprint([scope.binding, scope.library_id, scope.project, scope.epoch, scope.space,
                            cat.kb, edition, topic, sub_kb, doc_filter, speaker, lower, upper, exclude])
    match_id = fingerprint([scope_id, query, normalized])
    def selector(rel):
        return fingerprint([match_id, rel])[:24]
    if literal_source is not None:
        names = [n for n in names if selector(n) == literal_source[:24]]
        check(len(names) == 1, _SOURCE_CHANGED)
    for rel in names:
        # An intentionally excluded written source is not a failed read. In
        # contrast, keep reporting missing speaker/time data in actual turns.
        if cat.project and (by_turn or exclude) and cat.draft_basis(rel):
            excluded_drafts+=1
            continue
        if by_turn and not allows_speaker(rel, cat.ann(rel).get("material_kind")):
            excluded_by_type += 1
            continue
        gaps = []
        try:
            info = cat.inspect(rel, edition)
            check(edition != "auto" or info["state"] != "stale", CHANGED)
            parent = None
            if canonical(rel) != rel:
                base = canonical(rel)
                parent = cat.raw_info(base) or cat.raw_info(base[:-4] + ".PDF")
            # Page supplements may change independently of the PDF hash.
            overlay = None
            if rel.lower().endswith(".pdf"):
                overlay = fingerprint(scope.db.page_ocr_record(cat.kb, cat.project, rel))
                saved[rel] = overlay
            key = fingerprint([scope_id, rel, info["revision"], cat.layout(info), info["source_tier"],
                               info.get("draft_basis"), cat.ann(rel).get("material_kind") or "",
                               info["page_count"], cat.is_transcript(info, include_unclassified=by_turn),
                               overlay, (parent["file_hash"], parent["page_count"]) if parent else None])
            token = selector(rel) + "." + key[:24] if literal_source or literal_view=="sources" else None
            if literal_source is not None:
                check(literal_source == token, _SOURCE_CHANGED)
            bodies, unresolved, generation = _read(cat, info, speaker, lower, upper, gaps, saved, parent, key)
            # Only byte-identical originals or validated PDF/recognition pairs
            # share a group. Matching prose does not establish shared origin.
            original = cat.turns[rel]["digest"] if info["edition"] == "confirmed" else info["source_version"]
            if parent:
                original = parent["file_hash"]
        except (ValueError, OSError, RuntimeError, KeyError, TypeError, IndexError, BadZipFile) as exc:
            if literal_source is not None:
                raise InputProblem(_SOURCE_CHANGED) from None
            reason = str(exc) if str(exc) in (PENDING, UNINDEXED, CHANGED) else "无法读取正文，请核对资料与筛选条件。"
            output.unread += 1
            output.diagnostics.append("unread", dict(relative_path=rel, reason=reason))
            versions.append((rel, reason))
            continue
        scans.add(rel)
        missing = len(unresolved)
        unknown += missing
        # Bind even the non-sampled gaps to the cursor without retaining whole
        # page lists for every document until the end of a library-wide scan.
        gap_version = fingerprint(gaps) if gaps else None
        versions.append((rel, info["revision"], cat.layout(info), info["source_tier"], info.get("draft_basis"),
                         cat.ann(rel).get("material_kind") or "", original, gap_version, missing))
        output.add_gaps(rel, gaps, expand_missing_pages)
        # Page the diagnostics too. Requested bounds are not inferred audio times.
        for segment_id, location, when, reason in unresolved:
            output.diagnostics.append("unknown_ranges", dict(
                pin(info), segment_id=segment_id, location=location, reason=reason,
                time=time_label(when) or None, requested_start=time_label(lower) or None,
                requested_end=time_label(upper) or None,
            ))
        group = fingerprint([scope.library_id, cat.kb, cat.project, original])[:24]
        source = dict(pin(info), layout=cat.layout(info), source_group=group)
        if brief:
            source["source_tier"] = info["source_tier"]
            # A delivered confirmed edition is already known to be ready.
            # For a deliberately requested original, keep any indication
            # that a separate confirmation exists or needs attention.
            if info["state"] != "original" and info["edition"] != "confirmed":
                source["state"] = info["state"]
            if info.get("review_version"):
                source["review_version"] = info["review_version"]
        if info.get("draft_basis"):
            source.update(source_tier="working_draft",draft_basis=info["draft_basis"],source_notice=info["source_notice"])
        view = None
        if literal_view == "sources":
            title = info.get("title") or ""
            view = dict(literal_source=token, title=title[:120])
            if len(title) > 120:
                view["title_truncated"] = True
        positions = scope.engine.literal_cache.offsets if generation is not None else None
        if output.scan(bodies, needle, normalized, source, memo=positions,
                       key=(generation, match_id), overview=view):
            files += 1
            groups.add(group)
            if cat.project:
                (draft_groups if info.get("draft_basis") else non_draft_groups).add(group)
    if literal_source is not None:
        check(len(scans) == 1, _SOURCE_CHANGED)
    output.finish_gaps()
    cat.validate(scans)
    for rel, version in saved.items():
        check(version == fingerprint(scope.db.page_ocr_record(cat.kb, cat.project, rel)), CHANGED)
    hints = {}
    incomplete = bool(output.unread or output.missing or unknown)
    if not files:
        if incomplete:
            hints["empty_reason"] = "not_fully_read"
        elif not names and (topic or sub_kb):
            hints = (empty_primary_hint(scope.engine, cat.project, sub_kb, doc_filter) if cat.project
                     else empty_theory_hint(scope.engine, topic, doc_filter))
            if hints.get("empty_reason") == "filtered":
                hints["next_action"] = "子库有资料，请核对文件筛选 doc_filter 和所选稿本。"
            if size(hints) > max_bytes - 524:
                hints.pop("recovery", None)
        elif excluded_drafts or excluded_by_type:
            hints.update(empty_reason="filtered", next_action="请核对稿本、旧稿和发言范围。")
        hints.setdefault("empty_reason", "no_match")
    scope.ensure()
    signature = fingerprint(
        [
            scope.binding,
            scope.library_id,
            scope.project,
            scope.epoch,
            scope.space,
            cat.kb,
            query,
            edition,
            topic,
            sub_kb,
            doc_filter,
            speaker,
            lower,
            upper,
            normalized,
            versions,
            saved,
            output.hits.count,
            output.diagnostics.count,
            expand_missing_pages,
            excluded_by_type,
            exclude,
            excluded_drafts,
            literal_view,
            literal_source,
            output.positions,
            *(["brief"] if brief else []),
        ]
    )
    return output.page(
        cursor, max_bytes, signature, mode="literal", kb=cat.kb, project=scope.project, normalized=normalized,
        files=files, sources=len(groups), scanned=len(scans), unknown_segments=unknown,
        **(dict(literal_view="sources") if literal_view == "sources" else {}),
        **hints,
        **({"excluded_by_type": excluded_by_type} if excluded_by_type else {}),
        **({"excluded_drafts": excluded_drafts} if excluded_drafts else {}),
        **(dict(working_draft_sources=len(draft_groups), non_draft_sources=len(non_draft_groups))
           if draft_groups else {}),
        partial=incomplete,
    )
