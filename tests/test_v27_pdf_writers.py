"""Mixed-version writers and recovery in disposable libraries only."""

from contextlib import closing
import json
import sqlite3

import pymupdf
import pytest

from paper_rag.pdf_worker import pdf_task
from paper_rag.store import KnowledgeBaseStore
from tests.test_v27_compact_delivery import _isolated, _tools


@pdf_task
def _form(path):
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 85), "Public oak inventory.")
        page.add_freetext_annot((40, 134, 235, 166), "DraftSideNote")
        w = pymupdf.Widget()
        w.field_name, w.field_value = "choice", "FieldDraft"
        w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        w.rect = pymupdf.Rect(40, 188, 210, 220)
        page.add_widget(w)
        doc.save(path)


def _legacy_insert(conn, source):
    # v2.6 cannot set native_layout because its schema did not have that field.
    conn.execute(
        """INSERT INTO documents(source_path, relative_path, file_hash, file_mtime,
           source_stamp, title, author, topic, project, sub_kb,
           page_count,chunk_count,warnings_json,indexed_at)
           VALUES(:source_path,:relative_path,:file_hash,:file_mtime,:source_stamp,
             :title,:author,:topic,:project,:sub_kb,:page_count,:chunk_count,
             :warnings_json,:indexed_at)""",
        source,
    )


@pytest.mark.parametrize("kb", ["theory", "primary"])
def test_open_readers_reject_legacy_insert_update_and_append(tmp_path, kb):
    with _isolated(tmp_path) as engine:
        project = "Alpha" if kb == "primary" else ""
        project_folder = engine.config.primary_dir / "Alpha"
        project_folder.mkdir()
        folder = engine.config.theory_dir if kb == "theory" else project_folder
        store = engine.get_store(kb)
        sync = engine.sync_theory if kb == "theory" else engine.sync_primary
        path = folder / "Oak.PDF"
        _form(path)
        (folder / "notes.txt").write_text("Common notes on planting.", encoding="utf8")
        initial = path.read_bytes()
        assert not sync().errors
        record = store.indexed_source(str(path.resolve()))
        assert record["native_layout"] == 1
        doc_id = record["doc_id"]
        params = dict(kb=kb, relative_path=path.name)
        if project:
            params["project"] = project
        readers = [_tools(p)["read_document_excerpt"] for p in (None, "Alpha")]
        for read in readers:
            assert "Public oak" in read(**params)
        with closing(sqlite3.connect(store.db_path)) as old:
            # A second writer both with and without the column in its SQL.
            with old:
                other = dict(
                    record,
                    relative_path="second.pdf",
                    source_path=str(folder / "second.pdf"),
                )
                _legacy_insert(old, other)
                assert old.execute(
                    "SELECT native_layout FROM documents WHERE relative_path='second.pdf'"
                ).fetchone() == (0,)
                old.execute("DELETE FROM documents WHERE relative_path='second.pdf'")
                old.execute(
                    "UPDATE documents SET indexed_at=indexed_at WHERE doc_id=?",
                    (doc_id,),
                )
                assert old.execute(
                    "SELECT native_layout FROM documents WHERE doc_id=?", (doc_id,)
                ).fetchone() == (0,)
                old.execute(
                    "UPDATE chunks SET content='DraftSideNote FieldDraft' WHERE doc_id=?",
                    (doc_id,),
                )
            assert not store.indexed_source(str(path.resolve()))["native_layout"]
            for read in readers:
                raw = read(**params)
                assert "DraftSideNote" not in raw and "FieldDraft" not in raw
                assert json.loads(raw).get("ok") is False
            assert store.read_document_excerpt(doc_id) is None
            assert store.get_chunk_context(doc_id, 0) is None
            assert not store.literal_sources("FieldDraft", project=project)
            assert not store.search("oak", mode="keyword")
            assert not [
                h
                for h in store.search("oak", mode="semantic", embedder=engine.embedder)
                if h.doc_id == doc_id
            ]
            assert store.search("planting", mode="keyword")
            assert not sync().errors
            assert store.indexed_source(str(path.resolve()))["native_layout"]
            for read in readers:
                raw = read(**params)
                assert (
                    "Public oak" in raw
                    and "DraftSideNote" not in raw
                    and "FieldDraft" not in raw
                )

            old.execute("BEGIN")
            old.execute(
                "UPDATE chunks SET content='FieldDraft' WHERE doc_id=?", (doc_id,)
            )
            assert old.execute(
                "SELECT native_layout FROM documents WHERE doc_id=?", (doc_id,)
            ).fetchone() == (0,)
            assert store.indexed_source(str(path.resolve()))["native_layout"] == 1
            old.rollback()
            assert sync().skipped == 2
            with old:
                old.execute(
                    """INSERT INTO chunks(doc_id,chunk_index,content,embedding)
                              SELECT doc_id, 15,'FieldDraft',embedding FROM chunks WHERE doc_id=? LIMIT 1""",
                    (doc_id,),
                )
            assert not store.indexed_source(str(path.resolve()))["native_layout"]
            assert not sync().errors and sync().skipped == 2
            assert path.read_bytes() == initial


def test_pre_guard_flags_are_verified_once_and_old_connection_stays_guarded(tmp_path):
    with _isolated(tmp_path) as engine:
        store = engine.theory_store
        path = engine.config.theory_dir / "item.pdf"
        _form(path)
        assert not engine.sync_theory().errors
        with closing(sqlite3.connect(store.db_path)) as old:
            with old:
                old.execute("DROP TRIGGER pdf_doc_reindex_v2")
            with closing(KnowledgeBaseStore(store.db_path, "theory")) as upgraded:
                assert not upgraded.indexed_source(str(path.resolve()))["native_layout"]
            assert not engine.sync_theory().errors
            with closing(KnowledgeBaseStore(store.db_path, "theory")) as upgraded:
                assert (
                    upgraded.indexed_source(str(path.resolve()))["native_layout"] == 1
                )
                with old:
                    old.execute("UPDATE documents SET file_hash=file_hash")
                assert not upgraded.indexed_source(str(path.resolve()))["native_layout"]
