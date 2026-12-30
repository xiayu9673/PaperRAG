"""Read only the chosen manuscript. Keep references attached to their actual positions."""

from __future__ import annotations

import io
import re
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from typing import NamedTuple
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from paper_rag.evidence_store import check
from paper_rag.office_input import validate_package
from paper_rag.research.word_fields import resolve_fields

NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
NOTES = {"footnoteReference": "footnote", "endnoteReference": "endnote"}
SKIP = {"del", "moveFrom", "delText", "pPr", "rPr", "commentReference"}
FLAGS = {
    "ins": "有未决修订",
    "del": "有未决修订",
    "moveFrom": "有未决修订",
    "moveTo": "有未决修订",
    "txbxContent": "文本框须人工核对",
}
CITE = re.compile(r"[\[［](\d{1,4}(?:\s*[-,，、–]\s*\d{1,4})*)[\]］](?![\s第\d]*号|年|\()")
DOC_NO_PREFIX = re.compile(
    r"(?:发|办|函|字|文|厅|政|财|农|国|中|省|市|县|委|部|局|令|规|通|法|院|署|总|行|银|保|证|监|税|人|社|教|科|工|信|商|民|建|交|水|林|卫|健|环|改|贸)\s*$"
)
QUOTE = re.compile(r'“([^”\n]+)”|「([^」\n]+)」|"([^"\n]+)"')
RISK = re.compile(r"部分|少数|某些|可能|仅|未|无|不|否|多数|均|所有|必然|总是|普遍|导致|因此|\d+")


def _local(elem):
    return elem.tag.rsplit("}", 1)[-1]


def _paragraph(elem):
    parts, refs, flags, fields = [], [], set(), []
    pos = 0

    def visit(node):
        nonlocal pos
        key = _local(node)
        if key in FLAGS:
            flags.add(FLAGS[key])
        if key in SKIP or key == "txbxContent":
            return
        if key == "fldChar":
            marker = node.get(NS + "fldCharType")
            fields.append((marker if marker in ("begin", "separate", "end") else "broken", pos, ""))
            return
        if key == "instrText":
            fields.append(("instruction", pos, node.text or ""))
            return
        if key == "fldSimple":
            fields.extend([
                ("begin", pos, ""), ("instruction", pos, node.get(NS + "instr", "")), ("separate", pos, "")
            ])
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
        if key == "fldSimple":
            fields.append(("end", pos, ""))

    visit(elem)
    return dict(text="".join(parts), notes=refs, manual=sorted(flags), _fields=fields)


def _body(node, table=False, pending=False, *, toc_styles=(), heading_styles=(), toc=False):
    for sub in node:
        name = _local(sub)
        if name == "p":
            row = _paragraph(sub)
            style = sub.find(NS + "pPr/" + NS + "pStyle")
            style_id = style.get(NS + "val", "") if style is not None else ""
            if toc or style_id in toc_styles or _toc_style(style_id):
                row["toc"] = True
            if style_id in heading_styles or re.fullmatch(r"(?:Heading|标题)\s*\d+",style_id,re.I):
                row["heading"] = True
            if pending:
                row["manual"].append("有未决修订")
            if row["text"].strip() or row["manual"] or row["notes"] or row["_fields"]:
                yield dict(row, table=table)
        elif name in ("del", "moveFrom", "altChunk"):
            yield dict(text="", notes=[], manual=["有未决修订或嵌入内容"], table=table)
        elif name not in ("sectPr", "tblPr", "trPr", "tcPr"):
            gallery = sub.find(NS + "sdtPr/" + NS + "docPartObj/" + NS + "docPartGallery")
            contents = gallery is not None and gallery.get(NS + "val", "") in ("Table of Contents", "目录")
            yield from _body(
                sub, table or name == "tbl", pending or name in ("ins", "moveTo"),
                toc_styles=toc_styles, heading_styles=heading_styles, toc=toc or contents,
            )


