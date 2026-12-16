"""Regression checks for original files, project ownership and audit edge cases."""
import base64
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import pymupdf
import pytest
from PIL import Image
from starlette.testclient import TestClient

from paper_rag import platform_utils, web_server
from paper_rag import __version__, mcp_server
from paper_rag.chunker import SPEAKER_LINE_RE
from paper_rag.parsers import parse_document
from paper_rag.pdf_tools import inspect_pdf_toc
from paper_rag.ris_importer import parse_ris_text
from paper_rag.config import add_mounted_primary_project, load_config, MountConflict
from paper_rag.indexer import DualKnowledgeEngine
from tests.test_rag_pipeline import _write_test_config, DeterministicTestEmbedder, DeterministicTestReranker


@pytest.fixture
def studio(tmp_path):
    cfg = load_config(_write_test_config(tmp_path))
    engine = DualKnowledgeEngine(cfg, embedder=DeterministicTestEmbedder(),
                                 reranker=DeterministicTestReranker())
    try:
        with TestClient(web_server.create_app(engine=engine, trash_dir_override=tmp_path / "trash")) as client:
            yield client, engine
    finally:
        engine.close()


def make_pdf(path):
    with pymupdf.open() as doc:
        doc.new_page().insert_text((42, 60), "A document with a searchable paragraph.")
        doc.save(path)


@pytest.mark.parametrize("action", ["move", "trash"])
@pytest.mark.parametrize("ext", [".ocr.md", ".oxr.md"])
def test_linked_companion_blocks_whole_group(studio, tmp_path, action, ext):
    client, engine = studio
    pdf = engine.config.theory_dir / "paper.pdf"
    make_pdf(pdf)
    side = pdf.with_suffix(ext)
    side.write_text("可检索的识别稿", encoding="utf-8")
    engine.studio_store.upsert_annotation(kb="theory", relative_path=pdf.name, note="keep")
    engine.sync_theory()
    before = engine.theory_store.get_indexed_documents()
    original = tmp_path / "original.txt"
    original.write_bytes(b"protected")
    side.unlink()
    try:
        side.symlink_to(original)
    except OSError:
        pytest.skip("The runner lacks permission to create symbolic links")
    response = client.post("/api/file/" + action, json={
        "kb": "theory", "rel_path": pdf.name, "target_sub_kb": "new",
    })
    assert response.status_code == 403 and "链接" in response.json()["error"]
    assert pdf.exists() and side.is_symlink() and not (tmp_path / "trash").exists()
    assert engine.theory_store.get_indexed_documents() == before
    assert engine.studio_store.get_annotation("theory", pdf.name)["note"] == "keep"
    with pytest.raises(PermissionError):
        platform_utils.move_to_trash(side, tmp_path / "trash")
    with pytest.raises(PermissionError):
        platform_utils.write_recognition(side, "do not replace")
    assert original.read_bytes() == b"protected"
    engine.sync_theory()
    assert str(original) not in engine.theory_store.get_indexed_documents()


def test_directory_alias_is_not_a_sub_library(studio):
    client, engine = studio
    root = engine.config.theory_dir
    actual = root / "original"
    actual.mkdir()
    alias = root / "folder-alias"
    if sys.platform == "win32":
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", alias.name, actual.name],
                       cwd=root, capture_output=True, check=True)
        assert alias.is_junction()
    else:
        alias.symlink_to(actual, target_is_directory=True)
    assert alias.name not in str(client.get("/api/overview").json())
    rename = client.post("/api/subkb/rename", json={
        "kb": "theory", "old_sub_kb": alias.name, "new_sub_kb": "elsewhere",
    })
    assert rename.status_code == 403
    delete = client.post("/api/subkb/delete", json={"kb": "theory", "sub_kb": alias.name})
    assert delete.status_code == 403 and actual.is_dir() and alias.is_dir()


