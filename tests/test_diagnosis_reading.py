"""Scope, consent, resumable diagnosis, and citation windows on synthetic libraries."""
import json
import sqlite3
import time
from threading import Event

import pymupdf
import pytest
from docx import Document
from starlette.testclient import TestClient

from paper_rag.config import add_mounted_primary_project, load_config, set_llm_config
from paper_rag.gap_diagnosis import _merges
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.llm_client import ModelServiceError
from paper_rag.studio_db import StudioStore
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import DeterministicTestEmbedder, DeterministicTestReranker, _write_test_config

API = "/api/ai/analyze-gaps"


class Service:
    def __init__(self):
        self.calls = []
        self.fail = set()
        self.wait = Event()
        self.wait.set()

    def __call__(self, **kw):
        self.calls.append(kw["messages"][1]["content"])
        assert self.wait.wait(5)
        if len(self.calls) in self.fail:
            raise ModelServiceError("服务繁忙", "请稍后重试。")
        return json.dumps({"writing_advice": f"建议{len(self.calls)}", "gaps": [
            {"kb": "primary", "title": "补访水管员", "project": code, "sub_kb": "访谈"}
            for code in ["P1", "P1", "P2"]
        ]})


@pytest.fixture
def studio(tmp_path):
    path = _write_test_config(tmp_path)
    set_llm_config(path, provider="openai_compatible", api_key="dummy-secret",
                   base_url="https://example.test/v1", model="test-model")
    engine = DualKnowledgeEngine(load_config(path), embedder=DeterministicTestEmbedder(),
                                 reranker=DeterministicTestReranker())
    service = Service()
    try:
        with TestClient(create_app(engine=engine, llm_transport_override=service)) as client:
            yield engine, client, service
    finally:
        engine.close()


def fill(engine):
    for project, count in [("Alpha", 90), ("Beta", 24)]:
        for i in range(count):
            sub = "访谈/补访" if i % 2 else "访谈"
            rel = f"{sub}/记录-{project}-{i:03}.txt"
            path = engine.config.primary_dir / project / rel
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text("原件全文绝不发送", encoding="utf-8")
            engine.studio_store.upsert_annotation(
                kb="primary", project=project, relative_path=rel,
                ai_summary="已有摘要" + ("水费征收" if i == count-1 else "") + "文"*290,
                note="私人手记", tags=["访谈"],
            )
    (engine.config.theory_dir / "未归类.txt").write_text("勿发送原文", encoding="utf-8")


