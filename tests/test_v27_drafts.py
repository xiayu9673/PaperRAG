"""Fictional draft conversion, entirely offline and without a project."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from paper_rag.feedback import InputProblem
from paper_rag.research.drafts import parse_files
from paper_rag.research.manuscript import NS


def chosen(name, text):
    if isinstance(text, (list, dict)):
        text = json.dumps(text, ensure_ascii=False, indent=2)
    return dict(name=name, data=text if isinstance(text, bytes) else text.encode())


HEADER = "文件\t当前稿脚注\t章节\t段落开头\t来源编号\t版本\t编号口径\t定位值\t起点标记\t终点标记\t版本校验前缀\n"
REFS = (
    HEADER
    + "甲稿.docx\t4\t第二章\t某村试行\tD101\t确认稿\t校对片段\t31–33\t起甲\t止乙\t0123456789abcd\n"
    + "甲稿.docx\t4\t第二章\t某村试行\tD101\t确认稿\t校对片段\t35\t丙\t丁\t0123456789abcd\n"
    + "甲稿.docx\t4\t第二章\t某村试行\tS12\t原件\t行号\t16\t甲\t乙\tabcdef01234567\n"
    + "乙稿.docx\t7\t第三章\t某村试行\tD101\t确认稿\t校对片段\t31–33\t起甲\t止乙\t0123456789abcd\n"
)
SOURCES = "来源编号,资料库,相对路径\nD101,一手资料库,访谈/甲.txt\nS12,primary,档案/同期.md\n"


def test_annotations_keep_distinct_anchors_and_identical_ranges_across_works():
    report = parse_files([chosen("回查.tsv", "\ufeff" + REFS), chosen("来源.csv", SOURCES)])
    assert not report["warnings"]
    first, second = report["rows"]
    assert (first["file"], first["line"], first["note_id"], first["work"]) == ("回查.tsv", 2, "4", "甲稿.docx")
    assert (second["line"], second["note_id"], second["work"]) == (5, "7", "乙稿.docx")
    assert first["statement"] == first["excerpt"] == "某村试行"
    assert first["kind"] == "paraphrase"
    a, b, c = first["locators"]
    assert [v["line"] for v in (a, b, c)] == [2, 3, 4]
    assert (a["kb"], a["relative_path"], a["edition"]) == ("primary", "访谈/甲.txt", "confirmed")
    assert (a["range"], b["range"], c["range"]) == ("31–33", "35", "16")
    assert (a["start_marker"], a["end_marker"], a["revision"]) == ("起甲", "止乙", "0123456789abcd")
    assert not {"quote", "proof", "page", "segment_id"} & a.keys()
    assert c["edition"] == "original" and c["basis"] == "行号"
    counts = report["counts"]
    assert (counts["citations"], counts["unique_ranges"], counts["mapped_sources"]) == (4, 3, 2)
    assert counts["unresolved"] == 0
    assert parse_files([chosen("候选.json", report)])["rows"] == report["rows"]


def test_markdown_research_labels_table_footnote_and_ambiguous_number():
    md = """# 研究问题：是否普遍实施？
