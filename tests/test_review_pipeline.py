"""Studio integration and reproducible, synthetic review quality checks. No personal data."""
import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest
from docx import Document
from starlette.testclient import TestClient

from paper_rag.config import load_config, set_llm_config
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.review_core import ReviewCore
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import DeterministicTestEmbedder, DeterministicTestReranker, _write_test_config


def make_engine(path):
    return DualKnowledgeEngine(load_config(path), embedder=DeterministicTestEmbedder(),
                               reranker=DeterministicTestReranker())


@pytest.fixture
def sample(tmp_path):
    config = _write_test_config(tmp_path)
    set_llm_config(config, provider="openai_compatible", model="synthetic", api_key="dummy",
                   base_url="https://example.test/v1")
    engine = make_engine(config)
    sent = []

    def model(**request):
        sent.append(request["messages"][-1]["content"])
        return "模拟摘要"

    root = engine.config.primary_dir / "Alpha"
    root.mkdir()
    secret = engine.config.primary_dir / "Beta"
    secret.mkdir()
    (secret / "对照.txt").write_text("供水管线不能串入其他项目", encoding="utf-8")
    (engine.config.theory_dir / "政策.md").write_text("# 供水管线\n\n供水管线项目二期。", encoding="utf-8")
    source = root / "甲.txt"
    source.write_text("说话人 1 00:03:21\n村名是什么？\n说话人 2 00:03:35\n我记得原来叫青何村，嗯，不太确定。",
                      encoding="utf-8")
    (root / "报告.txt").write_text("供水管线施工公示，详见附件。", encoding="utf-8")
    assert not engine.sync_primary().errors and not engine.sync_theory().errors
    try:
        with TestClient(create_app(engine=engine, llm_transport_override=model)) as client:
            yield engine, client, source, sent
    finally:
        engine.close()


def post(client, action, data):
    response = client.post("/api/review/" + action, json=data)
    assert response.is_success, (action, response.text[:200])
    return response.json()


def approve(client, title="青河村"):
    data = {"project": "Alpha", "rel_path": "甲.txt"}
    opened = post(client, "open", data)
    data["version"] = opened["version"]
    seg = opened["segments"][1]
    assert seg["start"] == 215 and seg["speaker"] == "说话人 2"
    post(client, "propose", dict(data, segment_id=seg["id"], type="entity", original="青何村",
                                   suggestion=title, target="corrected"))
    item = post(client, "open", data)["proposals"][0]
    post(client, "decide", dict(data, id=item["id"], status="approved"))
    return data


def search(client, q, edition="confirmed", mode="keyword"):
    body = {"kb": "primary", "project": "Alpha", "query": q, "mode": mode, "edition": edition,
            "rerank": False}
    if mode == "keyword":
        body["exact_phrase"] = q
    response = client.post("/api/search", json=body)
    assert response.is_success, response.text[:200]
    return response.json()["hits"]


def test_confirmed_search_unmodified_mcp_summary_and_revoke(sample):
    engine, client, src, sent = sample
    initial = src.read_bytes()
    data = approve(client)
    assert not search(client, "青河村")
    post(client, "confirm", data)
    assert not search(client, "青何村")
    assert search(client, "青何村", "original")
    assert engine.search_primary("", project="Alpha", exact_phrase="青何村")
    assert not engine.search_primary("", project="Alpha", exact_phrase="青河村")
    hits = search(client, "青河村")
    assert hits and all(h["review_version"] for h in hits)
    assert any(h["review_version"] for h in search(client, "青河村", mode="semantic"))
    h = hits[0]
    params = dict(kb="primary", project="Alpha", rel_path="甲.txt",
                  **{k: h[k] for k in ("chunk_id", "doc_id", "chunk_index", "review_version")})
    focus = client.get("/api/file/preview", params=params).json()["focus"]
    assert "青河村" in focus["text"] and "青何村" in focus["original"]
    assert "00:03:35" in focus["location"] and "村名" in focus["before"]
    assert client.post("/api/ai/summarize-doc", json=dict(data, kb="primary", confirm_primary=True)).is_success
    assert "青河村" in sent[-1] and "青何村" not in sent[-1]
    assert not engine.sync_primary(force_reindex=True).errors
    assert search(client, "青河村")[0]["review_version"] == h["review_version"]
    post(client, "unconfirm", data)
    assert not search(client, "青河村")
    assert search(client, "青何村") and src.read_bytes() == initial
    assert not client.get("/api/file/preview", params=params).is_success


