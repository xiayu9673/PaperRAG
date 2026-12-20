"""Case assignments and private, versioned research memos in one evidence space."""

from __future__ import annotations

import json
import re
from collections import defaultdict

from paper_rag.evidence_store import check, encode, string
from paper_rag.qualitative.codes import OPEN, STALE, Book, clean_name, key, now, uid

RELATIONS = ("待判断", "亲历", "被提及", "对照材料")
NOTE_TYPES = ("分析", "方法", "反思", "格内概括")
TABLE = {"case": "qa_cases", "note": "qa_notes"}
MISSING = "这项内容不在当前项目中。请刷新后重新选择。"


def ids(values):
    check(isinstance(values, list))
    check(
        all(isinstance(v, str) and re.fullmatch("[0-9a-f]{32}", v) for v in values),
        MISSING,
    )
    check(len(set(values)) == len(values), "同一条记录只需关联一次。")
    return values


def attributes(values):
    check(isinstance(values, list))
    result, seen = [], set()
    for pair in values:
        check(isinstance(pair, dict))
        name = clean_name(pair.get("name"))
        period = string(pair.get("period", ""), 100)
        check(
            (key(name), period) not in seen,
            "同一时段的属性名称重复。请合并内容或注明不同时段。",
        )
        seen.add((key(name), period))
        result.append(
            {
                "name": name,
                "value": string(pair.get("value", ""), 500),
                "period": period,
                "basis": string(pair.get("basis", ""), 1000),
            }
        )
    return result


def links(values):
    check(isinstance(values, list))
    check(
        all(isinstance(x, dict) and x.get("relation") in RELATIONS for x in values),
        "请为每条摘录选择亲历、被提及或对照材料。",
    )
    ids([v.get("id") for v in values])
    return sorted(
        [{"id": v["id"], "relation": v["relation"]} for v in values],
        key=lambda x: x["id"],
    )


def references(rec, item_id):
    cases = rec.rows(
        """SELECT c.id,c.name,l.relation FROM qa_cases c JOIN qa_case_links l
          ON c.space_id=l.space_id AND c.id=l.case_id WHERE c.space_id=? AND l.item_id=?
          AND c.archived=0 ORDER BY c.name_key""",
        item_id,
    )
    notes = rec.rows(
        """SELECT n.id,n.title FROM qa_notes n JOIN qa_note_items l
          ON n.space_id=l.space_id AND n.id=l.note_id WHERE n.space_id=? AND l.item_id=?
          AND n.archived=0 ORDER BY n.title""",
        item_id,
    )
    return {"cases": cases, "notes": notes}


