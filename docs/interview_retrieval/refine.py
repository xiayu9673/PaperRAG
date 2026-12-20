"""Exploratory ablations. Rank on subject phrases, then compare the same menu with a stricter sufficiency task."""

import asyncio
import json
import math
import random
import re
import sys
import time
from collections import Counter
from types import SimpleNamespace

from .agent_trial import CLIENTS, PANEL_ORDER, check, digest, pack, parse
from .fixture import ROOT, build, encode, write

CONDITION = """在决定标签前，先在所给原句中找每项必要条件的明示依据，再找相反读法。时间比较要先证明同一主体、同一阶段，不能从动词相似猜测。数量要分清计划与最终实收、单户与合计、人员归属。规定要核验适用对象、时效、例外与办理行为是否同一事项，不能从事件发生日推断规定已生效。若某端只有相似复述、反问、草案或其他事项，把缺口记在缺少条件的那一端，不指向提供线索的那端。混用词义或推断未写明的条件均应留待核。主句已说明所有条件或有明确排除依据时不要机械多要材料。不得因为见到候选就必须选。不要输出推理过程，仍严格使用同一格式。"""


def words(text):
    # Numbers are retained in the evidence and in the original scorer; excluded only from this subject channel.
    groups = re.findall(r"[\u3400-\u9fff]+", text)
    return {s[i : i + n] for s in groups for n in (2, 3, 4) for i in range(len(s) - n + 1)}


def focus(s, pairs, ranks):
    text = {k: u["text"] for k, u in s["units"].items()}
    blocked = {k for v in pairs.values() for k in v}
    terms = {k: words(t) for k, t in text.items()}
    count = Counter(t for ks in terms.values() for t in ks)

    def weight(t):
        return (len(t) - 1) * math.log((len(text) + 1) / (1 + count[t]))

    def total(xs):
        return math.fsum(weight(t) for t in sorted(xs))

    out = {}
    for key, edge in pairs.items():
        result = []
        shared = terms[edge[0]] & terms[edge[1]]
        for main in edge:
            ids = [
                k
                for k in text
                if s["units"][k]["source"] == s["units"][main]["source"]
                and k not in blocked
                and len(text[k]) <= 420
            ]
            preferred = [k for k in ranks[key]["weighted6"] if k in ids]

            def grade(k):
                overlap = total(shared & terms[k]) * 2 + total(terms[main] & terms[k])
                norm = total(terms[k]) ** 0.36 or 1
                factor = 0.22 if re.search("？|\\?|问卷|草稿|征求意见|旧稿|未归档", text[k]) else 1
                return factor * overlap / norm + (1.5 / (1 + preferred.index(k)) if k in preferred else 0)

            picked = []
            for n in range(3):

                def utility(k):
                    repeat = max(
                        (len(terms[k] & terms[v]) / max(1, len(terms[k] | terms[v])) for v in picked),
                        default=0,
                    )
                    return grade(k) * (1 - repeat * 0.8)

                pick = min((k for k in ids if k not in picked), key=lambda k: (-utility(k), k))
                picked.append(pick)
            result.extend(picked)
        out[key] = result
    return out


def compose(task, arm):
    check(arm in ("topic", "check"))
    s, pairs, alias, mapping, _ = build(*task)
    scores = json.loads((ROOT / "shortlists.json").read_bytes())[task]
    ranked = focus(s, pairs, scores)
    msg, allowed = pack(task, "even")
    user = json.loads(msg[1]["content"])
    for i, key in mapping.items():
        order = ranked[key]
        random.Random(task + "-" + i + "-997").shuffle(order)
        user["rows"][i] = {alias[k]: s["units"][k]["text"] for k in order}
        allowed[i] = list(user["rows"][i])
        check(len(allowed[i]) == 6)
    msg[1]["content"] = encode(user)
    if arm == "check":
        msg[0]["content"] += "\n" + CONDITION
    return msg, allowed


def path(task, arm):
    return ROOT / f"runs/extra-{arm}-{task}.json"


async def run(arm):
    from paper_rag.review_eval import transport

    driver = transport.resolve(None, "codex", CLIENTS["codex"])
    order = PANEL_ORDER if arm == "topic" else PANEL_ORDER[::-1]
    for task in order:
        f = path(task, arm)
        if f.exists():
            continue
        msg, opts = compose(task, arm)
        rec = dict(client=driver.name, model=driver.model, task=task, arm=arm, sha=digest(msg), attempts=[])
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
            rec["attempts"].append(a)
            print(task, arm, i, a["status"], a["sec"], flush=True)
            if a["status"] == "ok":
                break
        write(f, rec)


def score():
    from .score import row, summary

    result = {}
    for arm in ("topic", "check"):
        rows = []
        sec = chars = attempts = 0
        for task in PANEL_ORDER:
            msg, opts = compose(task, arm)
            rr = json.loads(path(task, arm).read_bytes())
            check(rr["sha"] == digest(msg) and rr["model"] == CLIENTS["codex"])
            last = rr["attempts"][-1]
            attempts += len(rr["attempts"])
            sec += sum(t["sec"] for t in rr["attempts"])
            chars += len(msg[1]["content"]) * len(rr["attempts"])
            a = parse(last["raw"], arm, opts) if last["status"] == "ok" else {}
            s, pairs, alias, mapping, gold = build(*task)
            ids = {v: k for k, v in alias.items()}
            for i, k in mapping.items():
                pred = None
                if i in a:
                    label, vs, side, kind = a[i]
                    pred = [label, [ids[t] for t in vs], side, kind]
                rows.append(row(task, k, s, pairs[k], gold[k], pred, [ids[t] for t in opts[i]]))
        result[arm] = dict(
            counts=summary(rows), rows=rows, requests=attempts, seconds=round(sec, 2), chars=chars
        )
        print(arm, summary(rows))
    write(ROOT / "extra.json", result)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--synthetic-only" and sys.argv[2] in ("topic", "check"):
        asyncio.run(run(sys.argv[2]))
    elif len(sys.argv) == 1:
        score()
    else:
        raise SystemExit("Invalid mode")
