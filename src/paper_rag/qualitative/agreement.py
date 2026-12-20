"""Align independent coding returns by document version and coordinates."""

from __future__ import annotations

import json
from collections import Counter, defaultdict

from paper_rag.evidence_store import check, fingerprint, string
from paper_rag.qualitative.analysis_ledger import Ledger, results
from paper_rag.qualitative.analysis_scope import Read
from paper_rag.qualitative.codes import STALE, key, now, proof_key
from paper_rag.qualitative.curation import aliases, current_alias, identity

CHOICES = ("同义", "保留差异", "采用左侧", "采用右侧", "均不采用", "暂缓")
INCOMPLETE = (
    "来源或规则有变",
    "范围不重合",
    "回交未齐",
    "存疑或缺上下文",
    "人工未赋码",
    "人工待复核",
)


def _groups(task):
    buckets = defaultdict(list)
    for u in task.plan["units"]:
        buckets[u["group"]].append(u)
    groups = {}
    for pieces in buckets.values():
        u = pieces[0]
        doc = task.plan["documents"][u["source"]]
        anchor = fingerprint(
            [
                doc["kb"],
                doc["path"],
                doc["edition"],
                doc["version"],
                u["index"],
                u["start"],
                pieces[-1]["stop"],
            ]
        )
        check(anchor not in groups, "同一位置有多份记录，请先核对原句版本。")
        groups[anchor] = (doc, pieces)
    return groups


def _label(t, p, held):
    if "code" in p:
        c = t.plan["codes"][p["code"]]
        display = c["name"]
        raw = "project:" + c["id"] + ":" + str(c["rev"])
        return display, c["definition"], raw, raw, ""
    c = p["new"]
    fp = identity(c)
    label = "open:" + fp
    dest = held.get(fp)
    if current_alias(dest):
        return (
            c["name"],
            c["definition"],
            label,
            "project:" + dest["code_id"] + ":" + str(dest["code_rev"]),
            dest["target"],
        )
    return c["name"], c["definition"], label, label, ""


def _versions(api, t, held):
    out = {}
    per_unit = defaultdict(list)
    for cid, entry in results(t.receipts):
        per_unit[entry["unit"]].append((cid, entry))
    try:
        read = Read(api, t.rec, t.plan)
    except (ValueError, RuntimeError, OSError, KeyError, IndexError):
        read = None
    for anchor, (doc, parts) in _groups(t).items():
        complete = all(u["batch"] in t.receipts for u in parts)
        status = "完成" if complete else "回交未齐"
        texts = []
        if read:
            try:
                texts = [read.piece(u["unit"])[0] for u in parts]
            except (ValueError, RuntimeError, OSError, KeyError, IndexError):
                texts = []
        if not texts:
            status = "来源或规则有变"
        proposals = []
        notes = []
        for u in parts:
            for cid, e in per_unit[u["unit"]]:
                p = e["proposal"]
                if not p:
                    if (
                        e["outcome"] in ("uncertain", "needs_context")
                        and status == "完成"
                    ):
                        status = "存疑或缺上下文"
                    notes.append({"outcome": e["outcome"], "reason": e["reason"]})
                    continue
                name, rule, raw, mapped, target = _label(t, p, held)
                proposals.append(
                    {
                        "name": name,
                        "definition": rule,
                        "quote": p["quote"],
                        "reason": p["reason"],
                        "start": u["start"] + p["start"],
                        "stop": u["start"] + p["stop"],
                        "raw": raw,
                        "mapped": mapped,
                        "target": target,
                        "candidate": cid,
                        "alias": identity(p["new"]) if "new" in p else "",
                    }
                )
        out[anchor] = {
            "state": status,
            "codes": proposals,
            "notes": notes,
            "text": "".join(texts),
            "title": doc["path"].split("/")[-1],
            "edition": doc["edition"],
            "item": parts[0]["item"],
            "position": parts[0]["index"] + 1,
            "offset": parts[0]["start"],
            "location": read.view(parts[0]["unit"], local=True)["location"]
            if texts
            else "",
        }
    if read:
        read.verify()
    return out


def _manual(t, first):
    marks = defaultdict(list)
    for r in t.rec.rows("""SELECT s.kb,s.relative_path,i.edition,i.source_rev,i.selector_json,i.anchor_key,m.proof_key,i.id item_id,
           i.exact,m.checked_rule,m.code_id,c.rule_rev,c.rev,c.name,c.definition,m.memo,m.rev mark_rev
           FROM qa_marks m JOIN qa_codes c ON m.space_id=c.space_id AND m.code_id=c.id
           JOIN evidence_items i ON i.space_id=m.space_id AND i.id=m.item_id
           JOIN evidence_sources s ON s.space_id=i.space_id AND s.id=i.source_id
           WHERE m.space_id=? AND m.active=1 AND c.state IN ('active','draft') ORDER BY i.id,c.id"""):
        sel = json.loads(r.pop("selector_json"))
        path = r["relative_path"]
        if sel["suffix"]:
            path = path[:-4] + sel["suffix"]
        marks[(r["kb"], path, r["edition"], r["source_rev"], sel["unit"])].append(
            (r, sel)
        )
    out = {}
    for anchor, (doc, parts) in _groups(t).items():
        choices = marks[
            (doc["kb"], doc["path"], doc["edition"], doc["version"], parts[0]["index"])
        ]
        codes = []
        state = "完成"
        start, stop = parts[0]["start"], parts[-1]["stop"]
        for r, sel in choices:
            if not start <= sel["start"] < sel["stop"] <= stop:
                continue
            if r["checked_rule"] != r["rule_rev"] or r["proof_key"] != proof_key(
                {**r, "selector": sel}
            ):
                state = "人工待复核"
            raw = "project:" + r["code_id"] + ":" + str(r["rev"])
            codes.append(
                {
                    "name": r["name"],
                    "definition": r["definition"],
                    "quote": r["exact"],
                    "reason": r["memo"],
                    "start": sel["start"],
                    "stop": sel["stop"],
                    "raw": raw,
                    "mapped": raw,
                    "target": "",
                    "item": r["item_id"],
                    "rev": r["mark_rev"],
                }
            )
        out[anchor] = {
            "state": state if codes else "人工未赋码",
            "codes": codes,
            "notes": [],
            "text": first[anchor]["text"],
        }
    return out


