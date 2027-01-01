"""Short transactions for durable Studio, CLI and MCP sync requests.

The ledger is local to the index, outside the portable libraries. OS locks,
not a timeout or process number, identify live work. The existing incremental
engine remains the authority on which files actually need computation.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import asdict
from datetime import datetime, timezone

from . import sync_locks
from .config import load_config, validate_project_name
from .feedback import InputProblem, explain, sync_issues
from .parsers import iter_indexable_files
from .platform_utils import check_unlinked
from .store import normalize_nfc

_UNKNOWN = "在当前资料库找不到这项同步。请检查编号或刷新任务列表。"
_CHANGED = "资料库、项目或索引设置已变化。已保存的结果仍保留，请核对范围后重新发起同步。"
_LOST = "同步进程已中断。已入库的资料仍保留，可继续未完成的工作。"
_ID = re.compile(r"[A-Za-z0-9_-]{4,64}")
_START_TIMEOUT = 60
_RETENTION = 30 * 86400
_LABELS = {
    "queued": "同步排队中",
    "starting": "正在准备同步",
    "scanning": "正在检查文件",
    "parsing": "正在读取资料",
    "embedding": "正在计算向量",
    "model_loading": "正在加载本地模型",
    "writing_db": "正在写入索引",
    "file_done": "已处理文件",
    "local_ocr": "正在本机识别",
    "bibliography": "正在核对期刊题录",
    "interrupted": "同步已中断",
    "failed": "同步未完成",
    "done": "同步完成",
}


def _check(test, message=_UNKNOWN):
    if not test:
        raise InputProblem(message)


def _identifier(value):
    _check(
        isinstance(value, str) and _ID.fullmatch(value),
        "任务或请求编号请使用 4 至 64 个字母、数字、横线或下划线。",
    )
    return value


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _key(obj):
    return hashlib.sha256(_json(obj).encode()).hexdigest()


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else ""


def _identity(path):
    try:
        st = path.stat()
        # On macOS st_dev can change on every boot. Bind to the folder
        # generation, along with the library identity and revocation epoch.
        birth = getattr(st, "st_birthtime_ns", None)
        return [str(path.resolve()), st.st_ino, birth, st.st_dev if birth is None else None]
    except FileNotFoundError:
        return [str(path.resolve()), None]


def _roots(engine, kb, project):
    roots = {}
    if kb != "primary":
        roots[""] = engine.config.theory_dir
    if kb != "theory":
        projects = engine.config.resolve_primary_projects()
        if project is not None:
            project = normalize_nfc(validate_project_name(project))
            projects = {k: p for k, p in projects.items() if normalize_nfc(k) == project}
            _check(projects, f"未找到一手资料项目 {project!r}，请核对项目名称。")
        roots.update(projects)
    return roots


def _namespace(engine, kb, project):
    roots = _roots(engine, kb, project)
    return _key(
        [
            engine.studio_store.research_library_id(),
            _identity(engine.config.studio_db_path),
            [(n, _identity(p), engine.studio_store.research_epoch(n)) for n, p in sorted(roots.items())],
        ]
    )


def _settings(engine, kb):
    return _key(
        [
            asdict(engine.config.parsing),
            [engine.sync_index_signature(k) for k in ("theory", "primary") if k == kb or kb == "all"],
        ]
    )


def _check_config(engine):
    cfg = engine.config
    if cfg.config_path.is_file():
        live = load_config(cfg.config_path)
        _check(
            (live.index_dir, live.theory_dir, live.primary_dir)
            == (cfg.index_dir, cfg.theory_dir, cfg.primary_dir),
            _CHANGED,
        )
    else:
        _check(engine._config_fingerprint is None, _CHANGED)
    engine.reload_config_if_changed()


def _inputs(engine, kb, project):
    # For coalescing in-flight requests and detecting changes before an
    # interrupted scan. Indexing also checks file bytes under the writer lock.
    return _json(
        {
            target: _input_signature(engine, target, project)
            for target in (["theory", "primary"] if kb == "all" else [kb])
        }
    )


def _input_signature(engine, kb, project):
    digest = hashlib.sha256()
    for name, root in sorted(_roots(engine, kb, project).items()):
        for path in iter_indexable_files(root):
            try:
                s = path.stat()
                sig = (s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
            except OSError:
                # Do not equate two incomplete views of an inaccessible file.
                sig = secrets.token_hex(8)
            digest.update(_json((name, str(path.relative_to(root)), sig)).encode())
    return digest.hexdigest()


_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs(
    id TEXT PRIMARY KEY, created REAL NOT NULL, updated REAL NOT NULL, finished REAL,
    kb TEXT NOT NULL, project TEXT, force INTEGER NOT NULL, source TEXT NOT NULL,
    binding TEXT NOT NULL, settings TEXT NOT NULL, inputs TEXT NOT NULL,
    retry_of TEXT, retried_by TEXT, only_files TEXT,
    claimed INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, stage TEXT NOT NULL,
    progress TEXT NOT NULL DEFAULT '{}', report TEXT NOT NULL DEFAULT '{}', error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS sync_status ON jobs(status, created);
CREATE TABLE IF NOT EXISTS requests(
    request_id TEXT PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE, spec TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS completed(
    job TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    kb TEXT NOT NULL, file TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(job,kb,file)
);
CREATE TABLE IF NOT EXISTS auto_ocr(
    job TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    kb TEXT NOT NULL, file TEXT NOT NULL, pdf_digest TEXT NOT NULL, output_digest TEXT NOT NULL,
    PRIMARY KEY(job,kb,file)
);
"""


