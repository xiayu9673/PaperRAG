"""All ratings in these tests are fictional, unrelated to any actual judgments."""
import csv

import pytest

from scripts import v27_calibrate_errors as e
from scripts.v27_calibrate import COLUMNS, VERSION


@pytest.fixture
def batch():
    cards = {i: e.excerpt("问题", {"行": "原文"}, "正文末句", "答句") for i in ("E01", "E02", "E04")}
    judges = {i: dict(tags=tags, note="隐去", missing_delivery=[], undelivered=[])
              for i, tags in (("E01", []), ("E02", ["误释"]))}
    return e.Paper("v2", cards, judges), {"E01": {"event": "A"}, "E02": {"event": "A"},
                                          "E04": {"event": "B", "comment": "文字意见"}}


def test_excerpt_blind_and_versioned(batch, tmp_path):
    paper, origin = batch
    e.prepare(paper, tmp_path / "paper")
    html = (tmp_path / "paper/独立判读.html").read_text("utf8")
    assert html.count('aria-label="误释"') == 3 and 'aria-label="错引"' not in html
    assert "隐去" not in html and "文字意见" not in html
    assert not e.scores_for(paper, [tmp_path / "paper/独立判读空表.csv"])
    path = tmp_path / "score.csv"
    for fields in ({"错引": "否"}, {"编号": "H01"}, {VERSION: "old"}):
        with path.open("w", newline="", encoding="utf8") as f:
            writer = csv.DictWriter(f, COLUMNS + [VERSION])
            writer.writeheader()
            writer.writerow({"编号": "E01", VERSION: paper.version, **fields})
        with pytest.raises(ValueError):
            e.scores_for(paper, [path])


def test_groups_and_free_text_labels_are_isolated(batch):
    paper, origin = batch
    human = {"E01": {"误释": "是"}, "E02": {"误释": "否"}, "E04": {"误释": "是"}}
    historical = e.compare(paper, origin, human)
    assert historical["A"]["counts"]["FP"] == historical["A"]["counts"]["FN"] == 1
    assert historical["B"]["counts"]["unrated"] == 1
    assert historical["B"]["counts"]["paired"] == 0
    fresh = e.compare(paper, origin, human, {"E01": {"误释": "无法判断"}, "E04": {"误释": "否"}})
    assert fresh["A"]["counts"]["unrated"] == 2
    assert fresh["B"]["counts"]["FN"] == 1
    assert historical == e.compare(paper, origin, human)
    empty = e.compare(paper, origin, {})
    assert empty["A"]["counts"]["missing"] == 2 and empty["B"]["counts"]["missing"] == 1
