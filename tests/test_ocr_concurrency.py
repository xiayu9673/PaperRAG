"""No external services, real PDF page selection and real SQLite commits."""
import hashlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import numpy as np
import pymupdf
import pytest
from starlette.testclient import TestClient

from paper_rag import backup
from paper_rag.embedder import LocalEmbedder
from paper_rag.web_server import create_app
from tests.test_page_ocr import accepted, request, make_engine, _make_scanned_pdf_bytes, _write_test_config

DRAFT = "Synthetic local page draft TESTDRAFT672. Check against the facsimile."
FINAL = "Verified synthetic page TESTFINAL672 with corrected heading."


def book(path, pages, scans):
    with pymupdf.open() as pdf, pymupdf.open(stream=_make_scanned_pdf_bytes(1), filetype="pdf") as image:
        for n in range(1, pages + 1):
            if n in scans:
                pdf.insert_pdf(image)
            else:
                pdf.new_page().insert_text((20, 72), f"Ordinary native page {n}. Preserve these lines in full.")
        pdf.save(path)


@contextmanager
def library(tmp, kb="theory", ocr=None, cloud=None):
    cfg = _write_test_config(tmp)
    with cfg.open("a") as out:
        out.write("\n[parsing]\nauto_local_ocr_enabled=false\n")
    engine = make_engine(cfg)
    project = "" if kb == "theory" else "Synthetic"
    root = engine.config.theory_dir if not project else engine.config.primary_dir / project
    root.mkdir(exist_ok=True)
    app = create_app(engine=engine, local_ocr_override=ocr or (lambda paths: [DRAFT]*len(paths)),
                     oxr_transport_override=cloud)
    try:
        with TestClient(app, headers={"X-PaperRAG-Library": backup.workspace(engine.config)}) as client:
            yield engine, client, root, dict(kb=kb, project=project)
    finally:
        engine.close()


def settle(client, job):
    for _ in range(240):
        for t in client.get("/api/tasks").json()["recent"]:
            if t["task_id"] == job:
                return t
        time.sleep(.05)
    pytest.fail("OCR task did not terminate")


def submit(c, selection, paths, **kwargs):
    resp = c.post("/api/ocr/batch", json=dict(selection, paths=paths, **kwargs))
    assert resp.is_success, resp.text
    return resp.json()["task_id"]


def page(c, scope, path):
    return accepted(c, "open", rel_path=path.name, **scope)


def save(c, ticket, n=1):
    return request(c, "save", token=ticket, pages=[n], texts={str(n): FINAL}, confirmed=True)


def hits(e, kb, query):
    store = e.get_store(kb)
    return [tuple(r) for r in store._conn.execute(
        "SELECT page_start, page_end, section, length(embedding) > 0 FROM chunks "
        "WHERE chunk_id IN (SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ?)", (query,))]


@pytest.mark.parametrize("kb", ["theory", "primary"])
@pytest.mark.parametrize("timing", ["before_save", "during_save"])
def test_unchanged_pdf_reindex_preserves_page_once(tmp_path, kb, timing):
    with library(tmp_path, kb) as (e, c, folder, scope):
        pdf = folder / "B.pdf"
        book(pdf, 61, {1})
        sync = e.sync_theory if kb == "theory" else e.sync_primary
        assert not sync().errors
        prev = e.get_store(kb).indexed_source(str(pdf))
        ticket = page(c, scope, pdf)["token"]
        accepted(c, "ocr", token=ticket, page=1)
        waiting, release = threading.Event(), threading.Event()

        def on_event(evt):
            if evt["substage"] == "writing_db":
                waiting.set()
                assert release.wait(10)

        if timing == "before_save":
            assert not sync(force_reindex=True).errors
            now = e.get_store(kb).indexed_source(str(pdf))
            assert now["indexed_at"] != prev["indexed_at"] and now["file_hash"] == prev["file_hash"]
            assert save(c, ticket).is_success
        else:
            with ThreadPoolExecutor(2) as pool:
                f = pool.submit(sync, force_reindex=True, event_cb=on_event)
                try:
                    assert waiting.wait(8)
                    # Commit after restore() but before upsert, while the library lock is held.
                    response = pool.submit(save, c, ticket).result(timeout=4)
                    assert response.is_success, response.text
                    assert hits(e, kb, "TESTFINAL672") == [(1, 1, "按页补扫", 1)]
                finally:
                    release.set()
                assert not f.result(timeout=8).errors
        assert not save(c, ticket).is_success
        assert hits(e, kb, "TESTFINAL672") == [(1, 1, "按页补扫", 1)]
        assert not e.get_store(kb).incomplete_documents()


