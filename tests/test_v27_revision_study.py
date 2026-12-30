"""Offline protocol tests. All stand-in rows stay inside pytest's temporary directory."""
import json
from collections import Counter

import pytest

from scripts import v27_revision_study as study


def rows(path, records):
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records), encoding="utf8")


def trial(root):
    study.prepare(root)
    for arm in study.METHODS:
        rows(root / f"answer-{arm}.jsonl", [
            dict(id=key, body="占位[^1]", notes={"1": [next(iter(card["sources"]))]},
                 memo="占位", seen=["READ_ONLY_MARKER"])
            for key, card in study.cases().items()
        ])
    study.blind(root)
    return json.loads((root / "key.json").read_text("utf8"))


def test_only_method_changes_and_only_followup_changes(tmp_path):
    study.prepare(tmp_path)
    with pytest.raises(ValueError):
        study.prepare(tmp_path)
    tasks = [(tmp_path / f"task-{arm}.txt").read_text("utf8").replace(method, "")
             for arm, method in study.METHODS.items()]
    assert tasks[0] == tasks[1]
    cards = study.cases()
    assert len(cards) == 10 and len({card["event"] for card in cards.values()}) == 8
    assert cards.keys() == study.REPAIR.keys() == study.REQUIRED.keys()
    for key, card in cards.items():
        refs = set(study.REQUIRED[key].replace("/", " ").split())
        assert refs <= card["sources"].keys()
        if key in study.OPTIONAL:
            assert study.OPTIONAL[key] in card["sources"].keys() - refs
        if key in study.COUNTER:
            assert study.COUNTER[key] in refs
    for base, update in study.PAIRS:
        left, right = cards[base], cards[update]
        assert dict(right, sources=left["sources"]) == left
        assert left["sources"].items() < right["sources"].items()
        assert len(left["sources"]) + 1 == len(right["sources"])


def test_reference_coverage_counts_groups_not_marks():
    row = dict(body="“实际过桥”[^1][^2]", notes={"1": ["T2", "T3"], "3": ["T5"]},
               memo="复核", seen=["T2", "T5"])
    result = study.audit("P82", study.cases()["P82"], row)
    assert result["required_groups"] == result["reported_read"] == 2
    assert result["cited_groups"] == 1 and result["missed_groups"] == [["T5"]]
    assert result["unmatched_quotes"] == ["实际过桥"]
    assert result["broken_marks"] == ["2"] and result["detached_notes"] == ["3"]
    assert result["background_omitted"] and result["unreported_read"] == ["T3"]
    row.update(body="字" * 135 + "[^1]", notes={"1": ["T3", "T5"]})
    result = study.audit("P82", study.cases()["P82"], row)
    assert result["length_ok"] and result["cited_groups"] == 2


def test_balanced_blind_review_and_separate_reports(tmp_path):
    key = trial(tmp_path)
    packet = (tmp_path / "blind.txt").read_text("utf8")
    for hidden in ["READ_ONLY_MARKER", *study.METHODS.values(), *study.cases()]:
        assert hidden not in packet
    assert Counter(arm for code, (_, arm) in key["labels"].items() if code.endswith("X")) == {"a": 5, "b": 5}
    assert len(set(map(tuple, key["labels"].values()))) == 20
    placeholder = [dict(id=code, decision="待核", bad=[], new=[], fix=None, why="未评")
                   for code in key["labels"]]
    for channel in ("model", "human"):
        rows(tmp_path / f"review-{channel}.jsonl", placeholder)
        report = study.score(tmp_path, channel)
        assert (tmp_path / f"results-{channel}.json").exists()
        for summary in report.values():
            assert summary["required_groups"] == summary["supplied"] == 22
            assert summary["reported_read"] == summary["fix_assessed"] == 0
            assert summary["decisions"]["待核"] == 10
    with pytest.raises(FileExistsError):
        study.blind(tmp_path)


def test_changed_answers_and_invalid_review_rejected(tmp_path):
    key = trial(tmp_path)
    path = tmp_path / "review-model.jsonl"
    review = dict(id=next(iter(key["labels"])), decision="待核", bad=[], new=["主体"], fix=None, why="未评")
    with pytest.raises(ValueError, match="字段"):
        study.check_review(review)
    rows(path, [review, review])
    with pytest.raises(ValueError, match="重复"):
        study.score(tmp_path)
    rows(path, [review])
    with pytest.raises(ValueError, match="缺题"):
        study.score(tmp_path)
    draft = tmp_path / "answer-a.jsonl"
    draft.write_text(draft.read_text("utf8").replace("占位", "改动"), encoding="utf8")
    with pytest.raises(ValueError, match="已变"):
        study.score(tmp_path)
