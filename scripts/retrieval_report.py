"""Compare paired runs locally. Outputs include private quotations and must stay with the corpus."""
from __future__ import annotations

import argparse
import json
import re
from html import escape
from pathlib import Path

from scripts.evaluate_retrieval import digest, records, summary

GROUPS = {"theory": "理论研究", "interview": "访谈与口语", "archive": "政策与档案",
          "semantic": "语义改写", "cross": "跨语言", "long": "长段后部",
          "challenge": "反例与干扰", "dual": "双库检索"}


def pair(expected, results):
    """Reject missing, duplicated or mismatched rows instead of silently shrinking the denominator."""
    index = {(r["id"], r["probe"]): r for r in results}
    if len(index) != len(results) or set(index) != set(expected):
        raise ValueError("题集与结果数量或编号不一致。")
    for key, gold in expected.items():
        row = index[key]
        if row["gold"] != gold:
            raise ValueError("证据标注已经变化。")
        for field in ("recall", "scored", "ranked"):
            if len(set(row[field])) != len(row[field]):
                raise ValueError("同一片段在一题内重复计分。")
        all_ids = row["recall"] + row.get("expanded", [])
        if len(all_ids) != len(set(all_ids)) or not set(row["ranked"]) <= set(row["scored"]) <= set(all_ids):
            raise ValueError("结果包含未经评分或未召回的片段。")
    return index


def compare(before, after):
    if [(r["id"], r["probe"], r["recall"], r["gold"]) for r in before] != [
            (r["id"], r["probe"], r["recall"], r["gold"]) for r in after]:
        raise ValueError("两次运行必须使用相同的有序候选和证据标注。")
    def changes(a, b):
        return [x["id"] for x, y in zip(a, b, strict=True)
                if set(x["gold"]).intersection(x["ranked"][:10]).difference(y["ranked"][:10])]
    return dict(lost=changes(before, after), gained=changes(after, before))


def load_runs(folder, questions, labels):
    if len(set(labels)) != 3 or any(not re.fullmatch("[A-Za-z0-9_-]+", x) for x in labels):
        raise ValueError("请指定三个不同的评测标签。")
    manifest = json.loads((folder/"recall.json").read_text())
    for name in ("recall.jsonl", "questions.jsonl", "corpus.jsonl"):
        if manifest[name] != digest(folder/name):
            raise ValueError("评测输入已变化，请重新评测。")
    paired = {}
    for split in ("dev", "test"):
        expected = {(q["id"], p): q["gold"] for q in questions if q["split"] == split
                    for p in ([False, True] if q["category"] == "challenge" else [False])}
        for label in labels:
            rows = pair(expected, records(folder/f"{label}-{split}.jsonl"))
            for key in expected:
                paired.setdefault(key, []).append(rows[key])
    return paired


def aggregate(questions, paired, labels):
    tables = {}
    groups = list(dict.fromkeys(q["category"] for q in questions))
    for name in ["all", "dev", "test", *groups, "probe"]:
        selected = [paired[q["id"], name == "probe"] for q in questions
                    if name in ("all", q["split"], q["category"]) or
                    (name == "probe" and q["category"] == "challenge")]
        if selected:
            a, b, c = zip(*selected, strict=True)
            tables[name] = {"runs": {key: summary(rows) for key, rows in zip(labels, (a, b, c), strict=True)},
                            "vs_reference": compare(a, c), "vs_previous": compare(b, c)}
    return tables


def position(row, key):
    gold = set(row["gold"])
    return next((i for i, value in enumerate(row[key], 1) if value in gold), None)


