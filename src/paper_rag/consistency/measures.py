"""Conservative unit and denominator comparison for selected utterances."""

from __future__ import annotations

import re
from fractions import Fraction

from .facts import AMOUNT, NUM, UNITS

DIGITS = "零一二三四五六七八九"
SCALE = {"十": 10, "百": 100, "千": 1000, "": 1}
RATIO = re.compile(rf"每({NUM})?({UNITS})(?:折合|折|共装|装|合|换成)({NUM})({UNITS})")
FAMILY = re.compile("每一?户|每家|登记户|户均|一户|我家|我们家|本户")
PERSON = re.compile("每人|人均|每位|一个人|本人|一人|登记到人|按人")
LIMITED = re.compile(
    r"至少|不低于|至多|不超过|大概|约有|大约|约\d|上下|不到|超过|左右|多于|估计|可能|预计|应该|计划|将要|应当|本来要|假如|如果|余[元个]|来[元个]|[.点][零一二三四五六七八九\d]|\d\s*[-~至－]\s*\d|[负\-]\d"
)
ACTUAL = re.compile(
    rf"实领|发了|发给|领的是|领了|实收|实际|收到|最终|实发|拿到|结清|发到|实付|领到|发放|给了|到账|入户|代领|(?<!计划)(?<!预计)(?<!打算)(?<!应)发{NUM}"
)
GROUP = re.compile(rf"({NUM})(?:个独立户|户人家|位登记人|名登记人|个人|位合领人|户|家|人)")
ALL = re.compile("每一?户|每家|每人|每位|各户|各家|所有|全体|无一例外|没有例外|一律")
NEGATED = re.compile("没(?:有)?(?:拿|领|收|发|给)|未(?:领|收|发)|并非|不是|不含另[一二三四五六七八九]")
OBJECTS = re.compile(
    "草绳|麻绳|布匹|帆布|牛奶|奶粉|通行券|雨具|大米|小米|白面|面粉|肥皂|棉被|柴火|食用油|取暖费|加班费|押金|补贴|药品|粮票|化肥|水泥|电费|工具|口罩|茶叶|鸡蛋"
)


def integer(raw):
    raw = raw.replace("两", "二").replace("〇", "零")
    if raw.isdecimal() and 0 < len(raw) <= 12:
        return int(raw)
    if raw == "零":
        return 0
    if not raw or len(raw) > 9:
        return None
    value = 0
    order = 10000
    number = None
    hole = False
    for ch in raw:
        if ch == "零":
            if not value or hole or number is not None:
                return None
            hole = True
        elif ch in DIGITS:
            if number is not None:
                return None
            number = DIGITS.index(ch)
        elif ch in SCALE:
            if number is None and (ch != "十" or value):
                return None
            size = SCALE[ch]
            if size >= order or (value and (size * 10 < order) != hole):
                return None
            value += (number or 1) * size
            order = size
            number = None
            hole = False
        else:
            return None
    if number is None:
        return None if hole else value
    if value and (order > 10) != hole:
        return None
    return value + number


def basis(text):
    family, person = bool(FAMILY.search(text)), bool(PERSON.search(text))
    total = bool(re.search("合计|共领|一共|一起领|合领|总计|总共|平分|代领", text))
    counts = set()
    if total:
        for match in GROUP.finditer(text):
            n = integer(match[1])
            if n is None:
                return None
            if n > 1:
                counts.add((n, "人" if "人" in match[0] and "人家" not in match[0] else "户"))
        if not counts and re.search("只算本户|只有一户|仅我一户|一家实收", text):
            return "户", 1
        if len(counts) != 1:
            return None
        n, unit = counts.pop()
        if (unit == "人" and family) or (unit == "户" and person):
            return None
        return unit, n
    if family == person:
        return None
    return ("户" if family else "人"), 1


