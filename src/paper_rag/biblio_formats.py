"""Offline exchange of eight bibliography fields. Never resolve attachments or identifiers."""

from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
from datetime import datetime

from .feedback import InputProblem

MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 5000
_MAX_AUTHORS = 512
_LIMITS = {
    "title": 2048,
    "author": 8192,
    "year": 16,
    "venue": 1024,
    "volume": 64,
    "issue": 64,
    "journal_page_range": 256,
    "doi": 256,
}
FIELDS = tuple(_LIMITS)
_LABELS = dict(zip(FIELDS, ("题名", "作者", "年份", "刊名", "卷号", "期号", "刊页", "DOI")))
_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff\u202a-\u202e\u2066-\u2069]")
_DASHES = str.maketrans(dict.fromkeys("‐‑‒–—−﹣", "-"))
_YEAR = r"(?:1[0-9]{3}|2[01][0-9]{2})"
_PAGE = r"(?:[A-Za-z]{0,6}[0-9]{1,12}[A-Za-z]?|[ivxlcdmIVXLCDM]{1,12})"
_PAGES = re.compile(rf"{_PAGE}(?:-{_PAGE})?(?:[+,]{_PAGE}(?:-{_PAGE})?)*")
# Preserve printed cover designations as text. They never supply an
# inferred numeric endpoint or qualify for batch approval.
_COVER_PAGES = re.compile(rf"(?:{_PAGE}[-+,])?封(?:二|三|底)")
_DOI_PREFIX = re.compile(r"^(?:doi\s*:\s*)?(?:(?:https?://)?(?:dx\.)?doi\.org/)?", re.I)
_DOI = re.compile(r"10\.[0-9]{4,9}/[a-z0-9(][a-z0-9._;()/:+\-]*", re.ASCII | re.I)
_HAN = re.compile(r"[㐀-鿿\U00020000-\U000323af]+")
_TOO_MANY = f"一次最多处理 {MAX_ROWS} 条题录。请分批处理。"
_TOO_LARGE = "题录文件超过 8 MiB。请分批处理，导出时可取消笔记和附件。"


def _text(value: str) -> str:
    if not isinstance(value, str) or _CONTROLS.search(value):
        raise InputProblem("题录包含非文本值或异常控制字符。请检查导出的字段。")
    if len(value) > 16384:
        raise InputProblem("题录字段过长，请核对内容和字段分隔。")
    return " ".join(unicodedata.normalize("NFC", value).split())


