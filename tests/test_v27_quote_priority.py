"""Fictional quotations. Ranking is a review aid, never an attribution decision."""

from __future__ import annotations

import base64
import json

import pytest

from paper_rag.feedback import InputProblem
from paper_rag.research import verification
from paper_rag.research.quote_priority import classify, quote_summary, select_quotes
from tests.test_backup import library as library
from tests.test_evidence_workbench import Studio
from tests.test_research_notebook import connection
from tests.test_research_scope import scoped as scoped, tools
from tests.test_review_core import review as review
from tests.test_v27_anchors import md, word_bytes
from tests.test_v27_link_integrity import decide, document

TOOL = "audit_manuscript_citations"


@pytest.mark.parametrize("prose", [
    '他说“缓”。', '他答：“不行”[1]', '受访者说：“没同意”（访谈编号 A02）',
    '“缓”[1]', '“缓”［1，3］', '“缓”①', '“缓”[^注]', '“缓”（林禾，2017）',
    '“缓”（访谈编号 A02）', 'A02：「缓」', '“缓”，他回答。', '答："缓"', '“缓”²',
    '[^注]: 现场“缓”。',
])
def test_brief_turns_and_markers(prose):
    p, = md(prose)["paragraphs"]
    q, = p["quotes"]
    assert classify(p, q)[0] == "strong"


@pytest.mark.parametrize("phrase", ["多元共治", "民富村穷", "学术圣地", "先整理、后发展"])
def test_same_short_phrase_as_label_citation_speech_and_claim(phrase):
    p, = md(
        f"关注“{phrase}”。对方回答“{phrase}”。另一处“{phrase}”[2]。作者提出“{phrase}”。"
    )["paragraphs"]
    assert [classify(p, q)[0] for q in p["quotes"]] == ["concept", "strong", "strong", "possible"]
    assert classify(p, p["quotes"][0], binding=True)[0] == "bound"
    assert classify(p, p["quotes"][0], ledger=True)[0] == "bound"


@pytest.mark.parametrize("reply", ["没有表决", "尚未执行", "不同意", "我同意", "否", "通过了", "同意。"])
def test_unmarked_brief_statement_remains_visible(reply):
    p, = md(f"“{reply}”")["paragraphs"]
    assert classify(p, p["quotes"][0])[0] == "possible"


@pytest.mark.parametrize("delimiter", ["。", "，"])
def test_next_speaker_introduces_the_next_occurrence(delimiter):
    p, = md(f"当地推广“多元共治”{delimiter}他说：“多元共治”。")["paragraphs"]
    assert [classify(p, q)[0] for q in p["quotes"]] == ["concept", "strong"]


def test_stable_groups_legacy_and_invalid_view():
    rows = [
        {"status": "short_term"}, {"quote_priority": "possible"},
        {"in_ledger": True}, {"quote_priority": "strong"}, {"status": "unavailable"},
    ]
    assert quote_summary(rows) == dict(bound=1, strong=1, possible=2, concept=1)
    assert select_quotes(rows) == [rows[i] for i in (2, 3, 1, 4)]
    assert select_quotes(rows, "likely") == rows[1:]
    assert select_quotes(rows, "all") == rows and rows[0]["status"] == "short_term"
    with pytest.raises(InputProblem):
        select_quotes(rows, "everything")


@pytest.mark.parametrize("reverse", [False, True])
def test_short_answer_and_term_in_same_paragraph_in_either_order(scoped, tmp_path, monkeypatch, reverse):
    s = scoped
    (s.roots["primary"] / "记录.md").write_text("不行。没同意。", "utf8")
    other = s.engine.config.primary_dir / "乙"
    other.mkdir(exist_ok=True)
    (other / "其他项目.md").write_text("不行。没同意。", "utf8")
    assert not s.engine.sync_primary().errors
    lines = ['这里用“不行”一词。', '他答：“不行”[1]。']
    if reverse:
        lines.reverse()
    paper = tmp_path / "稿件.md"
    paper.write_text("".join(lines) + '\n受访者说：“没同意”（访谈编号 A02）。\n“不行”。', "utf8")
    lookups = []
    original = verification._elsewhere

    def track(cat, quote, *args, **kw):
        lookups.append((cat.kb, quote))
        return original(cat, quote, *args, **kw)

    monkeypatch.setattr(verification, "_elsewhere", track)
    call, _ = tools(s)
    result = call(TOOL, file_path=str(paper), section="quotes")
    assert result["quote_view"] == "all" and result["quote_count"] == 4
    assert result["quote_summary"] == dict(bound=0, strong=2, possible=1, concept=1)
    a, b, answer, repeat = result["quotes"]
    term, reply = (b, a) if reverse else (a, b)
    assert term["offset"] != reply["offset"] and term["quote"] == reply["quote"]
    assert term["status"] == "short_term" and "relative_path" not in term
    assert all(q["source_match"] and q["status"] == "kb_exact_match" for q in (reply, answer, repeat))
    assert not any(q["verified"] for q in result["quotes"])
    assert lookups.count(("primary", "不行")) == lookups.count(("theory", "不行")) == 1
    assert "其他项目" not in str(result)