def test_six_books_only_send_scans_and_preserve_drafts(tmp_path):
    calls = []

    def ocr(paths):
        calls.append([p.name for p in paths])
        return [DRAFT]*len(paths)

    with library(tmp_path, ocr=ocr) as (e, c, folder, scope):
        books = [folder / f"{i}.pdf" for i in range(6)]
        for i, f in enumerate(books):
            book(f, 304 if not i else 10, {i+1})
        source = hashlib.sha256(books[0].read_bytes()).digest()
        assert not e.sync_theory().errors
        listing = lambda: c.get("/api/files", params=scope).json()["files"]
        docs = listing()
        assert len(docs) == 6 and all(d["ocr_pending_pages"] == 1 for d in docs)
        task = settle(c, submit(c, scope, [p.name for p in books],
                                revisions={d["relative_path"]: d["summary_revision"] for d in docs}))
        assert task["meta"]["drafted"] == task["meta"]["draft_pages"] == 6
        assert calls == [[f"page_{i:04d}.png"] for i in range(1, 7)]
        assert all(d["ocr_pending_pages"] == 0 and d["ocr_draft_pages"] == 1 for d in listing())
        assert not list(folder.glob("*.ocr.md"))
        assert not hits(e, "theory", "TESTDRAFT672")
        assert not e.sync_theory(force_reindex=True).errors
        assert settle(c, submit(c, scope, [books[0].name]))["meta"]["skipped"] == 1
        assert len(calls) == 6
        opened = page(c, scope, books[0])
        assert opened["total"] == 304 and opened["pages"][0]["draft"] == DRAFT
        assert save(c, opened["token"]).is_success
        assert hits(e, "theory", "TESTFINAL672") == [(1, 1, "按页补扫", 1)]
        assert not hits(e, "theory", "TESTDRAFT672")
        assert hashlib.sha256(books[0].read_bytes()).digest() == source


def test_primary_skip_decided_pages_and_never_cross_projects(tmp_path):
    calls = []

    def ocr(paths):
        calls.append([p.name for p in paths])
        return [DRAFT]*len(paths)

    with library(tmp_path, "primary", ocr) as (e, c, folder, scope):
        pdf = folder / "Mixed.pdf"
        book(pdf, 9, {1, 3, 6, 8})
        other = folder.parent / "Other"
        other.mkdir()
        (other / pdf.name).write_bytes(pdf.read_bytes())
        assert not e.sync_primary().errors
        t = page(c, scope, pdf)["token"]
        accepted(c, "ocr", token=t, page=1)
        assert save(c, t).is_success
        accepted(c, "ignore", token=t, pages=[3], confirmed=True)
        task = settle(c, submit(c, scope, [pdf.name], batch_pages=1))
        assert task["meta"]["draft_pages"] == 2
        assert calls[1:] == [["page_0006.png"], ["page_0008.png"]]
        assert not e.studio_store.page_ocr_record("primary", "Other", pdf.name)
        opened = page(c, scope, pdf)
        assert opened["pages"][0]["text"] == FINAL and opened["pages"][1]["ignored"]
        assert save(c, opened["token"], 6).is_success
        assert page(c, scope, pdf)["pages"][-1]["draft"] == DRAFT


def test_batch_explicit_whole_and_failed_index(tmp_path, monkeypatch):
    calls = []

    def ocr(paths):
        calls.append(len(paths))
        return [DRAFT]*len(paths)

    with library(tmp_path, ocr=ocr) as (e, c, folder, scope):
        pdf = folder / "Mixed.pdf"
        book(pdf, 4, {1})
        assert not e.sync_theory().errors
        assert c.post("/api/ocr/batch", json=dict(scope, paths=[pdf.name], scope="auto-typo")).status_code == 400
        monkeypatch.setattr(e, "sync_theory", lambda **kw: 1/0)
        task = settle(c, submit(c, scope, [pdf.name], scope="whole"))
        assert calls == [4] and pdf.with_suffix(".ocr.md").exists()
        assert task["meta"]["failed"] == 1 and "无需重新识别" in task["meta"]["failures"][0]["reason"]