def _db(engine, *, write=False):
    return _ledger(engine.config.index_dir, write=write)


@contextmanager
def _ledger(index_dir, *, write=False):
    folder = sync_locks.directory(index_dir, create=write)
    path = check_unlinked(folder / "jobs.sqlite3", folder)
    if not write and not path.is_file():
        yield None
        return
    db = sqlite3.connect(path if write else path.as_uri() + "?mode=ro", uri=not write, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        if write:
            db.execute("PRAGMA foreign_keys=ON")
            if db.execute("PRAGMA user_version").fetchone()[0] < 2:
                db.executescript("BEGIN IMMEDIATE;" + _SCHEMA + "PRAGMA user_version=2;COMMIT;")
            db.execute("BEGIN IMMEDIATE")
        elif not db.execute("PRAGMA user_version").fetchone()[0]:
            yield None
            return
        yield db
        if write:
            db.commit()
    finally:
        db.close()


def _job_key(tid):
    return "task-" + _key(tid)


def _interrupted(index_dir, row):
    if row["status"] != "running":
        return False
    if not row["claimed"] and time.time() - row["created"] <= _START_TIMEOUT:
        return False
    with sync_locks.hold(index_dir, _job_key(row["id"]), create=False) as owns:
        # Missing file or available lock. An occupied lock always wins,
        # including for a queued Studio job that has not started to run.
        return owns is not False


def _prune(engine, db):
    # Request aliases and file receipts follow the job via ON DELETE CASCADE.
    cutoff = time.time() - _RETENTION
    expired = db.execute("SELECT id FROM jobs WHERE finished < ?", (cutoff,)).fetchall()
    if not expired:
        return
    root = sync_locks.directory(engine.config.index_dir)
    for item in expired:
        try:
            check_unlinked(root / (_job_key(item["id"]) + ".lock"), root).unlink(missing_ok=True)
        except OSError:
            continue
        db.execute("DELETE FROM jobs WHERE id=?", (item["id"],))


def _recover(index_dir, db):
    for row in db.execute("SELECT id,status,claimed,created FROM jobs WHERE status='running'").fetchall():
        if _interrupted(index_dir, row):
            _finish_error(db, row["id"], _LOST, "interrupted")


def _finish_error(db, tid, message, stage="failed"):
    t = time.time()
    db.execute(
        "UPDATE jobs SET status='error',stage=?,error=?,updated=?,finished=? WHERE id=? AND status='running'",
        (stage, message, t, t, tid),
    )


def _visible(engine, r):
    try:
        return r["binding"] == _namespace(engine, r["kb"], r["project"])
    except (InputProblem, OSError, RuntimeError, ValueError):
        return False


def _view(engine, row, *, detail=False):
    stage, status, error = row["stage"], row["status"], row["error"]
    if _interrupted(engine.config.index_dir, row):
        # Re-read after observing release: the owner may just have committed success.
        with _db(engine) as db:
            latest = db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()
        if latest and latest["status"] != "running":
            _check(_visible(engine, latest))
            return _view(engine, latest, detail=detail)
        stage, status, error = "interrupted", "error", _LOST
    p = json.loads(row["progress"])
    # The frequently polled overview never has to deserialize a full list of
    # thousands of paths. A specific job lookup still has the complete report.
    report = json.loads(row["report"]) if detail and status != "running" else p.get("overview", {})
    kb = row["kb"]
    current = p.get("current", 0)
    total = p.get("total")
    pending = total - current if total is not None else None
    issues = [x for part in report.values() for x in sync_issues(part)]

    def counts(k):
        return sum(x.get(k, 0) for x in report.values())

    failed = p.get("failed_count", counts("failed_count"))
    retryable = status != "running" and not row["retried_by"] and (status == "error" or failed > 0)
    if retryable and row["inputs"] == "{}":
        retryable = False
        error = "未能取得文件清单。已保留原索引，请检查目录和权限后重新发起同步。"
    if retryable and _settings(engine, kb) != row["settings"]:
        retryable = False
        error = _CHANGED
    changed = any(
        counts(k) for k in ("added_count", "updated_count", "deleted_count", "bibliography_repaired")
    )
    label = _LABELS.get(stage, "正在同步")
    summary = error
    if status in ("done", "attention"):
        label = (
            f"同步未完成，{failed} 份失败" if failed else "同步后有资料需要检查" if issues else "同步完成"
        )
        summary = f"{label}，新增 {counts('added_count')} 份、更新 {counts('updated_count')} 份、清理 {counts('deleted_count')} 份"
        if counts("bibliography_repaired"):
            summary += f"，更新 {counts('bibliography_repaired')} 份存量题录"
    if error and status == "attention":
        summary += "。" + error
    meta = dict(
        kb=kb,
        project=row["project"] or "",
        source=row["source"],
        force_reindex=bool(row["force"]),
        issues=issues[:100],
        issue_count=sum(
            part.get("issue_count", len(part.get("errors", [])) + len(part.get("warnings", [])))
            for part in report.values()
        ),
        retryable=bool(retryable),
        retry_of=row["retry_of"] or "",
        retried_by=row["retried_by"] or "",
        remaining_count=pending,
        completed_count=max(0, current - failed),
        processing_count=int(status == "running" and bool(p.get("file")) and stage not in ("file_done", "scanning")),
        review_count=sum(part.get("warning_count", len({w["file"] for w in part.get("warnings", [])}))
                         for part in report.values()),
        failed_count=failed,
        searchable_count=p.get("searchable_count", 0),
        skipped_count=p.get("skipped", 0),
        active_kb=p.get("kb", ""),
        no_changes=status == "done" and not changed,
    )
    if p.get("file"):
        meta["file"] = p["file"]
    for key in (
        "chunks_done",
        "chunks_total",
        "batch_index",
        "total_batches",
        "page_count",
        "page_start",
        "page_end",
    ):
        if key in p:
            meta[key] = p[key]
    pct = (
        (100 * current / total if total else None)
        if status == "running"
        else (100 if status == "done" else None)
    )
    title = {"theory": "同步理论文献库", "all": "同步双库", "primary": "同步一手资料库"}[kb]
    if row["project"]:
        title += " · " + row["project"]
    desc = summary or (p.get("file") or label)
    task = dict(
        kind="sync",
        task_id=row["id"],
        title=title,
        status=status,
        stage=stage,
        stage_label=label,
        current=current,
        total=total or 0,
        percent=pct,
        detail=desc,
        error=error,
        summary=summary,
        started_at=_iso(row["created"]),
        updated_at=_iso(row["updated"]),
        finished_at=_iso(row["finished"]),
        meta=meta,
        show_in_dock=True,
    )
    result = dict(ok=True, task_id=row["id"], task=task)
    if detail and status != "running":
        result["report"] = report
    return result


def query(engine, *, task_id=None, request_id=None, detail=True):
    _check_config(engine)
    _check((task_id is None) != (request_id is None), "请提供任务编号或请求编号中的一项。")
    key = _identifier(task_id if task_id is not None else request_id)
    with _db(engine) as db:
        _check(db is not None)
        sql = (
            "SELECT * FROM jobs WHERE id=?"
            if task_id is not None
            else (
                "SELECT jobs.* FROM jobs JOIN requests ON jobs.id=requests.job WHERE requests.request_id=?"
            )
        )
        row = db.execute(sql, (key,)).fetchone()
    _check(row is not None and _visible(engine, row))
    return _view(engine, row, detail=detail)


def recent(engine, limit=20):
    _check_config(engine)
    with _db(engine) as db:
        if db is None:
            return []
        rows = db.execute(
            """SELECT id,created,updated,finished,kb,project,force,source,binding,settings,
                      inputs,retry_of,retried_by,claimed,status,stage,progress,error FROM jobs
               ORDER BY (status='running') DESC,created DESC LIMIT ?""",
            (limit + db.execute("SELECT COUNT(*) FROM jobs WHERE status='running'").fetchone()[0],),
        ).fetchall()
    bindings = {}
    tasks = []
    for row in rows:
        key = (row["kb"], row["project"])
        if key not in bindings:
            try:
                bindings[key] = _namespace(engine, *key)
            except (InputProblem, OSError, RuntimeError, ValueError):
                bindings[key] = None
        if bindings[key] == row["binding"]:
            tasks.append(_view(engine, row)["task"])
    return tasks


def reserve(
    engine,
    *,
    kb="all",
    project=None,
    force_reindex=False,
    source,
    request_id=None,
    retry_task_id=None,
    preferred_id=None,
    defer_inventory=False,
):
    """Atomically reuse a running job or allocate an independently recoverable one."""
    _check_config(engine)
    _check(kb in ("all", "primary", "theory") and type(force_reindex) is bool, "请核对同步范围和重建选项。")
    _check(project is None or isinstance(project, str) and bool(project.strip()), "请核对项目名称。")
    if request_id is not None:
        _identifier(request_id)
    if project is not None:
        _check(kb != "theory", "理论文献库不按一手项目同步。")
        project = normalize_nfc(validate_project_name(project.strip()))
    if retry_task_id is not None:
        _identifier(retry_task_id)
        _check(
            kb == "all" and not project and not force_reindex, "重试请只提供原任务编号，范围将沿用原任务。"
        )
        with _db(engine) as db:
            _check(db is not None)
            old = db.execute("SELECT * FROM jobs WHERE id=?", (retry_task_id,)).fetchone()
        _check(old and _visible(engine, old))
        kb, project, force_reindex = old["kb"], old["project"], bool(old["force"])
    binding = _namespace(engine, kb, project)
    settings = _settings(engine, kb)
    spec = _key([kb, project, force_reindex, binding, settings, retry_task_id])

    # A lost acknowledgement must be cheap to recover even for a large archive.
    def existing_request(db):
        if db is not None and request_id:
            prior = db.execute("SELECT * FROM requests WHERE request_id=?", (request_id,)).fetchone()
            if prior:
                _check(prior["spec"] == spec, "请求编号已用于另一项操作。请查回原任务或使用新编号。")
                return prior["job"]

    if request_id:
        with _db(engine) as db:
            if prior_id := existing_request(db):
                return prior_id, False
    # "auto" acknowledges before filesystem traversal (network mounts in
    # particular can stall). Only the worker may bind the initial inventory.
    # A retry is still constrained by the old task's original inventory.
    if defer_inventory:
        inputs = old["inputs"] if retry_task_id else "{}"
    else:
        inputs = _inputs(engine, kb, project)
    idx = engine.config.index_dir
    with sync_locks.hold(idx, "admission", wait=not defer_inventory) as owns:
        _check(owns, "资料库正在切换或接受任务，请稍后重试。")
        _check_config(engine)
        _check(binding == _namespace(engine, kb, project) and settings == _settings(engine, kb), _CHANGED)
        with _db(engine, write=True) as db:
            _recover(idx, db)
            _prune(engine, db)
            if prior_id := existing_request(db):
                return prior_id, False
            only = None
            if retry_task_id:
                parent = db.execute("SELECT * FROM jobs WHERE id=?", (retry_task_id,)).fetchone()
                _check(parent and parent["binding"] == binding and parent["settings"] == settings, _CHANGED)
                if parent["retried_by"]:
                    tid = parent["retried_by"]
                    _check(
                        db.execute("SELECT 1 FROM jobs WHERE id=?", (tid,)).fetchone(),
                        "请查看最近的重试记录。",
                    )
                    if request_id:
                        db.execute("INSERT INTO requests VALUES(?,?,?)", (request_id, tid, spec))
                    return tid, False
                _check(parent["inputs"] != "{}", "上次尚未取得文件清单，请核对资料范围后重新发起同步。")
                if parent["status"] == "attention":
                    only = {
                        k: sorted(set(err["file"] for err in r["errors"]))
                        for k, r in json.loads(parent["report"]).items()
                        if r.get("errors")
                    }
                    _check(only, "没有未完成的文件。请核对扫描提醒。")
                else:
                    _check(parent["status"] == "error", "只有未完成的同步才需要重试。")
                    only = json.loads(parent["only_files"]) if parent["only_files"] else {}
                    # Without a scan result only an unchanged inventory can be
                    # resumed. Never silently import new material on a retry.
                    original = json.loads(parent["inputs"])
                    for target, stamp in json.loads(inputs).items():
                        if (not only or target in only) and only.get(target) is None and target in original:
                            _check(
                                stamp == original[target],
                                "任务在列完待办文件前中断，目录已变化。请核对范围后重新发起同步。",
                            )
            active = db.execute(
                """SELECT id FROM jobs WHERE status='running' AND kb=? AND project IS ? AND force=?
                   AND binding=? AND settings=? AND inputs=? AND retry_of IS ? LIMIT 1""",
                (kb, project, force_reindex, binding, settings, inputs, retry_task_id),
            ).fetchone()
            if active:
                tid = active["id"]
            else:
                tid = "sync_" + secrets.token_hex(14)
                if (
                    preferred_id
                    and _ID.fullmatch(preferred_id)
                    and not db.execute("SELECT 1 FROM jobs WHERE id=?", (preferred_id,)).fetchone()
                ):
                    tid = preferred_id
                t = time.time()
                db.execute(
                    """INSERT INTO jobs(id,created,updated,kb,project,force,source,binding,settings,inputs,
                           retry_of,only_files,status,stage) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'running','queued')""",
                    (
                        tid,
                        t,
                        t,
                        kb,
                        project,
                        force_reindex,
                        source,
                        binding,
                        settings,
                        inputs,
                        retry_task_id,
                        _json(only) if only else None,
                    ),
                )
                if retry_task_id:
                    db.execute("UPDATE jobs SET retried_by=? WHERE id=?", (tid, retry_task_id))
                    db.execute(
                        """INSERT INTO completed SELECT ?,kb,file,digest FROM completed WHERE job=?""",
                        (tid, retry_task_id),
                    )
                    db.execute(
                        """INSERT INTO auto_ocr SELECT ?,kb,file,pdf_digest,output_digest
                           FROM auto_ocr WHERE job=?""",
                        (tid, retry_task_id),
                    )
            if request_id:
                db.execute("INSERT INTO requests VALUES(?,?,?)", (request_id, tid, spec))
            return tid, not active


class _Invalidated(BaseException):
    """Stop even inside the indexer's per-document error handler."""


def _verify(engine, row):
    try:
        _check_config(engine)
        valid = _visible(engine, row) and _settings(engine, row["kb"]) == row["settings"]
    except (OSError, RuntimeError, ValueError):
        valid = False
    if not valid:
        raise _Invalidated()


def _checkpoint(engine, tid, stage, p, *, receipt=None, report=None, work=None):
    with _db(engine, write=True) as db:
        row = db.execute(
            "UPDATE jobs SET progress=?,stage=?,updated=? WHERE id=? AND status='running'",
            (_json(p), stage, time.time(), tid),
        )
        if not row.rowcount:
            raise _Invalidated()
        if work is not None:
            db.execute("UPDATE jobs SET only_files=? WHERE id=?", (_json(work), tid))
        if receipt:
            if receipt[-1]:
                db.execute("INSERT OR REPLACE INTO completed VALUES(?,?,?,?)", (tid, *receipt))
            else:
                db.execute("DELETE FROM completed WHERE job=? AND kb=? AND file=?", (tid, *receipt[:2]))
        if report is not None:
            db.execute("UPDATE jobs SET report=? WHERE id=?", (_json(report), tid))


def execute(engine, tid, notify=None, *, leased=False):
    """One claimed job. Hold its lease while queued behind an overlapping writer, too."""
    _identifier(tid)
    with nullcontext(True) if leased else sync_locks.hold(engine.config.index_dir, _job_key(tid)) as owns:
        if not owns:
            return
        with _db(engine, write=True) as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (tid,)).fetchone()
            if not row or row["status"] != "running" or row["claimed"]:
                return
            db.execute(
                "UPDATE jobs SET claimed=1,stage='starting',updated=? WHERE id=?", (time.time(), tid)
            )
            done = {"theory": {}, "primary": {}}
            outputs = {"theory": {}, "primary": {}}
            if row["retry_of"]:
                for k, file, digest in db.execute(
                    "SELECT kb,file,digest FROM completed WHERE job=?", (tid,)
                ):
                    done[k][file] = digest
                for k, file, pdf, side in db.execute(
                    "SELECT kb,file,pdf_digest,output_digest FROM auto_ocr WHERE job=?", (tid,)
                ):
                    outputs[k][file] = pdf, side
        try:
            _verify(engine, row)
            if row["inputs"] == "{}":
                _checkpoint(engine, tid, "scanning", {"current": 0})
                inventory = _inputs(engine, row["kb"], row["project"])
                _verify(engine, row)
                with _db(engine, write=True) as db:
                    changed = db.execute(
                        "UPDATE jobs SET inputs=?,updated=? WHERE id=? AND status='running' AND inputs='{}'",
                        (inventory, time.time(), tid),
                    )
                    if not changed.rowcount:
                        raise _Invalidated()
            only = json.loads(row["only_files"]) if row["only_files"] else {}
            targets = list(only) if only else (["theory", "primary"] if row["kb"] == "all" else [row["kb"]])
            work = {k: only.get(k) for k in targets}
            results = {}
            overview = {}
            complete = searchable = failed = skipped = 0
            for kb in targets:
                p = {
                    "kb": kb,
                    "overview": overview,
                    "current": complete,
                    "searchable_count": searchable,
                    "failed_count": failed,
                    "skipped": skipped,
                }
                _checkpoint(engine, tid, "scanning", p)
                last = 0.0
                last_stage = ""

                def progress(evt):
                    nonlocal last, last_stage
                    if "auto_ocr" in evt:
                        # Save the two hashes before publishing the file. A process
                        # can die after the rename but before either index write.
                        # This receipt must never be throttled or sent to clients.
                        _verify(engine, row)
                        with _db(engine, write=True) as db:
                            db.execute(
                                "INSERT INTO auto_ocr VALUES(?,?,?,?,?)",
                                (tid, kb, evt["file"], *evt["auto_ocr"]),
                            )
                        return
                    stage = evt.get("substage", "scanning")
                    now = time.monotonic()
                    if stage in ("file_done", "writing_db") or now - last > 0.5:
                        _verify(engine, row)
                    names = evt.pop("worklist", None)
                    if names is not None:
                        work[kb] = names
                    if notify:
                        notify(kb, evt)
                    if stage not in ("scanning", "file_done") and stage == last_stage and now - last < 0.35:
                        return
                    last = now
                    last_stage = stage
                    for key in (
                        "file",
                        "batch_index",
                        "total_batches",
                        "chunks_done",
                        "chunks_total",
                        "page_count",
                        "page_start",
                        "page_end",
                    ):
                        if key in evt:
                            p[key] = evt[key]
                        else:
                            p.pop(key, None)
                    if stage in ("scanning", "file_done"):
                        if kb == targets[-1]:
                            p["total"] = complete + evt.get("file_total", 0)
                        if "skipped" in evt:
                            p["skipped"] = skipped + evt["skipped"]
                        p["failed_count"] = failed + evt.get("failed_count", 0)
                        p["searchable_count"] = searchable + evt.get("searchable_count", 0)
                    receipt = None
                    if stage == "file_done":
                        p["current"] = complete + evt["file_index"]
                        receipt = kb, evt["file"], evt["file_hash"] if evt.get("success") else None
                    _checkpoint(
                        engine, tid, stage, p, receipt=receipt, work=work if names is not None else None
                    )

                opts = {"force_reindex": bool(row["force"]), "event_cb": progress}
                if only.get(kb) is not None:
                    opts["only_files"] = set(only[kb])
                if done[kb]:
                    opts["completed_files"] = done[kb]
                if outputs[kb]:
                    opts["ocr_outputs"] = outputs[kb]

                def under_lock():
                    _verify(engine, row)
                    if row["retry_of"] and only.get(kb) is None:
                        if _input_signature(engine, kb, row["project"]) != json.loads(row["inputs"])[kb]:
                            raise _Invalidated()

                with sync_locks.guard_writers(under_lock):
                    if kb == "theory":
                        rep = engine.sync_theory(**opts)
                    else:
                        rep = engine.sync_primary(project=row["project"], **opts)
                _verify(engine, row)
                counts = rep.to_dict()
                results[kb] = counts
                overview[kb] = {key: value for key, value in counts.items() if isinstance(value, int)}
                overview[kb].update(
                    warning_count=len({w["file"] for w in counts["warnings"]}),
                    issue_count=len(counts["errors"]) + len(counts["warnings"]),
                    errors=counts["errors"][:100],
                    warnings=counts["warnings"][:100],
                )
                complete = p["current"]
                searchable += counts.get("searchable_count", 0)
                failed += len(counts.get("errors", []))
                skipped += counts.get("skipped_count", 0)
                p = dict(
                    kb=kb,
                    overview=overview,
                    current=complete,
                    failed_count=failed,
                    searchable_count=searchable,
                    skipped=skipped,
                )
                work[kb] = [entry["file"] for entry in counts["errors"]]
                _checkpoint(engine, tid, "scanning", p, report=results, work=work)
            status = "attention" if failed or any(x["warnings"] for x in results.values()) else "done"
            p["total"] = complete
            t = time.time()
            with _db(engine, write=True) as db:
                db.execute("DELETE FROM completed WHERE job=?", (tid,))
                if not failed:
                    db.execute("DELETE FROM auto_ocr WHERE job=?", (tid,))
                db.execute(
                    """UPDATE jobs SET stage='done', status=?,progress=?,updated=?,finished=?,only_files=NULL
                              WHERE id=? AND status='running'""",
                    (status, _json(p), t, t, tid),
                )
        except (_Invalidated, Exception) as exc:
            with _db(engine, write=True) as db:
                _finish_error(db, tid, _CHANGED if isinstance(exc, _Invalidated) else explain(exc, "sync"))


