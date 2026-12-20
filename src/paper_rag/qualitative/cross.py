"""A temporary, revocable Studio-only comparison; never merge projects or indexes."""

from __future__ import annotations

import csv
import io

from paper_rag.evidence_store import Records, check, fingerprint, string
from paper_rag.qualitative.codes import OPEN, STALE, Book, key
from paper_rag.qualitative.comparison import Matrix
from paper_rag.qualitative.research import ids
from paper_rag.qualitative.wire import download

EXPIRED = "已结束比较，或项目与依据有变。请重新选择允许比较的范围。"
BAD = "请给每一栏选择当前项目中的可用编码和案例。"


def names(rec):
    projects = rec.db.execute(
        "SELECT project FROM evidence_spaces WHERE project<>'' ORDER BY project"
    ).fetchall()
    return [p[0] for p in projects]


def load_other(db, cfg, name):
    check(isinstance(name, str) and name, BAD)
    info = db.execute(
        "SELECT id,generation FROM evidence_spaces WHERE project=?", (name,)
    ).fetchone()
    check(info, "该项目还没有分析记录。")
    return Records(
        db, cfg, {"project": name, "space_id": info[0], "generation": info[1]}
    )


def meta(rec, show):
    codes = []
    paths = {}
    for c, _ in Book(rec).ordered():
        paths[c["id"]] = (paths[c["parent_id"]] + " / " if c["parent_id"] else "") + c[
            "name"
        ]
        if c["state"] in OPEN:
            codes.append(
                {
                    "id": c["id"],
                    "name": paths[c["id"]],
                    "definition": c["definition"],
                    "inclusion": c["inclusion"],
                    "exclusion": c["exclusion"],
                    "state": c["state"],
                }
            )
    cases = rec.rows(
        "SELECT id,name,kind,period FROM qa_cases WHERE space_id=? AND archived=0 ORDER BY name_key,id"
    )
    if not show:
        cases = [{"id": c["id"], "name": f"案例 {n + 1}"} for n, c in enumerate(cases)]
    return {"name": rec.project, "codes": codes, "cases": cases}


def revoke(api, ticket):
    api.tickets.pop(ticket, None)
    for k, entry in list(api.tickets.items()):
        if entry[1] == "cross-result" and entry[3][0] == ticket:
            api.tickets.pop(k, None)


def check_plans(scopes, body, db, cfg):
    columns = body.get("columns")
    cases = body.get("cases")
    check(
        isinstance(columns, list)
        and len(columns) == len(scopes)
        and isinstance(cases, list)
        and len(cases) == len(scopes),
        BAD,
    )
    names = body.get("names")
    check(isinstance(names, list) and 1 <= len(names) <= 30, BAD)
    names = [string(x, 100, required=True) for x in names]
    check(len(set(map(key, names))) == len(names), BAD)
    check(body.get("mapped") is True, "请先逐项对读编码定义，确认可以按本次口径比较。")
    direct = body.get("direct", False)
    formal = body.get("formal", False)
    check(type(direct) is type(formal) is bool, BAD)
    matrices = []
    for i, (scope, serial) in enumerate(scopes):
        rec = Records(db, cfg, scope)
        check(rec.serial == serial, EXPIRED)
        ids(columns[i])
        ids(cases[i])
        check(len(columns[i]) == len(names) and cases[i], BAD)
        matrices.append(
            Matrix(
                rec,
                {
                    "columns": columns[i],
                    "cases": cases[i],
                    "filters": {"direct": direct, "formal": formal},
                },
            )
        )
    return names, matrices


