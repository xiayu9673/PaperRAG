"""The quality gate uses invented passages only. Personal fixtures stay outside Git."""
import copy
import math
import sqlite3

import pytest

from scripts.evaluate_retrieval import BatchReplay, metrics, reference, restore, stress, summary, validate


def sample():
    texts = [dict(id=i, kb="theory", text=f"演示章节第{i}段", doc=i, loc=f"L{i}") for i in range(36)]
    records = [dict(doc_id=i, chunk_index=i, score=1/(60+i), vector_rank=i+1,
                    bm25_rank=None, vector_score=1/(1+i)) for i in range(30)]
    return texts, records


def test_split_isolation_and_validation():
    texts, _ = sample()
    question = dict(id="1", query="第一问", gold=[0], category="demo", kb="theory",
                    mode="hybrid", source=1, split="dev")
    second = dict(question, id="2", query="第二问", gold=[2], source=2, split="test")
    validate(texts, [question, second])
    for fields in (dict(id="1"), dict(query="第一 问"), dict(source=1), dict(gold=[0]),
                   dict(gold=[-1]), dict(kb="primary"), dict(gold=[])):
        with pytest.raises(ValueError):
            validate(texts, [question, {**second, **fields}])
    texts[2]["text"] = texts[0]["text"] + "？"
    with pytest.raises(ValueError):
        validate(texts, [question, second])


def test_known_evidence_metrics_distinguish_failure_stages():
    assert metrics([8], [7, 8])["ndcg5"] == pytest.approx(1 / math.log2(3))
    assert metrics([2, 8], [2, 8])["ndcg5"] == 1
    assert metrics([1, 10], list(range(11)))["recall10"] == .5
    assert metrics([5], list(range(10)))["ndcg5"] == 0
    assert metrics([10], list(range(11)))["mrr10"] == 0
    with pytest.raises(ValueError):
        metrics([1], [1, 1])
    rows = [dict(gold=[i], recall=list(range(30)), scored=list(range(20)), ranked=list(range(10)))
            for i in (0, 15, 26, 31)]
    stats = summary(rows)
    assert stats["missing_recall"] == stats["pruned"] == stats["outside10"] == 1
    assert stats["recall10"] == .25


def test_rank_26_intervention_does_not_modify_input_or_hide_omissions():
    corpus, record = sample()
    saved = copy.deepcopy(record)
    for target in [1, 28, 35]:
        pool = stress(corpus, restore(corpus, record), target)
        assert len({h.chunk_index for h in pool}) == 30
        assert pool[25].chunk_index == target and pool[25].content == corpus[target]["text"]
        assert [h.score for h in pool] == [h["score"] for h in record]
        assert record == saved


def test_quantized_score_replay_respects_order_query_and_model():
    class Stub:
        model_name = "model"

        def score(self, query, texts):
            return list(range(len(texts)))

    db = sqlite3.connect(":memory:")
    try:
        a = BatchReplay(Stub(), db, "fixture-v1")
        for q, words in (("q", ["A", "B"]), ("q", ["B", "A"]), ("q", ["A"]), ("p", ["A"])):
            a.score(q, words)
        assert (a.live, a.reused) == (6, 0)
        a.score("q", ["A", "B"])
        assert a.reused == 2
        b = BatchReplay(Stub(), db, "fixture-v2")
        b.score("q", ["A", "B"])
        assert b.live == 2
    finally:
        db.close()


def test_two_store_full_passage_reference():
    class Probe:
        def score(self, query, texts):
            assert len(texts) <= 8
            return [float(x.endswith("25段") or x.endswith("24段")) for x in texts]

    corpus, records = sample()
    for i, r in enumerate(corpus):
        if i % 2:
            r["kb"] = "primary"
    pool = restore(corpus, records)
    ranked = reference(Probe(), "问题", pool)
    assert [h.chunk_index for h in ranked[:2]] == [24, 25]
    assert all(h.rerank_score is not None for h in pool)


