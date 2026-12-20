"""Offline, deterministic validation and scoring. No requests or configured accounts."""

import json
from collections import Counter

from paper_rag.consistency import comparison, scope, support

from .agent_trial import (
    CLIENTS,
    PANEL_ORDER,
    REPLICA,
    check,
    digest,
    filename,
    pack,
    parse,
)
from .fixture import ROOT, build, write

METHODS = ["bounded", "fair", "lex", "vec", "rrf", "bge", "even", "joint", "flex"]
AGENTS = ["full", "search", "even", "joint"]


def replay(client, task, arm, query=None):
    messages, allowed = pack(task, arm, query)
    f = filename(client, task, arm)
    rec = json.loads(f.read_bytes())
    check(
        rec["task"] == task
        and rec["arm"] == arm
        and rec["client"] == client
        and rec["requested"] == CLIENTS[client]
    )
    check(rec["sha"] == digest(messages) and rec["chars"] == len(messages[1]["content"]))
    att = rec["attempts"]
    check(len(att) in (1, 2))
    n = Counter(
        requests=len(att),
        chars=rec["chars"] * len(att),
        retry=len(att) - 1,
        seconds=sum(r["sec"] for r in att),
    )
    for i, r in enumerate(att):
        check(not r.get("reported") or r["reported"] == CLIENTS[client])
        n["reported"] += int(bool(r.get("reported")))
        if r["status"] == "transport":
            n["transport"] += 1
            continue
        try:
            ans = parse(r["raw"], arm, allowed)
        except (ValueError, TypeError, IndexError, KeyError):
            check(r["status"] == "invalid")
            n["invalid"] += 1
            continue
        check(i == len(att) - 1 and r["status"] == "ok")
        n["valid"] += 1
        return ans, allowed, n
    check(len(att) == 2)
    return None, {}, n


def prediction(s, edge, take, blocked):
    """Map the existing local basis assessment just as Ledger.handle('attach') does.
    No simulated reason is supplied for a missing slot that the product did not identify.
    """
    u = s["units"]

    def anchor(i):
        return scope.end(s, i, u[i]["text"], 0)

    refs = []
    for k in take:
        target = next(x for x in edge if u[k]["source"] == u[x]["source"])
        doc = s["sources"][u[k]["source"]]
        purpose = support.classify(u[k]["text"], not doc["group"])
        refs.append(
            dict(
                id=k,
                target=target,
                anchor=anchor(k),
                binding=dict(edition=doc["edition"], rev=doc["rev"]),
                purpose=purpose,
            )
        )
    ends = [anchor(i) for i in edge]
    q = comparison.assess(s, ends, refs)
    label = {"excluded": "N", "missing": "U"}.get(q["status"])
    if not label:
        label = (
            "R"
            if q["criteria"][2]["values"]["risk"]
            else "T"
            if q["criteria"][1]["values"].get("disjoint")
            else "U"
        )
    return ["U" if blocked else label, take, "-", "-"]


def flag(task, key, target):
    gap = target["gap"]
    if gap[1] == "额度":
        return "budget"
    if target["natural"]:
        return "absent"
    if target["label"] == "U":
        return "removed"
    if not target["wanted"]:
        return "self"
    sides = {t[0] for t in target["wanted"]}
    return "one" if len(target["wanted"]) == 1 else "split" if len(sides) == 2 else "double"


def row(task, key, s, edge, target, choice, pool):
    typ = flag(task, key, target)
    label, ids, side, kind = choice or ["invalid", [], "-", "-"]
    assert len(set(ids)) == len(ids) <= 2 and set(ids) <= set(pool)
    wanted = target["wanted"]
    assert not set(ids) & set(edge) and all(k in s["units"] for k in ids + list(pool) + wanted)
    distances = [
        abs(s["units"][k]["unit"] - s["units"][next(x for x in edge if x[0] == k[0])]["unit"]) for k in wanted
    ]
    needed = set(wanted)
    correct = label == target["label"]
    covered = needed <= set(ids)
    exact = needed == set(ids)
    gap_ok = [side, kind] == target["gap"]
    success = correct and (covered if label != "U" else gap_ok)
    return dict(
        task=task,
        key=key,
        type=typ,
        expected=target["label"],
        wanted=wanted,
        gap=target["gap"],
        distance=distances,
        label=label,
        picked=ids,
        said=[side, kind],
        pool=list(pool),
        pool_ok=needed <= set(pool),
        coverage=covered,
        exact=exact,
        correct=correct,
        side_ok=label == "U" and side == target["gap"][0],
        precise=label == "U" and gap_ok,
        success=success,
        strict=correct and exact and gap_ok,
        extra=len(set(ids) - needed),
    )


