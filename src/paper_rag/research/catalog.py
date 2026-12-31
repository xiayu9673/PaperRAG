"""Read-only project binding and edition resolution shared by all research tools."""

from __future__ import annotations

import json
import os
import re
import stat
import time
from pathlib import Path

from paper_rag.config import load_config
from paper_rag.evidence_resolver import canonical, relative
from paper_rag.evidence_store import binding, check, fingerprint, historical_device, matches_space
from paper_rag.feedback import InputProblem
from paper_rag.indexer import source_stamp
from paper_rag.materials import KINDS, supported as supports_transcript
from paper_rag.platform_utils import check_unlinked
from paper_rag import recognition_guard, source_roles
from paper_rag.review_text import STRUCTURED_TRANSCRIPT_FORMATS
from paper_rag.store import normalize_nfc
from paper_rag.studio_db import is_fieldnotes_path, is_policy_path

DENIED = "当前研究范围不可用或授权已结束。请在工作台重新核对项目。"
MISSING = "没有找到这份资料。请在本次研究范围内重新选择。"
CHANGED = "资料或版本已变，原引用仍保留。请重新检索并核对出处。"
PENDING = "确认稿已保存，检索更新尚未完成。请在批量发布中重试检索更新。"
UNINDEXED = "资料尚未建立检索索引。请先同步知识库，再核对原文。"


LEGACY = "旧校验记录不足以认定原文变化。请重新核对来源、稿本和原句位置。"