def _type(left, right):
    if not left or not right:
        return "范围不重合"
    for state in INCOMPLETE:
        if state in (left["state"], right["state"]):
            return state
    a, b = left["codes"], right["codes"]
    if not a or not b:
        return "仅左侧编码" if a else "仅右侧编码" if b else "双方均未编码"

    def coded(rows, field):
        return {(x[field], x["start"], x["stop"]) for x in rows}

    if coded(a, "raw") == coded(b, "raw"):
        return "编码与范围一致"
    if coded(a, "mapped") == coded(b, "mapped"):
        return "按项目码归一"
    if {x["mapped"] for x in a} == {x["mapped"] for x in b}:
        return "引文范围不同"
    if {key(x["name"]) for x in a} == {key(x["name"]) for x in b}:
        return "同名定义或版本不同"
    if {(x["start"], x["stop"]) for x in a} == {(x["start"], x["stop"]) for x in b}:
        return "同处异码"
    return "用码与范围不同"


def _flip(choice, reverse):
    if not reverse:
        return choice
    return {"采用左侧": "采用右侧", "采用右侧": "采用左侧"}.get(choice, choice)


def handle(api, rec, action, body):
    t = Ledger(rec, body.get("left"))
    manual = body.get("right") == "manual"
    other = None if manual else Ledger(rec, body.get("right"))
    check(manual or other.id != t.id, "请选择两个不同的任务。")
    reverse = not manual and t.id > other.id
    pair = sorted([t.id, t.id if manual else other.id])
    held = aliases(rec)
    first = _versions(api, t, held)
    second = _manual(t, first) if manual else _versions(api, other, held)
    history = defaultdict(list)
    for r in rec.rows(
        """SELECT anchor,rev,basis,decision,reason,stamp FROM qa_reconciliations
           WHERE space_id=? AND first_task=? AND second_task=? ORDER BY rev""",
        *pair,
    ):
        history[r["anchor"]].append(dict(r, decision=_flip(r["decision"], reverse)))
    rows = []
    for anchor in dict.fromkeys([*first, *second]):
        left, right = first.get(anchor), second.get(anchor)
        source = left or right
        status = _type(left, right)
        basis = fingerprint([right, left] if reverse else [left, right])
        old = history[anchor]
        reviewed = bool(
            old and old[-1]["basis"] == basis and old[-1]["decision"] != "暂缓"
        )
        valid = status not in INCOMPLETE
        if action == "resolve":
            if anchor != body.get("anchor"):
                continue
            check(valid, "当前范围或依据还不能比较，请先检查来源和回交。")
            check(body.get("basis") == basis and body.get("rev") == len(old), STALE)
            decision = body.get("decision")
            check(decision in CHOICES)
            reason = string(body.get("reason", ""), 2000)
            rec.db.execute(
                "INSERT INTO qa_reconciliations VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    rec.sid,
                    *pair,
                    anchor,
                    len(old) + 1,
                    basis,
                    _flip(decision, reverse),
                    reason,
                    now(),
                ),
            )
            return {"saved": True}
        rows.append(
            {
                "anchor": anchor,
                "basis": basis,
                "title": source["title"],
                "edition": source["edition"],
                "position": source["position"],
                "offset": source["offset"],
                "location": source["location"],
                "item": source.get("item"),
                "text": source["text"],
                "status": status,
                "left": left,
                "right": right,
                "comparable": valid,
                "history": old,
                "reviewed": reviewed,
                "needs_review": bool(
                    old and not reviewed and old[-1]["basis"] != basis
                ),
            }
        )
    check(action == "compare", STALE)
    counts = Counter(r["status"] for r in rows)
    comparable = sum(r["comparable"] for r in rows)
    positive = comparable - counts["双方均未编码"]
    exact = counts["编码与范围一致"]
    merged = exact + counts["按项目码归一"]
    both = [
        r
        for r in rows
        if r["comparable"] and r["left"]["codes"] and r["right"]["codes"]
    ]
    same_names = sum(
        {key(x["name"]) for x in r["left"]["codes"]}
        == {key(x["name"]) for x in r["right"]["codes"]}
        for r in both
    )
    return {
        "rows": rows,
        "both": len(both),
        "same_names": same_names,
        "counts": dict(counts),
        "union": len(rows),
        "common": len(first.keys() & second.keys()),
        "comparable": comparable,
        "positive": positive,
        "exact": exact,
        "mapped": merged,
        "reviewed": sum(r["reviewed"] for r in rows),
        "same_question": manual or t.plan["question"] == other.plan["question"],
        "same_rules": manual
        or (
            t.plan["stage"] == other.plan["stage"]
            and t.plan["codebook_revision"] == other.plan["codebook_revision"]
        ),
        "manual": manual,
    }
