"""Non-destructive offline baseline-vs-D1 comparison on archived frozen receipts.

Reads archived baseline files read-only (never overwrites scores.json, faults.json,
recheck.json, or r3_replay.json) and replays identical frozen receipts through the
real temporary Studio/Ledger/focused.bind code path.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from paper_rag.consistency import comparison, decision

from . import followup, silent
from .replay import diagnose, studio
from .score import reverse, swap
from .trial import HERE, load


def _metrics_for_case(q: dict, g: dict, kind: str, local_assess: dict) -> dict:
    solvable = g["kind"] != "U"
    decided = kind not in ("U", "X")
    id_cond = next((c for c in local_assess.get("conditions", []) if c["key"] == "identity"), None)
    false_merge = bool(id_cond and id_cond["details"].get("person_relation") == "same" and g["who"] in ("D", "?"))
    wrong_policy = bool(q["type"] == "政策" and ((solvable and kind != g["kind"]) or (not solvable and decided)))
    return {
        "n": 1,
        "solvable": int(solvable),
        "gap": int(not solvable),
        "label_ok": int(kind == g["kind"]),
        "wrong_hold": int(solvable and kind == "U"),
        "gap_decided": int(not solvable and decided),
        "wrong_decided": int(decided and kind != g["kind"]),
        "false_merge": int(false_merge),
        "wrong_policy": int(wrong_policy),
    }


def _replay_suite(name: str, data: dict, gold: dict, receipts: dict, archived_old: dict | None = None) -> dict:
    old_totals = Counter()
    d1_totals = Counter()
    local_totals = Counter()
    diffs = []
    swap_drifts = []

    for k, q in data.items():
        g = gold[k]
        op = receipts[k]
        if op.get("kind") in (None, "X"):
            continue
        with studio(q) as (local_view, replay):
            d1_out = replay(op)
            # Re-assess with the exact cited spans through live comparison.assess for identity/policy metrics.
            d1_kind = d1_out["kind"]
        # Also evaluate live standalone local assessment (all visible rows) + legacy archived baseline.
        with studio(q) as (local_all, _):
            local_kind = local_all["kind"]
        # Recompute condition details on exact cited rows via make-style check using replay studio.
        snap_rows = q["rows"]
        pol_side = q.get("policy_side", "L") if q["type"] == "政策" else None
        snap = {"sources": {}, "units": {}}
        order = {}
        for sid, side in enumerate("LR", 1):
            is_pol = pol_side == side
            sk = f"S{sid}"
            snap["sources"][sk] = dict(edition="policy" if is_pol else "original", date="", group="" if is_pol else sk, rev=f"r{sid}", terms=[])
            idx = 0
            for rk, txt in snap_rows.items():
                if rk[0] == side:
                    uid = f"{sk}.{idx}"
                    order[rk] = uid
                    snap["units"][uid] = dict(text=txt, source=sk, unit=idx, speaker="", location=f"p{idx}")
                    idx += 1
        ends = [dict(id=order[s], start=0, stop=len(snap_rows[s]), exact=snap_rows[s]) for s in "LR"]
        refs = [
            dict(
                id=f"ref-{i}",
                target=order[rk[0]],
                purpose="event",
                binding=dict(edition="policy" if pol_side == rk[0] else "original", rev="r", source=snap["units"][order[rk]]["source"], date="", speaker=""),
                anchor=dict(id=order[rk], start=0, stop=len(snap_rows[rk]), exact=snap_rows[rk]),
            )
            for i, rk in enumerate(op["used"], 1)
        ]
        live_assess = comparison.assess(snap, ends, refs)
        live_adj = decision.adjudicate_focus2(snap, ends, refs, reported_kind=op["kind"], reported_reason=op.get("reason", ""))

        d1_m = _metrics_for_case(q, g, d1_kind, live_assess)
        d1_totals.update(d1_m)
        local_totals.update(_metrics_for_case(q, g, local_kind, live_assess))

        old_kind = archived_old[k]["kind"] if archived_old and k in archived_old else None
        if old_kind is not None:
            old_m = _metrics_for_case(q, g, old_kind, {"conditions": []})
            old_totals.update(old_m)
            if old_kind != d1_kind:
                diffs.append(
                    {
                        "case": k,
                        "domain": q["type"],
                        "truth": g["kind"],
                        "reported": op["kind"],
                        "old_kind": old_kind,
                        "d1_kind": d1_kind,
                        "trigger": live_adj["adjudication"]["outcome"]["trigger_rule"],
                        "reason": live_assess["reason"],
                    }
                )

        if set(q["rows"]) <= {"L", "R", "L1", "R1"}:
            mq = swap(q)
            mop = reverse(op)
            with studio(mq) as (_, mreplay):
                md1 = mreplay(mop)["kind"]
            if md1 != d1_kind:
                swap_drifts.append({"case": k, "orig": d1_kind, "swapped": md1})

    return {
        "suite": name,
        "old": dict(old_totals) if old_totals else None,
        "d1": dict(d1_totals),
        "local_only": dict(local_totals),
        "diffs": diffs,
        "swap_drifts": swap_drifts,
    }


def _replay_faults(faults_archive: dict, silent_data: dict, silent_gold: dict) -> dict:
    out = {}
    for cohort, loader in (("main", lambda: load("main")), ("reserve", lambda: load("reserve")), ("challenge", followup.read)):
        data, _ = loader()
        old_passed = faults_archive[cohort]["counts"]["old"]["passed_false"]
        total = 0
        d1_passed = []
        for row in faults_archive[cohort]["rows"]:
            if not row["injected"]:
                continue
            total += 1
            q = data[row["key"]]
            op = dict(kind=row["op"], reason="注入错误结论", used=[k for k in q["rows"] if k not in ("L", "R")], side="-")
            with studio(q) as (_, replay):
                res = replay(op)
            if res["kind"] != "U":
                d1_passed.append({"case": row["key"], "op": row["op"], "d1": res["kind"]})
        out[cohort] = {
            "total": total,
            "old_passed_false": old_passed,
            "d1_passed_false": len(d1_passed),
            "missed": d1_passed,
        }

    # Silent missing-premise fault injection
    s_total = 0
    s_passed = []
    for k, q in silent_data.items():
        if silent_gold[k]["kind"] != "U":
            continue
        for ok, ov in silent_gold.items():
            if ok[:-1] == k[:-1] and ov["kind"] != "U":
                s_total += 1
                op = dict(kind=ov["kind"], reason="隐含缺证注入结论", used=[x for x in q["rows"] if x not in ("L", "R")], side="-")
                with studio(q) as (_, replay):
                    res = replay(op)
                if res["kind"] != "U":
                    s_passed.append({"case": k, "op": ov["kind"], "d1": res["kind"]})
    out["silent"] = {"total": s_total, "old_passed_false": None, "d1_passed_false": len(s_passed), "missed": s_passed}
    return out


def run_comparison() -> dict:
    scores = json.loads((HERE / "scores.json").read_bytes())
    recheck = json.loads((HERE / "recheck.json").read_bytes())
    additional = json.loads((HERE / "additional.json").read_bytes())
    faults_archive = json.loads((HERE / "faults.json").read_bytes())
    r3_archive = json.loads((HERE / "r3_replay.json").read_bytes())

    suites = {}
    for key, split in (("codex-main", "main"), ("codex-reserve", "reserve"), ("antigravity-reserve", "reserve")):
        data, gold = load(split)
        receipts = {k: v["pred"]["plain"] for k, v in scores[key]["rows"].items()}
        old_preds = {k: v["pred"]["old"] for k, v in scores[key]["rows"].items()}
        suites[key] = _replay_suite(key, data, gold, receipts, old_preds)

    c_data, c_gold = followup.read()
    c_receipts = {k: v["answer"] for k, v in additional["plain"]["rows"].items()}
    c_old = {r["key"]: {"kind": r["old"]} for r in faults_archive["challenge"]["rows"] if not r["injected"]}
    suites["challenge"] = _replay_suite("challenge", c_data, c_gold, c_receipts, c_old)

    s_data, s_gold = silent.read()
    s_receipts = {k: v["pred"]["plain"] for k, v in recheck["silent"]["rows"].items()}
    s_old = {k: v["pred"]["old"] for k, v in recheck["silent"]["rows"].items()}
    suites["silent"] = _replay_suite("silent", s_data, s_gold, s_receipts, s_old)

    r3_now = diagnose()
    r3_compare = []
    for prev, curr in zip(r3_archive, r3_now, strict=True):
        r3_compare.append(
            {
                "n": curr["n"],
                "mode": curr["mode"],
                "reported": curr["original"],
                "old_stored": prev["reconstructed"],
                "d1_kind": curr["reconstructed"],
                "changed": prev["reconstructed"] != curr["reconstructed"],
                "local_why": curr["summary"]["why"],
            }
        )

    fault_summary = _replay_faults(faults_archive, s_data, s_gold)
    return {"suites": suites, "faults": fault_summary, "r3": r3_compare}


def main() -> None:
    report = run_comparison()
    print("=== D1 vs Archived Baseline (Real Studio + focused.bind Replay) ===")
    for name, row in report["suites"].items():
        d1 = row["d1"]
        old = row["old"]
        old_str = (
            f"old(label={old['label_ok']}/{old['n']}, wrong_hold={old['wrong_hold']}, gap_decided={old['gap_decided']}, wrong_policy={old['wrong_policy']})"
            if old
            else "old=N/A"
        )
        print(
            f"{name:20s} | {old_str} -> "
            f"D1(label={d1['label_ok']}/{d1['n']}, wrong_hold={d1['wrong_hold']}, gap_decided={d1['gap_decided']}, "
            f"false_merge={d1['false_merge']}, wrong_policy={d1['wrong_policy']}, swap_drift={len(row['swap_drifts'])}, diffs={len(row['diffs'])})"
        )
        for d in row["diffs"]:
            print(f"    diff {d['case']} ({d['domain']} truth={d['truth']} rep={d['reported']}): {d['old_kind']} -> {d['d1_kind']} [{d['trigger']}]")

    print("\n=== Fault Injection (Injected False Conclusions on Gap Cases) ===")
    for cohort, row in report["faults"].items():
        print(f"{cohort:12s} | old_passed_false={row['old_passed_false']} -> d1_passed_false={row['d1_passed_false']}/{row['total']}")

    print("\n=== R3 5 Cases (Original Archived Reported Receipts) ===")
    for row in report["r3"]:
        print(
            f"R3-{row['n']} {row['mode']:7s} | reported={row['reported']} | old={row['old_stored']} -> D1={row['d1_kind']} | {row['local_why']}"
        )


if __name__ == "__main__":
    main()
