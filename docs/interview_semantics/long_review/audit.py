"""Verify the frozen synthetic review and exercise withheld required evidence without a model."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from paper_rag.feedback import InputProblem

from .corpus import CONTEXT, HERE, cases, files, plans, sig
from .diagnose import score, wording
from .run import (
    Client,
    agent,
    freeze,
    isolated,
    markers,
    overview,
    review,
    scope,
    support,
)


def check_permissions():
    """A known required link has been withheld. No request ever leaves the process."""
    bank = {x.code: x for x in cases()}
    counts = Counter()
    with isolated("near") as ledger:
        for site in (0, 1):
            _, snap, live = freeze(ledger, site, "near")
            for name, pos in markers(site, "near").items():
                ex = bank[name]
                ends = [scope.end(snap, i, txt) for (i, _), txt in zip(pos, (ex.left, ex.right), strict=True)]
                pid = scope.pair_key(snap, ends)
                refs = [
                    support.make(
                        snap,
                        "offline",
                        pid,
                        ends,
                        scope.end(snap, cue, txt),
                        uid,
                        "event",
                        j + 1,
                        live,
                        required=True,
                    )
                    for j, ((uid, cue), txt) in enumerate(zip(pos, (ex.cue_a, ex.cue_b), strict=True))
                ]
                target = dict(
                    pair_id=pid, ends=ends, refs=refs[:1], revision=2, needed=[r["id"] for r in refs]
                )
                opt = dict(run_id="offline", mode="local", supplement="bounded", policy=ex.policy)
                reader = review.Reader(opt, target)
                plan = agent.Plan(
                    opt, Client("test", "dummy", "offline"), snap, dict(menu=[]), [], reader=reader
                )
                (packet,) = plan.pending()
                wire = json.loads(packet.messages()[1]["content"])
                available = wire["context"]["x1"]
                assert len(available) == 1 and available[0][-1] == ex.cue_a and ex.cue_b not in str(wire)
                counts["right_omitted"] += 1
                token, a, b = wire["pairs"][0]

                def parse(ids):
                    # Intentionally overconfident simulated answer to test the acceptance gate only.
                    return packet.parse(
                        json.dumps({token: ["R" if ex.policy else "T", a[-1], b[-1], "控制用回执", ids]})
                    )

                _, hits = parse([available[0][0]])
                assert len(hits) == 1 and hits[0]["kind"] == "U" and hits[0]["incomplete"]
                counts["downgraded"] += 1
                try:
                    parse(["made-up-ref"])
                except InputProblem:
                    counts["invented_rejected"] += 1
                else:
                    raise AssertionError("accepted a nonexistent reference")
    return dict(counts)


def checked(root):
    bank = {x.code: x for x in cases()}
    docs = {}
    rows = {}
    totals = {}
    for h in ("lexical", "vectors"):
        summary = json.loads((root / (h + ".json")).read_text())
        assert len(summary) == 6
        totals[h] = {}
        for layout in CONTEXT:
            selected = [s for s in summary if s["layout"] == layout]
            rr = {r["code"]: r for s in selected for r in s["probes"]}
            assert len(selected) == 2 and len(rr) == len(bank) == 25
            assert all(
                v["expected"] == bank[key].label
                and v["site"] == int(next(i for i, x in enumerate(cases()) if x.code == key) % 2)
                for key, v in rr.items()
            )
            assert all(r["selected"] and r["in_window"] for r in rr.values())
            assert all(r["isolated"] == r["announced"] for r in rr.values())
            assert all(r["manual"] == (1 if layout == "withheld" else 2) for r in rr.values())
            if layout == "withheld":
                assert all(
                    "R" not in r[k] for r in rr.values() for k in ("suggestions", "bounded", "directory")
                )
            if layout == "far":
                assert all(min(r["distance"]) >= 15 for r in rr.values())
            else:
                assert all(r["distance"] == [1, 1] for r in rr.values())
            if h == "lexical":
                rows[layout] = rr
            for key, v in rr.items():
                assert {k: s for k, s in v.items() if k != "method"} == {
                    k: s for k, s in rows[layout][key].items() if k != "method"
                }
                assert v["announced"] == rows["near"][key]["announced"]
            totals[h][layout] = dict(
                **overview(rr.values()),
                **{
                    k: sum(s[k] for s in selected)
                    for k in ("chars", "units", "windows", "candidates", "hints")
                },
            )
    for site in range(2):
        near, far, withheld = [plans(site, l) for l in CONTEXT]
        assert near[0] == withheld[0] and near[1] == withheld[1]
        for i in range(4):
            assert Counter(near[0][i]) == Counter(far[0][i])
        for k in near[1]:
            assert [e[:2] for e in near[1][k]] == [e[:2] for e in far[1][k]]
        for l in CONTEXT:
            data = plans(site, l)[0]
            docs[str(site) + l] = dict(
                hash=sig(list(files(data))),
                interview=sum(sum(len(s) for s in data[i]) for i in range(3)),
                policies=sum(map(len, data[3])),
            )
    manual = json.loads((root / "manual.json").read_text())
    assert {r["code"] for r in manual} == set(bank)
    for r in manual:
        assert r["both"]["status"] == rows["far"][r["code"]]["after"]
        assert r["left"]["status"] == rows["withheld"][r["code"]]["after"]
    diag = json.loads((root / "diag.json").read_text())
    assert score(diag["rows"]) == diag["summary"] and wording() == diag["wording"]
    assert all(not any(s["rank"].values()) for r in diag["rows"] for s in r["sides"] if not s["present"])
    for l in CONTEXT:
        assert diag["summary"][l]["current"]["both"] == totals["lexical"][l]["both_auto"]

    def matrix(tags):
        return dict(
            n=len(tags),
            exact=sum(t == bank[k].label for k, t in tags.items()),
            target_hit=sum(t == bank[k].label and t in "CTR" for k, t in tags.items()),
            false_alarm=sum(t in "TCR" and bank[k].label in "NU" for k, t in tags.items()),
            pending=sum(t == "U" for t in tags.values()),
            pending_correct=sum(t == "U" and bank[k].label == "U" for k, t in tags.items()),
        )

    manual_s = {tag: matrix({r["code"]: r[tag]["kind"] for r in manual}) for tag in ("left", "both")}
    evidence = {r["code"]: r for r in manual}
    output = {}
    for k, case in bank.items():
        rule = rows["near"][k]
        output[k] = dict(
            expect=case.label,
            project=rule["site"],
            positions=rule["where"],
            screen=rule["announced"],
            explanation=rule["before_note"],
            manual=evidence[k],
            access={
                l: {
                    t: rows[l][k][t]
                    for t in ("bounded", "directory", "suggestions", "distance", "incomplete")
                }
                for l in CONTEXT
            },
            probes=[s for s in diag["rows"] if s["code"] == k],
        )
    return dict(
        version="6b64f0e62f2c0bc1b700c6ff3c723e19ae3bc838",
        sources=docs,
        totals=totals,
        manual=manual_s,
        selection=diag["summary"],
        wording=diag["wording"],
        details=output,
        controls=check_permissions(),
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("directory", type=Path)
    opts = cli.parse_args()
    data = checked(opts.directory)
    print(data["manual"], data["controls"])
    (HERE / "results.json").write_text(
        json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf8"
    )