def validate_field(field: str, value: str) -> str:
    """Normalize one explicit edit. Missing fields and intentional clears are distinct."""
    if not isinstance(field, str) or field not in _LIMITS:
        raise InputProblem("只可填写题名、作者、年份、刊名、卷、期、刊页和 DOI。")
    value = _text(value)
    if not value:
        return ""
    if field not in {"title", "venue", "author"}:
        value = unicodedata.normalize("NFKC", value).translate(_DASHES)
    if len(value) > _LIMITS[field]:
        raise InputProblem(f"{_LABELS[field]}过长，请控制在 {_LIMITS[field]} 个字符以内。", field)
    if field in {"title", "venue", "author"}:
        if re.search(r"(?:https?|file)://|^(?:/|~[/\\]|[a-z]:[/\\]|\\\\)", value, re.I):
            raise InputProblem(f"请从{_LABELS[field]}中移除网址或文件路径。", field)
        if field == "author":
            authors = [part.strip() for part in re.split(r"[、;；]", value)]
            if not all(authors) or len(authors) > _MAX_AUTHORS:
                raise InputProblem(f"请用顿号分隔作者，核对是否有空姓名或超过 {_MAX_AUTHORS} 位。", field)
            value = "、".join(authors)
        return value

    if field == "year":
        value = value.removesuffix("年").strip()
        if not re.fullmatch(_YEAR, value):
            raise InputProblem("请填写四位出版年份，不确定时请留空。", field)
    elif field == "doi":
        value = _DOI_PREFIX.sub("", value).lower()
        if not _DOI.fullmatch(value) or value.endswith("/") or value.count("(") != value.count(")"):
            raise InputProblem("请填写完整 DOI（如 10.1234/example.1），不确定时请留空。", field)
    elif field == "journal_page_range":
        value = re.sub(r"\s+", "", value).replace("--", "-").replace("~", "-").replace("、", ",")
        value = value.removeprefix("第").removesuffix("页")
        if _COVER_PAGES.fullmatch(value):
            return value
        if not _PAGES.fullmatch(value):
            raise InputProblem("请核对刊页，如 15-32、15-32+68 或 S1-S8。", field)
        for span in re.split("[+,]", value):
            start, _, end = span.partition("-")
            # Keep abbreviated ranges (e.g. 123–9) and non-contiguous tails.
            if start.isdecimal() and end.isdecimal() and len(end) >= len(start) and int(end) < int(start):
                raise InputProblem("刊页的终止页早于起始页，请核对。", field)
    else:
        unit = "卷" if field == "volume" else "期"
        part = re.fullmatch(rf"(?:第\s*)?([0-9]+)\s*{unit}|\(([0-9]+)\)", value)
        if part:
            value = part[1] or part[2]
        if not re.fullmatch(r"[a-zA-Z0-9㐀-鿿()+., /&-]+", value) or not any(c.isalnum() for c in value):
            raise InputProblem(f"请核对{_LABELS[field]}，不确定时请留空。", field)
    return value


def _year(value) -> str:
    """Only called on publication dates, never access dates, notes or filenames."""
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    value = unicodedata.normalize("NFKC", _text(value))
    if not value:
        return ""
    match = re.fullmatch(
        rf"({_YEAR})(?:年(?:[0-9]{{1,2}}月(?:[0-9]{{1,2}}日)?)?|"
        r"[-/.][0-9]{0,2}(?:[-/.][0-9]{0,2})?/?[ ]*)?",
        value,
    )
    if not match:
        raise InputProblem("出版日期不明确。请核对年份，未知时留空。", "year")
    return match[1]


def _row(values: dict) -> dict[str, str]:
    if not isinstance(values, dict):
        raise InputProblem("每条题录应包含对应字段。请核对文件格式。")
    row = {}
    for field in FIELDS:
        value = values.get(field)
        if value is None:
            continue
        if type(value) is int and field in {"year", "volume", "issue", "journal_page_range"}:
            value = str(value)
        if clean := validate_field(field, value):
            row[field] = clean
    if not row.get("title") and not row.get("doi"):
        raise InputProblem("缺少题名和 DOI，请至少补充一项后重试。", "title")
    return row


def _split_issue(row: dict) -> dict:
    # A periodical series may be exported as a chapter. Never turn 总第…期
    # (cumulative numbering) or a year embedded in a title into issue metadata.
    venue = _text(row.get("venue") or "")
    match = re.search(r"[（(]\s*第\s*([0-9０-９]{1,6})\s*期\s*[）)]$", venue)
    if match and venue[: match.start()].strip():
        issue = validate_field("issue", match[1])
        number = row.get("issue")
        existing = validate_field("issue", str(number) if type(number) is int else number or "")
        if existing and existing.lstrip("0") != issue.lstrip("0"):
            raise InputProblem("刊名中的期号与题录期号不同，请核对。", "issue")
        row.update(venue=venue[: match.start()].strip(), issue=existing or issue)
    return row


