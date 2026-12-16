"""Simulate headers sent by the local unpacked Chromium extension."""

from pathlib import Path

from paper_rag.clipper import unpacked_clipper_origin


def clipper_headers(directory: Path | None = None) -> dict[str, str]:
    ext = directory or Path(__file__).resolve().parents[1] / "browser_extension"
    return {"Origin": unpacked_clipper_origin(ext.resolve()), "X-PaperRAG-Clipper": "1"}
