"""Use existing independent opinions to simulate scope-limited rechecks, without sending data."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from unittest.mock import patch

from . import silent, trial
from .faults import visible
from .replay import studio
from .rules import compose, native
from .score import BAD, marks, summary
from .trial import HERE, load, parse, require
from .trial import results as recorded

METHODS = ["direct", "unclear", "compared", "local", "all"]


def consensus(a, b):
    return all(a.get(k) == b.get(k) for k in ("kind", "who", "reason"))


def summarize(q, first, second, old, rule):
    firm = first["kind"] not in ("X", "U")
    weak = bool(visible(q))
    changed = old["kind"] != first["kind"]
    flags = {
        "direct": False,
        "unclear": weak,
        "compared": weak or changed,
        "local": weak or changed or not consensus(first, rule),
        "all": True,
    }
    outcomes = {}
    for key, necessary in flags.items():
        trigger = firm and necessary
        abort = trigger and not consensus(first, second)
        outcomes[key] = dict(ask=trigger, final="U" if abort else first["kind"])
    return outcomes


def test_silent():
    data, gold = silent.read()
    reply = {}
    spec = {}
    for client in ("codex", "antigravity"):
        out = {}
        count = Counter()
        with patch.object(trial, "pack", silent.wire):
            for i in range(2):
                readings, log = recorded(client, "silent", i, "plain")
                if not log:
                    raise ValueError("missing receipt")
                for a in log["attempts"]:
                    count["attempts"] += 1
                    count["elapsed_ms"] += round(a["seconds"] * 1000)
                    count["failed"] += int(a["status"] != "ok")
                for k in silent.wire("silent", i, "plain")[1].values():
                    try:
                        out[k] = parse(data[k], readings[k])
                    except (KeyError, ValueError, TypeError, IndexError):
                        out[k] = dict(BAD)
        reply[client] = out
        spec[client] = dict(count)
    rows = {}
    for k, q in data.items():
        with studio(q) as (shipped, replay):
            plain = reply["codex"][k]
            peer = reply["antigravity"][k]
            ops = dict(
                shipped=shipped,
                native=native(q),
                plain=plain,
                old=replay(plain),
                peer=peer,
                check=compose(q, plain),
            )
            rows[k] = dict(
                domain=q["type"],
                truth=gold[k],
                pred=ops,
                score={a: marks(gold[k], v) for a, v in ops.items()},
            )
    return dict(rows=rows, telemetry=spec)


def evaluate():
    detail = json.loads((HERE / "scores.json").read_bytes())
    fault = json.loads((HERE / "faults.json").read_bytes())
    extra = test_silent()
    report = {"silent": extra}
    for split in ["main", "reserve", "silent"]:
        if split == "silent":
            data, gold = silent.read()
            rows = extra["rows"]
        else:
            data, gold = load(split)
            rows = detail["codex-" + split]["rows"]
        votes = {}
        for k, x in rows.items():
            if split == "main":
                votes[k] = x["pred"]["cards"]
            elif split == "reserve":
                votes[k] = detail["antigravity-reserve"]["rows"][k]["pred"]["plain"]
            else:
                votes[k] = x["pred"]["peer"]
        results = {"actual": [], "injected": []}
        for k, obj in rows.items():
            first = obj["pred"]["plain"]
            base = obj["pred"]["native"]
            prior = obj["pred"]["old"]
            decisions = summarize(data[k], first, votes[k], prior, base)
            results["actual"].append(
                dict(key=k, truth=gold[k]["kind"], predicted=first["kind"], votes=decisions)
            )
            if gold[k]["kind"] != "U":
                continue
            for origin, ans in gold.items():
                if k[:-1] != origin[:-1] or ans["kind"] == "U":
                    continue
                op = dict(ans, used=list(data[k]["rows"])[2:])
                with studio(data[k]) as (_, replay):
                    old = replay(op)
                require(old["kind"] != "X")
                checks = summarize(data[k], op, votes[k], old, base)
                results["injected"].append(
                    dict(
                        key=k,
                        origin=origin,
                        truth="U",
                        predicted=op["kind"],
                        old=old["kind"],
                        narrow=compose(data[k], op)["kind"],
                        votes=checks,
                    )
                )
        if split == "reserve":
            # These questions have no matched twin. Reuse the predeclared forced conflict generator.
            from .faults import fixed_claim

            for prev in fault[split]["rows"]:
                if not prev["injected"]:
                    continue
                k = prev["key"]
                op = fixed_claim(data[k])
                checks = summarize(data[k], op, votes[k], {"kind": prev["old"]}, rows[k]["pred"]["native"])
                results["injected"].append(
                    dict(
                        key=k,
                        origin="force",
                        truth="U",
                        predicted=op["kind"],
                        old=prev["old"],
                        narrow=prev["narrow"],
                        votes=checks,
                    )
                )
        agg = {}
        for method in METHODS:
            truth = results["actual"]
            forged = results["injected"]
            agg[method] = dict(
                requests=sum(row["votes"][method]["ask"] for row in truth),
                held=sum(row["truth"] != "U" and row["votes"][method]["final"] == "U" for row in truth),
                misses=[
                    row["key"]
                    for row in truth
                    if row["votes"][method]["final"] not in ("U", "X", row["truth"])
                ],
                offered=len(forged),
                issued_false=sum(row["votes"][method]["ask"] for row in forged),
                missed_false=[
                    row["key"] for row in forged if row["votes"][method]["final"] not in ("U", "X")
                ],
            )
        results["totals"] = agg
        report[split + "-recheck"] = results
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--store", action="store_true")
    t = cli.parse_args()
    data = evaluate()
    p = HERE / "recheck.json"
    if t.store:
        p.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    else:
        require(json.loads(p.read_bytes()) == data)
    for tag in ("plain", "peer", "native", "old", "check", "shipped"):
        c = summary({k: v["score"][tag] for k, v in data["silent"]["rows"].items()})
        print(
            tag,
            *[
                c[x]
                for x in [
                    "label",
                    "integrated",
                    "wrong_hold",
                    "gap_decided",
                    "wrong_decided",
                    "identity_false",
                    "invalid",
                ]
            ],
        )
    for s in ("main", "reserve", "silent"):
        print(
            s,
            [
                (a, x["requests"], x["held"], len(x["misses"]), len(x["missed_false"]), x["offered"])
                for a, x in data[s + "-recheck"]["totals"].items()
            ],
        )
