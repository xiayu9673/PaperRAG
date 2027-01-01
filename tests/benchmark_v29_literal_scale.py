"""Synthetic mixed-library replay and a separate character-index experiment.

Run via python -m tests.benchmark_v29_literal_scale. No real documents, paid
clients or model downloads. Time the registered handler including access checks.
The optional index experiment is strictly post-authorization and offline.
"""

from __future__ import annotations

import json
import math
import statistics
import sys
import tempfile
from collections import defaultdict
from io import BytesIO
from pathlib import Path
from time import perf_counter
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from docx import Document

from paper_rag.research import literal
from tests.test_rag_pipeline import _make_text_pdf
from tests.test_v27_compact_delivery import _isolated, _tools


def report(durations):
    return {
        "median_ms": round(statistics.median(durations), 2),
        "p95_ms": round(sorted(durations)[math.ceil(len(durations) * 0.95) - 1], 2),
    }


def fixture(root, count):
    words = BytesIO()
    doc = Document()
    doc.add_paragraph("Synthetic record SLOT0. Night shift status.")
    doc.add_table(rows=1, cols=2).cell(0, 1).text = "SLOT1"
    doc.save(words)
    with ZipFile(words) as z:
        template = [(n, z.read(n)) for n in z.namelist()]
    for n in range(count):
        folder = root / f"集{n % 17:02}"
        folder.mkdir(exist_ok=True)
        key = f"Record{n:05}"
        marker = "PX9" if n % 19 == 0 else "other"
        if n % 10 == 0:
            _make_text_pdf(
                folder / f"{key}.pdf",
                [
                    "Scheduled temporary ferry service, not yet approved. " + key,
                    "Final decision: no service after closure. " + marker,
                ],
            )
        elif n % 10 == 1:
            with ZipFile(folder / f"{key}.docx", "w", ZIP_DEFLATED) as z:
                for name, data in template:
                    if name == "word/document.xml":
                        data = data.replace(b"SLOT0", key.encode()).replace(b"SLOT1", marker.encode())
                    z.writestr(name, data)
        else:
            intro = f"{key}。本期仍在论证阶段。"
            filler = "问卷记录了听证日期，但不能据此推断全体同意。\n" * (240 if n % 37 == 0 else 12)
            note = "年报更正：没有通航。" + marker + "；后附意见。"
            (folder / f"{key}.md").write_text(intro + filler + note, encoding="utf8")


def collect(fn, term, *, normalized=False, budget=8192):
    cursor = None
    found = []
    elapsed = []
    sizes = []
    for _ in range(300):
        start = perf_counter()
        raw = fn(mode="literal", query=term, normalized=normalized, cursor=cursor, max_bytes=budget)
        elapsed.append((perf_counter() - start) * 1000)
        sizes.append(len(raw.encode()))
        page = json.loads(raw)
        assert not page.get("error") and not page["partial"] and page["offset"] == len(found)
        found.extend(page["hits"])
        cursor = page["next_cursor"]
        if cursor is None:
            assert len(found) == page["total"]
            return found, elapsed, sizes
    raise AssertionError("non-advancing cursor")


