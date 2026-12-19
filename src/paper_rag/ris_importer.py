"""Zotero / standard RIS bibliography parser and local literature importer."""

from __future__ import annotations

import hashlib
import html
import json
import re
import shutil
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlparse

from paper_rag.feedback import explain
from paper_rag.parsers import SUPPORTED_EXTENSIONS

_RIS_ATTACHMENT_EXTENSIONS = {".pdf", ".docx", ".md", ".markdown", ".txt"}
from paper_rag.platform_utils import is_path_within
from paper_rag.studio_db import StudioStore

RIS_TAG_RE = re.compile(r"^([A-Z0-9]{2})\s{0,2}-\s?(.*)$")
YEAR_RE = re.compile(r"(?<!\d)(1\d{3}|20\d{2})(?!\d)")
HTML_TAG_RE = re.compile(
    r"<!--[\s\S]*?-->"
    r"|</[a-zA-Z][a-zA-Z0-9:_-]*\s*>"
    r"|<[a-zA-Z][a-zA-Z0-9:_-]*(?:\s+[^>]*?)?/?>"
)
GENERIC_STEM_RE = re.compile(
    r"^(\d+|[0-9a-f]{8,}|fulltext|download|document|attachment|index|paper|file|article)$",
    re.IGNORECASE,
)
INVALID_FILENAME_CHARS_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
SPACE_RE = re.compile(r"\s+")
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

PROSE_TAGS = {"AB", "N1", "N2", "TI", "T1", "ST", "CT", "T2", "JO", "JF", "JA", "PB"}


def normalize_rel_key(raw: str) -> str:
    """Normalize a relative or URI attachment path to NFC forward-slash form."""
    s = unquote(str(raw or "").strip().strip('"').strip("'"))
    s = s.replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    s = s.lstrip("/")
    return unicodedata.normalize("NFC", s)


def decode_ris_bytes(raw: bytes) -> str:
    """Decode RIS file bytes supporting UTF-16 (BOM/BOM-less), UTF-8 BOM, UTF-8, GB18030, and Latin-1."""
    encodings: list[str] = []
    if raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        encodings.append("utf-32")
    elif raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings.append("utf-16")
    elif b"\x00" in raw[:256] and len(raw) >= 2 and len(raw) % 2 == 0:
        sample = raw[:256]
        even_nulls = sum(1 for i in range(0, len(sample), 2) if sample[i] == 0)
        odd_nulls = sum(1 for i in range(1, len(sample), 2) if sample[i] == 0)
        if odd_nulls > even_nulls:
            encodings.append("utf-16-le")
        elif even_nulls > odd_nulls:
            encodings.append("utf-16-be")
    encodings.extend(["utf-8-sig", "gb18030", "latin-1"])

    for enc in encodings:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _strip_html_note(text: str) -> str:
    cleaned = HTML_TAG_RE.sub(" ", text)
    cleaned = html.unescape(cleaned)
    return SPACE_RE.sub(" ", cleaned).strip()


def format_authors_display(authors: list[str]) -> str:
    if not authors:
        return ""
    if len(authors) <= 3:
        return "、".join(authors)
    return f"{'、'.join(authors[:3])} 等"


def sanitize_stem(name: str, max_len: int = 88) -> str:
    cleaned = INVALID_FILENAME_CHARS_RE.sub(" ", str(name or ""))
    cleaned = SPACE_RE.sub(" ", cleaned).strip(" .")
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" .")
    if not cleaned:
        return "untitled"
    if cleaned.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned


