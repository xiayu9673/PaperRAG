"""A ranked excerpt is one contiguous slice of the original, never a quotation assembled from parts."""

from __future__ import annotations

import re


def excerpt(text: str, cap: int, questions, exact_phrase=None, *, focus=None):
    """Choose a source span using literal occurrences only, without claiming a semantic match.

    Prefer the explicit phrase. Otherwise anchor on the last occurrence, so a
    later clarification can be shown. Include earlier hits that fit, reserving
    context on each side. Never convert folded offsets back to original offsets.
    """
    spans = []
    for number, term in enumerate((exact_phrase, *questions)):
        if not term or not term.strip():
            continue
        pattern = re.compile(re.escape(term.strip()), re.IGNORECASE)
        spans.extend((m.start(), m.end(), number) for m in pattern.finditer(text))
    # A contextual cue may guide a nonliteral query, without creating a
    # new query number or displacing the only explicit occurrence.
    if not spans and focus is not None:
        spans.append((*focus, 0))
    left = 0
    if spans:
        start, stop, _ = max(spans, key=lambda s: (s[2] == 0, s[0], s[1]))
        # Keep both the lead-in and what comes immediately after the match
        # (a unit, negation or corrected value can be just outside the query).
        pad = min(48, max(0, (cap - (stop - start)) // 2))
        lo, hi = max(0, start - pad), min(len(text), stop + pad)
        for a, b, _ in sorted(spans, key=lambda s: abs(s[0] - start)):
            if max(hi, b) - min(lo, a) <= cap:
                lo, hi = min(lo, a), max(hi, b)
        left = max(0, min(lo, max(hi - cap, start - cap // 3), len(text) - cap))
        if stop - start > cap:
            left = start
    right = min(left + cap, len(text))
    visible, hidden = set(), set()
    for a, b, number in spans:
        if number:
            (visible if left <= a and b <= right else hidden).add(number)
    return dict(
        text=text[left:right],
        omitted_before=left,
        omitted_after=len(text) - right,
        visible_questions=sorted(visible),
        omitted_questions=sorted(hidden),
    )


_PAGE_SPAN = re.compile(r"\bp\.\s*\d+\s*[-–—]\s*\d+", re.I)
_TABLE_NUMBER = r"表\s*[零〇一二三四五六七八九十百\d]"
TABLE_CAPTION = re.compile(r"(?:^|[\s（(【；;。])(?:附|续)?" + _TABLE_NUMBER, re.M)
_TABLE_REFERENCE = re.compile(_TABLE_NUMBER)
_TABLE_SIGNAL = re.compile(
    r"续表|单位\s*[：:]|表注|口径|合计|小计|脚注|"
    r"附注|(?:^|\n)\s*(?:注\s*\d*[：:]|[※①-⑳])|\b(?:table|total|units?|footnote)\b",
    re.I,
)


def keep_pdf_context(path: str, location: str, text: str, *, caption_only=False) -> bool:
    """Only expand already selected, authorized text. Never infer table cells.

    Page-spanning fragments may start or end midway through a continuation
    table. For separately chunked pages also accept a caption, units, a note
    or a run of numeric lines, without relying on a particular query language.
    """
    if not path.lower().endswith((".pdf", ".ocr.md", ".oxr.md")):
        return False
    # Old adaptive excerpts also expand an inline table reference. In the
    # brief view, words such as “代表四分之一” are not a caption.
    table = TABLE_CAPTION if caption_only else _TABLE_REFERENCE
    if _PAGE_SPAN.search(location or "") or table.search(text) or _TABLE_SIGNAL.search(text):
        return True
    if text.count("\n") >= 2:
        numeric = 0
        for line in text.splitlines():
            if line and any(c.isdecimal() for c in line):
                numeric += 1
                if numeric == 2:
                    return True
    return False
