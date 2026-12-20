"""Text-only research probes. No project code, new writes to Studio, truth labels or case ids."""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction

from paper_rag.consistency import comparison, gaps, retrieval, scope, support

from .inputs import Given, Opinion

MEASURE = re.compile(
    r"(?<![\d.点])([零〇一二两三四五六七八九十百千\d]+)(公斤|斤|匹|卷|捆|扎|提|盒|箱|瓶|米布|袋|册|桶|套|辆|包|吨|元)"
)
DIGITS = "零一二三四五六七八九"
QUANT = r"[零〇一二两三四五六七八九十百千\d]+"
WORD = r"公斤|斤|匹|卷|捆|扎|提|盒|箱|瓶|袋|册|包|元"
GAP_NAMES = {
    "identity": "人",
    "measure": "口径",
    "scope": "范围",
    "exception": "例外",
    "date": "时效",
    "custody": "控制",
    "stage": "阶段",
}
BLOCKED = "暂缓"
CONFLICT = {"T", "R", "C"}


@dataclass(frozen=True)
class Finding:
    code: str
    why: str
    gap: tuple[str, str] = ("-", "-")


def ask(side, field, reason):
    return Finding("U", reason, (side, field))


def integer(raw):
    """Strict, small exact integers only. Never concatenate colloquial ranges."""
    if not raw:
        return None
    raw = raw.replace("两", "二").replace("〇", "零")
    if raw.isdecimal():
        return int(raw)
    if not re.fullmatch(
        r"(?:[一二三四五六七八九]千)?(?:[一二三四五六七八九]百)?(?:[一二三四五六七八九]?十)?[一二三四五六七八九]?",
        raw,
    ):
        return None
    if re.search(r"[百千][一二三四五六七八九]$", raw):
        return None
    value = 0
    for n, m in re.findall(r"([一二三四五六七八九]?)([千百十]?)", raw):
        if n or m:
            value += (DIGITS.index(n) if n else 1) * {"千": 1000, "百": 100, "十": 10, "": 1}[m]
    return value


def anchors(given: Given, ids):
    s = given.snapshot
    if len(ids) > 2 or len(set(ids)) != len(ids) or set(ids) & set(given.pair):
        raise ValueError("outside citation budget")

    def at(k):
        return scope.end(s, k, s["units"][k]["text"], 0)

    ends = [at(k) for k in given.pair]
    refs = []
    for k in ids:
        row = s["units"][k]
        side = next(x for x in given.pair if s["units"][x]["source"] == row["source"])
        doc = s["sources"][row["source"]]
        refs.append(
            dict(
                id=k,
                target=side,
                anchor=at(k),
                binding=dict(edition=doc["edition"], rev=doc["rev"]),
                purpose=support.classify(row["text"], not doc["group"]),
            )
        )
    return ends, refs


def select(g):
    if len(g.menu) <= 2:
        return g.menu
    ends, _ = anchors(g, [])
    rows = retrieval.LocalIndex(None).search(g.snapshot, ends, allowed=set(g.menu), identity="trial")[
        "options"
    ]
    return tuple(v["id"] for v in rows[:2])


def local(g, selected):
    ends, refs = anchors(g, selected)
    a = comparison.assess(g.snapshot, ends, refs)
    y = {"missing": "U", "excluded": "N"}.get(a["status"])
    if not y:
        y = (
            "R"
            if a["criteria"][2]["values"]["risk"]
            else "T"
            if a["criteria"][1]["values"].get("disjoint")
            else "U"
        )
    return Opinion(y, selected), a


def parts(g, selected):
    ends, refs = anchors(g, selected)
    main = [e["exact"] for e in ends]
    extras = [[r["anchor"]["exact"] for r in refs if r["target"] == k] for k in g.pair]
    medium = [g.snapshot["sources"][g.snapshot["units"][k]["source"]]["edition"] for k in g.pair]
    return main, extras, medium


def current(g, op, a):
    """Semantic decisions only. No implication of reconstruction of a focus-2 wire packet."""
    if op.label == "U":
        return op, "原待核"
    ends, refs = anchors(g, op.picks)
    if op.label == "C" and (gap := gaps.custody_gap(ends, refs)):
        return Opinion(
            "U", op.picks, (gap["side"], "额度" if gap["cause"] == "limit" else "控制")
        ), "保管缺条件"
    risk = a["criteria"][2]["values"].get("risk")
    separate = a["criteria"][1]["values"].get("disjoint")
    if (
        op.label in CONFLICT
        and a["status"] in ("missing", "excluded")
        or op.label == "N"
        and (risk or separate or a["status"] == "missing")
    ):
        return Opinion("U", op.picks), "本机与判读有分歧"
    return op, "未触发收缩"


