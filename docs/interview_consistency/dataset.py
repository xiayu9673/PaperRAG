"""Build a clean, completely fictional PaperRAG corpus. Only IDs and content go on wire."""

from __future__ import annotations

import itertools
import random
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path

from paper_rag.evidence_resolver import Source
from paper_rag.review_core import ReviewCore
from paper_rag.review_eval.align import digest, encode
from paper_rag.review_policy import PolicyLibrary
from paper_rag.review_rules import effective_terms
from tests.test_review_pipeline import _write_test_config, make_engine

ROOT = Path(__file__).resolve().parent
SEED = 2026122007
TRAP = "NOT_GRANTED_74021"


def pair(a, b):
    return "~".join(sorted((a, b)))


def split(s):
    assert s.count("[") == s.count("]") == 1
    a, b = re.search(r"\[([^\[\]]+)\]", s).span()
    return s.replace("[", "").replace("]", ""), s[a + 1 : b - 1]


def cases():
    docs = {}
    for raw in (ROOT / "cases.txt").read_text(encoding="utf8").splitlines():
        f = raw.split("|")
        if raw.startswith("#"):
            project, topic, level, term = f
            p = project[1:]
            rng = random.Random(SEED + int(p))
            ids = iter(rng.sample(range(101, 999), 60))
            d = docs[p] = dict(
                project=p, topic=topic, level=level, terms=[term.split(">")], units={}, gold={}
            )
            base = []

            def add(doc, txt):
                key = str(next(ids))
                d["units"][key] = {"doc": doc, "text": txt}
                return key

            def mark(a, b, t, qa, qb, note):
                assert d["units"][a]["doc"] != d["units"][b]["doc"] and pair(a, b) not in d["gold"]
                assert t in "VATCRUN" and len(t) == 1
                d["gold"][pair(a, b)] = {"label": t, "span": {a: qa, b: qb}, "why": note}

            continue
        if f[0] == "Z":
            add(f[1], f[2])
            continue
        if f[0] == "+":
            _, n, doc, s, y, z, note = f
            v, w = split(s)
            new = add(doc, v)
            for (x, span), tag in zip(base[int(n) - 1], (y, z), strict=True):
                mark(x, new, tag, span, w, note)
            continue
        t, who, s1, s2, why = f
        u, q = split(s1)
        v, r = split(s2)
        a, b = add(who[0], u), add(who[1], v)
        base.append([(a, q), (b, r)])
        mark(a, b, t, q, r, why)
    for p, d in docs.items():
        for label in "ABCDPQ":
            ids = sorted(k for k, r in d["units"].items() if r["doc"] == label)
            random.Random(f"{SEED}-{p}-{label}").shuffle(ids)
            for i, k in enumerate(ids):
                d["units"][k]["unit"] = i
        for k, row in d["units"].items():
            assert not any(x in row["text"] for x in ["[", "]", TRAP])
    return docs


def universe(units):
    return [
        pair(i, j)
        for i, j in itertools.combinations(sorted(units), 2)
        if units[i]["doc"] != units[j]["doc"] and not (units[i]["doc"] in "PQ" and units[j]["doc"] in "PQ")
    ]


def location(doc):
    return ("03_政策与档案/" if doc in "PQ" else "") + doc + ".txt"


@contextmanager
def studio():
    """Inject deterministic doubles only for incidental Studio indexing, never for retrieval scores."""
    with tempfile.TemporaryDirectory(prefix="cross-interview-demo-") as folder:
        engine = make_engine(_write_test_config(Path(folder)))
        try:
            core = ReviewCore(engine)
            data = cases()
            versions = {}
            roots = engine.config.primary_dir
            for p, d in data.items():
                root = roots / p
                (root / "03_政策与档案").mkdir(parents=True)
                (root / "excluded.txt").write_text(TRAP + ":" + p, encoding="utf8")
                for doc in "ABCDPQ":
                    us = sorted([v for v in d["units"].values() if v["doc"] == doc], key=lambda u: u["unit"])
                    if doc in "PQ":
                        assert len(us) == 1
                        content = us[0]["text"]
                    else:
                        frames = []
                        for i, u in enumerate(us):
                            text = u["text"]
                            if i == 0:
                                text = "待移除占位" + text
                            frames.append(f"说话人 1 00:0{i}:05\n{text}")
                        content = "\n".join(frames)
                    (root / location(doc)).write_text(content, encoding="utf8")
            for p, d in data.items():
                for alias, canonical in d["terms"]:
                    core.handle("term_add", dict(project=p, alias=alias, canonical=canonical))
                for doc in "ABCD":
                    ref = dict(project=p, rel_path=location(doc))
                    opened = core.handle("open", ref)
                    ref["version"] = opened["version"]
                    x = opened["segments"][0]
                    assert x["original"].startswith("待移除占位")
                    core.handle(
                        "propose",
                        dict(
                            ref,
                            segment_id=x["id"],
                            type="text",
                            original="待移除占位",
                            suggestion="",
                            target="corrected",
                        ),
                    )
                    job = core.handle("open", ref)["proposals"][-1]
                    core.handle("decide", dict(ref, id=job["id"], status="approved"))
                    versions[p, doc] = core.handle("confirm", ref)["published_id"]
            assert not engine.sync_primary().errors
            sources = {}
            for p, d in data.items():
                policy = PolicyLibrary(engine, p)
                assert set(policy.documents) == {location("P"), location("Q")}
                for doc in "ABCDPQ":
                    rel = location(doc)
                    if doc in "PQ":
                        assert policy._checked_stamp(rel)
                        src = Source(engine, core, p, "primary", rel, "text")
                        assert src.nature == "政策依据"
                    else:
                        src = Source(engine, core, p, "primary", rel, "confirmed", versions[p, doc])
                    sources[p, doc] = src
            yield engine, core, data, sources
        finally:
            engine.close()


def extract(core, data, sources):
    visible = {}
    gold = {}
    locator = {}
    for p, d in data.items():
        material = {}
        terms = core.handle("terms", {"project": p})["terms"]
        for key, r in d["units"].items():
            doc, i = r["doc"], r["unit"]
            source = sources[p, doc]
            body = source.unit(i)["text"]
            assert body == r["text"], (p, doc, i, len(body), len(r["text"]))
            assert "待移除占位" not in body and TRAP not in body
            selected = source.selection(i, 0, len(body))
            assert source.resolve(selected)["valid"]
            locator[p + "-" + key] = {
                "doc": doc,
                "unit": i,
                "location": selected["selector"]["location"],
                "edition": source.edition,
                "segment": selected["selector"]["segment_id"],
                "full_text_hash": digest(body),
            }
            material[key] = {"doc": doc, "text": body}
            if doc in "ABCD":
                assert [[v["alias"], v["canonical"]] for v in effective_terms(terms, location(doc))] == d[
                    "terms"
                ]
        visible[p] = {"units": dict(sorted(material.items())), "terms": d["terms"]}
        gold[p] = {k: d[k] for k in ("gold", "topic", "level")}
    return visible, gold, locator


def write(name, value):
    (ROOT / name).write_text(encode(value) + "\n", encoding="utf8")


if __name__ == "__main__":
    with studio() as (_, core, data, sources):
        visible, gold, locator = extract(core, data, sources)
    write("inputs.json", visible)
    write("reference.json", gold)
    write("locations.json", locator)
    for p, group in visible.items():
        print(p, len(group["units"]), len(universe(group["units"])), len(gold[p]["gold"]))
