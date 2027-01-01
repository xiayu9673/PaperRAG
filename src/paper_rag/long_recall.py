"""Opt-in long paper recall, scoped to the already authorized dense rows.

The mean dot product is the dot product with the mean paragraph vector.
Pool scores, never texts. No secondary embedding, persistent cache, thread or
additional BGE call. Only real paragraph coordinates leave this module.
"""

from __future__ import annotations

import json
import sqlite3
from heapq import nlargest
from itertools import groupby, zip_longest

from .resources import memory_pressure

MIN_PIECES = 8
MAX_PIECES = 65536


def _spans(data, mode):
    # No adjacency across removed, missing or superseded paragraphs.
    for _, rows in groupby(enumerate(data), key=lambda pair: pair[1][0] - pair[0]):
        block = [row for _, row in rows]

        def windows(ids):
            if len(ids) <= 12:
                yield ids
                return
            for offset in range(0, len(ids), 6):
                yield ids[offset : offset + 12]
                if offset + 12 >= len(ids):
                    break

        if mode == "chapters" and len({r[1] for r in block if r[1]}) > 1:
            segments = []
            for _, part in groupby(block, key=lambda r: r[1]):
                rows = [r[2] for r in part]
                if segments and (len(segments[-1]) < 3 or len(rows) < 3):
                    segments[-1].extend(rows)
                else:
                    segments.append(rows)
            for group in segments:
                yield from windows(group)
        else:
            yield from windows([r[2] for r in block])


def _peaks(rows, scores, locations, mode):
    documents = []
    spans = []
    for _, group in groupby(rows, key=lambda r: r[0]):
        data = [(pos, section, locations[chunk]) for _, pos, section, chunk in group]
        if len(data) < MIN_PIECES:
            continue

        def strongest(ids, count):
            best = nlargest(count, ids, key=lambda i: scores[i])
            return sum(float(scores[i]) for i in best) / len(best), best

        value, ids = strongest((r[2] for r in data), 4)
        documents.append((value, ids[0]))
        for span in _spans(data, mode):
            if len(span) < 2:
                continue
            value, ids = strongest(span, 3)
            spans.append((value, ids[0]))
            if len(ids) > 1:
                spans.append(((value + float(scores[ids[1]])) / 2, ids[1]))
    return documents, spans


def candidates(conn, chunk_ids, scores, mode):
    """Select leads from the user's filtered corpus. No unrelated text is loaded."""
    if not MIN_PIECES <= len(scores) <= MAX_PIECES or memory_pressure():
        return ()
    try:
        locations = {int(cid): i for i, cid in enumerate(chunk_ids)}
        cursor = conn.execute(
            """SELECT doc_id,chunk_index,substr(section,1,128),chunk_id FROM chunks
               WHERE chunk_id IN (SELECT value FROM json_each(?))
               ORDER BY doc_id,chunk_index,chunk_id""",
            (json.dumps(list(locations)),),
        )
        docs, spans = _peaks(cursor, scores, locations, mode)

        def take(items):
            return [int(chunk_ids[i]) for _, i in nlargest(50, items, key=lambda x: (x[0], -x[1]))]

        return tuple(
            dict.fromkeys(i for pair in zip_longest(take(docs), take(spans)) for i in pair if i is not None)
        )
    except (sqlite3.OperationalError, MemoryError):
        return ()


def supplement(scored, leaders, top_k):
    """Preserve full early scoring batches and the candidate budget.

    Promote only genuine RRF candidates near the cutoff, in the final partial
    batch (two places at k=50). The rest remain available for weak queries.
    Never invent coordinates, scores or text.
    """
    if not leaders or len(scored) <= top_k or top_k <= 8:
        return scored
    # Never touch the leading batch, or more than one fifth of the results.
    free = min(top_k // 5, (top_k - 1) % 8 + 1)
    floor = scored[top_k - 1][0] * 0.85
    head = {i for _, i in scored[:top_k]}
    nearby = {i for score, i in scored[top_k : top_k + 50] if score >= floor}
    selected = set([i for i in leaders if i not in head and i in nearby][:free])
    if not selected:
        return scored
    retained = top_k - len(selected)
    promoted = [pair for pair in scored[top_k:] if pair[1] in selected]
    return scored[:retained] + promoted + [pair for pair in scored[retained:] if pair[1] not in selected]