class Research:
    def __init__(self, rec):
        self.rec, self.sid, self.db = rec, rec.sid, rec.db

    def _check_refs(self, table, values):
        values = ids(values)
        if not values:
            return
        n = self.rec.one(
            f"""SELECT count(*) n FROM {table} WHERE space_id=?
               AND id IN (SELECT value FROM json_each(?))""",
            encode(values),
        )["n"]
        check(n == len(values), MISSING)

    def records(self, target, identifier=None):
        check(target in TABLE)
        args = () if identifier is None else (string(identifier, 32, required=True),)
        rows = self.rec.rows(
            f"""SELECT r.*,v.stamp,
                json_array_length(v.snapshot, '$.items') prior_count
            FROM {TABLE[target]} r LEFT JOIN qa_revisions v
            ON v.target='{target}' AND (v.space_id,v.id,v.rev)=(r.space_id,r.id,r.rev)
            WHERE r.space_id=? {"AND r.id=?" if args else ""}
            ORDER BY r.archived,v.stamp DESC,r.id""",
            *args,
        )
        check(not args or rows, MISSING)
        associations = defaultdict(list)
        attached = defaultdict(list)
        if target == "case":
            for row in self.rec.rows(
                """SELECT * FROM qa_case_links WHERE space_id=?"""
                + (" AND case_id=?" if args else "")
                + " ORDER BY item_id",
                *args,
            ):
                associations[row["case_id"]].append(
                    {"id": row["item_id"], "relation": row["relation"]}
                )
        else:
            for part, mapping in [("item", associations), ("case", attached)]:
                for row in self.rec.rows(
                    f"""SELECT * FROM qa_note_{part}s WHERE space_id=?"""
                    + (" AND note_id=?" if args else "")
                    + f" ORDER BY {part}_id",
                    *args,
                ):
                    mapping[row["note_id"]].append(row[part + "_id"])
        for r in rows:
            r.pop("space_id")
            r["items"] = associations[r["id"]]
            r["missing"] = max(0, (r.pop("prior_count") or 0) - len(r["items"]))
            if target == "case":
                r.pop("name_key")
                r["attributes"] = json.loads(r["attributes"])
            else:
                r["cases"] = attached[r["id"]]
                r["cell"] = json.loads(r["cell"])
        return rows

    def case_headers(self):
        cases = self.rec.rows("""SELECT id,name,kind,period,attributes,archived,rev
            FROM qa_cases WHERE space_id=? AND archived=0 ORDER BY name_key,id""")
        for case in cases:
            case["attributes"] = json.loads(case["attributes"])
        return cases

    def catalog(self, *, brief=False):
        if brief:
            cases = self.case_headers()
            notes = self.rec.rows(
                "SELECT id,rev,body FROM qa_notes WHERE space_id=? AND archived=0 AND cell_key IS NOT NULL"
            )
        else:
            cases = self.records("case")
            notes = self.records("note")
        items = (
            []
            if brief
            else self.rec.rows("""SELECT id,source_id,source_rev,edition,title_snapshot title,CASE WHEN length(exact)>160
            THEN substr(exact,1,160)||'…' ELSE exact END quote,
            json_extract(selector_json,'$.location') location FROM evidence_items
            WHERE space_id=? ORDER BY title_snapshot,source_id,json_extract(selector_json,'$.unit'),
            json_extract(selector_json,'$.start'),id""")
        )
        categories = {
            c["code_id"]
            for c in self.rec.rows(
                "SELECT code_id FROM qa_refi_codes WHERE space_id=? AND codable=0"
            )
        }
        return {
            "serial": self.rec.serial,
            "cases": cases,
            "notes": notes,
            "items": items,
            "topics": self.rec.topics(),
            "codes": [
                {
                    "id": c["id"],
                    "name": c["name"],
                    "state": c["state"],
                    "category": c["id"] in categories,
                    "rev": c["rev"],
                    "parent_id": c["parent_id"],
                }
                for c, _ in Book(self.rec).ordered()
                if c["state"] in OPEN
            ],
        }

    def history(self, target, identifier):
        ids([identifier])
        self.records(target, identifier)
        return {
            "versions": [
                {"stamp": x["stamp"], "data": json.loads(x["snapshot"])}
                for x in self.rec.rows(
                    """SELECT stamp,snapshot FROM qa_revisions WHERE space_id=? AND
                target=? AND id=? ORDER BY rev DESC""",
                    target,
                    identifier,
                )
            ]
        }

    def _journal(self, target, identifier, *, archive=False):
        snapshot = self.records(target, identifier)[0]
        if archive:
            # Archiving never edits evidence. Keep missing references in the
            # historical snapshot even when their live foreign keys are gone.
            prior = self.rec.one(
                """SELECT snapshot FROM qa_revisions WHERE space_id=?
                AND target=? AND id=? AND rev=?""",
                target,
                identifier,
                snapshot["rev"] - 1,
            )
            snapshot["items"] = json.loads(prior["snapshot"])["items"]
        snapshot.pop("stamp")
        snapshot.pop("missing")
        self.db.execute(
            "INSERT INTO qa_revisions VALUES(?,?,?,?,?,?)",
            (self.sid, target, identifier, snapshot["rev"], encode(snapshot), now()),
        )
        return {"id": identifier, "rev": snapshot["rev"]}

    def save(self, target, body, *, cell=None):
        check(target in TABLE)
        old = None
        if body.get("id"):
            old = self.records(target, body["id"])[0]
            check(body.get("rev") == old["rev"] and not old["archived"], STALE)
        identifier = old["id"] if old else uid()
        rev = old["rev"] + 1 if old else 1
        if target == "case":
            name = clean_name(body.get("name"))
            check(
                not self.rec.rows(
                    "SELECT id FROM qa_cases WHERE space_id=? AND name_key=? AND id<>?",
                    key(name),
                    identifier,
                ),
                "该项目已有同名案例。请检查已归档案例，或使用不同的案例代号。",
            )
            items = links(body.get("items", []))
            self._check_refs("evidence_items", [x["id"] for x in items])
            self.db.execute(
                """INSERT INTO qa_cases VALUES(?,?,?,?,?,?,?,?,0)
                 ON CONFLICT(space_id,id) DO UPDATE SET name=excluded.name,name_key=excluded.name_key,
                 kind=excluded.kind,period=excluded.period,attributes=excluded.attributes,rev=excluded.rev""",
                (
                    self.sid,
                    identifier,
                    name,
                    key(name),
                    clean_name(body.get("kind", "个案")),
                    string(body.get("period", ""), 100),
                    encode(attributes(body.get("attributes", []))),
                    rev,
                ),
            )
            self.db.execute(
                "DELETE FROM qa_case_links WHERE space_id=? AND case_id=?",
                (self.sid, identifier),
            )
            self.db.executemany(
                "INSERT INTO qa_case_links VALUES(?,?,?,?)",
                [(self.sid, identifier, x["id"], x["relation"]) for x in items],
            )
        else:
            kind = body.get("kind", "分析") if cell is None else "格内概括"
            check(
                kind in NOTE_TYPES and (kind == "格内概括") == bool(cell),
                "请在证据矩阵中核对依据后再写概括。",
            )
            ck = cell["key"] if cell else None
            check(not old or old["cell_key"] == ck, "请在原来的矩阵格中更新概括。")
            if ck:
                self.free_cell(ck, identifier)
            items = cell["ids"] if cell else body.get("items", [])
            cases = [cell["case_id"]] if cell else body.get("cases", [])
            self._check_refs("evidence_items", items)
            self._check_refs("qa_cases", cases)
            title = string(body.get("title"), 150, required=True)
            text = string(body.get("body"), 40000, required=True)
            self.db.execute(
                """INSERT INTO qa_notes VALUES(?,?,?,?,?,?,?,?,0)
                    ON CONFLICT(space_id,id) DO UPDATE SET title=excluded.title,kind=excluded.kind,
                    body=excluded.body,cell=excluded.cell,rev=excluded.rev""",
                (self.sid, identifier, title, kind, text, encode(cell), ck, rev),
            )
            for table, values in (("qa_note_items", items), ("qa_note_cases", cases)):
                self.db.execute(
                    f"DELETE FROM {table} WHERE space_id=? AND note_id=?",
                    (self.sid, identifier),
                )
                self.db.executemany(
                    f"INSERT INTO {table} VALUES(?,?,?)",
                    [(self.sid, identifier, x) for x in values],
                )
        return self._journal(target, identifier)

    def free_cell(self, ck, identifier):
        check(
            not self.rec.rows(
                "SELECT id FROM qa_notes WHERE space_id=? AND cell_key=? AND archived=0 AND id<>?",
                ck,
                identifier,
            ),
            "此格已有概括。请先打开当前概括核对。",
        )

    def archive(self, body):
        target = body.get("target")
        check(target in TABLE and body.get("id") and body.get("confirmed") is True)
        old = self.records(target, body["id"])[0]
        check(
            old["rev"] == body.get("rev")
            and type(body.get("archived")) is bool
            and bool(old["archived"]) != body["archived"],
            STALE,
        )
        if old.get("cell_key") and old["archived"]:
            self.free_cell(old["cell_key"], old["id"])
        self.db.execute(
            f"UPDATE {TABLE[target]} SET archived=?,rev=rev+1 WHERE space_id=? AND id=?",
            (int(body["archived"]), self.sid, old["id"]),
        )
        return self._journal(target, old["id"], archive=True)

    def relate(self, body):
        item = self.rec.item(body.get("id"))
        chosen = {x["id"]: x["relation"] for x in links(body.get("cases"))}
        self._check_refs("qa_cases", list(chosen))
        current = {
            x["id"]: x["relation"] for x in references(self.rec, item["id"])["cases"]
        }
        changed = 0
        for cid in chosen.keys() | current.keys():
            if chosen.get(cid) == current.get(cid):
                continue
            case = self.records("case", cid)[0]
            check(not case["archived"], STALE)
            case["items"] = [x for x in case["items"] if x["id"] != item["id"]]
            if cid in chosen:
                case["items"].append({"id": item["id"], "relation": chosen[cid]})
            self.save("case", case)
            changed += 1
        check(changed, "归属没有改变，关闭即可。")
        return {"changed": changed}


