"""Tests for Paper RAG Studio Web API, sub-KB hierarchy, gap collaboration, security guards, and v2 cleaning hooks."""

from __future__ import annotations

import json
import os
import ssl
import time
from pathlib import Path

import anyio
import pymupdf
from mcp import ClientSession, StdioServerParameters, stdio_client
from starlette.testclient import TestClient

from paper_rag.config import add_mounted_primary_project, load_config
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.oxr_client import (
    OxrPayloadTooLargeError,
    _build_httpx_verify,
    _sanitize_http_error_text,
    _slice_pdf_bytes,
    parse_pdf_with_oxr,
)
from paper_rag.studio_db import StudioStore
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import (
    DeterministicTestEmbedder,
    DeterministicTestReranker,
    _resolve_mcp_command,
    _write_test_config,
)


def _make_pdf_bytes(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text, fontsize=11)
    data = doc.tobytes()
    doc.close()
    return data


def test_studio_web_api_subkb_upload_preview_move_trash_and_security(tmp_path: Path) -> None:
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    # Mount an external read-only fieldwork directory
    ext_dir = tmp_path / "external_fieldwork"
    (ext_dir / "01_访谈转录").mkdir(parents=True)
    (ext_dir / "01_访谈转录" / "ext_A01.md").write_text(
        "受访者A-01：外部只读挂载目录里的原话绝对不能被界面修改或删除。", encoding="utf-8"
    )
    add_mounted_primary_project(cfg_path, "ext_readonly", ext_dir)

    trash_dir = tmp_path / "mock_trash"
    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    engine.seed_theory_templates()
    engine.seed_primary_project_templates("default")

    app = create_app(engine=engine, trash_dir_override=trash_dir)
    try:
        with TestClient(app) as client:
            # 1. Static frontend & health
            assert client.get("/").status_code == 200
            home_html = client.get("/").text
            assert "Paper RAG Studio" in home_html or "个人rag知识库" in home_html
            assert client.get("/assets/styles.css").status_code == 200
            assert client.get("/assets/app.js").status_code == 200
            assert client.get("/api/health").json()["ok"] is True

            # 2. Overview detects seeded empty sub-KBs, external mount, and parsing config
            ov = client.get("/api/overview").json()
            assert ov["parsing"]["long_pdf_threshold_pages"] == 50
            assert ov["parsing"]["pdf_batch_pages"] == 30
            prog = client.get("/api/sync/progress")
            assert prog.status_code == 200
            assert prog.json()["running"] is False
            assert len(ov["theory"]["sub_kbs"]) == 4
            assert all(s["is_empty"] for s in ov["theory"]["sub_kbs"])
            ext_proj = [p for p in ov["primary"]["projects"] if p["project"] == "ext_readonly"][0]
            assert ext_proj["read_only"] is True
            assert ext_proj["file_count"] == 1

            # 3. Create depth-2 theory sub-KB
            r = client.post(
                "/api/subkb/create",
                json={
                    "kb": "theory",
                    "sub_kb": "01_核心理论/街头官僚",
                    "description": "Lipsky 及中国基层裁量文献",
                },
            )
            assert r.status_code == 200
            assert r.json()["sub_kb"] == "01_核心理论/街头官僚"

            # 4. Upload PDF + Markdown into sub-KBs with auto_sync
            pdf_bytes = _make_pdf_bytes("Street-level discretion and institutional interstices.")
            up_t = client.post(
                "/api/file/upload",
                data={"kb": "theory", "project": "", "sub_kb": "01_核心理论/街头官僚", "auto_sync": "true"},
                files=[("files", ("lipsky_note.pdf", pdf_bytes, "application/pdf"))],
            )
            assert up_t.status_code == 200
            assert up_t.json()["saved"] == ["01_核心理论/街头官僚/lipsky_note.pdf"]
            assert up_t.json()["sync_report"]["added_count"] == 1

            up_p = client.post(
                "/api/file/upload",
                data={"kb": "primary", "project": "default", "sub_kb": "04_反例与冲突材料", "auto_sync": "true"},
                files=[
                    (
                        "files",
                        (
                            "counter_B02.md",
                            "受访者B-02：我们村情况相反，数字化网格反而减轻了重复上报负担。".encode("utf-8"),
                            "text/markdown",
                        ),
                    )
                ],
            )
            assert up_p.status_code == 200
            assert up_p.json()["sync_report"]["added_count"] == 1

            # 5. Preview PDF raw inline + text/chunk preview + annotations
            prev_pdf = client.get(
                "/api/file/preview",
                params={"kb": "theory", "project": "", "rel_path": "01_核心理论/街头官僚/lipsky_note.pdf"},
            ).json()
            assert prev_pdf["preview_kind"] == "pdf"
            assert prev_pdf["chunk_count"] >= 1
            raw_pdf = client.get(prev_pdf["raw_url"])
            assert raw_pdf.status_code == 200
            assert raw_pdf.headers["content-type"].startswith("application/pdf")

            # Save annotations including clean_status on primary file
            ann_resp = client.put(
                "/api/annotations",
                json={
                    "kb": "primary",
                    "project": "default",
                    "relative_path": "04_反例与冲突材料/counter_B02.md",
                    "year_or_date": "2026-04",
                    "author_or_role": "村会计B-02",
                    "tags": ["数字化网格", "反例"],
                    "clean_status": "needs_review",
                    "note": "与A-03叙事构成B类立场分歧",
                },
            )
            assert ann_resp.status_code == 200
            assert ann_resp.json()["annotation"]["clean_status"] == "needs_review"

            # 6. Search filtered by primary sub_kb + tag + clean_status (with reranker on & off)
            s_hit = client.post(
                "/api/search",
                json={
                    "kb": "primary",
                    "project": "default",
                    "sub_kb": "04_反例与冲突材料",
                    "tag": "反例",
                    "clean_status": "needs_review",
                    "query": "数字化网格 减轻负担",
                },
            ).json()
            assert s_hit["count"] == 1
            assert s_hit["reranked"] is True
            assert s_hit["hits"][0]["rerank_score"] is not None
            assert s_hit["hits"][0]["sub_kb"] == "04_反例与冲突材料"

            # Global reranker toggle API (off -> search without rerank_score -> on)
            t_off = client.put("/api/settings/reranker", json={"enabled": False}).json()
            assert t_off["reranker"]["enabled"] is False
            s_no_rr = client.post(
                "/api/search",
                json={
                    "kb": "primary",
                    "project": "default",
                    "sub_kb": "04_反例与冲突材料",
                    "query": "数字化网格",
                },
            ).json()
            assert s_no_rr["reranked"] is False
            assert s_no_rr["hits"][0]["rerank_score"] is None
            t_on = client.put("/api/settings/reranker", json={"enabled": True}).json()
            assert t_on["reranker"]["enabled"] is True

            # Searching a different sub_kb must return 0 hits
            s_miss = client.post(
                "/api/search",
                json={
                    "kb": "primary",
                    "project": "default",
                    "sub_kb": "01_访谈转录",
                    "query": "数字化网格 减轻负担",
                },
            ).json()
            assert s_miss["count"] == 0

            # 7. Move file preserves annotation; trash moves to mock_trash without hard rm
            mv = client.post(
                "/api/file/move",
                json={
                    "kb": "primary",
                    "project": "default",
                    "rel_path": "04_反例与冲突材料/counter_B02.md",
                    "target_sub_kb": "01_访谈转录",
                },
            )
            assert mv.status_code == 200
            moved_ann = engine.studio_store.get_annotation(
                "primary", "01_访谈转录/counter_B02.md", project="default"
            )
            assert "反例" in moved_ann["tags"]
            assert moved_ann["clean_status"] == "needs_review"

            # Verify cleaning overview reflects needs_review before trashing
            clean_ov_before = client.get("/api/cleaning/overview", params={"project": "default"}).json()
            assert clean_ov_before["summary"]["status_breakdown"]["needs_review"] == 1

            tr = client.post(
                "/api/file/trash",
                json={
                    "kb": "primary",
                    "project": "default",
                    "rel_path": "01_访谈转录/counter_B02.md",
                },
            )
            assert tr.status_code == 200
            assert (trash_dir / "counter_B02.md").exists()

            # 8. Security Guards: external read-only mount & path traversal must return 403
            ro_up = client.post(
                "/api/file/upload",
                data={"kb": "primary", "project": "ext_readonly", "sub_kb": "01_访谈转录"},
                files=[("files", ("bad.md", b"nope", "text/markdown"))],
            )
            assert ro_up.status_code == 403

            ro_del = client.post(
                "/api/file/trash",
                json={"kb": "primary", "project": "ext_readonly", "rel_path": "01_访谈转录/ext_A01.md"},
            )
            assert ro_del.status_code == 403
            assert (ext_dir / "01_访谈转录" / "ext_A01.md").exists()

            trav = client.get(
                "/api/file/preview",
                params={"kb": "theory", "project": "", "rel_path": "../../etc/passwd"},
            )
            assert trav.status_code == 403

            # 9. Non-empty sub-KB delete is refused; empty sub-KB delete succeeds
            del_non_empty = client.post(
                "/api/subkb/delete",
                json={"kb": "theory", "sub_kb": "01_核心理论/街头官僚"},
            )
            assert del_non_empty.status_code == 409

            del_empty = client.post(
                "/api/subkb/delete",
                json={"kb": "theory", "sub_kb": "04_目标期刊范文"},
            )
            assert del_empty.status_code == 200

            # 10. Gap Checklist CRUD & persistence across force reindex
            g_create = client.post(
                "/api/gaps",
                json={
                    "kb": "theory",
                    "sub_kb": "02_议题综述",
                    "title": "缺：2024年后关于数字治理与基层减负的英文综述",
                    "priority": "high",
                },
            )
            assert g_create.status_code == 201
            assert "priority" not in g_create.json()["item"]  # Accept an older client's payload.
            gid = g_create.json()["item"]["id"]

            # Force reindex must NOT erase studio.db gaps
            sync_force = client.post("/api/sync", json={"kb": "all", "force": True})
            assert sync_force.status_code == 200
            gaps_after = client.get("/api/gaps", params={"kb": "theory"}).json()["gaps"]
            assert any(g["id"] == gid for g in gaps_after)

            # 11. Reserved v2 Cleaning Workbench endpoint reflects clean_status breakdown (orphan annotation cleaned after trash)
            clean_ov = client.get("/api/cleaning/overview", params={"project": "default"}).json()
            assert clean_ov["status"] == "ready"
            assert clean_ov["boundary"]["never_modify_raw_source"] is True
            assert not ({"rules", "proposals", "planned_modules"} & clean_ov.keys())
            assert clean_ov["summary"]["status_breakdown"]["needs_review"] == 0
    finally:
        engine.close()


def test_gap_checklist_preserves_legacy_records_without_ranking(tmp_path: Path) -> None:
    store = StudioStore(tmp_path / "studio.db")
    try:
        # Simulate existing entries and a saved diagnosis from an older installation.
        with store._conn:
            store._conn.executemany(
                """INSERT INTO gap_items(kb,title,note,priority,status,source,created_at,updated_at)
                   VALUES ('theory', ?, '原有备注', ?, ?, ?, 'then', 'then')""",
                [("甲", "high", "open", "human"), ("乙", "medium", "open", "ai"),
                 ("丙", "low", "open", "human"), ("丁", "high", "done", "ai")],
            )
        store.save_ai_report(gaps=[{"title": "历史建议", "priority": "high", "note": "依据"}])
    finally:
        store.close()

    store = StudioStore(tmp_path / "studio.db")
    try:
        gaps = store.list_gaps()
        assert [g["title"] for g in gaps] == ["丙", "乙", "甲", "丁"]
        assert all("priority" not in g and g["note"] == "原有备注" for g in gaps)
        assert gaps[-1]["status"] == "done" and gaps[-1]["source"] == "ai"
        assert store.get_latest_ai_report()["gaps"] == [{"title": "历史建议", "note": "依据"}]
        first = gaps[0]["id"]
        updated = store.update_gap(first, status="done")
        assert updated["status"] == "done" and "priority" not in updated
        assert [g["title"] for g in store.list_gaps(status="open")] == ["乙", "甲"]
        assert store.update_gap(first, status="open")["note"] == "原有备注"
        assert store._conn.execute("SELECT priority FROM gap_items WHERE id=?", (first,)).fetchone()[0] == "low"
    finally:
        store.close()