def arithmetic(main, by):
    m = [MEASURE.findall(t) for t in main]
    if any(len(a) != 1 for a in m):
        return None
    both = "\n".join(by)
    if not re.search("领|拿|收|发|分到|给每", both) or not re.search("每户|每家|每人|一户|家家|人均", both):
        return None
    quantities = []
    for i, ((raw, unit),) in enumerate(m):
        n = integer(raw)
        if n is None or re.search(
            "大概|大约|差不多|上下|估计|至少|至多|将近|不到|计划|预计|应发|打算|听说|左右|[点.][0-9一二三四五六七八九]",
            main[i],
        ):
            return ask("LR"[i], "口径", "金额、数量或断言精度不明")
        quantities.append((Fraction(n), unit))
    if re.search("不在.{0,8}名单|不属.{0,8}批|第二批.{0,9}不在第一批", both):
        if re.search("首批|第一批", both):
            return Finding("N", "名单明确排除本户")
    (a, u), (b, v) = quantities
    if u != v:
        conversions = []
        for t in by:
            for n, src, k, dst in re.findall(rf"每({QUANT})?({WORD})(?:折|装|换成|合)({QUANT})({WORD})", t):
                x = integer(n or "一")
                y = integer(k)
                if not (x and y) or {src, dst} != {u, v}:
                    continue
                conversions.append(Fraction(y, x) if src == u else Fraction(x, y))
        if len(set(conversions)) != 1:
            side = next(
                (s for s, t in zip("LR", by, strict=True) if re.search("换算|换法|说不清|不知道|没记录", t)),
                "B",
            )
            return ask(side, "口径", "缺本批唯一换算关系")
        a *= conversions[0]
    units = []
    for i, t in enumerate(by):
        ss = "LR"[i]
        if re.search("几家|几人|不记得|记不清|范围不明", t):
            return ask(ss, "口径", "合计对象数不明")
        per = set()
        if re.search("每人|人均|一个人|每位", t):
            per.add("人")
        if re.search("每户|每家|一家|一户|我家|每一户|登记户", t):
            per.add("户")
        grouped = re.search(rf"({QUANT})(?:位登记人|个人|家|户|人|个独立户)", t)
        divisor = 1
        if grouped and (integer(grouped[1]) or 0) > 1 and re.search("合计|一共|平分|一起领|总共|合领", t):
            per.add("人" if "人" in grouped[0] else "户")
            divisor = integer(grouped[1])
        if len(per) != 1:
            return ask(ss, "口径", "每人还是每户未确定")
        units.append((per.pop(), divisor))
    if units[0][0] != units[1][0]:
        return ask("B", "口径", "总计的统计单位不同")
    if not all(
        re.search(
            "实收|实领|实际|收到了?|最终|结清|拿到|登记户|已领|领到了|到账|名单内|我家|单户|名册内|在册", t
        )
        for t in by
    ):
        return ask("B", "口径", "需核对发放和实收")
    x, y = a / units[0][1], b / units[1][1]
    if x == y:
        return Finding("N", "按记录的折算关系可并存，合计不能证明逐户相等")
    if not re.search("全部|每户都|统一|每一户|每人实收|所有|没有例外|每家都", both):
        return ask("B", "范围", "不能用平均值排除个体差异")
    return Finding("C", "同分母实收差异")


