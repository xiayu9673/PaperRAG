"""Per-file overview from exact, edition-bound hits, never ranked snippets."""

from __future__ import annotations

import re

from paper_rag.research.reading import size

_FROM = "。！？!?\n\r；;"
_PERIOD = re.compile(r"\.(?=\s|$)")
_CHANGE = re.compile(
    r"更正|勘误|撤销|撤回|订正|改为|实为|口误|作废|不再|(?:correct(?:ed|ion)|retract(?:ed)?)\b", re.I
)
_NEGATION = re.compile(
    r"未曾|并非|不曾|不[是再能会同予得含属接受在等开适]|没有|否认|拒绝|未|并无|无[法权人效证]|仅[限有为对]|\b(?:never|not|no)\b",
    re.I,
)
_DATE = re.compile(
    r"(?:19|20)\d\d(?:年|[./-]\d{1,2})?|[一二〇零三四五六七八九]{4}年|(?:本|去|次|当)年|事后|此前|后来"
)


def _signals(text):
    return [
        label
        for pattern, label in ((_CHANGE, "更正或撤回"), (_NEGATION, "否定或限定"), (_DATE, "时间"))
        if pattern.search(text)
    ]


def _sentence(body, start, end):
    text = body.text
    left = max(0, start - 96)
    right = min(len(text), end + 128)
    before = max(text.rfind(c, left, start) for c in _FROM)
    if "." in text[left:start]:
        for period in _PERIOD.finditer(text, left, min(len(text), start + 1)):
            if period.start() < start:
                before = max(before, period.start())
    if before >= left:
        left = before + 1
    after = min((pos for c in _FROM if (pos := text.find(c, end, right)) >= 0), default=right)
    if period := _PERIOD.search(text, end, min(len(text), right + 1)):
        after = min(after, period.start())
    return left, min(right, after + 1)


def _context(body, start, end):
    hit = body.hit(start, end)
    if hasattr(body, "raw") or hit.get("truncated"):
        # Never substitute text with page labels stripped for the actual
        # raw OCR context recorded in a reading receipt.
        return hit
    left, right = _sentence(body, start, end)
    text = body.text
    hit.update(context=text[left:right], context_start=body.base + left)
    if (left and text[left - 1] not in _FROM + ".") or (
        right < len(text) and text[right - 1] not in _FROM + "."
    ):
        hit["excerpt"] = True
    return hit


def fit_context(row, limit, *, overview):
    """Keep a contiguous original span, including nearby qualifications if they fit."""
    text = row["context"]
    origin = row["context_start"]
    start = row["start"] - origin
    end = min(len(text), row["end"] - origin)
    if not overview:
        # Keep the original position/receipt contract for plain matches:
        # when the full context does not fit, deliver only the match. The
        # exception protects an adjacent correction, date or qualification.
        left = max((text.rfind(mark, 0, start) for mark in _FROM), default=-1) + 1
        right = min((i for mark in _FROM if (i := text.find(mark, end)) >= 0), default=len(text))
        if not _signals(text[left:start]) and not _signals(text[end:right]):
            return dict(row, context=text[start:end], context_start=row["start"])
    clipped = dict(row, excerpt=True)

    def fits(left, right):
        clipped.update(context_start=origin + left, context=text[left:right])
        return size(clipped) <= limit

    left, right = start, end
    if not fits(left, right):
        return clipped
    # A long sentence with the correction immediately before the match must
    # not be shortened to just the keyword. Keep the nearest qualification
    # first, and then expand both sides using the remaining JSON byte budget.
    for cue in (_NEGATION, _CHANGE, _DATE):
        match = min(cue.finditer(text), key=lambda m: max(start - m.end(), m.start() - end, 0), default=None)
        if match is None:
            continue
        lo, hi = min(left, match.start()), max(right, match.end())
        if fits(lo, hi):
            left, right = lo, hi
    small, large = 0, max(left, len(text) - right)
    while small < large:
        margin = (small + large + 1) // 2
        if fits(max(0, left - margin), right + margin):
            small = margin
        else:
            large = margin - 1
    fits(max(0, left - small), right + small)
    return clipped


def representative(matches):
    """Keep an actual sentence, not an accidental window spanning other claims."""
    count = 0
    best_score = -1
    best = None
    best_markers = []
    cues = {}
    previous = None
    for body, start, end in matches:
        count += 1
        left, right = _sentence(body, start, end)
        # Several occurrences can be in one sentence. Count all of them,
        # but do not label one of them as an independent correction.
        sentence = id(body), left, right
        if sentence == previous:
            continue
        previous = sentence
        markers = _signals(body.text[left : min(left + 4096, right)])
        score = 4 * ("更正或撤回" in markers) + 2 * ("否定或限定" in markers) + ("时间" in markers)
        # Among equivalent corrections retain the last one and point to
        # earlier statements; textual order alone never settles chronology.
        if score > best_score or score == best_score and "更正或撤回" in markers:
            best, best_score, best_markers = (body, start, end), score, markers
        for marker in markers:
            locations = cues.setdefault(marker, [])
            if len(locations) < 2:
                locations.append((body, start, end))
    if not best:
        return 0, None
    hit = _context(*best)
    hit["occurrences"] = count
    # A raw OCR excerpt may include a neighbouring sentence. Do not
    # transfer that sentence's interpretation to the selected occurrence.
    visible = _signals(hit["context"])
    if matching := [label for label in best_markers if label in visible]:
        hit["signals"] = matching
    others = []
    for label, positions in cues.items():
        for body, start, end in positions:
            if body is best[0] and start == best[1]:
                continue
            pointer = body.hit(start, end)
            others.append(
                {
                    "signal": label,
                    "location": pointer["location"],
                    "start": pointer["start"],
                    **({"segment_id": pointer["segment_id"]} if pointer.get("segment_id") else {}),
                }
            )
            break
    if others:
        hit["other_signals"] = others
    return count, hit
