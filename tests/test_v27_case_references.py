"""Fictional chapter periods, navigational fields and genuine citations in the same draft."""

import io

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import CONTENT_TYPE as CT
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import Part

from paper_rag.research.manuscript import NS, compare, parse
from tests.test_research_scope import scoped as scoped, tools
from tests.test_review_core import review as review

BOOK = "[1] 宋杉. 两岸行记[M]. 虚构城：书页社, 2020."
PAPER = "[2] 林禾. 支流的边界[J]. 流域笔记, 2021(3): 14-21."
WARNING = "文献域须人工核对"


def finish(doc, *entries):
    if entries:
        doc.add_heading("参考文献", 1)
        for entry in entries:
            doc.add_paragraph(entry)
    data = io.BytesIO()
    doc.save(data)
    return parse(data.getvalue(), ".docx")


def marker(p, kind):
    elem = OxmlElement("w:fldChar")
    elem.set(qn("w:fldCharType"), kind)
    p.add_run()._r.append(elem)


def begin(p, *codes):
    marker(p, "begin")
    for code in codes:
        instr = OxmlElement("w:instrText")
        instr.text = code
        p.add_run()._r.append(instr)
    marker(p, "separate")


def simple(p, code, result):
    elem = OxmlElement("w:fldSimple")
    elem.set(qn("w:instr"), code)
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = result
    run.append(text)
    elem.append(run)
    p._p.append(elem)


def add_note(doc, p, xml):
    ref = OxmlElement("w:footnoteReference")
    ref.set(qn("w:id"), "1")
    p.add_run()._r.append(ref)
    contents = (
        f'<w:footnotes xmlns:w="{NS[1:-1]}"><w:footnote w:id="1">{xml}</w:footnote></w:footnotes>'
    )
    part = Part(PackURI("/word/footnotes.xml"), CT.WML_FOOTNOTES, contents.encode(), doc.part.package)
    doc.part.relate_to(part, RT.FOOTNOTES)


@pytest.mark.parametrize("period", [
    "1998—2002年", "1998 年至 2002 年", "1998-2002", "1998 – 2002", "1998——2002",
    "1998～2002", "1998－2002", "1998到2002", "1998年至今",
])
def test_chapter_period_keeps_other_citations_and_missing_entries(period):
    doc = Document()
    doc.add_heading(f"第一章 试点阶段（{period}），宋杉（2020：1998—2002）的解释", 1)
    doc.add_paragraph(f"观察期（{period}），林禾（2021）和新竹（2023）均讨论过[9]。")
    report = finish(doc, BOOK, PAPER)
    assert report["missing_references"] == [9, "新竹（2023）"]
    assert not report["unused_references"] and not report["reference_review_count"]
    assert report["paragraphs"][0]["text"].startswith(f"第一章 试点阶段（{period}）")


def test_numeric_style_and_real_number_range_in_heading():
    draft = "## 试点（2001—2003）和普及[2010–2012]\n另见[1-3]\n参考文献\n" + BOOK + "\n" + PAPER
    result = parse(draft.encode(), ".md")
    assert result["reference_style"] == "numeric" and result["missing_references"] == [3]
    real = parse("## 参阅[2010–2012]\n参考文献\n[2010] 甲\n[2012] 乙".encode(), ".md")
    assert real["missing_references"] == [2011] and not real["unused_references"]
    missing = parse("## 参见[2010–2012]\n参考文献\n[1] 乙".encode(), ".md")
    assert missing["missing_references"] == [2010, 2011, 2012]


@pytest.mark.parametrize("entry", [
    "宋杉. 试点（1998—2002）. 河岸笔记，2020年。",
    "宋杉. 试点（1998—2002）[M]//木白主编. 河岸笔记（2001—2005），2020.",
    "宋杉. 2020. 试点（1998—2002）[J]. 河岸笔记, 3: 1-10.",
])
def test_publication_year_after_chapter_or_collection_subject_period(entry):
    doc = Document()
    p = doc.add_paragraph("部分样本仍在试行。")
    add_note(doc, p, "<w:p><w:r><w:t>回顾期（1998—2002），参见宋杉（2020）。</w:t></w:r></w:p>")
    report = finish(doc, entry)
    assert report["reference_style"] == "footnote"
    assert not report["missing_references"] and not report["unused_references"]
    assert not report["reference_review_count"]


def test_narrative_and_grouped_years_preserve_real_names_and_suffixes():
    doc = Document()
    doc.add_heading("如宋杉（2020）所言，另见（宋杉，2020，林禾，2021）", 1)
    doc.add_paragraph("本文借鉴宋杉（2020）的研究。顾宋杉（2020）和新竹（2022a、2022b）另有讨论。")
    report = finish(doc, BOOK, PAPER, "[3] 新竹，2022a，《新界》。")
    assert report["missing_references"] == ["新竹（2022b）", "顾宋杉（2020）"]
    assert not report["unused_references"]


def test_multiline_toc_and_nested_navigation_keep_only_body_citations():
    doc = Document()
    p = doc.add_paragraph()
    begin(p, " T", 'OC \\o "1-3" \\h ')
    p.add_run("第一章 “试点范围”[4]\t")
    simple(p, r"PAGEREF _Toc001 \h", "1")
    p = doc.add_paragraph()
    begin(p, r'HYPERLINK \l "_Toc002"')
    p.add_run("第二章 旧说（1998）和“旧记录”[5]\t")
    begin(p, " PAGE", r"REF _Toc002 \h")
    p.add_run("5")
    marker(p, "end")
    marker(p, "end")
    p = doc.add_paragraph("参考文献\t")
    simple(p, r"pageref _Toc003 \h", "12")
    marker(p, "end")
    doc.add_paragraph("宋杉（2020）写道“船到达了岸边”[7]。")
    report = finish(doc, BOOK)
    assert report["missing_references"] == [7] and not report["unused_references"]
    assert all(row.get("toc") and not row["manual"] and not row["quotes"] for row in report["paragraphs"][:3])
    assert [q["quote"] for q in report["paragraphs"][3]["quotes"]] == ["船到达了岸边"]
    assert not compare(report, report)["changes"]


