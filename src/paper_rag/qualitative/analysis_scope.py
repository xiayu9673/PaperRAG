"""Frozen, project-bound sampling frames for assistant analysis.

Persist coordinates and checksums. Read the actual text from the same source
edition for preview, delivery, receipt validation and manual approval.
"""

from __future__ import annotations

from pathlib import Path

from paper_rag.evidence_resolver import LABELS, Resolver
from paper_rag.evidence_store import check, encode, fingerprint, string
from paper_rag.indexer import source_stamp
from paper_rag.platform_utils import check_unlinked
from paper_rag.qualitative.codes import OPEN, Book, proof_key
from paper_rag.qualitative.research import ids
from paper_rag.studio_db import is_policy_path

STALE_SOURCE = "所选原句、出处或版本已变化。已保留历史结果，请核对来源后新建任务。"
STALE_BOOK = "授权的编码或案例归属已变化。请核对后新建任务，旧建议仍保留。"
BAD_SCOPE = "该项不属于本次任务，请重新核对所选范围。"
MAX_PIECE = 2400
BATCH_SIZE = 8
BATCH_CHARS = 4800
OUTCOMES = ("suggest", "none", "uncertain", "needs_context")
STAGES = ("open", "apply", "review")


def files(api, rec):
    # Only enumerate the current project's files in Studio. Never expose this
    # directory listing or any filename through the stdio connection.
    if not rec.project:
        return []
    published = {
        p["relative_path"]: p["published_id"]
        for p in rec.db.execute(
            "SELECT relative_path,published_id FROM review_documents WHERE project=? AND active=1",
            (rec.project,),
        )
    }
    output = []
    for f in api.engine.list_live_files(kb="primary", project=rec.project):
        path = f["relative_path"]
        if Path(path).suffix.lower() not in (
            ".txt",
            ".md",
            ".docx",
            ".srt",
            ".vtt",
            ".json",
        ) or path.lower().endswith((".ocr.md", ".oxr.md", ".snapshot.md")):
            continue
        interview = not is_policy_path(path) and f.get("material_kind", "") in (
            "",
            "interview",
        )
        output.append(
            {
                "path": path,
                "title": f["title"],
                "confirmed": bool(interview and published.get(path)),
                "interview": interview,
            }
        )
    return output


def codebook(rec, selected):
    book = Book(rec)
    result = {}
    for n, cid in enumerate(ids(selected), 1):
        c = book.code(cid)
        check(
            c["state"] in OPEN
            and not rec.rows(
                "SELECT 1 FROM qa_refi_codes WHERE space_id=? AND code_id=? AND codable=0",
                cid,
            ),
            STALE_BOOK,
        )
        # Examples may contain fieldwork quotations. Only offer definitions and rules.
        result[f"K{n}"] = {
            k: c[k]
            for k in ("id", "rev", "name", "definition", "inclusion", "exclusion")
        }
    return result


def public_codes(plan):
    return [
        {**{k: v for k, v in c.items() if k != "id"}, "code": alias}
        for alias, c in plan["codes"].items()
    ]


def case_map(rec, items, chosen):
    out = {i: [] for i in items}
    for n, cid in enumerate(ids(chosen), 1):
        check(
            rec.one("SELECT archived FROM qa_cases WHERE space_id=? AND id=?", cid)[
                "archived"
            ]
            == 0,
            STALE_BOOK,
        )
        for link in rec.rows(
            """SELECT item_id,relation FROM qa_case_links WHERE space_id=? AND case_id=?
           AND item_id IN (SELECT value FROM json_each(?))""",
            cid,
            encode(items),
        ):
            out[link["item_id"]].append([f"C{n}", link["relation"]])
    return out


def _doc(api, rec, descriptor, resolver):
    path = descriptor["path"]
    edition = descriptor["edition"]
    version = ""
    if edition == "confirmed":
        pub = api.review.published(rec.project, path)
        check(pub, STALE_SOURCE)
        version = pub["version"]
    return resolver.read("primary", path, edition, version)