def test_same_or_nested_mount_is_refused_across_entry_points(studio, tmp_path):
    client, engine = studio
    cfg = engine.config
    outside = tmp_path / "external"
    child = outside / "data"
    child.mkdir(parents=True)
    (child / "source.txt").write_bytes(b"primary original")
    (cfg.primary_dir / "internal").mkdir()
    add_mounted_primary_project(cfg.config_path, "first", child)
    engine.sync_primary()
    before = cfg.config_path.read_bytes()
    for name, path in [("other", child), ("parent", outside), ("inside", cfg.primary_dir / "internal"),
                       ("internal", tmp_path), ("first", outside), ("outside", cfg.theory_dir)]:
        response = client.post("/api/project/mount", json={"project": name, "directory": str(path)})
        assert response.status_code == 409, response.text
        with pytest.raises(MountConflict):
            add_mounted_primary_project(cfg.config_path, name, path)
    cmd = [sys.executable, "-m", "paper_rag.cli", "--config", str(cfg.config_path),
           "mount-primary", "internal", str(outside)]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    assert result.returncode != 0 and "重名" in result.stderr
    assert cfg.config_path.read_bytes() == before
    assert engine.primary_store.list_documents()[0]["project"] == "first"


def test_internal_creation_cannot_shadow_mounted_alias(studio, tmp_path):
    client, engine = studio
    cfg = engine.config
    external = tmp_path / "outside"
    external.mkdir()
    add_mounted_primary_project(cfg.config_path, "Study", external)
    (cfg.primary_dir / "other").mkdir()
    before = cfg.config_path.read_bytes()
    assert client.post("/api/project/create", json={"project": "study"}).status_code == 409
    assert client.post("/api/project/rename", json={
        "old_project": "other", "new_project": "STUDY",
    }).status_code == 409
    with pytest.raises(PermissionError):
        engine.seed_primary_project_templates("study")
    assert not (cfg.primary_dir / "study").exists()
    assert (cfg.primary_dir / "other").is_dir()
    assert cfg.config_path.read_bytes() == before and not list(external.iterdir())


def test_preexisting_overlap_refuses_sync_without_clearing_index(studio, tmp_path):
    client, engine = studio
    cfg = engine.config
    outside = tmp_path / "source"
    outside.mkdir()
    (outside / "paper.txt").write_bytes(b"sample")
    add_mounted_primary_project(cfg.config_path, "a", outside)
    engine.sync_primary()
    before = engine.primary_store.get_indexed_documents()
    with cfg.config_path.open("a", encoding="utf-8") as out:
        out.write(f'\nb = "{outside.as_posix()}"\n')
    original = cfg.config_path.read_bytes()
    assert "相同" in client.get("/api/overview").json()["primary"]["mount_conflict"]
    for project in ("a", "b", None):
        assert client.post("/api/sync", json={"kb": "primary", "project": project, "force": True}).status_code == 409
    assert cfg.config_path.read_bytes() == original and engine.primary_store.get_indexed_documents() == before


def test_picker_data_is_separate_from_powershell(monkeypatch, tmp_path):
    folder = tmp_path / "资料 O’Connor's 研究"
    folder.mkdir()
    prompt = "选择 ‘访谈’ 或 O'Brien 的材料"
    calls = []
    native_run = subprocess.run

    def run(args, **options):
        script = base64.b64decode(args[-1]).decode("utf-16-le")
        calls.append(script)
        assert prompt not in script and str(folder) not in script
        assert options["env"]["PAPERRAG_FOLDER_PROMPT"] == prompt
        assert options["env"]["PAPERRAG_FOLDER_START"] == str(folder)
        if sys.platform == "win32":
            # Use the actual Windows Forms object and PowerShell 5.1 invocation.
            # Replace only the interactive acceptance of the folder dialog.
            assert script.count("$dlg.ShowDialog()") == 1
            script = script.replace("$dlg.ShowDialog()", "[System.Windows.Forms.DialogResult]::OK")
            script = "$ErrorActionPreference='Stop'; " + script.replace(
                "if ([System.Windows.Forms.DialogResult]::OK",
                "if ($dlg.Description -cne $env:PAPERRAG_FOLDER_PROMPT) { exit 2 }; "
                "if ([System.Windows.Forms.DialogResult]::OK",
            )
            command = args[:-1] + [base64.b64encode(script.encode("utf-16-le")).decode()]
            result = native_run(command, **options)
            assert result.returncode == 0, result.stderr
            return result
        return subprocess.CompletedProcess(args, 0, base64.b64encode(str(folder).encode()).decode(), "")

    monkeypatch.setattr(platform_utils.subprocess, "run", run)
    assert platform_utils._pick_directory_windows(prompt, str(folder)) == folder.resolve()
    assert len(calls) == 1


