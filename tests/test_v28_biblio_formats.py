"""Synthetic exports only. None of these records refers to a real library."""

import csv
import io
import json
import socket
from pathlib import Path

import pytest

from paper_rag import biblio_formats as bib
from paper_rag.feedback import InputProblem

PRIVATE = "仅供测试的私密段"
AUTHOR = "欧阳月、Smith, Jane Ann、河岸观察组、Islands and Ports、张波"
ROW = {
    "title": "第一行 第二行 & 港口",
    "author": AUTHOR,
    "year": "2027",
    "venue": "合成集刊",
    "volume": "17",
    "issue": "28",
    "journal_page_range": "149-171+161",
    "doi": "10.1234/harbor_1",
}
RIS = f"""TY  - CHAP
ID  - {PRIVATE}
TI  - 第一行
      第二行 & 港口
T2  - 合成集刊（第２８期）
AU  - 欧阳，月
A1  - Smith,Jane Ann
AU  - 河岸观察组,
AU  - Islands and Ports
AU  - 张波
PY  - 2027/08/01/
VL  - 17
SP  - 149
EP  - 171+161
DO  - https://doi.org/10.1234/Harbor_1
N1  - {PRIVATE}，续页 88
      续页 205
L1  - file:///{PRIVATE}/fake.pdf
L2  - ../../{PRIVATE}/fake.pdf
UR  - https://synthetic.invalid/{PRIVATE}
ER  -
"""
CSL = {
    "id": PRIVATE,
    "title": "第一行\n第二行 & 港口",
    "type": "article-journal",
    "author": [
        {"family": "欧阳", "given": "月"},
        {"family": "Smith", "given": "Jane Ann"},
        {"literal": "河岸观察组"},
        {"literal": "Islands and Ports"},
        {"family": "张波"},
    ],
    "issued": {"date-parts": [[2027, 8, 1]]},
    "volume": 17,
    "issue": 28,
    "page": "149–171＋161",
    "container-title": "合成集刊",
    "DOI": "doi：10.1234/Harbor_1",
    "note": PRIVATE,
    "abstract": PRIVATE,
    "URL": "https://synthetic.invalid/" + PRIVATE,
    "file": "file:///" + PRIVATE,
    "attachments": [PRIVATE],
}
BIB = r"""% 仅供测试的私密段
@comment{ignored @article{x, title={仅供测试的私密段}}}
@incollection{never-copy-id,
   title = "第一行
         第二行 \& {港口}",
   author = {欧阳, 月 and Smith, Jane Ann and {河岸观察组} and {Islands and Ports}
     and 张波},
   booktitle = {{合成集刊}（第28期）}, year = 2027, volume = {17},
   pages = {149--171+161}, doi = {10.1234/Harbor\_1},
   note = {仅供测试的私密段, title={伪题名}}, url = "https://synthetic.invalid/仅供测试的私密段",
   file = {仅供测试的私密段:C\:\\synthetic\\path.pdf:application/pdf},
}"""


@pytest.mark.parametrize(
    "suffix, raw",
    [
        ("RIS", RIS.replace("\n", "\r\n").encode("utf-8-sig")),
        ("txt", RIS.encode("gb18030")),
        ("ris", RIS.encode("utf-16")),
        ("csljson", json.dumps([CSL]).encode()),
        ("csl-json", json.dumps(CSL).encode()),
        ("json", json.dumps([CSL], ensure_ascii=False).encode("utf-8-sig")),
        ("bib", BIB.encode("utf-8-sig")),
        ("bibtex", BIB.encode()),
    ],
)
def test_only_approved_metadata_no_files_or_requests(monkeypatch, suffix, raw):
    def blocked(*args, **kwargs):
        pytest.fail("本机题录转换不应查找附件或向外发起请求")

    with monkeypatch.context() as guard:
        for method in ("open", "exists", "resolve", "stat"):
            guard.setattr(Path, method, blocked)
        guard.setattr(socket, "create_connection", blocked)
        guard.setattr(socket.socket, "connect", blocked)
        rows = bib.parse_bibliography(f"{PRIVATE}.{suffix}", raw)
    assert rows == [ROW]


