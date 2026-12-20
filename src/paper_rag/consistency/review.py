"""Closed-catalogue supplement selection and independently authorized, cited readings."""

from __future__ import annotations

import itertools
import json
import math
import re
from collections import defaultdict

from paper_rag.evidence_store import check, encode, fingerprint
from paper_rag.feedback import InputProblem

from . import agent, gaps, scope, support

PROTOCOL = "cited-1"
SELECT = (
    agent.COMMON
    + """
只申请必要的补证，不作判断。pairs 每行是[对号,左主句,右主句]。目录 directory 按对号列出[补证号,所属段号,用途]。
只返回一个 JSON 对象，每个对号的值是本对要回读的零至两个补证号数组。不要重复或跨对引用。示例 {"x1":["b1a"],"x2":[]}。"""
)
JUDGE = (
    agent.COMMON
    + """
每行 pairs 是[对号,左主句,右主句]。context 按对号列出本对获准的[补证号,所属段号,用途,原文]。只依本对材料。
同名不能确认同一人，调任也可能是同一人。核对单位和履历。分开同一工程的开工和完工、拨付和实际领款、计酬和实领。
政策先核适用地区、对象、事项、有效期和例外。注意至少、至多包含等号。能同时成立或明确不适用用 N。
缺会改变结论的关键材料用 U 并指出缺什么，不凭猜测填补。
只返回单一 JSON 对象，键为全部对号，每个值为 [标签,左主句短引,右主句短引,45字以内的核对依据,所依据的补证号数组]。
即使 N 和 U 也要主引和理由。两处短引必须在各自主句中连续、逐字、唯一，保留关键否定和条件。若有重复可在数组末尾再加左右起点（从零起，Unicode 码点）。
列全作出判断所需的补证号，不得使用别对的号。仅凭主句时填空数组。不得在理由中复述姓名或联系方式。
示例 {"x1":["U","原话甲","原话乙","适用日期缺失",["b1a"]]}。"""
)


def target_scope(ledger, body):
    """No prior decisions, opinions, names, notes or unrelated source material on the wire."""
    rec, row, snap, local, events = ledger.read(body)
    check(rec.scope["generation"] == row["generation"], scope.STALE)
    pid = body.get("pair_id")
    check(isinstance(pid, str) and pid, support.INVALID)
    _, _, _, ends, _ = ledger.selected(body, pid)
    history = support.index(events)[pid]
    check(type(body.get("basis_revision")) is int and body["basis_revision"] == len(history), support.CHANGED)
    refs = support.select(history, body.get("support_ids", []))
    mode = body.get("supplement", "none")
    check(not refs or mode != "none", "请为已选补证指定发送方式。")
    check(not body.get("share_terms"), "定向复核不附词表。")
    check(
        all(len(a["exact"]) <= support.LIMIT for a in ends + [r["anchor"] for r in refs]),
        "定向复核每段最多 420 字。请重新选取完整、较短的原话，不要截断政策条件。",
    )
    require = sorted(r["id"] for r in support.active(history).values() if r["required"])
    requirements = gaps.index(events)[pid]
    gaps.verify_version(body, requirements)
    target = dict(pair_id=pid, ends=ends, refs=refs, revision=len(history), needed=require)
    if requirements:
        target["gap_revision"] = len(requirements)
    live, invalid = scope.refresh(ledger.core, rec.project, snap, sources(snap, target))
    check(not invalid, scope.STALE)
    validate_target(snap, body["run_id"], target, events, live)
    return snap, local, events, target


def sources(snap, target):
    if not target:
        return None
    return {snap["units"][e["id"]]["source"] for e in target["ends"] + [r["anchor"] for r in target["refs"]]}


def validate_target(snap, rid, target, events, live):
    pid = target["pair_id"]
    check(len(support.index(events)[pid]) == target["revision"], support.CHANGED)
    check(len(gaps.index(events)[pid]) == target.get("gap_revision", 0), gaps.CHANGED)
    scope.verify_ends(snap, target["ends"], live)
    for ref in target["refs"]:
        support.prove(snap, rid, pid, target["ends"], ref, live)


def slot(edge, n, i, signature):
    return f"b{n}{chr(97 + i)}" + fingerprint([edge, signature])[:4]


