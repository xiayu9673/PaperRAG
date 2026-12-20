"""Re-run the frozen open-coding responses with shared excerpts. No AI calls."""

import json
import secrets
import sys
import tempfile
from contextlib import closing
from itertools import combinations
from pathlib import Path

from paper_rag.embedder import LocalEmbedder
from paper_rag.evidence_routes import Evidence
from paper_rag.qualitative.nearby import rank
from paper_rag.review_core import ReviewCore
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "evaluation"))
from protocol import ORDERS, TOPICS, material
from score import answer, valid_quote, verify

LABELS = {
    "mixed": "混排",
    "repeat": "同序重跑",
    "by_case": "按村排列",
    "reverse": "逆序",
}


def seed(engine, project, topic):
    verify()
    rows = material(topic, "mixed")
    folder = engine.config.primary_dir / project
    folder.mkdir(exist_ok=True)
    api = Evidence(engine, ReviewCore(engine))
    opened = api.handle("open", {"project": project})
    scope = {k: opened[k] for k in ("project", "space_id", "generation")}

    def call(action, **data):
        return api.handle(action, {**scope, **data})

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
        call(
            "qa/case",
            serial=call("qa/book")["serial"],
            name=case + "村",
            kind="村庄",
            items=[{"id": items[r["id"]], "relation": "待判断"} for r in selected],
        )

    tasks = {order: replay(api, call, items, topic, order) for order in ORDERS}
    assert not call("qa/book")["codes"]
    return call, tasks, items


def demo(call, topic, items):
    # Standalone toy codebook. No AI proposals are accepted by this fixture.
    labels, k = (
        (
            ("本人到场", "本人到场认证", "亲自到场核验", "代交材料", "到场情况不明"),
            "A5920",
        )
        if topic == "A"
        else (
            ("定稿前反馈", "定稿前提意见", "定稿前表达意见", "反馈渠道缺失", "未发言"),
            "B1516",
        )
    )
    codes = [
        call(
            "qa/create",
            name=n,
            serial=call("qa/book")["serial"],
            definition=n + "的经历",
        )["id"]
        for n in labels
    ]
    item = call("qa/item", id=items[k])
    call(
        "qa/assign",
        id=items[k],
        rev=item["item"]["rev"],
        serial=item["serial"],
        codes=[c for c in call("qa/book")["codes"] if c["id"] in codes[:2]],
        memo="示例人工标注",
    )


def replay(api, call, items, topic, order):
    rows = material(topic, order)
    by_id = {x["id"]: x for x in rows}
    codes = answer(topic, order, "open")[0]["codes"]
    assert len(codes) == len(rows) and {x[0] for x in codes} == by_id.keys()
    code_map = {x[0]: x for x in codes}
    p = call(
        "qa/ai/preview",
        items=[items[x["id"]] for x in rows],
        question=TOPICS[topic],
        recipient="Codex · " + LABELS[order],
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

    bridge("finish_analysis_task", task=task)
    data = call("qa/ai/detail", task=task)
    assert not data["active"] and data["finished"] and len(data["manifest"]) == 60
    return task


def benchmark(embedding=None, source="pairs.json"):
    pairs = json.loads((HERE / source).read_text("utf8"))
    rows = [
        {"name": x[1 + j * 2], "definition": x[2 + j * 2], "id": str(i) + "-" + str(j)}
        for i, x in enumerate(pairs)
        for j in (0, 1)
    ]
    rows.sort(key=lambda r: r["name"])
    found, more = rank(rows, embedding)
    lookup = {
        frozenset((p["left"], p["right"])): (i + 1, p["caution"])
        for i, p in enumerate(found)
    }
    detail = [
        (x[0], x[1], *lookup.get(frozenset((f"{i}-0", f"{i}-1")), (None, [])))
        for i, x in enumerate(pairs)
    ]
    return {
        "near": sum(k == "近义" and p is not None for k, n, p, w in detail),
        "control": sum(k == "对照" and p is not None for k, n, p, w in detail),
        "warned": sum(k == "对照" and bool(w) for k, n, p, w in detail),
        "returned": len(found),
        "more": more,
        "detail": detail,
    }


def evaluate():
    result = {}
    for topic in TOPICS:
        with (
            tempfile.TemporaryDirectory() as temp,
            closing(make_engine(_write_test_config(Path(temp)))) as engine,
        ):
            call, tasks, items = seed(engine, "Trial", topic)
            data = {}
            for a, b in combinations(ORDERS, 2):
                report = call("qa/tidy/compare", left=tasks[a], right=tasks[b])
                report.pop("rows")
                data[a + "+" + b] = report
            pool = call("qa/tidy/near", tasks=list(tasks.values()))
            assert not call("qa/book")["codes"]
            result[topic] = {
                "rounds": data,
                "proposed": sum(r["count"] for r in pool["rows"]),
                "unique": len(pool["rows"]),
                "pairs": len(pool["pairs"]),
                "more": pool["more"],
            }
            # Two illustrative mappings per project. These are controlled
            # researcher actions, never assigned to the source documents.
            before = call("qa/tidy/compare", left=tasks["mixed"], right=tasks["repeat"])
            key_examples = {
                "A": {
                    "A8288": "亲属代交后申请人行程不明",
                    "A5920": "开点后目睹申请人赴厅认证",
                },
                "B": {
                    "B9491": "被移出群后失去唯一反馈渠道",
                    "B1516": "可在定稿前当面求改",
                },
            }[topic]
            for key, title in key_examples.items():
                sample = next(x for x in before["rows"] if x["item"] == items[key])
                code = call("qa/create", name=title, serial=call("qa/book")["serial"])[
                    "id"
                ]
                names = list(
                    dict.fromkeys(
                        sample[k]["codes"][0]["alias"] for k in ["left", "right"]
                    )
                )
                preview = call(
                    "qa/tidy/prepare",
                    serial=call("qa/book")["serial"],
                    kind="map",
                    tasks=[tasks["mixed"], tasks["repeat"]],
                    target=code,
                    selected=names,
                )
                call("qa/tidy/apply", ticket=preview["ticket"], confirmed=True)
            after = call("qa/tidy/compare", left=tasks["mixed"], right=tasks["repeat"])
            assert (
                after["exact"] == before["exact"]
                and after["positive"] == before["positive"]
            )
            assert not any(c["count"] for c in call("qa/book")["codes"])
            result[topic]["example"] = {
                "keys": key_examples,
                "raw": before["exact"],
                "mapped": after["mapped"],
                "positive": after["positive"],
            }
            print(topic, result[topic]["proposed"], result[topic]["unique"], flush=True)
    result["text"] = benchmark()
    embed = LocalEmbedder(
        cache_dir=HERE.parents[2] / "knowledge_base/.cache"
    ).cached_code_vectors
    result["semantic"] = benchmark(embed)
    result["transfer_text"] = benchmark(source="transfer.json")
    result["transfer_semantic"] = benchmark(embed, "transfer.json")
    for label in ("text", "semantic", "transfer_text", "transfer_semantic"):
        print(label, {k: x for k, x in result[label].items() if k != "detail"})
    (HERE / "results.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", "utf8"
    )


if __name__ == "__main__":
    evaluate()
