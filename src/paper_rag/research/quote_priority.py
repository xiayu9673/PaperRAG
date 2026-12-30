"""Rank manuscript occurrences for review. A cue never establishes attribution."""

from __future__ import annotations

import re

from paper_rag.evidence_store import check

from .anchors import _DEF, _MARK
from .manuscript import CITE

_LEVELS = ("bound", "strong", "possible", "concept")
_PUNCTUATION = " \t，,。.!！?？；;、"
_SOURCE = re.compile(
    r"[（(【\[][^()（）【】\[\]“”\n]{0,60}?"
    r"(?:访谈|受访|采访|口述|笔记|记录|录音|档案|编号|第?\s*\d+\s*页|[12]\d{3}|[a-z]+[-_]?\d+)"
    r"[^()（）【】\[\]“”\n]{0,60}[）)】\]]",
    re.I,
)
_SPEECH = re.compile(
    r"(?:说|讲|答|回答|回应|回忆|表示|指出|强调|提到|追问|问|写|记载|坦言|解释|直言|补充|反问|"
    r"原话|原文|原句|答复|引语|发言|回复|告诉我|告诉我们|告诉记者|引述|引自|引用|\bsaid|\basked|\breplied)"
    r"(?:道|称|是|为|说|了|过)?\s*[，,:：]?\s*$",
    re.I,
)
_ATTRIBUTION = re.compile(
    r"[\s，,]*(?:他|她|受访者|访谈对象|村民|村干部|负责人|发言人|[A-Za-z]+\d+)\s*"
    r"(?:这样|如此|当时|曾|也)?(?:说|讲|答|回答|回应|表示|回忆|解释|写道|指出|问)"
    r"(?:道)?\s*(?=[，,。.!！?？；;]|$)"
)
_TERM_BEFORE = re.compile(r"(?:所谓的?|简称|称为|称作|称之为|命名为|定义为|界定为|概念|术语|关键词)\s*[：:]?\s*$")
_TERM_AFTER = re.compile(r"\s*(?:这[一两个种]?|的)?(?:概念|一词|术语|用词|称谓|提法|一说|标签|范畴|视角|框架|模式|机制|理论|模型)")
_CLAIM_BEFORE = re.compile(
    r"(?:认为|主张|提出|声称|断言|论证|反驳|否认|质疑|批评|证明|表明|显示|意味着|结论|观点|判断)"
    r"(?:了|是|为)?\s*[，,:：]?\s*$"
)
_CLAIM_AFTER = re.compile(r"\s*(?:这[一项种个]?|的)?(?:观点|主张|结论|判断|论断|论点|看法|说法|指控)")
_ANSWER = re.compile(
    r"(?:嗯|有|是|否|行|好|对|同意|可以|愿意|办过|去过|yes|no)", re.I,
)
# An unmarked short reply can still be the only counterexample. A list
# separator such as 、 alone is not evidence of a complete utterance.
_CLAUSE = re.compile(r"[不没未无]|并非|拒绝|^[我你咱他她]|[了呀吗呢嘛吧啊啦]$|[。！？!?]")


def classify(paragraph, row, *, binding=False, ledger=False):
    """Use only this occurrence's immediate context. Never deliver adjacent manuscript text."""
    if binding:
        return "bound", "本处已登记依据"
    if ledger:
        return "bound", "研究本有同文"
    if row.get("note_kind"):
        return "strong", "注释内引文"

    text, quote, start = paragraph["text"], row["quote"], row["offset"]
    stop = start + len(quote) + 2
    left = text[max(0, start - 60):start]
    right = text[stop:stop + 160]
    tail = right.lstrip(_PUNCTUATION)
    # Word stores the marker as an offset, outside the visible text. Do not
    # promote every other term in a paragraph with a single footnote.
    after = stop + len(right) - len(tail)
    if any(start < note["offset"] <= after for note in paragraph.get("notes", ())):
        return "strong", "本处有注释"
    if (
        _MARK.match(tail) or CITE.match(tail) or _SOURCE.match(tail)
        or re.match(r"[①-⑳¹²³⁰-⁹]", tail) or _DEF.match(text[:128])
    ):
        return "strong", "本处有引注或来源标记"
    if _SPEECH.search(left) or _ATTRIBUTION.match(right):
        return "strong", "有言说或回答提示"
    if _TERM_BEFORE.search(left) or _TERM_AFTER.match(right):
        return "concept", "疑似术语或概念"
    if left.rstrip().endswith(("：", ":")):
        return "strong", "冒号引出原话候选"
    if _CLAIM_BEFORE.search(left) or _CLAIM_AFTER.match(right):
        return "possible", "论点或判断中的引语候选"
    compact = "".join(quote.split())
    if len(compact.replace("、", "")) <= 7:
        if _ANSWER.fullmatch(compact.strip(_PUNCTUATION)) or _CLAUSE.search(compact):
            return "possible", "可能是简短回答或陈述"
        return "concept", "短语，未识别到引语线索"
    return "possible", "可能是引语"


def _level(row):
    level = row.get("quote_priority")
    if level in _LEVELS:
        return level
    # Older in-memory reports have no priority. Do not drop a review candidate.
    if row.get("in_ledger"):
        return "bound"
    return "concept" if row.get("status") == "short_term" else "possible"


def quote_summary(rows):
    counts = dict.fromkeys(_LEVELS, 0)
    for row in rows:
        counts[_level(row)] += 1
    return counts


def select_quotes(rows, view="priority"):
    """Keep manuscript order in likely/all, and within each priority group."""
    check(view in ("priority", "likely", "all"), "请选择引语优先、全部疑似引语或所有引号。")
    if view == "all":
        return list(rows)
    candidates = [row for row in rows if _level(row) != "concept"]
    if view == "priority":
        candidates.sort(key=lambda row: _LEVELS.index(_level(row)))
    return candidates
