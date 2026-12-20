"""Researcher-authored event accounts, timelines and competing explanations."""

from __future__ import annotations

import calendar
import json
import re
from collections import defaultdict
from datetime import date

from paper_rag.evidence_store import Records, check, encode, string
from paper_rag.qualitative.codes import STALE, key, now, proof_key, uid
from paper_rag.qualitative.research import ids

DECISIONS = ("未判断", "暂予保留", "证据不足", "暂不采纳")
ROLES = ("支持", "反例", "限定", "待核")
MISSING = "所选案例、事件或原句已变动，请刷新后重新选择。"
BAD_DATE = (
    "时间请填实际的年、年月或年月日，例如 2019、2019-05、2019-05-12。时间不明可留空。"
)


def bounds(value):
    """Endpoints are used only to order and compare ranges; never displayed as exact dates."""
    if not value:
        return None
    check(re.fullmatch(r"[0-9]{4}(?:-[0-9]{2}(?:-[0-9]{2})?)?", value), BAD_DATE)
    y, *parts = map(int, value.split("-"))
    try:
        start = date(y, parts[0] if parts else 1, parts[1] if len(parts) == 2 else 1)
        month = parts[0] if parts else 12
        stop = date(
            y, month, parts[1] if len(parts) == 2 else calendar.monthrange(y, month)[1]
        )
    except ValueError:
        check(False, BAD_DATE)
    return start.toordinal(), stop.toordinal()


def interval(row):
    a, b = bounds(row["start"]), bounds(row["end"])
    check(not b or a, "请先填开始时间。只有一种说法时，填在「时间原话」即可。")
    if a:
        check(a[0] <= (b or a)[1], "结束时间早于开始时间。请核对时间，原有记录未改动。")
        return a[0], (b or a)[1]


def dates(data):
    out = {
        k: string(data.get(k, ""), limit)
        for k, limit in (("when", 400), ("start", 10), ("end", 10))
    }
    interval(out)
    return out


def chronology(record):
    rows = [record, *record["claims"]]
    spans = [pair for row in rows if (pair := interval(row))]
    conflict = record["disputed"] or bool(
        spans and max(x[0] for x in spans) > min(x[1] for x in spans)
    )
    labels = list(
        dict.fromkeys(
            row["start"] + (" 至 " + row["end"] if row["end"] else "")
            for row in rows
            if row["start"]
        )
    )
    return {
        "label": " / ".join(labels) or "时间未定",
        "conflict": conflict,
        "first": min((x[0] for x in spans), default=None),
        "last": max((x[1] for x in spans), default=None),
    }


def sequence(value):
    check(isinstance(value, list) and all(isinstance(r, dict) for r in value))
    return value


def normalize(kind, body):
    check(isinstance(body, dict) and kind in ("event", "contest"))
    title = string(body.get("title", ""), 180, required=True)
    r = {
        "title": title,
        "cases": ids(body.get("cases", [])),
        "judgment": string(body.get("judgment", ""), 8000),
    }
    if kind == "event":
        claims = sequence(body.get("claims", []))
        check(claims, "请至少关联一条原句，让事件可以回查。")
        ids([x.get("id") for x in claims])
        check(type(body.get("disputed", False)) is bool)
        r.update(
            **dates(body),
            actors=string(body.get("actors", ""), 500),
            place=string(body.get("place", ""), 500),
            disputed=body.get("disputed", False),
            after=ids(body.get("after", [])),
            claims=[
                dict(id=x["id"], **dates(x), remark=string(x.get("remark", ""), 2000))
                for x in claims
            ],
        )
    else:
        alternatives = sequence(body.get("alternatives", []))
        check(len(alternatives) >= 2, "请至少写出两种可比较的解释。")
        names = set()
        r["alternatives"] = []
        for alt in alternatives:
            name = string(alt.get("title", ""), 180, required=True)
            check(key(name) not in names, "解释名称重复，请用不同名称区分两种解释。")
            names.add(key(name))
            decision = alt.get("decision", DECISIONS[0])
            check(decision in DECISIONS)
            refs = sequence(alt.get("evidence", []))
            ids([x.get("id") for x in refs])
            check(
                all(x.get("role") in ROLES for x in refs),
                "请逐条选择材料对该解释的作用。",
            )
            r["alternatives"].append(
                {
                    "title": name,
                    "decision": decision,
                    "mechanism": string(alt.get("mechanism", ""), 5000),
                    "prediction": string(alt.get("prediction", ""), 4000),
                    "gap": string(alt.get("gap", ""), 4000),
                    "events": ids(alt.get("events", [])),
                    "evidence": [
                        {
                            "id": x["id"],
                            "role": x["role"],
                            "reason": string(x.get("reason", ""), 2000),
                        }
                        for x in refs
                    ],
                }
            )
    return r


