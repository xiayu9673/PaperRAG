"""Synthetic old-stock upgrades, private annotations, safe evidence and repeat queries."""
from __future__ import annotations

from contextlib import closing
import json

import pymupdf
import pytest

from paper_rag import journal_pdf, mcp_server
from paper_rag.pdf_worker import pdf_task
from tests.test_backup import library as library
from tests.test_mcp_confirmed_edition import mcp_env as mcp_env
from tests.test_v27_reading import _registry, _outline
from tests.test_review_pipeline import make_engine


@pdf_task
def make(path, *, year=2025, author="张岚、李川", variant="", extra=""):
    with pymupdf.open() as doc:
        for n in range(3):
            page = doc.new_page(width=600, height=800)
            def line(y, value, size=11):
                page.insert_text((80, y), value, fontname="china-s", fontsize=size)
            line(48, f"《管理世界》{year}年第6期")
            if not n:
                line(90, "港口治理与地方合作" + variant, 20)
                line(126, author, 14)
                line(150, "（示例大学，北京 100000）")
                line(187, "摘要：地方之间的协作。")
                line(213, "关键词：合作")
                line(269, "DOI：10.19744/j.cnki.11-1235/f.2023.1234")
                line(292, "收稿日期：2022-10-01")
                line(315, "网络首发时间：2024年12月3日")
                if extra:
                    line(340, extra)
                page.add_freetext_annot(pymupdf.Rect(30, 8, 500, 28), "DOI: 10.2222/private")
            for i in range(9):
                line(380 + i*24, f"本节为合成的对照记录，第{n+1}页第{i+1}段。")
            line(756, str(n+43))
        doc.set_metadata({"title":"标题","author":"作者"})
        doc.save(path)


def records(engine):
    with engine.theory_store._lock:
        db = engine.theory_store._conn
        return (list(map(tuple, db.execute("SELECT doc_id, indexed_at, source_stamp, file_hash, native_layout FROM documents"))),
                list(map(tuple, db.execute("SELECT * FROM chunks ORDER BY chunk_id"))))


def bib(path, project=None, **kw):
    response = json.loads(_registry(project)["get_bibliography"](relative_paths=[path.name], **kw))
    assert response.get("delivered_count") == 1, response
    return response["entries"][0]


def fail(*args, **kwargs):
    pytest.fail("a metadata refresh must not parse chunks, run inference or reopen an already cached PDF")


def test_upgrade_stale_auto_values_without_reindex_and_resume_after_restart(mcp_env, monkeypatch):
    engine, _, _ = mcp_env
    p = engine.config.theory_dir / "港口治理与地方合作_张岚.pdf"
    make(p)
    raw = p.read_bytes()
    assert not engine.sync_theory().errors
    store, studio = engine.theory_store, engine.studio_store
    # Recreate the old state, including a previous 'probe complete' stamp.
    with store._lock, store._conn:
        store._conn.execute("DELETE FROM journal_metadata")
        store._conn.execute("UPDATE documents SET title='标题',author='作者'")
    studio.upsert_annotation(kb="theory", relative_path=p.name, year_or_date="2022",
                             author_or_role="张岚、北京、通讯作", metadata_probed=True, _from_indexer=True)
    before = records(engine)
    src = dict(kb="theory", relative_path=p.name)
    old = _outline(_registry(), src)
    monkeypatch.setattr(engine, "_parse_chunk_embed_file", fail)
    monkeypatch.setattr(engine.embedder, "embed_documents", fail)
    result = engine.sync_theory()
    assert not result.errors and result.bibliography_repaired == result.bibliography_scanned == 1
    assert result.skipped == 1 and not result.updated
    assert records(engine) == before
    fixed = studio.get_annotation("theory", p.name)
    assert fixed["year_or_date"] == "2025" and fixed["author_or_role"] == "张岚、李川"
    live, = engine.list_live_files(kb="theory")
    assert live["title"] == "港口治理与地方合作" and live["author"] == "张岚、李川"
    monkeypatch.setattr(journal_pdf, "extract", fail)
    with closing(make_engine(engine.config.config_path)) as second:
        monkeypatch.setattr(mcp_server, "_engine", second)
        again = second.sync_theory()
        assert not again.bibliography_scanned and not again.errors
        assert records(second) == before
        outline = _outline(_registry(), src)
        assert (outline["revision"], outline["layout"]) == (old["revision"], old["layout"])
        res = bib(p, probe_pdf_pages=True)
        assert res == bib(p, "Alpha") == bib(p)
        assert res["author"] == "张岚、李川" and res["title"] == "港口治理与地方合作"
        assert res["year"] == "2025" and res["venue"] == "管理世界" and res["issue"] == "6"
        assert res["received_date"] == "2022-10-01" and res["online_date"] == "2024-12-03"
        assert res["doi"] == "10.19744/j.cnki.11-1235/f.2023.1234"
        assert res["suggested_page_range"] == "43-45" and res["printed_page_candidates"] == [43,45]
        assert "journal_page_range" in res["missing_fields"] and "volume" in res["missing_fields"]
        for key in ("title", "author", "year", "venue", "issue", "doi", "suggested_page_range"):
            assert "PDF" in res["provenance"][key]
        assert "private" not in str(res) and "作者简介" not in str(res)
    assert p.read_bytes() == raw


