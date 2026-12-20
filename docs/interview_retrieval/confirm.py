"""Fresh stress set with implicit references. All texts fictional. No source arguments for the client."""

import asyncio
import json
import random
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from .agent_trial import ALL, CLIENTS, COMMON, JUDGE, MENU, check, digest, parse
from .fixture import ROOT, background, encode, sha, write
from .rank import compute
from .refine import CONDITION, focus
from .score import prediction, row, summary

LOCK = "a255febc59badea54f7fb3ee3c6d77a675298958362ac4e5ef68903fda95f8df"


def material(site):
    data = (ROOT / "confirm.txt").read_bytes()
    check(sha(data) == LOCK and site in "EF" and len(site) == 1)
    rng = random.Random(9853 + ord(site))
    units = {}
    sources = {}
    alias = {}
    queries = {}
    targets = {}
    free = {}
    for side in "LR":
        keys = []
        slots = list(range(192))
        numbers = rng.sample(range(100, 999), len(slots))
        for i in slots:
            key = side + str(i)
            t = background(rng, i)
            units[key] = dict(source=side, text=t, unit=i, location=str(i), speaker="", segment=key)
            alias[key] = side + str(numbers[i])
            keys.append(key)
        policy = site == "F" and side == "L"
        sources[side] = dict(
            edition="policy" if policy else "original",
            date="",
            group="" if policy else side,
            rev="demo",
            units=keys,
        )
        free[side] = slots
    for line in data.decode().splitlines():
        if not line.startswith(site):
            continue
        key, label, x, y, spec, dl, dr = line.split("|")
        ends = []
        for side, t, noise in (("L", x, dl), ("R", y, dr)):
            pos = rng.choice([i for i in free[side] if 3 < i < 188])
            free[side] = [j for j in free[side] if abs(j - pos) > 3]
            units[side + str(pos)]["text"] = t
            units[side + str(pos + 1)]["text"] = noise
            ends.append(side + str(pos))
        queries[key] = ends
        want = []
        gap = ["-", "-"]
        for ref in spec.split(";") if spec != "-" else []:
            tag, kind, clue = ref.split(".", 2)
            side = tag[-1]
            if tag.startswith("?"):
                gap = [side, kind]
                continue
            main = int(ends["LR".index(side)][1:])
            pos = rng.choice([i for i in free[side] if abs(i - main) >= 45])
            free[side] = [i for i in free[side] if abs(i - pos) > 2]
            units[side + str(pos)]["text"] = clue
            want.append(side + str(pos))
        targets[key] = dict(label=label, wanted=want, natural=label == "U", gap=gap)
    order = list(queries)
    rng.shuffle(order)
    return (
        dict(sources=sources, units=units, terms=False),
        queries,
        alias,
        {str(i): k for i, k in enumerate(order, 1)},
        targets,
    )


def ranks(cache):
    from paper_rag.embedder import LocalEmbedder
    from paper_rag.model_cache import default_cache_status
    from paper_rag.reranker import LocalReranker

    assert all(default_cache_status(cache).values())
    model = LocalEmbedder(cache_dir=cache, idle_unload_seconds=0)
    bge = LocalReranker(cache_dir=cache, idle_unload_seconds=0)
    result = {}
    for g in "EF":
        s, q, *_ = material(g)
        texts = sorted({u["text"] for u in s["units"].values()}, key=len)
        v = {}
        for i in range(0, len(texts), 64):
            batch = texts[i : i + 64]
            v.update(zip(batch, model.embed_documents(batch), strict=True))
        result[g] = compute(s, q, v, bge.score)
        print(g, len(texts), flush=True)
    write(ROOT / "confirm-lists.json", result)


