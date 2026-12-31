"""Exercise the same concurrent registered handlers used by a multi-query client."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack

import pytest

from paper_rag import mcp_server
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine
from tests.test_v27_compact_delivery import _tools


@pytest.mark.parametrize("same", [False, True])
def test_simultaneous_first_requests_have_one_engine_and_review_bundle(tmp_path, monkeypatch, same):
    config = _write_test_config(tmp_path)
    monkeypatch.setenv("PAPER_RAG_CONFIG", str(config))
    monkeypatch.delenv("PAPER_RAG_LOCKED_PROJECT", raising=False)
    monkeypatch.setattr(mcp_server, "_engine", None)
    monkeypatch.setattr(mcp_server, "_review_bundle", None)
    e = make_engine(config)
    folder = e.config.primary_dir / "Alpha"
    folder.mkdir()
    for i in range(6):
        (folder / f"{i}.txt").write_text("岸边合成记录。第" + str(i) + "次通车检查。", encoding="utf8")
    assert not e.sync_primary().errors
    e.close()
    calls, queries, scores = [], [], []
    gate = threading.Barrier(3, timeout=10)
    with ExitStack() as stack:
        real = mcp_server.ReviewIndex

        def engine(cfg):
            calls.append("engine")
            time.sleep(0.035)
            instance = make_engine(cfg.config_path)
            stack.callback(instance.close)
            embed = instance.embedder.embed_query
            rank = instance.reranker.score

            def vector(text):
                queries.append(text)
                time.sleep(0.005)
                return embed(text)

            def score(text, docs):
                scores.append(text)
                time.sleep(0.005)
                return rank(text, docs)

            instance.embedder.embed_query = vector
            instance.reranker.score = score
            return instance

        def index(owner, core):
            calls.append("index")
            time.sleep(0.035)
            idx = real(owner, core)
            stack.callback(idx.close)
            return idx

        monkeypatch.setattr(mcp_server, "DualKnowledgeEngine", engine)
        monkeypatch.setattr(mcp_server, "ReviewIndex", index)
        search = _tools(None)["search_primary"]

        def run(n):
            gate.wait()
            return search(
                project="Alpha",
                queries=[f"通车 {i + 4 * (0 if same else n)}" for i in range(4)],
                rerank=True,
                top_k=5,
            )

        with ThreadPoolExecutor(3) as pool:
            results = list(pool.map(run, range(3)))
            assert all("交付 5 条" in r for r in results)
            assert list(pool.map(run, range(3))) == results
        assert calls == ["engine", "index"]
        assert len(queries) == len(scores) == (4 if same else 12)
        assert len(set(scores)) == len(scores)


def test_failed_first_construction_is_not_cached(tmp_path, monkeypatch):
    cfg = _write_test_config(tmp_path)
    monkeypatch.setenv("PAPER_RAG_CONFIG", str(cfg))
    monkeypatch.setattr(mcp_server, "_engine", None)
    attempts = []

    def load(config):
        attempts.append(config.index_dir)
        if len(attempts) == 1:
            raise RuntimeError("simulated startup")
        return make_engine(config.config_path)

    monkeypatch.setattr(mcp_server, "DualKnowledgeEngine", load)
    with pytest.raises(RuntimeError):
        mcp_server.get_engine()
    assert mcp_server._engine is None
    engine = mcp_server.get_engine()
    try:
        assert engine is mcp_server.get_engine() and len(attempts) == 2
    finally:
        engine.close()


def test_local_batch_lane_does_not_serialize_small_or_cached_requests(tmp_path, monkeypatch):
    from paper_rag.feedback import InputProblem
    from paper_rag.ranking import digest
    from paper_rag.reranker import LocalReranker

    e = make_engine(_write_test_config(tmp_path))
    e.reranker = LocalReranker(cache_dir=e.config.model_cache_dir)
    monkeypatch.setattr(mcp_server, "_engine", e)
    try:

        def admitted(questions, mode="hybrid", rerank=True):
            with mcp_server._primary_batch(e, questions, mode, rerank):
                return True

        for question in ("熟悉1", "熟悉2"):
            e._vectors.put((e.embedder.model_name, digest(question)), object())
        fresh = ["新问1", "新问2"]
        with ThreadPoolExecutor(max_workers=3) as pool:
            with e._primary_queries_lock:
                pending = pool.submit(admitted, fresh)
                assert pool.submit(admitted, ["单问"]).result(4)
                assert pool.submit(admitted, fresh, "keyword").result(4)
                assert pool.submit(admitted, fresh, "semantic", False).result(4)
                assert pool.submit(admitted, ["熟悉1", "熟悉2"]).result(4)
                assert not pending.done()
            assert pending.result(4)
            with e._primary_queries_lock:
                pending = pool.submit(admitted, fresh)
                monkeypatch.setattr(mcp_server, "get_engine", lambda: None)
            with pytest.raises(InputProblem, match="切换"):
                pending.result(4)
    finally:
        e.close()