def _name(value: str, *, structured: bool = False) -> str:
    # A trailing comma is often used to distinguish a corporate author in RIS.
    value = _text(value).rstrip(",，").strip()
    if not value:
        raise InputProblem("作者列表中有空姓名，请核对。", "author")
    parts = [s.strip() for s in re.split("[,，]", value)]
    if (
        len(parts) == 2
        and len(parts[0]) <= 2
        and len(parts[1]) <= 3
        # Two complete names separated by a comma are indistinguishable
        # from a compound surname and given name without structural fields.
        and (structured or min(map(len, parts)) == 1)
        and all(_HAN.fullmatch(p) for p in parts)
    ):
        return "".join(parts)
    if len(parts) == 2 and all(parts):
        return ", ".join(parts)
    return value


def _publisher_names(value: str) -> list[str]:
    # Some journal sites wrap an entire author list in one A1 or in
    # BibTeX square brackets. Do not reinterpret standard "family, given".
    pieces = [part.strip() for part in re.split("[,，]", value)]
    if not all(2 <= len(part) <= 5 and _HAN.fullmatch(part) for part in pieces):
        raise InputProblem("请核对合并在同一栏中的署名，或从文献管理器重新导出。", "author")
    if len(pieces) > _MAX_AUTHORS:
        raise InputProblem(f"每条题录最多 {_MAX_AUTHORS} 位作者，请核对。", "author")
    return pieces


def _ris_record(tags: dict) -> dict:
    def first(*keys):
        for key in keys:
            values = tags.get(key)
            if values:
                if len(set(values)) != 1:
                    raise InputProblem("同一字段出现不同内容，请核对重复的 RIS 字段。")
                if values[0]:
                    return values[0]
        return ""

    authors = tags.get("AU", [])
    # Only tolerate a nonstandard type label when the record independently
    # identifies the very same journal. Never infer a field from N1 or UR.
    if journal := tags.get("_journal"):
        if (journal in ("附件", "笔记", "备注") or first("JF", "JO") != journal
                or not first("TI", "T1")):
            raise InputProblem("RIS 文献类型与刊名不一致，请核对原始书目。")
        if len(authors) == 1 and re.search("[,，]", authors[0]):
            authors = _publisher_names(authors[0])
    year = first("PY", "Y1", "DA")
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}(?:[.][0-9]+)?", year):
        try:
            year = str(datetime.fromisoformat(year).year)
        except ValueError:
            raise InputProblem("RIS 出版日期无效，请核对。", "year") from None
    start, end = first("SP"), first("EP")
    pages = start
    if end and end != start:
        if not start:
            raise InputProblem("RIS 有终止页但没有起始页，请核对刊页。", "journal_page_range")
        pages = f"{start}-{end}"
    return _split_issue(
        dict(
            title=first("TI", "T1"),
            author="、".join(map(_name, authors)),
            year=_year(year),
            venue=first("T2", "JF", "JO", "JA"),
            volume=first("VL"),
            issue=first("IS"),
            journal_page_range=pages,
            doi=first("DO"),
        )
    )


_RIS_LINE = re.compile(r"^([A-Za-z][A-Za-z0-9])[ \t]*-[ \t]*(.*)$")
_RIS_KEYS = frozenset("TI T1 AU A1 PY Y1 DA T2 JF JO JA VL IS SP EP DO".split())


