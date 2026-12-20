"""Offline-only long interview diagnostics. No transport, remote endpoint or active workspace."""

from __future__ import annotations

import argparse
import json
import tempfile
from collections import Counter
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace

from paper_rag.consistency import agent, comparison, review, scope, support
from paper_rag.consistency.ledger import Ledger
from paper_rag.review_core import ReviewCore
from paper_rag.review_eval.transport import Client
from tests.test_review_pipeline import _write_test_config, make_engine

from .corpus import CONTEXT, PROJECTS, cases, files, plans
from .vectors import Cached


def markers(site, layout):
    docs, locs, blocked = plans(site, layout)
    return {key: [[f"S{i + 1}.{n}", f"S{i + 1}.{c}"] for i, n, c in pair] for key, pair in locs.items()}


@contextmanager
def isolated(layout):
    with (
        tempfile.TemporaryDirectory(prefix="pr-long-eval-") as path,
        closing(make_engine(_write_test_config(Path(path)))) as engine,
    ):
        for site, project in enumerate(PROJECTS):
            docs, _, _ = plans(site, layout)
            for name, text in files(docs):
                f = engine.config.primary_dir / project / name
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(text, encoding="utf8")
        assert not engine.sync_primary().errors
        core = ReviewCore(engine)
        for name in PROJECTS:
            for file in ("复访 1.txt", "复访 3.txt"):
                body = dict(project=name, rel_path=file)
                core.handle("confirm", dict(body, version=core.handle("open", body)["version"]))
        ledger = Ledger(core)
        yield ledger


def freeze(ledger, site, layout):
    docs, positions, blocked = plans(site, layout)
    project = PROJECTS[site]
    c = ledger.open(dict(project=project))
    context = {k: c[k] for k in ("project", "space_id", "generation")}
    assert len(c["policies"]) == 1 and len(c["files"]) == 3
    choices = []
    for i, f in enumerate(sorted(c["files"], key=lambda x: x["rel_path"]) + c["policies"]):
        desc = ledger.handle("units", dict(context, **f))
        assert desc["total"] == len(docs[i]), (project, i, desc["total"], len(docs[i]))
        choices.append(
            dict(f, units=[n for n in range(len(docs[i])) if n not in blocked[i]], rev=desc["rev"])
        )
    body = dict(context, sources=choices)
    snap = scope.freeze(ledger.core, project, body)
    for i, items in docs.items():
        for n, t in enumerate(items):
            uid = f"S{i + 1}.{n}"
            if n in blocked[i]:
                assert uid not in snap["units"]
            else:
                assert snap["units"][uid]["text"] == t, (uid, len(t), len(snap["units"][uid]["text"]))
    live, bad = scope.refresh(ledger.core, project, snap)
    assert not bad
    return body, snap, live


def labels(output, ids):
    return sorted({h["kind"] for h in output["hits"] if {e["id"] for e in h["ends"]} == set(ids)})


def edge_in(menu, edge):
    return tuple(sorted(edge)) in menu


def make_plan(snap, menu, flavor):
    settings = dict(mode="agent", supplement=flavor, run_id="mock", policy=True)
    return agent.Plan(
        settings,
        Client("offline", "none", "none"),
        snap,
        dict(menu=menu),
        [],
        reader=review.Reader(settings, None),
    )


