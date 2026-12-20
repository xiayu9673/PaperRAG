"""Unseen negative controls for same-string expansion, local only."""

import json
import sys
from pathlib import Path

from .ablate import repeat_candidates
from .fixtures import HERE, write
from .native import detect, engines

# Each two-row mock project contains a private nickname and a public meaning.
CASES = [
    ("夏天", "今年夏天缺水，村里限灌。"),
    ("田野", "我们把田野调查延后了。"),
    ("春雨", "开荒靠第一场春雨。"),
    ("小满", "农历小满前后开始插秧。"),
    ("白露", "白露以后才打第一遍霜。"),
    ("金秋", "县里的金秋助学计划仍然有效。"),
    ("方圆", "方圆十里都种水稻。"),
    ("云朵", "分辨云朵的形状很重要。"),
    ("清明", "清明前一周茶价较高。"),
    ("明天", "集市明天开门。"),
    ("平安", "平安建设经费由镇上拨。"),
    ("向阳", "向阳坡的玉米最早熟。"),
]


def main(root):
    versions, funcs = engines(root)
    assert json.loads((HERE / "models.json").read_bytes())["versions"] == versions
    out = []
    for name, ordinary in CASES:
        docs = {"1": "那位受访者的外号是" + name + "，当时在厂里。", "2": ordinary}
        found = {k: detect(s, funcs) for k, s in docs.items()}
        expanded = repeat_candidates(docs, found)
        # After observing broad "是 + nickname" matches, diagnose the effect of exact user boundaries.
        i = docs["1"].index(name)
        corrected = repeat_candidates(docs, {"1": [(i, i + len(name), "P")], "2": found["2"]})

        def hit(which, k):
            idx = docs[k].index(name)
            return any(a < idx + len(name) and b > idx for a, b, t in which[k])

        out.append(
            dict(
                word=name,
                precise_alias=any(a == i and b == i + len(name) and t == "P" for a, b, t in found["1"]),
                after_boundary_correction=hit(corrected, "2"),
                alias_hit=hit(found, "1"),
                negative_hit=hit(found, "2"),
                expanded_negative_hit=hit(expanded, "2"),
            )
        )
    print({k: sum(int(x[k]) for x in out) for k in out[0] if k != "word"})
    write(HERE / "polysemy.json", out)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
