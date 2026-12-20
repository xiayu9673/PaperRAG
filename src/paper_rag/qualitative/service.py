"""Work through Studio's existing evidence identity, permission gate and resolver."""

from __future__ import annotations

import json
import re

from paper_rag.evidence_resolver import CHANGED, Resolver
from paper_rag.evidence_store import Records, check, string
from paper_rag.qualitative.codes import (
    OPEN,
    RULES,
    STALE,
    Book,
    clean_name,
    key,
    proof_key,
    tree,
)


def matrix_action(api, action, body):
    from paper_rag.qualitative.comparison import Matrix, summary_basis
    from paper_rag.qualitative.research import Research

    store = api.store
    db = store._conn
    with store._lock:
        rec = Records(db, api.engine.config, body)
        check(rec.serial == body.get("serial"), STALE)
        if action == "summary":
            serial, query = api.recall("matrix", rec, body)
            check(serial == rec.serial, STALE)
        else:
            query = {k: body[k] for k in ("filters", "cases", "columns") if k in body}
        plan = Matrix(rec, query)
    result = plan.run(api, rec.project)
    if body.get("proof"):
        from paper_rag.qualitative.overview import guard

        check(body["proof"] == guard(plan), "原文或核验状态有变化，请重新核对矩阵。")
    with store._lock, db:
        if action == "summary":
            db.execute("BEGIN IMMEDIATE")
        current = Records(db, api.engine.config, rec.scope)
        check(current.serial == rec.serial, STALE)
        if action == "matrix":
            result["ticket"] = api.remember("matrix", rec, (rec.serial, query))
            return result
        basis = summary_basis(result, body)
        saved = Research(current).save("note", body, cell=basis)
        current.touch()
        return saved


def handle(api, action, body):
    from paper_rag.qualitative.research import Research, references

    if action in ("overview", "drill", "overview-stream", "drill-stream"):
        from paper_rag.qualitative import overview

        return overview.handle(api, action, body)
    if action.startswith("exchange/"):
        from paper_rag.qualitative import exchange

        return exchange.handle(api, action[9:], body)
    if action.startswith("panel/"):
        from paper_rag.qualitative import panel

        return panel.handle(api, action[6:], body)
    if action.startswith("cross/"):
        from paper_rag.qualitative import cross

        return cross.handle(api, action[6:], body)
    if action.startswith("explore/"):
        from paper_rag.qualitative import explore

        return explore.handle(api, action[8:], body)
    if action.startswith("diagram/"):
        from paper_rag.qualitative import diagrams

        return diagrams.handle(api, action[8:], body)
    if action.startswith("argument/"):
        from paper_rag.qualitative import arguments

        return arguments.handle(api, action[9:], body)
    if action.startswith("tidy/"):
        from paper_rag.qualitative import curation

        return curation.handle(api, action[5:], body)
    if action in (
        "process",
        "process-save",
        "process-archive",
        "process-history",
        "snapshot",
        "snapshot-delete",
    ):
        from paper_rag.qualitative import process

        return process.handle(api, action, body)
    if action in ("results-preview", "results-render", "snapshot-save"):
        from paper_rag.qualitative import findings

        return findings.handle(api, action, body)
    if action in ("matrix", "summary"):
        return matrix_action(api, action, body)
    writes = ("case", "note", "archive", "relate")
    store, engine = api.store, api.engine
    db = store._conn
    with store._lock, db:
        if action in ("create", "commit", *writes):
            db.execute("BEGIN IMMEDIATE")
        rec = Records(db, engine.config, body)
        research = Research(rec)
        if action == "catalog":
            return research.catalog()
        if action == "journal":
            return research.history(body.get("target"), body.get("id"))
        if action in writes:
            check(body.get("serial") == rec.serial, STALE)
            if action == "relate":
                result = research.relate(body)
            elif action == "archive":
                result = research.archive(body)
            else:
                result = research.save(action, body)
            rec.touch()
            return result
        book = Book(rec)
        if action == "book":
            from paper_rag.qualitative.curation import searchable

            return searchable(rec, book.book())
        if action == "history":
            return book.history(body.get("id"))
        if action == "create":
            check(body.get("serial") == rec.serial, STALE)
            code = book.create(body)
            rec.touch()
            return {"id": code["id"]}
        if action == "preview":
            check(body.get("serial") == rec.serial, STALE)
            impact, _, _ = book.plan(body)
            return dict(impact, ticket=api.remember("book", rec, (rec.serial, body)))
        if action == "commit":
            serial, plan = api.recall("book", rec, body)
            check(body.get("confirmed") is True and serial == rec.serial, STALE)
            result = book.commit(plan)
            rec.touch()
            return result
        if action == "query":
            return api.query(rec, None, {**body, "verify": False}, coding=True)
        check(action in ("item", "assign", "mark"), "请刷新后重新打开质性分析。")
        item = rec.item(body.get("id"))
        if action == "item":
            book.describe([item], history=True)
            item.update(references(rec, item["id"]))
        else:
            check(
                body.get("serial") == rec.serial and item["rev"] == body.get("rev"),
                STALE,
            )
    # Do not keep the database locked while reading a PDF or a long transcript.
    resolver = Resolver(engine, api.review, rec.project)
    if action == "item":
        return {
            "item": item,
            "proof": resolver.resolve(item, context=True),
            "serial": rec.serial,
        }
    if action != "mark" or body.get("mode") != "withdraw":
        proof = resolver.resolve(item)
        check(proof["valid"], proof["reason"] or CHANGED)
        resolver.verify()
    with store._lock, db:
        db.execute("BEGIN IMMEDIATE")
        current = Records(db, engine.config, rec.scope)
        check(
            rec.serial == current.serial
            and current.item(item["id"])["rev"] == item["rev"],
            STALE,
        )
        book = Book(current)
        if action == "mark":
            book.change_mark(item, body)
            current.touch()
            return {"id": item["id"]}
        added = book.assign(item, body)
        if added:
            current.touch()
        return {"id": item["id"], "added": added}


