"""Additional source-backed answer probe, separately frozen after the main comparison."""

from __future__ import annotations

import argparse
import asyncio
import random
from types import SimpleNamespace

from . import routing
from .discovery import replay
from .experiment import (
    HOME,
    MODELS,
    Trial,
    agent,
    deliver,
    digest,
    enc,
    load,
    native,
    read_rows,
    require,
    scope,
    transport,
    unpack,
    verify,
    write,
)

SHORT = (
    agent.COMMON
    + """
pairs 是[对号,左材料,右材料]的列表。context 列出同一对获准的补证，每项是[补证号,所属段号,题头,原文]。只用这一对材料。
不能因同名认定同一人，也不能因调职认定两个人。区分同一事件的阶段、计数口径和具体时间。规则先核适用对象、例外和生效点，才比实际行为。能同时成立用 N，实质疑点缺关键依据用 U 并说明缺什么。
只返回一个 JSON 对象。每个对号恰好一个键，值为五项数组 [判别标签,左主句短引,右主句短引,简短依据,所依赖的补证号数组]。包括 N/U 都要在两条主句中各摘一个唯一的连续原串，保留关键字和必要否定。依据限45字，不填姓名。列入全部必要补证号，含适用范围、例外、时间和缺证依据；只靠两句就能判断时才留空数组。"""
)


def extra():
    out = {}
    for i, (d, t, x, y, h, c, j, f, need) in enumerate(read_rows(HOME / "confirmation.txt"), 1):
        opt = [(h, c)]
        if not f.startswith("!DENIED"):
            opt.append((j, f))
        out[f"K{i:02}"] = dict(domain=d, body=[x, y], expect=t, need=need, options=opt)
    require(len(out) == 12)
    return out


def batches():
    keys = list(extra())
    random.Random(2048).shuffle(keys)
    return routing.groups() + [keys[::2], keys[1::2]]


class Cited(Trial):
    def __init__(self, i, plain=False):
        self.kind = "baseline" if plain else "anchors"
        self.block = f"v{i}"
        self.keys = batches()[i]
        self.data = {**routing.cases(), **extra()}
        self.structured = False
        self.ctx = {}
        self.refs = {}
        self.stock = {}
        if i < 4:
            require(not plain)
            self.p = routing.Route("bounded", i).p
        else:
            s = dict(units={}, sources={})
            edges = []
            for n, key in enumerate(self.keys):
                z = self.data[key]
                edge = []
                for j, v in enumerate(z["body"]):
                    uid = f"src{2 * n + j}"
                    pol = z["domain"] == "规" and j == 1
                    s["sources"][uid] = dict(date="", terms=[], units=[uid], group="" if pol else uid)
                    s["units"][uid] = dict(text=v, speaker="" if pol else "r", source=uid)
                    edge.append(uid + "@0")
                if n % 2:
                    edge.reverse()
                edges.append(edge)
            cfg = SimpleNamespace(snap=s, parts=native.pieces(s), terms=False, dates=False, actor="blind")
            self.p = agent.Packet(cfg, "judge", self.block, edges)
        for n, key in enumerate(self.keys):
            choices = self.data[key]["options"]
            slot = self.p.names[f"src{n * 2 + 1}@0"]
            order = list(range(len(choices)))
            random.Random(41 * i + n + 2026).shuffle(order)
            if i < 4:
                order = [z[2] for z in routing.Route("bounded", i).directory[f"x{n + 1}"].values()]
            refs = []
            self.stock[key] = {}
            self.ctx[slot] = "\n".join("【" + choices[x][0] + "】" + choices[x][1] for x in order)
            for j in order:
                k = f"b{n + 1}{len(refs) + 1}"
                refs.append([k, slot, *choices[j]])
                self.stock[key][k] = str(j + 1)
            self.refs[f"x{n + 1}"] = refs
        require("!DENIED" not in enc(self.messages()) and "未授权" not in enc(self.messages()))
        if i < 4:
            require(self.ctx == routing.Route("bounded", i).ctx)

    def messages(self):
        if self.kind == "baseline":
            return super().messages()
        user = unpack(self.p.messages()[1]["content"])
        user["context"] = self.refs
        return [dict(role="system", content=SHORT), dict(role="user", content=enc(user))]

    def check(self, raw):
        if self.kind == "baseline":
            return super().check(raw)
        d = unpack(raw)
        require(isinstance(d, dict) and set(d) == set(self.refs))
        got = {}
        for i, key in enumerate(self.keys):
            r = d[f"x{i + 1}"]
            require(isinstance(r, list) and len(r) == 5)
            kind, a, b, note, refs = r
            require(all(isinstance(x, str) and x.strip() for x in r[:4]) and kind in list("TVACRUN"))
            require(
                isinstance(refs, list)
                and all(x in self.stock[key] for x in refs)
                and len(set(refs)) == len(refs)
            )
            require(kind != "R" or self.data[key]["domain"] == "规")
            try:
                scope.pair_key(
                    self.p.plan.snap,
                    [self.p.anchor(q, t, None) for q, t in zip(self.p.entries[i], (a, b), strict=True)],
                )
            except ValueError:
                ok = False
            else:
                ok = True
            got[key] = dict(
                labels=[kind],
                ok=ok,
                ask=False,
                code="",
                reply=r[:4],
                used=[self.stock[key][z] for z in refs],
                swapped=self.p.entries[i][0] > self.p.entries[i][1],
            )
        return got


def inputs():
    return [
        Cited(i, plain)
        for i in range(6)
        for plain in ([False] if i < 4 else [False, True] if i == 4 else [True, False])
    ]


def lock():
    return dict(
        source=digest((HOME / "support.py").read_bytes()),
        fixture=digest((HOME / "confirmation.txt").read_bytes()),
        requests=[digest(t.messages()) for t in inputs()],
    )


async def run(live=False):
    verify()
    require(
        routing.seal() == load(HOME / "route-freeze.json") and lock() == load(HOME / "confirm-freeze.json")
    )
    c = (
        transport.resolve(None, "codex", MODELS["codex"])
        if live
        else transport.Client("codex", MODELS["codex"], "offline")
    )
    out = dict(anchors={}, baseline={})
    for t in inputs():
        r = await deliver(c, t) if live else replay(c, t)
        require(r)
        for i, key in enumerate(t.keys):
            r[key]["swapped"] = t.p.entries[i][0] > t.p.entries[i][1]
        out[t.kind].update(r)
    return out


def minimum(r):
    return {"1": {"1"}, "2": {"2"}, "3": {"1", "2"}, "0": set()}[r["need"]]


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["freeze", "replay", "live-synthetic-codex"])
    arg = p.parse_args()
    if arg.action == "freeze":
        write(HOME / "confirm-freeze.json", lock())
    else:
        print(len(asyncio.run(run(arg.action == "live-synthetic-codex"))["anchors"]))
