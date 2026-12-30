"""Regression controls for the offline research benchmark itself."""

from collections import Counter
from types import SimpleNamespace

import pytest

from paper_rag.store import _single_identifier
from scripts import evaluate_v27_research as bench


def test_fixture_counts_unique_questions_and_groups_derivatives_by_source():
    sources, cases = bench.dataset()
    assert len({c.query.casefold() for c in cases}) == len(cases) == 320
    assert set(Counter(c.template for c in cases).values()) == {32}
    assert len({c.split for c in cases}) == 3
    assert len({(c.family, c.split) for c in cases}) == 32
    assert all(_single_identifier(c.query) for c in cases if c.template.startswith("identifier"))
    assert len(bench.CODES) == 12
    assert bench.dataset(limit=20)[1] == cases[:20]
    assert set(Counter(c.template for c in cases[:20]).values()) == {2}
    for case in cases:
        first, second = [sources[case.family, p] for p in bench.PROJECTS]
        for key in case.targets:
            assert first[key].path == second[key].path
            assert first[key].quote != second[key].quote
            assert first[key].revision != second[key].revision
        if case.exact:
            assert not case.targets and not any(case.exact in doc.text for doc in first.values())


def test_source_rank_demands_original_text_version_and_correct_line():
    source = bench.Source("表.txt", "预算七十万。\n决算四十二万。", 2)
    row = dict(relative_path=source.path, location="L1-L2", content=source.text,
               source_revision=source.revision, review_version="")
    hit = SimpleNamespace(**row)
    for override in (
        dict(location="L1"), dict(content="预算七十万。"), dict(source_revision="old"),
        dict(relative_path="复印件.txt"), dict(review_version="confirmed"),
    ):
        wrong = SimpleNamespace(**(row | override))
        assert bench.source_rank(source, [wrong]) is None
        assert bench.source_rank(source, [wrong, hit]) == 2


def test_replay_changes_only_project_and_keeps_negatives_separate(monkeypatch, tmp_path):
    # Neither an inherited connection nor a malformed personal config may be used.
    sentinel = tmp_path / "config.toml"
    sentinel.write_text("invalid toml", encoding="utf8")
    monkeypatch.setenv("PAPER_RAG_CONFIG", str(sentinel))
    monkeypatch.setenv("PAPER_RAG_LOCKED_PROJECT", "unrelated")
    report = bench.run(families=2)
    rows = report["rows"]
    assert report["documents"] == 20 and len(rows) == 60
    assert report["summary"]["repeat_differences"] == 0
    for name, tools in report["mcp_server_only"].items():
        assert tools["can_submit"] == ("save_research_entry" in tools["registered"]) == name.endswith("_rw")
        assert "get_research_brief" in tools["registered"]
        assert not set(tools["unavailable_hints"]).intersection(tools["registered"])
    for new, repeat, changed in zip(rows[::3], rows[1::3], rows[2::3], strict=True):
        assert (new["arm"], repeat["arm"], changed["arm"]) == bench.ARMS
        assert new["query"] == repeat["query"] == changed["query"]
        assert new["project"] == repeat["project"] != changed["project"]
        assert new["gold"] == repeat["gold"]
        if new["gold"]:
            assert new["gold"] != changed["gold"]
            assert not set(new["returned"]).intersection(changed["returned"])
        else:
            assert not (new["returned"] or repeat["returned"] or changed["returned"])
    for arm in bench.ARMS:
        summary = report["summary"][arm]
        quality = summary["quality"]
        assert quality["answerable"] == 18 and quality["missing_exact"] == 2
        assert quality["complete5"] <= quality["hit5"] <= quality["answerable"]
        assert quality["foreign_hits"] == quality["foreign_candidates"] == quality["wrong_revision"] == 0
        assert quality["shared_flagged_unique"] == quality["unexpected_nonempty"] == 0
        assert summary["templates"]["identifier_topic"]["hit1"] == 2
        assert summary["identifier_ms_when_checked"]["n"] == 6
    assert sentinel.read_text(encoding="utf8") == "invalid toml"


def test_fail_closed_on_wrong_checkout_or_missing_offline_models(tmp_path):
    with pytest.raises(RuntimeError, match="import location"):
        bench.run(expect_src=tmp_path)
    with pytest.raises(ValueError, match="No downloads"):
        bench.run(cache=tmp_path)
    assert not list(tmp_path.iterdir())


def test_multi_query_matrix_has_distinct_cold_and_warm_batches():
    report = bench.run(families=2, matrix=True, workers=2)
    assert report["failures"] == 0
    assert len(report["cells"]) == 2 * 3 * 2 * 2 * 2 * 2
    assert len(report["rows"]) == len(report["cells"]) * 2
    keys = ("connection", "width", "doc_filter", "rerank", "parallel", "cache")
    assert len({tuple(r[k] for k in keys) for r in report["cells"]}) == len(report["cells"])
    for row in report["rows"]:
        assert row["outside_scope"] == 0
        assert row["engine_calls"] == row["width"]
        assert row["elapsed_ms"] >= row["engine_ms"] >= 0
        if row["connection"] == "project":
            assert row["scope_calls"] >= 2 and row["validate_calls"] >= 1
        if row["rerank"]:
            assert row["rerank_candidates"] > 0
            assert row["cached_scores"] == (row["rerank_candidates"] if row["cache"] == "warm" else 0)
        else:
            assert row["rerank_candidates"] == row["cached_scores"] == 0
    with pytest.raises(ValueError, match="Matrix"):
        bench.run(families=2, matrix=True, workers=4)
