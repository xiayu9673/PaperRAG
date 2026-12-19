"""Release audit reproductions. All files, projects and model replies are synthetic."""
from __future__ import annotations

import json
import time
from dataclasses import replace

import pytest
from starlette.testclient import TestClient

from paper_rag.config import ChunkingConfig, add_mounted_primary_project
from paper_rag.feedback import InputProblem
from paper_rag.review_core import ReviewCore
from paper_rag.review_index import ReviewIndex
from paper_rag.review_text import _header
from paper_rag.web_server import create_app
from tests.test_diagnosis_reading import API, preview, studio, submit, wait
from tests.test_review_core import review, write
from tests.test_review_pipeline import approve, make_engine, post, sample, search
from tests.test_rag_pipeline import _write_test_config


@pytest.mark.parametrize("suffix", [".docx", ".txt", ".md"])
def test_spoken_times_preserved_in_all_editions(review, suffix):
    f, scope, turns = write(review, "答：8:30上班。\n答：8:30。\n答: 08:30 下班。\n"
                           "说话人 1 00:03:21\n我说的是8:30。\n答：[00:04:01] 8:30上班。",
                           "访谈"+suffix)
    assert [t["original"] for t in turns[:3]] == ["8:30上班。","8:30。","08:30 下班。"]
    assert all(t["start"] is None and t["speaker"]=="答" for t in turns[:3])
    assert [s["start"] for s in turns[3:]]==[201,241]
    assert turns[3]["original"]=="我说的是8:30。"
    assert turns[-1]["original"]=="8:30上班。"
    assert _header("8:30上班。") is None
    assert _header("我说的是 8:30。") is None
    assert _header("说话人 1 00:03:21上班。")==("说话人 1","00:03:21","","上班。")
    review.handle("confirm",scope)
    pub=review.published("甲", f.name)
    assert all(t["corrected"]==t["original"] for t in pub["segments"])


def test_legacy_clock_requires_explicit_reparse_preserves_history(review):
    f,scope,turns=write(review,"答：8:30上班。\n问：今天？")
    raw=f.read_bytes()
    review.handle("check",dict(**scope,segment_id=turns[1]["id"],checked=True))
    review.handle("term_add",dict(**scope,kind="speaker",alias="答",canonical="甲"))
    with review.db:
        row=review._record("甲",f.name)
        segs=json.loads(row["segments_json"])
        segs[0].update(clock="8:30",start=510,original="上班。")
        progress=json.loads(row["progress_json"])
        progress.pop("clock_parser",None)
        review.db.execute("UPDATE review_documents SET segments_json=?,progress_json=? WHERE id=?",
                          (json.dumps(segs),json.dumps(progress),row["id"]))
    opened=review.handle("open",scope)
    assert opened["stale"] and opened["clock_repair"]
    with pytest.raises(InputProblem):
        review.handle("confirm",scope)
    result=review.handle("rebase",scope)
    fixed=review.handle("open",scope)
    assert fixed["version"]==result["version"]!=scope["version"]
    assert fixed["segments"][0]["original"]=="8:30上班。" and fixed["checked"]==1
    assert not fixed["stale"] and f.read_bytes()==raw and review.handle("terms",scope)["terms"]
    assert review.db.execute("SELECT COUNT(*) FROM review_documents").fetchone()[0]==2


@pytest.mark.parametrize("restore_by", ["open","sync"])
def test_trash_restores_only_the_same_source(tmp_path,restore_by):
    engine = make_engine(_write_test_config(tmp_path))
    root = engine.config.primary_dir/"Alpha"
    root.mkdir(parents=True)
    trash = tmp_path/"recover"
    src = root/"甲.txt"
    raw="问：哪里？\n说话人 2 00:03:35\n青何村。".encode()
    src.write_bytes(raw)
    try:
        with TestClient(create_app(engine=engine,trash_dir_override=trash)) as client:
            assert not engine.sync_primary().errors
            scope=approve(client)
            opened=post(client,"open",scope)
            seg=opened["segments"][1]["id"]
            post(client,"term_add",dict(**scope,kind="speaker",alias="说话人 2",canonical="甲"))
            post(client,"time",dict(**scope,segment_id=seg,start=244))
            post(client,"check",dict(**scope,segment_id=seg,checked=True))
            engine.studio_store.upsert_annotation(kb="primary",project="Alpha",relative_path=src.name,
                                                  note="本机标注", ai_summary="旧摘要")
            post(client,"confirm",scope)
            before=post(client,"open",scope)
            export=dict(scope,format="md",target="history")
            log=client.post("/api/review/export",json=export).content
            assert "旧摘要" in log.decode()
            moved=client.post("/api/file/trash",json=dict(scope,kb="primary"))
            assert moved.is_success and not src.exists() and (trash/src.name).read_bytes()==raw
            assert not post(client,"terms",scope)["terms"]
            assert not search(client,"青河村")
            assert engine.studio_store.archived_review_paths("Alpha")=={src.name}
            src.write_text("另一个文件",encoding="utf8")
            assert not engine.sync_primary().errors
            assert not engine.studio_store.get_annotation("primary",src.name,"Alpha")["note"]
            assert not post(client,"terms",scope)["terms"]
            src.unlink()
            (trash/src.name).replace(src)
            if restore_by=="sync":
                assert not engine.sync_primary().errors
                assert search(client,"青河村")
            restored=post(client,"open",scope)
            assert restored==before and restored["checked"]==1
            assert client.post("/api/review/export",json=export).content==log
            assert engine.studio_store.get_annotation("primary",src.name,"Alpha")["note"]=="本机标注"
            assert post(client,"terms",scope)["terms"][0]["canonical"]=="甲"
            assert not engine.studio_store.archived_review_paths("Alpha")
            assert src.read_bytes()==raw
            assert client.post("/api/file/trash",json=dict(scope,kb="primary")).is_success
            engine.studio_store.delete_project_references("Alpha")
            assert not engine.studio_store.archived_review_paths("Alpha")
    finally:
        engine.close()


