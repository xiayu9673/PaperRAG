"""Keep native PDF candidates separate from Studio annotations and from the vector index."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
from pathlib import Path
import tempfile
import unicodedata

from . import journal_pdf
from .feedback import InputProblem
from .journal_byline import clean_pdf_author, is_placeholder
from .parsers import clean_author_metadata


@contextmanager
def checked_copy(path, digest):
    """Parse the same file bytes that were hashed, even during a rename or temporary swap."""
    with tempfile.TemporaryDirectory(prefix="paperrag-index-") as tmp:
        snapshot = Path(tmp) / path.name
        h = hashlib.sha256()
        with path.open("rb") as src, snapshot.open("xb") as dest:
            while block := src.read(1024 * 1024):
                dest.write(block)
                h.update(block)
        if h.hexdigest() != digest:
            raise InputProblem("文件在扫描后变化，已停止本项。请重新同步。")
        yield snapshot


def is_article(result):
    return bool(result and (result["conflicts"] or
                result["fields"].keys() & {"title", "author", "year", "issue", "venue",
                                           "online_date", "received_date"}))


def _v3_unchanged(store, doc_id, old):
    """Reuse only v3 records outside v4's cover, date and broken-imprint cases.

    This is a preflight on the existing first-page index. No raw content is
    copied into the bibliography. Missing or ambiguous evidence is re-probed.
    """
    import re

    fields = old["fields"]
    if old["conflicts"] or fields.keys() & {"online_date", "received_date"}:
        return False
    if any("第2页" in v or "第3页" in v for v in old["provenance"].values() if isinstance(v, str)):
        # Later folios alone are normal. A non-first-page heading deserves a fresh check.
        if any(
            "第1页" not in old["provenance"].get(k, "第1页")
            for k in ("title", "author", "doi", "year", "issue")
        ):
            return False
    if fields and not {"year", "issue", "venue"} <= fields.keys():
        return False
    with store._lock:
        first = store._conn.execute(
            """SELECT content FROM chunks WHERE doc_id=? AND page_start BETWEEN 1 AND 3
               AND coalesce(section,'') NOT IN ('按页补扫','笔记','批注')
               ORDER BY chunk_index LIMIT 25""",
            (doc_id,),
        ).fetchall()
    if not first:
        return False
    label = journal_pdf.compact("".join(r[0] for r in first))
    if re.search("网络首发|首发声明|中国知网|录用定稿|网络出版平台|总第?[0-9]{1,5}期", label):
        return False
    if not fields and re.search(r"摘要|提要|期刊|第?\d+卷|第?\d+期|(?i:doi)", label):
        return False
    return True


def cached(store, doc_id, digest, rel):
    version = journal_pdf.PARSER_VERSION
    current = store.journal_metadata(doc_id, digest, rel, version)
    if current is None and version == 4:
        old = store.journal_metadata(doc_id, digest, rel, 3)
        if old is not None and _v3_unchanged(store, doc_id, old):
            return old
    return current


def probe(path, digest):
    with checked_copy(path, digest) as snapshot:
        return journal_pdf.extract(snapshot)


def reviewed_heading(studio, rel, digest, title, author):
    """A deliberate blank must not resurrect a native candidate during reindex."""
    from .bibliography import decisions
    selected = decisions(studio.bibliography_state(rel), digest)
    if "title" in selected:
        title = selected["title"]["value"] or Path(rel).stem
    if "author" in selected:
        author = selected["author"]["value"]
    return title, author


def refresh(engine, path, rel, digest, stat, report, *, existing=None, extracted=None,
            imported_title=None, event_cb=None):
    """Run on incrementally skipped PDFs too. A failed probe must remain retryable."""
    from .indexer import _unchanged, source_stamp

    store, studio = engine.theory_store, engine.studio_store
    row = existing or store.indexed_source(str(path.resolve()))
    if not row or row["file_hash"] != digest or not row["native_layout"]:
        raise InputProblem("资料已变动，请重新同步。")
    doc_id = row["doc_id"]
    data = cached(store, doc_id, digest, rel) if existing else extracted
    if existing and data is not None:
        candidate = preferred_title(imported_title, data, row["title"], path)
        if reviewed_heading(studio, rel, digest, candidate, row["author"]) == (row["title"], row["author"]):
            return is_article(data)
    else:
        report.bibliography_scanned += 1
        if existing:
            if event_cb:
                event_cb({"stage": "sync", "substage": "bibliography", "file": rel,
                          "file_index": report.bibliography_scanned})
            try:
                data = probe(path, digest)
            except (OSError, ValueError, RuntimeError, IndexError, OverflowError):
                data = None
    if not data:
        report.bibliography_failed += 1
        report.warnings.append(dict(file=rel, warnings=["期刊题录暂未读出，保留原记录。下次同步会重试。"]))
        return True
    _unchanged(path, stat, digest)
    fields = data["fields"]
    article = is_article(data)
    with store.journal_update(studio) as db:
        current = store.indexed_source(str(path.resolve()))
        if (not current or current["doc_id"] != doc_id or current["file_hash"] != digest
                or not current["native_layout"] or current["relative_path"] != rel
                or current["source_stamp"] != source_stamp(stat) or source_stamp(path.stat()) != source_stamp(stat)):
            raise InputProblem("提取题录时文件已变化，请重新同步。")
        ann = studio.get_annotation("theory", rel)
        title = preferred_title(ann.get("title"), data, current["title"], path)
        author = fields.get("author") or fallback_author(current["author"], data)
        title, author = reviewed_heading(studio, rel, digest, title, author)
        changed = (title, author) != (current["title"], current["author"])
        if article:
            # Preserve the old Studio display of an online-first year. The MCP
            # bibliography reports the date separately from formal publication.
            year = fields.get("year") or fields.get("online_date", "")[:4] or None
            replacement = fields.get("author")
            if replacement is None and ann.get("author_or_role") and not clean_pdf_author(ann["author_or_role"]):
                replacement = ""
            changed |= studio.refresh_journal_annotation(db, rel, year=year, author=replacement)
        store.save_journal_metadata(current, journal_pdf.PARSER_VERSION, data, title=title, author=author)
        if source_stamp(path.stat()) != source_stamp(stat):
            raise InputProblem("提取题录时文件已变化，请重新同步。")
    if existing and (changed or article):
        report.bibliography_repaired += 1
    return article


def fallback_author(value, data):
    if is_placeholder(value):
        return ""
    return clean_pdf_author(value) if is_article(data) else clean_author_metadata(value)


def preferred_title(imported, data, title, path):
    for value in (imported, (data or {}).get("fields", {}).get("title"), title, path.stem):
        if value and (value.isdecimal() or not is_placeholder(value)):
            return unicodedata.normalize("NFC", value)
    return path.name


FILENAME_TITLE = "文件名，待核"


def publication_context(native):
    """Keep printed publication evidence separate from editable citations."""
    if not native:
        return {}
    fields = native["fields"]
    if not any(fields.get(key) for key in ("online_date", "received_date", "total_issue")):
        return {}
    dates = {}
    for k in ("year", "issue", "total_issue", "online_date", "received_date"):
        if fields.get(k):
            dates[k] = dict(value=fields[k], source=native["provenance"].get(k, "PDF 候选"))
    notes = []
    if "year" not in dates and dates.keys() & {"online_date", "received_date"}:
        notes.append("正式刊年待核，首发或收稿日期不能单独确定刊年。")
    if (
        "year" in dates
        and "online_date" in dates
        and dates["online_date"]["value"][:4] < dates["year"]["value"]
    ):
        notes.append("论文可先在网上发表，引用整期版时请核对刊年。")
    if "total_issue" in dates and "issue" not in dates:
        notes.append("当期期号待核，总期另计。")
    if notes:
        dates["note"] = "".join(notes)
    return dates


def enrich(cat, info, ann, fields, provenance, *, probe_pdf_pages, imprint=None):
    """Read-only projection. Do not let an old automatic result outrank a fresh imprint."""
    rel = info["relative_path"]
    data = cached(cat.raw, info["doc_id"], info["source_version"], rel)
    if data is None and probe_pdf_pages:
        data = probe(cat.s.path("theory", rel), info["source_version"])
    if imprint is not None:
        imprint.update(publication_context(data))
    automatic = cat.s.db.automatic_journal_annotation(rel)
    pinned = {"title": ann.get("title")}
    if not automatic:
        pinned.update(author=ann.get("author_or_role"), year=ann.get("year_or_date"))
    if is_placeholder(fields["title"]) and not fields["title"].isdecimal():
        fields["title"] = preferred_title(None, data, "", Path(rel))
        provenance["title"] = FILENAME_TITLE
    elif not pinned["title"] and fields["title"] in (Path(rel).stem, Path(rel).name):
        # A scan with no native heading may already have fallen back to its
        # filename at indexing. A printed title below takes precedence.
        provenance["title"] = FILENAME_TITLE
    if is_placeholder(fields["author"]) or (not pinned.get("author") and
            not fallback_author(fields["author"], data)):
        fields["author"] = ""
        provenance.pop("author", None)
    if not data:
        return {}
    conflicts = dict(data["conflicts"])
    if is_article(data) and "year" not in data["fields"]:
        # A read-position edit can revoke the automatic row marker. It cannot
        # promote an online-first or submission year to a print publication.
        history = {data["fields"][key][:4] for key in ("received_date", "online_date") if key in data["fields"]}
        if automatic or fields.get("year") in history:
            fields["year"] = ""
            provenance.pop("year", None)
    for key, value in data["fields"].items():
        prior = fields.get(key)
        if pinned.get(key) and (key == "year" or not is_placeholder(pinned[key])) and prior:
            if prior != value:
                conflicts[key] = list(dict.fromkeys([prior, value, *conflicts.get(key, [])]))
            provenance[key] = "工作台已有标注"
            continue
        if key in ("volume", "issue", "doi", "journal_page_range") and prior and str(prior).casefold() != str(value).casefold():
            conflicts[key] = [prior, value]
        fields[key] = value
        provenance[key] = data["provenance"].get(key, "PDF 版面候选")
    return conflicts
