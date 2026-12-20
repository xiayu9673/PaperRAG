"""Build matrix counts, per-cell evidence and summary provenance from the same rows."""

from __future__ import annotations

import json
from collections import defaultdict

from paper_rag.evidence_resolver import Resolver
from paper_rag.evidence_store import NATURES, ROLES, check, encode, fingerprint, string
from paper_rag.indexer import source_stamp
from paper_rag.platform_utils import check_unlinked
from paper_rag.qualitative.codes import OPEN, Book, key, proof_key
from paper_rag.qualitative.research import RELATIONS, Research, ids

STALE_MATRIX = "矩阵依据已变化。请刷新矩阵，核对明细后再保存概括。"


RANGES = {
    "item": "同一摘录",
    "overlap": "选区重叠",
    "segment": "同一发言段或正文块",
    "source": "同一文档",
    "case": "同一案例",
}


def required(f):
    return ([f["intersect"]] if f["intersect"] else []) + f.get("also", [])


def conditions(data):
    check(isinstance(data, dict))
    out = {}
    for k, values, default in (
        ("edition", ("prefer", "original", "confirmed"), "prefer"),
        ("relation", ("", *RELATIONS), ""),
        ("role", ("", *ROLES), ""),
    ):
        out[k] = data.get(k, default)
        check(out[k] in values)
    for k in ("direct", "formal"):
        out[k] = data.get(k, False)
        check(type(out[k]) is bool)
    for k in ("kind", "period", "topic", "intersect"):
        out[k] = string(data.get(k, ""), 100)
    more = sorted(ids(data.get("also", [])))
    span = data.get("range", "item")
    check(
        isinstance(span, str) and span in RANGES and out["intersect"] not in more,
        "请检查交集范围和重复的编码。",
    )
    if more or (span != "item" and out["intersect"]):
        check(out["intersect"], "请先选择交集编码。")
        out.update(range=span, also=more)
    extra = data.get("search")
    if extra:
        check(
            isinstance(extra, dict)
            and set(extra)
            <= {
                "without",
                "absence",
                "interview",
                "nature",
                "phrase",
                "complete",
                "denial",
            },
            "请重新选择查询条件。",
        )
        without = ids(extra.get("without", []))
        negative = extra.get("absence", "")
        check(
            not without
            and not negative
            or without
            and negative in ("item", "segment", "source", "case"),
            "请明确排除的范围。缺少编码不能解释为明确否认。",
        )
        nature = extra.get("nature", "")
        check(not nature or nature in NATURES)
        for flag in ("interview", "complete", "denial"):
            check(type(extra.get(flag, False)) is bool)
        check(not extra.get("denial") or not without, "明确否认须直接选取否认编码。")
        out["search"] = {
            "without": without,
            "absence": negative,
            "interview": extra.get("interview", False),
            "complete": bool(extra.get("complete") or negative == "source"),
            "nature": nature,
            "phrase": string(extra.get("phrase", ""), 160),
            "denial": extra.get("denial", False),
        }
    attrs = data.get("attributes", [])
    check(isinstance(attrs, list))
    out["attributes"] = []
    for a in attrs:
        check(isinstance(a, dict))
        out["attributes"].append(
            {
                "name": key(string(a.get("name"), 80, required=True)),
                "value": string(a.get("value", ""), 500),
                "period": string(a.get("period", ""), 100),
            }
        )
    out["attributes"].sort(key=encode)
    return out


def matches(case, f):
    if any(f[k] and case[k] != f[k] for k in ("kind", "period")):
        return False
    for attr in f["attributes"]:
        rows = [
            x
            for x in case["attributes"]
            if key(x["name"]) == attr["name"]
            and (not attr["period"] or attr["period"] == x["period"])
        ]
        if attr["value"] not in ([x["value"] for x in rows] or [""]):
            return False
    return True


def cell_key(case_id, code_id, filters):
    return fingerprint([case_id, code_id, filters])


