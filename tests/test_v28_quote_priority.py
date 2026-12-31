"""Synthetic case reports. A review cue is local to one occurrence, never proof."""

from __future__ import annotations

from collections import Counter

import pytest

from paper_rag.research.quote_priority import classify, quote_summary, select_quotes
from tests.test_research_scope import scoped as scoped, tools
from tests.test_review_core import review as review
from tests.test_v27_anchors import md, word_bytes

TOOL = "audit_manuscript_citations"


def level(line):
    paragraph, = md(line)["paragraphs"]
    quote, = paragraph["quotes"]
    return classify(paragraph, quote)[0]


@pytest.mark.parametrize("line", [
    "项目组关注“共治”。", "简称“街区共治”。", "又称为“单元协作”。", "试行“联席协商”。", "推广“一网通办”。",
    "形成“上下联动左右协同”的格局。", "建设“县乡村三级联动网”。",
    "街道开展“2025年邻里互助节”。", "建设“未来社区2030”。",
    "引入“Open Village”。", "采用“AI+基层协同治理”。",
    "推进“社区共建 (Co-design)”。", "建设“智慧河岸2026计划”。",
    "实施“社区服务（2026版）”。",
    "“海棠·2026”落户新城。", "“2025·江岸同行”已有后续。", "重访“2025江岸·花市”。",
    "“Open City 2025”项目。", "“中国制造2025”战略。", "“2025年城市服务工程”。",
    "采用“IT Services”。", "实行“一户一档”。",
])
def test_names_need_no_automatic_lookup(line):
    assert level(line) == "concept"


@pytest.mark.parametrize("line", [
    "“同意”", "“知道”", "“好，照办”", "“嗯，行”", "“去过”", "“是的”", "“没撤回”", "“并非全村”",
    "“否决”", "“反对”", "“只有一组参加”", "“仅北岸”", "“部分完成”", "“暂缓”",
    "“大家已经签字同意”", "“撤回申请”", "“只登记”", "“只读了一遍”",
    "“12户”", "“０户”", "“三户”", "“十万元”", "“零”", "“三分之一”", "“五成”",
    "“两次”", "“2025”", "“2025年”", "“2025年5月”", "“2025年开工”", "“2019年才搬迁”",
    "“总额2025元”", "“已拨付2025”", "“1.2%”", "“No”", "“I disagree”", "“Not approved”",
    "反例是“空跑”。", "另有“限时”的例外。", "研究者提出“联席协商”。",
    "“并未动工”的说法。", "“没有补贴”这一概念。", "“不能开工”这一模式。", "“2025年停工”",
    "“只有五人”这个标签。", "“12户”的概念。", "“二十万元”这一提法。", "“未来得及”", "“尚未来过”",
    "“2025年停工”一词。", "“2025年开工”这项观点。", "“2025年3月停工”。", "“2025·12户”。",
    "“事实上去年未动工”这一概念。", "“2025年停工”项目。", "“2025年收成120吨”计划。",
    "“十人缺席”", "“三户同意”", "“十万元到账”", "“约三百”", "“五亩地”", "“一半左右”",
    "“取消”", "“叫停”", "“2025·停工”",
])
def test_replies_numbers_and_exceptions_need_review(line):
    assert level(line) == "possible"


@pytest.mark.parametrize("line", [
    "“邻里互助”（访谈编码 Z-12）。", "林主任称“照办”。", "“照办”，负责人称。", "“邻里互助”〔Z-12〕。", "“邻里互助”[7]。",
    "“邻里互助”（周水，2023）。", "“邻里互助”——访谈 Z12。", "（访谈 Z12）“邻里互助”。",
    "F-07 “邻里互助”。", "受访者甲称“邻里互助”。", "据口述记录，“邻里互助”。",
    "村民形容为“邻里互助”。", "“邻里互助”，村支书解释道。", "答：“邻里互助”一词。",
    "甲：“邻里互助”模式。", "小组长坦言“未来社区2030”。", "“Open Village”①",
    "“AI+基层协同治理”[^a]", "引用“Open Village”。",
    "“江水·2025”（受访者甲）。", "Z02 称“Open City 2025”。", "“2025年停工”[3]。",
    "“街区共建”——访谈记录A02。", "据[3]“街区共建”。", "[^来源]“街区共建”。",
    "“街区共建”——访谈编号 017。", "采访编码 017 “街区共建”。",
])
def test_speaker_or_source_outranks_a_short_name(line):
    assert level(line) == "strong"