def _ris(text: str):
    tags = None
    key = ""
    indent = 0
    for line in io.StringIO(text, newline=None):
        spaces = len(line) - len(line.lstrip())
        line = line.strip()
        if not line:
            continue
        # Indented continuation of a note/attachment is still private, even
        # when it looks like an author line or an entire second record.
        if tags is not None and key and key not in _RIS_KEYS and spaces > indent:
            continue
        match = _RIS_LINE.match(line)
        if not match:
            if tags is None or not key or re.match(r"^[A-Z][A-Z0-9](?:\s{2,}|[:：])", line):
                raise InputProblem("RIS 有无法识别的行，请检查字段标记和分隔符。")
            if key in _RIS_KEYS:
                old = tags[key][-1]
                if len(old) + len(line) > 16384:
                    raise InputProblem("RIS 字段过长，请核对换行和字段标记。")
                tags[key][-1] = f"{old} {line}"
            continue
        key, value = match[1].upper(), match[2].strip()
        indent = spaces
        if key == "TY":
            if tags is not None:
                raise InputProblem("上一条 RIS 题录缺少 ER 结束标记，请重新导出。")
            journal = re.fullmatch(r"[㐀-鿿]{2,40}", value)
            if not journal and (not re.fullmatch("[A-Za-z][A-Za-z0-9]{1,15}", value) or value.upper() in {
                "NOTE",
                "ATTACHMENT",
            }):
                raise InputProblem("请使用包含文献类型的 RIS 题录。")
            tags = {"_journal": value} if journal else {}
            key = ""
        elif tags is None:
            raise InputProblem("RIS 每条题录应从 TY 开始，至 ER 结束。")
        elif key == "ER":
            if value:
                raise InputProblem("RIS 结束标记后还有内容，请核对换行。")
            yield _ris_record(tags)
            tags = None
        elif key in _RIS_KEYS:
            if key == "A1":
                key = "AU"
            values = tags.setdefault(key, [])
            if len(values) >= _MAX_AUTHORS:
                raise InputProblem("RIS 同一字段重复过多，请核对题录分隔。")
            values.append(value)
    if tags is not None:
        raise InputProblem("RIS 最后一条题录缺少 ER 结束标记，请重新导出。")


def _csl_year(issued) -> str:
    if issued is None or issued == {}:
        return ""
    if not isinstance(issued, dict):
        return _year(issued)
    if "date-parts" in issued:
        parts = issued["date-parts"]
        if (
            isinstance(parts, list)
            and len(parts) == 1
            and isinstance(parts[0], list)
            and 1 <= len(parts[0]) <= 3
        ):
            return _year(parts[0][0])
    for key in ("literal", "raw"):
        if key in issued:
            return _year(issued[key])
    raise InputProblem("请核对 CSL 的出版日期，只保留明确的出版年份。", "year")


def _csl_name(person) -> str:
    if not isinstance(person, dict):
        raise InputProblem("请核对 CSL 作者，个人使用姓名字段，团体使用 literal。", "author")
    if "literal" in person:
        return _name(person["literal"])
    family = " ".join(_text(person[k]) for k in ("non-dropping-particle", "family") if k in person)
    given = " ".join(_text(person[k]) for k in ("given", "dropping-particle") if k in person)
    name = _name(", ".join(filter(None, (family, given))), structured=True)
    suffix = _text(person.get("suffix", ""))
    return f"{name}, {suffix}" if suffix else name


def _json_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise InputProblem("CSL JSON 包含重复字段，请核对后重新导出。")
    return obj


def _invalid_number(_):
    raise InputProblem("CSL JSON 包含无效数字，请重新导出。")


def _csl_objects(text):
    """Read one top-level item at a time, for bounded batches and accurate error positions."""
    decoder = json.JSONDecoder(object_pairs_hook=_json_object, parse_constant=_invalid_number)
    skip = re.compile(r"[ \r\n\t]*").match
    pos = skip(text).end()
    array = text[pos : pos + 1] == "["
    if array:
        pos = skip(text, pos + 1).end()
        if text[pos : pos + 1] == "]" and skip(text, pos + 1).end() == len(text):
            return
    try:
        while True:
            entry, pos = decoder.raw_decode(text, pos)
            pos = skip(text, pos).end()
            if array and text[pos : pos + 1] == ",":
                yield entry
                pos = skip(text, pos + 1).end()
                continue
            if array:
                if text[pos : pos + 1] != "]":
                    raise InputProblem("CSL JSON 缺少条目分隔符或结束方括号。")
                pos = skip(text, pos + 1).end()
            if pos != len(text):
                raise InputProblem("CSL JSON 末尾还有其他内容。请核对条目分隔。")
            yield entry
            return
    except InputProblem:
        raise
    except (ValueError, RecursionError, OverflowError):
        raise InputProblem("无法解析 CSL JSON。请核对文件格式和括号。") from None


