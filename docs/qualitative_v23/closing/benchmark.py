"""Reproducible offline workload. Never open a configured personal library."""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from starlette.responses import JSONResponse

from paper_rag.evidence_resolver import Resolver
from paper_rag.evidence_routes import Evidence
from paper_rag.evidence_store import Records
from paper_rag.qualitative.codes import Book
from paper_rag.qualitative.research import Research
from paper_rag.review_core import ReviewCore
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine


def seed(engine, n, project="Trial", case_count=6, columns=12):
    root = engine.config.primary_dir / project
    root.mkdir(exist_ok=True)
    api = Evidence(engine, ReviewCore(engine))
    opened = api.handle("open", {"project": project})
    scope = {k: opened[k] for k in ("project", "space_id", "generation")}
    db = api.store._conn
    with api.store._lock, db:
        rec = Records(db, engine.config, scope)
        book = Book(rec)
        codes = [book.create({"name": "示例码" + str(j)}) for j in range(columns)]
        cases = []
        for i in range(case_count):
            pairs = []
            name = f"片段{i}.txt"
            qs = [
                f"第{i}份模拟访谈，第{j}段，受访者谈代办过程：材料递交以后还需要等通知，具体细节不清楚。"
                for j in range(n // case_count + (i < n % case_count))
            ]
            (root / name).write_text("\n\n".join(qs), "utf8")
            src = Resolver(engine, api.review, project).read("primary", name, "text")
            for j, q in enumerate(qs):
                assert src.unit(j)["text"] == q
                d = src.selection(j, 0, len(q))
                k = rec.save(d, {})["id"]
                book.assign(
                    {**d, "id": k},
                    {"codes": [codes[(j + a) % columns] for a in (0, 1, 2)]},
                )
                pairs.append({"id": k, "relation": "亲历"})
            cases.append(
                Research(rec).save("case", {"name": f"村{i}", "items": pairs})["id"]
            )
        rec.touch()
    return api, scope, cases


def measure(n, mode, repeats):
    with (
        tempfile.TemporaryDirectory(prefix="matrix-") as tmp,
        closing(make_engine(_write_test_config(Path(tmp)))) as engine,
    ):
        assert engine.config.primary_dir.resolve().is_relative_to(Path(tmp).resolve())
        api, scope, cases = seed(engine, n)

        def once(subset, index=0):
            if mode == "fresh":
                getattr(api, "_screen_cache", {}).clear()
            start = time.perf_counter()
            spec = {"cases": cases[:1] if subset else []}
            if mode == "rotate":
                mask = 63 - (index % 63)
                spec["cases"] = [x for i, x in enumerate(cases) if (mask >> i) & 1]
            if mode != "full":
                payload = api.handle("qa/overview", {**scope, **spec})
                size = len(JSONResponse(payload).body)
                result = payload["matrix"]
            else:
                catalog = api.handle("qa/catalog", scope)
                size = len(JSONResponse(catalog).body)
                result = api.handle(
                    "qa/matrix", dict(**scope, serial=catalog["serial"], **spec)
                )
                size += len(JSONResponse(result).body)
            elapsed = 1000 * (time.perf_counter() - start)
            expected = sum(
                n // 6 + int(i < n % 6)
                for i, x in enumerate(cases)
                if not spec["cases"] or x in spec["cases"]
            )
            assert result["counts"] == {
                "items": expected,
                "marks": expected * 3,
                "sources": len(spec["cases"]) or 6,
            }
            assert (
                sum(
                    cell["counts"]["marks"]
                    for row in result["rows"]
                    for cell in row["cells"]
                )
                == 3 * expected
            )
            return elapsed, size

        for subset in (False, True) if n == 6000 and mode != "rotate" else (False,):
            cold, size = once(subset)
            times = [once(subset, j + 1)[0] for j in range(repeats)]
            row = {
                "n": n,
                "one_case": subset,
                "mode": mode,
                "samples": repeats,
                "first_ms": round(cold, 1),
                "json_bytes": size,
                "median_ms": round(statistics.median(times), 1),
                "p95_ms": round(sorted(times)[math.ceil(0.95 * repeats) - 1], 1),
            }
            if sys.platform == "darwin":
                import resource

                row["process_high_water_mib"] = round(
                    resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20, 1
                )
            print(json.dumps(row), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode", choices=("screen", "full", "fresh", "rotate"), default="screen"
    )
    parser.add_argument(
        "--sizes", type=int, nargs="+", default=[1000, 5000, 6000, 10000]
    )
    parser.add_argument("--repeat", type=int, default=30)
    args = parser.parse_args()
    for size in args.sizes:
        measure(size, args.mode, args.repeat)
