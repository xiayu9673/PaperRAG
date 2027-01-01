"""Versioned, project-scoped transcript overlays. Never writes to the source tree."""
from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from collections import Counter, defaultdict
from contextlib import contextmanager
from pathlib import Path

from paper_rag import source_roles
from paper_rag.feedback import InputProblem
from paper_rag.review_policy import PolicyLibrary, citation
from paper_rag.platform_utils import check_unlinked
from paper_rag.review_rules import SPEAKER_KINDS, effective_terms, local_proposals, simple_format, terms_from_upload
from paper_rag.review_text import CLOCK_PARSER, TRANSCRIPT_FORMATS, mark_times, parse_turns
from paper_rag.studio_db import WITHDRAWN_EDIT, _utc_now, is_policy_path, normalize_relative_path

STALE = "原件已变化，旧记录已保留。请重新打开文稿，核对原件后再继续。"
_TYPES = {"entity", "speaker", "number", "format", "fold", "fact", "listen", "text"}
_ANNOTATIONS = {"listen", "fact", "fold"}
_ANN_LABELS = {"fact": "事实旁注", "listen": "建议回听"}
_UNSAFE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_ASCII_WORD_CHAR = re.compile(r"[A-Za-z0-9]")


def _short_clock(seconds: float | None) -> str:
    if seconds is None or not isinstance(seconds, (int, float)) or seconds < 0 or not math.isfinite(seconds):
        return ""
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def _join_readable_parts(parts: list[str]) -> str:
    if not parts:
        return ""
    out = parts[0]
    for nxt in parts[1:]:
        if not nxt:
            continue
        if out and _ASCII_WORD_CHAR.match(out[-1]) and _ASCII_WORD_CHAR.match(nxt[0]):
            out += " " + nxt
        else:
            out += nxt
    return out


