"""Versioned paper records. Machine submissions and author decisions are separate."""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone

from paper_rag.evidence_store import Records, check, encode, fingerprint, string
from paper_rag.research.verification import QuoteSnapshot, verify
from . import collaboration as collab

TABLES = ("research_notebooks", "research_entries")
SCHEMA = """
CREATE TABLE IF NOT EXISTS research_notebooks(
    space_id TEXT NOT NULL REFERENCES evidence_spaces(id) ON DELETE CASCADE,
    id TEXT NOT NULL, title TEXT NOT NULL, question TEXT NOT NULL,
    works TEXT NOT NULL, created TEXT NOT NULL, PRIMARY KEY(space_id,id));
CREATE TABLE IF NOT EXISTS research_entries(
    space_id TEXT NOT NULL, book TEXT NOT NULL, id TEXT NOT NULL,
    request_id TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL,
    parent TEXT, stamp TEXT NOT NULL, actor TEXT NOT NULL, digest TEXT NOT NULL,
    PRIMARY KEY(space_id,book,id), UNIQUE(space_id,book,request_id),
    FOREIGN KEY(space_id,book) REFERENCES research_notebooks(space_id,id) ON DELETE CASCADE,
    FOREIGN KEY(space_id,book,parent) REFERENCES research_entries(space_id,book,id) ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS research_parent ON research_entries(space_id,book,parent);
"""
KINDS = ("paraphrase", "fact", "claim", "counter", "checkpoint", "entity_rule", "mapping")
DECISIONS = ("accepted", "rejected", "deferred", "withdrawn")
ERROR = "记录或授权已改变。请刷新后核对，原决定仍保留。"


def now():
    return datetime.now(timezone.utc).isoformat()


def _identifier(value):
    check(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value), ERROR)
    return value


def payload(data, *, imported=False, saved=False):
    check(
        isinstance(data, dict)
        and set(data)
        <= ({"origin", "leads"} if imported else set()) | ({"selection_keys"} if saved else set()) | {
            "evidence", "topic_id", "note_id", "excerpt",
            "title",
            "statement",
            "scope_limit",
            "references",
            "work",
            "next_step",
            "stage",
            "manuscript",
            "paragraph",
            "deliveries",
        },
        "请检查研究条目的字段。",
    )
    deliveries = data.get("deliveries", [])
    check(isinstance(deliveries, list) and len(deliveries) <= 100, ERROR)
    for uid in deliveries:
        _identifier(uid)
    extra = {}
    if data.get("evidence"):
        extra["evidence"] = collab.links(data["evidence"])
    if "selection_keys" in data:
        keys = data["selection_keys"]
        check(isinstance(keys, list) and len(keys) == len(extra.get("evidence", []))
              and all(isinstance(k, str) and re.fullmatch("[0-9a-f]{64}", k) for k in keys), ERROR)
        extra["selection_keys"] = keys
    if data.get("topic_id"):
        extra["topic_id"] = _identifier(data["topic_id"])
    for key, limit in (("note_id", 80), ("excerpt", 3000)):
        if data.get(key):
            extra[key] = string(data[key], limit)
    if imported:
        origin = data.get("origin")
        check(isinstance(origin, dict) and {"batch", "file", "line", "row"} <= set(origin) <= {
            "batch", "file", "line", "row", "locations", "word_paragraph", "topic", "table",
            "chapter", "note_text", "note_kind"}, ERROR)
        _identifier(origin["batch"])
        check(isinstance(origin.get("locations", []), list)
              and all(isinstance(x, dict) for x in origin.get("locations", [])), ERROR)
        string(origin["file"], 255, required=True)
        check(type(origin["line"]) is int and origin["line"] > 0, ERROR)
        check(re.fullmatch("[a-f0-9]{64}", origin["row"]), ERROR)
        leads = data.get("leads", [])
        check(isinstance(leads, list) and all(isinstance(x, dict) for x in leads), ERROR)
        extra.update(origin=origin, leads=leads)
    refs = data.get("references", [])
    check(isinstance(refs, list) and len(refs) + len(extra.get("evidence", [])) <= 20, "每条判断最多关联 20 处原句。")
    for ref in refs:
        check(
            isinstance(ref, dict)
            and set(ref)
            <= {
                "quote",
                "relative_path",
                "kb",
                "revision",
                "proof",
                "edition",
                "segment_id",
                "speaker_hint",
                "page",
                "location",
                "role",
                "source_version",
                "selection",
            }
            and ref.get("kb") in ("theory", "primary")
            and ref.get("edition") in ("original", "confirmed")
            and ref.get("role", "待核") in ("支持", "反例", "限定", "待核", "背景", "可并存"),
            "请附实际来源、稿次、原句与证据用途。",
        )
        for k in ("relative_path", "quote", "revision", "proof"):
            string(ref.get(k), 4000, required=True)
    check(len(encode(data)) <= 24000, "请将研究记录拆为较短的几项。")
    return dict(
        **extra,
        title=string(data.get("title"), 180, required=True),
        statement=string(data.get("statement"), 3000, required=True),
        references=refs,
        deliveries=sorted(set(deliveries)),
        work=string(data.get("work", ""), 160),
        scope_limit=string(data.get("scope_limit", ""), 800),
        next_step=string(data.get("next_step", ""), 800),
        stage=string(data.get("stage", ""), 80),
        manuscript=string(data.get("manuscript", ""), 80),
        paragraph=string(data.get("paragraph", ""), 120),
    )


