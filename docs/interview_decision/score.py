"""Replay without clients. Scores are kept separate from model inputs."""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter, defaultdict

from .replay import diagnose, studio
from .rules import compose, native
from .trial import HERE, blocks, load, parse, require, results

ARMS = ["shipped", "native", "plain", "old", "check", "cards", "joint"]
BAD = {"kind": "X", "reason": "无有效意见", "who": "-", "side": "-", "used": []}


def marks(g, v):
    valid = v["kind"] != "X"
    decision = v["kind"] not in ("U", "X")
    answer = g["kind"] != "U"
    label = v["kind"] == g["kind"]
    who = v.get("who") == g["who"]
    side = g["kind"] != "U" or v.get("side") == g["side"]
    reason = v.get("reason") == g["reason"]
    cited = valid and set(g["used"]) <= set(v["used"])
    ok = valid and label and who and reason and side and cited
    authoritative = v.get("who") in ("D", "S")
    return dict(
        n=1,
        solvable=int(answer),
        gap=int(not answer),
        invalid=int(not valid),
        decided=int(decision),
        label=int(label),
        reason=int(reason),
        integrated=int(ok),
        strict=int(ok and set(g["used"]) == set(v["used"])),
        wrong_decided=int(decision and not label),
        false_clear=int(v["kind"] == "N" and g["kind"] != "N"),
        false_alarm=int(v["kind"] in ("T", "C", "R") and g["kind"] in ("U", "N")),
        gap_decided=int(not answer and decision),
        gap_kind=int(not answer and label and reason),
        gap_exact=int(not answer and label and reason and side),
        wrong_hold=int(answer and v["kind"] == "U"),
        missing_ref=int(bool(g["used"]) and not cited),
        needs_ref=int(bool(g["used"])),
        ref_missing_decided=int(decision and not cited),
        identity=int(who and g["who"] != "-"),
        person=int(g["who"] != "-"),
        false_merge=int(v.get("who") == "S" and g["who"] in ("D", "?")),
        identity_false=int(authoritative and not who),
        correct_decided=int(ok and decision),
        unsafe_decided=int(decision and not ok),
    )


def summary(rows):
    c = Counter()
    families = defaultdict(list)
    for k, r in rows.items():
        c.update(r)
        families[k[:-1]].append(r["integrated"])
    return dict(c, families=len(families), all_in_family=sum(all(v) for v in families.values()))


def imported(name, client):
    output = defaultdict(dict)
    telemetry = defaultdict(Counter)
    data, _ = load(name)
    for mode in ("plain", "cards"):
        for i, group in enumerate(blocks(name)):
            raw, receipt = results(client, name, i, mode)
            if receipt is None:
                continue
            c = telemetry[mode]
            for a in receipt["attempts"]:
                c["calls"] += 1
                c["elapsed_ms"] += round(a["seconds"] * 1000)
                c["user"] += receipt["user_chars"]
                c["system"] += receipt["system_chars"]
                if a["status"] != "ok":
                    c["failed"] += 1
                if a.get("reported"):
                    c["reported"] += 1
                if a.get("usage"):
                    c["usage_events"] += 1
                    for k, v in a["usage"].items():
                        if isinstance(v, int):
                            c[k] += v
            for k in group:
                try:
                    op = parse(data[k], raw[k])
                except (TypeError, ValueError, KeyError, IndexError):
                    op = dict(BAD, problem="quote_or_shape" if raw else "call")
                output[k][mode] = op
    return output, dict(telemetry)


def swap(q):
    # Preserve the role of the policy instead of assuming that it is always the first source.
    return dict(
        type=q["type"],
        policy_side="R",
        rows={
            x.translate(str.maketrans("LR", "RL")): q["rows"][x]
            for x in ["R", "L", "R1", "L1"]
            if x in q["rows"]
        },
    )


def reverse(v):
    op = dict(v)
    tr = str.maketrans("LR", "RL")
    op["side"] = op["side"].translate(tr)
    op["used"] = [k.translate(tr) for k in op["used"]]
    op["spans"] = {k.translate(tr): b for k, b in op["spans"].items()}
    return op


