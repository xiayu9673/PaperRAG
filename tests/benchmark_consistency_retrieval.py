"""Run only on the frozen fictional retrieval packs. Position metadata is used for scoring only."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from docs.interview_retrieval.confirm import material
from docs.interview_retrieval.fixture import PANELS, PROJECTS, build
from docs.interview_semantics.long_review.run import freeze, isolated, markers
from docs.interview_semantics.long_review.vectors import Cached
from paper_rag.consistency import retrieval, scope
from paper_rag.embedder import LocalEmbedder
from paper_rag.reranker import LocalReranker


def bench(engine, vector):
    search = retrieval.LocalIndex(engine)

    def evaluate(s, pairs, goals, tag):
        counts = Counter()
        for key, edge in pairs.items():
            targets = goals[key]
            ends = [scope.end(s, k, s["units"][k]["text"]) for k in edge]
            output = search.search(s, ends, identity=tag, semantic=vector)
            options = output["options"]
            selected = [o["id"] for o in options]
            assert all(s["units"][o["id"]]["source"] == s["units"][o["target"]]["source"] for o in options)
            assert len(selected) <= 6 and not set(selected) & set(edge)
            assert not vector or all(x["semantic"] and x["rerank"] for x in output["summary"])
            counts["hits"] += len(targets & set(selected))
            counts["required"] += len(targets)
            counts["pairs"] += targets <= set(selected)
            counts["top1"] += targets <= {c["id"] for c in options if c["rank"] == 1}
            counts["n"] += 1
            if (
                len(targets) == 2
                and len({s["units"][v]["source"] for v in targets if v in s["units"]}) == 1
                and targets <= s["units"].keys()
            ):
                counts["same_side"] += 1
                counts["same_side_found"] += targets <= set(selected)
            if args.misses and not targets <= set(selected):
                print("miss", tag, key, sorted(targets - set(selected)), flush=True)
        return counts

    for layout in ["near", "far", "withheld"]:
        count = Counter()
        with isolated(layout) as ledger:
            for site in range(2):
                _, s, _ = freeze(ledger, site, layout)
                pos = markers(site, layout)
                q = {k: [x for x, y in v] for k, v in pos.items()}
                goals = {k: {y for x, y in v} for k, v in pos.items()}
                count.update(evaluate(s, q, goals, (layout, site)))
        print(layout, dict(count), flush=True)
    for name, tasks in [("main", [g + p for g in PROJECTS for p in PANELS]), ("fresh", ["E", "F"])]:
        count = Counter()
        for t in tasks:
            s, pairs, _, _, answers = material(t) if len(t) == 1 else build(*t)
            goals = {k: set(v["wanted"]) for k, v in answers.items() if v["wanted"] and v["label"] != "U"}
            # The frozen benchmark excludes other primary turns from supplementation.
            for k, targets in goals.items():
                eligible = set(s["units"]) - {v for i, edge in pairs.items() if i != k for v in edge}
                snap = dict(
                    s,
                    sources={
                        sid: dict(src, units=[v for v in src["units"] if v in eligible])
                        for sid, src in s["sources"].items()
                    },
                )
                count.update(evaluate(snap, {k: pairs[k]}, {k: targets}, t))
        print(name, dict(count), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("cache", type=Path)
    p.add_argument("--vector", action="store_true")
    p.add_argument("--prior-cache", type=Path)
    p.add_argument("--misses", action="store_true", help="print fictional case and position ids only")
    args = p.parse_args()
    root = args.cache.resolve()
    cfg = SimpleNamespace(model_cache_dir=root, reranker=SimpleNamespace(enabled=True))
    engine = SimpleNamespace(config=cfg)
    if args.vector:
        engine.reranker = LocalReranker(cache_dir=root, idle_unload_seconds=0)
        base = LocalEmbedder(cache_dir=root, idle_unload_seconds=0)
        saved = Cached(args.prior_cache).rows if args.prior_cache else {}

        class Embedding:
            model_name = base.model_name

            def embed_documents(self, texts):
                missing = list(dict.fromkeys(t for t in texts if t not in saved))
                if missing:
                    saved.update(zip(missing, base.embed_documents(missing), strict=True))
                return np.vstack([saved[t] for t in texts])

        engine.embedder = Embedding()
    bench(engine, args.vector)
