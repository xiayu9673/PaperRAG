"""Build an immutable local baseline and replay separate, append-only opinions."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import UTC, datetime

from paper_rag.review_rules import _PROTECTED, local_proposals

from .align import digest, edits, identity, point, project, require, strings, text
from .metrics import evaluate
from .snapshot import check_snapshot

RULE_VERSION = "review-local/1"
RISK = re.compile(
    r"我|他|她|谁|你|人家|我们|俺|咱|听说|听人|亲眼|据说|估计|好像|大概|才|就|先|后|如果|因为|要是|所以|说|[「」『』‘’]|元|户|亩"
)
ACTION = {
    "keep": "保留原话",
    "listen": "待回听",
    "check": "查证依据",
    "revise": "需要修订",
    "clear": "撤回判断",
}


def now():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def original_proposals(snap):
    """Recover the submitted, pre-human-edit form, never credit a later human rewrite."""
    for item in snap["proposals"]:
        if item["source"] not in ("local", "agent", "api"):
            continue
        history = item["history"]
        if not history or history[0].get("status") != "pending":
            continue
        first = next((r["prior"] for r in history if r.get("prior")), item)
        yield {
            **item,
            "type": first["type"],
            "target": first["target"],
            "suggestion": history[0]["suggestion"],
        }


def local_checks(snap, terms=()):
    """Rules flag possible problems. Never treat flags or missing warnings as labels."""
    triggers = defaultdict(list)
    for t in snap["segments"]:
        for field in ("body", "speaker"):
            src, dst = strings(t, field)
            regions = edits(t, field)
            for a, b, c, d in regions:
                before, after = src[a:b], dst[c:d]
                if field == "speaker":
                    reason = "发言人发生变化，请核对说话人归属。"
                elif not dst or len(src.strip()) <= 4 and not after.strip():
                    reason = "短答或整段被删，请回听确认。"
                elif re.search("[?？!！“”「」]", before + after):
                    reason = "问句、语气或引语边界发生变化。"
                elif _PROTECTED.search(before + after) or RISK.search(before + after):
                    reason = "改动涉及可能影响原意的字词、数值或口语线索。"
                else:
                    reason = ""
                triggers[t["id"]].append(
                    point(
                        t,
                        field,
                        (a, b),
                        (c, d),
                        "P" if reason else "E",
                        reason or "正文发生改动，请对照原稿。",
                    )
                )
        if t["folded"]:
            triggers[t["id"]].append(
                point(
                    t,
                    "body",
                    (0, len(t["original"])),
                    (0, len(t["candidate"])),
                    "P" if len(t["original"].strip()) <= 4 else "U",
                    "易读稿中此段已折叠，请核对有无实质回答。",
                )
            )
    if terms:
        turns = {s["id"]: s for s in snap["segments"]}
        rows = [{"id": t["id"], "original": t["original"], "speaker": t["speaker"]} for t in turns.values()]
        for suggestion in local_proposals(rows, terms, snap["doc"]):
            if suggestion["type"] not in ("entity", "speaker"):
                continue
            t = turns[suggestion["segment_id"]]
            field = "body" if suggestion["type"] == "entity" else "speaker"
            a = suggestion.get("start", 0)
            b = a + len(suggestion["original"])
            c, d = project(edits(t, field), a, b)
            if strings(t, field)[1][c:d] == suggestion["original"]:
                triggers[t["id"]].append(
                    point(
                        t,
                        field,
                        (a, b),
                        (c, d),
                        "M",
                        "仍有词表候选，请结合语境核对。",
                        suggestion=suggestion["suggestion"],
                    )
                )
    return [p for pts in triggers.values() for p in pts]


def build(snap, reference=None, terms=(), context=None):
    check_snapshot(snap)
    notes = {} if context is None else context
    require(
        isinstance(notes, dict) and set(notes) <= {s["id"] for s in snap["segments"]},
        "现场依据必须属于本次评测的发言段。",
    )
    for value in notes.values():
        text(value, 400, nonempty=True)
    require(
        not (reference is not None and snap["edition"] == "readable"),
        "易读稿仅检查改动和折叠，请用忠实稿对照逐字参照。",
    )
    metrics, issues = evaluate(snap, reference)
    first = list(original_proposals(snap))
    queue = {}
    if reference is not None and first:
        for source in sorted({p["source"] for p in first}):
            queue[source] = evaluate(snap, reference, proposals=[p for p in first if p["source"] == source])[
                0
            ]
    return {
        "snapshot": snap,
        "context": notes,
        "metrics": metrics,
        "queue": queue,
        "reference_id": digest(reference) if reference is not None else None,
        "rule_version": RULE_VERSION,
        "rules": local_checks(snap, terms),
        "reference_points": issues,
        "reference": reference,
        "created_at": now(),
    }


def replay(record, events=()):
    """A no-issue second opinion cannot overwrite the first; each source retains its vote."""
    snap = record["snapshot"]
    order = {t["id"]: i for i, t in enumerate(snap["segments"])}
    points = {}
    coverage = defaultdict(set)
    decisions = defaultdict(list)
    attempts = []

    def add(source, p):
        key = digest(identity(p))[:24]
        item = points.setdefault(
            key,
            dict(
                id=key,
                **{
                    k: p[k]
                    for k in (
                        "segment_id",
                        "field",
                        "start",
                        "end",
                        "c_start",
                        "c_end",
                        "original",
                        "candidate",
                    )
                },
                opinions=[],
                decisions=[],
                high=False,
            ),
        )
        opinion = {k: v for k, v in p.items() if k not in item}
        opinion["source"] = source
        item["opinions"].append(opinion)
        if p["level"] == "high":
            item["high"] = True

    for p in record["rules"]:
        add("rules", p)
    for p in record["reference_points"]:
        add("reference", p)
    models = {}
    for e in events:
        if e["type"] == "start":
            models[e["attempt"]] = e["model"]
        if e["type"] == "batch":
            for p in e["points"]:
                add(
                    e["stage"],
                    dict(p, at=e.get("at"), batch=e.get("batch"), model=models.get(e.get("attempt"))),
                )
            coverage[e["stage"]].update(e["completed"])
        if e["type"] == "decision":
            decisions[e["point_id"]].append(e)
        if e["type"] in ("start", "batch", "end", "request", "failure"):
            attempts.append({k: v for k, v in e.items() if k not in {"points", "completed", "indices"}})
    by_turn = defaultdict(list)
    for p in points.values():
        by_turn[p["segment_id"], p["field"]].append(p)
    for key, p in points.items():
        p["decisions"] = decisions[key]
        grades = defaultdict(set)
        for op in p["opinions"]:
            if op["kind"] != "E":
                grades[op["source"]].add(op["kind"])
        related = []
        for stage, seen in coverage.items():
            if p["segment_id"] not in seen or stage in grades:
                continue
            # A wider quote of the same issue is not a silent vote. Preserve
            # each pair of coordinates for strict scoring and for adjudication.
            overlaps = [
                q
                for q in by_turn[p["segment_id"], p["field"]]
                if q is not p
                and (
                    max(p["start"], q["start"]) < min(p["end"], q["end"])
                    or max(p["c_start"], q["c_start"]) < min(p["c_end"], q["c_end"])
                )
            ]
            nearby = [
                {
                    "source": stage,
                    "point_id": q["id"],
                    "kind": o["kind"],
                    "original": q["original"],
                    "candidate": q["candidate"],
                    "reason": o["reason"],
                }
                for q in overlaps
                for o in q["opinions"]
                if o["source"] == stage and any(o["kind"] in kinds for kinds in grades.values())
            ]
            if nearby:
                related.extend(nearby)
            else:
                grades[stage] = set()
        p["related"] = related
        # Protection already includes an overcorrection. An extra O label alone is not dissent.
        assessments = {frozenset(v - {"O"} if "P" in v else v) for v in grades.values()}
        p["disagreement"] = len(assessments) > 1
        p["labels"] = sorted(set().union(*grades.values()) or {"E"})
        p["silent"] = [k for k, v in grades.items() if not v]
    entries = sorted(
        points.values(),
        key=lambda p: (
            not p["high"],
            not p["disagreement"],
            p["labels"] == ["E"],
            order[p["segment_id"]],
            p["field"],
            p["start"],
        ),
    )
    return {
        "snapshot": snap,
        "evaluation_id": record.get("run_id"),
        "points": entries,
        "context": record.get("context", {}),
        "metrics": record["metrics"],
        "queue": record["queue"],
        "rule_version": record["rule_version"],
        "reference_id": record["reference_id"],
        "created_at": record["created_at"],
        "attempts": attempts,
        "coverage": {k: len(v) for k, v in coverage.items()},
        "summary": {
            "total": len(order),
            "points": len(entries),
            "high": sum(p["high"] for p in entries),
            "conflicts": sum(p["disagreement"] for p in entries),
            "boundaries": sum(bool(p["related"]) for p in entries),
            "kinds": dict(Counter(c for p in entries for c in p["labels"])),
        },
    }
