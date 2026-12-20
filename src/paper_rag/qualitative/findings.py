"""Freeze a reviewed result, not a copy of the original documents."""

from __future__ import annotations

import json
import re
from collections import defaultdict

from starlette.responses import Response

from paper_rag.evidence_resolver import Resolver
from paper_rag.evidence_store import Records, check, encode, fingerprint, string
from paper_rag.indexer import source_stamp
from paper_rag.platform_utils import check_unlinked
from paper_rag.qualitative import arguments, diagrams
from paper_rag.qualitative.codes import STALE, now, proof_key, uid
from paper_rag.qualitative.comparison import RANGES, Matrix, conditions, required
from paper_rag.qualitative.process import MISSING, chronology, current, events, excerpts
from paper_rag.qualitative.research import Research, ids

CHANGED = "分析范围或依据已变化，文件未生成。请重新预览并核对。"
LAYOUTS = ("案例", "编码", "论点")
UNITS = {
    "items": "摘录数",
    "sources": "资料数",
    "marks": "赋码次数",
    "presence": "有无",
    "summary": "格内概括",
}


def settings(body):
    check(isinstance(body, dict))
    out = {}
    for field in ("names", "quotes", "summaries", "matrix"):
        out[field] = body.get(field, False)
        check(type(out[field]) is bool)
    out["process"] = sorted(ids(body.get("process", [])))
    out["notes"] = sorted(ids(body.get("notes", [])))
    if body.get("diagrams"):
        out["diagrams"] = sorted(ids(body["diagrams"]))
    if body.get("arguments"):
        out["arguments"] = sorted(ids(body["arguments"]))
    check(
        out.get("diagrams")
        or out.get("arguments")
        or out["matrix"]
        or out["process"]
        or out["notes"],
        "请至少选择一种分析内容。",
    )
    query = body.get("query", {}) if out["matrix"] else {}
    check(isinstance(query, dict))
    out["query"] = {
        "filters": conditions(query.get("filters", {})),
        "cases": ids(query.get("cases", [])),
        "columns": ids(query.get("columns", [])),
    }
    out["layout"] = body.get("layout", "案例")
    out["unit"] = body.get("unit", "items")
    check(
        out["layout"] in LAYOUTS
        and isinstance(out["unit"], str)
        and out["unit"] in UNITS
    )
    check(
        not out["matrix"] or out["unit"] != "summary" or out["summaries"],
        "请选择附上格内概括，或改用其他统计口径。",
    )
    return out


def count_text(n):
    return f"{n['items']} 条摘录 · {n['sources']} 份资料 · {n['marks']} 次赋码"


def when(r):
    value = r["start"] + (" 至 " + r["end"] if r["end"] else "")
    return " · ".join(x for x in (value, r["when"]) if x) or "时间未定"


def ref(k):
    return "E-" + k[:12].upper()


def describe(m, paths, show_names):
    f = m.filters
    vals = [
        {"prefer": "确认稿优先", "original": "原始转录", "confirmed": "确认稿"}[
            f["edition"]
        ],
        "只计直接赋码" if f["direct"] else "含子码",
        "只计正式码" if f["formal"] else "含暂定码",
        f["relation"],
        f["role"],
    ]
    if f["topic"]:
        vals.append("论点 " + m.topics[f["topic"]]["title"])
    if f["intersect"]:
        vals.append(
            RANGES[f.get("range", "item")]
            + "还含 "
            + "、".join(paths[k] for k in required(f))
        )
    if f.get("search"):
        s = f["search"]
        if s["interview"]:
            vals.append("只查访谈转录")
        if s["nature"]:
            vals.append(s["nature"])
        if s["complete"]:
            vals.append("仅人工登记通读的版本")
        if s["phrase"]:
            vals.append(
                "主列原句含「" + s["phrase"] + "」"
                if show_names
                else "已按原句文字筛选，内容隐去"
            )
        if s["denial"]:
            vals.append("按研究者指定的明确否认编码查找")
        if s["without"]:
            vals.append(
                RANGES[s["absence"]]
                + "未赋以下编码（不能推断否认）　"
                + "、".join(paths[k] for k in s["without"])
            )
    if show_names:
        vals.extend([f["kind"], f["period"]])
        vals.extend(
            a["name"] + "=" + (a["value"] or "未知") + " " + a["period"]
            for a in f["attributes"]
        )
    elif f["kind"] or f["period"] or f["attributes"]:
        vals.append("已按案例属性筛选，取值隐去")
    return " · ".join(filter(None, vals))