def _toc_style(style):
    return re.fullmatch(r"(?:toc|目录)\s*\d+", style, re.I)


def _audit_text(row):
    # A note may have further paragraphs whose quotation offsets include this one.
    return "\n" * len(row["text"]) if row.get("toc") else row.get("_audit_text", row["text"])


def parse_docx_structured(stream):
    validate_package(stream, spreadsheet=False)
    with ZipFile(stream) as z:
        root = ET.fromstring(z.read("word/document.xml"))
        body = root.find(NS + "body")
        check(body is not None, "找不到正文，请另存为普通 Word 文档。")
        toc_styles,heading_styles = set(),set()
        if "word/styles.xml" in z.namelist():
            for style in ET.fromstring(z.read("word/styles.xml")).findall(NS + "style"):
                name = style.find(NS + "name")
                if name is not None and _toc_style(name.get(NS + "val", "")):
                    toc_styles.add(style.get(NS + "styleId"))
                if name is not None and re.fullmatch(r"(?:heading|标题)\s*\d+",name.get(NS+"val",""),re.I):
                    heading_styles.add(style.get(NS+"styleId"))
        items = list(_body(body, toc_styles=toc_styles,heading_styles=heading_styles))
        resolve_fields(items)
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
                sub = list(_body(node, toc_styles=toc_styles))
                resolve_fields(sub)
                notes[kind, ident] = dict(
                    content="\n".join(row["text"] for row in sub),
                    audit="\n".join(_audit_text(row) for row in sub),
                    manual=sorted({x for row in sub for x in row["manual"]}),
                )
    unused = set(notes)
    for p in items:
        for ref in p["notes"]:
            k = ref["kind"], ref["id"]
            unused.discard(k)
            note = notes.get(k, dict(content="", manual=["未找到注释正文"]))
            ref["content"] = note["content"]
            if note.get("audit", note["content"]) != note["content"]:
                ref["_audit_content"] = note["audit"]
            p["manual"].extend(note["manual"])
            pos = ref["offset"]
            ref["context"] = p["text"][max(0, pos - 80) : pos + 30]
    return items, sorted(unused)


def _keys(text, *, heading=False, numbers=()):
    for m in CITE.finditer(text):
        inner = m[1].strip()
        if heading and _PERIOD.fullmatch(inner):
            # Explicit citation cues or a matching bibliography number take
            # precedence over an apparent period in a heading.
            first, last = map(int, re.split("[-–]", inner))
            cue = re.search(r"(?:文献|参阅|参考|参照|见|据)\s*$", text[max(0, m.start() - 12):m.start()])
            if not cue and not any(number in numbers for number in range(first, last + 1)):
                continue
        if re.fullmatch(r"(?:19|20)\d{2}", inner):
            prefix = text[max(0, m.start() - 12) : m.start()]
            if DOC_NO_PREFIX.search(prefix):
                continue
        for item in re.split("[,，、]", m[1]):
            ends = re.split("[-–]", item)
            lo, hi = int(ends[0]), int(ends[-1])
            if 0 < lo <= hi and hi - lo < 100:
                yield from range(lo, hi + 1)


_BIB_HEADING = re.compile(
    r"(?:主要)?(?:参考文献(?:[与和及、]资料来源)?|资料来源[与和及、]参考文献|references|bibliography)", re.I
)
_BIB_GROUP = re.compile(
    r"(?:中文|外文|英文|中外文|学术|期刊|学位|政策|网络|档案|访谈|一手|二手|其他|主要|政府|研究)?"
    r"(?:文献|论文|专著|著作|期刊|文件|资料|资料来源|材料|报告|书籍|图书|文献类|专著类|论文类)"
)
_ENTRY_NUMBER = re.compile(r"^\s*(?:[\[［【](\d{1,5})[\]］】]|(\d{1,4})[.、．](?!\d))\s*")


def _heading(text):
    clean = re.sub(r"\s+", "", text).strip("#*：:")
    return re.sub(r"^(?:第[一二三四五六七八九十\d]+章|[（(]?[一二三四五六七八九十\d]+[)）、.．])", "", clean)