def handle(api, action, body):
    db = api.store._conn
    cfg = api.engine.config
    with api.store._lock:
        rec = Records(db, cfg, body)
        if action == "projects":
            return {"projects": names(rec)}
        if action == "open":
            check(
                rec.project
                and rec.serial == body.get("serial")
                and body.get("confirmed") is True,
                STALE,
            )
            selected = body.get("projects")
            check(
                isinstance(selected, list)
                and 2 <= len(selected) <= 6
                and selected[0] == rec.project
                and all(isinstance(k, str) for k in selected)
                and len(set(selected)) == len(selected),
                "请从当前项目出发选择一至五个其他项目。",
            )
            texts = body.get("texts", [])
            check(isinstance(texts, list) and all(k in selected for k in texts), BAD)
            show = body.get("names") is True
            records = [load_other(db, cfg, k) for k in selected]
            scopes = [(r.scope, r.serial) for r in records]
            data = [meta(r, show) for r in records]
            permitted = api.remember("cross", rec, (scopes, texts, show))
            return {
                "ticket": permitted,
                "projects": data,
                "texts": texts,
                "seconds": 900,
            }
        ticket = body.get("ticket")
        scopes, texts, show = api.recall("cross", rec, body)
        if action == "revoke":
            revoke(api, ticket)
            return {"revoked": True}
        if action == "compare":
            options = {
                k: body[k]
                for k in ("cases", "columns", "names", "formal", "direct", "mapped")
                if k in body
            }
        else:
            check(action in ("detail", "export"), BAD)
            parent, options, expected = api.recall(
                "cross-result", rec, {"ticket": body.get("result")}
            )
            check(parent == ticket, EXPIRED)
        labels, matrices = check_plans(scopes, options, db, cfg)
    reports = [
        m.run(api, scope["project"])
        for (scope, _), m in zip(scopes, matrices, strict=True)
    ]
    with api.store._lock:
        for scope, serial in scopes:
            check(Records(db, cfg, scope).serial == serial, EXPIRED)
        api.recall("cross", rec, body)
        token = fingerprint(reports)
        summaries = []
        for m, r in zip(matrices, reports, strict=True):
            name = scopes[len(summaries)][0]["project"]
            meta_rows = meta(Records(db, cfg, scopes[len(summaries)][0]), show)
            case_names = {c["id"]: c["name"] for c in meta_rows["cases"]}
            paths = {c["id"]: c["name"] for c in meta_rows["codes"]}
            summaries.append(
                {
                    "name": name,
                    "total": len(r["rows"]),
                    "matched": r["matched"],
                    "unassigned": r["unassigned"],
                    "excluded": r["excluded"],
                    "counts": r["counts"],
                    "labels": [paths[c] for c in r["columns"]],
                    "totals": [r["totals"][k] for k in r["columns"]],
                    "rows": [
                        {
                            "name": case_names[line["case_id"]],
                            "cells": [
                                {"counts": v["counts"], "empty": v["empty"]}
                                for v in line["cells"]
                            ],
                        }
                        for line in r["rows"]
                    ],
                }
            )
        if action == "compare":
            return {
                "projects": summaries,
                "labels": labels,
                "result": api.remember("cross-result", rec, (ticket, options, token)),
            }
        check(token == expected, EXPIRED)
        if action == "export":
            check(body.get("confirmed") is True, BAD)
            out = io.StringIO(newline="")
            writer = csv.writer(out)
            writer.writerow(
                [
                    "项目",
                    "比较维度",
                    "本地编码",
                    "有命中案例（全部维度）",
                    "所选案例",
                    "不同摘录",
                    "不同资料",
                    "赋码次数",
                    "仅正式码",
                    "仅直接赋码",
                ]
            )

            def safe(text):
                return (
                    "'" + text
                    if text.lstrip().startswith(("=", "+", "-", "@"))
                    else text
                )

            for project in summaries:
                for label, name, counts in zip(
                    labels, project["labels"], project["totals"], strict=True
                ):
                    writer.writerow(
                        [
                            safe(project["name"]),
                            safe(label),
                            safe(name),
                            project["matched"],
                            project["total"],
                            counts["items"],
                            counts["sources"],
                            counts["marks"],
                            "是" if options.get("formal") else "否",
                            "是" if options.get("direct") else "否",
                        ]
                    )
            return download(
                out.getvalue().encode("utf-8-sig"),
                "PaperRAG-comparison.csv",
                "text/csv",
            )
        p, row, col = (body.get(k) for k in ("index", "row", "column"))
        check(
            all(type(x) is int and x >= 0 for x in (p, row, col))
            and p < len(scopes)
            and row < len(reports[p]["rows"])
            and col < len(labels),
            BAD,
        )
        source = summaries[p]["name"]
        check(
            source in texts, "该项目只授权了统计，请结束比较后重新选择是否允许看原句。"
        )
        cell = reports[p]["rows"][row]["cells"][col]
        source_ids = {
            k: i + 1
            for i, k in enumerate(
                sorted({v["source_id"] for v in matrices[p].items.values()})
            )
        }
        return {
            "quotes": [
                {
                    "text": matrices[p].items[x["id"]]["exact"],
                    "source": "资料 "
                    + str(source_ids[matrices[p].items[x["id"]]["source_id"]]),
                    "location": matrices[p].locations[x["id"]]["location"],
                    "edition": matrices[p].locations[x["id"]]["label"],
                    "relation": x["relation"],
                }
                for x in cell["evidence"]
            ]
        }
