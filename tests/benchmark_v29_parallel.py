"""Offline scheduling probe. All speech and cleaning responses are doubles.

Specify --models to use cached Qwen/BGE for concurrent foreground reading.
Only --stress adds a synthetic fourth lane bypassing the fixture validation;
no product entry point accepts it. The probe never calls a cloud provider.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import tempfile
import threading
import time
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient

from paper_rag import backup, resources, review_jobs
from paper_rag.config import load_config
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.model_cache import default_cache_status
from paper_rag.transcription import ledger, qwen, service
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_jobs import API, PRICE, model, post, start, wait
from tests.test_review_pipeline import make_engine
from tests.test_v29_parallel import batch_preview, begin, settle, transcript

FILES = 6
LATENCY = 0.13


def trial(root, kind, limit, read, real=False):
    cache = Path("knowledge_base/.cache").resolve()
    if real:
        assert all(default_cache_status(cache).values())
    path = _write_test_config(root, cache if real else None)
    with ExitStack() as stack:
        if limit == 4:

            def four(value, count):
                assert value == 4 and count >= value
                return 4

            for module in (review_jobs, service):
                stack.enter_context(patch.object(module, "requested", four))
        if not real:
            stack.enter_context(patch.object(resources, "memory_pressure", return_value=False))
            stack.enter_context(patch.object(resources.Capacity, "_under_load", return_value=False))
        e = stack.enter_context(
            closing(DualKnowledgeEngine(load_config(path)) if real else make_engine(path))
        )
        model(e)
        docs = e.config.theory_dir
        (docs / "范围.txt").write_text("列车优惠限于市内线路，机场线除外。", encoding="utf8")
        (docs / "补记.txt").write_text("市内线路凭证半价。", encoding="utf8")
        assert not e.sync_theory().errors
        live = set()
        samples = []
        requests = []
        latencies = []
        lock = threading.Lock()

        def claim(identity, payload):
            with lock:
                assert identity not in live
                live.add(identity)
                samples.append(len(live))
                requests.append(payload)

        def release(identity):
            with lock:
                live.remove(identity)

        async def asr(data, *args, **kw):
            identity = hashlib.sha256(data).hexdigest()
            claim(identity, identity)
            await asyncio.sleep(LATENCY)
            release(identity)
            return transcript(identity[:3])

        def api(plan, batch, transport):
            claim(batch.path, json.dumps(batch.payload(), ensure_ascii=False))
            time.sleep(LATENCY)
            release(batch.path)
            batch.usage = dict(input_tokens=150, output_tokens=8, total_tokens=158)
            return []

        stack.enter_context(patch.object(qwen, "recognize", asr))
        stack.enter_context(patch.object(review_jobs, "_ask", api))
        project = "甲" if kind == "asr" else "Alpha"
        folder = e.config.primary_dir / project
        folder.mkdir(exist_ok=True)
        client = stack.enter_context(
            TestClient(
                create_app(engine=e),
                base_url="http://127.0.0.1",
                headers={"X-PaperRAG-Library": backup.workspace(e.config)},
            )
        )
        if kind == "asr":
            pv = batch_preview(client, root, FILES)
            assert pv["runnable_count"] == FILES
        else:
            body = dict(API, paths=[f"发言{n}.txt" for n in range(FILES)], parallelism=limit)
            for n, rel in enumerate(body["paths"]):
                (folder / rel).write_text(
                    f"说话人 1 00:00:12\\n第{n}组访谈。\\n说话人 2 00:00:28\\n我没有同意。", encoding="utf8"
                )
            post(client, "job_price", PRICE)
            pv = post(client, "job_preview", body)

        def lookup():
            t = time.perf_counter()
            hits = e.search_theory("市内线路优惠条件", top_k=2, rerank=True)
            assert any("除外" in h.content for h in hits)
            latencies.append(1000 * (time.perf_counter() - t))

        if read:
            lookup()
            latencies.clear()
        t = time.perf_counter()
        if kind == "asr":
            job = begin(client, pv, limit)
        else:
            job = start(client, body, pv)
        if read:
            for i in range(12):
                lookup()
                time.sleep(0.05)
        if kind == "asr":
            done = settle(client, job["task_id"])
            assert done["meta"]["done_count"] == FILES
            usage = ledger.load_entries(folder)
            assert len(usage) == FILES and sum(z["requests_sent"] for z in usage) == pv[
                "total_requests"
            ] == len(requests)
            units = sum(z["usage"]["total_tokens"] for z in usage)
        else:
            done = wait(client)
            assert done["done"] == done["total"] == pv["requests"] == len(requests)
            units = done["usage"]["total_tokens"]
        elapsed = time.perf_counter() - t
        assert not live
        assert max(samples) <= (1 if read else limit)
        if not real:
            assert max(samples) == (1 if read else limit)
        return dict(
            kind=kind,
            width=limit,
            read=read,
            models=real,
            peak=max(samples),
            seconds=round(elapsed, 3),
            calls=len(requests),
            tokens=units,
            payload=hashlib.sha256(json.dumps(sorted(requests)).encode()).hexdigest()[:12],
            lookup_ms=[round(x, 2) for x in latencies],
        )


if __name__ == "__main__":
    opts = argparse.ArgumentParser()
    opts.add_argument("--models", action="store_true")
    opts.add_argument("--stress", action="store_true")
    args = opts.parse_args()
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["PAPER_RAG_ASR_CRED_STORE"] = "memory"
    os.environ.pop("DASHSCOPE_API_KEY", None)
    for kind in ["api", "asr"]:
        receipts = set()
        for read in [True] if args.models else [False, True]:
            for width in range(1, 5 if args.stress else 4):
                with tempfile.TemporaryDirectory() as d:
                    r = trial(Path(d), kind, width, read, args.models)
                    print(json.dumps(r), flush=True)
                    receipts.add((r["calls"], r["tokens"], r["payload"]))
        assert len(receipts) == 1
