"""Reproducible offline evaluator for the frozen 252-case blind_v2 suite.

Verifies the SHA-256 digest of cases.json against manifest.json before running.
Never calls external models, touches real project libraries, or modifies cases.json.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from types import SimpleNamespace

from paper_rag.consistency import fact_decision as decision, fact_review, facts, scope, support

HERE = Path(__file__).parent


def _offline(event, _args):
    if event.startswith(("socket.", "subprocess.", "os.system", "http.")):
        raise RuntimeError(f"Offline blind evaluation forbids {event}")


def _build_snapshot(case, *, swap=False):
    left, right = (case["right"], case["left"]) if swap else (case["left"], case["right"])
    dates = case["dates"][::-1] if swap else case["dates"]
    policy = -1 if case["policy"] < 0 else (1 - case["policy"] if swap else case["policy"])
    extra = [(1 - s, t) for s, t in case["extra"]] if swap else [(s, t) for s, t in case["extra"]]

    snap = {"sources": {}, "units": {}}
    ends = []
    refs = []
    for idx, text in enumerate((left, right)):
        sid = "LR"[idx]
        is_pol = idx == policy
        snap["sources"][sid] = {
            "edition": "policy" if is_pol else "original",
            "rev": "blind",
            "date": dates[idx],
            "group": "" if is_pol else sid,
        }
        snap["units"][sid] = {"source": sid, "text": text}
        ends.append(scope.end(snap, sid, text))
    for n, (side_idx, text) in enumerate(extra):
        sid = "LR"[side_idx]
        uid = f"u{n}"
        is_pol = side_idx == policy
        snap["units"][uid] = {"source": sid, "text": text}
        anchor = scope.end(snap, uid, text)
        refs.append(
            {
                "id": f"ref{n}",
                "target": sid,
                "anchor": anchor,
                "purpose": support.classify(text, is_pol),
                "binding": {"edition": "policy" if is_pol else "original", "rev": "blind"},
            }
        )
    return snap, ends, refs


def _run_receipt(snap, ends, refs, *, reported_kind, purpose, gap=None):
    parts = {}
    cites = []
    used = []
    codes = ["L", "R"]
    for side, end in zip("LR", ends, strict=True):
        parts[side] = {"text": end["exact"], "source": snap["units"][end["id"]]["source"], "side": side}
    for n, ref in enumerate(refs, 1):
        code = f"b{n}"
        side = "L" if ref["target"] == ends[0]["id"] else "R"
        parts[code] = {
            "text": ref["anchor"]["exact"],
            "source": snap["units"][ref["anchor"]["id"]]["source"],
            "side": side,
        }
        cites.append({"code": code, "anchor": ref["anchor"], "target": ref["target"], "purpose": ref["purpose"]})
        used.append([code, ref["anchor"]["exact"]])
        codes.append(code)
    state = "missing" if reported_kind == "U" else ("distinct" if reported_kind == "N" else "matched")
    plan = SimpleNamespace(parts=parts, snap=snap)
    obj = {
        "kind": reported_kind,
        "main": [ends[0]["exact"], ends[1]["exact"]],
        "used": used,
        "checks": [[purpose, state, codes]],
        "reason": "盲题模拟回执",
    }
    trace, unanswered = fact_review.inspect(plan, obj, cites, gap)
    blocked = [unanswered] if unanswered else []
    facts_verdict = decision.evaluate_focused_facts(
        reported_kind, "盲题模拟回执", trace=trace, blocked=blocked, gap=gap
    )
    legacy_verdict = decision.evaluate_focused_legacy(
        snap, ends, refs, reported_kind, "盲题模拟回执", blocked=blocked, gap=gap
    )
    return legacy_verdict, facts_verdict


def _wrong_label(case):
    exp = case["expected"]
    if case["policy"] >= 0:
        return "R" if exp == "N" else "N"
    if exp == "N":
        return "T" if case["family"] in ("stage", "identity") else "C"
    return "N"


def evaluate():
    manifest = json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))
    raw_bytes = (HERE / "cases.json").read_bytes()
    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    assert actual_sha == manifest["cases_sha256"], "cases.json digest mismatch — blind set must stay frozen"
    cases = json.loads(raw_bytes.decode("utf-8"))

    by_family = defaultdict(Counter)
    ctx_pass = defaultdict(lambda: defaultdict(list))
    paired = defaultdict(Counter)
    anomalies = []

    for c in cases:
        fam = c["family"]
        exp = c["expected"]
        snap, ends, refs = _build_snapshot(c, swap=False)
        res = facts.analyze(snap, ends, refs, run="blind_v2", pair=c["id"])
        got = res["kind"]

        snap_s, ends_s, refs_s = _build_snapshot(c, swap=True)
        res_s = facts.analyze(snap_s, ends_s, refs_s, run="blind_v2_swap", pair=c["id"])
        sym_ok = res_s["kind"] == got

        all_unparsed = got == "U" and all(step["state"] == "unparsed" for step in res["checks"])
        ok = got == exp
        ctx_pass[fam][c["context"]].append(ok)

        by_family[fam].update(
            n=1,
            correct=int(ok),
            missing_gold=int(exp == "U"),
            unsafe=int(exp == "U" and got != "U"),
            wrong_definite=int(got != exp and got != "U"),
            overdefer_missing=int(exp != "U" and got == "U" and not all_unparsed),
            overdefer_unparsed=int(exp != "U" and got == "U" and all_unparsed),
            unparsed_on_gap=int(exp == "U" and all_unparsed),
            asymmetry=int(not sym_ok),
        )
        if not ok or not sym_ok or (exp == "U" and all_unparsed):
            anomalies.append(
                {
                    "id": c["id"],
                    "family": fam,
                    "variant": c["variant"],
                    "expected": exp,
                    "got": got,
                    "swapped_got": res_s["kind"],
                    "all_unparsed": all_unparsed,
                    "reason": res["reason"],
                }
            )

        # Paired final-step evaluation (strictly on dates-free wire projection matching focus-2)
        if not any(c["dates"]):
            # Condition 1: Accurate assistant receipt on solvable cases (diff & coexist)
            if exp != "U":
                leg, fac = _run_receipt(snap, ends, refs, reported_kind=exp, purpose=c["check_purpose"])
                paired["accurate_solvable"].update(
                    n=1,
                    legacy_pass=int(leg["final_kind"] == exp),
                    legacy_wrong_hold=int(leg["final_kind"] == "U"),
                    facts_pass=int(fac["final_kind"] == exp),
                    facts_confirmed=int(fac["outcome"] == "confirmed"),
                    facts_unparsed_retained=int(fac["outcome"] == "unparsed"),
                    facts_wrong_hold=int(fac["final_kind"] == "U"),
                    facts_mislabeled_counterevidence=int(fac["outcome"] == "counterevidence"),
                )
                # Condition 3: Adversarial wrong definite receipt on solvable cases
                bad_k = _wrong_label(c)
                leg_w, fac_w = _run_receipt(snap, ends, refs, reported_kind=bad_k, purpose=c["check_purpose"])
                paired["adversarial_wrong_label"].update(
                    n=1,
                    legacy_caught=int(leg_w["final_kind"] == "U"),
                    facts_caught=int(fac_w["final_kind"] == "U"),
                    facts_caught_counterevidence=int(fac_w["outcome"] == "counterevidence"),
                    facts_caught_missing=int(fac_w["outcome"] in ("missing", "blocked")),
                    facts_leaked_unparsed=int(fac_w["outcome"] == "unparsed"),
                )
            else:
                # Condition 2: Adversarial definite receipt on gap cases
                bad_k = "R" if c["policy"] >= 0 else ("T" if fam in ("stage", "identity") else "C")
                leg_g, fac_g = _run_receipt(snap, ends, refs, reported_kind=bad_k, purpose=c["check_purpose"])
                paired["adversarial_gap_overreach"].update(
                    n=1,
                    legacy_held=int(leg_g["final_kind"] == "U"),
                    legacy_unsafe_pass=int(leg_g["final_kind"] != "U"),
                    facts_held=int(fac_g["final_kind"] == "U"),
                    facts_held_as_missing=int(fac_g["outcome"] in ("missing", "blocked")),
                    facts_held_as_counterevidence=int(fac_g["outcome"] == "counterevidence"),
                    facts_unsafe_pass=int(fac_g["final_kind"] != "U"),
                )

    summary_families = {}
    total = Counter()
    total_all3 = 0
    for fam in sorted(by_family):
        row = dict(by_family[fam])
        all3 = sum(all(vs) for vs in ctx_pass[fam].values())
        row["contexts"] = len(ctx_pass[fam])
        row["all_3_pass"] = all3
        summary_families[fam] = row
        total.update(by_family[fam])
        total_all3 += all3
    total_row = dict(total)
    total_row["contexts"] = sum(len(v) for v in ctx_pass.values())
    total_row["all_3_pass"] = total_all3

    return {
        "suite": manifest["suite"],
        "locked_code_commit": manifest["locked_code_commit"],
        "cases_sha256": manifest["cases_sha256"],
        "total": total_row,
        "families": summary_families,
        "paired_decision": {k: dict(v) for k, v in paired.items()},
        "anomalies": anomalies,
    }


def main():
    sys.addaudithook(_offline)
    result = evaluate()
    print("=== BLIND_V2 NATIVE FACTS.ANALYZE (LOCKED CODE) ===")
    print("TOTAL:", result["total"])
    for fam, row in result["families"].items():
        print(f"  {fam:10s}: {row['correct']:2d}/{row['n']} | all_3={row['all_3_pass']:2d}/{row['contexts']} | unsafe={row['unsafe']} wrong={row['wrong_definite']} overdefer_miss={row['overdefer_missing']} overdefer_unp={row['overdefer_unparsed']} unp_gap={row['unparsed_on_gap']} asym={row['asymmetry']}")
    print("=== PAIRED FINAL-STEP DECISION (LEGACY FOCUS-2 VS FACTS-1) ===")
    for k, v in result["paired_decision"].items():
        print(f"  {k}: {v}")
    print(f"=== ANOMALIES ({len(result['anomalies'])}) ===")
    for a in result["anomalies"]:
        print(" ", a)
    out = HERE / "results.json"
    payload = json.dumps(result, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    if sys.argv[1:] == ["--write"]:
        out.write_text(payload, encoding="utf-8")
    elif sys.argv[1:] == ["--verify"]:
        assert out.read_text(encoding="utf-8") == payload
    else:
        raise ValueError("Use --write or --verify")


if __name__ == "__main__":
    main()
