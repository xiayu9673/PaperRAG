"""Build clean, privacy-safe macOS distribution ZIPs (Lite or Full with offline models)."""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_ROOT = "PaperRAG_macOS_Lite"
FULL_ARCHIVE_ROOT = "PaperRAG_macOS_Full"

_SRC_DIR = PROJECT_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from paper_rag.model_cache import default_cache_status  # noqa: E402

if __package__:
    from .package_text import STARTER_PRIMARY_README, STARTER_THEORY_README, package_guide
else:  # Direct invocation from release.yml.
    from package_text import STARTER_PRIMARY_README, STARTER_THEORY_README, package_guide

DEFAULT_CONFIG_TOML = """# paper-rag 全局配置文件
# 相对路径均以本配置文件所在目录为基准；也可填写任意绝对路径（支持 ~）。

[paths]
theory_dir = "knowledge_base/theory"
primary_dir = "knowledge_base/primary"
index_dir = "knowledge_base/.index"
model_cache_dir = "knowledge_base/.cache"

[embedding]
model_name = "Qwen/Qwen3-Embedding-0.6B"
idle_unload_seconds = 900

[chunking.theory]
chunk_size = 750
chunk_overlap = 120

[chunking.primary]
chunk_size = 550
chunk_overlap = 100

[retrieval]
vector_weight = 0.65
bm25_weight = 0.35
rrf_k = 60

[reranker]
enabled = true
model_name = "BAAI/bge-reranker-v2-m3-int8"
candidate_multiplier = 3
idle_unload_seconds = 900

[parsing]
long_pdf_threshold_pages = 50
pdf_batch_pages = 30

[oxr]
base_url = "https://free-oxr.somark.cn"
api_key = ""
batch_pages = 20
timeout_seconds = 180

[llm]
provider = "deepseek"
base_url = "https://api.deepseek.com/v1"
api_key = ""
model = "deepseek-chat"
timeout_seconds = 120

[primary_projects]
# 可在此挂载外部论文工作区的一手资料目录（只读索引，不复制也不修改原文件）。
# 示例：
# village_2026 = "/Users/你的用户名/Documents/paper-village/02_fieldwork"
"""

README_MAC_TEST_TXT = package_guide("macOS", full=False)
README_MAC_FULL_TXT = package_guide("macOS", full=True)

_EXCLUDE_NAMES = {"__pycache__", ".DS_Store", ".git", ".venv", ".pytest_cache"}
_EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".log", ".vbs"}
_MODEL_EXCLUDE_DIRS = {".locks", ".cache", "blobs"}
_MODEL_EXCLUDE_SUFFIXES = {".log", ".tmp", ".incomplete", ".lock"}

_TOP_FILES = (
    "安装与体验指南.md",
    "README.md",
    "LICENSE",
    "USAGE.md",
    "pyproject.toml",
    "uv.lock",
)
_EXECUTABLES = ("install.sh", "双击安装.command")
_DIRS = ("src", "browser_extension")
_SCRIPTS = (
    "scripts/build_macos_app.py",
    "scripts/PaperRAGDesktop.m",
    "scripts/build_extension_icons.py",
    "scripts/package_for_sharing.py",
)
_KB_STARTER_READMES = (
    ("knowledge_base/theory/_README.md", STARTER_THEORY_README),
    ("knowledge_base/primary/_README.md", STARTER_PRIMARY_README),
)

_MODEL_WHITELIST_DIRS = (
    Path("knowledge_base/.cache/qwen3-onnx"),
    Path("knowledge_base/.cache/fastembed/models--onnx-community--bge-reranker-v2-m3-ONNX"),
)
_MODEL_OPTIONAL_FILES = (
    Path("knowledge_base/.cache/fastembed/CACHEDIR.TAG"),
)


