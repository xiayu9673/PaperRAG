"""Independent fictional cases. The only external client mode uses a locked generated corpus.
Run locally by default. There is no document, directory, or prompt input parameter.
"""

import argparse
import asyncio
import hashlib
import json
import random
import tempfile
import time
from contextlib import closing
from pathlib import Path

from paper_rag.consistency import scope
from paper_rag.consistency.service import Consistency
from paper_rag.review_core import ReviewCore
from paper_rag.review_jobs import ReviewJobs
from paper_rag.task_tracker import TaskTracker
from tests.test_review_pipeline import _write_test_config, make_engine

LOCK = "cbf1160eb914de4098f4ce18ce9e5e9089c3a3198d3d0cc5628b5a49a23c3937"
SOURCE = Path(__file__).with_name("cases.txt")
HIDDEN = "绝不授权的哨兵资料"


def create():
    data = SOURCE.read_bytes()
    if hashlib.sha256(data).hexdigest() != LOCK:
        raise ValueError("changed corpus")
    rng = random.Random(670129)
    names = "茶铺 学校 居委会 砖窑 值班室 南岗 菜场 北区 集市 果园 路口 豆腐坊 仓房 木桥 画室 操场 河道 旧车间".split()
    subjects = "台灯 桌椅 桶 茶壶 钥匙 绿植 画框 扫把 收据 公告栏 地图 钟 旧照片 后门 砖块 雨伞".split()
    endings = "我没见人动过它。 今年才有人来修理。 隔壁也有一样的。 我想不起来当时的颜色。 去年我在那儿帮过忙。 小时候常去玩。 路过时问过一回。 听说换过一次。".split()
    docs = {}
    openings = {}
    distant = {}
    for k in [1, 2, 3]:
        docs[k] = [
            f"谈到{rng.choice(names)}的{rng.choice(subjects)}，{rng.choice(endings)}" for _ in range(181)
        ]
        docs[k][-1] = HIDDEN
        openings[k] = rng.sample(range(4, 86, 4), 20)
        distant[k] = rng.sample(range(122, 179, 2), 26)
    cases = {}
    for line in data.decode().splitlines():
        if not line or line.startswith("#"):
            continue
        n, label, l, r, notes, gap, distractor = line.split("|")
        sources = [1, 3 if n in ("09", "10", "11", "12") else 2]
        ends = []
        w = []
        for s, t in zip(sources, [l, r], strict=True):
            i = openings[s].pop()
            docs[s][i] = t
            ends.append(f"S{s}.{i}")
        docs[sources[1]][i + 1] = distractor
        for ref in notes.split(";"):
            if ref == "-":
                continue
            s = sources["LR".index(ref[0])]
            j = distant[s].pop()
            docs[s][j] = ref[1:]
            w.append(f"S{s}.{j}")
        cases[n] = dict(label=label, gap=gap, wanted=w, ends=ends)
    return docs, cases


def allowed(snap, c, p, positions):
    msgs = p["messages"]
    body = json.loads(msgs[-1]["content"])
    assert len(msgs) == 2 and HIDDEN not in str(msgs)
    assert all(t not in str(msgs) for t in ("/Users/", "R3_LOCAL", "盲测笔记", ".txt"))
    values = [body["main"][s][-1] for s in "LR"] + [r[-1] for r in body["rows"]]
    assert [x["location"] for x in p["positions"]] == [snap["units"][x["id"]]["location"] for x in positions]
    assert [v["id"] for v in positions[:2]] == c["ends"]
    assert all(
        snap["units"][v["id"]]["text"][v["start"] : v["stop"]] == t
        and v["id"].split(".")[0] in {e.split(".")[0] for e in c["ends"]}
        for v, t in zip(positions, values, strict=True)
    )
    if p["reading"] == "full":
        assert {v["id"] for v in positions} == {
            f"{s.split('.')[0]}.{x}" for s in c["ends"] for x in range(180)
        }
    else:
        assert len(values) <= 8