def _csl(text: str):
    for entry in _csl_objects(text):
        if (
            not isinstance(entry, dict)
            or "itemType" in entry
            or "creators" in entry
            or _text(entry.get("type", "")).lower() in {"note", "attachment"}
        ):
            raise InputProblem("请只选择文献条目，使用 Zotero 的 CSL JSON 格式导出。")
        authors = entry.get("author", [])
        if not isinstance(authors, list) or len(authors) > _MAX_AUTHORS:
            raise InputProblem(f"CSL 作者应为列表，每条最多 {_MAX_AUTHORS} 位。", "author")
        yield _split_issue(
            dict(
                title=entry.get("title"),
                author="、".join(map(_csl_name, authors)),
                year=_csl_year(entry.get("issued")),
                venue=entry.get("container-title"),
                volume=entry.get("volume"),
                issue=entry.get("issue"),
                journal_page_range=entry.get("page"),
                doi=entry.get("DOI", entry.get("doi")),
            )
        )


# BibTeX data only. Do not expand strings, execute TeX, or follow cross-references.
_TEX_ESCAPES = {
    "\\": r"\textbackslash{}",
    "{": r"\textbraceleft{}",
    "}": r"\textbraceright{}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
    '"': r"\textquotedbl{}",
    **{c: "\\" + c for c in "#$%&_"},
}
_TEX_DECODE = {v: k for k, v in _TEX_ESCAPES.items()}
_TEX_DECODE.update({r"\{": "{", r"\}": "}", "~": " ", r"\ ": " ", r"\\": " "})
_TEX_ACCENTS = {
    "'": "\u0301",
    '"': "\u0308",
    "\x60": "\u0300",
    "~": "\u0303",
    "^": "\u0302",
    "c": "\u0327",
    "r": "\u030a",
    "v": "\u030c",
    "u": "\u0306",
    "=": "\u0304",
}
_TEX_WORDS = {
    "ss": "ß",
    "ae": "æ",
    "AE": "Æ",
    "oe": "œ",
    "OE": "Œ",
    "aa": "å",
    "AA": "Å",
    "o": "ø",
    "O": "Ø",
    "l": "ł",
    "L": "Ł",
    "TeX": "TeX",
    "LaTeX": "LaTeX",
    "textendash": "–",
    "textemdash": "—",
    "textquotesingle": "'",
    "emph": "",
    "textit": "",
    "textbf": "",
    "textrm": "",
    "textsc": "",
}
_TEX_ESCAPE = re.compile(
    "|".join(map(re.escape, _TEX_DECODE)) + r"""|\\(?P<accent>['"\x60~^=]|[crvu](?![a-zA-Z]))\s*"""
    r"(?:\{(?P<letter>[A-Za-z])\}|(?P<bare>[A-Za-z]))"
    r"|\\(?P<word>[A-Za-z]+)|[{}]"
)
_BIB_FIELDS = frozenset(
    "title author year date journal journaltitle booktitle volume number issue pages doi".split()
)
_BIB_SPACE = re.compile(r"(?:\s+|%[^\r\n]*)*")
_BIB_START = re.compile(r"@([a-zA-Z][-a-zA-Z0-9_]*)\s*([{(])")
_BIB_KEY = re.compile(r"[^,\s{}()]*\s*,")
_BIB_ASSIGN = re.compile(r"([a-zA-Z][\w:.-]*)\s*=\s*")
# A publisher URL in the DOI field is data, never a link to follow.
# Accept just a singular explicit DOI after the journal language segment.
_PUBLISHER_DOI = re.compile(
    r"https?://[a-z0-9.-]+/(?:[a-z0-9_-]+/){0,4}(?:CN|EN)/(10[.][0-9]{4,9}/[-a-z0-9._:;/+]+)(?=\s*[,})])", re.I | re.ASCII
)
_BIB_BARE = re.compile(r"[\w:.-]+")
_BIB_ERROR = "BibTeX 格式不完整，请核对条目、逗号、引号和成对花括号。"


