"""Fresh synthetic proceedings. All page numbers are physical, offsets are source characters."""

import json

import pymupdf
import pytest

from paper_rag import pdf_structure
from paper_rag.chunker import chunk_primary_document, chunk_theory_document
from paper_rag.parsers import parse_document, iter_pdf_page_batches
from paper_rag.pdf_worker import pdf_task
from tests.test_research_scope import scoped as scoped, tools
from tests.test_review_core import review as review
from tests.test_ocr_concurrency import library
from tests.test_v27_scan_proof import proof, reject, HEADER


@pdf_task
def proceedings(path, rotate=0):
    with pymupdf.open() as doc:
        for i, lines in enumerate(
            [
                [
                    (90, "第一章河道", 16),
                    (130, "旧航线仅在白天通行。", 11),
                    (295, "一、往来记录", 14),
                    (330, "核对里程。", 11),
                    (720, "第二章桥梁与", 17),
                ],
                [
                    (78, "水位观测", 17),
                    (120, "涨水时临时关闭。", 11),
                    (202, "第一节观测口径", 14),
                    (232, "只记录工作日。", 11),
                    (337, "（一）例外", 13),
                    (370, "暴雨期间除外。", 11),
                    (535, "第三章堤岸", 16),
                    (580, "本章仅讨论加固。", 11),
                ],
                [
                    (115, "沿用岸线。", 11),
                    (210, "第四章", 16),
                    (236, "样点", 16),
                    (300, "本区只设一处样点。", 11),
                    (440, "表2 巡检时间", 16),
                    (470, "2023 年度统计", 11),
                    (500, "1.5 万人", 11),
                ],
            ]
        ):
            p = doc.new_page(width=530, height=780)

            def put(y, t, size):
                p.insert_text((54, y), t, fontname="china-s", fontsize=size)

            put(27, "第一章汇刊", 10)
            for y, t, s in lines:
                put(y, t, s)
            put(761, str(i + 1), 10)
            p.set_rotation(rotate)
        doc.save(path)


TITLES = [
    "第一章河道",
    "一、往来记录",
    "第二章桥梁与水位观测",
    "第一节观测口径",
    "（一）例外",
    "第三章堤岸",
    "第四章样点",
]


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_fold_title_once_keep_page_text_and_batch_boundaries(tmp_path, rotate):
    path = tmp_path / "river.pdf"
    proceedings(path, rotate)
    first = path.read_bytes()
    anchors = pdf_structure.outline(path, "A")
    blocks = parse_document(path).blocks
    assert [h["section"] for h in anchors] == TITLES
    assert [h["level"] for h in anchors] == [1, 2, 1, 2, 3, 1, 1]
    assert [h["page_start"] for h in anchors] == [1, 1, 1, 2, 2, 2, 3]
    assert [h["page_end"] for h in anchors] == [1, 1, 2, 2, 2, 3, 3]
    assert anchors[2]["title_end_page"] == 2
    assert anchors[2]["top"] > 0.86 if rotate == 0 else 0 <= anchors[2]["top"] <= 1
    assert [
        b for batch in iter_pdf_page_batches(path, 1) for b in batch.blocks
    ] == blocks
    assert len(blocks) == 3 and "水位观测" not in blocks[0].text
    assert "第一章汇刊" in blocks[1].text and "水位观测" in blocks[1].text
    for h in anchors:
        raw = blocks[h["page_start"] - 1].text[h["start_offset"] :]
        assert h["section"].startswith(raw.splitlines()[0])
    assert path.read_bytes() == first


@pytest.mark.parametrize("split", [chunk_theory_document, chunk_primary_document])
def test_no_overlapping_content_from_different_sections(tmp_path, split):
    f = tmp_path / "bank.pdf"
    proceedings(f)
    pieces = split(parse_document(f), chunk_size=500, chunk_overlap=175)
    assert [c.section for c in pieces] == TITLES
    assert "临时关闭" in pieces[2].content and "工作日" not in pieces[2].content
    assert "暴雨" in pieces[4].content and "加固" not in pieces[4].content
    assert "沿用岸线" in pieces[5].content and "一处样点" not in pieces[5].content


