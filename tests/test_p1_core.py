"""Regression test suite for P1-01 through P1-09 core engine, tools, MCP, and CLI fixes."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import unicodedata
from pathlib import Path
from unittest.mock import patch

import anyio
import httpx
import pymupdf
import pytest

from paper_rag import cli
from paper_rag.chunker import chunk_primary_document, chunk_theory_document
from paper_rag.config import LlmConfig, OxrConfig, load_config
from paper_rag.embedder import _redirect_stdout_to_stderr
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.llm_client import (
    _build_chat_completions_url,
    _default_chat_transport,
    _normalize_gap_candidates,
    _parse_json_object,
    generate_gaps_and_writing_advice,
    test_llm_connection as check_llm_connection,
)
from paper_rag.mcp_server import create_server
from paper_rag.oxr_client import _build_oxr_endpoint, _sanitize_http_error_text
from paper_rag.parsers import ParsedBlock, ParsedDocument
from paper_rag.pdf_tools import slice_pdf_pages
from paper_rag.ris_importer import (
    import_ris_records,
    parse_ris_text,
    resolve_attachment_path,
)
from paper_rag.studio_db import StudioStore
from tests.test_rag_pipeline import (
    DeterministicTestEmbedder,
    DeterministicTestReranker,
    _write_test_config,
)


# ---------------------------------------------------------------------------
# P1-01: Chunker preserves whitespace & newlines when splitting oversized units
# ---------------------------------------------------------------------------
def test_p1_01_chunker_preserves_whitespace_and_newlines(tmp_path: Path) -> None:
    en_text = (
        "First sentence about street-level bureaucracy. "
        "Second sentence explains frontline discretion. "
        "Third sentence covers institutional interstices."
    )
    en_doc = ParsedDocument(
        source_path=tmp_path / "en_interview.md",
        title="EN Interview",
        author="",
        page_count=1,
        blocks=[ParsedBlock(text=en_text, section="S1", line_start=1, line_end=1)],
    )
    en_chunks = chunk_primary_document(en_doc, chunk_size=105, chunk_overlap=0)
    joined_en = "\n".join(c.content for c in en_chunks)
    assert "bureaucracy. Second" in joined_en
    assert "bureaucracy.Second" not in joined_en

    zh_text = (
        "受访者A-03：这是第一句非常完整的访谈原话。\n"
        "这是换行后的第二句关键原话，必须原样保留换行符。\n"
        "这是第三句补充说明，用来超过单个切片的最大长度限制。"
    )
    zh_doc = ParsedDocument(
        source_path=tmp_path / "zh_interview.md",
        title="ZH Interview",
        author="",
        page_count=1,
        blocks=[ParsedBlock(text=zh_text, section="S1", line_start=1, line_end=3)],
    )
    zh_chunks = chunk_primary_document(zh_doc, chunk_size=55, chunk_overlap=0)
    joined_zh = "\n".join(c.content for c in zh_chunks)
    assert "访谈原话。\n这是换行后的第二句" in joined_zh
    assert "访谈原话。这是换行后的第二句" not in joined_zh

    theory_chunks = chunk_theory_document(en_doc, chunk_size=105, chunk_overlap=0)
    joined_theory = "\n".join(c.content for c in theory_chunks)
    assert "bureaucracy. Second" in joined_theory
    assert "bureaucracy.Second" not in joined_theory


# ---------------------------------------------------------------------------
# P1-02: Incremental sync updates file_mtime when file_hash is unchanged
# ---------------------------------------------------------------------------
def test_p1_02_sync_updates_mtime_when_hash_unchanged(tmp_path: Path) -> None:
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    t_file = cfg.theory_dir / "note.md"
    t_file.write_text("# 理论笔记\n\n制度缝隙与基层治理的经典论述。", encoding="utf-8")
    p_dir = cfg.primary_dir / "proj1"
    p_dir.mkdir(parents=True)
    p_file = p_dir / "field.md"
    p_file.write_text("受访者A-01：村里台账填报压力很大。", encoding="utf-8")

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    try:
        engine.sync_theory()
        engine.sync_primary()
        assert engine.get_studio_overview()["summary"]["pending_sync_count"] == 0

        # Simulate touch / cloud-drive mtime bump without changing content
        future = time.time() + 120.0
        os.utime(t_file, (future, future))
        os.utime(p_file, (future, future))
        assert engine.get_studio_overview()["summary"]["pending_sync_count"] == 2

        t_rep = engine.sync_theory()
        p_rep = engine.sync_primary()
        assert t_rep.skipped == 1 and not t_rep.updated
        assert p_rep.skipped == 1 and not p_rep.updated

        # Must no longer remain stuck in pending_modified
        overview = engine.get_studio_overview()
        assert overview["summary"]["pending_sync_count"] == 0
    finally:
        engine.close()


# ---------------------------------------------------------------------------
# P1-03: Clamp top_k in 1..50 so top_k < 1 + rerank never negative-slices
# ---------------------------------------------------------------------------
def test_p1_03_top_k_clamping_with_rerank_and_cli(tmp_path: Path, capsys) -> None:
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    for i in range(6):
        (cfg.theory_dir / f"doc_{i}.md").write_text(
            f"# 基层治理文献 {i}\n\n基层治理中的制度缝隙与考核指标第 {i} 篇。",
            encoding="utf-8",
        )
    p_dir = cfg.primary_dir / "case1"
    p_dir.mkdir(parents=True)
    for i in range(6):
        (p_dir / f"int_{i}.md").write_text(
            f"受访者A-0{i}：基层治理中的台账填报问题第 {i} 条原话。",
            encoding="utf-8",
        )

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    try:
        engine.sync_theory()
        engine.sync_primary()

        for bad_k in (-3, -1, 0):
            t_rr = engine.search_theory("基层治理", top_k=bad_k, rerank=True)
            t_no = engine.search_theory("基层治理", top_k=bad_k, rerank=False)
            p_rr = engine.search_primary("基层治理", project="case1", top_k=bad_k, rerank=True)
            assert len(t_rr) == 1
            assert len(t_no) == 1
            assert len(p_rr) == 1

        # CLI search clamping check (keyword mode avoids loading ONNX)
        parser = cli.build_parser()
        args = parser.parse_args(
            [
                "--config",
                str(cfg_path),
                "search",
                "基层治理",
                "--kb",
                "theory",
                "--mode",
                "keyword",
                "--no-rerank",
                "--top-k",
                "-1",
            ]
        )
        rc = cli._cmd_search(args)
        assert rc == 0
        out = capsys.readouterr().out
        assert "[1]" in out and "[2]" not in out
    finally:
        engine.close()


# ---------------------------------------------------------------------------
# P1-04: Unicode NFC normalization for macOS NFD filenames & filters
# ---------------------------------------------------------------------------
def test_p1_04_unicode_nfc_normalization_for_nfd_filenames(tmp_path: Path) -> None:
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    nfd_dir_name = unicodedata.normalize("NFD", "01_核心_é")
    nfc_dir_name = unicodedata.normalize("NFC", "01_核心_é")
    nfd_file_name = unicodedata.normalize("NFD", "Müller_田野访谈_é.md")
    nfc_file_name = unicodedata.normalize("NFC", "Müller_田野访谈_é.md")
    nfc_rel = f"{nfc_dir_name}/{nfc_file_name}"

    t_sub = cfg.theory_dir / nfd_dir_name
    t_sub.mkdir(parents=True)
    (t_sub / nfd_file_name).write_text(
        "# Müller 治理理论\n\n讨论 Émile 传统与制度缝隙的核心观点。",
        encoding="utf-8",
    )

    p_sub = cfg.primary_dir / "case_nfd" / nfd_dir_name
    p_sub.mkdir(parents=True)
    (p_sub / nfd_file_name).write_text(
        "受访者M-01：关于基层执行与制度缝隙的访谈记录。",
        encoding="utf-8",
    )

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    try:
        engine.sync_theory()
        engine.sync_primary()

        t_docs = engine.theory_store.list_documents()
        assert len(t_docs) == 1
        assert unicodedata.is_normalized("NFC", t_docs[0]["relative_path"])
        assert unicodedata.is_normalized("NFC", t_docs[0]["topic"])
        assert t_docs[0]["relative_path"] == nfc_rel
        assert Path(t_docs[0]["source_path"]).exists()

        # Studio annotation uses NFC key; must match NFD disk file for tag filtering
        engine.studio_store.upsert_annotation(
            kb="theory",
            project="",
            relative_path=nfc_rel,
            tags=["核心文献"],
        )
        engine.studio_store.upsert_annotation(
            kb="primary",
            project="case_nfd",
            relative_path=nfc_rel,
            tags=["关键访谈"],
        )

        # Query using NFC doc_filter, topic, sub_kb, and tag
        hits_doc = engine.search_theory("制度缝隙", doc_filter="Müller", mode="keyword")
        hits_topic = engine.search_theory("制度缝隙", topic=nfc_dir_name, mode="keyword")
        hits_tag = engine.search_theory("制度缝隙", tag="核心文献", mode="keyword")
        assert len(hits_doc) == 1
        assert len(hits_topic) == 1
        assert len(hits_tag) == 1

        p_hits_doc = engine.search_primary(
            "制度缝隙", project="case_nfd", doc_filter="Müller", mode="keyword"
        )
        p_hits_sub = engine.search_primary(
            "制度缝隙", project="case_nfd", sub_kb=nfc_dir_name, mode="keyword"
        )
        p_hits_tag = engine.search_primary(
            "制度缝隙", project="case_nfd", tag="关键访谈", mode="keyword"
        )
        assert len(p_hits_doc) == 1
        assert len(p_hits_sub) == 1
        assert len(p_hits_tag) == 1
    finally:
        engine.close()


# ---------------------------------------------------------------------------
# P1-05: PDF slice TOC renormalization + forbid overwriting source + atomic save
# ---------------------------------------------------------------------------
def test_p1_05_pdf_slice_toc_renormalization_and_no_overwrite(tmp_path: Path) -> None:
    src = tmp_path / "chronicle.pdf"
    doc = pymupdf.open()
    for i in range(1, 7):
        page = doc.new_page()
        page.insert_text((72, 72), f"Page {i} text content")
    doc.set_toc(
        [
            [1, "第一卷", 1],
            [2, "第一节", 3],
            [3, "1.1 小节", 4],
            [2, "第二节", 5],
            [3, "2.1 跳级测试", 5],
            [4, "2.1.1 深层", 6],
        ]
    )
    doc.save(str(src))
    doc.close()

    # 1. Refuses overwriting source PDF
    with pytest.raises(ValueError, match="不能与源 PDF 相同"):
        slice_pdf_pages(src, src, page_start=1, page_end=2)
    with pymupdf.open(str(src)) as check_src:
        assert len(check_src) == 6

    # 2. Slice starting at level-2 bookmark (pages 3-6) renormalizes TOC cleanly
    dest1 = tmp_path / "vol1_sec1_2.pdf"
    res1 = slice_pdf_pages(src, dest1, page_start=3, page_end=6)
    assert res1["page_count"] == 4
    assert res1["toc_count"] == 5
    with pymupdf.open(str(dest1)) as out1:
        toc1 = out1.get_toc()
        assert toc1[0][0] == 1
        assert [row[0] for row in toc1] == [1, 2, 1, 2, 3]
        assert [row[2] for row in toc1] == [1, 2, 3, 3, 4]

    # 3. Slice with skipped intermediate level (1 -> 3) renormalizes without jump error
    src2 = tmp_path / "jump.pdf"
    doc2 = pymupdf.open()
    for i in range(1, 6):
        page = doc2.new_page()
        page.insert_text((72, 72), f"Jump page {i}")
    doc2.set_toc(
        [
            [1, "第一章", 2],
            [2, "1.1", 5],
            [3, "1.1.1", 3],
        ]
    )
    doc2.save(str(src2))
    doc2.close()

    dest2 = tmp_path / "jump_slice.pdf"
    res2 = slice_pdf_pages(src2, dest2, page_start=2, page_end=4)
    assert res2["toc_count"] == 2
    with pymupdf.open(str(dest2)) as out2:
        toc2 = out2.get_toc()
        assert [row[0] for row in toc2] == [1, 2]

    # Ensure no lingering temp files
    assert not list(tmp_path.glob("*.tmp.pdf"))


# ---------------------------------------------------------------------------
# P1-06: RIS Chinese year regex, relative traversal boundary, broken symlink safety
# ---------------------------------------------------------------------------
def test_p1_06_ris_chinese_year_traversal_and_broken_symlink(tmp_path: Path) -> None:
    base_dir = tmp_path / "ris_bundle"
    base_dir.mkdir()
    outside_dir = tmp_path / "outside_secret"
    outside_dir.mkdir()

    inside_file = base_dir / "paper.md"
    inside_file.write_text("# Valid paper", encoding="utf-8")
    secret_file = outside_dir / "secret.md"
    secret_file.write_text("# Secret notes", encoding="utf-8")

    # 1. Chinese year formats
    ris_text = "\n".join(
        [
            "TY  - JOUR",
            "TI  - 中文年份测试一",
            "PY  - 2024年",
            "ER  -",
            "TY  - JOUR",
            "TI  - 中文年份测试二",
            "DA  - 2023年05月18日",
            "ER  -",
            "TY  - JOUR",
            "TI  - 非法五位数字不误匹配",
            "PY  - 120245",
            "ER  -",
        ]
    )
    recs = parse_ris_text(ris_text, base_dir=base_dir)
    assert [r.year for r in recs] == ["2024", "2023", ""]

    # 2. Relative path traversal blocked; in-base relative, absolute, and file:// preserved
    assert resolve_attachment_path("../outside_secret/secret.md", base_dir=base_dir) == (
        None,
        True,
    )
    resolved_in, is_rel_in = resolve_attachment_path("paper.md", base_dir=base_dir)
    assert resolved_in == inside_file.resolve() and is_rel_in is True

    resolved_abs, is_rel_abs = resolve_attachment_path(str(secret_file), base_dir=base_dir)
    assert resolved_abs == secret_file.resolve() and is_rel_abs is False

    resolved_uri, is_rel_uri = resolve_attachment_path(secret_file.as_uri(), base_dir=base_dir)
    assert resolved_uri == secret_file.resolve() and is_rel_uri is False

    # 3. Broken symlink & out-of-root symlink in dest_dir must not crash import_ris_records
    root_dir = tmp_path / "kb_root"
    dest_dir = root_dir / "01_核心理论"
    dest_dir.mkdir(parents=True)
    try:
        (dest_dir / "dangling.pdf").symlink_to(tmp_path / "does_not_exist.pdf")
        (dest_dir / "escape_link.md").symlink_to(secret_file)
    except OSError:
        pass

    studio_store = StudioStore(tmp_path / "studio.db")
    try:
        res = import_ris_records(
            records=recs[:1],
            dest_dir=dest_dir,
            root_dir=root_dir,
            kb="theory",
            project="",
            studio_store=studio_store,
            create_md_cards=True,
        )
        assert len(res["imported_cards"]) == 1
        assert not res["errors"]
    finally:
        studio_store.close()


# ---------------------------------------------------------------------------
# P1-07: LLM & OXR JSON raw_decode, null handling, control chars, secret redaction, URL validation
# ---------------------------------------------------------------------------
def test_p1_07_llm_and_oxr_hardening() -> None:
    # 1. Multi-fence JSON extraction via raw_decode
    multi_fence_reply = (
        "示例格式：\n"
        "```json\n"
        '{"example": true}\n'
        "```\n"
        "实际诊断：\n"
        "```json\n"
        '{"writing_advice": "聚焦机制对话", "gaps": ['
        '{"title": null, "note": "应跳过"}, '
        '{"title": "补齐反例访谈", "kb": null, "sub_kb": null, "priority": null, "note": null}'
        "]}\n"
        "```"
    )
    parsed = _parse_json_object(multi_fence_reply)
    assert parsed is not None
    assert parsed["writing_advice"] == "聚焦机制对话"

    # 2. JSON null fields never become literal "None"
    gaps = _normalize_gap_candidates(
        parsed["gaps"],
        default_kb="primary",
        default_sub_kb="04_反例与冲突材料",
        existing_gaps=[{"title": None}],
    )
    assert len(gaps) == 1
    assert gaps[0] == {
        "kb": "primary",
        "sub_kb": "04_反例与冲突材料",
        "title": "补齐反例访谈",
        "note": "",
    }
    assert "None" not in json.dumps(gaps, ensure_ascii=False)

    # End-to-end generate_gaps_and_writing_advice with mock transport
    cfg = LlmConfig(
        provider="openai_compatible",
        base_url="HTTP://127.0.0.1:11434/v1",
        api_key="sk-validkey123456",
        model="qwen2.5",
    )
    res = generate_gaps_and_writing_advice(
        cfg,
        scope_label="测试范围",
        default_kb="primary",
        default_sub_kb="01_访谈转录",
        research_topic="基层治理",
        theory_inventory=[{"title": "制度缝隙", "sub_kb": "01_核心理论"}],
        primary_inventory=[],
        existing_gaps=[],
        transport_fn=lambda **_kw: multi_fence_reply,
    )
    assert res["writing_advice"] == "聚焦机制对话"
    assert len(res["gaps"]) == 1 and res["gaps"][0]["note"] == ""

    # 3. Control chars rejected without leaking secret
    bad_secret = "sk-secret9876543210\r\nX-Injected: 1"
    bad_cfg = LlmConfig(
        provider="deepseek",
        base_url="https://api.deepseek.com/v1",
        api_key=bad_secret,
        model="deepseek-chat",
    )
    with pytest.raises(ValueError) as exc_info:
        check_llm_connection(bad_cfg)
    assert "sk-secret9876543210" not in str(exc_info.value)

    with pytest.raises(ValueError):
        _build_chat_completions_url("https://api.deepseek.com/v1\nEvil: 1")
    with pytest.raises(ValueError):
        check_llm_connection(
            LlmConfig(
                provider="deepseek",
                base_url="https://api.deepseek.com/v1",
                api_key="sk-okkey123456",
                model="deepseek-chat\r\n",
            )
        )

    # 4. API key redaction in upstream HTTP 400 and transport errors
    secret_key = "sk-supersecretkey9999"
    mock_resp = httpx.Response(
        status_code=400,
        text=f"Invalid request with token {secret_key}",
        request=httpx.Request("POST", "https://api.deepseek.com/v1/chat/completions"),
    )
    with patch("paper_rag.llm_client.httpx.Client.post", return_value=mock_resp):
        with pytest.raises(RuntimeError) as err400:
            _default_chat_transport(
                url="https://api.deepseek.com/v1/chat/completions",
                api_key=secret_key,
                model="deepseek-chat",
                messages=[{"role": "user", "content": "hi"}],
                timeout_seconds=15,
            )
    assert secret_key not in str(err400.value)
    assert "sk-s***9999" not in str(err400.value) and "Invalid request" not in str(err400.value)
    assert "核对服务地址和模型名称" in str(err400.value)

    with patch(
        "paper_rag.llm_client.httpx.Client.post",
        side_effect=httpx.ConnectError(f"Failed header Bearer {secret_key}"),
    ):
        with pytest.raises(RuntimeError) as err_conn:
            _default_chat_transport(
                url="https://api.deepseek.com/v1/chat/completions",
                api_key=secret_key,
                model="deepseek-chat",
                messages=[{"role": "user", "content": "hi"}],
                timeout_seconds=15,
            )
    assert secret_key not in str(err_conn.value)
    assert "sk-s***9999" not in str(err_conn.value) and "Bearer" not in str(err_conn.value)
    assert "检查网络连接" in str(err_conn.value)

    # 5. Strict urlparse scheme validation (case-insensitive HTTP, localhost/LAN allowed, non-HTTP rejected)
    assert (
        _build_chat_completions_url("HTTP://api.example.com/v1")
        == "http://api.example.com/v1/chat/completions"
    )
    assert (
        _build_chat_completions_url("http://127.0.0.1:11434/v1")
        == "http://127.0.0.1:11434/v1/chat/completions"
    )
    assert (
        _build_chat_completions_url("http://192.168.1.50:8000")
        == "http://192.168.1.50:8000/v1/chat/completions"
    )
    for bad_url in ("ftp://evil.com/v1", "file:///etc/passwd", "javascript:alert(1)", "http://"):
        with pytest.raises(ValueError):
            _build_chat_completions_url(bad_url)

    # 6. OXR URL deduplication & ReDoS-safe error sanitization
    assert (
        _build_oxr_endpoint("https://free-oxr.somark.cn/api/v1/parse/sync/")
        == "https://free-oxr.somark.cn/api/v1/parse/sync"
    )
    assert (
        _build_oxr_endpoint("HTTP://127.0.0.1:9000/api/v1")
        == "http://127.0.0.1:9000/api/v1/parse/sync"
    )
    with pytest.raises(ValueError):
        _build_oxr_endpoint("ftp://bad.host")

    t0 = time.perf_counter()
    sanitized = _sanitize_http_error_text("<script>" * 5000 + "gateway &amp; timeout")
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.2
    assert isinstance(sanitized, str)


# ---------------------------------------------------------------------------
# P1-08: MCP tool error handling + pre-validation avoiding partial sync
# ---------------------------------------------------------------------------
def test_p1_08_mcp_error_handling_and_atomic_sync_validation(tmp_path: Path, monkeypatch) -> None:
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    (cfg.theory_dir / "unsynced.md").write_text("# 未同步理论文献\n\n测试内容。", encoding="utf-8")

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    import paper_rag.mcp_server as mcp_mod

    monkeypatch.setattr(mcp_mod, "_engine", engine)
    try:
        server = create_server()

        async def _exercise() -> None:
            def _extract_text(res) -> str:
                blocks = res.content if hasattr(res, "content") else res
                return blocks[0].text

            # 1. sync_knowledge_base(kb="all", project="no_such_proj") fails BEFORE syncing theory
            res_sync = await server.call_tool(
                "sync_knowledge_base",
                {"kb": "all", "project": "no_such_proj"},
            )
            payload_sync = json.loads(_extract_text(res_sync))
            assert payload_sync["ok"] is False
            assert "no_such_proj" in payload_sync["error"]
            assert engine.theory_store.stats()["document_count"] == 0

            # 2. add_kb_gap empty title & path-traversal project return readable JSON errors
            res_gap1 = await server.call_tool(
                "add_kb_gap", {"kb": "theory", "title": "   "}
            )
            payload_gap1 = json.loads(_extract_text(res_gap1))
            assert payload_gap1["ok"] is False
            assert payload_gap1["error"]

            res_gap2 = await server.call_tool(
                "add_kb_gap",
                {"kb": "primary", "title": "缺失访谈", "project": "../../evil"},
            )
            payload_gap2 = json.loads(_extract_text(res_gap2))
            assert payload_gap2["ok"] is False
            assert "项目名" in payload_gap2["error"] and "evil" not in payload_gap2["error"]

            # 3. Sync theory normally and verify search_theory(top_k=-1) clamps cleanly
            res_ok = await server.call_tool("sync_knowledge_base", {"kb": "theory"})
            assert json.loads(_extract_text(res_ok))["theory"]["added_count"] == 1

            res_search = await server.call_tool(
                "search_theory", {"query": "未同步理论文献", "top_k": -1, "rerank": True}
            )
            assert "共命中 1 条" in _extract_text(res_search)

        anyio.run(_exercise)
    finally:
        engine.close()


# ---------------------------------------------------------------------------
# P1-09: seed_primary_project_templates boundary & refcounted stdout redirect
# ---------------------------------------------------------------------------
def test_p1_09_seed_templates_boundary_and_stdout_redirect_thread_safety(tmp_path: Path) -> None:
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    try:
        for bad_proj in ("../../escaped", "../outside", "/tmp/abs_escape", "", "  "):
            with pytest.raises(ValueError):
                engine.seed_primary_project_templates(bad_proj)
        assert not (tmp_path / "escaped").exists()
        assert not (cfg.primary_dir.parent / "outside").exists()

        # Symlink escaping primary_dir must also be rejected
        outside_target = tmp_path / "outside_target"
        outside_target.mkdir()
        try:
            (cfg.primary_dir / "symproj").symlink_to(outside_target, target_is_directory=True)
        except OSError:
            pass
        else:
            with pytest.raises(ValueError, match="越界"):
                engine.seed_primary_project_templates("symproj")

        # CLI seed-templates rejects traversal cleanly with rc=1
        with pytest.raises(SystemExit) as sys_exit:
            cli.main(["--config", str(cfg_path), "seed-templates", "--project", "../cli_escape"])
        assert sys_exit.value.code == 1
        assert not (cfg.primary_dir.parent / "cli_escape").exists()
    finally:
        engine.close()

    # Thread-safe refcounted _redirect_stdout_to_stderr:
    # Interleave: Thread A enters -> Thread B enters -> Thread A exits -> Thread B exits
    orig_stdout = sys.stdout
    a_entered = threading.Event()
    b_entered = threading.Event()
    a_exited = threading.Event()
    observations: dict[str, bool] = {}

    def thread_a() -> None:
        with _redirect_stdout_to_stderr():
            a_entered.set()
            assert b_entered.wait(timeout=5)
        a_exited.set()

    def thread_b() -> None:
        assert a_entered.wait(timeout=5)
        with _redirect_stdout_to_stderr():
            b_entered.set()
            assert a_exited.wait(timeout=5)
            # While B is still inside after A exited, stdout must remain redirected to stderr
            observations["b_still_stderr"] = sys.stdout is sys.stderr

    ta = threading.Thread(target=thread_a)
    tb = threading.Thread(target=thread_b)
    ta.start()
    tb.start()
    ta.join(timeout=5)
    tb.join(timeout=5)

    assert observations.get("b_still_stderr") is True
    assert sys.stdout is orig_stdout


# ---------------------------------------------------------------------------
# Cross-module Store Interface: KnowledgeBaseStore.rename_sub_kb_references
# ---------------------------------------------------------------------------
def test_store_rename_sub_kb_references_exact_prefix_and_isolation(tmp_path: Path) -> None:
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    # Theory KB: include underscore trap ("01X核心") and prefix trap ("01_核心2")
    for rel, body in [
        ("01_核心/a.md", "核心理论第一篇讨论制度缝隙。"),
        ("01_核心/子专题/b.md", "核心理论子专题讨论策略共谋。"),
        ("01X核心/c.md", "下划线通配符陷阱文档，绝不能被误改。"),
        ("01_核心2/d.md", "前缀陷阱文档，绝不能被误改。"),
    ]:
        p = cfg.theory_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")

    # Primary KB: two projects with same sub_kb name + underscore trap
    for proj, rel, body in [
        ("projA", "01_访谈/a1.md", "项目A访谈一。"),
        ("projA", "01_访谈/田野/a2.md", "项目A二级子库访谈二。"),
        ("projA", "01X访谈/a3.md", "项目A下划线陷阱。"),
        ("projB", "01_访谈/b1.md", "项目B同名子库绝不能受影响。"),
    ]:
        p = cfg.primary_dir / proj / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    try:
        engine.sync_theory()
        engine.sync_primary()

        # Prime vector caches before rename (matches "01_核心" and "01_核心/子专题", NOT "01X核心")
        pre_hits = engine.search_theory("制度缝隙", topic="01_核心")
        assert len(pre_hits) == 2
        assert {h.relative_path for h in pre_hits} == {"01_核心/a.md", "01_核心/子专题/b.md"}
        assert len(engine.search_primary("访谈", project="projA", sub_kb="01_访谈")) == 2

        # Rename theory sub-KB
        old_t_dir = cfg.theory_dir / "01_核心"
        new_t_dir = cfg.theory_dir / "01_基础理论"
        t_updated = engine.theory_store.rename_sub_kb_references(
            "01_核心",
            "01_基础理论",
            project="",
            old_root=old_t_dir,
            new_root=new_t_dir,
        )
        assert t_updated == 2

        t_by_rel = {d["relative_path"]: d for d in engine.theory_store.list_documents()}
        assert "01_基础理论/a.md" in t_by_rel
        assert t_by_rel["01_基础理论/a.md"]["sub_kb"] == "01_基础理论"
        assert t_by_rel["01_基础理论/a.md"]["topic"] == "01_基础理论"
        assert t_by_rel["01_基础理论/a.md"]["source_path"] == str((new_t_dir / "a.md").resolve())

        assert "01_基础理论/子专题/b.md" in t_by_rel
        assert t_by_rel["01_基础理论/子专题/b.md"]["sub_kb"] == "01_基础理论/子专题"
        assert t_by_rel["01_基础理论/子专题/b.md"]["topic"] == "01_基础理论/子专题"
        assert t_by_rel["01_基础理论/子专题/b.md"]["source_path"] == str(
            (new_t_dir / "子专题" / "b.md").resolve()
        )

        # Traps untouched
        assert "01X核心/c.md" in t_by_rel and t_by_rel["01X核心/c.md"]["sub_kb"] == "01X核心"
        assert "01_核心2/d.md" in t_by_rel and t_by_rel["01_核心2/d.md"]["sub_kb"] == "01_核心2"

        # Cache invalidated & new topic immediately searchable
        post_hits = engine.search_theory("制度缝隙", topic="01_基础理论")
        assert len(post_hits) == 2
        assert {h.relative_path for h in post_hits} == {
            "01_基础理论/a.md",
            "01_基础理论/子专题/b.md",
        }
        assert len(engine.search_theory("制度缝隙", topic="01_核心")) == 0

        # Rename primary sub-KB scoped to projA only
        old_p_dir = cfg.primary_dir / "projA" / "01_访谈"
        new_p_dir = cfg.primary_dir / "projA" / "01_深度访谈"
        p_updated = engine.primary_store.rename_sub_kb_references(
            "01_访谈",
            "01_深度访谈",
            project="projA",
            old_root=old_p_dir,
            new_root=new_p_dir,
        )
        assert p_updated == 2

        p_a = {d["relative_path"]: d for d in engine.primary_store.list_documents(project="projA")}
        assert "01_深度访谈/a1.md" in p_a
        assert p_a["01_深度访谈/a1.md"]["sub_kb"] == "01_深度访谈"
        assert p_a["01_深度访谈/a1.md"]["topic"] == ""
        assert p_a["01_深度访谈/a1.md"]["source_path"] == str((new_p_dir / "a1.md").resolve())
        assert "01_深度访谈/田野/a2.md" in p_a
        assert p_a["01_深度访谈/田野/a2.md"]["sub_kb"] == "01_深度访谈/田野"
        assert "01X访谈/a3.md" in p_a

        p_b = {d["relative_path"]: d for d in engine.primary_store.list_documents(project="projB")}
        assert "01_访谈/b1.md" in p_b and p_b["01_访谈/b1.md"]["sub_kb"] == "01_访谈"

        # Case-only rename safety (also simulates Windows NTFS where old_root.resolve()
        # would canonicalize to the on-disk new case if called directly on the leaf)
        alpha_dir = cfg.theory_dir / "alpha"
        alpha_dir.mkdir(parents=True, exist_ok=True)
        (alpha_dir / "case_doc.md").write_text("大小写改名测试文档。", encoding="utf-8")
        engine.sync_theory()

        # Perform two-step case-only directory rename on disk first (as web_server does)
        tmp_dir = cfg.theory_dir / ".alpha_tmp"
        upper_dir = cfg.theory_dir / "Alpha"
        alpha_dir.rename(tmp_dir)
        tmp_dir.rename(upper_dir)

        orig_resolve = Path.resolve

        def _win_like_resolve(self_path: Path, strict: bool = False) -> Path:
            res = orig_resolve(self_path, strict=strict)
            # Simulate Windows GetFinalPathNameByHandleW returning on-disk "Alpha" for "alpha"
            if res.name == "alpha" and res.parent == orig_resolve(cfg.theory_dir):
                return res.parent / "Alpha"
            if res.name == "caseproj" and res.parent == orig_resolve(cfg.primary_dir):
                return res.parent / "CaseProj"
            return res

        with patch.object(Path, "resolve", _win_like_resolve):
            cnt_case = engine.theory_store.rename_sub_kb_references(
                "alpha",
                "Alpha",
                project="",
                old_root=alpha_dir,
                new_root=upper_dir,
            )
        assert cnt_case == 1
        t_after_case = {d["relative_path"]: d for d in engine.theory_store.list_documents()}
        assert "Alpha/case_doc.md" in t_after_case
        assert t_after_case["Alpha/case_doc.md"]["sub_kb"] == "Alpha"
        assert t_after_case["Alpha/case_doc.md"]["topic"] == "Alpha"
        assert t_after_case["Alpha/case_doc.md"]["source_path"] == str(
            orig_resolve(cfg.theory_dir) / "Alpha" / "case_doc.md"
        )

        # Same Windows-like case-only rename check for rename_project_references
        p_case_old = cfg.primary_dir / "caseproj"
        p_case_old.mkdir(parents=True, exist_ok=True)
        (p_case_old / "note.md").write_text("项目纯大小写改名测试。", encoding="utf-8")
        engine.sync_primary(project="caseproj")
        p_tmp = cfg.primary_dir / ".caseproj_tmp"
        p_case_new = cfg.primary_dir / "CaseProj"
        p_case_old.rename(p_tmp)
        p_tmp.rename(p_case_new)

        with patch.object(Path, "resolve", _win_like_resolve):
            cnt_proj_case = engine.primary_store.rename_project_references(
                "caseproj",
                "CaseProj",
                old_root=p_case_old,
                new_root=p_case_new,
            )
        assert cnt_proj_case == 1
        p_after_case = engine.primary_store.list_documents(project="CaseProj")
        assert len(p_after_case) == 1
        assert p_after_case[0]["source_path"] == str(
            orig_resolve(cfg.primary_dir) / "CaseProj" / "note.md"
        )
    finally:
        engine.close()
