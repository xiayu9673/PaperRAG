"""Private metadata in these tests is fictional. No project, file or user profile is read."""

import io
import json
import time
from copy import deepcopy
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from docx import Document
from docx.opc.constants import CONTENT_TYPE as CT, RELATIONSHIP_TYPE as RT

from paper_rag.feedback import InputProblem
from paper_rag.research import anchors, manuscript
from paper_rag.research.word_delivery import preview, render

W = manuscript.NS
KINDS = ("footnote", "endnote")
CLAIM = "青圩仅在四月试行了一次。"
NOTE = "访谈甲，第 3 段；访谈乙，第 7 段；四月议事簿，第 2 页。"


def roundtrip(text, notes=(), **options):
    plan = preview(text, notes, **options)
    raw = render(text, notes, **options)
    doc = manuscript.parse(raw, ".docx")
    assert not doc["orphan_notes"]
    assert [(p["paragraph"], p["text"], p["table"]) for p in plan["paragraphs"]] == [
        (p["paragraph"], p["text"], p["table"]) for p in doc["paragraphs"]
    ]
    assert [{**n, "paragraph": p["paragraph"], "table": p["table"]}
            for p in doc["paragraphs"] for n in p["notes"]] == [
        {**{k: v for k, v in n.items() if k != "label"}, "kind": plan["kind"]} for n in plan["notes"]
    ]
    return plan, raw, doc


@pytest.mark.parametrize("kind", KINDS)
def test_native_references_exact_positions_editable_body_and_table(kind):
    text = "\r\n".join([
        "# 试行与争议", "前言🌿[^丙]。" + CLAIM + "[^合引]", "## 同期记录", "- 月度比较",
        "4. 东岸", "5. 西岸", "", r"| 片区 | 次数 | 附记 |", "| :--- | ---: | --- |",
        r"| 甲\|乙 | 0 | |", "| 其他 | | 缺记录[^7] |", "", "[^7]: 台账\t第 5 页",
        "[^丙]: 第一项 & 第二项 < 4。", "    续行“仅作参考”。",
    ])
    plan, raw, doc = roundtrip(text, {"合引": NOTE}, title="一次试行", kind=kind)
    assert plan["kind"] == kind and plan["title"] == "一次试行"
    assert [p["style"] for p in plan["paragraphs"][:7]] == [
        "Title", "Heading 1", "Normal", "Heading 2", "List Bullet", "List Number", "List Number",
    ]
    assert [p["number"] for p in plan["paragraphs"] if "number" in p] == [4, 5]
    assert [(n["label"], n["id"], n["paragraph"], n["offset"]) for n in plan["notes"]] == [
        ("丙", "1", 3, 3), ("合引", "2", 3, 4 + len(CLAIM)), ("7", "3", 14, 3),
    ]
    assert [n["content"] for n in plan["notes"]] == ["第一项 & 第二项 < 4。\n续行“仅作参考”。", NOTE, "台账\t第 5 页"]
    assert doc["paragraphs"][1]["heading"]
    assert doc["paragraphs"][2]["quotes"][0]["note_kind"] == kind
    assert doc["paragraphs"][-1]["table"]
    word = Document(io.BytesIO(raw))
    assert [p.style.name for p in word.paragraphs[:7]] == [p["style"] for p in plan["paragraphs"][:7]]
    assert [[c.text for c in r.cells] for r in word.tables[0].rows] == [
        ["片区", "次数", "附记"], ["甲|乙", "0", ""], ["其他", "", "缺记录"],
    ]
    with ZipFile(io.BytesIO(raw)) as z:
        path = f"word/{kind}s.xml"
        root = ET.fromstring(z.read(path))
        assert [e.get(W+"id") for e in root.findall(W+kind)] == ["-1", "0", "1", "2", "3"]
        assert [e.get(W+"type") for e in root[:2]] == ["separator", "continuationSeparator"]
        assert len(list(root.iter(W + kind + "Ref"))) == 3
        content_type = CT.WML_FOOTNOTES if kind == "footnote" else CT.WML_ENDNOTES
        rel = RT.FOOTNOTES if kind == "footnote" else RT.ENDNOTES
        assert any(e.get("PartName") == "/" + path and e.get("ContentType") == content_type
                   for e in ET.fromstring(z.read("[Content_Types].xml")))
        assert any(e.get("Target") == path.split("/")[1] and e.get("Type") == rel
                   for e in ET.fromstring(z.read("word/_rels/document.xml.rels")))
        settings = ET.fromstring(z.read("word/settings.xml"))
        assert settings.find(W+kind+"Pr/"+W+"numFmt").get(W+"val") == "decimal"
        assert b'startOverride w:val="4"' in z.read("word/numbering.xml")
    # An unrelated edit through a DOCX client must preserve the native note part.
    word.paragraphs[2].add_run("新补的限定。")
    export = io.BytesIO()
    word.save(export)
    edited = manuscript.parse(export.getvalue(), ".docx")
    assert edited["paragraphs"][2]["text"].endswith("新补的限定。")
    assert edited["paragraphs"][2]["notes"][1]["content"] == NOTE


