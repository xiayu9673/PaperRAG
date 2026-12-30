"""Reindex and resume regressions using only local, synthetic keyword hits."""

import json
from contextlib import closing

import numpy as np
import pytest

from paper_rag.chunker import TextChunk
from paper_rag.config import load_config
from paper_rag.feedback import InputProblem
from paper_rag.indexer import DualKnowledgeEngine, compute_file_sha256, source_stamp
from paper_rag.mcp_server import _format_hits
from paper_rag.research import reading
from paper_rag.research.catalog import Scope, theory_catalog
from paper_rag.research.portal import Session
from paper_rag.research.tools import _local_notebook


@pytest.fixture
def engine(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text("", encoding="utf8")
    with closing(DualKnowledgeEngine(load_config(config), embedder=object(), reranker=object())) as eng:
        yield eng


def _index(engine, name, parts):
    path = engine.config.theory_dir / name
    if not path.exists():
        path.write_bytes("\n".join(parts).encode("utf8"))
    assert path.read_bytes() == "\n".join(parts).encode("utf8")
    chunks = [TextChunk(i, text, "", f"line {i + 1}") for i, text in enumerate(parts)]
    engine.theory_store.upsert_document(
        source_path=str(path),
        relative_path=name,
        file_hash=compute_file_sha256(path),
        file_mtime=path.stat().st_mtime,
        source_stamp=source_stamp(path.stat()),
        title=path.stem,
        author="",
        topic="",
        project="",
        page_count=0,
        warnings=[],
        chunks=chunks,
        embeddings=np.ones((len(parts), 4), dtype=np.float32),
    )
    hits = engine.search_theory("kite", doc_filter=name, mode="keyword", rerank=False)
    return sorted(hits, key=lambda h: h.chunk_index)


def test_supplement_cannot_use_a_new_layout_for_an_old_hit(engine):
    def render(hits):
        return _format_hits(
            hits, "theory", engine=engine, detail="auto", max_chars=5000, group_by_source=True, top_k=1
        )

    def follow(markdown):
        prefix = "- 续读 get_chunk_context: "
        [pointer] = [
            json.loads(line[len(prefix) :]) for line in markdown.splitlines() if line.startswith(prefix)
        ]
        cat = theory_catalog(engine)
        info = cat.resolve(
            pointer["relative_path"], edition=pointer["edition"], revision=pointer["revision"]
        )
        page = reading.read(
            cat, info, layout=pointer["layout"], chunk_index=pointer["chunk_index"], window=0
        )
        return pointer, page["parts"][0]["text"]

    first, old = _index(engine, "a.txt", ["kite one\nkite two", "kite three"])
    before, text = follow(render([first, old]))
    assert text == "kite three"
    lead, current, _ = _index(engine, "a.txt", ["kite one", "kite two", "kite three"])
    after, text = follow(render([lead, current]))
    assert text == "kite two"
    assert old.doc_id == current.doc_id and old.chunk_index == current.chunk_index
    assert before["revision"] == after["revision"] and before["layout"] != after["layout"]
    # A second query may cross a rebuild. The valid lead must not lend its
    # new coordinates to the stale result even though the file is unchanged.
    with pytest.raises(InputProblem):
        render([lead, old])


def test_receipt_preserves_nested_delivery_order_and_last_position(engine, monkeypatch):
    a0, a1 = _index(engine, "a.txt", ["kite one", "kite two"])
    [b0] = _index(engine, "b.txt", ["kite end"])
    monkeypatch.setattr(engine, "search_theory", lambda *args, **kwargs: [a0, a1, b0])
    (engine.config.primary_dir / "receipt").mkdir()
    scope = Scope(engine, None, None, "receipt")
    book, _ = _local_notebook(scope, auto_create_title="Receipt test")
    session = Session(book, write=True, report=None)
    result = session(
        "search_theory", dict(query="kite", mode="keyword", rerank=False, group_by_source=True)
    )
    first, last = result["hits"]
    assert first["additional_hits"][0]["text"] == a1.content
    assert last["text"] == b0.content
    [receipt] = book.brief()["last_read"]
    assert receipt["id"] == result["delivery_id"]
    assert [(p["relative_path"], p["chunk"]) for p in receipt["locations"]] == [
        ("a.txt", 0),
        ("a.txt", 1),
        ("b.txt", 0),
    ]
    assert "kite" not in json.dumps(receipt)
    brief = session("get_research_brief", dict(include_rejected=False, max_bytes=8192, cursor=None))
    assert brief["recent"] == [dict(delivery_id=receipt["id"], last={
        k:v for k,v in receipt["locations"][-1].items() if k!="relative_path"
    })]
    opened = Session(book, write=True, report=None, evidence="quotes")
    brief = opened("get_research_brief", dict(include_rejected=False, max_bytes=8192, cursor=None))
    assert brief["recent"] == [dict(delivery_id=receipt["id"], last=receipt["locations"][-1])]
