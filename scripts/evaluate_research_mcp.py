"""Deterministic tool-use comparison, with synthetic materials only.

This is a transport/attribution test, not an LLM judgement or a measure of
human research quality. Run as python -m scripts.evaluate_research_mcp.
"""

import json
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from paper_rag import mcp_server
from paper_rag.review_core import ReviewCore
from paper_rag.review_index import ReviewIndex
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_core import write
from tests.test_review_pipeline import make_engine


def example(engine, review, index, reverse):
    project = "合成试点"
    (engine.config.primary_dir / project).mkdir(exist_ok=True)
    rows = []
    for i in range(24):
        speaker = "采访者" if i % 4 == 0 else "受访者"
        quote = f"第{i + 1}次开会仍需各村签字。"
        ref = f"材料{i + 1:02d}.txt"
        text = f"{speaker}：{quote}\n记录员：如实记录当日情况。"
        if i % 4 == 1:
            # Exact words twice by the same speaker: without an occurrence the source
            # is not uniquely attributable, even though text and speaker match.
            text += f"\n{speaker}：{quote}"
        _, state, _ = write(review, text, ref, project)
        review.handle("confirm", state)
        rows.append(dict(quote=quote, relative_path=ref, speaker_hint="受访者"))
    assert not engine.sync_primary().errors
    index.refresh(project)
    return project, rows[::-1] if reverse else rows


def run(reverse=False):
    with tempfile.TemporaryDirectory() as root:
        engine = make_engine(_write_test_config(Path(root)))
        core = ReviewCore(engine)
        index = ReviewIndex(engine, core)
        results = {}
        try:
            project, items = example(engine, core, index, reverse)
            with (
                patch.object(mcp_server, "_engine", engine),
                patch.object(mcp_server, "_review_bundle", (engine, core, index)),
            ):
                for mode in "ABC":
                    api = mcp_server.create_server(project if mode == "C" else None)
                    tools = {t.name: t.fn for t in api._tool_manager.list_tools()}
                    lengths = []

                    def request(name, **params):
                        text = tools[name](**params)
                        lengths.append(len(text.encode()))
                        return text

                    started = time.perf_counter()
                    if mode == "A":
                        listing = json.loads(request("list_primary_sources", project=project))
                        corpus = "\n".join(
                            request(
                                "read_document_excerpt",
                                kb="primary",
                                doc_id=r["confirmed_doc_id"],
                                edition="confirmed",
                                review_version=r["confirmed_review_version"],
                            )
                            for r in listing["documents"]
                        )
                        decisions = [x["quote"] in corpus for x in items]
                    elif mode == "B":
                        decisions = []
                        for item in items:
                            hits = request(
                                "search_primary",
                                query=item["quote"],
                                doc_filter=item["relative_path"],
                                project=project,
                                mode="keyword",
                                exact_phrase=item["quote"],
                                edition="confirmed",
                                rerank=False,
                            )
                            decisions.append(item["speaker_hint"] + "：" + item["quote"] in hits)
                    else:
                        decisions = []
                        cursor = None
                        while True:
                            reply = json.loads(request("verify_quotes", quotes=items, cursor=cursor))
                            decisions.extend(x["verified"] for x in reply["results"])
                            cursor = reply["next_cursor"]
                            if cursor is None:
                                break
                    assert len(decisions) == len(items)
                    expected = [(int(x["relative_path"][2:4]) - 1) % 4 >= 2 for x in items]
                    results[mode] = dict(
                        calls=len(lengths),
                        bytes=sum(lengths),
                        over_10KiB=sum(x > 10240 for x in lengths),
                        false_accepts=sum(a and not b for a, b in zip(decisions, expected)),
                        missed=sum(b and not a for a, b in zip(decisions, expected)),
                        accepted=sum(decisions),
                        elapsed_ms=round((time.perf_counter() - started) * 1000),
                    )
        finally:
            index.close()
            engine.close()
    return results


if __name__ == "__main__":
    print(json.dumps([run(), run(True)], indent=2))
