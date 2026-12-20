"""Generate from explicitly reviewed fields only. A copy has its own code-point coordinates."""

from __future__ import annotations

import io
import os
import re
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from zipfile import ZipFile

from docx import Document

from paper_rag.evidence_store import check, fingerprint
from paper_rag.platform_utils import check_unlinked

from .identity import KINDS, Graph, anchor, cues, uid
from .vault import separate

INCOMPLETE = "请先处理候选并逐段核对，包括发言人和未命中的段落。"
COLLISION = re.compile(
    r"〔(?:人物\d+|出现[0-9a-f]+|(?:受访者|研究者|访谈员|参与者|代号|第三方|当事人)[A-Z]?\d+|遮盖)〕"
)


def project_field(text, items, graph, field, tokens=None):
    chunks = []
    pieces = []
    offset = last = 0

    def put(value, start, stop, m=None):
        nonlocal offset
        if not value:
            return
        chunks.append(value)
        pieces.append(
            {
                "field": field,
                "start": start,
                "stop": stop,
                "begin": offset,
                "end": offset + len(value),
                "mark": m["id"] if m else "",
                "changed": bool(m and m["choice"] != "keep"),
            }
        )
        offset += len(value)

    for m in sorted(items, key=lambda it: it["start"]):
        a, b = m["start"], m["stop"]
        check(a >= last)
        put(text[last:a], last, a)
        if m["choice"] == "keep":
            replacement = text[a:b]
        elif m["choice"] == "general":
            replacement = "〔" + m["general"] + "〕"
        elif m["kind"] == "person":
            replacement = graph.metadata(m)["code"] if tokens is None else tokens[m["id"]]
        else:
            replacement = "〔" + KINDS[m["kind"]] + "〕"
        put(replacement, a, b, m)
        last = b
    put(text[last:], last, len(text))
    return "".join(chunks), pieces


def views(state):
    graph = Graph(state)
    counts = Counter(
        m["exact"]
        for d, m in graph.items.values()
        if m["kind"] == "person" and not state["docs"][d].get("stale")
    )
    out = {}
    for did, doc in state["docs"].items():
        marks = defaultdict(list)
        annotated = []
        for m in doc["marks"]:
            anchor(doc, m)
            marks[m["unit"], m["field"]].append(m)
            person = m["kind"] == "person"
            annotated.append(
                dict(
                    m,
                    **(graph.metadata(m) if person else {}),
                    hints=cues(doc, m, counts[m["exact"]]) if person else [],
                )
            )
        blocked = bool(doc.get("stale")) or graph.blocked(state, doc)
        rows = []
        for i, u in enumerate(doc["units"]):
            row = dict(u)
            current = marks[i, "speaker"] + marks[i, "text"]
            for f, key in (("speaker", "label"), ("text", "copy")):
                row[key], row[key + "_map"] = project_field(u[f], marks[i, f], graph, f)
            row["pending"] = sum(m["choice"] == "pending" for m in current)
            row["collision"] = any(
                COLLISION.search(u[m["field"]][m["start"] : m["stop"]])
                for key in ("copy_map", "label_map")
                for m in row[key]
                if not m["changed"]
            )
            row["stamp"] = fingerprint(
                [
                    doc["rev"],
                    i,
                    current,
                    [graph.edges[graph.owner[m["id"]]] for m in current],
                    row["label"],
                    row["copy"],
                ]
            )
            saved = doc["checked"].get(str(i), {})
            row["approved"] = saved.get("stamp") == row["stamp"] and not blocked
            row["omit"] = row["approved"] and saved["omit"]
            rows.append(row)
        complete = (
            doc.get("scan_done", False)
            and all(r["approved"] for r in rows)
            and any(not r["omit"] for r in rows)
        )
        out[did] = dict(
            doc,
            marks=annotated,
            units=rows,
            blocked=blocked,
            complete=complete,
            stamp=fingerprint([did, doc["rev"], doc["checked"], [u["stamp"] for u in rows]]),
        )
    return out


def assemble(doc):
    check(doc["complete"] and not doc["blocked"], INCOMPLETE)
    text = []
    offset = 0
    ranges = []
    for i, r in enumerate(doc["units"]):
        if r["omit"]:
            continue
        if text:
            text.append("\n\n")
            offset += 2
        for key in ("label", "copy"):
            if not r[key]:
                continue
            text.append(r[key])
            for p in r[key + "_map"]:
                ranges.append(dict(p, unit=i, begin=p["begin"] + offset, end=p["end"] + offset))
            offset += len(r[key])
            if key == "label":
                text.append("　")
                offset += 1
    value = "".join(text)
    check(
        value.strip() and not re.search(r"[\x00-\x08\x0b-\x1f\ufffe\uffff]", value),
        "正文为空或含不支持的控制字符。请检查副本。",
    )
    return value, ranges


def locate(doc, body):
    check(body.get("stamp") == doc["stamp"])
    text, ranges = assemble(doc)
    a, b = body.get("start"), body.get("stop")
    check(
        type(a) is int and type(b) is int and 0 <= a < b <= len(text) and text[a:b] == body.get("exact"),
        "副本选区已变化，请重新定位。",
    )
    hits = []
    for p in ranges:
        lo, hi = max(p["begin"], a), min(p["end"], b)
        if hi <= lo:
            continue
        start, stop = p["start"], p["stop"]
        if not p["changed"]:
            start += lo - p["begin"]
            stop -= p["end"] - hi
        row = doc["units"][p["unit"]]
        hits.append(
            {
                "unit": p["unit"],
                "field": p["field"],
                "start": start,
                "stop": stop,
                "changed": p["changed"],
                "segment": row["segment_id"],
                "exact": row[p["field"]][start:stop],
                "location": row["location"],
            }
        )
    check(hits, "请选中副本中的文字。")
    return {"ranges": hits}


def serialize(text, fmt):
    if fmt == "txt":
        return text.encode()
    check(fmt == "docx")
    doc = Document()
    doc.core_properties.author = ""
    doc.core_properties.last_modified_by = ""
    doc.core_properties.comments = ""
    for line in text.split("\n"):
        doc.add_paragraph(line)
    stream = io.BytesIO()
    doc.save(stream)
    with ZipFile(stream) as z:
        check(
            not any(
                n.startswith(
                    ("word/media/", "word/embeddings/", "word/comments", "word/header", "word/footer")
                )
                or (n.endswith(".rels") and b'TargetMode="External"' in z.read(n))
                for n in z.namelist()
            )
        )
    stream.seek(0)
    check("\n".join(p.text for p in Document(stream).paragraphs) == text, "副本校验未通过，请检查原文字符。")
    return stream.getvalue()


def save_copy(folder, cfg, text, fmt, verify):
    data = serialize(text, fmt)
    root = separate(folder, cfg)
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    filename = f"Interview-{uid()[:14]}.{fmt}"
    fd, tmp = tempfile.mkstemp(dir=root, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        verify()
        separate(root, cfg)
        check_unlinked(Path(tmp))
        check(Path(tmp).read_bytes() == data)
        # Link atomically, without replacing an existing path. Both names are in the same directory.
        os.link(tmp, root / filename)
        return filename
    finally:
        Path(tmp).unlink(missing_ok=True)
