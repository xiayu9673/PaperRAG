"""Replay exact support attachments via the production ledger, in disposable full-length projects."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from paper_rag.consistency import offline, scope

from .corpus import cases
from .run import freeze, isolated, markers

PURPOSE = {"X02": "identity", "X11": "stage", "X16": "measure", "X20": "scope", "X24": "scope"}


def attach(dest):
    bank = {x.code: x for x in cases()}
    results = []
    with isolated("far") as ledger:
        for site in (0, 1):
            body, snap, live = freeze(ledger, site, "far")
            report = ledger.create(body)
            assert report["snapshot"] == snap
            ctx = {k: body[k] for k in ("project", "generation", "space_id")}
            ctx["run_id"] = report["run_id"]
            for code, positions in markers(site, "far").items():
                example = bank[code]
                ends = [
                    scope.end(snap, i, t)
                    for (i, _), t in zip(positions, [example.left, example.right], strict=True)
                ]
                manual = ledger.handle("pair", dict(ctx, kind="U", ends=ends, note="对读指定位置"))
                pid = manual["pair_id"]
                b = dict(ctx, pair_id=pid)
                decisions = []
                for i, ((uid, cue), text) in enumerate(
                    zip(positions, [example.cue_a, example.cue_b], strict=True)
                ):
                    req = dict(
                        b,
                        anchor=scope.end(snap, cue, text),
                        purpose=PURPOSE[example.family],
                        target=uid,
                        basis_revision=i,
                        required=True,
                    )
                    data = ledger.handle("attach", req)
                    current = next(p for p in data["report"]["pairs"] if p["id"] == pid)
                    ref = current["supports"][-1]
                    assert ref["anchor"]["exact"] == text and ref["target"] == uid
                    loc = ledger.handle("locate", dict(b, support_id=ref["id"]))["sides"][0]
                    assert loc["proof"]["valid"] and loc["unit"]["text"] == text
                    last = current["opinions"][-1]
                    assert last["actor"] == "basis" and len(last["depends"]) == i + 1
                    assert not current["decisions"] and not current["saved"]
                    decisions.append(
                        dict(kind=last["kind"], why=last["reason"], status=current["assessment"]["status"])
                    )
                results.append(dict(code=code, left=decisions[0], both=decisions[1]))
                print("checked", code, flush=True)
            pack = ledger.handle("export", dict(ctx, confirmed=True, include_supports=True))
            restored = offline.restore(pack)
            assert sum(len(row["supports"]) for row in restored["pairs"]) == 2 * len(markers(site, "far"))
            assert not any(row["saved"] or row["decision"] for row in restored["pairs"])
            assert not ledger.db.execute("select count(*) from evidence_items").fetchone()[0]
            print("verified offline export", site, flush=True)
    assert len(results) == 25
    dest.write_text(
        json.dumps(sorted(results, key=lambda r: r["code"]), ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf8",
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    attach(p.parse_args().out)