def test_docx_word_note_offsets_do_not_promote_every_term(library):
    engine, client, _ = library
    studio = Studio(client, engine.config)
    book = studio.call("research/create", title="合成注释")["id"]
    draft = word_bytes(
        "正文中的“简”与“短”。[^1] 另一处“简”[~2]。",
        definitions={1: "原笔记“缓”。"}, endnotes={2: "补记“留”。"},
    )
    report = studio.call("research/audit", book=book,
                         document=dict(suffix=".docx", data=base64.b64encode(draft).decode()))
    low, first, second, foot, end = report["quotes"]
    assert low["quote_priority"] == "concept" and low["status"] == "short_term"
    assert first["quote_priority"] == second["quote_priority"] == "strong"
    assert foot["note_kind"] == "footnote" and end["note_kind"] == "endnote"
    assert all(q["status"] != "short_term" for q in (first, second, foot, end))
    assert report["quote_summary"] == dict(bound=0, strong=4, possible=0, concept=1)


def test_studio_views_ledger_mask_pagination_and_grant(library):
    engine, client, _ = library
    path = engine.config.primary_dir / "Alpha" / "访谈甲.md"
    path.write_text("稳妥。没同意。", "utf8")
    assert not engine.sync_primary().errors
    studio = Studio(client, engine.config)
    book = studio.call("research/create", title="合成视图")["id"]
    key = studio.save(path.name, "稳妥", edition="original")
    uid = studio.call("research/propose", book=book, kind="claim", request_id="offer",
                      data=dict(title="审议", statement="未同意", evidence=[dict(id=key)]))["id"]
    decide(studio, book, uid)
    lines = ['“说法仍需核对。”', '这里称为“近邻治理模式”。', '受访者说：“没同意”。',
             '稿中提到“稳妥”。'] + ['他答：“没同意”。'] * 12
    report = studio.call("research/audit", book=book, mask=["没同意", "访谈甲"],
                         document=document("\n".join(lines)))
    assert report["quote_summary"] == dict(bound=1, strong=13, possible=1, concept=1)
    assert report["quotes"][3]["entry"] == uid
    assert "没同意" not in str(report) and "访谈甲" not in str(report)
    read = connection(client, studio, book, readonly=True, manuscript=report["version"])
    params = dict(section="quotes", version=report["version"], max_bytes=3200)
    initial = read(TOOL, **params)
    assert initial["quote_view"] == "all" and initial["total"] == len(lines)
    assert initial["next_cursor"] and initial["quotes"] == report["quotes"][:len(initial["quotes"])]
    for view in ("priority", "likely", "all"):
        page = read(TOOL, **params, quote_view=view)
        assert page["quote_view"] == view and page["quote_summary"] == report["quote_summary"]
        found = []
        while True:
            assert "没同意" not in str(page) and "访谈甲" not in str(page)
            found.extend(page["quotes"])
            if not page["next_cursor"]:
                break
            page = read(TOOL, **params, quote_view=view, cursor=page["next_cursor"])
        assert found == select_quotes(report["quotes"], view)
        assert found[0]["paragraph"] == (4 if view == "priority" else 1)
        assert len(found) == (16 if view == "all" else 15)
    assert not read(TOOL, **params, quote_view="likely", cursor=initial["next_cursor"])["ok"]
    studio.call("research/revoke")
    assert not read(TOOL, **params, quote_view="all")["authorized"]


def test_direct_default_priority_and_explicit_views(scoped, tmp_path):
    file = tmp_path / "稿件.md"
    file.write_text('“有一部分居民尚未参加。”\n采用“邻里”概念。又有“先整理、后发展”。\n他答：“缓”。', encoding="utf8")
    call, fns = tools(scoped)
    options = dict(file_path=str(file))
    for kwargs, view, expected in [
        ({}, "priority", [3, 1]), ({"section": "quotes"}, "all", [1, 2, 2, 3]),
        ({"quote_view": "all"}, "all", [1, 2, 2, 3]),
        ({"section": "quotes", "quote_view": "likely"}, "likely", [1, 3]),
        ({"section": "quotes", "quote_view": "priority"}, "priority", [3, 1]),
    ]:
        result = call(TOOL, **options, **kwargs)
        assert result["quote_view"] == view
        assert [q["paragraph"] for q in result["quotes"]] == expected
    assert not json.loads(fns[TOOL](**options, quote_view="wrong"))["ok"]
