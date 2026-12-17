"""Shared CI and release checks for the review workbench."""
from pathlib import Path
from zipfile import ZipFile

_MODULES = (
    "materials", "office_input", "pdf_worker", "review_agent", "review_core",
    "review_edits", "review_export", "review_index", "review_jobs", "review_mcp",
    "review_policy", "review_routes", "review_rules", "review_text", "review_web",
)


def check_review_files(archive: ZipFile, root: str, platform: str) -> None:
    src = Path("src/paper_rag")
    files = {src / (name + ".py") for name in _MODULES}
    files.update(src.glob("review_*.py"))
    files.update(src / path for path in ("web/review.js", "web/review.css", "skills/paper-rag-review/SKILL.md"))
    if platform == "macOS":
        files.update([Path("scripts/PaperRAGDesktop.m"), Path("scripts/build_macos_app.py")])
    entries = archive.namelist()
    for source in sorted(files):
        entry = f"{root}/{source.as_posix()}"
        if entries.count(entry) != 1 or not source.is_file() or archive.read(entry) != source.read_bytes():
            raise ValueError(f"{platform} package requires a single up-to-date copy of {entry}")