def test_mcp_v2_gap_collaboration_and_subkb_filtering(tmp_path: Path) -> None:
    """Verify upgraded 12-tool MCP server over real stdio subprocess."""
    project_root = Path(__file__).resolve().parents[1]
    real_cache = project_root / "knowledge_base" / ".cache"
    has_qwen_cache = (real_cache / "qwen3-onnx" / "onnx" / "model_int8.onnx").exists()
    mcp_cmd, mcp_args = _resolve_mcp_command(project_root)

    cfg_path = _write_test_config(tmp_path, model_cache_dir=real_cache)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    (cfg.primary_dir / "rural_2026" / "04_反例与冲突材料").mkdir(parents=True)
    (cfg.primary_dir / "rural_2026" / "04_反例与冲突材料" / "counter_C09.md").write_text(
        "受访者C-09：我们这片区并没有出现项目烂尾，反而因为乡贤自筹资金提前竣工。",
        encoding="utf-8",
    )

    async def _run() -> None:
        env = dict(os.environ)
        env["PAPER_RAG_CONFIG"] = str(cfg_path)
        env["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
        env["HF_HUB_OFFLINE"] = "1"
        env["PYTHONUTF8"] = "1"
        params = StdioServerParameters(command=mcp_cmd, args=mcp_args, env=env)
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as session:
                await session.initialize()
                tools = {t.name: t for t in (await session.list_tools()).tools}
                assert len(tools) == 20
                assert {"list_kb_overview", "list_kb_gaps", "add_kb_gap"}.issubset(tools)
                assert "priority" not in tools["add_kb_gap"].input_schema["properties"]

                # AI writes a gap item back to studio.db (works without ONNX cache)
                add_res = await session.call_tool(
                    "add_kb_gap",
                    {
                        "kb": "primary",
                        "project": "rural_2026",
                        "sub_kb": "01_访谈转录",
                        "title": "缺：镇级财政分管领导关于配套资金拨付周期的访谈",
                        "priority": "high",
                    },
                )
                add_data = json.loads(add_res.content[0].text)
                assert add_data["item"]["source"] == "ai"
                assert add_data["item"]["sub_kb"] == "" and "根目录" in add_data["message"]
                assert "priority" not in add_data["item"]

                # Overview & gap listing confirm visibility
                gaps_res = await session.call_tool("list_kb_gaps", {"kb": "primary", "project": "rural_2026"})
                gaps_data = json.loads(gaps_res.content[0].text)
                assert gaps_data["count"] == 1
                assert gaps_data["gaps"][0]["source"] == "ai"
                assert "priority" not in gaps_data["gaps"][0]

                ov_res = await session.call_tool("list_kb_overview", {})
                ov_data = json.loads(ov_res.content[0].text)
                assert ov_data["summary"]["ai_gap_count"] == 1

                if not has_qwen_cache:
                    return

                await session.call_tool("sync_knowledge_base", {"kb": "all"})

                # Search scoped to primary sub_kb
                res = await session.call_tool(
                    "search_primary",
                    {
                        "query": "乡贤 自筹资金",
                        "project": "rural_2026",
                        "sub_kb": "04_反例与冲突材料",
                    },
                )
                assert "C-09" in res.content[0].text
                assert "一手子库=04_反例与冲突材料" in res.content[0].text

    anyio.run(_run)


def test_oxr_paginated_parse_derived_md_and_readonly_guard(tmp_path: Path) -> None:
    """Verify SoMark OXR paginated parsing, page provenance, auto-sync, and read-only mount 403."""
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    # Create a 5-page PDF inside primary/default/03_政策与档案
    archive_dir = cfg.primary_dir / "default" / "03_政策与档案"
    archive_dir.mkdir(parents=True)
    pdf_path = archive_dir / "开弦弓村志.pdf"
    doc = pymupdf.open()
    for _ in range(5):
        doc.new_page()
    doc.save(str(pdf_path))
    doc.close()
    orig_bytes = pdf_path.read_bytes()

    # External read-only mount with a PDF
    ext_dir = tmp_path / "ext_gazetteer"
    ext_dir.mkdir()
    ext_pdf = ext_dir / "外挂村志.pdf"
    d2 = pymupdf.open()
    d2.new_page()
    d2.save(str(ext_pdf))
    d2.close()
    add_mounted_primary_project(cfg_path, "ext_ro_oxr", ext_dir)

    seen_batches: list[tuple[str, int]] = []

    def fake_oxr_transport(*, url: str, api_key: str, filename: str, pdf_bytes: bytes, timeout_seconds: int):
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as sub:
            seen_batches.append((filename, len(sub)))
        return {
            "code": 0,
            "data": {
                "outputs": {
                    "markdown": f"### 村志摘录 ({filename})\n\n开弦弓村清代蚕桑丝织业与片区集市贸易记录。"
                }
            },
        }

    engine = DualKnowledgeEngine(load_config(cfg_path), embedder=DeterministicTestEmbedder())
    app = create_app(engine=engine, oxr_transport_override=fake_oxr_transport)
    try:
        with TestClient(app) as client:
            # 5 pages with batch_pages=2 -> 3 batches (2 + 2 + 1)
            resp = client.post(
                "/api/file/oxr-parse",
                json={
                    "kb": "primary",
                    "project": "default",
                    "rel_path": "03_政策与档案/开弦弓村志.pdf",
                    "batch_pages": 2,
                    "auto_sync": True,
                },
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["total_pages"] == 5
            assert body["batches"] == 3
            assert body["output_rel_path"] == "03_政策与档案/开弦弓村志.oxr.md"
            assert [cnt for _, cnt in seen_batches] == [2, 2, 1]

            # Original PDF is completely untouched
            assert pdf_path.read_bytes() == orig_bytes

            # Derived .oxr.md exists with page-range headers and is indexed & searchable
            md_path = archive_dir / "开弦弓村志.oxr.md"
            assert md_path.exists()
            md_text = md_path.read_text(encoding="utf-8")
            assert "## [原文页码 p.1-2]" in md_text
            assert "## [原文页码 p.3-4]" in md_text
            assert "## [原文页码 p.5]" in md_text

            # Preview of original PDF now reports oxr_derived_rel_path + unified preview & chunks
            prev = client.get(
                "/api/file/preview",
                params={"kb": "primary", "project": "default", "rel_path": "03_政策与档案/开弦弓村志.pdf"},
            ).json()
            assert prev["oxr_derived_rel_path"] == "03_政策与档案/开弦弓村志.oxr.md"
            assert prev["derived_text_kind"] == "oxr"
            assert "蚕桑丝织业" in prev["derived_preview_text"]
            assert prev["chunk_count"] >= 1
            assert len(prev["chunks"]) >= 1

            # Inventory & overview fold PDF + .oxr.md into 1 logical document
            files_list = client.get(
                "/api/files",
                params={"kb": "primary", "project": "default", "sub_kb": "03_政策与档案"},
            ).json()["files"]
            assert len(files_list) == 1
            assert files_list[0]["relative_path"] == "03_政策与档案/开弦弓村志.pdf"
            assert files_list[0]["chunk_count"] >= 1
            assert files_list[0]["derived_text_kind"] == "oxr"

            # Search immediately hits OCR'd text
            s = client.post(
                "/api/search",
                json={
                    "kb": "primary",
                    "project": "default",
                    "sub_kb": "03_政策与档案",
                    "query": "蚕桑丝织业 片区集市",
                    "rerank": False,
                },
            ).json()
            assert s["count"] >= 1
            assert "开弦弓村志.oxr.md" in s["hits"][0]["relative_path"]

            # External read-only mount must return 403
            ro = client.post(
                "/api/file/oxr-parse",
                json={
                    "kb": "primary",
                    "project": "ext_ro_oxr",
                    "rel_path": "外挂村志.pdf",
                },
            )
            assert ro.status_code == 403
            assert not (ext_dir / "外挂村志.oxr.md").exists()
    finally:
        engine.close()


def test_oxr_real_result_outputs_shape_empty_refusal_and_ssl_guard(
    tmp_path: Path, monkeypatch
) -> None:
    """Verify `data.result.outputs.markdown`, printed_page_start, empty refusal, and missing SSL_CERT_FILE guard."""
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    pdf_path = tmp_path / "sample.pdf"
    doc = pymupdf.open()
    for _ in range(3):
        doc.new_page()
    doc.save(str(pdf_path))
    doc.close()

    # 1. Missing SSL_CERT_FILE must fall back to certifi SSLContext cleanly
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "nonexistent_proxy_cert.pem"))
    verify = _build_httpx_verify()
    assert isinstance(verify, ssl.SSLContext)

    # 2. Empty OXR response must raise and NOT create .oxr.md
    try:
        parse_pdf_with_oxr(
            pdf_path,
            cfg.oxr,
            batch_pages=2,
            transport_fn=lambda **_kw: {"code": 0, "data": {"result": {"outputs": {"markdown": ""}}}},
        )
        raise AssertionError("Expected RuntimeError for empty OXR output")
    except RuntimeError as exc:
        assert "未" in str(exc)
    assert not pdf_path.with_name("sample.oxr.md").exists()

    # 3. Real data.result.outputs.markdown shape + printed_page_start + progress_cb
    progress_events: list[dict] = []
    res = parse_pdf_with_oxr(
        pdf_path,
        cfg.oxr,
        batch_pages=2,
        printed_page_start=201,
        progress_cb=progress_events.append,
        transport_fn=lambda **kw: {
            "code": 0,
            "data": {
                "result": {
                    "file_name": kw["filename"],
                    "outputs": {"markdown": f"邓州市志节录：{kw['filename']}"},
                }
            },
        },
    )
    assert res.recognized_batches == 2
    assert progress_events and progress_events[0]["stage"] == "oxr"
    md_text = res.output_md.read_text(encoding="utf-8")
    assert "## [原书页码 p.201-202 | PDF p.1-2]" in md_text
    assert "## [原书页码 p.203 | PDF p.3]" in md_text
    assert "原书印刷页码：`p.201-203`" in md_text


def test_local_ocr_warning_suppression_pdf_splitter_and_api_consistency(
    tmp_path: Path,
) -> None:
    """Verify local OCR endpoint, warning suppression, PDF TOC slice-import, annotation validation, and >=50 batching."""
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    # Build a 50-page text PDF to confirm `>= threshold (50)` triggers batched parsing,
    # plus a 10-page bookmarked PDF for TOC inspection and chapter splitting.
    text50_dir = cfg.theory_dir / "01_核心理论"
    text50_dir.mkdir(parents=True, exist_ok=True)
    p50 = text50_dir / "fifty_pages.pdf"
    d50 = pymupdf.open()
    for i in range(50):
        page = d50.new_page()
        page.insert_text((72, 72), f"Page {i+1}: grassroots governance theory analysis.", fontsize=11)
    d50.save(str(p50))
    d50.close()

    # External read-only mount for 403 check
    ext_dir = tmp_path / "ext_ro_slice"
    ext_dir.mkdir()
    add_mounted_primary_project(cfg_path, "ext_ro_slice", ext_dir)

    # Bookmarked 10-page source PDF on disk (outside KB)
    book_pdf = tmp_path / "邓州市志_样例.pdf"
    book_doc = pymupdf.open()
    for i in range(10):
        pg = book_doc.new_page()
        # Insert blank image rect so is_scanned_likely or scanned warning can be triggered
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 20, 20), 0)
        pix.set_rect(pix.irect, (255, 255, 255))
        pg.insert_image(pg.rect, pixmap=pix)
    book_doc.set_toc([
        [1, "卷一 概述", 1],
        [1, "卷七 农业", 4],
        [2, "第一章 种植业", 5],
        [1, "卷八 乡镇企业", 9],
    ])
    book_doc.save(str(book_pdf))
    book_doc.close()
    book_orig_bytes = book_pdf.read_bytes()

    def fake_local_ocr(image_paths: list[Path]) -> list[str]:
        return [f"离线识别第{idx+1}页：邓州农业总产值414634万元。" for idx, _ in enumerate(image_paths)]

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    trash_dir = tmp_path / "mock_trash"
    app = create_app(
        engine=engine,
        trash_dir_override=trash_dir,
        local_ocr_override=fake_local_ocr,
    )
    try:
        with TestClient(app) as client:
            # 1. Exact 50-page PDF triggers >= threshold batched parsing
            sync_t = client.post("/api/sync", json={"kb": "theory"}).json()
            assert len(sync_t["report"]["theory"]["batched_files"]) == 1
            assert sync_t["report"]["theory"]["batched_files"][0]["page_count"] == 50

            # 2. Inspect TOC via local_path
            toc_resp = client.post("/api/pdf/inspect-toc", json={"local_path": str(book_pdf)})
            assert toc_resp.status_code == 200, toc_resp.text
            toc_data = toc_resp.json()
            assert toc_data["page_count"] == 10
            assert toc_data["is_scanned_likely"] is True
            assert len(toc_data["suggested_chapters"]) == 3
            assert toc_data["suggested_chapters"][1]["page_start"] == 4
            assert toc_data["suggested_chapters"][1]["page_end"] == 8

            # 3. Create 'default' project and slice pages 4..8 into primary/default/03_政策与档案 via local_path
            proj_resp = client.post("/api/project/create", json={"project": "default", "apply_template": True})
            assert proj_resp.status_code == 200
            sl_resp = client.post(
                "/api/pdf/slice-import",
                json={
                    "local_path": str(book_pdf),
                    "kb": "primary",
                    "project": "default",
                    "sub_kb": "03_政策与档案",
                    "page_start": 4,
                    "page_end": 8,
                    "printed_page_start": 201,
                    "output_name": "卷七_农业_节选",
                    "auto_sync": True,
                },
            )
            assert sl_resp.status_code == 200, sl_resp.text
            sl_body = sl_resp.json()
            assert sl_body["saved"] == "03_政策与档案/卷七_农业_节选.pdf"
            assert sl_body["page_count"] == 5
            assert sl_body["toc_count"] == 2
            assert book_pdf.read_bytes() == book_orig_bytes

            # Sliced scanned PDF initially carries scanned warning
            ov_before = client.get("/api/overview").json()
            def_proj = [p for p in ov_before["primary"]["projects"] if p["project"] == "default"][0]
            assert def_proj["warning_count"] == 1

            # 4. Run Local OCR endpoint -> creates .ocr.md, auto-syncs, suppresses scanned warning
            ocr_resp = client.post(
                "/api/file/local-ocr",
                json={
                    "kb": "primary",
                    "project": "default",
                    "rel_path": "03_政策与档案/卷七_农业_节选.pdf",
                    "printed_page_start": 201,
                    "batch_pages": 3,
                    "auto_sync": True,
                },
            )
            assert ocr_resp.status_code == 200, ocr_resp.text
            ocr_body = ocr_resp.json()
            assert ocr_body["output_rel_path"] == "03_政策与档案/卷七_农业_节选.ocr.md"
            assert ocr_body["recognized_pages"] == 5

            ocr_md = (cfg.primary_dir / "default" / "03_政策与档案" / "卷七_农业_节选.ocr.md").read_text(encoding="utf-8")
            assert "## [原书页码 p.201 | PDF p.1]" in ocr_md
            assert "## [原书页码 p.205 | PDF p.5]" in ocr_md

            # Preview & Overview suppress redundant scanned warning once valid .ocr.md exists
            prev = client.get(
                "/api/file/preview",
                params={"kb": "primary", "project": "default", "rel_path": "03_政策与档案/卷七_农业_节选.pdf"},
            ).json()
            assert prev["ocr_derived_rel_path"] == "03_政策与档案/卷七_农业_节选.ocr.md"
            assert prev["derived_text_rel_path"] == "03_政策与档案/卷七_农业_节选.ocr.md"
            assert prev["warnings"] == []
            assert prev["suppressed_warnings"]

            ov_after = client.get("/api/overview").json()
            def_after = [p for p in ov_after["primary"]["projects"] if p["project"] == "default"][0]
            assert def_after["warning_count"] == 0
            assert def_after["file_count"] == 1

            # 5. API consistency: annotations accepts rel_path and rejects invalid clean_status
            bad_ann = client.put(
                "/api/annotations",
                json={
                    "kb": "primary",
                    "project": "default",
                    "rel_path": "03_政策与档案/卷七_农业_节选.pdf",
                    "clean_status": "invalid_status",
                },
            )
            assert bad_ann.status_code == 400
            good_ann = client.put(
                "/api/annotations",
                json={
                    "kb": "primary",
                    "project": "default",
                    "rel_path": "03_政策与档案/卷七_农业_节选.pdf",
                    "tags": ["地方志", "农业"],
                    "clean_status": "verified",
                },
            )
            assert good_ann.status_code == 200
            assert good_ann.json()["annotation"]["clean_status"] == "verified"

            # 6. Search supports use_reranker=False alias and tag filter on parent PDF hits derived .ocr.md
            s_no_rr = client.post(
                "/api/search",
                json={
                    "kb": "primary",
                    "project": "default",
                    "query": "邓州农业总产值",
                    "tag": "地方志",
                    "use_reranker": False,
                },
            )
            assert s_no_rr.status_code == 200
            assert s_no_rr.json()["reranked"] is False
            assert s_no_rr.json()["count"] >= 1

            # 7. Moving or trashing parent PDF also moves/trashes its companion .ocr.md
            mv_resp = client.post(
                "/api/file/move",
                json={
                    "kb": "primary",
                    "project": "default",
                    "rel_path": "03_政策与档案/卷七_农业_节选.pdf",
                    "target_sub_kb": "02_田野笔记",
                },
            )
            assert mv_resp.status_code == 200
            assert "02_田野笔记/卷七_农业_节选.ocr.md" in mv_resp.json()["moved_companions"]
            assert (cfg.primary_dir / "default" / "02_田野笔记" / "卷七_农业_节选.ocr.md").exists()

            tr_resp = client.post(
                "/api/file/trash",
                json={
                    "kb": "primary",
                    "project": "default",
                    "rel_path": "02_田野笔记/卷七_农业_节选.pdf",
                },
            )
            assert tr_resp.status_code == 200
            assert "02_田野笔记/卷七_农业_节选.ocr.md" in tr_resp.json()["trashed_companions"]
            assert (trash_dir / "卷七_农业_节选.pdf").exists()
            assert (trash_dir / "卷七_农业_节选.ocr.md").exists()

            # 8. External read-only mount blocks slice-import & local-ocr with 403
            ro_slice = client.post(
                "/api/pdf/slice-import",
                json={
                    "local_path": str(book_pdf),
                    "kb": "primary",
                    "project": "ext_ro_slice",
                    "page_start": 1,
                    "page_end": 2,
                },
            )
            assert ro_slice.status_code == 403
    finally:
        engine.close()