def expand_links(data):
    data["references"] = [dict(ref) for ref in data["references"]]
    keys = data.pop("selection_keys", [])
    for i, x in enumerate(data.pop("evidence", [])):
        ref = dict(evidence_id=x["id"], role=x["role"])
        if keys:
            ref["selection_key"] = keys[i]
        data["references"].append(ref)
    return data


def _citation_request(ref, saved):
    """Only persisted v1 quotations with complete proof can be rebound."""
    request = {k: v for k, v in ref.items() if k not in ("role", "linked_id", "selection_key")}
    if (saved and re.fullmatch(r"[0-9a-f]{64}", request.get("revision", ""))
            and re.fullmatch(r"[0-9a-f]{64}", request.get("proof", ""))
            and request.get("edition") in ("original", "confirmed")):
        # The proof binds source digest, publication, selection and any manual
        # page proof. Never relax revision checks on incoming submissions.
        request.pop("revision")
    return request


def _verify_batch(scope, kb, requests):
    """Use the ordinary verifier, including its page and selection checks."""
    try:
        page = verify(scope.catalog(kb), requests, max_bytes=60000)
    except (ValueError, OSError, IndexError, KeyError):
        if len(requests) == 1:
            yield dict(verified=False, status="unavailable")
            return
        # A bad record must not invalidate its neighbours.
        middle = len(requests) // 2
        yield from _verify_batch(scope, kb, requests[:middle])
        yield from _verify_batch(scope, kb, requests[middle:])
        return
    yield from page["results"]
    # A large diagnostic can exceed the byte budget even below 50 quotes.
    if page["next_cursor"]:
        yield from _verify_batch(scope, kb, requests[len(page["results"]):])


