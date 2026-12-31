"""Start one local BGE load while a ranked search computes its query vector."""

from __future__ import annotations

import threading

from paper_rag.embedder import DEFAULT_QWEN3_MODEL, EmbedderProtocol, LocalEmbedder
from paper_rag.model_cache import default_cache_status
from paper_rag.reranker import DEFAULT_RERANKER_MODEL, LocalReranker, RerankerProtocol


def _load_cached(model: LocalReranker) -> None:
    with model._lock:
        # unload() can invalidate a scheduled worker before it starts. An
        # ordinary score() may also win the race and load the model first.
        if model._prefetch is not threading.current_thread():
            return
        try:
            if not model.is_loaded:
                model._ensure_loaded(cached_only=True)
        except Exception:
            # No query, callbacks or exception frames live on the worker.
            # A foreground score will retry and report any persistent error.
            pass
        finally:
            model._prefetch = None


def prefetch_reranker(embedder: EmbedderProtocol, reranker: RerankerProtocol) -> bool:
    """Called only on a dense query cache miss with eligible rerank candidates.

    Keep custom backends on their own load path. Never wait for a running
    score or a different request's prefetch just to begin embedding.
    """
    if (
        type(embedder) is not LocalEmbedder
        or type(reranker) is not LocalReranker
        or embedder.model_name != DEFAULT_QWEN3_MODEL
        or reranker.model_name != DEFAULT_RERANKER_MODEL
        or reranker.is_loaded
        or reranker._cache_dir is None
        or embedder._cache_dir != reranker._cache_dir
    ):
        return False
    if not reranker._lock.acquire(blocking=False):
        return False
    try:
        if (
            reranker.is_loaded
            or reranker._prefetch is not None
            or not all(default_cache_status(reranker._cache_dir).values())
        ):
            return False
        worker = threading.Thread(target=_load_cached, args=(reranker,), name="BGE-local-load", daemon=True)
        reranker._prefetch = worker
        try:
            worker.start()
        except RuntimeError:  # Thread limit or interpreter shutdown
            reranker._prefetch = None
            return False
        return True
    finally:
        reranker._lock.release()
