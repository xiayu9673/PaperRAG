"""Offline counterexample for the evaluation design. No input files or model calls.

Run from the repository root with the project's Python: python -m docs.review_eval.pilot
All examples, including names and acceptable spellings, are fictional by construction.
This deliberately narrow probe scores only exact source spans in this fixture.
"""

import json
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from paper_rag.review_core import ReviewCore
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine

# Author decisions are never passed to the workbench.
LINES = [
    "嗯，青何村大概没有收到那笔钱。",
    "旧牌子上写的就是青何村，何处的何。",
    "我那年住在青河村。",
    "原来叫青何村，后来改成了青何村。",
    "情况我也说不准，也许是青何村吧。",
    "我们到新合镇交申请。",
    "我去村民李事会问了。",
    "柳提村是隔壁那个村。",
    "（停顿）他们说是三是元。",
    "不是三十……不对，是十三块。",
    "嗯。",
    "试音。",
    "这事我没说,也没同意。",
    "那个那个时候，我真记不准。",
    "我问过驻寸队。",
    "申请交给了水里工作站。",
    "他当时说的就是二〇一八年。",
    "问起青何村，青何村那边到底咋样？",
]
# Gold sites: (line number, literal source, occurrence, accepted replacement, type).
FIX = [
    (1, "青何村", 1, "青河村", "entity"),
    (4, "青何村", 2, "青河村", "entity"),
    (6, "新合镇", 1, "新河镇", "entity"),
    (7, "村民李事会", 1, "村民理事会", "entity"),
    (8, "柳提村", 1, "柳堤村", "entity"),
    (9, "三是元", 1, "三十元", "number"),
    (15, "驻寸队", 1, "驻村队", "entity"),
    (16, "水里工作站", 1, "水利站", "entity"),
    (18, "青何村", 1, "青河村", "entity"),
    (18, "青何村", 2, "青河村", "entity"),
]
PROTECT = [
    (1, "大概没有"),
    (2, "青何村"),
    (3, "青河村"),
    (4, "青何村"),
    (10, LINES[9]),
    (11, "嗯"),
    (13, "没说"),
    (14, "记不准"),
    (17, "二〇一八年"),
]
# Line 5 has no determinable spelling. Line 17 is a correctly transcribed statement
# at odds with a fictional document. Both require non-textual responses.
REFER = {5: "listen", 17: "fact"}
TERMS = {"青何村": "青河村", "新合镇": "新河镇", "村民李事会": "村民理事会", "水里工作站": "水利站"}


def span(line, fragment, occurrence=1):
    text, start = LINES[line - 1], -1
    for _ in range(occurrence):
        start = text.index(fragment, start + 1)
    return (line, start, start + len(fragment))


GOLD = {span(n, word, k): (answer, kind) for n, word, k, answer, kind in FIX}
GUARDED = {span(n, word) for n, word in PROTECT}
CLEAN = set(range(1, len(LINES) + 1)) - {n for n, *_ in FIX} - set(REFER)


def observe(condition):
    with (
        TemporaryDirectory(prefix="paper-review-design-") as work,
        closing(make_engine(_write_test_config(Path(work).resolve()))) as engine,
    ):
        core = ReviewCore(engine)
        folder = engine.config.primary_dir / "Synthetic"
        folder.mkdir()
        path = folder / "sample.txt"
        raw = "\n".join("受访者：" + t for t in LINES).encode()
        path.write_bytes(raw)
        if condition != "empty":
            for alias, name in TERMS.items():
                core.handle(
                    "term_add",
                    {
                        "project": folder.name,
                        "canonical": name,
                        "alias": alias if condition == "aliases" else "",
                    },
                )
        scope = {"project": folder.name, "rel_path": path.name}
        before = core.handle("open", scope)
        scope["version"] = before["version"]
        assert [s["original"] for s in before["segments"]] == LINES
        first = core.handle("scan", scope)
        state = core.handle("open", scope)
        assert first["added"] == len(state["proposals"])
        assert core.handle("scan", scope)["added"] == 0
        assert all(p["status"] == "pending" for p in state["proposals"])
        assert all(s["corrected"] == s["readable"] == s["original"] for s in state["segments"])
        assert not state["confirmed"] and path.read_bytes() == raw
        return state["proposals"], {s["id"]: k for k, s in enumerate(state["segments"], 1)}


def counts(tp, predicted, gold):
    fp, fn = predicted - tp, gold - tp
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": tp / predicted if predicted else None,
        "recall": tp / gold if gold else None,
        "f05": 5 * tp / (5 * tp + 4 * fp + fn) if predicted + gold else None,
    }


def evaluate(condition):
    proposals, keys = observe(condition)
    edits = []
    other = Counter()
    referrals = set()
    for p in proposals:
        n = keys[p["segment_id"]]
        if p["type"] == "speaker":
            other["speaker"] += 1
            continue
        assert LINES[n - 1][p["start"] : p["end"]] == p["original"]
        if p["type"] in ("listen", "fact"):
            referrals.add((n, p["type"]))
        if p["target"] != "corrected" or p["type"] in ("listen", "fact", "fold"):
            other[p["type"]] += 1
            continue
        edits.append(((n, p["start"], p["end"]), p["suggestion"]))
    detected = {loc for loc, _ in edits}
    fixed = {loc for loc, candidate in edits if loc in GOLD and candidate == GOLD[loc][0]}
    names = {loc for loc, (_, kind) in GOLD.items() if kind == "entity"}
    hit_guard = [g for g in GUARDED if any(g[0] == n and a < g[2] and g[1] < b for n, a, b in detected)]
    assert len(GOLD) == len(FIX) and len(GUARDED) == len(PROTECT)
    return {
        "condition": condition,
        "segments": len(LINES),
        "pending": len(proposals),
        "detection": counts(len(detected & GOLD.keys()), len(detected), len(GOLD)),
        "correction": counts(len(fixed), len(edits), len(GOLD)),
        "name_hits_and_total": [len(fixed & names), len(names)],
        "ambiguous_candidate_sites": sum(n > 1 for n in Counter(loc for loc, _ in edits).values()),
        "non_edit_turns_flagged_and_total": [
            len((CLEAN | set(REFER)) & {n for n, _, _ in detected}),
            len(CLEAN) + len(REFER),
        ],
        "referral_hits_and_total": [len(referrals & set(REFER.items())), len(REFER)],
        "clean_segments_flagged_and_total": [len(CLEAN & {n for n, _, _ in detected}), len(CLEAN)],
        "guarded_sites_touched_and_total": [len(hit_guard), len(GUARDED)],
        "unwarranted_rewrite_lines": sorted(set(REFER) & {n for n, _, _ in detected}),
        "fp_spans": sorted(loc for loc, c in edits if loc not in GOLD or c != GOLD[loc][0]),
        "fn_spans": sorted(GOLD.keys() - fixed),
        "other_actions": dict(other),
    }


if __name__ == "__main__":
    print(json.dumps([evaluate(mode) for mode in ("empty", "names", "aliases")], indent=2))
