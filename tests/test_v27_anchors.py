"""Fictional paraphrase bindings, with no library, project or transcript access."""

import io
import json
import re
from copy import deepcopy
from xml.sax.saxutils import escape

import pytest
from docx import Document
from docx.opc.constants import CONTENT_TYPE as CT, RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from paper_rag.research import anchors, manuscript

BODY = "甲村仅做过一次试行。"
SOURCE = "匿名口述甲、乙及同期记录。"


def entry(**kwargs):
    data = dict(
        id="bound", kind="paraphrase", title="试行范围", work="论文", paragraph="第 1 段",
        note_id="1", excerpt=BODY, statement="私有判断", decision="accepted", state="accepted",
        issues=[], leads=[],
        references=[
            dict(role=role, quote="私有原句", relative_path="私有路径", speaker_hint="私有姓名")
            for role in ("支持", "反例", "限定")
        ],
    )
    return {**data, **kwargs}


def md(*lines):
    return manuscript.parse("\n".join(lines).encode(), ".md")


def word_bytes(*lines, definitions, table=(), manual=(), endnotes=None):
    """[^n] and [~n] create native footnotes and endnotes, including in table cells."""
    doc = Document()
    for i, line in enumerate(lines, 1):
        p = doc.add_table(1, 1).cell(0, 0).paragraphs[0] if i in table else doc.add_paragraph()
        for j, part in enumerate(re.split(r"\[([~^]\d+)\]", line)):
            if j % 2:
                mark = OxmlElement("w:footnoteReference" if part[0] == "^" else "w:endnoteReference")
                mark.set(qn("w:id"), part[1:])
                p.add_run()._r.append(mark)
            else:
                p.add_run(part)
        if i in manual:
            p.add_run()._r.append(OxmlElement("w:fldChar"))
    for kind, notes, content_type, relation in (
        ("footnote", definitions, CT.WML_FOOTNOTES, RT.FOOTNOTES),
        ("endnote", endnotes, CT.WML_ENDNOTES, RT.ENDNOTES),
    ):
        if not notes:
            continue
        xml = (
            f'<w:{kind}s xmlns:w="{manuscript.NS[1:-1]}">'
            + "".join(
                f'<w:{kind} w:id="{n}"><w:p><w:r><w:{kind}Ref/><w:t>{escape(text)}</w:t></w:r></w:p></w:{kind}>'
                for n, text in notes.items()
            ) + f"</w:{kind}s>"
        )
        part = Part(PackURI(f"/word/{kind}s.xml"), content_type, xml.encode(), doc.part.package)
        doc.part.relate_to(part, relation)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def word(*lines, **kwargs):
    return manuscript.parse(word_bytes(*lines, **kwargs), ".docx")


def one(doc, before=None, **changes):
    result, = anchors.audit(doc, before, [entry(**changes)], "论文")
    return result


def test_word_reanchor_across_insert_move_edit_table_and_withdrawal():
    old = word(BODY + "[^1]", "另一个段落", definitions={1: SOURCE})
    new = word("插入新注[^1]", "另一个段落", "甲村已普遍执行。[^4]",
               definitions={1: "新增材料", 4: SOURCE}, table=[3])
    issue = dict(number=2, reason="stale")
    record = entry(issues=[dict(issue, private="私有姓名")], state="needs_recheck")
    saved = deepcopy((old, new, record))
    result, = anchors.audit(new, old, [record], "论文")
    assert saved == (old, new, record)
    assert result["status"] == "review" and result["table"]
    assert result["paragraph"] == 3 and result["note_id"] == "4"
    assert not result["text_match"] and result["meaning"] == "needs_review"
    assert result["decision"] == "accepted" and result["state"] == "needs_recheck"
    assert result["sources"] == 3 and result["issues"] == [issue] and result["available"] == [1, 3]
    assert result["roles"] == ["支持", "反例", "限定"]
    messages = str(result["warnings"])
    assert all(s in messages for s in ("扩大", "范围", "位置", "重新编号", "表格", "依据"))
    raw = json.dumps(result, ensure_ascii=False)
    assert not any(s in raw for s in ("私有", BODY, SOURCE, "普遍执行", "新增材料"))


def test_markdown_note_in_table_and_reassignment_of_old_number():
    old = md("| 项目 | " + BODY + "[^1] |", "[^1]: " + SOURCE, "    第二项")
    new = md("新增正文[^1]", "| 项目 | " + BODY + "[^b] |", "[^1]: 另一出处", "[^b]: " + SOURCE, "    第二项")
    report = one(new, old)
    assert report["paragraph"] == 2 and report["note_id"] == "b" and report["table"]
    assert report["text_match"] and report["status"] == "review"
    assert "表述有变" not in str(report)
    assert one(old, old)["status"] == "located"


@pytest.mark.parametrize("variant", [
    ["甲村仅做过一次试行。[^1]", "[^1]: 甲", "[^1]: 乙"],
    [BODY + "[^1][^1]", "[^1]: 甲"],
    [BODY + "[^1]", "其他段落[^1]", "[^1]: 甲"],
    [BODY, "另一段[^1]", "[^1]: 甲"],
])
def test_duplicate_markers_definitions_and_conflicting_anchors_are_not_resolved(variant):
    report = one(md(*variant))
    assert report["status"] == "ambiguous" and report["paragraph"] is None and not report["note_id"]


