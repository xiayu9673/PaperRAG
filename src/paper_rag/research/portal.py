"""Ephemeral Studio authorizations. No credentials, paths or drafts in MCP configuration."""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
import sys
import threading
import time
from collections import Counter
from pathlib import Path

from paper_rag.evidence_store import Records, check, fingerprint, string
from paper_rag.feedback import InputProblem

from . import manuscript, reading
from .catalog import DENIED, Scope
from .ledger import Notebook
from .tools import Local
from .verification import draft_snapshot, lookup_unregistered_quote, verify


def upload(data):
    check(isinstance(data, dict) and set(data) == {"suffix", "data"}, "请重新选择要核对的稿件。")
    try:
        raw = base64.b64decode(data["data"], validate=True)
        return manuscript.parse(raw, data["suffix"]), hashlib.sha256(raw).hexdigest()
    except InputProblem:
        raise
    except Exception:
        raise InputProblem("未能读取稿件，请另存为常规 DOCX 或 UTF-8 Markdown 后重试。") from None


def manuscript_report(
    book,
    body,
    *,
    scope=None,
    include_unpublished_review: bool = False,
    draft_paths=None,
):
    active_scope = book.scope if book is not None else scope
    check(active_scope is not None, DENIED)
    doc, version = upload(body.get("document"))
    before, prior = upload(body["baseline"]) if body.get("baseline") else (None, None)
    comparison = manuscript.compare(doc, before)
    # Redact both versions before any review data leaves this request.
    masks = body.get("mask", [])
    check(isinstance(masks, list) and len(masks) <= 100, "每次最多检查 100 条敏感写法。")
    masks = sorted({string(x, 120, required=True) for x in masks}, key=len, reverse=True)

    def clean(text):
        for token in masks:
            text = text.replace(token, "〔已遮蔽〕")
        return text

    masked = [
        p["paragraph"]
        for p in doc["paragraphs"]
        if clean(p["text"]) != p["text"] or any(clean(n["content"]) != n["content"] for n in p["notes"])
    ]

    def safe(obj):
        if isinstance(obj, dict):
            return {
                k: (
                    safe(v)
                    if k
                    in (
                        "text",
                        "context",
                        "content",
                        "previous",
                        "quote",
                        "title",
                        "work",
                        "paragraph",
                        "location",
                        "speaker",
                        "note",
                        "notes",
                        "quotes",
                        "candidates",
                    )
                    else v
                )
                for k, v in obj.items()
            }
        if isinstance(obj, list):
            return [safe(v) for v in obj]
        return clean(obj) if isinstance(obj, str) else obj

    work = string(body.get("work", ""), 160)
    affected = []
    index = {}
    if book is not None:
        current = book.brief()
        check(not work or work in current["notebook"]["works"], DENIED)
        for row in current["entries"]:
            if row["decision"] in ("withdrawn", "rejected") or row.get("replaced_by"):
                continue
            if row["work"] and work and row["work"] != work:
                continue
            if row["issues"]:
                affected.append(
                    dict(
                        title=row["title"],
                        work=row["work"],
                        paragraph=row["paragraph"],
                        issues=row["issues"],
                    )
                )
            if row["decision"] == "accepted":
                for ref in row["references"]:
                    index.setdefault(ref["quote"], []).append((row["id"], ref))
    results = []
    for p in doc["paragraphs"]:
        for q in p["quotes"]:
            refs = index.get(q["quote"], [])
            item = dict(**q, paragraph=p["paragraph"], status="needs_source", verified=False, in_ledger=False)
            if len(refs) > 1:
                item["status"] = "ambiguous"
                item["in_ledger"] = True
            elif len(refs) == 1:
                entry, ref = refs[0]
                item["entry"] = entry
                item["in_ledger"] = True
                selector = {k: v for k, v in ref.items() if k != "role"}
                outcome = verify(active_scope.catalog(ref["kb"]), [selector])["results"][0]
                item["status"] = outcome["status"]
                # Matching a ledger quote is a lead, not proof of the Word attribution.
                item["source_match"] = outcome.get("verified", False)
                item["location"] = outcome.get("location", "")
            else:
                item.update(
                    lookup_unregistered_quote(
                        active_scope,
                        q["quote"],
                        include_unpublished_review=include_unpublished_review,
                        draft_paths=draft_paths,
                    )
                )
            results.append(item)
    changes = comparison.pop("changes")
    for item in changes:
        if item["paragraph"] in masked:
            item["manual"].append("含本机标记的敏感写法")
    return dict(
        version=fingerprint([version, prior, work, safe(changes), safe(results), safe(affected)]),
        document_version=version,
        baseline=prior,
        work=work,
        changes=safe(changes),
        quotes=safe(results),
        masked=masked,
        affected=safe(affected),
        quote_count=len(results),
        counts=dict(Counter(x["status"] for x in results)),
        note="引号提取、研究记录与知识库比对只供定位。请核对稿中标注、转述、语境与论证。",
        **comparison,
    )


