"""End-to-end automated test suite for paper-rag dual-KB academic RAG & MCP server."""

from __future__ import annotations

import json
import multiprocessing
import os
import subprocess
import sys
import time
import zlib
from pathlib import Path

import anyio
import pymupdf
import numpy as np
import pytest
from docx import Document as DocxDocument
from mcp import ClientSession, StdioServerParameters, stdio_client

from paper_rag.config import add_mounted_primary_project, load_config
from paper_rag.embedder import LocalEmbedder
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.parsers import parse_document
from paper_rag.reranker import LocalReranker


class DeterministicTestEmbedder:
    """Fast deterministic n-gram hashing embedder for unit tests that don't require ONNX."""

    model_name = "test/deterministic-hash-128"

    def __init__(self, dim: int = 128) -> None:
        self.model_name = f"test/deterministic-hash-{dim}"
        self._dim = dim
        self.is_loaded = True

    def _encode_one(self, text: str) -> np.ndarray:
        vec = np.zeros((self._dim,), dtype=np.float32)
        cleaned = text.lower().strip()
        if not cleaned:
            return vec
        # Character bi-grams + word tokens for deterministic similarity
        for i in range(max(1, len(cleaned) - 1)):
            gram = cleaned[i : i + 2]
            # Python's hash() varies between processes. A collision used to crowd
            # the one matching passage out of a long, repeated transcript.
            idx = zlib.crc32(gram.encode("utf-8")) % self._dim
            vec[idx] += 1.0
        norm = float(np.linalg.norm(vec))
        if norm > 1e-12:
            vec /= norm
        return vec

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self._dim), dtype=np.float32)
        return np.vstack([self._encode_one(t) for t in texts]).astype(np.float32)

    def embed_query(self, query: str) -> np.ndarray:
        return self._encode_one(query)

    def unload(self) -> None:
        self.is_loaded = False


class DeterministicTestReranker:
    """Fast deterministic token-overlap reranker for offline unit tests."""

    model_name = "test/deterministic-reranker"

    def __init__(self) -> None:
        self.is_loaded = False

    def score(self, query: str, documents: list[str]) -> list[float]:
        self.is_loaded = True
        q_chars = set(query.lower())
        scores: list[float] = []
        for doc in documents:
            overlap = sum(1 for ch in doc.lower() if ch in q_chars)
            scores.append(round(min(0.99, overlap / max(1, len(q_chars))), 4))
        return scores

    def unload(self) -> None:
        self.is_loaded = False


def _make_text_pdf(path: Path, pages: list[str], title: str = "", author: str = "") -> None:
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        page.insert_text((72, 72), text, fontsize=11)
    if title or author:
        doc.set_metadata({"title": title, "author": author})
    doc.save(str(path))
    doc.close()


def _make_scanned_pdf(path: Path) -> None:
    """Create a 2-page PDF containing only raster images and no text layer."""
    from PIL import Image
    import io

    img = Image.new("RGB", (200, 200), color=(240, 240, 240))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    png_bytes = buf.getvalue()

    doc = pymupdf.open()
    for _ in range(2):
        page = doc.new_page()
        page.insert_image(pymupdf.Rect(50, 50, 250, 250), stream=png_bytes)
    doc.save(str(path))
    doc.close()


def _make_docx(path: Path, title: str, paragraphs: list[str], table_rows: list[list[str]]) -> None:
    doc = DocxDocument()
    doc.core_properties.title = title
    doc.add_heading(title, level=1)
    for p in paragraphs:
        doc.add_paragraph(p)
    if table_rows:
        tbl = doc.add_table(rows=len(table_rows), cols=len(table_rows[0]))
        for r_idx, row in enumerate(table_rows):
            for c_idx, val in enumerate(row):
                tbl.cell(r_idx, c_idx).text = val
    doc.save(str(path))


