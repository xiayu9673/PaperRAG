"""Frozen transfer check, counterfactual evidence removal and side symmetry."""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from dataclasses import replace

from docs.interview_semantics import support as archived
from paper_rag.consistency import focused

from .cards import HERE
from .inputs import Entry, Opinion, load, prompt_case
from .narrow import narrow
from .prototype import current, local
from .run import count, diff, evaluate, grade, offline


def held_back():
    # Restore reference and agent numbering of right-side supplements. The prompt
    # randomised orientation and per-question supplement order in the original run.
    client = archived.transport.Client("codex", archived.MODELS["codex"], "offline")
    for i in range(6):
        request = archived.Cited(i)
        response = archived.replay(client, request)
        assert len(response) == 6
        for k, v in response.items():
            gold = request.data[k]
            assert v["ok"] and len(v["labels"]) == 1
            rows = {str(j + 1): ["R", text] for j, (_title, text) in enumerate(gold["options"])}
            assert len(rows) <= 2 and all("!DENIED" not in t for s, t in rows.values())
            given = prompt_case(
                dict(primary=gold["body"], media=["访", "规" if gold["domain"] == "规" else "访"], rows=rows)
            )
            assert set(v["used"]) <= set(rows)
            assert len(v["used"]) <= 2 and v["labels"][0] in "TCRUN"
            yield Entry(
                "held",
                k,
                k[0],
                given,
                Opinion(gold["expect"], tuple(sorted(archived.minimum(gold)))),
                {"equal": Opinion(v["labels"][0], tuple(v["used"]))},
            )


def triage(e, op):
    g = e.given
    _, a = local(g, op.picks)
    gate = current(g, op, a)
    return {
        "raw": (op, "保留原回执"),
        "gate": gate,
        "time": narrow(g, op, gate, recover=False),
        "agree": narrow(g, op, gate, temporal=False),
        "narrow": narrow(g, op, gate),
    }


def mirror(op):
    s, k = op.gap
    return replace(op, gap=({"L": "R", "R": "L"}.get(s, s), k))


def replay(e, op):
    g = e.given
    swap = replace(e, given=replace(g, pair=g.pair[::-1]))
    original = triage(e, op)
    reverse = triage(swap, mirror(op))
    row = (
        evaluate(e)
        if e.suite == "held"
        else dict(name=e.name, truth=dict(label=e.gold.label, gap=e.gold.gap), modes={})
    )
    row["order_error"] = []
    row["group"] = e.family
    for tag, (v, reason) in original.items():
        row["modes"][tag] = grade(e, v, reason)
        if v != mirror(reverse[tag][0]):
            row["order_error"].append(tag)
    if e.suite == "held":
        for outcome in row["modes"].values():
            outcome["passed"] = outcome["complete"] and outcome["label_ok"]
    return row


def withdrawn(entries):
    cases = defaultdict(list)
    for e in entries:
        if e.suite == "main":
            cases[e.name.split("/")[1]].append(e)
    out = []
    for name, versions in cases.items():
        if {v.gold.label == "U" for v in versions} != {True, False}:
            continue
        ok, missing = sorted(versions, key=lambda v: v.gold.label == "U")
        if len(ok.gold.picks) > 2:
            continue
        src = ok.readings["full"]
        assert src.label != "U"
        permitted = missing.given.snapshot["units"]
        allowed = tuple(i for i in src.picks if i in permitted)
        # A deliberately defective fresh decision about the smaller packet.
        action = replace(src, picks=allowed)
        sides = missing.gold.gap
        # Never reuse a stale run or ticket. Exercise the product's mandatory
        # condition check separately from the unmarked text-only experiment.
        entry = dict(
            type="gap",
            gap_id="active",
            side=sides[0],
            purpose={
                "人": "identity",
                "阶段": "stage",
                "口径": "measure",
                "时效": "date",
                "例外": "exception",
                "控制": "custody",
                "范围": "scope",
            }[sides[1]],
            cause="unselected",
            required=True,
        )
        block = focused.mandatory({"refs": []}, [entry], {})
        assert len(block) == 1 and block[0]["cause"] == "unselected"
        predicted = triage(missing, action)
        out.append(
            dict(
                name=name,
                original=src.label,
                dropped=len(src.picks) - len(allowed),
                unmarked={k: v.label for k, (v, _) in predicted.items()},
                declared_block=block[0],
            )
        )
    assert len(out) == 22
    return out


def execute():
    entries, _ = load()
    extra = list(held_back())
    assert len(extra) == 36
    groups = defaultdict(list)
    for e in [*entries, *extra]:
        for tag, op in e.readings.items():
            if tag == "search":
                continue
            groups[e.suite + "/" + tag].append(replay(e, op))
    follow = {}
    for n, rows in groups.items():
        s = count(rows)
        out = dict(
            scores=s,
            gate_to_narrow=diff(rows, "gate", "narrow"),
            raw_to_narrow=diff(rows, "raw", "narrow"),
            order_changed={m: [x["name"] for x in rows if m in x["order_error"]] for m in ["gate", "narrow"]},
        )
        if n.startswith("main/"):
            clusters = defaultdict(list)
            for r in rows:
                clusters[r["name"].split("/")[1]].append(r)
            pairs = [p for p in clusters.values() if {r["truth"]["label"] == "U" for r in p} == {True, False}]
            assert len(pairs) == 22
            out["paired"] = {m: sum(all(r["modes"][m]["passed"] for r in pair) for pair in pairs) for m in s}
        follow[n] = out
    d = withdrawn(entries)
    return dict(
        experiments=follow,
        withdrawals=d,
        withdrawal_blocks={k: sum(x["unmarked"][k] == "U" for x in d) for k in d[0]["unmarked"]},
    ), groups


if __name__ == "__main__":
    sys.addaudithook(offline)
    numbers, rows = execute()
    for name, o in numbers["experiments"].items():
        print(
            name,
            {
                m: (s["passed"], s["unsafe"], s["overdefer"])
                for m, s in o["scores"].items()
                if m in ("raw", "gate", "time", "agree", "narrow", "native", "native+")
            },
        )
    print(numbers["withdrawal_blocks"])
    for name, o in [("followup.json", numbers), ("followup_rows.json", rows)]:
        path = HERE / name
        data = (
            json.dumps(o, sort_keys=True, ensure_ascii=False, indent=1 if name == "followup.json" else None)
            + "\n"
        )
        if sys.argv[1:] == ["--write"]:
            path.write_text(data, encoding="utf8")
        elif sys.argv[1:] == ["--verify"]:
            assert path.read_text(encoding="utf8") == data
        else:
            raise ValueError("use --write or --verify")
