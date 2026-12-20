"""Render anonymized synthetic prompts and the actual validated receipt excerpts offline."""

from __future__ import annotations

import json

from .analyze import confirmation, label, metrics, replication, routes
from .experiment import ERRORS, HOME, MODELS, corpus, load, require
from .routing import Route, cases, groups
from .support import extra as reserve


def explain(v, swap=None):
    out = dict(label=label(v))
    r = v["reply"]
    if not v["ok"]:
        return dict(label="!", why="回执未通过核验。")
    if "used" in v:
        out["used"] = v["used"]
    if not v["code"] and r[0] == "N" and len(r) == 1:
        return dict(out, why="原协议未提示问题时不返回理由。")
    if isinstance(r[0], list) and not v["code"]:
        r = r[0]
    if v["code"]:
        q = r[2:4]
        c = r[5:7]
        out.update(why=r[4], code=r[1], ask=v["ask"])
    else:
        if len(r) < 4:
            return dict(out, why="本机未提示。")
        q = r[1:3]
        c = []
        out.update(why=r[3])
    if v.get("swapped", swap):
        q = q[::-1]
        c = c[::-1]
    return dict(out, quotes=q, context=c)


def assemble():
    scores, m = metrics()
    _, extra = replication(m, list(MODELS))
    rt, rr = routes()
    stat, cited = confirmation()
    snap = load(HOME / "metrics.json")
    require(scores["F"] == snap["F"] and rt == snap["routing"])
    result = {}
    for k, z in corpus().items():
        r = dict(z, prior=k.startswith("P") and int(k[1:]) in ERRORS)
        rows = {}
        if k[0] == "F":
            for a in ["plain0", "structured0"]:
                v = m[a][k]
                rows[a] = explain(v, swap=m["plain"][k]["swapped"])
        else:
            local = m["local"][k]
            rows["local"] = dict(label=label(local), why=" ".join(local["reply"]) or "本机未提示。")
        for a in ("plain", "structured"):
            rows[a] = explain(m[a][k])
        peers = {}
        for n, entry in extra.items():
            for a, side in entry.items():
                if k in side:
                    peers[n + "-" + a] = explain(side[k])
        result[k] = dict(r, rows=rows, peers=peers)
    for i, ks in enumerate(groups()):
        test = Route("bare", i)
        for j, k in enumerate(ks):
            z = cases()[k]
            edges = test.p.entries[j]
            row = dict(
                domain=z["domain"],
                text=z["body"],
                ctx=["", ""],
                policy=z["domain"] == "规",
                expect=z["expect"],
                options=z["options"],
                pick=rr[k]["pickup"]["index"],
                peers={},
            )
            row["rows"] = {
                a: explain(rr[k][a], edges[0] > edges[1])
                for a in ["bare", "near", "select", "bounded", "bounded_guard"]
            }
            result[k] = row
    for k, z in reserve().items():
        result[k] = dict(
            domain=z["domain"],
            text=z["body"],
            ctx=["", ""],
            policy=z["domain"] == "规",
            expect=z["expect"],
            options=z["options"],
            peers={},
            rows={"bounded": explain(cited["baseline"][k])},
        )
    for k, ans in cited["anchors"].items():
        result[k]["rows"]["anchors"] = explain(ans)
        result[k]["need"] = (reserve() if k.startswith("K") else cases())[k]["need"]
    for k, v in result.items():
        for item in list(v["rows"].values()) + list(v["peers"].values()):
            for index, text in enumerate(item.get("quotes", [])):
                require(text and text in v["text"][index])
            for index, text in enumerate(item.get("context", [])):
                require(text in v["ctx"][index])
    return result


def render():
    graph = assemble()
    payload = (
        json.dumps(graph, ensure_ascii=False, separators=(",", ":"))
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    result = (HOME / "reader.tpl").read_text(encoding="utf8").replace("__PAYLOAD__", payload)
    require(
        len(graph) == 140 and "!DENIED" not in result and "/Users/" not in result and "https://" not in result
    )
    return result


if __name__ == "__main__":
    (HOME / "report.html").write_text(render(), encoding="utf8")