def test_batch_sync_progress_and_stop(tmp_path, monkeypatch):
    gate, started = threading.Event(), threading.Event()
    with library(tmp_path) as (e, c, folder, scope):
        for p in ["A.pdf", "B.pdf"]:
            book(folder/p, 1, {1})
        assert not e.sync_theory().errors
        real = e.sync_theory

        def sync(*, event_cb, **options):
            def report(evt):
                event_cb(evt)
                if evt["substage"] == "writing_db":
                    started.set()
                    assert gate.wait(10)
            return real(event_cb=report, **options)

        monkeypatch.setattr(e, "sync_theory", sync)
        task = submit(c, scope, ["A.pdf", "B.pdf"])
        try:
            assert started.wait(8)
            active, = c.get("/api/tasks").json()["active"]
            assert active["stage"] == "sync" and active["percent"] is None and not active["eta_ms"]
            assert "写入索引" in active["stage_label"] and "1/1" in active["stage_label"]
            assert c.post(f"/api/ocr/batch/{task}/cancel").json()["stopping"]
        finally:
            gate.set()
        meta = settle(c, task)["meta"]
        assert meta["succeeded"] == meta["cancelled"] == 1
        assert not (folder / "B.ocr.md").exists()


def test_model_yields_to_interactive_page_without_reordering_vectors():
    model = LocalEmbedder(idle_unload_seconds=0)
    started, release, queued = threading.Event(), threading.Event(), threading.Event()
    order = []

    def embed(texts, progress_cb=None):
        with model._lock:
            order.append(texts[0])
            if len(order) == 1:
                started.set()
                assert release.wait(8)
            if progress_cb:
                progress_cb(dict(event="embedding", done=len(texts), total=len(texts)))
            return np.array([[int(t)] for t in texts])

    model.embed_documents = embed
    events = []
    with ThreadPoolExecutor(2) as pool:
        background = pool.submit(model.embed_index, list(map(str, range(21))), events.append)
        try:
            assert started.wait(4)
            page_task = pool.submit(model.embed_page_edits, ["99"],
                                    lambda stage, _: queued.set() if stage == "queued" else None)
            assert queued.wait(4)
        finally:
            release.set()
        assert page_task.result(timeout=4).item() == 99
        assert background.result(timeout=4).ravel().tolist() == list(range(21))
    assert order == ["0", "99", "8", "16"]
    assert [e["done"] for e in events] == [8, 16, 21]


@pytest.mark.parametrize("kb", ["theory", "primary"])
def test_batch_indexes_just_target_without_claiming_migration(tmp_path, kb, monkeypatch):
    with library(tmp_path, kb) as (e, c, folder, scope):
        source, other = folder / "A.pdf", folder / "Unrelated.pdf"
        book(source, 2, {1, 2})
        book(other, 61, {2})
        sync = e.sync_theory if kb == "theory" else e.sync_primary
        assert not sync().errors
        store = e.get_store(kb)
        key = "physical_page_overlap" + ("" if kb == "theory" else ":Synthetic")
        store.set_meta(key, "old")
        before = store.indexed_source(str(other))
        seen, original = [], e._parse_checked

        def observe(path, *args, **kwargs):
            seen.append(path.name)
            return original(path, *args, **kwargs)

        monkeypatch.setattr(e, "_parse_checked", observe)
        job = settle(c, submit(c, scope, [source.name]))
        assert job["meta"]["succeeded"] == 1
        assert seen == ["A.ocr.md"]
        assert store.indexed_source(str(other)) == before
        assert store.get_meta(key) == "old"
        assert not sync().errors and store.get_meta(key) == "2"
        assert other.name in seen


@pytest.mark.parametrize("change", ["moved", "replaced", "ignored", "companion"])
def test_mixed_batch_rejects_stale_drafts(tmp_path, change):
    started, release = threading.Event(), threading.Event()

    def ocr(paths):
        started.set()
        assert release.wait(10)
        return [DRAFT]*len(paths)

    with library(tmp_path, ocr=ocr) as (e, c, folder, scope):
        pdf = folder / "Mixed.pdf"
        book(pdf, 4, {1})
        assert not e.sync_theory().errors
        job = submit(c, scope, [pdf.name])
        try:
            assert started.wait(5)
            if change in ("moved", "replaced"):
                pdf.rename(tmp_path / "original.pdf")
                if change == "replaced":
                    book(pdf, 4, {2})
            elif change == "companion":
                pdf.with_suffix(".ocr.md").write_text("New edition", encoding="utf-8")
            else:
                t = page(c, scope, pdf)["token"]
                accepted(c, "ignore", token=t, pages=[1], confirmed=True)
        finally:
            release.set()
        done = settle(c, job)
        assert done["meta"]["failed"] == 1
        raw = e.studio_store.page_ocr_record("theory", "", pdf.name)
        assert DRAFT not in raw and not hits(e, "theory", "TESTDRAFT672")
        if change == "ignored":
            assert page(c, scope, pdf)["pages"][0]["ignored"]


