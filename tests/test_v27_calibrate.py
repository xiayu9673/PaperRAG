"""All submissions, judges and human choices in these tests are synthetic."""

import csv
import json

import pytest

from scripts import v27_calibrate as c
from scripts.v27_calibrate_form import prepare


def write(root, name, obj):
    (root / name).write_text(json.dumps(obj, ensure_ascii=False), encoding="utf8")


def table(path, rows, version=None):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, c.COLUMNS + ([c.VERSION] if version else []))
        writer.writeheader()
        for row in rows:
            writer.writerow(dict(row, **{c.VERSION: version}) if version else row)
    return path


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    root = tmp_path / "rating"
    root.mkdir()
    docs = {f"D{i}": f"原文{i}</article><script>bad()</script>" for i in range(6)}
    tasks = [
        {
            "id": i,
            "split": "holdout" if i else "dev",
            "claim": f"主张{i}",
            "required": [f"D{i}:1"],
            "distractors": [],
            "verdict": "预标不可见",
        }
        for i in range(6)
    ]
    monkeypatch.setattr(c, "TASKS", tasks)
    monkeypatch.setattr(c, "corpus", lambda: docs)
    pack, rows, key = [], [], {}
    flags = {}
    for i, task in enumerate(tasks[1:], 1):
        answer = {"verdict": "判定", "text": f"答{i}", "refs": task["required"], "change": "条件"}
        note = "模型备注不可见" if i < 3 else ""
        tags = ["误释", "额外发现"] if i < 3 else []
        if tags:
            flags[str(i)] = {"tags": tags, "note": note}
        key[f"H{i:02}"] = blind = f"holdout-{i}"
        pack.append(
            {"task": task, "evidence": {f"D{i}:1": docs[f"D{i}"]}, "answers": [dict(code=i, **answer)]}
        )
        rows.append(
            {
                "id": i,
                "arm": "J1",
                "blind_id": blind,
                "answer": answer,
                "split": "holdout",
                "tags": tags,
                "note": note,
                "missing_delivery": [],
                "undelivered": [],
            }
        )
    # Some R answer rows carry the split of the repeated event.
    rows.append(dict(rows[0], arm="R7", blind_id="routes-1"))
    write(root, "manual-key.json", key)
    write(root, "holdout.json", pack)
    write(root, "answers.json", rows)
    write(root, "holdout-review.json", {"reviewed": [1, 2, 3, 4], "flags": flags})
    (root / "holdout.txt").write_text("模型评分提示", encoding="utf8")
    table(root / "独立评分空表.csv", [{"编号": h} for h in key])
    return root


def test_blind_export_and_empty_import(fixture, tmp_path):
    paper = c.load_paper(fixture)
    out = tmp_path / "new"
    prepare(paper, out, ["H02"])
    page = (out / "独立判读.html").read_text(encoding="utf8")
    assert 'id="H02"' in page and "原文2" in page and "答2" in page
    assert "bad()</script>" not in page and "default-src 'none'" in page
    assert not any(v in page for v in ["H01", "答1", "预标不可见", "模型备注不可见", "J1", "holdout-2"])
    scores = c.import_scores(paper, [fixture / "独立评分空表.csv", out / "独立判读空表.csv"])
    report = c.calibrate(paper, scores)
    assert not scores and not report["paired_items"] and "未校准" in c.render_report(report)
    assert "分母 0" in c.render_report(report)
    with pytest.raises(FileExistsError):
        prepare(paper, out)


