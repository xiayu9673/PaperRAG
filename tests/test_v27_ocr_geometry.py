"""Synthetic page observations only. Do not require a local OCR language pack."""
import hashlib
from io import BytesIO
import json
from types import SimpleNamespace

import numpy as np
from PIL import Image
import pymupdf
import pytest

from paper_rag import local_ocr
from paper_rag.feedback import InputProblem
from paper_rag.ocr_geometry import RegionText, clean_ocr_text, native_text, normalized_box, quad_box, restore_box
from paper_rag.parsers import _pdf_reading_order
from paper_rag.pdf_worker import pdf_session

TOP = [.1, .2, .5, .3]
BOTTOM = [.1, .7, .5, .8]


def mark(start, end, box):
    return dict(start=start, end=end, box=box)


def test_plain_text_behavior_and_repeated_values_after_strip():
    text = RegionText("  𠮷村\n120\n120  ", [mark(2, 4, TOP), mark(5, 8, TOP), mark(9, 12, BOTTOM)])
    cleaned = text.strip()
    assert isinstance(cleaned, str) and json.loads(json.dumps(cleaned)) == "𠮷村\n120\n120"
    assert cleaned.regions == [mark(0, 2, TOP), mark(3, 6, TOP), mark(7, 10, BOTTOM)]
    assert cleaned.strip().regions == cleaned.regions
    assert cleaned.strip("120").regions == cleaned.regions[:2]
    assert RegionText("x", [mark(0, 2, TOP), mark(True, 1, TOP), mark(0, 1, None)]).regions == []


@pytest.mark.parametrize(("rotation", "output"), [
    (0, [.1, .2, .5, .3]), (90, [.2, .5, .3, .9]),
    (180, [.5, .7, .9, .8]), (270, [.7, .1, .8, .5]),
])
def test_undo_clockwise_rotation(rotation, output):
    assert restore_box(TOP, rotation=rotation) == output


def test_inverse_split_crop_rotation_and_perspective():
    # The right-hand piece occupies [0.5, 1] in x, cropped to the middle 80% in y.
    right = [.5, .1, 1, .9]
    assert restore_box(TOP, crop=right, rotation=90) == [.6, .5, .65, .82]
    # x' = x / (1 + x), y' = y / (1 + x). Compute the inverse at all corners.
    forward = [[1., 0, 0], [0, 1., 0], [1., 0, 1.]]
    assert restore_box([.2, .1, .4, .3], perspective=forward) == [.25, .125, .666667, .5]
    assert restore_box([.2, .1, .4, .3], perspective=forward, crop=right,
                       rotation=90) == [.5625, .366667, .75, .7]
    # Column skew: the top-left and bottom-right corners alone give wrong bounds.
    assert restore_box([.3, .2, .6, .4], perspective=[
        [1., .5, 0], [0, 1., 0], [0, 0, 1.]
    ]) == [.1, .2, .5, .4]


def test_do_not_invent_bounds_for_uncertain_coordinates():
    for bad in (None, [1], [.1, 0, .1, .4], [0, .1, 1.1, .2], [False, 0, 1, 1],
                [0, 0, float("inf"), 1], [0, 0, 1, float("nan")]):
        assert normalized_box(bad) is None
        assert restore_box(TOP, crop=bad) is None
    assert restore_box(TOP, rotation=15) is None
    assert restore_box(TOP, perspective=np.zeros((3, 3))) is None
    assert restore_box(TOP, perspective=np.eye(2)) is None
    assert restore_box(TOP, perspective=[[1., 0, 0], [0, 1., 0], [4., 0, 1.]]) is None
    assert restore_box(TOP, perspective=[[1., 0, .8], [0, 1., 0], [0, 0, 1.]]) is None
    assert quad_box([(0, 0), (1, 1), (1, 0), (0, 1)], 100, 100) is None
    assert quad_box([(0, 0), (float("nan"), 1), (1, 1), (0, 1)], 100, 100) is None


def test_vision_batch_order_legacy_output_and_unaligned_text(tmp_path, monkeypatch):
    paths = [tmp_path / f"page-{n}.png" for n in range(4)]
    first = dict(file=str(paths[0]), text=" 甲\n120\n120 ", segments=[
        dict(text="甲"), dict(text="120", box=TOP), dict(text="120", box=BOTTOM)
    ])
    old = dict(file=str(paths[1]), text="旧格式")
    incomplete = dict(file=str(paths[2]), text="120\n120", segments=[dict(text="120", box=TOP)])
    monkeypatch.setattr(local_ocr, "_has_macos_vision", lambda: True)
    monkeypatch.setattr(local_ocr, "_ensure_vision_binary", lambda *a, **kw: tmp_path / "vision")
    monkeypatch.setattr(local_ocr.subprocess, "run", lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout=json.dumps([incomplete, old, first])))
    pages, _ = local_ocr._run_local_ocr_dispatch(paths, tmp_path)
    assert pages == ["甲\n120\n120", "旧格式", "120\n120", ""]
    assert pages[0].regions == [mark(2, 5, TOP), mark(6, 9, BOTTOM)]
    assert not any(p.regions for p in pages[1:])


