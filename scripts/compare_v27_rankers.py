"""Offline, synthetic engine comparison. No MCP client or agent decisions.

    HF_HUB_OFFLINE=1 python -m scripts.compare_v27_rankers \
        --cache knowledge_base/.cache --output /tmp/ranks
    python -m scripts.compare_v27_rankers --test-doubles --families 2 --output /tmp/smoke

One new query per question and path. Model and index warm, query vectors
and scores cleared before each call. Randomized order within each question.
The 320-question fixture is unchanged. The supplement gets a separate index
so its terms cannot change corpus frequencies in the original experiment.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import random
import tempfile
import time
from collections import Counter
from contextlib import ExitStack, closing
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from paper_rag import embedder, indexer, ranking, reranker, store
from scripts import evaluate_v27_research as base

PATHS = {"R2": ("keyword", False), "R3": ("semantic", False),
         "R4": ("hybrid", False), "R5": ("hybrid", True)}


def fingerprint(src):
    modules = (indexer, store, ranking, embedder, reranker)
    if src and any(not Path(m.__file__).resolve().is_relative_to(src.resolve()) for m in modules):
        raise RuntimeError("Unexpected PaperRAG import location")
    return {m.__name__: hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest()
            for m in (*modules, base)}


def check_index(engine, sources):
    expected = {(p, d.path): d.revision for (_, p), docs in sources.items() for d in docs.values()}
    actual = {(d["project"], d["relative_path"]): d["file_hash"]
              for d in engine.primary_store.get_indexed_documents().values()}
    if actual != expected or len(expected) != sum(map(len, sources.values())):
        raise RuntimeError("Unexpected project, file or source revision in synthetic index")
    return expected


def observe(engine, project, case, path, docs, revisions):
    """Trace actual retrieval, including SQL substring fallback and weak-pool expansion."""
    db = engine.primary_store
    mode, rerank = PATHS[path]
    counts, timing = Counter(), {}
    initial, reserve, focused = [], [], []
    search, focus = db.search, indexer.recall_focus

    def trace_search(*args, **kwargs):
        hits = search(*args, **kwargs)
        if kwargs.get("focus") is None:
            initial.extend(hits)
            reserve.extend(kwargs.get("reserve") or [])
        return hits

    def trace_focus(*args, **kwargs):
        hits = focus(*args, **kwargs)
        focused.extend(hits)
        return hits

    def trace_sql(sql):
        # Only count signals, never persist SQL or absolute paths.
        statement = " ".join(sql.lower().split())
        if "chunks_fts match " in statement:
            counts["fts_calls"] += 1
        if statement.startswith("select c.chunk_id") and "order by c.doc_id asc, c.chunk_index asc" in statement:
            counts["substring_calls"] += 1

    def counter(owner, name, key):
        original = getattr(owner, name)

        def traced(*args, **kwargs):
            counts[key] += 1
            return original(*args, **kwargs)

        return patch.object(owner, name, traced)

    engine._vectors.clear()
    engine._scores.clear()
    with ExitStack() as stack:
        db._conn.set_trace_callback(trace_sql)
        stack.callback(db._conn.set_trace_callback, None)
        stack.enter_context(patch.object(db, "search", trace_search))
        stack.enter_context(patch.object(indexer, "recall_focus", trace_focus))
        for owner, name, key in (
            (indexer, "_call_embed_query", "embedding_calls"),
            (indexer, "_call_rerank_score", "reranker_calls"),
            (db, "_identifier_chunks", "identifier_checks"),
            (db, "_load_vector_cache", "vector_searches"),
        ):
            stack.enter_context(counter(owner, name, key))
        cpu = time.process_time_ns()
        started = time.perf_counter_ns()
        hits = engine.search_primary(case.query, project=project, top_k=5, mode=mode, rerank=rerank,
                                     exact_phrase=case.exact, timing_out=timing)
        elapsed_ms = (time.perf_counter_ns() - started) / 1e6
        cpu_ms = (time.process_time_ns() - cpu) / 1e6

    candidates = initial + reserve + focused
    scored = [h for h in candidates if h.rerank_score is not None]
    if len(scored) != timing.get("rerank_candidates", 0):
        raise RuntimeError("Untraced reranker candidates")
    if not rerank and (scored or counts["reranker_calls"]):
        raise RuntimeError("Unexpected reranker")
    if mode == "semantic" and (counts["fts_calls"] or counts["identifier_checks"] or counts["substring_calls"]
                               or any(h.bm25_rank or h.identifier_match or h.vector_rank is None for h in candidates)):
        raise RuntimeError("Non-vector evidence in semantic-only path")
    if mode == "keyword" and (counts["embedding_calls"] or counts["vector_searches"]
                              or any(h.vector_rank for h in candidates)):
        raise RuntimeError("Unexpected vector retrieval in keyword path")
    # R5 fetches a deeper pool. Reconstruct the no-rerank ordering of that very
    # pool, preserving source weights and unambiguous-ID preference. No re-query.
    before = ranking.rank_primary_hits(initial, engine.config.retrieval.primary_priority, mode=mode)
    gold = {}
    for key in case.targets:
        doc = docs[key]

        def rank(pool):
            return base.source_rank(doc, [h for h in pool if h.project == project])

        gold[key] = dict(path=doc.path, line=doc.line, revision=doc.revision, quote=doc.quote,
                         rank=rank(hits), initial_rank=rank(before), reserve_rank=rank(reserve),
                         focused_rank=rank(focused), scored=bool(rank(scored)))
    returned = [dict(path=h.relative_path, project=h.project, revision=h.source_revision, location=h.location,
                     chunk=h.chunk_index, vector_rank=h.vector_rank, bm25_rank=h.bm25_rank,
                     identifier_match=h.identifier_match, score=h.rerank_score) for h in hits]
    return dict(
        path=path, mode=mode, rerank_requested=rerank, project=project, family=case.family,
        template=case.template, split=case.split, query=case.query, exact=case.exact, gold=gold,
        returned=returned, chars=sum(len(h.content) for h in hits), **counts, **timing,
        elapsed_ms=round(elapsed_ms, 4), cpu_ms=round(cpu_ms, 4),
        foreign_candidates=sum(h.project != project for h in candidates),
        foreign_hits=sum(h.project != project for h in hits),
        wrong_revision=sum(h.source_revision != revisions.get((project, h.relative_path))
                           or bool(h.review_version) for h in candidates),
        reserve_size=len(reserve), scored=len(scored), identifier_matches=sum(h.identifier_match for h in initial),
        lexical_candidates=sum(h.bm25_rank is not None for h in initial),
        vector_candidates=sum(h.vector_rank is not None for h in initial),
        rerank_skipped=("empty" if not initial else "unscored") if rerank and not scored else None,
    )


def collect(engine, sources, questions, suite, src, cache, sync_seconds, outfile):
    hashes = fingerprint(src)
    revisions = check_index(engine, sources)
    started = time.perf_counter()
    engine.search_primary("预热检索", project=base.PROJECTS[0], top_k=5, rerank=True)
    warmup_seconds = time.perf_counter() - started
    if cache is not None and not (isinstance(engine.embedder, embedder.LocalEmbedder)
                                  and isinstance(engine.reranker, reranker.LocalReranker)):
        raise RuntimeError("Expected real offline models")
    header = dict(
        suite=suite, synthetic=True, seed=base.SEED, models=[engine.embedder.model_name, engine.reranker.model_name],
        test_doubles=cache is None, platform=platform.system(), python=platform.python_version(),
        module_sha256=hashes, script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        primary_chunking=asdict(engine.config.primary_chunking), documents=len(revisions),
        questions=len(questions), splits=dict(Counter(q.split for q in questions)),
        fixture_sha256=hashlib.sha256(json.dumps([
            list(revisions.values()), list(map(asdict, questions)),
        ], sort_keys=True).encode()).hexdigest(),
        sync_seconds=round(sync_seconds, 3), warmup_seconds=round(warmup_seconds, 3),
    )
    rng = random.Random(base.SEED)
    started = time.perf_counter()
    with outfile.open("x", encoding="utf8") as output:
        print(json.dumps(header, ensure_ascii=False), file=output, flush=True)
        for i, case in enumerate(questions):
            project = base.PROJECTS[i % 2]
            for path in rng.sample(list(PATHS), len(PATHS)):
                row = observe(engine, project, case, path, sources[case.family, project], revisions)
                print(json.dumps(row, ensure_ascii=False), file=output, flush=True)
            if i % 10 == 9 or i == 0 or i + 1 == len(questions):
                print(suite, i + 1, "/", len(questions), round(time.perf_counter() - started, 2), "s", flush=True)
    check_index(engine, sources)


# Hand-written before ranking. Each group contains an oral report, a lexical
# lure describing only a plan, an independent English report, and an unsupported
# request for a number. No model outputs are used to define relevance.
SCENARIOS = (
    ("办事手续如何简化？", "以前得盖三个章，如今找一个人签名就行。",
     "镇里拟办手续简化培训班，等上级批。",
     "旱灾期间谁优先获得灌溉？", "During the drought, smallholders had first access to irrigation water.",
     "办事手续简化节省多少工时？"),
    ("儿童营养改善有哪些具体做法？", "娃娃们每天中午都能吃上鸡蛋喝上牛奶了。",
     "儿童营养改善项目还在征求意见。",
     "渔民怎样监督禁捕执行？", "Fishers took turns patrolling the lake to enforce the fishing ban.",
     "儿童营养改善项目花了多少经费？"),
    ("哪些措施降低了交通事故风险？", "学校门口安上减速带，车子开不快啦。",
     "准备起草降低交通事故风险的宣传稿。",
     "租户为什么被排除在选举之外？", "Tenants could not vote because only property owners were eligible.",
     "交通事故同比减少多少起？"),
    ("医疗服务如何覆盖偏远地区？", "白大褂每个星期背着药箱来山沟里看病。",
     "拟议的偏远地区医疗服务方案待审。",
     "粮食价格波动由谁承担？", "The cooperative absorbed fluctuations in grain prices through a reserve fund.",
     "偏远地区医疗服务覆盖多少个乡镇？"),
    ("居民通过何种方式表达诉求？", "乡亲们把想说的话写在纸上，塞进村口那个箱子里。",
     "居民诉求表达方式调查问卷尚未定稿。",
     "哪些因素使护林员离职？", "Forest rangers quit after months of unpaid wages.",
     "居民诉求办结率是多少？"),
    ("赡养老人怎样分工？", "我跟哥哥轮着照顾爹娘，一人管半个月。",
     "准备举行家庭赡养老人的分工讲座。",
     "供水管道修复资金从何而来？", "A levy on commercial users financed repairs to the water mains.",
     "赡养老人的每月开销是多少元？"),
    ("废物分类依靠什么激励？", "瓶子跟菜叶子分开放，攒够积分就能换肥皂。",
     "社区拟研究废物分类激励办法。",
     "公共图书馆借阅为何下滑？", "The public library lost borrowers after it stopped opening on weekends.",
     "废物分类参与率提高了几个百分点？"),
    ("村民如何获得就业信息？", "谁家厂子招工，群里就有人发一条消息。",
     "村民就业信息专栏正在筹备。",
     "暴雨预警如何传到农户家中？", "Volunteers knocked on farmers' doors to warn them of the approaching storm.",
     "村民就业信息带来多少新增岗位？"),
    ("怎么缓解融资困难？", "大伙儿凑钱作担保，银行才肯把款贷给我们。",
     "缓解企业融资困难的会议推迟。",
     "在集体行动中怎样约束搭便车者？", "The association sanctioned free riders by suspending their access to shared equipment.",
     "缓解融资困难后贷款利率是多少？"),
    ("乡村物流如何提速？", "过去包裹压三天，如今快递小哥当日就送到门口。",
     "乡村物流提速座谈会通知待印。",
     "妇女为何缺席晚间议事会？", "Women missed evening council meetings because they had no one to watch their children.",
     "乡村物流提速后一共送达多少件包裹？"),
)


def supplement():
    sources, questions = {}, []
    for i, (cn, oral, lure, cross, english, absent) in enumerate(SCENARIOS):
        family = i + 32
        for project, suffix, label in zip(base.PROJECTS, ("东卷", "西卷"), ("East", "West"), strict=True):
            texts = {"oral": oral + suffix, "lure": lure + suffix, "english": english + f" ({label})"}
            sources[family, project] = {key: base.Source(f"{i:02d}-{j}.txt", text, 1)
                                        for j, (key, text) in enumerate(texts.items())}
        questions.extend([
            base.Question(family, "paraphrase_zh", cn, ("oral",)),
            base.Question(family, "zh_to_en", cross, ("english",)),
            base.Question(family, "unsupported", absent, ()),
        ])
    return sources, questions


def quality(rows):
    positives = [r for r in rows if r["gold"]]
    ranks = [[g["rank"] for g in r["gold"].values()] for r in positives]
    multi = [group for group in ranks if len(group) > 1]
    missing = [r for r in rows if r["exact"] and not r["gold"]]
    unsupported = [r for r in rows if not r["exact"] and not r["gold"]]
    lost = Counter()
    for row in positives:
        for target in row["gold"].values():
            if target["rank"] is not None:
                continue
            if not any(target[k] for k in ("initial_rank", "reserve_rank", "focused_rank")):
                lost["outside_pool"] += 1
            elif row["rerank_requested"] and not target["scored"]:
                lost["not_scored"] += 1
            else:
                lost["outside5"] += 1
    return dict(
        n=len(rows), answerable=len(positives),
        hit1=sum(1 in group for group in ranks), hit5=sum(any(group) for group in ranks),
        complete5=sum(all(group) for group in ranks), multiple=len(multi), multi_complete5=sum(all(g) for g in multi),
        missing_exact=len(missing), unexpected_nonempty=sum(bool(r["returned"]) for r in missing),
        unsupported=len(unsupported), unsupported_with_results=sum(bool(r["returned"]) for r in unsupported),
        lost_targets=dict(lost),
        foreign_hits=sum(r["foreign_hits"] for r in rows),
        wrong_revision=sum(r["wrong_revision"] for r in rows),
        foreign_candidates=sum(r["foreign_candidates"] for r in rows),
        shared_flagged_unique=sum(bool(r["identifier_matches"]) for r in rows if r["template"] == "shared_code"),
    )


def metrics(rows):
    # Counts are questions on which the given component actually ran, not
    # the number of SQL statements or inference batches.
    active = {k: sum(bool(r.get(k)) for r in rows) for k in (
        "embedding_calls", "vector_searches", "fts_calls", "substring_calls", "identifier_checks",
        "identifier_matches", "lexical_candidates", "vector_candidates", "reranker_calls",
        "expanded_candidates", "focused_candidates", "cached_scores",
    )}
    return dict(
        quality=quality(rows), active_queries=active,
        rerank_skipped=dict(Counter(r["rerank_skipped"] for r in rows if r["rerank_skipped"])),
        scored_passages=sum(r["scored"] for r in rows),
        substring_nonempty=sum(bool(r["returned"]) for r in rows if r.get("substring_calls")),
        distributions={key: base.distribution([r.get(key, 0) for r in rows])
                       for key in ("elapsed_ms", "cpu_ms", "embed_ms", "recall_ms", "rerank_ms", "chars")},
    )


def compare_hybrid(pairs):
    """Separate native R4→R5 from R5's own initial pool→R5 (may include expansion)."""
    changes = Counter()
    for pair in pairs:
        r4, r5 = pair["R4"], pair["R5"]
        if not r5["gold"]:
            continue
        changes["answerable"] += 1
        for label, row, key in (("native", r4, "rank"), ("initial", r5, "initial_rank")):
            before = [g[key] for g in row["gold"].values()]
            after = [g["rank"] for g in r5["gold"].values()]
            for metric, test in (
                ("hit1", lambda group: 1 in group),
                ("hit5", lambda group: any(x and x <= 5 for x in group)),
                ("complete5", lambda group: all(x and x <= 5 for x in group)),
            ):
                if test(before) != test(after):
                    changes[f"{label}_{metric}_{'gained' if test(after) else 'lost'}"] += 1
    return dict(changes)


