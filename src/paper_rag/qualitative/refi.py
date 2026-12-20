"""REFI-QDA Codebook 1.0 and Project 1.0 text subset, fully offline."""

from __future__ import annotations

import io
import json
import re
import stat
import uuid
import zipfile
from array import array
from bisect import bisect_left
from collections import Counter
from pathlib import PurePosixPath
from xml.etree import ElementTree as ET

from paper_rag.evidence_store import check, string
from paper_rag.qualitative.codes import clean_name, key

BOOK = "urn:QDA-XML:codebook:1.0"
PROJECT = "urn:QDA-XML:project:1.0"
MAX_RAW = 24 * 1024 * 1024
MAX_EXPANDED = 64 * 1024 * 1024
MAX_XML = 8 * 1024 * 1024
MAX_SOURCE = 6 * 1024 * 1024
VERSION = "PaperRAG 2.3"
MARKER = "\n\n[PaperRAG codebook v1]\n"
BAD = "无法读取交换文件。请检查格式、编码和文件完整性。"
UNSAFE = "压缩包路径、成员类型或大小不符合要求。请重新导出包含内置文本的项目。"
POSITION = "选文位置与当前文本不一致。请检查位置口径、换行或来源版本后重新预览。"
OFFSETS = ("exclusive", "inclusive", "utf16", "utf16-inclusive")


def guid(value):
    return str(uuid.UUID(value))


def new_guid():
    return str(uuid.uuid4())


def _name(tag):
    return tag.rsplit("}", 1)[-1]


def _safe_label(value):
    return clean_name(value)


def _decode(data):
    codec = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    text = data.decode(codec)
    check(
        not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", text),
        BAD,
    )
    return text


def _xml(raw, namespace, root):
    check(0 < len(raw) <= MAX_XML, "交换说明文件过大或为空，最多 8 MB。")
    text = _decode(raw)
    check(
        not re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", text, re.IGNORECASE),
        "文件包含外部定义或实体声明，已停止解析。",
    )
    parser = ET.XMLPullParser(("start", "end"))
    depth = total = 0
    first = None
    for pos in range(0, len(text), 32768):
        parser.feed(text[pos : pos + 32768])
        for event, element in parser.read_events():
            if event == "start":
                if first is None:
                    first = element
                depth += 1
                total += 1
                check(
                    depth <= 96 and total <= 100000,
                    "交换结构过深或对象过多，请分批处理。",
                )
                check(
                    element.tag.startswith("{" + namespace + "}"),
                    "文件不是支持的 REFI-QDA 1.0 版本。",
                )
                element.tag = _name(element.tag)
            else:
                depth -= 1
    parser.close()
    check(first is not None and first.tag == root and depth == 0, BAD)
    return first


def _unzip(raw):
    contents = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        total = 0
        entries = z.infolist()
        check(0 < len(entries) <= 2048, UNSAFE)
        for member in entries:
            name = member.filename
            parts = name.rstrip("/").split("/")
            mode = stat.S_IFMT(member.external_attr >> 16)
            check(
                member.orig_filename == name
                and not member.flag_bits & 1
                and mode in (0, stat.S_IFDIR, stat.S_IFREG)
                and member.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                and "\\" not in name
                and ":" not in name
                and not PurePosixPath(name).is_absolute()
                and all(p and not p.startswith(".") for p in parts)
                and (
                    len(parts) == 1
                    and (
                        name.casefold() == "project.qde"
                        or (member.is_dir() and parts[0].casefold() == "sources")
                    )
                    or len(parts) == 2
                    and parts[0].casefold() == "sources"
                    and not member.is_dir()
                ),
                UNSAFE,
            )
            if member.is_dir():
                continue
            total += member.file_size
            k = key(name)
            check(
                k not in contents
                and total <= MAX_EXPANDED
                and member.file_size <= MAX_EXPANDED,
                UNSAFE,
            )
            if k == "project.qde" or k.endswith(".txt"):
                check(
                    member.file_size <= (MAX_XML if k == "project.qde" else MAX_SOURCE),
                    UNSAFE,
                )
                contents[k] = z.read(member)
            else:
                contents[k] = None
    check("project.qde" in contents, BAD)
    return contents


