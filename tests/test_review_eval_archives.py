"""Local reproducibility checks for separately archived development panels."""

import json
from pathlib import Path

import pytest

from paper_rag.feedback import InputProblem
from paper_rag.review_eval import evaluate, snapshot
from paper_rag.review_eval.align import digest, encode
from paper_rag.review_eval.offline import main, parse_reference, restore


def test_original_pilot_scores_and_offline_cli(tmp_path, monkeypatch):
    from docs.review_eval.pilot import observe

    file = Path(__file__).resolve().parents[1] / "docs/review_eval/annotation_example.jsonl"
    rows = parse_reference(file.read_text(encoding="utf8"))
    base = rows[0]
    snap = snapshot(
        project=base["project"],
        doc=base["doc"],
        version=base["version"],
        segments=[{"id": r["segment_id"], "original": r["text"], "candidate": r["text"]} for r in rows],
    )
    for mode, expected in (("empty", 0), ("names", 6), ("aliases", 7)):
        predictions, _ = observe(mode)
        scores, _ = evaluate(snap, rows, proposals=predictions)
        assert scores["body"]["correction"]["tp"] == expected
    src = tmp_path / "candidate.json"
    src.write_text(encode(snap), encoding="utf8")

    def cli(action, path, out, *args):
        monkeypatch.setattr("sys.argv", ["eval", action, str(path), "--out", str(tmp_path / out), *args])
        main()

    cli("score", src, "first", "--reference", str(file))
    run = tmp_path / "first/run.json"
    cli("replay", run, "second")
    assert (tmp_path / "first/report.json").read_bytes() == (tmp_path / "second/report.json").read_bytes()
    cli("template", run, "blank")
    assert not any(
        r["reviewed"]
        for r in parse_reference((tmp_path / "blank/reference.jsonl").read_text(encoding="utf8"))
    )
    with pytest.raises(SystemExit):
        cli("score", src, "first")
    tampered = json.loads(run.read_text(encoding="utf8"))
    tampered["record"]["reference_points"][0]["start"] = 99
    tampered["checksum"] = digest({k: v for k, v in tampered.items() if k != "checksum"})
    with pytest.raises(InputProblem):
        restore(tampered)


def test_replay_legacy_experiment_without_writing_or_new_inference(monkeypatch, capsys):
    from docs.review_eval.architecture_v1 import score

    verified = []

    def check(name, obj):
        frozen = Path(score.__file__).with_name(name)
        assert json.loads(json.dumps(obj)) == json.loads(frozen.read_text(encoding="utf8"))
        verified.append(name)

    monkeypatch.setattr(score, "write", check)
    score.main()
    assert verified == ["metrics.json", "audit.json"]
