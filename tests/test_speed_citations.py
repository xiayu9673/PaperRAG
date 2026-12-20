"""Cross-platform checks for progressive ranking, offline page reuse and quote-level provenance."""
import asyncio
import json
from dataclasses import replace
from threading import Event

import pymupdf
import pytest
from starlette.testclient import TestClient

from paper_rag import mcp_server
from paper_rag.config import add_mounted_primary_project, load_config
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.ranking import SearchStopped, recall_size
from paper_rag.reranker import DEFAULT_RERANKER_MODEL
from paper_rag.scan_pages import PageCache
from paper_rag.store import SearchHit
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import DeterministicTestEmbedder, DeterministicTestReranker, _write_test_config


def engine_for(path):
    return DualKnowledgeEngine(load_config(path), embedder=DeterministicTestEmbedder(),
                               reranker=DeterministicTestReranker())


@pytest.fixture()
def engine(tmp_path):
    service = engine_for(_write_test_config(tmp_path))
    try:
        yield service
    finally:
        service.close()


def test_shared_vector_preview_fresh_recall_and_score_memo(engine, monkeypatch):
    theory = engine.config.theory_dir / "工程.md"
    theory.write_text("东鄱水利工程款分两年支付", encoding="utf8")
    folder = engine.config.primary_dir / "项目"
    folder.mkdir(exist_ok=True)
    interview = folder / "工程.txt"
    interview.write_text("东鄱水利工程款已支付", encoding="utf8")
    assert not engine.sync_theory().errors and not engine.sync_primary().errors
    encoded = []
    real = engine.embedder.embed_query

    def count(q):
        encoded.append(q)
        return real(q)

    monkeypatch.setattr(engine.embedder, "embed_query", count)
    opts = dict(kb="all", query="东鄱水利", top_k=6, rerank=True)
    with TestClient(create_app(engine=engine)) as client:
        response = client.post("/api/search", json=dict(opts, progressive=True))
        assert response.headers["content-type"].startswith("application/x-ndjson")
        preview, final = map(json.loads, response.text.splitlines())
        assert preview["phase"] == "preview" and not preview["reranked"]
        assert final["phase"] == "final" and final["reranked"]
        assert {h["kb"] for h in final["hits"]} == {"theory", "primary"}
        assert all(h["rerank_score"] is None for h in preview["hits"])
        assert final["timing_ms"]["cached_scores"] == 0
        repeat = client.post("/api/search", json=opts).json()
        assert repeat["hits"] == final["hits"] and repeat["timing_ms"]["cached_scores"] == 2
        assert encoded == [opts["query"]]
        theory.write_text("东鄱水利工程款分三年支付", encoding="utf8")
        assert not engine.sync_theory().errors
        changed = client.post("/api/search", json=opts).json()
        assert changed["timing_ms"]["cached_scores"] == 1
        assert "分三年" in str(changed["hits"]) and "分两年" not in str(changed["hits"])
        scoped = client.post("/api/search", json=dict(opts, project="其他")).json()
        assert all(h["kb"] == "theory" for h in scoped["hits"])
        plain = client.post("/api/search", json=dict(opts, progressive=True, rerank=False)).json()
        assert not plain["reranked"]


def _hits(count):
    base = SearchHit("theory", 1, 1, 0, "", "", "", "", "", "", "", "", "",
                     "资料" * 280, 1, None, None, None)
    return [replace(base, doc_id=i, content=base.content+str(i), score=1/(i+1)) for i in range(count)]


@pytest.mark.parametrize("mode", ["semantic", "hybrid", "keyword"])
def test_tail_evidence_not_pruned_or_cropped(engine, monkeypatch, mode):
    hits = _hits(30)
    for hit in hits:
        hit.content = "水利工程，项目资金。" + hit.content
    hits[25].content += "当年的钱是村里先出的。"
    hits[-1].content += "财政补助未能及时拨付。"
    seen = []

    def score(q, texts):
        seen.extend(texts)
        return [0.95 if "先出的" in text else 0.9 if "拨付" in text else 0.1 for text in texts]

    monkeypatch.setattr(engine.reranker, "score", score)
    ranked = engine._apply_rerank("水利工程的项目资金", hits, 10, mode=mode)
    assert [h.doc_id for h in ranked[:2]] == [25, 29]
    assert seen == [h.content for h in hits]
    assert recall_size(6, 3) >= 26 and recall_size(8, 3) >= 26 and recall_size(50, 3) == 50


