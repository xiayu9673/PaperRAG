"""Preview, revalidate and transfer a project-local REFI selection."""

from __future__ import annotations

import json
import re
import unicodedata
import uuid
import zipfile
import zlib
from xml.etree import ElementTree as ET

from paper_rag.evidence_resolver import Resolver
from paper_rag.evidence_store import Records, check, encode, fingerprint
from paper_rag.feedback import InputProblem
from paper_rag.qualitative import refi, wire
from paper_rag.qualitative.codes import OPEN, STALE, Book, key, now, proof_key, uid
from paper_rag.qualitative.research import Research, ids

STALE_FILE = "文件、材料或码本在预览后有变化，请重新预览。"
TYPE_ERROR = "请选择 QDC 码本或 QDPX 项目。"


def registry(rec):
    meta = {
        r["code_id"]: r
        for r in rec.rows("SELECT * FROM qa_refi_codes WHERE space_id=?")
    }
    out = []
    for code, depth in Book(rec).ordered():
        k = code["id"]
        attrs = meta.get(k, {})
        out.append(
            dict(
                code,
                depth=depth,
                guid=attrs.get("guid", refi.guid(k)),
                color=attrs.get("color", ""),
                codable=bool(attrs.get("codable", 1)),
            )
        )
    return out


def material(api, rec, body):
    fmt = body.get("format")
    check(fmt in ("qdc", "qdpx"), TYPE_ERROR)
    project = fmt == "qdpx"
    extras = body.get("extras") is True
    full = body.get("full") is True
    titles = body.get("titles") is True
    cases = body.get("cases", "none")
    check(cases in ("none", "alias", "names"))
    allcodes = {x["id"]: x for x in registry(rec) if x["state"] in OPEN}
    choices = set(ids(body.get("codes", [])))
    check(choices and choices <= allcodes.keys(), "请勾选要交换的可用编码。")
    include = set(choices)
    for k in choices:
        while k := allcodes[k]["parent_id"]:
            include.add(k)
    result = {"codes": [], "sources": [], "cases": [], "losses": {}}
    losses = result["losses"]
    if include - choices:
        losses["为保留层级同时包含的祖先码"] = len(include - choices)
    for k, c in allcodes.items():
        if k not in include:
            continue
        check(c["depth"] < 85, "层级太深，请先整理码本。")
        target = {
            "guid": c["guid"],
            "parent": allcodes[c["parent_id"]]["guid"] if c["parent_id"] else None,
            "name": c["name"],
            "definition": c["definition"],
            "codable": c["codable"],
            "color": c["color"],
        }
        if extras:
            target.update(
                {
                    field: c[field]
                    for field in ("inclusion", "exclusion", "example", "state")
                }
            )
        result["codes"].append(target)
    if not extras:
        losses["未附加纳入与排除条件、示例及状态"] = len(include)
    if not project:
        return result
    check(rec.project, "请先切到一手资料项目。")
    selected = ids(body.get("items", []))
    check(selected and len(selected) <= 2000, "请勾选 1 至 2000 条摘录。")
    resolver = Resolver(api.engine, api.review, rec.project)
    groups = {}
    by_item = {}
    pending = 0
    size = 0
    for k in selected:
        item = rec.item(k)
        proof = resolver.resolve(item)
        check(proof["valid"], "有原句或页码依据已变，请重新核验后再导出。")
        sel = item["selector"]
        descriptor = (item["source_id"], item["edition"], item["source_rev"])
        if descriptor not in groups:
            sid = str(uuid.uuid5(uuid.UUID(rec.sid), encode(descriptor)))
            name = item["title_snapshot"] if titles else f"资料 {len(groups) + 1:02d}"
            source = {"guid": sid, "name": name, "text": "", "selections": []}
            groups[descriptor] = source
            if full:
                check(
                    item["edition"] in ("text", "original", "confirmed", "snapshot"),
                    "影印、PDF 及识别稿只支持导出选中原句，请取消整份正文。",
                )
                doc = resolver.read(
                    item["kb"],
                    item["relative_path"],
                    item["edition"],
                    sel["review_version"],
                )
                units = [doc.unit(i)["text"] for i in range(doc.total)]
                starts = [0]
                for text in units:
                    starts.append(starts[-1] + len(text) + 2)
                source["starts"] = starts
                source["text"] = "\n\n".join(units)
                size += len(source["text"].encode())
        source = groups[descriptor]
        if not full:
            size += len(item["exact"].encode()) + 2
        check(size <= refi.MAX_EXPANDED - refi.MAX_XML, "正文合计过大，请缩小范围。")
        marks = []
        for m in rec.rows(
            "SELECT * FROM qa_marks WHERE space_id=? AND item_id=? AND active=1 ORDER BY code_id",
            k,
        ):
            if m["code_id"] not in choices:
                continue
            c = allcodes[m["code_id"]]
            if m["proof_key"] != proof_key(item) or m["checked_rule"] != c["rule_rev"]:
                pending += 1
                continue
            marks.append(c["guid"])
        sid = str(uuid.uuid5(uuid.UUID(rec.sid), "selection/" + k))
        by_item[k] = sid
        source["selections"].append(
            {
                "guid": sid,
                "codes": marks,
                "unit": sel["unit"],
                "pos": sel["start"],
                "quote": item["exact"],
                "location": proof["location"],
            }
        )
    for src in groups.values():
        chunks = []
        start = 0
        for sel in sorted(src["selections"], key=lambda s: (s["unit"], s["pos"])):
            if full:
                start = src["starts"][sel["unit"]] + sel["pos"]
            sel.update(start=start, stop=start + len(sel["quote"]))
            if not full:
                chunks.append(sel["quote"])
                start = sel["stop"] + 2
        if not full:
            src["text"] = "\n\n".join(chunks)
        src.pop("starts", None)
        check(
            len(src["text"]) <= 2000000
            and len(src["text"].encode()) <= refi.MAX_SOURCE,
            "有单份文本过大，请分批导出。",
        )
        check(
            all(
                src["text"][s["start"] : s["stop"]] == s["quote"]
                for s in src["selections"]
            ),
            STALE_FILE,
        )
        result["sources"].append(src)
    check(len(groups) <= 2047, "来源过多，请分批导出。")
    if cases != "none":
        for case in Research(rec).records("case"):
            links = [by_item[l["id"]] for l in case["items"] if l["id"] in by_item]
            if case["archived"] or not links:
                continue
            result["cases"].append(
                {
                    "name": case["name"]
                    if cases == "names"
                    else f"案例 {len(result['cases']) + 1:02d}",
                    "links": links,
                }
            )
    if cases != "none" and not result["cases"]:
        losses["所选摘录没有可导出的案例关联"] = 1
    if pending:
        losses["未导出的待复核赋码"] = pending
    losses[
        "仅保留整理后的正文，省略排版和原始附件"
        if full
        else "仅拼接所选摘录，原文段距与重叠位置不保留"
    ] = len(groups)
    if result["cases"]:
        losses["仅保留案例与选文的关联，不含属性和关系类型"] = len(result["cases"])
    resolver.verify()
    return result


