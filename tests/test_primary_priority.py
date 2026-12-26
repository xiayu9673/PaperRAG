"""Tests for primary-source four-tier evidence priority weighting in retrieval."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np
from starlette.testclient import TestClient

from paper_rag.config import PrimaryPriorityConfig, RetrievalConfig, load_config
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.ranking import (
    combine,
    finish_weak,
    primary_priority_weight,
    primary_source_tier,
    rank_primary_hits,
)
from paper_rag.store import SearchHit
from paper_rag.studio_db import StudioStore, is_fieldnotes_path, is_policy_path
from paper_rag.web_server import create_app


class _ConstantEmbedder:
    model_name = "test-embedder"
    dim = 4
    is_loaded = True

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        arr = np.ones((len(texts), self.dim), dtype=np.float32)
        arr /= np.linalg.norm(arr, axis=1, keepdims=True)
        return arr

    def embed_query(self, query: str) -> np.ndarray:
        vec = np.ones((self.dim,), dtype=np.float32)
        return vec / np.linalg.norm(vec)


class _FixedReranker:
    model_name = "test-reranker"
    is_loaded = True

    def __init__(self, score_map: dict[str, float] | None = None, default: float = 0.70):
        self.score_map = score_map or {}
        self.default = default

    def score(self, query: str, documents: list[str]) -> list[float]:
        out = []
        for doc in documents:
            matched = self.default
            for token, val in self.score_map.items():
                if token in doc:
                    matched = val
                    break
            out.append(matched)
        return out


def _make_hit(
    *,
    kb: str = "primary",
    doc_id: int = 1,
    chunk_index: int = 0,
    project: str = "江村",
    relative_path: str = "01_访谈转录/访谈A.txt",
    score: float = 0.015,
    rerank_score: float | None = 0.70,
    review_version: str = "",
) -> SearchHit:
    return SearchHit(
        kb=kb,
        chunk_id=doc_id * 100 + chunk_index,
        doc_id=doc_id,
        chunk_index=chunk_index,
        title=Path(relative_path).stem,
        author="",
        source_path=f"/tmp/{relative_path}",
        relative_path=relative_path,
        topic="",
        project=project,
        sub_kb=relative_path.rpartition("/")[0],
        section="",
        location="L1",
        content="江村水系治理与企业合作记录",
        score=score,
        vector_score=0.8,
        bm25_rank=1,
        vector_rank=1,
        rerank_score=rerank_score,
        review_version=review_version,
    )


class PrimaryPriorityUnitTests(unittest.TestCase):
    def test_path_helpers(self) -> None:
        self.assertTrue(is_policy_path("03_政策与档案/红头文件.pdf"))
        self.assertTrue(is_policy_path("政策与档案/2025/统计台账.md"))
        self.assertFalse(is_policy_path("02_田野笔记/政策与档案备忘.md"))

        self.assertTrue(is_fieldnotes_path("02_田野笔记/2026-08-14日志.md"))
        self.assertTrue(is_fieldnotes_path("田野笔记/江村/观察记录.txt"))
        self.assertFalse(is_fieldnotes_path("01_访谈转录/田野笔记讨论.txt"))

    def test_four_tier_classification_and_theory_isolation(self) -> None:
        cfg = PrimaryPriorityConfig()
        cleaned = {("江村", "01_访谈转录/韦江婷.json")}

        policy_hit = _make_hit(doc_id=1, relative_path="03_政策与档案/规划文件.pdf")
        notes_hit = _make_hit(doc_id=2, relative_path="02_田野笔记/走访记录.md")
        cleaned_via_db = _make_hit(doc_id=3, relative_path="01_访谈转录/韦江婷.json")
        cleaned_via_rev = _make_hit(
            doc_id=4, relative_path="01_访谈转录/访谈B.json", review_version="rev-001"
        )
        raw_hit = _make_hit(doc_id=5, relative_path="01_访谈转录/未清洗.json")
        theory_policy_like = _make_hit(
            kb="theory", doc_id=6, project="", relative_path="03_政策与档案/理论文献.pdf"
        )

        self.assertEqual(primary_source_tier(policy_hit, cleaned), "policy")
        self.assertEqual(primary_source_tier(notes_hit, cleaned), "fieldnotes")
        self.assertEqual(primary_source_tier(cleaned_via_db, cleaned), "cleaned_transcript")
        self.assertEqual(primary_source_tier(cleaned_via_rev, set()), "cleaned_transcript")
        self.assertEqual(primary_source_tier(raw_hit, cleaned), "raw_transcript")
        self.assertEqual(primary_source_tier(theory_policy_like, cleaned), "")

        self.assertAlmostEqual(primary_priority_weight(policy_hit, cfg, cleaned), 1.15)
        self.assertAlmostEqual(primary_priority_weight(notes_hit, cfg, cleaned), 1.08)
        self.assertAlmostEqual(primary_priority_weight(cleaned_via_db, cfg, cleaned), 1.03)
        self.assertAlmostEqual(primary_priority_weight(raw_hit, cfg, cleaned), 1.00)
        self.assertAlmostEqual(primary_priority_weight(theory_policy_like, cfg, cleaned), 1.00)

        disabled_cfg = PrimaryPriorityConfig(enabled=False)
        self.assertAlmostEqual(primary_priority_weight(policy_hit, disabled_cfg, cleaned), 1.00)

    def test_combine_orders_four_tiers_and_respects_relevance_bound(self) -> None:
        cfg = PrimaryPriorityConfig()
        cleaned = {("江村", "01_访谈转录/已清洗.json")}

        # Equal raw rerank_score: must strictly sort as policy > fieldnotes > cleaned > raw
        raw_h = _make_hit(doc_id=1, relative_path="01_访谈转录/未清洗.json", rerank_score=0.70)
        cleaned_h = _make_hit(doc_id=2, relative_path="01_访谈转录/已清洗.json", rerank_score=0.70)
        notes_h = _make_hit(doc_id=3, relative_path="02_田野笔记/田野记录.md", rerank_score=0.70)
        policy_h = _make_hit(doc_id=4, relative_path="03_政策与档案/政策文件.md", rerank_score=0.70)

        ranked = combine({"primary": [raw_h, cleaned_h, notes_h, policy_h]}, top_k=4, priority_cfg=cfg, cleaned_keys=cleaned)
        self.assertEqual([h.doc_id for h in ranked], [4, 3, 2, 1])
        # Raw rerank_score must remain unmutated
        self.assertTrue(all(h.rerank_score == 0.70 for h in ranked))

        # Bounded boost: a much more relevant raw transcript (0.95) still beats a weak policy chunk (0.50 * 1.15 = 0.575)
        strong_raw = _make_hit(doc_id=10, relative_path="01_访谈转录/高相关.json", rerank_score=0.95)
        weak_policy = _make_hit(doc_id=11, relative_path="03_政策与档案/低相关.md", rerank_score=0.50)
        bounded = combine({"primary": [weak_policy, strong_raw]}, top_k=2, priority_cfg=cfg, cleaned_keys=cleaned)
        self.assertEqual([h.doc_id for h in bounded], [10, 11])

    def test_rank_primary_hits_non_rerank_and_finish_weak(self) -> None:
        cfg = PrimaryPriorityConfig()
        cleaned = {("江村", "01_访谈转录/已清洗.json")}
        hits = [
            _make_hit(doc_id=1, relative_path="01_访谈转录/未清洗.json", score=0.015, rerank_score=None),
            _make_hit(doc_id=2, relative_path="01_访谈转录/已清洗.json", score=0.015, rerank_score=None),
            _make_hit(doc_id=3, relative_path="02_田野笔记/田野.md", score=0.015, rerank_score=None),
            _make_hit(doc_id=4, relative_path="03_政策与档案/档案.md", score=0.015, rerank_score=None),
        ]
        ordered = rank_primary_hits(hits, cfg, cleaned)
        self.assertEqual([h.doc_id for h in ordered], [4, 3, 2, 1])

        # finish_weak promotion honors priority weighting
        base = [_make_hit(doc_id=1, relative_path="01_访谈转录/未清洗.json", rerank_score=0.30)]
        focused = [_make_hit(doc_id=4, relative_path="03_政策与档案/档案.md", rerank_score=0.28)]
        # 0.28 * 1.15 = 0.322 > 0.30, and 0.28 > max(0.025, 0, 0.15 * 0.30)
        promoted = finish_weak(list(base), focused, top_k=2, mode="hybrid", priority_cfg=cfg, cleaned_keys=cleaned)
        self.assertEqual([h.doc_id for h in promoted], [4, 1])

    def test_config_loading_and_studio_cleaned_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg_file = tmp_path / "config.toml"
            cfg_file.write_text(
                """
