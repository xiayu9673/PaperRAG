"""Only generated PDFs, isolated indexes and the real native reading path."""

import pymupdf
import pytest

from paper_rag import page_ocr, parsers, pdf_watermarks
from paper_rag.ocr_geometry import native_text
from paper_rag.pdf_watermarks import detect, strip_marks
from paper_rag.pdf_worker import pdf_task
from paper_rag.reading import _page_bodies
from tests.test_ocr_concurrency import library, page
from tests.test_page_ocr import accepted, request

MARK = "合成资料仅供离线阅读请勿传播"
NOTE = "提议未执行，仍是计划。"


def stamp(p, x, y, label=MARK, *, angle=30, size=15, opacity=.28):
    xy = pymupdf.Point(x, y)
    p.insert_text(
        xy, label, fontsize=size, fontname="china-s", fill_opacity=opacity,
        morph=(xy, pymupdf.Matrix(angle)),
    )


def tiled(p, label=MARK, *, columns=(45, 323), **options):
    for y in range(132, 833, 100):
        for x in columns:
            stamp(p, x, y, label, **options)


def image(p):
    with pymupdf.open() as bitmap:
        src = bitmap.new_page(width=600, height=840)
        src.insert_text((62, 230), "影印图中有原始记录。", fontname="china-s", fontsize=20)
        p.insert_image(p.rect, stream=src.get_pixmap().tobytes("png"))


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pdf_task
def test_exact_native_offsets_and_same_word_in_the_body(tmp_path, rotation):
    path = tmp_path / "叠印.pdf"
    with pymupdf.open() as doc:
        for _ in range(3):
            p = doc.new_page(width=650, height=920)
            p.set_cropbox((20, 38, 620, 878))
            tiled(p)
            p.insert_text((60, 265), "  记录：原件。", fontname="china-s")
            p.insert_text((60, 288), MARK, fontname="china-s")
            p.insert_text((60, 311), NOTE, fontname="china-s")
            p.insert_text((555, 470), MARK, fontname="china-s", rotate=90)
            stamp(p, 55, 380, "未执行", opacity=1)
            stamp(p, 330, 380, "未执行", opacity=1)
            p.set_rotation(rotation)
        doc.save(path)
    old = path.read_bytes()
    native = dict(enumerate(_page_bodies(path, 1, 3), 1))
    result = detect(path, 1, 3, native=native)
    assert set(result) == {1, 2, 3}
    assert detect(path, 2, 2) == {2: result[2]}
    assert detect(path, 1, 3, native={1: "换页", 2: native[2]}) == {2: result[2]}
    with pymupdf.open(path) as doc:
        for n, spans in result.items():
            text = native_text(doc[n - 1])
            assert text == native[n]
            assert len(spans) == 16 and spans == sorted(set(spans))
            assert all(text[a:b] == MARK for a, b in spans)
            assert set(spans) <= {(item["start"], item["end"]) for item in text.regions}
            body = strip_marks(text, spans)
            assert body.count(MARK) == 2 and body.count("未执行") == 3
            assert NOTE in body and "记录：原件。" in body
        assert not doc.is_dirty
    assert [b.text for b in parsers.parse_document(path).blocks] == list(native.values())
    assert path.read_bytes() == old


@pdf_task
def test_neighbours_bound_the_work_and_confirm_the_location(tmp_path, monkeypatch):
    path = tmp_path / "合成.pdf"
    with pymupdf.open() as doc:
        for number in range(1, 12):
            p = doc.new_page(width=600, height=840)
            p.insert_text((62, 80), NOTE, fontname="china-s")
            stamp(p, 130, 560 if number in (5, 6) else 340, size=24)
        doc.save(path)
    calls = []
    original = pdf_watermarks._observations

    def counted(p):
        calls.append(p.number + 1)
        return original(p)

    monkeypatch.setattr(pdf_watermarks, "_observations", counted)
    assert len(detect(path, 5, 5)[5]) == 1
    assert sorted(calls) == [4, 5, 6]
    calls.clear()
    assert set(detect(path, 3, 7)) == set(range(3, 8))
    assert sorted(calls) == list(range(2, 9))
    with pytest.raises(ValueError):
        detect(path, 0, 4)
    def damaged(p):
        if p.number + 1 == 6:
            raise RuntimeError("unreadable neighbouring page")
        return original(p)

    monkeypatch.setattr(pdf_watermarks, "_observations", damaged)
    assert detect(path, 5, 5) == {}


@pdf_task
def test_reject_unconfirmed_positions_and_diagonal_table_entries(tmp_path):
    path = tmp_path / "表格.pdf"
    with pymupdf.open() as doc:
        for number in range(3):
            p = doc.new_page(width=600, height=840)
            stamp(p, 100, 280 + 105 * number, size=20)
            for x in (42, 221, 402):
                stamp(p, x, 690, "仅供参考", size=10)
                p.insert_text((x, 724), "120", fontsize=10)
            stamp(p, 44, 80, "未列入计划", size=10)
            stamp(p, 250, 80, "未列入计划", size=10)
            stamp(p, 480, 80, "未列入计划", size=10)
        doc.save(path)
    assert detect(path, 1, 3) == {}


