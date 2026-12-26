"""Read only the chosen manuscript. Keep references attached to their actual positions."""

from __future__ import annotations

import io
import re
from collections import Counter
from difflib import SequenceMatcher
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from paper_rag.evidence_store import check
from paper_rag.office_input import validate_package

NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
NOTES = {"footnoteReference": "footnote", "endnoteReference": "endnote"}
SKIP = {"del", "moveFrom", "instrText", "delText", "pPr", "rPr", "commentReference"}
FLAGS = {
    "ins": "有未决修订",
    "del": "有未决修订",
    "moveFrom": "有未决修订",
    "moveTo": "有未决修订",
    "fldChar": "文献域须人工核对",
    "fldSimple": "文献域须人工核对",
    "instrText": "文献域须人工核对",
    "txbxContent": "文本框须人工核对",
}
CITE = re.compile(r"\[(\d{1,4}(?:\s*[-,，、–]\s*\d{1,4})*)\](?![\s第\d]*号|年|\()")
DOC_NO_PREFIX = re.compile(
    r"(?:发|办|函|字|文|厅|政|财|农|国|中|省|市|县|委|部|局|令|规|通|法|院|署|总|行|银|保|证|监|税|人|社|教|科|工|信|商|民|建|交|水|林|卫|健|环|改|贸)\s*$"
)
QUOTE = re.compile(r'“([^”\n]+)”|「([^」\n]+)」|"([^"\n]+)"')
RISK = re.compile(r"部分|少数|某些|可能|仅|未|无|不|否|多数|均|所有|必然|总是|普遍|导致|因此|\d+")


def _local(elem):
    return elem.tag.rsplit("}", 1)[-1]


def _paragraph(elem):
    parts, refs, flags = [], [], set()
    pos = 0

    def visit(node):
        nonlocal pos
        key = _local(node)
        if key in FLAGS:
            flags.add(FLAGS[key])
        if key in SKIP or key == "txbxContent":
            return
        if key in NOTES:
            refs.append(dict(kind=NOTES[key], id=node.get(NS + "id", ""), offset=pos))
            return
        if key in ("t", "br", "cr", "tab"):
            value = (node.text or "") if key == "t" else "\t" if key == "tab" else "\n"
            parts.append(value)
            pos += len(value)
            return
        for sub in node:
            visit(sub)

    visit(elem)
    return dict(text="".join(parts), notes=refs, manual=sorted(flags))


def _body(node, table=False, pending=False):
    for sub in node:
        name = _local(sub)
        if name == "p":
            row = _paragraph(sub)
            if pending:
                row["manual"].append("有未决修订")
            if row["text"].strip() or row["manual"] or row["notes"]:
                yield dict(row, table=table)
        elif name in ("del", "moveFrom", "altChunk"):
            yield dict(text="", notes=[], manual=["有未决修订或嵌入内容"], table=table)
        elif name not in ("sectPr", "tblPr", "trPr", "tcPr"):
            yield from _body(sub, table or name == "tbl", pending or name in ("ins", "moveTo"))


def parse_docx_structured(stream):
    validate_package(stream, spreadsheet=False)
    with ZipFile(stream) as z:
        root = ET.fromstring(z.read("word/document.xml"))
        body = root.find(NS + "body")
        check(body is not None, "找不到正文，请另存为普通 Word 文档。")
        items = list(_body(body))
        notes = {}
        for kind in ("footnote", "endnote"):
            path = "word/" + kind + "s.xml"
            if path not in z.namelist():
                continue
            for node in ET.fromstring(z.read(path)).findall(NS + kind):
                ident = node.get(NS + "id", "")
                if node.get(NS + "type", "normal") != "normal" or ident in ("-1", "0"):
                    continue
                check((kind, ident) not in notes, "文稿的注释编号重复，请核对原件。")
                sub = list(_body(node))
                notes[kind, ident] = dict(
                    content="\n".join(row["text"] for row in sub),
                    manual=sorted({x for row in sub for x in row["manual"]}),
                )
    unused = set(notes)
    for p in items:
        for ref in p["notes"]:
            k = ref["kind"], ref["id"]
            unused.discard(k)
            note = notes.get(k, dict(content="", manual=["未找到注释正文"]))
            ref["content"] = note["content"]
            p["manual"].extend(note["manual"])
            pos = ref["offset"]
            ref["context"] = p["text"][max(0, pos - 80) : pos + 30]
    return items, sorted(unused)