def test_report_pairs_every_case_and_escapes_private_input(tmp_path):
    import json
    from scripts.evaluate_retrieval import digest, save
    from scripts.retrieval_report import report, compare, pair

    texts, _ = sample()
    texts[0]["text"] = '证据</script><script>alert("bad")</script>'
    save(tmp_path/"corpus.jsonl", texts)
    save(tmp_path/"questions.jsonl", [
        dict(id="test", category="theory", gold=[0], query="什么是证据？", split="dev"),
        dict(id="other", category="challenge", gold=[1], query="如何核实？", split="test"),
    ])
    first = dict(id="test", gold=[0], recall=[0], scored=[0], ranked=[0], probe=False)
    second = dict(id="other", gold=[1], recall=[1], scored=[1], ranked=[1], probe=False)
    missed = dict(second, ranked=[], scored=[])
    assert compare([second], [missed]) == {"lost": ["other"], "gained": []}
    with pytest.raises(ValueError):
        compare([second], [dict(second, recall=[2, 1])])
    with pytest.raises(ValueError):
        pair({("test", False): [0]}, [first, first])
    save(tmp_path/"recall.jsonl", [])
    manifest = {name: digest(tmp_path/name) for name in ("corpus.jsonl", "questions.jsonl", "recall.jsonl")}
    (tmp_path/"recall.json").write_text(json.dumps(manifest))
    for label in ("a", "b", "c"):
        save(tmp_path/f"{label}-dev.jsonl", [first])
        row = missed if label == "b" else second
        save(tmp_path/f"{label}-test.jsonl", [row, dict(row, probe=True)])
    report(tmp_path, ["a", "b", "c"], ["1", "2", "3"])
    totals = json.loads((tmp_path/"quality.json").read_text())
    assert totals["all"]["runs"]["c"]["n"] == 2
    assert totals["all"]["vs_previous"]["gained"] == ["other"]
    assert totals["probe"]["runs"]["b"]["pruned"] == 1
    html = (tmp_path/"report.html").read_text(encoding="utf8")
    assert "证据&lt;/script&gt;" in html and html.count("<script>") == 1


def test_reserve_retains_original_prefix_and_strong_keyword():
    from paper_rag.store import reserve_candidates
    ranked = list(range(80))
    extra = reserve_candidates(ranked, 30, lambda i: 1 if i == 78 else None)
    assert extra[0] == 78 and len(extra) == 20 and not set(extra).intersection(ranked[:30])
    assert reserve_candidates(ranked, 30, lambda i: None) == ranked[30:50]
    assert reserve_candidates(ranked, 48, lambda i: None) == ranked[48:50]
    assert reserve_candidates(ranked, 50, lambda i: None) == []


def test_stable_two_library_batches_and_extra_selection():
    from dataclasses import replace
    from scripts.evaluate_retrieval import RankingRunner
    from paper_rag.reranker import DEFAULT_RERANKER_MODEL

    class Spy:
        model_name = DEFAULT_RERANKER_MODEL

        def __init__(self):
            self.calls = []

        def score(self, query, texts):
            self.calls.append(texts)
            return [0.99 if x.startswith("A") else 0.11 for x in texts]

    scorer = Spy()
    runner = RankingRunner(scorer)
    corpus, records = sample()
    primary = [replace(x, kb="primary", project="test") for x in restore(corpus, records)]
    theory = [replace(x, content="A" + x.content) for x in restore(corpus, records)]
    pool = [h for twin in zip(theory, primary, strict=True) for h in twin]
    reserve = [replace(h, chunk_index=40, content=h.content+"额外") for h in (theory[0], primary[0])]
    stats = {}
    runner.rank("查询", pool, 8, reserve=reserve, stats=stats)
    assert [len(words) for words in scorer.calls] == [8, 8, 8, 6, 8, 8, 8, 6, 1]
    assert all(len({word[0] for word in words}) == 1 for words in scorer.calls)
    assert stats["expanded_candidates"] == 1 and reserve[0].rerank_score is None
    assert reserve[1].rerank_score is not None
    runner.rank("查询", pool, 8, reserve=reserve, stats=stats)
    assert stats["cached_scores"] == 61 and len(scorer.calls) == 9


def test_marginal_supplements_cannot_evict_initial_top_ten():
    from dataclasses import replace
    from paper_rag.ranking import admit_supplements, combine
    corpus, records = sample()
    hits = restore(corpus, records)
    for h in hits:
        h.rerank_score = 0.7 / (1 + h.chunk_index)
    pools = {"theory": hits[:10]}
    # Better than rank 10 is not enough. A weak tail must not crowd out existing evidence.
    admit_supplements(pools, {"theory": [replace(h, rerank_score=.2) for h in hits[10:]]})
    assert combine(pools, 10) == hits[:10]
    admit_supplements(pools, {"theory": [replace(h, rerank_score=.9) for h in hits[10:]]})
    assert len(set(h.chunk_index for h in combine(pools, 10)) - set(range(10))) == 2