def test_manual_legacy_and_private_values_survive_automatic_repairs(mcp_env):
    engine, _, _ = mcp_env
    p = engine.config.theory_dir / "手动.pdf"
    make(p)
    st = engine.studio_store
    st.upsert_annotation(kb="theory", relative_path=p.name, title="人工保留题名",
                         author_or_role="刘甲", year_or_date="2020", note="私人记录",
                         reading_note="私人书摘", tags=["人工"])
    original = st.get_annotation("theory", p.name)
    for force in (False, False, True):
        assert not engine.sync_theory(force_reindex=force).errors
        assert st.get_annotation("theory",p.name) == original
        data = bib(p)
        assert data["author"] == "刘甲" and data["year"] == "2020" and data["title"] == "人工保留题名"
        assert all(k in data["conflicts"] for k in ("author","year","title"))
        assert data["venue"] == "管理世界" and "私人" not in str(data)


def test_probe_is_read_only_and_parser_revision_only_refreshes_metadata(mcp_env, monkeypatch):
    engine, _, _ = mcp_env
    p = engine.config.theory_dir / "阅读.pdf"
    make(p)
    assert not engine.sync_theory().errors
    before = records(engine)
    monkeypatch.setattr(journal_pdf, "PARSER_VERSION", 888)
    s = engine.theory_store._conn
    writes = (s.total_changes, engine.studio_store._conn.total_changes)
    assert "venue" in bib(p)["missing_fields"]
    assert bib(p, probe_pdf_pages=True)["venue"] == "管理世界"
    assert writes == (s.total_changes, engine.studio_store._conn.total_changes)
    assert engine.sync_theory().bibliography_scanned == 1
    assert not engine.sync_theory().bibliography_scanned
    assert before == records(engine)
    assert bib(p)["venue"] == "管理世界"


def test_replacement_and_deletion_cannot_reuse_pdf_cache(mcp_env):
    engine, _, _ = mcp_env
    p = engine.config.theory_dir / "替换.pdf"
    make(p)
    assert not engine.sync_theory().errors
    previous = bib(p)
    path = p.with_suffix(".tmp")
    make(path, year=2026, author="李云", variant="之二")
    path.replace(p)
    assert bib(p)["status"] == "unavailable"
    assert not engine.sync_theory().errors
    current = bib(p)
    assert current["revision"] != previous["revision"]
    assert current["author"] == "李云" and current["year"] == "2026"
    assert current["title"].endswith("之二")
    p.unlink()
    assert engine.sync_theory().deleted == [p.name]
    assert not engine.theory_store._conn.execute("SELECT 1 FROM journal_metadata").fetchone()
    assert "journal_metadata" not in [r[0] for r in engine.primary_store._conn.execute("SELECT name FROM sqlite_master")]