def test_rename_primary_project_internal_and_external_mount(tmp_path: Path) -> None:
    """Verify lossless renaming of internal primary projects and external read-only mount aliases."""
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    # External read-only mount directory
    ext_dir = tmp_path / "ext_fieldwork_dir"
    (ext_dir / "01_访谈转录").mkdir(parents=True)
    ext_file = ext_dir / "01_访谈转录" / "ext_note.md"
    ext_file.write_text("受访者E-01：外部挂载目录内的田野原始记录。", encoding="utf-8")
    add_mounted_primary_project(cfg_path, "ext_mount_old", ext_dir)

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    app = create_app(engine=engine)
    try:
        with TestClient(app) as client:
            # 1. Create internal project, upload + index file, add annotation + gap
            c_resp = client.post(
                "/api/project/create",
                json={"project": "proj_old", "apply_template": True},
            )
            assert c_resp.status_code == 200
            up_resp = client.post(
                "/api/file/upload",
                data={
                    "kb": "primary",
                    "project": "proj_old",
                    "sub_kb": "01_访谈转录",
                    "auto_sync": "true",
                },
                files=[("files", ("interview_A01.md", "受访者A-01：村集体水渠管护制度。", "text/markdown"))],
            )
            assert up_resp.status_code == 200
            client.put(
                "/api/annotations",
                json={
                    "kb": "primary",
                    "project": "proj_old",
                    "rel_path": "01_访谈转录/interview_A01.md",
                    "tags": ["水渠管护"],
                    "clean_status": "verified",
                },
            )
            client.post(
                "/api/gaps",
                json={
                    "kb": "primary",
                    "project": "proj_old",
                    "sub_kb": "01_访谈转录",
                    "title": "缺：老支书补充访谈",
                },
            )

            # Also sync external mount before renaming
            sync_ext = client.post("/api/sync", json={"kb": "primary", "project": "ext_mount_old"})
            assert sync_ext.status_code == 200

            # 2. Invalid/collision checks
            bad_name = client.post(
                "/api/project/rename",
                json={"old_project": "proj_old", "new_project": "bad/name"},
            )
            assert bad_name.status_code == 400
            dup_name = client.post(
                "/api/project/rename",
                json={"old_project": "proj_old", "new_project": "ext_mount_old"},
            )
            assert dup_name.status_code == 409

            # 3. Rename internal project -> Chinese name
            rn_int = client.post(
                "/api/project/rename",
                json={"old_project": "proj_old", "new_project": "邓州调研_新"},
            )
            assert rn_int.status_code == 200, rn_int.text
            rn_body = rn_int.json()
            assert rn_body["is_external_mount"] is False
            assert rn_body["updated_documents"] == 1
            assert not (cfg.primary_dir / "proj_old").exists()
            assert (cfg.primary_dir / "邓州调研_新" / "01_访谈转录" / "interview_A01.md").exists()

            # Immediate search under new name WITHOUT re-syncing
            s_int = client.post(
                "/api/search",
                json={
                    "kb": "primary",
                    "project": "邓州调研_新",
                    "query": "水渠管护",
                    "tag": "水渠管护",
                    "rerank": False,
                },
            ).json()
            assert s_int["count"] == 1
            assert s_int["hits"][0]["project"] == "邓州调研_新"

            # Annotations & gaps migrated cleanly
            ann_after = engine.studio_store.get_annotation(
                "primary", "01_访谈转录/interview_A01.md", project="邓州调研_新"
            )
            assert ann_after["clean_status"] == "verified"
            gaps_after = client.get("/api/gaps", params={"kb": "primary", "project": "邓州调研_新"}).json()["gaps"]
            assert len(gaps_after) == 1

            # Subsequent sync sees file already synced (skipped, 0 deleted, 0 added)
            resync = client.post("/api/sync", json={"kb": "primary", "project": "邓州调研_新"}).json()
            rep = resync["report"]["primary"]
            assert rep["added_count"] == 0 and rep["deleted_count"] == 0 and rep["skipped_count"] == 1

            # 4. Rename external mount alias to Chinese alias -> disk folder untouched!
            rn_ext = client.post(
                "/api/project/rename",
                json={"old_project": "ext_mount_old", "new_project": "外部田野_别名"},
            )
            assert rn_ext.status_code == 200, rn_ext.text
            assert rn_ext.json()["is_external_mount"] is True
            assert rn_ext.json()["updated_documents"] == 1
            assert ext_file.exists()

            # config.toml remains valid TOML with new Chinese alias
            reloaded = load_config(cfg_path)
            assert "外部田野_别名" in reloaded.mounted_primary_projects
            assert "ext_mount_old" not in reloaded.mounted_primary_projects
            assert reloaded.mounted_primary_projects["外部田野_别名"] == ext_dir.resolve()

            # Immediate search under new external mount alias works
            s_ext = client.post(
                "/api/search",
                json={
                    "kb": "primary",
                    "project": "外部田野_别名",
                    "query": "田野原始记录",
                    "rerank": False,
                },
            ).json()
            assert s_ext["count"] == 1
            assert s_ext["hits"][0]["project"] == "外部田野_别名"
    finally:
        engine.close()


def test_ris_parser_and_zotero_local_import(tmp_path: Path) -> None:
    """Verify Zotero RIS parsing, URL-encoded Chinese & relative PDF attachment copy, MD card, annotations, dedup, and read-only guard."""
    from urllib.parse import quote

    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    (cfg.theory_dir / "04_目标期刊范文").mkdir(parents=True, exist_ok=True)

    # Read-only external mount for HTTP 403 test
    ext_dir = tmp_path / "ext_ro_ris"
    ext_dir.mkdir()
    add_mounted_primary_project(cfg_path, "ext_ro_ris", ext_dir)

    # Mock Zotero storage & export directories (outside knowledge_base)
    zotero_storage = tmp_path / "Zotero" / "storage" / "ABCD1234"
    zotero_storage.mkdir(parents=True)
    pdf_cn = zotero_storage / "共生理论与乡村治理.pdf"
    doc1 = pymupdf.open()
    doc1.new_page().insert_text((72, 72), "Symbiosis theory and rural governance mechanism.", fontsize=11)
    doc1.save(str(pdf_cn))
    doc1.close()
    pdf_cn_orig_bytes = pdf_cn.read_bytes()

    export_dir = tmp_path / "zotero_export"
    rel_files_dir = export_dir / "files" / "88"
    rel_files_dir.mkdir(parents=True)
    pdf_generic = rel_files_dir / "123456.pdf"
    doc2 = pymupdf.open()
    doc2.new_page().insert_text((72, 72), "Actor network theory in grassroots irrigation.", fontsize=11)
    doc2.save(str(pdf_generic))
    doc2.close()

    file_uri_cn = pdf_cn.resolve().as_uri()
    ris_content = "\n".join(
        [
            "TY  - JOUR",
            "TI  - 党建引领下的共生型乡村治理研究",
            "AU  - 张三",
            "AU  - 李四",
            "PY  - 2024/03/15",
            "T2  - 社会学研究",
            "VL  - 39",
            "IS  - 2",
            "SP  - 45",
            "EP  - 62",
            "DO  - 10.1234/sr.2024.02",
            "KW  - 共生理论; 乡村治理",
            "KW  - 基层党建",
            f"L1  - {file_uri_cn}",
            "N1  - <p>核心范文：适合对照讨论。</p>",
            "ER  - ",
            "",
            "TY  - JOUR",
            "TI  - 行动者网络视角下的农田水利协作",
            "AU  - 王五",
            "PY  - 2023",
            "JO  - 开放时代",
            "KW  - 行动者网络",
            "L1  - files/88/123456.pdf",
            "ER  - ",
            "",
            "TY  - BOOK",
            "TI  - 地方政府制度变迁讲义（仅题录无附件）",
            "AU  - 赵六",
            "PY  - 2022",
            "PB  - 北京大学出版社",
            "AB  - 本书梳理了基层制度演化与激励约束机制。",
            "KW  - 制度变迁",
            "ER  - ",
            "",
        ]
    )
    ris_path = export_dir / "zotero_refs.ris"
    ris_path.write_text(ris_content, encoding="utf-8-sig")

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    app = create_app(engine=engine)
    try:
        with TestClient(app) as client:
            # 1. Preview via uploaded .ris WITHOUT base_dir: Chinese file:// resolves; relative path marked missing + hint flag
            prev_upload = client.post(
                "/api/ris/preview",
                files={"file": ("zotero_refs.ris", ris_content.encode("utf-8"), "application/x-research-info-systems")},
            )
            assert prev_upload.status_code == 200, prev_upload.text
            p1 = prev_upload.json()
            assert p1["total_count"] == 3
            assert p1["with_attachment_count"] == 1
            assert p1["missing_attachment_count"] == 1
            assert p1["no_attachment_count"] == 1
            assert p1["has_relative_attachments"] is True
            assert p1["records"][0]["attachment_status"] == "found"
            assert p1["records"][0]["attachment_name"] == "共生理论与乡村治理.pdf"

            # 2. Preview via local_path resolves BOTH file:// and relative files/88/123456.pdf
            prev_local = client.post(
                "/api/ris/preview",
                json={"local_path": str(ris_path)},
            )
            assert prev_local.status_code == 200, prev_local.text
            p2 = prev_local.json()
            assert p2["with_attachment_count"] == 2
            assert p2["missing_attachment_count"] == 0
            assert p2["no_attachment_count"] == 1

            # 3. Read-only mounted external project refuses RIS import (403)
            ro_resp = client.post(
                "/api/ris/import",
                json={
                    "local_path": str(ris_path),
                    "kb": "primary",
                    "project": "ext_ro_ris",
                    "auto_sync": False,
                },
            )
            assert ro_resp.status_code == 403

            # 4. Import all 3 records into theory/04_目标期刊范文 with auto_sync=True
            imp_resp = client.post(
                "/api/ris/import",
                json={
                    "local_path": str(ris_path),
                    "kb": "theory",
                    "sub_kb": "04_目标期刊范文",
                    "create_md_cards": True,
                    "auto_sync": True,
                },
            )
            assert imp_resp.status_code == 200, imp_resp.text
            imp = imp_resp.json()
            assert len(imp["imported_attachments"]) == 2
            assert len(imp["imported_cards"]) == 1
            assert "04_目标期刊范文/共生理论与乡村治理.pdf" in imp["imported_attachments"]
            # Generic 123456.pdf falls back to record title!
            assert "04_目标期刊范文/行动者网络视角下的农田水利协作.pdf" in imp["imported_attachments"]
            assert "04_目标期刊范文/地方政府制度变迁讲义（仅题录无附件）.md" in imp["imported_cards"]
            # Original Zotero PDF remains untouched on disk
            assert pdf_cn.read_bytes() == pdf_cn_orig_bytes

            # Auto-sync indexed all 3 newly imported documents
            assert imp["sync_report"] is not None
            assert imp["sync_report"]["added_count"] == 3

            # Verify studio_store annotations were auto-populated
            ann_pdf = engine.studio_store.get_annotation(
                "theory", "04_目标期刊范文/共生理论与乡村治理.pdf"
            )
            assert ann_pdf["title"] == "党建引领下的共生型乡村治理研究"
            assert ann_pdf["year_or_date"] == "2024"
            assert ann_pdf["author_or_role"] == "张三、李四"
            assert ann_pdf["tags"] == ["共生理论", "乡村治理", "基层党建"]
            assert "社会学研究" in ann_pdf["note"]
            assert "核心范文：适合对照讨论。" in ann_pdf["note"]

            scoped = {"kb": "theory", "sub_kb": "04_目标期刊范文"}
            files = client.get("/api/files", params=scoped).json()["files"]
            pdf_entry = next(f for f in files if f["filename"] == "共生理论与乡村治理.pdf")
            assert pdf_entry["title"] == ann_pdf["title"]
            preview = client.get(
                "/api/file/preview", params={**scoped, "rel_path": pdf_entry["relative_path"]}
            ).json()
            assert preview["title"] == ann_pdf["title"]
            by_title = client.post(
                "/api/search", json={"kb": "theory", "query": ann_pdf["title"],
                                     "mode": "keyword", "rerank": False}
            ).json()
            assert any(hit["title"] == ann_pdf["title"] for hit in by_title["hits"])

            # Searchable via API immediately (both PDF and generated MD card)
            search_md = client.post(
                "/api/search",
                json={"kb": "theory", "query": "激励约束机制", "rerank": False},
            ).json()
            assert search_md["count"] >= 1
            assert any("地方政府制度变迁讲义" in h["title"] for h in search_md["hits"])

            # Simulate a copy indexed by a version that only stored the attachment name.
            engine.studio_store.upsert_annotation(
                kb="theory", relative_path=pdf_entry["relative_path"], title=""
            )
            engine.sync_theory(force_reindex=True)

            # Reimport restores the title and index without creating a second attachment.
            dup_resp = client.post(
                "/api/ris/import",
                json={
                    "local_path": str(ris_path),
                    "kb": "theory",
                    "sub_kb": "04_目标期刊范文",
                    "create_md_cards": True,
                    "auto_sync": True,
                },
            )
            assert dup_resp.status_code == 200, dup_resp.text
            dup = dup_resp.json()
            assert dup["saved"] == []
            assert len(dup["skipped_duplicates"]) == 3
            assert dup["sync_report"]["updated_count"] == 1
            by_title = client.post(
                "/api/search", json={"kb": "theory", "query": ann_pdf["title"],
                                     "mode": "keyword", "rerank": False}
            ).json()
            assert any(hit["title"] == ann_pdf["title"] for hit in by_title["hits"])
    finally:
        engine.close()


