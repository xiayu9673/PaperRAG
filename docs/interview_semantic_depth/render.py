"""Build a standalone, no-network diagnostic view of fixed fictional cases."""

from __future__ import annotations

import json
import sys

from .cards import HERE
from .followup import held_back
from .inputs import load
from .run import offline


def display():
    raw = json.loads((HERE / "pairs.json").read_bytes())
    added = json.loads((HERE / "followup_rows.json").read_bytes())
    known = {(e.suite, e.name): e for e in [*load()[0], *held_back()]}
    first = {(batch, row["name"]): row for batch, rows in raw.items() for row in rows}
    groups = {}
    for pair, rows in added.items():
        suite, arm = pair.split("/")
        out = []
        for row in rows:
            item = known[suite, row["name"]]
            g = item.given
            initial = first.get((suite, item.name), row)["modes"]
            methods = [
                initial["native"],
                initial["native+"],
                *[row["modes"][k] for k in ("raw", "gate", "narrow")],
            ]
            ids = list(dict.fromkeys([*item.gold.picks, *[i for v in methods for i in v["picks"]]]))
            units = g.snapshot["units"]
            source = [units[k]["source"] for k in g.pair]
            names = ["规章" if g.snapshot["sources"][s]["edition"] == "policy" else "访谈" for s in source]
            out.append(
                dict(
                    key=item.name,
                    group=item.family,
                    kind=item.gold.label,
                    gap=item.gold.gap,
                    quotes=[units[k]["text"] for k in g.pair],
                    media=names,
                    refs=[
                        [uid, source.index(units[uid]["source"]), units[uid]["text"], uid in item.gold.picks]
                        for uid in ids
                    ],
                    votes=[[v["label"], v["passed"], v["picks"], v["gap"], v["reason"]] for v in methods],
                )
            )
        groups[pair] = out
    data = json.dumps(groups, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    return (HERE / "view.tpl").read_text(encoding="utf8").replace("__DATA__", data)


if __name__ == "__main__":
    sys.addaudithook(offline)
    text = display()
    path = HERE / "report.html"
    if sys.argv[1:] == ["--write"]:
        path.write_text(text, encoding="utf8")
    elif sys.argv[1:] == ["--verify"]:
        assert path.read_text(encoding="utf8") == text
    else:
        raise ValueError("Use --write or --verify")