def report(folder, labels, names):
    questions = records(folder/"questions.jsonl")
    corpus = records(folder/"corpus.jsonl")
    paired = load_runs(folder, questions, labels)
    counts = aggregate(questions, paired, labels)
    (folder/"quality.json").write_text(json.dumps(counts, ensure_ascii=False, indent=2), encoding="utf-8")
    files = folder/"inventory.jsonl"
    paths = {d["id"]: d["rel"] for d in records(files)} if files.exists() else {}
    title = "检索质量核对"
    lines = []
    for q in questions:
        for probe in ([False, True] if q["category"] == "challenge" else [False]):
            a, b, c = paired[q["id"], probe]
            pos = [position(r, "ranked") for r in (a, b, c)]
            status = ("新进入前十" if not pos[1] and pos[2] else "掉出前十" if pos[1] and not pos[2]
                      else "仍在前十" if pos[2] else "初筛未命中" if not position(c, "recall") and not position(c, "scored")
                      else "未进入精排" if not position(c, "scored") else "精排十名外")
            group = GROUPS.get(q["category"], q["category"])
            split = "压力测试" if probe else ("独立验收" if q["split"] == "test" else "开发")
            details = []
            for key in q["gold"]:
                row = corpus[key]
                source = paths.get(row["doc"], str(row["doc"]))
                details.append(f'<p>{escape(source)} · {escape(row["loc"])} · 片段 {key}</p>'
                               f'<blockquote>{escape(row["text"])}</blockquote>')
            initial = position(c, "recall") or ("补充召回" if position(c, "scored") else None)
            p = " · ".join(f"{escape(name)} {rank or '前十外'}" for name, rank in zip(names, pos, strict=True))
            lines.append(f'<details data-found="{int(bool(pos[2]))}" data-status="{status}" data-group="{escape(group)}" data-split="{split}">'
                         f'<summary><span class="number">{escape(q["id"])}</span><span>{escape(q["query"])}</span>'
                         f'<b>{status}</b></summary><p>{split} · {escape(group)} · 初筛 {initial or "未命中"} · {p}</p>'
                         + "".join(details) + '</details>')
    table = []
    for group, label in [("all", "全部"), ("dev", "开发"), ("test", "独立验收"), *GROUPS.items(),
                         ("probe", "第 26 名压力测试")]:
        if group not in counts:
            continue
        section = counts[group]
        a, b, c = section["runs"].values()
        table.append(f'<tr><th scope="row">{label}</th><td>{a["n"]}</td>'
                     + "".join(f'<td>{x["recall10"]:.1%}</td>' for x in (a, b, c))
                     + f'<td>{c["ndcg5"]:.3f}</td><td>{len(section["vs_previous"]["gained"])}</td>'
                       f'<td>{len(section["vs_previous"]["lost"])}</td></tr>')
    def select(field, title, values):
        return (f'<select aria-label="{title}" id="{field}"><option value="">{title}</option>'
                + "".join(f"<option>{escape(x)}</option>" for x in values) + "</select>")
    filters = (select("split", "结果分组", ["开发", "独立验收", "压力测试"]) +
               select("group", "全部题型", list(dict.fromkeys(GROUPS.get(q["category"], q["category"]) for q in questions))) +
               select("status", "全部结果", ["新版前十未命中", "新进入前十", "掉出前十", "仍在前十", "初筛未命中", "未进入精排", "精排十名外"]))
    tokens = (Path(__file__).resolve().parents[1]/"src/paper_rag/web/styles.css").read_text(encoding="utf-8").split("}", 1)[0]+"}"
    html = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{title} · PaperRAG</title><style>{tokens}{STYLE}</style>