def resolve_attachment_path(
    raw_val: str, base_dir: Path | None = None
) -> tuple[Path | None, bool]:
    """Resolve a RIS L1/L2 attachment field to an existing supported local file.

    Returns ``(resolved_path_or_none, is_relative_path)``.
    """
    raw = str(raw_val or "").strip().strip('"').strip("'")
    if not raw:
        return None, False

    lower = raw.lower()
    if lower.startswith("http://") or lower.startswith("https://"):
        return None, False

    is_relative = False
    if lower.startswith("file://"):
        # Normalize backslashes and escape '#' / '?' before urlparse so filenames with '#' aren't truncated
        uri_safe = raw.replace("\\", "/").replace("#", "%23").replace("?", "%3F")
        parsed = urlparse(uri_safe)
        netloc = unquote(parsed.netloc or "")
        url_path = unquote(parsed.path or "")
        if netloc and netloc.lower() != "localhost":
            # Handle malformed Windows URIs like file://C:/path or file://C:\path
            if re.match(r"^[A-Za-z]:($|[/\\])", netloc):
                url_path = f"{netloc}{url_path}"
            else:
                url_path = f"//{netloc}{url_path}"
        # On Windows file:///C:/... (or file:///C:\...) leaves a leading slash before drive letter.
        if re.match(r"^/[A-Za-z]:[/\\]", url_path):
            url_path = url_path[1:]
        cand = Path(url_path)
    elif raw.startswith("~"):
        cand = Path(raw.replace("\\", "/")).expanduser()
    else:
        is_win_abs = bool(re.match(r"^[A-Za-z]:[/\\]", raw) or raw.startswith("\\\\"))
        if is_win_abs:
            cand = Path(raw)
        else:
            norm_raw = raw.replace("\\", "/")
            cand = Path(norm_raw)
            if not cand.is_absolute():
                is_relative = True
                if base_dir is None:
                    return None, True
                cand = base_dir / cand

    try:
        resolved = cand.resolve()
        if is_relative and base_dir is not None:
            if not is_path_within(resolved, base_dir):
                return None, True
        if (
            resolved.exists()
            and resolved.is_file()
            and resolved.suffix.lower() in _RIS_ATTACHMENT_EXTENSIONS
        ):
            return resolved, is_relative
    except (OSError, ValueError):
        return None, is_relative
    return None, is_relative


@dataclass
class RisRecord:
    """Structured representation of a single RIS bibliography entry."""

    index: int
    entry_type: str = "GEN"
    title: str = ""
    authors: list[str] = field(default_factory=list)
    year: str = ""
    publication: str = ""
    volume: str = ""
    issue: str = ""
    pages: str = ""
    doi: str = ""
    url: str = ""
    abstract: str = ""
    notes: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    raw_attachments: list[str] = field(default_factory=list)
    resolved_attachment: Path | None = None
    attachment_status: str = "none"  # "found" | "missing" | "none"
    unresolved_paths: list[str] = field(default_factory=list)
    has_relative_attachment: bool = False
    matched_upload_key: str = ""

    def to_preview_dict(self) -> dict[str, Any]:
        att_name = (
            self.resolved_attachment.name
            if self.resolved_attachment
            else (Path(self.matched_upload_key).name if self.matched_upload_key else "")
        )
        return {
            "index": self.index,
            "entry_type": self.entry_type,
            "title": self.title or f"未命名条目 #{self.index + 1}",
            "authors": self.authors,
            "author_display": format_authors_display(self.authors),
            "year": self.year,
            "publication": self.publication,
            "doi": self.doi,
            "keywords": self.keywords,
            "has_abstract": bool(self.abstract.strip()),
            "attachment_status": self.attachment_status,
            "attachment_name": att_name,
            "attachment_path": str(self.resolved_attachment) if self.resolved_attachment else "",
            "unresolved_paths": self.unresolved_paths,
            "has_relative_attachment": self.has_relative_attachment,
            "matched_upload_key": self.matched_upload_key,
        }


