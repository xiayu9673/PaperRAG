"""Synthetic chapter comparisons. No knowledge base, model or external files."""

import base64
from io import BytesIO
import re
from types import SimpleNamespace
from xml.sax.saxutils import escape

import pytest
from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.opc.constants import CONTENT_TYPE, RELATIONSHIP_TYPE
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from paper_rag.feedback import InputProblem
from paper_rag.research import argument, manuscript, portal


def _draft(lines, suffix=".md", *, notes=(), toc=""):
    """Encode the same fixture with native Word headings, TOC and footnotes."""
    if suffix == ".md":
        definitions = [f"[^{i}]: {s}" for i, s in enumerate(notes, 1)]
        return "\n\n".join([*lines, *definitions]).encode()

    doc = Document()
    if toc:
        doc.styles.add_style("TOC 1", WD_STYLE_TYPE.PARAGRAPH)
        doc.add_paragraph(toc, style="TOC 1")
    for line in lines:
        if line.startswith("## "):
            doc.add_heading(line[3:], level=2)
            continue
        p = doc.add_paragraph()
        for i, part in enumerate(re.split(r"\[\^(\d+)\]", line)):
            if i % 2:
                ref = OxmlElement("w:footnoteReference")
                ref.set(qn("w:id"), part)
                p.add_run()._r.append(ref)
            elif part:
                p.add_run(part)
    if notes:
        xml = (
            f'<w:footnotes xmlns:w="{manuscript.NS[1:-1]}">'
            + "".join(
                f'<w:footnote w:id="{i}"><w:p><w:r><w:t>{escape(s)}</w:t></w:r></w:p></w:footnote>'
                for i, s in enumerate(notes, 1)
            )
            + "</w:footnotes>"
        )
        part = Part(
            PackURI("/word/footnotes.xml"), CONTENT_TYPE.WML_FOOTNOTES, xml.encode(), doc.part.package
        )
        doc.part.relate_to(part, RELATIONSHIP_TYPE.FOOTNOTES)
    output = BytesIO()
    doc.save(output)
    return output.getvalue()


def _report(before, after, suffix=".md", **options):
    def upload(raw):
        return dict(suffix=suffix, data=base64.b64encode(raw).decode())

    # The fixtures contain no quotations to look up. Only the project identity
    # is used to scope the comparison, with no access to real libraries.
    return portal.manuscript_report(
        None,
        dict(baseline=upload(before), document=upload(after), **options),
        scope=SimpleNamespace(binding="synthetic", project="虚构渡口"),
    )


def _md(*lines):
    return manuscript.parse(_draft(lines), ".md")


CLAIM = "本文认为夜渡船票补助导致全体住户增加了出行次数。"
LIMIT = "夜渡船票补助仅限往返两岸的十二户。"
EXCEPTION = "但夜渡船票补助发放后，南滩两户仍有乘船困难。"


@pytest.mark.parametrize("suffix", [".md", ".docx"])
def test_unchanged_thesis_and_distant_added_or_deleted_limits(suffix):
    # Strong negative controls: same claim in the TOC or an example, same
    # wording in a reference, and a different case just across a heading.
    toc = CLAIM + "\t3" if suffix == ".docx" else ""
    intro = [] if toc else ["```", CLAIM, EXCEPTION, "```"]
    body = [
        *intro,
        "## 主要发现",
        CLAIM,
        "## 林区运输",
        "然而林场的木筏仍有安全争议。",
        *(f"随船日志第{i}页列有船长姓名、航班号和浮桥位置。值班员另册记录当晚水位。" for i in range(740)),
        "## 岸边回访",
    ]
    refs = ["## 参考文献", "[1] 甲. 夜渡船票补助仍有例外[J]. 虚构资料，2022."]
    long = _draft(body + [LIMIT, EXCEPTION] + refs, suffix, toc=toc)
    short = _draft(body + refs, suffix, toc=toc)
    for old, new, side, absent, flag in (
        (long, short, "before", "after", "反例移除或改写"),
        (short, long, "after", "before", "新增反例"),
    ):
        report = _report(old, new, suffix)
        rows = report["argument"]
        assert len(rows) == report["argument_summary"]["total"] == 2
        assert not report["argument_summary"]["partial"]
        evidence = {r["related"][side]["text"]: r for r in rows}
        assert flag in evidence[EXCEPTION]["flags"]
        assert "范围与限定" in evidence[LIMIT]["flags"]
        for offset, text in enumerate((LIMIT, EXCEPTION), 1):
            row = evidence[text]
            assert row["status"] == "待作者判断" and "因果与其他解释" in row["flags"]
            assert row["claim"]["before"]["text"] == row["claim"]["after"]["text"] == CLAIM
            assert row["related"][absent] is None
            excerpt = row["related"][side]
            assert excerpt["paragraphs"] == [bool(toc) + len(body) + offset]
            assert "岸边回访" in excerpt["heading"]


