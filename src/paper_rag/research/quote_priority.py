"""Rank manuscript occurrences for review. A cue never establishes attribution."""

from __future__ import annotations

import re

from paper_rag.evidence_store import check

from .anchors import _DEF, _MARK
from .manuscript import CITE

_LEVELS = ("bound", "strong", "possible", "concept")
_PUNCTUATION = " \t，,。.!！?？；;、"
_CODE = r"[A-Za-z]{1,8}[-_]?\d+(?:[-_][A-Za-z0-9]{1,8})?"
_SOURCE_ID = rf"(?:{_CODE}|(?:访谈|口述|受访者|采访)(?:记录|编号|编码)?\s*(?:{_CODE}|\d+))"
_SOURCE = re.compile(
    r"[（(【\[〔［][^()（）【】\[\]〔〕［］“”「」\"\n]{0,60}?"
    rf"(?:访谈|受访|采访|口述|笔记|记录|录音|档案|编号|编码|第?\s*\d+\s*页|[12]\d{{3}}|{_CODE})"
    r"[^()（）【】\[\]〔〕［］“”「」\"\n]{0,60}[）)】\]〕］]",
    re.I,
)
_SOURCE_BEFORE = re.compile(
    rf"(?:{_SOURCE.pattern}|{_SOURCE_ID}|(?:访谈|口述|录音|现场)记录|"
    rf"(?:^|[。；;！？!?]|参见|据|见)(?:{CITE.pattern}|{_MARK.pattern}))\s*[，,]?\s*$", re.I,
)
_SOURCE_AFTER = re.compile(
    rf"(?:[—–-]{{1,2}}\s*)?{_SOURCE_ID}\s*(?=[，,。.!！?？；;]|$)"
)
_SPEECH = re.compile(
    r"(?:说|讲|答|回答|回应|回忆|表示|指出|强调|提到|追问|问|写|记载|坦言|解释|直言|补充|反问|"
    r"形容|描述|感叹|写下|提及|提起|回道|谈到|口中的|"
    r"(?<![简名统俗昵通全别合旧美代职标])称(?!为|作|之为)|"
    r"原话|原文|原句|答复|引语|发言|回复|告诉我|告诉我们|告诉记者|引述|引自|引用|\bsaid|\basked|\breplied)"
    r"(?:道|称|是|为|说|了|过)?\s*[，,:：]?\s*$",
    re.I,
)
_ATTRIBUTION = re.compile(
    rf"(?:[\s，,]*(?:他|她|受访者|访谈对象|村民|村干部|负责人|发言人|{_CODE})|"
    r"\s*[，,]\s*[\u3400-\u9fff]{1,8})\s*"
    r"(?:这样|如此|当时|曾|也)?(?:说|讲|答|回答|回应|表示|回忆|解释|写道|指出|问|称)"
    r"(?:道)?\s*(?=[，,。.!！?？；;]|$)"
)
_TERM_BEFORE = re.compile(r"(?:所谓的?|简称|称为|称作|称之为|命名为|定义为|界定为|概念|术语|关键词)\s*$")
_TERM_AFTER = re.compile(r"\s*(?:这[一两个种]?|的)?(?:概念|一词|术语|用词|称谓|提法|一说|标签|范畴|视角|框架|模式|机制|理论|模型)")
_CLAIM_BEFORE = re.compile(
    r"(?:认为|主张|提出|声称|断言|论证|反驳|否认|质疑|批评|证明|表明|显示|意味着|结论|观点|判断|反例|例外)"
    r"(?:了|是|为)?\s*[，,:：]?\s*$"
)
_CLAIM_AFTER = re.compile(r"\s*(?:这[一项种个]?|的)?(?:观点|主张|结论|判断|论断|论点|看法|说法|指控|反例|例外)")
_ANSWER = re.compile(
    r"(?:嗯|有|是|否|行|好|对|能|要|在|知道|同意|赞成|支持|通过|可以|愿意|办过|去过|听过|见过|收到)的?",
)
# An unmarked short reply can still be the only counterexample. A list
# separator such as 、 alone is not evidence of a complete utterance.
_CLAUSE = re.compile(
    r"[不没未无]|并非|拒绝|反对|否决|撤销|撤回|搁置|暂缓|取消|叫停|停工|缺席|反例|例外|少数|部分|只有|仅|已经|"
    r"^[我你咱他她俺只已]|[了呀吗呢嘛吧啊啦]$|[，,。！？!?；;：:]"
)
_EN_REPLY = re.compile(r"\b(?:(?i:yes|no|not|never|only|I|we|you|they|he|she)|[Ii]t)\b")
_NUM = r"[零〇一二两三四五六七八九十百千万亿半]"
_VALUE = re.compile(
    rf"\d|分之|^(?:约|近|共|合计|大约|超过|不足)?{_NUM}+(?:左右|以上|以下|多|余)?$|"
    rf"{_NUM}(?:[人户次亩成吨份票元块斤辆](?!一)|公里|公斤|[年月日天个](?:左右|以上|以下|多|余)?$)"
)
# A year embedded in a short initiative name can resemble a figure. Require
# naming context or a name suffix; a year or a dated action alone is evidence.
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)年?")
_NAME_CONTEXT = re.compile(r"(?:引入|建设|打造|实施|推行|推进|启动|开展|推广|举办|开设|采用|创建|依托|设立|推出)\s*$")
_NAME_TYPE = r"(?:计划|项目|行动|工程|平台|系统|中心|论坛|方案|规划|议程|战略|大会|节|版[）)]?)"
_TITLE = re.compile(r"[A-Z][A-Za-z]+(?:[- ](?:[A-Z][A-Za-z]+|of|and)){0,3}(?: (?:19|20)\d{2})?")


