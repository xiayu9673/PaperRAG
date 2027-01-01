"""Offline Studio backups. The archive contains data, never executable SQL or configuration."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import tempfile
import time
import tomllib
import unicodedata
import zipfile
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from paper_rag import __version__, evidence_store, qualitative, recognition_guard
from paper_rag.config import (
    _CONFIG_WRITE_LOCK, _format_toml_key, _overlaps, _SECTION_HEADER_RE, _toml_key_pattern,
    _toml_section_pattern, _validate_and_write_toml, load_config, validate_project_name,
)
from paper_rag.feedback import InputProblem
from paper_rag.indexer import DualKnowledgeEngine, source_stamp, compute_file_sha256
from paper_rag.platform_utils import check_unlinked

from paper_rag.research import ledger as research_ledger

from paper_rag.research import paper_links

BIBLIOGRAPHY_FORMAT = "PaperRAG/16"
ANNOTATION_FORMAT = "PaperRAG/15"
SCAN_FORMAT = "PaperRAG/14"
LINKS_FORMAT = "PaperRAG/13"
PAPER_FORMAT = "PaperRAG/12"
FORMAT = "PaperRAG/11"
VISUAL_FORMAT = "PaperRAG/10"
VERIFICATION_FORMAT = "PaperRAG/9"
CURATION_FORMAT = "PaperRAG/8"
SYNTHESIS_FORMAT = "PaperRAG/7"
TASK_FORMAT = "PaperRAG/6"
FINDING_FORMAT = "PaperRAG/5"
FIELD_FORMAT = "PaperRAG/4"
CODING_FORMAT = "PaperRAG/3"
EVIDENCE_FORMAT = "PaperRAG/2"
LEGACY = "PaperRAG/1"
NAME = re.compile(r"PaperRAG-(?:Auto-)?\d{8}-\d{6}-[0-9a-f]{8}\.zip")
BAD = "备份内容不完整、已损坏或格式不兼容。请重新复制，或选择另一份备份。"
CHANGED = "备份期间资料或设置发生变化。请等编辑或同步结束后重新备份。"
BUSY = "请先等当前任务和资料操作结束，再进行备份或恢复。"
SPACE = "可用空间不足。请腾出磁盘空间或选择其他备份位置。"
CHUNK = 1024 * 1024
MAX_MANIFEST = 64 * CHUNK
MAX_ROW = 128 * CHUNK
STUDIO_V1 = ("sub_kb_settings", "gap_items", "doc_annotations", "ai_reports", "cleaning_rules",
          "cleaning_proposals", "review_documents", "review_trash", "review_jobs", "scan_citations")
STUDIO_V2 = STUDIO_V1 + evidence_store.TABLES
STUDIO_V3 = STUDIO_V2 + qualitative.CODING_TABLES
STUDIO_V4 = STUDIO_V2 + qualitative.FIELD_TABLES
STUDIO_V5 = STUDIO_V2 + qualitative.RESULT_TABLES
STUDIO_V6 = STUDIO_V2 + qualitative.RECEIPT_TABLES
STUDIO_V7 = STUDIO_V2 + qualitative.SYNTHESIS_TABLES
STUDIO_V8 = STUDIO_V2 + qualitative.CURATION_TABLES
STUDIO_V9 = STUDIO_V2 + qualitative.VERIFICATION_TABLES
STUDIO_V10 = STUDIO_V2 + qualitative.VISUAL_TABLES
STUDIO = STUDIO_V2 + qualitative.TABLES
INDEX = ("meta", "documents", "chunks", "chunks_fts")
TABLES = {"studio": STUDIO, "theory": INDEX, "primary": INDEX}
TABLES_V1 = {**TABLES, "studio": STUDIO_V1}
TABLES_V2 = {**TABLES, "studio": STUDIO_V2}
TABLES_V3 = {**TABLES, "studio": STUDIO_V3}
TABLES_V4 = {**TABLES, "studio": STUDIO_V4}
TABLES_V5 = {**TABLES, "studio": STUDIO_V5}
TABLES_V6 = {**TABLES,"studio": STUDIO_V6}
TABLES_V7 = {**TABLES,"studio": STUDIO_V7}
TABLES_V8 = {**TABLES,"studio": STUDIO_V8}
TABLES_V9 = {**TABLES,"studio": STUDIO_V9}
TABLES_V10 = {**TABLES,"studio": STUDIO_V10}
SCHEMAS = {LEGACY: TABLES_V1, EVIDENCE_FORMAT: TABLES_V2, CODING_FORMAT: TABLES_V3,
           FIELD_FORMAT: TABLES_V4, FINDING_FORMAT: TABLES_V5, TASK_FORMAT: TABLES_V6, SYNTHESIS_FORMAT: TABLES_V7, CURATION_FORMAT: TABLES_V8, VERIFICATION_FORMAT: TABLES_V9, VISUAL_FORMAT: TABLES_V10, FORMAT: TABLES,
           PAPER_FORMAT: {**TABLES, "studio": STUDIO + research_ledger.TABLES},
           LINKS_FORMAT: {**TABLES, "studio": STUDIO + research_ledger.TABLES},
           ANNOTATION_FORMAT: {**TABLES, "studio": STUDIO + research_ledger.TABLES + ("scan_evidence",) + paper_links.TABLES},
           SCAN_FORMAT: {**TABLES, "studio": STUDIO + research_ledger.TABLES + ("scan_evidence",)}}
# Only the columns of doc_annotations change in format 16.
SCHEMAS[BIBLIOGRAPHY_FORMAT] = SCHEMAS[ANNOTATION_FORMAT]
PATHS = ("theory_dir", "primary_dir", "index_dir")


def _check(ok, text=BAD):
    if not ok:
        raise InputProblem(text)


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _safe(name):
    # Also reject aliases on Windows volumes, including ADS and device names.
    _check(isinstance(name, str) and name and not re.search(r'[\x00-\x1f<>:"\\|?*]', name))
    for part in name.split("/"):
        _check(part and part == part.strip() and not part.endswith(".") and
               not re.fullmatch(r"(?i)(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])",
                                part.split(".", 1)[0].rstrip()))
    return unicodedata.normalize("NFC", name)


def _layout(cfg):
    return {**{k: str(getattr(cfg, k)) for k in PATHS},
            "mounts": {k: str(p) for k, p in cfg.mounted_primary_projects.items()}}


def workspace(cfg):
    return hashlib.sha256(_json([str(getattr(cfg, k)) for k in PATHS]).encode()).hexdigest()[:24]


def _protected(cfg):
    return [cfg.theory_dir, cfg.primary_dir, cfg.index_dir, cfg.model_cache_dir,
            *cfg.mounted_primary_projects.values()]


def default_folder():
    return Path.home() / "PaperRAG备份"


def folder(cfg, directory=None):
    path = Path(directory).expanduser() if directory else default_folder()
    _check(path.is_absolute(), "请选择完整的备份文件夹路径。")
    path = check_unlinked(path).resolve()
    _check(not any(path.is_relative_to(root) or (path.exists() and _overlaps(path, root)
                   and len(path.parts) >= len(root.parts)) for root in _protected(cfg)),
           "请选择知识库、模型和外部挂载以外的备份文件夹。")
    if directory or path.exists():
        _check(path.is_dir(), "找不到备份文件夹，请检查移动硬盘或重新选择。")
    return path


def listing(cfg, directory=None):
    path = folder(cfg, directory)
    archives = []
    if path.exists():
        for item in sorted(path.iterdir(), reverse=True):
            if NAME.fullmatch(item.name) and not item.is_symlink() and item.is_file():
                archives.append({"name": item.name, "size": item.stat().st_size})
    policy = schedule(cfg)
    return {"directory": str(path), "archives": archives, "days": policy["days"], "keep": policy["keep"],
            "recordings": str(cfg.index_dir.parent/"recordings") if (cfg.index_dir.parent/"recordings").is_dir() else "",
            "mounts": sorted(cfg.mounted_primary_projects), "previous": bool(previous(cfg))}


def selected(cfg, directory, name):
    _check(isinstance(name, str) and NAME.fullmatch(name))
    parent = folder(cfg, directory)
    path = check_unlinked(parent / name, parent)
    _check(path.is_file(), "没有找到这份备份，请重新选择备份文件夹。")
    return path


AUDIO = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".aiff", ".ogg", ".wma", ".amr", ".opus"}


def _tree(cfg, include, audio):
    tree = {}
    seen = set()
    def walk(root, parent, prefix):
        for p in sorted(parent.iterdir()):
            if p.name.startswith(".") or p.name.casefold() in {"thumbs.db", "desktop.ini", "config.toml"}:
                continue
            check_unlinked(p, root)
            if p.is_file():
                if prefix == "recordings" and p.suffix.lower() not in {".mp3", ".wav", ".m4a"}:
                    continue
                if prefix != "recordings" and p.suffix.lower() in AUDIO:
                    continue
            if prefix == "recordings" and p.is_dir():
                continue
            try:
                name = _safe(prefix + "/" + p.name)
            except InputProblem:
                raise InputProblem("资料中有无法跨设备使用的文件名。请检查冒号、反斜线、首尾空格和系统保留名。") from None
            _check(name.casefold() not in seen, "存在仅大小写或字符编码不同的重名文件。请区分文件名后再备份。")
            seen.add(name.casefold())
            st = p.stat()
            _check(stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode), "请先移出资料夹中的特殊文件。")
            is_dir = stat.S_ISDIR(st.st_mode)
            tree[name] = (p, is_dir, st.st_size, source_stamp(st), st.st_ino)
            if is_dir:
                walk(root, p, name)
    for kind, root in (("theory", cfg.theory_dir), ("primary", cfg.primary_dir)):
        _check(not any(_overlaps(root, other) for other in _protected(cfg) if other != root)
               and _protected(cfg).count(root) == 1 and not cfg.config_path.is_relative_to(root),
               "资料目录和设置、其他库或索引有重叠。请先检查目录设置。")
        walk(root, root, kind)
    for name in include:
        root = cfg.mounted_primary_projects[name]
        _check(root.is_dir(), "找不到要打包的外部资料夹。请接好硬盘再试。")
        walk(root, root, "external/" + name)
    if audio:
        walk(audio, audio, "recordings")
        _check(any(n.startswith("recordings/") for n in tree), "该文件夹内没有可打包的 MP3、WAV 或 M4A 录音。")
    return tree


def _blocks(file):
    while data := file.read(CHUNK):
        yield data


def _copy(parts, out=None):
    h = hashlib.sha256()
    for data in parts:
        if out is not None:
            out.write(data)
        h.update(data)
    return h.hexdigest()


@contextmanager
def _snapshot(cfg):
    # Separate connections include committed WAL data. Hold a writer reservation
    # across all stores to exclude concurrent MCP updates while collecting files.
    with ExitStack() as stack:
        stores = {}
        for key in TABLES:
            path = cfg.index_dir / (key + ".db")
            _check(path.is_file(), "本机数据还未准备好。请重新打开工作台后再试。")
            db = sqlite3.connect(path, timeout=1)
            stack.callback(db.close)
            try:
                db.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError:
                raise InputProblem(BUSY) from None
            db.row_factory = sqlite3.Row
            stores[key] = db
        yield stores


def _archive_name(kb, project, rel, included):
    if kb == "theory":
        return "theory/" + rel
    return ("external/" if project in included else "primary/") + project + "/" + rel


def _bibliography_digest(kb, project, rel, text):
    from paper_rag.bibliography import validate_state

    _check(kb == "theory" and project == "" and _safe(rel) == rel
           and rel.lower().endswith(".pdf") and isinstance(text, str))
    try:
        return validate_state(text)["digest"]
    except ValueError:
        raise InputProblem(BAD) from None


def _review_payload(text):
    """Trashed primary reviews can embed full annotation rows for a later restore."""
    _check(isinstance(text, str))
    try:
        payload = json.loads(text)
    except (ValueError, RecursionError):
        raise InputProblem(BAD) from None
    _check(isinstance(payload, dict) and isinstance(payload.get("doc_annotations", []), list))
    changed = False
    for item in payload.get("doc_annotations", []):
        _check(isinstance(item, dict))
        if "bibliography_json" in item:
            _check(item.pop("bibliography_json") == "")
            changed = True
    return _json(payload) if changed else text


def _detached_annotations(stores, hashes, mounts, included):
    """Quarantine same-name replacements in the copy, including for older readers."""
    studio = stores["studio"]
    detached = {}
    for kb, project, rel, digest, bibliography in studio.execute("""
            SELECT a.kb,a.project,a.relative_path,o.digest,a.bibliography_json
            FROM doc_annotations a LEFT JOIN material_origins o
              USING (kb,project,relative_path)
            WHERE a.relative_path NOT LIKE '.paper-rag-history/%'"""):
        if bibliography:
            # The human decision may predate a replacement, even without an index receipt.
            digest = _bibliography_digest(kb, project, rel, bibliography)
        if project in mounts and project not in included:
            # These files are verified separately when the read-only mount is reconnected.
            continue
        if not digest:
            prior = stores[kb].execute(
                "SELECT file_hash FROM documents WHERE project=? AND relative_path=?", (project, rel)
            ).fetchone()
            digest = prior[0] if prior else None
        if not digest or digest == hashes.get(_archive_name(kb, project, rel, included)):
            continue
        _check(re.fullmatch("[a-f0-9]{64}", digest))
        name = f".paper-rag-history/{digest}/{rel}"
        if studio.execute("SELECT 1 FROM doc_annotations WHERE kb=? AND project=? AND relative_path=?",
                          (kb, project, name)).fetchone():
            name = f".paper-rag-history/{digest}/{secrets.token_hex(8)}/{rel}"
        detached[kb, project, rel] = name
    return detached


def _restore_annotation_origins(db, manifest):
    """Use verified bytes from either backup type. Never transplant a device or inode."""
    hashes = manifest["originals"] if manifest["light"] else manifest["hashes"]
    included = manifest["included"]
    for kb, project, rel in db.execute("""
            SELECT kb,project,relative_path FROM doc_annotations
            WHERE relative_path NOT LIKE '.paper-rag-history/%'"""):
        name = _archive_name(kb, project, rel, included)
        if project in manifest["mounts"] and project not in included:
            digest = manifest["mounts"][project].get(rel)
        else:
            digest = hashes.get(name)
        if digest:
            _check(isinstance(digest, str) and re.fullmatch("[a-f0-9]{64}", digest))
            db.execute("INSERT INTO material_origins VALUES(?,?,?,?, '')", (kb, project, rel, digest))


def _ocr_receipts(db, kb, hashes, manual, included):
    """Keep the last proven pair, never infer provenance from adjacent files."""
    receipts = dict(db.execute("SELECT key,value FROM meta WHERE key GLOB 'legacy-ocr:*'"))
    for project, rel, side_hash, pdf_hash in db.execute("""
            SELECT side.project,side.relative_path,side.file_hash,pdf.file_hash
            FROM documents side JOIN documents pdf ON side.project=pdf.project
               AND pdf.relative_path IN (substr(side.relative_path,1,length(side.relative_path)-7)||'.pdf',
                                         substr(side.relative_path,1,length(side.relative_path)-7)||'.PDF')
            WHERE lower(substr(side.relative_path,-7)) IN ('.ocr.md','.oxr.md')"""):
        key = recognition_guard.legacy_key(project, rel)
        prior = receipts.get(key, pdf_hash)
        if ":" in prior:
            continue
        name = _archive_name(kb, project, rel, included)
        # User-maintained Markdown may legitimately be edited. Only pair an
        # unmarked generated transcript with its previously indexed bytes.
        if name in manual and hashes.get(name) == side_hash:
            receipts[key] = prior
        else:
            receipts[key] = f"{prior}:{side_hash}"
    return receipts


def _records(db, table, allowed, files, mounts, counts, detached, fmt, project_roots):
    fields = "rowid,*" if table == "chunks_fts" else "*"
    for row in db.execute(f"SELECT {fields} FROM {table}"):
        record = dict(row)
        if table == "doc_annotations":
            # Deletion eligibility is local. Older backup readers need only the user fields.
            record.pop("metadata_auto", None)
            if fmt != BIBLIOGRAPHY_FORMAT:
                _check(record.pop("bibliography_json") == "")
            key = record["kb"], record["project"], record["relative_path"]
            if key in detached:
                record["relative_path"] = detached[key]
        if table == "review_trash":
            record["payload"] = _review_payload(record["payload"])
        if table == "review_jobs":
            from paper_rag.review_runtime import archive_stamp
            record["fingerprint"] = archive_stamp(record["fingerprint"], record["project"], project_roots)
        if table == "documents":
            proj, rel = record["project"], _safe(record["relative_path"])
            if proj in mounts:
                mounts[proj][rel] = record["file_hash"]
                continue
            key = f"primary/{proj}/{rel}" if proj else f"theory/{rel}"
            # Keep the archive's document columns compatible with previous
            # readers. Never export retired chunks (may include form fields).
            if not record.pop("native_layout", 0) or files.get(key) != record["file_hash"]:
                counts["stale"] += 1
                continue
            allowed.add(record["doc_id"])
            record["source_path"] = ""
        elif table == "chunks":
            if record["doc_id"] not in allowed:
                continue
            record["embedding"] = base64.b64encode(record["embedding"]).decode("ascii")
        elif table == "chunks_fts" and row["rowid"] not in allowed:
            continue
        if table == "evidence_spaces":
            record["binding"] = ""
        if table in evidence_store.TABLES + qualitative.TABLES + research_ledger.TABLES + paper_links.TABLES:
            counts[table] += 1
        if table in ("documents", "scan_citations", "scan_evidence", "doc_annotations", "review_documents", "gap_items"):
            counts[table] += 1
        payload = (_json(record) + "\n").encode()
        _check(len(payload) <= MAX_ROW, "单条记录太大，无法安全备份。请先单独导出这份记录。")
        yield payload



def _mounted_evidence(cfg, db, mounts):
    """References can be saved before the first sync. Verify their files on remap too."""
    for project, identity in db.execute("SELECT project,binding FROM evidence_spaces"):
        if project and project not in cfg.resolve_primary_projects():
            raise InputProblem("研究证据所属项目已离线。请接好原目录再备份。")
        root = cfg.mounted_primary_projects.get(project)
        if root is not None and not root.is_dir():
            continue
        _check(evidence_store.matches_space(cfg, project, identity, db),
               "研究项目目录已被替换，请核对原目录后再备份。")
    for project, rel, suffix, edition in db.execute("""
            SELECT DISTINCT p.project,s.relative_path,json_extract(i.selector_json,'$.suffix'),i.edition
            FROM evidence_spaces p JOIN evidence_sources s ON p.id=s.space_id
            JOIN evidence_items i ON i.source_id=s.id AND i.space_id=p.id WHERE s.kb='primary'"""):
        if project not in mounts:
            continue
        root = cfg.mounted_primary_projects[project]
        names = [rel]
        if edition == "scan":
            names.append(rel[:-4] + suffix)
        if edition == "snapshot":
            names.append(rel[:-3] + ".html")
        for name in names:
            file = check_unlinked(root / _safe(name), root)
            if file.is_file():
                mounts[project][name] = compute_file_sha256(file)


def create(cfg, directory, progress, *, light=False, include=(), audio=None, auto=False):
    project_roots = cfg.resolve_primary_projects()
    dest = folder(cfg, directory)
    _check(isinstance(include, (list, tuple)) and set(include) <= cfg.mounted_primary_projects.keys()
           and not (light and (include or audio)), "请重新核对备份范围。")
    if audio:
        audio = check_unlinked(Path(audio)).resolve()
        _check(audio.is_dir() and dest != audio, "请重新选择独立的录音文件夹。")
    tree = _tree(cfg, include, audio)
    dest.mkdir(mode=0o700, exist_ok=True)
    if not light:
        _check(shutil.disk_usage(dest).free > sum(v[2] for v in tree.values() if not v[1]), SPACE)
    stamp = datetime.now().astimezone()
    prefix = "PaperRAG-Auto" if auto else "PaperRAG"
    final = dest / f"{prefix}-{stamp:%Y%m%d-%H%M%S}-{secrets.token_hex(4)}.zip"
    originals = {}
    manual = set()
    roots = {"theory": cfg.theory_dir, "primary": cfg.primary_dir, "recordings": audio}
    files = {}
    counts = dict(stale=0, documents=0, scan_citations=0, doc_annotations=0, review_documents=0, gap_items=0)
    counts.update(dict.fromkeys(evidence_store.TABLES, 0))
    mounts = {name: {} for name in cfg.mounted_primary_projects}
    def put(z, name, parts):
        with z.open(name, "w", force_zip64=True) as out:
            files[name] = _copy(parts, out)
    fd, raw = tempfile.mkstemp(prefix=".paperrag-", suffix=".partial", dir=dest)
    tmp = Path(raw)
    try:
        with os.fdopen(fd, "wb") as stream, _snapshot(cfg) as stores:
            # Use the oldest archive layout that preserves every local research record.
            has_findings = stores["studio"].execute(
                "SELECT 1 FROM qa_process UNION ALL SELECT 1 FROM qa_snapshots LIMIT 1").fetchone()
            has_codes = stores["studio"].execute("SELECT 1 FROM qa_codes LIMIT 1").fetchone()
            has_research = stores["studio"].execute(
                "SELECT 1 FROM qa_cases UNION ALL SELECT 1 FROM qa_notes LIMIT 1").fetchone()
            has_tasks = stores["studio"].execute("SELECT 1 FROM qa_tasks LIMIT 1").fetchone()
            has_insights = stores["studio"].execute(
                "SELECT 1 FROM qa_tasks WHERE json_array_length(plan,'$.goals')>0 LIMIT 1").fetchone()
            has_curation=stores["studio"].execute(
                "SELECT 1 FROM qa_arrangements UNION ALL SELECT 1 FROM qa_reconciliations LIMIT 1").fetchone()
            advanced=stores["studio"].execute(
                """SELECT 1 FROM qa_arguments
                UNION ALL SELECT 1 FROM qa_tasks WHERE json_type(plan,'$.focus') IS NOT NULL
                    OR EXISTS(SELECT 1 FROM json_each(plan,'$.goals') WHERE value='verify')
                UNION ALL SELECT 1 FROM qa_notes WHERE json_type(cell,'$.filters.range') IS NOT NULL
                UNION ALL SELECT 1 FROM qa_snapshots WHERE json_type(settings,'$.query.filters.range') IS NOT NULL
                LIMIT 1""").fetchone()
            exploration=stores["studio"].execute(
                """SELECT 1 FROM qa_diagrams UNION ALL SELECT 1 FROM qa_readings UNION ALL SELECT 1 FROM qa_queries
                UNION ALL SELECT 1 FROM qa_notes WHERE json_type(cell,'$.filters.search') IS NOT NULL
                UNION ALL SELECT 1 FROM qa_snapshots WHERE json_type(settings,'$.query.filters.search') IS NOT NULL
                    OR json_type(settings,'$.diagrams') IS NOT NULL
                UNION ALL SELECT 1 FROM qa_audit WHERE json_type(details,'$.query') IS NOT NULL LIMIT 1""").fetchone()
            exchange_records=stores["studio"].execute(
                """SELECT 1 FROM qa_refi_codes UNION ALL SELECT 1 FROM qa_refi_imports
                UNION ALL SELECT 1 FROM qa_panels LIMIT 1""").fetchone()
            papers = stores["studio"].execute("SELECT 1 FROM research_notebooks LIMIT 1").fetchone()
            has_links = papers and stores["studio"].execute(
                """SELECT 1 FROM research_entries WHERE actor='import' OR kind='paraphrase'
                   OR json_type(payload,'$.linked') IS NOT NULL
                   OR json_type(payload,'$.edits') IS NOT NULL
                   OR json_type(payload,'$.topic_id') IS NOT NULL
                   OR json_type(payload,'$.evidence') IS NOT NULL
                   OR json_type(payload,'$.note_id') IS NOT NULL
                   OR json_type(payload,'$.excerpt') IS NOT NULL LIMIT 1"""
            ).fetchone()
            regions = stores["studio"].execute(
                """SELECT 1 FROM scan_evidence UNION ALL SELECT 1 FROM doc_annotations
                   WHERE page_ocr_json<>'' AND json_type(page_ocr_json,'$.regions') IS NOT NULL LIMIT 1"""
            ).fetchone()
            annotated = stores["studio"].execute("SELECT 1 FROM research_annotations LIMIT 1").fetchone()
            bibliographies = stores["studio"].execute(
                "SELECT count(*) FROM doc_annotations WHERE bibliography_json<>''").fetchone()[0]
            fmt = (BIBLIOGRAPHY_FORMAT if bibliographies else ANNOTATION_FORMAT if annotated else
                   SCAN_FORMAT if regions else LINKS_FORMAT if has_links else PAPER_FORMAT if papers else FORMAT if exchange_records else VISUAL_FORMAT if exploration else VERIFICATION_FORMAT if advanced else CURATION_FORMAT if has_curation else SYNTHESIS_FORMAT if has_insights else
                   TASK_FORMAT if has_tasks else FINDING_FORMAT if has_findings else FIELD_FORMAT if has_research else
                   CODING_FORMAT if has_codes else EVIDENCE_FORMAT)
            counts.update(dict.fromkeys(SCHEMAS[fmt]["studio"][len(STUDIO_V2):], 0))
            if bibliographies:
                counts["bibliographies"] = bibliographies
            if "scan_evidence" in SCHEMAS[fmt]["studio"]:
                counts["scan_quotes"]=stores["studio"].execute(
                    "SELECT count(*) FROM scan_evidence WHERE kind='quotation'").fetchone()[0]
            with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED, compresslevel=2) as z:
                for i, (name, (path, is_dir, *_)) in enumerate(tree.items()):
                    if not is_dir:
                        parts = name.split("/")
                        parent = cfg.mounted_primary_projects[parts[1]] if parts[0] == "external" else roots[parts[0]]
                        check_unlinked(path, parent)
                        with path.open("rb") as f:
                            if name.lower().endswith((".ocr.md", ".oxr.md")):
                                head = f.read(4096)
                                f.seek(0)
                                if not recognition_guard.generated_header(head) or b"PaperRAG-PDF-SHA256:" in head:
                                    manual.add(name)
                            if light:
                                originals[name] = _copy(_blocks(f))
                            else:
                                put(z, name, _blocks(f))
                    progress("整理资料", i+1, len(tree))
                copied = originals if light else files
                detached = _detached_annotations(stores, copied, mounts, include)
                if detached:
                    counts["detached_annotations"] = len(detached)
                ocr = {kb: _ocr_receipts(stores[kb], kb, copied, manual, include)
                       for kb in ("theory", "primary")}
                for key, tables in SCHEMAS[fmt].items():
                    progress("保存标注与检索记录", None, None)
                    allowed = set()
                    db = stores[key]
                    if light and key != "studio":
                        if key == "primary":
                            for proj, rel, sha in db.execute("SELECT project,relative_path,file_hash FROM documents"):
                                if proj in mounts:
                                    mounts[proj][_safe(rel)] = sha
                        continue
                    for table in tables:
                        if table == "chunks_fts":
                            allowed = {r[0] for r in db.execute("SELECT chunk_id,doc_id FROM chunks") if r[1] in allowed}
                        put(z, f"records/{key}/{table}", _records(
                            db, table, allowed, files, mounts, counts, detached, fmt, project_roots))
                _mounted_evidence(cfg, stores["studio"], mounts)
                for name in include:
                    mounts[name] = {}
                projects = sorted(set(cfg.resolve_primary_projects()))
                library_id = stores["studio"].execute(
                    "SELECT library_id FROM research_identity WHERE singleton=1"
                ).fetchone()[0]
                manifest = dict(format=fmt, version=__version__, created=stamp.isoformat(), hashes=files,
                                research_library_id=library_id, pdf_layout=2, ocr_origins=ocr,
                                light=light, originals=originals, projects=projects, included=list(include),
                                original_bytes=sum(v[2] for v in tree.values() if not v[1]),
                                directories=[k for k,v in tree.items() if v[1]], mounts=mounts, counts=counts)
                z.writestr("manifest.json", _json(manifest).encode())
            stream.flush()
            os.fsync(stream.fileno())
            _check(_tree(cfg, include, audio) == tree and _layout(load_config(cfg.config_path)) == _layout(cfg), CHANGED)
        result = inspect(tmp, progress)
        _check(not final.exists())
        tmp.rename(final)
        return dict(result, name=final.name, directory=str(dest))
    finally:
        tmp.unlink(missing_ok=True)


def _manifest(z):
    info = z.getinfo("manifest.json")
    _check(info.file_size <= MAX_MANIFEST)
    data = z.read(info)
    m = json.loads(data)
    _check(m["format"] in SCHEMAS and isinstance(m["hashes"], dict) and isinstance(m["mounts"], dict))
    if "pdf_layout" in m:
        _check(type(m["pdf_layout"]) is int and m["pdf_layout"] in (1, 2))
    if "ocr_origins" in m:
        ocr = m["ocr_origins"]
        _check(isinstance(ocr, dict) and set(ocr) == {"theory", "primary"})
        for receipts in ocr.values():
            _check(isinstance(receipts, dict))
            for key, value in receipts.items():
                _check(re.fullmatch("legacy-ocr:[a-f0-9]{64}", key) and isinstance(value, str)
                       and re.fullmatch("[a-f0-9]{64}(:[a-f0-9]{64})?", value))
    if "research_library_id" in m:
        _check(isinstance(m["research_library_id"], str)
               and re.fullmatch(r"[a-f0-9]{32}", m["research_library_id"]))
    _check(isinstance(m["directories"], list) and isinstance(m["counts"], dict))
    if m["format"] == BIBLIOGRAPHY_FORMAT:
        count = m["counts"].get("bibliographies")
        _check(type(count) is int and type(m["counts"].get("doc_annotations")) is int
               and 0 < count <= m["counts"]["doc_annotations"])
    else:
        _check("bibliographies" not in m["counts"])
    if "detached_annotations" in m["counts"]:
        count = m["counts"]["detached_annotations"]
        _check(type(count) is int and type(m["counts"].get("doc_annotations")) is int
               and 0 <= count <= m["counts"]["doc_annotations"])
    _check(len(z.infolist()) == len(m["hashes"])+1 and set(z.namelist()) == set(m["hashes"]) | {"manifest.json"})
    _check(type(m["original_bytes"]) is int and m["original_bytes"] >= 0)
    _check(all(isinstance(d, str) and re.fullmatch("[a-f0-9]{64}", d) for d in m["hashes"].values()))
    _check(isinstance(m["light"], bool) and isinstance(m["originals"], dict) and isinstance(m["projects"], list))
    _check(isinstance(m["included"], list) and set(m["included"]) <= m["mounts"].keys())
    _check(m["light"] or not m["originals"])
    schema = SCHEMAS[m["format"]]
    records = {f"records/{db}/{t}" for db, tables in schema.items()
               if db == "studio" or not m["light"] for t in tables}
    _check(records <= m["hashes"].keys())
    seen = set()
    for name in [*m["directories"], *m["hashes"], *m["originals"]]:
        _check(_safe(name) == name and name.casefold() not in seen)
        seen.add(name.casefold())
        if name in records:
            continue
        _check(not any(x.startswith(".") or x.casefold() == "config.toml" for x in name.split("/")))
        if name.startswith("external/"):
            _check(not m["light"] and name.split("/")[1] in m["included"])
        elif name.startswith("recordings/"):
            _check(not m["light"] and name.count("/") == 1 and Path(name).suffix.lower() in AUDIO)
        else:
            _check(name.startswith(("theory/", "primary/")))
        if name in m["hashes"]:
            _check(not m["light"])
    if not m["light"]:
        _check(sum(z.getinfo(n).file_size for n in m["hashes"] if n not in records) == m["original_bytes"])
    for name in m["hashes"]:
        item = z.getinfo(name)
        _check(item.orig_filename == name and item.compress_type in (0, 8) and not item.flag_bits & 1
               and not stat.S_ISLNK(item.external_attr >> 16) and not item.is_dir())
    for proj, paths in m["mounts"].items():
        _check(validate_project_name(proj) == proj and isinstance(paths, dict))
        for rel in paths:
            _check(_safe(rel) == rel)
    return m, hashlib.sha256(data).hexdigest()


def inspect(path, progress):
    """Verify file bytes and rehearse importing records into disposable local schemas."""
    from paper_rag.review_core import ReviewCore
    from paper_rag.review_jobs import ReviewJobs
    from paper_rag.task_tracker import TaskTracker

    with zipfile.ZipFile(path) as z:
        m, digest = _manifest(z)
        originals = [(name, sha) for name, sha in m["hashes"].items() if not name.startswith("records/")]
        for i, (name, sha) in enumerate(originals):
            with z.open(name) as f:
                _check(_copy(_blocks(f)) == sha)
            progress("核对备份内容", i+1, len(originals))
        with tempfile.TemporaryDirectory(prefix="paperrag-verify-") as work:
            trial = DualKnowledgeEngine(load_config(Path(work)/"config.toml"))
            try:
                ReviewJobs(trial, ReviewCore(trial), TaskTracker())
                populate(path, digest, trial, progress, rehearsal=True)
            finally:
                trial.close()
        return dict(digest=digest, format=m["format"], version=m["version"], created=m["created"], counts=m["counts"],
                    mounts=sorted(set(m["mounts"])-set(m["included"])), included=m["included"],
                    size=sum(x.file_size for x in z.infolist()) + (m["original_bytes"] if m["light"] else 0),
                    projects=m["projects"], light=m["light"],
                    audio=sum(n.startswith("recordings/") for n in m["hashes"]),
                    files=len(m["originals"])+sum(not n.startswith("records/") for n in m["hashes"]))


def _import_table(z, name, table, db, cfg, m, skip_index, rehearsal):
    fields = [r[1] for r in db.execute(f"PRAGMA table_info({table})")]
    if table == "chunks_fts":
        fields.insert(0, "rowid")
    sql = f"INSERT INTO {table} ({','.join(fields)}) VALUES ({','.join('?' for _ in fields)})"
    h = hashlib.sha256()
    with z.open(name) as f:
        while line := f.readline(MAX_ROW+1):
            h.update(line)
            _check(len(line) <= MAX_ROW)
            if skip_index:
                continue
            row = json.loads(line)
            if isinstance(row, dict) and table == "doc_annotations":
                if m["format"] != BIBLIOGRAPHY_FORMAT:
                    _check("bibliography_json" not in row)
                    row["bibliography_json"] = ""
                for compat_col in ("reading_note", "reading_position_json", "page_ocr_json"):
                    if compat_col in fields and compat_col not in row:
                        row[compat_col] = ""
                if "metadata_auto" in fields:
                    row["metadata_auto"] = ""
            if isinstance(row, dict) and table == "documents" and "native_layout" in fields:
                # Legacy backups are readable, but the old text layer may
                # include form fields. Upgrade on the next scoped sync.
                legacy = str(row.get("relative_path")).lower().endswith(".pdf")
                row["native_layout"] = int(not legacy)
            _check(isinstance(row, dict) and set(row) == set(fields))
            if row.get("relative_path"):
                _safe(row["relative_path"])
            if table == "review_trash":
                row["payload"] = _review_payload(row["payload"])
            if table == "doc_annotations" and row["bibliography_json"] != "":
                rel = row["relative_path"]
                digest = _bibliography_digest(row["kb"], row["project"], rel, row["bibliography_json"])
                if rel.startswith(".paper-rag-history/"):
                    _check(rel.startswith(f".paper-rag-history/{digest}/"))
                else:
                    originals = m["originals"] if m["light"] else m["hashes"]
                    _check(originals.get(f"theory/{rel}") == digest)
            if table == "documents":
                proj, rel = row["project"], row["relative_path"]
                if name.startswith("records/primary/"):
                    _check(_safe(proj) == proj and "/" not in proj and proj not in m["mounts"])
                    path = cfg.primary_dir / proj / rel
                    archive_name = f"primary/{proj}/{rel}"
                else:
                    _check(not proj)
                    path = cfg.theory_dir / rel
                    archive_name = f"theory/{rel}"
                _check(m["hashes"][_safe(archive_name)] == row["file_hash"])
                if rehearsal:
                    row["source_path"] = archive_name
                else:
                    st = path.stat()
                    row.update(source_path=str(path.resolve()), file_mtime=st.st_mtime, source_stamp=source_stamp(st))
            elif table == "chunks":
                row["embedding"] = base64.b64decode(row["embedding"], validate=True)
            db.execute(sql, [row[k] for k in fields])
    _check(h.hexdigest() == m["hashes"][name])


def unpack(path, digest, cfg, mounts, progress, sources=None):
    """Stage only into a fresh private directory. No archive member can select an absolute target."""
    base = cfg.config_path.parent / "knowledge_base"
    check_unlinked(base)
    _check(not any(base.is_relative_to(p) for p in _protected(cfg)),
           "恢复位置位于资料库或挂载目录中。请检查安装位置。")
    with zipfile.ZipFile(path) as z:
        m, current = _manifest(z)
        _check(current == digest, "备份已更换，请重新检查后再恢复。")
        _check(isinstance(mounts, dict) and set(m["mounts"])-set(m["included"]) == set(mounts), "请为每个只读项目重新选择资料夹。")
        mapped = {}
        for proj, raw in mounts.items():
            _check(isinstance(raw, str) and Path(raw).is_absolute() and Path(raw).is_dir(),
                   "请重新选择外部资料夹。")
            root = check_unlinked(Path(raw)).resolve()
            _check(not base.is_relative_to(root), "挂载目录不能包含恢复位置，请另选。")
            mapped[proj] = root
            for rel, expected in m["mounts"][proj].items():
                file = check_unlinked(root / rel, root)
                _check(file.is_file() and compute_file_sha256(file) == expected,
                       f"「{proj}」中的资料与备份时不一致。请先找回原件，再选对应的文件夹。")
        data_size = sum(i.file_size for i in z.infolist()) + (m["original_bytes"] if m["light"] else 0)
        _check(shutil.disk_usage(base.parent).free > data_size + 8*CHUNK, SPACE)
        base.mkdir(mode=0o700, exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix="restored-", dir=base))
        try:
            for proj in m["included"]:
                mapped[proj] = root / "external" / proj
                mapped[proj].mkdir(parents=True)
            target = replace(cfg, theory_dir=root/"theory", primary_dir=root/"primary", index_dir=root/".index",
                             mounted_primary_projects=mapped)
            target.ensure_directories()
            for name in m["directories"]:
                (root / name).mkdir(parents=True, exist_ok=True)
            originals = list(m["originals"]) + [n for n in m["hashes"] if not n.startswith("records/")]
            roots = {"primary":cfg.primary_dir, "theory":cfg.theory_dir}
            for k,v in (sources or {}).items():
                _check(k in roots and Path(v).is_dir() and Path(v).is_absolute())
                roots[k] = check_unlinked(Path(v)).resolve()
            for i, name in enumerate(originals):
                dest = root / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                if m["light"]:
                    kind, rel = name.split("/", 1)
                    origin = check_unlinked(roots[kind] / rel, roots[kind])
                    missing = "轻量备份需要匹配的原件。请选回备份时的两个资料目录，或改用完整备份。"
                    _check(origin.is_file(), missing)
                    stream, expected = origin.open("rb"), m["originals"][name]
                else:
                    stream, expected, missing = z.open(name), m["hashes"][name], BAD
                with stream as f, dest.open("xb") as out:
                    _check(_copy(_blocks(f), out) == expected, missing)
                    out.flush()
                    os.fsync(out.fileno())
                progress("还原资料副本", i+1, len(originals))
            target.resolve_primary_projects()
            return target
        except BaseException:
            shutil.rmtree(root, ignore_errors=True)
            raise


def populate(path, digest, engine, progress, *, rehearsal=False):
    """Import named columns into new, locally generated schemas; never trust a supplied database."""
    progress("试还原研究记录" if rehearsal else "核对标注与检索记录", None, None)
    skipped = []
    with zipfile.ZipFile(path) as z:
        m, current = _manifest(z)
        _check(current == digest)
        stores = (engine.studio_store, engine.theory_store, engine.primary_store)
        schema = SCHEMAS[m["format"]]
        for (key, tables), store in zip(schema.items(), stores, strict=True):
            receipts = m.get("ocr_origins", {}).get(key, {})
            if m["light"] and key != "studio":
                with store._lock, store._conn:
                    store._conn.executemany("INSERT INTO meta VALUES(?,?)", receipts.items())
                skipped.append(key)
                continue
            db = store._conn
            with store._lock, db:
                skip = False
                if key != "studio":
                    db.execute("DELETE FROM meta")
                elif "research_library_id" in m:
                    db.execute("UPDATE research_identity SET library_id=? WHERE singleton=1",
                               (m["research_library_id"],))
                for table in tables:
                    if table == "review_jobs":
                        from paper_rag import review_runtime
                        review_runtime.ensure_receipts(db)
                    _import_table(z, f"records/{key}/{table}", table, db, engine.config, m, skip, rehearsal)
                    if table in evidence_store.TABLES + qualitative.TABLES + research_ledger.TABLES + paper_links.TABLES or table in ("review_documents", "doc_annotations", "gap_items", "scan_citations", "scan_evidence"):
                        _check(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == m["counts"][table])
                    if table == "review_jobs" and not rehearsal:
                        review_runtime.on_verified_restore(db, engine.config)
                    if table == "meta":
                        _check(store.get_meta("kb_type") == key)
                        model = store.get_meta("embedding_model")
                        if not rehearsal and model and model != engine.embedder.model_name:
                            db.execute("DELETE FROM meta WHERE key IN ('embedding_model','embedding_dim')")
                            skip = True
                            skipped.append(key)
                if key=="studio":
                    from paper_rag.scan_proof import validate_supplements
                    validate_supplements(db)
                    if m["format"] == BIBLIOGRAPHY_FORMAT:
                        _check(db.execute("SELECT count(*) FROM doc_annotations WHERE bibliography_json<>''").fetchone()[0]
                               == m["counts"]["bibliographies"])
                    _restore_annotation_origins(db, m)
                else:
                    db.executemany("INSERT OR REPLACE INTO meta VALUES(?,?)", receipts.items())
                # The local table allowlist determines which validators apply. A new
                # column format must not bypass checks for any existing module.
                if key == "studio" and m["format"] != LEGACY:
                    evidence_store.validate_restore(db, engine.config, m["projects"], rehearsal)
                    if "scan_evidence" in tables:
                        from paper_rag.scan_proof import validate_restore
                        validate_restore(db, m["projects"])
                        _check(db.execute("SELECT count(*) FROM scan_evidence WHERE kind='quotation'").fetchone()[0]
                               == m["counts"].get("scan_quotes"))
                    if "qa_codes" in tables:
                        from paper_rag.qualitative.service import validate_restore
                        validate_restore(db)
                    if "qa_cases" in tables:
                        from paper_rag.qualitative.research import validate_research
                        validate_research(db)
                    if "qa_process" in tables:
                        from paper_rag.qualitative.findings import validate_findings
                        validate_findings(db)
                    if "qa_tasks" in tables:
                        if m["format"] == TASK_FORMAT:
                            _check(not db.execute("SELECT 1 FROM qa_tasks WHERE json_array_length(plan,'$.goals')>0").fetchone())
                        from paper_rag.qualitative.analysis_ledger import validate_tasks
                        validate_tasks(db)
                    if "qa_arrangements" in tables:
                        from paper_rag.qualitative.curation import validate_curation
                        validate_curation(db)
                    if "qa_arguments" in tables:
                        from paper_rag.qualitative import arguments
                        arguments.validate(db)
                    if "qa_diagrams" in tables:
                        from paper_rag.qualitative import diagrams, explore
                        explore.validate(db)
                        diagrams.validate(db)
                    if "research_notebooks" in tables:
                        research_ledger.validate_restore(db)
                    if "research_annotations" in tables:
                        paper_links.validate_restore(db)
                    if "qa_refi_codes" in tables:
                        from paper_rag.qualitative import exchange, panel
                        exchange.validate(db)
                        panel.validate(db)
                if key != "studio" and not skip:
                    _check(not db.execute("SELECT 1 FROM chunks WHERE length(embedding)<>? LIMIT 1",
                                          (4*int(store.get_meta("embedding_dim") or 0),)).fetchone())
                    _check(db.execute("SELECT count(*) FROM chunks").fetchone()[0] ==
                           db.execute("SELECT count(*) FROM chunks_fts").fetchone()[0])
                    _check(not db.execute("SELECT chunk_id FROM chunks EXCEPT SELECT rowid FROM chunks_fts LIMIT 1").fetchone())
                    _check(not db.execute("""SELECT d.doc_id FROM documents d LEFT JOIN chunks c ON d.doc_id=c.doc_id
                                            GROUP BY d.doc_id HAVING d.chunk_count<>count(c.chunk_id) LIMIT 1""").fetchone())
                    # Import triggers retire PDFs until every document and chunk is complete.
                    if m.get("pdf_layout") == 2:
                        db.execute("UPDATE documents SET native_layout=1 WHERE native_layout=0")
                    elif db.execute("SELECT 1 FROM documents WHERE native_layout=0 LIMIT 1").fetchone():
                        skipped.append(key)
                _check(db.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
                _check(not db.execute("PRAGMA foreign_key_check").fetchone())
    return bool(skipped or m["mounts"] or m["counts"]["stale"])


def previous(cfg):
    if not cfg.config_path.exists():
        return None
    raw = tomllib.loads(cfg.config_path.read_text("utf8")).get("paper_restore", {})
    if raw.get("active") != workspace(cfg) or not raw.get("previous"):
        return None
    layout = json.loads(raw["previous"])
    return replace(cfg, **{k: Path(layout[k]) for k in PATHS},
                   mounted_primary_projects={k: Path(p) for k,p in layout["mounts"].items()})


def _section(text, key, entries, *, keep_other=False):
    match = _toml_section_pattern(key).search(text)
    body = ""
    if match:
        following = _SECTION_HEADER_RE.search(text, match.end())
        end = following.start() if following else len(text)
        if keep_other:
            body = text[match.end():end].strip()
            for field in entries:
                body = _toml_key_pattern(field).sub("", body)
        text = text[:match.start()] + text[end:]
    lines = [f"[{key}]", body.strip()] + [f"{_format_toml_key(k)} = {_json(v)}" for k,v in entries.items()]
    return text.rstrip()+"\n\n"+"\n".join(line for line in lines if line)+"\n"


def activate(old, target):
    # The only commit point. Save just the previous roots for immediate switch-back.
    # Model credentials, providers and machine-specific options never come from a ZIP.
    with _CONFIG_WRITE_LOCK:
        path = old.config_path
        text = path.read_text("utf8") if path.exists() else ""
        current = load_config(path)
        _check(current == old, "设置已发生变化，请刷新后再尝试。")
        layout = _layout(target)
        text = _section(text, "paths", {k:layout[k] for k in PATHS}, keep_other=True)
        text = _section(text, "primary_projects", layout["mounts"])
        text = _section(text, "paper_restore", {"active":workspace(target), "previous":_json(_layout(old))})
        after = tomllib.loads(text)
        before = tomllib.loads(path.read_text("utf8")) if path.exists() else {}
        _check(after["primary_projects"] == layout["mounts"])
        _check(after["paths"] == {**before.get("paths", {}), **{k:layout[k] for k in PATHS}})
        for key, value in before.items():
            if key not in ("paths", "paper_restore", "primary_projects"):
                _check(after.get(key) == value, "无法保留原有设置，请检查配置文件。")
        _validate_and_write_toml(path, text)


def schedule(cfg):
    path = cfg.index_dir / "automatic.json"
    if not path.exists():
        return dict(days=0, keep=5, last=0, history=[])
    return json.loads(check_unlinked(path).read_text("utf8"))


def _save_schedule(cfg, policy):
    fd, raw = tempfile.mkstemp(dir=cfg.index_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf8") as out:
            out.write(_json(policy))
            out.flush()
            os.fsync(out.fileno())
        os.replace(raw, cfg.index_dir / "automatic.json")
    finally:
        Path(raw).unlink(missing_ok=True)


def configure(cfg, days, keep):
    _check(type(days) is int and days in (0, 1, 7, 30) and type(keep) is int and keep in (3, 5, 10))
    _save_schedule(cfg, dict(schedule(cfg), days=days, keep=keep))


def due(cfg):
    policy = schedule(cfg)
    return policy["days"] and time.time() >= policy["last"] + policy["days"] * 86400


def automatic(cfg, progress):
    """Rotate only our own earlier automatic files, and only after verifying a fresh archive."""
    policy = schedule(cfg)
    result = create(cfg, None, progress, auto=True, light=True)
    dest = folder(cfg)
    current = result["name"]
    history = policy["history"] + [[current, compute_file_sha256(dest/current)]]
    for name, sha in history[:-policy["keep"]]:
        if NAME.fullmatch(name) and name.startswith("PaperRAG-Auto-"):
            old = dest / name
            if not old.is_symlink() and old.is_file() and compute_file_sha256(old) == sha:
                old.unlink()
    _save_schedule(cfg, dict(policy, last=time.time(), history=history[-policy["keep"]:]))
    return current
