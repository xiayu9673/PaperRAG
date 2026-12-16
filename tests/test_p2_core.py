"""Comprehensive P2 regression test suite for Core RAG Engine & Tooling (P2-01 ~ P2-11)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import numpy as np
import pymupdf
import pytest
from docx import Document as DocxDocument

from paper_rag import cli, embedder, llm_client, local_ocr, mcp_server, model_cache, oxr_client
from paper_rag.chunker import TextChunk, chunk_primary_document, chunk_theory_document
from paper_rag.config import LlmConfig, OxrConfig, load_config
from paper_rag.indexer import DualKnowledgeEngine, _has_real_ocr_body
from paper_rag.parsers import (
    ParsedBlock,
    ParsedDocument,
    extract_front_page_metadata,
    parse_document,
)
from paper_rag.pdf_tools import inspect_pdf_toc, slice_pdf_pages
from paper_rag.reranker import LocalReranker
from paper_rag.ris_importer import (
    _strip_html_note,
    decode_ris_bytes,
    import_ris_records,
    parse_ris_text,
    resolve_attachment_path,
)
from paper_rag.store import KnowledgeBaseStore
from paper_rag.studio_db import StudioStore


# ---------------------------------------------------------------------------
# Shared deterministic offline helpers
# ---------------------------------------------------------------------------
class _DeterministicEmbedder:
    def __init__(self, model_name: str = "fake-model-a", dim: int = 8) -> None:
        self._model_name = model_name
        self._dim = dim
        self.doc_calls = 0
        self.query_calls = 0

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def is_loaded(self) -> bool:
        return True

    @property
    def dim(self) -> int:
        return self._dim

    def _vec(self, text: str) -> np.ndarray:
        arr = np.zeros((self._dim,), dtype=np.float32)
        for ch in text:
            arr[ord(ch) % self._dim] += 1.0
        norm = float(np.linalg.norm(arr))
        if norm > 0:
            arr /= norm
        else:
            arr[0] = 1.0
        return arr

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        self.doc_calls += 1
        if not texts:
            return np.zeros((0, self._dim), dtype=np.float32)
        return np.vstack([self._vec(t) for t in texts]).astype(np.float32)

    def embed_query(self, query: str) -> np.ndarray:
        self.query_calls += 1
        return self._vec(query)


def _write_test_config(root: Path, *, embedding_model: str = "fake-model-a", idle: int = 900) -> Path:
    cfg_path = root / "config.toml"
    cfg_path.write_text(
        f"""
[paths]
theory_dir = "kb/theory"
primary_dir = "kb/primary"
index_dir = "data/index"
model_cache_dir = "data/cache"

[embedding]
model_name = "{embedding_model}"
idle_unload_seconds = {idle}

