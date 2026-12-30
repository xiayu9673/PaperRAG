"""Offline bibliography checks. All sources and notes are fictional."""

import io
from xml.sax.saxutils import escape
from zipfile import ZipFile

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from paper_rag.research.manuscript import NS, compare, parse


def word(entries, *notes, heading="资料来源与参考文献", body="试行仅限两处。", toc=True):
    doc = Document()
    if toc:
        doc.add_paragraph("目录")
        for line in ("第一章 “试行”[18]\t1", heading):
            row = doc.add_paragraph(line)
            style = OxmlElement("w:pStyle")
            style.set(qn("w:val"), "TOC1")
            row._p.get_or_add_pPr().append(style)
    p = doc.add_paragraph(body)
    for i in range(1, len(notes) + 1):
        ref = OxmlElement("w:footnoteReference")
        ref.set(qn("w:id"), str(i))
        p.add_run()._r.append(ref)
    doc.add_heading(heading, 1)
    for line in entries:
        doc.add_paragraph(line)
    source, output = io.BytesIO(), io.BytesIO()
    doc.save(source)
    with ZipFile(source) as original, ZipFile(output, "w") as package:
        for name in original.namelist():
            package.writestr(name, original.read(name))
        package.writestr(
            "word/footnotes.xml",
            f'<w:footnotes xmlns:w="{NS[1:-1]}">'
            + "".join(
                f'<w:footnote w:id="{i}"><w:p><w:r><w:t>{escape(note)}</w:t></w:r></w:p></w:footnote>'
                for i, note in enumerate(notes, 1)
            )
            + "</w:footnotes>",
        )
    return parse(output.getvalue(), ".docx")


def markdown(*lines):
    return parse("\n".join(lines).encode(), ".md")


def outcomes(report):
    return tuple(report[k] for k in ("missing_references", "unused_references", "duplicate_references"))


BOOK = "周禾. 小村的四季[M]. 虚构城：纸页出版社，2020."
PAPER = "林晓. 试行的“边界”[J]. 田间研究, 2021(1): 3-8."
NOTE = "参见周禾（2020：15）；林晓，2021，第 5 页。"


@pytest.mark.parametrize("heading", ["资料来源与参考文献", "参考文献"])
def test_footnote_matches_numbered_groups_after_toc_and_reordering(heading):
    a = word(["一、专著", "[1] " + BOOK, "二、期刊论文", "[2] " + PAPER], NOTE, heading=heading)
    b = word(["[1] " + PAPER, "[2] " + BOOK], NOTE, heading=heading)
    assert outcomes(a) == outcomes(b) == ([], [], [])
    assert outcomes(compare(b, a)) == ([], [], [])
    assert a["reference_style"] == "footnote"
    assert not any(row["bibliography"] for row in a["paragraphs"][:4])
    assert all(row["bibliography"] for row in a["paragraphs"][4:])
    assert not any(row["quotes"] for row in a["paragraphs"])
    assert not any("待核" in str(row["manual"]) for row in a["paragraphs"])


def test_deleted_entry_unreferenced_entry_and_duplicate_in_footnote_style():
    missing = word(["[8] " + BOOK], NOTE)
    assert outcomes(missing) == (["林晓（2021）"], [], [])
    extra = word(["[8] " + BOOK, "[7] " + PAPER], "周禾，2020。")
    assert outcomes(extra) == ([], [7], [])
    duplicate = word(["[8] " + BOOK, "[8] " + PAPER], NOTE)
    assert outcomes(duplicate) == ([], [], [8])


def test_chapter_author_is_not_the_editor_and_same_year_needs_a_title():
    refs = [
        "[1] 许荷. 共同管水[M]//田桐, 主编. 农村观察. 虚构城：纸页出版社, 2020.",
        "[2] 许荷. 分户管水[J]. 田间研究, 2020(2): 15-21.",
    ]
    chapter = word(refs, "许荷：《共同管水》，载田桐主编：《农村观察》，2020年，第3页。")
    assert outcomes(chapter) == ([], [2], [])
    both = word(refs, "许荷：《共同管水》，2020年；许荷：《分户管水》，2020年。")
    assert outcomes(both) == ([], [], [])
    ambiguous = word(refs, "许荷（2020）")
    assert outcomes(ambiguous) == ([], [], [])
    assert "待核" in str(ambiguous["paragraphs"][3]["manual"])
    editor = word(refs, "田桐（2020）")
    assert "待核" in str(editor["paragraphs"][3]["manual"])
    assert 1 not in editor["unused_references"]