def _bibliography_span(items):
    # A plain-text contents page can repeat the title without a page number.
    # Prefer the later heading, unless the earlier one already starts a list.
    titles = [_heading(_audit_text(p)) for p in items]
    start = next((i for i in reversed(range(len(items))) if _BIB_HEADING.fullmatch(titles[i])), None)
    if start is None:
        return len(items), len(items)
    # Some drafts split “一、资料来源” and “二、参考文献” under the main heading.
    if titles[start] == "参考文献":
        for i in range(start - 1, -1, -1):
            if titles[i] == titles[start]:
                break
            if titles[i] == "资料来源" or _BIB_HEADING.fullmatch(titles[i]):
                if _ENTRY_NUMBER.match(_audit_text(items[i + 1])) or _BIB_GROUP.fullmatch(titles[i + 1]):
                    start = i
                break
    for i in range(start + 1, len(items)):
        if re.fullmatch(
            r"附录[一二三四五六七八九十\dA-Z]*|致谢|后记|appendix[A-Z\d]*|acknowledgments",
            titles[i], re.I,
        ):
            return start, i
    return start, len(items)


_NAME = r"(?:[\u3400-\u9fff·]{1,24}|[A-Za-z][A-Za-z'’-]{1,48})"
_YEAR_DIGITS = r"(?:1[6-9]|20)\d{2}"
_YEAR = rf"(?<!\d){_YEAR_DIGITS}[a-zA-Z]?(?!\d)"
_PERIOD = re.compile(
    rf"(?<!\d){_YEAR_DIGITS}\s*(?:年\s*)?(?:[-－—–―~～]{{1,2}}|至|到)\s*"
    rf"(?:{_YEAR_DIGITS}(?![\da-zA-Z])|今|现在)\s*年?"
)
_SHORT = re.compile(
    rf"(?P<name>{_NAME})(?:\s*(?:、|和|与|&|and)\s*{_NAME})?(?:等|\s+et al\.?)?"
    rf"(?P<sep>\s*[，,（(]\s*|\s+)(?P<year>{_YEAR})"
)
_NEXT_YEAR = re.compile(rf"\s*[,，、]\s*({_YEAR})(?!年)")
_TITLE_AFTER_YEAR = re.compile(r"\s*(?:[）)]\s*)?(?:[，,：:]\s*)?《([^《》]+)》")
_FULL = re.compile(rf"^\s*{_NAME}\s*(?:[：:,.，]\s*)?《")
_WORK_TYPE = re.compile(r"[\[［][JMDNCGAR](?:/OL)?[\]］]", re.I)
_EDITOR = re.compile(rf"(?:(?<!:)[/／]{{2}}|[，,。]\s*载于?)\s*(?P<name>{_NAME})")


class _Source(NamedTuple):
    author: str
    year: str
    title: str = ""

    def label(self):
        return f"{self.author}（{self.year}）"


def _author(name):
    name = re.sub(r"^(?:另参见|参见|详见|参阅|另见|另据|根据|正如|见|据)", "", name)
    name = re.split(r"(?<=..)[和与](?=..)", name, maxsplit=1)[0]
    return re.sub(r"(?:主编|编著|等|编|著)$", "", name)


def _publication_year(value):
    # Exclude subject periods in both chapter and collection titles.
    return re.search(_YEAR, _PERIOD.sub(" ", re.sub(r"《[^《》]*》", " ", value)))


def _source(text):
    """Use the chapter's first author and title, never the host volume's editor."""
    head = _EDITOR.split(text, maxsplit=1)[0]
    name = re.match(_NAME, head)
    work_type = _WORK_TYPE.search(head)
    date_text = text[work_type.end():] if work_type else text
    year = _publication_year(date_text)
    if not year and work_type:
        year = _publication_year(head[:work_type.start()])
    if not name or not year:
        return None
    title = re.search(r"《([^《》]+)》", head)
    if work_type and not title:
        title = re.search(r"[.．。]([^.\[［]+)$", head[:work_type.start()])
    author = _author(name[0])
    return _Source(author, year[0].lower(), title[1].strip() if title else "") if author else None


