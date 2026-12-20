"""Versioned researcher diagrams. Links carry their own evidence and interpretation."""

from __future__ import annotations

import json
import re
from collections import defaultdict

from paper_rag.evidence_store import Records, check, encode, fingerprint, string
from paper_rag.qualitative import arguments
from paper_rag.qualitative.codes import OPEN, STALE, Book, clean_name, now, uid
from paper_rag.qualitative.process import current as processes
from paper_rag.qualitative.process import events, item_proofs, sequence
from paper_rag.qualitative.research import ids

RELATIONS = (
    "相关",
    "上下位",
    "组成",
    "相反",
    "竞争解释",
    "先于",
    "促成",
    "抑制",
    "必要条件",
    "调节",
    "反馈",
)
UNDIRECTED = ("相关", "相反", "竞争解释")
JUDGMENTS = ("待核假设", "有依据", "存在反例", "证据不足")
LABELS = {
    "code": "编码",
    "event": "事件",
    "argument": "研究判断",
    "contest": "候选解释",
    "term": "自拟概念",
}
CHANGED = "节点、关联记录或依据已变化，请重新核对后再保存。"
BAD = "请检查关系两端、方向和引用的原句。"


def nodes(rec):
    out = {}
    paths = {}
    for c, _ in Book(rec).ordered():
        k = c["id"]
        paths[k] = ((paths[c["parent_id"]] + " / ") if c["parent_id"] else "") + c[
            "name"
        ]
        if c["state"] in OPEN:
            out["code:" + k] = {
                "name": paths[k],
                "rev": c["rev"],
                "refs": [],
                "kind": "code",
            }
    procs = processes(rec)
    cases = {
        x["id"]
        for x in rec.rows("SELECT id FROM qa_cases WHERE space_id=? AND archived=0")
    }

    def event_proofs(roots):
        visited = set()
        stack = list(roots)
        proofs = {}
        while stack:
            k = stack.pop()
            if k in visited:
                continue
            visited.add(k)
            x = procs[k]
            if (
                x["archived"]
                or not set(x["cases"]) <= cases
                or any(procs[t]["rev"] != rev for t, rev in x["versions"].items())
            ):
                return None
            proofs.update(x["proofs"])
            stack.extend(events(x))
        return proofs

    for k, x in procs.items():
        if x["archived"] or not set(x["cases"]) <= cases:
            continue
        if x["kind"] == "event":
            bindings = event_proofs([k])
            if bindings is not None:
                out["event:" + k] = {
                    "name": x["title"],
                    "kind": "event",
                    "rev": x["rev"],
                    "refs": sorted(bindings),
                    "proofs": bindings,
                }
        else:
            for n, a in enumerate(x["alternatives"]):
                if any(procs[t]["rev"] != x["versions"][t] for t in a["events"]):
                    continue
                bindings = event_proofs(a["events"])
                if bindings is None:
                    continue
                bindings.update({e["id"]: x["proofs"][e["id"]] for e in a["evidence"]})
                out[f"contest:{k}:{n}"] = {
                    "name": a["title"],
                    "kind": "contest",
                    "rev": x["rev"],
                    "refs": sorted(bindings),
                    "proofs": bindings,
                }
    for k, r in arguments.current(rec).items():
        if r["archived"]:
            continue
        for n, p in enumerate(r["points"]):
            refs = sorted(x["id"] for x in p["refs"])
            out[f"argument:{k}:{n}"] = {
                "name": p["text"],
                "kind": "argument",
                "rev": r["rev"],
                "refs": refs,
                "proofs": {i: r["proofs"][i] for i in refs},
                "origin": r["origin"],
            }
    return out


def free(value):
    name = clean_name(value[5:])
    check(value == "term:" + name, BAD)
    return {"name": name, "kind": "term", "rev": 1, "refs": []}


