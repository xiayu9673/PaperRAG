"""Ordinary keyword searches across original documents and confirmed interview excerpts."""
from contextlib import closing

import pytest

from paper_rag.review_index import ReviewIndex, ConfirmedOnly
from tests.test_review_core import review, write  # noqa: F401


@pytest.fixture
def corpus(review):
    engine = review.engine
    root = engine.config.primary_dir / "甲"
    # Most of the best *candidates* contain these three terms, even though most
    # of the corpus is unrelated. "流程" appears frequently in unrelated text.
    for i in range(130):
        (root / f"日记{i}.txt").write_text("沿河 实地 走访 了解沿河 情况 补充记录。", "utf8")
    for i in range(60):
        (root / f"手册{i}.txt").write_text("流程 流程 流程 办公室 审批。", "utf8")
    for i in range(220):
        (root / f"背景{i}.txt").write_text("办公室 审批 资料 保存 记录。", "utf8")
    (root / "目标.txt").write_text("沿河 实地 走访 志愿者 活动 流程。", "utf8")
    (engine.config.primary_dir / "乙" / "目标.txt").write_text("沿河 实地 走访 流程。", "utf8")
    _, scope, _ = write(review, "受访者：新的审批流程。", "口述.txt", "甲")
    assert not engine.sync_primary().errors
    with closing(ReviewIndex(engine, review)) as idx:
        review.handle("confirm", scope)
        idx.refresh("甲")
        yield engine, idx


def test_keyword_fusion_with_nonrepresentative_candidates(corpus):
    e, idx = corpus
    q = "沿河 实地 走访 流程"
    def find(k, index, **opts):
        return e.search_primary(q, mode="keyword", project="甲", top_k=k,
                                rerank=False, review_index=index, **opts)
    assert find(8, None)[0].relative_path == "目标.txt"
    for k in (1, 3, 8, 20, 50):
        hits = find(k, idx)
        assert hits[0].relative_path == "目标.txt", (k, hits[0].relative_path)
        assert hits[0].bm25_rank == 1 and len(hits) == k
        assert all(h.project == "甲" for h in hits)
    assert all(h.relative_path != "目标.txt" for h in find(10, idx, exclude_doc_filter="目标"))
    assert not find(10, idx, exact_phrase="这里没有这个短语")
    confirmed = find(10, ConfirmedOnly(idx))
    assert len(confirmed) == 1 and confirmed[0].review_version
    assert confirmed[0].relative_path == "口述.txt"


def test_no_matching_published_chunk_keeps_native_keyword_order(corpus):
    e, idx = corpus
    for k in (3, 8, 50):
        def ids(index):
            return [(h.doc_id, h.chunk_index) for h in e.search_primary(
                "沿河 实地 走访 流程", project="甲", mode="keyword", rerank=False,
                exclude_doc_filter="口述", top_k=k, review_index=index)]
        assert ids(idx) == ids(None)


def test_corrected_keyword_hit_and_withdrawal(review):
    e = review.engine
    root = e.config.primary_dir / "甲"
    for i in range(40):
        (root / f"背景{i}.txt").write_text("风车 风车 风车 图纸。", "utf8")
    _, scope, _ = write(review, "受访者：山地 风车 水泵 验收。", "设备.txt", "甲")
    assert not e.sync_primary().errors
    with closing(ReviewIndex(e, review)) as idx:
        review.handle("confirm", scope)
        def find():
            return e.search_primary("山地 风车 水泵 验收", project="甲", review_index=idx,
                                    mode="keyword", top_k=5, rerank=False)
        hits = find()
        assert hits[0].review_version and hits[0].relative_path == "设备.txt"
        assert not any(h.relative_path == "设备.txt" and not h.review_version for h in hits)
        review.handle("unconfirm", scope)
        hits = find()
        assert not hits[0].review_version and hits[0].relative_path == "设备.txt"


