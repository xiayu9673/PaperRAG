"""Local draft staging. Only server-side, scoped previews can be committed."""

from __future__ import annotations

import base64
import binascii
import re
import secrets
import time

from paper_rag.evidence_store import check, fingerprint, string
from paper_rag.feedback import InputProblem
from paper_rag.store import normalize_nfc

from . import drafts, ledger
from .collaboration import ROLES
from .verification import verify

EXPIRED = "预览已过期或项目发生变化，请重新选择底稿预检。"
MAX_SELECTION = 1000


def _files(items):
    check(isinstance(items, list) and 1 <= len(items) <= 40, "请选择 1 至 40 份文件。")
    result, size = [], 0
    for item in items:
        check(isinstance(item, dict) and set(item) == {"name", "data"}, "底稿格式无法识别。")
        try:
            raw = base64.b64decode(item["data"], validate=True)
        except (binascii.Error, ValueError, TypeError):
            raise InputProblem("文件未完整读取，请重新选择。") from None
        size += len(raw)
        check(len(raw) <= 16 * 1024**2 and size <= 24 * 1024**2, "单份上限 16 MB，合计上限 24 MB。")
        result.append(dict(name=string(item["name"], 255, required=True), data=raw))
    return result


def _located(cat, info, loc):
    """A current index number is only a lead. Never turn it into a quotation."""
    if loc.get("page"):
        return (info["relative_path"].lower().endswith(".pdf")
                and 1 <= loc["page"] <= info["page_count"])
    span = loc.get("range", "")
    if not ("片段" in span or "片段" in loc.get("basis", "")):
        return False
    match = re.fullmatch(r"(?:校对|原稿|原始|校对稿|确认稿)?(?:片段)?\s*(\d{1,9})(?:\s*[-—–至~]\s*(\d{1,9}))?", span)
    if not match:
        return False
    first, last = int(match[1]), int(match[2] or match[1])
    if not (0 <= first <= last < info["chunk_count"]):
        return False
    store = cat.s.index.store if info["edition"] == "confirmed" else cat.raw
    with store._lock:
        hits = store._conn.execute(
            "SELECT chunk_index,location FROM chunks WHERE doc_id=? AND chunk_index IN (?,?) ORDER BY chunk_index",
            (info["doc_id"], first, last),
        ).fetchall()
    return bool(hits and hits[0][0] == first and hits[-1][0] == last
                and (not loc.get("start_marker") or loc["start_marker"] == hits[0][1])
                and (not loc.get("end_marker") or loc["end_marker"] == hits[-1][1]))


def _check_locator(book, loc):
    item = dict(loc, status="unresolved", note="未关联库内来源，请核对来源编号。")
    rel, kb = loc.get("relative_path"), loc.get("kb")
    if not rel or kb not in ("theory", "primary") or loc.get("external"):
        return item, None
    try:
        cat = book.scope.catalog(kb)
        info = cat.inspect(rel, loc.get("edition", "auto"))
        item.update(status="source", current_revision=info["revision"], current_edition=info["edition"],
                    note="已找到来源，请逐段核对原句。")
        if _located(cat, info, loc):
            item.update(status="range", note="已定位当前范围，仍需核对原句。")
        old = loc.get("revision", "")
        if old and not cat.matches_revision(info, old):
            item["note"] = "旧版本凭据不完整或不匹配，保留定位线索，请重新核对。"
        elif loc.get("version_label"):
            item["note"] = "稿本不明，保留线索。"
        elif (loc.get("range") or loc.get("line_range") or loc.get("start_marker")
              or loc.get("end_marker") or loc.get("time") or
              (loc.get("printed_page") and not loc.get("page"))):
            item["note"] = "历史区间仅供定位。请逐段选取原句后关联。"
        elif loc.get("quote"):
            # Never accept the status or claimed location from a supplied file.
            request = {k: v for k, v in loc.items() if k in {
                "quote", "kb", "relative_path", "edition", "revision", "segment_id",
                "speaker_hint", "page", "proof", "location", "source_version", "review_version"
            }}
            match = verify(cat, [request])["results"][0]
            if match["verified"]:
                ref = {k: match[k] for k in ("kb", "relative_path", "edition", "revision",
                                              "proof", "location", "segment_id", "page") if match.get(k)}
                ref.update(quote=loc["quote"], role=loc.get("role") if loc.get("role") in ROLES else "待核")
                if loc.get("speaker_hint"):
                    ref["speaker_hint"] = loc["speaker_hint"]
                item.update(status="verified", location=match["location"],
                            note="已核对当前原句和位置，论证仍待审阅。")
                return item, ref
            item["note"] = match.get("note") or "未能唯一核对原句，请查看原文。"
        cat.validate()
        if item["status"] == "range":
            item["layout"] = cat.layout(info)
        return item, None
    except (OSError, InputProblem, IndexError, KeyError, ValueError):
        return dict(loc, status="unresolved", note="来源、稿本或索引尚不可用。"), None


