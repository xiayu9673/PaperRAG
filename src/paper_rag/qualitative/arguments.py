"""Versioned, local assertions with explicit human judgments and source bindings."""

from __future__ import annotations

import json
import re

from paper_rag.evidence_resolver import Resolver
from paper_rag.evidence_store import Records, check, encode, fingerprint, string
from paper_rag.qualitative.codes import STALE, key, now, proof_key, uid
from paper_rag.qualitative.comparison import Matrix, conditions, summary_basis
from paper_rag.qualitative.process import item_proofs, sequence
from paper_rag.qualitative.research import ids

ROLES = ("支持", "直接反例", "可能反例", "限定", "可并存", "待核")
DECISIONS = ("待核对", "支持", "有条件支持", "存在反例", "证据不足", "需补证")
CHANGED = "原句或上游记录已变化。请重新读取依据，核实后再保存。"
MISSING = "这条依据已被删除或不在当前项目，请重新选择。"


def normalize(body):
    title = string(body.get("title"), 300, required=True)
    points = sequence(body.get("points"))
    check(points, "请写下至少一项可以核对的判断。")
    output = []
    seen = set()
    for point in points:
        text = string(point.get("text"), 1200, required=True)
        scope = string(point.get("scope", ""), 1000)
        verdict = point.get("decision", "待核对")
        check(verdict in DECISIONS)
        check(
            (key(text), key(scope)) not in seen,
            "有相同的判断，请合并依据或注明不同的适用范围。",
        )
        seen.add((key(text), key(scope)))
        gap = string(point.get("gap", ""), 2000)
        why = string(point.get("why", ""), 3000)
        refs = sequence(point.get("refs", []))
        ids([x.get("id") for x in refs])
        evidence = []
        for x in refs:
            check(x.get("role") in ROLES, "请选择原句对本项判断的作用。")
            evidence.append(
                {
                    "id": x["id"],
                    "role": x["role"],
                    "reason": string(x.get("reason", ""), 1500),
                }
            )
        roles = {x["role"] for x in evidence}
        if verdict in ("支持", "有条件支持"):
            check(
                "支持" in roles,
                "请先为这项判断关联支持原句。没有证据时可选「需补证」。",
            )
            check("直接反例" not in roles, "还有直接反例，请先收窄判断范围或保留反例。")
            check(
                not roles.intersection({"待核", "可能反例"}),
                "还有待核或可能的反例，请先核对或改选「需补证」。",
            )
            check(
                verdict != "支持" or "限定" not in roles,
                "存在限定条件，请注明适用范围并选择「有条件支持」。",
            )
        if verdict == "有条件支持":
            check(scope, "请写明有条件支持的适用范围。")
        if verdict == "存在反例":
            check("直接反例" in roles, "请标明哪条原句能直接反驳该判断。")
        if verdict == "需补证":
            check(gap, "请说明还缺少什么材料。")
        if verdict in ("支持", "有条件支持", "存在反例"):
            check(why, "请写明原句与这项判断之间的联系。")
        output.append(
            {
                "text": text,
                "scope": scope,
                "decision": verdict,
                "why": why,
                "gap": gap,
                "refs": evidence,
            }
        )
    return {"title": title, "points": output}


def refs(r):
    return {x["id"] for p in r["points"] for x in p["refs"]}


def origin(value):
    if not value:
        return {}
    check(isinstance(value, dict))
    kind = value.get("kind")
    if kind == "cell":
        ids([value.get("case_id")])
        ids([value.get("code_id")])
        check(re.fullmatch(r"[a-f0-9]{64}", string(value.get("basis"), 64)))
        return {
            "kind": kind,
            "case_id": value["case_id"],
            "code_id": value["code_id"],
            "basis": value["basis"],
            "filters": conditions(value.get("filters", {})),
        }
    check(kind in ("note", "contest", "topic"))
    ids([value.get("id")])
    check(type(value.get("rev")) is int and value["rev"] > 0)
    return {"kind": kind, "id": value["id"], "rev": value["rev"]}


def unpack(row):
    return dict(
        **json.loads(row["record"]),
        id=row["id"],
        rev=row["rev"],
        stamp=row["stamp"],
        archived=bool(row["archived"]),
    )


def current(rec):
    return {
        x["id"]: unpack(x)
        for x in rec.rows("""SELECT a.* FROM qa_arguments a WHERE a.space_id=? AND a.rev=(
      SELECT max(z.rev) FROM qa_arguments z WHERE z.space_id=a.space_id AND z.id=a.id) ORDER BY a.stamp DESC,a.id""")
    }


def catalog(rec):
    return [
        {
            "id": k,
            "title": r["title"],
            "stamp": r["stamp"],
            "rev": r["rev"],
            "archived": r["archived"],
            "count": len(r["points"]),
            "open": sum(
                p["decision"] in ("需补证", "待核对", "证据不足") for p in r["points"]
            ),
        }
        for k, r in current(rec).items()
    ]


