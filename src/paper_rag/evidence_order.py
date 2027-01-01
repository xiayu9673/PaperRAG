"""Small, reversible final ordering rule for research questions.

A question copied into an explicitly empty questionnaire is not an answer.
Never infer this from the file name or a similarity score. Do not discard an
item, synthesize a score, cross scopes, or sort affirmative answers ahead of
negative ones.
"""

from __future__ import annotations

import re
import unicodedata

_ABOUT_QUESTIONS = re.compile(
    r"提纲|清单|题目|题干|问项|问卷|原题|原句|原文|问法|提问|待核|待访|待答|未答|没有回答|"
    r"如何问|怎么问|问题设计|访谈问题|研究问题|访谈设计|问了什么|访谈大纲|问题清单|问句|问题原貌|"
    r"questionnaire|interview guide",
    re.I,
)
_QUESTION = re.compile(r"[?？]|是否|有没有|哪些|何时|何地|哪[天里个]|为什么|怎样|如何|什么|谁|多少|能否")
_LABEL = re.compile(
    r"(?>第?[0-9一二三四五六七八九十]{1,4}[题、.．)]?|Q\d{0,3}|"
    r"(?:半结构式|半结构化)?(?:调研|研究|调查|访谈|座谈|问卷)?(?:提纲|问卷|问题清单|提问单|问题|提问|题目|访谈提纲)|"
    r"(?:这是|仅为|待)?(?:调研|研究|调查|访谈)?(?:提纲|待核问题|待访问题)|"
    r"(?:暂无|尚无|没有|待补充)(?:资料|材料|内容)(?:作答|回答)?|"
    r"(?:暂未|尚未|待|有待|尚待)(?:访谈|作答|回答|填写|补充)|开放题|填空题|[#:、.。，,;；()_\-·])+",
    re.I,
)
_WORDS = re.compile(r"[\u3400-\u9fff]+|[a-z]{3,}", re.I)
_GENERIC = frozenset(
    "是否 有没 哪些 何时 何地 什么 为什 怎样 如何 多少 能否 可以 没有 还有 实际 这个 怎么 谁是 对于".split()
)


def question(query, exact_phrase=None, doc_filter=None, enabled=True):
    if (
        not enabled
        or exact_phrase
        or doc_filter
        or not 6 <= len(query) <= 320
        or not _QUESTION.search(query)
        or _ABOUT_QUESTIONS.search(query)
    ):
        return ""
    value = _compact(query).strip("?。.")
    return value if len(value) >= 5 else ""


def _compact(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def _empty_question(content, needle):
    if len(content) > 640:
        return False
    text = _compact(content)
    before, found, after = text.partition(needle)
    if not found or not (before or after):
        return False
    after = after.lstrip("?")
    # Merely ending a paragraph with a question is not sufficient. A heading
    # can precede a clearly marked prompt, but must not contain a statement.
    if before and after and not _LABEL.fullmatch(before):
        if (
            re.fullmatch(r"[\u3400-\u9fff]{2,8}。", before)
            and any(label in after for label in ("提纲", "问卷", "待核问题"))
            and not re.search("未|无|不|已|没|否|仅|撤|拒|同意|计划", before)
        ):
            before = ""
        else:
            return False
    remainder = before + after
    return bool(re.search(r"提纲|问卷|问题|提问|待填|待答|待访|尚未作答|尚未填写", remainder)) and bool(
        _LABEL.fullmatch(remainder)
    )


def _terms(text):
    for word in _WORDS.findall(text):
        if word.isascii():
            yield word
        else:
            for pos in range(len(word) - 1):
                pair = word[pos : pos + 2]
                if pair not in _GENERIC:
                    yield pair


def prefer_evidence(needle, hits, stats=None):
    """Move just one relevant candidate ahead of leading empty prompts."""
    if not needle or len(hits) < 2:
        return hits
    first = hits[0]
    scope = first.kb, first.project
    for n, hit in enumerate(hits[:5]):
        if (
            getattr(hit, "identifier_match", False)
            or (hit.kb, hit.project) != scope
            or getattr(hit, "review_stale", False)
        ):
            return hits
        version = getattr(hit, "review_version", "")
        turn = getattr(hit, "segment_id", "")
        # Never demote a real utterance. A published answer already selected
        # by the scoped index may move with its full, unchanged locator.
        if version or turn:
            if (
                not n
                or not version
                or not turn
                or hit.kb != "primary"
                or not hit.project
                or not hit.relative_path
                or hit.section != "忠实校对稿"
                or any(h.relative_path == hit.relative_path for h in hits[:n])
            ):
                return hits
        if _empty_question(hit.content, needle):
            if version:
                return hits
            continue
        if not n or getattr(hit, "draft_basis", ""):
            return hits
        # Do not promote a second question, a title alone, or an unrelated
        # response. A heading followed by an answer remains eligible.
        body = _compact(hit.content).rsplit("?", 1)[-1]
        if (
            len(body) < 6
            or (len(body) <= 128 and _LABEL.fullmatch(body))
            or re.match(r"(?:访谈提纲|调研提纲|研究问题|问题清单|待访问题|题目|提问|问题)[:：]", body)
            or not any(t in body for t in _terms(needle))
        ):
            return hits
        if stats is not None:
            stats["leading_prompts"] = n
        return [hit, *hits[:n], *hits[n + 1 :]]
    return hits
