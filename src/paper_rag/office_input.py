"""Bound Office input before handing it to the Word or spreadsheet reader."""
from __future__ import annotations

from xml.parsers import expat
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from docx import Document

from paper_rag.feedback import InputProblem

XML_LIMIT = 32 * 1024**2
_CHUNK = 64 * 1024


def _reject_declarations(*_):
    raise InputProblem("文档含有不支持的外部声明，请用办公软件另存为普通文档再试。")


def _read_part(archive, item, remaining, *, xml, collect=False):
    if item.compress_type not in (ZIP_STORED, ZIP_DEFLATED) or item.flag_bits & 1:
        raise InputProblem("无法读取加密或特殊压缩的文件，请解密后另存再试。")
    if item.file_size > remaining:
        raise InputProblem("文档展开后过大，请拆分后再试。")
    if xml:
        # Parse in the document's own encoding, including UTF-16. Never resolve entities.
        parser = expat.ParserCreate()
        parser.StartDoctypeDeclHandler = _reject_declarations
        parser.EntityDeclHandler = _reject_declarations
        parser.ExternalEntityRefHandler = _reject_declarations
    chunks = []
    size = 0
    with archive.open(item) as stream:
        while chunk := stream.read(min(_CHUNK, remaining - size + 1)):
            size += len(chunk)
            if size > remaining:
                raise InputProblem("文档展开后过大，请拆分后再试。")
            if xml:
                parser.Parse(chunk, False)
            if collect:
                chunks.append(chunk)
    if size != item.file_size:
        raise InputProblem("文档内容不完整，请重新保存后再试。")
    if xml:
        parser.Parse(b"", True)
    return size, b"".join(chunks)


def word_body(stream):
    """Classification needs only the body, never attachments, comments or document properties."""
    with ZipFile(stream) as archive:
        return _read_part(archive, archive.getinfo("word/document.xml"),
                          XML_LIMIT, xml=True, collect=True)[1]


def validate_package(stream, *, spreadsheet):
    with ZipFile(stream) as archive:
        seen = set()
        # Images can be large in Word. Keep a separate aggregate XML budget.
        remaining = XML_LIMIT if spreadsheet else 256 * 1024**2
        xml_budget = XML_LIMIT
        for entry in archive.infolist():
            if entry.filename in seen or len(seen) >= 10000:
                raise InputProblem("文档内部文件重复或过多，请另存后再试。")
            seen.add(entry.filename)
            xml = entry.filename.lower().endswith((".xml", ".rels"))
            size, _ = _read_part(archive, entry, min(remaining, xml_budget) if xml else remaining, xml=xml)
            remaining -= size
            if xml:
                xml_budget -= size
    stream.seek(0)


def read_word(path):
    with path.open("rb") as stream:
        validate_package(stream, spreadsheet=False)
        return Document(stream)
