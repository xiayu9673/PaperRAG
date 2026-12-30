"""Offline proofing with temporary libraries, synthetic PDFs and known OCR line bounds."""
import base64
from io import BytesIO
from pathlib import Path

from PIL import Image
import pymupdf
import pytest

from paper_rag import backup, scan_proof
from paper_rag.config import add_mounted_primary_project, load_config
from paper_rag.ocr_geometry import RegionText
from tests.test_backup import restore, run
from tests.test_ocr_concurrency import library, settle, submit
from tests.test_page_ocr import _make_scanned_pdf_bytes, accepted

API = "/api/file/scan-proof"
HEADER = "X-PaperRAG-Library"
NAME = "产量表.pdf"
TABLE = "Harvest 2025\nOutput (kg)"
SCAN = "VillageB\n120\nVillageC\n120\n[1] preliminary"
ROWS = [(40, 125), (200, 125), (40, 185), (200, 185), (40, 260)]


def pdf(path, *texts):
    with pymupdf.open() as doc:
        for text in texts:
            page = doc.new_page(width=400, height=300)
            if text:
                page.insert_text((40, 85), text, fontsize=14)
        doc.save(path)


def mixed(path):
    """One native value and two equal values in the raster, each at a different height."""
    with pymupdf.open() as doc, pymupdf.open() as source:
        doc.new_page(width=400, height=300).insert_text((40, 70), TABLE, fontsize=14)
        image = source.new_page(width=400, height=300)
        for xy, text in zip(ROWS, SCAN.splitlines(), strict=True):
            image.insert_text(xy, text, fontsize=14)
        page = doc.new_page(width=400, height=300)
        page.insert_image(page.rect, stream=image.get_pixmap().tobytes("png"))
        page.insert_text((40, 65), "VillageA", fontsize=14)
        page.insert_text((200, 65), "120", fontsize=14)
        doc.save(path)


def recognize(images):
    """Synthetic observations in displayed-page fractions. No OCR models are loaded."""
    results = []
    for image in images:
        assert image.read_bytes().startswith(b"\x89PNG")
        regions = []
        start = 0
        for (x, y), line in zip(ROWS, SCAN.splitlines(), strict=True):
            box = [x/400, (y-16)/300, (x+len(line)*8)/400, (y+4)/300]
            regions.append(dict(start=start, end=start+len(line), box=box))
            start += len(line) + 1
        results.append(RegionText(SCAN, regions))
    return results


def proof(client, scope, action="page", **kw):
    response = client.post(API, json=dict(scope, action=action, **kw))
    assert response.is_success, response.text[:240]
    assert "no-store" in response.headers["cache-control"]
    return response.json()


def reject(client, scope, action, **kw):
    response = client.post(API, json=dict(scope, action=action, **kw))
    assert response.status_code == 409, response.text[:240]
    assert response.json().get("error")
    assert not {"image", "layers", "matches", "parts", "citation"} & response.json().keys()


def opened(client, scope, page=1):
    data = proof(client, scope, page=page)
    return dict(scope, binding=data["binding"])


def layer(data, kind):
    found, = [item for item in data["layers"] if item["kind"] == kind]
    return found


def part(data, text, role="原文", *, kind="native", printed=""):
    source = layer(data, kind)
    start = source["text"].index(text)
    return dict(page=data["page"], start=start, end=start+len(text), text=text, role=role,
                kind=kind, revision=source["revision"], printed=printed)


def supplement(c, scope, *, edit=None):
    token = accepted(c, "open", **scope)["token"]
    draft = accepted(c, "ocr", token=token, page=2)
    assert draft["text"] == SCAN and len(draft["regions"]) == len(ROWS)
    assert [x["kind"] for x in proof(c, scope, page=2)["layers"]] == ["native"]
    accepted(c, "save", token=token, pages=[2], confirmed=True, texts={"2": edit or SCAN})
    return draft


