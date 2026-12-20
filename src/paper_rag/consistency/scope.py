"""Freeze only selected sources. All coordinates refer to the unmodified edition in Studio."""

from __future__ import annotations

import datetime
import re
from pathlib import PurePosixPath

from paper_rag.evidence_resolver import (
    AMBIGUOUS,
    CHANGED,
    LABELS,
    UNVERIFIED,
    Source,
    relative,
)
from paper_rag.evidence_store import check, fingerprint, string
from paper_rag.feedback import InputProblem
from paper_rag.indexer import compute_file_sha256
from paper_rag.review_policy import PolicyLibrary
from paper_rag.review_rules import effective_terms
from paper_rag.studio_db import is_policy_path

STALE = "原件、版本或所用词条已变化。请重新选稿核对。"
CROSS = "请选两份不同来源，不能在同一份访谈内比较，也不能只比较档案。"
LABELS_PAIR = {
    "V": "人名地名异写",
    "A": "机构称谓",
    "T": "事件时间",
    "C": "叙述分歧",
    "R": "规定与执行",
    "U": "依据不足",
}
CHOICES = {
    "same": "同一对象的不同写法",
    "distinct": "不同对象",
    "compatible": "可以同时成立",
    "conflict": "保留分歧",
    "listen": "待回听",
    "verify": "待查档",
    "ask": "待补访",
    "defer": "暂不处理",
    "undo": "撤销上次判断",
}


def terms_for(terms, path, units, keys):
    if not terms:
        return []
    text = "\n".join(units[k]["text"] for k in keys)
    return [
        dict(alias=t["alias"], canonical=t["canonical"], kind=t["kind"])
        for t in effective_terms(terms, path)
        if t["kind"] != "speaker" and any(x and x in text for x in (t["alias"], t["canonical"]))
    ]


def catalog(core, project):
    files = core.handle("list", {"project": project})["files"]
    for f in files:
        rel = f["rel_path"]
        row = core._record(project, rel)
        version = row["published_id"] if f["confirmed"] else ""
        f.update(edition="confirmed" if version else "original", version=version, dirty=False)
        if f["stale"]:
            continue
        try:
            _, path = core._resolve(project, core._project(project), rel)
            if row and core._old_clock_parse(row, path):
                f["clock_repair"] = True
                f["stale"] = True
                continue
            f["digest"] = compute_file_sha256(path)
            if version:
                f["dirty"] = core._document(row, False)["dirty"]
        except (OSError, ValueError):
            f["stale"] = True
    # Filenames offer a prompt to the researcher, never a basis for merging testimony.
    names = {}
    hashes = {}
    for f in files:
        if not f.get("digest"):
            continue
        name = PurePosixPath(f["rel_path"]).stem
        base = re.sub(
            r"(?:[\s_（(.-]*(?:轻度脱敏|重度脱敏|脱敏|副本|备份|转录|原稿|录音|整理稿|重排|清洗|确认稿|第?[一二三四五六七八九0-9]+卷)[版稿）)]*)+$",
            "",
            name,
        )
        match = hashes.get(f["digest"]) or (names.get(base) if base else None)
        if match:
            f["similar"] = match["rel_path"]
            match.setdefault("similar", f["rel_path"])
        hashes[f["digest"]] = f
        names[base] = f
    lib = PolicyLibrary(core.engine, project)
    policies = [
        dict(rel_path=rel, edition="policy", version="", digest=v["file_hash"])
        for rel, v in sorted(lib.documents.items())
    ]
    return dict(files=files, policies=policies)


