"""One checked writing list, three renderers. No attachment or active content."""

import io
import re

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt

from paper_rag.evidence_store import check
from paper_rag.review_export import _INVALID_XML


def collect(resolver, items, topic="", *, reasons=False, individual=False):
    accepted, skipped = [], []
    for item in items:
        label = "E-" + item["id"][:10].upper()
        proof = resolver.resolve(item)
        if not proof["valid"]:
            skipped.append(dict(code=label, reason=proof["reason"]))
            continue
        uses = []
        for link in item["uses"]:
            if individual or topic and topic not in (link["topic_id"], link["parent_id"]):
                continue
            if link["pending"]:
                skipped.append(dict(code=label, reason="论点已改，请复核原判断。"))
                continue
            uses.append(
                dict(title=link["title"], role=link["role"], reason=link["reason"] if reasons else "")
            )
        if not individual and (topic or item["uses"]) and not uses:
            continue
        title = item["title_snapshot"] if item["kb"] == "theory" else "资料 " + item["source_id"][:10].upper()
        accepted.append(
            dict(
                id=item["id"],
                rev=item["rev"],
                code=label,
                title=title,
                nature=item["nature"],
                quote=item["exact"],
                location=proof["location"],
                edition=proof["label"],
                version=item["source_rev"][:10],
                uses=uses,
            )
        )
    resolver.verify()
    return dict(rows=accepted, skipped=skipped)


def public_row(row, quotes):
    """Only explicitly granted fields. Do not leak theme names, reasons or adjacent text."""
    return {key: row[key] for key in ("id", "code", "title", "nature", "location", "edition", "version")} | {
        "roles": [u["role"] for u in row["uses"]],
        **({"quote": row["quote"]} if quotes else {}),
    }


def paragraphs(data):
    yield 1, "研究摘录 · " + data["scope"]
    yield 0, f"{data['time']}　共 {len(data['rows'])} 条"
    for row in data["rows"]:
        yield 2, row["code"] + "　" + row["nature"]
        yield -1, row["quote"]
        yield (
            0,
            "出处　" + " · ".join([row["title"], row["edition"], row["location"], "版本 " + row["version"]]),
        )
        for use in row["uses"]:
            yield 0, use["role"] + "　" + use["title"]
            if use["reason"]:
                yield 0, "研究者判断　" + use["reason"]


def render(data, fmt):
    check(data["rows"], "当前没有可输出的原句。请先核对出处。")
    check(fmt in ("md", "docx", "text"))
    if fmt == "docx":
        doc = Document()
        for name in ("Normal", "Heading 1", "Heading 2", "Quote"):
            style = doc.styles[name]
            style.font.name = "Calibri"
            style.element.rPr.rFonts.set(
                qn("w:eastAsia"), "宋体" if name in ("Quote", "Normal") else "微软雅黑"
            )
        doc.styles["Normal"].font.size = Pt(11)
        for level, text in paragraphs(data):
            check(not _INVALID_XML.search(text), "摘录含 Word 不支持的字符，请改用 Markdown 导出。")
            if level > 0:
                doc.add_heading(text, level)
            else:
                doc.add_paragraph(text, style="Quote" if level < 0 else "Normal")
        out = io.BytesIO()
        doc.save(out)
        return out.getvalue()
    chunks = []
    for level, text in paragraphs(data):
        if fmt == "md":
            text = re.sub(r"([\\<>&!*#\x60_\[\]|~])", r"\\\1", text)
            if level > 0:
                text = "#" * level + " " + text
            elif level < 0:
                text = "> " + text.replace("\n", "\n> ")
        chunks.append(text)
    return ("\n\n".join(chunks) + "\n").encode()