<main><header>PaperRAG　/　本机评测　·　含研究资料原文，请勿转发</header>
<h1>{title}</h1><p>{len(questions)} 道问题，{len(corpus):,} 个片段，来自 {len(set(r["doc"] for r in corpus))} 份文件。
表中百分比为已标注证据进入前十的比例。同一问题可能还有其他有效证据。前五得分按证据排名折算，满分为 1。</p>
<div class="scroll"><table><thead><tr><th>范围</th><th>题数</th>
{''.join('<th>'+escape(n)+'</th>' for n in names)}
<th>新版前五得分</th><th>新增</th><th>丢失</th></tr></thead>
<tbody>{''.join(table)}</tbody></table></div>
<p>新增和丢失均相对{escape(names[1])}。选择「新版前十未命中」可集中复核遗漏。压力测试单独把已知证据置于第 26 位，不计入自然检索成绩。</p>
<h2>逐题核对</h2>
<div class="tools">{filters}<input type="search" id="word" aria-label="搜索题号或问题" placeholder="输入题号或关键词">
<button id="reset">重置</button><span role="status" id="matches"></span></div>
<section>{''.join(lines)}</section></main><script>{JS}</script></html>"""
    (folder/"report.html").write_text(html, encoding="utf-8")


STYLE = """
* {box-sizing:border-box}
body {margin:0;font:14px/1.7 -apple-system,BlinkMacSystemFont,"Microsoft YaHei",sans-serif;
    color:var(--ink);background:var(--bg-canvas);font-variant-numeric:tabular-nums}
main {max-width:1100px;padding:24px;margin:auto}
header,p,.number {color:var(--ink-secondary)}
h1 {font-size:22px;margin:12px 0} h2 {font-size:16px;margin:22px 0 10px}
.scroll {overflow-x:auto} table {border-collapse:collapse;background:var(--bg-surface);width:100%;white-space:nowrap}
th,td {text-align:right;padding:6px 9px;border-bottom:1px solid var(--border);font-size:13px}
th:first-child {text-align:left} th {font-weight:600}
thead,tbody tr:first-child {background:var(--theory-soft);color:var(--theory-strong)}
tbody tr:last-child {background:var(--primary-soft);color:var(--primary-strong)}
.tools {display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:10px 0}
input,button,select {font:inherit;color:var(--ink);background:var(--bg-surface);border:1px solid var(--ink-muted);
    border-radius:var(--radius-sm);padding:5px 8px}input {flex:1;min-width:140px}
:focus-visible {outline:2px solid var(--theory);outline-offset:2px}
summary {cursor:pointer;display:grid;gap:12px;grid-template-columns:60px 1fr auto;padding:12px 6px;align-items:start}
.number::before {content:"＋ "}details[open] .number::before {content:"− "}
summary:hover,button:hover {background:var(--bg-hover)} button {cursor:pointer}
details {border-bottom:1px solid var(--border);overflow-wrap:anywhere}
details[open] {background:var(--bg-surface);padding-bottom:8px}
details p,blockquote {margin:10px 16px;font-size:13px}
b {font-weight:500;color:var(--cleaning-strong);font-size:13px}
details[data-status='掉出前十'] b {color:var(--danger)}
blockquote {border-left:3px solid var(--theory);padding:6px 12px;white-space:pre-wrap}
"""
JS = """
const byId = id => document.getElementById(id);
const fields = ["group", "split"];
function update() {
  let count = 0;
  const query = byId("word").value.trim().toLowerCase();
  const status = byId("status").value;
  for (const row of document.querySelectorAll("details")) {
    row.hidden = (!byId("split").value && row.dataset.split === "压力测试")
      || (status === "新版前十未命中" && row.dataset.found === "1")
      || (status && status !== "新版前十未命中" && row.dataset.status !== status)
      || fields.some(id => byId(id).value && row.dataset[id] !== byId(id).value)
      || !row.querySelector("summary").textContent.toLowerCase().includes(query);
    if (!row.hidden) count++;
  }
  byId("matches").textContent = count ? count + " 题" : "无匹配项，请调整条件";
}
document.querySelector(".tools").addEventListener("input",update);
byId("reset").onclick = () => {
  for (const id of [...fields,"status","word"]) byId(id).value = "";
  update();
};
update();
"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--labels", nargs=3, default=["v211", "v212", "current"])
    parser.add_argument("--names", nargs=3, default=["2.1.1", "提速版", "新版"])
    args = parser.parse_args()
    report(args.folder, args.labels, args.names)
