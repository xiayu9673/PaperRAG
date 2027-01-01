"""Permanent curation, gap-tracking, annotation, and cleaning-hook store (`studio.db`).

Kept physically separate from `theory.db` and `primary.db` so that rebuilding
vector indexes (`sync --force`) NEVER erases user gap checklists, sub-KB targets,
document annotations, or future primary-source cleaning audit records.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from paper_rag import evidence_store, qualitative
from paper_rag.feedback import InputProblem
from paper_rag.platform_utils import check_unlinked, open_wal_database

VALID_READ_STATUSES = ("unread", "reading", "read", "core", "counterexample")
VALID_CLEAN_STATUSES = ("raw", "needs_review", "cleaned", "verified")
VALID_GAP_STATUSES = ("open", "done")
VALID_GAP_SOURCES = ("human", "ai")
VALID_READER_TABS = ("preview", "ocr", "chunks")


def _normalize_reading_position(raw: Any) -> dict[str, Any] | None:
    """Validate and normalize a persisted reader position payload."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("reading_position must be a JSON object")
    if not raw:
        return None
    page_raw = raw.get("page", 0)
    if isinstance(page_raw, bool) or not isinstance(page_raw, (int, float)):
        raise ValueError("reading_position.page must be an integer")
    page = max(0, min(100000, int(page_raw)))
    scroll_raw = raw.get("scroll", 0.0)
    if isinstance(scroll_raw, bool) or not isinstance(scroll_raw, (int, float)):
        raise ValueError("reading_position.scroll must be a number")
    scroll_f = float(scroll_raw)
    if scroll_f != scroll_f or scroll_f < 0.0 or scroll_f > 1.0:
        scroll_f = max(0.0, min(1.0, 0.0 if scroll_f != scroll_f else scroll_f))
    scroll = round(scroll_f, 4)
    tab_raw = str(raw.get("tab") or "preview").strip()
    tab = tab_raw if tab_raw in VALID_READER_TABS else "preview"
    full = bool(raw.get("full", False))
    updated_raw = raw.get("updated_at", 0)
    if isinstance(updated_raw, bool) or not isinstance(updated_raw, (int, float)):
        updated_at = 0
    else:
        updated_at = max(0, int(updated_raw))
    # Browser text offsets use UTF-16 units. Store numbers only, never words from the page.
    offset, inset = raw.get("offset"), raw.get("inset", 0)
    anchor = {}
    if offset is not None:
        if (type(offset) is not int or not 0 <= offset <= 4_000_000
                or type(inset) is not int or not -256 <= inset <= 512):
            raise ValueError("invalid reading anchor")
        anchor = {"offset": offset, "inset": inset}
    if page <= 0 and scroll <= 0.0 and not anchor:
        return None
    return {
        "page": page,
        "scroll": scroll,
        "tab": tab,
        "full": full,
        "updated_at": updated_at,
        **anchor,
    }


def _decode_reading_position(raw: str) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return _normalize_reading_position(parsed)
    except Exception:
        return None

THEORY_STARTER_SUBKBS = [
    ("01_核心理论", "核心理论框架、经典原著与奠基性文献", 0),
    ("02_议题综述", "近五年国内外直接相关研究综述与对话文献", 0),
    ("03_研究方法", "质性研究方法、案例研究与编码分析文献", 0),
    ("04_目标期刊范文", "目标 C 刊/核心期刊近两年高相关范文与文风锚点", 0),
]

PRIMARY_OUTPUT_SUBKB = "05_阶段学术成果"
PRIMARY_OUTPUT_DESCRIPTION = "本项目的论文、案例分析和研究报告。核对引语请回到原始出处。"

PRIMARY_STARTER_SUBKBS = [
    ("01_访谈转录", "深度访谈逐字录音转录稿（原件只读保护）", 0),
    ("02_田野笔记", "参与式观察记录、田野日志与现场备忘", 0),
    ("03_政策与档案", "红头文件、会议纪要、统计台账与公开档案", 0),
    ("04_反例与冲突材料", "异质性个案、多方叙事分歧与竞争性解释材料", 0),
    (PRIMARY_OUTPUT_SUBKB, PRIMARY_OUTPUT_DESCRIPTION, 0),
]


def is_policy_path(relative_path: str) -> bool:
    """A policy folder (including its descendants) is curated evidence in this project."""
    parts = normalize_relative_path(relative_path).split("/")[:-1]
    return any(re.sub(r"^\d+_", "", part).strip() == "政策与档案" for part in parts)