def _recheck_rows(scope, rows, *, saved, book):
    """Share exact checks within a single read. Keep every use and role distinct."""
    groups = {}
    files = QuoteSnapshot()
    resolver = collab.resolver_for(scope)
    existing = {}
    linked = {}
    if book is not None and rows:
        check(scope is book.scope, ERROR)
        with book.store._lock:
            rec = collab.records(book)
    for row in rows:
        row["issues"] = []
        for n, ref in enumerate(row["references"], 1):
            # Keep only small projected fields. Do not hold every parsed
            # document or all of its PDF pages in memory until the last row.
            if len(resolver.sources) >= 8:
                for source in resolver.sources.values():
                    files.track(scope, source.kb, source.rel)
                resolver.verify()
                resolver.sources.clear()
            try:
                if "evidence_id" in ref:
                    check(book is not None, ERROR)
                    key = ref["evidence_id"], ref.get("selection_key")
                    if key not in existing:
                        with book.store._lock:
                            item, info = collab.resolve_existing(rec, resolver, ref)
                        detail = {}
                        collab.existing_detail(detail, item, info)
                        if info.get("draft_basis"):
                            detail["source_tier"] = "working_draft"
                        existing[key] = detail
                    ref.update(existing[key])
                    if ref.get("source_tier") == "working_draft":
                        row["issues"].append(dict(number=n, reason="working_draft"))
                    continue
                if ref.get("linked_id") and book is not None:
                    uid = ref["linked_id"]
                    if uid not in linked:
                        with book.store._lock:
                            linked[uid] = collab.selection_key(rec.item(uid))
                    check(linked[uid] == ref["selection_key"], ERROR)
                request = _citation_request(ref, saved)
                # Different editions, speaker hints, selections and proofs
                # must never share an outcome just because the words match.
                by_source = groups.setdefault((request["kb"], request["relative_path"]), {})
                _, uses = by_source.setdefault(encode(request), (request, []))
                uses.append((row, n, ref))
            except (ValueError, OSError, IndexError, KeyError):
                row["issues"].append(dict(number=n, reason="unavailable"))

    for (kb, rel), group in groups.items():
        files.track(scope, kb, rel)
        checks = list(group.values())
        for start in range(0, len(checks), 50):
            batch = checks[start:start + 50]
            outcomes = _verify_batch(scope, kb, [request for request, _ in batch])
            for (_, uses), item in zip(batch, outcomes, strict=True):
                for row, n, ref in uses:
                    if not item["verified"]:
                        row["issues"].append(dict(number=n, reason=item.get("evidence_status", item["status"])))
                    elif saved and ref["revision"] != item["revision"]:
                        # Project only. Keep the original row, proof, approval
                        # history and retry digest intact.
                        row.setdefault("revision_links", []).append(dict(
                            number=n, previous_revision=ref["revision"], revision=item["revision"],
                            basis="原件、稿本及原句选区复核一致",
                        ))
                        ref["revision"] = item["revision"]
    resolver.verify()
    # A later batch can outlast a source replacement. Check the same paths
    # again, including a scan's PDF or a snapshot's HTML, without walking
    # either library or carrying files into the next request.
    for (kb, rel), stamp in files.files.items():
        check(files._stamp(scope, kb, rel) == stamp, ERROR)
    for row in rows:
        row["issues"].sort(key=lambda issue: issue["number"])
        if "revision_links" in row:
            row["revision_links"].sort(key=lambda link: link["number"])


def recheck(scope, data, *, saved=False, book=None):
    # Callers may persist data directly after this check. Do not add transient
    # fields to the stored payload or change the retry digest.
    row = dict(references=data["references"])
    _recheck_rows(scope, [row], saved=saved, book=book)
    if "revision_links" in row:
        data["revision_links"] = row["revision_links"]
    return row["issues"]


def import_batches(entries):
    result = {}
    linked = {e.get("supersedes") for e in entries.values()}
    for e in entries.values():
        if e.get("origin"):
            batch = e["origin"]["batch"]
            info = result.setdefault(batch, dict(batch=batch, stamp=e["stamp"], count=0, protected=0))
            info["count"] += 1
            if e["history"] or e["id"] in linked:
                info["protected"] += 1
    return list(reversed(result.values()))


def _compatible(kind, prior, work):
    # Progress updates and identity instructions cannot stand in for evidence.
    separate = {"checkpoint", "entity_rule"}
    if prior.get("work") and prior["work"]!=work:
        return False
    return kind == prior["kind"] or not ({kind,prior["kind"]} & separate)


def _neighborhood(db, sid, book, uid):
    """The target, its predecessor, competing replacements and their decisions.

    Acceptance needs to see a sibling which has already superseded the same
    predecessor. A later withdrawal can restore visibility. Replay *all*
    decisions for these rows in ledger order, just like a full projection.
    """
    args = sid, book
    row = db.execute(
        """SELECT parent FROM research_entries WHERE space_id=? AND book=? AND id=?
           AND kind NOT IN ('delivery','decision')""", (*args, _identifier(uid))
    ).fetchone()
    if not row:
        return ()
    # Keep the two anchors as the outer loop. Otherwise SQLite may scan all
    # notebook payloads in key order instead of using the parent index.
    anchors = uid, row["parent"]
    return db.execute(
        """WITH anchors(id) AS (SELECT ? UNION SELECT ?),
           related(id) AS (
               SELECT id FROM anchors
               UNION
               SELECT e.id FROM anchors a CROSS JOIN research_entries e
               WHERE e.space_id=? AND e.book=? AND e.parent=a.id AND e.kind!='decision'
           ), selected(id) AS (
               SELECT id FROM related
               UNION ALL
               SELECT id FROM research_entries WHERE space_id=? AND book=?
                   AND parent IN (SELECT id FROM related) AND kind='decision'
           )
           SELECT * FROM research_entries WHERE space_id=? AND book=?
               AND id IN (SELECT id FROM selected) ORDER BY rowid""",
        (*anchors, *args, *args, *args),
    )


