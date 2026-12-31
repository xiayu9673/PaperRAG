"""Verify the consequences described by Studio's discard confirmation, offline."""

from tests.test_ocr_concurrency import DRAFT, book, library, page, settle, submit
from tests.test_page_ocr import accepted, request


def test_ignore_and_restore_reminder_with_mixed_batch_drafts(tmp_path):
    calls = []

    def local(images):
        return [DRAFT if p.stem == "page_0001" else "" for p in images]

    def cloud(**kw):
        calls.append(kw["filename"])
        return {"code": 0, "data": {"result": {"outputs": {"markdown": "Synthetic remote draft"}}}}

    with library(tmp_path, ocr=local, cloud=cloud) as (engine, client, root, scope):
        pdf = root / "合成样刊.pdf"
        book(pdf, 5, {1, 3})
        original = pdf.read_bytes()
        assert not engine.sync_theory().errors
        (doc,) = client.get("/api/files", params=scope).json()["files"]
        job = submit(
            client, scope, [pdf.name], cloud_fallback=True, revisions={pdf.name: doc["summary_revision"]},
            confirmed_host=client.get("/api/overview").json()["local_ocr"]["fallback_host"],
        )
        assert settle(client, job)["meta"]["draft_pages"] == 2
        opened = page(client, scope, pdf)
        first, third = opened["pages"]
        assert first["draft"] == DRAFT and not first["cloud_draft"]
        assert third["cloud_draft"] and "Synthetic remote draft" in third["draft"]

        options = dict(token=opened["token"], pages=[1, 3])
        assert not request(client, "ignore", **options).is_success
        assert page(client, scope, pdf)["pages"] == opened["pages"]

        # Only the confirmed selection is discarded. The other draft must
        # survive reopening and the reminder must not rerun the remote OCR.
        options["pages"] = [3]
        accepted(client, "ignore", confirmed=True, **options)
        assert page(client, scope, pdf)["pages"][1]["ignored"]
        accepted(client, "restore", confirmed=True, **options)
        kept, restored = page(client, scope, pdf)["pages"]
        assert kept == first
        assert not restored["ignored"] and not restored["draft"] and not restored["cloud_draft"]
        assert calls == ["page.pdf"] and pdf.read_bytes() == original
