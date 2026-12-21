import json
from pathlib import Path, PureWindowsPath

from paper_rag import embedder, model_cache
from paper_rag.reranker import LocalReranker


def test_truncated_qwen_cache_is_repaired(tmp_path, monkeypatch):
    sizes = {"config.json": 2, "tokenizer.json": 3, "onnx/model_int8.onnx": 4}
    monkeypatch.setattr(model_cache, "QWEN3_FILES", sizes)
    monkeypatch.setattr(embedder, "QWEN3_FILES", sizes)
    cache = tmp_path / ".cache"
    model = cache / "qwen3-onnx"
    (model / "onnx").mkdir(parents=True)
    (model / "config.json").write_bytes(b"{}")
    (model / "onnx/model_int8.onnx").write_bytes(b"x")
    assert model_cache.default_cache_status(cache) == {"qwen": False, "bge": False}

    downloads = []

    def download(repo, name, *, revision, local_dir, endpoint, force_download):
        assert repo == model_cache.QWEN3_ONNX_REPO
        assert revision == model_cache.QWEN3_ONNX_REVISION
        downloads.append((name, force_download))
        (Path(local_dir) / name).write_bytes(b"x" * sizes[name])

    assert embedder._Qwen3OnnxBackend._resolve_or_download(cache, download) == model
    assert downloads == [("tokenizer.json", False), ("onnx/model_int8.onnx", True)]
    assert model_cache.default_cache_status(cache)["qwen"]


def test_truncated_bge_snapshot_uses_metadata_and_forces_download(tmp_path, monkeypatch):
    import huggingface_hub
    from huggingface_hub import constants

    monkeypatch.setattr(model_cache, "BGE_FILES", {"onnx/model_int8.onnx": 2})
    monkeypatch.setattr(constants, "HF_HUB_OFFLINE", False)
    cache = tmp_path / ".cache"
    fastembed = cache / "fastembed"
    repo = fastembed / "models--onnx-community--bge-reranker-v2-m3-ONNX"
    revision = "1" * 40
    snapshot = repo / "snapshots" / revision
    (repo / "refs").mkdir(parents=True)
    (repo / "refs/main").write_text(revision, encoding="ascii")
    (snapshot / "onnx").mkdir(parents=True)
    model = snapshot / "onnx/model_int8.onnx"
    model.write_bytes(b"x")
    metadata = {str(PureWindowsPath("snapshots", revision, "onnx", "model_int8.onnx")): {"size": 4}}
    (repo / "files_metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    assert not model_cache.default_cache_status(cache)["bge"]

    def download(repo_name, file_name, **kwargs):
        assert repo_name == model_cache.BGE_ONNX_REPO and file_name == "onnx/model_int8.onnx"
        assert kwargs["revision"] == revision and kwargs["force_download"] is True
        staging = Path(kwargs["local_dir"])
        assert staging.parent == fastembed
        assert model.read_bytes() == b"x"
        recovered = staging / "model_int8.onnx"
        recovered.write_bytes(b"xxxx")
        return str(recovered)

    monkeypatch.setattr(huggingface_hub, "hf_hub_download", download)
    LocalReranker(cache_dir=cache)._repair_truncated_cache(fastembed)
    assert model_cache.default_cache_status(cache)["bge"]


def test_recommended_onnx_threads_apple_silicon_and_other_platforms():
    fn = embedder._recommended_onnx_threads
    # Apple Silicon (darwin + arm64): leave 2 cores for OS/UI, cap at 8
    assert fn(10, system="darwin", machine="arm64") == 8
    assert fn(8, system="darwin", machine="arm64") == 6
    assert fn(14, system="darwin", machine="arm64") == 8
    assert fn(4, system="darwin", machine="arm64") == 4
    assert fn(2, system="darwin", machine="arm64") == 2
    assert fn(0, system="darwin", machine="arm64") == 0
    # Non-Apple-Silicon platforms keep ORT auto physical-core detection (0)
    assert fn(16, system="win32", machine="AMD64") == 0
    assert fn(16, system="linux", machine="x86_64") == 0
    assert fn(12, system="darwin", machine="x86_64") == 0