def _untex(value: str) -> str:
    def decode(match):
        if match["accent"]:
            return (match["letter"] or match["bare"]) + _TEX_ACCENTS[match["accent"]]
        if match["word"]:
            if match["word"] not in _TEX_WORDS:
                raise InputProblem("题录含暂不支持的 TeX 命令，请改用 UTF-8 文本或 CSL JSON 导出。")
            return _TEX_WORDS[match["word"]]
        return _TEX_DECODE.get(match[0], "")

    value = re.sub(r'(?<!\w)\\"([^"\\]+)\\"(?!\w)', r'"\1"', value)
    return _TEX_ESCAPE.sub(decode, value)


def _bib_authors(value: str) -> str:
    if not value.strip():
        return ""
    value = value.strip()
    if value.startswith("[") and value.endswith("]") and (
        re.search("[,，]", value) or _HAN.fullmatch(value[1:-1].strip())
    ):
        return "、".join(_publisher_names(value[1:-1]))
    # "and" within a protected organization name is not an author separator.
    start = depth = 0
    names = []
    for match in re.finditer(r"\\.|[{}]|(?<!\S)and(?!\S)", value, re.I):
        if match[0] == "{":
            depth += 1
        elif match[0] == "}":
            depth -= 1
        elif not depth and match[0].lower() == "and":
            names.append(_name(_untex(value[start : match.start()])))
            start = match.end()
            if len(names) >= _MAX_AUTHORS:
                raise InputProblem(f"每条题录最多 {_MAX_AUTHORS} 位作者，请核对。", "author")
    names.append(_name(_untex(value[start:])))
    return "、".join(names)


def _delimited(text: str, start: int) -> tuple[str, int]:
    """Scan a braced or quoted value once, including protected and escaped characters."""
    opening = text[start]
    closing = {"{": "}", '"': '"', "(": ")"}[opening]
    pos, depth = start + 1, 0
    while pos < len(text):
        c = text[pos]
        if c == "\\":
            pos += 2
            continue
        if c == closing and depth == 0:
            return text[start + 1 : pos], pos + 1
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        if not 0 <= depth <= 64:
            raise InputProblem("BibTeX 花括号不匹配或嵌套过深，请检查原文件。")
        pos += 1
    raise InputProblem(_BIB_ERROR)


def _bib_fields(text, pos, end):
    fields = {}
    key = _BIB_KEY.match(text, pos)
    if not key:
        raise InputProblem(_BIB_ERROR)
    pos = _BIB_SPACE.match(text, key.end()).end()
    while text[pos : pos + 1] != end:
        assign = _BIB_ASSIGN.match(text, pos)
        if not assign or assign.end() >= len(text):
            raise InputProblem(_BIB_ERROR)
        field = assign[1].lower()
        pos = assign.end()
        if text[pos] in '{"':
            raw, pos = _delimited(text, pos)
        elif field == "doi" and (link := _PUBLISHER_DOI.match(text, pos)):
            raw, pos = link[1], link.end()
        elif bare := _BIB_BARE.match(text, pos):
            raw, pos = bare[0], bare.end()
            if field in _BIB_FIELDS and not raw.isdecimal():
                raise InputProblem("暂不展开 BibTeX 字符串变量。请用标准 BibTeX 或 CSL JSON 重新导出。")
        else:
            raise InputProblem(_BIB_ERROR)
        if field in _BIB_FIELDS:
            if field in fields:
                raise InputProblem("BibTeX 同一字段重复，请核对后重试。")
            if len(raw) > 65536:
                raise InputProblem("BibTeX 题录字段过长，请核对后重试。")
            fields[field] = _bib_authors(raw) if field == "author" else _untex(raw)
        pos = _BIB_SPACE.match(text, pos).end()
        if text[pos : pos + 1] == ",":
            pos = _BIB_SPACE.match(text, pos + 1).end()
        elif text[pos : pos + 1] != end:
            raise InputProblem(_BIB_ERROR)
    return fields, pos + 1