@pytest.mark.parametrize("kb", ["theory", "primary"])
def test_mixed_repeated_cells_and_table_context_survive_sync_move(tmp_path, kb):
    with library(tmp_path, kb, ocr=recognize) as (engine, c, folder, scope):
        path = folder / NAME
        mixed(path)
        original = path.read_bytes()
        sync = engine.sync_theory if kb == "theory" else engine.sync_primary
        assert not sync().errors
        scope.update(rel_path=NAME)
        draft = supplement(c, scope)
        data = proof(c, scope, page=2)
        assert data["total"] == 2 and data["records"] == []
        assert layer(data, "extra")["regions"] == draft["regions"]
        assert all(x["precision"] == "region" for x in data["layers"])
        ref = dict(scope, binding=data["binding"])
        result = proof(c, ref, "find", page=1, last=2, query="120")
        assert result["verified"] is False and not result["unread"]
        assert len(result["matches"]) == 3
        cells = {}
        with Image.open(BytesIO(base64.b64decode(data["image"]))) as image:
            for piece, in result["matches"]:
                source = layer(data, piece["kind"])
                r, = [r for r in source["regions"] if r["start"] <= piece["start"] < r["end"]]
                assert piece["page"] == 2 and source["text"][r["start"]:r["end"]] == "120"
                x, y, xx, yy = r["box"]
                height, = [h for h in (65, 125, 185) if y < (h-5)/300 < yy]
                assert x < .52 < xx
                bounds = [round(a*b) for a, b in zip(r["box"], image.size*2)]
                assert image.crop(bounds).convert("L").getextrema()[0] < 100
                cells[height] = piece, r["box"]
        assert set(cells) == {65, 125, 185}
        assert cells[65][0]["kind"] == "native" and cells[185][0]["kind"] == "extra"
        cover = proof(c, ref, page=1)
        selected = [
            part(cover, "Harvest", "表头", printed="四"),
            part(cover, "Output", "列名", printed="四"),
            part(cover, "2025", "年份", printed="四"),
            part(cover, "kg", "单位", printed="四"),
            part(data, "VillageC", "行名", kind="extra", printed="五"),
            dict(cells[185][0], printed="五", boxes=[cells[65][1]]),
            part(data, "[1] preliminary", "脚注", kind="extra", printed="五"),
        ]
        saved = proof(c, ref, "confirm", parts=selected, confirmed=True)
        assert saved["verified"] and saved["parts"][5]["boxes"] == [cells[185][1]]
        assert "VillageB" not in saved["citation"] and NAME in saved["citation"]
        for row, line in zip(selected, saved["citation"].splitlines()):
            assert row["role"] in line and row["text"] in line
            assert f'PDF 第 {row["page"]} 页' in line and f'原书第 {row["printed"]} 页' in line
        for force in (False, True):
            assert not sync(force_reindex=force).errors
            assert proof(c, opened(c, scope), "copy", token=saved["token"]) == saved
        moved = c.post("/api/file/move", json=dict(scope, target_sub_kb="年报"))
        assert moved.is_success, moved.text[:200]
        assert not sync().errors
        new = dict(scope, rel_path=moved.json()["new_rel_path"])
        reject(c, ref, "copy", token=saved["token"])
        reject(c, new, "copy", token=saved["token"], binding=ref["binding"])
        assert proof(c, opened(c, new), "review", token=saved["token"]) == saved
        assert (folder / new["rel_path"]).read_bytes() == original


def test_typed_correction_drops_boxes_even_for_unchanged_digits(tmp_path):
    with library(tmp_path, ocr=recognize) as (engine, c, folder, scope):
        mixed(folder / NAME)
        assert not engine.sync_theory().errors
        scope.update(rel_path=NAME)
        edited = SCAN.replace("VillageB", "VillageD")
        draft = supplement(c, scope, edit=edited)
        row, = accepted(c, "open", **scope)["pages"]
        assert row["text"] == edited and row["regions"] == []
        data = proof(c, scope, page=2)
        extra = layer(data, "extra")
        assert extra["precision"] == "page" and not extra["regions"]
        assert extra["text"] == edited and layer(data, "native")["regions"]
        forged = dict(part(data, "120", kind="extra"), boxes=[draft["regions"][1]["box"]])
        saved = proof(c, opened(c, scope), "confirm", parts=[forged], confirmed=True)
        assert saved["parts"][0]["boxes"] == []


def test_two_and_three_pages_offsets_confirmation_and_revocation(tmp_path):
    with library(tmp_path) as (engine, c, folder, scope):
        pdf(folder / NAME, "Records: rural", "water   supply", "fell by 5 kg.", "Later changes.")
        assert not engine.sync_theory().errors
        scope.update(rel_path=NAME)
        ref = opened(c, scope)
        for end, query in [(2, "rural water"), (3, "ruralwater supply fell")]:
            found = proof(c, ref, "find", page=1, last=end, query=query)
            assert not found["verified"] and not found["more"] and found["unread"] == []
            pieces, = found["matches"]
            assert [p["page"] for p in pieces] == list(range(1, end+1))
            assert "".join("".join(p["text"].split()) for p in pieces) == "".join(query.split())
            for p in pieces:
                data = proof(c, ref, page=p["page"])
                assert data["records"] == []
                assert layer(data, p["kind"])["text"][p["start"]:p["end"]] == p["text"]
        assert pieces[1]["text"] == "water   supply"
        for bad in ([], pieces*6, pieces[::-1], pieces[::2], pieces + [pieces[2]],
                    [pieces[0], dict(pieces[1], role="表头"), pieces[2]],
                    [dict(pieces[0], role="行名")],
                    [pieces[0], part(proof(c, ref, page=4), "Later", "脚注")]):
            reject(c, ref, "confirm", parts=bad, confirmed=True)
        for field, value in [("start", True), ("end", 999), ("start", -1), ("role", "结论"),
                             ("printed", "1\n伪造"), ("revision", ""), ("kind", "extra"), ("text", "different")]:
            reject(c, ref, "confirm", parts=[dict(pieces[0], **{field: value})], confirmed=True)
        reject(c, ref, "confirm", parts=pieces, confirmed=1)
        assert proof(c, ref, page=2)["records"] == []
        saved = proof(c, ref, "confirm", parts=pieces, confirmed=True)
        token = saved["token"]
        assert "原书第" not in saved["citation"] and all(x["boxes"] for x in saved["parts"])
        assert proof(c, ref, "confirm", parts=pieces, confirmed=True) == saved
        row, = proof(c, ref, page=2)["records"]
        assert row["token"] == token and row["pages"] == [1, 2, 3] and not row["stale"]
        assert "parts" not in row and "citation" not in row
        reject(c, ref, "revoke", token=token, confirmed=False)
        for action in ("copy", "review"):
            assert proof(c, ref, action, token=token) == saved
        assert proof(c, ref, "revoke", token=token, confirmed=True)["removed"]
        for action in ("copy", "review", "revoke"):
            reject(c, ref, action, token=token, confirmed=True)
        assert proof(c, ref, page=3)["records"] == []


