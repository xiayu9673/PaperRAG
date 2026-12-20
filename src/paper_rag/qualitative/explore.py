"""Project vocabulary → editable query proposal → explicit, version-bound execution."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from types import SimpleNamespace

from paper_rag.evidence_resolver import Resolver
from paper_rag.evidence_store import (
    NATURES,
    Records,
    check,
    encode,
    fingerprint,
    string,
)
from paper_rag.qualitative.codes import OPEN, STALE, Book, key, now, uid
from paper_rag.qualitative.comparison import (
    Matrix,
    conditions,
    matches,
    required,
)
from paper_rag.qualitative.curation import searchable
from paper_rag.qualitative.research import Research, ids

VIEWS = {
    "matrix": "矩阵",
    "bar": "条形图",
    "heat": "热力图",
    "list": "材料明细",
    "timeline": "事件时间线",
    "pairs": "编码共现",
}
UNITS = {
    "items": "摘录数",
    "marks": "赋码次数",
    "sources": "资料数",
    "presence": "有无",
}
NEGATIVE = re.compile(
    r"排除|不包含|不包括|不含|不出现|没有(?:被)?(?:提到|出现|提及|谈到|赋码)?|未(?:出现|提到|提及|谈到|赋码|见)|明确否认|否认|不曾|但没|没提"
)
RANGE_WORDS = {
    "overlap": r"重叠|交叠",
    "segment": r"同(?:一|个)?(?:段|发言|一段)|同一正文块",
    "item": r"同(?:一|个)?(?:句|摘录|原句)",
    "source": r"同(?:一|个|份|篇)?(?:文档|访谈|资料|文件|篇|份)",
    "case": r"同(?:一|个)?(?:村|社区|案例|组织|家庭|人)",
}
BAD = "无法按这组条件查询，请核对当前项目的案例、编码和统计范围。"


def first(text, patterns, fallback=""):
    return next((k for k, v in patterns.items() if re.search(v, text)), fallback)


def outline(rec):
    book = searchable(rec, Book(rec).book())
    paths = {}
    codes = []
    for code in book["codes"]:
        paths[code["id"]] = (
            (paths[code["parent_id"]] + " / ") if code["parent_id"] else ""
        ) + code["name"]
        if code["state"] in OPEN:
            codes.append(code)
    cases = Research(rec).case_headers()
    return codes, paths, cases


def spans(text, labels):
    """Prefer specific names, keeping repeated and ambiguous matches distinct."""
    matches = []
    for name, candidates in labels.items():
        if not name:
            continue
        for m in re.finditer(re.escape(name), text):
            matches.append((m.start(), m.end(), sorted(candidates)))
    found = []
    for a, b, v in sorted(matches, key=lambda x: (x[0] - x[1], x[0])):
        if not any(a < stop and b > start for start, stop, _ in found):
            found.append((a, b, v))
    return sorted(found)


def draft(rec, question):
    q = key(string(question, 1200, required=True))
    codes, paths, cases = outline(rec)
    warnings = []
    ambiguous = []
    term = re.search(
        r"(?:关键词|原句包含|原文含有|原句含|含文字|原文包含)\s*[：:]?\s*[“「‘\"']([^”」’\"']{1,160})[”」’\"']",
        q,
    )
    search = {}
    if term:
        search["phrase"] = term[1]
        q = q[: term.start()] + " " * len(term[0]) + q[term.end() :]
    labelmap = defaultdict(set)
    for c in codes:
        k = c["id"]
        for n in [c["name"], paths[k], *c.get("other_names", [])]:
            labelmap[key(n)].add(k)
            if "本人" in n:
                labelmap[key(n.replace("本人", "自己"))].add(k)
    exact = set(labelmap)
    for c in codes:
        # A common, short spoken label is only a tentative candidate. Prefer an
        # exact project term and report collisions instead of taking the first.
        n = key(c["name"])
        for prefix in (
            "需要",
            "必须",
            "申请人",
            "本人",
            "干部",
            "亲属",
            "村民",
            "居民",
            "再次",
            "主动",
            "被迫",
        ):
            if n.startswith(prefix) and len(n) - len(prefix) >= 2:
                tail = n[len(prefix) :]
                if tail not in exact:
                    labelmap[tail].add(c["id"])
    names = defaultdict(set)
    for c in cases:
        names[key(c["name"])].add(c["id"])
    selected = [v[0] for _, _, v in spans(q, names)]
    masked = list(q)
    positions = spans(q, labelmap)
    for a, b, _ in positions:
        masked[a:b] = " " * (b - a)
    text = "".join(masked)
    neg = NEGATIVE.search(
        re.sub(r"(?:不含|不包括)(?:子码|下级)", lambda m: " " * len(m[0]), text)
    )
    positive = []
    excluded = []
    for a, b, choices in positions:
        if len(choices) > 1:
            ambiguous.append({"text": q[a:b], "codes": choices})
            warnings.append("“" + q[a:b] + "”对应多个编码，请按层级选择。")
            continue
        if q[a:b] not in exact:
            warnings.append(
                "“" + q[a:b] + "”可能指“" + paths[choices[0]] + "”，请核对是否同义。"
            )
        bucket = excluded if neg and a >= neg.end() else positive
        if choices[0] not in bucket:
            bucket.append(choices[0])
    for literal in re.findall(r"[“「‘\"']([^”」’\"']+)[”」’\"']", q):
        if literal not in labelmap and literal not in names:
            warnings.append(
                "未能对应引号里的“" + literal + "”，请核对或改用原句关键词。"
            )
    if (
        not positive
        and not excluded
        and (term or re.search("所有编码|全部编码|各编码|每个编码", text))
    ):
        positive = [c["id"] for c in codes if not c["parent_id"]]
    if not positive and not excluded:
        warnings.append("没有识别出主列编码，请从本项目码本选取。")
    view = first(
        text,
        {
            "pairs": "共现图|共现关系|编码共现|概念共现",
            "bar": "柱状|条形|柱形",
            "heat": "热[力度]图|热力",
            "timeline": "时间线|时间轴|历程",
            "list": "列出|明细|原话|清单",
        },
        "matrix",
    )
    scope = first(text, RANGE_WORDS)
    joint = bool(
        re.search(r"同时|并且|共现|共同出现|一起|交集|既.+又|且|并有|都出现", text)
        or scope
    )
    any_of = bool(re.search(r"或者|或|任一|任意|至少一种|任选", text))
    if any_of and joint:
        warnings.append(
            "同时包含并列和交集说法。请确认主列与必要编码，必要时分两次查。"
        )
    filters = {}
    if view == "pairs" and not positive and not excluded and not ambiguous:
        positive = [c["id"] for c in codes if not c["parent_id"]]
    if joint and len(positive) > 1 and not any_of and view != "pairs":
        if not scope:
            warnings.append(
                "没有指明共同出现的范围。请核对是否指同一摘录、同一段、同份文档或同一案例。"
            )
        filters.update(intersect=positive[1], also=positive[2:], range=scope or "item")
        positive = positive[:1]
    if neg:
        warnings.append(
            "未赋码、通读后未见编码和明确否认有不同含义。请选择口径，明确否认须选用经核实的否认编码。"
        )
        if not excluded:
            warnings.append("未识别到排除对象，请重新选取。")
    if re.search("访谈|口述稿|转录稿", text):
        search["interview"] = True
    if re.search("已通读|完整检查|已读完", text):
        search["complete"] = True
    for field, tokens in (
        ("kind", {x["kind"] for x in cases}),
        ("period", {x["period"] for x in cases}),
    ):
        match = sorted(
            (x for x in tokens if x and key(x) in text), key=lambda x: (-len(x), x)
        )
        if len(match) > 1:
            warnings.append("识别到多个类型或时期，请在条件中选定本次范围。")
        if match:
            filters[field] = match[0]
    attrs = set()
    for c in cases:
        for pair in c["attributes"]:
            name, val = pair["name"], pair["value"]
            if val and (
                re.search(
                    re.escape(key(name))
                    + r"\s*(?:为|是|=|：|:|等于)?\s*"
                    + re.escape(key(val)),
                    text,
                )
                or len(val) >= 2
                and key(val) in text
                and key(name) in text
            ):
                attrs.add(
                    (
                        name,
                        val,
                        pair["period"]
                        if pair["period"] and key(pair["period"]) in text
                        else "",
                    )
                )
    filters["attributes"] = [
        {"name": n, "value": v, "period": p} for n, v, p in sorted(attrs)
    ]
    if re.search("只(?:计|看|用)?正式|仅正式|正式码", text):
        filters["formal"] = True
    if re.search("直接赋码|不含子码|不包括子码|不含下级|仅本级", text):
        filters["direct"] = True
    filters["relation"] = first(
        text, {"亲历": "亲历|亲身", "被提及": "被提及", "对照材料": "对照材料"}
    )
    topic_names = defaultdict(set)
    for t in rec.topics():
        topic_names[key(t["title"])].add(t["id"])
    topics = spans(text, topic_names)
    if len(topics) == 1 and len(topics[0][2]) == 1:
        filters["topic"] = topics[0][2][0]
    elif topics:
        warnings.append("研究问题或论点不唯一，请在条件中指定一项。")
    filters["role"] = first(
        text,
        {
            "反例": "反例|反驳",
            "支持": "支持证据|支持材料",
            "限定": "限定证据|限定材料",
            "背景": "背景材料",
        },
    )
    filters["edition"] = first(
        text,
        {"confirmed": "确认稿|校对稿", "original": "原始转录|原始稿|原稿"},
        "prefer",
    )
    for n in NATURES:
        if key(n) in text:
            search["nature"] = n
    if re.search(
        "之前|之后|至少\\d+|大于|小于|超过|前\\d+|多于|少于|因果|导致|相关性|除.+外",
        text,
    ):
        warnings.append(
            "问题里可能还有时间、数值或因果要求。这里只执行下方可核对的条件，无法直接判定因果或数值门槛。"
        )
    if re.search("原稿|原始转录", text) and re.search("确认稿|校对稿", text):
        warnings.append("原稿和确认稿不能重复计数，请选择优先使用的版本。")
    if len(selected) == 0 and re.search("两个村|两村|这[两几]个|该村|此村", text):
        warnings.append("请勾选所指案例，不会猜测“这几个”指哪些。")
    if search:
        filters["search"] = search
    if view == "pairs" and scope and scope != "item":
        warnings.append("编码共现只统计同一摘录内的不同赋码。其他范围请用交集查询。")
    unit = first(
        text,
        {
            "sources": "资料数|文档数|几份|多少份|按资料|按文档|几篇|访谈数",
            "marks": "赋码次数|编码次数|赋了几次",
            "presence": "有无|是否|哪些村|哪些案例",
        },
        "items",
    )
    return {
        "query": {
            "cases": list(dict.fromkeys(selected)),
            "columns": positive,
            "filters": filters,
        },
        "unit": unit,
        "view": view,
        "negative": bool(neg),
        "excluded": excluded,
        "ambiguities": ambiguous,
        "warnings": warnings,
    }


def canonical(data):
    check(isinstance(data, dict) and set(data) == {"query", "view", "unit"}, BAD)
    q = data["query"]
    check(isinstance(q, dict) and set(q) <= {"columns", "cases", "filters"}, BAD)
    check(
        isinstance(data["unit"], str)
        and data["unit"] in UNITS
        and isinstance(data["view"], str)
        and data["view"] in VIEWS,
        BAD,
    )
    f = q.get("filters", {})
    check(
        isinstance(f, dict)
        and set(f) <= set(conditions({})) | {"search", "range", "also"},
        BAD,
    )
    filters = conditions(f)
    columns = ids(q.get("columns", []))
    check(columns, "请选至少一个主列编码。")
    s = filters.get("search", {})
    check(
        data["view"] != "pairs" or len(columns) >= 2,
        "编码共现需要至少选择两个主列编码。",
    )
    check(
        not (set(columns + required(filters)) & set(s.get("without", []))),
        "同一个编码不能既要求出现又排除。",
    )
    return {
        "query": {
            "cases": ids(q.get("cases", [])),
            "columns": columns,
            "filters": filters,
        },
        "unit": data["unit"],
        "view": data["view"],
    }


def summary(rec, plan):
    from paper_rag.qualitative.findings import describe

    # Plan preview does not parse documents or fetch the stored original text.
    q = plan["query"]
    f = q["filters"]
    codes, paths, cases = outline(rec)
    active = {c["id"] for c in codes}
    topics = {t["id"]: t for t in rec.topics()}
    check(not f["topic"] or f["topic"] in topics, BAD)
    check(
        set(q["columns"] + required(f) + f.get("search", {}).get("without", []))
        <= active,
        BAD,
    )
    check(set(q["cases"]) <= {c["id"] for c in cases}, BAD)
    m = SimpleNamespace(
        filters=f,
        topics=topics,
        columns=q["columns"],
        cases=sorted(
            [
                c
                for c in cases
                if (not q["cases"] or c["id"] in q["cases"]) and matches(c, f)
            ],
            key=lambda x: key(x["name"]),
        ),
    )
    check(not f["kind"] or any(c["kind"] == f["kind"] for c in cases), BAD)
    check(not f["period"] or any(c["period"] == f["period"] for c in cases), BAD)
    return {
        "cases": [c["name"] for c in m.cases],
        "columns": [paths[k] for k in m.columns],
        "scope": describe(m, paths, True),
        "unit": UNITS[plan["unit"]],
        "view": VIEWS[plan["view"]],
    }


def reading(api, rec, body):
    item = rec.item(string(body.get("id"), 32))
    resolver = Resolver(api.engine, api.review, rec.project)
    p = resolver.resolve(item)
    check(p["valid"], "资料版本已变化，请先重新核对原件。")
    k = (rec.sid, item["source_id"], item["edition"], item["source_rev"])
    present = bool(
        rec.db.execute(
            "SELECT 1 FROM qa_readings WHERE space_id=? AND source_id=? AND edition=? AND source_rev=?",
            k,
        ).fetchone()
    )
    if "complete" in body:
        check(
            body.get("confirmed") is True
            and type(body["complete"]) is bool
            and present != body["complete"],
            STALE,
        )
        if present:
            rec.db.execute(
                "DELETE FROM qa_readings WHERE space_id=? AND source_id=? AND edition=? AND source_rev=?",
                k,
            )
        else:
            rec.db.execute("INSERT INTO qa_readings VALUES(?,?,?,?,?)", (*k, now()))
        rec.touch()
    resolver.verify()
    return {
        "complete": body.get("complete", present),
        "title": item["title_snapshot"],
        "edition": p["label"],
    }


def handle(api, action, body):
    store = api.store
    db = store._conn
    with store._lock, db:
        rec = Records(db, api.engine.config, body)
        check(rec.serial == body.get("serial"), STALE)
        if action == "draft":
            return draft(rec, body.get("question"))
        if action == "reading":
            return reading(api, rec, body)
        if action == "list":
            return {
                "queries": [
                    {
                        "id": x["id"],
                        "name": x["name"],
                        "plan": json.loads(x["plan"]),
                        "stamp": x["stamp"],
                    }
                    for x in rec.rows(
                        "SELECT * FROM qa_queries WHERE space_id=? ORDER BY stamp DESC"
                    )
                ]
            }
        if action == "delete":
            check(body.get("confirmed") is True)
            check(
                db.execute(
                    "DELETE FROM qa_queries WHERE space_id=? AND id=?",
                    (rec.sid, string(body.get("id"), 32)),
                ).rowcount,
                STALE,
            )
            rec.touch()
            return {"removed": True}
        if action == "preview":
            plan = canonical(body.get("plan"))
            return dict(
                **summary(rec, plan),
                ticket=api.remember("query", rec, (rec.serial, plan)),
            )
        check(
            action == "run" and body.get("confirmed") is True,
            "先核对条件，再确认查询。",
        )
        serial, plan = api.recall("query", rec, body)
        check(serial == rec.serial, STALE)
        m = Matrix(rec, plan["query"])
        name = string(body.get("save", ""), 100)
        if name:
            check(
                not rec.rows(
                    "SELECT id FROM qa_queries WHERE space_id=? AND name=?", name
                ),
                "这个查询名称已使用，请换一个名称。",
            )
    compact = body.get("compact") is True
    result = m.run(api, rec.project, compact=compact)
    with store._lock, db:
        current = Records(db, api.engine.config, rec.scope)
        check(current.serial == serial, STALE)
        if name:
            db.execute(
                "INSERT INTO qa_queries VALUES(?,?,?,?,?,?)",
                (current.sid, uid(), name, encode(plan), now(), fingerprint(plan)),
            )
            current.touch()
            result["serial"] = serial + 1
        api.tickets.pop(body["ticket"], None)
        if compact:
            from paper_rag.qualitative.overview import guard, packet

            resp = packet(
                api,
                Records(db, api.engine.config, rec.scope),
                plan["query"],
                result,
                guard(m),
            )
            return {"plan": plan, "result": resp["matrix"], "catalog": resp["catalog"]}
        result["ticket"] = api.remember(
            "matrix", current, (result["serial"], plan["query"])
        )
        return {"plan": plan, "result": result}


def validate(db):
    for row in db.execute("SELECT * FROM qa_queries"):
        plan = json.loads(row["plan"])
        check(plan == canonical(plan) and fingerprint(plan) == row["digest"])
        string(row["name"], 100, required=True)
        ids([row["id"]])
    for row in db.execute("SELECT * FROM qa_readings"):
        check(
            row["edition"]
            in ("original", "confirmed", "pdf", "scan", "snapshot", "text")
            and re.fullmatch("[a-f0-9]{64}", row["source_rev"])
        )


def assistant_draft(plan, allowed, spec):
    """An assistant can propose, but never execute or inspect a project query."""
    check(
        isinstance(spec, dict)
        and set(spec)
        <= {"columns", "cases", "all", "range", "unit", "view", "without", "absence"},
        BAD,
    )
    codes = {k: r["id"] for k, r in plan["codes"].items()}
    permitted = {
        alias for u in plan["units"] if u["batch"] in allowed for alias, _ in u["cases"]
    }
    cases = {f"C{i}": k for i, k in enumerate(plan["cases"], 1) if f"C{i}" in permitted}

    def convert(field, lookup):
        values = spec.get(field, [])
        check(
            isinstance(values, list)
            and all(isinstance(k, str) and k in lookup for k in values),
            BAD,
        )
        return ids([lookup[k] for k in values])

    filters = {}
    extra = convert("all", codes)
    if extra:
        filters.update(
            intersect=extra[0], also=extra[1:], range=spec.get("range", "item")
        )
    without = convert("without", codes)
    if without:
        filters["search"] = {"without": without, "absence": spec.get("absence", "")}
    return canonical(
        {
            "query": {
                "columns": convert("columns", codes),
                "cases": convert("cases", cases),
                "filters": filters,
            },
            "unit": spec.get("unit", "items"),
            "view": spec.get("view", "matrix"),
        }
    )