def current(db, sid, book, *, focus=None):
    result = {}
    rows = _neighborhood(db, sid, book, focus) if focus is not None else db.execute(
        """SELECT * FROM research_entries WHERE space_id=? AND book=?
           AND kind!='delivery' ORDER BY rowid""", (sid, book)
    )
    for r in rows:
        data = json.loads(r["payload"])
        if r["kind"] == "decision":
            target = result[r["parent"]]
            if data["decision"] == "accepted":
                collab.apply_changes(target, data.get("edits", {}))
                if "linked" in data:
                    check(len(data["linked"]) == len(target["references"]), ERROR)
                    for ref, link in zip(target["references"], data["linked"]):
                        if "evidence_id" in ref:
                            check(ref["evidence_id"] == link["id"], ERROR)
                            ref["selection_key"] = link["key"]
                        else:
                            ref["linked_id"] = link["id"]
                            ref["selection_key"] = link["key"]
            target["decision"] = data["decision"]
            target["reason"] = data["reason"]
            target["decision_id"] = r["id"]
            target["history"].append(dict(data, stamp=r["stamp"], id=r["id"]))
        else:
            result[r["id"]] = dict(
                id=r["id"],
                kind=r["kind"],
                stamp=r["stamp"],
                decision="ai_proposed",
                reason="",
                decision_id="",
                history=[],
                supersedes=r["parent"],
                **expand_links(data),
            )
    for entry in result.values():
        old = result.get(entry["supersedes"])
        if old and not _compatible(entry["kind"], old,entry.get("work")):
            # Preserve the old audit trail without silently hiding a judgment.
            entry["replacement_blocked"] = True
        elif old and entry["decision"] == "accepted":
            old["replaced_by"] = entry["id"]
    return result


