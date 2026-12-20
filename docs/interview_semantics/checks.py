"""Offline audit. No transport calls or project directories."""

from __future__ import annotations

import unittest
from collections import Counter

from . import analyze, discovery, render, routing, support
from . import experiment as e


def validate_dataset():
    e.verify()
    windows = e.load(e.HOME / "windows.json")
    assert discovery.setup() == windows and windows["plan"] == e.load(e.HOME / "windows.v1.json")["plan"]
    assert e.load(e.HOME / "route-freeze.json") == routing.seal()
    assert e.load(e.HOME / "confirm-freeze.json") == support.lock()
    gold = e.corpus()
    assert len(gold) == 104
    assert (
        len(
            set(e.schedule()[b][i] for b in e.schedule() if b[0] in "sf" for i in range(len(e.schedule()[b])))
        )
        == 104
    )
    for b, keys in e.schedule().items():
        assert len(keys) == len({k[:3] for k in keys}) and len(keys) <= 8
    for z in range(1, 19):
        rows = [gold[f"F{z:02}" + k] for k in "ynu"]
        assert len({e.enc([x["text"], x["date"], x["ctx"][0]]) for x in rows}) == 1
        assert len({x["ctx"][1] for x in rows}) == len({x["expect"] for x in rows}) == 3
    assert len(routing.cases()) == 24 and len(support.extra()) == 12


def all_trials():
    for name in e.MODELS:
        for b in e.schedule():
            if name != "codex" and b[0] not in "rg":
                continue
            for kind in ["plain", "structured"]:
                yield name, e.Trial(kind, b)
    c = e.transport.Client("codex", e.MODELS["codex"], "offline")
    for site in (0, 1):
        plan, refs, local = discovery.source(site)
        combined = set(plan.menu)
        for i, p in enumerate(plan.pending()):
            for kind in ["current", "wide"]:
                t = discovery.Finder(site, kind, p)
                yield "codex", t
                combined.update(map(tuple, discovery.replay(c, t)["request"]["pairs"]))
        order = sorted(combined)
        e.random.Random(e.SEED + site + 900).shuffle(order)
        for j, rows in enumerate(e.agent.batches(order, e.agent.BATCH)):
            for kind in ["plain", "structured"]:
                yield "codex", discovery.Readback(site, kind, j, rows, plan)
    for i in range(4):
        t = routing.Route("pickup", i)
        yield "codex", t
        selected = discovery.replay(c, t)
        for kind in ["bare", "near", "select", "bounded", "bounded_guard"]:
            yield "codex", routing.Route(kind, i, selected)
    for t in support.inputs():
        yield "codex", t


def audit():
    validate_dataset()
    counts = Counter()
    checked = set()
    for name, t in all_trials():
        msg = t.messages()
        wire = e.enc(msg)
        assert not any(
            x in wire
            for x in (
                "!DENIED",
                "/Users/",
                "PrivateTrials",
                '"expect"',
                '"need"',
                '"truth"',
                '"gold"',
                '"case"',
            )
        )
        paths = sorted(e.RUNS.glob(f"{name}-{t.kind}-{t.block}-*.json"))
        assert 1 <= len(paths) <= 2
        for i, p in enumerate(paths, 1):
            assert p not in checked
            checked.add(p)
            r = e.load(p)
            assert (r["model"], r["client"], r["kind"], r["block"], r["attempt"]) == (
                e.MODELS[name],
                name,
                t.kind,
                t.block,
                i,
            )
            assert r["request"] == e.digest(msg) and r["keys"] == t.keys
            if r["valid"]:
                assert i == len(paths) and all(z["ok"] for z in t.check(r["response"]).values())
                counts["valid"] += 1
            else:
                counts[r["error"]] += 1
                if r["error"] == "KeyError":
                    assert t.block == "recheck0b0" and t.kind == "structured"
                    assert all(z["ok"] for z in t.check(r["response"]).values())
                elif "response" in r:
                    try:
                        result = t.check(r["response"])
                    except (ValueError, KeyError, TypeError):
                        continue
                    assert not all(z["ok"] for z in result.values())
        counts["batches"] += 1
    assert checked == set(e.RUNS.glob("*.json"))
    return counts


class CheckStudy(unittest.TestCase):
    def test_receipts(self):
        self.assertGreater(audit()["batches"], 100)

    def test_score_cross_checks(self):
        out, m = analyze.metrics()
        out["replication"], _ = analyze.replication(m, list(e.MODELS))
        out["search"] = analyze.search_scores()
        out["routing"], _ = analyze.routes()
        out["confirm"], _ = analyze.confirmation()
        out["usage"] = analyze.detailed_usage()
        self.assertEqual(out, e.load(e.HOME / "metrics.json"))
        for section in ("plain", "structured", "local"):
            self.assertLessEqual(
                out["F"][section + "0" if section != "local" else "local"]["total"]["exact"], 18
            )
        self.assertEqual(render.render(), (e.HOME / "report.html").read_text(encoding="utf8"))

    def test_foreign_or_missing_slots(self):
        t = routing.Route("pickup", 0)
        v = {k: 0 for k in t.directory}
        v["x1"] = next(iter(t.directory["x2"]))
        with self.assertRaises(ValueError):
            t.check(e.enc(v))
        v.pop("x2")
        with self.assertRaises(ValueError):
            t.check(e.enc(v))
        with self.assertRaises(ValueError):
            t.check('{"x1":0,"x1":0}')

    def test_anchors_cannot_cross_cases(self):
        t = support.Cited(2)
        raw = e.unpack(e.load(sorted(e.RUNS.glob("codex-anchors-v2-*.json"))[-1])["response"])
        raw["x1"][-1] = [next(iter(t.stock[t.keys[1]]))]
        with self.assertRaises(ValueError):
            t.check(e.enc(raw))
        raw["x1"][-1] = []
        raw["x1"][1] = "伪造短引"
        self.assertFalse(t.check(e.enc(raw))[t.keys[0]]["ok"])

    def test_negative_and_unresolved_differ(self):
        ref = {"i": dict(expect="U"), "j": dict(expect="N")}
        res = analyze.score(ref, {"i": dict(ok=True, labels=["R"]), "j": dict(ok=True, labels=["U"])})
        self.assertEqual((res["forced"], res["blocked_negative"], res["exact"]), (1, 1, 0))

    def test_filtered_context(self):
        hidden = 0
        for n in range(4):
            t = routing.Route("pickup", n)
            for k, values in t.directory.items():
                if len(values) == 1:
                    hidden += 1
                    self.assertEqual(len(routing.Route("bounded", n).directory[k]), 1)
        self.assertEqual(hidden, 3)
        self.assertEqual(len(support.extra()["K11"]["options"]), 1)


if __name__ == "__main__":
    unittest.main()
