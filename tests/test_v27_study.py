"""Prove study isolation and scoring on tiny, invented observations."""

from collections import Counter
import json

import pytest

from scripts import v27_claim_study as study
from scripts.score_v27_claims import summarize


def test_disjoint_material_delivery_and_two_counterbalanced_rounds():
    raw = study.lines(study.corpus())
    rows = list(study.plans())
    assert len(rows) == 26
    count = Counter()
    for arm, rep, questions in rows:
        packet = study.plan_inputs(arm, rep, questions, raw)
        for case, item in zip(questions, packet, strict=True):
            count[arm, case["id"]] += 1
            assert set(item) <= {"id", "question", "materials"}
            if arm not in ("J2", "J3"):
                assert "materials" not in item
                continue
            assert item["materials"]
            for key, text in item["materials"].items():
                assert raw[key] == text
            assert set(case["required"]) <= item["materials"].keys()
            if arm == "J3":
                assert set(case["distractors"]) <= item["materials"].keys()
    assert set(count.values()) == {2}
    assert sum(count.values()) == 260


@pytest.mark.parametrize("arm", ["J2", "J3", "R1", "R7"])
def test_tool_enforcement_is_server_side(tmp_path, arm):
    group = study.TASKS[:6] if arm.startswith("J") else study.route_cases()
    path = tmp_path / "log.jsonl"
    run = study.Session(arm, 1, group, path, study.lines(study.corpus()), lambda _: 1)

    def blocked(_):
        raise AssertionError("disallowed lookup reached the index")

    assert "tasks" in run.call(["start"], blocked)
    for method in ("semantic", "hybrid", "rank"):
        assert "error" in run.call([method, "任意"], blocked)
    assert "format_error" in run.call(["finish", "{}"], blocked)
    assert not run.done
    reply = {str(q["id"]): dict(text="暂无依据", refs=[], change="补证", verdict="证据不足") for q in group}
    assert run.call(["finish", json.dumps(reply)], blocked)["submitted"]
    assert "error" in run.call(["read", "T01"], blocked)
    assert '"format_error"' in path.read_text(encoding="utf8")


def test_unsupported_and_refusal_are_separate():
    sample = dict(
        necessary=2,
        counter=1,
        missing_delivery=["X:1"],
        missing_citation=["X:1"],
        not_cited_counter=["X:1"],
        undelivered=[],
        tags=[],
        match=False,
        equivalent=False,
    )
    result = summarize(
        [
            dict(sample, verdict="证据不足", answer=dict(verdict="支持", refs=["Y:1"])),
            dict(sample, verdict="支持", answer=dict(verdict="证据不足", refs=[])),
        ]
    )
    assert result["retreat"] == result["false_confirmation"] == result["confirm_absent"] == 1
    assert result["targets"] == 4 and result["counter_missing"] == 2