@pytest.mark.parametrize("label,columns", [
    (MARK, (45, 323)),
    ("仅供研究参考", (40, 220, 405)),
])
@pdf_task
def test_single_page_tiling_requires_a_notice_and_faint_ink(tmp_path, label, columns):
    path = tmp_path / "单页.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=600, height=840)
        tiled(p, label, columns=columns)
        stamp(p, 43, 245, "未执行", opacity=1)
        doc.save(path)
    text, = _page_bodies(path, 1, 1)
    assert strip_marks(text, detect(path, 1, 1)[1]) == "未执行"
    assert page_ocr.inspect_pages(path) == (1, {})


@pytest.mark.parametrize("label,opacity", [(MARK, 1), ("计划尚未执行", .2)])
@pdf_task
def test_lack_of_corroboration_keeps_ambiguous_single_page(tmp_path, label, opacity):
    path = tmp_path / "未决.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=600, height=840)
        tiled(p, label=label, opacity=opacity)
        doc.save(path)
    assert detect(path, 1, 1) == {}
    text, = _page_bodies(path, 1, 1)
    assert strip_marks(text, [(0, 2), (1, 4)]) == text


@pytest.mark.parametrize("rotation", [0, 90])
@pdf_task
def test_dense_labels_alone_do_not_clear_scan_warning(tmp_path, rotation):
    path = tmp_path / "图片.pdf"
    with pymupdf.open() as doc:
        for i in range(3):
            p = doc.new_page(width=600, height=840)
            image(p)
            tiled(p, angle=0 if i == 1 else 30)
            if i == 2:
                for j in range(15):
                    p.insert_text((52, 48 + j * 48), f"第{j}项。" + NOTE, fontname="china-s")
            p.set_rotation(rotation)
        doc.save(path)
    first, second, third = _page_bodies(path, 1, 3)
    assert len(first) > 160 and first.count(MARK) == 16
    assert len(second) > 160 and third.count(NOTE) == 15
    assert page_ocr.inspect_pages(path) == (3, {1: first})
    parsed = parsers.parse_document(path)
    assert [b.text for b in parsed.blocks] == [first, second, third]
    assert any("1/3 页疑似扫描图片" in w for w in parsed.warnings)


@pdf_task
def mixed(path):
    with pymupdf.open() as doc:
        for marked in (False, True):
            p = doc.new_page(width=600, height=840)
            image(p)
            if marked:
                tiled(p)
        doc.save(path)


def test_reindex_keeps_older_decisions_while_new_page_needs_review(tmp_path, monkeypatch):
    with library(tmp_path) as (engine, client, folder, scope):
        path = folder / "混合.pdf"
        mixed(path)
        old = path.read_bytes()
        current = parsers.is_scan_page
        with monkeypatch.context() as patch:
            def previous(p, text):
                return len(text) < 160 and current(p, text)

            patch.setattr(parsers, "is_scan_page", previous)
            patch.setattr(page_ocr, "is_scan_page", previous)
            assert not engine.sync_theory().errors
            ticket = page(client, scope, path)
            assert [r["page"] for r in ticket["pages"]] == [1]
            accepted(client, "ignore", token=ticket["token"], pages=[1], confirmed=True)
        assert not engine.sync_theory(force_reindex=True).errors
        info = engine.theory_store.indexed_source(str(path.resolve()))
        assert "1/2 页疑似扫描图片" in info["warnings_json"]
        listing = client.get("/api/files", params=scope).json()["files"]
        assert listing[0]["ocr_pending_pages"] == 1
        preview = client.get("/api/file/preview", params=dict(scope, rel_path=path.name)).json()
        assert preview["page_ocr"] == dict(done=0, ignored=1, total=2)
        ticket = page(client, scope, path)
        assert [(r["page"], r["ignored"]) for r in ticket["pages"]] == [(1, True), (2, False)]
        assert not request(client, "ocr", token=ticket["token"], page=1).is_success
        accepted(client, "ignore", token=ticket["token"], pages=[2], confirmed=True)
        assert not engine.sync_theory(force_reindex=True).errors
        assert all(r["ignored"] for r in page(client, scope, path)["pages"])
        listing = client.get("/api/files", params=scope).json()["files"]
        assert listing[0]["ocr_pending_pages"] == 0 and not listing[0]["has_warning"]
        assert path.read_bytes() == old


def test_unconfirmed_drafts_and_historical_warning_counts():
    saved = dict(pages=[1, 2, 3], ignored=[1], texts={"2": NOTE}, drafts={"3": "待核"})
    warnings = ["检测到 2/4 页疑似扫描图片无文字层"] * 2 + ["检测到 3/7 页疑似扫描图片无文字层"]
    count = page_ocr.warned_pages(warnings, 4)
    assert count == 2
    assert page_ocr.review_summary(saved, count, 4) == dict(done=1, ignored=1, drafts=1, total=4)
    assert page_ocr.review_summary(saved, None, 4) == dict(done=1, ignored=1, drafts=1, total=3)
    assert page_ocr.review_summary(saved, 4, 4)["total"] == 4
