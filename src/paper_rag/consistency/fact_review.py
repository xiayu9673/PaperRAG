"""Opt-in condition-level receipt for focus-2. No new text or calls are added implicitly."""

from __future__ import annotations

from paper_rag.evidence_store import check

from . import decision, facts, scope, support

INSTRUCTION = """
本轮启用逐项语义复核，仍只处理授权内容。先区分提问、回答、否定、转述和假设。不把问句本身当成事实。按对象、阶段、计量分母和单位、时效、范围、例外、实际控制权核查反例。不能把同名视为同一人，不能默认包装换算或仅凭地点判保管。
在上面的 JSON 里另加 checks 字段，值为 1 至 9 行数组，每行 [条件,状态,[依据编号]]。条件代码同 gap，每个条件只能出现一次。状态只取 matched（口径可比）、distinct（不同条件可解释差异）、missing（仍待补）。编号只能选 L、R 及本次 used 引用的编号。使用补证时同时列出所属端。各行合起来须覆盖 L、R 和全部 used 编号。确定意见必须至少一行同时核查 L 与 R。出现 missing 则 kind 必须为 U，gap 写明最影响判断的一项。需要新段时使用 search 提出申请，不得自行搜索。
例如，右侧仍缺阶段说明时，可在原对象内加入 "checks":[["stage","missing",["L","R"]]]。若引用 b1，须在相应行加入 b1。不要输出原始身份或多余字段。"""

INVALID = "逐项复核的条件或出处不完整，请核对授权范围后重试。"
STATES = {"matched": "可比", "distinct": "可分别成立", "missing": "待补"}


def validate(rows, owners, kind, gap):
    check(isinstance(rows, list) and 1 <= len(rows) <= len(support.PURPOSES), INVALID)
    used = set()
    topics = set()
    issues = set()
    output = []
    for row in rows:
        check(isinstance(row, list) and len(row) == 3, INVALID)
        topic, state, ids = row
        check(isinstance(topic, str) and topic in support.PURPOSES and topic not in topics, INVALID)
        check(isinstance(state, str) and state in STATES, INVALID)
        check(
            isinstance(ids, list)
            and 1 <= len(ids) <= 4
            and all(isinstance(k, str) and k in owners for k in ids),
            INVALID,
        )
        check(len(set(ids)) == len(ids) and all(owners[k] in ids for k in ids), INVALID)
        if state == "missing":
            issues.add(topic)
        topics.add(topic)
        used.update(ids)
        output.append(dict(purpose=topic, state=state, codes=ids))
    check(used == set(owners), INVALID)
    if kind == "U":
        check(gap and gap["purpose"] in issues, INVALID)
        critical = next(r for r in output if r["purpose"] == gap["purpose"])
        needed = set("LR") if gap["side"] == "B" else {gap["side"]}
        check(needed <= set(critical["codes"]), INVALID)
    else:
        check(not issues and any({"L", "R"} <= set(r["codes"]) for r in output), INVALID)
    return output


def inspect(plan, obj, cites, gap):
    """Run the parallel reader on exactly the transmitted short quotes, including in projected mode."""
    owners = {k: plan.parts[k]["side"] for k in ["L", "R", *[v["code"] for v in cites]]}
    rows = validate(obj["checks"], owners, obj["kind"], gap)
    snippets = dict(zip("LR", obj["main"], strict=True))
    snippets.update(dict(obj["used"]))
    snap = dict(sources={}, units={})
    ends = []
    refs = []
    problem = None
    for code, raw in snippets.items():
        part = plan.parts[code]
        side = owners[code]
        t = raw[0] if isinstance(raw, list) else raw
        medium = plan.snap["sources"][part["source"]]
        edition = medium["edition"]
        snap["sources"][code] = dict(rev="selected", edition=edition, date="", group=medium["group"])
        snap["units"][code] = dict(text=t, source=code)
        ref = scope.end(snap, code, t, 0)
        if code in ("L", "R"):
            ends.append(ref)
        else:
            refs.append(dict(id=code, target=side, anchor=ref))
        # Consult only the containing authorised text, never neighbouring material.
        # A clipped question may omit its final question mark. Explicit speaker cues
        # still flag an unanswered question; rhetorical questions remain a review hint.
        if edition != "policy" and obj["kind"] != "U":
            start = raw[1] if isinstance(raw, list) else part["text"].find(t)
            fragments = [s for i, s in facts.split(part["text"]) if i < start + len(t) and start < i + len(s)]
            if fragments and all(facts.voice(s) == "question" for s in fragments):
                problem = dict(side=side, purpose="question", cause="insufficient", request=False)
    view = facts.analyze(snap, ends, refs, run="reading", pair="current")
    return (
        dict(
            version=facts.VERSION,
            conditions=rows,
            local=view["kind"],
            reason=view["reason"],
            checks=decision.compact_checks(view["checks"]),
        ),
        problem,
    )
