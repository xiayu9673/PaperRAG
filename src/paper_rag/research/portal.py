"""Ephemeral Studio authorizations. No credentials, paths or drafts in MCP configuration."""

from __future__ import annotations

import base64
import hashlib
import os
import re
import secrets
import sys
import threading
import time
from collections import Counter
from pathlib import Path

from paper_rag.evidence_store import Records, check, fingerprint, string
from paper_rag.feedback import InputProblem
from paper_rag.recognition_guard import identity

from . import manuscript, reading, revision, argument
from .catalog import DENIED, Scope
from .ledger import Notebook
from .quote_priority import classify, quote_summary, select_quotes
from .tools import Local
from . import anchors, importing, paper_links, collaboration as collab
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


def _audit_entries(brief):
    # Notes for a future assistant must not participate in a manuscript decision.
    return [row for row in brief["entries"]
            if row["kind"] not in ("checkpoint", "entity_rule")
            and row["decision"] not in ("withdrawn", "rejected") and not row.get("replaced_by")]


def _decisions(entries):
    # An already granted report is a snapshot, not a durable proof.
    return fingerprint([[e["id"], e["decision_id"], e["state"], e["issues"]] for e in entries])


def _validate_report(book, report, snapshot, *, brief=None):
    if brief is None:
        brief = book.brief(internal=True)
    check(report.get("decision_version") == fingerprint([_decisions(_audit_entries(brief)),paper_links.anchor_version(book)]),
          "研究依据或决定有变化，请在工作台重新核稿并授权新结果。")
    if snapshot is not None:
        snapshot.validate(book.scope)