def test_missing_pages_and_invalid_ranges_never_join(tmp_path):
    with library(tmp_path) as (engine, c, folder, scope):
        pdf(folder / NAME, "Source text ends", "", "before footnotes", "appendix")
        assert not engine.sync_theory().errors
        ref = opened(c, dict(scope, rel_path=NAME))
        missing = proof(c, ref, page=2)
        assert not missing["layers"] and missing["image"]
        result = proof(c, ref, "find", query="ends before", page=1, last=3)
        assert not result["matches"] and result["unread"] == [2]
        for a, b in [(True, 1), (1, False), (0, 2), (4, 5), (2, 1), (1, 4)]:
            reject(c, ref, "find", page=a, last=b, query="ends")
        for value in (None, 0, 5, True):
            reject(c, ref, "page", page=value)
        for q in ("", "   ", 9, "字"*501):
            reject(c, ref, "find", query=q, page=1)


@pytest.mark.parametrize("marker", [
    "## [原文页码 p.1-2]",
    "## [原书页码 p.38-42 | PDF p.1]",
    "## [原文页码 p.1]\n\nEarlier\n\n## [原文页码 p.1]",
])
def test_ambiguous_or_duplicate_legacy_markers_are_not_exact_pages(tmp_path, marker):
    with library(tmp_path) as (engine, c, folder, scope):
        path = folder / NAME
        pdf(path, "first", "second", "third")
        path.with_suffix(".oxr.md").write_text(
            f"{marker}\n\nAmbiguous\n\n## [原书页码 p.40 | PDF p.3]\n\nDefinite", encoding="utf8")
        assert not engine.sync_theory().errors
        ref = opened(c, dict(scope, rel_path=NAME))
        data = proof(c, ref, page=1)
        assert data["uncertain"] and [x["kind"] for x in data["layers"]] == ["native"]
        found = proof(c, ref, "find", page=1, last=3, query="Ambiguous")
        assert 1 in found["unread"] and not found["matches"]
        old = layer(proof(c, ref, page=3), "oxr")
        assert old["text"] == "Definite" and old["precision"] == "page" and old["regions"] == []


def test_repeated_page_template_cannot_relabel_selected_page(tmp_path):
    with library(tmp_path) as (engine, c, folder, scope):
        pdf(folder / NAME, "Volume: 120", "Volume: 120")
        assert not engine.sync_theory().errors
        ref = opened(c, dict(scope, rel_path=NAME))
        first, second = proof(c, ref, "find", page=1, last=2, query="120")["matches"]
        reject(c, ref, "confirm", parts=[dict(first[0], page=2)], confirmed=True)
        assert first[0]["revision"] != second[0]["revision"]
        assert proof(c, ref, "confirm", parts=second, confirmed=True)["verified"]


