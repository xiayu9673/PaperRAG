"""Scope-first counts for MCP. No Studio tree, arbitrary document bodies or private notes."""

from __future__ import annotations

import json
from collections import Counter, defaultdict

from paper_rag import page_ocr, parsers
from paper_rag.evidence_resolver import canonical, relative
from paper_rag.evidence_store import check, fingerprint
from paper_rag.feedback import InputProblem
from paper_rag.platform_utils import check_unlinked
from paper_rag.store import normalize_nfc
from paper_rag.studio_db import WITHDRAWN_EDIT

from . import reading
from .catalog import CHANGED, PENDING, UNINDEXED, material

DETAILS = ("brief", "folders", "files", "issues", "sources")


def validate(detail, kb=None, topic=None, sub_kb=None, max_bytes=8192, cursor=None, relative_path=None):
    check(detail in DETAILS and kb in (None, "primary", "theory"), "请核对概览方式和资料库。")
    check(type(max_bytes) is int and 1024 <= max_bytes <= 60000, "max_bytes 应在 1024 至 60000 字节之间。")
    check(not (topic is not None and sub_kb is not None), "请一次只选择一个资料库和目录。")
    if topic is not None or sub_kb is not None:
        wanted = "theory" if topic is not None else "primary"
        check(kb is None or kb == wanted, "理论子库用 topic，一手子库用 sub_kb。请核对资料库。")
        kb = wanted
        relative(topic if topic is not None else sub_kb)
    if detail != "brief":
        check(kb, "展开明细请指定 kb 为 theory 或 primary。")
    else:
        check(cursor is None, "概览没有下一页。请在原来的明细视图中使用游标。")
    if relative_path is not None:
        check(detail == "sources", "按文件核对来源组请用 detail=sources。")
        relative(relative_path)
        folder = topic or sub_kb
        check(not folder or relative_path.startswith(folder + "/"), "该篇不在所选目录，未展开其他范围。")
    return kb


def _inventory(cat, folder):
    """Walk only the selected subtree; a missing index is not an empty folder."""
    root = cat.s.roots[cat.kb]
    base = check_unlinked(root / folder, root) if folder else root
    files = set()
    children = set()
    unreadable = 0
    exists = base.is_dir()

    def on_error(_):
        nonlocal unreadable
        unreadable += 1

    if exists:
        for parent, dirs, leaves in base.walk(on_error=on_error):
            dirs[:] = [
                d
                for d in dirs
                if not d.startswith(".") and not (parent / d).is_symlink() and not (parent / d).is_junction()
            ]
            if parent == base:
                children.update(normalize_nfc(d) for d in dirs)
            for leaf in leaves:
                target = parent / leaf
                try:
                    if parsers.is_indexable_file(target):
                        files.add(normalize_nfc(target.relative_to(root).as_posix()))
                except (ValueError, OSError):
                    unreadable += 1
    return exists, files, children, unreadable


def _rows(cat, folder):
    """Project and prefix precede all joins, including incomplete-index checks."""
    prefix = folder + "/" if folder else ""
    restrict = " AND substr(relative_path,1,length(?))=?" if prefix else ""
    args = (prefix, prefix) if prefix else ()
    with cat.raw._lock:
        cat._indexed = {
            r["relative_path"]: dict(r)
            for r in cat.raw._conn.execute(
                "SELECT * FROM documents WHERE project=?" + restrict, (cat.project, *args)
            )
        }
    db = cat.s.db
    pending = {}
    with db._lock:
        cat.annotations = {
            r["relative_path"]: dict(material_kind=r["material_kind"], tags=json.loads(r["tags_json"]))
            for r in db._conn.execute(
                "SELECT relative_path,material_kind,tags_json FROM doc_annotations "
                "WHERE kb=? AND project=?" + restrict,
                (cat.kb, cat.project, *args),
            )
        }
        if cat.project:
            pending = {
                r[0]: r[1:]
                for r in db._conn.execute(
                    f"""SELECT d.relative_path,sum(p.status='pending'),sum(p.status='unverified'),
                    sum(p.status='approved' AND p.proposal_type='listen')
                    FROM review_documents d JOIN cleaning_proposals p
                    ON d.project=p.project AND d.relative_path=p.relative_path AND d.version=p.version
                    WHERE d.active=1 AND d.project=? AND NOT ({WITHDRAWN_EDIT})"""
                    + restrict.replace("relative_path", "d.relative_path")
                    + " GROUP BY d.id",
                    (cat.project, *args),
                )
            }
        gaps = dict(
            db._conn.execute(
                "SELECT sub_kb,count(*) FROM gap_items WHERE kb=? AND project=? AND status='open'"
                + (" AND (sub_kb=? OR substr(sub_kb,1,length(?))=?)" if folder else "")
                + " GROUP BY sub_kb",
                (cat.kb, cat.project, *((folder, *args) if folder else ())),
            )
        )
    bad = cat.raw.incomplete_documents(project=cat.project, folder=folder) if cat._indexed else set()
    confirmed_bad = set()
    if cat.project and any(r["published_id"] and p.startswith(prefix) for p, r in cat.turns.items()):
        confirmed_bad = cat.s.index.store.incomplete_documents(project=cat.project, folder=folder)
    return pending, gaps, bad, confirmed_bad