def run(root, count):
    with _isolated(root) as e:
        fixture(e.config.theory_dir, count)
        t = perf_counter()
        assert not e.sync_theory().errors
        build = perf_counter() - t
        fn = _tools(None)["search_theory"]
        cache = e.literal_cache
        limits = (cache.parsed.limit, cache.offsets.limit)
        # Keep the old full traversal for a point-by-point reference.
        cache.parsed.limit = cache.offsets.limit = 0
        expected, uncached, _ = collect(fn, "PX9", budget=4096)
        assert len(expected) == math.ceil(count / 19)
        controls = {}
        queries = [
            ("ＰＸ９", True),
            ("未", False),
            ("票据", False),
            ("；后", False),
            ("通航", False),
            ("听证日", False),
        ]
        for term, norm in queries:
            controls[term] = collect(fn, term, normalized=norm, budget=60000)[0]
        cache.clear()
        cache.parsed.limit, cache.offsets.limit = limits
        original = literal._extract
        parses = defaultdict(int)

        def parse(cat, info, path, *args):
            parses[path.suffix] += 1
            return original(cat, info, path, *args)

        with patch.object(literal, "_extract", parse):
            hits, times, sizes = collect(fn, "PX9", budget=4096)
            assert hits == expected
            assert sum(parses.values()) == count
            for term, norm in queries:
                rows, *_ = collect(fn, term, normalized=norm, budget=60000)
                assert rows == controls[term]
            warm = []
            replay = []
            for i in range(20):
                for term, meter in [(f"Record{i:05}", warm), ("PX9", replay)]:
                    t = perf_counter()
                    page = json.loads(fn(query=term, mode="literal", max_bytes=4096))
                    meter.append((perf_counter() - t) * 1000)
                    assert page["scanned"] == count and not page["partial"]
                    assert page["total"] == (math.ceil(count / 19) if term == "PX9" else 1)
            assert sum(parses.values()) == count
        return dict(
            files=count,
            parsed=dict(parses),
            index_seconds=round(build, 2),
            total_bytes=sum(sizes),
            positions_checked=sum(map(len, controls.values())) + len(hits),
            pages=len(times),
            uncached_ms=round(sum(uncached), 2),
            through_last_ms=round(sum(times), 2),
            first_ms=round(times[0], 2),
            last_ms=round(times[-1], 2),
            warm=report(warm),
            repeat=report(replay),
            cache_estimated_bytes=cache.parsed.used + cache.offsets.used,
        )


def gram_experiment():
    # Separate a candidate filter's build/query cost from parsing, safety
    # checks and serialization. Always verify every candidate in full text.
    texts = [
        (
            ("区域资料第" + str(i) + "号。" + "本月完成收集村民意见，审批仍未结束，须查原始签收单。" * 70)
            + ("尾部反例：无补偿；资料收讫公章。" if i % 13 == 0 else "")
        )
        for i in range(1100)
    ]
    cases = [
        "审批",
        "村民",
        "反例",
        "无补偿",
        "意见",
        "签收单",
        "号。",
        "收讫公",
        "档案",
        "原始签",
        "。",
        "未",
    ] + [f"第{n}号" for n in range(90)]

    def replay(index, width):
        timings = []
        results = []
        for term in cases:
            t = perf_counter()
            candidates = range(len(texts)) if len(term) < width or not index else index.get(term[:width], ())
            results.append([(n, x) for n in candidates for x in literal._matches(texts[n], term, False)])
            timings.append((perf_counter() - t) * 1000)
        return results, timings

    gold, base = replay(None, 1)
    print(
        json.dumps(dict(path="continuous", queries=len(cases), total_ms=round(sum(base), 2), **report(base))),
        flush=True,
    )
    for n in [2, 3]:
        index = defaultdict(list)
        t = perf_counter()
        for i, source in enumerate(texts):
            for word in {source[j : j + n] for j in range(len(source) - n + 1)}:
                index[word].append(i)
        build = (perf_counter() - t) * 1000
        estimated = sys.getsizeof(index) + sum(sys.getsizeof(k) + sys.getsizeof(v) for k, v in index.items())
        results, new = replay(index, n)
        assert results == gold
        print(
            json.dumps(
                dict(
                    path=f"{n}-gram",
                    build_ms=round(build, 2),
                    query_total_ms=round(sum(new), 2),
                    estimated_bytes=estimated,
                    **report(new),
                )
            ),
            flush=True,
        )


if __name__ == "__main__":
    gram_experiment()
    for n in (350, 1100):
        with tempfile.TemporaryDirectory() as tmp:
            print(json.dumps(run(Path(tmp), n)), flush=True)
