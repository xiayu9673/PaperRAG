"""Local, explicit manuscript coordinates and per-grant decision explanations.

The notebook is the authority for the decision and ordered evidence. This side
table holds neither whole manuscripts nor authorisation tokens.
"""

from __future__ import annotations

from collections import defaultdict
import json
import re
import uuid

from paper_rag.evidence_store import check, encode, fingerprint, string

TABLES = ("research_annotations",)
SCHEMA = """
CREATE TABLE IF NOT EXISTS research_annotations(
 space_id TEXT NOT NULL, book TEXT NOT NULL, id TEXT NOT NULL,
 entry TEXT NOT NULL, decision TEXT NOT NULL, kind TEXT NOT NULL,
 payload TEXT NOT NULL, digest TEXT NOT NULL,
 PRIMARY KEY(space_id,book,id),
 UNIQUE(space_id,book,digest),
 FOREIGN KEY(space_id,book,entry) REFERENCES research_entries(space_id,book,id) ON DELETE CASCADE,
 FOREIGN KEY(space_id,book,decision) REFERENCES research_entries(space_id,book,id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX IF NOT EXISTS research_note_per_decision ON research_annotations(space_id,book,entry,decision)
 WHERE kind='explanation';
"""
CHANGED = "研究记录、稿件或授权已经改变，请刷新后重新预览。"
WHERE = "space_id=? AND book=?"
_ID = re.compile("[a-f0-9]{32}")
_HASH = re.compile("[a-f0-9]{64}")


def _key(book):
    return book.sid, book.book


def _id(value):
    check(isinstance(value, str) and _ID.fullmatch(value), CHANGED)
    return value


def _validate(kind, data):
    check(isinstance(data, dict), CHANGED)
    if kind == "explanation":
        check(set(data) == {"summary", "condition"}, CHANGED)
        string(data["summary"], 1200, required=True)
        string(data["condition"], 600)
        return
    check(
        kind == "anchor"
        and set(data) - {"table"}
        == {
            "paragraph",
            "excerpt",
            "work",
            "note_kind",
            "note_id",
            "note_hash",
            "note_offset",
            "version",
            "numbers",
            "paragraph_hash",
        },
        CHANGED,
    )
    check(isinstance(data.get("table", False), bool), CHANGED)
    string(data["work"], 160)
    string(data["excerpt"], 3000, required=True)
    string(data["note_id"], 120)
    for name in ("version", "paragraph_hash"):
        check(isinstance(data[name], str) and _HASH.fullmatch(data[name]), CHANGED)
    check(type(data["paragraph"]) is int and data["paragraph"] > 0, CHANGED)
    check(type(data["note_offset"]) is int and data["note_offset"] >= 0, CHANGED)
    if data["note_id"]:
        check(
            data["note_kind"] in ("footnote", "endnote")
            and _HASH.fullmatch(data["note_hash"]),
            CHANGED,
        )
    else:
        check(
            not data["note_kind"] and not data["note_offset"] and not data["note_hash"],
            CHANGED,
        )
    numbers = data["numbers"]
    check(
        isinstance(numbers, list)
        and 1 <= len(numbers) <= 20
        and all(type(n) is int and 1 <= n <= 20 for n in numbers)
        and len(set(numbers)) == len(numbers),
        CHANGED,
    )


def validate_restore(db):
    from .ledger import current

    for sid, bid in db.execute(
        "SELECT DISTINCT space_id,book FROM research_annotations"
    ):
        records = current(db, sid, bid)
        for ident, entry, decision, kind, payload, digest in db.execute(
            f"SELECT id,entry,decision,kind,payload,digest FROM research_annotations WHERE {WHERE}",
            (sid, bid),
        ):
            _id(ident)
            data = json.loads(payload)
            _validate(kind, data)
            check(fingerprint([entry, decision, kind, data]) == digest, CHANGED)
            row = records.get(entry)
            check(row and row["kind"] != "entity_rule", CHANGED)
            old = next((h for h in row["history"] if h["id"] == decision), None)
            check(old, CHANGED)
            if kind == "anchor":
                check(
                    old["decision"] == "accepted"
                    and row["kind"] != "checkpoint"
                    and max(data["numbers"]) <= len(row["references"])
                    and (not row.get("work") or row["work"] == data["work"]),
                    CHANGED,
                )