@pytest.mark.parametrize("kind", KINDS)
def test_reorder_insert_change_move_and_recheck_without_reusing_the_new_first_note(kind):
    plan, _, old = roundtrip(CLAIM + "[^8]\n另起一段。", {"8": NOTE}, kind=kind)
    current = (
        "导语[^8]\n另起一段。\n\n片区 | 判断\n--- | ---\n青圩 | 全部片区已普遍执行。[^改号]"
        "\n\n[^改号]: " + NOTE + "\n[^8]: 新增材料。"
    )
    _, _, new = roundtrip(current, title="最新稿", kind=kind)
    original, = plan["notes"]
    item = dict(id="internal", kind="paraphrase", title="变化", decision="accepted", state="needs_recheck",
                references=[{"role": role} for role in ("支持", "反例", "限定")],
                issues=[dict(number=2, reason="stale")], excerpt=CLAIM, note_id=original["id"],
                paragraph=str(original["paragraph"]))
    saved = deepcopy(item)
    report, = anchors.audit(new, old, [item])
    assert saved == item and original["label"] == "8" and original["id"] == "1"
    assert report["status"] == "review" and report["table"] and not report["text_match"]
    assert report["paragraph"] == 7 and report["note_id"] == "2" and report["note_kind"] == kind
    assert report["available"] == [1, 3]
    assert all(term in str(report["warnings"]) for term in ("重新编号", "表格", "扩大", "依据"))
    duplicate = manuscript.parse(render("新段[^1]\n另一段[^2]", {"1": NOTE, "2": NOTE}, kind=kind), ".docx")
    ambiguous, = anchors.audit(duplicate, old, [item])
    assert ambiguous["status"] == "ambiguous" and ambiguous["paragraph"] is None


def test_plain_selection_marker_order_and_no_notebook_or_source_metadata_in_any_part():
    marker = "e" * 32
    notes = [
        dict(label="末条", content="普通网页 https://example.invalid/note?q=3&n=5", excerpt="末句"),
        dict(label=f"[^{marker}]", content=NOTE, excerpt=CLAIM, id="私密标识", reason="采纳理由",
             work="工作说明", state="needs_recheck", references=[dict(relative_path="/fictional/private/source",
             quote="不能输出的原句", speaker_hint="发言人实名")], origin={"note_text": "内部笔记"}),
        dict(label="中间", content="同期登记", excerpt="另一句"),
    ]
    original = deepcopy(notes)
    plan, raw, _ = roundtrip(CLAIM + f"[^{marker}]\n另一句的补充。\n末句。", notes, title="末句")
    assert notes == original
    assert [(n["label"], n["id"], n["paragraph"], n["offset"]) for n in plan["notes"]] == [
        (marker, "1", 2, len(CLAIM)), ("中间", "2", 3, 3), ("末条", "3", 4, 2),
    ]
    with ZipFile(io.BytesIO(raw)) as z:
        assert all(not name.startswith(("customXml/", "docProps/")) for name in z.namelist())
        files = "\n".join(z.read(name).decode() for name in z.namelist())
        assert marker not in files and "末条" not in files
        assert "TargetMode=\"External\"" not in files and "w:instrText" not in files
        assert "example.invalid/note?q=3&amp;n=5" in files
        for secret in ("私密标识", "采纳理由", "工作说明", "needs_recheck", "/fictional/private", "不能输出", "发言人实名", "内部笔记"):
            assert secret not in files and secret not in json.dumps(plan, ensure_ascii=False)