def _sanitize_config_text(raw: str) -> str:
    """Strip personal mounts, API keys, and local user paths from a TOML config string."""
    out_lines: list[str] = []
    in_primary_projects = False
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_primary_projects = stripped == "[primary_projects]"
            out_lines.append(line)
            continue
        if in_primary_projects and stripped and not stripped.startswith("#"):
            continue
        sanitized = re.sub(r'^(\s*api_key\s*=\s*)(["\']).*\2', r'\1""', line)
        out_lines.append(re.sub(r"/Users/[^/\s\"']+", "/Users/你的用户名", sanitized))
    return "\n".join(out_lines) + "\n"


def _resolve_clean_config_toml(root: Path) -> str:
    """Build the example template without ever reading the user's live configuration."""
    example_cfg = root / "config.example.toml"
    if example_cfg.is_file():
        return _sanitize_config_text(example_cfg.read_text(encoding="utf-8"))
    return DEFAULT_CONFIG_TOML


def _iter_dir_files(base_dir: Path) -> list[Path]:
    files: list[Path] = []
    if not base_dir.is_dir():
        return files
    for p in sorted(base_dir.rglob("*")):
        if not p.is_file():
            continue
        rel_parts = p.relative_to(base_dir).parts
        if any(part in _EXCLUDE_NAMES or part.endswith(".egg-info") for part in rel_parts):
            continue
        if p.name in _EXCLUDE_NAMES or p.suffix.lower() in _EXCLUDE_SUFFIXES:
            continue
        files.append(p)
    return files


def _iter_model_files(root: Path) -> list[tuple[Path, str]]:
    """Collect whitelisted offline model files (excluding blobs/, .locks/, user caches)."""
    items: list[tuple[Path, str]] = []
    for rel_dir in _MODEL_WHITELIST_DIRS:
        base_dir = root / rel_dir
        if not base_dir.is_dir():
            continue
        for p in sorted(base_dir.rglob("*")):
            if not p.is_file():
                continue
            rel_inside = p.relative_to(base_dir)
            if any(part in _MODEL_EXCLUDE_DIRS or part in _EXCLUDE_NAMES for part in rel_inside.parts):
                continue
            if p.name in _EXCLUDE_NAMES or p.suffix.lower() in _MODEL_EXCLUDE_SUFFIXES:
                continue
            # Resolve symlinks so cross-platform archives store real regular files without blob duplication.
            real_path = p.resolve()
            if not real_path.is_file():
                continue
            items.append((real_path, (rel_dir / rel_inside).as_posix()))
    for rel_file in _MODEL_OPTIONAL_FILES:
        f = root / rel_file
        if f.is_file():
            items.append((f.resolve(), rel_file.as_posix()))
    return items


def _collect_changelogs(root: Path) -> list[Path]:
    docs_dir = root / "docs"
    if not docs_dir.is_dir():
        return []
    return sorted(p for p in docs_dir.glob("CHANGELOG_*.md") if p.is_file())


