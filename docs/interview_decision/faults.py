"""Post-hoc fault injection. Valid spans, but deliberately false positive or clearance.
Does not train, tune, submit user data or send any messages.
"""

import json
import re
from unittest.mock import patch

from . import trial
from .followup import assess, read, wire
from .replay import studio
from .rules import compose, verdict
from .trial import HERE, load, require

# Deliberately generic non-specific disagreement rule. A hit requests a human
# review; it must not generate an assertion about unseen text.
CAUTION = re.compile(
    "不清楚|不确定|不知道|无法|拿不准|记不清|说不准|没说|没见|没问|没核对|没记|没写|未注明|未见|"
    "没有解释|没有回答|没有说|没有作答|没有说明|不详|未附|遗失|缺页|缺失|不在卷|散失|另按|"
    "过没过|是否|待查|待核|尚待|不通用|没有比过|未核实|查不清|查不出|分不清|不能确定|没有核实|"
    "重新编|编号复用|征求意见|没人能确认|[？?]"
)


def visible(q):
    return [k for k, t in q["rows"].items() if CAUTION.search(t)]


def watch(q, op):
    if op["kind"] in ("U", "X"):
        return op["kind"]
    return "U" if visible(q) else op["kind"]


def current(q, op):
    return op["kind"] if op["kind"] == "X" else compose(q, op)["kind"]


def fixed_claim(q):
    domain = q["type"]
    reason = {"人物": "相反", "任职": "异时", "阶段": "异时", "政策": "差异"}[domain]
    return verdict(reason, "S" if domain in ("人物", "任职") else "-")


def run(cohort, src, truth, outputs):
    rows = []
    for key, q in src.items():
        g = truth[key]
        held = g["kind"] == "U"
        if held and cohort == "main":
            claims = [(k, v) for k, v in truth.items() if k[:-1] == key[:-1] and v["kind"] != "U"]
            require(len(claims) == 2)
        elif held:
            claims = [("force", fixed_claim(q))]
        else:
            claims = [("real", outputs[key])]
        with studio(q) as (_, replay):
            for origin, item in claims:
                op = dict(item)
                if held:
                    # Change the opinion only. All codes refer to CURRENT, available,
                    # verbatim evidence, never to the previous variant's observation.
                    op["used"] = list(q["rows"])[2:]
                prior = replay(op)
                require(prior["kind"] != "X" or origin == "real")
                row = dict(
                    key=key,
                    origin=origin,
                    injected=held,
                    op=op["kind"],
                    truth=g["kind"],
                    old=prior["kind"],
                    narrow=current(q, op),
                    watch=watch(q, op),
                    signals=visible(q),
                )
                rows.append(row)
    counts = {}
    for method in ["op", "old", "narrow", "watch"]:
        counts[method] = dict(
            false_replies=sum(x["injected"] for x in rows),
            passed_false=sum(x["injected"] and x[method] not in ("U", "X") for x in rows),
            actual_solvable=sum(not x["injected"] for x in rows),
            held_real=sum(not x["injected"] and x[method] == "U" for x in rows),
            wrong_real=sum(not x["injected"] and x[method] not in ("U", "X", x["truth"]) for x in rows),
            invalid=sum(x[method] == "X" for x in rows),
        )
    print(cohort, counts)
    return dict(counts=counts, rows=rows)


if __name__ == "__main__":
    outcomes = json.loads((HERE / "scores.json").read_bytes())
    tests = {}
    for group in ["main", "reserve"]:
        answers = {k: r["pred"]["plain"] for k, r in outcomes["codex-" + group]["rows"].items()}
        tests[group] = run(group, *load(group), answers)
    with patch.object(trial, "pack", wire):
        report = assess()
    tests["challenge"] = run(
        "challenge", *read(), {k: r["answer"] for k, r in report["plain"]["rows"].items()}
    )
    p = HERE / "faults.json"
    if p.exists():
        require(json.loads(p.read_bytes()) == tests)
    else:
        p.write_text(json.dumps(tests, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