def _dedupe_preserve_order(items: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        s = item.strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _first_non_empty(tags: dict[str, list[str]], keys: tuple[str, ...]) -> str:
    for k in keys:
        for val in tags.get(k, ()):
            s = val.strip()
            if s:
                return s
    return ""


@dataclass
class _UploadLookups:
    exact_paths: dict[str, Path] = field(default_factory=dict)
    base_paths: dict[str, Path | None] = field(default_factory=dict)
    exact_keys: dict[str, str] = field(default_factory=dict)
    base_keys: dict[str, str | None] = field(default_factory=dict)
    suffixes: dict[str, str | None] = field(default_factory=dict)


def _build_upload_lookups(
    uploaded_rel_paths: set[str] | None,
    uploaded_file_map: dict[str, Path] | None,
) -> _UploadLookups:
    lk = _UploadLookups()
    if uploaded_file_map:
        for raw_key, path in uploaded_file_map.items():
            norm_k = normalize_rel_key(raw_key)
            if not norm_k:
                continue
            lk.exact_paths[norm_k] = path
            lk.exact_keys[norm_k] = raw_key
            base = normalize_rel_key(Path(norm_k).name)
            if base in lk.base_paths:
                lk.base_paths[base] = None
                lk.base_keys[base] = None
            else:
                lk.base_paths[base] = path
                lk.base_keys[base] = raw_key
    if uploaded_rel_paths:
        for raw_key in uploaded_rel_paths:
            norm_k = normalize_rel_key(raw_key)
            if not norm_k:
                continue
            if norm_k not in lk.exact_keys:
                lk.exact_keys[norm_k] = raw_key
            base = normalize_rel_key(Path(norm_k).name)
            if base in lk.base_keys:
                if lk.base_keys[base] != raw_key:
                    lk.base_keys[base] = None
            else:
                lk.base_keys[base] = raw_key
    # Only use an unambiguous multi-component suffix; never guess between two attachments.
    for key in lk.exact_keys:
        parts = key.split("/")
        for n in range(2, min(len(parts), 16) + 1):
            suffix = "/".join(parts[-n:])
            if suffix in lk.suffixes and lk.suffixes[suffix] != key:
                lk.suffixes[suffix] = None
            else:
                lk.suffixes[suffix] = key
    return lk


def _match_uploaded_candidate(
    cand: str, lk: _UploadLookups
) -> tuple[Path | None, str]:
    low = cand.strip().lower()
    if not low or low.startswith("http://") or low.startswith("https://"):
        return None, ""
    norm = normalize_rel_key(cand)
    if not norm:
        return None, ""

    if norm not in lk.exact_keys and ".." not in norm.split("/"):
        parts = norm.split("/")
        for n in range(min(len(parts), 16), 1, -1):
            matched = lk.suffixes.get("/".join(parts[-n:]))
            if matched:
                norm = matched
                break
    if norm in lk.exact_paths:
        p = lk.exact_paths[norm]
        try:
            if p.exists() and p.is_file() and p.suffix.lower() in _RIS_ATTACHMENT_EXTENSIONS:
                return p, lk.exact_keys.get(norm, norm)
        except (OSError, ValueError):
            pass
    if norm in lk.exact_keys and Path(norm).suffix.lower() in _RIS_ATTACHMENT_EXTENSIONS:
        return None, lk.exact_keys[norm]

    base = normalize_rel_key(Path(norm).name)
    if base in lk.base_paths and lk.base_paths[base] is not None:
        p = lk.base_paths[base]
        try:
            if p is not None and p.exists() and p.is_file() and p.suffix.lower() in _RIS_ATTACHMENT_EXTENSIONS:
                return p, lk.base_keys.get(base) or base
        except (OSError, ValueError):
            pass
    if base in lk.base_keys and lk.base_keys[base] is not None:
        matched_key = lk.base_keys[base] or ""
        if Path(matched_key).suffix.lower() in _RIS_ATTACHMENT_EXTENSIONS:
            return None, matched_key

    return None, ""


def _build_ris_record(
    index: int,
    tags: dict[str, list[str]],
    base_dir: Path | None,
    lookups: _UploadLookups | None = None,
) -> RisRecord:
    entry_type = _first_non_empty(tags, ("TY",)) or "GEN"
    title = _first_non_empty(tags, ("TI", "T1", "ST", "CT"))
    authors = _dedupe_preserve_order(
        [*tags.get("AU", []), *tags.get("A1", [])]
    )

    year = ""
    for yk in ("PY", "Y1", "DA"):
        for raw_y in tags.get(yk, ()):
            m = YEAR_RE.search(raw_y)
            if m:
                year = m.group(1)
                break
        if year:
            break

    publication = _first_non_empty(tags, ("T2", "JO", "JF", "JA", "PB"))
    volume = _first_non_empty(tags, ("VL",))
    issue = _first_non_empty(tags, ("IS",))
    sp = _first_non_empty(tags, ("SP",))
    ep = _first_non_empty(tags, ("EP",))
    pages = f"{sp}-{ep}" if (sp and ep) else sp
    doi = _first_non_empty(tags, ("DO",))
    url = _first_non_empty(tags, ("UR",))

    ab_parts = [v.strip() for v in (*tags.get("AB", []), *tags.get("N2", [])) if v.strip()]
    abstract = "\n\n".join(_dedupe_preserve_order(ab_parts))

    notes = _dedupe_preserve_order(
        [_strip_html_note(v) for v in tags.get("N1", []) if _strip_html_note(v)]
    )

    kw_raw: list[str] = []
    for k in tags.get("KW", []):
        for part in re.split(r"[;；]", k):
            if part.strip():
                kw_raw.append(part.strip())
    keywords = _dedupe_preserve_order(kw_raw)

    raw_attachments: list[str] = []
    for key in ("L1", "L2", "L4"):
        for val in tags.get(key, []):
            stripped = val.strip()
            if not stripped:
                continue
            low = stripped.lower()
            if key in ("L2", "L4") and (low.startswith("http://") or low.startswith("https://")):
                continue
            raw_attachments.append(stripped)

    found_paths: list[Path] = []
    matched_upload_entries: list[tuple[Path | None, str]] = []
    unresolved_paths: list[str] = []
    has_relative = False
    for raw_att in raw_attachments:
        # Handle occasional semicolon-delimited multi-attachments if full value isn't a file
        candidates = [raw_att]
        if ";" in raw_att:
            full_u = _match_uploaded_candidate(raw_att, lookups) if lookups else (None, "")
            full_r, _ = resolve_attachment_path(raw_att, base_dir=base_dir)
            if full_u == (None, "") and full_r is None:
                candidates = [c.strip() for c in raw_att.split(";") if c.strip()]

        for cand in candidates:
            low_c = cand.strip().lower()
            if not low_c or low_c.startswith("http://") or low_c.startswith("https://"):
                continue

            if lookups is not None:
                u_path, u_key = _match_uploaded_candidate(cand, lookups)
                if u_path is not None or u_key:
                    matched_upload_entries.append((u_path, u_key))
                    if u_path is not None:
                        found_paths.append(u_path)
                    continue

            c_res, c_rel = resolve_attachment_path(cand, base_dir=base_dir)
            has_relative = has_relative or c_rel
            if c_res is not None:
                found_paths.append(c_res)
            else:
                unresolved_paths.append(cand)

    chosen: Path | None = None
    matched_upload_key = ""
    if found_paths:
        pdf_matches = [p for p in found_paths if p.suffix.lower() == ".pdf"]
        chosen = pdf_matches[0] if pdf_matches else found_paths[0]
        for up_p, up_k in matched_upload_entries:
            if up_p == chosen:
                matched_upload_key = up_k
                break
        att_status = "found"
    elif matched_upload_entries:
        pdf_keys = [k for _, k in matched_upload_entries if Path(k).suffix.lower() == ".pdf"]
        matched_upload_key = pdf_keys[0] if pdf_keys else matched_upload_entries[0][1]
        att_status = "found"
    elif unresolved_paths:
        att_status = "missing"
    else:
        att_status = "none"

    return RisRecord(
        index=index,
        entry_type=entry_type,
        title=title,
        authors=authors,
        year=year,
        publication=publication,
        volume=volume,
        issue=issue,
        pages=pages,
        doi=doi,
        url=url,
        abstract=abstract,
        notes=notes,
        keywords=keywords,
        raw_attachments=raw_attachments,
        resolved_attachment=chosen,
        attachment_status=att_status,
        unresolved_paths=unresolved_paths,
        has_relative_attachment=has_relative,
        matched_upload_key=matched_upload_key,
    )


def parse_ris_text(
    text: str,
    base_dir: Path | None = None,
    uploaded_rel_paths: set[str] | None = None,
    uploaded_file_map: dict[str, Path] | None = None,
) -> list[RisRecord]:
    """Parse RIS text into structured ``RisRecord`` objects."""
    lookups = (
        _build_upload_lookups(uploaded_rel_paths, uploaded_file_map)
        if (uploaded_rel_paths or uploaded_file_map)
        else None
    )
    records: list[RisRecord] = []
    cur_tags: dict[str, list[str]] = {}
    last_tag: str | None = None

    def _flush() -> None:
        nonlocal cur_tags, last_tag
        if cur_tags:
            records.append(
                _build_ris_record(len(records), cur_tags, base_dir, lookups=lookups)
            )
            cur_tags = {}
        last_tag = None

    for raw_line in text.lstrip("\ufeff").splitlines():
        line = raw_line.rstrip("\r\n")
        m = RIS_TAG_RE.match(line)
        if m:
            tag, value = m.group(1), m.group(2).strip()
            if tag == "ER":
                _flush()
                continue
            if tag == "TY" and cur_tags:
                _flush()
            cur_tags.setdefault(tag, []).append(value)
            last_tag = tag
        else:
            cont = line.strip()
            if cont and last_tag and last_tag in cur_tags and last_tag in PROSE_TAGS:
                sep = "\n" if last_tag in {"AB", "N1", "N2"} else " "
                cur_tags[last_tag][-1] = f"{cur_tags[last_tag][-1]}{sep}{cont}".strip()

    _flush()
    return records


def choose_attachment_filename(record: RisRecord, src_path: Path) -> str:
    """Pick a clean target filename, falling back to paper title if source stem is generic."""
    ext = src_path.suffix.lower()
    raw_stem = src_path.stem.strip()
    if GENERIC_STEM_RE.match(raw_stem) and record.title.strip():
        stem = sanitize_stem(record.title)
    else:
        stem = sanitize_stem(raw_stem or record.title or f"ris_item_{record.index + 1}")
    return f"{stem}{ext}"


def _untitled_record_fingerprint(record: RisRecord) -> str:
    """Compute a stable short content fingerprint for an untitled RIS record, or '' if empty."""
    payload: dict[str, Any] = {}
    if record.entry_type and record.entry_type != "GEN":
        payload["entry_type"] = record.entry_type
    for field_name in (
        "authors",
        "year",
        "publication",
        "volume",
        "issue",
        "pages",
        "doi",
        "url",
        "abstract",
        "notes",
        "keywords",
        "raw_attachments",
    ):
        val = getattr(record, field_name)
        if val:
            payload[field_name] = val
    if not payload:
        return ""
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:8]


