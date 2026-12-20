"""Offline, deterministic three-way comparison. No configured environment, model or network required."""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from dataclasses import asdict
from pathlib import Path

from .inputs import load
from .prototype import (
    CONFLICT,
    alternative,
    combine,
    current,
    local,
    select,
)

HERE = Path(__file__).resolve().parent


def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.bind", "socket.sendto", "subprocess.Popen"}:
        raise RuntimeError("Offline experiment")


def grade(e, op, reason):
    expected = e.gold
    right = op.label == expected.label
    cites = set(expected.picks) <= set(op.picks)
    if e.suite == "far":
        passed = right and cites
    elif op.label == "U":
        passed = right and expected.gap == op.gap
    else:
        passed = right and cites
    return dict(**asdict(op), reason=reason, label_ok=right, complete=cites, passed=passed)


def evaluate(e):
    g = e.given
    row = dict(name=e.name, group=e.family, truth=asdict(e.gold), menu=g.menu, modes={})
    methods = row["modes"]
    shortlist = select(g)
    for tag, ids in [("native", shortlist), ("supplied", e.gold.picks)]:
        if len(ids) > 2:
            continue
        before, _ = local(g, ids)
        methods[tag] = grade(e, before, "本机关联判断")
        methods[tag + "+"] = grade(e, *alternative(g, ids, before))
    for tag, op in e.readings.items():
        before, assessment = local(g, op.picks)
        gate = current(g, op, assessment)
        methods[tag + "/agent"] = grade(e, op, "原回执")
        methods[tag + "/same"] = grade(e, before, "本机取相同引文")
        methods[tag + "/same+"] = grade(e, *alternative(g, op.picks, before))
        methods[tag + "/gate"] = grade(e, *gate)
        methods[tag + "/joint"] = grade(e, *combine(g, op, gate))
    return row


def count(rows):
    stats = defaultdict(Counter)
    for r in rows:
        y = r["truth"]["label"]
        for m, p in r["modes"].items():
            k = p["label"]
            u = k == "U"
            d = y == "U"
            alert = k in CONFLICT
            stats[m].update(
                {
                    "n": 1,
                    "label": int(p["label_ok"]),
                    "passed": int(p["passed"]),
                    "missing_citation": int(not d and p["label_ok"] and not p["complete"]),
                    "misplaced": int(d and u and not p["passed"]),
                    "missing": int(d),
                    "blocked": int(d and u),
                    "unsafe": int(d and not u),
                    "unsafe_N": int(d and k == "N"),
                    "unsafe_alert": int(d and alert),
                    "overdefer": int(not d and u),
                    "false_alarm": int(y == "N" and alert),
                    "correct_alert": int(y in CONFLICT and k == y),
                    "alerts": int(y in CONFLICT),
                    "false_N": int(y in CONFLICT and k == "N"),
                    "U": int(u),
                    "solved": int(not d and p["passed"]),
                    "budget": int(r["truth"]["gap"][1] == "额度"),
                    "overrun": int(r["truth"]["gap"][1] == "额度" and not u),
                }
            )
    return dict(stats)


def diff(rows, orig, new):
    names = lambda a, b: [
        r["name"]
        for r in rows
        if orig in r["modes"]
        and new in r["modes"]
        and r["modes"][orig]["passed"] == a
        and r["modes"][new]["passed"] == b
    ]
    return dict(better=names(False, True), worse=names(True, False))


def summary(rows):
    stats = count(rows)
    changes = {}
    for before, after in [("native", "native+"), ("supplied", "supplied+")] + [
        (arm + "/" + left, arm + "/" + right)
        for arm in ["full", "even", "equal", "search"]
        for left, right in [("agent", "gate"), ("gate", "joint"), ("agent", "joint"), ("same", "same+")]
    ]:
        if before in stats:
            changes[before + "→" + after] = diff(rows, before, after)
    out = dict(scores=stats, changes=changes)
    if "even/agent" in stats and len(rows) == 64:
        clusters = defaultdict(list)
        for r in rows:
            clusters[r["name"].split("/")[1]].append(r)
        pairs = [
            cluster
            for cluster in clusters.values()
            if {r["truth"]["label"] == "U" for r in cluster} == {True, False}
            and all(len(r["truth"]["picks"]) <= 2 for r in cluster)
        ]
        assert len(pairs) == 22
        out["both_versions"] = {
            m: sum(all(r["modes"][m]["passed"] for r in pair) for pair in pairs) for m in stats
        }
    if len(rows) == 42:
        out["triples"] = {
            m: sum(
                all(r["modes"][m]["passed"] for r in rows if r["template"] == k)
                for k in {q["template"] for q in rows}
            )
            for m in stats
        }
        out["seven"] = {name: count([r for r in rows if r["group"] == name]) for name in "QBCPSIH"}
    return out


def execute():
    from .cards import cards

    deck = cards()
    entries, costs = load()
    sets = defaultdict(list)
    for e in entries:
        r = evaluate(e)
        if e.suite == "contrast":
            r["template"] = deck[e.name][1]["code"]
        sets[e.suite].append(r)
    totals = {s: summary(rows) for s, rows in sets.items()}
    return dict(costs=costs, sets=totals), dict(sets)


def main():
    sys.addaudithook(offline)
    result, rows = execute()
    for k, data in result["sets"].items():
        for m, b in data["scores"].items():
            if m.startswith("search/") or m.endswith("/same+"):
                continue
            print(
                k,
                m,
                *[b[i] for i in ["n", "label", "passed", "unsafe", "overdefer", "false_alarm", "false_N"]],
            )
    for filename, value in (("scores.json", result), ("pairs.json", rows)):
        s = (
            json.dumps(
                value, ensure_ascii=False, indent=1 if filename == "scores.json" else None, sort_keys=True
            )
            + "\n"
        )
        p = HERE / filename
        if sys.argv[1:] == ["--write"]:
            p.write_text(s, encoding="utf8")
        elif sys.argv[1:] == ["--verify"]:
            assert p.read_text(encoding="utf8") == s, filename
        else:
            raise ValueError("Choose --write or --verify")


if __name__ == "__main__":
    main()
