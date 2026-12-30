"""Local PDF comparison. Coordinates describe source spans, not verification decisions."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re
import secrets

from paper_rag.feedback import InputProblem
from paper_rag.platform_utils import check_unlinked
from paper_rag.pdf_worker import pdf_session

STALE = "原件、识别稿或所选文字已变化。请同步后重新打开原图核对。"
UNSAFE = "请从当前资料中选择有明确页码的原文。"
WHERE = "kb=? AND project=? AND relative_path=?"
ROLES = {"原文", "行名", "列名", "年份", "单位", "表头", "脚注"}
LAYERS = {"native": "原生文字", "extra": "按页补扫", "ocr": "本地识别稿", "oxr": "云端识别稿"}


def require(ok, message=STALE):
    if not ok:
        raise InputProblem(message)


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def valid_region(r, limit):
    if not isinstance(r, dict) or any(type(r.get(k)) is not int for k in ("start", "end")):
        return False
    box = r.get("box")
    return (
        0 <= r["start"] < r["end"] <= limit
        and isinstance(box, (list, tuple))
        and len(box) == 4
        and all(type(n) in (int, float) and math.isfinite(n) for n in box)
        and 0 <= box[0] < box[2] <= 1
        and 0 <= box[1] < box[3] <= 1
    )


def sealed(value):
    return dict(value, checksum=digest(encode(value)))


def intact(mapping):
    return isinstance(mapping, dict) and mapping.get("checksum") == digest(
        encode({k: v for k, v in mapping.items() if k != "checksum"})
    )


def page_mapping(mapping, pdf, page, side=""):
    if not mapping:
        return None
    return sealed(dict(mapping, pdf=pdf, page=page, side=side))


def ordered(regions, limit):
    return (
        isinstance(regions, list)
        and all(valid_region(r, limit) for r in regions)
        and all(a["end"] <= b["start"] for a, b in zip(regions, regions[1:]))
    )


def regions_for(text, mapping, *, page=None, pdf=None):
    if not mapping or not isinstance(mapping, dict) or mapping.get("digest") != digest(text):
        return []
    if page is not None and (
        not intact(mapping) or mapping.get("page") != page or mapping.get("pdf") != pdf
    ):
        return []
    regions = mapping.get("regions")
    if not ordered(regions, len(text)):
        return []
    return [dict(start=r["start"], end=r["end"], box=list(r["box"])) for r in regions]


def geometry(text):
    rows = getattr(text, "regions", [])
    if not rows:
        return None
    mapping = dict(digest=digest(text), regions=rows)
    return mapping if regions_for(text, mapping) else None


def store_ocr(db, kb, project, rel, result, epoch=None):
    """Discard stale geometry, never replace a newer map with a late OCR result."""
    from paper_rag import recognition_guard as guard

    if not getattr(result, "pdf_digest", "") or not getattr(result, "output_digest", ""):
        return
    scope = kb, project if kb == "primary" else "", rel
    # Both files were already committed. Their owner might have moved, or
    # another recognition might have finished while this result was queued.
    try:
        pdf, side = result.source_pdf, result.output_md
        versions = (guard.version(pdf), guard.version(side))
        if (
            not all(versions)
            or versions[0][1] != result.pdf_digest
            or versions[1][1] != result.output_digest
        ):
            return
        rows = [
            (*scope, str(page), encode(page_mapping(m, result.pdf_digest, int(page), result.output_digest)))
            for page, m in (result.region_map or {}).items()
        ]

        def fresh():
            return (epoch is None or db.scan_epoch == epoch) and all(
                guard.identity(check_unlinked(path).stat()) == stamp[0]
                for path, stamp in zip((pdf, side), versions)
            )

        with db._lock, db._conn:
            if not fresh():
                return
            db._conn.execute(f"DELETE FROM scan_evidence WHERE {WHERE} AND kind='geometry'", scope)
            db._conn.executemany("INSERT INTO scan_evidence VALUES(?,?,?,'geometry',?,?)", rows)
            if not fresh():
                raise InputProblem(STALE)
    except (OSError, InputProblem):
        # A concurrent move or replacement invalidated this optional result.
        # The durable text is already committed. Page-level reading still works.
        return


def _side_pages(path, wanted):
    from paper_rag.parsers import _DERIVED_PAGE

    found, blocked, damaged = {}, set(), set()
    current = None
    with path.open("r", encoding="utf-8-sig") as stream:
        for line in stream:
            match = _DERIVED_PAGE.fullmatch(line.strip())
            if match:
                a, b = match.group(3, 4)
                first, last = int(a), int(b or a)
                pages = [n for n in wanted if first <= n <= last]
                p, q = match.group(1, 2)
                consistent = not p or (int(p) > 0 and int(q or p) - int(p) == last - first)
                current = first if first == last and pages and consistent else None
                if current is None or current in found:
                    blocked.update(pages)
                    current = None
                else:
                    found[current] = []
            elif re.match(r"^#{1,6}\s*\[\s*(?:原文页码|原书页码|PDF\s*p\.)", line.strip(), re.I):
                # Broken delimiters must not append a different page to this one.
                current = None
                damaged.update(wanted - found.keys())
            elif current is not None:
                found[current].append(line)
    blocked.update(damaged - found.keys())
    return {n: "".join(lines).strip() for n, lines in found.items() if n not in blocked}, blocked


def _native(doc, page, image):
    from paper_rag.ocr_geometry import native_text

    source = doc[page - 1]
    text = native_text(source)
    thumb = ""
    if image:
        from paper_rag.scan_pages import _thumbnail

        thumb = _thumbnail(doc, page)
    from paper_rag.parsers import is_scan_page

    return str(text), regions_for(text, geometry(text)), thumb, is_scan_page(source, text)


def _layer(kind, text, regions, revision):
    return dict(
        kind=kind,
        label=LAYERS[kind],
        text=str(text),
        regions=regions,
        revision=digest(encode([revision, kind, text, regions])),
        precision="region" if regions else "page",
    )


def _parts(chosen, pages):
    """Explicit, ordered excerpts. A table heading never becomes quoted running text."""
    require(isinstance(chosen, list) and 1 <= len(chosen) <= 16, "请先选择一段原文。")
    items, quotes, seen = [], [], set()
    for piece in chosen:
        require(isinstance(piece, dict), UNSAFE)
        page, kind = piece.get("page"), piece.get("kind")
        role = piece.get("role", "原文")
        require(type(page) is int and page in pages and role in ROLES, UNSAFE)
        source = next((x for x in pages[page]["layers"] if x["kind"] == kind), None)
        require(source and source["revision"] == piece.get("revision"))
        a, b = piece.get("start"), piece.get("end")
        require(
            type(a) is int and type(b) is int and 0 <= a < b <= len(source["text"]) and b - a <= 3000,
            UNSAFE,
        )
        text = source["text"][a:b]
        require(text.strip() and text == piece.get("text"))
        printed = piece.get("printed", "")
        require(
            isinstance(printed, str)
            and re.fullmatch(
                r"[0-9A-Za-z一二三四五六七八九十百千〇零两上下中卷附甲乙丙丁-]{0,16}", printed
            ),
            "请核对原书页码，无法确认时留空。",
        )
        ident = page, kind, a, b, role
        require(ident not in seen, "同一段文字已经选过。")
        seen.add(ident)
        if role == "原文":
            if quotes:
                require(page == quotes[-1] + 1, "跨页原文须从前往后逐页核实，中间不能跳过缺页。")
            quotes.append(page)
        boxes = [r["box"] for r in source["regions"] if r["start"] < b and a < r["end"]]
        items.append(
            dict(
                page=page,
                printed=printed,
                kind=kind,
                revision=source["anchor"],
                role=role,
                start=a,
                end=b,
                text=text,
                boxes=boxes,
            )
        )
    require(quotes, "至少选择一段原文，表头和脚注可以另附。")
    require(
        len({x["page"] for x in items}) <= 3 and max(pages) - min(pages) <= 2, "每条引文最多核对相邻三页。"
    )
    return items


def _citation(name, items):
    lines = []
    for part in items:
        place = f"PDF 第 {part['page']} 页"
        if part["printed"]:
            place += f" · 原书第 {part['printed']} 页"
        lines.append(f"〔{part['role']} · {place} · {LAYERS[part['kind']]}〕{part['text']}")
    return "\n".join(lines) + "\n出处　" + name + "（已逐页核对原文）"


def _positions(text, term):
    """Whitespace-insensitive matches with exact original code point offsets."""
    raw = [i for i, c in enumerate(text) if not c.isspace()]
    body = "".join(text[i] for i in raw)
    at = body.find(term)
    while at >= 0:
        yield raw[at], raw[at + len(term) - 1] + 1
        at = body.find(term, at + 1)


_EDGE = re.compile(
    r"^(?:注(?:释)?\s*\d*\s*[：:]|[（(]\d+[)）]|脚注|表\s*\d|续表|[①-⑳]|\[\d+\]|第\s*\d+\s*页|[—–-]\s*\d+\s*[—–-]|"
    r"Table\s+\d|Note[s]?[.:]|Page\s+\d)",
    re.I,
)


def safe_span(segment, source, page, cross):
    # Judge the complete lines at both edges, even when the user searched
    # a suffix without its footnote marker. Never bridge a change of column.
    text, a, b = source["text"], segment["start"], segment["end"]
    start = text.rfind("\n", 0, a) + 1
    stop = text.find("\n", b)
    lines = text[start : stop if stop >= 0 else len(text)].splitlines()
    if cross and (page["uncertain"] or (page["suspected"] and source["kind"] == "native")):
        return False
    if cross or len(lines) > 1:
        if any(_EDGE.match(line.strip()) for line in lines):
            return False
        if cross and any(line.strip().isdecimal() for line in (lines[0], lines[-1])):
            return False
    boxes = [r["box"] for r in source["regions"] if r["start"] < b and r["end"] > a]
    for left, right in zip(boxes, boxes[1:]):
        if left[2] < right[0] and right[0] - left[0] > 0.19 and right[1] < left[1]:
            return False
    return True


def matching(pages, query):
    """Link only the tail and head of adjacent physical pages in one text stream.

    Repeated headers, footnotes, column boundaries and discontinuous OCR are
    never stripped to make a query fit. Exact strings are leads only.
    """
    term = "".join(query.split())
    if not term:
        return []
    require(len(term) <= 500, "请缩短到 500 字以内再定位。")
    matches = []
    for kind in LAYERS:
        stream = []
        for number, page in sorted(pages.items()):
            layer = next((item for item in page["layers"] if item["kind"] == kind), None)
            if not layer or not layer["text"].strip() or (stream and number != stream[-1][0] + 1):
                stream.clear()
            if not layer or not layer["text"].strip():
                continue
            stream.append((number, layer))
            # Search only windows ending on this page. Use each position once.
            parts = [x["text"] for _, x in stream]
            combined = "".join(parts)
            for a, b in _positions(combined, term):
                if b <= len(combined) - len(parts[-1]):
                    continue
                offset, found = 0, []
                for pn, source in stream:
                    text = source["text"]
                    left, right = max(0, a - offset), min(b - offset, len(text))
                    offset += len(text)
                    if right > left:
                        found.append(
                            dict(
                                page=pn,
                                kind=kind,
                                start=left,
                                end=right,
                                text=text[left:right],
                                revision=source["revision"],
                                role="原文",
                            )
                        )
                # A shared page-edge label is not a continuation of a sentence.
                # Do not discard matching words on one page.
                by_page = dict(stream)
                if len(found) > 1 and any(
                    by_page[prev["page"]]["text"].strip().splitlines()[edge].strip()
                    == by_page[nxt["page"]]["text"].strip().splitlines()[edge].strip()
                    for prev, nxt in zip(found, found[1:])
                    for edge in (0, -1)
                ):
                    continue
                if not all(
                    safe_span(x, by_page[x["page"]], pages[x["page"]], len(found) > 1) for x in found
                ):
                    continue
                matches.append(found)
                if len(matches) >= 51:
                    return matches
    return matches


def validate_restore(conn, projects):
    for kb, project, rel, kind, item, raw in conn.execute("SELECT * FROM scan_evidence"):
        # A project may have been renamed outside PaperRAG. Preserve offline
        # references under their old names. Never attach them by basename.
        require(
            (kb == "theory" and not project)
            or (
                kb == "primary"
                and project
                and not project.startswith(".")
                and not any(c in project for c in ("/", "\\", "\0"))
            )
        )
        require(
            rel.lower().endswith(".pdf")
            and not Path(rel).is_absolute()
            and "\\" not in rel
            and all(not s.startswith(".") for s in rel.split("/"))
        )
        payload = json.loads(raw)
        require(intact(payload) and re.fullmatch("[a-f0-9]{64}", payload.get("pdf", "")))
        if kind == "geometry":
            require(item.isdecimal() and int(item) > 0 and isinstance(payload.get("regions"), list))
            require(payload.get("page") == int(item) and ordered(payload["regions"], 10**8))
            require(all(re.fullmatch("[a-f0-9]{64}", payload.get(k, "")) for k in ("side", "digest")))
        else:
            require(kind == "quotation" and re.fullmatch("[a-f0-9]{24}", item))
            parts = payload.get("parts")
            require(
                isinstance(parts, list)
                and 0 < len(parts) <= 16
                and all(
                    type(x["page"]) is int
                    and x["page"] > 0
                    and x["role"] in ROLES
                    and x["kind"] in LAYERS
                    and isinstance(x["text"], str)
                    for x in parts
                )
            )

            require(
                isinstance(payload.get("sources"), dict)
                and set(payload["sources"]) == {p["kind"] for p in parts if p["kind"] in ("ocr", "oxr")}
            )
            require(all(re.fullmatch("[a-f0-9]{64}", v) for v in payload["sources"].values()))
            numbers = [p["page"] for p in parts if p["role"] == "原文"]
            require(numbers and numbers == list(range(numbers[0], numbers[0] + len(numbers))))
            require(max(p["page"] for p in parts) - min(p["page"] for p in parts) <= 2)
            require(type(payload.get("count")) is int and all(p["page"] <= payload["count"] for p in parts))
            for part in parts:
                require(type(part["start"]) is int and type(part["end"]) is int and part["start"] >= 0)
                require(part["end"] - part["start"] == len(part["text"]) and 1 <= len(part["text"]) <= 3000)
                require(re.fullmatch("[a-f0-9]{64}", part["revision"]))
                require(
                    re.fullmatch(
                        r"[0-9A-Za-z一二三四五六七八九十百千〇零两上下中卷附甲乙丙丁-]{0,16}",
                        part["printed"],
                    )
                )
                require(
                    isinstance(part["boxes"], list)
                    and all(valid_region(dict(start=0, end=1, box=b), 1) for b in part["boxes"])
                )


def validate_supplements(conn):
    # Supplements are also present in pre-14 archives. Never accept mismatched geometry.
    for row in conn.execute("SELECT page_ocr_json FROM doc_annotations WHERE page_ocr_json<>''"):
        data = json.loads(row[0])
        for key, mapping in data.get("regions", {}).items():
            text = data.get("texts", {}).get(key) or data.get("drafts", {}).get(key)
            require(text and regions_for(text, mapping, page=int(key), pdf=data["hash"]))


def _tables(doc, number):
    from paper_rag.table_layout import extract

    unresolved = []
    return extract(doc[number - 1], unresolved=unresolved), unresolved


def inspect(engine, body, resolve, *, research_binding=None):
    """Open one physical page, check nearby spans, or explicitly save/copy/revoke a quote."""
    from paper_rag import backup, page_ocr, recognition_guard as guard
    from paper_rag.studio_db import normalize_relative_path

    kb, project, rel = body.get("kb"), body.get("project") or "", body.get("rel_path")
    require(
        isinstance(project, str) and ((kb == "primary" and project) or (kb == "theory" and not project)),
        UNSAFE,
    )
    require(
        isinstance(rel, str)
        and rel == normalize_relative_path(rel)
        and rel.lower().endswith(".pdf")
        and not Path(rel).is_absolute()
        and all(not p.startswith(".") for p in Path(rel).parts),
        UNSAFE,
    )
    scope = kb, project, rel
    action = body.get("action")
    require(action in ("page", "find", "tables", "confirm", "copy", "revoke", "review", "outline"), UNSAFE)
    require(research_binding is None or action == "tables", UNSAFE)
    root, ro = resolve(engine, kb, project)
    path = check_unlinked(root / rel, root)
    db = engine.studio_store
    store = engine.get_store(kb)
    epoch = db.scan_epoch
    document = store.indexed_source(str(path.resolve()))
    require(document and document["project"] == project and document["relative_path"] == rel)
    pdf_hash = document["file_hash"]
    file_state = guard.version(path)
    require(file_state and file_state[1] == pdf_hash)
    if body.get("doc_id") is not None:
        require(body["doc_id"] == document["doc_id"])
    if body.get("pdf_revision"):
        require(body["pdf_revision"] == pdf_hash)
    raw = db.page_ocr_record(*scope)
    extra = page_ocr.record(raw, pdf_hash)
    versions = page_ocr.companion_stamps(path)

    # Bind interactive selections to the current workspace. Durable records use
    # the PDF digest and actual text layers, so a verified move can keep them.
    def current_binding():
        return digest(
            encode(
                [
                    backup.workspace(engine.config),
                    str(root),
                    db.scan_epoch,
                    db.research_library_id(),
                    *scope,
                    pdf_hash,
                    db.research_epoch(project),
                ]
            )
        )

    binding = current_binding()
    if research_binding is None and (action not in ("page", "outline") or body.get("binding") is not None):
        require(body.get("binding") == binding)

    def verify():
        require(resolve(engine, kb, project) == (root, ro) and db.scan_epoch == epoch)
        require(guard.identity(check_unlinked(path, root).stat()) == file_state[0])
        require(versions == page_ocr.companion_stamps(path) and raw == db.page_ocr_record(*scope))
        require(binding == current_binding())

    if action == "outline":
        from paper_rag.pdf_structure import outline
        require(body.get("pdf_revision") == pdf_hash and body.get("doc_id") == document["doc_id"])
        sections = outline(path, pdf_hash)
        verify()
        require(store.indexed_source(str(path.resolve())) == document)
        return {"ok": True, "sections": sections}

    def quotes():
        with db._lock:
            return {
                r["item"]: json.loads(r["payload"])
                for r in db._conn.execute(
                    f"SELECT item,payload FROM scan_evidence WHERE {WHERE} AND kind='quotation' ORDER BY rowid DESC",
                    scope,
                )
            }

    records = {} if action == "tables" else quotes()
    token = body.get("token")
    selected = body.get("parts")
    if action in ("review", "copy", "revoke"):
        require(isinstance(token, str) and token in records)
        if action == "revoke":
            require(body.get("confirmed") is True, "请先确认撤销。")
            verify()
            with db._lock, db._conn:
                require(db.scan_epoch == epoch)
                require(
                    db._conn.execute(
                        f"DELETE FROM scan_evidence WHERE {WHERE} AND kind='quotation' AND item=?",
                        (*scope, token),
                    ).rowcount
                    == 1
                )
            return {"removed": True}
        require(records[token]["pdf"] == pdf_hash)
        selected = records[token]["parts"]

    if action in ("page", "find", "tables"):
        first = body.get("page")
        last = body.get("last", first) if action != "page" else first
        limit = 8 if action == "tables" else 3
        require(
            type(first) is int and type(last) is int and first <= last < first + limit,
            f"请选择连续的 1 至 {limit} 页。",
        )
        wanted = set(range(first, last + 1))
    else:
        require(
            isinstance(selected, list)
            and 1 <= len(selected) <= 16
            and all(isinstance(x, dict) and type(x.get("page")) is int for x in selected),
            UNSAFE,
        )
        wanted = {x["page"] for x in selected}
        require(max(wanted) - min(wanted) <= 2, "请在相邻三页内核对。")
    pages = {}
    with pdf_session(path, "核对原图") as (count, apply):
        require(1 <= min(wanted) <= max(wanted) <= count, "所选页超出 PDF 范围。")
        for n in sorted(wanted):
            native, regions, image, is_scan = apply(_native, n, action == "page")
            layers = []
            if native.strip():
                layers.append(_layer("native", native, regions, [pdf_hash, n]))
            text = extra.get("texts", {}).get(str(n))
            if text:
                rows = regions_for(text, extra.get("regions", {}).get(str(n)), page=n, pdf=pdf_hash)
                layers.append(_layer("extra", text, rows, [pdf_hash, n]))
            pages[n] = dict(page=n, layers=layers, image=image, uncertain=False, suspected=is_scan)
            if action == "tables":
                pages[n]["tables"], pages[n]["unresolved_regions"] = apply(_tables, n)

    side_versions = {}
    for kind in ("ocr", "oxr"):
        side = check_unlinked(path.with_suffix("." + kind + ".md"), root)
        if not side.is_file():
            continue
        index = store.indexed_source(str(side.resolve()))
        if not index or index["project"] != project or not guard.matches(side, path, store, project, root):
            for page in pages.values():
                page["uncertain"] = True
            continue
        side_hash = guard.digest(side)
        if index["file_hash"] != side_hash:
            for page in pages.values():
                page["uncertain"] = True
            continue
        side_versions[kind] = side_hash
        values, blocked = _side_pages(side, wanted)
        for n in blocked:
            pages[n]["uncertain"] = True
        for n, text in values.items():
            if not text or text.startswith("<!--"):
                continue
            mapping = None
            if kind == "ocr":
                with db._lock:
                    row = db._conn.execute(
                        f"SELECT payload FROM scan_evidence WHERE {WHERE} AND kind='geometry' AND item=?",
                        (*scope, str(n)),
                    ).fetchone()
                if row:
                    mapping = json.loads(row[0])
                    if mapping.get("side") != side_hash or mapping.get("pdf") != pdf_hash:
                        mapping = None
            pages[n]["layers"].append(
                _layer(
                    kind, text, regions_for(text, mapping, page=n, pdf=pdf_hash), [pdf_hash, n, side_hash]
                )
            )

    for data in pages.values():
        for entry in data["layers"]:
            # Durable citations survive a verified move. New selections also
            # carry the current source identity to prevent same-file reuse.
            entry["anchor"] = entry["revision"]
            if action in ("page", "find", "confirm"):
                entry["revision"] = digest(encode([scope, entry["anchor"]]))
        if data["suspected"] and not any(x["kind"] != "native" for x in data["layers"]):
            data["uncertain"] = True
    verify()
    if action == "tables":
        from paper_rag import table_layout, table_review

        for data in pages.values():
            for entry in data["layers"]:
                kind = entry["kind"]
                if kind == "native":
                    continue
                unresolved = []
                found = table_layout.from_regions(
                    entry["text"], entry["regions"], unresolved=unresolved
                )
                data["unresolved_regions"].extend(dict(gap, layer=kind) for gap in unresolved)
                data["tables"].extend(dict(t, layer=kind) for t in found)
        bounds = [binding, research_binding, first, last]
        # Changes to an OCR layer can leave all visible numbers and their
        # rectangles unchanged. Pin coverage cursors and selections to the
        # actual text and geometry, not just these surviving numbers.
        layers = digest(encode([
            [n, data["uncertain"], [x["revision"] for x in data["layers"]]]
            for n, data in pages.items()
        ]))
        bounds.append(layers)
        opts = body.get("table_request", {})
        header, cells = table_review.review(pages, bounds, opts)
        header["_layers"] = layers
        verify()
        if research_binding is not None:
            return header, cells
        if "calculation" in header:
            require(body.get("cursor") is None, "复算时请直接提交所选格子。")
        return table_review.deliver(header, cells, 60000, body.get("cursor"), opts, bounds)
    if action == "page":
        # No stored excerpt is returned before its current sources are rechecked.
        entries = [
            dict(
                token=k,
                pages=sorted({p["page"] for p in row["parts"]}),
                stale=(
                    row["pdf"] != pdf_hash
                    or any(side_versions.get(k) != v for k, v in row.get("sources", {}).items())
                    or any(
                        p["page"] == first
                        and not any(
                            x["kind"] == p["kind"] and x["anchor"] == p["revision"]
                            for x in pages[first]["layers"]
                        )
                        for p in row["parts"]
                    )
                ),
            )
            for k, row in records.items()
        ]
        return dict(**pages[first], binding=binding, total=count, records=entries, read_only=ro)
    if action == "find":
        query = body.get("query")
        require(isinstance(query, str) and query.strip(), "请填写需要核对的原句。")
        results = matching(pages, query)
        verify()
        return dict(
            matches=results[:50],
            more=len(results) > 50,
            unread=[n for n, v in pages.items() if v["uncertain"] or not v["layers"]],
            verified=False,
        )
    parts = _parts(selected, pages)
    payload = sealed(
        dict(
            pdf=pdf_hash,
            count=count,
            parts=parts,
            sources={p["kind"]: side_versions[p["kind"]] for p in parts if p["kind"] in side_versions},
        )
    )
    verify()
    if action == "confirm":
        require(body.get("confirmed") is True, "请逐页核对原图后再确认。")
        with db._lock, db._conn:
            require(db.scan_epoch == epoch and raw == db.page_ocr_record(*scope))
            token = next((key for key, value in records.items() if value == payload), None)
            if token is None:
                token = secrets.token_hex(12)
                db._conn.execute(
                    "INSERT INTO scan_evidence VALUES(?,?,?,'quotation',?,?)",
                    (*scope, token, encode(payload)),
                )
            require(
                guard.identity(check_unlinked(path, root).stat()) == file_state[0]
                and versions == page_ocr.companion_stamps(path)
            )
    else:
        require(records[token] == payload)
    return dict(token=token, parts=parts, citation=_citation(path.name, parts), verified=True)