def _fallback_record_title(record: RisRecord, *, label: str = "未命名文献") -> str:
    """Return record title, or a content-fingerprinted / index-based fallback for untitled items."""
    if record.title.strip():
        return record.title.strip()
    fp = _untitled_record_fingerprint(record)
    if fp:
        return f"{label} [{fp}]"
    return f"{label} #{record.index + 1}"


def render_ris_markdown_card(record: RisRecord) -> str:
    """Render a clean Markdown bibliographic card for entries without a local attachment."""
    title = _fallback_record_title(record, label="未命名文献")
    lines: list[str] = [f"# {title}", ""]
    if record.authors:
        lines.append(f"- 作者：{'、'.join(record.authors)}")
    if record.year:
        lines.append(f"- 年份：{record.year}")
    if record.publication:
        lines.append(f"- 出处：{record.publication}")
    loc_parts = [p for p in (record.volume and f"卷 {record.volume}", record.issue and f"期 {record.issue}", record.pages and f"页 {record.pages}") if p]
    if loc_parts:
        lines.append(f"- 卷期页码：{' · '.join(loc_parts)}")
    if record.doi:
        lines.append(f"- DOI：{record.doi}")
    if record.url:
        lines.append(f"- 链接：{record.url}")
    if record.keywords:
        lines.append(f"- 关键词：{', '.join(record.keywords)}")

    if record.abstract.strip():
        lines.extend(["", "## 摘要", "", record.abstract.strip()])
    if record.notes:
        lines.extend(["", "## 笔记"])
        for n in record.notes:
            lines.extend(["", f"- {n}"])
    lines.append("")
    return "\n".join(lines)


