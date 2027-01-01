"""Local bibliography review. External records are proposals, never write credentials.

The permanent part lives on the annotation row, tied to the PDF byte digest.
Only a Studio confirmation may change it. No source attachments or notes are
part of a decision. Re-importing the same records cannot grant write access.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import threading
import time
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import biblio_formats as formats, sync_locks
from .feedback import InputProblem
from .journal_byline import is_placeholder

FIELDS = formats.FIELDS
CORE = {"title": "title", "author": "author_or_role", "year": "year_or_date"}
SOURCES = {
    "manual": "手工",
    "current": "现有题录",
    "clear": "清空",
    "suggested": "印刷页核对",
    "ris": "RIS",
    "csl": "CSL-JSON",
    "bibtex": "BibTeX",
}
STALE = "资料或题录已变化，本次操作未执行。请重新核对预览。"
INVALID = "题录核对记录不完整，请检查备份或还原原始记录。"
MAX_DOCUMENTS = 5000
MAX_PREVIEWS = 6
TTL = 30 * 60


def require(ok, message=INVALID):
    if not ok:
        raise InputProblem(message)


def _encoded(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _key(obj):
    return hashlib.sha256(_encoded(obj).encode()).hexdigest()


def _check_values(values):
    require(isinstance(values, dict) and values.keys() <= set(FIELDS))
    for field, choice in values.items():
        require(
            isinstance(choice, dict)
            and {"value", "source"} <= choice.keys()
            and choice.keys() <= {"value", "source", "record"}
        )
        source = choice["source"]
        require(isinstance(source, str) and source in SOURCES)
        require(formats.validate_field(field, choice["value"]) == choice["value"])
        require((choice["value"] == "") == (source == "clear"))
        require(source != "suggested" or field == "journal_page_range")
        if "record" in choice:
            require(
                source in ("ris", "csl", "bibtex")
                and isinstance(choice["record"], str)
                and re.fullmatch("[a-f0-9]{64}", choice["record"])
            )


def validate_state(text: str) -> dict:
    """Validate even historical decisions before making them eligible for undo."""
    require(isinstance(text, str) and len(text.encode()) <= 4 * 1024 * 1024)
    try:
        obj = json.loads(text)
        require(
            isinstance(obj, dict)
            and set(obj)
            in ({"v", "digest", "fields", "history"}, {"v", "digest", "fields", "history", "origin"})
        )
        require(type(obj["v"]) is int and obj["v"] == 1 and re.fullmatch("[a-f0-9]{64}", obj["digest"]))
        if "origin" in obj:
            origin = obj["origin"]
            require(isinstance(origin, dict) and set(origin) == {"title", "author"})
            for k, v in origin.items():
                require(isinstance(v, str) and len(v) <= 8192 and "\x00" not in v)
        _check_values(obj["fields"])
        history = obj["history"]
        require(isinstance(history, list) and history)
        seen = set()
        for entry in history:
            require(
                isinstance(entry, dict)
                and set(entry) == {"id", "at", "documents", "fields", "changed", "before"}
            )
            require(re.fullmatch("[a-f0-9]{32}", entry["id"]) and entry["id"] not in seen)
            seen.add(entry["id"])
            require(datetime.fromisoformat(entry["at"]).tzinfo is not None)
            require(type(entry["documents"]) is int and 0 < entry["documents"] <= MAX_DOCUMENTS)
            require(
                type(entry["fields"]) is int
                and entry["documents"] <= entry["fields"] <= 8 * entry["documents"]
            )
            require(
                isinstance(entry["changed"], list)
                and 0 < len(entry["changed"]) <= 8
                and len(set(entry["changed"])) == len(entry["changed"])
                and set(entry["changed"]) <= set(FIELDS)
            )
            _check_values(entry["before"])
        for index, entry in enumerate(history):
            after = history[index + 1]["before"] if index + 1 < len(history) else obj["fields"]
            require({f for f in FIELDS if after.get(f) != entry["before"].get(f)} == set(entry["changed"]))
        return obj
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise InputProblem(INVALID) from exc


def decisions(text, digest):
    if not text:
        return {}
    obj = json.loads(text)
    return obj["fields"] if obj["digest"] == digest else {}


def project_annotation(item, selected):
    """Overlay only the public fields used by older Studio readers."""
    for key, col in CORE.items():
        if key in selected:
            item[col] = selected[key]["value"]
    return item


def overlay(fields, provenance, conflicts, selected):
    """A cleared value stays empty. The native evidence remains independently accessible in Studio."""
    for k, d in selected.items():
        if d["value"]:
            fields[k] = d["value"]
        elif k in CORE:
            fields[k] = ""
        else:
            fields.pop(k, None)
        provenance[k] = "人工确认 · " + SOURCES[d["source"]]
        conflicts.pop(k, None)


def _norm(k, value):
    t = unicodedata.normalize("NFKC", str(value or "")).casefold()
    # Keep Latin word boundaries ("Now Here" and "Nowhere" are distinct).
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"(?<![a-z0-9]) | (?![a-z0-9])", "", t)
    if k == "doi":
        return re.sub(r"^(?:(?:https?://)?(?:dx\.)?doi\.org/|doi:)", "", t)
    if k in {"volume", "issue"}:
        return t.lstrip("0") if t.isdigit() else t
    if k == "author":
        t = re.sub(r"[;、]|(?<=[㐀-鿿]),(?=[㐀-鿿])", "、", t)
    if k in ("title", "venue", "journal_page_range"):
        t = t.translate(str.maketrans("“”‘’–—－", "\"\"''---"))
        t = re.sub(r"-{2,}", "-", t)
    return t


def _same(k, one, other):
    return _norm(k, one) == _norm(k, other)


def _ambiguous_authors(record):
    # A single "family, given" can look like several Chinese signatures.
    # Preserve the original spelling but require a human choice of boundaries.
    return bool(re.search(r"[㐀-鿿]{2,}\s*[,，]\s*[㐀-鿿]{2,}", record.get("author", "")))


def _page_warning(row, record):
    """A matching identifier cannot verify a continuation or a lone first page."""
    if "封" in record.get("journal_page_range", ""):
        return "刊页含封面位置。请对照原刊核实后单独选择，不能推算数字末页。"
    if any(
        re.search(r"[+,、]", unicodedata.normalize("NFKC", value or ""))
        for value in (record.get("journal_page_range"), row["current"].get("journal_page_range"),
                      row.get("suggested_page_range"))
    ):
        return "不连续刊页不参与批选。请对照原文核对续页后单独选择。"
    pages = record.get("journal_page_range")
    if pages and "-" not in pages and (row.get("pdf_page_count") or 0) > 1:
        return "书目只给出一个页码，可能只有起页。请对照原文核对末页后单独选择。"
    return ""


def _matches(rows, records):
    """Candidate generation by DOI or whole normalized title. Never match on filename alone."""
    index = defaultdict(list)
    for n, rec in enumerate(records, 1):
        index["record", _key(rec)].append(n)
        for k in ("doi", "title"):
            if rec.get(k):
                index[k, _norm(k, rec[k])].append(n)
    counts = Counter()
    total_pairs = 0
    for row in rows:
        if row["status"] == "unavailable":
            continue
        ids = set()
        for fingerprint in row.get("_links", ()):
            ids.update(index["record", fingerprint])
        for k in ("doi", "title"):
            for item in (row["current"], row["automatic"]):
                if k == "title" and row.get("filename_title"):
                    if item is row["automatic"] or k not in row["confirmed"]:
                        continue
                if item.get(k):
                    ids.update(index[k, _norm(k, item[k])])
        total_pairs += len(ids)
        require(len(ids) <= 50 and total_pairs <= 10000, "同名或重复书目过多，请去重后分批核对。")
        counts.update(ids)
        row["ids"] = sorted(ids)
    for row in rows:
        if "ids" not in row:
            continue
        cur = row["current"]
        ids = row.pop("ids")
        previous = row.pop("_links", ())
        row["status"] = "unmatched" if records else "manual"
        for n in ids:
            rec = records[n - 1]
            same = {k for k, v in rec.items() if v and _same(k, cur.get(k), v)}
            conflict = {k for k, v in rec.items() if cur.get(k) and k not in same}
            if (
                rec.get("journal_page_range")
                and row.get("suggested_page_range")
                and not _same("journal_page_range", rec["journal_page_range"], row["suggested_page_range"])
            ):
                conflict.add("journal_page_range")
            conflict.update(k for k in rec if k in row["conflicts"])
            conflict.update(k for k in rec if k in row["confirmed"] and k not in same)
            different = bool(conflict & {"title", "author", "doi", "year", "venue", "issue", "volume"})
            if (
                "journal_page_range" in conflict
                and "doi" not in same
                and (cur.get("journal_page_range") or rec.get("doi"))
            ):
                different = True
            if len(ids) > 1:
                reason = "同一文献对应多条书目，请逐项核对"
            elif counts[n] > 1:
                reason = "同一书目对应多份文件，请核对版次"
            elif different:
                reason = "作者、刊期或标识不一致，请核对是否为同一版本"
            elif "doi" in same:
                reason = ""
            elif {"title", "author", "year"} <= same:
                reason = ""
            elif {"title", "author", "venue", "issue"} <= same:
                reason = ""
            else:
                reason = "仅有部分线索相符，请人工辨认"
            row["status"] = "ambiguous" if reason else "matched"
            page_warning = _page_warning(row, rec)
            # A catalogue export can contain an online-first date instead of
            # the final year. Leave those fields individually selectable.
            imprint = row.get("imprint", {})
            review = {}
            if not imprint.get("year") and rec.get("year") in {
                imprint.get(k, {}).get("value", "")[:4] for k in ("online_date", "received_date")
            }:
                review["year"] = "书目年份与首发或收稿年相同，请单独核对正式刊年。"
            if (
                not imprint.get("issue")
                and rec.get("issue")
                and imprint.get("total_issue")
                and _same("issue", rec["issue"], imprint["total_issue"]["value"])
            ):
                review["issue"] = "书目期号与总期相同，请单独核对当期期号。"
            safe = (
                []
                if reason
                else [
                    k
                    for k in rec
                    if k not in conflict
                    and k not in row["confirmed"]
                    and k not in review
                    and not (k == "journal_page_range" and page_warning)
                    and not (k == "author" and _ambiguous_authors(rec))
                    and not (k == "title" and row.get("filename_title"))
                ]
            )
            basis = reason or ("DOI 一致" if "doi" in same else "题名、署名和刊期相符")
            if _key(rec) in previous:
                basis = "曾采用这条书目 · " + basis
            row["matches"].append(
                dict(
                    id=n,
                    fields=rec,
                    safe=safe,
                    conflicts=sorted(conflict),
                    reason=basis,
                    page_warning=page_warning,
                    author_ambiguous=_ambiguous_authors(rec),
                    **({"date_review": review} if review else {}),
                )
            )
    return len(records) - len(counts)


def _pdf(rel):
    from .evidence_resolver import relative

    require(isinstance(rel, str) and rel.lower().endswith(".pdf"), "请选择已同步的理论文献 PDF。")
    return relative(rel)


def _paths(paths):
    require(
        isinstance(paths, list) and 0 < len(paths) <= MAX_DOCUMENTS,
        "请至少选择一篇文献，每批最多 5,000 篇。",
    )
    result = [_pdf(r) for r in paths]
    require(len(result) == len(set(result)), "有重复的文献，请重新选择。")
    return result


def _row(cat, rel):
    from . import journal_index
    from .research.legacy_bibliography import legacy_ris_fields

    d = cat.resolve(rel)
    db = cat.s.db
    raw = db.get_annotation("theory", rel, raw=True)
    state_text = db.bibliography_state(rel)
    state = validate_state(state_text) if state_text else {}
    digest = d["source_version"]
    require(not state or state["digest"] == digest, STALE)
    info = cat.raw_info(rel)
    origin = state.get("origin") or {"title": info["title"], "author": info["author"]}
    fields = dict(
        title=raw["title"] or origin["title"],
        author=raw["author_or_role"] or origin["author"],
        year=raw["year_or_date"],
        **legacy_ris_fields(raw["note"]),
    )
    provenance = {k: "工作台已有值" for k, v in fields.items() if v}
    imprint = {}
    conflicts = journal_index.enrich(cat, d, raw, fields, provenance, probe_pdf_pages=False, imprint=imprint)
    if raw["year_or_date"] and not fields.get("year") and not db.automatic_journal_annotation(rel):
        conflicts.setdefault("year", [raw["year_or_date"]])
    automatic = {k: fields.get(k, "") for k in FIELDS}
    selected = state.get("fields", {})
    current = automatic.copy()
    filename_title = provenance.get("title") == journal_index.FILENAME_TITLE
    overlay(current, provenance, conflicts, selected)
    row = dict(
        relative_path=rel,
        revision=d["revision"],
        current=current,
        automatic=automatic,
        confirmed={k: dict(value=v["value"], source=SOURCES[v["source"]]) for k, v in selected.items()},
        **({"imprint": imprint} if imprint else {}),
        conflicts=conflicts,
        provenance=provenance,
        matches=[],
        status="manual",
        suggested_page_range=fields.get("suggested_page_range", ""),
        pdf_page_count=d["page_count"],
        filename_title=filename_title,
    )
    token = _key([row, state_text, cat.layout(d)])
    row["_links"] = {v["record"] for v in selected.values() if "record" in v}
    return row, token, state, origin


def _previous(engine):
    """Only offer complete, undoable batches. Never undo a subset after a move or deletion."""
    result = []
    with engine.studio_store._lock:
        rows = engine.studio_store._conn.execute(
            "SELECT relative_path,bibliography_json FROM doc_annotations "
            "WHERE kb='theory' AND project='' AND bibliography_json<>''"
        ).fetchall()
    for path, raw in rows:
        if path.startswith(".paper-rag-history/"):
            continue
        state = validate_state(raw)
        entry = state["history"][-1]
        result.append((entry["at"], entry["id"], path, entry))
    if not result:
        return None, []
    _, last, _, info = max(result)
    members = [(path, x) for _, key, path, x in result if key == last]
    if len(members) != info["documents"] or sum(len(x["changed"]) for _, x in members) != info["fields"]:
        return None, []
    return dict(id=last, count=len(members), fields=info["fields"], at=info["at"]), [p for p, _ in members]


@dataclass
class Preview:
    expires: float
    binding: str
    source: str
    rows: dict
    tokens: dict
    topic: str | None


def _selection(row, choices, source, saved):
    require(
        isinstance(choices, dict) and choices and choices.keys() <= set(FIELDS),
        "请选择需要核对的书目字段。",
    )
    after = saved.copy()
    changed = {}
    record_id = None
    for field, cmd in choices.items():
        require(isinstance(cmd, dict) and set(cmd) <= {"mode", "value", "id"}, "请核对修改方式。")
        mode = cmd.get("mode")
        if mode == "reset":
            require(field in saved, "该字段没有人工决定可恢复。")
            del after[field]
            changed[field] = row["automatic"][field]
            continue
        via = mode
        extra = {}
        if mode in ("external", "safe"):
            number = cmd.get("id")
            require(
                type(number) is int and (record_id is None or record_id == number),
                "每篇文献请只选一条书目。",
            )
            record_id = number
            match = next((m for m in row["matches"] if m["id"] == number), None)
            require(match and field in match["fields"], "书目候选已变化，请重新选择。")
            if mode == "safe" and field == "journal_page_range":
                warning = _page_warning(row, match["fields"])
                require(not warning, warning)
            require(mode != "safe" or field in match["safe"], "有冲突或已经确认的字段需要单独核对。")
            value, via = match["fields"][field], source
            # Batch confirmation of equivalent spellings preserves local wording.
            if mode == "safe" and row["current"].get(field):
                value = row["current"][field]
            extra = {"record": _key(match["fields"])}
        elif mode == "manual":
            value = cmd.get("value")
        elif mode == "clear":
            value = ""
        elif mode == "current":
            value = row["current"].get(field, "")
            if field in saved:
                continue
        elif mode == "suggested" and field == "journal_page_range":
            value = row["suggested_page_range"]
        else:
            raise InputProblem("核对方式无效，请重新选择。")
        value = formats.validate_field(field, value)
        require(value or mode == "clear", "请填写内容或选择「确认留空」。")
        if value and field in ("title", "author", "venue"):
            require(
                not is_placeholder(value) or value.isdecimal(), "请用实际的题名、署名或刊名替换模板文字。"
            )
        choice = dict(value=value, source=via, **extra)
        if saved.get(field) != choice:
            after[field] = choice
            changed[field] = value
    return after, changed


def _persist(engine, db, rel, digest, state, auto):
    """The journal transaction spans the decision row and the title's search tokens."""
    raw = _encoded(state) if state["history"] else ""
    if raw:
        validate_state(raw)
    from .studio_db import _automatic_stamp

    db.execute(
        """INSERT INTO journal_studio.doc_annotations(kb,project,relative_path,updated_at,bibliography_json,metadata_auto)
           VALUES ('theory','',?,'',?,?) ON CONFLICT(kb,project,relative_path)
           DO UPDATE SET bibliography_json=excluded.bibliography_json""",
        (rel, raw, _automatic_stamp("", "", "")),
    )
    if not raw:
        # Remove only a still untouched placeholder created for a first decision.
        db.execute(
            """DELETE FROM journal_studio.doc_annotations WHERE kb='theory' AND project='' AND relative_path=?
               AND metadata_auto=? AND updated_at='' AND metadata_probed=0 AND title=''
               AND year_or_date='' AND author_or_role='' AND note='' AND reading_note=''
               AND tags_json='[]' AND reading_position_json='' AND page_ocr_json='' AND material_kind=''
               AND read_status='unread' AND clean_status='raw' AND ai_summary=''
               AND ai_summary_model='' AND ai_summary_updated_at=''""",
            (rel, _automatic_stamp("", "", "")),
        )
    record = db.execute(
        "SELECT * FROM documents WHERE relative_path=? AND project='' AND file_hash=? AND native_layout=1",
        (rel, digest),
    ).fetchone()
    require(record is not None, STALE)
    heading = {**auto, **{k: v["value"] for k, v in state["fields"].items()}}
    engine.theory_store.update_journal_heading(
        record, title=heading["title"] or Path(rel).stem, author=heading.get("author", "")
    )