def test_open_only_supported_documents(studio, monkeypatch):
    client, engine = studio
    seen = []
    monkeypatch.setattr(web_server, "reveal_in_file_manager", lambda target, mode: seen.append((target.name, mode)))
    for name, mode, code in [("notes.txt", "open", 200), ("data.bin", "open", 403),
                             ("data.bin", "bad", 400), ("data.bin", "reveal", 200)]:
        (engine.config.theory_dir / name).write_bytes(b"test")
        assert client.post("/api/file/reveal", json={"kb": "theory", "rel_path": name, "mode": mode}).status_code == code
    assert seen == [("notes.txt", "open"), ("data.bin", "reveal")]


@pytest.mark.parametrize("route", ["inspect-toc", "slice-import"])
def test_broken_pdf_upload_keeps_explanation_and_cleans_temp(studio, tmp_path, monkeypatch, route):
    client, engine = studio
    temp = tmp_path / "uploads"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    original = Path.unlink
    busy = []

    def release_after_first_attempt(path, *args, **kwargs):
        if path.name.startswith("paper_rag_src_") and not busy:
            busy.append(path)
            raise PermissionError("File in use")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", release_after_first_attempt)
    response = client.post("/api/pdf/" + route, files={"file": ("broken.pdf", b"broken PDF", "application/pdf")},
                           data={"kb": "theory", "page_start": "1", "page_end": "1"})
    assert response.status_code == 400 and "阅读器" in response.json()["user_message"]
    assert busy and busy[0].parent == temp and not busy[0].exists()
    assert not list(engine.config.theory_dir.glob("*.pdf"))


def test_article_columns_preserve_spanning_sections_and_single_column(tmp_path):
    path = tmp_path / "columns.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        for x, y, line in [(216, 30, "Spanning title across the page center"),
                           (48, 56, "Left paragraph 1"), (308, 59, "Right paragraph 1"),
                           (48, 118, "Left paragraph 2"), (308, 121, "Right paragraph 2"),
                           (215, 158, "Another section across the page center"),
                           (48, 191, "New left 1"), (48, 248, "New left 2"),
                           (310, 192, "New right 1"), (310, 249, "New right 2")]:
            page.insert_text((x, y), line)
        page = doc.new_page()
        for i in range(12):
            page.insert_text((40, 50 + i * 38), "Methods" if i == 10 else f"Paragraph number {i}")
        doc.save(path)
    a, b = parse_document(path).blocks
    assert [line for line in a.text.splitlines() if line] == [
        "Spanning title across the page center", "Left paragraph 1", "Left paragraph 2",
        "Right paragraph 1", "Right paragraph 2", "Another section across the page center",
        "New left 1", "New left 2", "New right 1", "New right 2",
    ]
    assert b.section == "Methods" and b.page_start == 2
    assert b.text.index("number 9") < b.text.index("Methods") < b.text.index("number 11")


def test_scan_warning_and_readonly_banner(studio, tmp_path):
    client, engine = studio
    outside = tmp_path / "external"
    outside.mkdir()
    path = outside / "scan.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        buf = io.BytesIO()
        Image.new("RGB", (120, 120), "white").save(buf, format="PNG")
        page.insert_image(pymupdf.Rect(10, 10, 480, 650), stream=buf.getvalue())
        page.insert_text((30, 760), "Test watermark longer than 20 characters")
        doc.save(path)
    assert inspect_pdf_toc(path)["is_scanned_likely"]
    assert any("扫描" in w for w in parse_document(path).warnings)
    add_mounted_primary_project(engine.config.config_path, "outside", outside)
    engine.sync_primary()
    overview = client.get("/api/overview").json()
    assert overview["summary"]["warning_count"] == 0
    assert overview["primary"]["projects"][0]["warning_count"] == 1
    assert engine.list_live_files(kb="primary", project="outside")[0]["has_warning"]


