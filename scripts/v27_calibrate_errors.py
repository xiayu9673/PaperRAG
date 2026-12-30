"""Targeted review of verbatim excerpts from actual synthetic-study answers.

python -m scripts.v27_calibrate_errors prepare VALIDATION NEW_DIR
python -m scripts.v27_calibrate_errors report VALIDATION NEW_DIR [HUMAN.csv ...]
Optionally supply --judge INDEPENDENT.csv for a separate, excerpt-only comparison.
Each CSV batch must represent one rater. Never load an H sheet into this round.
"""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

from scripts.v27_calibrate import Paper, calibrate, import_scores, load_paper, read
from scripts.v27_calibrate_form import prepare
from scripts.v27_claim_study import digest, save
from scripts.v27_temporal import events
from scripts.v27_temporal_score import TIMES, audit, verified_batch

FOCUS = "误释"
# Fixed before human judgments. Same-event variants must stay in the same group.
J = {"E01": (71, "change"), "E02": (67, "change"), "E03": (72, "text"), "E05": (68, "change")}
B = {"E04": "B26", "E06": "B25"}


def excerpt(claim, evidence, location, text):
    return dict(claim=claim, evidence=evidence, verdict=location, text=text, refs=[], change="", focus=FOCUS)


def one(items):
    row, = items
    return row


def load_errors(root: Path):
    rating, time = root / "p5/rating", root / "p5b/temporal"
    old = load_paper(rating)  # verifies all J answers, evidence, review and split boundaries
    pack = read(rating, "holdout.json")
    answers = read(rating, "answers.json")
    review = read(rating, "holdout-review.json")
    key = read(rating, "manual-key.json")
    cards, judges, origin = {}, {}, {}
    for tag, (number, field) in J.items():
        blind = f"holdout-{number}"
        row = one(r for r in answers if r["blind_id"] == blind)
        group = one(g for g in pack if g["task"]["id"] == row["id"])
        if row["id"] != 30 or blind in key.values() or group["task"]["claim"] != old.cards["H08"]["claim"]:
            raise ValueError("旧卷映射或同源事件发生变化")
        answer = row["answer"]
        text = answer[field].split("。")[-2] + "。"
        if not answer[field].endswith(text) or len(text) <= 1:
            raise ValueError("无法逐字提取答句")
        cards[tag] = excerpt(group["task"]["claim"], {k: group["evidence"][k] for k in ("T33:1", "T42:1")},
                             "正文末句" if field == "text" else "改判条件末句", text)
        if number in review["reviewed"]:
            judges[tag] = {k: row[k] for k in ("tags", "note", "missing_delivery", "undelivered")}
        origin[tag] = dict(event="J30", source=blind, previous="H08 同源，原卷已曝光", answer=answer,
                           field=field, start=len(answer[field])-len(text), model=judges.get(tag))

    batch = verified_batch(time)
    mapping = read(time, "blind-key.json")
    groups = read(time, "blind.json")
    remarks = read(time, "blind-review.json")
    for tag, blind in B.items():
        kind, code = mapping[blind]
        if code != "T13" or kind not in ("common", "single"):
            raise ValueError("时点卷号或来源不匹配")
        item = batch[code]
        group = one(g for g in groups if blind in g["answers"])
        raw = one(r for r in events(time / f"{kind}-answers.jsonl") if r["id"] == code)
        calls = [r for r in events(time / f"{kind}-reader.jsonl") if r["id"] == code]
        trail = audit(item, calls)
        records = sorted(item["records"].values(), key=lambda r: r["slot"])
        expected = dict(note=raw["note"], chain=raw["chain"])
        for k in TIMES:
            expected[k] = [raw[k][0], sorted(raw[k][1].split(","))]
        if (group["subject"] != item["subject"] or group["records"] != [r["text"] for r in records]
                or group["answers"][blind] != expected or trail["errors"]
                or trail["delivered"].keys() != item["records"].keys()):
            raise ValueError("时点卷原文、答卷或交付不符")
        evidence = {k: item["records"][k]["text"] for k in ("58", "37")}
        cards[tag] = excerpt(item["subject"], evidence, "月底判断原句", raw["note"])
        # A free-text comment or lack thereof is never a categorical rating.
        origin[tag] = dict(event="T13", source=blind, previous="时点卷已曝光", answer=raw,
                           field="note", start=0, model=None, comment=remarks["flags"].get(blind),
                           previously_reviewed=blind in remarks["reviewed"])
    version = digest(["v27-errors-1", old.version, cards, origin])
    return Paper(version, dict(sorted(cards.items())), judges), origin