def test_cross_kb_global_files_and_search_all(tmp_path: Path) -> None:
    """Verify GET /api/files?kb=all and POST /api/search with kb='all' merge theory & primary cleanly."""
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    t_dir = cfg.theory_dir / "01_核心理论"
    t_dir.mkdir(parents=True, exist_ok=True)
    (t_dir / "共生理论基础.md").write_text(
        "# 共生理论\n\n共生单元在基层治理协同机制中的角色分析。",
        encoding="utf-8",
    )

    p_dir = cfg.primary_dir / "邓州田野" / "01_访谈转录"
    p_dir.mkdir(parents=True, exist_ok=True)
    (p_dir / "访谈A01.md").write_text(
        "受访者A01：合作社与村委会在水渠管护中形成共生协同机制。",
        encoding="utf-8",
    )

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    app = create_app(engine=engine)
    try:
        with TestClient(app) as client:
            sync_resp = client.post("/api/sync", json={"kb": "all"})
            assert sync_resp.status_code == 200

            files_resp = client.get("/api/files", params={"kb": "all"})
            assert files_resp.status_code == 200, files_resp.text
            f_data = files_resp.json()
            assert f_data["kb"] == "all"
            rels = {(f["kb"], f["project"], f["relative_path"]) for f in f_data["files"]}
            assert ("theory", "", "01_核心理论/共生理论基础.md") in rels
            assert ("primary", "邓州田野", "01_访谈转录/访谈A01.md") in rels

            search_resp = client.post(
                "/api/search",
                json={"kb": "all", "query": "共生协同机制", "top_k": 10, "rerank": False},
            )
            assert search_resp.status_code == 200, search_resp.text
            s_data = search_resp.json()
            hit_kbs = {h["kb"] for h in s_data["hits"]}
            assert "theory" in hit_kbs
            assert "primary" in hit_kbs
            scores = [h["score"] for h in s_data["hits"]]
            assert scores == sorted(scores, reverse=True)
    finally:
        engine.close()


def test_task_tracker_and_progress_endpoints(tmp_path: Path) -> None:
    """Verify TaskTracker, fine-grained engine callbacks, SSE stream, and endpoint task_id/timing_ms."""
    import json
    import pymupdf
    from paper_rag.task_tracker import TaskTracker

    # 1. Unit test TaskTracker lifecycle & legacy compatibility
    tracker = TaskTracker()
    tracker.start_task(
        task_id="t-unit-1",
        kind="local_ocr",
        title="离线 OCR 测试",
        steps=[("ocr", "离线识别"), ("sync", "同步入库")],
        show_in_dock=True,
    )
    tracker.set_step("t-unit-1", "ocr", status="running")
    tracker.update_task(
        "t-unit-1",
        stage="ocr",
        stage_label="第 2/4 批",
        percent=45.0,
        current=2,
        total=4,
        meta_update={
            "file": "sample.pdf",
            "batch_index": 2,
            "total_batches": 4,
            "page_start": 11,
            "page_end": 20,
            "page_count": 40,
            "chunks_done": 12,
        },
    )
    legacy = tracker.legacy_sync_progress()
    assert legacy["running"] is True
    assert legacy["stage"] == "ocr"
    assert legacy["batch_index"] == 2
    assert legacy["total_batches"] == 4
    assert legacy["page_start"] == 11
    tracker.finish_task("t-unit-1", summary="完成")
    snap = tracker.snapshot()
    assert snap["active"] == []
    assert snap["recent"][0]["task_id"] == "t-unit-1"
    assert snap["recent"][0]["status"] == "done"

    # 2. Engine progress_cb & search timing_out + Web endpoints
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    # Create sample small PDF for upload & slice tests and sample MD for sync/search
    sample_pdf = tmp_path / "sample_source.pdf"
    doc = pymupdf.open()
    for idx in range(4):
        page = doc.new_page()
        page.insert_text((72, 72), f"Page {idx + 1} rural governance cooperative water management")
    doc.set_toc([[1, "第一部分 水渠管护", 1], [1, "第二部分 合作社", 3]])
    doc.save(sample_pdf)
    doc.close()

    ris_path = tmp_path / "prog_test.ris"
    ris_path.write_text(
        "TY  - JOUR\nTI  - 进度测试题录\nAU  - 测试作者\nPY  - 2025\nAB  - 田野水利协同治理测试摘要。\nER  - \n",
        encoding="utf-8",
    )

    t_dir = cfg.theory_dir / "01_核心理论"
    t_dir.mkdir(parents=True, exist_ok=True)
    (t_dir / "水利协同.md").write_text(
        "# 水利协同\n\n" + "\n\n".join(["合作社在灌区水渠管护中的激励与监督机制探讨。"] * 12),
        encoding="utf-8",
    )
    (cfg.primary_dir / "default" / "03_政策与档案").mkdir(parents=True, exist_ok=True)

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    try:
        # Engine direct sync event_cb
        sync_events = []
        engine.sync_theory(event_cb=lambda ev: sync_events.append(ev))
        substages = {ev.get("substage") for ev in sync_events}
        assert {"scanning", "parsing", "embedding", "writing_db"} <= substages

        # Engine direct search callback & timing_out
        search_events = []
        timing_out = {}
        hits = engine.search_theory(
            "灌区水渠管护",
            top_k=5,
            rerank=True,
            progress_cb=lambda ev: search_events.append(ev),
            timing_out=timing_out,
        )
        assert hits
        assert {"query_embedding", "hybrid_recall", "reranking"} <= {
            ev.get("substage") for ev in search_events
        }
        assert {"embed_ms", "recall_ms", "rerank_ms", "candidates", "total_ms"} <= set(timing_out)

        # Web endpoints with TestClient
        app = create_app(engine=engine)
        with TestClient(app) as client:
            # GET /api/sync/progress
            sp = client.get("/api/sync/progress")
            assert sp.status_code == 200
            assert "running" in sp.json() and "stage" in sp.json()

            # POST /api/file/upload with custom X-Task-Id
            up_resp = client.post(
                "/api/file/upload",
                headers={"X-Task-Id": "custom-upload-1"},
                data={"kb": "theory", "project": "", "sub_kb": "01_核心理论", "auto_sync": "true"},
                files=[("files", ("notes.md", b"# Test Note\n\nPrimary governance note content.", "text/markdown"))],
            )
            assert up_resp.status_code == 200, up_resp.text
            assert up_resp.json()["task_id"] == "custom-upload-1"

            # POST /api/sync with custom X-Task-Id
            sy_resp = client.post(
                "/api/sync",
                headers={"X-Task-Id": "custom-sync-1"},
                json={"kb": "theory"},
            )
            assert sy_resp.status_code == 200, sy_resp.text
            assert sy_resp.json()["task_id"] == "custom-sync-1"

            # POST /api/pdf/slice-import with custom X-Task-Id
            sl_resp = client.post(
                "/api/pdf/slice-import",
                headers={"X-Task-Id": "custom-slice-1"},
                json={
                    "local_path": str(sample_pdf),
                    "kb": "primary",
                    "project": "default",
                    "sub_kb": "03_政策与档案",
                    "page_start": 1,
                    "page_end": 2,
                    "output_name": "sliced_part1.pdf",
                    "auto_sync": False,
                },
            )
            assert sl_resp.status_code == 200, sl_resp.text
            assert sl_resp.json()["task_id"] == "custom-slice-1"

            # POST /api/ris/import with custom X-Task-Id
            ris_resp = client.post(
                "/api/ris/import",
                headers={"X-Task-Id": "custom-ris-1"},
                json={
                    "local_path": str(ris_path),
                    "kb": "theory",
                    "sub_kb": "04_目标期刊范文",
                    "create_md_cards": True,
                    "auto_sync": False,
                },
            )
            assert ris_resp.status_code == 200, ris_resp.text
            assert ris_resp.json()["task_id"] == "custom-ris-1"

            # POST /api/search with X-Task-Id -> show_in_dock=False + timing_ms
            sr_resp = client.post(
                "/api/search",
                headers={"X-Task-Id": "custom-search-1"},
                json={"kb": "theory", "query": "水渠管护", "top_k": 5, "rerank": True},
            )
            assert sr_resp.status_code == 200, sr_resp.text
            sr_data = sr_resp.json()
            assert sr_data["task_id"] == "custom-search-1"
            assert isinstance(sr_data["timing_ms"], dict)
            assert {"embed_ms", "recall_ms", "rerank_ms", "candidates", "total_ms"} <= set(sr_data["timing_ms"])

            # GET /api/tasks & SSE /api/tasks/stream?once=1
            tasks_resp = client.get("/api/tasks")
            assert tasks_resp.status_code == 200
            recent_by_id = {t["task_id"]: t for t in tasks_resp.json()["recent"]}
            for tid in ("custom-upload-1", "custom-sync-1", "custom-slice-1", "custom-ris-1", "custom-search-1"):
                assert tid in recent_by_id
                assert recent_by_id[tid]["status"] == "done"
            assert recent_by_id["custom-search-1"]["show_in_dock"] is False
            assert recent_by_id["custom-upload-1"]["show_in_dock"] is True

            sse_resp = client.get("/api/tasks/stream", params={"once": "1"})
            assert sse_resp.status_code == 200
            assert "text/event-stream" in sse_resp.headers["content-type"]
            lines = [ln for ln in sse_resp.text.splitlines() if ln.startswith("data: ")]
            assert lines
            payload = json.loads(lines[0][len("data: "):])
            assert "active" in payload and "recent" in payload
    finally:
        engine.close()