def _load(book, kind):
    with book.store._lock:
        return [
            dict(id=ident, entry=entry, decision=decision, **json.loads(payload))
            for ident, entry, decision, payload in book.db.execute(
                f"SELECT id,entry,decision,payload FROM research_annotations WHERE {WHERE} AND kind=? ORDER BY rowid",
                (*_key(book), kind),
            )
        ]


def _put(book, entry, kind, value):
    _validate(kind, value)
    digest = fingerprint([entry["id"], entry["decision_id"], kind, value])
    old = book.db.execute(
        f"SELECT id FROM research_annotations WHERE {WHERE} AND digest=?",
        (*_key(book), digest),
    ).fetchone()
    if old:
        return old[0]
    uid = uuid.uuid4().hex
    book.db.execute(
        "INSERT INTO research_annotations VALUES(?,?,?,?,?,?,?,?)",
        (
            *_key(book),
            uid,
            entry["id"],
            entry["decision_id"],
            kind,
            encode(value),
            digest,
        ),
    )
    return uid


def studio(book, brief):
    by_entry = {e["id"]: e for e in brief["entries"]}
    for name in ("explanation", "anchor"):
        for item in _load(book, name):
            entry = by_entry.get(item["entry"])
            if not entry:
                continue
            if name == "explanation":
                if entry["decision_id"] == item["decision"]:
                    entry["public_note"] = item
            else:
                item["current"] = entry["decision_id"] == item[
                    "decision"
                ] and not entry.get("replaced_by")
                entry.setdefault("paper_links", []).append(item)
    return brief


def edit_note(book, body):
    """The shareable text is separate from private decision history."""
    from .ledger import current

    check(body.get("confirmed") is True, "请确认要保存或删除的交接说明。")
    uid = _id(body.get("entry_id"))
    summary = string(body.get("summary", ""), 1200)
    condition = string(body.get("condition", ""), 600)
    with book.store._lock, book.db:
        book.db.execute("BEGIN IMMEDIATE")
        book.validate()
        row = current(book.db, *_key(book), focus=uid).get(uid)
        check(
            row
            and row["kind"] != "entity_rule"
            and row["decision_id"] == _id(body.get("decision_id")),
            CHANGED,
        )
        old = book.db.execute(
            f"SELECT id FROM research_annotations WHERE {WHERE} AND kind='explanation' AND entry=? AND decision=?",
            (*_key(book), uid, row["decision_id"]),
        ).fetchone()
        check((old[0] if old else "") == body.get("previous", ""), CHANGED)
        if old:
            book.db.execute(
                f"DELETE FROM research_annotations WHERE {WHERE} AND id=?",
                (*_key(book), old[0]),
            )
        result = {}
        if body.get("remove") is True:
            check(old, CHANGED)
            result["removed"] = True
        else:
            check(summary and not row.get("replaced_by"), "请输入可与助手分享的说明。")
            result["id"] = _put(
                book, row, "explanation", dict(summary=summary, condition=condition)
            )
        book.scope.ensure()
        return result


def _may_share(row, note):
    return (
        row
        and row["decision_id"] == note["decision"]
        and not row.get("replaced_by")
        and not row["issues"]
        and row["kind"] != "entity_rule"
        and (not row.get("origin") or row["decision"] == "accepted")
    )


def grant(book, identifiers):
    check(
        isinstance(identifiers, list) and len(identifiers) <= 100,
        "请按本次任务选择需交接的说明，最多 100 条。",
    )
    selected = {_id(x) for x in identifiers}
    if not selected:
        book.shared_decisions = {}
        return
    notes = {
        row["id"]: row for row in _load(book, "explanation") if row["id"] in selected
    }
    check(len(notes) == len(selected) == len(identifiers), CHANGED)
    records = {row["id"]: row for row in book.brief(True, internal=True)["entries"]}
    check(all(_may_share(records.get(n["entry"]), n) for n in notes.values()), CHANGED)
    book.shared_decisions = {key: fingerprint(n) for key, n in notes.items()}