def legacy_hint(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{8,64}", value))


def material(kb, rel, ann, edition, *, has_review=False):
    if kb == "theory":
        return "theory"
    if is_policy_path(rel) or ann.get("material_kind") == "policy":
        return "policy"
    if is_fieldnotes_path(rel) or ann.get("material_kind") in ("fieldnote", "fieldnotes"):
        return "fieldnotes"
    if edition == "confirmed":
        return "cleaned_transcript"
    if ann.get("material_kind") == "interview" or (
        not ann.get("material_kind") and (has_review or Path(rel).suffix.lower() in STRUCTURED_TRANSCRIPT_FORMATS)
    ):
        return "raw_transcript"
    return "unclassified"


def primary_material(studio, project, rel, edition):
    """Use the catalog's evidence types even when the search has no project catalog."""
    with studio._lock:
        kind = studio.material_kind(project, rel)
        # An active, still untyped interview can predate explicit material
        # choices. Only check for its existence, never load unpublished turns.
        reviewed = not kind and edition == "original" and supports_transcript(rel) and studio._conn.execute(
            "SELECT 1 FROM review_documents WHERE project=? AND relative_path=? AND active=1",
            (project, rel),
        ).fetchone() is not None
    return kind, material("primary", rel, {"material_kind": kind}, edition, has_review=reviewed)


def primary_tier_keys(engine, project, tier, edition, index):
    """Narrow an explicit non-draft evidence filter before top-k and reranking."""
    from paper_rag.store import RequestKeys

    project = normalize_nfc(project) if project else None
    # Use the same live publication check as the general mixed-edition search.
    # Keep the normal review index and its withdrawal checks on every query.
    confirmed = index.refresh(project) if index is not None and index.core.published_keys() else {}
    names = set(confirmed)
    if edition != "confirmed":
        raw = engine.primary_store
        with raw._lock:
            names.update(map(tuple, raw._conn.execute(
                "SELECT project,relative_path FROM documents WHERE (? IS NULL OR project=?)",
                (project, project),
            )))
    studio = engine.studio_store
    with studio._lock:
        reviews = set(map(tuple, studio._conn.execute(
            "SELECT project,relative_path FROM review_documents WHERE active=1 AND (? IS NULL OR project=?)",
            (project, project),
        )))
        annotations = {
            (p, rel): dict(material_kind=kind, tags=json.loads(tags))
            for p, rel, kind, tags in studio._conn.execute(
                """SELECT project,relative_path,material_kind,tags_json FROM doc_annotations
                   WHERE kb='primary' AND (material_kind<>'' OR tags_json<>'[]') AND (? IS NULL OR project=?)""",
                (project, project),
            )
        }
    selected = set()
    for key in names:
        p, rel = key
        base = canonical(rel)
        ann = annotations.get((p, base))
        if ann is None and base != rel:
            ann = annotations.get((p, base[:-4] + ".PDF"))
        if source_roles.basis(base, ann or {}):
            continue
        actual = "confirmed" if key in confirmed else "original"
        if material("primary", base, ann or {}, actual, has_review=key in reviews) == tier:
            selected.add(key)
    return RequestKeys(selected)


def allows_speaker(rel, kind):
    """Keep legacy untyped speaker snippets (including PDFs), never infer a turn in marked prose."""
    return kind in (None, "", "interview") and not is_policy_path(rel)


def _identity(path):
    st = path.stat()
    return st.st_dev, st.st_ino, getattr(st, "st_birthtime_ns", 0)


def _stamp(path):
    return source_stamp(path.stat())


def _layout(rev, row):
    # Rebuilding an identical text can change the coordinates of every chunk.
    return fingerprint([
        rev, row["doc_id"], row["chunk_count"], row["source_stamp"], row["indexed_at"],
    ])


def _row(store, project, rel):
    with store._lock:
        row = store._conn.execute(
            "SELECT * FROM documents WHERE project=? AND relative_path=?", (project, rel)
        ).fetchone()
    return dict(row) if row else None


def numbered_source(raw, index, doc_id, edition, project=None):
    """Resolve the identity before choosing an edition. Index IDs are independent."""
    check(type(doc_id) is int and 0 < doc_id < 2**63, MISSING)
    check(edition in ("auto", "original", "confirmed"), CHANGED)
    check(index is not None or edition != "confirmed", "理论文献没有校对稿。")

    def lookup(store):
        # A project-scoped call only needs a collision signal for a foreign
        # row. Keep its project and relative path inside the database.
        with store._lock:
            row = store._conn.execute(
                """SELECT CASE WHEN :scope IS NULL OR project=:scope THEN project END,
                          CASE WHEN :scope IS NULL OR project=:scope THEN relative_path END
                     FROM documents WHERE doc_id=:id""",
                dict(scope=project, id=doc_id),
            ).fetchone()
        return tuple(row) if row else None

    original = lookup(raw) if edition != "confirmed" else None
    reviewed = lookup(index.store) if index is not None and edition != "original" else None
    keys = {key for key in (original, reviewed) if key}
    check(keys and (project is None or any(k[0] == project for k in keys)), MISSING)
    # A locked project must not reinterpret an ID from a different project, even
    # if the relative paths match. Never include the other row in the error.
    check(len(keys) == 1, "原稿与确认稿同号但来源不同。请指定稿本，或使用项目、相对路径和版本。")
    return keys.pop(), original is not None


class Scope:
    """The CLI chooses the project once. Tool inputs can only narrow it."""

    def __init__(self, engine, core, index, project, *, theory_only=False):
        self.engine, self.core, self.index = engine, core, index
        self.project = normalize_nfc(project.strip())
        check(bool(self.project) != theory_only, DENIED)
        self.db = engine.studio_store
        self.deadline = time.monotonic() + 7200
        self.idle = time.monotonic() + 1800
        self.closed = False
        cfg = engine.config
        self.configured = cfg.config_path.exists()
        self.roots = self._roots()
        self.binding = self._binding()
        self.library_id = self.db.research_library_id()
        self.epoch = self.db.research_epoch(self.project)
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
        if not self.project:
            return {"theory": cfg.theory_dir.resolve()}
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
                check(matches_space(self.engine.config, self.project, row["binding"], self.db._conn),
                      "无法确认项目目录身份。请接回原目录，或使用已有备份恢复后重新授权。")
                return row["id"], row["generation"]

    def ensure(self, project=None):
        check(project is None or normalize_nfc(project) == self.project, DENIED)
        try:
            check(not self.closed and time.monotonic() < min(self.idle, self.deadline), DENIED)
            check(self._roots() == self.roots and self._binding() == self.binding, DENIED)
            check(self.db.research_library_id() == self.library_id, DENIED)
            check(self.db.research_epoch(self.project) == self.epoch, DENIED)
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


def theory_catalog(engine):
    """Use a theory-only read scope even if there is no primary project."""
    return Scope(engine, None, None, "", theory_only=True).catalog("theory")


class Catalog:
    """A request-local view. A missing or stale index is never proof of publication."""

    def __init__(self, scope, kb):
        check(kb in scope.roots, MISSING)
        self.s, self.kb = scope, kb
        self.project = scope.project if kb == "primary" else ""
        self.raw = scope.engine.get_store(kb)
        self.records = {}
        self._auto_ids = {}
        self._layouts = {}
        self._legacy = {}
        self.annotations = {}
        self._indexed = {}
        self.turns = {}
        if self.project:
            with scope.db._lock:
                self.turns = {
                    r["relative_path"]: dict(r)
                    for r in scope.db._conn.execute(
                        """SELECT d.relative_path,d.version,d.published_id,d.digest FROM review_documents d
                           LEFT JOIN doc_annotations a ON a.kb='primary' AND a.project=d.project
                               AND a.relative_path=d.relative_path
                           WHERE d.project=? AND d.active=1 AND coalesce(a.material_kind,'') IN ('','interview')""",
                        (self.project,),
                    )
                    if not is_policy_path(r["relative_path"])
                }

    def ann(self, rel):
        base = canonical(rel)
        if base not in self.annotations:
            self.annotations[base] = self.s.db.get_annotation(self.kb, base, self.project)
        return self.annotations[base]

    def draft_basis(self, rel):
        if not self.project:
            return ""
        if canonical(rel) != rel:
            return source_roles.current(self.s.db, self.project, rel)
        return source_roles.basis(rel, self.ann(rel))

    def _review_allowed(self, rel):
        return allows_speaker(rel, self.ann(rel).get("material_kind"))

    def is_transcript(self, info, *, include_unclassified=False):
        """Folder priority is independent of the edition and the user's material choice."""
        rel = info["relative_path"]
        if not self.project or info["source_tier"] == "policy" or not supports_transcript(rel):
            return False
        kind = self.ann(rel).get("material_kind")
        if kind:
            check(kind in KINDS or kind == "fieldnotes", CHANGED)
            return kind == "interview"
        # Untyped text historically allowed speaker/time checks. Only explicit
        # interviews, actual review records and structured formats establish the type.
        return (
            rel in self.turns
            or Path(rel).suffix.lower() in STRUCTURED_TRANSCRIPT_FORMATS
            or (include_unclassified and info["source_tier"] == "unclassified")
        )

    def names(self, topic=None, sub_kb=None, keyword=None):
        rows = self.raw.list_documents(
            project=self.project, topic=topic, sub_kb=sub_kb, keyword=keyword
        )
        return [r["relative_path"] for r in rows]

    def search_names(self, topic, sub_kb, edition, exact_phrase, doc_filter=None):
        scope = dict(project=self.project, topic=topic, sub_kb=sub_kb)
        published = (
            {rel for rel, row in self.turns.items() if row["published_id"]}
            if self.project and edition != "original" else set()
        )

        def matching(store):
            where, args = store._build_doc_filter_sql(**scope, doc_filter=doc_filter)
            with store._lock:
                return {row[0] for row in store._conn.execute(
                    f"SELECT d.relative_path FROM documents d WHERE {where}", args
                )}

        # Publication can precede the first raw sync. Apply the same project
        # and folder filters to both indexes, then let inspect() verify each
        # publication, original file and index before it can enter retrieval.
        if doc_filter:
            names = matching(self.raw)
            if published:
                names.update(matching(self.s.index.store) & published)
            if exact_phrase:
                names.intersection_update(self.search_names(topic, sub_kb, edition, exact_phrase))
            if len(names) >= 64 and not self._indexed:
                self.prefetch()
            return sorted(names)
        if not exact_phrase:
            self.prefetch()
            originals = self.names(topic, sub_kb) if topic or sub_kb else self._indexed.keys()
            if not published:
                return originals
            return sorted(set(originals) | (matching(self.s.index.store) & published))
        check(isinstance(exact_phrase, str) and len(exact_phrase) <= 4096, "请核对精确短语。")
        names = set()
        if edition != "confirmed":
            names.update(self.raw.literal_sources(exact_phrase, **scope))
        if published:
            # A correction may introduce the only match, or remove the phrase from
            # a raw transcript. inspect() still chooses the active edition below.
            reviewed = self.s.index.store.literal_sources(exact_phrase, **scope)
            names.update(reviewed & published)
        if len(names) > 64 and not self._indexed:
            self.prefetch()
        return sorted(names)

    def prepare_original(self, rel, parents):
        """Cheap preflight for large searches, only for ordinary indexed originals.

        Share directory resolution within this call. Check each file without
        following links. Every actual hit must still pass inspect() and validate().
        """
        if (len(self._indexed) < 64 or rel in self.turns or os.name == "nt"
                or rel.lower().endswith((".ocr.md", ".oxr.md"))):
            return False
        row = self._indexed.get(rel)
        if not row or not row.get("native_layout", 1):
            return False
        root = self.s.roots[self.kb]
        # Verify the shared directory once per request. Validate each leaf,
        # including hidden names and symlinks, before it can enter recall.
        folder, _, leaf = rel.rpartition("/")
        if folder not in parents:
            target = root / relative(rel)
            parent = target.parent
            resolved = check_unlinked(parent, root).resolve(strict=True)
            parents[folder] = (str(parent) + os.sep, normalize_nfc(str(resolved)) + os.sep)
        else:
            check(leaf and not rel.startswith("/") and not leaf.startswith(".") and ":" not in leaf and "\\" not in leaf
                  and normalize_nfc(rel.strip()) == rel, CHANGED)
        parent, resolved = parents[folder]
        check(resolved + leaf == normalize_nfc(row["source_path"]), CHANGED)
        s = os.lstat(parent + leaf)
        check(stat.S_ISREG(s.st_mode) and source_stamp(s) == row["source_stamp"], CHANGED)
        return True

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
                    """SELECT relative_path, title, author_or_role, year_or_date, material_kind, tags_json,
                              bibliography_json<>'' AS has_bibliography
                  FROM doc_annotations WHERE kb=? AND project=?""",
                    (self.kb, self.project),
                )
            }
        for item in self.annotations.values():
            item["tags"] = json.loads(item.pop("tags_json"))
        if self.kb == "theory":
            for rel, item in self.annotations.items():
                if item.get("has_bibliography"):
                    self.annotations[rel] = self.s.db.get_annotation("theory", rel)
        for rel in self._indexed:
            self.annotations.setdefault(canonical(rel), {})

    def raw_info(self, rel):
        row = self._indexed.get(rel) or _row(self.raw, self.project, rel)
        if not row:
            return None
        check(row.get("native_layout", 1), "这份 PDF 的版面索引待更新，请同步资料后重新打开。")
        check(recognition_guard.valid_record(self.raw, row), CHANGED)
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
        review = self.turns.get(rel) if self._review_allowed(rel) else None
        pub = review and review["published_id"]
        state = "draft" if review else "original"
        if pub:
            path = self.s.path(self.kb, rel)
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
        if row is None:
            if not confirmed:
                self.s.path(self.kb, rel)
            raise InputProblem(PENDING if confirmed else UNINDEXED)
        if confirmed:
            check(
                row["file_hash"] == pub
                and row["project"] == self.project
                and normalize_nfc(str(path.resolve())) == normalize_nfc(row["source_path"]),
                CHANGED,
            )
        actual = "confirmed" if confirmed else "original"
        version = row["file_hash"]
        # A revision identifies research material, not a login, a machine or a
        # position within a disposable search index. Keep the v1 recipe for
        # readers that still present a *complete* pre-upgrade version.
        rev = "r2-" + fingerprint([
            self.s.library_id, self.project, self.kb, rel, actual, version,
            review["digest"] if confirmed else None,
        ])
        layout = _layout(rev, row)
        check(self._layouts.setdefault((rel, actual), layout) == layout, CHANGED)
        self._legacy[rel, actual] = fingerprint(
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
        tier = material(self.kb, rel, ann, actual, has_review=bool(review))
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
        # A research role can affect retrieval but never the transcript
        # verification contract (including legacy untyped interviews).
        if self.project and (why := self.draft_basis(rel)):
            data.update(draft_basis=why, source_notice=source_roles.LABELS[why] + "，请另核原始证据")
        self.records[key] = data
        return data

    def layout(self, info):
        """Short-lived index coordinates, checked independently of the citation."""
        return self._layouts[info["relative_path"], info["edition"]]

    def matches_revision(self, info, revision):
        rel, edition = info["relative_path"], info["edition"]
        if revision in (info["revision"], self._legacy[rel, edition]):
            return True
        if not legacy_hint(revision) or len(revision) != 64:
            return False
        # A full v1 revision may be replayed only with locally recorded metadata.
        # Do not treat the old device number as an access grant.
        cfg = self.s.engine.config
        if "primary" not in self.s.roots or self.s.project in cfg.mounted_primary_projects:
            return False
        identities = [_identity(p) for p in (self.s.roots["primary"], cfg.theory_dir,
                                            cfg.index_dir, cfg.studio_db_path)]
        if len({x[0] for x in identities}) != 1:
            return False
        store = self.s.index.store if edition == "confirmed" else self.raw
        row = _row(store, self.project, rel)
        if not row or _layout(info["revision"], row) != self.layout(info):
            return False

        def matches(old):
            a, b, c, d = [(old, ino, born) for _, ino, born in identities]
            prior = fingerprint([fingerprint([False, *a]), fingerprint([False, *b]), c, d])
            return revision == fingerprint([
                prior, self.project, self.kb, rel, edition, row["file_hash"],
                row["chunk_count"], row["doc_id"], row["source_stamp"], row["indexed_at"],
            ])

        with self.s.db._lock:
            return historical_device(cfg, self.project, self.s.db._conn, rel=rel, matches=matches) is not None

    def _check_auto_id(self, doc_id, info, original):
        if info["state"] == "stale":
            raise InputProblem("原件或校对稿已变化，请重新检索并核对稿本。")
        if original and info["edition"] == "confirmed":
            # A raw ID can lead to a different ID in the confirmed index. Check
            # that both still describe the very same bytes at this location.
            rel = info["relative_path"]
            row = self.raw_info(rel)
            check(row and row["doc_id"] == doc_id
                  and row["file_hash"] == self.turns[rel]["digest"], CHANGED)
        else:
            check(info["doc_id"] == doc_id, CHANGED)

    def resolve(self, relative_path=None, *, edition="auto", revision=None, doc_id=None):
        if doc_id is not None:
            check(not relative_path, MISSING)
            (_, relative_path), original = numbered_source(
                self.raw, self.s.index if self.project else None, doc_id, edition, self.project
            )
        check(relative_path, MISSING)
        info = self.inspect(relative_path, edition)
        if doc_id is not None and self.project and edition == "auto":
            self._check_auto_id(doc_id, info, original)
            self._auto_ids[doc_id] = info
        else:
            check(doc_id is None or doc_id == info["doc_id"], CHANGED)
        if revision is not None:
            if not self.matches_revision(info, revision):
                if legacy_hint(revision):
                    raise InputProblem(LEGACY)
                raise InputProblem(CHANGED)
        return info

    def status(self, rel):
        ann = self.ann(rel)
        review = self.turns.get(rel) if self._review_allowed(rel) else None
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
            if row.get("draft_basis"):
                row["source_tier"] = "working_draft"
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
        for doc_id, info in self._auto_ids.items():
            if only is not None and info["relative_path"] not in only:
                continue
            key, original = numbered_source(self.raw, self.s.index, doc_id, "auto", self.project)
            check(key == (self.project, info["relative_path"]), CHANGED)
            self._check_auto_id(doc_id, info, original)
        for (rel, requested), info in self.records.items():
            if only is not None and rel not in only:
                continue
            if self.project:
                current_role = source_roles.current(self.s.db, self.project, rel)
                check(current_role == info.get("draft_basis", ""), CHANGED)
            if self.project and supports_transcript(rel):
                # A type-only change can switch readers without changing the file or revision.
                kind = self.s.db.material_kind(self.project, rel)
                check(kind == (self.ann(rel).get("material_kind") or ""), CHANGED)
            if requested == "auto" and self.project and self._review_allowed(rel):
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
                rec = _row(self.s.index.store, self.project, rel)
                check(rec and rec["file_hash"] == pub["version"], CHANGED)
            else:
                rec = self.raw_info(rel)
                check(
                    rec
                    and rec["file_hash"] == info["source_version"]
                    and rec["chunk_count"] == info["chunk_count"]
                    and rec["doc_id"] == info["doc_id"],
                    CHANGED,
                )
            check(self.layout(info) == _layout(info["revision"], rec), CHANGED)
