"""Local links between a claim, its limits, contrary passages and supporting notes.

Only manuscript paragraphs are linked. A link is a reading suggestion, not proof
that a passage supports the claim or that two editions are interchangeable.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import re

from paper_rag.evidence_store import check, string
from . import anchors, manuscript, revision

MAX_RESULT = 360
PER_CLAIM = 8
_HEAD = re.compile(
    r"^(?:#{1,6}\s|第[零一二三四五六七八九十百0-9]+[章节篇]|[一二三四五六七八九十]+、|[（(][一二三四五六七八九十]+[）)]|\d+(?:\.\d+)+\s)"
)
_CLAIM = re.compile(
    r"^(?:据此|由此|综上|总之|可见|因此|这(?:说明|表明|意味着)|以上(?:调查|分析|事实|发现)|研究表明|本章(?:提出|认为|发现)|概言之|in conclusion|therefore)",
    re.I,
)
_COUNTER = re.compile(
    r"但是|不过|然而|反例|例外|并非所有|并不是所有|没有发放|未兑现|未落实|未完成|撤回|撤销|未能排除|无法排除|不能排除|相反|分歧|争议|仍有|尚有|却|缺席|未参加|没有参加|退出|另有|反驳|^但|\b(?:but|except|however|contrary)\b",
    re.I,
)
_LIMIT = re.compile(
    r"仅|部分|少数|个别|限于|试行|试点|样本|可能|未必|资料不足|无法确定|尚未|未核|待核|不代表|不能|未登记|\b(?:limited|only|some|might)\b",
    re.I,
)
_BROAD = re.compile(
    r"全部|一律|均已|所有|普遍|全面|全县|全体|必然|唯一|完全|始终|所有|\b(?:all|always|every)\b", re.I
)
_CAUSE = re.compile(r"导致|决定了|由此造成|归因于|必然引发|证明了|造成了|\b(?:cause[ds]?|led to)\b", re.I)
_BOUND = re.compile(r"截至|本次|此次|本期|期间|当时|首次|从未|一直|长期|同年|\d{4}年")
_NUM = re.compile(r"(?<!\d)\d+(?:[.,]\d+)?(?:%|％|人次|万元|元|吨|户|人|个|次|件|天|年|月|日)")
_RUN = re.compile(r"[\u3400-\u9fff]{4,}|[a-z][a-z0-9_-]{3,}", re.I)
_GENERIC = re.compile(
    r"本文认为|研究发现|研究问题|调查显示|以上分析|数据表明|研究表明|研究结果|通过调查|本研究|由此可见|综上所述|在此基础上|参考文献|本文提出"
)
_ROLES = ("反例", "限定", "支持")


def terms(groups):
    """Optional names supplied for this one comparison. No global vocabulary."""
    check(isinstance(groups, list) and len(groups) <= 30, "本次最多填 30 组关联词。")
    result = []
    for value in groups:
        line = string(value, 300, required=True)
        names = {s.strip().casefold() for s in re.split("[=＝]", line)}
        check(
            len(names) <= 8 and all(2 <= len(t) <= 64 for t in names),
            "每组请填一至八个词，每个词 2 至 64 字，不同叫法用等号连接。",
        )
        result.append(sorted(names))
    return result


def _keys(text):
    # Distinctive shared expressions, not arbitrary adjacent paragraph numbers.
    for run in _RUN.findall(_GENERIC.sub(" ", text.casefold())):
        if run[0].isascii():
            yield run
        else:
            for i in range(len(run) - 3):
                yield run[i : i + 4]


def _signature(row):
    if row.get("no_reflow"):
        return ""
    text = row["text"]

    def citation(match):
        # A policy document number identifies a document, not a source slot.
        if manuscript.DOC_NO_PREFIX.search(text[max(0, match.start() - 20) : match.start()]):
            return match[0]
        return ""

    return re.sub(r"\s+", " ", manuscript.CITE.sub(citation, text)).strip()


def _layout(rows, raw=None):
    """Exclude headings, TOCs, bibliography, code and note definitions from claims."""
    titles = {}
    body = {}
    title = ""
    for n, row in rows.items():
        txt = row["text"].strip()
        if row.get("heading") or (
            len(txt) <= 90 and _HEAD.match(txt) and not re.search(r"[。！？；]", txt)
        ):
            title = raw[n - 1]["text"] if raw is not None else txt
            continue
        if not txt:
            continue
        titles[n] = title
        if raw is not None and "`" in raw[n - 1]["text"]:
            row = dict(row, no_reflow=True)
        body[n] = row
    return body, titles


def _reflow(old, new):
    """Identify only unique, verbatim 1↔2–4 reflows, never across a physical gap."""

    def spans(rows):
        units = list(rows.items())
        parts = [_signature(row) for _, row in units]
        for i, (start, row) in enumerate(units):
            if row["table"] or not parts[i]:
                continue
            value = ""
            for j in range(i, min(i + 4, len(units))):
                n, other = units[j]
                if n != start + j - i or other["table"] or not parts[j]:
                    break
                if (
                    value
                    and value[-1].isascii()
                    and value[-1].isalnum()
                    and parts[j][0].isascii()
                    and parts[j][0].isalnum()
                ):
                    value += " "
                value += parts[j]
                if len(value) >= 10:
                    yield value, tuple(range(start, n + 1))

    def matches(a, b):
        candidates = {}
        for value, ns in spans(a):
            if len(ns) == 1:
                candidates[value] = ns if value not in candidates else None
        partners = {}
        for value, ns in spans(b):
            if candidates.get(value):
                partners[value] = ns if value not in partners else None
        for key, ns in partners.items():
            if ns and len(ns) > 1:
                yield candidates[key], ns

    possible = list(matches(old, new)) + [(a, b) for b, a in matches(new, old)]
    old_units = {_signature(row) for row in old.values()}
    new_units = {_signature(row) for row in new.values()}
    possible = [
        (a, b)
        for a, b in possible
        if not (
            any(_signature(old[n]) in new_units for n in a)
            or any(_signature(new[n]) in old_units for n in b)
        )
    ]
    seen = [Counter(i for pair in possible for i in pair[k]) for k in (0, 1)]
    return [pair for pair in possible if all(seen[k][i] == 1 for k in (0, 1) for i in pair[k])]


@dataclass
class Group:
    prev: tuple
    now: tuple
    old: str
    new: str
    refs_a: tuple
    refs_b: tuple
    roles: set
    focus: bool
    labels: set

    @property
    def text(self):
        return self.new or self.old


def _groups(old, new, prior, current, focus, groups, bindings):
    reflows = _reflow(old, new) if prior else []
    used_a = {i for pair in reflows for i in pair[0]}
    used_b = {i for pair in reflows for i in pair[1]}
    a = {i: r for i, r in old.items() if i not in used_a}
    b = {i: r for i, r in new.items() if i not in used_b}
    pairs = list(reflows)
    if prior:
        pairs.extend(
            ((r["paragraph"],) if r else (), (t["paragraph"],) if t else ())
            for r, t in revision._pair(a, b)
        )
    else:
        pairs.extend(((), (n,)) for n in b)
    old_bib = revision._bibliography(prior) if prior else None
    new_bib = revision._bibliography(current)
    by_place = defaultdict(set)
    for x in bindings:
        if (
            x.get("paragraph")
            and x.get("decision") == "accepted"
            and x.get("status") == "located"
            and not x.get("issues")
        ):
            by_place[x["paragraph"]].update(set(x.get("roles", [])) & set(_ROLES))
    for one, two in pairs:
        old_text = "\n".join(old[n]["text"] for n in one)
        new_text = "\n".join(new[n]["text"] for n in two)
        aliases = (old_text + "\n" + new_text).casefold()
        labels = {i for i, names in enumerate(groups) if any(name in aliases for name in names)}
        yield Group(
            one,
            two,
            old_text,
            new_text,
            tuple(ref for n in one for ref in revision._refs(old[n], old_bib)),
            tuple(ref for n in two for ref in revision._refs(new[n], new_bib)),
            set().union(*(by_place[n] for n in two)),
            bool(focus and focus in (old_text if prior else new_text)),
            labels,
        )


def _note_keys(refs):
    # A relocated or merged footnote can retain an original source. Bare
    # reference numbers do not establish identity across drafts.
    return set(
        part.strip()
        for kind, value in refs
        if kind in ("endnote", "footnote") and isinstance(value, str)
        for part in re.split(r"[;；\n]", value.strip())
        if len(part.strip()) >= 2 and not part.strip().isdecimal()
    )


def _reference_units(refs):
    """A merged footnote does not stand in for a missing numbered source."""
    units = Counter()
    for kind, value in refs:
        if kind not in ("footnote", "endnote"):
            units[kind, value] += 1
        else:
            for source in re.split(r"[;；\n]", value):
                if source.strip():
                    units[kind, source.strip()] += 1
    return units


def _attachment(ns, rows):
    result = []
    start = 0
    for n in ns:
        text = rows[n]["text"]
        for pos in [note["offset"] for note in rows[n]["notes"]] + [
            m.start() for m in manuscript.CITE.finditer(text)
        ]:
            result.append(start + len(re.sub(r"\s+", "", manuscript.CITE.sub("", text[:pos]))))
        start += len(_signature(rows[n]))
    return sorted(result)


def _features(g):
    strings = [t for t in (g.old, g.new) if t]
    return {
        "counter": "反例" in g.roles or any(_COUNTER.search(t) for t in strings),
        "limit": "限定" in g.roles or any(_LIMIT.search(t) for t in strings),
        "broad": bool(_BROAD.search(g.text)),
        "cause": bool(_CAUSE.search(g.text)),
        "time": set(_BOUND.findall(g.text)),
        "numbers": set(_NUM.findall(g.text)),
        "mechanism": any(revision.PATTERNS["机制解释"].search(t) for t in strings),
    }


def _signals(a, b, fa, fb, paired):
    labels = []
    if fb["counter"]:
        if paired and (not b.now or (_COUNTER.search(b.old) and not _COUNTER.search(b.new))):
            labels.append("反例移除或改写")
        elif paired and not _COUNTER.search(b.old) and _COUNTER.search(b.new):
            labels.append("新增反例")
        else:
            labels.append("反例与结论")
    if fa["broad"] and fb["limit"] or paired and _LIMIT.search(b.old) and not _LIMIT.search(b.new):
        labels.append("范围与限定")
    if fa["cause"] and (fb["counter"] or fb["limit"] or re.search("相关|伴随|同期|同时", b.text)):
        labels.append("因果与其他解释")
    if fa["numbers"] and fb["numbers"] and fa["numbers"] != fb["numbers"]:
        labels.append("时点与数量" if fa["time"] or fb["time"] else "数量与口径")
    if paired and fb["mechanism"] and b.old != b.new and (b.old or a.focus):
        labels.append("机制依据变化")
    if paired and b.old and b.new and b.old != b.new:
        old, new = (manuscript.CITE.sub("", t) for t in (b.old, b.new))
        for name, label in (
            ("主体", "主体变化"),
            ("时间与数量", "时点与数量"),
            ("事实阶段", "事实阶段"),
            ("否定与限定", "否定与限定"),
            ("因果强度", "因果强度"),
        ):
            pattern = revision.PATTERNS[name]
            if pattern.findall(old) != pattern.findall(new) and label not in labels:
                labels.append(label)
    if paired and b.prev and not b.now and revision.PATTERNS["否定与限定"].search(b.old):
        labels.append("限定段未定位")
    if paired and b.refs_a and b.refs_b != b.refs_a:
        labels.append("引注与依据")
    if paired and b.now and not b.prev and b.refs_b and not labels:
        labels.append("新增依据")
    if not labels and a.focus and (fb["limit"] or fb["mechanism"] or b.refs_b):
        labels.append("关联段落")
    return labels


def _excerpt(nums, manuscript_rows, titles, clean, *, focus="", cue=None, changed_at=None):
    if not nums:
        return None
    txt = clean("\n".join(manuscript_rows[n - 1]["text"] for n in nums))
    needle = clean(focus) if focus else ""
    at = txt.find(needle) if needle else -1
    if at < 0 and changed_at is not None:
        at = changed_at
    if at < 0 and cue:
        found = cue.search(txt)
        if found:
            at = found.start()
    start = max(0, min(at - 70, len(txt) - 230))
    end = min(start + 230, len(txt))
    return dict(
        paragraphs=list(nums),
        heading=clean(titles.get(nums[0], ""))[:90],
        text=txt[start:end],
        omitted_before=start,
        omitted_after=len(txt) - end,
    )


def _neighbors(items, old, new):
    """Physical neighbors only, never across a heading, notes block or table."""
    for edition, rows in (("prev", old), ("now", new)):
        loc = {n: i for i, x in enumerate(items) for n in getattr(x, edition)}
        for n, i in loc.items():
            j = loc.get(n + 1)
            if j is not None and i != j and not rows[n]["table"] and not rows[n + 1]["table"]:
                yield i, j


def _links(items, old, new, paired, frequent):
    # A bounded inverted index keeps unrelated, repetitive chapters from
    # turning every change into a cross-product of all manuscript paragraphs.
    features = [_features(g) for g in items]
    keys = defaultdict(list)
    alias = defaultdict(list)
    notes = defaultdict(list)
    near = defaultdict(set)
    for i, j in _neighbors(items, old, new):
        near[i].add(j)
        near[j].add(i)
    origins = []
    focused_terms = set()
    for g in items:
        if g.focus:
            focused_terms.update(_keys(g.old))
            focused_terms.update(_keys(g.new))
    for i, g in enumerate(items):
        for v in g.labels:
            alias[v].append(i)
        for key in _note_keys(g.refs_a + g.refs_b):
            notes[key.strip()].append(i)
        for key in set(_keys(g.new)) | set(_keys(g.old)):
            if len(keys[key]) <= 24 or key in focused_terms:
                keys[key].append(i)
        if g.focus or any(revision.CORE.search(s) or _CLAIM.search(s) for s in (g.old, g.new) if s):
            origins.append(i)
    origins.sort(key=lambda i: not items[i].focus)
    for i in origins:
        claim = items[i]
        strength = Counter()
        reasons = defaultdict(set)
        changed = claim.old != claim.new or claim.refs_a != claim.refs_b
        for phrase in set(_keys(claim.old)) | set(_keys(claim.new)):
            ids = keys[phrase]
            if 1 < len(ids) <= 24 or (claim.focus and len(ids) > 1):
                strength.update(ids)
            elif len(ids) > 24:
                frequent.add("文中高频表述")
        for j in list(strength):
            if j == i:
                continue
            if strength[j] >= 2 or (strength[j] and claim.focus):
                reasons[j].add("共同表述")
        for idx in claim.labels:
            if len(alias[idx]) > 24 and not claim.focus:
                frequent.add(idx)
                continue
            for j in alias[idx]:
                reasons[j].add("指定关联词")
        for source in _note_keys(claim.refs_a + claim.refs_b):
            if len(notes[source]) <= 24 or claim.focus:
                for j in notes[source]:
                    reasons[j].add("共同注释")
            else:
                frequent.add("频繁注释")
        for j in near[i]:
            if revision._tokens(claim.text) == revision._tokens(items[j].text):
                continue
            if features[j]["counter"] or features[j]["limit"] or items[j].roles or features[j]["mechanism"]:
                reasons[j].add("相邻段")
        choices = []
        for j in reasons:
            if i == j:
                continue
            evidence = items[j]
            if (
                claim.old == evidence.old
                and claim.new == evidence.new
                and claim.refs_a == evidence.refs_a
                and claim.refs_b == evidence.refs_b
                and claim.roles == evidence.roles
            ):
                continue
            labels = _signals(claim, evidence, features[i], features[j], paired)
            if not labels:
                continue
            support_changed = paired and (
                evidence.old != evidence.new or evidence.refs_a != evidence.refs_b
            )
            drift = paired and (changed or support_changed)
            if (
                not drift
                and not claim.focus
                and not (
                    features[j]["counter"]
                    or features[i]["broad"]
                    or features[i]["cause"]
                    or "时点与数量" in labels
                    or "指定关联词" in reasons[j]
                )
            ):
                continue
            score = (
                int(support_changed),
                int(features[j]["counter"]),
                int(drift),
                int("指定关联词" in reasons[j]),
                int("共同注释" in reasons[j]),
                int("相邻段" in reasons[j]),
                min(strength[j], 20),
            )
            choices.append((score, j, labels, sorted(reasons[j])))
        choices.sort(key=lambda x: (x[0], -x[1]), reverse=True)
        yield i, choices


def inspect(current, prior=None, *, focus="", aliases=(), bindings=(), clean=lambda s: s):
    """Create author-facing evidence checks and the exact reflow map for local diffing."""
    old, old_titles = _layout(anchors._Draft(prior).rows, prior["paragraphs"]) if prior else ({}, {})
    new, new_titles = _layout(anchors._Draft(current).rows, current["paragraphs"])
    if focus:
        origin = old if prior else new
        check(
            sum(row["text"].count(focus) for row in origin.values()) == 1,
            "未能唯一找到核心原句。请从稿件正文同一段选取原句，保留标点并去掉注号。",
        )
    items = list(_groups(old, new, prior, current, focus, aliases, bindings))
    results = []
    seen = set()
    extra = 0
    reflows = []

    def pair(g, cue=None):
        # Derive the display offset after masking, even for a correction
        # several thousand characters into the supporting paragraph.
        change = None
        if g.prev and g.now and g.old != g.new:
            left = clean("\n".join(prior["paragraphs"][n - 1]["text"] for n in g.prev))
            right = clean("\n".join(current["paragraphs"][n - 1]["text"] for n in g.now))
            change = next(
                (i for i, (a, b) in enumerate(zip(left, right)) if a != b), min(len(left), len(right))
            )
            # A small edit in the first sentence need not be the reason for
            # the link. Prefer the lost or newly introduced qualifying clause.
            if cue:
                a, b = cue.search(left), cue.search(right)
                if bool(a) != bool(b):
                    change = (a or b).start()
        return dict(
            before=_excerpt(
                g.prev,
                prior["paragraphs"],
                old_titles,
                clean,
                focus=focus if g.focus else "",
                cue=cue,
                changed_at=change,
            )
            if prior
            else None,
            after=_excerpt(
                g.now,
                current["paragraphs"],
                new_titles,
                clean,
                focus=focus if g.focus else "",
                cue=cue,
                changed_at=change,
            ),
            sources_before=len(g.refs_a),
            sources_after=len(g.refs_b),
            roles=sorted(g.roles),
        )

    def add(record):
        results.append(record)

    # Separate the question of whether the language changed from whether
    # supporting materials moved, disappeared or became a combined note.
    grouped = []
    for i, g in enumerate(items):
        if len(g.prev) > 1 or len(g.now) > 1:
            reflows.append((g.prev, g.now))
            flags = ["拆段" if len(g.now) > 1 else "合段"]
            if len(g.refs_b) < len(g.refs_a):
                before_keys = _reference_units(g.refs_a)
                if (
                    before_keys
                    and before_keys <= _reference_units(g.refs_b)
                    and all(x for _, x in g.refs_a)
                ):
                    flags.append("合并注释")
                else:
                    flags.append("出处减少")
            elif g.refs_a != g.refs_b:
                flags.append("出处变化")
            if g.refs_a and _attachment(g.prev, old) != _attachment(g.now, new):
                flags.append("注释位置或语境")
            grouped.append((i, flags))
    origin_count = 0
    frequent = set()
    for i, candidates in _links(items, old, new, prior is not None, frequent):
        origin_count += 1
        kept = 0
        for _, j, flags, reasons in candidates:
            key = tuple(sorted((i, j)))
            if key in seen:
                continue
            seen.add(key)
            if kept >= PER_CLAIM or len(results) >= MAX_RESULT:
                extra += 1
                continue
            kept += 1
            if "反例移除或改写" in flags:
                tip = "结论是否仍需保留原来的例外？请核实反例是否移至别处或已被新证据解释。"
            elif "范围与限定" in flags:
                tip = "请核对两段是否讨论同一群体和时段，局部观察能否支持结论中的范围。"
            elif "因果与其他解释" in flags:
                tip = "是否排除了其他解释？请区分同时发生、相关和因果。"
            elif "机制依据变化" in flags:
                tip = "过程材料改变后，原来的机制解释是否仍有依据？请保留有据的不同解释。"
            else:
                tip = "请核对两个位置的对象、时点和出处。证据变化是否需要改判，由作者决定。"
            cue = (
                _COUNTER
                if any("反例" in f for f in flags)
                else _LIMIT
                if "范围与限定" in flags
                else revision.PATTERNS["机制解释"]
                if "机制依据变化" in flags
                else _NUM
            )
            add(
                dict(
                    kind="context",
                    flags=flags,
                    reasons=reasons,
                    focused=items[i].focus,
                    claim=pair(items[i], revision.CORE),
                    related=pair(items[j], cue),
                    status=revision.AUTHOR_CHANGE,
                    prompt=tip,
                )
            )
    for i, flags in sorted(grouped, key=lambda x: (not items[x[0]].focus, len(x[1]) == 1)):
        g = items[i]
        if len(results) >= MAX_RESULT:
            extra += 1
            if not g.focus:
                continue
            results.pop()
        add(
            dict(
                kind="structure",
                flags=flags,
                reasons=["连续文字对应"],
                focused=g.focus,
                claim=pair(g),
                related=None,
                status=revision.AUTHOR_CHANGE,
                prompt="拆并后文字可对应。请核实各条引注仍支持原来的判断，尤其是移至段尾的合注。",
            )
        )
    results.sort(key=lambda r: (not r["focused"], r["kind"] != "context"))
    return (
        results,
        dict(
            before=len(old),
            after=len(new),
            claims=origin_count,
            total=len(results),
            reflows=len(reflows),
            omitted=extra,
            frequent_terms=len(frequent),
            partial=bool(extra or frequent),
            note="仅列需要回读的线索。相邻、用词或注释相同不能证明两段讨论同一事实。",
        ),
        reflows,
    )


def result_page(report, args):
    """An argument page carries no unrelated notes, quotes, author decisions or exports."""
    from . import reading

    header = {k: report[k] for k in ("version", "document_version", "baseline", "argument_summary")}
    return reading.page(
        header,
        "argument",
        report["argument"],
        args["max_bytes"],
        args.get("cursor"),
        [report["version"], "argument"],
    )
