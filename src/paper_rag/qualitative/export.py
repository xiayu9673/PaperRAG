"""Three offline renderers of the same revalidated analysis preview."""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from datetime import datetime

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt

from paper_rag.evidence_store import check
from paper_rag.qualitative.findings import UNITS, count_text
from paper_rag.review_export import _INVALID_XML

TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "md": "text/markdown",
    "csv": "text/csv",
}


def date_text(report):
    return (
        datetime.fromisoformat(report["stamp"])
        .astimezone()
        .isoformat(timespec="seconds")
    )


def scope(report):
    m = report.get("matrix")
    if m:
        yield f"{m['matched']} / {m['total']} 个案例有命中 · {count_text(m['counts'])}"
        yield f"比较条件　{m['criteria']} · 展示口径　{report['unit']} · 按{report['layout']}编排赋码依据"
        yield f"核对 {m['examined']} 条，版本或出处排除 {m['excluded']} 条，项目未归案例 {m['unassigned']} 条。"
        yield "同一位置、资料或赋码在合计中只计一次。明细可能跨案例重复。未见记录不能证明现象不存在。"
        if m["columns"] and m["case_totals"]:
            yield "矩阵概览 · " + report["unit"]
        if report["unit"] == "格内概括":
            yield "概括表的合计使用摘录数。"
    yield f"可回查原句 {len(report['sources'])} 条 · 排除记录 {len(report['skipped'])} 项"
    if not report["names"]:
        yield "案例名称已用代号代替。研究者填写的文字仍可能含身份信息。"


def grids(report):
    """Keep the same case and whole-table denominators when splitting wide tables."""
    m = report.get("matrix")
    if not m or not m["case_totals"]:
        return
    unit = next(k for k, v in UNITS.items() if v == report["unit"])

    def value(counts, cell=None):
        if unit == "presence":
            return "有" if counts["items"] else "未见"
        if unit == "summary" and cell:
            return cell["body"] or "未写概括"
        return str(counts["items" if unit == "summary" else unit])

    width = 2 if unit == "summary" else 4
    n = len(m["columns"])
    cells = [r for r in report["rows"] if r["section"] == "证据矩阵"]
    for start in range(0, n, width):
        columns = m["columns"][start : start + width]
        grid = [["案例", *columns, "全列合计"]]
        for i, line in enumerate(m["case_totals"]):
            group = cells[i * n + start : i * n + start + len(columns)]
            grid.append(
                [
                    line["case"],
                    *[value(x["counts"], x) for x in group],
                    value(line["counts"]),
                ]
            )
        grid.append(
            [
                "去重合计",
                *[value(x) for x in m["totals"][start : start + width]],
                value(m["counts"]),
            ]
        )
        yield grid


def word_grid(doc, rows):
    table = doc.add_table(rows=0, cols=len(rows[0]))
    table.style = "Table Grid"
    for i, values in enumerate(rows):
        tr = table.add_row()
        if i == 0:
            tr._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        for j, (cell, text) in enumerate(zip(tr.cells, values, strict=True)):
            check(
                not _INVALID_XML.search(text),
                "表格含 Word 无法保存的符号，请改用 CSV。",
            )
            run = cell.paragraphs[0].add_run(text)
            run.bold = i in (0, len(rows) - 1) or j == 0
            run.font.size = Pt(10)
            if i in (0, len(rows) - 1):
                shade = OxmlElement("w:shd")
                shade.set(qn("w:fill"), "E5F2EF" if not i else "F3F1EB")
                cell._tc.get_or_add_tcPr().append(shade)
    doc.add_paragraph()


def md_grid(rows):
    def text(value):
        return (
            re.sub(r"([\\<>&!*#\x60_\[\]|~])", r"\\\1", value)
            .replace("\r", " ")
            .replace("\n", " ")
        )

    lines = ["| " + " | ".join(map(text, row)) + " |" for row in rows]
    lines.insert(1, "| " + " | ".join(["---"] * len(rows[0])) + " |")
    return "\n".join(lines)


def paragraphs(report, quotes):
    yield 1, report["title"]
    yield 0, "分析时间　" + date_text(report).replace("T", " ")
    for line in scope(report):
        yield 0, line
    for grid in grids(report):
        yield 5, grid
    section, group = None, None
    for r in report["rows"]:
        if section != r["section"]:
            section = r["section"]
            group = None
            yield 2, section
        if group != r["title"]:
            group = r["title"]
            yield 3, group
        fields = [r.get(k, "") for k in ("case", "code", "topic", "role")]
        if r.get("counts"):
            fields = [count_text(r["counts"])]
        line = " · ".join(x for x in fields if x and x != group)
        if line:
            yield 0, line
        if r["body"]:
            yield 0, r["body"]
        if r["refs"]:
            yield (
                4,
                "依据　" + "、".join(report["sources"][k]["ref"] for k in r["refs"]),
            )
    if report["sources"]:
        yield 2, "出处与版本"
        for k, s in report["sources"].items():
            yield (
                4,
                " · ".join(
                    [
                        s["ref"],
                        s["source"],
                        s["edition"],
                        s["location"],
                        "版本 " + s["version"],
                    ]
                ),
            )
            if k in quotes:
                yield -1, quotes[k]
    if report["skipped"]:
        yield 2, "未计入与待核"
        for x in report["skipped"]:
            yield 0, x["label"] + "　" + x["reason"]