@pytest.mark.parametrize(
    "old,new,dimension",
    [
        ("通过村口代领，减轻了乡亲的路费负担。", "减轻了乡亲的路费负担。", "机制"),
        ("截至2022年发放给20户。", "截至2023年发放给20户。", "时"),
        ("由村集体发放。", "由合作社发放。", "主体"),
        ("与夜航班次增加同步。", "与夜航班次增加相关。", "因果"),
    ],
)
def test_evidence_changed_even_when_claim_has_no_numbers(old, new, dimension):
    def version(value):
        return _md(CLAIM, "## 补助账册", "夜渡船票补助" + value)

    rows, _, _ = argument.inspect(version(new), version(old), focus=CLAIM)
    (row,) = rows
    assert row["focused"] and any(dimension in f for f in row["flags"])
    for side, expected in (("before", old), ("after", new)):
        assert row["related"][side]["text"].endswith(expected)


@pytest.mark.parametrize("suffix", [".md", ".docx"])
def test_local_aliases_and_masked_excerpts_including_heading_and_note_marker(suffix):
    name = "虚构榆溪夜渡站"
    focus = "退票凭单能弥补末班停航损失。"
    head = [f"## {name}观察", "沿江走访记录。" * 60 + focus, f"## {name}售票记录"]
    evidence = "核对票据。" * 70 + "然而虚构榆溪[^1]夜渡站的返款小票仍有两份无法兑付。"
    old = _draft(head + [evidence], suffix, notes=["合成内部流水号"])
    new = _draft(head, suffix)
    args = dict(focus=focus, mask=[name])
    out = _report(old, new, suffix, aliases=["退票凭单=返款小票"], **args)
    (row,) = out["argument"]
    assert row["focused"] and "指定关联词" in row["reasons"]
    assert "反例移除或改写" in row["flags"]
    assert "合成内部流水号" not in str(out["argument"])
    assert all(part not in str(out) for part in ("虚构榆溪", "夜渡站"))
    for pair, text in (("claim", focus), ("related", "仍有两份无法兑付")):
        clip = row[pair]["before"]
        assert "〔已遮蔽〕" in clip["heading"]
        assert clip["omitted_before"] > 0 and text in clip["text"]
    plain = _report(old, new, suffix, **args)
    assert not plain["argument"] and plain["version"] != out["version"]


@pytest.mark.parametrize("suffix", [".md", ".docx"])
def test_joined_note_preserves_both_sources_or_loses_one(suffix):
    a, b = "东岸登记船只抵达时刻。", "西岸记录消票数量。"
    x, y = "首班值班记录甲", "晚班值班记录乙"
    split = _draft([a + "[^1]", b + "[^2]"], suffix, notes=[x, y])
    for note, flag, exclude in ((x + "；" + y, "合并注释", "出处减少"), (x, "出处减少", "合并注释")):
        joined = _draft([a + b + "[^1]"], suffix, notes=[note])
        report = _report(split, joined, suffix)
        (row,) = report["argument"]
        assert row["kind"] == "structure" and "合段" in row["flags"]
        assert flag in row["flags"] and exclude not in row["flags"]
        assert row["claim"]["before"]["paragraphs"] == [1, 2]
        assert row["claim"]["after"]["paragraphs"] == [1]
        assert not report["revision"]
        (reverse,) = _report(joined, split, suffix)["argument"]
        assert "拆段" in reverse["flags"]


