"""Shared CI and release checks for the workbench and Clipper."""
from pathlib import Path
from zipfile import ZipFile

_MODULES = (
    "backup", "clipper", "materials", "office_input", "pdf_worker", "local_ocr", "mcp_server", "parsers",
    "ranking", "scan_pages", "reading", "ris_importer", "web_server", "review_agent", "review_core",
    "review_edits", "review_export", "review_index", "review_jobs", "review_mcp",
    "review_policy", "review_routes", "review_rules", "review_text", "review_web",
    "cli", "indexer", "store", "sync_jobs", "sync_locks", "sync_worker",
    "embedder", "reranker", "model_loading", "resources", "source_roles", "mcp_check", "mcp_registry",
    "connection_report", "long_recall", "evidence_order",
)


def check_review_files(archive: ZipFile, root: str, platform: str) -> None:
    src = Path("src/paper_rag")
    files = {src / (name + ".py") for name in _MODULES}
    files.add(src / "web/sync_jobs.js")
    files.update(src.glob("journal_*.py"))
    files.update(src / name for name in ("biblio_formats.py", "bibliography.py",
                                          "web/bibliography.js", "web/bibliography.css"))
    files.update({src / "page_ocr.py", src / "web/page_ocr.js", src / "web/page_ocr.css"})
    files.update(src.glob("review_*.py"))
    files.update(src / "transcription" / name for name in ("__init__.py", "audio.py", "crosscheck.py", "doubao.py", "filetrans.py", "hunyuan.py", "ledger.py", "qwen.py", "secrets_store.py", "service.py"))
    files.update(src / "web" / name for name in ("transcription.js", "transcription.css"))
    files.update((src / "review_eval").glob("*.py"))
    files.update((src / "privacy").glob("*.py"))
    files.update(src / "web" / name for name in ("privacy.js", "privacy.css"))
    files.update((src / "consistency").glob("*.py"))
    files.update(src / "web" / name for name in ("consistency.js", "consistency.css"))
    files.add(src / "review_eval" / "pilot.html")
    files.update(src / "web" / name for name in ("review_eval.js", "review_eval.css"))
    files.update(src.glob("evidence_*.py"))
    files.update((src / "research").glob("*.py"))
    files.update(src / path for path in ("web/research.js", "skills/paper-rag-research/SKILL.md"))
    files.update((src / "qualitative").glob("*.py"))
    files.add(src / "qualitative" / "coding_packet.html")
    files.update(src / "web" / name for name in ("workflow.css","workflow.js"))
    files.update(src / "web" / name for name in ("exchange.js","exchange.css","independent.js","cross.js"))
    files.update(src / path for path in ("qualitative_mcp.py", "web/analysis.js", "web/analysis.css", "web/insights.js", "web/curation.css", "web/curation.js", "web/arguments.css", "web/arguments.js", "web/focus.js", "web/explore.css", "web/explore.js", "web/diagrams.js"))
    files.update(src / "web" / name for name in ("qualitative.js", "qualitative.css", "comparison.js", "comparison.css", "process.js", "findings.js", "findings.css"))
    files.update(src / "web" / name for name in ("evidence.js", "evidence.css"))
    files.update(src / path for path in ("web/backup.js", "web/citations.js", "web/reader.js", "web/reader.css",
                                                 "web/vendor/pdfjs/pdf.min.mjs", "web/vendor/pdfjs/pdf.worker.min.mjs",
                                                 "web/vendor/pdfjs/LICENSE",
                                                 "web/review.js", "web/review.css", "web/app.js", "web/index.html",
                                                 "web/styles.css", "skills/paper-rag-review/SKILL.md"))
    files.update(Path("browser_extension") / path for path in (
        "manifest.json", "background/service_worker.js", "background/batch.js", "content/extractor.js",
        "popup/popup.html", "popup/popup.css", "popup/popup.js", "popup/batch.js",
    ))
    if platform == "macOS":
        files.update([Path("scripts/PaperRAGDesktop.m"), Path("scripts/build_macos_app.py")])
    elif platform == "Windows":
        files.update([Path("scripts/PaperRAGDesktop.cs"), Path("scripts/build_windows_app.py")])
    entries = archive.namelist()
    for source in sorted(files):
        entry = f"{root}/{source.as_posix()}"
        if entries.count(entry) != 1 or not source.is_file() or archive.read(entry) != source.read_bytes():
            raise ValueError(f"{platform} package requires a single up-to-date copy of {entry}")
