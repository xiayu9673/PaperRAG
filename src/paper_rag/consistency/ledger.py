"""Project-bound run snapshots, immutable paired evidence and an append-only local ledger."""

from __future__ import annotations

import json
import secrets
from collections import defaultdict
from datetime import UTC, datetime

from paper_rag.evidence_store import ROLES, Records, check, encode, fingerprint, string
from paper_rag.feedback import InputProblem

from . import comparison, scope, support

MISSING = "这份核对记录不属于当前项目或已被清理，请重新打开。"
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS consistency_runs (
 id TEXT PRIMARY KEY, space_id TEXT NOT NULL REFERENCES evidence_spaces(id) ON DELETE CASCADE,
 generation INTEGER NOT NULL, created TEXT NOT NULL, label TEXT NOT NULL, stamp TEXT NOT NULL, config TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS consistency_by_space ON consistency_runs(space_id,created)",
    """CREATE TABLE IF NOT EXISTS consistency_sources (
 run_id TEXT NOT NULL REFERENCES consistency_runs(id) ON DELETE CASCADE,
 id TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(run_id,id))""",
    """CREATE TABLE IF NOT EXISTS consistency_pairs (
 run_id TEXT NOT NULL REFERENCES consistency_runs(id) ON DELETE CASCADE,
 id TEXT NOT NULL, ends TEXT NOT NULL, PRIMARY KEY(run_id,id))""",
    """CREATE TABLE IF NOT EXISTS consistency_events (
 seq INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES consistency_runs(id) ON DELETE CASCADE,
 slot TEXT, payload TEXT NOT NULL, UNIQUE(run_id,slot))""",
    "CREATE INDEX IF NOT EXISTS consistency_by_run ON consistency_events(run_id,seq)",
)


def now():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def action_scope(body):
    return {k: body.get(k) for k in ("project", "space_id", "generation", "run_id")}


def current_choice(history):
    active = []
    for r in history:
        if r["choice"] == "undo":
            if active:
                active.pop()
        else:
            active.append(r)
    return active[-1] if active else None


