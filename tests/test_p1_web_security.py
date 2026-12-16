"""Regression tests for P1-10 ~ P1-17: Web API, security guards, concurrency, TaskTracker, and config."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import anyio
import pymupdf
import pytest
from starlette.testclient import TestClient

from paper_rag import web_server
from paper_rag.clipper import _scan_dest_hashes, import_clipped_item
from paper_rag.config import (
    add_mounted_primary_project,
    load_config,
    set_llm_config,
    validate_project_name,
)
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.task_tracker import TaskTracker
from paper_rag.web_server import create_app
from tests.clipper_support import EXT_ORIGIN, paired_headers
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


def test_p1_10_middleware_host_ipv6_reveal_and_token(tmp_path: Path, monkeypatch) -> None:
    """P1-10: strict Host format, IPv6 Origin, strict same-origin reveal-extension, optional clipper token."""
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    mock_ext = tmp_path / "mock_ext"
    mock_ext.mkdir()
    (mock_ext / "manifest.json").write_text('{"manifest_version": 3}', encoding="utf-8")
    revealed: list[Path] = []

    engine = DualKnowledgeEngine(
        cfg,
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    app = create_app(
        engine=engine,
        extension_dir_override=mock_ext,
        reveal_handler_override=revealed.append,
    )
    try:
        with TestClient(app) as client:
            # 1. Malformed Host headers must be rejected with 403
            for bad_host in (
                "127.0.0.1:notaport",
                "127.0.0.1:0",
                "127.0.0.1:65536",
                "127.0.0.1:",
                "[::1]junk",
                "[::1]:notaport",
                "evil.example:8765",
                "",
            ):
                resp = client.get("/api/health", headers={"Host": bad_host})
                assert resp.status_code == 403, f"Expected 403 for Host={bad_host!r}, got {resp.status_code}"

            # Valid loopback hosts pass
            for good_host in ("127.0.0.1", "127.0.0.1:8765", "localhost:8765", "[::1]", "[::1]:8765"):
                resp = client.get("/api/health", headers={"Host": good_host})
                assert resp.status_code == 200, f"Expected 200 for Host={good_host!r}, got {resp.status_code}"

            # 2. IPv6 same-origin works, but targets still require authorization.
            ipv6_rev = client.post(
                "/api/clipper/reveal-extension",
                headers={"Host": "[::1]:8765", "Origin": "http://[::1]:8765"},
            )
            assert ipv6_rev.status_code == 200, ipv6_rev.text
            assert revealed == [mock_ext.resolve()]

            ipv6_targets = client.get(
                "/api/clipper/targets",
                headers={"Host": "[::1]:8765", "Origin": "http://[::1]:8765"},
            )
            assert ipv6_targets.status_code == 403
            assert ipv6_targets.headers.get("access-control-allow-origin") == "http://[::1]:8765"

            # 3. /api/clipper/reveal-extension rejects browser-extension origins (strict same-origin)
            ext_origin = EXT_ORIGIN
            ext_rev = client.post(
                "/api/clipper/reveal-extension",
                headers={"Host": "127.0.0.1:8765", "Origin": ext_origin},
            )
            assert ext_rev.status_code == 403
            assert len(revealed) == 1

            # 4. Preflight on /api/clipper/import exposes X-PaperRAG-Token & X-PaperRAG-Clipper
            preflight = client.options(
                "/api/clipper/import",
                headers={"Host": "127.0.0.1:8765", "Origin": ext_origin},
            )
            assert preflight.status_code == 204
            allow_hdrs = preflight.headers.get("access-control-allow-headers", "")
            assert "X-PaperRAG-Token" in allow_hdrs
            assert "X-PaperRAG-Clipper" in allow_hdrs

            # 5. Optional PAPER_RAG_CLIPPER_TOKEN enforcement
            monkeypatch.setenv("PAPER_RAG_CLIPPER_TOKEN", "secret-clipper-token-999")
            # Preflight still succeeds without token
            pf_tok = client.options(
                "/api/clipper/import",
                headers={"Host": "127.0.0.1:8765", "Origin": ext_origin},
            )
            assert pf_tok.status_code == 204

            # Missing or wrong token rejected with 403
            assert (
                client.get(
                    "/api/clipper/targets",
                    headers={"Host": "127.0.0.1:8765", "Origin": ext_origin},
                ).status_code
                == 403
            )
            assert (
                client.get(
                    "/api/clipper/targets",
                    headers={
                        "Host": "127.0.0.1:8765",
                        "Origin": ext_origin,
                        "X-PaperRAG-Token": "wrong-token",
                    },
                ).status_code
                == 403
            )
            # Valid token succeeds
            ok_tok = client.get(
                "/api/clipper/targets",
                headers={
                    "Host": "127.0.0.1:8765",
                    "Origin": ext_origin,
                    "X-PaperRAG-Token": "secret-clipper-token-999",
                    "X-PaperRAG-Clipper": "1",
                },
            )
            assert ok_tok.status_code == 200
            assert ok_tok.headers.get("access-control-allow-origin") == ext_origin
    finally:
        engine.close()


def test_p1_11_file_raw_blocks_hidden_unsupported_and_sets_nosniff(tmp_path: Path) -> None:
    """P1-11: /api/file/raw blocks dot-prefixed segments & unsupported extensions and sets nosniff."""
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    (cfg.theory_dir / ".env").write_text("SECRET_KEY=12345", encoding="utf-8")
    (cfg.theory_dir / ".hidden").mkdir()
    (cfg.theory_dir / ".hidden" / "inside.pdf").write_bytes(_make_pdf_bytes("hidden pdf"))
    sub = cfg.theory_dir / "01_核心理论"
    sub.mkdir()
    (sub / ".DS_Store").write_bytes(b"junk")
    (sub / "script.py").write_text("print('hi')", encoding="utf-8")
    (sub / "paper.pdf").write_bytes(_make_pdf_bytes("public theory paper"))

    engine = DualKnowledgeEngine(
        cfg,
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    try:
        with TestClient(create_app(engine=engine)) as client:
            for blocked in (
                ".env",
                ".hidden/inside.pdf",
                "01_核心理论/.DS_Store",
                "01_核心理论/../.env",
                "01_核心理论/script.py",
            ):
                r = client.get(
                    "/api/file/raw",
                    params={"kb": "theory", "project": "", "rel_path": blocked},
                )
                assert r.status_code in (403, 404), f"Expected 403/404 for {blocked}, got {r.status_code}"

            missing = client.get(
                "/api/file/raw",
                params={"kb": "theory", "project": "", "rel_path": "01_核心理论/no_such.pdf"},
            )
            assert missing.status_code == 404

            ok = client.get(
                "/api/file/raw",
                params={"kb": "theory", "project": "", "rel_path": "01_核心理论/paper.pdf"},
            )
            assert ok.status_code == 200
            assert ok.headers.get("x-content-type-options") == "nosniff"
    finally:
        engine.close()


def test_p1_12_subkb_rename_depth_nested_studio_db_and_case_only(tmp_path: Path) -> None:
    """P1-12: sub-KB rename updates nested studio_db rows, blocks depth > 2, supports case-only rename, and calls store rename."""
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    # Create 01_A with nested 01_A/child, plus sibling 01XA/child to ensure exact prefix matching
    (cfg.theory_dir / "01_A" / "child").mkdir(parents=True)
    (cfg.theory_dir / "01_A" / "child" / "doc_a.md").write_text("制度变迁与基层裁量权分析。", encoding="utf-8")
    (cfg.theory_dir / "01XA" / "child").mkdir(parents=True)
    (cfg.theory_dir / "01XA" / "child" / "doc_x.md").write_text("兄弟子库独立文献内容。", encoding="utf-8")
    (cfg.theory_dir / "parent").mkdir()
    (cfg.theory_dir / "02_alpha").mkdir()
    (cfg.theory_dir / "02_alpha" / "note.md").write_text("大小写改名测试文档。", encoding="utf-8")

    engine = DualKnowledgeEngine(
        cfg,
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    try:
        engine.sync_theory()
        # Populate studio_db settings, gaps, annotations for both 01_A and 01_A/child + sibling 01XA/child
        engine.studio_store.upsert_sub_kb_setting(kb="theory", sub_kb="01_A", description="一级描述")
        engine.studio_store.upsert_sub_kb_setting(kb="theory", sub_kb="01_A/child", description="二级描述")
        engine.studio_store.upsert_sub_kb_setting(kb="theory", sub_kb="01XA/child", description="兄弟描述")
        engine.studio_store.add_gap(kb="theory", sub_kb="01_A", title="一级缺口")
        engine.studio_store.add_gap(kb="theory", sub_kb="01_A/child", title="二级缺口")
        engine.studio_store.add_gap(kb="theory", sub_kb="01XA/child", title="兄弟缺口")
        engine.studio_store.upsert_annotation(kb="theory", relative_path="01_A/child/doc_a.md", note="保留批注")
        engine.studio_store.upsert_annotation(kb="theory", relative_path="01XA/child/doc_x.md", note="兄弟批注")

        with TestClient(create_app(engine=engine)) as client:
            # 1. Depth > 2 must be rejected (01_A has child -> moving to parent/01_B would create depth 3)
            depth_err = client.post(
                "/api/subkb/rename",
                json={"kb": "theory", "old_sub_kb": "01_A", "new_sub_kb": "parent/01_B"},
            )
            assert depth_err.status_code == 400
            assert not (cfg.theory_dir / "parent" / "01_B").exists()

            # Self-nesting rejected
            self_err = client.post(
                "/api/subkb/rename",
                json={"kb": "theory", "old_sub_kb": "01_A", "new_sub_kb": "01_A/sub"},
            )
            assert self_err.status_code == 400

            # 2. Valid rename 01_A -> 01_B migrates both level-1 and level-2 settings/gaps/annotations cleanly
            ok_rn = client.post(
                "/api/subkb/rename",
                json={"kb": "theory", "old_sub_kb": "01_A", "new_sub_kb": "01_B"},
            )
            assert ok_rn.status_code == 200, ok_rn.text
            assert (cfg.theory_dir / "01_B" / "child" / "doc_a.md").is_file()
            assert engine.studio_store.get_sub_kb_setting("theory", "01_B")["description"] == "一级描述"
            assert engine.studio_store.get_sub_kb_setting("theory", "01_B/child")["description"] == "二级描述"
            assert engine.studio_store.get_sub_kb_setting("theory", "01XA/child")["description"] == "兄弟描述"

            gaps_b = engine.studio_store.list_gaps(kb="theory", sub_kb="01_B")
            gaps_b_child = engine.studio_store.list_gaps(kb="theory", sub_kb="01_B/child")
            gaps_x_child = engine.studio_store.list_gaps(kb="theory", sub_kb="01XA/child")
            assert len(gaps_b) == 1 and gaps_b[0]["title"] == "一级缺口"
            assert len(gaps_b_child) == 1 and gaps_b_child[0]["title"] == "二级缺口"
            assert len(gaps_x_child) == 1 and gaps_x_child[0]["title"] == "兄弟缺口"

            assert engine.studio_store.get_annotation("theory", "01_B/child/doc_a.md")["note"] == "保留批注"
            assert engine.studio_store.get_annotation("theory", "01XA/child/doc_x.md")["note"] == "兄弟批注"

            # Store index is updated immediately without re-sync, and search hits new path
            assert ok_rn.json()["updated_documents"] == 1
            indexed = engine.theory_store.get_indexed_documents()
            assert any(
                d["sub_kb"] == "01_B/child" and d["relative_path"] == "01_B/child/doc_a.md"
                for d in indexed.values()
            )
            hits_after = client.post(
                "/api/search",
                json={"kb": "theory", "query": "制度变迁 基层裁量权", "rerank": False},
            ).json()
            assert any(h["relative_path"] == "01_B/child/doc_a.md" for h in hits_after["hits"])

            # 3. Case-only rename on APFS / case-insensitive FS must succeed (no false 409)
            case_rn = client.post(
                "/api/subkb/rename",
                json={"kb": "theory", "old_sub_kb": "02_alpha", "new_sub_kb": "02_Alpha"},
            )
            assert case_rn.status_code == 200, case_rn.text
            actual_names = {p.name for p in cfg.theory_dir.iterdir()}
            assert "02_Alpha" in actual_names

            # Subsequent sync sees all renamed files already indexed (0 added, 0 deleted)
            resync = client.post("/api/sync", json={"kb": "theory"}).json()
            rep = resync["report"]["theory"]
            assert rep["added_count"] == 0 and rep["deleted_count"] == 0
    finally:
        engine.close()


def test_p1_13_project_guards_underscore_mount_collision_and_case_rename(tmp_path: Path) -> None:
    """P1-13: disallow '_' prefix projects, block mount shadowing internal project (409), support case-only rename."""
    with pytest.raises(ValueError):
        validate_project_name("_ghost")

    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    ext_dir = tmp_path / "ext_shadow_dir"
    ext_dir.mkdir()

    engine = DualKnowledgeEngine(
        cfg,
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    try:
        with TestClient(create_app(engine=engine)) as client:
            # 1. Underscore-prefixed project names rejected with 400
            r_ghost = client.post("/api/project/create", json={"project": "_ghost"})
            assert r_ghost.status_code == 400
            r_mount_ghost = client.post(
                "/api/project/mount",
                json={"project": "_ghost", "directory": str(ext_dir)},
            )
            assert r_mount_ghost.status_code == 400

            # 2. Create internal project 'demo' and add a doc
            assert client.post("/api/project/create", json={"project": "demo", "apply_template": False}).status_code == 200
            (cfg.primary_dir / "demo" / "interview.md").write_text("受访者原话内容。", encoding="utf-8")
            assert client.post("/api/sync", json={"kb": "primary", "project": "demo"}).status_code == 200

            # Mounting external folder with same name 'demo' must return 409 (no silent shadowing)
            shadow = client.post(
                "/api/project/mount",
                json={"project": "demo", "directory": str(ext_dir)},
            )
            assert shadow.status_code == 409

            # 3. Case-only rename demo -> Demo must succeed with 200 (no false 409)
            case_rn = client.post(
                "/api/project/rename",
                json={"old_project": "demo", "new_project": "Demo"},
            )
            assert case_rn.status_code == 200, case_rn.text
            assert case_rn.json()["updated_documents"] == 1
            actual_dirs = {p.name for p in cfg.primary_dir.iterdir()}
            assert "Demo" in actual_dirs
            assert (cfg.primary_dir / "Demo" / "interview.md").is_file()
            hits = client.post(
                "/api/search",
                json={"kb": "primary", "project": "Demo", "query": "受访者原话", "rerank": False},
            ).json()
            assert hits["count"] == 1
    finally:
        engine.close()


def test_p1_14_config_concurrent_mounts_atomic_no_lost_updates(tmp_path: Path) -> None:
    """P1-14: concurrent config.toml writes preserve all updates atomically with zero corruption."""
    cfg_path = _write_test_config(tmp_path)
    targets = []
    for i in range(8):
        d = tmp_path / f"mount_dir_{i}"
        d.mkdir()
        targets.append((f"proj_{i}", d))

    errors: list[Exception] = []

    def _mount_one(pair: tuple[str, Path]) -> None:
        name, d = pair
        try:
            add_mounted_primary_project(cfg_path, name, d)
        except Exception as exc:
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(_mount_one, targets))

    assert not errors
    reloaded = load_config(cfg_path)
    assert len(reloaded.mounted_primary_projects) == 8
    for name, d in targets:
        assert reloaded.mounted_primary_projects[name] == d.resolve()

    # No stray temporary files left behind
    leftovers = [p for p in cfg_path.parent.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_p1_15_clipper_sanitize_subkb_dedup_race_broken_symlink_and_trash_fallback(
    tmp_path: Path,
) -> None:
    """P1-15: clipper rejects invalid sub_kb, serializes concurrent dedup, ignores broken symlinks, survives trash failure."""
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    dest = cfg.theory_dir / "01_核心理论"
    dest.mkdir(parents=True)

    # Create a broken symlink and an outside-root symlink in dest_dir
    broken_link = dest / "broken.pdf"
    outside_file = tmp_path / "outside.pdf"
    outside_file.write_bytes(_make_pdf_bytes("outside"))
    outside_link = dest / "outside_link.pdf"
    try:
        broken_link.symlink_to(tmp_path / "does_not_exist.pdf")
        outside_link.symlink_to(outside_file)
    except OSError:
        pass

    # _scan_dest_hashes must ignore broken & outside symlinks cleanly
    hashes = _scan_dest_hashes(dest, cfg.theory_dir.resolve())
    assert isinstance(hashes, dict)

    engine = DualKnowledgeEngine(
        cfg,
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    mock_downloads = tmp_path / "Downloads"
    mock_downloads.mkdir()
    try:
        with TestClient(create_app(engine=engine, downloads_dir_override=mock_downloads)) as client:
            client.headers.update(paired_headers(client))
            # 1. Invalid sub_kb rejected with 400 (must not create directories)
            for bad_sub in (".hidden/a/b/c", ".hidden", "a/b/c", "../evil"):
                resp = client.post(
                    "/api/clipper/import",
                    json={
                        "kb": "theory",
                        "sub_kb": bad_sub,
                        "auto_sync": False,
                        "metadata": {"title": "非法子库测试"},
                    },
                )
                assert resp.status_code == 400, f"Expected 400 for sub_kb={bad_sub!r}, got {resp.status_code}"
            assert not (cfg.theory_dir / ".hidden").exists()

        # 2. Concurrent identical PDF imports produce exactly 1 file (1 new + N-1 duplicate)
        pdf_bytes = _make_pdf_bytes("Concurrent clipper dedup test content.")

        def _clip_once(_i: int) -> dict:
            return import_clipped_item(
                root=cfg.theory_dir,
                dest_dir=dest,
                kb="theory",
                project="",
                studio_store=engine.studio_store,
                title="并发去重测试论文",
                authors=["张三"],
                year="2026",
                pdf_bytes=pdf_bytes,
            )

        with ThreadPoolExecutor(max_workers=6) as ex:
            results = list(ex.map(_clip_once, range(6)))

        created_count = sum(1 for r in results if not r["duplicate"])
        dup_count = sum(1 for r in results if r["duplicate"])
        assert created_count == 1
        assert dup_count == 5
        real_pdfs = [p for p in dest.iterdir() if p.is_file() and not p.is_symlink() and p.suffix == ".pdf"]
        assert len(real_pdfs) == 1

        # 3. Failing trash_fn degrades to warning without aborting import
        dl_pdf = mock_downloads / "handover_test.pdf"
        dl_pdf.write_bytes(_make_pdf_bytes("Handover PDF surviving trash error."))

        def _failing_trash(_p: Path) -> Path:
            raise PermissionError("模拟废纸篓无权限")

        res_trash_fail = import_clipped_item(
            root=cfg.theory_dir,
            dest_dir=dest,
            kb="theory",
            project="",
            studio_store=engine.studio_store,
            title="废纸篓降级测试",
            authors=["李四"],
            year="2026",
            downloaded_pdf_path=dl_pdf,
            trash_downloaded_source=True,
            trash_fn=_failing_trash,
        )
        assert res_trash_fail["ok"] is True
        assert res_trash_fail["duplicate"] is False
        assert "trash_warning" in res_trash_fail
        assert (cfg.theory_dir / res_trash_fail["relative_path"]).is_file()
    finally:
        engine.close()


def test_p1_16_task_tracker_dedup_id_and_cancellation_cleanup(tmp_path: Path) -> None:
    """P1-16: duplicate active task_ids get unique suffix; CancelledError cleans up _active via finally."""
    # 1. Duplicate task_id collision handling
    tracker = TaskTracker()
    t1 = tracker.start_task("sync", "任务1", steps=[("sync", "同步")], task_id="dup-task-1")
    t2 = tracker.start_task("sync", "任务2", steps=[("sync", "同步")], task_id="dup-task-1")
    assert t1.task_id == "dup-task-1"
    assert t2.task_id != t1.task_id
    assert t2.task_id.startswith("dup-task-1_")
    snap = tracker.snapshot()
    assert {t["task_id"] for t in snap["active"]} == {t1.task_id, t2.task_id}
    tracker.finish_task(t1.task_id)
    tracker.finish_task(t2.task_id)
    assert tracker.snapshot()["active"] == []

    # 2. CancelledError in long-running route cleans up TaskTracker._active (no zombie)
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()
    (cfg.theory_dir / "note.md").write_text("取消清理测试文档。", encoding="utf-8")

    engine = DualKnowledgeEngine(
        cfg,
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )

    def _raise_cancelled(*_a, **_kw):
        raise asyncio.CancelledError("simulated client disconnect")

    engine.sync_theory = _raise_cancelled  # type: ignore[method-assign]
    app = create_app(engine=engine)
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            try:
                client.post(
                    "/api/sync",
                    headers={"X-Task-Id": "cancel-sync-1"},
                    json={"kb": "theory"},
                )
            except BaseException:
                pass
            tasks_data = client.get("/api/tasks").json()
            assert tasks_data["active"] == [], f"Zombie task remained active: {tasks_data['active']}"
            assert any(
                t["task_id"] == "cancel-sync-1" and t["status"] == "error"
                for t in tasks_data["recent"]
            )
    finally:
        engine.close()


def test_p1_17_bad_json_param_types_and_llm_base_url_key_guard(tmp_path: Path) -> None:
    """P1-17: bad JSON / illegal sub_kb / non-int params return 400 (never 500); LLM base_url change protects old key."""
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    cfg.ensure_directories()

    engine = DualKnowledgeEngine(
        cfg,
        embedder=DeterministicTestEmbedder(),
        reranker=DeterministicTestReranker(),
    )
    try:
        with TestClient(create_app(engine=engine), raise_server_exceptions=False) as client:
            # 1. Malformed JSON returns 400 (never 500) across write routes
            bad_json_routes = [
                ("POST", "/api/file/reveal"),
                ("POST", "/api/file/move"),
                ("POST", "/api/file/trash"),
                ("PUT", "/api/annotations"),
                ("POST", "/api/subkb/create"),
                ("PUT", "/api/subkb/settings"),
                ("POST", "/api/subkb/rename"),
                ("POST", "/api/subkb/delete"),
                ("POST", "/api/project/create"),
                ("POST", "/api/project/mount"),
                ("POST", "/api/project/rename"),
                ("POST", "/api/project/delete"),
                ("POST", "/api/gaps"),
                ("POST", "/api/sync"),
                ("POST", "/api/search"),
                ("PUT", "/api/settings/reranker"),
                ("PUT", "/api/settings/llm"),
                ("POST", "/api/settings/llm/test"),
                ("POST", "/api/ai/summarize-doc"),
                ("POST", "/api/ai/analyze-gaps"),
                ("POST", "/api/file/oxr-parse"),
                ("POST", "/api/file/local-ocr"),
                ("POST", "/api/pdf/inspect-toc"),
                ("POST", "/api/ris/preview"),
                ("POST", "/api/clipper/import"),
            ]
            ext_headers = paired_headers(client)
            for method, path in bad_json_routes:
                headers = {"Content-Type": "application/json"}
                if path == "/api/clipper/import":
                    headers.update(ext_headers)
                r1 = client.request(
                    method, path, content="{bad json", headers=headers
                )
                assert r1.status_code == 400, f"{method} {path} returned {r1.status_code} on bad JSON"
                r2 = client.request(
                    method, path, content="[1, 2, 3]", headers=headers
                )
                assert r2.status_code == 400, f"{method} {path} returned {r2.status_code} on JSON array"

            # 2. Illegal sub_kb ('../evil') returns 400 (never 500)
            for path, payload in (
                ("/api/subkb/rename", {"kb": "theory", "old_sub_kb": "../evil", "new_sub_kb": "ok"}),
                ("/api/subkb/delete", {"kb": "theory", "sub_kb": "../evil"}),
            ):
                r = client.post(path, json=payload)
                assert r.status_code == 400, f"{path} returned {r.status_code}"
            assert (
                client.put(
                    "/api/subkb/settings",
                    json={"kb": "theory", "sub_kb": "../evil", "description": "x"},
                ).status_code
                == 400
            )

            # 3. Non-integer timeout_seconds / batch_pages / dpi return 400 (never 500)
            r_llm_bad_t = client.put(
                "/api/settings/llm",
                json={
                    "provider": "deepseek",
                    "base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-chat",
                    "timeout_seconds": "abc",
                },
            )
            assert r_llm_bad_t.status_code == 400
            r_test_bad_t = client.post(
                "/api/settings/llm/test",
                json={"timeout_seconds": "not-an-int"},
            )
            assert r_test_bad_t.status_code == 400
            assert (
                client.post(
                    "/api/file/oxr-parse",
                    json={"kb": "theory", "rel_path": "a.pdf", "batch_pages": "abc"},
                ).status_code
                == 400
            )
            assert (
                client.post(
                    "/api/file/local-ocr",
                    json={"kb": "theory", "rel_path": "a.pdf", "dpi": "abc"},
                ).status_code
                == 400
            )

            # 4. PUT /api/settings/llm & set_llm_config refuse silent key retention when base_url changes
            ok1 = client.put(
                "/api/settings/llm",
                json={
                    "provider": "deepseek",
                    "base_url": "https://api.deepseek.com/v1",
                    "api_key": "sk-origin-secret-1111",
                    "model": "deepseek-chat",
                },
            )
            assert ok1.status_code == 200

            # Switching base_url without api_key or clear_api_key must fail with 400
            blocked = client.put(
                "/api/settings/llm",
                json={
                    "provider": "openai_compatible",
                    "base_url": "https://other-host.example.com/v1",
                    "model": "gpt-4o-mini",
                },
            )
            assert blocked.status_code == 400
            assert "API Key" in blocked.json()["error"]
            # Original config remains intact
            assert load_config(cfg_path).llm.base_url == "https://api.deepseek.com/v1"
            assert load_config(cfg_path).llm.api_key == "sk-origin-secret-1111"

            # Direct set_llm_config also enforces the same rule
            with pytest.raises(ValueError, match="API Key"):
                set_llm_config(
                    cfg_path,
                    provider="openai_compatible",
                    base_url="https://other-host.example.com/v1",
                    api_key=None,
                    model="gpt-4o-mini",
                )

            # Switching base_url with clear_api_key=True clears key and succeeds
            cleared = client.put(
                "/api/settings/llm",
                json={
                    "provider": "openai_compatible",
                    "base_url": "https://other-host.example.com/v1",
                    "clear_api_key": True,
                    "model": "gpt-4o-mini",
                },
            )
            assert cleared.status_code == 200
            assert cleared.json()["llm"]["configured"] is False
            assert cleared.json()["llm"]["api_key_masked"] == ""
    finally:
        engine.close()