def test_front_page_metadata_extraction_and_auto_backfill(tmp_path: Path) -> None:
    """Verify academic front-page year/author extraction, junk filtering, and non-destructive backfill."""
    import pymupdf
    from paper_rag.parsers import clean_author_metadata, extract_front_page_metadata

    # 1. Junk PDF metadata filtering
    assert clean_author_metadata("CNKI") == ""
    assert clean_author_metadata("ReaderEx_DIS") == ""
    assert clean_author_metadata("董江爱、王晋玲") == "董江爱、王晋玲"

    # 2. Unit coverage across 5 real-world academic layouts
    cnki_first = (
        "《河南师范大学学报(哲学社会科学版)》网络首发论文\n"
        "题目：\n资源依赖视域下片区化推进乡村振兴的运作逻辑与实现机制\n"
        "作者：\n董江爱，王晋玲\n收稿日期：\n2026-01-05\n网络首发日期：\n2026-06-11\n"
    )
    assert extract_front_page_metadata(cnki_first) == {
        "year": "2026",
        "author": "董江爱、王晋玲",
    }

    journal_bio = (
        "第26 卷第2 期\n2026 年3 月\n收稿日期: 2025-03-19\n"
        "作者简介: 冯彩玲，女，南京农业大学公共管理学院教授; 杜晚晴，女，南京农业大学公共管理学院博士生。\n"
        "片区化组团式经营\n冯彩玲\n杜晚晴\n( 南京农业大学公共管理学院，南京210095)\n"
    )
    assert extract_front_page_metadata(journal_bio) == {
        "year": "2026",
        "author": "冯彩玲、杜晚晴",
    }

    journal_sup = (
        "第 45 卷 第 9 期\n2025 年 9 月\n"
        "行动者网络视角下乡村片区化发展及其\n空间生产机制——以杭州市小古城村为例\n"
        "江一帆\n1，武前波\n1，黄琴诗\n2,3\n"
        "（1. 浙江工业大学 设计与建筑学院，杭州 310023；2. 浙江科技大学）\n"
        "作者简介：江一帆（2000—），女\n"
    )
    assert extract_front_page_metadata(journal_sup) == {
        "year": "2025",
        "author": "江一帆、武前波、黄琴诗",
    }

    oxr_derived = (
        "# 江村变迁（一）\n\n> **OXR 深度解析派生稿**（原扫描 PDF 永久只读保留）\n"
        "> - 生成时间：2026-12-06 04:53:01 UTC\n\n---\n\n## [原文页码 p.1-20]\n\n"
        "# 朱云云 姚富坤 著\n\n# 江村变迁\n\n重点记述自1923年以来的80多年间变化。\n"
    )
    assert extract_front_page_metadata(oxr_derived) == {
        "year": "",
        "author": "朱云云、姚富坤",
    }

    assert extract_front_page_metadata("", filename="邓州市志_1990-2000_卷七_农业_p201-250.pdf") == {
        "year": "1990-2000",
        "author": "",
    }

    # 3. End-to-end PDF sync populates year_or_date & overrides CNKI junk, while respecting manual edits
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    sub_dir = cfg.theory_dir / "04_目标期刊范文"
    sub_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = sub_dir / "测试CNKI首发.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text(
        (72, 72),
        "《社会学测试》网络首发论文\n作者：\n张三，李四\n网络首发日期：\n2026-06-11\n正文：基层治理制度协同机制分析。",
        fontname="china-s",
        fontsize=11,
    )
    doc.set_metadata({"author": "CNKI", "title": "测试CNKI首发"})
    doc.save(pdf_path)
    doc.close()

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    try:
        engine.sync_theory()
        files_rec = {f["filename"]: f for f in engine.list_live_files(kb="theory")}
        rec = files_rec["测试CNKI首发.pdf"]
        assert rec["year_or_date"] == "2026"
        assert rec["author"] == "张三、李四"
        assert rec["author_or_role"] == "张三、李四"

        # User manual edit must be preserved across subsequent re-syncs
        engine.studio_store.upsert_annotation(
            kb="theory",
            project="",
            relative_path="04_目标期刊范文/测试CNKI首发.pdf",
            year_or_date="2024",
            author_or_role="王五（修订）",
        )
        engine.sync_theory(force_reindex=True)
        files_after = {f["filename"]: f for f in engine.list_live_files(kb="theory")}
        assert files_after["测试CNKI首发.pdf"]["year_or_date"] == "2024"
        assert files_after["测试CNKI首发.pdf"]["author"] == "王五（修订）"
    finally:
        engine.close()


def test_concurrent_sync_serialization_and_bureau_author(tmp_path: Path) -> None:
    """Verify concurrent sync_theory calls serialize cleanly without duplicate embedding, and bureau/zipcode author extraction works."""
    import threading
    import time
    from paper_rag.parsers import extract_front_page_metadata

    # 1. Non-university Chinese government/bureau + postal code byline
    meta = extract_front_page_metadata(
        "21\n经济\n打好物业经济牌，发展薄弱村村级集体经济\n陈锋\n（建德市审计局，浙江 杭州 311600）\n摘 要：为了增强村级集体经济发展能力。"
    )
    assert meta["author"] == "陈锋"

    # 2. Concurrent sync serialization test
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    sub_dir = cfg.theory_dir / "01_核心理论"
    sub_dir.mkdir(parents=True, exist_ok=True)
    (sub_dir / "concurrent_test.md").write_text(
        "# 协同治理\n\n制度供给与组织动员机制分析。",
        encoding="utf-8",
    )

    entered_embed = threading.Event()

    class CountingSlowEmbedder(DeterministicTestEmbedder):
        def __init__(self) -> None:
            super().__init__()
            self.embed_calls = 0

        def embed_documents(self, texts: list[str]):
            self.embed_calls += 1
            entered_embed.set()
            time.sleep(0.15)
            return super().embed_documents(texts)

    embedder = CountingSlowEmbedder()
    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=embedder,
        reranker=DeterministicTestReranker(),
    )
    try:
        reports: list[Any] = []
        errors: list[Exception] = []

        def _worker(wait_first: bool) -> None:
            try:
                if wait_first:
                    assert entered_embed.wait(timeout=3.0)
                reports.append(engine.sync_theory())
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=_worker, args=(False,))
        t2 = threading.Thread(target=_worker, args=(True,))
        t1.start()
        t2.start()
        t1.join(timeout=10.0)
        t2.join(timeout=10.0)

        assert not errors
        assert len(reports) == 2
        assert all(not r.errors for r in reports)
        assert embedder.embed_calls == 1
        assert sorted(len(r.added) for r in reports) == [0, 1]
        assert sorted(r.skipped for r in reports) == [0, 1]
    finally:
        engine.close()


def test_ris_folder_upload_preview_and_import_nfd_nfc(tmp_path: Path) -> None:
    """Verify folder-uploaded RIS preview/import resolves macOS NFD paths against NFC RIS L1 entries and imports cleanly."""
    import json
    import unicodedata

    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    (cfg.theory_dir / "01_核心理论").mkdir(parents=True, exist_ok=True)

    # Create a real mini PDF in bytes (never referencing local disk paths in RIS)
    pdf_src = tmp_path / "sample.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "片区化协同发展实证研究正文。", fontname="china-s", fontsize=11)
    doc.save(str(pdf_src))
    pdf_bytes = pdf_src.read_bytes()

    rel_nfc = unicodedata.normalize("NFC", "files/469/PanLin_café_2026_片区化.pdf")
    rel_nfd = unicodedata.normalize("NFD", "files/469/PanLin_café_2026_片区化.pdf")
    assert rel_nfc != rel_nfd

    ris_text = "\n".join(
        [
            "TY  - JOUR",
            "TI  - 从单村突破到跨村协同：片区化推进乡村振兴",
            "AU  - 潘琳",
            "PY  - 2026",
            "T2  - 北京行政学院学报",
            "KW  - 片区化发展",
            f"L1  - {rel_nfc}",
            "ER  - ",
            "",
        ]
    )

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    app = create_app(engine=engine)
    try:
        with TestClient(app) as client:
            # 1. Preview with NFD relative path list (simulating browser webkitdirectory on macOS)
            prev = client.post(
                "/api/ris/preview",
                data={"available_rel_paths": json.dumps([rel_nfd])},
                files={"file": ("片区化.ris", ris_text.encode("utf-8"), "text/plain")},
            )
            assert prev.status_code == 200, prev.text
            pdata = prev.json()
            assert pdata["total_count"] == 1
            assert pdata["with_attachment_count"] == 1
            assert pdata["missing_attachment_count"] == 0
            assert pdata["records"][0]["attachment_status"] == "found"
            assert pdata["records"][0]["matched_upload_key"] == rel_nfd

            # 2. Folder import sending .ris + attachment_files + attachment_keys
            imp = client.post(
                "/api/ris/import",
                data={
                    "kb": "theory",
                    "sub_kb": "01_核心理论",
                    "selected_indices": "[0]",
                    "create_md_cards": "true",
                    "auto_sync": "true",
                    "attachment_keys": rel_nfd,
                },
                files=[
                    ("file", ("片区化.ris", ris_text.encode("utf-8"), "text/plain")),
                    ("attachment_files", ("PanLin_café_2026_片区化.pdf", pdf_bytes, "application/pdf")),
                ],
            )
            assert imp.status_code == 200, imp.text
            idata = imp.json()
            assert len(idata["imported_attachments"]) == 1
            assert idata["sync_report"]["added_count"] == 1

            # Annotation populated cleanly
            ann = engine.studio_store.get_annotation(
                "theory", idata["imported_attachments"][0]
            )
            assert ann["year_or_date"] == "2026"
            assert ann["author_or_role"] == "潘琳"
            assert "片区化发展" in ann["tags"]

            # Re-import skips SHA-256 duplicate
            imp2 = client.post(
                "/api/ris/import",
                data={
                    "kb": "theory",
                    "sub_kb": "01_核心理论",
                    "selected_indices": "[0]",
                    "create_md_cards": "true",
                    "auto_sync": "false",
                    "attachment_keys": rel_nfd,
                },
                files=[
                    ("file", ("片区化.ris", ris_text.encode("utf-8"), "text/plain")),
                    ("attachment_files", ("PanLin_café_2026_片区化.pdf", pdf_bytes, "application/pdf")),
                ],
            )
            assert imp2.status_code == 200
            assert imp2.json()["saved"] == []
            assert len(imp2.json()["skipped_duplicates"]) == 1
    finally:
        engine.close()


def test_oxr_size_based_splitting_413_retry_and_html_error_sanitization(
    tmp_path: Path,
) -> None:
    """Verify byte-size batch splitting, HTTP 413 halving retry, single-page error, and HTML cleanup."""
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)

    # 1. HTML gateway error sanitization
    raw_nginx_html = (
        "<html>\r\n<head><title>413 Request Entity Too Large</title></head>\r\n"
        "<body><center><h1>413 Request Entity Too Large</h1></center>"
        "<hr><center>nginx/1.24.0</center></body>\r\n</html>"
    )
    cleaned = _sanitize_http_error_text(raw_nginx_html)
    assert "<" not in cleaned and ">" not in cleaned
    assert "413 Request Entity Too Large" in cleaned

    # Build a 6-page PDF with distinct dense drawings per page so multi-page slices scale in size
    pdf_6p = tmp_path / "dense_six_pages.pdf"
    doc = pymupdf.open()
    for page_idx in range(6):
        page = doc.new_page()
        page.insert_text((72, 60), f"Page {page_idx + 1} header", fontsize=12)
        shape = page.new_shape()
        for step in range(40):
            y = 90 + step * 15
            shape.draw_line((72, y), (520, y + (page_idx + 1) * 3))
        shape.finish(color=(0.2, 0.2, 0.2), width=1.0)
        shape.commit()
    doc.save(str(pdf_6p))
    doc.close()

    with pymupdf.open(str(pdf_6p)) as opened:
        two_page_size = len(_slice_pdf_bytes(opened, 0, 1))
        six_page_size = len(_slice_pdf_bytes(opened, 0, 5))
    assert six_page_size > two_page_size
    # Choose cap between 2 pages and 6 pages so batch_pages=6 must split before upload
    size_cap = (two_page_size + six_page_size) // 2

    # 2. Pre-flight max_batch_bytes splitting
    sent_sizes: list[int] = []
    sent_names_preflight: list[str] = []

    def preflight_transport(**kw):
        sent_sizes.append(len(kw["pdf_bytes"]))
        sent_names_preflight.append(kw["filename"])
        return {"code": 0, "data": {"result": {"outputs": {"markdown": f"OK:{kw['filename']}"}}}}

    res_preflight = parse_pdf_with_oxr(
        pdf_6p,
        cfg.oxr,
        batch_pages=6,
        max_batch_bytes=size_cap,
        transport_fn=preflight_transport,
    )
    assert len(sent_sizes) >= 2
    assert all(sz <= size_cap for sz in sent_sizes)
    assert res_preflight.batches == len(sent_sizes)
    md_preflight = res_preflight.output_md.read_text(encoding="utf-8")
    for fname in sent_names_preflight:
        assert fname in md_preflight
    res_preflight.output_md.unlink()

    # 3. Dynamic HTTP 413 halving retry (disable preflight cap to exercise runtime 413 fallback)
    attempted_ranges: list[tuple[str, int]] = []

    def retrying_413_transport(**kw):
        with pymupdf.open(stream=kw["pdf_bytes"], filetype="pdf") as sub:
            pcount = len(sub)
        attempted_ranges.append((kw["filename"], pcount))
        if pcount > 2:
            raise RuntimeError(f"SoMark OXR 接口返回错误 HTTP 413: {raw_nginx_html}")
        return {"code": 0, "data": {"result": {"outputs": {"markdown": f"识别:{kw['filename']}"}}}}

    res_retry = parse_pdf_with_oxr(
        pdf_6p,
        cfg.oxr,
        batch_pages=6,
        max_batch_bytes=0,
        transport_fn=retrying_413_transport,
    )
    # Must have attempted p1-6 (>2 pages -> 413), split into p1-3 (>2 -> 413) & p4-6, and succeeded cleanly
    assert any(pcount > 2 for _, pcount in attempted_ranges)
    assert res_retry.recognized_batches >= 4
    retry_md = res_retry.output_md.read_text(encoding="utf-8")
    assert "p.1-" in retry_md and "p.6" in retry_md

    # 4. Single-page HTTP 413 raises clear Chinese OxrPayloadTooLargeError & creates no .oxr.md
    pdf_1p = tmp_path / "huge_single_page.pdf"
    doc1 = pymupdf.open()
    doc1.new_page().insert_text((72, 72), "Single huge scanned page.", fontsize=11)
    doc1.save(str(pdf_1p))
    doc1.close()

    try:
        parse_pdf_with_oxr(
            pdf_1p,
            cfg.oxr,
            batch_pages=5,
            transport_fn=lambda **_kw: (_ for _ in ()).throw(
                OxrPayloadTooLargeError("单批 PDF 体积超出云端 OXR 接口上传上限（HTTP 413）")
            ),
        )
        raise AssertionError("Expected OxrPayloadTooLargeError for 1-page HTTP 413")
    except OxrPayloadTooLargeError as exc:
        assert "本地离线 OCR" in str(exc)
    assert not pdf_1p.with_name("huge_single_page.oxr.md").exists()


