"""Optional multi-perspective recall. Surface leads, never infer who corroborates whom."""

from __future__ import annotations

import re
from collections import Counter

from paper_rag.evidence_resolver import canonical
from paper_rag.review_text import _header

_SPLIT = re.compile(
    r"[；;，,。？！?、\n]|(?:以及|分别|同时|随后|而后)|(?<=[\u4e00-\u9fff])(?:与|和|及)(?=[\u4e00-\u9fff])"
)
_ATOM = re.compile(r"[a-zA-Z0-9]+(?:[-./][a-zA-Z0-9]+)*|[\u3400-\u9fff]+")
_DERIVED = re.compile("摘编|纪要|汇编|转述|转载|综述|旧稿|摘录|分析稿|初稿")
_ASK = re.compile(r"^(?:问|采访者|访谈者|提问者|研究者|Q)\s*(?:[：:]|\d\d?:)", re.I)


def expand(questions, exact):
    # An explicit plan, a required phrase, or a long prompt must not be rewritten.
    if len(questions) != 1 or exact or len(questions[0]) > 300:
        return questions
    text = questions[0]
    pieces = [x.strip() for x in _SPLIT.split(text)]
    # "甲和乙对复工的说法" benefits from separating the second party
    # and the event, without manufacturing a name, date or synonym.
    if len(pieces) > 1:
        parts = re.split(
            r"(?<=.)(?:关于|对于|是否|何时|如何|对|就|各自|在(?=\d{4}年))",
            pieces[-1],
            maxsplit=1,
        )
        if len(parts) == 2 and min(map(len, parts)) >= 2:
            pieces[-1:] = parts
    pieces = [x for x in pieces if 2 <= len(x) <= 100 and x != text]
    return list(dict.fromkeys([text, *pieces]))[:6] if len(pieces) >= 2 else questions


def _terms(text):
    for word in _ATOM.findall(text.casefold()):
        if word.isascii() or len(word) < 3:
            yield word
        else:
            yield from (word[i : i + 2] for i in range(len(word) - 1))


def _responses(text):
    """Keep character offsets while suppressing complete interviewer turns."""
    speaker_is_interviewer = False
    offset = 0
    for line in text.splitlines(keepends=True):
        header = _header(line)
        if header and header[0]:
            speaker_is_interviewer = bool(_ASK.match(header[0] + ":"))
        elif _ASK.match(line.strip()):
            speaker_is_interviewer = True
        if not speaker_is_interviewer:
            yield offset, line
        offset += len(line)


def _body(text):
    return "".join(line for _, line in _responses(text))


_FOLLOWUP = re.compile(
    r"更正|撤销|撤回|作废|失效|撤消|改口|纠正|驳回|终审|勘误|未获批|不予|未通过|否认|澄清|例外|暂缓|"
    r"未实施|未执行|不包括|不含|不适用|不成立|(?:除|除了).{1,16}?(?:以外|之外|除外)|"
    r"\b(?:withdrawn|retracted|corrected|revoked|except|rescinded)\b",
    re.I,
)


def review_anchor(text, query):
    """Use visible local context, without turning every negation into a fact."""
    if not _FOLLOWUP.search(text):
        return None
    terms = set(_terms(_FOLLOWUP.sub(" ", query)))
    if not terms:
        return None
    best = None
    for offset, line in _responses(text):
        for cue in _FOLLOWUP.finditer(line):
            start, stop = cue.span()
            window = line[max(0, start - 96) : stop + 96]
            score = len(terms.intersection(_terms(window)))
            if score and (best is None or score >= best[0]):
                best = (score, offset + start, offset + stop)
    return best[1:] if best else None


