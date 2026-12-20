"""Versioned supporting passages. All references are made against the selected snapshot."""

from __future__ import annotations

import re
from collections import defaultdict

from paper_rag.evidence_store import check, fingerprint

from . import scope

PURPOSES = {
    "identity": "身份与履历",
    "question": "提问与答句",
    "event": "同一事项",
    "stage": "动作与阶段",
    "measure": "口径与单位",
    "scope": "适用范围",
    "date": "生效与时间",
    "exception": "例外与附则",
    "custody": "保管和控制",
}
INVALID = "这条补证不属于当前原话对，或已撤回、失效。请重新核对。"
CHANGED = "补证已有变化。请刷新这对原话，重新核对使用的依据。"
LIMIT = 420


def location(snap, anchor):
    unit = snap["units"][anchor["id"]]
    src = snap["sources"][unit["source"]]
    return dict(
        source=unit["source"],
        edition=src["edition"],
        version=src["version"],
        rev=src["rev"],
        group=src["group"],
        path=src["rel_path"],
        unit=unit["unit"],
        segment=unit["segment"],
        location=unit["location"],
        speaker=unit["speaker"],
        date=src["date"],
        digest=src["digest"],
        quote_hash=fingerprint(anchor["exact"]),
    )


def identity(rid, pid, ref):
    return fingerprint(
        [
            rid,
            pid,
            ref["target"],
            ref["purpose"],
            ref["anchor"],
            ref["binding"],
            ref["proof"],
            ref["citation"],
            ref["serial"],
            ref["required"],
        ]
    )


def validate(snap, rid, pid, ends, ref):
    e = ref["anchor"]
    scope.validate_anchor(snap, e)
    check(ref["target"] in [a["id"] for a in ends] and ref["purpose"] in PURPOSES, INVALID)
    check(ref["binding"] == location(snap, e) and ref["id"] == identity(rid, pid, ref), INVALID)
    check(type(ref["required"]) is bool and type(ref["serial"]) is int and ref["serial"] > 0, INVALID)
    check(
        not any(m["id"] == e["id"] and m["start"] < e["stop"] and e["start"] < m["stop"] for m in ends),
        "补证不能与主引文重叠，请另选位置。",
    )


def source_stamp(proof):
    _, selected, resolved = proof
    return fingerprint([selected["selector"].get("proof"), resolved.get("page"), resolved["location"]])


def make(snap, rid, pid, ends, anchor, target, purpose, serial, live, required=True, origin="manual"):
    check(scope.pair_key(snap, ends) == pid, INVALID)
    check(isinstance(purpose, str) and purpose in PURPOSES and type(required) is bool, INVALID)
    proof = scope.verify_anchor(snap, anchor, live)
    ref = dict(
        anchor=anchor,
        target=target,
        purpose=purpose,
        serial=serial,
        binding=location(snap, anchor),
        proof=source_stamp(proof),
        citation={k: proof[2][k] for k in ("location", "page")},
        required=required,
        origin=origin,
    )
    ref["id"] = identity(rid, pid, ref)
    validate(snap, rid, pid, ends, ref)
    return ref


def prove(snap, rid, pid, ends, ref, live):
    validate(snap, rid, pid, ends, ref)
    proof = scope.verify_anchor(snap, ref["anchor"], live)
    check(
        ref["proof"] == source_stamp(proof)
        and ref["citation"] == {k: proof[2][k] for k in ("location", "page")},
        INVALID,
    )
    return proof


def index(events):
    linked = defaultdict(list)
    for ev in events:
        if ev["type"] in ("link", "unlink"):
            linked[ev["pair_id"]].append(ev)
    return linked


def active(history):
    result = {}
    for row in history:
        if row["type"] == "link":
            r = row["ref"]
            result[r["id"]] = r
        else:
            result.pop(row["ref_id"], None)
    return result


def select(history, ids):
    refs = active(history)
    check(
        isinstance(ids, list)
        and all(isinstance(i, str) and i in refs for i in ids)
        and len(ids) == len(set(ids)),
        INVALID,
    )
    return [refs[i] for i in ids]


def materialize(item, history, snap, rid, live):
    items = {}
    for ev in history:
        if ev["type"] == "link":
            ref = ev["ref"]
            items[ref["id"]] = dict(ref, at=ev["at"], withdrawn=False, stale=False)
        else:
            items[ev["ref_id"]].update(withdrawn=True, withdrawn_at=ev["at"])
    for ref in items.values():
        if ref["withdrawn"]:
            continue
        try:
            prove(snap, rid, item["id"], item["ends"], ref, live)
        except (ValueError, KeyError, IndexError, OSError, RuntimeError):
            ref["stale"] = True
    item.update(supports=list(items.values()), basis_revision=len(history))
    valid = {k for k, r in items.items() if not r["withdrawn"] and not r["stale"]}
    for e in item["opinions"] + item["decisions"] + item["saved"]:
        if e.get("depends"):
            e["invalid"] = not set(e["depends"]) <= valid
    return [r for r in items.values() if r["id"] in valid]


