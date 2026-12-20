"""Unicode code-point coordinates, always relative to the frozen original turn."""

from __future__ import annotations

import hashlib
import json
import re
from difflib import SequenceMatcher

from paper_rag.feedback import InputProblem


def require(ok, message="评测记录格式不正确。请检查原文、段号和位置。"):
    if not ok:
        raise InputProblem(message)


def text(s, maximum=120000, *, nonempty=False):
    require(
        isinstance(s, str)
        and len(s) <= maximum
        and (not nonempty or s.strip())
        and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", s)
    )
    return s


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)


def digest(obj):
    return hashlib.sha256(encode(obj).encode()).hexdigest()


def bounds(source, start, end, quote):
    require(
        type(start) is int
        and type(end) is int
        and 0 <= start <= end <= len(source)
        and source[start:end] == quote,
        "原文与标注范围不一致。请核对版本和字符位置。",
    )
    return start, end


def locate(source, quote, start=None):
    """Allow exact unambiguous snippets. Insertions need an explicit boundary."""
    text(quote)
    if start is None:
        start = source.find(quote)
        require(
            quote and start >= 0 and source.find(quote, start + 1) < 0, "文字缺失或出现多次，请提供准确位置。"
        )
    require(type(start) is int)
    return bounds(source, start, start + len(quote), quote)


def strings(turn, field):
    require(field in ("body", "speaker"))
    if field == "speaker":
        return turn["speaker"], turn["candidate_speaker"]
    return turn["original"], turn["candidate"]


def trim(start, old, new):
    """Remove unchanged context from a single exact replacement, including insertion anchors."""
    i = 0
    while i < min(len(old), len(new)) and old[i] == new[i]:
        i += 1
    j, k = len(old), len(new)
    while j > i and k > i and old[j - 1] == new[k - 1]:
        j -= 1
        k -= 1
    return start + i, start + j, new[i:k]


def edits(turn, field):
    """Return non-overlapping replacements in both coordinate spaces."""
    src, dst = strings(turn, field)
    regions = turn.get("patches", {}).get(field)
    if src == dst and regions is None:
        return []
    if field == "speaker":
        return [(0, len(src), 0, len(dst))]
    if regions is not None:
        delta = 0
        out = []
        pos = 0
        for a, b, replacement in regions:
            require(pos <= a <= b <= len(src) and dst[pos + delta : a + delta] == src[pos:a])
            require(dst[a + delta : a + delta + len(replacement)] == replacement)
            start, end, change = trim(a, src[a:b], replacement)
            if start != end or change:
                out.append((start, end, start + delta, start + delta + len(change)))
            delta += len(replacement) - (b - a)
            pos = b
        require(src[pos:] == dst[pos + delta :])
        return out
    # Bound the cost on extremely long repetitive turns. Do not guess internal offsets.
    if len(src) * len(dst) > 16_000_000:
        a, b, new = trim(0, src, dst)
        return [(a, b, a, a + len(new))]
    return [
        (a, b, c, d)
        for op, a, b, c, d in SequenceMatcher(None, src, dst, autojunk=False).get_opcodes()
        if op != "equal"
    ]


def project(regions, start, stop):
    """Project a source interval onto the candidate, including overlapping replacements."""
    left, right = start, stop
    for a, b, c, d in regions:
        delta = (d - c) - (b - a)
        if b <= start and not (a == b == start == stop):
            left += delta
            right += delta
        elif a >= stop and not (a == b == start == stop):
            break
        else:
            if a <= start:
                left = c
            right = d if b >= stop else right + delta
    return left, right


def point(turn, field, span, target, kind, reason, *, level="normal", **extra):
    src, dst = strings(turn, field)
    a, b = span
    c, d = target
    require(0 <= a <= b <= len(src) and 0 <= c <= d <= len(dst))
    require(kind in ("M", "O", "P", "U", "E") and level in ("normal", "high"))
    return dict(
        segment_id=turn["id"],
        field=field,
        start=a,
        end=b,
        c_start=c,
        c_end=d,
        original=src[a:b],
        candidate=dst[c:d],
        kind=kind,
        reason=text(reason, 2000, nonempty=True),
        level="high" if kind == "P" else level,
        **extra,
    )


def identity(p):
    return (p["segment_id"], p["field"], p["start"], p["end"], p["c_start"], p["c_end"])
