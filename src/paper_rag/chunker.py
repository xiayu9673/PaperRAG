"""Dual-strategy academic chunking for Theory Literature vs Primary Sources.

- Theory literature (`chunk_theory_document`): cleans PDF line-wrap hyphens and
  chunks along paragraph/sentence boundaries while preserving exact page ranges
  and section headings.
- Primary sources (`chunk_primary_document`): NEVER rewrites or polishes
  verbatim text; prioritizes interview speaker-turn and paragraph boundaries so
  quotes remain intact with exact line/page locations.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from paper_rag.parsers import ParsedBlock, ParsedDocument

# Sentence splitters preserving trailing punctuation (Chinese + English)
SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？；!?])\s*|(?<=\.)\s+(?=[A-Z0-9\"'“‘(])")

# Speaker turn / timestamp line markers commonly seen in fieldwork transcripts
SPEAKER_LINE_RE = re.compile(
    r"^(?![A-Za-z][A-Za-z0-9+.-]*://)(?:"
    r"(?:访谈员|受访者|采访者|研究者|调查员|记录员|主持|提问|回答|问|答)[^:：\n]{0,12}[:：]"
    r"|[QA]\d*\s*[:：]"
    r"|\[\d{1,2}:\d{2}(?::\d{2})?\]"
    r"|\d{1,2}:\d{2}(?::\d{2})?\s+"
    r"|[\u4e00-\u9fffA-Za-z0-9_\-]{1,12}[:：]\s*"
    r")"
)


@dataclass
class TextChunk:
    chunk_index: int
    content: str
    section: str
    location: str
    page_start: int | None = None
    page_end: int | None = None
    line_start: int | None = None
    line_end: int | None = None
    # Temporary provenance for the overlap between PDF batches, not persisted.
    page_ends: tuple[tuple[int, int], ...] = field(default=(), repr=False, compare=False)

    def suffix_page(self, suffix: str) -> int | None:
        if self.page_ends and self.content.endswith(suffix):
            start = len(self.content) - len(suffix)
            for end, page in self.page_ends:
                if start < end:
                    return page
        return self.page_start


@dataclass
class _AtomicUnit:
    text: str
    section: str
    page_start: int | None = None
    page_end: int | None = None
    line_start: int | None = None
    line_end: int | None = None
    para_start: int | None = None
    para_end: int | None = None
    page_label: str = ""
    starts_section: bool = False


def _format_location(units: list[_AtomicUnit]) -> tuple[str, int | None, int | None, int | None, int | None]:
    pages = [p for u in units for p in (u.page_start, u.page_end) if p is not None]
    lines = [l for u in units for l in (u.line_start, u.line_end) if l is not None]
    paras = [p for u in units for p in (u.para_start, u.para_end) if p is not None]

    page_start = min(pages) if pages else None
    page_end = max(pages) if pages else None
    line_start = min(lines) if lines else None
    line_end = max(lines) if lines else None

    if units and units[0].page_label:
        loc = units[0].page_label
        if line_start is not None:
            loc += f" · L{line_start}" + (f"-L{line_end}" if line_end != line_start else "")
    elif page_start is not None:
        loc = f"p.{page_start}" if page_start == page_end else f"p.{page_start}-{page_end}"
    elif line_start is not None:
        loc = f"L{line_start}" if line_start == line_end else f"L{line_start}-L{line_end}"
    elif paras:
        ps, pe = min(paras), max(paras)
        loc = f"¶{ps}" if ps == pe else f"¶{ps}-¶{pe}"
    else:
        loc = ""

    return loc, page_start, page_end, line_start, line_end


def _clean_theory_pdf_text(text: str) -> str:
    # Merge English hyphenated line breaks ("institu-\ntional" -> "institutional")
    cleaned = re.sub(r"(?<=[A-Za-z])-\n(?=[A-Za-z])", "", text)
    # Collapse excessive vertical blank lines
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _split_sentences_lossless(text: str) -> list[str]:
    """Split text at sentence boundaries while preserving all original whitespace."""
    parts: list[str] = []
    last = 0
    for m in SENTENCE_SPLIT_RE.finditer(text):
        end = m.end()
        if end > last:
            parts.append(text[last:end])
            last = end
    if last < len(text):
        parts.append(text[last:])
    return parts


def _validate_chunk_params(chunk_size: int, chunk_overlap: int) -> tuple[int, int]:
    """Validate chunking parameters: require positive chunk_size and 0 <= chunk_overlap < chunk_size."""
    size = int(chunk_size)
    if size <= 0:
        raise ValueError(f"chunk_size 必须为正整数（> 0），当前值：{chunk_size!r}")
    overlap = max(0, min(int(chunk_overlap), size - 1))
    return size, overlap


def _split_oversized_unit(unit: _AtomicUnit, max_len: int) -> list[_AtomicUnit]:
    """Split a single long unit along sentence boundaries without mutating characters."""
    max_len = int(max_len)
    if max_len <= 0:
        raise ValueError(f"chunk_size 必须为正整数（> 0），当前值：{max_len!r}")
    text = unit.text
    if len(text) <= max_len:
        return [unit]

    parts = [p for p in _split_sentences_lossless(text) if p]
    if len(parts) <= 1:
        # Hard split fallback for unbroken text (e.g., long raw transcript line)
        out: list[_AtomicUnit] = []
        for start in range(0, len(text), max_len):
            seg = text[start : start + max_len]
            if seg.strip():
                out.append(
                    _AtomicUnit(
                        text=seg,
                        section=unit.section,
                        page_start=unit.page_start,
                        page_end=unit.page_end,
                        line_start=unit.line_start,
                        line_end=unit.line_end,
                        para_start=unit.para_start,
                        para_end=unit.para_end,
                    )
                )
        return out

    out = []
    buf = ""
    for part in parts:
        if len(part) > max_len:
            if buf.strip():
                out.append(
                    _AtomicUnit(
                        text=buf,
                        section=unit.section,
                        page_start=unit.page_start,
                        page_end=unit.page_end,
                        line_start=unit.line_start,
                        line_end=unit.line_end,
                        para_start=unit.para_start,
                        para_end=unit.para_end,
                    )
                )
                buf = ""
            for start in range(0, len(part), max_len):
                seg = part[start : start + max_len]
                if seg.strip():
                    out.append(
                        _AtomicUnit(
                            text=seg,
                            section=unit.section,
                            page_start=unit.page_start,
                            page_end=unit.page_end,
                            line_start=unit.line_start,
                            line_end=unit.line_end,
                            para_start=unit.para_start,
                            para_end=unit.para_end,
                        )
                    )
            continue

        if buf and len(buf) + len(part) > max_len:
            out.append(
                _AtomicUnit(
                    text=buf,
                    section=unit.section,
                    page_start=unit.page_start,
                    page_end=unit.page_end,
                    line_start=unit.line_start,
                    line_end=unit.line_end,
                    para_start=unit.para_start,
                    para_end=unit.para_end,
                )
            )
            buf = part
        else:
            buf += part

    if buf.strip():
        out.append(
            _AtomicUnit(
                text=buf,
                section=unit.section,
                page_start=unit.page_start,
                page_end=unit.page_end,
                line_start=unit.line_start,
                line_end=unit.line_end,
                para_start=unit.para_start,
                para_end=unit.para_end,
            )
        )
    return out


def _pack_units(
    units: list[_AtomicUnit], chunk_size: int, chunk_overlap: int, joiner: str = "\n\n", *, split_sections: bool = False
) -> list[TextChunk]:
    chunk_size, chunk_overlap = _validate_chunk_params(chunk_size, chunk_overlap)
    if not units:
        return []

    chunks: list[TextChunk] = []
    buf: list[_AtomicUnit] = []
    buf_len = 0

    def emit() -> None:
        if not buf:
            return
        raw = joiner.join(u.text for u in buf)
        content = raw.strip()
        if not content:
            return
        loc, ps, pe, ls, le = _format_location(buf)
        page_ends = []
        if ps is not None and ps != pe:
            offset = len(raw.lstrip()) - len(raw)
            for part in buf:
                offset += len(part.text)
                if part.page_start is not None:
                    page_ends.append((offset, part.page_start))
                offset += len(joiner)
        # Pick the most specific non-empty section from buffered units
        section = ""
        for u in buf:
            if u.section:
                section = u.section
        if buf[0].page_label and section.startswith(("[原书页码 ", "[原文页码 ")):
            section = ""
        chunks.append(
            TextChunk(
                chunk_index=len(chunks),
                content=content,
                section=section,
                location=loc,
                page_start=ps,
                page_end=pe,
                line_start=ls,
                line_end=le,
                page_ends=tuple(page_ends),
            )
        )

    for unit in units:
        # Never carry an overlapping paragraph across separate OCR pages or batches.
        if buf and (unit.page_label != buf[-1].page_label
                    or (split_sections and (unit.starts_section or unit.section != buf[-1].section))):
            emit()
            buf = []
            buf_len = 0
        u_len = len(unit.text)
        added_len = u_len if not buf else u_len + len(joiner)

        if buf and buf_len + added_len > chunk_size:
            emit()
            # Keep trailing overlap units up to chunk_overlap characters
            overlap_buf: list[_AtomicUnit] = []
            overlap_len = 0
            if chunk_overlap > 0:
                for prev in reversed(buf):
                    cand_len = len(prev.text) + (len(joiner) if overlap_buf else 0)
                    if overlap_len + cand_len > chunk_overlap and overlap_buf:
                        break
                    overlap_buf.insert(0, prev)
                    overlap_len += cand_len
                    if overlap_len >= chunk_overlap:
                        break
                # Avoid infinite growth if single overlap unit already fills chunk_size
                if overlap_len + u_len + len(joiner) > chunk_size * 1.35:
                    overlap_buf = []
                    overlap_len = 0
            buf = overlap_buf
            buf_len = overlap_len

        buf.append(unit)
        buf_len += u_len if len(buf) == 1 else u_len + len(joiner)

    emit()
    return chunks


def _theory_block_to_units(block: ParsedBlock, is_pdf: bool, max_len: int) -> list[_AtomicUnit]:
    text = _clean_theory_pdf_text(block.text) if is_pdf else block.text.strip()
    if not text:
        return []
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    units: list[_AtomicUnit] = []
    for para in paragraphs:
        unit = _AtomicUnit(
            text=para,
            section=block.section,
            page_start=block.page_start,
            page_end=block.page_end,
            line_start=block.line_start,
            line_end=block.line_end,
            para_start=block.para_start,
            para_end=block.para_end,
        )
        units.extend(_split_oversized_unit(unit, max_len=max_len))
    return units


def _primary_block_to_units(block: ParsedBlock, max_len: int) -> list[_AtomicUnit]:
    """Split primary source block at speaker turns / lines without altering verbatim wording."""
    raw = block.text
    if not raw.strip():
        return []

    raw_lines = raw.splitlines()
    base_line = block.line_start

    # Group consecutive lines into speaker turns (preserving exact line numbers)
    turn_groups: list[tuple[list[str], int | None, int | None]] = []
    cur_lines: list[str] = []
    cur_start: int | None = None

    for offset, line in enumerate(raw_lines):
        cur_line_no = (base_line + offset) if base_line is not None else None
        is_speaker = bool(SPEAKER_LINE_RE.match(line.strip()))

        if is_speaker and cur_lines:
            end_no = (cur_line_no - 1) if cur_line_no is not None else None
            turn_groups.append((cur_lines, cur_start, end_no))
            cur_lines = [line]
            cur_start = cur_line_no
        else:
            if cur_start is None:
                cur_start = cur_line_no
            cur_lines.append(line)

    if cur_lines:
        end_no = (
            (base_line + len(raw_lines) - 1)
            if base_line is not None
            else block.line_end
        )
        turn_groups.append((cur_lines, cur_start, end_no))

    units: list[_AtomicUnit] = []
    for lines_group, ls, le in turn_groups:
        group_text = "\n".join(lines_group)
        if not group_text.strip():
            continue
        unit = _AtomicUnit(
            text=group_text,
            section=block.section,
            page_start=block.page_start,
            page_end=block.page_end,
            line_start=ls if ls is not None else block.line_start,
            line_end=le if le is not None else block.line_end,
            para_start=block.para_start,
            para_end=block.para_end,
        )
        units.extend(_split_oversized_unit(unit, max_len=max_len))

    return units


def _section_blocks(doc: ParsedDocument):
    # Keep page-sized originals intact for quote validation and overlay geometry.
    for block in doc.blocks:
        if not block.section_spans:
            yield block
            continue
        spans = block.section_spans
        for i, (start, section) in enumerate(spans):
            stop = spans[i + 1][0] if i + 1 < len(spans) else len(block.text)
            yield replace(block, section=section, text=block.text[start:stop], section_spans=(),
                          starts_section=bool(i) or block.starts_section)


def chunk_theory_document(
    doc: ParsedDocument, chunk_size: int = 750, chunk_overlap: int = 120
) -> list[TextChunk]:
    """Chunk theoretical literature with page/section preservation."""
    chunk_size, chunk_overlap = _validate_chunk_params(chunk_size, chunk_overlap)
    is_pdf = doc.source_path.suffix.lower() == ".pdf"
    units: list[_AtomicUnit] = []
    for block in _section_blocks(doc):
        parts = _theory_block_to_units(block, is_pdf=is_pdf, max_len=chunk_size)
        if parts:
            parts[0].starts_section = block.starts_section
        for part in parts:
            part.page_label = block.page_label
        units.extend(parts)
    return _pack_units(units, chunk_size=chunk_size, chunk_overlap=chunk_overlap, joiner="\n\n",
                       split_sections=doc.source_path.suffix.lower() == ".pdf")


def chunk_primary_document(
    doc: ParsedDocument, chunk_size: int = 550, chunk_overlap: int = 100
) -> list[TextChunk]:
    """Chunk primary fieldwork/archival materials with verbatim text preservation."""
    chunk_size, chunk_overlap = _validate_chunk_params(chunk_size, chunk_overlap)
    units: list[_AtomicUnit] = []
    for block in _section_blocks(doc):
        parts = _primary_block_to_units(block, max_len=chunk_size)
        if parts:
            parts[0].starts_section = block.starts_section
        for part in parts:
            part.page_label = block.page_label
        units.extend(parts)
    return _pack_units(units, chunk_size=chunk_size, chunk_overlap=chunk_overlap, joiner="\n\n",
                       split_sections=doc.source_path.suffix.lower() == ".pdf")