def test_transient_failure_retries_without_rewriting_text(mcp_env, monkeypatch):
    engine, _, _ = mcp_env
    p = engine.config.theory_dir / "重试.pdf"
    make(p)
    with monkeypatch.context() as tx:
        tx.setattr(journal_pdf, "extract", lambda *a: None)
        report = engine.sync_theory()
        assert report.bibliography_failed == 1 and report.warnings
        assert p.name in report.searchable
    before = records(engine)
    assert engine.sync_theory().bibliography_scanned == 1
    assert records(engine) == before
    assert bib(p)["venue"] == "管理世界"


def test_inflight_edit_and_old_client_are_never_overwritten(mcp_env, monkeypatch):
    engine, _, _ = mcp_env
    p = engine.config.theory_dir / "并行.pdf"
    make(p)
    assert not engine.sync_theory().errors
    st = engine.studio_store
    original = journal_pdf.extract
    def edit(path):
        data = original(path)
        with st._lock, st._conn:
            st._conn.execute("UPDATE doc_annotations SET author_or_role='旧客户端修改' WHERE kb='theory'")
        return data
    monkeypatch.setattr(journal_pdf, "extract", edit)
    monkeypatch.setattr(journal_pdf, "PARSER_VERSION", 42)
    assert not engine.sync_theory().errors
    assert bib(p)["author"] == "旧客户端修改"
    assert st.get_annotation("theory", p.name)["author_or_role"] == "旧客户端修改"


def test_edited_title_updates_fts_without_new_vectors_or_pdf_reads(mcp_env, monkeypatch):
    engine, _, _ = mcp_env
    p = engine.config.theory_dir / "资料一.pdf"
    make(p)
    assert not engine.sync_theory().errors
    before = records(engine)
    st = engine.studio_store
    manual = "课题组：甲乙、丙丁"
    st.upsert_annotation(kb="theory", relative_path=p.name, title="Raincollector",
                         author_or_role=manual, year_or_date="2018")
    monkeypatch.setattr(journal_pdf, "extract", fail)
    monkeypatch.setattr(engine, "_parse_chunk_embed_file", fail)
    rep = engine.sync_theory()
    assert rep.bibliography_repaired == 1 and rep.bibliography_scanned == 0
    assert rep.updated == [p.name] and rep.skipped == 0
    assert not rep.errors and before == records(engine)
    assert engine.search_theory("Raincollector", mode="keyword", rerank=False)
    data = bib(p)
    assert data["author"] == manual and data["conflicts"]["author"][0] == manual
    assert data["year"] == "2018" and data["title"] == "Raincollector"
    assert engine.sync_theory().bibliography_repaired == 0
    st.upsert_annotation(kb="theory", relative_path=p.name, title="标题")
    for _ in range(2):
        assert not engine.sync_theory().errors
    assert bib(p)["title"] == "港口治理与地方合作"
    assert not engine.search_theory("Raincollector", mode="keyword", rerank=False)


def test_online_only_keeps_date_separate_even_after_reading_progress(mcp_env):
    engine, _, _ = mcp_env
    p = engine.config.theory_dir / "首发.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((70, 60), "网络首发论文\n作者：李云\n收稿日期：2022-11-29\n"
                                   "网络首发日期：\n2023-03-29\n正文：研究水质。", fontname="china-s")
        doc.save(p)
    assert not engine.sync_theory().errors
    for extra in (None, {"tags":["拟读"]}, {"reading_position":{"page":1}}):
        if extra:
            engine.studio_store.upsert_annotation(kb="theory", relative_path=p.name, **extra)
        data = bib(p)
        assert data["online_date"] == "2023-03-29" and data["received_date"] == "2022-11-29"
        assert not data["year"] and "year" in data["missing_fields"]


def test_rollback_protects_automatic_annotation_and_fts(mcp_env, monkeypatch):
    engine, _, _ = mcp_env
    p = engine.config.theory_dir / "重试前.pdf"
    make(p)
    assert not engine.sync_theory().errors
    st, raw = engine.studio_store, engine.theory_store
    st.upsert_annotation(kb="theory", relative_path=p.name, year_or_date="2021", _from_indexer=True)
    previous = st.get_annotation("theory", p.name)
    with raw._lock, raw._conn:
        raw._conn.execute("DELETE FROM journal_metadata")
    def stop(*args, **kwargs):
        raise ValueError("模拟写入失败")
    with monkeypatch.context() as tx:
        tx.setattr(raw, "save_journal_metadata", stop)
        assert engine.sync_theory().errors
    assert st.get_annotation("theory", p.name) == previous
    assert not engine.sync_theory().errors and bib(p)["year"] == "2025"


