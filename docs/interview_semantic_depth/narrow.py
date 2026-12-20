"""A narrower, purely diagnostic post-processor. No case references or answer keys."""

from __future__ import annotations

import re

from .inputs import Opinion
from .prototype import Finding, parts, probe

PERIOD = re.compile(r"(?:19|20)\d{2}年|[一二][〇零一二三四五六七八九]{3}年")
AMBIGUOUS = re.compile(
    r"没记录|不记得|无法确认|不清楚|缺失|缺页|未附|说不清|未核实|不详|未核对|没记下|缺了|无法区分|不确定"
)
IMPERFECT = re.compile(r"据说|听说|可能|大约|猜测|估计|是不是|[？?]|草稿|不一定|有可能")
YEAR_RULE = re.compile(r"施行|有效|实施|生效|执行|起适用|适用期|本次.{0,6}适用|现行|当时.{0,8}规定")


def positive(main, extra, media):
    t = ["\n".join([p, *refs]) for p, refs in zip(main, extra, strict=True)]
    if any(AMBIGUOUS.search(x) or IMPERFECT.search(x) for x in t):
        return None
    both = "\n".join(t)
    if "policy" in media:
        idx = media.index("policy")
        rule = t[idx]
        claim = t[1 - idx]
        active = PERIOD.search(rule)
        when = PERIOD.search(claim)
        if active and when and re.search("起实施|起生效|开始适用|起施行", rule):
            if (
                active.group()[:4].isascii()
                and when.group()[:4].isascii()
                and int(when[0][:4]) < int(active[0][:4])
                and "追溯适用" not in rule
            ):
                return Finding("N", "适用时点在事件之后")
        if not YEAR_RULE.search(rule) and when:
            return None
        if "除外" in rule and re.search("明确|明文|列入", rule):
            for term in re.findall(r"临时包车客|流动摊贩|临时工|季节工|复印件|试点户|租户", claim):
                if re.search(re.escape(term) + r".{0,5}除外", rule):
                    return Finding("N", "明示除外群体")
    else:
        if re.search("同名不同人|同名异人|两个同名|不同的两个人", both):
            return Finding("N", "有明确异人说明")
        if re.search("另一位|两人同时|二人曾同在", both):
            ids = [
                re.findall(r"(?:工号|档案号|身份证号|履历号)([一二三四五六七八九十0-9]+)", line) for line in t
            ]
            if all(len(z) == 1 for z in ids) and ids[0] != ids[1] and "复用" not in both:
                return Finding("N", "不同编号且明示两人")
        if all(extra) and all(PERIOD.search(z) for z in main):
            # One positive cue on each side. Reject guessed stage distinctions.
            p = [
                re.sub(r"(?:不指|不是|并非|而非|不算|未曾|没对|不含|不包括)[^，。\n]*", "", "\n".join(z))
                for z in extra
            ]
            if any(
                re.search("职工试用|内部|调试|施工车|空载|空车", a)
                and re.search("公共汽车首次载客|正式向公众|公开售票|首次载客|对公众|正式营业", b)
                and not re.search("职工试用|内部|调试|施工车|空车|空载", b)
                for a, b in (p, p[::-1])
            ):
                return Finding("N", "不同的试用与对外阶段")
    candidate = probe(main, extra, media)
    if candidate and candidate.code != "U":
        if candidate.code == "C" and not all(extra):
            return None
        if candidate.code == "R" and "policy" not in media:
            return None
        return candidate
    return None


def narrow(g, op, gate, *, temporal=True, recover=True):
    if op.label == "U" or gate[1] == "保管缺条件":
        return gate
    main, extra, media = parts(g, op.picks)
    t = ["\n".join([p, *refs]) for p, refs in zip(main, extra, strict=True)]
    if "policy" in media:
        i = media.index("policy")
        p = t[i]
        a = t[1 - i]
        if op.label == "R" and temporal and PERIOD.search(a) and not YEAR_RULE.search(p):
            return Opinion("U", op.picks, ("LR"[i], "时效")), "有明确发生年，所引规定无时效依据"
        if op.label == "R" and re.search("原件|正本|原本", p) and re.search("保管|留存|扣留|代收", p):
            if re.search("不清楚|不确定|不详|没记录", a):
                return Opinion("U", op.picks, ("RL"[i], "控制")), "材料性质或控制权明示不明"
    finding = probe(main, extra, media)
    if finding and finding.code == "U" and AMBIGUOUS.search("\n".join(t)):
        return Opinion("U", op.picks, finding.gap), finding.why
    if recover and gate[0].label == "U" and len(op.picks) == 2:
        v = positive(main, extra, media)
        if v and v.code == op.label:
            return op, v.why
    return gate