class Ledger:
    def __init__(self, core):
        self.core = core
        self.engine = core.engine
        self.db = core.db
        self.store = core.store

    def records(self, body, *, create=False):
        self.core._project(body.get("project"))
        return Records(self.db, self.engine.config, body, create=create)

    def runs(self, rec):
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT id,created,label FROM consistency_runs WHERE space_id=? ORDER BY rowid DESC",
                (rec.sid,),
            )
        ]

    def open(self, body):
        with self.store._lock, self.db:
            for sql in SCHEMA:
                self.db.execute(sql)
            rec = self.records(body, create=True)
            info = scope.catalog(self.core, rec.project)
            return {
                **rec.scope,
                **info,
                "runs": self.runs(rec),
                "topics": rec.topics(),
                "read_only": rec.project in self.engine.config.mounted_primary_projects,
            }

    def event(self, rid, event_type, slot=None, **fields):
        payload = dict(type=event_type, at=now(), **fields)
        self.db.execute(
            "INSERT INTO consistency_events(run_id,slot,payload) VALUES (?,?,?)", (rid, slot, encode(payload))
        )

    def add_pair(self, rid, snap, hit):
        ends = hit["ends"]
        k = scope.pair_key(snap, ends)
        self.db.execute(
            "INSERT OR IGNORE INTO consistency_pairs(run_id,id,ends) VALUES(?,?,?)", (rid, k, encode(ends))
        )
        self.event(rid, "opinion", pair_id=k, **{key: value for key, value in hit.items() if key != "ends"})
        return k

    def create(self, body):
        with self.store._lock:
            rec = self.records(body)
            snap = scope.freeze(self.core, rec.project, body)
        # Embedding and ranking must not hold the writer lock.
        result = comparison.screening(snap, self.engine, body.get("vector") is True)
        rid = secrets.token_hex(16)
        names = [v["title"] for v in snap["sources"].values() if v["edition"] != "policy"]
        label = string(body.get("label", ""), 100) or "、".join(names[:2])[:80] + f" · {len(names)} 份"
        with self.core._transaction():
            rec = self.records(body)
            live, stale = scope.refresh(self.core, rec.project, snap)
            check(not stale, scope.STALE)
            hits = result.pop("hits")
            self.db.execute(
                "INSERT INTO consistency_runs VALUES(?,?,?,?,?,?,?)",
                (
                    rid,
                    rec.sid,
                    rec.scope["generation"],
                    now(),
                    label,
                    fingerprint(snap),
                    encode(dict(terms=snap["terms"], local=result)),
                ),
            )
            for sid, entry in snap["sources"].items():
                self.db.execute(
                    "INSERT INTO consistency_sources VALUES(?,?,?)",
                    (
                        rid,
                        sid,
                        encode({"entry": entry, "units": {k: snap["units"][k] for k in entry["units"]}}),
                    ),
                )
            rejected = 0
            for hit in hits:
                try:
                    scope.verify_ends(snap, hit["ends"], live)
                except InputProblem:
                    rejected += 1
                    continue
                self.add_pair(rid, snap, hit)
            for src in live.values():
                src.assert_current()
            self.event(
                rid, "local", candidates=len(result["menu"]), rejected=rejected, accepted=len(hits) - rejected
            )
        return self.get(dict(body, run_id=rid))

    def read(self, body):
        """Caller holds the Studio lock. Project binding is checked even on historical reads."""
        rec = self.records(body)
        rid = string(body.get("run_id"), 64, required=True)
        row = self.db.execute(
            "SELECT * FROM consistency_runs WHERE id=? AND space_id=?", (rid, rec.sid)
        ).fetchone()
        check(row, MISSING)
        config = json.loads(row["config"])
        snap = dict(sources={}, units={}, terms=config["terms"])
        for r in self.db.execute(
            "SELECT id,payload FROM consistency_sources WHERE run_id=? ORDER BY rowid", (rid,)
        ):
            value = json.loads(r["payload"])
            snap["sources"][r["id"]] = value["entry"]
            snap["units"].update((k, value["units"][k]) for k in value["entry"]["units"])
        check(fingerprint(snap) == row["stamp"], MISSING)
        events = [
            json.loads(r[0])
            for r in self.db.execute(
                "SELECT payload FROM consistency_events WHERE run_id=? ORDER BY seq", (rid,)
            )
        ]
        return rec, row, snap, config["local"], events

    def require_current(self, body):
        rec, row, snap, local, events = self.read(body)
        _, stale = scope.refresh(self.core, rec.project, snap)
        check(not stale and rec.scope["generation"] == row["generation"], scope.STALE)
        return rec, row, snap, local, events

    def get(self, body, *, export=False):
        with self.store._lock:
            rec, row, snap, local, events = self.read(body)
            live, stale = scope.refresh(self.core, rec.project, snap)
            if rec.scope["generation"] != row["generation"]:
                stale = dict.fromkeys(snap["sources"], scope.STALE)
            items = {}
            excluded = 0
            for q in self.db.execute(
                "SELECT id,ends FROM consistency_pairs WHERE run_id=? ORDER BY rowid", (row["id"],)
            ):
                ends = json.loads(q["ends"])
                bad = any(snap["units"][e["id"]]["source"] in stale for e in ends)
                if not bad:
                    try:
                        scope.verify_ends(snap, ends, live)
                    except InputProblem:
                        bad = True
                if export and bad:
                    excluded += 1
                    continue
                items[q["id"]] = dict(id=q["id"], ends=ends, opinions=[], decisions=[], saved=[], stale=bad)
            links = support.index(events)
            log = []
            by_units = defaultdict(list)
            coverage = {}

            def units_in(fragments):
                return {key.split("@")[0] for key in fragments}

            for e in events:
                if e["type"] in ("link", "unlink"):
                    continue
                if e["type"] in ("opinion", "decision", "saved"):
                    it = items.get(e["pair_id"])
                    if it is not None:
                        it[
                            {"opinion": "opinions", "decision": "decisions", "saved": "saved"}[e["type"]]
                        ].append(e)
                else:
                    if e["type"] == "batch":
                        group = coverage.setdefault(
                            e["signature"], dict(actor=e["actor"], seen=set(), judged=set(), negative=set())
                        )
                        group["seen"].update(e["seen"])
                        group["judged"].update(tuple(t["edge"]) for t in e.get("judgments", []))
                        group["negative"].update(
                            tuple(t["edge"]) for t in e.get("judgments", []) if t["kind"] == "N"
                        )
                        for x in e.get("judgments", []):
                            if x["kind"] == "N" and not x.get("anchored"):
                                by_units[tuple(sorted(x["ids"]))].append(
                                    dict(actor=e["actor"], kind="N", at=e["at"], ranges=x["ranges"])
                                )
                    private = {
                        "judgments",
                        "picks",
                        "requested",
                        "seen",
                        "invalid",
                        "accepted",
                        "signature",
                        "scope_hash",
                        "attempt",
                        "batch_id",
                        "request",
                        "sources",
                    }
                    if e["type"] == "local":
                        private.remove("accepted")
                    log.append({k: v for k, v in e.items() if k not in private})
            related = defaultdict(list)

            def ordered(pair):
                return sorted(pair["ends"], key=lambda e: e["id"])

            for it in items.values():
                related[tuple(e["id"] for e in ordered(it))].append(it)
            for it in items.values():
                refs = support.materialize(it, links[it["id"]], snap, row["id"], live)
                choice = current_choice(it["decisions"])
                it["must_review"] = bool(choice and choice.get("invalid"))
                it["decision"] = None if it["must_review"] else choice
                if export:
                    support.export_pair(it, body.get("include_supports") is True)
                    it["decision"] = current_choice(it["decisions"])
                    refs = it["supports"]
                it["assessment"] = comparison.assess(snap, it["ends"], refs) if not it["stale"] else None

            # Filter history for every pair before consulting neighbouring opinions.
            for it in items.values():
                key = tuple(e["id"] for e in ordered(it))
                it["checks"] = [
                    x
                    for x in by_units[key]
                    if x["kind"] == "N"
                    and all(
                        a["start"] < e["stop"] and e["start"] < a["stop"]
                        for a, e in zip(x["ranges"], ordered(it), strict=True)
                    )
                ]
                it["related"] = [
                    other["id"]
                    for other in related[key]
                    if it != other
                    and all(
                        a["start"] < b["stop"] and b["start"] < a["stop"]
                        for a, b in zip(ordered(it), ordered(other), strict=True)
                    )
                ]
                signals = (
                    it["opinions"] + it["checks"] + [o for p in it["related"] for o in items[p]["opinions"]]
                )
                it["disagreement"] = len({x["kind"] for x in signals if not x.get("invalid")}) > 1
            for src in live.values():
                src.assert_current()
            if export:
                check(items or (not stale and not excluded), "没有可导出的有效原话对。请核对版本。")
                support.restrict_snapshot(snap, list(items.values()))
            stats = {
                "sources": len(snap["sources"]),
                "units": len(snap["units"]),
                "local": len(local["menu"]),
                "pairs": len(items),
                "stale": sum(i["stale"] for i in items.values()),
                "unresolved": sum(not i["decision"] and not i["stale"] for i in items.values()),
                "disagreement": sum(i["disagreement"] for i in items.values()),
            }
            data = dict(
                project=rec.project,
                run_id=row["id"],
                label=row["label"],
                created=row["created"],
                snapshot=snap,
                pairs=list(items.values()),
                summary=stats,
                log=log,
                vector=local["vector"],
            )
            if export:
                data["review_counts"] = [
                    dict(actor=g["actor"], compared=len(g["judged"]), negative=len(g["negative"]))
                    for g in coverage.values()
                ]
            else:
                directory = []
                for group in coverage.values():
                    seen = units_in(group["seen"])
                    judged = units_in(k for edge in group["judged"] for k in edge)
                    directory.append(
                        dict(
                            actor=group["actor"],
                            seen=len(seen),
                            judged=len(group["judged"]),
                            compared=len(judged),
                            negative=len(group["negative"]),
                            unpaired=sorted(seen - judged),
                            unseen=sorted(set(snap["units"]) - seen),
                        )
                    )
                data.update(
                    stale=stale,
                    topics=rec.topics(),
                    runs=self.runs(rec),
                    coverage=directory,
                    exclusions=local.get("exclusions", []),
                )
            return data

    def selected(self, body, pair_id=None):
        rec, row, snap, _, events = self.read(body)
        check(rec.scope["generation"] == row["generation"], scope.STALE)
        if pair_id is not None:
            pair = self.db.execute(
                "SELECT ends FROM consistency_pairs WHERE run_id=? AND id=?", (row["id"], pair_id)
            ).fetchone()
            check(pair, MISSING)
            ends = json.loads(pair[0])
            check(scope.pair_key(snap, ends) == pair_id, MISSING)
        else:
            ends = body.get("ends")
            scope.pair_key(snap, ends)
        sids = {snap["units"][e["id"]]["source"] for e in ends}
        live, stale = scope.refresh(self.core, rec.project, snap, sids)
        check(not stale, scope.STALE)
        proofs = scope.verify_ends(snap, ends, live)
        return rec, snap, events, ends, proofs

    def origins(self, body):
        """A project-local backlink for each intentional transfer, including earlier runs."""
        with self.store._lock:
            rec = self.records(body)
            item = string(body.get("item_id"), 64, required=True)
            rec.one("SELECT id FROM evidence_items WHERE space_id=? AND id=?", item)
            if not self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='consistency_events'"
            ).fetchone():
                return {"links": []}
            links = []
            seen = set()
            for r in self.db.execute(
                """
                SELECT t.id,t.label,e.payload FROM consistency_runs t
                JOIN consistency_events e ON t.id=e.run_id
                WHERE t.space_id=? AND json_extract(e.payload,'$.type')='saved'
                AND EXISTS(SELECT 1 FROM json_each(e.payload,'$.items') WHERE value=?)
                ORDER BY e.seq DESC""",
                (rec.sid, item),
            ):
                row = json.loads(r["payload"])
                if (r["id"], row["pair_id"]) in seen:
                    continue
                seen.add((r["id"], row["pair_id"]))
                links.append(dict(run=r["id"], id=row["pair_id"], label=r["label"], at=row["at"]))
            return {"links": links}

    def handle(self, action, body):
        if action == "origins":
            return self.origins(body)
        if action == "open":
            return self.open(body)
        if action == "units":
            with self.store._lock:
                rec = self.records(body)
                return scope.options(self.core, rec.project, body)
        if action == "create":
            return self.create(body)
        if action == "get":
            return self.get(body)
        if action == "export":
            from .offline import pack

            check(body.get("confirmed") is True, "回放包含所选原话和研究者意见，请确认导出。")
            return pack(self.get(body, export=True))
        check(
            action in ("pair", "locate", "decision", "promote", "attach", "withdraw", "suggest"),
            "请检查核对操作。",
        )
        rid = string(body.get("run_id"), 64, required=True)
        pair_id = string(body.get("pair_id"), 64, required=True) if action != "pair" else None
        with self.core._transaction():
            rec, snap, events, ends, proofs = self.selected(body, pair_id)
            history = support.index(events)[pair_id]
            if action == "suggest":
                proposed = support.suggestions(
                    snap, ends, [i["anchor"]["id"] for i in support.active(history).values()]
                )
                ids = {snap["units"][z["id"]]["source"] for z in proposed}
                live, _ = scope.refresh(self.core, rec.project, snap, ids)
                results = []
                for opt in proposed:
                    uid = opt["id"]
                    try:
                        hint = scope.end(snap, uid, snap["units"][uid]["text"], 0)
                        scope.verify_anchor(snap, hint, live)
                    except InputProblem:
                        continue
                    results.append(opt)
                return dict(options=results, basis_revision=len(history))
            if action in ("attach", "withdraw") or (history and action in ("decision", "promote")):
                check(
                    type(body.get("basis_revision")) is int and body["basis_revision"] == len(history),
                    support.CHANGED,
                )
            if action == "attach":
                anchor = body.get("anchor")
                scope.validate_anchor(snap, anchor)
                live, _ = scope.refresh(self.core, rec.project, snap, {snap["units"][anchor["id"]]["source"]})
                ref = support.make(
                    snap,
                    rid,
                    pair_id,
                    ends,
                    anchor,
                    body.get("target"),
                    body.get("purpose"),
                    len(history) + 1,
                    live,
                    body.get("required", True),
                )
                check(
                    not any(
                        o["anchor"] == anchor and o["target"] == ref["target"]
                        for o in support.active(history).values()
                    ),
                    "此处已关联，请勿重复添加。",
                )
                self.event(rid, "link", pair_id=pair_id, ref=ref)
                latest = [*support.active(history).values(), ref]
                # Record only a complete comparison of currently verifiable support.
                all_live, bad = scope.refresh(
                    self.core, rec.project, snap, {r["binding"]["source"] for r in latest}
                )
                if not bad:
                    try:
                        for candidate in latest:
                            support.prove(snap, rid, pair_id, ends, candidate, all_live)
                    except InputProblem:
                        pass
                    else:
                        assessment = comparison.assess(snap, ends, latest)
                        kind = {"excluded": "N", "missing": "U"}.get(assessment["status"])
                        if kind is None:
                            if assessment["criteria"][2]["values"]["risk"]:
                                kind = "R"
                            elif assessment["criteria"][1]["values"].get("disjoint"):
                                kind = "T"
                            else:
                                kind = "U"
                        self.event(
                            rid,
                            "opinion",
                            pair_id=pair_id,
                            actor="basis",
                            kind=kind,
                            reason=assessment["reason"],
                            depends=assessment["depends"],
                            assessment=assessment,
                        )
                        for src in all_live.values():
                            src.assert_current()
                for src in live.values():
                    src.assert_current()
            elif action == "withdraw":
                (ref,) = support.select(history, [body.get("support_id")])
                self.event(rid, "unlink", pair_id=pair_id, ref_id=ref["id"])
            elif action == "pair":
                kind = body.get("kind")
                check(kind in scope.LABELS_PAIR)
                note = string(body.get("note", ""), 1000)
                pair_id = self.add_pair(
                    rid,
                    snap,
                    dict(ends=ends, kind=kind, actor="manual", reason=note or "研究者选定的两条原话。"),
                )
            elif action == "locate" and "support_id" in body:
                (ref,) = support.select(history, [body["support_id"]])
                u = snap["units"][ref["anchor"]["id"]]
                live, _ = scope.refresh(self.core, rec.project, snap, {u["source"]})
                src, _, proof = support.prove(snap, rid, pair_id, ends, ref, live)
                src.assert_current()
                return dict(
                    sides=[
                        dict(id=ref["anchor"]["id"], proof=proof, unit=u, source=snap["sources"][u["source"]])
                    ]
                )
            elif action == "locate":
                return dict(
                    sides=[
                        dict(
                            id=e["id"],
                            proof=m,
                            unit=snap["units"][e["id"]],
                            source=snap["sources"][snap["units"][e["id"]]["source"]],
                        )
                        for e, (_, _, m) in zip(ends, proofs, strict=True)
                    ]
                )
            else:
                decisions = [e for e in events if e["type"] == "decision" and e["pair_id"] == pair_id]
                check(body.get("revision") == len(decisions), "这对原话已有新判断，请刷新后核对。")
                active = current_choice(decisions)
                if action == "decision":
                    deps = (
                        body.get("depends", list(support.active(history)))
                        if body.get("choice") != "undo"
                        else []
                    )
                else:
                    deps = active.get("depends", []) if active else []
                refs = support.select(history, deps)
                if refs:
                    live, _ = scope.refresh(
                        self.core,
                        rec.project,
                        snap,
                        {snap["units"][r["anchor"]["id"]]["source"] for r in refs},
                    )
                    for r in refs:
                        support.prove(snap, rid, pair_id, ends, r, live)
                if action == "decision":
                    choice = body.get("choice")
                    check(choice in scope.CHOICES and (choice != "undo" or active), "请先选择有效的判断。")
                    note = string(body.get("note", ""), 1000, required=choice not in ("undo", "defer"))
                    self.event(
                        rid,
                        "decision",
                        pair_id=pair_id,
                        choice=choice,
                        note=note,
                        depends=deps,
                        assessment=comparison.assess(snap, ends, refs),
                    )
                else:
                    self.promote(rec, body, active, proofs, events)
                if refs:
                    for src in live.values():
                        src.assert_current()
            for src, _, _ in proofs:
                src.assert_current()
        return dict(pair_id=pair_id, report=self.get(body))

    def promote(self, rec, body, active, proofs, events):
        check(active and body.get("confirmed") is True, "请先记录人工判断，并确认将两端原话存入研究证据。")
        topic = body.get("topic_id")
        receipt = fingerprint(
            [
                body.get(k)
                for k in ("pair_id", "revision", "topic_id", "title", "roles", "reason", "statement_rev")
            ]
        )
        for ev in events:
            if ev.get("receipt") == receipt and ev["type"] == "saved":
                rec.one("SELECT * FROM evidence_topics WHERE space_id=? AND id=?", ev["topic"])
                return
        if not topic:
            topic = rec.topic({"title": body.get("title")})["id"]
        row = rec.one("SELECT * FROM evidence_topics WHERE space_id=? AND id=?", topic)
        if body.get("topic_id"):
            check(body.get("statement_rev") == row["statement_rev"], "问题已经改变，请重新核对。")
        reason = string(body.get("reason"), 1000, required=True)
        roles = body.get("roles", ["待判", "待判"])
        check(isinstance(roles, list) and len(roles) == 2 and all(role in ROLES for role in roles))
        ids = []
        for (src, sel, _), role in zip(proofs, roles, strict=True):
            key = rec.save(sel, dict(nature=src.nature))["id"]
            ids.append(key)
            if not rec.rows(
                "SELECT 1 FROM evidence_uses WHERE space_id=? AND topic_id=? AND item_id=?", topic, key
            ):
                rec.use(
                    dict(
                        topic_id=topic,
                        item_id=key,
                        role=role,
                        reason=reason,
                        statement_rev=row["statement_rev"],
                    )
                )
        if active["choice"] == "conflict":
            if not rec.rows(
                "SELECT 1 FROM evidence_conflicts WHERE space_id=? AND topic_id=? AND left_id=? AND right_id=?",
                topic,
                *sorted(ids),
            ):
                rec.conflict(dict(topic_id=topic, left_id=ids[0], right_id=ids[1], note=reason))
        rec.touch()
        self.event(
            body["run_id"],
            "saved",
            pair_id=body["pair_id"],
            items=ids,
            topic=topic,
            title=row["title"],
            choice=active["choice"],
            reason=reason,
            receipt=receipt,
            depends=active.get("depends", []),
        )