def overview(data):
    rows = [(src, s) for src in data["sources"] for s in src["selections"]]
    return {
        "codes": len(data["codes"]),
        "sources": len(data["sources"]),
        "cases": len(data["cases"]),
        "selections": len(rows),
        "assignments": sum(len(s["codes"]) for _, s in rows),
        "characters": sum(len(x["text"]) for x in data["sources"]),
        "examples": [
            {
                "name": src["name"],
                "start": s["start"],
                "stop": s["stop"],
                "quote": src["text"][s["start"] : s["stop"]][:180],
            }
            for src, s in rows[:50]
        ],
        "losses": data["losses"],
        "labels": [
            {
                "name": c["name"],
                "definition": c["definition"],
                "category": not c["codable"],
            }
            for c in data["codes"][:50]
        ],
    }


def unique(name, taken):
    v = name
    n = 0
    while key(v) in taken:
        n += 1
        tail = f"（导入 {n}）"
        v = name[: 80 - len(tail)] + tail
    taken.add(key(v))
    return v


def plan_import(rec, data, reuse):
    registry_rows = registry(rec)
    known = {x["guid"]: x for x in registry_rows}
    taken = {}
    paths = {}
    for x in registry_rows:
        parent = x["parent_id"]
        taken.setdefault(parent, set()).add(x["name_key"])
        paths[parent, x["name_key"]] = x
    names = {
        key(x["name"]) for x in rec.rows("SELECT name FROM qa_cases WHERE space_id=?")
    }
    instructions = []
    duplicates = []
    links = {}
    used = set()
    for x in data["codes"]:
        foreign = x["guid"]
        parent = links.get(x["parent"])
        same = known.get(foreign)
        by_name = paths.get((parent, key(x["name"])))
        existing = same or (by_name if reuse else None)
        if (
            existing
            and existing["state"] in OPEN
            and existing["parent_id"] == parent
            and existing["codable"] == x["codable"]
            and all(
                existing[k] == x[k]
                for k in ("name", "definition", "inclusion", "exclusion", "example")
            )
        ):
            check(
                existing["id"] not in used,
                "两条外来编码将指向同一本地码，请取消复用后重试。",
            )
            used.add(existing["id"])
            links[foreign] = existing["id"]
            instructions.append({"existing": existing["id"], "name": x["name"]})
            continue
        name = unique(x["name"], taken.setdefault(parent, set()))
        if name != x["name"] or same:
            duplicates.append([x["name"], name])
        instructions.append({"name": name, "reset": bool(same)})
        links[foreign] = "new/" + foreign
    case_names = [unique(c["name"], names) for c in data["cases"]]
    return {
        "actions": instructions,
        "case_names": case_names,
        "caseRenames": [
            [c["name"], n]
            for c, n in zip(data["cases"], case_names, strict=True)
            if c["name"] != n
        ],
        "renames": duplicates,
        "reused": len(used),
        "created": len(instructions) - len(used),
    }


