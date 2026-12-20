"""Distractor-only sensitivity. One synthetic pool. Do not interpret new links as annotated negatives."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np

from paper_rag.embedder import LocalEmbedder

from .dataset import pair, write
from .dense.extra import check
from .native import rank, shortlist
from .protocol import read, verify


def run(cache):
    verify()
    check()
    pool = {}
    references = set()
    terms = []
    for prefix in ("", "dense/"):
        inputs = read(prefix + "inputs.json")
        targets = read(prefix + "reference.json")
        for group, case in inputs.items():
            terms += case["terms"]
            for i, t in case["units"].items():
                # Four longer interviews plus two compendia in a new fictional site.
                pool[group + i] = t
            for address, item in targets[group]["gold"].items():
                if item["label"] != "N":
                    references.add(pair(*(group + key for key in address.split("~"))))
    now = time.monotonic()
    keylist = sorted(pool)
    model = LocalEmbedder(cache_dir=cache, idle_unload_seconds=0)
    matrix = model.embed_documents([pool[k]["text"] for k in keylist])
    embeddings = dict(zip(keylist, matrix / np.linalg.norm(matrix, axis=1, keepdims=True), strict=True))
    middle = time.monotonic()
    f = rank(pool, terms, embeddings)
    end = time.monotonic()
    rows = {}
    for channel in ["score", "vec", "lex"]:
        for k in (1, 2, 3, 5):
            menu = set(shortlist(f, k, channel))
            rows[channel + str(k)] = dict(
                candidates=len(menu), covered=len(menu & references), missed=sorted(references - menu)
            )
    return dict(
        chars=sum(len(v["text"]) for v in pool.values()),
        units=len(pool),
        targets=len(references),
        universe=len(f),
        embed_s=round(middle - now, 4),
        rank_s=round(end - middle, 4),
        rows=rows,
    )


if __name__ == "__main__":
    data = run(Path(sys.argv[1]).resolve())
    if "--export" in sys.argv:
        write("scale.json", data)
    else:
        assert read("scale.json")["rows"] == data["rows"]
    print(
        data["units"],
        data["universe"],
        data["targets"],
        [(k, r["covered"], r["candidates"]) for k, r in data["rows"].items()],
    )
