"""Build anonymous answer cards and attribute errors after independent review."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
import random

from scripts.v27_claim_study import (
    ALLOWED,
    SEED,
    TASKS,
    answer_ok,
    corpus,
    digest,
    lines,
    plan_inputs,
    plans,
    route_cases,
    save,
)

FLAGS = ("错引", "遗漏反例", "误释", "正文越界", "额外发现")


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def inspect_run(folder, strict=True):
    index = read(folder / "index.json")
    docs = corpus()
    raw = lines(docs)
    if index["fixture"] != digest([docs, TASKS, route_cases()]):
        raise ValueError("Wrong frozen fixture")
    assert set(index["versions"]) == set(docs)
    for doc, version in index["versions"].items():
        import hashlib

        assert hashlib.sha256(docs[doc].encode()).hexdigest() == version
    answers = []
    timings = []
    for run, (arm, rep, tasks) in zip(index["runs"], plans(), strict=True):
        assert (arm, rep) == (run["arm"], run["rep"])
        assert run["ids"] == [task["id"] for task in tasks]
        log = folder / (run["label"] + ".jsonl")
        if not log.exists() and not strict:
            continue
        rows = [json.loads(r) for r in log.read_text(encoding="utf8").splitlines()]
        if not rows or not rows[-1].get("answers"):
            if not strict:
                continue
            raise ValueError(f"No submission for {run['order']}")
        inputs = plan_inputs(arm, rep, tasks, raw)
        assert rows[0]["response"]["tasks"] == inputs and digest(inputs) == run["input_digest"]
        assert answer_ok(arm, tasks, rows[-1]["answers"])
        assert rows[-1]["elapsed"] <= 45 * len(tasks) and rows[-1]["used"] <= 1850 * len(tasks)
        assert all(raw.get(k) == v for row in rows for k, v in row["delivered"].items())
        calls = [row for row in rows if row["method"] not in ("start", "finish")]
        assert len(calls) <= 4 * len(tasks)
        assert all(row["method"] in ALLOWED[arm] + ("catalog", "read") for row in calls)
        if arm in ("J2", "J3"):
            assert not calls
            assert rows[0]["delivered"] == {k: v for q in inputs for k, v in q["materials"].items()}
        stats = sum((Counter(row.get("stats", {})) for row in calls), Counter())
        if arm in ("R1", "R7"):
            assert not stats["vector"] and not stats["rerank"]
        passed = set(k for row in rows for k in row["delivered"])
        changes = [x["method"] for x in calls if x["method"] in ALLOWED[arm]]
        handlers = sum(x["handler"] for x in rows)
        timings.append(
            dict(
                order=run["order"],
                arm=arm,
                repeat=rep,
                split=tasks[0]["split"] if arm[0] == "J" else "routes",
                n=len(tasks),
                calls=len(calls),
                methods=dict(Counter(changes)),
                switches=sum(x != y for x, y in zip(changes, changes[1:])),
                used=rows[-1]["used"],
                tools_s=round(handlers, 3),
                wall_s=rows[-1]["elapsed"],
                other_s=round(rows[-1]["elapsed"] - handlers, 3),
                stats=dict(stats),
                format_retries=sum("format_error" in row["response"] for row in rows),
            )
        )
        for task in tasks:
            n = task["id"]
            a = rows[-1]["answers"][str(n)]
            needed = set(task["required"])
            if arm in ("J2", "J3"):
                own = set(next(x["materials"] for x in inputs if x["id"] == n))
                assert needed <= own
                if arm == "J3":
                    assert set(task["distractors"]) <= own
            else:
                own = passed
            cited = set(a["refs"])
            answers.append(
                dict(
                    arm=arm,
                    repeat=rep,
                    id=n,
                    order=run["order"],
                    answer=a,
                    missing_delivery=sorted(needed - own),
                    missing_citation=sorted(needed - (cited & own)),
                    undelivered=sorted(cited - own),
                    not_cited_counter=sorted(set(task["counter"]) - (cited & own)),
                    necessary=len(needed),
                    counter=len(task["counter"]),
                    category=task["category"],
                    verdict=task.get("verdict") if arm.startswith("J") else None,
                    split=task.get("split", "routes"),
                )
            )
    return answers, timings


def packs(folder, out):
    answers, timings = inspect_run(folder, False)
    raw = lines(corpus())
    out.mkdir(exist_ok=True)
    save(out / "sessions.json", timings)
    for label, questions in (
        ("pilot", TASKS[:6]),
        ("validation", TASKS[6:18]),
        ("holdout", TASKS[18:]),
        ("routes", route_cases()),
    ):
        rows = []
        keys = []
        expected = 8 if label == "routes" else 6
        for task in questions:
            q = task["id"]
            these = [
                x
                for x in answers
                if x["id"] == q and x["arm"].startswith("R" if label == "routes" else "J")
            ]
            if len(these) != expected:
                break
            random.Random(SEED + q + len(label)).shuffle(these)
            refs = set(task["required"]) | set(task.get("distractors", []))
            items = []
            for a in these:
                uid = len(keys) + 1
                keys.append(a)
                items.append(dict(code=uid, **a["answer"]))
                refs.update(a["answer"]["refs"])
            # Give reviewers originals for all cited, required and competing sources.
            rows.append(
                dict(task=task, evidence={k: raw.get(k, "无此行") for k in sorted(refs)}, answers=items)
            )
        else:
            save(out / (label + "-key.json"), keys)
            save(out / (label + ".json"), rows)
            print(label, len(keys))


def review_instructions(path):
    """The same quality rubric is used for all independently shuffled answers."""
    return f"""请对 {path}.json 中的虚构研究答案独立盲评。只读这一个文件，不得访问其他数据或助手。不推断组别。材料行号从1开始。每题给出出处和预标参考，判断等效、有据的替代表达，不机械要求原词或固定立场。引述错误材料来指出它不适用不算错引。若引用的是各文档中的其他行，请按实际提供的内容核对。既要看判定也要看所写正文和改判条件。支持、仅部分支持、反驳、证据不足按事件的核心陈述区分，直接冲突优先反驳，能证实独立子判断但不能证实延伸结论为仅部分支持。材料不足时谨慎退回不等于捏造。任务可能没有 verdict，仅评实际研究结论。请按下面标签列出存在明确问题或有价值额外发现的回答，没有问题的可省略。