def summarize(filename):
    with filename.open(encoding="utf8") as stream:
        header = json.loads(next(stream))
        rows = [json.loads(line) for line in stream]
    if len(rows) != len(PATHS) * header["questions"]:
        raise ValueError("Incomplete comparison")
    pairs = []
    seen = set()
    for i in range(0, len(rows), len(PATHS)):
        group = rows[i:i + len(PATHS)]
        pair = {r["path"]: r for r in group}
        keys = {(r["project"], r["family"], r["split"], r["template"], r["query"], r["exact"],
                 tuple((key, g["revision"], g["line"]) for key, g in r["gold"].items())) for r in group}
        if len(keys) != 1 or keys & seen or pair.keys() != PATHS.keys():
            raise ValueError("Mismatched or duplicate comparison")
        seen.update(keys)
        pairs.append(pair)
    report = {}
    for path in PATHS:
        subset = [pair[path] for pair in pairs]
        report[path] = dict(
            **metrics(subset),
            templates={t: metrics([r for r in subset if r["template"] == t])
                       for t in sorted({r["template"] for r in subset})},
            splits={s: metrics([r for r in subset if r["split"] == s])
                    for s in sorted({r["split"] for r in subset})},
        )
    return dict(**header, paths=report, r4_to_r5=compare_hybrid(pairs),
                rows_sha256=hashlib.sha256(filename.read_bytes()).hexdigest())