def inspect_row(book, row):
    for x in (row, *row["locators"]):
        check(not x.get("project") or normalize_nfc(x["project"]) == book.scope.project,
              "底稿项目与当前研究本不同，已跳过。")
    verified, checked = [], []
    for locator in row["locators"]:
        item, ref = _check_locator(book, locator)
        checked.append(item)
        if ref and ref not in verified:
            verified.append(ref)
    status = min((x["status"] for x in checked),
                 key=("unresolved", "source", "range", "verified").index, default="unresolved")
    return dict(row, locators=checked, status=status), verified


def _fields(row, refs, batch, key):
    origin = dict(batch=batch, row=key, file=row["file"], line=row["line"])
    leads = [x for x in row["locators"] if x["status"] != "verified"]
    kept = {k: row.get(k, "") for k in ("title", "statement", "work", "paragraph", "note_id", "excerpt")}
    if not kept["paragraph"]:
        kept["paragraph"] = row.get("word_paragraph") or row.get("chapter", "")
    for field in ("chapter", "note_text", "note_kind", "topic", "word_paragraph", "table"):
        if row.get(field):
            origin[field] = row[field]
    origin["locations"] = [x for x in row["locators"] if x["status"] == "verified"]
    return ledger.payload(dict(**kept, references=refs, origin=origin, leads=leads), imported=True)


def _row_key(row):
    # Source file offsets survive for attribution but are not the identity of an observation.
    body = {k: v for k, v in row.items() if k not in ("file", "line", "locators")}
    body["locators"] = sorted({fingerprint({k: v for k, v in loc.items()
                                            if k not in ("file", "line")})
                               for loc in row["locators"]})
    return fingerprint(body)


def _known(book):
    with book.store._lock:
        return {x[0] for x in book.db.execute(
            "SELECT request_id FROM research_entries WHERE space_id=? AND book=? AND actor='import'",
            (book.sid, book.book))}


def preview(portal, book, body):
    parsed = drafts.parse_files(_files(body.get("files")))
    check(len(parsed["rows"]) <= MAX_SELECTION, "一次最多预检 1000 条候选，请按稿件分批。")
    batch, ticket = secrets.token_hex(16), secrets.token_hex(24)
    known, staged, rows = _known(book), {}, []
    warnings = parsed["warnings"]
    matched, unresolved = set(), 0
    for raw in parsed["rows"]:
        try:
            key = _row_key(raw)
            if key in staged:
                warnings.append(f"第 {raw['line']} 行与已有候选相同，已合并。")
                continue
            row, refs = inspect_row(book, raw)
            fields = _fields(row, refs, batch, key)
        except InputProblem as exc:
            warnings.append(f"{raw['file']} 第 {raw['line']} 行，{exc}")
            continue
        staged[key] = raw, fingerprint(fields)
        rows.append(dict(row, id=key, duplicate="d_" + key in known))
        for x in row["locators"]:
            if x["status"] == "unresolved":
                unresolved += 1
            else:
                matched.add((x["kb"], x["relative_path"]))
    book.scope.ensure()
    while len(portal.previews) >= 4:
        portal.previews.pop(next(iter(portal.previews)))
    portal.previews[ticket] = (time.monotonic() + 900, book, batch, staged)
    locations = [loc for row in rows for loc in row["locators"]]
    unique = {fingerprint({k:v for k,v in x.items() if k not in ("file", "line", "role")}) for x in locations}
    counts = dict(parsed["counts"], rows=len(rows), warnings=len(warnings),
                  citations=len(locations), unique_ranges=len(unique),
                  without_citations=sum(not x["locators"] for x in rows),
                  mapped_sources=len(matched), unresolved=unresolved)
    return dict(ticket=ticket, batch=batch, rows=rows, warnings=warnings, counts=counts, parsed_counts=parsed["counts"])


