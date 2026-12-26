"""Read-only project binding and edition resolution shared by all research tools."""

from __future__ import annotations

import json
import time
from pathlib import Path

from paper_rag.config import load_config
from paper_rag.evidence_resolver import canonical, relative
from paper_rag.evidence_store import binding, check, fingerprint
from paper_rag.feedback import InputProblem
from paper_rag.indexer import source_stamp
from paper_rag.platform_utils import check_unlinked
from paper_rag.store import normalize_nfc
from paper_rag.studio_db import is_fieldnotes_path, is_policy_path

DENIED = "当前研究范围不可用或授权已结束。请在工作台重新核对项目。"
MISSING = "没有找到这份资料。请在本次研究范围内重新选择。"
CHANGED = "资料或版本已变，原引用仍保留。请重新检索并核对出处。"
PENDING = "确认稿已保存，检索更新尚未完成。请在批量发布中重试检索更新。"


def material(kb, rel, ann, edition):
    if kb == "theory":
        return "theory"
    if is_policy_path(rel) or ann.get("material_kind") == "policy":
        return "policy"
    if is_fieldnotes_path(rel) or ann.get("material_kind") == "fieldnotes":
        return "fieldnotes"
    if edition == "confirmed":
        return "cleaned_transcript"
    if ann.get("material_kind") == "interview" or Path(rel).suffix.lower() in (".srt", ".vtt", ".json"):
        return "raw_transcript"
    return "unclassified"


def _identity(path):
    st = path.stat()
    return st.st_dev, st.st_ino, getattr(st, "st_birthtime_ns", 0)


def _stamp(path):
    return source_stamp(path.stat())


def _row(store, project, rel):
    with store._lock:
        row = store._conn.execute(
            "SELECT * FROM documents WHERE project=? AND relative_path=?", (project, rel)
        ).fetchone()
    return dict(row) if row else None


class Scope:
    """The CLI chooses the project once. Tool inputs can only narrow it."""

    def __init__(self, engine, core, index, project):
        self.engine, self.core, self.index = engine, core, index
        self.project = normalize_nfc(project.strip())
        check(self.project, DENIED)
        self.db = engine.studio_store
        self.deadline = time.monotonic() + 7200
        self.idle = time.monotonic() + 1800
        self.closed = False
        cfg = engine.config
        self.configured = cfg.config_path.exists()
        self.roots = self._roots()
        self.binding = self._binding()
        self.space = self._space()

    def _roots(self):
        self.engine.reload_config_if_changed()
        cfg = self.engine.config
        if self.configured:
            check(cfg.config_path.is_file(), DENIED)
            latest = load_config(cfg.config_path)
            check(
                (cfg.primary_dir, cfg.index_dir, cfg.theory_dir)
                == (latest.primary_dir, latest.index_dir, latest.theory_dir),
                DENIED,
            )
        root = cfg.resolve_primary_projects().get(self.project)
        check(root and root.is_dir(), DENIED)
        return {"primary": root, "theory": cfg.theory_dir.resolve()}

    def _binding(self):
        cfg = self.engine.config
        return fingerprint(
            [
                binding(cfg, self.project),
                binding(cfg, ""),
                _identity(cfg.index_dir),
                _identity(cfg.studio_db_path),
            ]
        )

    def _space(self):
        with self.db._lock:
            row = self.db._conn.execute(
                "SELECT id,generation,binding FROM evidence_spaces WHERE project=?", (self.project,)
            ).fetchone()
            if row:
                check(row["binding"] == binding(self.engine.config, self.project), DENIED)
                return row["id"], row["generation"]

    def ensure(self, project=None):
        check(project is None or normalize_nfc(project) == self.project, DENIED)
        try:
            check(not self.closed and time.monotonic() < min(self.idle, self.deadline), DENIED)
            check(self._roots() == self.roots and self._binding() == self.binding, DENIED)
            space = self._space()
            if self.space is None:
                self.space = space
            check(self.space == space, DENIED)
        except Exception:
            self.closed = True
            raise InputProblem(DENIED) from None
        self.idle = time.monotonic() + 1800

    def path(self, kb, rel):
        check(kb in self.roots, MISSING)
        root = self.roots[kb]
        target = check_unlinked(root / relative(rel), root)
        check(target.is_file(), MISSING)
        return target

    def catalog(self, kb):
        return Catalog(self, kb)


