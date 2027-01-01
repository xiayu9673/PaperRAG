"""Optional reading leads. These never participate in a verification decision."""

from __future__ import annotations

import re

from .reading import size

_CLOCK = re.compile(r"段起 (\d+:\d{2}:\d{2})")
_RADIUS = 48


def _passage(unit, number, start, end):
    value = unit["text"]
    left = max(0, start - _RADIUS)
    right = min(len(value), max(start + 1, end) + _RADIUS, left + 260)
    row = dict(unit=number, location=unit["location"], offset=left, text=value[left:right])
    for field in ("segment_id", "speaker", "page"):
        if unit.get(field):
            row[field] = unit[field]
    if stamp := _CLOCK.search(unit["location"]):
        row["segment_start"] = stamp[1]
    if right < end:
        row["truncated"] = True
    return row


def _visible(unit):
    return (
        unit.get("location") not in ("笔记", "批注")
        and "[批注 " not in unit["text"]
        and bool(unit["text"].strip())
    )


def _positions(src, q):
    if "selection" in q:
        return (q["selection"]["unit"],)
    if src.edition == "pdf" and q.get("page"):
        return (q["page"] - 1,)
    return range(src.total)


def _boundary(first, second, quote):
    # Search for adjoining ends, never return their concatenation. Avoid a
    # split on a punctuation mark without any letters on one side.
    left = first.rstrip()[-len(quote) :]
    right = second.lstrip()[: len(quote)]
    pair = left + right
    value = quote.strip()
    if not value:
        return None
    pos = pair.find(value, max(0, len(left) - len(value) + 1))
    if pos < 0 or not pos < len(left) < pos + len(value):
        return None
    a, b = len(left) - pos, len(value) - (len(left) - pos)
    if not any(c.isalnum() for c in left[-a:]) or not any(c.isalnum() for c in right[:b]):
        return None
    return len(first.rstrip()) - a, len(second) - len(second.lstrip()) + b


def leads(src, q, item):
    status = item["status"]
    if status in (
        "stale",
        "needs_page",
        "draft_changed",
        "draft_only",
        "invalid_reference",
        "scan_unverified",
    ):
        return {}
    if status in ("exact_match", "original_only", "ambiguous"):
        excerpts = []
        for pos in item.get("choices", [item])[:3]:
            unit = src.unit(pos["unit"])
            if _visible(unit):
                excerpts.append(_passage(unit, pos["unit"], pos["start"], pos["stop"]))
        if not excerpts:
            return {}
        return dict(
            context=excerpts,
            context_kind="same_unit" if status != "ambiguous" else "alternatives",
            **({"more_context": True} if len(item.get("choices", ())) > 3 else {}),
        )
    quote = q["quote"]
    from .verification import normalized

    wanted = normalized(quote)
    near = item.get("matched_excerpt")
    primary = None
    adjacent = None
    previous = None
    clue = None
    anchors = set()
    if len(quote) >= 5:
        anchors = {
            quote[i : i + 4] for i in range(0, len(quote) - 3) if all(ch.isalnum() for ch in quote[i : i + 4])
        }
    for i in _positions(src, q):
        if not 0 <= i < src.total:
            continue
        unit = src.unit(i)
        if (
            not _visible(unit)
            or (q.get("speaker_hint") and q["speaker_hint"] != unit.get("speaker"))
            or (q.get("segment_id") and q["segment_id"] != unit.get("segment_id"))
            or (q.get("location") and q["location"] != unit.get("location"))
            or (q.get("page") and src.edition == "scan")
        ):
            previous = None
            continue
        value = unit["text"]
        if previous and previous[0] + 1 == i and not adjacent:
            prev = previous[1]
            cut = _boundary(prev["text"], value, quote)
            if cut:
                a, b = cut
                kind = "cross_page" if src.edition == "pdf" else "cross_paragraph"
                if prev.get("speaker") != unit.get("speaker"):
                    kind = "cross_speaker"
                elif prev.get("segment_id") or unit.get("segment_id"):
                    kind = "cross_turn"
                adjacent = dict(
                    context_kind=kind,
                    context=[_passage(prev, i - 1, a, len(prev["text"])), _passage(unit, i, 0, b)],
                    context_note="原句分属不同位置。请分别核对，不得合为一条直接引语。",
                )
        previous = (i, unit)
        if near and item.get("location") == unit.get("location") and (p := value.find(near)) >= 0:
            primary = _passage(unit, i, p, p + len(near))
        if status == "normalized_match" and not primary and (p := normalized(value).find(wanted)) >= 0:
            # Recover actual source offsets even when normalisation expands one character.
            raw_pos = []
            for j, ch in enumerate(value):
                raw_pos.extend([j] * len(normalized(ch)))
            if p + len(wanted) <= len(raw_pos):
                primary = _passage(unit, i, raw_pos[p], raw_pos[p + len(wanted) - 1] + 1)
        if not clue:
            if any(q.get(k) is not None for k in ("segment_id", "page", "location", "selection")):
                start = q.get("selection", {}).get("start", 0)
                if 0 <= start < len(value):
                    clue = _passage(unit, i, start, min(start + 72, len(value)))
            elif anchors:
                pos = next((j for j in range(len(value) - 3) if value[j : j + 4] in anchors), None)
                if pos is not None:
                    clue = _passage(unit, i, pos, pos + min(85, len(quote)))
    if adjacent:
        return adjacent
    if primary or clue:
        return dict(
            context_kind="nearby" if primary else "lead",
            context=[primary or clue],
            context_note="仅供回查，不能直接替代提交的引语。",
        )
    return dict(context_kind="no_anchor", context_note="没有可靠位置。请提供页码或发言段，或先按关键词检索。")


def attach(src, q, item, layout, max_bytes):
    """Only add evidence read from the already checked edition."""
    extra = leads(src, q, item)
    if not extra:
        return
    extra["layout"] = layout
    # Always prioritise the actual check, its status and evidence. One
    # large context can be requested again without weakening other items.
    if size({**item, **extra}) > max_bytes - 500:
        item["context_omitted"] = True
    else:
        item.update(extra)
