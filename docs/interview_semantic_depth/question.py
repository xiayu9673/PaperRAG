"""Supplementary sensitivity experiment only. A query can identify a topic, not certify an event."""

from __future__ import annotations

import json
import re
import sys
from collections import Counter

from .cards import HERE, cards
from .followup import held_back
from .inputs import load
from .prototype import CONFLICT
from .run import offline


def nonassertion(t):
    pieces = [v.strip() for v in re.split(r"(?<=[。！？!?])|\n", t) if v.strip()]
    # Partial or mixed question/answer contexts require people to review the actual boundaries.
    if len(pieces) != 1:
        return False
    return bool(
        re.search(r"[?？]$", t)
        and re.search(r"^(?:采访者|访谈员|问|请问|能否|是不是|是否)|(?:吗|么|呢|对不对|是不是)[?？]$", t)
    )


def main():
    summary = Counter()
    for item, truth in cards().values():
        if truth["label"] not in CONFLICT:
            continue
        for v in item["rows"].values():
            statement = v[1]
            summary["quoted_pieces"] += 1
            q = "请问，是否属实，" + statement.rstrip("。") + "？"
            variants = {
                "question": q,
                "spoken": statement,
                "answered": q + "答：" + statement,
                "unpunctuated": "请问" + statement.rstrip("。"),
                "reported": "据说" + statement,
                "rhetorical": "这还不正是" + statement.rstrip("。") + "吗？",
            }
            for kind, t in variants.items():
                summary[kind] += nonassertion(t)
    selected = Counter()
    for e in [*load()[0], *held_back()]:
        if e.suite == "contrast":
            continue
        for mode, op in e.readings.items():
            if op.label == "U":
                continue
            texts = [e.given.snapshot["units"][i]["text"] for i in op.picks]
            selected["non_u_replies"] += 1
            selected["cited_pieces"] += len(texts)
            selected["pieces_flagged"] += sum(map(nonassertion, texts))
            selected["flagged_in_correct_label"] += op.label == e.gold.label and any(map(nonassertion, texts))
    return dict(injected=dict(summary), archived=dict(selected))


if __name__ == "__main__":
    sys.addaudithook(offline)
    data = main()
    print(data)
    out = HERE / "question.json"
    payload = json.dumps(data, sort_keys=True, indent=1, ensure_ascii=False) + "\n"
    if sys.argv[1:] == ["--write"]:
        out.write_text(payload, encoding="utf8")
    elif sys.argv[1:] == ["--verify"]:
        assert out.read_text(encoding="utf8") == payload
    else:
        raise ValueError("Use --write or --verify")
