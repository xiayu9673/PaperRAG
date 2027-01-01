"""Human-only decisions for a specific version, preview and selection."""

from __future__ import annotations

import secrets
import time

from .feedback import InputProblem
from .review_core import _anchor, _encode, _field, _identifier, _render, _segment
from .review_decisions import STALE_VIEW, Decisions, changed_span
from .review_text import time_label
from .studio_db import _utc_now

EXPIRED = "预览已过期或范围已变。请重新核对当前文稿，本次没有应用。"
CHANGED = "这批决定后来有变动。请在核对记录中逐项查看，其他决定未变。"


def state(core, row, proposals=None, segments=None):
    if proposals is None:
        proposals = core._proposals(row["version"])
    if segments is None:
        segments = _render(row, proposals)
    return Decisions(core, row, proposals, segments)


def _metadata(turn, p, revision, line_checks):
    meta = _anchor(turn, revision, line_checks=line_checks)
    if any(meta[k] != p[k] for k in ("start", "end", "prefix", "suffix", "target")):
        raise InputProblem(STALE_VIEW)
    # Provenance is local only. A submitted proposal cannot set this field.
    for k in ("spelling_match", "rule_id", "review_note"):
        if k in p:
            meta[k] = p[k]
    return meta


def save(core, row, turn, p, status, *, revision=None, event=None, note=None, line_checks=None):
    revision = revision or p
    meta = _metadata(turn, p, revision, line_checks)
    now = _utc_now()
    record = dict(status=status, suggestion=revision["suggestion"], evidence=revision["evidence"], at=now)
    if event:
        record.update(event)
    if note is not None:
        meta["review_note"] = record["note"] = note
    meta["history"] = p["history"] + [record]
    changed = core.db.execute(
        """UPDATE cleaning_proposals SET proposed_text=?,status=?,reviewed_at=?,metadata_json=?
           WHERE id=? AND project=? AND relative_path=? AND version=? AND status=?""",
        (
            revision["suggestion"],
            status,
            now,
            _encode(meta),
            p["id"],
            row["project"],
            row["relative_path"],
            row["version"],
            p["status"],
        ),
    )
    if not changed.rowcount:
        raise InputProblem(STALE_VIEW)


def _connected(view, focus):
    # Choose one reading and reject only *direct* alternatives. In an A-B-C
    # chain A and C can both be valid, even though the set is presented together.
    candidates = {focus}
    todo = [focus]
    while todo:
        current = todo.pop()
        extra = view.rivals.get(current, set()) - candidates
        candidates.update(extra)
        todo.extend(extra)
    return candidates


def _select(view, kind, focus, segment):
    if kind == "format":
        if segment is not None and (not isinstance(segment, str) or segment not in view.turns):
            raise InputProblem("请重新选择要预览的发言段。")
        return {
            i
            for i, p in view.items.items()
            if p["lane"] == "format" and (segment is None or p["segment_id"] == segment)
        }
    if type(focus) is not int or focus not in view.items or view.items[focus]["lane"] != kind:
        raise InputProblem(STALE_VIEW)
    if kind == "exact":
        rule = view.items[focus]["rule_id"]
        return {i for i, p in view.items.items() if p["lane"] == "exact" and p["rule_id"] == rule}
    if kind == "conflict":
        return _connected(view, focus)
    raise InputProblem("请重新选择格式、词表或冲突建议。")


def _context(view, p, *, format_preview=False):
    turn = view.turns[p["segment_id"]]
    speaker = p["type"] == "speaker"
    source = turn["speaker"] if speaker else turn["original"]
    a, b, replacement = p["start"], p["end"], p["suggestion"]
    # Point back to the immutable selection, but show accepted wording in a
    # formatting preview. Offset corrections use code points, not JS length.
    if format_preview:
        if p.get("repositioned"):
            a, b, replacement = changed_span(p)
        raw = source[a:b]
        offsets = view.applied.get(p["segment_id"], ())
        delta = sum(len(new) - (right - left) for left, right, new in offsets if right <= a)
        source = turn["readable"]
        a, b = a + delta, b + delta
        if source[a:b] != raw:
            raise InputProblem(STALE_VIEW)
    return dict(
        id=p["id"],
        segment_id=p["segment_id"],
        type=p["type"],
        target=p["target"],
        location=turn["location"],
        speaker=turn["speaker"],
        time=None if turn.get("time_warning") else time_label(turn.get("start")),
        original=source[a:b],
        suggestion=replacement,
        before=source[max(0, a - 54) : a],
        after=turn["original"][:94] if speaker else source[b : b + 54],
        start=p["start"],
        end=p["end"],
        display_start=a,
        source=p["source"],
        status=p["status"],
        reason=p["reason"],
        evidence=p["evidence"],
        repositioned=p.get("repositioned", False),
    )