def test_review_semantic_and_hybrid_global_ranking(sample):
    engine,client,src,_=sample
    post(client,"confirm",approve(client))
    def top(query,mode):
        result=client.post("/api/search",json={"kb":"primary","project":"Alpha","mode":mode,
                           "query":query,"top_k":1,"rerank":False})
        assert result.is_success,result.text
        return result.json()["hits"][0]
    for mode in ("semantic","hybrid","keyword"):
        assert top("供水管线施工公示，详见附件。",mode)["relative_path"]=="报告.txt"
        assert top("青河村",mode)["relative_path"]==src.name


def test_review_phrase_across_boundary_and_existing_index_upgrade(sample):
    engine, client, src, _=sample
    phrase="乡村协商治理"
    src.write_text("前"*47+phrase+"后"*73,encoding="utf8")
    config=replace(engine.config,primary_chunking=ChunkingConfig(50,12))
    engine.config=config
    scope=dict(project="Alpha",rel_path=src.name)
    scope.update(version=post(client,"open",scope)["version"])
    post(client,"confirm",scope)
    index=ReviewIndex(engine,ReviewCore(engine))
    try:
        rec=index.store.get_indexed_documents()[str(src.resolve())]
        assert rec["chunk_count"]==3
        index.store.update_document_mtime(str(src.resolve()),src.stat().st_mtime,"old-layout")
        hits=search(client,phrase)
        assert len(hits)==1 and hits[0]["segment_id"]=="S000001"
        assert phrase in hits[0]["content"]
        assert index.store.get_indexed_documents()[str(src.resolve())]["source_stamp"]!="old-layout"
    finally:
        index.close()


def test_unselected_projects_never_contribute_gaps(studio,monkeypatch):
    from paper_rag import gap_diagnosis
    engine,client,service=studio
    for name in ("Alpha","Beta","Empty"):
        root=engine.config.primary_dir/name
        root.mkdir(exist_ok=True)
        if name!="Empty":
            (root/"sample.txt").write_text("合成正文",encoding="utf8")
        engine.studio_store.add_gap(kb="primary",project=name,title=f"缺口-{name}",sub_kb=f"领域-{name}")
    body={"kb":"all"}
    plan=preview(client,body)
    assert set(plan["projects"])=={"Alpha","Beta"} and plan["gap_count"]==2
    wait(client,submit(client,body,plan))
    assert "缺口-Alpha" in service.calls[0] and "Empty" not in service.calls[0]
    monkeypatch.setattr(gap_diagnosis,"MAX_INVENTORY_CHARS_PER_KB",60)
    quick={"kb":"all","mode":"quick"}
    plan=preview(client,quick)
    assert plan["projects"]==["Alpha"] and plan["gap_count"]==1
    wait(client,submit(client,quick,plan))
    assert "缺口-Alpha" in service.calls[-1] and "Beta" not in service.calls[-1]


@pytest.mark.parametrize("many,remount",[(False,False),(True,False),(False,True)])
def test_removed_project_drops_inflight_reply(studio,tmp_path,many,remount):
    engine,client,service=studio
    root=tmp_path/"external"
    root.mkdir()
    add_mounted_primary_project(engine.config.config_path,"Remote",root)
    for i in range(50 if many else 1):
        rel=f"记录{i}.txt"
        (root/rel).write_text("合成正文",encoding="utf8")
        engine.studio_store.upsert_annotation(kb="primary",project="Remote",relative_path=rel,ai_summary="文"*650)
    scope={"kb":"primary","project":"Remote"}
    plan=preview(client,scope)
    assert (plan["requests"]>1)==many
    service.wait.clear()
    try:
        job=submit(client,scope,plan)
        for _ in range(200):
            if service.calls:break
            time.sleep(.01)
        assert service.calls
        assert client.post("/api/project/delete",json={"project":"Remote"}).is_success
        if remount:
            add_mounted_primary_project(engine.config.config_path,"Remote",root)
    finally:
        service.wait.set()
    for _ in range(300):
        recent=client.get("/api/tasks").json()["recent"]
        done=next((t for t in recent if t["task_id"]==job),None)
        if done:break
        time.sleep(.01)
    assert done and done["status"]=="error" and len(service.calls)==1
    assert all(not engine.studio_store.get_latest_ai_report(**scope,pending=p) for p in (False,True))
    assert (root/"记录0.txt").exists()