[reranker]
enabled = false
model_name = "BAAI/bge-reranker-v2-m3-int8"
idle_unload_seconds = {idle}
""".strip()
        + "\n",
        encoding="utf-8",
    )
    return cfg_path


def _create_pdf(path: Path, pages: list[str], *, user_pw: str | None = None, toc: list | None = None) -> None:
    doc = pymupdf.open()
    for text in pages:
        pg = doc.new_page()
        if text:
            pg.insert_text((72, 72), text)
    if toc:
        doc.set_toc(toc)
    if user_pw:
        doc.save(
            str(path),
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            user_pw=user_pw,
            owner_pw="owner_secret",
        )
    else:
        doc.save(str(path))
    doc.close()


# ---------------------------------------------------------------------------
# P2-01: DOCX merged cells dedup, nested tables, footnotes & comments
# ---------------------------------------------------------------------------
def test_p2_01_docx_merged_cells_nested_tables_footnotes_and_comments(tmp_path: Path) -> None:
    docx_path = tmp_path / "academic_table.docx"
    doc = DocxDocument()
    doc.add_heading("实证分析", level=1)
    doc.add_paragraph("正文段落。")

    # Table with horizontal merge (3 cols) + vertical merge (2 rows) + nested table
    tbl = doc.add_table(rows=3, cols=3)
    tbl.cell(0, 0).text = "合并表头ALPHA"
    tbl.cell(0, 0).merge(tbl.cell(0, 2))
    tbl.cell(1, 0).text = "纵向合并BETA"
    tbl.cell(1, 0).merge(tbl.cell(2, 0))
    tbl.cell(1, 1).text = "单元格11"
    tbl.cell(1, 2).text = "单元格12"
    tbl.cell(2, 1).text = "单元格21"
    # Nested table inside cell(2, 2)
    nested = tbl.cell(2, 2).add_table(rows=1, cols=2)
    nested.cell(0, 0).text = "嵌套左"
    nested.cell(0, 1).text = "嵌套右"
    doc.save(str(docx_path))

    # Inject OOXML footnotes.xml and comments.xml into the .docx zip package
    patched_path = tmp_path / "academic_table_with_notes.docx"
    footnotes_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '  <w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:t>---</w:t></w:r></w:p></w:footnote>'
        '  <w:footnote w:id="1"><w:p><w:r><w:t>这是重要脚注内容。</w:t></w:r></w:p></w:footnote>'
        "</w:footnotes>"
    )
    comments_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:comments xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '  <w:comment w:id="0" w:author="审稿人甲"><w:p><w:r><w:t>请核实样本年份。</w:t></w:r></w:p></w:comment>'
        "</w:comments>"
    )
    with zipfile.ZipFile(docx_path, "r") as zin, zipfile.ZipFile(patched_path, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                text = data.decode("utf-8").replace(
                    "</Types>",
                    '<Override PartName="/word/footnotes.xml" '
                    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/>'
                    '<Override PartName="/word/comments.xml" '
                    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>'
                    "</Types>",
                )
                data = text.encode("utf-8")
            elif item.filename == "word/_rels/document.xml.rels":
                text = data.decode("utf-8").replace(
                    "</Relationships>",
                    '<Relationship Id="rId901" '
                    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes" '
                    'Target="footnotes.xml"/>'
                    '<Relationship Id="rId902" '
                    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments" '
                    'Target="comments.xml"/>'
                    "</Relationships>",
                )
                data = text.encode("utf-8")
            zout.writestr(item, data)
        zout.writestr("word/footnotes.xml", footnotes_xml.encode("utf-8"))
        zout.writestr("word/comments.xml", comments_xml.encode("utf-8"))

    parsed = parse_document(patched_path)
    joined = "\n".join(b.text for b in parsed.blocks)

    # Merged cells must appear only once (not 3x horizontally or 2x vertically)
    assert joined.count("合并表头ALPHA") == 1
    assert joined.count("纵向合并BETA") == 1
    # Nested table content extracted
    assert "嵌套左" in joined and "嵌套右" in joined
    # Footnote and comment extracted; separator skipped
    assert "这是重要脚注内容。" in joined
    assert "请核实样本年份。" in joined
    assert "审稿人甲" in joined
    assert "---" not in joined


# ---------------------------------------------------------------------------
# P2-02: UTF-16 BOM, Markdown fences, .txt '#', English authors, encrypted PDF
# ---------------------------------------------------------------------------
def test_p2_02_utf16_markdown_fences_txt_hash_english_authors_and_encrypted_pdf(tmp_path: Path) -> None:
    # 1. UTF-16 LE & BE with BOM
    utf16_le = tmp_path / "note_le.txt"
    utf16_le.write_bytes("访谈记录：基层治理与制度缝隙\n第一行内容".encode("utf-16"))
    parsed_le = parse_document(utf16_le)
    assert not parsed_le.warnings
    assert "访谈记录：基层治理与制度缝隙" in parsed_le.blocks[0].text

    utf16_be = tmp_path / "note_be.txt"
    utf16_be.write_bytes(b"\xfe\xff" + "田野笔记：乡村实践".encode("utf-16-be"))
    parsed_be = parse_document(utf16_be)
    assert not parsed_be.warnings
    assert "田野笔记：乡村实践" in parsed_be.blocks[0].text

    # 2. Markdown skips '#' inside ``` and ~~~ fenced code blocks
    md_path = tmp_path / "code_doc.md"
    md_path.write_text(
        "```python\n"
        "# fake title inside backtick fence\n"
        "x = 1\n"
        "```\n\n"
        "# 真实论文标题\n\n"
        "~~~bash\n"
        "# fake heading inside tilde fence\n"
        "echo hi\n"
        "~~~\n\n"
        "## 真正章节\n\n"
        "正文内容。\n",
        encoding="utf-8",
    )
    parsed_md = parse_document(md_path)
    assert parsed_md.title == "真实论文标题"
    sections = {b.section for b in parsed_md.blocks}
    assert "fake title inside backtick fence" not in sections
    assert "fake heading inside tilde fence" not in sections
    assert "真正章节" in sections

    # 3. Plain .txt never treats '#' as Markdown heading or title
    txt_path = tmp_path / "raw_interview.txt"
    txt_path.write_text("# 访谈编号01\n受访者：这是原话内容。\n# 补充备注\n继续记录。\n", encoding="utf-8")
    parsed_txt = parse_document(txt_path)
    assert parsed_txt.title == "raw_interview"
    assert all(b.section == "" for b in parsed_txt.blocks)

    # 4. English author names preserved whole; Chinese space-separated authors split
    meta_en = extract_front_page_metadata("Author: Michael Lipsky\nPublished 1980")
    assert meta_en["author"] == "Michael Lipsky"

    meta_en_multi = extract_front_page_metadata("Authors: Michael Lipsky, Elinor Ostrom and James Q. Wilson")
    assert meta_en_multi["author"] == "Michael Lipsky、Elinor Ostrom、James Q. Wilson"

    meta_zh_space = extract_front_page_metadata("作者：朱云云 姚富坤\n2023年 第2期")
    assert meta_zh_space["author"] == "朱云云、姚富坤"

    # 5. Encrypted PDF outputs exactly ONE clear warning (not per-page spam)
    enc_pdf = tmp_path / "locked_5pages.pdf"
    _create_pdf(enc_pdf, [f"Secret page {i}" for i in range(5)], user_pw="pass123")
    parsed_enc = parse_document(enc_pdf)
    assert parsed_enc.blocks == []
    assert len(parsed_enc.warnings) == 1
    assert "加密" in parsed_enc.warnings[0]


# ---------------------------------------------------------------------------
# P2-03: SQL LIKE escaping + non-ASCII casefold exact_phrase
# ---------------------------------------------------------------------------
def test_p2_03_store_like_escape_and_non_ascii_exact_phrase_casefold(tmp_path: Path) -> None:
    store = KnowledgeBaseStore(tmp_path / "theory.db", "theory")
    emb = _DeterministicEmbedder()
    try:
        docs = [
            ("doc_pct.md", "增长率 100% 报告", "Author_A", "经济增长达到 100% 水平。"),
            ("doc_under.md", "sub_name 分析", "Author B", "下划线命名 sub_name 说明。"),
            ("doc_bs.md", r"path\slash 文献", "Author C", r"反斜杠 path\slash 内容。"),
            ("doc_accent.md", "European Governance", "Author D", "Public policy in CAFÉ society and ÜBER institutions."),
        ]
        for fname, title, author, body in docs:
            chunks = [TextChunk(chunk_index=0, content=body, section="", location="L1", line_start=1, line_end=1)]
            vecs = emb.embed_documents([body])
            store.upsert_document(
                source_path=str(tmp_path / fname),
                relative_path=fname,
                file_hash=fname,
                file_mtime=1.0,
                title=title,
                author=author,
                topic="01_理论",
                project="",
                sub_kb="01_理论",
                page_count=0,
                warnings=[],
                chunks=chunks,
                embeddings=vecs,
            )

        # keyword='%' must NOT match all 4 documents!
        pct_docs = store.list_documents(keyword="%")
        assert [d["relative_path"] for d in pct_docs] == ["doc_pct.md"]

        under_docs = store.list_documents(keyword="_")
        assert {d["relative_path"] for d in under_docs} == {"doc_pct.md", "doc_under.md", "doc_bs.md", "doc_accent.md"}
        # Every relative_path has '_', test author/title unique escape with literal '100%' and 'sub_'
        assert [d["relative_path"] for d in store.list_documents(keyword="sub_")] == ["doc_under.md"]
        assert [d["relative_path"] for d in store.list_documents(keyword="\\")] == ["doc_bs.md"]

        # doc_filter='%' must ONLY match doc_pct.md
        pct_hits = store.search("增长", embedder=emb, doc_filter="%", mode="hybrid")
        assert [h.relative_path for h in pct_hits] == ["doc_pct.md"]

        # Non-ASCII exact_phrase casefold: 'café' matches 'CAFÉ', 'über' matches 'ÜBER'
        cafe_hits = store.search("policy", embedder=emb, exact_phrase="café", mode="hybrid")
        assert [h.relative_path for h in cafe_hits] == ["doc_accent.md"]

        uber_kw_hits = store.search("institutions", embedder=None, exact_phrase="über", mode="keyword")
        assert [h.relative_path for h in uber_kw_hits] == ["doc_accent.md"]

        # Non-matching non-ASCII exact phrase returns empty
        miss_hits = store.search("policy", embedder=emb, exact_phrase="naïve", mode="hybrid")
        assert miss_hits == []
    finally:
        store.close()


# ---------------------------------------------------------------------------
# P2-04: idle_unload_seconds=1, reload embedding config, BGE offline msg, model_cache CLI
# ---------------------------------------------------------------------------
def test_p2_04_idle_unload_reload_embedding_bge_offline_and_model_cache_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. idle_unload_seconds=1 must NOT immediately unload when elapsed ~ 0
    le = embedder.LocalEmbedder(model_name="fake-qwen", idle_unload_seconds=1)
    lr = LocalReranker(model_name="fake-bge", idle_unload_seconds=1)
    try:
        le._model = object()
        le._last_used_at = time.monotonic()
        le._maybe_unload()
        assert le.is_loaded is True

        le._last_used_at = time.monotonic() - 1.05
        le._maybe_unload()
        assert le.is_loaded is False

        lr._model = object()
        lr._last_used_at = time.monotonic()
        lr._maybe_unload()
        assert lr.is_loaded is True

        lr._last_used_at = time.monotonic() - 1.05
        lr._maybe_unload()
        assert lr.is_loaded is False
    finally:
        le.unload()
        lr.unload()

    # 2. reload_config_if_changed refreshes embedding config & LocalEmbedder
    cfg_path = _write_test_config(tmp_path, embedding_model="BAAI/model-v1", idle=600)
    cfg = load_config(cfg_path)
    engine = DualKnowledgeEngine(cfg)
    try:
        assert engine.config.embedding.model_name == "BAAI/model-v1"
        assert engine.embedder.model_name == "BAAI/model-v1"

        _write_test_config(tmp_path, embedding_model="BAAI/model-v2", idle=120)
        new_mtime = cfg_path.stat().st_mtime + 5.0
        os.utime(cfg_path, (new_mtime, new_mtime))
        engine.reload_config_if_changed()

        assert engine.config.embedding.model_name == "BAAI/model-v2"
        assert engine.config.embedding.idle_unload_seconds == 120
        assert engine.embedder.model_name == "BAAI/model-v2"
    finally:
        engine.close()

    # 3. Missing BGE cache in offline mode raises clear Chinese RuntimeError
    from huggingface_hub import constants as hf_constants

    monkeypatch.setattr(hf_constants, "HF_HUB_OFFLINE", True)
    empty_cache = tmp_path / "empty_bge_cache"
    empty_cache.mkdir()
    offline_rr = LocalReranker(cache_dir=empty_cache)
    with pytest.raises(RuntimeError, match="离线模式"):
        offline_rr._repair_truncated_cache(empty_cache / "fastembed")

    # 4. model_cache works both as `python -m paper_rag.model_cache` and direct script
    res_mod = subprocess.run(
        [sys.executable, "-m", "paper_rag.model_cache", str(cfg_path)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res_mod.returncode == 0, res_mod.stderr
    mod_data = json.loads(res_mod.stdout)
    assert "qwen" in mod_data and "bge" in mod_data

    script_path = Path(model_cache.__file__).resolve()
    res_script = subprocess.run(
        [sys.executable, str(script_path), str(cfg_path)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res_script.returncode == 0, res_script.stderr
    script_data = json.loads(res_script.stdout)
    assert "qwen" in script_data and "bge" in script_data


# ---------------------------------------------------------------------------
# P2-05: chunker validation, _has_real_ocr_body header strip, early model mismatch
# ---------------------------------------------------------------------------
def test_p2_05_chunker_bounds_ocr_body_header_strip_and_early_model_mismatch(tmp_path: Path) -> None:
    # 1. chunker guards chunk_size <= 0 and ensures chunk_overlap < chunk_size
    sample_doc = ParsedDocument(
        source_path=tmp_path / "doc.md",
        title="Test",
        blocks=[ParsedBlock(text="第一句学术论证。第二句机制解释。第三句经验发现。" * 5, line_start=1, line_end=1)],
    )
    with pytest.raises(ValueError):
        chunk_theory_document(sample_doc, chunk_size=0, chunk_overlap=10)
    with pytest.raises(ValueError):
        chunk_primary_document(sample_doc, chunk_size=-20, chunk_overlap=5)

    # overlap >= chunk_size must be clamped cleanly (< chunk_size) without hanging
    chunks = chunk_theory_document(sample_doc, chunk_size=40, chunk_overlap=120)
    assert len(chunks) >= 2
    assert all(c.content.strip() for c in chunks)

    # 2. _has_real_ocr_body handles '---' in filename and in body safely
    fname_dashes = tmp_path / "report---2024.ocr.md"
    fname_dashes.write_text(
        "# report---2024\n\n"
        "> **本地离线 OCR 派生稿**（纯本地运行）\n"
        "> - 原文件：`report---2024.pdf`\n\n"
        "---\n\n"
        "## [原文页码 p.1]\n\n"
        "<!-- 本地 OCR 未识别到文本内容 -->\n",
        encoding="utf-8",
    )
    assert _has_real_ocr_body(fname_dashes) is False

    body_before_hr = tmp_path / "plain.ocr.md"
    body_before_hr.write_text(
        "这是位于分隔线之前的真实正文内容。\n\n---\n\n<!-- 本地 OCR 未识别到文本内容 -->\n",
        encoding="utf-8",
    )
    assert _has_real_ocr_body(body_before_hr) is True

    yaml_fm_real = tmp_path / "yaml_real.ocr.md"
    yaml_fm_real.write_text("---\nsource: scan.pdf\n---\n\n真正识别出的正文内容。\n", encoding="utf-8")
    assert _has_real_ocr_body(yaml_fm_real) is True

    yaml_fm_empty = tmp_path / "yaml_empty.ocr.md"
    yaml_fm_empty.write_text("---\nsource: scan.pdf\n---\n\n<!-- OXR 未识别到文本内容 -->\n", encoding="utf-8")
    assert _has_real_ocr_body(yaml_fm_empty) is False

    # 3. Model mismatch detected BEFORE parsing/embedding any file
    cfg = load_config(_write_test_config(tmp_path, embedding_model="model-a"))
    emb_a = _DeterministicEmbedder(model_name="model-a", dim=8)
    engine = DualKnowledgeEngine(cfg, embedder=emb_a)
    try:
        (cfg.theory_dir / "p1.md").write_text("# 论文1\n\n基层治理理论探讨。", encoding="utf-8")
        rep1 = engine.sync_theory()
        assert len(rep1.added) == 1

        # Add a new file and swap embedder to model-b without force_reindex
        (cfg.theory_dir / "p2.md").write_text("# 论文2\n\n制度逻辑与行动者策略。", encoding="utf-8")
        emb_b = _DeterministicEmbedder(model_name="model-b", dim=16)
        engine.embedder = emb_b
        with pytest.raises(RuntimeError, match="was indexed with model"):
            engine.sync_theory(force_reindex=False)
        # Crucially, zero embedding calls were wasted!
        assert emb_b.doc_calls == 0
        assert emb_b.query_calls == 0
    finally:
        engine.close()


# ---------------------------------------------------------------------------
# P2-06: force_reindex preserves 0-chunk warnings & single-project isolation
# ---------------------------------------------------------------------------
def test_p2_06_force_reindex_preserves_zero_chunk_warnings_and_single_project_isolation(tmp_path: Path) -> None:
    cfg = load_config(_write_test_config(tmp_path, embedding_model="model-a"))
    emb_a = _DeterministicEmbedder(model_name="model-a", dim=8)
    engine = DualKnowledgeEngine(cfg, embedder=emb_a)
    try:
        # 1. Theory KB: 0-chunk blank PDF sorts BEFORE normal markdown file
        blank_pdf = cfg.theory_dir / "00_blank.pdf"
        _create_pdf(blank_pdf, [""])
        normal_md = cfg.theory_dir / "01_theory.md"
        normal_md.write_text("# 制度分析\n\n这是一段可正常切分的理论文献内容。", encoding="utf-8")

        engine.sync_theory()
        # Switch model and force_reindex=True
        emb_b = _DeterministicEmbedder(model_name="model-b", dim=12)
        engine.embedder = emb_b
        rep = engine.sync_theory(force_reindex=True)
        assert rep.model_reset is True
        docs = {d["relative_path"]: d for d in engine.theory_store.list_documents()}
        assert "00_blank.pdf" in docs
        assert "01_theory.md" in docs
        assert docs["00_blank.pdf"]["chunk_count"] == 0
        assert docs["00_blank.pdf"]["warnings"], "0-chunk PDF warning record must be preserved after model reset"
        assert engine.theory_store.get_meta("embedding_model") == "model-b"
        assert engine.theory_store.get_meta("embedding_dim") == "12"

        # 2. Primary KB: single-project force_reindex preserves other projects when model unchanged
        proj_a = cfg.primary_dir / "proj_a"
        proj_b = cfg.primary_dir / "proj_b"
        proj_a.mkdir(parents=True)
        proj_b.mkdir(parents=True)
        (proj_a / "a1.md").write_text("受访者A：这是项目A的一手访谈记录。", encoding="utf-8")
        (proj_b / "b1.md").write_text("受访者B：这是项目B的一手访谈记录。", encoding="utf-8")

        engine.embedder = emb_a
        engine.sync_primary()
        assert len(engine.primary_store.list_documents(project="proj_a")) == 1
        assert len(engine.primary_store.list_documents(project="proj_b")) == 1

        # Force reindex ONLY proj_a with same model -> proj_b untouched!
        rep_a = engine.sync_primary(project="proj_a", force_reindex=True)
        assert rep_a.model_reset is False
        assert len(engine.primary_store.list_documents(project="proj_a")) == 1
        b_docs_after = engine.primary_store.list_documents(project="proj_b")
        assert len(b_docs_after) == 1
        assert b_docs_after[0]["chunk_count"] >= 1

        # When model ACTUALLY changes on single-project force_reindex -> DB reset + explicit warning
        engine.embedder = emb_b
        rep_reset = engine.sync_primary(project="proj_a", force_reindex=True)
        assert rep_reset.model_reset is True
        assert any("库级重置" in w for item in rep_reset.warnings for w in item["warnings"])
        assert len(engine.primary_store.list_documents(project="proj_a")) == 1
    finally:
        engine.close()


# ---------------------------------------------------------------------------
# P2-07: Symlink PDF OCR / OXR writes derived .md into symlink entry dir
# ---------------------------------------------------------------------------
def test_p2_07_symlink_pdf_ocr_and_oxr_write_to_entry_dir(tmp_path: Path) -> None:
    outside_dir = tmp_path / "external_raw"
    kb_dir = tmp_path / "kb_theory"
    outside_dir.mkdir()
    kb_dir.mkdir()

    real_pdf = outside_dir / "origin_scan.pdf"
    _create_pdf(real_pdf, ["scanned placeholder"])
    link_pdf = kb_dir / "linked_paper.pdf"
    try:
        os.symlink(real_pdf, link_pdf)
    except OSError:
        pytest.skip("OS does not permit creating symlinks without elevated privileges")

    # Local OCR
    ocr_res = local_ocr.parse_pdf_with_local_ocr(
        link_pdf,
        cache_dir=tmp_path / "cache",
        ocr_images_fn=lambda imgs: ["本地识别出的清晰正文" for _ in imgs],
    )
    assert ocr_res.output_md == kb_dir.resolve() / "linked_paper.ocr.md"
    assert ocr_res.output_md.is_file()
    assert not (outside_dir / "origin_scan.ocr.md").exists()
    assert not (outside_dir / "linked_paper.ocr.md").exists()

    # Cloud OXR
    oxr_res = oxr_client.parse_pdf_with_oxr(
        link_pdf,
        OxrConfig(base_url="https://example.com", api_key="sk-test"),
        transport_fn=lambda **_: {"code": 200, "data": {"markdown": "云端解析出的正文"}},
    )
    assert oxr_res.output_md == kb_dir.resolve() / "linked_paper.oxr.md"
    assert oxr_res.output_md.is_file()
    assert not (outside_dir / "origin_scan.oxr.md").exists()
    assert not (outside_dir / "linked_paper.oxr.md").exists()


# ---------------------------------------------------------------------------
# P2-08: Linear HTML error sanitization (no quadratic regex backtracking)
# ---------------------------------------------------------------------------
def test_p2_08_oxr_sanitize_http_error_linear_no_redos() -> None:
    html_err = (
        "<html><head><style>body{color:red}</style>"
        "<script>var x = 'secret';</script></head>"
        "<body><h1>502 Bad Gateway</h1><p>Tom &amp; Jerry &#x27;error&#x27;</p></body></html>"
    )
    cleaned = oxr_client._sanitize_http_error_text(html_err, "Bad Gateway")
    assert cleaned == "502 Bad Gateway Tom & Jerry 'error'"
    assert "color:red" not in cleaned
    assert "secret" not in cleaned

    for payload in [
        "<script>" * 1000 + "payload",
        "<style>" + "<" * 8000,
        "<div " + "a=" * 4000,
    ]:
        t0 = time.perf_counter()
        out = oxr_client._sanitize_http_error_text(payload, "Gateway Error")
        elapsed = time.perf_counter() - t0
        assert elapsed < 0.5
        assert out == "Gateway Error"

    assert (
        oxr_client._sanitize_http_error_text("502 Bad Gateway <div class='unclosed", "Fallback")
        == "502 Bad Gateway"
    )
    assert oxr_client._sanitize_http_error_text("Error: a < b", "Fallback") == "Error: a < b"


# ---------------------------------------------------------------------------
# P2-09: MCP param validation, add_kb_gap project validation, CLI config & errors
# ---------------------------------------------------------------------------
def test_p2_09_mcp_validation_gap_project_and_cli_config_error_handling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    proj_dir = cfg.primary_dir / "rural_2026"
    proj_dir.mkdir(parents=True)
    (cfg.theory_dir / "doc1.md").write_text("# 标题\n\n第一段内容。\n\n第二段内容。", encoding="utf-8")

    emb = _DeterministicEmbedder()
    engine = DualKnowledgeEngine(cfg, embedder=emb)
    try:
        engine.sync_theory()
        doc_id = engine.theory_store.list_documents()[0]["doc_id"]

        monkeypatch.setattr(mcp_server, "_engine", engine)
        server = mcp_server.create_server()
        tools = {t.name: t.fn for t in server._tool_manager.list_tools()}

        # Negative / out-of-range checks for get_chunk_context
        assert "不能为负数" in tools["get_chunk_context"](kb="theory", doc_id=doc_id, chunk_index=-1)
        assert "window" in tools["get_chunk_context"](kb="theory", doc_id=doc_id, chunk_index=0, window=-1)
        assert "window" in tools["get_chunk_context"](kb="theory", doc_id=doc_id, chunk_index=0, window=99)
        assert "超出文档范围" in tools["get_chunk_context"](kb="theory", doc_id=doc_id, chunk_index=99)

        # Negative / out-of-range checks for read_document_excerpt
        assert "不能为负数" in tools["read_document_excerpt"](kb="theory", doc_id=doc_id, start_chunk=-2)
        assert "limit" in tools["read_document_excerpt"](kb="theory", doc_id=doc_id, start_chunk=0, limit=0)
        assert "limit" in tools["read_document_excerpt"](kb="theory", doc_id=doc_id, start_chunk=0, limit=99)
        assert "超出文档范围" in tools["read_document_excerpt"](kb="theory", doc_id=doc_id, start_chunk=50)

        # add_kb_gap validation: primary requires existing project; theory clears project
        empty_proj_res = json.loads(tools["add_kb_gap"](kb="primary", title="缺访谈", project=""))
        assert empty_proj_res["ok"] is False

        bad_proj_res = json.loads(tools["add_kb_gap"](kb="primary", title="缺访谈", project="ghost_proj"))
        assert bad_proj_res["ok"] is False

        ok_primary = json.loads(tools["add_kb_gap"](kb="primary", title="缺访谈", project="rural_2026"))
        assert ok_primary["item"]["project"] == "rural_2026"

        ok_theory = json.loads(
            tools["add_kb_gap"](kb="theory", title="缺经典综述", project="should_be_cleared")
        )
        assert ok_theory["item"]["project"] == ""
    finally:
        engine.close()

    # CLI: explicit missing --config errors cleanly without creating directories
    missing_cfg = tmp_path / "does_not_exist" / "config.toml"
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["--config", str(missing_cfg), "status"])
    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    assert "配置文件不存在" in captured.err
    assert "Traceback" not in captured.err
    assert not missing_cfg.parent.exists()

    # CLI: RuntimeError caught cleanly without raw Traceback
    monkeypatch.setattr(cli, "_cmd_status", lambda _args: (_ for _ in ()).throw(RuntimeError("模拟业务失败")))
    with pytest.raises(SystemExit) as exc_info2:
        cli.main(["--config", str(cfg_path), "status"])
    assert exc_info2.value.code == 1
    captured2 = capsys.readouterr()
    assert "模拟业务失败" not in captured2.err and "操作未完成" in captured2.err
    assert "Traceback" not in captured2.err


# ---------------------------------------------------------------------------
# P2-10: RIS UTF-16, L4, Windows relative paths & '#', untitled dedupe, HTML notes
# ---------------------------------------------------------------------------
def test_p2_10_ris_utf16_l4_win_paths_hash_untitled_dedupe_and_inequalities(tmp_path: Path) -> None:
    # 1. decode_ris_bytes UTF-16 LE & BE
    sample_ris = "TY  - JOUR\nTI  - 基层治理研究\nPY  - 2024\nER  -\n"
    assert "基层治理研究" in decode_ris_bytes(sample_ris.encode("utf-16"))
    assert "基层治理研究" in decode_ris_bytes(b"\xfe\xff" + sample_ris.encode("utf-16-be"))

    # 2. L4 attachment tag + Windows relative backslash path + '#' in filename + file:// with '#'
    base_dir = tmp_path / "zotero_export"
    att_dir = base_dir / "files" / "sub"
    att_dir.mkdir(parents=True)
    pdf_hash = att_dir / "Paper #1.pdf"
    pdf_hash.write_bytes(b"%PDF-1.4 dummy")
    pdf_l4 = att_dir / "Figure #2.pdf"
    pdf_l4.write_bytes(b"%PDF-1.4 l4 dummy")

    resolved_win, is_rel = resolve_attachment_path(r"files\sub\Paper #1.pdf", base_dir=base_dir)
    assert is_rel is True
    assert resolved_win == pdf_hash.resolve()

    resolved_uri, is_rel_uri = resolve_attachment_path(f"file://{pdf_hash.resolve()}", base_dir=base_dir)
    assert is_rel_uri is False
    assert resolved_uri == pdf_hash.resolve()

    ris_l4 = (
        "TY  - JOUR\n"
        "TI  - L4 Attachment Paper\n"
        r"L4  - files\sub\Figure #2.pdf" + "\n"
        "L4  - https://example.com/ignore_web\n"
        "ER  -\n"
    )
    recs_l4 = parse_ris_text(ris_l4, base_dir=base_dir)
    assert len(recs_l4) == 1
    assert recs_l4[0].attachment_status == "found"
    assert recs_l4[0].resolved_attachment == pdf_l4.resolve()

    # 3. Untitled records deduplication via content fingerprint / index fallback
    dest_dir = tmp_path / "dest_kb"
    dest_dir.mkdir()
    studio = StudioStore(tmp_path / "studio.db")
    try:
        # Two different untitled records imported separately (both index=0!) must NOT falsely dedupe
        rec_u1 = parse_ris_text("TY  - BOOK\nAU  - 张三\nER  -\n")
        rec_u2 = parse_ris_text("TY  - JOUR\nAU  - 李四\nER  -\n")
        res1 = import_ris_records(
            records=rec_u1, dest_dir=dest_dir, root_dir=dest_dir, kb="theory", project="", studio_store=studio
        )
        res2 = import_ris_records(
            records=rec_u2, dest_dir=dest_dir, root_dir=dest_dir, kb="theory", project="", studio_store=studio
        )
        assert len(res1["imported_cards"]) == 1
        assert len(res2["imported_cards"]) == 1
        assert res2["skipped_duplicates"] == []

        # Re-importing the exact same untitled record even at a different index IS deduplicated
        rec_u1_reordered = parse_ris_text("TY  - JOUR\nTI  - 占位\nER  -\nTY  - BOOK\nAU  - 张三\nER  -\n")
        res3 = import_ris_records(
            records=rec_u1_reordered,
            dest_dir=dest_dir,
            root_dir=dest_dir,
            kb="theory",
            project="",
            studio_store=studio,
            selected_indices={1},
        )
        assert len(res3["skipped_duplicates"]) == 1

        # Two completely empty untitled records in one batch use index fallback -> not falsely deduped
        rec_blanks = parse_ris_text("TY  - GEN\nER  -\nTY  - GEN\nER  -\n")
        res4 = import_ris_records(
            records=rec_blanks, dest_dir=dest_dir, root_dir=dest_dir, kb="theory", project="", studio_store=studio
        )
        assert len(res4["imported_cards"]) == 2
        assert res4["skipped_duplicates"] == []
    finally:
        studio.close()

    # 4. _strip_html_note preserves academic inequalities while stripping real HTML tags
    note = "<p>模型结果表明 <b>a &lt; b</b> 且 a < b 且 c > d，同时 p<0.05 且 r>0.3。</p><!-- hidden -->"
    stripped = _strip_html_note(note)
    assert stripped == "模型结果表明 a < b 且 a < b 且 c > d，同时 p<0.05 且 r>0.3。"


# ---------------------------------------------------------------------------
# P2-11: Boundary resilience across pdf_tools, local_ocr, oxr_client, llm_client
# ---------------------------------------------------------------------------
def test_p2_11_boundary_resilience_pdf_tools_local_ocr_oxr_llm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. pdf_tools: encrypted PDF, directory check, invalid/out-of-range/reversed TOC
    enc_pdf = tmp_path / "encrypted.pdf"
    _create_pdf(enc_pdf, ["p1", "p2"], user_pw="pw")
    with pytest.raises(ValueError, match="加密"):
        inspect_pdf_toc(enc_pdf)
    with pytest.raises(ValueError, match="加密"):
        slice_pdf_pages(enc_pdf, tmp_path / "out.pdf", page_start=1, page_end=1)

    fake_dir_pdf = tmp_path / "dir_as.pdf"
    fake_dir_pdf.mkdir()
    with pytest.raises(FileNotFoundError):
        inspect_pdf_toc(fake_dir_pdf)

    normal_pdf = tmp_path / "normal_toc.pdf"
    _create_pdf(normal_pdf, [f"Page {i}" for i in range(1, 7)])

    # Monkeypatch PyMuPDF get_toc to inject malformed, out-of-range, and reversed bookmarks
    orig_open = pymupdf.open

    class _WrappedDoc:
        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self._inner.close()

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def __len__(self):
            return len(self._inner)

        def __getitem__(self, idx):
            return self._inner[idx]

        def get_toc(self):
            return [
                [1, "无效负页", -1],
                [1, "越界页", 999],
                ["bad", "损坏项", "nan"],
                [1, "第二章", 4],
                [1, "第一章", 2],  # reversed order!
            ]

    monkeypatch.setattr(pymupdf, "open", lambda *a, **kw: _WrappedDoc(orig_open(*a, **kw)) if a else orig_open())
    try:
        info = inspect_pdf_toc(normal_pdf)
        assert info["toc_count"] == 2
        chapters = info["suggested_chapters"]
        assert [(c["title"], c["page_start"], c["page_end"]) for c in chapters] == [
            ("第一章", 2, 3),
            ("第二章", 4, 6),
        ]
        # Slicing still succeeds and rejects directory dest_path
        with pytest.raises(ValueError, match="目录"):
            slice_pdf_pages(normal_pdf, fake_dir_pdf, page_start=1, page_end=3)
        out_slice = tmp_path / "sliced.pdf"
        res_slice = slice_pdf_pages(normal_pdf, out_slice, page_start=1, page_end=5)
        assert res_slice["page_count"] == 5
        assert out_slice.is_file()
    finally:
        monkeypatch.setattr(pymupdf, "open", orig_open)

    # 2. local_ocr: Swift temp files have PID+random suffix & cleaned up; WinRT catches JSONDecodeError
    seen_cmd: list[str] = []

    def fake_swiftc_run(cmd, **kwargs):
        seen_cmd.extend(cmd)
        out_idx = cmd.index("-o") + 1
        Path(cmd[out_idx]).write_bytes(b"binary")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(local_ocr.shutil, "which", lambda name: "/usr/bin/swiftc" if name == "swiftc" else None)
    monkeypatch.setattr(local_ocr.subprocess, "run", fake_swiftc_run)
    bin_path = local_ocr._ensure_vision_binary(tmp_path / "ocr_cache")
    assert bin_path is not None and bin_path.is_file()
    pid_tag = f"_{os.getpid()}_"
    assert any(pid_tag in arg and arg.endswith(".swift") for arg in seen_cmd)
    assert any(pid_tag in arg and arg.endswith(".tmp") for arg in seen_cmd)
    # Temporary .swift and .tmp must be cleaned up
    assert list((tmp_path / "ocr_cache" / "vision_ocr").glob("*.swift")) == []
    assert list((tmp_path / "ocr_cache" / "vision_ocr").glob("*.tmp")) == []

    # WinRT OCR non-JSON stdout raises friendly RuntimeError (not raw JSONDecodeError)
    monkeypatch.setattr(
        local_ocr.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=0, stdout="WARNING: powershell noise", stderr=""),
    )
    with pytest.raises(RuntimeError, match="没有返回可用的识别结果") as local_error:
        local_ocr._run_windows_winrt_ocr_on_images([tmp_path / "p1.png"])

    assert "powershell noise" not in str(local_error.value)

    # 3. oxr_client: string code "200"/"0"/None + bounded 5xx retry
    monkeypatch.setattr(oxr_client.time, "sleep", lambda _s: None)

    for code_val in ("200", "0", 0, 200, None):
        assert oxr_client._is_oxr_success_code(code_val) is True
    assert oxr_client._is_oxr_success_code(500) is False
    assert oxr_client._is_oxr_success_code("500") is False

    attempts = {"n": 0}

    def fake_post_retry(self, url, **kwargs):
        attempts["n"] += 1
        if attempts["n"] < 3:
            return httpx.Response(502, text="<html>502 Bad Gateway</html>")
        return httpx.Response(200, json={"code": "200", "data": {"markdown": "重试后成功"}})

    monkeypatch.setattr(httpx.Client, "post", fake_post_retry)
    data = oxr_client._default_transport_call(
        url="https://example.com/api/v1/parse/sync",
        api_key="sk-test",
        filename="a.pdf",
        pdf_bytes=b"%PDF",
        timeout_seconds=10,
    )
    assert attempts["n"] == 3
    assert data["data"]["markdown"] == "重试后成功"

    # Exhausting 5xx retries raises RuntimeError after max_attempts
    attempts_fail = {"n": 0}

    def fake_post_503(self, url, **kwargs):
        attempts_fail["n"] += 1
        return httpx.Response(503, text="Service Unavailable")

    monkeypatch.setattr(httpx.Client, "post", fake_post_503)
    with pytest.raises(RuntimeError, match="云端暂时无法识别") as cloud_error:
        oxr_client._default_transport_call(
            url="https://example.com/api/v1/parse/sync",
            api_key="sk-test",
            filename="a.pdf",
            pdf_bytes=b"%PDF",
            timeout_seconds=10,
        )
    assert attempts_fail["n"] == oxr_client.OXR_MAX_5XX_RETRIES + 1
    assert "503" not in str(cloud_error.value) and "Service Unavailable" not in str(cloud_error.value)

    # 4. llm_client: unclosed <think>, ReadTimeout friendly message, small max_chars, long inventory truncation
    assert llm_client._strip_thinking_tags("前置答案<think>未闭合思考过程...") == "前置答案"
    assert llm_client._strip_thinking_tags("<think>完全未闭合") == ""
    assert llm_client._strip_thinking_tags("<think>已闭合</think>正式结论") == "正式结论"

    def fake_post_timeout(self, url, **kwargs):
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(httpx.Client, "post", fake_post_timeout)
    with pytest.raises(RuntimeError, match="没有及时回复"):
        llm_client._default_chat_transport(
            url="https://api.example.com/v1/chat/completions",
            api_key="sk-secret",
            model="deepseek-chat",
            messages=[{"role": "user", "content": "hi"}],
            timeout_seconds=15,
        )

    long_text = "学术正文段落。" * 500
    for budget in (200, 100, 50, 20, 5, 0):
        excerpt = llm_client._sample_document_excerpt(long_text, max_chars=budget)
        assert len(excerpt) <= budget, f"budget={budget} exceeded: len={len(excerpt)}"

    huge_inventory = [
        {
            "sub_kb": "01_核心理论",
            "title": f"文献标题_{i}_" + ("长标题" * 20),
            "year": "2024",
            "author": "张三",
            "tags": ["制度", "治理"],
            "snippet": "这是一段较长的文献摘要内容。" * 10,
        }
        for i in range(300)
    ]
    formatted_inv = llm_client._format_inventory_lines(huge_inventory)
    assert len(formatted_inv) <= llm_client.MAX_INVENTORY_CHARS_PER_KB + 120
    assert "截断" in formatted_inv

    captured_prompts: list[str] = []

    def capture_transport(**kwargs):
        captured_prompts.append(kwargs["messages"][1]["content"])
        return json.dumps({"writing_advice": "建议内容", "gaps": []})

    llm_client.generate_gaps_and_writing_advice(
        LlmConfig(provider="deepseek", base_url="https://api.deepseek.com/v1", api_key="sk-ok", model="deepseek-chat"),
        scope_label="全库",
        default_kb="theory",
        default_sub_kb="01_核心理论",
        research_topic="基层治理",
        theory_inventory=huge_inventory,
        primary_inventory=[],
        existing_gaps=[],
        transport_fn=capture_transport,
    )
    assert len(captured_prompts) == 1
    assert "截断" in captured_prompts[0]
