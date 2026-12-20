"""Single-use authorizations and restartable, separately recorded discovery and verification."""

from __future__ import annotations

import asyncio
import logging
import secrets
import sqlite3
import time
from dataclasses import dataclass

from paper_rag.evidence_store import SCOPE, check, fingerprint
from paper_rag.feedback import InputProblem
from paper_rag.review_eval import transport

from . import agent, comparison, decision, focused, gaps, review, scope, support
from .ledger import Ledger, action_scope

log = logging.getLogger(__name__)
CHANGED = "文稿、范围、客户端或执行进度已变化。请重新预览本轮发送范围。"
INTERRUPTED = "本轮未完成。请核对模型和连接后重新预览，已核验的批次仍保留。"


@dataclass
class Active:
    scope: dict
    plan: agent.Plan
    task_id: str
    attempt: str
    limit: int
    saved: set
    count: int = 0
    chars: int = 0
    stage: str = "准备核对"
    stopping: bool = False
    sending: asyncio.Task | None = None

    def stop(self):
        self.stopping = True
        if self.sending and self.plan.client.name != "api":
            self.sending.cancel()


class Consistency:
    def __init__(self, core, jobs, tracker, privacy=None):
        self.ledger = Ledger(core)
        self.ledger.privacy = privacy
        self.jobs = jobs
        self.tracker = tracker
        self.lock = asyncio.Lock()
        self.active = None
        self.task = None
        self.ticket = None
        self.timer = None

    def _expire(self, token):
        if self.ticket and self.ticket[0] == token:
            self.ticket = None

    def plan(self, body):
        try:
            return self._plan(body)
        except InputProblem as exc:
            if str(exc) == scope.STALE and body.get("run_id"):
                self.ledger.remember_expired(body)
            raise

    def _plan(self, body):
        if body.get("protocol") in focused.PROTOCOLS:
            name = body.get("client")
            model = body.get("model") or ("gemini-4-neon-high" if name == "antigravity" else "")
            client = transport.resolve(self.jobs, name, model)
            return focused.formulate(self.ledger, body, client, self.ledger.privacy)
        check(
            not body.get("privacy_session")
            and not body.get("projected")
            and body.get("fact_protocol") is None,
            "请从限定节选或完整阅读提交代号稿。",
        )
        target = None
        check(body.get("protocol") in (None, review.PROTOCOL), "核对协议已变化，请刷新后再试。")
        cited = body.get("protocol") == review.PROTOCOL
        with self.ledger.store._lock:
            if body.get("pair_id") is not None:
                check(cited and body.get("mode") == "local", "定向复核只能读取指定原话对。")
                snap, local, events, target = review.target_scope(self.ledger, body)
            else:
                check(not body.get("support_ids"), support.INVALID)
                _, _, snap, local, events = self.ledger.require_current(body)
        name = body.get("client")
        model = body.get("model")
        if name == "antigravity" and not model:
            model = "gemini-4-neon-high"
        client = transport.resolve(self.jobs, name, model)
        return agent.Plan(
            body, client, snap, local, events, reader=review.Reader(body, target) if cited else None
        )

    def status(self, body):
        active = self.active
        if not active or active.scope != action_scope(body):
            return {"running": False}
        return dict(
            running=True,
            stage=active.stage,
            stopping=active.stopping,
            current=active.count,
            limit=active.limit,
            completed=len(active.plan.judged),
            requested=len(active.plan.decisions()),
        )

    async def handle(self, action, body):
        if action == "status":
            return self.status(body)
        if action not in ("stop", "preview", "start"):
            reply = await asyncio.to_thread(self.ledger.handle, action, body)
            if action in ("create", "get"):
                reply["job"] = self.status(dict(body, run_id=reply["run_id"]))
            if "report" in reply and action != "export":
                reply["report"]["job"] = self.status(body)
            return reply
        async with self.lock:
            if action == "stop":
                check(self.active and self.active.scope == action_scope(body), SCOPE)
                self.active.stop()
                return dict(stopping=True)
            check(not self.active, "已有跨访谈核对正在运行，请先等待或停止该任务。")
            if action == "preview":
                plan = await asyncio.to_thread(self.plan, body)
                token = secrets.token_urlsafe(24)
                preview = plan.preview()
                if self.timer:
                    self.timer.cancel()
                self.ticket = (token, time.monotonic() + 300, action_scope(body), plan)
                self.timer = asyncio.get_running_loop().call_later(300, self._expire, token)
                return dict(ticket=token, **preview)
            check(body.get("confirmed") is True and self.ticket, "请先核对接收方和材料，再确认授权。")
            t, expiry, expected, old = self.ticket
            check(
                t == body.get("ticket") and action_scope(body) == expected and time.monotonic() < expiry,
                CHANGED,
            )
            self.ticket = None
            plan = await asyncio.to_thread(self.plan, body)
            check(
                plan.signature == old.signature and plan.initial == old.initial and plan.client == old.client,
                CHANGED,
            )
            if getattr(plan, "focused", False):
                check(body.get("version") == plan.signature and old.session == plan.session, CHANGED)
            summary = plan.preview()
            attempt = secrets.token_hex(12)
            tid = self.tracker.start_task(
                "consistency", "跨访谈核对", steps=[("compare", "准备核对")]
            ).task_id
            active = Active(expected, plan, tid, attempt, summary["requests"], set(plan.saved))
            self.active = active
            self.task = asyncio.create_task(self._run(active, summary))
            return dict(started=True)

    def record(self, active, kind, *, hits=(), **fields):
        try:
            return self._record(active, kind, hits=hits, **fields)
        except InputProblem as exc:
            if str(exc) == scope.STALE:
                self.ledger.remember_expired(active.scope)
            raise

    def _record(self, active, kind, *, hits=(), **fields):
        plan = active.plan
        rid = active.scope["run_id"]
        common = dict(attempt=active.attempt, signature=plan.signature, actor=plan.actor)
        dedicated = getattr(plan, "focused", False)
        if dedicated:
            common["focus_pair"] = plan.target["pair_id"]
            if plan.masked and kind in ("request", "batch"):
                allowed = plan.board.comparison_views(active.scope, plan.session)
                check(plan.stamps <= {d["stamp"] for d in allowed}, focused.PRIVATE)
        with self.ledger.core._transaction():
            slot = None
            if kind in ("start", "request", "batch"):
                rec, row, snap, _, events = self.ledger.read(active.scope)
                check(
                    rec.scope["generation"] == row["generation"] and fingerprint(plan.snap) == row["stamp"],
                    CHANGED,
                )
                reader = plan.reader
                target = reader.target if reader else None
                live, invalid = scope.refresh(
                    self.ledger.core, rec.project, snap, review.sources(snap, target)
                )
                check(not invalid, scope.STALE)
                if target:
                    review.validate_target(snap, rid, target, events, live)
                    if dedicated:
                        plan.verify(live)
                        if plan.masked:
                            check(plan.stamps <= plan.board.valid_stamps(active.scope), focused.PRIVATE)
                elif reader:
                    for k in reader.pool:
                        part = plan.parts[k]
                        uid = part["id"]
                        if live[snap["units"][uid]["source"]].edition == "scan":
                            scope.verify_anchor(
                                snap, scope.end(snap, uid, part["text"], part["offset"]), live
                            )
                latest = {
                    e["batch_id"] for e in events if e["type"] == "batch" and e["signature"] == plan.signature
                }
                check(latest == active.saved, CHANGED)
                if dedicated and kind == "request":
                    fields.update(coverage=plan.manifest())
                if kind == "batch":
                    keys = set()
                    histories = support.index(events)
                    for hit in hits:
                        scope.verify_ends(snap, hit["ends"], live)
                        pid = scope.pair_key(snap, hit["ends"])
                        cited = hit.pop("citations", [])
                        unique = (
                            fingerprint([pid, hit["kind"], plan.signature, hit.get("witness"), cited])
                            if reader
                            else fingerprint([pid, hit["kind"]])
                        )
                        if unique in plan.accepted or unique in keys:
                            continue
                        req = gaps.index(events)[pid]
                        if reader:
                            scope.verify_ends(snap, hit["witness"], live)
                            if dedicated:
                                focused.bind(self.ledger, active, hit, cited, live, fields)
                            else:
                                self.bind(
                                    rid,
                                    snap,
                                    pid,
                                    histories[pid],
                                    cited,
                                    hit,
                                    live,
                                    project=rec.project,
                                    attempt=active.attempt,
                                    gap_revision=len(req),
                                    requirements=gaps.binding(req),
                                )
                        decision.apply_required_gaps(
                            hit, req, hit.get("depends", []), fields.get("judgments", [])
                        )
                        if hit.get("semantic_disagreement"):
                            for judgment in fields.get("judgments", []):
                                if set(judgment["ids"]) == {e["id"] for e in hit["ends"]}:
                                    judgment["kind"] = "U"
                        self.ledger.add_pair(rid, snap, dict(hit, attempt=active.attempt))
                        keys.add(unique)
                    fields["accepted"] = sorted(keys)
                    fields["batch_id"] = fingerprint([active.attempt, fields["key"]])
                    slot = (
                        fields["batch_id"] if fields.get("invalid") else plan.signature + ":" + fields["key"]
                    )
                for src in live.values():
                    src.assert_current()
            if kind in ("request", "batch"):
                check(not active.stopping, INTERRUPTED)
            self.ledger.event(rid, kind, slot, **common, **fields)
            return fields

    def bind(
        self,
        rid,
        snap,
        pid,
        history,
        cited,
        hit,
        live,
        *,
        project="",
        attempt="",
        gap_revision=0,
        requirements=0,
    ):
        refs = []
        for opt in cited:
            old = next(
                (
                    r
                    for r in support.active(history).values()
                    if all(r[k] == opt[k] for k in ["anchor", "purpose", "target"])
                    and (not opt.get("id") or opt["id"] == r["id"])
                ),
                None,
            )
            if old:
                support.prove(snap, rid, pid, hit["ends"], old, live)
                refs.append(old)
            else:
                check(not opt.get("id"), support.CHANGED)
                r = support.make(
                    snap,
                    rid,
                    pid,
                    hit["ends"],
                    opt["anchor"],
                    opt["target"],
                    opt["purpose"],
                    len(history) + 1,
                    live,
                    opt["required"],
                    origin="agent",
                )
                self.ledger.event(rid, "link", pair_id=pid, ref=r)
                history.append(dict(type="link", ref=r))
                refs.append(r)
        verdict = decision.adjudicate_cited1(
            snap,
            hit["ends"],
            refs,
            reported_kind=hit.get("reported_kind", hit["kind"]),
            reported_reason=hit.get("reported_reason", hit["reason"]),
            current_kind=hit["kind"],
            current_reason=hit["reason"],
            incomplete=bool(hit.get("incomplete")),
            binding={
                "project": project,
                "run_id": rid,
                "pair_id": pid,
                "attempt": attempt,
                "basis_revision": len(history),
                "gap_revision": gap_revision,
                "requirements": requirements,
            },
        )
        hit.update(
            depends=[r["id"] for r in refs],
            assessment=verdict["assessment"],
            protocol=review.PROTOCOL,
            adjudication=verdict["adjudication"],
        )
        if verdict["semantic_disagreement"] and not hit.get("incomplete"):
            hit.setdefault("reported_kind", hit["kind"])
            hit.setdefault("reported_reason", hit["reason"])
            hit.update(kind="U", semantic_disagreement=True, local_reason=verdict["local_reason"])

    async def _run(self, active, summary):
        plan = active.plan
        tid = active.task_id
        status = "error"
        detail = INTERRUPTED
        try:
            await asyncio.to_thread(
                self.record,
                active,
                "start",
                **{
                    k: v
                    for k, v in summary.items()
                    if k not in ("fragments", "links", "messages", "positions", "version", "blocked")
                },
                scope_hash=fingerprint([summary["fragments"], summary.get("links")]),
            )
            while not active.stopping and (todo := plan.pending()):
                # A new batch is planned only from validated, checkpointed requests.
                packet = todo[0]
                check(active.count < active.limit, CHANGED)
                c = plan.client
                check(await asyncio.to_thread(transport.resolve, self.jobs, c.name, c.model) == c, CHANGED)
                if active.stopping:
                    break
                active.count += 1
                step = {"find": "主动取证", "select": "申请补证", "judge": "逐对复核"}[packet.stage]
                active.stage = f"{step} · 第 {active.count} 次请求"
                self.tracker.update_task(
                    tid,
                    stage_label=step,
                    detail=f"已判读 {len(plan.judged)} 对",
                    current=active.count - 1,
                    total=active.limit,
                    percent=100 * (active.count - 1) / active.limit,
                )
                fields = dict(
                    key=packet.key,
                    stage=packet.stage,
                    index=active.count,
                    parts=len(packet.refs),
                    request=fingerprint(packet.messages()),
                )
                if plan.reader:
                    fields["read_chars"] = (
                        sum(len(plan.parts[k]["text"]) for k in packet.entries)
                        if packet.stage == "find"
                        else packet.read_chars()
                    )
                    check(active.chars + fields["read_chars"] <= summary["chars_max"], CHANGED)
                    active.chars += fields["read_chars"]
                await asyncio.to_thread(self.record, active, "request", **fields)
                if active.stopping:
                    break
                start = time.monotonic()
                meta = {}
                try:
                    active.sending = asyncio.create_task(
                        transport.deliver(c, packet, self.jobs.transport if c.name == "api" else None)
                    )
                    try:
                        raw, meta = await active.sending
                    except asyncio.CancelledError:
                        if active.stopping:
                            break
                        raise
                    finally:
                        active.sending = None
                    if active.stopping:
                        break
                    detail = agent.BROKEN
                    result, hits = packet.parse(raw)
                    detail = CHANGED
                    check(
                        await asyncio.to_thread(transport.resolve, self.jobs, c.name, c.model) == c, CHANGED
                    )
                    if active.stopping:
                        break
                    saved = await asyncio.to_thread(
                        self.record,
                        active,
                        "batch",
                        hits=hits,
                        **fields,
                        **meta,
                        **result,
                        fetched=len(result.get("requested", [])),
                        picked=sum(len(q["indices"]) for q in result.get("picks", [])),
                        checked=len({tuple(q["edge"]) for q in result.get("judgments", [])}),
                        rejected=len(result.get("invalid", [])),
                        elapsed=round(time.monotonic() - start, 3),
                    )
                    active.saved.add(saved["batch_id"])
                    plan.apply(saved)
                    if saved.get("invalid"):
                        detail = agent.BAD_QUOTE
                        break
                    detail = INTERRUPTED
                except Exception:
                    await asyncio.to_thread(
                        self.record,
                        active,
                        "failure",
                        **fields,
                        **meta,
                        detail=detail,
                        elapsed=round(time.monotonic() - start, 3),
                    )
                    raise
            if active.stopping:
                status, detail = "stopped", "已停止后续发送。已核验的批次仍保留。"
            elif not plan.pending():
                status, detail = "done", f"本轮已完成，模型判读 {len(plan.judged)} 对。请回到跨访谈核对查看。"
        except asyncio.CancelledError:
            status, detail = "stopped", "已关闭工作台，未完成部分需重新授权。"
        except Exception as exc:  # noqa: BLE001 - do not expose client responses or local paths
            if active.stopping:
                status, detail = "stopped", "已停止后续发送。已核验的批次仍保留。"
            elif isinstance(exc, InputProblem) and str(exc) in (scope.STALE, CHANGED, agent.BROKEN):
                detail = str(exc)
            log.warning("Comparison interrupted (%s)", type(exc).__name__)
        finally:
            try:
                await asyncio.to_thread(
                    self.record,
                    active,
                    "end",
                    status=status,
                    detail=detail,
                    delivered=len(plan.seen),
                    judged=len(plan.judged),
                    requested_count=len(plan.decisions()),
                    request_count=active.count,
                    read_chars=active.chars,
                )
            except (sqlite3.Error, ValueError, OSError):
                status, detail = "error", "项目已移除或记录不可用，核对已停止。"
            self.active = None
            if status == "error":
                self.tracker.fail_task(tid, detail)
            else:
                self.tracker.finish_task(tid, summary=detail)

    async def close(self):
        if self.timer:
            self.timer.cancel()
        self.ticket = None
        if self.active:
            self.active.stop()
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
