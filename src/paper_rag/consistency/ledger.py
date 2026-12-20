"""Project-bound run snapshots, immutable paired evidence and an append-only local ledger."""

from __future__ import annotations

import json
import secrets
import sqlite3
from collections import defaultdict
from datetime import UTC, datetime

from paper_rag.evidence_store import ROLES, Records, check, encode, fingerprint, string
from paper_rag.feedback import InputProblem

from . import comparison, decision, facts, focused, gaps, retrieval, review, scope, support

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
        self.privacy = None
        self.index = retrieval.LocalIndex(self.engine)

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
        snap = scope.Snapshot(sources={}, units={}, terms=config["terms"])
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
        snap.retired = frozenset(s for e in events if e["type"] == "expired" for s in e["sources"])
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
            lost = sorted(set(stale) - snap.retired)
            if lost and not self.db.in_transaction:
                with self.db:
                    self.event(row["id"], "expired", sources=lost)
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
            requirements = gaps.index(events)
            readings = focused.history(events)
            approvals = set()
            if self.privacy and any(r.get("stamps") for records in readings.values() for r in records):
                try:
                    approvals = self.privacy.valid_stamps(body)
                except (ValueError, RuntimeError, OSError, sqlite3.Error):
                    approvals = set()
            log = []
            by_units = defaultdict(list)
            coverage = {}

            def units_in(fragments):
                return {key.split("@")[0] for key in fragments}

            for e in events:
                if (
                    e["type"] in ("link", "unlink", "expired", "reading", "shortlist")
                    or e["type"] in gaps.ACTIONS
                ):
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
                        "coverage",
                        "focus_pair",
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
                gaps.materialize(it, requirements[it["id"]], refs, snap, export)
                focused.validate_history(
                    it, readings[it["id"]], snap, row["id"], live, {r["id"] for r in refs}, approvals, export
                )
                for op in it["opinions"]:
                    if op.get("protocol") == review.PROTOCOL and "adjudication" not in op:
                        op["adjudication"] = decision.unrecorded_marker()
                choice = current_choice(it["decisions"])
                it["must_review"] = bool(choice and choice.get("invalid"))
                it["decision"] = None if it["must_review"] else choice
                if export:
                    support.export_pair(it, body.get("include_supports") is True)
                    allowed_ids = {r["id"] for r in it["supports"]}
                    allowed_sources = {snap["units"][e["id"]]["source"] for e in it["ends"]} | {
                        r["binding"]["source"] for r in it["supports"]
                    }
                    for op in it["opinions"]:
                        if "adjudication" in op and op.get("protocol") not in focused.PROTOCOLS:
                            op["adjudication"] = decision.redact_adjudication(
                                op["adjudication"],
                                allowed_depends=allowed_ids,
                                allowed_sources=allowed_sources,
                                restrict_detail=False,
                            )
                        elif "adjudication" in op and op.get("protocol") in focused.PROTOCOLS:
                            op["adjudication"] = decision.redact_adjudication(
                                op["adjudication"],
                                allowed_depends=allowed_ids,
                                allowed_sources=allowed_sources,
                                restrict_detail=bool(op.get("read_support") or op["reason"] == "定向复核详情仅在本机可见。"),
                            )
                    it["decision"] = current_choice(it["decisions"])
                    refs = it["supports"]
                it["assessment"] = comparison.assess(snap, it["ends"], refs) if not it["stale"] else None
                it["hints"] = [] if it["stale"] else gaps.hints(snap, it["ends"], it["assessment"])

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
                it["disagreement"] = (
                    any(o.get("semantic_disagreement") and not o.get("invalid") for o in it["opinions"])
                    or len({x["kind"] for x in signals if not x.get("invalid")}) > 1
                )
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
                "missing": sum(
                    any(g["status"] in ("open", "stale") for g in i["gaps"])
                    for i in items.values()
                    if not i["stale"]
                ),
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
                    facts_version=facts.VERSION,
                    retrieval_protocol=focused.PROTOCOL,
                    protocols=list(focused.PROTOCOLS),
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

    def inspect_facts(self, body):
        """Evaluate one pair only, from the same proofs as the locator. No model or source edits."""
        pid = string(body.get("pair_id"), 64, required=True)
        with self.store._lock:
            rec, snap, events, ends, proofs = self.selected(body, pid)
            links = support.index(events)[pid]
            requirements = gaps.index(events)[pid]
            gaps.verify_version(body, requirements)
            check(
                type(body.get("basis_revision")) is int and body["basis_revision"] == len(links),
                support.CHANGED,
            )
            item = dict(id=pid, ends=ends, opinions=[], decisions=[], saved=[])
            ids = {r["binding"]["source"] for r in support.active(links).values()}
            live, bad = scope.refresh(self.core, rec.project, snap, ids) if ids else ({}, {})
            lost = sorted(set(bad) - snap.retired)
            if lost and not self.db.in_transaction:
                with self.db:
                    self.event(body["run_id"], "expired", sources=lost)
            refs = support.materialize(item, links, snap, body["run_id"], live)
            retired = [
                dict(
                    ref=r["id"],
                    side="L" if r["target"] == ends[0]["id"] else "R",
                    purpose=r["purpose"],
                    state="withdrawn" if r["withdrawn"] else "stale",
                )
                for r in item["supports"]
                if r["withdrawn"] or r["stale"]
            ]
            result = facts.analyze(
                snap, ends, refs, run=body["run_id"], pair=pid, history=requirements, retired=retired
            )
            if "fact_id" in body:
                key = string(body.get("fact_id"), 64, required=True)
                part = next((r for r in result["clauses"] if r["key"] == key), None)
                check(part, support.CHANGED)
                sources = {snap["units"][e["id"]]["source"]: p[0] for e, p in zip(ends, proofs, strict=True)}
                src, _, proof = scope.verify_anchor(snap, part["anchor"], {**sources, **live})
                src.assert_current()
                return dict(anchor=part["anchor"], proof=proof, side=part["side"])
            for src in [*live.values(), *(x[0] for x in proofs)]:
                src.assert_current()
            return dict(result, pair_id=pid, basis_revision=len(links), gap_revision=len(requirements))

    def suggest(self, body):
        pid = string(body.get("pair_id"), 64, required=True)
        with self.store._lock:
            rec, snap, events, ends, _ = self.selected(body, pid)
            context = action_scope(body)
            links = support.index(events)[pid]
            requirements = gaps.index(events)[pid]
            excluded = [e["ref"]["anchor"] for e in links if e["type"] == "link"]
            more = body.get("more") is True
            if more:
                previous = next(
                    (
                        e
                        for e in reversed(events)
                        if e["type"] in ("reading", "shortlist")
                        and e["pair_id"] == pid
                        and e["id"] == body.get("previous")
                    ),
                    None,
                )
                check(
                    previous
                    and not previous.get("more")
                    and previous["basis_revision"] == len(links)
                    and previous["gap_revision"] == len(requirements),
                    support.CHANGED,
                )
                excluded.extend(previous["ranges"])
            side = body.get("side")
            purpose = body.get("purpose")
            semantic = body.get("semantic") is True
        result = self.index.search(
            snap,
            ends,
            identity=context,
            excluded=excluded,
            semantic=semantic,
            side=side,
            purpose=purpose,
            more=more,
        )
        with self.core._transaction():
            _, current, events, other, proofs = self.selected(body, pid)
            check(
                other == ends
                and len(support.index(events)[pid]) == len(links)
                and len(gaps.index(events)[pid]) == len(requirements),
                support.CHANGED,
            )
            live = {
                current["units"][e["id"]]["source"]: proof[0] for e, proof in zip(ends, proofs, strict=True)
            }
            options = []
            for option in result["options"]:
                anchor = {k: option[k] for k in ("id", "start", "stop", "exact")}
                try:
                    scope.verify_anchor(current, anchor, live)
                except InputProblem:
                    continue
                options.append(option)
            for src in live.values():
                src.assert_current()
            ranges = [
                {
                    k: v[k]
                    for k in (
                        "id",
                        "start",
                        "stop",
                        "target",
                        "purpose",
                        "partial",
                        "side",
                        "rank",
                        "why",
                        "distance",
                    )
                }
                for v in options
            ]
            for item in result["summary"]:
                item["selected"] = sum(o["side"] == item["side"] for o in options)
            token = fingerprint(
                [
                    context,
                    pid,
                    len(links),
                    len(requirements),
                    ranges,
                    side,
                    purpose,
                    body.get("previous"),
                    semantic,
                ]
            )
            meta = dict(
                pair_id=pid,
                id=token,
                basis_revision=len(links),
                gap_revision=len(requirements),
                more=more,
                previous=body.get("previous") if more else None,
                side=side,
                purpose=purpose,
                ranges=ranges,
            )
            if not any(e["type"] == "shortlist" and e["id"] == token for e in events):
                self.event(body["run_id"], "shortlist", **meta, summary=result["summary"])
            return dict(result, options=options, **meta)

    def remember_expired(self, body):
        # Call after the failed user transaction has rolled back.
        with self.store._lock, self.db:
            rec, row, snap, _, _ = self.read(body)
            _, stale = scope.refresh(self.core, rec.project, snap)
            lost = sorted(set(stale) - snap.retired)
            if lost:
                self.event(row["id"], "expired", sources=lost)

    def handle(self, action, body):
        try:
            return self._handle(action, body)
        except InputProblem as exc:
            if str(exc) == scope.STALE and body.get("run_id"):
                self.remember_expired(body)
            raise

    def _handle(self, action, body):
        if action == "origins":
            return self.origins(body)
        if action == "open":
            return self.open(body)
        if action == "units":
            with self.store._lock:
                rec = self.records(body)
                return scope.options(self.core, rec.project, body)
        if action == "facts":
            return self.inspect_facts(body)
        if action == "suggest":
            return self.suggest(body)
        if action == "create":
            return self.create(body)
        if action == "get":
            return self.get(body)
        if action == "export":
            from .offline import pack

            check(body.get("confirmed") is True, "回放包含所选原话和研究者意见，请确认导出。")
            return pack(self.get(body, export=True))
        check(
            action in ("pair", "locate", "decision", "promote", "attach", "withdraw", "suggest")
            or action in gaps.ACTIONS,
            "请检查核对操作。",
        )
        rid = string(body.get("run_id"), 64, required=True)
        pair_id = string(body.get("pair_id"), 64, required=True) if action != "pair" else None
        with self.core._transaction():
            rec, snap, events, ends, proofs = self.selected(body, pair_id)
            history = support.index(events)[pair_id]
            requirements = gaps.index(events)[pair_id]
            if action in gaps.ACTIONS or action in ("attach", "withdraw", "decision", "promote"):
                gaps.verify_version(body, requirements)
            if (
                action in ("attach", "withdraw")
                or action in gaps.ACTIONS
                or (history and action in ("decision", "promote"))
            ):
                check(
                    type(body.get("basis_revision")) is int and body["basis_revision"] == len(history),
                    support.CHANGED,
                )
            if action in gaps.ACTIONS:
                gaps.update(self, action, body, pair_id, ends, snap, events, history, rec.project)
            elif action == "attach":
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
                            fact_record=facts.record(
                                facts.analyze(snap, ends, latest, run=rid, pair=pair_id, history=requirements)
                            ),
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
                choice = body.get("choice") if action == "decision" else (active or {}).get("choice")
                if choice in gaps.FINAL:
                    missing, must = gaps.state_for(requirements, set(deps))
                    check(not missing and must <= set(deps), gaps.REQUIRED)
                    if action == "promote":
                        check(active.get("requirements", 0) == gaps.binding(requirements), gaps.CHANGED)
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
                        requirements=gaps.binding(requirements),
                        note=note,
                        depends=deps,
                        fact_record=facts.record(
                            facts.analyze(snap, ends, refs, run=rid, pair=pair_id, history=requirements)
                        )
                        if choice != "undo"
                        else None,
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
            requirements=active.get("requirements", 0),
            reason=reason,
            receipt=receipt,
            depends=active.get("depends", []),
        )