def _resolve_mcp_command(project_root: Path) -> tuple[str, list[str]]:
    """Locate `.venv` `paper-rag-mcp` entrypoint across macOS/Linux/Windows, or fallback to python -m."""
    for cand in (
        project_root / ".venv" / "bin" / "paper-rag-mcp",
        project_root / ".venv" / "Scripts" / "paper-rag-mcp.exe",
        project_root / ".venv" / "Scripts" / "paper-rag-mcp",
    ):
        if cand.exists():
            return str(cand), []
    return sys.executable, ["-m", "paper_rag.mcp_server"]


def _write_test_config(base: Path, model_cache_dir: Path | None = None) -> Path:
    cfg_path = base / "config.toml"
    cache_line = (
        f'model_cache_dir = "{model_cache_dir.as_posix()}"'
        if model_cache_dir
        else 'model_cache_dir = "kb/.cache"'
    )
    cfg_path.write_text(
        f"""
[paths]
theory_dir = "kb/theory"
primary_dir = "kb/primary"
index_dir = "kb/.index"
{cache_line}

[embedding]
model_name = "Qwen/Qwen3-Embedding-0.6B"
idle_unload_seconds = 900

[chunking.theory]
chunk_size = 240
chunk_overlap = 40

[chunking.primary]
chunk_size = 200
chunk_overlap = 40

[retrieval]
vector_weight = 0.65
bm25_weight = 0.35
rrf_k = 60

[primary_projects]
""",
        encoding="utf-8",
    )
    return cfg_path


def test_parsers_pdf_docx_md_and_scanned_warning(tmp_path: Path) -> None:
    pdf_path = tmp_path / "lipsky_1980.pdf"
    _make_text_pdf(
        pdf_path,
        pages=[
            "1. Introduction\nStreet-level bureaucrats exercise substantial discretion in policy delivery.",
            "2. Coping Mechanisms\nResource constraints push frontline workers to routinize interactions.",
        ],
        title="Street-Level Bureaucracy",
        author="Michael Lipsky",
    )
    parsed_pdf = parse_document(pdf_path)
    assert parsed_pdf.title == "Street-Level Bureaucracy"
    assert parsed_pdf.author == "Michael Lipsky"
    assert parsed_pdf.page_count == 2
    assert len(parsed_pdf.blocks) == 2
    assert parsed_pdf.blocks[0].page_start == 1
    assert parsed_pdf.blocks[1].page_start == 2
    assert not parsed_pdf.warnings

    scanned_path = tmp_path / "scanned_archive.pdf"
    _make_scanned_pdf(scanned_path)
    parsed_scan = parse_document(scanned_path)
    assert parsed_scan.page_count == 2
    assert any("扫描图片" in w for w in parsed_scan.warnings)

    docx_path = tmp_path / "notes.docx"
    _make_docx(
        docx_path,
        title="田野访谈汇总",
        paragraphs=["访谈员：请问考核指标对日常工作有什么影响？", "受访者A-03：最怕年底突击填表。"],
        table_rows=[["编号", "职务"], ["A-03", "村支部书记"]],
    )
    parsed_docx = parse_document(docx_path)
    joined_docx = "\n".join(b.text for b in parsed_docx.blocks)
    assert "受访者A-03：最怕年底突击填表。" in joined_docx
    assert "| A-03 | 村支部书记 |" in joined_docx


