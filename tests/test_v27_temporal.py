"""Fictional changes only. The assertions use no live research library or model."""
import asyncio
import json

import pytest

from scripts.v27_temporal import FAMILIES, cases, dump, events, fetch, prepare
from scripts.v27_temporal_score import audit, blind_cards, evaluate, score, summarize, verified_batch


def item_for(family, variant):
    row = next(x for x in cases().values() if (x["family"], x["variant"]) == (family, variant))
    return dict(row, pin={"revision": "synthetic"})


@pytest.mark.parametrize("family", FAMILIES)
def test_matched_changes_share_initial_values_steps_positions_and_distractors(family):
    one, two, eight = (item_for(family, n) for n in (1, 2, 8))
    assert one["chain"] == two["chain"][:1] == eight["chain"][:1]
    assert two["chain"] == eight["chain"][:2] and len(eight["chain"]) == 8
    for shorter in (one, two):
        for ref, record in shorter["records"].items():
            if record["role"] != "alternative":
                assert eight["records"][ref] == record
        assert len(shorter["text"]) == len(eight["text"])
    for case in (one, two, eight):
        assert case["fields"]["first"]["value"] == case["values"][0]
        assert case["fields"]["now"]["value"] == case["values"][len(case["chain"])]
        assert all(case["text"].count(r["text"]) == 1 for r in case["records"].values())
    # The fourth correction applies immediately for data and ASR, but two
    # announced changes are not yet operative for the rule.
    assert eight["fields"]["on"]["value"] == eight["values"][2 if family == "rule" else 4]
    assert cases() == cases()
    assert cases(42)[eight["id"]]["text"] != eight["text"]


def delivered(item):
    return dict(initial={}, delivered=dict.fromkeys(item["records"]), search=1, read=1, errors=[])


def test_no_credit_for_a_guess_and_no_penalty_for_omitted_reprints_or_background():
    case = item_for("data", "copy")
    result = score(case, delivered(case), dict(first=["32箱", "40"], on=["32箱", "23"], now=["32箱", "40"],
                                               seen=["40", "23"], chain=[]))
    assert result["correct_chain"]
    assert all(f["supported"] for f in result["fields"].values())
    assert summarize([result])["evidence"] == dict(groups=3, initial=0, delivered=3, seen=3, cited_groups=3)
    guessed = score(case, audit(case, []), dict(now=["32箱", "40"], seen=["40"]))
    assert guessed["unseen_claims"] == ["40"]
    now = guessed["fields"]["now"]
    assert now["correct"] and not now["supported"]
    assert "unreceived_citation" in now["tags"] and "missing_delivery" in now["tags"]


def test_substitution_conflict_reprint_and_history_are_separate():
    case = item_for("data", "withdraw")
    result = score(case, delivered(case), dict(first=["撤销", "38"], now=["32箱", "40"], chain=["38>40"]))
    assert result["extra_steps"] == ["38>40"] and not result["correct_chain"]
    assert "lost_history" in result["fields"]["first"]["tags"]
    assert {"old_as_current", "withdrawal_not_preserved"} <= set(result["fields"]["now"]["tags"])
    case = item_for("data", "other")
    assert case["chain"] == []
    ref = next(k for k, v in case["records"].items() if v["role"] == "copy")
    result = score(case, delivered(case), dict(now=["32箱", ref]))
    assert not result["fields"]["now"]["supported"]
    case = item_for("testimony", "late")
    assert case["fields"]["on"]["value"] == "16人"
    result = score(case, delivered(case), dict(now=["争议", "40"], note="只见16人"))
    assert not result["fields"]["now"]["supported"] and not result["both_values_in_note"]
    result = score(case, delivered(case), dict(now=["19人", "40,80"], note="甲说16人，乙说19人，故取乙"))
    assert "dispute_not_preserved" in result["fields"]["now"]["tags"] and result["both_values_in_note"]
    assert item_for("testimony", "early")["fields"]["on"]["value"] == "争议"


@pytest.fixture(scope="module")
def fixture(tmp_path_factory):
    root = tmp_path_factory.mktemp("temporal") / "isolated"
    prepare(root)
    return root


@pytest.mark.parametrize("kind", ["common", "single"])
def test_stdio_client_uses_returned_pin_and_rejects_false_or_out_of_scope_receipts(fixture, kind, capsys):
    root = fixture
    batch = verified_batch(root)
    case = batch["T01"]
    for command in ("search", "read"):
        asyncio.run(fetch(root, kind, command, [case["id"]]))
    calls = list(events(root / f"{kind}-reader.jsonl"))
    output = capsys.readouterr().out
    assert len(calls) == 2 and all(row["body"] in output for row in calls)
    first, read = calls
    trial = audit(case, calls)
    assert not trial["errors"] and set(trial["delivered"]) == set(case["records"])
    assert set(trial["initial"]) < set(trial["delivered"])
    assert not audit(case, [read])["delivered"]
    for field in ("layout", "revision", "relative_path"):
        bad = first["body"].replace(case["pin"][field], "mismatch")
        assert not audit(case, [dict(first, body=bad)])["delivered"]
    raw = json.loads(read["body"])
    raw["parts"][0]["text"] = "假的材料"
    corrupt = audit(case, [first, dict(read, body=dump(raw))])
    assert corrupt["errors"] == [[2, "bad_quotation"]] and corrupt["delivered"] == trial["initial"]
    assert not audit(batch["T02"], [first])["delivered"]
    # A partial submission must keep the missing cases in the denominator.
    answers = root / f"{kind}-answers.jsonl"
    answers.write_text(dump(dict(id="T01", now=["青禾渠", "37"], chain=["58>37"])) + "\n", "utf8")
    summary = evaluate(root, batch, kind)
    assert summary["submitted"] == 1 and summary["fields"] == 60 and summary["supported"] == 1


def test_masked_review_has_no_solution_or_connection_labels(tmp_path):
    batch = {"T20": item_for("data", "copy")}
    for name in ("single", "common"):
        (tmp_path / f"{name}-reader.jsonl").touch()
        response = dict(id="T20", first=["32箱", "40"], note="七月首报")
        (tmp_path / f"{name}-answers.jsonl").write_text(dump(response), "utf8")
        evaluate(tmp_path, batch, name)
    blind_cards(tmp_path, batch)
    raw = (tmp_path / "blind.json").read_text("utf8")
    assert len(json.loads(raw)[0]["answers"]) == 2
    for word in ("common", "single", "expected", "required", "revision", "supported", "delivered"):
        assert word not in raw


def test_preparation_does_not_reuse_existing_config_or_folder(tmp_path):
    with pytest.raises(FileExistsError):
        prepare(tmp_path)
