"""Render a read-only comparison from checked, synthetic receipts only."""

from __future__ import annotations

import json

from .audit import gated
from .confirm import material
from .fixture import ROOT, build, encode
from .score import summary


def load(name):
    return json.loads((ROOT / name).read_bytes())


def groups(kind):
    if kind == "main":
        arms = load("metrics.json")["rows"]
        result = {
            k: arms[k] for k in ["bounded", "flex", "codex_full", "codex_search", "codex_even", "codex_joint"]
        }
        result.update({k: v["rows"] for k, v in load("extra.json").items()})
    else:
        result = {
            ("codex_" + k if k in ("full", "even") else k): v["rows"] for k, v in load("fresh.json").items()
        }
    result["expand"] = load("expanded.json")[kind]["rows"]
    return result


def render(kind):
    arms = groups(kind)
    files = {}
    examples = {}
    metrics = {}
    for arm, rows in arms.items():
        metrics[arm] = summary(rows)
        for r in rows:
            task, key = r["task"], r["key"]
            if task not in files:
                snap, pairs, *_ = build(*task) if kind == "main" else material(task)
                files[task] = {"text": {k: u["text"] for k, u in snap["units"].items()}, "pairs": pairs}
            uid = task + "-" + key
            example = examples.setdefault(
                uid,
                dict(
                    task=task,
                    key=key,
                    expected=r["expected"],
                    gap=r["gap"],
                    wanted=r["wanted"],
                    category=r["type"],
                    arms={},
                ),
            )
            example["arms"][arm] = dict(
                label=r["label"],
                gap=r["said"],
                passed=r["success"],
                strict=r["strict"],
                selected=r["picked"],
                available=r["pool_ok"],
                pool=None if arm == "codex_full" else r["pool"],
                gate=gated(r) if arm not in ("bounded", "flex") else False,
                triggered=r.get("triggered", False),
            )
    return dict(files=files, examples=examples, metrics=metrics)


def main():
    data = {k: render(k) for k in ("main", "fresh")}
    script = encode(data).replace("<", r"\u003c")
    html = (ROOT / "viewer.template").read_text(encoding="utf8")
    (ROOT / "report.html").write_text(html.replace("/*STUDY*/", script), encoding="utf8")


if __name__ == "__main__":
    main()