def _short_name(left, quote, right, compact):
    if not re.fullmatch(r"[\u3400-\u9fffA-Za-z\d+&·•・()（）-]+", compact):
        return False
    if _TITLE.fullmatch(quote.strip()):
        return True
    year = _YEAR.search(compact)
    name = compact[:year.start()] + compact[year.end():] if year else compact
    if not re.search(r"[\u3400-\u9fffA-Za-z]{2}", name) or _VALUE.search(name):
        return False
    if not year and not re.search("[A-Za-z]", name):
        return False
    if re.search(_NAME_TYPE + "$", compact) or (year and re.search("[·•・]", name)):
        return True
    if year and (year.end() != len(compact) or compact.endswith("年")):
        return False
    return bool(_NAME_CONTEXT.search(left) or re.match(_NAME_TYPE, right.lstrip()))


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
        or _SOURCE_BEFORE.search(left) or _SOURCE_AFTER.match(tail)
        or re.match(r"[①-⑳¹²³⁰-⁹]", tail) or _DEF.match(text[:128])
    ):
        return "strong", "本处有引注或来源标记"
    if _SPEECH.search(left) or _ATTRIBUTION.match(right):
        return "strong", "有言说或回答提示"
    if left.rstrip().endswith(("：", ":")):
        return "strong", "冒号引出原话候选"
    if _CLAIM_BEFORE.search(left) or _CLAIM_AFTER.match(right):
        return "possible", "论点或判断中的引语候选"
    # Explicitly discussing the word itself ("用…一词") differs from adding
    # a generic label to a potentially consequential reply ("…这一概念").
    if re.search(r"(?:用|所谓的?)\s*$", left) and right.lstrip().startswith("一词"):
        return "concept", "疑似术语或概念"
    compact = "".join(quote.split())
    if len(compact) <= 24:
        name = _short_name(left, quote, right, compact)
        clause = compact.removeprefix("未来") if name else compact
        if _ANSWER.fullmatch(compact.strip(_PUNCTUATION)) or _CLAUSE.search(clause) or _EN_REPLY.search(quote):
            return "possible", "可能是简短回答或陈述"
        if name:
            return "concept", "疑似含年份或外文的名称"
        if _VALUE.search(compact):
            return "possible", "可能含有数值或日期"
    if _TERM_BEFORE.search(left) or _TERM_AFTER.match(right):
        return "concept", "疑似术语或概念"
    if len(compact.replace("、", "")) <= 8:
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
