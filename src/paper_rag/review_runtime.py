"""Local ownership and durable receipts for transcript review.

Use the existing Studio journal. Only a live process holds the kernel lease.
A heartbeat is for the reader, never a timeout that authorizes another worker.
Nothing here grants access to the transcript or resumes a provider request.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from contextlib import ExitStack, contextmanager

from . import sync_locks
from .feedback import InputProblem

BUSY = "另一个工作台还在清洗所选稿件。请到「执行记录」查看进度或停止任务。"
STALE = "清洗记录已更新或项目已移除。请刷新执行记录，已完成的批次保留。"
BILLING = "上一次请求可能已经计费。请先向服务商核对是否已受理，再决定是否重发这一批。"


def ensure_receipts(db):
    """Available to bare restoration engines even before the first Studio session."""
    db.execute("""CREATE TABLE IF NOT EXISTS review_jobs (
        id TEXT PRIMARY KEY, project TEXT NOT NULL, fingerprint TEXT NOT NULL, summary TEXT NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_review_jobs_project ON review_jobs(project)")


_SPLIT_FINGERPRINT = re.compile(r"review2:([0-9a-f]{64}):[0-9a-f]{64}")


def plan_at(content, project, root):
    """Persistent selector, never an authorization. Do not serialize a local path."""
    address = hashlib.sha256((project + "\0" + str(root) + "\0" + content).encode()).hexdigest()
    return f"review2:{content}:{address}"


def archive_stamp(stamp, project, roots):
    """Only a task still bound to its actual source project can travel."""
    parsed = _SPLIT_FINGERPRINT.fullmatch(stamp) if isinstance(stamp, str) else None
    if parsed and project in roots and stamp == plan_at(parsed.group(1), project, roots[project]):
        return "transfer2:" + parsed.group(1)
    return stamp


def on_verified_restore(db, cfg):
    """Bind split fingerprints to a restored tree, after original files have been checked.

    Legacy opaque fingerprints cannot be decomposed. Keep those verbatim, so
    an unverified legacy retry stays blocked. The worker, ticket, session,
    authority and user choices are never recreated by restoring a checkpoint.
    """
    jobs = db.execute(
        "SELECT id,project,fingerprint FROM review_jobs WHERE fingerprint LIKE 'transfer2:%'"
    ).fetchall()
    if not jobs:
        return
    projects = cfg.resolve_primary_projects()
    for job_id, project, stamp in jobs:
        parsed = re.fullmatch(r"transfer2:([0-9a-f]{64})", stamp)
        if not parsed or project not in projects:
            continue
        content = parsed.group(1)
        db.execute(
            "UPDATE review_jobs SET fingerprint=? WHERE id=? AND project=? AND fingerprint=?",
            (plan_at(content, project, projects[project]), job_id, project, stamp),
        )


def _key(worker):
    return "review-" + hashlib.sha256(worker.encode()).hexdigest()[:32]


def bound_paths(job):
    return {p.casefold() for p in job.get("paths", []) + job.get("policy_paths", [])}


def live(index_dir, job):
    if job["status"] != "running":
        return False
    # Workers predating leases and unmanaged scripts cannot be diagnosed
    # by an empty process-local queue. Don't report a terminal state for them.
    worker = job.get("worker")
    if not isinstance(worker, str) or not worker:
        return None
    try:
        with sync_locks.hold(index_dir, _key(worker), create=False) as owns:
            return owns is False
    except (OSError, InputProblem):
        return None


def visible(index_dir, job):
    """Only project a view. Callers must not overwrite the underlying record."""
    state = live(index_dir, job)
    if state is False:
        job.update(
            status="stopped",
            claimed=False,
            interrupted=True,
            detail="执行进程已中断。已完成的批次保留，请重新确认剩余批次。",
        )
        if job.get("inflight") and job["mode"] == "api":
            job.update(needs_cost_check=True, detail=BILLING)
    elif state is None:
        job.update(
            status="unknown",
            claimed=False,
            detail="本机无法核实旧执行进程是否仍在运行。请先在原工作台核对，勿重复发送。",
        )
    elif job.get("stop_requested"):
        job["detail"] = "已要求停止后续请求，正在等待执行进程确认。"
    else:
        job["external_worker"] = True
    return job


def active(engine, project=None):
    """Include other Studio processes when protecting sources and transfers."""
    db = engine.studio_store
    with db._lock:
        if not db._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_jobs'"
        ).fetchone():
            return []
        sql = "SELECT summary FROM review_jobs WHERE json_extract(summary,'$.status')='running'"
        if project is not None:
            sql += " AND project=?"
        jobs = [json.loads(r[0]) for r in db._conn.execute(sql, () if project is None else (project,))]
    return [job for job in jobs if live(engine.config.index_dir, job) is not False]


@contextmanager
def admit(engine, project, paths):
    """Serialise admission with project changes/backup; keep only the worker lease afterwards."""
    idx = engine.config.index_dir
    worker = secrets.token_hex(16)
    with ExitStack() as lease, sync_locks.hold(idx, "admission") as admitted:
        if not admitted or not lease.enter_context(sync_locks.hold(idx, _key(worker))):
            raise InputProblem("正在登记任务或切换资料库。本次未发送，请稍后重新核对范围。")
        selected = {path.casefold() for path in paths}
        if any(selected & bound_paths(job) for job in active(engine, project)):
            raise InputProblem(BUSY)
        yield worker, lease
        # The caller transfers ownership to Running after the durable INSERT.


def request_number(ticket):
    return "review_" + hashlib.sha256(ticket.encode()).hexdigest()[:24]


def find_request(store, project, request_id):
    if not isinstance(request_id, str) or not re.fullmatch("review_[a-f0-9]{24}", request_id):
        raise InputProblem("请使用本次清洗预览返回的请求编号。")
    with store._lock:
        row = store._conn.execute(
            """SELECT id FROM review_jobs WHERE project=? AND
               (json_extract(summary,'$.request_id')=? OR EXISTS (
                   SELECT 1 FROM json_each(summary,'$.attempts') a
                   WHERE json_extract(a.value,'$.request_id')=?))""",
            (project, request_id, request_id),
        ).fetchone()
    return row[0] if row else None


def document_progress(plan):
    material = {path: dict(path=path, total=0, done=0) for path in plan.source}
    for number, batch in enumerate(plan.batches):
        row = material[batch.path]
        row["total"] += 1
        if plan.states[number] == "done" if getattr(plan, "states", ()) else number < plan.done:
            row["done"] += 1
    return list(material.values())


def progress_view(job):
    active = job.get("current_path")
    rows = []
    for item in job.get("documents", []):
        if item["done"] == item["total"]:
            state = "done"
        elif item["path"] in job.get("failed_paths", {}):
            state = "check" if job["failed_paths"][item["path"]] == "uncertain" else "error"
        elif item["path"] != active and item["path"] not in job.get("active_paths", ()):
            state = "partial" if item["done"] else "pending"
        elif job.get("needs_cost_check"):
            state = "check"
        elif job["status"] == "error":
            state = "error"
        else:
            state = job["status"]
        rows.append(dict(item, status=state))
    return rows
