"""Exploratory checks on synthetic in-memory data. No Studio instance required."""

import copy
import io
import json
import zipfile

from docx import Document

from paper_rag.consistency.scope import end, validate_anchor
from paper_rag.feedback import InputProblem
from paper_rag.review_eval.snapshot import check_snapshot, snapshot
from paper_rag.review_export import download

from .experiment import packet, parse
from .fixtures import HERE, corpus, write
from .score import evaluate, predict


def must_reject(fn, *args):
    try:
        fn(*args)
    except (InputProblem, ValueError):
        return
    raise AssertionError("Accepted malformed data")


def envelope():
    # Canary strings are ASCII so that XML/Markdown escaping will not hide a match.
    fields = {
        k: "PIITRACE" + k.upper() + "99"
        for k in "filename speaker location suggestion reason evidence".split()
    }
    body = "〔受访者04〕说每亩300斤。"
    doc = dict(
        confirmed=True,
        dirty=False,
        published_id="v2",
        version="v1",
        segments=[
            dict(
                corrected=body,
                corrected_speaker=fields["speaker"],
                location=fields["location"],
                start=None,
                annotations=[
                    dict(type="fact", **{k: fields[k] for k in ["suggestion", "reason", "evidence"]})
                ],
            )
        ],
    )
    before = copy.deepcopy(doc)
    out = {}
    for fmt in ["md", "docx"]:
        name, raw = download(fields["filename"] + ".txt", fmt, "corrected", doc, [])

        def contents(data):
            if fmt == "md":
                return data
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                return b" ".join(z.read(k) for k in z.namelist())

        def markers(name, data):
            return [k for k, v in fields.items() if v.encode() in name.encode() + contents(data)]

        baseline = markers(name, raw)
        if fmt == "docx":
            fresh = Document()
            fresh.add_paragraph(body)
            stream = io.BytesIO()
            fresh.save(stream)
            clean = stream.getvalue()
        else:
            clean = body.encode()
        fresh = markers("copy-04." + fmt, clean)
        assert len(baseline) == len(fields) and not fresh and body.encode() in contents(clean)
        out[fmt] = dict(ordinary=baseline, render_from_approved_body=fresh)
    assert before == doc
    return out


def anchors():
    good = bad = stale = 0
    for project, (docs, labels) in corpus().items():
        snap = {"units": {k: {"text": s} for k, s in docs.items()}}
        frozen = snapshot(
            project=project,
            doc="DEMO",
            version="v1",
            segments=[dict(id=k, original=v, candidate=v) for k, v in docs.items()],
            edition="original",
        )
        check_snapshot(frozen)
        for update in [{"project": "OTHER"}, {"version": "v2"}, {"doc": "NEW"}]:
            must_reject(check_snapshot, dict(frozen, **update))
            stale += 1
        for k, a, b, t in labels:
            if t == "K":
                continue
            link = end(snap, k, docs[k][a:b], a)
            validate_anchor(snap, link)
            good += 1
            for attr in [{"stop": b + 1}, {"start": a + 1}, {"exact": "错误文本"}]:
                must_reject(validate_anchor, snap, dict(link, **attr))
                bad += 1
    must_reject(end, {"units": {"u": {"text": "甲见甲"}}}, "u", "甲")
    return dict(
        located=good,
        bad_anchors_rejected=bad,
        mutated_snapshots_rejected=stale,
        ambiguous_no_offset_rejected=1,
    )


def protocol():
    k = "G"
    _, d, _, _ = packet(k, "A")
    blank = {row: [] for row in d}
    mismatches = [
        {},
        dict(blank, unknown=[]),
        dict(blank, **{"3.1": [["虚构段落", "P1"]]}),
        dict(blank, **{"3.1": [["大轮子", "P1"]]}),
        dict(blank, **{"3.1": [["大轮子", "P1", 1], ["大轮子", "P2", 1]]}),
        dict(blank, **{"3.1": [["大轮子", "P1", 3]]}),
    ]
    for item in mismatches:
        must_reject(parse, k, "A", json.dumps(item, ensure_ascii=False))
    must_reject(parse, k, "A", '{"1.1":[],' + json.dumps(blank)[1:])
    _, _, _, markers = packet(k, "C")
    m = next(iter(markers))
    bad = copy.deepcopy(blank)
    bad[markers[m][0]] = [[m[0], "P1"]]
    must_reject(parse, k, "C", json.dumps(bad, ensure_ascii=False))
    omitted = parse(k, "C", json.dumps(blank))
    assert len(omitted) == len(markers) and all(s[3] == "X" for s in omitted)
    return dict(bad_responses_rejected=len(mismatches) + 2, omitted_masks_retained=len(omitted))


def score_checks():
    for name, (docs, labels) in corpus().items():
        perfect = [(*s[:3], s[3] if s[3] != "P0" else "P999") for s in labels if s[3] != "K"]
        c, _ = evaluate(name, perfect)
        assert (
            c["intact"] == c["entities"] and c["same_linked"] == c["same"] and c["alias_linked"] == c["alias"]
        )
        assert c["all_miss"] == c["extra"] == c["all_wrong"] == c["unknown_merged"] == 0
        c, _ = evaluate(name, [])
        assert c["all_miss"] == c["all"] and c["same_ready"] == c["extra"] == 0
        c, _ = evaluate(name, [(k, 0, len(text), "X") for k, text in docs.items()])
        assert c["facts"] == c["damaged"] and c["safe"] == c["extra"] and c["same_linked"] == 0
        c, _ = evaluate(name, [(*s[:3], "P1") for s in perfect])
        assert c["hom_linked"] == c["hom"] and c["unknown_merged"] == c["unknown"] and c["intact"] == 0
        n = evaluate(name, predict(name, "N")[0])[0]
        for a in "CD":
            spans, stats, seen = predict(name, a)
            c, _ = evaluate(name, spans, seen)
            assert c["all_miss"] <= n["all_miss"]
            if stats["valid"]:
                assert c["all_exposed"] == (n["all_miss"] if a == "C" else 0)
    return "passed"


if __name__ == "__main__":
    output = dict(export_markers=envelope(), anchors=anchors(), parser=protocol(), scoring=score_checks())
    print(output)
    write(HERE / "checks.json", output)