def arm(snap, live, site, layout, model):
    output = comparison.screening(snap, model, vector=bool(model))
    menu = set(map(tuple, output["menu"]))
    p = make_plan(snap, output["menu"], "bounded")
    alt = make_plan(snap, output["menu"], "directory")
    assert p.prompts == alt.prompts
    windows = [set(row) for row in p.prompts]
    all_seen = set().union(*windows)
    assert all_seen == set(p.parts)
    bank = {r.code: r for r in cases()}
    fixture = markers(site, layout)
    denied = {bank[key].cue_b for key in fixture} if layout == "withheld" else set()
    for pkt in p.pending():
        wire = pkt.messages()[1]["content"]
        assert not any(x in wire for x in denied)
    rows = []
    for code, positions in fixture.items():
        case = bank[code]
        ids = [r[0] for r in positions]
        cues = [r[1] for r in positions]
        edge = tuple(sorted(uid + "@0" for uid in ids))
        assert [snap["units"][u]["text"] for u in ids] == [case.left, case.right]
        assert all(k in all_seen for k in edge)
        ends = [scope.end(snap, u, snap["units"][u]["text"], 0) for u in ids]
        pid = scope.pair_key(snap, ends)
        marks = scope.verify_ends(snap, ends, live)
        assert all(m[2]["valid"] for m in marks)
        keytext = [f"{snap['units'][u]['source']} · {snap['units'][u]['location']}" for u in ids]
        seen = any(set(edge) <= v for v in windows)
        direct, blocked = p.reader.options(p, edge)
        catalog, _ = alt.reader.options(alt, edge)
        suggest = support.suggestions(snap, ends)
        wire = review.CitedPacket(p, "judge", "test", [edge]).messages()[1]["content"]
        assert not any(t in wire for t in denied)
        assert not any(s["rel_path"] in wire for s in snap["sources"].values())

        def coverage(options):
            ks = {(r["target"], r.get("anchor", r)["id"]) for r in options}
            return [q for q, (a, b) in zip("LR", positions) if (a, b) in ks]

        bound = coverage(direct)
        upper = coverage(catalog)
        ranked = coverage(suggest)
        if denied:
            assert all("R" not in x for x in [bound, upper, ranked])
            assert cues[1] not in snap["units"]
        links = []
        for n, (i, a) in enumerate(positions):
            if a not in snap["units"]:
                continue
            text = snap["units"][a]["text"]
            assert text == [case.cue_a, case.cue_b][n]
            purpose = {"X02": "identity", "X11": "stage", "X16": "measure", "X20": "scope", "X24": "scope"}[
                case.family
            ]
            e = scope.end(snap, a, text, 0)
            links.append(support.make(snap, "mock", pid, ends, e, i, purpose, n + 1, live))
            support.prove(snap, "mock", pid, ends, links[-1], live)
        reference = comparison.assess(snap, ends, links)
        plain = comparison.assess(snap, ends)
        actual = labels(output, ids)
        short = comparison.screening(
            dict(sources=snap["sources"], units={uid: snap["units"][uid] for uid in ids}, terms=False), None
        )
        row = dict(
            code=code,
            expected=case.label,
            layout=layout,
            site=site,
            method="vector" if model else "lexical",
            ids=ids,
            cue_ids=cues,
            where=keytext,
            distance=[abs(int(a.split(".")[1]) - int(b.split(".")[1])) for a, b in positions],
            selected=edge_in(menu, edge),
            in_window=seen,
            announced=actual,
            isolated=labels(short, ids),
            suggestions=ranked,
            bounded=bound,
            directory=upper,
            manual=len(links),
            incomplete=blocked,
            before=plain["status"],
            after=reference["status"],
            before_note=plain["reason"],
            after_note=reference["reason"],
            rule_risk=reference["criteria"][2]["values"]["risk"],
        )
        rows.append(row)
    return dict(
        site=site,
        layout=layout,
        method=rows[0]["method"],
        units=len(snap["units"]),
        chars=sum(len(u["text"]) for u in snap["units"].values()),
        windows=len(windows),
        candidates=len(menu),
        hints=len(output["hits"]),
        by_kind=dict(Counter(h["kind"] for h in output["hits"])),
        probes=rows,
    )


def overview(rows):
    c = Counter()
    for x in rows:
        y = x["expected"]
        pred = x["announced"] or ["N"]
        want = y in "TCR"
        c.update(
            n=1,
            selected=x["selected"],
            co_visible=x["in_window"],
            exact=pred == [y],
            unresolved=pred == ["U"],
            target=want,
            target_miss_retrieval=want and not x["selected"],
            target_miss_review=want and x["selected"] and pred != [y],
            target_hit=want and pred == [y],
            negative_warning=not want and bool(set(pred) & set("TCRVA")),
            expected_pending=y == "U",
            pending_hit=y == "U" and pred == ["U"],
            both_auto=len(x["bounded"]) == 2,
            both_catalog=len(x["directory"]) == 2,
            both_suggest=len(x["suggestions"]) == 2,
            both_manual=x["manual"] == 2,
            one_auto=len(x["bounded"]) == 1,
            eligible_auto=x["selected"] and len(x["bounded"]) == 2,
            uncertain_missing=y == "U" and pred != ["U"],
        )
    assert c["target"] == c["target_miss_review"] + c["target_miss_retrieval"] + c["target_hit"]
    return dict(c)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrix", type=Path)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--dry", action="store_true")
    args = parser.parse_args()
    model = (
        SimpleNamespace(config=SimpleNamespace(model_cache_dir=args.cache), embedder=Cached(args.matrix))
        if args.matrix
        else None
    )
    data = []
    for layout in CONTEXT:
        with isolated(layout) as ledger:
            for site in range(2):
                _, snap, live = freeze(ledger, site, layout)
                print("checked", layout, site, len(snap["units"]), flush=True)
                if not args.dry:
                    data.append(arm(snap, live, site, layout, model))
            if not args.dry:
                print(
                    layout,
                    overview([r for g in data if g["layout"] == layout for r in g["probes"]]),
                    flush=True,
                )
    if not args.dry:
        args.out.write_text(
            json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf8"
        )


if __name__ == "__main__":
    main()
