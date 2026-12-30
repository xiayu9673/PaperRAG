"""Checks for the route-study controls and synthetic labels, without an LLM."""

import json

from scripts import compare_v27_facts, v27_literal_audit, v27_route_tasks, v27_trial


def test_frozen_synthetic_position_answers():
    originals, cases = v27_literal_audit.cases()
    targets = v27_literal_audit.gold(originals, cases)
    assert len(targets) == 136
    assert sum(map(len, targets)) == 147
    assert list(map(len, targets[-8:])) == [7, 2, 3, 3, 2, 1, 1, 0]
    for (project, _, query), hits in zip(cases, targets, strict=True):
        for name, start, end in hits:
            assert originals[project][name][start:end] == query


def test_no_ranker_derived_labels_or_nonexistent_source_ids():
    docs = v27_route_tasks.corpus()
    assert len(docs) == 64
    assert all(len(text.splitlines()) == 1 for key, text in docs.values())
    ids = v27_route_tasks.codebook()
    assert len(ids) == 6 and len({i for row in ids for i in row}) == 13
    for query, expected in compare_v27_facts.GOLD:
        assert sorted(expected) == sorted(key for key, text in docs.values() if query in text)


def test_hidden_or_unread_sources_cannot_count_as_evidence(tmp_path):
    run = v27_trial.Run("R1", tmp_path / "trial.jsonl", lambda _: 1)

    def search(cmd, routes):
        assert list(routes) == ["text"]
        return dict(hits=[["F00", 1, "合成材料"]])

    for _ in range(v27_trial.REQUESTS):
        run.perform(["text", "材料"], search)
    assert "error" in run.perform(["text", "越限"], search)
    answers = {
        str(n): dict(sources=ids, finding="未取得证据")
        for n, ids in enumerate(v27_route_tasks.codebook(), 1)
    }
    assert run.perform(["finish", json.dumps(answers)], search)["submitted"]
    assert "error" in run.perform(["read", "F00"], search)
    (result,) = v27_trial.report(tmp_path)
    assert result["issues"] == 13 and result["complete"] == 0 and result["recovered"] == 0

    shared, labels = v27_trial.blind_pack(tmp_path)
    assert len(shared["replies"]) == len(labels) == 6
    assert all("arm" not in reply and "session" not in reply for reply in shared["replies"])
