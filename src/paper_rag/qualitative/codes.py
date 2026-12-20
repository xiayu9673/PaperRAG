"""Manual codebook operations. All writes share the evidence transaction and space."""

from __future__ import annotations

import json
import unicodedata
import uuid
from datetime import UTC, datetime

from paper_rag.evidence_store import check, encode, fingerprint, string

RULES = ("definition", "inclusion", "exclusion", "example")
OPEN = ("draft", "active")
STALE = "这次编辑前码本或摘录已变化。没有覆盖原记录，请刷新后再核对。"
INACTIVE = "此码已停用或合并，请改选当前编码。"
UNKNOWN = "未找到当前项目的编码，请刷新后再试。"
DUPLICATE = (
    "该层已有同名编码，请直接选择它，或给新码换个名称。停用的码可以在码本中恢复。"
)


def uid():
    return uuid.uuid4().hex


def now():
    return datetime.now(UTC).isoformat(timespec="microseconds")


def key(name):
    return unicodedata.normalize("NFC", name).casefold()


def clean_name(value):
    name = string(value, 80, required=True)
    check(
        not any(unicodedata.category(ch) in ("Cc", "Cf") for ch in name),
        "编码名称请使用单行可见文字。",
    )
    return name


def proof_key(item):
    # Rebinding a scan to a different proof requires a new coding decision.
    return fingerprint(
        [item["source_rev"], item["anchor_key"], item["selector"].get("proof")]
    )


def tree(rows):
    """Iterative check, usable on arbitrarily ordered backup rows as well."""
    codes = {r["id"]: r for r in rows}
    children = {None: []}
    for row in rows:
        parent = row["parent_id"]
        check(parent is None or parent in codes, UNKNOWN)
        if parent and row["state"] in OPEN:
            check(
                codes[parent]["state"] in OPEN,
                "启用中的子码需要可用的上级。请先移走或停用子码，恢复子码前请先恢复上级。",
            )
        children.setdefault(parent, []).append(row["id"])
    ordered = []
    stack = [(x, 0) for x in reversed(children[None])]
    while stack:
        k, depth = stack.pop()
        ordered.append((codes[k], depth))
        stack.extend((child, depth + 1) for child in reversed(children.get(k, [])))
    check(len(ordered) == len(rows), "不能把编码放入自己或自己的下级，请重新选择上级。")
    return ordered