def build_annotation_payload(record: RisRecord) -> dict[str, Any]:
    """Build StudioStore annotation fields from a parsed RIS entry."""
    note_parts: list[str] = []
    if record.publication:
        note_parts.append(record.publication)
    if record.volume or record.issue or record.pages:
        loc = "".join(
            [
                f"Vol.{record.volume}" if record.volume else "",
                f"({record.issue})" if record.issue else "",
                f":{record.pages}" if record.pages else "",
            ]
        )
        if loc:
            note_parts.append(loc)
    if record.doi:
        note_parts.append(f"DOI: {record.doi}")
    if record.notes:
        joined_notes = " | ".join(record.notes)
        if len(joined_notes) > 240:
            joined_notes = f"{joined_notes[:237]}..."
        note_parts.append(f"笔记: {joined_notes}")

    return {
        "year_or_date": record.year,
        "author_or_role": format_authors_display(record.authors),
        "tags": record.keywords[:20],
        "note": " · ".join(note_parts),
    }


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _unique_dest_path(dest_dir: Path, filename: str) -> Path:
    cand = dest_dir / filename
    if not cand.exists():
        return cand
    stem = cand.stem
    suffix = cand.suffix
    idx = 1
    while True:
        nxt = dest_dir / f"{stem}_{idx}{suffix}"
        if not nxt.exists():
            return nxt
        idx += 1