def install(api, rec, data, steps, digest, created):
    book = Book(rec)
    casework = Research(rec)
    code_ids = {}
    op = uid()
    for x, step in zip(data["codes"], steps["actions"], strict=True):
        if step.get("existing"):
            local = step["existing"]
        else:
            fresh = book.create(
                dict(
                    name=step["name"],
                    parent_id=code_ids.get(x["parent"]),
                    **{
                        f: x[f]
                        for f in (
                            "definition",
                            "inclusion",
                            "exclusion",
                            "example",
                            "state",
                        )
                    },
                ),
                op,
            )
            local = fresh["id"]
            rec.db.execute(
                "INSERT INTO qa_refi_codes VALUES(?,?,?,?,?)",
                (
                    rec.sid,
                    local,
                    refi.new_guid() if step["reset"] else x["guid"],
                    x["color"],
                    int(x["codable"]),
                ),
            )
        code_ids[x["guid"]] = local
    items = {}
    added = 0
    if data["sources"]:
        check(
            rec.project
            and rec.project not in api.engine.config.mounted_primary_projects,
            "只读挂载不能接收项目文本，请改用本机管理的项目。",
        )
        root = api.engine.config.resolve_primary_projects()[rec.project]
        resolver = Resolver(api.engine, api.review, rec.project)
        for n, src in enumerate(data["sources"], 1):
            label = (
                re.sub(
                    r"[^\w\u3400-\u9fff -]",
                    "_",
                    unicodedata.normalize("NFC", src["name"]),
                )[:40].strip()
                or "资料"
            )
            name = f"REFI-{label}-{op[:12]}-{n}.refi.txt"
            file = root / name
            with file.open("xb") as f:
                created.append(file)
                f.write(src["text"].encode("utf8"))
            current = resolver.read("primary", name, "text")
            for sel in src["selections"]:
                source = current.selection(0, sel["start"], sel["stop"])
                check(
                    source["exact"] == src["text"][sel["start"] : sel["stop"]],
                    refi.POSITION,
                )
                saved = rec.save(source, {"nature": "待分"})
                items[sel["guid"]] = saved["id"]
                if sel["codes"]:
                    added += len(
                        book.assign(
                            rec.item(saved["id"]),
                            {"codes": [book.code(code_ids[k]) for k in sel["codes"]]},
                            op,
                            action="项目交换导入",
                        )
                    )
        resolver.verify()
    for case, name in zip(data["cases"], steps["case_names"], strict=True):
        casework.save(
            "case",
            {
                "name": name,
                "items": [
                    {"id": i, "relation": "待判断"}
                    for i in dict.fromkeys(items[k] for k in case["links"])
                ],
            },
        )
    summary = {
        "codes": steps["created"],
        "reused": steps["reused"],
        "sources": len(created),
        "selections": len(set(items.values())),
        "assignments": added,
        "cases": len(data["cases"]),
        "losses": data["losses"],
    }
    rec.db.execute(
        "INSERT INTO qa_refi_imports VALUES(?,?,?,?)",
        (rec.sid, digest, now(), encode(summary)),
    )
    rec.touch()
    return summary


