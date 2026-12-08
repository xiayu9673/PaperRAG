"""Build a clean, privacy-safe distributable ZIP archive for classmates."""

from __future__ import annotations

import argparse
import re
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

INCLUDE_TOP_FILES = (
    "README.md",
    "pyproject.toml",
    "uv.lock",
    "USAGE.md",
    "install.sh",
    "双击安装.command",
    "安装与体验指南.md",
)

INCLUDE_DIRS = (
    "src",
    "scripts",
)

SKIP_NAMES = {".DS_Store", "__pycache__", ".pytest_cache", ".git", ".venv"}
SKIP_SUFFIXES = {".pyc", ".pyo", ".pyd"}

# Only the two active models when bundling offline weights
ACTIVE_MODEL_SUBPATHS = (
    Path("knowledge_base/.cache/qwen3-onnx"),
    Path("knowledge_base/.cache/fastembed/models--onnx-community--bge-reranker-v2-m3-ONNX"),
    Path("knowledge_base/.cache/fastembed/CACHEDIR.TAG"),
)


def _sanitized_config_toml(src_config: Path) -> str:
    """Return config.toml with any personal [primary_projects] mounts stripped."""
    raw = src_config.read_text(encoding="utf-8")
    # Remove non-comment lines inside [primary_projects] while keeping the comment example
    out_lines: list[str] = []
    in_primary_projects = False
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_primary_projects = stripped == "[primary_projects]"
            out_lines.append(line)
            continue
        if in_primary_projects and stripped and not stripped.startswith("#"):
            # Comment out or omit machine-specific user paths
            continue
        sanitized = re.sub(r'^(\s*api_key\s*=\s*)(["\']).*\2', r'\1""', line)
        out_lines.append(re.sub(r"/Users/[^/\s\"']+", "/Users/你的用户名", sanitized))
    return "\n".join(out_lines) + "\n"


def _iter_clean_files(root: Path, rel_base: Path) -> list[tuple[Path, str]]:
    items: list[tuple[Path, str]] = []
    if not root.exists():
        return items
    if root.is_file():
        items.append((root, rel_base.as_posix()))
        return items
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        parts = set(path.relative_to(PROJECT_ROOT).parts)
        if parts & SKIP_NAMES:
            continue
        if path.suffix.lower() in SKIP_SUFFIXES:
            continue
        # Skip hidden HuggingFace lock/tmp files inside .cache/fastembed
        if ".locks" in path.parts:
            continue
        items.append((path, path.relative_to(PROJECT_ROOT).as_posix()))
    return items


def build_package(*, mode: str, output_path: Path) -> tuple[int, int]:
    root_folder = "PaperRAG"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    added_count = 0

    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for fname in INCLUDE_TOP_FILES:
            fp = PROJECT_ROOT / fname
            if not fp.is_file():
                continue
            arcname = f"{root_folder}/{fname}"
            info = zipfile.ZipInfo(arcname)
            # Preserve executable permission bit on install.sh & 双击安装.command
            if fp.suffix in {".sh", ".command"}:
                info.external_attr = 0o755 << 16
            else:
                info.external_attr = 0o644 << 16
            zf.writestr(info, fp.read_bytes())
            added_count += 1

        # Sanitized config.toml
        cfg_src = PROJECT_ROOT / "config.toml"
        if cfg_src.is_file():
            zf.writestr(f"{root_folder}/config.toml", _sanitized_config_toml(cfg_src).encode("utf-8"))
            added_count += 1

        # Include only top-level starter _README.md files inside knowledge_base (zero personal docs or DBs)
        for readme_rel in (
            Path("knowledge_base/theory/_README.md"),
            Path("knowledge_base/primary/_README.md"),
        ):
            rp = PROJECT_ROOT / readme_rel
            if rp.is_file():
                zf.write(rp, f"{root_folder}/{readme_rel.as_posix()}")
                added_count += 1

        for dname in INCLUDE_DIRS:
            for fp, rel_str in _iter_clean_files(PROJECT_ROOT / dname, Path(dname)):
                zf.write(fp, f"{root_folder}/{rel_str}")
                added_count += 1

        if mode == "with-models":
            for sub in ACTIVE_MODEL_SUBPATHS:
                full = PROJECT_ROOT / sub
                if not full.exists():
                    continue
                for fp, rel_str in _iter_clean_files(full, sub):
                    zf.write(fp, f"{root_folder}/{rel_str}")
                    added_count += 1

    return added_count, output_path.stat().st_size


def main() -> None:
    parser = argparse.ArgumentParser(description="Build a clean classmate distribution ZIP for Paper RAG Studio")
    parser.add_argument(
        "--mode",
        choices=["lite", "with-models"],
        default="lite",
        help="lite: source + auto-installer only; with-models: also bundles ~1.1GB offline ONNX models",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output .zip path (defaults to ~/Desktop/PaperRAG-<mode>.zip)",
    )
    args = parser.parse_args()
    out = args.output or (Path.home() / "Desktop" / f"PaperRAG-测试包-{args.mode}.zip")
    count, size_bytes = build_package(mode=args.mode, output_path=out)
    mb = size_bytes / (1024 * 1024)
    print(f"Created {out} ({count} files, {mb:.1f} MB)")


if __name__ == "__main__":
    main()