def test_scope_library_header_original_version_and_copy_are_checked(tmp_path):
    with library(tmp_path, "primary") as (engine, c, folder, scope):
        path = folder / NAME
        pdf(path, "The original record 120")
        other = engine.config.primary_dir / "Other"
        other.mkdir()
        for dest in (other, engine.config.theory_dir):
            (dest / NAME).write_bytes(path.read_bytes())
        assert not engine.sync_primary().errors and not engine.sync_theory().errors
        scope.update(rel_path=NAME)
        header = c.headers.pop(HEADER)
        reject(c, scope, "page", page=1)
        c.headers[HEADER] = "wrong-library"
        reject(c, scope, "page", page=1)
        c.headers[HEADER] = header
        record = engine.primary_store.indexed_source(str(path.resolve()))
        reject(c, scope, "page", page=1, doc_id=record["doc_id"]+999)
        reject(c, scope, "page", page=1, pdf_revision="0"*64)
        for rel in ("../Other/"+NAME, "./"+NAME, ".hidden/"+NAME, str(path), "file.txt"):
            reject(c, scope, "page", page=1, rel_path=rel)
        for bad in (dict(kb="theory"), dict(project=""), dict(project="missing")):
            reject(c, scope, "page", page=1, **bad)
        data = proof(c, scope, page=1, doc_id=record["doc_id"], pdf_revision=record["file_hash"])
        parts = [part(data, "120")]
        reject(c, scope, "confirm", parts=parts, confirmed=True)
        ref = dict(scope, binding=data["binding"])
        saved = proof(c, ref, "confirm", parts=parts, confirmed=True)
        for alt in (dict(scope, project="Other"), dict(scope, kb="theory", project="")):
            reject(c, alt, "page", page=1, binding=ref["binding"])
            reject(c, alt, "confirm", parts=parts, binding=ref["binding"], confirmed=True)
            here = opened(c, alt)
            reject(c, here, "confirm", parts=parts, confirmed=True)
            assert proof(c, here, page=1)["records"] == []
            for action in ("copy", "review", "revoke"):
                reject(c, here, action, token=saved["token"], confirmed=True)
        assert proof(c, ref, "copy", token=saved["token"]) == saved
        pdf(path, "The changed record 120")
        for action in ("review", "copy"):
            reject(c, ref, action, token=saved["token"])
        reject(c, ref, "confirm", parts=parts, confirmed=True)
        assert not engine.sync_primary(force_reindex=True).errors
        reject(c, ref, "page", page=1)
        current = opened(c, scope)
        reject(c, current, "copy", token=saved["token"])
        reject(c, current, "confirm", parts=parts, confirmed=True)
        assert all(row["stale"] for row in proof(c, current, page=1)["records"])


def whole_ocr(c, scope):
    res = c.post("/api/file/local-ocr", json=dict(scope, dpi=72, printed_page_start=21))
    assert res.is_success, res.text[:240]


def test_whole_ocr_edit_rechecks_document_and_discards_old_map(tmp_path):
    with library(tmp_path, ocr=recognize) as (engine, c, folder, scope):
        path = folder / NAME
        mixed(path)
        assert not engine.sync_theory().errors
        scope.update(rel_path=NAME)
        whole_ocr(c, scope)
        data = proof(c, scope, page=2)
        assert layer(data, "ocr")["precision"] == "region"
        ref = dict(scope, binding=data["binding"])
        parts = [part(data, "VillageC", kind="ocr", printed="22")]
        saved = proof(c, ref, "confirm", parts=parts, confirmed=True)
        side = path.with_suffix(".ocr.md")
        text = side.read_text(encoding="utf8")
        assert "原书页码 p.22 | PDF p.2" in text
        side.write_text(text.replace("VillageB", "VillageD"), encoding="utf8")
        reject(c, ref, "copy", token=saved["token"])
        reject(c, ref, "confirm", parts=parts, confirmed=True)
        uncertain = proof(c, scope, page=2)
        assert uncertain["uncertain"] and not any(x["kind"] == "ocr" for x in uncertain["layers"])
        assert not engine.sync_theory().errors
        new = proof(c, scope, page=2)
        assert new["records"][0]["stale"] and proof(c, scope, page=1)["records"][0]["stale"]
        edited = layer(new, "ocr")
        assert edited["precision"] == "page" and not edited["regions"]
        assert edited["text"] == SCAN.replace("VillageB", "VillageD")
        current = dict(scope, binding=new["binding"])
        reject(c, current, "review", token=saved["token"])
        reject(c, current, "confirm", parts=parts, confirmed=True)
        assert proof(c, current, "revoke", token=saved["token"], confirmed=True)["removed"]


@pytest.mark.parametrize("kb", ["primary", "theory"])
@pytest.mark.parametrize("light", [True, False], ids=["light", "full"])
def test_portable_records_survive_restore_but_open_pages_expire(tmp_path, monkeypatch, kb, light):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    with library(tmp_path, kb, ocr=recognize) as (engine, c, folder, scope):
        mixed(folder / NAME)
        sync = engine.sync_theory if kb == "theory" else engine.sync_primary
        assert not sync().errors
        scope.update(rel_path=NAME)
        supplement(c, scope)
        whole_ocr(c, scope)
        data = proof(c, scope, page=2)
        original = dict(scope, binding=data["binding"])
        sources = ["native", "extra", "ocr"]
        assert all(layer(data, k)["regions"] for k in sources)
        saved = [proof(c, original, "confirm", parts=[part(data, "120", kind=k)], confirmed=True)
                 for k in sources]
        archive = run(c, "create", light=light)
        assert archive["counts"]["scan_evidence"] >= len(saved) + 1
        old = c.headers.pop(HEADER)
        assert restore(c, archive)["switched"]
        if light:
            assert c.post("/api/sync", json=dict(kb=kb)).is_success
        c.headers[HEADER] = old
        reject(c, original, "copy", token=saved[0]["token"])
        c.headers[HEADER] = backup.workspace(load_config(engine.config.config_path))
        assert c.headers[HEADER] != old
        reject(c, original, "copy", token=saved[0]["token"])
        now = proof(c, scope, page=2)
        current = dict(scope, binding=now["binding"])
        assert current != original
        assert {r["token"] for r in now["records"]} == {r["token"] for r in saved}
        for k, row in zip(sources, saved, strict=True):
            assert layer(now, k) == layer(data, k)
            assert proof(c, current, "review", token=row["token"]) == row
            assert proof(c, current, "copy", token=row["token"]) == row


