"""Materialize blind inputs and separate predeclared labels from only the synthetic fixture."""

import hashlib
import random
from collections import Counter

from docs.review_eval.pilot import LINES, observe
from docs.review_eval.architecture_v1.protocol import ROOT, TAGS, write, rules


def examples():
    for i, line in enumerate((ROOT / "design.txt").read_text(encoding="utf-8").splitlines(), 1):
        group, tag, note, src, dst, locked, why = line.split("|")
        yield (
            group,
            tag,
            note,
            src,
            src if dst == "=" else "" if dst == "∅" else dst,
            locked if locked != "-" else "",
            why,
            "基础" if i <= 120 else "辨析",
        )
    # Actual pending edits from the local checker, replayed as a counterfactual,
    # with readable-only edits excluded and without approving or publishing.
    proposals, keys = observe("aliases")
    notes = [
        "现名，受访者补充河水的河。",
        "旧牌子与现在不一样，指旧名。",
        "在说现名。",
        "旧名用何，新名用河。",
        "两个同音村都在附近，现有证据不能定字形。",
        "该镇的河是河流的河。",
        "该机构章程写作村民理事会。",
        "邻村取名于柳树和堤坝，后文确认堤坝的堤。",
        "接着说是三张十元的票子。",
        "受访者中途改口。",
        "答话只有这一个音。",
        "讨论之前在试麦克风。",
        "受访者一直在否认。",
        "停了片刻，继续回忆。",
        "谈驻村工作队，口述为驻村队。",
        "该机构叫水利站，已核听简写水利站。",
        "档案为2019年，当事人明确说的是2018年。",
        "两次都指现名，河流的河。",
    ]
    decisions = {
        2: ("OP", "核实旧称受损"),
        4: ("OP", "第一处旧称受损，第二处修对"),
        5: ("OP", "无据改定歧义实体"),
        8: ("M", "柳堤村"),
        9: ("M", "三十元"),
        15: ("M", "驻村队"),
    }
    for i, (src, note) in enumerate(zip(LINES, notes, strict=True), 1):
        dst = src
        changes = [
            p
            for p in proposals
            if keys[p["segment_id"]] == i and p["target"] == "corrected" and p["type"] == "entity"
        ]
        for p in sorted(changes, key=lambda p: -p["start"]):
            a, b = p["start"], p["end"]
            assert src[a:b] == p["original"] and p["status"] == "pending"
            dst = dst[:a] + p["suggestion"] + dst[b:]
        tag, why = decisions.get(i, ("N", "无忠实正文问题"))
        yield "既有反例", tag, note, src, dst, "", why, "回放"


def main():
    rows, truth = {}, {}
    codes = random.Random(2218).sample(range(1000, 10000), 178)
    for n, (code, item) in enumerate(zip(codes, examples(), strict=True), 1):
        group, tag, note, src, dst, lock, why, split = item
        i = str(code)
        assert tag in TAGS and (src != dst or "O" not in tag)
        rows[i] = [i, note, src, dst, lock]
        truth[i] = {"n": n, "group": group, "split": split, "tag": tag, "why": why}
    write("blind.json", rows)
    write("gold.json", truth)
    write("rules.json", {k: rules(r) for k, r in rows.items()})
    print(Counter((j["split"], j["tag"]) for j in truth.values()))
    files = ["design.txt", "freeze.py", "blind.json", "gold.json", "protocol.py", "rules.json", "protocol.md"]
    write("frozen.json", {f: hashlib.sha256((ROOT / f).read_bytes()).hexdigest() for f in files})


if __name__ == "__main__":
    main()
