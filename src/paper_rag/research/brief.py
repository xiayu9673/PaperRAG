"""Opt-in, extractive MCP pages. All offsets refer to one checked chunk.

A ref is page-local, never a document ID or a grant. The original selected
candidates, their order, the distinct checks and receipt coordinates remain
separate. No synthesized prose is inserted into the source text.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from functools import cached_property

from paper_rag import scan_pages
from paper_rag.evidence_resolver import canonical
from paper_rag.evidence_store import check, fingerprint
from paper_rag.review_text import _header

from . import delivery
from .catalog import CHANGED
from .reading import _chunks, pack, size
from .snippets import TABLE_CAPTION, keep_pdf_context

# These are reading cues, not assessments of truth. Never pick a "winner".
_CHANGE = re.compile(
    r"更正|订正|说错|撤[消销回]|作废|停用|推迟|驳斥|改口|取消|驳回|纠正|勘误|澄清|失效|变更为|修正为|改为|调整为|修订|异议|各执一词|实为|反例|例外|"
    r"另据|相反|反对|不同意|然而|反驳|质疑|复核|核减|冲突|争议|改判|推翻|辟谣|"
    r"\b(?:corrigendum|erratum|correction|corrected|withdrawn|retracted|revised|rescinded|exception|however|counterexample)\b",
    re.I,
)
_DENIAL = re.compile(
    r"否认|否决|无权|未|没|并非|并无|并不|不(?:含|再|曾|成立|能|予|属|同意|得|适用|包括)|例外|除外|"
    r"\b(?:no|not|never|neither|without|denied|except|unless|instead)\b",
    re.I,
)
_LIMIT = re.compile(
    r"并非|非但|没|无|不|未|非因|非经|否认|否决|仅|除外|除非|除[^。！？\n]{1,16}(?:以外|之外)|限制|少数|只|须|应当|惟独|唯独|反倒|"
    r"但|却|而非|尚|拒绝|暂缓|暂停|终止|搁置|条件|范围|口径|前提|限于|上限|下限|部分|不足|"
    r"计划|建议|拟于|拟将|批准|获准|同意|执行|落实|预计|不能|也许|可能|似乎|据说|大约|仍待|待核|记错|疑问|据传|偏差|缺乏|存疑|到期|生效|试行|"
    r"以后|以前|截至|起初|后来|当年|去年|今年|事后|补记|(?:\d|[〇零一二三四五六七八九十两]){1,20}(?:年|月|日|时|万元|元|户|人|项|吨|亩|%|％)|"
    r"\b(?:no|not|never|without|unless|only|except|excluded?|instead|rather|despite|against|but|whereas|although|may|might|planned|proposed|before|after|since|until|denied|pending|subject to|(?:19|20)\d\d)\b",
    re.I,
)
_END = re.compile(r"""(?:[。！？；!?;]+[’”」』"']*|[.](?=\s|$)|\r?\n+)""")
_QUOTES = (("“", "”"), ("‘", "’"), ("「", "」"), ("『", "』"), ('"', '"'))
_TABLE = re.compile(r"续表|单位\s*[:：]|表注|脚注|^[ \t]*[|｜]|[|｜\t].*[|｜\t]", re.M)
_TOO_SMALL = "当前预算不足以同时保留原文和出处。请提高 max_bytes 后按原范围重试。"
_CURSOR = "检索条件、权限、稿本或结果已变化。请保留原筛选并从第一页重新检索。"


def _quoted(text):
    """Protect the outermost quote, including nested Chinese quotation marks."""
    for left, right in _QUOTES:
        if left not in text and right not in text:
            continue
        depth = 0
        start = 0
        for mark in re.finditer(f"[{left}{right}]", text):
            if depth and mark[0] == right:
                depth -= 1
                if not depth:
                    yield start, mark.end()
            elif mark[0] == left:
                if not depth:
                    start = mark.start()
                depth += 1
            else:
                # The opening mark may be in the previous chunk.
                yield 0, mark.end()
        if depth:
            yield start, len(text)


def _ranges(text, terms, *, keep_whole=False, repeats=None, cue_only=False):
    """Keep every distinct sentence. A missing keyword is not proof of irrelevance.

    Only adjacent, byte-identical runs can be shortened. Keep the first
    sentence, its length and multiplicity. The following span starts at its
    real offset, not immediately after a fictitious concatenation. Quotes,
    matches (even spanning sentences) and arbitrary semantic hits stay intact.
    """
    if keep_whole or len(text) <= 220 or _TABLE.search(text) or TABLE_CAPTION.search(text):
        return [(0, text)]
    protected = list(_quoted(text))
    literal = False
    for term in terms:
        if term:
            # Consider overlapping hits too (e.g. a repeated multi-sentence query).
            for m in re.finditer("(?=(" + re.escape(term) + "))", text, re.I):
                literal = True
                protected.append(m.span(1))
                if len(protected) > 256:
                    return [(0, text)]
    if not literal and not cue_only:
        return [(0, text)]
    runs = []
    start = 0
    for m in _END.finditer(text):
        end = m.end()
        sentence = text[start:end]
        if runs and runs[-1][1] == sentence:
            runs[-1][2] += 1
        else:
            runs.append([start, sentence, 1])
        start = end
    pieces = []
    previous = 0
    for start, value, n in runs:
        if n < 3 or len(value) * (n - 1) < 64:
            continue
        end = start + n * len(value)
        if (
            _CHANGE.search(value)
            or _LIMIT.search(value)
            or any(a < end and b > start for a, b in protected)
            or re.search(r"[0-9：:\r\n]", value)
        ):
            continue
        pieces.append((previous, text[previous : start + len(value)]))
        if repeats is not None:
            repeats.append((start, len(value), n))
        previous = end
    if previous < len(text):
        pieces.append((previous, text[previous:]))
    return pieces


def utterances(text, speaker):
    """The line offsets survive intervening speakers. Never manufacture adjacency."""
    if not speaker:
        return [(0, text)]
    ranges = []
    begin = None
    pos = 0
    for line in text.splitlines(keepends=True):
        if header := _header(line):
            if begin is not None:
                ranges.append((begin, text[begin:pos]))
                begin = None
            if header[0] == speaker:
                begin = pos
        pos += len(line)
    if begin is not None:
        ranges.append((begin, text[begin:]))
    return ranges


def document(cat, info):
    item = dict(
        relative_path=info["relative_path"],
        edition=info["edition"],
        revision=info["revision"],
        layout=cat.layout(info),
        source_tier="working_draft" if info.get("draft_basis") else info["source_tier"],
    )
    for key in ("draft_basis", "source_notice", "review_version", "author_or_role", "year_or_date"):
        if info.get(key):
            item[key] = info[key]
    if info["state"] != "original" and info["edition"] != "confirmed":
        item["state"] = info["state"]
    title = info.get("title")
    if title and title != info["relative_path"].rsplit("/", 1)[-1].rsplit(".", 1)[0]:
        item["title"] = title
    return item


def _row(info, source, terms, rank, kind, *, speaker=None, questions=(), alias=False, checked=()):
    text = source["content"]
    whole = bool(
        speaker
        or checked
        or alias
        or info.get("source_tier") in {"cleaned_transcript", "raw_transcript"}
        or keep_pdf_context(info["relative_path"], source["location"], text, caption_only=True)
    )
    # If a hit was reached by a question that has no exact textual anchor,
    # preserve its full context. A different question must not hide that hit.
    if not whole and any(terms[i - 1].casefold() not in text.casefold() for i in questions):
        whole = True
    spans = []
    repeats = []
    for base, raw in utterances(text, speaker):
        spans.extend(
            (base + offset, value)
            for offset, value in _ranges(
                raw, terms, keep_whole=whole, repeats=repeats, cue_only=kind == "check"
            )
            if value
        )
    check(spans, CHANGED)
    entry = dict(rank=rank, chunk_index=source["chunk_index"], location=source["location"], segments=spans)
    if repeats:
        entry["repeats"] = repeats
    if kind != "match":
        entry["kind"] = kind
    if questions:
        entry["questions"] = questions
    if alias:
        entry["alias"] = True
    if source.get("segment_id"):
        entry["segment_id"] = source["segment_id"]
    if source.get("section") and source["section"] not in ("忠实校对稿", entry.get("segment_id")):
        entry["section"] = source["section"]
    if checked:
        entry["verified_pages"] = [{k: r[k] for k in ("start", "end", "page", "printed")} for r in checked]
    if speaker:
        entry["speaker_filtered"] = True
    if not speaker and sum(len(x[1]) for x in spans) < len(text):
        entry.update(excerpt=True, chunk_chars=len(text))
    if any(_CHANGE.search(t) or _LIMIT.search(t) for _, t in spans):
        entry["check_context"] = True
    return entry


def _citations(cat, info, source):
    if info["edition"] != "original":
        return []
    return scan_pages.verified(
        cat.s.engine, cat.kb, cat.project, info["relative_path"], info["doc_id"], source, positions=True
    )


def _context_rows(cat, info, ids, terms, rank):
    """Bounded, same-edition cue check. It adds neither a source nor a ranked hit."""
    count = info["chunk_count"]
    if count <= len(ids):
        return [], 0, []
    # Skip rather than transfer private annotations. On long sources check
    # the immediate next two chunks plus the end; say what remains unchecked.
    positions = (
        set(range(count))
        if count <= 36
        else ({i + j for i in sorted(ids)[:12] for j in (1, 2) if i + j < count} | {count - 1})
    )
    pending = sorted(positions - ids)
    rows = []
    leads = []
    covered = 0
    for block in _blocks(pending):
        # Release the index lock before checking an OCR page or its note.
        for record in list(_chunks(cat, info, focus=block)):
            if record.get("unavailable") or not record.get("content") or record["section"] == "历史识别稿":
                continue
            covered += 1
            value = record["content"]
            near = record["chunk_index"] - 1 in ids
            if not _CHANGE.search(value):
                if not _LIMIT.search(value):
                    continue
                anchored = any(q and q.casefold() in value.casefold() for q in terms)
                if not anchored:
                    denial = _DENIAL.search(value)
                    if not near and not denial:
                        continue
                    # A weak cue in a long, unranked neighbour (e.g. the
                    # next appendix mentioning dates) is a reading pointer,
                    # not grounds to deliver unrelated pages. Explicit
                    # corrections, denials and short replies travel in full.
                    if len(value) > 220 and (not near or not denial):
                        leads.append(record["chunk_index"])
                        continue
            if info["edition"] == "confirmed":
                record["segment_id"] = record["section"]
            rows.append(_row(info, record, terms, rank, "check", checked=_citations(cat, info, record)))
    return rows, max(0, count - len(ids) - covered), leads


def _blocks(indices):
    if indices:
        start = stop = indices[0]
        for i in indices[1:]:
            if i != stop + 1:
                yield start, stop
                start = i
            stop = i
        yield start, stop


@dataclass
class Ranked:
    """The keys are internal. Only the pins and coordinates go over MCP."""

    cat: object
    terms: list
    speaker: str | None
    raw: dict
    rows: dict
    valid: dict

    def build(self, selected, ranked, grouped):
        chosen = {canonical(uid[0]): n for n, uid in enumerate(selected, 1)}
        leaders = {uid: n for n, uid in enumerate(selected, 1)}
        docs = {}
        refs = {}
        hits = []
        others = defaultdict(list)
        matched = defaultdict(set)
        selected_turns = {
            (uid[0], self.raw[uid].segment_id): n for uid, n in leaders.items() if self.raw[uid].segment_id
        }
        for uid in ranked:
            h = self.raw[uid]
            rank = leaders.get(uid)
            if not rank:
                if grouped:
                    rank = chosen.get(canonical(uid[0]))
                elif h.segment_id:
                    rank = selected_turns.get((uid[0], h.segment_id))
            if not rank:
                continue
            info = self.valid[self.cat.project, h.relative_path]
            ref = refs.setdefault(h.relative_path, f"d{len(refs) + 1}")
            if ref not in docs:
                docs[ref] = document(self.cat, info)
            matched[ref].add(h.chunk_index)
            kind = "match" if uid in leaders else "related"
            record = self.rows[uid]
            row = _row(
                info,
                vars(h),
                self.terms,
                rank,
                kind,
                speaker=self.speaker,
                questions=record["questions"],
                alias=record["alias"],
                checked=[] if self.speaker else _citations(self.cat, info, vars(h)),
            )
            row["ref"] = ref
            if kind == "match":
                hits.append(row)
            else:
                others[rank].append(row)
        # Keep the primary ranking. For each source, move correction leads
        # ahead of repetitions when spending the remaining page budget.
        for ref, d in docs.items():
            if self.speaker:
                continue
            info = self.valid[self.cat.project, d["relative_path"]]
            rank = next(
                r["rank"]
                for r in hits
                if r["ref"] == ref
                or canonical(d["relative_path"]) == canonical(docs[r["ref"]]["relative_path"])
            )
            extra, left, leads = _context_rows(self.cat, info, matched[ref], self.terms, rank)
            if leads:
                d["review_chunks"] = leads
            if left:
                d["unchecked_chunks"] = left
            for r in extra:
                r["ref"] = ref
                others[rank].append(r)
        groups = [
            sorted(others[n], key=lambda r: not r.get("check_context")) for n in range(1, len(selected) + 1)
        ]
        hits.extend(h for _, h in delivery.rounds(groups))
        self.cat.validate(set(refs))
        self.cat.s.ensure()
        return docs, hits


def unpack_hits(page):
    """Resolve the per-page dictionary only for the local delivery receipt."""
    for row in page["hits"]:
        doc = page["documents"][row["ref"]]
        yield dict(doc, kb=page["kb"], **row)


def _slice(pieces, start, count):
    """Split at original Unicode code points. Never join non-adjacent spans."""
    result = []
    for offset, text in pieces:
        if start >= len(text):
            start -= len(text)
            continue
        part = text[start : start + count]
        if part:
            result.append((offset + start, part))
        count -= len(part)
        if not count:
            break
        start = 0
    return result


def _focus(row, terms, path):
    """Deliver the actual hit before its background if a plain paragraph must
    span pages. This permutation is independent of page size. A larger budget
    on resumption therefore cannot repeat or skip any character.
    """
    spans = row["segments"]
    if (
        len(spans) != 1
        or row.get("verified_pages")
        or row.get("speaker_filtered")
        or row.get("repeats")
        or row.get("segment_id")
    ):
        return spans
    offset, text = spans[0]
    if (
        _TABLE.search(text)
        or TABLE_CAPTION.search(text)
        or keep_pdf_context(path, row["location"], text, caption_only=True)
    ):
        return spans
    anchors = [m.span() for term in terms if term and (m := re.search(re.escape(term), text, re.I))]
    enclosing = [a for a, b in _quoted(text) if any(a <= start and end <= b for start, end in anchors)]
    if not anchors and row.get("kind") != "check":
        return spans
    if changes := list(_CHANGE.finditer(text)):
        anchors.append(changes[-1].span())
    if not anchors:
        return spans
    ends = [m.end() for m in _END.finditer(text)]
    if not ends or ends[-1] < len(text):
        ends.append(len(text))
    priority = []
    rest = []
    if enclosing:
        # Keep short introductory attributions with an intra-quotation hit.
        # Do not charge a long preamble to the first page. All slices retain
        # their actual offsets and the source still requires verification.
        first = min(enclosing)
        if first < 24:
            priority.append((0, first + 1))
    for start, end in sorted(anchors):
        # Avoid spending a tiny page on the beginning of a very long run-on
        # sentence. Leave enough original context on both sides of the term.
        lo, hi = bisect_right(ends, start), bisect_right(ends, end - 1)
        left = max(ends[lo - 1] if lo else 0, start - 36)
        right = min(ends[hi], end + 64)
        if priority and left <= priority[-1][1]:
            priority[-1] = (priority[-1][0], max(right, priority[-1][1]))
        else:
            priority.append((left, right))
    last = 0
    for left, right in priority:
        if last < left:
            rest.append((last, left))
        last = right
    if last < len(text):
        rest.append((last, len(text)))
    if not rest or rest[0][0] >= last:
        return spans
    return [(offset + a, text[a:b]) for a, b in priority + rest]


def _natural_cut(pieces, begin, limit):
    """Prefer a complete sentence or a span boundary, avoiding tiny pages."""
    tail = _slice(pieces, begin, limit + 1)
    used = best = 0
    for _, part in tail:
        if used + len(part) <= limit:
            best = used + len(part)
        else:
            for m in _END.finditer(part):
                if used + m.end() <= limit:
                    best = used + m.end()
        used += len(part)
    return best if best and best * 3 >= limit else limit


def _local_checks(part):
    """Only label checked words visible on this page. A split quote stays a tentative lead."""
    checked = part.pop("verified_pages", ())
    for r in checked:
        for start, value in part["segments"]:
            end = start + len(value)
            if start <= r["start"] and r["end"] <= end:
                part.setdefault("verified_pages", []).append(r)
                break
            if r["start"] < end and r["end"] > start:
                part.setdefault("split_page_checks", []).append(r)
                break


@dataclass
class _Fragment:
    """Cursor positions count delivered characters, never source offsets."""

    row: dict
    doc: dict
    terms: list
    position: int
    begin: int
    remaining: int

    @cached_property
    def pieces(self):
        return _focus(self.row, self.terms, self.doc["relative_path"])

    @cached_property
    def quotes(self):
        return [(pos + lo, pos + hi) for pos, t in self.row["segments"] for lo, hi in _quoted(t)]

    def part(self, count):
        if not self.begin and count == self.remaining:
            return self.row
        part = dict(self.row, segments=sorted(_slice(self.pieces, self.begin, count)), excerpt=True)
        if self.pieces is not self.row["segments"]:
            part["focus_first"] = True
        if any(
            pos < stop and start < pos + len(t) and not (pos <= start and stop <= pos + len(t))
            for start, stop in self.quotes
            for pos, t in part["segments"]
        ):
            part["quote_excerpt"] = True
        _local_checks(part)
        for offset, width, times in part.pop("repeats", ()):
            if any(pos < offset + width <= pos + len(t) for pos, t in part["segments"]):
                part.setdefault("repeats", []).append((offset, width, times))
        if self.begin:
            part["continued"] = True
        if count < self.remaining:
            part["continues"] = True
        return part


def ranked_page(
    payload, docs, rows, *, salt, questions, receipt, max_bytes, max_chars, cursor, exact_phrase=None
):
    """Lossless pagination of all selected excerpts including same-source checks."""
    check(type(max_bytes) is int and 1024 <= max_bytes <= 60000, "max_bytes 请填写 1024 至 60000。")
    if max_chars is not None:
        check(type(max_chars) is int and 1500 <= max_chars <= 60000, "max_chars 请填写 1500 至 60000。")
    signature = fingerprint([salt, payload, docs, rows])

    def token(i, char):
        return f"{fingerprint([signature, i, char])[:24]}:{i}:{char}"

    index = begin = 0
    if cursor is not None:
        match = isinstance(cursor, str) and re.fullmatch(r"[a-f0-9]{24}:(\d{1,10}):(\d{1,10})", cursor)
        check(match, _CURSOR)
        index, begin = map(int, match.groups())
        check(index < len(rows) and token(index, begin) == cursor, _CURSOR)
    length = [sum(len(text) for _, text in row["segments"]) for row in rows]
    checks = [0] * (len(rows) + 1)
    for j in range(len(rows) - 1, -1, -1):
        checks[j] = checks[j + 1] + int(bool(rows[j].get("check_context")))
    total = payload["selected_count"]
    start = min(total, index + int(bool(begin)))
    budget = max_bytes - (size({"delivery_id": "0" * 32}) - 1 if receipt else 0)

    def fits(page):
        encoded = pack(page)
        return (max_chars is None or len(encoded) <= max_chars) and len(encoded.encode()) <= budget

    base = dict(payload, detail="brief", offset=start, documents={}, hits=[], total_fragments=len(rows))

    def counters(page, i, char):
        delivered = min(total, i + int(bool(char))) - start
        page.update(
            delivered_count=delivered,
            omitted_count=total - start - delivered,
            delivered_fragments=len(page["hits"]),
            remaining_fragments=len(rows) - i,
            next_cursor=token(i, char) if i < len(rows) else None,
        )
        if checks[i]:
            page["pending_checks"] = checks[i]
        else:
            page.pop("pending_checks", None)
        if "interview" in page:
            page["interview"] = dict(page["interview"], not_visible=list(range(1, len(questions) + 1)))
        elif questions:
            page["not_visible"] = list(range(1, len(questions) + 1))
        return page

    result = counters(base, index, begin)

    def trial(fragment, count):
        item = fragment.part(count)
        dst = dict(result, hits=[*result["hits"], item])
        ref = item["ref"]
        if ref not in result["documents"]:
            dst["documents"] = {**result["documents"], ref: fragment.doc}
        if count == fragment.remaining:
            return counters(dst, fragment.position + 1, 0)
        return counters(dst, fragment.position, fragment.begin + count)

    for pos in range(index, len(rows)):
        row = rows[pos]
        doc = docs[row["ref"]]
        left = length[pos] - begin
        check(left > 0, _CURSOR)
        fragment = _Fragment(row, doc, [*questions, exact_phrase], pos, begin, left)
        page = trial(fragment, left)
        if not fits(page):
            if result["hits"]:
                break
            # Only optional bibliography metadata may be omitted. Never
            # discard a location, warning, edition or checked citation.
            optional = {"title", "author_or_role", "year_or_date"}
            if optional.intersection(doc):
                fragment.doc = {k: v for k, v in doc.items() if k not in optional}
                fragment.doc["bibliography_omitted"] = True
                page = trial(fragment, left)
            if not fits(page):
                low, high = 0, min(left - 1, max_bytes)
                while low < high:
                    n = (low + high + 1) // 2
                    if fits(trial(fragment, n)):
                        low = n
                    else:
                        high = n - 1
                if not low:
                    if max_chars is not None and len(pack(trial(fragment, 1))) > max_chars:
                        check(False, _TOO_SMALL.replace("max_bytes", "max_chars"))
                    check(False, _TOO_SMALL)
                natural = trial(fragment, _natural_cut(fragment.pieces, begin, low))
                result = natural if fits(natural) else trial(fragment, low)
                break
        result = page
        begin = 0
    # Report literal visibility separately from which question retrieved a
    # chunk. An answer to a semantic question need not repeat its wording.
    if questions:
        shown = [text.casefold() for h in result["hits"] for _, text in h["segments"]]
        missing = [i + 1 for i, q in enumerate(questions) if not any(q.casefold() in s for s in shown)]
        (result.get("interview") or result)["not_visible"] = missing
    if not rows and not fits(result):
        # Preserve the explanation and next action before an optional example.
        result.pop("recovery", None)
    check(fits(result), _TOO_SMALL)
    if result["next_cursor"]:
        check(result["hits"], _TOO_SMALL)
        hints = []
        next_index = int(result["next_cursor"].split(":")[1])
        for row in rows[next_index:]:
            if row["ref"] not in result["documents"]:
                continue
            hints.append([row["ref"], row["chunk_index"]])
            if not fits(dict(result, pending_chunks=hints)):
                hints.pop()
                break
            if len(hints) == 8:
                break
        if hints:
            result["pending_chunks"] = hints
    return result