def parsed(raw, opts):
    try:
        return refi.load(raw, opts["format"], opts["offsets"])
    except InputProblem:
        raise
    except (
        ET.ParseError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        RecursionError,
        UnicodeError,
        zipfile.BadZipFile,
        OverflowError,
        OSError,
        RuntimeError,
        zlib.error,
    ):
        check(False, refi.BAD)


def handle(api, action, body):
    st = api.store
    db = st._conn
    created = []
    try:
        with st._lock, db:
            rec = Records(db, api.engine.config, body)
            check(body.get("serial") == rec.serial, STALE)
            if action == "imports":
                return {
                    "rows": [
                        dict(stamp=r["stamp"], **json.loads(r["report"]))
                        for r in rec.rows(
                            "SELECT * FROM qa_refi_imports WHERE space_id=? ORDER BY stamp DESC"
                        )
                    ]
                }
            if action == "export-preview":
                opts = {
                    k: body[k]
                    for k in (
                        "format",
                        "codes",
                        "items",
                        "titles",
                        "full",
                        "cases",
                        "extras",
                        "offsets",
                    )
                    if k in body
                }
                check(opts.get("offsets", "exclusive") in refi.OFFSETS)
                data = material(api, rec, opts)
                return dict(
                    **overview(data),
                    ticket=api.remember(
                        "refi-out", rec, (rec.serial, opts, fingerprint(data))
                    ),
                )
            if action == "export":
                serial, opts, token = api.recall("refi-out", rec, body)
                check(
                    body.get("confirmed") is True and serial == rec.serial, STALE_FILE
                )
                data = material(api, rec, opts)
                check(fingerprint(data) == token, STALE_FILE)
                raw = refi.dump(
                    data,
                    opts["format"],
                    opts.get("extras") is True,
                    opts.get("offsets", "exclusive"),
                )
                verify = parsed(
                    raw,
                    {
                        "format": opts["format"],
                        "offsets": opts.get("offsets", "exclusive"),
                    },
                )
                check(
                    overview(verify)["assignments"] == overview(data)["assignments"],
                    refi.BAD,
                )
                return wire.download(raw, "PaperRAG." + opts["format"])
            check(action in ("preview", "import"), TYPE_ERROR)
            raw, digest = wire.upload(body)
            if action == "preview":
                opts = {
                    "format": body.get("format"),
                    "offsets": body.get("offsets", "exclusive"),
                    "reuse": body.get("reuse") is True,
                }
            else:
                serial, opts, expected = api.recall("refi-in", rec, body)
                check(
                    body.get("confirmed") is True
                    and serial == rec.serial
                    and expected == digest,
                    STALE_FILE,
                )
            check(
                not rec.rows(
                    "SELECT 1 FROM qa_refi_imports WHERE space_id=? AND digest=?",
                    digest,
                ),
                "该文件已经导入本项目。没有重复添加。",
            )
            data = parsed(raw, opts)
            if data["sources"]:
                check(
                    rec.project
                    and rec.project not in api.engine.config.mounted_primary_projects,
                    "只读项目不能接收文本。请切换到本机管理的项目，或仅导入 QDC 码本。",
                )
            steps = plan_import(rec, data, opts["reuse"])
            if action == "preview":
                return dict(
                    **overview(data),
                    **steps,
                    ticket=api.remember("refi-in", rec, (rec.serial, opts, digest)),
                )
            db.execute("BEGIN IMMEDIATE")
            result = install(api, rec, data, steps, digest, created)
            result["files"] = [p.name for p in created]
            api.tickets.pop(body["ticket"], None)
            return result
    except BaseException:
        for file in created:
            file.unlink(missing_ok=True)
        raise


def validate(db):
    for row in db.execute("SELECT * FROM qa_refi_codes"):
        check(
            refi.guid(row["guid"]) == row["guid"]
            and (not row["color"] or re.fullmatch("#[a-fA-F0-9]{6}", row["color"]))
        )
        if not row["codable"]:
            check(
                not db.execute(
                    "SELECT 1 FROM qa_marks WHERE space_id=? AND code_id=? AND active=1",
                    (row["space_id"], row["code_id"]),
                ).fetchone()
            )
    for row in db.execute("SELECT * FROM qa_refi_imports"):
        info = json.loads(row["report"])
        check(
            re.fullmatch("[a-f0-9]{64}", row["digest"])
            and all(
                type(info[k]) is int and info[k] >= 0
                for k in (
                    "codes",
                    "reused",
                    "sources",
                    "cases",
                    "assignments",
                    "selections",
                )
            )
        )