def test_ris_no_date_guessing_or_continuation_from_notes():
    raw = """TY  - JOUR
T1  - 含2026年字样的标题
JF  - 合成刊（总第61期）
N1  - 第3期，2023年，接上页+194
SP  - 1
EP  - 7
Y2  - 2028/01/10/
ER  -
TY  - BOOK
TI  - 第二本
Y1  - 2021///
PB  - 不把出版社当刊名
ER  -
"""
    assert bib.parse_bibliography("list.ris", raw.encode()) == [
        {"title": "含2026年字样的标题", "venue": "合成刊（总第61期）", "journal_page_range": "1-7"},
        {"title": "第二本", "year": "2021"},
    ]


def test_indented_note_stays_private_even_when_it_looks_like_metadata():
    raw = RIS.replace("续页 205", "AU  - " + PRIVATE + "\n      IS  - 43")
    assert bib.parse_bibliography("synthetic.ris", raw.encode()) == [ROW]


def test_csl_author_particles_and_missing_year():
    record = {
        "title": "另一条",
        "type": "report",
        "author": [
            {"family": "Berg", "non-dropping-particle": "van den", "given": "María L."},
            {"literal": "近海研究学会"},
            {"family": "Fitch", "given": "Greg", "suffix": "Jr."},
        ],
        "accessed": {"date-parts": [[2031]]},
        "original-date": {"date-parts": [[2021]]},
    }
    assert bib.parse_bibliography("a.json", json.dumps(record).encode()) == [
        {"title": "另一条", "author": "van den Berg, María L.、近海研究学会、Fitch, Greg, Jr."},
    ]


def test_csl_series_with_explicit_numeric_issue_and_embedded_issue():
    record = dict(CSL, **{"container-title": "合成集刊（第28期）"})
    assert bib.parse_bibliography("a.json", json.dumps([record]).encode()) == [ROW]


def test_bibtex_accents_and_quoted_text():
    raw = r"""@article{demo, title = "Observations on \"Bays\" and {C}af\'{e}s",
        author = {M{\"u}ller, Tom and Pe\~na, Andr\'e and Fran\c{c}ais, Zo\"e},
        note = {\private{do not parse}}}"""
    assert bib.parse_bibliography("example.bib", raw.encode()) == [
        {"title": 'Observations on "Bays" and Cafés', "author": "Müller, Tom、Peña, André、Français, Zoë"},
    ]


def test_bibtex_zotero_escapes_and_grouping():
    raw = r"""@article(example,
        title = {The {ABC} \& \{demo\} 50\% \#2},
        journal = "Some {Journal}", volume = 1, number = {S1},
        author = {{Water and {Land} Studies} and de Groot, Jean-Marie and O'Neil, Pat},
        month = apr,
        pages = {S1--S12, S25--S28}
    )
    @book{b, title="小册子", date="1980-12"}
    """
    assert bib.parse_bibliography("z.bib", raw.encode()) == [
        {
            "title": "The ABC & {demo} 50% #2",
            "venue": "Some Journal",
            "volume": "1",
            "issue": "S1",
            "author": "Water and Land Studies、de Groot, Jean-Marie、O'Neil, Pat",
            "journal_page_range": "S1-S12,S25-S28",
        },
        {"title": "小册子", "year": "1980"},
    ]