class Reader:
    def __init__(self, body, target):
        self.mode = body.get("supplement", "none")
        self.target = target
        self.selected = {}
        self.limit = body.get("request_limit")
        check(self.limit is None or type(self.limit) is int and self.limit > 0, "请填写本轮允许的请求次数。")
        check(self.mode in ("none", "bounded", "directory"))
        if target:
            check(
                self.mode != "bounded" or len(target["refs"]) <= 2,
                "一次最多直接读入两条补证。更多材料可改用目录。",
            )
            check(self.mode != "directory" or 1 <= len(target["refs"]) <= 8, "目录请选择一到八条补证。")
            check(
                body.get("policy") is True
                or not any(r["binding"]["edition"] == "policy" for r in target["refs"]),
                "要发送所选政策补证，请单独允许本次使用档案。",
            )
        self.binding = [PROTOCOL, self.mode, self.target, self.limit, SELECT, JUDGE]

    def configure(self, plan):
        if self.target:
            parts = {}
            for e in self.target["ends"]:
                sid = plan.snap["units"][e["id"]]["source"]
                check(
                    plan.policy or plan.snap["sources"][sid]["group"],
                    "主引含政策原件，请明确勾选本轮档案授权。",
                )
                parts[f"{e['id']}@{e['start']}"] = dict(id=e["id"], text=e["exact"], offset=e["start"])
            plan.parts = parts
            plan.menu = {tuple(parts)}
            return
        # The context pool excludes material outside this mode, unrelated policies
        # and long split turns (a hidden exception may follow the split).
        self.pool = set(plan.parts) if plan.mode != "local" else set(itertools.chain.from_iterable(plan.menu))

    @staticmethod
    def _partial_policy(plan, e):
        u = plan.snap["units"][e["id"]]
        return not plan.snap["sources"][u["source"]]["group"] and len(u["text"]) > support.LIMIT

    def options(self, plan, edge):
        if self.mode == "none":
            return [], any(
                not plan.snap["sources"][u["source"]]["group"] and len(u["text"]) > support.LIMIT
                for k in edge
                for u in [plan.snap["units"][plan.parts[k]["id"]]]
            )
        if self.target:
            clipped = any(self._partial_policy(plan, e) for e in self.target["ends"])
            return list(self.target["refs"]), clipped
        choices = []
        blocked = False
        for i, k in enumerate(edge):
            part = plan.parts[k]
            uid = part["id"]
            unit = plan.snap["units"][uid]
            doc = plan.snap["sources"][unit["source"]]
            if not doc["group"] and len(unit["text"]) > support.LIMIT:
                blocked = True
            for dist in (-1, 1, -2, 2):
                other = f"{unit['source']}.{unit['unit'] + dist}"
                if other + "@0" not in self.pool:
                    continue
                val = plan.snap["units"][other]
                text = val["text"]
                purpose = support.classify(text, not doc["group"])
                if doc["group"] and purpose == "event" and abs(dist) > 1:
                    continue
                required = purpose in (
                    "identity",
                    "question",
                    "scope",
                    "exception",
                    "date",
                    "stage",
                    "measure",
                )
                if len(text) > support.LIMIT:
                    blocked |= required
                    continue
                priority = (not required, abs(dist), i, dist > 0)
                choices.append(
                    (
                        priority,
                        dict(
                            target=uid,
                            purpose=purpose,
                            anchor=scope.end(plan.snap, other, text, 0),
                            required=required,
                        ),
                    )
                )
        options = [x for _, x in sorted(choices, key=lambda t: t[0])]
        if self.mode == "bounded":
            blocked |= any(r["required"] for r in options[2:])
            options = options[:2]
        return options, blocked

    def restore(self, event):
        for request in event.get("picks", []):
            self.selected[tuple(request["edge"])] = request["indices"]

    def packets(self, plan, edges):
        select = [
            e
            for e in edges
            if self.mode == "directory" and e not in self.selected and self.options(plan, e)[0]
        ]
        stage = "select" if select else "judge"
        return [
            CitedPacket(plan, stage, agent.token(plan.signature, [stage, items]), items)
            for items in agent.batches(select or edges, agent.BATCH)
        ]

    def preview(self, plan, summary):
        stage = plan.available[0].stage
        pending = sorted(plan.decisions() - plan.judged)
        future = stage == "find"
        projected = sum(len(t.entries) for t in plan.available) if future else 0
        pairs = projected + len(pending)
        unknown = math.ceil(pairs / agent.BATCH) if future else 0
        picking = self.mode == "directory"
        if stage == "select":
            summary["requests"] += math.ceil(len(pending) / agent.BATCH)
            unknown = math.ceil(len(pending) / agent.BATCH)
        elif picking and future:
            summary["requests"] += unknown
        if self.limit is not None:
            check(summary["requests"] <= self.limit, "请求次数可能超过预算，请缩小选段或调整上限后再预览。")
        allowed = set(summary["fragments"])
        initial_scope = summary["chars"]
        if future and self.mode != "none":
            # Bridge windows and resumed batches may need a neighbour outside the
            # remaining discovery window. List the full eligible pool before consent.
            allowed.update(
                k for k in self.pool if len(plan.snap["units"][plan.parts[k]["id"]]["text"]) <= support.LIMIT
            )
        supplements = {}
        for edge in pending:
            choices, _ = self.options(plan, edge)
            for j in self.selected.get(edge, range(len(choices))):
                r = choices[j]
                supplements[fingerprint(r)] = dict(
                    anchor=r["anchor"], target=r["target"], purpose=r["purpose"]
                )
        if stage == "select":
            allowed.update(itertools.chain.from_iterable(pending))
        primary = {k: len(plan.parts[k]["text"]) for k in sorted(allowed)}
        if future:
            maximum = summary["chars_max"] + (2 * pairs * support.LIMIT if self.mode != "none" else 0)
            if picking:
                maximum += 2 * pairs * support.LIMIT
        else:

            def size(edge):
                return sum(len(plan.parts[k]["text"]) for k in edge)

            maximum = sum(map(size, pending))
            for e in pending:
                opts, _ = self.options(plan, e)
                if e in self.selected:
                    opts = [opts[i] for i in self.selected[e]]
                maximum += sum(sorted((len(r["anchor"]["exact"]) for r in opts), reverse=True)[:2])
            if stage == "select":
                maximum += sum(size(e) for p in plan.available for e in p.entries)
        seen = defaultdict(list)
        for k in primary:
            t = plan.parts[k]
            seen[t["id"]].append((t["offset"], t["offset"] + len(t["text"])))
        for r in supplements.values():
            e = r["anchor"]
            seen[e["id"]].append((e["start"], e["stop"]))
        units = set(seen)
        chars = 0
        for ranges in seen.values():
            last = 0
            for x, y in sorted(ranges):
                chars += max(0, y - max(x, last))
                last = max(last, y)
        docs = defaultdict(int)
        for k in units:
            docs[plan.snap["units"][k]["source"]] += 1
        summary.update(
            protocol=PROTOCOL,
            supplement=self.mode,
            targeted=bool(self.target),
            units=len(units),
            chars=chars,
            chars_max=maximum,
            repeated_max=max(
                0,
                maximum
                - (initial_scope if future else sum(primary.values()) if stage == "select" else chars),
            ),
            fragments=primary,
            links=list(supplements.values()),
            directory=picking,
            sources=[dict(id=k, count=v) for k, v in sorted(docs.items())],
        )
        if plan.client.price and unknown:
            price = plan.client.price
            # Allow for the additional directory stage and all possible supplement slots.
            extra = unknown * (len(JUDGE.encode()) + agent.BATCH * (2 * support.LIMIT * 4 + 1600))
            if picking and future:
                extra += unknown * (len(SELECT.encode()) + agent.BATCH * (2 * support.LIMIT * 4 + 1600))
            summary["estimate"] = round(
                summary["estimate"]
                + (
                    extra * float(price["input"])
                    + (unknown * 5120 * float(price["output"]) if stage == "select" or picking else 0)
                )
                / 1e6,
                4,
            )
        return summary