def probe(main, extras, media):
    """Run independent conditional checks. Only selected quotes enter here."""
    by = ["\n".join([t, *r]) for t, r in zip(main, extras, strict=True)]
    both = "\n".join(by)
    for s, t in zip("LR", by, strict=True):
        if re.search(
            "不知道|不确定|未核实|说不准|说不清|无法确认|不清楚|没有记录|没记下|是否.{1,7}不详|没记录|记不清|还没查|不记得|范围不详",
            t,
        ):
            field = next(
                (
                    k
                    for k, r in [
                        ("控制", "钥匙|柜|哪一份|保管|留着"),
                        ("人", "一人|同名|借调|档案号"),
                        ("阶段", "哪一天|内部|载客|开门|营业"),
                        ("口径", "换算|几盒|换法|斤|几个人|几家|捆|几人"),
                        ("范围", "名单|名册|户|附表"),
                    ]
                    if re.search(r, t)
                ),
                "",
            )
            if field:
                return ask(s, field, "原话明确保留疑问")
    if "policy" in media:
        i = media.index("policy")
        p = by[i]
        v = by[1 - i]
        s = "LR"[i]
        other = "LR"[1 - i]
        if re.search("缺页|缺失|遗失|缺了|残缺|未附", p):
            return ask(s, "例外" if re.search("例外|除外|豁免", p) else "范围", "政策附件不完整")
        if re.search("明确排除|不适用|不含", p) and re.search("适用|限|表", p):
            for typ in re.findall(r"(?:排除|不含)([一-鿿]{1,5}户|复印件)|([一-鿿]{2,5})不适用", p):
                if any(t and t in v for t in typ):
                    return Finding("N", "条款明确排除特定对象")
        if re.search("保管|留存|交还|扣留|保留", p):
            if re.search("原件.{0,6}(?:还了|即还|退给|就还|已还|当场退)", v) and "复印件" in v:
                return Finding("N", "原件已还且只留副本")
            if "自助" in v and re.search("随时能取|自己取|钥匙在我", v) and "自助" in p:
                return Finding("N", "个人取回且属于明示例外")
            if not re.search("原件|原本|正本|原证", v) or not re.search(
                "只有窗口|只在经办|窗口.{0,8}收走|窗口人员.{0,6}留在|交给.{0,8}窗口|他们.{0,6}锁|必须请", v
            ):
                return ask(other, "控制", "仅位置不足以确定原件实际控制人")
            if re.search("隔天|一周|过夜|两晚|下周|第二天|月底|月末", v) and re.search(
                "禁止|不得|严禁|须立即|须当日", p
            ):
                return Finding("R", "明确原件、控制人和留存时段")
        return None
    if re.search("两个同名|同名两人|是两人|不同的两个人|两名不同|并非同一人|不是同一个人", both):
        return Finding("N", "明确异人")
    years = [re.findall(r"(?:19|20)\d\d年(?:\d{1,2}月)?", t) for t in main]
    if all(len(y) == 1 for y in years) and years[0] != years[1]:
        if re.search("退休|上班|任职|进系统|正式入职", both):
            if not re.search("同一人|同一位|同一个人", both):
                return ask("B", "人", "同名不足以认定身份")
            if re.search("申请", both) and re.search("审批|获批", both):
                return Finding("N", "申请和生效为不同阶段")
            if all(re.search("正式退休|退休获批|首次任用|首次正式入职", t) for t in by):
                return Finding("T", "身份连续且同一任用或退休事件")
            return None
        phase = []
        for t, extra in zip(by, extras, strict=True):
            line = "\n".join(extra) or t
            line = re.sub(
                r"(?:并非|不是|不指|不含|不包括|未曾|不算|不用|还没|并不|并未|而非|没对)[^，。；\n]*",
                "",
                line,
            )
            trial = bool(
                re.search("内测|内部|试用|员工|试行|调试|演练|空车|空载|试运营|职工|一线.{0,5}登录", line)
            )
            public = bool(
                re.search("对外|向公众|向顾客|正式营业|售票|实际销售|收费载客|向.{0,5}售货|对顾客售卖", line)
            )
            phase.append("test" if trial and not public else "public" if public and not trial else None)
        if all(phase):
            if phase[0] != phase[1]:
                return Finding("N", "与公众交易和内部试验分别成立")
            if all(re.search("第一次|第一批|首次|头一次|首轮|第一轮", t) for t in by):
                return Finding("T", "两端给出同阶段首次日期")
    if re.search("每户|全部|每一位|全体", both) and re.search("没签收|没拿到|没有领|没有签|未领|未签", both):
        if re.search("明确排除|不在.{0,7}名单|只在第二批", both):
            return Finding("N", "不属于所述集合")
        if (
            re.search("名册|名单|人员", both)
            and re.search("也在.{0,12}名单|我是.{0,16}的人", both)
            and re.search("没有例外|全部结清|每一位都", both)
        ):
            return Finding("C", "全称与集合内的明示反例")
    return arithmetic(main, by)


def alternative(g, ids, base):
    f = probe(*parts(g, ids))
    return (Opinion(f.code, ids, f.gap), f.why) if f else (base, "沿用本机")


def combine(g, op, gate):
    """Never promote U, guess a missing citation, or replace a differing agent label."""
    if op.label == "U" or gate[1] == "保管缺条件":
        return gate
    baseline, _ = gate
    p = probe(*parts(g, op.picks))
    if not p:
        return gate
    if p.code == "U":
        return Opinion("U", op.picks, p.gap), p.why
    if p.code != op.label:
        return Opinion("U", op.picks), "原话条件与助手不符"
    if baseline.label == "U" and len(op.picks) == 2 and op.label in ("N", "T", "C", "R"):
        return op, "条件同向，保留建议"
    return gate
