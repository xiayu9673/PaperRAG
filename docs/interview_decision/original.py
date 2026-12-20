"""Rerun exactly the original visible synthetic R3 text, with role-aware output instructions.
This is a diagnostic after selecting the problematic items, not an independent test.
"""

import argparse
import asyncio
import hashlib
import json
from unittest.mock import patch

from docs.interview_retrieval.r3.run import HIDDEN, create

from . import trial
from .trial import HERE, MODELS, PROMPT, dump, parse, require

SUBSET = {"01": "阶段", "02": "阶段", "03": "人物", "09": "政策", "12": "政策"}


def material(n, mode):
    raw = (HERE.parent / "interview_retrieval/r3/fixed.json").read_bytes()
    require(
        hashlib.sha256(raw).hexdigest() == "135d31744504722a7d342c96be46f68e0a0c81783dbcdad6d25348a34a4399ff"
    )
    records = json.loads(raw)
    docs, cases = create()
    require(
        hashlib.sha256(json.dumps([docs, cases], sort_keys=True).encode()).hexdigest()
        == records[0]["fixture"]
    )
    require(n in SUBSET and mode in ("excerpt", "full"))
    meta = next(t for t in records[1:] if t["n"] == n and t["route"] == "local")
    prior = next(t for t in records[1:] if t["n"] == n and t["route"] == mode)

    def value(k):
        s, i = k.split(".")
        require(0 <= int(i) < 180)
        return docs[int(s[1:])][int(i)]

    ids = dict(zip("LR", meta["ends"], strict=True))
    side = {uid.split(".")[0]: tag for tag, uid in ids.items()}
    cues = (
        meta["candidates"]
        if mode == "excerpt"
        else [f"{s}.{i}" for s in side for i in range(180) if f"{s}.{i}" not in meta["ends"]]
    )
    for i, k in enumerate(cues):
        ids[side[k.split(".")[0]] + str(i + 1)] = k
    q = {"type": SUBSET[n], "rows": {ref: value(k) for ref, k in ids.items()}}
    require(sum(map(len, q["rows"].values())) == prior["chars"] and HIDDEN not in str(q))
    require(("S3" in side) == (SUBSET[n] == "政策") and ("S3" not in side or side["S3"] == "R"))
    return q, ids, meta, prior


def wire(name, i, mode):
    require(name == "r3" and i in range(5))
    n = list(SUBSET)[i]
    q, _, _, _ = material(n, mode)
    system = PROMPT.replace("L 是模拟条款，R 是办理陈述", "R 是模拟条款，L 是办理陈述").replace(
        "L1/R1 是各自主句的补证", "L或R后加数字的是同侧其他段，每题最多引用两条补证"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": dump({"1": q})}], {"1": n}


def totals():
    out = []
    for i, n in enumerate(SUBSET):
        for m in ["excerpt", "full"]:
            answers, rec = trial.results("codex", "r3", i, m)
            require(rec)
            q, ids, meta, prior = material(n, m)
            try:
                op = parse(q, answers[n])
            except (ValueError, KeyError, TypeError, IndexError):
                op = dict(kind="X", used=[])
            cited = [ids[k] for k in op["used"]]
            out.append(
                dict(
                    case=n,
                    scope=m,
                    expected=meta["label"],
                    required=meta["wanted"],
                    old_raw=prior["reported"],
                    old_final=prior["kind"],
                    complete=set(meta["wanted"]) <= set(ids.values()),
                    new=op,
                    cited=cited,
                    covered=set(meta["wanted"]) <= set(cited),
                    chars=prior["chars"],
                )
            )
    return out


async def call():
    from paper_rag.review_eval import transport

    driver = transport.resolve(None, "codex", MODELS["codex"])
    for i in range(5):
        for mode in ["excerpt", "full"] if i % 2 else ["full", "excerpt"]:
            ok = await trial.run("codex", "r3", i, mode, driver)
            if not ok:
                print("unavailable", i, mode)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--fictional-codex", action="store_true")
    cli.add_argument("--store", action="store_true")
    p = cli.parse_args()
    with patch.object(trial, "pack", wire):
        if p.fictional_codex:
            asyncio.run(call())
        data = totals()
    path = HERE / "original.json"
    if p.store:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    else:
        require(json.loads(path.read_bytes()) == data)
    for q in data:
        print(q["case"], q["scope"], q["old_final"], q["new"]["kind"], q["new"].get("reason"), q["covered"])
