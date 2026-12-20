"""Synthetic portfolio checks. Load the separately committed R3 files only with their correct digests."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from collections import Counter

from docs.interview_retrieval.fixture import ROOT
from paper_rag.consistency import retrieval

from .cards import HERE
from .inputs import Given, Opinion, load
from .narrow import narrow
from .prototype import GAP_NAMES, anchors, current, local
from .run import offline

R3 = {
    "run.py": "906f7fb80a4f8c951bcb9197b654b15416f2931a61137de6f1fdffa6f99b4cac",
    "cases.txt": "cbf1160eb914de4098f4ce18ce9e5e9089c3a3198d3d0cc5628b5a49a23c3937",
    "fixed.json": "135d31744504722a7d342c96be46f68e0a0c81783dbcdad6d25348a34a4399ff",
}


def r3_data():
    folder = ROOT / "r3"
    if not folder.exists():
        folder = HERE.parents[1] / "dist/sem-lab/snapshot/docs/interview_retrieval/r3"
    for name, digest in R3.items():
        if hashlib.sha256((folder / name).read_bytes()).hexdigest() != digest:
            raise ValueError("Incorrect R3 version")
    spec = importlib.util.spec_from_file_location("_r3_fictional", folder / "run.py")
    program = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(program)
    docs, cases = program.create()
    top, *events = json.loads((folder / "fixed.json").read_bytes())
    assert top["fixture"] == hashlib.sha256(json.dumps([docs, cases], sort_keys=True).encode()).hexdigest()
    items = {(r["n"], r["route"]): r for r in events}
    assert len(events) == len(items) == 42
    snap = {"sources": {}, "units": {}}
    for i, body in docs.items():
        s = f"S{i}"
        for n, t in enumerate(body[:-1]):
            snap["units"][f"{s}.{n}"] = dict(source=s, text=t, unit=n)
        snap["sources"][s] = dict(
            edition="policy" if i == 3 else "original", group=s if i != 3 else "", date="", rev="fixed"
        )
    table = []
    for name, data in cases.items():
        catalog = items[name, "local"]["candidates"]
        g = Given(snap, tuple(data["ends"]), tuple(catalog))
        for route in ("full", "excerpt"):
            rec = items[name, route]
            assert rec["status"] == "done"
            if route == "excerpt":
                assert set(rec["cited"]) <= set(catalog)
            req = rec["gap"]
            gap = (req["side"], GAP_NAMES.get(req["purpose"], req["purpose"])) if req else ("-", "-")
            raw = Opinion(rec["reported"], tuple(rec["cited"]), gap if rec["reported"] == "U" else ("-", "-"))
            assessment = local(g, raw.picks)[1]
            proxy = current(g, raw, assessment)[0]
            actual = Opinion(
                rec["kind"], raw.picks, (gap[0], "额度") if req and req.get("cause") == "limit" else gap
            )
            gate = (actual, "保管缺条件" if req and req.get("purpose") == "custody" else "实际回执")
            variant = narrow(g, raw, gate)[0]

            def ok(op):
                if op.label != data["label"]:
                    return False
                if data["gap"] == "-":
                    return set(data["wanted"]) <= set(op.picks)
                if data["gap"] == "B.limit":
                    return op.gap[1] == "额度"
                side, field = data["gap"].split(".")
                return op.gap == (side, GAP_NAMES[field])

            table.append(
                dict(
                    n=name,
                    route=route,
                    label=data["label"],
                    reported=raw.label,
                    actual=actual.label,
                    mirror=proxy.label,
                    narrow=variant.label,
                    raw_ok=ok(raw),
                    actual_ok=ok(actual),
                    narrow_ok=ok(variant),
                )
            )
    out = {}
    for route in ("full", "excerpt"):
        subset = [q for q in table if q["route"] == route]
        out[route] = dict(
            n=len(subset),
            raw=sum(x["raw_ok"] for x in subset),
            actual=sum(x["actual_ok"] for x in subset),
            narrow=sum(x["narrow_ok"] for x in subset),
            different_projection=[x["n"] for x in subset if x["actual"] != x["mirror"]],
            false_definite=[x["n"] for x in subset if x["label"] == "U" and x["narrow"] != "U"],
            gained=[x["n"] for x in subset if x["narrow_ok"] and not x["actual_ok"]],
            lost=[x["n"] for x in subset if x["actual_ok"] and not x["narrow_ok"]],
        )
        assert out[route]["actual"] == (10 if route == "full" else 9)
    return dict(out, rows=table)


def read(name):
    return json.loads((ROOT / name).read_bytes())


def menus():
    records = load()[0]
    source = {
        "main": read("shortlists.json"),
        "transfer": read("confirm-lists.json"),
        "far": read("stress-lists.json"),
    }
    table = {}
    for group in ("main", "transfer", "far"):
        rows = [e for e in records if e.suite == group]
        totals = Counter()
        packs = []
        for e in rows:
            if not e.gold.picks or (e.gold.label == "U" and group != "far"):
                continue
            g = e.given
            task, key = e.name.split("/") if group == "main" else (e.name[0], e.name)
            prior = source[group][key] if group == "far" else source[group][task][key]["weighted6"]
            assert set(prior) == set(g.menu)
            snap = g.snapshot
            eligible = set(snap["units"]) - {
                uid for item in rows if item.given.snapshot is snap for uid in item.given.pair
            }
            assert set(prior) <= eligible
            ends, _ = anchors(g, ())
            lexical = retrieval.LocalIndex(None).search(snap, ends, identity="locked", allowed=eligible)[
                "options"
            ]
            by = {k: [] for k in ("default", "prior", "two_one", "one_two", "append")}
            for edge in g.pair:
                sid = snap["units"][edge]["source"]
                a = [x["id"] for x in lexical if x["target"] == edge]
                b = [x for x in prior if snap["units"][x]["source"] == sid]
                assert len(a) <= 3 and len(b) <= 3

                def fill(head, other):
                    return list(dict.fromkeys(head[:2] + other + head[2:]))[:3]

                by["default"] += a
                by["prior"] += b
                by["two_one"] += fill(a, b)
                by["one_two"] += fill(b, a)
                by["append"] += list(dict.fromkeys(a + b))
            truth = set(e.gold.picks)
            totals["n"] += 1
            for tag, vals in by.items():
                assert len(vals) <= (12 if tag == "append" else 6)
                totals[tag] += truth <= set(vals)
                totals[tag + "_size"] += len(vals)
            packs.append(dict(name=e.name, wanted=e.gold.picks, menus=by))
        assert totals["n"] == {"far": 25, "transfer": 8, "main": 22}[group]
        table[group] = dict(totals=dict(totals), cases=packs)
    return table


if __name__ == "__main__":
    sys.addaudithook(offline)
    result = dict(r3=r3_data(), menus=menus())
    print({k: v for k, v in result["r3"].items() if k != "rows"})
    for k, v in result["menus"].items():
        print(k, v["totals"])
    s = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=1) + "\n"
    path = HERE / "checks.json"
    if sys.argv[1:] == ["--write"]:
        path.write_text(s, encoding="utf8")
    elif sys.argv[1:] == ["--verify"]:
        assert path.read_text(encoding="utf8") == s
    else:
        raise ValueError("Use --write or --verify")