def validate_research(db):
    """Check imported links and revisions without requiring an online original."""
    from paper_rag.qualitative.comparison import cell_key, conditions

    # History can still refer by ID to a deleted excerpt. Never revive its link.
    for target, table in TABLE.items():
        check(
            not db.execute(
                f"""SELECT 1 FROM qa_revisions v LEFT JOIN {table} r
             ON (v.space_id,v.id)=(r.space_id,r.id) WHERE v.target=? AND r.id IS NULL LIMIT 1""",
                (target,),
            ).fetchone()
        )
        for current in db.execute(f"SELECT * FROM {table}"):
            row = dict(current)
            sid = row.pop("space_id")
            identifier = row["id"]
            ids([identifier])
            versions = db.execute(
                """SELECT rev,snapshot FROM qa_revisions WHERE space_id=? AND
                     target=? AND id=? ORDER BY rev""",
                (sid, target, identifier),
            )
            latest = None
            for n, (rev, data) in enumerate(versions, 1):
                latest = json.loads(data)
                check(
                    rev == n == latest["rev"]
                    and latest["id"] == identifier
                    and latest["archived"] in (0, 1)
                )
                if target == "case":
                    clean_name(latest["name"])
                    clean_name(latest["kind"])
                    string(latest["period"], 100)
                    check(attributes(latest["attributes"]) == latest["attributes"])
                    check(links(latest["items"]) == latest["items"])
                else:
                    string(latest["title"], 150, required=True)
                    string(latest["body"], 40000, required=True)
                    ids(latest["cases"])
                    ids(latest["items"])
                    check(latest["kind"] in NOTE_TYPES)
                    cell = latest["cell"]
                    check(bool(cell) == (latest["kind"] == "格内概括"))
                    if cell:
                        check(conditions(cell["filters"]) == cell["filters"])
                        check(
                            latest["cell_key"]
                            == cell["key"]
                            == cell_key(
                                cell["case_id"], cell["code_id"], cell["filters"]
                            )
                        )
                        check(re.fullmatch("[a-f0-9]{64}", cell["basis"]))
                        check(
                            latest["cases"] == [cell["case_id"]]
                            and latest["items"] == cell["ids"]
                        )
                        check(
                            db.execute(
                                "SELECT 1 FROM qa_codes WHERE space_id=? AND id=?",
                                (sid, cell["code_id"]),
                            ).fetchone()
                        )
                    else:
                        check(latest["cell_key"] is None)
            check(latest)
            linked = latest.pop("items")
            if target == "case":
                check(row.pop("name_key") == key(row["name"]))
                row["attributes"] = json.loads(row["attributes"])
                actual = {
                    x["item_id"]: x["relation"]
                    for x in db.execute(
                        "SELECT * FROM qa_case_links WHERE space_id=? AND case_id=?",
                        (sid, identifier),
                    )
                }
                expected = {x["id"]: x["relation"] for x in linked}
            else:
                row["cell"] = json.loads(row["cell"])
                row["cases"] = [
                    x[0]
                    for x in db.execute(
                        "SELECT case_id FROM qa_note_cases WHERE space_id=? AND note_id=? ORDER BY case_id",
                        (sid, identifier),
                    )
                ]
                actual = {
                    x[0]: True
                    for x in db.execute(
                        "SELECT item_id FROM qa_note_items WHERE space_id=? AND note_id=?",
                        (sid, identifier),
                    )
                }
                expected = dict.fromkeys(linked, True)
            existing = db.execute(
                """SELECT id FROM evidence_items WHERE space_id=?
                   AND id IN (SELECT value FROM json_each(?))""",
                (sid, encode(list(expected))),
            )
            check(actual == {x[0]: expected[x[0]] for x in existing} and latest == row)
