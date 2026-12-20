"""A follow-up stress panel with new utterances, frozen native code, and a fresh union review."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from paper_rag.review_eval import transport

from .. import dataset, score
from ..native import solve
from ..protocol import (
    MODELS,
    ROOT,
    Session,
    encode,
    filehash,
    insist,
    read,
    sha,
    verify,
)
from ..run import call

BASE = ROOT / "dense"
STAMP = "5b6ebafc6caf39eceb0bf6d49425af9d5df385587be554c4e9f8da06fe7a3a98"


@contextmanager
def alternate():
    previous = dataset.ROOT, score.ROOT
    dataset.ROOT = score.ROOT = BASE
    try:
        yield
    finally:
        dataset.ROOT, score.ROOT = previous


def freeze(cache):
    insist(not (BASE / "runs").exists() and not (BASE / "frozen.json").exists())
    with alternate(), dataset.studio() as (_, core, d, sources):
        data, gold, loc = dataset.extract(core, d, sources)
        assert set(data) == {"09", "10", "11", "12"}
        for name, body in [
            ("inputs", data),
            ("reference", gold),
            ("locations", loc),
            ("native", solve(data, cache)),
        ]:
            dataset.write(name + ".json", body)
    d = {
        n: filehash(BASE / n)
        for n in ["cases.txt", "inputs.json", "reference.json", "locations.json", "native.json", "extra.md"]
    }
    stamp = sha(encode(d))
    insist(STAMP == "DENSE_" + "LOCK")
    runner = BASE / "extra.py"
    runner.write_text(runner.read_text("utf8").replace(STAMP, stamp), encoding="utf8")
    obj = {
        "locked": datetime.now(timezone.utc).isoformat(),
        "files": d,
        "stamp": stamp,
        "script": filehash(runner),
        "primary": verify()["stamp"],
    }
    (BASE / "frozen.json").write_text(encode(obj) + "\n", encoding="utf8")
    print("Second panel locked", stamp)


def check():
    reg = read(BASE / "frozen.json")
    insist(reg["primary"] == verify()["stamp"] and sha(encode(reg["files"])) == reg["stamp"] == STAMP)
    for name, value in reg["files"].items():
        insist(filehash(BASE / name) == value)
    insist(filehash(BASE / "extra.py") == reg["script"])


async def live():
    check()
    data = read(BASE / "inputs.json")
    native = read(BASE / "native.json")["projects"]
    client = transport.resolve(None, "codex", MODELS["codex"])
    pool = asyncio.Semaphore(2)
    for sub in (BASE / "runs", BASE / "union" / "runs"):
        sub.mkdir(parents=True, exist_ok=True)

    async def one(p):
        async with pool:
            check()
            a = await call(client, Session(p, 1, data[p], "find"), BASE / "runs", "live")
            table = native[p]["menu"]
            order = ["agent", "joint", "union"]
            rotation = int(p) % 3
            for job in order[rotation:] + order[:rotation]:
                check()
                if (BASE / "runs" / "STOP").exists():
                    break
                if a is None and job != "joint":
                    continue
                links = a if job == "agent" else table if job == "joint" else sorted(set(a) | set(table))
                if not links:
                    continue
                session = Session(p, 1, data[p], "agent" if job == "agent" else "joint", links)
                folder = (BASE / "union" if job == "union" else BASE) / "runs"
                await call(client, session, folder, "live")

    await asyncio.gather(*(one(p) for p in data))


def report():
    check()
    native = read(BASE / "native.json")["projects"]
    groups = {k: [] for k in ["native", "agent", "joint", "union"]}
    with alternate(), dataset.studio() as (_, core, d, sources):
        data, gold, loc = dataset.extract(core, d, sources)
        assert (
            data == read(BASE / "inputs.json")
            and gold == read(BASE / "reference.json")
            and loc == read(BASE / "locations.json")
        )
        for p, v in data.items():
            score.ROOT = BASE
            a, calls = score.outcome("codex", Session(p, 1, v, "find"))
            insist(a is not None)
            tab = native[p]
            groups["native"].append(
                score.evaluate(p, d[p], "native", tab["menu"], tab["verdicts"], [], sources)
            )
            for job, menu in [
                ("agent", a),
                ("joint", tab["menu"]),
                ("union", sorted(set(a) | set(tab["menu"]))),
            ]:
                score.ROOT = BASE / "union" if job == "union" else BASE
                answers, logs = (
                    score.outcome("codex", Session(p, 1, v, "agent" if job == "agent" else "joint", menu))
                    if menu
                    else ({}, [])
                )
                insist(answers is not None)
                groups[job].append(
                    score.evaluate(
                        p, d[p], job, menu, answers, ([] if job == "joint" else calls) + logs, sources
                    )
                )
        for src in sources.values():
            src.assert_current()
    return dict(results=groups, scores={k: score.metrics(v) for k, v in groups.items()})


if __name__ == "__main__":
    opts = argparse.ArgumentParser()
    opts.add_argument("task", choices=["freeze", "live-synthetic", "score"])
    opts.add_argument("--cache", type=Path)
    opts.add_argument("--export", action="store_true")
    opt = opts.parse_args()
    if opt.task == "freeze":
        freeze(opt.cache.resolve())
    elif opt.task == "live-synthetic":
        asyncio.run(live())
    else:
        res = report()
        for k, r in res["scores"].items():
            print(k, r["n"], r["proposed"], r["tp"], r["fp"], r["critical_ok"])
        if opt.export:
            (BASE / "scores.json").write_text(encode(res) + "\n", encoding="utf8")
