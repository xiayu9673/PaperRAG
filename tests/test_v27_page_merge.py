"""Real mixed pages and search. The OCR adapters receive only synthetic images."""
import pymupdf
import pytest

from paper_rag.page_ocr import inspect_pages
from tests.test_ocr_concurrency import library, page, settle, submit
from tests.test_page_ocr import accepted, request

NATIVE = "VillageA\n120"
SCAN = "VillageB\n120"


def mixed_sheet(path, native=NATIVE, scanned=SCAN, position=(80, 215)):
    with pymupdf.open() as doc, pymupdf.open() as bitmap:
        doc.new_page().insert_text((42, 85), "An ordinary opening page with native text.")
        sheet = bitmap.new_page(width=450, height=340)
        sheet.insert_text(position, scanned, fontsize=24, lineheight=1.5)
        target = doc.new_page(width=450, height=340)
        target.insert_image(target.rect, stream=sheet.get_pixmap(matrix=pymupdf.Matrix(2, 2)).tobytes("png"))
        target.insert_text((80, 65), native, fontsize=24, lineheight=1.5)
        doc.save(path)
    assert inspect_pages(path) == (2, {2: native})


def search(client, scope, phrase):
    resp = client.post("/api/search", json=dict(scope, mode="keyword", query=phrase,
                                               exact_phrase=phrase, rerank=False))
    assert resp.is_success
    return resp.json()["hits"]


def check_counts(client, scope):
    for name in ("VillageA", "VillageB"):
        hit, = search(client, scope, name)
        assert hit["content"].count(name) == 1 and hit["content"].count("120") == 1
    assert sum(h["content"].count("120") for h in search(client, scope, "120")) == 2


@pytest.mark.parametrize("kb", ["theory", "primary"])
def test_same_value_survives_edit_failure_retry_and_reindex(tmp_path, kb, monkeypatch):
    results = iter([SCAN, "VillageB"])
    with library(tmp_path, kb, ocr=lambda _: [next(results)]) as (engine, client, folder, scope):
        pdf = folder / "sheet.pdf"
        mixed_sheet(pdf)
        original = pdf.read_bytes()
        sync = engine.sync_theory if kb == "theory" else engine.sync_primary
        assert not sync().errors
        token = page(client, scope, pdf)["token"]
        assert accepted(client, "ocr", token=token, page=2)["text"] == SCAN
        # On a retry the engine misses the number. The user types it back.
        draft = accepted(client, "ocr", token=token, page=2)["text"]
        assert draft == "VillageB" and not search(client, scope, "VillageB")
        payload = dict(token=token, pages=[2], confirmed=True, texts={"2": draft + "\n120"})

        def fail(*args):
            raise OSError("simulated write failure")

        with monkeypatch.context() as patch:
            patch.setattr("paper_rag.store.tokenize_for_fts", fail)
            assert not request(client, "save", **payload).is_success
        assert not search(client, scope, "VillageB")
        assert accepted(client, "save", **payload)["saved"] == {"2": SCAN}
        assert not request(client, "save", **payload).is_success
        check_counts(client, scope)
        assert not sync(force_reindex=True).errors
        reopened = page(client, scope, pdf)
        assert reopened["pages"][0]["text"] == SCAN
        assert not request(client, "ocr", token=reopened["token"], page=2).is_success
        check_counts(client, scope)
        assert pdf.read_bytes() == original


@pytest.mark.parametrize(("fallback", "scan"), [(False, SCAN), (True, SCAN), (True, "120")])
def test_batch_drafts_keep_duplicate_cells_until_review(tmp_path, fallback, scan):
    sent = []

    def cloud(**kw):
        sent.append(kw["filename"])
        return {"code": 0, "data": {"result": {"outputs": {"markdown": scan}}}}

    def local(images):
        assert [p.name for p in images] == ["page_0002.png"]
        return ["" if fallback else scan]

    with library(tmp_path, ocr=local, cloud=cloud) as (engine, client, folder, scope):
        pdf = folder / "sheet.pdf"
        mixed_sheet(pdf, scanned=scan)
        assert not engine.sync_theory().errors
        options = {}
        if fallback:
            doc, = client.get("/api/files", params=scope).json()["files"]
            options = dict(cloud_fallback=True, revisions={pdf.name: doc["summary_revision"]},
                           confirmed_host=client.get("/api/overview").json()["local_ocr"]["fallback_host"])
        job = settle(client, submit(client, scope, [pdf.name], **options))
        assert job["meta"]["draft_pages"] == 1
        assert sent == (["page.pdf"] if fallback else [])
        opened = page(client, scope, pdf)
        row, = opened["pages"]
        assert row["draft"] == scan and row["cloud_draft"] == fallback
        assert not row["ignored"] and not search(client, scope, "VillageB")
        assert sum(h["content"].count("120") for h in search(client, scope, "120")) == 1
        accepted(client, "save", token=opened["token"], pages=[2], confirmed=True, texts={"2": row["draft"]})
        if scan == SCAN:
            check_counts(client, scope)
        else:
            # A cloud response identical to a native cell is not an empty page.
            assert sum(h["content"].count("120") for h in search(client, scope, "120")) == 2


@pytest.mark.parametrize(("native", "scan"), [
    ("120", "120"),
    ("2025", "2025\n2025"),
    ("Lee\n2025", "Lee\n2025"),
    ("Watermark", "Watermark\nVillageB"),
])
def test_same_text_unknown_position_remains_reviewable(tmp_path, native, scan):
    with library(tmp_path, ocr=lambda _: [scan]) as (engine, client, folder, scope):
        pdf = folder / "sheet.pdf"
        mixed_sheet(pdf, native, scan, position=(275, 65))
        assert not engine.sync_theory().errors
        token = page(client, scope, pdf)["token"]
        assert accepted(client, "ocr", token=token, page=2)["text"] == scan
        assert accepted(client, "save", token=token, pages=[2], confirmed=True,
                        texts={"2": scan})["saved"] == {"2": scan}
        assert page(client, scope, pdf)["pages"][0]["text"] == scan