def _metadata(code, extras):
    desc = code["definition"]
    if not extras:
        check(MARKER not in desc, "定义含交换保留标记，请勾选附加字段后再试。")
        return desc
    additional = {k: code[k] for k in ("inclusion", "exclusion", "example", "state")}
    return (
        desc
        + MARKER
        + json.dumps(additional, ensure_ascii=False, separators=(",", ":"))
    )


def _offsets(text, mode):
    if not mode.startswith("utf16"):
        return None
    positions = array("I", [0])
    for ch in text:
        positions.append(positions[-1] + (2 if ord(ch) > 65535 else 1))
    return positions


def _span(node, text, mode, positions):
    a = int(node.get("startPosition", "-1"))
    b = int(node.get("endPosition", "-1")) + int(
        mode in ("inclusive", "utf16-inclusive")
    )
    if positions is not None:
        left, right = bisect_left(positions, a), bisect_left(positions, b)
        check(
            left < len(positions)
            and right < len(positions)
            and positions[left] == a
            and positions[right] == b,
            POSITION,
        )
        a, b = left, right
    check(0 <= a < b <= len(text) and text[a:b].strip(), POSITION)
    check(b - a <= 16000, "一条选文超过 16000 字，请拆分长选文后再试。")
    return a, b


def load(raw, fmt, offsets="exclusive"):
    check(fmt in ("qdc", "qdpx") and offsets in OFFSETS, BAD)
    check(0 < len(raw) <= MAX_RAW, "请选择非空的交换文件，最多 24 MB。")
    archive = _unzip(raw) if fmt == "qdpx" else {}
    root = (
        _xml(archive.pop("project.qde"), PROJECT, "Project")
        if archive
        else _xml(raw, BOOK, "CodeBook")
    )
    losses = Counter()
    seen = set()
    aliases = {}

    def id_of(token, create=False):
        token = string(token, 128, required=True)
        if token not in aliases:
            try:
                aliases[token] = guid(token)
            except ValueError:
                check(re.fullmatch(r"[\w.-]+", token), BAD)
                aliases[token] = str(
                    uuid.uuid5(uuid.NAMESPACE_URL, "refi-local/" + token)
                )
                losses["非标准标识已另配规范编号"] += 1
        result = aliases[token]
        if create:
            check(result not in seen, "交换文件里存在重复标识，请先在来源软件检查。")
            seen.add(result)
        return result

    def skipped(node, supported):
        for child in node:
            if child.tag not in supported:
                losses["未导入 " + child.tag[:60]] += 1

    project = fmt == "qdpx"
    book = root.find("CodeBook") if project else root
    if project:
        skipped(root, {"CodeBook", "Sources", "Cases"})
    codes = {}
    sibling = set()

    def read_code(node, parent):
        check(len(codes) < 5000, "单次最多交换 5000 个编码。")
        cid = id_of(node.get("guid"), True)
        name = _safe_label(node.get("name"))
        check(
            (parent, key(name)) not in sibling,
            "交换文件有同级同名编码，请在来源软件先区分名称。",
        )
        sibling.add((parent, key(name)))
        color = node.get("color", "")
        check(not color or re.fullmatch("#[a-fA-F0-9]{6}", color), BAD)
        codable = node.get("isCodable", "true")
        check(codable in ("true", "false", "0", "1"), BAD)
        desc = node.findtext("Description", "")
        fields = {"inclusion": "", "exclusion": "", "example": "", "state": "draft"}
        if MARKER in desc:
            desc, tail = desc.rsplit(MARKER, 1)
            extra = json.loads(tail)
            check(
                isinstance(extra, dict)
                and set(extra) == set(fields)
                and extra["state"] in ("draft", "active"),
                BAD,
            )
            fields = {k: string(v, 2000) for k, v in extra.items()}
        codes[cid] = dict(
            guid=cid,
            name=name,
            parent=parent,
            color=color,
            codable=codable in ("true", "1"),
            definition=string(desc, 2000),
            **fields,
        )
        skipped(node, {"Description", "Code"})
        for child in node.findall("Code"):
            read_code(child, cid)

    if book is not None:
        skipped(book, {"Codes"})
        container = book.find("Codes")
        check(container is not None and len(container) > 0, BAD)
        skipped(container, {"Code"})
        for code in container.findall("Code"):
            read_code(code, None)
    check(codes or project, "没有找到可用的码本。")
    sources = []
    selections = {}
    by_source = {}
    used = set()
    size = 0

    def assignments(n):
        result = []
        for coding in n.findall("Coding"):
            id_of(coding.get("guid"), True)
            refs = coding.findall("CodeRef")
            check(len(refs) == 1, BAD)
            k = id_of(refs[0].get("targetGUID"))
            check(
                k in codes and codes[k]["codable"],
                "赋码没有对应的可用编码，已停止导入。",
            )
            if k not in result:
                result.append(k)
            else:
                losses["同一范围重复赋码合并"] += 1
            if coding.get("creatingUser"):
                losses["原编码者身份未转入"] += 1
            skipped(coding, {"CodeRef"})
        return result

    group = root.find("Sources")
    if project and group is not None:
        skipped(group, {"TextSource", "PDFSource"})
        for original in group:
            parent_source = None
            if original.tag == "PDFSource":
                parent_source = id_of(original.get("guid"), True)
                node = original.find("Representation")
                skipped(original, {"Representation"})
                if node is None:
                    losses["PDF 缺少文本表示，未导入"] += 1
                    continue
                losses["PDF 仅保留内置文本，页面、坐标和原件未导入"] += 1
            elif original.tag == "TextSource":
                node = original
            else:
                continue
            sid = id_of(node.get("guid"), True)
            path = node.get("plainTextPath")
            inline = node.find("PlainTextContent")
            check(not (path and inline is not None), BAD)
            if path:
                check(
                    re.fullmatch(r"internal://[^:/\\]+\.txt", path, re.IGNORECASE)
                    and not path[11:].startswith("."),
                    "只读取项目包内置的纯文本，不访问外部路径或网址。",
                )
                member = key("sources/" + path[11:])
                check(
                    member in archive and archive[member] is not None,
                    "项目包缺少选文所需的内置文本。",
                )
                used.add(member)
                text = _decode(archive[member])
            elif inline is not None:
                text = inline.text or ""
            else:
                losses["没有纯文本的来源"] += 1
                continue
            size += len(text.encode("utf8"))
            check(
                size <= MAX_EXPANDED
                and 0 < len(text.encode("utf8")) <= MAX_SOURCE
                and text.strip(),
                UNSAFE,
            )
            check(len(text) <= 2000000, "单份资料超过 200 万字，请拆分资料后重试。")
            if node.get("richTextPath"):
                losses["富文本排版未保留"] += 1
            skipped(node, {"PlainTextContent", "PlainTextSelection", "Coding"})
            positions = _offsets(text, offsets)
            source = {
                "guid": sid,
                "name": string(node.get("name") or original.get("name", ""), 500)
                or "未命名材料",
                "text": text,
                "selections": [],
            }
            by_source[sid] = source
            if parent_source:
                by_source[parent_source] = source
            sources.append(source)
            for sel in node.findall("PlainTextSelection"):
                ident = id_of(sel.get("guid"), True)
                start, stop = _span(sel, text, offsets, positions)
                selection = {
                    "guid": ident,
                    "start": start,
                    "stop": stop,
                    "codes": assignments(sel),
                }
                skipped(sel, {"Coding"})
                selections[ident] = selection
                source["selections"].append(selection)
            whole = assignments(node)
            if whole:
                check(len(text) <= 16000, "整篇赋码超过单条选文上限，请先拆分。")
                source["selections"].append(
                    {"guid": new_guid(), "start": 0, "stop": len(text), "codes": whole}
                )
            check(len(selections) <= 20000, "选文数量过多，请分批交换。")
    if set(archive) - used:
        losses["未使用的压缩包附件"] += len(set(archive) - used)
    cases = []
    if project and root.find("Cases") is not None:
        for node in root.findall("Cases/Case"):
            id_of(node.get("guid"), True)
            skipped(node, {"SelectionRef", "SourceRef"})
            links = []
            for ref in node.findall("SelectionRef"):
                k = id_of(ref.get("targetGUID"))
                if k in selections:
                    links.append(k)
                else:
                    losses["未保留的非文本选区或缺失引用"] += 1
            for ref in node.findall("SourceRef"):
                target = by_source.get(id_of(ref.get("targetGUID")))
                if target:
                    links.extend(x["guid"] for x in target["selections"])
                losses["整份资料的案例关系仅关联已导入的选文"] += 1
            cases.append(
                {
                    "name": clean_name(node.get("name") or f"案例 {len(cases) + 1}"),
                    "links": list(dict.fromkeys(links)),
                }
            )
    check(sources or codes, "没有可导入的文本或编码。")
    return {
        "codes": list(codes.values()),
        "sources": sources,
        "cases": cases,
        "losses": dict(losses),
    }


