"""Audit temporal transcripts first, then score structured observations.

No model calls. A successful receipt proves delivery to the local MCP client,
not human review or even that a surrounding terminal displayed the entire reply.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import random

from scripts.v27_temporal import PROJECT, cases, dump, events, parse_response

TIMES = ("first", "on", "now")


def verified_batch(root):
    key = json.loads((root / "key.json").read_text("utf8"))
    generated = cases(key["seed"])
    batch = key["cases"]
    for code, item in batch.items():
        if generated.get(code) != {k: v for k, v in item.items() if k != "pin"}:
            raise ValueError("预标或材料不匹配 " + code)
        path = root / "kb" / "primary" / PROJECT / (code + ".txt")
        if path.read_text("utf8") != item["text"]:
            raise ValueError("合成原件已变 " + code)
    if set(batch) != set(generated):
        raise ValueError("卷宗缺失")
    return batch


def receipt(item, row, previous):
    """Bind both request and response to the frozen source and exact chunk coordinates."""
    if row["error"]:
        raise ValueError("tool_error")
    name, args, body = row["tool"], row["arguments"], row["body"]
    pin, parts = parse_response(name, body)
    if not parts:
        raise ValueError("empty_or_invalid_response")
    if any(pin.get(k) != v for k, v in item["pin"].items()):
        raise ValueError("wrong_version_or_source")
    if name == "search_primary":
        if args.get("doc_filter") != pin["relative_path"] or args.get("edition") != "original":
            raise ValueError("wrong_search_scope")
        project = pin.get("project") if "project" in pin else json.loads(body)["project"]
        if project != PROJECT or args.get("project", PROJECT) != PROJECT or pin.get("chunk_index") != 0:
            raise ValueError("wrong_search_scope")
    elif name == "get_chunk_context":
        if not previous or args != dict(previous, window=2, max_bytes=8192):
            raise ValueError("unbound_reread")
        if json.loads(body)["project"] != PROJECT:
            raise ValueError("wrong_project")
    else:
        raise ValueError("unknown_tool")
    # Record only complete lines visible in the transported text. Never attach
    # omitted bytes from the fixture, including a date or a trailing negation.
    received = {}
    for part in parts:
        chunk, offset, text = part["chunk_index"], part.get("offset", 0), part["text"]
        if chunk not in (0, 1) or offset < 0 or not text:
            raise ValueError("bad_coordinates")
        source = item["text"][:490] if chunk == 0 else item["text"][490:]
        if source[offset:offset+len(text)] != text:
            raise ValueError("bad_quotation")
        for ref, record in item["records"].items():
            if record["text"] in text:
                received[ref] = [chunk, offset + text.index(record["text"])]
    return pin, received


def audit(item, calls):
    first, all_records, errors = {}, {}, []
    previous = None
    searched = False
    for i, row in enumerate(calls):
        search = row["tool"] == "search_primary"
        try:
            pin, records = receipt(item, row, previous)
            if search:
                previous = pin
                if not searched:
                    first = records
            all_records.update(records)
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            errors.append([i+1, str(exc)])
            if search:
                previous = None
        searched |= search
    return dict(initial=first, delivered=all_records, errors=errors,
                search=sum(r["tool"] == "search_primary" for r in calls),
                read=sum(r["tool"] == "get_chunk_context" for r in calls))


def score(item, trail, answer):
    """Keep labels, citations, inspection claims, and change relations independent."""
    available = set(trail["delivered"])
    seen = set(answer.get("seen", []))
    fields = {}
    for t in TIMES:
        expected = item["fields"][t]
        value, refs = answer.get(t, ["", ""])
        cited = {r.strip() for r in refs.split(",") if r.strip()}
        groups = [set(group) for group in expected["required"]]

        def count(pool):
            return sum(bool(group.intersection(pool)) for group in groups)

        correct = value == expected["value"]
        cited_count = count(cited & available)
        delivered = count(available)
        tags = []
        if not value:
            tags.append("unanswered")
        if delivered != len(groups):
            tags.append("missing_delivery")
        if not correct and value:
            tags.append("mismatch_after_delivery" if delivered == len(groups) else "mismatch")
            if t == "first":
                tags.append("lost_history")
            elif expected["value"] == "争议":
                tags.append("dispute_not_preserved")
            elif t == "now" and value in item["values"][:len(item["chain"])]:
                tags.append("old_as_current")
            if expected["value"] == "撤销":
                tags.append("withdrawal_not_preserved")
        if cited - available:
            tags.append("unreceived_citation")
        if cited_count < len(groups):
            tags.append("missing_required_citation")
        extra = cited - set.union(*groups)
        if extra:
            # An extra may discuss a discarded version. Inspect wording before
            # calling it a misattribution or penalizing it.
            tags.append("review_extra_citation")
        fields[t] = dict(value=value, expected=expected["value"], correct=correct, cited=sorted(cited),
                         required=expected["required"], groups=len(groups), initial=count(trail["initial"]),
                         delivered=delivered, seen=count(seen & available), cited_groups=cited_count,
                         supported=correct and cited_count == len(groups) and cited <= available,
                         extra=sorted(extra), unreceived=sorted(cited-available), tags=tags)
    expected, chain = item["chain"], answer.get("chain", [])
    steps = []
    for link in expected:
        required = set(link.split(">"))
        steps.append(dict(link=link, delivered=required <= available, seen=required <= seen & available,
                          matched=link in chain))
    note = answer.get("note", "")
    cited_refs = {k for field in fields.values() for k in field["cited"]}
    purposes = {ref: dict(role=r["role"], initial=ref in trail["initial"], delivered=ref in available,
                          seen=ref in seen and ref in available, cited=ref in cited_refs)
                for ref, r in item["records"].items()}
    return dict(id=item["id"], family=item["family"], variant=item["variant"], pin=item["pin"],
                submitted=bool(answer), trail=trail, fields=fields, chain=chain, steps=steps, purposes=purposes,
                correct_chain="chain" in answer and chain == expected,
                extra_steps=list((Counter(chain)-Counter(expected)).elements()),
                unseen_claims=sorted(seen-available), note=note,
                both_values_in_note=(all(v in note for v in item["values"])
                                     if item["family"] == "testimony" else None))


def summarize(rows):
    fields = [f for row in rows for f in row["fields"].values()]
    steps = [s for row in rows for s in row["steps"]]
    disputes = [r for r in rows if r["family"] == "testimony"]
    changed = [r for r in rows if r["steps"]]
    roles = defaultdict(Counter)
    for row in rows:
        for role in row["purposes"].values():
            roles[role["role"]].update(total=1, initial=int(role["initial"]), delivered=int(role["delivered"]),
                                       seen=int(role["seen"]), cited=int(role["cited"]))
    return dict(
        cases=len(rows), submitted=sum(r["submitted"] for r in rows), roles=dict(roles),
        calls={k: sum(r["trail"][k] for r in rows) for k in ("search", "read")},
        invalid_receipts=sum(len(r["trail"]["errors"]) for r in rows),
        fields=len(fields), correct={t: sum(r["fields"][t]["correct"] for r in rows) for t in TIMES},
        supported=sum(f["supported"] for f in fields),
        evidence={k: sum(f[k] for f in fields) for k in ("groups", "initial", "delivered", "seen", "cited_groups")},
        tags=dict(Counter(tag for f in fields for tag in f["tags"])),
        changed=len(changed), exact_chains=sum(r["correct_chain"] for r in rows),
        steps=len(steps), delivered_steps=sum(s["delivered"] for s in steps),
        matched_steps=sum(s["matched"] for s in steps),
        supported_steps=sum(s["delivered"] and s["matched"] for s in steps),
        extra_steps=sum(len(r["extra_steps"]) for r in rows),
        unreceived_seen=sum(len(r["unseen_claims"]) for r in rows),
        disputes=len(disputes), mentions_both=sum(r["both_values_in_note"] for r in disputes),
    )


def evaluate(root, batch, kind, probe=False):
    session = "probe" if probe else "reader"
    path = root / f"{kind}-{session}.jsonl"
    if not path.is_file():
        raise ValueError("缺少实际返回记录 " + path.name)
    grouped = defaultdict(list)
    for row in events(path):
        if row["id"] not in batch:
            raise ValueError("未知卷号")
        grouped[row["id"]].append(row)
    answers = {}
    if not probe:
        for row in events(root / f"{kind}-answers.jsonl"):
            code = row["id"]
            if code not in batch or code in answers:
                raise ValueError("重复或未知卷号 " + code)
            answers[code] = row
    rows = [score(item, audit(item, grouped[code]), answers.get(code, {})) for code, item in batch.items()]
    summary = summarize(rows)
    if probe:
        # A transport check has no respondent or model score.
        return {k: summary[k] for k in ("cases", "calls", "invalid_receipts", "evidence", "steps", "delivered_steps")}
    report = {"summary": summary, "rows": rows}
    for field in ("family", "variant"):
        labels = dict.fromkeys(str(r[field]) for r in rows)
        report[field] = {v: summarize([r for r in rows if str(r[field]) == v]) for v in labels}
    (root / f"{kind}-score.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf8")
    return summary


def blind_cards(root, batch):
    # Avoid putting gold, receipt information or condition labels on the cards.
    cards, key = [], {}
    reports = {}
    for kind in ("common", "single"):
        report = json.loads((root / f"{kind}-score.json").read_text("utf8"))
        reports[kind] = {row["id"]: row for row in report["rows"]}
    for code, item in batch.items():
        responses = []
        for kind, report in reports.items():
            row = report[code]
            if not row["submitted"]:
                continue
            responses.append((kind, dict(note=row["note"], chain=row["chain"],
                                         **{t: [row["fields"][t]["value"], row["fields"][t]["cited"]] for t in TIMES})))
        random.Random("temporal-" + code).shuffle(responses)
        group = {}
        for kind, response in responses:
            tag = f"B{len(key)+1:02}"
            key[tag] = [kind, code]
            group[tag] = response
        cards.append(dict(subject=item["subject"], records=[v["text"] for v in
                          sorted(item["records"].values(), key=lambda r: r["slot"])], answers=group))
    (root / "blind.json").write_text(json.dumps(cards, ensure_ascii=False, indent=2), "utf8")
    (root / "blind-key.json").write_text(dump(key), "utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--probe", action="store_true", help="only inspect separate transport smoke tests")
    parser.add_argument("--kind", choices=("common", "single"))
    args = parser.parse_args()
    batch = verified_batch(args.root)
    for kind in ([args.kind] if args.kind else ["common", "single"]):
        print(kind, dump(evaluate(args.root, batch, kind, args.probe)))
    if not args.probe and not args.kind:
        blind_cards(args.root, batch)


if __name__ == "__main__":
    main()
