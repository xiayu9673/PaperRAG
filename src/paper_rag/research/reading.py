"""Bounded, version-pinned reading. Cursors are local to one project session."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from itertools import zip_longest

from paper_rag import scan_pages
from paper_rag.evidence_resolver import canonical
from paper_rag.evidence_store import check, fingerprint
from paper_rag.feedback import InputProblem
from paper_rag.pdf_worker import pdf_task
from paper_rag.research.catalog import CHANGED, MISSING
from paper_rag.review_rules import effective_terms
from paper_rag.review_text import _header

BUDGET = 8192


def pack(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def size(obj):
    return len(pack(obj).encode("utf-8"))


def page(payload, key, rows, max_bytes=BUDGET, cursor=None, salt=""):
    """Return complete records only. Never lose the final row to header growth."""
    check(1024 <= max_bytes <= 60000, "返回上限应在 1024 至 60000 字节之间。")
    signature = fingerprint([salt, payload, rows])[:24]
    start = 0
    if cursor:
        m = re.fullmatch(r"([a-f0-9]{24}):(\d{1,10})", cursor)
        check(m and m[1] == signature, "结果已变动，请从第一页重新读取。")
        start = int(m[2])
        check(start < len(rows), "没有这页内容。")
    body = dict(payload, total=len(rows), offset=start, next_cursor=None)
    body[key] = []
    left = max_bytes - size(body) - 110
    for item in rows[start:]:
        cost = size(item) + 1
        if left < cost:
            check(body[key], "单条结果超过当前预算，请提高 max_bytes 或缩小范围。")
            body["next_cursor"] = f"{signature}:{start + len(body[key])}"
            break
        left -= cost
        body[key].append(item)
    check(size(body) <= max_bytes, "结果超出预算，请缩小范围。")
    return body


def pin(info):
    return {k: info[k] for k in ("kb", "relative_path", "edition", "revision")}


def glossary(cat, rel=None):
    rows = cat.s.db.list_cleaning_rules(cat.project)
    terms = [
        dict(
            canonical=x["canonical_value"],
            alias=x["source_pattern"],
            kind=x["kind"],
            scope="file" if x["relative_path"] else "project",
            rel_path=x["relative_path"],
        )
        for x in rows
        if x["enabled"]
        and x["confirmed_by_human"]
        and x["rule_type"] == "entity_glossary"
        and x["kind"] != "speaker"
    ]
    return effective_terms(terms, rel or "")


class Prepared:
    def __init__(self, index, revisions):
        self.index, self.revisions = index, revisions

    def search(self, **params):
        return self.index.search(prepared=self.revisions, **params)


def catalog_rows(cat, topic=None, sub_kb=None, keyword=None):
    names = set(cat.names(topic, sub_kb, keyword))
    if cat.project:
        for item in cat.s.engine.list_live_files(kb="primary", project=cat.project, sub_kb=sub_kb):
            rel = item["relative_path"]
            if not keyword or keyword.casefold() in rel.casefold():
                names.add(rel)
    return sorted(names)


def sources(
    cat, topic=None, sub_kb=None, keyword=None, offset=0, limit=60, cursor=None, max_bytes=BUDGET
):
    check(0 <= offset and 1 <= limit <= 200, "请核对起始位置和每页数量。")
    names = catalog_rows(cat, topic, sub_kb, keyword)
    docs = [cat.status(rel) for rel in names[offset : offset + limit]]
    end = offset + len(docs)
    result = page(
        dict(
            project=cat.project,
            kb=cat.kb,
            total_count=len(names),
            next_offset=end if end < len(names) else None,
        ),
        "documents",
        docs,
        max_bytes,
        cursor,
        [cat.s.binding, names],
    )
    if result["next_cursor"]:
        # The next offset is also usable by clients that do not persist cursor strings.
        result["next_offset"] = offset + result["offset"] + len(result["documents"])
    return result


def search(
    cat,
    query="",
    *,
    queries=None,
    topic=None,
    sub_kb=None,
    top_k=6,
    mode="hybrid",
    doc_filter=None,
    tag=None,
    clean_status=None,
    exact_phrase=None,
    rerank=None,
    edition="auto",
    group_by_source=True,
    detail="compact",
    exclude_doc_filter=None,
    source_tier=None,
    speaker=None,
    use_glossary_aliases=False,
    max_bytes=BUDGET,
    cursor=None,
):
    questions = list(dict.fromkeys(x.strip() for x in [query, *(queries or [])] if x and x.strip()))
    check(
        1 <= len(questions) <= 6 and all(len(q) <= 4096 for q in questions),
        "请提供一至六种问法，每种最多 4096 字。",
    )
    check(1 <= top_k <= 50 and mode in ("keyword", "semantic", "hybrid"), "请核对检索方式和数量。")
    check(
        detail in ("compact", "full") and edition in ("auto", "confirmed", "original"),
        "请核对版本或输出方式。",
    )
    excluded = [p.strip().casefold() for p in re.split("[,，]", exclude_doc_filter or "") if p.strip()]
    valid, prepared, skipped = {}, {}, Counter()
    cat.prefetch()
    for rel in cat.names(topic, sub_kb):
        if any(x in rel.casefold() for x in excluded):
            skipped["excluded"] += 1
            continue
        try:
            d = cat.inspect(rel, edition)
        except (InputProblem, OSError):
            skipped["unavailable"] += 1
            continue
        if source_tier and source_tier != d["source_tier"]:
            continue
        key = (cat.project, rel)
        if d["edition"] == "confirmed":
            prepared[key] = d["review_version"], ""
        valid[key] = d

    opts = dict(
        mode=mode,
        top_k=min(50, top_k * 3 if group_by_source or speaker else top_k),
        tag=tag,
        doc_filter=doc_filter,
        exact_phrase=exact_phrase,
        rerank=rerank,
    )
    if cat.project:
        find = cat.s.engine.search_primary
        opts.update(
            project=cat.project,
            sub_kb=sub_kb,
            clean_status=clean_status,
            review_index=Prepared(cat.s.index, prepared),
        )
    else:
        find = cat.s.engine.search_theory
        opts.update(topic=topic)
    # Term expansion is file scoped and never changes an exact phrase or the stored text.
    aliases = defaultdict(set)
    if use_glossary_aliases and cat.project and not exact_phrase:
        terms = cat.s.db.list_cleaning_rules(cat.project)
        allowed = [
            dict(
                canonical=x["canonical_value"],
                alias=x["source_pattern"],
                kind=x["kind"],
                scope="file" if x["relative_path"] else "project",
                rel_path=x["relative_path"],
            )
            for x in terms
            if x["enabled"]
            and x["confirmed_by_human"]
            and x["kind"] != "speaker"
            and x["rule_type"] == "entity_glossary"
            and x["source_pattern"]
        ]
        for key, d in valid.items():
            if d["edition"] != "original" or d["source_tier"] not in ("raw_transcript", "unclassified"):
                continue
            for term in effective_terms(allowed, key[1]):
                for qi, question in enumerate(questions):
                    if term["canonical"] and term["canonical"] in question:
                        aliases[qi, question.replace(term["canonical"], term["alias"])].add(key)
    hits, failures, per_query = {}, [], []
    jobs = [(i, q, set(valid), False) for i, q in enumerate(questions)]
    jobs.extend((i, q, keys, True) for (i, q), keys in list(aliases.items())[:12])
    if len(aliases) > 12:
        skipped["alias_limit"] = len(aliases) - 12
    for qi, q, keys, expanded in jobs:
        if not keys:
            continue
        try:
            batch = find(
                q,
                source_keys=keys,
                **(opts | ({"mode": "keyword", "rerank": False} if expanded else {})),
            )
        except (InputProblem, OSError, ValueError, RuntimeError):
            failures.append(dict(query=qi + 1, alias=expanded))
            continue
        ranked = []
        for h in batch:
            key = h.project or "", h.relative_path
            check(key in keys, MISSING)
            d = valid[key]
            check(
                d["source_version"] == h.source_revision
                and (h.review_version or "") == d["review_version"],
                CHANGED,
            )
            if h.section in ("批注", "笔记") or "[批注 " in h.content:
                skipped["private_note"] += 1
                continue
            if speaker:
                # Author metadata and a second person's adjacent statement
                # must not turn into evidence for the requested speaker.
                active = False
                utterance = []
                for line in h.content.splitlines():
                    parsed = _header(line)
                    if parsed:
                        active = parsed[0] == speaker
                    if active:
                        utterance.append(line)
                if not utterance or (exact_phrase and exact_phrase not in "\n".join(utterance)):
                    skipped["speaker_not_confirmed"] += 1
                    continue
            uid = (h.relative_path, d["revision"], h.segment_id or h.chunk_index)
            if uid not in hits:
                text = "\n".join(utterance) if speaker else h.content
                cap = 380 if detail == "compact" else 1600
                needle = exact_phrase or q
                pos = max(0, text.casefold().find(needle.casefold()))
                left = min(max(pos - cap // 3, 0), max(0, len(text) - cap))
                hits[uid] = dict(
                    **pin(d),
                    title=d["title"],
                    source_tier=d["source_tier"],
                    state=d["state"],
                    location=h.location,
                    chunk_index=h.chunk_index,
                    segment_id=h.segment_id or "",
                    text=text[left : left + cap],
                    truncated=len(text) > cap,
                    questions=[],
                    alias=False,
                )
            item = hits[uid]
            if qi + 1 not in item["questions"]:
                item["questions"].append(qi + 1)
            item["alias"] |= expanded
            ranked.append(uid)
        per_query.append(ranked)

    ranked = list(dict.fromkeys(k for group in zip_longest(*per_query) for k in group if k is not None))
    pick, seen = [], set()
    for uid in ranked:
        key = canonical(uid[0])
        if not group_by_source or key not in seen:
            pick.append(hits[uid])
        seen.add(key)
    chosen = pick[:top_k]
    if group_by_source:
        counts = Counter(canonical(x["relative_path"]) for x in hits.values())
        for x in chosen:
            x["matching_fragments"] = counts[canonical(x["relative_path"])]
    for d in chosen:
        info = valid[cat.project, d["relative_path"]]
        d.update(author_or_role=info["author_or_role"], year_or_date=info["year_or_date"])
    cat.validate({x["relative_path"] for x in chosen})
    return page(
        dict(
            project=cat.project,
            query_count=len(questions),
            candidates=len(hits),
            sources=len({canonical(x["relative_path"]) for x in chosen}),
            skipped=dict(skipped),
            failed=failures,
            partial=bool(failures or skipped),
            next_action="仅为候选，请用 get_chunk_context 展开原文并核对版本。",
        ),
        "hits",
        chosen,
        max_bytes,
        cursor,
        [cat.s.binding, questions],
    )


def _chunks(
    cat, info, *, start=0, limit=None, page_start=None, page_end=None, section=None, focus=None
):
    store = cat.s.index.store if info["edition"] == "confirmed" else cat.raw
    sql = """SELECT c.chunk_id,c.chunk_index,c.content,c.section,c.location,
                    c.page_start,c.page_end,c.line_start,c.line_end
               FROM chunks c JOIN documents d ON d.doc_id=c.doc_id
              WHERE c.doc_id=? AND d.project=? AND d.relative_path=? AND d.file_hash=?"""
    params = [info["doc_id"], cat.project, info["relative_path"], info["source_version"]]
    if page_start is not None or page_end is not None:
        check(
            (page_start is None or page_start > 0)
            and (page_end is None or page_end > 0)
            and (page_start or 1) <= (page_end or 10**8),
            "请核对起止页。",
        )
        sql += " AND coalesce(c.page_end,c.page_start)>=? AND c.page_start<=?"
        params += [page_start or 1, page_end or 10**8]
    if section:
        sql += " AND c.section=?"
        params.append(section)
    if focus is not None:
        sql += " AND c.chunk_index BETWEEN ? AND ?"
        params.extend(focus)
    sql += " ORDER BY coalesce(c.page_start,2147483647), c.chunk_index LIMIT ? OFFSET ?"
    params += [limit if limit is not None else -1, start]
    with store._lock:
        for row in store._conn.execute(sql, params):
            entry = dict(row)
            if entry["section"] in ("批注", "笔记") or "[批注 " in entry["content"]:
                entry.update(content="〔私人批注或笔记，未交付〕", section="未交付")
            yield entry


@pdf_task
def bookmarks(path):
    import pymupdf

    with pymupdf.open(path) as doc:
        return [(level, title[:160], pg) for level, title, pg in doc.get_toc() if 0 < pg <= len(doc)]


def outline(cat, info, max_bytes=BUDGET, cursor=None):
    sections = []
    previous = ""
    cfg = (
        cat.s.engine.config.theory_chunking
        if cat.kb == "theory"
        else cat.s.engine.config.primary_chunking
    )
    toc = {}
    if info["relative_path"].lower().endswith(".pdf"):
        toc = {
            pg: (level, title)
            for level, title, pg in bookmarks(cat.s.path(cat.kb, info["relative_path"]))
        }
    last, level, label = None, None, ""
    for position, r in enumerate(_chunks(cat, info)):
        if r["page_start"] != last and r["page_start"] in toc:
            level, label = toc[r["page_start"]]
        last = r["page_start"]
        section = (label or r["section"] or "") if r["section"] != "按页补扫" else "按页补扫"
        if (
            not sections
            or sections[-1]["section"] != section
            or (section == "按页补扫" and sections[-1]["page_start"] != r["page_start"])
        ):
            sections.append(
                dict(
                    section=section,
                    level=level,
                    origin="bookmark" if label and section == label else "indexed",
                    start_chunk=position,
                    page_start=r["page_start"],
                    count=0,
                    estimated_chars=0,
                )
            )
            previous = ""
        blk = sections[-1]
        blk["count"] += 1
        blk["page_end"] = r["page_end"] or r["page_start"]
        text = r["content"]
        overlap = next(
            (
                j
                for j in range(min(cfg.chunk_overlap, len(previous), len(text)), 0, -1)
                if previous.endswith(text[:j])
            ),
            0,
        )
        blk["estimated_chars"] += len(text) - overlap
        previous = text
    return page(
        dict(
            document=info,
            estimated_chars=sum(x["estimated_chars"] for x in sections),
            order="按页序和连续章节排列。start_chunk 是本目录的阅读位置。",
        ),
        "sections",
        sections,
        max_bytes,
        cursor,
    )


def _physical_pages(cat, info, first, last, start, limit):
    # A single index chunk can span multiple PDF pages. Reading it back for one
    # selected page would import unrelated words from the next physical page.
    from paper_rag.page_ocr import record
    from paper_rag.reading import _page_bodies

    rel = info["relative_path"]
    path = cat.s.path(cat.kb, rel)
    first = 1 if first is None else first
    last = info["page_count"] if last is None else last
    check(0 < first <= last <= info["page_count"], "请按 PDF 实际页数选择范围。")
    first += start
    check(first <= last, MISSING)
    stop = min(last, first + limit)
    extra = record(cat.s.db.page_ocr_record(cat.kb, cat.project, rel), info["source_version"]).get(
        "texts", {}
    )
    pages = []
    for p, text in enumerate(_page_bodies(path, first, stop), first):
        supplement = extra.get(str(p))
        if supplement:
            text = (text + "\n" + supplement).strip()
        pages.append(
            dict(
                chunk_index=None,
                page_start=p,
                page_end=p,
                location=f"PDF 第 {p} 页",
                section="含按页补扫" if supplement else "原页",
                content=text or "〔本页未提取到文字〕",
            )
        )
    return pages


def _bookmark_page_range(cat, info, section_filter: str) -> tuple[int, int] | None:
    """Resolve a PDF bookmark section title (as emitted by outline()) to its physical page range."""
    if not info["relative_path"].lower().endswith(".pdf") or not info.get("page_count"):
        return None
    toc_list = bookmarks(cat.s.path(cat.kb, info["relative_path"]))
    if not toc_list:
        return None
    toc = {pg: (level, title) for level, title, pg in toc_list}
    spans: list[tuple[str, int, int]] = []
    last, label = None, ""
    for r in _chunks(cat, info):
        if r["page_start"] != last and r["page_start"] in toc:
            _, label = toc[r["page_start"]]
        last = r["page_start"]
        sec = (label or r["section"] or "") if r["section"] != "按页补扫" else "按页补扫"
        p_start = r["page_start"] or 1
        p_end = r["page_end"] or p_start
        if not spans or spans[-1][0] != sec:
            spans.append((sec, p_start, p_end))
        else:
            prev_sec, prev_s, prev_e = spans[-1]
            spans[-1] = (prev_sec, min(prev_s, p_start), max(prev_e, p_end))
    # Exact match first, then whitespace-collapsed match (e.g., "摘要" matches "摘  要")
    for sec, ps, pe in spans:
        if sec == section_filter:
            return ps, pe
    norm_target = re.sub(r"\s+", "", section_filter).casefold()
    for sec, ps, pe in spans:
        if re.sub(r"\s+", "", sec).casefold() == norm_target:
            return ps, pe
    # Fallback directly to raw PDF TOC entries if a bookmark page was merged mid-chunk
    total_pages = int(info.get("page_count") or 0)
    for idx, (lvl, title, pg) in enumerate(toc_list):
        if title == section_filter or re.sub(r"\s+", "", title).casefold() == norm_target:
            end_pg = total_pages or pg
            for nxt_lvl, _, nxt_pg in toc_list[idx + 1 :]:
                if nxt_lvl <= lvl and nxt_pg > pg:
                    end_pg = nxt_pg - 1
                    break
            return pg, max(pg, end_pg)
    return None


def read(
    cat,
    info,
    *,
    start_chunk=0,
    limit=10,
    page_start=None,
    page_end=None,
    section_filter=None,
    chunk_index=None,
    window=2,
    max_bytes=BUDGET,
    cursor=None,
):
    check(0 <= start_chunk and 1 <= limit <= 30 and 0 <= window <= 10, "请核对阅读范围。")
    focus = None
    if chunk_index is not None:
        check(0 <= chunk_index < info["chunk_count"], MISSING)
        focus = (chunk_index - window, chunk_index + window)
        limit = window * 2 + 1
    if info["relative_path"].lower().endswith(".pdf") and (
        page_start is not None or page_end is not None
    ):
        check(not section_filter, "按物理页精读时请去掉章节筛选。")
        rows = _physical_pages(cat, info, page_start, page_end, start_chunk, limit)
    else:
        rows = list(
            _chunks(
                cat,
                info,
                start=start_chunk,
                limit=limit + 1,
                page_start=page_start,
                page_end=page_end,
                section=section_filter,
                focus=focus,
            )
        )
        if not rows and section_filter and focus is None:
            bm_range = _bookmark_page_range(cat, info, section_filter)
            if bm_range is not None:
                rows = _physical_pages(cat, info, bm_range[0], bm_range[1], start_chunk, limit)
    check(rows, "未在指定范围找到正文，请先查看文档目录。")
    if focus:
        target = next((x for x in rows if x["chunk_index"] == chunk_index), None)
        check(target, CHANGED)
        if target["section"] == "按页补扫":
            rows = [
                x
                for x in rows
                if x["section"] == "按页补扫" and x["page_start"] == target["page_start"]
            ]
        else:
            rows = [x for x in rows if x["section"] != "按页补扫"]
    parts = []
    for ch in rows[:limit]:
        verified = scan_pages.verified(
            cat.s.engine, cat.kb, cat.project, info["relative_path"], info["doc_id"], ch
        )
        text = ch.pop("content")
        width = max(50, min(1200, (max_bytes - 900) // 6))
        for start in range(0, len(text), width):
            parts.append(
                dict(
                    chunk_index=ch["chunk_index"],
                    location=ch["location"],
                    section=ch["section"],
                    page_start=ch["page_start"],
                    page_end=ch["page_end"],
                    offset=start,
                    text=text[start : start + width],
                    continues=start + width < len(text),
                    focus=ch["chunk_index"] == chunk_index,
                )
            )
        for citation in verified:
            parts.append(
                dict(
                    chunk_index=ch["chunk_index"],
                    verified_quote=citation["quote"],
                    verified_location=citation["label"],
                )
            )
    return page(
        dict(
            source=pin(info),
            next_start_chunk=start_chunk + limit if len(rows) > limit else None,
            order="有 next_cursor 时先续取本页，再用 next_start_chunk。",
        ),
        "parts",
        parts,
        max_bytes,
        cursor,
    )
