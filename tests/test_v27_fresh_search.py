"""Scoped speedups retain no document grants. Fixtures use disposable stores only."""

import sqlite3
from unittest.mock import patch

import numpy as np
import pytest

from paper_rag.research import reading
from paper_rag.store import RequestKeys, _select_vectors
from tests.test_research_scope import scoped as scoped
from tests.test_review_core import review as review


def seed(s):
    engine = s.engine
    for project in ("甲", "乙"):
        folder = engine.config.primary_dir / project
        for i in range(3):
            code = "ST-704" if i == 0 else "ST-7040" if i == 1 else "ST-794"
            (folder / f"{i}.md").write_text(f"{project}地{code}。第{i}份。", encoding="utf8")
    assert not engine.sync_primary().errors
    return engine.primary_store


def test_sparse_and_contiguous_positions_are_order_preserving():
    ids = np.array([2, 3, 5, 7, 13, 15])
    for chosen in [set(), {0}, {2}, {2, 3, 5}, {3, 7, 13}, {3, 12, 13}, {2, 3, 5, 7, 13, 15}, {77}]:
        idx = _select_vectors(ids, chosen)
        assert ids[idx].tolist() == [i for i in ids.tolist() if i in chosen]
    assert np.shares_memory(ids[_select_vectors(ids, {3, 5, 7})], ids)


def test_identifier_memo_requires_same_scope_and_live_epoch(scoped):
    store = seed(scoped)

    def run(project="甲", **kwargs):
        return [
            x
            for x in store.search("ST-704 工程", project=project, mode="keyword", **kwargs)
            if x.identifier_match
        ]

    with patch.object(store, "_scan_identifiers", wraps=store._scan_identifiers) as scans:
        assert run()[0].project == run()[0].project == "甲"
        assert scans.call_count == 1
        assert run("乙")[0].project == "乙"
        assert not run(allowed_doc_keys={("甲", "1.md")})
        assert not run(allowed_doc_keys=RequestKeys([("乙", "0.md")]))
        assert not run(exclude_doc_filter="0.md")
        assert len(run(doc_filter="0.md")) == 1
        assert scans.call_count >= 5
        # A second writer adds a competing identifier. Neither cached single
        # owner nor a negative answer remains valid across commits.
        with sqlite3.connect(store.db_path) as other:
            with other:
                other.execute("""UPDATE chunks SET content='ST-704。'
                  WHERE doc_id IN (SELECT doc_id FROM documents WHERE project='甲' AND relative_path='2.md')""")
        other.close()
        before = scans.call_count
        assert not run() and scans.call_count == before + 1
        with store._conn:
            store._conn.execute("UPDATE chunks SET content='ST-794。' WHERE content='ST-704。'")
        assert len(run()) == 1
        assert len(store._identifier_memo.entries) <= 128
        assert "0.md" not in repr(store._identifier_memo.entries)
        assert "ST-704" not in repr(store._identifier_memo.entries)


@pytest.mark.parametrize("mode", ["hybrid", "semantic", "keyword"])
def test_changed_filters_between_repeats_do_not_expand_access(scoped, mode):
    store = seed(scoped)
    params = dict(
        query="ST-704 工程",
        top_k=12,
        mode=mode,
        embedder=scoped.engine.embedder if mode != "keyword" else None,
    )
    all_keys = RequestKeys((p, f"{i}.md") for p in ("甲", "乙") for i in range(3))
    for project in ("甲", "乙", "甲"):
        hits = store.search(**params, project=project, allowed_doc_keys=all_keys)
        assert hits and all(h.project == project for h in hits)
        limited = RequestKeys([(project, "1.md"), ("无", "0.md")])
        assert {
            x.relative_path for x in store.search(**params, project=project, allowed_doc_keys=limited)
        } == {"1.md"}
        assert not store.search(**params, project=project, allowed_doc_keys=set())
        assert not store.search(
            **params, project=project, allowed_doc_keys=all_keys, exact_phrase="绝无此句"
        )
        assert {x.relative_path for x in store.search(**params, project=project, exact_phrase="第2份")} == {
            "2.md"
        }
        assert {x.project for x in store.search(**params, allowed_doc_keys=limited)} == {project}
        assert [x.chunk_id for x in store.search(**params, project=project)] == [x.chunk_id for x in hits]


def test_large_preflight_hides_stale_file_after_warming(scoped):
    root = scoped.roots["primary"]
    for n in range(68):
        (root / f"{n}.txt").write_text(f"ZK-{300 + n} 往来收据原文", "utf8")
    assert not scoped.engine.sync_primary().errors

    def lookup():
        return reading.search(
            scoped.catalog("primary"), queries=["ZK-301", "ZK-301 收据"], mode="hybrid", rerank=True
        )["hits"]

    assert lookup()[0]["relative_path"] == "1.txt"
    (root / "1.txt").write_text("新稿未经同步", "utf8")
    assert all(hit["relative_path"] != "1.txt" for hit in lookup())
