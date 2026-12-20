"""Regression harness. Synthetic anchor pairs are inserted in memory only. This never rewrites the supplied text."""

import argparse
import collections
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from paper_rag.consistency.native import candidates
from paper_rag.embedder import LocalEmbedder

ROOT = Path(__file__).resolve().parent
SETS = {
    "control": "441ee819fdd2315435a8ece6ac81bd63771909cbceb0dc9d69f451c987aec81c",
    "challenge": "7c87432f373011a67e993916c2a472a43abc01bde66015ec3d4a6c976070ddfe",
}


def read(p):
    return json.loads(p.read_text(encoding="utf8"))


def insert(snap, site, name):
    original = snap["units"]
    sources = list(snap["sources"])
    for doc in snap["sources"].values():
        assert not doc["terms"]
    pol = "reference"
    snap["sources"][pol] = dict(terms=[], date="", group="", units=[])
    injection = {}
    info = {}
    cases = (ROOT / (name + ".txt")).read_bytes()
    assert hashlib.sha256(cases).hexdigest() == SETS[name]
    for n, line in enumerate(cases.decode().splitlines()):
        if n % 2 != site:
            continue
        role, a, b = line.split("|")
        i = (n // 2) % len(sources)
        j = (i + 1 + n // (2 * len(sources)) % (len(sources) - 1)) % len(sources)
        u = sources[i]
        v = pol if role in "RP" else sources[j]
        ids = []
        for side, (doc, txt) in enumerate([(u, a), (v, b)]):
            code = "Q%02d.%d" % (n + 1, side)
            ids.append(code)
            injection[code] = dict(text=txt, source=doc)
            snap["sources"][doc]["units"].append(code)
        info[n + 1] = (role, tuple(ids))
    # The synthetic relative-year statement has a stated 2025 interview date.
    # Isolate it in a dedicated source so no date is inferred for the actual documents.
    if site == 0:
        ref = "Q05.1"
        prev = injection[ref]["source"]
        snap["sources"][prev]["units"].remove(ref)
        snap["sources"]["dated"] = dict(terms=[], date="2025-02-01", group="dated", units=[ref])
        injection[ref]["source"] = "dated"
    snap["units"] = {
        **{k: v for k, v in injection.items() if k.endswith(".0")},
        **original,
        **{k: v for k, v in injection.items() if k.endswith(".1")},
    }
    return info


def assess(snap, site, model, name):
    info = insert(snap, site, name)
    r = candidates(snap, model, model is not None)
    selected = {tuple(sorted(p.split("@")[0] for p in t)) for t in r["menu"]}
    matched = collections.defaultdict(set)
    cross = 0
    for hit in r["hits"]:
        pair = tuple(sorted(q["id"] for q in hit["ends"]))
        if any(x.startswith("Q") for x in pair):
            matched[pair].add(hit["kind"])
            if pair not in [t[1] for t in info.values()]:
                cross += 1
    result = []
    for n, (role, pair) in info.items():
        labels = sorted(matched[pair])
        result.append(dict(case=n, expected=role, shortlisted=pair in selected, labels=labels))
    return dict(cases=result, unmarked_other_pairs=cross)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "directory",
        type=Path,
        help="Private directory holding two frozen local comparison snapshots, never added to this repository.",
    )
    cli.add_argument("--set", choices=SETS, default="challenge")
    cli.add_argument("--cache", type=Path)
    args = cli.parse_args()
    model = (
        SimpleNamespace(
            config=SimpleNamespace(model_cache_dir=args.cache),
            embedder=LocalEmbedder(cache_dir=args.cache, idle_unload_seconds=0),
        )
        if args.cache
        else None
    )
    summary = []
    for site in range(2):
        r = read(args.directory / f"Z{site + 1}-local-results.json")
        result = assess(r["result"]["snapshot"], site, model, args.set)
        summary.extend(result["cases"])
        print("site", site + 1, "other unscored", result["unmarked_other_pairs"], flush=True)
    for role in "TCVHRPN":
        rows = [r for r in summary if r["expected"] == role]
        print(
            role,
            "count",
            len(rows),
            "shortlisted",
            sum(r["shortlisted"] for r in rows),
            "hit or false alarm",
            sum(bool(r["labels"]) if role in "NHP" else role in r["labels"] for r in rows),
        )
    print(json.dumps(sorted(summary, key=lambda x: x["case"]), ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
