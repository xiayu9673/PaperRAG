"""Synthetic mixed PDFs and mock OCR only. Verify atomic page decisions and actual search."""
import pymupdf
import pytest
from starlette.testclient import TestClient

from paper_rag import backup
from paper_rag.config import add_mounted_primary_project
from paper_rag.web_server import create_app
from tests.test_p2_web import _make_scanned_pdf_bytes
from tests.test_review_pipeline import make_engine, _write_test_config

API = "/api/file/page-ocr"
NAME = "田野手册.pdf"
NATIVE = "Fieldwork original passage"
OCR = "页内村名青何村"
FINAL = "页内村名青河村"


def mixed(path):
    with pymupdf.open() as pdf, pymupdf.open(stream=_make_scanned_pdf_bytes(3), filetype="pdf") as scans:
        pdf.new_page().insert_text((25, 75), (NATIVE + " ") * 3)
        pdf.insert_pdf(scans)
        pdf[1].insert_text((12, 40), "2025")
        pdf.new_page().insert_text((45, 71), "Last page of original text.")
        pdf.save(path)


def request(client, action, **kw):
    return client.post(API, json=dict(action=action, **kw))


def accepted(client, action, **kw):
    res = request(client, action, **kw)
    assert res.is_success, res.text[:300]
    return res.json()


@pytest.fixture(params=["theory", "primary"])
def book(tmp_path, request):
    kb = request.param
    cfg = _write_test_config(tmp_path)
    engine = make_engine(cfg)
    folder = engine.config.theory_dir if kb == "theory" else engine.config.primary_dir / "项目"
    folder.mkdir(exist_ok=True)
    path = folder / NAME
    mixed(path)
    scope = dict(kb=kb, project="" if kb == "theory" else "项目", rel_path=NAME)
    sync = engine.sync_theory if kb == "theory" else engine.sync_primary
    assert not sync().errors
    calls = []
    def recognize(paths):
        calls.extend(p.name for p in paths)
        assert len(paths) == 1 and paths[0].read_bytes().startswith(b"\x89PNG")
        return ["2025\n" + OCR]
    try:
        with TestClient(create_app(engine=engine, local_ocr_override=recognize),
                        headers={"X-PaperRAG-Library": backup.workspace(engine.config)}) as client:
            yield client, scope, engine, path, sync, calls
    finally:
        engine.close()


def test_confirm_merge_exact_page_and_undo_skip(book):
    c, scope, engine, path, sync, calls = book
    data = path.read_bytes()
    store = engine.get_store(scope["kb"])
    def lookup(phrase):
        return c.post("/api/search", json=dict(kb=scope["kb"], project=scope["project"],
                                                mode="keyword", query=phrase, exact_phrase=phrase,
                                                rerank=False)).json()["hits"]
    original = lookup("Fieldwork")[0]
    prior = c.get("/api/files", params=scope).json()["files"][0]["summary_revision"]
    def initial_rows():
        return [tuple(r) for r in store._conn.execute("select * from chunks order by chunk_id")]
    before = initial_rows()
    opened = accepted(c, "open", **scope)
    assert [r["page"] for r in opened["pages"]] == [2, 3, 4]
    ticket = opened["token"]
    assert request(c, "image", token=ticket, page=1).status_code == 400
    assert request(c, "image", token=ticket, page=2).content.startswith(b"\x89PNG")
    assert not calls
    assert not request(c, "ocr", token=ticket, page=1).is_success
    result = accepted(c, "ocr", token=ticket, page=2)
    assert len(calls) == 1 and result["text"] == "2025\n" + OCR
    assert not lookup(OCR)
    save = dict(token=ticket, pages=[2], texts={"2": FINAL})
    assert not request(c, "save", **save).is_success
    assert not request(c, "save", token=ticket, pages=[3], texts={"3": FINAL}, confirmed=True).is_success
    assert accepted(c, "save", confirmed=True, **save)["remaining"] == 2
    assert prior != c.get("/api/files", params=scope).json()["files"][0]["summary_revision"]
    assert not request(c, "save", confirmed=True, **save).is_success
    assert initial_rows()[:len(before)] == before
    assert path.read_bytes() == data and not path.with_suffix(".ocr.md").exists()
    assert not lookup(OCR)
    hit, = lookup(FINAL)
    assert hit["doc_id"] == original["doc_id"] and hit["relative_path"] == NAME
    assert hit["section"] == "按页补扫"
    focus = c.get("/api/file/preview", params=dict(scope, doc_id=hit["doc_id"], chunk_id=hit["chunk_id"],
                                                   chunk_index=hit["chunk_index"])).json()["focus"]
    assert focus["page"] == 2 and FINAL in focus["text"] and "Last page" not in focus["before"]
    assert lookup("Fieldwork")[0]["chunk_id"] == original["chunk_id"]
    semantic = c.post("/api/search", json=dict(kb=scope["kb"], project=scope["project"],
                                               mode="semantic", query=FINAL, rerank=False)).json()
    assert any(FINAL in h["content"] for h in semantic["hits"])
    def change(action, pages):
        token = accepted(c, "open", **scope)["token"]
        return accepted(c, action, token=token, pages=pages, confirmed=True)
    assert change("ignore", [3, 4])["remaining"] == 0
    assert not c.get("/api/file/preview", params=scope).json()["warnings"]
    assert not c.get("/api/files", params=scope).json()["files"][0]["has_warning"]
    assert change("restore", [4])["remaining"] == 1
    assert len(calls) == 1
    for force in (False, True):
        assert not sync(force_reindex=force).errors
        assert len(lookup(FINAL)) == 1 and len(lookup("Fieldwork")) == 1
        info = c.get("/api/file/preview", params=scope).json()
        assert info["page_ocr"] == {"done": 1, "ignored": 1, "total": 3}
        assert "其中 1 页" in info["warnings"][0]
        files = c.get("/api/files", params=scope).json()["files"]
        assert len(files) == 1 and files[0]["has_warning"]


