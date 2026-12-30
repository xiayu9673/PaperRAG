"""Literal mode on existing MCP tools. Only isolated, synthetic libraries."""
from __future__ import annotations

import inspect
import json
from contextlib import closing

import pytest

from paper_rag import mcp_server
from paper_rag.config import RagConfig
from paper_rag.embedder import LocalEmbedder
from paper_rag.reranker import LocalReranker
from paper_rag.research.reading import size
from tests.test_backup import library as library
from tests.test_evidence_workbench import Studio
from tests.test_mcp_confirmed_edition import mcp_env as mcp_env
from tests.test_rag_pipeline import _write_test_config
from tests.test_research_notebook import connection
from tests.test_review_pipeline import make_engine


def _registry(project=None):
    return {t.name: t.fn for t in mcp_server.create_server(project)._tool_manager.list_tools()}


def _forbidden(*args, **kwargs):
    pytest.fail("Model loading, ranked search, or an unrelated library was accessed")


def _call(fn, **kwargs):
    raw = fn(mode="literal", **kwargs)
    assert len(raw.encode()) <= kwargs.get("max_bytes", 8192)
    data = json.loads(raw)
    assert data.get("mode") == "literal", data
    return data


def test_cold_start_no_model_or_primary_dependency(tmp_path, monkeypatch):
    cfg = _write_test_config(tmp_path)
    with closing(make_engine(cfg)) as engine:
        target = engine.config.theory_dir / "档案"
        target.mkdir()
        (target / "轮值.md").write_bytes(("轮值 ＱＡ-7，完成。\n" * 14).encode())
        assert not engine.config.resolve_primary_projects()
        assert not engine.sync_theory().errors
    monkeypatch.setenv("PAPER_RAG_CONFIG", str(cfg))
    monkeypatch.setenv("PAPER_RAG_MCP_READ_ONLY", "1")
    monkeypatch.delenv("PAPER_RAG_LOCKED_PROJECT", raising=False)
    monkeypatch.setattr(mcp_server, "_engine", None)
    monkeypatch.setattr(mcp_server, "_review_bundle", None)
    monkeypatch.setattr(LocalEmbedder, "_ensure_loaded", _forbidden)
    monkeypatch.setattr(LocalReranker, "_ensure_loaded", _forbidden)
    try:
        tools = _registry()
        # Reject missing projects before touching any library.
        for project in (None, "  "):
            error = json.loads(tools["search_primary"](mode="literal", project=project, query="轮值"))
            assert error["ok"] is False and "project" in error["error"]
        assert mcp_server._engine is None
        with monkeypatch.context() as guard:
            guard.setattr(RagConfig, "resolve_primary_projects", _forbidden)
            result = _call(tools["search_theory"], query="qa-7,", topic="档案", normalized=True)
            assert result["total"] == 14 and result["hits"][0]["text"] == "ＱＡ-7，"
            assert not mcp_server._review_bundle
        engine = mcp_server.get_engine()
        project = engine.config.primary_dir / "甲"
        project.mkdir()
        # Even an empty project may set up the review index, never the ONNX models.
        assert not _call(tools["search_primary"], project="甲", query="轮值")["total"]
        assert not _call(_registry("甲")["search_primary"], query="轮值")["total"]
        assert not engine.embedder.is_loaded and not engine.reranker.is_loaded
    finally:
        if mcp_server._review_bundle:
            mcp_server._review_bundle[2].close()
        if mcp_server._engine:
            mcp_server._engine.close()


@pytest.mark.parametrize("readonly", [True, False])
def test_search_modes_preserve_registry_and_default_ranking(mcp_env, monkeypatch, readonly):
    engine, _, _ = mcp_env
    monkeypatch.setenv("PAPER_RAG_MCP_READ_ONLY", "1" if readonly else "0")
    other = engine.config.primary_dir / "Beta"
    other.mkdir()
    (other / "访谈A.txt").write_bytes("修渠。其他项目机密。".encode())
    (engine.config.theory_dir / "理论.md").write_bytes(("档案明细\n" * 30).encode())
    assert not engine.sync_theory().errors and not engine.sync_primary().errors
    general, locked = _registry(), _registry("Alpha")
    assert len(general) == (16 if readonly else 20)
    assert list(general)[:2] == ["search_theory", "search_primary"]
    assert list(locked)[6:8] == ["search_primary", "search_theory"]
    for tools in (general, locked):
        assert not any("literal" in tool for tool in tools)
        for key in ("search_primary", "search_theory"):
            assert inspect.signature(tools[key]).parameters["mode"].default == "hybrid"
        params = dict(query="修渠", project="Alpha")
        assert tools["search_primary"](**params) == tools["search_primary"](**params, mode="hybrid")
    monkeypatch.setattr(engine, "search_primary", _forbidden)
    monkeypatch.setattr(engine, "search_theory", _forbidden)
    monkeypatch.setattr(engine.embedder, "embed_documents", _forbidden)
    monkeypatch.setattr(engine.embedder, "embed_query", _forbidden)
    monkeypatch.setattr(engine.reranker, "score", _forbidden)
    for tools in (general, locked):
        args = dict(project="Alpha") if tools is general else {}
        data = _call(tools["search_primary"], query="修渠", **args)
        assert data["total"] == 2 and data["files"] == 1 and "其他项目" not in str(data)
        opts = dict(query="档案", max_bytes=1024, doc_filter="理论")
        first = _call(tools["search_theory"], **opts)
        assert first["total"] == 30 and first["next_cursor"]
        second = _call(tools["search_theory"], **opts, cursor=first["next_cursor"])
        assert second["offset"] == len(first["hits"]) and first["hits"] != second["hits"]
    denied = json.loads(locked["search_primary"](mode="literal", query="修渠", project="Beta"))
    assert denied["ok"] is False and "hits" not in denied


