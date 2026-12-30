"""Local, read-only comparison of argument changes. Flags are prompts for the author.

A change of wording and a change of evidence are independent observations.
Neither permits the program to accept, reject or supersede a research claim.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from difflib import SequenceMatcher
import re

from paper_rag.evidence_store import check, string
from . import anchors, manuscript

# Bounded patterns. A match identifies a dimension worth comparing, never intent.
CORE = re.compile(
    r"本文(?:的)?(?:主要|核心|试图|旨在)?(?:发现|认为|主张|论证|解释|提出|贡献|关注|回答|探讨|考察)|"
    r"核心(?:论点|命题|贡献|判断)|研究(?:问题|发现|表明|结论)|本研究(?:关注|认为|表明|发现)|"
    r"\b(?:we (?:argue|find|ask)|this (?:paper|study) (?:argues|asks|shows))\b",
    re.I,
)
RULES = {
    "研究问题": r"何以|为何|如何|为什么|何时|在何种|是否|研究问题|[？?]|\b(?:why|how|whether)\b",
    "机制解释": r"机制|路径|中介|调节|通过|借助|依靠|依赖|取决于|经由|源于|促成|传导|激励|约束|\b(?:via|mechanisms?|mediates?)\b",
    "主体": r"村集体|村委会|乡镇政府|街道办|理事会|合作社|行政村|村民|农户|访谈者|受访者|居民|企业|干部|"
    r"政府|部门|组织|平台|代表|学校|学员|参与者|[甲乙丙丁][乡村组区县镇]|[A-Z]\d{2,6}",
    "事实阶段": r"拟定|预计|计划|公示|获批|申请|试行|试火|签约|到账|发放|到岗|上岗|领证|投产|开工|通车|竣工|完工|撤回|撤销|更正|生效|落实|完成|实施|移交|授权",
    "时间与数量": r"(?:截至|截止|迄今|自从|首次|当时|当年|此前|此后|同期|至今|历年|首周|当月|已于)|"
    r"[〇零一二三四五六七八九十百千万两半]{1,16}(?:个?月|年|日|周|次|户|村|人次?|例|元|组|天|成|季度|批|项)|"
    r"\d+(?:[.,]\d+)*(?:个百分点|人次|万元|亿元|公斤|千克|[%％年月日周次户人元组天批吨])?",
    "因果强度": r"相关|关联|伴随|表明|说明|证实|证明|决定|导致|造成|归因|从而|因此|因而|由于|得益于|使得|引发|"
    r"产生了?|带来|促进|推动|提高|提升|改善|减少|降低|\b(?:caused?|led to|associated|suggests?|proves?)\b",
    "适用范围": r"试点|试行|样本|受访|部分|少数|个别|一些|本村|本地|仅限|只限|仅|局部|有时|通常|"
    r"全部|所有|普遍|全面|全县|全国|整村|全体|一律|均|长期|总是|必然|任何|\b(?:all|only|some|always)\b",
    "否定与限定": r"尚未|并非|不能|不可|未经|没有|不一定|不代表|无法|不足以|未必|并不|不|未|无|缺少|暂|待核|"
    r"可能|或许|或可|推测|倾向|一定程度|据称|自述|拟|计划|预计|约|\b(?:no|not|never|may|might|could)\b",
    "反例与分歧": r"反例|例外|但|然而|相反|除外|分歧|争议|并非所有|另一种|未能排除|不能排除|无法排除|"
    r"有别于|仍有|也有|却|未参加|缺席|退出|\b(?:but|except|however|contrary)\b",
}
PATTERNS = {k: re.compile(v, re.I) for k, v in RULES.items()}
ASCEND = re.compile(
    r"造成|导致|决定|完全归因|唯一原因|证实|证明|必然|均已|全部|所有|普遍|全面|正式投产|全部上岗"
)
AUTHOR_CHANGE = "待作者判断"
CRITICAL = {
    "核心论点",
    "研究问题",
    "反例与分歧",
    "否定与限定",
    "因果强度",
    "适用范围",
    "出处缺失",
    "研究依据待复核",
}


def _tokens(text):
    return re.sub(r"[\s，,。；;:：!?！？、]+", "", text.casefold())


def _contexts(text, pattern):
    # A question can keep its question word, and a causal statement its
    # connective, while changing what it claims. Compare those clauses too.
    return [_tokens(part) for part in re.split(r"[。！？；!?;\n]", text) if pattern.search(part)]


def _bigrams(text):
    value = _tokens(text)
    return set(zip(value, value[1:]))


def _pair(old, new):
    """Use unique unchanged passages first. Never match repeated prose by number alone."""
    a, b = list(old.values()), list(new.values())
    left, right = ([x["text"] for x in seq] for seq in (a, b))
    na, nb = Counter(left), Counter(right)
    indices = {s: i for i, s in enumerate(left) if na[s] == 1 and nb[s] == 1}
    pairs = {indices[s]: j for j, s in enumerate(right) if s in indices}
    # Only use distinctive, monotone anchors to delimit blocks; moved exact
    # matches are already preserved. Limit fuzzy work to small local gaps.
    l = [s if s in indices else i for i, s in enumerate(left)]
    r = [s if s in indices else -1 - i for i, s in enumerate(right)]
    taken = set(pairs.values())
    for op, u, v, w, z in SequenceMatcher(None, l, r, autojunk=False).get_opcodes():
        if op != "replace":
            continue
        prev = [i for i in range(u, v) if i not in pairs and na[left[i]] == 1 and not nb[left[i]]]
        curr = [j for j in range(w, z) if j not in taken and nb[right[j]] == 1 and not na[right[j]]]
        if not prev or not curr or len(prev) * len(curr) > 256:
            continue
        grams = {j: _bigrams(right[j]) for j in curr}
        candidates = defaultdict(list)
        reverse = defaultdict(list)
        for i in prev:
            g = _bigrams(left[i])
            for j, h in grams.items():
                score = 2 * len(g & h) / max(1, len(g) + len(h))
                if score >= 0.30 or (len(prev) == len(curr) == 1 and score >= 0.15):
                    candidates[i].append((score, j))
                    reverse[j].append((score, i))

        def best(values):
            values = sorted(values, reverse=True)
            if len(values) == 1 or (values and values[0][0] - values[1][0] > 0.1):
                return values[0][1]

        for i, values in candidates.items():
            j = best(values)
            if j is not None and best(reverse[j]) == i:
                pairs[i] = j
                taken.add(j)
    # Repeated prose with identical note attachments neither establishes
    # a unique location nor constitutes a deletion followed by an addition.
    identical = defaultdict(list)

    def signature(row):
        return row["text"], tuple(manuscript._note_bindings(row)), row["table"]

    for j in reversed(range(len(b))):
        if j not in taken:
            identical[signature(b[j])].append(j)
    for i, row in enumerate(a):
        if i not in pairs and identical.get(signature(row)):
            pairs[i] = identical[signature(row)].pop()
            taken.add(pairs[i])
        yield row, b[pairs[i]] if i in pairs else None
    for j, row in enumerate(b):
        if j not in taken:
            yield None, row


def _bibliography(doc):
    # Numbered references may silently change targets without a change in
    # the citing paragraph. Retain their text for comparison only.
    numbered, authors = defaultdict(list), defaultdict(list)
    for row in doc["paragraphs"]:
        if not row.get("bibliography") or row.get("toc"):
            continue
        value = row["text"].strip()
        if marker := manuscript._ENTRY_NUMBER.match(value):
            value = value[marker.end() :].strip()
            numbered[int(marker[1] or marker[2])].append(value)
        if source := manuscript._source(value):
            authors[source.author.casefold(), source.year].append(value)
    return numbered, authors


def _refs(row, bib):
    if row is None:
        return []
    result = [(n["kind"], n["content"].strip()) for n in row["notes"]]
    numbered, authors = bib
    for index in manuscript._keys(row["text"]):
        result.append(("编号", tuple(numbered.get(index, ())) or str(index)))
    for key in manuscript._named_keys(row["text"], False, ()):
        result.append(
            ("作者年份", tuple(authors.get((key.author.casefold(), key.year), ())) or key.label())
        )
    return result


def _reference_delta(old, new, clean):
    # Compare source content rather than regenerated Word ids. Only emit
    # changed citations, never the researcher's private notebook or comments.
    missing = Counter(old) - Counter(new)
    if not missing:
        return ""
    labels = {"footnote": "脚注", "endnote": "尾注", "编号": "顺序引注", "作者年份": "作者年份"}
    result = []
    for kind, source in list(missing)[:2]:
        target = source if isinstance(source, str) else " / ".join(source[:2])
        safe = clean(target)
        result.append(
            labels.get(kind, "引注")
            + "　"
            + (safe[:100] + ("…" if len(safe) > 100 else "") or "缺少注释正文")
        )
    if sum(missing.values()) > 2:
        result.append("其余见稿件")
    return " · ".join(result)


def _attachment(row):
    # Compare the words leading into the marker. An edit in the following
    # sentence should not be reported as a moved note.
    surface = row["text"]
    positions = [n["offset"] for n in row["notes"]]
    positions.extend(m.start() for m in manuscript.CITE.finditer(surface))
    return [_tokens(surface[max(0, pos - 48) : pos]) for pos in positions]


def _inline(a, b, focus=""):
    # A visible excerpt is taken only from already redacted prose. Never cut
    # at an unmasked boundary and inadvertently expose half a private name.
    start = 0
    for x, y in zip(a, b):
        if x != y:
            break
        start += 1
    other = start
    if focus and focus in a:
        start = a.index(focus)
        other = b.find(focus)
        if other < 0:
            # An estimate for the display window only. Never use it as a citation.
            flank = a[max(0, start - 36) : start]
            other = (
                b.index(flank) + len(flank)
                if flank and b.count(flank) == 1
                else round(start * len(b) / max(1, len(a)))
            )

    def span(text, offset):
        if len(text) <= 340:
            return text
        pos = min(max(0, offset - 105), len(text) - 340)
        return ("…" if pos else "") + text[pos : pos + 340] + ("…" if pos + 340 < len(text) else "")

    return span(a, start), span(b, other)


def inspect(current, prior, *, focus="", bindings=(), clean=lambda s: s, reflows=()):
    focus = string(focus, 1600).strip()
    check(not focus or prior, "请先选择对照稿，再指定其中的核心原句。")
    if not prior:
        return [], None
    old, new = anchors._Draft(prior).rows, anchors._Draft(current).rows
    old_bib, new_bib = _bibliography(prior), _bibliography(current)
    targets = []
    if focus:
        from .argument import _layout
        body,_ = _layout(old)
        targets = [i for i, row in body.items() if focus in row["text"]]
        check(
            len(targets) == 1 and old[targets[0]]["text"].count(focus) == 1,
            "未能唯一找到核心原句。请从对照稿正文同一段中多选几个字，保留标点并去掉注号。",
        )
    # Exact 1-to-many and many-to-1 matches have their own source checks
    # in the argument view. Do not count them as a deletion and an insertion.
    for prev,now in reflows:
        for i in prev:
            old.pop(i,None)
        for i in now:
            new.pop(i,None)
    bound = defaultdict(set)
    for item in bindings:
        if item.get("paragraph") and item.get("decision") == "accepted":
            bound[item["paragraph"]].update(item.get("roles", []))
            if item.get("issues") or item.get("status") != "located":
                bound[item["paragraph"]].add("待核")
    rows = []

    def flag(key):
        if key not in flags:
            flags.append(key)

    for before, after in _pair(old, new):
        a, b = (r["text"] if r is not None else "" for r in (before, after))
        old_n = before["paragraph"] if before else None
        new_n = after["paragraph"] if after else None
        focused = old_n in targets
        salient = focused or CORE.search(a) or CORE.search(b)
        flags = []
        notes_a, notes_b = _refs(before, old_bib), _refs(after, new_bib)
        marks = bound.get(new_n, set())
        # Compare note text and its actual attachment, not editor-generated ids.
        if len(notes_b) < len(notes_a) or (notes_b and any(not text for _, text in notes_b)):
            flag("出处缺失")
        elif notes_a != notes_b:
            flag("出处变化")
        elif notes_a and _attachment(before) != _attachment(after):
            flag("注释位置或语境")
        if "待核" in marks:
            flag("研究依据待复核")
        if after and any(n.get("duplicate") for n in after["notes"]):
            flag("注释无法唯一定位")
        if (not before or not after) and a == b and not a:
            continue
        if a != b:
            x, y = (manuscript.CITE.sub("", v) for v in (a, b))
            if _tokens(x) != _tokens(y) or x.count("？") + x.count("?") != y.count("？") + y.count("?"):
                if salient:
                    flag("核心论点")
                for name, pattern in PATTERNS.items():
                    if (
                        pattern.findall(x) != pattern.findall(y)
                        or name in ("研究问题", "机制解释", "反例与分歧", "因果强度")
                        and _contexts(x, pattern) != _contexts(y, pattern)
                    ):
                        flag(name)
                if not before or not after:
                    if flags or marks or len(x or y) >= 24:
                        flag("新增或未配对" if after else "删除或未配对")
                if focused and not after:
                    flag("需核对是否拆段或移位")
                if "反例" in marks:
                    flag("反例与分歧")
                if "限定" in marks:
                    flag("适用范围")
        if not flags:
            continue
        if "出处缺失" in flags:
            hint = "核对是否仍有对应出处或同等依据。只删去了辅助背景时，可保留精简。"
        elif "反例与分歧" in flags:
            hint = "请核对例外是否仍被回应，结论是否需要收窄。"
        elif "研究依据待复核" in flags:
            hint = "请回到关联的研究记录，核对依据版本和转述位置。"
        elif "核心论点" in flags or ASCEND.search(b) and not ASCEND.search(a):
            hint = "请核对新增判断所依赖的证据，以及是否改变原有解释。"
        else:
            hint = "请对照原句和出处，留意主体、时间及适用条件。"
        # Use the literal uploaded text here. Markdown normalization strips
        # note markers and code spans, which may be part of a masking token.
        old_clip, new_clip = _inline(
            clean(prior["paragraphs"][old_n - 1]["text"]) if before else "",
            clean(current["paragraphs"][new_n - 1]["text"]) if after else "",
            clean(focus) if focused else "",
        )
        rows.append(
            dict(
                baseline_paragraph=old_n,
                paragraph=new_n,
                prior=old_clip,
                current=new_clip,
                flags=flags,
                focused=focused,
                priority=bool(CRITICAL.intersection(flags)),
                removed_sources=_reference_delta(notes_a, notes_b, clean),
                added_sources=_reference_delta(notes_b, notes_a, clean),
                previous_sources=len(notes_a),
                current_sources=len(notes_b),
                status=AUTHOR_CHANGE,
                prompt=hint,
            )
        )
    rows.sort(key=lambda x: (not x["focused"], not x["priority"]))
    return rows, dict(
        baseline_count=len(old)+sum(len(a) for a,_ in reflows),
        current_count=len(new)+sum(len(b) for _,b in reflows),
        review_count=len(rows),
        priority_count=sum(r["priority"] for r in rows),
        focus_paragraph=targets[0] if targets else None,
        note="本机按正文、用词和引注提示差异。段落对应为推测，拆并或重复处请核对两稿。新证据能否支持改判由作者决定。",
    )
