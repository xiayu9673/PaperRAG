"""Post-hoc, offline discovery sensitivity. All alternatives operate on the same synthetic text."""

import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

from .fixtures import HERE, corpus, write
from .native import coalesce, detect, engines
from .score import evaluate, predict


def repeat_candidates(docs, found):
    # Search same-surface mentions (incl. aliases), never copy an identity.
    words = {docs[k][a:b] for k, ss in found.items() for a, b, t in ss if t == "P" and b - a >= 2}
    return {
        k: coalesce(
            ss + [(m.start(), m.end(), "P") for w in words for m in re.finditer(re.escape(w), docs[k])]
        )
        for k, ss in found.items()
    }


def plain(found):
    return [(k, a, b, "X") for k, items in found.items() for a, b, _ in items]


def main(root):
    versions, funcs = engines(root)
    assert json.loads((HERE / "models.json").read_bytes())["versions"] == versions
    output = {}
    for tag, detectors in [
        ("rules", []),
        ("rules_p", funcs[:1]),
        ("rules_x", funcs[1:]),
        ("union", funcs),
        ("search", funcs),
    ]:
        totals = Counter()
        per = {}
        for name, (docs, labels) in corpus().items():
            t0 = time.monotonic()
            found = {k: detect(s, detectors) for k, s in docs.items()}
            if tag == "search":
                found = repeat_candidates(docs, found)
            dt = time.monotonic() - t0
            base, _ = evaluate(name, predict(name, "N")[0])
            c, errors = evaluate(name, plain(found))
            if tag == "union":
                assert all(
                    c[k] == base[k] for k in ("all_miss", "extra", "damaged", "candidates", "miss_chars")
                )
            record = {
                k: c[k]
                for k in (
                    "all_miss",
                    "direct_miss",
                    "indirect_miss",
                    "extra",
                    "damaged",
                    "candidates",
                    "protected",
                    "miss_chars",
                    "partial",
                )
            }
            record["detect_ms"] = round(dt * 1000)
            totals.update(record)
            per[name] = record
        print(tag, dict(totals), flush=True)
        output[tag] = dict(total=totals, projects=per)
    write(HERE / "ablation.json", output)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
