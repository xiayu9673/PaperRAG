"""Offline recovery drills. Every deployment, primary mount and audio file is synthetic."""
import shutil
import zipfile
from pathlib import Path

import pymupdf
import pytest
from starlette.testclient import TestClient

from paper_rag import backup, mcp_server
from paper_rag.config import add_mounted_primary_project, load_config, set_llm_config
from paper_rag.feedback import OperationProblem
from paper_rag.local_ocr import locate_batch_page
from paper_rag.scan_pages import PageCache
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import approve, make_engine, post, search


@pytest.fixture
def library(tmp_path, monkeypatch):
    tmp_path = tmp_path.resolve()
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    cfg = _write_test_config(tmp_path)
    set_llm_config(cfg, provider="openai_compatible", model="test", api_key="source-secret",
                   base_url="https://invalid.test/v1")
    engine = make_engine(cfg)
    project = engine.config.primary_dir / "Alpha"
    project.mkdir()
    (project / "甲.txt").write_text("说话人 1 00:03:21\n村名是什么？\n说话人 2 00:03:35\n原来叫青何村。", "utf8")
    (project / "空子库").mkdir()
    (project / "回听.wav").write_bytes(b"private-audio")
    pdf = engine.config.theory_dir / "县志.pdf"
    with pymupdf.open() as doc:
        for _ in range(3):
            doc.new_page()
        doc.save(pdf)
    pdf.with_suffix(".oxr.md").write_text("## [原书页码 p.30-32 | PDF p.1-3]\n\n水渠档案记载。第二页另有记载。", "utf8")
    assert not engine.sync_primary().errors and not engine.sync_theory().errors
    engine.studio_store.save_ai_report(kb="primary", project="Alpha", gaps=[], research_topic="研究课题")
    (engine.config.model_cache_dir / "model.onnx").write_bytes(b"excluded")
    app = create_app(engine=engine, directory_picker_override=lambda **opts: Path(opts["initial_dir"]))
    try:
        with TestClient(app) as client:
            yield engine, client, app.app.state.task_tracker
    finally:
        engine.close()


def run(client, action, expected=200, **kw):
    r = client.post("/api/backup/run", json=dict(action=action, **kw))
    assert r.status_code == expected, r.text[:300]
    return r.json()


def pick(client, path):
    r = client.post("/api/system/pick-directory", json={"purpose":"backup", "initial_dir":str(path)})
    assert r.is_success
    return r.json()["directory"]


def check(client, archive):
    return run(client, "inspect", name=archive["name"])


def restore(client, archive, expected=200, **kw):
    return run(client, "restore", name=archive["name"], ticket=check(client, archive)["ticket"],
               confirmed=True, expected=expected, **kw)


def archive_path(info):
    return Path(info["directory"])/info["name"]


