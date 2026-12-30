"""Section ownership of marginal evidence and contents-like rows in synthetic PDFs."""

import json

import pymupdf
import pytest

from paper_rag import pdf_structure
from paper_rag.chunker import chunk_primary_document, chunk_theory_document
from paper_rag.parsers import iter_pdf_page_batches, parse_document
from paper_rag.pdf_worker import pdf_task
from tests.test_v27_compact_delivery import _isolated, _tools


CHAPTERS = ("第一章潮汐", "第二章盐度", "第三章流速")
NOTES = ("上页勘误：观测时长（小时） 9", "上页勘误：观测时长（小时） 10")


def _put(page, y, text, size=11, x=45):
    page.insert_text((x, y), text, fontsize=size, fontname="china-s")


@pdf_task
def _bulletin(path, notes=NOTES, header="", table=False):
    with pymupdf.open() as doc:
        for i, chapter in enumerate(CHAPTERS):
            page = doc.new_page()
            if header:
                _put(page, 24, header.format(i + 1), 9)
            if i and notes:
                _put(page, 54, notes[i - 1], 9)
            _put(page, 136, chapter, 17)
            _put(page, 170, "凌晨与黄昏分别测量。")
            _put(page, 190, "原始数据保存在港口。")
        if table:
            _put(page, 226, "表 3 逐项复查记录")
            for i, (name, value) in enumerate(
                [("类别", "批次"), ("一、果品", "17"), ("二、水产", "19")]
            ):
                _put(page, 258 + i * 24, name)
                _put(page, 258 + i * 24, value, x=498)
            _put(page, 347, "两类均未扣除退货。")
        doc.save(path)


@pytest.mark.parametrize(
    "notes",
    [
        NOTES,
        ("上页数据仅含白天",) * 2,
        ("本项不包括撤回记录",) * 2,
        ("复测差值 14", "复测差值 15"),
        ("复测差值     14", "复测差值     15"),
        ("校正量 18",) * 2,
        ("注：海岛测站除外。",) * 2,
    ],
)
def test_repeated_small_notes_remain_in_previous_chapter(tmp_path, notes):
    path = tmp_path / "station.pdf"
    _bulletin(path, notes, header="海岸测站通讯")
    original = path.read_bytes()
    headings = pdf_structure.outline(path, "notes")
    assert [h["section"] for h in headings] == list(CHAPTERS)
    doc = parse_document(path)
    assert [b for batch in iter_pdf_page_batches(path, 1) for b in batch.blocks] == doc.blocks
    for i in (1, 2):
        block = doc.blocks[i]
        start = block.text.index(CHAPTERS[i])
        assert notes[i - 1] in block.text[:start]
        assert block.section_spans == ((0, CHAPTERS[i - 1]), (start, CHAPTERS[i]))
        assert headings[i - 1]["page_end"] == i + 1
        assert headings[i - 1]["end_offset"] == headings[i]["start_offset"] == start
    for split in (chunk_theory_document, chunk_primary_document):
        chunks = split(doc)
        assert [c.section for c in chunks] == list(CHAPTERS)
        assert [c.content.count(note) for c, note in zip(chunks, notes)] == [1, 1]
        assert all(note not in chunks[-1].content for note in notes)
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "header", ["水文简报", "实地通讯 第{}页", "站点年刊 — {} —", "第一章汇刊", "第1章汇刊"]
)
def test_repeated_running_matter_alone_does_not_extend_a_chapter(tmp_path, header):
    path = tmp_path / "issue.pdf"
    _bulletin(path, notes=(), header=header)
    headings = pdf_structure.outline(path, "headers")
    assert [(h["page_start"], h["page_end"]) for h in headings] == [(1, 1), (2, 2), (3, 3)]
    assert [h["section"] for h in headings] == list(CHAPTERS)
    for i, block in enumerate(parse_document(path).blocks):
        assert block.text.startswith(header.format(i + 1))
        assert block.section_spans == ((0, CHAPTERS[i]),)
        assert headings[i]["start_offset"] == block.text.index(CHAPTERS[i])


@pytest.mark.parametrize("kind", ["continued", "dotted", "label", "inline"])
@pdf_task
def test_contents_filter_stops_at_the_end_of_the_list(tmp_path, kind):
    path = tmp_path / "contents.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        if kind in ("label", "inline"):
            _put(page, 84, "目 录", 18)
        for i, title in enumerate(("第一章概况", "第二章地图")):
            y = 130 + i * 34
            if kind == "dotted":
                _put(page, y, title + "……" + str(6 + i))
            elif kind == "inline":
                _put(page, y, title + " " + str(6 + i))
            else:
                _put(page, y, title)
                _put(page, y, str(6 + i), x=514)
        _put(page, 283, "第五章样本", 17)
        _put(page, 324, "北区按街道记录。")
        _put(page, 357, "西区按社区记录。")
        doc.save(path)
    (heading,) = pdf_structure.outline(path, kind)
    (block,) = parse_document(path).blocks
    assert heading["section"] == "第五章样本"
    assert heading["start_offset"] == block.text.index("第五章样本")
    assert "第一章概况" in block.text and "第二章地图" in block.text


@pytest.mark.parametrize("kb", ["primary", "theory"])
def test_table_and_corrections_reach_search_and_both_registered_readers(tmp_path, kb):
    with _isolated(tmp_path) as engine:
        primary = engine.config.primary_dir / "Alpha"
        primary.mkdir()
        path = (primary if kb == "primary" else engine.config.theory_dir) / "港站.pdf"
        _bulletin(path, table=True)
        pages = [block.text for block in parse_document(path).blocks]
        headings = pdf_structure.outline(path, "coast")
        assert [h["section"] for h in headings] == list(CHAPTERS)
        sync = engine.sync_primary if kb == "primary" else engine.sync_theory
        assert not sync().errors
        scope = {"project": "Alpha"} if kb == "primary" else {}
        store = engine.get_store(kb)
        hits = store.search("勘误", mode="keyword", **scope)
        assert {h.section for h in hits} == set(CHAPTERS[:2])
        for i, note in enumerate(NOTES):
            assert [h.section for h in hits if note in h.content] == [CHAPTERS[i]]
        (table,) = store.search("果品", mode="keyword", **scope)
        assert table.section == CHAPTERS[2] and "二、水产" in table.content
        for project in (None, "Alpha"):
            api = _tools(project)
            params = dict(kb=kb, relative_path=path.name, **scope)
            outline = json.loads(api["get_document_outline"](**params))
            assert outline["sections"] == headings
            source = outline["document"]
            for i, title in enumerate(CHAPTERS):
                response = json.loads(api["read_document_excerpt"](
                    **params, revision=source["revision"], layout=source["layout"],
                    section_filter=title, max_bytes=8192,
                ))
                assert response["status"] == "complete"
                start = pages[i].index(title)
                expected = [(i + 1, start, pages[i][start:])]
                if i < 2:
                    next_start = pages[i + 1].index(CHAPTERS[i + 1])
                    expected.append((i + 2, 0, pages[i + 1][:next_start]))
                assert [(p["page_start"], p["page_offset"], p["text"])
                        for p in response["parts"]] == expected
