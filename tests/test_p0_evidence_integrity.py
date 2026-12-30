"""Offline controls for the independent release audit. No user material or cloud APIs."""
from __future__ import annotations

import hashlib
import json
import os

import pymupdf
import pytest
from starlette.testclient import TestClient

from paper_rag import mcp_server
from paper_rag.feedback import InputProblem
from paper_rag.local_ocr import parse_pdf_with_local_ocr
from paper_rag.transcription import service
from paper_rag.web_server import create_app
from tests.test_mcp_confirmed_edition import mcp_env, _tools
from tests.test_review_pipeline import make_engine
from tests.test_rag_pipeline import _write_test_config
from tests.test_transcription import recording


@pytest.fixture
def repo(tmp_path):
    engine = make_engine(_write_test_config(tmp_path))
    (engine.config.primary_dir / "A").mkdir()
    try:
        yield engine
    finally:
        engine.close()


def booklet(file, count, name):
    with pymupdf.open() as doc:
        for page in range(1, count + 1):
            doc.new_page(width=240, height=200).insert_text((15, 55), f"{name} item{page:03}Z")
        doc.save(file)


def test_mcp_checks_project_and_version_on_all_numeric_reads(mcp_env, monkeypatch):
    eng, _, _ = mcp_env
    ap = eng.config.primary_dir / "Another"
    ap.mkdir()
    (ap / "withheld.md").write_text("private second project", encoding="utf8")
    assert not eng.sync_primary().errors
    doc_id = eng.primary_store.list_documents(project="Another")[0]["doc_id"]
    f = _tools(read_only=True, monkeypatch=monkeypatch)
    for tool in ["read_document_excerpt", "get_chunk_context", "get_document_outline"]:
        args = dict(kb="primary", doc_id=doc_id, edition="original")
        if tool == "get_chunk_context":
            args["chunk_index"] = 0
        assert "withheld.md" not in f[tool](**args, project="Alpha")
        assert "withheld.md" not in f[tool](**args, project="Another", revision="old")
        assert "withheld.md" in f[tool](**args, project="Another")


def test_locked_manuscript_and_baseline_scope_and_nested_mask(mcp_env, tmp_path):
    eng, _, _ = mcp_env
    root = eng.config.primary_dir
    (root / "B").mkdir()
    marker = "合成姓名秋桐"
    phrase = marker + "声明本案暂缓表决。"
    other = root / "B" / "draft.md"
    other.write_text('“不可跨项目读取的内容”', encoding="utf8")
    (root / "Alpha" / (marker + ".md")).write_text(phrase, encoding="utf8")
    paper = tmp_path / "external.md"
    paper.write_text("文中写道“" + phrase + "”", encoding="utf8")
    assert not eng.sync_primary().errors
    tools = mcp_server.create_server("Alpha")._tool_manager.list_tools()
    audit = next(t.fn for t in tools if t.name == "audit_manuscript_citations")
    for a, b in [(other, None), (paper, other)]:
        result = audit(file_path=str(a), baseline_file_path=str(b) if b else None)
        assert not json.loads(result)["ok"] and "不可跨项目读取" not in result
    reply = audit(file_path=str(paper), mask=[marker])
    assert marker not in reply and "已遮蔽" in reply
    assert json.loads(reply)["quote_count"] == 1


@pytest.mark.parametrize("kb", ["theory", "primary"])
def test_path_reuse_protects_annotation_and_restores_original(repo, kb, tmp_path):
    project = "A" if kb == "primary" else ""
    root = repo.config.primary_dir / project if project else repo.config.theory_dir
    sync = repo.sync_primary if project else repo.sync_theory
    src = root / "file.md"
    src.write_text("first source", encoding="utf8")
    assert not sync().errors
    store = repo.studio_store
    store.upsert_annotation(kb=kb, project=project, relative_path=src.name, note="first note")
    parked = tmp_path / "parked"
    src.rename(parked)
    src.write_text("second source", encoding="utf8")
    assert not sync().errors
    assert not store.get_annotation(kb, src.name, project)["note"]
    store.upsert_annotation(kb=kb, project=project, relative_path=src.name, note="second note")
    parked.replace(src)
    assert not sync().errors
    assert store.get_annotation(kb, src.name, project)["note"] == "first note"
    assert {"first note", "second note"} <= {x["note"] for x in store.list_annotations(kb, project).values()}


def test_sidecar_conflict_and_swap(repo, tmp_path):
    root = repo.config.theory_dir
    src = root / "minutes.pdf"
    side = src.with_suffix(".ocr.md")
    booklet(src, 1, "old")
    def concurrent(images):
        side.write_text("manual", encoding="utf8")
        return ["人工核对前的旧字句。" * 10]
    with pytest.raises(InputProblem):
        parse_pdf_with_local_ocr(src, cache_dir=tmp_path, ocr_images_fn=concurrent)
    assert side.read_text() == "manual"
    parse_pdf_with_local_ocr(src, cache_dir=tmp_path, ocr_images_fn=lambda _: ["被替换卷特有文字。" * 8])
    assert not repo.sync_theory().errors
    assert repo.search_theory("被替换卷", mode="keyword")
    old = side.read_bytes()
    other = tmp_path / "new.pdf"
    booklet(other, 1, "new")
    other.replace(src)
    assert not repo.sync_theory().errors
    assert not repo.search_theory("被替换卷", mode="keyword")
    assert side.read_bytes() == old
    assert not repo.list_live_files(kb="theory")[0]["derived_text_rel_path"]


