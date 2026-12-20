"""Create an offline shortlist cache by replaying real product options, then experimental sources."""

import sys
import time
from pathlib import Path

from paper_rag.reranker import LocalReranker

from .features import load
from .fixture import PANELS, PROJECTS, build, write
from .retrieve import Index, legacy


def compute(s, q, vectors, scorer):
    index = Index(s, vectors, {k for edge in q.values() for k in edge} if len(q) == 8 else ())
    out = {}
    for key, edge in q.items():
        edge = tuple(edge)
        m = index.shortlists(edge, scorer)
        m["bounded"], blocked = legacy(s, edge, "bounded")
        m["catalog"], _ = legacy(s, edge, "directory")
        m["fair"] = [
            choices[0] for side in edge if (choices := [k for k in m["catalog"] if index.same(k, side)])
        ]
        m["blocked"] = blocked
        for n, li in m.items():
            if n == "blocked":
                continue
            assert len(set(li)) == len(li) and all(k in s["units"] and k not in edge for k in li)
        out[key] = m
    return out


def run(modeldir, vec, dest, old=False):
    from paper_rag.model_cache import default_cache_status

    assert default_cache_status(modeldir)["bge"]
    rerank = LocalReranker(cache_dir=modeldir, idle_unload_seconds=0)
    seen = {}

    def score(q, docs):
        unseen = list(dict.fromkeys(t for t in docs if (q, t) not in seen))
        if unseen:
            z = rerank.score(q, unseen)
            for s, v in zip(unseen, z, strict=True):
                seen[q, s] = v
        return [seen[q, t] for t in docs]

    result = {}
    t = time.monotonic()
    if not old:
        v = load(vec)
        for g in PROJECTS:
            for p in PANELS:
                snap, pairs, *_ = build(g, p)
                result[g + p] = compute(snap, pairs, v, score)
                print(g, p, len(seen), round(time.monotonic() - t, 2), flush=True)
    else:
        from docs.interview_semantics.long_review.run import (
            CONTEXT,
            Cached,
            freeze,
            isolated,
            markers,
        )

        v = Cached(vec).rows
        for layout in CONTEXT:
            result[layout] = {}
            with isolated(layout) as ledger:
                for site in (0, 1):
                    _, snap, _ = freeze(ledger, site, layout)
                    positions = markers(site, layout)
                    q = {k: [p[0] for p in side] for k, side in positions.items()}
                    result[layout].update(compute(snap, q, v, score))
                    print(layout, site, len(seen), round(time.monotonic() - t, 2), flush=True)
    write(dest, result)


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve(), Path(sys.argv[2]), Path(sys.argv[3]), "--prior" in sys.argv)