def _item(cat, path, exists, counts, broken, confirmed_bad, parents, ordinary):
    cat.annotations.setdefault(canonical(path), {})
    ann = cat.ann(path)
    raw = cat._indexed.get(path)
    draft = cat.draft_basis(path)
    review = cat.turns.get(path)
    kind = material(cat.kb, path, ann, "original", has_review=bool(review))
    result = dict(relative_path=path, searchable=False)
    issues = []
    if not exists:
        issues.append("missing_file")
    else:
        try:
            if cat.prepare_original(path, parents):
                # No text or citation leaves this path. Share directory
                # resolution like a search preflight. Recheck each leaf and
                # the index snapshot before returning even a count.
                info = dict(
                    edition="original",
                    state="original",
                    source_tier=kind,
                    doc_id=raw["doc_id"],
                    chunk_count=raw["chunk_count"],
                )
                ordinary.append(path)
            else:
                info = cat.inspect(path)
        except (InputProblem, OSError) as exc:
            reason = (
                "pending_index"
                if str(exc) == PENDING
                else "not_indexed"
                if str(exc) == UNINDEXED
                else "changed"
            )
            issues.append(reason)
        else:
            result["edition"] = info["edition"]
            kind = info["source_tier"]
            if info["state"] == "stale":
                issues.append("stale_review")
            if info["doc_id"] in (confirmed_bad if info["edition"] == "confirmed" else broken):
                issues.append("incomplete_index")
            elif not info["chunk_count"]:
                issues.append("no_text")
            else:
                result["searchable"] = True
            if info["edition"] == "confirmed" and not raw:
                issues.append("original_not_indexed")
        if raw and raw.get("warnings_json"):
            warnings = json.loads(raw["warnings_json"])
            if warnings:
                issues.append("warning")
                pages = page_ocr.warned_pages(warnings, raw.get("page_count") or 0)
                if pages:
                    result["scan_pages_to_check"] = pages
    if draft:
        result.update(source_tier="working_draft", draft_basis=draft)
    else:
        result.update(source_tier=kind)
    if exists and review and not draft:
        pending, unverified, listen = counts.get(path, (0, 0, 0))
        for name, value in (
            ("pending_proposals", pending),
            ("unverified_notes", unverified),
            ("listen_notes", listen),
        ):
            if value:
                result[name] = value
        if pending or unverified or listen:
            issues.append("review")
    if issues:
        result["issues"] = issues
    return result


def _count(groups, gap_count, unreadable=0):
    out = Counter()
    kinds = Counter()
    issues = Counter()
    for rows in groups:
        on_disk = [r for r in rows if "missing_file" not in r.get("issues", ())]
        out["files"] += len(on_disk)
        if on_disk:
            out["sources"] += 1
            sample = on_disk[0]
            author = any(r["source_tier"] == "working_draft" for r in rows)
            kinds["working_draft" if author else sample["source_tier"]] += 1
            if any(r["searchable"] for r in rows):
                out["searchable_sources"] += 1
                if not author:
                    out["default_searchable"] += 1
        flags = {reason for row in rows for reason in row.get("issues", ())}
        issues.update(flags)
        if flags:
            out["issue_sources"] += 1
        if flags - {"review", "warning", "no_text"}:
            out["pending_sync"] += 1
        for row in rows:
            for name in ("pending_proposals", "unverified_notes", "listen_notes", "scan_pages_to_check"):
                if row.get(name):
                    out[name] += row[name]
    if unreadable:
        out["unreadable_directories"] = unreadable
    return dict(
        files=0,
        sources=0,
        searchable_sources=0,
        default_searchable=0,
        pending_sync=0,
        issue_sources=0,
        open_gaps=gap_count,
        by_type=dict(kinds),
        issues=dict(issues),
    ) | dict(out)


def _generations(cat):
    snapshots = []
    for store in (cat.raw, cat.s.db):
        with store._lock:
            snapshots.append(
                (store._conn.total_changes, store._conn.execute("PRAGMA data_version").fetchone()[0])
            )
    return snapshots


