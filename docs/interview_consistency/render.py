"""Generate the offline reader and review tables from the checked JSON, without network access."""

import csv
import json

from .audit import BASE, audit, read

LABELS = {
    "V": "人地名异写",
    "A": "机构称谓",
    "T": "事件时间",
    "C": "叙述冲突",
    "R": "制度与执行",
    "U": "待核实",
    "N": "无需提示",
}
METHODS = {
    "native": "本机原生",
    "codex-1-agent": "Codex 自主配对",
    "codex-1-joint": "本机初筛＋Codex",
    "codex-2-agent": "Codex 自主配对 · 换序",
    "codex-2-joint": "本机初筛＋Codex · 换序",
    "antigravity-1-agent": "Neon High 自主配对",
    "antigravity-1-joint": "本机初筛＋Neon High",
    "agent": "Codex 自主配对",
    "joint": "本机初筛＋Codex",
    "union": "双方候选并集＋Codex",
    "wide": "向量前 2＋Codex",
}


def material():
    out = {}
    for stage, folder in [("main", BASE), ("dense", BASE / "dense")]:
        audit(folder)
        local = read(folder / "native.json")
        inp = read(folder / "inputs.json")
        gold = read(folder / "reference.json")
        loc = read(folder / "locations.json")
        checked = read(folder / "scores.json")
        w = read(BASE / "wide/scores.json")
        for k in ["results", "scores"]:
            checked[k]["wide"] = w[k][stage]
        methods = [k for k in METHODS if k in checked["results"]]
        data = {}
        for p, g in gold.items():
            rows = {t: next((x["rows"] for x in checked["results"][t] if x["p"] == p), {}) for t in methods}
            links = set(g["gold"]).union(*(set(lst) for lst in rows.values()))
            data[p] = dict(topic=g["topic"], terms=inp[p]["terms"], items={})
            for k in sorted(links):
                preset = g["gold"].get(
                    k, {"label": "N", "span": {}, "why": "背景组合，默认无关系。未单独人工标注。"}
                )
                sides = [
                    dict(id=i, **inp[p]["units"][i], location=loc[p + "-" + i]["location"])
                    for i in k.split("~")
                ]
                obs = {}
                for m, values in rows.items():
                    if not values:
                        continue
                    r = values.get(k)
                    obs[m] = dict(
                        considered=bool(r and r["considered"]),
                        valid=r["valid"] if r else "N",
                        output=r["output"] if r else None,
                    )
                data[p]["items"][k] = dict(gold=preset, sides=sides, obs=obs, preset=k in g["gold"])
        out[stage] = dict(
            projects=data,
            methods=methods,
            metrics=checked["scores"],
            native_time=local["embed_s"] + sum(k["seconds"] for k in local["projects"].values()),
        )
    return out


def clean(v):
    return "'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@", "\t", "\r")) else v


def emit():
    data = material()
    panels = {
        "主试验": (
            "main",
            ["native", "codex-1-agent", "codex-1-joint", "codex-2-agent", "codex-2-joint", "wide"],
            "",
        ),
        "压力同题": (
            "main",
            ["native", "codex-1-agent", "codex-1-joint", "antigravity-1-agent", "antigravity-1-joint"],
            "/stress",
        ),
        "追加同主题": ("dense", ["native", "agent", "joint", "union", "wide"], ""),
    }
    payload = dict(data=data, labels=LABELS, methods=METHODS, panels=panels)
    safe = (
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        .replace("<", r"\u003c")
        .replace(">", r"\u003e")
        .replace("&", r"\u0026")
    )
    template = (BASE / "reader.tpl").read_text("utf8")
    assert template.count("__PANEL_DATA__") == 1
    (BASE / "report.html").write_text(template.replace("__PANEL_DATA__", safe), encoding="utf8")
    with (BASE / "metrics.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(
            "样本 方法 对数 预设提示 候选数 召回候选 报警 命中 误提 漏项 关键项 关键命中 关键误提 硬阴性误报 背景误报 双端核对词覆盖 精确率 召回率 F1 请求数 含重试的外发正文字数 不重复单元数 累计请求秒 输入计数 输出计数 缓存计数".split()
        )
        for name, (group, methods, suffix) in panels.items():
            for which in methods:
                r = data[group]["metrics"][which + suffix]
                cost = r["work"]
                w.writerow(
                    [
                        name,
                        METHODS[which],
                        *[
                            r[x]
                            for x in (
                                "universe",
                                "n",
                                "candidates",
                                "proposed",
                                "alerts",
                                "tp",
                                "fp",
                                "fn",
                                "critical",
                                "critical_ok",
                                "critical_fp",
                                "hard_false",
                                "background_false",
                                "focus",
                                "precision",
                                "recall",
                                "f1",
                            )
                        ],
                        *[
                            cost[x]
                            for x in ("requests", "chars", "unique", "seconds", "input", "output", "cache")
                        ],
                    ]
                )
    with (BASE / "evidence.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(
            "项目 主题 证据对 单列参照 参照 核查理由 左稿 左位置 左原话 右稿 右位置 右原话 方法 入选 结果 左原引 右原引 引用有效 核对词完整 输出理由".split()
        )
        for panel in data.values():
            for p, b in panel["projects"].items():
                for k, r in b["items"].items():
                    for m, z in r["obs"].items():
                        o = z["output"]
                        row = [p, b["topic"], k, r["preset"], LABELS[r["gold"]["label"]], r["gold"]["why"]]
                        for s in r["sides"]:
                            row.extend([s["doc"], s["location"], s["text"]])
                        row.extend(
                            [METHODS[m], z["considered"], LABELS[z["valid"]] if z["considered"] else "未入选"]
                        )
                        if o:
                            row.extend(
                                [e["quote"] for e in o["ends"]]
                                + [o["valid"], o["exact_focus"] if r["preset"] else None, o["why"]]
                            )
                        else:
                            row.extend([None] * 5)
                        w.writerow([clean(x) for x in row])


if __name__ == "__main__":
    emit()
