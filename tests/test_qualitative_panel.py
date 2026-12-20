"""Reproduce scoring and replay entirely offline. Never launch a model in CI."""

import json
from pathlib import Path

import pytest

PANEL = Path(__file__).resolve().parents[1] / "docs" / "qualitative_v23" / "evaluation"


def test_synthetic_recordings_recompute(monkeypatch):
    monkeypatch.syspath_prepend(str(PANEL))
    import score

    result = score.generate()
    assert result == score.load("metrics.json")
    assert len(result["scores"]) == 8 and len(result["consistency"]) == 12
    assert sum(x["completed"] for x in result["scores"]) == 24
    assert sum(x["returned"] for x in result["scores"]) == 480
    assert all(
        not (x["noise"] or x["bad_quotes"] or x["bad_counter"])
        for x in result["scores"]
    )
    assert not score.valid_quote("重复重复", "重复")
    assert not score.valid_quote("我没去", "我去")
    assert score.valid_quote("𠮷说，我没去", "我没去")
    for topic in "AB":
        for phase in ("open", "counter"):
            a, b = [
                score.load(f"runs/{topic}-{order}-{phase}.json")
                for order in ("mixed", "repeat")
            ]
            assert a["input"] == b["input"]
    check = score.load("mcp_result.json")
    assert check["finished"] and check["coverage"]["received"] == 4
    assert not check["codes_written"] and not check["notes_written"]
    assert {x["kind"] for x in check["insights"]} == {"concept", "compare", "counter"}


def test_recorded_materials_replay_in_studio(monkeypatch):
    monkeypatch.syspath_prepend(str(PANEL))
    import replay

    results = replay.replay()
    assert len(results) == 8 and all(r.get("returned") == 60 for r in results)
    assert results == json.loads((PANEL / "roundtrip.json").read_text("utf8"))
    assert all(r["automatic_approvals"] == 0 for r in results)


def test_no_live_run_without_explicit_switch(monkeypatch):
    monkeypatch.syspath_prepend(str(PANEL))
    monkeypatch.setattr("sys.argv", ["run_live.py"])
    import run_live

    with pytest.raises(SystemExit):
        run_live.run()