def dump(data, fmt, extras=False, offsets="exclusive"):
    project = fmt == "qdpx"
    check(fmt in ("qdc", "qdpx") and offsets in OFFSETS, BAD)
    root = ET.Element(
        "Project" if project else "CodeBook",
        xmlns=PROJECT if project else BOOK,
        origin=VERSION,
    )
    if project:
        root.set("name", "PaperRAG")
    if data["codes"]:
        book = ET.SubElement(root, "CodeBook") if project else root
        container = ET.SubElement(book, "Codes")
        nodes = {None: container}
        for c in data["codes"]:
            attr = {
                "guid": c["guid"],
                "name": c["name"],
                "isCodable": "true" if c["codable"] else "false",
            }
            if c["color"]:
                attr["color"] = c["color"]
            node = ET.SubElement(nodes[c["parent"]], "Code", **attr)
            nodes[c["guid"]] = node
            desc = _metadata(c, extras)
            if desc:
                ET.SubElement(node, "Description").text = desc
    if project and data["cases"]:
        cases = ET.SubElement(root, "Cases")
        for case in data["cases"]:
            node = ET.SubElement(cases, "Case", guid=new_guid(), name=case["name"])
            for k in case["links"]:
                ET.SubElement(node, "SelectionRef", targetGUID=k)
    resources = []
    if project and data["sources"]:
        group = ET.SubElement(root, "Sources")
        for source in data["sources"]:
            sid = source["guid"]
            node = ET.SubElement(
                group,
                "TextSource",
                guid=sid,
                name=source["name"],
                plainTextPath="internal://" + sid + ".txt",
            )
            resources.append(("sources/" + sid + ".txt", source["text"].encode("utf8")))
            table = None
            if offsets.startswith("utf16"):
                table = _offsets(source["text"], offsets)
            for sel in source["selections"]:
                a, b = sel["start"], sel["stop"]
                if table is not None:
                    a, b = table[a], table[b]
                if offsets in ("inclusive", "utf16-inclusive"):
                    b -= 1
                edge = ET.SubElement(
                    node,
                    "PlainTextSelection",
                    guid=sel["guid"],
                    startPosition=str(a),
                    endPosition=str(b),
                )
                for k in sel["codes"]:
                    ET.SubElement(
                        ET.SubElement(edge, "Coding", guid=new_guid()),
                        "CodeRef",
                        targetGUID=k,
                    )
    raw = ET.tostring(root, encoding="utf-8", xml_declaration=True).replace(
        b"\r", b"&#13;"
    )
    check(len(raw) <= MAX_XML, "交换文件过大，请缩小范围。")
    if not project:
        return raw
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("project.qde", raw)
        for name, text in resources:
            z.writestr(name, text)
    return result.getvalue()