@pytest.mark.parametrize("fmt, suffix", [("ris", "ris"), ("csl", "json"), ("bibtex", "bib")])
def test_exchange_round_trip_privacy_and_structural_injection(fmt, suffix):
    # Even data smuggled into the title must not add a field or a new record.
    title = '课题 "甲" {x} \\abc _%&$#^~\r\nER  -\u2028TY  - JOUR\n}, file = {demo}'
    expected = [
        ROW,
        {
            "title": " ".join(title.split()),
            "author": "联合调研组、S. Li、甲、乙",
            "journal_page_range": "1+5-8",
        },
        {"doi": "10.1234/foo.bar"},
        {"title": "独立条目"},
    ]
    rows = [
        dict(
            row,
            note=PRIVATE,
            path=PRIVATE,
            file=PRIVATE,
            url=PRIVATE,
            ID=PRIVATE,
            abstract=PRIVATE,
            relative_path=PRIVATE,
            _internal=PRIVATE,
        )
        for row in expected
    ]
    rows[1]["title"] = title
    data = bib.export_bibliography(rows, fmt)
    assert PRIVATE.encode() not in data
    assert bib.parse_bibliography(f".{suffix}", data) == expected
    if fmt == "csl":
        entries = json.loads(data)
        assert entries[0]["author"][1] == {"family": "Smith", "given": "Jane Ann"}
        assert entries[0]["author"][3] == {"literal": "Islands and Ports"}
        assert entries[0]["issued"] == {"date-parts": [[2027]]}
        assert "issued" not in entries[2]
        assert len({entry["id"] for entry in entries}) == len(entries)
    if fmt == "ris":
        assert data.count(b"\r\nER  -\r\n") == len(rows)
        assert b"SP  - 149\r\nEP  - 171+161" in data
    if fmt == "bibtex":
        assert b"\\abc" not in data and b"@article{ref1," in data


@pytest.mark.parametrize("prefix", ["=", "+", "-", "@", "\t=", "\r\n=", "＝", "＋", "\ufeff@"])
def test_csv_formula_injection_and_private_columns(prefix):
    value = prefix + 'SUM(1,2) "演示"\n下一行'
    raw = bib.export_bibliography(
        [dict(ROW, title=value, author=value, venue=value, tags=PRIVATE, note=PRIVATE, id=PRIVATE)], "csv"
    )
    assert raw.startswith(b"\xef\xbb\xbf") and PRIVATE.encode() not in raw
    (row,) = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    assert tuple(row) == bib.FIELDS
    for key in ("title", "author", "venue"):
        assert row[key].startswith("'") and "下一行" in row[key]


@pytest.mark.parametrize(
    "field, value, expected",
    [
        ("title", " 测试\t题名\r\n换行 ", "测试 题名 换行"),
        ("author", "欧阳月；Jane A. Smith;  某研究院", "欧阳月、Jane A. Smith、某研究院"),
        ("year", "２０２６ 年", "2026"),
        ("venue", "海洋与社会（社科版）", "海洋与社会（社科版）"),
        ("volume", "第３２卷", "32"),
        ("issue", "增刊 2", "增刊 2"),
        ("issue", "（03）", "03"),
        ("doi", " DOI： https://dx.doi.org/10.12345/ABC(23)77-8 ", "10.12345/abc(23)77-8"),
        ("journal_page_range", "第１５—３２＋６８页", "15-32+68"),
        ("journal_page_range", "i–iii, 25-26, 110", "i-iii,25-26,110"),
        ("journal_page_range", "123–9", "123-9"),
        ("journal_page_range", "e23827", "e23827"),
    ],
)
def test_manual_validation_and_explicit_clear(field, value, expected):
    assert bib.validate_field(field, value) == expected
    assert bib.validate_field(field, "") == ""


@pytest.mark.parametrize(
    "field, value",
    [
        ("note", PRIVATE),
        ("title", "x\x00"),
        ("venue", "file:///test"),
        ("title", "x" * 2049),
        ("year", "2023/不确定"),
        ("year", "0000"),
        ("year", True),
        ("author", "甲、、乙"),
        ("issue", "<tag>"),
        ("doi", "10.1/x"),
        ("doi", "10.1234/"),
        ("doi", "10.1234/ABC\nDO  - 10.1234/other"),
        ("doi", "https://invalid.test/10.1234/abc"),
        ("doi", "10.1234/x?access_token=xxx"),
        ("journal_page_range", "1-2+"),
        ("journal_page_range", "35-12"),
        ("volume", "㍻" * 33),
        ("journal_page_range", "封面备注"),
        ("title", {"note": PRIVATE}),
        ("title", "\ud800"),
    ],
)
def test_invalid_edit_no_echo(field, value):
    with pytest.raises(InputProblem) as caught:
        bib.validate_field(field, value)
    assert PRIVATE not in str(caught.value)


