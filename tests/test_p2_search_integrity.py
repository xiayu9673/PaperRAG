"""Isolation and positive controls for large-project retrieval. Synthetic sources only."""
from contextlib import closing
from pathlib import Path

import pymupdf
import pytest

from paper_rag import review_batch
from paper_rag.feedback import explain
from paper_rag.research import reading
from paper_rag.research.catalog import Catalog, Scope
from paper_rag.review_index import ReviewIndex
from paper_rag.store import _single_identifier
from tests.test_review_batch import draft
from tests.test_review_core import review  # noqa: F401


def test_unexpected_ocr_error_is_still_private():
    msg = explain(RuntimeError("private-source.pdf"), "ocr")
    assert "安装" in msg and "private" not in msg


@pytest.mark.parametrize("edition", ["auto", "confirmed", "original"])
def test_exact_candidate_uses_correct_index_and_rechecks_revocation(review, edition):
    e = review.engine
    path, _ = draft(review, "甲.txt", "滨河社区")
    draft(review, "甲.txt", "滨河社区", project="乙")
    assert not e.sync_primary().errors
    with closing(ReviewIndex(e, review)) as idx:
        s = Scope(e, review, idx, "甲")
        item, = review_batch.preview(review, idx, "甲")["items"]
        assert review_batch.publish_item(review, idx, dict(item, project="甲", confirmed=True))["indexed"]

        def lookup(term):
            return reading.search(s.catalog("primary"), term, mode="keyword",
                                  exact_phrase=term, edition=edition, rerank=False)["hits"]
        assert bool(lookup("滨河社区")) == (edition != "original")
        assert bool(lookup("清合社区")) == (edition == "original")
        opened = review.handle("open", dict(project="甲", rel_path=path.name))
        review.handle("unconfirm", dict(project="甲", rel_path=path.name, version=opened["version"]))
        assert not lookup("滨河社区")
        assert bool(lookup("清合社区")) == (edition != "confirmed")


def test_exact_no_truncation_substrings_unicode_and_replacement(review, monkeypatch):
    e = review.engine
    root = e.config.primary_dir / "甲"
    for n in range(90):
        (root / f"{n}.md").write_text(f"索引材料 {n} 页。", encoding="utf8")
    f = root / "纪要.md"
    f.write_text("甲地同意 KX-8742A 部分。Straße 河岸记录。", encoding="utf8")
    (e.config.primary_dir / "乙" / f.name).write_text("项目乙 KX-8742A 从未同意。", encoding="utf8")
    assert not e.sync_primary().errors
    seen = []
    original = Catalog.inspect

    def audit(self, rel, *args, **kw):
        seen.append((self.project, rel))
        return original(self, rel, *args, **kw)

    monkeypatch.setattr(Catalog, "inspect", audit)
    with closing(ReviewIndex(e, review)) as idx:
        s = Scope(e, review, idx, "甲")

        def find(q, exact=True):
            return reading.search(s.catalog("primary"), q, mode="keyword",
                                  exact_phrase=q if exact else None, rerank=False)["hits"]
        for query in ("8742", "X-874", "STRAẞE", "岸记"):
            assert [h["relative_path"] for h in find(query)] == [f.name]
        assert set(seen) == {("甲", f.name)}
        assert find("KX-8742A", False)
        f.write_text("换稿后没有编号。", encoding="utf8")
        assert not find("8742")
        assert not any(h["relative_path"] == f.name for h in find("KX-8742A", False))
        f.unlink()
        assert not find("岸记")