def test_dual_kb_isolation_project_scoping_context_and_incremental_sync(tmp_path: Path) -> None:
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    # 1. Populate Theory KB (nested topic folders)
    gov_dir = cfg.theory_dir / "基层治理"
    gov_dir.mkdir(parents=True)
    (gov_dir / "制度缝隙笔记.md").write_text(
        "# 制度缝隙与变通执行\n\n"
        "周雪光指出，基层政府在权威体制与有效治理之间面临深刻张力。\n\n"
        "当上级发包任务与地方资源不匹配时，基层行动者往往利用制度缝隙进行策略性共谋。\n\n"
        "第三段补充讨论了考核锦标赛对正式规则的扭曲效应。",
        encoding="utf-8",
    )
    _make_text_pdf(
        cfg.theory_dir / "street_level.pdf",
        pages=[
            "Introduction\nStreet-level bureaucrats mediate between state policy and citizen demands.",
            "Discretion\nInstitutional interstices allow frontline staff to adapt rigid rules.",
        ],
        title="Street-Level Theory",
        author="Lipsky",
    )

    # 2. Populate Primary KB (two distinct projects + one external mount)
    proj_a = cfg.primary_dir / "paper_village"
    proj_a.mkdir(parents=True)
    verbatim_quote = "受访者A-03：我们其实不是不想按文件办，那个表格光是一周就要报三回，真按红头文件一板一眼填，地里的事儿谁来干嘛！"
    (proj_a / "interview_A03.md").write_text(
        "# 2026年3月X村访谈记录\n\n"
        "访谈员：您刚才提到台账考核压力大，能具体讲讲吗？\n"
        f"{verbatim_quote}\n"
        "访谈员：那遇到冲突的时候通常怎么处理？\n"
        "受访者A-03：大家心里都有数，先凑合把系统里的数对上，实际活儿按村里老办法干。",
        encoding="utf-8",
    )

    proj_b = cfg.primary_dir / "paper_hospital"
    proj_b.mkdir(parents=True)
    (proj_b / "interview_H01.md").write_text(
        "# 医院急诊科访谈\n\n"
        "受访者H-01：医保DRG分组改革之后，重症患者的住院天数考核压力明显上升。",
        encoding="utf-8",
    )

    ext_dir = tmp_path / "external_work" / "02_fieldwork"
    ext_dir.mkdir(parents=True)
    (ext_dir / "archive_policy.txt").write_text(
        "2025年镇政府第14号会议纪要：各村须在每月25日前完成数字化网格巡查打卡上报。",
        encoding="utf-8",
    )
    add_mounted_primary_project(cfg_path, "paper_grid_ext", ext_dir)

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    try:
        t_rep = engine.sync_theory()
        p_rep = engine.sync_primary()
        assert len(t_rep.added) == 2
        assert len(p_rep.added) == 3

        # Verify physical DB files are separate
        assert cfg.theory_db_path.exists()
        assert cfg.primary_db_path.exists()
        assert cfg.theory_db_path != cfg.primary_db_path

        # Theory search must NEVER return primary interview content
        t_hits = engine.search_theory("制度缝隙 策略性共谋", top_k=5)
        assert len(t_hits) >= 1
        assert all(h.kb == "theory" for h in t_hits)
        assert not any("A-03" in h.content or "DRG" in h.content for h in t_hits)
        assert t_hits[0].topic == "基层治理"

        # Primary search scoped to paper_village must NOT leak paper_hospital or theory
        p_hits = engine.search_primary("A-03", project="paper_village", top_k=5)
        assert len(p_hits) >= 1
        assert all(h.kb == "primary" and h.project == "paper_village" for h in p_hits)
        assert verbatim_quote in p_hits[0].content  # Verbatim preservation check!

        # Exact phrase search on external mounted project
        ext_hits = engine.search_primary(
            "网格巡查",
            project="paper_grid_ext",
            exact_phrase="第14号会议纪要",
            mode="keyword",
        )
        assert len(ext_hits) == 1
        assert ext_hits[0].project == "paper_grid_ext"

        # Context expansion and sequential reading
        ctx = engine.primary_store.get_chunk_context(
            doc_id=p_hits[0].doc_id, chunk_index=p_hits[0].chunk_index, window=2
        )
        assert ctx is not None
        assert any(c["is_target"] for c in ctx["chunks"])

        excerpt = engine.theory_store.read_document_excerpt(
            doc_id=t_hits[0].doc_id, start_chunk=0, limit=5
        )
        assert excerpt is not None
        assert excerpt["returned_chunks"] >= 1

        # Incremental sync: unchanged files are skipped
        t_rep2 = engine.sync_theory()
        assert t_rep2.skipped == 2
        assert not t_rep2.added and not t_rep2.updated and not t_rep2.deleted

        # Modify & delete verification
        (gov_dir / "制度缝隙笔记.md").write_text(
            "# 制度缝隙更新版\n\n新增关于基层减负与形式主义反弹的理论评述。",
            encoding="utf-8",
        )
        (cfg.theory_dir / "street_level.pdf").unlink()
        t_rep3 = engine.sync_theory()
        assert t_rep3.updated == ["基层治理/制度缝隙笔记.md"]
        assert t_rep3.deleted == ["street_level.pdf"]
        assert len(engine.theory_store.list_documents()) == 1
    finally:
        engine.close()