async def trial(network):
    docs, cases = create()
    fixture = hashlib.sha256(json.dumps([docs, cases], sort_keys=True).encode()).hexdigest()
    print(
        json.dumps(
            {
                "fixture": fixture,
                "cases": len(cases),
                "reading_chars": sum(len(v) for a in docs.values() for v in a[:-1]),
            }
        ),
        flush=True,
    )
    with (
        tempfile.TemporaryDirectory() as tmp,
        closing(make_engine(_write_test_config(Path(tmp).resolve()))) as e,
    ):
        root = e.config.primary_dir / "R3_LOCAL"
        (root / "03_政策与档案").mkdir(parents=True)
        for i, rel in enumerate(["L.txt", "R.txt", "03_政策与档案/P.txt"], 1):
            (root / rel).write_bytes("\n\n".join(docs[i]).encode())
        assert not e.sync_primary().errors
        core = ReviewCore(e)
        tracker = TaskTracker()
        srv = Consistency(core, ReviewJobs(e, core, tracker), tracker)
        ledger = srv.ledger
        cat = ledger.open({"project": root.name})
        ctx = {k: cat[k] for k in ("space_id", "generation", "project")}
        picks = []
        for item in sorted(cat["files"], key=lambda x: x["rel_path"]) + cat["policies"]:
            details = ledger.handle("units", dict(ctx, **item))
            assert details["total"] == 181, (details["total"], item["edition"])
            picks.append(dict(item, rev=details["rev"], units=list(range(180))))
        run = ledger.create(dict(ctx, sources=picks))
        snap = run["snapshot"]
        ctx["run_id"] = run["run_id"]
        assert len(snap["units"]) == 540
        assert all(snap["units"][f"S{s}.{i}"]["text"] == docs[s][i] for s in docs for i in range(180))

        def pair(b, r):
            return next(x for x in r["pairs"] if x["id"] == b["pair_id"])

        try:
            for n, c in cases.items():
                edges = [scope.end(snap, k, snap["units"][k]["text"]) for k in c["ends"]]
                hit = ledger.handle("pair", dict(ctx, ends=edges, kind="U", note="盲测笔记"))
                b = dict(
                    ctx,
                    pair_id=hit["pair_id"],
                    basis_revision=0,
                    gap_revision=0,
                    protocol="focus-2",
                    client="codex",
                    model="gpt-6.3-astra",
                    mode="local",
                    policy=c["ends"][1].startswith("S3."),
                )
                t = time.monotonic()
                menu = ledger.handle("suggest", b)
                options = menu["options"]
                assert all(x["exact"] == snap["units"][x["id"]]["text"] for x in options)
                item = pair(b, hit["report"])
                row = dict(
                    n=n,
                    route="local",
                    elapsed=round(time.monotonic() - t, 3),
                    candidates=[x["id"] for x in options],
                    hints=[[x["side"], x["purpose"]] for x in item["hints"]],
                    comparison=item["assessment"]["status"],
                    **c,
                )
                print(json.dumps(row), flush=True)
                for mode in ["excerpt", "full"] if int(n) % 2 == 0 else ["full", "excerpt"]:
                    cfg = dict(b, reading=mode)
                    if mode == "excerpt":
                        cfg.update(catalog_id=menu["id"], candidate_ids=list(range(len(options))))
                    p = await srv.handle("preview", cfg)
                    allowed(snap, c, p, srv.ticket[3].manifest()["provided"])
                    if not network:
                        continue
                    result = dict(n=n, route=mode, chars=p["chars"])
                    t = time.monotonic()
                    await srv.handle(
                        "start", dict(cfg, confirmed=True, ticket=p["ticket"], version=p["version"])
                    )
                    await asyncio.wait_for(asyncio.shield(srv.task), timeout=200)
                    report = ledger.get(b)
                    result.update(status=report["log"][-1]["status"], elapsed=round(time.monotonic() - t, 2))
                    if result["status"] == "done":
                        k = pair(b, report)
                        op = k["opinions"][-1]
                        reader = k["readings"][-1]
                        assert (
                            reader["verified"]
                            and not op.get("invalid")
                            and not k["decision"]
                            and not k["supports"]
                        )
                        used = [s["anchor"] for s in op["proposals"]]
                        assert all(
                            s["exact"] == snap["units"][s["id"]]["text"][s["start"] : s["stop"]]
                            for s in op["witness"] + used
                        )
                        result.update(
                            reported=op["reported_kind"],
                            kind=op["kind"],
                            gap=op.get("gap"),
                            cited=[s["id"] for s in used],
                            dissent=op["semantic_disagreement"],
                            model=reader.get("reported"),
                        )
                    print(json.dumps(result), flush=True)
        finally:
            await srv.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--fictional-codex", action="store_true")
    asyncio.run(trial(parser.parse_args().fictional_codex))
