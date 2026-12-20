"""Replay the frozen synthetic experiment from saved receipts, offline."""

from __future__ import annotations

import argparse
import asyncio
import json
from collections import Counter

from . import discovery, routing, support
from .experiment import (
    BASE,
    ERRORS,
    HOME,
    MODELS,
    RUNS,
    Trial,
    corpus,
    digest,
    enc,
    load,
    native,
    packet,
    require,
    schedule,
    verify,
)


def label(row):
    return "+".join(row["labels"]) if row.get("ok") else "!"


def score(ref, rows):
    counts = Counter()
    bad = []
    for k, r in ref.items():
        actual = label(rows[k])
        gold = r["expect"]
        right = actual == gold
        signal = gold not in ("N", "U")
        counts.update(
            n=1,
            exact=int(right),
            unavailable=int(actual == "!"),
            target=int(signal),
            tp=int(signal and right),
            miss=int(signal and not right),
            negative=int(gold == "N"),
            pending=int(actual == "U"),
            unresolved=int(gold == "U"),
            properU=int(gold == actual == "U"),
            negative_warning=int(gold == "N" and actual not in ("N", "U", "!")),
            blocked_negative=int(gold == "N" and actual == "U"),
            forced=int(gold in ("U", "N") and any(c in actual for c in "TCR")),
            u_clear=int(gold == "U" and actual == "N"),
            signal_deferred=int(signal and actual == "U"),
        )
        if not right:
            bad.append([k, gold, actual])
    return dict(counts, errors=bad)


def simple(case, extended=False):
    p, _ = packet([case], extended)
    snap = p.plan.snap
    if extended:
        for u, z in zip(snap["units"].values(), corpus()[case]["ctx"], strict=True):
            u["text"] += "\n" + z
    r = native.candidates(snap, None)
    return dict(
        labels=sorted(set(i["kind"] for i in r["hits"])) or ["N"],
        ok=True,
        ask=False,
        code="",
        reply=[i["reason"] for i in r["hits"]],
    )


def receipt(name, test):
    previous = None
    for i in (1, 2):
        file = RUNS / f"{name}-{test.kind}-{test.block}-{i}.json"
        if not file.exists():
            break
        r = load(file)
        require(
            r["keys"] == test.keys
            and r["model"] == MODELS[name]
            and r["attempt"] == i
            and r["request"] == digest(test.messages())
        )
        require(previous is None or not previous["valid"])
        previous = r
        if r["valid"]:
            values = test.check(r["response"])
            require(all(x["ok"] for x in values.values()))
            return values
        if i == 2 and r.get("error") == "span":
            return test.check(r["response"])
    raise FileNotFoundError(f"Missing valid receipt: {name} {test.kind} {test.block}")


def normal(name, kind, rep=False):
    results = {}
    links = {}
    blur = {}
    for b in schedule():
        if (b[0] in "rg") != rep:
            continue
        t = Trial(kind, b)
        out = receipt(name, t)
        for key, val in out.items():
            if b[0] == "m":
                blur[key[:3]] = val
                continue
            require(key not in results)
            results[key] = dict(
                val, swapped=t.p.entries[t.keys.index(key)][0] > t.p.entries[t.keys.index(key)][1], block=b
            )
            links[key] = b
    return results, blur


def family_report(rows):
    counts = Counter()
    bygroup = {}
    for i in range(1, 19):
        name = f"F{i:02}"
        trio = [name + k for k in "ynu"]
        flags = [label(rows[x]) for x in trio]
        correct = all(label(rows[x]) == corpus()[x]["expect"] for x in trio)
        counts.update(families=1, passed=int(correct), varied=int(len(set(flags)) > 1))
        bygroup[name] = flags
    return dict(counts, outputs=bygroup)


