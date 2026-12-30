"""Project-scoped research records. Index row identifiers are never foreign keys."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import uuid
from datetime import UTC, datetime

from paper_rag.feedback import InputProblem

TABLES = (
    "evidence_spaces",
    "evidence_sources",
    "evidence_items",
    "evidence_topics",
    "evidence_uses",
    "evidence_conflicts",
)
NATURES = ("待分", "理论依据", "经验事实", "受访者陈述", "政策依据", "其他")
ROLES = ("待判", "支持", "反例", "限定", "背景")
EDITED = "记录已变化。请刷新后核对，原有记录未被覆盖。"
SCOPE = "项目或资料库已变化。请重新打开研究证据。"
MISSING = "未找到当前项目中的记录。请刷新后再试。"
SCHEMA = """
CREATE TABLE IF NOT EXISTS evidence_spaces (
 id TEXT PRIMARY KEY NOT NULL, project TEXT UNIQUE NOT NULL, binding TEXT NOT NULL,
 generation INTEGER NOT NULL DEFAULT 1, serial INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS evidence_sources (
 space_id TEXT NOT NULL REFERENCES evidence_spaces(id) ON DELETE CASCADE,
 id TEXT NOT NULL, kb TEXT NOT NULL CHECK (kb IN ('theory','primary')),
 relative_path TEXT NOT NULL,
 PRIMARY KEY(space_id,id), UNIQUE(space_id,kb,relative_path)
);
CREATE TABLE IF NOT EXISTS evidence_items (
 space_id TEXT NOT NULL, id TEXT NOT NULL, source_id TEXT NOT NULL,
 edition TEXT NOT NULL CHECK (edition IN ('text','pdf','snapshot','scan','original','confirmed')),
 source_rev TEXT NOT NULL, selector_json TEXT NOT NULL, anchor_key TEXT NOT NULL,
 exact TEXT NOT NULL, nature TEXT NOT NULL, themes_json TEXT NOT NULL, memo TEXT NOT NULL,
 title_snapshot TEXT NOT NULL, supersedes_id TEXT NOT NULL DEFAULT '',
 rev INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 PRIMARY KEY(space_id,id), UNIQUE(space_id,source_id,edition,source_rev,anchor_key),
 FOREIGN KEY(space_id,source_id) REFERENCES evidence_sources(space_id,id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS evidence_recent ON evidence_items(space_id,updated_at DESC,id DESC);
CREATE TABLE IF NOT EXISTS evidence_topics (
 space_id TEXT NOT NULL REFERENCES evidence_spaces(id) ON DELETE CASCADE,
 id TEXT NOT NULL, parent_id TEXT, title TEXT NOT NULL, memo TEXT NOT NULL,
 statement_rev INTEGER NOT NULL DEFAULT 1, rev INTEGER NOT NULL DEFAULT 1,
 PRIMARY KEY(space_id,id),
 FOREIGN KEY(space_id,parent_id) REFERENCES evidence_topics(space_id,id) DEFERRABLE INITIALLY DEFERRED
);
CREATE TABLE IF NOT EXISTS evidence_uses (
 space_id TEXT NOT NULL, topic_id TEXT NOT NULL, item_id TEXT NOT NULL, role TEXT NOT NULL,
 reason TEXT NOT NULL, checked_statement_rev INTEGER NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
 PRIMARY KEY(space_id,topic_id,item_id),
 FOREIGN KEY(space_id,topic_id) REFERENCES evidence_topics(space_id,id) ON DELETE CASCADE,
 FOREIGN KEY(space_id,item_id) REFERENCES evidence_items(space_id,id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS evidence_reverse ON evidence_uses(space_id,item_id);
CREATE TABLE IF NOT EXISTS evidence_conflicts (
 space_id TEXT NOT NULL, topic_id TEXT NOT NULL, left_id TEXT NOT NULL, right_id TEXT NOT NULL,
 note TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1, CHECK (left_id < right_id),
 PRIMARY KEY(space_id,topic_id,left_id,right_id),
 FOREIGN KEY(space_id,topic_id,left_id) REFERENCES evidence_uses(space_id,topic_id,item_id) ON DELETE CASCADE,
 FOREIGN KEY(space_id,topic_id,right_id) REFERENCES evidence_uses(space_id,topic_id,item_id) ON DELETE CASCADE
);
"""


def check(ok, message=EDITED):
    if not ok:
        raise InputProblem(message)


def string(value, limit=8000, *, required=False):
    check(
        isinstance(value, str)
        and len(value) <= limit
        and not re.search(r"[\0\ud800-\udfff]", value)
        and (not required or value.strip()),
        f"请检查输入内容，最多 {limit} 字。",
    )
    return value.strip()


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def binding(cfg, project):
    root = cfg.resolve_primary_projects().get(project) if project else cfg.theory_dir
    check(root and root.is_dir(), "项目目录暂不可用。请检查目录或重新连接硬盘。")
    st = root.stat()
    # A managed rename preserves the directory identity. Never transfer this value.
    return fingerprint(
        [project in cfg.mounted_primary_projects, st.st_dev, st.st_ino, getattr(st, "st_birthtime_ns", 0)]
    )


def _volume_uuid(root):
    """Darwin assigns st_dev at mount time. ATTR_VOL_UUID identifies the volume."""
    if sys.platform != "darwin":
        return None
    import ctypes
    import struct

    # <sys/attr.h>: ATTR_BIT_MAP_COUNT, ATTR_VOL_INFO | ATTR_VOL_UUID.
    attrs = struct.pack("=HHIIIII", 5, 0, 0, 0x80040000, 0, 0, 0)
    buf = ctypes.create_string_buffer(20)
    try:
        read = ctypes.CDLL(None).getattrlist
        read.argtypes = (ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_size_t, ctypes.c_ulong)
        if read(os.fsencode(root), attrs, buf, len(buf), 0) == 0:
            if struct.unpack_from("=I", buf)[0] == 20 and any(buf.raw[4:]):
                return buf.raw[4:].hex()
    except (AttributeError, OSError):
        pass
    return None


def space_binding(cfg, project):
    """On-disk evidence directory identity, separate from live connection guards."""
    root = cfg.resolve_primary_projects().get(project) if project else cfg.theory_dir
    check(root and root.is_dir(), "项目目录暂不可用。请检查目录或重新连接硬盘。")
    st = root.stat()
    volume = _volume_uuid(root)
    if not volume:
        return binding(cfg, project)
    return "v2-" + fingerprint([
        project in cfg.mounted_primary_projects, volume, st.st_ino,
        getattr(st, "st_birthtime_ns", None) or getattr(st, "st_birthtime", 0),
    ])


def historical_device(cfg, project, db, *, rel=None, expected_binding=None, matches=None):
    """Recover v1 metadata from a local sync receipt, never from a tool argument.

    Only the original managed directory on the Studio volume is eligible.
    Mounted media require their own identity or an explicit backup restore.
    """
    if project in cfg.mounted_primary_projects:
        return None
    from pathlib import Path

    from paper_rag.platform_utils import check_unlinked

    kb = "primary" if project else "theory"
    root = cfg.resolve_primary_projects().get(project) if project else cfg.theory_dir
    if not root or not _volume_uuid(root):
        return None
    st = root.stat()
    if st.st_dev != cfg.studio_db_path.stat().st_dev:
        return None
    sql = "SELECT relative_path, digest, identity FROM material_origins WHERE kb=? AND project=?"
    args = (kb, project)
    if rel is not None:
        sql += " AND relative_path=?"
        args += (rel,)
    # Match the old root identity *before* considering source files. A partial
    # resync may have replaced some receipts, possibly over multiple boots.
    sql += " AND identity NOT LIKE ?"
    args += (f"{st.st_dev}:%",)
    # The retained receipt is only a lead. Recheck the live directory, file
    # identity and digest below. No receipt is exported as part of a grant.
    sql += " UNION ALL " + sql.replace("FROM material_origins", "FROM research_v1_origins")
    for name, digest, identity in db.execute(sql, args + args):
        if not re.fullmatch(r"[0-9]{1,20}(:[0-9]{1,20}){3}", identity):
            continue
        old, directory, fdev, inode = map(int, identity.split(":"))
        if old == st.st_dev or directory != st.st_ino or old != fdev:
            continue
        if matches and not matches(old):
            continue
        if expected_binding is not None and expected_binding != fingerprint(
            [False, old, st.st_ino, getattr(st, "st_birthtime_ns", 0)]
        ):
            continue
        if Path(name).is_absolute() or any(p.startswith(".") for p in Path(name).parts):
            continue
        try:
            path = check_unlinked(root / name, root)
            if not path.is_file():
                continue
            with path.open("rb") as stream:
                current = os.fstat(stream.fileno())
                if (current.st_dev, current.st_ino) != (st.st_dev, inode):
                    continue
                if hashlib.file_digest(stream, "sha256").hexdigest() == digest:
                    return old
        except (InputProblem, OSError):
            continue
    return None


def matches_space(cfg, project, saved, db):
    if saved.startswith("v2-"):
        return saved == space_binding(cfg, project)
    if saved == binding(cfg, project):
        return True
    return historical_device(cfg, project, db, expected_binding=saved) is not None


def check_move(db, kb, project, old, new, folder=False, *, apply=False):
    """Move all analysis copies of a theory source, or just this primary project."""
    if old == new:
        return
    clause = "kb=?"
    args = [kb]
    if kb == "primary":
        clause += " AND space_id IN (SELECT id FROM evidence_spaces WHERE project=?)"
        args.append(project)
    if folder:
        old, new = old + "/", new + "/"
        clause += " AND substr(relative_path,1,?)=?"
        args.extend((len(old), old))
    else:
        clause += " AND relative_path=?"
        args.append(old)
    rows = db.execute(
        f"SELECT space_id,id,relative_path FROM evidence_sources WHERE {clause}", args
    ).fetchall()
    for sid, key, path in rows:
        dest = new + path[len(old) :]
        check(
            not db.execute(
                "SELECT 1 FROM evidence_sources WHERE space_id=? AND kb=? AND relative_path=?",
                (sid, kb, dest),
            ).fetchone(),
            "目标位置已有历史摘录。请先核对或换一个位置。",
        )
        if apply:
            db.execute(
                "UPDATE evidence_sources SET relative_path=? WHERE space_id=? AND id=?", (dest, sid, key)
            )
            db.execute("UPDATE evidence_spaces SET serial=serial+1 WHERE id=?", (sid,))


def classification(body):
    nature = body.get("nature", "待分")
    tags = body.get("themes", [])
    check(
        nature in NATURES and isinstance(tags, list) and len(tags) <= 32, "请核对材料性质，主题最多 32 个。"
    )
    return (
        nature,
        encode(list(dict.fromkeys(string(x, 64, required=True) for x in tags))),
        string(body.get("memo", "")),
    )


def validate_restore(db, cfg, projects, rehearsal):
    for sid, project, identity in db.execute("SELECT id,project,binding FROM evidence_spaces").fetchall():
        check(not identity and (not project or project in projects))
        if not rehearsal:
            db.execute("UPDATE evidence_spaces SET binding=? WHERE id=?", (space_binding(cfg, project), sid))
    check(
        not db.execute("""SELECT 1 FROM evidence_sources s JOIN evidence_spaces p ON p.id=s.space_id
                            WHERE s.kb='primary' AND p.project=''""").fetchone()
    )
    check(
        not db.execute("""SELECT 1 FROM evidence_topics t JOIN evidence_topics p
               ON p.space_id=t.space_id AND t.parent_id=p.id WHERE p.parent_id IS NOT NULL""").fetchone()
    )
    for row in db.execute("SELECT * FROM evidence_items"):
        sel = json.loads(row["selector_json"])
        check(
            isinstance(sel, dict)
            and sel["v"] == 1
            and all(type(sel[k]) is int and sel[k] >= 0 for k in ("unit", "start", "stop"))
            and sel["stop"] - sel["start"] == len(row["exact"])
            and 0 < len(row["exact"]) <= 16000
            and sel["suffix"].lower() in ("", ".ocr.md", ".oxr.md")
            and (row["edition"] == "scan") == bool(sel["suffix"])
            and all(
                isinstance(sel[k], str)
                for k in ("location", "prefix", "after", "segment_id", "review_version")
            )
            and len(sel["prefix"]) <= 32
            and len(sel["after"]) <= 32
            and (row["edition"] == "confirmed") == bool(sel["review_version"])
            and re.fullmatch("[0-9a-f]{64}", row["source_rev"])
            and re.fullmatch("[0-9a-f]{64}", sel["block_hash"])
            and row["anchor_key"] == fingerprint([sel["suffix"], sel["unit"], sel["start"], sel["stop"]])
        )
        classification(dict(nature=row["nature"], themes=json.loads(row["themes_json"]), memo=row["memo"]))
    for table in TABLES[:4]:
        for (key,) in db.execute(f"SELECT id FROM {table}"):
            check(re.fullmatch("[0-9a-f]{32}", key))
    for (role,) in db.execute("SELECT DISTINCT role FROM evidence_uses"):
        check(role in ROLES)


class Records:
    """Call within a StudioStore lock. All lookups, including nested ones, are scoped."""

    def __init__(self, db, cfg, body, *, create=False):
        self.db = db
        self.project = project = body.get("project")
        check(isinstance(project, str), SCOPE)
        if create:
            key = space_binding(cfg, project)
            db.execute(
                """INSERT INTO evidence_spaces(id,project,binding) VALUES(?,?,?)
                          ON CONFLICT(project) DO NOTHING""",
                (uuid.uuid4().hex, project, key),
            )
        row = db.execute("SELECT * FROM evidence_spaces WHERE project=?", (project,)).fetchone()
        check(row and matches_space(cfg, project, row["binding"], db),
              "无法确认项目目录身份。请检查原目录或使用备份迁移。")
        if create and row["binding"] != key:
            db.execute("UPDATE evidence_spaces SET binding=? WHERE id=? AND binding=?",
                       (key, row["id"], row["binding"]))
        self.sid, self.serial = row["id"], row["serial"]
        self.scope = dict(project=project, space_id=self.sid, generation=row["generation"])
        if not create:
            check(all(body.get(k) == v for k, v in self.scope.items()), SCOPE)

    def touch(self):
        self.db.execute("UPDATE evidence_spaces SET serial=serial+1 WHERE id=?", (self.sid,))

    def one(self, sql, *args):
        row = self.db.execute(sql, (self.sid, *args)).fetchone()
        check(row, MISSING)
        return dict(row)

    def rows(self, sql, *args):
        return [dict(r) for r in self.db.execute(sql, (self.sid, *args))]

    def topics(self):
        return self.rows("SELECT * FROM evidence_topics WHERE space_id=? ORDER BY rowid")

    def topic(self, body):
        title = string(body.get("title"), 200, required=True)
        memo = string(body.get("memo", ""))
        key = body.get("id")
        if key:
            check(
                self.db.execute(
                    """UPDATE evidence_topics SET statement_rev=statement_rev+(title<>?),
                  title=?,memo=?,rev=rev+1 WHERE space_id=? AND id=? AND rev=?""",
                    (title, title, memo, self.sid, key, body.get("rev")),
                ).rowcount
            )
        else:
            parent = body.get("parent_id") or None
            if parent:
                self.one(
                    "SELECT id FROM evidence_topics WHERE space_id=? AND id=? AND parent_id IS NULL", parent
                )
            key = uuid.uuid4().hex
            self.db.execute(
                "INSERT INTO evidence_topics(space_id,id,parent_id,title,memo) VALUES(?,?,?,?,?)",
                (self.sid, key, parent, title, memo),
            )
        return dict(id=key)

    def use(self, body):
        item, topic = body.get("item_id"), body.get("topic_id")
        role = body.get("role", "待判")
        reason = string(body.get("reason", ""))
        check(role in ROLES, "请选择有效的用途。")
        self.one("SELECT id FROM evidence_items WHERE space_id=? AND id=?", item)
        target = self.one("SELECT * FROM evidence_topics WHERE space_id=? AND id=?", topic)
        check(body.get("statement_rev") == target["statement_rev"], "论点已改变，请重新核对判断。")
        args = (role, reason, target["statement_rev"], self.sid, topic, item)
        if body.get("rev"):
            check(
                self.db.execute(
                    """UPDATE evidence_uses SET role=?,reason=?,checked_statement_rev=?,rev=rev+1
                   WHERE space_id=? AND topic_id=? AND item_id=? AND rev=?""",
                    (*args, body["rev"]),
                ).rowcount
            )
        else:
            self.db.execute(
                """INSERT INTO evidence_uses(role,reason,checked_statement_rev,space_id,topic_id,item_id)
                               VALUES(?,?,?,?,?,?)""",
                args,
            )
        return dict(id=item)

    def conflict(self, body):
        a, b = sorted([string(body.get(k), 40, required=True) for k in ("left_id", "right_id")])
        check(a != b, "请选两条不同的摘录。")
        note = string(body.get("note"), required=True)
        self.db.execute(
            """INSERT INTO evidence_conflicts(space_id,topic_id,left_id,right_id,note)
                           VALUES(?,?,?,?,?)""",
            (self.sid, body.get("topic_id"), a, b, note),
        )
        return dict(id=a)

    def save(self, source, body):
        sid = self.sid
        args = (sid, source["kb"], source["relative_path"])
        self.db.execute(
            """INSERT INTO evidence_sources(space_id,kb,relative_path,id) VALUES(?,?,?,?)
                           ON CONFLICT(space_id,kb,relative_path) DO NOTHING""",
            (*args, uuid.uuid4().hex),
        )
        origin = self.db.execute(
            "SELECT id FROM evidence_sources WHERE space_id=? AND kb=? AND relative_path=?", args
        ).fetchone()[0]
        fields = (sid, origin, source["edition"], source["source_rev"], source["anchor_key"])
        old = self.db.execute(
            """SELECT id FROM evidence_items WHERE space_id=? AND source_id=?
                         AND edition=? AND source_rev=? AND anchor_key=?""",
            fields,
        ).fetchone()
        if old:
            return dict(id=old[0], reused=True)
        prev = body.get("supersedes_id") or ""
        if prev:
            self.one("SELECT id FROM evidence_items WHERE space_id=? AND id=? AND source_id=?", prev, origin)
        key = uuid.uuid4().hex
        now = datetime.now(UTC).isoformat()
        self.db.execute(
            """INSERT INTO evidence_items(space_id,source_id,edition,source_rev,anchor_key,
                     id,selector_json,exact,title_snapshot,nature,themes_json,memo,supersedes_id,created_at,updated_at)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                *fields,
                key,
                encode(source["selector"]),
                source["exact"],
                source["title"],
                *classification(body),
                prev,
                now,
                now,
            ),
        )
        if body.get("topic_id"):
            self.use({**body, "item_id": key, "rev": 0})
        return dict(id=key, reused=False)

    def edit(self, body):
        check(
            self.db.execute(
                """UPDATE evidence_items SET nature=?,themes_json=?,memo=?,updated_at=?,rev=rev+1
                 WHERE space_id=? AND id=? AND rev=?""",
                (
                    *classification(body),
                    datetime.now(UTC).isoformat(),
                    self.sid,
                    body.get("id"),
                    body.get("rev"),
                ),
            ).rowcount
        )
        return dict(id=body["id"])

    def bind_proof(self, item, selector):
        check(
            self.db.execute(
                """UPDATE evidence_items SET selector_json=?,rev=rev+1
                  WHERE space_id=? AND id=? AND rev=?""",
                (encode(selector), self.sid, item["id"], item["rev"]),
            ).rowcount
        )
        return dict(id=item["id"])

    def remove(self, body, *, confirm=False):
        kind = body.get("kind")
        spec = {
            "item": ("evidence_items", ("id",)),
            "topic": ("evidence_topics", ("id",)),
            "use": ("evidence_uses", ("topic_id", "item_id")),
            "conflict": ("evidence_conflicts", ("topic_id", "left_id", "right_id")),
        }
        check(kind in spec)
        table, fields = spec[kind]
        sql = table + " WHERE space_id=? AND " + " AND ".join(f"{key}=?" for key in fields)
        args = tuple(body.get(k) for k in fields)
        row = self.one("SELECT * FROM " + sql, *args)
        check(row["rev"] == body.get("rev"))
        if kind == "topic":
            check(
                not self.rows("SELECT id FROM evidence_topics WHERE space_id=? AND parent_id=?", row["id"]),
                "请先处理该问题下的论点。",
            )
        clauses = dict(
            item=("item_id=?", "(left_id=? OR right_id=?)"),
            topic=("topic_id=?", "topic_id=?"),
            use=("topic_id=? AND item_id=?", "topic_id=? AND (left_id=? OR right_id=?)"),
        )
        uses, conflicts = 0, 1
        if kind in clauses:
            a, b = clauses[kind]
            uses = self.one("SELECT count(*) n FROM evidence_uses WHERE space_id=? AND " + a, *args)["n"]
            conflicts = self.one(
                "SELECT count(*) n FROM evidence_conflicts WHERE space_id=? AND " + b,
                *(args if kind == "topic" else (*args, args[-1])),
            )["n"]
        paper_uses = 0
        if kind == "item":
            paper_uses = self.one(
                """SELECT COUNT(DISTINCT coalesce(e.parent,e.id)) AS n FROM research_entries e
                   WHERE e.space_id=? AND
                   (EXISTS (SELECT 1 FROM json_each(e.payload,'$.linked') x WHERE json_extract(x.value,'$.id')=?)
                    OR EXISTS (SELECT 1 FROM json_each(e.payload,'$.evidence') x WHERE json_extract(x.value,'$.id')=?))""",
                row["id"], row["id"],
            )["n"]
        coding = self.one("SELECT count(*) n FROM qa_marks WHERE space_id=? AND item_id=?", row["id"])["n"] if kind == "item" else 0
        linked_cases = linked_notes = linked_process = linked_snapshots = linked_tasks = linked_arguments = linked_diagrams = linked_panels = 0
        if kind=="item":
            linked_cases = self.one("SELECT count(*) n FROM qa_case_links WHERE space_id=? AND item_id=?", row["id"])["n"]
            linked_notes = self.one("SELECT count(*) n FROM qa_note_items WHERE space_id=? AND item_id=?", row["id"])["n"]
            linked_process = self.one("SELECT count(*) n FROM qa_process_items WHERE space_id=? AND item_id=?", row["id"])["n"]
            linked_panels = self.one("""SELECT count(*) n FROM qa_panels p WHERE p.space_id=? AND EXISTS(
                       SELECT 1 FROM json_each(p.manifest,'$.items') x WHERE json_extract(x.value,'$.id')=?)""",row["id"])["n"]
            linked_diagrams = self.one("SELECT count(*) n FROM qa_diagram_items WHERE space_id=? AND item_id=?",row["id"])["n"]
            linked_arguments = self.one("SELECT count(*) n FROM qa_argument_items WHERE space_id=? AND item_id=?",row["id"])["n"]
            linked_tasks = self.one("SELECT count(*) n FROM qa_task_links WHERE space_id=? AND item_id=?", row["id"])["n"]
            linked_snapshots = self.one("SELECT count(*) n FROM qa_snapshot_items WHERE space_id=? AND item_id=?", row["id"])["n"]
        if confirm:
            self.db.execute("DELETE FROM " + sql, (self.sid, *args))
            if kind == "item":
                self.db.execute(
                    """DELETE FROM evidence_sources WHERE space_id=? AND id=? AND NOT EXISTS
                            (SELECT 1 FROM evidence_items WHERE space_id=? AND source_id=?)""",
                    (self.sid, row["source_id"], self.sid, row["source_id"]),
                )
        return dict(uses=uses, conflicts=conflicts, paper_uses=paper_uses, coding=coding, cases=linked_cases, notes=linked_notes,
                    process=linked_process, snapshots=linked_snapshots, tasks=linked_tasks, arguments=linked_arguments, diagrams=linked_diagrams, panels=linked_panels)

    def query(self, filters, *, offset=0, limit=50, ids=None, coding=False):
        sql = """ FROM evidence_items i JOIN evidence_sources s
                   ON i.space_id=s.space_id AND i.source_id=s.id WHERE i.space_id=?"""
        args = [self.sid]
        for name, col in (
            ("id", "i.id"),
            ("nature", "i.nature"),
            ("edition", "i.edition"),
            ("relative_path", "s.relative_path"),
            ("kb", "s.kb"),
        ):
            if filters.get(name):
                sql += f" AND {col}=?"
                args.append(filters[name])
        if ids is not None:
            sql += " AND i.id IN (SELECT value FROM json_each(?))"
            args.append(encode(ids))
        if filters.get("since"):
            since = string(filters["since"], 10)
            check(re.fullmatch(r"\d{4}-\d{2}-\d{2}", since), "请选择日期。")
            sql += " AND date(i.created_at,'localtime')>=?"
            args.append(since)
        if filters.get("theme"):
            sql += " AND EXISTS(SELECT 1 FROM json_each(i.themes_json) WHERE value=?)"
            args.append(filters["theme"])
        if filters.get("q"):
            sql += """ AND (instr(lower(i.exact||' '||i.memo||' '||i.title_snapshot||' '||i.themes_json),lower(?))
                OR EXISTS (SELECT 1 FROM evidence_uses r WHERE r.space_id=i.space_id AND r.item_id=i.id
                           AND instr(lower(r.reason),lower(?)))"""
            args.extend([string(filters["q"], 256)] * 2)
            if coding:
                sql += """ OR EXISTS (SELECT 1 FROM qa_marks m JOIN qa_codes c ON
                           m.space_id=c.space_id AND m.code_id=c.id WHERE m.space_id=i.space_id AND
                           m.item_id=i.id AND m.active=1 AND c.state IN ('draft','active')
                           AND instr(lower(m.memo),lower(?)))"""
                args.append(filters["q"])
            sql += ")"
        topic, role = filters.get("topic_id"), filters.get("role")
        if filters.get("unfiled"):
            sql += " AND NOT EXISTS (SELECT 1 FROM evidence_uses u WHERE u.space_id=i.space_id AND u.item_id=i.id)"
        if topic or role:
            sql += " AND EXISTS (SELECT 1 FROM evidence_uses u WHERE u.space_id=i.space_id AND u.item_id=i.id"
            if topic:
                sql += """ AND (u.topic_id=? OR u.topic_id IN
                         (SELECT id FROM evidence_topics WHERE space_id=i.space_id AND parent_id=?))"""
                args.extend([topic, topic])
            if role:
                sql += " AND u.role=?"
                args.append(role)
            sql += ")"
        if coding:
            from paper_rag.qualitative.service import filter_sql
            clause, params = filter_sql(self, filters)
            sql += clause
            args.extend(params)
        total, sources = self.db.execute("SELECT count(*),count(DISTINCT i.source_id)" + sql, args).fetchone()
        if limit is None:
            check(total <= 2000, "本次条目较多。请按问题或主题分批处理，每次最多 2000 条。")
            limit = total
        rows = [
            dict(r)
            for r in self.db.execute(
                "SELECT i.*,s.kb,s.relative_path"
                + sql
                + " ORDER BY i.updated_at DESC,i.id DESC LIMIT ? OFFSET ?",
                (*args, limit, offset),
            )
        ]
        found = {r["id"]: r for r in rows}
        for r in rows:
            r.update(
                uses=[],
                conflicts=[],
                themes=json.loads(r.pop("themes_json")),
                selector=json.loads(r.pop("selector_json")),
            )
        keys = encode(list(found))
        for use in self.rows(
            """SELECT u.*,t.title,t.parent_id,t.statement_rev FROM evidence_uses u
                    JOIN evidence_topics t ON u.space_id=t.space_id AND t.id=u.topic_id
                    WHERE u.space_id=? AND u.item_id IN (SELECT value FROM json_each(?)) ORDER BY u.rowid""",
            keys,
        ):
            use["pending"] = use["statement_rev"] != use["checked_statement_rev"]
            found[use["item_id"]]["uses"].append(use)
        for pair in self.rows(
            """SELECT * FROM evidence_conflicts WHERE space_id=? AND
                    (left_id IN (SELECT value FROM json_each(?)) OR right_id IN (SELECT value FROM json_each(?)))""",
            keys,
            keys,
        ):
            for k in (pair["left_id"], pair["right_id"]):
                if k in found:
                    found[k]["conflicts"].append(pair)
        return dict(items=rows, total=total, sources=sources, serial=self.serial)

    def item(self, key):
        check(isinstance(key, str) and key, MISSING)
        rows = self.query({"id": key})["items"]
        check(rows, MISSING)
        return rows[0]
