"""Human edits only. Bind a local preview to exact raw spans and current review state."""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import secrets
import time

from paper_rag.feedback import InputProblem
from paper_rag.review_core import STALE, _anchor, _digest, _encode, _field, _proposal
from paper_rag.review_rules import effective_terms, needs_individual, sensitive_context
from paper_rag.review_text import mark_times, parse_turns, time_label
from paper_rag.studio_db import _utc_now

EXPIRED = "预览已过期，或原稿和校对记录已变化。请重新预览，未应用本次修改。"
EDITABLE = {"text", "entity", "number", "format", "speaker"}


def _stamp(row, proposals):
    if not row:
        return None
    return (row["version"], row["published_id"], hashlib.sha256(_encode(proposals).encode()).hexdigest(),
            hashlib.sha256(row["progress_json"].encode()).hexdigest())


def _rules(core,project):
    terms=core._terms(project, include_global=True,with_confirmation=True)
    return terms,hashlib.sha256(_encode(terms).encode()).hexdigest()


def _positions(text, original, speaker, origin):
    if speaker:
        if text == original:
            yield 0
        return
    start = 0
    while (at := text.find(original, start)) >= 0:
        # If the explicitly selected occurrence overlaps another, prefer the selection.
        if origin is not None and at < origin < at + len(original):
            at = origin
        yield at
        start = at + len(original)


def _candidate(proposals, patch, start, picked_id, here):
    """Find a pending proposal to reuse. Do not overwrite decisions made at other sites."""
    end = start + len(patch["original"])
    prior = None
    for item in proposals:
        if item["type"] in ("fact", "fold") or (item["type"] == "speaker") != (patch["type"] == "speaker"):
            continue
        if item["start"] >= end or item["end"] <= start:
            continue
        exact = (item["start"], item["end"]) == (start, end)
        if here and picked_id == item["id"]:
            prior = item
            continue
        if item["type"] == "listen":
            if exact and not prior and item["status"] == "pending":
                prior = item
            continue
        if item["status"] == "approved":
            return None, "已有确认修改"
        if item["status"] == "rejected":
            if not here:
                return None, "曾选择保留原文"
            continue
        if exact and item["target"] == patch["target"] and (here or item["suggestion"] == patch["suggestion"]):
            if not picked_id or not here:
                prior = item
        elif not here:
            return None, "另有待核对建议"
    return prior, ""