# Fixed case text and a manually specified key. Each line is a distinct
# occurrence, including both uses of the same names in different roles.
# Replaying on 6f80c6e returned 18/24 labels and 8/16 review items.
LABELS = [
    "将“议事”列入议程。", "试点“轮值召集”。", "推行“按需服务”。",
    "探索“多方共建”。", "设立“议题池”。", "开展“邻里协商”。",
    "依托“社区公共服务网络”。", "建设“邻里互助服务中心”。",
    "推出“街巷协商议事平台”。", "完善“志愿服务积分制度”。",
    "鼓励“居民自主协商议事”。", "探索“多方联动协同治理”。",
    "搭建“线上线下双向沟通”渠道。", "形成“社区资源共享清单”。",
    "采用“Open Village”。", "引入“Street Lab”。", "开设“City Forum”。",
    "设计“Civic Hub”。", "推行“AI+社区资源共享”。", "创建“GIS街区服务地图”。",
    "举办“2024年居民议事节”。", "启动“社区服务2025计划”。",
    "实施“绿色街区2030”。", "打造“社区共建（2026版）”。",
]
REVIEW = [
    "“仍未开会”", "他答：“邻里协商”。", "“只试过一次”", "“三户”",
    "“部分同意”", "“2.5万元”", "“2024年开工”", "“Not approved”",
    "“North Gate”[3]。", "“社区服务2025计划”（访谈 B04）。",
    "受访者甲称“轮值召集”。", "（访谈 Z12）“Open Village”。",
    "B-03 “居民自主协商议事”。", "“反对”", "唯一的反例是“退出”。", "“没有”",
]


@pytest.mark.parametrize("suffix", [".docx", ".md"])
def test_high_noise_case_all_views_and_counts(scoped, tmp_path, suffix):
    lines = LABELS + REVIEW
    paper = tmp_path / ("匿名社区案例" + suffix)
    raw = word_bytes(*lines, definitions={}, table=(8, 26)) if suffix == ".docx" else "\n".join(lines).encode()
    paper.write_bytes(raw)
    call, _ = tools(scoped)
    options = dict(file_path=str(paper), max_bytes=60000)
    priority = call(TOOL, **options)
    likely = call(TOOL, section="quotes", quote_view="likely", **options)
    complete = call(TOOL, section="quotes", **options)
    reviews = list(range(len(LABELS) + 1, len(lines) + 1))
    assert [r["paragraph"] for r in likely["quotes"]] == reviews
    assert [r["paragraph"] for r in complete["quotes"]] == list(range(1, len(lines) + 1))
    assert priority["quotes"] == sorted(likely["quotes"], key=lambda r: r["quote_priority"] != "strong")
    assert priority["non_short_quote_count"] == len(REVIEW)
    for result in (priority, likely, complete):
        assert result["total"] == len(result["quotes"]) and not result["next_cursor"]
        assert result["quote_count"] == len(lines)
        assert result["quote_summary"] == dict(bound=0, strong=6, possible=10, concept=24)
        assert result["counts"] == Counter(q["status"] for q in complete["quotes"])
    assert all(q["status"] == "short_term" and not q["source_match"] for q in complete["quotes"][:len(LABELS)])
    assert all(q["status"] != "short_term" for q in likely["quotes"])
    assert not any(q["verified"] for q in complete["quotes"])
    assert paper.read_bytes() == raw


def test_same_name_in_docx_and_old_report_never_reclassified(scoped, tmp_path):
    name = "社区服务2025计划"
    (scoped.roots["primary"] / "纪要.md").write_text(name, encoding="utf8")
    assert not scoped.engine.sync_primary().errors
    paper = tmp_path / "案例稿.docx"
    paper.write_bytes(word_bytes(
        f"推行“{name}”。村民说“{name}”。另一处“{name}”[^1]。",
        definitions={1: f"“{name}”"},
    ))
    call, _ = tools(scoped)
    report = call(TOOL, section="quotes", file_path=str(paper))
    term, speech, marker, footnote = report["quotes"]
    assert term["status"] == "short_term" and "relative_path" not in term
    for row in (speech, marker, footnote):
        assert row["quote_priority"] == "strong" and row["status"] == "kb_exact_match"
        assert row["source_match"] and not row["verified"]
    assert footnote["note_kind"] == "footnote"

    # An older report may contain the same name as a candidate, with or
    # without a saved rank. Never reinterpret it from its bare quote text.
    legacy = {"quote": name, "status": "kb_exact_match"}
    old = [legacy, dict(legacy, quote_priority="possible"),
           dict(legacy, in_ledger=True, status="evidence_match"), term]
    assert quote_summary(old) == dict(bound=1, strong=0, possible=2, concept=1)
    assert select_quotes(old, "all") == old
    assert select_quotes(old, "likely") == old[:3]
    assert select_quotes(old) == [old[2], old[0], old[1]]
