"""Offline, synthetic warm/idle/resume measurement with real local models.

Run from the checkout with --seconds 900 1800 3600 for real idle periods.
A pressure-triggered early release is measured as such, never as a timeout.
This trial never downloads models or opens a production library.
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path

from paper_rag.config import load_config
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.model_cache import default_cache_status
from paper_rag.resources import memory_pressure
from tests.test_rag_pipeline import _write_test_config


def run(folder, cache, durations):
    try:
        import psutil  # Measurement only. Not needed in the application.
    except ImportError:
        raise SystemExit("此诊断需要在测试环境安装 psutil。工作台无需此依赖。") from None
    assert all(default_cache_status(cache).values())
    os.environ["HF_HUB_OFFLINE"] = "1"
    cfg = load_config(_write_test_config(folder, cache))
    runner = psutil.Process()

    def usage():
        return (runner.memory_info().rss >> 20, psutil.swap_memory().used >> 20)

    def emit(**values):
        print(json.dumps(dict(**values, at=round(time.time()), current=usage())), flush=True)

    with closing(DualKnowledgeEngine(cfg)) as e:
        models = (e.embedder, e.reranker)
        for n, body in enumerate(
            ("码头已获批，尚未恢复夜航。", "登记乘客仅为常住居民。", "补充台账记载三张退票。")
        ):
            (cfg.theory_dir / f"{n}.txt").write_text(body, encoding="utf8")
        assert not e.sync_theory().errors

        def query(tag):
            start = time.perf_counter()
            a = e.search_theory("恢复夜航了吗 " + tag, top_k=3, rerank=True)
            first = time.perf_counter()
            b = e.search_theory("乘客和退票 " + tag, top_k=3, rerank=True)
            assert any("尚未恢复" in h.content for h in a) and any("三张退票" in h.content for h in b)
            assert all(h.rerank_score is not None for h in a + b)
            return [round((x - start) * 1000, 2) for x in (first, time.perf_counter())]

        emit(event="ready", models=[m.model_name for m in models])
        for ix, wait in enumerate(durations):
            for model in models:
                model.update_idle_unload_seconds(wait)
            peak = list(usage())
            stop = threading.Event()

            def sample(peak=peak, stop=stop):
                while not stop.wait(0.1):
                    peak[:] = map(max, peak, usage())

            meter = threading.Thread(target=sample, daemon=True)
            meter.start()
            try:
                start_up = query(f"启用{ix}")
                warm = query(f"成组{ix}")
                since = time.monotonic()
                counts = [m.load_count for m in models]
                emit(event="begin", seconds=wait, start_ms=start_up, warm_ms=warm, loads=counts)
                observed = False
                release = {}
                while True:
                    elapsed = time.monotonic() - since
                    active = [m.is_loaded for m in models]
                    for i, on in enumerate(active):
                        if not on and i not in release:
                            release[i] = [round(elapsed, 2), models[i].release_reason]
                    if not observed and elapsed >= wait - min(5, wait * 0.4):
                        emit(event="before_deadline", seconds=wait, loaded=active, elapsed=round(elapsed, 2))
                        observed = True
                    if not any(active) or elapsed >= wait + 5:
                        break
                    stop.wait(min(2 if wait >= 60 else 0.04, max(0.04, wait - elapsed)))
                result = query(f"接续{ix}")
                emit(
                    event="resume",
                    seconds=wait,
                    elapsed=round(elapsed, 2),
                    release=release,
                    resume_ms=result,
                    reloads=[m.load_count - n for m, n in zip(models, counts)],
                    peak=peak,
                    memory_pressure=memory_pressure(),
                )
            finally:
                stop.set()
                meter.join(2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=int, nargs="+", default=[3])
    opts = parser.parse_args()
    if not all(v > 0 for v in opts.seconds):
        parser.error("Idle intervals must be positive")
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp), Path("knowledge_base/.cache").resolve(), opts.seconds)
