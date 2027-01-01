"""Bounded, version-pinned reading. Cursors are local to one project session."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from itertools import zip_longest

from paper_rag.resources import foreground
from paper_rag import scan_pages, source_roles
from paper_rag.evidence_resolver import canonical, relative
from paper_rag.platform_utils import check_unlinked
from paper_rag.store import RequestKeys
from paper_rag.evidence_store import check, fingerprint
from paper_rag.feedback import InputProblem, explain
from paper_rag.pdf_worker import pdf_task
from paper_rag.research.catalog import CHANGED, MISSING, allows_speaker
from paper_rag.research import delivery
from paper_rag.research.snippets import excerpt, keep_pdf_context
from paper_rag.review_rules import effective_terms
from paper_rag.review_text import _header

BUDGET = 8192


def pack(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def size(obj):
    return len(pack(obj).encode("utf-8"))


def page(payload, key, rows, max_bytes=BUDGET, cursor=None, salt="", *, extended=None, receipt=False):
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
    ranked = key == "hits" and "selected_count" in body
    if ranked:
        # Reserve enough digits before packing; keep the cursor tied to the
        # complete selection, independent of page size.
        body.update(delivered_count=len(rows), omitted_count=len(rows), delivered_sources=len(rows))
    left = max_bytes - size(body) - 110
    # Reserve the original ranked page first. The write-authorized Studio
    # connection appends a receipt after we return; direct readers do not.
    available = max_bytes - (size({"delivery_id": "0" * 32}) - 1 if receipt else 0)
    upgrades = []

    def counts(n, page_rows):
        return dict(delivered_count=n, omitted_count=len(rows)-start-n,
                    delivered_sources=len({canonical(h["relative_path"]) for h in page_rows}))

    for pos, item in enumerate(rows[start:], start):
        cost = size(item) + 1
        delta = 0
        if extended and pos in extended:
            whole = extended[pos]
            delta = size(whole) + 1 - cost
            if delta <= 0:
                item, cost = whole, cost + delta
        if left < cost:
            # The conservative header allowance may be larger than the
            # difference between a clipped fragment and the whole table.
            fits = False
            if ranked:
                proposed = [*body[key], item]
                next_page = f"{signature}:{pos + 1}" if pos+1 < len(rows) else None
                trial = dict(body, **counts(len(proposed), proposed), next_cursor=next_page)
                trial[key] = proposed
                fits = size(trial) <= available
            if not fits:
                check(body[key], "单条结果超过当前预算，请提高 max_bytes 或缩小范围。")
                body["next_cursor"] = f"{signature}:{start + len(body[key])}"
                break
        if delta > 0:
            upgrades.append((pos-start, delta, whole))
        left -= cost
        body[key].append(item)
    if ranked:
        body.update(counts(len(body[key]), body[key]))
    if upgrades:
        left = available - size(body)
        for pos, delta, whole in upgrades:
            if delta <= left:
                body[key][pos] = whole
                left -= delta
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


def empty_theory_hint(engine, topic, keyword):
    """Explain the selected theory folder without opening any field project."""
    if not topic:
        return {}
    try:
        root = engine.config.theory_dir
        name = relative(topic)
        folder = check_unlinked(root / name, root)
        if not folder.is_dir():
            return dict(empty_reason="no_directory", next_action="理论库没有这个子库，请核对 topic 和所选资料库。")
        if keyword and engine.theory_store.list_documents(topic=name):
            return dict(empty_reason="filtered", next_action="子库有文献，请核对 keyword 筛选条件。")
        if any(not p.name.startswith(".") for p in folder.iterdir()):
            return dict(empty_reason="no_match", next_action="目录有内容，请核对筛选条件和同步进度。")
        return dict(empty_reason="empty", next_action="理论子库目前为空。")
    except (OSError, ValueError, RuntimeError):
        return {}


def empty_primary_hint(engine, project, sub_kb, keyword):
    """Explain an empty list using authorized directory metadata, never file contents."""
    if not project or not sub_kb:
        return {}
    root = engine.config.resolve_primary_projects().get(project)
    if root is None:
        return {}
    try:
        name = relative(sub_kb)
        folder = check_unlinked(root / name, root)
        if not folder.is_dir():
            reason, hint = "no_directory", "当前项目没有这个子库，请核对项目与子库名称。"
        elif keyword and engine.primary_store.list_documents(project=project, sub_kb=name):
            reason, hint = "filtered", "子库有资料，但没有符合当前关键词的结果。可去掉关键词再查。"
        elif any(not p.name.startswith(".") for p in folder.iterdir()):
            reason, hint = "no_match", "目录下有文件或子目录。请检查筛选条件和同步状态。"
        else:
            reason, hint = "empty", "这个子库目前为空。"
        theory = engine.config.theory_dir
        result = dict(empty_reason=reason, next_action=hint)
        if reason in ("no_directory", "empty") and check_unlinked(theory / name, theory).is_dir():
            result["next_action"] += "理论库有同名目录，可用 list_theory_sources 并将 topic 设为该目录名。"
            if len(name.encode("utf-8")) <= 180:
                result["recovery"] = dict(code="check_library", action="先决定是否改查理论库。未读取该目录的文件。",
                                          example=dict(tool="list_theory_sources", arguments=dict(topic=name)))
        return result
    except (OSError, ValueError, RuntimeError):
        return {}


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
            **(empty_primary_hint(cat.s.engine, cat.project, sub_kb, keyword)
               if not names and cat.kb == "primary" else
               empty_theory_hint(cat.s.engine, topic, keyword) if not names else {}),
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


@foreground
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
    detail="auto",
    exclude_doc_filter=None,
    source_tier=None,
    speaker=None,
    use_glossary_aliases=False,
    max_bytes=BUDGET,
    receipt=False,
    cursor=None,
    cross_interview=False,
    exclude_drafts=None,
    general_brief=False,
    max_chars=None,
):
    questions = list(dict.fromkeys(x.strip() for x in [query, *(queries or [])] if x and x.strip()))
    check(
        1 <= len(questions) <= 6 and all(len(q) <= 4096 for q in questions),
        "请提供一至六种问法，每种最多 4096 字。",
    )
    brief_view = detail == "brief"
    if brief_view:
        from . import brief

        check(type(max_bytes) is int and 1024 <= max_bytes <= 60000, "max_bytes 请填写 1024 至 60000。")
        check(
            max_chars is None or type(max_chars) is int and 1500 <= max_chars <= 60000,
            "max_chars 请填写 1500 至 60000。",
        )
        cat.s.ensure()
    if cross_interview:
        from . import interviews
        check(cat.project and cat.kb == "primary", "跨访谈分查需要指定一手资料项目。")
        group_by_source = True
        questions = interviews.expand(questions, exact_phrase)
    check(type(top_k) is int and top_k <= 50, "top_k 请填写 1 至 50 的整数。未执行检索。")
    requested_top_k, top_k = top_k, max(1, top_k)
    check(mode in ("keyword", "semantic", "hybrid"), "请核对检索方式。")
    check(
        detail in ("auto", "compact", "full", "brief") and edition in ("auto", "confirmed", "original"),
        "请核对版本或输出方式。",
    )
    excluded = [p.strip().casefold() for p in re.split("[,，]", exclude_doc_filter or "") if p.strip()]
    valid, prepared, skipped = {}, {}, Counter()
    parents = {}
    draft_scope=source_roles.mode(exclude_drafts, source_tier)
    excluded_drafts = set()
    defer_details = edition != "confirmed" and not (source_tier or use_glossary_aliases)
    for rel in cat.search_names(topic, sub_kb, edition, exact_phrase, doc_filter):
        if any(x in rel.casefold() for x in excluded):
            skipped["excluded"] += 1
            continue
        if cat.project:
            why = cat.draft_basis(rel)
            if why and (draft_scope=="exclude" or speaker):
                excluded_drafts.add(canonical(rel))
                continue
            if not why and draft_scope=="only":
                continue
        try:
            if defer_details and cat.prepare_original(rel, parents):
                valid[cat.project, rel] = None
                continue
            d = cat.inspect(rel, edition)
        except (InputProblem, OSError):
            skipped["unavailable"] += 1
            continue
        if source_tier and source_tier != ("working_draft" if d.get("draft_basis") else d["source_tier"]):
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
    if brief_view and general_brief and not cross_interview:
        # Preserve the general connection's candidate budget and concatenated
        # question order. Project tools interleave their question lists.
        widen = group_by_source or len(questions) > 1 or (cat.project and (speaker or source_tier))
        opts["top_k"] = min(50, top_k * ((3 if cat.project else 2) if widen else 1))
    if cat.project:
        find = cat.s.engine.search_primary
        opts.update(
            project=cat.project,
            sub_kb=sub_kb,
            clean_status=clean_status,
            review_index=Prepared(cat.s.index, prepared), draft_scope=draft_scope,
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
            if d.get("draft_basis") or d["edition"] != "original" or d["source_tier"] not in ("raw_transcript", "unclassified"):
                continue
            for term in effective_terms(allowed, key[1]):
                for qi, question in enumerate(questions):
                    if term["canonical"] and term["canonical"] in question:
                        aliases[qi, question.replace(term["canonical"], term["alias"])].add(key)
    hits, failures, per_query = {}, [], []
    raw_hits = {}
    complete = {}
    adaptive = detail == "auto" and not speaker
    originals = {}
    interview_text = {}
    original_ranking = []
    allowed = RequestKeys(valid)
    jobs = [(i, q, allowed, False) for i, q in enumerate(questions)]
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
            if d is None:
                d = valid[key] = cat.inspect(h.relative_path, edition)
            check(
                d["source_version"] == h.source_revision and d["doc_id"] == h.doc_id
                and (h.review_version or "") == d["review_version"],
                CHANGED,
            )
            if (
                h.section in ("批注", "笔记")
                or "[批注 " in h.content
                or (brief_view and not delivery.safe_to_expand(h))
            ):
                skipped["private_note"] += 1
                continue
            if speaker:
                # Author metadata and a second person's adjacent statement
                # must not turn into evidence for the requested speaker.
                if not allows_speaker(h.relative_path, cat.ann(h.relative_path).get("material_kind")):
                    skipped["speaker_not_confirmed"] += 1
                    continue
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
            # Distinct queries can reach different slices of one long
            # confirmed turn. Keep its identity but not just the first slice.
            if brief_view and speaker:
                allowed_spans = brief.utterances(h.content, speaker)
                if not allowed_spans or (
                    exact_phrase and not any(exact_phrase in t for _, t in allowed_spans)
                ):
                    skipped["speaker_not_confirmed"] += 1
                    continue
            position = (
                h.chunk_index if brief_view or adaptive and group_by_source else h.segment_id or h.chunk_index
            )
            uid = (h.relative_path, d["revision"], position)
            if uid not in hits:
                if adaptive or brief_view:
                    delivery.check_position(cat,d,h)
                if brief_view:
                    raw_hits[uid] = h
                text = "\n".join(utterance) if speaker else h.content
                if cross_interview:
                    interview_text[uid] = text
                cap = len(text) if brief_view else 1600 if detail == "full" else 380
                if adaptive and len(text) > cap and len(text) <= 60000 and delivery.safe_to_expand(h):
                    originals[uid] = text
                # A later question can hit a different sentence in the same
                # chunk. Pick the span from all query strings, not just q.
                focus = None
                if cross_interview and qi == 0 and not expanded and len(text)>cap and not exact_phrase:
                    focus = interviews.review_anchor(text, questions[0])
                preview = (excerpt(text, cap, questions, exact_phrase, focus=focus)
                           if len(text) > cap else {"text": text})
                if (len(text) > cap and not speaker and len(text) <= 60000
                        and keep_pdf_context(h.relative_path, h.location, text)):
                    complete[uid] = text
                hits[uid] = dict(
                    **pin(d),
                    title=d["title"],
                    source_tier="working_draft" if d.get("draft_basis") else d["source_tier"],
                    **({k:d[k] for k in ("draft_basis","source_notice")} if "draft_basis" in d else {}),
                    state=d["state"],
                    location=h.location,
                    chunk_index=h.chunk_index,
                    segment_id=h.segment_id or "",
                    **preview,
                    offset=preview.get("omitted_before", 0) if not speaker else None,
                    truncated=len(text) > cap,
                    questions=[],
                    alias=False,
                )
            item = hits[uid]
            if qi + 1 not in item["questions"]:
                item["questions"].append(qi + 1)
            item["alias"] |= expanded
            ranked.append(uid)
        if cross_interview and query and query.strip() and qi == 0 and not expanded:
            original_ranking = list(dict.fromkeys(ranked))
        per_query.append(ranked)

    order = per_query if brief_view and general_brief and not cross_interview else zip_longest(*per_query)
    ranked = list(dict.fromkeys(k for group in order for k in group if k is not None))
    interview_fields = {}
    if cross_interview:
        ranked = interviews.arrange(
            ranked, hits, questions, interview_text, whole=original_ranking, limit=top_k
        )
        interview_fields["interview"] = dict(
            queries=questions, not_visible=list(range(1, len(questions)+1)),
            notice="not_visible 为本页未逐字出现的问法编号。whole_outside 为整问前列未入选来源数，可按整问补查。请核实发言人、改口与转述。",
        )
    pick, seen = [], set()
    selected_keys = []
    seen_turns = set()
    selected_text = {}
    for uid in ranked:
        key = canonical(uid[0])
        if brief_view and not group_by_source and raw_hits[uid].segment_id:
            turn = (uid[0], raw_hits[uid].segment_id)
            if turn in seen_turns:
                continue
            seen_turns.add(turn)
        if not group_by_source or key not in seen:
            if uid in complete and len(pick) < top_k:
                selected_text[len(pick)] = complete[uid]
            pick.append(hits[uid])
            selected_keys.append(uid)
        seen.add(key)
    chosen = pick[:top_k]
    authors = {canonical(d["relative_path"]) for d in chosen if d.get("source_tier") == "working_draft"}
    if cross_interview:
        whole_sources = list(dict.fromkeys(canonical(k[0]) for k in original_ranking))[:top_k]
        covered = {canonical(x["relative_path"]) for x in chosen}
        interview_fields["interview"]["whole_outside"] = sum(key not in covered for key in whole_sources)
    if group_by_source:
        counts = Counter(canonical(x["relative_path"]) for x in hits.values())
        for x in chosen:
            x["matching_fragments"] = counts[canonical(x["relative_path"])]
    for d in chosen:
        info = valid[cat.project, d["relative_path"]]
        d.update(
            author_or_role=info["author_or_role"],
            year_or_date=info["year_or_date"],
            layout=cat.layout(info),
        )
    extended = {}
    for pos, text in selected_text.items():
        whole = {k: v for k, v in chosen[pos].items()
                 if k not in ("omitted_before", "omitted_after", "visible_questions", "omitted_questions")}
        whole.update(text=text, offset=0, truncated=False)
        extended[pos] = whole
    cat.validate({x["relative_path"] for x in chosen})
    salt = [cat.s.binding, questions, draft_scope, source_tier, sorted(excluded_drafts)]
    if adaptive:
        # Pin the complete ordered pool too. A stale cursor must not silently
        # pick up another version or different filtered same-document hits.
        salt.append([detail, mode, exact_phrase, group_by_source, ranked])
    payload = dict(
        project=cat.project,
        **interview_fields,
        **(
            dict(
                excluded_drafts=len(excluded_drafts),
                draft_notice=source_roles.NOTICE if not speaker else "作者旧稿不作为发言人原话。",
            )
            if excluded_drafts
            else {}
        ),
        query_count=len(questions),
        requested_top_k=requested_top_k,
        effective_top_k=top_k,
        selected_count=len(chosen),
        candidates=len(hits),
        sources=len({canonical(x["relative_path"]) for x in chosen}),
        **(
            dict(
                working_draft_sources=len(authors),
                non_draft_sources=len({canonical(x["relative_path"]) for x in chosen} - authors),
            )
            if authors
            else {}
        ),
        skipped=dict(skipped),
        failed=failures,
        partial=bool(failures or skipped),
        next_action=(
            "候选不代表全文总数或独立证据数。节选用 get_chunk_context 传 kb、relative_path、edition、revision、layout 和 chunk_index 续读。"
            if chosen
            else "本次筛选范围内没有可交付的命中。请检查稿本和索引状态，或放宽筛选后重查。"
        ),
    )
    if brief_view:
        scope = cat.s
        salt.extend(
            [
                scope.library_id,
                scope.project,
                scope.space,
                scope.epoch,
                cat.kb,
                detail,
                mode,
                exact_phrase,
                group_by_source,
                ranked,
                edition,
                topic,
                sub_kb,
                doc_filter,
                exclude_doc_filter,
                tag,
                clean_status,
                rerank,
                speaker,
                use_glossary_aliases,
                cross_interview,
                general_brief,
            ]
        )
        if cross_interview:
            # The shared MCP instructions explain these counters. Repeating
            # the prose on every page can displace an entire short answer.
            del payload["interview"]["notice"]
        for empty in ("skipped", "failed"):
            if not payload[empty]:
                del payload[empty]
        if chosen:
            del payload["next_action"]
        else:
            payload["empty_reason"] = "no_match"
            if failures or skipped.get("unavailable") or skipped.get("private_note"):
                payload["empty_reason"] = "not_fully_read"
                payload["next_action"] = (
                    "当前范围有资料或问法未能核对。请检查授权、同步和稿本状态，不能据此认定没有依据。"
                )
            elif not valid and (excluded_drafts or skipped.get("excluded")):
                payload.update(
                    empty_reason="filtered",
                    next_action="所选范围的资料已被筛选条件排除。请核对检索用途和排除条件。",
                )
            elif not valid and not skipped:
                hint = (
                    empty_primary_hint(scope.engine, cat.project, sub_kb, doc_filter)
                    if cat.project
                    else empty_theory_hint(scope.engine, topic, doc_filter)
                )
                payload.update(hint)
        payload.update(kb=cat.kb)
        terms = [*questions, *([exact_phrase.strip()] if exact_phrase else [])]
        chosen_keys = selected_keys[:top_k]
        docs, entries = brief.Ranked(cat, terms, speaker, raw_hits, hits, valid).build(
            chosen_keys, ranked, group_by_source
        )
        return brief.ranked_page(
            payload,
            docs,
            entries,
            salt=salt,
            questions=questions,
            receipt=receipt,
            max_bytes=max_bytes,
            max_chars=max_chars,
            cursor=cursor,
            exact_phrase=exact_phrase,
        )
    result = page(
        payload,
        "hits",
        chosen,
        max_bytes,
        cursor,
        salt,
        extended=extended,
        receipt=receipt,
    )
    if adaptive:
        delivery.augment(result, (hits[k] for k in ranked), originals, max_bytes,
                         grouped=group_by_source, receipt=receipt)
    if cross_interview:
        interviews.visible(result, questions)
    return result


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
                entry.update(content="", section="未交付", unavailable="私人批注或笔记")
            yield entry


@pdf_task
def bookmarks(path):
    import pymupdf

    with pymupdf.open(path) as doc:
        return [(level, title[:160], pg) for level, title, pg in doc.get_toc() if 0 < pg <= len(doc)]


def _outline_data(cat, info):
    sections = []
    previous = ""
    cfg = (
        cat.s.engine.config.theory_chunking
        if cat.kb == "theory"
        else cat.s.engine.config.primary_chunking
    )
    ranges = _bookmark_ranges(cat, info)
    for position, r in enumerate(_chunks(cat, info)):
        section = r["section"] or ""
        if (
            not sections
            or sections[-1]["section"] != section
            or (section == "按页补扫" and sections[-1]["page_start"] != r["page_start"])
        ):
            sections.append(
                dict(
                    section=section,
                    level=None,
                    origin="indexed",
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
    estimate = sum(x["estimated_chars"] for x in sections)
    order = "按页序和连续章节排列。start_chunk 是本目录的阅读位置。"
    detected = [] if ranges else _detected(cat, info)
    if detected:
        supplements = [s for s in sections if s["section"] == "按页补扫"]
        sections = detected + supplements
        first = detected[0]
        if first["page_start"] > 1 or first["start_offset"]:
            sections.insert(0, dict(section="首标题前（按页查看）", origin="pages", page_start=1,
                                    page_end=first["page_start"] if first["start_offset"] else first["page_start"]-1,
                                    start_chunk=0))
        sections.sort(key=lambda x: x["page_start"])
        order = ("根据版面推测，可能有漏判。传 section_filter=完整章节名按原生文字精读，包含下级章节。"
                 "start_chunk 从章内第 0 页起算。按物理页另查补扫和同名章节。")
    if ranges:
        # Do not infer TOC boundaries from a chunk spanning several chapters.
        supplements = [s for s in sections if s["section"] == "按页补扫"]
        sections = [dict(section=title, level=level, origin="bookmark",
                         page_start=lo, page_end=hi, start_chunk=0)
                    for level, title, lo, hi in ranges]
        if ranges[0][2] > 1:
            sections.insert(0, dict(section="书签前页", origin="pages", page_start=1,
                                    page_end=ranges[0][2]-1, start_chunk=0))
        sections.extend(supplements)
        sections.sort(key=lambda x: x["page_start"])
        order = "书签按物理页划分。精读可直接传 page_start 和 page_end，start_chunk 从此范围内第 0 页起算。"
    return dict(document=dict(info, layout=cat.layout(info)), estimated_chars=estimate, order=order), sections


@foreground
def outline(cat, info, max_bytes=BUDGET, cursor=None):
    header, sections = _outline_data(cat, info)
    return page(header, "sections", sections, max_bytes, cursor)


def _detected(cat, info):
    if not info["relative_path"].lower().endswith(".pdf") or not info.get("page_count"):
        return []
    from paper_rag.pdf_structure import outline as pdf_outline
    return pdf_outline(cat.s.path(cat.kb, info["relative_path"]), info["source_version"])


def _physical_pages(cat, info, first, last, start, limit, *, heading=None, fold_watermarks=False):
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
    state = record(cat.s.db.page_ocr_record(cat.kb, cat.project, rel), info["source_version"])
    extra = state.get("texts", {})
    ignored = set(state.get("ignored", ()))
    suspects = set()
    native = dict(enumerate(_page_bodies(path, first, stop, scan_candidates=suspects), first))
    marks = {}
    if fold_watermarks:
        from paper_rag.pdf_watermarks import detect

        marks = detect(path, first, stop, native=native)
    pages = []
    for p, text in native.items():
        supplement = extra.get(str(p))
        left, right = 0, len(text)
        if heading:
            # Offsets are in the native, immutable reading layer. OCR supplements
            # are separately accessible by physical page, without a section guess.
            left = heading["start_offset"] if p == heading["page_start"] else 0
            right = heading.get("end_offset", len(text)) if p == heading["page_end"] else len(text)
            check(0 <= left <= right <= len(text), CHANGED)
            text = text[left:right]
        spans = [(a, b) for a, b in marks.get(p, ()) if left <= a < b <= right]
        flags = {}
        # A single copy on this page costs less and is clearer in the original.
        if len(spans) > 1:
            from .watermark_view import folded_page

            flags = folded_page(native[p], left, right, spans)
        if supplement and not heading:
            if flags:
                # OCR has a separate coordinate system. Never impersonate native text.
                flags["supplement"] = supplement
            else:
                text = (text + "\n" + supplement).strip()
        if (p in suspects or flags.get("segments") == []) and (not supplement or heading):
            if p in ignored:
                flags["page_check"] = "此页已标记无需识别。需要时请回看原图。"
            elif supplement:
                flags["page_check"] = "此页另有补扫文字，请按物理页核对。"
                flags["supplement_missing"] = True
            else:
                flags["needs_scan"] = True
                flags["page_check"] = "本页可能只有水印或少量文字，请核对原图或按页补扫。"
        pages.append(
            dict(
                chunk_index=None,
                page_start=p,
                page_end=p,
                location=f"PDF 第 {p} 页",
                section=heading["section"] if heading else ("含按页补扫" if supplement else "原页"),
                **({"page_offset": left, "supplement_not_included": bool(supplement)} if heading else {}),
                **flags,
                content=text,
                unavailable=None if text else "本页未提取到文字，请查看影印页",
            )
        )
    return pages


def _bookmark_ranges(cat, info):
    if not info["relative_path"].lower().endswith(".pdf") or not info.get("page_count"):
        return []
    toc = bookmarks(cat.s.path(cat.kb, info["relative_path"]))
    # First following heading at the same or a higher level closes a chapter.
    pending, result = [], []
    for level, title, start in toc:
        while pending and result[pending[-1]][0] >= level:
            prev = result[pending.pop()]
            prev[3] = max(prev[2], start - 1)
        pending.append(len(result))
        result.append([level, title, start, info["page_count"]])
    return result


def _compact_title(s):
    return "".join(s.split()).casefold()


def _bookmark_page_range(cat, info, section_filter, *, ranges=None):
    needle = _compact_title(section_filter)
    if ranges is None:
        ranges = _bookmark_ranges(cat, info)
    spans = {(lo, hi) for _, title, lo, hi in ranges if _compact_title(title) == needle}
    check(len(spans) <= 1, "有同名书签，请按目录中的起止页读取。")
    return next(iter(spans), None)


def _section_pages(cat, info, section_filter, start, limit, *, fold_watermarks=False):
    bookmarks = _bookmark_ranges(cat, info)
    if bookmarks:
        span = _bookmark_page_range(cat, info, section_filter, ranges=bookmarks)
        return _physical_pages(cat, info, *span, start, limit, fold_watermarks=fold_watermarks) if span else None
    needle = _compact_title(section_filter)
    hits = [s for s in _detected(cat, info) if _compact_title(s["section"]) == needle]
    check(len(hits) <= 1, "有同名标题，请按目录中的起止页和页内位置核对。")
    if hits:
        h = hits[0]
        return _physical_pages(cat, info, h["page_start"], h["page_end"], start, limit,
                               heading=h, fold_watermarks=fold_watermarks)
    return None


def _read_rows(
    cat,
    info,
    *,
    start_chunk=0,
    limit=10,
    page_start=None,
    page_end=None,
    section_filter=None,
    section_index=None,
    chunk_index=None,
    window=2,
    fold_watermarks=False,
):
    check(
        all(type(n) is int and 0 <= n < 2**31 for n in (start_chunk, limit, window))
        and 1 <= limit <= 30 and window <= 10
        and all(n is None or type(n) is int and 0 <= n < 2**31
                for n in (chunk_index, page_start, page_end))
        and (section_filter is None or isinstance(section_filter, str) and len(section_filter) <= 1000),
        "请核对阅读范围。"
    )
    focus = None
    if chunk_index is not None:
        check(chunk_index < info["chunk_count"], "焦点超出范围，请重新检索片段位置。")
        focus = (chunk_index - window, chunk_index + window)
        limit = window * 2 + 1
    if section_index is not None:
        from .comparison import section_rows

        rows = section_rows(cat, info, section_filter, section_index, start_chunk, limit, fold_watermarks)
    elif info["relative_path"].lower().endswith(".pdf") and (page_start is not None or page_end is not None):
        check(not section_filter, "按物理页精读时请去掉章节筛选。")
        rows = _physical_pages(cat, info, page_start, page_end, start_chunk, limit,
                               fold_watermarks=fold_watermarks)
    else:
        rows = (_section_pages(cat, info, section_filter, start_chunk, limit, fold_watermarks=fold_watermarks)
                if section_filter and focus is None else None)
    if rows is None:
        check(not fold_watermarks, "折叠水印请按 PDF 物理页或目录中可定位的章节读取。")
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
    check(rows, "未在指定范围找到正文，请先查看文档目录。")
    gaps = 0
    if focus:
        first = max(0, focus[0])
        stop = min(info["chunk_count"], focus[1] + 1)
        gaps = len(set(range(first, stop)).difference(row["chunk_index"] for row in rows))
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
        # Keep the focus and closest neighbours on the first page. The original
        # sequence is recoverable from chunk_index regardless of the byte limit.
        rows.sort(key=lambda x: (abs(x["chunk_index"] - chunk_index), x["chunk_index"]))
    parts = []
    for ch in rows[:limit]:
        part = {k: ch[k] for k in ("chunk_index", "location", "section", "page_start", "page_end")}
        part.update(
            offset=0, text=ch["content"], continues=False,
            focus=focus is not None and ch["chunk_index"] == chunk_index,
        )
        if "source_block" in ch:
            part.update(origin="paragraph", source_block=ch["source_block"])
        if "page_offset" in ch:
            part.update(page_offset=ch["page_offset"], origin="layout")
            if ch["supplement_not_included"]:
                part["page_check"] = "本页另有补扫文字，未按章节归入。请按物理页对照。"
        if info["edition"] == "confirmed":
            part["segment_id"] = ch["section"]
        if (info["relative_path"].lower().endswith((".oxr.md", ".ocr.md"))
                or ch["section"] in ("按页补扫", "含按页补扫")):
            part["page_check"] = "识别文字请对照影印页，已核页码只适用于标注的原句。"
        for key in ("needs_scan", "page_check", "supplement_missing"):
            if key in ch:
                part[key] = ch[key]
        if "segments" in ch:
            del part["text"]
            part.update({key: ch[key] for key in ("segments", "notices", "folded_watermarks")})
        parts.append(part)
        if "supplement" in ch:
            parts.append(dict(chunk_index=None, location=ch["location"], section="按页补扫",
                              page_start=ch["page_start"], page_end=ch["page_end"],
                              layer="page_ocr", offset=0, text=ch["supplement"], continues=False,
                              focus=False, page_check=part["page_check"]))
        if not ch["content"]:
            part["unavailable"] = ch.get("unavailable") or "未提取到正文"
            continue
        for citation in scan_pages.verified(
            cat.s.engine, cat.kb, cat.project, info["relative_path"], info["doc_id"], ch
        ):
            parts.append(dict(chunk_index=ch["chunk_index"], verified_quote=citation["quote"],
                              verified_location=citation["label"]))
    return parts, start_chunk + limit if len(rows) > limit else None, gaps


# The Studio bridge may add a delivery_id after the response is assembled.
_RECEIPT_BYTES = 64
_INVALID_CURSOR = "阅读范围或版本已变化。请核对检索位置，从本段开头重读。"
_BUDGET_ERROR = "本次预算不足，请提高 max_bytes 或减少 ranges 中的区间数。"


def _body_chars(part):
    return len(part.get("text", "")) + sum(len(t) for _, t in part.get("segments", ()))


def _fit_part(row, offset, available, max_chars=None):
    """Split text on Python character boundaries, accounting for JSON escaping."""
    if "segments" in row:
        from .watermark_view import fit_segments

        return fit_segments(row, offset, available, size, max_chars)
    key = "text" if "text" in row else "verified_quote"
    text = row[key]
    check(offset == 0 or 0 < offset < len(text), _INVALID_CURSOR)
    end = len(text)
    if key == "text" and max_chars is not None:
        end = min(end, offset + max_chars)
    if offset == 0 and end == len(text) and size(row) <= available:
        return row, 0
    if not text:
        return None, 0
    piece = dict(row, offset=offset, continues=True)
    if key == "verified_quote":
        # A fragment is not a separately verified quotation.
        del piece[key]
        key = "verified_quote_part"
    left, right = offset, min(end, offset + available)
    while left < right:
        mid = (left + right + 1) // 2
        piece.update({key: text[offset:mid]}, continues=mid < len(text))
        if size(piece) <= available:
            left = mid
        else:
            right = mid - 1
    if left == offset:
        return None, 0
    piece.update({key: text[offset:left]}, continues=left < len(text))
    return piece, left if left < len(text) else 0


def _cursor(signature, index, char):
    return f"{fingerprint([signature, index, char])[:24]}:{index}:{char}"


def _read_page(cat, info, *, layout, cursor, max_bytes, params, range_index=None, max_chars=None):
    current = cat.layout(info)
    check(layout is None or layout == current, "切片位置已变化，请重新检索并携带新的 layout。")
    rows, next_start, gaps = _read_rows(cat, info, **params)
    source = dict(pin(info), layout=current)
    if info.get("draft_basis"):
        source.update(source_tier="working_draft",draft_basis=info["draft_basis"],source_notice=info["source_notice"])
    # The offset is inside a real source row, independent of budget and of the
    # number or order of other ranges on retry. It never substitutes for a grant.
    signature = fingerprint([cat.s.binding, cat.s.project, source, params, rows])[:24]
    start = char = 0
    if cursor is not None:
        match = isinstance(cursor, str) and re.fullmatch(r"([a-f0-9]{24}):(\d{1,10}):(\d{1,10})", cursor)
        check(match, _INVALID_CURSOR)
        start, char = int(match[2]), int(match[3])
        check(start < len(rows) and cursor == _cursor(signature, start, char), _INVALID_CURSOR)
    header = dict(
        offset=start, total=len(rows), next_cursor=None,
        missing=gaps + sum(bool(x.get("unavailable") or x.get("needs_scan") or x.get("supplement_missing")) for x in rows),
    )
    if params.get("fold_watermarks"):
        header["fold_watermarks"] = True
    if range_index is None:
        header.update(
            source=source, project=cat.s.project, layout_checked=layout is not None,
            next_start_chunk=next_start,
            order=(
                ("未核对旧切片位置。" if layout is None else "")
                + "沿用原参数和 revision、layout。"
                + ("先读焦点，按 chunk_index 和 offset 排回原序。续读传 cursor=next_cursor。"
                   if "chunk_index" in params else "先传 cursor=next_cursor，再按 next_start_chunk 续读。")
            ),
        )
        if params.get("fold_watermarks"):
            header["order"] = "保留版本与折叠选项。先续 next_cursor，再读 next_start_chunk。"
    else:
        header["range_index"] = range_index
        if "section_index" in params:
            # New chapter batches own one version pin per range. Repeating
            # it for every short heading can crowd out all first-page prose.
            header.update(source=source, section_index=params["section_index"], next_start_chunk=next_start)
        elif "limit" in params:
            actual = sum(("text" in row or "segments" in row) and row.get("layer") != "page_ocr" for row in rows)
            header["missing"] += max(0, params["limit"] - actual)
    single_page = (range_index is None and params.get("page_start") is not None
                   and params.get("page_start") == params.get("page_end")
                   and info["relative_path"].lower().endswith(".pdf"))
    # A complete page needs neither a continuation cursor nor a truncation reason.
    # Check its actual envelope before reserving space for either.
    if single_page:
        whole = []
        count = 0
        for pos in range(start, len(rows)):
            row = rows[pos]
            offset = char if pos == start else 0
            if offset or "segments" in row:
                row, tail = _fit_part(row, offset, max_bytes)
                if row is None or tail:
                    break
            count += _body_chars(row)
            if count > max_bytes or (max_chars is not None and count > max_chars):
                break
            whole.append(row)
        else:
            complete = dict(header, delivered_chars=count, remaining=0,
                            status="missing" if header["missing"] else "complete")
            if size(dict(complete, parts=whole)) <= max_bytes:
                return complete, whole
    # Leave space for the cursor, status, counts and parts envelope.
    left = max_bytes - size(header) - 136
    parts = []
    delivered = 0
    index = start
    while index < len(rows):
        row = rows[index]
        if range_index is not None:
            if "section_index" in params:
                row = {k: v for k, v in row.items() if v is not None and k != "focus"}
                row["range_index"] = range_index
            else:
                row = dict(row, **source, range_index=range_index)
        room = None if max_chars is None else max_chars - delivered
        piece, tail = _fit_part(row, char, left - 1, room)
        if piece is None:
            check(parts, _BUDGET_ERROR)
            break
        parts.append(piece)
        delivered += _body_chars(piece)
        left -= size(piece) + 1
        char = tail
        if char:
            break
        index += 1
    if index < len(rows):
        header["next_cursor"] = _cursor(signature, index, char)
        if single_page:
            header["truncated_by"] = "max_chars" if delivered == max_chars else "max_bytes"
    header["delivered_chars"] = delivered
    header["remaining"] = len(rows) - index
    header["status"] = "partial" if header["remaining"] else "missing" if header["missing"] else "complete"
    return header, parts


@foreground
def read(
    cat,
    info,
    *,
    layout=None,
    cursor=None,
    max_bytes=BUDGET,
    max_chars=None,
    reserve_receipt=True,
    table_request=None,
    **params,
):
    check(type(max_bytes) is int and 1024 <= max_bytes <= 60000, "返回上限应在 1024 至 60000 字节之间。")
    check("section_index" not in params, "请在 ranges 内用 section_index 读取选中的章节。")
    if not params.get("fold_watermarks"):
        params.pop("fold_watermarks", None)
    if table_request is not None:
        check(not params.get("fold_watermarks"), "查表保留原始位置，请关闭折叠水印。")
        from paper_rag.table_review import read_cells
        return read_cells(cat, info, layout, cursor, max_bytes - _RECEIPT_BYTES, table_request, params)
    # Budget changes are independent of the locator. Only a Studio bridge can
    # append a delivery_id, so a direct page can use the entire response.
    available = max_bytes - (_RECEIPT_BYTES if reserve_receipt else 0)
    header, parts = _read_page(
        cat, info, layout=layout, cursor=cursor, max_bytes=available, params=params, max_chars=max_chars
    )
    result = dict(header, parts=parts)
    check(size(result) <= available, _BUDGET_ERROR)
    return result


def _read_range(scope, kb, item, index, budget):
    check(isinstance(item, dict), "请按区间逐项提供来源和位置。")
    args = item.copy()
    check(args.pop("kb", kb) == kb and args.pop("project", scope.project) == scope.project,
          "请在同一个项目和资料库内读取。")
    rel, edition = args.pop("relative_path", None), args.pop("edition", None)
    revision, layout = args.pop("revision", None), args.pop("layout", None)
    cursor = args.pop("cursor", None)
    check(isinstance(rel, str) and 0 < len(rel) <= 1000 and edition in ("original", "confirmed")
          and isinstance(revision, str) and revision and isinstance(layout, str) and layout,
          "请从命中或目录提供 relative_path、实际 edition、revision 和 layout。")
    chapter = "section_filter" in args
    if chapter:
        check(
            args.keys() <= {"section_filter", "section_index", "start_chunk", "limit", "fold_watermarks"}
            and isinstance(args["section_filter"], str)
            and 0 < len(args["section_filter"].strip()) <= 1000
            and (
                "section_index" not in args
                or type(args["section_index"]) is int
                and args["section_index"] >= 0
            )
            and type(args.get("fold_watermarks", False)) is bool,
            "请只提供章节名、可选的 section_index 和章内阅读位置。",
        )
    elif "chunk_index" in args:
        check(args["chunk_index"] is not None and args.keys() <= {"chunk_index", "window"},
              "焦点范围请只提供 chunk_index 和 window。")
    elif "page_start" in args:
        lo, hi = args["page_start"], args.get("page_end")
        check(args.keys() <= {"page_start", "page_end", "fold_watermarks"}
              and type(args.get("fold_watermarks", False)) is bool and rel.lower().endswith(".pdf")
              and type(lo) is int and type(hi) is int and 1 <= lo <= hi < lo + 30,
              "物理页范围请提供 PDF 的 page_start 和 page_end，每段最多 30 页。")
        args["limit"] = hi - lo + 1
    else:
        check(args.keys() == {"start_chunk", "limit"},
              "请提供 start_chunk 和 limit、PDF 起止页，或 chunk_index 和 window。")
    cat = scope.catalog(kb)
    info = cat.resolve(rel, edition=edition, revision=revision)
    if chapter:
        from .comparison import resolve_section

        check(cat.layout(info) == layout, "索引位置已变化，请重新查目录和 layout。")
        args["section_index"] = resolve_section(cat, info, args["section_filter"], args.get("section_index"))
    header, parts = _read_page(cat, info, layout=layout, cursor=cursor,
                               max_bytes=budget, params=args, range_index=index)
    if chapter and header["next_start_chunk"] is not None and not header["next_cursor"]:
        header["status"] = "partial"
    return cat, header, parts


@foreground
def read_ranges(scope, kb, ranges, max_bytes=BUDGET, **single):
    """Return independent range cursors. Keep flat source-pinned parts for Studio receipts."""
    check(type(max_bytes) is int and 1024 <= max_bytes <= 60000, "返回上限应在 1024 至 60000 字节之间。")
    check(isinstance(ranges, list) and 1 <= len(ranges) <= 8, "每次请提供一至八个阅读区间。")
    defaults = {"edition": "auto", "start_chunk": 0, "limit": 10, "fold_watermarks": False}
    check(all(value == defaults.get(key) for key, value in single.items()),
          "多段读取请将来源、位置和续读参数分别填入 ranges 各项。")
    scope.ensure()
    data = dict(
        project=scope.project, kb=kb, ranges=[], parts=[], partial=False,
        order="按 range_index 对应输入。只重传未完成的区间，保留各自参数，将 next_cursor 填入该项 cursor。",
    )
    if any(isinstance(r, dict) and "section_filter" in r for r in ranges):
        data["section_ranges"] = True
        data["order"] = (
            "按 range_index 取原文，章节出处见对应 ranges 项的 source。仅重传未完项，先续 next_cursor，再去掉 cursor，用 next_start_chunk 作为章内 start_chunk。"
        )
    left = max_bytes - size(data) - _RECEIPT_BYTES
    check(left >= 180 * len(ranges), _BUDGET_ERROR)
    pages = []
    for index, item in enumerate(ranges):
        budget = left // (len(ranges) - index)
        try:
            result = _read_range(scope, kb, item, index, budget)
            _, header, parts = result
            left -= size(header) + 1 + sum(size(x) + 1 for x in parts)
            pages.append(result)
        except (OSError, ValueError, RuntimeError) as exc:
            message = explain(exc, "file")
            header = dict(range_index=index, status="error", error=message)
            if size(header) + 1 > budget:
                header["error"] = _BUDGET_ERROR
            left -= size(header) + 1
            pages.append((None, header, []))
    for cat, header, parts in pages:
        if cat is not None:
            try:
                cat.validate()
            except (OSError, ValueError, RuntimeError) as exc:
                header = dict(range_index=header["range_index"], status="error", error=explain(exc, "file"))
                parts = []
        data["ranges"].append(header)
        data["parts"].extend(parts)
        data["partial"] |= header["status"] != "complete"
    check(size(data) <= max_bytes - _RECEIPT_BYTES, _BUDGET_ERROR)
    scope.ensure()
    return data
