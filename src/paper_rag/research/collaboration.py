"""Link decisions to existing Studio selections without delegating author privileges."""

from __future__ import annotations

import re

from paper_rag.evidence_resolver import Resolver
from paper_rag.evidence_store import Records, check, fingerprint, string

from . import reading
from .catalog import CHANGED, DENIED
from .verification import _source, verify

ROLES = ("支持", "反例", "限定", "背景", "待核", "可并存")


def identity(value):
    check(isinstance(value, str) and re.fullmatch("[0-9a-f]{32}", value), "请选择当前项目中的记录。")
    return value


def links(rows):
    check(isinstance(rows, list) and len(rows) <= 20, "一次最多关联 20 处摘录。")
    values = []
    for row in rows:
        check(isinstance(row, dict) and set(row) <= {"id", "role"}, "请提供摘录编号和用途。")
        role = row.get("role", "待核")
        check(role in ROLES, "请核对摘录用途。")
        value = dict(id=identity(row.get("id")), role=role)
        check(value not in values, "已选择这条摘录和用途。")
        values.append(value)
    return values


def edits(body):
    check(isinstance(body, dict) and set(body) <= {"title", "statement", "topic_id", "roles", "evidence"},
          "请核对要修改的内容。")
    result = {}
    for name, limit in (("title", 180), ("statement", 3000)):
        if name in body:
            result[name] = string(body[name], limit, required=True)
    if "topic_id" in body:
        result["topic_id"] = identity(body["topic_id"]) if body["topic_id"] else ""
    if "roles" in body:
        roles = body["roles"]
        check(isinstance(roles, list) and all(role in ROLES for role in roles), "请核对各处摘录用途。")
        result["roles"] = roles
    if "evidence" in body:
        result["evidence"] = links(body["evidence"])
    return result


def apply_changes(row, changes):
    """Project an immutable human decision over the original candidate."""
    refs = row["references"]
    if changes:
        row.setdefault("original", dict(title=row["title"], statement=row["statement"],
                                        roles=[r.get("role", "待核") for r in refs]))
    for key in ("title", "statement", "topic_id"):
        if key in changes:
            row[key] = changes[key]
    if "roles" in changes:
        check(len(changes["roles"]) == len(refs), "摘录数量有变化，请重新核对。")
        for ref, role in zip(refs, changes["roles"]):
            ref["role"] = role
    for item in changes.get("evidence", []):
        refs.append(dict(evidence_id=item["id"], role=item["role"]))
    check(len(refs) <= 20, "请按论点分开核对，每项最多 20 处摘录。")


def records(book):
    return Records(book.db, book.scope.engine.config, book.identity)


def resolver_for(scope):
    return Resolver(scope.engine, scope.core, scope.project)


def selection_key(item):
    return fingerprint([item["source_id"], item["edition"], item["source_rev"],
                        item["anchor_key"], item["selector"], item["exact"]])


def resolve_existing(rec, resolver, ref, *, context=False):
    item = rec.item(identity(ref["evidence_id"]))
    check(not ref.get("selection_key") or selection_key(item) == ref["selection_key"], CHANGED)
    info = resolver.resolve(item, context=context)
    check(info["valid"], info["reason"])
    return item, info


def existing_detail(ref, item, info):
    if info.get("original_only"):
        ref["evidence_status"] = "original_only"
    ref.update(quote=item["exact"], kb=item["kb"], relative_path=item["relative_path"],
               edition=item["edition"], location=info["location"], page=info["page"],
               segment_id=item["selector"].get("segment_id", ""), unit=item["selector"]["unit"])


