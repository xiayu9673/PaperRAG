"""R1 position audit. Expected offsets come from source fixtures, never a search result."""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import re
import tempfile
import time
from unittest.mock import patch

from scripts.evaluate_v27_research import dataset, engine_for, PROJECTS
from paper_rag.review_core import ReviewCore
from paper_rag.review_index import ReviewIndex
from paper_rag.research.catalog import Scope
from paper_rag.research.literal import search


def cases():
    groups, questions = dataset()
    original = {
        p: {
            row.path: row.text for (i, name), items in groups.items() if p == name for row in items.values()
        }
        for p in PROJECTS
    }
    # A separate pair of fixed transcripts and an edited anthology, plus an
    # identical copy, line wrap, near identifier and an overlapping substring.
    extra = {
        "a.txt": "班次记录。第一组参加了。参加名单与参加次数。\n轮值计划。",
        "b.txt": "乙组答复。第二组没有参加。\n第二组没有参加。",
        "c.txt": "汇编转录。第一组参加了。",
        "d.txt": "汇编转录。第一组参加了。",
        "e.txt": "清单。南南南南\nAA-901，下一页\n待 核。编号 AA-9010。",
        "f.txt": "原文\n" + "春" * 195 + "山岭的轮班始于过桥后第三周" + "秋" * 199 + "。\n样本止。",
    }
    trials = []
    for i, q in enumerate(questions):
        if q.template not in ("identifier", "missing_exact", "shared_code", "counterexample"):
            continue
        project = PROJECTS[i % 2]
        docs = groups[q.family, project]
        term = (
            q.query.split()[0]
            if q.template == "shared_code"
            else docs["counter"].text.split("：", 1)[1].split("。", 1)[0]
            if q.template == "counterexample"
            else q.query
        )
        trials.append((project, q.template, term))
    for phrase in (
        "参加",
        "没有参加",
        "第一组参加了",
        "南南",
        "AA-901",
        "A-901，下一页\n待 核",
        "山岭的轮班始于过桥后第三周",
        "从未发生的整句",
    ):
        trials.append(("特例", "occurrence", phrase))
    original["特例"] = extra
    return original, trials


def gold(original, trials):
    return [
        [
            (name, x.start(), x.start() + len(needle))
            for name, text in original[project].items()
            for x in re.finditer(r"(?=" + re.escape(needle) + ")", text)
        ]
        for project, _, needle in trials
    ]


def audit():
    original, trials = cases()
    expected = gold(original, trials)
    assert [len(e) for e in expected[-8:]] == [7, 2, 3, 3, 2, 1, 1, 0]
    rows = []
    with tempfile.TemporaryDirectory() as folder, closing(engine_for(Path(folder), None)) as engine:
        for project, docs in original.items():
            root = engine.config.primary_dir / project
            root.mkdir(exist_ok=True)
            for name, text in docs.items():
                (root / name).write_bytes(text.encode("utf8"))
        assert not engine.sync_primary().errors
        core = ReviewCore(engine)
        with (
            closing(ReviewIndex(engine, core)) as idx,
            patch.object(engine.embedder, "embed_query", side_effect=AssertionError),
            patch.object(engine.reranker, "score", side_effect=AssertionError),
        ):
            scopes = {name: Scope(engine, core, idx, name) for name in original}
            for (project, kind, q), reference in zip(trials, expected, strict=True):
                results = []
                start = time.perf_counter()
                seen = set()
                cursor = None
                while True:
                    result = search(
                        scopes[project].catalog("primary"),
                        q,
                        edition="original",
                        max_bytes=1450 if project == "特例" else 8192,
                        cursor=cursor,
                    )
                    if not results:
                        first = time.perf_counter() - start
                    for hit in result["hits"]:
                        name, lo, hi = hit["relative_path"], hit["start"], hit["end"]
                        assert original[project][name][lo:hi] == q == hit["text"]
                        results.append((name, lo, hi))
                    cursor = result.get("next_cursor")
                    if not cursor:
                        break
                    assert cursor not in seen
                    seen.add(cursor)
                rows.append(
                    dict(
                        kind=kind,
                        term=q,
                        project=project,
                        gold=reference,
                        actual=results,
                        first_page_ms=first * 1000,
                        total_ms=(time.perf_counter() - start) * 1000,
                        pages=len(seen) + 1,
                        missing=len(set(reference) - set(results)),
                        extra=len(set(results) - set(reference)),
                        repeated=len(results) - len(set(results)),
                        bad_count=result["total"] != len(reference),
                        files=result["files"],
                        sources=result["sources"],
                        partial=result["partial"],
                    )
                )
    return dict(
        queries=len(rows),
        positions=sum(len(r["gold"]) for r in rows),
        templates=dict(Counter(r["kind"] for r in rows)),
        rows=rows,
        failures=sum(
            bool(
                r["missing"]
                or r["extra"]
                or r["repeated"]
                or r["bad_count"]
                or r["files"] != len({k for k, _, _ in r["gold"]})
                or r["partial"]
            )
            for r in rows
        ),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--out", required=True, type=Path)
    report = audit()
    p.parse_args().out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print({k: v for k, v in report.items() if k != "rows"})
