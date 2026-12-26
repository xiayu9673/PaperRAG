"""Reproduce external moves and removal of scratch projects without touching user libraries."""
import shutil
from contextlib import closing

import pytest
from docx import Document
from starlette.testclient import TestClient

from paper_rag.backup import workspace
from paper_rag.config import add_mounted_primary_project
from paper_rag.review_core import ReviewCore
from paper_rag.studio_db import PRIMARY_STARTER_SUBKBS
from paper_rag.web_server import create_app
from tests.test_opt_backend import _create_pdf
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine


@pytest.fixture
def engine(tmp_path):
    with closing(make_engine(_write_test_config(tmp_path))) as eng:
        for project in ("A", "B"):
            eng.seed_primary_project_templates(project)
        yield eng


def make_word(root, rel):
    file = root / rel
    doc = Document()
    doc.core_properties.author = "模拟作者"
    doc.add_paragraph("受访者：这是用于核对的模拟材料。")
    doc.save(file)
    return file


def test_external_move_rename_probe_and_scoped_sync(engine):
    store = engine.studio_store
    root = engine.config.primary_dir / "A"
    word = make_word(root, "02_田野笔记/访谈记录.docx")
    probe = root / "临时文本.md"
    probe.write_text("普通正文，不含题录。", "utf8")
    derived = root / "03_政策与档案/年鉴_1990-2000.oxr.md"
    derived.write_text("本地识别文字，用于测试。", "utf8")
    other = make_word(engine.config.primary_dir / "B", "02_田野笔记/访谈记录.docx")
    assert not engine.sync_primary().errors
    assert not engine.sync_primary().errors
    old = store.list_annotations("primary", "A")
    assert old["A", probe.name]["metadata_probed"]
    assert old["A", "02_田野笔记/访谈记录.docx"]["author_or_role"] == "模拟作者"
    assert old["A", "03_政策与档案/"+derived.name]["year_or_date"] == "1990-2000"
    other.unlink()
    word.rename(root / "01_访谈转录" / word.name)
    derived.rename(derived.with_name("年鉴_1990-2000.ocr.md"))
    probe.unlink()
    assert not engine.sync_primary(project="A").errors
    updated = store.list_annotations("primary", "A")
    assert not old.keys() & updated.keys()
    assert updated["A", "01_访谈转录/访谈记录.docx"]["author_or_role"] == "模拟作者"
    assert updated["A", "03_政策与档案/年鉴_1990-2000.ocr.md"]["year_or_date"] == "1990-2000"
    assert store.list_annotations("primary", "B")
    assert not engine.sync_primary().errors
    assert not store.list_annotations("primary", "B")
    assert not engine.sync_primary().deleted


def test_research_and_legacy_records_are_preserved(engine):
    root = engine.config.primary_dir / "A"
    store = engine.studio_store
    names = ["manual", "modified", "review", "legacy", "position", "note", "type", "excerpt", "summary"]
    files = {k: make_word(root, k + ".docx") for k in names}
    assert not engine.sync_primary().errors
    # A manual save protects even values identical to the auto-extracted ones.
    store.upsert_annotation(kb="primary", project="A", relative_path="manual.docx", author_or_role="模拟作者")
    store.upsert_annotation(kb="primary", project="A", relative_path="position.docx", reading_position={"page":2})
    store.upsert_annotation(kb="primary", project="A", relative_path="note.docx", reading_note="手动笔记")
    store.set_material_kind("A", "type.docx", "interview")
    store.upsert_annotation(kb="primary", project="A", relative_path="summary.docx", ai_summary="保留摘要")
    ReviewCore(engine).handle("open", {"project":"A", "rel_path":"review.docx"})
    with store._conn as db:
        db.execute("UPDATE doc_annotations SET metadata_auto='' WHERE relative_path='legacy.docx'")
        db.execute("UPDATE doc_annotations SET author_or_role='旧客户端修改' WHERE relative_path='modified.docx'")
        db.execute("INSERT INTO evidence_spaces VALUES('s','A','test',1,0)")
        db.execute("INSERT INTO evidence_sources VALUES('s','ref','primary','excerpt.docx')")
    expected = store.list_annotations("primary","A")
    assert len(expected) == len(files)
    for file in files.values():
        file.unlink()
    assert not engine.sync_primary(force_reindex=True).errors
    assert store.list_annotations("primary","A") == expected


def test_offline_and_incomplete_scans_do_not_imply_removal(engine, tmp_path, monkeypatch):
    mount = tmp_path / "mounted"
    mount.mkdir()
    add_mounted_primary_project(engine.config.config_path, "External", mount)
    make_word(mount, "外部.docx")
    assert not engine.sync_primary().errors
    store = engine.studio_store
    expected = store.list_annotations("primary", "External")
    assert expected
    mount.rename(tmp_path / "offline")
    assert engine.sync_primary().warnings
    assert store.list_annotations("primary", "External") == expected
    root = engine.config.theory_dir
    file = make_word(root, "测试.docx")
    assert not engine.sync_theory().errors
    assert store.list_annotations("theory")
    # A file present on disk but omitted from traversal is not an orphan.
    with monkeypatch.context() as mp:
        mp.setattr("paper_rag.indexer.iter_indexable_files", lambda _: iter(()))
        assert not engine.sync_theory().errors
    assert store.list_annotations("theory")
    file.unlink()
    remaining = root / "仍在磁盘.txt"
    remaining.write_text("测试扫描出错。", encoding="utf8")
    with monkeypatch.context() as mp:
        def blocked(_):
            raise PermissionError()
        mp.setattr("paper_rag.indexer.compute_file_sha256", blocked)
        assert engine.sync_theory().errors
    assert store.list_annotations("theory")
    assert not engine.sync_theory().errors
    assert not store.list_annotations("theory")


