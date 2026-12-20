"""Build a portable, offline inspection sheet from the recorded outputs."""

import json
from pathlib import Path

from protocol import CLAIMS, HERE, ORDERS, TOPICS
from score import answer, generate, load


def build(dest):
    data = {
        "material": load("synthetic.json"),
        "ref": load("reference.json"),
        "questions": TOPICS,
        "claims": CLAIMS,
        "metrics": generate(),
        "runs": {},
    }
    for topic in TOPICS:
        data["runs"][topic] = {}
        for order in ORDERS:
            opened = answer(topic, order, "open")[0]
            labels = {r[0]: r[2] for r in opened.get("codes", [])}
            data["runs"][topic][order] = {
                "open": opened.get("codes", []),
                "counter": answer(topic, order, "counter")[0].get("exceptions", []),
                **answer(topic, order, "synth", labels)[0],
            }
    html = (HERE / "viewer.html").read_text("utf8")
    safe = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace(
        "<", "\\u003c"
    )
    dest.write_text(html.replace("__EMBEDDED_DATA__", safe), "utf8")


if __name__ == "__main__":
    folder = Path(__file__).resolve().parents[3] / "dist" / "q23" / "phase5"
    folder.mkdir(parents=True, exist_ok=True)
    build(folder / "实测对读.html")