def test_repeated_passages_do_not_establish_reflow_or_unique_focus():
    a, b = "甲段列举船班时刻。", "乙段记录夜航人数。"
    for old, new in (
        ([a, b], [a, b, a + b]),
        ([a, b], [a + b, a + b]),
        ([a, "## 另一个渡口", b], [a + b]),
    ):
        for left, right in ((old, new), (new, old)):
            assert not argument.inspect(_md(*right), _md(*left))[2]
    with pytest.raises(InputProblem, match="唯一"):
        argument.inspect(_md(a, a), focus=a)


@pytest.mark.parametrize("suffix", [".md", ".docx"])
def test_heading_repeating_the_focus_neither_blocks_it_nor_becomes_evidence(suffix):
    focus = "试点船票先行"
    body = ["## " + focus, focus + "。", "## 试点船票先行？"]
    old = _draft(body + ["然而试点船票发放时，农户却未参加。"], suffix)
    report = _report(old, _draft(body, suffix), suffix, focus=focus)
    (row,) = report["argument"]
    assert row["claim"]["before"]["paragraphs"] == [2]
    assert row["related"]["before"]["paragraphs"] == [4]
    assert "先行？" in row["related"]["before"]["heading"]


def test_focus_survives_more_structural_changes_than_the_display_budget():
    separate, joined = [], []
    for i in range(argument.MAX_RESULT + 1):
        a, b = f"第{i}组登记出发地。", f"第{i}组登记目的地。"
        separate.extend([a, b])
        joined.append(a + b)
    tail = ["## 小结", CLAIM, "## 补遗"]
    old = _md(*separate, *tail, EXCEPTION)
    new = _md(*joined, *tail)
    rows, summary, reflows = argument.inspect(new, old, focus=CLAIM)
    assert len(rows) <= argument.MAX_RESULT and summary["partial"] and summary["omitted"]
    assert len(reflows) == len(joined)
    assert rows[0]["focused"] and "反例移除或改写" in rows[0]["flags"]
    assert rows[0]["related"]["before"]["text"] == EXCEPTION


@pytest.mark.parametrize(
    "before,after,flag",
    [
        ("由村集体发放。", "由合作社发放。", "主体"),
        ("借助基层协商减轻了乡亲的路费负担。", "减轻了乡亲的路费负担。", "机制"),
        ("与新增班次相关。", "导致了新增班次。", "因果"),
    ],
)
def test_change_at_the_end_of_a_long_evidence_paragraph_is_visible(before, after, flag):
    def doc(tail):
        return _md(CLAIM, "## 渡口调查", "村志附图记载了沿岸地形。" * 60 + "夜渡船票补助" + tail)

    rows, _, _ = argument.inspect(doc(after), doc(before), focus=CLAIM)
    (row,) = rows
    assert any(flag in name for name in row["flags"])
    for side, value in (("before", before), ("after", after)):
        clip = row["related"][side]
        assert clip["omitted_before"] > 0 and clip["text"].endswith(value)


def test_repeated_claims_do_not_corroborate_each_other():
    doc = _md(*(["本文认为夜渡船票补助导致全体住户出行，但仍有分歧。"] * 4))
    assert not argument.inspect(doc, doc)[0]


def test_frequent_alias_budget_and_priority_of_a_distant_deletion():
    body = [f"本章发现第{i}个受访人也是农户，但他没有领取补贴。" for i in range(400)]
    focus = "运费补贴提高了到校率。"
    counter = "然而补贴发放当日，末班车仍有空座。"
    prior = _md(focus, *body, "## 补录", counter)
    current = _md(focus, *body, "## 补录")
    rows, summary, _ = argument.inspect(current, prior, aliases=argument.terms(["补贴"]), focus=focus)
    assert summary["partial"] and summary["frequent_terms"]
    assert len(rows) <= argument.MAX_RESULT and rows[0]["focused"]
    assert "反例移除或改写" in rows[0]["flags"]
    assert rows[0]["related"]["before"]["text"] == counter