def test_notification_distinguishes_stopping_and_cancelled(tmp_path):
    from tests.test_opt_frontend import _make_dom_setup_js, _run_js
    result = _run_js("""
      const job = {kind:"local_ocr_batch",elapsed_ms:3773000,percent:15,total:6,current:0,
                   eta_ms:21381000,stage_label:"正在停止，等待当前文档完成"};
      __out({
        stopping:renderTaskProgressHtml({...job,status:"running",meta:{stopping:true}}),
        cancelled:renderTaskProgressHtml({...job,status:"stopped",stage_label:"已取消排队",
          meta:{cancelled_from_queue:true},percent:null}),
        stopped:renderTaskProgressHtml({...job,status:"stopped",stage_label:"已停止批量离线 OCR"}),
      });
    """, tmp_path, setup_js=_make_dom_setup_js())
    assert "正在停止" in result["stopping"]
    assert "预计剩余" not in result["stopping"] and "15%" not in result["stopping"]
    for key in ("stopped", "cancelled"):
        assert all(word not in result[key] for word in ("进行中", "已完成", "task-progress-track", "预计剩余"))
    assert "已取消排队" in result["cancelled"] and "已停止" in result["stopped"]


def test_pending_running_and_draft_banner(tmp_path):
    from tests.test_opt_frontend import _make_dom_setup_js, _run_js
    result = _run_js("""
      const items=[1,2,3,4,5].map(id=>({doc_id:id,kb:"theory",project:"",ocr_pending_pages:1,ocr_draft_pages:0}));
      const summary={pending_sync_count:0,warning_count:5,ocr_items:items};
      state.overview={summary,theory:{warning_count:5},primary:{projects:[]},embedding:{model_name:"test"}};
      const meta={doc_ids:[1,2,3,4,5],kb:"theory",project:""};
      state.tasks.active=[{kind:"local_ocr_batch",current:0,stage:"ocr",status:"running",meta}];
      renderSyncBanner();
      const running=$("pending-banner-text").textContent, mode=$("btn-banner-sync").dataset.mode;
      const other=ocrReservations()({kb:"primary",project:"Elsewhere",doc_id:1});
      meta.stopping=true;
      const stopping=ocrNotice(summary);
      state.tasks.active=[];
      [1,1,1,4,1].forEach((n,i)=>{items[i].ocr_draft_pages=n;items[i].ocr_pending_pages=[0,0,0,8,16][i];});
      renderSyncBanner();
      const review=$("pending-banner-text").textContent, label=$("btn-banner-sync").textContent;
      summary.warning_count=6;
      const mixed=ocrNotice(summary);
      __out({running,mode,other:!!other,stopping,review,label,mixed});
    """, tmp_path, setup_js=_make_dom_setup_js())
    assert "处理中 1 份" in result["running"] and "已排队 4 份" in result["running"]
    assert result["mode"] == "ocr" and not result["other"]
    assert "另有 4 份" in result["stopping"]["text"] and "排队" not in result["stopping"]["text"]
    assert "8 页补扫草稿" in result["review"] and "24 页暂无补扫文字" in result["review"]
    assert result["label"] == "查看待核对资料" and "另有 1 份" in result["mixed"]["text"]