[retrieval]
vector_weight = 0.65
bm25_weight = 0.35
rrf_k = 60

[retrieval.primary_priority]
enabled = true
policy_weight = 1.25
fieldnotes_weight = 1.12
cleaned_transcript_weight = 1.05
raw_transcript_weight = 0.98
""".strip(),
                encoding="utf-8",
            )
            cfg = load_config(cfg_file)
            pp = cfg.retrieval.primary_priority
            self.assertTrue(pp.enabled)
            self.assertAlmostEqual(pp.policy_weight, 1.25)
            self.assertAlmostEqual(pp.fieldnotes_weight, 1.12)
            self.assertAlmostEqual(pp.cleaned_transcript_weight, 1.05)
            self.assertAlmostEqual(pp.raw_transcript_weight, 0.98)

            studio = StudioStore(tmp_path / "studio.db")
            try:
                studio.upsert_annotation(
                    kb="primary",
                    project="江村",
                    relative_path="01_访谈转录/标注已清洗.txt",
                    clean_status="cleaned",
                )
                # Insert an active review_document with approved cleaning_proposal (not yet published)
                with studio._conn:
                    studio._conn.execute(
                        """INSERT INTO review_documents
                           (project, relative_path, version, digest, segments_json, progress_json, published_id, published_json, created_at, active)
                           VALUES ('江村', '01_访谈转录/提案已批.json', 'v1', 'd1', '[]', '{}', '', '', '2026-12-24T00:00:00Z', 1)"""
                    )
                    studio._conn.execute(
                        """INSERT INTO cleaning_proposals
                           (project, relative_path, proposal_type, original_text, proposed_text, status, created_by, created_at, version, metadata_json)
                           VALUES ('江村', '01_访谈转录/提案已批.json', 'asr_entity', '蓝振', '蓝镇', 'approved', 'ai', '2026-12-24T00:00:00Z', 'v1', '{}')"""
                    )
                    studio._conn.execute(
                        """INSERT INTO review_documents
                           (project, relative_path, version, digest, segments_json, progress_json, published_id, published_json, created_at, active)
                           VALUES ('江村', '01_访谈转录/仅待审.json', 'v2', 'd2', '[]', '{}', '', '', '2026-12-24T00:00:00Z', 1)"""
                    )
                    studio._conn.execute(
                        """INSERT INTO cleaning_proposals
                           (project, relative_path, proposal_type, original_text, proposed_text, status, created_by, created_at, version, metadata_json)
                           VALUES ('江村', '01_访谈转录/仅待审.json', 'asr_entity', 'a', 'b', 'pending', 'ai', '2026-12-24T00:00:00Z', 'v2', '{}')"""
                    )
                keys = studio.cleaned_primary_keys(project="江村")
                self.assertIn(("江村", "01_访谈转录/标注已清洗.txt"), keys)
                self.assertIn(("江村", "01_访谈转录/提案已批.json"), keys)
                self.assertNotIn(("江村", "01_访谈转录/仅待审.json"), keys)
            finally:
                studio.close()

    def test_engine_end_to_end_primary_priority_rerank_and_non_rerank(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_file = root / "config.toml"
            cfg_file.write_text(
                """