def test_detach_and_remount_same_pdf_expires_local_proof(tmp_path):
    mount = tmp_path / "外部"
    mount.mkdir()
    path = mount / NAME
    pdf(path, "Archive 120")
    original = path.read_bytes()
    with library(tmp_path) as (engine, c, _, _scope):
        scope = dict(kb="primary", project="外部", rel_path=NAME)

        def attach():
            add_mounted_primary_project(engine.config.config_path, "外部", mount)
            assert not engine.sync_primary().errors
            return proof(c, scope, page=1)

        data = attach()
        assert data["read_only"] and not data["records"]
        ref = dict(scope, binding=data["binding"])
        saved = proof(c, ref, "confirm", parts=[part(data, "120")], confirmed=True)
        assert proof(c, ref, "copy", token=saved["token"]) == saved
        removed = c.post("/api/project/delete", json={"project": "外部"})
        assert removed.is_success and removed.json()["is_external_mount"]
        reject(c, ref, "copy", token=saved["token"])
        current = attach()
        assert current["binding"] != data["binding"] and not current["records"]
        reject(c, ref, "confirm", parts=saved["parts"], confirmed=True)
        reject(c, scope, "review", token=saved["token"], binding=current["binding"])
        assert list(mount.iterdir()) == [path] and path.read_bytes() == original


def test_disjoint_layers_do_not_join_and_unicode_occurrences_do_not_duplicate(tmp_path):
    with library(tmp_path) as (engine, c, folder, scope):
        path = folder / NAME
        pdf(path, "native lead", "another layer", "native tail")
        source = ("## [原文页码 p.1]\n\n𠮷村   甲甲甲\n\n"
                  "## [原文页码 p.2]\n\ntext only\n\n"
                  "## [原文页码 p.3]\n\n" + "水"*52)
        path.with_suffix(".ocr.md").write_text(source, encoding="utf8")
        assert not engine.sync_theory().errors
        ref = opened(c, dict(scope, rel_path=NAME))

        def find(query):
            return proof(c, ref, "find", query=query, page=1, last=3)

        for query in ("lead text", "only native", "lead native", "甲水"):
            assert not find(query)["matches"]
        combined, = find("甲text")["matches"]
        assert [(x["page"], x["text"]) for x in combined] == [(1, "甲"), (2, "text")]
        first, second = find("甲 甲")["matches"]
        assert [(p["start"], p["end"]) for p, in (first, second)] == [(5, 7), (6, 8)]
        long = find("水水")
        assert long["more"] is True and len(long["matches"]) == 50
        assert [p["start"] for p, in long["matches"]] == list(range(50))
        assert not find("水水水")["more"]


def test_native_columns_keep_order_and_do_not_create_false_phrase(tmp_path):
    with library(tmp_path) as (engine, c, folder, scope):
        with pymupdf.open() as doc:
            first = doc.new_page(width=400, height=300)
            for x, y, text in [(30, 90, "LeftOne"), (230, 90, "RightOne"),
                               (30, 120, "LeftTwo"), (230, 120, "RightTwo")]:
                first.insert_text((x, y), text)
            doc.new_page(width=400, height=300).insert_text((30, 80), "Next page")
            doc.save(folder / NAME)
        assert not engine.sync_theory().errors
        ref = opened(c, dict(scope, rel_path=NAME))
        native = layer(proof(c, ref, page=1), "native")
        assert native["text"].split() == ["LeftOne", "LeftTwo", "RightOne", "RightTwo"]

        def find(q):
            return proof(c, ref, "find", query=q, page=1, last=2)["matches"]

        assert len(find("LeftOne LeftTwo")) == len(find("RightOne RightTwo")) == 1
        assert not find("LeftOne RightOne")
        assert not find("LeftTwo RightOne")


@pytest.mark.parametrize(("middle", "end"), [
    ("续表 2\n村名 产量\n乙 120", "续表 2"),
    ("表 2\n村名 产量\n乙 120", "表 2"),
    ("[1] 截至六月", "[1] 截至六月"),
    ("注：截至六月", "注：截至六月"),
    ("① 截至六月", "① 截至六月"),
])
def test_table_headers_and_footnotes_remain_separate_from_body(tmp_path, middle, end):
    with library(tmp_path) as (engine, c, folder, scope):
        path = folder / NAME
        pdf(path, "1", "2", "3")
        path.with_suffix(".oxr.md").write_text(
            "## [原文页码 p.1]\n\n表 2\n村名 产量\n甲 120\n\n"
            f"## [原文页码 p.2]\n\n{middle}\n\n## [原文页码 p.3]\n\n下一段", encoding="utf8")
        assert not engine.sync_theory().errors
        ref = opened(c, dict(scope, rel_path=NAME))

        def find(query):
            return proof(c, ref, "find", query=query, page=1, last=3)["matches"]

        assert not find("甲 120" + end)
        assert not find("甲 120 乙 120")
        assert any(p[0]["page"] == 2 for p in find(end))
        if "村名" in middle:
            assert [p[0]["page"] for p in find("村名 产量")] == [1, 2]
            assert len(find("乙120")) == 1
        else:
            assert not find("截至六月下一段")