def test_banner_scope_propagates_without_material_or_mcp_payload(tmp_path):
    started, release = threading.Event(), threading.Event()
    def ocr(paths):
        started.set()
        assert release.wait(10)
        return [DRAFT]*len(paths)
    with library(tmp_path, ocr=ocr) as (e, c, folder, scope):
        a, b = folder / "SecretTestA.pdf", folder / "SecretTestB.pdf"
        for f in (a, b):
            book(f, 4, {1})
        assert not e.sync_theory().errors
        ids = [e.theory_store.indexed_source(str(f))["doc_id"] for f in (a,b)]
        task = submit(c,scope,[a.name,b.name])
        try:
            assert started.wait(5)
            current, = c.get("/api/tasks").json()["active"]
            assert current["meta"]["doc_ids"] == ids
            data = c.get("/api/overview").json()["summary"]["ocr_items"]
            assert ids == [r["doc_id"] for r in data] and "SecretTest" not in str(data)
            assert "ocr_items" not in e.get_studio_overview()["summary"]
        finally:
            release.set()
        assert settle(c, task)["meta"]["drafted"] == 2
        data = c.get("/api/overview").json()["summary"]["ocr_items"]
        assert all(r["ocr_draft_pages"] == 1 and r["ocr_pending_pages"] == 0 for r in data)
        assert DRAFT not in str(data)


def test_cloud_fallback_requires_specific_permission_and_never_shares_drafts(tmp_path):
    sent = []
    def cloud(**kw):
        sent.append(kw["filename"])
        with pymupdf.open(stream=kw["pdf_bytes"], filetype="pdf") as part:
            assert len(part) == 1 and not part[0].get_text() and part[0].get_images()
            assert not list(part[0].annots())
            assert not part.metadata["title"]
        md = "Cloud draft QAWORD978" if len(sent) == 1 else ""
        return {"code": 0, "data": {"result": {"outputs": {"markdown": md}}}}

    def local(paths):
        return [DRAFT if p.stem == "page_0001" else "" for p in paths]

    with library(tmp_path, ocr=local, cloud=cloud) as (e, c, folder, scope):
        f = folder / "PrivateName.pdf"
        book(f, 6, {1, 3, 5})
        assert not e.sync_theory().errors
        def batch(**options):
            doc, = c.get("/api/files", params=scope).json()["files"]
            return c.post("/api/ocr/batch", json=dict(scope, paths=[f.name],
                          revisions={f.name:doc["summary_revision"]}, **options))
        assert settle(c, batch().json()["task_id"])["meta"]["draft_pages"] == 1 and not sent
        assert batch(cloud_fallback="true").status_code == 409
        assert batch(cloud_fallback=True,confirmed_host="wrong.host").status_code == 409 and not sent
        host = c.get("/api/overview").json()["local_ocr"]["fallback_host"]
        assert batch(cloud_fallback=True,confirmed_host=host,scope="whole").status_code == 409
        job=settle(c,batch(cloud_fallback=True,confirmed_host=host).json()["task_id"])
        assert sent == ["page.pdf","page.pdf"] and job["meta"]["ignored_pages"] == 1
        opened = page(c, scope, f)
        original, supplement, blank = opened["pages"]
        assert original["draft"] == DRAFT and not original["cloud_draft"]
        assert supplement["cloud_draft"] and "QAWORD978" in supplement["draft"]
        assert not hits(e,"theory","QAWORD978") and blank["ignored"]
        accepted(c,"restore",token=opened["token"],pages=[5],confirmed=True)
        assert not page(c,scope,f)["pages"][-1]["ignored"]


@pytest.mark.parametrize("status", ["limit", "missing", "error", "pending", "invalid"])
def test_service_failure_never_counts_as_blank(tmp_path,status):
    from paper_rag.feedback import OperationProblem
    calls = []
    def cloud(**kw):
        calls.append(True)
        if status == "limit":
            raise OperationProblem("限流")
        return {"missing":{"code":0,"data":{}}, "error":{"code":403,"markdown":""},
                "pending":{"code":0,"status":"pending","markdown":""},
                "invalid":{"code":0,"data":{"error":"failure","markdown":""}}}[status]
    with library(tmp_path, ocr=lambda paths:[""]*len(paths), cloud=cloud) as (e,c,folder,scope):
        f=folder/"M.pdf"
        book(f,6,{1,2,3})
        assert not e.sync_theory().errors
        d,=c.get("/api/files",params=scope).json()["files"]
        job=settle(c,submit(c,scope,[f.name],revisions={f.name:d["summary_revision"]},
                            cloud_fallback=True,confirmed_host="free-oxr.somark.cn"))
        assert job["meta"]["failed"] == 1 and len(calls)==1
        assert not e.studio_store.page_ocr_record("theory","",f.name)
        assert all(not p["ignored"] for p in page(c,scope,f)["pages"])
