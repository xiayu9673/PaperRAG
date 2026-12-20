"""Offline, paired retrieval evaluation. Never open the user's configured index.

Run with python -m scripts.evaluate_retrieval. See docs/RETRIEVAL_EVALUATION.md.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
import tempfile
import time
from collections import Counter, defaultdict
from contextlib import ExitStack, closing
from pathlib import Path

import numpy as np

from paper_rag.chunker import TextChunk
from paper_rag.embedder import LocalEmbedder
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.model_cache import default_cache_status
from paper_rag.ranking import Memo
from paper_rag.reranker import LocalReranker
from paper_rag.store import KnowledgeBaseStore, SearchHit


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def records(path):
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def save(path, rows):
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for row in rows:
            print(json.dumps(row, ensure_ascii=False), file=f)
    tmp.replace(path)


def validate(corpus, questions):
    if not corpus or not questions:
        raise ValueError("评测需要非空的片段与问题。")
    ids, queries, splits, evidence = set(), set(), {}, {}
    for i, row in enumerate(corpus):
        if row["id"] != i or not row["text"].strip() or row["kb"] not in ("theory", "primary"):
            raise ValueError(f"片段序号或内容无效，行 {i+1}")
    for q in questions:
        query = "".join(q["query"].casefold().split())
        if not query or not q["id"] or q["id"] in ids or query in queries:
            raise ValueError("问题或编号为空、重复。")
        ids.add(q["id"])
        queries.add(query)
        if (q["mode"] not in ("semantic", "hybrid", "keyword") or q["kb"] not in ("theory", "primary", "all")
                or q["split"] not in ("dev", "test") or not q["category"]):
            raise ValueError("请核对检索方式、资料范围、类别和分组。")
        if not q["gold"] or len(q["gold"]) != len(set(q["gold"])):
            raise ValueError("请检查证据标注。")
        for key in q["gold"]:
            if type(key) is not int or not 0 <= key < len(corpus) or q["kb"] not in ("all", corpus[key]["kb"]):
                raise ValueError(f"{q['id']} 的证据不在检索范围。")
            for group in (("doc", corpus[key]["doc"]), ("work", q["source"])):
                if splits.setdefault(group, q["split"]) != q["split"]:
                    raise ValueError("同一标注来源跨越了开发和验收两组。")
            text = re.sub(r"\W", "", corpus[key]["text"].casefold())
            if evidence.setdefault(text, q["split"]) != q["split"]:
                raise ValueError("开发和验收两组存在相同证据。")


def metrics(gold, ranking):
    """Binary relevance of known supporting passages. Unjudged alternatives get no credit."""
    if not gold or len(set(ranking)) != len(ranking):
        raise ValueError("缺少证据或排名中含有重复编号。")
    relevant = set(gold)
    ranks = [i for i, key in enumerate(ranking, start=1) if key in relevant]
    dcg = sum(1 / math.log2(r+1) for r in ranks if r <= 5)
    ideal = sum(1 / math.log2(r+1) for r in range(1, min(5, len(relevant))+1))
    return dict(ndcg5=dcg/ideal, recall10=sum(r <= 10 for r in ranks)/len(relevant),
                hit1=int(1 in ranks), mrr10=1/ranks[0] if ranks and ranks[0] <= 10 else 0.0)


def summary(rows):
    if not rows:
        raise ValueError("缺少可统计的结果。")
    totals = Counter()
    for row in rows:
        totals.update(metrics(row["gold"], row["ranked"]))
        gold = set(row["gold"])
        if not gold.intersection(row["recall"] + row.get("expanded", [])):
            totals["missing_recall"] += 1
        elif not gold.intersection(row["scored"]):
            totals["pruned"] += 1
        elif not gold.intersection(row["ranked"][:10]):
            totals["outside10"] += 1
    return dict(n=len(rows), **{k: round(totals[k]/len(rows), 6) for k in ("ndcg5", "recall10", "hit1", "mrr10")},
                **{k: totals[k] for k in ("missing_recall", "pruned", "outside10")})


def encode(folder, cache, corpus, questions):
    from tokenizers import Tokenizer

    model = LocalEmbedder(cache_dir=cache, idle_unload_seconds=0)
    try:
        tok = Tokenizer.from_file(str(cache/"qwen3-onnx/tokenizer.json"))
        order = sorted(range(len(corpus)), key=lambda i: len(tok.encode(corpus[i]["text"]).ids))
        vectors = folder/"vectors.npy"
        stamp = folder/"vstamp"
        corpus_hash = digest(folder/"corpus.jsonl")
        start = 0
        if stamp.exists():
            saved, count = stamp.read_text().split()
            if saved != corpus_hash:
                raise ValueError("语料已变，请在新的评测目录中重新编码。")
            start = int(count)
        out = np.lib.format.open_memmap(vectors, mode="r+" if start else "w+", dtype="f4", shape=(len(corpus), 1024))
        for x in range(start, len(order), 80):
            b = order[x:x+80]
            out[b] = model.embed_documents([corpus[i]["text"] for i in b])
            out.flush()
            stamp.write_text(f"{corpus_hash} {x+len(b)}")
            print("encode", x+len(b), "/", len(corpus), flush=True)
        np.save(folder/"queries.npy", np.stack([model.embed_query(q["query"]) for q in questions]))
    finally:
        model.unload()


def build_stores(folder, corpus, vectors, stack):
    docs = defaultdict(list)
    for row in corpus:
        docs[row["kb"], row["doc"]].append(row)
    root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=folder)))
    stores = {kb: stack.enter_context(closing(KnowledgeBaseStore(root/(kb+".db"), kb)))
              for kb in ("theory", "primary")}
    for (kb, doc), rows in docs.items():
        # Opaque document keys, no artificial title or answer terms in the lexical index.
        stores[kb].upsert_document(
            source_path=str(doc), relative_path=str(doc), file_hash="", file_mtime=0,
            title="", author="", topic="", project="", page_count=0, warnings=[],
            chunks=[TextChunk(r["id"], r["text"], "", r["loc"]) for r in rows],
            embeddings=vectors[[r["id"] for r in rows]],
        )
    return stores


def retrieve(stores, question, vector):
    pool, reserve = [], []
    for kb, store in stores.items():
        if question["kb"] in ("all", kb):
            pool.extend(store.search(question["query"], mode=question["mode"], top_k=30,
                                     query_vec=vector, reserve=reserve))
    pool.sort(key=lambda h: -h.score)
    return pool, reserve


def snapshot(hits):
    return [{k: getattr(h, k) for k in (
        "doc_id", "chunk_index", "score", "vector_score", "bm25_rank", "vector_rank"
    )} for h in hits]


def prepare(folder, cache, corpus, questions):
    encode(folder, cache, corpus, questions)
    vectors = np.load(folder/"vectors.npy", mmap_mode="r")
    queries = np.load(folder/"queries.npy")
    with ExitStack() as stack:
        stores = build_stores(folder, corpus, vectors, stack)
        results = []
        for q, vector in zip(questions, queries, strict=True):
            pool, reserve = retrieve(stores, q, vector)
            results.append(dict(id=q["id"], hits=snapshot(pool), reserve=snapshot(reserve)))
    save(folder/"recall.jsonl", results)
    manifest = {f: digest(folder/f) for f in ("corpus.jsonl", "questions.jsonl", "recall.jsonl")}
    manifest.update({f: digest(folder/f) for f in ("queries.npy", "vectors.npy")})
    (folder/"recall.json").write_text(json.dumps(manifest))


def restore(corpus, hits):
    result = []
    for info in hits:
        row = corpus[info["chunk_index"]]
        result.append(SearchHit(kb=row["kb"], chunk_id=row["id"]+1, title="", author="", source_path="",
                                relative_path="", topic="", project="", sub_kb="", section="",
                                location=row["loc"], content=row["text"], **info))
    return result


def stress(corpus, hits, target):
    """Force one annotated passage to rank 26. Never include these probes in natural recall."""
    if len(hits) < 26:
        raise ValueError("压力对照至少需要 26 条初筛结果。")
    scores = [h.score for h in hits]
    index = next((i for i, h in enumerate(hits) if h.chunk_index == target), None)
    if index is None:
        row = corpus[target]
        obj = restore(corpus, [dict(doc_id=row["doc"], chunk_index=target, score=0,
                                    vector_score=None, bm25_rank=None, vector_rank=None)])[0]
        hits.pop()
    else:
        obj = hits.pop(index)
    hits.insert(25, obj)
    for h, score in zip(hits, scores):
        h.score = score
    return hits


class BatchReplay:
    """Replay only identical ordered ONNX batches, never transfer per-passage scores across batches."""

    def __init__(self, model, conn, identity):
        self.model, self.conn, self.identity = model, conn, identity
        self.model_name = model.model_name
        self.conn.execute("CREATE TABLE IF NOT EXISTS scores(key TEXT PRIMARY KEY, scores TEXT)")
        self.live = self.reused = 0

    def score(self, query, texts):
        key = hashlib.sha256(json.dumps((self.identity, query, texts), ensure_ascii=False).encode()).hexdigest()
        result = self.conn.execute("SELECT scores FROM scores WHERE key=?", (key,)).fetchone()
        if result:
            self.reused += len(texts)
            return json.loads(result[0])
        scores = self.model.score(query, texts)
        self.live += len(texts)
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO scores VALUES (?,?)", (key, json.dumps(scores)))
        return scores


def reference(model, query, hits):
    """Original per-library scoring, eight full passages per native BGE batch."""
    ranked = []
    for kb in ("theory", "primary"):
        pool = [h for h in hits if h.kb == kb]
        for i in range(0, len(pool), 8):
            batch = pool[i:i+8]
            scores = model.score(query, [h.content for h in batch])
            for h, score in zip(batch, scores, strict=True):
                h.rerank_score = round(float(score), 4)
        pool.sort(key=lambda h: (-h.rerank_score, -h.score, h.doc_id, h.chunk_index))
        ranked.extend(pool[:10])
    ranked.sort(key=lambda h: -h.rerank_score)
    return ranked[:10]


def measure(folder, cache, corpus, questions, label, split, use_reference, live_recall=False):
    import onnxruntime
    from paper_rag.model_cache import bge_cache_files, fastembed_cache_dir

    manifest = json.loads((folder/"recall.json").read_text())
    if any(digest(folder/f) != manifest[f] for f in ("corpus.jsonl", "questions.jsonl", "recall.jsonl")):
        raise ValueError("问题、片段或候选已改变，请重新评测。")
    if live_recall and any(not (folder/f).is_file() or digest(folder/f) != manifest.get(f)
                           for f in ("queries.npy", "vectors.npy")):
        raise ValueError("请在新的评测目录先运行 prepare，确保问题与语料向量匹配。")
    pools = records(folder/"recall.jsonl")
    if [r["id"] for r in pools] != [q["id"] for q in questions]:
        raise ValueError("候选与问题顺序不一致。")
    identity = (digest(bge_cache_files(fastembed_cache_dir(cache))[0]/"onnx/model_int8.onnx"),
                onnxruntime.__version__)
    name = folder/f"{label}-{split}.jsonl"
    model = LocalReranker(cache_dir=cache, idle_unload_seconds=0)
    try:
        with ExitStack() as stack, closing(sqlite3.connect(folder/"batch-scores.db")) as conn:
            if live_recall:
                queries = np.load(folder/"queries.npy")
                stores = build_stores(folder, corpus, np.load(folder/"vectors.npy", mmap_mode="r"), stack)
                embedder = LocalEmbedder(cache_dir=cache, idle_unload_seconds=0)
                stack.callback(embedder.unload)
            scorer = BatchReplay(model, conn, identity)
            output = []
            for i, (q, entry) in enumerate(zip(questions, pools, strict=True)):
                if q["split"] != split:
                    continue
                for probe in ([False, True] if q["category"] == "challenge" else [False]):
                    followups = {}
                    focused = []
                    runner = RankingRunner(scorer)
                    if live_recall and not probe:
                        vector = queries[i]
                        pool, reserve = retrieve(stores, q, vector)
                        if snapshot(pool) != entry["hits"] or snapshot(reserve) != entry["reserve"]:
                            raise ValueError("本次首轮候选与准备阶段不同，请检查模型和程序版本。")
                        runner.embedder = embedder
                        for kb, store in stores.items():
                            if q["kb"] in ("all", kb):
                                followups[kb] = trace_focus(runner._focus_callback(
                                    store.search, q["query"], vector, q["mode"]), focused)
                    else:
                        pool = restore(corpus, entry["hits"])
                        if probe:
                            pool = stress(corpus, pool, q["gold"][0])
                        reserve = [] if probe else restore(corpus, entry.get("reserve", []))
                    if use_reference:
                        result = reference(scorer, q["query"], pool)
                    else:
                        result = runner.rank(q["query"], pool, 10, mode=q["mode"], reserve=reserve,
                                             followups=followups)
                    extra = reserve + focused
                    output.append(dict(id=q["id"], category=q["category"], probe=probe, gold=q["gold"],
                                       recall=[h.chunk_index for h in pool],
                                       expanded=[h.chunk_index for h in extra if h.rerank_score is not None],
                                       scored=[h.chunk_index for h in pool + extra if h.rerank_score is not None],
                                       ranked=[h.chunk_index for h in result],
                                       **({"focused": [h.chunk_index for h in focused]} if live_recall else {})))
                    if len(output) % 10 == 0:
                        save(name, output)
                        print(label, split, len(output), "live", scorer.live, "replay", scorer.reused, flush=True)
            save(name, output)
            print(label, split, "natural", summary([r for r in output if not r["probe"]]))
            if any(r["probe"] for r in output):
                print(label, split, "probes", summary([r for r in output if r["probe"]]))
    finally:
        model.unload()


def trace_focus(recall, output):
    def trace(previous, check):
        hits = recall(previous, check)
        output.extend(hits)
        return hits
    return trace


class RankingRunner:
    _focus_callback = DualKnowledgeEngine._focus_callback
    _compute_query_vec_with_progress = DualKnowledgeEngine._compute_query_vec_with_progress
    rank = DualKnowledgeEngine._apply_rerank

    def __init__(self, scorer):
        self.reranker = scorer
        self._scores = Memo(2048)
        self._vectors = Memo(64)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "reference", "current"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--models", required=True, type=Path)
    parser.add_argument("--label", default="current")
    parser.add_argument("--split", choices=("dev", "test"), default="dev")
    parser.add_argument("--live-recall", action="store_true", help="重建检索库并允许按问题重点补查")
    args = parser.parse_args()
    if args.live_recall and args.action != "current":
        parser.error("仅 current 支持 --live-recall。")
    if not re.fullmatch("[A-Za-z0-9_-]+", args.label):
        parser.error("请使用字母、数字、下划线或短横线命名评测。")
    os.environ["HF_HUB_OFFLINE"] = "1"
    folder, models = args.folder.resolve(), args.models.resolve()
    if not all(default_cache_status(models).values()):
        parser.error("缺少本机离线模型。")
    corpus = records(folder/"corpus.jsonl")
    questions = records(folder/"questions.jsonl")
    validate(corpus, questions)
    if args.action == "prepare":
        prepare(folder, models, corpus, questions)
    else:
        measure(folder, models, corpus, questions, args.label, args.split, args.action == "reference", args.live_recall)


if __name__ == "__main__":
    main()
