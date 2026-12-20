"""Local evaluation and single-use, version-scoped consent for each independent pass."""

from __future__ import annotations

import asyncio
import logging
import secrets
import sqlite3
import time
from dataclasses import dataclass

from . import transport
from .align import digest, require
from .judge import INVALID, PROMPT, packets, select
from .store import Store

RECHECK = "授权范围、稿件或模型已变化。请重新预览。"
logger = logging.getLogger(__name__)


@dataclass
class Plan:
    scope: dict
    stage: str
    mode: str
    client: transport.Client
    batches: list
    done: int
    signature: str

    def preview(self):
        remaining = self.batches[self.done :]
        notes = list(
            dict.fromkeys(r["turn"]["id"] for b in remaining for r in b.rows if "field_note" in r["visible"])
        )
        return dict(
            mode=self.mode,
            stage=self.stage,
            done=self.done,
            total=len(self.batches),
            remaining=len(remaining),
            segments=sum(len(b.completed()) for b in remaining),
            context_ids=notes,
            segment_ids=[key for b in remaining for key in b.completed()],
            chars=sum(chars(b) for b in remaining),
            **self.client.describe(remaining),
        )


def chars(packet):
    return sum(
        len(row["visible"][key])
        for row in packet.rows
        for key in ("speaker", "candidate_speaker", "original", "candidate")
    )


