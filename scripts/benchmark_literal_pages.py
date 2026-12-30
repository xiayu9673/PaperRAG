"""Replay byte-paged R1 searches against an isolated, synthetic long original.

    python -m scripts.benchmark_literal_pages --out literal-pages.json

Timings include the registered in-process MCP handler and its JSON encoding,
not client transport or sync. Reads count bytes returned by Python from the
fixture only, not physical disk traffic, database or config reads. Repeated
pages can benefit from the OS page cache. No real libraries or models.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import tempfile
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from paper_rag import mcp_server
from paper_rag.research import literal
from paper_rag.research.catalog import Scope
from scripts.evaluate_v27_research import engine_for, local_mcp

PROJECT = "合成"
NEEDLE = "ZH-705"


def manuscript(count, spacing):
    """Place each mark by construction before indexing, independent of the matcher."""
    line = "值班人员核对当日台账，记录纸本页码。\r\n"
    filler = (line * (spacing // len(line) + 1))[:spacing]
    pieces, positions, offset = [], [], 0
    for n in range(count):
        lead = f"{n:04} 组。" + filler
        offset += len(lead)
        positions.append([offset, offset + len(NEEDLE)])
        pieces.extend((lead, NEEDLE))
        offset += len(NEEDLE)
    return "".join(pieces) + "。", positions


def replay(fn, connection, path, expected, normalized, budget):
    query = NEEDLE.lower() if normalized else NEEDLE
    options = dict(mode="literal", query=query, normalized=normalized, max_bytes=budget, doc_filter=path.name)
    if connection == "general":
        options["project"] = PROJECT
    original_open, ensure, matches = Path.open, Scope.ensure, literal._matches

    def tracked_open(target, *args, **kwargs):
        stream = original_open(target, *args, **kwargs)
        if target == path:
            stats["source_opens"] += 1
            read = stream.read

            def tracked_read(*a, **kw):
                data = read(*a, **kw)
                stats["source_bytes_read"] += len(data)
                return data

            stream.read = tracked_read
        return stream

    def checked(scope, *args, **kwargs):
        result = ensure(scope, *args, **kwargs)
        stats["scope_checks"] += 1
        return result

    def scanned(text, *args, **kwargs):
        stats["scans"] += 1
        stats["scanned_chars"] += len(text)
        yield from matches(text, *args, **kwargs)

    pages, actual, seen = [], [], set()
    cursor = None
    with patch.object(Path, "open", tracked_open), patch.object(Scope, "ensure", checked), \
            patch.object(literal, "_matches", scanned):
        while True:
            stats = dict(page=len(pages) + 1, source_opens=0, source_bytes_read=0,
                         scope_checks=0, scans=0, scanned_chars=0)
            start = time.perf_counter_ns()
            raw = fn(**options, cursor=cursor)
            stats["elapsed_ms"] = (time.perf_counter_ns() - start) / 1e6
            data = json.loads(raw)
            if data.get("mode") != "literal":
                raise RuntimeError(data)
            hits = data["hits"]
            stats.update(offset=data["offset"], hits=len(hits), returned_bytes=len(raw.encode()),
                         partial=data["partial"], more=bool(data["next_cursor"]))
            if (not stats["scope_checks"] or stats["returned_bytes"] > budget or data["partial"]
                    or data["offset"] != len(actual) or data["total"] != len(expected)
                    or not hits or any(h["text"] != NEEDLE or h["relative_path"] != path.name for h in hits)):
                raise RuntimeError(f"Invalid delivery on page {stats}")
            actual.extend([h["start"], h["end"]] for h in hits)
            pages.append(stats)
            cursor = data["next_cursor"]
            if not cursor:
                break
            if cursor in seen or len(pages) >= len(expected):
                raise RuntimeError("Cursor did not advance")
            seen.add(cursor)
    if actual != expected:
        raise RuntimeError("Missing, duplicate, out-of-order or shifted position")
    return dict(connection=connection, normalized=normalized, count=len(expected), positions=actual,
                source_bytes=path.stat().st_size, page_count=len(pages), pages=pages,
                first_ms=pages[0]["elapsed_ms"], last_ms=pages[-1]["elapsed_ms"],
                **{"total_" + k: sum(p[k] for p in pages)
                   for k in ("elapsed_ms", "scans", "source_bytes_read", "scope_checks")})


def run(spacing=1024, budget=8192, rounds=1):
    if spacing < 1 or rounds < 1 or not 1024 <= budget <= 60000:
        raise ValueError("Use positive spacing and rounds, max_bytes in [1024, 60000]")
    rows, fixtures = [], {}
    with tempfile.TemporaryDirectory() as folder, closing(engine_for(Path(folder), None)) as engine:
        root = (engine.config.primary_dir / PROJECT).resolve()
        root.mkdir()
        for count in (101, 205):
            text, positions = manuscript(count, spacing)
            payload = text.encode()
            (root / f"{count}.txt").write_bytes(payload)
            fixtures[count] = dict(chars=len(text), bytes=len(payload), sha256=hashlib.sha256(payload).hexdigest(),
                                   expected=positions)
        if engine.sync_primary().errors:
            raise RuntimeError("Could not index synthetic originals")
        with (
            local_mcp(engine),
            patch.dict(os.environ, PAPER_RAG_MCP_READ_ONLY="1"),
            patch.object(engine.embedder, "embed_query", side_effect=AssertionError),
            patch.object(engine.embedder, "embed_documents", side_effect=AssertionError),
            patch.object(engine.reranker, "score", side_effect=AssertionError),
            patch.object(engine, "search_primary", side_effect=AssertionError),
        ):
            for connection in ("general", "project"):
                server = mcp_server.create_server(PROJECT if connection == "project" else None)
                fn = next(t.fn for t in server._tool_manager.list_tools() if t.name == "search_primary")
                for count, fixture in fixtures.items():
                    for normalized in (False, True):
                        for trial in range(rounds):
                            result = replay(fn, connection, root / f"{count}.txt", fixture["expected"],
                                            normalized, budget)
                            rows.append(dict(trial=trial + 1, **result))
    return dict(notes=__doc__, python=platform.python_version(), platform=platform.system(),
                spacing=spacing, max_bytes=budget, rounds=rounds, fixtures=fixtures, results=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--spacing", type=int, default=1024)
    parser.add_argument("--max-bytes", type=int, default=8192)
    parser.add_argument("--rounds", type=int, default=1)
    args = parser.parse_args()
    report = run(args.spacing, args.max_bytes, args.rounds)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    for row in report["results"]:
        print({k: v for k, v in row.items() if k not in ("positions", "pages")})
