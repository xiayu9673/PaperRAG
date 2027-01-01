"""Project publication. Each selected edition commits independently of its derived index."""
from __future__ import annotations

import hashlib
import json
import logging

from paper_rag.feedback import InputProblem
from paper_rag.review_core import _changed, _encode, _render
from paper_rag.review_decisions import Decisions

logger = logging.getLogger(__name__)
CHANGED = "预检后原件或校对记录已变化，请重新检查范围。"


def _inspect(core, project, root, rel):
    """Read one consistent draft. Never create a review just because a file is present."""
    path, target = core._resolve(project, root, rel)
    core.check_review_role(project, path)
    with core.store._lock:
        row = core._record(project, path)
        if not row:
            raise InputProblem(CHANGED)
        core._assert_source(row, target)
        if core._old_clock_parse(row, target):
            raise InputProblem("请先打开此稿重新解析时间。")
        proposals = core._proposals(row["version"])
    approved = [p for p in proposals if p["status"] == "approved"]
    segments = _render(row, approved)
    if not any(t["corrected"].strip() for t in segments):
        raise InputProblem("没有可检索的正文，请核对已接受的修改。")
    decisions = Decisions(core, row, proposals, segments)
    counts = decisions.counts
    pending = counts["pending"]
    checked = sum(t["checked"] for t in segments)
    published = row["published_id"]
    info = dict(rel_path=path, pending=pending, decision_counts=counts, checked=checked, total=len(segments),
                approved=len(approved), published=bool(published))
    if published and not _changed(segments, json.loads(row["published_json"])):
        info["repair_id"] = published
    elif not published and not approved and not checked and not json.loads(row["progress_json"]).get("times"):
        info["reason"] = "尚无已接受的修改或检查记录"
    else:
        # Source version alone does not change when an assistant or another window edits a draft.
        state = [project, str(target), row["version"], row["digest"], published, row["segments_json"],
                 row["progress_json"], proposals, decisions.stamp]
        info["stamp"] = hashlib.sha256(_encode(state).encode()).hexdigest()
    return row, target, info


def preview(core, index, project):
    root = core._project(project)
    with core.store._lock:
        paths = [r[0] for r in core.db.execute(
            "SELECT relative_path FROM review_documents WHERE project=? AND active=1 ORDER BY relative_path",
            (project,),
        )]
    items = []
    for rel in paths:
        try:
            _, target, info = _inspect(core, project, root, rel)
            if "repair_id" in info and index.ready(project, rel, target, info["repair_id"]):
                del info["repair_id"]
                info["reason"] = "已发布，可检索"
        except InputProblem as exc:
            info = dict(rel_path=rel, reason=str(exc))
        except OSError:
            info = dict(rel_path=rel, reason="原件不可用，请检查位置和读取权限。")
        except (KeyError, TypeError, ValueError, IndexError):
            info = dict(rel_path=rel, reason="校对记录不完整，请单独打开核对。")
        items.append(info)
    return {"items": items}


def publish_item(core, index, body, progress_cb=None):
    """The window drives the queue so the library gate is released between manuscripts."""
    project, rel = body["project"], body.get("rel_path")
    repair = body.get("repair_id")
    if not isinstance(rel, str) or not rel or body.get("confirmed") is not True:
        raise InputProblem("请先勾选文稿并确认操作。")
    with index.lock:
        root = core._project(project)
        if repair:
            # Retry the saved revision only. A newer, unconfirmed draft must stay private.
            if not isinstance(repair, str) or body.get("stamp"):
                raise InputProblem(CHANGED)
            rel, target = core._resolve(project, root, rel)
            saved = core.published(project, rel)
            if not saved or saved["version"] != repair:
                raise InputProblem(CHANGED)
            version = repair
        else:
            with core._transaction():
                row, target, info = _inspect(core, project, root, rel)
                if not info.get("stamp") or info["stamp"] != body.get("stamp"):
                    raise InputProblem(CHANGED)
                if info["decision_counts"]["unresolved"] and body.get("include_pending") is not True:
                    raise InputProblem("这份稿件仍有待核对建议，请核对范围后再确认。")
                rel = info["rel_path"]
                version = core._progress(row, "confirm", {}, {})["published_id"]
                core._assert_source(row, target)
        try:
            valid = index.refresh(project, rel, progress_cb=progress_cb)
            if valid.get((project, rel)) != version or core.published_keys().get((project, rel)) != version:
                raise InputProblem(CHANGED)
            if not repair:
                core._assert_source(row, target)
        except Exception as exc:
            logger.warning("Review search refresh incomplete (%s)", type(exc).__name__)
            return {"published_id": version, "indexed": False}
        return {"published_id": version, "indexed": True}
