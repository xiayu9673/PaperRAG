"""Exploratory one-step gap retrieval. Selection sees only approved source text and prior model output."""

from __future__ import annotations

import asyncio
import json
import random
import re
import sys
import time
from collections import Counter
from types import SimpleNamespace

from .agent_trial import CLIENTS, PANEL_ORDER, check, digest, once, parse
from .confirm import material, message
from .confirm import path as freshfile
from .fixture import ROOT, build, encode, write
from .refine import compose
from .refine import path as firstfile
from .retrieve import NOISE, facets, grams
from .score import row, summary


def read(task):
    fresh = task in ("E", "F")
    arm = "check"
    if fresh:
        s, q, alias, keys, gold = material(task)
        msg, opts = message(task, arm)
        first = freshfile(task, arm)
    else:
        s, q, alias, keys, gold = build(*task)
        msg, opts = compose(task, arm)
        first = firstfile(task, arm)
    rec = json.loads(first.read_bytes())
    check(rec["sha"] == digest(msg) and rec["attempts"][-1]["status"] == "ok")
    prior = parse(rec["attempts"][-1]["raw"], arm, opts)
    return s, q, alias, keys, gold, msg, prior


def widen(text, heads, query, prior, used):
    # No target positions, selected reference labels or hidden rows.
    lab, ids, side, kind = prior
    if kind == "额度" or (lab != "U" and ids):
        return []
    sides = [side] if side in ("L", "R") else ["L", "R"]
    result = []
    features = grams(query[0]) | grams(query[1])
    for src in sides:

        def utility(k):
            t = text[k]
            overlap = features & grams(t)
            terms = sum(len(g) for g in overlap if not re.search(r"\d", g))
            types = facets(t)
            return 8 * (kind in types) + min(20, terms) + 2 * bool(types) - 9 * bool(NOISE.search(t))

        pool = [
            k for k in text if k not in heads and k not in used and k.startswith(src) and len(text[k]) <= 420
        ]
        values = sorted(pool, key=lambda k: (-utility(k), k))
        result.extend([k for k in values if utility(k) > 0][: 6 // len(sides)])
    return result


def packet(task):
    snap, q, alias, keys, _, msg, prior = read(task)
    d = json.loads(msg[1]["content"])
    text = {alias[k]: v["text"] for k, v in snap["units"].items()}
    heads = {alias[k] for pair in q.values() for k in pair}
    subset = {}
    opts = {}
    for i, key in keys.items():
        used = d["rows"][i]
        extra = widen(text, heads, d["pairs"][i], prior[i], set(used))
        if not extra:
            continue
        seq = list(used) + extra
        check(len(seq) == len(set(seq)) <= 12 and not set(seq) & heads)
        random.Random("retry" + task + key).shuffle(seq)
        opts[i] = seq
        subset[i] = {k: text[k] for k in seq}
    d["rows"] = subset
    d["pairs"] = {i: v for i, v in d["pairs"].items() if i in subset}
    msg[1]["content"] = encode(d)
    return msg, opts


def answer(raw, opts):
    s = raw.strip()
    fence = chr(96) * 3
    if s.startswith(fence) and s.endswith(fence):
        s = s[3:-3].removeprefix("json").strip()
    obj = json.loads(s, object_pairs_hook=once)
    check(isinstance(obj, dict) and set(obj) == set(opts))
    # Reuse the exact primary parser on the subset; synthetic empty fillers are never scored.
    for k in map(str, range(1, 9)):
        if k not in obj:
            obj[k] = ["U", [], "B", "范围"]
    parsed = parse(encode(obj), "check", {k: opts.get(k, []) for k in obj})
    return {k: parsed[k] for k in opts}


def path(task):
    return ROOT / f"runs/expand-{task}.json"


async def run(queue):
    from paper_rag.review_eval import transport

    driver = transport.resolve(None, "codex", CLIENTS["codex"])
    for task in (PANEL_ORDER + ["E", "F"])[queue::2]:
        f = path(task)
        if f.exists():
            continue
        msg, opts = packet(task)
        record = dict(client=driver.name, model=driver.model, task=task, sha=digest(msg), attempts=[])
        if opts:
            for i in range(2):
                a = {}
                start = time.monotonic()
                try:
                    raw, meta = await asyncio.wait_for(
                        transport.deliver(driver, SimpleNamespace(messages=lambda: msg), None), timeout=195
                    )
                    a.update(raw=raw, reported=meta.get("reported"), usage=meta.get("usage"))
                    answer(raw, opts)
                    a["status"] = "ok"
                except Exception as e:
                    a.update(status="invalid" if "raw" in a else "transport", error=type(e).__name__)
                a["sec"] = round(time.monotonic() - start, 2)
                print(task, len(opts), a["status"], a["sec"], flush=True)
                record["attempts"].append(a)
                if a["status"] == "ok":
                    break
        write(f, record)


def score():
    result = {}
    for name, tasks in (("main", PANEL_ORDER), ("fresh", ["E", "F"])):
        out = []
        stats = Counter()
        for task in tasks:
            s, q, aliases, keys, gold, primary, prior = read(task)
            rev = {v: k for k, v in aliases.items()}
            pool = json.loads(primary[1]["content"])["rows"]
            msg, opts = packet(task)
            record = json.loads(path(task).read_bytes())
            check(record["sha"] == digest(msg))
            attempts = record["attempts"]
            stats["triggers"] += len(opts)
            stats["requests"] += len(attempts)
            stats["chars"] += len(msg[1]["content"]) * len(attempts)
            stats["seconds"] += sum(x["sec"] for x in attempts)
            ans = {}
            if attempts and attempts[-1]["status"] == "ok":
                ans = answer(attempts[-1]["raw"], opts)
            for i, k in keys.items():

                def make(data, candidates):
                    kind, ids, side, why = data
                    return row(
                        task,
                        k,
                        s,
                        q[k],
                        gold[k],
                        [kind, [rev[v] for v in ids], side, why],
                        [rev[v] for v in candidates],
                    )

                previous = make(prior[i], pool[i])
                last = make(ans[i], opts[i]) if i in ans else previous.copy()
                last["triggered"] = i in opts
                if last["success"] != previous["success"]:
                    stats["improved" if last["success"] else "worse"] += 1
                out.append(last)
        stats["seconds"] = round(stats["seconds"], 2)
        result[name] = dict(counts=summary(out), resources=stats, rows=out)
        print(name, stats, summary(out))
    write(ROOT / "expanded.json", result)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--synthetic-only" and sys.argv[2] in ("0", "1"):
        asyncio.run(run(int(sys.argv[2])))
    elif len(sys.argv) == 1:
        score()
    else:
        raise SystemExit("No external inputs")
