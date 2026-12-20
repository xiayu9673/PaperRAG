"""Evidence-backed synthesis proposals. Never approve a model's own conclusions."""

from __future__ import annotations

import json
from collections import Counter, defaultdict

from paper_rag.evidence_store import check, encode, fingerprint, string
from paper_rag.qualitative.analysis_scope import Read
from paper_rag.qualitative.codes import STALE, now
from paper_rag.qualitative.research import Research

GOALS = {
    "concept": "概念归纳",
    "compare": "跨案例解释",
    "counter": "反例发现",
    "verify": "命题核验",
}
BAD = "请按已授权的分析类型逐项提供判断、适用边界与证据，或明确说明材料不足。"
INVALID = "依据不属于本轮已交回的材料，或原句无法唯一定位。请核对片段、案例和连续原话。"


def selection(body):
    goals = body.get("goals", [])
    check(
        isinstance(goals, list)
        and all(isinstance(k, str) and k in GOALS for k in goals)
        and len(goals) == len(set(goals)),
        BAD,
    )
    needs_claim = bool(set(goals) & {"counter", "verify"})
    claim = string(
        body.get("claim", ""), 1200 if "verify" in goals else 1000, required=needs_claim
    )
    check(not claim or needs_claim, BAD)
    return {"goals": goals, "claim": claim} if goals else {}


def check_cases(options, units):
    if "compare" in options.get("goals", []):
        groups = {u["group"] for u in units if u["cases"]}
        cases = {k for u in units for k, _ in u["cases"]}
        check(
            len(groups) >= 2 and len(cases) >= 2,
            "跨案例解释需要勾选至少两个案例，并为它们提供不同的已关联摘录。请核对分组与纳入范围。",
        )


def _part(raw, text, whole_scan=False):
    """Allow an explicit whole-unit citation, or an exact, unambiguous quotation."""
    if raw.get("whole") is True:
        check("quote" not in raw and "start" not in raw, INVALID)
        a, b = 0, len(text)
    else:
        quote = raw.get("quote")
        check(isinstance(quote, str) and quote.strip() and quote in text, INVALID)
        a = raw.get("start")
        if a is None:
            check(text.find(quote) == text.rfind(quote), INVALID)
            a = text.find(quote)
        check(type(a) is int and a >= 0 and text[a : a + len(quote)] == quote, INVALID)
        b = a + len(quote)
    check(
        text[a:b].strip() and (not whole_scan or (a == 0 and b == len(text))), INVALID
    )
    return {"start": a, "stop": b, "quote": text[a:b]}


def _validate(plan, allowed, row, units):
    kind = row["kind"]
    check(
        kind in plan.get("goals", [])
        and set(row) == {"kind", "title", "statement", "limit", "refs", "insufficient"},
        BAD,
    )
    for k, n in [("title", 140), ("statement", 4000), ("limit", 2000)]:
        string(row[k], n, required=True)
    refs = row["refs"]
    check(
        type(row["insufficient"]) is bool
        and isinstance(refs, list)
        and len(refs) <= 30
        and row["insufficient"] == (not refs),
        BAD,
    )
    seen = set()
    positions = set()
    for link in refs:
        check(set(link) == {"unit", "case", "quote", "start", "stop", "role"}, INVALID)
        unit = units.get(link["unit"])
        check(unit and unit["batch"] in allowed and link["unit"] not in seen, INVALID)
        seen.add(link["unit"])
        a, b = link["start"], link["stop"]
        check(
            type(a) is int
            and type(b) is int
            and 0 <= a < b <= unit["stop"] - unit["start"]
            and len(link["quote"]) == b - a
            and link["quote"].strip(),
            INVALID,
        )
        pos = (unit["source"], unit["index"], unit["start"] + a, unit["start"] + b)
        check(pos not in positions, "同一处引文出现多次，请去重后再提交。")
        positions.add(pos)
        check(
            link["role"] in ("支持", "限定", "反例", "待核")
            or (kind == "verify" and link["role"] in ("可能反例", "可并存")),
            INVALID,
        )
        case = link["case"]
        check(
            isinstance(case, str)
            and (not case or case in {v[0] for v in unit["cases"]}),
            INVALID,
        )
        if kind == "compare":
            check(case, "跨案例依据必须逐条标明本轮获准的案例代号。")
    if not refs:
        return
    if kind == "concept":
        check(
            len({units[k]["group"] for k in seen}) >= 2,
            "请用至少两条不同的原始材料归纳概念，单条线索可改为材料不足。",
        )
    if kind == "compare":
        check(
            len({x["case"] for x in refs}) >= 2
            and len({units[k]["group"] for k in seen}) >= 2,
            "请选择至少两个获准案例的不同摘录，不可将同一句重复算作两案。",
        )
    if kind == "verify" and "focus" in plan:
        check(
            any(units[x["unit"]]["group"] <= plan["focus"]["selected"] for x in refs),
            "请引用获准复核的主句。只有补证时请说明材料不足。",
        )
    if kind == "counter":
        check(
            any(x["role"] == "反例" for x in refs),
            "请标明哪一条原句反驳命题。未发现时请返回材料不足。",
        )