def test_scoped_mcp_reads_nested_exact_boundaries_and_rejects_swap(scoped):
    path = scoped.roots["theory"] / "史料.pdf"
    proceedings(path)
    assert not scoped.engine.sync_theory().errors
    call, fns = tools(scoped)
    base = dict(kb="theory", relative_path=path.name)
    answer = call("get_document_outline", **base)
    h = [s for s in answer["sections"] if s["origin"] == "layout"]
    assert [s["section"] for s in h] == TITLES
    pin = dict(
        base,
        revision=answer["document"]["revision"],
        edition=answer["document"]["edition"],
    )
    data = call("read_document_excerpt", **pin, section_filter=TITLES[2])
    parts = data["parts"]
    assert [p["page_start"] for p in parts] == [1, 2]
    assert (
        parts[0]["text"].startswith("第二章")
        and parts[0]["page_offset"] == h[2]["start_offset"]
    )
    assert "暴雨期间" in parts[1]["text"] and "第三章" not in parts[1]["text"]
    sub = call("read_document_excerpt", **pin, section_filter=TITLES[3])
    assert "临时关闭" not in str(sub["parts"]) and "暴雨" in str(sub["parts"])
    tail = call("read_document_excerpt", **pin, section_filter=TITLES[2], start_chunk=1)
    assert [p["text"] for p in tail["parts"]] == [parts[1]["text"]]
    path.write_bytes(b"changed")
    assert not json.loads(fns["get_document_outline"](**pin))["ok"]


@pytest.mark.parametrize("kb", ["primary", "theory"])
def test_outline_api_pinned_before_and_after_parsing(tmp_path, kb, monkeypatch):
    with library(tmp_path, kb) as (engine, c, folder, scope):
        path = folder / "展览.pdf"
        proceedings(path)
        sync = engine.sync_theory if kb == "theory" else engine.sync_primary
        assert not sync().errors
        rec = engine.get_store(kb).indexed_source(str(path.resolve()))
        args = dict(
            scope,
            rel_path=path.name,
            pdf_revision=rec["file_hash"],
            doc_id=rec["doc_id"],
        )
        out = proof(c, args, "outline")
        assert [h["section"] for h in out["sections"]] == TITLES
        reject(c, dict(args, doc_id=0), "outline")
        reject(c, dict(args, pdf_revision=""), "outline")
        header = c.headers.pop(HEADER)
        reject(c, args, "outline")
        c.headers[HEADER] = header
        real = pdf_structure.outline

        def swap(*a):
            result = real(*a)
            path.write_bytes(b"changed")
            return result

        monkeypatch.setattr(pdf_structure, "outline", swap)
        reject(c, args, "outline")


def test_small_print_at_top_is_not_a_running_header_or_new_section(tmp_path):
    path = tmp_path / "prices.pdf"
    with pymupdf.open() as doc:
        for lines in [
            [(90, "第一章出货", 16), (130, "称重清单见下页。", 11)],
            [
                (64, "更正：实际出货五吨。", 9),
                (134, "第二章装卸", 16),
                (193, "记录如下。装卸时间不计入运输时间。", 11),
                (214, "12 吨", 11),
                (236, "14 吨", 11),
                (260, "12 月开始发货", 11),
                (280, "1 月继续发货", 11),
                (305, "装卸重量包含包装。", 11),
            ],
        ]:
            page = doc.new_page()
            for y, text, size in lines:
                page.insert_text((46, y), text, fontsize=size, fontname="china-s")
        doc.save(path)
    first, second = pdf_structure.outline(path, "first")
    assert first["page_end"] == 2 and first["end_offset"] == second["start_offset"]
    sections = chunk_theory_document(parse_document(path))
    assert [c.section for c in sections] == ["第一章出货", "第二章装卸"]
    assert "实际出货" in sections[0].content and "实际出货" not in sections[1].content


@pytest.mark.parametrize(
    ("label", "text", "expected"),
    [
        ("第三章", "研究设计", "第三章研究设计"),
        ("Chapter 3", "Methods", "Chapter 3 Methods"),
    ],
)
@pytest.mark.parametrize("separate", [True, False])
def test_named_title_can_follow_bare_number_but_not_eat_next_number(
    tmp_path, label, text, expected, separate
):
    path = tmp_path / "methods.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page()
        font = "china-s" if label.startswith("第") else "helv"
        p.insert_text((44, 740 if separate else 80), label, fontsize=17, fontname=font)
        if separate:
            p = doc.new_page()
        p.insert_text((44, 108), text, fontsize=17, fontname=font)
        p.insert_text((44, 150), "Measures were taken twice.", fontsize=11)
        p.insert_text((44, 700), "Chapter 4 Sampling", fontsize=17)
        p = doc.new_page()
        p.insert_text((44, 88), "Chapter 5 Results", fontsize=17)
        doc.save(path)
    h = pdf_structure.outline(path, "named")
    assert [x["section"] for x in h] == [
        expected,
        "Chapter 4 Sampling",
        "Chapter 5 Results",
    ]
    assert h[0]["title_end_page"] == 1 + int(separate)


