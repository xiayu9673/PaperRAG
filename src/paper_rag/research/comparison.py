"""Bounded multi-document outlines and independently addressable chapter reads."""

from __future__ import annotations

import re
from collections import Counter

from paper_rag.evidence_store import check, fingerprint
from paper_rag.feedback import InputProblem

from . import reading
from .catalog import CHANGED
from .reading import pin, size

_BUDGET = "单篇目录放不下，请增大 max_bytes 或减少篇数后仅重传此项。"
_CHANGED = "目录、稿本或授权已变化，请重新查看此篇目录。"


def _blocks_for_outline(cat, info):
    """Index chunks can straddle a heading. Use original paragraphs for selected documents."""
    from paper_rag.journal_index import checked_copy
    from paper_rag.parsers import parse_document

    path = info["relative_path"]
    if (
        info["edition"] != "original"
        or info["source_tier"] == "raw_transcript"
        or not path.lower().endswith((".md", ".markdown", ".docx"))
        or path.lower().endswith((".ocr.md", ".oxr.md"))
    ):
        return None
    with checked_copy(cat.s.path(cat.kb, path), info["source_version"]) as copy:
        blocks = parse_document(copy).blocks
    if not any(b.heading_level for b in blocks):
        return None
    cat._comparison_blocks = blocks
    starts = [i for i, b in enumerate(blocks) if b.heading_level]
    if starts[0]:
        starts.insert(0, 0)
    ends = [len(blocks)] * len(starts)
    stack = []
    for j, start in enumerate(starts):
        level = blocks[start].heading_level or 10
        while stack and (blocks[starts[stack[-1]]].heading_level or 10) >= level:
            ends[stack.pop()] = start
        stack.append(j)
    sections = []
    for i, j in zip(starts, ends):
        b = blocks[i]
        loc = (
            dict(line_start=b.line_start, line_end=blocks[j - 1].line_end)
            if b.line_start
            else dict(paragraph_start=b.para_start, paragraph_end=blocks[j - 1].para_end)
        )
        sections.append(
            dict(
                origin="paragraph",
                section=b.section if b.heading_level else "首标题前",
                level=b.heading_level,
                start_block=i,
                count=j - i,
                **loc,
            )
        )
    return dict(estimated_chars=sum(len(b.text) for b in blocks)), sections


def sections_of(cat, info):
    # The catalog lives only for this read. Do not carry a page position to
    # another authorization, version, or even a later call on this connection.
    if not hasattr(cat, "_comparison_outline"):
        cat._comparison_outline = _blocks_for_outline(cat, info) or reading._outline_data(cat, info)
    return cat._comparison_outline


def _item(scope, kb, item, index, budget):
    args = {"relative_path": item} if isinstance(item, str) else item
    check(
        isinstance(args, dict)
        and args.keys() <= {"kb", "project", "relative_path", "edition", "revision", "layout", "cursor"},
        "请提供相对路径及所选稿本，续读带回该篇的版本与 cursor。",
    )
    check(
        args.get("kb", kb) == kb and args.get("project", scope.project) == scope.project,
        "同一次只能在同一资料库和授权项目中查目录。",
    )
    rel = args.get("relative_path")
    check(isinstance(rel, str) and 0 < len(rel) <= 1000, "请提供库内相对路径。")
    cat = scope.catalog(kb)
    info = cat.resolve(rel, edition=args.get("edition", "auto"), revision=args.get("revision"))
    layout = cat.layout(info)
    check("layout" not in args or args["layout"] == layout, _CHANGED)
    header, sections = sections_of(cat, info)
    doc = dict(pin(info), layout=layout)
    cursor = args.get("cursor")
    idx = 0
    sig = fingerprint(
        [
            scope.binding,
            scope.library_id,
            scope.space,
            scope.project,
            scope.epoch,
            doc,
            info["state"],
            info.get("draft_basis"),
            sections,
        ]
    )

    def token(n):
        return fingerprint([sig, n])[:24] + ":" + str(n)

    if cursor is not None:
        m = isinstance(cursor, str) and re.fullmatch(r"[a-f0-9]{24}:(\d{1,9})", cursor)
        check(m and int(m[1]) < len(sections) and cursor == token(int(m[1])), _CHANGED)
        idx = int(m[1])
    names = Counter(reading._compact_title(s["section"]) for s in sections if s["section"])
    answer = dict(
        index=index,
        document=doc,
        source_tier="working_draft" if info.get("draft_basis") else info["source_tier"],
        state=info["state"],
        estimated_chars=header["estimated_chars"],
        offset=idx,
        total=len(sections),
        sections=[],
        next_cursor=None,
        status="complete" if names else "no_headings",
    )
    if info.get("draft_basis"):
        answer.update(source_notice=info["source_notice"])
    if not names:
        answer["next_action"] = "未找到可定位的标题。请按页或片段阅读。"
    for pos in range(idx, len(sections)):
        row = dict(sections[pos], section_index=pos)
        if row["section"] and names[reading._compact_title(row["section"])] > 1:
            row["duplicate"] = True
        if row["origin"] == "bookmark":
            row["precision"] = "page"
        after = pos + 1
        proposed = dict(
            answer,
            sections=[*answer["sections"], row],
            next_cursor=token(after) if after < len(sections) else None,
        )
        if size(proposed) > budget:
            check(answer["sections"], _BUDGET)
            answer["status"] = "partial"
            break
        answer = proposed
    check(size(answer) <= budget, _BUDGET)
    return cat, answer