@pytest.mark.parametrize("action", ["find", "confirm", "copy"])
def test_source_changed_during_lookup_never_verifies_stale_page(tmp_path, monkeypatch, action):
    with library(tmp_path) as (engine, c, folder, scope):
        path = folder / NAME
        pdf(path, "Old volume 120")
        replacement = tmp_path / NAME
        pdf(replacement, "New volume 130")
        assert not engine.sync_theory().errors
        scope.update(rel_path=NAME)
        ref = opened(c, scope)
        pieces, = proof(c, ref, "find", page=1, query="120")["matches"]
        body = {"find": dict(page=1, query="120"), "confirm": dict(parts=pieces, confirmed=True)}
        if action == "copy":
            saved = proof(c, ref, "confirm", parts=pieces, confirmed=True)
            body[action] = dict(token=saved["token"])
        method = "matching" if action == "find" else "_parts"
        lookup = getattr(scan_proof, method)

        def replace_before_return(*args, **kwargs):
            result = lookup(*args, **kwargs)
            replacement.replace(path)
            return result

        monkeypatch.setattr(scan_proof, method, replace_before_return)
        reject(c, ref, action, **body[action])
        assert not replacement.exists()
        if action == "confirm":
            db = engine.studio_store
            with db._lock:
                assert not db._conn.execute("SELECT 1 FROM scan_evidence WHERE kind='quotation'").fetchone()


def test_pending_scan_with_only_native_year_is_not_continuous_text(tmp_path):
    with library(tmp_path) as (engine, c, folder, scope):
        with pymupdf.open() as doc, pymupdf.open(stream=_make_scanned_pdf_bytes(1), filetype="pdf") as scan:
            doc.new_page().insert_text((25, 70), "Before")
            doc.insert_pdf(scan)
            doc[1].insert_text((20, 30), "2025")
            doc.new_page().insert_text((25, 70), "After")
            doc.save(folder / NAME)
        assert not engine.sync_theory().errors
        scope.update(rel_path=NAME)
        row, = accepted(c, "open", **scope)["pages"]
        assert row["page"] == 2 and row["existing"] == "2025" and not row["text"]
        ref = opened(c, scope)
        assert layer(proof(c, ref, page=2), "native")["text"] == "2025"
        for query in ("Before2025After", "BeforeAfter", "Before2025", "2025After"):
            result = proof(c, ref, "find", page=1, last=3, query=query)
            assert not result["matches"] and 2 in result["unread"]


def test_damaged_sidecar_marker_never_attributes_following_text_to_prior_page(tmp_path):
    with library(tmp_path) as (engine, c, folder, scope):
        path = folder / NAME
        pdf(path, "Page one", "Page two", "Page three")
        path.with_suffix(".ocr.md").write_text(
            "## [原文页码 p.1]\n\nAAA\n\n## [原文页码 p. 2]\n\nBBB\n\n## [原文页码 p.3]\n\nCCC",
            encoding="utf8")
        assert not engine.sync_theory().errors
        ref = opened(c, dict(scope, rel_path=NAME))
        first = proof(c, ref, page=1)
        assert all("BBB" not in x["text"] for x in first["layers"])
        assert not proof(c, ref, "find", page=1, query="BBB")["matches"]
        result = proof(c, ref, "find", page=1, last=3, query="BBB")
        assert not result["matches"] and result["unread"]
        assert layer(proof(c, ref, page=3), "ocr")["text"] == "CCC"


def test_running_heads_and_page_numbers_are_locatable_but_not_sentences(tmp_path):
    with library(tmp_path) as (engine, c, folder, scope):
        path = folder / NAME
        pdf(path, "first", "second")
        path.with_suffix(".ocr.md").write_text(
            "## [原文页码 p.1]\n\n县志年报\n本期完成\n第 7 页\n\n"
            "## [原文页码 p.2]\n\n县志年报\n二十项\n第 8 页", encoding="utf8")
        assert not engine.sync_theory().errors
        ref = opened(c, dict(scope, rel_path=NAME))

        def hits(q):
            return proof(c, ref, "find", page=1, last=2, query=q)["matches"]

        assert [p[0]["page"] for p in hits("县志年报")] == [1, 2]
        assert not hits("完成二十项")
        assert not hits("第7页县志年报")