def _bibtex(text: str):
    pos = 0
    while (pos := _BIB_SPACE.match(text, pos).end()) < len(text):
        header = _BIB_START.match(text, pos)
        if not header:
            raise InputProblem(_BIB_ERROR)
        kind = header[1].lower()
        if kind == "comment":
            _, pos = _delimited(text, header.end() - 1)
            continue
        if kind in {"string", "preamble", "include", "note", "attachment"}:
            raise InputProblem("仅支持普通 BibTeX 文献条目。请移除宏或附加指令，或改用 CSL JSON。")
        fields, pos = _bib_fields(
            text, _BIB_SPACE.match(text, header.end()).end(), "}" if header[2] == "{" else ")"
        )
        yield _split_issue(
            dict(
                title=fields.get("title"),
                author=fields.get("author"),
                year=_year(fields.get("year") or fields.get("date", "")),
                venue=fields.get("journal") or fields.get("journaltitle") or fields.get("booktitle"),
                volume=fields.get("volume"),
                issue=fields.get("number") or fields.get("issue"),
                journal_page_range=fields.get("pages"),
                doi=fields.get("doi"),
            )
        )


def parse_bibliography(filename: str, raw: bytes) -> list[dict[str, str]]:
    """Reject an incomplete batch with a safe, actionable message and a record position."""
    suffix = filename.rpartition(".")[-1].lower() if isinstance(filename, str) and "." in filename else ""
    parser = {
        "ris": _ris,
        "txt": _ris,
        "json": _csl,
        "csljson": _csl,
        "csl-json": _csl,
        "bib": _bibtex,
        "bibtex": _bibtex,
    }.get(suffix)
    if not parser:
        raise InputProblem("请选择 RIS、CSL JSON 或 BibTeX 格式的题录文件。")
    if not isinstance(raw, bytes) or not raw:
        raise InputProblem("没有读到题录数据，请重新选择文件。")
    if len(raw) > MAX_BYTES:
        raise InputProblem(_TOO_LARGE)
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings = ("utf-16",)
    else:
        encodings = ("utf-8-sig", "gb18030") if parser is _ris else ("utf-8-sig",)
    for encoding in encodings:
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise InputProblem("无法识别题录编码，请用 UTF-8 重新导出。")
    rows = []
    try:
        for values in parser(text):
            if len(rows) >= MAX_ROWS:
                raise InputProblem(_TOO_MANY)
            rows.append(_row(values))
    except InputProblem as exc:
        raise InputProblem(f"第 {len(rows) + 1} 条题录未能读取。{exc}", exc.field) from None
    if not rows:
        raise InputProblem("没有找到文献题录，请检查文件内容。")
    return rows


def _export_ris(row, authors, journal):
    lines = ["TY  - JOUR" if journal else "TY  - GEN"]
    for field, key in (
        ("title", "TI"),
        ("year", "PY"),
        ("venue", "T2"),
        ("volume", "VL"),
        ("issue", "IS"),
        ("doi", "DO"),
    ):
        if field in row:
            lines.append(f"{key}  - {row[field]}")
    lines.extend(f"AU  - {name}" for name in authors)
    if pages := row.get("journal_page_range"):
        # Preserve a discontinuous tail intact; never infer a single continuous range.
        start, sep, end = pages.partition("-")
        if sep and not ("+" in start or "," in start):
            lines.extend((f"SP  - {start}", f"EP  - {end}"))
        else:
            lines.append(f"SP  - {pages}")
    return "\r\n".join([*lines, "ER  -", "", ""])