def filter_sql(rec, filters):
    """Restrict the rows before counting and paging; one evidence item per row."""
    state = filters.get("coding", "")
    check(state in ("", "uncoded", "pending"))
    cid = filters.get("code_id")
    if not state and not cid:
        return "", []
    sql = """SELECT 1 FROM qa_marks m JOIN qa_codes c ON c.space_id=m.space_id AND m.code_id=c.id
             WHERE m.space_id=i.space_id AND m.item_id=i.id AND m.active=1"""
    args = []
    if cid:
        code = Book(rec).code(cid)
        check(state != "uncoded")
        if filters.get("direct") or code["state"] not in OPEN:
            sql += " AND c.id=?"
            args.append(cid)
        else:
            sql += """ AND c.id IN (WITH RECURSIVE branch(id) AS (
                        VALUES (?) UNION SELECT q.id FROM qa_codes q JOIN branch b ON q.parent_id=b.id
                        WHERE q.space_id=? AND q.state IN ('draft','active')) SELECT id FROM branch)"""
            args.extend([cid, rec.sid])
    else:
        sql += " AND c.state IN ('draft','active')"
    if state == "pending":
        sql += " AND m.checked_rule<>c.rule_rev"
    return (
        " AND NOT EXISTS (" if state == "uncoded" else " AND EXISTS ("
    ) + sql + ")", args


def validate_restore(db):
    """Reject inconsistent trees and broken revision chains even with valid ZIP checksums."""
    ident = re.compile(r"[a-f0-9]{32}")
    for (sid,) in db.execute("SELECT id FROM evidence_spaces"):
        codes = [
            dict(row)
            for row in db.execute("SELECT * FROM qa_codes WHERE space_id=?", (sid,))
        ]
        tree(codes)
        indexed = {c["id"]: c for c in codes}
        for c in codes:
            check(ident.fullmatch(c["id"]) and c["id"] != c["merged_into"])
            check((c["state"] == "merged") == (c["merged_into"] is not None))
            cur = c
            chain = set()
            while cur["merged_into"]:
                check(cur["id"] not in chain)
                chain.add(cur["id"])
                check(cur["merged_into"] in indexed)
                cur = indexed[cur["merged_into"]]
            versions = db.execute(
                """SELECT rev,data,action FROM qa_versions WHERE space_id=? AND code_id=?
                                     ORDER BY rev""",
                (sid, c["id"]),
            )
            last = None
            for n, (rev, data, action) in enumerate(versions, 1):
                old = json.loads(data)
                check(
                    rev == n == old["rev"]
                    and old["id"] == c["id"]
                    and old["space_id"] == sid
                )
                check(
                    old["state"] in (*OPEN, "archived", "merged")
                    and 1 <= old["rule_rev"] <= rev
                )
                if last is not None:
                    changed = action == "拆分" or any(old[k] != last[k] for k in RULES)
                    check(old["rule_rev"] == last["rule_rev"] + int(changed))
                else:
                    check(action == "新建" and old["state"] in OPEN)
                check(not old["parent_id"] or old["parent_id"] in indexed)
                check(key(clean_name(old["name"])) == old["name_key"])
                for k in RULES:
                    string(old[k], 2000)
                last = old
            check(last == c)
    for row in db.execute("""SELECT DISTINCT m.proof_key,i.source_rev,i.anchor_key,i.selector_json
            FROM qa_marks m JOIN evidence_items i ON m.space_id=i.space_id AND m.item_id=i.id
            WHERE m.active=1 AND m.checked_rule>0"""):
        item = dict(row)
        item["selector"] = json.loads(item["selector_json"])
        check(proof_key(item) == item["proof_key"])
    check(
        not db.execute("""SELECT 1 FROM qa_marks m LEFT JOIN qa_changes x
            ON (x.space_id,x.item_id,x.code_id,x.rev)=(m.space_id,m.item_id,m.code_id,m.rev)
            JOIN qa_codes c ON m.space_id=c.space_id AND m.code_id=c.id
            WHERE x.rev IS NULL OR x.active<>m.active OR x.checked_rule<>m.checked_rule OR x.memo<>m.memo
               OR x.proof_key<>m.proof_key OR m.checked_rule>c.rule_rev OR length(m.memo)>4000
               OR length(m.proof_key)<>64 LIMIT 1""").fetchone()
    )
    check(
        not db.execute("""SELECT 1 FROM qa_changes x JOIN qa_marks m
             ON (x.space_id,x.item_id,x.code_id)=(m.space_id,m.item_id,m.code_id)
             GROUP BY x.space_id,x.item_id,x.code_id
             HAVING min(x.rev)<>1 OR max(x.rev)<>m.rev OR count(*)<>m.rev LIMIT 1""").fetchone()
    )
