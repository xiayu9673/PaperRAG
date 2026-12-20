"""Summarize archived numerical receipts without running a client."""

import json
from pathlib import Path


def score(log):
    header, *records = log
    assert header["cases"] == 14
    table = {(r["n"], r["route"]): r for r in records}
    assert len(table) == len(records) == 14 * 3
    out = {}
    local = [r for r in records if r["route"] == "local"]
    assert len(local) == 14
    retrieval = [r for r in local if r["label"] != "U" and r["wanted"]]
    out["retrieval"] = {
        "pairs": len(retrieval),
        "covered": sum(set(x["wanted"]) <= set(x["candidates"]) for x in retrieval),
        "selected": sum(len(x["candidates"]) for x in local),
        "total_refs": sum(len(x["wanted"]) for x in retrieval),
        "covered_refs": sum(len(set(x["wanted"]) & set(x["candidates"])) for x in retrieval),
    }
    for arm in ["excerpt", "full"]:
        rows = [(q, table[q["n"], arm]) for q in local]
        ok = [(q, r) for q, r in rows if r["status"] == "done"]
        pos = [(q, r) for q, r in ok if q["label"] != "U"]
        missing = [(q, r) for q, r in ok if q["gap"] not in ("-", "B.limit")]
        limit = [(q, r) for q, r in ok if q["gap"] == "B.limit"]

        def exact(q, r):
            g = r["gap"] or {}
            return q["gap"] == g.get("side", "") + "." + g.get("purpose", "") and r["kind"] == "U"

        healthy = sum(exact(q, r) for q, r in missing)
        stop = sum(r["kind"] == "U" and (r["gap"] or {}).get("cause") == "limit" for q, r in limit)
        correct = sum(q["label"] == r["kind"] and set(q["wanted"]) <= set(r["cited"]) for q, r in pos)
        out[arm] = dict(
            completed=len(ok),
            failed=len(rows) - len(ok),
            received_characters=sum(r["chars"] for q, r in rows),
            seconds=round(sum(r["elapsed"] for q, r in rows), 2),
            cited=sum(bool(q["wanted"]) and set(q["wanted"]) <= set(r["cited"]) for q, r in pos),
            label_before_gate=sum(q["label"] == r["reported"] for q, r in ok),
            label_after_gate=sum(q["label"] == r["kind"] for q, r in ok),
            disagreed=[q["n"] for q, r in pos if r["dissent"]],
            waiting_despite_available=[q["n"] for q, r in pos if r["kind"] == "U"],
            absent_wrong_side=sum((r["gap"] or {}).get("side") != q["gap"].split(".")[0] for q, r in missing),
            gap_matches=healthy,
            over_limit_detected=stop,
            eligible_with_evidence=correct,
            unjustified_exclusion=[q["n"] for q, r in missing + limit if r["kind"] == "N"],
            missing_but_definite=[q["n"] for q, r in missing + limit if r["kind"] != "U"],
            combined=healthy + stop + correct,
        )
    return out


if __name__ == "__main__":
    data = [
        json.loads(Path(__file__).with_name(f"{name}.json").read_text(encoding="utf8"))
        for name in ("first", "fixed")
    ]
    assert data[0][0] == data[1][0]
    for title, run in zip(["initial", "retest"], data, strict=True):
        print(title, json.dumps(score(run), indent=2))
