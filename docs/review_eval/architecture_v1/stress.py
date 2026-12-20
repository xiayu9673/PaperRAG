"""Post-hoc stress panel (never pooled into primary). One member of each pair per batch."""

import argparse
import hashlib
import random
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .protocol import ROOT, TAGS, batches, rules

HASH = "3307d130142bc332fb55bf7b8a8d18100c0c36edeab5552d7774a3a1d78f0518"


def material():
    raw = (ROOT / "stress.txt").read_text(encoding="utf8")
    if hashlib.sha256(raw.encode()).hexdigest() != HASH:
        raise ValueError("Unexpected fixture")
    rows, gold, parts = {}, {}, [{}, {}]
    rng = random.Random(3991)
    ids = iter(rng.sample(range(10000, 99999), 48))
    for line in raw.splitlines():
        if not line or line.startswith("#"):
            continue
        fields = line.split("|")
        if len(fields) == 7:
            name, src, dst, c1, t1, c2, t2 = fields
            pair = [(c1, src, dst, t1), (c2, src, dst, t2)]
            kind = "换语境"
        else:
            name, prefix, old, suffix, ctx, left, t1, right, t2 = fields
            src = prefix + old + suffix
            pair = [
                (ctx, src, prefix + (old if sub == "=" else sub) + suffix, tag)
                for sub, tag in ((left, t1), (right, t2))
            ]
            kind = "长段"
        flip = rng.randrange(2)
        for ix, (ctx, orig, new, tag) in enumerate(pair):
            code = str(next(ids))
            assert tag in TAGS
            rows[code] = [code, ctx, orig, orig if new == "=" else new, ""]
            gold[code] = dict(n=len(rows), group=name, split=kind, tag=tag, why=ctx)
            parts[ix ^ flip][code] = rows[code]
    assert len(rows) == 48
    return rows, gold, {k: rules(row) for k, row in rows.items()}, parts


def stress_batches(parts, rep, stage, inputs):
    for half in parts:
        yield from batches(half, rep, stage, inputs if stage in "CH" else None)


def main():
    from .infer import process

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run-synthetic", action="store_true", required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    _, _, base, parts = material()
    for rep in (0, 1):
        data = {"R": base}
        for stages in ("AB", "CH"):
            with ThreadPoolExecutor(4) as pool:
                all_jobs = []
                for stage in stages:
                    data[stage] = {}
                    for i, (ids, prompt) in enumerate(stress_batches(parts, rep, stage, data)):
                        job = pool.submit(process, args.out, rep, stage, i, ids, prompt)
                        all_jobs.append((job, ids, stage))
                for job, ids, stage in all_jobs:
                    answers = job.result()
                    if set(answers) != set(ids):
                        raise RuntimeError("unscored rows")
                    data[stage].update(answers)
        print(rep + 1, {k: len(v) for k, v in data.items()})


if __name__ == "__main__":
    main()