def preview(core, project, root, body):
    path, _ = core._resolve(project, root, body.get("rel_path"))
    core.check_review_role(project,path)
    reach = body.get("reach", "one")
    kind = _field(body, "type", 24, "text")
    original = _field(body, "original", 120000)
    suggestion = _field(body, "suggestion", 120000)
    start = body.get("start")
    seg_id = _field(body, "segment_id", 100)
    pid = body.get("proposal_id")
    if (kind not in EDITABLE or reach not in ("one", "file", "project") or type(start) is not int
            or (pid is not None and type(pid) is not int) or not original or (reach != "one" and not original.strip()) or original == suggestion):
        raise InputProblem("请选中要修正的原文，填写不同的写法。")
    if kind == "speaker" and reach == "project":
        raise InputProblem("发言人对照只适用于当前访谈。")
    dest = _field(body, "target", 20, "corrected")
    if dest not in ("corrected", "readable") or (kind == "speaker" and dest != "corrected"):
        raise InputProblem("请核对要修改的文稿版本。")
    patch = dict(type=kind, original=original, suggestion=suggestion, target=dest)
    paths = [path]
    excluded = []
    if reach == "project":
        for file in core._list(project, root)["files"]:
            rel = file["rel_path"]
            if rel == path:
                continue
            # Never infer bulk consent from a supported extension alone.
            folders = rel.split("/")[:-1]
            if not (file["material_kind"] == "interview" or file["total"] or
                    any(part.split("_", 1)[-1] == "访谈转录" for part in folders)):
                excluded.append({"path": rel, "reason": "尚未确认为访谈"})
            elif file["stale"]:
                excluded.append({"path": rel, "reason": "原件已变更"})
            else:
                paths.append(rel)

    refs, cards, stamps = [], [], {}
    terms, rules = _rules(core,project)
    individual=kind in {"entity","number","speaker"} or needs_individual(original,suggestion)
    found_origin = False
    for rel in paths:
        try:
            _, file = core._resolve(project, root, rel)
            core.check_review_role(project,rel)
            digest = _digest(file)
            with core.store._lock:
                row = core._record(project, rel)
                if row and (row["digest"] != digest or core._old_clock_parse(row, file)):
                    raise InputProblem(STALE)
                if rel == path and (not row or row["version"] != body.get("version")):
                    raise InputProblem(STALE)
                proposals = core._proposals(row["version"]) if row else []
            turns = json.loads(row["segments_json"]) if row else parse_turns(file)
            if row:
                mark_times(turns, json.loads(row["progress_json"]).get("times", {}))
        except (InputProblem, OSError, ValueError):
            if rel == path:
                raise InputProblem(STALE) from None
            excluded.append({"path": rel, "reason": "无法读取或原稿已变化"})
            continue
        stamps[rel] = (digest, _stamp(row, proposals))
        individual |= any(t["alias"]==original or t["canonical"] in (original,suggestion)
                          for t in effective_terms(terms,rel))
        by_turn = defaultdict(list)
        for p in proposals:
            by_turn[p["segment_id"]].append(p)
        for turn in turns:
            is_origin = rel == path and seg_id == turn["id"]
            if reach == "one" and not is_origin:
                continue
            text = turn["speaker"] if kind == "speaker" else turn["original"]
            for pos in _positions(text, original, kind == "speaker", start if is_origin else None):
                here = is_origin and start == pos
                if reach == "one" and not here:
                    continue
                prior, block = _candidate(by_turn[turn["id"]], patch, pos, pid, here)
                if here:
                    found_origin = True
                    _anchor(turn, dict(patch, segment_id=seg_id, start=start))
                    if pid is not None:
                        if block:
                            raise InputProblem("此处已有确认修改，请先撤销冲突的修改。")
                        if (not prior or prior["id"] != pid or prior["start"] != start
                                or prior["original"] != original or prior["type"] not in EDITABLE | {"listen"}
                                or prior["status"] not in ("pending", "approved")):
                            raise InputProblem(EXPIRED)
                        if prior["status"] == "approved" and prior["suggestion"] == suggestion:
                            block = "本处已接受"
                    if block and reach == "one":
                        raise InputProblem(block + "，请从已接受记录中编辑或撤销。")
                if sensitive_context(text,pos,pos+len(original)):
                    individual=True
                if prior and prior["type"] in ("speaker","number","entity","listen"):
                    individual=True
                slot = len(cards)
                refs.append(None if block else (rel, turn["id"], pos, prior["id"] if prior else None))
                context = turn["original"][:85] if kind == "speaker" else text[pos+len(original):pos+len(original)+38]
                cards.append(dict(slot=slot, path=rel, segment_id=turn["id"], location=turn["location"],
                                  time=time_label(turn["start"]), speaker=turn["speaker"], here=here, blocked=block,
                                  before=text[max(0,pos-38):pos], after=context))
    if not found_origin:
        raise InputProblem("选中的文字和原始转录不一致，请回到原始转录稿重新选择。")
    now = time.monotonic()
    ticket = secrets.token_urlsafe(24)
    with core.store._lock:
        core.edit_tickets = {t:v for t,v in core.edit_tickets.items() if v["expires"] > now}
        while len(core.edit_tickets) >= 12:
            core.edit_tickets.pop(next(iter(core.edit_tickets)))
        core.edit_tickets[ticket] = dict(expires=now+600, project=project, root=root, path=path, patch=patch,
                                         refs=refs, stamps=stamps, rules=rules, epoch=core.store.project_epoch(project))
    return {"ticket":ticket, "items":cards, "excluded":excluded, "files":len(stamps),
            "individual":individual}


def _write(core, row, turn, patch, start, previous, change, count):
    now = _utc_now()
    data = dict(patch, start=start, segment_id=turn["id"])
    if previous:
        data["evidence"] = previous.get("evidence", "")
    meta = _anchor(turn, data)
    before = None
    if previous:
        before = {k:previous[k] for k in ("type","status","suggestion","target","evidence")}
        for key in ("spelling_match","rule_id"):
            if key in previous:
                before[key]=previous[key]
    meta["history"] = (previous["history"] if previous else []) + [
        dict(at=now, status="approved", suggestion=data["suggestion"], action="edit",
             edit=change, count=count, prior=before)]
    if previous:
        core.db.execute("""UPDATE cleaning_proposals SET proposal_type=?,proposed_text=?,status='approved',
                           reviewed_at=?,metadata_json=? WHERE id=? AND version=?""",
                        (data["type"], data["suggestion"], now, _encode(meta), previous["id"], row["version"]))
    else:
        inserted = core.db.execute("""INSERT INTO cleaning_proposals(project,relative_path,version,proposal_type,line_start,
                          line_end,original_text,proposed_text,rationale,status,created_by,created_at,reviewed_at,
                          metadata_json) VALUES(?,?,?,?,?,?,?,?,?,'approved','manual',?,?,?)""",
                        (row["project"],row["relative_path"],row["version"],data["type"],turn["line_start"],
                         turn["line_end"],data["original"],data["suggestion"],"人工直接修正",now,now,_encode(meta)))
        return inserted.lastrowid
    return previous["id"]