class Origin:
    """Freeze the upstream version. Do not silently rebind a saved argument."""

    def __init__(self, rec, src):
        self.src = src
        self.matrix = None
        self.problem = ""
        if not src:
            return
        kind = src["kind"]
        if kind == "cell":
            try:
                self.matrix = Matrix(
                    rec,
                    {
                        "cases": [src["case_id"]],
                        "columns": [src["code_id"]],
                        "filters": src["filters"],
                    },
                )
            except ValueError:
                self.problem = "原矩阵的条件或编码已变化"
        else:
            sql = {
                "note": "SELECT rev,archived FROM qa_notes WHERE space_id=? AND id=?",
                "contest": "SELECT rev,archived FROM qa_process WHERE space_id=? AND id=? AND kind='contest' ORDER BY rev DESC LIMIT 1",
                "topic": "SELECT rev,0 archived FROM evidence_topics WHERE space_id=? AND id=?",
            }[kind]
            rows = rec.rows(sql, src["id"])
            if not rows or rows[0]["archived"] or rows[0]["rev"] != src["rev"]:
                self.problem = "关联的备忘、论点或解释已变化"

    def verify(self, api, project):
        if self.matrix:
            try:
                summary_basis(self.matrix.run(api, project), self.src)
            except (OSError, ValueError):
                return "原矩阵的依据已变化"
        return self.problem


def check_sources(api, rec, record):
    return check_bindings(api, rec, record["proofs"])


def check_bindings(api, rec, proofs):
    resolver = Resolver(api.engine, api.review, rec.project)
    invalid = {}
    for k in proofs:
        try:
            item = rec.item(k)
            info = resolver.resolve(item)
            if not info["valid"]:
                invalid[k] = info["reason"]
            elif proof_key(item) != proofs.get(k):
                invalid[k] = "版本或影印页已变"
        except (OSError, ValueError, KeyError):
            invalid[k] = MISSING
    resolver.verify()
    return invalid


def write(api, rec, body, archive):
    old = None
    if body.get("id"):
        old = current(rec).get(string(body["id"], 32))
        check(old and old["rev"] == body.get("rev"), STALE)
    k = old["id"] if old else uid()
    rev = old["rev"] + 1 if old else 1
    if archive:
        check(old and body.get("confirmed") is True, STALE)
        record = {key: old[key] for key in ("title", "points", "origin", "proofs")}
        archived = not old["archived"]
    else:
        check(not old or not old["archived"], STALE)
        archived = False
        record = normalize(body)
        src = origin(body.get("origin"))
        check(not Origin(rec, src).verify(api, rec.project), CHANGED)
        keys = refs(record)
        proofs = item_proofs(rec, keys)
        check(proofs.keys() == keys, MISSING)
        record.update(origin=src, proofs=proofs)
        check(not check_sources(api, rec, record), CHANGED)
        if any(x["decision"] != "待核对" for x in record["points"]):
            check(body.get("confirmed") is True, "请确认已经对照原句，判断由你作出。")
        if old and (
            old["origin"] != src
            or any(old["proofs"].get(i, v) != v for i, v in proofs.items())
        ):
            check(body.get("reviewed") is True, "依据发生变化，请重新核对并确认。")
    rec.db.execute(
        "INSERT INTO qa_arguments VALUES(?,?,?,?,?,?,?)",
        (rec.sid, k, rev, int(archived), now(), encode(record), fingerprint(record)),
    )
    rec.db.execute(
        "DELETE FROM qa_argument_items WHERE space_id=? AND argument=?", (rec.sid, k)
    )
    rec.db.executemany(
        "INSERT INTO qa_argument_items VALUES(?,?,?,?)",
        [(rec.sid, k, rev, i) for i in item_proofs(rec, refs(record))],
    )
    rec.touch()
    return {"id": k, "rev": rev}


def handle(api, action, body):
    store = api.store
    db = store._conn
    with store._lock, db:
        if action in ("save", "archive"):
            db.execute("BEGIN IMMEDIATE")
        rec = Records(db, api.engine.config, body)
        check(rec.serial == body.get("serial"), STALE)
        if action in ("save", "archive"):
            return write(api, rec, body, action == "archive")
        if action == "list":
            return {"arguments": catalog(rec)}
        rows = rec.rows(
            "SELECT * FROM qa_arguments WHERE space_id=? AND id=? ORDER BY rev DESC",
            string(body.get("id"), 32),
        )
        check(rows, MISSING)
        if action == "history":
            return {"versions": [unpack(x) for x in rows]}
        check(action == "detail")
        r = unpack(rows[0])
        r["issues"] = check_sources(api, rec, r)
        r["upstream"] = Origin(rec, r["origin"]).verify(api, rec.project)
        return r


def validate(db):
    for (sid,) in db.execute("SELECT id FROM evidence_spaces"):
        known = {
            x[0]
            for x in db.execute(
                "SELECT id FROM evidence_items WHERE space_id=?", (sid,)
            )
        }
        latest = {}
        for row in db.execute(
            "SELECT * FROM qa_arguments WHERE space_id=? ORDER BY id,rev", (sid,)
        ):
            ident = row["id"]
            ids([ident])
            item = json.loads(row["record"])
            check(
                fingerprint(item) == row["digest"]
                and row["rev"] == latest.get(ident, {}).get("rev", 0) + 1
            )
            check(
                item
                == dict(
                    **normalize(item),
                    origin=origin(item["origin"]),
                    proofs=item["proofs"],
                )
            )
            check(
                refs(item) == item["proofs"].keys()
                and all(
                    re.fullmatch("[0-9a-f]{64}", v) for v in item["proofs"].values()
                )
            )
            latest[ident] = unpack(row)
        for ident, r in latest.items():
            actual = {
                tuple(row)
                for row in db.execute(
                    "SELECT item_id,rev FROM qa_argument_items WHERE space_id=? AND argument=?",
                    (sid, ident),
                )
            }
            check(actual == {(i, r["rev"]) for i in refs(r) & known})