def normalize(data):
    kind = data.get("kind")
    check(kind in ("concept", "mechanism"), BAD)
    title = string(data.get("title"), 160, required=True)
    edges = sequence(data.get("edges", []))
    check(edges, "请先添加一条关系。")
    seen = set()
    precedes = defaultdict(set)
    output = []
    for e in edges:
        a = string(e.get("left"), 180, required=True)
        b = string(e.get("right"), 180, required=True)
        role = e.get("relation")
        decision = e.get("decision", "待核假设")
        check(a != b and role in RELATIONS and decision in JUDGMENTS, BAD)
        for token in (a, b):
            if token.startswith("term:"):
                free(token)
            else:
                check(
                    re.fullmatch(
                        r"(?:(?:event|code):[0-9a-f]{32}|(?:contest|argument):[0-9a-f]{32}:\d+)",
                        token,
                    ),
                    BAD,
                )
        signature = (role, *sorted([a, b])) if role in UNDIRECTED else (role, a, b)
        check(signature not in seen, "这条关系已经存在，请把原句补在同一条关系上。")
        seen.add(signature)
        if role in ("先于", "上下位", "组成"):
            stack = [b]
            visited = set()
            while stack:
                k = stack.pop()
                if k in visited:
                    continue
                visited.add(k)
                check(
                    k != a,
                    "先后、上下位或组成关系不能自成循环。确有反馈时请单独标为反馈。",
                )
                stack.extend(precedes[role, k])
            precedes[role, a].add(b)
        explanation = string(e.get("why", ""), 3000)
        links = sequence(e.get("refs", []))
        ids([x.get("id") for x in links])
        check(all(x.get("role") in arguments.ROLES for x in links), BAD)
        roles = {x["role"] for x in links}
        if decision == "有依据":
            check(
                explanation
                and "支持" in roles
                and not roles.intersection({"直接反例", "可能反例", "待核"}),
                "请关联支持原句、填写解释，先处理反例与待核材料。",
            )
        if decision == "存在反例":
            check(
                explanation and "直接反例" in roles,
                "请关联直接反例并说明与该关系的冲突。",
            )
        output.append(
            {
                "left": a,
                "right": b,
                "relation": role,
                "decision": decision,
                "why": explanation,
                "scope": string(e.get("scope", ""), 1000),
                "refs": [
                    {
                        "id": x["id"],
                        "role": x["role"],
                        "reason": string(x.get("reason", ""), 1500),
                    }
                    for x in links
                ],
            }
        )
    return {"title": title, "kind": kind, "edges": output}


def ids_used(r):
    return {k for x in r["edges"] for k in (x["left"], x["right"])}


def refs(r):
    return {l["id"] for x in r["edges"] for l in x["refs"]}


def current(rec):
    return {
        r["id"]: arguments.unpack(r)
        for r in rec.rows("""SELECT * FROM qa_diagrams d WHERE space_id=? AND rev=(
        SELECT max(x.rev) FROM qa_diagrams x WHERE x.space_id=d.space_id AND x.id=d.id) ORDER BY stamp DESC""")
    }


def catalog(rec):
    return [
        {
            "id": k,
            "title": v["title"],
            "kind": v["kind"],
            "archived": v["archived"],
            "stamp": v["stamp"],
            "rev": v["rev"],
            "count": len(v["edges"]),
        }
        for k, v in current(rec).items()
    ]


class Binding:
    """Capture relationships under the DB lock, check files outside it on export."""

    def __init__(self, rec, diagram, available):
        self.r = diagram
        self.nodes = {}
        self.origins = []
        self.proofs = dict(diagram.get("proofs", {}))
        self.problem = ""
        for k in sorted(ids_used(diagram)):
            n = free(k) if k.startswith("term:") else available.get(k)
            if not n:
                self.problem = CHANGED
                continue
            self.nodes[k] = {"kind": n["kind"], "name": n["name"], "rev": n["rev"]}
            if n.get("origin"):
                self.origins.append(arguments.Origin(rec, n["origin"]))
            for ident, proof in n.get("proofs", {}).items():
                if self.proofs.setdefault(ident, proof) != proof:
                    self.problem = CHANGED
        if diagram.get("nodes", self.nodes) != self.nodes:
            self.problem = CHANGED
        if item_proofs(rec, self.proofs) != self.proofs:
            self.problem = CHANGED

    def changed(self, api, project):
        return self.problem or next(
            (err for o in self.origins if (err := o.verify(api, project))), ""
        )

    def verify(self, api, rec):
        reason = self.changed(api, rec.project)
        return reason or (
            CHANGED if arguments.check_bindings(api, rec, self.proofs) else ""
        )


def store(rec, k, rev, archived, data):
    rec.db.execute(
        "INSERT INTO qa_diagrams VALUES(?,?,?,?,?,?,?)",
        (rec.sid, k, rev, int(archived), encode(data), now(), fingerprint(data)),
    )
    rec.db.execute(
        "DELETE FROM qa_diagram_items WHERE space_id=? AND map_id=?", (rec.sid, k)
    )
    rec.db.executemany(
        "INSERT INTO qa_diagram_items VALUES(?,?,?,?)",
        [(rec.sid, k, rev, i) for i in item_proofs(rec, refs(data))],
    )
    rec.touch()
    return {"id": k, "rev": rev}


