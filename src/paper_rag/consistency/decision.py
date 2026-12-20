"""Pure final-step adjudication, explainable decision traces, and export redaction.

Never writes to SQLite, modifies source files, or promotes assistant suggestions to researcher decisions.
"""

from __future__ import annotations

from copy import deepcopy

from paper_rag.evidence_store import check

from . import comparison, gaps, review, scope, support

VERSION = 1
MODES = ("legacy", "conditions")
DEFAULT_FOCUS2_MODE = "conditions"
DEFAULT_CITED1_MODE = "legacy"

VALID_KINDS = frozenset((*scope.LABELS_PAIR, "N"))
VALID_DISPOSITIONS = frozenset(
    (
        "kept",
        "kept_unverified_local",
        "held_missing",
        "held_conflict",
        "held_excluded",
        "held_hard_block",
        "held_legacy",
    )
)
VALID_PROTOCOLS = frozenset(("focus-2", "focus-3", review.PROTOCOL))
VALID_CONDITION_STATUSES = frozenset(
    ("supported", "excluded", "contradicted", "missing", "unrecognized", "na")
)
PRIVATE_EXPORT_KEYS = frozenset(
    ("project", "attempt", "reading_id", "stamps", "proposals", "consulted")
)


def unrecorded_marker() -> dict:
    """Explicit marker for historical protocol opinions recorded before D0."""
    return {"status": "unrecorded", "label": "未记录"}


def _source_revs(snap: dict, ends: list[dict], refs: list[dict]) -> dict[str, str]:
    revs: dict[str, str] = {}
    for e in ends:
        sid = snap["units"][e["id"]]["source"]
        revs[sid] = snap["sources"][sid].get("rev", "")
    for r in refs:
        sid = r.get("binding", {}).get("source")
        if not sid and r.get("anchor", {}).get("id") in snap.get("units", {}):
            sid = snap["units"][r["anchor"]["id"]]["source"]
        if sid and sid in snap.get("sources", {}):
            revs[sid] = snap["sources"][sid].get("rev", "")
    return dict(sorted(revs.items()))


def _normalize_conditions(local: dict) -> list[dict]:
    """Build a uniform per-condition list from either comparison-3 conditions or legacy criteria."""
    if local.get("conditions"):
        return [deepcopy(c) for c in local["conditions"]]
    key_map = {"主体": "identity", "事件": "stage", "政策": "policy"}
    out = []
    for c in local.get("criteria", []):
        key = key_map.get(c["name"], c["name"])
        status = c["status"]
        gap = None
        if status == "missing":
            purpose = {"identity": "identity", "stage": "stage", "policy": "scope"}.get(key, "event")
            gap = {
                "involved_sides": "B",
                "exposed_side": "B",
                "priority_side": "B",
                "purpose": purpose,
                "cause": "insufficient",
                "detail": c["reason"],
            }
        out.append(
            {
                "key": key,
                "name": c["name"],
                "status": status,
                "code": status,
                "reason": c["reason"],
                "evidence": [],
                "counter_evidence": [],
                "gap": gap,
                "details": {},
            }
        )
    return out


def _summarize_local(local: dict) -> dict:
    conditions = _normalize_conditions(local)
    support_locations = []
    counter_evidence = []
    missing = []
    unrecognized = []
    for cond in conditions:
        for ev in cond.get("evidence", []):
            if ev.get("direction") in ("support", "exclude"):
                support_locations.append(dict(ev, condition=cond["key"]))
            elif ev.get("direction") == "counter":
                counter_evidence.append(dict(ev, condition=cond["key"]))
        for ev in cond.get("counter_evidence", []):
            counter_evidence.append(dict(ev, condition=cond["key"]))
        if cond["status"] == "missing":
            missing.append(
                {
                    "condition": cond["key"],
                    "name": cond["name"],
                    "code": cond.get("code", "missing"),
                    "reason": cond["reason"],
                    "gap": cond.get("gap"),
                }
            )
        elif cond["status"] == "unrecognized":
            unrecognized.append(
                {
                    "condition": cond["key"],
                    "name": cond["name"],
                    "reason": cond["reason"],
                }
            )
    return {
        "status": local["status"],
        "reason": local["reason"],
        "conditions": conditions,
        "support_locations": support_locations,
        "counter_evidence": counter_evidence,
        "missing": missing,
        "unrecognized": unrecognized,
    }


