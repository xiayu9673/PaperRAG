"""Physically isolated SQLite WAL + FTS5 (jieba) + Numpy hybrid vector store.

Each knowledge base (`theory.db` and `primary.db`) runs on its own SQLite WAL
database file, enabling lock-free concurrent reads across Antigravity, Claude
Desktop, and Claude Code, with automatic cross-process cache invalidation via
SQLite `PRAGMA data_version`.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import jieba
import numpy as np

from paper_rag.chunker import TextChunk
from paper_rag.config import RetrievalConfig
from paper_rag.embedder import EmbedderProtocol
from paper_rag.ranking import FOCUS_POOL, MAX_TERM_HITS, Focus

# Silence jieba startup logging so MCP stdio stays clean
jieba.setLogLevel(logging.ERROR)

logger = logging.getLogger("paper_rag.store")

SCHEMA_VERSION = "1"
TOKEN_KEEP_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]+")
HYPHEN_CODE_RE = re.compile(r"\b([A-Za-z]+)-(\d+)\b")


def normalize_nfc(text: str) -> str:
    """Normalize metadata keys and query filters to Unicode NFC."""
    return unicodedata.normalize("NFC", text) if text else ""


def _escape_like(value: str) -> str:
    """Escape SQLite LIKE wildcards (\\, %, _) for use with `ESCAPE '\\'`."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _resolve_preserving_leaf_case(path: Path) -> str:
    """Resolve parent symlinks while preserving the leaf segment's exact case across OSes."""
    if path.name:
        return str(path.parent.resolve() / path.name)
    return str(path.resolve())


def tokenize_for_fts(text: str) -> str:
    """Tokenize Chinese + English academic text cleanly for SQLite FTS5 BM25."""
    if not text:
        return ""
    tokens: list[str] = []
    # Preserve compact IDs like "A-03" as both "a03" and individual parts
    for m in HYPHEN_CODE_RE.finditer(text):
        tokens.append(f"{m.group(1)}{m.group(2)}".lower())

    for raw in jieba.cut_for_search(text):
        for piece in TOKEN_KEEP_RE.findall(raw):
            tok = piece.lower()
            if tok:
                tokens.append(tok)
    return " ".join(tokens)


def build_fts5_query(query: str, max_terms: int = 24) -> str:
    """Convert raw user query into a syntax-safe FTS5 OR query."""
    tokens = tokenize_for_fts(query).split()
    deduped: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        if tok not in seen:
            seen.add(tok)
            deduped.append(tok)
        if len(deduped) >= max_terms:
            break
    if not deduped:
        return ""
    escaped = ['"' + t.replace('"', '""') + '"' for t in deduped]
    return " OR ".join(escaped)


@dataclass
class SearchHit:
    kb: str
    chunk_id: int
    doc_id: int
    chunk_index: int
    title: str
    author: str
    source_path: str
    relative_path: str
    topic: str
    project: str
    sub_kb: str
    section: str
    location: str
    content: str
    score: float
    vector_score: float | None
    bm25_rank: int | None
    vector_rank: int | None
    rerank_score: float | None = None
    review_version: str = ""
    segment_id: str = ""
    review_stale: bool = False
    source_revision: str = ""


@dataclass
class _VectorCache:
    local_epoch: int
    data_version: int
    chunk_ids: np.ndarray  # int64 (N,)
    doc_ids: np.ndarray  # int64 (N,)
    topics: list[str]
    projects: list[str]
    sub_kbs: list[str]
    rel_paths: list[str]
    titles: list[str]
    matrix: np.ndarray  # float32 (N, D)


def reserve_candidates(ranked, top_k, lexical_rank):
    """Keep the original prefix. Offer weak searches up to 20 more, still within 50 per KB."""
    extra = max(0, min(20, 50 - top_k))
    if not extra:
        return []
    # Give a second look to strong keyword hits displaced by the dense leg.
    # Stable partition preserves the original order for semantic-only retrieval.
    tail = ranked[top_k:]
    return sorted(tail, key=lambda item: (lexical_rank(item) or float("inf")) > 20)[:extra]


