"""Development diagnostics with the given support. Does not connect to a client or a live project."""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from paper_rag.consistency import facts

from .followup import held_back
from .inputs import load
from .prototype import anchors, local
from .run import offline


def evaluate():
    stats = defaultdict(Counter)
    rows = defaultdict(list)
    for e in [*load()[0], *held_back()]:
        g = e.given
        key = e.suite
        if len(e.gold.picks) > 2:
            stats[key]["over_budget"] += 1
            continue
        ends, refs = anchors(g, e.gold.picks)
        v = facts.analyze(g.snapshot, ends, refs, run=key, pair=e.name)
        k = e.gold.label
        y = v["kind"]
        b = local(g, e.gold.picks)[0].label
        stats[key].update(
            n=1,
            correct=int(k == y),
            before=int(k == b),
            missing=int(k == "U"),
            unsafe=int(k == "U" and y != "U"),
            was_unsafe=int(k == "U" and b != "U"),
            overdefer=int(k != "U" and y == "U"),
            wrong=int(k != y and y != "U"),
            recovered=int(k != b and k == y),
            regressed=int(b == k and k != y),
        )
        rows[key].append(dict(id=e.name, expected=k, previous=b, current=y, reason=v["reason"]))
    return dict(rule=facts.VERSION, groups=stats, rows=rows)


if __name__ == "__main__":
    sys.addaudithook(offline)
    result = evaluate()
    for group, n in result["groups"].items():
        print(
            group,
            dict(n),
            [
                r["id"]
                for r in result["rows"][group]
                if r["current"] != r["expected"] and r["previous"] == r["expected"]
            ],
        )
    out = Path(__file__).with_name("implementation.json")
    payload = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=1) + "\n"
    if sys.argv[1:] == ["--write"]:
        out.write_text(payload, encoding="utf8")
    elif sys.argv[1:] == ["--verify"]:
        assert out.read_text(encoding="utf8") == payload
    else:
        raise ValueError("Use --write or --verify")