def audit_local_manuscript(
    scope,
    file_path: str,
    *,
    baseline_file_path: str | None = None,
    book=None,
    work: str = "",
    mask: list[str] | None = None,
    include_unpublished_review: bool = False,
):
    """Read-only local DOCX/Markdown manuscript audit directly from disk paths."""
    def _load_local(raw_path: str) -> dict:
        p = Path(string(raw_path, 4096, required=True)).expanduser()
        check(p.is_file(), f"找不到待核对稿件：{p.name}")
        suffix = p.suffix.lower()
        check(suffix in (".docx", ".md"), "仅支持只读核对 .docx 或 .md 稿件。")
        raw = p.read_bytes()
        check(0 < len(raw) <= 16 * 1024**2, "请选择 16 MB 以内的 DOCX 或 Markdown 稿件。")
        return {"suffix": suffix, "data": base64.b64encode(raw).decode("ascii")}

    body = {
        "document": _load_local(file_path),
        "baseline": _load_local(baseline_file_path) if baseline_file_path else None,
        "work": work or "",
        "mask": list(mask or []),
    }
    report = manuscript_report(
        book,
        body,
        scope=scope,
        include_unpublished_review=include_unpublished_review,
        draft_paths=None,
    )
    scope.ensure()
    return report


class Session(Local):
    def __init__(self, book, write, report):
        super().__init__(book.scope)
        self.book, self.write, self.report = book, write, report

    def run(self, name, args):
        if name == "get_research_brief":
            data = self.book.brief(args["include_rejected"])
            entries = data.pop("entries")
            data["manuscript_version"] = self.report["version"] if self.report else None
            data["can_submit"] = self.write
            # The introduction is bounded too. Do not share long excerpts on resume.
            for e in entries:
                refs = e.pop("references")
                e["reference_count"] = len(refs)
                e["sources"] = [
                    {
                        k: v
                        for k, v in ref.items()
                        if k
                        in ("relative_path", "kb", "edition", "role", "revision", "segment_id", "page")
                    }
                    for ref in refs[:3]
                ]
                e["more_references"] = len(refs) > 3
                e["statement"] = e["statement"][:500]
            delivery = data.pop("last_read")
            data["recent"] = [dict(delivery_id=x["id"], last=x["locations"][-1]) for x in delivery[:3]]
            return reading.page(
                data, "entries", entries, args["max_bytes"], args["cursor"], self.book.book
            )
        if name == "save_research_entry":
            check(self.write, DENIED)
            return self.book.propose(
                args["kind"], args["data"], args["request_id"], args.get("supersedes")
            )
        if name == "verify_quotes":
            args.pop("project", None)
            return verify(
                self.s.catalog(args.pop("kb")),
                draft_paths=getattr(self.s, "draft_paths", {}),
                **args,
            )
        if name == "audit_manuscript_citations":
            check(
                self.report and self.report["version"] == args["version"],
                "请在工作台选择稿件并授予本次改稿核查权限。",
            )
            field = args["section"]
            check(field in ("changes", "quotes", "affected"), DENIED)
            info = {k: v for k, v in self.report.items() if k not in ("changes", "quotes", "affected")}
            return reading.page(
                info, field, self.report[field], args["max_bytes"], args["cursor"], self.book.book
            )
        data = super().run(name, args)
        if self.write:
            receipt = self.book.delivered(name, data)
            if receipt:
                data["delivery_id"] = receipt
        return data