def _upsert_ris_annotation_non_destructive(
    studio_store: StudioStore,
    *,
    kb: str,
    project: str,
    rel_path: str,
    record: RisRecord,
) -> None:
    payload = build_annotation_payload(record)
    existing = studio_store.get_annotation(kb, rel_path, project=project)
    merged_tags = list(existing["tags"] or [])
    for t in payload["tags"]:
        if t not in merged_tags and len(merged_tags) < 20:
            merged_tags.append(t)

    studio_store.upsert_annotation(
        kb=kb,
        project=project,
        relative_path=rel_path,
        title=existing["title"] or record.title,
        year_or_date=existing["year_or_date"] or payload["year_or_date"],
        author_or_role=existing["author_or_role"] or payload["author_or_role"],
        tags=merged_tags,
        note=existing["note"] or payload["note"],
    )


def import_ris_records(
    *,
    records: list[RisRecord],
    dest_dir: Path,
    root_dir: Path,
    kb: str,
    project: str,
    studio_store: StudioStore,
    selected_indices: set[int] | None = None,
    create_md_cards: bool = True,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Copy resolved local attachments (read-only on sources) and write metadata cards."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    resolved_root = root_dir.resolve()

    existing_hashes: dict[str, str] = {}
    for p in dest_dir.iterdir():
        try:
            if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in SUPPORTED_EXTENSIONS:
                existing_hashes[_sha256_file(p)] = p.resolve().relative_to(resolved_root).as_posix()
        except (OSError, ValueError):
            continue

    imported_attachments: list[str] = []
    imported_cards: list[str] = []
    skipped_duplicates: list[str] = []
    skipped_no_file: list[str] = []
    skipped_indices: list[int] = []
    errors: list[dict[str, Any]] = []

    target_records = [
        rec
        for rec in records
        if selected_indices is None or rec.index in selected_indices
    ]
    total_target = len(target_records)

    for idx_pos, rec in enumerate(target_records, 1):
        display_title = _fallback_record_title(rec, label="未命名条目")
        if progress_cb is not None:
            progress_cb(
                {
                    "stage": "ris_import",
                    "substage": "importing",
                    "current": idx_pos,
                    "total": total_target,
                    "title": display_title,
                }
            )
        if rec.resolved_attachment is not None:
            try:
                file_hash = _sha256_file(rec.resolved_attachment)
                if file_hash in existing_hashes:
                    dup_rel = existing_hashes[file_hash]
                    _upsert_ris_annotation_non_destructive(
                        studio_store, kb=kb, project=project, rel_path=dup_rel, record=rec
                    )
                    skipped_duplicates.append(dup_rel)
                    skipped_indices.append(rec.index)
                    continue

                fname = choose_attachment_filename(rec, rec.resolved_attachment)
                dest_path = _unique_dest_path(dest_dir, fname)
                shutil.copy2(rec.resolved_attachment, dest_path)
                rel_path = dest_path.resolve().relative_to(resolved_root).as_posix()
                existing_hashes[file_hash] = rel_path
                imported_attachments.append(rel_path)
                _upsert_ris_annotation_non_destructive(
                    studio_store, kb=kb, project=project, rel_path=rel_path, record=rec
                )
            except Exception as exc:
                errors.append({"index": rec.index, "title": display_title, "reason": explain(exc, "save")})
        elif create_md_cards:
            try:
                md_text = render_ris_markdown_card(rec)
                md_bytes = md_text.encode("utf-8")
                md_hash = _sha256_bytes(md_bytes)
                if md_hash in existing_hashes:
                    dup_rel = existing_hashes[md_hash]
                    _upsert_ris_annotation_non_destructive(
                        studio_store, kb=kb, project=project, rel_path=dup_rel, record=rec
                    )
                    skipped_duplicates.append(dup_rel)
                    skipped_indices.append(rec.index)
                    continue

                card_name = f"{sanitize_stem(display_title)}.md"
                dest_path = _unique_dest_path(dest_dir, card_name)
                dest_path.write_bytes(md_bytes)
                rel_path = dest_path.resolve().relative_to(resolved_root).as_posix()
                existing_hashes[md_hash] = rel_path
                imported_cards.append(rel_path)
                _upsert_ris_annotation_non_destructive(
                    studio_store, kb=kb, project=project, rel_path=rel_path, record=rec
                )
            except Exception as exc:
                errors.append({"index": rec.index, "title": display_title, "reason": explain(exc, "save")})
        else:
            skipped_no_file.append(display_title)
            skipped_indices.append(rec.index)

    saved = [*imported_attachments, *imported_cards]
    return {
        "imported_attachments": imported_attachments,
        "imported_cards": imported_cards,
        "saved": saved,
        "skipped_duplicates": skipped_duplicates,
        "skipped_no_file": skipped_no_file,
        "skipped_indices": skipped_indices,
        "errors": errors,
    }