def excerpts(r):
    if "claims" in r:
        return {x["id"] for x in r["claims"]}
    return {x["id"] for a in r["alternatives"] for x in a["evidence"]}


def events(r):
    if "claims" in r:
        return set(r["after"])
    return {k for a in r["alternatives"] for k in a["events"]}


def check_dag(records):
    """Explicit precedence only. Intersecting date ranges don't imply a causal order."""
    edges = {k: events(r) for k, r in records.items() if r["kind"] == "event"}
    dependents = defaultdict(list)
    for k, deps in edges.items():
        check(deps <= edges.keys(), MISSING)
        for other in deps:
            dependents[other].append(k)
    queue = [k for k, v in edges.items() if not v]
    while queue:
        k = queue.pop()
        for dep in dependents[k]:
            edges[dep].remove(k)
            if not edges[dep]:
                queue.append(dep)
    check(not any(edges.values()), "先后关系形成循环，请核对前置事件。没有改动原记录。")


def unpack(row):
    data = json.loads(row["record"])
    return dict(
        **data,
        id=row["id"],
        rev=row["rev"],
        kind=row["kind"],
        stamp=row["stamp"],
        archived=bool(row["archived"]),
    )


def current(rec):
    rows = rec.rows("""SELECT p.* FROM qa_process p WHERE p.space_id=? AND p.rev=(
      SELECT max(r.rev) FROM qa_process r WHERE r.space_id=p.space_id AND r.id=p.id)
      ORDER BY p.stamp DESC,p.id""")
    return {row["id"]: unpack(row) for row in rows}


def item_proofs(rec, selected):
    return {
        x["id"]: proof_key({**x, "selector": json.loads(x["selector_json"])})
        for x in rec.rows(
            """SELECT id,source_rev,anchor_key,selector_json FROM evidence_items
            WHERE space_id=? AND id IN (SELECT value FROM json_each(?))""",
            encode(sorted(selected)),
        )
    }


def catalog(rec):
    from paper_rag.qualitative import arguments, diagrams

    records = current(rec)
    cases = {
        x["id"]: x
        for x in rec.rows("SELECT id,archived FROM qa_cases WHERE space_id=?")
    }
    proofs = item_proofs(rec, {k for r in records.values() for k in excerpts(r)})
    for r in records.values():
        if r["kind"] == "event":
            r["time"] = chronology(r)
        r["missing"] = [k for k in excerpts(r) if k not in proofs]
        r["changed"] = [
            k for k in excerpts(r) if k in proofs and proofs[k] != r["proofs"][k]
        ]
        r["stale_events"] = [
            k
            for k in events(r)
            if records[k]["rev"] != r["versions"][k] or records[k]["archived"]
        ]
        r["inactive_cases"] = [k for k in r["cases"] if cases[k]["archived"]]
    return {
        "serial": rec.serial,
        "records": list(records.values()),
        "arguments": arguments.catalog(rec),
        "diagrams": diagrams.catalog(rec),
        "snapshots": rec.rows(
            "SELECT id,title,stamp FROM qa_snapshots WHERE space_id=? ORDER BY stamp DESC,id"
        ),
    }


