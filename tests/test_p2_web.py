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
            from tests.clipper_support import paired_headers

            ext_headers = paired_headers(client)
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
