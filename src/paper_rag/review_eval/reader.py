"""Self-contained offline reading copy. No JavaScript, external resources or active content."""

from __future__ import annotations

from html import escape

from .align import strings
from .report import ACTION
from .snapshot import EDITIONS

KINDS = {"M": "漏改", "O": "过度纠错", "P": "原话保护", "U": "依据不足", "E": "其他改动"}
ACTORS = {
    "rules": "本机规则",
    "reference": "人工参照",
    "primary": "主评",
    "secondary": "独立复核",
    "local": "本机检查",
    "api": "API",
    "agent": "清洗助手",
}
HEADER = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>访谈稿清洗 · 质量评测回放</title><style>
body{background:#f7f5f0;color:#1c1917;font:15px/1.75 system-ui,sans-serif;margin:0}
main{max-width:900px;margin:auto;padding:32px 5%;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}
article,section{background:white;border:1px solid #e7e3da;padding:16px 22px;margin:16px 0;border-radius:12px}
h1{font-size:24px;margin:0}h2{font-size:18px;margin:0 0 6px}small,footer{color:#57534e}
b,summary{color:#115d58}summary{cursor:pointer}.pair{display:grid;grid-template-columns:1fr 1fr;margin:10px 0}
.pair>div{padding:12px;background:#faf8f4;white-space:pre-wrap}.pair>div+div{background:#edf7f5}
p{margin:8px 0}mark{background:#f3c46b;color:#352609;border-radius:3px}hr{border:0;border-top:1px solid #e7e3da}
table{border-collapse:collapse;width:100%;text-align:left}th,td{padding:6px;border-bottom:1px solid #e7e3da}
@media(max-width:640px){.pair{grid-template-columns:1fr}article{padding:14px}table{font-size:12px}}
@media print{article{break-inside:avoid}}
</style><main><h1>访谈稿清洗 · 质量评测回放</h1>"""


def quoted(label, value, a, b):
    return (
        f"<div><small>{label}　[{a}, {b})</small><br>{escape(value[:a])}"
        f"<mark>{escape(value[a:b]) or '∅'}</mark>{escape(value[b:])}</div>"
    )


def scores(label, data):
    def pct(v):
        return "—" if v is None else f"{v:.1%}"

    result = []
    for field, name in (("body", "正文"), ("speaker", "发言人")):
        if field not in data:
            continue
        m = data[field]
        result.append(
            f"<section><h2>{label} · {name} · 已复核 {m['reviewed']:d} 段</h2>"
            "<table><tr><th>判据<th>命中<th>误提<th>漏掉<th>精确率<th>召回率<th>F₀.₅</tr>"
        )
        for metric, title in (("detection", "位置"), ("correction", "改法")):
            v = m[metric]
            result.append(
                f"<tr><td>{title}<td>{v['tp']:d}<td>{v['fp']:d}<td>{v['fn']:d}"
                f"<td>{pct(v['precision'])}<td>{pct(v['recall'])}<td>{pct(v['f05'])}</tr>"
            )
        result.append(
            f"</table><p>触及保留范围 {m['touched']:d} / {m['protected']:d} 处　"
            f"无歧义命中 {m['unambiguous']:d} 处　同处多个候选 {m['multiple']:d} 处</p></section>"
        )
    return "".join(result)


def html(result):
    snap = result["snapshot"]
    title = EDITIONS[snap["edition"]]
    summary = result["summary"]
    turns = {s["id"]: (n, s) for n, s in enumerate(snap["segments"], 1)}
    coverage = result["coverage"]
    parts = [
        HEADER,
        f"<p>{escape(snap['project'])}　/　{escape(snap['doc'])}　·　{title}</p>",
        f"<b>{summary['points']} 处提示　高风险 {summary['high']}　判断分歧 {summary['conflicts']}</b>",
        f"<p>本机检查 {len(turns)} 段　主评 {coverage.get('primary', 0)} 段　独立复核 {coverage.get('secondary', 0)} 段</p>",
    ]
    if result["metrics"] is None:
        parts.append("<p>未使用独立人工参照。这里显示核查线索，不能据此计算精确率或召回率。</p>")
    parts.append("<small>位置从 0 起算，含起点、不含终点。∅ 表示此处为空。重叠的不同范围分别保留。</small>")
    for p in result["points"]:
        n, s = turns[p["segment_id"]]
        old, new = strings(s, p["field"])
        kinds = "、".join(KINDS[k] for k in p["labels"])
        notes = " · ".join(
            v
            for v in (
                "高风险" if p["high"] else "",
                "判断有分歧" if p["disagreement"] else "",
                "定位范围不同" if p["related"] else "",
            )
            if v
        )
        role = "发言人" if p["field"] == "speaker" else "正文"
        info = " · ".join(escape(v) for v in (s["speaker"], s["location"], s["time"]) if v)
        parts.append(
            f"<article><small>第 {n} 段 · {role}　{info}</small><h2>{kinds}　<small>{notes}</small></h2>"
            '<div class="pair">'
            + quoted("原稿", old, p["start"], p["end"])
            + quoted(title + ("（已折叠）" if s["folded"] else ""), new, p["c_start"], p["c_end"])
            + "</div>"
        )
        if note := result.get("context", {}).get(s["id"]):
            parts.append("<p><small>现场依据　" + escape(note) + "</small></p>")
        for o in p["opinions"]:
            actor = ACTORS[o["source"]]
            model = escape(" · ".join(v for v in (o.get("model"), o.get("at")) if v))
            parts.append(
                f"<p><b>{actor} · {KINDS[o['kind']]}</b>　{escape(o['reason'])} <small>{model}</small></p>"
            )
            if o.get("accepted"):
                parts.append(
                    "<p>可接受改法　" + escape(" / ".join(x or "删除" for x in o["accepted"])) + "</p>"
                )
            if o.get("suggestion"):
                parts.append("<p>词表建议　" + escape(o["suggestion"]) + "</p>")
        for r in p["related"]:
            parts.append(
                f"<p><small>{ACTORS[r['source']]}圈选了重叠范围　{escape(r['original'] or r['candidate'])}</small></p>"
            )
        for stage in p["silent"]:
            parts.append(f"<p><small>{ACTORS[stage]}检查了此段，未在此处提出问题。</small></p>")
        for d in p["decisions"]:
            parts.append(
                f"<hr><b>研究者 · {ACTION[d['choice']]}</b>　{escape(d['note'])}　<small>{escape(d['at'])}</small>"
            )
        parts.append("</article>")
    if result["metrics"]:
        parts.append(scores(title, result["metrics"]))
        parts.extend(scores("初次入队 · " + ACTORS[k], v) for k, v in result["queue"].items())
    if snap["proposals"]:
        parts.append("<details><summary>清洗建议与审批记录</summary>")
        for item in snap["proposals"]:
            n = turns[item["segment_id"]][0]
            parts.append(f"<p>第 {n} 段 · {escape(item['original'])}</p>")
            for step in item["history"]:
                status = {"pending": "待核对", "approved": "已接受", "rejected": "未采用", "unverified": "已阅，未核实"}[step["status"]]
                parts.append(
                    f"<p><small>{escape(step['at'])}</small>　{status}　{escape(step['suggestion'])}</p>"
                )
        parts.append("</details>")
    for event in result["attempts"]:
        if event["type"] == "start":
            parts.append(
                f"<p>{ACTORS[event['stage']]} · 请求模型 {escape(event['model'])} · 附现场依据 {len(event.get('context_ids', []))} 段</p>"
            )
        if event["type"] == "end":
            parts.append(f"<p>{ACTORS[event['stage']]}　{escape(event['detail'])}</p>")
    parts.append(
        f"<footer>快照 {escape(snap['fingerprint'][:16])}　·　{escape(result['created_at'])}　·　仅供本机核对</footer></main></html>"
    )
    return "\n".join(parts)