def submit(t, read, rows):
    """Called in the same transaction as finishing a task. A transfer does not
    authorize re-reading the previous participant's evidence or conclusions."""
    goals = t.plan.get("goals", [])
    if not goals:
        check(rows in (None, []), BAD)
        return 0
    check(isinstance(rows, list) and 0 < len(rows) <= 100, BAD)
    allowed = {b for b, r in t.receipts.items() if r["turn"] == t.turn}
    seen = set()
    kinds = set()
    for i, raw in enumerate(rows, 1):
        check(
            isinstance(raw, dict)
            and set(raw)
            <= {"kind", "title", "statement", "limit", "refs", "insufficient"}
            and raw.get("kind") in goals,
            BAD,
        )
        refs = raw.get("refs", [])
        check(isinstance(refs, list) and len(refs) <= 30, BAD)
        row = dict(raw, refs=[], insufficient=raw.get("insufficient", False))
        for link in refs:
            check(
                isinstance(link, dict)
                and {"unit", "role"}
                <= set(link)
                <= {"unit", "case", "quote", "start", "role", "whole"},
                INVALID,
            )
            k = link["unit"]
            check(
                isinstance(k, str)
                and k in read.units
                and read.units[k]["batch"] in allowed,
                INVALID,
            )
            doc = t.plan["documents"][read.units[k]["source"]]
            span = _part(link, read.piece(k)[0], doc["edition"] == "scan")
            row["refs"].append(
                dict(unit=k, case=link.get("case", ""), role=link["role"], **span)
            )
        check(
            set(row) == {"kind", "title", "statement", "limit", "refs", "insufficient"},
            BAD,
        )
        _validate(t.plan, allowed, row, read.units)
        digest = fingerprint(row)
        check(digest not in seen, "本次回交有重复的综合建议。")
        seen.add(digest)
        kinds.add(row["kind"])
        t.db.execute(
            "INSERT INTO qa_insights VALUES(?,?,?,?,?,?,?)",
            (t.sid, t.id, t.turn, i, encode(row), digest, now()),
        )
    check(kinds == set(goals), BAD)
    read.verify()
    return len(rows)


def list_items(t):
    decisions = defaultdict(list)
    for d in t.rec.rows(
        """SELECT ordinal,action,rev,stamp,details FROM qa_insight_decisions
               WHERE space_id=? AND task=? ORDER BY rev""",
        t.id,
    ):
        decisions[d["ordinal"]].append(dict(d, details=json.loads(d["details"])))
    return [
        dict(
            json.loads(row["candidate"]),
            ordinal=row["ordinal"],
            turn=row["turn"],
            history=decisions[row["ordinal"]],
        )
        for row in t.rec.rows(
            """SELECT * FROM qa_insights
              WHERE space_id=? AND task=? ORDER BY ordinal""",
            t.id,
        )
    ]


def inspect(api, t, item):
    read = Read(api, t.rec, t.plan)
    sources = []
    for link in item["refs"]:
        v = read.view(link["unit"], local=True)
        check(v["text"][link["start"] : link["stop"]] == link["quote"], INVALID)
        v.pop("context", None)
        if link["case"]:
            cid = t.plan["cases"][int(link["case"][1:]) - 1]
            v["case_name"] = t.rec.one(
                "SELECT name FROM qa_cases WHERE space_id=? AND id=?", cid
            )["name"]
        sources.append(v)
    read.verify()
    return read, sources


