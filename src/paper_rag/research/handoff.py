"""A bounded, permission-aware view of one notebook, shared by all research transports."""

from __future__ import annotations

from collections import Counter

from paper_rag.evidence_store import check, fingerprint
from . import reading

_SOURCE_KEYS = (
    "kb",
    "edition",
    "role",
    "revision",
    "segment_id",
    "page",
    "relative_path",
)
_DETAIL = '请带 view="detail" 和 entry_id 读完整条目。不带 entry_id 读研究本信息。'
_STATUS = (
    "accepted",
    "ai_proposed",
    "deferred",
    "needs_recheck",
    "rejected",
    "withdrawn",
    "superseded",
)


def _project(record, access):
    row = dict(record)
    refs = row.pop("references")
    # The notebook is shared. A grant for that notebook is not also a grant
    # for extracts, private comments, historical drafts or identity labels.
    for field in (
        "origin",
        "leads",
        "original",
        "excerpt",
        "history",
        "reason",
        "selection_keys",
    ):
        row.pop(field, None)
    if row["decision"] in ("rejected", "withdrawn") or row.get("replaced_by"):
        row["history_only"] = True
        row["state"] = "superseded" if row.get("replaced_by") else row["decision"]
    if access != "quotes":
        row.pop("topic_id", None)
    row["reference_count"] = len(refs)
    row["more_references"] = False
    row["sources"] = []
    if access == "quotes":
        row["evidence_ids"] = [r.get("evidence_id") or r.get("linked_id") for r in refs]
    if access != "none":
        invalid = {x["number"]: x["reason"] for x in row["issues"]}
        for n, ref in enumerate(refs, 1):
            data = {
                k: ref[k]
                for k in _SOURCE_KEYS
                if k in ref and (k != "relative_path" or access == "quotes")
            }
            data.update(
                number=n, role=ref.get("role", "待核"), needs_recheck=n in invalid
            )
            if n in invalid:
                data["issue"] = invalid[n]
            row["sources"].append(data)
    elif refs:
        row["sources_withheld"] = True
    return row


def _chunks(value, cap):
    """Split by actual JSON bytes, not characters. Never split an escape sequence."""
    start = 0
    while start < len(value):
        lo, hi = start + 1, min(len(value), start + cap)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if reading.size(value[start:mid]) <= cap:
                lo = mid
            else:
                hi = mid - 1
        yield start, value[start:lo]
        start = lo


def _details(payload, info, budget, cursor, salt):
    # Each field is delivered losslessly, including the last source or limit.
    # A stable cap keeps the same cursor usable across different page budgets.
    pieces = []
    for name, value in info.items():
        if value is None or value == "" or value == []:
            continue
        items = value if isinstance(value, list) else [value]
        for index, obj in enumerate(items, 1):
            piece = {"field": name}
            if isinstance(value, list):
                piece["number"] = index
            if reading.size(obj) <= 380:
                pieces.append(dict(piece, value=obj))
                continue
            raw = obj if isinstance(obj, str) else reading.pack(obj)
            for pos, text in _chunks(raw, 380):
                pieces.append(
                    dict(
                        piece,
                        text=text,
                        offset=pos,
                        length=len(raw),
                        encoding="text" if isinstance(obj, str) else "json",
                    )
                )
    return reading.page(payload, "parts", pieces, budget, cursor, salt)


def _summary(row, room):
    if reading.size(row) <= room:
        return row
    small = {k: row[k] for k in ("id", "kind", "decision", "state", "reference_count")}
    small.update(detail_required=True, more_references=bool(row["sources"]))
    if row.get("history_only"):
        small["history_only"] = True
    if row.get("historical_lead_count"):
        small["historical_lead_count"] = row["historical_lead_count"]
    if row.get("sources_withheld"):
        small["sources_withheld"] = True
    if row.get("shared_decision"):
        small["shared_decision_omitted"] = True
    if row.get("scope_limit"):
        small["scope_limit_omitted"] = True
        if reading.size(dict(small, scope_limit=row["scope_limit"])) <= room:
            small.pop("scope_limit_omitted")
            small["scope_limit"] = row["scope_limit"]
    if row["sources"]:
        roles = dict(Counter(r["role"] for r in row["sources"]))
        if reading.size(dict(small, roles=roles)) <= room:
            small["roles"] = roles
    if row.get("shared_decision"):
        note = row["shared_decision"]
        if reading.size(dict(small, shared_decision=note)) <= room:
            small.pop("shared_decision_omitted")
            small["shared_decision"] = note
    if not (small.get("scope_limit_omitted") or small.get("shared_decision_omitted")):
        for key in ("title", "statement", "stage", "next_step", "work", "paragraph"):
            if row.get(key) and reading.size(dict(small, **{key: row[key]})) <= room:
                small[key] = row[key]
    # A cut-off statement could reverse the author's meaning. Omit the
    # entire field if it doesn't fit and return an explicit continuation.
    return small