def test_frontend_js_helpers_and_dom_ids_integrity() -> None:
    """Verify web/app.js defines all called helpers and every $() DOM ID exists."""
    import re

    web_dir = Path(__file__).resolve().parents[1] / "src" / "paper_rag" / "web"
    html = (web_dir / "index.html").read_text(encoding="utf-8")
    js = (web_dir / "app.js").read_text(encoding="utf-8")

    assert "function formatBatchedSummary(" in js
    assert "upsertClientUploadTask(" not in js

    defined_ids = set(re.findall(r"""id=["']([^"']+)["']""", html))
    defined_ids |= set(re.findall(r"""id=["']([^"']+)["']""", js))
    used_ids = sorted(set(re.findall(r"""\$\(\s*["']([^"']+)["']\s*\)""", js)))
    missing_ids = [item for item in used_ids if item not in defined_ids]
    assert missing_ids == [], f"Missing DOM IDs referenced via $(): {missing_ids}"


def test_system_pick_directory_and_mount_flow(tmp_path: Path) -> None:
    """Verify native directory picker endpoint (selection, cancellation, project-name sanitization) + mount flow."""
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    picked_dir = tmp_path / "田野材料 (2026)"
    picked_dir.mkdir(parents=True)
    (picked_dir / "note.md").write_text("田野笔记原文", encoding="utf-8")

    return_queue: list[Path | None] = [picked_dir, None]

    def fake_picker(*, prompt: str = "", initial_dir: str = "") -> Path | None:
        return return_queue.pop(0)

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    app = create_app(engine=engine, directory_picker_override=fake_picker)
    try:
        with TestClient(app) as client:
            # 1. User selects a folder with spaces/parentheses -> sanitized suggested_project
            resp = client.post("/api/system/pick-directory", json={})
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["ok"] is True
            assert body["cancelled"] is False
            assert body["directory"] == str(picked_dir.resolve())
            assert body["suggested_project"] == "田野材料_2026"

            # 2. Mounting with that picked directory & suggested project succeeds
            mount_resp = client.post(
                "/api/project/mount",
                json={
                    "project": body["suggested_project"],
                    "directory": body["directory"],
                },
            )
            assert mount_resp.status_code == 200, mount_resp.text
            assert mount_resp.json()["project"] == "田野材料_2026"

            # 3. User cancels the dialog -> cancelled=True cleanly
            cancel_resp = client.post("/api/system/pick-directory", json={})
            assert cancel_resp.status_code == 200, cancel_resp.text
            cancel_body = cancel_resp.json()
            assert cancel_body["ok"] is True
            assert cancel_body["cancelled"] is True
            assert cancel_body["directory"] == ""
    finally:
        engine.close()


def test_delete_primary_project_internal_and_external_mount(tmp_path: Path) -> None:
    """Verify deleting an internal project (moved to trash) and unmounting an external directory (files preserved)."""
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    trash_dir = tmp_path / "mock_trash"
    ext_dir = tmp_path / "external_field_source"
    (ext_dir / "01_访谈转录").mkdir(parents=True)
    ext_file = ext_dir / "01_访谈转录" / "ext_interview.md"
    ext_file.write_text("外部田野原件：合作社分红制度访谈记录。", encoding="utf-8")
    add_mounted_primary_project(cfg_path, "外部田野_删除测试", ext_dir)

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    app = create_app(engine=engine, trash_dir_override=trash_dir)
    try:
        with TestClient(app) as client:
            # Prepare internal project with file + annotation + gap
            assert (
                client.post(
                    "/api/project/create",
                    json={"project": "proj_to_delete", "apply_template": True},
                ).status_code
                == 200
            )
            assert (
                client.post(
                    "/api/file/upload",
                    data={
                        "kb": "primary",
                        "project": "proj_to_delete",
                        "sub_kb": "01_访谈转录",
                        "auto_sync": "true",
                    },
                    files=[
                        (
                            "files",
                            (
                                "internal_note.md",
                                "内部田野材料：网格员绩效考核方式。",
                                "text/markdown",
                            ),
                        )
                    ],
                ).status_code
                == 200
            )
            client.put(
                "/api/annotations",
                json={
                    "kb": "primary",
                    "project": "proj_to_delete",
                    "rel_path": "01_访谈转录/internal_note.md",
                    "tags": ["网格考核"],
                    "clean_status": "verified",
                },
            )
            client.post(
                "/api/gaps",
                json={
                    "kb": "primary",
                    "project": "proj_to_delete",
                    "sub_kb": "01_访谈转录",
                    "title": "缺：镇干部补充访谈",
                },
            )

            # Sync external mount and add annotation + gap
            assert (
                client.post(
                    "/api/sync",
                    json={"kb": "primary", "project": "外部田野_删除测试"},
                ).status_code
                == 200
            )
            client.put(
                "/api/annotations",
                json={
                    "kb": "primary",
                    "project": "外部田野_删除测试",
                    "rel_path": "01_访谈转录/ext_interview.md",
                    "tags": ["分红"],
                    "clean_status": "verified",
                },
            )
            client.post(
                "/api/gaps",
                json={
                    "kb": "primary",
                    "project": "外部田野_删除测试",
                    "sub_kb": "01_访谈转录",
                    "title": "缺：外挂资料缺口",
                },
            )

            # 1. Remove externally mounted project -> only config + DB cleared; local files untouched!
            del_ext = client.post(
                "/api/project/delete",
                json={"project": "外部田野_删除测试"},
            )
            assert del_ext.status_code == 200, del_ext.text
            ext_body = del_ext.json()
            assert ext_body["is_external_mount"] is True
            assert ext_body["deleted_documents"] == 1
            assert ext_file.exists()
            assert "合作社分红制度" in ext_file.read_text(encoding="utf-8")
            assert not (trash_dir / "external_field_source").exists()

            reloaded = load_config(cfg_path)
            assert "外部田野_删除测试" not in reloaded.mounted_primary_projects

            # Search & gaps & overview reflect removal
            assert (
                client.post(
                    "/api/search",
                    json={
                        "kb": "primary",
                        "project": "外部田野_删除测试",
                        "query": "合作社分红",
                        "rerank": False,
                    },
                ).json()["count"]
                == 0
            )
            assert (
                client.get(
                    "/api/gaps", params={"kb": "primary", "project": "外部田野_删除测试"}
                ).json()["gaps"]
                == []
            )
            ov1 = client.get("/api/overview").json()
            assert not any(
                p["project"] == "外部田野_删除测试" for p in ov1["primary"]["projects"]
            )

            # 2. Delete internal project -> folder moved to mock_trash, DB & gaps cleared
            del_int = client.post(
                "/api/project/delete",
                json={"project": "proj_to_delete"},
            )
            assert del_int.status_code == 200, del_int.text
            int_body = del_int.json()
            assert int_body["is_external_mount"] is False
            assert int_body["deleted_documents"] == 1
            assert not (cfg.primary_dir / "proj_to_delete").exists()
            assert (trash_dir / "proj_to_delete" / "01_访谈转录" / "internal_note.md").exists()

            assert (
                client.post(
                    "/api/search",
                    json={
                        "kb": "primary",
                        "project": "proj_to_delete",
                        "query": "网格员绩效考核",
                        "rerank": False,
                    },
                ).json()["count"]
                == 0
            )
            assert (
                client.get(
                    "/api/gaps", params={"kb": "primary", "project": "proj_to_delete"}
                ).json()["gaps"]
                == []
            )

            # 3. Nonexistent project returns 404
            missing_resp = client.post(
                "/api/project/delete",
                json={"project": "nonexistent_proj"},
            )
            assert missing_resp.status_code == 404
    finally:
        engine.close()


def test_llm_settings_doc_summary_and_gap_analysis(tmp_path: Path) -> None:
    """Verify URL normalization, LLM settings persistence/masking, AI doc summaries, and AI gap reports."""
    from paper_rag.llm_client import _build_chat_completions_url

    # 1. ChatCompletions URL normalization
    assert (
        _build_chat_completions_url("https://api.deepseek.com")
        == "https://api.deepseek.com/v1/chat/completions"
    )
    assert (
        _build_chat_completions_url("https://api.deepseek.com/v1/")
        == "https://api.deepseek.com/v1/chat/completions"
    )
    assert (
        _build_chat_completions_url("https://relay.example.com/v1/chat/completions")
        == "https://relay.example.com/v1/chat/completions"
    )

    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    (cfg.theory_dir / "01_核心理论").mkdir(parents=True, exist_ok=True)
    (cfg.theory_dir / "01_核心理论" / "片区化治理机制.md").write_text(
        "# 片区化治理与乡村组织重塑\n\n本文考察党建引领如何通过片区联合党委整合分散村庄资源，形成可持续的内生治理合力。",
        encoding="utf-8",
    )

    captured_calls: list[dict] = []

    def fake_llm_transport(**kw):
        captured_calls.append(kw)
        sys_msg = kw["messages"][0]["content"]
        if "连接检查" in sys_msg:
            return "连接成功"
        if "审稿人" in sys_msg:
            return (
                "```json\n"
                '{"writing_advice": "建议重点比较不同片区组织整合度的差异。", '
                '"gaps": [{"kb": "theory", "sub_kb": "02_议题综述", '
                '"title": "缺：2024年后关于乡村片区化治理的英文比较研究", '
                '"priority": "high", "note": "用于与国际农村发展文献对话"}]}\n'
                "```"
            )
        return "- **核心问题**：探讨片区化联合治理如何提升资源整合能力。\n- **核心发现**：组织统合降低了交易成本。"

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    app = create_app(engine=engine, llm_transport_override=fake_llm_transport)
    try:
        with TestClient(app) as client:
            assert client.post("/api/sync", json={"kb": "all"}).status_code == 200

            # Unconfigured summary request fails clearly with HTTP 400
            unconf = client.post(
                "/api/ai/summarize-doc",
                json={"kb": "theory", "project": "", "rel_path": "01_核心理论/片区化治理机制.md"},
            )
            assert unconf.status_code == 400
            assert "尚未配置 AI 模型接口" in unconf.json()["error"]

            # 2. Save DeepSeek settings & verify masked key + preserved key on update
            put1 = client.put(
                "/api/settings/llm",
                json={
                    "provider": "deepseek",
                    "base_url": "https://api.deepseek.com/v1",
                    "api_key": "sk-deepseek-secret-1234",
                    "model": "deepseek-chat",
                },
            )
            assert put1.status_code == 200, put1.text
            assert put1.json()["llm"]["configured"] is True
            assert put1.json()["llm"]["api_key_masked"] == "sk-d***1234"
            assert "secret" not in json.dumps(put1.json())

            # Same base_url partial update keeps existing key; switching base_url without a new key is rejected (400)
            put_same = client.put(
                "/api/settings/llm",
                json={
                    "provider": "deepseek",
                    "base_url": "https://api.deepseek.com/v1/",
                    "model": "deepseek-reasoner",
                },
            )
            assert put_same.status_code == 200, put_same.text
            assert put_same.json()["llm"]["api_key_masked"] == "sk-d***1234"

            put_switch_no_key = client.put(
                "/api/settings/llm",
                json={
                    "provider": "openai_compatible",
                    "base_url": "https://relay.example.com/v1",
                    "model": "gpt-4o-mini",
                },
            )
            assert put_switch_no_key.status_code == 400
            assert "API Key" in put_switch_no_key.json()["error"]

            # Switching base_url WITH a new key succeeds cleanly
            put2 = client.put(
                "/api/settings/llm",
                json={
                    "provider": "openai_compatible",
                    "base_url": "https://relay.example.com/v1",
                    "api_key": "sk-relay-secret-5678",
                    "model": "gpt-4o-mini",
                },
            )
            assert put2.status_code == 200, put2.text
            assert put2.json()["llm"]["provider"] == "openai_compatible"
            assert put2.json()["llm"]["api_key_masked"] == "sk-r***5678"

            # Overview exposes masked LLM info only
            ov = client.get("/api/overview").json()
            assert ov["llm"]["configured"] is True
            assert ov["llm"]["model"] == "gpt-4o-mini"
            assert "sk-deepseek-secret-1234" not in json.dumps(ov)

            # 3. Connection test works through llm_transport_override
            test_resp = client.post("/api/settings/llm/test", json={})
            assert test_resp.status_code == 200, test_resp.text
            assert test_resp.json()["ok"] is True
            assert test_resp.json()["model"] == "gpt-4o-mini"

            # 4. Generate AI doc summary & ensure manual annotation save preserves it
            sum_resp = client.post(
                "/api/ai/summarize-doc",
                json={"kb": "theory", "project": "", "rel_path": "01_核心理论/片区化治理机制.md"},
            )
            assert sum_resp.status_code == 200, sum_resp.text
            assert "核心问题" in sum_resp.json()["ai_summary"]
            assert sum_resp.json()["model"] == "gpt-4o-mini"

            prev = client.get(
                "/api/file/preview",
                params={"kb": "theory", "project": "", "rel_path": "01_核心理论/片区化治理机制.md"},
            ).json()
            assert "核心问题" in prev["annotation"]["ai_summary"]

            # Save manual annotation -> ai_summary must NOT be wiped
            ann_put = client.put(
                "/api/annotations",
                json={
                    "kb": "theory",
                    "project": "",
                    "rel_path": "01_核心理论/片区化治理机制.md",
                    "tags": ["片区化", "党建引领"],
                    "note": "核心文献",
                },
            )
            assert ann_put.status_code == 200
            assert "核心问题" in ann_put.json()["annotation"]["ai_summary"]

            # 5. AI gap & writing advice generation + persistence + source='ai' gap creation
            payload = {"kb": "all", "research_topic": "片区化发展与基层治理"}
            pre = client.post("/api/ai/analyze-gaps/preview", json=payload).json()
            assert pre["requests"] == 1
            rep_resp = client.post("/api/ai/analyze-gaps", json={
                **payload, "ticket": pre["ticket"], "confirmed": True,
            })
            assert rep_resp.status_code == 202, rep_resp.text
            for _ in range(200):
                info = client.get("/api/ai/latest-report", params={"task_id": rep_resp.json()["task_id"]}).json()
                if info["task"]["status"] != "running":
                    break
                time.sleep(.02)
            assert info["task"]["status"] == "done", info
            report = info["report"]
            assert "组织整合度" in report["writing_advice"]
            assert len(report["gaps"]) == 1
            assert "priority" not in captured_calls[-1]["messages"][0]["content"]
            assert "priority" not in report["gaps"][0]
            assert report["gaps"][0]["note"] == "用于与国际农村发展文献对话"

            latest = client.get("/api/ai/latest-report", params={"kb": "all"}).json()["report"]
            assert latest["id"] == report["id"]

            g_ai = client.post(
                "/api/gaps",
                json={
                    **report["gaps"][0],
                    "source": "ai",
                },
            )
            assert g_ai.status_code == 201
            assert g_ai.json()["item"]["source"] == "ai"
    finally:
        engine.close()


