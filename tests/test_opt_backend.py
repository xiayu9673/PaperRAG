"""Unit and integration tests for OPT-01 ~ OPT-03 backend optimizations."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import sqlite3
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import pymupdf
import pytest
from starlette.testclient import TestClient

import paper_rag.indexer as indexer_mod
import paper_rag.mcp_server as mcp_mod
from paper_rag.cleaning import (
    CleaningProposal,
    CleaningScopeBoundary,
    CleaningWorkbenchService,
    validate_cleaning_rule,
    validate_proposal_status,
)
from paper_rag.config import add_mounted_primary_project, load_config
from paper_rag.indexer import DualKnowledgeEngine, _extract_batch_tail_overlap
from paper_rag.parsers import ParsedBlock, PdfBatchResult
from paper_rag.store import SearchHit
from paper_rag.studio_db import StudioStore
from paper_rag.web_server import create_app


class _TestEmbedder:
    """Fast deterministic local embedder for offline tests."""

    def __init__(self, dim: int = 32, model_name: str = "test-hash-embedder") -> None:
        self.dim = dim
        self.model_name = model_name
        self.is_loaded = True

    def _encode_one(self, text: str) -> np.ndarray:
        vec = np.zeros(self.dim, dtype=np.float32)
        for token in (text or "").lower().split():
            h = int(hashlib.sha256(token.encode("utf-8")).hexdigest()[:8], 16)
            vec[h % self.dim] += 1.0
        if not np.any(vec):
            vec[0] = 1.0
        norm = float(np.linalg.norm(vec))
        return vec / norm if norm > 0 else vec

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        return np.vstack([self._encode_one(t) for t in texts]).astype(np.float32)

    def embed_query(self, text: str) -> np.ndarray:
        return self._encode_one(text)


class _TestReranker:
    model_name = "test-reranker"
    is_loaded = False

    def score(self, query: str, documents: list[str]) -> list[float]:
        return [float(len(d)) * 0.001 for d in documents]


def _write_test_config(
    tmp_path: Path,
    *,
    long_pdf_threshold_pages: int = 50,
    pdf_batch_pages: int = 30,
    theory_chunk_size: int = 750,
    theory_chunk_overlap: int = 120,
) -> Path:
    kb = tmp_path / "kb"
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        f"""
[paths]
theory_dir = "{(kb / 'theory').as_posix()}"
primary_dir = "{(kb / 'primary').as_posix()}"
index_dir = "{(kb / '.index').as_posix()}"
model_cache_dir = "{(kb / '.cache').as_posix()}"

[embedding]
model_name = "test-hash-embedder"
idle_unload_seconds = 300

[reranker]
enabled = false
model_name = "test-reranker"
idle_unload_seconds = 300

[chunking.theory]
chunk_size = {theory_chunk_size}
chunk_overlap = {theory_chunk_overlap}

[chunking.primary]
chunk_size = 550
chunk_overlap = 100