def test_duplicate_titles_separate_chunks_and_require_page(scoped):
    path = scoped.roots["theory"] / "names.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page()
        for y, line in [
            (130, "Results"),
            (166, "Spiny species."),
            (318, "Results"),
            (350, "Soft species."),
        ]:
            p.insert_text((48, y), line)
        doc.save(path)
    first, second = chunk_primary_document(parse_document(path))
    assert "Soft" not in first.content and "Spiny" not in second.content
    assert not scoped.engine.sync_theory().errors
    call, fns = tools(scoped)
    base = dict(kb="theory", relative_path=path.name)
    d = call("get_document_outline", **base)
    assert [s["section"] for s in d["sections"]] == ["Results", "Results"]
    error = json.loads(
        fns["read_document_excerpt"](
            **base,
            revision=d["document"]["revision"],
            edition="original",
            section_filter="Results",
        )
    )
    assert error["ok"] is False and "同名" in str(error)


@pytest.mark.parametrize("kb", ["primary", "theory"])
def test_sync_is_incremental_hides_legacy_before_commit_and_preserves_supplements(
    tmp_path, kb, monkeypatch
):
    from tests.test_v27_scan_proof import NAME, mixed, supplement, recognize

    with library(tmp_path, kb, ocr=recognize) as (engine, c, folder, scope):
        other = folder / "paper.pdf"
        proceedings(other)
        mixed(folder / NAME)
        scope.update(rel_path=NAME)
        sync = engine.sync_theory if kb == "theory" else engine.sync_primary
        assert not sync().errors
        supplement(c, scope)
        st = engine.get_store(kb)
        old = st.indexed_source(str(other.resolve()))
        before = other.read_bytes()
        with st._lock, st._conn:
            st._conn.execute("UPDATE documents SET native_layout=0")
            st._cache = None
        assert st.read_document_excerpt(old["doc_id"]) is None
        assert st.get_chunk_context(old["doc_id"], 0) is None
        assert not st.search("岸线", mode="keyword")
        assert not st.search("河道", mode="semantic", embedder=engine.embedder)
        assert not st.literal_sources("河道", project=scope["project"])
        assert "版面索引" in str(st.list_documents())
        real = engine._parse_checked

        def fail_one(path, *a, **kw):
            if path.name == NAME:
                raise RuntimeError("interrupted")
            return real(path, *a, **kw)

        with monkeypatch.context() as changes:
            changes.setattr(engine, "_parse_checked", fail_one)
            changes.setattr(
                engine.embedder,
                "embed_documents",
                lambda *a, **kw: pytest.fail("identical chunks re-embedded"),
            )
            result = sync()
            assert len(result.errors) == 1
        now = st.indexed_source(str(other.resolve()))
        assert now["native_layout"] and now["doc_id"] == old["doc_id"]
        assert not st.indexed_source(str((folder / NAME).resolve()))["native_layout"]
        assert st.search("岸线", mode="keyword")
        assert not sync().errors
        assert st.indexed_source(str(other.resolve())) == now
        assert sync().skipped == 2
        assert other.read_bytes() == before
        assert (
            st._conn.execute(
                "SELECT count(*) FROM chunks WHERE section='按页补扫'"
            ).fetchone()[0]
            == 1
        )


@pytest.mark.parametrize(
    ("prefix", "levels"),
    [
        ([], [1, 2, 1]),
        (["第二章学校"], [1, 2, 3, 2]),
        (["第二章学校", "第一节学段"], [1, 2, 3, 4, 3]),
    ],
)
def test_hierarchy_follows_number_system_not_a_fixed_indent(tmp_path, prefix, levels):
    path = tmp_path / "schools.pdf"
    labels = prefix + ["一、校车", "（一）运营", "二、轮渡"]
    with pymupdf.open() as doc:
        p = doc.new_page()
        for i, title in enumerate(labels):
            p.insert_text((45, 85 + 100 * i), title, fontname="china-s", fontsize=15)
            p.insert_text((45, 120 + 100 * i), "采用当地登记记录。", fontname="china-s")
        doc.save(path)
    h = pdf_structure.outline(path, "x")
    assert [s["section"] for s in h] == labels
    assert [s["level"] for s in h] == levels
    assert h[-3]["end_offset"] == h[-1]["start_offset"]