class Plan:
    """Take the relational snapshot under the store lock. Read files outside it."""

    def __init__(self, rec, options, title, stamp):
        self.opts = options
        self.project = rec.project
        self.records = current(rec)
        self.cases = {
            c["id"]: c
            for c in rec.rows(
                "SELECT id,name,archived,rev FROM qa_cases WHERE space_id=?"
            )
        }
        self.aliases = {}
        self.selected = options["process"]
        check(all(k in self.records for k in self.selected), MISSING)
        self.notes = (
            {n["id"]: n for n in Research(rec).records("note")}
            if options["notes"] or options["summaries"]
            else {}
        )
        check(
            all(
                k in self.notes and not self.notes[k]["cell"] for k in options["notes"]
            ),
            MISSING,
        )
        self.matrix = Matrix(rec, options["query"]) if options["matrix"] else None
        self.events = set()
        queue = self.selected.copy()
        selected = set()
        while queue:
            k = queue.pop()
            if k in self.events:
                continue
            self.events.add(k)
            record = self.records[k]
            selected.update(excerpts(record))
            queue.extend(events(record))
        for k in options["notes"]:
            selected.update(self.notes[k]["items"])
        self.diagrams = []
        if options.get("diagrams"):
            maps = diagrams.current(rec)
            available = diagrams.nodes(rec)
            for k in options["diagrams"]:
                check(k in maps, MISSING)
                book = diagrams.Binding(rec, maps[k], available)
                selected.update(book.proofs)
                self.diagrams.append(book)
        self.arguments = []
        if options.get("arguments"):
            records = arguments.current(rec)
            for k in options["arguments"]:
                check(k in records, MISSING)
                r = records[k]
                self.arguments.append((r, arguments.Origin(rec, r["origin"])))
                selected.update(arguments.refs(r))
        self.items = {}
        if self.matrix:
            self.items.update(self.matrix.items)
        for x in rec.rows(
            """SELECT i.*,s.kb,s.relative_path FROM evidence_items i
              JOIN evidence_sources s ON (s.space_id,s.id)=(i.space_id,i.source_id)
              WHERE i.space_id=? AND i.id IN (SELECT value FROM json_each(?))""",
            encode(sorted(selected - self.items.keys())),
        ):
            x["selector"] = json.loads(x.pop("selector_json"))
            self.items[x["id"]] = x
        self.extra = selected
        self.files = {}
        self.checked = {}
        self.reasons = {}
        self.rows = []
        self.skipped = []
        self.report = {
            "title": title,
            "stamp": stamp,
            "layout": options["layout"],
            "unit": UNITS[options["unit"]],
            "names": options["names"],
            "quotes": options["quotes"],
            "summaries": options["summaries"],
            "notes": bool(options["notes"]),
            "rows": self.rows,
            "skipped": self.skipped,
        }
        self.versions = {}

    def names(self, cases):
        if self.opts["names"]:
            return "、".join(self.cases[k]["name"] for k in cases)
        for k in cases:
            if k not in self.aliases:
                self.aliases[k] = f"案例 {len(self.aliases) + 1:02d}"
        return "、".join(self.aliases[k] for k in cases)

    def row(self, section, title, body="", refs=(), **detail):
        self.rows.append(
            dict(section=section, title=title, body=body, refs=sorted(refs), **detail)
        )

    def skip(self, label, reason):
        self.skipped.append({"label": label, "reason": reason})

    def register(self, x, proof):
        k = x["id"]
        if not proof["valid"]:
            self.reasons[k] = proof["reason"]
            return
        self.checked[k] = {
            "ref": ref(k),
            "source": "资料 " + x["source_id"][:12].upper(),
            "location": proof["location"],
            "edition": proof["label"],
            "version": x["source_rev"][:12],
            "binding": proof_key(x),
            "rev": x["rev"],
        }

    def verify(self):
        try:
            for (root, path), stamp in self.files.items():
                check(source_stamp(check_unlinked(path, root).stat()) == stamp, CHANGED)
        except OSError:
            check(False, CHANGED)

    def matrix_rows(self, api):
        m = self.matrix
        data = m.run(api, self.project)
        self.files.update(m.files)
        paths = {}
        for k, c in m.codes.items():
            paths[k] = (paths[c["parent_id"]] + " / " if c["parent_id"] else "") + c[
                "name"
            ]
        for k, p in m.locations.items():
            self.register(self.items[k], p)
        counts = data["counts"]
        self.report["matrix"] = {
            "counts": counts,
            "matched": data["matched"],
            "total": len(data["rows"]),
            "examined": data["examined"],
            "excluded": data["excluded"],
            "unassigned": data["unassigned"],
            "columns": [paths[k] for k in data["columns"]],
            "criteria": describe(m, paths, self.opts["names"]),
            "case_totals": [],
            "totals": [data["totals"][k] for k in data["columns"]],
        }
        relevant = set(data["columns"])
        contributions = []
        blocked = set()
        for row in data["rows"]:
            case = row["case_id"]
            label = self.names([case])
            self.report["matrix"]["case_totals"].append(
                {"case": label, "counts": row["counts"]}
            )
            self.versions["case/" + case] = self.cases[case]["rev"]
            for cell in row["cells"]:
                col = cell["code_id"]
                ck = cell["key"]
                self.versions["cell/" + ck] = cell["basis"]
                links = cell["evidence"]
                desc = cell["empty"]
                if self.opts["summaries"] and cell["summary"]:
                    note = self.notes[cell["summary"]]
                    if cell["outdated"] or not links:
                        self.skip(
                            label + " · " + paths[col], "概括的依据变化，已略去旧概括"
                        )
                    else:
                        desc = note["body"]
                        self.versions["note/" + note["id"]] = note["rev"]
                self.row(
                    "证据矩阵",
                    label + " · " + paths[col],
                    desc,
                    [v["id"] for v in links],
                    case=label,
                    code=paths[col],
                    counts=cell["counts"],
                )
                if cell["witnesses"]:
                    others = cell["witnesses"]
                    relevant.update(k for x in others for k in x["codes"])
                    self.row(
                        "交集依据",
                        label + " · " + paths[col],
                        "条件侧原句，不重复计入列合计。",
                        [x["id"] for x in others],
                        case=label,
                        code=paths[col],
                    )
                for b in cell["blocked"]:
                    blocked.add((b["id"], b["reason"]))
                for v in links:
                    k = v["id"]
                    relevant.update(v["codes"])
                    if v["pending"]:
                        blocked.add((k, "有待复核的赋码未计入"))
                    for cid in v["codes"]:
                        # Rows describe membership, not additional counting units.
                        topics = tuple(
                            m.topics[u["topic_id"]]["title"] + "（" + u["role"] + "）"
                            for u in v["roles"]
                        )
                        contributions.append((case, cid, k, v["relation"], topics))
        for k, reason in sorted(blocked):
            self.skip(ref(k), reason)
        group = self.opts["layout"]

        def order(x):
            case, cid, k, _, topics = x
            section = {
                "案例": self.names([case]),
                "编码": paths[cid],
                "论点": topics or ("未关联论点",),
            }[group]
            item = self.items[k]
            return (
                section,
                item["source_id"],
                item["selector"]["unit"],
                item["selector"]["start"],
                cid,
            )

        for case, cid, k, relation, topics in sorted(set(contributions), key=order):
            label = self.names([case])
            topic = "、".join(topics) or "未关联论点"
            self.row(
                "赋码依据",
                {"案例": label, "编码": paths[cid], "论点": topic}[group],
                relation,
                [k],
                case=label,
                code=paths[cid],
                topic=topic,
                assignment=ref(k) + "/" + cid[:12],
            )
        for cid in sorted(relevant, key=lambda c: paths[c]):
            c = m.codes[cid]
            self.versions["code/" + cid] = c["rev"]
            self.row(
                "码本",
                paths[cid],
                " · ".join(
                    filter(
                        None,
                        [
                            "正式" if c["state"] == "active" else "暂定",
                            f"第 {c['rev']} 版",
                            c["definition"],
                            "纳入 " + c["inclusion"] if c["inclusion"] else "",
                            "排除 " + c["exclusion"] if c["exclusion"] else "",
                        ],
                    )
                ),
            )

    def check_extra(self, api):
        groups = defaultdict(list)
        for k in sorted(self.extra):
            if k not in self.items:
                self.reasons[k] = "关联摘录已删除"
            elif k not in self.checked and k not in self.reasons:
                groups[self.items[k]["source_id"]].append(k)
        for keys in groups.values():
            resolver = Resolver(api.engine, api.review, self.project)
            for k in keys:
                self.register(self.items[k], resolver.resolve(self.items[k]))
            for src in resolver.sources.values():
                for path, stamp in src.files.items():
                    check(
                        self.files.setdefault((src.root, path), stamp) == stamp, CHANGED
                    )

    def process_rows(self):
        invalid = {}
        for k in self.events:
            r = self.records[k]
            if r["archived"] or any(self.cases[x]["archived"] for x in r["cases"]):
                invalid[k] = "记录或关联案例已归档"
            for i in sorted(excerpts(r)):
                if i in self.reasons:
                    invalid[k] = self.reasons[i]
                elif self.checked[i]["binding"] != r["proofs"][i]:
                    invalid[k] = "影印页依据变化，请重新核对"
            if any(self.records[j]["rev"] != r["versions"][j] for j in events(r)):
                invalid[k] = "关联事件有了新版本，请重新核对"
        # A withdrawn account also invalidates dependent explanatory claims.
        while True:
            changed = {
                k: "前置或关联事件的依据待核"
                for k in self.events
                if k not in invalid and events(self.records[k]) & invalid.keys()
            }
            if not changed:
                break
            invalid.update(changed)

        def sort_key(k):
            r = self.records[k]
            return (
                r["kind"] != "event",
                (chronology(r)["first"] or 10**9) if r["kind"] == "event" else 0,
                k,
            )

        for k in sorted(self.selected, key=sort_key):
            r = self.records[k]
            if k in invalid:
                self.skip(r["title"], invalid[k])
                continue
            self.versions["process/" + k] = r["rev"]
            label = self.names(r["cases"])
            title = r["title"]
            if r["kind"] == "event":
                time = chronology(r)
                prefix = "时间有分歧 · " if time["conflict"] else ""
                prior = "、".join(self.records[x]["title"] for x in r["after"])
                self.row(
                    "事件时间线",
                    title,
                    " · ".join(
                        filter(
                            None,
                            [
                                prefix + time["label"],
                                r["when"],
                                r["actors"],
                                r["place"],
                                "前置事件 " + prior if prior else "",
                                r["judgment"],
                            ],
                        )
                    ),
                    case=label,
                )
                for c in r["claims"]:
                    self.row(
                        "事件说法",
                        title,
                        " · ".join(filter(None, [when(c), c["remark"]])),
                        [c["id"]],
                        case=label,
                    )
            else:
                self.row("竞争性解释", title, r["judgment"], case=label)
                for a in r["alternatives"]:
                    parts = [
                        a["decision"],
                        a["mechanism"],
                        "预期迹象　" + a["prediction"] if a["prediction"] else "",
                        "待补证据　" + a["gap"] if a["gap"] else "",
                    ]
                    for event in a["events"]:
                        parts.append("关联事件　" + self.records[event]["title"])
                    self.row(
                        "候选解释",
                        a["title"],
                        "\n".join(filter(None, parts)),
                        case=label,
                        topic=title,
                        refs={
                            c["id"]
                            for event in a["events"]
                            if event in self.selected
                            for c in self.records[event]["claims"]
                        },
                    )
                    for x in a["evidence"]:
                        self.row(
                            "解释依据",
                            a["title"],
                            x["reason"],
                            [x["id"]],
                            case=label,
                            topic=title,
                            role=x["role"],
                        )
        for k in self.opts["notes"]:
            n = self.notes[k]
            if (
                n["archived"]
                or n["missing"]
                or any(self.cases[i]["archived"] for i in n["cases"])
                or any(i in self.reasons for i in n["items"])
            ):
                self.skip(n["title"], "关联材料或备忘待核")
                continue
            self.versions["note/" + k] = n["rev"]
            self.row(
                "研究备忘",
                n["title"],
                n["body"],
                n["items"],
                case=self.names(n["cases"]),
                role=n["kind"],
            )

    def argument_rows(self, api):
        for record, upstream in self.arguments:
            reason = upstream.verify(api, self.project)
            if upstream.matrix:
                self.files.update(getattr(upstream.matrix, "files", {}))
            if record["archived"] or reason:
                self.skip(record["title"], reason or "研究论证已归档")
                continue
            self.versions["argument/" + record["id"]] = record["rev"]
            for p in record["points"]:
                linked = [x["id"] for x in p["refs"]]
                if any(
                    self.checked.get(k, {}).get("binding") != record["proofs"][k]
                    for k in linked
                ):
                    self.skip(p["text"], "论证依据已失效，请重新核对")
                    continue
                title = record["title"] + " · " + p["text"]
                content = [p["decision"]]
                for field, caption in (
                    ("scope", "适用范围"),
                    ("why", "核验理由"),
                    ("gap", "待补证据"),
                ):
                    if p[field]:
                        content.append(caption + "　" + p[field])
                self.row(
                    "研究论证", title, "\n".join(content), linked, topic=record["title"]
                )
                for link in p["refs"]:
                    self.row(
                        "论证依据",
                        p["text"],
                        link["reason"],
                        [link["id"]],
                        role=link["role"],
                        topic=record["title"],
                    )

    def diagram_rows(self, api):
        for binding in self.diagrams:
            r = binding.r
            reason = binding.changed(api, self.project)
            for origin in binding.origins:
                if origin.matrix:
                    self.files.update(getattr(origin.matrix, "files", {}))
            if (
                r["archived"]
                or reason
                or any(
                    self.checked.get(k, {}).get("binding") != v
                    for k, v in binding.proofs.items()
                )
            ):
                self.skip(r["title"], "关系或原句依据待核，已略去整张图")
                continue
            self.versions["diagram/" + r["id"]] = r["rev"]
            self.row(
                "机制图" if r["kind"] == "mechanism" else "概念关系",
                r["title"],
                "第 "
                + str(r["rev"])
                + " 版。箭头表示研究者提出的方向，不能单凭共现或先后推断因果。",
            )
            for e in r["edges"]:
                joint = " — " if e["relation"] in diagrams.UNDIRECTED else " → "
                title = (
                    r["nodes"][e["left"]]["name"]
                    + " · "
                    + e["relation"]
                    + joint
                    + r["nodes"][e["right"]]["name"]
                )
                self.row(
                    "关系判断",
                    title,
                    "\n".join(filter(None, [e["decision"], e["scope"], e["why"]])),
                    [x["id"] for x in e["refs"]],
                    topic=r["title"],
                )
                for x in e["refs"]:
                    self.row(
                        "关系依据",
                        title,
                        x["reason"],
                        [x["id"]],
                        topic=r["title"],
                        role=x["role"],
                    )

    def run(self, api):
        if self.matrix:
            self.matrix_rows(api)
        self.check_extra(api)
        self.process_rows()
        self.argument_rows(api)
        self.diagram_rows(api)
        cited = sorted({i for row in self.rows for i in row["refs"]})
        self.report.update(
            sources={k: self.checked[k] for k in cited}, versions=self.versions
        )
        self.verify()
        return self.report