def _lead_candidates(whole, signals, limit):
    """Keep the whole-question order. A cue is a lead, not a truth assessment."""
    if not whole:
        return []
    candidates = [k for k in whole if signals[k][0] or signals[k][1]]
    if not candidates:
        return []
    lead = candidates[0]
    pool = candidates[: max(4, limit)]
    # A correction from the top whole-question pool gets an opportunity even
    # when the split turns mostly match other names or dates.
    correction = next((k for k in pool if signals[k][2]), None)
    anchors = [lead]
    if correction is not None and correction != lead and limit >= 2:
        anchors.append(correction)
    # Leave room for subquestions and conflicting testimony.
    slots = max(len(anchors), min(4, limit // 3))
    return anchors + [k for k in candidates if k not in anchors][: slots - len(anchors)]


def arrange(keys, hits, questions, texts, *, whole=(), limit=6):
    """Preserve engine rank within comparable leads and retain the rest for expansion.

    Preserve the original leads before splitting. Exact passage copies get a later
    turn, but remain addressable. Neither a common title nor approximate text
    similarity is a reason to merge files.
    """
    by_question = [set(_terms(q)) for q in questions]
    frequency = Counter(term for terms in by_question[1:] for term in terms)
    vocab = set().union(*by_question)
    groups = [[] for _ in questions]
    sources, copies, signals = {}, {}, {}
    for rank, key in enumerate(keys):
        h = hits[key]
        name = h["relative_path"]
        sources[key] = canonical(name)
        body = _body(texts[key])
        words = set(_terms(body)) & vocab
        title = h["title"] or ""
        names = set(_terms(name.rsplit("/", 1)[-1] + " " + title))
        copy = re.sub(r"[ \t]+", " ", texts[key].strip())
        copies[key] = copy if copy else key
        interview = (
            h["source_tier"] in ("raw_transcript", "cleaned_transcript")
            or "访谈" in name
        )
        derived = bool(_DERIVED.search(name.rsplit("/", 1)[-1] + " " + title))
        main = words & by_question[0]
        useful = bool(body.strip()) and not derived
        signals[key] = (
            useful and bool(main),
            useful and body == texts[key],
            useful and bool(main) and review_anchor(body, questions[0]) is not None,
        )
        for qi in h["questions"]:
            terms = by_question[qi - 1]
            distinct = {w for w in terms if frequency[w] <= 1}
            specific = distinct or terms
            found = len(specific & words)
            overlap = len(terms & words)
            # Title-only and question-only hits remain leads, not statements.
            score = (
                bool(found),
                not derived,
                overlap / max(1, len(terms)),
                bool(specific & names),
                interview,
                -rank,
            )
            groups[qi - 1].append((score, key))
    for group in groups:
        group.sort(key=lambda pair: pair[0], reverse=True)
    selected, seen, repeated = [], set(), set()
    # key order is interleaved across queries. Only the actual original
    # search can establish the baseline, never a subquestion or an alias.
    if len(questions) > 1:
        for key in _lead_candidates(whole, signals, limit):
            if sources[key] not in seen and copies[key] not in repeated:
                selected.append(key)
                seen.add(sources[key])
                repeated.add(copies[key])
    order = [*groups[1:], groups[0]]
    # First keep distinct literal leads, then semantic/secondary leads in
    # engine order. Never fill an unanswered facet with a duplicate.
    for phase in ("uncovered", "literal", "semantic"):
        for group in order:
            for score, key in group:
                if phase != "semantic" and not score[0]:
                    break
                if phase == "uncovered" and key in selected:
                    break
                if (
                    key not in selected
                    and sources[key] not in seen
                    and copies[key] not in repeated
                ):
                    selected.append(key)
                    seen.add(sources[key])
                    repeated.add(copies[key])
                    break
    for key in keys:
        if sources[key] not in seen and copies[key] not in repeated:
            selected.append(key)
            seen.add(sources[key])
            repeated.add(copies[key])
    # In grouped responses the remaining positions may be delivered as
    # additional_hits. Keep a relevant same-source correction ahead of repeats.
    secondary = [k for k in whole if sources[k] in seen and signals[k][2]]
    return list(dict.fromkeys([*selected, *secondary, *keys]))


def visible(result, questions):
    """Count only literal strings in this page's delivered excerpts, never hidden hits."""
    excerpts = [
        x["text"].casefold()
        for hit in result["hits"]
        for x in (hit, *hit.get("additional_hits", []))
    ]
    result["interview"]["not_visible"] = [
        i
        for i, q in enumerate(questions, 1)
        if not any(q.casefold() in x for x in excerpts)
    ]
