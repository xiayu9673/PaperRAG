"""Additional same-client stress check. Does not replace an unavailable other provider."""

import argparse
import asyncio
import json
from unittest.mock import patch

from . import silent, trial
from .score import BAD, marks
from .trial import HERE, MODELS, parse, require

CHECK = """本次独立验证，不参考其他判断。对每个拟定结论，先检查它依赖的前提是否都有正面依据。设想另一种能改变比较结果的解释，若两个解释都符合已经给出的文字，说明缺了哪条连接，返回待核。不要因为文中没有明说存疑而认为证据已齐。由已有事实独立排除的题仍应明确排除。不能把未写出来的前提填入引文，不能以可能解释代替明示条件。按上面约定的 JSON 返回，不要输出分析。"""


def wire(name, i, mode):
    require(name == "counter" and mode == "audit")
    pack, m = silent.wire("silent", i, "plain")
    pack[0]["content"] += "\n" + CHECK
    return pack, m


async def run():
    from paper_rag.review_eval import transport

    model = transport.resolve(None, "codex", MODELS["codex"])
    for i in (1, 0):
        await trial.run("codex", "counter", i, "audit", model)


def grade():
    data, gold = silent.read()
    out = {}
    for i in (0, 1):
        r, rec = trial.results("codex", "counter", i, "audit")
        require(rec)
        for k in wire("counter", i, "audit")[1].values():
            try:
                op = parse(data[k], r[k])
            except (TypeError, KeyError, ValueError, IndexError):
                op = BAD
            out[k] = dict(op=op, score=marks(gold[k], op))
    return out


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--fictional-codex", action="store_true")
    cli.add_argument("--store", action="store_true")
    opts = cli.parse_args()
    with patch.object(trial, "pack", wire):
        if opts.fictional_codex:
            asyncio.run(run())
        rows = grade()
    dest = HERE / "counter.json"
    if opts.store:
        dest.write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    else:
        require(rows == json.loads(dest.read_bytes()))
    print(
        {
            flag: sum(r["score"][flag] for r in rows.values())
            for flag in ["label", "integrated", "gap_decided", "wrong_hold", "invalid"]
        }
    )
    print("mismatch", [k for k, r in rows.items() if not r["score"]["integrated"]])