class Notebook:
    def __init__(self, scope, identity, book):
        self.scope = scope
        self.store = scope.db
        self.identity = dict(identity)
        self.book = _identifier(book)
        self.sid = identity["space_id"]
        self.db = self.store._conn
        with self.store._lock:
            self.validate()

    def validate(self):
        self.scope.ensure()
        check(self.scope.project == self.identity.get("project"), ERROR)
        Records(self.db, self.scope.engine.config, self.identity)
        row = self.db.execute(
            "SELECT * FROM research_notebooks WHERE space_id=? AND id=?", (self.sid, self.book)
        ).fetchone()
        check(row, ERROR)
        return dict(
            id=row["id"], title=row["title"], question=row["question"], works=json.loads(row["works"])
        )

    @staticmethod
    def create(rec, body):
        check(rec.project, ERROR)
        uid = uuid.uuid4().hex
        works = body.get("works", [])
        check(isinstance(works, list) and len(works) <= 30, "每个研究本最多登记 30 份配套稿件。")
        rec.db.execute(
            "INSERT INTO research_notebooks VALUES(?,?,?,?,?,?)",
            (
                rec.sid,
                uid,
                string(body.get("title"), 160, required=True),
                string(body.get("question", ""), 1600),
                encode(list(dict.fromkeys(string(t, 160, required=True) for t in works))),
                now(),
            ),
        )
        return {"id": uid}

    def _view(self, entries, include_rejected, *, studio=False, internal=False):
        values = []
        for x in reversed(entries.values()):
            if not studio:
                if x["kind"] == "entity_rule" or (x.get("origin") and x["decision"] != "accepted"):
                    continue
                if (
                    x["decision"] in ("rejected", "withdrawn") or x.get("replaced_by")
                ) and not include_rejected:
                    continue
                x.pop("history")
                x.pop("reason")
            values.append(x)
        _recheck_rows(self.scope, values, saved=True, book=self)
        for x in values:
            if not studio:
                for issue in x["issues"]:
                    ref = x["references"][issue["number"] - 1]
                    ref.pop("linked_id", None)
                    ref.pop("evidence_id", None)
                    ref.pop("quote", None)
            if not (studio or internal):
                if x.get("leads"):
                    x["historical_lead_count"]=len(x["leads"])
                for field in ("origin", "leads", "original", "excerpt"):
                    x.pop(field, None)
            x["state"] = (
                "needs_recheck"
                if x["issues"]
                else "superseded"
                if x.get("replaced_by")
                else x["decision"]
            )
        return values

    def detail(self, uid, include_rejected=False):
        with self.store._lock:
            info = self.validate()
            version = self._read_version()
            rows = {}
            if uid is not None:
                local = current(self.db, self.sid, self.book, focus=uid)
                if uid in local:
                    rows[uid] = local[uid]
        values = self._view(rows, include_rejected)
        self._finish_read(version)
        return dict(notebook=info, entries=values)

    def _read_version(self):
        # Same-connection writes and changes from another process, including
        # withdrawn approvals, publications, scan proofs and moved selections.
        return self.db.total_changes, self.db.execute("PRAGMA data_version").fetchone()[0]

    def _finish_read(self, version):
        with self.store._lock:
            self.scope.ensure()
            check(version == self._read_version(), "读取期间本机记录有变化。请重新读取研究本。")

    def brief(self, include_rejected=False, studio=False, *, internal=False):
        with self.store._lock:
            book = self.validate()
            version = self._read_version()
            entries = current(self.db, self.sid, self.book)
            covered = {ref for x in entries.values() for ref in x["deliveries"]}
            recent = []
            delivery_count = remaining_count = 0
            for (uid,) in self.db.execute(
                """SELECT id FROM research_entries WHERE space_id=? AND book=?
                   AND kind='delivery' ORDER BY rowid DESC""", (self.sid, self.book)
            ):
                delivery_count += 1
                if uid not in covered:
                    remaining_count += 1
                    if len(recent) < 6:
                        recent.append(uid)
            # A delivery can contain hundreds of coordinates. Fetch only
            # the six visible receipts, even when the notebook is very old.
            pending = [
                dict(id=uid, **json.loads(data))
                for uid, data in self.db.execute(
                    """SELECT id,payload FROM research_entries WHERE space_id=? AND book=?
                       AND id IN (SELECT value FROM json_each(?)) ORDER BY rowid DESC""",
                    (self.sid, self.book, encode(recent)),
                )
            ]
        values = self._view(entries, include_rejected, studio=studio, internal=internal)
        additions = {}
        if studio:
            page = collab.evidence_page(self, "quotes", studio=True)
            additions.update(evidence=page["evidence"], topics=page["topics"], evidence_total=page["total"],
                             evidence_cursor=page["next_cursor"],
                             batches=import_batches(entries))
        result = dict(
            **additions,
            notebook=book,
            entries=values,
            delivery_count=delivery_count,
            last_read=pending,
            received_count=len(covered),
            remaining_count=remaining_count,
            open_gaps=len(
                self.store.list_gaps(kb="primary", project=self.scope.project, status="open")
            ),
        )
        self._finish_read(version)
        return result

    def _write(self, kind, data, request_id, actor, parent=None):
        check(
            isinstance(request_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,96}", request_id),
            "请使用稳定的请求编号，重试时沿用原编号。",
        )
        digest = fingerprint([kind, data, parent, actor])
        with self.store._lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.validate()
            args = (self.sid, self.book)
            old = self.db.execute(
                "SELECT id,digest,payload FROM research_entries WHERE space_id=? AND book=? AND request_id=?",
                (*args, request_id),
            ).fetchone()
            if old:
                if kind == "decision":
                    prior = json.loads(old["payload"])
                    prior.pop("linked", None)
                    check(prior == data, ERROR)
                    data = json.loads(old["payload"])
                    digest = fingerprint([kind, data, parent, actor])
                check(old["digest"] == digest, "相同请求编号已用于其他内容。未覆盖原记录。")
                return dict(id=old["id"], repeated=True)
            if actor in ("agent", "import"):
                for request in data["deliveries"]:
                    check(
                        self.db.execute(
                            "SELECT 1 FROM research_entries WHERE space_id=? AND book=? AND id=? AND kind='delivery'",
                            (*args, request),
                        ).fetchone(),
                        ERROR,
                    )
            if parent:
                entries = current(self.db, *args, focus=parent)
                target = entries.get(_identifier(parent))
                check(target and not target.get("replaced_by"), ERROR)
                if kind != "decision":
                    check(_compatible(kind,target,data.get("work")),
                          "请核对稿件和记录用途。不同稿件之间、交接记录与判断之间不能互相替换。")
                if kind == "decision":
                    check(target["decision_id"] == data["previous"], ERROR)
                    check(
                        (target["decision"] == "accepted") == (data["decision"] == "withdrawn"), ERROR
                    )
                    if data["decision"] == "accepted":
                        if target["supersedes"]:
                            check(not target.get("replacement_blocked"),
                                  "原记录和新记录用途不同，请另存一条，保留原有判断。")
                            check(not entries[target["supersedes"]].get("replaced_by"), ERROR)
                        collab.apply_changes(target, data.get("edits", {}))
                        if target["kind"] in ("claim", "counter", "fact", "mapping", "paraphrase"):
                            check(target["references"], "这条记录还没有可靠出处。请添加已核对的摘录后再采用。")
                        check(not recheck(self.scope, target, saved=True, book=self),
                              "依据尚未核实。请刷新研究本，查看索引或出处提示后再确认。")
                        if target["references"]:
                            data["linked"] = collab.approval_links(self, target)
                            digest = fingerprint([kind, data, parent, actor])
            uid = uuid.uuid4().hex
            self.db.execute(
                "INSERT INTO research_entries VALUES(?,?,?,?,?,?,?,?,?,?)",
                (*args, uid, request_id, kind, encode(data), parent, now(), actor, digest),
            )
            self.scope.ensure()
        return dict(id=uid, repeated=False)

    def propose(self, kind, data, request_id, supersedes=None):
        check(kind in KINDS, "请选择事实、论点、限定条件或交接记录。")
        fields = payload(data)
        if kind in ("fact", "claim", "counter", "mapping", "paraphrase"):
            check(fields["references"] or fields.get("evidence"), "请为该项判断附上依据。deliveries 只记录进度，请附核引后的 references 或已获准使用的 evidence。暂时没有依据可用 checkpoint 记待办。")
        # A retry can receive its original receipt after a rebuild. It may
        # never create a new entry or reinstate an old approval.
        with self.store._lock:
            notebook = self.validate()
            if fields.get("topic_id"):
                collab.records(self).one("SELECT id FROM evidence_topics WHERE space_id=? AND id=?", fields["topic_id"])
            if fields["work"]:
                check(fields["work"] in notebook["works"], "请选择本研究本登记的稿件。")
            old = self.db.execute(
                "SELECT id,digest,payload FROM research_entries WHERE space_id=? AND book=? AND request_id=?",
                (self.sid, self.book, request_id),
            ).fetchone()
            if old:
                recorded = json.loads(old["payload"])
                if "selection_keys" in recorded:
                    fields["selection_keys"] = recorded["selection_keys"]
                check(old["digest"] == fingerprint([kind, fields, supersedes, "agent"]),
                      "相同请求编号已用于其他内容。未覆盖原记录。")
                return dict(id=old["id"], repeated=True, submitted_as="ai_proposed")
            if fields.get("evidence"):
                rec = collab.records(self)
                fields["selection_keys"] = [collab.selection_key(rec.item(x["id"])) for x in fields["evidence"]]
        check(not recheck(self.scope, expand_links(dict(fields)), book=self), "引文未能核对，请检查版本、发言人和核验记录。")
        return dict(
            self._write(kind, fields, request_id, "agent", supersedes), submitted_as="ai_proposed"
        )

    def decide(self, body):
        decision = body.get("decision")
        check(decision in DECISIONS and body.get("confirmed") is True, "请由研究者确认本次决定。")
        return self._write(
            "decision",
            dict(
                **(dict(edits=collab.edits(body["edits"])) if decision == "accepted" and body.get("edits") else {}),
                decision=decision,
                previous=body.get("previous", ""),
                reason=string(body.get("reason", ""), 1200),
            ),
            body.get("request_id"),
            "human",
            _identifier(body.get("entry_id")),
        )

    def delivered(self, name, result):
        # Store coordinates only. Never persist connection secrets or prompt text.
        if name == "get_bibliography" and result.get("view") == "abstracts":
            locations = []
            for entry in result["entries"]:
                for group in ("abstracts", "keywords"):
                    for part in entry.get(group, ()):
                        if part.get("origin") != "publication":
                            continue
                        sel = part["selection"]
                        locations.append(
                            dict(
                                **{
                                    k: entry[k]
                                    for k in ("kb", "relative_path", "edition", "revision", "layout")
                                },
                                page=part["page"],
                                offset=sel["start"],
                                length=sel["stop"] - sel["start"],
                                layer="native",
                            )
                        )
            if not locations:
                return
            data = dict(tool=name, locations=locations)
            return self._write("delivery", data, "r" + fingerprint(data), "system")["id"]
        rows = result.get("hits", result.get("parts", result.get("cells", [])))
        if not rows:
            return
        if result.get("detail") == "brief" and result.get("documents") and "hits" in result:
            from .brief import unpack_hits

            rows = list(unpack_hits(result))
        src = result.get("source", {})
        locs = []
        for source in rows:
            if result.get("section_ranges") and "range_index" in source:
                header = result["ranges"][source["range_index"]]
                if "source" in header:
                    source = {**header["source"], **source, "section_index": header["section_index"]}
            if not (source.get("text") or source.get("segments")) or source.get("unavailable"):
                continue
            origin = dict(
                relative_path=source.get("relative_path",src.get("relative_path")),
                kb=source.get("kb",src.get("kb")),
                edition=source.get("edition",src.get("edition")),
                layout=source.get("layout",src.get("layout")),
                revision=source.get("revision",src.get("revision")),
                chunk=source.get("chunk_index"),
                page=source.get("page_start"),
            )
            if "section_index" in source:
                origin["section_index"] = source["section_index"]
            if "segments" in source:
                if result.get("detail") == "brief":
                    origin.update(
                        {k: source[k] for k in ("location", "segment_id", "page_end") if k in source}
                    )
                locs.extend(dict(origin, offset=pos, length=len(text)) for pos, text in source["segments"])
            else:
                if "source_block" in source:
                    origin.update(source_block=source["source_block"], location=source["location"])
                if source.get("layer") == "page_ocr":
                    origin["layer"] = "page_ocr"
                locs.append(dict(origin, offset=source.get("page_offset", 0) + source.get("offset", 0),
                                 length=len(source["text"])))
            # Only positions actually sent count as deliveries. Do not inherit
            # the lead position, nor capture the excerpt itself or pending ids.
            for part in source.get("additional_hits", ()):
                locs.append(dict(
                    **{k: source[k] for k in ("kb","relative_path","edition","revision","layout")},
                    chunk=part["chunk_index"], page=part.get("page_start"),
                    offset=part["offset"], length=len(part["text"]),
                    segment_id=part["segment_id"], location=part["location"],
                ))
        if result.get("mode") == "literal":
            # No stored query, text, or assumed coverage of other matches.
            locs = [
                {**{k: hit[k] for k in ("relative_path", "kb", "edition", "revision", "layout",
                                       "location", "segment_id", "page_start", "page_end",
                                       "start", "end") if k in hit},
                 "offset": hit["context_start"], "length": len(hit["context"])}
                for hit in rows if hit.get("context")
            ]
        if "cells" in result:
            locs = [dict(src, page=c["page"], table=c["table"], row=c["row"], col=c["col"],
                         cell_id=c["id"], layer=c["layer"]) for c in rows]
        if locs:
            data = dict(tool=name, locations=locs)
            return self._write("delivery", data, "r" + fingerprint(data), "system")["id"]


