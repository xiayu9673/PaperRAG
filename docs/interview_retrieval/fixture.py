"""Generate synthetic, project-separated snapshots. The caller never supplies transcript paths."""

import hashlib
import json
import random
import re
from pathlib import Path

from docs.interview_semantics.long_review.corpus import background

ROOT = Path(__file__).resolve().parent
SHA = "adfdae18c19b3c634f28805ac98c7e3d3be4a5435da0ba9f03462968b8ccf56d"
PROJECTS = "ABCD"
PANELS = "ab"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf8")


def inputs():
    s = (ROOT / "cases.txt").read_bytes()
    if sha(s) != SHA:
        raise ValueError("fixture differs")
    rows = {}
    for line in s.decode().splitlines():
        if not line or line.startswith("#"):
            continue
        key, label, x, y, refs, u, v = line.split("|")
        rows[key] = (label, (x, y), refs.split(";") if refs != "-" else [], (u, v))
    assert list(rows) == [g + str(i) for g in PROJECTS for i in range(1, 9)]
    return rows


def build(g, panel):
    assert g in PROJECTS and panel in PANELS
    rng = random.Random(20261229 + PROJECTS.index(g))
    docs = {}
    locations = {}
    for side in "LR":
        docs[side] = []
        for i in range(160):
            line = background(rng, i + int(side == "R"))
            parts = re.split("[，。？]", line)
            text = "，".join(parts[:2]) + "。"
            docs[side].append(text)
        places = [10, 29, 49, 68, 88, 107, 126, 146]
        rng.shuffle(places)
        locations[side] = places
    blind = {}
    answers = {}
    withheld = set()
    for ix, (key, (label, main, spec, noise)) in enumerate(
        (k, item) for k, item in inputs().items() if k.startswith(g)
    ):
        ends = []
        for j, side in enumerate("LR"):
            n = locations[side][ix]
            ends.append(side + str(n))
            docs[side][n] = main[j]
            docs[side][n - 1] = noise[j]
            # A second topical distraction, without smuggling in a gold passage.
            docs[side][n + 2] = noise[j].rstrip("。？") + "，话说回来有人核实过吗？"
        hits = []
        gap = []
        counter = {"L": 0, "R": 0}
        for m, ref in enumerate(spec):
            prefix, kind, text = ref.split(".", 2)
            side = prefix[-1]
            if prefix.startswith("?"):
                gap.append([side, kind])
                continue
            n = int(ends["LR".index(side)][1:])
            adjacent = (ix + m + PROJECTS.index(g)) % 4 == 0
            if adjacent and not counter[side]:
                pos = n + 1
            else:
                available = [
                    i for i in range(160) if abs(i - n) >= 30 and all(abs(t - i) > 4 for t in locations[side])
                ]
                pos = rng.choice(available)
                locations[side].append(pos)
            counter[side] += 1
            docs[side][pos] = text
            uid = side + str(pos)
            if prefix[0] == "*" and (ix + PROJECTS.index(g)) % 2 == PANELS.index(panel):
                gap.append([side, kind])
                withheld.add(uid)
            else:
                hits.append(uid)
        if len(hits) > 2 and not gap:
            gap.append(["B", "额度"])
        blind[key] = ends
        answers[key] = {
            "label": "U" if gap else label,
            "gap": gap[0] if gap else ["-", "-"],
            "wanted": hits,
            "source_label": label,
            "cost": len(spec),
            "natural": any(t.startswith("?") for t in spec),
        }
    units = {}
    sources = {}
    # Opaque, stable aliases. Neither the project IDs nor case keys are included in client prompts.
    alias = {}
    for side, texts in docs.items():
        policy = g in "CD" and side == "L"
        ids = []
        nums = rng.sample(range(100, 999), len(texts))
        for i, t in enumerate(texts):
            uid = side + str(i)
            code = side + str(nums[i])
            if uid in withheld:
                continue
            alias[uid] = code
            ids.append(uid)
            units[uid] = dict(
                source=side, unit=i, text=t, segment=f"u{i}", speaker="", location="row" + str(i)
            )
        sources[side] = dict(
            edition="policy" if policy else "original",
            group="" if policy else side,
            date="",
            units=ids,
            rev=sha(encode([units[k]["text"] for k in ids]).encode()),
        )
    # Native neighbours in the real reader use S1.123 syntax; translate only at its boundary.
    snap = dict(sources=sources, units=units, terms=False)
    pairs = list(blind)
    random.Random(375 + ord(g) + ord(panel) * 17).shuffle(pairs)
    mapping = {str(n): x for n, x in enumerate(pairs, 1)}
    assert all(1 <= len(gap) <= 2 for gap in [a["gap"] for a in answers.values()])
    assert not (set(units) & withheld)
    assert all(docs[id[0]][int(id[1:])] not in {u["text"] for u in units.values()} for id in withheld)
    return snap, blind, alias, mapping, answers


def all_docs():
    texts = {t["text"] for g in PROJECTS for p in PANELS for t in build(g, p)[0]["units"].values()}
    return sorted(texts, key=lambda t: (len(t), t))


def inventory():
    stats = []
    for g in PROJECTS:
        for p in PANELS:
            s, q, _, _, a = build(g, p)
            stats.append(
                [
                    g,
                    p,
                    len(s["units"]),
                    sum(len(x["text"]) for x in s["units"].values()),
                    sum(z["label"] == "U" for z in a.values()),
                    sum(x["gap"][1] == "额度" for x in a.values()),
                ]
            )
    return stats


if __name__ == "__main__":
    print(inventory())
