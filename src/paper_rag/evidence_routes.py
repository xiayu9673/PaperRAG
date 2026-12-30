"""Studio actions. All short-lived credentials belong to this single active library."""

from __future__ import annotations

import re
import secrets
import threading
import time
from datetime import datetime

from starlette.responses import Response

from paper_rag import evidence_output as output
from paper_rag.evidence_resolver import (
    AMBIGUOUS,
    CHANGED,
    LABELS,
    UNVERIFIED,
    Resolver,
    relative,
)
from paper_rag.evidence_store import SCOPE, Records, binding, check, fingerprint, string
from paper_rag.feedback import InputProblem
from paper_rag.qualitative import service as coding_service
from paper_rag.qualitative.codes import Book, STALE, uid

EXPIRED = "预览已变化或已过期。请重新打开核对。"
DENIED = "当前没有这条记录的有效授权，请在研究证据中重新核对范围。"


class Evidence:
    def __init__(self, engine, review):
        self.engine, self.review = engine, review
        self.store = engine.studio_store
        self.lock = threading.RLock()
        self.tickets = {}
        self.pending = {}
        self.grants = {}
        from paper_rag.qualitative.analysis import Analysis
        self.analysis = Analysis(self)

    def live_binding(self, project):
        """A preview or grant belongs to this mount and this running library only."""
        cfg = self.engine.config
        try:
            ids = []
            for path in (cfg.index_dir, cfg.studio_db_path):
                st = path.stat()
                ids.append((st.st_dev, st.st_ino, getattr(st, "st_birthtime_ns", 0)))
            return fingerprint([
                self.store.research_library_id(), self.store.research_epoch(project),
                binding(cfg, project) if project else None, binding(cfg, ""), ids,
            ])
        except (OSError, InputProblem):
            raise InputProblem(EXPIRED) from None

    def live(self, grant):
        try:
            return self.live_binding(grant["scope"]["project"]) == grant["binding"]
        except InputProblem:
            return False

    def remember(self, purpose, records, data):
        while len(self.tickets) >= 256:
            self.tickets.pop(next(iter(self.tickets)))
        token = secrets.token_urlsafe(24)
        self.tickets[token] = (time.monotonic() + 900, purpose, records.scope, data,
                               self.live_binding(records.project))
        return token

    def recall(self, purpose, records, body):
        record = self.tickets.get(body.get("ticket"))
        check(
            record and record[0] > time.monotonic() and record[1] == purpose and record[2] == records.scope,
            EXPIRED,
        )
        self.ticket_binding(records, body)
        return record[3]

    def ticket_binding(self, records, body):
        """Recheck a recalled preview before activating its grant."""
        token = body["ticket"]
        expected = self.tickets[token][4]
        try:
            check(expected == self.live_binding(records.project), EXPIRED)
        except InputProblem:
            self.tickets.pop(token, None)
            raise
        return expected

    def handle(self, action, body):
        with self.lock:
            self.engine.reload_config_if_changed()
            if action == "analysis-bridge":
                return self.analysis.bridge(body)
            if action.startswith("qa/ai/"):
                return self.analysis.studio(action[6:], body)
            if action.startswith("qa/"):
                return coding_service.handle(self, action[3:], body)
            if action == "bridge":
                return self.bridge(body)
            db = self.store._conn
            with self.store._lock, db:
                if action == "impact":
                    counts = {}
                    for name, table in (("total", "items"), ("topics", "topics"), ("uses", "uses")):
                        counts[name] = db.execute(
                            f"""SELECT count(*) FROM evidence_{table} e
                            JOIN evidence_spaces s ON s.id=e.space_id WHERE s.project=?""",
                            (body.get("project"),),
                        ).fetchone()[0]
                    for k in ("codes", "marks", "cases", "notes", "snapshots", "tasks", "arrangements", "aliases", "reconciliations", "queries", "readings", "panels", "panel_votes", "refi_imports"):
                        counts[k] = db.execute(
                            f"SELECT count(*) FROM qa_{k} q JOIN evidence_spaces s ON q.space_id=s.id WHERE s.project=?",
                            (body.get("project"),)).fetchone()[0]
                    counts["diagrams"] = db.execute(
                        """SELECT count(DISTINCT q.id) FROM qa_diagrams q JOIN evidence_spaces s
                           ON q.space_id=s.id WHERE s.project=?""", (body.get("project"),)).fetchone()[0]
                    counts["arguments"] = db.execute(
                        """SELECT count(DISTINCT q.id) FROM qa_arguments q JOIN evidence_spaces s
                           ON q.space_id=s.id WHERE s.project=?""", (body.get("project"),)).fetchone()[0]
                    counts["process"] = db.execute(
                        """SELECT count(DISTINCT q.id) FROM qa_process q JOIN evidence_spaces s
                           ON q.space_id=s.id WHERE s.project=?""", (body.get("project"),)).fetchone()[0]
                    counts["notebooks"] = db.execute(
                        "SELECT count(*) FROM research_notebooks n JOIN evidence_spaces s ON s.id=n.space_id WHERE s.project=?",
                        (body.get("project"),)).fetchone()[0]
                    return counts
                rec = Records(db, self.engine.config, body, create=action == "open")
                if action == "open":
                    return dict(**rec.scope, topics=rec.topics(), serial=rec.serial)
                if action in ("edit", "topics", "uses", "conflicts", "removal/confirm", "removal/preview"):
                    if action.startswith("removal/"):
                        if action.endswith("preview"):
                            info = rec.remove(body)
                            return dict(**info, ticket=self.remember("remove", rec, (rec.serial, body)))
                        serial, original = self.recall("remove", rec, body)
                        check(serial == rec.serial)
                        result = rec.remove(original, confirm=True)
                    else:
                        method = dict(edit=rec.edit, topics=rec.topic, uses=rec.use, conflicts=rec.conflict)[
                            action
                        ]
                        result = method(body)
                    rec.touch()
                    return result
            resolver = Resolver(self.engine, self.review, rec.project)
            if action == "prepare":
                return self.prepare(rec, resolver, body)
            if action == "items":
                return self.save(rec, resolver, body)
            if action in ("resolve", "recheck", "copy"):
                with self.store._lock:
                    item = rec.item(body.get("id"))
                proof = resolver.resolve(item, context=action == "resolve")
                if action == "resolve":
                    return dict(item=item, proof=proof)
                check(item["rev"] == body.get("rev"))
                if action == "copy":
                    check(proof["valid"], proof["reason"])
                    data = output.collect(resolver, [item], individual=True)
                    check(data["rows"], CHANGED)
                    row = data["rows"][0]
                    return dict(
                        text=row["quote"]
                        + "\n\n出处　"
                        + " · ".join(
                            [row["title"], row["edition"], row["location"], "版本 " + row["version"]]
                        )
                    )
                new = proof.get("available_proof")
                check(new and new["token"] == body.get("proof") and body.get("confirmed") is True, UNVERIFIED)
                with self.store._lock, db:
                    result = rec.bind_proof(item, {**item["selector"], "proof": new["token"]})
                    # An updated scan proof must not silently reconfirm its coding.
                    book = Book(rec)
                    op = uid()
                    for m in rec.rows("SELECT * FROM qa_marks WHERE space_id=? AND item_id=? AND active=1",item["id"]):
                        book.record(item["id"], book.code(m["code_id"]), "出处变更", active=True,
                                    rule=0, proof=m["proof_key"], memo=m["memo"], op=op)
                    rec.touch()
                    return result
            if action == "query":
                return self.query(rec, resolver, body)
            if action in ("output/preview", "output/render", "grant", "sessions", "revoke"):
                return self.writing(rec, resolver, action, body)
            raise InputProblem("请选择有效的证据操作。")

    def prepare(self, rec, resolver, body):
        kb, rel = body.get("kb"), relative(body.get("rel_path"))
        check(body.get("source_project") == (rec.project if kb == "primary" else ""), SCOPE)
        edition = body.get("edition", "")
        version = body.get("review_version", "")
        check(edition in ("", "original", "confirmed") and isinstance(version, str), CHANGED)
        if not edition and kb == "primary":
            with self.store._lock:
                tracked = self.store._conn.execute(
                    """SELECT 1 FROM review_documents WHERE project=?
                           AND relative_path=? AND active=1""",
                    (rec.project, rel),
                ).fetchone()
                kind = self.store.get_annotation(kb, rel, rec.project).get("material_kind")
            if tracked and kind in ("", "interview"):
                edition = "original"
        src = resolver.read(kb, rel, edition, version)
        if body.get("expected"):
            check(body["expected"] == src.rev, CHANGED)
        i = src.locate(body)
        ambiguous = i is None
        if ambiguous:
            i = 0
        block = src.unit(i)
        text = block["text"]
        start, stop = 0, 0
        hint = body.get("hint")
        if hint:
            string(hint, 16000)
            if hint in text and text.find(hint) == text.rfind(hint) and not ambiguous:
                start = text.index(hint)
                stop = start + len(hint)
            elif hint in text:
                ambiguous = True
        src.assert_current()
        selector = (kb, rel, src.edition, src.review_version, i, src.rev, fingerprint(text))
        return dict(
            ticket=self.remember("select", rec, selector),
            text=text,
            start=start,
            stop=stop,
            ambiguous=ambiguous,
            unmatched=bool(hint and not stop),
            location=block["location"],
            unit=i,
            total=src.total,
            edition=src.edition,
            label=LABELS[src.edition],
            nature=src.nature,
            speaker=block.get("speaker", ""),
            source_rev=src.rev,
            title=src.title,
        )

    def save(self, rec, resolver, body):
        kb, rel, edition, version, i, rev, block = self.recall("select", rec, body)
        src = resolver.read(kb, rel, edition, version)
        check(src.rev == rev and fingerprint(src.unit(i)["text"]) == block, CHANGED)
        data = src.selection(i, body.get("start"), body.get("stop"))
        check(body.get("exact") == data["exact"], AMBIGUOUS)
        if src.edition == "scan":
            proof, _ = src.proof(data)
            if body.get("proof"):
                check(proof and proof["token"] == body["proof"], UNVERIFIED)
            if proof:
                data["selector"]["proof"] = proof["token"]
        coding = body.get("coding")
        if coding is not None:
            check(isinstance(coding, dict) and coding.get("serial") == rec.serial, STALE)
            check(src.edition != "scan" or data["selector"].get("proof"), UNVERIFIED)
        src.assert_current()
        with self.store._lock, self.store._conn:
            self.store._conn.execute("BEGIN IMMEDIATE")
            current = Records(self.store._conn, self.engine.config, rec.scope)
            result = current.save(data, {"nature": src.nature, **body})
            if coding is not None:
                check(rec.serial == current.serial, STALE)
                item = current.item(result["id"])
                check(item["exact"] == data["exact"] and item["selector"] == data["selector"],
                      "该句已有旧版出处，请打开本篇摘录，重新核对后再编码。")
                result["added"] = Book(current).assign(item, coding)
            if not result["reused"] or result.get("added"):
                current.touch()
            return result

    def query(self, rec, resolver, body, *, coding=False):
        filters = body.get("filters", {})
        check(isinstance(filters, dict))
        offset = 0
        if body.get("cursor"):
            serial, key, offset = self.recall("page", rec, {"ticket": body["cursor"]})
            check(serial == rec.serial and key == fingerprint(filters), EXPIRED)
        with self.store._lock:
            result = rec.query(filters, offset=offset, coding=coding)
            if coding:
                Book(rec).describe(result["items"])
            else:
                from .research.collaboration import annotate_paper_uses
                result["topics"] = rec.topics()
                annotate_paper_uses(rec, result["items"])
        if offset + 50 < result["total"]:
            result["cursor"] = self.remember("page", rec, (rec.serial, fingerprint(filters), offset + 50))
        if body.get("verify"):
            for item in result["items"]:
                proof = resolver.resolve(item)
                item["status"] = {k: proof[k] for k in ("valid", "reason")}
        return result

    def writing(self, rec, resolver, action, body):
        self.expire()
        if action == "sessions":
            for session, grant in list(self.grants.items()):
                if grant["scope"] == rec.scope and not self.live(grant):
                    self.grants.pop(session)
            return dict(active=sum(g["scope"] == rec.scope for g in self.grants.values()))
        if action == "revoke":
            self.grants = {k: g for k, g in self.grants.items() if g["scope"] != rec.scope}
            return dict(active=0)
        if action == "output/preview":
            topic = string(body.get("topic_id", ""), 40)
            reasons = body.get("reasons") is True
            ids = body.get("ids")
            filters = body.get("filters", {})
            check(isinstance(filters, dict))
            if ids is not None:
                check(isinstance(ids, list) and 0 < len(ids) <= 2000 and all(isinstance(v, str) for v in ids))
            stamp = datetime.now().astimezone().isoformat(timespec="minutes")
        else:
            serial, topic, reasons, ids, filters, stamp, expected = self.recall("output", rec, body)
            check(serial == rec.serial, EXPIRED)
        with self.store._lock:
            title = (
                rec.one("SELECT title FROM evidence_topics WHERE space_id=? AND id=?", topic)["title"]
                if topic
                else "全部摘录"
            )
            items = rec.query({**filters, "topic_id": topic}, limit=None, ids=ids)["items"]
            if ids is not None:
                check(len(items) == len(set(ids)), "所选摘录不属于这一范围，请重新选择。")
        data = output.collect(resolver, items, topic, reasons=reasons)
        data.update(time=stamp, scope=title + (" · 已选范围" if ids is not None or filters else ""))
        digest = fingerprint(data)
        if action == "output/preview":
            args = rec.serial, topic, reasons, ids, filters, stamp, digest
            return dict(**data, ticket=self.remember("output", rec, args))
        check(expected == digest, EXPIRED)
        if action == "grant":
            code = string(body.get("code"), 12, required=True).upper()
            check(
                code in self.pending and data["rows"] and body.get("confirmed") is True,
                "请核对助手给出的本次连接码，并确认授权范围。",
            )
            # Recheck the original preview after resolving all excerpts.
            runtime = self.ticket_binding(rec, body)
            session = self.pending.pop(code)[1]
            self.grants[session] = dict(
                scope=rec.scope,
                binding=runtime,
                topic=topic,
                quotes=body.get("quotes") is True,
                allowed={
                    r["id"]: fingerprint(output.public_row(r, True) | {"rev": r["rev"]}) for r in data["rows"]
                },
                expires=time.monotonic() + 1800,
            )
            return dict(count=len(data["rows"]))
        fmt = body.get("fmt")
        raw = output.render(data, fmt)
        resolver.verify()
        if fmt == "text":
            return dict(text=raw.decode())
        return Response(
            raw,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="PaperRAG-evidence.{fmt}"',
                "Cache-Control": "no-store",
            },
        )

    def expire(self):
        now = time.monotonic()
        self.pending = {k: v for k, v in self.pending.items() if v[0] > now}
        self.grants = {k: v for k, v in self.grants.items() if v["expires"] > now}

    def bridge(self, body):
        self.expire()
        session, tool = body.get("session"), body.get("tool")
        check(
            isinstance(session, str)
            and re.fullmatch("[0-9a-f]{64}", session)
            and tool in ("list_evidence", "get_evidence"),
            DENIED,
        )
        grant = self.grants.get(session)
        if grant and not self.live(grant):
            self.grants.pop(session)
            grant = None
        if not grant:
            code = next((k for k, v in self.pending.items() if v[1] == session), None)
            if not code:
                check(len(self.pending) < 64, DENIED)
                code = secrets.token_hex(5).upper()
                self.pending[code] = (time.monotonic() + 300, session)
            return dict(
                authorized=False,
                message=f"请研究者在工作台的研究证据 → 写作预览中核对并授权。连接码 {code}，5 分钟有效。",
            )
        with self.store._lock:
            rec = Records(self.store._conn, self.engine.config, grant["scope"])
            if tool == "get_evidence":
                check(body.get("id") in grant["allowed"], DENIED)
                ids = [body["id"]]
            else:
                offset = body.get("offset", 0)
                check(type(offset) is int and 0 <= offset <= len(grant["allowed"]), DENIED)
                ids = list(grant["allowed"])[offset : offset + 20]
            items = rec.query({"topic_id": grant["topic"]}, ids=ids, limit=20)["items"]
        data = output.collect(Resolver(self.engine, self.review, rec.project), items, grant["topic"])
        rows = [
            output.public_row(r, grant["quotes"])
            for r in data["rows"]
            if fingerprint(output.public_row(r, True) | {"rev": r["rev"]}) == grant["allowed"][r["id"]]
        ]
        if not self.live(grant):
            self.grants.pop(session)
            raise InputProblem(DENIED)
        check(tool == "list_evidence" or rows, DENIED)
        grant["expires"] = time.monotonic() + 1800
        more = tool == "list_evidence" and offset + len(ids) < len(grant["allowed"])
        return dict(authorized=True, rows=rows, next_offset=offset + len(ids) if more else None)
