"""Synthetic equivalents of metadata-only journal portal exports."""

import pytest

from paper_rag import biblio_formats as formats
from paper_rag import bibliography
from paper_rag.feedback import InputProblem


def parse(ext, text):
    [row] = formats.parse_bibliography("example." + ext, text.encode())
    return row


RIS = """TY  - 田野季刊
T1  - 沿岸交通协商
A1  - 陈林, 张雨, 欧阳晓
JF  - 田野季刊
Y1  - 2022-03-04 00:00:00.0
SP  - 23
EP  - 33
UR  - https://example.invalid/CN/10.1234/private
N1  - 10.1234/not-evidence
ER  -
"""
BIB = """@article{synthetic,
    title={沿岸交通协商}, author={[陈林, 张雨, 欧阳晓]},
    year={2022}, journal={田野季刊}, pages={23--33},
    doi = https://journal.example.invalid/sample/CN/10.1234/ABC.123
}"""


def test_nonstandard_journal_types_are_corroborated_by_metadata_only():
    expected = {
        "author": "陈林、张雨、欧阳晓",
        "title": "沿岸交通协商",
        "venue": "田野季刊",
        "year": "2022",
        "journal_page_range": "23-33",
    }
    assert parse("ris", RIS) == expected
    assert parse("bib", BIB) == dict(expected, doi="10.1234/abc.123")
    assert "year" not in parse("ris", RIS.replace("2022-03-04 00:00:00.0", ""))


@pytest.mark.parametrize(
    "bad",
    [
        RIS.replace("JF  - 田野季刊", "JF  - 另一刊物"),
        RIS.replace("田野季刊", "附件"),
        RIS.replace("2022-03-04", "2022-02-30"),
        RIS.replace("陈林, 张雨", "陈林, ,张雨"),
        RIS.replace("T1  - 沿岸交通协商", "N1  - 私人记录"),
    ],
)
def test_malformed_records_are_not_guessed(bad):
    with pytest.raises(InputProblem):
        parse("ris", bad)


@pytest.mark.parametrize("suffix", ["?token=123", "#field", " other", "@example.invalid"])
def test_publisher_doi_never_includes_unrelated_url_data(suffix):
    with pytest.raises(InputProblem):
        parse("bib", BIB.replace("ABC.123", "ABC.123" + suffix))


def test_ambiguous_signatures_require_review():
    rec = parse("bib", BIB.replace("[陈林, 张雨, 欧阳晓]", "林青梅, 王文禾"))
    current = {"doi": rec["doi"]}
    row = dict(current=current, automatic=current, confirmed={}, conflicts={}, status="manual", matches=[])
    bibliography._matches([row], [rec])
    (match,) = row["matches"]
    assert "author" not in match["safe"] and match["author_ambiguous"]
    assert "year" in match["safe"]
    assert (
        parse("bib", BIB.replace("[陈林, 张雨, 欧阳晓]", "欧阳, 云 and Smith, John"))["author"]
        == "欧阳云、Smith, John"
    )


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("[林青梅]", "林青梅"),
        ("[刘青, 周一明]", "刘青、周一明"),
        ("刘青, 周一明", "刘青, 周一明"),
        ("陈江，周林", "陈江, 周林"),
    ],
)
def test_publisher_name_boundaries_require_structural_evidence(raw, expected):
    rec = parse("bib", BIB.replace("[陈林, 张雨, 欧阳晓]", raw))
    assert rec["author"] == expected
    assert bibliography._ambiguous_authors(rec) == ("," in expected)
    assert (
        parse("json", '[{"title":"年鉴","author":[{"family":"欧阳","given":"晓云"}]}]')["author"]
        == "欧阳晓云"
    )


@pytest.mark.parametrize("fmt,ext",[("csl","json"),("bibtex","bib"),("ris","ris")])
def test_inside_back_cover_does_not_disable_batch_or_imply_numeric_range(fmt,ext):
    cases=[{"title":"合成记录","journal_page_range":"88-封三","doi":"10.1234/sample"},
           {"title":"另一篇","journal_page_range":"1-15"}]
    content=formats.export_bibliography(cases,fmt)
    assert formats.parse_bibliography("articles."+ext,content)==cases
    current={"doi":cases[0]["doi"]}
    row=dict(current=current,automatic=current,confirmed={},conflicts={},matches=[],status="manual")
    bibliography._matches([row],cases)
    match,=row["matches"]
    assert "journal_page_range" not in match["safe"]
    assert "封面" in match["page_warning"]
    with pytest.raises(InputProblem):
        bibliography._selection(row,{"journal_page_range":dict(mode="safe",id=1)},fmt,{})
    selected,_=bibliography._selection(row,{"journal_page_range":dict(mode="external",id=1)},fmt,{})
    assert selected["journal_page_range"]["value"]=="88-封三"
