"""Reproduce selection and ordering with isolated local libraries, without a model API."""

import json
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from paper_rag.embedder import LocalEmbedder
from paper_rag.evidence_routes import Evidence
from paper_rag.review_core import ReviewCore
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "evaluation"), str(HERE.parent / "curation")]
from evaluate import benchmark
from protocol import ORDERS, TOPICS, material
from replay import panel


def attach(engine, project, topic, order):
    panel(engine, project, topic, order)
    api = Evidence(engine, ReviewCore(engine))
    result = api.handle("open", {"project": project})
    scope = {k: result[k] for k in ("project", "space_id", "generation")}

    def call(action, **kw):
        return api.handle("qa/" + action, {**scope, **kw})

    (task,) = call("ai/list")["tasks"]
    return call, task["id"]


def replay(topic, order):
    with (
        tempfile.TemporaryDirectory() as temp,
        closing(make_engine(_write_test_config(Path(temp)))) as engine,
    ):
        call, task = attach(engine, "Trial", topic, order)
        data = call("ai/focus", task=task)
        assert data["available"] == data["total"] == 60
        source = material(topic, order)
        by_group = {row["group"]: row for row in data["rows"]}
        assert all(by_group[i]["text"] == x["text"] for i, x in enumerate(source, 1))
        choices = [x["id"] for i, x in enumerate(source, 1) if by_group[i]["priority"]]
        probe = [
            x["id"]
            for i, x in enumerate(source, 1)
            if "按来源抽查" in by_group[i]["flags"]
        ]
        return {"priority": choices, "sample": probe}


def depth(bench):
    def count(tag, k):
        return sum(
            kind == tag and pos is not None and pos <= k
            for kind, _, pos, _ in bench["detail"]
        )

    return {str(k): [count("近义", k), count("对照", k)] for k in (10, 20, 80)}


def run():
    scores = json.loads((HERE.parent / "evaluation/metrics.json").read_text())["scores"]
    frames = {}
    for topic in TOPICS:
        for order in ORDERS:
            f = replay(topic, order)
            expected = next(
                x for x in scores if x["topic"] == topic and x["order"] == order
            )
            f["missed"] = expected["counter"]["missed"]
            f["found"] = sorted(set(f["priority"]) & set(f["missed"]))
            frames[topic + "-" + order] = f
    old = json.loads((HERE.parent / "curation/results.json").read_text())
    compare = {}
    model = LocalEmbedder(
        cache_dir=HERE.parents[2] / "knowledge_base/.cache"
    ).cached_code_vectors
    for name, path in [
        ("", "pairs.json"),
        ("transfer_", "transfer.json"),
        ("relocation_", str(HERE / "pairs.json")),
    ]:
        for fn, key in [(None, "text"), (model, "semantic")]:
            entry = name + key
            b = benchmark(fn, path)
            compare[entry] = {
                "previous": depth(old[entry]) if entry in old else None,
                "current": depth(b),
                "total": b["returned"],
                "positions": b["detail"],
            }
    result = {"focus": frames, "ranking": compare}
    (HERE / "results.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", "utf8"
    )
    print(
        "queue / hits",
        sum(len(p["priority"]) for p in frames.values()),
        sum(len(p["found"]) for p in frames.values()),
    )
    for label, out in compare.items():
        print(label, out["previous"], out["current"])


if __name__ == "__main__":
    run()
