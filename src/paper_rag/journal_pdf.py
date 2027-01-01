"""Bounded, offline journal metadata candidates from the native PDF reading layer.

Start with the first and last three physical pages, backing up by at most
four more for marginal folios after appendices. Page numbers in the
margin are evidence about a *copy*, never a replacement for a cited page.
"""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from pathlib import Path

import pymupdf

from paper_rag.pdf_layout import structure_lines
from paper_rag.journal_issue import first_article_page
from paper_rag.pdf_worker import pdf_task

PARSER_VERSION = 4

_DASHES = str.maketrans("‐‑‒–—−﹣", "-------")
_DOI_HEAD = re.compile(r"(?i)(?:doi(?:编码|号)?[:.=]?|(?:https?://)?(?:dx\.)?doi\.org/)10\.")
_DOI = re.compile(r"10\.\d{4,9}/[a-z0-9][a-z0-9._;()/:+-]{0,180}", re.ASCII | re.I)
_FOLIO_CHARS = re.compile(r"[-·•⋅.0-9]{1,10}")
_FOLIO = re.compile(r"[-·•⋅.]*([0-9]{1,5})[-·•⋅.]*")
_CONTINUED = re.compile(r"下转第?([0-9]{1,5})页")
_CITE = re.compile(r"^(?:引用格式|引用本文|引文格式|建议引用|推荐引用|本文引用)(?:格式)?:")
_REFERENCE = re.compile(r"^(?:参考文献|参考资料|references)(?:[:\[]|$)", re.I)
_CITE_PAGES = re.compile(r"\[J(?:/OL)?\].{1,80}?(?:19|20)\d{2}[,，]?(?:\d{1,3})?\(\d{1,3}\):([0-9]{1,5})-([0-9]{1,5})(?!\d)", re.I)


def compact(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).translate(_DASHES))


def _runs(lines):
    """Reassemble short glyph runs split by the PDF producer, not adjacent columns."""
    first = prev = None
    buf = []
    for line in lines:
        if not line.horizontal:
            continue
        if prev is not None and (prev.column != line.column
                or abs(line.baseline - prev.baseline) > 0.45 * max(line.size, prev.size)
                or not -max(line.size, prev.size) <= line.box[0] - prev.box[2] <= 1.8 * line.size):
            yield first, "".join(buf)
            buf = []
        if not buf:
            first = line
        buf.append(compact(line.text))
        prev = line
    if buf:
        yield first, "".join(buf)


def _doi_candidates(pages):
    candidates = {}
    opening = first_article_page(pages)
    for number, lines, width, height in pages[: max(2, opening)]:
        runs = list(_runs(lines))
        for i, (line, text) in enumerate(runs):
            if _REFERENCE.match(text):
                return list(candidates.values())
            if number not in (1, opening) and line.box[1] > height * 0.22:
                continue
            if not _DOI_HEAD.search(text) and not text.lower().startswith(("doi", "https://doi.org/")):
                continue
            # Wrapped DOI fragments must be adjacent and look like identifier
            # continuations. Never consume the next section heading or author.
            for extra, fragment in runs[i+1:i+4]:
                if (len(text) > 300 or extra.box[1] - line.box[3] > 2 * max(line.size, extra.size)
                        or extra.box[1] < line.box[1] - 1 or extra.column != line.column
                        or abs(extra.box[0] - line.box[0]) > width * .22
                        or (_DOI.search(text) and not re.search(r"[0-9./_-]", fragment))
                        or not re.match(r"^[a-zA-Z0-9./_-]", fragment)
                        or not (text.endswith((".", "/", "-", ":")) or re.fullmatch(r"(?i)doi(?:编码)?", text))):
                    break
                text += fragment
                line = extra
            match = _DOI_HEAD.search(text)
            if not match or match.start() > 12 or re.search(r"\[\d+\]|^\d+\.", text[:match.start()]):
                continue
            value = _DOI.match(text[match.end()-3:])
            if not value or len(value[0]) > 180:
                continue
            doi = value[0].rstrip(".,:;")
            while doi.endswith(")") and doi.count(")") > doi.count("("):
                doi = doi[:-1]
            if not doi.endswith(("/", "-")):
                candidates.setdefault(doi.casefold(), (doi, number))
    return list(candidates.values())


