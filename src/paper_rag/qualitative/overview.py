"""Small matrix responses and lazy, independently verified evidence pages."""

from __future__ import annotations

import json
import time
from collections import OrderedDict
from dataclasses import dataclass

from paper_rag.evidence_store import Records, check, encode, fingerprint
from paper_rag.indexer import compute_file_sha256, source_stamp
from paper_rag.platform_utils import check_unlinked
from paper_rag.qualitative.codes import STALE
from paper_rag.qualitative.comparison import STALE_MATRIX, Matrix, conditions
from paper_rag.qualitative.research import Research, ids

PAGE = 50
CACHE_LIMIT = 8
TTL = 180
_CLOSED = "项目、依据或查询已变化。请重新核对矩阵。"


def revision(rec):
    # Includes writes from background tools, out-of-process writes and rollbacks.
    return (
        rec.serial,
        rec.db.total_changes,
        rec.db.execute("PRAGMA data_version").fetchone()[0],
    )


@dataclass
class Entry:
    expires: float
    files: dict
    digests: dict
    result: str
    guard: str
    independent_cases: bool

    def valid(self, progress):
        if self.expires < time.monotonic():
            return False
        try:
            for i, ((root, path), digest) in enumerate(self.digests.items()):
                if progress:
                    progress("复查资料版本", i, len(self.digests))
                if (
                    source_stamp(check_unlinked(path, root).stat())
                    != self.files[(root, path)]
                    or compute_file_sha256(path) != digest
                ):
                    return False
            return all(
                source_stamp(check_unlinked(path, root).stat()) == stamp
                for (root, path), stamp in self.files.items()
            )
        except InterruptedError:
            raise
        except (OSError, ValueError, RuntimeError):
            return False


def guard(plan):
    return fingerprint(
        [
            sorted(
                (str(p), stamp, plan.checked_files.get((root, p)))
                for (root, p), stamp in plan.files.items()
            ),
            sorted(plan.excluded.items()),
        ]
    )


def packet(api, rec, query, result, stamp):
    result["proof"] = stamp
    result["signature"] = fingerprint(result["rows"])
    result["compact"] = True
    result["ticket"] = api.remember("matrix", rec, (rec.serial, query))
    result["screen"] = api.remember("drill", rec, (rec.serial, query, stamp))
    return {"catalog": Research(rec).catalog(brief=True), "matrix": result}


def cache_key(cfg, rec, version, query):
    return fingerprint(
        [
            rec.scope,
            version,
            query,
            str(cfg.theory_dir.resolve()),
            str(cfg.resolve_primary_projects().get(rec.project, "")),
        ]
    )


def overview(api, body, progress=None):
    store = api.store
    db = store._conn
    with store._lock:
        rec = Records(db, api.engine.config, body)
        if "serial" in body:
            check(body["serial"] == rec.serial, STALE)
        version = revision(rec)
        query = {k: body[k] for k in ("filters", "cases", "columns") if k in body}
        key = cache_key(api.engine.config, rec, version, query)
        cache = getattr(api, "_screen_cache", None)
        if cache is None:
            cache = api._screen_cache = OrderedDict()
        entry = cache.pop(key, None)
    if entry and entry.valid(progress):
        with store._lock:
            current = Records(db, api.engine.config, rec.scope)
            check(revision(current) == version, STALE)
            result = json.loads(entry.result)
            result["filters"] = conditions(query.get("filters", {}))
            cache[key] = entry
            while len(cache) > CACHE_LIMIT:
                cache.popitem(last=False)
            return packet(api, current, query, result, entry.guard)
    with store._lock:
        plan = Matrix(rec, query, progress)
    result = plan.run(api, rec.project, compact=True)
    stamp = guard(plan)
    with store._lock:
        current = Records(db, api.engine.config, rec.scope)
        check(revision(current) == version, STALE)
        if (
            plan.reusable
            and len(plan.files) == len(plan.checked_files)
            and len(plan.files) <= 2048
        ):
            # Only aggregates and IDs. Never cache excerpts, filters or source text.
            raw = encode({k: v for k, v in result.items() if k != "filters"})
            if len(raw) <= 1024 * 1024:
                cache[key] = Entry(
                    time.monotonic() + TTL,
                    plan.files,
                    plan.checked_files,
                    raw,
                    stamp,
                    not plan.search
                    and len({x["edition"] for x in plan.items.values()}) <= 1,
                )
                while len(cache) > CACHE_LIMIT:
                    cache.popitem(last=False)
        return packet(api, current, query, result, stamp)


