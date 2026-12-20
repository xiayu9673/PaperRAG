"""Pure final-step adjudication with no ledger or I/O side effects.

Preserves legacy cited-1 and focus-2 adoption rules while giving opt-in facts-1
a four-way distinction: confirmed, rule-unparsed, missing premise, and
explicit counterevidence.
"""

from __future__ import annotations

from . import comparison, gaps, scope, support

VERSION = "decision-1"
LABELS = dict(scope.LABELS_PAIR, N="可并存或已排除")
OUTCOMES = {
    "confirmed": "本机独立核实一致",
    "unparsed": "规则未能判读",
    "missing": "缺少关键前提",
    "blocked": "必要条件未核实",
    "counterevidence": "检出明确反证",
    "retained": "保留助手意见",
}
NEXT_ACTIONS = {
    "peer_review": "存在明确反证，可先核对双方原话，必要时由研究者另行授权独立复核或直接人工裁决。",
    "gather_evidence": "关键前提缺件，请先补查或补选对应端材料，不要让另一模型凭同样缺件定论。",
    "human_verify": "本机规则未能独立判读（非反证），请结合助手引文人工核对，或按需另行授权独立复核。",
    "human_confirm": "本机核实一致，仍须研究者人工确认后再记录判断。",
}


def next_action_for(outcome):
    return {
        "counterevidence": "peer_review",
        "missing": "gather_evidence",
        "blocked": "gather_evidence",
        "unparsed": "human_verify",
        "confirmed": "human_confirm",
        "retained": "human_confirm",
    }[outcome]


def compact_checks(checks):
    """Strip clause keys and raw text so traces remain compact and non-leaky."""
    return [
        {
            "kind": c["kind"],
            "side": c["side"],
            "purpose": c["purpose"],
            "state": c["state"],
            "reason": c["reason"],
            "formula": c.get("formula", ""),
        }
        for c in checks
    ]


def evaluate_cited(snap, ends, refs, reported_kind, reported_reason, *, incomplete=False):
    """Pure final-step evaluation for legacy cited-1 receipts."""
    assessment = comparison.assess(snap, ends, refs)
    policy_pair = any(
        snap["sources"][snap["units"][e["id"]]["source"]]["edition"] == "policy" for e in ends
    )
    downgrade = not incomplete and (
        (reported_kind in ("T", "R", "C") and assessment["status"] in ("missing", "excluded"))
        or (
            reported_kind == "N"
            and assessment["status"] == "missing"
            and assessment["criteria"][2]["status"] == "missing"
            and policy_pair
        )
    )
    if incomplete:
        outcome = "blocked"
        final_kind = "U"
        override = "必要补证尚未完整引用，请核对缺少的依据。"
    elif downgrade:
        outcome = "counterevidence" if assessment["status"] == "excluded" else "missing"
        final_kind = "U"
        override = assessment["reason"]
    else:
        outcome = "retained"
        final_kind = reported_kind
        override = ""
    return {
        "version": VERSION,
        "protocol": "cited-1",
        "reported_kind": reported_kind,
        "reported_reason": reported_reason,
        "final_kind": final_kind,
        "outcome": outcome,
        "semantic_disagreement": bool(downgrade),
        "incomplete": bool(incomplete),
        "local_unverified": False,
        "local_reason": assessment["reason"],
        "override_reason": override,
        "counterevidence": (
            [c for c in assessment["criteria"] if c["status"] == "excluded"]
            if downgrade and assessment["status"] == "excluded"
            else []
        ),
        "missing": (
            [c for c in assessment["criteria"] if c["status"] == "missing"]
            if downgrade and assessment["status"] == "missing"
            else []
        ),
        "priority_side": "B" if downgrade or incomplete else "-",
        "next_action": next_action_for(outcome),
        "next_action_text": NEXT_ACTIONS[next_action_for(outcome)],
        "gap": None,
        "assessment": assessment,
    }


def evaluate_focused_legacy(
    snap, ends, refs, reported_kind, reported_reason, *, current_kind=None, blocked=(), gap=None
):
    """Pure final-step evaluation for legacy focus-2 receipts without fact_protocol."""
    assessment = comparison.assess(snap, ends, refs)
    effective = current_kind if current_kind is not None else ("U" if blocked else reported_kind)
    disagreement = False
    if effective != "U":
        disagreement = (
            effective in ("C", "T", "R") and assessment["status"] in ("excluded", "missing")
        ) or (
            effective == "N"
            and (
                bool(assessment["criteria"][2]["values"].get("risk"))
                or bool(assessment["criteria"][1]["values"].get("disjoint"))
                or assessment["status"] == "missing"
            )
        )
    if blocked:
        outcome = "blocked"
        final_kind = "U"
        override = "必要条件仍未满足，请核对所缺依据。"
    elif effective == "U":
        outcome = "missing"
        final_kind = "U"
        override = ""
    elif disagreement:
        if assessment["status"] == "missing":
            outcome = "missing"
        else:
            outcome = "counterevidence"
        final_kind = "U"
        override = assessment["reason"]
    else:
        outcome = "retained"
        final_kind = effective
        override = ""
    effective_gap = gap if gap is not None else (blocked[0] if blocked else None)
    return {
        "version": VERSION,
        "protocol": "focus-2",
        "reported_kind": reported_kind,
        "reported_reason": reported_reason,
        "final_kind": final_kind,
        "outcome": outcome,
        "semantic_disagreement": bool(disagreement),
        "incomplete": bool(blocked),
        "local_unverified": False,
        "local_reason": assessment["reason"],
        "override_reason": override,
        "counterevidence": (
            [
                c
                for c in assessment["criteria"]
                if c["status"] == "excluded" or c["values"].get("risk") or c["values"].get("disjoint")
            ]
            if disagreement and outcome == "counterevidence"
            else []
        ),
        "missing": (
            [c for c in assessment["criteria"] if c["status"] == "missing"]
            if disagreement and outcome == "missing"
            else []
        ),
        "priority_side": (effective_gap or {}).get("side", "B" if final_kind == "U" else "-"),
        "next_action": next_action_for(outcome),
        "next_action_text": NEXT_ACTIONS[next_action_for(outcome)],
        "gap": effective_gap,
        "assessment": assessment,
    }