def test_unique_text_cannot_override_note_pointing_elsewhere():
    old = md(BODY + "[^1]", "[^1]: " + SOURCE)
    new = md(BODY + "[^1]", "别处[^2]", "[^1]: 新注", "[^2]: " + SOURCE)
    assert one(new, old)["status"] == "ambiguous"
    assert one(new, old, paragraph="第2段", excerpt="别处")["status"] == "ambiguous"


def test_missing_marker_definition_and_reused_id_do_not_inherit_approval():
    old = md(BODY + "[^1]", "[^1]: " + SOURCE)
    no_mark = one(md(BODY, "[^1]: " + SOURCE), old)
    assert not no_mark["note_id"] and no_mark["text_match"] and "标记" in str(no_mark["warnings"])
    no_body = one(md(BODY + "[^1]"), old)
    assert no_body["note_id"] == "1" and "注释正文" in str(no_body["warnings"])
    other = one(md("完全不同的内容[^1]", "[^1]: 新注"), old)
    assert other["status"] == "missing" and other["paragraph"] is None
    changed = one(md(BODY + "[^1]", "[^1]: 换了一份来源"), old)
    assert changed["text_match"] and changed["status"] == "review" and "出处" in str(changed)


def test_native_note_moved_between_sentences_and_manual_fields():
    before = word(BODY + "[^1]乙村没有参与。", definitions={1: SOURCE})
    after = word(BODY + "乙村没有参与。[^1]", definitions={1: SOURCE}, manual=[1])
    report = one(after, before)
    assert report["text_match"] and report["status"] == "review"
    assert "段内" in str(report) and "人工核对" in str(report)


def test_excerpt_is_a_prefix_not_a_semantic_verdict():
    before = md("甲村在去年未实行两次。[^1]", "[^1]: " + SOURCE)
    current = md("甲村在今年实行3次，因此造成变化。[^1]", "[^1]: " + SOURCE)
    result = one(current, before, excerpt="甲村在")
    assert result["text_match"] and result["status"] == "review"
    assert all(term in str(result["warnings"]) for term in ("主体", "时间", "数字", "否定", "因果"))


def test_repeated_text_needs_corroboration_and_ignores_metadata():
    assert one(md(BODY, BODY), note_id="")["status"] == "ambiguous"
    report = one(md(BODY, BODY + "[^1]", "[^1]: " + SOURCE))
    assert report["status"] == "review" and report["paragraph"] == 2
    ignored = md("~~~", BODY, "~~~", "[^1]: " + BODY, "参考文献", BODY)
    assert one(ignored)["status"] == "missing"
    para_only = one(md("序", BODY), md(BODY), kind="claim", excerpt="", note_id="")
    assert para_only["paragraph"] == 2 and para_only["text_match"] and "位置" in str(para_only)


def test_book_scope_and_projection_are_preserved():
    doc = md(BODY + "[^1]", "[^1]: " + SOURCE)
    inactive = [
        entry(work="报告"), entry(decision="withdrawn"), entry(decision="rejected"),
        entry(replaced_by="successor"), entry(kind="entity_rule"), entry(kind="checkpoint"),
        entry(kind="claim", excerpt="", note_id="", paragraph=""),
    ]
    assert not anchors.audit(doc, None, inactive, work="论文")
    active = entry(kind="mapping", decision="ai_proposed", state="ai_proposed",
                   references=[], leads=[dict(path="私有路径")])
    report, = anchors.audit(doc, None, [active], work="论文")
    assert report["status"] == "review" and report["sources"] == 0 and report["leads"] == 1
    assert not report["available"] and "私有" not in str(report) and "采纳" in str(report)
    unchanged = one(doc)
    assert unchanged["status"] == "located" and unchanged["text_match"]
    assert unchanged["meaning"] == "needs_review"


def test_manually_typed_notes_and_inline_code_are_not_native_markers():
    doc = word(BODY + "①", table=[1], definitions={})
    result = one(doc)
    assert result["status"] == "review" and result["table"] and not result["note_id"]
    assert "手打注号" in str(result)
    typed = Document()
    typed.add_paragraph(BODY + "[^1]")
    typed.add_paragraph("[^1]: " + SOURCE)
    raw = io.BytesIO()
    typed.save(raw)
    assert not one(manuscript.parse(raw.getvalue(), ".docx"))["note_id"]
    literal = md(BODY + "`[^1]`", "[^1]: " + SOURCE)
    assert not one(literal)["note_id"]
    attached = md("[^1]前一段话。" + BODY, "[^1]: " + SOURCE)
    assert "转述之前" in str(one(attached)["warnings"])


def test_different_baseline_does_not_override_registered_excerpt():
    current = md("外部段落", BODY + "[^1]", "[^1]: " + SOURCE)
    report = one(current, md("外部段落"), excerpt=BODY + "[^1]", note_id="[^1]")
    assert report["status"] == "review" and report["text_match"] and report["paragraph"] == 2
    assert "旧稿未找到" in str(report["warnings"])


def test_native_endnote_has_its_own_namespace():
    prior = word(BODY + "[~1]", definitions={}, endnotes={1: SOURCE})
    current = word("导语[^1]", BODY + "[~3]", definitions={1: SOURCE}, endnotes={3: SOURCE})
    report = one(current, prior)
    assert report["paragraph"] == 2 and report["note_id"] == "3" and report["note_kind"] == "endnote"
    collision = word(BODY + "[~1][^1]", definitions={1: "另一条注释"}, endnotes={1: SOURCE})
    assert one(collision)["status"] == "ambiguous"