def drill(api, body, progress=None):
    store = api.store
    db = store._conn
    with store._lock:
        rec = Records(db, api.engine.config, body)
        serial, query, previous = api.recall("drill", rec, body)
        check(serial == rec.serial == body.get("serial"), _CLOSED)
        version = revision(rec)
        targets = body.get("targets")
        check(isinstance(targets, list) and 1 <= len(targets) <= 2, _CLOSED)
        wanted = {}
        for t in targets:
            check(isinstance(t, dict), _CLOSED)
            case_id = ids([t.get("case_id")])[0]
            code_id = ids([t.get("code_id")])[0]
            page = t.get("page", 0)
            check(type(page) is int and 0 <= page < 1000000, _CLOSED)
            wanted[case_id, code_id] = page
        check(len(wanted) == len(targets), _CLOSED)
        # In a single-edition grid without document-level absence conditions,
        # only the selected cases contribute to a cell. Recheck all document
        # identities first. Never expand the user's case or column selection.
        key = cache_key(api.engine.config, rec, version, query)
        entry = getattr(api, "_screen_cache", {}).get(key)
    narrow = (
        entry
        and entry.independent_cases
        and entry.guard == previous
        and entry.valid(progress)
    )
    if narrow:
        screen = json.loads(entry.result)
        shown = {r["case_id"] for r in screen["rows"]}
        check(all(c in shown and k in screen["columns"] for c, k in wanted), _CLOSED)
        query = {**query, "cases": sorted({c for c, _ in wanted})}
    with store._lock:
        check(revision(Records(db, api.engine.config, rec.scope)) == version, STALE)
        plan = Matrix(rec, query, progress)
        check(
            all(
                k in plan.columns and any(r["id"] == c for r in plan.cases)
                for c, k in wanted
            ),
            _CLOSED,
        )
    result = plan.run(api, rec.project, targets=wanted)
    if narrow:
        check(
            plan.reusable
            and all(entry.digests.get(p) == v for p, v in plan.checked_files.items())
            and entry.valid(progress),
            STALE_MATRIX,
        )
        # A differing count at the boundary invalidates the displayed screen.
        expected = {
            (row["case_id"], cell["code_id"]): cell["counts"]
            for row in screen["rows"]
            for cell in row["cells"]
        }
        check(
            all(
                expected.get((row["case_id"], cell["code_id"])) == cell["counts"]
                for row in result["rows"]
                for cell in row["cells"]
            ),
            STALE_MATRIX,
        )
    else:
        check(previous == guard(plan), STALE_MATRIX)
    items = {}
    cells = []
    for row in result["rows"]:
        for cell in row["cells"]:
            ref = row["case_id"], cell["code_id"]
            if ref not in wanted:
                continue
            page = wanted[ref]
            cell["case_id"] = ref[0]

            def order(x):
                i = plan.items[x["id"]]
                return (
                    i["title_snapshot"],
                    i["source_id"],
                    i["selector"]["unit"],
                    i["selector"]["start"],
                    i["id"],
                )

            lengths = {}
            for part in ("evidence", "witnesses", "blocked"):
                rows = sorted(cell[part], key=order)
                lengths[part] = len(rows)
                cell[part] = rows[page * PAGE : (page + 1) * PAGE]
                for x in cell[part]:
                    i = plan.items[x["id"]]
                    items[i["id"]] = {
                        "id": i["id"],
                        "source_id": i["source_id"],
                        "source_rev": i["source_rev"],
                        "title": i["title_snapshot"],
                        "edition": i["edition"],
                        "quote": i["exact"][:160]
                        + ("…" if len(i["exact"]) > 160 else ""),
                        "location": i["selector"]["location"],
                    }
            pages = max(1, (max(lengths.values()) + PAGE - 1) // PAGE)
            check(page < pages, _CLOSED)
            cell.update(lengths=lengths, page=page, pages=pages)
            cells.append(cell)
    with store._lock:
        check(revision(Records(db, api.engine.config, rec.scope)) == version, STALE)
    return {"cells": cells, "items": list(items.values()), "serial": serial}


def handle(api, action, body):
    if action.endswith("-stream"):
        return stream(api, action.removesuffix("-stream"), body)
    progress = body.get("_progress")
    if not callable(progress):
        progress = None
    return (drill if action == "drill" else overview)(api, body, progress)


def stream(api, action, body):
    """Read-only work. Stop the worker cooperatively when the view is closed."""
    from threading import Event

    import anyio
    from starlette.responses import JSONResponse, StreamingResponse

    from paper_rag.feedback import InputProblem

    stopped = Event()

    async def frames():
        send, receive = anyio.create_memory_object_stream(4)
        last = [0.0, ""]

        def update(phase, done, total):
            if stopped.is_set():
                raise InterruptedError
            t = time.monotonic()
            if phase == last[1] and t - last[0] < 0.12:
                return
            last[:] = [t, phase]

            def notify():
                try:
                    send.send_nowait(
                        {
                            "phase": "preview",
                            "step": phase,
                            "done": done,
                            "total": total,
                        }
                    )
                except (
                    anyio.WouldBlock,
                    anyio.BrokenResourceError,
                    anyio.ClosedResourceError,
                ):
                    pass

            anyio.from_thread.run_sync(notify)

        def run():
            try:
                payload = api.handle("qa/" + action, {**body, "_progress": update})
                return {"result": payload}
            except InterruptedError:
                return {"error": "已停止读取。"}
            except InputProblem as exc:
                return {"error": str(exc)}
            except (ValueError, OSError, RuntimeError, KeyError, TypeError):
                return {"error": "核对没有完成。请检查项目和原始材料后重新读取。"}

        async def work():
            async with send:
                frame = await anyio.to_thread.run_sync(run)
                if not stopped.is_set():
                    await send.send(frame)

        async with anyio.create_task_group() as group:
            group.start_soon(work)
            try:
                async with receive:
                    async for frame in receive:
                        yield JSONResponse(frame).body + b"\n"
            finally:
                stopped.set()
                group.cancel_scope.cancel()

    return StreamingResponse(
        frames(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store"},
    )