def _export_csl(row, authors, journal, index):
    data = {"id": f"ref{index}", "type": "article-journal" if journal else "article"}
    for field, key in (
        ("title", "title"),
        ("venue", "container-title"),
        ("volume", "volume"),
        ("issue", "issue"),
        ("journal_page_range", "page"),
        ("doi", "DOI"),
    ):
        if field in row:
            data[key] = row[field]
    if "year" in row:
        data["issued"] = {"date-parts": [[int(row["year"])]]}
    if authors:
        data["author"] = []
        for name in authors:
            family, comma, given = name.partition(", ")
            if comma and family and given and "," not in given and not re.search(r"\band\b", name, re.I):
                data["author"].append({"family": family, "given": given})
            else:
                data["author"].append({"literal": name})
    return json.dumps(data, ensure_ascii=False)


def _export_bib(row, authors, journal, index):
    kind = "article" if journal else "misc"
    lines = [f"@{kind}{{ref{index},"]
    for field, key in (
        ("title", "title"),
        ("venue", "journal"),
        ("volume", "volume"),
        ("issue", "number"),
        ("year", "year"),
        ("journal_page_range", "pages"),
        ("doi", "doi"),
    ):
        if field in row:
            value = row[field].translate(_TEX_ENCODE)
            if key == "pages":
                value = value.replace("-", "--")
            lines.append(f"  {key} = {{{value}}},")
    if authors:
        protected = []
        for name in authors:
            escaped = name.translate(_TEX_ENCODE)
            if ", " not in name or re.search(r"\band\b", name, re.I):
                escaped = "{" + escaped + "}"
            protected.append(escaped)
        lines.append("  author = {" + " and ".join(protected) + "},")
    return "\n".join([*lines, "}", "", ""])


_TEX_ENCODE = str.maketrans(_TEX_ESCAPES)


def _csv_cell(value: str) -> str:
    # Quote the cell as text for spreadsheet readers, including wide punctuation.
    probe = unicodedata.normalize("NFKC", value).lstrip(" \ufeff\u200b\u200c\u200d\u2060")
    return "'" + value if probe.startswith(("=", "+", "-", "@")) else value


def _csv_line(values) -> str:
    stream = io.StringIO(newline="")
    csv.writer(stream, quoting=csv.QUOTE_ALL).writerow(map(_csv_cell, values))
    return stream.getvalue()


def export_bibliography(rows: list[dict], fmt: str) -> bytes:
    """Export only the public field projection, using generated identifiers."""
    if fmt not in ("ris", "csl", "bibtex", "csv"):
        raise InputProblem("请使用 RIS、CSL JSON、BibTeX 或 CSV 格式导出。")
    if not isinstance(rows, list) or not rows:
        raise InputProblem("请先选择要导出的文献。")
    if len(rows) > MAX_ROWS:
        raise InputProblem(_TOO_MANY)
    result = io.BytesIO()
    if fmt == "csl":
        result.write(b"[\n")
    elif fmt == "csv":
        result.write(_csv_line(FIELDS).encode("utf-8-sig"))
    for i, values in enumerate(rows, start=1):
        try:
            row = _row(values)
        except InputProblem as exc:
            raise InputProblem(f"第 {i} 条题录未能导出。{exc}", exc.field) from None
        authors = row["author"].split("、") if row.get("author") else []
        journal = any(k in row for k in ("venue", "volume", "issue"))
        if fmt == "ris":
            entry = _export_ris(row, authors, journal)
        elif fmt == "csl":
            entry = _export_csl(row, authors, journal, i) + (",\n" if i < len(rows) else "\n]\n")
        elif fmt == "bibtex":
            entry = _export_bib(row, authors, journal, i)
        else:
            entry = _csv_line(row.get(field, "") for field in FIELDS)
        result.write(entry.encode("utf-8"))
        if result.tell() > MAX_BYTES:
            raise InputProblem(_TOO_LARGE)
    return result.getvalue()