def test_numeric_bibliography_keeps_its_literal_keys_and_no_notes_means_no_parts():
    text = "依据[3]。\n# 参考文献\n3. 林某：《甲》，2023 年。"
    plan, raw, doc = roundtrip(text)
    assert plan["paragraphs"][-1]["text"].startswith("3. ")
    assert doc["reference_style"] == "numeric" and not doc["missing_references"]
    assert not doc["unused_references"]
    with ZipFile(io.BytesIO(raw)) as z:
        assert not any("notes.xml" in name for name in z.namelist())


@pytest.mark.parametrize("kind", KINDS)
def test_table_blanks_and_bibliography_do_not_renumber_appendix_anchors(kind):
    text = (
        "正文[1]。[^x]\n\n|片区|人数|\n|---|---|\n|未报||\n|乙|3[^z]|\n\n"
        "# 参考文献\n1. 吴某：《四月简报》，2026年。\n# 附录\n附录核对。[^n]"
    )
    plan, _, doc = roundtrip(text, {"x": NOTE, "z": "同期统计表。", "n": "附录例证。"},
                             title="公开稿", kind=kind)
    assert not doc["missing_references"] and not doc["unused_references"]
    assert [r["paragraph"] for r in doc["paragraphs"] if r["bibliography"]] == [8, 9]
    draft = anchors._Draft(doc)
    assert list(draft.rows) == [1, 2, 3, 4, 5, 6, 7, 10, 11]
    assert [(q["paragraph"], q["id"]) for q in plan["notes"]] == [(2, "1"), (7, "2"), (11, "3")]
    assert [(p["paragraph"], q["id"]) for p in draft.rows.values() for q in p["notes"]] == [
        (2, "1"), (7, "2"), (11, "3"),
    ]


def test_escaped_example_and_numbered_bibliography_do_not_create_phantom_calls():
    plan, _, _ = roundtrip(r"文字 `[^example]` 与 \[^escaped] 及普通引用[5]。[^a]", {"a": NOTE})
    assert [n["label"] for n in plan["notes"]] == ["a"]
    assert "[^example]" in plan["paragraphs"][0]["text"]


@pytest.mark.parametrize(("text", "notes"), [
    (" ", []), ("[^x]: 只含注文", []), ("[^x]", {"x": NOTE}), ("正文[^a]", []),
    ("正文[^a]\n[^a]: ", []), ("正文[^a]\n[^a]: 甲\n[^a]: 乙", []),
    ("正文[^a]\n[^a]: 甲", {"a": NOTE}), ("正文[^a][^a]", {"a": NOTE}),
    ("正文[^1]\n另文[^1]", {"1": NOTE}), ("普通正文", {"多余": NOTE}),
    ("正文[^a]", {"a": "其他来源[^b]"}), ("正文[^]", []), ("正文[^a", []),
    ("正文[^不 合法]", []), ("正文", [{"content": NOTE}]), ("正文", {"x": 3}),
    ("正文[^a]", [dict(label="a", content=NOTE, excerpt="别处")]),
    ("正文[^a]后文", [dict(label="a", content=NOTE, excerpt="后文")]),
    ("重复\n重复", [dict(label="a", content=NOTE, excerpt="重复")]),
    ("哈哈哈", [dict(label="a", content=NOTE, excerpt="哈哈")]),
    ("上一段\n下一段", [dict(label="a", content=NOTE, excerpt="一段\n下")]),
    ("|地|数|\n|---|---|\n|甲|3|多了一列|", []),
    ("|地|数|\n|---|", []), ("~~~\n这是代码\n~~~", []), ("a\x08b", []),
    ("a" * 600001, []), ("段\n" * 10000, []),
])
def test_invalid_or_ambiguous_inputs_rejected_before_preview_and_render(text, notes):
    for function in (preview, render):
        with pytest.raises(InputProblem):
            function(text, notes, title="标题")


