"""The question may itself be evidence. Ranking must preserve that distinction."""

from __future__ import annotations

from dataclasses import replace

import pytest
from starlette.testclient import TestClient

from paper_rag import evidence_order as order
from paper_rag.config import load_config
from paper_rag.store import SearchHit
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import _write_test_config
from tests.test_v27_compact_delivery import _isolated, _tools

Q = "临时通道是否已向居民开放？"
NEEDLE = order.question(Q)
EMPTY = "访谈提纲\n问题：" + Q
ANSWER = "临时通道并未向居民开放，获批后还要加装护栏。"


def hit(i, content, **extra):
    record = SearchHit(
        "primary",
        i,
        i,
        0,
        "问题提纲",
        "",
        "",
        f"记录{i}.md",
        "",
        "Alpha",
        "",
        "",
        "",
        content,
        1 / i,
        None,
        i,
        None,
        rerank_score=1 / i,
    )
    return replace(record, **extra)


@pytest.mark.parametrize(
    "tail",
    [
        ANSWER,
        "义务巡逻员可走临时通道。",
        "临时通道只在防汛时开放。",
        "临时通道是否已向居民开放？\n答：临时通道已经开放了一周。",
    ],
)
def test_exactly_one_relevant_candidate_moves_and_all_scores_remain(tail):
    rows = [hit(1, EMPTY), hit(2, "调查问卷 " + Q + "（待填写）"), hit(3, tail), hit(4, ANSWER)]
    before = [replace(h) for h in rows]
    stats = {}
    result = order.prefer_evidence(NEEDLE, rows, stats)
    assert result == [before[i] for i in (2, 0, 1, 3)]
    assert stats["leading_prompts"] == 2
    assert rows == before


@pytest.mark.parametrize(
    "first",
    [
        Q,
        Q + "受访者拒绝回答。",
        Q + "对。",
        Q + "\n（沉默二十秒）",
        Q + "没人答过。",
        Q + "提纲已撤回。",
        Q + "尚未收到回答。",
        Q + "不是，明天才开。",
        "采访者：" + Q,
        "确认未开放。" + Q + "待核问题。",
        "提纲尚未发出。" + Q,
        EMPTY + "否。",
        "问题：" + Q + "答：本月只允许巡逻人员通行。",
        "受访者回避了问题。" + EMPTY,
    ],
)
def test_no_reordering_of_real_utterances_answers_refusals_or_standalone_questions(first):
    rows = [hit(1, first), hit(2, ANSWER)]
    assert order.prefer_evidence(NEEDLE, rows) is rows


@pytest.mark.parametrize(
    "other",
    [
        dict(identifier_match=True),
        dict(kb="theory", project=""),
        dict(project="Bravo"),
        dict(review_version="active"),
        dict(segment_id="T-2"),
        dict(draft_basis="author"),
        dict(content="附近的高速公路已封闭。"),
        dict(content="为什么通道没有开放？"),
        dict(content="问题：临时通道如何设计"),
        dict(content="临时通道？待访谈。"),
    ],
)
def test_ordering_never_crosses_scopes_or_displaces_protected_hits(other):
    rows = [hit(1, EMPTY), replace(hit(2, ANSWER), **other), hit(3, ANSWER)]
    assert order.prefer_evidence(NEEDLE, rows) is rows
    rows[0].identifier_match = True
    assert order.prefer_evidence(NEEDLE, rows) is rows


def test_no_adjustment_for_documentary_or_exact_intent_and_off_switch(tmp_path):
    assert NEEDLE
    for query in (
        "提纲中" + Q,
        "访谈问题有哪些？",
        "当时怎么问的？",
        "哪个调查问卷上有这一问？",
        "临时通道",
        "问题设计是否合理？",
    ):
        assert not order.question(query)
    assert not order.question(Q, exact_phrase=Q)
    assert not order.question(Q, doc_filter="问卷")
    assert not order.question(Q, enabled=False)
    cfg = _write_test_config(tmp_path)
    assert load_config(cfg).retrieval.prefer_evidence
    value = cfg.read_text("utf8")
    extra = "prefer_evidence = false"
    value = (
        value.replace("[retrieval]", "[retrieval]\n" + extra)
        if "[retrieval]" in value
        else value + "\n[retrieval]\n" + extra + "\n"
    )
    cfg.write_text(value, "utf8")
    assert not load_config(cfg).retrieval.prefer_evidence


@pytest.mark.parametrize("kb", ["theory", "primary"])
def test_registered_search_both_connections_workbench_and_exact_lookup(tmp_path, kb):
    with _isolated(tmp_path) as e:
        folder = e.config.primary_dir / "Alpha"
        folder.mkdir()
        root = folder if kb == "primary" else e.config.theory_dir
        (root / "问题.txt").write_text(EMPTY, "utf8")
        (root / "依据.txt").write_text(ANSWER, "utf8")
        assert not e.sync_theory().errors and not e.sync_primary().errors
        params = dict(query=Q, top_k=1, mode="keyword", rerank=False)
        if kb == "primary":
            params.update(project="Alpha")
        search = getattr(e, "search_" + kb)
        stats = {}
        assert search(**params, timing_out=stats)[0].relative_path == "依据.txt"
        assert stats["leading_prompts"] == 1
        assert search(**params, exact_phrase=Q)[0].relative_path == "问题.txt"
        assert search(**params, doc_filter="问题.txt")[0].relative_path == "问题.txt"
        for project in (None, "Alpha"):
            fn = _tools(project)["search_" + kb]
            out = fn(**params)
            assert "依据.txt" in out and "问题.txt" not in out
            assert "问题.txt" in fn(**params, exact_phrase=Q)
        with TestClient(create_app(engine=e)) as client:
            for target in (kb, "all"):
                data = client.post("/api/search", json=dict(params, kb=target)).json()
                assert data["hits"][0]["relative_path"] == "依据.txt", data
                assert data["timing_ms"]["leading_prompts"] == 1
        e.config = replace(e.config, retrieval=replace(e.config.retrieval, prefer_evidence=False))
        assert search(**params)[0].relative_path == "问题.txt"


def test_reranked_top_one_preview_and_rescore_have_the_same_evidence_guard(tmp_path, monkeypatch):
    with _isolated(tmp_path) as engine:
        monkeypatch.setattr(engine.reranker, "score", lambda query, texts, **kw: [0.95, 0.87])
        preview = []
        ranked = engine._apply_rerank(
            Q, [hit(1, EMPTY), hit(2, ANSWER)], 1, evidence_query=NEEDLE, preview=preview.extend
        )
        assert ranked == preview
        assert ranked[0].content == ANSWER and ranked[0].rerank_score == 0.87


def test_only_a_fully_anchored_answer_may_move_ahead_of_an_explicit_empty_form():
    form=hit(1,EMPTY)
    published=hit(2,ANSWER,review_version="approved",segment_id="T-2",section="忠实校对稿")
    ordered=order.prefer_evidence(NEEDLE,[form,published])
    assert ordered[0] is published and ordered[1] is form
    for change in ({"review_stale":True},{"segment_id":""},{"review_version":""},
                   {"relative_path":form.relative_path},{"section":""},{"project":"Beta"},
                   {"draft_basis":"author"},{"content":EMPTY},{"content":Q}):
        hits=[form,replace(published,**change)]
        assert order.prefer_evidence(NEEDLE,hits) is hits
    first=[replace(published,content=EMPTY),hit(3,ANSWER)]
    assert order.prefer_evidence(NEEDLE,first) is first