def test_stale_edition_and_project_isolation(sample):
    engine, client, src, _ = sample
    data = approve(client)
    state = post(client, "open", data)
    hits = post(client, "evidence", dict(data, segment_id=state["segments"][0]["id"], query="供水管线"))["hits"]
    assert {h["kb"] for h in hits} == {"theory", "primary"}
    assert all(h["project"] in {"", "Alpha"} for h in hits)
    assert not client.post("/api/review/open", json=dict(data, project="Beta")).is_success
    assert not client.post("/api/review/bridge", json={}, headers={"Origin": "http://testserver"}).is_success
    assert not client.post("/api/review/confirm", json=data, headers={"Origin": "https://evil.invalid"}).is_success
    post(client, "confirm", data)
    src.write_text("说话人 2 00:01:22\n新的稿件。", encoding="utf-8")
    assert not search(client, "青河村") and not search(client, "青何村")
    assert post(client, "open", data)["stale"]
    assert not client.post("/api/ai/summarize-doc", json=dict(data, kb="primary", confirm_primary=True)).is_success
    assert not engine.sync_primary().errors
    restored = search(client, "新的稿件")
    assert len(restored) == 1 and restored[0]["review_stale"] and not restored[0]["review_version"]
    assert not search(client, "青河村") and not search(client, "青何村")
    assert not client.post("/api/ai/summarize-doc", json=dict(data, kb="primary", confirm_primary=True)).is_success
    assert not client.post("/api/search", json=dict(kb="primary", query="新的稿件", tag="未匹配")).json()["hits"]
    post(client, "rebase", data)
    updated = post(client, "open", data)
    post(client, "confirm", dict(data, version=updated["version"]))
    hit = search(client, "新的稿件")[0]
    assert hit["review_version"] and not hit["review_stale"]


def test_resynced_replacement_mixed_with_confirmed_and_changed_again(sample):
    engine, client, src, _ = sample
    post(client, "confirm", approve(client))
    other = dict(project="Alpha", rel_path="报告.txt")
    post(client, "confirm", dict(other, version=post(client, "open", other)["version"]))
    src.write_text("受访者：供水管线的新进度。", encoding="utf8")
    assert not engine.sync_primary().errors
    hits = search(client, "供水管线")
    assert {(h["relative_path"], bool(h["review_version"]), h["review_stale"]) for h in hits} == {
        ("甲.txt", False, True), ("报告.txt", True, False)}
    assert any(h["review_stale"] for h in search(client, "供水管线", mode="semantic"))
    src.write_text("受访者：再次更新。", encoding="utf8")
    assert not search(client, "新进度")
    src.unlink()
    assert not search(client, "新进度")


def test_project_export_move_and_trash(sample, tmp_path):
    engine, client, src, _ = sample
    data = approve(client)
    post(client, "confirm", data)
    with zipfile.ZipFile(io.BytesIO(client.post("/api/review/project_export", json=data).content)) as z:
        assert z.testzip() is None
        assert "青河村" in z.read(next(n for n in z.namelist() if n.endswith("/corrected.md"))).decode()
        assert json.loads(z.read("项目清单.json"))["project"] == "Alpha"
    response = client.post("/api/file/move", json=dict(data, kb="primary", target_sub_kb="访谈"))
    assert response.is_success
    assert search(client, "青河村")[0]["relative_path"] == "访谈/甲.txt"
    assert not src.exists()


# The following synthetic examples have explicit expected edits and protected
# counterexamples. Measure the detector, never claim a human or LLM score.
GOLD = [
    ("青何村", "青河村"), ("河源正", "河源镇"), ("李书纪", "李书记"),
    ("片区话", "片区化"), ("清泉向", "清泉乡"), ("防讯办", "防汛办"),
    ("柳提村", "柳堤村"), ("新强社区", "新桥社区"), ("合作设", "合作社"),
    ("便民服物站", "便民服务站"), ("董市会", "董事会"), ("乔头村", "桥头村"),
    ("村名理事会", "村民理事会"), ("东和片区", "东河片区"),
    ("林业占", "林业站"), ("马主认", "马主任"), ("新和水库", "新河水库"),
]
PROTECTED = [
    "嗯。", "对。", "不，不是这样。", "（沉默）我记不清了。",
    "我原来以为是二〇一八，哎，不对，应该是一九年吧。",
    "有人说是三四年，也有人说只有一年。", "（笑）这不是我说的。",
    "没有，两三户人家。", "我没说他们都同意。", "〔两人同时回答〕",
]