def test_mixed_toc_body_and_note_offsets_follow_the_unmodified_text():
    doc = Document()
    p = doc.add_paragraph("开头[1]。")
    simple(p, r"TOC \h", "“目录文字”[8]")
    p.add_run("见第")
    begin(p, " PAGE", r"REF _Toc017 \h ")
    p.add_run("15")
    marker(p, "end")
    p.add_run("页，“正文引语”[3]")
    add_note(
        doc, p,
        '<w:p><w:fldSimple w:instr="TOC"><w:r><w:t>“注内目录”[4]</w:t></w:r></w:fldSimple></w:p>'
        '<w:p><w:fldSimple w:instr="PAGEREF Exhibit"><w:r><w:t>18</w:t></w:r></w:fldSimple>'
        "<w:r><w:t>页“注内原话”，林禾（2021）。</w:t></w:r></w:p>",
    )
    report = finish(doc, BOOK, PAPER)
    assert report["missing_references"] == [3] and not report["unused_references"]
    first = report["paragraphs"][0]
    assert not first["manual"] and not first.get("toc")
    assert first["text"] == "开头[1]。“目录文字”[8]见第15页，“正文引语”[3]"
    body, note = first["quotes"]
    assert body == {"quote": "正文引语", "offset": first["text"].index("“正文")}
    ref, = first["notes"]
    assert note["anchor_offset"] == ref["offset"] == len(first["text"])
    assert ref["content"] == "“注内目录”[4]\n18页“注内原话”，林禾（2021）。"
    assert note["quote"] == "注内原话" and note["offset"] == ref["content"].index("“注内原话")
    assert "_audit_" not in str(report) and "_fields" not in str(report)


def test_toc_style_navigation_and_main_text_reference_to_toc_bookmark():
    doc = Document()
    p = doc.add_paragraph("条目[6]\t")
    style = OxmlElement("w:pStyle")
    style.set(qn("w:val"), "TOC2")
    p._p.get_or_add_pPr().append(style)
    simple(p, r"PAGEREF _Toc12 \h", "12")
    p = doc.add_paragraph("参见[1]及第")
    simple(p, r"PAGEREF _Toc12 \h", "12")
    p.add_run("页。“实质性内容”[7]")
    simple(p, "PAGE", "4")
    simple(p, "NUMPAGES", "18")
    report = finish(doc, BOOK)
    assert report["missing_references"] == [7] and not report["unused_references"]
    toc, body = report["paragraphs"][:2]
    assert toc["toc"] and not toc["manual"]
    assert not body.get("toc") and not body["manual"]
    assert body["quotes"][0]["quote"] == "实质性内容"


@pytest.mark.parametrize("code", ["CITATION Doc1", "ADDIN ZOTERO_ITEM private", "REF _Ref01", "PAGEREF_extra"])
def test_navigation_never_silences_another_field_or_discloses_instructions(code):
    doc = Document()
    p = doc.add_paragraph("依据[1]，")
    simple(p, "PAGEREF Exhibit", "5")
    begin(p, code)
    p.add_run("[7]")
    marker(p, "end")
    report = finish(doc, BOOK)
    assert report["paragraphs"][0]["manual"] == [WARNING]
    assert report["missing_references"] == [7]
    assert code not in str(report)


def test_embedded_real_citation_and_damaged_toc_keep_visible_evidence():
    doc = Document()
    p = doc.add_paragraph()
    begin(p, "TOC")
    p.add_run("题目[8]")
    simple(p, "CITATION Doc1", "[1]")
    marker(p, "end")
    p = doc.add_paragraph()
    begin(p, "TOC")
    doc.add_paragraph("此后“不能消失的引文”[6]")
    report = finish(doc, BOOK)
    assert report["missing_references"] == [6] and not report["unused_references"]
    assert all(WARNING in row["manual"] for row in report["paragraphs"][:2])
    assert report["paragraphs"][2]["quotes"][0]["quote"] == "不能消失的引文"


def test_registered_audit_mixed_paragraphs_both_sides_of_toc(scoped, tmp_path):
    doc = Document()
    p = doc.add_paragraph("前言，宋杉（2020）写道“水面恢复平静”。")
    begin(p, " TO", "C ")
    p.add_run("目录“虚构条目”[5]")
    p = doc.add_paragraph("末行[8]\t")
    simple(p, r"PAGEREF _Toc12 \h", "6")
    marker(p, "end")
    p.add_run("补证“恢复需要时间”[3]。")
    doc.add_heading("第二章 修复阶段（2000—2005）", 1)
    doc.add_paragraph("参考文献")
    doc.add_paragraph(BOOK)
    path = tmp_path / "合成稿件.docx"
    doc.save(path)
    original = path.read_bytes()
    call, _ = tools(scoped)
    report = call("audit_manuscript_citations", file_path=str(path), section="quotes")
    assert report["missing_references"] == [3] and not report["unused_references"]
    assert [(q["paragraph"], q["offset"], q["quote"]) for q in report["quotes"]] == [
        (1, len("前言，宋杉（2020）写道"), "水面恢复平静"),
        (2, len("末行[8]\t6补证"), "恢复需要时间"),
    ]
    assert path.read_bytes() == original
