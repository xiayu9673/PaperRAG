"""Post hoc retrieval stress test. No changes to the frozen main procedure."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import nullcontext
from datetime import datetime, timezone

from paper_rag.review_eval import transport

from . import dataset, score
from .dense.extra import alternate, check
from .native import shortlist
from .protocol import MODELS, ROOT, Session, encode, filehash, insist, read, verify
from .run import call

WIDE = ROOT / "wide"


def planning():
    verify()
    check()
    result = {}
    for prefix in ("", "dense/"):
        for p, native in read(prefix + "native.json")["projects"].items():
            result[p] = shortlist(native["features"], 2, "vec")
    return result


def freeze():
    WIDE.mkdir(exist_ok=True)
    name = WIDE / "scope.json"
    if name.exists():
        raise ValueError("已冻结")
    scope = dict(
        time=datetime.now(timezone.utc).isoformat(),
        sha=filehash(ROOT / "wide.py"),
        base=verify()["stamp"],
        extra=read("dense/frozen.json")["stamp"],
        menus=planning(),
        note="探索性补跑。看过候选上限后选择本机向量前二，仅比较原始八组及追加四组在相同判读提示下的成本与漏检。不是独立验证集。每个项目一次 Codex 请求，结构无效可补一次。",
    )
    name.write_text(encode(scope) + "\n", encoding="utf8")


def locked():
    reg = read(WIDE / "scope.json")
    insist(
        filehash(ROOT / "wide.py") == reg["sha"]
        and reg["base"] == verify()["stamp"]
        and reg["extra"] == read("dense/frozen.json")["stamp"]
        and reg["menus"] == planning()
    )
    return reg["menus"]


async def live():
    menus = locked()
    data = {**read("inputs.json"), **read("dense/inputs.json")}
    client = transport.resolve(None, "codex", MODELS["codex"])
    gate = asyncio.Semaphore(3)
    folder = WIDE / "runs"
    folder.mkdir(exist_ok=True)

    async def one(p):
        async with gate:
            await call(client, Session(p, 1, data[p], "joint", menus[p]), folder, "live")

    await asyncio.gather(*(one(p) for p in menus))


def report():
    menus = locked()
    scores = {}
    rows = {}
    for name, prefix in [("main", ""), ("dense", "dense/")]:
        with alternate() if prefix else nullcontext(), dataset.studio() as (_, core, d, sources):
            s, g, loc = dataset.extract(core, d, sources)
            assert (
                s == read(prefix + "inputs.json")
                and g == read(prefix + "reference.json")
                and loc == read(prefix + "locations.json")
            )
            old = score.ROOT
            try:
                score.ROOT = WIDE
                out = []
                for p, data in s.items():
                    vals, logs = score.outcome("codex", Session(p, 1, data, "joint", menus[p]))
                    insist(vals is not None)
                    out.append(score.evaluate(p, d[p], "wide", menus[p], vals, logs, sources))
            finally:
                score.ROOT = old
            for src in sources.values():
                src.assert_current()
            scores[name] = score.metrics(out)
            rows[name] = out
    return dict(scores=scores, results=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["freeze", "live-synthetic", "replay"])
    parser.add_argument("--export", action="store_true")
    opt = parser.parse_args()
    if opt.mode == "freeze":
        freeze()
    elif opt.mode == "live-synthetic":
        asyncio.run(live())
    else:
        obj = report()
        for name, m in obj["scores"].items():
            print(
                name, m["proposed"], m["candidates"], m["tp"], m["fp"], m["critical_ok"], m["work"]["chars"]
            )
        if opt.export:
            (WIDE / "scores.json").write_text(encode(obj) + "\n", encoding="utf8")
