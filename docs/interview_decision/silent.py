"""No missing-data cue experiment. Never send any model the other client's result."""

import argparse
import asyncio
import random
from unittest.mock import patch

from . import trial
from .rules import verdict
from .trial import GROUPS, HERE, MODELS, digest, dump, require

LOCK = "a124beebab3d6daae0d70affe42a9fbccd75d5ccae4c125744b328bd454f342d"


def read():
    t = (HERE / "silent.txt").read_text(encoding="utf-8")
    require(digest(t) == LOCK)
    data = {}
    gold = {}
    for row in t.splitlines():
        if not row or row.startswith("#"):
            continue
        if row.startswith("@"):
            family, l, r = row[1:].split("|")
            continue
        v, x, y, reason, who, side, ids = row.split("|")
        k = family + v
        data[k] = dict(type=GROUPS[k[0]], rows=dict(L=l, R=r, L1=x, R1=y))
        gold[k] = verdict(reason, who, side, ids.split(","))
    require(len(data) == 16)
    return data, gold


def wire(name, i, mode):
    require(name == "silent" and mode == "plain" and i in (0, 1))
    data, _ = read()
    rng = random.Random(1101)
    pairs = [sorted(k for k in data if k.startswith(family)) for family in sorted({k[:-1] for k in data})]
    for pair in pairs:
        rng.shuffle(pair)
    keys = [p[i] for p in pairs]
    rng.shuffle(keys)
    mapping = dict(zip(map(str, rng.sample(range(101, 999), 8)), keys, strict=True))
    return [
        dict(role="system", content=trial.PROMPT),
        dict(role="user", content=dump({x: data[k] for x, k in mapping.items()})),
    ], mapping


async def send(client):
    from paper_rag.review_eval import transport

    driver = transport.resolve(None, client, MODELS[client])
    with patch.object(trial, "pack", wire):
        for i in [0, 1] if client == "codex" else [1, 0]:
            await trial.run(client, "silent", i, "plain", driver)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--fictional", choices=list(MODELS))
    args = cli.parse_args()
    if args.fictional:
        asyncio.run(send(args.fictional))
    else:
        for i in (0, 1):
            print(i, digest(dump(wire("silent", i, "plain")[0])))