def test_clipper_targets_import_downloads_handover_dedup_and_cors(tmp_path: Path) -> None:
    """Verify browser clipper CORS guards, target filtering, direct PDF upload, Downloads handover to Trash, dedup, and MD cards."""
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    (cfg.theory_dir / "01_核心理论").mkdir(parents=True, exist_ok=True)

    # Read-only external mount must be excluded from writable clipper targets & blocked on import
    ext_dir = tmp_path / "ext_ro_clipper"
    ext_dir.mkdir()
    add_mounted_primary_project(cfg_path, "ext_ro_clipper", ext_dir)

    mock_downloads = tmp_path / "Downloads"
    mock_downloads.mkdir()
    outside_dir = tmp_path / "OutsideSecret"
    outside_dir.mkdir()
    trash_dir = tmp_path / "mock_trash"

    pdf_direct = _make_pdf_bytes("CNKI direct PDF content: collective action and rural development.")
    pdf_dl_bytes = _make_pdf_bytes("CNKI captcha downloaded PDF: endogenous governance logic.")
    dl_pdf = mock_downloads / "CNKI_987654321.pdf"
    dl_pdf.write_bytes(pdf_dl_bytes)
    outside_pdf = outside_dir / "secret.pdf"
    outside_pdf.write_bytes(pdf_dl_bytes)

    engine = DualKnowledgeEngine(
        load_config(cfg_path),
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    mock_ext_dir = tmp_path / "mock_browser_ext"
    mock_ext_dir.mkdir()
    (mock_ext_dir / "manifest.json").write_text('{"manifest_version": 3}', encoding="utf-8")
    revealed_dirs: list[Path] = []
    app = create_app(
        engine=engine,
        trash_dir_override=trash_dir,
        downloads_dir_override=mock_downloads,
        extension_dir_override=mock_ext_dir,
        reveal_handler_override=revealed_dirs.append,
    )
    try:
        with TestClient(app) as client:
            # 0. Overview reports clipper extension status + reveal-extension endpoint works
            ov_clip = client.get("/api/overview").json()
            assert ov_clip["clipper"]["extension_ready"] is True
            assert ov_clip["clipper"]["extension_dir"] == str(mock_ext_dir.resolve())
            rev_resp = client.post("/api/clipper/reveal-extension")
            assert rev_resp.status_code == 200
            assert revealed_dirs == [mock_ext_dir.resolve()]

            # 1. Strict CORS origin check on /api/clipper/*
            evil = client.get(
                "/api/clipper/targets",
                headers={"Origin": "https://evil.example.com"},
            )
            assert evil.status_code == 403

            from tests.clipper_support import clipper_headers

            ext_origin = clipper_headers(mock_ext_dir)["Origin"]
            preflight = client.options(
                "/api/clipper/import",
                headers={"Origin": ext_origin},
            )
            assert preflight.status_code == 204
            assert preflight.headers.get("access-control-allow-origin") == ext_origin

            # 2. Targets endpoint lists theory sub-KBs and omits read-only primary mounts
            client.headers.update(clipper_headers(mock_ext_dir))
            targets_resp = client.get(
                "/api/clipper/targets",
                headers={"Origin": ext_origin},
            )
            assert targets_resp.status_code == 200
            assert targets_resp.headers.get("access-control-allow-origin") == ext_origin
            tdata = targets_resp.json()
            assert any(s["sub_kb"] == "01_核心理论" for s in tdata["theory_sub_kbs"])
            assert not any(p["project"] == "ext_ro_clipper" for p in tdata["primary_projects"])

            # 3. Direct multipart PDF upload + inline sync + SHA-256 dedup
            meta1 = {
                "title": "片区化推进乡村振兴的治理机制",
                "authors": ["张三", "李四"],
                "year": "2026",
                "journal": "社会学研究",
                "keywords": ["片区化", "乡村治理"],
                "abstract": "探讨片区联合党委整合资源。",
                "url": "https://kns.cnki.net/kcms2/article/abstract?v=123",
            }
            up1 = client.post(
                "/api/clipper/import",
                data={
                    "kb": "theory",
                    "sub_kb": "01_核心理论",
                    "auto_sync": "true",
                    "sync_mode": "inline",
                    "metadata": json.dumps(meta1, ensure_ascii=False),
                },
                files={"file": ("raw_cnki.pdf", pdf_direct, "application/pdf")},
            )
            assert up1.status_code == 200, up1.text
            u1 = up1.json()
            assert u1["duplicate"] is False
            assert u1["kind"] == "pdf"
            assert "张三 等 - 2026 - 片区化推进乡村振兴的治理机制.pdf" == u1["filename"]
            assert u1["sync_report"]["added_count"] == 1

            ann1 = engine.studio_store.get_annotation("theory", u1["relative_path"])
            assert ann1["year_or_date"] == "2026"
            assert ann1["author_or_role"] == "张三、李四"
            assert "片区化" in ann1["tags"]

            # Re-uploading identical bytes detects SHA-256 duplicate
            up_dup = client.post(
                "/api/clipper/import",
                data={
                    "kb": "theory",
                    "sub_kb": "01_核心理论",
                    "auto_sync": "false",
                    "metadata": json.dumps(meta1, ensure_ascii=False),
                },
                files={"file": ("another_name.pdf", pdf_direct, "application/pdf")},
            )
            assert up_dup.status_code == 200
            assert up_dup.json()["duplicate"] is True

            # Reject HTML masquerading as PDF (CNKI CAPTCHA page)
            bad_pdf = client.post(
                "/api/clipper/import",
                data={
                    "kb": "theory",
                    "sub_kb": "01_核心理论",
                    "metadata": json.dumps(meta1, ensure_ascii=False),
                },
                files={"file": ("captcha.pdf", b"<html>verify</html>", "application/pdf")},
            )
            assert bad_pdf.status_code == 400

            # 4. Downloads handover moves downloaded PDF cleanly to KB & moves Downloads copy to mock_trash
            handover = client.post(
                "/api/clipper/import",
                json={
                    "kb": "theory",
                    "sub_kb": "01_核心理论",
                    "auto_sync": True,
                    "sync_mode": "inline",
                    "local_downloaded_path": str(dl_pdf),
                    "trash_downloaded_source": True,
                    "metadata": {
                        "title": "党建引领乡村内源式治理",
                        "authors": ["王五"],
                        "year": "2025",
                        "journal": "政治学研究",
                        "keywords": ["内源式治理"],
                    },
                },
            )
            assert handover.status_code == 200, handover.text
            hdata = handover.json()
            assert hdata["duplicate"] is False
            assert hdata["filename"] == "王五 - 2025 - 党建引领乡村内源式治理.pdf"
            assert not dl_pdf.exists()
            assert (trash_dir / "CNKI_987654321.pdf").exists()

            # Reject file outside ~/Downloads -> HTTP 403
            outside_resp = client.post(
                "/api/clipper/import",
                json={
                    "kb": "theory",
                    "sub_kb": "01_核心理论",
                    "local_downloaded_path": str(outside_pdf),
                    "metadata": {"title": "越界测试"},
                },
            )
            assert outside_resp.status_code == 403
            assert outside_pdf.exists()

            # 5. Metadata-only MD card + read-only primary project guard
            card_resp = client.post(
                "/api/clipper/import",
                json={
                    "kb": "theory",
                    "sub_kb": "01_核心理论",
                    "auto_sync": True,
                    "sync_mode": "inline",
                    "metadata": {
                        "title": "仅见CAJ的早期论文",
                        "authors": ["赵六"],
                        "year": "2018",
                        "journal": "中国农村观察",
                        "abstract": "这是早期文献的摘要卡片测试。",
                    },
                },
            )
            assert card_resp.status_code == 200, card_resp.text
            assert card_resp.json()["kind"] == "card"
            assert card_resp.json()["filename"].endswith(".md")

            ro_clip = client.post(
                "/api/clipper/import",
                json={
                    "kb": "primary",
                    "project": "ext_ro_clipper",
                    "metadata": {"title": "只读挂载拒写"},
                },
            )
            assert ro_clip.status_code == 403
    finally:
        engine.close()


def test_windows_cross_platform_helpers_and_guards(tmp_path: Path, monkeypatch) -> None:
    """Verify platform_utils labels, reserved Windows filenames, path guards, overview platform info, .ico generation, and install.ps1 BOM."""
    import sys
    from PIL import Image

    project_root = Path(__file__).resolve().parents[1]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    from paper_rag.clipper import validate_downloads_pdf_path
    from paper_rag.local_ocr import get_local_ocr_engine_name, is_local_ocr_available
    from paper_rag.platform_utils import is_path_within, platform_labels
    from paper_rag.ris_importer import sanitize_stem
    from scripts.build_windows_app import generate_ico

    win_lbl = platform_labels("win32")
    assert win_lbl == {
        "os": "windows",
        "file_manager": "资源管理器",
        "trash_name": "回收站",
        "mod_key": "Ctrl+",
    }
    mac_lbl = platform_labels("darwin")
    assert mac_lbl["os"] == "macos"
    assert mac_lbl["file_manager"] == "Finder"
    assert mac_lbl["trash_name"] == "废纸篓"

    # Reserved Windows device filenames get prefixed safely
    assert sanitize_stem("CON") == "_CON"
    assert sanitize_stem("lpt1") == "_lpt1"
    assert sanitize_stem("NUL") == "_NUL"
    assert sanitize_stem("正常论文标题") == "正常论文标题"

    # Downloads boundary + case-safe containment check
    dl_dir = tmp_path / "Downloads"
    dl_dir.mkdir()
    ok_pdf = dl_dir / "sample.pdf"
    ok_pdf.write_bytes(_make_pdf_bytes("ok"))
    assert is_path_within(ok_pdf, dl_dir) is True
    assert validate_downloads_pdf_path(str(ok_pdf), allowed_downloads_dir=dl_dir) == ok_pdf.resolve()
    assert is_path_within(tmp_path / "outside.pdf", dl_dir) is False

    # Overview exposes platform dict cleanly + local OCR availability helper is callable
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    engine = DualKnowledgeEngine(
        cfg,
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    app = create_app(engine=engine)
    try:
        with TestClient(app) as client:
            ov = client.get("/api/overview").json()
            assert ov["platform"]["os"] in ("macos", "windows", "linux")
            assert isinstance(ov["platform"]["file_manager"], str)
            assert isinstance(ov["platform"]["trash_name"], str)
    finally:
        engine.close()

    assert isinstance(is_local_ocr_available(), bool)
    assert isinstance(get_local_ocr_engine_name(), str)

    # Windows multi-size .ico generation works on every OS
    ico_out = tmp_path / "AppIcon.ico"
    generate_ico(ico_out)
    assert ico_out.is_file() and ico_out.stat().st_size > 1000
    with Image.open(ico_out) as im:
        assert im.format == "ICO"

    from scripts.build_windows_app import write_windows_launchers

    _, launcher = write_windows_launchers(tmp_path)
    launcher_script = launcher.read_text(encoding="utf-16")
    assert "--disable-sync" in launcher_script
    assert "--disable-features=msImplicitSignin" in launcher_script

    # install.ps1 must have strictly ONE UTF-8 BOM for PowerShell 5.1 compatibility
    ps1 = project_root / "install.ps1"
    assert ps1.is_file()
    raw_head = ps1.read_bytes()[:6]
    assert raw_head.startswith(b"\xef\xbb\xbf"), f"Expected UTF-8 BOM in install.ps1, got {raw_head!r}"
    assert not raw_head.startswith(b"\xef\xbb\xbf\xef\xbb\xbf"), f"Duplicate UTF-8 BOM in install.ps1: {raw_head!r}"
    assert (project_root / "双击安装_Windows.bat").is_file()
    assert (project_root / ".github" / "workflows" / "ci.yml").is_file()

    # Windowless pythonw.exe stdio guard binds UTF-8 log stream cleanly
    from paper_rag.web_server import _ensure_stdio_for_windowless

    studio_log = tmp_path / "studio.log"
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    _ensure_stdio_for_windowless(studio_log)
    try:
        assert sys.stdout is not None and sys.stderr is not None
        assert sys.stdout.isatty() is False
        assert sys.stderr.isatty() is False
        print("windowless stdio 中文日志测试")
        assert "windowless stdio 中文日志测试" in studio_log.read_text(encoding="utf-8")
    finally:
        for stream in {sys.stdout, sys.stderr}:
            if stream is not None:
                stream.close()

    # Lightweight Windows package builder excludes private data & enforces CRLF/single-BOM
    from zipfile import ZipFile
    from scripts.pack_windows_lite import build_windows_lite_zip

    lite_zip = tmp_path / "PaperRAG_Windows_Lite_test.zip"
    pack_res = build_windows_lite_zip(lite_zip, project_root=project_root)
    assert lite_zip.is_file()
    assert 10_000 < pack_res["size_bytes"] < 5_000_000
    with ZipFile(lite_zip, "r") as zf:
        names = zf.namelist()
        assert "PaperRAG_Windows_Lite/双击安装_Windows.bat" in names
        assert "PaperRAG_Windows_Lite/install.ps1" in names
        assert "PaperRAG_Windows_Lite/必读_Windows体验与测试说明.txt" in names
        assert "PaperRAG_Windows_Lite/pyproject.toml" in names
        assert "PaperRAG_Windows_Lite/LICENSE" in names
        assert "PaperRAG_Windows_Lite/docs/CHANGELOG_2026-12-09.md" in names
        assert "PaperRAG_Windows_Lite/uv.lock" in names
        assert "PaperRAG_Windows_Lite/src/paper_rag/cli.py" in names
        assert "PaperRAG_Windows_Lite/src/paper_rag/web_server.py" in names
        assert "PaperRAG_Windows_Lite/browser_extension/manifest.json" in names
        assert "PaperRAG_Windows_Lite/scripts/build_windows_app.py" in names

        forbidden_markers = (
            "config.toml",
            "knowledge_base/",
            ".venv/",
            ".git/",
            "install.sh",
            "双击安装.command",
            ".vbs",
        )
        for entry in names:
            assert not any(m in entry for m in forbidden_markers), f"Unexpected entry in lite zip: {entry}"

        bat_bytes = zf.read("PaperRAG_Windows_Lite/双击安装_Windows.bat")
        assert b"\r\n" in bat_bytes
        ps1_bytes = zf.read("PaperRAG_Windows_Lite/install.ps1")
        assert ps1_bytes.startswith(b"\xef\xbb\xbf")
        assert not ps1_bytes.startswith(b"\xef\xbb\xbf\xef\xbb\xbf")
        ps1_text = ps1_bytes.decode("utf-8-sig")
        assert "-m paper_rag.cli --config $cfgToml warmup" in ps1_text
        assert "-m paper_rag.cli --config $cfgToml seed-templates --project default" in ps1_text
        assert "| & $venvPy -" not in ps1_text, "PowerShell 5.1 can prefix stdin with a BOM"


def test_bad_search_payload_duplicate_project_and_pdf_upload_name(tmp_path: Path) -> None:
    cfg = load_config(_write_test_config(tmp_path))
    engine = DualKnowledgeEngine(
        cfg, embedder=DeterministicTestEmbedder(), reranker=DeterministicTestReranker()
    )
    try:
        with TestClient(create_app(engine=engine)) as client:
            for payload in ({"query": "题名", "top_k": "abc"}, {"query": "题名", "top_k": -2},
                            {"exact_phrase": [1]}, []):
                resp = client.post("/api/search", json=payload)
                assert resp.status_code == 400 and "error" in resp.json()
            bad_json = client.post(
                "/api/search", content="{", headers={"Content-Type": "application/json"}
            )
            assert bad_json.status_code == 400 and "刷新" in bad_json.json()["error"]
            assert "JSON" not in bad_json.json()["error"]

            created = client.post("/api/project/create", json={"project": "同名项目"})
            assert created.status_code == 200
            directory = Path(created.json()["directory"])
            original = directory / "访谈.md"
            original.write_text("保留原件", encoding="utf-8")
            duplicate = client.post("/api/project/create", json={"project": "同名项目"})
            assert duplicate.status_code == 409 and "已存在" in duplicate.json()["error"]
            assert original.read_text(encoding="utf-8") == "保留原件"

            files = {"file": ("中文章节目录.pdf", _make_pdf_bytes("PDF source"), "application/pdf")}
            toc = client.post("/api/pdf/inspect-toc", files=files)
            assert toc.status_code == 200 and toc.json()["filename"] == "中文章节目录.pdf"
            sliced = client.post(
                "/api/pdf/slice-import", files=files,
                data={"kb": "theory", "page_start": "1", "page_end": "1", "auto_sync": "false"},
            )
            assert sliced.status_code == 200, sliced.text
            assert (cfg.theory_dir / "中文章节目录_p1-1.pdf").is_file()
    finally:
        engine.close()


def test_local_api_rejects_cross_site_and_rebinding_requests(tmp_path: Path) -> None:
    cfg = load_config(_write_test_config(tmp_path))
    engine = DualKnowledgeEngine(
        cfg, embedder=DeterministicTestEmbedder(), reranker=DeterministicTestReranker()
    )
    try:
        with TestClient(create_app(engine=engine)) as client:
            # DNS rebinding: a foreign Host header is refused even for reads.
            rebound = client.get("/api/health", headers={"Host": "evil.example:8765"})
            assert rebound.status_code == 403
            health = client.get("/api/health")
            from paper_rag import __version__

            assert health.status_code == 200 and health.json()["version"] == __version__

            # Cross-site no-cors POST (text/plain skips CORS preflight) is refused.
            payload = json.dumps({"project": "跨站项目"})
            evil = client.post(
                "/api/project/create",
                content=payload,
                headers={"Origin": "https://evil.example", "Content-Type": "text/plain"},
            )
            assert evil.status_code == 403
            assert not (cfg.primary_dir / "跨站项目").exists()
            null_origin = client.post(
                "/api/project/create", content=payload, headers={"Origin": "null"}
            )
            assert null_origin.status_code == 403

            # Same-origin page requests and Origin-less tooling still work.
            same = client.post(
                "/api/project/create",
                json={"project": "同源项目"},
                headers={"Origin": "http://testserver"},
            )
            assert same.status_code == 200, same.text
            assert client.post("/api/project/create", json={"project": "工具项目"}).status_code == 200

            # The stored LLM key is never sent to a different endpoint.
            leak = client.post(
                "/api/settings/llm/test", json={"base_url": "https://evil.example/v1"}
            )
            assert leak.status_code == 400 and "API Key" in leak.json()["error"]
    finally:
        engine.close()


def test_remount_keeps_backslashes_valid_toml(tmp_path: Path) -> None:
    cfg_path = _write_test_config(tmp_path)
    target = tmp_path / "C:\\Users\\x"  # literal backslashes, like a Windows path
    target.mkdir()
    add_mounted_primary_project(cfg_path, "外部项目", target)
    add_mounted_primary_project(cfg_path, "外部项目", target)  # re-mount replaces in place
    cfg = load_config(cfg_path)
    assert cfg.mounted_primary_projects["外部项目"] == target.resolve()


def test_p0_security_integrity_and_scale_fixes(tmp_path: Path, monkeypatch) -> None:
    """Regression suite covering P0-01..P0-07 from the 2026-12-11 swarm QA audit."""
    import shutil
    import sqlite3
    import subprocess
    import sys

    from paper_rag.config import set_llm_config, set_reranker_enabled
    from paper_rag.indexer import find_valid_derived_text
    from paper_rag.platform_utils import move_to_trash

    # --- P0-01: Symlink .oxr.md escape must never leak outside files ---
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("TOP_SECRET_OUTSIDE_CONTENT", encoding="utf-8")
    sym_pdf = cfg.theory_dir / "sym.pdf"
    sym_pdf.write_bytes(_make_pdf_bytes("Normal inside PDF body."))
    sym_oxr = cfg.theory_dir / "sym.oxr.md"
    symlink_supported = True
    try:
        sym_oxr.symlink_to(outside_secret)
    except OSError:
        symlink_supported = False
    if symlink_supported:
        assert find_valid_derived_text(sym_pdf, cfg.theory_dir) is None
        engine_sym = DualKnowledgeEngine(
            cfg,
            embedder=DeterministicTestEmbedder(),
            reranker=DeterministicTestReranker(),
        )
        try:
            with TestClient(create_app(engine=engine_sym)) as client:
                prev = client.get(
                    "/api/file/preview",
                    params={"kb": "theory", "project": "", "rel_path": "sym.pdf"},
                )
                assert prev.status_code == 200
                body = prev.json()
                assert body["oxr_derived_rel_path"] is None
                assert body["derived_text_rel_path"] is None
                assert "TOP_SECRET_OUTSIDE_CONTENT" not in body["derived_preview_text"]
        finally:
            engine_sym.close()

    # --- P0-02: config.toml escapes newlines and preserves commented/indented sections ---
    cfg_p02 = tmp_path / "p02_config.toml"
    cfg_p02.write_text(
        '[reranker] # keep comment\n  enabled = true\n\n'
        '[llm] # llm section\nprovider = "deepseek"\nbase_url = "https://api.deepseek.com/v1"\n'
        'api_key = ""\nmodel = "deepseek-chat"\n\n'
        '[oxr] # keep oxr\nbase_url = "https://example.oxr"\napi_key = "oxr-keep"\n',
        encoding="utf-8",
    )
    set_reranker_enabled(cfg_p02, False)
    set_llm_config(
        cfg_p02,
        provider="deepseek",
        base_url="https://api.deepseek.com/v1",
        api_key="sk-line1\nline2",
        model="deepseek-chat",
    )
    reloaded_p02 = load_config(cfg_p02)
    assert reloaded_p02.reranker.enabled is False
    assert reloaded_p02.llm.api_key == "sk-line1\nline2"
    assert reloaded_p02.oxr.api_key == "oxr-keep"
    assert reloaded_p02.oxr.base_url == "https://example.oxr"

    # --- P0-03: rename_sub_kb_references must not match sibling via SQL LIKE `_` wildcard ---
    engine = DualKnowledgeEngine(
        cfg,
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    try:
        engine.studio_store.upsert_annotation(
            kb="theory", relative_path="01_A/docA.md", author_or_role="作者A"
        )
        engine.studio_store.upsert_annotation(
            kb="theory", relative_path="01XA/docX.md", author_or_role="作者X"
        )
        engine.studio_store.rename_sub_kb_references("theory", "01_A", "01_B")
        assert (
            engine.studio_store.get_annotation("theory", "01_B/docA.md")["author_or_role"]
            == "作者A"
        )
        assert (
            engine.studio_store.get_annotation("theory", "01XA/docX.md")["author_or_role"]
            == "作者X"
        )
        assert (
            engine.studio_store.get_annotation("theory", "01_B/docX.md")["author_or_role"]
            == ""
        )

        # --- P0-05: failed store write rolls back cleanly without poisoning connection ---
        p_dir = cfg.primary_dir / "p1"
        p_dir.mkdir(parents=True, exist_ok=True)
        f1 = p_dir / "doc1.md"
        f1.write_text("访谈A内容", encoding="utf-8")
        p2_dir = cfg.primary_dir / "p2"
        p2_dir.mkdir(parents=True, exist_ok=True)
        f2 = p2_dir / "doc1.md"
        f2.write_text("访谈B内容", encoding="utf-8")
        engine.sync_primary()
        try:
            engine.primary_store.rename_project_references(
                "p1", "p2", old_root=p_dir, new_root=p2_dir
            )
            raise AssertionError("Expected IntegrityError on colliding source_path")
        except sqlite3.IntegrityError:
            pass
        assert engine.primary_store._conn.in_transaction is False
        # Subsequent writes succeed cleanly
        f3 = p_dir / "doc3.md"
        f3.write_text("访谈C新增内容", encoding="utf-8")
        rep_after = engine.sync_primary(project="p1")
        assert len(rep_after.added) == 1

        # --- P0-06: allowed_doc_keys with >1000 keys must not hit SQLite expression depth limit ---
        large_keys = {("p1", f"fake_{i}.pdf") for i in range(1200)}
        large_keys.add(("p1", "doc1.md"))
        hits = engine.primary_store.search(
            "访谈A内容",
            embedder=engine.embedder,
            project="p1",
            allowed_doc_keys=large_keys,
        )
        assert len(hits) == 1 and hits[0].relative_path == "doc1.md"

        # --- P0-07: temporarily offline mounted external project preserves existing index ---
        ext_mount = tmp_path / "ext_usb_drive"
        ext_mount.mkdir()
        (ext_mount / "field_note.md").write_text("移动硬盘里的田野笔记", encoding="utf-8")
        add_mounted_primary_project(cfg_path, "ExtOffline", ext_mount)
        engine.sync_primary(project="ExtOffline")
        assert len(engine.primary_store.get_indexed_documents(project="ExtOffline")) == 1
        # Simulate external drive disconnect
        shutil.rmtree(ext_mount)
        rep_offline = engine.sync_primary()
        assert len(engine.primary_store.get_indexed_documents(project="ExtOffline")) == 1
        assert any("ExtOffline" in str(w.get("file", "")) for w in rep_offline.warnings)
    finally:
        engine.close()

    # --- P0-04: same-second move_to_trash collisions never overwrite earlier trashed files ---
    trash_dir = tmp_path / "trash_p04"
    src_root = tmp_path / "src_p04"
    src_root.mkdir()
    for idx, content in enumerate(("C1", "C2", "C3"), start=1):
        d = src_root / f"d{idx}"
        d.mkdir()
        fp = d / "dup.txt"
        fp.write_text(content, encoding="utf-8")
        move_to_trash(fp, trash_dir_override=trash_dir)
    trashed_contents = sorted(p.read_text(encoding="utf-8") for p in trash_dir.iterdir())
    assert trashed_contents == ["C1", "C2", "C3"]

    if sys.platform == "darwin":
        def _timeout_run(*_a, **_kw):
            raise subprocess.TimeoutExpired(cmd="osascript", timeout=10)

        monkeypatch.setattr(subprocess, "run", _timeout_run)
        fake_home = tmp_path / "fake_home"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
        tfile = tmp_path / "timeout_trash.txt"
        tfile.write_text("fallback_ok", encoding="utf-8")
        dest_fb = move_to_trash(tfile)
        assert dest_fb.is_file() and dest_fb.read_text(encoding="utf-8") == "fallback_ok"