def csv_text(value):
    if not isinstance(value, str):
        return value
    # Quoting a CSV field alone does not prevent a spreadsheet from executing it.
    lead = unicodedata.normalize("NFKC", value)
    lead = re.sub(r"^[\s\x00-\x1f\ufeff\u200b-\u200f]+", "", lead)
    if lead.startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")):
        return "'" + value
    return value


def csv_file(report, quotes):
    stream = io.StringIO(newline="")
    out = csv.writer(stream, quoting=csv.QUOTE_ALL)

    def put(*values):
        out.writerow([csv_text(x) for x in values] + [""] * (19 - len(values)))

    put(
        "类别",
        "项目",
        "案例",
        "编码",
        "问题或论点",
        "材料作用",
        "内容",
        "摘录数",
        "资料数",
        "赋码次数",
        "赋码去重键",
        "摘录编号",
        "资料代号",
        "文字版本",
        "位置",
        "来源版本",
        "原句",
        "案例分母",
        "命中案例",
    )
    put(
        "分析口径",
        report["title"],
        "",
        "",
        "",
        "",
        date_text(report) + "\n" + "\n".join(scope(report)),
    )
    m = report.get("matrix")
    if m:
        c = m["counts"]
        put(
            "全表去重合计",
            report["unit"],
            "",
            "",
            "",
            "",
            m["criteria"],
            c["items"],
            c["sources"],
            c["marks"],
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            m["total"],
            m["matched"],
        )
        for line in m["case_totals"]:
            c = line["counts"]
            put(
                "行去重合计",
                line["case"],
                line["case"],
                "",
                "",
                "",
                "",
                c["items"],
                c["sources"],
                c["marks"],
            )
        for name, c in zip(m["columns"], m["totals"], strict=True):
            put(
                "列去重合计",
                name,
                "",
                name,
                "",
                "",
                "",
                c["items"],
                c["sources"],
                c["marks"],
            )
    for r in report["rows"]:
        c = r.get("counts", {})
        put(
            r["section"],
            r["title"],
            r.get("case", ""),
            r.get("code", ""),
            r.get("topic", ""),
            r.get("role", ""),
            r["body"],
            c.get("items", ""),
            c.get("sources", ""),
            c.get("marks", ""),
            r.get("assignment", ""),
            " ".join(report["sources"][i]["ref"] for i in r["refs"]),
        )
    for k, s in report["sources"].items():
        put(
            "出处与版本",
            s["ref"],
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            s["ref"],
            s["source"],
            s["edition"],
            s["location"],
            s["version"],
            quotes.get(k, ""),
        )
    for r in report["skipped"]:
        put("未计入", r["label"], "", "", "", "", r["reason"])
    return stream.getvalue().encode("utf-8-sig")


def render(report, quotes, fmt):
    if fmt == "csv":
        return csv_file(report, quotes)
    if fmt == "md":
        blocks = []
        for level, text in paragraphs(report, quotes):
            if level == 5:
                blocks.append(md_grid(text))
                continue
            # Escape embedded HTML, links and headings on every user-provided line.
            safe = re.sub(r"([\\<>&!*#\x60_\[\]|~])", r"\\\1", text)
            if level in (1, 2, 3):
                safe = "#" * level + " " + safe.replace("\n", " ")
            elif level == -1:
                safe = "> " + safe.replace("\n", "\n> ")
            blocks.append(safe)
        return ("\n\n".join(blocks) + "\n").encode()
    doc = Document()
    doc.core_properties.author = "PaperRAG"
    for name in ("Normal", "Heading 1", "Heading 2", "Heading 3", "Quote", "Caption"):
        style = doc.styles[name]
        style.font.name = "Calibri"
        style.element.rPr.rFonts.set(
            qn("w:eastAsia"), "微软雅黑" if name.startswith("Heading") else "宋体"
        )
    doc.styles["Normal"].font.size = Pt(11)
    doc.styles["Normal"].paragraph_format.line_spacing = 1.4
    for level, text in paragraphs(report, quotes):
        if level == 5:
            word_grid(doc, text)
            continue
        check(
            not _INVALID_XML.search(text),
            "部分文字含 Word 无法保存的符号。请改用 Markdown 或 CSV。",
        )
        if level in (1, 2, 3):
            doc.add_heading(text, level)
        else:
            doc.add_paragraph(
                text, style={-1: "Quote", 4: "Caption"}.get(level, "Normal")
            )
    stream = io.BytesIO()
    doc.save(stream)
    return stream.getvalue()