def preview(core, row, view, body):
    kind = _field(body, "kind", 24)
    focus = body.get("id")
    segment = body.get("segment_id")
    if kind not in ("format", "exact", "conflict") or (kind != "format" and segment is not None):
        raise InputProblem("请重新选择要核对的建议和范围。")
    if kind == "format":
        focus = None
    ids = _select(view, kind, focus, segment)
    if not ids:
        raise InputProblem("当前范围没有可一起处理的建议。请检查筛选条件，或逐项核对。")
    places = {k: i for i, k in enumerate(view.turns)}

    def position(i):
        item = view.items[i]
        return places[item["segment_id"]], item["start"], i

    chosen = sorted(ids, key=position)
    rows = []
    locked = set()
    for i in chosen:
        item = view.items[i]
        card = _context(view, item, format_preview=kind == "format" or item.get("repositioned"))
        if kind == "conflict":
            fixed = view.blockers.get(i, set())
            locked.update(fixed)
            card.update(blocked=bool(fixed or i in view.deferred), rivals=sorted(view.rivals.get(i, ())))
        rows.append(card)
    rule = view.rules[view.items[focus]["rule_id"]] if kind == "exact" else None
    now = time.monotonic()
    ticket = secrets.token_urlsafe(24)
    core.decision_tickets = {k: v for k, v in core.decision_tickets.items() if v["expires"] > now}
    while len(core.decision_tickets) >= 12:
        core.decision_tickets.pop(next(iter(core.decision_tickets)))
    root = core._project(row["project"])
    identity = root.stat()
    core.decision_tickets[ticket] = dict(
        expires=now + 600,
        stamp=view.stamp,
        kind=kind,
        focus=focus,
        root=(root, identity.st_dev, identity.st_ino),
        segment=segment,
        ids=ids,
    )
    return dict(
        ticket=ticket,
        kind=kind,
        items=rows,
        rule=rule,
        accepted=[_context(view, view.items[i]) for i in sorted(locked, key=position)],
        remaining=view.counts["pending"] - len(ids),
        deferred=view.counts["deferred"],
        project=row["project"],
        rel_path=view.path,
    )


def commit(core, row, view, kind, chosen, statuses, *, manual=None):
    group = secrets.token_hex(16)
    winner = next((i for i in chosen if statuses[i] == "approved"), None)
    for i in chosen:
        p = view.items[i]
        turn = view.turns[p["segment_id"]]
        if p["status"] != "pending" or statuses[i] not in ("approved", "rejected"):
            raise InputProblem(STALE_VIEW)
        if statuses[i] == "approved":
            view.require_approval(p, resolving=kind == "conflict")
        event = dict(action="decision_group", decision_group=group, kind=kind, count=len(chosen))
        if kind == "conflict" and winner and winner != i:
            event["displaced_by"] = winner
        if kind == "exact":
            event["rule"] = {k: v for k, v in view.rules[p["rule_id"]].items() if k != "rel_path"}
        revision = None
        if manual is not None and statuses[i] == "approved":
            if (
                kind != "conflict"
                or not manual.strip()
                or p["type"] == "fold"
                or manual == p["suggestion"]
                or p.get("repositioned")
            ):
                raise InputProblem("请填写核对后的不同写法，或取消手写选项。")
            revision = dict(p, suggestion=manual)
            event.update(human_revision=True, prior_suggestion=p["suggestion"])
        save(core, row, turn, p, statuses[i], event=event, revision=revision, line_checks=view.line_checks)
    # Validate the combined projection before committing any changes.
    final = core._proposals(row["version"])
    _render(row, final)
    return dict(
        changed=len(chosen),
        decision_group=group,
        kind=kind,
        approved=sum(statuses[i] == "approved" for i in chosen),
        rejected=sum(statuses[i] == "rejected" for i in chosen),
    )