def test_move_and_replace_same_name(book):
    c, scope, engine, path, sync, calls = book
    ticket = accepted(c, "open", **scope)["token"]
    accepted(c, "ocr", token=ticket, page=3)
    accepted(c, "save", token=ticket, pages=[3], texts={"3": FINAL}, confirmed=True)
    moved = c.post("/api/file/move", json=dict(scope, target_sub_kb="子库"))
    assert moved.is_success, moved.text[:200]
    scope["rel_path"] = moved.json()["new_rel_path"]
    assert not sync().errors
    now = accepted(c, "open", **scope)
    assert now["pages"][1]["text"] == FINAL
    replacement = path.parent / scope["rel_path"]
    with pymupdf.open(replacement) as doc:
        doc[0].insert_text((20, 120), "replacement")
        doc.saveIncr()
    assert not sync().errors
    assert not any(r["text"] for r in accepted(c, "open", **scope)["pages"])
    assert not c.post("/api/search", json=dict(kb=scope["kb"], project=scope["project"],
                      mode="keyword", query=FINAL, exact_phrase=FINAL, rerank=False)).json()["hits"]


def test_existing_whole_ocr_never_overwritten_or_silently_reused(book):
    c, scope, engine, path, sync, calls = book
    side = path.with_suffix(".ocr.md")
    source = "## [原文页码 p.2]\n\n试验对照（2025）\n\n## [原文页码 p.3]\n\n下一页的文字。"
    side.write_text(source, encoding="utf8")
    assert not sync().errors
    opened = accepted(c, "open", **scope)
    assert opened["whole"] and opened["pages"][0]["prior"] == "试验对照（2025）"
    ticket = opened["token"]
    draft = accepted(c, "ocr", token=ticket, page=2)
    assert draft["text"] == "2025\n" + OCR
    # The reviewer keeps just the missing line. Neither native nor prior text is auto-appended.
    saved = accepted(c, "save", token=ticket, pages=[2], confirmed=True, texts={"2": FINAL})
    assert saved["saved"] == {"2": FINAL}
    reopened = accepted(c, "open", **scope)["pages"][0]
    assert reopened["text"] == FINAL and reopened["prior"] == "试验对照（2025）"
    assert side.read_text("utf8") == source
    assert len(c.get("/api/files", params=scope).json()["files"]) == 1
    side.write_text(source + "\n编辑后。", encoding="utf8")
    assert request(c, "ocr", page=3, token=ticket).status_code == 409
    assert len(calls)==1