def manuscript_report(
    book,
    body,
    *,
    scope=None,
    include_unpublished_review: bool = False,
    draft_paths=None,
    snapshot=None,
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

    # Apply both a copied Markdown token and its visible prose form.
    # An isolated note marker never turns into an empty masking pattern.
    masks = sorted(set(masks) | {bare for token in masks if (bare := anchors._MARK.sub("", token).strip())}, key=len, reverse=True)

    def clean(text):
        if not masks or not text:
            return text
        # Join adjacent masks including partial overlaps. A footnote in the
        # middle of a name must not expose it in a rendered Markdown view.
        hidden = bytearray(len(text))
        def mask_visible(value, offsets=None):
            for token in masks:
                start = value.find(token)
                while start >= 0:
                    end = start + len(token)
                    left, right = (start, end) if offsets is None else (offsets[start], offsets[end-1]+1)
                    hidden[left:right] = b"\x01" * (right-left)
                    start = value.find(token, start+1)
        mask_visible(text)
        if "[^" in text:
            offsets = []
            at = 0
            for marker in anchors._MARK.finditer(text):
                offsets.extend(range(at,marker.start()))
                at = marker.end()
            offsets.extend(range(at,len(text)))
            mask_visible("".join(text[i] for i in offsets), offsets)
        if not any(hidden):
            return text
        out, pos = [], 0
        for match in re.finditer(b"\x01+", hidden):
            out.extend((text[pos:match.start()], "〔已遮蔽〕"))
            pos = match.end()
        return "".join(out) + text[pos:]

    masked = [
        p["paragraph"]
        for p in doc["paragraphs"]
        if clean(p["text"]) != p["text"] or any(clean(n["content"]) != n["content"] for n in p["notes"])
    ]

    def safe(obj):
        if isinstance(obj, dict):
            # Include source paths, nested metadata, candidate rows and future fields.
            return {k: safe(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [safe(v) for v in obj]
        return clean(obj) if isinstance(obj, str) else obj

    work = string(body.get("work", ""), 160)
    affected = []
    index = {}
    bindings = []
    local_positions = {}
    unbound = 0
    decisions = None
    if book is not None:
        current = book.brief(internal=True)
        check(not work or work in current["notebook"]["works"], DENIED)
        entries = _audit_entries(current)
        decisions = fingerprint([_decisions(entries),paper_links.anchor_version(book)])
        linked,explicit=paper_links.review(book,doc,before,entries,work,version,prior,local_positions=local_positions)
        bindings = linked + anchors.audit(doc,before,[e for e in entries if e["id"] not in explicit],work=work)
        locations = {}
        for link in bindings:
            locations.setdefault(link["entry"], []).append(link)
        for row in entries:
            if row["work"] and work and row["work"] != work:
                continue
            related=locations.get(row["id"],[])
            if row["decision"]=="accepted" and not related:
                unbound+=1
            if row["issues"]:
                affected_locations=[{k:r[k] for k in ("paragraph","note_kind","note_id","status")}
                   for r in related if r["issues"]]
                affected.append(
                    dict(
                        title=row["title"],
                        position_count=len(affected_locations),
                        positions=affected_locations[:6],
                        more_positions=len(affected_locations)>6,
                        work=row["work"],
                        paragraph=row["paragraph"],
                        issues=row["issues"],
                    )
                )
            if row["decision"] == "accepted":
                flagged = {issue["number"] for issue in row["issues"]}
                for number, ref in enumerate(row["references"], 1):
                    if number in flagged or not ref.get("quote"):
                        continue
                    key = ref.get("linked_id") or ref.get("evidence_id") or (
                        ref["kb"], ref["relative_path"], ref["revision"], ref["proof"]
                    )
                    index.setdefault(ref["quote"], {})[key] = (row["id"], ref)
    results = []
    # Classify every location before sharing a lookup. A skipped term must
    # never suppress a speaker's identical short reply, in either order.
    lookups = {}
    for p in doc["paragraphs"]:
        for q in p["quotes"]:
            refs = list(index.get(q["quote"], {}).values())
            item = dict(**q, paragraph=p["paragraph"], status="needs_source", verified=False, in_ledger=False)
            scoped = paper_links.quote_target(local_positions,p,q,markdown=doc["suffix"]==".md")
            priority, reason = classify(p, q, binding=scoped is not None, ledger=bool(refs))
            item.update(quote_priority=priority, priority_reason=reason)
            if scoped is not None:
                item["in_ledger"]=True
                if len(scoped)!=1:
                    item.update(status="binding_review",source_match=False,
                                note="本处依据待核，不能用其他来源中的同一句话替代。")
                    results.append(item)
                    continue
                refs=scoped
            if len(refs) > 1:
                item["status"] = "ambiguous"
                item["in_ledger"] = True
            elif len(refs) == 1:
                entry, ref = refs[0]
                item["entry"] = entry
                item["in_ledger"] = True
                if ref.get("evidence_id"):
                    # This selection was just resolved in the bound research book.
                    if ref.get("evidence_status") == "original_only":
                        outcome = dict(status="original_only", verified=False, location=ref["location"],
                                       text_match=True, evidence_status="original_only",
                                       note="仅原始转录命中，请回听并确认校对稿。")
                    else:
                        outcome = dict(status="evidence_match", verified=True, location=ref["location"])
                else:
                    selector = {k: v for k, v in ref.items() if k not in ("role", "linked_id", "selection_key")}
                    outcome = verify(active_scope.catalog(ref["kb"]), [selector])["results"][0]
                item["status"] = outcome["status"]
                for field in ("text_match", "evidence_status", "note", "source_notice"):
                    if field in outcome:
                        item[field] = outcome[field]
                # Matching a ledger quote is a lead, not proof of the Word attribution.
                item["source_match"] = outcome.get("verified", False)
                item["location"] = outcome.get("location", "")
            else:
                lookup_key = (q["quote"], priority == "concept")
                if lookup_key not in lookups:
                    lookups[lookup_key] = lookup_unregistered_quote(
                        active_scope,
                        q["quote"],
                        priority=priority,
                        include_unpublished_review=include_unpublished_review,
                        draft_paths=draft_paths,
                        snapshot=snapshot,
                    )
                item.update(lookups[lookup_key])
            results.append(item)
    focus = string(body.get("focus", ""),1600).strip()
    aliases = argument.terms(body.get("aliases", []))
    links, link_summary, reflows = argument.inspect(
        doc, before, focus=focus, aliases=aliases, bindings=bindings, clean=clean)
    # Never suppress a missing paragraph for a reflow that was not
    # actually delivered. It still needs ordinary comparison and review.
    if reflows:
        reflows=[(row["claim"]["before"]["paragraphs"],row["claim"]["after"]["paragraphs"])
                 for row in links if row["kind"]=="structure"]
    review, overview = revision.inspect(doc, before, focus=focus if before else "",
                                        bindings=bindings, clean=clean, reflows=reflows)
    if reflows:
        accounted={n for old,_ in reflows for n in old}
        comparison["removed_or_unmatched"]=[n for n in comparison["removed_or_unmatched"] if n not in accounted]
    changes = comparison.pop("changes")
    for item in changes:
        # Positions are coordinates in the original paragraph. Do not expose
        # an unredacted partial match at either edge of a pre-cut note window.
        if masks:
            for ref in item["notes"]:
                ref.pop("context", None)
        if item["paragraph"] in masked:
            item["manual"].append("含本机标记的敏感写法")
    # A reviewed draft is local to its project, research book and selected
    # passage. Identical documents do not grant access to a different review.
    if snapshot is not None:
        snapshot.validate(active_scope)
    audit_version = fingerprint([
        active_scope.binding, active_scope.project, book.book if book else None,
        snapshot.version if snapshot is not None else None,
        version, prior, work, focus, aliases, sorted(masks), links, link_summary,
        safe(changes), safe(results), safe(affected), safe(bindings), decisions, review, overview,
    ])
    return dict(
        version=audit_version,
        revision=review, revision_summary=overview,
        argument=links, argument_summary=link_summary,
        decision_version=decisions,
        document_version=version,
        baseline=prior,
        work=clean(work),
        changes=safe(changes),
        quotes=safe(results),
        masked=masked,
        affected=safe(affected),
        bindings=safe(bindings),
        unbound_count=unbound,
        quote_count=len(results),
        quote_summary=quote_summary(results),
        counts=dict(Counter(x["status"] for x in results)),
        note="引号提取、研究记录与知识库比对只供定位。请核对稿中标注、转述、语境与论证。",
        **safe(comparison),
    )


def audit_local_manuscript(
    scope,
    file_path: str,
    *,
    baseline_file_path: str | None = None,
    focus: str = "",
    aliases: list[str] | None = None,
    book=None,
    work: str = "",
    mask: list[str] | None = None,
    include_unpublished_review: bool = False,
):
    """Read-only local DOCX/Markdown manuscript audit directly from disk paths."""
    def _load_local(raw_path: str) -> dict:
        scope.ensure()
        p = Path(string(raw_path, 4096, required=True)).expanduser().resolve()
        cfg = scope.engine.config
        # Resolve aliases and compare directory identities too (case-insensitive volumes).
        def inside(root):
            return p.is_relative_to(root) or (root.is_dir() and any(
                parent.samefile(root) for parent in p.parents if parent.is_dir()
            ))

        if not inside(scope.roots["primary"]):
            check(not inside(cfg.primary_dir), DENIED)
            for name, root in cfg.resolve_primary_projects().items():
                if name != scope.project:
                    check(not inside(root), DENIED)
        check(p.is_file() and p.stat().st_nlink == 1, "请选择可读取的独立稿件文件。")
        suffix = p.suffix.lower()
        check(suffix in (".docx", ".md"), "仅支持只读核对 .docx 或 .md 稿件。")
        source = identity(p.stat())
        with p.open("rb") as stream:
            descriptor = os.fstat(stream.fileno())
            opened = identity(descriptor)
            # Windows path and handle APIs can report different ctime fields.
            # Still require matching file identity, size, mtime and a single
            # link. Each API must be stable across the read, including ctime.
            check((opened[:4] == source[:4] if os.name == "nt" else opened == source)
                  and descriptor.st_nlink == 1 and p.resolve() == p, DENIED)
            raw = stream.read(16 * 1024**2 + 1)
            after = os.fstat(stream.fileno())
            check(identity(after) == opened and after.st_nlink == 1
                  and identity(p.stat()) == source and p.resolve() == p, DENIED)
        check(0 < len(raw) <= 16 * 1024**2, "请选择 16 MB 以内的 DOCX 或 Markdown 稿件。")
        return {"suffix": suffix, "data": base64.b64encode(raw).decode("ascii")}

    body = {
        "document": _load_local(file_path),
        "baseline": _load_local(baseline_file_path) if baseline_file_path else None,
        "work": work or "",
        "focus": focus,
        "aliases": [] if aliases is None else aliases,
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
    def __init__(self, book, write, report, evidence="none", *, snapshot=None):
        super().__init__(book.scope)
        self.book, self.write, self.report = book, write, report
        self.snapshot = snapshot
        self.records_delivery = write
        self.evidence = evidence

    def run(self, name, args):
        if name == "get_research_brief":
            from .handoff import present
            if args.get("view") == "evidence":
                check(args.get("entry_id") is None, "查看摘录时请去掉研究记录编号。")
                return collab.evidence_page(self.book, self.evidence, cursor=args.get("cursor"),
                                             max_bytes=args["max_bytes"])

            def report_context(brief):
                context = dict(manuscript_version=None, can_read_argument=False)
                if self.report:
                    try:
                        _validate_report(self.book, self.report, self.snapshot, brief=brief)
                    except InputProblem:
                        # Keep the book accessible and the original diagnostic
                        # available to callers retrying the manuscript tool.
                        context["report_stale"] = True
                    else:
                        context.update(manuscript_version=self.report["version"],
                                       can_read_argument="argument" in self.report)
                        if self.report.get("bindings") or self.report.get("unbound_count"):
                            context["citation_map"]=dict(links=len(self.report["bindings"]),
                                unbound=self.report.get("unbound_count",0),affected=len(self.report["affected"]),
                                sections=["bindings","affected"])
                return context

            return present(self.book, args, self.evidence, write=self.write, context=report_context)
        if name == "save_research_entry":
            check(self.write, DENIED)
            return collab.submit(self.book, args, self.evidence)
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
            _validate_report(self.book, self.report, self.snapshot)
            field = args["section"]
            if field=="argument":
                check("argument" in self.report,"本次未授权跨段节选。请在工作台核对后选择是否开放。")
                return argument.result_page(self.report,args)
            check(field in ("changes", "quotes", "affected", "bindings", "revision"), DENIED)
            info = {k: v for k, v in self.report.items() if k not in ("changes", "quotes", "affected", "bindings", "revision", "argument","argument_summary")}
            rows = self.report[field]
            if field == "quotes":
                view = args.get("quote_view", "auto")
                info["quote_view"] = "all" if view == "auto" else view
                rows = select_quotes(rows, info["quote_view"])
            return reading.page(info, field, rows, args["max_bytes"], args["cursor"], self.book.book)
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
        self.previews = {}
        self.lock = threading.RLock()

    def _prune(self):
        now = time.monotonic()
        self.previews = {k: v for k, v in self.previews.items() if v[0] > now}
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
                return paper_links.studio(book,book.brief(studio=True))
            if action in ("paper-preview","paper-confirm"):
                return paper_links.prepare(book,body,action=="paper-confirm")
            if action=="paper-detach":
                return paper_links.detach(book,body)
            if action=="explanation":
                return paper_links.edit_note(book,body)
            if action in ("import-preview", "import-commit", "import-undo"):
                self._prune()
                return {"import-preview": importing.preview, "import-commit": importing.commit,
                        "import-undo": importing.undo}[action](self, book, body)
            if action == "evidence-page":
                return collab.evidence_page(book, "quotes", cursor=body.get("cursor"), studio=True)
            if action == "propose":
                return book.propose(body["kind"], body["data"], body["request_id"])
            if action in ("context", "lead-target"):
                from .ledger import current
                with book.store._lock:
                    entry = current(book.db, book.sid, book.book,focus=body.get("entry_id")).get(body.get("entry_id"))
                    check(entry, DENIED)
                if action == "lead-target":
                    return importing.lead_target(book, entry, body.get("number"))
                return collab.context(book, entry, body.get("number"))
            if action == "decision":
                return book.decide(body)
            if action == "audit":
                from .verification import QuoteSnapshot

                snapshot = QuoteSnapshot()
                report = manuscript_report(book, body, include_unpublished_review=False, draft_paths={},
                                           snapshot=snapshot)
                scope.ensure()
                while len(self.reports) >= 4:
                    self.reports.pop(next(iter(self.reports)))
                # Replacing a manuscript may not reuse consent for its predecessor.
                for session in self.active.values():
                    if session.book.book == book.book:
                        session.report = None
                        session.snapshot = None
                # Keep file checks out of all Studio and assistant response bodies.
                self.reports[key] = (time.monotonic() + 1800, report, snapshot)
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
                report = snapshot = None
                if body.get("manuscript"):
                    check(
                        key in self.reports and self.reports[key][1]["version"] == body["manuscript"],
                        DENIED,
                    )
                    _, report, snapshot = self.reports[key]
                    _validate_report(book, report, snapshot)
                    # Prior grants cover the changed passages only. Unchanged
                    # supporting passages need an explicit choice for this draft.
                    if body.get("share_argument") is not True:
                        report={k:v for k,v in report.items() if k not in ("argument","argument_summary")}
                write = body.get("submit") is True and not readonly
                access = body.get("evidence", "none")
                check(access in ("none", "sources", "quotes"), DENIED)
                paper_links.grant(book,body.get("share_decisions",[]))
                session = Session(book, write, report, access, snapshot=snapshot)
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