def apply(core, row, view, body):
    token = _field(body, "ticket", 96)
    plan = core.decision_tickets.pop(token, None)
    root = core._project(row["project"])
    identity = root.stat()
    if (
        not plan
        or plan["expires"] <= time.monotonic()
        or plan["stamp"] != view.stamp
        or plan["root"] != (root, identity.st_dev, identity.st_ino)
        or body.get("confirmed") is not True
    ):
        raise InputProblem(EXPIRED)
    kind = plan["kind"]
    eligible = _select(view, kind, plan["focus"], plan["segment"])
    chosen = body.get("selected")
    if (
        eligible != plan["ids"]
        or not isinstance(chosen, list)
        or len(chosen) > len(eligible)
        or any(type(n) is not int or n not in eligible for n in chosen)
        or len(chosen) != len(set(chosen))
    ):
        raise InputProblem("只可选择本次预览的建议，每处只能选择一次。")
    if "manual" in body and (kind != "conflict" or not chosen):
        raise InputProblem("请先明确选择要手动修改的原句。")
    if kind == "conflict":
        if body.get("reject_all") is True and not chosen:
            return commit(core, row, view, kind, sorted(eligible), dict.fromkeys(eligible, "rejected"))
        if len(chosen) != 1 or body.get("reject_all", False) is not False:
            raise InputProblem("请明确选择一条写法，或保留已有内容。")
        winner = chosen[0]
        rivals = sorted(view.rivals.get(winner, ()))
        outcomes = dict.fromkeys(rivals, "rejected")
        outcomes[winner] = "approved"
        manual = _field(body, "manual", 120000) if "manual" in body else None
        return commit(core, row, view, kind, [winner, *rivals], outcomes, manual=manual)
    if body.get("reject_all") or not chosen:
        raise InputProblem("请勾选已核对的建议，未勾选的保留待审。")
    return commit(core, row, view, kind, chosen, dict.fromkeys(chosen, "approved"))


def undo(core, row, view, body):
    batch = _field(body, "decision_group", 64)
    members = view.groups.get(batch)
    if not members or body.get("confirmed") is not True:
        raise InputProblem(CHANGED)
    for p in members:
        last = p["history"][-1]
        if (
            last["count"] != len(members)
            or p["status"] != last["status"]
            or last["suggestion"] != p["suggestion"]
        ):
            raise InputProblem(CHANGED)
        original = dict(p, suggestion=last.get("prior_suggestion", p["suggestion"]))
        save(
            core,
            row,
            view.turns[p["segment_id"]],
            p,
            "pending",
            revision=original,
            line_checks=view.line_checks,
            event=dict(action="undo_decision_group", undo_group=batch, count=len(members)),
        )
    return {"changed": len(members)}


def decide(core, row, view, body, *, batch):
    """Keep the legacy per-segment endpoint, with the same live checks as the preview."""
    if batch:
        seg = _segment(view.turns, body)
        available = _select(view, "format", None, seg["id"])
        ids = body.get("ids")
        if "ids" in body and (
            not isinstance(ids, list)
            or any(type(n) is not int for n in ids)
            or sorted(ids) != sorted(available)
        ):
            raise InputProblem("待核对的格式建议已变化，请重新预览本段后再接受。")
        if not available:
            raise InputProblem("此处需要单独核对，请逐条处理。")
        return commit(core, row, view, "format", sorted(available), dict.fromkeys(available, "approved"))
    p = view.items.get(_identifier(body))
    status = body.get("status")
    if not p or status not in ("approved", "rejected", "pending", "unverified"):
        raise InputProblem("请重新打开文稿，核对后再决定。")
    supplying_evidence = (
        p["type"] == "fact"
        and p["status"] == "unverified"
        and status == "approved"
        and bool(_field(body, "evidence", 4096).strip())
    )
    if status != "pending" and p["status"] != "pending" and not supplying_evidence:
        raise InputProblem("已处理过这条建议，请刷新后查看。")
    if status == "pending" and p["status"] == "pending":
        raise InputProblem("这条建议已在待核对列表中。")
    turn = view.turns[p["segment_id"]]
    revision = dict(p)
    note = None
    if status == "unverified":
        if p["type"] != "fact":
            raise InputProblem("仅事实提醒可标为已阅未核。")
        note = _field(body, "note", 1000).strip()
    event = {}
    if status == "approved":
        revision["suggestion"] = _field(body, "suggestion", 120000, p["suggestion"])
        handwritten = revision["suggestion"] != p["suggestion"]
        # A deliberate new wording from the single-item editor never
        # decides the rival proposals. Group resolution is explicit.
        alternative = (
            handwritten
            and revision["suggestion"].strip()
            and all(
                view.items[i]["suggestion"] != revision["suggestion"] for i in view.rivals.get(p["id"], ())
            )
        )
        view.require_approval(p, resolving=bool(alternative))
        if handwritten:
            event.update(human_revision=True, prior_suggestion=p["suggestion"])
        if p.get("repositioned") and revision["suggestion"] != p["suggestion"]:
            raise InputProblem("该处已有文字修正。请回到原句重新选择要编辑的部分。")
        if p["type"] == "fact":
            revision["evidence"] = _field(body, "evidence", 4096, p["evidence"]).strip()
            if not revision["evidence"]:
                raise InputProblem("请点「修改后接受」补充可核对的出处，或先查找本地依据。")
    if status == "pending" and p["history"][-1].get("human_revision"):
        revision["suggestion"] = p["history"][-1]["prior_suggestion"]
    save(core, row, turn, p, status, revision=revision, note=note, event=event, line_checks=view.line_checks)
    return {"changed": 1}
