"""Invariants only. Does not contact external clients."""

import json

from . import followup, silent
from .trial import HERE, blocks, load, pack, parse, require, unpack
from .view import render


def must_reject(fn, *args):
    try:
        fn(*args)
    except (ValueError, KeyError, TypeError, IndexError):
        return
    raise AssertionError("invalid reference accepted")


def main():
    total = 0
    for name in ("main", "reserve"):
        data, gold = load(name)
        all_ids = []
        for i, batch in enumerate(blocks(name)):
            require(len({k[:-1] for k in batch}) == 8)
            all_ids.extend(batch)
            a, index = pack(name, i, "plain")
            x, new = pack(name, i, "cards")
            require(index == new)
            body = json.loads(a[1]["content"])
            tagged = json.loads(x[1]["content"])
            for key, case in index.items():
                require(body[key] == data[case] and set(body[key]) == {"type", "rows"})
                cues = tagged[key].pop("index")
                require(body[key] == tagged[key])
                require(
                    all(
                        t in body[key]["rows"][k]
                        for k, row in cues.items()
                        for found in row.values()
                        for t in found
                    )
                )
                require(gold[case]["reason"] not in body[key])
                total += 1
        require(sorted(all_ids) == sorted(data))
    q = dict(type="阶段", rows=dict(L="不是2019年启用。", R="2020年才启用。", L1="这里是对外营业。"))
    valid = ["异时", "-", "-", q["rows"]["L"], q["rows"]["R"], [["L1", "对外营业"]]]
    require(parse(q, valid)["kind"] == "T")
    for i, bad in [
        (0, "不存在"),
        (1, "D"),
        (2, "R"),
        (3, "2019年启用"),
        (4, "020年才启用"),
        (5, [["L1", "开张"]]),
        (5, [["L1", "营业"], ["L1", "对外"]]),
        (5, [["L", "不是"]]),
        (5, [["R1", "对外"]]),
    ]:
        altered = list(valid)
        altered[i] = bad
        must_reject(parse, q, altered)
    must_reject(unpack, '{"n":[],"n":[]}', {"n": "k"})
    must_reject(unpack, '{"x":[]}', {"n": "k"})
    for loader in (followup.read, silent.read):
        data, gold = loader()
        require(len(data) == len(gold) == 16)
        for k, q in data.items():
            require(set(gold[k]["used"]) <= q["rows"].keys())
    out = json.loads((HERE / "scores.json").read_bytes())
    for item in out.values():
        for k, row in item["rows"].items():
            require(row["pred"]["old"]["kind"] in ("U", row["pred"]["plain"]["kind"], "X"))
    probes = json.loads((HERE / "faults.json").read_bytes())
    require(all(s["truth"] == "U" for v in probes.values() for s in v["rows"] if s["injected"]))
    require((HERE / "report.html").read_text(encoding="utf-8") == render())
    print(
        "PASS",
        total,
        "blind entries, 32 additional entries, provenance, data integrity, no opinion promotion, offline viewer",
    )


if __name__ == "__main__":
    main()
