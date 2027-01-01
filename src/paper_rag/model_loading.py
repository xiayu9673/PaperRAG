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


def performance_status(engine):
    from .resources import memory_pressure

    cfg = engine.config
    saved = cfg.model_profile

    def info(model, settings):
        if hasattr(model, "residency"):
            return model.residency()
        return dict(loaded=bool(getattr(model, "is_loaded", False)), timeout=settings.idle_unload_seconds)

    return dict(
        ok=True,
        residency=saved.name,
        configured=[saved.original_embedding, saved.original_reranker],
        embedding=info(engine.embedder, cfg.embedding),
        reranker=info(engine.reranker, cfg.reranker),
        reranker_enabled=cfg.reranker.enabled,
        long_recall=cfg.retrieval.long_recall,
        memory_pressure=memory_pressure(),
        scope="studio",
    )


def manage(engine, request):
    """Studio process control. Profiles reload in other connections on their next request."""
    from .config import set_performance
    from .feedback import InputProblem
    from .resources import memory_pressure

    engine.reload_config_if_changed()
    op = request.get("action")
    if op == "save" and set(request) == {"action", "changes"}:
        set_performance(engine.config.config_path, request["changes"])
        engine.reload_config_if_changed()
        return dict(performance_status(engine), message="已保存。其他连接在下次读取配置时生效。")
    if set(request) != {"action"} or op not in ("warm", "release", "status"):
        raise InputProblem("请选择查看、预热、释放或保存。")
    if op == "status":
        return performance_status(engine)
    if op == "release":
        for model in (engine.embedder, engine.reranker):
            if hasattr(model, "unload"):
                model.unload()
        return dict(performance_status(engine), message="已释放本工作台的模型。其他助手进程不受影响。")
    if memory_pressure():
        raise InputProblem("本机内存紧张，未开始预热。请稍后重试，逐字查找仍可使用。")
    cache = default_cache_status(engine.config.model_cache_dir)
    notices = []
    if (
        type(engine.embedder) is LocalEmbedder
        and cache["qwen"]
        and engine.embedder.model_name == DEFAULT_QWEN3_MODEL
    ):
        try:
            engine.embedder.warm_cached()
            notices.append("向量模型已就绪")
        except Exception:  # native runtimes use distinct exceptions for a damaged cache
            notices.append("向量模型加载失败，请检查本机缓存")
    else:
        notices.append("未找到受支持的向量缓存，未下载")
    engine.reload_config_if_changed()
    if not engine.config.reranker.enabled:
        notices.append("精排已关闭，未加载精排模型")
    elif memory_pressure():
        notices.append("内存紧张，已跳过精排预热")
    elif (
        type(engine.reranker) is LocalReranker
        and cache["bge"]
        and engine.reranker.model_name == DEFAULT_RERANKER_MODEL
    ):
        try:
            engine.reranker._ensure_loaded(cached_only=True)
            notices.append("精排模型已就绪")
        except Exception:  # same policy, never retry against a downloader
            notices.append("精排模型加载失败，请检查本机缓存")
    else:
        notices.append("未找到受支持的精排缓存，未下载")
    return dict(performance_status(engine), message="。".join(notices) + "。")