def test_complete_match_outside_first_fts_window_is_scoped(review):
    e = review.engine
    root = e.config.primary_dir / "甲"
    phrase = "watershed coastal outlet inspection"
    for i in range(96):
        (root / f"summary{i}.md").write_text(("watershed coastal outlet " * 7), encoding="utf8")
    for i in range(180):
        (root / f"memo{i}.md").write_text("inspection history", encoding="utf8")
    (root / "complete.md").write_text(phrase + " background" * 13, encoding="utf8")
    (e.config.primary_dir / "乙" / "complete.md").write_text(phrase, encoding="utf8")
    assert not e.sync_primary().errors
    store = e.primary_store

    def find(**kwargs):
        return store.search(phrase, project="甲", mode="keyword", top_k=3, **kwargs)

    hits = find()
    assert hits[0].relative_path == "complete.md"
    assert len({h.doc_id for h in hits}) == 3 and all(h.project == "甲" for h in hits)
    for group in (find(exclude_doc_filter="complete"),
                  find(allowed_doc_keys={("甲", f"summary{i}.md") for i in range(96)}),
                  find(exact_phrase="watershed coastal outlet watershed")):
        assert group and all(h.relative_path.startswith("summary") for h in group)


def test_term_counts_follow_external_changes_and_stay_temporary(review):
    store = review.engine.primary_store
    from paper_rag.store import KnowledgeBaseStore
    from paper_rag.chunker import TextChunk
    import numpy as np

    terms = ["dialogue", "boundary"]
    assert store.keyword_frequencies(terms) == (0, {})
    with closing(KnowledgeBaseStore(store.db_path, "primary")) as writer:
        writer.upsert_document(source_path="/a.txt", relative_path="a.txt", project="甲",
            file_hash="mock", file_mtime=1, title="", author="", topic="", page_count=0,
            warnings=[], chunks=[TextChunk(0, "dialogue dialogue", "", "L1")],
            embeddings=np.ones((1, 3), dtype="float32"))
        assert store.keyword_frequencies(terms) == (1, {"dialogue": 1})
        writer.delete_document_by_source("/a.txt")
        assert store.keyword_frequencies(terms) == (0, {})
    assert not store._conn.execute("SELECT 1 FROM main.sqlite_master WHERE name='keyword_vocab'").fetchone()


def test_matching_title_promotes_one_supported_passage_per_source(review):
    e = review.engine
    root = e.config.primary_dir / "甲"
    title = "流域 调查 纪要"
    for suffix in ("甲", "乙"):
        (root / f"{title}{suffix}.txt").write_text(
            ("无关的背景情况。" * 32 + "\n" + title + " 包含走访日期。" * 30 + "\n") * 4, "utf8")
    (root / f"{title}附件.txt").write_text("无关", "utf8")
    _, scope, _ = write(review, "受访者：调查研究。", "口述.txt", "甲")
    assert not e.sync_primary().errors
    with closing(ReviewIndex(e, review)) as idx:
        review.handle("confirm", scope)
        hits = e.search_primary(title, project="甲", mode="keyword", review_index=idx,
                                top_k=8, rerank=False)
        assert {h.relative_path for h in hits[:2]} == {f"{title}甲.txt", f"{title}乙.txt"}
        assert all(title in h.content for h in hits[:2])


def test_reranker_batches_are_not_reordered_by_keyword_only_scoring(corpus, monkeypatch):
    e, idx = corpus

    def unexpected(*args):
        pytest.fail("Keyword-only fusion must not reorder the quantized reranker's batches")

    monkeypatch.setattr(e.primary_store, "keyword_frequencies", unexpected)
    sql = []
    e.primary_store._conn.set_trace_callback(sql.append)
    try:
        result = e.search_primary("沿河 实地 走访 流程", project="甲", mode="keyword",
                                  review_index=idx, top_k=8, rerank=True)
    finally:
        e.primary_store._conn.set_trace_callback(None)
    assert len(result) == 8 and all(h.rerank_score is not None for h in result)
    assert len([s for s in sql if "chunks_fts MATCH " in s]) == 1