## 论点
- 仅一次。[D101@校对片段31–33][S12@第16行]
- 反例：另村未实施。[Z01@92；Z01@93]
## 分歧
- 截止日期口径不同。
## 待听词项
- 第一处是否有否定词？
## 复算备忘
| 一期 | 分母 8 | [Z01@文件页97] |
## 匿名转述
[^4]: 某村仅试行一次。[D101@校对片段31–33]
```md
- [虚构@1]
```
"""
    maps = "来源编号,知识库,相对路径,印刷页,文件页\nZ01,理论库,集合/一.pdf,92,97\n"
    report = parse_files([chosen("章.md", md), chosen("核页.csv", maps)])
    assert [r["kind"] for r in report["rows"]] == [
        "checkpoint", "claim", "counter", "checkpoint", "checkpoint", "fact", "paraphrase"
    ]
    question, first, second, _, _, table, note = report["rows"]
    assert question["topic"] == first["topic"] == "是否普遍实施？"
    assert first["line"] == 3 and first["locators"][0]["range"] == "校对片段31–33"
    assert first["locators"][1]["range"] == "第16行"
    known, unknown = second["locators"]
    assert known["page"] == 97 and known["printed_page"] == "92"
    assert "page" not in unknown and unknown["range"] == "93"
    assert table["table"] and "分母 8" in table["statement"] and table["locators"][0]["page"] == 97
    assert note["note_id"] == "4"
    assert report["counts"]["citations"] == 6
    assert report["counts"]["unique_ranges"] == 5
    assert not any(loc.get("quote") for row in report["rows"] for loc in row["locators"])


def _word(note=4, lead="某村试行一次。"):
    doc = Document()
    doc.add_paragraph("前言")
    cell = doc.add_table(1, 1).cell(0, 0)
    p = cell.paragraphs[0]
    p.add_run(lead)
    ref = OxmlElement("w:footnoteReference")
    ref.set(qn("w:id"), str(note))
    p.add_run()._r.append(ref)
    src, dest = io.BytesIO(), io.BytesIO()
    doc.save(src)
    with ZipFile(src) as original, ZipFile(dest, "w") as package:
        for name in original.namelist():
            package.writestr(name, original.read(name))
        package.writestr("word/footnotes.xml", (
            f'<w:footnotes xmlns:w="{NS[1:-1]}"><w:footnote w:id="{note}">'
            '<w:p><w:r><w:t>同期访谈及记录。</w:t></w:r></w:p></w:footnote></w:footnotes>'
        ))
    return dest.getvalue()


def test_word_tables_two_works_changed_numbers_and_mismatch():
    report = parse_files([chosen("甲稿.docx", _word()), chosen("乙稿.docx", _word(7)), chosen("回查.tsv", REFS)])
    a, b = report["rows"]
    for row in (a, b):
        assert row["table"] and row["note_text"] == "同期访谈及记录。"
        assert row["word_paragraph"] == "2" and row["note_kind"] == "footnote"
    assert a["note_id"] == "4" and b["note_id"] == "7"
    assert len(a["locators"]) == 3 and len(b["locators"]) == 1
    changed = parse_files([chosen("甲稿.docx", _word(4, "全面实施。")), chosen("回查.tsv", REFS)])
    assert any("未能唯一对应" in warning for warning in changed["warnings"])
    original = next(r for r in changed["rows"] if r["file"] == "回查.tsv")
    assert not original["word_paragraph"] and original["excerpt"] == "某村试行"


def test_json_only_imports_candidate_fields_and_does_not_open_paths(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("the converter must not open paths in draft data")

    monkeypatch.setattr(Path, "open", forbidden)
    row = dict(kind="counter", statement='保留原有 “{范围}” 和否定。', decision="accepted", approved=True,
               references=[dict(relative_path="访谈/甲.txt", edition="confirmed", kb="primary", project="乙",
                                revision="a" * 64, quote="没有普遍实施。", proof="b" * 64, segment_id="s7",
                                verified=True, status="matched", role="反例")])
    report = parse_files([chosen("交接.json", [row]), chosen("补充.md", "反例：另见[未选材料](file:///never.md)")])
    first, second = report["rows"]
    assert first["file"] == "交接.json" and first["line"] == 2
    assert not {"decision", "approved", "status"} & first.keys()
    loc = first["locators"][0]
    assert loc["project"] == "乙" and loc["proof"] == "b" * 64
    assert not {"verified", "status"} & loc.keys()
    assert not second["locators"]


@pytest.mark.parametrize("path", ["../a", "/private/file", "https://example.invalid/a", "C:\\private\\a", "\\\\server\\a"])
def test_external_locators_never_resolved_even_when_key_has_a_mapping(path):
    row = dict(kind="fact", statement="匿名内容", locators=[dict(relative_path=path, source_key="D101")])
    report = parse_files([chosen("交接.json", row), chosen("映射.csv", SOURCES)])
    loc = report["rows"][0]["locators"][0]
    assert "relative_path" not in loc and report["counts"]["unresolved"] == 1
    assert "库外" in str(report["warnings"]) and path not in str(report)


def test_conflicting_mappings_and_malformed_files_preserve_other_candidates():
    report = parse_files([
        chosen("甲.csv", SOURCES + "D101,primary,另一份.txt\n"),
        chosen("乙.md", "反例：仅一次[D101@2]"),
        chosen("坏.json", '{"rows":['), chosen("坏.docx", b"bad"), chosen("坏.md", b"\xff"),
        chosen("坏.csv", "类型,内容\n论点,可能,多列\n"),
        chosen("重复.json", '{"rows":[],"rows":[]}'),
        chosen("空.json", [{"kind": "decision", "statement": "不能带入决定"}, {"quote": []}]),
    ])
    assert len(report["rows"]) == 1
    assert "relative_path" not in report["rows"][0]["locators"][0]
    assert len(report["warnings"]) >= 7
    assert "不唯一" in str(report["warnings"])


def test_empty_duplicate_binary_and_oversize_input_rejected(monkeypatch):
    for files in ([], [chosen("a.md", "x")] * 2, [{"name": "a.md", "data": "not bytes"}]):
        with pytest.raises(InputProblem):
            parse_files(files)
    monkeypatch.setattr("paper_rag.research.drafts.MAX_FILE_BYTES", 10)
    with pytest.raises(InputProblem):
        parse_files([chosen("a.md", "x" * 11)])


def test_csv_multiline_records_keep_first_line_number():
    report = parse_files([chosen("记录.csv", '类型,内容\r\n论点,"一处,\n试行"\r\n反例,另一处\r\n')])
    first, second = report["rows"]
    assert (first["line"], second["line"]) == (2, 4)
    assert first["statement"] == "一处,\n试行"


def test_cli_read_only_default_reimport_and_no_overwrite(tmp_path):
    original = tmp_path / "底稿.md"
    original.write_text("论点：限定范围的内部措辞。[D101@16]", encoding="utf-8")
    source = tmp_path / "映射.csv"
    source.write_text(SOURCES, encoding="utf-8")
    output = tmp_path / "候选.json"
    script = Path(__file__).resolve().parents[1] / "scripts" / "convert_research_drafts.py"

    def run(*args):
        return subprocess.run([sys.executable, script, *args], cwd=tmp_path, capture_output=True,
                              encoding="utf-8", timeout=15)

    before = {p: p.read_bytes() for p in tmp_path.iterdir()}
    preflight = run(original, source)
    assert preflight.returncode == 0 and "内部措辞" not in preflight.stdout + preflight.stderr
    assert before == {p: p.read_bytes() for p in tmp_path.iterdir()}
    assert run(original, source, "-o", output).returncode == 0
    saved = output.read_bytes()
    assert parse_files([chosen(output.name, saved)])["rows"] == json.loads(saved)["rows"]
    assert run(original, "-o", output).returncode != 0 and output.read_bytes() == saved
    assert run(output, "-o", output).returncode != 0 and output.read_bytes() == saved
    assert all(p.read_bytes() == data for p, data in before.items())


def test_document_and_row_project_inheritance_detects_conflicting_locators():
    report = parse_files([chosen("交接.json", {
        "project": "甲",
        "rows": [
            {"kind": "counter", "statement": "一次。[D101@第16行]"},
            {"kind": "fact", "statement": "一份", "locators": [{"kb": "primary", "relative_path": "甲.txt"}]},
            {"kind": "claim", "project": "乙", "statement": "不可带入甲"},
            {"kind": "fact", "statement": "不应静默丢掉项目", "locators": [{"project": "乙", "relative_path": "乙.txt"}]},
        ],
    })])
    assert len(report["rows"]) == 2 and len(report["warnings"]) == 2
    for row in report["rows"]:
        assert row["project"] == row["locators"][0]["project"] == "甲"
    assert "不可带入" not in str(report)


def test_markdown_table_header_and_decimal_are_not_false_facts_or_list_numbers():
    report = parse_files([chosen("复算.md", """## 一、复算备忘
| 期次 | 金额 | 出处 |
| --- | ---: | :-- |
| 一期 | 1.5 | [Z1@92] |
1.5 是初值。
## 来源
|来源编号|资料库|相对路径|
|---|---|---|
|Z1|理论库|测试.pdf|
"""), chosen("页码.tsv", "来源编号\t印刷页\t文件页\nZ1\t92\t97\n")])
    cell, decimal = report["rows"]
    assert cell["kind"] == "fact" and cell["line"] == 4 and "金额" in cell["statement"]
    assert decimal["statement"] == "1.5 是初值。"
    ref = cell["locators"][0]
    assert ref["relative_path"] == "测试.pdf" and ref["page"] == 97


def test_numbered_segments_do_not_turn_into_pages_when_raw_numbers_coincide():
    report = parse_files([
        chosen("引注.csv", "文件,脚注,内容,来源编号,编号口径,定位值\n一稿,1,匿名转述,Z1,校对片段,92\n"),
        chosen("页码.tsv", "来源编号\t印刷页\t文件页\nZ1\t92\t97\n"),
    ])
    ref = report["rows"][0]["locators"][0]
    assert ref["range"] == "92" and "page" not in ref