class CitedPacket(agent.Packet):
    def __post_init__(self):
        super().__post_init__()
        self.options = {}
        self.required = {}
        self.blocked = set()
        for n, edge in enumerate(self.entries, 1):
            key = f"x{n}"
            options, blocked = self.plan.reader.options(self.plan, edge)
            if blocked:
                self.blocked.add(key)
            catalog = {slot(edge, n, i, self.plan.signature): (i, r) for i, r in enumerate(options)}
            self.required[key] = {k for k, (_, r) in catalog.items() if r["required"]}
            if self.stage == "judge" and self.plan.reader.mode == "directory" and options:
                picks = self.plan.reader.selected[tuple(edge)]
                catalog = {k: v for k, v in catalog.items() if v[0] in picks}
            self.options[key] = catalog

    def messages(self):
        base = super().messages()
        data = json.loads(base[1]["content"])
        directory = self.stage == "select"
        entries = {}
        for index, (x, opts) in enumerate(self.options.items()):
            slots = []
            for code, (_, ref) in opts.items():
                k = next(k for k in self.entries[index] if self.plan.parts[k]["id"] == ref["target"])
                item = [code, self.names[k], support.PURPOSES[ref["purpose"]]]
                if not directory:
                    item.append(ref["anchor"]["exact"])
                slots.append(item)
            entries[x] = slots
        data["directory" if directory else "context"] = entries
        return [
            dict(role="system", content=SELECT if directory else JUDGE),
            dict(role="user", content=encode(data)),
        ]

    def read_chars(self):
        main = sum(len(self.plan.parts[k]["text"]) for edge in self.entries for k in edge)
        if self.stage == "select":
            return main
        return main + sum(
            len(r["anchor"]["exact"]) for options in self.options.values() for _, r in options.values()
        )

    def validate_ids(self, x, ids):
        check(
            isinstance(ids, list)
            and len(ids) <= 2
            and all(isinstance(k, str) and k in self.options[x] for k in ids)
            and len(set(ids)) == len(ids),
            agent.BROKEN,
        )

    def parse(self, raw):
        check(isinstance(raw, str) and len(raw) < 500000, agent.BROKEN)
        try:
            decoded = json.loads(
                re.sub(r"^" + chr(96) * 3 + r"(?:json)?\s*|\s*" + chr(96) * 3 + r"$", "", raw.strip()),
                object_pairs_hook=agent.unique,
            )
        except (ValueError, RecursionError) as exc:
            raise InputProblem(agent.BROKEN) from exc
        check(isinstance(decoded, dict) and set(decoded) == set(self.options), agent.BROKEN)
        picks = []
        hits = []
        judgments = []
        invalid = []
        seen = set(self.refs.values())
        for n, edge in enumerate(self.entries, 1):
            x = f"x{n}"
            val = decoded[x]
            if self.stage == "select":
                self.validate_ids(x, val)
                picks.append(dict(edge=edge, indices=[self.options[x][k][0] for k in val]))
                continue
            check(isinstance(val, list) and val, agent.BROKEN)
            items = val if isinstance(val[0], list) else [val]
            check(len(items) <= 10, agent.BROKEN)
            for record in items:
                check(
                    isinstance(record, list)
                    and len(record) in (5, 7)
                    and all(isinstance(v, str) and v.strip() for v in record[:4]),
                    agent.BROKEN,
                )
                label, a, b, why, ids = record[:5]
                check(label in (*scope.LABELS_PAIR, "N") and len(why) <= 500, agent.BROKEN)
                self.validate_ids(x, ids)
                try:
                    ends = [
                        self.anchor(k, q, i)
                        for k, q, i in zip(edge, (a, b), record[5:] or [None, None], strict=True)
                    ]
                except InputProblem:
                    invalid.append(edge)
                    continue
                check(
                    label != "R"
                    or any(
                        not self.plan.snap["sources"][self.plan.snap["units"][e["id"]]["source"]]["group"]
                        for e in ends
                    ),
                    agent.BROKEN,
                )
                refs = [self.options[x][k][1] for k in ids]
                target = self.plan.reader.target
                missing = bool(self.required[x] - set(ids) or x in self.blocked)
                if target:
                    missing |= bool(set(target["needed"]) - {r["id"] for r in refs})
                if any(
                    not self.plan.snap["sources"][self.plan.snap["units"][e["id"]]["source"]]["group"]
                    for e in ends
                ):
                    missing |= label not in ("R", "U", "N")
                custody = (
                    gaps.custody_gap(target["ends"] if target else ends, refs)
                    if label == "C" and not missing
                    else None
                )
                missing |= bool(custody)
                kind = "U" if missing else label
                note = "必要补证尚未完整引用，请核对缺少的依据。" if missing else why
                if custody:
                    note = "请补查原件或副本、持有时段与实际控制人。"
                hits.append(
                    dict(
                        ends=target["ends"] if target else ends,
                        kind=kind,
                        actor=self.plan.actor,
                        reason=note,
                        witness=ends,
                        citations=refs,
                        incomplete=missing,
                        reported_kind=label,
                        reported_reason=why,
                        read_support=bool(self.options[x]),
                    )
                )
                judgments.append(dict(edge=edge, ids=[e["id"] for e in ends], kind=kind, anchored=True))
        if self.stage == "select":
            return dict(picks=picks, seen=sorted(seen)), []
        for options in self.options.values():
            for _, r in options.values():
                e = r["anchor"]
                seen.add(f"{e['id']}@{e['start']}")
        broken = set(map(tuple, invalid))
        return dict(
            judgments=[j for j in judgments if tuple(j["edge"]) not in broken],
            invalid=invalid,
            seen=sorted(seen),
        ), hits