class Counts:
    """One item can appear in multiple cases, columns or argument roles."""

    def __init__(self):
        self.items = set()
        self.sources = set()
        self.marks = set()

    def add(self, x, codes):
        self.items.add(x["id"])
        self.sources.add(x["source_id"])
        self.marks.update((x["id"], cid) for cid in codes)

    def numbers(self):
        return {
            "items": len(self.items),
            "sources": len(self.sources),
            "marks": len(self.marks),
        }


class Matrix:
    def __init__(self, rec, data, progress=None):
        self.progress = progress
        self.serial = rec.serial
        f = self.filters = conditions(data.get("filters", {}))
        self.search = f.get("search", {})
        self.readings = (
            {
                (r["source_id"], r["edition"], r["source_rev"]): r["stamp"]
                for r in rec.rows("SELECT * FROM qa_readings WHERE space_id=?")
            }
            if self.search
            else {}
        )
        self.codes = {c["id"]: c for c, _ in Book(rec).ordered() if c["state"] in OPEN}
        columns = ids(data.get("columns", []))
        self.columns = columns or [
            cid for cid, c in self.codes.items() if not c["parent_id"]
        ]
        check(
            set(self.columns) <= self.codes.keys()
            and set(required(f) + self.search.get("without", [])) <= self.codes.keys(),
            STALE_MATRIX,
        )
        cases = Research(rec).case_headers()
        selected = set(ids(data.get("cases", [])))
        check(selected <= {c["id"] for c in cases}, STALE_MATRIX)
        self.cases = sorted(
            [
                c
                for c in cases
                if (not selected or c["id"] in selected) and matches(c, f)
            ],
            key=lambda c: key(c["name"]),
        )
        self.groups = {cid: set() for cid in self.columns}
        for other in required(f) + self.search.get("without", []):
            self.groups.setdefault(other, set())
        for cid in self.codes:
            k = cid
            while k:
                if k in self.groups:
                    self.groups[k].add(cid)
                k = None if f["direct"] else self.codes[k]["parent_id"]

        self.topics = {t["id"]: t for t in rec.topics()}
        check(not f["topic"] or f["topic"] in self.topics, STALE_MATRIX)
        # Do not decode every case's archived snapshot or materialize links
        # outside the scope. Preserve the original per-case item ordering.
        links = {c["id"]: [] for c in self.cases}
        for c in self.cases:
            c["items"] = links[c["id"]]
        linked = set()
        for n, (case_id, item_id, relation) in enumerate(
            rec.db.execute(
                """SELECT case_id,item_id,relation FROM qa_case_links
                WHERE space_id=? AND case_id IN (SELECT value FROM json_each(?))
                ORDER BY case_id,item_id""",
                (rec.sid, encode(list(links))),
            )
        ):
            if progress and n % 512 == 0:
                progress("核对案例归属", n, 0)
            links[case_id].append({"id": item_id, "relation": relation})
            linked.add(item_id)
        # Project denominator deliberately ignores the current case filter.
        # A correlated anti-join selected a project-wide scan for every excerpt.
        self.unassigned = rec.one("""SELECT
            (SELECT count(*) FROM evidence_items WHERE space_id=?1) -
            (SELECT count(DISTINCT l.item_id) FROM qa_case_links l JOIN qa_cases c
              ON c.space_id=l.space_id AND c.id=l.case_id
              WHERE l.space_id=?1 AND c.archived=0) AS n""")["n"]
        self.linked = linked
        if self.search.get("absence") in ("source", "segment"):
            # A document exclusion must see the other excerpts of the same
            # edition, even those not linked to the current case.
            linked = {
                x["id"]
                for x in rec.rows(
                    """SELECT id FROM evidence_items WHERE space_id=?
                AND source_id IN (SELECT source_id FROM evidence_items WHERE space_id=? AND id IN
                    (SELECT value FROM json_each(?)))""",
                    rec.sid,
                    encode(sorted(linked)),
                )
            }
        as_json = encode(sorted(linked))
        self.items = {}
        self.proofs = {}
        for i, row in enumerate(
            rec.db.execute(
                """SELECT i.id,i.source_id,i.edition,i.source_rev,i.anchor_key,i.selector_json,i.exact,i.rev,
                i.nature,i.title_snapshot,s.kb,s.relative_path FROM evidence_items i
              JOIN evidence_sources s ON (s.space_id,s.id)=(i.space_id,i.source_id)
              WHERE i.space_id=? AND i.id IN (SELECT value FROM json_each(?))""",
                (rec.sid, as_json),
            )
        ):
            if progress and i % 512 == 0:
                progress("读取摘录", i, len(linked))
            x = dict(row)
            x["selector"] = json.loads(x.pop("selector_json"))
            self.items[x["id"]] = x
            self.proofs[x["id"]] = proof_key(x)

        self.marks = defaultdict(dict)
        self.pending = defaultdict(set)
        for i, m in enumerate(
            rec.db.execute(
                """SELECT item_id,code_id,checked_rule,proof_key,rev FROM qa_marks WHERE space_id=? AND active=1
              AND item_id IN (SELECT value FROM json_each(?))""",
                (rec.sid, as_json),
            )
        ):
            if progress and i % 1024 == 0:
                progress("读取赋码", i, 0)
            k, cid = m["item_id"], m["code_id"]
            code = self.codes.get(cid)
            if not code or (f["formal"] and code["state"] != "active"):
                continue
            if (
                m["checked_rule"] != code["rule_rev"]
                or m["proof_key"] != self.proofs[k]
            ):
                self.pending[k].add(cid)
            else:
                self.marks[k][cid] = m["rev"]
        self.roles = defaultdict(list)
        self.pending_roles = set()
        for u in rec.rows(
            """SELECT item_id,topic_id,role,rev,checked_statement_rev FROM evidence_uses
             WHERE space_id=? AND item_id IN (SELECT value FROM json_each(?)) ORDER BY topic_id""",
            as_json,
        ):
            topic = self.topics[u["topic_id"]]
            if f["topic"] and f["topic"] not in (topic["id"], topic["parent_id"]):
                continue
            if f["role"] and f["role"] != u["role"]:
                continue
            if u["checked_statement_rev"] != topic["statement_rev"]:
                self.pending_roles.add(u["item_id"])
            else:
                self.roles[u["item_id"]].append(u)
        self.summaries = {
            n["cell_key"]: n
            for n in rec.rows(
                "SELECT id,cell,cell_key FROM qa_notes WHERE space_id=? AND cell_key IS NOT NULL AND archived=0"
            )
        }

    def verify(self, api, project):
        # Resolve each document version once per run. Do not keep a whole corpus
        # of transcripts or rendered pages alive at the same time.
        sources = defaultdict(list)
        for item in self.items.values():
            sources[item["source_id"]].append(item)
        self.excluded = {}
        self.locations = {}
        self.files = {}
        self.checked_files = {}
        self.reusable = True
        verified = 0
        for batch in sources.values():
            resolver = Resolver(api.engine, api.review, project)
            confirmed = False
            originals = False
            for x in batch:
                if self.progress and verified % 256 == 0:
                    self.progress("核对原句", verified, len(self.items))
                verified += 1
                proof = resolver.resolve(x, batch=True)
                self.locations[x["id"]] = {
                    k: proof.get(k) for k in ("valid", "reason", "label", "location")
                }
                if not proof["valid"]:
                    self.reusable = False
                    self.excluded[x["id"]] = proof["reason"]
                else:
                    if x["id"] in self.linked:
                        confirmed |= x["edition"] == "confirmed"
                        originals |= x["edition"] == "original"
            # Every quote, selector, edition and proof is checked above. Check
            # paths at the document boundary and again before returning the matrix.
            resolver.verify()
            for source in resolver.sources.values():
                if source.edition in ("scan", "snapshot", "confirmed"):
                    self.reusable = False
                else:
                    self.checked_files[(source.root, source.path)] = source.digest
                for path, stamp in source.files.items():
                    previous = self.files.setdefault((source.root, path), stamp)
                    check(previous == stamp, STALE_MATRIX)
            mode = self.filters["edition"]
            prefer = (
                "confirmed"
                if (mode == "confirmed" or mode == "prefer" and confirmed)
                else "original"
            )
            for x in batch:
                if x["edition"] in ("confirmed", "original") and x["edition"] != prefer:
                    self.excluded.setdefault(x["id"], "本次选择了另一转录版本")
                elif x["edition"] == "text" and (confirmed or originals):
                    self.excluded.setdefault(x["id"], "同一资料已有转录版本")

    def apply_exclusions(self):
        s = self.search
        self.read_pending = {}
        self.exclusion_blocks = set()
        self.unsettled = set()
        if not s:
            return
        negative = set().union(*(self.groups[k] for k in s["without"]))
        self.negative = negative
        for k, x in self.items.items():
            if k in self.excluded:
                continue
            identity = (x["source_id"], x["edition"], x["source_rev"])
            if s["interview"] and x["edition"] not in ("original", "confirmed"):
                if k in self.linked:
                    self.excluded[k] = "不属于访谈转录"
                continue
            if negative and s["absence"] != "case":
                scope = self.exclusion_key(k)
                if negative.intersection(self.marks[k]):
                    self.exclusion_blocks.add(scope)
                if negative.intersection(self.pending[k]):
                    self.unsettled.add(scope)
            if k not in self.linked:
                continue
            if s["complete"] and identity not in self.readings:
                self.read_pending.setdefault(identity, k)
                self.excluded[k] = "该版尚无人工通读记录"
            elif s["nature"] and x["nature"] != s["nature"]:
                self.excluded[k] = "材料性质不符"

    def exclusion_key(self, k):
        x = self.items[k]
        scope = self.search["absence"]
        if scope == "item":
            return k
        if scope == "case":
            return None
        return (
            x["source_id"],
            x["edition"],
            x["source_rev"],
            x["selector"]["unit"] if scope == "segment" else None,
        )

    def skip_reason(self, k, relation):
        f = self.filters
        if k in self.excluded:
            return self.excluded[k]
        if self.search.get("without"):
            scope = self.exclusion_key(k)
            if scope in self.unsettled:
                return "排除条件的赋码待复核"
            if scope in self.exclusion_blocks:
                return "所选范围含排除编码"
        if f["relation"] and relation != f["relation"]:
            return "与所选案例关系不符"
        if (f["topic"] or f["role"]) and not self.roles[k]:
            return (
                "论点用途待复核" if k in self.pending_roles else "不符合论点或用途条件"
            )
        if (
            "range" not in f
            and f["intersect"]
            and not self.groups[f["intersect"]].intersection(self.marks[k])
        ):
            return "同一摘录未命中交集条件"
        return ""

    def crossings(self, entries):
        # Work inside one case. A broad match never authorizes counting a
        # witness as another primary observation. Keep the other side visible.
        f = self.filters
        if "range" not in f:
            return {}
        span = f["range"]
        buckets = defaultdict(list)
        required_ids = required(f)
        for k, _, reason in entries:
            if reason:
                continue
            item = self.items[k]
            source = (item["source_id"], item["edition"], item["source_rev"])
            group = {
                "item": k,
                "case": None,
                "source": source,
                "segment": (*source, item["selector"]["unit"]),
                "overlap": (*source, item["selector"]["unit"]),
            }[span]
            buckets[group].append(k)
        matched = {}
        for group in buckets.values():
            hits = {
                k: {
                    cid: self.groups[cid].intersection(self.marks[k])
                    for cid in required_ids
                }
                for k in group
            }
            if span != "overlap":
                codes = {
                    cid for row in hits.values() for cid, marks in row.items() if marks
                }
                if len(codes) != len(required_ids):
                    continue
                witnesses = {
                    k: sorted(set.union(*row.values()))
                    for k, row in hits.items()
                    if any(row.values())
                }
                for k in group:
                    matched[k] = witnesses
                continue
            # Half-open intervals. All labels must share a common non-empty
            # interval, not just overlap a long primary passage independently.
            edges = defaultdict(lambda: [[], []])
            for k in group:
                sel = self.items[k]["selector"]
                edges[sel["start"]][1].append(k)
                edges[sel["stop"]][0].append(k)
            active = set()
            seen = defaultdict(set)
            for at in sorted(edges):
                ended, opened = edges[at]
                active.difference_update(ended)
                active.update(opened)
                if not opened:
                    continue
                codes = {cid for k in active for cid, marks in hits[k].items() if marks}
                if len(codes) == len(required_ids):
                    partners = {k for k in active if any(hits[k].values())}
                    for k in active:
                        seen[k].update(partners)
            for k, others in seen.items():
                matched[k] = {
                    j: sorted(set.union(*hits[j].values())) for j in sorted(others)
                }
        return matched

    def build(self, *, compact=False, targets=None):
        whole = Counts()
        totals = {c: Counts() for c in self.columns}
        rows = []
        matched = 0
        for case_i, case in enumerate(self.cases):
            if self.progress:
                self.progress("统计案例", case_i, len(self.cases))
            if targets and not any(c == case["id"] for c, _ in targets):
                continue
            line = Counts()
            cells = []
            entries = []
            if self.search.get("absence") == "case":
                self.exclusion_blocks.clear()
                self.unsettled.clear()
                for link in case["items"]:
                    i = link["id"]
                    if i in self.excluded:
                        if self.excluded[i] not in (
                            "本次选择了另一转录版本",
                            "同一资料已有转录版本",
                        ):
                            self.unsettled.add(None)
                    elif self.negative.intersection(self.pending[i]):
                        self.unsettled.add(None)
                    elif self.negative.intersection(self.marks[i]):
                        self.exclusion_blocks.add(None)
            for link in case["items"]:
                k = link["id"]
                entries.append(
                    (k, link["relation"], self.skip_reason(k, link["relation"]))
                )
            crossings = self.crossings(entries)
            if "range" in self.filters:
                entries = [
                    (
                        k,
                        rel,
                        reason
                        or (
                            ""
                            if k in crossings
                            else RANGES[self.filters["range"]] + "未命中交集条件"
                        ),
                    )
                    for k, rel, reason in entries
                ]
            for col in self.columns:
                if self.progress and len(entries) > 2048:
                    self.progress("统计案例", case_i, len(self.cases))
                if targets and (case["id"], col) not in targets:
                    continue
                ck = cell_key(case["id"], col, self.filters)
                summary = self.summaries.get(ck)
                need = not compact or summary is not None
                count = Counts()
                witnesses = {}
                added = set()
                evidence = []
                blocked = []
                signature = []
                blocked_count = 0
                blocked_reasons = set()
                for k, relation, reason in entries:
                    item = self.items[k]
                    if (
                        not reason
                        and self.search.get("phrase")
                        and key(self.search["phrase"]) not in key(item["exact"])
                    ):
                        reason = "主列原句未包含指定文字"
                    group = self.groups[col]
                    if (
                        not reason
                        and group.isdisjoint(self.marks[k])
                        and group.isdisjoint(self.pending.get(k, ()))
                    ):
                        continue
                    codes = sorted(group.intersection(self.marks[k]))
                    pending = sorted(group.intersection(self.pending.get(k, ())))
                    if reason or not codes:
                        if reason or pending:
                            blocked_count += 1
                            blocked_reasons.add(reason or "赋码待复核")
                            if need:
                                blocked.append(
                                    {"id": k, "reason": reason or "赋码待复核"}
                                )
                        continue
                    if need and k in crossings and id(crossings[k]) not in added:
                        witnesses.update(crossings[k])
                        added.add(id(crossings[k]))
                    for counter in (count, line, totals[col], whole):
                        counter.add(item, codes)
                    if not need:
                        continue
                    evidence.append(
                        {
                            "id": k,
                            "codes": codes,
                            "relation": relation,
                            "roles": self.roles[k],
                            "pending": pending,
                        }
                    )
                    signature.append(
                        [
                            k,
                            relation,
                            item["rev"],
                            self.proofs[k],
                            [
                                [cid, self.marks[k][cid], self.codes[cid]["rev"]]
                                for cid in codes
                            ],
                            self.roles[k],
                        ]
                    )
                if witnesses:
                    signature.append(
                        [
                            [
                                wid,
                                self.proofs[wid],
                                self.items[wid]["rev"],
                                self.roles[wid],
                                [
                                    [cid, self.codes[cid]["rev"], self.marks[wid][cid]]
                                    for cid in witnesses[wid]
                                ],
                            ]
                            for wid in sorted(witnesses)
                        ]
                    )
                basis = (
                    fingerprint(
                        [ck, case["rev"], self.codes[col]["rev"], signature, blocked]
                    )
                    if need
                    else ""
                )
                reason = ""
                if not count.items:
                    if not entries:
                        reason = "尚未关联摘录"
                    elif blocked_count == len(entries):
                        reason = (
                            next(iter(blocked_reasons))
                            if len(blocked_reasons) == 1
                            else "本格摘录均未计入"
                        )
                    elif not any(
                        self.marks[k] or self.pending.get(k) for k, _, _ in entries
                    ):
                        reason = "没有符合条件的赋码"
                    else:
                        reason = "未见该编码"
                cells.append(
                    {
                        "code_id": col,
                        "key": ck,
                        "basis": basis,
                        "counts": count.numbers(),
                        **(
                            {}
                            if compact
                            else {
                                "evidence": evidence,
                                "witnesses": [
                                    {"id": i, "codes": witnesses[i]}
                                    for i in sorted(witnesses)
                                ],
                                "blocked": blocked,
                            }
                        ),
                        "empty": reason,
                        "summary": summary["id"] if summary else None,
                        "outdated": bool(
                            summary and json.loads(summary["cell"])["basis"] != basis
                        ),
                    }
                )
            matched += bool(line.items)
            rows.append(
                {"case_id": case["id"], "counts": line.numbers(), "cells": cells}
            )
        return {
            "serial": self.serial,
            "filters": self.filters,
            "rows": rows,
            "columns": self.columns,
            "totals": {cid: c.numbers() for cid, c in totals.items()},
            "counts": whole.numbers(),
            "matched": matched,
            "unassigned": self.unassigned,
            "examined": len(self.linked),
            "excluded": len(self.linked & self.excluded.keys()),
            "read_pending": list(self.read_pending.values()),
        }

    def run(self, api, project, *, compact=False, targets=None):
        self.verify(api, project)
        self.apply_exclusions()
        result = self.build(compact=compact, targets=targets)
        try:
            for (root, path), stamp in self.files.items():
                check(
                    source_stamp(check_unlinked(path, root).stat()) == stamp,
                    STALE_MATRIX,
                )
        except OSError:
            check(False, STALE_MATRIX)
        return result


def summary_basis(result, body):
    for row in result["rows"]:
        if row["case_id"] == body.get("case_id"):
            for cell in row["cells"]:
                if cell["code_id"] == body.get("code_id"):
                    check(
                        cell["basis"] == body.get("basis") and cell["evidence"],
                        STALE_MATRIX,
                    )
                    return {
                        "key": cell["key"],
                        "basis": cell["basis"],
                        "filters": result["filters"],
                        "case_id": row["case_id"],
                        "code_id": cell["code_id"],
                        "ids": sorted(
                            {x["id"] for x in cell["evidence"] + cell["witnesses"]}
                        ),
                    }
    check(False, STALE_MATRIX)