def _priority_gap_from_local(local_summary: dict) -> dict | None:
    for item in local_summary["missing"]:
        if item.get("gap"):
            return deepcopy(item["gap"])
    return None


def _priority_gap_from_blocks(blocks: list[dict], reported_gap: dict | None) -> dict | None:
    if blocks:
        first = blocks[0]
        side = first.get("side", "B")
        return {
            "involved_sides": "B" if side == "B" else side,
            "exposed_side": side,
            "priority_side": side,
            "purpose": first.get("purpose", "event"),
            "cause": first.get("cause", "insufficient"),
            "detail": "必要条件未满足或被硬检查拦截。",
        }
    if reported_gap:
        side = reported_gap.get("side", "B")
        return {
            "involved_sides": "B" if side == "B" else side,
            "exposed_side": side,
            "priority_side": side,
            "purpose": reported_gap.get("purpose", "event"),
            "cause": reported_gap.get("cause", "insufficient"),
            "detail": "",
        }
    return None


def _build_binding(snap: dict, ends: list[dict], refs: list[dict], binding: dict | None) -> dict:
    raw = dict(binding or {})
    return {
        "project": raw.get("project", ""),
        "run_id": raw.get("run_id", ""),
        "pair_id": raw.get("pair_id", ""),
        "attempt": raw.get("attempt", ""),
        "reading_id": raw.get("reading_id"),
        "sources": _source_revs(snap, ends, refs),
        "stamps": sorted(raw.get("stamps", [])),
        "basis_revision": raw.get("basis_revision", 0),
        "gap_revision": raw.get("gap_revision", 0),
        "requirements": raw.get("requirements", 0),
    }


def _legacy_focus2_decision(kind: str, local: dict) -> tuple[bool, str, str]:
    """Exact pre-D1 focus-2 disagreement rule, with explicit trigger explanation."""
    if kind == "U":
        return False, "assistant_uncertain", ""
    if kind in ("C", "T", "R"):
        if local["status"] == "excluded":
            return True, "legacy_excluded_override", f"旧末步规则：本机判定可排除（{local['reason']}），将{kind}退回待核。"
        if local["status"] == "missing":
            return True, "legacy_missing_override", f"旧末步规则：本机判定缺证（{local['reason']}），将{kind}退回待核。"
        return False, "legacy_kept", ""
    if kind == "N":
        if local["criteria"][2]["values"].get("risk"):
            return True, "legacy_policy_risk_override", f"旧末步规则：条款风险信号为真（{local['criteria'][2]['reason']}），将N退回待核。"
        if local["criteria"][1]["values"].get("disjoint"):
            return True, "legacy_disjoint_override", f"旧末步规则：日期区间不重叠信号为真（{local['criteria'][1]['reason']}），将N退回待核。"
        if local["status"] == "missing":
            return True, "legacy_missing_override", f"旧末步规则：本机状态为缺证（{local['reason']}），将N退回待核。"
        return False, "legacy_kept", ""
    return False, "legacy_kept", ""


