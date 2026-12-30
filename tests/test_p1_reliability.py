"""Regression tests for synthetic OCR, writing, index and transcription incidents D13–D21."""
from contextlib import closing
import io
import json
import sqlite3
from types import SimpleNamespace
import zipfile

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
import pymupdf
import pytest

from paper_rag.feedback import InputProblem
from paper_rag.local_ocr import parse_pdf_with_local_ocr
from paper_rag.research import manuscript, reading, verification
from paper_rag.research.catalog import Scope
from paper_rag.review_index import ReviewIndex
from paper_rag.transcription import audio, ledger, qwen
from tests.test_review_core import review  # noqa: F401
from tests.test_transcription import BASE, recording, session, wait


def test_move_original_inside_render_callback(tmp_path):
    path = tmp_path / "来源.pdf"
    with pymupdf.open() as doc:
        doc.new_page(width=200, height=200)
        doc.save(path)
    existing = path.with_suffix(".ocr.md")
    existing.write_text("已确认。", encoding="utf8")
    moved = tmp_path / "移走.pdf"

    def move(event):
        if event.get("substage") == "rendering":
            path.rename(moved)
            path.write_bytes(b"replacement")

    with pytest.raises(InputProblem, match="移动或修改"):
        parse_pdf_with_local_ocr(path, cache_dir=tmp_path, progress_cb=move,
                                 ocr_images_fn=lambda _: pytest.fail("obsolete OCR"))
    assert moved.exists() and path.read_bytes() == b"replacement"
    assert existing.read_text(encoding="utf8") == "已确认。"


def test_nested_bookmark_ranges_and_repeated_titles(tmp_path):
    f = tmp_path / "章.pdf"
    with pymupdf.open() as doc:
        for _ in range(9):
            doc.new_page()
        doc.set_toc([[1, "总论", 1], [2, "结语", 3], [1, "下篇", 5],
                     [2, "访谈", 6], [2, "结语", 8]])
        doc.save(f)
    cat = SimpleNamespace(kb="theory", s=SimpleNamespace(path=lambda *_: f))
    info = dict(relative_path=f.name, page_count=9)
    assert reading._bookmark_page_range(cat, info, " 总 论 ") == (1, 4)
    assert reading._bookmark_page_range(cat, info, "访谈") == (6, 7)
    with pytest.raises(InputProblem, match="同名书签"):
        reading._bookmark_page_range(cat, info, "结语")


def test_page_supplement_is_a_lead_bound_to_current_source(review, monkeypatch):
    e = review.engine
    f = e.config.theory_dir / "材料.pdf"
    with pymupdf.open() as doc:
        for i in range(2):
            doc.new_page().insert_text((20, 30), f"Printed minutes number {i}." * 3)
        doc.save(f)
    assert not e.sync_theory().errors
    version = e.theory_store.indexed_source(str(f))["file_hash"]
    quote = "第二页补扫文字，款项未发。"
    data = dict(hash=version, texts={"2": quote})
    monkeypatch.setattr(e.studio_store, "page_ocr_record", lambda *_: json.dumps(data))
    with closing(ReviewIndex(e, review)) as index:
        def check():
            cat = Scope(e, review, index, "甲").catalog("theory")
            return verification.verify(cat, [dict(relative_path=f.name, quote=quote, page=n)
                                              for n in (2, 1)])["results"]
        correct, wrong = check()
        assert (correct["status"], correct["layer"], correct["page"]) == ("scan_unverified", "page_ocr", 2)
        assert not correct["verified"] and wrong["status"] == "not_found"
        data["hash"] = "stale"
        assert check()[0]["status"] == "not_found"


def test_word_quotes_keep_both_note_addresses_and_exclude_deletions():
    doc = Document()
    p = doc.add_paragraph("正文依据")
    kinds = ("footnote", "endnote")
    for kind in kinds:
        ref = OxmlElement("w:" + kind + "Reference")
        ref.set(qn("w:id"), "1")
        p.add_run()._r.append(ref)
    src, dst = io.BytesIO(), io.BytesIO()
    doc.save(src)
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    with zipfile.ZipFile(src) as z, zipfile.ZipFile(dst, "w") as out:
        for name in z.namelist():
            out.writestr(name, z.read(name))
        for kind in kinds:
            out.writestr("word/" + kind + "s.xml",
                         f'<w:{kind}s xmlns:w="{ns}"><w:{kind} w:id="1"><w:p>'
                         '<w:del><w:r><w:t>“已删除的句子。”</w:t></w:r></w:del>'
                         '<w:r><w:t>“两次引述同一句。”</w:t></w:r>'
                         f'</w:p></w:{kind}></w:{kind}s>')
    row = manuscript.parse(dst.getvalue(), ".docx")["paragraphs"][0]
    assert [(x["quote"], x["note_kind"], x["note_id"], x["anchor_offset"]) for x in row["quotes"]] == [
        ("两次引述同一句。", k, "1", len("正文依据")) for k in kinds
    ]