def _keys(text):
    for m in CITE.finditer(text):
        inner = m[1].strip()
        if re.fullmatch(r"(?:19|20)\d{2}", inner):
            prefix = text[max(0, m.start() - 12) : m.start()]
            if DOC_NO_PREFIX.search(prefix):
                continue
        for item in re.split("[,，、]", m[1]):
            ends = re.split("[-–]", item)
            lo, hi = int(ends[0]), int(ends[-1])
            if 0 < lo <= hi and hi - lo < 100:
                yield from range(lo, hi + 1)


def parse(raw: bytes, suffix: str):
    check(
        suffix in (".docx", ".md") and 0 < len(raw) <= 16 * 1024**2,
        "请选择 16 MB 以内的 DOCX 或 Markdown 稿件。",
    )
    if suffix == ".docx":
        items, unused = parse_docx_structured(io.BytesIO(raw))
    else:
        items = [
            dict(text=s, notes=[], table=False, manual=[])
            for s in raw.decode("utf-8-sig").splitlines()
            if s.strip()
        ]
        unused = []
    check(
        0 < len(items) <= 10000 and sum(len(x["text"]) for x in items) <= 600000,
        "请选有正文的稿件。长稿请按章节分别核查。",
    )
    cited, bib, at_end = set(), Counter(), False
    for n, p in enumerate(items, 1):
        text = p["text"]
        if re.fullmatch(r"参考文献|references|主要参考文献", text.strip(" \t#*：:"), re.I):
            at_end = True
        p["paragraph"] = n
        p["bibliography"] = at_end
        p["quotes"] = (
            []
            if at_end
            else [
                dict(quote=next(g for g in m.groups() if g), offset=m.start())
                for m in QUOTE.finditer(text)
            ]
        )
        if at_end:
            entry = re.match(r"^\s*\[(\d+)\]", text)
            if entry:
                bib[int(entry[1])] += 1
        else:
            cited.update(_keys(text))
            for ref in p["notes"]:
                cited.update(_keys(ref["content"]))
            if re.search("[①-⑳]", text):
                p["manual"].append("手打注号需核对")
            if text.count("“") != text.count("”") or text.count('"') % 2:
                p["manual"].append("引号不成对或跨段")
    return dict(
        paragraphs=items,
        orphan_notes=unused,
        missing_references=sorted(cited - bib.keys()),
        unused_references=sorted(bib.keys() - cited),
        duplicate_references=sorted(k for k in bib if bib[k] > 1),
    )


def _note_bindings(row):
    # Nearby prose and Word's internal note ids can change independently.
    return [(n["kind"], n["offset"], n["content"]) for n in row["notes"]]


def compare(current, prior=None):
    """Only reuse a unique, unchanged anchor. Never treat a text diff as a verdict."""
    old = prior["paragraphs"] if prior else []
    new = current["paragraphs"]
    text_a, text_b = [[r["text"] for r in seq] for seq in (old, new)]
    counts_a, counts_b = Counter(text_a), Counter(text_b)
    positions = {t: i for i, t in enumerate(text_a) if counts_a[t] == 1}
    pairs = {}
    if prior:
        for op, i, j, k, l in SequenceMatcher(None, text_a, text_b).get_opcodes():
            if op == "replace" and j - i == l - k:
                pairs.update((u, v) for u, v in zip(range(k, l), range(i, j)))
    result = []
    for j, p in enumerate(new):
        t = p["text"]
        risk = list(p["manual"])
        i = positions.get(t)
        before = None
        if counts_b[t] > 1 or counts_a[t] > 1:
            risk.append("重复段落，需确认对应位置")
        elif i is not None:
            if _note_bindings(old[i]) != _note_bindings(p):
                risk.append("脚注或尾注变化")
            if i != j or p["table"] != old[i]["table"]:
                risk.append("位置变化，请核对语境")
        elif prior:
            i = pairs.get(j)
            if i is None or text_a[i] in counts_b or counts_a[text_a[i]] != 1:
                risk.append("新增或无法唯一定位")
            else:
                before = text_a[i]
                risk.append("表述变化")
                if RISK.findall(t) != RISK.findall(before):
                    risk.append("范围、否定、数字或因果表达有变")
                if _note_bindings(p) != _note_bindings(old[i]):
                    risk.append("关联注释变化")
        if risk or not prior:
            result.append(dict(p, manual=sorted(set(risk)), previous=before))
    removed = [i + 1 for i, t in enumerate(text_a) if t not in counts_b and i not in pairs.values()]
    return dict(
        changes=result,
        removed_or_unmatched=removed,
        **{k: v for k, v in current.items() if k != "paragraphs"},
    )
