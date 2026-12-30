"""Tests for explicit confirmed-edition reading in the general/read-only MCP server."""
from __future__ import annotations

import json
import re

import pytest

from paper_rag import mcp_server
from paper_rag.config import load_config
from paper_rag.review_core import ReviewCore
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine


@pytest.fixture
def mcp_env(tmp_path, monkeypatch):
    cfg_path = _write_test_config(tmp_path)
    load_config(cfg_path).ensure_directories()
    engine = make_engine(cfg_path)
    proj = engine.config.primary_dir / "Alpha"
    proj.mkdir(parents=True, exist_ok=True)
    interview = proj / "访谈A.txt"
    interview.write_text(
        "说话人 1 00:01:00\n先试音，大家好。\n"
        "说话人 2 00:01:10\n我们青何村去年开始修渠，大伙儿都很支持。\n"
        "说话人 1 00:01:30\n修渠资金怎么筹集的？\n",
        encoding="utf-8",
    )
    unreviewed = proj / "笔记B.txt"
    unreviewed.write_text("田野笔记：村头水闸记录。\n", encoding="utf-8")
    assert not engine.sync_primary().errors

    monkeypatch.setattr(mcp_server, "_engine", engine)
    monkeypatch.setattr(mcp_server, "_review_bundle", None)
    try:
        yield engine, ReviewCore(engine), interview
    finally:
        if mcp_server._review_bundle is not None:
            mcp_server._review_bundle[2].close()
            mcp_server._review_bundle = None
        engine.close()


def _tools(read_only: bool = False, monkeypatch=None):
    if monkeypatch is not None:
        if read_only:
            monkeypatch.setenv("PAPER_RAG_MCP_READ_ONLY", "1")
        else:
            monkeypatch.delenv("PAPER_RAG_MCP_READ_ONLY", raising=False)
    server = mcp_server.create_server()
    return {t.name: t.fn for t in server._tool_manager.list_tools()}


