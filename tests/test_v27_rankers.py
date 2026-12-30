"""Offline comparison harness checks. The doubles never represent model quality."""
from collections import Counter
from contextlib import closing
import json

import pytest

from scripts import compare_v27_rankers as ranks


def test_independent_oral_and_cross_language_cases_have_no_word_overlap():
    docs, questions = ranks.supplement()
    assert Counter(q.template for q in questions) == {"paraphrase_zh": 10, "zh_to_en": 10, "unsupported": 10}
    assert len({q.query for q in questions}) == 30
    assert not {q.family for q in questions} & {q.family for q in ranks.base.dataset()[1]}
    assert len({(q.family, q.split) for q in questions}) == 10
    for q in questions:
        for project in ranks.base.PROJECTS:
            source = docs[q.family, project]
            if q.template == "unsupported":
                assert not q.targets and q.exact is None
                continue
            gold = source[q.targets[0]].quote
            assert gold.isascii() == (q.template == "zh_to_en")
            assert set(ranks.store.tokenize_for_fts(q.query).split()).isdisjoint(
                ranks.store.tokenize_for_fts(gold).split()
            )


def test_reuses_baseline_queries_splits_and_projects_separates_real_models(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_RAG_CONFIG", str(tmp_path / "unrelated.toml"))
    report = ranks.run(tmp_path, "baseline", families=2)
    assert report["test_doubles"] and all(m.startswith("test/") for m in report["models"])
    assert report["questions"] == 20 and report["documents"] == 20
    assert report["r4_to_r5"]["answerable"] == 18
    docs, questions = ranks.base.dataset(2)
    rows = [json.loads(line) for line in (tmp_path / "baseline.jsonl").read_text("utf8").splitlines()[1:]]
    assert len(rows) == 80
    for i, question in enumerate(questions):
        project = ranks.base.PROJECTS[i % 2]
        cell = rows[i * 4:(i + 1) * 4]
        assert {r["path"] for r in cell} == set(ranks.PATHS)
        for row in cell:
            assert row["query"] == question.query and row["project"] == project and row["split"] == question.split
            assert row["exact"] == question.exact
            assert row["elapsed_ms"] >= 0 and row["cpu_ms"] >= 0
            assert row["wrong_revision"] == row["foreign_hits"] == row["foreign_candidates"] == 0
            assert set(row["gold"]) == set(question.targets)
            for key, gold in row["gold"].items():
                assert gold["revision"] == docs[question.family, project][key].revision
            if question.exact:
                assert row["returned"] == [] and row["scored"] == 0
    for path, result in report["paths"].items():
        assert result["quality"]["missing_exact"] == 2
        assert result["quality"]["multiple"] == 2
        assert result["quality"]["unexpected_nonempty"] == 0
        assert result["templates"]["counterexample"]["quality"]["multiple"] == 2
        counts = result["active_queries"]
        assert counts["embedding_calls"] == (0 if path == "R2" else 20)
        assert counts["vector_searches"] == (0 if path == "R2" else 18)
        assert counts["fts_calls"] == (0 if path == "R3" else 18)
        assert counts["identifier_checks"] == (0 if path == "R3" else 6)
        assert counts["reranker_calls"] == (18 if path == "R5" else 0)
        assert result["rerank_skipped"] == ({"empty": 2} if path == "R5" else {})
    assert not (tmp_path / "unrelated.toml").exists()
    with pytest.raises(FileExistsError):
        ranks.run(tmp_path, "baseline", families=2)


def test_substring_fallback_and_no_evidence_controls_are_separate(tmp_path):
    report = ranks.run(tmp_path, "supplement")
    r2 = report["paths"]["R2"]
    assert r2["active_queries"]["substring_calls"] > 0
    assert r2["substring_nonempty"] == 0
    for path in report["paths"].values():
        quality = path["quality"]
        assert quality["unsupported"] == 10 and quality["missing_exact"] == 0
        assert quality["answerable"] == 20
        assert path["templates"]["unsupported"]["quality"]["hit5"] == 0
    assert report["paths"]["R3"]["quality"]["unsupported_with_results"] == 10
    assert report["paths"]["R3"]["active_queries"]["substring_calls"] == 0


def test_treat_semantic_identifier_or_lexical_leakage_as_failure(tmp_path, monkeypatch):
    docs, cases = ranks.base.dataset(1)
    case = next(q for q in cases if q.template == "identifier")
    project = ranks.base.PROJECTS[0]
    with closing(ranks.base.engine_for(tmp_path, None)) as engine:
        folder = engine.config.primary_dir / project
        folder.mkdir(exist_ok=True)
        source = docs[0, project]["final"]
        (folder / source.path).write_bytes(source.text.encode())
        assert not engine.sync_primary().errors
        # Simulate an accidental switch inside the engine, keeping R3's label.
        search = engine.search_primary

        def contaminated(*args, **kwargs):
            kwargs["mode"] = "hybrid"
            return search(*args, **kwargs)

        monkeypatch.setattr(engine, "search_primary", contaminated)
        with pytest.raises(RuntimeError, match="Non-vector"):
            ranks.observe(engine, project, case, "R3", docs[0, project], {(project, source.path): source.revision})
        with pytest.raises(RuntimeError, match="revision"):
            ranks.check_index(engine, docs)


def test_refuse_incomplete_mismatched_or_nonlocal_run(tmp_path):
    with pytest.raises(RuntimeError, match="import location"):
        ranks.run(tmp_path, "baseline", 1, expect_src=tmp_path)
    with pytest.raises(ValueError, match="No downloads"):
        ranks.run(tmp_path, "baseline", 1, cache=tmp_path)
    output = tmp_path / "partial.jsonl"
    output.write_text('{"questions":1}\n', encoding="utf8")
    with pytest.raises(ValueError, match="Incomplete"):
        ranks.summarize(output)
    row = dict(project="A", family=1, split="dev", template="q", exact=None, gold={})
    with output.open("a", encoding="utf8") as stream:
        for path in ranks.PATHS:
            print(json.dumps(dict(row, query="changed" if path == "R3" else "q", path=path)), file=stream)
    with pytest.raises(ValueError, match="Mismatched"):
        ranks.summarize(output)


def test_pairwise_summary_separates_deeper_pool_and_promotion():
    def gold(a, b, initial_a=None, initial_b=None):
        return {"gold": {"x": {"rank": a, "initial_rank": initial_a},
                         "y": {"rank": b, "initial_rank": initial_b}}}

    changes = ranks.compare_hybrid([
        {"R4": gold(None, None), "R5": gold(1, 3, 2, 6)},
        {"R4": gold(1, 2), "R5": gold(None, 5, 1, 2)},
    ])
    assert changes["native_hit5_gained"] == 1 and "initial_hit5_gained" not in changes
    for prior in ("native", "initial"):
        assert changes[f"{prior}_complete5_gained"] == changes[f"{prior}_complete5_lost"] == 1
        assert changes[f"{prior}_hit1_gained"] == changes[f"{prior}_hit1_lost"] == 1