def apply(core, project, root, body):
    with core._transaction():
        plan = core.edit_tickets.pop(str(body.get("ticket","")),None)
        if (not plan or plan["expires"] < time.monotonic() or plan["project"] != project
                or plan["root"] != root or plan["path"] != body.get("rel_path") or body.get("confirmed") is not True):
            raise InputProblem(EXPIRED)
        if (core.store.project_epoch(project)!=plan["epoch"] or _rules(core,project)[1]!=plan["rules"]):
            raise InputProblem(EXPIRED)
        slots = body.get("selected")
        if (not isinstance(slots,list) or not slots or
                any(type(n) is not int or not 0 <= n < len(plan["refs"]) or not plan["refs"][n] for n in slots)
                or len(set(slots)) != len(slots)):
            raise InputProblem("请选择预览中可应用的位置。")
        selected = defaultdict(list)
        for n in slots:
            path, *ref = plan["refs"][n]
            selected[path].append(ref)
        patch, change = plan["patch"], secrets.token_hex(16)
        sources = []
        current_id = None
        for path in set(selected) | {plan["path"]}:
            _, target = core._resolve(project, root, path)
            core.check_review_role(project,path)
            row = core._record(project,path)
            proposals = core._proposals(row["version"]) if row else []
            digest = _digest(target)
            if (digest, _stamp(row, proposals)) != plan["stamps"][path]:
                raise InputProblem(EXPIRED)
            if path not in selected:
                continue
            row = row or core._new_record(project, path, target, digest)
            sources.append((row,target))
            turns = {s["id"]:s for s in json.loads(row["segments_json"])}
            saved = {p["id"]:p for p in proposals}
            for seg_id, start, prior in selected[path]:
                changed_id = _write(core,row,turns[seg_id],patch,start,saved.get(prior),change,len(slots))
                if path == plan["path"] and current_id is None:
                    current_id = changed_id
        layers = body.get("save_to", [])
        added = core._remember(project,root,plan["path"],patch["original"],patch["suggestion"],patch["type"],layers)
        for row, target in sources:
            core._assert_source(row,target)
        return {"edit":change,"changed":len(slots),"files":len(selected),"terms_added":added,
                "current_id":current_id}


def undo(core, project, root, body):
    change = _field(body,"edit",64)
    if not change:
        raise InputProblem("请选择要撤销的修改。")
    with core._transaction():
        rows = core.db.execute("""SELECT * FROM cleaning_proposals WHERE project=? AND status='approved'
                                AND json_valid(metadata_json) AND json_extract(metadata_json,'$.history[#-1].edit')=?""",
                               (project,change)).fetchall()
        if not rows or len(rows) != _proposal(rows[0])["history"][-1]["count"]:
            raise InputProblem("这组修改已发生变化，请在各稿件的已接受记录中分别处理。")
        groups = defaultdict(list)
        for raw in rows:
            groups[raw["relative_path"]].append((raw["version"], _proposal(raw)))
        for path, items in groups.items():
            _, target = core._resolve(project,root,path)
            core.check_review_role(project,path)
            row = core._record(project,path)
            if not row or any(version != row["version"] for version,_ in items):
                raise InputProblem(STALE)
            turns = {s["id"]:s for s in json.loads(row["segments_json"])}
            for _, item in items:
                prior = item["history"][-1]["prior"]
                restored = {**item, **(prior or {"status":"rejected"})}
                meta = _anchor(turns[item["segment_id"]], restored)
                for key in ("spelling_match","rule_id"):
                    if prior and key in prior:
                        meta[key]=prior[key]
                now = _utc_now()
                meta["history"] = item["history"] + [
                    dict(at=now, status=restored["status"], suggestion=restored["suggestion"], action="undo_edit")]
                core.db.execute("""UPDATE cleaning_proposals SET proposal_type=?,proposed_text=?,status=?,
                                 reviewed_at=?,metadata_json=? WHERE id=? AND version=?""",
                                (restored["type"],restored["suggestion"],restored["status"],now,
                                 _encode(meta),item["id"],row["version"]))
            core._assert_source(row,target)
        return {"changed":len(rows),"files":len(groups)}
