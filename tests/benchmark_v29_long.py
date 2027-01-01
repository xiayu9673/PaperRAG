"""Reproducible, offline theory-paper comparison on fictional sources only.

Each setting receives 50 complete paragraphs for BGE. No reserve or query
expansion. A separate control measures the normal, unmodified engine path.
The controlled comparison keeps the long-recall route available regardless of
incidental system pressure. Operational fallback is tested separately.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from paper_rag.chunker import TextChunk
from paper_rag.config import load_config
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.model_cache import default_cache_status
from tests.test_rag_pipeline import _write_test_config

# No phrases from a production library. Two opposing accounts per subject.
PROBES = [
    ("夜渡", "谁能免票过河", "本乡登记的中学生凭卡减免", "走读生的监护人仍买全票"),
    ("托育", "假期是否照常收托", "七月增设轮值班", "八月装修停收婴幼儿"),
    ("电灌", "谁承担抽水开支", "先由村社垫支电费", "秋收后种植户按亩归还"),
    ("巡访", "独居老人多久见到社工", "名册要求每周入户", "偏远点雨季只有电话联络"),
    ("助餐", "餐费减免是否覆盖全体居民", "高龄对象每日补两元", "随迁人员未列入资助范围"),
    ("旧改", "楼梯改造是否如期交工", "四月验收了第一栋", "其余两栋因招标流标推迟"),
    ("校车", "课后还有没有车接孩子", "平日加开一趟接送专线", "周五提前放学家长自行接送"),
    ("保洁", "中标后是否全部转包", "公司直接雇用常住工", "转运单独委托第三方"),
    ("河堤", "防洪工程何时开始实际动工", "三月监理记录第一根桩入土", "二月剪彩时尚未进场"),
    ("农险", "受灾以后都拿到了赔偿吗", "果树损失已逐笔转账", "未投保的棚户未获赔付"),
    ("驿站", "寄递末端由什么人负责", "村邮员签收运单", "西坡组改由商店代领"),
    ("借阅", "图书是否准许带出阅览室", "普通读物可凭卡外借", "地方志孤本限室内查阅"),
]
TOWNS = ("河岸乡", "林桥镇")
PLANS = ("off", "chapters", "windows")


def fixture(engine):
    cases = []
    for i, (topic, q, yes, no) in enumerate(PROBES):
        for j, place in enumerate(TOWNS):
            k = i * 2 + j
            question = f"{place}的{topic}安排，{q}？"
            name = f"记录{k:02}.txt"
            other = f"附卷{k:02}.txt"
            needed = ((name, 6), (name, 18), (other, 11))
            cases.append((question, needed))
            for duplicate in [False, True]:
                filename = other if duplicate else name
                texts = []
                for p in range(24):
                    season = ("春季", "暑期", "入秋", "岁末")[p // 6]
                    if p % 3 == 0:
                        row = f"{place}{topic}工作交流材料。{season}拟研究{q}，现征求各组建议。"
                    elif p % 3 == 1:
                        alt = PROBES[(k + p + 1) % len(PROBES)][0]
                        row = f"{season}巡查还关注{alt}、登记名册更新及现场人员配置，附有签到单。"
                    else:
                        row = f"{place}第{p + 1}组的{topic}座谈纪要单列于工作汇编，方案仍待表决。"
                    if not duplicate and p == 6:
                        row = f"{place}办理{topic}的回执载明，{yes}。核对过签收单。"
                    if not duplicate and p == 18:
                        row = f"更正适用期。{place}{topic}材料只覆盖本年度{season}抽查，不含上年。"
                    if duplicate and p == 11:
                        row = f"另一份关于{place}{topic}的实地记录提醒，{no}。"
                    texts.append(row + f"第{p + 1}条。")
                path = engine.config.theory_dir / filename
                path.write_text("\n".join(texts), encoding="utf8")
                chunks = [
                    TextChunk(
                        p,
                        t,
                        ("" if k % 2 else f"第{1 + p // 6}节"),
                        f"第{p + 1}行",
                        line_start=p + 1,
                        line_end=p + 1,
                    )
                    for p, t in enumerate(texts)
                ]
                engine.theory_store.upsert_document(
                    source_path=str(path),
                    relative_path=filename,
                    file_hash=sha256(path.read_bytes()).hexdigest(),
                    file_mtime=path.stat().st_mtime,
                    title=filename,
                    author="",
                    topic="",
                    project="",
                    page_count=0,
                    warnings=[],
                    chunks=chunks,
                    embeddings=engine.embedder.embed_documents(texts),
                )
    return cases


def measure(e, cases):
    with patch("paper_rag.long_recall.memory_pressure", return_value=False):
        for n, (query, needed) in enumerate(cases):
            for plan in PLANS[n % 3 :] + PLANS[: n % 3]:
                e.theory_store.retrieval_cfg = replace(e.config.retrieval, long_recall=plan)
                start = time.monotonic()
                hits = e.search_theory(query, rerank=False, top_k=50, defer_evidence=True, reserve=[])
                elapsed = time.monotonic() - start

                def ranks(data):
                    ids = [(h.relative_path, h.chunk_index) for h in data]
                    return [ids.index(k) + 1 if k in ids else None for k in needed]

                raw = ranks(hits)
                first20 = e.search_theory(query, rerank=False, top_k=20, defer_evidence=True)
                native = ranks(first20)
                diversity = len({h.relative_path for h in first20[:5]})
                assert len(hits) == 50 and len({h.chunk_id for h in hits}) == 50
                stats = {}
                final = e._apply_rerank(query, hits, 20, stats=stats)
                assert len(final) == 20 and stats["rerank_candidates"] == 50
                assert all(h.rerank_score is not None for h in final)
                bound = e.search_theory(query, rerank=False, top_k=20, doc_filter=needed[0][0])
                assert all(h.relative_path == needed[0][0] for h in bound)
                print(
                    json.dumps(
                        dict(
                            case=n,
                            mode=plan,
                            recall=raw,
                            native=native,
                            diversity=diversity,
                            final=ranks(final),
                            scoped=ranks(bound)[:2],
                            recall_ms=round(elapsed * 1000, 3),
                        )
                    ),
                    flush=True,
                )


if __name__ == "__main__":
    cache = Path("knowledge_base/.cache").resolve()
    os.environ["HF_HUB_OFFLINE"] = "1"
    assert all(default_cache_status(cache).values())
    with tempfile.TemporaryDirectory() as tmp:
        cfg = load_config(_write_test_config(Path(tmp), cache))
        with closing(DualKnowledgeEngine(cfg)) as e:
            measure(e, fixture(e))