def evaluate_focused_facts(
    reported_kind, reported_reason, *, trace, current_kind=None, blocked=(), gap=None
):
    """Pure final-step evaluation for focus-2 with opt-in fact_protocol='facts-1'.

    Operates strictly on the local condition trace produced from authorized
    snippets. Distinguishes:
      - confirmed: local condition checks independently support reported_kind
      - unparsed: local rules could not parse the wording (NOT counterevidence)
      - missing / blocked: a required premise is genuinely absent (holds as U)
      - counterevidence: positive local evidence contradicts reported_kind (holds as U)
    """
    checks = compact_checks(trace.get("checks", []))
    local_kind = trace["local"]
    local_reason = trace["reason"]
    effective = current_kind if current_kind is not None else ("U" if blocked else reported_kind)

    def make(
        final_kind,
        outcome,
        *,
        disagreement=False,
        incomplete=False,
        unverified=False,
        reason=local_reason,
        override="",
        counter=(),
        missing=(),
        effective_gap=gap,
        priority="-",
    ):
        action = next_action_for(outcome)
        return {
            "version": VERSION,
            "protocol": "focus-2/facts-1",
            "reported_kind": reported_kind,
            "reported_reason": reported_reason,
            "final_kind": final_kind,
            "outcome": outcome,
            "semantic_disagreement": disagreement,
            "incomplete": incomplete,
            "local_unverified": unverified,
            "local_reason": reason,
            "override_reason": override,
            "counterevidence": list(counter),
            "missing": list(missing),
            "priority_side": priority,
            "next_action": action,
            "next_action_text": NEXT_ACTIONS[action],
            "gap": effective_gap,
            "checks": checks,
        }

    if blocked:
        first = gap or blocked[0]
        return make(
            "U",
            "blocked",
            incomplete=True,
            override="必要条件仍未满足，请核对所缺依据。",
            effective_gap=first,
            priority=first.get("side", "B"),
        )
    if effective == "U" or reported_kind == "U":
        return make(
            "U",
            "missing",
            effective_gap=gap,
            priority=(gap or {}).get("side", "B"),
        )

    definite = [c for c in checks if c["kind"] in ("C", "T", "R", "N")]
    conflicts = [c for c in checks if c["state"] == "conflict"]
    missing = [
        c for c in checks if c["kind"] == "U" and c["state"] in ("missing", "unverified", "unavailable", "stale")
    ]
    unparsed = [c for c in checks if c["kind"] == "U" and c["state"] == "unparsed"]

    if reported_kind in ("V", "A"):
        contradicting = [c for c in definite if c["kind"] == "N"]
    else:
        contradicting = [c for c in definite if c["kind"] != reported_kind]

    counter = contradicting + conflicts
    if counter:
        lead = counter[0]
        tag = LABELS.get(lead["kind"], lead["kind"]) if lead["kind"] != "U" else "相反依据"
        return make(
            "U",
            "counterevidence",
            disagreement=True,
            reason=lead["reason"],
            override=f"本机检出明确反证（{tag}）：{lead['reason']}",
            counter=counter,
            missing=missing,
            effective_gap=None,
            priority=lead["side"],
        )

    if missing:
        lead = missing[0]
        side = lead["side"] if lead["side"] in gaps.SIDES else "B"
        purpose = lead["purpose"] if lead["purpose"] in support.PURPOSES else "event"
        derived_gap = {"side": side, "purpose": purpose, "cause": "insufficient", "request": False}
        return make(
            "U",
            "missing",
            disagreement=False,
            incomplete=True,
            reason=lead["reason"],
            override=f"缺少关键前提（{gaps.SIDES[side]} · {support.PURPOSES[purpose]}）：{lead['reason']}",
            missing=missing,
            effective_gap=derived_gap,
            priority=side,
        )

    if definite and reported_kind in ("C", "T", "R", "N"):
        return make(
            reported_kind,
            "confirmed",
            reason=definite[0]["reason"],
            effective_gap=None,
            priority="-",
        )

    lead_unparsed = unparsed[0]["reason"] if unparsed else local_reason or "规则未能判读，本机未独立核实。"
    return make(
        reported_kind,
        "unparsed",
        disagreement=False,
        incomplete=False,
        unverified=True,
        reason=lead_unparsed,
        override="",
        effective_gap=None,
        priority="-",
    )
