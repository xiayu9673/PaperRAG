"""Offline, synthetic long papers. Keep source-level and passage-level recall distinct.

Run from an isolated checkout after preparing the project's two local models.
The same fixture can be run against a different checkout via PYTHONPATH.
There is no client, paid API, personal config or external document here.
"""

from __future__ import annotations

import json
import tempfile
import time
from contextlib import closing
from pathlib import Path

from paper_rag import __version__
from paper_rag.config import load_config
from paper_rag.indexer import DualKnowledgeEngine
from tests.test_rag_pipeline import _write_test_config

# Each topic has a claim near the beginning of a long paper, a qualification
# at the end, and an independent counterexample in a short source.
CASES = [
    (
        "临时供水",
        "水站在旱季是否对所有住户免费送水？",
        "旱季供水试点免收居民水费。",
        "仅免公共取水点水费，送水上门另计运费。",
        "两户居民保留了旱季上门送水的运费收据。",
    ),
    (
        "议事程序",
        "观察员有没有最终投票权？",
        "讨论会首次邀请观察员列席并发言。",
        "观察员能提问和列席，但没有表决权。",
        "另一区域的观察员经选举取得临时表决权。",
    ),
    (
        "夜间门诊",
        "就诊增长能否归因于延长服务时间？",
        "夜间门诊延时后，登记的诊疗人次显著增长。",
        "邻近诊所同期停诊，缺少患者来源记录，不能排除分流。",
        "对照点同期也出现就诊增加，但开放时长未变。",
    ),
    (
        "助餐费用",
        "餐券是已经发放还是只完成了审批？",
        "申请人名单已获审批，拟下月发放助餐券。",
        "预算下达前未发券，账面批准数不得作为发放数。",
        "另一站点已发出三张餐券并取得签收凭证。",
    ),
]
FILLER = (
    "研究记录将案例背景、材料来源与时间顺序分开记载。各地办事办法不尽相同，需要对照原始台账。"
    "本段描述研究者如何选取观察地点、安排访谈并检查统计口径。样本的代表性仍待核实。"
)


def fixture(root):
    rows = []
    for i, (topic, question, claim, caveat, exception) in enumerate(CASES):
        long, short = f"研究{i}.md", f"补记{i}.md"
        parts = [f"# {topic}的比较研究", "## 试点", claim]
        for chapter in range(1, 8):
            parts.append(f"## 方法附录 {chapter}")
            parts.extend(f"第{chapter}章第{j}节。{FILLER}" for j in range(12))
        parts.extend(["## 适用条件", topic + "。" + caveat])
        (root / long).write_text("\n\n".join(parts), "utf8")
        (root / short).write_text("# 补充访谈\n\n" + exception, "utf8")
        (root / f"旁证{i}.txt").write_text(topic + "。" + question + " 这是研究提纲，暂无材料作答。", "utf8")
        rows.append((question, [(long, claim), (long, caveat), (short, exception)]))
    return rows


def measure(root):
    path = _write_test_config(root, Path("knowledge_base/.cache").resolve())
    path.write_text(
        path.read_text("utf8")
        .replace("chunk_size = 240", "chunk_size = 750")
        .replace("chunk_overlap = 40", "chunk_overlap = 120", 1),
        "utf8",
    )
    config = load_config(path)
    with closing(DualKnowledgeEngine(config)) as engine:
        tasks = fixture(engine.config.theory_dir)
        result = engine.sync_theory()
        assert not result.errors and len(result.added) == len(tasks) * 3
        reports = []
        for n, (query, gold) in enumerate(tasks):
            metrics = {}
            started = time.perf_counter()
            hits = engine.search_theory(query, top_k=20, mode="hybrid", rerank=True, timing_out=metrics)
            duration = time.perf_counter() - started
            ranks = [
                next((k for k, h in enumerate(hits, 1) if h.relative_path == rel and text in h.content), None)
                for rel, text in gold
            ]
            for h in hits:
                assert (engine.config.theory_dir / h.relative_path).is_file()
            repeated = {}
            more = engine.search_theory(query, top_k=20, mode="hybrid", rerank=True, timing_out=repeated)
            assert [(h.relative_path, h.chunk_index) for h in hits] == [
                (h.relative_path, h.chunk_index) for h in more
            ]
            reports.append(
                dict(
                    case=n + 1,
                    ranks=ranks,
                    found=sum(x is not None for x in ranks),
                    prompt_first=bool(hits and "这是研究提纲，暂无材料作答" in hits[0].content),
                    top5_sources=len({h.relative_path for h in hits[:5]}),
                    first_ms=round(duration * 1000, 2),
                    repeated_ms=repeated["total_ms"],
                    rerank_ms=metrics["rerank_ms"],
                    candidates=metrics["candidates"],
                )
            )
        print(
            json.dumps(
                dict(
                    version=__version__,
                    recall_hits=sum(r["found"] for r in reports),
                    required=len(tasks) * 3,
                    reports=reports,
                ),
                indent=2,
            ),
            flush=True,
        )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        measure(Path(tmp))