def test_continued_table_does_not_exchange_units_or_exception_notes(tmp_path):
    with library(tmp_path) as (engine, c, folder, scope):
        pdf(folder / NAME, "Harvest 2025\nVillage  Output  Units",
            "VillageB   120 kg\nVillageC   120 t\n[1] VillageC excludes seed")
        assert not engine.sync_theory().errors
        ref = opened(c, dict(scope, rel_path=NAME))
        heading, table = (proof(c, ref, page=n) for n in (1, 2))
        first, second = proof(c, ref, "find", query="120", page=1, last=2)["matches"]
        assert first[0]["start"] < second[0]["start"]
        parts = [part(heading, "Harvest", "表头"), part(heading, "Output", "列名"),
                 part(heading, "2025", "年份"), part(table, "VillageC", "行名"),
                 second[0], part(table, "t", "单位"), part(table, "[1] VillageC excludes seed", "脚注")]
        saved = proof(c, ref, "confirm", confirmed=True, parts=parts)
        assert "VillageB" not in saved["citation"] and "kg" not in saved["citation"]
        assert "VillageC excludes seed" in saved["citation"]
        rows = {p["role"]: p for p in saved["parts"]}
        assert rows["单位"]["text"] == "t" and rows["原文"]["text"] == "120"
        assert rows["行名"]["boxes"] == rows["单位"]["boxes"] == rows["原文"]["boxes"]
        assert rows["脚注"]["boxes"] and rows["脚注"]["boxes"] != rows["原文"]["boxes"]
        assert rows["表头"]["page"] == 1 and rows["原文"]["page"] == 2


@pytest.mark.parametrize("kb", ["primary", "theory"])
def test_removed_and_recreated_subfolder_same_bytes_do_not_revive_old_proof(tmp_path, kb):
    with library(tmp_path, kb) as (engine, c, folder, scope):
        target = folder / "旧档"
        sibling = folder / "旧档二"
        target.mkdir()
        sibling.mkdir()
        path = target / NAME
        pdf(path, "Volume 120")
        (sibling / NAME).write_bytes(path.read_bytes())
        sync = engine.sync_primary if kb == "primary" else engine.sync_theory
        assert not sync().errors
        old = dict(scope, rel_path="旧档/" + NAME)
        keep = dict(scope, rel_path="旧档二/" + NAME)

        def save_at(location):
            ref = opened(c, location)
            parts, = proof(c, ref, "find", query="120", page=1)["matches"]
            return ref, proof(c, ref, "confirm", parts=parts, confirmed=True)

        old_ref, saved = save_at(old)
        _, protected = save_at(keep)
        outside = tmp_path / NAME
        path.replace(outside)
        response = c.post("/api/subkb/delete", json=dict(scope, sub_kb="旧档"))
        assert response.is_success and not target.exists()
        target.mkdir()
        outside.replace(path)
        assert not sync().errors
        fresh = proof(c, old, page=1)
        assert fresh["records"] == [] and fresh["binding"] != old_ref["binding"]
        reject(c, old_ref, "confirm", parts=saved["parts"], confirmed=True)
        reject(c, old, "copy", binding=fresh["binding"], token=saved["token"])
        assert proof(c, opened(c, keep), "copy", token=protected["token"]) == protected
        _, replacement = save_at(old)
        assert replacement["token"] != saved["token"]


@pytest.mark.parametrize("damage", ["quote", "whole", "supplement"])
def test_inspection_refuses_damaged_proof_before_restore(tmp_path, monkeypatch, damage):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    with library(tmp_path, ocr=recognize) as (engine, c, folder, scope):
        mixed(folder / NAME)
        assert not engine.sync_theory().errors
        scope.update(rel_path=NAME)
        if damage == "quote":
            ref = opened(c, scope)
            pieces, = proof(c, ref, "find", query="Harvest", page=1)["matches"]
            proof(c, ref, "confirm", parts=pieces, confirmed=True)
            sql = "UPDATE scan_evidence SET payload=json_remove(payload,'$.parts[0].revision')"
        elif damage == "whole":
            whole_ocr(c, scope)
            sql = "UPDATE scan_evidence SET payload=json_set(payload,'$.regions[0].box[0]',0.99) WHERE item='2'"
        else:
            supplement(c, scope)
            sql = """UPDATE doc_annotations SET page_ocr_json=json_set(
                       page_ocr_json,'$.regions."2".page',1) WHERE page_ocr_json<>''"""
        before = engine.config.config_path.read_bytes()
        db = engine.studio_store
        with db._lock, db._conn:
            assert db._conn.execute(sql).rowcount == 1
        # create() rehearses the restoration before publishing the archive.
        rejected = run(c, "create", expected=400)
        assert rejected["user_message"] and "ticket" not in rejected
        assert not list(tmp_path.rglob("*.zip")) and engine.config.config_path.read_bytes() == before


def test_repeated_ocr_same_text_without_coordinates_does_not_reuse_prior_map(tmp_path):
    with_coordinates = True

    def read_again(images):
        return recognize(images) if with_coordinates else [SCAN for _ in images]

    with library(tmp_path, ocr=read_again) as (engine, c, folder, scope):
        mixed(folder / NAME)
        assert not engine.sync_theory().errors
        scope.update(rel_path=NAME)
        whole_ocr(c, scope)
        original = proof(c, scope, page=2)
        ref = dict(scope, binding=original["binding"])
        parts = [part(original, "120", kind="ocr")]
        saved = proof(c, ref, "confirm", parts=parts, confirmed=True)
        assert saved["parts"][0]["boxes"]
        with_coordinates = False
        whole_ocr(c, scope)
        next_page = proof(c, scope, page=2)
        updated = layer(next_page, "ocr")
        assert updated["text"] == SCAN and updated["regions"] == []
        assert updated["precision"] == "page" and next_page["records"][0]["stale"]
        current = dict(scope, binding=next_page["binding"])
        reject(c, current, "copy", token=saved["token"])
        reject(c, current, "confirm", parts=parts, confirmed=True)


