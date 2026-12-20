"""Exploratory comparison of existing and alternative review lists, without changing Studio."""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter
from pathlib import Path

import numpy as np

from paper_rag.consistency import comparison, scope

from .corpus import CONTEXT, cases
from .run import freeze, isolated, make_plan, markers
from .vectors import Cached


def grams(s):
    return {
        m[i : i + n]
        for m in re.findall(r"[\u3400-\u9fff0-9]+", s)
        for n in (2, 3)
        for i in range(len(m) - n + 1)
    }


class Index:
    """Does not receive case ids, the inserted offsets, any gold labels or support selections."""

    def __init__(self, snap, cache):
        u = snap["units"]
        self.u = u
        self.v = {k: cache.rows[r["text"]] for k, r in u.items()}
        self.g = {k: grams(r["text"]) for k, r in u.items()}
        count = Counter(x for t in self.g.values() for x in t)
        self.weights = {k: 1 + math.log((len(u) + 1) / (v + 1)) for k, v in count.items()}
        self.norm = {k: math.sqrt(self.total(gs) or 1) for k, gs in self.g.items()}

    def total(self, keys):
        return math.fsum(self.weights[k] for k in sorted(keys))

    def rank(self, uid):
        u = self.u
        v = self.v
        items = [
            i for i, d in u.items() if d["source"] == u[uid]["source"] and i != uid and len(d["text"]) <= 420
        ]

        def distance(k):
            return abs(u[uid]["unit"] - u[k]["unit"])

        def cosine(k):
            return float(v[k] @ v[uid] / max(1e-9, np.linalg.norm(v[k]) * np.linalg.norm(v[uid])))

        def overlap(k):
            return self.total(self.g[uid] & self.g[k]) / (self.norm[uid] * self.norm[k])

        def sort(fn):
            return sorted(items, key=lambda k: (-fn(k), distance(k), k))

        x = sort(overlap)
        y = sort(cosine)
        weight = Counter()
        for q in (x, y):
            for i, key in enumerate(q, 1):
                weight[key] += 1 / (10 + i)
        return {"lex": x, "vec": y, "rrf": sort(weight.get)}


def test_rank(cache):
    output = []
    for layout in CONTEXT:
        with isolated(layout) as ledger:
            for site in (0, 1):
                _, snap, _ = freeze(ledger, site, layout)
                base = make_plan(snap, [], "directory")
                index = Index(snap, cache)
                for code, positions in markers(site, layout).items():
                    edge = tuple(sorted(k + "@0" for k, _ in positions))
                    opts, _ = base.reader.options(base, edge)
                    result = {"code": code, "layout": layout, "sides": []}
                    for key, goal in positions:
                        top = {mode: order[:3] for mode, order in index.rank(key).items()}
                        top["per_side"] = [x["anchor"]["id"] for x in opts if x["target"] == key][:1]
                        top["current"] = [x["anchor"]["id"] for x in opts[:2] if x["target"] == key]
                        assert all(
                            i in snap["units"] and snap["units"][i]["source"] == snap["units"][key]["source"]
                            for ids in top.values()
                            for i in ids
                        )
                        ranks = {m: ids.index(goal) + 1 if goal in ids else None for m, ids in top.items()}
                        result["sides"].append(
                            dict(
                                key=key,
                                present=goal in snap["units"],
                                rank=ranks,
                                returned={m: bool(x) for m, x in top.items()},
                            )
                        )
                    output.append(result)
            print("scored", layout, flush=True)
    return sorted(output, key=lambda r: (r["layout"], r["code"]))


def score(rows):
    data = {}
    for layout in CONTEXT:
        data[layout] = {}
        subset = [r for r in rows if r["layout"] == layout]
        for mode in ["current", "per_side", "lex", "vec", "rrf"]:
            ranks = [[s["rank"][mode] for s in r["sides"]] for r in subset]
            data[layout][mode] = dict(
                both=sum(x == [1, 1] for x in ranks),
                within3=sum(all(x) for x in ranks) if mode not in ("current", "per_side") else None,
                left=sum(x[0] == 1 for x in ranks),
                right=sum(x[1] == 1 for x in ranks),
                absent_replaced=sum(
                    not s["present"] and s["returned"][mode] for r in subset for s in r["sides"]
                ),
            )
    return data


def wording():
    output = []
    for case in (r for r in cases() if r.code.endswith(".0")):
        x, y = case.left, case.right
        edits = {
            "X02.0": [
                (x.replace("田庄", "春望镇"), y.replace("李村", "山北镇")),
                (x, y + "两位同名不同人。"),
            ],
            "X11.0": [(x.replace("内测", "试运营"), y), (x, y.replace("正式对外营业", "正式营业"))],
            "X16.0": [
                (x.replace("匹", "箱"), y.replace("匹", "箱")),
                (x.replace("匹", "卷"), y.replace("匹", "卷")),
            ],
            "X20.0": [(x, y.replace("本区内", "石方村")), (x, y.replace("可领取", "应当至少领取"))],
            "X24.0": [
                (x.replace("一直搁在办事员的抽屉里", "被窗口留在柜内"), y),
                (x.replace("搁在", "留在"), y),
            ],
        }
        for v, (left, right) in enumerate([(x, y), *edits[case.code]]):
            docs = {}
            units = {}
            ends = []
            snap = dict(sources=docs, units=units, terms=False)
            for k, t in enumerate([left, right]):
                pol = case.policy and k == 1
                u = f"S{k + 1}"
                docs[u] = dict(
                    edition="policy" if pol else "original", terms=[], date="", group="" if pol else u
                )
                units[u + ".0"] = dict(text=t, source=u)
                ends.append(scope.end(snap, u + ".0", t))
            raw = comparison.screening(snap, None)
            outcome = comparison.assess(snap, ends)
            output.append(
                dict(
                    id=case.code,
                    variant=v,
                    body=[left, right],
                    retrieved=bool(raw["menu"]),
                    labels=sorted({x["kind"] for x in raw["hits"]}),
                    status=outcome["status"],
                    reason=outcome["reason"],
                )
            )
    return output


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("matrix", type=Path)
    p.add_argument("out", type=Path)
    a = p.parse_args()
    rows = test_rank(Cached(a.matrix))
    scores = score(rows)
    print(json.dumps(scores))
    a.out.write_text(
        json.dumps(
            dict(rows=rows, summary=scores, wording=wording()), ensure_ascii=False, sort_keys=True, indent=2
        )
        + "\n",
        encoding="utf8",
    )