class Book:
    def __init__(self, records):
        self.rec = records
        self.db = records.db
        self.sid = records.sid

    def code(self, identifier, rev=None):
        check(isinstance(identifier, str) and identifier, UNKNOWN)
        row = self.rec.one(
            "SELECT * FROM qa_codes WHERE space_id=? AND id=?", identifier
        )
        if rev is not None:
            check(type(rev) is int and rev == row["rev"], STALE)
        return row

    def selected(self, obj):
        check(isinstance(obj, dict) and type(obj.get("rev")) is int, STALE)
        return self.code(obj.get("id"), obj["rev"])

    def ordered(self):
        return tree(
            self.rec.rows(
                "SELECT * FROM qa_codes WHERE space_id=? ORDER BY name_key,id"
            )
        )

    def book(self):
        # Historical, non-withdrawn references, not a promise of current source validity.
        ordered = self.ordered()
        groups = {
            x["code_id"]
            for x in self.rec.rows(
                "SELECT code_id FROM qa_refi_codes WHERE space_id=? AND codable=0"
            )
        }
        # The primary key already deduplicates (item, code). Only ancestors
        # need unions across multiple codes. Count flat codebooks in SQLite.
        direct = {c["id"]: 0 for c, _ in ordered}
        review = direct.copy()
        parents = {
            c["id"]: c["parent_id"]
            for c, _ in ordered
            if c["parent_id"] and c["state"] in OPEN
        }
        totals = {cid: set() for cid in parents.values()}
        if not totals:
            for row in self.rec.rows("""SELECT m.code_id,count(*) n,sum(m.checked_rule<>c.rule_rev) pending
                    FROM qa_marks m JOIN qa_codes c ON m.space_id=c.space_id AND c.id=m.code_id
                    WHERE m.space_id=? AND m.active=1 GROUP BY m.code_id"""):
                direct[row["code_id"]] = row["n"]
                review[row["code_id"]] = row["pending"]
        else:
            for item, cid, pending in self.db.execute(
                """SELECT m.item_id,m.code_id,m.checked_rule<>c.rule_rev
                      FROM qa_marks m JOIN qa_codes c ON m.space_id=c.space_id AND c.id=m.code_id
                     WHERE m.space_id=? AND m.active=1""",
                (self.sid,),
            ):
                direct[cid] += 1
                review[cid] += pending
                if cid in totals:
                    totals[cid].add(item)
                elif cid in parents:
                    totals[parents[cid]].add(item)
            for c, _ in reversed(ordered):
                cid = c["id"]
                if cid in parents and cid in totals:
                    totals[parents[cid]].update(totals[cid])
        return {
            "serial": self.rec.serial,
            "codes": [
                {
                    **c,
                    "depth": d,
                    "category": c["id"] in groups,
                    "direct": direct[c["id"]],
                    "count": len(totals[c["id"]])
                    if c["id"] in totals
                    else direct[c["id"]],
                    "pending": review[c["id"]],
                }
                for c, d in ordered
            ],
        }

    def version(self, row, action, op):
        self.db.execute(
            "INSERT INTO qa_versions VALUES (?,?,?,?,?,?,?)",
            (self.sid, row["id"], row["rev"], encode(row), action, op, now()),
        )

    def history(self, identifier):
        self.code(identifier)
        versions = self.rec.rows(
            """SELECT rev,data,stamp,action FROM qa_versions
                    WHERE space_id=? AND code_id=? ORDER BY rev DESC""",
            identifier,
        )
        for v in versions:
            v["snapshot"] = json.loads(v.pop("data"))
        return {"versions": versions}

    def fields(self, body, old=None):
        if old:
            body = {**old, **body}
        name = clean_name(body.get("name"))
        parent = body.get("parent_id") or None
        if parent:
            check(self.code(parent)["state"] in OPEN, INACTIVE)
        state = body.get("state", "draft")
        check(state in OPEN, "请将编码设为暂定或正式。")
        data = {field: string(body.get(field, ""), 2000) for field in RULES}
        other = self.db.execute(
            """SELECT id FROM qa_codes WHERE space_id=? AND
                            parent_id IS ? AND name_key=?""",
            (self.sid, parent, key(name)),
        ).fetchone()
        check(not other or old and other[0] == old["id"], DUPLICATE)
        return dict(
            name=name, name_key=key(name), parent_id=parent, state=state, **data
        )

    def create(self, body, op=None):
        check(isinstance(body, dict))
        row = dict(
            space_id=self.sid,
            id=uid(),
            **self.fields(body),
            merged_into=None,
            rev=1,
            rule_rev=1,
        )
        self.db.execute(
            """INSERT INTO qa_codes VALUES
            (:space_id,:id,:parent_id,:name,:name_key,:definition,:inclusion,:exclusion,:example,
             :state,:merged_into,:rev,:rule_rev)""",
            row,
        )
        self.version(row, "新建", op or uid())
        return row

    def mark(self, item_id, cid):
        row = self.db.execute(
            """SELECT * FROM qa_marks WHERE space_id=? AND item_id=? AND code_id=?""",
            (self.sid, item_id, cid),
        ).fetchone()
        return dict(row) if row else None

    def record(self, item_id, code, action, *, active, rule, proof, memo, op):
        if active:
            check(
                not self.rec.rows(
                    "SELECT 1 FROM qa_refi_codes WHERE space_id=? AND code_id=? AND codable=0",
                    code["id"],
                ),
                "这是导入的分组，只能用它的子码赋码。",
            )
        old = self.mark(item_id, code["id"])
        rev = old["rev"] + 1 if old else 1
        values = (self.sid, item_id, code["id"], rev, int(active), rule, proof, memo)
        self.db.execute(
            """INSERT INTO qa_marks VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(space_id,item_id,code_id) DO UPDATE SET
                rev=excluded.rev,active=excluded.active,checked_rule=excluded.checked_rule,
                proof_key=excluded.proof_key,memo=excluded.memo""",
            values,
        )
        self.db.execute(
            "INSERT INTO qa_changes VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (*values[:4], code["rev"], action, op, now(), *values[4:]),
        )

    def assign(self, item, payload, op=None, *, action="赋码"):
        check(isinstance(payload, dict))
        selected = payload.get("codes", [])
        new = payload.get("new")
        check(
            isinstance(selected, list) and (selected or new),
            "请勾选编码或填写新码名称。",
        )
        codes = [self.selected(s) for s in selected]
        op = op or uid()
        if new:
            codes.append(self.create(new, op))
        memo = string(payload.get("memo", ""), 4000)
        added = []
        for code in codes:
            check(code["state"] in OPEN, INACTIVE)
            old = self.mark(item["id"], code["id"])
            if old and old["active"]:
                continue  # A repeated selection must never approve an old decision or overwrite a note.
            self.record(
                item["id"],
                code,
                action,
                active=True,
                rule=code["rule_rev"],
                proof=proof_key(item),
                memo=memo,
                op=op,
            )
            added.append(code["id"])
        return added

    def change_mark(self, item, body):
        code = self.selected(body.get("code"))
        check(code["state"] in OPEN, INACTIVE)
        current = self.mark(item["id"], code["id"])
        check(
            current and current["active"] and current["rev"] == body.get("mark_rev"),
            STALE,
        )
        mode = body.get("mode")
        check(mode in ("withdraw", "confirm", "transfer"))
        op = uid()
        if mode == "confirm":
            memo = string(body.get("memo", current["memo"]), 4000)
            self.record(
                item["id"],
                code,
                "复核",
                active=True,
                rule=code["rule_rev"],
                proof=proof_key(item),
                memo=memo,
                op=op,
            )
        else:
            if mode == "transfer":
                target = self.selected(body.get("target"))
                check(
                    target["state"] in OPEN and target["id"] != code["id"],
                    "请选另一个可用编码。",
                )
                check(
                    self.assign(
                        item, {"codes": [target], "memo": current["memo"]}, op=op
                    ),
                    "这句已有目标编码。请先核对已有判断，再单独撤回原码。",
                )
            self.record(
                item["id"],
                code,
                "移出" if mode == "transfer" else "撤回",
                active=False,
                rule=current["checked_rule"],
                proof=current["proof_key"],
                memo=current["memo"],
                op=op,
            )

    def describe(self, items, *, history=False):
        found = {i["id"]: i for i in items}
        for item in items:
            item["marks"] = []
        # The list only needs identities and flags; a long code definition can
        # otherwise be repeated hundreds of times in a single response.
        detail = (
            ",m.memo,c.definition,c.inclusion,c.exclusion,c.example" if history else ""
        )
        rows = self.rec.rows(
            f"""SELECT m.item_id,m.code_id,m.rev,m.checked_rule,m.proof_key,
                       c.name,c.state,c.rev code_rev,c.rule_rev{detail}
                  FROM qa_marks m JOIN qa_codes c ON c.space_id=m.space_id AND c.id=m.code_id
                  WHERE m.space_id=? AND m.active=1 AND m.item_id IN (SELECT value FROM json_each(?))
                  ORDER BY c.name_key,c.id""",
            encode(list(found)),
        )
        for m in rows:
            item = found[m["item_id"]]
            m["source_changed"] = m["proof_key"] != proof_key(item)
            m["pending"] = m["checked_rule"] != m["rule_rev"] or m["source_changed"]
            item["marks"].append(m)
        if history:
            for i in items:
                i["changes"] = self.rec.rows(
                    """SELECT x.code_id,x.rev,x.code_rev,x.action,x.stamp,x.memo,
                    json_extract(v.data,'$.name') name,json_extract(v.data,'$.definition') definition
                    FROM qa_changes x JOIN qa_versions v ON x.space_id=v.space_id AND x.code_id=v.code_id
                    AND x.code_rev=v.rev WHERE x.space_id=? AND x.item_id=? ORDER BY x.rowid DESC""",
                    i["id"],
                )

    def plan(self, body):
        """Compute impact without changing data. The commit rechecks the space serial."""
        op = body.get("op")
        old = self.selected(body.get("code"))
        cid = old["id"]
        count = self.rec.one(
            "SELECT count(*) n FROM qa_marks WHERE space_id=? AND code_id=? AND active=1",
            cid,
        )["n"]
        result = {
            "op": op,
            "name": old["name"],
            "direct": count,
            "overlap": 0,
            "pending": 0,
            "undo": 0,
        }
        row = dict(old, rev=old["rev"] + 1)
        split = []
        if op in ("edit", "split"):
            check(old["state"] in OPEN, INACTIVE)
            if op == "edit":
                row.update(self.fields(body, old))
                check(
                    any(
                        row[k] != old[k] for k in ("parent_id", "name", "state", *RULES)
                    ),
                    "内容未改变。",
                )
                result.update(new_name=row["name"], parent_id=row["parent_id"])
            else:
                names = body.get("children")
                check(
                    isinstance(names, list) and len(names) >= 2,
                    "请至少填写两个不同的子码名称。",
                )
                split = [self.fields({"name": n, "parent_id": cid}) for n in names]
                check(len({s["name_key"] for s in split}) == len(split), DUPLICATE)
                result["children"] = [s["name"] for s in split]
            if split or any(row[k] != old[k] for k in RULES):
                row["rule_rev"] += 1
                result["pending"] = count
        elif op == "archive":
            check(old["state"] in OPEN, INACTIVE)
            row["state"] = "archived"
        elif op == "restore":
            check(old["state"] == "archived", "只有已停用的编码可以恢复。")
            row["state"] = self.previous(old)["state"]
        elif op == "merge":
            check(old["state"] in OPEN, INACTIVE)
            target = self.selected(body.get("target"))
            check(
                target["id"] != cid and target["state"] in OPEN,
                "请选择另一个可用编码。",
            )
            row.update(state="merged", merged_into=target["id"])
            overlap = self.rec.one(
                """SELECT count(*) n FROM qa_marks a JOIN qa_marks b
                     ON a.space_id=b.space_id AND b.item_id=a.item_id
                     WHERE a.space_id=? AND a.code_id=? AND b.code_id=? AND a.active=1 AND b.active=1""",
                cid,
                target["id"],
            )["n"]
            result.update(
                target=target["name"], overlap=overlap, pending=count - overlap
            )
        elif op == "unmerge":
            check(
                old["state"] == "merged" and old["merged_into"],
                "当前编码没有可撤销的合并。",
            )
            target = self.code(old["merged_into"])
            check(target["state"] in OPEN, "请先恢复目标码或撤销后一次合并。")
            row.update(state=self.previous(old)["state"], merged_into=None)
            inherited = self.inherited(old)
            result.update(
                target=target["name"], undo=sum(not m["alternate"] for m in inherited)
            )
        else:
            check(False, "未识别的码本操作，请刷新后再试。")
        tree([row if c["id"] == cid else c for c, _ in self.ordered()])
        return result, row, split

    def previous(self, code):
        return json.loads(
            self.rec.one(
                """SELECT data FROM qa_versions
                  WHERE space_id=? AND code_id=? AND rev=?""",
                code["id"],
                code["rev"] - 1,
            )["data"]
        )

    def inherited(self, code):
        # Undo only untouched additions from this merge. Pre-existing or later
        # independently reviewed decisions on the target code are never undone.
        # Rechecking the scan page is not a manual reassessment of the code.
        # If two sources were merged into the same target, the still-merged
        # source takes over the pending mark and supplies its own memo.
        return self.rec.rows(
            """SELECT m.*, (
                SELECT c.id FROM qa_codes c JOIN qa_marks src
                    ON (src.space_id,src.code_id)=(c.space_id,c.id)
                WHERE c.space_id=m.space_id AND c.merged_into=m.code_id
                  AND c.id<>v.code_id AND src.item_id=m.item_id AND src.active=1
                ORDER BY c.id LIMIT 1
            ) alternate FROM qa_marks m
            JOIN qa_changes x ON (x.space_id,x.item_id,x.code_id)=(m.space_id,m.item_id,m.code_id)
            JOIN qa_versions v ON x.space_id=v.space_id AND x.operation=v.operation
            WHERE v.space_id=? AND v.code_id=? AND v.rev=? AND m.active=1 AND x.action='合并待核'
              AND NOT EXISTS (SELECT 1 FROM qa_changes y
                  WHERE (y.space_id,y.item_id,y.code_id)=(x.space_id,x.item_id,x.code_id)
                    AND y.rev>x.rev AND y.action<>'出处变更')""",
            code["id"],
            code["rev"],
        )

    def commit(self, body, *, report=False):
        impact, row, children = self.plan(body)
        op = uid()
        self.db.execute(
            """UPDATE qa_codes SET name=:name,name_key=:name_key,parent_id=:parent_id,
            definition=:definition,inclusion=:inclusion,exclusion=:exclusion,example=:example,state=:state,
            rev=:rev,rule_rev=:rule_rev,merged_into=:merged_into WHERE id=:id AND space_id=:space_id""",
            row,
        )
        label = {
            "edit": "修改",
            "merge": "合并",
            "split": "拆分",
            "archive": "停用",
            "restore": "恢复",
            "unmerge": "撤销合并",
        }[impact["op"]]
        self.version(row, label, op)
        for child in children:
            self.create(child, op)
        if impact["op"] == "merge":
            target = self.code(row["merged_into"])
            for m in self.rec.rows(
                "SELECT * FROM qa_marks WHERE space_id=? AND code_id=? AND active=1",
                row["id"],
            ):
                existing = self.mark(m["item_id"], target["id"])
                if not existing or not existing["active"]:
                    self.record(
                        m["item_id"],
                        target,
                        "合并待核",
                        active=True,
                        rule=0,
                        proof=m["proof_key"],
                        memo=m["memo"],
                        op=op,
                    )
        elif impact["op"] == "unmerge":
            for m in self.inherited({**row, "rev": row["rev"] - 1}):
                if m["alternate"]:
                    other = self.mark(m["item_id"], m["alternate"])
                    origin = self.rec.one(
                        """SELECT operation FROM qa_versions
                        WHERE space_id=? AND code_id=? ORDER BY rev DESC LIMIT 1""",
                        m["alternate"],
                    )
                    self.record(
                        m["item_id"],
                        self.code(m["code_id"]),
                        "合并待核",
                        active=True,
                        rule=0,
                        proof=other["proof_key"],
                        memo=other["memo"],
                        op=origin["operation"],
                    )
                    continue
                self.record(
                    m["item_id"],
                    self.code(m["code_id"]),
                    "撤销合并",
                    active=False,
                    rule=m["checked_rule"],
                    proof=m["proof_key"],
                    memo=m["memo"],
                    op=op,
                )
        return impact if report else {"id": row["id"], "rev": row["rev"]}
