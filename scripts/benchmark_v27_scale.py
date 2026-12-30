"""Offline scale and repeat-query checks for the primary retrieval engine.

Run the same script in fresh processes against two development checkouts::

    python -B scripts/benchmark_v27_scale.py --root ../before --out before.json
    python -B scripts/benchmark_v27_scale.py --root . --out after.json
    python -B scripts/benchmark_v27_scale.py --compare before.json after.json

For 100 observations per cell, pass --groups 5 --rounds 20 --mcp-rounds 20.
Each group samples fixed IDs without replacement. For each query, search once,
repeat immediately and then change only the file filter. The engine takes one
query. Multi-query cases call registered MCP functions in-process, serially.
No transport, concurrency, confirmed editions, model inference or sync timing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import random
import re
import statistics
import sys
import tempfile
import time
from collections import Counter, defaultdict
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CONNECTIONS = ("engine", "general", "project")
CASES = ("id", "three", "keyword", "three_off", "exact")
ARMS = ("new", "repeat", "filtered")
SEED = 2700
NOTES = (
    "Two equal projects with identical IDs/paths but distinct texts and revisions. "
    "One short original per file, SQL bulk load, deterministic hash128 and token overlap doubles. "
    "Index warmed once per size. Vector query and score caches cleared per group/connection/case. "
    "In-process serial handlers. CPU is process time, peak MiB includes build and prior sizes. "
    "Stage timings overlap. Engine chars count content only. P95 uses nearest rank."
)


def peak_mib():
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD),
                        ("peak", ctypes.c_size_t), ("rest", ctypes.c_size_t * 7)]

        process = ctypes.windll.kernel32.GetCurrentProcess
        process.restype = wintypes.HANDLE
        read = ctypes.windll.psapi.GetProcessMemoryInfo
        read.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        if not read(process(), ctypes.byref(counters), counters.cb):
            raise ctypes.WinError()
        return round(counters.peak / 2**20, 2)
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(peak / (2**20 if sys.platform == "darwin" else 1024), 2)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def elapsed(start):
    return (time.perf_counter_ns() - start) / 1e6


def code(i):
    return f"JH-{35000 + i}B"


def filename(i):
    return f"record-{i:05d}.txt"


def body(i, project):
    return f"第{i}组工程决算，实际支出{40 + i % 19 + project * 50}万元。凭证 {code(i)}。样本{project}。"


def build(engine, n, bench):
    """Populate only a new temporary store. Use production FTS tokens and file stamps."""
    store = engine.primary_store
    store.ensure_embedding_model(engine.embedder.model_name, 128)
    fixture = hashlib.sha256()
    with store._conn as db:
        db.execute("BEGIN")
        for j, project in enumerate(bench.PROJECTS):
            folder = (engine.config.primary_dir / project).resolve()
            folder.mkdir()
            for i in range(n // 2):
                path = folder / filename(i)
                text = body(i, j)
                data = text.encode()
                fixture.update(data)
                path.write_bytes(data)
                info = path.stat()
                ident = j * (n // 2) + i + 1
                title = f"决算第{i}号"
                db.execute(
                    """INSERT INTO documents(doc_id,source_path,relative_path,file_hash,file_mtime,
                       source_stamp,title,project,chunk_count,indexed_at) VALUES(?,?,?,?,?,?,?,?,1,?)""",
                    (ident, str(path), path.name, digest(data), info.st_mtime,
                     bench.indexer.source_stamp(info), title, project, "2026-12-29"),
                )
                db.execute(
                    """INSERT INTO chunks(chunk_id,doc_id,chunk_index,content,location,line_start,line_end,embedding)
                       VALUES(?,?,0,?,'L1-L1',1,1,?)""",
                    (ident, ident, text, engine.embedder.embed_query(text).tobytes()),
                )
                db.execute("INSERT INTO chunks_fts(rowid,tokenized_content) VALUES(?,?)",
                           (ident, bench.store.tokenize_for_fts(f"{title}  {text}")))
    store._local_epoch += 1
    if store.incomplete_documents():
        raise RuntimeError("Incomplete synthetic index")
    return fixture.hexdigest()


def workload(n, *, groups, connections, cases, rounds, mcp_rounds):
    for group in range(groups):
        for connection in connections:
            count = rounds if connection == "engine" else mcp_rounds
            sample = random.Random(SEED + group).sample(range(n // 2), count)
            for case in cases:
                if connection == "engine" and case.startswith("three"):
                    continue
                for trial, i in enumerate(sample):
                    for arm in ARMS:
                        yield group, connection, case, trial, i, arm


def options(project, i, connection, case, arm):
    query = code(i)
    opts = dict(
        project=project, top_k=6, query=query, rerank=case in ("id", "three"),
        mode="keyword" if case in ("keyword", "exact") else "hybrid",
        doc_filter=filename(i) if arm == "filtered" else None,
        exact_phrase=query if case == "exact" else None,
    )
    if connection != "engine":
        queries = [f"{query} 工程决算", f"{query} 实际支出"] if case.startswith("three") else []
        opts.update(group_by_source=True, queries=queries)
    return opts


class Trace:
    """Capture ordered hits before MCP filtering, independently for each question."""

    def __init__(self, stack, engine):
        self.search = engine.search_primary
        stack.enter_context(patch.object(engine, "search_primary", self.measured))
        for name in ("_identifier_chunks", "_build_doc_filter_sql", "_read_hits"):
            store = engine.primary_store
            if hasattr(store, name):
                stack.enter_context(patch.object(store, name, self.timed(name, getattr(store, name))))

    def timed(self, name, method):
        def call(*args, **kwargs):
            start = time.perf_counter_ns()
            result = method(*args, **kwargs)
            self.stats[name + "_ms"] += elapsed(start)
            self.stats[name + "_calls"] += 1
            return result
        return call

    def measured(self, *args, **kwargs):
        stats = kwargs.setdefault("timing_out", {})
        start = time.perf_counter_ns()
        hits = self.search(*args, **kwargs)
        self.stats["engine_ms"] += elapsed(start)
        self.stats["engine_calls"] += 1
        for field in ("embed_ms", "recall_ms", "rerank_ms", "rerank_candidates", "cached_scores"):
            self.stats[field] += stats.get(field, 0)
        self.batches.append([(h.relative_path, h.chunk_index, h.source_revision) for h in hits])
        for hit in hits:
            self.stats["bad_scope"] += int(
                hit.project != self.project or "样本1" in hit.content
                or (self.filtered is not None and hit.relative_path != self.filtered)
            )
        return hits

    def call(self, tool, opts):
        self.stats, self.batches = Counter(), []
        self.project, self.filtered = opts["project"], opts["doc_filter"]
        cpu = time.process_time_ns()
        start = time.perf_counter_ns()
        answer = tool(**opts)
        self.stats["elapsed_ms"] = elapsed(start)
        self.stats["cpu_ms"] = (time.process_time_ns() - cpu) / 1e6
        self.stats["outside_engine_ms"] = self.stats["elapsed_ms"] - self.stats["engine_ms"]
        return answer


def displayed(answer, connection, project):
    """Return visible paths, text and scope status. Ignore ephemeral catalog revision salts."""
    if connection == "engine":
        return [(h.relative_path, h.content) for h in answer], True
    if connection == "general":
        paths = re.findall(r"^### \[\d+\] .*?\(`([^`]+)`\)$", answer, re.M)
        texts = re.findall(r"^```text\n([^\n]+)\n```$", answer, re.M)
        ok = len(paths) == len(texts) and answer.count(f"项目={project} |") == len(paths)
        return list(zip(paths, texts)), ok
    payload = json.loads(answer)
    hits = payload.get("hits", [])
    ok = (
        payload.get("project") == project and not payload.get("failed") and not payload.get("error")
        and not payload.get("skipped") and not payload.get("partial")
        and all(h["edition"] == "original" and h["chunk_index"] == 0 for h in hits)
    )
    return [(h["relative_path"], h["text"]) for h in hits], ok


def observe(trace, tool, project, item, reference):
    group, connection, case, trial, i, arm = item
    opts = options(project, i, connection, case, arm)
    answer = trace.call(tool, opts)
    metrics = trace.stats
    visible, ok = displayed(answer, connection, project)
    metrics["chars"] = sum(len(h.content) for h in answer) if connection == "engine" else len(answer)
    target = filename(i), body(i, 0)
    wanted = filename(i), 0, digest(target[1].encode())
    first = all(batch and batch[0] == wanted for batch in trace.batches)
    signature = digest(json.dumps(trace.batches).encode())
    shown = digest(json.dumps(visible).encode())
    errors = []
    if not first or not visible or visible[0] != target:
        errors.append("target")
    if not ok or metrics["bad_scope"] or any("样本1" in text for _, text in visible):
        errors.append("scope")
    if arm == "filtered" and visible != [target]:
        errors.append("filter")
    if metrics["engine_calls"] != 1 + len(opts.get("queries", [])):
        errors.append("calls")
    if arm == "repeat" and (signature, shown) != reference:
        errors.append("repeat_order")
    return dict(
        group=group, connection=connection, case=case, arm=arm, trial=trial, code=code(i),
        signature=signature, visible_signature=shown, failed=bool(errors), errors=errors,
        peak_mib=peak_mib(), **{k: round(v, 5) for k, v in metrics.items()},
    )


def distribution(values):
    ordered = sorted(values)
    return dict(n=len(ordered), p50=round(statistics.median(ordered), 4),
                p95=round(ordered[math.ceil(.95 * len(ordered)) - 1], 4))


def summarize(rows):
    """Compute cells from raw observations, including the original scale-probe format."""
    groups = defaultdict(list)
    for row in rows:
        groups[row["connection"], row["case"], row["arm"]].append(row)
    cells = []
    for (connection, case, arm), items in groups.items():
        metrics = {
            key: distribution([row.get(key, 0) for row in items])
            for key in sorted(set().union(*items))
            if key.endswith(("_ms", "_calls", "_mib")) or key in ("chars", "rerank_candidates", "cached_scores")
        }
        cells.append(dict(connection=connection, case=case, arm=arm, metrics=metrics,
                          failed=sum(row["failed"] for row in items)))
    return cells


def probe(n, engine, bench, settings):
    start = time.perf_counter_ns()
    fixture = build(engine, n, bench)
    built = elapsed(start)
    start = time.perf_counter_ns()
    project = bench.PROJECTS[0]
    engine.search_primary("预热", project=project, top_k=6, rerank=True)
    warmup = elapsed(start)
    rows = []
    reference = None
    with bench.local_mcp(engine), ExitStack() as stack:
        trace = Trace(stack, engine)
        tools = {"engine": engine.search_primary}
        for connection in settings["connections"]:
            if connection != "engine":
                server = bench.mcp_server.create_server(project if connection == "project" else None)
                tools[connection] = next(
                    t.fn for t in server._tool_manager.list_tools() if t.name == "search_primary"
                )
        for item in workload(n, **settings):
            group, connection, case, trial, _, arm = item
            if trial == 0 and arm == "new":
                engine._vectors.clear()
                engine._scores.clear()
                print(n, group, connection, case, flush=True)
            row = observe(trace, tools[connection], project, item, reference)
            if arm == "new":
                reference = row["signature"], row["visible_signature"]
            rows.append(row)
    return dict(documents=n, design_sha256=fixture, build_ms=built, warmup_ms=warmup,
                peak_mib=peak_mib(), rows=rows, cells=summarize(rows), failed=sum(r["failed"] for r in rows))


def run(*, root=ROOT, sizes=(100, 1000, 10000), groups=1, rounds=20, mcp_rounds=5,
        connections=CONNECTIONS, cases=CASES[:3]):
    for choices, allowed in ((connections, CONNECTIONS), (cases, CASES)):
        if not choices or len(set(choices)) != len(choices) or not set(choices) <= set(allowed):
            raise ValueError("Select distinct connections and cases")
    counts = [rounds if c == "engine" else mcp_rounds for c in connections]
    if groups < 1 or min(counts) < 1 or not sizes or len(set(sizes)) != len(sizes) or any(
        n % 2 or not 2 * max(counts) <= n <= 10000 for n in sizes
    ):
        raise ValueError("Use distinct even sizes up to 10000 and positive group/round counts fitting each half")
    if set(connections) == {"engine"} and all(c.startswith("three") for c in cases):
        raise ValueError("Multi-query cases require an MCP connection")
    settings = dict(groups=groups, connections=list(connections), cases=list(cases),
                    rounds=rounds, mcp_rounds=mcp_rounds)
    with patch.dict(os.environ):
        for name in list(os.environ):
            if name.startswith("PAPER_RAG_"):
                del os.environ[name]
        os.environ.update(HF_HUB_OFFLINE="1", PAPER_RAG_MCP_READ_ONLY="1", OPENBLAS_NUM_THREADS="1",
                          VECLIB_MAXIMUM_THREADS="1", OMP_NUM_THREADS="1")
        from paper_rag import review_index
        from scripts import evaluate_v27_research as bench
        from tests import test_rag_pipeline

        modules = (bench.indexer, bench.store, bench.ranking, bench.mcp_server, bench.research_tools,
                   bench.reading, bench.catalog, review_index, bench, test_rag_pipeline)
        paths = [Path(m.__file__).resolve() for m in modules]
        root = root.resolve()
        if any(not path.is_relative_to(root) for path in paths):
            raise RuntimeError("Unexpected benchmark import location")
        report = dict(
            sha256={path.relative_to(root).as_posix(): digest(path.read_bytes()) for path in paths},
            script=digest(Path(__file__).read_bytes()), params=dict(sizes=list(sizes), **settings),
            python=platform.python_version(), platform=platform.system(), results=[], notes=NOTES,
        )
        for size in sizes:
            with tempfile.TemporaryDirectory(prefix="synthetic-scale-") as folder, closing(
                bench.engine_for(Path(folder).resolve(), None)
            ) as engine:
                report["results"].append(probe(size, engine, bench, settings))
    return report


def compare(before, after):
    """Require matched inputs and ordered hits before interpreting timing differences."""
    keys = ("sizes", "groups", "rounds", "mcp_rounds", "connections", "cases")
    if before["script"] != after["script"] or any(before["params"][k] != after["params"][k] for k in keys):
        raise ValueError("Benchmark scripts or cases differ")
    if (before["platform"], before["python"]) != (after["platform"], after["python"]):
        raise ValueError("Platform or Python differs")
    sizes = before["params"]["sizes"]
    settings = {key: before["params"][key] for key in keys if key != "sizes"}
    changes = []
    for size, old, new in zip(sizes, before["results"], after["results"], strict=True):
        if old["design_sha256"] != new["design_sha256"] or not size == old["documents"] == new["documents"]:
            raise ValueError("Synthetic fixtures differ")
        for plan, a, b in zip(workload(size, **settings), old["rows"], new["rows"], strict=True):
            group, connection, case, trial, i, arm = plan
            expected = (group, connection, case, trial, code(i), arm)
            for row in (a, b):
                actual = tuple(row[k] for k in ("group", "connection", "case", "trial", "code", "arm"))
                if actual != expected:
                    raise ValueError("Unexpected query order or missing observation")
            if (a["failed"] or b["failed"] or a["signature"] != b["signature"]
                    or a.get("visible_signature") != b.get("visible_signature")):
                raise ValueError(f"Failed or changed ranking for {a['connection']} {a['case']} {a['code']}")
        for a, b in zip(summarize(old["rows"]), summarize(new["rows"]), strict=True):
            left, right = a["metrics"]["elapsed_ms"], b["metrics"]["elapsed_ms"]
            changes.append(dict(documents=old["documents"], connection=a["connection"], case=a["case"],
                                arm=a["arm"], before=left, after=right,
                                delta_p95_pct=round(100 * (right["p95"] / left["p95"] - 1), 2)))
    if not changes:
        raise ValueError("No comparable observations")
    return changes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--sizes", type=int, nargs="+", default=[100, 1000, 10000])
    parser.add_argument("--groups", type=int, default=1)
    parser.add_argument("--rounds", type=int, default=20)
    parser.add_argument("--mcp-rounds", type=int, default=5)
    parser.add_argument("--connections", nargs="+", choices=CONNECTIONS, default=CONNECTIONS)
    parser.add_argument("--cases", nargs="+", choices=CASES, default=CASES[:3])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--out", "--output", type=Path)
    action.add_argument("--compare", nargs=2, type=Path, metavar=("BEFORE", "AFTER"))
    opts = vars(parser.parse_args())
    paths = opts.pop("compare")
    if paths:
        changes = compare(*(json.loads(path.read_text(encoding="utf-8")) for path in paths))
        print(json.dumps(changes, indent=2))
        return 0
    out = opts.pop("out")
    if out.suffix.lower() != ".json" or out.exists():
        parser.error("Provide a new JSON output path")
    root = opts["root"].resolve()
    sys.path[:0] = [str(root / "src"), str(root)]
    report = run(**opts)
    with out.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=1)
        stream.write("\n")
    failures = sum(result["failed"] for result in report["results"])
    print(sum(len(result["rows"]) for result in report["results"]), "calls,", failures, "failures")
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
