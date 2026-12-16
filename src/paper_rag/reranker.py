"""Local offline ONNX Cross-Encoder Reranker with lazy loading and idle unload."""

from __future__ import annotations

import gc
import math
import os
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable, Protocol

from paper_rag.embedder import _redirect_stdout_to_stderr
from paper_rag.feedback import validate_query
from paper_rag.model_cache import (
    BGE_MODEL_NAME,
    BGE_ONNX_REPO,
    bge_cache_files,
    fastembed_cache_dir,
    invalid_model_files,
)

DEFAULT_RERANKER_MODEL = BGE_MODEL_NAME


class RerankerProtocol(Protocol):
    @property
    def model_name(self) -> str: ...

    @property
    def is_loaded(self) -> bool: ...

    def score(self, query: str, documents: list[str]) -> list[float]: ...


def _sigmoid(x: float) -> float:
    clamped = max(-30.0, min(30.0, float(x)))
    return 1.0 / (1.0 + math.exp(-clamped))


class LocalReranker:
    """FastEmbed ONNX Cross-Encoder reranker with lazy load and 15-min idle unload."""

    def __init__(
        self,
        model_name: str = DEFAULT_RERANKER_MODEL,
        cache_dir: Path | None = None,
        idle_unload_seconds: int = 900,
    ) -> None:
        self._model_name = model_name
        self._cache_dir = cache_dir
        self._idle_unload_seconds = max(0, int(idle_unload_seconds))
        self._lock = threading.RLock()
        self._model = None
        self._last_used_at: float = 0.0
        self._timer: threading.Timer | None = None

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    def _resolve_cache_dir(self) -> str | None:
        if self._cache_dir is None:
            return None
        cache_dir = fastembed_cache_dir(self._cache_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
        return str(cache_dir)

    def _repair_truncated_cache(self, cache_dir: Path) -> None:
        from huggingface_hub import constants as hf_constants

        snapshot = bge_cache_files(cache_dir)
        if snapshot is None:
            if hf_constants.HF_HUB_OFFLINE:
                raise RuntimeError(
                    "BGE 重排模型本地缓存缺失，且当前处于离线模式（HF_HUB_OFFLINE=1），"
                    "请联网运行预热/安装程序下载模型，或在配置中关闭重排器。"
                )
            return
        directory, sizes = snapshot
        invalid = invalid_model_files(directory, sizes)
        if not invalid:
            return
        if hf_constants.HF_HUB_OFFLINE:
            raise RuntimeError(
                "BGE 重排模型缓存不完整，且当前处于离线模式（HF_HUB_OFFLINE=1），"
                "请联网重新运行安装程序或预热模型。"
            )
        truncated = [
            file_name
            for file_name in invalid
            if (directory / file_name).is_file()
        ]
        if not truncated:
            return
        from huggingface_hub import hf_hub_download

        # A copied Windows snapshot can contain ordinary files, not cache symlinks.
        # Download to a staging directory so a valid blob replaces the damaged copy.
        with TemporaryDirectory(prefix=".paper-rag-repair-", dir=cache_dir) as staging:
            for file_name in truncated:
                downloaded = Path(hf_hub_download(
                    BGE_ONNX_REPO,
                    file_name,
                    revision=directory.name,
                    local_dir=staging,
                    force_download=True,
                ))
                if downloaded.stat().st_size != sizes[file_name]:
                    raise RuntimeError(f"BGE 模型文件下载不完整：{file_name}")
                downloaded.replace(directory / file_name)

    def _schedule_idle_check(self) -> None:
        if self._idle_unload_seconds <= 0:
            return
        if self._timer is not None:
            self._timer.cancel()
        timer = threading.Timer(self._idle_unload_seconds, self._maybe_unload)
        timer.daemon = True
        timer.start()
        self._timer = timer

    def _maybe_unload(self) -> None:
        with self._lock:
            if self._model is None or self._idle_unload_seconds <= 0:
                return
            elapsed = time.monotonic() - self._last_used_at
            threshold = max(0.0, self._idle_unload_seconds - 0.05)
            if elapsed >= threshold:
                self._model = None
                self._timer = None
                gc.collect()
            else:
                remaining = max(0.05, self._idle_unload_seconds - elapsed)
                timer = threading.Timer(remaining, self._maybe_unload)
                timer.daemon = True
                timer.start()
                self._timer = timer

    def update_idle_unload_seconds(self, seconds: int) -> None:
        """Update idle unload timeout and reschedule/cancel timer safely."""
        with self._lock:
            self._idle_unload_seconds = max(0, int(seconds))
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if self._model is not None and self._idle_unload_seconds > 0:
                self._schedule_idle_check()

    def unload(self) -> None:
        """Manually release the ONNX reranker from memory."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if self._model is not None:
                self._model = None
                gc.collect()

    def _ensure_loaded(
        self, progress_cb: Callable[[dict[str, Any]], None] | None = None
    ):
        with self._lock:
            if self._model is None:
                if progress_cb is not None:
                    progress_cb({"event": "reranker_loading", "model": self._model_name})
                os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
                os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
                os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
                with _redirect_stdout_to_stderr():
                    from fastembed.rerank.cross_encoder import TextCrossEncoder

                    kwargs: dict = {"model_name": self._model_name}
                    resolved_cache = self._resolve_cache_dir()
                    if resolved_cache is not None:
                        kwargs["cache_dir"] = resolved_cache
                        if self._model_name.lower() == DEFAULT_RERANKER_MODEL.lower():
                            self._repair_truncated_cache(Path(resolved_cache))
                    try:
                        self._model = TextCrossEncoder(**kwargs, local_files_only=True)
                    except Exception as exc:
                        from huggingface_hub import constants as hf_constants

                        if hf_constants.HF_HUB_OFFLINE:
                            raise RuntimeError(
                                f"重排模型 {self._model_name!r} 本地缓存缺失，且当前处于离线模式（HF_HUB_OFFLINE=1），"
                                "请联网运行预热/安装程序下载模型，或在配置中关闭重排器。"
                            ) from exc
                        self._model = TextCrossEncoder(**kwargs, local_files_only=False)
                if progress_cb is not None:
                    progress_cb({"event": "reranker_loaded", "model": self._model_name})
            self._last_used_at = time.monotonic()
            self._schedule_idle_check()
            return self._model

    def warmup(self) -> bool:
        """Download (if needed) and load the reranker model."""
        scores = self.score(
            "制度缝隙与基层治理",
            ["基层行动者利用制度缝隙进行策略性变通。", "今天天气不错。"],
        )
        return len(scores) == 2

    def score(
        self,
        query: str,
        documents: list[str],
        batch_size: int = 8,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> list[float]:
        if not documents:
            return []
        validate_query(query)
        bs = max(1, int(batch_size))
        total = len(documents)
        with self._lock:
            model = self._ensure_loaded(progress_cb=progress_cb)
            raw_scores: list[float] = []
            with _redirect_stdout_to_stderr():
                for start in range(0, total, bs):
                    sub = documents[start : start + bs]
                    raw_scores.extend(list(model.rerank(query, sub, batch_size=bs)))
                    if progress_cb is not None:
                        progress_cb(
                            {
                                "event": "reranking",
                                "done": min(start + bs, total),
                                "total": total,
                            }
                        )
            self._last_used_at = time.monotonic()
            self._schedule_idle_check()
            return [_sigmoid(s) for s in raw_scores]