def test_published_speaker_time_and_no_implicit_filter_loss(mcp_env, monkeypatch):
    engine, core, path = mcp_env
    ref = dict(project="Alpha", rel_path=path.name)
    opened = core.handle("open", ref)
    core.handle("confirm", dict(ref, version=opened["version"]))
    index = mcp_server.get_review_bundle()[1]
    index.refresh("Alpha", path.name)
    monkeypatch.setattr(index, "refresh", _forbidden)
    monkeypatch.setattr(engine.embedder, "embed_documents", _forbidden)
    for locked in (False, True):
        tools = _registry("Alpha" if locked else None)
        fn = tools["search_primary"]
        args = dict(query="修渠", project="Alpha", edition="confirmed", doc_filter="访谈",
                    speaker="说话人 2", start_time="01:10", end_time="00:01:30")
        hit, = _call(fn, **args)["hits"]
        assert hit["time"] == "00:01:10" and hit["speaker"] == "说话人 2"
        assert hit["edition"] == "confirmed" and "资金" not in hit["context"]
        for key, value in [
            ("queries", ["其他"]), ("top_k", 1), ("exact_phrase", "交叉过滤"),
            ("exclude_doc_filter", "访谈"), ("tag", "阶段"), ("clean_status", "verified"),
            ("source_tier", "policy"), ("use_glossary_aliases", True),
            ("group_by_source", not locked), ("detail", "full"), ("rerank", True),
        ]:
            invalid = json.loads(fn(mode="literal", **args, **{key: value}))
            assert invalid["ok"] is False and key in invalid["error"] and "hits" not in invalid
        for options in (dict(start_time="01:00"), dict(normalized=True), dict(end_time="01:00")):
            invalid = json.loads(fn(query="修渠", project="Alpha", mode="keyword", **options))
            assert invalid["ok"] is False and "literal" in invalid["error"]
        invalid = json.loads(tools["search_theory"](query="档案", mode="literal", tag="阶段"))
        assert invalid["ok"] is False and "tag" in invalid["error"]


def test_authorized_bridge_only_receipts_for_material_actually_returned(library, monkeypatch):
    engine, client, _ = library
    phrase = "仅供测试的独立记录。" * 3
    body = ("前" * 40 + phrase + "后" * 40 + "\n") * 6
    root = engine.config.primary_dir / "Alpha"
    (root / "乙.txt").write_bytes(body.encode())
    assert not engine.sync_primary().errors
    monkeypatch.setattr(engine, "search_primary", _forbidden)
    monkeypatch.setattr(engine, "search_theory", _forbidden)
    studio = Studio(client, engine.config)
    book = studio.call("research/create", title="查全核对")["id"]
    call = connection(client, studio, book)
    options = dict(mode="literal", query=phrase, max_bytes=1024)
    first = call("search_primary", **options)
    assert first["total"] == 6 and first["next_cursor"] and size(first) <= 1024
    hit, = first["hits"]
    assert hit["context"] == phrase and hit["context_start"] == hit["start"] == 40
    next_page = call("search_primary", mode="literal", query=phrase, cursor=first["next_cursor"],
                     max_bytes=1600)
    assert size(next_page) <= 1600 and next_page["hits"][0]["context_start"] < next_page["hits"][0]["start"]
    for page in (first, next_page):
        db = engine.studio_store
        with db._lock:
            row = db._conn.execute("SELECT payload FROM research_entries WHERE kind='delivery' AND id=?",
                                   (page["delivery_id"],)).fetchone()
        assert phrase not in row[0] and "前前" not in row[0]
        locations = json.loads(row[0])["locations"]
        for loc, delivered in zip(locations, page["hits"], strict=True):
            assert loc["offset"] == delivered["context_start"]
            assert loc["length"] == len(delivered["context"])
            assert body[loc["offset"]:loc["offset"] + loc["length"]] == delivered["context"]
            assert loc["start"] == delivered["start"] and loc["end"] == delivered["end"]
    assert call("search_primary", **options)["delivery_id"] == first["delivery_id"]
    assert call("get_research_brief")["delivery_count"] == 2
    assert call("search_theory", mode="literal", query="水渠档案")["hits"][0]["page_check"]
    readonly = connection(client, studio, book, submit=False, readonly=True)
    assert not call("search_primary", **options)["authorized"]
    page = readonly("search_primary", **options)
    assert "delivery_id" not in page and page["hits"] and page["next_cursor"]
    assert readonly("get_research_brief")["delivery_count"] == 3
    studio.call("research/revoke")
    denied = readonly("search_primary", **options, cursor=page["next_cursor"])
    assert not denied["authorized"] and "hits" not in denied