class Portal:
    """Owned by one app instance; a library switch replaces this instance."""

    def __init__(self, engine, core, index):
        self.engine, self.core, self.index = engine, core, index
        self.db = engine.studio_store
        self.pending = {}
        self.active = {}
        self.reports = {}
        self.lock = threading.RLock()

    def _prune(self):
        now = time.monotonic()
        self.pending = {k: v for k, v in self.pending.items() if v[2] > now}
        self.active = {
            k: v for k, v in self.active.items() if not v.s.closed and min(v.s.idle, v.s.deadline) > now
        }
        self.reports = {k: v for k, v in self.reports.items() if v[0] > now}

    def bridge(self, body):
        token = body.get("session")
        check(isinstance(token, str) and re.fullmatch(r"[0-9a-f]{64}", token), DENIED)
        project = string(body.get("project"), 255, required=True)
        key = next((k for k, v in self.pending.items() if v[0] == token), None)
        if token not in self.active:
            if key is None:
                check(len(self.pending) < 32, DENIED)
                key = secrets.token_hex(6).upper()
                self.pending[key] = (token, project, time.monotonic() + 300, bool(body.get("readonly")))
            check(self.pending[key][1] == project, DENIED)
            return dict(
                authorized=False,
                connection=key,
                message="请在研究证据的论文研究中核对该连接，选择论文后授权。",
            )
        session = self.active[token]
        check(project == session.s.project, DENIED)
        name = body.get("tool")
        args = body.get("args")
        check(isinstance(args, dict) and isinstance(name, str) and name in session.tools, DENIED)
        import json

        return json.loads(session.tools[name](**args))

    def handle(self, action, body):
        from .tools import server

        with self.lock:
            self._prune()
            if action == "bridge":
                return self.bridge(body)
            with self.db._lock, self.db._conn:
                rec = Records(self.db._conn, self.engine.config, body)
                check(rec.project, DENIED)
                if action == "create":
                    return Notebook.create(rec, body)
                if action == "open":
                    books = rec.rows(
                        "SELECT id,title FROM research_notebooks WHERE space_id=? ORDER BY created DESC"
                    )
                    skill = Path(__file__).parents[1] / "skills" / "paper-rag-research" / "SKILL.md"
                    return dict(
                        books=books,
                        python=str(Path(sys.executable).absolute()),
                        skill=skill.read_text(encoding="utf8") if skill.is_file() else "",
                        pending=[
                            dict(id=k, readonly=x[3])
                            for k, x in self.pending.items()
                            if x[1] == rec.project
                        ],
                        active=[
                            v.book.book for v in self.active.values() if v.s.project == rec.project
                        ],
                        drafts=[
                            r[0]
                            for r in self.db._conn.execute(
                                "SELECT relative_path FROM review_documents WHERE project=? AND active=1 ORDER BY relative_path",
                                (rec.project,),
                            )
                        ],
                    )
            if action == "revoke":
                for token, v in list(self.active.items()):
                    if v.s.project == rec.project:
                        v.s.closed = True
                        del self.active[token]
                self.reports = {k: v for k, v in self.reports.items() if k[0] != rec.sid}
                return {"stopped": True}
            scope = Scope(self.engine, self.core, self.index, rec.project)
            book = Notebook(scope, rec.scope, body.get("book"))
            key = (rec.sid, book.book)
            if action == "brief":
                return book.brief(studio=True)
            if action == "decision":
                return book.decide(body)
            if action == "audit":
                report = manuscript_report(book, body, include_unpublished_review=False, draft_paths={})
                scope.ensure()
                while len(self.reports) >= 4:
                    self.reports.pop(next(iter(self.reports)))
                # Replacing a manuscript may not reuse consent for its predecessor.
                for session in self.active.values():
                    if session.book.book == book.book:
                        session.report = None
                self.reports[key] = (time.monotonic() + 1800, report)
                return report
            if action == "grant":
                check(body.get("confirmed") is True, DENIED)
                cid = body.get("connection")
                check(cid in self.pending, DENIED)
                token, project, _, readonly = self.pending[cid]
                check(project == scope.project, DENIED)
                draft = body.get("draft")
                if draft:
                    draft = string(draft, 1000, required=True)
                    scope.path("primary", draft)
                    scope.draft_paths = {draft: draft_snapshot(scope.catalog("primary"), draft)[0]}
                report = None
                if body.get("manuscript"):
                    check(
                        key in self.reports and self.reports[key][1]["version"] == body["manuscript"],
                        DENIED,
                    )
                    report = self.reports[key][1]
                write = body.get("submit") is True and not readonly
                session = Session(book, write, report)
                session.tools = {
                    t.name: t.fn
                    for t in server(
                        project, session, write=write, studio=True
                    )._tool_manager.list_tools()
                }
                for other, v in list(self.active.items()):
                    if v.s.project == project:
                        v.s.closed = True
                        del self.active[other]
                self.pending.pop(cid)
                self.active[token] = session
                return dict(authorized=True, book=book.book, submit=write)
            raise InputProblem(DENIED)