def outlines(scope, kb, documents, max_bytes=8192, **single):
    check(type(max_bytes) is int and 1024 <= max_bytes <= 60000, "请将 max_bytes 设在 1024 至 60000 之间。")
    check(isinstance(documents, list) and 1 <= len(documents) <= 8, "一次可查 1 至 8 篇目录。")
    check(
        all(v == ("auto" if k == "edition" else None) for k, v in single.items()),
        "批量查目录时请将每篇的来源、稿本和续读参数放入 documents。",
    )
    scope.ensure()
    result = dict(kb=kb, project=scope.project, documents=[], partial=False)
    left = max_bytes - size(result) - 1
    check(left >= 160 * len(documents), _BUDGET)
    pages = []
    for i, doc in enumerate(documents):
        budget = (left // (len(documents) - i)) - 1
        try:
            cat, item = _item(scope, kb, doc, i, budget)
        except (InputProblem, ValueError, RuntimeError, OSError, OverflowError) as exc:
            # Never echo the submitted private path or raw parser exceptions.
            cat = None
            reason = _BUDGET if str(exc) == _BUDGET else "请核对本篇相对路径、授权和版本后重试。"
            item = dict(index=i, status="error", error=reason)
        pages.append((cat, item))
        left -= size(item) + 1
    for cat, item in pages:
        if cat is not None:
            try:
                cat.validate()
            except (OSError, ValueError, RuntimeError, InputProblem):
                item = dict(index=item["index"], status="error", error=_CHANGED)
        result["documents"].append(item)
        result["partial"] |= item["status"] != "complete"
    scope.ensure()
    check(size(result) <= max_bytes, _BUDGET)
    return result


def resolve_section(cat, info, name, selected):
    _, sections = sections_of(cat, info)
    target = reading._compact_title(name)
    matches = [i for i, s in enumerate(sections) if reading._compact_title(s["section"]) == target]
    check(matches, "未找到对应标题。请先查目录，或按页和片段读取。")
    if selected is not None:
        check(selected in matches, "章节名与所选编号不一致。请按当前目录核对 section_index。")
        row = sections[selected]
        if row["origin"] == "bookmark":
            check(
                not any(i != selected and sections[i]["page_start"] == row["page_start"] for i in matches),
                "同名书签从同一页开始，无法区分页内范围。请按物理页回读原文。",
            )
        return selected
    check(len(matches) == 1, "有同名章节，请从本篇目录选择 section_index，再用完整标题重试。")
    return matches[0]


def section_rows(cat, info, name, index, start, limit, fold):
    """Use exactly the selected contiguous section, even when another has the same name."""
    _, sections = sections_of(cat, info)
    check(
        type(index) is int
        and 0 <= index < len(sections)
        and name
        and reading._compact_title(name) == reading._compact_title(sections[index]["section"]),
        CHANGED,
    )
    section = sections[index]
    if section["origin"] == "paragraph":
        check(not fold, "只有 PDF 页可折叠重复水印。")
        check(start < section["count"], "章内起点已超过本节范围。")
        rows = []
        for i in range(start, min(start + limit + 1, section["count"])):
            idx = section["start_block"] + i
            b = cat._comparison_blocks[idx]
            protected = b.section in ("批注", "笔记") or "[批注 " in b.text
            rows.append(
                dict(
                    chunk_index=None,
                    source_block=idx,
                    location=f"第 {b.para_start} 段"
                    if b.para_start
                    else f"L{b.line_start}" + (f"-L{b.line_end}" if b.line_end != b.line_start else ""),
                    content="" if protected else b.text,
                    section=b.section,
                    page_start=None,
                    page_end=None,
                    unavailable="私人批注或笔记" if protected else None,
                )
            )
        return rows
    if section["origin"] in ("layout", "bookmark", "pages"):
        heading = section if section["origin"] == "layout" else None
        return reading._physical_pages(
            cat,
            info,
            section["page_start"],
            section["page_end"],
            start,
            limit,
            heading=heading,
            fold_watermarks=fold,
        )
    check(not fold, "请按 PDF 物理页折叠重复水印。")
    check(start < section["count"], "已经读到章末，请核对章内位置。")
    remaining = min(section["count"] - start, limit + 1)
    rows = list(reading._chunks(cat, info, start=section["start_chunk"] + start, limit=remaining))
    check(len(rows) == remaining and all(r["section"] == section["section"] for r in rows), CHANGED)
    return rows
