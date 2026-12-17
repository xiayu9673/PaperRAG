"""Small synthetic Office fixtures. No real research files are used."""
import base64
import io
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from openpyxl import Workbook

from paper_rag import office_input
from paper_rag.feedback import InputProblem
from paper_rag.review_rules import terms_from_upload


def table(ext, value):
    rows = [["标准写法", "已知错写"], ["村镇", value]]
    if ext == "xlsx":
        stream = io.BytesIO()
        book = Workbook()
        for row in rows:
            book.active.append(row)
        book.save(stream)
        data = stream.getvalue()
    else:
        data = ("标准写法,已知错写\n村镇,"+value).encode()
    return dict(filename="terms."+ext, base64=base64.b64encode(data).decode())


@pytest.mark.parametrize("ext", ["csv", "xlsx"])
def test_formula_and_literal_terms(ext):
    for value in ("=1+2", "  +CMD", "-2+3+CMD", "@SUM(A1)", "村正、+CMD", "＋SUM(1)"):
        with pytest.raises(InputProblem, match="公式"):
            terms_from_upload(table(ext,value))
    for text in ("+教育","@乡村观察","-1.5","C++"):
        assert terms_from_upload(table(ext,text))[0]["alias"] == text


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_xml_declarations_rejected_before_office_reader(encoding):
    stream=io.BytesIO()
    with ZipFile(stream,"w",compression=ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", '<!DOCTYPE doc><doc/>'.encode(encoding))
    with pytest.raises(InputProblem):
        office_input.word_body(stream)
    with pytest.raises(InputProblem):
        office_input.validate_package(stream,spreadsheet=True)


def test_expanded_byte_budget_including_unexpected_stream_lengths(monkeypatch):
    stream=io.BytesIO()
    with ZipFile(stream,"w",compression=ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", "<doc>hello</doc>")
        z.writestr("data.bin", b"12345")
    monkeypatch.setattr(office_input,"XML_LIMIT",20)
    with pytest.raises(InputProblem, match="过大"):
        office_input.validate_package(stream,spreadsheet=True)
    monkeypatch.setattr(ZipFile,"open",lambda *_:io.BytesIO(b"<doc>"+b" "*24+b"</doc>"))
    with pytest.raises(InputProblem, match="过大"):
        office_input.word_body(stream)
