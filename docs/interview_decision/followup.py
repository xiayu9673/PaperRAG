"""Exploratory follow-up. Reuse the original protocol and locked synthetic-only transport."""

from __future__ import annotations

import argparse
import asyncio
import json
import random

from . import trial
from .rules import verdict
from .score import marks, summary
from .trial import GROUPS, HERE, MODELS, PROMPT, digest, dump, parse, require

LOCK = "80fc8911f79d2182740a17f9f68612076a589bd035df9873b2720704ff31cc9b"
INSTRUCTION = """本机把角色依据和要补问的端别分开。先定比较是否成立。再看哪一端应当补问。缺口端只表示最先查问哪侧，不表示两端关系的性质。若一端说没记下、答不出、资料确有缺漏或只提问未获回答，填这一端，不能因为身份或阶段要跨两边核对就填 B。两端都没有定位线索才填 B。区分提问和被明确纠正的说法，核对例外到底修改哪条义务。独立排除已充分时，不因无关字段缺失退回。请引用决定结论所需的最小原文集合。"""


def read():
    text = (HERE / "challenge.txt").read_text(encoding="utf-8")
    require(digest(text) == LOCK)
    qs = {}
    answers = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        if line.startswith("@"):
            k, x, y = line[1:].split("|")
            continue
        _, a, b, r, person, side, cited = line.split("|")
        rows = dict(L=x, R=y)
        for s, val in zip("LR", (a, b), strict=True):
            if val != "-":
                for j, t in enumerate(val.split("~"), 1):
                    rows[s + str(j)] = t
        qs[k] = dict(type=GROUPS[k[0]], rows=rows)
        answers[k] = verdict(r, person, side, cited.split(","))
        require(set(cited.split(",")) <= rows.keys())
    require(len(qs) == 16)
    return qs, answers


def wire(name, i, mode):
    require(name == "challenge" and mode in ("plain", "roles") and i in (0, 1))
    data, _ = read()
    rng = random.Random(3609 + i)
    keys = [k for k in data if int(k[1:]) % 2 == i]
    rng.shuffle(keys)
    m = dict(zip(map(str, rng.sample(range(101, 999), len(keys))), keys, strict=True))
    out = {}
    for slot, k in m.items():
        op = data[k]
        out[slot] = op
        if mode == "roles":
            op["角色"] = {
                code: ("模拟条款" if op["type"] == "政策" and code.startswith("L") else "口述")
                + ("补充" if len(code) > 1 else "主句")
                for code in op["rows"]
            }
    policy = PROMPT.replace("L1/R1", "L1、L2、R1、R2")
    if mode == "roles":
        policy += "\n" + INSTRUCTION
    return [dict(role="system", content=policy), dict(role="user", content=dump(out))], m


def assess():
    qs, gold = read()
    result = {}
    for mode in ("plain", "roles"):
        values = {}
        seconds = 0.0
        chars = 0
        for i in (0, 1):
            replies, meta = trial.results("codex", "challenge", i, mode)
            if meta is None:
                raise FileNotFoundError("No receipt")
            seconds += sum(a["seconds"] for a in meta["attempts"])
            chars += (meta["user_chars"] + meta["system_chars"]) * len(meta["attempts"])
            for k in wire("challenge", i, mode)[1].values():
                try:
                    op = parse(qs[k], replies[k])
                except (TypeError, KeyError, IndexError, ValueError):
                    op = dict(kind="X", used=[])
                values[k] = {"expected": gold[k], "answer": op, "score": marks(gold[k], op)}
        result[mode] = dict(
            seconds=round(seconds, 2),
            chars=chars,
            rows=values,
            stats=summary({k + "#": v["score"] for k, v in values.items()}),
        )
        print(mode, result[mode]["stats"])
    return result


async def run():
    from paper_rag.review_eval import transport

    driver = transport.resolve(None, "codex", MODELS["codex"])
    for i in [0, 1]:
        for mode in ["plain", "roles"] if i == 0 else ["roles", "plain"]:
            await trial.run("codex", "challenge", i, mode, driver)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--fictional-codex", action="store_true")
    cli.add_argument("--store", action="store_true")
    cfg = cli.parse_args()
    from unittest.mock import patch

    with patch.object(trial, "pack", wire):
        if cfg.fictional_codex:
            asyncio.run(run())
        outcome = assess()
    dest = HERE / "additional.json"
    if cfg.store:
        dest.write_text(json.dumps(outcome, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    else:
        require(json.loads(dest.read_bytes()) == outcome)
