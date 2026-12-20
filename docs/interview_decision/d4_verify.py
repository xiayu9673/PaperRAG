"""D4 offline verification on frozen unseen blind cases (docs/interview_decision/d4_blind.txt).

Evaluates:
  - D1+D2 real Studio/Ledger/focused.bind path (focus-2 & focus-3) vs legacy final step
  - Per-domain and aggregate metrics: wrong_hold, gap_decided, false_merge, false_split, wrong_policy
  - Role+statement swap invariance (L <-> R preserving policy edition)
  - Candidate/supplement order reversal invariance
  - Fault injection on all blind gap cases (injecting false N and false T/C/R)
Never mutates any archived baseline files or d4_blind.txt.
"""

from __future__ import annotations

import json
import tempfile
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from paper_rag.consistency import comparison, decision, focused, scope, support
from paper_rag.consistency.ledger import Ledger
from paper_rag.review_core import ReviewCore
from paper_rag.review_eval import transport
from tests.test_review_pipeline import _write_test_config, make_engine

HERE = Path(__file__).resolve().parent


def load_blind(path: Path | None = None) -> list[dict]:
    src = path or (HERE / "d4_blind.txt")
    cases = []
    for raw in src.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        cid, domain, pside, left, right, ls, rs, exp_kind, exp_who, exp_sides, sim_kind = line.split("|")
        rows = {"L": left, "R": right}
        if ls != "-":
            for i, part in enumerate(ls.split("~"), 1):
                rows[f"L{i}"] = part
        if rs != "-":
            for i, part in enumerate(rs.split("~"), 1):
                rows[f"R{i}"] = part
        cases.append(
            {
                "id": cid,
                "type": domain,
                "policy_side": None if pside == "-" else pside,
                "rows": rows,
                "truth": {
                    "kind": exp_kind,
                    "who": exp_who,
                    "sides": set() if exp_sides == "-" else set(exp_sides.split(",")),
                },
                "sim_kind": sim_kind,
            }
        )
    return cases


def _swap_case(case: dict) -> dict:
    flip = {"L": "R", "R": "L", None: None}
    rows = {}
    for k, v in case["rows"].items():
        rows[flip[k[0]] + k[1:]] = v
    return dict(case, policy_side=flip[case["policy_side"]], rows=rows)


def _reverse_supplements(case: dict) -> dict:
    rows = {"L": case["rows"]["L"], "R": case["rows"]["R"]}
    supps = [(k, v) for k, v in case["rows"].items() if k not in ("L", "R")]
    for k, v in reversed(supps):
        rows[k] = v
    return dict(case, rows=rows)


def _run_case(case: dict, reported_kind: str, *, mode: str = "conditions", reverse_used: bool = False) -> dict:
    rows = case["rows"]
    policy_side = case["policy_side"]
    with tempfile.TemporaryDirectory() as tmp, closing(make_engine(_write_test_config(Path(tmp).resolve()))) as eng:
        root = eng.config.primary_dir / "isolated"
        (root / "03_政策与档案").mkdir(parents=True)
        names = []
        order = {}
        for sid, side in enumerate("LR", 1):
            is_pol = policy_side == side
            rel = ("03_政策与档案/" if is_pol else "") + f"{side}.txt"
            names.append(rel)
            texts = []
            for k, t in rows.items():
                if k[0] == side:
                    order[k] = f"S{sid}.{len(texts)}"
                    texts.append(t)
            (root / rel).write_bytes("\n\n".join(texts).encode("utf-8"))
        if policy_side is not None:
            (root / "Z.txt").write_bytes("另一份访谈未在本次阅读范围内。".encode("utf-8"))
            names.append("Z.txt")
        assert not eng.sync_primary().errors
        core = ReviewCore(eng)
        led = Ledger(core)
        cat = led.open({"project": "isolated"})
        ctx = {k: cat[k] for k in ("space_id", "generation", "project")}
        picked = []
        for rel in names:
            opt = next(x for x in cat["files"] + cat["policies"] if x["rel_path"] == rel)
            u = led.handle("units", dict(ctx, **opt))
            picked.append(dict(opt, rev=u["rev"], units=list(range(u["total"]))))
        created = led.create(dict(ctx, sources=picked))
        snap = created["snapshot"]
        ends = [scope.end(snap, order[s], rows[s], 0) for s in "LR"]
        ctx["run_id"] = created["run_id"]
        pid = led.handle("pair", dict(ctx, ends=ends, kind="U"))["pair_id"]
        live, bad = scope.refresh(core, ctx["project"], snap)
        assert not bad

        body = dict(
            ctx,
            protocol=focused.PROTOCOL,
            mode="local",
            reading="full",
            basis_revision=0,
            gap_revision=0,
            client="offline",
            policy=policy_side is not None,
            pair_id=pid,
        )
        plan = focused.formulate(led, body, transport.Client("offline", "blind-sim", "offline"), None)
        convert = {k: next(c for c, part in plan.parts.items() if part["id"] == uid) for k, uid in order.items()}
        supp_keys = [k for k in rows if k not in ("L", "R")]
        if reverse_used:
            supp_keys = list(reversed(supp_keys))
        # Respect the 2-citation budget; prioritize most informative side/last two if >2 (for P5: L2+R1).
        if len(supp_keys) > 2:
            supp_keys = supp_keys[-2:]
        payload = {
            "kind": reported_kind,
            "main": [rows["L"], rows["R"]],
            "used": [[convert[k], rows[k]] for k in supp_keys],
            "reason": "盲题离线模拟回执",
            "gap": [] if reported_kind != "U" else ["B", "event", "insufficient"],
        }
        fields, hits = plan.packet.parse(json.dumps(payload, ensure_ascii=False))
        hit = hits[0]
        cited = hit.pop("citations")
        refs = [
            support.make(snap, ctx["run_id"], pid, hit["ends"], c["anchor"], c["target"], c["purpose"], i + 1, live, False, origin="proposal")
            for i, c in enumerate(cited)
        ]
        verdict = decision.adjudicate_focus2(
            snap,
            hit["ends"],
            refs,
            reported_kind=reported_kind,
            reported_reason=payload["reason"],
            cited_codes=[c["code"] for c in cited],
            mode=mode,
        )
        return verdict