def add_shared_decisions(book, entries):
    # Re-read every time: editing/deleting a note invalidates even an already-open grant.
    visible = {e["id"]: e for e in entries}
    for n in _load(book, "explanation"):
        row = visible.get(n["entry"])
        if book.shared_decisions.get(n["id"]) == fingerprint(n) and _may_share(row, n):
            row["shared_decision"] = dict(
                summary=n["summary"],
                condition=n["condition"],
                decision=row["decision"],
                history_only=bool(row.get("history_only")),
            )


def detach(book, body):
    check(body.get("confirmed") is True, "请确认解除稿件关联。")
    with book.store._lock, book.db:
        book.validate()
        result = book.db.execute(
            f"DELETE FROM research_annotations WHERE {WHERE} AND id=? AND kind='anchor' AND entry=?",
            (*_key(book), _id(body.get("link_id")), _id(body.get("entry_id"))),
        )
        check(result.rowcount == 1, CHANGED)
        book.scope.ensure()
        return dict(removed=True)


def anchor_version(book):
    with book.store._lock:
        return fingerprint(
            [
                list(r)
                for r in book.db.execute(
                    f"SELECT id,digest FROM research_annotations WHERE {WHERE} AND kind='anchor' ORDER BY id",
                    _key(book),
                )
            ]
        )


def _candidates(rows, work):
    return {
        r["id"]: r
        for r in rows
        if r["kind"] not in ("checkpoint", "entity_rule")
        and r["decision"] == "accepted"
        and not r.get("replaced_by")
        and not r["issues"]
        and r["references"]
        and (not r.get("work") or r["work"] == work)
    }


def _read(body):
    from . import anchors, word_delivery, manuscript
    from .portal import upload

    if "document" in body:
        check(
            not any(k in body for k in ("text", "notes", "title", "kind")),
            "请选择一种稿件来源。",
        )
        doc, digest = upload(body["document"])
        return anchors._Draft(doc), digest, {}, None, doc
    text = string(body.get("text"), 600000, required=True)
    args = dict(kind=body.get("kind", "footnote"), title=body.get("title", ""))
    notes = body.get("notes", [])
    check(
        args["kind"] in ("footnote", "endnote") and isinstance(notes, (list, dict)),
        CHANGED,
    )
    string(args["title"], 200)
    check(len(notes) <= 3000, "注释过多，请分章节处理。")
    view = word_delivery.preview(text, notes, **args)
    raw = word_delivery.render(text, notes, **args)
    doc = manuscript.parse(raw, ".docx")
    labels = {(n["paragraph"], n["id"]): n["label"] for n in view["notes"]}
    # DOCX ZIP timestamps change between renders. Bind approval to the actual content.
    return (
        anchors._Draft(doc),
        fingerprint([view, body.get("text"), notes]),
        labels,
        raw,
        doc,
    )


def _targets(draft, labels, entries):
    needles = defaultdict(list)
    marks = defaultdict(list)
    for uid, row in entries.items():
        if row.get("note_id"):
            marks[row["note_id"].removeprefix("[^").removesuffix("]")].append(uid)
        for value in (row.get("excerpt"), row["statement"]):
            if value and len(value.strip()) >= 4:
                phrase = value.strip()
                needles[phrase[:4]].append((phrase, uid))
    found = {}
    # Do not treat free-text similarity or a note number as confirmation.
    for n, row in draft.rows.items():
        text = row["text"]
        hints = set()
        for i in range(len(text) - 3):
            for phrase, uid in needles.get(text[i : i + 4], ()):
                if text.startswith(phrase, i):
                    hints.add(uid)
        for note in row["notes"]:
            hints.update(marks.get(labels.get((n, note["id"]), note["id"]), ()))
        if hints:
            found[n] = sorted(hints)
    return found


