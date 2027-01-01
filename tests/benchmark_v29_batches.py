"""End-to-end, offline transcript delivery check for either side of the upgrade.

Use only synthetic structured transcripts. The 'agent' is a bridge client and
the 'api' a deterministic in-process transport. No claim about ASR quality,
model judgement, actual token consumption or network latency is implied.
"""

from __future__ import annotations

import json
import re
import tempfile
from contextlib import closing
from pathlib import Path
from time import perf_counter

from starlette.testclient import TestClient

from paper_rag.web_server import create_app
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_jobs import (
    AGENT,
    API,
    PRICE,
    credentials,
    model,
    post,
    start,
    wait,
)
from tests.test_review_pipeline import make_engine


# A transcript with twelve known, pre-positioned placeholders and protected
# replies shared by all turn lengths. The participant language is synthetic.
def corpus():
    parts = []
    for i in range(1200):
        line = "青何村。嗯。没有同意。不能确定。" if i % 100 == 0 else f"核对第{i:04}项，仍须查阅原始材料。"
        parts.append(line.ljust(20, "哦"))
    raw = "".join(parts)
    assert len(raw) == 24000
    return raw


def trial(engine, method, width):
    # Construct the gold coordinates before packaging or invoking any tool.
    text = corpus()
    folder = engine.config.primary_dir / "Alpha"
    folder.mkdir(exist_ok=True)
    turns = [
        dict(text=text[pos : pos + width], speaker="说话人1", start_ms=i * 1200, end_ms=i * 1200 + 1000)
        for i, pos in enumerate(range(0, len(text), width))
    ]
    path = folder / f"fixture-{method}-{width}.json"
    data = json.dumps(dict(time_unit="ms", sentences=turns), ensure_ascii=False).encode()
    path.write_bytes(data)
    delivered = []
    sizes = []

    def suggestions(batch):
        if batch["stage"] != "逐段校对":
            return []
        edits = []
        for row in batch["segments"]:
            delivered.append(row["text"])
            edits.extend(
                dict(
                    segment_id=row["segment_id"],
                    type="entity",
                    target="corrected",
                    original="青何村",
                    suggestion="青河村",
                    start=m.start(),
                    reason="合成定位样本",
                )
                for m in re.finditer("青何村", row["text"])
            )
        return edits

    def fake(**kw):
        messages = kw["messages"]
        sizes.append(len(json.dumps(messages, ensure_ascii=False).encode()))
        return json.dumps({"proposals": suggestions(json.loads(messages[1]["content"]))}, ensure_ascii=False)

    with TestClient(
        create_app(engine=engine, llm_transport_override=fake), base_url="http://127.0.0.1"
    ) as client:
        if method == "api":
            post(client, "job_price", PRICE)
        req = dict(AGENT if method == "agent" else API, paths=[path.name])
        begin = perf_counter()
        p = post(client, "job_preview", req)
        preview = perf_counter()
        job = start(client, req, p)
        if method == "agent":
            auth, code = credentials(job)

            def tool(name, **opts):
                return post(client, "bridge", dict(**auth, tool=name, **opts))

            grant = tool("claim_review_task", code=code)
            for number in range(1, grant["total"] + 1):
                batch = tool("get_review_batch")
                assert batch["batch_id"] == number
                context = tool("get_review_context", batch_id=number)
                terms = tool("lookup_review_terms", batch_id=number)
                size = sum(
                    len(json.dumps(item, ensure_ascii=False).encode()) for item in (batch, context, terms)
                )
                if "largest_request_bytes" in p:
                    assert size <= p["largest_request_bytes"] <= p["input_bytes_limit"]
                sizes.append(size)
                tool("submit_review_proposals", batch_id=number, proposals=suggestions(batch))
            tool("finish_review_task")
        else:
            wait(client)
        result = post(client, "job_record", dict(project="Alpha", id=job["job"]["id"]))["job"]
        end = perf_counter()
        assert result["status"] == "done" and result["done"] == result["total"] == p["checks"] + p[
            "batches"
        ] == len(sizes)
        doc = post(client, "open", dict(project="Alpha", rel_path=path.name))
        assert len(doc["segments"]) == len(turns)
        assert "".join(delivered) == text and result["chars_sent"] == p["chars"] == len(text)
        assert not doc["confirmed"] and path.read_bytes() == data
        by_id = {s["id"]: i for i, s in enumerate(doc["segments"])}
        gold = {i for i in range(0, len(text), 2000)}
        returned = set()
        for prop in doc["proposals"]:
            assert prop["status"] == "pending"
            i = by_id[prop["segment_id"]]
            row = doc["segments"][i]
            assert row["speaker"] == "说话人1" and row["start"] == turns[i]["start_ms"] / 1000
            assert prop["original"] == "青何村" and prop["suggestion"] == "青河村"
            returned.add(i * width + prop["start"])
        assert returned == gold and len(returned) == len(doc["proposals"]) == 12
        assert all(s["original"] == s["corrected"] == s["readable"] for s in doc["segments"])
        return dict(
            recipe=p.get("batch_version", 1),
            method=method,
            width=width,
            turns=len(turns),
            chars=p["chars"],
            batches=p["batches"],
            checks=p["checks"],
            checked=len(returned),
            misplaced=len(returned - gold),
            missed=len(gold - returned),
            messages_bytes=sum(sizes),
            preview_ms=round((preview - begin) * 1000, 1),
            local_total_ms=round((end - begin) * 1000, 1),
            tokens=result.get("usage"),
            provider_calls=0,
            amount_charged=0,
        )


def run(tmp):
    with closing(make_engine(_write_test_config(tmp))) as engine:
        model(engine)
        for width in (20, 40, 80, 200):
            for method in ("agent", "api"):
                print(json.dumps(trial(engine, method, width)), flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        run(Path(directory))