def test_batch_order_invalidates_context_dependent_scores(engine, monkeypatch):
    hits = _hits(30)
    calls = []

    def score(q, texts):
        calls.append(texts)
        return [i/10 for i in range(len(texts))]

    monkeypatch.setattr(engine.reranker, "score", score)
    for order in (hits, hits, [hits[1], hits[0], *hits[2:]]):
        engine._apply_rerank("资金", order, 10)
    assert [len(c) for c in calls] == [8, 8, 8, 6, 8]
    assert hits[0].rerank_score == 0.1 and hits[1].rerank_score == 0
    stats = {}
    engine._apply_rerank("资金", [replace(hits[0], review_version="new"), *hits[1:]], 10, stats=stats)
    assert stats["cached_scores"] == 22


def test_cancel_between_native_batches(engine, monkeypatch):
    cancelled, batches = Event(), []

    def score(q, texts):
        batches.append(texts)
        cancelled.set()
        return [0.4] * len(texts)

    monkeypatch.setattr(engine.reranker, "score", score)
    with pytest.raises(SearchStopped):
        engine._apply_rerank("工程款", _hits(30), 10, cancelled=cancelled)
    assert len(batches) == 1 and len(batches[0]) == 8


def test_weak_matches_expand_only_within_authorized_scope(engine, monkeypatch):
    for project in ("甲", "乙"):
        directory = engine.config.primary_dir / project
        directory.mkdir(exist_ok=True)
        for i in range(54):
            text = f"试验项目记录，水利工程材料 {project} 第{i}条"
            (directory/f"{i}.txt").write_text(text, encoding="utf8")
    assert not engine.sync_primary().errors
    monkeypatch.setattr(engine.reranker, "model_name", DEFAULT_RERANKER_MODEL)
    seen = []

    def score(q, texts):
        seen.extend(texts)
        return [0.1] * (len(texts)-1) + [0.99 if len(seen) > 30 else 0.2]

    monkeypatch.setattr(engine.reranker, "score", score)
    stats = {}
    hits = engine.search_primary("试验项目", project="甲", top_k=10, rerank=True, timing_out=stats)
    assert stats["expanded_candidates"] == 20 and stats["rerank_candidates"] == 50
    assert len(set(seen)) == 50 and all("甲" in text and "乙" not in text for text in seen)
    assert hits[0].content in seen[30:]
    seen.clear()
    monkeypatch.setattr(engine.reranker, "score", lambda q, texts: [0.99] * len(texts))
    engine.search_primary("水利工程", top_k=10, rerank=True, timing_out=stats)
    assert stats["rerank_candidates"] == 30 and stats["expanded_candidates"] == 0


def _pdf(path, pages=3, revision="1"):
    with pymupdf.open() as f:
        for _ in range(pages):
            f.new_page()
        f.set_metadata({"subject": revision})
        f.save(path)


def test_persistent_scan_reuse_partial_clear_change_and_unmount(tmp_path):
    path = _write_test_config(tmp_path)
    root = tmp_path / "external"
    root.mkdir()
    add_mounted_primary_project(path, "志书", root)
    pdf = root / "册.pdf"
    _pdf(pdf)
    original = pdf.read_bytes()
    requests = []

    def ocr(images):
        requests.extend(p.name for p in images)
        return ["地方志水渠档案" if p.name == "page_0002.png" else "其他资料" for p in images]

    args = dict(kb="primary", project="志书", rel_path=pdf.name, page_start=1, page_end=2, phrase="水渠档案")
    url, settings = "/api/file/locate-page", "/api/settings/scan-cache"
    first = engine_for(path)
    try:
        with TestClient(create_app(engine=first, local_ocr_override=ocr)) as client:
            assert client.post(url, json=args).json()["page"] == 2
            assert len(requests) == 2
    finally:
        first.close()
    second = engine_for(path)
    try:
        with TestClient(create_app(engine=second, local_ocr_override=ocr)) as client:
            assert client.post(url, json=args).json()["cached"] and len(requests) == 2
            assert not client.post(url, json=dict(args, page_end=3)).json()["cached"]
            assert requests[-1] == "page_0003.png" and len(requests) == 3
            assert client.get(settings).json()["pages"] == 3
            assert pdf.read_bytes() == original and list(root.iterdir()) == [pdf]
            assert client.post(settings, json={}).status_code == 400
            _pdf(pdf, revision="2")
            assert not client.post(url, json=args).json()["cached"] and len(requests) == 5
            assert client.get(settings).json()["pages"] == 2
            late = PageCache(second.studio_store, "primary", "志书", pdf.name)
            late.load(pdf, 1, 2, 150, "custom")
            assert client.post(settings, json={"clear": True}).json()["pages"] == 0
            late.save({2: "迟到的结果"})
            assert client.get(settings).json()["pages"] == 0
            assert not client.post(url, json=args).json()["cached"]
            second.studio_store.delete_project_references("志书")
            assert client.get(settings).json()["pages"] == 0
    finally:
        second.close()