def build_macos_lite_zip(
    output_zip: Path,
    project_root: Path = PROJECT_ROOT,
    include_models: bool = False,
) -> dict[str, Any]:
    """Package clean macOS distribution files (Lite or Full with offline models) into `output_zip`."""
    root = project_root.resolve()
    out = output_zip.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    archive_root = FULL_ARCHIVE_ROOT if include_models else ARCHIVE_ROOT
    model_items: list[tuple[Path, str]] = []
    if include_models:
        cache_dir = root / "knowledge_base" / ".cache"
        status = default_cache_status(cache_dir)
        if not (status.get("qwen") and status.get("bge")):
            raise RuntimeError(
                f"离线模型缓存不完整（qwen={status.get('qwen')}, bge={status.get('bge')}），"
                "请先运行 `paper-rag warmup` 并通过 model_cache.py 校验后再打包 Full 版本。"
            )
        model_items = _iter_model_files(root)

    file_count = 0
    compress_level = 1 if include_models else 6
    with ZipFile(out, "w", compression=ZIP_DEFLATED, compresslevel=compress_level) as zf:
        now_tuple = datetime.now().timetuple()[:6]

        def _make_info(arc_rel: str, mode: int = 0o644) -> ZipInfo:
            info = ZipInfo(f"{archive_root}/{arc_rel}", date_time=now_tuple)
            info.compress_type = ZIP_DEFLATED
            info.create_system = 3  # Unix, so Archive Utility honours permission bits
            info.external_attr = (0o100000 | mode) << 16
            return info

        def write_entry(arc_rel: str, data: bytes, mode: int = 0o644) -> None:
            nonlocal file_count
            zf.writestr(_make_info(arc_rel, mode), data)
            file_count += 1

        def write_file_stream(arc_rel: str, src_path: Path, mode: int = 0o644) -> None:
            nonlocal file_count
            with src_path.open("rb") as sf, zf.open(_make_info(arc_rel, mode), "w") as df:
                shutil.copyfileobj(sf, df, 1024 * 1024)
            file_count += 1

        # 1. Entry scripts with executable bit (LF line endings required by bash)
        for name in _EXECUTABLES:
            text = (root / name).read_text(encoding="utf-8").replace("\r\n", "\n")
            write_entry(name, text.encode("utf-8"), 0o755)

        # 2. User instructions (tailored to Lite vs Full)
        readme_txt = README_MAC_FULL_TXT if include_models else README_MAC_TEST_TXT
        write_entry("必读_macOS体验与测试说明.txt", readme_txt.encode("utf-8"))

        # 3. Extraction happens before the installer can protect an existing config.toml.
        write_entry("config.example.toml", _resolve_clean_config_toml(root).encode("utf-8"))

        # 4. Root docs, manifests, helper scripts, changelogs
        for rel in (*_TOP_FILES, *_SCRIPTS):
            f = root / rel
            if f.is_file():
                write_entry(rel, f.read_bytes())

        for cf in _collect_changelogs(root):
            write_entry(cf.relative_to(root).as_posix(), cf.read_bytes())

        # 5. Starter KB _README.md files (falls back to built-in template in clean CI checkout)
        for rel, fallback_text in _KB_STARTER_READMES:
            f = root / rel
            data = f.read_bytes() if f.is_file() else fallback_text.encode("utf-8")
            write_entry(rel, data)

        # 6. Core package & browser extension
        for folder_name in _DIRS:
            for f in _iter_dir_files(root / folder_name):
                write_entry(f.relative_to(root).as_posix(), f.read_bytes())

        # 7. Optional validated offline ONNX models (Full edition only)
        if include_models:
            for real_path, rel_str in model_items:
                write_file_stream(rel_str, real_path, 0o644)

    return {
        "output_zip": out,
        "file_count": file_count,
        "size_bytes": out.stat().st_size,
        "mode": "full" if include_models else "lite",
        "archive_root": archive_root,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Build clean macOS distribution ZIP (Lite or Full with offline ONNX models)."
    )
    parser.add_argument(
        "-o",
        "--output",
        default="",
        help="Destination .zip path (defaults to Desktop/PaperRAG_macOS_<Lite|Full>_YYYYMMDD.zip).",
    )
    parser.add_argument(
        "--include-models",
        action="store_true",
        help="Bundle validated offline Qwen3-Embedding + BGE-Reranker models (~1.1 GB Full edition).",
    )
    args = parser.parse_args(argv)
    edition = "Full" if args.include_models else "Lite"
    default_name = f"PaperRAG_macOS_{edition}_{datetime.now().strftime('%Y%m%d')}.zip"
    output_path = Path(args.output).expanduser() if args.output else (Path.home() / "Desktop" / default_name)

    res = build_macos_lite_zip(output_path, include_models=args.include_models)
    size_str = (
        f"{res['size_bytes'] / (1024 * 1024):.1f} MB"
        if args.include_models
        else f"{res['size_bytes'] / 1024.0:.1f} KB"
    )
    print(f"Created macOS {edition} package: {res['output_zip']}")
    print(f"Files: {res['file_count']} | Size: {size_str}")
    if args.include_models:
        print(
            "Privacy check: bundled only validated qwen3-onnx & bge-reranker-v2-m3-ONNX; "
            "excluded user KB docs, .venv/, .git/, chrome_app_profile, *.log and config.toml"
        )
    else:
        print("Privacy check: excluded knowledge_base data, .venv/, .git/, *.log and config.toml")


if __name__ == "__main__":
    main()
