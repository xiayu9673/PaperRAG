"""Local quote and bibliography checks. Text similarity never confers approval."""

from __future__ import annotations

import difflib
import heapq
import re
import unicodedata
from collections import Counter
from pathlib import Path

from paper_rag.resources import foreground
from paper_rag.evidence_resolver import Resolver, canonical
from paper_rag.evidence_store import check, fingerprint
from paper_rag.feedback import InputProblem
from paper_rag import journal_index, source_roles
from paper_rag.recognition_guard import identity
from paper_rag.research.catalog import CHANGED, LEGACY, MISSING, PENDING, UNINDEXED
from paper_rag.research.legacy_bibliography import legacy_ris_fields
from paper_rag.research.reading import page, pin
from paper_rag.review_core import _render


def normalized(s):
    return re.sub(
        r"\s+",
        "",
        unicodedata.normalize("NFKC", s).translate(str.maketrans("“”‘’，。！？：；", "\"\"'',.!?:;")),
    )


def differences(old, new):
    parts = []
    for op, a, b, c, d in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if op != "equal":
            parts.append(dict(at=a, submitted=old[a:b][:60], source=new[c:d][:60]))
    return parts[:12]


def _near(quote, text):
    if len(quote) > 800 or len(quote) < 4:
        return None
    # Compare a short window, not the entire transcript. A hint only.
    anchor = difflib.SequenceMatcher(None, quote, text, autojunk=False).find_longest_match()
    if anchor.size < max(2, len(quote) // 6):
        return None
    start = max(0, anchor.b - anchor.a)
    window = text[start : start + len(quote) + 6]
    candidates = [
        window[:n] for n in range(max(1, len(quote) - 4), min(len(window), len(quote) + 4) + 1)
    ]
    if not candidates:
        return None
    score, match = max((difflib.SequenceMatcher(None, quote, c).ratio(), c) for c in candidates)
    return (score, match) if score >= 0.65 else None


def _matching_paths(store, project, quote, excluded):
    """A page of stale files or superseded raw transcripts isn't the end of the search."""
    after = ""
    while True:
        with store._lock:
            rows = store._conn.execute(
                """SELECT DISTINCT d.relative_path FROM documents d
                   WHERE d.project=? AND d.relative_path>? AND d.relative_path<>?
                     AND EXISTS (SELECT 1 FROM chunks c WHERE c.doc_id=d.doc_id AND instr(c.content,?)>0)
                   ORDER BY d.relative_path LIMIT 12""",
                (project, after, excluded, quote),
            ).fetchall()
        for row in rows:
            yield row[0]
        if len(rows) < 12:
            return
        after = rows[-1][0]


def _elsewhere(cat, quote, rel, *, snapshot=None):
    """Look up leads only, within this project. These are never proof of a quote."""
    result, draft_leads = [], []
    for store in [cat.s.index.store, cat.raw] if cat.project else [cat.raw]:
        for path in _matching_paths(store, cat.project, quote, rel or ""):
            # A temporarily unavailable hit can become a second match without
            # any index write. Remember its state before inspect can skip it.
            if snapshot is not None:
                snapshot.track(cat.s, cat.kb, path)
            try:
                info = cat.inspect(path)
            except (OSError, InputProblem):
                continue
            if (store is cat.raw) == (info["edition"] == "original") and canonical(path) != canonical(
                rel or ""
            ):
                if info.get("draft_basis"):
                    if len(draft_leads)<3:
                        draft_leads.append(dict(pin(info), source_tier="working_draft",
                                                source_notice=info["source_notice"]))
                    continue
                result.append(pin(info))
                if len(result) == 3:
                    return result
    return (result + draft_leads)[:3]


def draft_snapshot(cat, rel):
    s = cat.s
    with s.db._lock:
        record = s.core._record(cat.project, rel)
        check(record is not None, MISSING)
        s.core._assert_source(record, s.path("primary", rel))
        segs = _render(record, s.core._proposals(record["version"]))
    return fingerprint([record["version"], segs]), [(x["id"], x["corrected"]) for x in segs]


def _source(cat, resolver, info):
    from paper_rag.evidence_resolver import structured_as_document

    rel = info["relative_path"]
    if info["edition"] == "confirmed":
        src = resolver.read(cat.kb, rel, "confirmed", info["review_version"])
    elif cat.is_transcript(info, include_unclassified=True):
        src = resolver.read(cat.kb, rel, "original")
    elif structured_as_document(cat.kb, rel, cat.ann(rel).get("material_kind")):
        src = resolver.read(cat.kb, rel, "text")
    else:
        src = resolver.read(cat.kb, rel)
    check((src.ann.get("material_kind") or "") == (cat.ann(rel).get("material_kind") or ""), CHANGED)
    check((src.review_version or src.digest) == info["source_version"], CHANGED)
    return src


def _match(src, q):
    text = q["quote"]
    speaker = q.get("speaker_hint") or ""
    segment = q.get("segment_id")
    target_page = q.get("page")
    location = q.get("location")
    matches = []
    choices = []
    selection = q.get("selection")
    near = None
    mismatch = set()
    if selection is not None:
        unit = selection["unit"]
        if unit >= src.total or (src.edition == "pdf" and unit+1 != target_page):
            return dict(status="location_mismatch", note="选区与原页不一致，请重新定位。")
        units = [unit]
    elif src.edition == "pdf" and target_page:
        check(type(target_page) is int and 0 < target_page <= src.total, MISSING)
        units = [target_page - 1]
    elif src.edition == "pdf" and src.total > 40:
        return dict(status="needs_page", note="长篇 PDF 请指定被引的物理页，未检查全文。")
    else:
        units = range(src.total)
    fmt = False
    grams = {text[j : j + 2] for j in range(len(text) - 1)}
    leads = []
    wanted = normalized(text)
    for i in units:
        u = src.unit(i)
        val = u["text"]
        if u.get("location") in ("批注", "笔记") or val.startswith("[批注 "):
            continue
        start = val.find(text)
        if selection is not None:
            start = selection["start"]
            if val[start:selection["stop"]] != text:
                return dict(status="location_mismatch", note="所选位置的文字不同，请按当前原文重新选择。")
        wrong = None
        if speaker and u.get("speaker") != speaker:
            wrong = "speaker_mismatch" if u.get("speaker") else "unknown_speaker"
        elif segment and u.get("segment_id") != segment:
            wrong = "location_mismatch"
        elif target_page and src.edition != "scan" and u.get("page") != target_page:
            wrong = "location_mismatch"
        elif location and location != u.get("location"):
            wrong = "location_mismatch"
        if wrong:
            if start >= 0:
                mismatch.add(wrong)
            continue
        if start < 0:
            if not fmt and wanted in normalized(val):
                fmt = True
            if not matches and not fmt and 4 <= len(text) <= 800 and len(val) < 24000:
                common = len(grams.intersection(val[j : j + 2] for j in range(len(val) - 1)))
                if common:
                    heapq.heappush(leads, (common, i))
                    if len(leads) > 6:
                        heapq.heappop(leads)
            continue
        # Filter by the verified page of each scan occurrence before
        # deciding whether the remaining selections are ambiguous.
        while start >= 0:
            sel = src.selection(i, start, start + len(text))
            source_page = u.get("page")
            label = sel["selector"]["location"]
            if src.edition == "scan":
                proof, _ = src.proof(sel)
                if not proof:
                    return dict(status="scan_unverified", note="识别稿命中，须对照影印页。")
                source_page = proof["page"]
                if target_page and source_page != target_page:
                    mismatch.add("location_mismatch")
                    if selection is not None:
                        break
                    start = val.find(text,start+1)
                    continue
                sel["selector"]["proof"] = proof["token"]
                label = proof["label"]
            candidate = dict(unit=i, start=start, stop=start+len(text))
            if source_page:
                candidate["page"] = source_page
            if u.get("segment_id"):
                candidate["segment_id"] = u["segment_id"]
            choices.append(candidate)
            matches.append(dict(
                location=label, speaker=u.get("speaker", ""), segment_id=u.get("segment_id", ""),
                unit=i, start=start, stop=start + len(text), page=source_page,
                proof=fingerprint([sel["source_rev"], sel["anchor_key"], sel["selector"].get("proof")]),
            ))
            if len(choices) >= 5 or selection is not None:
                break
            start = val.find(text,start+1)
        if len(choices) >= 5:
            break
    if len(choices) > 1:
        return dict(
            status="ambiguous", choices=choices[:4], more_choices=len(choices)>4,
            note="原话有多个位置。请先回看上下文，带原 revision、所选 selection 和原页或发言段复核。",
        )
    if matches:
        m = matches[0]
        if q.get("proof") and q["proof"] != m["proof"]:
            return dict(status="stale", note="上次出处核验已变化。")
        return dict(status="exact_match", **m)
    if mismatch:
        return dict(status=sorted(mismatch)[0], note="原句存在，发言人或位置不符，请核对。")
    if fmt:
        return dict(status="normalized_match", note="规范化后相同，需核对标点、全半角和空白。")
    for _, i in leads:
        u = src.unit(i)
        candidate = _near(text, u["text"])
        if candidate and (not near or candidate[0] > near[0]):
            near = (*candidate, u["location"])
    if near:
        return dict(
            status="near_match",
            matched_excerpt=near[1][:800],
            diff=differences(text, near[1]),
            location=near[2],
            note="仅供查找，请逐字核对否定、数字及限定。",
        )
    return dict(status="not_found")


@foreground
def verify(
    cat,
    quotes,
    *,
    edition="auto",
    include_unpublished_review=False,
    max_bytes=8192,
    cursor=None,
    include_context=False,
    draft_paths=None,
):
    check(type(include_context) is bool, "请用 true 或 false 选择是否返回引语语境。")
    check(isinstance(quotes, list) and 1 <= len(quotes) <= 50, "请每批提供 1 至 50 条引文。")
    if include_unpublished_review:
        check(cat.project, "仅一手资料项目支持未发布草稿预核。")
        if draft_paths is not None:
            check(bool(draft_paths), "请在本机单独授权草稿预核。")
    supplements = {}
    resolver = Resolver(cat.s.engine, cat.s.core, cat.project)
    rows = []
    for num, raw in enumerate(quotes, 1):
        q = {"quote": raw} if isinstance(raw, str) else raw
        check(
            isinstance(q, dict)
            and isinstance(q.get("quote"), str)
            and 0 < len(q["quote"]) <= 4000
            and normalized(q["quote"]),
            "请提供不超过 4000 字的连续原话。",
        )
        check(q.get("kb", cat.kb) == cat.kb and q.get("project", cat.project) == cat.project, MISSING)
        if not set(q) <= {
            "quote",
            "kb",
            "project",
            "relative_path",
            "source_hint",
            "edition",
            "revision",
            "speaker_hint",
            "segment_id",
            "location",
            "page",
            "proof",
            "selection",
            "layout",
            "source_version",
            "review_version",
        }:
            rows.append(
                dict(
                    number=num,
                    verified=False,
                    status="invalid_reference",
                    note="请核对字段，发言人请用 speaker_hint。",
                )
            )
            continue
        if (
            q.get("relative_path") and q.get("source_hint") and q["relative_path"] != q["source_hint"]
        ) or ("page" in q and not (q["page"] is None or type(q["page"]) is int and q["page"] > 0)):
            rows.append(dict(number=num, verified=False, status="invalid_reference"))
            continue
        quote = q["quote"]
        rel = q.get("relative_path") or q.get("source_hint")
        if "selection" in q:
            selected = q["selection"]
            if not (
                isinstance(selected, dict) and {"unit", "start", "stop"} <= selected.keys()
                and selected.keys() <= {"unit","start","stop","page","segment_id"}
                and rel and isinstance(q.get("revision"),str) and q["revision"]
                and all(type(selected[k]) is int and selected[k]>=0 for k in ("unit","start","stop"))
                and selected["stop"] - selected["start"] == len(quote)
                and ("page" not in selected or type(selected["page"]) is int and selected["page"]>0)
                and ("segment_id" not in selected or isinstance(selected["segment_id"],str) and selected["segment_id"])
                and all(k not in selected or k not in q or selected[k] == q[k] for k in ("page","segment_id"))
            ):
                rows.append(dict(number=num,verified=False,status="invalid_reference",
                                 note="请使用同一稿本返回的选区、出处与版本。"))
                continue
            q = {**q, **{k:selected[k] for k in ("page","segment_id") if k in selected}}
        item = {"number": num, "verified": False}
        try:
            if not rel:
                item.update(status="needs_source", candidates=_elsewhere(cat, quote, None))
            else:
                info = cat.resolve(rel, edition=q.get("edition", edition), revision=q.get("revision"))
                if "layout" in q and q["layout"] != cat.layout(info):
                    item.update(status="stale",note="索引位置已改变，请重新检索并核对原句。")
                    rows.append(item)
                    continue
                if any(k in q and q[k] != info[k] for k in ("review_version", "source_version")):
                    item.update(status="stale", note="稿件版本不一致。")
                    rows.append(item)
                    continue
                item.update(pin(info))
                if info.get("draft_basis"):
                    item.update(source_notice=info["source_notice"], source_tier="working_draft",
                                draft_basis=info["draft_basis"])
                if q.get("revision") and q["revision"] != info["revision"]:
                    item["previous_revision"] = q["revision"]
                src = _source(cat, resolver, info)
                item.update(_match(src, q))
                # Page supplements never constitute a native-text proof. Load only
                # after a miss, once per referenced PDF in this verification batch.
                if src.edition == "pdf" and item["status"] in (
                    "not_found", "normalized_match", "near_match", "needs_page"
                ) and not (q.get("speaker_hint") or q.get("segment_id")):
                    from paper_rag.page_ocr import record
                    if rel not in supplements:
                        raw = cat.s.db.page_ocr_record(cat.kb, cat.project, rel)
                        supplements[rel] = record(raw, info["source_version"]).get("texts", {})
                    pages = [int(n) for n, body in supplements[rel].items()
                             if (not q.get("page") or q["page"] == int(n)) and quote in body]
                    if pages:
                        for field in ("matched_excerpt", "diff", "location"):
                            item.pop(field, None)
                        item.update(status="scan_unverified", layer="page_ocr", pages=sorted(pages)[:12],
                                    note="按页补扫文字命中，请核对 PDF 影印页。")
                        if len(pages) == 1:
                            item.update(page=pages[0], location=f"PDF 第 {pages[0]} 页 · 按页补扫")
                if item["status"] == "not_found":
                    leads = _elsewhere(cat, quote, rel)
                    if leads:
                        item.update(status="other_source", candidates=leads)
                if (
                    include_unpublished_review
                    and item["status"] != "exact_match"
                    and cat.is_transcript(info)
                    and (
                        (draft_paths is None and rel in cat.turns)
                        or (draft_paths is not None and rel in draft_paths)
                    )
                ):
                    stamp, segments = draft_snapshot(cat, rel)
                    if draft_paths is not None and stamp != draft_paths[rel]:
                        item.update(status="draft_changed", note="草稿有变化，请重新授权。")
                    elif any(quote in text for _, text in segments):
                        item.update(
                            status="draft_only",
                            note="待工作台确认的清洗草稿，定稿前须在 Studio 发布。",
                        )
                item["verified"] = item["status"] == "exact_match"
                if (
                    item["verified"]
                    and cat.kb == "primary"
                    and (
                        info["source_tier"] == "raw_transcript"
                        or src.structured_original
                        or (src.edition == "original" and (
                            cat.is_transcript(info)
                            or any(u.get("speaker") or "段起" in u["location"] for u in src.units)
                        ))
                    )
                ):
                    item.update(
                        verified=False,
                        status="original_only",
                        note="仅原始转录命中，请回听并确认校对稿。",
                    )
                # Text can occur verbatim in an author's own work without
                # independently verifying a field quotation. Keep the text
                # coordinates for comparison, never mint a usable approval.
                if info.get("draft_basis") and item["status"] in ("exact_match", "original_only"):
                    item.update(verified=False, evidence_status="working_draft",
                                note=info["source_notice"] + "。文稿同文不能证明这是受访者原话。")
                    item.pop("proof", None)
                    leads = [lead for lead in _elsewhere(cat, quote, rel)
                             if lead.get("source_tier") != "working_draft"]
                    if leads:
                        item["candidates"] = leads
                if include_context:
                    from .quote_context import attach

                    attach(src, q, item, cat.layout(info), max_bytes)
        except (InputProblem, OSError, KeyError, IndexError, ValueError) as exc:
            if isinstance(exc, InputProblem) and str(exc) in (PENDING, UNINDEXED):
                rows.append(dict(number=num, status="pending_index", verified=False, note=str(exc)))
                continue
            if isinstance(exc, InputProblem) and str(exc) == LEGACY:
                rows.append(dict(number=num, status="needs_recheck", verified=False, note=LEGACY))
                continue
            item.update(
                status="stale" if q.get("revision") else "unavailable",
                verified=False,
                note="资料不可用或版本已变化，请重新查阅。",
            )
        rows.append(item)
    for row in rows:
        status = row["status"]
        row["text_match"] = status in ("exact_match", "original_only", "scan_unverified", "ambiguous",
                                      "unknown_speaker", "speaker_mismatch", "draft_only")
        row.setdefault("evidence_status", "verified" if row["verified"] else status)
    resolver.verify()
    cat.validate()
    return page(
        dict(
            counts=dict(Counter(x["status"] for x in rows)),
            verified=sum(x["verified"] for x in rows),
            text_matches=sum(x["text_match"] for x in rows),
            scope="仅核查文字和出处，语境与论证须另审。",
            **({"include_context": True} if include_context else {}),
        ),
        "results",
        rows,
        max_bytes,
        cursor,
        [cat.s.binding, quotes, *([cat.s.epoch, cat.s.space, "context"] if include_context else [])],
    )


class QuoteSnapshot:
    """Session-only dependencies for unregistered quotes, never the unmasked query.

    A new match can invalidate a previously unique result or a reported miss.
    Check both searchable collections, but touch files only for actual candidates.
    """

    def __init__(self):
        self.version = None
        self.files = {}
        self.stale = False

    @staticmethod
    def _version(scope):
        parts = [scope.binding, scope.library_id, scope.epoch]
        for store, project in (
            (scope.engine.primary_store, scope.project),
            (scope.index.store, scope.project),
            (scope.engine.theory_store, ""),
        ):
            with store._lock:
                # Sync can make an unchanged text available by refreshing only
                # its source stamp, without rebuilding any search rows.
                parts.append([tuple(r) for r in store._conn.execute(
                    """SELECT relative_path, file_hash, source_stamp, chunk_count, indexed_at FROM documents
                       WHERE project=? ORDER BY relative_path""", (project,)
                )])
        # Withdrawal of a publication or a scan proof needn't modify the raw index.
        with scope.db._lock:
            parts.append([tuple(r) for r in scope.db._conn.execute(
                """SELECT relative_path, published_id FROM review_documents
                   WHERE project=? AND active=1 ORDER BY relative_path""", (scope.project,)
            )])
            # Unrelated tags and notes must not invalidate a manuscript.
            parts.append([tuple(r) for r in scope.db._conn.execute(
                """SELECT relative_path, material_kind,
                          EXISTS(SELECT 1 FROM json_each(tags_json) WHERE value=?),
                          EXISTS(SELECT 1 FROM json_each(tags_json) WHERE value=?)
                   FROM doc_annotations WHERE kb='primary' AND project=?
                     AND (material_kind<>'' OR EXISTS(
                         SELECT 1 FROM json_each(tags_json) WHERE value IN (?, ?)))
                   ORDER BY relative_path""",
                (source_roles.DRAFT, source_roles.INCLUDE, scope.project,
                 source_roles.DRAFT, source_roles.INCLUDE)
            )])
            parts.append([r[0] for r in scope.db._conn.execute(
                """SELECT token FROM scan_citations
                   WHERE (kb='primary' AND project=?) OR (kb='theory' AND project='')
                   ORDER BY token""", (scope.project,)
            )])
        return fingerprint(parts)

    def begin(self, scope):
        if self.version is None:
            self.version = self._version(scope)

    @staticmethod
    def _stamp(scope, kb, rel):
        try:
            stamp = identity(scope.path(kb, rel).stat())
            if kb == "primary":
                return stamp, source_roles.current(scope.db, scope.project, rel)
            return stamp
        except (InputProblem, OSError):
            # A missing companion (e.g. an OCR text without its PDF) must not
            # suppress the rest of the report. Its later availability matters.
            return None

    def track(self, scope, kb, rel):
        base = canonical(rel)
        paths = {rel, base}
        if rel.lower().endswith(".snapshot.md"):
            paths.add(Path(rel).with_suffix(".html").as_posix())
        for path in paths:
            if (kb, path) not in self.files:
                self.files[kb, path] = self._stamp(scope, kb, path)
        if base != rel and self.files[kb, base] is None:
            # Recognition also accepts .PDF on case-sensitive volumes.
            upper = base[:-4] + ".PDF"
            if (kb, upper) not in self.files:
                self.files[kb, upper] = self._stamp(scope, kb, upper)

    def validate(self, scope):
        if self.version is None:
            return
        # A second disappearance must not revive a report already invalidated.
        self.stale = self.stale or self.version != self._version(scope) or any(
            self._stamp(scope, kb, rel) != stamp for (kb, rel), stamp in self.files.items()
        )
        check(not self.stale, "引语来源或检索范围有变化，请在工作台重新核稿并授权新结果。")


def lookup_unregistered_quote(
    scope,
    quote: str,
    *,
    priority: str | None = None,
    include_unpublished_review: bool = False,
    draft_paths=None,
    snapshot=None,
) -> dict:
    """Best-effort read-only KB verification for manuscript quotes not yet in the ledger."""
    size = len(normalized(quote))
    if not size or priority == "concept" or (priority is None and size < 4):
        return dict(
            status="short_term",
            verified=False,
            source_match=False,
            in_ledger=False,
            note="疑似术语或缺少引语线索，未查库，请按语境判断。",
        )
    if len(quote) > 4000:
        return dict(
            status="needs_source",
            verified=False,
            source_match=False,
            in_ledger=False,
            note="引号内超过 4000 字，未查库，请分段核对。",
        )
    if snapshot is not None:
        snapshot.begin(scope)
    catalogs = {kb: scope.catalog(kb) for kb in ("primary", "theory")}
    leads = [hit for cat in catalogs.values()
             for hit in _elsewhere(cat, quote, None, snapshot=snapshot)]
    comparisons = [r for r in leads if r.get("source_tier") == "working_draft"]
    original_leads = [r for r in leads if r.get("source_tier") != "working_draft"]
    if len(original_leads) > 1 or (not original_leads and len(comparisons) > 1):
        origins = {row["kb"] for row in leads}
        return dict(
            status="kb_ambiguous",
            verified=False,
            source_match=False,
            in_ledger=False,
            **(dict(kb=leads[0]["kb"]) if len(origins) == 1 else {}),
            candidates=leads,
            note=("只有作者成果中有同文，请另核原始证据。" if not original_leads else
                  "知识库存在多处匹配，请核对具体出处。"),
            **({"evidence_status": "working_draft"} if not original_leads else {}),
        )
    if leads:
        cand = (original_leads or comparisons)[0]
        kb = cand["kb"]
        outcome = verify(
            catalogs[kb],
            [dict(quote=quote, **pin(cand))],
            include_unpublished_review=False,
            draft_paths=None,
        )["results"][0]
        st = outcome["status"]
        notice = outcome.get("source_notice") or cand.get("source_notice")
        if st == "exact_match" or outcome.get("evidence_status") == "working_draft":
            return dict(
                status="kb_exact_match",
                verified=False,
                source_match=outcome["verified"],
                text_match=True,
                evidence_status=outcome["evidence_status"],
                **({"candidates": comparisons} if comparisons and original_leads else {}),
                in_ledger=False,
                kb=kb,
                relative_path=outcome.get("relative_path", cand["relative_path"]),
                edition=outcome.get("edition", cand["edition"]),
                location=outcome.get("location", ""),
                speaker=outcome.get("speaker", ""),
                note=(f"仅在{notice}。尚未登记入研究本。" if notice else
                      "本次检索仅在一份原件或确认稿中匹配，尚未登记入研究本。"),
            )
        mapped = {
            "original_only": "kb_original_only",
            "ambiguous": "kb_ambiguous",
            "scan_unverified": "scan_unverified",
        }.get(st, st)
        return dict(
            status=mapped,
            verified=False,
            source_match=False,
            in_ledger=False,
            kb=kb,
            relative_path=outcome.get("relative_path", cand["relative_path"]),
            edition=outcome.get("edition", cand["edition"]),
            location=outcome.get("location", ""),
            note=outcome.get("note", "请核对来源与版本。") + (notice+"。" if notice else ""),
        )

    if include_unpublished_review and scope.project:
        cat_p = scope.catalog("primary")
        allowed_rels = (
            list(draft_paths.keys()) if draft_paths is not None else list(cat_p.turns.keys())
        )
        draft_hits = []
        for rel in allowed_rels:
            if rel not in cat_p.turns:
                continue
            try:
                stamp, segments = draft_snapshot(cat_p, rel)
            except (InputProblem, OSError):
                continue
            if draft_paths is not None and stamp != draft_paths[rel]:
                continue
            if any(quote in text for _, text in segments):
                draft_hits.append(rel)
                if len(draft_hits) > 1:
                    break
        if len(draft_hits) == 1:
            return dict(
                status="draft_only",
                verified=False,
                source_match=False,
                in_ledger=False,
                kb="primary",
                relative_path=draft_hits[0],
                edition="draft",
                note="待工作台确认的清洗草稿，定稿前须在 Studio 发布。",
            )
        if len(draft_hits) > 1:
            return dict(
                status="kb_ambiguous",
                verified=False,
                source_match=False,
                in_ledger=False,
                kb="primary",
                note="多份未发布清洗草稿命中该句，请核对出处并发布校对稿。",
            )

    return dict(
        status="not_found_in_kb",
        verified=False,
        source_match=False,
        in_ledger=False,
        note="双库未检索到精确原话，请核查是否转述、改写或尚未入库。",
    )


def _bibliography_entry(cat, rel, probe_pdf_pages, *, compare=False):
    d = cat.resolve(rel)
    ann = cat.ann(rel)
    fields = dict(title=d["title"], author=d["author_or_role"], year=d["year_or_date"])
    provenance = {k: "资料清单" for k, v in fields.items() if v}
    for key, value in legacy_ris_fields(ann.get("note")).items():
        fields[key] = value
        provenance[key] = "旧题录格式候选"
    conflicts = {}
    imprint = {} if compare else None
    if rel.lower().endswith(".pdf") and d["page_count"]:
        conflicts = journal_index.enrich(
            cat, d, ann, fields, provenance, probe_pdf_pages=probe_pdf_pages, imprint=imprint
        )
    from paper_rag.bibliography import decisions, overlay

    confirmed = decisions(cat.s.db.bibliography_state(rel), d["source_version"])
    alternatives = {}
    if compare and confirmed:
        from paper_rag.bibliography import _same

        native = journal_index.cached(cat.raw, d["doc_id"], d["source_version"], rel)
        if native:
            for field, decision in confirmed.items():
                values = [native["fields"].get(field), *native["conflicts"].get(field, ())]
                different = [v for v in values if v and not _same(field, v, decision["value"])]
                if different:
                    alternatives[field] = dict(
                        values=different, source=native["provenance"].get(field, "PDF 版面候选")
                    )
    overlay(fields, provenance, conflicts, confirmed)
    return dict(
        **pin(d),
        **({"print_alternatives": alternatives} if alternatives else {}),
        **({"publication_note": imprint["note"]} if imprint and imprint.get("note") else {}),
        **fields,
        pdf_page_count=d["page_count"] or None,
        provenance=provenance,
        **({"confirmed_fields": sorted(confirmed)} if confirmed else {}),
        **({"conflicts": conflicts} if conflicts else {}),
        missing_fields=[
            k
            for k in (
                "author",
                "year",
                "venue",
                "volume",
                "issue",
                "journal_page_range",
                "doi",
            )
            if not fields.get(k)
        ],
    )


def bibliography(
    cat,
    relative_paths=None,
    topic=None,
    probe_pdf_pages=False,
    max_bytes=8192,
    cursor=None,
    offset=0,
    limit=50,
    include_abstracts=False,
    include_ai_summary=False,
    receipt=False,
):
    check(
        type(include_abstracts) is bool and type(include_ai_summary) is bool,
        "请用 true 或 false 选择需要的摘要。",
    )
    if include_abstracts or include_ai_summary:
        from .abstracts import overview

        return overview(
            cat,
            relative_paths,
            topic,
            probe_pdf_pages,
            offset,
            limit,
            max_bytes,
            cursor,
            include_abstracts,
            include_ai_summary,
            receipt,
        )
    paths = list(
        dict.fromkeys(relative_paths if relative_paths is not None else cat.names(topic=topic))
    )
    check(offset >= 0 and 1 <= limit <= 50, "每页可选 1 至 50 篇文献。")
    total = len(paths)
    paths = paths[offset : offset + limit]
    entries = []
    for rel in paths:
        try:
            entries.append(_bibliography_entry(cat, rel, probe_pdf_pages))
        except (InputProblem, OSError, ValueError, RuntimeError, IndexError, OverflowError):
            entries.append(dict(number=len(entries) + 1, status="unavailable"))
    cat.validate()
    result = page(
        dict(
            total_count=total, next_offset=offset + len(paths) if offset + len(paths) < total else None,
            delivered_count=len(entries),
        ),
        "entries",
        entries,
        max_bytes,
        cursor,
        [cat.s.binding, offset],
    )
    result["delivered_count"] = len(result["entries"])
    return result