def test_full_attention_for_a_frequent_focus_and_second_edit():
    title = "本文认为街区助餐改善了所有人的生活。"
    tail = "情形另附。" * 130
    history = ["街区助餐统计说明第" + str(i) + "段。" for i in range(65)]
    a = _md(title, *history, "附录。" + tail + "但街区助餐有例外。")
    b = _md(title, *history, "备考。" + tail + "街区助餐正常。")
    rows, _, _ = argument.inspect(b, a, focus=title)
    assert rows[0]["focused"]
    assert "例外" in rows[0]["related"]["before"]["text"]
    assert "正常" in rows[0]["related"]["after"]["text"]


def test_merged_note_does_not_justify_missing_numbered_reference():
    a, b = "东岸值班人员登记开船时刻。", "西岸人员记录销票数量。"
    old = _md(a + "[^x]", b + "[2]", "[^x]: 渡口管理记录")
    new = _md(a + b + "[^x]", "[^x]: 渡口管理记录")
    rows, _, _ = argument.inspect(new, old)
    assert "出处减少" in rows[0]["flags"] and "合并注释" not in rows[0]["flags"]
    clean = _md(a + "[^x]", b, "[^x]: 渡口管理记录")
    assert "注释位置或语境" in argument.inspect(new, clean)[0][0]["flags"]


@pytest.mark.parametrize(
    "left,right",
    [
        ("今日产量为1 20箱。", "今日产量为120箱。"),
        ("The work took place now here.", "The work took place nowhere."),
        ("认定依据为县政[2026]。", "认定依据为县政[2025]。"),
        ("实际到岗者`20`户。", "实际到岗者`10`户。"),
    ],
)
def test_reflow_requires_the_same_words_and_numbers(left, right):
    tail = "具体范围仍待确认。"
    result = _report(_draft([left, tail]), _draft([right + tail]))
    assert not result["argument_summary"]["reflows"]


def test_changed_claim_does_not_demote_deleted_evidence():
    rows = [f"但夜渡船票补助第{i}村仍有例外。" for i in range(19)]
    a = "本文认为夜渡船票补助使所有家庭均受益。"
    b = "本文认为夜渡船票补助使部分家庭受益。"
    records, stats, _ = argument.inspect(_md(b, *rows[:-1]), _md(a, *rows), focus=a)
    assert records[0]["related"]["before"]["text"] == rows[-1] and stats["partial"]


def test_reflow_budget_prioritizes_lost_footnote_and_keeps_other_diffs():
    left, right = [], []
    for n in range(365):
        x, y = f"第{n}组出发。", f"第{n}组抵达。"
        left.extend([x, y + ("[^1]" if n == 364 else "")])
        right.append(x + y)
    result = _report(_draft(left, notes=["值班员登记"]), _draft(right))
    assert result["argument_summary"]["partial"]
    assert "出处减少" in result["argument"][0]["flags"]
    assert result["revision_summary"]["review_count"] > 0


def test_redact_before_clipping_native_note_or_markdown_heading():
    secret = "合成隐名镇"
    text = "本文认为存在样本偏差。"
    material = "甲" * 27 + secret + "调查"
    reply = _report(
        _draft([text], ".docx"),
        _draft([text + "[^1]" + material], ".docx", notes=["普通记录"]),
        ".docx",
        mask=[secret],
    )
    assert "合成隐名" not in str(reply)
    claim = "本文认为惠民夜校提高了学习意愿。"
    old = ["## 合成隐`名`镇的材料", claim, "但惠民夜校仍有例外。"]
    reply = _report(_draft(old), _draft(old[:2]), focus=claim, mask=["合成隐`名`镇"])
    assert reply["argument"] and "合成隐" not in str(reply)