def amount(main, parts, *, dates=None):
    """Return one amount for each main. A supplement may define scope, never replace a number."""
    hits = [list(AMOUNT.finditer(x)) for x in main]
    joined = "\n".join(parts)
    if not all(hits) or not (ACTUAL.search(joined) or ALL.search(joined)):
        return None

    def missing(i, why):
        return ("U", i, "measure", why, "")

    obj = [set(OBJECTS.findall(t)) for t in parts]
    if all(obj) and obj[0].isdisjoint(obj[1]):
        return missing("B", "两端物品不同，需先核对比较对象。")
    if re.search("不同批|不在.{0,8}名单|排除在外|不属.{0,7}首批", joined) and re.search(
        "首批|第一批|在册", joined
    ):
        return ("N", "B", "scope", "原话明确指出不在所说批次或名单内。", "")
    counts = []
    for i, matches in enumerate(hits):
        side = "LR"[i]
        t = parts[i]
        if len(matches) != 1 or LIMITED.search(main[i]) or NEGATED.search(main[i]):
            return missing(side, "有范围数、否定或多个数值，不能直接当作一次实收。")
        m = matches[0]
        value = integer(m["number"])
        if value is None:
            return missing(side, "数值可能是约数或口语省略，请核对确数。")
        group = basis(t)
        if not group:
            return missing(side, "请核对按户、按人还是多户合计，并确认涉及几户或几人。")
        if not ACTUAL.search(t):
            return missing(side, "请核对这是计划、预发还是最终实收。")
        counts.append((value, m["unit"], *group))
    batches = [
        set(re.findall(r"第([一二三四五六七八九十0-9]+)批", x.replace("首批", "第一批"))) for x in parts
    ]
    if all(batches) and batches[0].isdisjoint(batches[1]):
        return missing("B", "批次不同，请补同一批次的数量。")
    seasons = [set(re.findall("春季|夏季|秋季|冬季", x)) for x in parts]
    if all(seasons) and seasons[0].isdisjoint(seasons[1]):
        return missing("B", "季节不同，请补同一批次的数量。")
    (a, u, d, n), (b, v, f, k) = counts
    if d != f:
        return missing("B", "分母分别是人和户，需补同一批成员与户数的关系。")
    rates = set()
    if u != v:
        for match in RATIO.finditer(joined):
            raw, src, dest, m = match.groups()
            x, y = integer(raw or "一"), integer(dest)
            if x and y and {src, m} == {u, v}:
                rates.add(Fraction(y, x) if src == u else Fraction(x, y))
        if len(rates) != 1 or re.search("换算不明|说不清|没记录|旧包装|另一批|以前每|过去每|不是每", joined):
            return missing("B", "单位不同，请查这批物品的包装或换算原话，不能默认等量。")
    factor = rates.pop() if rates else Fraction(1)
    left = Fraction(a, n) * factor
    right = Fraction(b, k)
    formula = (
        f"{a}{u}"
        + (f" × {factor}（折成{v}）" if u != v else "")
        + f" ÷ {n}{d} = {left}{v}/{d}，{b}{v} ÷ {k}{d} = {right}{v}/{d}"
    )
    if dates is not None:
        if re.search("去年|今年|前年|明年", joined) and not all(dates):
            absent = [s for s, span in zip("LR", dates, strict=True) if not span]
            return ("U", absent[0] if len(absent) == 1 else "B", "date", "相对时间要分别绑定两份访谈的日期。", formula)
        if all(dates) and (dates[0]["end"] < dates[1]["start"] or dates[1]["end"] < dates[0]["start"]):
            return ("U", "B", "date", "两端所指年份不重叠，请核实是否为同一批次。", formula)
    same_batch = bool(seasons[0] & seasons[1]) or bool(
        re.search(
            "同批|同一批|本批|本轮|这一批|该批|首批|第一批|结清|同月|同一|原名单|本年|名册|在册|同样|当月|当季|这一季",
            joined,
        )
    )
    if not same_batch:
        return ("U", "B", "scope", "还要确认属于同一批次和统计对象。", formula)
    if left == right:
        return ("N", "B", "measure", "按本次口径数值可并存。合计相等不能证明各户实收相同。", formula)
    if not ALL.search(joined) or re.search(
        "(?<!非)预发|分批|尚未|可能补发|不确定|(?<!没)有例外|未结清", joined
    ):
        return ("U", "B", "scope", "平均数或未结清的数量不能排除个体差异，需核实发放范围。", formula)
    if not all(
        ALL.search(t)
        or (
            re.search(
                "在册|名册|名单内|原名单|同一批|属于|我也参加|登记表|登记人|登记户|登记册内|名单上有我", t
            )
            and not re.search("在不在|属不属于|没核对|未核对|没核实|未核实|不在.{0,6}名", t)
        )
        for t in parts
    ):
        return ("U", "B", "scope", "请确认个体是否在全称陈述覆盖的名单里。", formula)
    return ("C", "B", "measure", "两端按相同分母核算的实际数量不同，建议核实是否存在例外。", formula)
