"""Turn only the selected public text and note bodies into a fresh, editable DOCX.

The preview is also the local label -> Word note/paragraph map. Keep it outside
the file. Confirmations, notebook rows and evidence are not document fields.
"""

from __future__ import annotations

import io
import re
from bisect import bisect_right
from collections import defaultdict
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import CONTENT_TYPE as CT, RELATIONSHIP_TYPE as RT
from docx.opc.oxml import serialize_part_xml
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.oxml.numbering import CT_Num
from docx.shared import Mm, Pt, RGBColor

from paper_rag.evidence_store import check, string
from paper_rag.review_export import _INVALID_XML

from .anchors import _DEF, _MARK
from .drafts import IDENTITY, _private_columns
from .manuscript import _bibliography_span

_KINDS = {
    "footnote": (CT.WML_FOOTNOTES, RT.FOOTNOTES),
    "endnote": (CT.WML_ENDNOTES, RT.ENDNOTES),
}
_SIZE = "稿件过长，请按章节拆分后分别导出。"
_PATH = re.compile(
    r"file\s*:/{1,3}|[a-z]:[/\\](?!/)|\\\\|(?:\.\.|~)[/\\]|/(?:Users|home|Volumes|private|tmp)/"
    r"|(?:^|[\s（(【\[「“：:，、；])/(?!/)[^\s/]+(?:/|\.\w+)", re.I | re.M,
)
_ACTIVE = re.compile(
    r"<\s*(?:script|iframe|object|embed|w:instrText|w:fldSimple)\b"
    r"|(?:java|vb)script\s*:|\bDDEAUTO\b|<!--", re.I,
)
_MARK_START = re.compile(r"(?<!\\)\[\^")
_NUMBER = re.compile(r"^ {0,3}([1-9]\d{0,2})\.[ \t]+(.+)$")


def _public(value, where):
    # Plain URLs in citations stay plain text. Never turn pasted markup, URLs
    # or local file names into relationships, fields or attached resources.
    check(not _INVALID_XML.search(value), f"{where}含有 Word 无法保存的符号，请检查后重试。")
    check(not _ACTIVE.search(value), f"{where}含有脚本、批注或外部指令，请只保留公开文字。")
    # A parenthesized local locator adjacent to a URL is still private.
    plain = re.sub(r"https?://[^\s，。；、（）()【】\[\]「」“”]+", " ", value, flags=re.I)
    check(not _PATH.search(plain), f"{where}疑似含本机路径，请改为可公开的出处。")
    check(not IDENTITY.search(value), f"{where}疑似含身份对照，请先匿名化。")


def _add(definitions, label, content, excerpt=""):
    check(isinstance(label, str), "请输入注释标签。")
    if mark := _MARK.fullmatch(label):
        label = mark[1]
    check(_MARK.fullmatch(f"[^{label}]") and "|" not in label and not _INVALID_XML.search(label),
          "请用不含空格、方括号或竖线的短标签标注注释。")
    check(label not in definitions, "注释定义重复。每个标签只保留一份完整注文，多处出处可合写一注。")
    content = string(content, 600000).replace("\r\n", "\n").replace("\r", "\n")
    check(content, "有空白注释，请补全注文或删除标记。")
    check(not _MARK_START.search(content), "注释内还有注号，请把各处出处写在同一注中。")
    _public(content, f"第 {len(definitions) + 1} 条注文")
    definitions[label] = (content, string(excerpt, 600000))


def _lines(text, notes, definitions):
    """Markdown footnote definitions may continue on indented lines."""
    check(isinstance(notes, (list, tuple, dict)), "请逐条填写注释标签和注文。")
    check(len(notes) <= 10000, _SIZE)
    if isinstance(notes, dict):
        notes = [dict(label=k, content=v) for k, v in notes.items()]
    size = 0
    for item in notes:
        check(isinstance(item, dict), "请逐条填写注释标签和注文。")
        _add(definitions, item.get("label"), item.get("content"), item.get("excerpt", ""))
        size += len(item["content"]) + len(item.get("excerpt", ""))
        check(size <= 2_000_000, _SIZE)

    lines = text.split("\n")
    body = []
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        i += 1
        check(not re.match(r"^ {0,3}(~~~|```)", line), "请移除代码围栏，核对需要交付的正文和注文。")
        if match := _DEF.match(line):
            parts = [match[2]]
            while i < len(lines) and (lines[i].startswith(("    ", "\t")) or not lines[i].strip()):
                if lines[i].strip():
                    parts.append(lines[i].strip())
                i += 1
            _add(definitions, match[1], "\n".join(parts))
            body.append("")
        else:
            body.append(line)
    return body