[paths]
theory_dir = "theory"
primary_dir = "primary"
index_dir = "index"
model_cache_dir = "cache"

[retrieval.primary_priority]
enabled = true
policy_weight = 1.15
fieldnotes_weight = 1.08
cleaned_transcript_weight = 1.03
raw_transcript_weight = 1.00
""".strip(),
                encoding="utf-8",
            )
            proj = root / "primary" / "江村"
            (proj / "03_政策与档案").mkdir(parents=True)
            (proj / "02_田野笔记").mkdir(parents=True)
            (proj / "01_访谈转录").mkdir(parents=True)

            body = "江村水系生态治理与集体资产盘活机制分析。"
            (proj / "03_政策与档案" / "政策文件.md").write_text(body, encoding="utf-8")
            (proj / "02_田野笔记" / "田野观察.md").write_text(body, encoding="utf-8")
            (proj / "01_访谈转录" / "已清洗访谈.txt").write_text(body, encoding="utf-8")
            (proj / "01_访谈转录" / "未清洗访谈.txt").write_text(body, encoding="utf-8")

            cfg = load_config(cfg_file)
            engine = DualKnowledgeEngine(
                cfg,
                embedder=_ConstantEmbedder(),
                reranker=_FixedReranker(default=0.72),
            )
            try:
                engine.sync_primary(project="江村")
                engine.studio_store.upsert_annotation(
                    kb="primary",
                    project="江村",
                    relative_path="01_访谈转录/已清洗访谈.txt",
                    clean_status="cleaned",
                )

                expected_order = [
                    "03_政策与档案/政策文件.md",
                    "02_田野笔记/田野观察.md",
                    "01_访谈转录/已清洗访谈.txt",
                    "01_访谈转录/未清洗访谈.txt",
                ]

                # 1. With reranker enabled
                hits_rr = engine.search_primary("江村水系生态治理", project="江村", top_k=4, rerank=True)
                self.assertEqual([h.relative_path for h in hits_rr], expected_order)

                # 2. Without reranker (RRF / hybrid recall path)
                hits_no_rr = engine.search_primary("江村水系生态治理", project="江村", top_k=4, rerank=False)
                self.assertEqual([h.relative_path for h in hits_no_rr], expected_order)

                with TestClient(create_app(engine=engine)) as client:
                    def search(kb, mode):
                        response = client.post("/api/search", json=dict(
                            kb=kb, query="江村水系生态治理", project="江村", mode=mode, top_k=8, rerank=False,
                        ))
                        self.assertEqual(response.status_code, 200)
                        return [(h["kb"], h["relative_path"], h["score"]) for h in response.json()["hits"]]

                    for mode in ("hybrid", "semantic", "keyword"):
                        self.assertEqual(search("all", mode), search("primary", mode))
                        self.assertEqual([h[1] for h in search("all", mode)], expected_order)
                    for n in (1, 2):
                        (cfg.theory_dir / f"理论{n}.txt").write_text(body, encoding="utf8")
                    engine.sync_theory()
                    for enabled in (True, False):
                        if not enabled:
                            cfg_file.write_text(cfg_file.read_text("utf8").replace("enabled = true", "enabled = false"),
                                                encoding="utf8")
                            engine.reload_config_if_changed()
                            self.assertFalse(engine.config.retrieval.primary_priority.enabled)
                        for mode in ("hybrid", "semantic", "keyword"):
                            combined = search("all", mode)
                            for kb in ("theory", "primary"):
                                self.assertEqual([h for h in combined if h[0] == kb], search(kb, mode))
                            if not enabled:
                                self.assertEqual(combined, sorted(combined, key=lambda h: -h[2]))
            finally:
                engine.close()


if __name__ == "__main__":
    unittest.main()
