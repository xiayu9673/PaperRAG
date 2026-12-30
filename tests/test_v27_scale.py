"""Regression checks for the synthetic scale benchmark and its comparison rules."""

from __future__ import annotations

import copy
import json
import os
from collections import Counter

import pytest

from scripts import benchmark_v27_scale as scale


def test_fixed_ids_across_scales_and_group_sampling():
    settings = dict(groups=5, rounds=20, mcp_rounds=20, connections=["engine", "project"], cases=["id", "three"])
    for n in (100, 1000, 10000):
        plan = list(scale.workload(n, **settings))
        assert len(plan) == 900
        assert Counter(entry[1] for entry in plan) == {"engine": 300, "project": 600}
        for group in range(5):
            samples = [
                [i for g, c, k, _, i, arm in plan if (g, c, k, arm) == (group, conn, case, "new")]
                for conn, case in (("engine", "id"), ("project", "id"), ("project", "three"))
            ]
            assert samples[0] == samples[1] == samples[2]
            assert len(set(samples[0])) == 20
        for new, repeated, filtered in zip(plan[::3], plan[1::3], plan[2::3], strict=True):
            assert new[:-1] == repeated[:-1] == filtered[:-1]
            assert (new[-1], repeated[-1], filtered[-1]) == scale.ARMS
    opts = [scale.options("样本甲", 7, "project", "three", arm) for arm in scale.ARMS]
    assert opts[0] == opts[1]
    assert opts[2] == opts[0] | {"doc_filter": "record-00007.txt"}
    assert opts[0]["query"] == "JH-35007B"
    assert opts[0]["queries"] == ["JH-35007B 工程决算", "JH-35007B 实际支出"]
    assert scale.body(7, 0) != scale.body(7, 1)
    assert all(scale.code(7) in scale.body(7, project) for project in (0, 1))


@pytest.fixture(scope="module")
def report(tmp_path_factory):
    config = tmp_path_factory.mktemp("isolated") / "config.toml"
    config.write_text("not a user config", encoding="utf8")
    with pytest.MonkeyPatch.context() as env:
        env.setenv("PAPER_RAG_CONFIG", str(config))
        env.setenv("PAPER_RAG_LOCKED_PROJECT", "unrelated")
        result = scale.run(sizes=[100], rounds=2, mcp_rounds=1, cases=scale.CASES)
        assert os.environ["PAPER_RAG_CONFIG"] == str(config)
        assert os.environ["PAPER_RAG_LOCKED_PROJECT"] == "unrelated"
        assert config.read_text(encoding="utf8") == "not a user config"
        assert str(config) not in json.dumps(result)
        return result


def test_all_handlers_replay_and_recalculate_original_scale_format(report):
    result, = report["results"]
    assert result["failed"] == 0
    # Fixture digest is independent of temporary paths, SQL row stamps and host.
    assert result["design_sha256"] == "3c21a3d908a8de75c58c0189b870e381e497451032012e467edab62fa8dc30d3"
    assert len(result["cells"]) == 39
    rows = result["rows"]
    assert len(rows) == 48
    for new, repeated, filtered in zip(rows[::3], rows[1::3], rows[2::3], strict=True):
        assert new["signature"] == repeated["signature"]
        assert new["visible_signature"] == repeated["visible_signature"]
        for row in (new, repeated, filtered):
            assert row["engine_calls"] == (3 if row["case"].startswith("three") else 1)
            assert not row["errors"] and row["bad_scope"] == 0
            assert row["chars"] > 0 and row["peak_mib"] > 0 and row["cpu_ms"] >= 0
        if new["case"] == "exact":
            assert not new["rerank_candidates"]
    legacy = [{k: v for k, v in r.items() if k not in {"errors", "visible_signature"}} for r in rows]
    assert scale.summarize(legacy) == result["cells"]
    assert scale.distribution(range(1, 21)) == {"n": 20, "p50": 10.5, "p95": 19}
    assert scale.distribution([2, 1, 3, 4, 500])["p95"] == 500


def test_comparison_uses_raw_observations_and_rejects_drift(report):
    sample = copy.deepcopy(report)
    sample["results"][0]["cells"].clear()
    changes = scale.compare(report, sample)
    assert len(changes) == 39
    assert all(change["delta_p95_pct"] == 0 for change in changes)
    for key, replacement in (("signature", "changed"), ("visible_signature", "changed"),
                             ("failed", True), ("code", "wrong"), ("group", 1)):
        changed = copy.deepcopy(sample)
        changed["results"][0]["rows"][0][key] = replacement
        with pytest.raises(ValueError):
            scale.compare(report, changed)
    sample["results"][0]["rows"].pop()
    with pytest.raises(ValueError):
        scale.compare(sample, sample)


def test_failures_are_reported_even_when_the_right_id_is_visible(monkeypatch):
    from paper_rag.indexer import DualKnowledgeEngine

    search = DualKnowledgeEngine.search_primary
    count = 0

    def corrupted(self, query, **kwargs):
        nonlocal count
        if query == "预热":
            return search(self, query, **kwargs)
        count += 1
        # Leave the correct first row intact. Change only a second hit or its source.
        kwargs.pop("doc_filter", None)
        hits = search(self, query, **kwargs)
        if count == 1:
            hits[1].project = "样本乙"
        elif count == 2:
            hits[1], hits[2] = hits[2], hits[1]
        return hits

    monkeypatch.setattr(DualKnowledgeEngine, "search_primary", corrupted)
    data = scale.run(sizes=[20], rounds=1, connections=["engine"], cases=["id"])
    result, = data["results"]
    first, repeat, filtered = result["rows"]
    assert result["failed"] == 3
    assert first["errors"] == ["scope"]
    assert repeat["errors"] == ["repeat_order"]
    assert "filter" in filtered["errors"] and filtered["bad_scope"] > 0


def test_fail_closed_for_empty_cells_or_an_unexpected_checkout(tmp_path):
    for args in (dict(sizes=[101]), dict(rounds=51, sizes=[100]), dict(groups=0),
                 dict(connections=["engine"], cases=["three"]), dict(cases=["id", "id"])):
        with pytest.raises(ValueError):
            scale.run(**args)
    with pytest.raises(RuntimeError, match="import location"):
        scale.run(root=tmp_path)
    assert not list(tmp_path.iterdir())