class Bibliographies:
    """Short-lived previews bound to this running app and library, not to an assistant."""

    def __init__(self):
        self._previews = {}
        self._lock = threading.RLock()

    def clear(self):
        with self._lock:
            self._previews.clear()

    @staticmethod
    def _scope(cat, topic):
        return [
            p
            for p in cat.names(topic=topic if topic != "__root__" else None)
            if p.lower().endswith(".pdf") and (topic != "__root__" or "/" not in p)
        ]

    def _preview(self, engine, cat, body):
        from .evidence_resolver import relative

        name, payload = body.get("filename"), body.get("content_base64")
        records = []
        source = ""
        if name is not None or payload is not None:
            require(
                isinstance(name, str)
                and name
                and isinstance(payload, str)
                and len(payload) <= 4 * ((formats.MAX_BYTES + 2) // 3),
                "请选择不超过 8 MiB 的书目文件。",
            )
            try:
                raw = base64.b64decode(payload, validate=True)
            except ValueError as e:
                raise InputProblem("未读到完整的书目，请重新选择文件。") from e
            records = formats.parse_bibliography(name, raw)
            ext = name.rsplit(".", 1)[-1].lower()
            source = "ris" if ext in ("ris", "txt") else "bibtex" if ext in ("bib", "bibtex") else "csl"
        topic = body.get("topic") or ""
        require(isinstance(topic, str), "请核对理论子库。")
        if topic and topic != "__root__":
            topic = relative(topic)
        if "relative_paths" in body:
            rels = _paths(body["relative_paths"])
            require(not topic, "逐篇核对时请勿同时选择子库。")
        else:
            rels = self._scope(cat, topic)
        require(len(rels) <= MAX_DOCUMENTS, "请按理论子库分批核对，每次最多 5,000 篇。")
        rows, tokens = [], {}
        for rel in rels:
            try:
                r, tokens[rel], _, _ = _row(cat, _pdf(rel))
            except (InputProblem, OSError, ValueError):
                r = dict(
                    relative_path=rel,
                    status="unavailable",
                    current={},
                    automatic={},
                    matches=[],
                    confirmed={},
                    conflicts={},
                    provenance={},
                    error="原件或索引需要更新。请重新同步并核对。",
                )
            rows.append(r)
        cat.validate(only=set(tokens))
        unmatched = _matches(rows, records)
        last, members = _previous(engine)
        if not set(members) <= tokens.keys():
            last = None
        size = 0
        for row in rows:
            size += len(_encoded(row).encode())
            require(size < 32 * 1024 * 1024, "返回的书目过多，请按子库分批核对。")
        key = secrets.token_hex(24)
        while len(self._previews) >= MAX_PREVIEWS:
            del self._previews[next(iter(self._previews))]
        self._previews[key] = Preview(
            time.monotonic() + TTL,
            cat.s.binding,
            source,
            {r["relative_path"]: r for r in rows},
            tokens,
            None if "relative_paths" in body else topic,
        )
        return dict(
            ok=True,
            preview_id=key,
            rows=rows,
            record_count=len(records),
            unmatched_count=unmatched,
            last_batch=last,
        )

    @staticmethod
    def _validated(cat, rel, preview):
        require(rel in preview.tokens, STALE)
        row, token, state, origin = _row(cat, rel)
        require(token == preview.tokens[rel], STALE)
        return state, origin

    def _changes(self, cat, body, preview):
        changes = body.get("changes")
        require(isinstance(changes, list) and 0 < len(changes) <= MAX_DOCUMENTS, "请选择要修改的字段。")
        seen, updated = set(), {}
        for item in changes:
            require(
                isinstance(item, dict) and set(item) == {"relative_path", "fields"},
                "请检查所选文献和字段。",
            )
            rel = _pdf(item["relative_path"])
            require(rel not in seen, "请不要重复提交同一文献。")
            seen.add(rel)
            state, origin = self._validated(cat, rel, preview)
            row = preview.rows[rel]
            prior = state.get("fields", {})
            after, diff = _selection(row, item["fields"], preview.source, prior)
            if diff:
                updated[rel] = (
                    state
                    or {
                        "v": 1,
                        "digest": cat.inspect(rel)["source_version"],
                        "fields": {},
                        "history": [],
                        "origin": origin,
                    },
                    after,
                    diff,
                    row,
                )
        # Safe selection depends on uniqueness across the entire preview.
        # A different document may now carry the same title or DOI.
        if any(c["mode"] == "safe" for item in changes for c in item["fields"].values()):
            if preview.topic is not None:
                require(set(self._scope(cat, preview.topic)) == set(preview.rows), STALE)
            for rel in preview.tokens.keys() - seen:
                self._validated(cat, rel, preview)
            for rel in preview.rows.keys() - preview.tokens.keys():
                try:
                    cat.resolve(rel)
                except (InputProblem, OSError, ValueError):
                    continue
                raise InputProblem(STALE)
        require(updated, "所选字段已经核对过，没有需要保存的更改。")
        return updated

    def _apply(self, engine, cat, body, preview, *, planning):
        from contextlib import nullcontext

        require(planning or body.get("confirmed") is True, "请先核对修改范围，再确认写入。")
        batch = secrets.token_hex(16)
        stamp = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        tx = nullcontext() if planning else engine.theory_store.journal_update(engine.studio_store)
        with tx as db:
            updated = self._changes(cat, body, preview)
            docs, n = len(updated), sum(len(v[2]) for v in updated.values())
            if planning:
                cat.validate()
                return dict(
                    ok=True,
                    documents=docs,
                    fields=n,
                    changes=[dict(relative_path=p, fields=x[2]) for p, x in updated.items()],
                )
            for rel, (state, after, diff, row) in updated.items():
                state["history"].append(
                    dict(
                        id=batch,
                        at=stamp,
                        documents=docs,
                        fields=n,
                        before=state["fields"],
                        changed=sorted(diff),
                    )
                )
                state["fields"] = after
                _persist(engine, db, rel, state["digest"], state, row["automatic"])
            cat.validate()
            cat.s.ensure()
        return dict(ok=True, batch_id=batch, documents=docs, fields=n)

    def _undo(self, engine, cat, body):
        require(body.get("confirmed") is True, "请先确认要撤销的批次。")
        with engine.theory_store.journal_update(engine.studio_store) as db:
            last, rels = _previous(engine)
            require(
                last and last["id"] == body.get("batch_id"),
                "当前无法撤销这批修改。请刷新并检查原件和最近一批记录。",
            )
            for rel in rels:
                row, _, state, _ = _row(cat, _pdf(rel))
                action = state["history"].pop()
                state["fields"] = action["before"]
                _persist(engine, db, rel, state["digest"], state, row["automatic"])
            cat.validate()
            cat.s.ensure()
        self.clear()
        return dict(ok=True, batch_id=last["id"], documents=len(rels), fields=last["fields"])

    def _export(self, cat, body, preview):
        records = []
        paths = _paths(body.get("relative_paths"))
        fmt = body.get("format")
        only = body.get("confirmed_only", False)
        require(type(only) is bool and fmt in ("csv", "csl", "ris", "bibtex"), "请核对导出格式和勾选项。")
        for path in paths:
            state, _ = self._validated(cat, path, preview)
            fields = (
                {k: v["value"] for k, v in state.get("fields", {}).items()}
                if only
                else preview.rows[path]["current"]
            )
            if preview.rows[path].get("filename_title") and "title" not in state.get("fields", {}):
                # A display fallback may contain a private folder convention.
                fields = {k: v for k, v in fields.items() if k != "title"}
            if fields.get("title") or fields.get("doi"):
                records.append(fields)
        require(records, "所选文献没有可导出的题名或 DOI，请先核对。")
        data = formats.export_bibliography(records, fmt)
        cat.validate()
        ext = {"csv": "csv", "csl": "json", "ris": "ris", "bibtex": "bib"}[fmt]
        return dict(
            ok=True,
            count=len(records),
            skipped=len(paths) - len(records),
            filename=f"PaperRAG-题录.{ext}",
            content_base64=base64.b64encode(data).decode(),
        )

    def run(self, engine, action, body):
        from .research.catalog import theory_catalog

        require(body.get("kb") == "theory" and not body.get("project"), "题录核对仅适用于理论文献库。")
        # The local thread lock alone cannot exclude a detached MCP/CLI
        # rebuild. A stale title snapshot must not undo a later human choice.
        writing = action in ("apply", "undo")
        guard = (sync_locks.mutation_lock(engine.config, "theory", engine._theory_sync_lock)
                 if writing else engine._theory_sync_lock)
        with self._lock, guard as owns:
            require(not writing or owns, sync_locks.MUTATION_BUSY)
            self._previews = {k: v for k, v in self._previews.items() if v.expires > time.monotonic()}
            key = body.get("preview_id")
            require(key is None or isinstance(key, str), "请刷新题录预览。")
            if action == "close":
                self._previews.pop(key, None)
                return {"ok": True}
            cat = theory_catalog(engine)
            cat.s.ensure()
            if action == "preview":
                result = self._preview(engine, cat, body)
            elif action == "undo":
                return self._undo(engine, cat, body)
            else:
                preview = self._previews.get(key)
                require(
                    preview and preview.binding == cat.s.binding, "预览已过期或资料库已切换，请重新预览。"
                )
                if action in ("plan", "apply"):
                    result = self._apply(engine, cat, body, preview, planning=action == "plan")
                    if action == "apply":
                        self._previews.pop(key, None)
                        return result
                elif action == "export":
                    result = self._export(cat, body, preview)
                else:
                    raise InputProblem("无法识别题录操作。请刷新后重试。")
            cat.s.ensure()
            return result