def test_legacy_ocr_with_no_header_is_not_rebound_after_replacement(repo, tmp_path):
    src = repo.config.theory_dir / "ledger.pdf"
    booklet(src, 1, "old")
    side = src.with_suffix(".ocr.md")
    side.write_text("历史条目独有文字。", encoding="utf8")
    assert not repo.sync_theory().errors
    assert repo.search_theory("历史条目", mode="keyword")
    other = tmp_path / "new.pdf"
    booklet(other, 1, "new")
    other.replace(src)
    assert not repo.sync_theory().errors
    assert not repo.search_theory("历史条目", mode="keyword")
    assert side.is_file()


def test_cross_batch_never_relabels_earlier_page(repo):
    booklet(repo.config.theory_dir / "short-pages.pdf", 61, "vote")
    assert not repo.sync_theory().errors
    chunks = list(repo.theory_store._conn.execute("select page_start,page_end,content from chunks"))
    for n in range(1, 62):
        ranges = [(a,b) for a,b,text in chunks if f"item{n:03}Z" in text]
        assert ranges and all(a <= n <= b for a,b in ranges)


def test_index_digest_and_body_cannot_diverge(repo, tmp_path):
    file = repo.config.theory_dir / "entry.txt"
    file.write_text("real uniqueOriginal", encoding="utf8")
    original = tmp_path / "original"
    def swap(event):
        if event.get("substage") == "scanning" and not original.exists():
            file.rename(original)
            file.write_text("fiction transientClaim", encoding="utf8")
    r = repo.sync_theory(event_cb=swap)
    assert r.errors and not r.searchable
    original.replace(file)
    assert not repo.sync_theory().errors
    assert not repo.search_theory("transientClaim", mode="keyword")
    assert repo.search_theory("uniqueOriginal", mode="keyword")


def test_staged_upload_hidden_until_complete(repo, monkeypatch):
    from starlette.datastructures import UploadFile
    from paper_rag.parsers import iter_indexable_files
    from paper_rag.web_server import UPLOAD_CHUNK_BYTES
    root = repo.config.primary_dir / "A"
    data = b"x" * UPLOAD_CHUNK_BYTES + b"not complete until here"
    read = UploadFile.read
    async def observe(self, size=-1):
        if self.file.tell() == UPLOAD_CHUNK_BYTES:
            assert not list(iter_indexable_files(root))
        return await read(self, size)
    monkeypatch.setattr(UploadFile, "read", observe)
    with TestClient(create_app(engine=repo)) as c:
        r = c.post("/api/file/upload", data=dict(kb="primary", project="A"),
                   files={"files":("sample.txt",data,"text/plain")})
        assert r.is_success and (root / "sample.txt").read_bytes() == data


def test_audio_replacement_with_preserved_stamp_and_truncated_cache(tmp_path):
    a, b = recording(1), recording(1, freq=666)
    assert len(a) == len(b) and a != b
    file = tmp_path / "record.wav"
    file.write_bytes(a)
    h = hashlib.sha256(a).hexdigest()
    assert service._playable(file, h)
    st = file.stat()
    other = tmp_path / "copy.wav"
    other.write_bytes(b)
    os.utime(other, ns=(st.st_atime_ns, st.st_mtime_ns))
    other.replace(file)
    assert not service._playable(file, h)
    file.write_bytes(a[:100])
    assert not service._playable(file, h)



def test_low_quality_does_not_replace_previous_single_ocr(repo):
    source = repo.config.theory_dir / "scan.pdf"
    booklet(source, 2, "source")
    side = source.with_suffix(".ocr.md")
    side.write_text("人工校正结果。" * 10, encoding="utf8")
    before = side.read_bytes()
    with TestClient(create_app(engine=repo, local_ocr_override=lambda imgs:["少"] * len(imgs))) as c:
        r = c.post("/api/file/local-ocr", json=dict(kb="theory", rel_path=source.name))
        assert r.status_code == 400 and "已保留" in r.text
        assert side.read_bytes() == before


@pytest.mark.parametrize("platform", ["macos", "windows"])
def test_full_only_packs_enumerated_models_and_builtin_starters(tmp_path, monkeypatch, platform):
    from zipfile import ZipFile
    from tests.test_p1_ops_and_packaging import _create_clean_checkout, _seed_mock_models_and_private_junk
    from scripts.pack_macos_lite import build_macos_lite_zip
    from scripts.pack_windows_lite import build_windows_lite_zip
    root = _create_clean_checkout(tmp_path)
    _seed_mock_models_and_private_junk(root, monkeypatch)
    kb = root / "knowledge_base"
    for name in ["primary", "theory"]:
        (kb / name).mkdir(exist_ok=True)
        (kb / name / "_README.md").write_bytes(b"PRIVATE-MARKER")
    (kb / ".cache/qwen3-onnx/unlisted.txt").write_bytes(b"PRIVATE-MARKER")
    maker = build_macos_lite_zip if platform == "macos" else build_windows_lite_zip
    out = tmp_path / "package.zip"
    maker(out, project_root=root, include_models=True)
    with ZipFile(out) as z:
        assert len([n for n in z.namelist() if n.endswith("model_int8.onnx")]) == 2
        assert not any(b"PRIVATE-MARKER" in z.read(n) for n in z.namelist())