def _mp_reader_worker(cfg_path_str: str, ready_evt, stop_evt, result_q) -> None:
    """Subprocess simulating Antigravity reading continuously while another client writes."""
    engine = DualKnowledgeEngine(
        load_config(cfg_path_str),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    seen_new_doc = False
    errors: list[str] = []
    reads = 0
    try:
        ready_evt.set()
        while not stop_evt.is_set():
            try:
                hits = engine.search_theory("并发新文献", mode="hybrid", top_k=5)
                reads += 1
                if any("并发写入测试成功" in h.content for h in hits):
                    seen_new_doc = True
                    break
            except Exception as exc:
                errors.append(str(exc))
            time.sleep(0.03)
    finally:
        engine.close()
        result_q.put({"reads": reads, "seen_new_doc": seen_new_doc, "errors": errors})


def test_multiprocess_wal_concurrent_read_write_and_cache_invalidation(tmp_path: Path) -> None:
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    (cfg.theory_dir / "seed.md").write_text("# 初始文献\n\n初始理论文本。", encoding="utf-8")

    writer = DualKnowledgeEngine(cfg, embedder=DeterministicTestEmbedder())
    writer.sync_theory()

    ctx = multiprocessing.get_context("spawn")
    ready_evt = ctx.Event()
    stop_evt = ctx.Event()
    result_q = ctx.Queue()

    proc = ctx.Process(
        target=_mp_reader_worker,
        args=(str(cfg_path), ready_evt, stop_evt, result_q),
    )
    proc.start()
    try:
        assert ready_evt.wait(timeout=10)
        time.sleep(0.1)
        # Write new document from a second process (this test process)
        (cfg.theory_dir / "concurrent_new.md").write_text(
            "# 并发新文献\n\n并发写入测试成功，PRAGMA data_version 应当自动刷新跨进程向量缓存。",
            encoding="utf-8",
        )
        writer.sync_theory()
        proc.join(timeout=10)
        stop_evt.set()
        proc.join(timeout=5)
        res = result_q.get(timeout=5)
        assert not res["errors"], f"WAL concurrency errors: {res['errors']}"
        assert res["reads"] >= 1
        assert res["seen_new_doc"], "Reader process did not observe newly synced document!"
    finally:
        if proc.is_alive():
            stop_evt.set()
            proc.terminate()
        writer.close()


def test_real_bilingual_onnx_cross_lingual_retrieval(tmp_path: Path) -> None:
    """Verify real offline Qwen3-Embedding-0.6B INT8 ONNX model on Chinese <-> English academic search."""
    project_root = Path(__file__).resolve().parents[1]
    real_cache = project_root / "knowledge_base" / ".cache"
    if not (real_cache / "qwen3-onnx" / "onnx" / "model_int8.onnx").exists():
        pytest.skip("Real Qwen3 ONNX model cache not warmed up yet")

    cfg_path = _write_test_config(tmp_path, model_cache_dir=real_cache)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    (cfg.theory_dir / "lipsky_en.md").write_text(
        "# Street-Level Bureaucracy\n\n"
        "Frontline public service workers exercise wide discretion when implementing ambiguous state policies under severe resource scarcity.",
        encoding="utf-8",
    )
    (cfg.theory_dir / "cooking_en.md").write_text(
        "# Italian Pasta Guide\n\n"
        "Boil salted water and cook spaghetti until al dente with olive oil and garlic.",
        encoding="utf-8",
    )

    embedder = LocalEmbedder(
        model_name=cfg.embedding.model_name,
        cache_dir=cfg.model_cache_dir,
        idle_unload_seconds=60,
    )
    engine = DualKnowledgeEngine(cfg, embedder=embedder, reranker=DeterministicTestReranker())
    try:
        engine.sync_theory()
        assert embedder.dim == 1024
        # Query in Chinese against English academic documents (pure semantic, no rerank)
        hits = engine.search_theory(
            "基层公务员在资源稀缺下的政策自由裁量权",
            mode="semantic",
            top_k=2,
            rerank=False,
        )
        assert len(hits) == 2
        assert hits[0].relative_path == "lipsky_en.md"
        assert hits[0].rerank_score is None
        assert (hits[0].vector_score or 0.0) > (hits[1].vector_score or 0.0) + 0.05
    finally:
        engine.close()


def test_real_offline_reranker_toggle_and_precision(tmp_path: Path) -> None:
    """Verify toggleable local BAAI/bge-reranker-v2-m3-int8 strictly offline."""
    project_root = Path(__file__).resolve().parents[1]
    real_cache = project_root / "knowledge_base" / ".cache"
    if not (real_cache / "qwen3-onnx" / "onnx" / "model_int8.onnx").exists():
        pytest.skip("Real Qwen3 ONNX model cache not warmed up yet")
    fe_cache = real_cache / "fastembed"
    if not fe_cache.exists() or not any("bge-reranker-v2-m3" in p.name for p in fe_cache.iterdir()):
        pytest.skip("Real BGE reranker ONNX cache not warmed up yet")

    cfg_path = _write_test_config(tmp_path, model_cache_dir=real_cache)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    (cfg.theory_dir / "direct_answer.md").write_text(
        "# 考核压力与策略共谋\n\n当基层承担过多不可完成的量化考核指标时，上下级之间往往通过选择性执行与台账包装形成策略性共谋。",
        encoding="utf-8",
    )
    (cfg.theory_dir / "distractor.md").write_text(
        "# 食堂菜单备忘\n\n考核期本周五食堂提供红烧肉，大家在台账登记后统一领取。",
        encoding="utf-8",
    )

    reranker = LocalReranker(
        model_name="BAAI/bge-reranker-v2-m3-int8",
        cache_dir=cfg.model_cache_dir,
        idle_unload_seconds=60,
    )
    engine = DualKnowledgeEngine(cfg, reranker=reranker)
    try:
        engine.sync_theory()
        # 1. With rerank=False, reranker must remain unloaded in memory
        no_rr = engine.search_theory("量化考核指标下基层为何出现策略性共谋", top_k=2, rerank=False)
        assert not reranker.is_loaded
        assert all(h.rerank_score is None for h in no_rr)

        # 2. With rerank=True, cross-encoder loads offline and scores relevant passage highest
        with_rr = engine.search_theory("量化考核指标下基层为何出现策略性共谋", top_k=2, rerank=True)
        assert reranker.is_loaded
        assert with_rr[0].relative_path == "direct_answer.md"
        assert with_rr[0].rerank_score is not None and 0.0 <= with_rr[0].rerank_score <= 1.0
        assert (with_rr[0].rerank_score or 0.0) > (with_rr[1].rerank_score or 0.0) + 0.15
    finally:
        engine.close()


def test_mcp_stdio_protocol_handshake_and_all_tools(tmp_path: Path) -> None:
    """Spawn the real MCP stdio server and verify handshake, tools, and search/status."""
    project_root = Path(__file__).resolve().parents[1]
    real_cache = project_root / "knowledge_base" / ".cache"
    has_qwen_cache = (real_cache / "qwen3-onnx" / "onnx" / "model_int8.onnx").exists()
    mcp_cmd, mcp_args = _resolve_mcp_command(project_root)

    cfg_path = _write_test_config(tmp_path, model_cache_dir=real_cache)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    (cfg.theory_dir / "theory_sample.md").write_text(
        "# 科层制与合法性\n\n马克斯·韦伯将合法支配划分为传统型、魅力型与法理型三种理想类型。",
        encoding="utf-8",
    )
    (cfg.primary_dir / "demo_case").mkdir(parents=True)
    (cfg.primary_dir / "demo_case" / "field_01.md").write_text(
        "受访者B-07：村里修路这事儿，光靠开会下通知根本推不动，得先找几个有威望的老支书挨家聊。",
        encoding="utf-8",
    )

    async def _run_client() -> None:
        env = dict(os.environ)
        env["PAPER_RAG_CONFIG"] = str(cfg_path)
        env["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
        env["PYTHONUTF8"] = "1"
        params = StdioServerParameters(command=mcp_cmd, args=mcp_args, env=env)
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                tools_resp = await session.list_tools()
                tool_names = {t.name for t in tools_resp.tools}
                expected = {
                    "search_theory",
                    "search_primary",
                    "get_chunk_context",
                    "read_document_excerpt",
                    "list_theory_sources",
                    "list_primary_projects",
                    "list_primary_sources",
                    "sync_knowledge_base",
                    "kb_status",
                }
                assert expected.issubset(tool_names), f"Missing tools: {expected - tool_names}"

                # List projects & status always work without external ONNX cache
                proj_res = await session.call_tool("list_primary_projects", {})
                proj_data = json.loads(proj_res.content[0].text)
                assert any(p["project"] == "demo_case" for p in proj_data["projects"])

                st_res = await session.call_tool("kb_status", {})
                st_data = json.loads(st_res.content[0].text)
                assert st_data["theory_kb"]["document_count"] == 0

                if not has_qwen_cache:
                    return

                # Sync via MCP tool (requires local Qwen3 ONNX cache)
                sync_res = await session.call_tool("sync_knowledge_base", {"kb": "all"})
                sync_text = sync_res.content[0].text
                sync_data = json.loads(sync_text)
                assert sync_data["theory"]["added_count"] == 1
                assert sync_data["primary"]["added_count"] == 1

                # Query theory via MCP
                t_res = await session.call_tool(
                    "search_theory", {"query": "韦伯 合法支配", "top_k": 3}
                )
                assert "法理型" in t_res.content[0].text

                # Query primary via MCP
                p_res = await session.call_tool(
                    "search_primary",
                    {"query": "老支书 修路", "project": "demo_case", "top_k": 3},
                )
                assert "B-07" in p_res.content[0].text
                assert "原话只读溯源" in p_res.content[0].text

                # Expand context via MCP
                ctx_res = await session.call_tool(
                    "get_chunk_context",
                    {"kb": "primary", "doc_id": 1, "chunk_index": 0, "window": 1},
                )
                assert "命中焦点" in ctx_res.content[0].text

                st_res2 = await session.call_tool("kb_status", {})
                st_data2 = json.loads(st_res2.content[0].text)
                assert st_data2["theory_kb"]["document_count"] == 1
                assert st_data2["primary_kb"]["document_count"] == 1

    anyio.run(_run_client)


def test_long_pdf_auto_batched_parse_embed_and_merge(tmp_path: Path) -> None:
    """Verify PDFs > 50 pages automatically parse, chunk, and embed in 30-page batches and merge seamlessly."""
    import io
    from PIL import Image

    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    # Build a 75-page PDF (2 scanned pages on p.50-51 + Chinese/English text across 3 batches)
    img = Image.new("RGB", (180, 180), color=(235, 235, 235))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    png_bytes = buf.getvalue()

    pdf_path = cfg.theory_dir / "long_monograph_75p.pdf"
    doc = pymupdf.open()
    for page_num in range(1, 76):
        page = doc.new_page()
        if page_num == 1:
            txt = "1. 第一章 理论起点\n这是第一页的核心理论定义，讨论制度嵌入性与基层治理。"
        elif page_num == 35:
            txt = "第35页关键论点：地方政府在项目制中形成打包整合策略，以应对条块分割。"
        elif page_num in (50, 51):
            page.insert_image(pymupdf.Rect(50, 50, 230, 230), stream=png_bytes)
            continue
        elif page_num == 75:
            txt = "第75页结语：跨批次完整合并后的最终结论段落，验证长文献尾部无遗漏。"
        else:
            txt = f"第{page_num}页正文：关于乡村治理结构、公共服务供给与组织韧性的常规论述段落。"
        page.insert_text((72, 72), txt, fontname="china-s", fontsize=11)
    doc.set_metadata({"title": "75页长专著测试", "author": "测试作者"})
    doc.save(str(pdf_path))
    doc.close()

    progress_events: list[dict] = []
    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    try:
        report = engine.sync_theory(progress_cb=progress_events.append)
        assert report.added == ["long_monograph_75p.pdf"]
        assert len(report.batched_files) == 1
        meta = report.batched_files[0]
        assert meta["page_count"] == 75
        assert meta["batches"] == 3
        assert meta["batch_pages"] == 30

        # Progress events reflect 3 clean page ranges: 1-30, 31-60, 61-75
        assert [(e["batch_index"], e["total_batches"], e["page_start"], e["page_end"]) for e in progress_events] == [
            (1, 3, 1, 30),
            (2, 3, 31, 60),
            (3, 3, 61, 75),
        ]

        # Merged into ONE unified document with contiguous chunk_index and accurate total scanned warning
        docs = engine.theory_store.list_documents()
        assert len(docs) == 1
        assert docs[0]["page_count"] == 75
        assert any("2/75 页疑似扫描图片" in w for w in docs[0]["warnings"])

        excerpt = engine.theory_store.read_document_excerpt(
            doc_id=docs[0]["doc_id"], start_chunk=0, limit=30
        )
        assert excerpt is not None
        total_chunks = docs[0]["chunk_count"]
        indices: list[int] = []
        cursor = 0
        while cursor is not None:
            ex = engine.theory_store.read_document_excerpt(
                doc_id=docs[0]["doc_id"], start_chunk=cursor, limit=30
            )
            assert ex is not None
            indices.extend(c["chunk_index"] for c in ex["chunks"])
            cursor = ex["next_start_chunk"]
        assert indices == list(range(total_chunks))

        # Page 35 in Batch 2 inherits heading from Page 1 in Batch 1
        h35 = engine.search_theory("打包整合策略", mode="keyword", top_k=3)
        assert any("第35页关键论点" in h.content for h in h35)
        hit35 = next(h for h in h35 if "第35页关键论点" in h.content)
        assert hit35.section == "1. 第一章 理论起点"
        assert hit35.location.startswith("p.")
        p_parts = [int(x) for x in hit35.location[2:].split("-")]
        assert p_parts[0] <= 35 <= p_parts[-1]

        # Page 75 in Batch 3 is seamlessly searchable
        h75 = engine.search_theory("跨批次完整合并后的最终结论", mode="keyword", top_k=3)
        assert any("第75页结语" in h.content for h in h75)
        hit75 = next(h for h in h75 if "第75页结语" in h.content)
        p75_parts = [int(x) for x in hit75.location[2:].split("-")]
        assert p75_parts[0] <= 75 <= p75_parts[-1]

        # Boundary chunk context across Batch 1 -> Batch 2 (page 30 -> 31) is continuous
        h30 = engine.search_theory("第30页正文", mode="keyword", top_k=3)
        hit30 = next(h for h in h30 if "第30页正文" in h.content)
        ctx = engine.theory_store.get_chunk_context(
            doc_id=hit30.doc_id, chunk_index=hit30.chunk_index, window=2
        )
        assert ctx is not None
        joined_ctx = "\n".join(c["content"] for c in ctx["chunks"])
        assert "第30页正文" in joined_ctx and "第31页正文" in joined_ctx
    finally:
        engine.close()
