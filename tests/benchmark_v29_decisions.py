"""Synthetic interview review, including the previous per-turn route.

Run the same script from an isolated phase-two checkout with --baseline
to measure the old route. No inference, recording or network access.
"""

from __future__ import annotations

import json
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from paper_rag.review_core import ReviewCore
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine


def prepare(core, *, project="Alpha", name="综合访谈.txt", blocks=50):
    folder = core.engine.config.primary_dir / project
    folder.mkdir(exist_ok=True)
    path = folder / name
    lines = []
    for _ in range(blocks):
        for text in [
            "乡亲们,到桥头  商量。",
            "青何村修桥，青何村又修渠。",
            "清河村育苗。",
            "去年涉及12户。",
            "当年规划了便道。",
            "签字前开过会。",
            "嗯。",
        ]:
            t = len(lines) * 4 + 1
            lines.append(f"说话人 {t % 3 + 1} {t // 3600:02}:{t // 60 % 60:02}:{t % 60:02}\n{text}")
    path.write_text("\n".join(lines), "utf8")
    ref = dict(project=project, rel_path=name)
    doc = core.handle("open", ref)
    scope = dict(ref, version=doc["version"])
    turns = doc["segments"]
    assert len(turns) == blocks * 7
    core.handle(
        "term_add", dict(scope, canonical="青河村", alias="青何村", kind="地名", reason="核名册 第 3 页")
    )
    core.handle("scan", scope)
    items = []

    def issue(k, old, new, kind):
        turn = turns[k]
        items.append(
            dict(
                segment_id=turn["id"],
                original=old,
                suggestion=new,
                type=kind,
                target="corrected",
                reason="合成核对题",
                start=0 if kind == "speaker" else turn["original"].index(old),
            )
        )

    for k in range(0, len(turns), 7):
        if k % 2:
            issue(k + 3, turns[k + 3]["speaker"], "受访者甲", "speaker")
        else:
            issue(k + 3, "12户", "21户", "number")
        issue(k + 4, "当年", "正式发文日期待查", "fact")
        issue(k + 5, "签字前", "签字后", "text")
        issue(k + 5, "签字前", "签字当天", "text")
        issue(k + 6, "嗯。", "", "listen")
    assert core.add_proposals(project, name, scope["version"], items, "agent") == blocks * 5
    return path, scope, turns


def run(folder, *, blocks, baseline):
    with closing(make_engine(_write_test_config(folder))) as e:
        core = ReviewCore(e)
        path, ref, turns = prepare(core, blocks=blocks)
        original = path.read_bytes()
        start = perf_counter()
        doc = core.handle("open", ref)
        elapsed = (perf_counter() - start) * 1000
        assert doc["pending"] == blocks * 10
        begin = perf_counter()
        if baseline:
            confirmations = blocks
            for turn in turns[::7]:
                ids = [p["id"] for p in doc["proposals"] if p["segment_id"] == turn["id"] and p["low_risk"]]
                assert len(ids) == 2
                core.handle("approve_format", dict(ref, segment_id=turn["id"], ids=ids))
                doc = core.handle("open", ref)
        else:
            counts = doc["decision_counts"]
            assert all(
                counts[lane] == 2 * blocks for lane in ("format", "exact", "individual", "listen", "conflict")
            ), counts
            plan = core.handle(
                "decision_preview", dict(ref, kind="format", decision_stamp=doc["decision_stamp"])
            )
            ids = [p["id"] for p in plan["items"]]
            assert len(ids) == 2 * blocks
            confirmations = 1
            saved = core.handle(
                "decision_apply", dict(ref, ticket=plan["ticket"], confirmed=True, selected=ids)
            )
            doc = core.handle("open", ref)
            assert saved["approved"] == 2 * blocks
        ms = (perf_counter() - begin) * 1000
        assert doc["pending"] == 8 * blocks
        assert all(s["corrected"] == s["original"] for s in doc["segments"])
        assert all(s["readable"] == "乡亲们，到桥头 商量。" for s in doc["segments"][::7])
        if not baseline:
            core.handle("decision_undo", dict(ref, decision_group=saved["decision_group"], confirmed=True))
            fresh = core.handle("open", ref)
            assert fresh["pending"] == 10 * blocks
            assert all(s["readable"] == s["original"] for s in fresh["segments"])
        assert path.read_bytes() == original
        return dict(
            route="paragraph" if baseline else "manuscript",
            suggestions=blocks * 10,
            locations=blocks * 2,
            confirmations=confirmations,
            open_ms=round(elapsed, 1),
            processing_ms=round(ms, 1),
        )


if __name__ == "__main__":
    for blocks in (50, 60, 75):
        with TemporaryDirectory() as temp:
            print(
                json.dumps(run(Path(temp).resolve(), blocks=blocks, baseline="--baseline" in sys.argv)),
                flush=True,
            )