def _cells(line):
    cells = re.split(r"(?<!\\)\|", line.strip())
    if len(cells) < 2:
        return []
    return [s.strip().replace(r"\|", "|") for s in cells[int(not cells[0]):len(cells)-int(not cells[-1])]]


def _blocks(lines):
    i = table = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line:
            continue
        head = _cells(line) if "|" in line and i < len(lines) else []
        rule = _cells(lines[i]) if head else []
        if rule and all(re.fullmatch(":?-{3,}:?", s) for s in rule):
            table += 1
            check(len(head) <= 63, "表格超过 Word 的 63 列限制，请拆表后重试。")
            check(len(head) == len(rule), f"第 {table} 个表格的表头和分隔行列数不同。")
            i += 1
            cells = head
            row = 0
            while cells:
                row += 1
                check(len(cells) == len(head), f"第 {table} 个表格第 {row} 行列数不符，请检查竖线。")
                for col, s in enumerate(cells, 1):
                    yield dict(text=s, style="Table Header" if row == 1 else "Table Cell",
                               table=True, table_index=table, row=row, column=col, columns=len(head))
                cells = _cells(lines[i]) if i < len(lines) and "|" in lines[i] else []
                if cells:
                    i += 1
        elif m := re.match(r"^ {0,3}(#{1,6})[ \t]+(.+)$", line):
            yield dict(text=m[2], style=f"Heading {len(m[1])}", table=False)
        elif m := re.match(r"^ {0,3}[-+*][ \t]+(.+)$", line):
            yield dict(text=m[1], style="List Bullet", table=False)
        else:
            yield dict(text=line, style="Normal", table=False)


def _inline(row, calls):
    text = row["text"]
    if "[^" not in text:
        return
    masked = re.sub(r"(?<!\\)`+[^`]*`+", lambda m: " " * len(m[0]), text)
    start = removed = 0
    parts = []
    for token in _MARK_START.finditer(masked):
        mark = _MARK.match(masked, token.start())
        check(mark, "有不完整的注号，请使用 [^标签]。")
        check(mark[1] not in calls, "同一注号在正文出现多次，请为每个引用位置使用不同标签。")
        calls[mark[1]] = (row, mark.start() - removed)
        parts.append(text[start:mark.start()])
        start = mark.end()
        removed += len(mark[0])
    parts.append(text[start:])
    row["text"] = "".join(parts)
    check(row["text"].strip() or not removed, "注号需要与所指文字放在同一段或同一单元格。")


def _bind(rows, calls, definitions):
    """Explicit markers win. Only use implicit placement for a unique literal selection."""
    check(calls.keys() <= definitions.keys(), "正文有注号缺少注文，请补上对应的 [^标签]: 注文。")
    check(len(definitions) <= 10000, _SIZE)
    body = None
    for label, (_, excerpt) in definitions.items():
        if label in calls:
            row, offset = calls[label]
            if excerpt:
                text = row["text"]
                pos = text.find(excerpt)
                check(pos >= 0 and pos + len(excerpt) <= offset and pos == text.rfind(excerpt),
                      "登记的摘录与注号位置不符或在段内重复，请核对标记和摘录。")
            continue
        check(excerpt, "存在没有对应正文标记的注文，请补上 [^标签] 或移除未用的注释。")
        if body is None:
            starts = []
            start = 0
            for row in rows:
                starts.append(start)
                start += len(row["text"]) + 1
            body = "\n".join(r["text"] for r in rows)
        pos = body.find(excerpt)
        check("\n" not in excerpt and pos >= 0, "没有找到完整的单段摘录，请在正文直接标注引用位置。")
        check(body.rfind(excerpt) == pos, "摘录出现多次，请在所选位置直接加上 [^标签]。")
        index = bisect_right(starts, pos) - 1
        calls[label] = rows[index], pos - starts[index] + len(excerpt)

    result = []
    for label, (row, offset) in sorted(calls.items(), key=lambda x: (x[1][0]["paragraph"], x[1][1])):
        text = row["text"]
        result.append(dict(label=label, id=str(len(result)+1), paragraph=row["paragraph"],
                           offset=offset, content=definitions[label][0], table=row["table"],
                           context=text[max(0, offset-80):offset+30]))
    return result