def _condition_focus2_decision(
    kind: str,
    local: dict,
    local_summary: dict,
) -> tuple[str, str, bool, bool, str, str, dict | None]:
    """Per-condition adjudication for focus-2 after all hard checks have passed.

    Returns (final_kind, disposition, local_verified, semantic_disagreement, trigger_rule, override_reason, priority_gap).
    """
    if kind == "U":
        return "U", "kept", True, False, "assistant_uncertain", "", _priority_gap_from_local(local_summary)

    conditions = {c["key"]: c for c in local_summary["conditions"]}
    identity_c = conditions.get("identity")
    appointment_c = conditions.get("appointment")
    stage_c = conditions.get("stage")
    policy_c = conditions.get("policy")

    # 1. Any explicit contradiction between valid evidence always surfaces as conflict -> hold U.
    contradicted = [c for c in local_summary["conditions"] if c["status"] == "contradicted"]
    if contradicted:
        c0 = contradicted[0]
        return (
            "U",
            "held_conflict",
            True,
            True,
            f"condition_conflict:{c0['key']}",
            f"同一条件存在互相冲突的有效证据（{c0['name']}：{c0['reason']}）。",
            c0.get("gap"),
        )

    # 2. V / A spelling or organization hints remain non-contradictory cues unless identity explicitly excludes.
    if kind in ("V", "A"):
        if identity_c and identity_c["status"] == "excluded":
            return (
                "U",
                "held_excluded",
                True,
                True,
                "identity_excluded_conflict",
                f"本机依据表明两端并非同一对象（{identity_c['reason']}），暂缓将不同写法或称谓归并。",
                None,
            )
        verified = local["status"] != "na"
        return (
            kind,
            "kept" if verified else "kept_unverified_local",
            verified,
            False,
            "cue_verified" if verified else "local_unrecognized_kept",
            "",
            None,
        )

    # 3. Assistant returned N (coexistent or policy inapplicable/exempt/compliant).
    if kind == "N":
        if local["status"] == "excluded":
            return (
                "N",
                "kept",
                True,
                False,
                "condition_excluded_confirmed",
                "",
                None,
            )
        if local["status"] == "missing":
            pgap = _priority_gap_from_local(local_summary)
            first = local_summary["missing"][0] if local_summary["missing"] else None
            key = first["condition"] if first else "local"
            return (
                "U",
                "held_missing",
                True,
                True,
                f"condition_missing:{key}",
                f"关键前提尚缺可用依据（{local['reason']}），暂不能确认并存或不适用。",
                pgap,
            )
        # Positive local counter-evidence against N:
        if policy_c and policy_c["status"] == "supported" and local["criteria"][2]["values"].get("risk"):
            return (
                "U",
                "held_conflict",
                True,
                True,
                "policy_risk_conflict",
                f"条款适用条件已定位且存在执行差异依据（{policy_c['reason']}），与并存建议存在分歧。",
                None,
            )
        if (
            stage_c
            and stage_c["status"] == "supported"
            and stage_c.get("code") == "same_stage_disjoint"
            and (not identity_c or identity_c["status"] in ("supported", "na", "unrecognized"))
            and (not appointment_c or appointment_c["status"] in ("supported", "na", "unrecognized"))
        ):
            return (
                "U",
                "held_conflict",
                True,
                True,
                "same_event_disjoint_conflict",
                f"两端已确认指向同一动作或任次且时间不相交（{stage_c['reason']}），与并存建议存在分歧。",
                None,
            )
        if policy_c and policy_c["status"] == "supported" and not local["criteria"][2]["values"].get("risk"):
            return ("N", "kept", True, False, "policy_compliant_confirmed", "", None)
        ext_conflict = next(
            (
                c
                for c in local_summary["conditions"]
                if c["key"] in ("measure", "custody", "scope")
                and c["status"] == "supported"
                and c.get("details", {}).get("expected_kind") in ("C", "R", "T")
            ),
            None,
        )
        if ext_conflict:
            return (
                "U",
                "held_conflict",
                True,
                True,
                f"extended_conflict:{ext_conflict['key']}",
                f"本机逐项核对发现明确差异依据（{ext_conflict['name']}：{ext_conflict['reason']}），与并存建议存在分歧。",
                None,
            )
        # Local rules simply did not recognize a decisive condition, with no missing premise or counter-evidence.
        return (
            "N",
            "kept_unverified_local",
            False,
            False,
            "local_unrecognized_kept",
            "",
            None,
        )

    # 4. Assistant returned T, C, or R (time conflict, narrative conflict, or policy-vs-practice difference).
    if kind in ("T", "C", "R"):
        if local["status"] == "excluded":
            return (
                "U",
                "held_excluded",
                True,
                True,
                "condition_excluded_conflict",
                f"存在可独立排除比较的有效依据（{local['reason']}），与助手的{kind}建议冲突。",
                None,
            )
        if local["status"] == "missing":
            pgap = _priority_gap_from_local(local_summary)
            first = local_summary["missing"][0] if local_summary["missing"] else None
            key = first["condition"] if first else "local"
            return (
                "U",
                "held_missing",
                True,
                True,
                f"condition_missing:{key}",
                f"关键前提尚缺可用依据（{local['reason']}），暂缓给出{kind}提示。",
                pgap,
            )
        if kind == "R" and policy_c and policy_c["status"] == "supported" and not local["criteria"][2]["values"].get("risk"):
            if policy_c.get("code") in ("compliant", "bound_satisfied"):
                return (
                    "U",
                    "held_conflict",
                    True,
                    True,
                    "policy_compliant_conflict",
                    f"本机核对显示实际行为满足条款要求（{policy_c['reason']}），与执行差异建议存在分歧。",
                    None,
                )
        if local["status"] == "supported":
            return (kind, "kept", True, False, "condition_verified", "", None)
        # Local rules did not recognize a decisive condition, and no missing/excluded/contradicted signal exists.
        return (
            kind,
            "kept_unverified_local",
            False,
            False,
            "local_unrecognized_kept",
            "",
            None,
        )

    return kind, "kept", True, False, "assistant_kept", "", None


