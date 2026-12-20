"""Portable read-only replay, no model, SQLite connection or installation config required."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from paper_rag.feedback import InputProblem

from .align import bounds, digest, encode, require, strings
from .metrics import template
from .reader import html
from .report import ACTION, build, replay
from .snapshot import check_snapshot, snapshot

FORMAT = "PaperRAG/review-eval/1"


def bundle(record, events):
    body = {"format": FORMAT, "record": record, "events": list(events)}
    return dict(body, checksum=digest(body))


def restore(data):
    require(
        data.get("format") == FORMAT
        and digest({k: v for k, v in data.items() if k != "checksum"}) == data.get("checksum"),
        "文件内容已变或校验不通过，请重新导出。",
    )
    record = data["record"]
    snap = check_snapshot(record["snapshot"])
    turns = {s["id"]: s for s in snap["segments"]}
    events = data["events"]
    require(isinstance(events, list))
    seen = {"primary": set(), "secondary": set()}
    for event in events:
        if event["type"] != "batch":
            continue
        stage = event["stage"]
        completed = event["completed"]
        require(
            stage in seen
            and isinstance(completed, list)
            and len(set(completed)) == len(completed)
            and set(completed) <= turns.keys()
            and seen[stage].isdisjoint(completed),
            "评审覆盖清单与原稿段号不符。",
        )
        seen[stage].update(completed)
    require(set(record.get("context", {})) <= turns.keys())
    for group in [
        record["rules"],
        record["reference_points"],
        *(e["points"] for e in events if e["type"] == "batch"),
    ]:
        for p in group:
            t = turns[p["segment_id"]]
            src, dst = strings(t, p["field"])
            bounds(src, p["start"], p["end"], p["original"])
            bounds(dst, p["c_start"], p["c_end"], p["candidate"])
    result = replay(record, events)
    ids = {p["id"] for p in result["points"]}
    require(all(e["point_id"] in ids and e["choice"] in ACTION for e in events if e["type"] == "decision"))
    return result


def parse_reference(raw):
    require(isinstance(raw, str) and len(raw) <= 20_000_000, "请选择不超过 2000 万字的人工参照文件。")
    try:
        return [json.loads(line) for line in raw.lstrip("\ufeff").splitlines() if line.strip()]
    except (ValueError, RecursionError) as exc:
        raise InputProblem("参照文件格式不符。请逐行填写标注模板。") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["score", "replay", "template"])
    parser.add_argument("input", type=Path)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="New private output directory")
    opts = parser.parse_args()
    try:
        data = json.loads(opts.input.read_text(encoding="utf-8-sig"))
        files = {}
        if opts.action == "replay":
            require(not opts.reference)
            result = restore(data)
        else:
            if data.get("format") == FORMAT:
                snap = restore(data)["snapshot"]
            else:
                snap = check_snapshot(data) if "fingerprint" in data else snapshot(**data)
            if opts.action == "template":
                require(not opts.reference)
                files["reference.jsonl"] = "".join(encode(r) + "\n" for r in template(snap))
                result = None
            else:
                gold = (
                    parse_reference(opts.reference.read_text(encoding="utf-8-sig"))
                    if opts.reference
                    else None
                )
                record = build(snap, gold)
                result = replay(record)
                files["run.json"] = encode(bundle(record, []))
        if result is not None:
            files["report.json"] = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2)
            files["report.html"] = html(result)
        opts.out.mkdir(mode=0o700, parents=True, exist_ok=False)
        for name, content in files.items():
            with (opts.out / name).open("x", encoding="utf8") as f:
                f.write(content)
        print("已在新目录生成", "、".join(files))
        if result:
            print(encode(result["summary"]))
            if result["metrics"] is None:
                print("未提供人工参照，不计算准确率或召回率。")
    except FileExistsError:
        parser.error("请选一个新的评测输出目录，已有结果未覆盖。")
    except InputProblem as exc:
        parser.error(str(exc))
    except (ValueError, TypeError, OSError, KeyError, AttributeError, RecursionError, IndexError):
        parser.error("无法读取或导出。请核对输入格式、位置和目录权限。")