def _excerpt(rec, k, resolver):
    item = rec.item(k)
    proof = resolver.resolve(item)
    check(proof["valid"], STALE_SOURCE)
    sel = item["selector"]
    path = item["relative_path"]
    if sel["suffix"]:
        path = path[:-4] + sel["suffix"]
    src = resolver.read(item["kb"], path, item["edition"], sel["review_version"])
    return src, item


def _segments(start, stop, text):
    pos = start
    while pos < stop:
        end = min(pos + MAX_PIECE, stop)
        if end < stop:
            boundary = max(
                text.rfind(c, pos + MAX_PIECE // 2, end) for c in "。！？\n；"
            )
            if boundary != -1:
                end = boundary + 1
        yield pos, end
        pos = end


def context(src, index, start, stop):
    text = src.unit(index)["text"]
    before = text[max(start - 100, 0) : start]
    after = text[stop : stop + 100]
    if start == 0 and index > 0:
        before = src.unit(index - 1)["text"][-100:]
    if stop == len(text) and index + 1 < src.total:
        after = src.unit(index + 1)["text"][:100]
    return {"before": before, "after": after}


def make_plan(api, rec, body):
    from paper_rag.qualitative.insights import check_cases, selection

    goals = selection(body)
    mode = body.get("mode", "excerpts")
    stage = body.get("stage", "open")
    check(mode in ("excerpts", "full") and stage in STAGES, BAD_SCOPE)
    codes = codebook(rec, body.get("codes", []))
    check(codes or stage == "open", "请勾选至少一个要使用的编码，或选择开放编码。")
    question = string(body.get("question", ""), 2000, required=True)
    extra = body.get("context", False)
    check(type(extra) is bool)
    cases = ids(body.get("cases", []))
    selected = ids(body.get("items", []))
    docs = body.get("documents", [])
    check(isinstance(docs, list))
    if mode == "full":
        check(
            not selected and not cases and docs and rec.project,
            "请选择当前项目中的文字资料。",
        )
        allowed = {x["path"]: x for x in files(api, rec)}
        seen = set()
        for d in docs:
            check(
                isinstance(d, dict)
                and set(d) == {"path", "edition"}
                and isinstance(d["path"], str),
                BAD_SCOPE,
            )
            f = allowed.get(d["path"])
            check(
                f and d["path"] not in seen,
                "请选择当前项目内的资料，同一份只选一个版本。",
            )
            check(
                d["edition"]
                in (("original", "confirmed") if f["interview"] else ("",)),
                BAD_SCOPE,
            )
            check(d["edition"] != "confirmed" or f["confirmed"], STALE_SOURCE)
            seen.add(d["path"])
    else:
        check(selected and not docs, "请勾选要分析的摘录。")
        check(
            rec.one(
                """SELECT count(*) n FROM evidence_items WHERE space_id=?
                    AND id IN (SELECT value FROM json_each(?))""",
                encode(selected),
            )["n"]
            == len(selected),
            BAD_SCOPE,
        )
    groups = case_map(rec, selected, cases)
    resolver = Resolver(api.engine, api.review, rec.project)
    excluded = []
    units = []
    sources = {}
    documents = {}
    serial = 0
    for value in docs or selected:
        try:
            if mode == "full":
                src = _doc(api, rec, value, resolver)
                parts = [
                    (i, 0, len(src.unit(i)["text"]))
                    for i in range(src.total)
                    if src.unit(i)["text"].strip()
                ]
                check(parts, STALE_SOURCE)
                iid, proof = None, ""
            else:
                src, item = _excerpt(rec, value, resolver)
                sel = item["selector"]
                parts = [(sel["unit"], sel["start"], sel["stop"])]
                iid, proof = value, proof_key(item)
        except (ValueError, IndexError, KeyError, RuntimeError, OSError):
            label = (
                value["path"] if mode == "full" else rec.item(value)["title_snapshot"]
            )
            excluded.append(
                {
                    "title": label,
                    "reason": "未能核实当前文字或版本，请检查原件和核验状态。",
                }
            )
            continue
        sid = sources.setdefault(
            (src.kb, src.rel, src.edition, src.rev), f"D{len(sources) + 1}"
        )
        documents[sid] = {
            "kb": src.kb,
            "path": src.rel,
            "edition": src.edition,
            "version": src.rev,
            "published": src.review_version,
        }
        for i, a, b in parts:
            serial += 1
            text = src.unit(i)["text"]
            # A verified scan citation must remain exactly that citation.
            spans = [(a, b)] if src.edition == "scan" else _segments(a, b, text)
            for start, end in spans:
                ctx = context(src, i, start, end) if extra else {}
                units.append(
                    {
                        "unit": f"U{len(units) + 1}",
                        "group": serial,
                        "source": sid,
                        "item": iid,
                        "proof": proof,
                        "index": i,
                        "start": start,
                        "stop": end,
                        "cases": groups.get(iid, []),
                        "revision": fingerprint([src.rev, i, start, end, iid, proof])[
                            :20
                        ],
                        "text_hash": fingerprint(text[start:end]),
                        "context_hash": fingerprint(ctx),
                    }
                )
    check(units, "没有可授权的文字。请检查原件、版本和扫描页核验状态后再试。")
    resolver.verify()
    check_cases(goals, units)
    batches = {}
    bid = ""
    n = 0
    for u in units:
        size = u["stop"] - u["start"]
        if not batches or len(batches[bid]) >= BATCH_SIZE or n + size > BATCH_CHARS:
            bid = f"B{len(batches) + 1}"
            batches[bid] = []
            n = 0
        u["batch"] = bid
        batches[bid].append(u["unit"])
        n += size
    return {
        **goals,
        "question": question,
        "stage": stage,
        "mode": mode,
        "context": extra,
        "codes": codes,
        "cases": cases,
        "case_revisions": {
            k: rec.one("SELECT rev FROM qa_cases WHERE space_id=? AND id=?", k)["rev"]
            for k in cases
        },
        "codebook_revision": fingerprint(codes)[:20],
        "documents": documents,
        "requested": len(selected or docs),
        "excluded": excluded,
        "units": units,
        "groups": serial,
        "generation": rec.scope["generation"],
        "batches": batches,
    }


def verify_rules(rec, plan):
    check(plan["generation"] == rec.scope["generation"], STALE_SOURCE)
    if plan.get("focus", {}).get("argument"):
        f = plan["focus"]
        current = rec.rows(
            "SELECT rev,archived FROM qa_arguments WHERE space_id=? AND id=? ORDER BY rev DESC LIMIT 1",
            f["argument"],
        )
        check(
            current and current[0]["rev"] == f["rev"] and not current[0]["archived"],
            STALE_SOURCE,
        )
    frozen = plan["codes"]
    originals = [frozen[f"K{n + 1}"]["id"] for n in range(len(frozen))]
    check(codebook(rec, originals) == frozen, STALE_BOOK)
    selected = {u["item"] for u in plan["units"] if u["item"]}
    for case, version in plan["case_revisions"].items():
        check(
            rec.one("SELECT rev FROM qa_cases WHERE space_id=? AND id=?", case)["rev"]
            == version,
            STALE_BOOK,
        )
    mapping = case_map(rec, sorted(selected), plan["cases"])
    check(
        all(not u["item"] or mapping[u["item"]] == u["cases"] for u in plan["units"]),
        STALE_BOOK,
    )


class Read:
    """Ephemeral, version-checked view. Never hand a full source to the connector."""

    def __init__(self, api, rec, plan):
        verify_rules(rec, plan)
        self.rec = rec
        self.plan = plan
        self.resolver = Resolver(api.engine, api.review, rec.project)
        self.units = {u["unit"]: u for u in plan["units"]}
        self.blocks = {}
        self.items = {}

    def source(self, u):
        doc = self.plan["documents"][u["source"]]
        src = self.resolver.read(
            doc["kb"], doc["path"], doc["edition"], doc["published"]
        )
        check(src.rev == doc["version"], STALE_SOURCE)
        if u["item"]:
            if u["item"] not in self.items:
                read, item = _excerpt(self.rec, u["item"], self.resolver)
                check(read is src and proof_key(item) == u["proof"], STALE_SOURCE)
                self.items[u["item"]] = item
            item = self.items[u["item"]]
            s = item["selector"]
            check(
                s["unit"] == u["index"]
                and s["start"] <= u["start"] < u["stop"] <= s["stop"],
                STALE_SOURCE,
            )
        return src

    def piece(self, k):
        if k not in self.blocks:
            u = self.units[k]
            src = self.source(u)
            block = src.unit(u["index"])
            text = block["text"][u["start"] : u["stop"]]
            ctx = (
                context(src, u["index"], u["start"], u["stop"])
                if self.plan["context"]
                else {}
            )
            check(
                fingerprint(text) == u["text_hash"]
                and fingerprint(ctx) == u["context_hash"],
                STALE_SOURCE,
            )
            self.blocks[k] = (text, ctx)
        return self.blocks[k]

    def view(self, k, local=False):
        u = self.units[k]
        text, ctx = self.piece(k)
        out = {
            "unit": k,
            "source": u["source"],
            "group": u["group"],
            "source_revision": u["revision"],
            "cases": u["cases"],
            "text": text,
        }
        if local:
            src = self.source(u)
            out.update(
                title=src.title,
                location=src.unit(u["index"])["location"],
                edition=LABELS[src.edition],
                batch=u["batch"],
                context=ctx,
            )
        return out

    def approval(self, k, proposal):
        u = self.units[k]
        src = self.source(u)
        self.piece(k)
        data = src.selection(
            u["index"], u["start"] + proposal["start"], u["start"] + proposal["stop"]
        )
        check(data["exact"] == proposal["quote"], STALE_SOURCE)
        if src.edition == "scan":
            data["selector"]["proof"] = self.items[u["item"]]["selector"]["proof"]
        return data, src.nature

    def stamps(self):
        return {
            (s.root, p): stamp
            for s in self.resolver.sources.values()
            for p, stamp in s.files.items()
        }

    def ensure_current(self, stamps):
        # Cheap checks for all files in this lease, plus exact checks on each
        # unit as it is actually delivered, returned or approved.
        try:
            for (root, path), expected in stamps.items():
                check(
                    source_stamp(check_unlinked(path, root).stat()) == expected,
                    STALE_SOURCE,
                )
            for doc in self.plan["documents"].values():
                if doc["edition"] == "confirmed":
                    published = self.rec.db.execute(
                        """SELECT published_id FROM review_documents WHERE
                          active=1 AND project=? AND relative_path=?""",
                        (self.rec.project, doc["path"]),
                    ).fetchone()
                    check(published and published[0] == doc["published"], STALE_SOURCE)
            selected = {u["item"] for u in self.units.values() if u["item"]}
            if selected:
                check(
                    self.rec.one(
                        """SELECT count(*) n FROM evidence_items WHERE space_id=?
                    AND id IN (SELECT value FROM json_each(?))""",
                        encode(sorted(selected)),
                    )["n"]
                    == len(selected),
                    STALE_SOURCE,
                )
            for u in self.units.values():
                if self.plan["documents"][u["source"]]["edition"] == "scan":
                    self.piece(u["unit"])
        except (OSError, ValueError, RuntimeError, KeyError, IndexError):
            check(False, STALE_SOURCE)

    def verify(self):
        self.resolver.verify()