def test_mcp_explicit_confirmed_edition_full_and_readonly(mcp_env, monkeypatch):
    engine, core, interview = mcp_env
    raw_bytes = interview.read_bytes()

    # Tool counts: 20 (full) and 16 (read-only); all 4 write tools removed in read-only mode
    full_tools = _tools(read_only=False, monkeypatch=monkeypatch)
    ro_tools = _tools(read_only=True, monkeypatch=monkeypatch)
    assert len(full_tools) == 20
    assert len(ro_tools) == 16
    for w_tool in ("add_kb_gap", "update_kb_gap", "sync_knowledge_base", "save_research_entry"):
        assert w_tool in full_tools and w_tool not in ro_tools

    # Open interview, approve a corrected edit + a readable-only edit, but do NOT confirm yet
    opened = core.handle("open", {"project": "Alpha", "rel_path": interview.name})
    scope = {"project": "Alpha", "rel_path": interview.name, "version": opened["version"]}
    seg0, seg1 = opened["segments"][0], opened["segments"][1]

    core.handle(
        "propose",
        {
            **scope,
            "segment_id": seg1["id"],
            "type": "entity",
            "original": "青何村",
            "suggestion": "青河村",
            "target": "corrected",
            "reason": "村名核对",
        },
    )
    core.handle(
        "propose",
        {
            **scope,
            "segment_id": seg0["id"],
            "type": "fold",
            "original": seg0["original"],
            "suggestion": "",
            "target": "readable",
            "reason": "试音折叠",
        },
    )
    for prop in core.handle("open", {"project": "Alpha", "rel_path": interview.name})["proposals"]:
        core.handle("decide", {**scope, "id": prop["id"], "status": "approved"})

    # Before confirm: neither default nor edition='confirmed' exposes draft edits
    assert "青河村" not in ro_tools["search_primary"](query="青河村", project="Alpha", exact_phrase="青河村", edition="confirmed")
    assert "未检索到" in ro_tools["search_primary"](query="青何村", project="Alpha", exact_phrase="青何村", edition="confirmed")
    assert "青何村" in ro_tools["search_primary"](query="青何村", project="Alpha", exact_phrase="青何村", edition="auto")
    listed_before = json.loads(ro_tools["list_primary_sources"](project="Alpha"))
    doc_a = next(d for d in listed_before["documents"] if d["relative_path"] == interview.name)
    assert doc_a["has_confirmed_edition"] is False

    # Confirm the faithful corrected edition
    pub_res = core.handle("confirm", scope)
    pub_ver = pub_res["published_id"]

    # Explicit edition='original' STILL reads raw original only
    orig_search = ro_tools["search_primary"](
        query="青何村", project="Alpha", exact_phrase="青何村", edition="original"
    )
    assert "青何村" in orig_search and "review_version=" not in orig_search
    assert "未检索到" in ro_tools["search_primary"](
        query="青河村", project="Alpha", exact_phrase="青河村", edition="original"
    )

    # Default MCP (edition='auto') automatically prioritizes confirmed faithful edition
    auto_search = ro_tools["search_primary"](
        query="青河村", project="Alpha", exact_phrase="青河村"
    )
    assert "青河村" in auto_search and "版本=忠实校对稿" in auto_search and f"review_version={pub_ver}" in auto_search

    # Explicit edition='confirmed' reads confirmed text (works in read-only mode too)
    conf_search = ro_tools["search_primary"](
        query="青河村", project="Alpha", exact_phrase="青河村", edition="confirmed"
    )
    assert "青河村" in conf_search
    assert "版本=忠实校对稿" in conf_search
    assert f"review_version={pub_ver}" in conf_search
    assert "未检索到" in ro_tools["search_primary"](
        query="青何村", project="Alpha", exact_phrase="青何村", edition="confirmed"
    )
    # Readable-only fold must NOT hide seg0 from the confirmed faithful edition
    assert "先试音" in ro_tools["search_primary"](
        query="试音", project="Alpha", exact_phrase="先试音", edition="confirmed"
    )
    # Unconfirmed file in the same project remains searchable via fallback
    assert "未检索到" in ro_tools["search_primary"](query="水闸", project="Alpha", exact_phrase="水闸", edition="confirmed")
    fallback = ro_tools["search_primary"](
        query="水闸", project="Alpha", exact_phrase="水闸", edition="auto"
    )
    assert "笔记B.txt" in fallback and "尚无确认校对稿" in fallback

    # list_primary_sources exposes confirmed_doc_id & confirmed_review_version
    listed = json.loads(ro_tools["list_primary_sources"](project="Alpha"))
    doc_a = next(d for d in listed["documents"] if d["relative_path"] == interview.name)
    doc_b = next(d for d in listed["documents"] if d["relative_path"] == "笔记B.txt")
    assert doc_a["has_confirmed_edition"] is True
    assert doc_a["confirmed_review_version"] == pub_ver
    assert isinstance(doc_a["confirmed_doc_id"], int) and doc_a["confirmed_doc_id"] > 0
    assert doc_b["has_confirmed_edition"] is False

    # Extract doc_id & chunk_index from search result and expand context + read excerpt
    m_doc = re.search(r"doc_id=(\d+)", conf_search)
    m_chunk = re.search(r"chunk_index=(\d+)", conf_search)
    assert m_doc and m_chunk
    conf_doc_id, conf_chunk = int(m_doc.group(1)), int(m_chunk.group(1))
    assert conf_doc_id == doc_a["confirmed_doc_id"]

    ctx_out = ro_tools["get_chunk_context"](
        kb="primary",
        doc_id=conf_doc_id,
        chunk_index=conf_chunk,
        window=1,
        edition="confirmed",
        review_version=pub_ver,
    )
    assert "忠实校对稿" in ctx_out and "青河村" in ctx_out
    assert "对照原始转录稿" in ctx_out and "青何村" in ctx_out
    assert "先试音" in ctx_out and "修渠资金" in ctx_out

    excerpt_out = ro_tools["read_document_excerpt"](
        kb="primary",
        doc_id=conf_doc_id,
        start_chunk=0,
        limit=10,
        edition="confirmed",
        review_version=pub_ver,
    )
    assert "忠实校对稿" in excerpt_out and "青河村" in excerpt_out and "先试音" in excerpt_out

    # Guardrails: wrong review_version & theory KB with edition='confirmed'
    assert "过期或已撤回" in ro_tools["get_chunk_context"](
        kb="primary", doc_id=conf_doc_id, chunk_index=conf_chunk, edition="confirmed", review_version="wrong-ver"
    )
    assert "过期或已撤回" in ro_tools["read_document_excerpt"](
        kb="primary", doc_id=conf_doc_id, start_chunk=0, edition="confirmed", review_version="wrong-ver"
    )
    assert "理论文献库没有校对稿版本" in ro_tools["get_chunk_context"](
        kb="theory", doc_id=1, chunk_index=0, edition="confirmed"
    )
    assert "理论文献库没有校对稿版本" in ro_tools["read_document_excerpt"](
        kb="theory", doc_id=1, start_chunk=0, edition="confirmed"
    )

    # Unconfirm revokes confirmed access immediately
    core.handle("unconfirm", scope)
    assert "未检索到" in ro_tools["search_primary"](
        query="青河村", project="Alpha", exact_phrase="青河村", edition="confirmed"
    )
    assert "未检索到" in ro_tools["search_primary"](query="青何村", project="Alpha", exact_phrase="青何村", edition="confirmed")
    assert "青何村" in ro_tools["search_primary"](
        query="青何村", project="Alpha", exact_phrase="青何村", edition="auto"
    )
    assert "没有找到对应的确认校对稿" in ro_tools["get_chunk_context"](
        kb="primary", doc_id=conf_doc_id, chunk_index=conf_chunk, edition="confirmed", review_version=pub_ver
    )
    assert "没有找到对应的确认校对稿" in ro_tools["read_document_excerpt"](
        kb="primary", doc_id=conf_doc_id, start_chunk=0, edition="confirmed", review_version=pub_ver
    )
    assert interview.read_bytes() == raw_bytes


