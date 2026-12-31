"""Local offline ONNX embedding engine with lazy loading, stdout safety, and idle unload.

Supports:
1. Qwen3-Embedding-0.6B INT8 ONNX (`onnx-community/Qwen3-Embedding-0.6B-ONNX`,
   1024-dim, 32K context, Apache 2.0, zero PyTorch).
2. FastEmbed models (e.g. `jinaai/jina-embeddings-v2-base-zh`, `BAAI/bge-small-zh-v1.5`).
"""

from __future__ import annotations

import contextlib
import gc
import os
import platform
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Protocol

import numpy as np

from paper_rag.feedback import validate_query
from paper_rag.model_cache import (
    QWEN3_FILES,
    QWEN3_ONNX_REPO,
    QWEN3_ONNX_REVISION,
    invalid_model_files,
)

DEFAULT_QWEN3_MODEL = "Qwen/Qwen3-Embedding-0.6B"
QWEN3_TASK_INSTRUCTION = (
    "Given a web search query, retrieve relevant passages that answer the query"
)
QWEN3_EOS_ID = 151643
QWEN3_NUM_LAYERS = 28
QWEN3_NUM_KV_HEADS = 8
QWEN3_HEAD_DIM = 128
QWEN3_MAX_LENGTH = 4096


class EmbedderProtocol(Protocol):
    @property
    def model_name(self) -> str: ...

    @property
    def is_loaded(self) -> bool: ...

    def embed_documents(self, texts: list[str]) -> np.ndarray: ...

    def embed_query(self, query: str) -> np.ndarray: ...


_STDOUT_REDIRECT_LOCK = threading.Lock()
_STDOUT_REDIRECT_COUNT = 0
_STDOUT_ORIG: Any = None


@contextlib.contextmanager
def _redirect_stdout_to_stderr():
    """Thread-safe refcounted stdout->stderr redirection for MCP stdio safety."""
    global _STDOUT_REDIRECT_COUNT, _STDOUT_ORIG
    with _STDOUT_REDIRECT_LOCK:
        if _STDOUT_REDIRECT_COUNT == 0:
            _STDOUT_ORIG = sys.stdout
            sys.stdout = sys.stderr
        _STDOUT_REDIRECT_COUNT += 1
    try:
        yield
    finally:
        with _STDOUT_REDIRECT_LOCK:
            _STDOUT_REDIRECT_COUNT = max(0, _STDOUT_REDIRECT_COUNT - 1)
            if _STDOUT_REDIRECT_COUNT == 0 and _STDOUT_ORIG is not None:
                sys.stdout = _STDOUT_ORIG
                _STDOUT_ORIG = None


def _recommended_onnx_threads(
    cpu_count: int | None = None,
    *,
    system: str | None = None,
    machine: str | None = None,
) -> int:
    """Return optimal intra-op thread count for Qwen3 INT8 ONNX inference.

    On Apple Silicon (no SMT/HyperThreading), ORT's default `0` under-allocates
    threads (e.g. 5 threads on 10-core M4). Using up to 8 threads while leaving
    2 cores for UI/OS improves throughput by ~13% with zero vector drift.
    On x86/Windows/Linux, return `0` so ORT auto-detects physical cores cleanly.
    """
    plat = sys.platform if system is None else system
    arch = (platform.machine() if machine is None else machine).lower()
    if plat != "darwin" or arch not in {"arm64", "aarch64"}:
        return 0
    cpus = os.cpu_count() if cpu_count is None else cpu_count
    if not cpus or cpus <= 0:
        return 0
    if cpus <= 4:
        return int(cpus)
    return min(8, max(4, int(cpus) - 2))


def _normalize_rows(mat: np.ndarray) -> np.ndarray:
    arr = np.asarray(mat, dtype=np.float32)
    if arr.ndim == 1:
        norm = float(np.linalg.norm(arr))
        return arr / norm if norm > 1e-12 else arr
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    norms = np.where(norms > 1e-12, norms, 1.0)
    return arr / norms