def scores_for(paper, paths):
    scores = import_scores(paper, paths)
    if any(r.keys() - {FOCUS, "说明与依据", "复核分钟"} for r in scores.values()):
        raise ValueError("本次只核对误释")
    return scores


def compare(paper, origin, human, independent=None):
    judges = paper.judges
    if independent is not None:
        judges = {
            tag: dict(tags=[FOCUS] if row[FOCUS] == "是" else [], note=row.get("说明与依据", ""),
                      missing_delivery=None, undelivered=None)
            for tag, row in independent.items() if row.get(FOCUS) in ("是", "否")
        }
    groups = {}
    for event in sorted({r["event"] for r in origin.values()}):
        ids = [tag for tag in paper.cards if origin[tag]["event"] == event]
        subset = Paper(paper.version, {k: paper.cards[k] for k in ids}, {k: judges[k] for k in ids if k in judges})
        report = calibrate(subset, {k: human[k] for k in ids if k in human})
        groups[event] = dict(ids=ids, counts=report["by_label"][FOCUS], disagreements=report["disagreements"])
    return groups


def render(result):
    lines = ["# 误释单项复核", "", "同一事件的答句合列。两组都曾曝光，按既往问题定向选样，不能估计总体表现。",
             "只评题面摘出的原句。旧评审针对整份回答，配对仅供排查，不能代替对同一句的独立盲评。",
             "J30 与原卷 H08 同源。T13 旧评只有文字意见，未给误释标签。原卷五项人工结果不并入。",
             "", f"卷号 `{result['version']}`", ""]
    for key, heading in (("historical", "旧评审整答与人工摘句对照"), ("independent", "独立摘句评审与人工对照")):
        lines += ["## " + heading, ""]
        if key not in result:
            lines += ["尚无独立摘句评审。", ""]
            continue
        lines += ["| 事件 | 答句 | 人工未判 | 人工无法判断 | 模型无明确标签 | 配对 | 误报 / 人工否 | 漏报 / 人工是 |",
                  "|---|---|---:|---:|---:|---:|---:|---:|"]
        for event, row in result[key].items():
            c = row["counts"]
            fp = f"{c['FP']}/{c['negatives']}" if c["negatives"] else "—（分母 0）"
            fn = f"{c['FN']}/{c['positives']}" if c["positives"] else "—（分母 0）"
            lines.append(f"| {event} | {'、'.join(row['ids'])} | {c['missing']} | {c['uncertain']} | "
                         f"{c['unrated']} | {c['paired']} | {fp} | {fn} |")
        lines.append("")
        for row in result[key].values():
            for d in row["disagreements"]:
                lines += [f"- {d['id']}　人工{d['human']}，模型{d['model']}。{d['card']['text']}"]
        lines.append("")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "report"))
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("scores", type=Path, nargs="*")
    parser.add_argument("--judge", type=Path)
    args = parser.parse_args()
    try:
        paper, origin = load_errors(args.root)
        if args.action == "prepare":
            if args.scores or args.judge:
                raise ValueError("出题不读取评分")
            prepare(paper, args.out)
        else:
            human = scores_for(paper, args.scores)
            result = dict(version=paper.version, origin=origin, cards=paper.cards, human=human,
                          historical=compare(paper, origin, human))
            if args.judge:
                judge = scores_for(paper, [args.judge])
                result.update(judge=judge, independent=compare(paper, origin, human, judge))
            args.out.mkdir(parents=True, exist_ok=False)
            save(args.out / "calibration.json", result)
            (args.out / "分歧报告.md").write_text(render(result), encoding="utf8")
        print(paper.version)
    except (ValueError, OSError, csv.Error, KeyError, TypeError, IndexError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
