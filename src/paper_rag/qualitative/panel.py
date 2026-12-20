"""Independent offline coders. Studio reveals a fixed cohort only after every final return."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

from paper_rag.evidence_resolver import Resolver
from paper_rag.evidence_store import Records, check, encode, fingerprint, string
from paper_rag.qualitative import wire
from paper_rag.qualitative.codes import OPEN, STALE, Book, now, proof_key, uid
from paper_rag.qualitative.exchange import registry
from paper_rag.qualitative.research import ids

FORMAT = "PaperRAG-independent/1"
INVALID = "不是本轮的完整终稿。请核对编码者、材料、选区和码本版本。"
CLOSED = "本轮已结束或已揭盲，不能再更改回交。"
CHANGED = "原件、页码或码本已经变化。本轮保留历史，不能再交付或采纳，请另开一轮。"
TEMPLATE = Path(__file__).with_name("coding_packet.html")


def manifest(api, rec, data):
    people = data.get("people")
    check(type(people) is int and 2 <= people <= 12, "每轮请选择 2 至 12 位编码者。")
    frame = {
        "title": string(data.get("title"), 120, required=True),
        "question": string(data.get("question"), 2000, required=True),
        "people": people,
        "items": {},
        "codes": {},
    }
    selected = ids(data.get("items"))
    chosen = ids(data.get("codes"))
    check(
        selected and chosen and len(selected) <= 2000,
        "请指定码本和 1 至 2000 条待编码摘录。",
    )
    resolver = Resolver(api.engine, api.review, rec.project)
    size = 0
    for n, k in enumerate(selected, 1):
        x = rec.item(k)
        check(resolver.resolve(x)["valid"], CHANGED)
        frame["items"][f"S{n}"] = {
            "id": k,
            "proof": proof_key(x),
            "length": len(x["exact"]),
            "text_hash": fingerprint(x["exact"]),
            "whole": x["edition"] == "scan",
        }
        size += len(x["exact"])
    check(size <= 1000000, "超过 100 万字，请缩小范围。")
    frame["characters"] = size
    resolver.verify()
    paths = {}
    codes = registry(rec)
    for x in codes:
        k = x["id"]
        paths[k] = (paths[x["parent_id"]] + " / " if x["parent_id"] else "") + x["name"]
    for n, k in enumerate(chosen, 1):
        row = next((c for c in codes if c["id"] == k), None)
        check(
            row and row["state"] in OPEN and row["codable"],
            "选中的编码已停用或仅为分组，请改选。",
        )
        frame["codes"][f"K{n}"] = {
            "id": k,
            "rev": row["rev"],
            "path": paths[k],
            "definition": row["definition"],
            "inclusion": row["inclusion"],
            "exclusion": row["exclusion"],
        }
    return frame


def ordered(entries):
    return sorted(entries.items(), key=lambda pair: int(pair[0][1:]))


def live(api, rec, frame):
    fresh = manifest(
        api,
        rec,
        {
            "title": frame["title"],
            "question": frame["question"],
            "people": frame["people"],
            "items": [x["id"] for _, x in ordered(frame["items"])],
            "codes": [x["id"] for _, x in ordered(frame["codes"])],
        },
    )
    check(fresh == {k: v for k, v in frame.items() if k != "slots"}, CHANGED)


def header(rec, k):
    return rec.one(
        "SELECT * FROM qa_panels WHERE space_id=? AND id=?",
        string(k, 32, required=True),
    )


def slots(frame):
    return {v: f"编码者 {i:02d}" for i, v in enumerate(frame["slots"], 1)}


def summary(rec, row):
    frame = json.loads(row["manifest"])
    got = {
        r["slot"]: r["stamp"]
        for r in rec.rows(
            "SELECT slot,stamp FROM qa_panel_votes WHERE space_id=? AND panel=?",
            row["id"],
        )
    }
    return {
        "id": row["id"],
        "stamp": row["stamp"],
        "rev": row["rev"],
        "title": frame["title"],
        "question": frame["question"],
        "people": frame["people"],
        "received": len(got),
        "items": len(frame["items"]),
        "codes": len(frame["codes"]),
        "characters": frame["characters"],
        "closed": bool(row["closed"]),
        "revealed": bool(row["revealed"]),
        "people_list": [
            {"name": name, "slot": i, "stamp": got.get(token)}
            for i, (token, name) in enumerate(slots(frame).items())
        ],
    }


def packet(rec, row, frame, index):
    check(type(index) is int and 0 <= index < frame["people"], INVALID)
    token = frame["slots"][index]
    check(
        not rec.rows(
            "SELECT slot FROM qa_panel_votes WHERE space_id=? AND panel=? AND slot=?",
            row["id"],
            token,
        ),
        "该席位已交终稿，不再重新发包。",
    )
    data = {
        "format": FORMAT,
        "panel": row["id"],
        "binding": row["digest"],
        "slot": token,
        "person": slots(frame)[token],
        "question": frame["question"],
        "codes": {
            k: {a: v for a, v in x.items() if a not in ("id", "rev")}
            for k, x in frame["codes"].items()
        },
        "items": [
            {"key": k, "text": rec.item(v["id"])["exact"], "whole": v["whole"]}
            for k, v in ordered(frame["items"])
        ],
    }
    # Escaping all markup openers also covers closing script tags in a transcript.
    html = TEMPLATE.read_text("utf8").replace(
        "PACKET_DATA",
        encode(data)
        .replace("<", r"\u003c")
        .replace(">", r"\u003e")
        .replace("&", r"\u0026"),
    )
    return wire.download(
        html.encode(), f"independent-{row['id'][:8]}-{index + 1:02d}.html"
    )


def validate_marks(frame, k, marks, unique=True):
    item = frame["items"][k]
    check(isinstance(marks, list) and len(marks) <= 100, INVALID)
    seen = set()
    for mark in marks:
        check(
            isinstance(mark, dict) and set(mark) == {"code", "start", "stop"}, INVALID
        )
        code, a, b = mark["code"], mark["start"], mark["stop"]
        check(
            type(a) is int
            and type(b) is int
            and 0 <= a < b <= item["length"]
            and isinstance(code, str)
            and code in frame["codes"]
            and (not item["whole"] or (a == 0 and b == item["length"])),
            INVALID,
        )
        check(not unique or (code, a, b) not in seen, INVALID)
        seen.add((code, a, b))
    return seen


def validate_answers(frame, answers):
    check(
        isinstance(answers, dict) and answers.keys() == frame["items"].keys(), INVALID
    )
    for k, x in answers.items():
        check(
            isinstance(x, dict)
            and set(x) == {"state", "marks", "reason"}
            and x["state"] in ("coded", "none", "unsure"),
            INVALID,
        )
        string(x["reason"], 1500, required=x["state"] == "unsure")
        check(
            bool(validate_marks(frame, k, x["marks"])) == (x["state"] == "coded"),
            INVALID,
        )


def incoming(rec, row, frame, body):
    raw, digest = wire.upload(body, 8 * 1024 * 1024)

    def clean(pairs):
        check(len({k for k, v in pairs}) == len(pairs), INVALID)
        return dict(pairs)

    try:
        data = json.loads(raw, object_pairs_hook=clean)
    except (ValueError, RecursionError):
        check(False, INVALID)
    check(
        isinstance(data, dict)
        and set(data) == {"format", "panel", "binding", "slot", "final", "answers"}
        and data["format"] == FORMAT
        and data["final"] is True
        and data["panel"] == row["id"]
        and data["binding"] == row["digest"]
        and data["slot"] in frame["slots"],
        INVALID,
    )
    check(
        not rec.rows(
            "SELECT slot FROM qa_panel_votes WHERE space_id=? AND panel=? AND slot=?",
            row["id"],
            data["slot"],
        ),
        "该编码者已提交终稿，不能覆盖。",
    )
    validate_answers(frame, data["answers"])
    for k, answer in data["answers"].items():
        text = rec.item(frame["items"][k]["id"])["exact"]
        check(
            all(text[m["start"] : m["stop"]].strip() for m in answer["marks"]), INVALID
        )
    return data, digest


def classify(answers):
    if any(x["state"] == "unsure" for x in answers):
        return "存疑"
    sets = [{(v["code"], v["start"], v["stop"]) for v in x["marks"]} for x in answers]
    if not any(sets):
        return "均未赋码"
    if not all(sets):
        return "部分未赋码"
    if all(s == sets[0] for s in sets):
        return "编码与范围一致"
    if all({x[0] for x in s} == {x[0] for x in sets[0]} for s in sets):
        return "范围不同"
    return "用码不同"


def comparison(rec, row, frame, stale):
    votes = {
        r["slot"]: json.loads(r["answers"])
        for r in rec.rows(
            "SELECT * FROM qa_panel_votes WHERE space_id=? AND panel=?", row["id"]
        )
    }
    check(
        row["revealed"] and set(votes) == set(frame["slots"]),
        "须收齐全部终稿并明确揭盲，才能对照。",
    )
    journal = defaultdict(list)
    for r in rec.rows(
        "SELECT * FROM qa_panel_decisions WHERE space_id=? AND panel=? ORDER BY rev",
        row["id"],
    ):
        journal[r["item"]].append(
            dict(rev=r["rev"], stamp=r["stamp"], **json.loads(r["data"]))
        )
    rows = []
    stats = Counter()
    for k, x in ordered(frame["items"]):
        answers = [dict(**votes[v][k], name=name) for v, name in slots(frame).items()]
        status = classify(answers)
        stats[status] += 1
        rows.append(
            {
                "key": k,
                "item": x["id"],
                "status": status,
                "answers": answers,
                "history": journal[k],
            }
        )
    pairwise = []
    for left, right in combinations(frame["slots"], 2):
        counts = Counter(
            classify([votes[left][k], votes[right][k]]) for k in frame["items"]
        )
        pairwise.append(
            {
                "left": slots(frame)[left],
                "right": slots(frame)[right],
                "counts": dict(counts),
            }
        )
    return {
        "rows": rows,
        "stats": dict(stats),
        "pairs": pairwise,
        "stale": stale,
        "labels": {k: x["path"] for k, x in frame["codes"].items()},
    }


def decide(api, rec, row, frame, body):
    k = string(body.get("item"), 20)
    check(k in frame["items"] and row["revealed"] and not row["closed"], CLOSED)
    history = rec.rows(
        "SELECT * FROM qa_panel_decisions WHERE space_id=? AND panel=? AND item=? ORDER BY rev DESC",
        row["id"],
        k,
    )
    prev = json.loads(history[0]["data"]) if history else {}
    mode = body.get("decision")
    check(mode in ("采纳", "暂缓", "保留分歧", "不赋码", "撤回"), INVALID)
    check(
        (prev.get("decision") == "采纳") == (mode == "撤回"),
        "请先撤回本次采纳，再作新的判断。",
    )
    result = {
        "decision": mode,
        "reason": string(
            body.get("reason", ""), 2000, required=mode in ("采纳", "保留分歧")
        ),
        "effects": [],
    }
    book = Book(rec)
    op = uid()
    if mode == "撤回":
        for mark in prev["effects"]:
            old = book.mark(mark["id"], mark["code"])
            check(
                old and old["active"] and old["rev"] == mark["rev"],
                "已有后续人工修改，不能直接撤回。请在原句中核对。",
            )
            book.record(
                mark["id"],
                book.code(mark["code"]),
                "撤回独立编码",
                active=False,
                rule=old["checked_rule"],
                proof=old["proof_key"],
                memo=old["memo"],
                op=op,
            )
    elif mode == "采纳":
        choices = body.get("marks")
        check(choices and validate_marks(frame, k, choices), INVALID)
        allowed = {
            tuple(sorted(m.items()))
            for v in rec.rows(
                "SELECT answers FROM qa_panel_votes WHERE space_id=? AND panel=?",
                row["id"],
            )
            for m in json.loads(v["answers"])[k]["marks"]
        }
        original = rec.item(frame["items"][k]["id"])
        resolver = Resolver(api.engine, api.review, rec.project)
        check(resolver.resolve(original)["valid"], CHANGED)
        sel = original["selector"]
        source = next(iter(resolver.sources.values()))
        for m in choices:
            check(
                tuple(sorted(m.items())) in allowed,
                "请选择实际回交的范围。其他修改请在原句编码中进行。",
            )
            code = book.code(frame["codes"][m["code"]]["id"])
            data = source.selection(
                sel["unit"], sel["start"] + m["start"], sel["start"] + m["stop"]
            )
            check(data["exact"] == original["exact"][m["start"] : m["stop"]], CHANGED)
            if original["edition"] == "scan":
                data["selector"]["proof"] = sel["proof"]
            saved = rec.save(data, {"nature": original["nature"]})
            item = rec.item(saved["id"])
            check(item["selector"] == data["selector"], CHANGED)
            if book.assign(
                item,
                {"codes": [code], "memo": result["reason"]},
                op,
                action="独立编码裁决",
            ):
                result["effects"].append(
                    {
                        "id": item["id"],
                        "code": code["id"],
                        "rev": book.mark(item["id"], code["id"])["rev"],
                    }
                )
        result["marks"] = choices
        resolver.verify()
    rec.db.execute(
        "INSERT INTO qa_panel_decisions VALUES(?,?,?,?,?,?)",
        (rec.sid, row["id"], k, len(history) + 1, now(), encode(result)),
    )
    return result


def handle(api, action, body):
    db = api.store._conn
    with api.store._lock, db:
        write = action in ("create", "accept", "reveal", "decide", "close")
        if write:
            db.execute("BEGIN IMMEDIATE")
        rec = Records(db, api.engine.config, body)
        check(body.get("serial") == rec.serial, STALE)
        if action == "list":
            return {
                "panels": [
                    summary(rec, x)
                    for x in rec.rows(
                        "SELECT * FROM qa_panels WHERE space_id=? ORDER BY stamp DESC"
                    )
                ]
            }
        if action == "preview":
            frame = manifest(api, rec, body)
            return {
                "title": frame["title"],
                "people": frame["people"],
                "question": frame["question"],
                "items": len(frame["items"]),
                "characters": frame["characters"],
                "codes": len(frame["codes"]),
                "ticket": api.remember("panel", rec, (rec.serial, frame)),
            }
        if write or action == "packet":
            check(body.get("confirmed") is True, "请先核对并确认。")
        if action == "create":
            serial, frame = api.recall("panel", rec, body)
            check(serial == rec.serial, STALE)
            live(api, rec, frame)
            ident = uid()
            data = dict(frame, slots=[uid() for _ in range(frame["people"])])
            db.execute(
                "INSERT INTO qa_panels VALUES(?,?,?,?,?,?,NULL,NULL)",
                (rec.sid, ident, 1, encode(data), fingerprint(data), now()),
            )
            rec.touch()
            return {"id": ident}
        row = header(rec, body.get("id"))
        frame = json.loads(row["manifest"])
        if action == "detail":
            try:
                live(api, rec, frame)
            except (ValueError, KeyError, OSError, RuntimeError):
                stale = True
            else:
                stale = False
            return dict(
                **summary(rec, row),
                stale=stale,
                comparison=comparison(rec, row, frame, stale)
                if row["revealed"]
                else None,
            )
        check(not row["closed"] and row["rev"] == body.get("rev"), STALE)
        if action != "close":
            live(api, rec, frame)
        col = None
        result = {}
        if action == "close":
            col = "closed"
        elif action == "decide":
            result = decide(api, rec, row, frame, body)
        else:
            check(not row["revealed"], CLOSED)
            if action == "packet":
                idx = body.get("slot")
                return packet(rec, row, frame, idx)
            if action in ("check", "accept"):
                data, digest = incoming(rec, row, frame, body)
                if action == "check":
                    return {
                        "name": slots(frame)[data["slot"]],
                        "count": len(data["answers"]),
                        "ticket": api.remember(
                            "ballot", rec, (row["id"], row["rev"], digest)
                        ),
                    }
                check(
                    api.recall("ballot", rec, body) == (row["id"], row["rev"], digest),
                    INVALID,
                )
                db.execute(
                    "INSERT INTO qa_panel_votes VALUES(?,?,?,?,?,?)",
                    (
                        rec.sid,
                        row["id"],
                        data["slot"],
                        now(),
                        encode(data["answers"]),
                        fingerprint(data["answers"]),
                    ),
                )
            else:
                check(
                    action == "reveal"
                    and summary(rec, row)["received"] == frame["people"],
                    "全部编码者分别提交终稿后才可揭盲。",
                )
                col = "revealed"
        if col:
            db.execute(
                f"UPDATE qa_panels SET {col}=? WHERE space_id=? AND id=?",
                (now(), rec.sid, row["id"]),
            )
        db.execute(
            "UPDATE qa_panels SET rev=rev+1 WHERE space_id=? AND id=?",
            (rec.sid, row["id"]),
        )
        rec.touch()
        return result


def validate(db):
    for row in db.execute("SELECT * FROM qa_panels"):
        f = json.loads(row["manifest"])
        args = (row["space_id"], row["id"])
        check(
            fingerprint(f) == row["digest"]
            and 2 <= f["people"] == len(ids(f["slots"])) <= 12
        )
        ids([x["id"] for x in f["items"].values()])
        check(f["codes"] and f["items"])
        for x in f["codes"].values():
            check(
                db.execute(
                    "SELECT 1 FROM qa_versions WHERE space_id=? AND code_id=? AND rev=?",
                    (*args[:1], x["id"], x["rev"]),
                ).fetchone()
            )
        votes = db.execute(
            "SELECT * FROM qa_panel_votes WHERE space_id=? AND panel=?", args
        ).fetchall()
        for v in votes:
            check(
                v["slot"] in f["slots"]
                and v["digest"] == fingerprint(json.loads(v["answers"]))
            )
            validate_answers(f, json.loads(v["answers"]))
        check(not row["revealed"] or len(votes) == f["people"])
        counts = Counter()
        for d in db.execute(
            "SELECT * FROM qa_panel_decisions WHERE space_id=? AND panel=? ORDER BY item,rev",
            args,
        ):
            counts[d["item"]] += 1
            value = json.loads(d["data"])
            check(
                row["revealed"]
                and d["item"] in f["items"]
                and counts[d["item"]] == d["rev"]
            )
            check(value["decision"] in ("撤回", "采纳", "不赋码", "保留分歧", "暂缓"))
            if value["decision"] == "采纳":
                validate_marks(f, d["item"], value["marks"])
