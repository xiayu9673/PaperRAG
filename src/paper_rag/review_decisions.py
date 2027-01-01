"""Derive review lanes and conflict edges from original spans, never from a model's risk label."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict

from .feedback import InputProblem
from .review_rules import (
    effective_terms,
    local_proposals,
    needs_individual,
    sensitive_context,
    simple_format,
)

STALE_VIEW = "稿件、词表或审核记录已变化。本次未应用，请重新打开文稿核对。"
ANNOTATIONS = {"fact", "listen"}
TEXT = {"format", "entity", "text", "number"}


def overlap(a, b):
    if a["segment_id"] != b["segment_id"] or a["id"] == b["id"]:
        return False
    if a["type"] in ANNOTATIONS or b["type"] in ANNOTATIONS:
        return False
    if "speaker" in (a["type"], b["type"]):
        return a["type"] == b["type"]
    if "fold" in (a["type"], b["type"]):
        return a["type"] == b["type"]
    return a["start"] < b["end"] and b["start"] < a["end"]


def changed_span(p):
    """Smallest contiguous raw edit. No searching for similar text or guessing an offset."""
    old, new = p["original"], p["suggestion"]
    a = 0
    while a < min(len(old), len(new)) and old[a] == new[a]:
        a += 1
    b, c = len(old), len(new)
    while b > a and c > a and old[b - 1] == new[c - 1]:
        b -= 1
        c -= 1
    return p["start"] + a, p["start"] + b, new[a:c]


def _separate(a, b):
    x, y, _ = a
    i, j, _ = b
    # Inserting at the same edge as another change can be ambiguous.
    if x == y or i == j:
        return y < i or j < x
    return y <= i or j <= x


def spans(items):
    """Map accepted text edits onto the two views in raw coordinates.

    Only a formatting decision may share *context* with accepted wording.
    Keep the full anchors for audit and undo. When context overlaps, render
    just the changed ranges, and never silently overwrite an accepted span.
    """
    rows = sorted((p for p in items if p["type"] in TEXT), key=lambda p: p["start"])
    # Trim anchors only in an actual overlap. A shared sentence at the
    # beginning must not change selection coordinates elsewhere in the turn.
    result = []
    at = 0
    while at < len(rows):
        end = at + 1
        right = rows[at]["end"]
        while end < len(rows) and rows[end]["start"] < right:
            right = max(right, rows[end]["end"])
            end += 1
        if end == at + 1:
            p = rows[at]
            result.append((p, p["start"], p["end"], p["suggestion"]))
        else:
            cluster = sorted(((p, *changed_span(p)) for p in rows[at:end]), key=lambda row: row[1])
            if any(not _separate(a[1:], b[1:]) for a, b in zip(cluster, cluster[1:])):
                raise InputProblem("已有修改覆盖这处文字。请先核对已接受记录，未覆盖原有决定。")
            result.extend(cluster)
        at = end
    return result


def project_text(original, patches, *, faithful=False):
    """Build a view in one pass, always slicing the unchanged source."""
    parts = []
    start = 0
    for p, a, b, replacement in patches:
        if faithful and p["target"] != "corrected":
            continue
        parts.extend((original[start:a], replacement))
        start = b
    parts.append(original[start:])
    return "".join(parts)


def _stamp(row, proposals, terms, epoch):
    state = [
        row["project"],
        row["relative_path"],
        row["version"],
        row["digest"],
        row["published_id"],
        row["segments_json"],
        row["progress_json"],
        proposals,
        terms,
        epoch,
    ]
    return hashlib.sha256(
        json.dumps(state, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def _rules(row, turns, items, terms):
    """Re-derive live exact hits with the same precedence as the local scan.

    A saved rule ID, assistant-provided rationale or equality of strings alone
    is insufficient. Never upgrade an inferred homophone on later rescans.
    """
    wanted = {
        p["segment_id"]
        for p in items
        if p["type"] in ("entity", "text") and p["target"] == "corrected" and p["status"] == "pending"
    }
    if not wanted or not terms:
        return {}
    indexed = {t["id"]: t for t in terms}
    matches = {}
    for match in local_proposals([turns[k] for k in sorted(wanted)], terms, row["relative_path"]):
        if match["type"] == "entity" and match.get("rule_id") in indexed:
            key = (match["segment_id"], match["start"], match["original"], match["suggestion"])
            matches[key] = (match["spelling_match"], indexed[match["rule_id"]])
    return matches


def _source_risk(p, turn, rules, line_checks):
    if p["type"] == "listen":
        return "listen"
    if (
        p["type"] == "format"
        and p["target"] == "readable"
        and simple_format(p["original"], p["suggestion"], turn["original"], line_checks=line_checks)
    ):
        # Also protect wording already corrected or subsequently added by a human.
        if not turn.get("folded") and simple_format(
            p["original"], p["suggestion"], turn["readable"], line_checks=line_checks
        ):
            return "format"
    if p["type"] not in ("text", "entity") or p["target"] != "corrected":
        return "individual"
    key = p["segment_id"], p["start"], p["original"], p["suggestion"]
    match, rule = rules.get(key, (None, None))
    if p.get("spelling_match") == "phonetic" or any(
        cue in p["reason"] for cue in ("读音相近", "同音", "音近", "需回听", "请回听", "口音", "方言")
    ):
        return "listen"
    if match == "phonetic":
        return "listen"
    if p.get("rule_id") and (not rule or p["rule_id"] != rule["id"]):
        p["outdated_rule"] = True
        return "individual"
    if match == "exact" and rule:
        if not rule["confirmed_by_human"]:
            p["unconfirmed_rule"] = True
            return "individual"
        p["rule_id"] = rule["id"]
        if needs_individual(p["original"], p["suggestion"], rule["kind"]) or sensitive_context(
            turn["original"], p["start"], p["end"]
        ):
            p["sensitive_rule"] = True
            return "individual"
        return "exact"
    return "individual"


class Decisions:
    """One snapshot for queue, preview, commit and publication summaries."""

    def __init__(self, core, row, proposals, segments):
        self.items = {p["id"]: dict(p) for p in proposals}
        self.turns = {s["id"]: s for s in segments}
        self.path = row["relative_path"]
        terms = effective_terms(
            core._terms(row["project"], include_global=True, with_confirmation=True), self.path
        )
        self.stamp = _stamp(row, proposals, terms, core.store.project_epoch(row["project"]))
        self.rules = {t["id"]: t for t in terms}
        self.line_checks = {}
        rules = _rules(row, self.turns, proposals, terms)
        self.rivals = defaultdict(set)
        self.blockers = defaultdict(set)
        self.deferred = defaultdict(set)
        self.rebased = set()
        active = defaultdict(list)
        groups = defaultdict(list)
        kept = defaultdict(list)
        for p in self.items.values():
            if p["status"] == "rejected" and not p["history"][-1].get("displaced_by"):
                # Rejecting an alternative as part of choosing a spelling
                # does not protect the entire phrase against punctuation.
                kept[p["segment_id"]].append(p)
        for p in self.items.values():
            if p["status"] == "pending":
                p["lane"] = _source_risk(p, self.turns[p["segment_id"]], rules, self.line_checks)
                if p["lane"] in ("format", "exact") and any(
                    overlap(p, previous) for previous in kept[p["segment_id"]]
                ):
                    p["previously_kept"] = True
                    p["lane"] = "individual"
                p["low_risk"] = p["lane"] == "format"
            else:
                p["lane"] = p["status"]
                if p["status"] == "approved" and p["type"] == "listen":
                    p["lane"] = "retained_listen"
            if p["status"] in ("approved", "pending") and p["type"] not in ANNOTATIONS:
                key = p["segment_id"], ("body" if p["type"] in TEXT else p["type"])
                active[key].append(p)
            if p["history"] and (last := p["history"][-1]).get("decision_group"):
                groups[last["decision_group"]].append(p)
        self.applied = {}
        for (sid, channel), group in active.items():
            if channel != "body":
                continue
            accepted = [item for item in group if item["status"] == "approved"]
            self.applied[sid] = sorted(changed_span(item) for item in accepted)
            for item, left, right, new in spans(accepted):
                if (left, right) != (item["start"], item["end"]):
                    item["applied_span"] = [left, right, new]
        self._edges(active)
        # A deferred mark cannot be a collateral rejection in a separate
        # conflict. Its correct position depends on the wording decision.
        for pid in self.deferred:
            for other in self.rivals.pop(pid, ()):
                self.rivals[other].discard(pid)
                if not self.rivals[other]:
                    del self.rivals[other]
        for p in self.items.values():
            pid = p["id"]
            if p["status"] != "pending":
                continue
            if pid in self.rivals or pid in self.blockers:
                p["lane"] = "conflict"
                p["competing"] = len(self.rivals.get(pid, ()))
                p["protected"] = len(self.blockers.get(pid, ()))
            elif pid in self.deferred:
                p["lane"] = "deferred"
                p["protected"] = sum(self.items[n]["status"] == "approved" for n in self.deferred[pid])
                p["waiting_for"] = min(
                    self.deferred[pid], key=lambda k: (self.items[k]["status"] == "approved", k)
                )
            if pid in self.rebased and p["low_risk"]:
                p["repositioned"] = True
                a, b, after = changed_span(p)
                p["format_change"] = [self.turns[p["segment_id"]]["original"][a:b], after]
        self.groups = {}
        for key, members in groups.items():
            event = members[0]["history"][-1]
            if len(members) == event["count"]:
                self.groups[key] = members
                for p in members:
                    p["undo_group"] = key
        counts = Counter(p["lane"] for p in self.items.values())
        for p in self.items.values():
            if p["lane"] == "exact":
                rule = self.rules[p["rule_id"]]
                p["rule_scope"] = rule["scope"]
        self.counts = {
            k: counts[k]
            for k in (
                "individual",
                "listen",
                "conflict",
                "deferred",
                "format",
                "exact",
                "approved",
                "rejected",
                "unverified",
                "retained_listen",
            )
        }
        self.counts["pending"] = sum(p["status"] == "pending" for p in proposals)
        self.counts["unresolved"] = self.counts["pending"] + counts["unverified"] + counts["retained_listen"]

    def _edges(self, active):
        for (sid, channel), group in active.items():
            live = []
            for p in sorted(group, key=lambda p: p["start"]):
                if channel == "body":
                    live = [op for op in live if op["end"] > p["start"]]
                for other in live:
                    if p["status"] == other["status"] == "approved":
                        continue
                    a, b = (p, other) if p["status"] == "pending" else (other, p)
                    if b["status"] == "approved":
                        if a["lane"] == "format" and not (b["type"] == "format" and b["low_risk"]):
                            if _separate(changed_span(a), changed_span(b)):
                                self.rebased.add(a["id"])
                            else:
                                self.deferred[a["id"]].add(b["id"])
                        else:
                            self.blockers[a["id"]].add(b["id"])
                    elif (a["lane"] == "format") != (b["lane"] == "format"):
                        low, wording = (a, b) if a["lane"] == "format" else (b, a)
                        self.deferred[low["id"]].add(wording["id"])
                    else:
                        self.rivals[a["id"]].add(b["id"])
                        self.rivals[b["id"]].add(a["id"])
                live.append(p)

    def check(self, body):
        if "decision_stamp" in body and body["decision_stamp"] != self.stamp:
            raise InputProblem(STALE_VIEW)

    def require_approval(self, p, *, resolving=False):
        pid = p["id"]
        if pid in self.blockers:
            raise InputProblem("已有确认修改覆盖这处文字。请先核对已接受的决定，或保留原文。")
        if pid in self.deferred:
            raise InputProblem("这处格式与文字修改重叠。请先核对文字，再查看重新定位的格式建议。")
        if pid in self.rivals and not resolving:
            raise InputProblem("同一处有不同的建议。请点「比较并裁决」，选择要采用的写法。")

    def presentation(self):
        return dict(
            decision_stamp=self.stamp, decision_counts=self.counts, proposals=list(self.items.values())
        )
