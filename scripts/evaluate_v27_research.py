"""Offline v2.7 research baseline. Run from a development checkout.

    python -m scripts.evaluate_v27_research --output synthetic.json
    python -m scripts.evaluate_v27_research --families 10 --limit 20 \
        --cache knowledge_base/.cache --output offline-models.json

    python -m scripts.evaluate_v27_research --matrix --families 16 --output matrix.json

Use PYTHONPATH=/path/to/baseline/src and --expect-src /path/to/baseline/src
for a second checkout. Only the explicit model cache is shared. All sources,
configuration, and indexes live in a new temporary directory per run.

Default timings are for search_primary on the engine. --matrix instead calls
registered read-only MCP functions in-process. Neither exercises transport,
client permissions, network, model-generated answers, or human decisions.
Template variants are regression cases, not independent human judgements.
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
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from dataclasses import asdict, dataclass
from itertools import product
from pathlib import Path
from unittest.mock import patch

from paper_rag import __version__, indexer, mcp_server, ranking, store
from paper_rag.config import load_config
from paper_rag.model_cache import default_cache_status
from paper_rag.research import catalog, reading, tools as research_tools
from paper_rag.review_core import ReviewCore
from paper_rag.review_index import ReviewIndex

PROJECTS = ("样本甲", "样本乙")
ARMS = ("new", "repeat", "changed_project")
CODES = (
    "JH-{}B", "W_{}", "R2026-{}", "〔2025〕{}号", "GL{}", "p-{}", "QU{}a",
    "BG_{}X", "K-{}-1", "AC{}YZ", "DW{}-99", "ZX_{}_22",
)
SEED = 2700


@dataclass(frozen=True)
class Question:
    family: int
    template: str
    query: str
    targets: tuple[str, ...]
    exact: str | None = None

    @property
    def split(self):
        # All derivatives, both projects and every wording stay together.
        return ("dev", "dev", "dev", "validation", "holdout")[self.family % 5]


@dataclass(frozen=True)
class Source:
    path: str
    text: str
    line: int

    @property
    def quote(self):
        return self.text.splitlines()[self.line - 1]

    @property
    def revision(self):
        return hashlib.sha256(self.text.encode()).hexdigest()


def fixture(i, project):
    """Five same-name files in each project, with distinct facts and revisions."""
    place = "青杉柳桐杏枫竹梅"[i // 8] + "湾桥岭溪山泉港坝"[i % 8] + "村"
    topic = ("灌渠", "泵站", "河堤", "机井", "蓄水池")[i % 5]
    code = CODES[i % len(CODES)].format(1300 + i)
    shared = f"FT-{2500 + i}"
    delta = PROJECTS.index(project) * 10
    route = "西" if delta else "东"
    month = 9 if delta else 6
    name = place + topic
    archive = [
        f"第{n}次例会归档记录，收齐签到表后，交值班员登记。"
        for n in range(1, 38)
    ]
    archive += [f"{name}移交补记：{route}段闸门改由第{i + delta + 1}组保管。"]
    texts = {
        "budget": f"{name}工程预算批复，计划投资{70 + i + delta}万元。",
        "final": f"{name}竣工决算。实际支出{42 + i + delta}万元。凭证 {code}。",
        "support": f"受访者甲：{name}轮值试行是在{month}月，{route}段第一组参加了。记录 {shared}。",
        "counter": f"受访者乙：{name}轮值试行时，{route}段第二组没有参加。记录 {shared}。",
        "archive": "\n\n".join(archive),
    }
    sources = {
        key: Source(f"{i:02d}-{n}.txt", text, len(text.splitlines()))
        for n, (key, text) in enumerate(texts.items())
    }
    missing = f"{place}冬季复验合格证"
    cases = [
        Question(i, "identifier", code, ("final",)),
        Question(i, "identifier_topic", f"{code} 工程决算凭证", ("final",)),
        Question(i, "budget", f"{name}原计划投资多少？", ("budget",)),
        Question(i, "expense", f"{name}实际支出是多少？", ("final",)),
        Question(i, "trial", f"{name}轮值从几月开始试行？", ("support",)),
        Question(i, "negation", f"{name}哪个组没有参加轮值？", ("counter",)),
        Question(i, "counterexample", f"{name}轮值试行各组是否都参加了？", ("support", "counter")),
        Question(i, "archive", f"{name}移交后谁保管闸门？", ("archive",)),
        Question(i, "shared_code", f"{shared} 第二组没有参加轮值", ("counter",)),
        Question(i, "missing_exact", missing, (), exact=missing),
    ]
    return sources, cases


def dataset(families=32, limit=None):
    if not 1 <= families <= 64:
        raise ValueError("families must be between 1 and 64")
    sources, families_of_cases = {}, []
    for i in range(families):
        for project in PROJECTS:
            sources[i, project], questions = fixture(i, project)
        families_of_cases.append(questions)
    if limit is not None and not 1 <= limit <= families * len(families_of_cases[0]):
        raise ValueError("limit must be within the generated question count")
    # Each successive block samples every template before repeating a template.
    rng = random.Random(SEED)
    groups = [list(group) for group in zip(*families_of_cases, strict=True)]
    for group in groups:
        rng.shuffle(group)
    ordered = []
    for block in zip(*groups, strict=True):
        ordered.extend(rng.sample(block, len(block)))
    return sources, ordered[:limit]


def engine_for(root, cache):
    config = root / "config.toml"
    config.write_text(
        "[parsing]\nauto_local_ocr_enabled = false\n"
        "[chunking.primary]\nchunk_size = 200\nchunk_overlap = 40\n", encoding="utf8"
    )
    cfg = load_config(config)
    if cache is None:
        from tests.test_rag_pipeline import DeterministicTestEmbedder, DeterministicTestReranker

        return indexer.DualKnowledgeEngine(cfg, DeterministicTestEmbedder(), DeterministicTestReranker())
    if not all(default_cache_status(cache).values()):
        raise ValueError("Complete local Qwen and BGE model files are required. No downloads.")
    from huggingface_hub import constants
    from paper_rag.embedder import LocalEmbedder
    from paper_rag.reranker import LocalReranker

    if not constants.HF_HUB_OFFLINE:
        raise RuntimeError("Run in a fresh process with HF_HUB_OFFLINE=1")
    return indexer.DualKnowledgeEngine(
        cfg,
        LocalEmbedder(cache_dir=cache, idle_unload_seconds=0),
        LocalReranker(cache_dir=cache, idle_unload_seconds=0),
    )


@contextmanager
def local_mcp(engine):
    core = ReviewCore(engine)
    with (
        closing(ReviewIndex(engine, core)) as idx,
        patch.object(mcp_server, "_engine", engine),
        patch.object(mcp_server, "_review_bundle", (engine, core, idx)),
        patch.dict(os.environ, PAPER_RAG_CONFIG=str(engine.config.config_path)),
    ):
        os.environ.pop("PAPER_RAG_LOCKED_PROJECT", None)
        yield


def capabilities(engine):
    """No real-client or task-specific permission can be inferred from this probe."""
    modes = {}
    with local_mcp(engine):
        for locked in (False, True):
            for readonly in (True, False):
                os.environ["PAPER_RAG_MCP_READ_ONLY"] = str(int(readonly))
                server = mcp_server.create_server(PROJECTS[0] if locked else None)
                tools = {t.name: t.fn for t in server._tool_manager.list_tools()}
                args = {} if locked else {"project": PROJECTS[0]}
                brief = json.loads(tools["get_research_brief"](**args))
                key = ("project" if locked else "general") + ("_ro" if readonly else "_rw")
                modes[key] = dict(
                    registered=sorted(tools),
                    can_submit=brief["can_submit"],
                    message=brief.get("message", ""),
                    unavailable_hints=[
                        tool for tool in ("save_research_entry", "add_kb_gap", "update_kb_gap", "sync_knowledge_base")
                        if tool not in tools and tool in (brief.get("message", "") + server.instructions)
                    ],
                )
    return modes


def source_rank(source, hits):
    """Check the indexed original and line range, not just a filename or number."""
    for rank, h in enumerate(hits, 1):
        if h.relative_path != source.path or h.source_revision != source.revision:
            continue
        line = re.search(r"\bL(\d+)(?:-L(\d+))?\b", h.location)
        if (line and int(line[1]) <= source.line <= int(line[2] or line[1])
                and source.quote in h.content and not h.review_version):
            return rank
    return None


def measure(engine, questions, sources):
    """Instrument the original calls. No re-query to reconstruct the candidate list."""
    db = engine.primary_store
    search = db.search
    identify = db._identifier_chunks
    rows = []
    revisions = {(project, doc.path): doc.revision for (_, project), docs in sources.items() for doc in docs.values()}

    def traced_search(*args, **kwargs):
        hits = search(*args, **kwargs)
        candidates.extend(hits)
        candidates.extend(kwargs.get("reserve") or [])
        return hits

    def traced_identify(*args, **kwargs):
        nonlocal identifier_ns, checks
        started = time.perf_counter_ns()
        result = identify(*args, **kwargs)
        identifier_ns += time.perf_counter_ns() - started
        checks += 1
        return result

    with patch.object(db, "search", traced_search), patch.object(db, "_identifier_chunks", traced_identify):
        for index, case in enumerate(questions):
            for arm in ARMS:
                project = PROJECTS[(index + int(arm == "changed_project")) % 2]
                docs = sources[case.family, project]
                timing, candidates = {}, []
                checks = identifier_ns = 0
                cpu = time.process_time_ns()
                started = time.perf_counter_ns()
                hits = engine.search_primary(
                    case.query, project=project, top_k=5, mode="hybrid", rerank=True,
                    timing_out=timing, exact_phrase=case.exact,
                )
                elapsed = time.perf_counter_ns() - started
                cpu_ns = time.process_time_ns() - cpu
                eligible = [h for h in candidates if h.project == project]
                scored = [h for h in eligible if h.rerank_score is not None]
                valid_hits = [h for h in hits if h.project == project]
                stages = {}
                for key in case.targets:
                    source = docs[key]
                    rank = source_rank(source, hits) if len(valid_hits) == len(hits) else None
                    stages[key] = dict(
                        path=source.path, line=source.line, quote=source.quote, revision=source.revision,
                        rank=rank, recalled=bool(source_rank(source, eligible)), scored=bool(source_rank(source, scored)),
                    )
                returned = [(h.relative_path, h.location, h.source_revision, h.chunk_index) for h in hits]
                rows.append(dict(
                    family=case.family, split=case.split, template=case.template, query=case.query,
                    arm=arm, project=project, gold=stages, returned=returned,
                    foreign_hits=len(hits) - len(valid_hits),
                    wrong_revision=sum(
                        h.source_revision != revisions.get((project, h.relative_path)) or bool(h.review_version)
                        for h in hits
                    ),
                    budget_first=bool(case.template == "expense" and hits and hits[0].relative_path == docs["budget"].path),
                    foreign_candidates=sum(h.project != project for h in candidates),
                    unique_flags=sum(bool(h.identifier_match) for h in hits),
                    chars=sum(len(h.content) for h in hits),
                    elapsed_ms=round(elapsed / 1e6, 4), cpu_ms=round(cpu_ns / 1e6, 4),
                    identifier_ms=round(identifier_ns / 1e6, 4), identifier_checks=checks,
                    **timing,
                ))
    return rows


def distribution(values):
    ordered = sorted(values)
    return dict(n=len(values), median=round(statistics.median(ordered), 4),
                p95=ordered[math.ceil(.95 * len(ordered)) - 1])


def summarize(rows):
    def count(summary_rows):
        answerable = [r for r in summary_rows if r["gold"]]
        ranks = [[g["rank"] for g in r["gold"].values()] for r in answerable]
        missing = [r for r in summary_rows if not r["gold"]]
        return dict(
            n=len(summary_rows), answerable=len(answerable),
            hit1=sum(1 in result for result in ranks), hit5=sum(any(result) for result in ranks),
            complete5=sum(all(result) for result in ranks),
            missing_exact=len(missing), unexpected_nonempty=sum(bool(r["returned"]) for r in missing),
            foreign_hits=sum(r["foreign_hits"] for r in summary_rows),
            wrong_revision=sum(r["wrong_revision"] for r in summary_rows),
            budget_first_for_expense=sum(r["budget_first"] for r in summary_rows),
            foreign_candidates=sum(r["foreign_candidates"] for r in summary_rows),
            shared_flagged_unique=sum(r["template"] == "shared_code" and r["unique_flags"] > 0 for r in summary_rows),
            lost_targets=dict(Counter(
                "not_recalled" if not g["recalled"] else "not_scored" if not g["scored"] else "outside5"
                for r in answerable for g in r["gold"].values() if g["rank"] is None
            )),
        )

    report = {}
    for arm in ARMS:
        subset = [r for r in rows if r["arm"] == arm]
        report[arm] = dict(
            quality=count(subset),
            templates={name: count([r for r in subset if r["template"] == name])
                       for name in sorted({r["template"] for r in subset})},
            metrics={key: distribution([r.get(key, 0) for r in subset]) for key in (
                "elapsed_ms", "cpu_ms", "embed_ms", "recall_ms", "rerank_ms", "rerank_candidates",
                "cached_scores", "chars",
            )},
        )
        checked = [r["identifier_ms"] for r in subset if r["identifier_checks"]]
        report[arm]["identifier_ms_when_checked"] = distribution(checked) if checked else None
    report["repeat_differences"] = sum(
        first["returned"] != second["returned"] for first, second in zip(rows[::3], rows[1::3], strict=True)
    )
    return report


def query_matrix(engine, sources, questions, workers, rounds):
    """Same engine and same read-only connection for the serial and concurrent batches.

    Cold clears only process-local query vectors and reranker scores before the
    batch. The model, OS and index stay warm. Engine sub-stages are inclusive,
    not additive with engine_ms. No assumptions about host queuing or transport.
    """
    project = PROJECTS[0]
    lookup = {(q.family, q.template): q.query for q in questions}
    templates = ("identifier_topic", "expense", "identifier")
    search = engine.search_primary
    trace = threading.local()
    rows, cells = [], []

    def timed_search(*args, **kwargs):
        stats = kwargs.setdefault("timing_out", {})
        started = time.perf_counter_ns()
        hits = search(*args, **kwargs)
        values = trace.values
        values["engine_ms"] += (time.perf_counter_ns() - started) / 1e6
        values["engine_calls"] += 1
        for key in ("embed_ms", "recall_ms", "rerank_ms", "candidates", "rerank_candidates", "cached_scores"):
            values[key] += stats.get(key, 0)
        values["outside_scope"] += sum(
            h.project != project or (trace.filename is not None and h.relative_path != trace.filename)
            for h in hits
        )
        return hits

    def timed_stage(owner, name, stage):
        original = getattr(owner, name)

        def traced(*args, **kwargs):
            started = time.perf_counter_ns()
            result = original(*args, **kwargs)
            trace.values[stage + "_ms"] += (time.perf_counter_ns() - started) / 1e6
            trace.values[stage + "_calls"] += 1
            return result

        return patch.object(owner, name, traced)

    def request(family):
        doc = sources[family, project]["final"]
        queries = [lookup[family, key] for key in templates[:width]]
        trace.filename = doc.path if filtered else None
        trace.values = values = Counter()
        if barrier:
            barrier.wait()
        started = time.perf_counter_ns()
        result = tool(
            query=queries[0], queries=queries[1:], project=project, doc_filter=trace.filename,
            mode="hybrid", edition="auto", top_k=5, rerank=rerank,
        )
        values["elapsed_ms"] = (time.perf_counter_ns() - started) / 1e6
        values["outside_engine_ms"] = values["elapsed_ms"] - values["engine_ms"]
        values["chars"] = len(result)
        failed = (doc.path not in result or doc.quote not in result or values["outside_scope"] > 0
                  or values["engine_calls"] != width)
        if connection == "project":
            payload = json.loads(result)
            failed |= bool(payload.get("failed") or payload.get("error") or payload.get("project") != project)
        return dict(family=family, failed=failed, **{
            k: round(v, 4) if isinstance(v, float) else v for k, v in values.items()
        })

    dimensions = list(product(("general", "project"), (1, 2, 3), (False, True), (False, True), (False, True)))
    random.Random(SEED).shuffle(dimensions)
    with local_mcp(engine), ExitStack() as stack, ThreadPoolExecutor(max_workers=workers) as pool:
        os.environ["PAPER_RAG_MCP_READ_ONLY"] = "1"
        servers = {"general": mcp_server.create_server(), "project": mcp_server.create_server(project)}
        stack.enter_context(patch.object(engine, "search_primary", timed_search))
        for owner, name, stage in (
            (catalog.Scope, "ensure", "scope"),
            (catalog.Catalog, "search_names", "catalog"),
            (catalog.Catalog, "prepare_original", "prepare"),
            (catalog.Catalog, "inspect", "inspect"),
            (catalog.Catalog, "validate", "validate"),
            (mcp_server, "_format_hits", "format"),
            (reading, "page", "format"),
        ):
            stack.enter_context(timed_stage(owner, name, stage))
        for connection, width, filtered, rerank, parallel in dimensions:
            tool = next(t.fn for t in servers[connection]._tool_manager.list_tools() if t.name == "search_primary")
            params = dict(connection=connection, width=width, doc_filter=filtered, rerank=rerank,
                          parallel=parallel)
            groups = {"cold": [], "warm": []}
            for pass_no in range(rounds):
                families = [(pass_no * workers + i) % (len(sources) // len(PROJECTS)) for i in range(workers)]
                engine._vectors.clear()
                engine._scores.clear()
                for cache, group in groups.items():
                    barrier = threading.Barrier(workers, timeout=30) if parallel else None
                    started = time.perf_counter_ns()
                    batch = list(pool.map(request, families)) if parallel else list(map(request, families))
                    batch_ms = round((time.perf_counter_ns() - started) / 1e6, 4)
                    for data in batch:
                        rows.append(dict(**params, cache=cache, pass_no=pass_no, batch_ms=batch_ms, **data))
                    group.extend(batch)
            for cache, group in groups.items():
                keys = sorted(set().union(*group) - {"family", "failed"})
                cells.append(dict(
                    **params, cache=cache, failures=sum(r["failed"] for r in group),
                    metrics={key: distribution([r.get(key, 0) for r in group]) for key in keys},
                ))
    return dict(
        matrix="in-process read-only MCP handlers", workers=workers, rounds=rounds,
        cold="query vectors and reranker scores cleared per batch, model and index warm",
        query_templates=templates, failures=sum(r["failed"] for r in rows), cells=cells, rows=rows,
    )


def run(families=32, limit=None, cache=None, expect_src=None, *, matrix=False, workers=4, rounds=1):
    if matrix and (limit is not None or not 2 <= workers <= min(8, families) or rounds < 1):
        raise ValueError("Matrix needs 2–8 workers, one family per worker, positive rounds and no limit")
    modules = [indexer, store, ranking, mcp_server, research_tools, reading, catalog]
    paths = [Path(m.__file__).resolve() for m in modules]
    if expect_src and any(not path.is_relative_to(expect_src.resolve()) for path in paths):
        raise RuntimeError("Unexpected PaperRAG import location")
    hashes = {m.__name__: hashlib.sha256(p.read_bytes()).hexdigest()
              for m, p in zip(modules, paths, strict=True)}
    script_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    sources, questions = dataset(families, limit)
    with (
        tempfile.TemporaryDirectory(prefix="v27-benchmark-") as directory,
        patch.dict(os.environ, HF_HUB_OFFLINE="1"),
        closing(engine_for(Path(directory), cache)) as engine,
    ):
        for (_, project), docs in sources.items():
            folder = engine.config.primary_dir / project
            folder.mkdir(exist_ok=True)
            for doc in docs.values():
                (folder / doc.path).write_bytes(doc.text.encode())
        registered = capabilities(engine)
        started = time.perf_counter()
        sync = engine.sync_primary()
        if sync.errors:
            raise RuntimeError(f"Synthetic index failed: {sync.errors}")
        sync_seconds = time.perf_counter() - started
        started = time.perf_counter()
        engine.search_primary("预热检索", project=PROJECTS[0], top_k=5, rerank=True)
        warmup_seconds = time.perf_counter() - started
        metadata = dict(
            version=__version__, platform=platform.system(), python=platform.python_version(),
            module_sha256=hashes, script_sha256=script_hash,
            primary_chunking=asdict(engine.config.primary_chunking),
            models=[engine.embedder.model_name, engine.reranker.model_name],
            synthetic=True, seed=SEED, families=families, documents=sum(map(len, sources.values())),
            fixture_sha256=hashlib.sha256(json.dumps([
                [s.revision for docs in sources.values() for s in docs.values()],
                list(map(asdict, questions)),
            ], sort_keys=True).encode()).hexdigest(),
            sync_seconds=round(sync_seconds, 3), warmup_seconds=round(warmup_seconds, 3),
            mcp_server_only=registered,
        )
        if matrix:
            return metadata | query_matrix(engine, sources, questions, workers, rounds)
        rows = measure(engine, questions, sources)
        return dict(
            **metadata, questions=len(questions), template_count=len({q.template for q in questions}),
            splits=dict(Counter(q.split for q in questions)), summary=summarize(rows), rows=rows,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--families", type=int, default=32)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--matrix", action="store_true", help="Run only the multi-query MCP matrix")
    parser.add_argument("--workers", type=int, default=4, help="Matrix lanes, 2–8, at most --families")
    parser.add_argument("--rounds", type=int, default=1, help="Matrix passes per condition")
    parser.add_argument("--cache", type=Path, help="Use cached Qwen and BGE instead of deterministic test doubles")
    parser.add_argument("--expect-src", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = run(args.families, args.limit, args.cache, args.expect_src,
                 matrix=args.matrix, workers=args.workers, rounds=args.rounds)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    if args.matrix:
        print(len(report["cells"]), "cells", len(report["rows"]), "calls", report["failures"], "failures")
    else:
        for arm in ARMS:
            data = report["summary"][arm]
            print(arm, data["quality"], data["metrics"]["elapsed_ms"])
