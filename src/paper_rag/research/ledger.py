"""Versioned paper records. Machine submissions and author decisions are separate."""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone

from paper_rag.evidence_store import Records, check, encode, fingerprint, string
from paper_rag.research.verification import verify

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
KINDS = ("fact", "claim", "counter", "checkpoint", "entity_rule", "mapping")
DECISIONS = ("accepted", "rejected", "deferred", "withdrawn")
ERROR = "记录或授权已改变。请刷新后核对，原决定仍保留。"


def now():
    return datetime.now(timezone.utc).isoformat()


def _identifier(value):
    check(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value), ERROR)
    return value


def payload(data):
    check(
        isinstance(data, dict)
        and set(data)
        <= {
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
    refs = data.get("references", [])
    check(isinstance(refs, list) and len(refs) <= 20, "每条判断最多关联 20 处原句。")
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


def recheck(scope, data):
    issues = []
    for n, ref in enumerate(data["references"], 1):
        try:
            cat = scope.catalog(ref["kb"])
            item = verify(cat, [{k: v for k, v in ref.items() if k != "role"}])["results"][0]
            if not item["verified"]:
                issues.append({"number": n, "reason": item["status"]})
        except (ValueError, OSError, IndexError, KeyError):
            issues.append({"number": n, "reason": "unavailable"})
    return issues


def current(db, sid, book):
    result = {}
    for r in db.execute(
        "SELECT * FROM research_entries WHERE space_id=? AND book=? ORDER BY rowid", (sid, book)
    ):
        data = json.loads(r["payload"])
        if r["kind"] == "decision":
            target = result[r["parent"]]
            target["decision"] = data["decision"]
            target["reason"] = data["reason"]
            target["decision_id"] = r["id"]
            target["history"].append(dict(data, stamp=r["stamp"], id=r["id"]))
        elif r["kind"] == "delivery":
            continue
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
                **data,
            )
    for entry in result.values():
        if entry["decision"] == "accepted" and entry["supersedes"] in result:
            result[entry["supersedes"]]["replaced_by"] = entry["id"]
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

    def brief(self, include_rejected=False, studio=False):
        with self.store._lock:
            book = self.validate()
            entries = current(self.db, self.sid, self.book)
            read = [
                dict(id=r[0], **json.loads(r[1]))
                for r in self.db.execute(
                    "SELECT id,payload FROM research_entries WHERE space_id=? AND book=? AND kind='delivery' ORDER BY rowid DESC",
                    (self.sid, self.book),
                )
            ]
            covered = {ref for x in entries.values() for ref in x["deliveries"]}
            remaining = [x for x in read if x["id"] not in covered]
        values = []
        for x in reversed(list(entries.values())):
            if not studio:
                if (
                    x["decision"] in ("rejected", "withdrawn") or x.get("replaced_by")
                ) and not include_rejected:
                    continue
                x.pop("history")
                x.pop("reason")
            x["issues"] = recheck(self.scope, x)
            x["state"] = (
                "needs_recheck"
                if x["issues"]
                else "superseded"
                if x.get("replaced_by")
                else x["decision"]
            )
            values.append(x)
        return dict(
            notebook=book,
            entries=values,
            delivery_count=len(read),
            last_read=remaining[:6],
            received_count=len(covered),
            remaining_count=len(remaining),
            open_gaps=len(
                self.store.list_gaps(kb="primary", project=self.scope.project, status="open")
            ),
        )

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
                "SELECT id,digest FROM research_entries WHERE space_id=? AND book=? AND request_id=?",
                (*args, request_id),
            ).fetchone()
            if old:
                check(old["digest"] == digest, "相同请求编号已用于其他内容。未覆盖原记录。")
                return dict(id=old["id"], repeated=True)
            if actor == "agent":
                for request in data["deliveries"]:
                    check(
                        self.db.execute(
                            "SELECT 1 FROM research_entries WHERE space_id=? AND book=? AND id=? AND kind='delivery'",
                            (*args, request),
                        ).fetchone(),
                        ERROR,
                    )
            if parent:
                entries = current(self.db, *args)
                target = entries.get(_identifier(parent))
                check(target and not target.get("replaced_by"), ERROR)
                if kind == "decision":
                    check(target["decision_id"] == data["previous"], ERROR)
                    check(
                        (target["decision"] == "accepted") == (data["decision"] == "withdrawn"), ERROR
                    )
                    if data["decision"] == "accepted":
                        if target["supersedes"]:
                            check(not entries[target["supersedes"]].get("replaced_by"), ERROR)
                        check(not recheck(self.scope, target), "依据已变，请先重新核对来源。")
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
        if kind in ("fact", "claim", "counter", "mapping"):
            check(fields["references"], "请为该项判断附上依据。暂时没有依据可记录为待办。")
        if fields["work"]:
            with self.store._lock:
                check(fields["work"] in self.validate()["works"], "请选择本研究本登记的稿件。")
        check(not recheck(self.scope, fields), "引文未能核对，请检查版本、发言人和核验记录。")
        return dict(
            self._write(kind, fields, request_id, "agent", supersedes), submitted_as="ai_proposed"
        )

    def decide(self, body):
        decision = body.get("decision")
        check(decision in DECISIONS and body.get("confirmed") is True, "请由研究者确认本次决定。")
        return self._write(
            "decision",
            dict(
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
        rows = result.get("hits", result.get("parts", []))
        if not rows:
            return
        src = result.get("source", {})
        locs = [
            dict(
                relative_path=x.get("relative_path", src.get("relative_path")),
                kb=x.get("kb", src.get("kb")),
                revision=x.get("revision", src.get("revision")),
                chunk=x.get("chunk_index"),
                page=x.get("page_start"),
                offset=x.get("offset", 0),
                length=len(x.get("text", "")),
            )
            for x in rows
            if x.get("text")
        ]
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
        elif r["kind"] == "delivery":
            check(r["actor"] == "system" and isinstance(x.get("locations"), list), ERROR)
        else:
            check(r["actor"] == "agent" and r["kind"] in KINDS and payload(x) == x, ERROR)