def selection(scope, resolver, ref):
    """Never substitute a short prefix, raw chunk offset or unverified OCR hit."""
    cat = scope.catalog(ref["kb"])
    query = {k: v for k, v in ref.items() if k not in ("role", "linked_id", "selection_key")}
    hit = verify(cat, [query])["results"][0]
    check(hit["verified"], "依据未核实，请查看原句和版本。")
    info = cat.resolve(ref["relative_path"], edition=ref["edition"], revision=ref["revision"])
    src = _source(cat, resolver, info)
    selected = src.selection(hit["unit"], hit["start"], hit["stop"])
    check(selected["exact"] == ref["quote"], CHANGED)
    if src.edition == "scan":
        proof, _ = src.proof(selected)
        check(proof, CHANGED)
        selected["selector"]["proof"] = proof["token"]
    check(fingerprint([selected["source_rev"], selected["anchor_key"],
                       selected["selector"].get("proof")]) == ref["proof"], CHANGED)
    src.assert_current()
    cat.validate()
    return selected, src


def approval_links(book, row):
    """Runs in the decision transaction. Never overwrite a researcher's prior use."""
    rec, resolver = records(book), resolver_for(book.scope)
    topic = row.get("topic_id")
    if topic:
        rec.one("SELECT id FROM evidence_topics WHERE space_id=? AND id=?", identity(topic))
    mapped = []
    seen = set()
    for ref in row["references"]:
        if ref.get("evidence_id"):
            item, proof = resolve_existing(rec, resolver, ref)
            check(not proof.get("draft_basis"), "作者成果只能用于对照。请先核对原始出处。")
        else:
            selected, _ = selection(book.scope, resolver, ref)
            result = rec.save(selected, {})
            item = rec.item(result["id"])
            check(item["exact"] == selected["exact"] and item["selector"] == selected["selector"],
                  "同一位置有不同的核验记录，请先在研究证据中复核。")
        # Roles live on this paper decision. A shared excerpt may serve a
        # different purpose in another paragraph, even for the same topic.
        usage = item["id"], ref.get("role", "待核")
        check(usage not in seen, "同一摘录的用途重复，请核对或合并后再确认。")
        seen.add(usage)
        mapped.append(dict(id=item["id"], key=selection_key(item)))
    resolver.verify()
    if mapped:
        rec.touch()
    return mapped