@pytest.mark.parametrize("kb,kind", [("primary", "ocr"), ("theory", "oxr")])
def test_checked_quotations_are_scoped_revocable_fresh_and_mcp_visible(tmp_path, kb, kind, monkeypatch):
    config = _write_test_config(tmp_path)
    project = "田野" if kb == "primary" else ""
    root = tmp_path / "志书目录"
    if project:
        root.mkdir()
        add_mounted_primary_project(config, project, root)
    service = engine_for(config)
    if not project:
        root = service.config.theory_dir
    pdf = root / "志书.pdf"
    _pdf(pdf)
    sidecar = pdf.with_suffix(f".{kind}.md")
    sidecar.write_text("## [原书页码 p.30-32 | PDF p.1-3]\n\n水渠档案记载。修渠计划通过。另一页写有水渠档案。", encoding="utf8")
    before = pdf.read_bytes(), sidecar.read_bytes()
    search = dict(kb=kb, project=project, query="水渠档案", exact_phrase="水渠档案", rerank=False)
    endpoint = "/api/file/scan-citation"
    try:
        assert not (service.sync_primary() if project else service.sync_theory()).errors
        with TestClient(create_app(engine=service)) as client:
            hit = client.post("/api/search", json=search).json()["hits"][0]
            assert hit["citations"] == [] and hit["scan_pdf"] == pdf.name
            key = dict(kb=kb, project=project, rel_path=sidecar.name, doc_id=hit["doc_id"],
                       chunk_id=hit["chunk_id"], chunk_index=hit["chunk_index"])
            info = client.post(endpoint, json=dict(key, action="get")).json()
            check = dict(key, revision=info["revision"], quote="修渠计划通过。", page=2, action="confirm", confirmed=True)
            for invalid in (dict(quote="水渠档案"), dict(quote="编造"), dict(confirmed=False), dict(page=4),
                            dict(printed="<script>"), dict(chunk_id=0), dict(page=True), dict(project="邻村"),
                            dict(revision="old"), dict(rel_path="../志书.pdf")):
                assert not client.post(endpoint, json={**check, **invalid}).is_success
            one = client.post(endpoint, json=check).json()["citations"][0]
            assert "原书" not in one["label"]
            two = client.post(endpoint, json=dict(check, page=3, quote="另一页写有水渠档案。", printed="32")).json()
            assert len(two["citations"]) == 2
            assert client.post(endpoint, json=check).status_code == 400
            assert client.post(endpoint, json=dict(check, action="revoke", token=one["token"])).is_success
            assert not client.post(endpoint, json=dict(check, action="copy", token=one["token"])).is_success
        assert before == (pdf.read_bytes(), sidecar.read_bytes())
    finally:
        service.close()
    service = engine_for(config)
    try:
        monkeypatch.setattr(mcp_server, "get_engine", lambda: service)
        server = mcp_server.create_server()

        async def call(name, args):
            res = await server.call_tool(name, args)
            return (res.content if hasattr(res, "content") else res[0] if isinstance(res, tuple) else res)[0].text

        for name, args in [("search_" + kb, {"query": "水渠档案", "rerank": False}),
                           ("get_chunk_context", dict(kb=kb, doc_id=hit["doc_id"], chunk_index=hit["chunk_index"])),
                           ("read_document_excerpt", dict(kb=kb, doc_id=hit["doc_id"]))]:
            message = asyncio.run(call(name, args))
            assert "原书第 32 页 · PDF 第 3 页 · 人工已核实" in message and "批次范围" in message
        with TestClient(create_app(engine=service)) as client:
            item = client.post("/api/search", json=search).json()["hits"][0]["citations"][0]
            assert item["quote"] == "另一页写有水渠档案。"
            copy = dict(check, action="copy", token=item["token"])
            assert client.post(endpoint, json=copy).is_success
            _pdf(pdf, revision="new")
            assert not client.post(endpoint, json=copy).is_success
            assert not client.post(endpoint, json=check).is_success
            assert client.post("/api/search", json=search).json()["hits"][0]["citations"] == []
            pdf.write_bytes(before[0])
            sidecar.write_text("已变化", encoding="utf8")
            assert not client.post(endpoint, json=copy).is_success
    finally:
        service.close()
