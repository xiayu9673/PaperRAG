"""Regression tests for P2-05 (config chunking), P2-12, P2-13, and P2-14."""

from __future__ import annotations

import ast
import sys
import types
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from starlette.testclient import TestClient

from paper_rag import platform_utils, web_server
from paper_rag.config import load_config
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.web_server import _open_unique_file_exclusive, _safe_filename, create_app
from tests.test_rag_pipeline import (
    DeterministicTestEmbedder,
    DeterministicTestReranker,
    _write_test_config,
)


def _make_pdf_bytes(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text, fontsize=11)
    data = doc.tobytes()
    doc.close()
    return data


def test_p2_05_config_chunking_guardrails(tmp_path: Path) -> None:
    """P2-05: load_config clamps chunk_size >= 50 and 0 <= chunk_overlap <= chunk_size - 1."""
    cfg_zero = tmp_path / "zero.toml"
    cfg_zero.write_text(
        "[chunking.theory]\n"
        "chunk_size = 0\n"
        "chunk_overlap = 200\n\n"
        "[chunking.primary]\n"
        "chunk_size = -15\n"
        "chunk_overlap = -5\n",
        encoding="utf-8",
    )
    loaded = load_config(cfg_zero)
    assert loaded.theory_chunking.chunk_size == 50
    assert loaded.theory_chunking.chunk_overlap == 49
    assert loaded.primary_chunking.chunk_size == 50
    assert loaded.primary_chunking.chunk_overlap == 0

    cfg_overlap = tmp_path / "overlap.toml"
    cfg_overlap.write_text(
        "[chunking.theory]\n"
        "chunk_size = 120\n"
        "chunk_overlap = 120\n\n"
        "[chunking.primary]\n"
        "chunk_size = 80\n"
        "chunk_overlap = 999\n",
        encoding="utf-8",
    )
    loaded2 = load_config(cfg_overlap)
    assert loaded2.theory_chunking.chunk_size == 120
    assert loaded2.theory_chunking.chunk_overlap == 119
    assert loaded2.primary_chunking.chunk_size == 80
    assert loaded2.primary_chunking.chunk_overlap == 79

    cfg_valid = tmp_path / "valid.toml"
    cfg_valid.write_text(
        "[chunking.theory]\n"
        "chunk_size = 750\n"
        "chunk_overlap = 120\n\n"
        "[chunking.primary]\n"
        "chunk_size = 550\n"
        "chunk_overlap = 100\n",
        encoding="utf-8",
    )
    loaded3 = load_config(cfg_valid)
    assert loaded3.theory_chunking.chunk_size == 750
    assert loaded3.theory_chunking.chunk_overlap == 120
    assert loaded3.primary_chunking.chunk_size == 550
    assert loaded3.primary_chunking.chunk_overlap == 100


def test_p2_12_safe_filename_and_atomic_concurrent_upload(tmp_path: Path) -> None:
    """P2-12: _safe_filename sanitizes Windows illegal chars & reserved names; uploads reserve atomically."""
    # 1. Reserved Windows device names (case-insensitive, with extensions and multi-dots)
    for raw, expected in (
        ("CON.pdf", "_CON.pdf"),
        ("con.md", "_con.md"),
        ("PRN.txt", "_PRN.txt"),
        ("AUX.docx", "_AUX.docx"),
        ("NUL.pdf", "_NUL.pdf"),
        ("COM1.pdf", "_COM1.pdf"),
        ("com9.md", "_com9.md"),
        ("LPT1.txt", "_LPT1.txt"),
        ("lpt9.pdf", "_lpt9.pdf"),
        ("CON.notes.pdf", "_CON.notes.pdf"),
    ):
        assert _safe_filename(raw) == expected

    # 2. Windows illegal characters :*?"<>| and control chars are sanitized
    cleaned_illegal = _safe_filename('bad:name*?"<>|.pdf')
    assert cleaned_illegal.endswith(".pdf")
    for ch in ':*?"<>|':
        assert ch not in cleaned_illegal

    cleaned_ctrl = _safe_filename("ctrl\x00\x07\x1fname.md")
    assert cleaned_ctrl.endswith(".md")
    assert all(ord(c) >= 0x20 and ord(c) != 0x7F for c in cleaned_ctrl)

    # Normal filenames and dot-hidden rejections still behave as expected
    assert _safe_filename("正常论文_2026.pdf") == "正常论文_2026.pdf"
    for bad in (".env", ".hidden.pdf", "..", "script.py"):
        with pytest.raises(ValueError):
            _safe_filename(bad)

    # 3. Direct atomic reservation helper guarantees zero overwrites under concurrency
    slot_dir = tmp_path / "atomic_slots"
    slot_dir.mkdir()

    def _write_slot(i: int) -> Path:
        p, fh = _open_unique_file_exclusive(slot_dir, "same.md")
        with fh:
            fh.write(f"slot-{i}".encode("utf-8"))
        return p

    with ThreadPoolExecutor(max_workers=10) as ex:
        paths = list(ex.map(_write_slot, range(10)))

    assert len(set(paths)) == 10
    contents = {p.read_text(encoding="utf-8") for p in paths}
    assert contents == {f"slot-{i}" for i in range(10)}

    # 4. End-to-end /api/file/upload handles reserved names, illegal chars, and concurrent same-name uploads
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
            r_res = client.post(
                "/api/file/upload",
                data={"kb": "theory", "sub_kb": "01_核心理论", "auto_sync": "false"},
                files=[
                    ("files", ("CON.pdf", _make_pdf_bytes("reserved"), "application/pdf")),
                    ("files", ('bad:name?.md', "正文内容".encode("utf-8"), "text/markdown")),
                ],
            )
            assert r_res.status_code == 200, r_res.text
            saved = r_res.json()["saved"]
            assert "01_核心理论/_CON.pdf" in saved
            assert any(
                s.startswith("01_核心理论/")
                and s.endswith(".md")
                and ":" not in s
                and "?" not in s
                for s in saved
            )

        # Concurrent HTTP uploads of identical filename produce distinct files with all payloads preserved
        def _upload_one(idx: int) -> str:
            with TestClient(app) as c:
                resp = c.post(
                    "/api/file/upload",
                    data={"kb": "theory", "sub_kb": "02_并发测试", "auto_sync": "false"},
                    files=[
                        (
                            "files",
                            (
                                "concurrent.md",
                                f"payload-{idx}".encode("utf-8"),
                                "text/markdown",
                            ),
                        )
                    ],
                )
                assert resp.status_code == 200, resp.text
                return resp.json()["saved"][0]

        with ThreadPoolExecutor(max_workers=8) as ex:
            uploaded_rels = list(ex.map(_upload_one, range(8)))

        assert len(set(uploaded_rels)) == 8
        disk_payloads = {
            (cfg.theory_dir / rel).read_text(encoding="utf-8") for rel in uploaded_rels
        }
        assert disk_payloads == {f"payload-{i}" for i in range(8)}
    finally:
        engine.close()