def test_mcp_confirmed_edition_stale_source_guard(mcp_env, monkeypatch):
    engine, core, interview = mcp_env
    ro_tools = _tools(read_only=True, monkeypatch=monkeypatch)

    opened = core.handle("open", {"project": "Alpha", "rel_path": interview.name})
    scope = {"project": "Alpha", "rel_path": interview.name, "version": opened["version"]}
    seg1 = opened["segments"][1]
    core.handle(
        "propose",
        {
            **scope,
            "segment_id": seg1["id"],
            "type": "entity",
            "original": "青何村",
            "suggestion": "青河村",
            "target": "corrected",
            "reason": "村名核对",
        },
    )
    prop = core.handle("open", {"project": "Alpha", "rel_path": interview.name})["proposals"][0]
    core.handle("decide", {**scope, "id": prop["id"], "status": "approved"})
    pub_ver = core.handle("confirm", scope)["published_id"]

    # Confirm index exists first
    listed1 = json.loads(ro_tools["list_primary_sources"](project="Alpha"))
    doc_a1 = next(d for d in listed1["documents"] if d["relative_path"] == interview.name)
    old_conf_doc_id = doc_a1["confirmed_doc_id"]

    # Modify source file on disk and re-sync primary KB
    interview.write_text("说话人 2 00:01:10\n修改后的新原件正文，青江村试点。\n", encoding="utf-8")
    assert not engine.sync_primary().errors

    # Obsolete confirmed text MUST NOT be returned; synced replacement shows stale notice
    assert "未检索到" in ro_tools["search_primary"](
        query="青河村", project="Alpha", exact_phrase="青河村", edition="confirmed"
    )
    assert "未检索到" in ro_tools["search_primary"](query="青江村", project="Alpha", exact_phrase="青江村", edition="confirmed")
    fresh = ro_tools["search_primary"](
        query="青江村", project="Alpha", exact_phrase="青江村", edition="auto"
    )
    assert "青江村" in fresh and "原件已更新，旧校对稿待重新核对" in fresh

    # list_primary_sources flags confirmed_stale and disables has_confirmed_edition
    listed2 = json.loads(ro_tools["list_primary_sources"](project="Alpha"))
    doc_a2 = next(d for d in listed2["documents"] if d["relative_path"] == interview.name)
    assert doc_a2["has_confirmed_edition"] is False
    assert doc_a2["confirmed_stale"] is True

    # Direct context/excerpt reads on the stale confirmed doc_id fail cleanly
    assert "已撤回或原件已变更" in ro_tools["get_chunk_context"](
        kb="primary", doc_id=old_conf_doc_id, chunk_index=0, edition="confirmed", review_version=pub_ver
    )
    assert "已撤回或原件已变更" in ro_tools["read_document_excerpt"](
        kb="primary", doc_id=old_conf_doc_id, start_chunk=0, edition="confirmed", review_version=pub_ver
    )


