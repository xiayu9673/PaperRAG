"""Verified, self-contained reading copy. No client, network, app or active library is required."""

from __future__ import annotations

import argparse
import json
from html import escape
from pathlib import Path

from paper_rag.evidence_store import check, fingerprint

from . import decision as adjudication_mod
from . import fact_decision as adjudication
from . import fact_review, facts, gaps, support
from .scope import CHOICES, LABELS_PAIR, pair_key

LEGACY = "PaperRAG/consistency/1"
FORMAT = "PaperRAG/consistency/2"


def pack(report):
    body = dict(format=FORMAT, report=report)
    return dict(**body, checksum=fingerprint(body))


def restore(data):
    check(
        data["format"] in (LEGACY, FORMAT)
        and data["checksum"] == fingerprint(dict(format=data["format"], report=data["report"])),
        "回放内容不完整或已变化，请重新导出。",
    )
    report = data["report"]
    snap = report["snapshot"]
    seen = set()
    for p in report["pairs"]:
        check(p["id"] == pair_key(snap, p["ends"]) and p["id"] not in seen and not p["stale"])
        for e in p["ends"]:
            u = snap["units"][e["id"]]
            check(e["id"] in snap["sources"][u["source"]]["units"])
        for req in p.get("gaps", []):
            check(set(req) == {"side", "target", "purpose", "cause", "status", "required"})
            check(req["side"] in ("L", "R") and req["target"] == p["ends"][req["side"] == "R"]["id"])
            check(
                req["purpose"] in support.PURPOSES
                and req["cause"] in gaps.CAUSES
                and type(req["required"]) is bool
            )
            check(req["status"] in ("stale", "open", "resolved"))
        # v1 contained only primary anchors. Never infer any new support for it.
        if data["format"] == LEGACY:
            check(
                not p.get("supports")
                and not any(x.get("depends") for x in p["opinions"] + p["decisions"] + p["saved"])
            )
        else:
            ids = set()
            for ref in p["supports"]:
                check(not ref["stale"] and not ref["withdrawn"] and ref["id"] not in ids)
                support.validate(snap, report["run_id"], p["id"], p["ends"], ref)
                uid = ref["anchor"]["id"]
                unit = snap["units"][uid]
                check(
                    uid in snap["sources"][unit["source"]]["units"]
                    and uid == f"{unit['source']}.{unit['unit']}"
                )
                ids.add(ref["id"])
            for row in p["opinions"] + p["decisions"] + p["saved"] + [p["decision"] or {}]:
                if row.get("witness"):
                    check(pair_key(snap, row["witness"]))
                    check({q["id"] for q in row["witness"]} == {q["id"] for q in p["ends"]})
                    check(
                        all(
                            any(
                                e["id"] == q["id"] and e["start"] <= q["start"] and e["stop"] >= q["stop"]
                                for e in p["ends"]
                            )
                            for q in row["witness"]
                        )
                    )
                check(not row.get("invalid") and set(row.get("depends", [])) <= ids, support.INVALID)
                check(row.get("pair_id", p["id"]) == p["id"])
                if "adjudication" in row:
                    adjudication_mod.validate_exported_adjudication(row["adjudication"], row, ids, snap)
                if row.get("fact_outcome") is not None:
                    check(row["fact_outcome"] in adjudication.OUTCOMES, support.INVALID)
                if row.get("condition_summary"):
                    for term in row["condition_summary"]:
                        check(
                            term["purpose"] in support.PURPOSES
                            and term["state"] in fact_review.STATES
                            and term["sides"]
                            and set(term["sides"]) <= {"L", "R"},
                            support.INVALID,
                        )
                if row.get("fact_record"):
                    facts.validate_record(
                        row["fact_record"], set(row.get("depends", [])), snap, report["run_id"], p
                    )
            check(set((p.get("assessment") or {}).get("depends", [])) == ids)
            from .ledger import current_choice

            check(p["decision"] == current_choice(p["decisions"]))
        seen.add(p["id"])
    return report


