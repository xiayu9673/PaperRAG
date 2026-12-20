"""Run the real local assessment, quotation parser and final R3 check against disposable sources."""

from __future__ import annotations

import json
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace

from paper_rag.consistency import comparison, focused, scope, support
from paper_rag.consistency.ledger import Ledger
from paper_rag.feedback import InputProblem
from paper_rag.review_core import ReviewCore
from tests.test_review_pipeline import _write_test_config, make_engine

from .trial import HERE, dump, require


def summarize(a):
    c = a["criteria"]
    return dict(
        status=a["status"],
        why=a["reason"],
        facets=[[x["status"], x["reason"]] for x in c],
        disjoint=bool(c[1]["values"].get("disjoint")),
        risk=bool(c[2]["values"].get("risk")),
    )


def local_kind(a):
    # Same projection as Ledger._handle(attach). This is a local comparison signal.
    if a["status"] in ("excluded", "missing"):
        return {"excluded": "N", "missing": "U"}[a["status"]]
    if a["criteria"][2]["values"]["risk"]:
        return "R"
    if a["criteria"][1]["values"].get("disjoint"):
        return "T"
    return "U"


@contextmanager
def studio(q):
    rows = q["rows"]
    with tempfile.TemporaryDirectory() as w, closing(make_engine(_write_test_config(Path(w).resolve()))) as e:
        root = e.config.primary_dir / "isolated"
        (root / "03_政策与档案").mkdir(parents=True)
        names = []
        order = {}
        for sid, side in enumerate("LR", 1):
            name = (
                ("03_政策与档案/" if q["type"] == "政策" and side == q.get("policy_side", "L") else "")
                + side
                + ".txt"
            )
            names.append(name)
            texts = []
            for k, t in rows.items():
                if k[0] == side:
                    order[k] = f"S{sid}.{len(texts)}"
                    texts.append(t)
            (root / name).write_bytes("\n\n".join(texts).encode())
        if q["type"] == "政策":
            (root / "Z.txt").write_bytes("另一次访谈不在此次定向阅读中。".encode())
            names.append("Z.txt")
        require(not e.sync_primary().errors)
        led = Ledger(ReviewCore(e))
        cat = led.open({"project": "isolated"})
        ctx = {k: cat[k] for k in ("space_id", "generation", "project")}
        picked = []
        for name in names:
            opt = next(x for x in cat["files"] + cat["policies"] if x["rel_path"] == name)
            u = led.handle("units", dict(ctx, **opt))
            picked.append(dict(opt, rev=u["rev"], units=list(range(u["total"]))))
        r = led.create(dict(ctx, sources=picked))
        snap = r["snapshot"]

        def make(k):
            return scope.end(snap, order[k], rows[k], 0)

        ends = [make(k) for k in "LR"]
        ctx.update(run_id=r["run_id"])
        pair = led.handle("pair", dict(ctx, ends=ends, kind="U"))
        b = dict(
            ctx,
            mode="local",
            reading="full",
            basis_revision=0,
            gap_revision=0,
            client="offline",
            policy=q["type"] == "政策",
            pair_id=pair["pair_id"],
        )
        p = focused.formulate(
            led, b, SimpleNamespace(name="offline", model="recorded", recipient="offline"), None
        )
        live, bad = scope.refresh(led.core, b["project"], snap)
        require(not bad)
        require(set(t["id"] for t in p.parts.values()) == set(order.values()))
        convert = {k: next(c for c, t in p.parts.items() if t["id"] == u) for k, u in order.items()}
        refs = []
        for k in rows:
            if k in ("L", "R"):
                continue
            pol = q["type"] == "政策" and k[0] == q.get("policy_side", "L")
            purpose = support.classify(rows[k], pol)
            refs.append(
                support.make(
                    snap,
                    b["run_id"],
                    b["pair_id"],
                    ends,
                    make(k),
                    order[k[0]],
                    purpose,
                    len(refs) + 1,
                    live,
                    False,
                )
            )
        a = comparison.assess(snap, ends, refs)
        local = dict(kind=local_kind(a), used=list(rows)[2:], **summarize(a))

        def replay(op):
            if op.get("kind") in (None, "X"):
                return op

            def excerpt(k):
                start, stop = op.get("spans", {}).get(k, [0, len(rows[k])])
                return rows[k][start:stop]

            rec = dict(
                kind=op["kind"],
                main=[excerpt(k) for k in "LR"],
                reason=op["reason"],
                used=[[convert[k], excerpt(k)] for k in op["used"]],
                gap=[] if op["kind"] != "U" else [op["side"], "event", "insufficient"],
            )
            try:
                fields, hits = p.packet.parse(dump(rec))
                hit = hits[0]
                cited = hit.pop("citations")
                active = SimpleNamespace(plan=p, scope=ctx, attempt="offline")
                with led.core._transaction():
                    focused.bind(led, active, hit, cited, live, fields)
                a = comparison.assess(snap, ends, hit["proposals"])
                return dict(op, kind=hit["kind"], disagree=hit["semantic_disagreement"], local=summarize(a))
            except InputProblem:
                return {"kind": "X", "error": "quote_or_scope"}

        yield local, replay


def diagnose():
    from docs.interview_retrieval.r3.run import create

    docs, cases = create()
    archive = json.loads((HERE.parent / "interview_retrieval/r3/fixed.json").read_bytes())
    out = []
    for row in archive[1:]:
        if row["route"] == "local" or row["n"] not in ("01", "02", "03", "09", "12"):
            continue
        n = row["n"]
        q = cases[n]

        def literal(k):
            src, i = k.split(".")
            return docs[int(src[1:])][int(i)]

        r = dict(zip("LR", [literal(x) for x in q["ends"]], strict=True))
        sids = {e.split(".")[0]: s for e, s in zip(q["ends"], "LR", strict=True)}
        refs = []
        for e in row["cited"]:
            side = sids[e.split(".")[0]]
            key = side + str(1 + sum(k.startswith(side) for k in refs))
            r[key] = literal(e)
            refs.append(key)
        data = dict(
            type="政策" if "S3" in sids else "阶段" if n in ("01", "02") else "人物", policy_side="R", rows=r
        )
        with studio(data) as (local, replay):
            simulated = replay(
                dict(
                    kind=row["reported"],
                    used=refs,
                    reason="固定标签",
                    side=(row.get("gap") or {}).get("side", "-"),
                )
            )
            out.append(
                dict(
                    n=n,
                    mode=row["route"],
                    coverage=sorted(q["wanted"]) == sorted(row["cited"]),
                    original=row["reported"],
                    stored=row["kind"],
                    reconstructed=simulated["kind"],
                    summary=local,
                )
            )
    return out


if __name__ == "__main__":
    output = diagnose()
    (HERE / "r3_replay.json").write_text(
        json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    for x in output:
        print(x["n"], x["mode"], x["original"], x["stored"], x["reconstructed"], x["summary"]["why"])