def test_full_cross_install_restart_switch_back_and_formal_quote(library, tmp_path, monkeypatch):
    src, client, _ = library
    post(client, "confirm", approve(client))
    assert search(client, "青河村")
    search_body = dict(kb="theory", query="水渠档案", exact_phrase="水渠档案", rerank=False)
    hit = client.post("/api/search", json=search_body).json()["hits"][0]
    ref = dict(kb="theory", rel_path="县志.oxr.md", doc_id=hit["doc_id"], chunk_id=hit["chunk_id"],
               chunk_index=hit["chunk_index"])
    api = "/api/file/scan-citation"
    info = client.post(api, json=dict(ref, action="get")).json()
    verified = client.post(api, json=dict(ref, revision=info["revision"], action="confirm", confirmed=True,
                                          quote="水渠档案记载。", printed="31", page=2)).json()["citations"][0]
    cache = PageCache(src.studio_store,"theory","","县志.pdf")
    cache.load(src.config.theory_dir / "县志.pdf",1,3,150,"custom")
    cache.save({2:"unnecessary-cache"})
    archive = run(client, "create")
    assert archive["counts"]["scan_citations"] == 1 and archive["counts"]["review_documents"] == 1
    with zipfile.ZipFile(archive_path(archive)) as z:
        raw = b"".join(z.read(n) for n in z.namelist())
        for forbidden in (b"source-secret", b"private-audio", b"unnecessary-cache", b"excluded", b"config.toml"):
            assert forbidden not in raw
        assert not any(n.endswith(".db") for n in z.namelist())
    target = tmp_path / "第二台电脑"
    target.mkdir()
    cfg = _write_test_config(target)
    set_llm_config(cfg, provider="openai_compatible", model="target", api_key="target-secret",
                   base_url="https://local.invalid/v1")
    engine = make_engine(cfg)
    old = engine.config
    (old.primary_dir / "原库").mkdir()
    (old.primary_dir / "原库" / "另一稿.txt").write_text("另一稿","utf8")
    monkeypatch.setattr(mcp_server, "_engine", engine)
    try:
        with TestClient(create_app(engine=engine)) as other:
            assert restore(other, archive)["switched"]
            assert load_config(cfg).llm.api_key == "target-secret"
            assert search(other, "青河村") and search(other,"青何村","original")
            assert (load_config(cfg).primary_dir / "Alpha" / "空子库").is_dir()
            assert other.post("/api/search",json=search_body).json()["hits"][0]["citations"] == [verified]
            assert other.get("/api/settings/scan-cache").json()["pages"] == 0
            assert other.post(api, json=dict(ref, revision=info["revision"], action="copy",
                                             token=verified["token"])).json()["citation"]["page"] == 2
            assert other.post("/api/gaps", headers={"X-PaperRAG-Library":backup.workspace(old)},
                              json={"title":"旧窗口的写入"}).status_code == 409
            # A delayed pagehide write must not reach the same relative path in a restored library.
            record = dict(kb="theory", relative_path="县志.pdf", reading_position={"page": 3})
            active = {"X-PaperRAG-Library": backup.workspace(load_config(cfg))}
            assert other.put("/api/annotations", json=record, headers=active).is_success
            for headers in ({}, {"X-PaperRAG-Library": backup.workspace(old)}):
                for pos in ({"page": 2}, {}):
                    res = other.put("/api/annotations", json=dict(record, reading_position=pos), headers=headers)
                    assert res.status_code == 409
            restored = other.get("/api/file/preview", params=dict(kb="theory", rel_path="县志.pdf")).json()
            assert restored["annotation"]["reading_position"]["page"] == 3
            with pytest.raises(OperationProblem):
                mcp_server.get_engine()
        rebooted = make_engine(cfg)
        try:
            with TestClient(create_app(engine=rebooted)) as other:
                assert search(other, "青河村")
                assert rebooted.studio_store._conn.execute("SELECT research_topic FROM ai_reports").fetchone()[0] == "研究课题"
                assert other.post("/api/backup/list",json={}).json()["previous"]
                run(other, "previous", expected=400)
                run(other, "previous", confirmed=True)
                assert load_config(cfg) == old
                assert (old.primary_dir / "原库" / "另一稿.txt").read_text("utf8") == "另一稿"
                assert (rebooted.config.primary_dir / "Alpha/甲.txt").is_file()
        finally:
            rebooted.close()
    finally:
        engine.close()


def test_light_originals_and_safe_rollback(library, tmp_path, monkeypatch):
    engine, client, tracker = library
    cfg = engine.config
    original = cfg.config_path.read_bytes()
    item = tracker.start_task("sync","同步",steps=[])
    run(client,"create",expected=409)
    tracker.finish_task(item.task_id)
    data = run(client,"create",light=True)
    with zipfile.ZipFile(archive_path(data)) as z:
        assert all(n.startswith("records/studio/") or n=="manifest.json" for n in z.namelist())
    run(client,"restore",name=data["name"],expected=400,confirmed=True)
    other = tmp_path / "复制的原件"
    shutil.copytree(cfg.primary_dir, other)
    (cfg.primary_dir/"Alpha/甲.txt").write_text("已变更", "utf8")
    restore(client,data,400)
    assert cfg.config_path.read_bytes() == original
    roots = dict(primary=pick(client,other))
    with monkeypatch.context() as patch:
        def fail(*args):
            raise OSError("disk failure")
        patch.setattr(backup,"_validate_and_write_toml",fail)
        restore(client,data,400,sources=roots)
        assert cfg.config_path.read_bytes() == original
        assert not list((tmp_path/"knowledge_base").glob("restored-*"))
    assert restore(client,data,sources=roots)["sync"]
    assert (cfg.primary_dir/"Alpha/甲.txt").read_text("utf8") == "已变更"
    assert "青何村" in (load_config(cfg.config_path).primary_dir/"Alpha/甲.txt").read_text("utf8")


