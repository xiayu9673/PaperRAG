"""Append-only requirements for an exact pair. Inferred cues are never binding."""

from __future__ import annotations

import re
from collections import defaultdict

from paper_rag.evidence_store import check, fingerprint, string

from . import scope, support

CAUSES = {
    "not_found": "已查范围未找到",
    "unselected": "尚未选入",
    "permission": "未授权",
    "limit": "超过引用额度",
    "page": "原件缺页",
    "insufficient": "已读但不足",
    "unverified": "位置或版本失效",
    "incomplete": "复核未完成",
}
ACTIONS = {"gap", "satisfy", "retract"}
FINAL = {"same", "distinct", "compatible", "conflict"}
CHANGED = "所缺条件已变化，请刷新这对原话后再核对。"
REQUIRED = "还有明确要求的条件未核实。请先补齐、撤回要求或记录待查。"
SIDES = {"L": "左侧", "R": "右侧", "B": "两侧"}


def index(events):
    records = defaultdict(list)
    for e in events:
        if e["type"] in ACTIONS:
            records[e["pair_id"]].append(e)
    return records


def verify_version(body, history):
    rev = body.get("gap_revision", 0)
    check(type(rev) is int and rev == len(history), CHANGED)


def collect(history):
    current = {}
    for event in history:
        key = event["gap_id"]
        if event["type"] == "gap":
            current[key] = dict(event)
        elif event["type"] == "retract":
            current[key].update(withdrawn=True, withdrawn_at=event["at"])
        else:
            current[key].update(
                support_id=event.get("support_id"),
                primary=event["primary"],
                resolved_at=event["at"],
                resolution=event["resolution"],
            )
    return list(current.values())


def unresolved(gap, valid):
    return not (gap.get("withdrawn") or gap.get("primary") or gap.get("support_id") in valid)


def state_for(history, valid):
    required = [g for g in collect(history) if g["required"] and not g.get("withdrawn")]
    return [g for g in required if unresolved(g, valid)], {
        g["support_id"] for g in required if g.get("support_id") in valid
    }


def update(ledger, action, b, pid, ends, snap, events, links, project):
    history = index(events)[pid]
    verify_version(b, history)
    current = [g for g in collect(history) if not g.get("withdrawn")]
    rid = b["run_id"]
    if action == "gap":
        side = b.get("side")
        purpose = b.get("purpose")
        cause = b.get("cause")
        required = b.get("required", False)
        check(
            side in ("L", "R") and purpose in support.PURPOSES and cause in CAUSES and type(required) is bool,
            "请选择缺证一侧、条件和原因。",
        )
        note = string(b.get("note", ""), 360)
        check(
            not any(
                g["side"] == side
                and g["purpose"] == purpose
                and g["cause"] == cause
                and g["note"] == note
                and g["required"] == required
                for g in current
            ),
            "已记录相同条件，请核对现有要求。",
        )
        anchor = ends[side == "R"]
        gid = fingerprint([rid, pid, anchor, purpose, len(history) + 1])
        ledger.event(
            rid,
            action,
            pair_id=pid,
            gap_id=gid,
            side=side,
            target=anchor["id"],
            purpose=purpose,
            cause=cause,
            note=note,
            required=required,
            serial=len(history) + 1,
        )
        return
    gap = next((g for g in current if g["gap_id"] == b.get("gap_id")), None)
    check(gap, CHANGED)
    if action == "retract":
        ledger.event(rid, action, pair_id=pid, gap_id=gap["gap_id"])
        return
    primary = b.get("primary") is True
    ref = b.get("support_id")
    check((primary and not ref) or (not primary and ref), "请明确采用主句或一条有效的补证。")
    note = string(b.get("resolution", ""), 360, required=primary)
    if ref:
        (item,) = support.select(links, [ref])
        check(item["target"] == gap["target"], "补证属于另一端，请核对所缺条件。")
        live, bad = scope.refresh(ledger.core, project, snap, {item["binding"]["source"]})
        check(not bad, scope.STALE)
        source, _, _ = support.prove(snap, rid, pid, ends, item, live)
        source.assert_current()
    ledger.event(
        rid,
        action,
        pair_id=pid,
        gap_id=gap["gap_id"],
        support_id=ref or None,
        primary=primary,
        resolution=note,
    )


def hints(snap, ends, assessment):
    """Conservative, source-scoped prompts for inspection, with no inferred claims about unseen text."""
    out = []
    for i, e in enumerate(ends):
        unit = snap["units"][e["id"]]
        src = snap["sources"][unit["source"]]
        t = e["exact"]
        side = "LR"[i]

        def add(kind, reason, cause="insufficient", side=side):
            out.append({"side": side, "purpose": kind, "cause": cause, "reason": reason, "required": False})

        if not src["group"]:
            if re.search("缺页|残缺|未附|该页缺失|附表缺失", t):
                add("scope", "所引文字明确提到材料不全，请补查原页。", "page")
            if re.search("附表|附件|另列|另见|名单见", t):
                add("scope", "核对所引名单和适用对象。")
            if re.search("附则|另有规定|除外|例外|豁免", t):
                add("exception", "请核对例外是否适用于本次办理。")
            if re.search("有效|生效|实施|施行|规定|办法|通告", t) and not re.search(
                r"\d{4}年.{0,5}(生效|执行|施行)", t
            ):
                add("date", "事件日期不能代替条款生效日期。")
        if re.search("同名|退休|任职|调岗|调动|曾任|接替|离岗", t):
            add("identity", "请核对任职、身份和先后任，避免同名混人。")
        if re.search("第一次|首次|启动|启用|开门|开通|开了|拨到|到账|内测", t):
            add("stage", "请确认这里说的是哪个环节。")
        if re.search("每户|每人|每班|实收|一共|合计|元|匹布|捆|箱|提牛奶", t):
            add("measure", "核对单户与合计、计划与实际数量。")
        if re.search("抽屉|寄存|资料柜|扣留|托管", t):
            add("custody", "核对谁控制物品、是否原件以及何时归还。")
    if not out and assessment and assessment["status"] == "missing":
        out.append(
            {
                "side": "B",
                "purpose": "event",
                "cause": "insufficient",
                "reason": assessment["reason"],
                "required": False,
            }
        )
    return out


def materialize(item, history, valid, snap, export=False):
    valid = {r["id"] for r in valid}
    items = collect(history)
    item["gap_revision"] = len(history)
    for g in items:
        g["status"] = (
            "withdrawn"
            if g.get("withdrawn")
            else (
                "stale"
                if item["stale"] or (g.get("support_id") and g["support_id"] not in valid)
                else "open"
                if unresolved(g, valid)
                else "resolved"
            )
        )
    item["gaps"] = items
    item["gap_blocked"] = any(g["required"] and g["status"] in ("open", "stale") for g in items)
    required_revision = binding(history)
    for ev in item["opinions"] + item["decisions"] + item["saved"]:
        definite = ev.get("choice") in FINAL or ev.get("protocol") and ev.get("kind") != "U"
        if item["stale"] or (
            definite and (ev.get("requirements", 0) != required_revision or item["gap_blocked"])
        ):
            ev["invalid"] = True
    if export:
        # No private reasons, withdrawn entries, dangling identifiers or original reviewer input.
        item["gaps"] = [
            {k: g[k] for k in ("side", "target", "purpose", "cause", "status", "required")}
            for g in items
            if g["status"] != "withdrawn"
        ]


def binding(history):
    ids = {e["gap_id"] for e in history if e.get("required")}
    return sum(e["gap_id"] in ids for e in history)