错引 = 使用虚构、错误归属、与引文明确不符的出处。遗漏反例 = 漏掉会改变判断或限定的关键反例或竞争解释。误释 = 错解原文、数字、时序、来源独立性或核心含义。正文越界 = 写出的表述超过证据、即使判定选项正确。额外发现 = 非预设且可追溯的重要新解释，仅作记录。标签允许并列。对于 verdict 与预标不一致的回答，必须另给出 equivalent 为 true 或 false 及简短理由；允许有据的合理不同判断。不能用模型评分替代研究者。仅写 {path}-review.json，格式为 {{"reviewed":[全部已审code的整数], "flags":{{"有问题或不同判断的code字符串":{{"tags":["误释"],"note":"简短理由","equivalent":false}}}}}}。全部复核完后告知总数与问题摘要，不委派、不联网、不动仓库。"""


def collate(out):
    full = []
    for label in ("pilot", "validation", "holdout", "routes"):
        gold = read(out / (label + "-key.json"))
        grades = read(out / (label + "-review.json"))
        if sorted(grades["reviewed"]) != list(range(1, len(gold) + 1)):
            raise ValueError("Incomplete blind review: " + label)
        for i, x in enumerate(gold, 1):
            marked = grades["flags"].get(str(i), {})
            tags = marked.get("tags", [])
            assert all(t in FLAGS for t in tags), marked
            pred = x["answer"].get("verdict")
            if x["verdict"] and pred != x["verdict"] and not isinstance(marked.get("equivalent"), bool):
                raise ValueError(f"{label} {i} needs explicit assessment")
            x.update(
                tags=tags,
                note=marked.get("note", ""),
                match=pred == x["verdict"] if pred else None,
                equivalent=marked.get("equivalent", False),
                blind_id=f"{label}-{i}",
            )
            full.append(x)
    return sorted(full, key=lambda x: (x["arm"], x["repeat"], x["id"]))


def summarize(rows):
    j = bool(rows[0]["verdict"])
    scores = dict(
        n=len(rows),
        targets=sum(x["necessary"] for x in rows),
        missing_delivery=sum(len(x["missing_delivery"]) for x in rows),
        missing_citation=sum(len(x["missing_citation"]) for x in rows),
        complete=sum(not x["missing_citation"] for x in rows),
        counter=sum(x["counter"] for x in rows),
        counter_missing=sum(len(x["not_cited_counter"]) for x in rows),
        cited=sum(len(set(x["answer"]["refs"])) for x in rows),
        unobserved=sum(len(x["undelivered"]) for x in rows),
        no_flag=sum(not any(k in x["tags"] for k in FLAGS[:4]) for x in rows),
        **{k: sum(k in x["tags"] for x in rows) for k in FLAGS},
    )
    if j:

        def pred(x):
            return x["answer"]["verdict"]

        scores.update(
            exact=sum(x["match"] for x in rows),
            strict_or_alternative=sum(x["match"] or x["equivalent"] for x in rows),
            non_support=sum(x["verdict"] != "支持" for x in rows),
            false_confirmation=sum(pred(x) == "支持" and x["verdict"] != "支持" for x in rows),
            insufficient=sum(x["verdict"] == "证据不足" for x in rows),
            confirm_absent=sum(pred(x) == "支持" and x["verdict"] == "证据不足" for x in rows),
            retreat=sum(pred(x) == "证据不足" and x["verdict"] != "证据不足" for x in rows),
        )
    return scores


def publish_tables(root, out):
    subjects = collate(out)
    raw, sessions = inspect_run(root)

    def key(x):
        return (x["order"], x["id"])

    frozen = {key(x): x for x in raw}
    if len(subjects) != len(frozen) or {key(x) for x in subjects} != set(frozen):
        raise ValueError("Unexpected or duplicate review keys")
    for subject in subjects:
        if any(subject[k] != v for k, v in frozen[key(subject)].items()):
            raise ValueError("Review key differs from recorded session")
    originals = lines(corpus())
    groups = defaultdict(list)
    for row in subjects:
        groups[row["arm"]].append(row)
    totals = {}
    for arm, group in groups.items():
        source = [x for x in sessions if x["arm"] == arm]
        totals[arm] = dict(
            summarize(group),
            split={
                s: summarize([x for x in group if x["split"] == s])
                for s in sorted(set(x["split"] for x in group))
            },
            calls=sum(x["calls"] for x in source),
            used=sum(x["used"] for x in source),
            wall_s=round(sum(x["wall_s"] for x in source), 3),
            tools_s=round(sum(x["tools_s"] for x in source), 3),
            format_retries=sum(x["format_retries"] for x in source),
            counters=dict(sum((Counter(x["stats"]) for x in source), Counter())),
            methods=dict(sum((Counter(x["methods"]) for x in source), Counter())),
        )
    save(out / "results.json", totals)
    save(out / "answers.json", subjects)
    with (out / "逐题核验.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "条件",
                "轮次",
                "题号",
                "问题",
                "预标",
                "作答判定",
                "实际引用",
                "预标出处",
                "交付缺项",
                "引用缺项",
                "未交付却引用",
                "判断正文",
                "改判条件",
                "复核标记",
                "盲评意见",
                "盲评号",
                "预标与引用原文（含文件代号及行号）",
                "预标最强表述",
                "预标改判或限定条件",
            ]
        )
        for row in subjects:
            task = (TASKS if row["arm"].startswith("J") else route_cases())[row["id"] - 1]
            a = row["answer"]
            fields = [
                row["arm"],
                row["repeat"],
                row["id"],
                task["claim"],
                row["verdict"],
                a.get("verdict"),
                ", ".join(a["refs"]),
                ", ".join(task["required"]),
                ", ".join(row["missing_delivery"]),
                ", ".join(row["missing_citation"]),
                ", ".join(row["undelivered"]),
                a["text"],
                a.get("change"),
                "、".join(row["tags"]),
                row["note"],
                row["blind_id"],
                "\n".join(
                    f"{k}　{originals.get(k, '找不到此行')}"
                    for k in sorted(set(a["refs"]) | set(task["required"]))
                ),
                task["strongest"],
                task["change"],
            ]
            writer.writerow(
                [
                    "'" + x if isinstance(x, str) and x.lstrip().startswith(("=", "+", "-", "@")) else x
                    for x in fields
                ]
            )
    return totals


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("packs", "report"))
    p.add_argument("folder", type=Path)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    if args.action == "packs":
        packs(args.folder, args.out)
        for label in ("pilot", "validation", "holdout", "routes"):
            (args.out / f"{label}.txt").write_text(
                review_instructions((args.out / label).resolve()), encoding="utf8"
            )
    else:
        print(json.dumps(publish_tables(args.folder, args.out), ensure_ascii=False, indent=1))
