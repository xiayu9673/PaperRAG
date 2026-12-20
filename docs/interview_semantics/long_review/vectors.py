"""Optional local, offline Qwen representations, computed once for all three permutations."""

import argparse
from pathlib import Path

import numpy as np

from paper_rag.embedder import LocalEmbedder
from paper_rag.model_cache import default_cache_status

from .corpus import plans, sig


def unique():
    return sorted(
        {s for i in range(2) for d in plans(i, "near")[0].values() for s in d}, key=lambda s: (len(s), s)
    )


def build(cache, dest):
    if not default_cache_status(cache)["qwen"]:
        raise ValueError("Missing local model")
    engine = LocalEmbedder(cache_dir=cache, idle_unload_seconds=0)
    sentences = unique()
    parts = []
    for n in range(0, len(sentences), 128):
        parts.append(engine.embed_documents(sentences[n : n + 128]))
        print(n + len(parts[-1]), "/", len(sentences), flush=True)
    matrix = np.vstack(parts)
    assert np.isfinite(matrix).all()
    np.savez(dest, x=matrix, index=sig(sentences), name=engine.model_name)


class Cached:
    def __init__(self, inp):
        u = unique()
        with np.load(inp, allow_pickle=False) as z:
            assert str(z["index"]) == sig(u)
            self.model_name = str(z["name"])
            self.rows = dict(zip(u, z["x"], strict=True))

    def embed_documents(self, texts):
        return np.vstack([self.rows[s] for s in texts])


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("cache", type=Path)
    p.add_argument("output", type=Path)
    opts = p.parse_args()
    build(opts.cache, opts.output)
