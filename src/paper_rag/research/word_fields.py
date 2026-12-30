"""Read Word field boundaries without evaluating instructions or exporting their contents."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field


@dataclass
class _Field:
    start: int
    code: list[str] = field(default_factory=list)
    result: tuple[int, int] | None = None
    broken: bool = False


def _navigation(code):
    # REF can be a numbered citation. Never allow it, ADDIN or an unknown
    # field through just because another field in the paragraph is PAGEREF.
    if re.match(r"(?:PAGE|NUMPAGES|SECTIONPAGES)(?=\s|\\|$)", code, re.I):
        return True
    if re.match(r'PAGEREF\s+(?:"[^"]+"|[^\s\\"]+)', code, re.I):
        return True
    return bool(re.match(r'HYPERLINK\s+\\l\s+"?_Toc\w+', code, re.I))


def _spans(ranges, rows):
    """Yield each covered character at most once even for nested fields."""
    previous = (0, 0)
    for start, end in sorted(ranges):
        start = max(start, previous)
        if start >= end:
            continue
        previous = end
        for i in range(start[0], end[0] + 1):
            yield i, start[1] if i == start[0] else 0, end[1] if i == end[0] else len(rows[i]["text"])


def resolve_fields(rows):
    """Resolve one story at a time. An unclosed TOC must never hide the rest of a draft."""
    stack, contents, protected = [], [], []
    review = Counter()

    def warn(first, last):
        review[first] += 1
        review[last + 1] -= 1

    for i, row in enumerate(rows):
        for kind, pos, value in row.pop("_fields", ()):
            if kind == "begin":
                stack.append(_Field(i))
            elif not stack:
                warn(i, i)
            elif kind == "instruction" and stack[-1].result is None:
                stack[-1].code.append(value)
            elif kind == "separate" and stack[-1].result is None:
                stack[-1].result = (i, pos)
            elif kind == "end":
                current = stack.pop()
                code = "".join(current.code).strip()
                if not current.broken:
                    if current.result is not None and re.match(r"TOC(?=\s|\\|$)", code, re.I):
                        contents.append((current.result, (i, pos)))
                        continue
                    if _navigation(code):
                        continue
                if current.result is not None:
                    # Keep an actual citation embedded in a generated paragraph.
                    protected.append((current.result, (i, pos)))
                warn(current.start, i)
            else:
                stack[-1].broken = True
                warn(i, i)
    for current in stack:
        warn(current.start, current.start)

    # Only the scan view is masked. Word text, note offsets and paragraph
    # numbers remain unchanged for comparing versions and following anchors.
    masks = {}
    for i, start, end in _spans(contents, rows):
        if i not in masks:
            masks[i] = bytearray(len(rows[i]["text"]))
        masks[i][start:end] = b"\x01" * (end - start)
    depth = 0
    for i, row in enumerate(rows):
        depth += review[i]
        if depth:
            row["manual"].append("文献域须人工核对")
        if row.pop("toc", False) and i not in masks:
            masks[i] = bytearray(b"\x01") * len(row["text"])
    if not masks:
        return
    for i, start, end in _spans(protected, rows):
        if i in masks:
            masks[i][start:end] = b"\x00" * (end - start)
    for i, mask in masks.items():
        row = rows[i]
        visible = "".join("\n" if flag else ch for ch, flag in zip(row["text"], mask))
        if not visible.strip() and not row["notes"]:
            row["toc"] = True
        elif visible != row["text"]:
            row["_audit_text"] = visible
