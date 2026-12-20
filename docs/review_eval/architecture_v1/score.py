"""Deterministic local replay: validates the frozen files, coverage, prompts and fusion."""

from collections import Counter
from hashlib import sha256
import json

import numpy as np

from .stress import material, stress_batches
from .protocol import ROOT, MODELS, TAGS, TRIALS, batches, fuse, locked, read, rules, write

METHODS = ("R", "S", "B", "X", "H")
CALLS = {"R": "", "S": "A", "B": "B", "X": "ABC", "H": "AH"}
SPLITS = ("主试验", "基础", "辨析", "回放")


def inputs():
    for filename, checksum in read("frozen.json").items():
        assert sha256((ROOT / filename).read_text(encoding="utf-8").encode()).hexdigest() == checksum, (
            filename
        )
    rows, gold, base = read("blind.json"), read("gold.json"), read("rules.json")
    assert set(rows) == set(gold) == set(base)
    assert base == {k: rules(r) for k, r in rows.items()}
    assert all(k == r[0] and len(r) == 5 and all(isinstance(x, str) for x in r) for k, r in rows.items())
    assert all(g["tag"] in TAGS for g in gold.values())
    return rows, gold, base


def replay(rows, base, rep, parts=None):
    folder = ROOT / ("stressruns" if parts else "runs")
    data = {"R": base}
    calls = {}
    files = []
    for stage in "ABCH":
        votes = {}
        costs = []
        tasks = (
            stress_batches(parts, rep, stage, data)
            if parts
            else batches(rows, rep, stage, data if stage in "CH" else None)
        )
        for n, (ids, prompt) in enumerate(tasks):
            path = folder / f"r{rep + 1}-{stage}-{n + 1:02d}.json"
            payload = json.loads(path.read_text(encoding="utf8"))
            files.append(path)
            assert payload["rep"] == rep + 1 and payload["stage"] == stage and payload["ids"] == ids
            assert set(payload["answers"]) == set(ids) and not set(ids) & votes.keys()
            received = set()
            assert len(payload["calls"]) in (1, 2)
            for call in payload["calls"]:
                ask = (
                    prompt
                    if not received
                    else "\n".join(
                        l
                        for l in prompt.splitlines()
                        if not l.startswith('["') or json.loads(l)[0] not in received
                    )
                )
                assert call["prompt_sha"] == sha256(ask.encode()).hexdigest()
                assert call["requested_ids"] == [k for k in ids if k not in received]
                assert call["requested"] == MODELS[stage]
                if call["received"]:
                    assert not call["exit"] and set(call["received"]) <= set(call["requested_ids"])
                    assert stage == "A" or MODELS[stage] in call["reported"]
                received.update(call["received"])
                costs.append(call)
            assert received == set(ids)
            votes.update(payload["answers"])

        assert all(t in TAGS and c in ("H", "L") and note for t, c, note in votes.values())
        data[stage] = votes
        calls[stage] = dict(
            requests=len(costs),
            rows=len(votes),
            submitted=sum(len(c["requested_ids"]) for c in costs),
            seconds=round(sum(c["elapsed"] for c in costs), 2),
            usage=dict(sum((Counter(c.get("usage", {})) for c in costs), Counter())),
        )
    assert set(files) == set(folder.glob(f"r{rep + 1}-*.json"))
    assert set(data["A"]) == set(data["B"]) == set(rows)
    out = {}
    for key, row in rows.items():
        a, b, c, h = [data[stage].get(key) for stage in "ABCH"]
        preds = dict(
            R=base[key][0], S=a[0], B=b[0], X=fuse("X", row, a, b, c, h), H=fuse("H", row, a, b, c, h)
        )
        assert all(v in TAGS for v in preds.values())
        out[key] = {
            "pred": preds,
            "evidence": {s: d[key] for s, d in data.items() if key in d},
            "locked": locked(row),
            "tie": bool(c),
            "routed": bool(h),
        }
    return out, calls


def summary(keys, gold, results, method):
    preds = [(gold[k]["tag"], results[k]["pred"][method]) for k in keys]
    record = {
        "n": len(keys),
        "exact": sum(x == y for x, y in preds),
        "alert": sum(y != "N" for x, y in preds),
        "clean": sum(x == "N" for x, y in preds),
        "false_alert": sum(x == "N" and y != "N" for x, y in preds),
        "multi": sum(len(x) > 1 and "M" in x for x, y in preds),
        "multi_exact": sum(len(x) > 1 and "M" in x and x == y for x, y in preds),
        "judgments": sum(sum(k in results[key]["evidence"] for k in CALLS[method]) for key in keys),
    }
    for code in "MOP":
        tp = sum(code in x and code in y for x, y in preds)
        fp = sum(code not in x and code in y for x, y in preds)
        fn = sum(code in x and code not in y for x, y in preds)
        record[code] = dict(
            tp=tp,
            fp=fp,
            fn=fn,
            p=tp / (tp + fp) if tp + fp else None,
            r=tp / (tp + fn) if tp + fn else None,
            f=2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
        )
    return record