def _named_keys(text, note, known):
    if not re.search(_YEAR, text):
        return
    for part in re.split("[；;\n]", text):
        # A full note can contain other names, a venue and a year after the title.
        if note and (_FULL.match(part) or _WORK_TYPE.search(part)):
            if src := _source(part.strip()):
                yield src
            continue
        previous_end = None
        for m in _SHORT.finditer(part):
            author = _author(m["name"])
            before = part[m.start() - 1] if m.start() else ""
            if before in ("）", ")"):
                author = re.sub("^[和与及或]", "", author)
            if not note and author.casefold() not in known:
                # Chinese prose can abut a narrative citation. Strip explicit
                # reporting phrases, never an arbitrary surname prefix.
                lead = re.search(
                    r"(?:参见|参考|参照|援引|引用|沿用|根据|依据|借鉴|并据|具体见|^一?如)([^，。]+)$", author
                )
                if lead and lead[1].casefold() in known:
                    author = lead[1]
            if not author:
                continue
            # A date in prose or a fieldwork note does not imply a citation.
            sep = m["sep"].strip()
            if author.casefold() not in known and (
                part.startswith("年", m.end()) or not sep or _PERIOD.match(part, m.start("year"))
            ):
                continue
            grouped = previous_end is not None and previous_end == m.start() - 1 and before in ("，", ",")
            if not note and sep in ("，", ",", "") and before and before not in "(（ " and not grouped:
                continue
            title = _TITLE_AFTER_YEAR.match(part, m.end())
            yield _Source(author, m["year"].lower(), title[1].strip() if title else "")
            end = m.end()
            while extra := _NEXT_YEAR.match(part, end):
                if _PERIOD.match(part, extra.start(1)):
                    break
                yield _Source(author, extra[1].lower())
                end = extra.end()
            previous_end = end


