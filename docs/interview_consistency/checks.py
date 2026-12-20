"""Offline scope, provenance and recovery drills. Synthetic Studio and no client traffic."""

from __future__ import annotations

import asyncio
import copy
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from paper_rag.evidence_resolver import Source
from paper_rag.feedback import InputProblem
from paper_rag.review_eval import transport
from paper_rag.review_policy import PolicyLibrary, check_sources

from .dataset import TRAP, extract, location, studio
from .protocol import MODELS, Session, encode, parse, read
from .run import call
from .score import evidence


def rejected(f):
    try:
        f()
    except (InputProblem, ValueError, KeyError, TypeError):
        return
    raise AssertionError("invalid request accepted")


async def recover(data):
    """Use an injected service solely for a crash-recovery drill, never in the effect tables."""
    c = transport.Client("codex", MODELS["codex"], "synthetic")
    s = Session("01", 1, data, "find")
    seq = []

    async def fake(client, session, _):
        seq.append(session.project)
        if len(seq) == 1:
            return "{}", {}
        return encode({"seen": sorted(session.units), "request_pairs": []}), {"usage": None}

    with tempfile.TemporaryDirectory() as t, patch.object(transport, "deliver", fake):
        folder = Path(t)
        (folder / "STOP").touch()
        assert await call(c, s, folder, "live") is None and not seq
        (folder / "STOP").unlink()
        assert await call(c, s, folder, "live") == [] and len(seq) == 2
        assert await call(c, s, folder, "live") == [] and len(seq) == 2
        changed = copy.deepcopy(data)
        changed["terms"].append(["别名", "规范名"])
        try:
            await call(c, Session("01", 1, changed, "find"), folder, "live")
        except ValueError:
            pass
        else:
            raise AssertionError("changed scope inherited an old result")
        assert len(seq) == 2
        records = [json.loads(p.read_text("utf8")) for p in sorted(folder.glob("*.json"))]
        assert [r["status"] for r in records] == ["invalid", "ok"]


def test_safety():
    assert __debug__
    with studio() as (engine, core, data, sources):
        visible, _, locations = extract(core, data, sources)
        assert visible == read("inputs.json") and locations == read("locations.json")
        p, q = "01", "02"
        src = sources[p, "A"]
        other = sources[q, "A"]
        sel = src.selection(0, 0, 4)
        assert src.resolve(sel)["valid"] and src.review_version
        rejected(lambda: other.resolve(sel))
        rejected(lambda: Source(engine, core, q, "primary", "A.txt", "confirmed", src.review_version))
        rejected(lambda: src.resolve(dict(sel, exact="伪造")))
        shifted = copy.deepcopy(sel)
        shifted["selector"]["start"] += 1
        rejected(lambda: src.resolve(shifted))
        assert src.unit(0)["original"] != src.unit(0)["text"]
        rejected(lambda: Source(engine, core, p, "primary", "A.txt", "original").resolve(sel))
        d = visible[p]
        s = Session(p, 1, d, "find")
        ids = sorted(s.units)
        assert TRAP not in encode(s.messages()) and "待移除占位" not in encode(s.messages())
        assert (engine.config.primary_dir / p / "excluded.txt").read_text("utf8").startswith(TRAP)
        assert visible[q]["terms"][0][0] not in encode(s.messages())
        group = [i for i in ids if s.units[i]["doc"] == "A"]
        policy = [i for i in ids if s.units[i]["doc"] in "PQ"]
        b = next(i for i in ids if s.units[i]["doc"] == "B")
        a = group[0]
        for links in ([[a, "000"]], [group[:2]], [policy], [[a, b], [b, a]]):
            rejected(lambda: s.normalize(dict(seen=ids, request_pairs=links)))
        rejected(lambda: s.normalize(dict(seen=ids[:-1], request_pairs=[])))
        rejected(lambda: s.normalize(dict(seen=ids, request_pairs=[], approve=True)))
        rejected(lambda: parse('{"request_pairs":[],"request_pairs":[]}'))
        pair = s.normalize(dict(seen=ids, request_pairs=[[a, b]]))
        task = Session(p, 1, d, "joint", pair)
        rejected(lambda: task.normalize({}))
        rejected(lambda: task.normalize({"x01": ["N"], "x02": ["N"]}))
        rejected(lambda: task.normalize({"x01": ["approve", "a", "b", "理由"]}))
        invalid = evidence(
            p,
            pair[0],
            ["C", "这段并不存在", "那段也不存在", "不展示"],
            data[p]["units"],
            sources,
            {"span": {}},
        )
        assert not invalid["valid"]
        # Policy retrieval is limited by project before ranking, and permissions expire on source change.
        lib = PolicyLibrary(engine, p)
        refs = lib.search("补水券")
        assert refs and refs[0]["rel_path"] == location("P")
        assert not lib.search("送饭箱")
        check_sources(lib.root, refs)
        target = lib.root / refs[0]["rel_path"]
        stat = target.stat()
        text = target.read_text("utf8")
        target.write_text(text.replace("一次", "二次"), encoding="utf8")
        os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        assert target.stat().st_size == stat.st_size
        rejected(lambda: check_sources(lib.root, refs))
        assert not PolicyLibrary(engine, p).search("补水券")
        # Invalidate on revocation even if an old source object is still in memory.
        scope = dict(project=p, rel_path="A.txt", version=core.published(p, "A.txt")["source_version"])
        core.handle("unconfirm", scope)
        rejected(lambda: Source(engine, core, p, "primary", "A.txt", "confirmed", src.review_version))
        repub = core.handle("confirm", scope)
        assert repub["published_id"] != src.review_version
        rejected(
            lambda: Source(engine, core, p, "primary", "A.txt", "confirmed", repub["published_id"]).resolve(
                sel
            )
        )
        assert other.resolve(other.selection(0, 0, 4))["valid"]
        src2 = sources[p, "B"]
        st = src2.path.stat()
        src2.path.write_bytes(src2.path.read_bytes().replace("说话人".encode(), "发言人".encode()))
        os.utime(src2.path, ns=(st.st_atime_ns, st.st_mtime_ns))
        assert src2.path.stat().st_size == st.st_size
        rejected(lambda: Source(engine, core, p, "primary", "B.txt", "confirmed", src2.review_version))
        assert not any(t["status"] == "pending" for t in core.handle("open", scope)["proposals"])
        asyncio.run(recover(d))
    print("PASS scoped sources, references, stale editions, changed bytes, invalid outputs, stop and resume")


if __name__ == "__main__":
    test_safety()