def _note(draft, row, key):
    if key is None:
        return None
    check(isinstance(key, dict) and set(key) == {"id", "kind"}, CHANGED)
    notes = [
        x for x in row["notes"] if x["id"] == key["id"] and x["kind"] == key["kind"]
    ]
    check(
        len(notes) == 1
        and notes[0]["content"].strip()
        and key["id"] not in draft.duplicate
        and sum(n.kind == key["kind"] for n in draft.ids[key["id"]]) == 1,
        "注释位置不唯一或正文为空，请核对原稿。",
    )
    return notes[0]


def _record(draft, selection, entries, work, version):
    check(isinstance(selection, dict), CHANGED)
    check(type(selection.get("paragraph")) is int, CHANGED)
    row = draft.rows.get(selection["paragraph"])
    check(
        row and type(selection["paragraph"]) is int and not row.get("manual"),
        "段落或未决修订需先在原稿中核实。",
    )
    entry = entries.get(_id(selection.get("entry")))
    check(entry, CHANGED)
    note = _note(draft, row, selection.get("note"))
    excerpt = string(selection.get("excerpt", ""), 3000, required=True)
    pos = row["text"].find(excerpt)
    check(
        pos >= 0 and row["text"].find(excerpt, pos + 1) < 0,
        "选句有重复或已变化，请扩大选区后再关联。",
    )
    if note:
        check(
            pos + len(excerpt) <= note["offset"], "注释在选句结束之前，请核对所指文字。"
        )
    numbers = selection.get("numbers", list(range(1, len(entry["references"]) + 1)))
    check(
        isinstance(numbers, list)
        and numbers
        and all(type(n) is int and 1 <= n <= len(entry["references"]) for n in numbers),
        "请选择与这处表述相关的依据。",
    )
    value = dict(
        paragraph=selection["paragraph"],
        work=work,
        version=version,
        table=bool(row["table"]),
        paragraph_hash=fingerprint(row["text"]),
        excerpt=excerpt,
        numbers=numbers,
        note_id=note["id"] if note else "",
        note_kind=note["kind"] if note else "",
        note_offset=note["offset"] if note else 0,
        note_hash=fingerprint(note["content"]) if note else "",
    )
    _validate("anchor", value)
    return entry, value


def prepare(book, body, commit):
    """Preview candidates locally. Only confirmed, unchanged selections become anchors."""
    import base64, hashlib

    draft, source, labels, raw, doc = _read(body)
    work = string(body.get("work", ""), 160)
    current = book.brief(internal=True)
    check(
        not work or work in current["notebook"]["works"], "请选择当前研究本的配套稿件。"
    )
    entries = _candidates(current["entries"], work)
    check(draft.rows, "正文没有可供核对的段落。")
    existing = anchor_version(book)
    stamp = fingerprint(
        [
            book.scope.binding,
            book.sid,
            book.book,
            work,
            source,
            existing,
            sorted((uid, e["decision_id"]) for uid, e in entries.items()),
        ]
    )
    if not commit:
        matches = _targets(draft, labels, entries)
        shown = []
        for parsed in doc["paragraphs"]:
            n = parsed["paragraph"]
            r = draft.rows.get(n, parsed)
            shown.append(
                dict(
                    paragraph=n,
                    text=r["text"],
                    table=r["table"],
                    manual=bool(r.get("manual")),
                    bindable=n in draft.rows,
                    suggestions=matches.get(n, []),
                    notes=[
                        dict(
                            id=x["id"],
                            kind=x["kind"],
                            label=labels.get((n, x["id"]), x["id"]),
                            content=x["content"],
                            offset=x["offset"],
                        )
                        for x in r["notes"]
                    ],
                )
            )
        return dict(
            preview=stamp,
            exportable=bool(raw),
            paragraphs=shown,
            eligible=list(entries),
            decisions={i: e["decision_id"] for i, e in entries.items()},
        )
    check(body.get("confirmed") is True and body.get("preview") == stamp, CHANGED)
    selections = body.get("selections", [])
    check(
        isinstance(selections, list)
        and len(selections) <= 1000
        and (selections or raw),
        "请先选择稿件位置和研究依据。",
    )
    version = hashlib.sha256(raw).hexdigest() if raw else source
    plans = [_record(draft, v, entries, work, version) for v in selections]
    ids = []
    with book.store._lock, book.db:
        book.db.execute("BEGIN IMMEDIATE")
        book.validate()
        check(anchor_version(book) == existing, CHANGED)
        from .ledger import current as state, _recheck_rows

        if plans:
            items = state(book.db, book.sid, book.book)
            unique = {}
            for entry, record in plans:
                latest = items.get(entry["id"])
                check(
                    latest
                    and latest["decision_id"] == entry["decision_id"]
                    and not latest.get("replaced_by"),
                    CHANGED,
                )
                unique[entry["id"]] = latest
            rows = list(unique.values())
            _recheck_rows(book.scope, rows, saved=True, book=book)
            check(not any(r["issues"] for r in rows), CHANGED)
            for entry, record in plans:
                ids.append(_put(book, entry, "anchor", record))
        book.scope.ensure()
    result = dict(ids=list(dict.fromkeys(ids)), version=version)
    if raw:
        result["docx"] = base64.b64encode(raw).decode("ascii")
    return result


