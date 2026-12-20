"""Project-only codebook maintenance, previewed and applied atomically."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict

from paper_rag.evidence_store import Records, check, encode, fingerprint, string
from paper_rag.qualitative.analysis_ledger import Ledger, results
from paper_rag.qualitative.codes import OPEN, STALE, Book, key, now, uid
from paper_rag.qualitative.nearby import rank, signals
from paper_rag.qualitative.research import ids

OPS = {
    "merge": "合并",
    "arrange": "整理",
    "archive": "停用",
    "distinct": "保留区别",
    "map": "归并候选名称",
    "unlink": "解除对应",
}
BLOCKED = "记录后来已修改，不能直接撤销。请查看当前码本和历史。"


def identity(concept):
    return fingerprint(
        [key(concept["name"].strip()), key(concept["definition"].strip())]
    )


def aliases(rec):
    return {
        r["alias"]: r
        for r in rec.rows("""SELECT a.*,c.name target,c.rev current_rev,c.state
       FROM qa_aliases a JOIN qa_codes c ON a.space_id=c.space_id AND a.code_id=c.id
       WHERE a.space_id=? ORDER BY a.name,a.alias""")
    }


def current_alias(row):
    return row and row["code_rev"] == row["current_rev"] and row["state"] in OPEN


def full_names(book):
    names = {}
    for c, _ in book.ordered():
        names[c["id"]] = (names[c["parent_id"]] + " / " if c["parent_id"] else "") + c[
            "name"
        ]
    return names


def accepted(rec):
    book = Book(rec)
    entries = book.book()["codes"]
    marks = defaultdict(set)
    for m in rec.rows(
        "SELECT item_id,code_id FROM qa_marks WHERE space_id=? AND active=1"
    ):
        marks[m["code_id"]].add(m["item_id"])
    for c in entries:
        c["_anchors"] = marks[c["id"]]
    return entries


def tasks(rec):
    rows = rec.rows("""SELECT id,stamp,rev,json_extract(plan,'$.question') question,
         json_extract(plan,'$.stage') stage,json_extract(plan,'$.mode') mode,finished,
         (SELECT recipient FROM qa_grants g WHERE g.space_id=t.space_id AND g.task=t.id
          ORDER BY g.turn DESC LIMIT 1) recipient,
         (SELECT count(*) FROM qa_receipts r WHERE r.space_id=t.space_id AND r.task=t.id) received
         FROM qa_tasks t WHERE space_id=? ORDER BY stamp DESC,id""")
    return rows


def suggestions(rec, selected):
    """Group only identical names AND definitions. No task result is rewritten."""
    grouped = {}
    for task_id in ids(selected):
        t = Ledger(rec, task_id)
        units = {u["unit"]: u for u in t.plan["units"]}
        for cid, entry in results(t.receipts):
            p = entry["proposal"]
            if not p or "new" not in p:
                continue
            k = identity(p["new"])
            u = units[entry["unit"]]
            row = grouped.setdefault(
                k, dict(id=k, **p["new"], count=0, examples=[], _anchors=set())
            )
            row["count"] += 1
            doc = t.plan["documents"][u["source"]]
            row["_anchors"].add(
                (
                    doc["kb"],
                    doc["path"],
                    doc["edition"],
                    doc["version"],
                    u["index"],
                    u["start"] + p["start"],
                    u["start"] + p["stop"],
                )
            )
            if len(row["examples"]) < 3:
                row["examples"].append(
                    {
                        "task": t.id,
                        "unit": entry["unit"],
                        "quote": p["quote"],
                        "candidate": cid,
                    }
                )
    return grouped


def journal(rec):
    return [
        dict(json.loads(r["payload"]), id=r["id"], stamp=r["stamp"], undone=r["undone"])
        for r in rec.rows(
            "SELECT * FROM qa_arrangements WHERE space_id=? ORDER BY rowid DESC"
        )
    ]


def searchable(rec, book):
    """Expose alternate labels to the local codebook search, never to the MCP."""
    codes = {r["id"]: r for r in book["codes"]}
    names = defaultdict(set)
    for c in codes.values():
        target = c
        seen = set()
        while target["state"] == "merged" and target["id"] not in seen:
            seen.add(target["id"])
            target = codes[target["merged_into"]]
        if seen and target["state"] in OPEN:
            names[target["id"]].add(c["name"])
    for v in aliases(rec).values():
        if current_alias(v):
            names[v["code_id"]].add(v["name"])
    for id_, values in names.items():
        codes[id_]["other_names"] = sorted(values)
    return book


def catalog(rec):
    rows = searchable(rec, Book(rec).book())["codes"]
    duplicates = defaultdict(list)
    for r in rows:
        if r["state"] in OPEN:
            duplicates[key(r["name"])].append(r["id"])
    for r in rows:
        r["duplicate"] = len(duplicates[key(r["name"])]) > 1
    # Show aggregate and direct assignments separately. A parent can have a
    # valid analytical role without direct marks.
    held = aliases(rec)
    for v in held.values():
        v["valid"] = bool(current_alias(v))
    return {
        "serial": rec.serial,
        "codes": rows,
        "aliases": list(held.values()),
        "history": journal(rec),
        "tasks": tasks(rec),
    }


def candidates(rec, body):
    selected = body.get("tasks", [])
    if selected:
        rows = list(suggestions(rec, selected).values())
        linked = aliases(rec)
        for c in rows:
            if current_alias(linked.get(c["id"])):
                c["mapped"] = linked[c["id"]]["code_id"]
    else:
        rows = [c for c in accepted(rec) if c["state"] in OPEN]
    rows.sort(key=lambda c: (key(c["name"]), c["id"]))
    revisions = {c["id"]: c.get("rev", 0) for c in rows}
    ignored = set()
    for x in journal(rec):
        if (
            x["kind"] == "distinct"
            and not x["undone"]
            and all(revisions.get(i) == v for i, v in x["pair"].items())
        ):
            ignored.add(tuple(sorted(x["pair"])))
    return rows, ignored, rec.serial


def neighbours(api, body):
    store = api.store
    with store._lock:
        rows, ignored, serial = candidates(
            Records(store._conn, api.engine.config, body), body
        )
    method = "text"
    embed = getattr(api.engine.embedder, "cached_code_vectors", None)
    fallback = False
    if body.get("semantic") is True and len(rows) > 1:
        try:
            check(callable(embed), "本机模型未就绪。")
            pairs, more = rank(rows, embed, ignored=ignored)
            method = "semantic"
        except (ValueError, RuntimeError, ImportError, OSError, MemoryError):
            fallback = True
    if method == "text":
        pairs, more = rank(rows, ignored=ignored)
    with store._lock:
        check(Records(store._conn, api.engine.config, body).serial == serial, STALE)
    for x in rows:
        x.pop("_anchors")
    return {
        "rows": rows,
        "pairs": pairs,
        "more": more,
        "ignored": len(ignored),
        "method": method,
        "fallback": fallback,
        "serial": serial,
    }


def example_rows(rec, keys):
    ids(keys)
    book = Book(rec)
    check(all(book.code(k) for k in keys))
    return rec.rows(
        """SELECT m.code_id,m.item_id,m.memo,i.title_snapshot title,
            substr(i.exact,1,240) quote,json_extract(i.selector_json,'$.location') location
        FROM qa_marks m JOIN evidence_items i ON m.space_id=i.space_id AND m.item_id=i.id
        WHERE m.space_id=? AND m.active=1 AND m.code_id IN (SELECT value FROM json_each(?))
        ORDER BY i.updated_at DESC,i.id,m.code_id""",
        encode(keys),
    )


def _save_alias(rec, v):
    rec.db.execute(
        """INSERT INTO qa_aliases VALUES(:space_id,:alias,:name,:definition,:code_id,:code_rev,:operation)
        ON CONFLICT(space_id,alias) DO UPDATE SET code_id=excluded.code_id,code_rev=excluded.code_rev,
        operation=excluded.operation,name=excluded.name,definition=excluded.definition""",
        v,
    )


def _operation(rec, body):
    kind = body.get("kind")
    check(isinstance(kind, str) and kind in OPS, "请选择一项码本操作。")
    selected = body.get("selected")
    check(
        isinstance(selected, list)
        and selected
        and all(isinstance(x, str) for x in selected)
        and len(selected) == len(set(selected)),
        "请勾选不同的编码或候选名称。",
    )
    book = Book(rec)
    target = None
    payload = {
        "kind": kind,
        "reason": string(body.get("reason", ""), 2000),
        "names": [],
        "steps": [],
        "pending": 0,
        "overlap": 0,
        "unique": 0,
        "cautions": [],
        "target": "",
        "impact": [],
    }
    # Use the current value of every row, never client-supplied marks or counts.
    if kind in ("map", "merge"):
        target = book.code(body.get("target"))
        check(
            target["state"] in OPEN and target["id"] not in selected,
            "请选未被勾选的可用目标码。",
        )
        payload.update(
            target=full_names(book)[target["id"]],
            dest=target["id"],
            target_rev=target["rev"],
        )
    if kind == "unlink":
        held = aliases(rec)
        check(all(k in held for k in selected), STALE)
        payload.update(
            names=[held[k]["name"] for k in selected],
            before=[held[k] for k in selected],
            aliases=selected,
        )
        return payload
    if body.get("tasks"):
        check(kind in ("map", "distinct"))
        options = suggestions(rec, body["tasks"])
        check(all(k in options for k in selected), STALE)
        items = [options[k] for k in selected]
        payload["names"] = [x["name"] for x in items]
        if kind == "map":
            held = aliases(rec)
            payload.update(
                aliases=selected,
                before=[held[k] for k in selected if k in held],
                mappings=[
                    {"name": x["name"], "definition": x["definition"]} for x in items
                ],
                unique=sum(x["count"] for x in items),
            )
            payload["cautions"] = sorted({s for x in items for s in signals(x, target)})
    else:
        check(kind != "map")
        items = [book.code(k) for k in ids(selected)]
        check(all(c["state"] in OPEN for c in items), STALE)
        paths = full_names(book)
        payload["names"] = [paths[k] for k in selected]
    if kind == "distinct":
        check(len(items) == 2, "请选择两个需要保留区别的名称。")
        payload["pair"] = {x["id"]: x.get("rev", 0) for x in items}
        return payload
    if kind == "map":
        return payload
    if kind == "arrange":
        check(
            "parent_id" in body or body.get("state") in OPEN, "请选择新的上级或状态。"
        )
        if "parent_id" in body:
            parent = body["parent_id"] or None
            check(
                parent not in selected
                and (parent is None or book.code(parent)["state"] in OPEN),
                "不能把编码移到自身或已停用的编码下。",
            )
            payload["parent"] = paths[parent] if parent else "顶层"
        if "state" in body:
            check(body["state"] in OPEN)
            payload["state"] = body["state"]
    if kind == "merge":
        payload["cautions"] = sorted({s for x in items for s in signals(x, target)})
    if kind in ("merge", "archive"):
        depth = {x["id"]: d for x, d in book.ordered()}
        items.sort(key=lambda c: -depth[c["id"]])
    if kind == "arrange":
        items = [
            c
            for c in items
            if ("parent_id" in body and c["parent_id"] != parent)
            or ("state" in body and c["state"] != body["state"])
        ]
        payload["names"] = [paths[c["id"]] for c in items]
    selected_set = {c["id"] for c in items}
    impacted = rec.rows(
        """SELECT item_id,code_id FROM qa_marks WHERE space_id=? AND active=1
        AND code_id IN (SELECT value FROM json_each(?))""",
        encode(sorted(selected_set) + ([target["id"]] if target else [])),
    )
    quoted = {x["item_id"] for x in impacted if x["code_id"] in selected_set}
    payload["unique"] = len(quoted)
    payload["impact"] = sorted(quoted)
    counts = Counter(x["item_id"] for x in impacted)
    payload["overlap"] = sum(counts[k] > 1 for k in quoted)
    for c in items:
        step = {"op": kind, "code": {"id": c["id"], "rev": c["rev"]}}
        if target:
            step["target"] = {"id": target["id"], "rev": target["rev"]}
        elif kind == "arrange":
            step["op"] = "edit"
            if "parent_id" in body:
                step["parent_id"] = parent
            if "state" in body:
                step["state"] = body["state"]
        result = book.commit(step, report=True)
        payload["pending"] += result["pending"]
        payload["steps"].append(step)
    check(payload["steps"], "选择的编码已是这一状态，无需重复修改。")
    return payload


def _undo(rec, entry):
    book = Book(rec)
    kind = entry["kind"]
    check(not entry["undone"], BLOCKED)
    if kind in ("map", "unlink"):
        # An absent mapping may be a later, deliberate unlink. Do not
        # resurrect the previous code over a more recent decision.
        affected = set(entry["aliases"])
        for later in journal(rec):
            if later["id"] == entry["id"]:
                break
            if not later["undone"]:
                check(affected.isdisjoint(later.get("aliases", ())), BLOCKED)
        held = aliases(rec)
        for alias in entry["aliases"]:
            current = held.get(alias)
            check(
                (kind == "map" and current and current["operation"] == entry["id"])
                or (kind == "unlink" and not current),
                BLOCKED,
            )
            rec.db.execute(
                "DELETE FROM qa_aliases WHERE space_id=? AND alias=?", (rec.sid, alias)
            )
        for v in entry["before"]:
            _save_alias(rec, v)
    for step in reversed(entry["steps"]):
        previous = step["code"]
        row = book.code(previous["id"])
        check(row["rev"] == previous["rev"] + 1, BLOCKED)
        reverse = {"code": {"id": row["id"], "rev": row["rev"]}}
        if kind == "merge":
            reverse["op"] = "unmerge"
        elif kind == "archive":
            reverse["op"] = "restore"
        else:
            old = book.previous(row)
            reverse.update(op="edit", parent_id=old["parent_id"], state=old["state"])
        book.commit(reverse)
    rec.db.execute(
        "UPDATE qa_arrangements SET undone=? WHERE space_id=? AND id=?",
        (now(), rec.sid, entry["id"]),
    )


def apply(rec, body):
    if body.get("kind") == "undo":
        entry = next(
            (x for x in journal(rec) if x["id"] == body.get("operation")), None
        )
        check(entry, BLOCKED)
        _undo(rec, entry)
        return {
            "kind": "undo",
            "names": entry["names"],
            "reversed": entry["kind"],
            "target": entry["target"],
        }
    payload = _operation(rec, body)
    op = uid()
    rec.db.execute(
        "INSERT INTO qa_arrangements VALUES(?,?,?,?,?,NULL)",
        (rec.sid, op, encode(payload), fingerprint(payload), now()),
    )
    if payload["kind"] == "map":
        for alias, source in zip(payload["aliases"], payload["mappings"], strict=True):
            _save_alias(
                rec,
                dict(
                    space_id=rec.sid,
                    alias=alias,
                    code_id=payload["dest"],
                    code_rev=payload["target_rev"],
                    operation=op,
                    **source,
                ),
            )
    if payload["kind"] == "unlink":
        rec.db.executemany(
            "DELETE FROM qa_aliases WHERE space_id=? AND alias=?",
            [(rec.sid, k) for k in payload["aliases"]],
        )
    return payload


def handle(api, action, body):
    from paper_rag.qualitative import agreement

    store = api.store
    if action == "near":
        return neighbours(api, body)
    db = store._conn
    with store._lock, db:
        if action in ("prepare", "apply", "resolve"):
            db.execute("BEGIN IMMEDIATE")
        rec = Records(db, api.engine.config, body)
        if action == "catalog":
            return catalog(rec)
        if action == "quotes":
            return {"items": example_rows(rec, body.get("codes", []))}
        if action in ("compare", "resolve"):
            return agreement.handle(api, rec, action, body)
        if action == "prepare":
            check(rec.serial == body.get("serial"), STALE)
            db.execute("SAVEPOINT tidy_preview")
            try:
                payload = apply(rec, body)
            finally:
                db.execute("ROLLBACK TO tidy_preview")
                db.execute("RELEASE tidy_preview")
            return dict(
                payload,
                ticket=api.remember(
                    "tidy", rec, (rec.serial, body, fingerprint(payload))
                ),
            )
        check(
            action == "apply" and body.get("confirmed") is True,
            "请先预览并确认影响范围。",
        )
        serial, plan, digest = api.recall("tidy", rec, body)
        check(rec.serial == serial, STALE)
        result = apply(rec, plan)
        check(fingerprint(result) == digest, STALE)
        rec.touch()
        return result


def validate_curation(db):
    from paper_rag.qualitative.agreement import CHOICES

    for (sid,) in db.execute("SELECT id FROM evidence_spaces"):

        def version(cid, rev, sid=sid):
            check(
                db.execute(
                    "SELECT 1 FROM qa_versions WHERE space_id=? AND code_id=? AND rev=?",
                    (sid, cid, rev),
                ).fetchone()
            )

        ops = {}
        for row in db.execute(
            "SELECT * FROM qa_arrangements WHERE space_id=? ORDER BY rowid", (sid,)
        ):
            payload = json.loads(row["payload"])
            check(
                re.fullmatch("[a-f0-9]{32}", row["id"])
                and fingerprint(payload) == row["digest"]
            )
            check(payload["kind"] in OPS)
            string(payload["reason"], 2000)
            for step in payload["steps"]:
                ref = step["code"]
                version(ref["id"], ref["rev"])
                version(ref["id"], ref["rev"] + 1)
            if "dest" in payload:
                version(payload["dest"], payload["target_rev"])
            for old in payload.get("before", []):
                check(
                    old["space_id"] == sid
                    and old["operation"] in ops
                    and old["alias"] == identity(old)
                )
                version(old["code_id"], old["code_rev"])
            if payload["kind"] == "map":
                check([identity(x) for x in payload["mappings"]] == payload["aliases"])
            if not row["undone"]:
                ops[row["id"]] = payload
            else:
                ops[row["id"]] = None
        for alias in db.execute("SELECT * FROM qa_aliases WHERE space_id=?", (sid,)):
            entry = ops.get(alias["operation"])
            check(
                entry
                and entry["kind"] == "map"
                and alias["alias"] == identity(alias)
                and alias["alias"] in entry["aliases"]
                and alias["code_id"] == entry["dest"]
                and alias["code_rev"] == entry["target_rev"]
            )
        counters = Counter()
        for r in db.execute(
            "SELECT * FROM qa_reconciliations WHERE space_id=? ORDER BY rev", (sid,)
        ):
            k = (r["first_task"], r["second_task"], r["anchor"])
            counters[k] += 1
            check(k[0] <= k[1] and counters[k] == r["rev"] and r["decision"] in CHOICES)
            check(
                all(re.fullmatch("[a-f0-9]{64}", v) for v in (r["anchor"], r["basis"]))
            )
            string(r["reason"], 2000)
