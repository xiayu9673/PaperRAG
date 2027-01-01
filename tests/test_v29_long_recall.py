"""Range, grant and layout invariants for the optional long-paper trial."""

import sqlite3
from contextlib import closing
from dataclasses import replace

import numpy as np
import pytest

from paper_rag import long_recall
from paper_rag.chunker import TextChunk
from paper_rag.config import RetrievalConfig
from paper_rag.store import KnowledgeBaseStore


def put(store, name, values):
    return store.upsert_document(
        source_path=str(store.db_path.parent / name),
        relative_path=name,
        file_hash=name,
        file_mtime=1,
        title=name,
        author="",
        topic="",
        project="",
        page_count=0,
        warnings=[],
        chunks=[
            TextChunk(
                i,
                f"第{i + 1}行 长篇证据 {name}" + ("，反例" if i == 9 else ""),
                "附录" if i >= 8 else "原表",
                f"行{i + 1}",
            )
            for i in range(len(values))
        ],
        embeddings=np.array([[float(s), 1.0] for s in values], dtype=np.float32),
    )


def test_no_fictitious_paragraph_across_gaps_or_unknown_heading():
    data = [(i, "", i) for i in range(9)] + [(i, "", i) for i in range(10, 14)]
    a = list(long_recall._spans(data, "chapters"))
    assert a == list(long_recall._spans(data, "windows"))
    assert a == [list(range(9)), list(range(10, 14))]
    labelled = [(i, "开头" if i < 4 else "余论", i) for i in range(10)]
    assert list(long_recall._spans(labelled, "chapters")) == [list(range(4)), list(range(4, 10))]


@pytest.mark.parametrize("route", ["chapters", "windows"])
def test_long_recall_uses_only_authorized_rows_keeps_head_and_budget(tmp_path, monkeypatch, route):
    monkeypatch.setattr(long_recall, "memory_pressure", lambda: False)
    with closing(KnowledgeBaseStore(tmp_path / "theory.db", "theory")) as store:
        put(store, "甲.txt", [0.98 - 0.01 * i for i in range(24)])
        put(store, "乙.txt", [0.87 - 0.005 * i for i in range(20)])
        put(store, "不可用.txt", [1.0] * 40)
        allowed = {("", "甲.txt"), ("", "乙.txt")}
        ids = {
            r[0]
            for r in store._conn.execute(
                "select c.chunk_id from chunks c join documents d on c.doc_id=d.doc_id where relative_path!='不可用.txt'"
            )
        }

        def lookup(**kw):
            return store.search(
                "水站意思",
                query_vec=np.array([1.0, 0.0]),
                top_k=30,
                reserve=[],
                mode="semantic",
                allowed_doc_keys=allowed,
                **kw,
            )

        baseline = lookup()
        original = long_recall.candidates
        seen = []

        def safe(conn, chunk_ids, scores, mode):
            assert set(chunk_ids) <= ids
            seen.append(len(scores))
            result = original(conn, chunk_ids, scores, mode)
            assert len(set(result)) == len(result)
            return result

        monkeypatch.setattr(long_recall, "candidates", safe)
        store.retrieval_cfg = replace(store.retrieval_cfg, long_recall=route)
        out = lookup()
        assert seen == [44]
        assert len(out) == 30 and out[:24] == baseline[:24]
        assert {h.relative_path for h in out} == {"甲.txt", "乙.txt"}
        assert len(out) == len(baseline)
        assert all(h.location == f"行{h.chunk_index + 1}" and h.relative_path in h.content for h in out)
        narrow = lookup(doc_filter="甲.txt")
        assert len(narrow) == 24 and all(h.relative_path == "甲.txt" for h in narrow)
        assert seen == [44, 24]
        assert len(lookup(exact_phrase="反例")) == 2
        assert not store.search("长篇证据", mode="keyword", allowed_doc_keys=set())
        assert seen == [44, 24]
        monkeypatch.setattr(long_recall, "memory_pressure", lambda: True)
        assert lookup() == baseline
        monkeypatch.setattr(long_recall, "memory_pressure", lambda: False)

        def fail(*args):
            raise sqlite3.OperationalError("view not available")

        monkeypatch.setattr(long_recall, "_peaks", fail)
        assert lookup() == baseline
        put(store, "乙.txt", [0.08] * 20)
        store.delete_document_by_source(str(tmp_path / "甲.txt"))
        monkeypatch.setattr(long_recall, "candidates", original)
        assert all(h.relative_path == "乙.txt" for h in lookup())


@pytest.mark.parametrize("kb,config", [("primary", "chapters"), ("theory", "off")])
def test_primary_and_existing_configuration_do_not_enter_trial(tmp_path, monkeypatch, kb, config):
    with closing(
        KnowledgeBaseStore(tmp_path / "sample.db", kb, RetrievalConfig(long_recall=config))
    ) as store:
        put(store, "对照.txt", [0.93] * 12)
        monkeypatch.setattr(long_recall, "candidates", lambda *a: pytest.fail("unexpected extra recall"))
        assert len(store.search("文字", query_vec=np.array([1.0, 0.0]), mode="semantic")) == 6


def test_supply_only_the_final_partial_batch_at_a_fixed_budget():
    data = [(1 - n * 0.001, n) for n in range(82)]
    proposed = long_recall.supplement(data, [0, 34, 69, 64, 50, 67], 50)
    assert proposed[:48] == data[:48] and [i for s, i in proposed[48:50]] == [64, 69]
    assert sorted(proposed) == sorted(data)
    assert long_recall.supplement(data, [70], 5) is data
    assert long_recall.supplement(data + [(0.02, 99)], [99], 50) is not None
    assert long_recall.supplement(data + [(0.02, 99)], [99], 50) == data + [(0.02, 99)]