class Evaluations:
    def __init__(self, core, jobs, tracker):
        self.store = Store(core)
        self.jobs = jobs
        self.tracker = tracker
        self.lock = asyncio.Lock()
        self.tickets = {}
        self.running = None
        self.task = None
        self.cli_delivery = None
        self.stopping = False

    def _plan(self, body):
        scope = {k: body.get(k) for k in ("project", "rel_path", "version", "run_id")}
        record, events = self.store.read(scope)
        snap = record["snapshot"]
        mode = body.get("mode")
        require(mode in ("primary", "targeted", "full"))
        stage = "primary" if mode == "primary" else "secondary"
        primary = [e for e in events if e["type"] == "start" and e["stage"] == "primary"]
        client = transport.resolve(self.jobs, body.get("client"), body.get("model"))
        if stage == "secondary":
            seen = {
                i for e in events if e["type"] == "batch" and e["stage"] == "primary" for i in e["completed"]
            }
            require(primary and len(seen) == len(snap["segments"]), "主评尚未完成，请先核对剩余段。")
            require(client.model.casefold() != primary[0]["model"].casefold(), "请另选一个模型独立复核。")
        chosen = select(record, events, mode)
        notes = record.get("context") if body.get("share_context") is True else None
        batches = packets(snap, chosen, scope["run_id"] + stage, notes)
        stamp = digest(
            [
                snap["fingerprint"],
                mode,
                chosen,
                PROMPT,
                client.name,
                client.recipient,
                client.model,
                [digest(b.messages()) for b in batches],
            ]
        )
        prev = [e for e in events if e.get("stage") == stage]
        require(
            all(e["signature"] == stamp for e in prev if e["type"] == "start"),
            "继续评审时请使用原来的范围和模型。更换条件需新建评测。",
        )
        completed = [e["batch"] for e in prev if e["type"] == "batch"]
        require(completed == list(range(1, len(completed) + 1)))
        require(len(completed) < len(batches), "本轮评审已完成。如需重新比较，请新建评测。")
        return Plan(scope, stage, mode, client, batches, len(completed), stamp)

    async def handle(self, action, body):
        if action in ("list", "create", "template", "decision", "get", "export"):
            data = await asyncio.to_thread(self.store.handle, action, body)
            if action in ("get", "decision", "create"):
                data["running"] = data["run_id"] == self.running
                data["stopping"] = data["running"] and self.stopping
            return data
        async with self.lock:
            if action == "stop":
                require(self.running and self.running == body.get("run_id"), "本次评审已结束。")
                await asyncio.to_thread(self.store.handle, "get", body)
                require(self.running == body["run_id"], "本次评审已结束。")
                self.stopping = True
                if self.cli_delivery:
                    self.cli_delivery.cancel()
                return {"stopping": True}
            require(not self.running, "已有评测正在进行，请等待结束或先停止。")
            clock = time.monotonic()
            self.tickets = {k: v for k, v in self.tickets.items() if v[0] > clock}
            if action == "preview":
                plan = await asyncio.to_thread(self._plan, body)
                ticket = secrets.token_urlsafe(24)
                self.tickets = {ticket: (clock + 300, plan)}
                return dict(ticket=ticket, **plan.preview())
            require(action == "start" and body.get("confirmed") is True, "请先核对本次发送范围并确认授权。")
            grant = self.tickets.pop(body.get("ticket"), None)
            require(grant and grant[0] > clock, RECHECK)
            old = grant[1]
            require(all(body.get(k) == v for k, v in old.scope.items()), RECHECK)
            plan = await asyncio.to_thread(self._plan, body)
            require(
                (plan.client, plan.signature, plan.done) == (old.client, old.signature, old.done), RECHECK
            )
            attempt = secrets.token_hex(10)
            initial = dict(
                type="start",
                attempt=attempt,
                signature=plan.signature,
                prompt=digest(PROMPT),
                **plan.preview(),
            )
            await asyncio.to_thread(self.store.append, plan.scope, initial)
            self.tickets.clear()
            tid = self.tracker.start_task(
                "review_eval", "访谈稿质量评测", steps=[("evaluation", "核对评审范围")]
            ).task_id
            self.running = body["run_id"]
            self.stopping = False
            self.task = asyncio.create_task(self._run(plan, tid, attempt))
            return {"started": True}

    async def _run(self, plan, tid, attempt):
        stage = plan.stage
        total = len(plan.batches)

        async def save(kind, **event):
            await asyncio.to_thread(
                self.store.append,
                plan.scope,
                dict(type=kind, attempt=attempt, stage=stage, **event),
                check=kind in ("request", "batch"),
            )

        status = "error"
        detail = "评审中断。请核对版本和模型设置后重新授权。"
        try:
            for index, batch in enumerate(plan.batches[plan.done :], plan.done + 1):
                if self.stopping:
                    break
                current = await asyncio.to_thread(
                    transport.resolve, self.jobs, plan.client.name, plan.client.model
                )
                if current != plan.client:
                    detail = RECHECK
                    raise ValueError("recipient changed")
                self.tracker.update_task(
                    tid,
                    stage_label="语义主评" if stage == "primary" else "独立复核",
                    detail=f"正在检查第 {index} 批，共 {total} 批",
                    current=index - 1,
                    total=total,
                    percent=100 * (index - 1) / total,
                )
                await save("request", batch=index, chars=chars(batch), segments=len(batch.rows))
                if self.stopping:
                    break
                start = time.monotonic()
                meta = {}
                try:
                    if plan.client.name == "api":
                        raw, meta = await transport.deliver(plan.client, batch, self.jobs.transport)
                    else:
                        self.cli_delivery = asyncio.create_task(transport.deliver(plan.client, batch, None))
                        try:
                            raw, meta = await self.cli_delivery
                        except asyncio.CancelledError:
                            if self.stopping:
                                break
                            raise
                        finally:
                            self.cli_delivery = None
                    if self.stopping:
                        break
                    detail = INVALID
                    points = batch.parse(raw)
                    detail = RECHECK
                    await save(
                        "batch",
                        batch=index,
                        completed=batch.completed(),
                        points=points,
                        elapsed=round(time.monotonic() - start, 3),
                        **meta,
                    )
                    detail = "评审中断。请核对版本和模型设置后重新授权。"
                except Exception:
                    await save(
                        "failure",
                        batch=index,
                        detail=detail,
                        elapsed=round(time.monotonic() - start, 3),
                        **meta,
                    )
                    raise
            if self.stopping:
                status, detail = "stopped", "已停止后续发送。已完成的评审可回放。"
            else:
                status, detail = "done", "本轮评审完成，请在清洗页查看意见。"
        except asyncio.CancelledError:
            status, detail = "stopped", "工作台关闭，已中止后续发送。"
        except Exception as exc:  # noqa: BLE001 - client exceptions can contain transcripts or keys.
            logger.warning("Transcript evaluation stopped (%s)", type(exc).__name__)
        finally:
            try:
                await save("end", status=status, detail=detail)
            except (sqlite3.Error, OSError, ValueError):
                status, detail = "error", "记录已不可用，评审已中止。"
            self.running = None
            if status == "error":
                self.tracker.fail_task(tid, detail)
            else:
                self.tracker.finish_task(tid, summary=detail)

    async def close(self):
        self.tickets.clear()
        if self.task and not self.task.done():
            self.stopping = True
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