class KnowledgeBaseStore:
    """Isolated SQLite WAL hybrid store for a single knowledge base."""

    def __init__(
        self,
        db_path: Path,
        kb_type: str,
        retrieval_cfg: RetrievalConfig | None = None,
    ) -> None:
        if kb_type not in {"theory", "primary"}:
            raise ValueError(f"kb_type must be 'theory' or 'primary', got {kb_type!r}")
        self.db_path = db_path
        self.kb_type = kb_type
        self.retrieval_cfg = retrieval_cfg or RetrievalConfig()
        self._lock = threading.RLock()
        self._local_epoch = 0
        self._cache: _VectorCache | None = None
        self._pdf_group_version: tuple[int, int] | None = None
        self._pdf_groups: list[list[int]] = []

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = self._open_connection()
        self._init_schema()

    def _open_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=10000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def close(self) -> None:
        with self._lock:
            self._cache = None
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS documents (
                    doc_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_path TEXT NOT NULL UNIQUE,
                    relative_path TEXT NOT NULL,
                    file_hash TEXT NOT NULL,
                    file_mtime REAL NOT NULL,
                    source_stamp TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    author TEXT NOT NULL DEFAULT '',
                    topic TEXT NOT NULL DEFAULT '',
                    project TEXT NOT NULL DEFAULT '',
                    sub_kb TEXT NOT NULL DEFAULT '',
                    page_count INTEGER NOT NULL DEFAULT 0,
                    chunk_count INTEGER NOT NULL DEFAULT 0,
                    warnings_json TEXT NOT NULL DEFAULT '[]',
                    indexed_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_documents_project ON documents(project);
                CREATE INDEX IF NOT EXISTS idx_documents_topic ON documents(topic);

                CREATE TABLE IF NOT EXISTS chunks (
                    chunk_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    doc_id INTEGER NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
                    chunk_index INTEGER NOT NULL,
                    content TEXT NOT NULL,
                    section TEXT NOT NULL DEFAULT '',
                    location TEXT NOT NULL DEFAULT '',
                    page_start INTEGER,
                    page_end INTEGER,
                    line_start INTEGER,
                    line_end INTEGER,
                    embedding BLOB NOT NULL,
                    UNIQUE(doc_id, chunk_index)
                );

                CREATE INDEX IF NOT EXISTS idx_chunks_doc_idx ON chunks(doc_id, chunk_index);

                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                    tokenized_content,
                    tokenize='unicode61'
                );
                """
            )
            self._conn.execute("BEGIN IMMEDIATE")
            self._migrate_schema()
            self._set_meta_if_absent("schema_version", SCHEMA_VERSION)
            self._set_meta_if_absent("kb_type", self.kb_type)
            self._conn.commit()

    def _migrate_schema(self) -> None:
        """Apply idempotent forward schema migrations for existing SQLite databases."""
        cols = {
            str(r["name"])
            for r in self._conn.execute("PRAGMA table_info(documents)").fetchall()
        }
        if "source_stamp" not in cols:
            self._conn.execute("ALTER TABLE documents ADD COLUMN source_stamp TEXT NOT NULL DEFAULT ''")
        if "sub_kb" not in cols:
            self._conn.execute(
                "ALTER TABLE documents ADD COLUMN sub_kb TEXT NOT NULL DEFAULT ''"
            )
            # Backfill sub_kb from relative_path for existing primary records
            if self.kb_type == "primary":
                rows = self._conn.execute(
                    "SELECT doc_id, relative_path FROM documents"
                ).fetchall()
                for r in rows:
                    rel = normalize_nfc(str(r["relative_path"]))
                    sub = rel.rsplit("/", 1)[0] if "/" in rel else ""
                    self._conn.execute(
                        "UPDATE documents SET sub_kb = ? WHERE doc_id = ?",
                        (sub, int(r["doc_id"])),
                    )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_documents_sub_kb ON documents(project, sub_kb)"
        )

    def _set_meta_if_absent(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)", (key, value)
        )

    def get_meta(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    @contextlib.contextmanager
    def _write_tx(self):
        """Run a SQLite write transaction with guaranteed rollback on any error."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self._conn
            self._conn.commit()
        except BaseException:
            if self._conn.in_transaction:
                self._conn.rollback()
            raise

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            with self._write_tx():
                self._conn.execute(
                    "INSERT INTO meta(key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, value),
                )

    def ensure_embedding_model(self, model_name: str, dim: int, force_reset: bool = False) -> bool:
        """Verify stored embedding model matches active model.

        Returns True if the database had to be reset due to model change.
        """
        with self._lock:
            stored_model = self.get_meta("embedding_model", "")
            stored_dim = self.get_meta("embedding_dim", "")
            if stored_model and (stored_model != model_name or stored_dim != str(dim)):
                if not force_reset:
                    raise RuntimeError(
                        f"Knowledge base '{self.kb_type}' was indexed with model "
                        f"{stored_model!r} (dim={stored_dim}), but current config uses "
                        f"{model_name!r} (dim={dim}). Run sync with force_reindex=True to rebuild."
                    )
                self.clear_all()
                self.set_meta("embedding_model", model_name)
                self.set_meta("embedding_dim", str(dim))
                return True

            self.set_meta("embedding_model", model_name)
            self.set_meta("embedding_dim", str(dim))
            return False

    def clear_all(self) -> None:
        with self._lock:
            with self._write_tx():
                self._conn.execute("DELETE FROM chunks_fts")
                self._conn.execute("DELETE FROM chunks")
                self._conn.execute("DELETE FROM documents")
            self._local_epoch += 1
            self._cache = None

    def indexed_source(self, source_path: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM documents WHERE source_path=?", (source_path,)).fetchone()
            return dict(row) if row else None

    def has_search_rows(self, doc_id: int, version: str) -> bool:
        """Verify the current document's chunk, full-text and vector rows together."""
        with self._lock:
            dim = int(self.get_meta("embedding_dim") or 0)
            row = self._conn.execute(
                """SELECT d.chunk_count, count(c.chunk_id), count(f.rowid),
                          sum(length(c.embedding) = ?)
                     FROM documents d LEFT JOIN chunks c ON c.doc_id=d.doc_id
                     LEFT JOIN chunks_fts f ON f.rowid=c.chunk_id
                    WHERE d.doc_id=? AND d.file_hash=? GROUP BY d.doc_id""",
                (dim * 4, doc_id, version),
            ).fetchone()
            return bool(dim > 0 and row and row[0] > 0 and row[0] == row[1] == row[2] == row[3])

    def get_indexed_documents(self, project: str | None = None) -> dict[str, dict[str, Any]]:
        """Return mapping source_path -> document record dict."""
        with self._lock:
            if project is not None:
                rows = self._conn.execute(
                    "SELECT * FROM documents WHERE project = ?",
                    (normalize_nfc(project),),
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM documents").fetchall()
            return {str(r["source_path"]): dict(r) for r in rows}

    def update_document_mtime(self, source_path: str, file_mtime: float, stamp: str) -> bool:
        """Lightweight update of stored `file_mtime` when content hash is unchanged."""
        with self._lock:
            with self._write_tx():
                cur = self._conn.execute(
                    "UPDATE documents SET file_mtime = ?, source_stamp = ? WHERE source_path = ?",
                    (float(file_mtime), stamp, source_path),
                )
                return cur.rowcount > 0

    @contextlib.contextmanager
    def relocate_primary(self, project, old_src, new_src, new_rel, before_stamp, after_stamp):
        """A folder change does not change text chunks, document IDs or embeddings."""
        with self._lock, self._write_tx():
            row = self._conn.execute(
                "SELECT source_stamp FROM documents WHERE source_path=? AND project=?",
                (old_src, project)).fetchone()
            if row:
                if self._conn.execute("SELECT 1 FROM documents WHERE source_path=?", (new_src,)).fetchone():
                    raise ValueError("目标位置仍有旧索引，请先同步再移动。")
                # Do not mark previously edited (unsynced) contents as current.
                stamp = after_stamp if row[0] == before_stamp else row[0]
                self._conn.execute(
                    "UPDATE documents SET relative_path=?,source_path=?,sub_kb=?,source_stamp=? "
                    "WHERE source_path=? AND project=?",
                    (new_rel, new_src, new_rel.rpartition("/")[0], stamp, old_src, project))
                self._local_epoch += 1
                self._cache = None
            yield bool(row and row[0] == before_stamp)

    def delete_document_by_source(self, source_path: str) -> bool:
        with self._lock:
            with self._write_tx():
                row = self._conn.execute(
                    "SELECT doc_id FROM documents WHERE source_path = ?", (source_path,)
                ).fetchone()
                if not row:
                    return False
                doc_id = int(row["doc_id"])
                self._conn.execute(
                    "DELETE FROM chunks_fts WHERE rowid IN (SELECT chunk_id FROM chunks WHERE doc_id = ?)",
                    (doc_id,),
                )
                self._conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
                self._conn.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))
            self._local_epoch += 1
            self._cache = None
            return True

    def rename_project_references(
        self,
        old_project: str,
        new_project: str,
        *,
        old_root: Path | None = None,
        new_root: Path | None = None,
    ) -> int:
        """Update `project` (and `source_path` prefix if moved) in `documents` without re-embedding."""
        old_proj = normalize_nfc(old_project)
        new_proj = normalize_nfc(new_project)
        old_prefix = _resolve_preserving_leaf_case(old_root) if old_root is not None else None
        new_prefix = _resolve_preserving_leaf_case(new_root) if new_root is not None else None
        with self._lock:
            with self._write_tx():
                rows = self._conn.execute(
                    "SELECT doc_id, source_path FROM documents WHERE project = ?",
                    (old_proj,),
                ).fetchall()
                for r in rows:
                    doc_id = int(r["doc_id"])
                    src = str(r["source_path"])
                    if old_prefix is not None and new_prefix is not None:
                        if src == old_prefix:
                            new_src = new_prefix
                        elif src.startswith(old_prefix + os.sep):
                            new_src = new_prefix + src[len(old_prefix) :]
                        else:
                            new_src = src
                        self._conn.execute(
                            "UPDATE documents SET project = ?, source_path = ? WHERE doc_id = ?",
                            (new_proj, new_src, doc_id),
                        )
                    else:
                        self._conn.execute(
                            "UPDATE documents SET project = ? WHERE doc_id = ?",
                            (new_proj, doc_id),
                        )
            self._local_epoch += 1
            self._cache = None
            return len(rows)

    def rename_sub_kb_references(
        self,
        old_sub_kb: str,
        new_sub_kb: str,
        *,
        project: str = "",
        old_root: Path | None = None,
        new_root: Path | None = None,
    ) -> int:
        """Update `sub_kb`, `relative_path`, `topic` (theory only), and `source_path` in `documents`."""
        norm_old = normalize_nfc((old_sub_kb or "").strip().strip("/"))
        norm_new = normalize_nfc((new_sub_kb or "").strip().strip("/"))
        norm_proj = normalize_nfc((project or "").strip())
        if not norm_old or not norm_new:
            return 0
        if norm_old == norm_new and old_root == new_root:
            return 0

        old_prefix = _resolve_preserving_leaf_case(old_root) if old_root is not None else None
        new_prefix = _resolve_preserving_leaf_case(new_root) if new_root is not None else None
        old_slash = f"{norm_old}/"
        old_slash_len = len(old_slash)

        def _replace_prefix(val: str) -> str:
            if val == norm_old:
                return norm_new
            if val.startswith(old_slash):
                return norm_new + val[len(norm_old) :]
            return val

        with self._lock:
            with self._write_tx():
                rows = self._conn.execute(
                    """
                    SELECT doc_id, sub_kb, relative_path, topic, source_path
                    FROM documents
                    WHERE project = ?
                      AND (sub_kb = ? OR substr(sub_kb, 1, ?) = ?)
                    """,
                    (norm_proj, norm_old, old_slash_len, old_slash),
                ).fetchall()
                for r in rows:
                    doc_id = int(r["doc_id"])
                    cur_sub = normalize_nfc(str(r["sub_kb"]))
                    cur_rel = normalize_nfc(str(r["relative_path"]))
                    cur_topic = normalize_nfc(str(r["topic"]))
                    cur_src = str(r["source_path"])

                    updated_sub = _replace_prefix(cur_sub)
                    updated_rel = _replace_prefix(cur_rel)
                    updated_topic = (
                        _replace_prefix(cur_topic)
                        if self.kb_type == "theory"
                        else cur_topic
                    )
                    if old_prefix is not None and new_prefix is not None:
                        if cur_src == old_prefix:
                            updated_src = new_prefix
                        elif cur_src.startswith(old_prefix + os.sep):
                            updated_src = new_prefix + cur_src[len(old_prefix) :]
                        else:
                            updated_src = cur_src
                    else:
                        updated_src = cur_src

                    self._conn.execute(
                        """
                        UPDATE documents
                        SET sub_kb = ?, relative_path = ?, topic = ?, source_path = ?
                        WHERE doc_id = ?
                        """,
                        (updated_sub, updated_rel, updated_topic, updated_src, doc_id),
                    )
            self._local_epoch += 1
            self._cache = None
            return len(rows)

    def delete_project_references(self, project: str) -> int:
        """Delete all documents, chunks, and FTS rows belonging to `project`."""
        norm_proj = normalize_nfc(project)
        with self._lock:
            with self._write_tx():
                row = self._conn.execute(
                    "SELECT COUNT(*) AS cnt FROM documents WHERE project = ?",
                    (norm_proj,),
                ).fetchone()
                cnt = int(row["cnt"]) if row else 0
                if cnt == 0:
                    return 0
                self._conn.execute(
                    """
                    DELETE FROM chunks_fts
                    WHERE rowid IN (
                        SELECT c.chunk_id
                        FROM chunks c
                        JOIN documents d ON c.doc_id = d.doc_id
                        WHERE d.project = ?
                    )
                    """,
                    (norm_proj,),
                )
                self._conn.execute(
                    "DELETE FROM chunks WHERE doc_id IN (SELECT doc_id FROM documents WHERE project = ?)",
                    (norm_proj,),
                )
                self._conn.execute("DELETE FROM documents WHERE project = ?", (norm_proj,))
            self._local_epoch += 1
            self._cache = None
            return cnt

    def upsert_document(
        self,
        *,
        source_path: str,
        relative_path: str,
        file_hash: str,
        file_mtime: float,
        source_stamp: str = "",
        title: str,
        author: str,
        topic: str,
        project: str,
        sub_kb: str = "",
        page_count: int,
        warnings: list[str],
        chunks: list[TextChunk],
        embeddings: np.ndarray,
    ) -> int:
        """Atomically replace a document's metadata, chunks, FTS index, and vectors."""
        if len(chunks) != int(embeddings.shape[0]):
            raise ValueError("chunks length must match embeddings row count")

        relative_path = normalize_nfc(relative_path)
        title = normalize_nfc(title)
        author = normalize_nfc(author)
        topic = normalize_nfc(topic)
        project = normalize_nfc(project)
        sub_kb = normalize_nfc(sub_kb)

        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            cur = self._conn.cursor()
            try:
                cur.execute("BEGIN IMMEDIATE")
                existing = cur.execute(
                    "SELECT doc_id FROM documents WHERE source_path = ?", (source_path,)
                ).fetchone()
                if existing:
                    old_doc_id = int(existing["doc_id"])
                    cur.execute(
                        "DELETE FROM chunks_fts WHERE rowid IN "
                        "(SELECT chunk_id FROM chunks WHERE doc_id = ?)",
                        (old_doc_id,),
                    )
                    cur.execute("DELETE FROM chunks WHERE doc_id = ?", (old_doc_id,))
                    cur.execute(
                        """
                        UPDATE documents
                        SET relative_path = ?, file_hash = ?, file_mtime = ?, source_stamp = ?,
                            title = ?, author = ?, topic = ?, project = ?, sub_kb = ?,
                            page_count = ?, chunk_count = ?, warnings_json = ?, indexed_at = ?
                        WHERE doc_id = ?
                        """,
                        (
                            relative_path,
                            file_hash,
                            file_mtime,
                            source_stamp,
                            title,
                            author,
                            topic,
                            project,
                            sub_kb,
                            page_count,
                            len(chunks),
                            json.dumps(warnings, ensure_ascii=False),
                            now_iso,
                            old_doc_id,
                        ),
                    )
                    doc_id = old_doc_id
                else:
                    cur.execute(
                        """
                        INSERT INTO documents(
                            source_path, relative_path, file_hash, file_mtime, source_stamp,
                            title, author, topic, project, sub_kb,
                            page_count, chunk_count, warnings_json, indexed_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            source_path,
                            relative_path,
                            file_hash,
                            file_mtime,
                            source_stamp,
                            title,
                            author,
                            topic,
                            project,
                            sub_kb,
                            page_count,
                            len(chunks),
                            json.dumps(warnings, ensure_ascii=False),
                            now_iso,
                        ),
                    )
                    doc_id = int(cur.lastrowid)

                for i, chunk in enumerate(chunks):
                    vec_bytes = np.asarray(embeddings[i], dtype=np.float32).tobytes()
                    cur.execute(
                        """
                        INSERT INTO chunks(
                            doc_id, chunk_index, content, section, location,
                            page_start, page_end, line_start, line_end, embedding
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            doc_id,
                            chunk.chunk_index,
                            chunk.content,
                            chunk.section,
                            chunk.location,
                            chunk.page_start,
                            chunk.page_end,
                            chunk.line_start,
                            chunk.line_end,
                            vec_bytes,
                        ),
                    )
                    chunk_id = int(cur.lastrowid)
                    tokenized = tokenize_for_fts(
                        f"{title} {chunk.section} {chunk.content}"
                    )
                    cur.execute(
                        "INSERT INTO chunks_fts(rowid, tokenized_content) VALUES (?, ?)",
                        (chunk_id, tokenized),
                    )

                self._conn.commit()
                self._local_epoch += 1
                self._cache = None
                return doc_id
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.rollback()
                raise

    def append_pdf_pages(self, studio, record, before, after, warnings, chunks, vectors, verify):
        """Commit page decisions, FTS and vectors together without renumbering native passages."""
        doc_id = record["doc_id"]
        scope = self.kb_type, record["project"], record["relative_path"]
        if len(chunks) != len(vectors):
            raise ValueError("补扫文字未能完整入库，请重试。")
        with self._lock, studio._lock:
            db = self._conn
            db.execute("ATTACH DATABASE ? AS page_studio", (str(studio.db_path),))
            try:
                with self._write_tx():
                    live = db.execute("SELECT * FROM documents WHERE doc_id=?", (doc_id,)).fetchone()
                    old = db.execute(
                        "SELECT page_ocr_json FROM page_studio.doc_annotations "
                        "WHERE kb=? AND project=? AND relative_path=?", scope,
                    ).fetchone()
                    if (not live or any(live[k] != record[k] for k in
                            ("file_hash", "source_path", "project", "relative_path", "chunk_count", "indexed_at"))
                            or (old[0] if old else "") != before):
                        raise ValueError("资料或核对记录已变化。请重新打开文件后再试。")
                    for index, (chunk, vector) in enumerate(zip(chunks, vectors, strict=True), live["chunk_count"]):
                        vec = np.asarray(vector, dtype=np.float32)
                        if vec.ndim != 1 or len(vec) != int(self.get_meta("embedding_dim")) or not np.isfinite(vec).all():
                            raise ValueError("补扫文字暂时无法入库，请检查本机检索模型。")
                        row = db.execute(
                            "INSERT INTO chunks(doc_id,chunk_index,content,section,location,page_start,page_end,embedding)"
                            " VALUES (?,?,?,?,?,?,?,?)",
                            (doc_id, index, chunk.content, chunk.section, chunk.location,
                             chunk.page_start, chunk.page_end, vec.tobytes()),
                        )
                        tokenized = tokenize_for_fts(f"{live['title']} {chunk.section} {chunk.content}")
                        db.execute("INSERT INTO chunks_fts(rowid,tokenized_content) VALUES(?,?)",
                                   (row.lastrowid, tokenized))
                    db.execute("UPDATE documents SET warnings_json=?,chunk_count=chunk_count+? WHERE doc_id=?",
                               (json.dumps(warnings, ensure_ascii=False), len(chunks), doc_id))
                    db.execute(
                        "INSERT INTO page_studio.doc_annotations(kb,project,relative_path,page_ocr_json,updated_at)"
                        " VALUES(?,?,?,?,?) ON CONFLICT(kb,project,relative_path) DO UPDATE SET"
                        " page_ocr_json=excluded.page_ocr_json,updated_at=excluded.updated_at",
                        (*scope, after, datetime.now(timezone.utc).isoformat()),
                    )
                    verify()
                if chunks:
                    self._cache = None
                    self._local_epoch += 1
            finally:
                db.execute("DETACH DATABASE page_studio")

    def _current_data_version(self) -> int:
        row = self._conn.execute("PRAGMA data_version").fetchone()
        return int(row[0]) if row else 0

    def _load_vector_cache(self) -> _VectorCache:
        data_version = self._current_data_version()
        if (
            self._cache is not None
            and self._cache.local_epoch == self._local_epoch
            and self._cache.data_version == data_version
        ):
            return self._cache

        rows = self._conn.execute(
            """
            SELECT c.chunk_id, c.doc_id, c.embedding,
                   d.topic, d.project, d.sub_kb, d.relative_path, d.title
            FROM chunks c
            JOIN documents d ON d.doc_id = c.doc_id
            ORDER BY c.chunk_id ASC
            """
        ).fetchall()

        if not rows:
            cache = _VectorCache(
                local_epoch=self._local_epoch,
                data_version=data_version,
                chunk_ids=np.zeros((0,), dtype=np.int64),
                doc_ids=np.zeros((0,), dtype=np.int64),
                topics=[],
                projects=[],
                sub_kbs=[],
                rel_paths=[],
                titles=[],
                matrix=np.zeros((0, 0), dtype=np.float32),
            )
            self._cache = cache
            return cache

        chunk_ids = np.array([int(r["chunk_id"]) for r in rows], dtype=np.int64)
        doc_ids = np.array([int(r["doc_id"]) for r in rows], dtype=np.int64)
        topics = [str(r["topic"]) for r in rows]
        projects = [str(r["project"]) for r in rows]
        sub_kbs = [str(r["sub_kb"]) for r in rows]
        rel_paths = [str(r["relative_path"]) for r in rows]
        titles = [str(r["title"]) for r in rows]
        vecs = [np.frombuffer(r["embedding"], dtype=np.float32) for r in rows]
        matrix = np.vstack(vecs).astype(np.float32, copy=False)

        cache = _VectorCache(
            local_epoch=self._local_epoch,
            data_version=data_version,
            chunk_ids=chunk_ids,
            doc_ids=doc_ids,
            topics=topics,
            projects=projects,
            sub_kbs=sub_kbs,
            rel_paths=rel_paths,
            titles=titles,
            matrix=matrix,
        )
        self._cache = cache
        return cache

    def _build_doc_filter_sql(
        self,
        *,
        project: str | None = None,
        topic: str | None = None,
        sub_kb: str | None = None,
        doc_filter: str | None = None,
        exclude_doc_filter: str | None = None,
        exact_phrase: str | None = None,
        allowed_doc_keys: set[tuple[str, str]] | None = None,
    ) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if project:
            clauses.append("d.project = ?")
            params.append(normalize_nfc(project))
        if topic:
            tl = normalize_nfc(topic).lower().strip("/")
            tl_slash = f"{tl}/"
            clauses.append("(LOWER(d.topic) = ? OR substr(LOWER(d.topic), 1, ?) = ?)")
            params.extend([tl, len(tl_slash), tl_slash])
        if sub_kb is not None and sub_kb != "":
            sl = normalize_nfc(sub_kb).lower().strip("/")
            sl_slash = f"{sl}/"
            clauses.append("(LOWER(d.sub_kb) = ? OR substr(LOWER(d.sub_kb), 1, ?) = ?)")
            params.extend([sl, len(sl_slash), sl_slash])
        if doc_filter:
            clauses.append(
                "(LOWER(d.relative_path) LIKE ? ESCAPE '\\' OR LOWER(d.title) LIKE ? ESCAPE '\\')"
            )
            needle = f"%{_escape_like(normalize_nfc(doc_filter).lower())}%"
            params.extend([needle, needle])
        if exclude_doc_filter:
            tokens = [t.strip() for t in re.split(r"[,，]", exclude_doc_filter) if t.strip()]
            for tok in tokens:
                clauses.append(
                    "NOT (LOWER(d.relative_path) LIKE ? ESCAPE '\\' OR LOWER(d.title) LIKE ? ESCAPE '\\')"
                )
                needle = f"%{_escape_like(normalize_nfc(tok).lower())}%"
                params.extend([needle, needle])
        if exact_phrase and exact_phrase.isascii():
            clauses.append("INSTR(LOWER(c.content), LOWER(?)) > 0")
            params.append(exact_phrase)
        if allowed_doc_keys is not None:
            if not allowed_doc_keys:
                clauses.append("1=0")
            else:
                norm_keys = sorted(
                    {(normalize_nfc(proj), normalize_nfc(rel)) for proj, rel in allowed_doc_keys}
                )
                clauses.append(
                    "(d.project, d.relative_path) IN ("
                    "SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]') "
                    "FROM json_each(?))"
                )
                params.append(
                    json.dumps(
                        [[proj, rel] for proj, rel in norm_keys],
                        ensure_ascii=False,
                    )
                )
        where_sql = (" AND ".join(clauses)) if clauses else "1=1"
        return where_sql, params

    def _matching_theory_pdfs(self) -> list[list[int]]:
        """Cache only IDs. Match complete native text with the same page and chunk boundaries."""
        version = (self._local_epoch, self._current_data_version())
        if self._pdf_group_version == version:
            return self._pdf_groups
        candidates: dict[tuple, list[int]] = {}
        for doc_id, pages, count, first in self._conn.execute(
            """SELECT d.doc_id,d.page_count,d.chunk_count,c.content
               FROM documents d JOIN chunks c ON c.doc_id=d.doc_id AND c.chunk_index=0
               WHERE d.page_count>0 AND d.chunk_count>0 AND d.warnings_json='[]'
                 AND lower(substr(d.relative_path,-4))='.pdf'"""
        ):
            key = (pages, count, hashlib.sha256(first.encode()).digest())
            candidates.setdefault(key, []).append(doc_id)

        groups = []
        for (pages, count, _), ids in candidates.items():
            if len(ids) < 2:
                continue
            by_text: dict[bytes, list[int]] = {}
            for doc_id in ids:
                digest = hashlib.sha256()
                through_page = 0
                chunks = self._conn.execute(
                    """SELECT chunk_index,content,section,location,page_start,page_end,line_start,line_end
                       FROM chunks WHERE doc_id=? ORDER BY chunk_index""", (doc_id,))
                n = 0
                for row in chunks:
                    start, end = row[4], row[5]
                    if (row[0] != n or not start or not end or start > through_page + 1
                            or not 1 <= start <= end <= pages):
                        break
                    digest.update(json.dumps(tuple(row), ensure_ascii=False).encode())
                    through_page = max(through_page, end)
                    n += 1
                # Sparse or partly scanned documents may share only their cover or running headers.
                if n == count and through_page == pages:
                    by_text.setdefault(digest.digest(), []).append(doc_id)
            groups.extend(group for group in by_text.values() if len(group) > 1)
        self._pdf_group_version = version
        self._pdf_groups = groups
        return groups

    def _redundant_theory_ids(self, query, where_sql, params):
        """Choose among eligible copies only. Scoped searches can still reach every original."""
        groups = self._matching_theory_pdfs()
        if not groups:
            return []
        ids = [doc_id for group in groups for doc_id in group]
        docs = {r["doc_id"]: r for r in self._conn.execute(
            f"""SELECT DISTINCT d.doc_id,d.relative_path,d.title FROM documents d
                JOIN chunks c ON c.doc_id=d.doc_id
                WHERE d.doc_id IN (SELECT value FROM json_each(?)) AND {where_sql}""",
            [json.dumps(ids), *params],
        )}
        phrase = query.strip().casefold()

        def priority(doc_id):
            title = docs[doc_id]["title"].casefold()
            return phrase not in title, -len(title), docs[doc_id]["relative_path"]

        hidden = []
        for group in groups:
            choices = sorted((doc_id for doc_id in group if doc_id in docs), key=priority)
            hidden.extend(choices[1:])
        return hidden

    def search(
        self,
        query: str,
        embedder: EmbedderProtocol | None = None,
        *,
        top_k: int = 6,
        project: str | None = None,
        topic: str | None = None,
        sub_kb: str | None = None,
        doc_filter: str | None = None,
        exclude_doc_filter: str | None = None,
        exact_phrase: str | None = None,
        allowed_doc_keys: set[tuple[str, str]] | None = None,
        mode: str = "hybrid",
        query_vec: np.ndarray | None = None,
        fusion_tokens: dict[int, str] | None = None,
        reserve: list[SearchHit] | None = None,
        focus: Focus | None = None,
    ) -> list[SearchHit]:
        """Run hybrid (Vector + BM25 RRF), semantic-only, or keyword-only search."""
        if mode not in {"hybrid", "semantic", "keyword"}:
            raise ValueError("mode must be one of 'hybrid', 'semantic', 'keyword'")

        top_k = max(1, min(int(top_k), 50))
        candidate_k = max(top_k * 5, 30)

        with self._lock:
            where_sql, where_params = self._build_doc_filter_sql(
                project=project,
                topic=topic,
                sub_kb=sub_kb,
                doc_filter=doc_filter,
                exclude_doc_filter=exclude_doc_filter,
                exact_phrase=exact_phrase,
                allowed_doc_keys=allowed_doc_keys,
            )
            redundant = []
            if self.kb_type == "theory":
                redundant = self._redundant_theory_ids(query, where_sql, where_params)
                if redundant:
                    where_sql += " AND d.doc_id NOT IN (SELECT value FROM json_each(?))"
                    where_params.append(json.dumps(redundant))

            # Determine eligible chunk IDs when exact_phrase or SQL filters apply
            py_exact_needle = (
                normalize_nfc(exact_phrase).casefold()
                if (exact_phrase and not exact_phrase.isascii())
                else None
            )
            eligible_ids: set[int] | None = None
            eligible_ids_json: str | None = None
            if (
                exact_phrase
                or project
                or topic
                or sub_kb
                or doc_filter
                or exclude_doc_filter
                or allowed_doc_keys is not None
            ):
                if py_exact_needle is not None:
                    id_rows = self._conn.execute(
                        f"""
                        SELECT c.chunk_id, c.content
                        FROM chunks c
                        JOIN documents d ON d.doc_id = c.doc_id
                        WHERE {where_sql}
                        """,
                        where_params,
                    ).fetchall()
                    eligible_ids = {
                        int(r["chunk_id"])
                        for r in id_rows
                        if py_exact_needle in normalize_nfc(str(r["content"])).casefold()
                    }
                else:
                    id_rows = self._conn.execute(
                        f"""
                        SELECT c.chunk_id
                        FROM chunks c
                        JOIN documents d ON d.doc_id = c.doc_id
                        WHERE {where_sql}
                        """,
                        where_params,
                    ).fetchall()
                    eligible_ids = {int(r["chunk_id"]) for r in id_rows}
                if not eligible_ids:
                    return []
                if py_exact_needle is not None:
                    eligible_ids_json = json.dumps(sorted(eligible_ids))

            vector_ranks: dict[int, tuple[int, float]] = {}
            bm25_ranks: dict[int, int] = {}

            # 1. Dense semantic leg
            if mode in {"hybrid", "semantic"} and query.strip() and (
                query_vec is not None or embedder is not None
            ):
                cache = self._load_vector_cache()
                if cache.matrix.shape[0] > 0:
                    q_vec = (
                        query_vec
                        if query_vec is not None
                        else embedder.embed_query(query)  # type: ignore[union-attr]
                    )
                    if q_vec.shape[0] != cache.matrix.shape[1]:
                        stored_model = self.get_meta("embedding_model", "")
                        msg = (
                            f"Knowledge base '{self.kb_type}' vector dimension mismatch: "
                            f"cached index dim={cache.matrix.shape[1]} "
                            f"(stored model={stored_model or 'unknown'}), "
                            f"query vector dim={q_vec.shape[0]}. "
                            "向量模型维度已变更，请使用 force_reindex=True 重新同步重建索引。"
                        )
                        logger.warning(msg)
                        if mode == "semantic":
                            raise RuntimeError(msg)
                    else:
                        if eligible_ids is not None:
                            mask = np.array(
                                [int(cid) in eligible_ids for cid in cache.chunk_ids],
                                dtype=bool,
                            )
                            sub_ids = cache.chunk_ids[mask]
                            sub_mat = cache.matrix[mask]
                        else:
                            sub_ids = cache.chunk_ids
                            sub_mat = cache.matrix

                        if sub_mat.shape[0] > 0:
                            sims = sub_mat @ q_vec
                            if redundant and eligible_ids is None:
                                # Keep the unfiltered matrix cached. Only focus needs a sliced copy.
                                mask = ~np.isin(cache.doc_ids, redundant)
                                sub_ids, sims = sub_ids[mask], sims[mask]
                                if focus is not None:
                                    sub_mat = sub_mat[mask]
                            if focus is not None:
                                if exact_phrase:
                                    return []
                                return self._collect_focus(focus, sub_ids, sub_mat, sims, where_sql, where_params)
                            k = min(candidate_k, sims.shape[0])
                            if k == sims.shape[0]:
                                top_indices = np.argsort(-sims)
                            else:
                                part = np.argpartition(-sims, k - 1)[:k]
                                top_indices = part[np.argsort(-sims[part])]

                            for rank, idx in enumerate(top_indices, start=1):
                                cid = int(sub_ids[int(idx)])
                                vector_ranks[cid] = (rank, float(sims[int(idx)]))

            # 2. Sparse BM25 lexical leg (SQLite FTS5 + jieba)
            if mode in {"hybrid", "keyword"} and query.strip():
                fts_query = build_fts5_query(query)
                if fts_query:
                    extra_sql = ""
                    extra_params: list[Any] = []
                    if eligible_ids_json is not None:
                        extra_sql = " AND c.chunk_id IN (SELECT value FROM json_each(?))"
                        extra_params.append(eligible_ids_json)
                    bm25_rows = self._conn.execute(
                        f"""
                        SELECT c.chunk_id, bm25(chunks_fts) AS bm25_score
                        FROM chunks_fts
                        JOIN chunks c ON c.chunk_id = chunks_fts.rowid
                        JOIN documents d ON d.doc_id = c.doc_id
                        WHERE chunks_fts MATCH ? AND {where_sql}{extra_sql}
                        ORDER BY bm25_score ASC
                        LIMIT ?
                        """,
                        [fts_query, *where_params, *extra_params, candidate_k],
                    ).fetchall()
                    for rank, row in enumerate(bm25_rows, start=1):
                        bm25_ranks[int(row["chunk_id"])] = rank

            # Exact-phrase / keyword fallback if query has no FTS hit (e.g. punctuation/raw substring)
            if not vector_ranks and not bm25_ranks and (exact_phrase or (mode == "keyword" and query.strip())):
                if eligible_ids_json is not None:
                    fb_rows = self._conn.execute(
                        """
                        SELECT c.chunk_id
                        FROM chunks c
                        WHERE c.chunk_id IN (SELECT value FROM json_each(?))
                        ORDER BY c.doc_id ASC, c.chunk_index ASC
                        LIMIT ?
                        """,
                        [eligible_ids_json, top_k],
                    ).fetchall()
                    for rank, row in enumerate(fb_rows, start=1):
                        bm25_ranks[int(row["chunk_id"])] = rank
                else:
                    needle = exact_phrase or query.strip()
                    if needle.isascii():
                        fb_rows = self._conn.execute(
                            f"""
                            SELECT c.chunk_id
                            FROM chunks c
                            JOIN documents d ON d.doc_id = c.doc_id
                            WHERE INSTR(LOWER(c.content), LOWER(?)) > 0 AND {where_sql}
                            ORDER BY c.doc_id ASC, c.chunk_index ASC
                            LIMIT ?
                            """,
                            [needle, *where_params, top_k],
                        ).fetchall()
                        for rank, row in enumerate(fb_rows, start=1):
                            bm25_ranks[int(row["chunk_id"])] = rank
                    else:
                        cf_needle = normalize_nfc(needle).casefold()
                        cand_rows = self._conn.execute(
                            f"""
                            SELECT c.chunk_id, c.content
                            FROM chunks c
                            JOIN documents d ON d.doc_id = c.doc_id
                            WHERE {where_sql}
                            ORDER BY c.doc_id ASC, c.chunk_index ASC
                            """,
                            where_params,
                        ).fetchall()
                        rank = 0
                        for row in cand_rows:
                            if cf_needle in normalize_nfc(str(row["content"])).casefold():
                                rank += 1
                                bm25_ranks[int(row["chunk_id"])] = rank
                                if rank >= top_k:
                                    break

            # 3. Fuse via Reciprocal Rank Fusion (RRF)
            all_ids = set(vector_ranks.keys()) | set(bm25_ranks.keys())
            if not all_ids:
                return []

            rrf_k = self.retrieval_cfg.rrf_k
            w_vec = self.retrieval_cfg.vector_weight if mode != "keyword" else 0.0
            w_bm25 = self.retrieval_cfg.bm25_weight if mode != "semantic" else 0.0

            scored: list[tuple[float, int]] = []
            for cid in all_ids:
                score = 0.0
                if cid in vector_ranks:
                    v_rank, _ = vector_ranks[cid]
                    score += w_vec / (rrf_k + v_rank)
                if cid in bm25_ranks:
                    b_rank = bm25_ranks[cid]
                    score += w_bm25 / (rrf_k + b_rank)
                scored.append((score, cid))

            scored.sort(key=lambda pair: (-pair[0], pair[1]))
            # Studio merges the two candidate pools before applying top_k.
            # Keep per-store IDs separate and preserve full vector precision.
            if fusion_tokens is not None and bm25_ranks:
                ids = list(bm25_ranks)
                fusion_tokens.update((int(r[0]), str(r[1])) for r in self._conn.execute(
                    "SELECT rowid, tokenized_content FROM chunks_fts WHERE rowid IN "
                    "(SELECT value FROM json_each(?))", (json.dumps(ids),)))
            top_pairs = scored if fusion_tokens is not None else scored[:top_k]
            if reserve is not None and fusion_tokens is None:
                top_pairs += reserve_candidates(scored, top_k, lambda pair: bm25_ranks.get(pair[1]))
            hits = self._read_hits(top_pairs, vector_ranks, bm25_ranks, precise=fusion_tokens is not None)
            if reserve is not None and fusion_tokens is None:
                reserve.extend(hits[top_k:])
                return hits[:top_k]
            return hits

    def _read_hits(self, top_pairs, vector_ranks, bm25_ranks, *, precise=False):
        if not top_pairs:
            return []
        top_ids = [cid for _, cid in top_pairs]

        placeholders = ",".join("?" for _ in top_ids)
        detail_rows = self._conn.execute(
            f"""
            SELECT c.chunk_id, c.doc_id, c.chunk_index, c.content, c.section, c.location,
                   d.title, d.author, d.source_path, d.relative_path, d.topic, d.project, d.sub_kb, d.file_hash
            FROM chunks c
            JOIN documents d ON d.doc_id = c.doc_id
            WHERE c.chunk_id IN ({placeholders})
            """,
            top_ids,
        ).fetchall()
        by_id = {int(r["chunk_id"]): r for r in detail_rows}

        hits: list[SearchHit] = []
        for rrf_score, cid in top_pairs:
            row = by_id.get(cid)
            if not row:
                continue
            v_info = vector_ranks.get(cid)
            hits.append(
                SearchHit(
                    kb=self.kb_type,
                    source_revision=str(row["file_hash"]),
                    chunk_id=cid,
                    doc_id=int(row["doc_id"]),
                    chunk_index=int(row["chunk_index"]),
                    title=str(row["title"]),
                    author=str(row["author"]),
                    source_path=str(row["source_path"]),
                    relative_path=str(row["relative_path"]),
                    topic=str(row["topic"]),
                    project=str(row["project"]),
                    sub_kb=str(row["sub_kb"]),
                    section=str(row["section"]),
                    location=str(row["location"]),
                    content=str(row["content"]),
                    score=round(rrf_score, 6),
                    vector_score=(v_info[1] if precise else round(v_info[1], 4)) if v_info else None,
                    vector_rank=v_info[0] if v_info else None,
                    bm25_rank=bm25_ranks.get(cid),
                )
            )
        return hits

    def _collect_focus(self, focus, sub_ids, matrix, sims, where_sql, params):
        # Every identifier must have passed the same document filters as the
        # full query. Never use the first 150 dense neighbors as a hard limit.
        groups = []
        if focus.terms:
            positions = {int(cid): i for i, cid in enumerate(sub_ids)}
            for word in focus.terms:
                rows = self._conn.execute(f'''
                    SELECT c.chunk_id FROM chunks_fts JOIN chunks c ON c.chunk_id=chunks_fts.rowid
                    JOIN documents d ON d.doc_id=c.doc_id
                    WHERE chunks_fts MATCH ? AND {where_sql} LIMIT {MAX_TERM_HITS + 1}
                ''', [f'"{word}"', *params]).fetchall()
                entries = [(float(sims[positions[r[0]]]), r[0]) for r in rows if r[0] in positions]
                groups.append((word, len(rows), sorted(entries, reverse=True)[:FOCUS_POOL] if len(rows) <= MAX_TERM_HITS else []))
        for i, vector in enumerate(focus.vectors):
            scores = matrix @ vector
            indices = np.argsort(-scores, kind="stable")[:FOCUS_POOL]
            groups.append((i, len(scores), [(float(scores[n]), int(sub_ids[n])) for n in indices]))
        candidates = {cid for _, _, group in groups for _, cid in group}
        # Scores are used only for ordering within each independent view.
        if not candidates:
            return []
        # Keep the similarity to the original question for display. Don't
        # present a fragment projection as a full-query match.
        original = {int(sub_ids[i]): (rank, float(sims[i]))
                    for rank, i in enumerate(np.argsort(-sims, kind="stable"), 1)
                    if int(sub_ids[i]) in candidates}
        cfg = self.retrieval_cfg
        pairs = [(cfg.vector_weight / (cfg.rrf_k + original[cid][0]), cid) for cid in sorted(candidates)]
        hits = self._read_hits(pairs, original, {})
        by_id = {h.chunk_id: h for h in hits}
        for key, count, group in groups:
            focus.collect(key, count, [(score, by_id[cid]) for score, cid in group if cid in by_id])
        return hits

    def get_chunk_context(self, doc_id: int, chunk_index: int, window: int = 2) -> dict[str, Any] | None:
        window = max(0, min(int(window), 10))
        lo = max(0, int(chunk_index) - window)
        hi = int(chunk_index) + window
        with self._lock:
            doc = self._conn.execute(
                "SELECT * FROM documents WHERE doc_id = ?", (doc_id,)
            ).fetchone()
            if not doc:
                return None
            rows = self._conn.execute(
                """
                SELECT chunk_id, chunk_index, content, section, location, page_start, page_end, line_start, line_end
                FROM chunks
                WHERE doc_id = ? AND chunk_index BETWEEN ? AND ?
                ORDER BY chunk_index ASC
                """,
                (doc_id, lo, hi),
            ).fetchall()
            return {
                "kb": self.kb_type,
                "doc_id": int(doc["doc_id"]),
                "title": str(doc["title"]),
                "author": str(doc["author"]),
                "source_path": str(doc["source_path"]),
                "relative_path": str(doc["relative_path"]),
                "topic": str(doc["topic"]),
                "project": str(doc["project"]),
                "total_chunks": int(doc["chunk_count"]),
                "target_chunk_index": int(chunk_index),
                "chunks": [
                    {
                        "chunk_id": int(r["chunk_id"]),
                        "chunk_index": int(r["chunk_index"]),
                        "section": str(r["section"]),
                        "location": str(r["location"]),
                        "is_target": int(r["chunk_index"]) == int(chunk_index),
                        **{col: r[col] for col in ("line_start", "line_end", "page_start", "page_end")},
                        "content": str(r["content"]),
                    }
                    for r in rows
                ],
            }

    def read_document_excerpt(
        self, doc_id: int, start_chunk: int = 0, limit: int = 10
    ) -> dict[str, Any] | None:
        start_chunk = max(0, int(start_chunk))
        limit = max(1, min(int(limit), 30))
        with self._lock:
            doc = self._conn.execute(
                "SELECT * FROM documents WHERE doc_id = ?", (doc_id,)
            ).fetchone()
            if not doc:
                return None
            rows = self._conn.execute(
                """
                SELECT chunk_id, chunk_index, content, section, location
                FROM chunks
                WHERE doc_id = ? AND chunk_index >= ?
                ORDER BY chunk_index ASC
                LIMIT ?
                """,
                (doc_id, start_chunk, limit),
            ).fetchall()
            total = int(doc["chunk_count"])
            next_start = start_chunk + len(rows) if (start_chunk + len(rows)) < total else None
            return {
                "kb": self.kb_type,
                "doc_id": int(doc["doc_id"]),
                "title": str(doc["title"]),
                "author": str(doc["author"]),
                "source_path": str(doc["source_path"]),
                "relative_path": str(doc["relative_path"]),
                "topic": str(doc["topic"]),
                "project": str(doc["project"]),
                "total_chunks": total,
                "start_chunk": start_chunk,
                "returned_chunks": len(rows),
                "next_start_chunk": next_start,
                "chunks": [
                    {
                        "chunk_id": int(r["chunk_id"]),
                        "chunk_index": int(r["chunk_index"]),
                        "section": str(r["section"]),
                        "location": str(r["location"]),
                        "content": str(r["content"]),
                    }
                    for r in rows
                ],
            }

    def list_documents(
        self,
        *,
        project: str | None = None,
        topic: str | None = None,
        sub_kb: str | None = None,
        keyword: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if project:
            clauses.append("project = ?")
            params.append(normalize_nfc(project))
        if topic:
            tl = normalize_nfc(topic).lower().strip("/")
            tl_slash = f"{tl}/"
            clauses.append("(LOWER(topic) = ? OR substr(LOWER(topic), 1, ?) = ?)")
            params.extend([tl, len(tl_slash), tl_slash])
        if sub_kb:
            sl = normalize_nfc(sub_kb).lower().strip("/")
            sl_slash = f"{sl}/"
            clauses.append("(LOWER(sub_kb) = ? OR substr(LOWER(sub_kb), 1, ?) = ?)")
            params.extend([sl, len(sl_slash), sl_slash])
        if keyword:
            clauses.append(
                "(LOWER(title) LIKE ? ESCAPE '\\' OR LOWER(relative_path) LIKE ? ESCAPE '\\' OR LOWER(author) LIKE ? ESCAPE '\\')"
            )
            needle = f"%{_escape_like(normalize_nfc(keyword).lower())}%"
            params.extend([needle, needle, needle])
        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""

        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT doc_id, title, author, source_path, relative_path,
                       topic, project, sub_kb, page_count, chunk_count, warnings_json, indexed_at
                FROM documents
                {where_sql}
                ORDER BY project ASC, sub_kb ASC, topic ASC, relative_path ASC
                """,
                params,
            ).fetchall()
            result: list[dict[str, Any]] = []
            for r in rows:
                warnings = json.loads(str(r["warnings_json"])) if r["warnings_json"] else []
                result.append(
                    {
                        "doc_id": int(r["doc_id"]),
                        "title": str(r["title"]),
                        "author": str(r["author"]),
                        "source_path": str(r["source_path"]),
                        "relative_path": str(r["relative_path"]),
                        "topic": str(r["topic"]),
                        "project": str(r["project"]),
                        "sub_kb": str(r["sub_kb"]),
                        "page_count": int(r["page_count"]),
                        "chunk_count": int(r["chunk_count"]),
                        "warnings": warnings,
                        "indexed_at": str(r["indexed_at"]),
                    }
                )
            return result

    def stats(self) -> dict[str, Any]:
        with self._lock:
            doc_cnt = int(
                self._conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
            )
            chunk_cnt = int(
                self._conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            )
            by_project_rows = self._conn.execute(
                """
                SELECT project, COUNT(*) AS doc_count, COALESCE(SUM(chunk_count), 0) AS chunk_count
                FROM documents
                GROUP BY project
                ORDER BY project ASC
                """
            ).fetchall()
            by_topic_rows = self._conn.execute(
                """
                SELECT topic, COUNT(*) AS doc_count, COALESCE(SUM(chunk_count), 0) AS chunk_count
                FROM documents
                GROUP BY topic
                ORDER BY topic ASC
                """
            ).fetchall()
            return {
                "kb": self.kb_type,
                "db_path": str(self.db_path),
                "embedding_model": self.get_meta("embedding_model", ""),
                "embedding_dim": self.get_meta("embedding_dim", ""),
                "document_count": doc_cnt,
                "chunk_count": chunk_cnt,
                "projects": [
                    {
                        "project": str(r["project"]),
                        "document_count": int(r["doc_count"]),
                        "chunk_count": int(r["chunk_count"]),
                    }
                    for r in by_project_rows
                    if str(r["project"])
                ],
                "topics": [
                    {
                        "topic": str(r["topic"]) or "(根目录)",
                        "document_count": int(r["doc_count"]),
                        "chunk_count": int(r["chunk_count"]),
                    }
                    for r in by_topic_rows
                ]
                if self.kb_type == "theory"
                else [],
            }