def open_source(core, project, item, library=None):
    path = relative(item.get("rel_path"))
    edition = item.get("edition")
    version = item.get("version", "")
    check(isinstance(version, str))
    if edition == "policy":
        check(is_policy_path(path) and not version, CHANGED)
        lib = library or PolicyLibrary(core.engine, project)
        check(
            path in lib.documents and lib._checked_stamp(path), "政策原件未同步或已经更改，请同步后重新选择。"
        )
        src = Source(core.engine, core, project, "primary", path)
        check(src.nature == "政策依据" and src.edition in ("text", "pdf", "scan"), CHANGED)
    else:
        check(edition in ("original", "confirmed") and not is_policy_path(path), CHANGED)
        _, target = core._resolve(project, core._project(project), path)
        row = core._record(project, path)
        check(not row or not core._old_clock_parse(row, target), STALE)
        if edition == "original":
            check(not version and not (row and row["published_id"]), "已有确认稿，请重新选择当前确认版本。")
        else:
            check(version and row and row["published_id"] == version, STALE)
        src = Source(core.engine, core, project, "primary", path, edition, version)
    check(item.get("digest") == src.digest, STALE)
    return src


def unit_text(src, i):
    block = src.unit(i)
    return {
        "unit": i,
        "text": block["text"],
        "location": block["location"],
        "segment": block.get("segment_id", ""),
        "speaker": block.get("speaker", ""),
    }


def options(core, project, body):
    src = open_source(core, project, body)
    offset = body.get("offset", 0)
    check(type(offset) is int and 0 <= offset < src.total, CHANGED)
    rows = [unit_text(src, i) for i in range(offset, min(src.total, offset + 40))]
    src.assert_current()
    return {"units": rows, "total": src.total, "rev": src.rev, "edition": LABELS[src.edition]}


def _date(value):
    if not value:
        return ""
    try:
        return datetime.date.fromisoformat(string(value, 10, required=True)).isoformat()
    except ValueError as exc:
        raise InputProblem("请核对访谈日期。没有明确日期时请留空。") from exc


def freeze(core, project, body):
    chosen = body.get("sources")
    check(isinstance(chosen, list) and len(chosen) >= 2, CROSS)
    listed = {f["relative_path"] for f in core.engine.list_live_files(kb="primary", project=project)}
    terms = core._terms(project) if body.get("terms") is True else []
    lib = None
    sources = {}
    units = {}
    originals = {}
    paths = set()
    group_aliases = {}
    for item in chosen:
        check(isinstance(item, dict))
        is_policy = item.get("edition") == "policy"
        if is_policy and lib is None:
            lib = PolicyLibrary(core.engine, project)
        src = open_source(core, project, item, lib)
        check(src.base not in paths and (is_policy or src.rel in listed), "请勿重复选择同一原件或其识别稿。")
        paths.add(src.base)
        sid = f"S{len(sources) + 1}"
        label = string(item.get("group", ""), 80)
        group = "group:" + label if label else sid
        if not is_policy:
            group = group_aliases.setdefault(group, group)
            identity = fingerprint(re.sub(r"\s+", "", "".join(s["original"] for s in src.units)))
            if identity in originals:
                # A duplicate may also join a named recording group. Merge transitively so
                # neither an alternate transcript nor another volume can be compared to it.
                existing = originals[identity]
                for previous in sources.values():
                    if previous["group"] == group:
                        previous["group"] = existing
                for k, v in originals.items():
                    if v == group:
                        originals[k] = existing
                for k, v in group_aliases.items():
                    if v == group:
                        group_aliases[k] = existing
                group = existing
            originals[identity] = group
        allowed = item.get("units")
        if is_policy or allowed is not None:
            check(
                isinstance(allowed, list)
                and allowed
                and all(type(i) is int and 0 <= i < src.total for i in allowed)
                and len(set(allowed)) == len(allowed),
                "请选择允许使用的段落或档案页。",
            )
            check(item.get("rev") == src.rev, STALE)
            indices = sorted(allowed)
        else:
            indices = range(src.total)
        picked = []
        for i in indices:
            row = unit_text(src, i)
            if not row["text"].strip():
                continue
            uid = f"{sid}.{i}"
            units[uid] = dict(row, source=sid)
            picked.append(uid)
        check(picked, "所选范围没有可读文字。影印件请先识别文字并核实原页。")
        sources[sid] = dict(
            rel_path=src.rel,
            edition=item["edition"],
            version=src.review_version,
            digest=src.digest,
            rev=src.rev,
            title=src.title,
            label=LABELS[src.edition],
            group=group if not is_policy else "",
            date=_date(item.get("date")) if not is_policy else "",
            units=picked,
            total=src.total,
            terms=terms_for(terms, src.rel, units, picked) if not is_policy else [],
        )
        src.assert_current()
    groups = {s["group"] for s in sources.values() if s["group"]}
    check(len(groups) >= 2, "至少需要两个不同的访谈来源。相同文字稿或同一来源组不能互相比对。")
    return dict(sources=sources, units=units, terms=body.get("terms") is True)


