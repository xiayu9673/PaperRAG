"""Offline calibration for the frozen, synthetic v2.7 J holdout.

python -m scripts.v27_calibrate prepare RATING NEW_DIR [--only H01 H02]
python -m scripts.v27_calibrate report RATING NEW_DIR [SCORES.csv ...]
For the old unversioned CSV, explicitly supply --legacy-version from the
original paper. Never combine two raters. Each run creates fresh outputs.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from scripts.v27_claim_study import TASKS, corpus, digest, lines

# The original judge used a sparse positive list over exactly these five labels.
LABELS = {
    "错引": "错引",
    "漏关键反例": "遗漏反例",
    "误释": "误释",
    "正文越界": "正文越界",
    "不当确认": None,
    "不当退回": None,
    "有价值的额外发现": "额外发现",
}
COLUMNS = ["编号", *LABELS, "复核分钟", "说明与依据"]
VERSION = "试卷版本"
VALUES = {
    "": "",
    "未判": "",
    "是": "是",
    "有": "是",
    "1": "是",
    "否": "否",
    "无": "否",
    "0": "否",
    "?": "无法判断",
    "？": "无法判断",
    "无法判断": "无法判断",
    "不可判断": "无法判断",
}
LIMIT = "小样本仅供排查，不能自动验收或批准学术判断。"


@dataclass(frozen=True)
class Paper:
    version: str
    cards: dict
    judges: dict


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("输入有重复键")
    return obj


def read(root, name):
    return json.loads((root / name).read_text(encoding="utf8"), object_pairs_hook=unique)


def load_paper(root: Path) -> Paper:
    pack = read(root, "holdout.json")
    key = read(root, "manual-key.json")
    answers = read(root, "answers.json")
    review = read(root, "holdout-review.json")
    prompt = (root / "holdout.txt").read_text(encoding="utf8")
    cases = {t["id"]: t for t in TASKS if t["split"] == "holdout"}
    raw = lines(corpus())
    # Routes reuse several events. They and other J answers must never augment
    # this sample. Check actual development citations as well as planned sources.
    others = {t["id"] for t in TASKS} - cases.keys()
    other_refs = {r for t in TASKS if t["id"] in others for r in t["required"] + t["distractors"]}
    rows = {}
    for row in answers:
        if row["arm"].startswith("R") and row["blind_id"].startswith("routes-"):
            continue
        if row["id"] in others:
            other_refs.update(row["answer"]["refs"])
        if row["split"] == "holdout":
            if row["blind_id"] in rows or row["arm"] not in ("J1", "J2", "J3"):
                raise ValueError("留出回答重复或组别错误")
            rows[row["blind_id"]] = row
    sources = {ref.split(":")[0] for ref in other_refs}
    seen = set()
    by_id = {}
    for group in pack:
        task = group["task"]
        event = task["id"]
        if task != cases.get(event) or event in seen:
            raise ValueError("留出事件或版本不符")
        seen.add(event)
        refs = set(task["required"] + task["distractors"])
        for ans in group["answers"]:
            refs.update(ans["refs"])
            code = ans["code"]
            blind = f"holdout-{code}"
            row = rows.get(blind)
            if (
                type(code) is not int
                or blind in by_id
                or not row
                or row["id"] != event
                or ans != dict(code=code, **row["answer"])
            ):
                raise ValueError("留出回答与冻结记录不一致")
            by_id[blind] = group
        docs = {ref.split(":")[0] for ref in refs}
        if sources & docs or any(ref not in raw for ref in refs):
            raise ValueError("来源错组、重复或原文不存在")
        sources.update(docs)
        if group["evidence"] != {ref: raw[ref] for ref in refs}:
            raise ValueError("原文或位置不一致")
    if seen != cases.keys() or by_id.keys() != rows.keys():
        raise ValueError("缺少留出事件或回答")
    reviewed = review["reviewed"]
    if (
        any(type(n) is not int or f"holdout-{n}" not in rows for n in reviewed)
        or len(set(reviewed)) != len(reviewed)
        or review["flags"].keys() - set(map(str, reviewed))
    ):
        raise ValueError("模型评审编号有误")
    for n in reviewed:
        row = rows[f"holdout-{n}"]
        mark = review["flags"].get(str(n), {})
        tags = mark.get("tags", [])
        if (
            not isinstance(tags, list)
            or any(t not in LABELS.values() or not t for t in tags)
            or row["tags"] != tags
            or row["note"] != mark.get("note", "")
        ):
            raise ValueError("模型评审与原始记录不一致")
    ids = [f"H{i:02}" for i in range(1, len(cases) + 1)]
    with (root / "独立评分空表.csv").open(encoding="utf-8-sig", newline="") as f:
        if list(csv.reader(f)) != [COLUMNS, *[[h] + [""] * (len(COLUMNS) - 1) for h in ids]]:
            raise ValueError("原始空表不符")
    if (
        key.keys() != set(ids)
        or set(key.values()) - rows.keys()
        or {rows[k]["id"] for k in key.values()} != cases.keys()
    ):
        raise ValueError("每个留出事件只能抽取一份回答")
    cards, judges = {}, {}
    for h in ids:
        blind = key[h]
        row, group = rows[blind], by_id[blind]
        # Whitelist the only fields that can appear on an anonymous paper.
        cards[h] = dict(
            claim=group["task"]["claim"],
            evidence=group["evidence"],
            **{k: row["answer"][k] for k in ("refs", "verdict", "text", "change")},
        )
        if int(blind.split("-")[1]) in reviewed:
            judges[h] = {k: row[k] for k in ("tags", "note", "missing_delivery", "undelivered")}
    version = digest(["v27-calibration-1", LABELS, key, pack, rows, review, prompt])
    return Paper(version, cards, judges)


def valid_minutes(value):
    try:
        d = Decimal(value)
        if not d.is_finite() or d < 0 or not re.fullmatch(r"(?:\d+\.?\d*|\.\d+)", value):
            raise ValueError
    except (InvalidOperation, ValueError):
        raise ValueError("复核分钟请填非负数或留空") from None


def import_scores(paper, paths, legacy_version=None):
    """Merge small batches from a single rater. Never infer missing ratings."""
    scores = {}
    for path in paths:
        with path.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f, strict=True)
            legacy = reader.fieldnames == COLUMNS
            if not legacy and reader.fieldnames != COLUMNS + [VERSION]:
                raise ValueError("评分列名或顺序不符")
            seen = set()
            for row in reader:
                h = row["编号"]
                if h not in paper.cards or h in seen or None in row or None in row.values():
                    raise ValueError(f"第 {reader.line_num} 行编号重复、未知或列数错误")
                seen.add(h)
                if not legacy and row[VERSION] != paper.version:
                    raise ValueError("试卷版本不匹配")
                data = {k: row[k].strip() for k in COLUMNS[1:] if row[k].strip()}
                if not data:
                    continue
                if legacy and legacy_version != paper.version:
                    raise ValueError("旧表无版本，请核对原卷并提供 --legacy-version")
                target = scores.setdefault(h, {})
                for k, v in data.items():
                    if k in LABELS:
                        if v not in VALUES:
                            raise ValueError(f"{h} 的{k}取值无效")
                        v = VALUES[v]
                        if not v:
                            continue
                    elif k == "复核分钟":
                        valid_minutes(v)
                    if k in target and target[k] != v:
                        raise ValueError(f"{h} 的{k}存在冲突，请勿合并不同评阅者或更改前后的评分")
                    target[k] = v
            if not seen:
                raise ValueError("评分表没有题号")
    return scores


def calibrate(paper, scores):
    summary, differences = {}, []
    paired = set()
    for label, tag in LABELS.items():
        count = dict.fromkeys(("TP", "TN", "FP", "FN", "missing", "uncertain", "unrated"), 0)
        for h in paper.cards:
            human = scores.get(h, {}).get(label)
            judge = paper.judges.get(h)
            if not human:
                kind = "missing"
            elif human == "无法判断":
                kind = "uncertain"
            elif not judge or tag is None:
                kind = "unrated"
            else:
                paired.add(h)
                predicted = tag in judge["tags"]
                kind = ("T" if predicted == (human == "是") else "F") + ("P" if predicted else "N")
                if kind in ("FP", "FN"):
                    differences.append(
                        {
                            "id": h,
                            "label": label,
                            "kind": kind,
                            "human": human,
                            "model": "是" if predicted else "否",
                            "human_note": scores[h].get("说明与依据", ""),
                            "model_note": judge["note"],
                            "missing_delivery": judge["missing_delivery"],
                            "undelivered": judge["undelivered"],
                            "card": paper.cards[h],
                        }
                    )
            count[kind] += 1
        count["negatives"] = count["FP"] + count["TN"]
        count["positives"] = count["FN"] + count["TP"]
        count["paired"] = count["negatives"] + count["positives"]
        summary[label] = count
    n = sum(c["paired"] for c in summary.values())
    return {
        "version": paper.version,
        "cases": len(paper.cards),
        "reviewed": len(paper.judges),
        "paired_cases": len(paired),
        "paired_items": n,
        "scores": scores,
        "status": ("小样本配对" if n else "尚无有效配对，未校准") + "。" + LIMIT,
        "by_label": summary,
        "disagreements": differences,
    }


def render_report(result):
    def ratio(a, b):
        return f"{a}/{b}" if b else "—（分母 0）"

    parts = [
        "# 研究判断 · 人工与模型逐项对照",
        "",
        result["status"],
        "",
        f"卷号 `{result['version']}`",
        "",
        (
            f"共 {result['cases']} 个留出事件，各抽一份回答。模型已评 {result['reviewed']} 份。"
            f"有效配对涉及 {result['paired_cases']} 个事件、{result['paired_items']} 项，不能视作独立事件重复计数。"
        ),
        "",
        "| 判读项 | 配对 | 误报 FP / 人工否 | 漏报 FN / 人工是 | 同为是 | 同为否 | 未判 | 无法判断 | 模型未评 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for label, c in result["by_label"].items():
        parts.append(
            f"| {label} | {c['paired']} | {ratio(c['FP'], c['negatives'])} | "
            f"{ratio(c['FN'], c['positives'])} | {c['TP']} | {c['TN']} | {c['missing']} | "
            f"{c['uncertain']} | {c['unrated']} |"
        )
    parts += [
        "",
        (
            "先排除人工未判和无法判断，再排除模型未评。原模型只对已审回答用五项标签标出“是”，"
            "未标出的对应项视为“否”。不当确认和不当退回仅记录人工意见。额外发现为正向标签。"
        ),
        "",
        (
            "模型可见预标，人工卷未显示预标。此处只比较对实际回答的评价。"
            "材料已交付不代表已查阅，省略背景或采用等效出处不自动扣分。分母为零时不能估计对应比例。"
            "更换评审模型、提示或材料后须重新核对，不与本卷混算。"
        ),
        "",
        "## 分歧复核",
        "",
    ]
    if not result["disagreements"]:
        parts.append("已配对项目中未见分歧。" if result["paired_items"] else "待独立人工判读。")
    for d in result["disagreements"]:
        parts += [
            f"### {d['id']} · {d['label']} · {d['kind']}",
            "",
            f"人工{d['human']}，模型{d['model']}。对照同号题的原文、回答和改判条件。",
            "",
            "未交付的预标位置为 " + ("、".join(d["missing_delivery"]) or "无") + "。"
            "引用但无交付记录的位置为 " + ("、".join(d["undelivered"]) or "无") + "。",
            "",
        ]
        for who, key in (("人工依据", "human_note"), ("模型整题备注", "model_note")):
            parts += [who, "", *["    " + line for line in (d[key] or "未填写").splitlines()], ""]
    return "\n".join(parts) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("prepare", "report"):
        p = sub.add_parser(action)
        p.add_argument("rating", type=Path)
        p.add_argument("out", type=Path)
        if action == "prepare":
            p.add_argument("--only", nargs="+")
        else:
            p.add_argument("scores", nargs="*", type=Path)
            p.add_argument("--legacy-version")
    args = parser.parse_args()
    try:
        paper = load_paper(args.rating)
        if args.action == "prepare":
            from scripts.v27_calibrate_form import prepare

            prepare(paper, args.out, args.only)
        else:
            scores = import_scores(paper, args.scores, args.legacy_version)
            result = calibrate(paper, scores)
            args.out.mkdir(parents=True, exist_ok=False)
            (args.out / "calibration.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
            )
            (args.out / "分歧报告.md").write_text(render_report(result), encoding="utf8")
            print(result["status"])
        print(paper.version)
    except (ValueError, OSError, csv.Error, KeyError, TypeError) as e:
        parser.error(str(e))


if __name__ == "__main__":
    main()