def validate_restore(db):
    for r in db.execute("SELECT * FROM research_notebooks"):
        _identifier(r["id"])
        string(r["title"], 160, required=True)
        check(isinstance(json.loads(r["works"]), list), ERROR)
    for r in db.execute("SELECT * FROM research_entries"):
        _identifier(r["id"])
        x = json.loads(r["payload"])
        check(
            isinstance(x, dict) and r["digest"] == fingerprint([r["kind"], x, r["parent"], r["actor"]]),
            ERROR,
        )
        if r["kind"] == "decision":
            check(r["actor"] == "human" and x["decision"] in DECISIONS and r["parent"], ERROR)
            check(collab.edits(x.get("edits", {})) == x.get("edits", {}), ERROR)
            for link in x.get("linked", []):
                _identifier(link["id"])
                check(re.fullmatch("[0-9a-f]{64}", link["key"]), ERROR)
        elif r["kind"] == "delivery":
            check(r["actor"] == "system" and isinstance(x.get("locations"), list), ERROR)
        else:
            check(r["actor"] in ("agent", "import") and r["kind"] in KINDS
                  and payload(x, imported=r["actor"] == "import", saved=True) == x, ERROR)

    # A malformed edit must fail backup rehearsal, not the first subsequent open.
    for row in db.execute("SELECT space_id, id FROM research_notebooks"):
        current(db, row["space_id"], row["id"])
