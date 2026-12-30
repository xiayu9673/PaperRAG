"""Inspect the default offline model artifacts without loading ONNX Runtime."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

QWEN3_ONNX_REPO = "onnx-community/Qwen3-Embedding-0.6B-ONNX"
QWEN3_ONNX_REVISION = "c25a394dd583836952667c12f008335071b3f43d"
QWEN3_FILES = {
    "config.json": 1576,
    "tokenizer.json": 11423705,
    "onnx/model_int8.onnx": 613527539,
}

BGE_ONNX_REPO = "onnx-community/bge-reranker-v2-m3-ONNX"
BGE_MODEL_NAME = "BAAI/bge-reranker-v2-m3-int8"
BGE_FILES = {
    "config.json": 848,
    "tokenizer.json": 17082900,
    "tokenizer_config.json": 1203,
    "special_tokens_map.json": 964,
    "onnx/model_int8.onnx": 570727094,
}


def invalid_model_files(directory: Path, expected_sizes: dict[str, int]) -> list[str]:
    invalid = []
    for file_name, expected_size in expected_sizes.items():
        path = directory / file_name
        try:
            if path.is_file() and path.stat().st_size == expected_size:
                continue
        except OSError:
            pass
        invalid.append(file_name)
    return invalid


def fastembed_cache_dir(cache_dir: Path) -> Path:
    sub = cache_dir / "fastembed"
    return sub if sub.exists() or cache_dir.name == ".cache" else cache_dir


def bge_cache_files(cache_dir: Path) -> tuple[Path, dict[str, int]] | None:
    repo_path = cache_dir / f"models--{BGE_ONNX_REPO.replace('/', '--')}"
    try:
        revision = (repo_path / "refs" / "main").read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None
    if re.fullmatch(r"[0-9a-f]{40}", revision) is None:
        return None

    snapshot = repo_path / "snapshots" / revision
    try:
        raw = json.loads((repo_path / "files_metadata.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    # FastEmbed writes platform-specific path separators, including on Windows.
    metadata = (
        {key.replace("\\", "/"): value for key, value in raw.items()}
        if isinstance(raw, dict)
        else {}
    )
    expected = dict(BGE_FILES)
    for file_name in expected:
        entry = metadata.get(f"snapshots/{revision}/{file_name}")
        size = entry.get("size") if isinstance(entry, dict) else None
        if type(size) is int and size > 0:
            expected[file_name] = size
    return snapshot, expected


def distribution_model_files(root: Path) -> list[tuple[Path, str]]:
    """Only the two runtime models and a strictly formatted snapshot pointer."""
    cache = root / "knowledge_base" / ".cache"
    repo = cache / "fastembed" / ("models--" + BGE_ONNX_REPO.replace("/", "--"))
    ref = repo / "refs/main"
    qwen = cache / "qwen3-onnx"
    if cache.resolve() != cache or ref.resolve() != ref or not ref.is_file():
        raise RuntimeError("请检查离线模型目录及版本文件。")
    raw = ref.read_bytes()
    if not re.fullmatch(rb"[a-f0-9]{40}(?:\r?\n)?", raw):
        raise RuntimeError("离线模型的版本文件不正确。")
    snapshot = repo / "snapshots" / raw.decode("ascii").strip()
    files = [(ref, ref.relative_to(root).as_posix())]
    for directory, specs in ((qwen, QWEN3_FILES), (snapshot, BGE_FILES)):
        for name, size in specs.items():
            path = directory / name
            actual = path.resolve(strict=True)
            # Hugging Face snapshots may point to a blob within this model.
            blob = directory == snapshot and actual.parent == repo / "blobs"
            if (actual != path and not blob) or not actual.is_file() or actual.stat().st_size != size:
                raise RuntimeError("离线模型资源不匹配，请核对版本和文件。")
            files.append((actual, path.relative_to(root).as_posix()))
    return files


def default_cache_status(cache_dir: Path) -> dict[str, bool]:
    snapshot = bge_cache_files(fastembed_cache_dir(cache_dir))
    return {
        "qwen": any(
            not invalid_model_files(directory, QWEN3_FILES)
            for directory in (cache_dir, cache_dir / "qwen3-onnx")
        ),
        "bge": snapshot is not None and not invalid_model_files(*snapshot),
    }


if __name__ == "__main__":
    # Support both `python -m paper_rag.model_cache` and direct script execution (e.g. Windows preflight).
    if not __package__:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from paper_rag.config import load_config

    cfg = load_config(sys.argv[1] if len(sys.argv) > 1 else None)
    status = default_cache_status(cfg.model_cache_dir)
    status["qwen"] &= cfg.embedding.model_name.lower() == "qwen/qwen3-embedding-0.6b"
    status["bge"] &= cfg.reranker.model_name.lower() == BGE_MODEL_NAME.lower()
    print(json.dumps({**status, "config_path": str(cfg.config_path)}))