def _scope(cat, folder, detail):
    cat.s.ensure()
    exists, live, children, unreadable = _inventory(cat, folder)
    generation = _generations(cat)
    parents = {}
    ordinary = []
    pending, gaps, broken, confirmed_bad = _rows(cat, folder)
    paths = sorted(live | cat._indexed.keys())
    files = []
    groups = defaultdict(list)
    proof = []
    for path in paths:
        item = _item(cat, path, path in live, pending, broken, confirmed_bad, parents, ordinary)
        base = canonical(path)
        if path != base:
            # Do not turn a recognition sibling into another corroborating source.
            if base not in live and base[:-4] + ".PDF" in live:
                base = base[:-4] + ".PDF"
            item["derived"] = True
        groups[base].append(item)
        files.append(item)
        row = cat._indexed.get(path) or {}
        if detail != "brief":
            proof.append(
                (
                    path,
                    row.get("file_hash"),
                    row.get("source_stamp"),
                    cat.turns.get(path, {}).get("published_id"),
                )
            )
    if ordinary:
        parents.clear()
        for path in ordinary:
            check(cat.prepare_original(path, parents), CHANGED)
        check(generation == _generations(cat), CHANGED)
    cat.validate()
    cat.s.ensure()
    result = _count(groups.values(), sum(gaps.values()), unreadable)
    if not live:
        if not exists and not folder:
            result.update(empty_reason="unavailable", unreadable_directories=max(unreadable, 1))
        else:
            result["empty_reason"] = "empty" if exists else "no_directory"
    items = []
    if detail == "brief":
        return result, items, None
    if detail == "folders":
        buckets = defaultdict(list)
        prefix = folder + "/" if folder else ""
        for path, group in groups.items():
            part, separator, _ = path[len(prefix) :].partition("/")
            buckets[part if separator else ""].append(group)
        if buckets.get(""):
            items.append(dict(folder=folder, direct_only=True, **_count(buckets[""], gaps.get(folder, 0))))
        for sub in sorted(children | {s for s in buckets if s}):
            path = prefix + sub
            total = sum(n for p, n in gaps.items() if p == path or p.startswith(path + "/"))
            items.append(dict(folder=path, **_count(buckets[sub], total)))
    elif detail == "sources":
        for base, group in sorted(groups.items()):
            items.append(
                dict(
                    relative_path=next(
                        (r["relative_path"] for r in group if not r.get("derived")), group[0]["relative_path"]
                    ),
                    files=len(group),
                    searchable=any(r["searchable"] for r in group),
                    has_original=any(
                        not r.get("derived") and "missing_file" not in r.get("issues", ()) for r in group
                    ),
                    recognition_files=sum(bool(r.get("derived")) for r in group),
                    issues=sorted({i for row in group for i in row.get("issues", ())}),
                )
            )
    elif detail in ("files", "issues"):
        items = [r for r in files if detail == "files" or r.get("issues")]
    return (
        result,
        items,
        fingerprint(
            [
                cat.s.binding,
                cat.s.epoch,
                cat.s.space,
                cat.s.library_id,
                cat.s.project,
                cat.kb,
                folder,
                proof,
                files,
            ]
        ),
    )


def _merge(summaries):
    result = Counter()
    groups, issues = Counter(), Counter()
    for row in summaries:
        groups.update(row["by_type"])
        issues.update(row["issues"])
        result.update({k: v for k, v in row.items() if type(v) is int})
    return dict(result, by_type=dict(groups), issues=dict(issues))


def overview(
    catalogs,
    *,
    project,
    detail,
    kb=None,
    topic=None,
    sub_kb=None,
    max_bytes=8192,
    cursor=None,
    relative_path=None,
):
    kb = validate(detail, kb, topic, sub_kb, max_bytes, cursor, relative_path)
    folder = topic or sub_kb or ""
    data = dict(detail=detail, project=project or "", partial=False)
    if folder:
        data["folder"] = folder
    if detail == "sources":
        data.update(interview_count=None, participant_count=None)
    summaries = defaultdict(list)
    for cat in catalogs:
        check(not kb or cat.kb == kb, "请核对所选库。")
        if detail == "sources" and relative_path is not None:
            return source_details(cat, relative_path, folder, max_bytes, cursor)
        info, items, proof = _scope(cat, folder, detail)
        summaries[cat.kb].append(info)
        if (
            info.get("unreadable_directories")
            or info["pending_sync"]
            or info.get("scan_pages_to_check")
            or info["searchable_sources"] < info["sources"]
        ):
            data["partial"] = True
        if kb and info.get("empty_reason") and (cat.kb == "theory" or project):
            hint = (
                reading.empty_primary_hint(cat.s.engine, cat.project, folder, None)
                if cat.project
                else reading.empty_theory_hint(cat.s.engine, folder, None)
            )
            data.update(
                empty_reason=info["empty_reason"], **{k: v for k, v in hint.items() if k == "next_action"}
            )
        if detail != "brief":
            return reading.page(dict(data, kb=cat.kb, folder=folder), detail, items, max_bytes, cursor, proof)
    for key, rows in summaries.items():
        if key == "primary" and not project:
            data["primary"] = _merge(rows)
            data["project_count"] = len(rows)
        else:
            data[key] = rows[0]
    if not project and kb != "theory" and not data.get("primary"):
        data.update(project_count=0, primary=_count([], 0))
    check(reading.size(data) <= max_bytes, "概览超过 max_bytes，请指定 kb、项目或子库后再查。")
    return data


