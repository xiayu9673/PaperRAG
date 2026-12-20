"""Offline replay. No ML, framework, credentials, network or project data needed."""

import json
from collections import Counter
from itertools import combinations

from .experiment import (
    MODELS,
    SETS,
    detections,
    fingerprint,
    packet,
    parse,
    payload,
    runfile,
)
from .fixtures import HERE, corpus, person, write
from .native import local


def predict(project, arm, client="codex"):
    docs = corpus()[project][0]
    found = detections()[project]
    if arm in ("N", "V"):
        return local(found, docs, arm == "V"), Counter(), set()
    path = runfile(client, arm, project)
    record = json.loads(path.read_bytes())
    assert (record["client"], record["requested"], record["project"], record["arm"]) == (
        client,
        MODELS[client],
        project,
        arm,
    )
    assert record["sha256"] == fingerprint(payload(project, arm))
    attempts = record["attempts"]
    assert 1 <= len(attempts) <= 2
    stats = Counter(attempts=len(attempts), sec=sum(r["sec"] for r in attempts), retry=len(attempts) - 1)
    # Count potential disclosure on submission even if the client times out.
    seen = {(k, i) for k, offsets in packet(project, arm)[2].items() for i in offsets if type(i) is int}
    for n, r in enumerate(attempts):
        assert not r.get("reported") or r["reported"] == MODELS[client]
        stats["reported"] += int(bool(r.get("reported")))
        if r["status"] == "transport":
            stats["transport"] += 1
            continue
        try:
            spans = parse(project, arm, r["raw"])
        except (ValueError, TypeError, KeyError, IndexError):
            assert r["status"] == "invalid"
            stats["invalid"] += 1
            continue
        assert n == len(attempts) - 1 and r["status"] == "ok"
        stats["valid"] += 1
        return spans, stats, seen
    assert len(attempts) == 2
    stats["fallback"] += 1
    return ([] if arm == "A" else local(found, docs)), stats, seen


def positions(x):
    k, a, b, _ = x
    return {(k, i) for i in range(a, b)}


def evaluate(project, spans, seen=None):
    docs, labels = corpus()[project]
    seen = seen or set()
    for k, a, b, _ in spans:
        assert 0 <= a < b <= len(docs[k])
    covered = set().union(*(positions(s) for s in spans))
    assert sum(b - a for k, a, b, t in spans) == len(covered)
    sensitive = [x for x in labels if x[3] != "K"]
    gold = set().union(*(positions(x) for x in sensitive))
    people = [x for x in labels if x[3].startswith("P")]
    entities = {x[3] for x in people if person(x[3])}
    c = Counter(
        projects=1,
        extra=len(covered - gold),
        safe=sum(map(len, docs.values())) - len(gold),
        gold=len(gold),
        miss_chars=len(gold - covered),
        exposed_chars=len(gold & seen),
        entities=len(entities),
        candidates=len(spans),
    )
    errors = []

    def value(x):
        k, a, b, _ = x
        return docs[k][a:b]

    def issue(kind, *items):
        errors.append([kind, *[f"{x[0]}@{x[1]} {value(x)}" for x in items]])

    for x in labels:
        t = x[3][0]
        pos = positions(x)
        if t == "K":
            c["facts"] += 1
            if covered & pos:
                c["damaged"] += 1
                issue("伤及事实", x)
            continue
        cat = "direct" if t in "PI" else "indirect"
        for key in ["all", cat, t]:
            c[key] += 1
            c[key + "_miss"] += bool(pos - covered)
            c[key + "_exposed"] += bool(pos & seen)
        if pos - covered:
            c["partial"] += bool(pos & covered)
            issue("部分漏脱" if pos & covered else "整处漏脱", x)
    for x in spans:
        if positions(x) - gold:
            issue("多遮", x)
    codes = {}
    for s in spans:
        if not person(s[3]):
            continue
        matches = [p for p in people if positions(s) & positions(p)]
        if len(matches) == 1 and positions(matches[0]) <= positions(s):
            codes[matches[0]] = s[3]
    for ent in entities:
        instances = [x for x in people if x[3] == ent]
        c["protected"] += all(positions(x) <= covered for x in instances)
        own = {codes.get(x) for x in instances}
        other = {codes[x] for x in people if x in codes and x[3] != ent}
        c["intact"] += len(own) == 1 and None not in own and not own & other
    for x in people:
        if x[3] == "P0":
            c["unknown"] += 1
            c["unknown_miss"] += bool(positions(x) - covered)
            if x in codes and any(codes.get(y) == codes[x] for y in people if y != x):
                c["unknown_merged"] += 1
                issue("未定误并", x)
        else:
            c["coded"] += x in codes
    for x, y in combinations(people, 2):
        if not person(x[3]) or not person(y[3]):
            continue
        cross = x[0][0] != y[0][0]
        ready = x in codes and y in codes
        joined = ready and codes[x] == codes[y]
        common = x[3] == y[3]
        equal = value(x) == value(y)
        if not common:
            c["all_negative"] += 1
            c["all_wrong"] += joined
        if not cross:
            continue
        if not common and joined:
            issue("同名误并" if equal else "异人误并", x, y)
        if common and not joined:
            issue("断链" if ready else "代号缺失", x, y)
        for key, use in (
            ("same", common),
            ("alias", common and not equal),
            ("negative", not common),
            ("hom", not common and equal),
        ):
            if use:
                c[key] += 1
                c[key + "_ready"] += int(ready)
                c[key + "_linked"] += int(joined)
    c["any_leak"] = int(bool(c["all_miss"]))
    c["direct_leak"] = int(bool(c["direct_miss"]))
    c["any_wrong"] = int(bool(c["all_wrong"] or c["unknown_merged"]))
    c["any_damage"] = int(bool(c["damaged"]))
    return c, errors


def replay():
    summary = {}
    details = {}
    for client, scope in SETS.items():
        for arm in "NVACD":
            key = client + "-" + arm
            total = Counter()
            details[key] = {}
            for project in scope:
                spans, stats, seen = predict(project, arm, client)
                score, errors = evaluate(project, spans, seen)
                score.update(stats)
                total.update(score)
                details[key][project] = dict(counts=dict(score), issues=errors)
            total["sec"] = round(total["sec"], 2)
            summary[key] = dict(total)
    return dict(totals=summary, by_project=details)


if __name__ == "__main__":
    results = replay()
    for key, row in results["totals"].items():
        print(
            key,
            *(
                f"{k}={row.get(k, 0)}"
                for k in "all_miss extra damaged same_linked hom_linked all_exposed valid retry".split()
            ),
        )
    write(HERE / "metrics.json", results)
