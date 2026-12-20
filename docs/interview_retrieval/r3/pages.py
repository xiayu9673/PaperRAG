"""Offline Mac adjunct. A physical PDF exception must never cross an unselected page."""

import json
import tempfile
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pymupdf

from paper_rag.consistency import focused, scope
from paper_rag.consistency.ledger import Ledger
from paper_rag.review_core import ReviewCore
from tests.test_review_pipeline import _write_test_config, make_engine


def check():
    text = ["榫石渡旅客都应买票。", "内部名单仅供查档。", "例外条款，救援人员乘船免票。"]
    with (
        tempfile.TemporaryDirectory() as tmp,
        closing(make_engine(_write_test_config(Path(tmp).resolve()))) as e,
    ):
        root = e.config.primary_dir / "separate"
        policy = root / "03_政策与档案"
        policy.mkdir(parents=True)
        with pymupdf.open() as doc:
            for entry in text:
                doc.new_page().insert_text((50, 100), entry, fontname="china-s")
            doc.save(policy / "渡口通告.pdf")
        (root / "x.txt").write_bytes("我作为救援人员在榫石渡乘船，没有买票。".encode())
        (root / "y.txt").write_bytes("我刚去过第一道坝。".encode())
        assert not e.sync_primary().errors
        led = Ledger(ReviewCore(e))
        cat = led.open(dict(project="separate"))
        ctx = {k: cat[k] for k in ("project", "space_id", "generation")}
        item = cat["policies"][0]
        units = led.handle("units", dict(ctx, **item))
        assert units["total"] == 3
        for chosen in [[0], [0, 2]]:
            files = sorted(cat["files"], key=lambda v: v["rel_path"])
            r = led.create(dict(ctx, sources=files + [dict(item, rev=units["rev"], units=chosen)]))
            snap = r["snapshot"]
            anchors = [scope.end(snap, k, snap["units"][k]["text"]) for k in ["S1.0", "S3.0"]]
            v = dict(ctx, run_id=r["run_id"])
            pid = led.handle("pair", dict(v, ends=anchors, kind="R"))["pair_id"]
            b = dict(
                v,
                pair_id=pid,
                mode="local",
                reading="full",
                policy=True,
                client="test",
                basis_revision=0,
                gap_revision=0,
                support_ids=[],
            )
            if len(chosen) == 1:
                led.handle("gap", dict(b, side="R", purpose="exception", required=True, cause="unselected"))
                b["gap_revision"] = 1
            else:
                ref = scope.end(snap, "S3.2", text[-1])
                q = led.handle(
                    "attach", dict(b, anchor=ref, target="S3.0", purpose="exception", required=True)
                )
                p = next(x for x in q["report"]["pairs"] if x["id"] == pid)
                b.update(basis_revision=1, support_ids=[p["supports"][0]["id"]])
                assert (
                    led.handle("locate", dict(b, support_id=b["support_ids"][0]))["sides"][0]["proof"]["page"]
                    == 3
                )
            plan = focused.formulate(
                led, b, SimpleNamespace(name="test", recipient="offline", model="fixture"), None
            )
            wire = plan.packet.messages()[1]["content"]
            assert text[1] not in wire and (text[-1] in wire) == (len(chosen) == 2)
            resp = dict(
                kind="N",
                main=[x["exact"] for x in anchors],
                reason="确有例外",
                gap=[],
                used=[["b1", text[-1]]] if len(chosen) > 1 else [],
            )
            op = plan.packet.parse(json.dumps(resp))[1][0]
            if len(chosen) == 1:
                assert op["kind"] == "U" and op["gap"]["purpose"] == "exception"
            else:
                assert op["kind"] == "N" and op["citations"][0]["anchor"]["id"] == "S3.2"
        print("PASS: policy page 1, excluded page 2 and explicitly cited exception on page 3")


if __name__ == "__main__":
    check()