def test_p2_13_rel_path_normalization_orphan_cleanup_gitkeep_gaps_and_annotations(
    tmp_path: Path,
) -> None:
    """P2-13: canonical rel_path, orphan cleanup on trash/subkb delete, .gitkeep, theory gap project guard, strict annotation types."""
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    sub_a = cfg.theory_dir / "01_A"
    sub_b = cfg.theory_dir / "02_B"
    sub_x = cfg.theory_dir / "01XA"
    sub_a.mkdir()
    sub_b.mkdir()
    sub_x.mkdir()
    (sub_a / "canon.md").write_text("规范路径测试文档。", encoding="utf-8")
    nfd_name = unicodedata.normalize("NFD", "café.md")
    nfc_name = unicodedata.normalize("NFC", "café.md")
    (sub_a / nfc_name).write_text("Unicode NFC/NFD 路径测试。", encoding="utf-8")

    trash_dir = tmp_path / "trash_p2_13"
    engine = DualKnowledgeEngine(
        cfg,
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    try:
        with TestClient(create_app(engine=engine, trash_dir_override=trash_dir)) as client:
            # 1. Non-canonical rel_path (`./01_A/canon.md`, backslashes, NFD) stay unified with canonical path
            put_ann = client.put(
                "/api/annotations",
                json={
                    "kb": "theory",
                    "rel_path": "./01_A/./canon.md",
                    "title": "规范标题",
                    "year_or_date": "2026",
                    "author_or_role": "测试作者",
                    "tags": ["制度", "田野"],
                    "note": "规范化批注",
                },
            )
            assert put_ann.status_code == 200, put_ann.text
            assert put_ann.json()["annotation"]["relative_path"] == "01_A/canon.md"
            assert put_ann.json()["annotation"]["title"] == "规范标题"

            prev_dot = client.get(
                "/api/file/preview",
                params={"kb": "theory", "rel_path": "./01_A/canon.md"},
            )
            assert prev_dot.status_code == 200, prev_dot.text
            assert prev_dot.json()["relative_path"] == "01_A/canon.md"
            assert prev_dot.json()["annotation"]["note"] == "规范化批注"

            # NFD annotation write matches NFC read
            put_nfd = client.put(
                "/api/annotations",
                json={
                    "kb": "theory",
                    "rel_path": f"01_A\\{nfd_name}",
                    "note": "NFD 归一化批注",
                },
            )
            assert put_nfd.status_code == 200
            assert put_nfd.json()["annotation"]["relative_path"] == f"01_A/{nfc_name}"
            assert (
                engine.studio_store.get_annotation("theory", f"01_A/{nfc_name}")["note"]
                == "NFD 归一化批注"
            )

            # Move using `./` path preserves annotation under new canonical path
            mv = client.post(
                "/api/file/move",
                json={
                    "kb": "theory",
                    "rel_path": "./01_A/canon.md",
                    "target_sub_kb": "02_B",
                },
            )
            assert mv.status_code == 200, mv.text
            assert mv.json()["old_rel_path"] == "01_A/canon.md"
            assert mv.json()["new_rel_path"] == "02_B/canon.md"
            assert (
                engine.studio_store.get_annotation("theory", "02_B/canon.md")["note"]
                == "规范化批注"
            )

            # 2. Trashing file cleans orphan doc_annotations (and companion annotations)
            tr = client.post(
                "/api/file/trash",
                json={"kb": "theory", "rel_path": "./02_B/canon.md"},
            )
            assert tr.status_code == 200, tr.text
            assert engine.studio_store.get_annotation("theory", "02_B/canon.md")["note"] == ""
            assert ("", "02_B/canon.md") not in engine.studio_store.list_annotations("theory")

            # Trash the remaining file in 01_A so 01_A becomes empty
            assert (
                client.post(
                    "/api/file/trash",
                    json={"kb": "theory", "rel_path": f"01_A/{nfc_name}"},
                ).status_code
                == 200
            )
            assert ("", f"01_A/{nfc_name}") not in engine.studio_store.list_annotations("theory")

            # 3. Deleting empty sub-KB with .gitkeep / .DS_Store succeeds and cleans studio.db orphans
            (sub_a / ".gitkeep").write_text("", encoding="utf-8")
            (sub_a / ".DS_Store").write_bytes(b"mac")
            engine.studio_store.upsert_sub_kb_setting(kb="theory", sub_kb="01_A", description="待清理")
            engine.studio_store.upsert_sub_kb_setting(kb="theory", sub_kb="01XA", description="兄弟保留")
            engine.studio_store.add_gap(kb="theory", sub_kb="01_A", title="待清理缺口")
            engine.studio_store.add_gap(kb="theory", sub_kb="01XA", title="兄弟缺口")
            engine.studio_store.upsert_annotation(kb="theory", relative_path="01_A/orphan.md", note="孤儿")
            engine.studio_store.upsert_annotation(kb="theory", relative_path="01XA/keep.md", note="保留")

            del_sub = client.post("/api/subkb/delete", json={"kb": "theory", "sub_kb": "01_A"})
            assert del_sub.status_code == 200, del_sub.text
            assert not sub_a.exists()
            assert engine.studio_store.get_sub_kb_setting("theory", "01_A")["description"] == ""
            assert engine.studio_store.list_gaps(kb="theory", sub_kb="01_A") == []
            assert ("", "01_A/orphan.md") not in engine.studio_store.list_annotations("theory")
            # Sibling 01XA untouched (no LIKE `_` wildcard over-deletion)
            assert engine.studio_store.get_sub_kb_setting("theory", "01XA")["description"] == "兄弟保留"
            assert len(engine.studio_store.list_gaps(kb="theory", sub_kb="01XA")) == 1
            assert engine.studio_store.get_annotation("theory", "01XA/keep.md")["note"] == "保留"

            # Sub-KB with unknown hidden file `.secret` is refused with 409 (no raw Errno 66 path leak)
            (sub_b / ".secret").write_text("do not delete silently", encoding="utf-8")
            del_secret = client.post("/api/subkb/delete", json={"kb": "theory", "sub_kb": "02_B"})
            assert del_secret.status_code == 409
            assert str(cfg.theory_dir) not in del_secret.json()["error"]

            # 4. POST /api/gaps & StudioStore.add_gap clear project when kb == "theory"
            g_resp = client.post(
                "/api/gaps",
                json={
                    "kb": "theory",
                    "project": "stale_project",
                    "sub_kb": "01XA",
                    "title": "理论库不允许残留 project",
                },
            )
            assert g_resp.status_code == 201, g_resp.text
            assert g_resp.json()["item"]["project"] == ""

            direct_g = engine.studio_store.add_gap(
                kb="theory", project="another_stale", title="直接调用清理 project"
            )
            assert direct_g["project"] == ""

            # 5. PUT /api/annotations strict field type validation (all invalid types -> 400)
            bad_payloads: list[dict[str, Any]] = [
                {"kb": "theory", "rel_path": "a.md", "tags": "社会学"},
                {"kb": "theory", "rel_path": "a.md", "tags": [123]},
                {"kb": "theory", "rel_path": "a.md", "tags": ["ok", {"x": 1}]},
                {"kb": "theory", "rel_path": "a.md", "year_or_date": 2024},
                {"kb": "theory", "rel_path": "a.md", "note": 123},
                {"kb": "theory", "rel_path": "a.md", "author_or_role": ["张三"]},
                {"kb": "theory", "rel_path": "a.md", "title": 42},
                {"kb": "theory", "rel_path": "a.md", "title": True},
                {"kb": "theory", "rel_path": "a.md", "clean_status": 1},
                {"kb": "theory", "rel_path": "../escape.md", "note": "x"},
                {"kb": "bogus", "rel_path": "a.md", "note": "x"},
                {"kb": 123, "rel_path": "a.md", "note": "x"},
            ]
            for payload in bad_payloads:
                r = client.put("/api/annotations", json=payload)
                assert r.status_code == 400, f"Expected 400 for {payload!r}, got {r.status_code}: {r.text}"
    finally:
        engine.close()


def test_p2_14_kb_validation_reveal_403_no_dup_except_and_windows_platform_utils(
    tmp_path: Path, monkeypatch
) -> None:
    """P2-14: strict kb validation, /api/file/reveal 403, zero duplicate excepts, Windows explorer/picker fixes."""
    # 1. AST check: zero duplicate except handlers in web_server.py
    ws_path = Path(web_server.__file__).resolve()
    tree = ast.parse(ws_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Try):
            seen: list[str] = []
            for handler in node.handlers:
                sig = ast.dump(handler.type) if handler.type else "None"
                assert sig not in seen, f"Duplicate except handler {sig} at line {handler.lineno}"
                seen.append(sig)

    # 2. HTTP endpoints: invalid kb returns 400 (never silently falls back to primary), /api/file/reveal returns 403 on traversal
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    (cfg.theory_dir / "note.md").write_text("理论测试文本。", encoding="utf-8")

    engine = DualKnowledgeEngine(
        cfg,
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    try:
        with TestClient(create_app(engine=engine)) as client:
            # Invalid kb across GET endpoints
            for url, params in (
                ("/api/files", {"kb": "bogus_kb"}),
                ("/api/file/preview", {"kb": "bogus_kb", "rel_path": "note.md"}),
                ("/api/file/raw", {"kb": "bogus_kb", "rel_path": "note.md"}),
                ("/api/gaps", {"kb": "bogus_kb"}),
                ("/api/ai/latest-report", {"kb": "bogus_kb"}),
            ):
                r = client.get(url, params=params)
                assert r.status_code == 400, f"GET {url} returned {r.status_code}"

            # Invalid kb across POST/PUT endpoints
            from tests.clipper_support import clipper_headers

            ext_headers = clipper_headers()
            for method, url, payload in (
                ("POST", "/api/sync", {"kb": "bogus_kb"}),
                ("POST", "/api/search", {"kb": "bogus_kb", "query": "理论"}),
                ("POST", "/api/file/reveal", {"kb": "bogus_kb", "rel_path": "note.md"}),
                ("POST", "/api/file/move", {"kb": "bogus_kb", "rel_path": "note.md", "target_sub_kb": ""}),
                ("POST", "/api/file/trash", {"kb": "bogus_kb", "rel_path": "note.md"}),
                ("PUT", "/api/annotations", {"kb": "bogus_kb", "rel_path": "note.md", "note": "x"}),
                ("POST", "/api/subkb/create", {"kb": "bogus_kb", "sub_kb": "01_test"}),
                ("PUT", "/api/subkb/settings", {"kb": "bogus_kb", "sub_kb": "01_test"}),
                ("POST", "/api/subkb/rename", {"kb": "bogus_kb", "old_sub_kb": "a", "new_sub_kb": "b"}),
                ("POST", "/api/subkb/delete", {"kb": "bogus_kb", "sub_kb": "01_test"}),
                ("POST", "/api/gaps", {"kb": "bogus_kb", "title": "x"}),
                ("POST", "/api/ai/summarize-doc", {"kb": "bogus_kb", "rel_path": "note.md"}),
                ("POST", "/api/ai/analyze-gaps", {"kb": "bogus_kb"}),
                ("POST", "/api/file/oxr-parse", {"kb": "bogus_kb", "rel_path": "a.pdf"}),
                ("POST", "/api/file/local-ocr", {"kb": "bogus_kb", "rel_path": "a.pdf"}),
                ("POST", "/api/clipper/import", {"kb": "bogus_kb", "metadata": {"title": "x"}}),
            ):
                r = client.request(method, url, json=payload,
                                   headers=ext_headers if url == "/api/clipper/import" else None)
                assert r.status_code == 400, f"{method} {url} returned {r.status_code}: {r.text}"

            # /api/file/reveal path traversal returns 403 (never 400)
            rev_trav = client.post(
                "/api/file/reveal",
                json={"kb": "theory", "rel_path": "../../etc/passwd"},
            )
            assert rev_trav.status_code == 403, rev_trav.text
    finally:
        engine.close()

    # 3. platform_utils: Windows explorer /select properly quotes paths with commas
    comma_dir = tmp_path / "dir, with, commas"
    comma_dir.mkdir()
    comma_file = comma_dir / "paper, v1.pdf"
    comma_file.write_bytes(_make_pdf_bytes("comma test"))

    popen_calls: list[Any] = []

    def _fake_popen(cmd, **_kw):
        popen_calls.append(cmd)
        return object()

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(platform_utils.subprocess, "Popen", _fake_popen)
    platform_utils.reveal_in_file_manager(comma_file, mode="reveal")
    assert len(popen_calls) == 1
    cmd = popen_calls[0]
    assert isinstance(cmd, str)
    assert cmd == f'explorer /select,"{comma_file.resolve()}"'

    # 4. platform_utils: _pick_directory_windows falls back smoothly to Tkinter on FileNotFoundError/OSError
    picked_dir = tmp_path / "tk_picked_folder"
    picked_dir.mkdir()
    destroyed = {"flag": False}

    class _FakeRoot:
        def withdraw(self) -> None:
            pass

        def attributes(self, *_a, **_kw) -> None:
            pass

        def destroy(self) -> None:
            destroyed["flag"] = True

    fake_tk = types.ModuleType("tkinter")
    fake_tk.Tk = _FakeRoot  # type: ignore[attr-defined]
    fake_fd = types.ModuleType("tkinter.filedialog")
    fake_fd.askdirectory = lambda **_kw: str(picked_dir)  # type: ignore[attr-defined]
    fake_tk.filedialog = fake_fd  # type: ignore[attr-defined]

    def _missing_powershell(*_a, **_kw):
        raise FileNotFoundError("powershell not found")

    monkeypatch.setattr(platform_utils.subprocess, "run", _missing_powershell)
    monkeypatch.setitem(sys.modules, "tkinter", fake_tk)
    monkeypatch.setitem(sys.modules, "tkinter.filedialog", fake_fd)

    chosen = platform_utils._pick_directory_windows("选择目录", str(tmp_path))
    assert chosen == picked_dir.resolve()
    assert destroyed["flag"] is True

    # If Tkinter also fails, raises RuntimeError (never UnboundLocalError)
    fake_fd.askdirectory = lambda **_kw: (_ for _ in ()).throw(RuntimeError("no display"))  # type: ignore[attr-defined]
    with pytest.raises(RuntimeError, match="无法打开系统文件夹选择器"):
        platform_utils._pick_directory_windows("选择目录", str(tmp_path))


def test_api_sync_deduplicates_concurrent_same_scope_requests(tmp_path: Path) -> None:
    """Clicking sync twice for the same scope must coalesce instead of queueing duplicate tasks."""
    import asyncio
    import threading
    import httpx

    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    engine = DualKnowledgeEngine(
        cfg,
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    entered = threading.Event()
    release = threading.Event()
    sync_calls = {"theory": 0}
    orig_sync_theory = engine.sync_theory

    def _slow_sync_theory(*args, **kwargs):
        sync_calls["theory"] += 1
        entered.set()
        assert release.wait(5), "timed out waiting to release slow sync"
        return orig_sync_theory(*args, **kwargs)

    engine.sync_theory = _slow_sync_theory  # type: ignore[method-assign]
    app = create_app(engine=engine)

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            first_req = asyncio.create_task(
                client.post("/api/sync", headers={"X-Task-Id": "sync-first"}, json={"kb": "all"})
            )
            await asyncio.to_thread(entered.wait, 5)
            assert entered.is_set()

            # Second identical request returns immediately as coalesced, without creating a 2nd active task
            second_resp = await client.post(
                "/api/sync", headers={"X-Task-Id": "sync-second"}, json={"kb": "all"}
            )
            assert second_resp.status_code == 200
            second_data = second_resp.json()
            assert second_data["ok"] is True
            assert second_data["already_running"] is True
            assert second_data["task_id"] == "sync-first"

            tasks_mid = (await client.get("/api/tasks")).json()
            active_syncs = [t for t in tasks_mid["active"] if t["kind"] == "sync"]
            assert len(active_syncs) == 1
            assert active_syncs[0]["task_id"] == "sync-first"

            release.set()
            first_resp = await first_req
            assert first_resp.status_code == 200
            first_data = first_resp.json()
            assert first_data["ok"] is True
            assert first_data.get("already_running") is not True
            assert sync_calls["theory"] == 1

            # After completion, a subsequent sync runs normally again (slot was released)
            third_resp = await client.post(
                "/api/sync", headers={"X-Task-Id": "sync-third"}, json={"kb": "all"}
            )
            assert third_resp.status_code == 200
            assert third_resp.json().get("already_running") is not True
            assert sync_calls["theory"] == 2

    try:
        asyncio.run(_run())
    finally:
        release.set()
        engine.close()


def _make_scanned_pdf_bytes(num_pages: int = 2) -> bytes:
    """Create a pure image-based PDF (zero text layer) to trigger scanned detection."""
    from PIL import Image
    import io

    img = Image.new("RGB", (400, 300), color=(240, 240, 240))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    png = buf.getvalue()

    doc = pymupdf.open()
    for _ in range(num_pages):
        page = doc.new_page(width=400, height=300)
        page.insert_image(page.rect, stream=png)
    data = doc.tobytes()
    doc.close()
    return data


def test_auto_local_ocr_short_scan_success_fallback_and_page_limit(tmp_path: Path) -> None:
    """Short pure-scanned PDFs auto-run local OCR; insufficient output falls back to warning + OXR hint."""
    from paper_rag.feedback import document_issue

    cfg_path = _write_test_config(tmp_path)
    cfg_path.write_text(
        cfg_path.read_text(encoding="utf-8")
        + "\n[parsing]\nauto_local_ocr_enabled = true\nauto_local_ocr_max_pages = 3\nauto_local_ocr_min_chars_per_page = 15\n",
        encoding="utf-8",
    )
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    # 1. Short pure-scanned PDF (2 pages <= 3) -> succeeds via auto local OCR
    short_ok = cfg.theory_dir / "short_ok.pdf"
    short_ok.write_bytes(_make_scanned_pdf_bytes(2))

    # 2. Long pure-scanned PDF (4 pages > 3) -> skipped by auto OCR, stays warning
    long_scan = cfg.theory_dir / "long_scan.pdf"
    long_scan.write_bytes(_make_scanned_pdf_bytes(4))

    ocr_calls: list[int] = []

    def _good_ocr(imgs: list[Path]) -> list[str]:
        ocr_calls.append(len(imgs))
        return ["这是本机离线识别提取出的清晰社科访谈正文内容，用于验证自动入库检索。"] * len(imgs)

    engine = DualKnowledgeEngine(
        cfg,
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    engine._auto_ocr_fn = _good_ocr
    try:
        rep = engine.sync_theory()
        assert len(ocr_calls) == 1 and ocr_calls[0] == 2
        assert (cfg.theory_dir / "short_ok.ocr.md").is_file()
        assert not (cfg.theory_dir / "long_scan.ocr.md").exists()
        assert "short_ok.pdf" in rep.searchable
        assert not any(w["file"] == "short_ok.pdf" for w in rep.warnings)
        assert any(w["file"] == "long_scan.pdf" for w in rep.warnings)

        ov = engine.get_studio_overview()
        assert ov["theory"]["warning_count"] == 1  # only long_scan.pdf

        # 3. Low-quality/empty OCR fallback -> removes junk .ocr.md and suggests cloud OXR
        short_blur = cfg.theory_dir / "short_blur.pdf"
        short_blur.write_bytes(_make_scanned_pdf_bytes(2))
        engine._auto_ocr_fn = lambda imgs: ["  "] * len(imgs)

        rep2 = engine.sync_theory()
        assert not (cfg.theory_dir / "short_blur.ocr.md").exists()
        blur_warn = next(w for w in rep2.warnings if w["file"] == "short_blur.pdf")
        kind, msgs = document_issue(blur_warn["warnings"])
        assert kind == "扫描件"
        assert "已尝试本地离线 OCR" in msgs[0]
        assert "云端 OXR" in msgs[0]

        # 4. Re-indexing scanned PDFs that ALREADY have valid .ocr.md must NOT emit stale scan warnings
        #    in report.warnings (notification center), while mismatched/missing sidecars still warn.
        rep_reindex_t = engine.sync_theory(force_reindex=True)
        assert not any(w["file"] == "short_ok.pdf" for w in rep_reindex_t.warnings)
        assert any(w["file"] == "long_scan.pdf" for w in rep_reindex_t.warnings)

        # Tampered/mismatched sidecar hash must NOT suppress warning
        bad_side = cfg.theory_dir / "long_scan.ocr.md"
        bad_side.write_text(
            "> **本地离线 OCR 派生稿**\n> - PaperRAG-PDF-SHA256: " + ("0" * 64) + "\n\n## [第 1 页]\n伪造内容\n",
            encoding="utf-8",
        )
        rep_mismatch = engine.sync_theory(force_reindex=True)
        assert any(w["file"] == "long_scan.pdf" for w in rep_mismatch.warnings)

        # Primary KB scanned PDF with existing valid .ocr.md also suppresses stale scan warning on reindex
        proj_dir = cfg.primary_dir / "proj_ocr"
        proj_dir.mkdir(parents=True, exist_ok=True)
        p_scan = proj_dir / "field_scan.pdf"
        p_scan.write_bytes(_make_scanned_pdf_bytes(2))
        engine._auto_ocr_fn = _good_ocr
        rep_p1 = engine.sync_primary(project="proj_ocr")
        assert (proj_dir / "field_scan.ocr.md").is_file()
        assert not any(w["file"] == "proj_ocr/field_scan.pdf" for w in rep_p1.warnings)
        rep_p2 = engine.sync_primary(project="proj_ocr", force_reindex=True)
        assert not any(w["file"] == "proj_ocr/field_scan.pdf" for w in rep_p2.warnings)
    finally:
        engine.close()


def test_batch_local_ocr_api_runs_queue_and_rejects_readonly(tmp_path: Path) -> None:
    """POST /api/ocr/batch queues scanned PDFs, indexes good results, flags low-quality for OXR, rejects read-only."""
    import time

    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    ro_dir = tmp_path / "external_ro"
    ro_dir.mkdir()
    (ro_dir / "ro_scan.pdf").write_bytes(_make_scanned_pdf_bytes(1))
    cfg_path.write_text(
        cfg_path.read_text(encoding="utf-8") + f'readonly_proj = "{ro_dir.as_posix()}"\n',
        encoding="utf-8",
    )
    cfg = load_config(cfg_path)

    (cfg.theory_dir / "good_book.pdf").write_bytes(_make_scanned_pdf_bytes(2))
    (cfg.theory_dir / "blank_book.pdf").write_bytes(_make_scanned_pdf_bytes(2))

    call_idx = {"n": 0}

    def _mixed_ocr(imgs: list[Path]) -> list[str]:
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            return ["开弦弓村集体经济与乡村治理田野资料完整正文，用于测试批量本地离线识别。"] * len(imgs)
        return [""] * len(imgs)

    engine = DualKnowledgeEngine(
        cfg,
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    app = create_app(engine=engine, local_ocr_override=_mixed_ocr)
    try:
        with TestClient(app) as client:
            # Initial sync -> both PDFs carry scanned warning
            assert client.post("/api/sync", json={"kb": "theory"}).status_code == 200
            ov0 = client.get("/api/overview").json()
            assert ov0["theory"]["warning_count"] == 2
            assert ov0["local_ocr"]["available"] is True

            # Read-only external mount must be rejected with 403
            ro_resp = client.post(
                "/api/ocr/batch",
                json={"kb": "primary", "project": "readonly_proj", "paths": ["ro_scan.pdf"]},
            )
            assert ro_resp.status_code == 403

            # Start batch local OCR for both theory scanned PDFs
            resp = client.post(
                "/api/ocr/batch",
                json={"kb": "theory", "paths": ["good_book.pdf", "blank_book.pdf"]},
            )
            assert resp.status_code == 200, resp.text
            job_id = resp.json()["task_id"]

            # Wait briefly for async batch task to settle
            finished = None
            for _ in range(100):
                tasks = client.get("/api/tasks").json()
                finished = next((t for t in tasks["recent"] if t["task_id"] == job_id), None)
                if finished:
                    break
                time.sleep(0.05)

            assert finished is not None, "batch OCR task did not finish in time"
            assert finished["meta"]["succeeded"] == 1
            assert finished["meta"]["failed"] == 1
            assert (cfg.theory_dir / "good_book.ocr.md").is_file()
            assert not (cfg.theory_dir / "blank_book.ocr.md").exists()
            assert any("云端 OXR" in item["reason"] for item in finished["meta"].get("issues", []))

            ov1 = client.get("/api/overview").json()
            assert ov1["theory"]["warning_count"] == 1
    finally:
        engine.close()


def test_reading_note_annotation_roundtrip(tmp_path: Path) -> None:
    """Reading notes persist separately from short memo notes in doc_annotations and appear in file preview."""
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    (cfg.theory_dir / "01_核心理论").mkdir(parents=True, exist_ok=True)
    (cfg.theory_dir / "01_核心理论" / "notes_paper.md").write_text("产权束与公共池塘治理正文。", encoding="utf-8")

    engine = DualKnowledgeEngine(
        cfg,
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    try:
        with TestClient(create_app(engine=engine)) as client:
            r_put = client.put(
                "/api/annotations",
                json={
                    "kb": "theory",
                    "project": "",
                    "relative_path": "01_核心理论/notes_paper.md",
                    "note": "短备忘",
                    "reading_note": "[p.13] 关键机制：地笼网导致公地悲剧。",
                },
            )
            assert r_put.status_code == 200, r_put.text
            ann = r_put.json()["annotation"]
            assert ann["note"] == "短备忘"
            assert ann["reading_note"] == "[p.13] 关键机制：地笼网导致公地悲剧。"

            # Updating reading_note alone must preserve existing short note
            r_patch = client.put(
                "/api/annotations",
                json={
                    "kb": "theory",
                    "project": "",
                    "relative_path": "01_核心理论/notes_paper.md",
                    "reading_note": "[p.13] 补充第二条体会。",
                },
            )
            assert r_patch.status_code == 200
            prev = client.get(
                "/api/file/preview",
                params={"kb": "theory", "project": "", "rel_path": "01_核心理论/notes_paper.md"},
            ).json()
            assert prev["annotation"]["note"] == "短备忘"
            assert prev["annotation"]["reading_note"] == "[p.13] 补充第二条体会。"
    finally:
        engine.close()


def test_batch_local_ocr_serial_queue_and_cancel(tmp_path: Path) -> None:
    """Distinct batch local OCR jobs queue serially behind an active batch and support cancelling queued entries."""
    import threading
    import time

    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    (cfg.theory_dir / "book_a.pdf").write_bytes(_make_scanned_pdf_bytes(1))
    (cfg.theory_dir / "book_b.pdf").write_bytes(_make_scanned_pdf_bytes(1))
    (cfg.theory_dir / "book_c.pdf").write_bytes(_make_scanned_pdf_bytes(1))

    entered = threading.Event()
    gate = threading.Event()

    def _gated_ocr(imgs: list[Path]) -> list[str]:
        entered.set()
        gate.wait(5)
        return ["用于验证批量本地离线 OCR 串行排队的有效正文段落内容。"] * len(imgs)

    engine = DualKnowledgeEngine(
        cfg,
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    app = create_app(engine=engine, local_ocr_override=_gated_ocr)
    try:
        with TestClient(app) as client:
            r1 = client.post("/api/ocr/batch", json={"kb": "theory", "paths": ["book_a.pdf"]})
            assert r1.status_code == 200 and r1.json()["queued"] is False
            assert entered.wait(3)
            tid1 = r1.json()["task_id"]

            # Identical scope rejected with 409
            duplicate = client.post("/api/ocr/batch", json={"kb": "theory", "paths": ["book_a.pdf"]})
            assert duplicate.status_code == 409
            assert "通知中心" in duplicate.json()["user_message"] and "重复" in duplicate.json()["error"]
            assert "安装" not in duplicate.json()["error"]

            # Distinct scopes queue cleanly
            r2 = client.post("/api/ocr/batch", json={"kb": "theory", "paths": ["book_b.pdf"]})
            assert r2.status_code == 200 and r2.json()["queued"] is True
            tid2 = r2.json()["task_id"]
            queued = client.post("/api/ocr/batch", json={"kb": "theory", "paths": ["book_b.pdf"]})
            assert queued.status_code == 409 and "排队" in queued.json()["user_message"]

            r3 = client.post("/api/ocr/batch", json={"kb": "theory", "paths": ["book_c.pdf"]})
            assert r3.status_code == 200 and r3.json()["queued"] is True
            tid3 = r3.json()["task_id"]

            # Cancel tid3 from queue before running
            assert client.post(f"/api/ocr/batch/{tid3}/cancel").json()["stopping"] is True

            gate.set()
            settled: dict[str, dict] = {}
            for _ in range(150):
                rec = client.get("/api/tasks").json()["recent"]
                for tid in (tid1, tid2, tid3):
                    hit = next((t for t in rec if t["task_id"] == tid), None)
                    if hit:
                        settled[tid] = hit
                if len(settled) == 3:
                    break
                time.sleep(0.05)

            assert len(settled) == 3
            assert settled[tid1]["meta"]["succeeded"] == 1
            assert settled[tid2]["meta"]["succeeded"] == 1
            assert settled[tid3]["meta"].get("cancelled_from_queue") is True
            assert (cfg.theory_dir / "book_a.ocr.md").is_file()
            assert (cfg.theory_dir / "book_b.ocr.md").is_file()
            assert not (cfg.theory_dir / "book_c.ocr.md").exists()
    finally:
        gate.set()
        engine.close()


def test_ocr_rechecks_version_in_file_list(tmp_path):
    from tests.test_review_pipeline import make_engine
    engine = make_engine(_write_test_config(tmp_path))
    pdf = engine.config.theory_dir / "原件.pdf"
    pdf.write_bytes(_make_scanned_pdf_bytes(1))
    calls = []
    try:
        with TestClient(create_app(engine=engine, local_ocr_override=calls.append)) as client:
            listed = client.get("/api/files", params={"kb": "theory"}).json()["files"][0]
            pdf.write_bytes(_make_scanned_pdf_bytes(2))
            data = dict(kb="theory", paths=[pdf.name], revisions={pdf.name: listed["summary_revision"]})
            blocked = client.post("/api/ocr/batch", json=data)
            assert blocked.status_code == 409 and "重新选择" in blocked.json()["user_message"]
            assert not calls and not pdf.with_suffix(".ocr.md").exists()
    finally:
        engine.close()


@pytest.mark.parametrize("change", ["queued", "during", "move", "old_output", "new_output", "low_quality"])
def test_batch_ocr_only_writes_the_selected_revision(tmp_path, change):
    import threading
    import time
    from tests.test_review_pipeline import make_engine
    engine = make_engine(_write_test_config(tmp_path))
    root = engine.config.theory_dir
    pdf, first = root / "第二份.pdf", root / "第一份.pdf"
    for path in (pdf, first):
        path.write_bytes(_make_scanned_pdf_bytes(1))
    side = pdf.with_suffix(".ocr.md")
    if change in ("old_output", "low_quality"):
        side.write_text("已有识别稿应当保留。", encoding="utf8")
    expected = side.read_bytes() if side.exists() else None
    gate, entered = threading.Event(), threading.Event()
    calls = []

    def ocr(images):
        calls.append(len(images))
        entered.set()
        gate.wait(10)
        return ["甲" if change == "low_quality" else "供演练使用的真实排队与识别流程。" * 8] * len(images)

    def start(target):
        response = client.post("/api/ocr/batch", json=dict(kb="theory", paths=[target.name], overwrite=True))
        assert response.is_success, response.text
        return response.json()

    try:
        with TestClient(create_app(engine=engine, local_ocr_override=ocr)) as client:
            job = start(first if change == "queued" else pdf)
            assert entered.wait(6)
            if change == "queued":
                job = start(pdf)
                assert job["queued"]
            if change in ("queued", "during", "move", "old_output"):
                pdf.rename(tmp_path / "移走.pdf")
                if change != "move":
                    pdf.write_bytes(_make_scanned_pdf_bytes(2))
            if change == "new_output":
                side.write_text("识别期间由研究者补充的稿件。", encoding="utf8")
                expected = side.read_bytes()
            gate.set()
            for _ in range(300):
                report = next((t for t in client.get("/api/tasks").json()["recent"]
                               if t["task_id"] == job["task_id"]), None)
                if report:
                    break
                time.sleep(.04)
            assert report and report["meta"]["failed"] == 1 and not report["meta"]["succeeded"]
            if change != "low_quality":
                assert "重新选择" in report["meta"]["failures"][0]["reason"]
            assert len(calls) == 1
            assert (side.read_bytes() if side.exists() else None) == expected
            assert not list(root.glob(".recognition-*"))
    finally:
        gate.set()
        engine.close()


def test_long_text_preview_on_demand_full_load_beyond_120k_chars(tmp_path: Path) -> None:
    """GET /api/file/preview truncates >120k chars by default and returns full text + tail outline with ?full=1."""
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    long_doc = cfg.theory_dir / "long_field_chronicle.md"
    head = "# 第一章 导论\n\n" + ("开弦弓村田野笔记段落内容。" * 10500)
    tail = "\n\n# 第二章 尾声结论\n\n这是超过十二万字之后的尾部核心结论标记_TAIL_OK。"
    long_doc.write_text(head + tail, encoding="utf-8")
    assert len(head + tail) > 130_000

    engine = DualKnowledgeEngine(
        cfg,
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    try:
        with TestClient(create_app(engine=engine)) as client:
            part = client.get(
                "/api/file/preview",
                params={"kb": "theory", "project": "", "rel_path": "long_field_chronicle.md"},
            ).json()
            assert part["preview_truncated"] is True
            assert part["preview_full"] is False
            assert part["preview_total_chars"] > 130_000
            assert "TAIL_OK" not in part["preview_text"]

            full = client.get(
                "/api/file/preview",
                params={"kb": "theory", "project": "", "rel_path": "long_field_chronicle.md", "full": "1"},
            ).json()
            assert full["preview_truncated"] is False
            assert full["preview_full"] is True
            assert "TAIL_OK" in full["preview_text"]
            assert any("尾声结论" in item["title"] for item in full["preview_outline"])
    finally:
        engine.close()


def test_reading_position_persistence_move_and_legacy_migration(tmp_path: Path) -> None:
    """reading_position persists in doc_annotations, survives file move, rejects invalid input, and migrates legacy DBs."""
    import sqlite3
    from paper_rag.studio_db import StudioStore

    # 1. Legacy DB without reading_position_json migrates cleanly
    legacy_db = tmp_path / "legacy_pos.db"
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
    conn.commit()
    conn.close()
    migrated = StudioStore(legacy_db)
    try:
        cols = {str(r["name"]) for r in migrated._conn.execute("PRAGMA table_info(doc_annotations)").fetchall()}
        assert "reading_position_json" in cols
        assert migrated.get_annotation("theory", "missing.pdf", "")["reading_position"] is None
    finally:
        migrated.close()

    # 2. Full API roundtrip + field preservation + move migration + clear + validation
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    (cfg.theory_dir / "01_核心理论").mkdir(parents=True, exist_ok=True)
    (cfg.theory_dir / "02_议题综述").mkdir(parents=True, exist_ok=True)
    (cfg.theory_dir / "01_核心理论" / "long_paper.pdf").write_bytes(_make_scanned_pdf_bytes(25))

    engine = DualKnowledgeEngine(
        cfg,
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    try:
        with TestClient(create_app(engine=engine)) as client:
            from paper_rag.backup import workspace
            payload = {"kb": "theory", "relative_path": "01_核心理论/long_paper.pdf",
                       "reading_position": {"page": 4}}
            assert client.put("/api/annotations", json=payload).status_code == 409
            assert client.put("/api/annotations", json=payload,
                              headers={"X-PaperRAG-Library": "stale"}).status_code == 409
            assert engine.studio_store.get_annotation("theory", payload["relative_path"])["reading_position"] is None
            client.headers["X-PaperRAG-Library"] = workspace(cfg)
            r1 = client.put(
                "/api/annotations",
                json={
                    "kb": "theory",
                    "project": "",
                    "relative_path": "01_核心理论/long_paper.pdf",
                    "note": "保留原有备注",
                    "reading_note": "保留阅读笔记",
                    "reading_position": {
                        "page": 17,
                        "scroll": 0,
                        "tab": "preview",
                        "full": False,
                        "updated_at": 1798212000000,
                    },
                },
            )
            assert r1.status_code == 200, r1.text
            assert r1.json()["annotation"]["reading_position"]["page"] == 17

            # Updating note alone keeps reading_position intact
            r2 = client.put(
                "/api/annotations",
                json={
                    "kb": "theory",
                    "project": "",
                    "relative_path": "01_核心理论/long_paper.pdf",
                    "note": "更新备注",
                },
            )
            assert r2.status_code == 200
            assert r2.json()["annotation"]["reading_position"]["page"] == 17

            # Updating reading_position alone keeps note & reading_note intact
            r3 = client.put(
                "/api/annotations",
                json={
                    "kb": "theory",
                    "project": "",
                    "relative_path": "01_核心理论/long_paper.pdf",
                    "reading_position": {
                        "page": 22,
                        "scroll": 0,
                        "tab": "preview",
                        "full": False,
                        "updated_at": 1798212099000,
                    },
                },
            )
            assert r3.status_code == 200
            prev = client.get(
                "/api/file/preview",
                params={"kb": "theory", "project": "", "rel_path": "01_核心理论/long_paper.pdf"},
            ).json()
            assert prev["annotation"]["note"] == "更新备注"
            assert prev["annotation"]["reading_note"] == "保留阅读笔记"
            assert prev["annotation"]["reading_position"]["page"] == 22

            # Moving file across sub-KBs preserves reading_position
            r_mv = client.post(
                "/api/file/move",
                json={
                    "kb": "theory",
                    "project": "",
                    "rel_path": "01_核心理论/long_paper.pdf",
                    "target_sub_kb": "02_议题综述",
                },
            )
            assert r_mv.status_code == 200, r_mv.text
            prev_moved = client.get(
                "/api/file/preview",
                params={"kb": "theory", "project": "", "rel_path": "02_议题综述/long_paper.pdf"},
            ).json()
            assert prev_moved["annotation"]["reading_position"]["page"] == 22

            # OCR-only reading does not require a previous PDF page.
            anchor = dict(page=0, scroll=0.63, tab="ocr", full=True, offset=152880, inset=31, updated_at=1234)
            fields = dict(kb="theory", relative_path="02_议题综述/long_paper.pdf")
            ok = client.put("/api/annotations", json=dict(fields, reading_position=anchor))
            assert ok.json()["annotation"]["reading_position"] == anchor
            for invalid in ({"offset": -1}, {"offset": False}, {"inset": 99999}, {"offset": 4000001}):
                invalid_pos = dict(anchor, **invalid)
                assert client.put("/api/annotations", json=dict(fields, reading_position=invalid_pos)).status_code == 400
            assert engine.studio_store.get_annotation("theory", fields["relative_path"])["reading_position"] == anchor

            # Clearing reading_position via empty object
            r_clr = client.put(
                "/api/annotations",
                json={
                    "kb": "theory",
                    "project": "",
                    "relative_path": "02_议题综述/long_paper.pdf",
                    "reading_position": {},
                },
            )
            assert r_clr.status_code == 200
            assert r_clr.json()["annotation"]["reading_position"] is None

            # Reject malformed reading_position payloads
            r_bad1 = client.put(
                "/api/annotations",
                json={
                    "kb": "theory",
                    "project": "",
                    "relative_path": "02_议题综述/long_paper.pdf",
                    "reading_position": "page-17",
                },
            )
            assert r_bad1.status_code == 400
            r_bad2 = client.put(
                "/api/annotations",
                json={
                    "kb": "theory",
                    "project": "",
                    "relative_path": "02_议题综述/long_paper.pdf",
                    "reading_position": {"page": True},
                },
            )
            assert r_bad2.status_code == 400
    finally:
        engine.close()
