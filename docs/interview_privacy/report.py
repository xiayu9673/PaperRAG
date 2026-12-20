"""Make a standalone, read-only comparison of fixed synthetic trials."""

import json
from collections import Counter

from .experiment import SETS, packet
from .fixtures import HERE, corpus, person
from .score import evaluate, positions, predict


def display(name, arm, client):
    docs, labels = corpus()[name]
    spans, stats, seen = predict(name, arm, client)
    spans = sorted(spans)
    score, errors = evaluate(name, spans, seen)
    score.update(stats)
    masked = set().union(*(positions(s) for s in spans))
    expected = set().union(*(positions(x) for x in labels if x[3] != "K"))
    tags = {}
    rows = []
    for k, s in docs.items():

        def reference(a, b, t):
            if t == "K":
                return "需保留"
            if t == "P0":
                return "人未定"
            return (
                ("人" + "甲乙丙丁"[int(t[1:]) - 1])
                if t.startswith("P")
                else dict(I="标识", L="地点", O="单位", Q="经历", B="出生")[t]
            )

        orig = []
        result = []
        by_offset = {x[2]: reference(*x[1:]) for x in labels if x[0] == k}

        def add(segments, text, style):
            if segments and segments[-1][1] == style and style not in ("token", "note"):
                segments[-1][0] += text
            else:
                segments.append([text, style])

        excess = residual = 0
        for i, ch in enumerate(s):
            want = (k, i) in expected
            actual = (k, i) in masked
            lost = actual and not want
            miss = want and not actual
            excess += int(lost)
            residual += int(miss)
            add(orig, ch, "miss" if miss else "extra" if lost else "gold" if want else "")
            if i + 1 in by_offset:
                add(orig, by_offset[i + 1], "note")
            if not actual:
                add(result, ch, "miss" if miss else "")
            for key, a, b, t in spans:
                if key == k and a == i:
                    token = "人" + str(tags.setdefault(t, len(tags) + 1)) if person(t) else "遮"
                    add(result, "〔" + token + "〕", "token")
        issues = [e for e in errors if any(x.startswith(k + "@") for x in e[1:])]
        flags = []
        if residual:
            flags.append(f"漏脱 {residual} 字")
        if excess:
            flags.append(f"多遮 {excess} 字")
        for e in issues:
            if e[0] in ["整处漏脱", "部分漏脱", "多遮"]:
                continue
            msg = e[0]
            if len(e) == 3:
                msg += " ↔ " + next(x.split("@")[0] for x in e[1:] if not x.startswith(k + "@"))
            if msg not in flags:
                flags.append(msg)
        if arm == "C":
            view = packet(name, arm)[1]["rows"][k]
        elif arm == "A":
            view = s
        elif arm == "D":
            view = "仅发送人物编号和关系特征，无正文。"
        else:
            view = "全程在本机，无外发。"
        rows.append([k, orig, result, flags, view, len({(k, i) for i in range(len(s))} & expected & seen)])
    return dict(rows=rows, stats=dict(score))


def generate(client="codex", scope=None):
    out = {}
    for arm in "NVACD":
        data = {p: display(p, arm, client) for p in scope or SETS[client]}
        totals = Counter()
        for item in data.values():
            totals.update(item["stats"])
        out[arm] = dict(total=dict(totals), cases=data)
    return out


def build():
    results = dict(main=generate(), paired=generate(scope="BG"), again=generate("antigravity"))
    data = json.dumps(results, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    snippet = (HERE / "viewer.template").read_text(encoding="utf8")
    (HERE / "report.html").write_text(snippet.replace("/*TRIALS*/", data), encoding="utf8")


if __name__ == "__main__":
    build()