def test_body_author_year_with_suffix_and_unnumbered_entries():
    a = markdown(
        "周禾（2020b）区分两种情形（林晓，2021）。",
        "## 参 考 文 献",
        "周禾，2020a，《第一种》。",
        "周禾，2020b，《第二种》。",
        PAPER,
    )
    assert outcomes(a) == ([], ["周禾（2020a）"], [])
    assert a["reference_style"] == "author_year"
    b = markdown("周禾（2020b）", "参考文献", "[1] 周禾，2020a，《第一种》。")
    assert b["missing_references"] == ["周禾（2020b）"]


def test_bare_toc_combined_heading_mixed_cites_and_appendix():
    result = markdown(
        "目录", "资料来源与参考文献", "第一章", "“正文”中引用[1,3]，另见（林晓，2021）。",
        "## 资料来源与参考文献", "（一）中文文献", "[1] " + BOOK, "[2] " + PAPER,
        "附录一", "附录中的“原话”。",
    )
    assert outcomes(result) == ([3], [], [])
    assert result["reference_style"] == "mixed"
    assert [q["quote"] for p in result["paragraphs"] for q in p["quotes"]] == ["正文", "原话"]


def test_numbered_groups_preserve_true_numeric_issues():
    numeric = markdown(
        "数据[1–2]，另见[5]。", "资料来源与参考文献", "一、专著", "[1] " + BOOK,
        "二、期刊论文", "[2] " + PAPER, "[3] 补充材料", "[3] 另一个版本", "[4] 资料",
    )
    assert outcomes(numeric) == ([5], [3, 4], [3])
    assert numeric["reference_style"] == "numeric"


def test_unclear_style_and_explanatory_notes_do_not_imply_unmatched_bibliography():
    result = word(["[1] " + BOOK, "[2] " + PAPER], "本次访谈于2020年进行，详见档案。")
    assert outcomes(result) == ([], [], [])
    assert result["reference_style"] == "unknown"
    assert "待核" in str(result["paragraphs"][4]["manual"])


def test_unparsed_bibliography_and_ambiguous_key_are_not_conclusive():
    unknown = word(["[1] " + BOOK, "[2] 存档材料，未注明日期"], NOTE)
    assert outcomes(unknown) == ([], [], [])
    assert "待核" in str(unknown["paragraphs"][3]["manual"])
    assert "待核" in str(unknown["paragraphs"][-1]["manual"])
    keyed = word(["[1] " + BOOK, "[2] " + PAPER], "周禾（2020），并见[2]。")
    assert outcomes(keyed) == ([], [], [])


def test_english_year_key_and_chinese_author_in_one_footnote():
    refs = ["[1] Reed, T. (2023). Field reports. Rural Notes.", "[2] " + BOOK]
    result = word(refs, "Reed (2023, p. 17)；周禾，2020：8。")
    assert outcomes(result) == ([], [], [])
    assert result["reference_style"] == "footnote"


def test_no_toc_no_misreading_dates_as_citations():
    draft = word(
        ["[1] " + BOOK, "[2] " + PAPER], NOTE, "本地访谈（2021年10月）。",
        body="调查发现，2020年起开始试行。本次调查（2021年）有新增样本。", toc=False,
    )
    assert outcomes(draft) == ([], [], [])
    assert draft["reference_style"] == "footnote"
    assert draft["reference_review_count"] == 0


def test_footnote_full_journal_reference_should_not_use_venue_as_author():
    draft = word(["[2] " + PAPER], PAPER)
    assert outcomes(draft) == ([], [], [])
    assert draft["reference_review_count"] == 0


def test_name_is_not_an_arbitrary_suffix_and_title_can_follow_year():
    refs = ["[1] 周禾，2020，《第一种》。", "[2] 周禾，2020，《第二种》。"]
    result = word(refs, "周禾（2020）《第二种》，第 1 页。")
    assert outcomes(result) == ([], [1], [])
    assert result["reference_review_count"] == 0
    other = word(["[1] " + BOOK], "顾周禾（2020）")
    assert outcomes(other) == (["顾周禾（2020）"], [1], [])


def test_unresolved_suffix_and_a_grouped_multi_year_citation():
    unresolved = word(["[1] " + BOOK], "周禾（2020b）")
    assert outcomes(unresolved) == ([], [], [])
    assert unresolved["reference_review_count"] == 1
    a = markdown("周禾（2020a、2020b）", "参考文献", "[1] 周禾，2020a，《一》。", "[2] 周禾，2020b，《二》。")
    assert outcomes(a) == ([], [], [])
    assert a["reference_review_count"] == 0