def test_default_full_mcp_unlocked_research_tools(mcp_env, monkeypatch, tmp_path):
    engine, core, interview = mcp_env
    full_tools = _tools(read_only=False, monkeypatch=monkeypatch)

    opened = core.handle("open", {"project": "Alpha", "rel_path": interview.name})
    scope = {"project": "Alpha", "rel_path": interview.name, "version": opened["version"]}
    seg1 = opened["segments"][1]
    core.handle(
        "propose",
        {
            **scope,
            "segment_id": seg1["id"],
            "type": "entity",
            "original": "青何村",
            "suggestion": "青河村",
            "target": "corrected",
            "reason": "村名核对",
        },
    )
    for prop in core.handle("open", {"project": "Alpha", "rel_path": interview.name})["proposals"]:
        core.handle("decide", {**scope, "id": prop["id"], "status": "approved"})
    core.handle("confirm", scope)

    res_excl = full_tools["search_primary"](
        queries=["修渠", "水闸"],
        project="Alpha",
        exclude_doc_filter="访谈A",
        mode="keyword",
        rerank=False,
        group_by_source=True,
    )
    assert "笔记B.txt" in res_excl and "访谈A.txt" not in res_excl

    outline = json.loads(
        full_tools["get_document_outline"](kb="primary", project="Alpha", relative_path="访谈A.txt")
    )
    assert outline["document"]["edition"] == "confirmed"

    vq = json.loads(
        full_tools["verify_quotes"](
            project="Alpha",
            quotes=[{"quote": "我们青河村去年开始修渠", "relative_path": "访谈A.txt"}],
        )
    )
    assert vq["verified"] == 1

    added_gap = json.loads(
        full_tools["add_kb_gap"](kb="primary", project="Alpha", title="补查修渠账册")
    )
    gap_id = added_gap["item"]["id"]
    upd_gap = json.loads(full_tools["update_kb_gap"](gap_id=gap_id, status="done", note="已补齐"))
    assert upd_gap["ok"] is True and upd_gap["item"]["status"] == "done"

    saved = json.loads(
        full_tools["save_research_entry"](
            project="Alpha",
            kind="checkpoint",
            request_id="full_mcp_cp1",
            data={"title": "阶段交接", "statement": "已完成初轮核验"},
        )
    )
    assert saved["submitted_as"] == "ai_proposed" and saved["notebook_id"]
    brief = json.loads(full_tools["get_research_brief"](project="Alpha"))
    assert any(e["title"] == "阶段交接" for e in brief["entries"])

    md = tmp_path / "case_draft.md"
    md.write_text("受访者原话：“我们青河村去年开始修渠”。\n", encoding="utf-8")
    audit = json.loads(
        full_tools["audit_manuscript_citations"](
            file_path=str(md), project="Alpha", section="quotes"
        )
    )
    assert audit["quotes"][0]["status"] == "kb_exact_match"
    assert audit["quotes"][0]["source_match"] is True