def _recheck_triggers(
    reported_kind: str,
    disposition: str,
    local_verified: bool,
    local: dict,
    focus3: dict | None,
    recheck_of: str | None,
) -> list[str]:
    """Identify high-risk disputes where an optional independent second reading is warranted.

    Never recommend a second model when required evidence is missing (missing material should
    return to local search/supplementation instead of asking another model to guess).
    """
    if recheck_of or reported_kind == "U" or disposition in ("held_hard_block", "held_missing"):
        return []
    reasons: list[str] = []
    if disposition in ("held_conflict", "held_excluded"):
        reasons.append("local_counter_evidence")
    if focus3:
        conds = focus3.get("conditions") or []
        if not conds:
            reasons.append("missing_condition_evidence")
        elif reported_kind == "N" and not any(c.get("relation") in ("exclude", "support") for c in conds):
            reasons.append("missing_condition_evidence")
        if focus3.get("conflict"):
            reasons.append("assistant_reported_conflict")
        pol_cond = next((c for c in local.get("conditions", []) if c["key"] == "policy"), None)
        app = focus3.get("applicability")
        if pol_cond and app and pol_cond["status"] != "na":
            if app.get("exception") == "met" and pol_cond.get("code") != "exempt":
                reasons.append("applicability_conflict")
            if app.get("exception") == "none" and pol_cond.get("code") == "exempt":
                reasons.append("applicability_conflict")
    if not local_verified:
        all_text = " ".join(
            ev.get("exact", "")
            for c in local.get("conditions", [])
            for ev in c.get("evidence", [])
        )
        if any(tok in all_text for tok in ("并非", "不是", "口误", "？", "?", "听说", "好像")):
            reasons.append("negation_or_repair_risk")
    return list(dict.fromkeys(reasons))


def _reconcile_recheck(
    prior: dict,
    reported_kind: str,
    focus3: dict | None,
) -> tuple[bool, str]:
    """Compare an independent second reading against the first reading without voting."""
    prior_kind = prior.get("reported_kind", prior.get("kind"))
    if reported_kind != prior_kind:
        return False, f"独立复核结论（{reported_kind}）与首次意见（{prior_kind}）不一致，转交人工裁决。"
    prior_f3 = prior.get("focus3") or {}
    if focus3 and prior_f3:
        if focus3.get("person") and prior_f3.get("person") and focus3["person"] != prior_f3["person"]:
            return False, "两次独立复核对人物关系的判断不一致，转交人工裁决。"
        if (
            focus3.get("reason_code")
            and prior_f3.get("reason_code")
            and focus3["reason_code"] != prior_f3["reason_code"]
        ):
            return False, "两次独立复核依据的排除或分歧理由不同，转交人工裁决。"
    return True, ""


