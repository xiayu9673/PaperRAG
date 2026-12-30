"""Studio is the only authority. The MCP side is a closed set of leased tools."""

from __future__ import annotations

import re
import secrets
import sys
import time
from pathlib import Path

from paper_rag.evidence_store import Records, check, encode, fingerprint, string
from paper_rag.feedback import InputProblem
from paper_rag.qualitative import focus, insights
from paper_rag.qualitative.analysis_ledger import Ledger, fields
from paper_rag.qualitative.analysis_scope import (
    BAD_SCOPE,
    STALE_BOOK,
    STALE_SOURCE,
    Read,
    files,
    make_plan,
    public_codes,
)
from paper_rag.qualitative.codes import STALE, now, uid

DENIED = "当前连接未获授权或已失效。请重新领取连接码，在工作台核对范围并授权。"
AGAIN = "这批材料可能已交付，尚未收到回执。请核对后再授权重发。"
EXPIRED = "任务范围已变化或预览已过期，请重新预览。"
IDLE = 1800
LIFETIME = 7200


class Analysis:
    def __init__(self, api):
        self.api = api
        self.pending = {}
        self.live = {}

    def expire(self):
        t = time.monotonic()
        self.pending = {c: p for c, p in self.pending.items() if p[0] > t}
        self.live = {
            k: g for k, g in self.live.items() if min(g["idle"], g["limit"]) > t
        }

    def active(self, rec, task):
        return any(
            g["scope"] == rec.scope and g["task"] == task for g in self.live.values()
        )

    def stop(self, sid, task):
        self.live = {
            k: g
            for k, g in self.live.items()
            if g["scope"]["space_id"] != sid or g["task"] != task
        }

    def preview(self, rec, body):
        recipient = string(body.get("recipient", ""), 100, required=True)
        if body.get("task"):
            task = Ledger(rec, body["task"])
            check(
                task.remaining and not task.row["finished"],
                "所有批次都已核收，无需重复发送。",
            )
            plan = task.plan
            batches = task.remaining
            repeat = task.uncertain
            rev = task.row["rev"]
            task_id = task.id
        else:
            plan = (
                focus.build(self.api, rec, body)
                if "focus" in body
                else make_plan(self.api, rec, body)
            )
            batches = list(plan["batches"])
            repeat = []
            rev = 0
            task_id = None
        read = Read(self.api, rec, plan)
        selected = [u for u in plan["units"] if u["batch"] in batches]
        views = [read.view(u["unit"], local=True) for u in selected]
        if "focus" in plan:
            for v in views:
                v["supplement"] = v["group"] > plan["focus"]["selected"]
        read.verify()
        ticket = self.api.remember(
            "analysis", rec, (task_id, rev, plan, recipient, batches, repeat)
        )
        return {
            "ticket": ticket,
            "recipient": recipient,
            "question": plan["question"],
            **insights.selection(plan),
            "stage": plan["stage"],
            "mode": plan["mode"],
            "groups": len({u["group"] for u in selected}),
            "total": plan["groups"],
            "chars": sum(len(v["text"]) for v in views),
            "context_chars": sum(len(t) for v in views for t in v["context"].values()),
            "batches": batches,
            "repeat": repeat,
            "units": views,
            "codes": public_codes(plan),
            "requested": plan["requested"],
            "excluded": plan["excluded"],
            "context": plan["context"],
            "switching": self.active(rec, task_id),
            **focus.progress(plan, set(plan["batches"]) - set(batches)),
        }

    def grant(self, rec, body):
        check(body.get("confirmed") is True, "请先核对接收方和本次交付内容。")
        task_id, rev, plan, recipient, batches, repeat = self.api.recall(
            "analysis", rec, body
        )
        check(not repeat or body.get("resend") is True, AGAIN)
        code = string(body.get("code", ""), 32).upper()
        check(
            code in self.pending,
            "连接码无效或已过期，请让助手重新领取，再回到这里授权。",
        )
        if task_id:
            old = Ledger(rec, task_id)
            check(
                old.row["rev"] == rev
                and old.remaining == batches
                and old.uncertain == repeat,
                EXPIRED,
            )
            turn = old.turn + 1
        else:
            if "focus" in plan:
                focus.check_origin(rec, plan)
            task_id = uid()
            turn = 1
        read = Read(self.api, rec, plan)
        for b in batches:
            for unit in plan["batches"][b]:
                read.piece(unit)
        read.verify()
        self.expire()
        check(code in self.pending, DENIED)
        session = self.pending[code][1]
        check(session not in self.live, DENIED)
        if not rev:
            rec.db.execute(
                "INSERT INTO qa_tasks(space_id,id,plan,digest,stamp) VALUES(?,?,?,?,?)",
                (rec.sid, task_id, encode(plan), fingerprint(plan), now()),
            )
            rec.db.executemany(
                "INSERT INTO qa_task_links VALUES(?,?,?)",
                [
                    (rec.sid, task_id, i)
                    for i in {u["item"] for u in plan["units"] if u["item"]}
                ],
            )
        else:
            old.audit("改由新授权继续")
            old.bump()
        rec.db.execute(
            "INSERT INTO qa_grants VALUES(?,?,?,?,?,?)",
            (rec.sid, task_id, turn, recipient, encode(batches), now()),
        )
        t = time.monotonic()
        grant = {
            "scope": rec.scope,
            "binding": self.api.ticket_binding(rec, body),
            "task": task_id,
            "turn": turn,
            "batches": batches,
            "files": read.stamps(),
            "idle": t + IDLE,
            "limit": t + LIFETIME,
        }
        return code, session, grant

    def studio(self, action, body):
        store = self.api.store
        db = store._conn
        self.expire()
        with store._lock, db:
            if action in (
                "grant",
                "decide",
                "revoke",
                "delete",
                "close",
                "insight-decide",
            ):
                db.execute("BEGIN IMMEDIATE")
            rec = Records(db, self.api.engine.config, body)
            if action == "list":
                tasks = [
                    Ledger(rec, x["id"]).summary(self.active(rec, x["id"]))
                    for x in rec.rows(
                        "SELECT id FROM qa_tasks WHERE space_id=? ORDER BY stamp DESC"
                    )
                ]
                return {
                    "tasks": tasks,
                    "python": str(Path(sys.executable).absolute()),
                    "serial": rec.serial,
                }
            if action == "files":
                return {"files": files(self.api, rec)}
            if action == "preview":
                return self.preview(rec, body)
            if action == "grant":
                code, session, grant = self.grant(rec, body)
                # Publish the in-memory lease only after its local audit record commits.
                db.commit()
                self.api.tickets.pop(body["ticket"], None)
                self.pending.pop(code, None)
                self.stop(rec.sid, grant["task"])
                self.live[session] = grant
                return {"id": grant["task"], "turn": grant["turn"]}
            if action == "pulse":
                task = string(body.get("task"), 32, required=True)
                return {
                    **rec.one(
                        "SELECT rev FROM qa_tasks WHERE space_id=? AND id=?", task
                    ),
                    "active": self.active(rec, task),
                }
            t = Ledger(rec, body.get("task"))
            if action == "focus":
                return focus.queue(self.api, t, body)
            if action == "detail":
                return dict(
                    t.details(self.active(rec, t.id)),
                    **focus.progress(t.plan, t.receipts),
                )
            if action == "source":
                read = Read(self.api, rec, t.plan)
                unit = string(body.get("unit"), 32)
                check(unit in read.units, BAD_SCOPE)
                data = read.view(unit, local=True)
                read.verify()
                return data
            if action in ("insight-view", "insight-decide"):
                return insights.review(self.api, t, body, view=action == "insight-view")
            if action == "decide":
                return t.decide(self.api, body)
            check(
                action in ("revoke", "delete", "close")
                and body.get("confirmed") is True
            )
            if action == "delete":
                check(t.row["rev"] == body.get("rev"), STALE)
                db.execute(
                    "DELETE FROM qa_tasks WHERE space_id=? AND id=?", (rec.sid, t.id)
                )
            else:
                if action == "close":
                    check(
                        not t.remaining and not t.row["finished"],
                        "仍有未回交批次，不能标记完成。",
                    )
                    db.execute(
                        "UPDATE qa_tasks SET finished=1 WHERE space_id=? AND id=?",
                        (rec.sid, t.id),
                    )
                else:
                    check(body.get("turn") == t.turn, "本次授权已变更。请刷新后确认。")
                t.audit("本机核收完成" if action == "close" else "停止授权")
                t.bump()
            self.stop(rec.sid, t.id)
            return {"ok": True}

    def bridge(self, body):
        self.expire()
        session = body.get("session")
        check(
            isinstance(session, str) and re.fullmatch("[0-9a-f]{64}", session), DENIED
        )
        name = body.get("tool")
        check(isinstance(name, str), DENIED)
        lease = self.live.get(session)
        if not lease:
            check(name == "claim_analysis_task", DENIED)
            fields(body, ("tool", "session"))
            code = next((c for c, p in self.pending.items() if p[1] == session), None)
            if not code:
                check(len(self.pending) < 128, DENIED)
                code = secrets.token_hex(6).upper()
                while code in self.pending:
                    code = secrets.token_hex(6).upper()
                self.pending[code] = (time.monotonic() + 300, session)
            return {
                "authorized": False,
                "connection_code": code,
                "message": "请将此连接码交给研究者在工作台授权，五分钟内有效。授权前请勿读取材料。",
            }
        store = self.api.store
        db = store._conn
        with store._lock:
            try:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    check(self.api.live(lease), DENIED)
                    rec = Records(db, self.api.engine.config, lease["scope"])
                    t = Ledger(rec, lease["task"])
                    check(not t.row["finished"] and lease["turn"] == t.turn, DENIED)
                    if name == "claim_analysis_task":
                        fields(body, ("session", "tool"))
                    else:
                        check(body.get("task") == t.id, DENIED)
                    params = {
                        k: v
                        for k, v in body.items()
                        if k not in ("tool", "session", "task")
                    }
                    reply = self._tool(t, lease, name, params)
                    check(self.api.live(lease), DENIED)
                    clock = time.monotonic()
                    check(min(lease["idle"], lease["limit"]) > clock, DENIED)
            except InputProblem as err:
                if name == "submit_analysis_batch" and "t" in locals():
                    with db:
                        t.audit(
                            "整批拒收",
                            {
                                "reason": "请求编号冲突"
                                if "请求编号" in str(err)
                                else "回执未通过校验"
                            },
                        )
                if str(err) in (STALE_SOURCE, STALE_BOOK, DENIED):
                    if "t" in locals():
                        with db:
                            t.audit("授权已停止", {"reason": "来源或授权状态发生变化"})
                            t.bump()
                    self.live.pop(session, None)
                raise
        lease["idle"] = clock + IDLE
        if name == "finish_analysis_task":
            self.live.pop(session, None)
        return reply

    def _tool(self, t, lease, name, args):
        plan = t.plan
        read = Read(self.api, t.rec, plan)
        read.ensure_current(lease["files"])
        if name in ("claim_analysis_task", "get_analysis_plan"):
            fields(args, ())
            return {
                "authorized": True,
                "task": t.id,
                "question": plan["question"],
                "stage": plan["stage"],
                "mode": plan["mode"],
                **insights.selection(plan),
                "batches": [b for b in lease["batches"] if b in t.remaining],
                "codebook_revision": plan["codebook_revision"],
                "context": plan["context"],
                "instructions": focus.guidance(plan),
            }
        if name == "get_codebook":
            fields(args, ())
            return {
                "codebook_revision": plan["codebook_revision"],
                "codes": public_codes(plan),
            }
        if name == "propose_analysis_plan":
            fields(args, ("proposal",), ("query",))
            proposal = string(args["proposal"], 2000, required=True)
            data = {"proposal": proposal}
            if "query" in args:
                from paper_rag.qualitative.explore import assistant_draft

                data["query"] = assistant_draft(plan, lease["batches"], args["query"])
            t.audit("助手建议", data)
            t.bump()
            return {"recorded": True, "scope_changed": False}
        if name == "get_analysis_progress":
            fields(args, ())
            coverage = t.coverage()
            return {
                k: coverage[k]
                for k in (
                    "total",
                    "delivered",
                    "received",
                    "pieces",
                    "returned_pieces",
                    "remaining",
                )
            }
        if name == "finish_analysis_task":
            fields(args, (), ("insights",))
            check(not t.remaining, "仍有未回交批次，请先核对进度。")
            count = insights.submit(t, read, args.get("insights"))
            t.db.execute(
                "UPDATE qa_tasks SET finished=1,rev=rev+1 WHERE space_id=? AND id=?",
                (t.sid, t.id),
            )
            t.audit("助手已交齐")
            return {"finished": True, "received": plan["groups"], "insights": count}
        if name == "submit_analysis_batch":
            return t.receive(read, args)
        allowed = lease["batches"]
        if name == "get_analysis_batch":
            fields(args, (), ("batch",))
            available = [b for b in allowed if b in t.remaining]
            sent = {x["batch"]: x for x in t.deliveries if x["turn"] == t.turn}
            b = args.get("batch") or next((b for b in available if b not in sent), None)
            check(b and b in available, "请按进度表指定尚未交回的批次。")
            units = [read.view(k) for k in plan["batches"][b]]
            if "focus" in plan:
                for unit in units:
                    if unit["group"] > plan["focus"]["selected"]:
                        unit["supplement"] = True
            read.verify()
            if b in sent:
                attempt = sent[b]["attempt"]
            else:
                attempt = uid()
                t.db.execute(
                    "INSERT INTO qa_deliveries VALUES(?,?,?,?,?,?)",
                    (t.sid, t.id, b, t.turn, attempt, now()),
                )
                t.bump()
            t.audit("提供材料", {"batch": b, "repeat": b in sent})
            return {
                "task": t.id,
                "batch": b,
                "attempt": attempt,
                "codebook_revision": plan["codebook_revision"],
                "units": units,
            }
        if name == "get_analysis_context":
            fields(args, ("unit",))
            k = string(args["unit"], 32)
            check(plan["context"] and k in read.units, BAD_SCOPE)
            b = read.units[k]["batch"]
            check(
                b in allowed
                and b in t.remaining
                and any(x["batch"] == b and x["turn"] == t.turn for x in t.deliveries),
                BAD_SCOPE,
            )
            ctx = read.piece(k)[1]
            read.verify()
            t.audit("提供上下文", {"unit": k})
            return dict(unit=k, **ctx)
        if name == "preview_analysis_query":
            # Only dimensions explicitly visible in this lease, no free-form SQL.
            fields(args, (), ("case",))
            case = string(args.get("case", ""), 32)
            subset = [
                u
                for u in plan["units"]
                if u["batch"] in allowed
                and (not case or any(x[0] == case for x in u["cases"]))
            ]
            check(subset, BAD_SCOPE)
            return {
                "groups": len({u["group"] for u in subset}),
                "pieces": len(subset),
                "characters": sum(u["stop"] - u["start"] for u in subset),
            }
        check(False, BAD_SCOPE)