class _Qwen3OnnxBackend:
    """Zero-PyTorch ONNX Runtime backend for Qwen3-Embedding-0.6B (INT8)."""

    def __init__(self, cache_dir: Path | None, *, cached_only: bool = False) -> None:
        import onnxruntime as ort
        from huggingface_hub import hf_hub_download
        from tokenizers import Tokenizer

        if cached_only:
            if cache_dir is None:
                raise FileNotFoundError("No local cache")
            model_dir = next((p for p in (cache_dir, cache_dir / "qwen3-onnx") if self._has_all_files(p)), None)
            if model_dir is None:
                raise FileNotFoundError("No cached local model")
        else:
            model_dir = self._resolve_or_download(cache_dir, hf_hub_download)
        tok_path = model_dir / "tokenizer.json"
        onnx_path = model_dir / "onnx" / "model_int8.onnx"

        self._tokenizer = Tokenizer.from_file(str(tok_path))
        self._tokenizer.no_truncation()
        self._tokenizer.no_padding()

        sess_opts = ort.SessionOptions()
        sess_opts.log_severity_level = 3
        sess_opts.inter_op_num_threads = 1
        intra_threads = _recommended_onnx_threads()
        if intra_threads > 0:
            sess_opts.intra_op_num_threads = intra_threads
        # Keep CPUExecutionProvider: CoreML EP fails at runtime on 0-length
        # `past_key_values` inputs ({B, 8, 0, 128}) and fragments INT8 graphs.
        self._session = ort.InferenceSession(
            str(onnx_path), sess_options=sess_opts, providers=["CPUExecutionProvider"]
        )

    @staticmethod
    def _has_all_files(root: Path) -> bool:
        return not invalid_model_files(root, QWEN3_FILES)

    @classmethod
    def _resolve_or_download(cls, cache_dir: Path | None, hf_hub_download) -> Path:
        candidates: list[Path] = []
        if cache_dir is not None:
            candidates.append(cache_dir)
            candidates.append(cache_dir / "qwen3-onnx")

        for cand in candidates:
            if cls._has_all_files(cand):
                return cand

        target_dir = (
            cache_dir / "qwen3-onnx"
            if cache_dir is not None
            else Path.home() / ".cache" / "paper-rag" / "qwen3-onnx"
        )
        target_dir.mkdir(parents=True, exist_ok=True)
        endpoint = os.environ.get("HF_ENDPOINT") or None
        for fn in invalid_model_files(target_dir, QWEN3_FILES):
            hf_hub_download(
                QWEN3_ONNX_REPO,
                fn,
                revision=QWEN3_ONNX_REVISION,
                local_dir=str(target_dir),
                endpoint=endpoint,
                force_download=(target_dir / fn).is_file(),
            )
        if not cls._has_all_files(target_dir):
            raise RuntimeError("Qwen3 模型文件不完整，请重新运行安装程序。")
        return target_dir

    def _encode_batch(self, texts: list[str]) -> np.ndarray:
        encoded_ids: list[list[int]] = []
        for text in texts:
            enc = self._tokenizer.encode(text)
            ids = list(enc.ids)
            if len(ids) > QWEN3_MAX_LENGTH - 1:
                ids = ids[: QWEN3_MAX_LENGTH - 1]
            if not ids or ids[-1] != QWEN3_EOS_ID:
                ids.append(QWEN3_EOS_ID)
            encoded_ids.append(ids)

        batch_size = len(encoded_ids)
        max_len = max(len(x) for x in encoded_ids)

        input_ids = np.full((batch_size, max_len), QWEN3_EOS_ID, dtype=np.int64)
        attention_mask = np.zeros((batch_size, max_len), dtype=np.int64)

        # Left-pad batch so the real EOS token always lands at index -1
        for i, ids in enumerate(encoded_ids):
            seq_len = len(ids)
            start = max_len - seq_len
            input_ids[i, start:] = ids
            attention_mask[i, start:] = 1

        position_ids = np.maximum(np.cumsum(attention_mask, axis=1) - 1, 0).astype(
            np.int64
        )
        empty_kv = np.zeros(
            (batch_size, QWEN3_NUM_KV_HEADS, 0, QWEN3_HEAD_DIM), dtype=np.float32
        )

        feeds: dict[str, np.ndarray] = {
            "input_ids": input_ids,
            "attention_mask": attention_mask,
            "position_ids": position_ids,
        }
        for layer in range(QWEN3_NUM_LAYERS):
            feeds[f"past_key_values.{layer}.key"] = empty_kv
            feeds[f"past_key_values.{layer}.value"] = empty_kv

        (last_hidden,) = self._session.run(["last_hidden_state"], feeds)
        pooled = np.asarray(last_hidden[:, -1, :], dtype=np.float32)
        return _normalize_rows(pooled)

    def embed(
        self,
        texts: list[str],
        batch_size: int = 8,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> list[np.ndarray]:
        bs = max(1, min(int(batch_size), 8))
        total = len(texts)
        out: list[np.ndarray] = []
        for start in range(0, total, bs):
            vecs = self._encode_batch(texts[start : start + bs])
            for row in vecs:
                out.append(row)
            if progress_cb is not None:
                progress_cb(
                    {
                        "event": "embedding",
                        "done": min(start + bs, total),
                        "total": total,
                    }
                )
        return out


class LocalEmbedder:
    """Offline ONNX embedder optimized for 16GB macOS multi-client MCP usage."""

    def __init__(
        self,
        model_name: str = DEFAULT_QWEN3_MODEL,
        cache_dir: Path | None = None,
        idle_unload_seconds: int = 900,
    ) -> None:
        self._model_name = model_name
        self._cache_dir = cache_dir
        self._idle_unload_seconds = max(0, int(idle_unload_seconds))
        self._lock = threading.RLock()
        self._priority = threading.Condition()
        self._page_writers = 0
        self._model = None
        self._dim: int | None = None
        self._last_used_at: float = 0.0
        self._timer: threading.Timer | None = None

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    @property
    def dim(self) -> int | None:
        return self._dim

    def _is_qwen3(self) -> bool:
        return "qwen3-embedding" in self._model_name.lower()

    def _uses_e5_prefix(self) -> bool:
        return "e5-" in self._model_name.lower() or "/e5" in self._model_name.lower()

    def _schedule_idle_check(self) -> None:
        if self._model is None or self._idle_unload_seconds <= 0:
            return
        if self._timer is not None:
            # The timer consults _last_used_at and reschedules itself. Avoid
            # starting a new thread for every eight passages in a large book.
            return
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
        """Manually release the ONNX model from memory."""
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
            notify = progress_cb if self._model is None else None
            if notify is not None:
                notify({"event": "model_loading", "model": self._model_name})
            # Recheck after feedback: it can re-enter a search on this RLock.
            if self._model is None:
                os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
                os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
                os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
                with _redirect_stdout_to_stderr():
                    if self._is_qwen3():
                        self._model = _Qwen3OnnxBackend(self._cache_dir)
                    else:
                        from fastembed import TextEmbedding

                        kwargs: dict = {"model_name": self._model_name}
                        if self._cache_dir is not None:
                            fe_sub = self._cache_dir / "fastembed"
                            kwargs["cache_dir"] = (
                                str(fe_sub) if fe_sub.exists() else str(self._cache_dir)
                            )
                        try:
                            self._model = TextEmbedding(**kwargs, local_files_only=True)
                        except Exception:
                            self._model = TextEmbedding(**kwargs, local_files_only=False)
            model = self._model
            self._last_used_at = time.monotonic()
            self._schedule_idle_check()
            if notify is not None:
                notify({"event": "model_loaded", "model": self._model_name})
            return model

    def warmup(self) -> int:
        """Download (if needed) and load the model, returning vector dimensionality."""
        vec = self.embed_query("学术知识库初始化测试 academic knowledge base warmup")
        return int(vec.shape[0])

    def cached_code_vectors(self, texts: list[str]) -> np.ndarray:
        """Explicit offline-only use. Never invoke a downloader on cache miss."""
        with self._lock:
            if not self._is_qwen3():
                raise FileNotFoundError("Offline code matching requires the local Qwen model")
            try:
                if self._model is None:
                    self._model = _Qwen3OnnxBackend(self._cache_dir, cached_only=True)
                return self.embed_documents(texts)
            except (FileNotFoundError, MemoryError):
                raise
            except Exception as exc:
                # Tokenizers and ONNX have their own exceptions for corrupt caches.
                raise RuntimeError("Local semantic matching unavailable") from exc

    def _prepare_passages(self, texts: Iterable[str]) -> list[str]:
        if self._uses_e5_prefix():
            return [f"passage: {t}" for t in texts]
        return list(texts)

    def _prepare_query(self, query: str) -> str:
        if self._is_qwen3():
            return f"Instruct: {QWEN3_TASK_INSTRUCTION}\nQuery:{query}"
        if self._uses_e5_prefix():
            return f"query: {query}"
        return query

    def embed_index(self, texts, progress_cb=None):
        """Yield the shared model between native batches without changing their boundaries."""
        if len(texts) <= 8:
            return self.embed_documents(texts, progress_cb=progress_cb)
        parts = []
        for start in range(0, len(texts), 8):
            def report(evt, offset=start):
                if evt.get("event") == "embedding":
                    evt = dict(evt, done=offset + evt["done"], total=len(texts))
                progress_cb(evt)

            with self._priority:
                self._priority.wait_for(lambda: not self._page_writers)
            parts.append(self.embed_documents(texts[start:start + 8], progress_cb=report if progress_cb else None))
        return np.vstack(parts)

    def embed_page_edits(self, texts, progress):
        with self._priority:
            self._page_writers += 1
        try:
            if not self._lock.acquire(blocking=False):
                progress("queued", "正在等待本机检索模型完成当前小批次")
                self._lock.acquire()
            try:
                progress("embedding", "正在生成补扫页的检索向量")
                def report(evt):
                    if evt.get("event") == "embedding":
                        progress("embedding", f"正在生成补扫页的检索向量 · {evt['done']}/{evt['total']} 片段")

                return self.embed_documents(texts, progress_cb=report)
            finally:
                self._lock.release()
        finally:
            with self._priority:
                self._page_writers -= 1
                self._priority.notify_all()

    def embed_documents(
        self,
        texts: list[str],
        batch_size: int = 8,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> np.ndarray:
        if not texts:
            dim = self._dim or 0
            return np.zeros((0, dim), dtype=np.float32)

        with self._lock:
            model = self._ensure_loaded(progress_cb=progress_cb)
            prepared = self._prepare_passages(texts)
            total = len(prepared)
            bs = max(1, int(batch_size))
            with _redirect_stdout_to_stderr():
                if isinstance(model, _Qwen3OnnxBackend):
                    vecs = model.embed(
                        prepared, batch_size=bs, progress_cb=progress_cb
                    )
                else:
                    vecs = []
                    for idx, vec in enumerate(model.embed(prepared, batch_size=bs), 1):
                        vecs.append(vec)
                        if progress_cb is not None and (idx % bs == 0 or idx == total):
                            progress_cb(
                                {"event": "embedding", "done": idx, "total": total}
                            )
            mat = _normalize_rows(np.vstack(vecs))
            self._dim = int(mat.shape[1])
            self._last_used_at = time.monotonic()
            self._schedule_idle_check()
            return mat

    def embed_query(
        self,
        query: str,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> np.ndarray:
        validate_query(query)
        with self._lock:
            model = self._ensure_loaded(progress_cb=progress_cb)
            prepared = self._prepare_query(query)
            with _redirect_stdout_to_stderr():
                vecs = list(model.embed([prepared]))
            vec = _normalize_rows(np.asarray(vecs[0], dtype=np.float32))
            self._dim = int(vec.shape[0])
            self._last_used_at = time.monotonic()
            self._schedule_idle_check()
            return vec