def checksum(options, report):
    return fingerprint([options, report])


def compare(old, new):
    def counts(report):
        return report.get("matrix", {}).get("counts")

    changes = {}
    for key in ("sources", "versions"):
        a, b = old[key], new[key]
        changes[key] = {
            "added": len(b.keys() - a.keys()),
            "removed": len(a.keys() - b.keys()),
            "updated": sum(a[k] != b[k] for k in a.keys() & b.keys()),
        }
    details = []
    before, after = old["sources"], new["sources"]
    for k in sorted(before.keys() | after.keys()):
        if before.get(k) == after.get(k):
            continue
        change = "新增" if k not in before else "移除" if k not in after else "变更"
        source = after.get(k) or before[k]
        details.append(
            " · ".join([change, source["ref"], source["edition"], source["location"]])
        )
    return dict(
        same=old == new,
        before=counts(old),
        after=counts(new),
        details=details,
        **changes,
    )


def handle(api, action, body):
    from paper_rag.qualitative.export import TYPES, render

    store = api.store
    db = store._conn
    original = None
    preview = action == "results-preview"
    with store._lock:
        rec = Records(db, api.engine.config, body)
        if preview:
            check(body.get("serial") == rec.serial, STALE)
            if body.get("snapshot_id"):
                original = rec.one(
                    "SELECT * FROM qa_snapshots WHERE space_id=? AND id=?",
                    string(body.get("snapshot_id"), 32, required=True),
                )
                options = settings(json.loads(original["settings"]))
                title, stamp = original["title"], original["stamp"]
            else:
                options = settings(body.get("settings"))
                title = string(body.get("title", ""), 160) or "质性分析成果"
                stamp = now()
        else:
            serial, options, title, stamp, expected, snapshot_id = api.recall(
                "results", rec, body
            )
            check(body.get("confirmed") is True and serial == rec.serial, CHANGED)
            if snapshot_id:
                check(action == "results-render", "该快照已经保存。")
                original = rec.one(
                    "SELECT * FROM qa_snapshots WHERE space_id=? AND id=?", snapshot_id
                )
        plan = Plan(rec, options, title, stamp)
    report = plan.run(api)
    digest = checksum(options, report)
    unchanged = not original or digest == original["checksum"]
    quotes = (
        {k: plan.items[k]["exact"] for k in report["sources"]}
        if options["quotes"] and unchanged
        else {}
    )
    if not preview:
        check(unchanged and expected == digest and report["rows"], CHANGED)
        if action == "results-render":
            fmt = body.get("fmt")
            check(isinstance(fmt, str) and fmt in TYPES, "请重新选择文件格式。")
            raw = render(report, quotes, fmt)
    with store._lock, db:
        if action == "snapshot-save":
            db.execute("BEGIN IMMEDIATE")
        current_rec = Records(db, api.engine.config, rec.scope)
        check(rec.serial == current_rec.serial, CHANGED)
        plan.verify()
        if preview:
            ticket = (
                api.remember(
                    "results",
                    rec,
                    (
                        rec.serial,
                        options,
                        title,
                        stamp,
                        digest,
                        original["id"] if original else None,
                    ),
                )
                if unchanged and report["rows"]
                else None
            )
            return {
                "report": report,
                "quotes": quotes,
                "ticket": ticket,
                "comparison": compare(json.loads(original["report"]), report)
                if original
                else None,
            }
        if action == "snapshot-save":
            identifier = uid()
            db.execute(
                "INSERT INTO qa_snapshots VALUES(?,?,?,?,?,?,?)",
                (
                    rec.sid,
                    identifier,
                    title,
                    stamp,
                    encode(options),
                    encode(report),
                    digest,
                ),
            )
            db.executemany(
                "INSERT INTO qa_snapshot_items VALUES(?,?,?)",
                [(rec.sid, identifier, k) for k in report["sources"]],
            )
            current_rec.touch()
            return {"id": identifier}
        return Response(
            raw,
            media_type=TYPES[fmt],
            headers={
                "Content-Disposition": f'attachment; filename="PaperRAG-analysis.{fmt}"',
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )


def validate_findings(db):
    from paper_rag.qualitative.process import check_dag, normalize, unpack

    for (sid,) in db.execute("SELECT id FROM evidence_spaces"):

        def known(table, sid=sid):
            return {
                x[0]
                for x in db.execute(f"SELECT id FROM {table} WHERE space_id=?", (sid,))
            }

        cases, items = known("qa_cases"), known("evidence_items")
        records = {}
        for row in db.execute(
            "SELECT * FROM qa_process WHERE space_id=? ORDER BY id,rev", (sid,)
        ):
            r = unpack(row)
            k = r["id"]
            ids([k])
            fields = normalize(r["kind"], r)
            check(
                fields | {"proofs": r["proofs"], "versions": r["versions"]}
                == json.loads(row["record"])
            )
            check(
                set(r["cases"]) <= cases
                and r["proofs"].keys() == excerpts(r)
                and all(re.fullmatch(r"[a-f0-9]{64}", x) for x in r["proofs"].values())
            )
            check(r["versions"].keys() == events(r))
            for event, rev in r["versions"].items():
                check(
                    db.execute(
                        "SELECT 1 FROM qa_process WHERE space_id=? AND id=? AND rev=? AND kind='event'",
                        (sid, event, rev),
                    ).fetchone()
                )
            prev = records.get(k)
            check(
                (not prev and r["rev"] == 1 and not r["archived"])
                or (prev and prev["rev"] + 1 == r["rev"] and prev["kind"] == r["kind"])
            )
            records[k] = r
        check_dag(records)
        for k, r in records.items():
            links = {
                (x[0], x[1])
                for x in db.execute(
                    "SELECT item_id,rev FROM qa_process_items WHERE space_id=? AND record_id=?",
                    (sid, k),
                )
            }
            check(links == {(i, r["rev"]) for i in excerpts(r) & items})
        for row in db.execute("SELECT * FROM qa_snapshots WHERE space_id=?", (sid,)):
            k = row["id"]
            ids([k])
            opts = json.loads(row["settings"])
            report = json.loads(row["report"])
            check(settings(opts) == opts and checksum(opts, report) == row["checksum"])
            check(row["title"] == report["title"] and row["stamp"] == report["stamp"])
            check(
                set(opts.get("diagrams", [])) <= known("qa_diagrams")
                and set(opts.get("arguments", [])) <= known("qa_arguments")
                and set(opts["process"]) <= records.keys()
                and set(opts["notes"]) <= known("qa_notes")
                and set(opts["query"]["cases"]) <= cases
            )
            ids(list(report["sources"]))
            check(
                set(report["sources"]) == {i for r in report["rows"] for i in r["refs"]}
            )
            live = {
                x[0]
                for x in db.execute(
                    "SELECT item_id FROM qa_snapshot_items WHERE space_id=? AND snapshot_id=?",
                    (sid, k),
                )
            }
            check(live == report["sources"].keys() & items)