def _launch(engine, tid):
    """Pass only the configuration and index locations and an opaque job ID. Detach RPC pipes."""
    path = engine.config.config_path.resolve()
    _check(path.is_file(), "后台同步需要本机配置文件。请在工作台确认当前资料库，或改为等待同步。")
    extra = {"start_new_session": True}
    if os.name == "nt":
        extra = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    proc = subprocess.Popen(
        [
            sys.executable,
            "-IB",
            "-m",
            "paper_rag.sync_worker",
            "--config",
            str(path),
            "--index",
            str(engine.config.index_dir),
            "--task-id",
            tid,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        **extra,
    )

    # Reap exit status while this host exists. No RPC connection is needed to finish the work.
    def watch():
        proc.wait()
        try:
            with _db(engine, write=True) as db:
                row = db.execute("SELECT * FROM jobs WHERE id=?", (tid,)).fetchone()
                if row and (not row["claimed"] or _interrupted(engine.config.index_dir, row)):
                    _finish_error(db, tid, _LOST, "interrupted")
        except Exception:
            pass  # A later reader still detects process death via the ownership lock.

    threading.Thread(target=watch, daemon=True).start()


def start(engine, tid, executor=None):
    try:
        if executor is None:
            _launch(engine, tid)
        else:
            # Acquire before joining the thread pool queue. A slow other job
            # cannot cause a healthy queued request to be declared interrupted.
            lease = ExitStack()
            try:
                if not lease.enter_context(sync_locks.hold(engine.config.index_dir, _job_key(tid))):
                    lease.close()
                    return
                future = executor.submit(execute, engine, tid, leased=True)
                future.add_done_callback(lambda _: lease.close())
            except BaseException:
                lease.close()
                raise
    except Exception as exc:
        with _db(engine, write=True) as db:
            _finish_error(db, tid, "后台任务未能启动，请检查本机安装，已完成的索引仍保留。")
        raise InputProblem("后台任务未能启动，请检查本机安装后重试。") from exc


def submit(engine, *, background=False, executor=None, **options):
    """Legacy callers still receive their report. New callers can reconnect by either ID."""
    _check(type(background) is bool or background == "auto", "background 请选择 true、false 或 auto。")
    automatic = background == "auto"
    if automatic:
        _check(options.get("request_id") is not None,
               "自动接续请先指定唯一 request_id。断线后可按这个编号查回任务。")
    tid, new = reserve(engine, defer_inventory=automatic, **options)
    if new:
        if background:
            start(engine, tid, executor)
        else:
            execute(engine, tid)
    result = query(engine, task_id=tid)
    if not background:
        while result["task"]["status"] == "running":
            time.sleep(0.2)
            result = query(engine, task_id=tid)
        if result["task"]["status"] == "error":
            raise InputProblem(result["task"]["error"])
        return result["report"]
    if automatic:
        result["request_id"] = options["request_id"]
        result["next_action"] = "调用 kb_status，沿用本次 request_id 或 task_id 查询。请勿换编号重复提交。"
    result["reused"] = not new
    result["already_running"] = not new and result["task"]["status"] == "running"
    return result


@contextmanager
def project_mutation(config, project, thread_lock=None, *, templates=False):
    """Keep a queued sync's project binding intact, including its theory phase."""
    project = normalize_nfc(validate_project_name(project))
    idx = check_unlinked(config.index_dir)
    idx.mkdir(parents=True, exist_ok=True)  # A CLI mount can be the first operation.
    # Hold admission through the edit, in transfer_guard's lock order. Otherwise
    # reserve() could bind a new job between the check and the directory change.
    with sync_locks.hold(idx, "admission") as admitted:
        if not admitted:
            yield False
            return
        with sync_locks.mutation_lock(config, "primary", thread_lock) as owns:
            changing = not (templates and (config.primary_dir / project).is_dir())
            if owns and changing and (idx / ".sync" / "jobs.sqlite3").exists():
                with _ledger(idx, write=True) as db:
                    # Expire an unclaimed, timed-out request before allowing
                    # the edit so a late worker cannot claim it mid-rename.
                    _recover(idx, db)
                    owns = not db.execute(
                        """SELECT 1 FROM jobs WHERE status='running' AND kb IN ('all','primary')
                           AND (project IS NULL OR project=?) LIMIT 1""",
                        (project,),
                    ).fetchone()
            yield owns


@contextmanager
def transfer_guard(engine):
    """Block switch/restore while a detached job owns the old library."""
    from .backup import BUSY
    from . import review_runtime

    idx = engine.config.index_dir
    with ExitStack() as stack:
        for key in ("admission", "theory", "primary"):
            _check(stack.enter_context(sync_locks.hold(idx, key)), BUSY)
        _check(not review_runtime.active(engine), BUSY)
        if (idx / ".sync" / "jobs.sqlite3").exists():
            with _db(engine, write=True) as db:
                _recover(idx, db)
                _check(not db.execute("SELECT 1 FROM jobs WHERE status='running'").fetchone(), BUSY)
        yield