def metrics():
    refs = corpus()
    static = {k: r for k, r in refs.items() if not k.startswith("F")}
    data = {k: r for k, r in refs.items() if k.startswith("F")}
    plain, missing = normal("codex", "plain")
    typed, uncertain = normal("codex", "structured")
    nat = {k: simple(k) for k in refs}
    original = load(BASE / "results.json")["challenge_local"]
    require(all((r["labels"] or ["N"]) == nat[f"P{r['case']:02}"]["labels"] for r in original))
    require(set(plain) == set(typed) == set(refs))
    methods = dict(local=nat, plain=plain, structured=typed)
    other = dict(
        join={k: simple(k, True) for k in data},
        plain0={k: missing[k[:3]] for k in data},
        structured0={k: uncertain[k[:3]] for k in data},
        ask={k: typed[k] if uncertain[k[:3]]["ask"] else uncertain[k[:3]] for k in data},
        onlyu={k: plain[k] if label(missing[k[:3]]) == "U" else missing[k[:3]] for k in data},
    )
    out = {}
    for tag in "PD":
        gold = {k: v for k, v in static.items() if k.startswith(tag)}
        out[tag] = {m: score(gold, x) for m, x in methods.items()}
    for m, x in methods.items():
        errors = out["P"][m]["errors"]
        out["P"][m].update(
            changed8=sum(label(x[f"P{i:02}"]) == refs[f"P{i:02}"]["expect"] for i in ERRORS),
            soft=out["P"][m]["exact"] + sum(k in ("P11", "P19", "P21") and z == "U" for k, _, z in errors),
        )
    out["F"] = {}
    for k, rows in {**methods, **other}.items():
        out["F"][k] = dict(
            total=score(data, rows),
            by_domain={
                tag: score({p: e for p, e in data.items() if e["domain"] == tag}, rows) for tag in "人事规"
            },
            trios=family_report(rows),
        )
    out["requests"] = dict(
        fixed_p=sum(typed[k]["ask"] for k in static if k.startswith("P")),
        fixed_d=sum(typed[k]["ask"] for k in static if k.startswith("D")),
        structured=sum(v["ask"] for v in uncertain.values()),
        plainU=sum(label(v) == "U" for v in missing.values()),
    )
    return out, {**methods, **other}


def replication(methods, clients):
    rows = {}
    matrix = {}
    for name in clients:
        rows[name] = {}
        for kind in ["plain", "structured"]:
            got, _ = normal(name, kind, rep=True)
            rows[name][kind] = got
            refs = {k: v for k, v in corpus().items() if k in got}
            require(len(refs) == 34)
            matrix[name + "_" + kind] = dict(
                **score(refs, got),
                diff_from_primary=[k for k in got if label(got[k]) != label(methods[kind][k])],
                p3=score({k: z for k, z in refs.items() if k.startswith("P")}, got),
                context=score({k: z for k, z in refs.items() if k.startswith("F")}, got),
            )
    if len(clients) == 2:
        for kind in ("plain", "structured"):
            a, b = rows["codex"][kind], rows["antigravity"][kind]
            same = {k: v for k, v in a.items() if label(v) == label(b[k])}
            matrix["both_" + kind] = dict(
                agree=len(same),
                agree_wrong=[k for k in same if label(same[k]) != corpus()[k]["expect"]],
                disagree=[k for k in a if k not in same],
            )
    return matrix, rows


def routes():
    results = asyncio.run(routing.run())
    cases = routing.cases()
    out = {}
    for kind in ("bare", "near", "select", "bounded", "bounded_guard"):
        votes = {k: x[kind] for k, x in results.items()}
        count = 0
        chars = 0
        extra = 0
        primary = 0
        for i, keys in enumerate(routing.groups()):
            t = routing.Route(kind, i, {k: results[k]["pickup"] for k in keys})
            chars += t.chars
            primary += t.text_chars
            if kind == "select":
                extra += sum(len(a[0]) for k in keys for a in cases[k]["options"])
            for v in t.ctx.values():
                count += len(v.splitlines())
        available = {}
        for key, v in cases.items():
            picked = results[key]["pickup"]["index"]
            available[key] = {
                "bare": set(),
                "near": {"1"},
                "select": set() if picked is None else {str(picked + 1)},
            }.get(kind, {str(i + 1) for i in range(len(v["options"]))})
        unsupported = [
            k
            for k, v in cases.items()
            if label(votes[k]) == v["expect"] and not support.minimum(v) <= available[k]
        ]
        out[kind] = dict(
            **score(cases, votes),
            correct_without_all_cues=unsupported,
            read=count,
            extra_chars=chars,
            primary_chars=primary,
            directory_chars=extra,
            request_body_chars=primary * (2 if kind == "select" else 1) + extra + chars,
            by_domain={
                d: score({k: v for k, v in cases.items() if v["domain"] == d}, votes) for d in "人事规"
            },
        )
    needed = {k: r for k, r in cases.items() if r["need"] in "12"}
    required_both = [k for k, r in cases.items() if r["need"] == "3"]
    out["selection"] = dict(
        n=len(needed),
        correct=sum(results[k]["pickup"]["index"] == int(v["need"]) - 1 for k, v in needed.items()),
        near=sum(v["need"] == "1" for v in needed.values()),
        need_both=required_both,
        no_pick=sum(v["pickup"]["index"] is None for v in results.values()),
    )
    return out, results