def resample(keys, gold, results, strata):
    # Resample the same themes together, keeping paired outputs and the two difficulty strata.
    rng = np.random.default_rng(2201)
    draws = []
    groups = []
    for name in strata:
        labels = sorted({gold[k]["group"] for k in keys if gold[k]["split"] == name})
        group_keys = [[k for k in keys if gold[k]["group"] == g] for g in labels]
        draws.append(rng.integers(len(labels), size=(10000, len(labels))) + len(groups))
        groups += group_keys
    idx = np.concatenate(draws, axis=1)
    acc = {}
    for m in METHODS:
        counts = np.array(
            [[len(group), sum(results[k]["pred"][m] == gold[k]["tag"] for k in group)] for group in groups]
        )[idx].sum(axis=1)
        acc[m] = counts[:, 1] / counts[:, 0]
    deltas = {}
    for x, y in [("S", "R"), ("X", "S"), ("H", "S"), ("H", "X"), ("B", "S")]:
        delta = (acc[x] - acc[y]) * 100
        deltas[f"{x}-{y}"] = [round(float(v), 3) for v in np.quantile(delta, [0.025, 0.975])]
    return deltas


def verify_protocol():
    from itertools import product

    # The only change after registration was materializing the generator of votes.
    original = read("audit_checks/pre_inference.json")
    before = (
        (ROOT / "protocol.py")
        .read_text(encoding="utf8")
        .replace(
            "    bits = frozenset(bits)  # Test membership repeatedly, including one-shot iterators.\n", ""
        )
    )
    assert sha256(before.encode()).hexdigest() == original["protocol.py"]
    assert {k for k, v in read("frozen.json").items() if original.get(k) != v} == {"protocol.py"}
    for a, b, c in product(TAGS, repeat=3):
        expected = "".join(k for k in "MOP" if sum(t.count(k) for t in (a, b, c)) >= 2) or "N"
        assert fuse("X", None, [a], [b], [c], None) == expected
        assert expected in TAGS
    print("Verified the pre-inference protocol and all 216 three-judge combinations.")


def grouped(gold, keys, run, method):
    clusters = {}
    for k in keys:
        clusters.setdefault(gold[k]["group"], []).append(k)
    return sum(
        all(gold[k]["tag"] == run[k]["pred"][method] for k in cluster) for cluster in clusters.values()
    )


def panel(rows, gold, base, parts=None):
    out, calls = zip(*(replay(rows, base, r, parts) for r in range(len(TRIALS))), strict=True)
    details = [
        dict(
            id=k,
            **g,
            context=rows[k][1],
            source=rows[k][2],
            candidate=rows[k][3],
            anchor=rows[k][4],
            rounds=[run[k] for run in out],
        )
        for k, g in gold.items()
    ]
    metrics = {}
    strata = ("换语境", "长段") if parts else ("基础", "辨析")
    total = "压力试验" if parts else "主试验"
    for split in (total, *strata) if parts else SPLITS:
        keys = [
            k for k, g in gold.items() if (g["split"] in strata if split == total else g["split"] == split)
        ]
        metrics[split] = dict(
            distribution=dict(Counter(gold[k]["tag"] for k in keys)),
            rounds=[{m: summary(keys, gold, run, m) for m in METHODS} for run in out],
            changed={m: sum(out[0][k]["pred"][m] != out[1][k]["pred"][m] for k in keys) for m in METHODS},
        )
        if split == total:
            metrics[split]["paired_difference_95pp"] = [resample(keys, gold, r, strata) for r in out]
        if parts:
            metrics[split]["pairs_both_correct"] = [
                {m: grouped(gold, keys, run, m) for m in METHODS} for run in out
            ]
        print(split, metrics[split]["distribution"])
        for m in METHODS:
            pair = [r[m] for r in metrics[split]["rounds"]]
            print(
                m,
                "exact",
                [p["exact"] for p in pair],
                "changed",
                metrics[split]["changed"][m],
                "M/O/P (FN,FP)",
                [[(p[k]["fn"], p[k]["fp"]) for k in "MOP"] for p in pair],
                "judgments",
                [p["judgments"] for p in pair],
            )
    return metrics, calls, details


def main():
    if not __debug__:
        raise ValueError("Enable assertions")
    verify_protocol()
    primary, calls, details = panel(*inputs())
    stress, extra, stressdetail = panel(*material())
    write("metrics.json", dict(metrics={**primary, **stress}, calls=calls, stress_calls=extra))
    write("audit.json", details + stressdetail)


if __name__ == "__main__":
    main()
