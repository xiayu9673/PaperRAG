"""Inject defective synthetic replies, never a live model score or a grant to send material."""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from types import SimpleNamespace

from paper_rag.consistency import focused, scope
from paper_rag.feedback import InputProblem

from .cards import HERE, cards
from .inputs import Opinion, prompt_case
from .narrow import narrow
from .prototype import CONFLICT, anchors, current, local
from .run import offline


def packet(g, answer):
    ends, refs = anchors(g, answer.picks)
    rows = {}
    for k in (*g.pair, *g.menu):
        unit = g.snapshot["units"][k]
        src = unit["source"]
        t = unit["text"]
        text, mapping = focused.project_segment(t, None, 0, len(t))
        rows[k] = dict(
            id=k,
            source=src,
            anchor=scope.end(g.snapshot, k, t, 0),
            text=text,
            map=mapping,
            side=src,
            purpose="event" if k in g.menu else "main",
            partial=False,
        )
    p = SimpleNamespace(
        snap=g.snapshot,
        primary=ends,
        edge=g.pair,
        actor="injected",
        manual={},
        parts=rows,
        stamps=set(),
        target=dict(needed=[], requirements=0),
        blocked=[],
    )
    body = dict(
        main=[e["exact"] for e in ends],
        kind=answer.label,
        used=[[r["id"], r["anchor"]["exact"]] for r in refs],
        gap=[],
        reason="故意保留旧判断",
    )
    return focused.Packet(p), body


def injection():
    count = Counter()
    rows = []
    for num, (m, expected) in cards().items():
        if expected["label"] not in CONFLICT:
            continue
        variants = [
            other
            for other, truth in cards().values()
            if truth["code"] == expected["code"] and truth["label"] == "U"
        ]
        same = next(v for v in m["rows"].values() if v in variants[0]["rows"].values())
        key = next(k for k, v in m["rows"].items() if v != same)
        question = deepcopy(m)
        txt = question["rows"][key][1].rstrip("。")
        question["rows"][key][1] = "请问，是否属实，" + txt + "？"
        g = prompt_case(question)
        fake = Opinion(expected["label"], tuple(g.menu))
        test, body = packet(g, fake)
        test.parse(json.dumps(body))
        for tag, action in [
            ("forged", lambda x: x["used"][0].__setitem__(0, "no-such-ref")),
            ("repeat", lambda x: x["used"].__setitem__(1, x["used"][0])),
            ("edited", lambda x: x["used"][1].__setitem__(1, "完全不同的句子")),
            ("wrong_side", lambda x: x["main"].reverse()),
        ]:
            malformed = deepcopy(body)
            action(malformed)
            try:
                test.parse(json.dumps(malformed))
            except InputProblem:
                count[tag] += 1
            else:
                raise AssertionError(tag)
        a = local(g, fake.picks)[1]
        before = current(g, fake, a)
        after = narrow(g, fake, before)
        count.update(
            n=1,
            exact_quote_accepted=1,
            current_definite=int(before[0].label != "U"),
            narrow_definite=int(after[0].label != "U"),
        )
        # In a separate condition the researcher has explicitly left it unresolved.
        side = question["rows"][key][0]
        test.plan.blocked = focused.mandatory(
            test.plan.target,
            [
                dict(
                    type="gap",
                    gap_id="asked",
                    side=side,
                    purpose="question",
                    required=True,
                    cause="insufficient",
                )
            ],
            {},
        )
        _, hits = test.parse(json.dumps(body))
        assert hits[0]["kind"] == "U" and hits[0]["gap"]["side"] == side
        count["explicit_block"] += 1
        rows.append(
            dict(code=expected["code"], id=num, replaced=key, current=before[0].label, narrow=after[0].label)
        )
    assert count["n"] == 14
    return dict(counts=dict(count), checks=rows)


if __name__ == "__main__":
    sys.addaudithook(offline)
    data = injection()
    print(data["counts"])
    path = HERE / "pressure.json"
    payload = json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    if sys.argv[1:] == ["--write"]:
        path.write_text(payload, encoding="utf8")
    elif sys.argv[1:] == ["--verify"]:
        assert path.read_text(encoding="utf8") == payload
    else:
        raise ValueError("Use --write or --verify")