@pytest.mark.parametrize("unsafe", [
    "DDEAUTO local", "<script>void(0)</script>", "<w:instrText>field</w:instrText>",
    "<!-- 内部说明 -->", "file:///hidden/doc", "姓名：内部甲", "出处为/Volumes/虚构卷/目录",
    r"C:\private\file", r"\\host\secret", "参阅（/local/secret.docx）",
])
def test_reject_paths_and_active_payloads_without_echoing_them(unsafe):
    for text, notes, title in [("正文[^a]", {"a": unsafe}, ""), (unsafe, (), ""), ("正文", (), unsafe)]:
        with pytest.raises(InputProblem) as exc:
            render(text, notes, title=title)
        assert unsafe not in str(exc.value)


@pytest.mark.parametrize("heading", [
    "姓名 | 化名", "Name | pseudonym", "**姓名**[^a] | 化名", "PSEUDO[^a]NYM | name",
])
def test_identity_header_check_groups_each_table_after_removing_note_calls(heading):
    text = f"| {heading} |\n| --- | --- |\n| 虚构甲 | 虚构乙 |"
    notes = {"a": "公开说明"} if "[^a]" in text else {}
    for function in (preview, render):
        with pytest.raises(InputProblem, match="身份对照") as caught:
            function(text, notes)
        assert "虚构甲" not in str(caught.value)


def test_independent_tables_and_public_url_remain_exportable():
    text = (
        "Name | Cost\n---|---\n标本甲 | 10\n\n"
        "Pseudonym | 年份\n---|---\n代号乙 | 2024[^a]"
    )
    _, _, doc = roundtrip(text, {"a": "参见 https://example.invalid/private/publications/report.pdf（第 3 页）"})
    assert doc["paragraphs"][-1]["notes"][0]["content"].endswith("（第 3 页）")


@pytest.mark.parametrize("suffix", [
    "（/fictional/local.docx）", "(/fictional/notes/readme)", r"（D:\fictional\local.docx）",
    "【file:///fictional/local.docx】", "[/fictional/local.docx]",
])
def test_local_path_immediately_after_url_is_not_masked(suffix):
    value = "https://example.invalid/report.pdf" + suffix
    for function in (preview, render):
        for text, notes in [(value, ()), ("正文[^a]", {"a": value})]:
            with pytest.raises(InputProblem, match="本机路径") as caught:
                function(text, notes)
            assert suffix not in str(caught.value)


@pytest.mark.parametrize("kind", KINDS)
def test_same_delivery_bytes_across_save_times_but_changes_still_matter(kind):
    text = "# 试行记录\n片区 | 观察\n---|---\n甲 | " + CLAIM + "[^a]"
    options = dict(title="公开稿", kind=kind)
    # Force different ZIP dates without sleeping or changing the machine clock.
    def at(year):
        stamp = time.struct_time((year, 4, 5, 6, 7, 8, 0, 1, -1))
        with patch("zipfile.time.localtime", return_value=stamp):
            return render(text, {"a": NOTE}, **options)

    raw = at(2023)
    assert raw == at(2025)
    assert raw != render(text, {"a": NOTE + "另见补记。"}, **options)
    assert raw != render(text.replace("甲", "乙"), {"a": NOTE}, **options)
    doc = manuscript.parse(raw, ".docx")
    assert doc["paragraphs"][1]["heading"]
    assert doc["paragraphs"][-1]["notes"][0]["content"] == NOTE
    assert doc["paragraphs"][-1]["notes"][0]["kind"] == kind
    assert Document(io.BytesIO(raw)).paragraphs[0].style.name == "Title"


def test_mixed_explicit_and_implicit_positions_in_a_long_draft():
    n = 400
    rows = [f"第 {i} 条" + ("只作局部说明。" * 12) + f"[^{i}]" for i in range(n)]
    notes = [dict(label=str(i), content=f"说明 {i}。") for i in reversed(range(n))]
    notes.append(dict(label="中插", content="独立说明。", excerpt="第 200 条"))
    plan, _, _ = roundtrip("\n".join(rows), notes)
    assert len(plan["notes"]) == n + 1
    assert [(q["label"], q["id"]) for q in plan["notes"][199:202]] == [
        ("199", "200"), ("中插", "201"), ("200", "202"),
    ]