class Snapshot(dict):
    """Transient revocations do not change the hash of frozen source bytes."""

    retired = frozenset()


def refresh(core, project, snapshot, keys=None):
    """Never reuse live objects across actions. Reopening checks the full file, not mtime alone."""
    current = {}
    stale = {}
    terms = core._terms(project) if snapshot["terms"] else []
    for sid, entry in snapshot["sources"].items():
        if keys is not None and sid not in keys:
            continue
        try:
            check(sid not in getattr(snapshot, "retired", ()), STALE)
            src = open_source(core, project, entry)
            check(src.rev == entry["rev"], STALE)
            if entry["edition"] != "policy":
                check(terms_for(terms, src.rel, snapshot["units"], entry["units"]) == entry["terms"], STALE)
            for uid in entry["units"]:
                unit = snapshot["units"][uid]
                check(dict(unit_text(src, unit["unit"]), source=sid) == unit, STALE)
            current[sid] = src
        except (OSError, ValueError, KeyError, IndexError, RuntimeError):
            stale[sid] = STALE
    return current, stale


def comparable(snap, left, right):
    x = snap["units"][left]["source"]
    y = snap["units"][right]["source"]
    a, b = snap["sources"][x], snap["sources"][y]
    return x != y and a["group"] != b["group"]


def end(snap, uid, quote, start=None):
    unit = snap["units"][uid]
    value = unit["text"]
    check(isinstance(quote, str) and 0 < len(quote) <= 16000 and quote.strip(), AMBIGUOUS)
    if start is None:
        start = value.find(quote)
        check(start >= 0 and value.find(quote, start + 1) < 0, AMBIGUOUS)
    check(type(start) is int and start >= 0 and value.startswith(quote, start), AMBIGUOUS)
    return dict(id=uid, start=start, stop=start + len(quote), exact=quote)


def pair_key(snap, ends):
    check(
        isinstance(ends, list)
        and len(ends) == 2
        and all(
            isinstance(e, dict) and isinstance(e.get("id"), str) and e.get("id") in snap["units"]
            for e in ends
        ),
        CROSS,
    )
    a, b = ends
    check(comparable(snap, a["id"], b["id"]), CROSS)
    for raw in ends:
        validate_anchor(snap, raw)
    return fingerprint(sorted(ends, key=lambda e: e["id"]))


def validate_anchor(snap, e):
    check(isinstance(e, dict) and isinstance(e.get("id"), str) and e["id"] in snap["units"], AMBIGUOUS)
    check(type(e.get("start")) is int and type(e.get("stop")) is int, AMBIGUOUS)
    check(end(snap, e["id"], e.get("exact"), e["start"]) == e, AMBIGUOUS)


def verify_anchor(snap, e, live):
    validate_anchor(snap, e)
    u = snap["units"][e["id"]]
    src = live.get(u["source"])
    check(src, STALE)
    selected = src.selection(u["unit"], e["start"], e["stop"])
    check(selected["exact"] == e["exact"], AMBIGUOUS)
    if src.edition == "scan":
        token, _ = src.proof(selected)
        check(token, UNVERIFIED)
        selected["selector"]["proof"] = token["token"]
    match = src.resolve(selected, context=True)
    check(match["valid"], UNVERIFIED)
    return src, selected, match


def verify_ends(snap, ends, live):
    pair_key(snap, ends)
    return [verify_anchor(snap, e, live) for e in ends]
