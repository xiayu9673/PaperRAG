"""Adversarial bibliographic evidence boundaries, no real library data."""
from paper_rag.journal_pdf import _doi_candidates, _page_evidence, parse_pages
from paper_rag.pdf_layout import Line


def row(text, y, x=40, column=0):
    return Line(text, (x, y, x+8*len(text), y+10), 10, 0, baseline=y+9, column=column)


def page(n, *lines):
    return n, list(lines), 600, 800


def test_identifier_is_not_a_trailing_heading_or_reference():
    assert _doi_candidates([page(1, row("DOI：10.1000/Alpha.", 70),
                                 row("Abstract", 82))]) == [("10.1000/Alpha", 1)]
    assert _doi_candidates([page(1, row("DOI：10.1000/Alpha.", 70, column=1),
                                 row("123.567", 82, x=370, column=2))]) == [("10.1000/Alpha", 1)]
    assert _doi_candidates([page(1, row("参考文献", 70), row("doi: 10.1000/others", 94))]) == []
    assert _doi_candidates([page(1,row("[5] DOI：10.1000/other", 100))]) == []
    assert not _page_evidence([page(1, row("详见引用格式。", 40), row("参考文献", 70),
                                   row("[1]甲.学术与地方[J].外地学刊,2036,17(3):42-49.", 120))], 1).get("journal_page_range")


def test_multiple_identifiers_do_not_silently_resolve():
    pages = [page(1, row("DOI:10.5555/cover", 30)), page(2, row("https://doi.org/10.5555/actual", 40))]
    result = parse_pages(pages, 2, "测试文献.pdf", {})
    assert not result["fields"].get("doi")
    assert result["conflicts"]["doi"] == ["10.5555/cover", "10.5555/actual"]


def test_split_doi_and_equivalent_duplicates():
    first = page(1, row("DOI 编码：10.", 20), row("1234/j.cnki.", 34),
                 row("2023.01.009", 48))
    second = page(2, row("https://doi.org/10.1234/J.CNKI.2023.01.009", 36))
    assert _doi_candidates([first, second]) == [("10.1234/j.cnki.2023.01.009", 1)]


def test_separate_main_pages_and_appendices_with_glyphs_in_reverse_order():
    pages = [
        page(1,row("４",751,508),row("２",751,500)),
        page(2,row("-25-",750)),page(3,row("·26·",749),row("下转第82页", 650)),
        page(4,row("82",753)),page(5,row("英文摘要合页",23),row("9",742))
    ]
    result = _page_evidence(pages,len(pages))
    assert result["suggested_page_range"] == "24-26+82"
    assert not result.get("journal_page_range") and not result.get("printed_page_candidates")
    assert not _page_evidence(pages[:3]+pages[4:],5).get("suggested_page_range")


def test_ambiguous_headers_and_explicit_publication_range():
    pages = [page(1, row("引用格式：甲乙.水情观察[J].示例刊,2023,15(4):25-26.",150),row("25",750)),
             page(2,row("26",750))]
    result = _page_evidence(pages,2)
    assert result["journal_page_range"] == result["suggested_page_range"] == "25-26"
    pages[1][1].append(row("引用格式：甲乙.水情观察[J].示例刊,2024,16(1):72-73.", 120))
    conflict = _page_evidence(pages,2)
    assert conflict["conflicts"]["journal_page_range"] == ["25-26","72-73"]
    assert not conflict.get("journal_page_range")


def test_imprint_supports_essay_without_abstract_but_supplies_no_year():
    pages = [
        page(1, Line("海湾与灯塔的合作", (80,60,340,84), 24, 1, baseline=80),
             row("叶 青",119),row("某地的灯塔实行轮岗。",189),row("参考条目载于2017年。",241)),
        page(2, row("港口研究 第１８期",38)),
        page(3, row("港口研究 第１８期",38)),
    ]
    fields = parse_pages(pages, 3, "海湾与灯塔的合作_叶青.pdf", {})["fields"]
    assert fields["venue"] == "港口研究" and fields["issue"] == "18"
    assert fields["title"] == "海湾与灯塔的合作" and fields["author"] == "叶青"
    assert "year" not in fields


def test_repeated_numbered_footer_and_bilingual_running_header():
    pages = [page(i,row("2030.08", 764),row(str(71+i),764,395)) for i in (1,2)]
    fields = parse_pages(pages,2,"小刊.pdf",{})["fields"]
    assert fields["year"] == "2030" and fields["issue"] == "8" and "venue" not in fields
    head = [page(1, row("第28卷第3期",30),row("海岛研究",30,244),row("Vol.28 No.3",30,452))]
    assert parse_pages(head,1,"新刊.pdf",{})["fields"]["venue"] == "海岛研究"


def test_explicit_page_span_requires_independent_margin_agreement():
    rows = [page(1, row("81-83 页",750)),page(2,row("82",750)),page(3,row("83",750))]
    result = _page_evidence(rows,3)
    assert result["journal_page_range"] == "81-83"
    rows[0][1][0] = row("80-83 页",750)
    assert "journal_page_range" not in _page_evidence(rows,3)