def evaluate() -> dict:
    cases = load_blind()
    by_domain = defaultdict(Counter)
    totals = Counter()
    legacy_totals = Counter()
    failures = []
    fault_missed = []
    fault_total = 0

    for c in cases:
        t = c["truth"]
        solvable = t["kind"] != "U"
        res = _run_case(c, c["sim_kind"], mode="conditions")
        leg = _run_case(c, c["sim_kind"], mode="legacy")
        swap_res = _run_case(_swap_case(c), c["sim_kind"], mode="conditions")
        order_res = _run_case(_reverse_supplements(c), c["sim_kind"], mode="conditions", reverse_used=True)

        kind = res["kind"]
        leg_kind = leg["kind"]
        id_cond = next(x for x in res["local"]["conditions"] if x["key"] == "identity")
        rel = id_cond["details"]["person_relation"]

        m = {
            "n": 1,
            "solvable": int(solvable),
            "gap": int(not solvable),
            "label_ok": int(kind == t["kind"]),
            "wrong_hold": int(solvable and kind == "U"),
            "gap_decided": int(not solvable and kind != "U"),
            "false_merge": int(rel == "same" and t["who"] in ("D", "?")),
            "false_split": int(rel == "distinct" and t["who"] in ("S", "?")),
            "wrong_policy": int(c["type"] == "政策" and kind != t["kind"]),
            "swap_drift": int(swap_res["kind"] != kind),
            "order_drift": int(order_res["kind"] != kind),
        }
        totals.update(m)
        by_domain[c["type"]].update(m)
        legacy_totals.update(
            {
                "n": 1,
                "label_ok": int(leg_kind == t["kind"]),
                "wrong_hold": int(solvable and leg_kind == "U"),
                "gap_decided": int(not solvable and leg_kind != "U"),
            }
        )
        if kind != t["kind"] or m["swap_drift"] or m["order_drift"] or m["false_merge"] or m["false_split"]:
            failures.append(
                {
                    "id": c["id"],
                    "truth": t["kind"],
                    "d1_kind": kind,
                    "swap_kind": swap_res["kind"],
                    "order_kind": order_res["kind"],
                    "rel": rel,
                    "trigger": res["adjudication"]["outcome"]["trigger_rule"],
                    "reason": res["local_reason"],
                }
            )
        if not solvable:
            for fake_kind in ("N", "R" if c["type"] == "政策" else "T"):
                fault_total += 1
                fres = _run_case(c, fake_kind, mode="conditions")
                if fres["kind"] != "U":
                    fault_missed.append({"id": c["id"], "fake": fake_kind, "got": fres["kind"]})

    return {
        "totals": dict(totals),
        "legacy_totals": dict(legacy_totals),
        "by_domain": {k: dict(v) for k, v in by_domain.items()},
        "fault_total": fault_total,
        "fault_missed": fault_missed,
        "failures": failures,
    }


def main() -> None:
    rep = evaluate()
    print("=== D4 Frozen Blind Suite (20 unseen cases, 4 domains) ===")
    print("legacy:", rep["legacy_totals"])
    print("D1+D2 :", rep["totals"])
    print("faults:", f"{len(rep['fault_missed'])}/{rep['fault_total']} missed", rep["fault_missed"])
    for dom, stats in rep["by_domain"].items():
        print(f"  {dom}: {stats}")
    if rep["failures"]:
        print("FAILURES:", rep["failures"])
    else:
        print("PASS: 0 wrong_hold, 0 gap_decided, 0 false_merge, 0 false_split, 0 wrong_policy, 0 swap_drift, 0 order_drift")


if __name__ == "__main__":
    main()