def is_fieldnotes_path(relative_path: str) -> bool:
    """A fieldwork-notes folder (including its descendants) sits directly below policy archives."""
    parts = normalize_relative_path(relative_path).split("/")[:-1]
    return any(re.sub(r"^\d+_", "", part).strip() == "田野笔记" for part in parts)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _automatic_stamp(year: str, author: str, updated: str) -> str:
    """Recognize unchanged automatic metadata even when an older client edits this library."""
    payload = json.dumps([year, author, updated], ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def _definitely_absent(root: Path, rel: str) -> bool:
    """An unavailable directory, link, or permission error does not establish deletion."""
    if not rel or Path(rel).is_absolute() or ".." in Path(rel).parts:
        return False
    try:
        target = check_unlinked(root / rel, root)
        target.lstat()
    except FileNotFoundError:
        return root.is_dir()
    except (OSError, RuntimeError, ValueError):
        pass
    return False


def normalize_relative_path(raw: str) -> str:
    """Normalize a relative path: unify separators to '/', drop leading/redundant '.', apply NFC."""
    s = unicodedata.normalize("NFC", str(raw or "").strip().replace("\\", "/"))
    while s.startswith("./"):
        s = s[2:]
    s = s.lstrip("/")
    parts = [p for p in s.split("/") if p and p != "."]
    return "/".join(parts)


# Older workspaces stored undo of a new manual edit as "pending". Recognize
# only this exact history pattern, without rewriting decisions or old databases.
WITHDRAWN_EDIT = """CASE WHEN p.created_by='manual' AND p.status IN ('pending','rejected')
    AND json_valid(p.metadata_json) THEN coalesce(
        json_extract(p.metadata_json,'$.history[#-1].action')='undo_edit'
        AND json_extract(p.metadata_json,'$.history[#-2].action')='edit'
        AND json_type(p.metadata_json,'$.history[#-2].prior')='null', 0)
    ELSE 0 END"""


class StudioStore:
    """SQLite WAL store for visual workbench state and v2 cleaning extension hooks."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        self.scan_epoch = 0
        self._project_epochs: dict[str, int] = {}
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = open_wal_database(self.db_path)
        self._conn.create_function("policy_path", 1, is_policy_path, deterministic=True)
        if not self._conn.execute("PRAGMA foreign_keys").fetchone()[0]:
            raise RuntimeError("无法启用研究记录的关联检查。")
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def research_library_id(self) -> str:
        """Portable namespace for citations. Never use this as a session grant."""
        with self._lock:
            return self._conn.execute(
                "SELECT library_id FROM research_identity WHERE singleton=1"
            ).fetchone()[0]

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS research_identity (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), library_id TEXT NOT NULL
                );
                INSERT OR IGNORE INTO research_identity VALUES(1,lower(hex(randomblob(16))));
                CREATE TABLE IF NOT EXISTS research_revocations (
                    project_key TEXT PRIMARY KEY, epoch INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS scan_page_cache (
                    kb TEXT NOT NULL, project TEXT NOT NULL, relative_path TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, page INTEGER NOT NULL, body TEXT NOT NULL,
                    touched INTEGER NOT NULL, PRIMARY KEY(kb,project,relative_path,page)
                );
                CREATE INDEX IF NOT EXISTS scan_lru ON scan_page_cache(touched);
                CREATE TABLE IF NOT EXISTS scan_evidence (
                    kb TEXT NOT NULL, project TEXT NOT NULL, relative_path TEXT NOT NULL,
                    kind TEXT NOT NULL CHECK(kind IN ('geometry','quotation')),
                    item TEXT NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY(kb,project,relative_path,kind,item)
                );
                CREATE TABLE IF NOT EXISTS scan_citations (
                    kb TEXT NOT NULL, project TEXT NOT NULL, relative_path TEXT NOT NULL,
                    chunk_index INTEGER NOT NULL, revision TEXT NOT NULL,
                    start INTEGER NOT NULL, stop INTEGER NOT NULL, page INTEGER NOT NULL,
                    printed TEXT NOT NULL, token TEXT NOT NULL,
                    PRIMARY KEY(kb,project,relative_path,chunk_index,revision,start,stop)
                );

                CREATE TABLE IF NOT EXISTS sub_kb_settings (
                    kb TEXT NOT NULL,
                    project TEXT NOT NULL DEFAULT '',
                    sub_kb TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    target_count INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (kb, project, sub_kb)
                );

                CREATE TABLE IF NOT EXISTS gap_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kb TEXT NOT NULL,
                    project TEXT NOT NULL DEFAULT '',
                    sub_kb TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    priority TEXT NOT NULL DEFAULT 'medium',  -- retained for older Studio versions
                    status TEXT NOT NULL DEFAULT 'open',
                    source TEXT NOT NULL DEFAULT 'human',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_gap_scope ON gap_items(kb, project, sub_kb, status);

                CREATE TABLE IF NOT EXISTS doc_annotations (
                    kb TEXT NOT NULL,
                    project TEXT NOT NULL DEFAULT '',
                    relative_path TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    year_or_date TEXT NOT NULL DEFAULT '',
                    author_or_role TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    read_status TEXT NOT NULL DEFAULT 'unread',
                    clean_status TEXT NOT NULL DEFAULT 'raw',
                    note TEXT NOT NULL DEFAULT '',
                    reading_note TEXT NOT NULL DEFAULT '',
                    reading_position_json TEXT NOT NULL DEFAULT '',
                    page_ocr_json TEXT NOT NULL DEFAULT '',
                    ai_summary TEXT NOT NULL DEFAULT '',
                    ai_summary_model TEXT NOT NULL DEFAULT '',
                    ai_summary_updated_at TEXT NOT NULL DEFAULT '',
                    metadata_probed INTEGER NOT NULL DEFAULT 0,
                    metadata_auto TEXT NOT NULL DEFAULT '',
                    bibliography_json TEXT NOT NULL DEFAULT '',
                    material_kind TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (kb, project, relative_path)
                );

                CREATE TABLE IF NOT EXISTS material_origins (
                    kb TEXT NOT NULL, project TEXT NOT NULL, relative_path TEXT NOT NULL,
                    digest TEXT NOT NULL, identity TEXT NOT NULL,
                    PRIMARY KEY(kb, project, relative_path)
                );

                CREATE TABLE IF NOT EXISTS research_v1_origins (
                    kb TEXT NOT NULL, project TEXT NOT NULL, relative_path TEXT NOT NULL,
                    digest TEXT NOT NULL, identity TEXT NOT NULL,
                    PRIMARY KEY(kb, project, relative_path, identity),
                    FOREIGN KEY(kb, project, relative_path) REFERENCES material_origins
                        (kb, project, relative_path) ON UPDATE CASCADE ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS ai_reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    report_type TEXT NOT NULL DEFAULT 'gap_and_advice',
                    kb TEXT NOT NULL DEFAULT 'all',
                    project TEXT NOT NULL DEFAULT '',
                    sub_kb TEXT NOT NULL DEFAULT '',
                    research_topic TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '',
                    writing_advice TEXT NOT NULL DEFAULT '',
                    gaps_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ai_reports_scope
                    ON ai_reports(kb, project, sub_kb, id DESC);

                -- ============================================================
                -- Primary Source Cleaning Workbench
                -- Non-destructive architecture: raw files remain permanently read-only;
                -- AI/human proposals and entity glossaries live cleanly here.
                -- ============================================================
                CREATE TABLE IF NOT EXISTS review_trash (
                    project TEXT NOT NULL, relative_path TEXT NOT NULL, digest TEXT NOT NULL,
                    payload TEXT NOT NULL, trashed_at TEXT NOT NULL,
                    PRIMARY KEY(project,relative_path,digest)
                );
                CREATE TABLE IF NOT EXISTS review_documents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project TEXT NOT NULL,
                    relative_path TEXT NOT NULL,
                    version TEXT NOT NULL UNIQUE,
                    digest TEXT NOT NULL,
                    segments_json TEXT NOT NULL,
                    progress_json TEXT NOT NULL DEFAULT '{}',
                    published_id TEXT NOT NULL DEFAULT '',
                    published_json TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_review_active
                    ON review_documents(project,relative_path) WHERE active=1;
                CREATE TABLE IF NOT EXISTS cleaning_rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project TEXT NOT NULL,
                    rule_type TEXT NOT NULL,  -- 'entity_glossary' | 'public_fact_boundary' | 'noise_filter'
                    source_pattern TEXT NOT NULL,
                    canonical_value TEXT NOT NULL DEFAULT '',
                    rationale TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    confirmed_by_human INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_cleaning_rules_proj ON cleaning_rules(project, rule_type);

                CREATE TABLE IF NOT EXISTS cleaning_proposals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project TEXT NOT NULL,
                    relative_path TEXT NOT NULL,
                    proposal_type TEXT NOT NULL,  -- 'asr_entity' | 'public_fact' | 'irrelevant_segment'
                    line_start INTEGER,
                    line_end INTEGER,
                    original_text TEXT NOT NULL,
                    proposed_text TEXT NOT NULL DEFAULT '',
                    rationale TEXT NOT NULL DEFAULT '',
                    confidence REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'pending',  -- 'pending' | 'approved' | 'rejected'
                    created_by TEXT NOT NULL DEFAULT 'ai',
                    created_at TEXT NOT NULL,
                    reviewed_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_cleaning_props_doc
                    ON cleaning_proposals(project, relative_path, status);
                """
            )
            self._conn.executescript(evidence_store.SCHEMA)
            self._conn.executescript(qualitative.SCHEMA)
            from paper_rag.research.ledger import SCHEMA as research_schema
            self._conn.executescript(research_schema)
            from paper_rag.research.paper_links import SCHEMA as paper_link_schema
            self._conn.executescript(paper_link_schema)
            # Studio and MCP can open the same legacy database at the same time.
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                cols = {
                    str(r["name"])
                    for r in self._conn.execute("PRAGMA table_info(doc_annotations)").fetchall()
                }
                for col_name in ("title", "reading_note", "reading_position_json", "page_ocr_json", "ai_summary", "ai_summary_model", "ai_summary_updated_at", "metadata_auto", "bibliography_json"):
                    if col_name not in cols:
                        self._conn.execute(
                            f"ALTER TABLE doc_annotations ADD COLUMN {col_name} TEXT NOT NULL DEFAULT ''"
                        )
                if "material_kind" not in cols:
                    self._conn.execute("ALTER TABLE doc_annotations ADD COLUMN material_kind TEXT NOT NULL DEFAULT ''")
                if "metadata_probed" not in cols:
                    self._conn.execute(
                        "ALTER TABLE doc_annotations ADD COLUMN metadata_probed INTEGER NOT NULL DEFAULT 0"
                    )
                if "coverage_json" not in {r["name"] for r in self._conn.execute("PRAGMA table_info(ai_reports)")}:
                    self._conn.execute("ALTER TABLE ai_reports ADD COLUMN coverage_json TEXT NOT NULL DEFAULT '{}'")
                for table, fields in (
                    ("cleaning_rules", ("kind", "relative_path")),
                    ("cleaning_proposals", ("version", "metadata_json")),
                ):
                    existing = {r["name"] for r in self._conn.execute(f"PRAGMA table_info({table})")}
                    for field in fields:
                        if field not in existing:
                            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {field} TEXT NOT NULL DEFAULT ''")
                self._conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_review_refs ON cleaning_proposals(project,relative_path,version)"
                )
                gap_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(gap_items)")}
                if "import_key" not in gap_cols:
                    self._conn.execute("ALTER TABLE gap_items ADD COLUMN import_key TEXT")
                self._conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_gap_import ON gap_items(import_key)")
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    # ------------------------------------------------------------------
    # Sub-KB Settings (Targets & Descriptions)
    # ------------------------------------------------------------------
    def get_sub_kb_setting(
        self, kb: str, sub_kb: str, project: str = ""
    ) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT kb, project, sub_kb, description, target_count, updated_at
                FROM sub_kb_settings
                WHERE kb = ? AND project = ? AND sub_kb = ?
                """,
                (kb, project, sub_kb),
            ).fetchone()
            if not row:
                return {
                    "kb": kb,
                    "project": project,
                    "sub_kb": sub_kb,
                    "description": "",
                    "target_count": 0,
                    "updated_at": "",
                }
            return dict(row)

    def list_sub_kb_settings(
        self, kb: str | None = None, project: str | None = None
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if kb is not None:
            clauses.append("kb = ?")
            params.append(kb)
        if project is not None:
            clauses.append("project = ?")
            params.append(project)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM sub_kb_settings{where} ORDER BY kb, project, sub_kb",
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def upsert_sub_kb_setting(
        self,
        *,
        kb: str,
        sub_kb: str,
        project: str = "",
        description: str | None = None,
        target_count: int | None = None,
        only_if_absent: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM sub_kb_settings WHERE kb = ? AND project = ? AND sub_kb = ?",
                (kb, project, sub_kb),
            ).fetchone()
            if existing and only_if_absent:
                return dict(existing)

            desc_val = (
                description
                if description is not None
                else (str(existing["description"]) if existing else "")
            )
            tgt_val = (
                max(0, int(target_count))
                if target_count is not None
                else (int(existing["target_count"]) if existing else 0)
            )
            now = _utc_now()
            self._conn.execute(
                """
                INSERT INTO sub_kb_settings(kb, project, sub_kb, description, target_count, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(kb, project, sub_kb) DO UPDATE SET
                    description = excluded.description,
                    target_count = excluded.target_count,
                    updated_at = excluded.updated_at
                """,
                (kb, project, sub_kb, desc_val, tgt_val, now),
            )
            self._conn.commit()
            return self.get_sub_kb_setting(kb, sub_kb, project)

    def occupied_path(self, kb, project, rel, *, folder=False):
        """A missing file does not make its historic records disposable."""
        rel = normalize_relative_path(rel)
        clause = "substr(relative_path,1,length(?)+1)=?||'/'" if folder else "relative_path=?"
        args = (rel, rel) if folder else (rel,)
        with self._lock:
            for table in ("doc_annotations", "scan_citations", "scan_evidence"):
                if self._conn.execute(
                    f"SELECT 1 FROM {table} WHERE kb=? AND project=? AND {clause} LIMIT 1",
                    (kb, project, *args),
                ).fetchone():
                    return True
            if kb == "primary" and self._conn.execute(
                f"SELECT 1 FROM review_documents WHERE project=? AND active=1 AND {clause} LIMIT 1",
                (project, *args),
            ).fetchone():
                return True
        return False

    def same_material(self, kb, project, rel, digest):
        with self._lock:
            return bool(self._conn.execute(
                "SELECT 1 FROM material_origins WHERE kb=? AND project=? AND relative_path=? AND digest=?",
                (kb, project, normalize_relative_path(rel), digest),
            ).fetchone())

    def check_destination(self, kb, project, rel, *, folder=False):
        if self.occupied_path(kb, project, rel, folder=folder):
            raise InputProblem("目标位置仍有历史批注或核对记录。请换个名称，避免覆盖。")

    def material_origins(self, kb, project=None):
        with self._lock:
            rows = self._conn.execute(
                "SELECT project,relative_path,digest,identity FROM material_origins WHERE kb=?"
                + (" AND project=?" if project is not None else ""),
                (kb, project) if project is not None else (kb,),
            )
            return {(p, rel): (digest, identity) for p, rel, digest, identity in rows}

    def record_origins(self, kb, changes, cfg=None):
        if not changes:
            return
        rows = [(kb, *item) for item in changes]
        with self._lock, self._conn:
            db = self._conn
            if not db.in_transaction:
                db.execute("BEGIN IMMEDIATE")
            # Upgrade a proven v1 binding before replacing the only local
            # receipt. This also handles sync before the first Studio open.
            if cfg is not None:
                for project in {row[1] for row in rows}:
                    prior = db.execute(
                        "SELECT binding FROM evidence_spaces WHERE project=?", (project,)
                    ).fetchone()
                    if prior and not prior[0].startswith("v2-") and evidence_store.matches_space(
                        cfg, project, prior[0], db
                    ):
                        db.execute("UPDATE evidence_spaces SET binding=? WHERE project=? AND binding=?",
                                   (evidence_store.space_binding(cfg, project), project, prior[0]))
            db.executemany(
                """INSERT OR IGNORE INTO research_v1_origins
                   SELECT * FROM material_origins WHERE kb=? AND project=? AND relative_path=?
                   AND digest=? AND identity<>? AND identity<>''""", rows,
            )
            db.executemany(
                """INSERT INTO material_origins VALUES(?,?,?,?,?)
                   ON CONFLICT(kb,project,relative_path) DO UPDATE SET
                      digest=excluded.digest,identity=excluded.identity""", rows,
            )
            db.executemany(
                """DELETE FROM research_v1_origins WHERE kb=? AND project=? AND relative_path=?
                   AND digest<>?""", [row[:4] for row in rows],
            )

    def separate_reused_path(self, kb, project, rel, old_hash, new_hash):
        """Keep detached notes in the existing backup-compatible annotation table."""
        key = (kb, project)
        suffix = "/" + rel
        with self._lock, self._conn:
            if old_hash and old_hash != new_hash:
                archived = ".paper-rag-history/" + old_hash + suffix
                # Preserve every prior generation, including repeated reuse of a name.
                if self.occupied_path(kb, project, archived):
                    archived = ".paper-rag-history/" + old_hash + "/" + _utc_now().replace(":", "-") + suffix
                self._conn.execute(
                    "UPDATE doc_annotations SET relative_path=? WHERE kb=? AND project=? AND relative_path=?",
                    (archived, *key, rel),
                )
            self._conn.execute(
                "UPDATE OR IGNORE doc_annotations SET relative_path=? WHERE kb=? AND project=? AND relative_path=?",
                (rel, *key, ".paper-rag-history/" + new_hash + suffix),
            )

    def rename_sub_kb_references(
        self, kb: str, old_sub_kb: str, new_sub_kb: str, project: str = ""
    ) -> None:
        """Keep settings, gaps, reports, and doc annotations intact when a sub-KB folder is renamed."""
        with self._lock:
            now = _utc_now()
            prefix = f"{old_sub_kb}/"
            prefix_len = len(prefix)
            try:
                self.check_destination(kb, project, new_sub_kb, folder=True)
                evidence_store.check_move(self._conn, kb, project, old_sub_kb, new_sub_kb, folder=True, apply=True)
                self.scan_epoch += 1
                for table in ("scan_page_cache", "scan_citations", "scan_evidence", "material_origins"):
                    self._conn.execute(
                        f"UPDATE OR REPLACE {table} SET relative_path=? || substr(relative_path,?) "
                        "WHERE kb=? AND project=? AND substr(relative_path,1,?)=?",
                        (new_sub_kb + "/", prefix_len + 1, kb, project, prefix_len, prefix),
                    )
                # 1. sub_kb_settings: exact match AND nested child sub-KBs (`old_sub_kb/...`)
                self._conn.execute(
                    """
                    UPDATE OR REPLACE sub_kb_settings
                    SET sub_kb = ?, updated_at = ?
                    WHERE kb = ? AND project = ? AND sub_kb = ?
                    """,
                    (new_sub_kb, now, kb, project, old_sub_kb),
                )
                child_settings = self._conn.execute(
                    """
                    SELECT sub_kb FROM sub_kb_settings
                    WHERE kb = ? AND project = ? AND substr(sub_kb, 1, ?) = ?
                    """,
                    (kb, project, prefix_len, prefix),
                ).fetchall()
                for r in child_settings:
                    old_child = str(r["sub_kb"])
                    new_child = f"{new_sub_kb}/{old_child[prefix_len:]}"
                    self._conn.execute(
                        """
                        UPDATE OR REPLACE sub_kb_settings
                        SET sub_kb = ?, updated_at = ?
                        WHERE kb = ? AND project = ? AND sub_kb = ?
                        """,
                        (new_child, now, kb, project, old_child),
                    )

                # 2. gap_items: exact match AND nested child sub-KBs (`old_sub_kb/...`)
                self._conn.execute(
                    """
                    UPDATE gap_items SET sub_kb = ?, updated_at = ?
                    WHERE kb = ? AND project = ? AND sub_kb = ?
                    """,
                    (new_sub_kb, now, kb, project, old_sub_kb),
                )
                child_gaps = self._conn.execute(
                    """
                    SELECT id, sub_kb FROM gap_items
                    WHERE kb = ? AND project = ? AND substr(sub_kb, 1, ?) = ?
                    """,
                    (kb, project, prefix_len, prefix),
                ).fetchall()
                for r in child_gaps:
                    old_child = str(r["sub_kb"])
                    new_child = f"{new_sub_kb}/{old_child[prefix_len:]}"
                    self._conn.execute(
                        """
                        UPDATE gap_items SET sub_kb = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (new_child, now, int(r["id"])),
                    )

                # 3. ai_reports: exact match AND nested child sub-KBs
                self._conn.execute(
                    """
                    UPDATE ai_reports SET sub_kb = ?
                    WHERE kb = ? AND project = ? AND sub_kb = ?
                    """,
                    (new_sub_kb, kb, project, old_sub_kb),
                )
                child_reports = self._conn.execute(
                    """
                    SELECT id, sub_kb FROM ai_reports
                    WHERE kb = ? AND project = ? AND substr(sub_kb, 1, ?) = ?
                    """,
                    (kb, project, prefix_len, prefix),
                ).fetchall()
                for r in child_reports:
                    old_child = str(r["sub_kb"])
                    new_child = f"{new_sub_kb}/{old_child[prefix_len:]}"
                    self._conn.execute(
                        """
                        UPDATE ai_reports SET sub_kb = ?
                        WHERE id = ?
                        """,
                        (new_child, int(r["id"])),
                    )

                # 4. Update relative_path prefixes in doc_annotations (exact prefix match; avoids LIKE `_`/`%` wildcards)
                rows = self._conn.execute(
                    """
                    SELECT relative_path FROM doc_annotations
                    WHERE kb = ? AND project = ? AND substr(relative_path, 1, ?) = ?
                    """,
                    (kb, project, prefix_len, prefix),
                ).fetchall()
                for r in rows:
                    old_rel = str(r["relative_path"])
                    new_rel = f"{new_sub_kb}/{old_rel[prefix_len:]}"
                    self._conn.execute(
                        """
                        UPDATE doc_annotations
                        SET relative_path = ?, updated_at = ?
                        WHERE kb = ? AND project = ? AND relative_path = ?
                        """,
                        (new_rel, now, kb, project, old_rel),
                    )

                # 5. Update cleaning_proposals for primary KB
                if kb == "primary" and project:
                    self._move_review_jobs(project, old_sub_kb, new_sub_kb, folder=True)
                    self._conn.execute(
                        "UPDATE review_documents SET active=0 WHERE project=? AND substr(relative_path,1,?)=?",
                        (project, len(new_sub_kb) + 1, new_sub_kb + "/"),
                    )
                    for table in ("review_documents", "cleaning_rules", "review_trash"):
                        self._conn.execute(
                            f"UPDATE {table} SET relative_path=? || substr(relative_path,?) "
                            "WHERE project=? AND substr(relative_path,1,?)=?",
                            (new_sub_kb + "/", prefix_len + 1, project, prefix_len, prefix),
                        )
                    prop_rows = self._conn.execute(
                        """
                        SELECT id, relative_path FROM cleaning_proposals
                        WHERE project = ? AND substr(relative_path, 1, ?) = ?
                        """,
                        (project, prefix_len, prefix),
                    ).fetchall()
                    for r in prop_rows:
                        old_rel = str(r["relative_path"])
                        new_rel = f"{new_sub_kb}/{old_rel[prefix_len:]}"
                        self._conn.execute(
                            """
                            UPDATE cleaning_proposals SET relative_path = ?
                            WHERE id = ?
                            """,
                            (new_rel, int(r["id"])),
                        )

                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def delete_sub_kb_references(
        self, kb: str, sub_kb: str, project: str = ""
    ) -> dict[str, int]:
        """Remove settings, gaps, annotations, reports, and cleaning proposals for a deleted sub-KB."""
        eff_project = "" if kb == "theory" else str(project or "").strip()
        clean_sub = normalize_relative_path(sub_kb)
        if not clean_sub:
            return {
                "sub_kb_settings": 0,
                "gap_items": 0,
                "doc_annotations": 0,
                "ai_reports": 0,
                "cleaning_proposals": 0,
            }
        prefix = f"{clean_sub}/"
        prefix_len = len(prefix)
        with self._lock:
            try:
                cur_settings = self._conn.execute(
                    """
                    DELETE FROM sub_kb_settings
                    WHERE kb = ? AND project = ?
                      AND (sub_kb = ? OR substr(sub_kb, 1, ?) = ?)
                    """,
                    (kb, eff_project, clean_sub, prefix_len, prefix),
                )
                cur_gaps = self._conn.execute(
                    """
                    DELETE FROM gap_items
                    WHERE kb = ? AND project = ?
                      AND (sub_kb = ? OR substr(sub_kb, 1, ?) = ?)
                    """,
                    (kb, eff_project, clean_sub, prefix_len, prefix),
                )
                self.scan_epoch += 1
                for table in ("material_origins", "scan_evidence", "scan_citations", "scan_page_cache"):
                    self._conn.execute(
                        f"DELETE FROM {table} WHERE kb=? AND project=? AND substr(relative_path,1,?)=?",
                        (kb, eff_project, prefix_len, prefix),
                    )
                cur_anns = self._conn.execute(
                    """
                    DELETE FROM doc_annotations
                    WHERE kb = ? AND project = ?
                      AND substr(relative_path, 1, ?) = ?
                    """,
                    (kb, eff_project, prefix_len, prefix),
                )
                cur_reports = self._conn.execute(
                    """
                    DELETE FROM ai_reports
                    WHERE kb = ? AND project = ?
                      AND (sub_kb = ? OR substr(sub_kb, 1, ?) = ?)
                    """,
                    (kb, eff_project, clean_sub, prefix_len, prefix),
                )
                deleted_props = 0
                if kb == "primary" and eff_project:
                    cur_props = self._conn.execute(
                        """
                        DELETE FROM cleaning_proposals
                        WHERE project = ? AND substr(relative_path, 1, ?) = ?
                        """,
                        (eff_project, prefix_len, prefix),
                    )
                    deleted_props = int(cur_props.rowcount or 0)
                    for table in ("review_documents", "cleaning_rules"):
                        self._conn.execute(
                            f"DELETE FROM {table} WHERE project=? AND substr(relative_path,1,?)=?",
                            (eff_project, prefix_len, prefix),
                        )
                self._conn.commit()
                return {
                    "sub_kb_settings": int(cur_settings.rowcount or 0),
                    "gap_items": int(cur_gaps.rowcount or 0),
                    "doc_annotations": int(cur_anns.rowcount or 0),
                    "ai_reports": int(cur_reports.rowcount or 0),
                    "cleaning_proposals": deleted_props,
                }
            except Exception:
                self._conn.rollback()
                raise

    def research_epoch(self, project: str) -> int:
        """Mount grants must also expire in other locally running MCP processes."""
        with self._lock:
            row = self._conn.execute(
                "SELECT epoch FROM research_revocations WHERE project_key=?",
                (evidence_store.fingerprint(project),),
            ).fetchone()
            return row[0] if row else 0

    def _invalidate_research(self, project: str) -> None:
        self._conn.execute(
            "INSERT INTO research_revocations VALUES(?,1) "
            "ON CONFLICT(project_key) DO UPDATE SET epoch=epoch+1",
            (evidence_store.fingerprint(project),),
        )

    def project_epoch(self, project: str) -> int:
        """Distinguish an in-flight task's grant from a same-path re-mount."""
        with self._lock:
            return self._project_epochs.get(project, 0)

    def rename_project_references(self, old_project: str, new_project: str) -> None:
        """Migrate sub-KB settings, gaps, annotations, and cleaning records to a renamed project."""
        with self._lock, self._conn:
            self._conn.execute("UPDATE evidence_spaces SET project=?,generation=generation+1 WHERE project=?",
                               (new_project, old_project))
            self.scan_epoch += 1
            for table in ("scan_page_cache", "scan_citations", "scan_evidence", "material_origins"):
                self._conn.execute(
                    f"UPDATE OR REPLACE {table} SET project=? WHERE kb='primary' AND project=?",
                    (new_project, old_project),
                )
            now = _utc_now()
            self._conn.execute(
                """
                UPDATE OR REPLACE sub_kb_settings
                SET project = ?, updated_at = ?
                WHERE kb = 'primary' AND project = ?
                """,
                (new_project, now, old_project),
            )
            self._conn.execute(
                """
                UPDATE gap_items SET project = ?, updated_at = ?
                WHERE kb = 'primary' AND project = ?
                """,
                (new_project, now, old_project),
            )
            self._conn.execute(
                """
                UPDATE doc_annotations
                SET project = ?, updated_at = ?
                WHERE kb = 'primary' AND project = ?
                """,
                (new_project, now, old_project),
            )
            if self._conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_jobs'").fetchone():
                self._conn.execute("DELETE FROM review_jobs WHERE project=?", (old_project,))
            self._invalidate_research(old_project)
            self._project_epochs[old_project] = self.project_epoch(old_project) + 1
            self._conn.execute("UPDATE review_trash SET project=? WHERE project=?", (new_project, old_project))
            self._conn.execute("UPDATE review_documents SET active=0 WHERE project=?", (new_project,))
            self._conn.execute(
                "UPDATE review_documents SET project=? WHERE project=?", (new_project, old_project)
            )
            self._conn.execute(
                """
                UPDATE cleaning_rules SET project = ?, updated_at = ?
                WHERE project = ?
                """,
                (new_project, now, old_project),
            )
            self._conn.execute(
                """
                UPDATE cleaning_proposals SET project = ?
                WHERE project = ?
                """,
                (new_project, old_project),
            )
            self._conn.execute(
                """
                UPDATE ai_reports SET project = ?
                WHERE project = ?
                """,
                (new_project, old_project),
            )
            self._conn.commit()

    def delete_project_references(self, project: str) -> None:
        """Delete sub-KB settings, gaps, annotations, and cleaning records for a deleted/unmounted project."""
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM evidence_spaces WHERE project=?", (project,))
            self.scan_epoch += 1
            for table in ("scan_page_cache", "scan_citations", "scan_evidence", "material_origins"):
                self._conn.execute(
                    f"DELETE FROM {table} WHERE kb='primary' AND project=?", (project,),
                )
            self._conn.execute(
                "DELETE FROM sub_kb_settings WHERE kb = 'primary' AND project = ?",
                (project,),
            )
            self._conn.execute(
                "DELETE FROM gap_items WHERE kb = 'primary' AND project = ?",
                (project,),
            )
            self._conn.execute(
                "DELETE FROM doc_annotations WHERE kb = 'primary' AND project = ?",
                (project,),
            )
            if self._conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_jobs'").fetchone():
                self._conn.execute("DELETE FROM review_jobs WHERE project=?", (project,))
            self._invalidate_research(project)
            self._project_epochs[project] = self.project_epoch(project) + 1
            self._conn.execute("DELETE FROM review_trash WHERE project=?", (project,))
            self._conn.execute("DELETE FROM review_documents WHERE project=?", (project,))
            self._conn.execute(
                "DELETE FROM cleaning_rules WHERE project = ?",
                (project,),
            )
            self._conn.execute(
                "DELETE FROM cleaning_proposals WHERE project = ?",
                (project,),
            )
            self._conn.execute(
                "DELETE FROM ai_reports WHERE project = ?",
                (project,),
            )
            self._conn.commit()

    # ------------------------------------------------------------------
    # Gap Checklist Items (Human + AI Collaborative)
    # ------------------------------------------------------------------
    @staticmethod
    def _decode_gap(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        # Keep old rows and saved reports intact without exposing the retired field.
        gap = dict(row)
        gap.pop("priority", None)
        gap.pop("import_key", None)
        return gap

    def get_gap(self, gap_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM gap_items WHERE id = ?", (gap_id,)).fetchone()
            return self._decode_gap(row) if row else None

    def list_gaps(
        self,
        *,
        kb: str | None = None,
        project: str | None = None,
        sub_kb: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if kb:
            clauses.append("kb = ?")
            params.append(kb)
        if project is not None:
            clauses.append("project = ?")
            params.append(project)
        if sub_kb is not None:
            clauses.append("sub_kb = ?")
            params.append(sub_kb)
        if status in VALID_GAP_STATUSES:
            clauses.append("status = ?")
            params.append(status)

        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT * FROM gap_items
                {where}
                ORDER BY
                    CASE status WHEN 'open' THEN 0 ELSE 1 END,
                    id DESC
                """,
                params,
            ).fetchall()
            return [self._decode_gap(r) for r in rows]

    def add_gap(
        self,
        *,
        kb: str,
        title: str,
        project: str = "",
        sub_kb: str = "",
        note: str = "",
        source: str = "human",
        import_key: str | None = None,
    ) -> dict[str, Any]:
        if kb not in {"theory", "primary"}:
            raise ValueError("kb must be 'theory' or 'primary'")
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("Gap title cannot be empty")
        clean_project = "" if kb == "theory" else str(project or "").strip()
        clean_sub = normalize_relative_path(sub_kb) if str(sub_kb or "").strip() else ""
        src = source if source in VALID_GAP_SOURCES else "human"
        now = _utc_now()
        # A lost response can leave a committed item. Replaying this suggestion is safe.
        with self._lock, self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO gap_items(kb, project, sub_kb, title, note, status, source, created_at, updated_at, import_key)
                VALUES (?, ?, ?, ?, ?, 'open', ?, ?, ?, ?)
                ON CONFLICT(import_key) DO NOTHING
                """,
                (kb, clean_project, clean_sub, clean_title, note.strip(), src, now, now, import_key),
            )
            if cur.rowcount:
                row = self._conn.execute("SELECT * FROM gap_items WHERE id = ?", (cur.lastrowid,)).fetchone()
                return self._decode_gap(row)
            row = self._conn.execute("SELECT * FROM gap_items WHERE import_key = ?", (import_key,)).fetchone()
            return {**self._decode_gap(row), "already_added": True}

    def update_gap(
        self,
        gap_id: int,
        *,
        title: str | None = None,
        note: str | None = None,
        status: str | None = None,
        sub_kb: str | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM gap_items WHERE id = ?", (gap_id,)).fetchone()
            if not row:
                return None
            if title is not None and not title.strip():
                raise ValueError("标题不能留空。")
            new_title = title.strip() if title is not None else str(row["title"])
            new_note = note.strip() if note is not None else str(row["note"])
            new_status = (
                status
                if (status in VALID_GAP_STATUSES)
                else str(row["status"])
            )
            new_sub = sub_kb if sub_kb is not None else str(row["sub_kb"])
            now = _utc_now()
            self._conn.execute(
                """
                UPDATE gap_items
                SET title = ?, note = ?, status = ?, sub_kb = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_title, new_note, new_status, new_sub, now, gap_id),
            )
            self._conn.commit()
            updated = self._conn.execute(
                "SELECT * FROM gap_items WHERE id = ?", (gap_id,)
            ).fetchone()
            return self._decode_gap(updated)

    def delete_gap(self, gap_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM gap_items WHERE id = ?", (gap_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Document Annotations (Year/Date, Author/Role, Tags, Status, Clean Status)
    # ------------------------------------------------------------------
    def bibliography_state(self, rel):
        with self._lock:
            row = self._conn.execute(
                "SELECT bibliography_json FROM doc_annotations WHERE kb='theory' AND project='' AND relative_path=?",
                (normalize_relative_path(rel),),
            ).fetchone()
            return row[0] if row else ""

    def _decode_annotation(self, row: sqlite3.Row, *, raw=False) -> dict[str, Any]:
        keys = set(row.keys())
        item = {
            "page_revision": (hashlib.sha256(row["page_ocr_json"].encode()).hexdigest()
                              if "page_ocr_json" in keys and row["page_ocr_json"] else ""),
            "kb": str(row["kb"]),
            "project": str(row["project"]),
            "relative_path": str(row["relative_path"]),
            "material_kind": str(row["material_kind"]),
            "title": str(row["title"]),
            "year_or_date": str(row["year_or_date"]),
            "author_or_role": str(row["author_or_role"]),
            "tags": json.loads(str(row["tags_json"])) if row["tags_json"] else [],
            "read_status": str(row["read_status"]),
            "clean_status": ("verified" if row["kb"] == "primary" and is_policy_path(row["relative_path"])
                             else str(row["clean_status"])),
            "note": str(row["note"]),
            "reading_note": str(row["reading_note"]) if "reading_note" in keys else "",
            "reading_position": _decode_reading_position(
                str(row["reading_position_json"]) if "reading_position_json" in keys else ""
            ),
            "ai_summary": str(row["ai_summary"]) if "ai_summary" in keys else "",
            "ai_summary_model": str(row["ai_summary_model"]) if "ai_summary_model" in keys else "",
            "ai_summary_updated_at": str(row["ai_summary_updated_at"]) if "ai_summary_updated_at" in keys else "",
            "metadata_probed": bool(int(row["metadata_probed"])) if "metadata_probed" in keys else False,
            "updated_at": str(row["updated_at"]),
        }
        if not raw and row["kb"] == "theory" and row["bibliography_json"]:
            from .bibliography import project_annotation
            state = json.loads(row["bibliography_json"])
            if self.same_material("theory", "", row["relative_path"], state["digest"]):
                project_annotation(item, state["fields"])
                item["confirmed_bibliography"] = {k: entry["value"] for k,entry in state["fields"].items()}
        return item

    def page_ocr_record(self, kb, project, rel):
        with self._lock:
            row = self._conn.execute(
                "SELECT page_ocr_json FROM doc_annotations WHERE kb=? AND project=? AND relative_path=?",
                (kb, project, normalize_relative_path(rel)),
            ).fetchone()
            return row[0] if row else ""

    def get_annotation(
        self, kb: str, relative_path: str, project: str = "", *, raw=False
    ) -> dict[str, Any]:
        eff_project = "" if kb == "theory" else str(project or "").strip()
        norm_rel = normalize_relative_path(relative_path)
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM doc_annotations
                WHERE kb = ? AND project = ? AND relative_path = ?
                """,
                (kb, eff_project, norm_rel),
            ).fetchone()
            if not row:
                return {
                    "kb": kb,
                    "project": eff_project,
                    "relative_path": norm_rel,
                    "material_kind": "",
                    "title": "",
                    "year_or_date": "",
                    "author_or_role": "",
                    "tags": [],
                    "read_status": "unread",
                    "clean_status": "verified" if kb == "primary" and is_policy_path(norm_rel) else "raw",
                    "note": "",
                    "reading_note": "",
                    "reading_position": None,
                    "page_revision": "",
                    "ai_summary": "",
                    "ai_summary_model": "",
                    "ai_summary_updated_at": "",
                    "metadata_probed": False,
                    "updated_at": "",
                }
            return self._decode_annotation(row, raw=raw)

    def list_annotations(
        self, kb: str, project: str | None = None
    ) -> dict[tuple[str, str], dict[str, Any]]:
        """Return mapping (project, relative_path) -> annotation dict."""
        with self._lock:
            if project is not None:
                rows = self._conn.execute(
                    "SELECT * FROM doc_annotations WHERE kb = ? AND project = ?",
                    (kb, project),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM doc_annotations WHERE kb = ?", (kb,)
                ).fetchall()
            return {
                (str(r["project"]), str(r["relative_path"])): self._decode_annotation(r)
                for r in rows
            }

    def upsert_annotation(
        self,
        *,
        kb: str,
        relative_path: str,
        project: str = "",
        title: str | None = None,
        year_or_date: str | None = None,
        author_or_role: str | None = None,
        tags: list[str] | None = None,
        read_status: str | None = None,
        clean_status: str | None = None,
        note: str | None = None,
        reading_note: str | None = None,
        reading_position: dict[str, Any] | None = None,
        ai_summary: str | None = None,
        ai_summary_model: str | None = None,
        ai_summary_updated_at: str | None = None,
        metadata_probed: bool | None = None,
        _from_indexer: bool = False,
    ) -> dict[str, Any]:
        if kb not in {"theory", "primary"}:
            raise ValueError("kb must be 'theory' or 'primary'")
        eff_project = "" if kb == "theory" else str(project or "").strip()
        norm_rel = normalize_relative_path(relative_path)
        if not norm_rel:
            raise ValueError("relative_path cannot be empty")
        for field_name, val in (
            ("title", title),
            ("year_or_date", year_or_date),
            ("author_or_role", author_or_role),
            ("note", note),
            ("reading_note", reading_note),
        ):
            if val is not None and not isinstance(val, str):
                raise ValueError(f"{field_name} must be a string")
        if tags is not None:
            if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
                raise ValueError("tags must be a list of strings")

        with self._lock:
            cur_val = self.get_annotation(kb, norm_rel, eff_project, raw=True)
            if kb == "theory" and (text := self.bibliography_state(norm_rel)):
                active = json.loads(text)["fields"]
                def preserve(field, value):
                    if field not in active or value is None:
                        return value
                    if not _from_indexer and value.strip() != active[field]["value"]:
                        raise InputProblem("这项题录已确认。请从「题录核对」修改或恢复自动值，原记录已保留。")
                    return None
                title = preserve("title", title)
                year_or_date = preserve("year", year_or_date)
                author_or_role = preserve("author", author_or_role)
            new_title = title.strip() if title is not None else cur_val["title"]
            new_year = year_or_date.strip() if year_or_date is not None else cur_val["year_or_date"]
            new_author = (
                author_or_role.strip()
                if author_or_role is not None
                else cur_val["author_or_role"]
            )
            if tags is not None:
                clean_tags = []
                seen: set[str] = set()
                for t in tags:
                    ts = t.strip()
                    if ts and ts not in seen:
                        seen.add(ts)
                        clean_tags.append(ts)
            else:
                clean_tags = cur_val["tags"]

            new_read = (
                read_status
                if (read_status in VALID_READ_STATUSES)
                else cur_val["read_status"]
            )
            new_clean = (
                clean_status
                if (clean_status in VALID_CLEAN_STATUSES)
                else cur_val["clean_status"]
            )
            if kb == "primary" and is_policy_path(norm_rel):
                # Folder-derived verification must not replace a pre-existing manual status.
                stored = self._conn.execute("SELECT clean_status FROM doc_annotations "
                                            "WHERE kb='primary' AND project=? AND relative_path=?",
                                            (eff_project, norm_rel)).fetchone()
                new_clean = stored[0] if stored else "raw"
            new_note = note if note is not None else cur_val["note"]
            new_reading_note = reading_note if reading_note is not None else cur_val.get("reading_note", "")
            if reading_position is not None:
                norm_pos = _normalize_reading_position(reading_position)
                new_reading_pos_json = (
                    json.dumps(norm_pos, ensure_ascii=False, separators=(",", ":"))
                    if norm_pos
                    else ""
                )
            else:
                cur_pos = cur_val.get("reading_position")
                new_reading_pos_json = (
                    json.dumps(cur_pos, ensure_ascii=False, separators=(",", ":"))
                    if cur_pos
                    else ""
                )
            new_ai_summary = ai_summary if ai_summary is not None else cur_val["ai_summary"]
            new_ai_model = (
                ai_summary_model if ai_summary_model is not None else cur_val["ai_summary_model"]
            )
            new_ai_updated = (
                ai_summary_updated_at
                if ai_summary_updated_at is not None
                else cur_val["ai_summary_updated_at"]
            )
            new_probed = (
                int(bool(metadata_probed))
                if metadata_probed is not None
                else int(bool(cur_val.get("metadata_probed", False)))
            )
            now = _utc_now()
            # An unmarked (legacy or manually edited) annotation never becomes disposable.
            stamp = _automatic_stamp(new_year, new_author, now) if _from_indexer else ""
            previous = _automatic_stamp(cur_val["year_or_date"], cur_val["author_or_role"], cur_val["updated_at"])
            self._conn.execute(
                """
                INSERT INTO doc_annotations(
                    kb, project, relative_path, title, year_or_date, author_or_role,
                    tags_json, read_status, clean_status, note, reading_note,
                    reading_position_json, ai_summary, ai_summary_model, ai_summary_updated_at,
                    metadata_probed, updated_at, metadata_auto
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(kb, project, relative_path) DO UPDATE SET
                    title = excluded.title,
                    year_or_date = excluded.year_or_date,
                    author_or_role = excluded.author_or_role,
                    tags_json = excluded.tags_json,
                    read_status = excluded.read_status,
                    clean_status = excluded.clean_status,
                    note = excluded.note,
                    reading_note = excluded.reading_note,
                    reading_position_json = excluded.reading_position_json,
                    ai_summary = excluded.ai_summary,
                    ai_summary_model = excluded.ai_summary_model,
                    ai_summary_updated_at = excluded.ai_summary_updated_at,
                    metadata_probed = excluded.metadata_probed,
                    metadata_auto = CASE WHEN doc_annotations.metadata_auto = ?
                                         THEN excluded.metadata_auto ELSE '' END,
                    updated_at = excluded.updated_at
                """,
                (
                    kb,
                    eff_project,
                    norm_rel,
                    new_title,
                    new_year,
                    new_author,
                    json.dumps(clean_tags, ensure_ascii=False),
                    new_read,
                    new_clean,
                    new_note,
                    new_reading_note,
                    new_reading_pos_json,
                    new_ai_summary,
                    new_ai_model,
                    new_ai_updated,
                    new_probed,
                    now,
                    stamp,
                    previous,
                ),
            )
            self._conn.commit()
            return self.get_annotation(kb, norm_rel, eff_project)

    @staticmethod
    def refresh_journal_annotation(db, rel, *, year, author):
        """Called under journal_update. Reject an old client edit even if the flag survived."""
        row = db.execute(
            """SELECT year_or_date,author_or_role,updated_at,metadata_auto,metadata_probed
               FROM journal_studio.doc_annotations WHERE kb='theory' AND project='' AND relative_path=?""",
            (rel,),
        ).fetchone()
        before = (row[0], row[1]) if row else ("", "")
        if row and row["metadata_auto"] != _automatic_stamp(*before, row["updated_at"]):
            return False
        # Missing candidates cannot erase an earlier automatic value from
        # another layer (e.g. a verified companion OCR file).
        year = before[0] if year is None else year
        author = before[1] if author is None else author
        if (year, author) == before and (not row or row["metadata_probed"]):
            return False
        now = _utc_now()
        db.execute(
            """INSERT INTO journal_studio.doc_annotations
                   (kb,project,relative_path,year_or_date,author_or_role,metadata_probed,updated_at,metadata_auto)
               VALUES('theory','',?,?,?,1,?,?)
               ON CONFLICT(kb,project,relative_path) DO UPDATE SET
                   year_or_date=excluded.year_or_date, author_or_role=excluded.author_or_role,
                   metadata_probed=1, updated_at=excluded.updated_at, metadata_auto=excluded.metadata_auto""",
            (rel, year, author, now, _automatic_stamp(year, author, now)),
        )
        return before != (year, author)

    def automatic_journal_annotation(self, rel):
        """Unknown provenance is never permission to replace an annotation."""
        with self._lock:
            row = self._conn.execute(
                """SELECT metadata_auto,year_or_date,author_or_role,updated_at FROM doc_annotations
                   WHERE kb='theory' AND project='' AND relative_path=?""",
                (normalize_relative_path(rel),),
            ).fetchone()
            return not row or row[0] == _automatic_stamp(*row[1:])

    def set_metadata_probed(
        self, kb: str, relative_path: str, project: str = "", probed: bool = True
    ) -> None:
        """Record or clear whether front-page metadata has been probed for a document."""
        if kb not in {"theory", "primary"}:
            raise ValueError("kb must be 'theory' or 'primary'")
        eff_project = "" if kb == "theory" else str(project or "").strip()
        norm_rel = normalize_relative_path(relative_path)
        if not norm_rel:
            return
        with self._lock:
            if probed:
                self._conn.execute(
                    """
                    INSERT INTO doc_annotations(
                        kb, project, relative_path, metadata_probed, updated_at, metadata_auto
                    ) VALUES (?, ?, ?, 1, '', ?)
                    ON CONFLICT(kb, project, relative_path) DO UPDATE SET
                        metadata_probed = 1
                    """,
                    (kb, eff_project, norm_rel, _automatic_stamp("", "", "")),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE doc_annotations
                    SET metadata_probed = 0
                    WHERE kb = ? AND project = ? AND relative_path = ?
                    """,
                    (kb, eff_project, norm_rel),
                )
            self._conn.commit()

    def prune_automatic_metadata(self, kb: str, roots: dict[str, Path], seen: set[str]) -> int:
        """Only drop proven cache rows for missing files in successfully scanned roots."""
        removed = 0
        with self._lock, self._conn:
            candidates = self._conn.execute(
                """SELECT project,relative_path FROM doc_annotations
                   WHERE kb=? AND metadata_auto!=''""", (kb,)
            ).fetchall()
            for project, rel in candidates:
                root = roots.get(project)
                if rel.startswith(".paper-rag-history/") or not root or str(root / rel) in seen or not _definitely_absent(root, rel):
                    continue
                if not self._conn.in_transaction:
                    self._conn.execute("BEGIN IMMEDIATE")
                key = kb, project, rel
                row = self._conn.execute(
                    """SELECT * FROM doc_annotations WHERE kb=? AND project=? AND relative_path=?
                       AND title='' AND tags_json='[]' AND note='' AND reading_note=''
                       AND reading_position_json='' AND page_ocr_json='' AND material_kind='' AND bibliography_json=''
                       AND ai_summary='' AND ai_summary_model='' AND ai_summary_updated_at=''
                       AND read_status='unread' AND clean_status='raw'""", key,
                ).fetchone()
                if not row or row["metadata_auto"] != _automatic_stamp(
                    row["year_or_date"], row["author_or_role"], row["updated_at"]
                ):
                    continue
                if any(self._conn.execute(
                    f"SELECT 1 FROM {table} WHERE kb=? AND project=? AND relative_path=? LIMIT 1", key,
                ).fetchone() for table in ("scan_citations", "scan_evidence", "scan_page_cache")):
                    continue
                if kb == "primary" and any(self._conn.execute(
                    f"SELECT 1 FROM {table} WHERE project=? AND relative_path=? LIMIT 1", (project, rel),
                ).fetchone() for table in ("review_documents", "review_trash", "cleaning_proposals", "cleaning_rules")):
                    continue
                if self._conn.execute(
                    """SELECT 1 FROM evidence_sources e JOIN evidence_spaces s ON s.id=e.space_id
                       WHERE e.kb=? AND (e.kb='theory' OR s.project=?) AND e.relative_path=? LIMIT 1""", key,
                ).fetchone():
                    continue
                if _definitely_absent(root, rel):
                    removed += self._conn.execute(
                        "DELETE FROM doc_annotations WHERE kb=? AND project=? AND relative_path=?", key
                    ).rowcount
        return removed

    def prune_unused_templates(self, primary_dir: Path, projects: set[str]) -> int:
        """A vanished, otherwise empty project can only lose its exact built-in defaults."""
        removed = 0
        known = {unicodedata.normalize("NFC", name).casefold() for name in projects}
        with self._lock, self._conn:
            names = self._conn.execute(
                "SELECT DISTINCT project FROM sub_kb_settings WHERE kb='primary' AND project!=''"
            ).fetchall()
            for (name,) in names:
                if (unicodedata.normalize("NFC", name).casefold() in known or Path(name).name != name
                        or not _definitely_absent(primary_dir, name)):
                    continue
                if not self._conn.in_transaction:
                    self._conn.execute("BEGIN IMMEDIATE")
                settings = self._conn.execute(
                    """SELECT sub_kb,description,target_count FROM sub_kb_settings
                       WHERE kb='primary' AND project=?""", (name,)
                )
                # Accept only the two complete, untouched template generations.
                if sorted(map(tuple, settings)) not in (sorted(PRIMARY_STARTER_SUBKBS), sorted(PRIMARY_STARTER_SUBKBS[:-1])):
                    continue
                tables = ("doc_annotations", "gap_items", "ai_reports", "cleaning_rules", "cleaning_proposals",
                          "review_documents", "review_trash", "scan_citations", "scan_evidence", "scan_page_cache", "evidence_spaces")
                if self._conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_jobs'").fetchone():
                    tables += ("review_jobs",)
                if any(self._conn.execute(f"SELECT 1 FROM {t} WHERE project=? LIMIT 1", (name,)).fetchone()
                       for t in tables):
                    continue
                if _definitely_absent(primary_dir, name):
                    removed += self._conn.execute(
                        "DELETE FROM sub_kb_settings WHERE kb='primary' AND project=?", (name,)
                    ).rowcount
        return removed

    def material_kind(self, project: str, rel: str) -> str:
        """Look up the explicit choice without loading private notes or summaries."""
        with self._lock:
            row = self._conn.execute(
                "SELECT material_kind FROM doc_annotations WHERE kb='primary' AND project=? AND relative_path=?",
                (project, normalize_relative_path(rel)),
            ).fetchone()
            return row[0] if row else ""

    def _write_kind(self, project: str, rel: str, kind: str) -> None:
        self._conn.execute(
            "INSERT INTO doc_annotations (kb, project, relative_path, material_kind, updated_at) "
            "VALUES ('primary',?,?,?,'') ON CONFLICT(kb,project,relative_path) "
            "DO UPDATE SET material_kind=excluded.material_kind",
            (project, normalize_relative_path(rel), kind))

    def set_material_kind(self, project: str, rel: str, kind: str) -> None:
        with self._lock, self._conn:
            self._write_kind(project, rel, kind)

    def move_annotation(
        self, kb: str, project: str, old_rel: str, new_rel: str, *, material_kind: str = ""
    ) -> None:
        self.move_annotations(kb, project, [(old_rel, new_rel)], material_kind=material_kind)

    def move_annotations(self, kb, project, paths, *, material_kind=""):
        """Commit the original, page proofs and companion paths as one change."""
        with self._lock, self._conn:
            for old_rel, new_rel in paths:
                self._move_annotation(kb, project, old_rel, new_rel, material_kind)

    def _move_annotation(self, kb, project, old_rel, new_rel, material_kind):
        eff_project = "" if kb == "theory" else str(project or "").strip()
        norm_old = normalize_relative_path(old_rel)
        norm_new = normalize_relative_path(new_rel)
        if norm_old != norm_new:
            self.check_destination(kb, eff_project, norm_new)
        evidence_store.check_move(self._conn, kb, eff_project, norm_old, norm_new, apply=True)
        self.scan_epoch += 1
        for table in ("scan_page_cache", "scan_citations", "scan_evidence", "material_origins"):
            self._conn.execute(
                f"UPDATE OR REPLACE {table} SET relative_path=? WHERE kb=? AND project=? AND relative_path=?",
                (norm_new, kb, eff_project, norm_old),
            )
        now = _utc_now()
        self._conn.execute(
            """
            UPDATE doc_annotations
            SET relative_path = ?, updated_at = ?
            WHERE kb = ? AND project = ? AND relative_path = ?
            """,
            (norm_new, now, kb, eff_project, norm_old),
        )
        if kb == "primary" and eff_project:
            if material_kind:
                self._write_kind(eff_project, norm_new, material_kind)
            if norm_old != norm_new:
                self._conn.execute(
                    "UPDATE review_documents SET active=0 WHERE project=? AND relative_path=?",
                    (eff_project, norm_new),
                )
                for table in ("review_documents", "cleaning_rules"):
                    self._conn.execute(
                        f"UPDATE {table} SET relative_path=? WHERE project=? AND relative_path=?",
                        (norm_new, eff_project, norm_old),
                    )
            self._conn.execute(
                """
                UPDATE cleaning_proposals
                SET relative_path = ?
                WHERE project = ? AND relative_path = ?
                """,
                (norm_new, eff_project, norm_old),
            )
            if norm_old != norm_new:
                self._move_review_jobs(eff_project, norm_old, norm_new)

    def _move_review_jobs(self, project, old, new, *, folder=False):
        """Migrate job references in the same transaction as the document paths."""
        if not self._conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_jobs'").fetchone():
            return

        def relocate(path):
            matches = path.startswith(old + "/") if folder else path == old
            return new + path[len(old):] if matches else path

        for row in self._conn.execute("SELECT id,summary FROM review_jobs WHERE project=?", (project,)).fetchall():
            job = json.loads(row["summary"])
            paths = job.get("paths", [])
            moved = [relocate(p) for p in paths]
            if moved == paths:
                continue
            # Retain the paths originally used for the authorization fingerprint, even after multiple moves.
            job.setdefault("initial_paths", paths)
            job["paths"] = moved
            for document in job.get("documents", []):
                document["path"] = relocate(document["path"])
            if job.get("current_path"):
                job["current_path"] = relocate(job["current_path"])
            if job.get("active_paths"):
                job["active_paths"] = [relocate(path) for path in job["active_paths"]]
            if job.get("failed_paths"):
                job["failed_paths"] = {relocate(path): state for path, state in job["failed_paths"].items()}
            for item in job.get("candidates", []):
                for ref in item.get("refs", []):
                    ref["path"] = relocate(ref["path"])
            self._conn.execute("UPDATE review_jobs SET summary=? WHERE id=?",
                               (json.dumps(job, ensure_ascii=False), row["id"]))

    _review_tables = ("review_documents", "cleaning_rules", "cleaning_proposals", "doc_annotations")

    def _archive_review(self, project, rel, digest):
        # Store and remove in the same SQLite transaction. IDs and version hashes
        # must survive: approvals, change groups and history refer to them.
        payload = {}
        for table in self._review_tables:
            kb = " AND kb='primary'" if table == "doc_annotations" else ""
            payload[table] = [dict(r) for r in self._conn.execute(
                f"SELECT * FROM {table} WHERE project=? AND relative_path=?{kb}", (project, rel))]
        if not any(payload.values()):
            return
        self._conn.execute(
            "INSERT OR IGNORE INTO review_trash(project,relative_path,digest,payload,trashed_at) VALUES(?,?,?,?,?)",
            (project, rel, digest, json.dumps(payload, ensure_ascii=False), _utc_now()))

    def archived_review_paths(self, project):
        with self._lock:
            return {r[0] for r in self._conn.execute(
                "SELECT relative_path FROM review_trash WHERE project=?", (project,))}

    def _restore_review(self, project, rel, digest):
        """Caller holds the Studio transaction. Only revive a byte-identical source."""
        key = (project, rel, digest)
        archived = self._conn.execute(
            "SELECT payload FROM review_trash WHERE project=? AND relative_path=? AND digest=?", key).fetchone()
        if not archived:
            return False
        if self._conn.execute("SELECT 1 FROM review_documents WHERE project=? AND relative_path=? AND active=1",
                              (project, rel)).fetchone():
            return False  # another edited document occupies the original path
        payload = json.loads(archived["payload"])
        for table in self._review_tables:
            columns = [r["name"] for r in self._conn.execute(f"PRAGMA table_info({table})")]
            for item in payload[table]:
                item.update(project=project, relative_path=rel)
                if table == "doc_annotations":
                    if item.get("bibliography_json") or item.get("kb") != "primary":
                        raise InputProblem("存档标注所属的资料库不符，请检查后再恢复。")
                    item.setdefault("bibliography_json", "")
                    current = self._conn.execute(
                        "SELECT * FROM doc_annotations WHERE kb='primary' AND project=? AND relative_path=?",
                        (project, rel)).fetchone()
                    if current:
                        # The importer may have populated an empty metadata row
                        # or the researcher may already have edited some fields.
                        for k in columns:
                            if current[k] not in (None, "", "[]", "unread", "raw", 0):
                                item[k] = current[k]
                        self._conn.execute(
                            "DELETE FROM doc_annotations WHERE kb='primary' AND project=? AND relative_path=?",
                            (project, rel))
                fields = [k for k in columns if k in item]
                self._conn.execute(
                    f"INSERT INTO {table}({','.join(fields)}) VALUES({','.join('?' for _ in fields)})",
                    [item[k] for k in fields])
        self._conn.execute("DELETE FROM review_trash WHERE project=? AND relative_path=? AND digest=?", key)
        return True

    def restore_review(self, project, rel, digest):
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            return self._restore_review(project, rel, digest)

    def delete_annotation(
        self, kb: str, relative_path: str, project: str = "", *, archive_digest: str | None = None
    ) -> bool:
        """Delete document annotation (and primary cleaning proposals) for a trashed/removed file."""
        eff_project = "" if kb == "theory" else str(project or "").strip()
        norm_rel = normalize_relative_path(relative_path)
        with self._lock:
            try:
                if kb == "primary" and eff_project:
                    self._conn.execute("BEGIN IMMEDIATE")
                    if archive_digest is None:
                        original = self._conn.execute(
                            "SELECT digest FROM review_documents WHERE project=? AND relative_path=? AND active=1",
                            (eff_project, norm_rel)).fetchone()
                        archive_digest = original["digest"] if original else ""
                    if archive_digest:
                        self._archive_review(eff_project, norm_rel, archive_digest)
                self.scan_epoch += 1
                for table in ("scan_page_cache", "scan_citations", "scan_evidence", "material_origins"):
                    self._conn.execute(
                        f"DELETE FROM {table} WHERE kb=? AND project=? AND relative_path=?",
                        (kb, eff_project, norm_rel),
                    )
                cur = self._conn.execute(
                    """
                    DELETE FROM doc_annotations
                    WHERE kb = ? AND project = ? AND relative_path = ?
                    """,
                    (kb, eff_project, norm_rel),
                )
                deleted = int(cur.rowcount or 0)
                if kb == "primary" and eff_project:
                    for table in ("review_documents", "cleaning_rules"):
                        self._conn.execute(
                            f"DELETE FROM {table} WHERE project=? AND relative_path=?",
                            (eff_project, norm_rel),
                        )
                    self._conn.execute(
                        """
                        DELETE FROM cleaning_proposals
                        WHERE project = ? AND relative_path = ?
                        """,
                        (eff_project, norm_rel),
                    )
                self._conn.commit()
                return deleted > 0
            except Exception:
                self._conn.rollback()
                raise

    def filter_matching_paths(
        self,
        *,
        kb: str,
        project: str | None = None,
        tag: str | None = None,
        read_status: str | None = None,
        clean_status: str | None = None,
    ) -> set[tuple[str, str]]:
        """Return set of (project, relative_path) matching annotation filters."""
        all_ann = self.list_annotations(kb=kb, project=project)
        matched: set[tuple[str, str]] = set()
        tag_lower = tag.lower().strip() if tag else None
        for key, ann in all_ann.items():
            if tag_lower:
                if not any(tag_lower in t.lower() for t in ann["tags"]):
                    continue
            if read_status and ann["read_status"] != read_status:
                continue
            if clean_status and ann["clean_status"] != clean_status:
                continue
            matched.add(key)
        return matched

    def cleaned_primary_keys(
        self, project: str | None = None
    ) -> set[tuple[str, str]]:
        """Return NFC-normalized (project, relative_path) keys for AI-cleaned or confirmed primary docs."""
        proj_filter = unicodedata.normalize("NFC", project.strip()) if project else None
        keys: set[tuple[str, str]] = set()
        with self._lock:
            ann_rows = self._conn.execute(
                """SELECT project, relative_path FROM doc_annotations
                   WHERE kb = 'primary' AND clean_status IN ('cleaned', 'verified')
                     AND (? IS NULL OR project = ?)""",
                (proj_filter, proj_filter),
            ).fetchall()
            for r in ann_rows:
                keys.add(
                    (
                        unicodedata.normalize("NFC", str(r["project"])),
                        normalize_relative_path(str(r["relative_path"])),
                    )
                )
            pub_rows = self._conn.execute(
                """SELECT project, relative_path FROM review_documents
                   WHERE active = 1 AND published_id != ''
                     AND (? IS NULL OR project = ?)""",
                (proj_filter, proj_filter),
            ).fetchall()
            for r in pub_rows:
                keys.add(
                    (
                        unicodedata.normalize("NFC", str(r["project"])),
                        normalize_relative_path(str(r["relative_path"])),
                    )
                )
            prop_rows = self._conn.execute(
                f"""SELECT DISTINCT d.project, d.relative_path
                   FROM cleaning_proposals p
                   JOIN review_documents d ON d.version = p.version AND d.active = 1
                   WHERE p.status = 'approved' AND NOT ({WITHDRAWN_EDIT})
                     AND (? IS NULL OR d.project = ?)""",
                (proj_filter, proj_filter),
            ).fetchall()
            for r in prop_rows:
                keys.add(
                    (
                        unicodedata.normalize("NFC", str(r["project"])),
                        normalize_relative_path(str(r["relative_path"])),
                    )
                )
        return keys

    # ------------------------------------------------------------------
    # Project-scoped review metadata
    # ------------------------------------------------------------------
    def archive_review_summary(self, project: str, path: str, event: dict) -> None:
        """Move a superseded summary into the same transaction as the edition switch."""
        with self._lock:
            row = self._conn.execute(
                """SELECT ai_summary, ai_summary_model, ai_summary_updated_at FROM doc_annotations
                   WHERE kb='primary' AND project=? AND relative_path=?""", (project, path)
            ).fetchone()
            if row and row["ai_summary"]:
                event["summary"] = {"text": row["ai_summary"], "model": row["ai_summary_model"],
                                    "at": row["ai_summary_updated_at"]}
                self._conn.execute(
                    """UPDATE doc_annotations SET ai_summary='',ai_summary_model='',ai_summary_updated_at='',updated_at=?
                       WHERE kb='primary' AND project=? AND relative_path=?""", (_utc_now(), project, path)
                )

    def list_cleaning_rules(self, project: str | None = None) -> list[dict[str, Any]]:
        if not project:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM cleaning_rules WHERE project=? ORDER BY id DESC", (project,)
            ).fetchall()
            return [dict(r) for r in rows]

    def list_cleaning_proposals(
        self,
        project: str | None = None,
        relative_path: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if not project:
            return []
        clauses.append("project = ?")
        params.append(project)
        if relative_path:
            clauses.append("relative_path = ?")
            params.append(normalize_relative_path(relative_path))
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM cleaning_proposals{where} ORDER BY id DESC",
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def cleaning_summary(self, project: str | None = None) -> dict[str, Any]:
        with self._lock:
            rule_cnt = self._conn.execute(
                "SELECT COUNT(*) FROM cleaning_rules WHERE (? IS NULL OR project=?)",
                (project or None, project)).fetchone()[0]
            totals = dict(self._conn.execute(
                f"""SELECT p.status, COUNT(*) FROM cleaning_proposals p
                   JOIN review_documents d ON d.version=p.version AND d.active=1
                   LEFT JOIN doc_annotations a ON a.kb='primary' AND a.project=d.project
                       AND a.relative_path=d.relative_path
                   WHERE NOT policy_path(d.relative_path) AND coalesce(a.material_kind,'') IN ('','interview')
                       AND NOT ({WITHDRAWN_EDIT}) AND (? IS NULL OR p.project=?) GROUP BY p.status""",
                (project or None, project)))
            pending_cnt = totals.get("pending", 0)
            approved_cnt = totals.get("approved", 0)
            ann_rows = self._conn.execute(
                """SELECT CASE WHEN policy_path(relative_path) THEN 'verified' ELSE clean_status END AS clean_status,
                          COUNT(*) AS cnt FROM doc_annotations WHERE kb='primary'
                       AND (material_kind IN ('','interview') OR policy_path(relative_path))
                       AND (? IS NULL OR project=?) GROUP BY 1""", (project or None, project)).fetchall()

            status_breakdown = {s: 0 for s in VALID_CLEAN_STATUSES}
            for r in ann_rows:
                st = str(r["clean_status"])
                if st in status_breakdown:
                    status_breakdown[st] = int(r["cnt"])

            return {
                "rule_count": rule_cnt,
                "pending_proposals": pending_cnt,
                "approved_proposals": approved_cnt,
                "status_breakdown": status_breakdown,
            }

    # ------------------------------------------------------------------
    # Optional LLM Analysis Reports
    # ------------------------------------------------------------------
    def _decode_ai_report(self, row: sqlite3.Row) -> dict[str, Any]:
        gaps = json.loads(row["gaps_json"] or "[]")
        return {
            "id": int(row["id"]),
            "report_type": str(row["report_type"]),
            "coverage": json.loads(row["coverage_json"] or "{}"),
            "kb": str(row["kb"]),
            "project": str(row["project"]),
            "sub_kb": str(row["sub_kb"]),
            "research_topic": str(row["research_topic"]),
            "model": str(row["model"]),
            "writing_advice": str(row["writing_advice"]),
            "gaps": [self._decode_gap(g) for g in gaps if isinstance(g, dict)],
            "created_at": str(row["created_at"]),
        }

    def save_ai_report(
        self,
        *,
        kb: str = "all",
        project: str = "",
        sub_kb: str = "",
        research_topic: str = "",
        model: str = "",
        writing_advice: str = "",
        gaps: list[dict[str, Any]] | None = None,
        report_type: str = "gap_and_advice",
        coverage: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock, self._conn:
            now = _utc_now()
            # One resumable checkpoint per exact scope, separate from successful reports.
            self._conn.execute(
                "DELETE FROM ai_reports WHERE report_type='gap_progress' AND kb=? AND project=? AND sub_kb=?",
                (kb, project, sub_kb),
            )
            cur = self._conn.execute(
                """
                INSERT INTO ai_reports(
                    report_type, kb, project, sub_kb, research_topic,
                    model, writing_advice, gaps_json, created_at, coverage_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report_type,
                    kb,
                    project,
                    sub_kb,
                    research_topic,
                    model,
                    writing_advice,
                    json.dumps(gaps or [], ensure_ascii=False),
                    now,
                    json.dumps(coverage or {}, ensure_ascii=False),
                ),
            )
            rid = int(cur.lastrowid)
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM ai_reports WHERE id = ?", (rid,)
            ).fetchone()
            assert row is not None
            return self._decode_ai_report(row)

    def list_project_reports(self, project: str) -> list[dict[str, Any]]:
        """Only this project's completed reports, without full-library results or checkpoints."""
        if not project or not project.strip():
            return []
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM ai_reports
                   WHERE kb='primary' AND project=? AND report_type!='gap_progress'
                   ORDER BY id DESC""", (project,),
            ).fetchall()
            return [self._decode_ai_report(row) for row in rows]

    def get_latest_ai_report(
        self, kb: str = "all", project: str = "", sub_kb: str = "", *, pending: bool = False,
    ) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM ai_reports
                WHERE kb = ? AND project = ? AND sub_kb = ? AND (report_type='gap_progress') = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (kb, project, sub_kb, int(pending)),
            ).fetchone()
            return self._decode_ai_report(row) if row else None