def test_body_year_with_names_in_prose_and_multiple_authors():
    draft = markdown(
        "据周禾与赵文（2020）和 Reed et al. (2023)，当地情况不同（林晓，2021）。",
        "资料来源与参考文献", "[1] 周禾，赵文. 山谷[M]. 虚构城：纸页出版社，2020.",
        "[2] " + PAPER, "[3] Reed, T. and F. Bell. (2023). Valley. Rural Notes.",
    )
    assert outcomes(draft) == ([], [], [])
    assert draft["reference_style"] == "author_year"


def test_numbered_heading_without_citations_does_not_hide_duplicated_numbers():
    report = markdown("无可识别引注的试稿", "六、资料来源与参考文献", "（一）中文文献", "[1] 甲", "[1] 乙")
    assert outcomes(report) == ([], [], [1])
    assert report["reference_review_count"] == 1
    assert "待核" in str(compare(report, report)["changes"])


def test_unknown_automatic_numbers_are_never_assigned_by_position():
    result = markdown("依据[1,2]。", "参考文献", BOOK, PAPER)
    assert outcomes(result) == ([], [], [])
    assert "编号待核" in str(result["paragraphs"][1]["manual"])


def test_author_year_before_article_title_and_numbered_source_subsection():
    report = markdown(
        "林晓（2021）和周禾（2020）均有讨论。",
        "一、资料来源", "[1] " + BOOK, "二、参考文献",
        "[2] 林晓. 2021. 试行中的边界[J]. 田间研究, 4: 3-8.",
    )
    assert outcomes(report) == ([], [], [])
    assert report["reference_review_count"] == 0
    assert report["reference_style"] == "author_year"


def test_unmarked_footnote_title_should_require_review_not_mistake_for_unused():
    report = word(["[1] " + BOOK, "[2] " + PAPER], "周禾（2020）。", "参见《试行的“边界”》，第 4 页。")
    assert outcomes(report) == ([], [], [])
    assert "待核" in str(report["paragraphs"][3]["manual"])


def test_non_author_notes_do_not_cause_alerts_in_a_numeric_draft():
    draft = word(["[1] " + BOOK, "[2] " + PAPER], "现场访谈，2020年5月。", body="来源[1,2]。")
    assert outcomes(draft) == ([], [], [])
    assert draft["reference_style"] == "numeric"
    assert draft["reference_review_count"] == 0


def test_fullwidth_and_space_separated_citation_forms():
    result = word(["［1］ " + BOOK, "［2］ " + PAPER], "周禾 2020：4。", body="另见［2］。")
    assert outcomes(result) == ([], [], [])
    assert result["reference_style"] == "mixed"


def test_narrative_author_and_missing_number_are_not_lost_to_unlabelled_text():
    result = markdown(
        "本文沿用周禾（2020）的定义，另见[3]。", "参考文献",
        "[1] " + BOOK, "补充资料（未编号）",
    )
    assert outcomes(result) == ([3], [], [])
    assert "待核" in str(result["paragraphs"][-1]["manual"])


def test_plain_toc_followed_by_a_numbered_body_paragraph():
    draft = markdown("目录", "参考文献", "[1] 正文中的“示例”", "参考文献", "[1] " + BOOK)
    assert outcomes(draft) == ([], [], [])
    assert draft["paragraphs"][2]["quotes"][0]["quote"] == "示例"


@pytest.mark.parametrize("count", (17, 64))
def test_many_notes_with_grouped_lists_and_separate_field_materials(count):
    # Independent, invented labels. The bibliography order is reversed on purpose.
    years = list(range(1920, 1920 + count))
    entries = [f"[{n}] 周禾. 试验场观察第{n}辑[M]. 虚构城：纸页出版社, {year}."
               for n, year in enumerate(reversed(years), 1)]
    notes = [f"周禾（{year}），第 8 页。" for year in years]
    notes += ["访谈记录 F03，校对稿片段 22–24、28–29。", "访谈目录 M05，原始记录片段 0–3。"]
    result = word(["一手材料与引注说明", "访谈以代号标记，均为匿名转述。", "中文专著", *entries], *notes)
    assert outcomes(result) == ([], [], [])
    assert len(result["paragraphs"][3]["notes"]) == count + 2
    assert result["reference_style"] == "footnote"