def test_larger_title_and_subtitle_over_a_folio_with_smaller_type(tmp_path):
    path = tmp_path / "parks.pdf"
    with pymupdf.open() as doc:
        a = doc.new_page()
        a.insert_text((60, 150), "不切断首段。", fontname="china-s")
        a.insert_text((60, 200), "概述各区水系。", fontname="china-s")
        a.insert_text((60, 742), "1.1公园", fontname="china-s", fontsize=19)
        a.insert_text((60, 767), "与湖岸", fontname="china-s", fontsize=19)
        a.insert_text((280, 814), "Page 1 of 2", fontsize=8)
        b = doc.new_page()
        b.insert_text((54, 26), "Seasonal Bulletin", fontsize=9)
        b.insert_text((60, 83), "——便道网络研究", fontname="china-s", fontsize=14)
        b.insert_text((60, 153), "不含支线。", fontname="china-s")
        b.insert_text((60, 183), "现场完成核查。", fontname="china-s")
        b.insert_text((60, 294), "1.2调整", fontname="china-s", fontsize=17)
        doc.save(path)
    h = pdf_structure.outline(path, "x")
    assert [s["section"] for s in h] == ["1.1公园与湖岸——便道网络研究", "1.2调整"]
    assert h[0]["title_end_page"] == 2 and h[0]["end_offset"] == h[1]["start_offset"]
    assert all(s["level"] == 2 for s in h)
    assert "Seasonal Bulletin" in parse_document(path).blocks[1].text


def test_short_left_heading_separates_two_parallel_bands_without_gutter_crossing(
    tmp_path,
):
    path = tmp_path / "zones.pdf"

    def put(x, y, t):
        p.insert_text((x, y), t, fontname="china-s")

    with pymupdf.open() as doc:
        p = doc.new_page()
        for y in (120, 290):
            for x, side in [(49, "左"), (336, "右")]:
                put(x, y, side + "岸第一段。")
                put(x, y + 24, side + "岸第二段。")
        put(49, 220, "第二节图示")
        doc.save(path)
    first, last = chunk_theory_document(parse_document(path))
    assert "右岸第二段" in first.content and "第二节" not in first.content
    assert first.content.index("左岸第二段") < first.content.index("右岸第一段")
    assert (
        last.content.startswith("第二节图示") and last.content.count("右岸第二段") == 1
    )


def test_toc_entries_and_quantities_not_reused_as_heading_labels(tmp_path):
    path = tmp_path / "contents.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page()
        for i, title in enumerate(["目 录", "第一章档案……3", "第二章事例……9"]):
            p.insert_text((55, 80 + 30 * i), title, fontname="china-s", fontsize=16)
        p = doc.new_page()
        p.insert_text((55, 64), "第一章档案", fontname="china-s", fontsize=16)
        p.insert_text((55, 120), "核对档案清单。", fontname="china-s")
        p.insert_text((55, 176), "1.5 万人", fontname="china-s")
        doc.save(path)
    (h,) = pdf_structure.outline(path, "x")
    assert h["section"] == "第一章档案" and h["page_start"] == 2


def test_folio_list_and_small_running_caption_do_not_duplicate_numbered_title(tmp_path):
    path = tmp_path / "folio.pdf"
    with pymupdf.open() as d:
        p = d.new_page()
        for i, title in enumerate(["第一章问卷", "第二章访谈"]):
            p.insert_text((42, 130 + i * 40), title, fontname="china-s")
            p.insert_text((521, 130 + i * 40), str(2 + i))
        p = d.new_page()
        p.insert_text((45, 30), "第一章问卷", fontname="china-s", fontsize=8)
        p.insert_text((45, 120), "第一章问卷", fontname="china-s", fontsize=17)
        p.insert_text((45, 171), "本章采用入户调查。", fontname="china-s")
        p.insert_text((45, 212), "有效问卷统计见下表。", fontname="china-s")
        p.insert_text((45, 301), "1.12分组依据", fontname="china-s", fontsize=15)
        d.save(path)
    h = pdf_structure.outline(path, "x")
    assert [(x["section"], x["page_start"], x["level"]) for x in h] == [
        ("第一章问卷", 2, 1),
        ("1.12分组依据", 2, 2),
    ]
    assert "第一章问卷" in parse_document(path).blocks[0].text