class Catalog:
    """A request-local view. A missing or stale index is never proof of publication."""

    def __init__(self, scope, kb):
        check(kb in scope.roots, MISSING)
        self.s, self.kb = scope, kb
        self.project = scope.project if kb == "primary" else ""
        self.raw = scope.engine.get_store(kb)
        self.records = {}
        self.annotations = {}
        self._indexed = {}
        self.turns = {}
        if self.project:
            with scope.db._lock:
                self.turns = {
                    r["relative_path"]: dict(r)
                    for r in scope.db._conn.execute(
                        """SELECT relative_path,version,published_id,digest FROM review_documents
                       WHERE project=? AND active=1""",
                        (self.project,),
                    )
                }

    def ann(self, rel):
        base = canonical(rel)
        if base not in self.annotations:
            self.annotations[base] = self.s.db.get_annotation(self.kb, base, self.project)
        return self.annotations[base]

    def names(self, topic=None, sub_kb=None, keyword=None):
        rows = self.raw.list_documents(
            project=self.project, topic=topic, sub_kb=sub_kb, keyword=keyword
        )
        return [r["relative_path"] for r in rows]

    def prefetch(self):
        with self.raw._lock:
            self._indexed = {
                r["relative_path"]: dict(r)
                for r in self.raw._conn.execute(
                    "SELECT * FROM documents WHERE project=?", (self.project,)
                )
            }
        with self.s.db._lock:
            self.annotations = {
                r["relative_path"]: dict(r)
                for r in self.s.db._conn.execute(
                    """SELECT relative_path, title, author_or_role, year_or_date, material_kind
                  FROM doc_annotations WHERE kb=? AND project=?""",
                    (self.kb, self.project),
                )
            }
        for rel in self._indexed:
            self.annotations.setdefault(canonical(rel), {})

    def raw_info(self, rel):
        row = self._indexed.get(rel) or _row(self.raw, self.project, rel)
        if not row:
            return None
        target = self.s.path(self.kb, rel)
        check(normalize_nfc(str(target.resolve())) == normalize_nfc(row["source_path"]), CHANGED)
        check(row["source_stamp"] == _stamp(target), CHANGED)
        return row

    def inspect(self, rel, edition="auto"):
        check(edition in ("auto", "original", "confirmed"), CHANGED)
        check(edition != "confirmed" or self.project, "理论文献没有校对稿。")
        rel = relative(rel)
        key = rel, edition
        if key in self.records:
            return self.records[key]
        ann = self.ann(rel)
        review = self.turns.get(rel)
        if ann.get("material_kind") not in (None, "", "interview") or is_policy_path(rel):
            review = None
        pub = review and review["published_id"]
        path = self.s.path(self.kb, rel)
        state = "draft" if review else "original"
        if pub:
            state = "stale"
            try:
                published = self.s.core.published(self.project, rel)
            except (InputProblem, OSError):
                published = None
            if published and published["version"] == pub:
                state = "ready" if self.s.index.ready(self.project, rel, path, pub) else "pending_index"
        if edition == "confirmed":
            check(state == "ready", PENDING if state == "pending_index" else CHANGED)
        if state == "pending_index" and edition == "auto":
            raise InputProblem(PENDING)
        confirmed = state == "ready" and edition != "original"
        row = _row(self.s.index.store, self.project, rel) if confirmed else self.raw_info(rel)
        check(row is not None, MISSING)
        if confirmed:
            check(
                row["file_hash"] == pub
                and row["project"] == self.project
                and normalize_nfc(str(path.resolve())) == normalize_nfc(row["source_path"]),
                CHANGED,
            )
        actual = "confirmed" if confirmed else "original"
        version = row["file_hash"]
        rev = fingerprint(
            [
                self.s.binding,
                self.project,
                self.kb,
                rel,
                actual,
                version,
                row["chunk_count"],
                row["doc_id"],
                row["source_stamp"],
                row["indexed_at"],
            ]
        )
        tier = material(self.kb, rel, ann, actual)
        if review and tier == "unclassified":
            tier = "raw_transcript"
        data = dict(
            kb=self.kb,
            relative_path=rel,
            edition=actual,
            revision=rev,
            review_version=pub if confirmed else "",
            state=state,
            title=ann.get("title") or row["title"],
            author_or_role=ann.get("author_or_role") or row["author"],
            year_or_date=ann.get("year_or_date", ""),
            source_tier=tier,
            chunk_count=row["chunk_count"],
            page_count=row["page_count"],
            doc_id=row["doc_id"],
            source_version=version,
        )
        self.records[key] = data
        return data

    def resolve(self, relative_path=None, *, edition="auto", revision=None, doc_id=None):
        if doc_id is not None:
            check(type(doc_id) is int and doc_id > 0 and not relative_path, MISSING)
            check(
                not (self.project and edition == "auto"),
                "原稿与确认稿可能同号。请使用文件相对位置及版本，或明确指定稿本。",
            )
            store = self.s.index.store if edition == "confirmed" else self.raw
            with store._lock:
                rec = store._conn.execute(
                    "SELECT relative_path FROM documents WHERE project=? AND doc_id=?",
                    (self.project, doc_id),
                ).fetchone()
            check(rec, MISSING)
            relative_path = rec[0]
        check(relative_path, MISSING)
        info = self.inspect(relative_path, edition)
        check(doc_id is None or doc_id == info["doc_id"], CHANGED)
        if revision is not None:
            check(info["revision"] == revision, CHANGED)
        return info

    def status(self, rel):
        ann = self.ann(rel)
        review = self.turns.get(rel)
        row = dict(
            kb=self.kb,
            relative_path=rel,
            title=ann.get("title") or Path(rel).stem,
            has_ai_summary=bool(ann.get("ai_summary")),
            has_note=bool(ann.get("note")),
            tags=ann.get("tags", []),
            published=bool(review and review["published_id"]),
        )
        try:
            row.update(self.inspect(rel))
            row["searchable"] = bool(row["chunk_count"])
            if not row["searchable"]:
                row["state"] = "no_text"
        except (InputProblem, OSError) as exc:
            row.update(
                searchable=False,
                state="pending_index"
                if str(exc) == PENDING
                else "stale"
                if str(exc) == CHANGED
                else "not_indexed",
            )
        if review:
            row["published_version"] = review["published_id"] or None
            with self.s.db._lock:
                row["pending_proposals"] = self.s.db._conn.execute(
                    "SELECT count(*) FROM cleaning_proposals WHERE version=? AND project=? AND status='pending'",
                    (review["version"], self.project),
                ).fetchone()[0]
                if row["published"]:
                    from paper_rag.review_core import _changed, _render

                    record = self.s.core._record(self.project, rel)
                    if record and record["published_id"] == review["published_id"]:
                        segments = _render(record, self.s.core._proposals(record["version"]))
                        row["newer_draft"] = _changed(segments, json.loads(record["published_json"]))
        return row

    def validate(self, only=None):
        self._indexed.clear()
        for (rel, requested), info in self.records.items():
            if only is not None and rel not in only:
                continue
            if requested == "auto" and self.project:
                with self.s.db._lock:
                    current = self.s.core._record(self.project, rel)
                    check(
                        (current and current["published_id"] or "")
                        == (self.turns.get(rel) or {}).get("published_id", ""),
                        CHANGED,
                    )
            if info["edition"] == "confirmed":
                pub = self.s.core.published(self.project, rel)
                check(
                    pub
                    and pub["version"] == info["review_version"]
                    and self.s.index.ready(
                        self.project, rel, self.s.path(self.kb, rel), pub["version"]
                    ),
                    CHANGED,
                )
            else:
                rec = self.raw_info(rel)
                check(
                    rec
                    and rec["file_hash"] == info["source_version"]
                    and rec["chunk_count"] == info["chunk_count"]
                    and rec["doc_id"] == info["doc_id"],
                    CHANGED,
                )