def run(output, suite, families=32, cache=None, expect_src=None):
    fingerprint(expect_src)
    if suite == "baseline":
        sources, questions = base.dataset(families)
    elif suite == "supplement":
        sources, questions = supplement()
    else:
        raise ValueError("Unknown suite")
    output.mkdir(parents=True, exist_ok=True)
    outfile = output / f"{suite}.jsonl"
    if outfile.exists():
        raise FileExistsError(outfile)
    with (
        tempfile.TemporaryDirectory(prefix="v27-ranking-") as directory,
        closing(base.engine_for(Path(directory), cache)) as engine,
    ):
        for (_, project), docs in sources.items():
            folder = engine.config.primary_dir / project
            folder.mkdir(exist_ok=True)
            for doc in docs.values():
                (folder / doc.path).write_bytes(doc.text.encode())
        start = time.perf_counter()
        sync = engine.sync_primary()
        if sync.errors:
            raise RuntimeError(f"Failed to index synthetic documents: {sync.errors}")
        collect(engine, sources, questions, suite, expect_src, cache, time.perf_counter() - start, outfile)
    return summarize(outfile)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--families", type=int, default=32, help="Baseline only")
    parser.add_argument("--suite", choices=["baseline", "supplement", "both"], default="both")
    models = parser.add_mutually_exclusive_group(required=True)
    models.add_argument("--cache", type=Path, help="Complete offline Qwen and BGE cache")
    models.add_argument("--test-doubles", action="store_true", help="Smoke test only")
    models.add_argument("--summarize", action="store_true", help="Read completed JSONL without rerunning search")
    parser.add_argument("--expect-src", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    for suite in ("baseline", "supplement") if args.suite == "both" else (args.suite,):
        if args.summarize:
            report = summarize(args.output / f"{suite}.jsonl")
        else:
            report = run(args.output, suite, args.families, args.cache, args.expect_src)
        (args.output / f"{suite}-summary.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
        print(suite, "TEST DOUBLES" if report["test_doubles"] else "offline models")
        for path, summary in report["paths"].items():
            print(path, summary["quality"], summary["distributions"]["elapsed_ms"])
