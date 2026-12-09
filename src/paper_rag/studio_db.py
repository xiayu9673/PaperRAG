"""Permanent curation, gap-tracking, annotation, and cleaning-hook store (`studio.db`).

Kept physically separate from `theory.db` and `primary.db` so that rebuilding
vector indexes (`sync --force`) NEVER erases user gap checklists, sub-KB targets,
document annotations, or future primary-source cleaning audit records.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

VALID_READ_STATUSES = ("unread", "reading", "read", "core", "counterexample")
VALID_CLEAN_STATUSES = ("raw", "needs_review", "cleaned", "verified")
VALID_PRIORITIES = ("high", "medium", "low")
VALID_GAP_STATUSES = ("open", "done")
VALID_GAP_SOURCES = ("human", "ai")

THEORY_STARTER_SUBKBS = [
    ("01_核心理论", "核心理论框架、经典原著与奠基性文献", 0),
    ("02_议题综述", "近五年国内外直接相关研究综述与对话文献", 0),
    ("03_研究方法", "质性研究方法、案例研究与编码分析文献", 0),
    ("04_目标期刊范文", "目标 C 刊/核心期刊近两年高相关范文与文风锚点", 0),
]

PRIMARY_STARTER_SUBKBS = [
    ("01_访谈转录", "深度访谈逐字录音转录稿（原件只读保护）", 0),
    ("02_田野笔记", "参与式观察记录、田野日志与现场备忘", 0),
    ("03_政策与档案", "红头文件、会议纪要、统计台账与公开档案", 0),
    ("04_反例与冲突材料", "异质性个案、多方叙事分歧与竞争性解释材料", 0),
]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class StudioStore:
    """SQLite WAL store for visual workbench state and v2 cleaning extension hooks."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA busy_timeout=10000;")
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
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
                    priority TEXT NOT NULL DEFAULT 'medium',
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
                    ai_summary TEXT NOT NULL DEFAULT '',
                    ai_summary_model TEXT NOT NULL DEFAULT '',
                    ai_summary_updated_at TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (kb, project, relative_path)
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
                -- Reserved v2 Extension Tables: Primary Source Cleaning Workbench
                -- Non-destructive architecture: raw files remain permanently read-only;
                -- AI/human proposals and entity glossaries live cleanly here.
                -- ============================================================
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
            # Studio and MCP can open the same legacy database at the same time.
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                cols = {
                    str(r["name"])
                    for r in self._conn.execute("PRAGMA table_info(doc_annotations)").fetchall()
                }
                for col_name in ("title", "ai_summary", "ai_summary_model", "ai_summary_updated_at"):
                    if col_name not in cols:
                        self._conn.execute(
                            f"ALTER TABLE doc_annotations ADD COLUMN {col_name} TEXT NOT NULL DEFAULT ''"
                        )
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

    def rename_sub_kb_references(
        self, kb: str, old_sub_kb: str, new_sub_kb: str, project: str = ""
    ) -> None:
        """Keep settings, gaps, and doc annotations intact when a sub-KB folder is renamed."""
        with self._lock:
            now = _utc_now()
            self._conn.execute(
                """
                UPDATE OR REPLACE sub_kb_settings
                SET sub_kb = ?, updated_at = ?
                WHERE kb = ? AND project = ? AND sub_kb = ?
                """,
                (new_sub_kb, now, kb, project, old_sub_kb),
            )
            self._conn.execute(
                """
                UPDATE gap_items SET sub_kb = ?, updated_at = ?
                WHERE kb = ? AND project = ? AND sub_kb = ?
                """,
                (new_sub_kb, now, kb, project, old_sub_kb),
            )
            # Update relative_path prefixes in doc_annotations
            prefix = f"{old_sub_kb}/"
            rows = self._conn.execute(
                """
                SELECT relative_path FROM doc_annotations
                WHERE kb = ? AND project = ? AND relative_path LIKE ?
                """,
                (kb, project, f"{prefix}%"),
            ).fetchall()
            for r in rows:
                old_rel = str(r["relative_path"])
                new_rel = f"{new_sub_kb}/{old_rel[len(prefix):]}"
                self._conn.execute(
                    """
                    UPDATE OR REPLACE doc_annotations
                    SET relative_path = ?, updated_at = ?
                    WHERE kb = ? AND project = ? AND relative_path = ?
                    """,
                    (new_rel, now, kb, project, old_rel),
                )
            self._conn.commit()

    def rename_project_references(self, old_project: str, new_project: str) -> None:
        """Migrate sub-KB settings, gaps, annotations, and cleaning records to a renamed project."""
        with self._lock:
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
                UPDATE OR REPLACE doc_annotations
                SET project = ?, updated_at = ?
                WHERE kb = 'primary' AND project = ?
                """,
                (new_project, now, old_project),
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
        with self._lock:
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
                    CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
                    id DESC
                """,
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def add_gap(
        self,
        *,
        kb: str,
        title: str,
        project: str = "",
        sub_kb: str = "",
        note: str = "",
        priority: str = "medium",
        source: str = "human",
    ) -> dict[str, Any]:
        if kb not in {"theory", "primary"}:
            raise ValueError("kb must be 'theory' or 'primary'")
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("Gap title cannot be empty")
        prio = priority if priority in VALID_PRIORITIES else "medium"
        src = source if source in VALID_GAP_SOURCES else "human"
        now = _utc_now()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO gap_items(kb, project, sub_kb, title, note, priority, status, source, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?, ?)
                """,
                (kb, project, sub_kb, clean_title, note.strip(), prio, src, now, now),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM gap_items WHERE id = ?", (int(cur.lastrowid),)
            ).fetchone()
            return dict(row)

    def update_gap(
        self,
        gap_id: int,
        *,
        title: str | None = None,
        note: str | None = None,
        priority: str | None = None,
        status: str | None = None,
        sub_kb: str | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM gap_items WHERE id = ?", (gap_id,)).fetchone()
            if not row:
                return None
            new_title = title.strip() if title is not None else str(row["title"])
            new_note = note.strip() if note is not None else str(row["note"])
            new_prio = (
                priority
                if (priority in VALID_PRIORITIES)
                else str(row["priority"])
            )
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
                SET title = ?, note = ?, priority = ?, status = ?, sub_kb = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_title, new_note, new_prio, new_status, new_sub, now, gap_id),
            )
            self._conn.commit()
            updated = self._conn.execute(
                "SELECT * FROM gap_items WHERE id = ?", (gap_id,)
            ).fetchone()
            return dict(updated)

    def delete_gap(self, gap_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM gap_items WHERE id = ?", (gap_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Document Annotations (Year/Date, Author/Role, Tags, Status, Clean Status)
    # ------------------------------------------------------------------
    def _decode_annotation(self, row: sqlite3.Row) -> dict[str, Any]:
        keys = set(row.keys())
        return {
            "kb": str(row["kb"]),
            "project": str(row["project"]),
            "relative_path": str(row["relative_path"]),
            "title": str(row["title"]),
            "year_or_date": str(row["year_or_date"]),
            "author_or_role": str(row["author_or_role"]),
            "tags": json.loads(str(row["tags_json"])) if row["tags_json"] else [],
            "read_status": str(row["read_status"]),
            "clean_status": str(row["clean_status"]),
            "note": str(row["note"]),
            "ai_summary": str(row["ai_summary"]) if "ai_summary" in keys else "",
            "ai_summary_model": str(row["ai_summary_model"]) if "ai_summary_model" in keys else "",
            "ai_summary_updated_at": str(row["ai_summary_updated_at"]) if "ai_summary_updated_at" in keys else "",
            "updated_at": str(row["updated_at"]),
        }

    def get_annotation(
        self, kb: str, relative_path: str, project: str = ""
    ) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM doc_annotations
                WHERE kb = ? AND project = ? AND relative_path = ?
                """,
                (kb, project, relative_path),
            ).fetchone()
            if not row:
                return {
                    "kb": kb,
                    "project": project,
                    "relative_path": relative_path,
                    "title": "",
                    "year_or_date": "",
                    "author_or_role": "",
                    "tags": [],
                    "read_status": "unread",
                    "clean_status": "raw",
                    "note": "",
                    "ai_summary": "",
                    "ai_summary_model": "",
                    "ai_summary_updated_at": "",
                    "updated_at": "",
                }
            return self._decode_annotation(row)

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
        ai_summary: str | None = None,
        ai_summary_model: str | None = None,
        ai_summary_updated_at: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            cur_val = self.get_annotation(kb, relative_path, project)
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
                    ts = str(t).strip()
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
            new_note = note if note is not None else cur_val["note"]
            new_ai_summary = ai_summary if ai_summary is not None else cur_val["ai_summary"]
            new_ai_model = (
                ai_summary_model if ai_summary_model is not None else cur_val["ai_summary_model"]
            )
            new_ai_updated = (
                ai_summary_updated_at
                if ai_summary_updated_at is not None
                else cur_val["ai_summary_updated_at"]
            )
            now = _utc_now()
            self._conn.execute(
                """
                INSERT INTO doc_annotations(
                    kb, project, relative_path, title, year_or_date, author_or_role,
                    tags_json, read_status, clean_status, note,
                    ai_summary, ai_summary_model, ai_summary_updated_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(kb, project, relative_path) DO UPDATE SET
                    title = excluded.title,
                    year_or_date = excluded.year_or_date,
                    author_or_role = excluded.author_or_role,
                    tags_json = excluded.tags_json,
                    read_status = excluded.read_status,
                    clean_status = excluded.clean_status,
                    note = excluded.note,
                    ai_summary = excluded.ai_summary,
                    ai_summary_model = excluded.ai_summary_model,
                    ai_summary_updated_at = excluded.ai_summary_updated_at,
                    updated_at = excluded.updated_at
                """,
                (
                    kb,
                    project,
                    relative_path,
                    new_title,
                    new_year,
                    new_author,
                    json.dumps(clean_tags, ensure_ascii=False),
                    new_read,
                    new_clean,
                    new_note,
                    new_ai_summary,
                    new_ai_model,
                    new_ai_updated,
                    now,
                ),
            )
            self._conn.commit()
            return self.get_annotation(kb, relative_path, project)

    def move_annotation(
        self, kb: str, project: str, old_rel: str, new_rel: str
    ) -> None:
        with self._lock:
            now = _utc_now()
            self._conn.execute(
                """
                UPDATE OR REPLACE doc_annotations
                SET relative_path = ?, updated_at = ?
                WHERE kb = ? AND project = ? AND relative_path = ?
                """,
                (new_rel, now, kb, project, old_rel),
            )
            self._conn.execute(
                """
                UPDATE cleaning_proposals
                SET relative_path = ?
                WHERE project = ? AND relative_path = ?
                """,
                (new_rel, project, old_rel),
            )
            self._conn.commit()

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

    # ------------------------------------------------------------------
    # Reserved v2 Cleaning Hook Accessors
    # ------------------------------------------------------------------
    def list_cleaning_rules(self, project: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if project:
                rows = self._conn.execute(
                    "SELECT * FROM cleaning_rules WHERE project = ? ORDER BY id DESC",
                    (project,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM cleaning_rules ORDER BY project, id DESC"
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
        if project:
            clauses.append("project = ?")
            params.append(project)
        if relative_path:
            clauses.append("relative_path = ?")
            params.append(relative_path)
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
            if project:
                rule_cnt = int(
                    self._conn.execute(
                        "SELECT COUNT(*) FROM cleaning_rules WHERE project = ?", (project,)
                    ).fetchone()[0]
                )
                pending_cnt = int(
                    self._conn.execute(
                        "SELECT COUNT(*) FROM cleaning_proposals WHERE project = ? AND status = 'pending'",
                        (project,),
                    ).fetchone()[0]
                )
                approved_cnt = int(
                    self._conn.execute(
                        "SELECT COUNT(*) FROM cleaning_proposals WHERE project = ? AND status = 'approved'",
                        (project,),
                    ).fetchone()[0]
                )
                ann_rows = self._conn.execute(
                    "SELECT clean_status, COUNT(*) AS cnt FROM doc_annotations WHERE kb = 'primary' AND project = ? GROUP BY clean_status",
                    (project,),
                ).fetchall()
            else:
                rule_cnt = int(self._conn.execute("SELECT COUNT(*) FROM cleaning_rules").fetchone()[0])
                pending_cnt = int(
                    self._conn.execute(
                        "SELECT COUNT(*) FROM cleaning_proposals WHERE status = 'pending'"
                    ).fetchone()[0]
                )
                approved_cnt = int(
                    self._conn.execute(
                        "SELECT COUNT(*) FROM cleaning_proposals WHERE status = 'approved'"
                    ).fetchone()[0]
                )
                ann_rows = self._conn.execute(
                    "SELECT clean_status, COUNT(*) AS cnt FROM doc_annotations WHERE kb = 'primary' GROUP BY clean_status"
                ).fetchall()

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
        return {
            "id": int(row["id"]),
            "report_type": str(row["report_type"]),
            "kb": str(row["kb"]),
            "project": str(row["project"]),
            "sub_kb": str(row["sub_kb"]),
            "research_topic": str(row["research_topic"]),
            "model": str(row["model"]),
            "writing_advice": str(row["writing_advice"]),
            "gaps": json.loads(str(row["gaps_json"])) if row["gaps_json"] else [],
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
    ) -> dict[str, Any]:
        with self._lock:
            now = _utc_now()
            cur = self._conn.execute(
                """
                INSERT INTO ai_reports(
                    report_type, kb, project, sub_kb, research_topic,
                    model, writing_advice, gaps_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                ),
            )
            rid = int(cur.lastrowid)
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM ai_reports WHERE id = ?", (rid,)
            ).fetchone()
            assert row is not None
            return self._decode_ai_report(row)

    def get_latest_ai_report(
        self, kb: str = "all", project: str = "", sub_kb: str = ""
    ) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM ai_reports
                WHERE kb = ? AND project = ? AND sub_kb = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (kb, project, sub_kb),
            ).fetchone()
            return self._decode_ai_report(row) if row else None
