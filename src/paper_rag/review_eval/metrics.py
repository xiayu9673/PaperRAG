"""Score *edits* against an independent, explicitly reviewed reference, never model votes."""

from __future__ import annotations

import itertools
from collections import defaultdict

from .align import bounds, edits, point, project, require, strings, text, trim

ACTIONS = ("correct", "keep", "listen", "fact", "allow")


def counts(tp, predicted, expected):
    fp, fn = predicted - tp, expected - tp
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": tp / predicted if predicted else None,
        "recall": tp / expected if expected else None,
        "f05": 5 * tp / (5 * tp + 4 * fp + fn) if predicted + expected else None,
    }


def template(snap):
    """Unreviewed rows are skipped, not clean negatives."""
    return [
        {
            "project": snap["project"],
            "doc": snap["doc"],
            "version": snap["version"],
            "revision": snap["revision"],
            "segment_id": s["id"],
            "field": f,
            "text": strings(s, f)[0],
            "reviewed": False,
            "marks": [],
        }
        for s in snap["segments"]
        for f in ("body", "speaker")
        if f == "body" or s["speaker"]
    ]


def references(snap, rows):
    from .snapshot import check_snapshot

    check_snapshot(snap)
    turns = {s["id"]: s for s in snap["segments"]}
    gold = {}
    seen = set()
    require(isinstance(rows, list))
    for r in rows:
        require(
            isinstance(r, dict) and r.get("revision", "") == snap["revision"],
            "参照的工作台版本不符，请使用本稿的独立标注模板。",
        )
        require(
            all(r.get(k) == snap[k] for k in ("project", "doc", "version")),
            "人工参照与项目、稿件或原稿版本不一致。请使用本稿的标注模板。",
        )
        sid, field = r.get("segment_id"), r.get("field")
        require(sid in turns and (sid, field) not in seen, "参照中存在重复或未知发言段。")
        seen.add((sid, field))
        src, _ = strings(turns[sid], field)
        require(
            r.get("text") == src and type(r.get("reviewed")) is bool and isinstance(r.get("marks"), list),
            "参照中的原文或复核状态不符。请按原稿逐段填写。",
        )
        if not r["reviewed"]:
            continue
        spans = set()
        required = []
        for m in r["marks"]:
            require(isinstance(m, dict) and m.get("action") in ACTIONS)
            a, b = bounds(src, m.get("start"), m.get("end"), m.get("original"))
            if field == "speaker":
                require(a == 0 and b == len(src), "请按完整的发言人标签标注。")
            require((a, b, m["action"]) not in spans, "同一处有多个答案时请写入同一条可接受改法。")
            spans.add((a, b, m["action"]))
            if m["action"] in ("correct", "allow"):
                answers = m.get("accepted")
                require(isinstance(answers, list) and 0 < len(answers) <= 32)
                for ans in answers:
                    require(text(ans) != src[a:b], "可接受改法不能与原文相同。")
                required.append((a, b))
            else:
                require((a < b or m["action"] == "keep") and not m.get("accepted"))
        required.sort()
        for (a, b), (c, d) in itertools.pairwise(required):
            require(b <= c and a != c, "必改和可选修改的范围重叠，请拆分或合并后再评分。")
        for a, b, action in spans:
            if action in ("keep", "listen", "fact"):
                require(
                    not any(_touches(i, j, a, b) or (i, j) == (a, b) for i, j in required),
                    "保留、待核范围与修改要求冲突，请先核对标注。",
                )
        gold[sid, field] = r["marks"]
    require(gold, "没有已完整复核的发言段。请先填写人工参照并标为已复核。")
    return gold


def _touches(a, b, c, d):
    return max(a, c) < min(b, d) or (a == b and c < a < d) or a == b == c == d


def _site(mark, field):
    a, b = mark["start"], mark["end"]
    if field == "speaker":
        return [(a, b, x) for x in mark["accepted"]]
    return [trim(a, mark["original"], x) for x in mark["accepted"]]


def _with_groups(predictions, marks, source, field):
    """Rejoin a non-overlapping set only if the entire replacement matches an allowed answer."""
    if field == "speaker":
        return predictions
    result = list(predictions)
    for mark in marks:
        if mark["action"] not in ("correct", "allow"):
            continue
        a, b = mark["start"], mark["end"]
        group = sorted(p for p in result if a <= p[0] and p[1] <= b)
        if len(group) < 2 or any(u[1] > v[0] or u[0] == v[0] for u, v in itertools.pairwise(group)):
            continue
        new = source[a:b]
        for i, j, x in reversed(group):
            new = new[: i - a] + x + new[j - a :]
        if new in mark["accepted"]:
            result = [p for p in result if p not in group] + [trim(a, source[a:b], new)]
    return result


