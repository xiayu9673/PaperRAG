"""Compare literal coverage with the same input under R2 and R5 (offline)."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from paper_rag.research import literal
from paper_rag.research.catalog import Scope
from paper_rag.review_core import ReviewCore
from paper_rag.review_index import ReviewIndex
from scripts.evaluate_v27_research import engine_for
from scripts.v27_route_tasks import corpus

# Expected occurrences by original document key. QX-5817 also occurs as a
# substring of longer, unrelated identifiers. Keep the literal positions.
GOLD = [
    ("QX-5817", ["paid", "budget", "other"] + [f"noise{i}_1" for i in range(8)]),
    ("QX-5817，银行回单", ["paid"]),
    ("轮值试点第一组参加了", ["a", "c"]),
    ("一个也没来", ["b"]),
    ("青涧合作社", ["pump", "queue"]),
    ("松湖站", ["january", "season"]),
    ("河西阅览点", ["proposal", "log"]),
    ("已落实连续十二周", []),
    ("final authority over expenditures", ["eng"]),
]


def measure(cache):
    if os.environ.get("HF_HUB_OFFLINE") != "1":
        raise RuntimeError("Run with HF_HUB_OFFLINE=1")
    docs = corpus()
    rows = []
    with tempfile.TemporaryDirectory() as temp, closing(engine_for(Path(temp), cache)) as eng:
        root = eng.config.primary_dir / "样本甲"
        root.mkdir(exist_ok=True)
        for code, (_, text) in docs.items():
            (root / (code + ".txt")).write_text(text, encoding="utf8")
        assert not eng.sync_primary().errors
        with closing(ReviewIndex(eng, ReviewCore(eng))) as idx:
            scope = Scope(eng, idx.core, idx, root.name)
            for n, (query, targets) in enumerate(GOLD):
                for method in ("R1", "R2", "R5") if n % 2 == 0 else ("R5", "R2", "R1"):
                    for trial in (1, 2):
                        info = {}
                        with (
                            patch.object(
                                eng.embedder, "embed_query", wraps=eng.embedder.embed_query
                            ) as vector,
                            patch.object(eng.reranker, "score", wraps=eng.reranker.score) as score,
                        ):
                            start = time.perf_counter()
                            if method == "R1":
                                page = literal.search(scope.catalog("primary"), query, max_bytes=60000)
                                assert not page["next_cursor"] and not page["partial"]
                                hits = [h["relative_path"] for h in page["hits"]]
                            else:
                                hits = [
                                    h.relative_path
                                    for h in eng.search_primary(
                                        query,
                                        project=scope.project,
                                        mode="keyword" if method == "R2" else "hybrid",
                                        top_k=5,
                                        rerank=method == "R5",
                                        timing_out=info,
                                    )
                                ]
                            elapsed = (time.perf_counter() - start) * 1000
                            keys = [docs[Path(name).stem][0] for name in hits]
                            if method == "R1":
                                assert sorted(keys) == sorted(targets)
                            if method in ("R1", "R2"):
                                assert not vector.called and not score.called
                            rows.append(
                                dict(
                                    n=n,
                                    method=method,
                                    trial=trial,
                                    query=query,
                                    required=targets,
                                    retrieved=keys,
                                    vector=vector.call_count,
                                    score=score.call_count,
                                    ms=round(elapsed, 3),
                                    profile=info,
                                )
                            )
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    rows = measure(args.cache.resolve())
    args.out.write_text(json.dumps(rows, ensure_ascii=False, indent=2))
    print(len(rows), "measurements")