def _ranges(pages):
    """Do not expand gaps from a single source into hundreds of repeated file paths."""
    result = []
    for n in sorted(set(pages)):
        if result and result[-1][1] + 1 == n:
            result[-1][1] = n
        else:
            result.append([n, n])
    return result


def source_details(cat, rel, folder, budget, cursor):
    """Read only the named file and its local recognition siblings.

    Index availability, missing text and the original's independent
    identity are different properties. A filename alone does not prove a pair.
    """
    from . import literal

    scope = cat.s
    scope.ensure()
    root = scope.roots[cat.kb]
    selected = check_unlinked(root / rel, root)
    base = canonical(rel)
    check(selected.is_file() and parsers.is_indexable_file(selected), "未找到这个来源。请重新查看来源清单。")
    names = {rel}
    if base.lower().endswith(".pdf"):
        stem = base[:-4]
        for file in selected.parent.iterdir():
            if file.is_symlink() or not file.is_file():
                continue
            name = normalize_nfc(file.relative_to(root).as_posix())
            if (
                name.startswith(stem + ".")
                and name[len(stem) :].lower() in (".pdf", ".ocr.md", ".oxr.md")
                and (not folder or name.startswith(folder + "/"))
            ):
                names.add(name)
    seen = []
    saved = {}
    gaps = []
    incomplete = False
    for path in sorted(names, key=lambda n: (n != rel, n)):
        try:
            info = cat.inspect(path)
            entry = dict(
                **reading.pin(info),
                layout=cat.layout(info),
                role="recognition" if path != canonical(path) else "original",
                state=info["state"],
                indexed=bool(info["chunk_count"]),
                source_tier="working_draft" if info.get("draft_basis") else info["source_tier"],
            )
            absent = []
            if path.lower().endswith((".pdf", ".ocr.md", ".oxr.md")):
                parent = None
                if entry["role"] == "recognition":
                    parent = cat.raw_info(base) or cat.raw_info(base[:-4] + ".PDF")
                    entry["paired"] = bool(parent)
                if path.lower().endswith(".pdf"):
                    stored = scope.db.page_ocr_record(cat.kb, cat.project, path)
                    saved[path] = fingerprint(stored)
                    state = page_ocr.record(stored, info["source_version"])
                    ignored = state.get("ignored", ())
                    if ignored:
                        entry["marked_no_ocr"] = len(ignored)
                overlay = saved.get(path)
                key = fingerprint(
                    [
                        "group",
                        scope.binding,
                        scope.epoch,
                        scope.space,
                        scope.library_id,
                        cat.kb,
                        cat.project,
                        entry,
                        overlay,
                        parent["file_hash"] if parent else None,
                    ]
                )
                literal._read(cat, info, None, None, None, absent, saved, parent, key)
                if overlay is not None:
                    check(saved[path] == overlay, CHANGED)
                entry["missing_page_count"] = len(set(absent))
                entry["pages"] = info["page_count"] or None
                if entry["role"] == "recognition" and not parent:
                    entry["coverage"] = "unpaired"
                    incomplete = True
                gaps.extend(dict(member=len(seen), page_start=a, page_end=b) for a, b in _ranges(absent))
            if not entry["indexed"] or info["state"] == "stale" or absent:
                incomplete = True
        except (OSError, InputProblem, RuntimeError, ValueError):
            incomplete = True
            entry = dict(relative_path=path, status="unavailable", indexed=False)
        seen.append(entry)
    cat.validate()
    scope.ensure()
    for path, digest in saved.items():
        check(fingerprint(scope.db.page_ocr_record(cat.kb, cat.project, path)) == digest, CHANGED)
    payload = dict(
        detail="sources",
        kb=cat.kb,
        project=scope.project,
        folder=folder,
        members=seen,
        partial=incomplete,
        interview_count=None,
        participant_count=None,
    )
    return reading.page(
        payload,
        "missing_ranges",
        gaps,
        budget,
        cursor,
        [scope.binding, scope.library_id, scope.epoch, scope.space, rel, saved],
    )