def handle(api, action, body):
    st = api.store
    db = st._conn
    with st._lock, db:
        if action in ("save", "archive"):
            db.execute("BEGIN IMMEDIATE")
        rec = Records(db, api.engine.config, body)
        check(rec.serial == body.get("serial"), STALE)
        if action == "list":
            return {
                "diagrams": catalog(rec),
                "nodes": {
                    k: {f: x[f] for f in ("kind", "name", "refs", "rev")}
                    for k, x in nodes(rec).items()
                },
                "roles": RELATIONS,
                "decisions": JUDGMENTS,
                "types": LABELS,
                "undirected": UNDIRECTED,
            }
        old = None
        if body.get("id"):
            old = current(rec).get(string(body["id"], 32))
            check(old, STALE)
        if action == "history":
            check(old, STALE)
            return {
                "versions": [
                    arguments.unpack(r)
                    for r in rec.rows(
                        "SELECT * FROM qa_diagrams WHERE space_id=? AND id=? ORDER BY rev DESC",
                        old["id"],
                    )
                ]
            }
        if action == "detail":
            check(old, STALE)
            old["issue"] = Binding(rec, old, nodes(rec)).verify(api, rec)
            return old
        check(
            body.get("confirmed") is True
            and (not old or old["rev"] == body.get("rev")),
            STALE,
        )
        if action == "archive":
            check(old, STALE)
            return store(
                rec,
                old["id"],
                old["rev"] + 1,
                not old["archived"],
                {k: old[k] for k in ("title", "kind", "edges", "nodes", "proofs")},
            )
        check(action == "save" and (not old or not old["archived"]), STALE)
        r = normalize(body)
        r["proofs"] = item_proofs(rec, refs(r))
        check(r["proofs"].keys() == refs(r), CHANGED)
        available = nodes(rec)
        binding = Binding(rec, r, available)
        check(not binding.verify(api, rec), CHANGED)
        r["nodes"] = binding.nodes
        if old and Binding(rec, old, available).verify(api, rec):
            check(
                body.get("reviewed") is True, "旧图的依据已变，请逐条检查并确认新版。"
            )
        return store(
            rec, old["id"] if old else uid(), old["rev"] + 1 if old else 1, False, r
        )


def validate(db):
    for (sid,) in db.execute("SELECT id FROM evidence_spaces"):
        latest = {}
        for row in db.execute(
            "SELECT * FROM qa_diagrams WHERE space_id=? ORDER BY id,rev", (sid,)
        ):
            k = row["id"]
            ids([k])
            r = json.loads(row["record"])
            check(
                row["digest"] == fingerprint(r)
                and row["rev"] == latest.get(k, {}).get("rev", 0) + 1
            )
            check(r == dict(**normalize(r), nodes=r["nodes"], proofs=r["proofs"]))
            check(refs(r) == r["proofs"].keys() and ids_used(r) == r["nodes"].keys())
            check(all(re.fullmatch("[a-f0-9]{64}", x) for x in r["proofs"].values()))
            for token, node in r["nodes"].items():
                check(
                    node["kind"] == token.split(":")[0]
                    and type(node["rev"]) is int
                    and node["rev"] > 0
                )
                string(node["name"], 1200, required=True)
                if token.startswith("term:"):
                    check(free(token)["name"] == node["name"])
                else:
                    kind, ident, *_ = token.split(":")
                    table = {
                        "code": "qa_versions",
                        "event": "qa_process",
                        "contest": "qa_process",
                        "argument": "qa_arguments",
                    }[kind]
                    field = "code_id" if kind == "code" else "id"
                    check(
                        db.execute(
                            f"SELECT 1 FROM {table} WHERE space_id=? AND {field}=? AND rev=?",
                            (sid, ident, node["rev"]),
                        ).fetchone()
                    )
            latest[k] = arguments.unpack(row)
        items = {
            r[0]
            for r in db.execute(
                "SELECT id FROM evidence_items WHERE space_id=?", (sid,)
            )
        }
        for k, d in latest.items():
            links = {
                tuple(r)
                for r in db.execute(
                    "SELECT item_id,rev FROM qa_diagram_items WHERE space_id=? AND map_id=?",
                    (sid, k),
                )
            }
            check(links == {(i, d["rev"]) for i in refs(d) & items})