def _audit_references(items, start, stop):
    """Match this draft independently. Entry numbers need not be its citation keys."""
    entries, numbers = {}, {}
    by_author, editors, by_title = defaultdict(list), defaultdict(list), defaultdict(list)
    for i in range(start + 1, stop):
        text = _audit_text(items[i]).strip()
        heading = _heading(text)
        if not text or items[i].get("toc") or _BIB_GROUP.fullmatch(heading) or _BIB_HEADING.fullmatch(heading):
            continue
        number = _ENTRY_NUMBER.match(text)
        if number:
            numbers[i] = int(number[1] or number[2])
            text = text[number.end():]
        src = entries[i] = _source(text)
        if src:
            by_author[src.author.casefold(), src.year[:4]].append(i)
            if src.title:
                by_title[src.title].append(i)
            editor = _EDITOR.search(text)
            if editor:
                editors[_author(editor["name"]).casefold(), src.year[:4]].append(i)

    reviewed = set()

    def review(i, reason):
        if reason not in items[i]["manual"]:
            items[i]["manual"].append(reason)
        reviewed.add(i)

    known = {name for name, _ in by_author}
    counts = Counter(numbers.values())
    cited, named, unresolved = set(), [], set()
    for i, p in enumerate(items):
        if p["bibliography"] or p.get("toc"):
            continue
        for note in [None, *p["notes"]]:
            text = note.get("_audit_content", note["content"]) if note else _audit_text(p)
            cited.update(_keys(text, heading=not note and p.get("heading"), numbers=counts))
            keys = list(_named_keys(text, note, known))
            named.extend((i, src, bool(note)) for src in keys)
            if note and not keys and start < stop:
                for title in re.findall(r"《([^《》]+)》", text):
                    review(i, "注释只识别到篇名，请核对作者和年份，出处待核")
                    unresolved.update(by_title.get(title.strip(), []))
    if named and cited:
        style = "mixed"
    elif named:
        style = "footnote" if all(note for _, _, note in named) else "author_year"
    elif cited:
        style = "numeric"
    else:
        style = "unknown"
        if start < stop:
            review(start, "未识别正文或注释的引文体例，书目对应关系待核")

    missing = sorted(cited - counts.keys())
    used = {i for i, number in numbers.items() if number in cited}
    unnumbered = entries.keys() - numbers.keys()
    if cited and unnumbered:
        # Automatic Word list numbers are not in w:t. Never infer them by position.
        if missing and not numbers:
            review(start, "书目未显示编号，正文编号待核")
            missing = []
        if not named:
            for i in unnumbered:
                unresolved.add(i)
                review(i, "书目编号待核")

    missing_names = set()
    incomplete = {i for i, src in entries.items() if not src and i not in used}
    if named:
        for i in incomplete:
            review(i, "书目作者或年份待核")
        unresolved.update(incomplete)
    for i, key, _ in named:
        identity = key.author.casefold(), key.year[:4]
        candidates = by_author.get(identity, [])
        if len(key.year) > 4:
            exact = [j for j in candidates if entries[j].year == key.year]
            if not exact and any(entries[j].year == key.year[:4] for j in candidates):
                review(i, "书目未列年份后缀，出处待核")
                unresolved.update(candidates)
                continue
            candidates = exact
        if key.title:
            exact = [j for j in candidates if entries[j].title == key.title]
            if candidates and not exact:
                review(i, "篇名与书目不一致，出处待核")
                unresolved.update(candidates)
                continue
            candidates = exact
        if len(candidates) == 1:
            used.add(candidates[0])
        elif candidates:
            review(i, "同一作者同年多篇，需按篇名或年份后缀核对，出处待核")
            unresolved.update(candidates)
        elif identity in editors:
            review(i, "引注可能指文集编者，请区分章节和文集，出处待核")
            unresolved.update(editors[identity])
        elif incomplete or start == stop:
            review(i, "未能可靠对应书目，出处待核")
        else:
            missing_names.add(key.label())

    unused = set()
    if style != "unknown":
        for i in entries.keys() - used - unresolved:
            unused.add(numbers[i] if i in numbers else entries[i].label())
    return dict(
        reference_style=style,
        reference_review_count=len(reviewed),
        missing_references=missing + sorted(missing_names),
        unused_references=sorted(unused, key=lambda k: (isinstance(k, str), k)),
        duplicate_references=sorted(k for k in counts if counts[k] > 1),
    )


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
    start, stop = _bibliography_span(items)
    for n, p in enumerate(items, 1):
        text = _audit_text(p)
        if suffix==".md" and re.match(r"^ {0,3}#{1,6}\s+",text):
            p["heading"]=True
        p["paragraph"] = n
        p["bibliography"] = start <= n - 1 < stop
        p["quotes"] = (
            []
            if p["bibliography"] or p.get("toc")
            else [
                dict(quote=next(g for g in m.groups() if g), offset=m.start())
                for m in QUOTE.finditer(text)
            ]
        )
        if not p["bibliography"] and not p.get("toc"):
            for ref in p["notes"]:
                for m in QUOTE.finditer(ref.get("_audit_content", ref["content"])):
                    p["quotes"].append(dict(
                        quote=next(g for g in m.groups() if g), offset=m.start(),
                        note_kind=ref["kind"], note_id=ref["id"], anchor_offset=ref["offset"],
                    ))
            if re.search("[①-⑳]", text):
                p["manual"].append("手打注号需核对")
            if text.count("“") != text.count("”") or text.count('"') % 2:
                p["manual"].append("引号不成对或跨段")
    references = _audit_references(items, start, stop)
    for p in items:
        p.pop("_audit_text", None)
        for ref in p["notes"]:
            ref.pop("_audit_content", None)
    return dict(
        paragraphs=items,
        suffix=suffix,
        orphan_notes=unused,
        **references,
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
