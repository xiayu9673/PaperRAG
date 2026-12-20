"""Self-contained, network-free reader for the frozen synthetic positions."""

import json

from .corpus import FAMILY, HERE, cases


def generate():
    data = json.loads((HERE / "results.json").read_text(encoding="utf8"))
    rows = []
    for x in cases():
        t = data["details"][x.code]
        rows.append(
            dict(
                key=x.code,
                family=FAMILY[x.family],
                policy=x.policy,
                primary=[x.left, x.right],
                support=[x.cue_a, x.cue_b],
                gold=x.label,
                where=t["positions"],
                screen=t["screen"],
                before=t["explanation"],
                change=t["manual"],
                access=t["access"],
                wording=[v for v in data["wording"] if v["id"] == x.code],
            )
        )
    stats = data["totals"]["lexical"]["near"]
    counters = [stats["exact"], data["manual"]["left"]["exact"], data["manual"]["both"]["exact"]]
    text = (
        json.dumps(dict(rows=rows, stats=counters), ensure_ascii=False, separators=(",", ":"))
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    return (HERE / "reader.tpl").read_text(encoding="utf8").replace("@@DATA@@", text)


if __name__ == "__main__":
    (HERE / "report.html").write_text(generate(), encoding="utf8")