def _plan(text, notes, kind, title):
    check(isinstance(kind, str) and kind in _KINDS, "请选择脚注或尾注。")
    title = string(title, 600)
    check(not re.search(r"[\r\n]|\[\^", title), "标题请用单行文字。需带注号时请在正文内使用 Markdown 标题。")
    _public(title, "标题")
    check(isinstance(text, str) and text.strip(), "请先选择需要导出的正文。")
    check(len(text) <= 2_000_000, _SIZE)
    # Only explicit boundaries separate a public paper from a conversation.
    # Never guess that a section heading denotes a private note.
    markers=list(re.finditer(r"</?paper>",text,re.I))
    if markers:
        check([m.group().lower() for m in markers]==["<paper>","</paper>"],
              "正文标记缺失或重复，请仅保留一对 <paper> 和 </paper>，或只粘贴正文。")
        text=text[markers[0].end():markers[1].start()].strip()
        check(text,"正文标记之间没有文字。请先放入正文和注文。")
    text = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    check(not _INVALID_XML.search(text), "正文含有 Word 无法保存的符号，请检查后重试。")
    definitions, calls = {}, {}
    rows = [dict(text=title, style="Title", table=False, paragraph=1)] if title else []
    for row in _blocks(_lines(text, notes, definitions)):
        rows.append(row)
        check(len(rows) <= 20000, _SIZE)
    # Keep literal item numbers in bibliographies. Word's automatic list numbers
    # would otherwise hide reference keys from the manuscript reader.
    start, stop = _bibliography_span(rows)
    paragraphs = []
    headers = defaultdict(list)
    for i, row in enumerate(rows):
        if row["style"] == "Normal" and not start <= i < stop and (m := _NUMBER.match(row["text"])):
            row.update(text=m[2], style="List Number", number=int(m[1]))
        if row["style"] != "Title":
            _inline(row, calls)
        if row["style"] == "Table Header":
            headers[row["table_index"]].append(row["text"].strip(" *_`"))
        if row["text"].strip():
            paragraphs.append(row)
            row["paragraph"] = len(paragraphs)
            _public(row["text"], f"第 {len(paragraphs)} 段")
    for index, columns in headers.items():
        check(not _private_columns(columns), f"第 {index} 个表格疑似含身份对照，请先匿名化。")
    body = paragraphs[bool(title):]
    check(body, "没有找到可导出的正文，请检查标题和注释。")
    check(len(paragraphs) <= 10000 and sum(len(r["text"]) for r in paragraphs) <= 600000, _SIZE)
    ordered = _bind(body, calls, definitions)
    return dict(title=title, kind=kind, paragraphs=paragraphs, notes=ordered), rows


def preview(text, notes=(), *, kind="footnote", title="") -> dict:
    """Return all outgoing text and positions, including non-empty table cells.

    Use inline [^label]: definitions, {label: content}, or rows containing
    label, content and optionally excerpt. A label must identify exactly one
    call site. The title counts as a paragraph but is never an implicit target.
    Offsets count Unicode code points in the paragraph without the note marks.
    """
    return _plan(text, notes, kind, title)[0]


def _style(doc, name, points, *, heading=False):
    style = doc.styles[name]
    style.font.size = Pt(points)
    style.font.name = "Times New Roman"
    fonts = style.element.rPr.rFonts
    for key in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme"):
        fonts.attrib.pop(qn("w:" + key), None)
    fonts.set(qn("w:eastAsia"), "黑体" if heading else "宋体")
    fmt = style.paragraph_format
    fmt.space_after = Pt(6 if heading else 0)
    fmt.line_spacing = 1.5
    if heading:
        style.font.color.rgb = RGBColor(0, 0, 0)
        style.font.bold = True
        style.font.italic = False
        fmt.space_before = Pt(12)
        fmt.keep_with_next = True
    return style


def _document():
    doc = Document()
    # Discard stock properties, thumbnail, bibliography, and the template's
    # parallel copy of styles. No paths or properties from any source document.
    for rel in list(doc.part.package.rels.values()):
        if rel.reltype != RT.OFFICE_DOCUMENT:
            del doc.part.package.rels[rel.rId]
    for rel in list(doc.part.rels.values()):
        if rel.reltype == RT.CUSTOM_XML or rel.reltype.endswith("/stylesWithEffects"):
            doc.part.drop_rel(rel.rId)
    doc.settings.element.remove_all("w:savePreviewPicture")
    section = doc.sections[0]
    section.page_width, section.page_height = Mm(210), Mm(297)
    section.left_margin = section.right_margin = Mm(28)
    section.top_margin = section.bottom_margin = Mm(25)
    _style(doc, "Normal", 12)
    title = _style(doc, "Title", 18, heading=True)
    title.element.pPr.remove_all("w:pBdr")
    title.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    for n, size in enumerate((16, 14, 13, 12, 12, 12), 1):
        _style(doc, f"Heading {n}", size, heading=True)
    return doc


def _element(tag, **attrs):
    elem = OxmlElement("w:" + tag)
    for name, value in attrs.items():
        elem.set(qn("w:" + name), str(value))
    return elem