def message(site, arm):
    check(arm in ("full", "even", "topic", "check"))
    s, pairs, alias, mapping, _ = material(site)
    ranks = json.loads((ROOT / "confirm-lists.json").read_bytes())[site]
    texts = {k: v["text"] for k, v in s["units"].items()}
    eligible = set(texts) - {k for v in pairs.values() for k in v}
    user = dict(
        left="政策" if site == "F" else "访谈",
        right="访谈",
        pairs={i: [texts[k] for k in pairs[key]] for i, key in mapping.items()},
    )
    if arm == "full":
        user["rows"] = {alias[k]: v for k, v in texts.items() if k in eligible}
        opts = {i: list(user["rows"]) for i in mapping}
    else:
        plan = (
            focus(s, pairs, ranks)
            if arm in ("topic", "check")
            else {k: v["weighted6"] for k, v in ranks.items()}
        )
        opts = {}
        user["rows"] = {}
        for i, k in mapping.items():
            keys = plan[k].copy()
            check(len(keys) == 6 and set(keys) <= eligible)
            random.Random(site + "-" + i + "-997").shuffle(keys)
            user["rows"][i] = {alias[x]: texts[x] for x in keys}
            opts[i] = list(user["rows"][i])
    system = COMMON + (ALL if arm == "full" else MENU) + JUDGE + ("\n" + CONDITION if arm == "check" else "")
    return [dict(role="system", content=system), dict(role="user", content=encode(user))], opts


def path(site, arm):
    return ROOT / f"runs/fresh-{site}-{arm}.json"


async def run(site):
    from paper_rag.review_eval import transport

    driver = transport.resolve(None, "codex", CLIENTS["codex"])
    for arm in ["full", "topic", "even", "check"] if site == "E" else ["check", "even", "topic", "full"]:
        f = path(site, arm)
        if f.exists():
            continue
        msg, opts = message(site, arm)
        rec = dict(client=driver.name, model=driver.model, site=site, arm=arm, sha=digest(msg), attempts=[])
        for i in range(2):
            t = time.monotonic()
            a = {}
            try:
                raw, meta = await asyncio.wait_for(
                    transport.deliver(driver, SimpleNamespace(messages=lambda: msg), None), timeout=195
                )
                a.update(raw=raw, reported=meta.get("reported"), usage=meta.get("usage"))
                parse(raw, arm, opts)
                a["status"] = "ok"
            except Exception as exc:
                a.update(status="invalid" if "raw" in a else "transport", error=type(exc).__name__)
            a["sec"] = round(time.monotonic() - t, 2)
            print(site, arm, i, a["status"], a["sec"], flush=True)
            rec["attempts"].append(a)
            if a["status"] == "ok":
                break
        write(f, rec)


def score():
    result = {}
    for arm in ("bounded", "flex", "full", "even", "topic", "check"):
        data = []
        chars = 0
        seconds = 0
        for site in "EF":
            s, pairs, alias, mapping, gold = material(site)
            native = json.loads((ROOT / "confirm-lists.json").read_bytes())[site]
            reverse = {v: k for k, v in alias.items()}
            if arm in ("bounded", "flex"):
                for key, edge in pairs.items():
                    ids = native[key][arm]
                    pred = prediction(s, edge, ids, arm == "bounded" and native[key]["blocked"])
                    data.append(row(site, key, s, edge, gold[key], pred, ids))
                continue
            msg, opts = message(site, arm)
            rr = json.loads(path(site, arm).read_bytes())
            check(rr["sha"] == digest(msg) and rr["model"] == CLIENTS["codex"])
            last = rr["attempts"][-1]
            seconds += sum(a["sec"] for a in rr["attempts"])
            chars += len(msg[1]["content"]) * len(rr["attempts"])
            ans = parse(last["raw"], arm, opts) if last["status"] == "ok" else {}
            for i, k in mapping.items():
                pred = None
                if i in ans:
                    label, ids, side, kind = ans[i]
                    pred = [label, [reverse[z] for z in ids], side, kind]
                data.append(row(site, k, s, pairs[k], gold[k], pred, [reverse[z] for z in opts[i]]))
        result[arm] = dict(counts=summary(data), rows=data, chars=chars, seconds=round(seconds, 2))
        print(arm, summary(data))
    write(ROOT / "fresh.json", result)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--synthetic-only" and sys.argv[2] in ("E", "F"):
        asyncio.run(run(sys.argv[2]))
    elif len(sys.argv) == 3 and sys.argv[1] == "--lists":
        ranks(Path(sys.argv[2]).resolve())
    elif len(sys.argv) == 1:
        score()
    else:
        raise SystemExit("No other input accepted")
