"""Audit the receipts and simulate the final local gate independently of model scoring."""

from __future__ import annotations

import json
from collections import Counter

from docs.interview_semantics.long_review.run import freeze, isolated, markers
from paper_rag.consistency import comparison, scope, support

from .agent_trial import PANEL_ORDER, pack, parse
from .confirm import material
from .fixture import ROOT, build, encode, inputs, write
from .refine import focus
from .score import summary


def gated(record):
    """Mirror Consistency.bind's final label reduction only, not persistence or UI acceptance."""
    t = record["task"]
    key = record["key"]
    snap, pairs, *_ = build(*t) if len(t) == 2 else material(t)
    edge = pairs[key]

    def anchor(k):
        exact = snap["units"][k]["text"]
        ref = scope.end(snap, k, exact, 0)
        scope.validate_anchor(snap, ref)
        return ref

    refs = []
    for k in record["picked"]:
        side = snap["sources"][k[0]]
        refs.append(
            dict(
                id=k,
                anchor=anchor(k),
                purpose=support.classify(snap["units"][k]["text"], not side["group"]),
                target=next(x for x in edge if x[0] == k[0]),
                binding=dict(edition=side["edition"], rev=side["rev"]),
            )
        )
    assessment = comparison.assess(snap, [anchor(k) for k in edge], refs)
    label = record["label"]
    return (label in ("T", "R", "C") and assessment["status"] in ("missing", "excluded")) or (
        label == "N"
        and assessment["status"] == "missing"
        and assessment["criteria"][2]["status"] == "missing"
        and snap["sources"]["L"]["edition"] == "policy"
    )


def reductions(rows):
    c = Counter()
    for r in rows:
        if gated(r):
            c["converted"] += 1
            c["caught_missing"] += r["type"] in ("removed", "absent")
            c["caught_budget"] += r["type"] == "budget"
            c["lost_good"] += r["success"]
            c["lost_label"] += r["correct"]
    return dict(c)


def old_focus(prior):
    out = {}
    for layout, ranked in prior.items():
        covered = 0
        missing = 0
        with isolated(layout) as ledger:
            for site in range(2):
                _, s, _ = freeze(ledger, site, layout)
                truth = markers(site, layout)
                pairs = {k: [x for x, y in v] for k, v in truth.items()}
                ranked_ids = focus(s, pairs, ranked)
                for k, v in truth.items():
                    goals = {y for x, y in v}
                    assert all(x in s["units"] for x in ranked_ids[k])
                    covered += goals <= set(ranked_ids[k])
                    missing += sum(x not in s["units"] for x in goals)
        out[layout] = dict(covered=covered, excluded=missing)
    return out


def inspect():
    data = json.loads((ROOT / "metrics.json").read_text())
    groups = {k: v for k, v in data["rows"].items() if k.startswith("codex")}
    more = json.loads((ROOT / "extra.json").read_text())
    groups.update({k: v["rows"] for k, v in more.items()})
    groups.update(
        {
            "fresh_" + k: v["rows"]
            for k, v in json.loads((ROOT / "fresh.json").read_text()).items()
            if k not in ("bounded", "flex")
        }
    )
    expanded = json.loads((ROOT / "expanded.json").read_text())
    groups.update({"expanded_" + k: v["rows"] for k, v in expanded.items()})
    dropped = 0
    for task in PANEL_ORDER:
        snap, pairs, alias, mapping, refs = build(*task)
        originals = inputs()
        assert all(len(set(q)) == 2 for q in pairs.values())
        for key, item in refs.items():
            if item["gap"][0] != "-" and item["gap"][1] != "额度" and not item["natural"]:
                denied = next(x.split(".", 2)[2] for x in originals[key][2] if x.startswith("*"))
                dropped += 1
                assert not any(denied in u["text"] for u in snap["units"].values())
        _, allowed = pack(task, "joint")
        bad = {i: ["U", [], "B", "人"] for i in allowed}
        for field in (
            ["T", ["X899"], "-", "-"],
            ["U", [allowed["1"][0]] * 2, "L", "人"],
            ["N", allowed["1"][:3], "-", "-"],
            ["U", [], "-", "-"],
        ):
            invalid = dict(bad)
            invalid["1"] = field
            try:
                parse(encode(invalid), "joint", allowed)
            except ValueError:
                pass
            else:
                raise AssertionError("invalid receipt accepted")
    assert dropped == 24
    raw = Counter()
    resources = {}
    for f in (ROOT / "runs").glob("*.json"):
        item = json.loads(f.read_text())
        tag = item.get("arm", "expand")
        if f.stem.startswith("stress"):
            tag = "stress-" + f.stem.split("-")[1]
        if f.stem.startswith("fresh"):
            tag = "fresh-" + item["arm"]
        label = item["client"] + "/" + tag
        c = resources.setdefault(label, Counter())
        assert len(item["attempts"]) <= 2
        for n, run in enumerate(item["attempts"]):
            assert not run.get("reported") or run["reported"] == item.get("requested", item.get("model"))
            if run["status"] == "ok":
                assert n == len(item["attempts"]) - 1
            c["requests"] += 1
            c["reported"] += bool(run.get("reported"))
            c[run["status"]] += 1
            c.update({k: v for k, v in (run.get("usage") or {}).items() if type(v) is int})
            raw[run["status"]] += 1
    assert len(data["rows"]["codex_full"]) == 64
    for k, rows in groups.items():
        assert len(rows) in (64, 16)
        assert all(len(r["picked"]) <= 2 and set(r["picked"]) <= set(r["pool"]) for r in rows)
        c = summary(rows)
        assert (c["solvable"], c["missing"], c["required"]) == (
            (30, 32, 22) if len(rows) == 64 else (10, 6, 8)
        )
    info = dict(
        removed=dropped,
        invalid_rejected=len(PANEL_ORDER) * 4,
        attempts=raw,
        resources=resources,
        final_gate={k: reductions(rows) for k, rows in groups.items()},
        old_focus=old_focus(json.loads((ROOT / "prior.json").read_text())),
    )
    write(ROOT / "audit.json", info)
    print(raw, info["final_gate"], info["old_focus"])


if __name__ == "__main__":
    inspect()
