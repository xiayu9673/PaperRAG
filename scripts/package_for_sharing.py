"""Build a clean, privacy-safe distributable ZIP archive for classmates."""

from __future__ import annotations

import argparse
import sys
import re
import zipfile
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(PROJECT_ROOT / "src"))

INCLUDE_TOP_FILES = (
    "README.md",
    "LICENSE",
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
    "browser_extension",
)

SKIP_NAMES = {
    ".DS_Store",
    "__pycache__",
    ".pytest_cache",
    ".git",
    ".venv",
    ".locks",
    ".cache",
    "blobs",
    "chrome_app_profile",
    "edge_chrome_app_profile",
}
SKIP_SUFFIXES = {".pyc", ".pyo", ".pyd", ".vbs", ".log", ".tmp", ".incomplete", ".lock"}

def _sanitized_config_toml(src_config: Path) -> str:
    """Strip personal mounts and API keys from the distribution template."""
    raw = src_config.read_text(encoding="utf-8")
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


def _iter_clean_files(
    root: Path,
    rel_base: Path,
    *,
    project_root: Path = PROJECT_ROOT,
    dereference_symlinks: bool = False,
) -> list[tuple[Path, str]]:
    items: list[tuple[Path, str]] = []
    if not root.exists():
        return items
    if root.is_file():
        real_path = root.resolve() if dereference_symlinks else root
        if real_path.is_file():
            items.append((real_path, rel_base.as_posix()))
        return items
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel_inside = path.relative_to(root)
        if any(part in SKIP_NAMES or part.endswith(".egg-info") for part in rel_inside.parts):
            continue
        if path.name in SKIP_NAMES or path.suffix.lower() in SKIP_SUFFIXES:
            continue
        real_path = path.resolve() if dereference_symlinks else path
        if not real_path.is_file():
            continue
        items.append((real_path, path.relative_to(project_root).as_posix()))
    return items


def _make_zip_info(arcname: str, *, mode: int = 0o644, date_time: tuple[int, ...] | None = None) -> zipfile.ZipInfo:
    now = date_time if date_time is not None else datetime.now().timetuple()[:6]
    info = zipfile.ZipInfo(arcname, date_time=now)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3  # Unix, so macOS Archive Utility honours permission bits
    info.external_attr = (0o100000 | mode) << 16
    return info


def build_package(*, mode: str, output_path: Path, project_root: Path = PROJECT_ROOT) -> tuple[int, int]:
    root_folder = "PaperRAG"
    resolved_root = project_root.resolve()
    template = _sanitized_config_toml(resolved_root / "config.example.toml")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    added_count = 0
    now_tuple = datetime.now().timetuple()[:6]

    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        def write_bytes(arc_rel: str, data: bytes, mode_bits: int = 0o644) -> None:
            nonlocal added_count
            zf.writestr(_make_zip_info(f"{root_folder}/{arc_rel}", mode=mode_bits, date_time=now_tuple), data)
            added_count += 1

        for fname in INCLUDE_TOP_FILES:
            fp = resolved_root / fname
            if not fp.is_file():
                continue
            if fp.suffix in {".sh", ".command"}:
                data = fp.read_text(encoding="utf-8").replace("\r\n", "\n").encode("utf-8")
                write_bytes(fname, data, mode_bits=0o755)
            else:
                write_bytes(fname, fp.read_bytes(), mode_bits=0o644)

        for log in sorted((resolved_root / "docs").glob("CHANGELOG_*.md")):
            if log.is_file() and not log.is_symlink():
                write_bytes(log.relative_to(resolved_root).as_posix(), log.read_bytes())
        # Never overwrite an existing user's config.toml when extracting an upgrade.
        write_bytes("config.example.toml", template.encode("utf-8"))

        for folder in ("theory", "primary"):
            write_bytes(f"knowledge_base/{folder}/_README.md", b"PaperRAG\n")

        for dname in INCLUDE_DIRS:
            for fp, rel_str in _iter_clean_files(resolved_root / dname, Path(dname), project_root=resolved_root):
                mode_bits = 0o755 if fp.suffix in {".sh", ".command"} else 0o644
                write_bytes(rel_str, fp.read_bytes(), mode_bits=mode_bits)

        if mode == "with-models" and (resolved_root / "knowledge_base/.cache").exists():
            from paper_rag.model_cache import distribution_model_files
            for fp, rel_str in distribution_model_files(resolved_root):
                info = _make_zip_info(f"{root_folder}/{rel_str}", mode=0o644, date_time=now_tuple)
                with fp.open("rb") as sf, zf.open(info, "w") as df:
                    while chunk := sf.read(1024 * 1024):
                        df.write(chunk)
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
