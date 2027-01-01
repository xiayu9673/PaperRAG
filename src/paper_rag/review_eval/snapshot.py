"""Freeze only the fields being evaluated. Never approve a suggestion or alter a publication."""

from __future__ import annotations

import json

from .align import digest, edits, require, text

EDITIONS = {
    "original": "原始转录",
    "draft": "忠实草稿",
    "published": "已确认忠实稿",
    "candidate": "独立候选稿",
    "readable": "易读整理稿",
}


def snapshot(
    *,
    project,
    doc,
    version,
    segments,
    edition="candidate",
    publication="",
    revision="",
    proposals=None,
    proposal_id=None,
):
    """Portable input for offline experiments. version identifies the exact source bytes."""
    for value in (project, doc, version):
        text(value, 1024, nonempty=True)
    require(edition in EDITIONS and isinstance(segments, list) and segments)
    text(publication, 128)
    text(revision, 128)
    require(bool(publication) == (edition == "published"), "确认稿缺少对应的发布版本。")
    require(proposal_id is None or (type(proposal_id) is int and proposal_id > 0 and edition == "candidate"))
    require(proposals is None or isinstance(proposals, list))
    seen = set()
    turns = []
    for s in segments:
        require(isinstance(s, dict))
        key = text(s.get("id"), 120, nonempty=True)
        require(key not in seen, "发言段编号重复，请先核对原稿。")
        seen.add(key)
        raw = text(s.get("original"))
        speaker = text(s.get("speaker", ""), 256)
        require(type(s.get("folded", False)) is bool)
        t = {
            "id": key,
            "original": raw,
            "speaker": speaker,
            "candidate": text(s.get("candidate")),
            "candidate_speaker": text(s.get("candidate_speaker", speaker), 256),
            "location": text(s.get("location", ""), 512),
            "time": text(s.get("time", ""), 80),
            "folded": bool(s.get("folded", False)),
        }
        require(edition == "readable" or not t["folded"], "忠实稿不能使用易读折叠。")
        require(edition != "original" or (t["candidate"] == raw and speaker == t["candidate_speaker"]))
        if "patches" in s:
            t["patches"] = s["patches"]
            require(isinstance(t["patches"], dict) and set(t["patches"]) <= {"body"})
            if "body" in t["patches"]:
                require(isinstance(t["patches"]["body"], list))
                for a, b, replacement in t["patches"]["body"]:
                    require(type(a) is int and type(b) is int)
                    text(replacement)
                edits(t, "body")
        turns.append(t)
    result = {
        "schema": 1,
        "project": project,
        "doc": doc,
        "version": version,
        "revision": revision,
        "edition": edition,
        "proposal_id": proposal_id,
        "publication": publication,
        "segments": turns,
        "proposals": proposals or [],
    }
    return dict(result, fingerprint=digest(result))


def check_snapshot(data):
    require(isinstance(data, dict) and data.get("schema") == 1)
    rebuilt = snapshot(
        **{
            k: data[k]
            for k in (
                "project",
                "doc",
                "version",
                "revision",
                "edition",
                "proposal_id",
                "publication",
                "segments",
                "proposals",
            )
        }
    )
    require(data == rebuilt, "评测快照内容或版本不一致。请重新导出。")
    return rebuilt


def from_core(core, project, path, version, edition, publication="", proposal_id=None):
    """Read the existing review record without invoking open (which can create/rebase)."""
    from paper_rag.review_core import STALE, _render
    from paper_rag.review_text import time_label

    require(edition in EDITIONS)
    require((proposal_id is not None) == (edition == "candidate"))
    rel, source = core._resolve(project, core._project(project), path)
    with core.store._lock:
        row = core._record(project, rel)
        require(row and row["version"] == version, STALE)
        core._assert_source(row, source)
        require(not core._old_clock_parse(row, source), STALE)
        history = core._proposals(version, history=True)
        patches = {}
        if edition == "published":
            require(
                publication and publication == row["published_id"], "确认稿已撤回或重新发布，请重新选择。"
            )
            turns = json.loads(row["published_json"])
        elif edition == "original":
            turns = json.loads(row["segments_json"])
            from paper_rag.review_text import mark_times

            mark_times(turns, json.loads(row["progress_json"]).get("times", {}))
        else:
            if edition == "candidate":
                # Simulate exactly one pending proposal on the original. Never combine rival edits.
                approved = [
                    dict(p, status="approved")
                    for p in history
                    if p["id"] == proposal_id
                    and p["status"] == "pending"
                    and p["target"] == "corrected"
                    and p["type"] not in ("listen", "fact", "fold")
                    and not p.get("withdrawn_edit")
                ]
                require(len(approved) == 1, "这条待核建议已变化，请重新选择。")
            else:
                approved = [p for p in history if p["status"] == "approved" and not p.get("withdrawn_edit")]
            turns = _render(row, approved)
            from paper_rag.review_decisions import spans
            by_segment = {}
            for p in approved:
                by_segment.setdefault(p["segment_id"], []).append(p)
            for key, items in by_segment.items():
                for p, a, b, replacement in spans(items):
                    if edition == "readable" or p["target"] == "corrected":
                        patches.setdefault(key, []).append([a, b, replacement])
        result = []
        for s in turns:
            key = (
                "original" if edition == "original" else "readable" if edition == "readable" else "corrected"
            )
            clock = "" if s.get("time_warning") else time_label(s.get("start"))
            if clock and s.get("calibrated"):
                clock += "（手工校时）"
            turn = {
                "id": s["id"],
                "original": s["original"],
                "candidate": s[key],
                "speaker": s["speaker"],
                "candidate_speaker": s.get(key + "_speaker", s["speaker"]),
                "location": s["location"],
                "folded": edition == "readable" and s.get("folded", False),
                "time": clock,
            }
            if s["id"] in patches:
                turn["patches"] = {"body": sorted(patches[s["id"]])}
            result.append(turn)
        # Keep first proposals and all later decisions in the local replay only.
        log = [
            {
                k: p.get(k)
                for k in (
                    "id",
                    "segment_id",
                    "target",
                    "type",
                    "original",
                    "suggestion",
                    "status",
                    "reason",
                    "source",
                    "created_at",
                    "start",
                    "end",
                    "history",
                    "withdrawn_edit",
                )
            }
            for p in history
        ]
        return snapshot(
            project=project,
            doc=rel,
            version=row["digest"],
            segments=result,
            edition=edition,
            publication=publication,
            revision=version,
            proposal_id=proposal_id,
            proposals=log,
        )
