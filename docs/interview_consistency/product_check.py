"""Offline integration replay. Uses the original synthetic fixtures and already collected verdicts.
Run with python -m docs.interview_consistency.product_check [--cache ...] from the repository root.
No model service, active Studio library, or recording is used.
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from paper_rag.consistency import agent, comparison, offline, scope
from paper_rag.consistency.ledger import Ledger
from paper_rag.embedder import LocalEmbedder
from paper_rag.review_eval.transport import Client

from . import dataset

ROOT = Path(__file__).resolve().parent
LABELS = {
    "无需提示": "N",
    "人地名异写": "V",
    "机构称谓": "A",
    "事件时间": "T",
    "叙述冲突": "C",
    "制度与执行": "R",
    "待核实": "U",
}


def replay(packet_list, plan, rows, lookup):
    # Adapt old anonymized IDs and left/right order to the new, independently batched protocol.
    requested = {tuple(sorted(lookup[x] + "@0" for x in row["证据对"].split("~"))): row for row in rows}
    assert len(requested) == len(rows)
    for pkt in packet_list:
        ids = pkt.names
        response = dict(seen=list(pkt.refs), request_pairs=[[ids[x], ids[y]] for x, y in requested])
        log, hits = pkt.parse(json.dumps(response))
        plan.apply(dict(log, key=pkt.key))
    assert set(requested) == plan.requested
    for pkt in plan.pending():
        out = {}
        for n, edge in enumerate(pkt.entries, 1):
            row = requested[tuple(edge)]
            tag = LABELS[row["结果"]]
            entry = [tag]
            if tag != "N":
                quotes = [row["左原引"], row["右原引"]]
                if lookup[row["证据对"].split("~")[0]] + "@0" != edge[0]:
                    quotes.reverse()
                entry.extend(quotes + [row["输出理由"]])
            out["x" + str(n)] = entry
        log, hits = pkt.parse(json.dumps(out))
        assert not log["invalid"]
        plan.apply(dict(log, key=pkt.key))
        yield from hits
    assert not plan.pending()


def evaluate(core, records, p, d, old, backend):
    cat = records.open(dict(project=p))
    selected = []
    for doc in "ABCDPQ":
        record = next(x for x in cat["files"] + cat["policies"] if x["rel_path"] == dataset.location(doc))
        if doc in "PQ":
            record.update(rev=scope.options(core, p, record)["rev"], units=[0])
        selected.append(record)
    body = dict(
        project=p, space_id=cat["space_id"], generation=cat["generation"], sources=selected, terms=True
    )
    result = records.create(body)
    body["run_id"] = result["run_id"]
    snap = result["snapshot"]
    key = {i: "S" + str("ABCDPQ".index(x["doc"]) + 1) + "." + str(x["unit"]) for i, x in d["units"].items()}
    assert len(set(key.values())) == len(snap["units"])
    assert all(d["units"][i]["text"] == snap["units"][v]["text"] for i, v in key.items())
    inv = {v: i for i, v in key.items()}
    live, invalid = scope.refresh(core, p, snap)
    assert not invalid

    def record(hit):
        scope.verify_ends(snap, hit["ends"], live)
        return dataset.pair(*(inv[e["id"]] for e in hit["ends"])), hit["kind"]

    gold = {(i, r["label"]) for i, r in d["gold"].items() if r["label"] != "N"}

    def score(tag, chosen, pred):
        lost = {x for x in gold if x[0] not in chosen}
        good = pred & gold
        wrong = pred - gold
        return dict(
            project=p,
            path=tag,
            target=len(gold),
            selected=len(chosen),
            selection_loss=len(lost),
            judgment_loss=len(gold - good - lost),
            hit=len(good),
            extra=len(wrong),
            false_tc=sum(t in "TC" for _, t in wrong),
            miss_tc=sum(t in "TC" for _, t in gold - good),
            hit_by_kind=dict(Counter(x[1] for x in good)),
            extra_by_kind=dict(Counter(x[1] for x in wrong)),
            misses=sorted(gold - good),
            extras=sorted(wrong),
        )

    local = records.read(body)[3]

    def menu(data):
        pairs = {dataset.pair(*(inv[x.split("@")[0]] for x in edge)) for edge in data["menu"]}
        return pairs

    pred = {record(dict(ends=i["ends"], kind=o["kind"])) for i in result["pairs"] for o in i["opinions"]}
    assert pred == {record(h) for h in comparison.screening(snap, None)["hits"]}
    yield score("offline", menu(local), pred)
    if backend:
        vec = comparison.screening(snap, backend, True)
        yield score("offline+qwen", menu(vec), {record(h) for h in vec["hits"]})
    for model in ("Codex", "Neon High"):
        rows = [r for r in old if r["项目"] == p and r["方法"] == model + " 自主配对"]
        if not rows:
            continue
        plan = agent.Plan(
            dict(body, policy=True, share_terms=True), Client("replay", model, "offline"), snap, local, []
        )
        asked = [r for r in rows if r["入选"] == "True"]
        hits = list(replay(plan.pending(), plan, asked, key))
        with core._transaction():
            for hit in hits:
                records.add_pair(result["run_id"], snap, hit)
        yield score("replay " + model, {r["证据对"] for r in asked}, {record(h) for h in hits}) | dict(
            quotes=2 * len(hits),
            incomplete=sum(r["核对词完整"] == "False" for r in asked if r["结果"] != "无需提示"),
        )
    if records.get(body)["pairs"]:
        doc = records.handle("export", dict(body, confirmed=True))
        assert "待移除占位" not in offline.html(doc) and dataset.TRAP not in offline.html(doc)


def main():
    cmd = argparse.ArgumentParser(description=__doc__)
    cmd.add_argument("--cache", type=Path)
    opts = cmd.parse_args()
    backend = None
    if opts.cache:
        backend = SimpleNamespace(
            config=SimpleNamespace(model_cache_dir=opts.cache), embedder=LocalEmbedder(cache_dir=opts.cache)
        )
    with (ROOT / "evidence.csv").open(encoding="utf-8-sig") as f:
        old = list(csv.DictReader(f))
    out = []
    try:
        for folder in (ROOT, ROOT / "dense"):
            dataset.ROOT = folder
            with dataset.studio() as (_, core, data, sources):
                records = Ledger(core)
                inputs, ref, _ = dataset.extract(core, data, sources)
                assert inputs == json.loads((folder / "inputs.json").read_text(encoding="utf8"))
                assert ref == json.loads((folder / "reference.json").read_text(encoding="utf8"))
                for p, d in data.items():
                    out.extend(evaluate(core, records, p, d, old, backend))
    finally:
        dataset.ROOT = ROOT
    print(json.dumps(out, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
