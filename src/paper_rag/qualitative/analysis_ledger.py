"""Append-only task receipts and human decisions, distinct from formal coding."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict

from paper_rag.evidence_store import check, encode, fingerprint, string
from paper_rag.qualitative import insights
from paper_rag.qualitative.analysis_scope import BAD_SCOPE, OUTCOMES, Read
from paper_rag.qualitative.codes import OPEN, STALE, Book, clean_name, key, now

BAD_BATCH = "这批回交不完整或编号重复，整批未保存。请按领取清单逐项回交。"
BAD_QUOTE = "引用与所领原句或位置不符。请按本片文字从零重新计算起止位置，整批未保存。"
BAD_REPLY = "仅可提交本批的候选与简短理由。请检查字段、版本和编码，未写入正式结果。"
DUPLICATE = "这个请求编号或批次已使用，内容与原回执不同。请先查看进度。"


def fields(obj, required, optional=()):
    check(
        isinstance(obj, dict)
        and set(required) <= obj.keys() <= set(required) | set(optional),
        BAD_REPLY,
    )


def validate_reply(plan, batch, rows, read=None):
    """The same structural checks apply to restored receipts. At intake also
    require a verbatim slice from the frozen edition before inserting anything.
    """
    expected = plan["batches"][batch]
    check(isinstance(rows, list) and len(rows) == len(expected), BAD_BATCH)
    index = {u["unit"]: u for u in plan["units"]}
    seen = set()
    for r in rows:
        fields(r, ("unit", "source_revision", "outcome", "proposals"), ("reason",))
        k = r["unit"]
        check(isinstance(k, str) and k in expected and k not in seen, BAD_BATCH)
        seen.add(k)
        u = index[k]
        check(r["source_revision"] == u["revision"], BAD_REPLY)
        text = read.piece(k)[0] if read else None
        ps = r["proposals"]
        check(
            r["outcome"] in OUTCOMES
            and isinstance(ps, list)
            and len(ps) <= 100
            and (r["outcome"] == "suggest") == bool(ps),
            BAD_REPLY,
        )
        string(
            r.get("reason", ""),
            1000,
            required=r["outcome"] in ("needs_context", "uncertain"),
        )
        unique = set()
        for p in ps:
            fields(
                p, ("start", "stop", "quote", "reason"), ("code", "new", "countercheck")
            )
            a, b, quote = p["start"], p["stop"], p["quote"]
            check(
                type(a) is int
                and type(b) is int
                and 0 <= a < b <= u["stop"] - u["start"]
                and isinstance(quote, str)
                and quote.strip()
                and len(quote) == b - a,
                BAD_QUOTE,
            )
            check(text is None or text[a:b] == quote, BAD_QUOTE)
            if plan["documents"][u["source"]]["edition"] == "scan":
                check(
                    a == 0 and b == u["stop"] - u["start"],
                    "已核验的影印引文须引用整条。",
                )
            string(p["reason"], 1500, required=True)
            string(p.get("countercheck", ""), 1000)
            check(("code" in p) != ("new" in p), BAD_REPLY)
            if "new" in p:
                check(plan["stage"] == "open", BAD_REPLY)
                fields(p["new"], ("name", "definition"))
                name = key(clean_name(p["new"]["name"]))
                string(p["new"]["definition"], 2000, required=True)
            else:
                check(
                    isinstance(p["code"], str) and p["code"] in plan["codes"], BAD_REPLY
                )
                name = p["code"]
            unique_key = (a, b, "new" in p, name)
            check(unique_key not in unique, BAD_REPLY)
            unique.add(unique_key)
    check(seen == set(expected), BAD_BATCH)


def results(receipts):
    """A non-coding response also has a reviewable identity."""
    for b, r in receipts.items():
        for row in r["result"]["units"]:
            for i, p in enumerate(row["proposals"] or [None]):
                yield (
                    f"{row['unit']}.{i + 1}",
                    {
                        "batch": b,
                        "turn": r["turn"],
                        "unit": row["unit"],
                        "outcome": row["outcome"],
                        "reason": row.get("reason", ""),
                        "proposal": p,
                    },
                )


class Ledger:
    def __init__(self, rec, task):
        self.rec, self.db, self.sid = rec, rec.db, rec.sid
        self.id = string(task, 32, required=True)
        self.row = rec.one("SELECT * FROM qa_tasks WHERE space_id=? AND id=?", self.id)
        self.plan = json.loads(self.row["plan"])
        self.grants = rec.rows(
            "SELECT * FROM qa_grants WHERE space_id=? AND task=? ORDER BY turn", self.id
        )
        self.turn = len(self.grants)
        self.receipts = {
            r["batch"]: {**r, "result": json.loads(r["result"])}
            for r in rec.rows(
                "SELECT * FROM qa_receipts WHERE space_id=? AND task=? ORDER BY rowid",
                self.id,
            )
        }
        self.deliveries = rec.rows(
            "SELECT * FROM qa_deliveries WHERE space_id=? AND task=? ORDER BY rowid",
            self.id,
        )
        self.decisions = defaultdict(list)
        for r in rec.rows(
            """SELECT candidate,rev,decision,details,stamp FROM qa_decisions
              WHERE space_id=? AND task=? ORDER BY rev""",
            self.id,
        ):
            r["details"] = json.loads(r["details"])
            self.decisions[r["candidate"]].append(r)
        self.remaining = [b for b in self.plan["batches"] if b not in self.receipts]
        self.uncertain = sorted(
            {d["batch"] for d in self.deliveries} & set(self.remaining)
        )

    def bump(self):
        self.db.execute(
            "UPDATE qa_tasks SET rev=rev+1 WHERE space_id=? AND id=?",
            (self.sid, self.id),
        )

    def audit(self, event, data=None, turn=None):
        self.db.execute(
            "INSERT INTO qa_audit VALUES(?,?,?,?,?,?)",
            (self.sid, self.id, turn or self.turn, event, encode(data or {}), now()),
        )

    def coverage(self):
        plan = self.plan
        done = set(self.receipts)
        sent = {d["batch"] for d in self.deliveries}
        groups = defaultdict(set)
        for u in plan["units"]:
            groups[u["group"]].add(u["batch"])
        statuses = Counter(
            row["outcome"]
            for r in self.receipts.values()
            for row in r["result"]["units"]
        )
        review = Counter()
        proposals = 0
        for k, candidate in results(self.receipts):
            decision = self.decisions.get(k)
            review[decision[-1]["decision"] if decision else "pending"] += 1
            proposals += bool(candidate["proposal"])
        return {
            "total": len(groups),
            "delivered": sum(bs <= sent for bs in groups.values()),
            "received": sum(bs <= done for bs in groups.values()),
            "partial": sum(
                bool(bs & done) and not bs <= done for bs in groups.values()
            ),
            "pieces": len(plan["units"]),
            "returned_pieces": sum(statuses.values()),
            "batches": len(plan["batches"]),
            "sent_batches": len(sent),
            "received_batches": len(done),
            "unknown_batches": self.uncertain,
            "outcomes": dict(statuses),
            "proposals": proposals,
            "decisions": dict(review),
            "pending": review["pending"] + review["defer"],
            "processed": sum(
                n for status, n in review.items() if status not in ("pending", "defer")
            ),
            "remaining": self.remaining,
        }

    def summary(self, active):
        p = self.plan
        return {
            "id": self.id,
            "question": p["question"],
            **insights.selection(p),
            "stage": p["stage"],
            "mode": p["mode"],
            "context": p["context"],
            "rev": self.row["rev"],
            "stamp": self.row["stamp"],
            "coverage": self.coverage(),
            "recipient": self.grants[-1]["recipient"],
            "active": active,
            "finished": bool(self.row["finished"]),
            "synthesized": bool(
                self.rec.rows(
                    "SELECT 1 FROM qa_insights WHERE space_id=? AND task=? LIMIT 1",
                    self.id,
                )
            )
            if p.get("goals")
            else False,
            "requested": p["requested"],
            "excluded": p["excluded"],
        }

    def details(self, active):
        from paper_rag.qualitative.curation import aliases, current_alias, identity

        held = aliases(self.rec)
        entries = []
        units = {u["unit"]: u for u in self.plan["units"]}
        for k, r in results(self.receipts):
            u = units[r["unit"]]
            concept = (r["proposal"] or {}).get("new")
            mapping = held.get(identity(concept)) if concept else None
            entries.append(
                dict(
                    id=k,
                    **r,
                    history=self.decisions.get(k, []),
                    recommended=mapping["code_id"] if current_alias(mapping) else None,
                    item=u["item"],
                    source=u["source"],
                    recipient=self.grants[r["turn"] - 1]["recipient"],
                )
            )
        return dict(
            **self.summary(active),
            candidates=entries,
            insights=insights.list_items(self),
            manifest=[
                {
                    "unit": u["unit"],
                    "source": u["source"],
                    "group": u["group"],
                    "batch": u["batch"],
                    "edition": self.plan["documents"][u["source"]]["edition"],
                    "title": self.plan["documents"][u["source"]]["path"].split("/")[-1],
                    "state": "已核收"
                    if u["batch"] in self.receipts
                    else "已交付，待回交"
                    if u["batch"] in self.uncertain
                    else "未交付",
                }
                for u in units.values()
            ],
            codes=self.plan["codes"],
            grants=[
                {
                    "turn": g["turn"],
                    "recipient": g["recipient"],
                    "batches": json.loads(g["batches"]),
                    "stamp": g["stamp"],
                }
                for g in self.grants
            ],
            deliveries=[
                {k: d[k] for k in ("batch", "turn", "stamp")} for d in self.deliveries
            ],
            receipts=[
                {
                    "batch": b,
                    "stamp": r["stamp"],
                    "turn": r["turn"],
                    "model": r["result"].get("model", ""),
                }
                for b, r in self.receipts.items()
            ],
            audit=[
                dict(**a, data=json.loads(a["details"]))
                for a in self.rec.rows(
                    "SELECT turn,event,details,stamp FROM qa_audit WHERE space_id=? AND task=? ORDER BY rowid",
                    self.id,
                )
            ],
        )

    def receive(self, read, request):
        fields(
            request,
            ("batch", "attempt", "request_id", "codebook_revision", "units"),
            ("model",),
        )
        b = request["batch"]
        check(isinstance(b, str) and b in self.plan["batches"], BAD_BATCH)
        rid = request["request_id"]
        check(
            isinstance(rid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", rid),
            BAD_REPLY,
        )
        string(request.get("model", ""), 100)
        digest = fingerprint({"model": "", **request})
        matches = [
            r for r in self.receipts.values() if r["request"] == rid or r["batch"] == b
        ]
        if matches:
            check(
                len(matches) == 1
                and matches[0]["turn"] == self.turn
                and matches[0]["digest"] == digest,
                DUPLICATE,
            )
            return {"accepted": True, "repeated": True, "batch": b}
        check(
            any(
                d["batch"] == b
                and d["turn"] == self.turn
                and d["attempt"] == request["attempt"]
                for d in self.deliveries
            ),
            BAD_BATCH,
        )
        check(request["codebook_revision"] == self.plan["codebook_revision"], BAD_REPLY)
        validate_reply(self.plan, b, request["units"], read)
        read.verify()
        self.db.execute(
            "INSERT INTO qa_receipts VALUES(?,?,?,?,?,?,?,?)",
            (
                self.sid,
                self.id,
                b,
                self.turn,
                rid,
                digest,
                encode({"units": request["units"], "model": request.get("model", "")}),
                now(),
            ),
        )
        self.bump()
        return {"accepted": True, "repeated": False, "batch": b}

    def decide(self, api, body):
        cid = string(body.get("candidate"), 64, required=True)
        entry = dict(results(self.receipts)).get(cid)
        check(entry, BAD_SCOPE)
        p = entry["proposal"]
        mode = body.get("decision")
        check(mode in ("accept", "reject", "defer", "revoke", "checked"), BAD_SCOPE)
        prior = self.decisions.get(cid)
        # Concurrent deliveries do not invalidate an unrelated human review.
        if "decision_rev" in body:
            check(
                type(body["decision_rev"]) is int
                and body["decision_rev"] == len(prior or []),
                "这条建议已有新的人工决定。原记录已保留，请刷新后重新核对。",
            )
        else:
            check(body.get("rev") == self.row["rev"], STALE)
        last = prior[-1] if prior else None
        active = last and last["decision"] == "accept"
        check(bool(active) == (mode == "revoke"), "请先撤回已采纳的赋码，再重新判断。")
        details = {"note": string(body.get("note", ""), 2000)}
        book = Book(self.rec)
        if mode == "accept":
            check(
                p is not None and body.get("confirmed") is True,
                "请核对原句和目标编码后确认。",
            )
            read = Read(api, self.rec, self.plan)
            data, nature = read.approval(entry["unit"], p)
            target = body.get("target")
            if target is not None:
                code = book.selected(target)
            elif body.get("new") is not None:
                new = body["new"]
                fields(new, ("name", "definition"))
                code = book.create(
                    {"name": new["name"], "definition": new["definition"]}
                )
            elif "code" in p:
                code = book.selected(self.plan["codes"][p["code"]])
            else:
                code = book.create(p["new"])
            check(code["state"] in OPEN, STALE)
            saved = self.rec.save(data, {"nature": nature})
            item = self.rec.item(saved["id"])
            check(
                item["selector"] == data["selector"] and item["exact"] == data["exact"],
                STALE,
            )
            check(
                book.assign(
                    item,
                    {"codes": [code], "memo": details["note"]},
                    action="人工采纳助手建议",
                ),
                "这处原句已有该编码。原判断未覆盖，请退回重复建议或选择其他编码。",
            )
            read.verify()
            mark = book.mark(item["id"], code["id"])
            details.update(
                item=item["id"],
                code=code["id"],
                name=code["name"],
                definition=code["definition"],
                mark_rev=mark["rev"],
                code_rev=code["rev"],
            )
            self.db.execute(
                "INSERT OR IGNORE INTO qa_task_links VALUES(?,?,?)",
                (self.sid, self.id, item["id"]),
            )
            self.rec.touch()
        elif mode == "revoke":
            check(body.get("confirmed") is True, "请先确认撤回。")
            prev = last["details"]
            code = book.code(prev["code"])
            mark = book.mark(prev["item"], prev["code"])
            check(
                mark and mark["active"] and mark["rev"] == prev["mark_rev"],
                "原赋码已另行修改或撤回，当前判断已保留。请从原句核对。",
            )
            book.change_mark(
                self.rec.item(prev["item"]),
                {"code": code, "mark_rev": mark["rev"], "mode": "withdraw"},
            )
            self.rec.touch()
        elif mode == "checked":
            check(p is None, BAD_REPLY)
        self.db.execute(
            "INSERT INTO qa_decisions VALUES(?,?,?,?,?,?,?,?)",
            (
                self.sid,
                self.id,
                entry["batch"],
                cid,
                len(prior or []) + 1,
                mode,
                encode(details),
                now(),
            ),
        )
        self.bump()
        return {"decision": mode, **details}


def validate_tasks(db):
    """Check the frozen frame, attempt provenance and decision history before switching libraries."""
    from paper_rag.evidence_resolver import LABELS, relative
    from paper_rag.qualitative import focus
    from paper_rag.qualitative.analysis_scope import STAGES

    for row in db.execute("SELECT * FROM qa_tasks"):
        sid, task = row["space_id"], row["id"]
        check(re.fullmatch(r"[0-9a-f]{32}", task))
        args = (sid, task)
        p = json.loads(row["plan"])
        check(
            fingerprint(p) == row["digest"]
            and p["mode"] in ("full", "excerpts")
            and p["stage"] in STAGES
        )
        check(type(p["context"]) is bool and p["units"] and p["batches"])
        string(p["question"], 2000, required=True)
        check(fingerprint(p["codes"])[:20] == p["codebook_revision"])
        for c in p["codes"].values():
            code = db.execute(
                "SELECT data FROM qa_versions WHERE space_id=? AND code_id=? AND rev=?",
                (sid, c["id"], c["rev"]),
            ).fetchone()
            check(code and all(json.loads(code[0]).get(k) == v for k, v in c.items()))
        for k in p["cases"]:
            check(
                db.execute(
                    "SELECT 1 FROM qa_cases WHERE space_id=? AND id=?", (sid, k)
                ).fetchone()
            )
        for src in p["documents"].values():
            check(src["edition"] in LABELS and src["kb"] in ("primary", "theory"))
            relative(src["path"])
        focus.validate(p)
        groups = set()
        batches = defaultdict(list)
        linked = set()
        for n, u in enumerate(p["units"], 1):
            check(u["unit"] == f"U{n}" and u["source"] in p["documents"])
            check(0 <= u["start"] < u["stop"] and u["index"] >= 0)
            extra = "focus" in p and u["group"] > p["focus"]["selected"]
            check((u["item"] is None) == (p["mode"] == "full" and not extra))
            if u["item"]:
                linked.add(u["item"])
            doc = p["documents"][u["source"]]
            check(
                u["revision"]
                == fingerprint(
                    [
                        doc["version"],
                        u["index"],
                        u["start"],
                        u["stop"],
                        u["item"],
                        u["proof"],
                    ]
                )[:20]
            )
            groups.add(u["group"])
            batches[u["batch"]].append(u["unit"])
        check(batches == p["batches"] and groups == set(range(1, p["groups"] + 1)))
        grants = db.execute(
            "SELECT * FROM qa_grants WHERE space_id=? AND task=? ORDER BY turn", args
        ).fetchall()
        check(grants)
        received = {}
        for n, g in enumerate(grants, 1):
            allowed = json.loads(g["batches"])
            check(
                g["turn"] == n
                and set(allowed) == batches.keys() - received.keys()
                and len(set(allowed)) == len(allowed)
            )
            for (b,) in db.execute(
                "SELECT batch FROM qa_deliveries WHERE space_id=? AND task=? AND turn=?",
                (*args, n),
            ):
                check(b in allowed)
            for receipt in db.execute(
                "SELECT * FROM qa_receipts WHERE space_id=? AND task=? AND turn=?",
                (*args, n),
            ):
                batch = receipt["batch"]
                check(batch in allowed)
                result = json.loads(receipt["result"])
                attempt = db.execute(
                    """SELECT attempt FROM qa_deliveries WHERE space_id=? AND task=?
                      AND batch=? AND turn=?""",
                    (*args, batch, n),
                ).fetchone()
                check(
                    attempt
                    and receipt["digest"]
                    == fingerprint(
                        dict(
                            batch=batch,
                            attempt=attempt[0],
                            request_id=receipt["request"],
                            codebook_revision=p["codebook_revision"],
                            **result,
                        )
                    )
                )
                validate_reply(p, batch, result["units"])
                received[batch] = {"result": result, "turn": n}
        check(not row["finished"] or len(received) == len(batches))
        candidates = dict(results(received))
        last = Counter()
        for d in db.execute(
            "SELECT * FROM qa_decisions WHERE space_id=? AND task=? ORDER BY rev", args
        ):
            k = d["candidate"]
            check(
                k in candidates
                and d["batch"] == candidates[k]["batch"]
                and d["rev"] == last[k] + 1
            )
            last[k] = d["rev"]
            check(d["decision"] in ("accept", "reject", "defer", "revoke", "checked"))
            details = json.loads(d["details"])
            if d["decision"] == "accept":
                linked.add(details["item"])
                check(
                    db.execute(
                        "SELECT 1 FROM qa_versions WHERE space_id=? AND code_id=? AND rev=?",
                        (sid, details["code"], details["code_rev"]),
                    ).fetchone()
                )
        linked.update(insights.validate_archive(db, sid, task, p, received))
        current = {
            i
            for (i,) in db.execute(
                "SELECT item_id FROM qa_task_links WHERE space_id=? AND task=?", args
            )
        }
        existing = {
            i
            for (i,) in db.execute(
                """SELECT id FROM evidence_items WHERE space_id=?
                   AND id IN (SELECT value FROM json_each(?))""",
                (sid, encode(sorted(linked))),
            )
        }
        check(existing == current)