def test_source_changes_during_probe_rejected(mcp_env, monkeypatch):
    engine, _, _ = mcp_env
    p = engine.config.theory_dir / "资料二.pdf"
    make(p)
    assert not engine.sync_theory().errors
    previous = records(engine)
    probe = journal_pdf.extract
    def swap(path):
        data = probe(path)
        temp = p.with_suffix(".tmp")
        make(temp, year=2026)
        temp.replace(p)
        return data
    with monkeypatch.context() as tx:
        tx.setattr(journal_pdf, "PARSER_VERSION", 18)
        tx.setattr(journal_pdf, "extract", swap)
        assert engine.sync_theory().errors
        assert records(engine) == previous
        assert bib(p)["status"] == "unavailable"
    assert not engine.sync_theory().errors
    assert bib(p)["year"] == "2026"


def test_studio_reports_repair_separately_from_full_reindex(mcp_env):
    from starlette.testclient import TestClient
    from paper_rag.web_server import create_app

    engine, _, _ = mcp_env
    p = engine.config.theory_dir / "资料三.pdf"
    make(p)
    assert not engine.sync_theory().errors
    raw = engine.theory_store
    with raw._lock, raw._conn:
        raw._conn.execute("DELETE FROM journal_metadata")
        raw._conn.execute("UPDATE documents SET title='标题'")
    with TestClient(create_app(engine=engine)) as client:
        first = client.post("/api/sync", json={"kb":"theory"}).json()
        assert first["ok"] and first["report"]["theory"]["bibliography_repaired"] == 1
        assert first["report"]["theory"]["updated_count"] == 0
        second = client.post("/api/sync", json={"kb":"theory"}).json()
        assert not second["report"]["theory"]["bibliography_scanned"]


def test_many_trailing_appendices_are_not_main_pages(tmp_path):
    p = tmp_path / "附页.pdf"
    with pymupdf.open() as doc:
        for i in range(12):
            page = doc.new_page(width=600,height=800)
            if i < 8:
                page.insert_text((80,40), "《示例学报》2024年第3期", fontname="china-s")
                page.insert_text((80,750), str(21+i))
            else:
                page.insert_text((80,110), "附录", fontname="china-s")
        doc.save(p)
    result = journal_pdf.extract(p)
    assert result["fields"]["suggested_page_range"] == "21-28"
    assert "journal_page_range" not in result["fields"]


@pytest.mark.parametrize("light",[True,False])
def test_backup_does_not_depend_on_cache_or_lose_manual_fields(library, monkeypatch, light):
    from tests.test_backup import restore, run
    engine, client, _ = library
    p = engine.config.theory_dir / "还原.pdf"
    make(p)
    assert not engine.sync_theory().errors
    engine.studio_store.upsert_annotation(kb="theory", relative_path=p.name, year_or_date="2024",
                                          author_or_role="人工作者", note="原有备忘")
    original = p.read_bytes()
    archive = run(client, "create", light=light)
    assert restore(client, archive)["switched"]
    assert p.read_bytes() == original
    assert client.post("/api/sync", json={"kb":"theory"}).is_success
    from paper_rag.config import load_config
    cfg = load_config(engine.config.config_path)
    with closing(make_engine(cfg.config_path)) as restored:
        monkeypatch.setattr(mcp_server, "_engine", restored)
        assert (restored.config.theory_dir / p.name).read_bytes() == original
        assert restored.studio_store.get_annotation("theory",p.name)["note"] == "原有备忘"
        record = bib(p)
        assert record["venue"] == "管理世界" and record["author"] == "人工作者"
        assert "原有备忘" not in str(record) and record["year"] == "2024"