@pytest.mark.parametrize("kb", ["theory", "primary"])
@pytest.mark.parametrize("damage", ["fts", "vector", "missing"])
def test_incremental_sync_repairs_only_damaged_document(review, kb, damage):
    e = review.engine
    root = e.config.theory_dir if kb == "theory" else e.config.primary_dir / "甲"
    store = e.get_store(kb)
    sync = e.sync_theory if kb == "theory" else e.sync_primary
    files = [root / f"文件{i}.md" for i in (1, 2)]
    for f in files:
        f.write_text(f"资料内容 {f.stem} 通过了表决。", encoding="utf8")
    assert not sync().errors
    assert not store.incomplete_documents()
    before = [store.indexed_source(str(f)) for f in files]
    broken = before[0]["doc_id"]
    with closing(sqlite3.connect(e.config.index_dir / (kb + ".db"))) as db, db:
        if damage == "vector":
            db.execute("UPDATE chunks SET embedding=zeroblob(3) WHERE doc_id=?", (broken,))
        else:
            db.execute("DELETE FROM chunks_fts WHERE rowid IN (SELECT chunk_id FROM chunks WHERE doc_id=?)",
                       (broken,))
            if damage == "missing":
                db.execute("DELETE FROM chunks WHERE doc_id=?", (broken,))
    assert store.incomplete_documents() == {broken}
    assert not sync().errors and not store.incomplete_documents()
    assert store.indexed_source(str(files[1])) == before[1]
    assert store.has_search_rows(store.indexed_source(str(files[0]))["doc_id"], before[0]["file_hash"])


def batch_plan(c, folder):
    return c.post(BASE + "folder-preview", json=dict(project="甲", source_dir=str(folder), engine="flash",
                  mode="dialect", folder="01_访谈转录", workspace="", hotwords=[])).raise_for_status().json()


def start(c, plan, key=""):
    return c.post(BASE + "batch-start", json=dict(project="甲", token=plan["token"], confirmed=True, key=key))


def result():
    return dict(text="原话片段。", usage={"total_tokens": 5}, turns=[
        dict(start_ms=50, end_ms=500, text="原话片段。", timing="sentence", speaker="", clip=1),
    ])


@pytest.mark.parametrize("changed", [False, True])
def test_saved_batch_is_local_only_and_tampering_never_retries(review, tmp_path, monkeypatch, changed):
    folder = tmp_path / "声音"
    folder.mkdir()
    for name in ("同音.wav", "别名.wav"):
        (folder / name).write_bytes(recording(2))
    sent = []

    async def fake(*args, **kwargs):
        sent.append(1)
        return result()

    monkeypatch.setattr(qwen, "recognize", fake)
    root = review.engine.config.primary_dir / "甲"
    with session(review) as c:
        plan = batch_plan(c, folder)
        assert plan["batch_duplicate_count"] == 1 and plan["total_requests"] == 1
        with monkeypatch.context() as m:
            def stop(**kwargs):
                raise OSError("interrupt local sync")
            m.setattr(review.engine, "sync_primary", stop)
            task = wait(c, start(c, plan, "placeholder").json()["task_id"])
            assert task["meta"]["failed_count"] == 1
        f, = (root / "01_访谈转录").glob("*.json")
        if changed:
            f.write_bytes(f.read_bytes() + b"\n")
        content = f.read_bytes()
    with session(review) as c:
        def resume():
            return c.post(BASE + "batch-resume-preview",
                          json=dict(project="甲", batch_id=plan["batch_id"])).raise_for_status().json()
        first, second = resume(), resume()
        assert not first["needs_key"] and first["total_requests"] == 0 and first["recovery_count"] == 1
        done = wait(c, start(c, first).json()["task_id"])
        assert done["meta"]["failed_count"] == int(changed)
        if not changed:
            assert start(c, second).status_code == 400
        assert sent == [1] and len(ledger.load_entries(root)) == 1
        assert list(f.parent.glob("*.json")) == [f] and f.read_bytes() == content


def test_partial_batch_requires_key_and_keeps_preview_for_retry(review, tmp_path, monkeypatch):
    folder = tmp_path / "分片"
    folder.mkdir()
    (folder / "一.wav").write_bytes(recording(5))
    calls = []

    async def partial(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise InputProblem("模拟中断")
        return result()

    monkeypatch.setattr(qwen, "recognize", partial)
    monkeypatch.setattr(audio, "CLIP_SECONDS", 2)
    with session(review) as c:
        plan = batch_plan(c, folder)
        assert plan["total_requests"] == 3
        wait(c, start(c, plan, "placeholder").json()["task_id"])
    (folder / "别名.wav").write_bytes((folder / "一.wav").read_bytes())
    with session(review) as c:
        reopened = batch_plan(c, folder)
        assert reopened["batch_duplicate_count"] == 1 and reopened["total_requests"] == 2
        rest = c.post(BASE + "batch-resume-preview", json=dict(project="甲", batch_id=plan["batch_id"])).json()
        assert rest["needs_key"] and rest["total_requests"] == 2
        assert start(c, rest).status_code == 400 and len(calls) == 2
        done = wait(c, start(c, rest, "placeholder").json()["task_id"])
        assert done["status"] == "done" and len(calls) == 4
        assert start(c, reopened, "placeholder").status_code == 400 and len(calls) == 4