def _field_score(turn, field, marks, predictions, *, final):
    src, _dst = strings(turn, field)
    regions = edits(turn, field)
    wanted = [m for m in marks if m["action"] == "correct"]
    accepted = {key for m in marks if m["action"] == "allow" for key in _site(m, field)}
    preds = list(dict.fromkeys(p for p in _with_groups(predictions, marks, src, field) if p not in accepted))
    # The same reference may admit both a one-character and a whole-name answer.
    # Count their location once even when several distinct corrections were submitted.
    choices = [_site(m, field) for m in wanted]
    canonical = {}
    for mark, answers in zip(wanted, choices):
        span = mark["start"], mark["end"]
        for site in {span} | {p[:2] for p in answers}:
            require(canonical.setdefault(site, span) == span, "参照的等价位置冲突，请先核对标注。")

    def location(p):
        return canonical.get(p[:2], p[:2])

    positions = {location(p) for p in preds}
    found = set()
    fixed = set()
    explicit = set()
    first = 0
    missed = []
    incidents = []

    def record(a, b, kind, why, high=False, **extra):
        if final:
            incidents.append(
                point(
                    turn,
                    field,
                    (a, b),
                    project(regions, a, b),
                    kind,
                    why,
                    level="high" if high else "normal",
                    **extra,
                )
            )

    # Correct candidates get priority. An equivalent narrow edit may have a smaller span.
    for i, m in enumerate(wanted):
        site = m["start"], m["end"]
        here = [p for p in preds if location(p) == site]
        for pos, p in enumerate(here):
            if p in choices[i]:
                found.add(site)
                fixed.add(i)
                first += int(pos == 0)
                if len(here) == 1:
                    explicit.add(i)
                break
        else:
            missed.append((m, site))
    for m, site in missed:
        if site in positions:
            found.add(site)
        record(
            m["start"],
            m["end"],
            "M",
            "位置已改，改法与参照不符" if site in found else "人工参照中的必改点仍未修复",
            m.get("risk") == "high",
            accepted=m["accepted"],
        )
    for a, b, replacement in preds:
        if location((a, b, replacement)) not in found:
            record(a, b, "O", "完整复核范围内，参照没有认可此改动。请核对是否误改。")
    guards = [m for m in marks if m["action"] == "keep"]
    hit = 0
    for m in guards:
        a, b = m["start"], m["end"]
        if any(_touches(i, j, a, b) for i, j, _ in preds):
            record(a, b, "P", "改动触及人工标注的原话保留范围。", True)
            hit += 1
    entity = [i for i, m in enumerate(wanted) if m.get("kind") == "entity"]
    unknown = [i for i in entity if wanted[i].get("known") is False]
    return {
        "detected": len(found),
        "positions": len(positions),
        "fixed": len(fixed),
        "expected": len(wanted),
        "explicit": len(explicit),
        "first": first,
        "chars": len(src),
        "repeated": len(predictions) - len(set(predictions)),
        "predicted": len(preds),
        "entities": len(entity),
        "name_hits": len(fixed.intersection(entity)),
        "unknown": len(unknown),
        "unknown_hits": len(explicit.intersection(unknown)),
        "guards": len(guards),
        "touches": hit,
        "clean": int(not wanted),
        "flagged": int(not wanted and bool(preds)),
        "multi": sum(sum(location(p) == s for p in preds) > 1 for s in positions),
    }, incidents


def _sum(rows):
    def n(k):
        return sum(r[k] for r in rows)

    return {
        "reviewed": len(rows),
        "detection": counts(n("detected"), n("positions"), n("expected")),
        "correction": counts(n("fixed"), n("predicted"), n("expected")),
        "unambiguous": n("explicit"),
        "first_hit": n("first"),
        "wrong_correction": n("detected") - n("fixed"),
        "missed": n("expected") - n("detected"),
        "duplicates": n("repeated"),
        "errors_per_1000": (n("predicted") - n("fixed")) * 1000 / n("chars") if n("chars") else None,
        "multiple": n("multi"),
        "name_hits": n("name_hits"),
        "names": n("entities"),
        "unknown_hits": n("unknown_hits"),
        "unknown": n("unknown"),
        "protected": n("guards"),
        "touched": n("touches"),
        "clean": n("clean"),
        "false_alert": n("flagged"),
    }


def evaluate(snap, reference, *, proposals=None):
    """Return field-specific counts and exact review points. Empty denominators stay null."""
    if reference is None:
        return None, []
    gold = references(snap, reference)
    turns = {s["id"]: s for s in snap["segments"]}
    by_key = defaultdict(list)
    expected_notes = {kind: set() for kind in ("listen", "fact")}
    notes = {kind: set() for kind in expected_notes}
    excluded = 0
    if proposals is not None:
        for p in proposals:
            kind = p["type"]
            sid = p["segment_id"]
            require(
                sid in turns
                and kind in {"text", "entity", "speaker", "number", "format", "fold", "listen", "fact"}
            )
            field = "speaker" if kind == "speaker" else "body"
            src, _ = strings(turns[sid], field)
            a, b = bounds(src, p["start"], p["end"], p["original"])
            if (sid, field) not in gold:
                excluded += 1
                continue
            if kind in notes:
                notes[kind].add((sid, field, a, b))
            elif kind != "fold" and p["target"] == "corrected":
                new = text(p["suggestion"])
                if field == "speaker":
                    require(a == 0 and b == len(src))
                by_key[sid, field].append((a, b, new) if field == "speaker" else trim(a, src[a:b], new))
    result = {"body": [], "speaker": []}
    points = []
    for (sid, field), marks in gold.items():
        for m in marks:
            if m["action"] in expected_notes:
                expected_notes[m["action"]].add((sid, field, m["start"], m["end"]))
        t = turns[sid]
        _, dst = strings(t, field)
        predictions = (
            by_key[sid, field]
            if proposals is not None
            else [(a, b, dst[c:d]) for a, b, c, d in edits(t, field)]
        )
        stats, issues = _field_score(t, field, marks, predictions, final=proposals is None)
        result[field].append(stats)
        points.extend(issues)
    report = {field: _sum(stats) for field, stats in result.items() if stats}
    if proposals is not None:
        report["excluded"] = excluded
        report["notes"] = {
            k: counts(len(v & expected_notes[k]), len(v), len(expected_notes[k])) for k, v in notes.items()
        }
    return report, points
