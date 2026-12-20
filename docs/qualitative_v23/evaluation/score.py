"""Offline scoring of the frozen synthetic panels. Never calls a model."""

import csv
import hashlib
import itertools
import json
import re
from collections import Counter

from protocol import HERE, MODEL, ORDERS, TOPICS, material, prompt


def load(path):
    return json.loads((HERE / path).read_text("utf8"))


def digest(value):
    return hashlib.sha256(value.encode("utf8")).hexdigest()


def verify():
    for line in (HERE / "frozen.sha256").read_text().splitlines():
        expected, name = line.split()
        if hashlib.sha256((HERE / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest() != expected:
            raise ValueError(f"Input changed: {name}")


def answer(topic, order, phase, first=None):
    path = HERE / "runs" / f"{topic}-{order}-{phase}.json"
    if not path.is_file():
        return {}, []
    log = load(path)
    if (
        log["input"] != digest(prompt(topic, order, phase, first))
        or log["requested"] != MODEL
    ):
        raise ValueError(f"Unexpected packet for {path.name}")
    final = log["attempts"][-1]
    return (json.loads(final["raw"]) if final.get("ok") else {}), log["attempts"]


def rate(tp, fp, fn):
    def ratio(a, b):
        return round(a / b, 4) if b else None

    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": ratio(tp, tp + fp),
        "recall": ratio(tp, tp + fn),
        "f1": ratio(2 * tp, 2 * tp + fp + fn),
    }


def counts(selected, gold):
    return dict(
        **rate(len(selected & gold), len(selected - gold), len(gold - selected)),
        missed=sorted(gold - selected),
        spurious=sorted(selected - gold),
        selected=sorted(selected),
    )


def valid_quote(text, part):
    return (
        isinstance(part, str)
        and bool(part.strip())
        and text.find(part) >= 0
        and text.find(part) == text.rfind(part)
    )


def well(items, size):
    return [
        v
        for v in items
        if isinstance(v, list) and len(v) == size and isinstance(v[0], str)
    ]


def score(topic, order):
    rows = {x["id"]: x for x in material(topic, order)}
    reference = load("reference.json")
    negatives = {k for k in rows if reference[k]["truth"] == "N"}
    noise = {k for k in rows if reference[k]["truth"] == "X"}
    baseline = {
        k for k, v in rows.items() if re.search(load("baseline.json")[topic], v["text"])
    }
    coded, a = answer(topic, order, "open")
    raw = coded.get("codes", [])
    codes = well(raw, 5)
    labels = {r[0]: r[2] for r in codes}
    synthesis, b = answer(topic, order, "synth", labels)
    counter, c = answer(topic, order, "counter")
    seen = Counter(row[0] for row in codes)
    valid = {k for k in rows if seen[k] == 1}
    bad_spans = []
    accepted = {}
    for k, quote, name, definition, reason in codes:
        if k not in valid:
            continue
        if not any((quote, name, definition)):
            continue
        if not valid_quote(rows[k]["text"], quote) or not all(
            [name, definition, reason]
        ):
            bad_spans.append(k)
        else:
            accepted[k] = name
    concepts = []
    pairs = set()
    for name, inc, exc, refs in well(synthesis.get("concepts", []), 4):
        known = set(refs) & rows.keys()
        sites = {rows[k]["case"] for k in known}
        signatures = Counter(reference[k]["family"] for k in known)
        ok = (
            3 <= len(refs) <= 6
            and len(refs) == len(known)
            and len(sites) >= 2
            and bool(name and inc and exc)
            and not known & noise
        )
        concepts.append(
            {
                "title": name,
                "passed": ok,
                "refs": len(known),
                "cases": len(sites),
                "families": dict(sorted(signatures.items())),
                "ids": refs,
            }
        )
        pairs.update(itertools.combinations(sorted(known), 2))
    comparisons = []
    for n, (title, statement, limit, left, right) in enumerate(
        well(synthesis.get("comparisons", []), 5)
    ):
        pairs_by_topic = {
            "A": [["C1", "C3"], ["C2", "C4"]],
            "B": [["C1", "C2"], ["C3", "C4"]],
        }
        groups = pairs_by_topic[topic][min(n, 1)]
        ok = bool(statement and title and limit) and n < 2
        for group, refs in zip(groups, [left, right], strict=True):
            ok &= (
                2 <= len(refs) <= 4
                and len(refs) == len(set(refs))
                and all(
                    k in rows and rows[k]["case"] == group and k not in noise
                    for k in refs
                )
            )
        comparisons.append({"title": title, "passed": ok, "ids": left + right})
    candidates = well(counter.get("exceptions", []), 4)
    raw_ids = [row[0] for row in candidates]
    bad_counter = [
        k
        for k, q, why, limit in candidates
        if k not in rows or not valid_quote(rows[k]["text"], q) or not (why and limit)
    ]
    selected = set(raw_ids) - set(bad_counter)
    steps = a + b + c
    return {
        "topic": topic,
        "order": order,
        "completed": sum(bool(x and x[-1].get("ok")) for x in [a, b, c]),
        "attempts": len(steps),
        "elapsed": round(sum(t["elapsed"] for t in steps), 2),
        "usage": {
            field: sum(t.get("usage", {}).get(field, 0) for t in steps)
            for field in ("input_tokens", "cache_tokens", "output_tokens")
        },
        "expected": len(rows),
        "returned": len(valid),
        "invalid_rows": len(raw) - len(valid),
        "missing": sorted(rows.keys() - valid),
        "proposals": len(accepted),
        "name_count": len(set(accepted.values())),
        "bad_quotes": bad_spans,
        "noise": sorted(noise & accepted.keys()),
        "relevant": len(rows) - len(noise),
        "abstentions": sorted(rows.keys() - noise - accepted.keys()),
        "concepts": concepts,
        "comparisons": comparisons,
        "counter": counts(selected, negatives),
        "duplicate_ref": len(raw_ids) - len(set(raw_ids)),
        "bad_counter": bad_counter,
        "baseline": counts(baseline, negatives),
        "_pairs": pairs,
        "_names": accepted,
    }


def similarity(a, b):
    return round(len(a & b) / len(a | b), 4) if a | b else None


def generate():
    verify()
    scores = [score(topic, order) for topic in TOPICS for order in ORDERS]
    consistency = []
    for topic in TOPICS:
        group = [x for x in scores if x["topic"] == topic and x["completed"] == 3]
        for x, y in itertools.combinations(group, 2):
            shared = set(x["_names"]) & y["_names"].keys()
            left = {i for c in x["comparisons"] for i in c["ids"]}
            right = {i for c in y["comparisons"] for i in c["ids"]}
            consistency.append(
                {
                    "topic": topic,
                    "order1": x["order"],
                    "order2": y["order"],
                    "common": len(shared),
                    "same_name": sum(x["_names"][k] == y["_names"][k] for k in shared),
                    "codes": similarity(set(x["_names"]), set(y["_names"])),
                    "concept_pairs": similarity(x["_pairs"], y["_pairs"]),
                    "comparison_sources": similarity(left, right),
                    "counter": similarity(
                        set(x["counter"]["selected"]), set(y["counter"]["selected"])
                    ),
                }
            )
    for x in scores:
        del x["_pairs"], x["_names"]
    obj = {"scores": scores, "consistency": consistency}
    return obj


def save():
    obj = generate()
    (HERE / "metrics.json").write_text(
        json.dumps(obj, ensure_ascii=False, indent=2) + "\n", "utf8"
    )
    with (HERE / "metrics.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(
            [
                "课题",
                "轮次",
                "完成阶段",
                "应答",
                "回交",
                "有效提议",
                "相关未编码",
                "干扰误码",
                "引文定位失败",
                "达标概念",
                "实际概念",
                "达标比较",
                "命中反例",
                "错报",
                "漏报",
                "精确率",
                "召回率",
                "F1",
                "调用",
                "输入",
                "其中缓存",
                "输出",
                "用时秒",
            ]
        )
        for x in obj["scores"]:
            y = x["counter"]
            writer.writerow(
                [
                    x["topic"],
                    x["order"],
                    x["completed"],
                    x["expected"],
                    x["returned"],
                    x["proposals"],
                    len(x["abstentions"]),
                    len(x["noise"]),
                    len(x["bad_quotes"]),
                    sum(c["passed"] for c in x["concepts"]),
                    len(x["concepts"]),
                    sum(c["passed"] for c in x["comparisons"]),
                    y["tp"],
                    y["fp"],
                    y["fn"],
                    y["precision"],
                    y["recall"],
                    y["f1"],
                    x["attempts"],
                    *x["usage"].values(),
                    x["elapsed"],
                ]
            )
    print((HERE / "metrics.csv").read_text("utf-8-sig"))


if __name__ == "__main__":
    save()