def adjudicate_focus2(
    snap: dict,
    ends: list[dict],
    refs: list[dict],
    *,
    reported_kind: str,
    reported_reason: str = "",
    current_kind: str | None = None,
    current_reason: str | None = None,
    gap: dict | None = None,
    blocks: list[dict] | tuple[dict, ...] = (),
    incomplete: bool = False,
    cited_codes: list[str] | tuple[str, ...] = (),
    binding: dict | None = None,
    mode: str | None = None,
    local: dict | None = None,
    protocol: str = "focus-2",
    focus3: dict | None = None,
    recheck_of: str | None = None,
    recheck_prior: dict | None = None,
) -> dict:
    """Pure final-step adjudication for focus-2 and focus-3 readings. Does not touch the database."""
    active_mode = mode or DEFAULT_FOCUS2_MODE
    check(active_mode in MODES and protocol in ("focus-2", "focus-3"))
    local_result = local if local is not None else comparison.assess(snap, ends, refs)
    local_summary = _summarize_local(local_result)
    effective_kind = current_kind if current_kind is not None else reported_kind
    effective_reason = current_reason if current_reason is not None else reported_reason
    block_list = list(blocks)

    if incomplete or block_list:
        final_kind = "U"
        disposition = "held_hard_block"
        local_verified = True
        semantic_disagreement = False
        first_purpose = block_list[0].get("purpose") if block_list else None
        trigger_rule = "custody_gap" if first_purpose == "custody" else "hard_block"
        override_reason = (
            effective_reason if reported_kind != "U" else ""
        )
        priority_gap = _priority_gap_from_blocks(block_list, gap)
        final_reason = effective_reason
    elif active_mode == "legacy":
        disagree, trigger_rule, override_reason = _legacy_focus2_decision(effective_kind, local_result)
        final_kind = "U" if disagree else effective_kind
        disposition = "held_legacy" if disagree else "kept"
        local_verified = True
        semantic_disagreement = bool(disagree)
        priority_gap = _priority_gap_from_local(local_summary) if disagree else _priority_gap_from_blocks([], gap)
        final_reason = effective_reason
    else:
        (
            final_kind,
            disposition,
            local_verified,
            semantic_disagreement,
            trigger_rule,
            override_reason,
            priority_gap,
        ) = _condition_focus2_decision(effective_kind, local_result, local_summary)
        final_reason = effective_reason
        # Additional focus-3 structured guards: reject unsourced clear or identity contradiction.
        if protocol == "focus-3" and focus3 and final_kind != "U":
            id_cond = next((c for c in local_summary["conditions"] if c["key"] == "identity"), None)
            if focus3.get("person") == "same" and id_cond and id_cond["status"] in ("excluded", "missing"):
                final_kind = "U"
                disposition = "held_conflict" if id_cond["status"] == "excluded" else "held_missing"
                semantic_disagreement = True
                trigger_rule = "focus3_person_mismatch"
                override_reason = f"助手将人物判为同一人，但本机身份核验为{id_cond['reason']}"
                priority_gap = id_cond.get("gap")
            elif focus3.get("conflict"):
                final_kind = "U"
                disposition = "held_conflict"
                semantic_disagreement = True
                trigger_rule = "focus3_conflict_evidence"
                override_reason = "助手同时引出了有效反证，并列展示交由人工裁决。"
        # Reconcile an independent bounded recheck against the first reading.
        if recheck_of and recheck_prior and final_kind != "U":
            agreed, peer_note = _reconcile_recheck(recheck_prior, reported_kind, focus3)
            if not agreed:
                final_kind = "U"
                disposition = "held_conflict"
                semantic_disagreement = True
                trigger_rule = "peer_recheck_disagreement"
                override_reason = peer_note

    recheck_reasons = _recheck_triggers(
        reported_kind, disposition, local_verified, local_result, focus3, recheck_of
    )
    peer_agreement = None
    if recheck_of and recheck_prior:
        agreed, _ = _reconcile_recheck(recheck_prior, reported_kind, focus3)
        peer_agreement = agreed and final_kind != "U"

    adjudication = {
        "version": VERSION,
        "protocol": protocol,
        "mode": active_mode,
        "binding": _build_binding(snap, ends, refs, binding),
        "reported": {
            "kind": reported_kind,
            "reason": reported_reason,
            "gap": deepcopy(gap),
            "cited": list(cited_codes),
        },
        "local": local_summary,
        "outcome": {
            "final_kind": final_kind,
            "disposition": disposition,
            "changed": final_kind != reported_kind,
            "local_verified": local_verified,
            "semantic_disagreement": semantic_disagreement,
            "trigger_rule": trigger_rule,
            "override_reason": override_reason,
            "final_reason": final_reason,
            "priority_gap": priority_gap,
            "recheck_recommended": bool(recheck_reasons),
            "recheck_reasons": recheck_reasons,
            "recheck_of": recheck_of,
            "peer_agreement": peer_agreement,
        },
    }
    return {
        "kind": final_kind,
        "reason": final_reason,
        "semantic_disagreement": semantic_disagreement,
        "local_reason": local_result["reason"],
        "local": local_result,
        "adjudication": adjudication,
    }