def write(rec, body, archive=False):
    records = current(rec)
    old = None
    if body.get("id"):
        identifier = string(body["id"], 32)
        old = records.get(identifier)
        check(old and old["rev"] == body.get("rev"), STALE)
    else:
        identifier = uid()
    rev = old["rev"] + 1 if old else 1
    if archive:
        check(
            old
            and body.get("confirmed") is True
            and type(body.get("archived")) is bool
            and body["archived"] != old["archived"],
            STALE,
        )
        kind = old["kind"]
        archived = body["archived"]
        data = normalize(kind, old)
        data.update(proofs=old["proofs"], versions=old["versions"])
    else:
        kind = body.get("kind")
        check(not old or (old["kind"] == kind and not old["archived"]), STALE)
        archived = False
        data = normalize(kind, body)
        case_ids = {
            x["id"]
            for x in rec.rows("SELECT id FROM qa_cases WHERE space_id=? AND archived=0")
        }
        check(set(data["cases"]) <= case_ids, MISSING)
        refs = excerpts(data)
        proofs = item_proofs(rec, refs)
        check(refs == proofs.keys(), MISSING)
        links = events(data)
        check(
            all(
                k in records
                and records[k]["kind"] == "event"
                and not records[k]["archived"]
                for k in links
            ),
            MISSING,
        )
        versions = {k: records[k]["rev"] for k in links}
        if old and (
            any(old["proofs"].get(k, v) != v for k, v in proofs.items())
            or any(old["versions"].get(k, v) != v for k, v in versions.items())
        ):
            check(
                body.get("reviewed") is True,
                "关联事件或页码依据已更新。请查看新依据并勾选已核对。",
            )
        data.update(proofs=proofs, versions=versions)
        check_dag({**records, identifier: dict(data, kind=kind)})
    rec.db.execute(
        "INSERT INTO qa_process VALUES(?,?,?,?,?,?,?)",
        (rec.sid, identifier, rev, kind, int(archived), encode(data), now()),
    )
    if not archive:
        rec.db.execute(
            "DELETE FROM qa_process_items WHERE space_id=? AND record_id=?",
            (rec.sid, identifier),
        )
        rec.db.executemany(
            "INSERT INTO qa_process_items VALUES(?,?,?,?)",
            [(rec.sid, identifier, rev, k) for k in data["proofs"]],
        )
    else:
        rec.db.execute(
            "UPDATE qa_process_items SET rev=? WHERE space_id=? AND record_id=?",
            (rev, rec.sid, identifier),
        )
    return {"id": identifier, "rev": rev}


def handle(api, action, body):
    store = api.store
    db = store._conn
    with store._lock, db:
        if action in ("process-save", "process-archive", "snapshot-delete"):
            db.execute("BEGIN IMMEDIATE")
        rec = Records(db, api.engine.config, body)
        if action == "process":
            return catalog(rec)
        if action == "process-history":
            identifier = string(body.get("id"), 32, required=True)
            rows = rec.rows(
                "SELECT * FROM qa_process WHERE space_id=? AND id=? ORDER BY rev DESC",
                identifier,
            )
            check(rows, MISSING)
            return {"versions": [unpack(row) for row in rows]}
        if action == "snapshot":
            row = rec.one(
                "SELECT title,stamp,settings,report FROM qa_snapshots WHERE space_id=? AND id=?",
                string(body.get("id"), 32, required=True),
            )
            return {
                **row,
                "settings": json.loads(row["settings"]),
                "report": json.loads(row["report"]),
            }
        check(body.get("serial") == rec.serial, STALE)
        if action == "snapshot-delete":
            check(body.get("confirmed") is True)
            check(
                db.execute(
                    "DELETE FROM qa_snapshots WHERE space_id=? AND id=?",
                    (rec.sid, string(body.get("id"), 32, required=True)),
                ).rowcount,
                MISSING,
            )
            result = {"deleted": True}
        else:
            result = write(rec, body, archive=action == "process-archive")
        rec.touch()
        return result
