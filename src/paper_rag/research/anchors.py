"""Read-only checks of manuscript bindings. Never infer support from matching prose."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import NamedTuple

_MARK = re.compile(r"(?<!\\)\[\^([^\[\]\s]{1,120})\]")
_DEF = re.compile(r"^ {0,3}" + _MARK.pattern + r":[ \t]*(.*)$")
_LABEL = re.compile(r"(?:第|[Pp]\.?)?\s*(\d{1,8})\s*段?")
_GENERAL = re.compile(r"普遍|全面|全部|处处|所有|总是|必然|一律|均|都|常态|长期|从未")
_LIMIT = re.compile(r"一次|试行|试点|部分|个别|少数|某些|可能|仅|偶尔|暂时|有时")
_NEGATIVE = re.compile(r"不|未|无|否|没|非|并非|从未")
_TIME_NUMBER = re.compile(r"\d+(?:\.\d+)?|[〇零一二三四五六七八九十百千万两]{1,20}[年月日周次户村人]|[去今明]年")
_CAUSE = re.compile(r"导致|造成|因此|因而|必然|由于|使得")


class _Note(NamedTuple):
    paragraph: int
    kind: str
    id: str
    offset: int
    content: str


def _markdown(rows):
    """Recognize ordinary inline footnote calls and definitions, keeping parse() line numbers."""
    definitions = defaultdict(list)
    body = []
    fence = continuation = ""
    for row in rows:
        text = row["text"]
        if fence:
            if text.strip().startswith(fence):
                fence = ""
            continue
        if match := re.match(r"^ {0,3}(`{3,}|~{3,})", text):
            fence = match[1]
            continue
        if match := _DEF.match(text):
            continuation = match[1]
            definitions[continuation].append([match[2]])
        elif continuation and text.startswith(("    ", "\t")):
            definitions[continuation][-1].append(text.strip())
        else:
            continuation = ""
            body.append(row)
    contents = {k: "\n".join(values[0]).strip() for k, values in definitions.items() if len(values) == 1}

    for row in body:
        # A Markdown example such as `[^1]` is not a reference. Keep offsets.
        text = re.sub(r"(?<!\\)`+[^`]*`+", lambda m: " " * len(m[0]), row["text"])
        notes, removed = [], 0
        parts, start = [], 0
        for mark in _MARK.finditer(text):
            parts.append(text[start:mark.start()])
            ident = mark[1]
            notes.append(dict(kind="footnote", id=ident, content=contents.get(ident, ""),
                              offset=mark.start() - removed, duplicate=len(definitions[ident]) > 1))
            start = mark.end()
            removed += len(mark[0])
        parts.append(text[start:])
        yield dict(row, text="".join(parts), notes=notes, table=row["table"] or text.count("|") >= 2)


class _Draft:
    def __init__(self, doc):
        rows = doc["paragraphs"]
        if doc.get("suffix") == ".md":
            rows = _markdown(rows)
        self.rows = {}
        self.ids, self.contents, self.texts = defaultdict(list), defaultdict(list), defaultdict(set)
        self.duplicate = set()
        for row in rows:
            if row.get("toc") or row.get("bibliography"):
                continue
            num = row["paragraph"]
            self.rows[num] = row
            self.texts[row["text"]].add(num)
            for ref in row["notes"]:
                note = _Note(num, ref["kind"], ref["id"], ref["offset"], ref["content"])
                self.ids[note.id].append(note)
                if note.content.strip():
                    self.contents[note.kind, note.content].append(note)
                if ref.get("duplicate"):
                    self.duplicate.add(note.id)


class _Ambiguous(Exception):
    """There is no safe single candidate. The saved binding stays intact."""


def _locate(draft, excerpt, ident, number, warnings, *, old=None, original=False):
    """Intersect independent clues. A Word id is local to a draft, never a cross-draft key."""
    previous, prior_note = old or (None, None)
    by_id = draft.ids.get(ident, []) if ident else []
    by_content = prior_note and prior_note.content.strip()
    notes = draft.contents.get((prior_note.kind, prior_note.content), []) if by_content else by_id
    signals = []
    if notes:
        signals.append({note.paragraph for note in notes})
    if previous and previous["text"].strip():
        signals.append(draft.texts.get(previous["text"]))
    if excerpt:
        signals.append({n for n, row in draft.rows.items() if excerpt in row["text"]})
    if original and number in draft.rows and (any(signals) or not (excerpt or ident)):
        signals.append({number})

    signals = [group for group in signals if group]
    if not signals:
        if not (number in draft.rows and not (previous or excerpt or ident)):
            return None, None
        warnings.append("只有登记段号，请核对该段是否仍是原来的转述。")
        signals.append({number})
    candidates = set.intersection(*signals)
    if not candidates:
        raise _Ambiguous("正文、注释或登记位置指向不同段落，请核对原绑定。")
    if len(candidates) != 1:
        raise _Ambiguous("重复段落或注释对应多处，无法唯一定位。")
    number = candidates.pop()
    row = draft.rows[number]
    if any(len(s) > 1 for s in signals) or (excerpt and row["text"].count(excerpt) > 1):
        warnings.append("转述或注释重复，请复核具体引用位置。")
    if row["manual"]:
        flags = ("手打注号", "未决修订", "文献域", "文本框")
        detail = "、".join(s for s in flags if any(s in flag for flag in row["manual"]))
        warnings.append(f"{detail or '所在段落或注释'}需人工核对，请查看原稿。")
    if original and excerpt and excerpt not in row["text"]:
        warnings.append("旧稿该段与登记转述不同，请先核对旧稿。")
    if not ident:
        return row, None

    if not notes and by_content:
        warnings.append("未找到旧注释原文，请核对是否改动或删除了出处。")
        notes = [n for n in by_id if n.kind == prior_note.kind]
    attached = [n for n in notes if n.paragraph == number]
    if not attached:
        warnings.append("该段缺少对应的脚注或尾注标记，请核对原绑定。")
        return row, None
    note = attached[0]
    if len(attached) > 1 or note.id in draft.duplicate:
        raise _Ambiguous("注释编号、标记或正文重复，无法唯一对应。")
    if sum(n.kind == note.kind for n in draft.ids[note.id]) > 1:
        raise _Ambiguous("同一注释标记出现多次，请核对各处转述。")
    if not note.content.strip():
        warnings.append("未找到注释正文，请核对脚注或尾注。")
    if excerpt and note.offset < row["text"].find(excerpt):
        warnings.append("注释标记位于转述之前，请核对指向的语句。")
    return row, note


def _changes(warnings, previous, current):
    warnings.append("正文表述有变，请复核主体、时间和语境。")
    if (_GENERAL.findall(previous), _LIMIT.findall(previous)) != (
        _GENERAL.findall(current), _LIMIT.findall(current)
    ):
        if _GENERAL.search(current) and not _GENERAL.search(previous) and not _NEGATIVE.search(current):
            warnings.append("转述可能扩大了适用范围。还有哪些地点或时段的记录能支持这一判断？")
        else:
            warnings.append("范围或程度用语有变，请复核适用条件。")
    for pattern, label in ((_NEGATIVE, "否定"), (_TIME_NUMBER, "时间或数字"), (_CAUSE, "因果")):
        if pattern.findall(previous) != pattern.findall(current):
            warnings.append(f"{label}表述有变，请回查依据。")


def _binding(current, prior, entry):
    refs, leads = entry.get("references", []), entry.get("leads", [])
    issues = [dict(number=x["number"], reason=x["reason"]) for x in entry.get("issues", [])]
    unavailable = {issue["number"] for issue in issues}
    warnings = []
    # Only project the ordinal and purpose of each evidence selection. No raw
    # excerpts, aliases, lead text, note bodies, local paths or historical payloads.
    result = dict(
        entry=entry["id"], title=entry["title"], work=entry.get("work", ""),
        decision=entry["decision"], state=entry.get("state", entry["decision"]),
        paragraph=None, note_id="", note_kind="", table=False, text_match=False, meaning="needs_review",
        sources=len(refs), roles=[r.get("role", "待核") for r in refs], leads=len(leads),
        available=[n for n in range(1, len(refs) + 1) if n not in unavailable],
        issues=issues, warnings=warnings,
    )
    if issues:
        warnings.append("部分依据需重新核对，请按原顺序查看对应出处。")
    if not refs or leads:
        warnings.append("有待核线索，不能当作已核依据。" if leads else "还没有关联可核对的依据。")
    if entry["decision"] != "accepted":
        warnings.append("该判断尚未获研究者采纳。")

    excerpt = entry.get("excerpt", "").strip()
    ident = entry.get("note_id", "").strip()
    if marker := _MARK.fullmatch(ident):
        ident = marker[1]
    if ident:
        excerpt = excerpt.replace(f"[^{ident}]", "").strip()
    label = _LABEL.fullmatch(entry.get("paragraph", "").strip())
    number = int(label[1]) if label else None
    try:
        old = None
        if prior:
            old = _locate(prior, excerpt, ident, number, warnings, original=True)
            if old[0] is None:
                warnings.append("旧稿未找到原绑定，无法核对两稿对应关系。")
        row, note = _locate(current, excerpt, ident, number, warnings, old=old)
    except _Ambiguous as exc:
        warnings.append(str(exc))
        return dict(result, status="ambiguous", warnings=list(dict.fromkeys(warnings)))
    if row is None:
        warnings.append("本稿未找到可靠位置，请重新核对段落和注释。")
        return dict(result, status="missing")
    previous, prior_note = old or (None, None)
    if previous and previous["text"] != row["text"]:
        _changes(warnings, previous["text"], row["text"])
    elif excerpt and excerpt not in row["text"]:
        _changes(warnings, excerpt, row["text"])
    if previous:
        number = previous["paragraph"]
        if previous["table"] != row["table"]:
            warnings.append("正文与表格之间发生移动，请核对表格语境。")
    if number and number != row["paragraph"]:
        warnings.append("段落位置有变，请核对前后文。")
    if note and ident != note.id:
        warnings.append("注释已重新编号，请核对新注号。")
    if note and prior_note and note.offset != prior_note.offset:
        warnings.append("注释在段内的位置有变，请核对指向的语句。")
    if note and not (prior_note or (excerpt and excerpt in row["text"])):
        warnings.append("只有注号可供定位，请核对所引转述。")

    return dict(
        result, status="review" if warnings else "located",
        paragraph=row["paragraph"], table=row["table"], note_id=note.id if note else "",
        note_kind=note.kind if note else "",
        text_match=excerpt in row["text"] if excerpt else bool(
            previous and previous["text"].strip() and previous["text"] == row["text"]
        ),
        warnings=list(dict.fromkeys(warnings)),
    )


def audit(doc, before, entries, work=""):
    """One compact report per active manuscript binding. Never mutate drafts or the notebook."""
    bindings = [
        entry for entry in entries
        if entry["decision"] not in ("rejected", "withdrawn") and not entry.get("replaced_by")
        and (not work or not entry.get("work") or entry["work"] == work)
        and entry["kind"] not in ("entity_rule", "checkpoint")
        and (entry.get("paragraph") or entry.get("note_id") or entry.get("excerpt"))
    ]
    if not bindings:
        return []
    current = _Draft(doc)
    prior = _Draft(before) if before else None
    return [_binding(current, prior, entry) for entry in bindings]