def export_pair(item, include):
    """Do not resurrect an older decision by deleting a later, invalid undo or decision."""
    item["supports"] = [r for r in item["supports"] if include and not (r["withdrawn"] or r["stale"])]
    allowed = {r["id"] for r in item["supports"]}

    def ok(e):
        return (
            not e.get("invalid")
            and set(e.get("depends", [])) <= allowed
            and (include or not e.get("read_support"))
        )

    for field in ("opinions", "saved"):
        item[field] = [e for e in item[field] if ok(e)]
    if not all(map(ok, item["decisions"])):
        item["decisions"] = [item["decision"]] if item["decision"] and ok(item["decision"]) else []
        item["history_filtered"] = True
    if not item["opinions"]:
        item["opinions"] = [dict(actor="manual", kind="U", reason="依赖的补证已失效或未包含在本次导出中。")]


def restrict_snapshot(snap, items):
    primary = {e["id"] for it in items for e in it["ends"]}
    spans = defaultdict(list)
    for it in items:
        for r in it["supports"]:
            e = r["anchor"]
            spans[e["id"]].append(e)
    used = primary | set(spans)
    units = {k: v for k, v in snap["units"].items() if k in used}
    # Preserve absolute code-point offsets without disclosing unselected parts of a support-only turn.
    for uid, refs in spans.items():
        if uid in primary:
            continue
        chars = ["·"] * max(e["stop"] for e in refs)
        for e in refs:
            chars[e["start"] : e["stop"]] = e["exact"]
        units[uid] = dict(units[uid], text="".join(chars), excerpt=True)
    snap["units"] = units
    snap["sources"] = {
        k: {**v, "terms": [], "units": [uid for uid in v["units"] if uid in used]}
        for k, v in snap["sources"].items()
        if used.intersection(v["units"])
    }


def classify(text, policy=False):
    for code, pattern in [
        ("exception", r"附则|除外|但书|例外|另有规定|不适用|豁免|补充条款"),
        ("scope", r"适用|对象|仅限|覆盖|范围|地区|附表|本办法|本条"),
        ("date", r"生效|施行|执行日期|实施日期|起执行|截止|有效期|失效|废止|溯及"),
        ("custody", r"保管|控制人|钥匙|寄存|扣留|取回|归还|搁在"),
        ("identity", r"同名|工号|编号|任职|继任|调任|曾任|调动|履历|不是同一|另一位|两个人"),
        ("measure", r"每户|人均|含税|税后|口径|总计|合计|累计|实付|月结"),
        ("stage", r"阶段|特指|指的是|我说的|指哪|所说的|定义|是指|第一批|第一期|专指"),
        ("question", r"？|\?|请问|哪位|什么时候|问的是"),
    ]:
        if re.search(pattern, text):
            return code
    return "scope" if policy else "event"


def suggestions(snap, ends, excluded=(), limit=6):
    """Use only selected turns. No lookup of an adjacent, unselected document unit."""

    def terms(x):
        return set(re.findall(r"(?=([\u3400-\u9fff]{3}))", x))

    used = set(excluded) | {e["id"] for e in ends}
    candidates = []
    for e in ends:
        u = snap["units"][e["id"]]
        root = snap["sources"][u["source"]]
        for uid in root["units"]:
            if uid in used:
                continue
            v = snap["units"][uid]
            gap = v["unit"] - u["unit"]
            t = v["text"]
            pol = not root["group"]
            purpose = classify(t, pol)
            shared = len(terms(t) & terms(e["exact"]))
            if not pol and abs(gap) > 1 and (purpose == "event" or not shared):
                continue
            if pol and not shared and abs(gap) > 2 and not re.search("适用|施行|例外|附表|附则|定义", t):
                continue
            score = (
                min(shared, 5)
                + 4 * (abs(gap) == 1)
                + 2 * (purpose != "event")
                + 2 * (gap == -1 and purpose == "question")
            )
            candidates.append((-score, abs(gap), uid, e["id"], purpose))
    return [dict(id=k, target=t, purpose=p) for _, _, k, t, p in sorted(candidates)[:limit]]