def review(
    book, doc, prior, entries, work, version, prior_version, *, local_positions=None
):
    """Match an occurrence using content, not the note number of another draft."""
    from . import anchors

    by_id = {e["id"]: e for e in entries}
    links = [
        x
        for x in _load(book, "anchor")
        if x["entry"] in by_id
        and x["decision"] == by_id[x["entry"]]["decision_id"]
        and x["work"] == work
    ]
    if not links:
        return [], set()
    draft = anchors._Draft(doc)
    index = defaultdict(list)
    for notes in draft.ids.values():
        for note in notes:
            index[note.kind, fingerprint(note.content)].append(note)
    prior_rows = anchors._Draft(prior).rows if prior else {}
    results = []
    for a in links:
        e = by_id[a["entry"]]
        nums = a["numbers"]
        issues = [x for x in e["issues"] if x["number"] in nums]
        warnings = []
        if issues:
            warnings.append("这一处有依据需要重新核对。")
        result = dict(
            entry=e["id"],
            link_id=a["id"],
            title=e["title"],
            work=a["work"],
            decision=e["decision"],
            state=e["state"],
            paragraph=None,
            note_id="",
            note_kind=a["note_kind"],
            previous_paragraph=a["paragraph"],
            table=False,
            text_match=False,
            meaning="needs_review",
            sources=len(nums),
            source_numbers=nums,
            roles=[e["references"][n - 1].get("role", "待核") for n in nums],
            available=[n for n in nums if not any(x["number"] == n for x in issues)],
            leads=0,
            issues=issues,
            warnings=warnings,
        )
        results.append(result)
        same = version == a["version"]
        phrase = a["excerpt"]
        if same:
            original = draft.rows.get(a["paragraph"])
            direct = (
                {a["paragraph"]} if original and phrase in original["text"] else set()
            )
        else:
            direct = {n for n, r in draft.rows.items() if phrase in r["text"]}
        notes = index[a["note_kind"], a["note_hash"]] if a["note_id"] else []
        attached = {n.paragraph for n in notes}
        choices = direct & attached if direct and attached else direct | attached
        if same:
            choices &= {a["paragraph"]}
        if not choices or len(choices) != 1:
            if not direct and not attached:
                # A sentence can now span two paragraphs. Offer locations only.
                order = list(draft.rows.items())
                possible = [
                    (p, n)
                    for (p, x), (n, y) in zip(order, order[1:])
                    if n == p + 1
                    and not x["table"]
                    and not y["table"]
                    and phrase in x["text"] + y["text"]
                ]
                if possible:
                    result["possible_paragraphs"] = [list(x) for x in possible[:3]]
                    warnings.append("原句可能已拆段，请核对相邻段落和注释。")
                else:
                    warnings.append("没有找到可靠位置，请核对原句是否改写或删除。")
                result["status"] = "missing"
            else:
                warnings.append("正文、注释指向多处或不同位置，请重新选择。")
                result["status"] = "ambiguous"
            continue
        n = choices.pop()
        row = draft.rows[n]
        text = row["text"]
        result.update(paragraph=n, table=row["table"], text_match=phrase in text)
        if n != a["paragraph"]:
            warnings.append("段落位置有变，请确认新位置。")
        if row.get("manual"):
            warnings.append("段落含未决修订或特殊格式，请核对原件。")
        if text.count(phrase) > 1:
            warnings.append("相同表述在段内出现多次。")
        baseline = (
            prior_rows.get(a["paragraph"]) if a["version"] == prior_version else None
        )
        if (
            a.get("table", baseline["table"] if baseline else row["table"])
            != row["table"]
        ):
            warnings.append("正文与表格之间发生移动，请核对表格语境。")
        if not same and row["table"]:
            warnings.append("稿件已变化，请核对表内行名、表头、单位和所选格子。")
        if fingerprint(text) != a["paragraph_hash"]:
            anchors._changes(warnings, baseline["text"] if baseline else phrase, text)
        if a["note_id"]:
            here = [note for note in notes if note.paragraph == n]
            if same and fingerprint(text) == a["paragraph_hash"] and phrase in text:
                here = [
                    note
                    for note in here
                    if note.id == a["note_id"] and note.offset == a["note_offset"]
                ]
            if (
                len(here) == 1
                and here[0].id not in draft.duplicate
                and sum(n.kind == here[0].kind for n in draft.ids[here[0].id]) == 1
            ):
                note = here[0]
                result["note_id"] = note.id
                if note.id != a["note_id"]:
                    warnings.append("注释已重新编号，请核对新注号。")
                if note.offset != a["note_offset"] or (
                    phrase in text and note.offset < text.index(phrase) + len(phrase)
                ):
                    warnings.append("注释标记在段内的位置有变。")
            else:
                warnings.append("注文被修改、移除或重复，请核对所引的各处依据。")
        if local_positions is not None:
            start = text.find(phrase)
            # Internal candidate filters only. Never attach the source row,
            # prior note or unmasked prose to the delivered audit report.
            local_positions.setdefault(n, []).append(
                (
                    result,
                    start,
                    start + len(phrase),
                    [e["references"][i - 1] for i in nums],
                )
            )
        result["status"] = "review" if warnings else "located"
    return results, {x["entry"] for x in results}


def quote_target(positions, paragraph, quote, *, markdown=False):
    """Do not let a different file's identical phrase repair a broken citation.

    None means the occurrence has no local binding. An empty list means
    there is a binding but it cannot establish which source to use.
    """
    related = []
    content = quote["quote"]
    offset = quote["offset"] + 1
    if markdown:
        from .anchors import _MARK

        offset = len(_MARK.sub("", paragraph["text"][:offset]))
    for result, start, stop, refs in positions.get(paragraph["paragraph"], ()):
        if quote.get("note_id"):
            if quote["note_kind"] != result["note_kind"]:
                continue
            if result["note_id"] and result["note_id"] != quote["note_id"]:
                continue
        elif start >= 0 and not (start <= offset and offset + len(content) <= stop):
            continue
        related.append((result, refs))
    if not related:
        return None
    candidates = {}
    for result, refs in related:
        if result["issues"] or (quote.get("note_id") and not result["note_id"]):
            return []
        for ref in refs:
            if ref.get("quote") == content:
                key = (
                    ref.get("linked_id")
                    or ref.get("evidence_id")
                    or (ref["kb"], ref["relative_path"], ref["revision"], ref["proof"])
                )
                candidates[key] = (result["entry"], ref)
    return list(candidates.values())
