"""Synthetic manuscripts with two native notes on the same line."""

import io
from zipfile import ZipFile

from docx import Document

from paper_rag.research.manuscript import compare, parse

NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def sample(first="部分", swap=False, duplicate=False, revisions=False):
    base = Document()
    base.add_paragraph(first + "村庄议事。")
    base.add_table(1, 1).cell(0, 0).text = "询价记录。"
    base.add_paragraph("本次“共同询价”见记录[1-2]。")
    if duplicate:
        base.add_paragraph("本次“共同询价”见记录[1-2]。")
    base.add_paragraph("参考文献")
    base.add_paragraph("[1] 甲文献")
    base.add_paragraph("[3] 乙文献")
    src, out = io.BytesIO(), io.BytesIO()
    base.save(src)
    ref = '<w:r><w:footnoteReference w:id="{}"/></w:r>'
    addition = (
        ref.format(2 if swap else 1) + "<w:r><w:t>各自签署。</w:t></w:r>" + ref.format(1 if swap else 2)
    )
    if revisions:
        addition += (
            '<w:ins><w:r><w:t>修订</w:t></w:r></w:ins><w:r><w:fldChar w:fldCharType="begin"/></w:r>'
        )
    with ZipFile(src) as old, ZipFile(out, "w") as new:
        for name in old.namelist():
            raw = old.read(name)
            if name == "word/document.xml":
                raw = raw.replace(b"</w:p>", addition.encode() + b"</w:p>", 1)
            if name == "[Content_Types].xml":
                for part in ("footnotes", "comments"):
                    raw = raw.replace(
                        b"</Types>",
                        (
                            f'<Override PartName="/word/{part}.xml" '
                            f'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.{part}+xml"/></Types>'
                        ).encode(),
                    )
            if name == "word/_rels/document.xml.rels":
                for part in ("footnotes", "comments"):
                    raw = raw.replace(
                        b"</Relationships>",
                        (
                            f'<Relationship Id="rId{part}" '
                            f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/{part}" '
                            f'Target="{part}.xml"/></Relationships>'
                        ).encode(),
                    )
            new.writestr(name, raw)
        new.writestr(
            "word/footnotes.xml",
            f'<w:footnotes xmlns:w="{NS}">'
            + "".join(
                f'<w:footnote w:id="{i}"><w:p><w:r><w:t>依据{i}</w:t></w:r></w:p></w:footnote>'
                for i in [1, 2]
            )
            + "</w:footnotes>",
        )
        new.writestr(
            "word/comments.xml",
            f'<w:comments xmlns:w="{NS}"><w:comment w:id="4" w:author="私密作者">'
            "<w:p><w:r><w:t>私密批注</w:t></w:r></w:p></w:comment></w:comments>",
        )
    return out.getvalue()


def test_position_and_revision():
    before = parse(sample(), ".docx")
    note = before["paragraphs"][0]["notes"]
    assert [(n["offset"], n["content"]) for n in note] == [(7, "依据1"), (12, "依据2")]
    assert "私密" not in str(before)
    assert before["paragraphs"][1]["table"]
    assert before["unused_references"] == [3] and before["missing_references"] == [2]
    for opts, expected in [
        ({"first": "所有"}, "范围"),
        ({"swap": True}, "脚注"),
        ({"duplicate": True}, "重复段落"),
        ({"revisions": True}, "未决修订"),
    ]:
        d = compare(parse(sample(**opts), ".docx"), before)
        assert expected in str(d["changes"])
        assert "私密" not in str(d)
        if opts.get("first"):
            assert "关联注释变化" not in str(d["changes"])
    assert not compare(before, before)["changes"]


def test_official_doc_numbers_not_false_missing_references():
    official_md = (
        "依据国务院文件（国发[2024]12号）与中发[2025]第1号精神[1][2-3]，详见[说明](https://example.com)。\n"
        "参考文献\n"
        "[1] 甲. 文献一[J]. 管理世界, 2024(1): 1-10.\n"
        "[2] 乙. 文献二[J]. 中国农村观察, 2024(2): 11-20.\n"
        "[3] 丙. 文献三[J]. 社会学研究, 2025(1): 21-30.\n"
    )
    parsed = parse(official_md.encode("utf-8"), ".md")
    assert parsed["missing_references"] == []
    assert parsed["unused_references"] == []
