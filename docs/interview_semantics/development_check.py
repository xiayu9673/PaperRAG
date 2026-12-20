"""Run only fictional pairs against the original screen and current check. No engine, model or user file."""

from __future__ import annotations

import json
from collections import Counter

from paper_rag.consistency import comparison, native, scope

from .experiment import HOME, corpus, read_rows


def build():
    data = {k: z for k, z in corpus().items() if k[0] in "PD"}
    for i, (domain, label, a, b) in enumerate(read_rows(HOME / "development_cases.txt"), 1):
        data[f"H{i:02}"] = dict(domain=domain, expect=label, text=[a, b], policy=domain == "规", date="")
    for i, (domain, label, a, b) in enumerate(read_rows(HOME / "unseen.txt"), 1):
        data[f"X{i:02}"] = dict(domain=domain, expect=label, text=[a, b], policy=domain == "规", date="")
    rows = []
    for k, case in data.items():
        snap = dict(sources={}, units={})
        for i, t in enumerate(case["text"]):
            pol = i == 1 and case["policy"]
            key = f"S{i + 1}"
            snap["sources"][key] = dict(
                group="" if pol else key,
                terms=[],
                date=case["date"] if i == 1 or k.startswith("D") else "",
                edition="policy" if pol else "original",
            )
            snap["units"][key + ".0"] = dict(source=key, text=t)
        raw = native.candidates(snap, None)
        new = comparison.screening(snap, None)
        ends = [scope.end(snap, k, t["text"]) for k, t in snap["units"].items()]
        check = comparison.assess(snap, ends)

        def labels(r):
            return sorted(set(hit["kind"] for hit in r["hits"])) or ["N"]

        rows.append(
            dict(
                id=k,
                domain=case["domain"],
                expect=case["expect"],
                before=labels(raw),
                after=labels(new),
                retrieved=bool(new["menu"]),
                state=check["status"],
                why=check["reason"],
            )
        )
    return rows


def summary(rows, method):
    total = Counter()
    for row in rows:
        truth = row["expect"]
        got = row[method]
        target = truth not in "NU"
        total.update(
            n=1,
            exact=got == [truth],
            wanted=target,
            found=target and got == [truth],
            unwarranted=not target and bool(set(got) & set("TCRVA")),
            pending="U" in got,
            miss=target and got != [truth],
        )
    return dict(total)


if __name__ == "__main__":
    rows = build()
    for group in ["P", "D", "H", "X"]:
        subset = [r for r in rows if r["id"].startswith(group)]
        print(group, *[summary(subset, m) for m in ("before", "after")])
        print([(r["id"], r["expect"], r["after"]) for r in subset if r["after"] != [r["expect"]]])
    (HOME / "development_retest.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf8"
    )
