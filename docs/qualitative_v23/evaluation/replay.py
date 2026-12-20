"""Offline round-trip of real model output into synthetic, isolated Studio data.

No automatic tag approval. Identifiers are mapped bijectively; quotes must be
unique verbatim spans. The synthetic fixture never reads a configured library.
"""

import json
import secrets
import tempfile
from contextlib import closing
from pathlib import Path

from protocol import CLAIMS, HERE, ORDERS, TOPICS, material
from score import answer, valid_quote, verify

from paper_rag.evidence_routes import Evidence
from paper_rag.review_core import ReviewCore
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine


def panel(engine, project, topic, order):
    verify()
    rows = material(topic, order)
    by_id = {x["id"]: x for x in rows}
    codes = answer(topic, order, "open")[0]["codes"]
    assert len(codes) == len(rows) and {x[0] for x in codes} == by_id.keys()
    code_map = {x[0]: x for x in codes}
    synth = answer(topic, order, "synth", {x[0]: x[2] for x in codes})[0]
    negatives = answer(topic, order, "counter")[0]["exceptions"]
    folder = engine.config.primary_dir / project
    folder.mkdir(exist_ok=True)
    api = Evidence(engine, ReviewCore(engine))
    opened = api.handle("open", {"project": project})
    scope = {k: opened[k] for k in ("project", "space_id", "generation")}

    def call(action, **data):
        return api.handle(action, {**scope, **data})

    cases = []
    items = {}
    for case in ("C1", "C2", "C3", "C4"):
        selected = [r for r in rows if r["case"] == case]
        name = case + " · 虚构访谈.txt"
        with (folder / name).open("x", encoding="utf8") as f:
            f.write("\n\n".join(x["text"] for x in selected))
        for row in selected:
            text = row["text"]
            r = call(
                "prepare",
                kb="primary",
                source_project=project,
                rel_path=name,
                hint=text,
            )
            assert not r["ambiguous"] and r["stop"] > r["start"]
            items[row["id"]] = call(
                "items",
                ticket=r["ticket"],
                exact=text,
                start=r["start"],
                stop=r["stop"],
            )["id"]
        c = call(
            "qa/case",
            serial=call("qa/book")["serial"],
            name=case + "村",
            kind="村庄",
            items=[{"id": items[r["id"]], "relation": "待判断"} for r in selected],
        )
        cases.append(c["id"])
    p = call(
        "qa/ai/preview",
        items=[items[x["id"]] for x in rows],
        cases=cases,
        question=TOPICS[topic],
        recipient="Codex · 合成材料实测回放",
        goals=["concept", "compare", "counter"],
        claim=CLAIMS[topic],
    )
    units = {row["id"]: u["unit"] for row, u in zip(rows, p["units"], strict=True)}
    inverse = {v: k for k, v in units.items()}
    session = secrets.token_hex(32)

    def bridge(name, **opts):
        return api.handle("analysis-bridge", dict(session=session, tool=name, **opts))

    link = bridge("claim_analysis_task")
    task = call(
        "qa/ai/grant", ticket=p["ticket"], code=link["connection_code"], confirmed=True
    )["id"]
    for bid in p["batches"]:
        batch = bridge("get_analysis_batch", task=task, batch=bid)
        output = []
        for unit in batch["units"]:
            k = inverse[unit["unit"]]
            assert unit["text"] == by_id[k]["text"]
            _, quote, label, definition, reason = code_map[k]
            props = []
            if any([quote, label, definition]):
                if not valid_quote(unit["text"], quote):
                    raise ValueError("invalid quotation " + k)
                start = unit["text"].index(quote)
                props = [
                    {
                        "start": start,
                        "stop": start + len(quote),
                        "quote": quote,
                        "reason": reason,
                        "new": {"name": label, "definition": definition},
                    }
                ]
            output.append(
                {
                    "unit": unit["unit"],
                    "source_revision": unit["source_revision"],
                    "proposals": props,
                    "outcome": "suggest" if props else "none",
                    "reason": reason,
                }
            )
        bridge(
            "submit_analysis_batch",
            task=task,
            batch=bid,
            attempt=batch["attempt"],
            request_id="real_" + bid,
            codebook_revision=batch["codebook_revision"],
            units=output,
        )

    def whole(k, case=None):
        return {
            "unit": units[k],
            "whole": True,
            "case": case or by_id[k]["case"],
            "role": "支持",
        }

    results = []
    for title, inc, exc, refs in synth["concepts"]:
        results.append(
            {
                "kind": "concept",
                "title": title,
                "statement": inc,
                "limit": exc,
                "refs": [whole(k) for k in refs],
            }
        )
    for i, (title, statement, limit, left, right) in enumerate(synth["comparisons"]):
        groups = {"A": [("C1", "C3"), ("C2", "C4")], "B": [("C1", "C2"), ("C3", "C4")]}[
            topic
        ][i]
        results.append(
            {
                "kind": "compare",
                "title": title,
                "statement": statement,
                "limit": limit,
                "refs": [
                    whole(k, case)
                    for case, refs in zip(groups, [left, right], strict=True)
                    for k in refs
                ],
            }
        )
    for k, quote, why, limit in negatives:
        results.append(
            {
                "kind": "counter",
                "title": "反例 · " + k,
                "statement": why,
                "limit": limit,
                "refs": [
                    {
                        "unit": units[k],
                        "case": by_id[k]["case"],
                        "role": "反例",
                        "quote": quote,
                    }
                ],
            }
        )
    bridge("finish_analysis_task", task=task, insights=results)
    data = call("qa/ai/detail", task=task)
    assert (
        not data["active"]
        and data["finished"]
        and not call("qa/book")["codes"]
        and not call("qa/catalog")["notes"]
    )
    for x in data["insights"]:
        check = call("qa/ai/insight-view", task=task, ordinal=x["ordinal"])
        assert all(
            s["text"][r["start"] : r["stop"]] == r["quote"]
            for s, r in zip(check["sources"], x["refs"], strict=True)
        )
    return {
        "topic": topic,
        "order": order,
        "returned": data["coverage"]["received"],
        "proposals": data["coverage"]["proposals"],
        "insights": len(results),
        "references": sum(len(x["refs"]) for x in results),
        "automatic_approvals": 0,
    }


def replay():
    results = []
    for t in TOPICS:
        for order in ORDERS:
            if not all(
                (HERE / "runs" / f"{t}-{order}-{phase}.json").exists()
                for phase in ["open", "synth", "counter"]
            ):
                continue
            with (
                tempfile.TemporaryDirectory() as temp,
                closing(make_engine(_write_test_config(Path(temp)))) as engine,
            ):
                try:
                    results.append(panel(engine, "Alpha", t, order))
                except (ValueError, AssertionError, KeyError, TypeError) as e:
                    results.append(
                        {"topic": t, "order": order, "blocked": str(e)[:150]}
                    )
    return results


if __name__ == "__main__":
    data = replay()
    print(data)
    (HERE / "roundtrip.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf8"
    )