def _legacy_cited1_decision(snap: dict, ends: list[dict], kind: str, assessment: dict) -> tuple[bool, str, str]:
    """Exact pre-D1 cited-1 disagreement rule, preserving cited-1 protocol semantics."""
    if kind in ("T", "R", "C") and assessment["status"] in ("missing", "excluded"):
        rule = "cited1_excluded_override" if assessment["status"] == "excluded" else "cited1_missing_override"
        return True, rule, f"旧目录规则：本机判定{assessment['status']}（{assessment['reason']}），将{kind}退回待核。"
    if (
        kind == "N"
        and assessment["status"] == "missing"
        and assessment["criteria"][2]["status"] == "missing"
        and any(snap["sources"][snap["units"][e["id"]]["source"]]["edition"] == "policy" for e in ends)
    ):
        return (
            True,
            "cited1_policy_missing_override",
            f"旧目录规则：条款条件缺失（{assessment['reason']}），将N退回待核。",
        )
    return False, "cited1_kept", ""


def adjudicate_cited1(
    snap: dict,
    ends: list[dict],
    refs: list[dict],
    *,
    reported_kind: str,
    reported_reason: str = "",
    current_kind: str | None = None,
    current_reason: str | None = None,
    incomplete: bool = False,
    binding: dict | None = None,
    mode: str | None = None,
    local: dict | None = None,
) -> dict:
    """Pure final-step adjudication for cited-1 protocol. Preserves cited-1 adoption semantics."""
    active_mode = mode or DEFAULT_CITED1_MODE
    check(active_mode in MODES)
    assessment = local if local is not None else comparison.assess(snap, ends, refs)
    local_summary = _summarize_local(assessment)
    effective_kind = current_kind if current_kind is not None else reported_kind
    effective_reason = current_reason if current_reason is not None else reported_reason

    if incomplete:
        final_kind = "U"
        disposition = "held_hard_block"
        local_verified = True
        semantic_disagreement = False
        trigger_rule = "hard_block"
        override_reason = effective_reason if reported_kind != "U" else ""
        priority_gap = None
    else:
        disagree, trigger_rule, override_reason = _legacy_cited1_decision(snap, ends, effective_kind, assessment)
        final_kind = "U" if disagree else effective_kind
        disposition = "held_legacy" if disagree else "kept"
        local_verified = assessment["status"] != "na"
        semantic_disagreement = bool(disagree)
        priority_gap = _priority_gap_from_local(local_summary) if disagree else None

    adjudication = {
        "version": VERSION,
        "protocol": review.PROTOCOL,
        "mode": active_mode,
        "binding": _build_binding(snap, ends, refs, binding),
        "reported": {
            "kind": reported_kind,
            "reason": reported_reason,
            "gap": None,
            "cited": [r["id"] for r in refs],
        },
        "local": local_summary,
        "outcome": {
            "final_kind": final_kind,
            "disposition": disposition,
            "changed": final_kind != reported_kind,
            "local_verified": local_verified,
            "semantic_disagreement": semantic_disagreement,
            "trigger_rule": trigger_rule,
            "override_reason": override_reason,
            "final_reason": effective_reason,
            "priority_gap": priority_gap,
        },
    }
    return {
        "kind": final_kind,
        "reason": effective_reason,
        "semantic_disagreement": semantic_disagreement,
        "local_reason": assessment["reason"] if semantic_disagreement else None,
        "assessment": assessment,
        "adjudication": adjudication,
    }


def apply_required_gaps(hit: dict, requirements: list[dict], depends: list[str], judgments: list[dict] = ()) -> bool:
    """Apply researcher-bound required gaps on top of a hit without mutating the database."""
    if not requirements:
        return False
    hit["requirements"] = gaps.binding(requirements)
    unresolved, _ = gaps.state_for(requirements, set(depends))
    if not unresolved:
        return False
    hit.setdefault("reported_kind", hit["kind"])
    hit.update(kind="U", incomplete=True, reason=gaps.REQUIRED)
    adj = hit.get("adjudication")
    if isinstance(adj, dict) and adj.get("version") == VERSION:
        first = unresolved[0]
        side = first.get("side", "B")
        adj["binding"]["requirements"] = hit["requirements"]
        adj["outcome"].update(
            final_kind="U",
            disposition="held_hard_block",
            changed=adj["reported"]["kind"] != "U",
            semantic_disagreement=False,
            trigger_rule="required_gap",
            override_reason=gaps.REQUIRED,
            final_reason=gaps.REQUIRED,
            priority_gap={
                "involved_sides": side,
                "exposed_side": side,
                "priority_side": side,
                "purpose": first.get("purpose", "event"),
                "cause": first.get("cause", "insufficient"),
                "detail": gaps.REQUIRED,
            },
        )
    for judgment in judgments:
        if set(judgment["ids"]) == {e["id"] for e in hit["ends"]}:
            judgment["kind"] = "U"
    return True