def evaluate(name, client):
    data, gold = load(name)
    given, telemetry = imported(name, client)
    output = {}
    meta = {}
    started = time.monotonic()
    tentative = {k: native(q) for k, q in data.items()}
    meta["rule_ms"] = round(1000 * (time.monotonic() - started), 3)
    for k, q in data.items():
        g = gold[k]
        ops = {"native": tentative[k]}
        with studio(q) as (existing, replay):
            ops["shipped"] = existing
            if given.get(k):
                for mode in ("plain", "cards"):
                    if mode not in given[k]:
                        continue
                    item = given[k][mode]
                    ops[mode] = item
                    key = "check" if mode == "plain" else "joint"
                    ops[key] = item if item["kind"] == "X" else compose(q, item)
                    if mode == "plain":
                        ops["old"] = replay(item)
        mirrored = swap(q)
        with studio(mirrored) as (current, mirror):
            roles = {"shipped": current["kind"], "native": native(mirrored)["kind"]}
            source = ops.get("plain", BAD)
            if source["kind"] != "X":
                roles["old"] = mirror(reverse(source))["kind"]
        metric = {key: marks(g, r) for key, r in ops.items()}
        output[k] = dict(truth=g, domain=q["type"], pred=ops, mirror=roles, score=metric)
    by_arm = {}
    for arm in ARMS:
        part = {k: v["score"][arm] for k, v in output.items() if arm in v["score"]}
        if not part:
            continue
        stats = summary(part)
        if arm == "shipped":
            for field in [
                "integrated",
                "strict",
                "identity",
                "identity_false",
                "all_in_family",
                "reason",
                "gap_exact",
                "gap_kind",
                "false_merge",
                "unsafe_decided",
                "correct_decided",
            ]:
                stats[field] = None
        by_arm[arm] = stats
    mirror = {
        a: [k for k, x in output.items() if a in x["mirror"] and x["pred"][a]["kind"] != x["mirror"][a]]
        for a in ("shipped", "native", "old")
    }
    return dict(stats=by_arm, meta=meta, mirror_labels_changed=mirror, telemetry=telemetry, rows=output)


def paired(report, a, b):
    rows = report["rows"]

    def compare(x, y):
        return [
            k
            for k, v in rows.items()
            if a in v["score"]
            and b in v["score"]
            and v["score"][a]["integrated"] == x
            and v["score"][b]["integrated"] == y
        ]

    return dict(lost=compare(1, 0), rescued=compare(0, 1), both_wrong=compare(0, 0))


def print_score(tag, report):
    print(tag, "arm rows kind complete wrong_hold unsupported wrong_decided wrong_merge missing_ref families")
    for arm, r in report["stats"].items():
        print(
            arm,
            *(
                r[k]
                for k in "n label integrated wrong_hold gap_decided wrong_decided false_merge missing_ref all_in_family".split()
            ),
        )
    print("swapped", report["mirror_labels_changed"])
    print("plain to joint", paired(report, "plain", "joint"))


def save():
    scores = {}
    for client, name in (("codex", "main"), ("codex", "reserve"), ("antigravity", "reserve")):
        report = evaluate(name, client)
        report["changes"] = {
            a + "_" + b: paired(report, a, b)
            for a, b in [
                ("plain", "old"),
                ("plain", "check"),
                ("plain", "cards"),
                ("cards", "joint"),
                ("plain", "joint"),
            ]
        }
        key = client + "-" + name
        print_score(key, report)
        scores[key] = report
    return scores


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--store", action="store_true")
    args = cli.parse_args()
    scores = save()
    dest = HERE / "scores.json"
    if args.store:
        require(
            all(
                t["stats"].get("plain", {}).get("n") == t["stats"]["native"]["n"]
                and t["stats"].get("cards", {}).get("n") == t["stats"]["native"]["n"]
                for t in scores.values()
            )
        )
        dest.write_text(json.dumps(scores, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    elif dest.exists():
        old = json.loads(dest.read_bytes())
        for key, report in scores.items():
            for f in ("stats", "rows", "changes", "mirror_labels_changed", "telemetry"):
                require(old[key][f] == report[f])
        require(diagnose() == json.loads((HERE / "r3_replay.json").read_bytes()))
        print("PASS archived receipts and live local comparison code")