@pytest.mark.parametrize(
    "suffix, data",
    [
        ("csv", PRIVATE),
        ("ris", "TY  - JOUR\nTI  - " + PRIVATE),
        ("ris", "TY  - JOUR\nN1  - " + PRIVATE + "\nER  -"),
        ("ris", RIS.replace("VL  - 17", "IS  - 29")),
        ("ris", RIS.replace("VL  - 17", "VL  - 17\nVL  - 18")),
        ("ris", RIS.replace("SP  - 149", "")),
        ("ris", "TI  - no-begin\nER  -"),
        ("json", "[]"),
        ("json", "{}"),
        ("json", "null"),
        ("json", '{"title":"a","title":"b"}'),
        ("json", '{"title":"a","volume":NaN}'),
        ("json", '{"title":"a","author":[{}]}'),
        ("json", '{"title":"a","author":"b"}'),
        ("json", '{"title":"a","itemType":"attachment"}'),
        ("json", '{"title":"a","type":"note"}'),
        ("json", '{"title":"a","issued":{"date-parts":[[]]}}'),
        ("json", "[" * 1500 + "]" * 1500),
        ("bib", "@article{k, title={unterminated}"),
        ("bib", '@misc{k,title="open}'),
        ("bib", "@book{k,title={a},title={b}}"),
        ("bibtex", "@string{secret={x}}"),
        ("bib", "@article{k,title=macro}"),
        ("bib", "@preamble{test}"),
        ("bib", r"@article{k,title={\input{ignored}}}"),
        ("json", '[{"title":"a"}]junk'),
        ("bib", "@article{k,title={" + "{" * 66 + "x" + "}" * 68),
    ],
)
def test_malformed_data_reports_safe_problem(suffix, data):
    with pytest.raises(InputProblem) as caught:
        bib.parse_bibliography(f"{PRIVATE}.{suffix}", data.encode())
    assert PRIVATE not in str(caught.value)


@pytest.mark.parametrize(
    "suffix, data",
    [
        ("ris", RIS + "\nTY  - JOUR\nTI  - " + PRIVATE),
        ("json", json.dumps([CSL, {"note": PRIVATE}])),
        ("json", '[{"title":"x"},{"title":'),
        ("json", '[{"title":"x"},]'),
        ("bib", BIB + "\n@book{invalid, note={x}}"),
    ],
)
def test_partial_import_returns_error_and_record_index(suffix, data):
    with pytest.raises(InputProblem, match="第 2 条") as caught:
        bib.parse_bibliography(f"book.{suffix}", data.encode())
    assert PRIVATE not in str(caught.value)


def test_limits_for_reader_and_writer(monkeypatch):
    for raw in (b"", b"\xff", b" " * (bib.MAX_BYTES + 1)):
        with pytest.raises(InputProblem):
            bib.parse_bibliography("a.json", raw)
    for rows, fmt in (([], "csv"), ([ROW], "other"), ([ROW, {"title": ""}], "ris")):
        with pytest.raises(InputProblem):
            bib.export_bibliography(rows, fmt)
    monkeypatch.setattr(bib, "MAX_ROWS", 1)
    with pytest.raises(InputProblem):
        bib.parse_bibliography("a.ris", (RIS * 2).encode())
    with pytest.raises(InputProblem):
        bib.export_bibliography([ROW, ROW], "csv")
    monkeypatch.setattr(bib, "MAX_BYTES", 128)
    with pytest.raises(InputProblem):
        bib.export_bibliography([ROW], "csl")
