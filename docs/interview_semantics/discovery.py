"""Retrieval ablation on the 76 fictional statements. No access to the original project snapshots."""

from __future__ import annotations

import argparse
import asyncio
import random
from collections import defaultdict
from copy import copy

from docs.interview_consistency.p3.check import insert

from .experiment import (
    HOME,
    MODELS,
    RUNS,
    SEED,
    Trial,
    agent,
    corpus,
    deliver,
    digest,
    load,
    native,
    require,
    transport,
    verify,
    write,
)

EXTRA = """
本轮只负责提出候选。可优先寻找同一件事在不同说话方式下的潜在对照，包括不同动作之间的先后、条款与行为的距离、姓名相同但角色地点有变化。先不要判断是否一定冲突。不能肯定同一人、同一日、同一规则时仍可请求两端原文以便下一轮排除。不能用同一地名或常用词硬凑无关对。"""


def source(site):
    docs = {f"src{i}": dict(date="", terms=[], units=[], group=str(i + 1)) for i in range((2, 4)[site])}
    snap = dict(sources=docs, terms=False, units={})
    refs = insert(snap, site, "challenge")
    require(len(refs) == 19 and len(snap["units"]) == 38)
    order = list(snap["units"])
    random.Random(SEED + site).shuffle(order)
    snap["units"] = {k: dict(snap["units"][k], speaker="r") for k in order}
    for key, (_, ends) in refs.items():
        require([snap["units"][i]["text"] for i in ends] == corpus()[f"P{key:02}"]["text"])
    local = native.candidates(snap, None)
    c = transport.Client("codex", MODELS["codex"], "experiment")
    plan = agent.Plan(dict(run_id="simulation", mode="agent", policy=True, dates=True), c, snap, local, [])
    return plan, {tuple(i + "@0" for i in ends): k for k, (_, ends) in refs.items()}, local


class Finder:
    def __init__(self, site, t, packet):
        self.p = packet
        self.kind = t
        self.block = f"search{site}{packet.key}"
        self.keys = self.p.entries

    def messages(self):
        m = self.p.messages()
        if self.kind == "wide":
            m[0]["content"] += EXTRA
        return m

    def check(self, raw):
        parsed, _ = self.p.parse(raw)
        return {"request": dict(ok=True, pairs=parsed["requested"])}


class Readback(Trial):
    def __init__(self, site, kind, i, rows, plan):
        self.kind = kind
        self.block = f"recheck{site}b{i}"
        self.structured = kind == "structured"
        self.keys = [a + "~" + b for a, b in rows]
        # The fixed-pair validator expects a per-unit alias for the document.
        # Resolve each alias to its true source, without changing the model input.
        validated = copy(plan)
        src = plan.snap["sources"]
        aliases = {uid: src[u["source"]] for uid, u in plan.snap["units"].items()}
        require(not (set(aliases) & set(src)))
        validated.snap = dict(plan.snap, sources={**src, **aliases})
        self.p = agent.Packet(validated, "judge", str(i), rows)
        require(self.p.messages() == agent.Packet(plan, "judge", str(i), rows).messages())
        self.ctx = {}


def setup():
    record = dict(code=digest((HOME / "discovery.py").read_bytes()), plan=[])
    for i in (0, 1):
        plan, refs, local = source(i)
        record["plan"].append(
            dict(
                learner=digest(local),
                reference=digest(sorted(refs.items())),
                messages=[
                    digest(Finder(i, t, p).messages()) for p in plan.pending() for t in ["current", "wide"]
                ],
            )
        )
    return record


def replay(c, t):
    out = None
    for n in (1, 2):
        f = RUNS / f"{c.name}-{t.kind}-{t.block}-{n}.json"
        if not f.exists():
            break
        r = load(f)
        require(
            not out and r["request"] == digest(t.messages()) and r["keys"] == t.keys and r["model"] == c.model
        )
        if r.get("error") == "KeyError" and (t.kind, t.block) == ("structured", "recheck0b0"):
            # Both historical responses were rejected by the same adapter bug.
            # Accept the FIRST valid receipt under the corrected source lookup.
            checked = t.check(r["response"])
            if all(x["ok"] for x in checked.values()):
                return checked
        if r["valid"]:
            out = t.check(r["response"])
        elif n == 2 and r.get("error") == "span":
            out = t.check(r["response"])
    require(out)
    return out


async def run(live=False):
    verify()
    require(load(HOME / "windows.json") == setup())
    c = (
        transport.resolve(None, "codex", MODELS["codex"])
        if live
        else transport.Client("codex", MODELS["codex"], "offline")
    )

    async def ask(t):
        recovered = (t.kind, t.block) == ("structured", "recheck0b0") and (
            RUNS / "codex-structured-recheck0b0-2.json"
        ).exists()
        v = await deliver(c, t) if live and not recovered else replay(c, t)
        require(v)
        return v

    scores = []
    for site in [0, 1]:
        plan, refs, local = source(site)
        paths = dict(native=plan.menu, current=set(), wide=set())
        for i, p in enumerate(plan.pending()):
            for t in ["wide", "current"] if (i + site) % 2 else ["current", "wide"]:
                res = await ask(Finder(site, t, p))
                paths[t].update(map(tuple, res["request"]["pairs"]))
        paths["union"] = paths["native"] | paths["current"]
        paths["expanded"] = paths["native"] | paths["wide"]
        combined = sorted(paths["expanded"] | paths["current"])
        random.Random(SEED + site + 900).shuffle(combined)
        votes = defaultdict(dict)
        for i, rows in enumerate(agent.batches(combined, agent.BATCH)):
            for t in ["plain", "structured"] if (i + site) % 2 else ["structured", "plain"]:
                v = await ask(Readback(site, t, i, rows, plan))
                votes[t].update((tuple(k.split("~")), item) for k, item in v.items())
        for t, selected in paths.items():
            for j, verdicts in votes.items():
                wanted = {e for e, n in refs.items() if corpus()[f"P{n:02}"]["expect"] != "N"}
                correct = set()
                wrong = []
                unknown = []
                unscored = []
                for e in sorted(selected):
                    outcome = verdicts[e]
                    k = refs.get(e)
                    label = corpus()[f"P{k:02}"]["expect"] if k else None
                    if not outcome["ok"]:
                        unknown.append(k)
                        continue
                    if not k:
                        if outcome["labels"] != ["N"]:
                            unscored.append(list(e))
                        continue
                    if outcome["labels"] == [label]:
                        if label != "N":
                            correct.add(e)
                    elif outcome["labels"] == ["U"]:
                        unknown.append(k)
                    elif outcome["labels"] != ["N"]:
                        wrong.append(k)
                scores.append(
                    dict(
                        site=site,
                        retrieval=t,
                        judge=j,
                        targets=len(wanted),
                        asked=len(selected),
                        selected_target=len(wanted & selected),
                        selection_miss=sorted(refs[e] for e in wanted - selected),
                        judgment_miss=sorted(refs[e] for e in wanted & selected - correct),
                        tp=len(correct),
                        wrong=wrong,
                        unknown=unknown,
                        off_reference=len(selected - set(refs)),
                        unscored_alerts=unscored,
                    )
                )
    return scores


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["freeze", "replay", "live-synthetic-codex"])
    args = parser.parse_args()
    if args.action == "freeze":
        verify()
        write(HOME / "windows.json", setup())
    else:
        print(asyncio.run(run(args.action == "live-synthetic-codex")))