def format_readable_transcript(
    segments: list[dict],
    *,
    has_review: bool,
    approved_count: int = 0,
    confirmed: bool = False,
) -> dict:
    """Format transcript turns into a readable reading edition for document preview."""
    paragraphs: list[str] = []
    outline: list[dict] = []
    folded_count = 0
    offset = 0
    seen_buckets: set[int] = set()
    max_start = 0.0

    cur_speaker: str | None = None
    cur_clock = ""
    cur_start: float | None = None
    last_start: float | None = None
    cur_parts: list[str] = []
    cur_chars = 0
    cur_notes: list[str] = []

    def flush() -> None:
        nonlocal offset, cur_speaker, cur_clock, cur_start, last_start, cur_parts, cur_chars, cur_notes
        if not cur_parts and not cur_notes:
            return
        body = _join_readable_parts(cur_parts).strip()
        prefix_items: list[str] = []
        if cur_clock:
            prefix_items.append(f"[{cur_clock}]")
        if cur_speaker:
            prefix_items.append(f"{cur_speaker}：")
        prefix = " ".join(prefix_items)
        if prefix and not prefix.endswith("："):
            para = f"{prefix} {body}".strip()
        else:
            para = f"{prefix}{body}".strip()
        if cur_notes:
            para = (para + "\n" + "\n".join(cur_notes)).strip()
        if para:
            if cur_start is not None:
                bucket = int(cur_start // 600)
                # Preview and full-text views slice this same outline at their own limits.
                if bucket not in seen_buckets:
                    seen_buckets.add(bucket)
                    b_clock = _short_clock(bucket * 600)
                    snippet = body[:22].replace("\n", " ").strip()
                    label = f"{b_clock} · {cur_speaker}" if cur_speaker else b_clock
                    if snippet:
                        label = f"{label}：{snippet}"
                    outline.append({"title": label[:80], "offset": offset, "level": 0})
            paragraphs.append(para)
            offset += len(para) + 2
        cur_speaker = None
        cur_clock = ""
        cur_start = None
        last_start = None
        cur_parts = []
        cur_chars = 0
        cur_notes = []

    for seg in segments:
        if has_review and seg.get("folded"):
            folded_count += 1
            continue
        text = str((seg.get("readable") if has_review else seg.get("original")) or "").strip()
        if not text:
            continue
        speaker = str((seg.get("readable_speaker") if has_review else seg.get("speaker")) or "").strip()
        start = seg.get("start")
        if isinstance(start, (int, float)) and math.isfinite(start) and start >= 0:
            max_start = max(max_start, float(start))
        else:
            start = None
        notes = [
            f"〔{_ANN_LABELS.get(n.get('type', ''), '旁注')}〕"
            + "　".join(p for p in (n.get("suggestion"), n.get("reason"), n.get("evidence")) if p)
            for n in (seg.get("annotations") or [])
            if has_review
        ]
        time_gap = (
            start is not None and last_start is not None and (start - last_start) >= 30.0
        )
        can_merge = (
            cur_parts
            and cur_speaker == speaker
            and not cur_notes
            and not notes
            and not time_gap
            and cur_chars + len(text) <= 320
        )
        if not can_merge:
            flush()
            cur_speaker = speaker
            cur_start = start
            cur_clock = _short_clock(start)
        cur_parts.append(text)
        cur_chars += len(text)
        if start is not None:
            last_start = start
        if notes:
            cur_notes.extend(notes)
            flush()
    flush()

    full_text = "\n\n".join(paragraphs)
    if max_start < 600 or len(outline) < 2:
        outline = []
    return {
        "text": full_text,
        "outline": outline,
        "stats": {
            "has_review": has_review,
            "approved_count": approved_count,
            "folded_count": folded_count,
            "total_segments": len(segments),
            "visible_segments": len(segments) - folded_count,
            "confirmed": confirmed,
        },
    }


def _encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _field(body, key, limit, default=""):
    value = body.get(key, default)
    if not isinstance(value, str) or len(value) > limit or _UNSAFE.search(value):
        raise InputProblem(f"请检查输入内容，每项最多 {limit} 字，不支持控制字符。")
    return value


def _identifier(body):
    number = body.get("id")
    if isinstance(number, str) and re.fullmatch(r"[0-9]{1,18}", number):
        number = int(number)
    if type(number) is not int or not 0 < number < 2**63:
        raise InputProblem("这条记录已失效，请刷新后重新选择。")
    return number


def _supported(rel):
    return (not is_policy_path(rel) and Path(rel).suffix.casefold() in TRANSCRIPT_FORMATS and not
            rel.casefold().endswith((".ocr.md", ".oxr.md", ".snapshot.md")))


def _digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _segment(turns, body):
    turn = turns.get(_field(body, "segment_id", 64))
    if not turn:
        raise InputProblem("没有找到对应的发言段，请重新打开文稿并核对原句。")
    return turn


def _proposal(row):
    return dict(json.loads(row["metadata_json"]), id=row["id"], type=row["proposal_type"],
                original=row["original_text"], suggestion=row["proposed_text"], status=row["status"],
                reason=row["rationale"], source=row["created_by"], created_at=row["created_at"])


def _anchor(turn, proposal):
    """No fuzzy offsets on writes. Python offsets here count original Unicode code points."""
    kind = _field(proposal, "type", 32)
    target = _field(proposal, "target", 32, "corrected")
    if kind not in _TYPES or target not in {"corrected", "readable"}:
        raise InputProblem("请检查修改类型和目标文稿。")
    source = turn["speaker"] if kind == "speaker" else turn["original"]
    original = _field(proposal, "original", 120000)
    suggestion = _field(proposal, "suggestion", 120000)
    if kind == "speaker":
        target = "corrected"
        if original != source or not suggestion.strip() or len(suggestion) > 120 or "\n" in suggestion:
            raise InputProblem("请核对原发言人并填写新的发言人代号。")
    elif not original or original not in source:
        raise InputProblem("建议没有对应的原文字句，请对照原始转录稿检查。")
    if kind not in _ANNOTATIONS and original == suggestion:
        raise InputProblem("修改内容与原文相同，请重新填写或保留原文。")
    start = proposal.get("start")
    if start is None:
        start = 0 if kind == "speaker" else source.index(original)
        if kind != "speaker" and source.find(original, start + 1) >= 0:
            raise InputProblem("同一段中有多处相同文字，请选中具体位置或扩大原句范围。")
    end = start + len(original) if type(start) is int else None
    if end is None or start < 0 or end > len(source) or source[start:end] != original:
        raise InputProblem("修改位置与原文不一致，请重新选择。")
    if kind == "fold":
        target = "readable"
    if kind in {"fact", "listen"}:
        target = "corrected"  # Only side notes, never textual edits.
    return {
        "segment_id": turn["id"], "target": target, "start": start, "end": end,
        "prefix": source[max(0, start-24):start], "suffix": source[end:end+24],
        "evidence": _field(proposal, "evidence", 4096),
        "low_risk": (kind == "format" and target == "readable"
                     and simple_format(original, suggestion, source)),
        "history": [],
    }


def _conflict(a, b):
    if a["segment_id"] != b["segment_id"] or a["id"] == b["id"]:
        return False
    if a["type"] in {"fact", "listen"} or b["type"] in {"fact", "listen"}:
        return False
    if "speaker" in (a["type"], b["type"]):
        return a["type"] == b["type"]
    if "fold" in (a["type"], b["type"]):
        return a["type"] == b["type"]
    return a["start"] < b["end"] and b["start"] < a["end"]


def _render(row, proposals):
    """Project approved raw spans without allowing any output to become a new match."""
    segments = json.loads(row["segments_json"])
    progress = json.loads(row["progress_json"])
    checked = set(progress.get("checked", []))
    grouped = defaultdict(list)
    for p in proposals:
        if p["status"] == "approved":
            grouped[p["segment_id"]].append(p)
    for seg in segments:
        corrected = readable = seg["original"]
        speaker = seg["speaker"]
        folded = False
        annotations = []
        for p in sorted(grouped[seg["id"]], key=lambda p: p["start"], reverse=True):
            if p["type"] == "speaker":
                speaker = p["suggestion"]
            elif p["type"] == "fold":
                folded = True
            elif p["type"] in _ANNOTATIONS:
                annotations.append(p)
            else:
                a, b = p["start"], p["end"]
                if seg["original"][a:b] != p["original"]:
                    raise InputProblem(STALE)
                readable = readable[:a] + p["suggestion"] + readable[b:]
                if p["target"] == "corrected":
                    corrected = corrected[:a] + p["suggestion"] + corrected[b:]
        seg.update(corrected=corrected, readable=readable, corrected_speaker=speaker,
                   readable_speaker=speaker, checked=seg["id"] in checked,
                   folded=folded, annotations=annotations)
    mark_times(segments, progress.get("times", {}))
    return segments


def _changed(segments, snapshot):
    fields = ("corrected", "corrected_speaker", "start", "end")
    return any(a[k] != b[k] for a, b in zip(segments, snapshot, strict=True) for k in fields)


class ReviewCore:
    def __init__(self, engine):
        self.engine = engine
        self.store = engine.studio_store
        self.db = self.store._conn
        self.edit_tickets = {}
        self._clock_checks = {}

    def _project(self, project):
        if not isinstance(project, str) or not project.strip():
            raise InputProblem("请先选择一个一手资料项目。")
        self.engine.reload_config_if_changed()
        projects = self.engine.config.resolve_primary_projects()
        if project not in projects:
            raise InputProblem("项目已变更，请刷新后重新选择。")
        return projects[project]

    def _resolve(self, project, root, rel):
        path = normalize_relative_path(rel) if isinstance(rel, str) else ""
        if is_policy_path(path):
            raise InputProblem("「政策与档案」是本项目已核验的参考资料，请在访谈稿中点「查找依据」查阅。")
        if (not path or rel.startswith(("/", "\\")) or ":" in rel
                or any(part.startswith(".") for part in path.split("/")) or not _supported(path)):
            raise InputProblem("请选择当前项目中的 TXT、Markdown、Word、SRT、VTT 或转写 JSON 访谈稿。")
        if self.store.get_annotation("primary", path, project).get("material_kind") not in ("", "interview"):
            raise InputProblem("这份资料已归为非访谈材料。需要校对时，请先在资料列表中更改类型。")
        target = check_unlinked(root / path, root)
        if not target.is_file():
            raise InputProblem("未找到原件。请核对文件位置或外部磁盘连接，再重新打开文稿。")
        return path, target

    def check_review_role(self, project, path):
        if source_roles.current(self.store, project, path):
            raise InputProblem("作者成果不参加访谈清洗。若这是原始访谈，请在资料详情核对「检索用途」。")

    def _record(self, project, path):
        return self.db.execute(
            "SELECT * FROM review_documents WHERE project=? AND relative_path=? AND active=1",
            (project, path),
        ).fetchone()

    def _new_record(self, project, path, target, digest):
        turns = parse_turns(target)
        if _digest(target) != digest:
            raise InputProblem(STALE)
        self.db.execute(
            """INSERT INTO review_documents(project,relative_path,version,digest,segments_json,created_at,progress_json)
               VALUES(?,?,?,?,?,?,?)""",
            (project, path, uuid.uuid4().hex, digest, _encode(turns), _utc_now(), _encode({"clock_parser": CLOCK_PARSER})),
        )
        return self._record(project, path)

    @contextmanager
    def _transaction(self):
        # Serialize approval/checkpoint updates, including other Studio processes.
        with self.store._lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            yield

    def _proposals(self, version, *, history=False):
        result = []
        for row in self.db.execute(
                f"SELECT p.*, ({WITHDRAWN_EDIT}) AS withdrawn FROM cleaning_proposals p WHERE version=? ORDER BY id",
                (version,)):
            if row["withdrawn"]:
                if history:
                    result.append(dict(_proposal(row), withdrawn_edit=True))
            else:
                result.append(_proposal(row))
        return result

    def _assert_source(self, row, target):
        root = self._project(row["project"])
        if root / row["relative_path"] != target or _digest(check_unlinked(target, root)) != row["digest"]:
            raise InputProblem(STALE)

    def history_paths(self, project):
        """Include detached source files in the local export before unmounting a project."""
        self._project(project)
        with self.store._lock:
            return [r[0] for r in self.db.execute(
                "SELECT DISTINCT relative_path FROM review_documents WHERE project=? ORDER BY relative_path",
                (project,),
            )]

    def published_keys(self):
        return {key: revision for key, (revision, _) in self.published_sources().items()}

    def published_sources(self):
        with self.store._lock:
            return {(r[0], r[1]): (r[2], r[3]) for r in self.db.execute(
                """SELECT d.project,d.relative_path,d.published_id,d.digest FROM review_documents d
                   LEFT JOIN doc_annotations a ON a.kb='primary' AND a.project=d.project
                       AND a.relative_path=d.relative_path
                   WHERE d.active=1 AND d.published_id!='' AND coalesce(a.material_kind,'') IN ('','interview')"""
            ) if not is_policy_path(r[1])}

    def readable_preview(self, project: str, rel_path: str, target: Path) -> dict:
        """Build a read-only readable-edition preview for structured transcripts (.json/.srt/.vtt)."""
        norm_rel = normalize_relative_path(rel_path) if rel_path else ""
        if project and norm_rel and not is_policy_path(norm_rel):
            kind = self.store.get_annotation("primary", norm_rel, project).get("material_kind")
            if kind in ("", "interview"):
                with self.store._lock:
                    row = self._record(project, norm_rel)
                    if row is not None:
                        try:
                            digest = _digest(target)
                            if row["digest"] == digest and not self._old_clock_parse(row, target):
                                proposals = self._proposals(row["version"])
                                approved_count = sum(1 for p in proposals if p["status"] == "approved")
                                segments = _render(row, proposals)
                                return format_readable_transcript(
                                    segments,
                                    has_review=True,
                                    approved_count=approved_count,
                                    confirmed=bool(row["published_id"]),
                                )
                        except (OSError, InputProblem):
                            pass
        turns = parse_turns(target)
        mark_times(turns, {})
        return format_readable_transcript(turns, has_review=False, approved_count=0, confirmed=False)

    def published(self, project, rel_path):
        if (is_policy_path(rel_path) or
                self.store.get_annotation("primary", rel_path, project).get("material_kind") not in ("", "interview")):
            return None
        with self.store._lock:
            row = self._record(project, normalize_relative_path(rel_path))
            if not row or not row["published_id"]:
                return None
            _, path = self._resolve(project, self._project(project), rel_path)
            self._assert_source(row, path)
            if self._old_clock_parse(row, path):
                raise InputProblem("旧版的发言人或时码识别有变化，请在清洗工作台重新解析后核对。")
            return {"version": row["published_id"], "source_version": row["version"],
                    "segments": json.loads(row["published_json"])}

    def _list(self, project, root):
        live = self.engine.list_live_files(kb="primary", project=project)
        with self.store._lock:
            counts = {
                key: self.db.execute(f"SELECT COUNT(*) FROM {table} WHERE {condition}project=?", (project,)).fetchone()[0]
                for key, table, condition in [
                    ("rules", "cleaning_rules", ""), ("proposals", "cleaning_proposals", ""),
                    ("annotations", "doc_annotations", "kb='primary' AND "),
                    ("gaps", "gap_items", "kb='primary' AND "),
                    ("reports", "ai_reports", "kb='primary' AND report_type!='gap_progress' AND "),
                ]
            }
            records = {r["relative_path"]: r for r in self.db.execute(
                f"""SELECT relative_path,digest,version,published_id,json_array_length(segments_json) AS total,
                       coalesce(json_array_length(progress_json,'$.checked'),0) AS checked,
                       (SELECT count(*) FROM cleaning_proposals p WHERE p.version=d.version AND p.status='pending'
                           AND NOT ({WITHDRAWN_EDIT})) AS pending
                   FROM review_documents d WHERE project=? AND active=1""", (project,)
            )}
        files = []
        for f in live:
            path = f["relative_path"]
            if f.get("draft_label") or not _supported(path) or f.get("material_kind", "") not in ("", "interview"):
                continue
            row = records.get(path)
            stale = False
            if row:
                try:
                    stale = _digest(check_unlinked(root / path, root)) != row["digest"]
                except (OSError, PermissionError):
                    stale = True
            files.append({"rel_path": path, "title": f["title"], "stale": stale, "material_kind": f.get("material_kind", ""),
                          "confirmed": bool(row and row["published_id"] and not stale),
                          **{key: row[key] if row else 0 for key in ("total", "checked", "pending")}})
        return {"files": files, "counts": counts,
                "policy_count": sum(is_policy_path(f["relative_path"]) and not f.get("draft_label") for f in live)}

    def _terms(self, project, include_global=False):
        rows = self.store.list_cleaning_rules(project)
        if include_global:
            with self.store._lock:
                rows += [dict(r) for r in self.db.execute(
                    "SELECT * FROM cleaning_rules WHERE project='' AND rule_type='global_glossary' ORDER BY id DESC")]
        return [{"id": r["id"], "canonical": r["canonical_value"], "alias": r["source_pattern"],
                 "kind": r["kind"] or "专名", "reason": r["rationale"], "rel_path": r["relative_path"],
                 "scope": "global" if not r["project"] else "file" if r["relative_path"] else "project"}
                for r in rows if r["enabled"] and r["rule_type"] in ("entity_glossary", "global_glossary")]

    def _add_terms(self, project, root, terms, rel, scope=None, *, literal=False):
        if scope not in (None, "file", "project", "global"):
            raise InputProblem("请选择当前访谈、项目或全局通用词表。")
        def key(layer, path, kind, value):
            return (layer, path, kind == "speaker", value)
        existing = {}
        for t in self._terms(project, include_global=scope == "global"):
            existing.setdefault(key(t["scope"], t["rel_path"], t["kind"], t["alias"]), set()).add(t["canonical"])
        now = _utc_now()
        added = 0
        checked_path = None
        for term in terms:
            canonical = _field(term, "canonical", 100).strip()
            alias = _field(term, "alias", 1024).strip()
            kind = _field(term, "kind", 40).strip() or "专名"
            reason = _field(term, "reason", 1024).strip()
            layer = scope or ("file" if kind in SPEAKER_KINDS else "project")
            if not canonical:
                raise InputProblem("请填写词条的标准写法。")
            if kind in SPEAKER_KINDS:
                kind = "speaker"
                if layer != "file" or not alias or alias == canonical:
                    raise InputProblem("发言人代号只能加入当前访谈词表，请填写不同的原标签和新写法。")
            path = ""
            if layer == "file":
                if checked_path is None:
                    checked_path, target = self._resolve(project, root, rel)
                    record = self._record(project, checked_path)
                    if record:
                        self._assert_source(record, target)
                    else:
                        self._new_record(project, checked_path, target, _digest(target))
                path = checked_path
            values = [alias] if literal or not alias else re.split(r"[,，、;；\n]+", alias)
            for value in values:
                value = value.strip()
                known = existing.setdefault(key(layer, path, kind, value), set())
                if canonical in known or (not value and alias):
                    continue
                if value and known:
                    raise InputProblem("这一层词表已有该错写的其他标准写法。请先核对旧词条，或改用更具体的词表。")
                if value == canonical:
                    raise InputProblem("标准写法与错写相同，请核对后再加入。")
                global_term = layer == "global"
                self.db.execute(
                    """INSERT INTO cleaning_rules(project,rule_type,source_pattern,canonical_value,rationale,
                       kind,relative_path,enabled,confirmed_by_human,created_at,updated_at)
                       VALUES(?,?,?,?,?,?,?,1,1,?,?)""",
                    ("" if global_term else project, "global_glossary" if global_term else "entity_glossary",
                     value, canonical, reason, kind, path, now, now),
                )
                known.add(canonical)
                added += 1
        return {"added": added}

    def _remember(self, project, root, path, original, suggestion, kind, layers):
        if not isinstance(layers, list) or any(k not in ("file", "project", "global") for k in layers):
            raise InputProblem("请重新选择保存词条的范围。")
        if not layers:
            return 0
        if (kind not in ("speaker", "entity", "text") or not original.strip() or not suggestion.strip()
                or max(len(original), len(suggestion)) > 100 or "\n" in original + suggestion):
            raise InputProblem("只有简短的文字、专名或发言人修正可加入词表，请取消勾选或缩短词条。")
        term = dict(canonical=suggestion, alias=original, kind="speaker" if kind == "speaker" else "专名",
                    reason="人工核对")
        return sum(self._add_terms(project, root, [term], path, scope, literal=True)["added"]
                   for scope in dict.fromkeys(layers))

    def _document(self, row, stale):
        proposals = self._proposals(row["version"])
        segments = _render(row, proposals)
        current = row["published_id"] and not stale
        return {"version": row["version"], "confirmed": bool(current), "stale": stale,
                "published_id": row["published_id"], "segments": segments,
                "dirty": bool(current and _changed(segments, json.loads(row["published_json"]))),
                "proposals": proposals, "total": len(segments),
                "checked": sum(s["checked"] for s in segments),
                "pending": sum(p["status"] == "pending" for p in proposals)}


    def _insert(self, row, proposals, source):
        """All sources, including agents, can only create pending, source-verified proposals."""
        turns = {s["id"]: s for s in json.loads(row["segments_json"])}
        seen = set()
        accepted = set()
        for item in self._proposals(row["version"]):
            key = (item["segment_id"], item["target"], item["type"], item["start"], item["original"])
            if item["status"] == "approved" and item["type"] not in _ANNOTATIONS:
                accepted.add((item["segment_id"],item["start"],item["original"],item["suggestion"]))
            seen.add((*key, item["suggestion"]))
            for event in item["history"]:
                seen.add((*key, event["suggestion"]))
        added = 0
        # Match obvious name corrections on this machine, even when no references
        # were shared with the agent. Matching a name does not approve a correction.
        policy, evidence = None, {}
        for proposal in proposals:
            if not isinstance(proposal, dict):
                raise InputProblem("修改建议格式不完整，请检查原句、建议和位置。")
            turn = _segment(turns, proposal)
            meta = _anchor(turn, proposal)
            reason = _field(proposal, "reason", 4096)
            kind = proposal["type"]
            original, suggestion = proposal.get("original", ""), proposal.get("suggestion", "")
            key = (turn["id"], meta["target"], kind, meta["start"], original, suggestion)
            if key in seen or (source == "local" and kind == "entity" and
                               (turn["id"],meta["start"],original,suggestion) in accepted):
                continue
            seen.add(key)
            if kind == "entity" and source in ("local", "api", "agent") and 2 <= len(suggestion) <= 80:
                policy = policy or PolicyLibrary(self.engine, row["project"])
                if suggestion not in evidence:
                    refs = policy.search(suggestion, limit=3, automatic=True)
                    evidence[suggestion] = next((citation(r) for r in refs if suggestion in r["excerpt"]), "")
                if evidence[suggestion] and evidence[suggestion] not in meta["evidence"]:
                    meta["evidence"] = (evidence[suggestion] + "\n" + meta["evidence"]).strip()[:4096]
            now = _utc_now()
            meta["history"].append(dict(status="pending", suggestion=suggestion, at=now))
            self.db.execute(
                """INSERT INTO cleaning_proposals(
                    project,relative_path,version,proposal_type,line_start,line_end,original_text,
                    proposed_text,rationale,status,created_by,created_at,metadata_json
                ) VALUES (?,?,?,?,?,?,?,?,?,'pending',?,?,?)""",
                (row["project"], row["relative_path"], row["version"], kind,
                 turn["line_start"], turn["line_end"], original, suggestion, reason,
                 source, now, _encode(meta)),
            )
            added += 1
        return added

    def add_proposals(self, project, rel_path, version, proposals, source, checkpoint=None):
        if not isinstance(proposals, list):
            raise InputProblem("请提交待核对的修改建议列表。")
        root = self._project(project)
        path, target = self._resolve(project, root, rel_path)
        with self._transaction():
            row = self._record(project, path)
            if not row or row["version"] != version:
                raise InputProblem(STALE)
            added = self._insert(row, proposals, source)
            self._assert_source(row, target)
            if checkpoint is not None:
                checkpoint(added)
            return added

    def _decide(self, row, body, turns, batch=False):
        proposals = self._proposals(row["version"])
        if batch:
            seg = _segment(turns, body)
            selected = [p for p in proposals if p["segment_id"] == seg["id"]
                        and p["low_risk"] and p["status"] == "pending"]
            if "ids" in body:
                preview = body["ids"]
                if (not isinstance(preview, list) or not all(type(i) is int for i in preview)
                        or sorted(preview) != sorted(p["id"] for p in selected)):
                    raise InputProblem("待核对的格式建议已变化，请重新预览本段后再接受。")
            status = "approved"
        else:
            pid = _identifier(body)
            selected = [p for p in proposals if p["id"] == pid]
            status = body.get("status")
        if not selected or status not in ("approved", "rejected", "pending"):
            raise InputProblem("建议已变更，请重新打开文稿，核对后再决定。")
        for p in selected:
            if status == "approved" and any(other["status"] == "approved" and _conflict(p, other)
                                             for other in proposals):
                raise InputProblem("已有修改覆盖这处文字。请先撤销冲突的修改，或保留原文。")
            if status != "pending" and p["status"] != "pending":
                raise InputProblem("已处理过这条建议，请刷新后查看。")
            revision = dict(p)
            if not batch and status == "approved":
                revision["suggestion"] = body.get("suggestion", p["suggestion"])
                if p["type"] == "fact":
                    revision["evidence"] = _field(body, "evidence", 4096, p["evidence"]).strip()
                    if not revision["evidence"]:
                        raise InputProblem("请点「修改后接受」补充可核对的出处，或先查找本地依据。")
            turn = turns[p["segment_id"]]
            meta = _anchor(turn, revision)  # also recalculate risk after a user edit
            if batch and not meta["low_risk"]:
                raise InputProblem("此处需要单独核对，请逐条处理。")
            now = _utc_now()
            meta["history"] = p["history"] + [dict(
                status=status, suggestion=revision["suggestion"], evidence=revision["evidence"], at=now
            )]
            self.db.execute(
                """UPDATE cleaning_proposals SET proposed_text=?, status=?, reviewed_at=?, metadata_json=?
                   WHERE version=? AND id=?""",
                (revision["suggestion"], status, now, _encode(meta), row["version"], p["id"]),
            )
            p["status"] = status
        return {"changed": len(selected)}

    def _progress(self, row, action, body, turns):
        progress = json.loads(row["progress_json"])
        published = row["published_id"]
        snapshot = row["published_json"]
        event = {"action": action, "at": _utc_now()}
        if action == "check":
            turn = _segment(turns, body)
            value = body.get("checked")
            if type(value) is not bool:
                raise InputProblem("请重新选择检查状态。")
            checks = set(progress.get("checked", []))
            (checks.add if value else checks.discard)(turn["id"])
            progress["checked"] = sorted(checks)
            event.update(segment_id=turn["id"], checked=value)
        elif action == "time":
            turn = _segment(turns, body)
            if body.get("clear") is True:
                progress.setdefault("times", {}).pop(turn["id"], None)
                event.update(segment_id=turn["id"], cleared=True, original=turn["clock"])
            else:
                start, end = body.get("start"), body.get("end")
                for t in (start, end):
                    if t is not None and (type(t) not in (int, float) or not 0 <= t <= 3_600_000 or not math.isfinite(t)):
                        raise InputProblem("请填写有效的时间码，不能为负数。")
                if end is not None and (start is None or end <= start):
                    raise InputProblem("片段结束时间应晚于开始时间。")
                if start is None and end is None and not turn.get("clock"):
                    progress.setdefault("times", {}).pop(turn["id"], None)
                    event.update(segment_id=turn["id"], cleared=True, original=turn["clock"])
                else:
                    progress.setdefault("times", {})[turn["id"]] = dict(start=start, end=end)
                    event.update(segment_id=turn["id"], start=start, end=end, original=turn["clock"])
        elif action == "confirm":
            approved = [p for p in self._proposals(row["version"]) if p["status"] == "approved"]
            segments = _render(row, approved)
            if not any(t["corrected"].strip() for t in segments):
                raise InputProblem("校对稿没有正文，请先核对已接受的修改。")
            published = uuid.uuid4().hex
            snapshot = _encode(segments)
            event.update(version=published, approved=[p["id"] for p in approved])
        else:
            event.update(version=published)
            published = snapshot = ""
        switched = action == "unconfirm" and bool(row["published_id"])
        if action == "confirm":
            switched = not row["published_id"] or _changed(segments, json.loads(row["published_json"]))
        if switched:
            self.store.archive_review_summary(row["project"], row["relative_path"], event)
        progress.setdefault("history", []).append(event)
        self.db.execute(
            "UPDATE review_documents SET progress_json=?,published_id=?,published_json=? WHERE id=?",
            (_encode(progress), published, snapshot, row["id"]),
        )
        return {"ok": True, "published_id": published}

    def _old_clock_parse(self, row, target):
        # A version's original segments are immutable. Do not silently rewrite
        # approved transcripts or move annotations when upgrading the parser.
        if json.loads(row["progress_json"]).get("clock_parser") == CLOCK_PARSER:
            return False
        version = row["version"]
        if version not in self._clock_checks:
            old = json.loads(row["segments_json"])
            self._clock_checks[version] = any(s.get("clock") for s in old) and old != parse_turns(target)
        return self._clock_checks[version]

    def _rebase(self, row, target, digest):
        """Offer only unambiguous earlier changes, always with fresh human approval."""
        matching_source = digest == row["digest"]
        if matching_source and not self._old_clock_parse(row, target):
            raise InputProblem("当前原稿没有变化，无需重新定位。")
        progress = json.loads(row["progress_json"])
        event = {"action": "rebase", "at": _utc_now()}
        self.store.archive_review_summary(row["project"], row["relative_path"], event)
        progress.setdefault("history", []).append(event)
        self.db.execute(
            "UPDATE review_documents SET active=0,progress_json=? WHERE id=?", (_encode(progress), row["id"])
        )
        # A replacement file can refer to a different recording, even under the same name.
        if not matching_source:
            self.db.execute(
                "DELETE FROM cleaning_rules WHERE project=? AND relative_path=? AND kind='speaker'",
                (row["project"], row["relative_path"]),
            )
        fresh = self._new_record(row["project"], row["relative_path"], target, digest)
        segments = json.loads(fresh["segments_json"])
        if matching_source:
            # Transfers are safe only for unchanged turns at the very same source location.
            by_line = {(s["location"], s["speaker"], s["original"]): s["id"] for s in segments}
            ids = {s["id"]: new for s in json.loads(row["segments_json"])
                   if (new := by_line.get((s["location"], s["speaker"], s["original"])))}
            retained = {"clock_parser": CLOCK_PARSER,
                        "checked": [ids[k] for k in progress.get("checked", []) if k in ids],
                        "times": {ids[k]: v for k, v in progress.get("times", {}).items() if k in ids}}
            self.db.execute("UPDATE review_documents SET progress_json=? WHERE id=?", (_encode(retained), fresh["id"]))
        exact = defaultdict(list)
        for segment in segments:
            exact[(segment["speaker"], segment["original"])].append(segment)
        previous = {s["id"]: s for s in json.loads(row["segments_json"])}
        # A repeated utterance in the previous version may now occur just once.
        # Without a reliable anchor, do not transfer it to a different speaker turn.
        previous_counts = Counter((s["speaker"], s["original"]) for s in previous.values())
        unmatched = 0
        proposed = []
        for p in self._proposals(row["version"]):
            if p["status"] == "rejected":
                continue
            old = previous[p["segment_id"]]
            key = old["speaker"], old["original"]
            if previous_counts[key] > 1:
                unmatched += 1
                continue
            choices = exact.get(key, [])
            if len(choices) == 1:
                new = choices[0]
                start = p["start"]
            elif not choices and p["type"] not in {"speaker", "fold"} and (p["prefix"] or p["suffix"]):
                needle = p["prefix"] + p["original"] + p["suffix"]
                matches = [(s, s["original"].index(needle) + len(p["prefix"]))
                           for s in segments if needle in s["original"] and old["speaker"] == s["speaker"]]
                if (len(matches) != 1 or matches[0][0]["original"].count(needle) != 1
                        or sum(s["original"].count(needle) for s in previous.values()
                               if s["speaker"] == old["speaker"]) != 1):
                    unmatched += 1
                    continue
                new, start = matches[0]
            else:
                unmatched += 1
                continue
            proposed.append({**p, "start": start, "segment_id": new["id"],
                             "reason": ("原稿有变化，请重新核对。" + p["reason"])[:4096]})
        added = self._insert(fresh, proposed, "rebase")
        return {"version": fresh["version"], "added": added, "unmatched": unmatched}

    def _initialize(self, project, path, target, digest, *, scanning):
        """Called only in an immediate transaction, with no active record."""
        if scanning:
            # A first scan must not silently accept replacement bytes, even
            # if the earlier source has just been archived, or not yet reviewed.
            indexed = self.engine.primary_store.indexed_source(str(target))
            if indexed and indexed["file_hash"] != digest:
                raise InputProblem(STALE)
        restored = self.store._restore_review(project, path, digest)
        row = self._record(project, path)
        if scanning:
            if not restored and self.db.execute(
                "SELECT 1 FROM review_trash WHERE project=? AND relative_path=? LIMIT 1", (project, path)
            ).fetchone():
                raise InputProblem(STALE)
            self._resolve(project, self._project(project), path)
            self.check_review_role(project, path)
        return row or self._new_record(project, path, target, digest)

    def handle(self, action: str, body: dict):
        project, rel = body.get("project"), body.get("rel_path")
        root = self._project(project)
        if action == "list":
            return self._list(project, root)
        if action in ("edit_preview", "edit_apply", "edit_undo"):
            from paper_rag import review_edits
            edit = {"edit_preview": review_edits.preview, "edit_apply": review_edits.apply,
                    "edit_undo": review_edits.undo}[action]
            return edit(self, project, root, body)
        if action == "terms":
            rows = self._terms(project, include_global=body.get("include_global") is True)
            if rel:
                rows = [t for t in rows if not t["rel_path"] or t["rel_path"] == rel]
            return {"terms": rows}
        if action in {"term_add", "term_import"}:
            terms = [body] if action == "term_add" else terms_from_upload(body)
            with self._transaction():
                return self._add_terms(project, root, terms, rel, body.get("term_scope"))
        if action == "term_delete":
            with self._transaction():
                if body.get("term_scope") == "global":
                    changed = self.db.execute("DELETE FROM cleaning_rules WHERE project='' AND rule_type='global_glossary' AND id=?",
                                              (_identifier(body),)).rowcount
                else:
                    changed = self.db.execute("DELETE FROM cleaning_rules WHERE project=? AND id=? "
                                              "AND (relative_path='' OR relative_path=?)",
                                              (project, _identifier(body), rel or "")).rowcount
                if not changed:
                    raise InputProblem("未找到该词条，请刷新词表。")
                return {"deleted": changed}
        if action not in {"open", "rebase", "propose", "decide", "approve_format",
                          "time", "check", "confirm", "unconfirm", "scan"}:
            raise InputProblem("未知校对操作，请刷新工作台。")
        path, target = self._resolve(project, root, rel)
        with self._transaction():
            row = self._record(project, path)
            digest = _digest(target)
            if action == "scan":
                self.check_review_role(project, path)
            first_scan = action == "scan" and not row and "version" not in body
            if not row and (action == "open" or first_scan):
                row = self._initialize(project, path, target, digest, scanning=first_scan)
            if action == "open":
                repair = row["digest"] == digest and self._old_clock_parse(row, target)
                return {**self._document(row, row["digest"] != digest or repair), "clock_repair": repair,
                        "source_digest": row["digest"]}
            if action == "scan" and row and not first_scan and not body.get("version"):
                raise InputProblem("这份稿件已有校对记录。请重新打开，按当前版本检查。")
            if not row or (not first_scan and row["version"] != body.get("version")):
                raise InputProblem(STALE)
            if action == "rebase":
                return self._rebase(row, target, digest)
            if digest != row["digest"] or self._old_clock_parse(row, target):
                raise InputProblem(STALE)
            turns = {s["id"]: s for s in json.loads(row["segments_json"])}
            if action == "propose":
                result = {"added": self._insert(row, [body], "manual")}
            elif action in {"decide", "approve_format"}:
                result = self._decide(row, body, turns, batch=action == "approve_format")
                if action == "decide" and body.get("status") == "approved" and body.get("save_to"):
                    chosen = next(p for p in self._proposals(row["version"]) if p["id"] == _identifier(body))
                    result["terms_added"] = self._remember(project, root, path, chosen["original"],
                                                          chosen["suggestion"], chosen["type"], body["save_to"])
            elif action in {"time", "check", "confirm", "unconfirm"}:
                result = self._progress(row, action, body, turns)
            elif action == "scan":
                terms = effective_terms(self._terms(project, include_global=True), path)
                rules = local_proposals(list(turns.values()), terms, path)
                result = {"added": self._insert(row, rules, "local"), "version": row["version"]}
            self._assert_source(row, target)
            return result

    def export(self, body):
        from paper_rag.review_export import download
        project = body.get("project")
        root = self._project(project)
        path = normalize_relative_path(_field(body, "rel_path", 4096))
        with self.store._lock:
            row = self._record(project, path)
            if not row or (body.get("version") and body["version"] != row["version"]):
                raise InputProblem(STALE)
            history = []
            if body.get("target") == "history":
                for version in self.db.execute(
                    "SELECT * FROM review_documents WHERE project=? AND relative_path=? ORDER BY id",
                    (project, path),
                ):
                    history.append((version, self._proposals(version["version"], history=True)))
            else:
                _, target = self._resolve(project, root, body.get("rel_path"))
                self._assert_source(row, target)
            doc = self._document(row, False)
        return download(path, body.get("format"), body.get("target"), doc, history)
