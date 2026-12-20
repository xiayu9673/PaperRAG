"""Cost of turning every visible supplement into a mandatory citation, post-hoc."""

import json

from . import followup, silent
from .trial import HERE, load, require


def main():
    s = json.loads((HERE / "scores.json").read_bytes())
    recheck = json.loads((HERE / "recheck.json").read_bytes())
    extra = json.loads((HERE / "additional.json").read_bytes())
    for tag in ("main", "reserve", "silent", "challenge"):
        if tag == "challenge":
            answers = {k: x["answer"] for k, x in extra["plain"]["rows"].items()}
            data, gold = followup.read()
        elif tag == "silent":
            answers = {k: v["pred"]["plain"] for k, v in recheck["silent"]["rows"].items()}
            data, gold = silent.read()
        else:
            answers = {k: v["pred"]["plain"] for k, v in s["codex-" + tag]["rows"].items()}
            data, gold = load(tag)
        lost = []
        prevented = []
        for k, x in answers.items():
            if x["kind"] not in ("U", "X") and set(x["used"]) != set(data[k]["rows"]) - {"L", "R"}:
                (lost if x["kind"] == gold[k]["kind"] else prevented).append(k)
        print(tag, "would defer correct", lost, "would hold erroneous", prevented)
    for c in ("codex", "antigravity"):
        attempts = [
            x for p in (HERE / "runs").glob(c + "-*.json") for x in json.loads(p.read_bytes())["attempts"]
        ]
        require(all(not x.get("reported") for x in attempts))
        print(c, len(attempts), sum(x["status"] == "ok" for x in attempts))


if __name__ == "__main__":
    main()
