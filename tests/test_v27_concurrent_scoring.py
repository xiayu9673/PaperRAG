"""Synthetic concurrent searches against the local engine. No model files needed."""

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier, Event, Lock

import numpy as np
import pytest

from paper_rag.config import load_config
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.ranking import Memo, SearchStopped
from paper_rag.store import SearchHit
from tests.test_rag_pipeline import DeterministicTestEmbedder, DeterministicTestReranker, _write_test_config


@pytest.fixture
def engine(tmp_path):
    service = DualKnowledgeEngine(load_config(_write_test_config(tmp_path)),
                                  DeterministicTestEmbedder(), DeterministicTestReranker())
    try:
        yield service
    finally:
        service.close()


def test_concurrent_search_shares_only_model_work(engine, monkeypatch):
    folder = engine.config.primary_dir / "甲"
    folder.mkdir()
    allowed = set()
    for i in range(20):
        path = folder / f"{i}.txt"
        path.write_text(f"水利项目预算第{i}号", encoding="utf8")
        if i < 19:
            allowed.add(("甲", path.name))
    assert not engine.sync_primary().errors
    queries, batches, vectors = [], [], []
    model_lock, gate = Lock(), Barrier(4, timeout=10)
    encode, recall = engine.embedder.embed_query, engine.primary_store.search

    def embed(query):
        with model_lock:
            queries.append(query)
            time.sleep(.012)  # Simulate a serialized model. No wall time assertions.
            return encode(query)

    def score(query, texts):
        with model_lock:
            batches.append(tuple(texts))
            time.sleep(.012)
            return [.1 * i + .01237 for i in range(len(texts))]

    def search(**kwargs):
        vectors.append(kwargs["query_vec"])
        return recall(**kwargs)

    monkeypatch.setattr(engine.embedder, "embed_query", embed)
    monkeypatch.setattr(engine.reranker, "score", score)
    monkeypatch.setattr(engine.primary_store, "search", search)
    query = "水利项目预算"
    opts = dict(project="甲", top_k=19, mode="semantic", rerank=True)
    reference = engine.search_primary(query, source_keys=allowed, **opts)
    assert len(reference) == 19 and [len(group) for group in batches] == [8, 8, 3]
    expected = batches.copy()
    queries.clear()
    batches.clear()
    vectors.clear()
    engine._scores.clear()
    engine._vectors.clear()

    def request(_):
        def progress(event):
            if event["substage"] in {"query_embedding", "reranking"}:
                gate.wait()
        stats = {}
        hits = engine.search_primary(query, source_keys=allowed, **opts, progress_cb=progress, timing_out=stats)
        return hits, stats["cached_scores"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(request, range(4)))
    assert queries == [query] and batches == expected
    assert all(hits == reference for hits, _ in results)
    assert sum(reused for _, reused in results) == 3 * 19
    assert len({id(hits[0]) for hits, _ in results}) == len(vectors) == 4
    assert not any(np.shares_memory(vectors[0], v) for v in vectors[1:])
    vectors[0].fill(0)
    assert engine.search_primary(query, source_keys=set(), **opts) == []
    assert engine.search_primary(query, source_keys=allowed, **opts) == reference
    assert np.array_equal(vectors[-1], vectors[1])
    assert len(vectors) == 6 and queries == [query] and batches == expected
    for memo in (engine._vectors, engine._scores):
        assert not memo._pending and query not in repr(memo.entries)
        assert "甲" not in repr(memo.entries) and "号" not in repr(memo.entries)


def group():
    hit = SearchHit("primary", 1, 1, 0, "", "", "", "记录.txt", "", "甲", "", "", "",
                    "材料一", 1, None, None, None, source_revision="v1")
    return [hit, replace(hit, chunk_id=2, chunk_index=1, content="材料二")]


def test_distinct_batches_never_join_or_wait_on_each_other(engine, monkeypatch):
    started, release = Event(), Event()
    calls = []

    def score(query, texts):
        calls.append((query, texts))
        if len(calls) == 1:
            started.set()
            assert release.wait(10)
            return [.1, .2]
        return [.7, .8]

    monkeypatch.setattr(engine.reranker, "score", score)
    with ThreadPoolExecutor(max_workers=2) as pool:
        owner = pool.submit(engine._apply_rerank, "项目", group(), 2)
        try:
            assert started.wait(5)
            variants = [("另一个项目", group()), ("项目", group()[::-1])]
            for fields in (dict(project="乙"), dict(relative_path="副本.txt"),
                           dict(source_revision="v2"), dict(review_version="确认"),
                           dict(content="材料不同"), dict(kb="theory")):
                variants.append(("项目", [replace(h, **fields) for h in group()]))
            for query, hits in variants:
                result = pool.submit(engine._apply_rerank, query, hits, 2).result(timeout=3)
                assert [h.rerank_score for h in result] == [.8, .7]
            assert len(calls) == 1 + len(variants)
        finally:
            release.set()
        assert [h.rerank_score for h in owner.result()] == [.2, .1]


def observe_wait(memo, monkeypatch):
    joined = Event()
    pending, = memo._pending.values()
    wait = pending.ready.wait

    def observed(timeout):
        joined.set()
        return wait(timeout)

    monkeypatch.setattr(pending.ready, "wait", observed)
    return joined