def _quote(snap, e, citation=None):
    unit = snap["units"][e["id"]]
    doc = snap["sources"][unit["source"]]
    meta = " · ".join(
        [
            x
            for x in [
                doc["title"],
                doc["label"],
                unit["speaker"],
                (citation or unit)["location"],
                doc["date"],
            ]
            if x
        ]
    )
    before = "" if unit.get("excerpt") else unit["text"][: e["start"]]
    after = "" if unit.get("excerpt") else unit["text"][e["stop"] :]
    return f"""<section><small>{escape(meta)}</small>
    <blockquote>{escape(before)}<mark>{escape(e["exact"])}</mark>{escape(after)}</blockquote>
    <small>{escape(doc["rel_path"])} · 版本 {escape(doc["version"] or doc["rev"])} · [{e["start"]:d}, {e["stop"]:d})</small></section>"""


def html(data):
    r = restore(data)
    parts = [
        """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
    <title>跨访谈核对 · 离线回放</title><style>
    body{background:#f7f5f0;color:#1c1917;font:15px/1.75 system-ui,sans-serif;max-width:1050px;margin:auto;padding:24px;overflow-wrap:anywhere}
    h1{font-size:22px}h2{font-size:16px}article{background:white;padding:14px 20px;margin:18px 0;border-radius:10px}
    small{color:#57534e}b{color:#115d58}main{display:grid;grid-template-columns:1fr 1fr}
    section{background:#faf8f4;padding:12px;min-width:0}section+section{background:#edf7f5}
    blockquote{margin:6px 0;font-size:16px;white-space:pre-wrap}mark{background:#f3c46b}
    @media(max-width:720px){main{display:block}}@media print{article{break-inside:avoid}}
    </style><h1>跨访谈核对 · 离线回放</h1>""",
        f"<b>{escape(r['project'])}　/　{escape(r['label'])}</b><p>建立于 {escape(r['created'])} · 共 {len(r['pairs'])} 对</p>",
        "<p>本文件为导出当时的选段与意见，已排除当时失效的原话对。文件离线打开后无法跟踪原稿变化，引用前请回工作台核验。位置按码点从 0 起算，不含终点。</p>",
    ]
    parts.append(
        f"<p>本机初筛 {r['summary']['local']:d} 对。以下处理数量为执行时记录，包含后来失效的部分。</p>"
    )
    for row in r.get("review_counts", []):
        parts.append(
            f"<p>{escape(row['actor'])}　复核 {row['compared']:d} 对，其中 {row['negative']:d} 对未提示问题。</p>"
        )
    if r["log"] and r["log"][-1]["type"] not in ("local", "end"):
        parts.append("<p>最后一轮未取得结束记录，部分判断可能尚未返回。</p>")
    if not r["pairs"]:
        parts.append("<p>本次未产生可对读的提示。未比较的材料和遗漏仍需人工核对。</p>")
    if data["format"] == LEGACY:
        parts.append("<p>旧版只读回放，未记录补证依赖。</p>")
    labels = dict(LABELS_PAIR, N="可并存或已排除")
    for i, p in enumerate(r["pairs"], 1):
        decision = CHOICES[p["decision"]["choice"]] if p["decision"] else "待判断"
        kinds = "、".join(dict.fromkeys(labels[o["kind"]] for o in p["opinions"]))
        parts.append(f"<article><h2>{i}　{kinds} · {decision}</h2><main>")
        parts.extend(_quote(r["snapshot"], e) for e in p["ends"])
        parts.append("</main>")
        if p.get("assessment"):
            parts.append(f"<p><b>本机核对</b>　{escape(p['assessment']['reason'])}</p>")
            for step in p["assessment"]["criteria"]:
                if step["status"] != "na":
                    parts.append(f"<p>{escape(step['name'])}　{escape(step['reason'])}</p>")
        for req in p.get("gaps", []):
            status = {"open": "待补", "stale": "依据已失效", "resolved": "已核对"}[req["status"]]
            parts.append(
                f"<p>{gaps.SIDES[req['side']]} · {support.PURPOSES[req['purpose']]} · {gaps.CAUSES[req['cause']]} · {status}</p>"
            )
        names = {}
        for n, ref in enumerate(p.get("supports", []), 1):
            side = "左" if ref["target"] == p["ends"][0]["id"] else "右"
            names[ref["id"]] = "补证 " + str(n)
            parts.append(f"<p><b>补证 {n} · {side}侧 · {support.PURPOSES[ref['purpose']]}</b></p>")
            parts.append(_quote(r["snapshot"], ref["anchor"], ref["citation"]))

        def deps(event):
            return "　" + "、".join(names[k] for k in event["depends"]) if event.get("depends") else ""

        def facts_replay(row):
            record = row.get("fact_record")
            if not record:
                return
            parts.append(f"<details><summary>当时的逐项核对 · {labels[record['kind']]}</summary>")
            parts.append(f"<p>{escape(record['reason'])}</p>")
            for step in record["checks"]:
                parts.append(
                    f"<p>{support.PURPOSES[step['purpose']]} · {facts.STATUS[step['state']]}　{escape(step['reason'])} {escape(step['formula'])}{deps(step)}</p>"
                )
            for pos in record["positions"]:
                unit = r["snapshot"]["units"][pos["unit"]]
                text = unit["text"][pos["start"] : pos["stop"]]
                parts.append(
                    f"<p>{gaps.SIDES[pos['side']]} · {facts.ACTS[pos['act']]} · {escape(unit['location'])} · 第 {pos['start'] + 1}–{pos['stop']} 字　{escape(text)}</p>"
                )
            parts.append("</details>")

        if p.get("history_filtered"):
            parts.append("<p>已略去依赖失效或未导出补证的历史判断。</p>")
        for o in p["opinions"]:
            who = {"local": "本机线索", "manual": "手工对读", "basis": "补证核对"}.get(o["actor"], o["actor"])
            parts.append(f"<p><b>{escape(who)} · {labels[o['kind']]}</b>　{escape(o['reason'])}{deps(o)}</p>")
            facts_replay(o)
            if o.get("condition_summary"):
                outcome_text = adjudication.OUTCOMES.get(o.get("fact_outcome"), "")
                outcome_note = f"（{outcome_text}）" if outcome_text else ""
                parts.append(
                    f"<p>逐项复核 · 助手原判为{labels[o['reported_kind']]}，本轮保留{labels[o['kind']]}{outcome_note}。</p>"
                )
                for term in o["condition_summary"]:
                    which = "、".join(gaps.SIDES[s] for s in term["sides"])
                    parts.append(
                        f"<small>{which} · {support.PURPOSES[term['purpose']]} · {fact_review.STATES[term['state']]}</small>"
                    )
            if o.get("incomplete"):
                parts.append(f"<small>助手返回 {labels[o['reported_kind']]}，依据不足，保留待核。</small>")
            adj = o.get("adjudication")
            if isinstance(adj, dict):
                if adj.get("status") == "unrecorded":
                    parts.append("<small>末步判别记录：未记录</small>")
                elif adj.get("version") == adjudication_mod.VERSION:
                    out = adj["outcome"]
                    if out.get("changed") and out.get("override_reason"):
                        parts.append(f"<small>末步调整　{escape(out['override_reason'])}</small>")
                    elif not out.get("local_verified"):
                        parts.append("<small>本机未独立核实，保留带出处的助手建议。</small>")
            if o.get("witness"):
                parts.append(
                    "<small>复核主引　" + " ／ ".join(escape(e["exact"]) for e in o["witness"]) + "</small>"
                )
        for ev in p.get("checks", []):
            if ev["kind"] == "N":
                parts.append(f"<p>{escape(ev['actor'])}　在对应选段未提示问题。</p>")
        for ev in p["decisions"]:
            facts_replay(ev)
            parts.append(
                f"<p><small>{escape(ev['at'])}</small>　{CHOICES[ev['choice']]}　{escape(ev['note'])}{deps(ev)}</p>"
            )
        for ev in p["saved"]:
            parts.append(f"<p>已存入研究问题　{escape(ev['title'])}　{escape(ev['reason'])}</p>")
        parts.append("</article>")
    parts.append(f"<footer>回放摘要　{escape(data['checksum'])}</footer></html>")
    return "\n".join(parts)


def main():
    cmd = argparse.ArgumentParser(description=__doc__)
    cmd.add_argument("input", type=Path, help="跨访谈回放 JSON")
    cmd.add_argument("--out", type=Path, required=True, help="新建离线 HTML")
    args = cmd.parse_args()
    try:
        content = html(json.loads(args.input.read_text("utf-8-sig")))
        with args.out.open("x", encoding="utf8") as f:
            f.write(content)
    except (KeyError, ValueError, OSError, TypeError, IndexError, AttributeError, RecursionError):
        cmd.error("请核对回放包并选择尚不存在的输出文件。")