def test_partial_disagreements_and_exclusions(fixture, tmp_path):
    paper = c.load_paper(fixture)
    sheet = table(
        tmp_path / "part.csv",
        [
            {"编号": "H01", "误释": "否", "有价值的额外发现": "有", "说明与依据": "两行,\n依据"},
            {"编号": "H02", "误释": "1", "漏关键反例": "不可判断", "不当退回": "是"},
            {"编号": "H03", "误释": "是", "漏关键反例": "?", "不当确认": "0"},
            {"编号": "H04", "误释": "无"},
            {"编号": "H05", "误释": "0", "复核分钟": "0.5"},
        ],
        paper.version,
    )
    second = table(tmp_path / "more.csv", [{"编号": "H03", "正文越界": "否"}], paper.version)
    scores = c.import_scores(paper, [sheet, second, sheet])
    result = c.calibrate(paper, scores)
    assert result["paired_cases"] == 4 and result["paired_items"] == 6
    counts = result["by_label"]
    assert counts["误释"] == {
        "TP": 1,
        "FP": 1,
        "FN": 1,
        "TN": 1,
        "missing": 0,
        "uncertain": 0,
        "unrated": 1,
        "negatives": 2,
        "positives": 2,
        "paired": 4,
    }
    assert counts["漏关键反例"]["uncertain"] == 2
    assert counts["不当确认"]["unrated"] == counts["不当退回"]["unrated"] == 1
    assert counts["有价值的额外发现"]["TP"] == 1
    assert [(d["id"], d["kind"]) for d in result["disagreements"]] == [("H01", "FP"), ("H03", "FN")]
    assert "| 误释 | 4 | 1/2 | 1/2 |" in c.render_report(result)
    assert scores["H01"]["说明与依据"] == "两行,\n依据"


def test_legacy_and_prompt_version_binding(fixture, tmp_path):
    paper = c.load_paper(fixture)
    rows = [{"编号": "H01", "错引": "是"}]
    old = table(tmp_path / "old.csv", rows)
    current = table(tmp_path / "current.csv", rows, paper.version)
    with pytest.raises(ValueError, match="旧表"):
        c.import_scores(paper, [old])
    assert c.import_scores(paper, [old], paper.version) == {"H01": {"错引": "是"}}
    (fixture / "holdout.txt").write_text("改版", encoding="utf8")
    revised = c.load_paper(fixture)
    with pytest.raises(ValueError, match="版本"):
        c.import_scores(revised, [current])
    with pytest.raises(ValueError, match="旧表"):
        c.import_scores(revised, [old], paper.version)


@pytest.mark.parametrize(
    "bad",
    [
        [{"编号": "H00"}],
        [{"编号": "H01"}, {"编号": "H01"}],
        [{"编号": "H01", "误释": "2"}],
        [{"编号": "H01", "复核分钟": "NaN"}],
        [{"编号": "H01", "复核分钟": "-1"}],
    ],
)
def test_reject_ambiguous_imports(fixture, tmp_path, bad):
    paper = c.load_paper(fixture)
    with pytest.raises(ValueError):
        c.import_scores(paper, [table(tmp_path / "bad.csv", bad, paper.version)])


def test_conflicting_batches(fixture, tmp_path):
    paper = c.load_paper(fixture)
    paths = [
        table(tmp_path / f"{v}.csv", [{"编号": "H01", "错引": v}], paper.version) for v in ("是", "否")
    ]
    with pytest.raises(ValueError, match="冲突"):
        c.import_scores(paper, paths)


@pytest.mark.parametrize(
    "name,mutate",
    [
        ("manual-key.json", lambda a: a.update(H01="holdout-2")),
        ("holdout.json", lambda a: a[0]["evidence"].update({"D1:1": "改文"})),
        ("holdout.json", lambda a: a[0]["answers"][0].update(text="改答")),
        ("answers.json", lambda a: a[1].update(tags=[])),
        ("holdout-review.json", lambda a: a.update(reviewed=[1, 2, 2])),
    ],
)
def test_wrong_event_source_answer_or_judge(fixture, name, mutate):
    data = c.read(fixture, name)
    mutate(data)
    write(fixture, name, data)
    with pytest.raises(ValueError):
        c.load_paper(fixture)


def test_cross_split_source_overlap(fixture):
    c.TASKS[0]["required"] = ["D1:2"]
    with pytest.raises(ValueError, match="来源"):
        c.load_paper(fixture)