def test_manual_and_legacy_metadata_never_become_disposable(engine):
    store = engine.studio_store
    root = engine.config.primary_dir / "A"
    for name in ("manual", "legacy"):
        make_word(root, name+".docx")
        store.upsert_annotation(kb="primary", project="A", relative_path=name+".docx", year_or_date="2026")
    with store._conn as db:
        db.execute("UPDATE doc_annotations SET updated_at='' WHERE relative_path='legacy.docx'")
    assert not engine.sync_primary().errors
    expected = store.list_annotations("primary", "A")
    assert all(ann["author_or_role"] == "模拟作者" for ann in expected.values())
    for name in ("manual", "legacy"):
        (root / (name+".docx")).unlink()
    assert not engine.sync_primary().errors
    assert store.list_annotations("primary", "A") == expected


@pytest.mark.parametrize("remove", ["studio", "external"])
def test_theory_ocr_removal_preserves_native_pdf_and_blocks_late_saves(engine, tmp_path, remove):
    root = engine.config.theory_dir
    pdf = root / "04_目标期刊范文" / "合成范文_1990-2000.pdf"
    _create_pdf(pdf, ["原件独有关键词，已排版的论文正文。" * 5])
    original = pdf.read_bytes()
    ocr = pdf.with_suffix(".ocr.md")
    ocr.write_text("识别稿独有关键词。", encoding="utf8")
    source, derived = (f.relative_to(root).as_posix() for f in (pdf, ocr))
    store = engine.studio_store
    assert not engine.sync_theory().errors
    assert store.get_annotation("theory", derived)["year_or_date"] == "1990-2000"
    store.upsert_annotation(kb="theory", relative_path=source, note="保留原件备注", tags=["原件"])
    kept = store.get_annotation("theory", source)
    assert engine.search_theory("识别稿独有关键词", mode="keyword", exact_phrase="识别稿独有关键词", rerank=False)
    with TestClient(create_app(engine=engine, trash_dir_override=tmp_path / "trash")) as client:
        if remove == "studio":
            response = client.post("/api/file/trash", json=dict(kb="theory", rel_path=derived))
            assert response.is_success and response.json()["trashed_companions"] == []
        else:
            ocr.rename(tmp_path / "outside.md")
            assert not engine.sync_theory().errors
        assert not ocr.exists() and pdf.read_bytes() == original
        assert ("", derived) not in store.list_annotations("theory")
        assert store.get_annotation("theory", source) == kept
        assert not engine.search_theory("识别稿独有关键词", mode="keyword", exact_phrase="识别稿独有关键词", rerank=False)
        assert engine.search_theory("原件独有关键词", mode="keyword", exact_phrase="原件独有关键词", rerank=False)
        # A second window may still be closing the old derived file.
        client.headers["X-PaperRAG-Library"] = workspace(engine.config)
        for field in (dict(reading_position={"page": 1}), dict(reading_note="迟到的保存")):
            late = client.put("/api/annotations", json=dict(kb="theory", relative_path=derived, **field))
            assert late.status_code == 400 and "原件" in late.json()["user_message"]
        assert not engine.sync_theory().errors
        assert ("", derived) not in store.list_annotations("theory")
        assert store.get_annotation("theory", source)["note"] == "保留原件备注"
        assert client.put("/api/annotations", json=dict(kb="theory", rel_path=source, reading_note="有效笔记")).is_success


def test_retire_only_exact_unused_templates_on_full_inventory(engine):
    store = engine.studio_store
    for name in ("Scratch", "Custom", "Notes", "Partial"):
        engine.seed_primary_project_templates(name)
        shutil.rmtree(engine.config.primary_dir / name)
    store.upsert_sub_kb_setting(kb="primary", project="Custom", sub_kb="01_访谈转录", description="保留")
    store.add_gap(kb="primary", project="Notes", title="待访谈")
    with store._conn as db:
        db.execute("DELETE FROM sub_kb_settings WHERE project='Partial' AND sub_kb='02_田野笔记'")
    settings = store.list_sub_kb_settings("primary")
    assert not engine.sync_primary(project="A").errors
    assert settings == store.list_sub_kb_settings("primary")
    assert not engine.sync_primary().errors
    remaining = store.list_sub_kb_settings("primary")
    assert remaining == [s for s in settings if s["project"] != "Scratch"]
    assert len(settings)-len(remaining) == len(PRIMARY_STARTER_SUBKBS)
    assert not engine.sync_primary().errors and remaining == store.list_sub_kb_settings("primary")