def test_failed_storage_does_not_leave_orphaned_chunks(book, monkeypatch):
    c, scope, engine, path, sync, calls = book
    ticket = accepted(c, "open", **scope)["token"]
    accepted(c, "ocr", token=ticket, page=3)
    store = engine.get_store(scope["kb"])
    before = store.indexed_source(str(path.resolve()))
    def fail(*args, **kwargs):
        raise OSError("test failure")
    with monkeypatch.context() as m:
        m.setattr("paper_rag.store.tokenize_for_fts", fail)
        assert not request(c, "save", token=ticket, pages=[3], texts={"3": FINAL}, confirmed=True).is_success
    assert store.indexed_source(str(path.resolve())) == before
    assert not engine.studio_store.page_ocr_record(scope["kb"],scope["project"],NAME)
    assert accepted(c, "save", token=ticket, pages=[3], texts={"3": FINAL}, confirmed=True)["indexed"] == 1
    assert len(calls) == 1


@pytest.mark.parametrize("light", [False, True])
def test_backup_and_restore_page_ocr(book, light, tmp_path, monkeypatch):
    from pathlib import Path
    from tests.test_backup import run, restore
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    c, scope, engine, path, sync, calls = book
    token = accepted(c, "open", **scope)["token"]
    accepted(c, "ocr", token=token, page=3)
    accepted(c, "save", token=token, pages=[3], texts={"3": FINAL}, confirmed=True)
    accepted(c, "ignore", token=token, pages=[2, 4], confirmed=True)
    archive = run(c, "create", light=light)
    old = c.headers.pop("X-PaperRAG-Library")
    assert restore(c, archive)["switched"]
    if light:
        assert c.post("/api/sync", json=dict(kb=scope["kb"])).is_success
    from paper_rag.config import load_config
    c.headers["X-PaperRAG-Library"] = backup.workspace(load_config(engine.config.config_path))
    assert c.headers["X-PaperRAG-Library"] != old
    assert not request(c, "image", token=token, page=2).is_success
    now = accepted(c, "open", **scope)
    assert now["pages"][1]["text"] == FINAL
    assert [row["ignored"] for row in now["pages"]] == [True, False, True]
    result = c.post("/api/search", json=dict(kb=scope["kb"], project=scope["project"],
                    mode="keyword", query=FINAL, exact_phrase=FINAL, rerank=False)).json()
    assert len(result["hits"]) == 1
    assert len(calls)==1


def test_page_change_stale_and_failure_rollback(book, monkeypatch):
    c, scope, engine, path, sync, calls = book
    first = accepted(c, "open", **scope)["token"]
    old = accepted(c, "open", **scope)["token"]
    accepted(c, "ignore", token=first, pages=[3], confirmed=True)
    assert not request(c, "ignore", token=old, pages=[2], confirmed=True).is_success
    ticket = accepted(c, "open", **scope)["token"]
    accepted(c, "ocr", token=ticket, page=2)
    with monkeypatch.context() as m:
        def fail(*args, **kwargs):
            raise RuntimeError("synthetic-secret")
        m.setattr(engine.embedder, "embed_documents", fail)
        failed = request(c, "save", token=ticket, pages=[2], texts={"2": FINAL}, confirmed=True)
        assert not failed.is_success and "synthetic-secret" not in failed.text
    assert accepted(c, "open", **scope)["pages"][0]["text"] == ""
    path.write_bytes(_make_scanned_pdf_bytes(2))
    for action, fields in [("image", dict(page=2)), ("ocr", dict(page=2)),
                           ("save", dict(pages=[2], texts={"2": FINAL}, confirmed=True))]:
        assert request(c, action, token=ticket, **fields).status_code == 409
    assert len(calls) == 1
    assert not request(c, "open", **scope).is_success


def test_readonly_and_wrong_library(tmp_path):
    cfg = _write_test_config(tmp_path)
    mount = tmp_path/"挂载"
    mount.mkdir()
    mixed(mount/NAME)
    add_mounted_primary_project(cfg, "外部", mount)
    engine = make_engine(cfg)
    try:
        engine.sync_primary()
        with TestClient(create_app(engine=engine, local_ocr_override=lambda _: ["不可发送"])) as client:
            fields = dict(kb="primary", project="外部", rel_path=NAME)
            assert request(client,"open", **fields).status_code == 409
            client.headers["X-PaperRAG-Library"] = backup.workspace(engine.config)
            opened = accepted(client,"open", **fields)
            assert opened["read_only"]
            for action in ("ocr","save","ignore","restore"):
                assert request(client, action, token=opened["token"], page=2, pages=[2], confirmed=True).status_code == 403
            assert list(mount.iterdir()) == [mount/NAME]
    finally:
        engine.close()