def _folio_numbers(lines, width, height):
    labels = []
    edge = (l for l in lines if l.horizontal and (l.box[1] < .11 * height or l.box[1] > .85 * height
            or (l.box[1] > .69 * height and (l.box[2] < .11 * width or l.box[0] > .89 * width)))
            and _FOLIO_CHARS.fullmatch(compact(l.text)))
    # Some journals emit each digit as a separate line in reverse stream order.
    by_row = []
    for l in sorted(edge, key=lambda s: s.baseline):
        if not by_row or abs(l.baseline - by_row[-1][0].baseline) > max(1.5, l.size * .28):
            by_row.append([])
        by_row[-1].append(l)
    for row in by_row:
        for l, text in _runs(sorted(row, key=lambda s: s.box[0])):
            m = _FOLIO.fullmatch(text)
            if m and 0 < int(m[1]) < 10000 and not 1900 <= int(m[1]) <= 2099:
                labels.append(int(m[1]))
    return set(labels)


def _page_evidence(pages, count, *, tail_limit=3):
    opening = first_article_page(pages)
    labels = {}
    offsets = defaultdict(list)
    refs = {}
    imprint_range = None
    jump = {}
    for number, lines, width, height in pages:
        labels[number] = _folio_numbers(lines, width, height) if number >= opening else set()
        for value in labels[number]:
            offsets[value - number].append(number)
        body = "".join(compact(line.text) for line in lines if line.horizontal)
        if number <= max(2, opening):
            for i, line in enumerate(lines):
                text = compact(line.text)
                if _REFERENCE.match(text):
                    break
                # A stand-alone range printed in the first footer can be
                # corroborated by independently numbered subsequent pages.
                if number == opening and line.box[1] >= 0.85 * height:
                    footer = re.fullmatch(r"([1-9]\d{0,4})-([1-9]\d{0,4})页", text)
                    if footer:
                        imprint_range = list(map(int, footer.groups()))
                match = _CITE.match(text)
                if not match:
                    continue
                content = text[match.end():]
                for next_line in lines[i+1:i+5]:
                    fragment = compact(next_line.text)
                    if (next_line.column != line.column or _REFERENCE.match(fragment)
                            or _CITE.match(fragment) or re.match(r"^\[[0-9]+\]", fragment)):
                        break
                    content += fragment
                citation = _CITE_PAGES.search(content[:350])
                if citation:
                    refs.setdefault(tuple(map(int, citation.groups())), number)
        target = _CONTINUED.search(body)
        if target:
            jump[number] = int(target[1])

    # A stable offset must cover the opening and at least one trailing page.
    # A jump to an English abstracts section must not inflate the article span.
    spans = [(len(nums), delta, nums) for delta, nums in offsets.items()
             if min(nums) <= 3 and max(nums) >= max(1, count-tail_limit+1)
             and (len(nums) >= 2 or count == 1)]
    spans.sort(reverse=True)
    result, sources = {}, {}
    if spans and (len(spans) == 1 or spans[0][0] > spans[1][0]):
        _, delta, nums = spans[0]
        start = opening + delta
        stop = nums[-1]
        end = stop + delta
        if start > 0 and (opening in nums or (opening == 1 and 2 in nums and 3 in nums and not labels[1])):
            suggestion = str(start) if start == end else f"{start}-{end}"
            if stop in jump and jump[stop] in labels.get(stop+1, ()) and jump[stop] > end + 1:
                suggestion += f"+{jump[stop]}"
                sources["suggested_page_range"] = f"PDF 第{stop}页转页标记与次页边码，待核"
            elif stop not in jump:
                result["printed_page_candidates"] = [start, end]
                location = str(stop) if nums[0] == stop else f"{nums[0]}、{stop}"
                note = "与 PDF 序号相同，刊页待核" if delta == 0 else "待核"
                sources["suggested_page_range"] = f"PDF 第{location}页边码，{note}"
                sources["printed_page_candidates"] = sources["suggested_page_range"]
            else:
                suggestion = ""
            if suggestion:
                result["suggested_page_range"] = suggestion
    if (not refs and imprint_range and count > 1
            and result.get("printed_page_candidates") == imprint_range):
        result["journal_page_range"] = f"{imprint_range[0]}-{imprint_range[1]}"
        sources["journal_page_range"] = f"PDF 第{opening}页明示页码与后页边码相符"
    if len(refs) == 1:
        start, end = next(iter(refs))
        if 0 < start <= end and end - start < 500:
            result["journal_page_range"] = f"{start}-{end}"
            sources["journal_page_range"] = f"PDF 第{refs[start, end]}页文内建议引用格式"
    if len(refs) > 1:
        result["conflicts"] = {"journal_page_range": [f"{a}-{b}" for a, b in sorted(refs)[:3]]}
    result["provenance"] = sources
    return result


