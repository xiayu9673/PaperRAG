"""Offline first-page/continuation baseline. Uses synthetic text, no personal library.

Run with python -m tests.benchmark_v29_literal. Latencies are local calls to the
registered read-only tool, not model inference, client UI or transport time.
"""

import json
import math
import statistics
import tempfile
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from paper_rag.research import literal
from tests.test_rag_pipeline import _make_text_pdf
from tests.test_v27_compact_delivery import _isolated, _tools


def _fixture(engine, files):
    root = engine.config.theory_dir
    expected = {}
    for n in range(files):
        token = f"Case-{n:04d}"
        needle = "P9" if n % 7 == 0 else "Q8"
        line = f"{token} / {needle} record."
        if n % 10 == 0:
            path = root / f"{token}.pdf"
            # Vary both pages to avoid repeated page furniture suppression.
            _make_text_pdf(
                path,
                [
                    line + " Initial allocation under review.",
                    f"Final amendment for {token}, status not confirmed.",
                ],
            )
        else:
            path = root / f"{token}.md"
            body = f"# {token}\n{line}\n" + (
                "核对历次拨款，记录没有获批的部分。\n" * (480 if n % 19 == 0 else 12)
            )
            path.write_text(body + "末次更正尚未生效。", encoding="utf-8")
        if needle == "P9":
            expected[path.name] = 1
    return expected


def _summary(values):
    return {
        "n": len(values),
        "median_ms": round(statistics.median(values), 2),
        "p95_ms": round(sorted(values)[math.ceil(len(values) * 0.95) - 1], 2),
    }


def run(root, files=350, rounds=20):
    with _isolated(root) as engine:
        expected = _fixture(engine, files)
        start = perf_counter()
        assert not engine.sync_theory().errors
        build = (perf_counter() - start) * 1000
        search = _tools(None)["search_theory"]
        stats = Counter()

        def timed(name, fn):
            def call(*args, **kwargs):
                before = perf_counter()
                result = fn(*args, **kwargs)
                stats[name + "_ms"] += (perf_counter() - before) * 1000
                stats[name + "_calls"] += 1
                return result

            return call

        def query(term="P9", cursor=None):
            stats.clear()
            start = perf_counter()
            raw = search(mode="literal", query=term, max_bytes=8192, cursor=cursor)
            elapsed = (perf_counter() - start) * 1000
            data = json.loads(raw)
            assert not data.get("error") and not data["partial"] and data["scanned"] == files, data.get(
                "error"
            )
            assert data["total"] == (len(expected) if term == "P9" else 2)
            return elapsed, data, {k: round(v, 2) for k, v in stats.items()}

        with ExitStack() as stack:
            for method in ("_names", "_read", "_extract", "_pdf"):
                stack.enter_context(patch.object(literal, method, timed(method, getattr(literal, method))))
            stack.enter_context(patch.object(literal._Results, "scan", timed("scan", literal._Results.scan)))
            first, data, first_profile = query()
            times, hits = [], Counter()
            while True:
                hits.update(row["relative_path"] for row in data["hits"])
                if not data["next_cursor"]:
                    break
                elapsed, data, last_profile = query(cursor=data["next_cursor"])
                times.append(elapsed)
                assert len(times) <= len(expected)
            assert hits == expected
            warm, repeat = [], []
            for n in range(rounds):
                warm.append(query(f"Case-{n:04d}")[0])
                repeat.append(query()[0])
            print(
                json.dumps(
                    dict(
                        files=files,
                        hits=sum(hits.values()),
                        build_ms=round(build, 2),
                        first_ms=round(first, 2),
                        first_profile=first_profile,
                        last_ms=round(times[-1], 2),
                        last_profile=last_profile,
                        pages=len(times) + 1,
                        through_last_ms=round(first + sum(times), 2),
                        new_queries=_summary(warm),
                        repeated=_summary(repeat),
                    ),
                    indent=2,
                )
            )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as location:
        run(Path(location))
