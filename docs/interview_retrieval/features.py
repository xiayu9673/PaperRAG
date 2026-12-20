"""Optional offline feature calculation. Never loads the daily knowledge base or a project index."""

import sys
from pathlib import Path

import numpy as np

from .fixture import all_docs, encode, sha


def vectors(cache, dest):
    from paper_rag.embedder import LocalEmbedder
    from paper_rag.model_cache import default_cache_status

    assert all(default_cache_status(cache)[k] for k in ("qwen", "bge"))
    model = LocalEmbedder(cache_dir=cache, idle_unload_seconds=0)
    texts = all_docs()
    parts = []
    for i in range(0, len(texts), 64):
        parts.append(model.embed_documents(texts[i : i + 64]))
        print("Qwen", min(len(texts), i + 64), len(texts), flush=True)
    rows = np.vstack(parts)
    assert len(rows) == len(texts) and np.isfinite(rows).all()
    np.savez(dest, x=rows, name=model.model_name, stamp=sha(encode(texts).encode()))


def load(path):
    texts = all_docs()
    with np.load(path, allow_pickle=False) as z:
        assert str(z["stamp"]) == sha(encode(texts).encode())
        return dict(zip(texts, z["x"], strict=True))


if __name__ == "__main__":
    vectors(Path(sys.argv[1]).resolve(), Path(sys.argv[2]))
