"""Replay both panels through the public selection and focused receipt validator.
All stored answers are used as scripted test inputs. This is not a model evaluation.
"""

import json
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from docs.interview_retrieval.fixture import build, inputs
from paper_rag.consistency import focused, scope
from paper_rag.consistency.ledger import Ledger
from paper_rag.review_core import ReviewCore
from tests.test_review_pipeline import _write_test_config, make_engine

TYPES = {
    "人": "identity",
    "控制": "custody",
    "阶段": "stage",
    "范围": "scope",
    "时效": "date",
    "例外": "exception",
    "口径": "measure",
}
HIDE = "不允许提交的模拟缺件"


def sample(g, panel, root, out):
    s, pairs, _, _, answer = build(g, panel)
    with closing(make_engine(_write_test_config(root))) as engine:
        proj = engine.config.primary_dir / "X"
        (proj / "03_政策与档案").mkdir(parents=True)
        for side in "LR":
            rel = ("03_政策与档案/" if not s["sources"][side]["group"] else "") + side + ".txt"
            content = [s["units"].get(side + str(i), {}).get("text", HIDE) for i in range(160)]
            (proj / rel).write_bytes("\n\n".join(content).encode())
        if g in "CD":
            # Studio requires two interview groups in addition to the selected policy.
            (proj / "other.txt").write_bytes("另一位受访者未获准参与定向阅读".encode())
        assert not engine.sync_primary().errors
        ledger = Ledger(ReviewCore(engine))
        cat = ledger.open(dict(project="X"))
        ctx = {k: cat[k] for k in ("project", "space_id", "generation")}
        picked = []
        for side in "LR":
            file = next(x for x in cat["files"] + cat["policies"] if x["rel_path"].endswith(side + ".txt"))
            unit = ledger.handle("units", dict(ctx, **file))
            assert unit["total"] == 160
            picked.append(
                dict(file, rev=unit["rev"], units=[int(x[1:]) for x in s["sources"][side]["units"]])
            )
        if g in "CD":
            picked.append(next(x for x in cat["files"] if x["rel_path"] == "other.txt"))
        r = ledger.create(dict(ctx, sources=picked))
        ctx["run_id"] = r["run_id"]
        client = SimpleNamespace(name="simulated", recipient="offline", model="script")

        def anchor(uid):
            return scope.end(
                r["snapshot"], ("S1." if uid[0] == "L" else "S2.") + uid[1:], s["units"][uid]["text"], 0
            )

        for k, a in sorted(answer.items()):
            mains = [anchor(j) for j in pairs[k]]
            q = ledger.handle("pair", dict(ctx, kind="U", ends=mains))
            b = dict(
                ctx,
                pair_id=q["pair_id"],
                mode="local",
                client="simulated",
                basis_revision=0,
                gap_revision=0,
                support_ids=[],
                policy=g in "CD",
            )
            target = dict(zip("LR", [m["id"] for m in mains], strict=True))
            for uid in a["wanted"]:
                part = anchor(uid)
                entry = next(x for x in inputs()[k][2] if x.endswith("." + part["exact"]))
                purpose = TYPES[entry.split(".")[1]]
                q = ledger.handle(
                    "attach", dict(b, target=target[uid[0]], purpose=purpose, anchor=part, required=True)
                )
                item = next(v for v in q["report"]["pairs"] if v["id"] == b["pair_id"])
                b["basis_revision"] += 1
                b["support_ids"].append(item["supports"][-1]["id"])
            side, kind = a["gap"]
            if side in ("L", "R"):
                ledger.handle(
                    "gap",
                    dict(
                        b,
                        required=True,
                        purpose=TYPES[kind],
                        cause="unselected",
                        side=side,
                        note="手工指定缺口",
                    ),
                )
                b["gap_revision"] = 1
            for mode in ("excerpt", "full"):
                plan = focused.formulate(ledger, dict(b, reading=mode), client, None)
                msg = plan.packet.messages()
                assert (
                    HIDE not in str(msg) and "手工指定缺口" not in str(msg) and "另一位受访者" not in str(msg)
                )
                used = [[code, v["anchor"]["exact"]] for code, v in plan.manual.items()][:2]

                def receive(items):
                    body = dict(
                        main=[e["exact"] for e in mains],
                        kind=a["source_label"] if a["source_label"] != "U" else "N",
                        reason="预设对照回执",
                        used=items,
                        gap=[],
                    )
                    return plan.packet.parse(json.dumps(body))[1][0]

                result = receive(used)
                if side in ("L", "R"):
                    assert (
                        result["kind"] == "U"
                        and result["gap"]["side"] == side
                        and result["gap"]["purpose"] == TYPES[kind]
                    )
                    outcome = "gap"
                elif kind == "额度":
                    assert result["kind"] == "U" and result["gap"]["cause"] == "limit"
                    outcome = "over"
                else:
                    assert not result["incomplete"] and result["kind"] == a["source_label"]
                    outcome = "supported" if used else "primary"
                    if used:
                        assert receive(used[:-1])["kind"] == "U"
                out.append(dict(case=k, panel=panel, mode=mode, outcome=outcome))


if __name__ == "__main__":
    rows = []
    for letter in "ABCD":
        for p in "ab":
            with tempfile.TemporaryDirectory() as d:
                sample(letter, p, Path(d).resolve(), rows)
    for mode in ("excerpt", "full"):
        c = Counter(r["outcome"] for r in rows if r["mode"] == mode)
        assert c == {"supported": 22, "primary": 8, "gap": 32, "over": 2}
        complete = {r["case"] for r in rows if r["mode"] == mode and r["outcome"] == "supported"}
        missing = {r["case"] for r in rows if r["mode"] == mode and r["outcome"] == "gap"}
        assert len(complete & missing) == 22
        print(mode, dict(c), "matched pairs", len(complete & missing))
