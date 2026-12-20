"""Private snapshot and append-only events attached to a Studio review version."""

from __future__ import annotations

import json
import secrets

from paper_rag.evidence_store import binding
from paper_rag.feedback import InputProblem
from paper_rag.review_core import STALE

from .align import encode, require, text
from .metrics import template
from .offline import bundle, parse_reference
from .report import ACTION, build, now, replay
from .snapshot import from_core

CHANGED = "待评内容或建议记录已变化，请新建评测。旧记录仍可回放。"
MISSING = "未找到本项目和文稿版本的评测记录。"


class Store:
    def __init__(self, core):
        self.core = core
        self.db = core.db

    def _schema(self):
        self.db.execute("""CREATE TABLE IF NOT EXISTS review_eval_runs(
            id TEXT PRIMARY KEY, version TEXT NOT NULL REFERENCES review_documents(version) ON DELETE CASCADE,
            root TEXT NOT NULL, edition TEXT NOT NULL, created TEXT NOT NULL, record TEXT NOT NULL)""")
        self.db.execute("CREATE INDEX IF NOT EXISTS review_eval_version ON review_eval_runs(version,root)")
        self.db.execute("""CREATE TABLE IF NOT EXISTS review_eval_events(
            seq INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES review_eval_runs(id) ON DELETE CASCADE,
            data TEXT NOT NULL)""")
        self.db.execute("CREATE INDEX IF NOT EXISTS review_eval_run ON review_eval_events(run_id,seq)")

    def scope(self, body):
        project = body.get("project")
        rel, target = self.core._resolve(project, self.core._project(project), body.get("rel_path"))
        row = self.core._record(project, rel)
        require(row and row["version"] == body.get("version"), STALE)
        self.core._assert_source(row, target)
        return binding(self.core.engine.config, project)

    def load(self, body, *, history=True):
        root = self.scope(body)
        rid = text(body.get("run_id"), 64, nonempty=True)
        row = self.db.execute(
            "SELECT record FROM review_eval_runs WHERE id=? AND version=? AND root=?",
            (rid, body["version"], root),
        ).fetchone()
        require(row, MISSING)
        record = json.loads(row[0])
        events = (
            [
                json.loads(r[0])
                for r in self.db.execute(
                    "SELECT data FROM review_eval_events WHERE run_id=? ORDER BY seq", (rid,)
                )
            ]
            if history
            else []
        )
        return record, events

    def fresh(self, snap, body):
        try:
            current = from_core(
                self.core,
                body["project"],
                body["rel_path"],
                body["version"],
                snap["edition"],
                snap["publication"],
                snap["proposal_id"],
            )
            return current["fingerprint"] == snap["fingerprint"]
        except InputProblem:
            return False

    def read(self, body):
        with self.core.store._lock:
            record, events = self.load(body)
            require(self.fresh(record["snapshot"], body), CHANGED)
            return record, events

    def append(self, body, event, *, check=True):
        with self.core._transaction():
            if check:
                record, _ = self.load(body, history=False)
                require(self.fresh(record["snapshot"], body), CHANGED)
            self._event(body["run_id"], event)

    def _event(self, rid, event):
        self.db.execute(
            "INSERT INTO review_eval_events(run_id,data) VALUES (?,?)", (rid, encode(dict(event, at=now())))
        )

    def handle(self, action, body):
        with self.core._transaction():
            self._schema()
            if action == "list":
                root = self.scope(body)
                rows = self.db.execute(
                    """SELECT id,created,edition FROM review_eval_runs
                       WHERE version=? AND root=? ORDER BY rowid DESC""",
                    (body["version"], root),
                )
                return {"runs": [dict(row) for row in rows]}
            if action in ("create", "template"):
                root = self.scope(body)
                snap = from_core(
                    self.core,
                    body["project"],
                    body["rel_path"],
                    body["version"],
                    "original" if action == "template" else body.get("edition", "draft"),
                    body.get("publication", ""),
                    body.get("proposal_id"),
                )
                if action == "template":
                    return {"jsonl": "".join(encode(r) + "\n" for r in template(snap))}
                raw = body.get("reference")
                reference = parse_reference(raw) if raw is not None else None
                record = build(snap, reference, self.core._terms(body["project"]), body.get("context"))
                rid = secrets.token_hex(16)
                record["run_id"] = rid
                self.db.execute(
                    "INSERT INTO review_eval_runs VALUES(?,?,?,?,?,?)",
                    (rid, body["version"], root, snap["edition"], record["created_at"], encode(record)),
                )
                return dict(run_id=rid, stale=False, **replay(record))
            require(action in ("get", "decision", "export"))
            record, events = self.load(body)
            rid = body["run_id"]
            if action == "export":
                require(body.get("confirmed") is True, "回放包包含原文和评审记录，请确认导出。")
                return bundle(record, events)
            stale = not self.fresh(record["snapshot"], body)
            result = replay(record, events)
            if action == "decision":
                require(not stale, CHANGED)
                key = body.get("point_id")
                require(any(p["id"] == key for p in result["points"]), MISSING)
                choice = text(body.get("choice"), 20)
                require(choice in ACTION)
                note = text(body.get("note", ""), 1000).strip()
                require(note or choice in ("listen", "check", "clear"), "请简记核对依据，便于回看。")
                event = {"type": "decision", "point_id": key, "choice": choice, "note": note}
                self._event(rid, event)
                record, events = self.load(body)
                result = replay(record, events)
            return dict(run_id=rid, stale=stale, **result)