[parsing]
long_pdf_threshold_pages = {long_pdf_threshold_pages}
pdf_batch_pages = {pdf_batch_pages}
""".strip()
        + "\n",
        encoding="utf-8",
    )
    return cfg_path


def _create_pdf(path: Path, pages: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        if text:
            page.insert_text((72, 72), text, fontname="china-s", fontsize=11)
    doc.save(str(path))
    doc.close()


# ============================================================================
# OPT-01: Incremental sync `metadata_probed` & long PDF cross-batch continuity
# ============================================================================


def test_opt01_metadata_probed_migration_skip_and_hash_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Safe BEGIN IMMEDIATE migration on a legacy studio.db missing metadata_probed
    legacy_db = tmp_path / "legacy_studio.db"
    conn = sqlite3.connect(str(legacy_db))
    conn.execute(
        """
        CREATE TABLE doc_annotations (
            kb TEXT NOT NULL,
            project TEXT NOT NULL DEFAULT '',
            relative_path TEXT NOT NULL,
            year_or_date TEXT NOT NULL DEFAULT '',
            author_or_role TEXT NOT NULL DEFAULT '',
            tags_json TEXT NOT NULL DEFAULT '[]',
            read_status TEXT NOT NULL DEFAULT 'unread',
            clean_status TEXT NOT NULL DEFAULT 'raw',
            note TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL,
            PRIMARY KEY (kb, project, relative_path)
        )
        """
    )
    conn.execute(
        """
        INSERT INTO doc_annotations(kb, project, relative_path, note, updated_at)
        VALUES ('theory', '', 'old.pdf', '旧批注', '2025-01-01T00:00:00Z')
        """
    )
    conn.commit()
    conn.close()

    studio = StudioStore(legacy_db)
    try:
        cols = {
            str(r["name"])
            for r in studio._conn.execute("PRAGMA table_info(doc_annotations)").fetchall()
        }
        assert "metadata_probed" in cols
        ann = studio.get_annotation("theory", "old.pdf", "")
        assert ann["note"] == "旧批注"
        assert ann["metadata_probed"] is False
    finally:
        studio.close()

    # 2. Avoid repeated PDF opens on empty incremental syncs, and reset flag on file_hash change
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    pdf_path = cfg.theory_dir / "无元数据文档.pdf"
    _create_pdf(pdf_path, ["正文内容没有任何作者署名或出版年份信息。"])

    proj_dir = cfg.primary_dir / "case_a"
    proj_dir.mkdir(parents=True, exist_ok=True)
    primary_pdf = proj_dir / "无元数据访谈.pdf"
    _create_pdf(primary_pdf, ["这是一段没有作者与年份标签的田野记录。"])

    probe_calls: list[Path] = []
    real_probe = indexer_mod.extract_file_front_metadata

    def _counting_probe(p: Path) -> dict[str, str]:
        probe_calls.append(p)
        return real_probe(p)

    monkeypatch.setattr(indexer_mod, "extract_file_front_metadata", _counting_probe)

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=_TestEmbedder(),
        reranker=_TestReranker(),
    )
    try:
        # Initial sync adds both files (full parse runs, backfill not invoked on dirty files)
        r1 = engine.sync_theory()
        assert r1.added == ["无元数据文档.pdf"]
        p1 = engine.sync_primary(project="case_a")
        assert p1.added == ["case_a/无元数据访谈.pdf"]
        assert len(probe_calls) == 0

        # Empty incremental sync #1: probes once and persists metadata_probed=True
        r2 = engine.sync_theory()
        assert r2.skipped == 1
        assert len(probe_calls) == 1
        assert engine.studio_store.get_annotation("theory", "无元数据文档.pdf")["metadata_probed"] is True

        p2 = engine.sync_primary(project="case_a")
        assert p2.skipped == 1
        assert len(probe_calls) == 2
        assert (
            engine.studio_store.get_annotation("primary", "无元数据访谈.pdf", "case_a")[
                "metadata_probed"
            ]
            is True
        )

        # Empty incremental sync #2 & #3: ZERO calls to extract_file_front_metadata
        r3 = engine.sync_theory()
        r4 = engine.sync_theory()
        p3 = engine.sync_primary(project="case_a")
        assert r3.skipped == 1 and r4.skipped == 1 and p3.skipped == 1
        assert len(probe_calls) == 2

        # Modify PDF content -> file_hash changes -> re-sync clears metadata_probed
        _create_pdf(pdf_path, ["修订版正文内容仍然没有作者署名或出版年份，但哈希已变。"])
        r5 = engine.sync_theory()
        assert r5.updated == ["无元数据文档.pdf"]
        assert (
            engine.studio_store.get_annotation("theory", "无元数据文档.pdf")["metadata_probed"]
            is False
        )

        # Next empty sync probes once again and re-marks metadata_probed=True
        r6 = engine.sync_theory()
        assert r6.skipped == 1
        assert len(probe_calls) == 3
        assert (
            engine.studio_store.get_annotation("theory", "无元数据文档.pdf")["metadata_probed"]
            is True
        )

        # Subsequent empty sync skips probing again
        r7 = engine.sync_theory()
        assert r7.skipped == 1
        assert len(probe_calls) == 3
    finally:
        engine.close()


def test_opt01_long_pdf_cross_batch_section_and_tail_overlap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Unit test for tail overlap boundary helper
    cjk_text = "第一句完整结束。第二句依然完整。第三句在页尾被截断了一半尚未收尾"
    tail = _extract_batch_tail_overlap(cjk_text, 25)
    assert "第三句在页尾被截断了一半尚未收尾" in tail
    assert not tail.startswith("。")

    eng_text = "alpha beta gamma delta epsilon zeta eta theta iota kappa"
    eng_tail = _extract_batch_tail_overlap(eng_text, 22)
    assert eng_tail.endswith("iota kappa")
    assert not eng_tail.startswith("silon")  # did not slice mid-word

    cfg_path = _write_test_config(
        tmp_path,
        long_pdf_threshold_pages=3,
        pdf_batch_pages=2,
        theory_chunk_size=180,
        theory_chunk_overlap=60,
    )
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    pdf_path = cfg.theory_dir / "long_continuity.pdf"
    _create_pdf(pdf_path, ["p1", "p2", "p3", "p4", "p5", "p6"])

    # Simulate 3 batches:
    # - Batch 1 (p.1-2) ends inside section "第三章 组织韧性" with a mid-sentence boundary tail
    # - Batch 2 (p.3-4) starts with empty section="" and continues that exact sentence
    # - Batch 3 (p.5-6) is empty (scanned) followed by Batch 4 (p.7-8) with empty section=""
    fake_batches = [
        PdfBatchResult(
            source_path=pdf_path,
            batch_index=1,
            total_batches=4,
            page_start=1,
            page_end=2,
            page_count=8,
            title="长专著跨批衔接测试",
            author="测试作者",
            blocks=[
                ParsedBlock(
                    text="前文铺垫段落，用来填满第一批前部切片。" * 5,
                    section="第三章 组织韧性",
                    page_start=1,
                    page_end=1,
                ),
                ParsedBlock(
                    text="第一批尾部边界句前半段：基层协同治理在资源紧约束下呈现出",
                    section="第三章 组织韧性",
                    page_start=2,
                    page_end=2,
                ),
            ],
        ),
        PdfBatchResult(
            source_path=pdf_path,
            batch_index=2,
            total_batches=4,
            page_start=3,
            page_end=4,
            page_count=8,
            title="长专著跨批衔接测试",
            author="测试作者",
            blocks=[
                ParsedBlock(
                    text="显著的弹性吸纳与跨部门整合特征。第二批新增独立分析段落。" * 3,
                    section="",  # intentionally empty to verify cross-batch inheritance
                    page_start=3,
                    page_end=3,
                ),
            ],
        ),
        PdfBatchResult(
            source_path=pdf_path,
            batch_index=3,
            total_batches=4,
            page_start=5,
            page_end=6,
            page_count=8,
            title="长专著跨批衔接测试",
            author="测试作者",
            blocks=[],  # scanned/empty batch
            scanned_pages=2,
        ),
        PdfBatchResult(
            source_path=pdf_path,
            batch_index=4,
            total_batches=4,
            page_start=7,
            page_end=8,
            page_count=8,
            title="长专著跨批衔接测试",
            author="测试作者",
            blocks=[
                ParsedBlock(
                    text="第七页结语正文：跨过空白扫描批次后仍应保持上一章节归属，但不应拼接过时尾段。",
                    section="",
                    page_start=7,
                    page_end=7,
                ),
            ],
        ),
    ]

    monkeypatch.setattr(indexer_mod, "get_pdf_page_count", lambda _p: 8)
    monkeypatch.setattr(indexer_mod, "iter_pdf_page_batches", lambda _p, batch_pages=30: iter(fake_batches))

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=_TestEmbedder(),
        reranker=_TestReranker(),
    )
    try:
        rep = engine.sync_theory()
        assert rep.added == ["long_continuity.pdf"]
        docs = engine.theory_store.list_documents()
        assert len(docs) == 1
        excerpt = engine.theory_store.read_document_excerpt(
            doc_id=docs[0]["doc_id"], start_chunk=0, limit=30
        )
        assert excerpt is not None
        chunks = excerpt["chunks"]
        # Contiguous chunk indices
        assert [c["chunk_index"] for c in chunks] == list(range(len(chunks)))

        # Batch 2 chunk bridges Batch 1's tail sentence AND inherits "第三章 组织韧性"
        b2_chunks = [c for c in chunks if "显著的弹性吸纳" in c["content"]]
        assert len(b2_chunks) >= 1
        assert b2_chunks[0]["section"] == "第三章 组织韧性"
        assert "基层协同治理在资源紧约束下呈现出" in b2_chunks[0]["content"]

        # No pure duplicate carry-only chunk emitted right before Batch 2
        tail_only = [
            c
            for c in chunks
            if c["content"].strip() == "第一批尾部边界句前半段：基层协同治理在资源紧约束下呈现出"
        ]
        assert len(tail_only) <= 1

        # Batch 4 (after empty scanned Batch 3) still inherits section, without stale text overlap
        b4_chunks = [c for c in chunks if "第七页结语正文" in c["content"]]
        assert len(b4_chunks) == 1
        assert b4_chunks[0]["section"] == "第三章 组织韧性"
        assert "显著的弹性吸纳" not in b4_chunks[0]["content"]
    finally:
        engine.close()


# ============================================================================
# OPT-02: Dynamic fences, MCP pagination, dimension mismatch, cleaning bounds
# ============================================================================


def test_opt02_mcp_dynamic_code_fence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert mcp_mod._markdown_fence("普通正文") == "```"
    assert mcp_mod._markdown_fence("包含 `行内代码` 和 ``双反引号``") == "```"
    assert mcp_mod._markdown_fence("```python\nprint(1)\n```") == "````"
    assert mcp_mod._markdown_fence("````md\n```text\nhi\n```\n````") == "`````"

    hit = SearchHit(
        kb="theory",
        chunk_id=1,
        doc_id=1,
        chunk_index=0,
        title="含代码块文献",
        author="作者",
        source_path="/tmp/code.md",
        relative_path="code.md",
        topic="01_核心理论",
        project="",
        sub_kb="01_核心理论",
        section="方法",
        location="L1-L5",
        content="正文示例：\n```python\nprint('hello')\n```\n结束。",
        score=0.5,
        vector_score=0.8,
        bm25_rank=1,
        vector_rank=1,
    )
    formatted = mcp_mod._format_hits([hit], kb="theory")
    assert "````text\n正文示例：" in formatted
    assert "\n````\n" in formatted

    # End-to-end check on get_chunk_context and read_document_excerpt
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    (cfg.theory_dir / "fenced.md").write_text(
        "# 围栏测试\n\n````markdown\n```text\n内部代码块\n```\n````\n",
        encoding="utf-8",
    )
    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=_TestEmbedder(),
        reranker=_TestReranker(),
    )
    try:
        engine.sync_theory()
        docs = engine.theory_store.list_documents()
        doc_id = docs[0]["doc_id"]

        monkeypatch.setattr(mcp_mod, "get_engine", lambda: engine)
        server = mcp_mod.create_server()

        async def _call_tool(name: str, args: dict[str, Any]) -> str:
            res = await server.call_tool(name, args)
            if hasattr(res, "content"):
                return res.content[0].text
            blocks = res[0] if isinstance(res, tuple) else res
            return blocks[0].text

        ctx_out = asyncio.run(
            _call_tool("get_chunk_context", {"kb": "theory", "doc_id": doc_id, "chunk_index": 0})
        )
        assert "`````text" in ctx_out
        assert "\n`````\n" in ctx_out

        ex_out = asyncio.run(
            _call_tool(
                "read_document_excerpt",
                {"kb": "theory", "doc_id": doc_id, "start_chunk": 0, "limit": 5},
            )
        )
        assert "`````text" in ex_out
        assert "\n`````\n" in ex_out
    finally:
        engine.close()


def test_opt02_mcp_list_sources_pagination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    for i in range(1, 6):
        (cfg.theory_dir / f"doc_{i:02d}.md").write_text(
            f"# 理论文献 {i}\n\n这是第 {i} 篇理论文献正文。", encoding="utf-8"
        )
    proj_dir = cfg.primary_dir / "proj_x"
    proj_dir.mkdir(parents=True, exist_ok=True)
    for i in range(1, 6):
        (proj_dir / f"interview_{i:02d}.md").write_text(
            f"受访者A{i}：这是第 {i} 份访谈记录。", encoding="utf-8"
        )

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=_TestEmbedder(),
        reranker=_TestReranker(),
    )
    try:
        engine.sync_theory()
        engine.sync_primary(project="proj_x")

        monkeypatch.setattr(mcp_mod, "get_engine", lambda: engine)
        server = mcp_mod.create_server()

        async def _call_json(name: str, args: dict[str, Any]) -> dict[str, Any]:
            res = await server.call_tool(name, args)
            if hasattr(res, "content"):
                return json.loads(res.content[0].text)
            blocks = res[0] if isinstance(res, tuple) else res
            return json.loads(blocks[0].text)

        # Default backward-compatible call (no limit/offset)
        t_all = asyncio.run(_call_json("list_theory_sources", {}))
        assert t_all["kb"] == "theory"
        assert t_all["count"] == 5
        assert t_all["total_count"] == 5
        assert t_all["offset"] == 0
        assert t_all["limit"] == 100
        assert t_all["has_more"] is False
        assert t_all["next_offset"] is None
        assert t_all["range"] == "1-5/5"
        assert "1-5" in t_all["range_note"] and "5" in t_all["range_note"]
        assert len(t_all["documents"]) == 5

        # Paginated theory slice
        t_p1 = asyncio.run(_call_json("list_theory_sources", {"limit": 2, "offset": 0}))
        assert t_p1["count"] == 2
        assert t_p1["total_count"] == 5
        assert t_p1["has_more"] is True
        assert t_p1["next_offset"] == 2
        assert t_p1["range"] == "1-2/5"
        assert [d["relative_path"] for d in t_p1["documents"]] == ["doc_01.md", "doc_02.md"]

        t_p3 = asyncio.run(_call_json("list_theory_sources", {"limit": 2, "offset": 4}))
        assert t_p3["count"] == 1
        assert t_p3["total_count"] == 5
        assert t_p3["has_more"] is False
        assert t_p3["next_offset"] is None
        assert t_p3["range"] == "5-5/5"
        assert [d["relative_path"] for d in t_p3["documents"]] == ["doc_05.md"]

        t_oob = asyncio.run(_call_json("list_theory_sources", {"limit": 2, "offset": 10}))
        assert t_oob["count"] == 0
        assert t_oob["total_count"] == 5
        assert t_oob["has_more"] is False
        assert t_oob["range"] == "0-0/5"

        # Invalid pagination args return structured error
        bad_off = asyncio.run(_call_json("list_theory_sources", {"offset": -1}))
        assert bad_off["ok"] is False
        bad_lim = asyncio.run(_call_json("list_theory_sources", {"limit": 0}))
        assert bad_lim["ok"] is False

        # Primary sources pagination
        p_page = asyncio.run(
            _call_json("list_primary_sources", {"project": "proj_x", "limit": 2, "offset": 1})
        )
        assert p_page["kb"] == "primary"
        assert p_page["count"] == 2
        assert p_page["total_count"] == 5
        assert p_page["has_more"] is True
        assert p_page["next_offset"] == 3
        assert p_page["range"] == "2-3/5"
        assert [d["relative_path"] for d in p_page["documents"]] == [
            "interview_02.md",
            "interview_03.md",
        ]
    finally:
        engine.close()


def test_opt02_store_dimension_mismatch_warning_and_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    (cfg.theory_dir / "dim_test.md").write_text(
        "# 向量维度测试\n\n制度变迁与组织韧性核心论述。", encoding="utf-8"
    )

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=_TestEmbedder(dim=16, model_name="embed-16d"),
        reranker=_TestReranker(),
    )
    try:
        engine.sync_theory()
        wrong_dim_vec = np.ones(32, dtype=np.float32)

        # mode="semantic": must log warning AND raise clear RuntimeError
        with caplog.at_level(logging.WARNING, logger="paper_rag.store"):
            caplog.clear()
            with pytest.raises(RuntimeError) as exc_info:
                engine.theory_store.search(
                    "制度变迁",
                    mode="semantic",
                    query_vec=wrong_dim_vec,
                )
            err_msg = str(exc_info.value)
            assert "16" in err_msg and "32" in err_msg
            assert "force_reindex=True" in err_msg
            assert any("dimension mismatch" in rec.message for rec in caplog.records)

        # mode="hybrid": logs warning and degrades to BM25 lexical leg instead of silent empty failure
        with caplog.at_level(logging.WARNING, logger="paper_rag.store"):
            caplog.clear()
            hits = engine.theory_store.search(
                "制度变迁",
                mode="hybrid",
                query_vec=wrong_dim_vec,
            )
            assert any("dimension mismatch" in rec.message for rec in caplog.records)
            assert len(hits) == 1
            assert "制度变迁" in hits[0].content
            assert hits[0].vector_score is None
            assert hits[0].bm25_rank == 1
    finally:
        engine.close()


def test_opt02_cleaning_protocol_and_proposal_validation(tmp_path: Path) -> None:
    studio = StudioStore(tmp_path / "studio.db")
    svc = CleaningWorkbenchService(studio)
    try:
        # 1. Valid proposal succeeds
        valid = CleaningProposal(
            project="proj_a",
            relative_path="01_访谈转录/a.md",
            proposal_type="asr_entity",
            line_start=5,
            line_end=8,
            original_text="小古成村",
            proposed_text="小古城村",
            rationale="ASR 同音字修正",
            confidence=0.92,
        )
        assert valid.status == "pending"

        # 2. Invalid proposal fields / out-of-bounds ranges raise ValueError
        with pytest.raises(ValueError):
            CleaningProposal("", "a.md", "asr_entity", 1, 2, "原", "改", "因", 0.5)
        with pytest.raises(ValueError):
            CleaningProposal("p", "  ", "asr_entity", 1, 2, "原", "改", "因", 0.5)
        with pytest.raises(ValueError):
            CleaningProposal("p", "a.md", "bad_kind", 1, 2, "原", "改", "因", 0.5)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            CleaningProposal("p", "a.md", "asr_entity", 0, 2, "原", "改", "因", 0.5)
        with pytest.raises(ValueError):
            CleaningProposal("p", "a.md", "asr_entity", 10, 5, "原", "改", "因", 0.5)
        with pytest.raises(ValueError):
            CleaningProposal("p", "a.md", "asr_entity", True, 5, "原", "改", "因", 0.5)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            CleaningProposal("p", "a.md", "asr_entity", 1, 2, "   ", "改", "因", 0.5)
        with pytest.raises(ValueError):
            CleaningProposal("p", "a.md", "asr_entity", 1, 2, "原", "改", "因", -0.1)
        with pytest.raises(ValueError):
            CleaningProposal("p", "a.md", "asr_entity", 1, 2, "原", "改", "因", 1.5)
        with pytest.raises(ValueError):
            CleaningProposal("p", "a.md", "asr_entity", 1, 2, "原", "改", "因", float("nan"))
        with pytest.raises(ValueError):
            CleaningProposal("p", "a.md", "asr_entity", 1, 2, "原", "改", "因", 0.5, status="archived")  # type: ignore[arg-type]

        # 3. Rule & status validation
        rule = svc.validate_rule(
            project="proj_a",
            rule_type="entity_glossary",
            source_pattern="小古成村",
            canonical_value="小古城村",
        )
        assert rule["source_pattern"] == "小古成村"
        with pytest.raises(ValueError):
            validate_cleaning_rule(project="", rule_type="entity_glossary", source_pattern="a")
        with pytest.raises(ValueError):
            validate_cleaning_rule(project="p", rule_type="unknown_type", source_pattern="a")
        with pytest.raises(ValueError):
            validate_cleaning_rule(project="p", rule_type="entity_glossary", source_pattern="   ")
        assert validate_proposal_status("approved") == "approved"
        with pytest.raises(ValueError):
            validate_proposal_status("deleted")
        with pytest.raises(ValueError):
            svc.list_proposals(project="proj_a", status="invalid_status")
        assert svc.list_proposals(project="proj_a", status="pending") == []

        # 4. Plugin protocol registration validation
        class _EmptyNamePlugin:
            name = "   "
            supported_kinds = ("asr_entity",)

            def analyze_document(self, **kwargs: Any) -> list[CleaningProposal]:
                return []

        class _BadKindPlugin:
            name = "bad_kind_plugin"
            supported_kinds = ("not_a_kind",)

            def analyze_document(self, **kwargs: Any) -> list[CleaningProposal]:
                return []

        class _NoMethodPlugin:
            name = "no_method_plugin"
            supported_kinds = ("asr_entity",)
            analyze_document = "not_callable"

        class _GoodPlugin:
            name = "asr_glossary_v2"
            supported_kinds = ("asr_entity", "public_fact")

            def analyze_document(
                self,
                *,
                project: str,
                relative_path: str,
                raw_text: str,
                existing_rules: list[dict[str, Any]],
                boundary: CleaningScopeBoundary,
            ) -> list[CleaningProposal]:
                return []

        with pytest.raises(ValueError):
            svc.register_plugin(_EmptyNamePlugin())  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            svc.register_plugin(_BadKindPlugin())  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            svc.register_plugin(_NoMethodPlugin())  # type: ignore[arg-type]

        svc.register_plugin(_GoodPlugin())
        ov = svc.get_workbench_overview()
        assert ov["registered_plugins"] == ["asr_glossary_v2"]
    finally:
        studio.close()


# ============================================================================
# OPT-03: Config fingerprint, early 403 read-only guards, bounded pool, SSE aclosing
# ============================================================================


def test_opt03_reload_config_fingerprint_mtime_ns_and_size(tmp_path: Path) -> None:
    cfg_path = _write_test_config(tmp_path)
    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=_TestEmbedder(),
        reranker=_TestReranker(),
    )
    try:
        assert engine.config.reranker.enabled is False
        orig_st = cfg_path.stat()

        # Case 1: Same exact mtime_ns, different st_size (simulates coarse-mtime same-second edit)
        # Write exact UTF-8 LF bytes so st_size matches len(bytes) identically on Windows and POSIX.
        raw = cfg_path.read_text(encoding="utf-8")
        updated = raw.replace("enabled = false", "enabled = true  # extra_size_bytes")
        updated_bytes = updated.encode("utf-8")
        cfg_path.write_bytes(updated_bytes)
        assert cfg_path.stat().st_size != orig_st.st_size
        os.utime(cfg_path, ns=(orig_st.st_atime_ns, orig_st.st_mtime_ns))

        engine.reload_config_if_changed()
        assert engine.config.reranker.enabled is True

        # Case 2: Same st_size, sub-second mtime_ns bump (same integer second)
        st2 = cfg_path.stat()
        same_size = updated.replace("enabled = true  ", "enabled = false ")
        same_size_bytes = same_size.encode("utf-8")
        assert len(same_size_bytes) == st2.st_size
        cfg_path.write_bytes(same_size_bytes)
        subsec_ns = (st2.st_mtime_ns // 1_000_000_000) * 1_000_000_000 + (
            (st2.st_mtime_ns % 1_000_000_000) + 123_456
        ) % 999_999_999
        if subsec_ns == st2.st_mtime_ns:
            subsec_ns += 1
        os.utime(cfg_path, ns=(st2.st_atime_ns, subsec_ns))

        engine.reload_config_if_changed()
        assert engine.config.reranker.enabled is False
    finally:
        engine.close()


def test_opt03_readonly_mount_early_403_before_body_or_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_path = _write_test_config(tmp_path)
    ext_dir = tmp_path / "external_ro_materials"
    ext_dir.mkdir(parents=True, exist_ok=True)
    ro_pdf = ext_dir / "ro_doc.pdf"
    _create_pdf(ro_pdf, ["外部只读目录内的原始 PDF 文档。"])
    add_mounted_primary_project(cfg_path, "ext_ro", ext_dir)

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=_TestEmbedder(),
        reranker=_TestReranker(),
    )
    app = create_app(engine=engine)
    try:
        with TestClient(app) as client:
            # 1. File write/delete/subkb routes short-circuit 403 BEFORE validating rel_path/sub_kb
            assert (
                client.post(
                    "/api/file/move",
                    json={"kb": "primary", "project": "ext_ro"},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/file/trash",
                    json={"kb": "primary", "project": "ext_ro"},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/subkb/create",
                    json={"kb": "primary", "project": "ext_ro", "sub_kb": "new_sub"},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/subkb/rename",
                    json={"kb": "primary", "project": "ext_ro", "old_sub_kb": "", "new_sub_kb": ""},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/subkb/delete",
                    json={"kb": "primary", "project": "ext_ro", "sub_kb": ""},
                ).status_code
                == 403
            )

            # 2. OCR / OXR short-circuit 403 BEFORE checking rel_path or dpi/batch_pages
            assert (
                client.post(
                    "/api/file/oxr-parse",
                    json={"kb": "primary", "project": "ext_ro", "batch_pages": -1},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/file/local-ocr",
                    json={"kb": "primary", "project": "ext_ro", "dpi": 1},
                ).status_code
                == 403
            )

            # 3. Upload returns 403 (both form fields and query-param early short-circuit)
            up_res = client.post(
                "/api/file/upload",
                data={"kb": "primary", "project": "ext_ro"},
                files={"files": ("new.md", b"# test", "text/markdown")},
            )
            assert up_res.status_code == 403
            assert not (ext_dir / "new.md").exists()

            up_q_res = client.post(
                "/api/file/upload?kb=primary&project=ext_ro",
                content=b"not-even-valid-multipart",
                headers={"content-type": "multipart/form-data; boundary=fake"},
            )
            assert up_q_res.status_code == 403

            # 4. PDF slice-import returns 403 BEFORE creating any mkstemp temp file
            mkstemp_calls = 0
            real_mkstemp = tempfile.mkstemp

            def _guard_mkstemp(*args: Any, **kwargs: Any):
                nonlocal mkstemp_calls
                mkstemp_calls += 1
                return real_mkstemp(*args, **kwargs)

            monkeypatch.setattr(tempfile, "mkstemp", _guard_mkstemp)

            slice_res = client.post(
                "/api/pdf/slice-import",
                data={
                    "kb": "primary",
                    "project": "ext_ro",
                    "page_start": "1",
                    "page_end": "1",
                },
                files={"file": ("big.pdf", b"%PDF-1.4 dummy payload", "application/pdf")},
            )
            assert slice_res.status_code == 403
            assert mkstemp_calls == 0

            slice_json_res = client.post(
                "/api/pdf/slice-import",
                json={"kb": "primary", "project": "ext_ro"},
            )
            assert slice_json_res.status_code == 403

            # 5. RIS import returns 403 BEFORE reading local RIS file or creating temp attachment dir
            ris_json_res = client.post(
                "/api/ris/import",
                json={
                    "kb": "primary",
                    "project": "ext_ro",
                    "local_path": str(tmp_path / "does_not_exist.ris"),
                },
            )
            assert ris_json_res.status_code == 403

            ris_mp_res = client.post(
                "/api/ris/import",
                data={"kb": "primary", "project": "ext_ro"},
                files={"file": ("refs.ris", b"TY  - JOUR\nTI  - Test\nER  -\n", "text/plain")},
            )
            assert ris_mp_res.status_code == 403

            # 6. Clipper import returns 403 BEFORE reading PDF bytes or touching disk
            from tests.clipper_support import clipper_headers

            client.headers.update(clipper_headers())
            clip_mp_res = client.post(
                "/api/clipper/import",
                data={"kb": "primary", "project": "ext_ro", "metadata": "not-json"},
                files={"file": ("clipped.pdf", b"", "application/pdf")},
            )
            assert clip_mp_res.status_code == 403

            clip_json_res = client.post(
                "/api/clipper/import",
                json={
                    "kb": "primary",
                    "project": "ext_ro",
                    "local_downloaded_path": str(tmp_path / "missing.pdf"),
                },
            )
            assert clip_json_res.status_code == 403
    finally:
        engine.close()


def test_opt03_clipper_bounded_executor_and_lifespan_shutdown(tmp_path: Path) -> None:
    cfg_path = _write_test_config(tmp_path)
    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=_TestEmbedder(),
        reranker=_TestReranker(),
    )
    app = create_app(engine=engine)
    executor = app.app.state.clipper_sync_executor
    assert isinstance(executor, ThreadPoolExecutor)
    assert executor._max_workers == 2

    try:
        with TestClient(app) as client:
            from tests.clipper_support import clipper_headers

            client.headers.update(clipper_headers())
            res = client.post(
                "/api/clipper/import",
                json={
                    "kb": "theory",
                    "sub_kb": "01_核心理论",
                    "title": "有界线程池剪藏测试文献",
                    "authors": ["张三"],
                    "year": "2026",
                    "abstract": "验证浏览器剪藏使用有界 ThreadPoolExecutor(max_workers=2) 执行后台同步。",
                    "auto_sync": True,
                    "sync_mode": "background",
                },
            )
            assert res.status_code == 200
            data = res.json()
            assert data["ok"] is True
            assert data["sync_queued"] is True
            tid = data["task_id"]
            assert tid

            # Wait briefly for background sync task to finish
            deadline = time.monotonic() + 5.0
            finished = False
            while time.monotonic() < deadline:
                snap = app.app.state.task_tracker.snapshot()
                if any(r["task_id"] == tid and r["status"] == "done" for r in snap["recent"]):
                    finished = True
                    break
                time.sleep(0.05)
            assert finished

        # Exiting TestClient runs Starlette lifespan shutdown -> executor is shut down
        assert executor._shutdown is True
    finally:
        engine.close()


def test_shutdown_drains_running_import_before_closing_stores(tmp_path, monkeypatch):
    app = create_app(config=load_config(_write_test_config(tmp_path)))
    executor = app.app.state.clipper_sync_executor
    started, draining = threading.Event(), threading.Event()
    shutdown = executor.shutdown
    close = DualKnowledgeEngine.close
    events = []

    def track_shutdown(*args, **kwargs):
        draining.set()
        return shutdown(*args, **kwargs)

    def running_import():
        started.set()
        assert draining.wait(5)
        events.append("import finished")

    def track_close(engine):
        events.append("engine closed")
        close(engine)

    monkeypatch.setattr(executor, "shutdown", track_shutdown)
    monkeypatch.setattr(DualKnowledgeEngine, "close", track_close)
    with TestClient(app):
        job = executor.submit(running_import)
        assert started.wait(5)
    job.result(timeout=5)
    assert events == ["import finished", "engine closed"]


def test_opt03_sse_tasks_stream_aclosing_cleanup(tmp_path: Path) -> None:
    cfg_path = _write_test_config(tmp_path)
    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=_TestEmbedder(),
        reranker=_TestReranker(),
    )
    app = create_app(engine=engine)
    tracker = app.app.state.task_tracker
    try:
        with TestClient(app) as client:
            # 1. `once=1` finishes cleanly and immediately releases subscriber via contextlib.aclosing
            resp = client.get("/api/tasks/stream?once=1")
            assert resp.status_code == 200
            assert resp.text.startswith("data: ")
            assert len(tracker._subscribers) == 0

            # 2. Abrupt client disconnect mid-stream releases subscriber immediately
            with client.stream("GET", "/api/tasks/stream") as stream_resp:
                assert stream_resp.status_code == 200
                line_iter = stream_resp.iter_lines()
                first_line = next(line_iter)
                assert first_line.startswith("data: ")
            # Wait briefly for ASGI disconnect teardown
            deadline = time.monotonic() + 2.0
            while len(tracker._subscribers) > 0 and time.monotonic() < deadline:
                time.sleep(0.02)
            assert len(tracker._subscribers) == 0
    finally:
        engine.close()