def test_large_catalog_skips_changed_and_linked_sources(review, tmp_path):
    e = review.engine
    root = e.config.primary_dir / "甲"
    for i in range(70):
        (root / f"{i}.md").write_text(f"共同议事 第{i}份。", encoding="utf8")
    assert not e.sync_primary().errors
    for i in range(60):
        (root / f"{i}.md").unlink()
    if hasattr(Path, "symlink_to"):
        try:
            (root / "1.md").symlink_to(root / "62.md")
        except OSError:
            pass
    with closing(ReviewIndex(e, review)) as idx:
        s = Scope(e, review, idx, "甲")
        for exact in (None, "共同议事"):
            result = reading.search(s.catalog("primary"), "共同议事", top_k=6,
                                    mode="keyword", exact_phrase=exact, rerank=False, max_bytes=32000)
            assert result["skipped"]["unavailable"] == 60 and len(result["hits"]) == 6
            assert all(int(Path(h["relative_path"]).stem) >= 60 for h in result["hits"])


@pytest.mark.parametrize("mode", ["keyword", "hybrid", "semantic"])
def test_pdf_same_text_different_drawing_and_metadata(review, mode):
    e = review.engine
    root = e.config.theory_dir
    for name, color in [("A", (1, 0, 0)), ("B", (0, 0, 1)), ("C", (0, 0, 1))]:
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((50, 50), "Canal signature and approval evidence." * 2)
            page.draw_rect((100, 150, 300, 205), color=color, fill=color)
            doc.set_metadata({"title": "Example " + name})
            doc.save(root / (name + ".pdf"))
    assert not e.sync_theory().errors
    def search(**kw):
        return e.search_theory("Canal", mode=mode, rerank=False, **kw)

    paths = {h.relative_path for h in search()}
    assert "A.pdf" in paths and len(paths) == 2
    for name in ("A.pdf", "B.pdf", "C.pdf"):
        assert {h.relative_path for h in search(doc_filter=name)} == {name}


@pytest.mark.parametrize("code", ["JH-497B", "W_501", "R2026-37", "〔2025〕27号"])
def test_identifier_preserved_without_faking_scores(review, monkeypatch, code):
    e = review.engine
    project = e.config.primary_dir / "甲"
    for n in range(40):
        (project / f"访谈{n}.md").write_text(f"修渠费用 讨论修渠费用 第{n}份。", encoding="utf8")
    (project / "真.md").write_text("表决结论 " + code + "。", encoding="utf8")
    (project / "长号.md").write_text("修渠费用 " + code + "15。", encoding="utf8")
    (e.config.primary_dir / "乙" / "真.md").write_text("跨库 " + code + "。", encoding="utf8")
    assert not e.sync_primary().errors
    seen = []

    def score(query, texts):
        seen.extend(texts)
        return [.1 if "表决结论" in text else .99 for text in texts]
    monkeypatch.setattr(e.reranker, "score", score)
    q = code + " 修渠费用"
    assert _single_identifier(q) == code.lower()
    hits = e.search_primary(q, project="甲", rerank=True, top_k=3)
    assert any("表决结论" in t for t in seen) and all("跨库" not in t for t in seen)
    assert hits[0].relative_path == "真.md" and hits[0].rerank_score == .1
    assert len(hits) == 3 and all(h.project == "甲" for h in hits)
    assert not any(h.relative_path == "真.md" for h in e.search_primary(
        q, project="甲", exclude_doc_filter="真.md", rerank=False))
    assert not any(h.relative_path == "真.md" for h in e.search_primary(
        q, project="甲", exact_phrase="修渠费用", rerank=False))


def test_multiple_codes_or_multiple_sources_have_no_unique_priority(review):
    assert _single_identifier("2026 年 12 月 5G 进展") is None
    assert _single_identifier("比较 GL45 与 GL46 的成本") is None
    e = review.engine
    root = e.config.primary_dir / "甲"
    for n in range(2):
        (root / f"{n}.md").write_text(f"GL45 新村道路 版本 {n}。", encoding="utf8")
    assert not e.sync_primary().errors
    hits = e.search_primary("GL45 道路", project="甲", mode="keyword", rerank=False)
    assert len(hits) == 2 and not any(h.identifier_match for h in hits)
