"""Audit local rotation receipts, without judging meaning or prescribing citations.

Count a record only if the entire premarked text appears in a single delivered
fragment, ignoring whitespace. Split or differently expressed support needs
review. Only score the transport represented by the selected log. Never fill a
reader's missing evidence from the probe, source catalog, or answer key.
Reader answers go in RUN/answers.jsonl as one object per id, with seen and
cited record-ID lists plus a free-form answer. Optional citations carry ref,
page, quote and [start, stop) Unicode positions within a physical page. Report
declarations, exact locations, short spans and unobservable input separately. A separate reviewer checks
meaning, citation use, omissions and reasonable alternative evidence. Preserve
the original report and record any adjudication separately.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from scripts.v27_rotation import (
    PROJECT,
    check_reply,
    compact,
    digest,
    directory_args,
    isolated,
    regular,
    require,
    search_args,
    validate,
    verified_parts,
    verify,
    write_once,
)


def rows(raw):
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def locate_passage(blocks, chunk, text, offset, needle):
    """Map only visible symbols to one physical page, with no hidden text added.

    Locate the full chunk for alignment only. A position counts if *every*
    possible alignment agrees on that page and span. Keep coordinates in the
    original page's Unicode string, even when the comparison ignores whitespace.
    Several blocks on one page are separated by one LF.
    """

    def report(status, spans=()):
        return dict(status=status, spans=list(spans))

    original = chunk.get("content")
    if (
        not isinstance(original, str)
        or type(offset) is not int
        or offset < 0
        or not isinstance(text, str)
        or not text
        or original[offset : offset + len(text)] != text
    ):
        return report("invalid_excerpt")
    word = compact(needle)
    shown = compact(text)
    if not word or word not in shown:
        return report("not_visible")
    lo = chunk.get("page_start")
    hi = chunk.get("page_end") or lo
    if type(lo) is not int or type(hi) is not int or not 1 <= lo <= hi:
        return report("missing_page")
    pages = {}
    prior = 0
    for block in blocks:
        p = block.get("page")
        if type(p) is not int or p < prior:
            return report("missing_page")
        prior = p
        if lo <= p <= hi:
            pages.setdefault(p, []).append(block["text"])
    if len(pages) != hi - lo + 1 or list(pages) != sorted(pages):
        return report("missing_page")
    chars, coords = [], []
    for p, values in pages.items():
        source = "\n".join(values)
        if not source.strip():
            return report("missing_page")
        for pos, c in enumerate(source):
            if not c.isspace():
                chars.append(c)
                coords.append((p, pos))
    source = "".join(chars)
    chunk_text = compact(original)
    start = source.find(chunk_text)
    if start < 0:
        return report("unaligned")
    if source.find(chunk_text, start + 1) >= 0:
        return report("ambiguous")
    base = start + len(compact(original[:offset]))
    at, spans = shown.find(word), []
    while at >= 0:
        page, left = coords[base + at]
        last, right = coords[base + at + len(word) - 1]
        if last == page:
            spans.append(dict(page=page, start=left, stop=right + 1))
        at = shown.find(word, at + 1)
    return report("located" if spans else "cross_page", spans)


def _visible(item, rel, text, entry, chunk, offset):
    """Separate simple text visibility, addressable matches and inconclusive hits."""
    shown = compact(text)
    credited, positions, pending = set(), {}, {}
    for ref, doc in item["docs"].items():
        if rel != f"{item['id']}/{doc['file']}":
            continue
        words = compact(doc["text"])
        if not words or words not in shown:
            continue
        if entry is None or chunk is None:
            if not rel.lower().endswith(".pdf"):
                credited.add(ref)
            continue
        pdf = rel.lower().endswith(".pdf")
        target = doc.get("page", 1)
        first = chunk.get("page_start") if pdf else 1
        last = (chunk.get("page_end") or first) if pdf else 1
        if not first or not first <= target <= last:
            continue
        # Historical test fixtures have only page bounds, never an implicit
        # offset in a multi-page excerpt.
        if "content" not in chunk:
            same = {
                b["page"]
                for b in entry["blocks"]
                if first <= b["page"] <= last and words in compact(b["text"])
            }
            if same == {target}:
                credited.add(ref)
            continue
        if offset is None and chunk["content"] == text:
            offset = 0
        found = locate_passage(
            entry["blocks"],
            dict(chunk, page_start=first, page_end=last),
            text,
            offset,
            doc["text"],
        )
        if found["status"] != "located":
            pending[ref] = found["status"]
            # Non-PDF index content can legitimately differ from the original
            # parsed block stream. Preserve transport counts, never a page proof.
            if not pdf and found["status"] in ("unaligned", "ambiguous"):
                credited.add(ref)
            continue
        spans = [s for s in found["spans"] if s["page"] == target]
        if spans:
            credited.add(ref)
            positions[ref] = spans
    return credited, positions, pending


def matches(item, rel, text, *, entry=None, chunk=None, offset=None):
    return _visible(item, rel, text, entry, chunk, offset)[0]


def check_citations(item, receipt, citations, inventory):
    """Independent of declared IDs. A short exact citation is a locator only.

    Do not silently equate a substring with all the qualifications of an
    approved reference. Preserve the original writing for separate review.
    """
    located, errors = set(), []
    require(isinstance(citations, list), "invalid citations")
    for i, citation in enumerate(citations):
        if not isinstance(citation, dict) or not citation.keys() <= {
            "ref",
            "quote",
            "page",
            "start",
            "stop",
            "relative_path",
            "kb",
            "project",
            "edition",
            "revision",
            "layout",
            "chunk_index",
            "location",
        }:
            errors.append([i, "invalid"])
            continue
        code = citation.get("ref")
        doc = item["docs"].get(code) if isinstance(code, str) else None
        if not doc:
            errors.append([i, "unknown_reference"])
            continue
        rel = f"{item['id']}/{doc['file']}"
        quoted = citation.get("quote")
        if (
            not isinstance(quoted, str)
            or not quoted.strip()
            or any(type(citation.get(x)) is not int for x in ("page", "start", "stop"))
            or citation["start"] < 0
            or citation["stop"] - citation["start"] != len(quoted)
        ):
            errors.append([i, "invalid_span"])
            continue
        if (
            citation["page"] != doc["page"]
            or citation.get("relative_path", rel) != rel
            or ("chunk_index" in citation and type(citation["chunk_index"]) is not int)
        ):
            errors.append([i, "wrong_source"])
            continue
        a, b = citation["start"], citation["stop"]
        if inventory is None:
            errors.append([i, "missing_inventory"])
            continue
        source = "\n".join(
            block["text"]
            for block in inventory["files"][rel]["blocks"]
            if block["page"] == citation["page"]
        )
        if source[a:b] != quoted:
            errors.append([i, "wrong_text"])
            continue
        candidates = [
            span
            for step in receipt["trail"]
            for row in step["returned"]
            if row["path"] == rel
            and citation.get("chunk_index", row["chunk"]) == row["chunk"]
            and all(
                citation.get(k, row[k]) == row[k]
                for k in ("kb", "project", "edition", "revision", "layout", "location")
            )
            for span in row["positions"].get(code, [])
            if span["page"] == citation["page"]
            and span["start"] <= a < b <= span["stop"]
        ]
        if not candidates:
            errors.append([i, "unseen_or_different_position"])
            continue
        if not any((x["start"], x["stop"]) == (a, b) for x in candidates):
            errors.append([i, "short_quote_review_scope"])
        located.add(code)
    return located, errors


def checked_call(plan, inventory, item, row, stamp, listings):
    code = item["id"]
    action, tool, args = row["action"], row["tool"], row["arguments"]
    require(row["stamp"] == stamp and row["id"] == code, "different run")
    require("body" in row and not row.get("error"), row.get("error") or "missing reply")
    body = json.loads(row["body"])
    if action in ("find", "search"):
        query = args["query"] if action == "find" else item["question"]
        require(
            tool == "search_primary"
            and args
            == search_args(
                code, query, custom=action == "find", product=plan.get("product", False)
            ),
            "unmatched query or options",
        )
    elif action == "read":
        if tool == "list_primary_sources":
            require(args == directory_args(plan, code), "wrong list scope")
        else:
            require(
                tool == "read_document_excerpt" and args["relative_path"] in listings,
                "missing directory receipt",
            )
    else:
        raise ValueError("unexpected command")
    parts = verified_parts(inventory, check_reply(plan, code, tool, args, body))
    if tool == "list_primary_sources":
        listings.clear()
        listings.update(doc["relative_path"] for doc in body["documents"])
    return parts, body


def audit(item, plan, inventory, calls, stamp):
    """Keep selected source, selected chunk and the actual excerpt distinct."""
    code = item["id"]
    pool = {
        stage: set()
        for stage in (
            "library",
            "parsed",
            "indexed",
            "source_found",
            "ranked",
            "initial",
            "custom",
            "reread",
        )
    }
    record_ranks, trail, errors = {}, [], []
    for ref, doc in item["docs"].items():
        rel = f"{code}/{doc['file']}"
        entry = inventory["files"][rel]
        pool["library"].add(
            ref
        )  # verify() checked actual copied bytes against the sealed plan.
        if any(
            b["page"] == doc["page"] and compact(doc["text"]) in compact(b["text"])
            for b in entry["blocks"]
        ):
            pool["parsed"].add(ref)
        if any(
            ref in matches(item, rel, chunk["content"], entry=entry, chunk=chunk)
            for chunk in entry["chunks"]
        ):
            pool["indexed"].add(ref)
    searched = False
    listings = set()
    for n, call in enumerate(calls, 1):
        first = call.get("action") == "search" and not searched
        searched |= first
        try:
            parts, body = checked_call(plan, inventory, item, call, stamp, listings)
            if body.get("partial") or body.get("missing"):
                errors.append([n, "partial"])
            received, order = set(), []
            # Supplemental excerpts share the representative's rank.
            hit_ranks = {
                id(fragment): rank
                for rank, hit in enumerate(body.get("hits", []), 1)
                for fragment in [hit, *hit.get("additional_hits", [])]
            }
            for sequence, (pin, part) in enumerate(parts, 1):
                rank = hit_ranks.get(id(part), sequence)
                rel = pin["relative_path"]
                index = part["chunk_index"]
                entry = inventory["files"][rel]
                chunk = entry["chunks"][index]
                visible, positions, pending = _visible(
                    item, rel, part["text"], entry, chunk, part.get("offset", 0)
                )
                received.update(visible)
                order.append(
                    dict(
                        path=rel,
                        chunk=index,
                        location=part["location"],
                        visible=sorted(visible),
                        project=PROJECT,
                        kb=pin["kb"],
                        edition=pin["edition"],
                        revision=pin["revision"],
                        layout=pin["layout"],
                        positions=positions,
                        recheck=pending,
                    )
                )
                if first:
                    pool["source_found"].update(
                        ref
                        for ref, d in item["docs"].items()
                        if rel == f"{code}/{d['file']}"
                    )
                    chunk = inventory["files"][rel]["chunks"][index]
                    for ref in matches(
                        item, rel, chunk["content"], entry=entry, chunk=chunk
                    ):
                        pool["ranked"].add(ref)
                        record_ranks.setdefault(ref, rank)
            stage = (
                "initial"
                if first
                else ("reread" if call["action"] == "read" else "custom")
            )
            pool[stage].update(received)
            trail.append(
                dict(
                    action=call["action"],
                    tool=call["tool"],
                    elapsed_ms=call["elapsed_ms"],
                    candidates=body.get("candidates"),
                    returned=order,
                )
            )
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            errors.append([n, str(exc)])
    pool["delivered"] = pool["initial"] | pool["custom"] | pool["reread"]
    return dict(
        id=code,
        pool={key: sorted(values) for key, values in pool.items()},
        first_search=searched,
        ranks=record_ranks,
        trail=trail,
        errors=errors,
    )


def summarize(item, receipt, answer=None, *, inventory=None):
    def support(values):
        return sum(bool(set(group).intersection(values)) for group in item["required"])

    pool = {key: set(refs) for key, refs in receipt["pool"].items()}
    available = pool["delivered"]
    flags = []
    citation_review = []
    if answer is not None:
        require(answer["id"] == item["id"], "wrong answer")
        if not isinstance(answer.get("answer"), str) or not answer["answer"].strip():
            flags.append("missing_answer")
        for field in ("seen", "cited"):
            refs = answer.get(field)
            if not isinstance(refs, list) or not all(
                isinstance(ref, str) for ref in refs
            ):
                flags.append("check_format_" + field)
                continue
            pool[field] = set(refs) & available
            if set(refs) - available:
                flags.append("check_undelivered_" + field)
        if pool.get("cited", set()) - pool.get("seen", set()):
            flags.append("check_cited_without_seen")
        if "citations" in answer:
            if not isinstance(answer["citations"], list):
                flags.append("check_format_citations")
            else:
                located, citation_review = check_citations(
                    item, receipt, answer["citations"], inventory
                )
                pool["located_citations"] = located & available
                if located != pool.get("cited", set()) or citation_review:
                    flags.append("check_citation_locations")
    counts = {key: support(refs) for key, refs in pool.items()}
    result = dict(
        receipt, pool={stage: sorted(marked) for stage, marked in pool.items()}
    )
    return dict(
        **result,
        required=len(item["required"]),
        groups=counts,
        flags=flags,
        exceptions={
            ref: [key for key, refs in pool.items() if ref in refs]
            for ref in item["counter"]
        },
        answer=answer,
        citation_review=citation_review,
        meaning="unassessed",
    )


def scoring_gate():
    """Test coverage, never language, before counting any study response.

    Inputs have no relationship to a particular corpus. A missing, reordered,
    equivalent or malformed reference must not contaminate another field.
    """
    blocks = [dict(page=1, text="red line"), dict(page=2, text="blue line")]
    chunk = dict(page_start=1, page_end=2, content="red line\nblue line")
    ordered = locate_passage(blocks, chunk, "line", 14, "line")
    require(
        ordered == dict(status="located", spans=[dict(page=2, start=5, stop=9)]),
        "physical location controls failed",
    )
    require(
        not locate_passage(blocks, dict(chunk, content="line"), "line", 0, "line")[
            "spans"
        ]
        and not locate_passage(blocks, chunk, "line", 14, "red")["spans"]
        and not locate_passage(blocks, chunk, "line", 11, "line")["spans"],
        "ambiguous or invisible location controls failed",
    )
    visible = ["red", "green", "blue"]
    receipt = dict(pool={"delivered": visible})
    for groups in ([["red", "green"], ["blue"]], [["blue"], ["green", "red"]]):
        task = dict(id="check", required=groups, counter=["blue"])
        for refs, want in (
            (visible, 2),
            (["green", "blue"], 2),
            (["blue", "red"], 2),
            (["red", "red"], 1),
            (["green", "red"], 1),
            (["absent"], 0),
            ([], 0),
        ):
            result = summarize(
                task,
                receipt,
                dict(id="check", answer="check", seen=visible, cited=refs),
            )
            require(
                result["groups"]["cited"] == want
                and result["groups"]["seen"] == 2
                and result["meaning"] == "unassessed",
                "scoring controls failed",
            )
            require(
                ("cited" in result["exceptions"]["blue"]) == ("blue" in refs),
                "exception control failed",
            )
        bad = summarize(
            task, receipt, dict(id="check", answer="", seen=visible, cited="blue")
        )
        require(
            "missing_answer" in bad["flags"]
            and "check_format_cited" in bad["flags"]
            and "cited" not in bad["groups"]
            and bad["groups"]["seen"] == 2,
            "invalid score format",
        )
        absent = summarize(
            task,
            dict(pool={"delivered": []}),
            dict(id="check", answer="check", seen=visible, cited=visible),
        )
        require(
            absent["groups"]["cited"] == 0 and not absent["pool"]["seen"],
            "undelivered evidence",
        )


def score(data, root, role):
    scoring_gate()
    isolated(root)
    cases = validate(data)
    seal = json.loads(regular(root, "seal.json"))
    plan = verify(root, seal["plan"])
    inventory_raw = regular(root, "inventory.json")
    require(
        digest(inventory_raw) == seal["inventory"] == plan["inventory"],
        "wrong inventory",
    )
    inventory = json.loads(inventory_raw)
    require(
        inventory["dataset"] == digest(regular(data, "manifest.json")),
        "different dataset",
    )
    raw = regular(root, role + ".jsonl")
    calls = rows(raw)
    require(all(c["id"] in cases for c in calls), "wrong volume in log")
    answers = {}
    raw_answers = b""
    if role == "reader":
        raw_answers = regular(root, "answers.jsonl")
        for answer in rows(raw_answers):
            code = answer["id"]
            require(
                code in cases and code not in answers, "unknown or duplicate answer"
            )
            answers[code] = answer
    details = {}
    for code, item in cases.items():
        events = [c for c in calls if c["id"] == code]
        receipt = audit(item, plan, inventory, events, seal["plan"])
        details[code] = summarize(item, receipt, answers.get(code), inventory=inventory)
    require(
        not any(d["errors"] for d in details.values()),
        "receipt validation failed; preserve the original log and review before scoring",
    )
    totals = dict(
        groups=sum(record["required"] for record in details.values()),
        calls=len(calls),
        submitted=len(answers),
        errors=sum(len(d["errors"]) for d in details.values()),
        requests_ms=sum(c["elapsed_ms"] for c in calls),
    )
    for stage in sorted({key for d in details.values() for key in d["groups"]}):
        measured = [
            d
            for d in details.values()
            if stage in d["groups"]
            and (
                stage not in ("initial", "ranked", "source_found") or d["first_search"]
            )
        ]
        totals[stage] = dict(
            measured=len(measured),
            groups=sum(d["required"] for d in measured),
            supported=sum(d["groups"][stage] for d in measured),
            complete=sum(d["groups"][stage] == d["required"] for d in measured),
        )
    result = dict(
        role=role,
        seal=seal,
        dataset=inventory["dataset"],
        review=inventory["review"],
        log=digest(raw),
        answers=digest(raw_answers),
        totals=totals,
        details=details,
    )
    if plan.get("product"):
        result["engine"] = trace(root, role, calls, plan)
    if plan.get("fixed"):
        result["fixed"] = True
    return result


def trace(root, role, calls, plan):
    searches = [call for call in calls if call["tool"] == "search_primary"]
    if not searches:
        return dict(queries=0)
    raw = regular(root, role + "-engine.jsonl")
    observations = rows(raw)
    require(len(searches) == len(observations), "unpaired engine observations")
    vector = scored = returned = cached = 0
    short = []
    for call, run in zip(searches, observations, strict=True):
        code = call["id"]
        require(run["sub_kb"] == code, "unmatched engine scope")
        pool = set()
        for entry in run["results"]:
            path = entry["path"]
            require(
                path.startswith(code + "/") and path in plan["files"],
                "wrong engine source",
            )
            pool.add((path, entry["chunk"]))
            returned += 1
            vector += int(entry["vector"] is not None)
            scored += int(entry["rerank"] is not None)
        cached += run["timings"].get("cached_scores", 0)
        for hit in json.loads(call.get("body", "{}")).get("hits", []):
            for part in [hit, *hit.get("additional_hits", [])]:
                require(
                    (hit["relative_path"], part["chunk_index"]) in pool, "unmatched hit"
                )
                if part.get("truncated"):
                    short.append(
                        dict(
                            id=code,
                            before=part["omitted_before"],
                            after=part["omitted_after"],
                            chars=len(part["text"]),
                        )
                    )
    return dict(
        log=digest(raw),
        queries=len(searches),
        returned=returned,
        vector=vector,
        reranked=scored,
        cached=cached,
        truncated=short,
        defaults=observations[0]["defaults"],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument("role", choices=("probe", "reader"))
    args = parser.parse_args()
    os.umask(0o077)
    result = score(args.data.resolve(), args.root.resolve(), args.role)
    write_once(args.root / (args.role + "-score.json"), result)
    print(json.dumps(result["totals"], indent=2))


if __name__ == "__main__":
    main()