def commit(portal, book, body):
    check(body.get("confirmed") is True, "请先预览并确认所选条目。")
    preview = portal.previews.get(body.get("ticket"))
    check(preview and preview[0] > time.monotonic(), EXPIRED)
    _, owner, batch, staged = preview
    owner.scope.ensure()
    check((owner.identity, owner.book) == (book.identity, book.book), EXPIRED)
    ids = body.get("ids")
    check(isinstance(ids, list) and 0 < len(ids) <= MAX_SELECTION
          and all(isinstance(k, str) and k in staged for k in ids) and len(set(ids)) == len(ids),
          "请从本次预览选择需要导入的条目。")
    known = _known(book)
    result = dict(batch=batch, added=0, reused=0, skipped=len(staged)-len(ids), failed=0, errors=[])
    for key in ids:
        raw, original = staged[key]
        request = "d_" + key
        if request in known:
            result["reused"] += 1
            continue
        try:
            row, refs = inspect_row(book, raw)
            data = _fields(row, refs, batch, key)
            check(original == fingerprint(data), "来源或位置已变化，请重新预览。")
            check(not ledger.recheck(book.scope, data, book=book), "原句未通过复核，请重新预览。")
            saved = book._write(row["kind"], data, request, "import")
            result["reused" if saved["repeated"] else "added"] += 1
        except (InputProblem, OSError) as exc:
            result["failed"] += 1
            message = str(exc) if isinstance(exc, InputProblem) else "资料暂时不可用，请检查后重试。"
            result["errors"].append(f"{raw['file']} 第 {raw['line']} 行，{message}")
    return result


def undo(portal, book, body):
    check(body.get("confirmed") is True, "请确认撤销本批未处理的导入记录。")
    batch = ledger._identifier(body.get("batch"))
    removed = protected = 0
    with book.store._lock, book.db:
        book.db.execute("BEGIN IMMEDIATE")
        book.validate()
        entries = ledger.current(book.db, book.sid, book.book)
        used = {v.get("supersedes") for v in entries.values()}
        for uid, entry in entries.items():
            if entry.get("origin", {}).get("batch") != batch:
                continue
            if entry["history"] or uid in used:
                protected += 1
                continue
            cur = book.db.execute(
                "DELETE FROM research_entries WHERE space_id=? AND book=? AND id=? AND actor='import'",
                (book.sid, book.book, uid))
            removed += cur.rowcount
        book.scope.ensure()
    portal.previews = {k: v for k, v in portal.previews.items() if v[2] != batch}
    return dict(batch=batch, removed=removed, protected=protected)


def lead_target(book, entry, number):
    """Open one current source for a human selection, never approve from an old offset."""
    from paper_rag.evidence_resolver import Resolver
    from .verification import _source

    leads = entry.get("leads", [])
    check(type(number) is int and 1 <= number <= len(leads), "请重新选择线索。")
    lead = leads[number - 1]
    check(lead.get("current_revision") and lead.get("current_edition")
          and not lead.get("external") and lead.get("project", book.scope.project) == book.scope.project,
          "请先在当前项目找到库内来源。")
    cat = book.scope.catalog(lead["kb"])
    info = cat.resolve(lead["relative_path"], edition=lead["current_edition"],
                       revision=lead["current_revision"])
    resolver = Resolver(book.scope.engine, book.scope.core, book.scope.project)
    src = _source(cat, resolver, info)
    target = dict(kb=cat.kb, project=book.scope.project, relative_path=info["relative_path"],
                  edition=src.edition if src.edition in ("confirmed", "original") else "",
                  review_version=info["review_version"], expected=src.rev)
    if src.edition == "pdf" and lead.get("page") and 1 <= lead["page"] <= src.total:
        target["page"] = lead["page"]
    elif lead.get("segment_id"):
        target["segment_id"] = lead["segment_id"]
    elif lead.get("layout") == cat.layout(info) and src.edition == "confirmed":
        number = re.search(r"\d+", lead.get("range", ""))
        if number:
            store = cat.s.index.store
            with store._lock:
                row = store._conn.execute("SELECT section FROM chunks WHERE doc_id=? AND chunk_index=?",
                                          (info["doc_id"], int(number[0]))).fetchone()
            if row and row[0]:
                target["segment_id"] = row[0]
    resolver.verify()
    cat.validate()
    book.scope.ensure()
    return target
