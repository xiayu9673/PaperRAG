"""Fresh follow-up: evidence selection in the presence of irrelevant adjacent turns."""

from __future__ import annotations

import argparse
import asyncio
import json
import random
from types import SimpleNamespace

from .discovery import replay
from .experiment import (
    HOME,
    MODELS,
    SEED,
    Trial,
    agent,
    deliver,
    digest,
    enc,
    load,
    native,
    read_rows,
    require,
    transport,
    unpack,
    verify,
    write,
)

PICK = (
    agent.COMMON
    + """
你只负责选材料，不能输出判决。每对由临时对号、左材料、右材料构成。目录列出可向本机索取的有关段落，用临时段号标明所属材料，同一对最多选一个。优先核实同名者身份、问句的动作阶段或政策范围与例外。只依据文字和标题，不依靠编号或目录顺序。主句已经充分或没有相关项时选 0。只返回一个 JSON 对象，每个对号的值为所选目录编号（字符串）或数字 0。"""
)
GUARD = """
请先检验两种说法能否同时成立。如果必须先确认身份、动作阶段或政策覆盖对象、例外、生效日期才能断定，材料仍有会改变结论的竞争解释时用 U，说明缺哪项。主体不同、阶段不同、旧办法、满足界限或明确豁免用 N。已明确同一事项时不要仅因措辞不同而退回待核。不得把另一个人的一般经历当作反证。"""


def cases():
    rows = {}
    for n, (domain, label, a, b, h, x, j, y, ref) in enumerate(read_rows(HOME / "routing.txt"), 1):
        require(label in "TCRUN" and ref in "0123")
        choices = [(h, x)]
        if not y.startswith("!DENIED"):
            choices.append((j, y))
        else:
            require(j == "未授权")
        rows[f"Z{n:02}"] = dict(domain=domain, expect=label, body=(a, b), options=choices, need=ref)
    require(len(rows) == 24)
    return rows


def groups():
    keys = list(cases())
    random.Random(SEED + 1500).shuffle(keys)
    return [keys[i::4] for i in range(4)]


class Route(Trial):
    def __init__(self, kind, ix, picks=None):
        self.keys = groups()[ix]
        self.kind = kind
        self.block = f"z{ix}"
        self.structured = False
        snap = dict(sources={}, units={}, terms=False)
        self.ctx = {}
        edges = []
        self.directory = {}
        for i, key in enumerate(self.keys):
            row = cases()[key]
            edge = []
            for j, body in enumerate(row["body"]):
                uid = f"src{2 * i + j}"
                policy = j == 1 and row["domain"] == "规"
                snap["sources"][uid] = dict(date="", group="" if policy else uid, units=[uid], terms=[])
                snap["units"][uid] = dict(source=uid, text=body, speaker="" if policy else "r")
                edge.append(uid + "@0")
            if int(digest(key)[:2], 16) % 2:
                edge.reverse()
            edges.append(edge)
        cfg = SimpleNamespace(snap=snap, parts=native.pieces(snap), terms=False, dates=False, actor="blind")
        self.p = agent.Packet(cfg, "judge", self.block, edges)
        for i, key in enumerate(self.keys):
            options = cases()[key]["options"]
            slot = self.p.names[f"src{2 * i + 1}@0"]
            forms = list(range(len(options)))
            random.Random(SEED + i + 41 * ix).shuffle(forms)
            self.directory[f"x{i + 1}"] = {
                f"w{i + 1}{q + 1}": (slot, options[e][0], e) for q, e in enumerate(forms)
            }
            if kind in ("pickup", "bare"):
                continue
            if kind == "near":
                chosen = [0]
            elif kind in ("bounded", "bounded_guard"):
                chosen = forms
            elif kind == "select":
                require(set(picks) == set(self.keys))
                idx = picks[key]["index"]
                chosen = [] if idx is None else [idx]
            else:
                raise ValueError(kind)
            if chosen:
                self.ctx[slot] = "\n".join("【" + options[e][0] + "】" + options[e][1] for e in chosen)
        self.chars = sum(len(x) for x in self.ctx.values())
        self.text_chars = sum(len(y["text"]) for y in snap["units"].values())
        require("!DENIED" not in enc(self.messages()) and "未授权" not in enc(self.messages()))

    def messages(self):
        if self.kind == "pickup":
            payload = json.loads(self.p.messages()[1]["content"])
            payload["directory"] = {
                k: {t: v[:2] for t, v in opts.items()} for k, opts in self.directory.items()
            }
            return [dict(role="system", content=PICK), dict(role="user", content=enc(payload))]
        m = super().messages()
        if self.kind == "bounded_guard":
            m[0]["content"] += GUARD
        return m

    def check(self, raw):
        if self.kind != "pickup":
            return super().check(raw)
        reply = unpack(raw)
        require(set(reply) == set(self.directory))
        results = {}
        for j, key in enumerate(self.keys):
            k = f"x{j + 1}"
            v = reply[k]
            require(type(v) is int and v == 0 or isinstance(v, str) and v in self.directory[k])
            results[key] = dict(ok=True, index=None if v == 0 else self.directory[k][v][2])
        return results


def seal():
    return dict(
        fixture=digest((HOME / "routing.txt").read_bytes()),
        code=digest((HOME / "routing.py").read_bytes()),
        requests={
            k: [digest(Route(k, i).messages()) for i in range(4)]
            for k in ["bare", "near", "pickup", "bounded", "bounded_guard"]
        },
    )


async def run(live=False):
    verify()
    require(load(HOME / "route-freeze.json") == seal())
    c = (
        transport.resolve(None, "codex", MODELS["codex"])
        if live
        else transport.Client("codex", MODELS["codex"], "replay")
    )
    result = {}
    for i in range(4):
        chosen = None
        orders = ["bare", "near", "bounded", "bounded_guard"]
        order = orders[i:] + orders[:i]
        order[i:i] = ["pickup", "select"]
        for k in order:
            t = Route(k, i, chosen)
            v = await deliver(c, t) if live else replay(c, t)
            require(v)
            if k == "pickup":
                chosen = v
            for key, vote in v.items():
                result.setdefault(key, {})[k] = vote
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["freeze", "replay", "live-synthetic-codex"])
    a = p.parse_args()
    if a.action == "freeze":
        write(HOME / "route-freeze.json", seal())
    else:
        print(len(asyncio.run(run(a.action == "live-synthetic-codex"))))
