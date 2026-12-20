"""Only authenticated ciphertext, random salts and opaque scope IDs reach disk."""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from paper_rag.evidence_store import check, encode
from paper_rag.feedback import InputProblem
from paper_rag.platform_utils import check_unlinked

from . import keys

CHANGED = "这份记录已变化。请刷新脱敏工作台后再操作。"
BAD = "口令不符或映射文件已损坏，未覆盖旧记录。请核对口令和原设备。"


def default_root():
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "PaperRAG-Privacy"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/PaperRAG-Privacy"
    return Path.home() / ".local/share/PaperRAG-Privacy"


def separate(folder, cfg):
    raw = folder.absolute()
    check_unlinked(raw, Path(raw.anchor))
    target = raw.resolve()
    roots = [
        cfg.primary_dir,
        cfg.theory_dir,
        cfg.model_cache_dir,
        cfg.index_dir,
        *cfg.mounted_primary_projects.values(),
    ]
    for p in roots:
        check(
            not target.is_relative_to(p.resolve()) and not p.resolve().is_relative_to(target),
            "隐私文件目录不能与资料库、挂载目录或索引重叠。",
        )
    if target.exists():
        check(target.is_dir(), "请检查本机私有文件夹。")
    return target


class Vault:
    def __init__(self, root, scope, cfg):
        self.root = separate(root, cfg)
        self.path = self.root / (scope + ".db")
        self.scope = scope

    def connect(self):
        for suffix in ("", "-journal", "-shm", "-wal"):
            file = check_unlinked(Path(str(self.path) + suffix))
            if file.exists():
                check(file.is_file() and file.stat().st_nlink == 1, BAD)
        conn = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=5)
        conn.execute("PRAGMA trusted_schema=OFF")
        return conn

    def mode(self):
        check_unlinked(self.path)
        if not self.path.exists():
            return None
        with closing(self.connect()) as db:
            row = db.execute("SELECT mode FROM sealed WHERE id=1").fetchone()
            check(row and row[0] in ("device", "password"), BAD)
            return row[0]

    def seal(self, key, revision, data):
        nonce = secrets.token_bytes(12)
        return nonce + AESGCM(key).encrypt(nonce, encode(data).encode(), self.aad(revision))

    def aad(self, revision):
        return f"PaperRAG/Private/1/{self.scope}/{revision}".encode()

    def create(self, mode, password, data):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        check_unlinked(self.root)
        if os.name != "nt":
            check(
                self.root.stat().st_uid == os.getuid() and not self.root.stat().st_mode & 0o077,
                "请将映射目录权限限制为仅当前账户可读写。",
            )
        key, wrapped = keys.unlock(mode, self.scope, password)
        encrypted = self.seal(key, 0, data)
        # Exclusive creation; never truncate a concurrent vault or recreate after an unlock failure.
        fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        try:
            with closing(self.connect()) as db, db:
                db.execute(
                    "CREATE TABLE sealed(id INTEGER PRIMARY KEY,mode TEXT,wrap BLOB,revision INTEGER,data BLOB)"
                )
                db.execute("INSERT INTO sealed VALUES(1,?,?,0,?)", (mode, wrapped, encrypted))
        except Exception:
            self.path.unlink(missing_ok=True)
            raise
        return key

    def key(self, mode, password):
        with closing(self.connect()) as db:
            stored, wrapped = db.execute("SELECT mode,wrap FROM sealed WHERE id=1").fetchone()
            check(stored == mode, BAD)
            return keys.unlock(mode, self.scope, password, wrapped)[0]

    def read(self, key):
        with closing(self.connect()) as db:
            rev, cipher = db.execute("SELECT revision,data FROM sealed WHERE id=1").fetchone()
        try:
            return rev, json.loads(AESGCM(key).decrypt(cipher[:12], cipher[12:], self.aad(rev)))
        except (InvalidTag, ValueError) as exc:
            raise InputProblem(BAD) from exc

    def save(self, key, rev, data):
        encrypted = self.seal(key, rev + 1, data)
        with closing(self.connect()) as db, db:
            check(
                db.execute(
                    "UPDATE sealed SET revision=?,data=? WHERE id=1 AND revision=?", (rev + 1, encrypted, rev)
                ).rowcount
                == 1,
                CHANGED,
            )
            # Opaque revision proofs permit invalidation while the board is locked.
            # They contain no document id, name, text, speaker, mapping or lookup key.
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='approved'").fetchone():
                from .render import views

                approved = {v["stamp"] for v in views(data).values() if v["complete"]}
                db.executemany(
                    "DELETE FROM approved WHERE stamp=?",
                    [(k,) for (k,) in db.execute("SELECT stamp FROM approved") if k not in approved],
                )
                db.execute("UPDATE approved SET revision=?", (rev + 1,))
        return rev + 1

    def register(self, rev, stamps):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            check(db.execute("SELECT revision FROM sealed WHERE id=1").fetchone() == (rev,), CHANGED)
            db.execute(
                "CREATE TABLE IF NOT EXISTS approved(stamp TEXT PRIMARY KEY, revision INTEGER NOT NULL)"
            )
            db.executemany("INSERT OR REPLACE INTO approved VALUES(?,?)", [(v, rev) for v in stamps])

    def valid_stamps(self):
        if not self.path.is_file():
            return set()
        with closing(self.connect()) as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='approved'"
            ).fetchone():
                return set()
            return {
                x for (x,) in db.execute("SELECT stamp FROM approved JOIN sealed USING(revision) WHERE id=1")
            }
