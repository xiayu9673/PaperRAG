"""Reproducible offline release checks. No user corpus, service or API credentials."""
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pymupdf

from paper_rag.config import load_config
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.local_ocr import locate_batch_page
from paper_rag.reranker import LocalReranker
from paper_rag.scan_pages import PageCache
from paper_rag.store import SearchHit, tokenize_for_fts
from paper_rag.studio_db import StudioStore
from tests.test_rag_pipeline import _write_test_config


def cases():
    yield "hybrid", False, "村集体为什么先垫付了修渠的工程款？", (
        "年度村集体工作报告列举了教育、文化、卫生、巡查等事项，作为历史资料收录。"
        "村里讨论工程款的结算程序，审计、报销和村务公开按月开展。"
    ), {
        1: "村集体先垫付了修渠的工程款，因为财政补助还没到账。",
        4: "村集体决定由村委会垫付水渠施工款，以免错过春灌。",
        7: "修渠的工程款先用村集体积累资金，等县里拨款后结算。",
        12: "工人急着结账，上级的专项补助还没有拨下来，村集体只好先垫付修渠的工程款。",
        20: "修渠时资金短缺，村集体就临时垫付了施工队的工程款。",
    }
    yield "semantic", False, "谁承担了灌溉系统的费用？", "田野笔记记载当地手工生产、日常生活、节庆礼仪等方面的习惯。", {
        0: "村民们自己出钱修了引水渠。", 1: "村里的水利站支付了机井改造的开支。",
        4: "渠道维修由集体出资。", 6: "财政专项资金支付了农田水利开支。", 7: "村民集资打了两口井。",
    }
    yield "hybrid", True, "基层干部如何应对上级考核压力？", (
        "基层干部撰写年度工作总结，列举本地教育和公共卫生情况，县级各部门日常工作考核结果按月公示。"
    ), {
        0: "基层干部在上级考核压力下选择性执行。", 1: "上级考核压力促使基层干部加班。",
        4: "面对考核压力，干部用台账应付上级检查。", 6: "村干部主动简化考核流程。", 7: "村干部靠相互协调应对上级压力。",
    }


def ranking(root):
    engine = DualKnowledgeEngine(load_config(_write_test_config(root)))
    model = engine.reranker = LocalReranker(cache_dir=Path("knowledge_base/.cache").resolve(), idle_unload_seconds=0)
    try:
        model.warmup()
        for mode, dual, question, filler, answers in cases():
            tokenize_for_fts(question)
            hits = []
            for i in range(60 if dual else 30):
                prefix = (str(i) + filler * 24)[:425 if 12 in answers else 410]
                content = (prefix + answers.get(i, "本节为目录索引。") + filler * 10)[:550]
                kb = "primary" if dual and i % 2 else "theory"
                hits.append(SearchHit(kb, i, i, i, "", "", "", "", "", "", "", "", "", content, 1/(100+i),
                                      None, None, None))
            start = time.perf_counter()
            for kb in ("theory", "primary"):
                pool = [h for h in hits if h.kb == kb]
                if pool:
                    scores = model.score(question, [h.content for h in pool])
                    for hit, score in zip(pool, scores, strict=True):
                        hit.rerank_score = round(score, 4)
            base = time.perf_counter() - start
            old = [h.doc_id for h in sorted(hits, key=lambda h: -h.rerank_score)[:5]]
            for hit in hits:
                hit.rerank_score = None
            stats = {}
            start = time.perf_counter()
            result = engine._apply_rerank(question, hits, 10, mode=mode, stats=stats)
            new = time.perf_counter() - start
            first = [h.doc_id for h in result[:5]]
            start = time.perf_counter()
            repeat = engine._apply_rerank(question, hits, 10, mode=mode, stats=stats)
            cached = time.perf_counter() - start
            print(f"RANK {mode} dual={dual} n={len(hits)}->{stats['rerank_candidates']} "
                  f"seconds={base:.3f}->{new:.3f} repeat={cached:.4f} top5={old}->{first}")
            assert first == [h.doc_id for h in repeat[:5]]
            assert stats["cached_scores"] == stats["rerank_candidates"] == len(hits)
            assert first == old
            assert len(set(first) & set(answers)) >= 4
    finally:
        engine.close()


def locate(root):
    db = StudioStore(root / "studio.db")
    try:
        start = time.perf_counter()
        result = locate_batch_page(root / "scan.pdf", page_start=1, page_end=3, phrase="Westbank",
                                   snippet="Westbank canal repairs and funding report", cache_dir=root / "vision",
                                   page_cache=PageCache(db, "theory", "", "scan.pdf"))
        result["seconds"] = round(time.perf_counter() - start, 4)
        print("PAGE", json.dumps(result, ensure_ascii=True))
        assert result["matched"] and result["page"] == 2
        assert result["cached"] == (sys.argv[1] == "repeat")
    finally:
        db.close()


def run():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        with pymupdf.open() as target:
            for i in range(3):
                with pymupdf.open() as source:
                    page = source.new_page()
                    title = "Westbank canal repairs and funding report" if i == 1 else "Township district statistics"
                    page.insert_text((40, 100), title, fontsize=21)
                    page.insert_text((40, 153), "Annual records, community budget and survey", fontsize=18)
                    target.new_page().insert_image(page.rect, stream=page.get_pixmap().tobytes())
            target.save(root / "scan.pdf")
        for stage in ("first", "repeat"):
            subprocess.run([sys.executable, "-m", "tests.benchmark_local_search", stage, folder], check=True)
        ranking(root)


if __name__ == "__main__":
    if len(sys.argv) == 3:
        locate(Path(sys.argv[2]))
    else:
        run()
        subprocess.run([sys.executable, "-u", "-m", "tests.rc_offline_clients"], check=True, timeout=480)