def evidence_page(book, access, *, cursor=None, max_bytes=8192, studio=False, direct_scope=None):
    check(access in ("sources", "quotes"), DENIED)
    check(type(max_bytes) is int and 1024 <= max_bytes <= 60000, "请设置 1024 至 60000 字节的返回上限。")
    scope = direct_scope if book is None else book.scope
    scope.ensure()
    with scope.db._lock:
        if book is None:
            if not scope.space:
                return dict(evidence=[], total=0, next_cursor=None, access=access, topics=[])
            rec = Records(scope.db._conn, scope.engine.config, dict(project=scope.project,
                          space_id=scope.space[0], generation=scope.space[1]))
        else:
            book.validate()
            rec = records(book)
        topics = rec.topics()
        # A stable offset is valid only for the same collection and grant.
        stamp = fingerprint([rec.sid, rec.serial, book.book if book else "", access, scope.binding])[:20]
        start = 0
        if cursor:
            check(isinstance(cursor, str), "请重新获取摘录第一页。")
            tag, _, pos = cursor.partition(":")
            check(tag == stamp and pos.isdecimal() and len(pos) <= 9, "摘录已更新，请重新获取第一页。")
            start = int(pos)
        res = rec.query({}, offset=start, limit=100 if not studio else 50)
        if not studio and book:
            annotate_paper_uses(rec, res["items"], only=book.book)
    resolver = resolver_for(scope)
    rows = []
    data = dict(evidence=rows, total=res["total"], next_cursor=None, access=access)
    if access == "quotes":
        data["topics"] = [dict(id=t["id"], title=t["title"]) for t in topics]
    if not studio and access == "quotes":
        data["topic_count"] = len(topics)
        while data["topics"] and reading.size(data) > max_bytes // 4:
            data["topics"] = data["topics"][:len(data["topics"]) // 2]
    for item in res["items"]:
        proof = resolver.resolve(item)
        valid = proof["valid"]
        row = dict(id=item["id"], valid=valid, title=item["title_snapshot"] if studio else
                   "摘录 " + item["id"][:10].upper(), edition=item["edition"],
                   location=proof.get("location", "请核对原件"))
        if proof.get("draft_basis"):
            row.update(source_tier="working_draft", source_notice=proof["label"])
        row["roles"] = [u["role"] for u in item["uses"] if not u["pending"]]
        if valid:
            row["roles"].extend(u["role"] for u in item.get("paper_uses", []))
        if valid and access == "quotes":
            if not studio:
                row["paper_uses"] = [{k: u[k] for k in ("entry", "role")} for u in item.get("paper_uses", [])]
            row.update(quote=item["exact"], uses=[dict(topic_id=u["topic_id"], title=u["title"],
                       role=u["role"], pending=u["pending"]) for u in item["uses"]])
        if not studio and reading.size(data) + reading.size(row) + 120 > max_bytes:
            check(rows, "该摘录较长，请增大 max_bytes。")
            break
        rows.append(row)
    if start + len(rows) < res["total"]:
        data["next_cursor"] = f"{stamp}:{start+len(rows)}"
    if not studio:
        resolver.verify()
    scope.ensure()
    return data


def context(book, entry, number):
    check(type(number) is int and 1 <= number <= len(entry["references"]), "请重新选择依据。")
    ref = entry["references"][number - 1]
    resolver = resolver_for(book.scope)
    if ref.get("evidence_id"):
        with book.store._lock:
            item, info = resolve_existing(records(book), resolver, ref, context=True)
            existing_detail(ref, item, info)
        before, after = info["before"], info["after"]
    else:
        selected, src = selection(book.scope, resolver, ref)
        sel = selected["selector"]
        unit = src.unit(sel["unit"])
        before, after = unit["text"][:sel["start"]][-1200:], unit["text"][sel["stop"]:][:1200]
        ref.update(location=sel["location"], unit=sel["unit"], segment_id=sel["segment_id"])
    resolver.verify()
    book.scope.ensure()
    return dict(text=before + ref["quote"] + after, start=len(before),
                stop=len(before)+len(ref["quote"]), **{k: ref.get(k) for k in
                ("relative_path", "location", "edition", "unit", "kb", "segment_id")})


def annotate_paper_uses(rec, items, *, only=None):
    """Project current decisions, without changing or reassigning Studio roles."""
    if not items:
        return
    from .ledger import current
    targets = {item["id"]: item for item in items}
    topics = {t["id"]: t["title"] for t in rec.topics()}
    for book in rec.rows(
        """SELECT DISTINCT b.id,b.title FROM research_notebooks b
           JOIN research_entries e ON e.space_id=b.space_id AND e.book=b.id
           WHERE b.space_id=? AND e.kind='decision' AND json_type(e.payload,'$.linked')='array'"""
    ):
        if only and book["id"] != only:
            continue
        for row in current(rec.db, rec.sid, book["id"]).values():
            if row["decision"] != "accepted" or row.get("replaced_by") or row["kind"] in ("entity_rule", "checkpoint"):
                continue
            for ref in row["references"]:
                eid = ref.get("evidence_id") or ref.get("linked_id")
                if eid not in targets or ref.get("selection_key") != selection_key(targets[eid]):
                    continue
                targets[eid].setdefault("paper_uses", []).append(dict(
                    book=book["title"], entry=row["id"], title=row["title"], work=row["work"],
                    paragraph=row["paragraph"], note_id=row.get("note_id", ""),
                    role=ref.get("role", "待核"), topic=topics.get(row.get("topic_id"), ""),
                    statement=row["statement"],
                ))


# Normalize only unambiguous protocol values. No model may infer the
# relationship of an unknown role or upgrade an item to an author decision.
_ROLE_ALIASES = {
    "support": "支持", "supports": "支持", "counter": "反例",
    "counterexample": "反例", "counterevidence": "反例",
    "limit": "限定", "qualifier": "限定", "background": "背景", "pending": "待核",
    "compatible": "可并存",
}


def _submission_data(book,data):
    check("sources" not in data,
          "简报中的 sources 仅供定位。请用核验后的 references 或已授权的 evidence 提交依据。"
          "仅交接进度时可去掉 sources，保留待核事项。")
    value = data.copy()
    for field in ("references","evidence"):
        if not isinstance(data.get(field),list):
            continue
        value[field]=[]
        for i,raw in enumerate(data[field],1):
            check(isinstance(raw,dict),f"第 {i} 处依据格式不完整，请按字段填写。")
            ref=raw.copy()
            if "role" in ref:
                role=ref["role"]
                if isinstance(role,str):
                    role=_ROLE_ALIASES.get(role.strip().casefold(),role.strip())
                check(role in ROLES,f"第 {i} 处依据的用途不明确。role 请用支持、反例、限定、背景、待核或可并存。")
                ref["role"]=role
            if field=="references":
                check(all(ref.get(k) for k in ("quote","kb","relative_path","edition","revision","proof")),
                      f"第 {i} 处依据缺少核验信息。请逐字核引，带回 quote、kb、relative_path、edition、revision 和 proof。")
                if "layout" in ref:
                    # Validate the transient index coordinates once. A stored
                    # citation survives re-indexing via its exact selection proof.
                    check(ref["kb"] in ("theory","primary") and ref["edition"] in ("original","confirmed")
                          and isinstance(ref["relative_path"],str) and isinstance(ref["revision"],str),
                          f"第 {i} 处依据的来源不完整，请重新核对。")
                    catalog=book.scope.catalog(ref["kb"])
                    info=catalog.resolve(ref["relative_path"],edition=ref["edition"],revision=ref["revision"])
                    check(ref.pop("layout")==catalog.layout(info),f"第 {i} 处依据的索引位置已变，请重新检索核引。")
                    catalog.validate()
            value[field].append(ref)
    return value


def submit(book, arguments, access):
    """Keep batch retries per candidate, including retries of only the failed subset."""
    from paper_rag.feedback import InputProblem

    def one(kind, data, request, supersedes=None):
        check(isinstance(data, dict), "请按条目填写候选内容。")
        if data.get("evidence") or data.get("topic_id"):
            check(access == "quotes", "关联已有摘录前，请在工作台允许使用原句和用途。")
        return book.propose(kind, _submission_data(book,data), request, supersedes)

    kind, data, request = (arguments[k] for k in ("kind", "data", "request_id"))
    if kind != "batch":
        return one(kind, data, request, arguments.get("supersedes"))
    check(isinstance(data, dict) and set(data) == {"entries"} and not arguments.get("supersedes")
          and isinstance(request, str) and re.fullmatch("[A-Za-z0-9_-]{1,96}", request),
          "请写明批次编号及候选条目。")
    entries = data["entries"]
    check(isinstance(entries, list) and 1 <= len(entries) <= 20, "请每批提交 1 至 20 条候选。")
    keys = set()
    for row in entries:
        check(isinstance(row, dict) and set(row) <= {"key", "kind", "data", "supersedes"}
              and isinstance(row.get("key"), str) and re.fullmatch("[A-Za-z0-9_-]{1,96}", row["key"])
              and row["key"] not in keys, "请为各条候选提供互不重复的 key。")
        keys.add(row["key"])
    results = []
    for row in entries:
        book.scope.ensure()
        key = row["key"]
        try:
            receipt = one(row.get("kind"), row.get("data"), "b_" + fingerprint([request, key]),
                          row.get("supersedes"))
            results.append(dict(key=key, **receipt))
        except (InputProblem, OSError) as exc:
            # This response crosses an MCP boundary. No paths or raw exception details.
            note = "请核对权限、出处和请求编号后仅重试此项。"
            if isinstance(exc,InputProblem) and str(exc).startswith((
                "第 ", "请为该项判断附上依据", "请附实际来源", "关联已有摘录前",
                "相同请求编号已用于其他内容", "请核对稿件和记录用途", "简报中的 sources",
                "请选择本研究本登记的稿件","引文未能核对", "请将研究记录拆为",
            )):
                note = str(exc)
            results.append(dict(key=key, failed=True, error="未写入。"+note))
    return dict(entries=results, failed=sum(bool(x.get("failed")) for x in results),
                added=sum(x.get("repeated") is False for x in results),
                reused=sum(bool(x.get("repeated")) for x in results))