def test_batch_draft_regions_are_not_proof_before_page_save(tmp_path):
    with library(tmp_path, ocr=recognize) as (engine, c, folder, scope):
        mixed(folder / NAME)
        assert not engine.sync_theory().errors
        task = settle(c, submit(c, scope, [NAME]))
        assert task["meta"]["draft_pages"] == 1
        scope.update(rel_path=NAME)
        review = accepted(c, "open", **scope)
        row, = review["pages"]
        assert row["draft"] == SCAN and row["regions"]
        ref = opened(c, scope, page=2)
        assert not proof(c, ref, "find", page=2, query="VillageC")["matches"]
        accepted(c, "save", token=review["token"], confirmed=True, pages=[2], texts={"2": SCAN})
        data = proof(c, scope, page=2)
        assert layer(data, "extra")["regions"] == row["regions"] and data["records"] == []
        hit, = proof(c, opened(c, scope), "find", page=2, query="VillageC")["matches"]
        assert hit[0]["kind"] == "extra" and hit[0]["start"] == SCAN.index("VillageC")


@pytest.mark.parametrize(("pages", "positive", "negative"), [
    (["村名 产量\n甲村 120", "村名 产量\n乙村 120"],
     {"村名产量": [1, 2], "甲村120": [1], "乙村120": [2]}, "甲村120村名产量"),
    (["首段正文\n(1) 初步统计", "后续正文", "注1：数据不完整"],
     {"初步统计": [1], "后续正文": [2], "数据不完整": [3]}, "初步统计后续正文"),
    (["首段正文\n(1) 初步统计", "后续正文", "注1：数据不完整"],
     {"(1) 初步统计": [1], "后续正文": [2], "注1：数据不完整": [3]}, "后续正文注1：数据不完整"),
], ids=["repeated-header", "trailing-note", "leading-note"])
def test_repeated_header_and_numbered_notes_are_searchable_only_in_place(tmp_path, pages, positive, negative):
    with library(tmp_path) as (engine, c, folder, scope):
        path = folder / NAME
        pdf(path, *(["printed"] * len(pages)))
        sidecar = "\n\n".join(f"## [原文页码 p.{n}]\n\n{s}" for n, s in enumerate(pages, 1))
        path.with_suffix(".ocr.md").write_text(sidecar, encoding="utf8")
        assert not engine.sync_theory().errors
        ref = opened(c, dict(scope, rel_path=NAME))

        def hits(query):
            return proof(c, ref, "find", page=1, last=len(pages), query=query)["matches"]

        for query, expected in positive.items():
            assert [p["page"] for p, in hits(query)] == expected
        assert not hits(negative)


def test_late_geometry_cannot_resurrect_a_moved_project(tmp_path, monkeypatch):
    from paper_rag import scan_proof

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    with library(tmp_path, "primary", ocr=recognize) as (engine, client, folder, scope):
        path = folder / NAME
        mixed(path)
        assert not engine.sync_primary().errors
        original = scan_proof.store_ocr
        called = []

        def after_rename(*args, **kwargs):
            reply = client.post("/api/project/rename", json=dict(old_project=scope["project"], new_project="New"))
            assert reply.is_success, reply.text[:200]
            called.append(True)
            original(*args, **kwargs)

        monkeypatch.setattr(scan_proof, "store_ocr", after_rename)
        client.post("/api/file/local-ocr", json=dict(scope, rel_path=NAME, dpi=72))
        assert called
        assert not engine.studio_store._conn.execute(
            "SELECT 1 FROM scan_evidence WHERE project=?", (scope["project"],)
        ).fetchone()
        assert not engine.sync_primary(force_reindex=True).errors
        assert run(client, "create")["name"]


def test_offline_project_keeps_its_own_receipts_without_breaking_backups(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    with library(tmp_path, "primary", ocr=recognize) as (engine, client, folder, scope):
        pdf(folder / NAME, "Original 310")
        assert not engine.sync_primary().errors
        old = dict(scope, rel_path=NAME)
        data = proof(client, old, page=1)
        saved = proof(client, old, "confirm", binding=data["binding"],
                      parts=[part(data, "310")], confirmed=True)
        folder.rename(folder.with_name("Offline"))
        assert not engine.sync_primary(force_reindex=True).errors
        archive = run(client, "create")
        assert archive["counts"]["scan_quotes"] == 1
        fresh = dict(old, project="Offline")
        assert not proof(client, fresh, page=1)["records"]
        reject(client, opened(client, fresh), "copy", token=saved["token"])