def review(api, t, body, view=False):
    ordinal = body.get("ordinal")
    check(type(ordinal) is int and ordinal > 0, BAD)
    item = next((x for x in list_items(t) if x["ordinal"] == ordinal), None)
    check(item, BAD)
    if view:
        return {"sources": inspect(api, t, item)[1]}
    history = item["history"]
    check(body.get("decision_rev") == len(history), STALE)
    status = body.get("decision")
    check(status in ("accept", "reject", "defer", "revoke", "checked"), BAD)
    last = history[-1] if history else {}
    check((last.get("action") == "accept") == (status == "revoke"), STALE)
    details = {}
    research = Research(t.rec)
    if status == "accept":
        check(not item["insufficient"] and body.get("confirmed") is True, BAD)
        title = string(body.get("title"), 150, required=True)
        text = string(body.get("body"), 40000, required=True)
        read, _ = inspect(api, t, item)
        item_ids = []
        cases = set()
        # Only the human can add a missing unit. Preserve the original advice
        # verbatim and keep additions identifiable in the decision journal.
        supplements = body.get("supplements", [])
        check(
            isinstance(supplements, list)
            and len(supplements) <= 2
            and all(isinstance(k, str) for k in supplements),
            INVALID,
        )
        used = {x["unit"] for x in item["refs"]}
        check(
            len(set(supplements)) == len(supplements) and not set(supplements) & used,
            INVALID,
        )
        added = []
        for unit in supplements:
            check(
                unit in read.units and read.units[unit]["batch"] in t.receipts, INVALID
            )
            added.append(
                dict(unit=unit, case="", **_part({"whole": True}, read.piece(unit)[0]))
            )
        if added:
            details["supplements"] = supplements
        for link in item["refs"] + added:
            data, nature = read.approval(link["unit"], link)
            saved = t.rec.save(data, {"nature": nature})
            current = t.rec.item(saved["id"])
            check(
                current["selector"] == data["selector"]
                and current["exact"] == data["exact"],
                INVALID,
            )
            item_ids.append(saved["id"])
            if link["case"]:
                cases.add(t.plan["cases"][int(link["case"][1:]) - 1])
            t.db.execute(
                "INSERT OR IGNORE INTO qa_task_links VALUES(?,?,?)",
                (t.sid, t.id, saved["id"]),
            )
        check(len(set(item_ids)) == len(item_ids), INVALID)
        created = research.save(
            "note",
            {
                "kind": "分析",
                "title": title,
                "body": text,
                "items": item_ids,
                "cases": sorted(cases),
            },
        )
        details.update(
            note=created["id"], rev=created["rev"], items=item_ids, title=title
        )
        read.verify()
        t.rec.touch()
    elif status == "revoke":
        check(body.get("confirmed") is True, BAD)
        data = last["details"]
        note = research.records("note", data["note"])[0]
        check(
            note["rev"] == data["rev"] and not note["archived"],
            "这篇备忘已被另行修改。当前内容保留，请在研究备忘中核对。",
        )
        research.archive(
            {
                "target": "note",
                "id": note["id"],
                "rev": note["rev"],
                "confirmed": True,
                "archived": True,
            }
        )
        t.rec.touch()
    elif status == "checked":
        check(item["insufficient"], BAD)
    t.db.execute(
        "INSERT INTO qa_insight_decisions VALUES(?,?,?,?,?,?,?)",
        (t.sid, t.id, ordinal, len(history) + 1, status, encode(details), now()),
    )
    t.bump()
    return details


def validate_archive(db, sid, task, plan, receipts):
    args = (sid, task)
    coverage = set()
    decisions = Counter()
    linked = set()
    units = {u["unit"]: u for u in plan["units"]}
    rows = db.execute(
        "SELECT * FROM qa_insights WHERE space_id=? AND task=? ORDER BY ordinal", args
    ).fetchall()
    for n, r in enumerate(rows, 1):
        candidate = json.loads(r["candidate"])
        check(r["ordinal"] == n and r["digest"] == fingerprint(candidate))
        allowed = {b for b, entry in receipts.items() if entry["turn"] == r["turn"]}
        _validate(plan, allowed, candidate, units)
        coverage.add(candidate["kind"])
    check(not rows or coverage == set(plan.get("goals", [])))
    for d in db.execute(
        "SELECT * FROM qa_insight_decisions WHERE space_id=? AND task=? ORDER BY rev",
        args,
    ):
        k = d["ordinal"]
        check(
            d["rev"] == decisions[k] + 1
            and d["action"] in ("accept", "reject", "defer", "revoke", "checked")
        )
        decisions[k] += 1
        if d["action"] == "accept":
            data = json.loads(d["details"])
            check(
                db.execute(
                    "SELECT 1 FROM qa_notes WHERE space_id=? AND id=?",
                    (sid, data["note"]),
                ).fetchone()
            )
            if "supplements" in data:
                extra = data["supplements"]
                original = json.loads(rows[k - 1]["candidate"])["refs"]
                check(
                    0 < len(extra) <= 2
                    and len(set(extra)) == len(extra)
                    and set(extra) <= units.keys()
                    and not set(extra) & {x["unit"] for x in original}
                    and len(data["items"]) == len(original) + len(extra)
                )
            linked.update(data["items"])
    return linked
