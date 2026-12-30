"""Spend only unused return space on text from already authorized ranked hits.

Grouping controls the number of representatives, not the number of independent
facts. Nested hits inherit one exact source and edition and keep their own
positions. No query, context lookup or model call is performed here.
"""

from __future__ import annotations

from collections import defaultdict
from itertools import zip_longest
import json

# Independent ablations in the isolated regression harness. Clients can keep
# both earlier limits by explicitly requesting the compact representation.
COMPLETE_TEXT = True
RELATED_HITS = True

_CLIP_FIELDS = ("omitted_before", "omitted_after", "visible_questions", "omitted_questions")
_LOCAL_FIELDS = (
    "chunk_index",
    "segment_id",
    "location",
    "text",
    "offset",
    "truncated",
    "questions",
    "alias",
    *_CLIP_FIELDS,
)


def safe_to_expand(hit):
    return (
        hit.section not in ("批注", "笔记", "历史识别稿")
        and "[批注 " not in hit.content
        and bool(hit.content.strip())
    )


def _size(item):
    return len(json.dumps(item, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf8"))


def _whole(row, text):
    """Restore the original span only when it really contains the visible one."""
    start = row.get("offset")
    if (
        not row["truncated"]
        or type(start) is not int
        or start < 0
        or not text
        or text[start : start + len(row["text"])] != row["text"]
    ):
        return None
    full = {k: v for k, v in row.items() if k not in _CLIP_FIELDS}
    full.update(text=text, offset=0, truncated=False)
    return full


def rounds(groups):
    """One additional position per representative per pass, in ranked order."""
    for batch in zip_longest(*groups):
        for i, value in enumerate(batch):
            if value is not None:
                yield i, value


def augment(result, ranked, originals, budget, *, grouped, receipt):
    """Augment a single page after the ordinary page and table budget is fixed."""
    hits = result["hits"]
    if not hits:
        return
    room = budget - _size(result) - (_size({"delivery_id": "0" * 32}) - 1 if receipt else 0)

    def identity(hit):
        return hit["relative_path"], hit["revision"], hit["edition"]

    def key(hit):
        position = hit["chunk_index"] if grouped else hit["segment_id"] or hit["chunk_index"]
        return hit["relative_path"], hit["revision"], position

    if COMPLETE_TEXT:
        upgrades = []
        for i, h in enumerate(hits):
            expanded = _whole(h, originals.get(key(h)))
            if expanded is not None:
                upgrades.append((_size(expanded) - _size(h), i, expanded))
        # Maximize the number of whole lead excerpts. Never remove an earlier
        # hit or shorten one to add more content to a different source.
        for delta, i, expanded in sorted(upgrades):
            if delta <= room:
                hits[i] = expanded
                room -= delta

    if not grouped or not RELATED_HITS:
        return
    by_doc = defaultdict(list)
    represented = {identity(h): key(h) for h in hits}
    for h in ranked:
        doc = identity(h)
        if doc in represented and key(h) != represented[doc]:
            by_doc[doc].append(h)

    groups = [by_doc[identity(h)] for h in hits]
    # Work on copies, not the shared candidates used to build later cursors.
    open_positions = [[] for _ in hits]
    for i, source in rounds(groups):
        child = {k: source[k] for k in _LOCAL_FIELDS if k in source}
        full = _whole(child, originals.get(key(source))) if COMPLETE_TEXT else None
        parent = hits[i]
        added = parent.get("additional_hits", [])
        for candidate in (full, child) if full is not None else (child,):
            delta = _size(candidate) + (1 if added else len(',"additional_hits":[]'))
            if delta <= room:
                hits[i] = dict(parent, additional_hits=[*added, candidate])
                room -= delta
                break
        else:
            open_positions[i].append(source["chunk_index"])

    # Only locators, not unshown text or a claim of full coverage. If even
    # the locators do not fit, matching_fragments still exposes the shortfall.
    for i, offsets in enumerate(open_positions):
        if not offsets:
            continue
        cost = len(',"pending_chunks":') + _size(offsets)
        if cost <= room:
            hits[i] = dict(hits[i], pending_chunks=offsets)
            room -= cost


def markdown_groups(hits, selected):
    """Canonical source grouping may combine a PDF and a separate OCR file.
    They must never share a continuation pin, nor may two different projects.
    """

    def key(h):
        return (h.project, h.relative_path, h.doc_id, h.source_revision, h.review_version)

    primary = {
        key(h): i for i, h in enumerate(selected) if getattr(h, "source_revision", "") and safe_to_expand(h)
    }
    groups = [[] for _ in selected]
    seen = [{(row.chunk_index, row.segment_id)} for row in selected]
    for hit in hits:
        if not getattr(hit, "source_revision", "") or not safe_to_expand(hit):
            continue
        i = primary.get(key(hit))
        marker = hit.chunk_index, hit.segment_id
        if i is not None and marker not in seen[i]:
            seen[i].add(marker)
            groups[i].append(hit)
    return groups


def check_position(cat, info, hit, *, filtered=False):
    """A content revision can survive an index rebuild; chunk coordinates cannot."""
    from paper_rag.evidence_store import check
    from paper_rag.research.catalog import CHANGED

    store = cat.s.index.store if info["edition"] == "confirmed" else cat.raw
    with store._lock:
        row = store._conn.execute(
            "SELECT content,location,section FROM chunks WHERE doc_id=? AND chunk_index=? AND chunk_id=?",
            (info["doc_id"], hit.chunk_index, hit.chunk_id),
        ).fetchone()
    check(
        row is not None
        and row["location"] == hit.location
        and (filtered or row["content"] == hit.content)
        and (info["edition"] != "confirmed" or row["section"] == hit.segment_id),
        CHANGED,
    )