@pytest.mark.parametrize("target", ["search_primary", "search_theory"])
def test_cancel_during_shared_embedding_stops_before_recall(engine, monkeypatch, target):
    started, release, stop = Event(), Event(), Event()
    encode = engine.embedder.embed_query
    calls = []

    def slow(query):
        calls.append(query)
        if query == "水利预算":
            started.set()
            assert release.wait(10)
        return encode(query)

    def no_recall(**kwargs):
        pytest.fail("cancelled before recall")

    monkeypatch.setattr(engine.embedder, "embed_query", slow)
    monkeypatch.setattr(engine.primary_store, "search", no_recall)
    monkeypatch.setattr(engine.theory_store, "search", no_recall)
    compute = engine._compute_query_vec_with_progress
    with ThreadPoolExecutor(max_workers=3) as pool:
        owner = pool.submit(compute, "水利预算", "hybrid", None)
        try:
            assert started.wait(5)
            joined = observe_wait(engine._vectors, monkeypatch)
            waiter = pool.submit(getattr(engine, target), "水利预算", cancelled=stop)
            assert joined.wait(5)
            other = pool.submit(compute, "交通预算", "hybrid", None)
            assert np.array_equal(other.result(timeout=3)[0], encode("交通预算"))
            stop.set()
            with pytest.raises(SearchStopped):
                waiter.result(timeout=3)
        finally:
            release.set()
        assert np.array_equal(owner.result()[0], encode("水利预算"))
    assert calls == ["水利预算", "交通预算"]


@pytest.mark.parametrize("case", ["cancel_waiter", "cancel_owner", "invalid_scores", "callback_stopped"])
def test_joined_requests_handle_stop_and_failure_independently(engine, monkeypatch, case):
    started, release = Event(), Event()
    owner_stop, waiter_stop = Event(), Event()
    calls = []

    def score(query, texts):
        calls.append(texts)
        if len(calls) == 1:
            started.set()
            assert release.wait(10)
            if case == "invalid_scores":
                return [.3]
            if case == "callback_stopped":
                raise SearchStopped()
        return [.3, .4]

    monkeypatch.setattr(engine.reranker, "score", score)
    with ThreadPoolExecutor(max_workers=2) as pool:
        owner = pool.submit(engine._apply_rerank, "项目", group(), 2, cancelled=owner_stop)
        try:
            assert started.wait(5)
            joined = observe_wait(engine._scores, monkeypatch)
            waiter = pool.submit(engine._apply_rerank, "项目", group(), 2, cancelled=waiter_stop)
            assert joined.wait(5)
            if case == "cancel_waiter":
                waiter_stop.set()
                with pytest.raises(SearchStopped):
                    waiter.result(timeout=3)
            elif case == "cancel_owner":
                owner_stop.set()
        finally:
            release.set()
        if case == "cancel_waiter":
            assert owner.result()[0].rerank_score == .4
        else:
            with pytest.raises(ValueError if case == "invalid_scores" else SearchStopped):
                owner.result()
            assert waiter.result()[0].rerank_score == .4
    assert engine._apply_rerank("项目", group(), 2)[0].rerank_score == .4
    assert not engine._scores._pending
    assert len(calls) == (2 if case in {"invalid_scores", "callback_stopped"} else 1)


@pytest.mark.parametrize("change", ["clear", "same_name_replacement"])
def test_old_vector_cannot_repopulate_after_invalidation(engine, monkeypatch, change):
    started, release = Event(), Event()

    def slow(query):
        started.set()
        assert release.wait(10)
        return np.array([1.])

    monkeypatch.setattr(engine.embedder, "embed_query", slow)

    def vector():
        return engine._compute_query_vec_with_progress("问题", "hybrid", None)[0][0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        owner = pool.submit(vector)
        try:
            assert started.wait(5)
            if change == "clear":
                engine._vectors.clear()
            else:
                engine.embedder = DeterministicTestEmbedder()
            monkeypatch.setattr(engine.embedder, "embed_query", lambda q: np.array([2.]))
            assert pool.submit(vector).result(timeout=3) == 2.
        finally:
            release.set()
        assert owner.result() == 1.
    monkeypatch.setattr(engine.embedder, "embed_query", lambda q: pytest.fail("late cache overwrite"))
    assert vector() == 2.


def test_bounded_pending_overflow_reentry_and_expiry():
    memo, model = Memo(1), object()
    started, release = Event(), Event()

    def outer():
        started.set()
        assert release.wait(10)
        deadline = time.monotonic() + 2

        def check():
            assert time.monotonic() < deadline, "re-entrant wait on self"

        nested = memo.get_or_compute(1, model, lambda: .2, check)
        assert nested == (.2, False)
        return .3

    with ThreadPoolExecutor(max_workers=2) as pool:
        owner = pool.submit(memo.get_or_compute, 1, model, outer)
        try:
            assert started.wait(5)

            def overflow():
                assert len(memo._pending) == 1
                return .4

            assert pool.submit(memo.get_or_compute, 2, model, overflow).result(timeout=3) == (.4, False)
        finally:
            release.set()
        assert owner.result() == (.3, False)
    assert memo.get_or_compute(1, model, lambda: .5) == (.3, True)
    memo.ttl = 0
    assert memo.get_or_compute(1, model, lambda: .5) == (.5, False)
    assert memo.get_or_compute(2, model, lambda: .6) == (.6, False)
    assert len(memo.entries) == 1 and not memo._pending
