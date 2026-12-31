"""Cold local search models. Use tiny synthetic cache files and event barriers."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest

from paper_rag import embedder, model_cache
from paper_rag.embedder import LocalEmbedder
from paper_rag.model_loading import prefetch_reranker
from paper_rag.reranker import LocalReranker


class _Vectors:
    def embed(self, texts, **kwargs):
        return [np.array([3, 4], dtype=np.float32) for _ in texts]


class _Scores:
    def rerank(self, query, documents, **kwargs):
        return [0.0] * len(documents)


@pytest.fixture
def models(tmp_path, monkeypatch):
    cache = tmp_path / ".cache"
    qwen = cache / "qwen3-onnx"
    repo = cache / "fastembed" / ("models--" + model_cache.BGE_ONNX_REPO.replace("/", "--"))
    (repo / "refs").mkdir(parents=True)
    (repo / "refs/main").write_text("a" * 40)
    snapshot = repo / "snapshots" / ("a" * 40)
    sizes = {"test.bin": 1}
    monkeypatch.setattr(model_cache, "QWEN3_FILES", sizes)
    monkeypatch.setattr(model_cache, "BGE_FILES", sizes)
    for directory in (qwen, snapshot):
        directory.mkdir(parents=True)
        (directory / "test.bin").write_bytes(b"x")
    vectors = LocalEmbedder(cache_dir=cache)
    scores = LocalReranker(cache_dir=cache)
    try:
        yield vectors, scores, snapshot
    finally:
        vectors.unload()
        scores.unload()


def test_overlapping_cold_loads_keep_one_backend_and_foreground_feedback(models, monkeypatch):
    vectors, scores, _ = models
    started = threading.Event()
    release = threading.Event()
    waiting = threading.Event()
    calls, events = [], []

    def load(*, cached_only):
        calls.append(cached_only)
        started.set()
        assert release.wait(6)
        return _Scores()

    def foreground():
        def progress(evt):
            events.append((evt["event"], threading.current_thread() is owner))
            waiting.set()

        owner = threading.current_thread()
        return scores.score("巡查", ["甲", "乙"], progress_cb=progress)

    monkeypatch.setattr(scores, "_load_backend", load)
    monkeypatch.setattr(embedder, "_Qwen3OnnxBackend", lambda path: _Vectors())
    with ThreadPoolExecutor(max_workers=4) as executor:
        try:
            assert prefetch_reranker(vectors, scores)
            assert started.wait(4)
            # Embedding can finish before even one score is available.
            np.testing.assert_allclose(vectors.embed_query("巡查"), [0.6, 0.8])
            assert not executor.submit(prefetch_reranker, vectors, scores).result(timeout=3)
            first = executor.submit(foreground)
            second = executor.submit(scores.score, "时点", ["丙"])
            assert waiting.wait(3)
            assert not first.done()
        finally:
            release.set()
        assert first.result(timeout=4) == [0.5, 0.5]
        assert second.result(timeout=4) == [0.5]
    assert events == [(name, True) for name in ("reranker_loading", "reranker_loaded", "reranking")]
    assert calls == [True] and scores._prefetch is None
    assert not prefetch_reranker(vectors, scores)
    timer = scores._timer
    assert timer is not None
    assert scores.score("复查", ["丁"]) == [0.5]
    assert scores._timer is timer
    scores.update_idle_unload_seconds(1)
    scores._last_used_at = time.monotonic() - 2
    scores._maybe_unload()
    assert not scores.is_loaded


def test_unload_invalidates_a_queued_worker_and_allows_next_request(models, monkeypatch):
    vectors, scores, _ = models
    calls = []

    def load(*, cached_only):
        calls.append(cached_only)
        return _Scores()

    monkeypatch.setattr(scores, "_load_backend", load)
    with scores._lock:
        assert prefetch_reranker(vectors, scores)
        worker = scores._prefetch
        assert not prefetch_reranker(vectors, scores)
        scores.unload()
    worker.join(4)
    assert not worker.is_alive() and calls == []
    vectors._model = _Vectors()  # Embedding was already warm from a sync.
    scores.update_idle_unload_seconds(0)
    with scores._lock:
        assert prefetch_reranker(vectors, scores)
        worker = scores._prefetch
    worker.join(4)
    assert calls == [True] and scores.is_loaded and scores._timer is None


def test_unload_during_load_leaves_no_model_or_timer(models, monkeypatch):
    vectors, scores, _ = models
    started, release = threading.Event(), threading.Event()

    def load(*, cached_only):
        started.set()
        assert release.wait(6)
        return _Scores()

    monkeypatch.setattr(scores, "_load_backend", load)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            assert prefetch_reranker(vectors, scores)
            assert started.wait(4)
            task = pool.submit(scores.unload)
        finally:
            release.set()
        task.result(timeout=4)
    assert not scores.is_loaded and scores._timer is scores._prefetch is None


def test_prefetch_only_uses_complete_matching_default_caches(models, tmp_path):
    vectors, scores, snapshot = models
    assert not prefetch_reranker(LocalEmbedder("custom", vectors._cache_dir), scores)
    assert not prefetch_reranker(vectors, LocalReranker("custom", scores._cache_dir))
    assert not prefetch_reranker(LocalEmbedder(), LocalReranker())
    assert not prefetch_reranker(LocalEmbedder(cache_dir=tmp_path), scores)
    assert not prefetch_reranker(_Vectors(), scores)
    assert not prefetch_reranker(vectors, _Scores())
    (snapshot / "test.bin").write_bytes(b"")
    assert not prefetch_reranker(vectors, scores)
    assert not scores.is_loaded and scores._prefetch is None


def test_cached_model_load_never_retries_online_or_repairs_after_a_race(models, monkeypatch):
    from fastembed.rerank import cross_encoder
    from huggingface_hub import constants

    vectors, scores, snapshot = models
    monkeypatch.setattr(constants, "HF_HUB_OFFLINE", False)
    attempts, repairs = [], []

    def runtime(**kwargs):
        attempts.append(kwargs)
        if len(attempts) < 3:
            raise RuntimeError("synthetic runtime failure")
        return _Scores()

    monkeypatch.setattr(cross_encoder, "TextCrossEncoder", runtime)
    monkeypatch.setattr(scores, "_repair_truncated_cache", repairs.append)
    with scores._lock:
        assert prefetch_reranker(vectors, scores)
        worker = scores._prefetch
        (snapshot / "test.bin").unlink()
    worker.join(4)
    assert not worker.is_alive() and attempts == repairs == []
    (snapshot / "test.bin").write_bytes(b"x")
    with scores._lock:
        assert prefetch_reranker(vectors, scores)
        worker = scores._prefetch
    worker.join(4)
    assert len(attempts) == 1 and not scores.is_loaded and scores._prefetch is None
    with pytest.raises(RuntimeError, match="synthetic runtime failure"):
        scores.score("财政", ["甲"])
    assert scores.score("财政", ["乙"]) == [0.5]
    assert repairs == []
    assert all(a["local_files_only"] and a["specific_model_path"] == str(snapshot) for a in attempts)


def test_loading_progress_reentry_does_not_create_duplicate_sessions(models, monkeypatch):
    vectors, scores, _ = models
    calls = []

    def feedback(evt):
        if evt["event"] == "model_loading":
            vectors.embed_query("内层")
        if evt["event"] == "model_loaded":
            vectors.unload()
        if evt["event"] == "reranker_loading":
            scores.score("内层", ["记录"])
        if evt["event"] == "reranker_loaded":
            scores.unload()

    monkeypatch.setattr(embedder, "_Qwen3OnnxBackend", lambda path: calls.append("q") or _Vectors())
    monkeypatch.setattr(scores, "_load_backend", lambda **kw: calls.append("b") or _Scores())
    vectors.embed_query("外层", progress_cb=feedback)
    scores.score("外层", ["材料"], progress_cb=feedback)
    assert calls == ["q", "b"]
    assert not vectors.is_loaded and not scores.is_loaded
    assert vectors._timer is scores._timer is None


@pytest.mark.parametrize("kb", ["theory", "primary"])
def test_indexed_search_prefetches_only_when_dense_and_reranked(kb, tmp_path, models, monkeypatch):
    from contextlib import closing

    from paper_rag import model_loading
    from paper_rag.config import load_config
    from paper_rag.indexer import DualKnowledgeEngine
    from tests.test_rag_pipeline import _write_test_config

    vectors, scores, _ = models
    cfg = load_config(_write_test_config(tmp_path, model_cache_dir=vectors._cache_dir))
    calls = []

    class Backend(_Vectors):
        def __init__(self, cache_dir):
            pass

    def record(*args):
        calls.append(prefetch_reranker(*args))

    monkeypatch.setattr(embedder, "_Qwen3OnnxBackend", Backend)
    monkeypatch.setattr(scores, "_load_backend", lambda **kwargs: _Scores())
    monkeypatch.setattr(model_loading, "prefetch_reranker", record)
    with closing(DualKnowledgeEngine(cfg, embedder=vectors, reranker=scores)) as engine:
        folder = cfg.primary_dir / "甲" if kb == "primary" else cfg.theory_dir
        folder.mkdir(exist_ok=True)
        search = getattr(engine, "search_" + kb)
        scope = {"project": "甲"} if kb == "primary" else {}
        assert not search("空库", rerank=True, **scope)
        assert calls == [] and not scores.is_loaded
        (folder / "记录.md").write_text("七月巡查记录。晴河站尚未完成东侧检修。", encoding="utf-8")
        assert not getattr(engine, "sync_" + kb)().errors
        vectors.unload()
        assert search("巡查", mode="keyword", rerank=False, **scope)
        assert not vectors.is_loaded and not scores.is_loaded
        assert search("晴河", mode="hybrid", rerank=False, **scope)
        assert not search("缺件", doc_filter="不匹配", rerank=True, **scope)
        assert not search("空范围", source_keys=set(), rerank=True, **scope)
        assert not search("限定", exact_phrase="未出现的原句", rerank=True, **scope)
        assert calls == [] and not scores.is_loaded
        vectors.unload()
        hits = search("七月检修", mode="hybrid", rerank=True, **scope)
        assert calls == [True]
        assert hits[0].rerank_score == 0.5
        assert vectors.is_loaded and scores.is_loaded
        scores.unload()
        hits = search("七月检修", mode="hybrid", rerank=True, **scope)
        assert calls == [True] and not scores.is_loaded
        assert hits[0].rerank_score == 0.5
        assert search("东侧检修", mode="semantic", rerank=True, **scope)
        assert calls == [True, True]