def search_scores():
    rows = asyncio.run(discovery.run())
    joined = {}
    for row in rows:
        key = row["retrieval"] + "_" + row["judge"]
        if key not in joined:
            joined[key] = {
                k: 0 if isinstance(v, int) else []
                for k, v in row.items()
                if k not in ("site", "judge", "retrieval")
            }
        for k in joined[key]:
            joined[key][k] += row[k]
    return joined


def confirmation():
    rows = asyncio.run(support.run())
    groups = {}
    for split, refs in [("Z", routing.cases()), ("K", support.extra())]:
        for m, v in rows.items():
            if split == "Z" and m == "baseline":
                continue
            stat = score(refs, v)
            if m == "anchors":
                missing = [k for k in refs if not support.minimum(refs[k]) <= set(v[k]["used"])]
                stat.update(
                    missing_cues=missing,
                    exact_and_cited=sum(
                        k not in missing and label(v[k]) == r["expect"] for k, r in refs.items()
                    ),
                    cited=sum(len(v[k]["used"]) for k in refs),
                )
            groups[split + "_" + m] = stat
    return groups, rows


def detailed_usage():
    stats = {}
    by_stage = {}
    for p in sorted(RUNS.glob("*.json")):
        r = load(p)
        b = r["block"]
        kind = r["kind"]
        name = r["client"]
        group = (
            ("confirmation" if int(b[1:]) >= 4 else "cited")
            if b[0] == "v"
            else "discovery"
            if b.startswith(("search", "recheck"))
            else "replica"
            if b[0] in "rg"
            else "routing"
            if b[0] == "z"
            else "scope"
            if b[0] == "f"
            else "no_scope"
            if b[0] == "m"
            else "fixed"
        )
        for index, k in [(stats, name), (by_stage, f"{name}-{group}-{kind}")]:
            c = index.setdefault(k, Counter())
            c.update(
                requests=1,
                seconds=r["seconds"],
                retried=int(r["attempt"] == 2),
                failed=int(not r["valid"]),
                usage_missing=int(not r.get("usage")),
                reported=int(bool(r.get("reported"))),
            )
            if r.get("usage"):
                for i in ("input_tokens", "output_tokens", "cache_tokens"):
                    c[i] += r["usage"].get(i, 0) or 0
            if r.get("error"):
                c[r["error"]] += 1
    for r in [stats, by_stage]:
        for n, t in r.items():
            t["seconds"] = round(t["seconds"], 2)
    return dict(total=stats, by_stage=by_stage)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--partial", action="store_true")
    ap.add_argument("--save", action="store_true")
    args = ap.parse_args()
    verify()
    out, m = metrics()
    out["replication"], _ = replication(m, ["codex"] if args.partial else list(MODELS))
    if not args.partial:
        out["search"] = search_scores()
        out["routing"], _ = routes()
        out["confirm"], _ = confirmation()
    out["usage"] = detailed_usage()
    for k in ("P", "D", "F"):
        for name, r in out[k].items():
            if k == "F":
                r = dict(r["total"], trios=r["trios"]["passed"])
            print(
                k,
                name,
                *(
                    r.get(v, "-")
                    for v in [
                        "exact",
                        "tp",
                        "miss",
                        "negative_warning",
                        "forced",
                        "pending",
                        "properU",
                        "trios",
                        "changed8",
                        "soft",
                    ]
                ),
            )
    if args.save:
        require(not args.partial)
        (HOME / "metrics.json").write_text(
            json.dumps(out, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf8"
        )
    print(enc(out["usage"]["total"]))


if __name__ == "__main__":
    main()