@pytest.mark.parametrize("include",[True,False])
def test_mounted_external_and_optional_recording(library,tmp_path,include):
    engine, client, _ = library
    folder = tmp_path / "只读"
    folder.mkdir()
    src = folder / "外部.txt"
    src.write_text("不得默认附加外部资料全文", "utf8")
    add_mounted_primary_project(engine.config.config_path, "外部", folder)
    assert not engine.sync_primary().errors
    audio = tmp_path / "音频"
    audio.mkdir()
    (audio/"访谈.mp3").write_bytes(b"optional recording")
    (audio/"其他.txt").write_bytes(b"ignored unrelated file")
    data = run(client,"create",include=["外部"] if include else [],audio=pick(client,audio) if include else None)
    with zipfile.ZipFile(archive_path(data)) as z:
        assert ("external/外部/外部.txt" in z.namelist()) == include
        assert ("recordings/访谈.mp3" in z.namelist()) == include
        assert "recordings/其他.txt" not in z.namelist()
        if not include:
            assert not z.read("records/primary/chunks").decode().count("不得默认附加")
    moved = tmp_path/"新位置"
    shutil.copytree(folder, moved)
    if not include:
        restore(client,data,400)
        restore(client,data,400,mounts={"外部":pick(client,audio)})
        restore(client,data,mounts={"外部":pick(client,moved)})
    else:
        restore(client,data)
    now = load_config(engine.config.config_path)
    assert (now.mounted_primary_projects["外部"]/"外部.txt").read_bytes() == src.read_bytes()
    assert now.mounted_primary_projects["外部"] != folder
    if include:
        assert (now.index_dir.parent/"recordings/访谈.mp3").read_bytes() == b"optional recording"
    assert not client.post("/api/file/trash",json=dict(kb="primary",project="外部",rel_path="外部.txt")).is_success
    assert src.is_file() and (moved/"外部.txt").is_file()


def test_integrity_archive_swap_and_write_boundaries(library, tmp_path):
    e, client, _ = library
    before = e.config.config_path.read_bytes()
    run(client, "create",directory=pick(client,e.config.primary_dir),expected=400)
    first = run(client,"create")
    ticket = check(client,first)["ticket"]
    path = archive_path(first)
    shutil.copyfile(archive_path(run(client,"create",light=True)),path)
    run(client,"restore",confirmed=True,name=first["name"],ticket=ticket,expected=400)
    with zipfile.ZipFile(path,"a") as z:
        z.writestr("../out","bad")
    run(client,"inspect",name=first["name"],expected=400)
    assert not (tmp_path/"out").exists()
    damaged = run(client,"create")
    original = archive_path(damaged)
    with zipfile.ZipFile(original) as z,zipfile.ZipFile(tmp_path/"corrupt.zip","w") as w:
        for name in z.namelist():
            w.writestr(name,b"changed" if name.endswith(".pdf") else z.read(name))
    shutil.copyfile(tmp_path/"corrupt.zip",original)
    run(client,"inspect",name=damaged["name"],expected=400)
    assert e.config.config_path.read_bytes() == before
    assert client.post("/api/backup/run",json={"action":"create"},headers={"Origin":"https://example.test"}).status_code == 403


def test_rotation_applies_only_to_our_own_unchanged_auto_files(library):
    engine, client, _ = library
    cfg = engine.config
    assert not backup.due(cfg)
    manual = archive_path(run(client,"create"))
    run(client, "schedule",days=7,keep=3)
    assert backup.due(cfg)
    def save():
        return manual.parent / backup.automatic(cfg,lambda *args:None)
    keep = save()
    keep.write_bytes(b"replaced")
    rotate = save()
    for _ in range(3):
        save()
    assert not backup.due(cfg) and manual.exists() and not rotate.exists()
    assert keep.read_bytes() == b"replaced"
    assert len(backup.schedule(cfg)["history"]) == 3
    run(client, "schedule",days=0,keep=5)
    assert not backup.due(cfg)


def test_ambiguous_scan_and_recovery_after_ocr_failure(library):
    engine, _, _ = library
    pdf = engine.config.theory_dir / "县志.pdf"
    def locate(ocr):
        return locate_batch_page(pdf,page_start=1,page_end=3, phrase="渠道管理",snippet="渠道管理",
            ocr_images_fn=ocr, mini_batch=1, page_cache=PageCache(engine.studio_store,"theory","",pdf.name))
    calls = []
    def ocr(images):
        calls.append(images[0].name)
        if len(calls) == 2:
            raise ValueError("second batch interrupted")
        return ["渠道管理"]
    with pytest.raises(ValueError):
        locate(ocr)
    result = locate(ocr)
    assert result["reused"] == 1 and calls.count("page_0001.png") == 1
    assert result["ambiguous"] and not result["matched"] and result["candidate_pages"] == [1,2,3]
    PageCache.status(engine.studio_store, True)
    empty = locate(lambda images:[""])
    assert empty["partial"] and PageCache.status(engine.studio_store)["pages"] == 0
    assert not locate(ocr)["cached"]