@pytest.mark.parametrize("kb", ["theory", "primary"])
def test_one_pending_per_paper_and_subsecond_edits(studio, kb):
    _, engine = studio
    project = "sample" if kb == "primary" else ""
    root = engine.config.primary_dir / project if project else engine.config.theory_dir
    root.mkdir(exist_ok=True)
    make_pdf(root / "publication.pdf")
    copy = root / "publication.oxr.md"
    copy.write_text("正文甲", encoding="utf-8")
    sync = engine.sync_primary if project else engine.sync_theory
    overview = lambda: engine.get_studio_overview()["summary"]
    assert overview()["pending_sync_count"] == 1
    assert not sync().errors
    assert overview()["pending_sync_count"] == 0
    for text, increment in [("正文乙", 20_000_000), ("新内容更长", 0)]:
        old = copy.stat()
        copy.write_text(text, encoding="utf-8")
        os.utime(copy, ns=(old.st_atime_ns, old.st_mtime_ns + increment))
        assert overview()["pending_sync_count"] == 1
        assert engine.list_live_files(kb=kb, project=project)[0]["sync_status"] == "pending_modified"
        assert len(sync().updated) == 1
        assert overview()["pending_sync_count"] == 0
    copy.unlink()
    assert overview()["pending_sync_count"] == 1
    (root / "publication.pdf").unlink()
    assert overview()["pending_sync_count"] == 1


def test_uppercase_pdf_and_independent_recognition_texts(studio):
    _, engine = studio
    root = engine.config.theory_dir
    pdf = root / "UPPER.PDF"
    make_pdf(pdf)
    for stem in ("UPPER", "separate"):
        for ext in (".ocr.md", ".oxr.md"):
            (root / (stem + ext)).write_text("单独保存的材料", encoding="utf-8")
    overview = lambda: engine.get_studio_overview()["summary"]
    assert overview()["pending_sync_count"] == len(engine.list_live_files(kb="theory")) == 3
    assert not engine.sync_theory().errors
    assert overview()["pending_sync_count"] == 0
    pdf.with_suffix(".ocr.md").unlink()
    assert overview()["pending_sync_count"] == 1
    rows = engine.list_live_files(kb="theory")
    assert next(r for r in rows if r["filename"] == pdf.name)["sync_status"] == "pending_modified"
    pdf.unlink()
    pdf.with_suffix(".oxr.md").unlink()
    assert overview()["pending_sync_count"] == 1


def test_markup_ris_and_url_boundaries(tmp_path):
    md = tmp_path / "field.md"
    md.write_text("#标签\n\n正文\n\n## 真实标题\n\n下一段", encoding="utf-8")
    parts = parse_document(md).blocks
    assert parts[0].section == parts[1].section == ""
    assert parts[-1].section == "真实标题"
    assert not SPEAKER_LINE_RE.match("https://example.test/example")
    assert SPEAKER_LINE_RE.match("受访者：原话")
    paths = {"Export/files/101/fulltext.pdf", "Export/files/102/fulltext.pdf"}
    ris = "\ufeff" + "".join(f"TY  - JOUR\nTI  - P{i}\nL1  - files/{i}/fulltext.pdf\nER  - \n" for i in (101, 102))
    docs = parse_ris_text(ris, uploaded_rel_paths=paths)
    assert docs[0].entry_type == "JOUR"
    assert [r.matched_upload_key for r in docs] == sorted(paths)
    ambiguous = parse_ris_text(ris, uploaded_rel_paths=paths | {"Extra/files/101/fulltext.pdf"})
    assert ambiguous[0].matched_upload_key == ""


def test_metadata_and_bounded_search(studio):
    client, engine = studio
    assert mcp_server.create_server().version == __version__
    gap = client.post("/api/gaps", json={"title": "keep"}).json()["item"]
    assert client.patch(f"/api/gaps/{gap['id']}", json={"title": "  "}).status_code == 400
    assert engine.studio_store.list_gaps()[0]["title"] == "keep"
    primary = engine.config.primary_dir / "sample"
    primary.mkdir()
    for root in [engine.config.theory_dir, primary]:
        for n in range(30):
            (root / f"{n}.txt").write_text(f"policy data {n}", encoding="utf-8")
    engine.sync_theory()
    engine.sync_primary()
    for key in ("query", "exact_phrase"):
        assert client.post("/api/search", json={"kb": "all", key: "字"*4097}).status_code == 400
    with pytest.raises(ValueError, match="缩短"):
        engine.search_primary("字"*4097)
    data = client.post("/api/search", json={"kb": "all", "query": "policy", "mode": "keyword",
                                           "rerank": False, "top_k": 80}).json()
    assert len(data["hits"]) == 50