def preview(client, body):
    response = client.post(API + "/preview", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def submit(client, body, plan):
    response = client.post(API, json={**body, "ticket": plan["ticket"], "confirmed": True})
    assert response.status_code == 202, response.text
    return response.json()["task_id"]


def wait(client, job, body=None, state="done"):
    for _ in range(300):
        info = client.get("/api/ai/latest-report", params={**(body or {}), "task_id": job}).json()
        if info["task"]["status"] != "running":
            assert info["task"]["status"] == state, info
            return info
        time.sleep(.02)
    pytest.fail("diagnosis did not finish")


def test_full_coverage_and_permission(studio):
    engine, client, service = studio
    fill(engine)
    body = {"kb": "all", "research_topic": "水费征收"}
    plan = preview(client, body)
    assert (plan["primary"], plan["theory"], plan["summary_count"]) == (114, 1, 114)
    assert plan["requests"] == plan["batches"] + 1 and plan["batches"] > 1
    assert not service.calls and "dummy-secret" not in str(plan)
    assert client.post(API, json=body).status_code == 400
    assert not service.calls
    job = submit(client, body, plan)
    info = wait(client, job)
    assert info["pending"] is None
    report = info["report"]
    assert report["coverage"]["completed"] == 115 and report["coverage"]["unfinished"] == 0
    assert len(service.calls) == plan["requests"]
    assert [g["project"] for g in report["gaps"]] == ["Alpha", "Beta"]
    data = "\n".join(service.calls)
    assert "私人手记" not in data and "原件全文绝不发送" not in data
    assert data.count("已有摘要") >= 114 and "未归类.txt" not in data
    for p, count in [("Alpha", 90), ("Beta", 24)]:
        for i in range(count):
            assert data.count(f"记录-{p}-{i:03}") == 1
    assert client.post(API, json={**body, "ticket": plan["ticket"], "confirmed": True}).status_code == 400
    assert client.post("/api/gaps", json={"kb": "primary", "project": "gone", "suggestion_id": "77-1",
                      "title": "建议", "source": "ai"}).status_code == 400


def test_sampling_scope_and_changed_consent(studio):
    engine, client, service = studio
    fill(engine)
    body = {"mode": "quick", "research_topic": "水费征收"}
    plan = preview(client, body)
    assert plan["requests"] == 1 and plan["selected"] < 115
    assert plan["selected_projects"] == 2
    wait(client, submit(client, body, plan))
    assert len(service.calls) == 1
    assert all(k in service.calls[0] for k in ["补访", "记录-Alpha-089", "记录-Beta-023", "未归类"])
    plan = preview(client, body)
    assert client.post(API, json={**body, "ticket": plan["ticket"], "confirmed": True,
                                  "notes": True}).status_code == 400
    assert len(service.calls) == 1
    body = dict(kb="primary", project="Beta", sub_kb="访谈", notes=True, summaries=False)
    plan = preview(client, body)
    assert plan["requests"] == 1 and plan["note_count"] == 24
    wait(client, submit(client, body, plan), body)
    assert "私人手记" in service.calls[-1] and "已有摘要" not in service.calls[-1]
    assert "Alpha" not in service.calls[-1]
    body = dict(kb="primary", project="Beta", sub_kb="__root__")
    assert client.post(API + "/preview", json=body).status_code == 400
    (engine.config.primary_dir / "Beta" / "单份.txt").write_text("内容", encoding="utf-8")
    plan = preview(client, body)
    assert plan["primary"] == 1
    (engine.config.primary_dir / "Beta" / "多份.txt").write_text("内容", encoding="utf-8")
    assert client.post(API, json={**body, "ticket": plan["ticket"], "confirmed": True}).status_code == 400
    wait(client, submit(client, body, preview(client, body)), body)
    assert "记录-Beta" not in service.calls[-1] and "单份" in service.calls[-1]


@pytest.mark.parametrize("when", ["second", "merge", "stop"])
def test_checkpoint_and_retry(studio, when):
    engine, client, service = studio
    fill(engine)
    engine.studio_store.save_ai_report(writing_advice="上次报告")
    plan = preview(client, {})
    if when == "stop":
        service.wait.clear()
    else:
        service.fail.add(2 if when == "second" else plan["requests"])
    job = submit(client, {}, plan)
    if when == "stop":
        for _ in range(100):
            if service.calls:
                break
            time.sleep(.01)
        assert client.post(f"{API}/{job}/cancel").is_success
        service.wait.set()
    info = wait(client, job, state="error")
    assert info["report"]["writing_advice"] == "上次报告"
    pending = info["pending"]
    assert pending["coverage"]["completed"] > 0 and pending["analyses"][0] == "建议1"
    assert "fingerprint" not in pending["coverage"]
    if when == "stop":
        assert len(service.calls) == 1
    retry = {"retry_id": pending["id"]}
    n = len(service.calls)
    remaining = preview(client, retry)
    assert remaining["requests"] == (1 if when == "merge" else plan["requests"]-1)
    assert len(service.calls) == n
    resolved = wait(client, submit(client, retry, remaining))
    assert resolved["pending"] is None
    assert len(service.calls) == n + remaining["requests"]
    assert resolved["report"]["coverage"]["completed"] == 115
    assert service.calls.count(service.calls[0]) == 1


def test_large_summary_tree():
    for count in [1, 2, 8, 9, 65, 123, 1000]:
        combined = {i: [i] for i in range(count)}
        for target, sources in _merges(count):
            assert 2 <= len(sources) <= 8
            combined[target] = [leaf for source in sources for leaf in combined.pop(source)]
        assert list(combined.values()) == [list(range(count))]


def test_upgrade_legacy_report(tmp_path):
    path = tmp_path / "studio.db"
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE ai_reports(id INTEGER PRIMARY KEY, report_type TEXT, kb TEXT,
                    project TEXT, sub_kb TEXT, research_topic TEXT, model TEXT, writing_advice TEXT,
                    gaps_json TEXT, created_at TEXT)""")
        db.execute("INSERT INTO ai_reports VALUES(1,'gap_and_advice','all','','','选题','M','建议','[]','时间')")
    for _ in range(2):
        store = StudioStore(path)
        before = store.get_latest_ai_report()
        assert before["writing_advice"] == "建议" and before["coverage"] == {}
        store.close()


def hit_params(client, phrase, kb="theory", project=""):
    matches = client.post("/api/search", json={
        "kb": kb, "project": project, "exact_phrase": phrase, "query": "", "mode": "keyword",
    }).json()["hits"]
    assert matches
    h = matches[-1]
    return dict(kb=kb, project=project, rel_path=h["relative_path"], doc_id=h["doc_id"],
                chunk_id=h["chunk_id"], chunk_index=h["chunk_index"])


def test_long_transcript_and_external_revision(studio, tmp_path):
    engine, client, _ = studio
    external = tmp_path / "田野"
    external.mkdir()
    add_mounted_primary_project(engine.config.config_path, "External", external)
    src = external / "原始逐字稿.txt"
    intro = "访谈员：这个话题之前聊过吗？\n受访者：重复回答。\n\n"
    payload = (intro + "其他主题。\n" * 23000 + "访谈员：第二次提问。\n受访者：重复回答。\n"
               + "访谈员：问到这里了。\n" + "后续对话。\n"*700)
    src.write_bytes(payload.encode("utf-8-sig"))
    assert not engine.sync_primary().errors
    params = hit_params(client, "第二次提问", "primary", "External")
    assert params["chunk_index"] > 30
    def get(**kwargs):
        return client.get("/api/file/preview", params={**params, **kwargs})
    opened = get().json()
    assert opened["read_only"] and not opened["preview_text"]
    focus = opened["focus"]
    assert "第二次提问" in focus["text"] and "之前聊过吗" not in focus["text"]
    assert focus["earlier"] and focus["later"]
    assert len(get(offset=-1).json()["focus"]["before"]) > 0
    assert len(get(offset=1).json()["focus"]["after"]) > 0
    assert src.read_bytes() == payload.encode("utf-8-sig")
    assert not get(chunk_id=1).is_success
    assert not get(doc_id=100).is_success
    src.write_bytes(payload.replace("第二次", "第三次").encode("utf-8-sig"))
    assert "同步" in get(offset=0).json()["user_message"]
    assert not engine.sync_primary().errors
    assert not get().is_success
    src.rename(src.with_name("新名称.txt"))
    assert "同步" in get().json()["user_message"]


@pytest.mark.parametrize("suffix", [".docx", ".md", ".txt", ".snapshot.md", ".oxr.md", ".ocr.md"])
def test_reading_location(studio, suffix):
    engine, client, _ = studio
    target = engine.config.theory_dir / ("摘录" + suffix)
    if suffix == ".docx":
        doc = Document()
        doc.add_paragraph("前文介绍。" * 65)
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "政策补贴，计量单位。"
        doc.add_paragraph("后文讨论。" * 65)
        doc.save(target)
    else:
        target.write_text("前文介绍。\n\n## [原书页码 p.201-203 | PDF p.1-3]\n\n"
                          "政策补贴，计量单位。\n\n后文讨论。", encoding="utf-8")
    assert not engine.sync_theory().errors
    params = hit_params(client, "政策补贴")
    focus = client.get("/api/file/preview", params=params).json()["focus"]
    assert "政策补贴，计量单位。" in focus["text"]
    assert focus["location"]
    if suffix == ".docx":
        assert "¶" in focus["location"] and "前文" in focus["before"] and "后文" in focus["after"]
    if suffix in (".oxr.md", ".ocr.md"):
        assert "批次范围" in focus["location"]
        assert (focus["page"], focus["end_page"]) == (1, 3)


def test_cross_page_pdf(studio):
    engine, client, _ = studio
    path = engine.config.theory_dir / "article.pdf"
    with pymupdf.open() as pdf:
        for text in ["Beginning of the chapter. Introductory content.",
                     "Second page includes verification details."]:
            pdf.new_page().insert_text((54, 60), text)
        pdf.save(path)
    assert not engine.sync_theory().errors
    params = hit_params(client, "verification")
    doc = client.get("/api/file/preview", params=params).json()
    assert doc["preview_kind"] == "pdf"
    focus = doc["focus"]
    assert "verification" in focus["text"] and focus["end_page"] == 2
    assert any(p["page"] == 2 and "verification" in p["text"] for p in focus["page_spans"])


def test_repeated_match_near_end_of_long_split_block(studio):
    engine, client, _ = studio
    src = engine.config.theory_dir / "重复.txt"
    src.write_text("共同短语。第一处。\n" + "长材料。\n"*800 + "共同短语。后来补记。", encoding="utf-8")
    assert not engine.sync_theory().errors
    params = hit_params(client, "后来补记")
    focus = client.get("/api/file/preview", params=params).json()["focus"]
    assert "后来补记" in focus["text"] and "第一处" not in focus["before"]
    assert "L802" in focus["location"] and focus["earlier"]