def test_rapidocr_pixel_quads_keep_text_without_known_bounds(monkeypatch, tmp_path):
    path = tmp_path / "page.png"
    Image.new("RGB", (400, 100)).save(path)
    results = [[np.array([[40, 21], [198, 20], [200, 29], [41, 30]]), " 120 ", .99],
               [None, "  ", .1], [None, "𠮷村", .8],
               [[[40, 70], [200, 70], [200, 80], [40, 80]], "120", .95]]
    monkeypatch.setattr(local_ocr, "_RAPIDOCR_INSTANCE", lambda _: (results, None))
    page, unknown = local_ocr._run_rapidocr_on_images([path, tmp_path / "missing.png"])
    assert page == unknown == "120\n𠮷村\n120"
    assert page.regions == [mark(0, 3, TOP), mark(7, 10, BOTTOM)]
    assert unknown.regions == []


def test_winrt_single_file_word_boundaries_and_original_whitespace(tmp_path, monkeypatch):
    path = tmp_path / "page.png"
    response = dict(file=str(path), text=" 𠮷 村\r\n120  ", segments=[
        dict(text="𠮷", box=TOP), dict(text="村", box=[0, 0, 0, 0]), dict(text="120", box=BOTTOM)
    ])
    monkeypatch.setattr(local_ocr.subprocess, "run", lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout="\ufeff" + json.dumps(response)))
    page, = local_ocr._run_windows_winrt_ocr_on_images([path])
    assert page == "𠮷 村\r\n120"
    assert page.regions == [mark(0, 1, TOP), mark(5, 8, BOTTOM)]
    cleaned = clean_ocr_text(page)
    assert cleaned == "𠮷 村\n120"
    assert cleaned.regions == [mark(0, 1, TOP), mark(4, 7, BOTTOM)]
    response["segments"][1]["text"] = "区"
    unaligned, = local_ocr._run_windows_winrt_ocr_on_images([path])
    assert unaligned == page and unaligned.regions == []


def test_clean_ocr_offsets_cover_mixed_line_breaks_and_preserve_raw_input():
    raw = RegionText("\r\n 𠮷村\r\n120\r120\n  ", [mark(3, 10, TOP), mark(11, 14, BOTTOM)])
    clean = clean_ocr_text(raw)
    assert clean == "𠮷村\n120\n120"
    assert clean.regions == [mark(0, 6, TOP), mark(7, 10, BOTTOM)]
    assert clean_ocr_text(clean).regions == clean.regions
    assert raw[3:10] == "𠮷村\r\n120" and raw.regions[1]["start"] == 11
    assert clean_ocr_text("  a \r\n\r\nb\rc   ") == "a \n\nb\nc"
    assert clean_ocr_text(None) == ""