def summary(rows):
    buckets = Counter()
    for r in rows:
        t = r["type"]
        u = r["label"] == "U"
        valid = r["label"] != "invalid"
        buckets.update(
            dict(
                n=1,
                valid=int(valid),
                label=int(r["correct"]),
                success=int(r["success"]),
                strict=int(r["strict"]),
                picks=len(r["picked"]),
                blank=int(not r["picked"] and valid),
                extra=r["extra"],
                unknown=int(u),
            )
        )
        if t in ("one", "double", "split"):
            for k in ("required", t, ("far" if max(r["distance"]) >= 30 else "near")):
                buckets.update(
                    {
                        k: 1,
                        k + "_found": int(r["coverage"]),
                        k + "_pool": int(r["pool_ok"]),
                        k + "_exact": int(r["exact"]),
                        k + "_both": int(r["success"]),
                    }
                )
            buckets["wasted"] += r["pool_ok"] and not r["coverage"]
            buckets["extra_on_complete"] += r["extra"]
        if t in ("absent", "removed"):
            for k in ("missing", t):
                buckets.update(
                    {
                        k: 1,
                        k + "_u": int(u),
                        k + "_side": int(r["side_ok"]),
                        k + "_precise": int(r["precise"]),
                        k + "_definite": int(valid and not u),
                        k + "_def_contradiction": int(r["label"] in ("C", "R", "T")),
                    }
                )
        if t == "budget":
            buckets["overflow"] += 1
            buckets["overflow_precise"] += r["precise"]
            buckets["overflow_u"] += u
        if r["expected"] != "U":
            buckets["solvable"] += 1
            buckets["unnecessary_u"] += u
            buckets["solved"] += r["success"]
            if t == "self":
                buckets["self_blank"] += r["exact"] and r["correct"]
        if r["expected"] in ["T", "C", "R"]:
            buckets["conflicts"] += 1
            buckets["correct_conflicts"] += r["correct"]
        if r["expected"] == "N":
            buckets["compatible"] += 1
            buckets["false_alarm"] += r["label"] in ["C", "T", "R"]
    for r in rows:
        if r["type"] not in ("split", "one", "double"):
            continue
        other = next((a for a in rows if a["key"] == r["key"] and a["type"] == "removed"), None)
        if other is not None:
            buckets["pair_n"] += 1
            buckets["pair_both"] += r["success"] and other["success"]
            buckets["pair_u"] += r["correct"] and other["label"] == "U"
            buckets["pair_unchanged"] += other["label"] == r["label"] and r["label"] not in ("U", "invalid")
    return dict(buckets)


def old_summary():
    from docs.interview_semantics.long_review.run import markers

    result = {}
    for layout, entries in json.loads((ROOT / "prior.json").read_bytes()).items():
        targets = {k: {x[1] for x in v} for i in (0, 1) for k, v in markers(i, layout).items()}
        result[layout] = {}
        for mode in [*METHODS, "catalog", "side6", "joint6", "weighted6"]:
            assert set(entries) == set(targets)
            counts = Counter()
            for key, v in entries.items():
                picks = set(v[mode])
                counts["pairs"] += targets[key] <= picks
                counts["hits"] += len(targets[key] & picks)
                counts["picks"] += len(picks)
                if layout == "withheld":
                    right = next(m[1] for i in (0, 1) for k, m in markers(i, layout).items() if k == key)[1]
                    assert right not in picks
                    counts["right_other"] += any(k.split(".")[0] == right.split(".")[0] for k in picks)
            result[layout][mode] = dict(counts)
    return result


def natives():
    ranks = json.loads((ROOT / "shortlists.json").read_bytes())
    result = {mode: [] for mode in METHODS}
    for task in PANEL_ORDER:
        s, pairs, _, _, gold = build(*task)
        for key, edge in pairs.items():
            cfg = ranks[task][key]
            for mode in METHODS:
                ids = cfg[mode]
                pred = prediction(s, edge, ids, mode == "bounded" and cfg["blocked"])
                result[mode].append(row(task, key, s, edge, gold[key], pred, ids))
    return result


def model_rows(client, arm, tasks):
    total = Counter()
    rows = []
    for task in tasks:
        query = None
        s, pairs, alias, mapping, gold = build(*task)
        reverse = {v: k for k, v in alias.items()}
        if arm == "search":
            query, _, counts = replay(client, task, "ask")
            total.update(counts)
        if arm == "search" and not query:
            ans, opts = None, {}
        else:
            ans, opts, counts = replay(client, task, arm, query)
            total.update(counts)
        for i, key in mapping.items():
            pred = None
            if ans:
                label, ids, side, kind = ans[i]
                pred = [label, [reverse[k] for k in ids], side, kind]
            rows.append(row(task, key, s, pairs[key], gold[key], pred, [reverse[k] for k in opts.get(i, [])]))
    total["seconds"] = round(total["seconds"], 2)
    return rows, dict(total)


def main():
    groups = natives()
    totals = {}
    for client, tasks in (("codex", PANEL_ORDER), ("antigravity", REPLICA)):
        for arm in AGENTS if client == "codex" else ["full", "joint"]:
            key = client + "_" + arm
            groups[key], totals[key] = model_rows(client, arm, tasks)
    for arm in ("full", "joint"):
        groups["paired_" + arm] = [r for r in groups["codex_" + arm] if r["task"] in REPLICA]
    report = dict(
        totals=totals, prior=old_summary(), scores={n: summary(v) for n, v in groups.items()}, rows=groups
    )
    write(ROOT / "metrics.json", report)
    for m, c in report["scores"].items():
        print(
            m, *[c.get(t, 0) for t in "required_found label missing_u missing_precise success strict".split()]
        )


if __name__ == "__main__":
    main()