def diff_adjudications(old_result: dict, new_result: dict) -> dict:
    """Compare two adjudication outputs produced on identical frozen inputs."""
    old_adj = old_result["adjudication"]
    new_adj = new_result["adjudication"]
    old_out = old_adj["outcome"]
    new_out = new_adj["outcome"]
    return {
        "protocol": new_adj["protocol"],
        "reported_kind": new_adj["reported"]["kind"],
        "old_mode": old_adj["mode"],
        "new_mode": new_adj["mode"],
        "old_kind": old_out["final_kind"],
        "new_kind": new_out["final_kind"],
        "kind_changed": old_out["final_kind"] != new_out["final_kind"],
        "old_trigger": old_out["trigger_rule"],
        "new_trigger": new_out["trigger_rule"],
        "old_disposition": old_out["disposition"],
        "new_disposition": new_out["disposition"],
        "old_override_reason": old_out["override_reason"],
        "new_override_reason": new_out["override_reason"],
        "new_local_verified": new_out["local_verified"],
        "new_conditions": [
            {"key": c["key"], "status": c["status"], "code": c.get("code"), "reason": c["reason"]}
            for c in new_adj["local"]["conditions"]
        ],
    }


def redact_adjudication(
    adj: dict | None,
    *,
    allowed_depends: set[str] | frozenset[str] = frozenset(),
    allowed_sources: set[str] | frozenset[str] | None = None,
    restrict_detail: bool = False,
) -> dict | None:
    """Strip project-only scope, unadopted proposals, stamps, notes, and unauthorized spans for offline export."""
    if not isinstance(adj, dict):
        return adj
    if adj.get("status") == "unrecorded":
        return unrecorded_marker()
    if adj.get("version") != VERSION:
        return None
    allowed = set(allowed_depends)
    outcome = adj["outcome"]
    reported = adj["reported"]
    raw_sources = dict(adj.get("binding", {}).get("sources", {}))
    if allowed_sources is not None:
        raw_sources = {k: v for k, v in raw_sources.items() if k in allowed_sources}

    def safe_evidence(items):
        if restrict_detail:
            return []
        cleaned = []
        for ev in items or []:
            ref_id = ev.get("ref_id")
            if ev.get("source_role") == "support" and ref_id not in allowed:
                continue
            cleaned.append(
                {
                    "side": ev.get("side"),
                    "source_role": ev.get("source_role"),
                    "ref_id": ref_id,
                    "id": ev.get("id"),
                    "start": ev.get("start"),
                    "stop": ev.get("stop"),
                    "direction": ev.get("direction"),
                    "fact": ev.get("fact", ""),
                }
            )
        return cleaned

    def safe_gap(g):
        if not isinstance(g, dict):
            return None
        return {
            "involved_sides": g.get("involved_sides", "B"),
            "exposed_side": g.get("exposed_side", "B"),
            "priority_side": g.get("priority_side", "B"),
            "purpose": g.get("purpose", "event"),
            "cause": g.get("cause", "insufficient"),
        }

    conditions = []
    for cond in adj.get("local", {}).get("conditions", []):
        conditions.append(
            {
                "key": cond["key"],
                "name": cond["name"],
                "status": cond["status"],
                "code": cond.get("code", cond["status"]),
                "reason": "" if restrict_detail else cond.get("reason", ""),
                "evidence": safe_evidence(cond.get("evidence")),
                "counter_evidence": safe_evidence(cond.get("counter_evidence")),
                "gap": safe_gap(cond.get("gap")),
            }
        )

    return {
        "version": VERSION,
        "protocol": adj["protocol"],
        "mode": adj["mode"],
        "binding": {
            "sources": raw_sources,
            "basis_revision": adj.get("binding", {}).get("basis_revision", 0),
            "gap_revision": adj.get("binding", {}).get("gap_revision", 0),
            "requirements": adj.get("binding", {}).get("requirements", 0),
        },
        "reported": {
            "kind": reported["kind"],
        },
        "local": {
            "status": adj["local"]["status"],
            "conditions": conditions,
        },
        "outcome": {
            "final_kind": outcome["final_kind"],
            "disposition": outcome["disposition"],
            "changed": bool(outcome["changed"]),
            "local_verified": bool(outcome["local_verified"]),
            "semantic_disagreement": bool(outcome["semantic_disagreement"]),
            "trigger_rule": outcome["trigger_rule"],
            "override_reason": "" if restrict_detail else outcome.get("override_reason", ""),
            "priority_gap": safe_gap(outcome.get("priority_gap")),
        },
    }


