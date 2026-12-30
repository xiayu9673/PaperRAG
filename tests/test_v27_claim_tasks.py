"""Validate the synthetic answer key without invoking a model or an index."""

from collections import Counter
import re

from scripts import v27_claim_tasks as claims
from scripts import v27_route_tasks as routes


def test_route_pilot_preserves_every_document_and_all_six_evidence_sets():
    docs = claims.corpus()
    originals = {name: body for name, (_, body) in routes.corpus().items()}
    assert {name: text for name, text in docs.items() if name.startswith("F")} == originals
    for task, expected in zip(claims.TASKS[:6], routes.codebook(), strict=True):
        assert task["split"] == "dev"
        assert set(task["required"]) == {f"{name}:1" for name in expected}


def test_splits_have_distinct_claims_balanced_verdicts_and_no_shared_sources():
    assert [task["id"] for task in claims.TASKS] == list(range(1, 31))
    assert len({task["claim"] for task in claims.TASKS}) == 30
    labels = {"支持", "仅部分支持", "反驳", "证据不足"}
    sources = {}
    for task in claims.TASKS:
        for field in ("claim", "category", "strongest", "change"):
            assert task[field].strip()
        assert task["verdict"] in labels
        group = task["split"]
        for location in task["required"] + task["distractors"]:
            doc = location.partition(":")[0]
            assert sources.setdefault(doc, group) == group
    for start, split in ((6, "validation"), (18, "holdout")):
        tasks = claims.TASKS[start:start + 12]
        assert {task["split"] for task in tasks} == {split}
        assert Counter(task["verdict"] for task in tasks) == dict.fromkeys(labels, 3)
    assert {key for key in claims.corpus() if key.startswith("T")} <= sources.keys()


def test_locations_are_one_based_nonempty_and_counterevidence_is_delivered():
    docs = claims.corpus()
    assert all(re.fullmatch(r"[FT][0-9]{2}", doc) for doc in docs)
    lines = {
        f"{doc}:{num}": text
        for doc, body in docs.items()
        for num, text in enumerate(body.splitlines(), 1)
    }
    for task in claims.TASKS:
        assert task["required"] and task["distractors"]
        for field in ("required", "counter", "distractors"):
            refs = task[field]
            assert isinstance(refs, list) and len(refs) == len(set(refs))
            for ref in refs:
                assert lines[ref].strip(), (task["id"], ref)
        assert set(task["counter"]) <= set(task["required"])
        assert set(task["required"]).isdisjoint(task["distractors"])
        if task["verdict"] == "反驳":
            assert task["counter"]


def test_long_interviews_and_single_exception_among_reprints():
    docs = claims.corpus()
    for index, doc, line, detail in ((7, "T58", 7, "自个儿的卡"), (19, "T01", 6, "没人接")):
        body = docs[doc]
        assert len(re.findall(r"[一-龥]", body)) >= 1000
        assert len(body.splitlines()) >= 9
        assert f"{doc}:{line}" in claims.TASKS[index - 1]["required"]
        assert detail in body.splitlines()[line - 1]
    night_school = claims.TASKS[19]
    assert night_school["counter"] == ["T14:1"]
    copies = {ref.partition(":")[0] for ref in night_school["distractors"]}
    assert len(copies) >= 3
    assert all("全勤" in docs[key] for key in copies)
    assert sum("请假未到" in body for body in docs.values()) == 1