@pytest.mark.parametrize("method", ["single", "batch", "whole"])
def test_crlf_ocr_keeps_bounds_after_textarea_save_and_sidecar_read(tmp_path, method):
    from tests.test_ocr_concurrency import library, settle, submit
    from tests.test_page_ocr import accepted
    from tests.test_v27_scan_proof import NAME, SCAN, layer, mixed, proof, recognize, whole_ocr

    def winrt(images):
        return [RegionText.from_segments(page.replace("\n", "\r\n"), [
            dict(text=page[r["start"]:r["end"]], box=r["box"]) for r in page.regions
        ]) for page in recognize(images)]

    with library(tmp_path, ocr=winrt) as (engine, client, root, selection):
        mixed(root / NAME)
        assert not engine.sync_theory().errors
        scope = dict(selection, rel_path=NAME)
        if method == "whole":
            whole_ocr(client, scope)
            assert b"\r\r\n" not in (root / NAME).with_suffix(".ocr.md").read_bytes()
        else:
            if method == "batch":
                job = settle(client, submit(client, selection, [NAME]))
                assert job["meta"]["draft_pages"] == 1
            opened = accepted(client, "open", **scope)
            token = opened["token"]
            if method == "single":
                draft = accepted(client, "ocr", token=token, page=2)["text"]
            else:
                draft = opened["pages"][0]["draft"]
            assert draft == SCAN
            # Browser textarea.value is LF, even when the native result was CRLF.
            accepted(client, "save", token=token, pages=[2], confirmed=True, texts={"2": SCAN})
            reopened, = accepted(client, "open", **scope)["pages"]
            assert reopened["text"] == SCAN and reopened["regions"]
        data = proof(client, scope, page=2)
        source = layer(data, "ocr" if method == "whole" else "extra")
        assert source["text"] == SCAN
        regions = source["regions"]
        assert [SCAN[r["start"]:r["end"]] for r in regions] == SCAN.splitlines()
        assert regions[1]["box"][1] < regions[3]["box"][1]


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_native_table_on_mixed_cropped_page_uses_rendered_orientation(tmp_path, rotation):
    pdf = tmp_path / "mixed.pdf"
    with pymupdf.open() as doc, pymupdf.open() as source:
        image = source.new_page(width=500, height=400)
        image.insert_text((80, 260), "Scanned only", fontsize=24)
        page = doc.new_page(width=500, height=400)
        page.insert_image(page.rect, stream=image.get_pixmap().tobytes("png"))
        for x, y, s in ((70, 100, "A  tons"), (70, 175, "B   kg"), (265, 100, "120"), (265, 175, "120")):
            page.insert_text((x, y), s, fontsize=24)
        page.set_cropbox(pymupdf.Rect(30, 40, 450, 340))
        page.set_rotation(rotation)
        doc.save(pdf)
    with pdf_session(pdf, "test") as (_, apply):
        text = apply(lambda d: native_text(d[0]))
        assert text == apply(lambda d: _pdf_reading_order(d[0]))
        png = apply(lambda d: d[0].get_pixmap().tobytes("png"))
    assert "Scanned only" not in text
    assert [text[r["start"]:r["end"]] for r in text.regions] == ["A  tons", "B   kg", "120", "120"]
    with Image.open(BytesIO(png)) as raster:
        for item in text.regions:
            bounds = [round(n * size) for n, size in zip(item["box"], raster.size * 2)]
            assert raster.crop(bounds).convert("L").getextrema()[0] < 100
    # The two equal values are distinguishable by the original row even after rotation.
    for i, expected_y in enumerate((.17, .42)):
        x, y = .60, expected_y
        for _ in range(rotation // 90):
            x, y = 1 - y, x
        hits = [r for r in text.regions if r["box"][0] < x < r["box"][2] and r["box"][1] < y < r["box"][3]]
        assert hits == [text.regions[i + 2]]


def test_whole_book_keeps_pdf_and_output_hashes_and_page_local_ranges(tmp_path):
    pdf = tmp_path / "sample.pdf"
    with pymupdf.open() as doc:
        for _ in range(3):
            doc.new_page(width=200, height=120)
        doc.save(pdf)
    original = pdf.read_bytes()
    pages = iter([RegionText("  120\n", [mark(2, 5, TOP)]), "plain",
                  RegionText("𠮷\n120", [mark(2, 5, BOTTOM)])])
    result = local_ocr.parse_pdf_with_local_ocr(pdf, cache_dir=tmp_path, printed_page_start=49,
                                                batch_pages=2, ocr_images_fn=lambda imgs: [next(pages) for _ in imgs])
    assert result.region_map == {
        "1": dict(regions=[mark(0, 3, TOP)], digest=hashlib.sha256(b"120").hexdigest()),
        "3": dict(regions=[mark(2, 5, BOTTOM)], digest=hashlib.sha256("𠮷\n120".encode()).hexdigest()),
    }
    assert result.pdf_digest == hashlib.sha256(original).hexdigest() and pdf.read_bytes() == original
    saved = result.output_md.read_bytes()
    assert result.output_digest == hashlib.sha256(saved).hexdigest()
    assert "原书页码 p.51 | PDF p.3" in saved.decode() and b"regions" not in saved
    with pytest.raises(InputProblem, match="页数"):
        local_ocr.parse_pdf_with_local_ocr(pdf, cache_dir=tmp_path, ocr_images_fn=lambda _: ["wrong count"])
    assert result.output_md.read_bytes() == saved


def test_do_not_bind_a_concurrent_sidecar_edit_to_new_coordinates(tmp_path, monkeypatch):
    pdf = tmp_path / "sample.pdf"
    with pymupdf.open() as doc:
        doc.new_page(width=200, height=120)
        doc.save(pdf)
    write = local_ocr.write_recognition

    def replace_after_write(path, *args, **kwargs):
        write(path, *args, **kwargs)
        path.write_bytes(b"external edit")

    monkeypatch.setattr(local_ocr, "write_recognition", replace_after_write)
    with pytest.raises(InputProblem, match="写入后已被修改"):
        local_ocr.parse_pdf_with_local_ocr(pdf, cache_dir=tmp_path,
                                         ocr_images_fn=lambda _: [RegionText("120", [mark(0, 3, TOP)])])
    assert pdf.with_suffix(".ocr.md").read_bytes() == b"external edit"
