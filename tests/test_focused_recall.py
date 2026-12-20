"""No real query text. The scripted matrix deliberately buries evidence below the first 50."""
from dataclasses import replace
from threading import Event

import numpy as np
import pytest
from starlette.testclient import TestClient

from paper_rag.chunker import TextChunk
from paper_rag.embedder import DEFAULT_QWEN3_MODEL
from paper_rag.ranking import Focus, SearchStopped, finish_weak, query_parts, recall_focus
from paper_rag.reranker import DEFAULT_RERANKER_MODEL
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import approve, make_engine, post

QUESTION = "Which libraries served distant readers and how did they deliver textbooks by boat?"


@pytest.fixture
def library(tmp_path, monkeypatch):
    engine = make_engine(_write_test_config(tmp_path))
    model = engine.embedder
    model.model_name = DEFAULT_QWEN3_MODEL
    engine.reranker.model_name = DEFAULT_RERANKER_MODEL
    encoded, scored = [], []

    def encode(q):
        encoded.append(q)
        return np.array([1, 0] if q == QUESTION or q.startswith("图书馆") else [0, 1], dtype="f4")

    def score(q, texts):
        scored.extend(texts)
        assert q in (QUESTION, "图书馆 码头 桥梁 明渠")
        return [.91 if text.endswith("明渠") else .15 for text in texts]

    monkeypatch.setattr(model, "embed_query", encode)
    monkeypatch.setattr(engine.reranker, "score", score)
    for project, sub in (("甲", "样本/分馆"), ("乙", "样本/分馆"), ("甲", "对照")):
        directory = engine.config.primary_dir / project / sub
        directory.mkdir(parents=True)
        path = directory / "摘记.txt"
        path.write_text("本地测试", encoding="utf8")
        # The term is common collection-wide but rare within the requested
        # sublibrary. Global FTS scores bury it beyond the reserve.
        filler = "图书馆 码头 桥梁" if (project, sub) == ("甲", "样本/分馆") else "明渠目录"
        texts = [f"{project}{sub} {filler}第{i}次记录" for i in range(75)] + [f"{project}{sub} 明渠"]
        embeddings = np.array([[1, 0]]*75 + [[0, 1]], dtype="f4")
        engine.primary_store.upsert_document(
            source_path=str(path), relative_path=sub + "/摘记.txt", file_hash="", file_mtime=0,
            title="摘记", author="", topic="", project=project, sub_kb=sub, page_count=0, warnings=[],
            chunks=[TextChunk(i, t, "", "p.1") for i,t in enumerate(texts)], embeddings=embeddings)
    try:
        yield engine, encoded, scored
    finally:
        engine.close()


@pytest.mark.parametrize("mode,query", [("semantic", QUESTION), ("hybrid", "图书馆 码头 桥梁 明渠")])
def test_rerank_second_pass_filters_and_full_query(library, mode, query):
    service, encoded, scored = library
    opts = dict(project="甲", sub_kb="样本", mode=mode, top_k=10, rerank=True)
    stats = {}
    hits = service.search_primary(query, **opts, timing_out=stats)
    assert hits[0].content == "甲样本/分馆 明渠"
    assert 1 <= stats["focused_candidates"] <= 8 and len(scored) <= 58
    assert len(set(scored)) == len(scored) and all(t.startswith("甲样本/") for t in scored)
    assert all(h.project == "甲" and h.sub_kb == "样本/分馆" for h in hits)
    assert hits[0].vector_rank == 76
    scored.clear()
    service.search_primary(query, **opts, timing_out=stats)
    assert not scored and stats["cached_scores"] == stats["rerank_candidates"]
    assert len(encoded) <= 3
    # Exact filters are hard bounds, including Unicode. No subquery may weaken them.
    strict = service.search_primary(query, **opts, exact_phrase="图书馆", timing_out=stats)
    assert stats["focused_candidates"] == 0 and all("明渠" not in t.content for t in strict)


def test_dual_followup_and_no_extra_work_when_disabled(library):
    service, encoded, scored = library
    with TestClient(create_app(engine=service)) as client:
        args = dict(kb="all", project="乙", query=QUESTION, top_k=10, mode="semantic")
        first = client.post("/api/search", json=dict(args, rerank=False)).json()
        assert not scored and encoded == [QUESTION]
        assert not any(h["content"].endswith("明渠") for h in first["hits"])
        after = client.post("/api/search", json=dict(args, rerank=True)).json()
        assert after["hits"][0]["content"] == "乙样本/分馆 明渠"
        assert all(t.startswith("乙") for t in scored)


def test_focus_never_reads_superseded_or_out_of_scope_edition(tmp_path):
    engine = make_engine(_write_test_config(tmp_path))
    try:
        root = engine.config.primary_dir / "Alpha"
        root.mkdir()
        (root / "甲.txt").write_text("说话人 1 00:03:21\n村名？\n说话人 2 00:03:35\n青何村。", "utf8")
        (root / "乙.txt").write_text("原始参考资料", "utf8")
        assert not engine.sync_primary().errors
        with TestClient(create_app(engine=engine)) as client:
            post(client, "confirm", approve(client))
            from paper_rag.review_core import ReviewCore
            from paper_rag.review_index import ReviewIndex
            index = ReviewIndex(engine, ReviewCore(engine))
            try:
                for file, wanted in [("甲.txt", "青河村"), ("乙.txt", "原始参考资料")]:
                    hits = recall_focus(index.search, QUESTION, engine.embedder.embed_query(QUESTION),
                                        "semantic", [], engine.embedder.embed_query, lambda: None,
                                        project="Alpha", allowed_doc_keys={("Alpha", file)})
                    assert any(wanted in h.content for h in hits)
                    assert all("青何村" not in h.content and h.relative_path == file for h in hits)
                    assert all(bool(h.review_version) == (file == "甲.txt") for h in hits)
            finally:
                index.close()
    finally:
        engine.close()


def test_focus_deduplication_and_promotion_guard(library):
    service, _, _ = library
    base = service.search_primary(QUESTION, mode="semantic", project="甲", top_k=10, rerank=False)
    group = Focus([], [None])
    turn = replace(base[1], review_version="a", segment_id="T01")
    group.collect(0, 3, [(1, base[0]), (.9, turn), (.89, replace(turn, chunk_index=100))])
    assert group.choose(base[:1]) == [turn]
    ranked = [replace(h, rerank_score=.4/(i+1)) for i,h in enumerate(base)]
    weak = replace(turn, rerank_score=.06)
    assert finish_weak(ranked.copy(), [weak], 10, "hybrid") == ranked
    good = replace(turn, rerank_score=.25)
    assert finish_weak(ranked.copy(), [weak,good], 10, "hybrid")[:3] == [ranked[0],good,ranked[1]]


def test_short_or_cancelled_fragment_does_not_expand_scope(library, monkeypatch):
    engine, encoded, scored = library
    assert query_parts("水利工程")[1] == []
    stop = Event()
    original = engine.embedder.embed_query
    def encode(text):
        if text != QUESTION:
            stop.set()
        return original(text)
    monkeypatch.setattr(engine.embedder, "embed_query", encode)
    with pytest.raises(SearchStopped):
        engine.search_primary(QUESTION, mode="semantic", project="乙", rerank=True, cancelled=stop)
    assert len(encoded) == 2 and len(scored) == 50