def test_synthetic_review_quality_30_files(tmp_path):
    engine = make_engine(_write_test_config(tmp_path))
    core = ReviewCore(engine)
    project = "模拟资料"
    root = engine.config.primary_dir / project
    root.mkdir()
    try:
        for alias, canonical in GOLD:
            core.handle("term_add", dict(project=project, alias=alias, canonical=canonical, kind="专名"))
        correct = predicted = chars = total = 0
        for i in range(30):
            path = root / (f"样本{i:02}" + (".txt", ".md", ".docx")[i % 3])
            lines = []
            for k, (alias, canonical) in enumerate(GOLD):
                lines.extend([
                    f"说话人 1 00:{k:02}:01", f"第{i+1}次访谈，您刚才提到{alias}，当时是怎么商量的？",
                    f"说话人 2 00:{k:02}:10", PROTECTED[(k+i) % len(PROTECTED)],
                    f"受访者：{canonical}的情况还得问当时在场的人。"
                    + ("我们当时讨论的是水利设施、田间道路的维护安排。先到现场查看，"
                       "再通知小组，具体什么时候开会，大家意见没有完全一致，有人提出了别的办法。")*3,
                ])
            chars += sum(map(len, lines))
            if path.suffix == ".docx":
                d = Document()
                for line in lines:
                    d.add_paragraph(line)
                d.save(path)
            else:
                path.write_text("\n".join(lines), encoding="utf-8")
            before = hashlib.sha256(path.read_bytes()).hexdigest()
            scope = dict(project=project, rel_path=path.name)
            state = core.handle("open", scope)
            scope["version"] = state["version"]
            core.handle("scan", scope)
            assert core.handle("scan", scope)["added"] == 0
            scanned = core.handle("open", scope)
            seen = {(r["segment_id"], r["original"], r["suggestion"]) for r in scanned["proposals"]
                    if r["type"] == "entity"}
            expected = {(s["id"], alias, canonical) for s in state["segments"] for alias, canonical in GOLD
                        if alias in s["original"]}
            assert len(expected) == len(GOLD)
            total += len(expected)
            correct += len(seen & expected)
            predicted += len(seen)
            assert all(s["original"] == s["corrected"] == s["readable"] for s in scanned["segments"])
            assert all(p["status"] == "pending" for p in scanned["proposals"])
            assert before == hashlib.sha256(path.read_bytes()).hexdigest()
        print(f"SYNTHETIC 30 files, {chars} characters, {correct}/{total} matched; {predicted} proposed")
        assert chars >= 100000 and total >= 500
        assert correct/total >= .95 and correct/predicted >= .9
    finally:
        engine.close()


def test_policy_scan_original_page_and_stale_parent(sample):
    import pymupdf
    engine, client, src, _ = sample
    folder = src.parent / "03_政策与档案"
    folder.mkdir()
    pdf = folder / "村志.pdf"
    with pymupdf.open() as doc:
        for _ in range(3):
            doc.new_page()
        doc.save(pdf)
    pdf.with_suffix(".oxr.md").write_text(
        "# 村志\n\n## [原书页码 p.32 | PDF p.2]\n\n渡口管护规程公布施行。", encoding="utf8")
    assert not engine.sync_primary().errors
    project = {"project":"Alpha"}
    assert post(client,"list",project)["policy_count"] == 1
    req = dict(**project, rel_path=src.name)
    state = post(client,"open",req)
    req.update(version=state["version"], segment_id=state["segments"][0]["id"], query="渡口管护规程")
    hit = post(client,"evidence",req)["hits"][0]
    assert hit["authoritative"] and hit["scan_pdf"]=="03_政策与档案/村志.pdf"
    preview = client.get("/api/file/preview", params={
        k:hit[k] for k in ("kb","project","rel_path","doc_id","chunk_id","chunk_index")})
    assert preview.json()["focus"]["page"] == 2
    pdf.write_bytes(b"changed scan")
    assert not any(h.get("authoritative") for h in post(client,"evidence",req)["hits"])