def _reading(book, access, uid, cursor, budget):
    """A single delivery, not a claim that the previous reader understood every page."""
    import json
    from .ledger import _identifier
    from paper_rag.feedback import InputProblem

    check(access in ("quotes", "sources"), "本次未授权交接出处。请由研究者在工作台选择可分享的范围。")
    check(type(budget) is int and 1024 <= budget <= 60000, "请将 max_bytes 设在 1024 至 60000 字节之间。")
    if uid is not None:
        _identifier(uid)
    with book.store._lock:
        book.validate()
        version = book._read_version()
        receipt = book.db.execute(
            "SELECT id,payload FROM research_entries WHERE space_id=? AND book=? AND kind='delivery' "
            "AND actor='system' AND (? IS NULL OR id=?) ORDER BY rowid DESC LIMIT 1",
            (book.sid, book.book, uid, uid),
        ).fetchone()
    check(receipt, "这个研究本里没有相应的阅读回执，请核对 delivery_id。")
    payload = json.loads(receipt[1])
    allowed = (
        "kb",
        "relative_path",
        "edition",
        "revision",
        "layout",
        "section_index",
        "source_block",
        "offset",
        "length",
        "page",
        "page_start",
        "page_end",
        "segment_id",
        "chunk",
        "unit",
        "start",
        "end",
        "layer",
    )
    scope = book.scope
    catalogs = {}
    rows = []
    for location in payload["locations"]:
        row = {k: location[k] for k in allowed if location.get(k) is not None}
        kb = row.get("kb")
        check(kb in ("primary", "theory"), "回执不完整，请重新检索出处。")
        if kb not in catalogs:
            catalogs[kb] = scope.catalog(kb)
        cat = catalogs[kb]
        row["needs_recheck"] = True
        if row.get("revision") and row.get("layout") and row.get("relative_path"):
            try:
                info = cat.resolve(row["relative_path"], edition=row["edition"], revision=row["revision"])
            except (KeyError, InputProblem, OSError, ValueError, RuntimeError):
                pass
            else:
                row["needs_recheck"] = bool(
                    cat.layout(info) != row["layout"] or info["state"] == "stale" or info.get("draft_basis")
                )
                row["source_tier"] = "working_draft" if info.get("draft_basis") else info["source_tier"]
                if info["edition"] == "original" and info["state"] == "ready":
                    row["confirmed_available"] = True
                    row["needs_recheck"] = True
        if access != "quotes":
            row.pop("relative_path", None)
        rows.append(row)
    for cat in catalogs.values():
        cat.validate()
    book._finish_read(version)
    return reading.page(
        dict(
            view="reading",
            delivery_id=receipt[0],
            notebook_id=book.book,
            evidence_access=access,
            note="仅列实际交付过的位置。核引前须重新查阅，不能据此认定已分析或已确认。",
        ),
        "locations",
        rows,
        budget,
        cursor,
        [scope.binding, scope.epoch, scope.space, book.sid, book.book, access, receipt[0]],
    )


def present(book, args, access, *, write, context):
    view = args.get("view", "entries")
    uid = args.get("entry_id")
    budget = args.get("max_bytes", 8192)
    cursor = args.get("cursor")
    if view == "reading":
        return _reading(book, access, uid, cursor, budget)
    check(
        view in ("entries", "detail") and (uid is None or view == "detail"),
        '请用 view="detail" 读取指定条目。',
    )
    check(
        type(budget) is int and 1024 <= budget <= 60000,
        "返回上限应在 1024 至 60000 字节之间。",
    )
    rejected = args.get("include_rejected", False)
    data = book.detail(uid, rejected) if view == "detail" else book.brief(rejected)
    if callable(context) and view == "entries":
        context = context(data)
    entries = [_project(row, access) for row in data.pop("entries")]
    shared = getattr(book, "shared_decisions", None)
    if shared and entries:
        from .paper_links import add_shared_decisions

        add_shared_decisions(book, entries)
    info = data.pop("notebook")
    header = dict(notebook_id=book.book, evidence_access=access, can_submit=write)
    salt = [book.scope.binding, book.book, access, write, view, uid, rejected]
    if shared:
        # A narrower grant may deliver an identical entry. Its predecessor's
        # cursor must not carry over, even if the visible explanation matches.
        salt.append(fingerprint(shared))
    if view == "detail":
        if uid is None:
            return _details(header, info, budget, cursor, salt)
        row = next((x for x in entries if x["id"] == uid), None)
        check(
            row is not None,
            "当前研究本中没有这条可见记录。请刷新简报，核对授权与记录状态。",
        )
        return _details(
            dict(
                header,
                entry_id=uid,
                state=row["state"],
                decision=row["decision"],
                history_only=row.get("history_only", False),
            ),
            row,
            budget,
            cursor,
            salt,
        )
    pending = data.pop("last_read")
    counts = Counter(row["state"] for row in entries)
    meta = dict(
        data,
        **context,
        can_submit=write,
        evidence_access=access,
        notebook=info,
        states={k: counts[k] for k in _STATUS if counts[k]},
    )
    recent = []
    for delivery in pending[:3]:
        last = dict(delivery["locations"][-1])
        if access != "quotes":
            last.pop("relative_path", None)
        recent.append(dict(delivery_id=delivery["id"], last=last))
    meta["recent"] = recent
    # Leave space for at least one short record before adding optional
    # catalogs and delivery hints. Expose every omission and its recovery.
    optional = ("recent", "available_notebooks")
    if reading.size(meta) > budget // 2:
        for field in optional:
            if meta.get(field):
                meta[field + "_omitted"] = len(meta[field])
                meta[field] = []
                if reading.size(meta) <= budget // 2:
                    break
    if reading.size(meta) > budget // 2:
        meta["notebook"] = {"id": book.book}
        meta["notebook_detail_required"] = True
    room = budget - reading.size(meta) - 240
    if meta.get("notebook_detail_required") or any(
        reading.size(x) > room for x in entries
    ):
        meta["next_action"] = _DETAIL
    room = budget - reading.size(meta) - 185
    rows = [_summary(x, room) for x in entries]
    if any(reading.size(r) > room for r in rows):
        meta.update(notebook={"id": book.book}, notebook_detail_required=True)
        for field in ("states", "available_notebooks", "recent"):
            if meta.get(field):
                meta[field + "_omitted"] = len(meta.pop(field))
        room = budget - reading.size(meta) - 185
        rows = [_summary(x, room) for x in entries]
    return reading.page(
        meta, "entries", rows, budget, cursor, [salt, fingerprint([info, entries])]
    )