def parse_pages(pages, count, filename, metadata):
    """Return only bibliographic fields, short source labels and explicit conflicts."""
    from paper_rag.journal_byline import extract_byline
    from paper_rag.journal_issue import extract_issue

    candidates = _doi_candidates(pages)
    fields = _page_evidence(pages, count)
    provenance = fields.pop("provenance")
    conflicts = fields.pop("conflicts", {})
    if len(candidates) == 1:
        doi, number = candidates[0]
        fields["doi"] = doi
        provenance["doi"] = f"PDF 第{number}页 DOI"
    elif candidates:
        conflicts["doi"] = [v for v, _ in candidates[:3]]
    issue = extract_issue(pages, fields.get("doi", ""))
    key = "journal_page_range"
    masthead = issue.pop(key, None)
    issue["provenance"].pop(key, None)
    alternatives = issue["conflicts"].pop(key, [])
    byline = extract_byline(pages, filename, metadata, imprint=bool(issue.get("issue") or issue.get("venue")))
    for group in (issue, byline):
        provenance.update(group.pop("provenance", {}))
        conflicts.update(group.pop("conflicts", {}))
        fields.update({k: v for k, v in group.items() if v})
    # A masthead span needs independent folios. A citation may stand alone.
    # No disagreement among imprints, citations and margins is resolved here.
    suggested = fields.get("suggested_page_range")
    spans = [fields.get(key), *conflicts.get(key, []), masthead, *alternatives, suggested]
    distinct = list(dict.fromkeys(span for span in spans if span))
    if len(distinct) > 1:
        conflicts[key] = distinct[:3]
        fields.pop(key, None)
        provenance.pop(key, None)
    elif masthead and masthead == suggested and key not in fields:
        fields[key] = masthead
        provenance[key] = f"PDF 第{first_article_page(pages)}页刊头明示页码与页边码相符"
    return dict(fields=fields, provenance=provenance, conflicts=conflicts)


@pdf_task
def extract(path: Path):
    with pymupdf.open(path) as doc:
        if doc.needs_pass and not doc.authenticate(""):
            return None
        n = len(doc)
        if not n:
            return None
        numbers = sorted({i for i in (1, 2, 3, n-2, n-1, n) if 1 <= i <= n})
        pages = [(i, *structure_lines(doc[i-1])[:3]) for i in numbers]
        result = parse_pages(pages, n, path.name, doc.metadata or {})
        fields = result["fields"]
        if (n > 6 and "suggested_page_range" not in fields and fields.get("issue")
                and "journal_page_range" not in result["conflicts"]):
            # Several pages of appendices or a separate abstract sometimes
            # follow the last numbered article page. Sample at most four more
            # pages for physical folios only, never to supply a new byline.
            for number in range(n-3, max(3, n-7), -1):
                pages.insert(3, (number, *structure_lines(doc[number-1])[:3]))
                more = _page_evidence(pages, n, tail_limit=n-number+1)
                candidate = more.get("suggested_page_range")
                if candidate:
                    if fields.get("journal_page_range", candidate) == candidate:
                        for key in ("suggested_page_range", "printed_page_candidates"):
                            if key in more:
                                fields[key] = more[key]
                                result["provenance"][key] = more["provenance"][key]
                    break
        return result