def _note_part(doc, kind, notes):
    name = kind.capitalize()
    style = doc.styles.add_style(name + " Text", WD_STYLE_TYPE.PARAGRAPH)
    style.base_style = doc.styles["Normal"]
    style.font.size = Pt(10)
    style.paragraph_format.line_spacing = 1.2
    style.paragraph_format.space_before = Pt(2)
    ref = doc.styles.add_style(name + " Reference", WD_STYLE_TYPE.CHARACTER)
    ref.font.superscript = True

    root = _element(kind + "s")
    settings = _element(kind + "Pr")
    settings.append(_element("numFmt", val="decimal"))
    for n, tag in ((-1, "separator"), (0, "continuationSeparator")):
        settings.append(_element(kind, id=n))
        separator = _element(kind, id=n, type=tag)
        separator.append(_element("p"))
        separator[0].add_r().append(_element(tag))
        root.append(separator)
    doc.settings.element.insert_element_before(settings, "w:compat", "w:docVars", "w:rsids")
    for item in notes:
        note = _element(kind, id=item["id"])
        p = _element("p")
        p.style = style.style_id
        mark = p.add_r()
        mark.style = ref.style_id
        # Add visual breathing room without a leading tab/space in the note
        # text. The manuscript reader compares that text exactly across drafts.
        mark.get_or_add_rPr().append(_element("spacing", val=50))
        mark.append(_element(kind + "Ref"))
        p.add_r().text = item["content"]
        note.append(p)
        root.append(note)

    content_type, relationship = _KINDS[kind]
    part = Part(PackURI(f"/word/{kind}s.xml"), content_type, serialize_part_xml(root), doc.part.package)
    doc.part.relate_to(part, relationship)
    return ref.style_id


def _paragraphs(doc, rows):
    numbering = doc.part.numbering_part.element
    template_id = doc.styles["List Number"].element.pPr.numPr.numId.val
    abstract_id = numbering.num_having_numId(template_id).abstractNumId.val
    num_id = max(item.numId for item in numbering.num_lst)
    last = None
    for row in rows:
        if row["table"]:
            if row["column"] == 1:
                if row["row"] == 1:
                    table = doc.add_table(rows=0, cols=row["columns"])
                    table.style = "Table Grid"
                tr = table.add_row()
                if row["row"] == 1:
                    tr._tr.get_or_add_trPr().append(_element("tblHeader"))
                cells = tr.cells
            p = cells[row["column"] - 1].paragraphs[0]
            p.paragraph_format.line_spacing = 1.2
            if row["row"] == 1:
                p.paragraph_format.keep_with_next = True
        else:
            p = doc.add_paragraph()
            if row["style"] == "Normal":
                p.paragraph_format.first_line_indent = Pt(24)
            else:
                p.style = row["style"]
            if "number" in row:
                if last is None or row["number"] != last + 1:
                    num_id += 1
                    num = CT_Num.new(num_id, abstract_id)
                    num.add_lvlOverride(0).add_startOverride(row["number"])
                    numbering.append(num)
                fmt = p._p.get_or_add_pPr().get_or_add_numPr()
                fmt.get_or_add_ilvl().val = 0
                fmt.get_or_add_numId().val = num_id
        last = row.get("number")
        yield row, p


def render(text, notes=(), *, kind="footnote", title="") -> bytes:
    """Render the same validated plan shown by preview(). No disk or library access."""
    plan, rows = _plan(text, notes, kind, title)
    doc = _document()
    by_paragraph = defaultdict(list)
    if plan["notes"]:
        ref = _note_part(doc, kind, plan["notes"])
        for note in plan["notes"]:
            by_paragraph[note["paragraph"]].append(note)
    for row, p in _paragraphs(doc, rows):
        offset = 0
        for note in by_paragraph.get(row.get("paragraph"), ()):
            if offset < note["offset"]:
                p.add_run(row["text"][offset:note["offset"]])
            mark = p._p.add_r()
            mark.style = ref
            mark.append(_element(kind + "Reference", id=note["id"]))
            offset = note["offset"]
        if offset < len(row["text"]):
            p.add_run(row["text"][offset:])
        if row["table"]:
            for run in p.runs:
                run.font.size = Pt(10.5)
                if row["row"] == 1:
                    run.bold = True
    if rows[-1]["table"]:
        doc.add_paragraph()
    output = io.BytesIO()
    doc.save(output)
    check(output.tell() <= 16 * 1024**2, _SIZE)
    # Notebook anchors use a digest of the delivered file. The OPC writer
    # timestamps each member at save time, even for an unchanged manuscript.
    stable = io.BytesIO()
    with ZipFile(output) as original, ZipFile(stable, "w") as package:
        for name in sorted(original.namelist()):
            info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 0
            package.writestr(info, original.read(name), compress_type=ZIP_DEFLATED)
    return stable.getvalue()