def validate_exported_adjudication(adj: dict, row: dict, allowed_depends: set[str], snap: dict) -> None:
    """Verify exported adjudication structure and ensure no private or dangling references leaked."""
    check(isinstance(adj, dict), support.INVALID)
    if adj == unrecorded_marker():
        return
    check(adj.get("version") == VERSION, support.INVALID)
    check(
        set(adj) == {"version", "protocol", "mode", "binding", "reported", "local", "outcome"},
        support.INVALID,
    )
    check(adj["protocol"] in VALID_PROTOCOLS and adj["mode"] in MODES, support.INVALID)
    binding = adj["binding"]
    check(
        isinstance(binding, dict)
        and set(binding) == {"sources", "basis_revision", "gap_revision", "requirements"}
        and not (PRIVATE_EXPORT_KEYS & set(binding)),
        support.INVALID,
    )
    check(
        isinstance(binding["sources"], dict)
        and all(
            sid in snap["sources"] and snap["sources"][sid].get("rev", "") == rev
            for sid, rev in binding["sources"].items()
        ),
        support.INVALID,
    )
    check(
        type(binding["basis_revision"]) is int
        and type(binding["gap_revision"]) is int
        and type(binding["requirements"]) is int,
        support.INVALID,
    )
    reported = adj["reported"]
    check(isinstance(reported, dict) and set(reported) == {"kind"} and reported["kind"] in VALID_KINDS, support.INVALID)
    if row.get("reported_kind"):
        check(reported["kind"] == row["reported_kind"], support.INVALID)
    outcome = adj["outcome"]
    check(
        isinstance(outcome, dict)
        and set(outcome)
        == {
            "final_kind",
            "disposition",
            "changed",
            "local_verified",
            "semantic_disagreement",
            "trigger_rule",
            "override_reason",
            "priority_gap",
        },
        support.INVALID,
    )
    check(
        outcome["final_kind"] == row["kind"]
        and outcome["final_kind"] in VALID_KINDS
        and outcome["disposition"] in VALID_DISPOSITIONS
        and type(outcome["changed"]) is bool
        and outcome["changed"] == (outcome["final_kind"] != reported["kind"])
        and type(outcome["local_verified"]) is bool
        and type(outcome["semantic_disagreement"]) is bool
        and isinstance(outcome["trigger_rule"], str)
        and bool(outcome["trigger_rule"])
        and isinstance(outcome["override_reason"], str),
        support.INVALID,
    )
    local = adj["local"]
    check(isinstance(local, dict) and set(local) == {"status", "conditions"}, support.INVALID)
    check(isinstance(local["conditions"], list), support.INVALID)
    for cond in local["conditions"]:
        check(
            isinstance(cond, dict)
            and set(cond) == {"key", "name", "status", "code", "reason", "evidence", "counter_evidence", "gap"}
            and cond["status"] in VALID_CONDITION_STATUSES,
            support.INVALID,
        )
        for ev in cond["evidence"] + cond["counter_evidence"]:
            check(isinstance(ev, dict) and ev.get("side") in ("L", "R"), support.INVALID)
            if ev.get("source_role") == "support":
                check(ev.get("ref_id") in allowed_depends, support.INVALID)
            if ev.get("id") is not None:
                check(ev["id"] in snap["units"], support.INVALID)
        for g in (cond["gap"], outcome["priority_gap"]):
            if g is not None:
                check(
                    isinstance(g, dict)
                    and set(g) == {"involved_sides", "exposed_side", "priority_side", "purpose", "cause"}
                    and g["involved_sides"] in ("L", "R", "B")
                    and g["exposed_side"] in ("L", "R", "B")
                    and g["priority_side"] in ("L", "R", "B")
                    and g["purpose"] in support.PURPOSES
                    and g["cause"] in gaps.CAUSES,
                    support.INVALID,
                )
